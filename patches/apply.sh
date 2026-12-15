#!/usr/bin/env bash
set -euo pipefail

tree=$(cd "${1:?Path to the Android 16 QPR2 AOSP tree is required}" && pwd)
mode=${2:---check}
git_bin=${GIT:-git}
here=$(cd "$(dirname "$0")" && pwd)
case "$mode" in
    --check|--apply) ;;
    *) echo "Use --check or --apply" >&2; exit 2 ;;
esac

for entry in base native; do
    project="frameworks/$entry"
    pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]]["commit"])' \
        "$here/../environment/source-pins.json" "$project")
    head=$("$git_bin" -C "$tree/$project" rev-parse HEAD)
    if [[ "$head" != "$pin" ]]; then
        echo "$project is at $head. Expected $pin" >&2
        exit 1
    fi
    if [[ -n $("$git_bin" -C "$tree/$project" status --porcelain) ]]; then
        echo "$project has local changes. Use a separate clean checkout" >&2
        exit 1
    fi
    "$git_bin" -C "$tree/$project" apply --check --whitespace=error "$here/frameworks-$entry.patch"
    echo "$project patch applies to $head"
done

if [[ "$mode" == "--apply" ]]; then
    "$git_bin" -C "$tree/frameworks/base" apply --whitespace=error "$here/frameworks-base.patch"
    if ! "$git_bin" -C "$tree/frameworks/native" apply --whitespace=error "$here/frameworks-native.patch"; then
        "$git_bin" -C "$tree/frameworks/base" apply --reverse "$here/frameworks-base.patch"
        exit 1
    fi
fi
