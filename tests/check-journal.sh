#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
base=${1:?Path to the patched frameworks/base tree}
jdk=${JAVA_HOME:?Set JAVA_HOME to JDK 17 or newer}
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
"$jdk/bin/javac" -d "$out" \
    "$base/services/core/java/com/android/server/display/AgentDisplayJournal.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayFacts.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayWindowEpoch.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayPhase.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayDemand.java" \
    "$root/tests/JournalCheck.java" "$root/tests/PhaseCheck.java" \
    "$root/tests/DemandCheck.java" "$root/tests/FactsCheck.java" "$root/tests/CaptureHistoryCheck.java"
"$jdk/bin/java" -cp "$out" com.android.server.display.JournalCheck
"$jdk/bin/java" -cp "$out" com.android.server.display.PhaseCheck
"$jdk/bin/java" -cp "$out" com.android.server.display.DemandCheck
"$jdk/bin/java" -cp "$out" com.android.server.display.FactsCheck
"$jdk/bin/java" -cp "$out" com.android.server.display.CaptureHistoryCheck | python3 "$root/tests/capture_history.py"
