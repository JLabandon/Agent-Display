#!/usr/bin/env python3
"""Pin the manifest and both modified projects in a newly initialized repo tree."""
import argparse
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as xml


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path)
    opts = parser.parse_args()
    pins = json.loads(Path(__file__).with_name("source-pins.json").read_text())
    repo = opts.tree / ".repo"
    manifests = repo / "manifests"
    local = repo / "local_manifests"
    if not manifests.is_dir():
        parser.error("Run repo init in the target AOSP directory first")
    destination = local / "agentdisplay-v1.xml"
    content = xml.Element("manifest")
    for path in ("frameworks/base", "frameworks/native"):
        xml.SubElement(content, "extend-project", name="platform/" + path, path=path,
                       revision=pins[path]["commit"], upstream="refs/heads/" + pins[path]["branch"])
    xml.indent(content, space="  ")
    manifest_text = xml.tostring(content, encoding="unicode") + "\n"
    if destination.exists() and destination.read_text() != manifest_text:
        parser.error("Existing AgentDisplay local manifest differs")
    if subprocess.check_output(["git", "-C", str(manifests), "status", "--porcelain"]).strip():
        parser.error("The manifest checkout contains local changes")
    subprocess.run(["git", "-C", str(manifests), "checkout", "--detach",
                    pins["manifest"]["commit"]], check=True)
    local.mkdir(exist_ok=True)
    destination.write_text(manifest_text)


if __name__ == "__main__":
    main()
