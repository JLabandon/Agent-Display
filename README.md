# AgentDisplay Prototype V1

AgentDisplay is a research prototype for Android 16 QPR2. It gives an agent a logical display with its own windows and input routing. Supported hardware-accelerated View windows can suspend drawing while the display is idle. Pull requests and observed changes to widgets, windows, or display configuration can trigger a screenshot. The T1 implementation keeps an internal surface for SurfaceFlinger display setup and suppresses regular output composition for that display.

| Path | Contents |
| --- | --- |
| [patches/](patches/) | AOSP framework and SurfaceFlinger patches |
| [environment/source-pins.json](environment/source-pins.json) | Pinned manifest and source revisions |
| [runtime/](runtime/) | Python 3.10+ ADB client and asynchronous offline planner |
| [fixtures/](fixtures/) | Android test app and HWUI probe |
| [tests/](tests/) | Patch checks, host tests, device acceptance, and trace tools |
| [results/](results/) | Test records, screenshots, and derived measurements |

## Build and boot

Build on an x86-64 Linux host that meets the [AOSP build requirements](https://source.android.com/docs/setup/start/requirements). Boot the `userdebug` image on a host with KVM and the [Cuttlefish host packages](https://source.android.com/docs/devices/cuttlefish/get-started).

Run the following in Bash from the AgentDisplay checkout.

```bash
export AGENT_DISPLAY_REPO="$PWD"
mkdir -p ../aosp-agentdisplay
cd ../aosp-agentdisplay
bash "$AGENT_DISPLAY_REPO/build/preflight.sh" "$PWD" build
repo init -u https://android.googlesource.com/platform/manifest \
  -b android16-qpr2-release --partial-clone --clone-filter=blob:none
python3 "$AGENT_DISPLAY_REPO/environment/pin-manifest.py" "$PWD"
repo sync --no-manifest-update -c -j8
mkdir -p out/agentdisplay
repo manifest -r -o "$PWD/out/agentdisplay/resolved-manifest.xml"

bash "$AGENT_DISPLAY_REPO/patches/apply.sh" "$PWD" --check
bash "$AGENT_DISPLAY_REPO/patches/apply.sh" "$PWD" --apply
source build/envsetup.sh
lunch aosp_cf_x86_64_only_phone-aosp_current-userdebug
m -j16
bash "$AGENT_DISPLAY_REPO/build/preflight.sh" "$PWD" boot
launch_cvd --daemon --cpus=4 --memory_mb=8192
adb devices -l
```

Keep the resolved manifest with the build artifacts to reproduce the full source checkout.

## Run the prototype

Return to the AgentDisplay checkout. Set `ANDROID_SDK_ROOT` to an SDK with Android Platform 36 and Build Tools 36.0.0, and set `JAVA_HOME` to JDK 17 or newer. Use the ADB serial for the patched Cuttlefish guest.

```bash
export DEVICE_SERIAL="replace-with-test-device-serial"
bash fixtures/hwui/build.sh
adb -s "$DEVICE_SERIAL" install --no-incremental -r build/out/hwui/probe.apk

python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode loop --out build/out/loop
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode push --late-planner --out build/out/push
python3 tests/acceptance.py --serial "$DEVICE_SERIAL" --out build/out/acceptance-smoke
```

The loop checks that a real click acknowledgment matches the state encoded in the resulting screenshot. The Push demo exercises replacement of obsolete decisions by newer observations. Both demos use an offline planner.

## Verification status

Both patches passed forward and reverse application checks against the pinned sources. The 13 Python host tests passed. Two ordinary virtual-display probes on a stock Android 16 AVD produced screenshots whose encoded state matched an independent click acknowledgment. Full AOSP compilation, boot, and F01–F14 device acceptance are pending. See the [host test output](results/revision-validation/host-checks.txt) and [fixture results](results/revision-validation/fixture-oracle.json).

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```
