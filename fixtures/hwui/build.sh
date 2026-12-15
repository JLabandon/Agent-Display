#!/usr/bin/env bash
set -euo pipefail

fixture=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$fixture/../.." && pwd)
sdk=${ANDROID_SDK_ROOT:-"$HOME/Library/Android/sdk"}
jdk=${JAVA_HOME:-}
if [[ -z "$jdk" && -d "/Applications/Android Studio.app/Contents/jbr/Contents/Home" ]]; then
    jdk="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
fi
if [[ -z "$jdk" ]]; then
    echo "Set JAVA_HOME to a JDK 17+ installation" >&2
    exit 1
fi
tools="$sdk/build-tools/36.0.0"
out="$root/build/out/hwui"
mkdir -p "$out/classes" "$out/dex"
find "$out/classes" -type f -name '*.class' -delete
"$tools/aapt2" link -I "$sdk/platforms/android-36/android.jar" --manifest "$fixture/AndroidManifest.xml" -o "$out/unsigned.apk"
"$jdk/bin/javac" --release 11 -cp "$sdk/platforms/android-36/android.jar" -d "$out/classes" "$fixture"/src/dev/jlab/agentdisplay/tests/*.java
"$jdk/bin/jar" cf "$out/classes.jar" -C "$out/classes" .
JAVA_HOME="$jdk" "$tools/d8" --min-api 34 --lib "$sdk/platforms/android-36/android.jar" --output "$out/dex" "$out/classes.jar"
(cd "$out/dex" && zip -q "$out/unsigned.apk" classes.dex)
"$tools/zipalign" -f 4 "$out/unsigned.apk" "$out/aligned.apk"
if [[ ! -f "$out/debug.jks" ]]; then
    "$jdk/bin/keytool" -genkeypair -keystore "$out/debug.jks" -alias fixture -keyalg RSA \
        -validity 365 -storepass android -keypass android -dname 'CN=AgentDisplay local fixture'
fi
JAVA_HOME="$jdk" "$tools/apksigner" sign --ks "$out/debug.jks" --ks-pass pass:android \
    --out "$out/probe.apk" "$out/aligned.apk"
JAVA_HOME="$jdk" "$tools/apksigner" verify "$out/probe.apk"
