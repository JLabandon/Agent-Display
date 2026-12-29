#!/usr/bin/env bash
set -euo pipefail

serial=${1:?Patched test-device serial required}
out=${2:?New local output directory required}
processor=${3:?Path to the Perfetto Trace Processor CLI required}
root=$(cd "$(dirname "$0")/.." && pwd)
runner=(python3 "$root/tests/acceptance.py" --serial "$serial" --trace-processor "$processor" "${@:4}")
[[ ! -e "$out" ]] || { echo "Output directory already exists" >&2; exit 1; }
mkdir -p "$out"
if ! "${runner[@]}" --cases F01 --out "$out/preflight"; then
    exit 1
fi
failed=0
run() {
    local label=$1
    shift
    "${runner[@]}" --out "$out/$label" "$@" || failed=1
}
run core --repeat 5 --cases F01 F03 F04 F08 F09 F10 F11 F12 F14
run trace --repeat 5 --cycles 12 --cases F05
for scene in W1 W2 W3; do
    run "$scene" --repeat 5 --cycles 12 --cases F02 --scene "$scene"
    run "$scene-pull" --repeat 5 --cycles 12 --cases F06 --scene "$scene"
done
for change in move disable remove popup ime rotation; do
    run "$change" --repeat 5 --cases F07 --change "$change"
done
for slots in 2 4; do
    run "screens-$slots" --repeat 5 --cases F13 --displays "$slots"
done
exit "$failed"
