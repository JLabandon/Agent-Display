#!/usr/bin/env bash
set -euo pipefail

tree=${1:?AOSP build path required}
mode=${2:-build}
case "$mode" in
    build|boot) ;;
    *) echo "Use 'build' or 'boot'" >&2; exit 2 ;;
esac

if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
    echo "The selected AOSP target requires an x86_64 Linux host" >&2
    exit 1
fi
getconf GNU_LIBC_VERSION
df -h "$tree"
awk '/MemTotal/ {print}' /proc/meminfo
getconf _NPROCESSORS_ONLN
if [[ "$mode" == boot ]]; then
    test -r /dev/kvm && test -w /dev/kvm || {
        echo "Cuttlefish boot requires read/write access to /dev/kvm" >&2
        exit 1
    }
    id
fi
