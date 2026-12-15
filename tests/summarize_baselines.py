#!/usr/bin/env python3
"""Materialize one table for all baseline phases and incomplete attempts."""
import argparse
import csv
import json
from pathlib import Path
import re


def summarize(raw):
    for run in sorted(path for path in raw.iterdir() if (path / "environment.json").is_file()):
        env = json.loads((run / "environment.json").read_text())
        variant = env.get("variant", "B3")
        metadata = dict(run=run.name, variant=variant, sha256_apk=env["apk_sha256"],
                        scene=env.get("scene", "public-HWUI"))
        summary = run / "summary.csv"
        if not summary.exists():
            yield dict(metadata, status="INCOMPLETE")
            continue
        log = (run / "logcat.txt").read_text()
        modes = re.findall(r" modeMilliHz (\d+)", log)
        with summary.open() as source:
            for row in csv.DictReader(source):
                yield dict(metadata, status="MEASURED",
                           reported_mode_hz=int(modes[-1]) / 1000 if modes else "",
                           phase=row["phase"], drawing_enabled=row.get("drawing_enabled", ""),
                           seconds=row.get("seconds", row.get("duration_s")),
                           business_ticks=row.get("business", row.get("ticks")),
                           on_draw_callbacks=row.get("draws", ""), sink_images=row["sink"],
                           ack=row["ack"], pause=row["pause"], stop=row["stop"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("output", type=Path)
    opts = parser.parse_args()
    rows = list(summarize(opts.raw))
    if not rows:
        parser.error("No baseline attempts found")
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with opts.output.open("w") as file:
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
