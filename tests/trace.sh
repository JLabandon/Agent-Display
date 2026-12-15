#!/usr/bin/env bash
set -euo pipefail

serial=${1:?Test device ADB serial required}
output=${2:?Local trace destination required}
root=$(cd "$(dirname "$0")/.." && pwd)
adb_bin=${ADB:-adb}
remote="/data/misc/perfetto-traces/agentdisplay-$(date -u +%Y%m%dT%H%M%SZ)-$$.perfetto-trace"
cleanup() {
    "$adb_bin" -s "$serial" shell rm -f "$remote" >/dev/null 2>&1 || true
}
trap cleanup EXIT
"$adb_bin" -s "$serial" shell -T perfetto --txt -c - -o "$remote" \
    < "$root/configs/agentdisplay-perfetto.pbtxt"
"$adb_bin" -s "$serial" pull "$remote" "$output"
test -s "$output"
