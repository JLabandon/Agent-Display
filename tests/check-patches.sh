#!/usr/bin/env bash
set -euo pipefail

base=${1:?Path to the pinned frameworks/base checkout}
native=${2:?Path to the pinned frameworks/native checkout}
git_bin=${GIT:-git}
here=$(cd "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -f "$scratch/base" "$scratch/native"; rmdir "$scratch"' EXIT
for project in base native; do
    if [[ "$project" == base ]]; then
        tree=$base
    else
        tree=$native
    fi
    expected=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["frameworks/"+sys.argv[2]]["commit"])' \
        "$here/environment/source-pins.json" "$project")
    [[ $("$git_bin" -C "$tree" rev-parse HEAD) == "$expected" ]]
    patch="$here/patches/frameworks-$project.patch"
    export GIT_INDEX_FILE="$scratch/$project"
    "$git_bin" -C "$tree" read-tree "$expected"
    preimage=$("$git_bin" -C "$tree" write-tree --missing-ok)
    "$git_bin" -C "$tree" apply --check --cached --whitespace=error "$patch"
    "$git_bin" -C "$tree" apply --cached --whitespace=error "$patch"
    test "$("$git_bin" -C "$tree" write-tree --missing-ok)" != "$preimage"
    "$git_bin" -C "$tree" apply --cached --reverse "$patch"
    test "$("$git_bin" -C "$tree" write-tree --missing-ok)" == "$preimage"
    echo "frameworks/$project forward and reverse patch checks passed ($expected)"
done
