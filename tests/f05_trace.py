"""Count attributable hardware frames and GPU output within complete guest-clock ranges."""
import csv
import io
import re
import subprocess

BUFFER = "AgentDisplay#bufferProduced"
REGULAR = "AgentDisplay#regularQueue"
CAPTURE = "AgentDisplay#captureRequested"
SKIP = "AgentDisplay#skipRegularOutput"
MARKERS = (BUFFER, REGULAR, CAPTURE, SKIP)


def query(processor, path, sql):
    text = subprocess.check_output(
        [processor, "query", "--quiet", "--format", "csv", str(path), sql], text=True)
    return list(csv.DictReader(io.StringIO(text)))


def count_trace(processor, path, display_id, phases):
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
        f"s.name GLOB '{marker} d={int(display_id)} *'" for marker in MARKERS)
    rows = query(processor, path, f"""
        WITH phases(kind, start, stop) AS (VALUES {values})
        SELECT phases.kind, s.name, COUNT(*) AS events
        FROM phases JOIN slice s ON s.ts >= phases.start AND s.ts < phases.stop
        WHERE ({conditions})
        GROUP BY phases.kind, s.name
    """)
    return {"traceBounds": bounds, "traceHealth": loss,
            "counts": summarize(rows, display_id), "rawCounts": rows,
            "hwcOnlyOutput": "UNAVAILABLE"}


def summarize(rows, display_id):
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
