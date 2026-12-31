"""Count SF buffer transactions and GPU output within complete guest-clock ranges."""
import csv
import io
import re
import subprocess

BUFFER = "AgentDisplay#bufferProduced"
REGULAR = "AgentDisplay#regularQueue"
CAPTURE = "AgentDisplay#captureRequested"
SKIP = "AgentDisplay#skipRegularOutput"
MARKERS = (BUFFER, REGULAR, CAPTURE, SKIP)


TRANSACTIONS = """
SELECT s.ts,t.layer_id,extract_arg(t.arg_set_id,'buffer_data.frame_number') frame,
       extract_arg(t.arg_set_id,'buffer_data.buffer_id') buffer,
       extract_arg(t.arg_set_id,'buffer_data.cached_buffer_id') cached
FROM __intrinsic_surfaceflinger_transaction t
JOIN surfaceflinger_transactions s ON s.id=t.snapshot_id ORDER BY s.ts
"""


def fixture_layer(dump, component):
    package, activity = component.split('/')
    full = package + activity if activity.startswith('.') else activity
    pattern = r'^ *Layer \[(\d+)\] ' + re.escape(package + '/' + full) + r'#\1 *$'
    matches = set(re.findall(pattern, dump, re.M))
    if len(matches) != 1:
        raise RuntimeError(f'Unknown or ambiguous fixture layer for {component}')
    return matches.pop()


def frames_by_number(rows, layer, start, stop):
    frames = {}
    for row in rows:
        if row['layer_id'] != layer or not start <= int(row['ts']) < stop:
            continue
        frame = row['frame']
        if not frame.isdigit() or int(frame) <= 0:
            continue
        buffer = next((row[k] for k in ('buffer', 'cached')
                       if row[k].isdigit() and int(row[k]) > 0), None)
        if buffer is None or frames.setdefault(frame, buffer) != buffer:
            return None
    return frames


def query(processor, path, sql):
    text = subprocess.check_output(
        [processor, "query", "--quiet", "--format", "csv", str(path), sql], text=True)
    return list(csv.DictReader(io.StringIO(text)))


def count_trace(processor, path, display_id, phases, layer=None):
    bounds, = query(processor, path, "SELECT start_ts, end_ts FROM trace_bounds")
    begin, end = int(bounds["start_ts"]), int(bounds["end_ts"])
    loss = query(processor, path,
                 "SELECT name, idx, severity, value FROM stats "
                 "WHERE value > 0 AND severity IN ('error','data_loss')")
    if loss:
        raise RuntimeError(f"F05 trace contains loss or errors: {loss}")
    if any(not begin <= start < stop <= end for _, start, stop in phases):
        raise RuntimeError(f"F05 phase falls outside trace bounds: {bounds} {phases}")
    values = ", ".join(f"('{kind}', {int(start)}, {int(stop)})" for kind, start, stop in phases)
    conditions = " OR ".join(
        f"s.name GLOB '{marker} d={int(display_id)} *'" for marker in (CAPTURE, REGULAR, SKIP))
    rows = query(processor, path, f"""
        WITH phases(kind, start, stop) AS (VALUES {values})
        SELECT phases.kind, s.name, COUNT(*) AS events
        FROM phases JOIN slice s ON s.ts >= phases.start AND s.ts < phases.stop
        WHERE ({conditions})
        GROUP BY phases.kind, s.name
    """)
    if layer is None:
        raise RuntimeError("Unknown fixture layer")
    tx = query(processor, path, TRANSACTIONS.replace(
        'ORDER BY', f'WHERE t.layer_id={int(layer)} ORDER BY'))
    if not frames_by_number(tx, layer, begin, end):
        raise RuntimeError("Unknown buffer coverage or ambiguous frame identity")
    counts = summarize(rows, display_id)
    seen = set()
    for kind, start, stop in phases:
        frames = set(frames_by_number(tx, layer, start, stop))
        counts[kind][BUFFER] += len(frames - seen)
        seen.update(frames)
    return {"traceBounds": bounds, "traceHealth": loss, "layer": layer,
            "frameSource": "surfaceflinger.transactions", "counts": counts, "rawCounts": rows,
            "hwcOnlyOutput": "UNAVAILABLE"}


def summarize(rows, display_id):
    """Support archived HWUI receipts. Current live tests supply SF counts separately."""
    counts = {phase: {marker: 0 for marker in MARKERS} for phase in ("idle", "observation")}
    sampled_frames = {"idle": set(), "observation": set()}
    for row in rows:
        kind, name = row["kind"], row["name"]
        for marker in MARKERS:
            prefix = f"{marker} d={display_id} "
            if not name.startswith(prefix):
                continue
            if marker == BUFFER:
                match = re.fullmatch(r"l=(\d+) p=(\d+) f=(\d+)", name[len(prefix):])
                if not match:
                    raise RuntimeError(f"Invalid HWUI marker: {name}")
                if all(int(value) > 0 for value in match.groups()):
                    sampled_frames[kind].add(tuple(map(int, match.groups())))
            else:
                counts[kind][marker] += int(row["events"])
    for kind, frames in sampled_frames.items():
        counts[kind][BUFFER] = len(frames)
    return counts
