#!/usr/bin/env python3
"""Join fixture guest-clock phases to Perfetto running CPU time."""
import argparse
import csv
import re
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--processor", required=True)
    parser.add_argument("--trace", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("runs", nargs="+", type=Path)
    args = parser.parse_args()
    values = []
    for run in args.runs:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", run.name):
            raise ValueError("Unexpected run directory name")
        log = (run / "logcat.txt").read_text()
        marks = {int(p): (int(pid), int(ns)) for pid, ns, p in
                 re.findall(r"\(\s*(\d+)\): (\d+) phase ([123])$", log, re.MULTILINE)}
        for phase in (1, 2):
            pid, start = marks[phase]
            _, stop = marks[phase + 1]
            values.append(f"('{run.name}', {phase}, {pid}, {start}, {stop})")
    sql = """WITH phase(run, phase, pid, start, stop) AS (VALUES
    """ + ",\n    ".join(values) + """
    ), sf AS (
        SELECT DISTINCT p.pid
        FROM process p JOIN thread t USING(upid)
        WHERE p.name LIKE '%/surfaceflinger'
           OR (t.tid = p.pid AND t.name = 'surfaceflinger')
    ), attributed AS (
        SELECT phase.run, phase.phase, phase.stop - phase.start AS duration_ns,
          CASE
            WHEN p.pid IN (SELECT pid FROM sf) AND t.tid = p.pid THEN 'sf_main_systemwide'
            WHEN p.pid IN (SELECT pid FROM sf) AND t.name LIKE 'RenderEngine%' THEN 'render_engine_systemwide'
            WHEN p.pid = phase.pid AND t.tid = p.pid THEN 'app_main'
            WHEN p.pid = phase.pid AND t.name = 'RenderThread' THEN 'app_render_thread'
            WHEN p.pid = phase.pid AND t.name = 'ProbeSink' THEN 'sink_thread'
          END AS thread_group,
          MIN(s.ts + s.dur, phase.stop) - MAX(s.ts, phase.start) AS cpu_ns
        FROM phase
        JOIN sched s ON s.ts < phase.stop AND s.ts + s.dur > phase.start AND s.dur > 0
        JOIN thread t USING(utid)
        JOIN process p USING(upid)
        WHERE phase.start >= (SELECT start_ts FROM trace_bounds)
          AND phase.stop <= (SELECT end_ts FROM trace_bounds)
          AND (p.pid = phase.pid OR p.pid IN (SELECT pid FROM sf))
    )
    SELECT run, phase, thread_group, ROUND(SUM(cpu_ns) / 1e6, 3) AS cpu_ms,
           ROUND(SUM(cpu_ns) * 1000.0 / MAX(duration_ns), 3) AS cpu_ms_per_s
    FROM attributed WHERE thread_group IS NOT NULL
    GROUP BY run, phase, thread_group ORDER BY run, phase, thread_group
    """
    command = [args.processor, "query", "--quiet", "--format", "csv", str(args.trace)]
    rows = subprocess.check_output(command + [sql], text=True)
    result = list(csv.DictReader(rows.splitlines()))
    loss = subprocess.check_output(command + [
        "SELECT name, idx, severity, value FROM stats WHERE value > 0 AND severity IN ('error','data_loss')"
    ], text=True)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "trace-health.csv").write_text(loss)
    (args.out / "cpu-by-phase.csv").write_text(rows)
    if not result:
        raise RuntimeError("No sched data matched the guest phase timestamps")
    print(f"{len(result)} phase/thread groups")


if __name__ == "__main__":
    main()
