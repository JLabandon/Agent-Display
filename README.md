# AgentDisplay Prototype V1

面向 Android 16 QPR2 的 AOSP 原型。独立 AgentDisplay 保持逻辑显示、窗口和输入路径。空闲时挂起受支持窗口的绘制，Pull 和 Push 按需生成屏幕图像。实现采用 T1，每屏保留一个 SF 建屏所需的内部辅助 Surface。

[实现与接口](DESIGN.md) · [源码审计](SOURCE_AUDIT.md) · [Linux 构建与迁移](environment/LINUX_BUILD.md) · [本机实验报告](AgentDisplay_Prototype_V1_Report.md)

| 目录 | 内容 |
|---|---|
| `patches/` | `frameworks/base` 和 `frameworks/native` 的固定版本补丁 |
| `runtime/` | Python 3.10+ 的 ADB CLI、离线定时决策演示 |
| `fixtures/` | 普通 VD 基线、HWUI 探针、独立原生 View 夹具 |
| `tests/` | 补丁核验、传输单测、设备基线、Perfetto 和系统验收脚本 |
| `results/` | 本机实测原始记录和派生表 |

## 补丁系统

按 [Linux 构建与启动](environment/LINUX_BUILD.md) 生成并启动匹配的 Cuttlefish `userdebug`。保持 ADB shell UID 2000。运行夹具构建需要 Android SDK Platform 36、Build Tools 36.0.0 和 JDK 17 或以上。

```bash
export ADB=adb
export DEVICE_SERIAL="CVD_SERIAL"
export ANDROID_SDK_ROOT="$HOME/Android/Sdk"
export JAVA_HOME="/usr/lib/jvm/java-21-openjdk-amd64"
bash fixtures/hwui/build.sh
"$ADB" -s "$DEVICE_SERIAL" install --no-incremental -r build/out/hwui/probe.apk

python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode loop --out build/out/loop
python3 runtime/demo.py --serial "$DEVICE_SERIAL" --mode push --out build/out/push
python3 tests/system_smoke.py --serial "$DEVICE_SERIAL" --out build/out/system-smoke
```

Loop 使用真实截图、设备输入和 Act 后 Pull。Push 在夹具按钮移动后收取合并的事件与新图，丢弃旧的离线决策并点击新位置。两个演示均使用固定时间的本地决策，调用 Gemini 的次数为 0。

### CLI

所有命令需要指定 ADB 序列号。创建时生成权限为 `0600` 的 handle 文件，文件内的令牌只用于该显示会话。正常退出时用 `release` 释放，未释放的会话会在租约过期后清理。

```bash
client=(python3 runtime/agentdisplay.py --serial "$DEVICE_SERIAL" --handle ./demo.handle.json)
"${client[@]}" create
"${client[@]}" launch dev.jlab.agentdisplay.tests/.Workload
"${client[@]}" status
observation=$("${client[@]}" pull --output build/out/observations)
observation_id=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["observationId"])' <<<"$observation")
action=$("${client[@]}" act 360 640 --source "$observation_id")
action_id=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["actionId"])' <<<"$action")
"${client[@]}" pull --after "$action_id" --output build/out/observations
"${client[@]}" subscribe --seconds 20 --output build/out/observations
"${client[@]}" release
```

`subscribe` 可在第二个终端用同一 handle 运行。第一条控制记录为 `READY`。后续每个成功 Push 在同一个 transport frame 里包含事件元数据与 PNG。CLI 将 PNG 写入指定目录并输出 JSONL。

### 回归与本机基线

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
bash tests/check-patches.sh <pinned-frameworks-base> <pinned-frameworks-native>
python3 tests/vd_baselines.py --serial "$DEVICE_SERIAL" --scene W2 --low-hz 30
python3 tests/hwui_probe.py --adb "$ADB" --serial emulator-5554 --avd Mobile-Agent-test --refresh 30
```

本机证据来自 Android 16 Google Play AVD，加载了测试 APK。系统补丁的 Soong 全量编译、镜像启动和 F01–F14 验收留待 Linux 环境。分阶段状态见[实验报告](AgentDisplay_Prototype_V1_Report.md)。Perfetto 采集用 `bash tests/trace.sh "$DEVICE_SERIAL" build/out/baselines.perfetto-trace`，在另一终端运行负载并用 `tests/trace_summary.py` 对齐 guest 时钟。
