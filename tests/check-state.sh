#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
base=${1:?Path to the patched frameworks/base tree}
jdk=${JAVA_HOME:?Set JAVA_HOME to JDK 17 or newer}
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
"$jdk/bin/javac" -d "$out" \
    "$base/services/core/java/com/android/server/display/AgentDisplayFacts.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayWindowEpoch.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayPhase.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayDemand.java" \
    "$base/services/core/java/com/android/server/display/AgentDisplayOptions.java" "$root/tests/OptionsCheck.java" \
    "$root/tests/PhaseCheck.java" \
    "$root/tests/DemandCheck.java" "$root/tests/FactsCheck.java"
"$jdk/bin/java" -cp "$out" com.android.server.display.PhaseCheck
"$jdk/bin/java" -cp "$out" com.android.server.display.DemandCheck
"$jdk/bin/java" -cp "$out" com.android.server.display.FactsCheck
"$jdk/bin/javac" -d "$out" "$base/core/java/android/view/AgentDisplayViewPolicy.java" "$root/tests/ViewCheck.java"
"$jdk/bin/java" -ea -cp "$out" android.view.ViewCheck
"$jdk/bin/java" -cp "$out" com.android.server.display.OptionsCheck
