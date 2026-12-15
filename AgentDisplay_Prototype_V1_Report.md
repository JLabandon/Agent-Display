# AgentDisplay Prototype V1 实验报告

**记录日期** 2026-12-16（上海时间）。原始目录后缀使用 UTC。

## 1. 源码、设备和验证阶段

| 项目 | 记录 |
|---|---|
| 源码 | Android 16 QPR2。manifest `ee1f70e8abb9a6ef756469c3bbdea490e0a656cd`，frameworks/base `45034f0663f960d9ee5fb0a101a4732b71f6e2f4`，frameworks/native `fcbde2bcff56ca1d7bec9cabf8bdca5e288bf103` |
| 原型形态 | T1。独立 AgentDisplay adapter/device、ViewRoot 按屏绘制许可、SF capture-only 标记、统一 Pull/Push、ADB Runtime。T0 sink-free 实现尚无 |
| 测试主机 | Apple Silicon macOS，约 102 GiB 可用磁盘 |
| 运行设备 | `Mobile-Agent-test`，`emulator-5554`，Android 16，arm64，Google Play `user`，`ro.debuggable=0` |
| 设备 fingerprint | `google/sdk_gphone64_arm64/emu64a:16/BE2A.250530.026.D1/13818094:user/release-keys` |
| 夹具 | 同一 APK 含原生 W1/W2/W3 负载和独立的公开 HWUI 探针；目标显示 720 × 1280、320 dpi |
| 本机检查 | 两个补丁在固定源码上正向应用与反向恢复均通过。12 个修改的 Java 源文件通过语法解析，5 项 Python 传输单测通过，APK 构建、签名、安装和设备基线实测完成 |
| Linux 阶段 | Soong 编译、Cuttlefish 启动与补丁系统功能验收等待 Linux 环境。本机 AgentDisplay 系统观察请求数为 0 |
| 模型 | 本次运行没有 Gemini API 调用。Runtime 演示使用本地定时决策 |

[补丁与源码审计](SOURCE_AUDIT.md) · [Linux 构建说明](environment/LINUX_BUILD.md) · [每次尝试的 CSV](results/derived/attempts.csv)

## 2. 普通虚拟显示基线

B0 使用正常 VD、持续 drain。B1 请求低刷新率，表中列的是应用读到的显示 mode。B2 在 Think 期间 detach 输出 Surface，恢复时等待目标屏 ON、sink 新帧和目标 input window 证据后再输入。Think 计时由 guest 夹具 phase 标记计算，包括切换请求附近的边界时间。每格列一次实际运行，W2 的主表取与 65 秒 trace 对应的那轮。预检和其他轮次均保留在 CSV。

| 场景 | 策略 | 报告 mode Hz | Think 时长 s | 业务 tick | sink 图像 | 暂停 / 停止 | 恢复或继续后的点击 ACK |
|---|---|---:|---:|---:|---:|---:|---:|
| W1 静态交互 | B0 | 60 | 4.073 | 39 | 19 | 0 / 0 | 1 |
| W1 静态交互 | B1 | 30 | 4.061 | 39 | 12 | 0 / 0 | 1 |
| W1 静态交互 | B2 | 60 | 4.133 | 3 | 5 | 1 / 1 | 1 |
| W2 视觉更新 | B0 | 60 | 4.316 | 42 | 44 | 0 / 0 | 1 |
| W2 视觉更新 | B1 | 30 | 4.157 | 107 | 49 | 0 / 0 | 1 |
| W2 视觉更新 | B2 | 60 | 4.138 | 8 | 6 | 1 / 1 | 1 |
| W3 固定种子异步移动 | B0 | 60 | 4.050 | 39 | 22 | 0 / 0 | 1 |
| W3 固定种子异步移动 | B1 | 30 | 4.059 | 39 | 11 | 0 / 0 | 1 |
| W3 固定种子异步移动 | B2 | 60 | 4.142 | 3 | 6 | 1 / 1 | 1 |

W3 对初始位置和移动后的候选位置分别发一次真实 tap，表中 ACK 是实际回调次数。W2 夹具请求 33 ms 更新间隔，实际处理的业务 tick 见表。所有成功记录留有目标 native display 的 PNG。

1 Hz W2 探针先于主表执行。显示 mode 为 1 Hz，Think 阶段 4.218 s、112 次业务 tick、0 次 sink 图像、0 次暂停和停止，后续点击 ACK 1 次，独立截图返回了 720 × 1280 PNG。主表采用 30 Hz 配置，W2 单独复测也读到 28 帧／4.269 s。B0、B1、B2 的逐轮原始日志和 phase 2 数值见 [attempts.csv](results/derived/attempts.csv)。

## 3. B3 公开 HWUI drawing toggle

每轮启用绘制、关闭绘制、恢复绘制各测一次，三个阶段各发出一次真实 tap。逻辑 tick、View `onDraw` 回调和 ImageReader 读到的图像分别计数。后两轮使用加入 W1/W2/W3 的最终 fixture APK。前两轮使用默认刷新率。第三轮请求 30 Hz，应用报告 mode 为 30 Hz。

| UTC run | 绘制 | 时长 s | 业务 tick | onDraw | sink 图像 | 点击 ACK | onPause / onStop |
|---|---|---:|---:|---:|---:|---:|---:|
| 20:09:50 | 开启 | 3.259 | 73 | 80 | 83 | 1 | 0 / 0 |
| 20:09:50 | 关闭 | 2.681 | 74 | 105 | 1 | 1 | 0 / 0 |
| 20:09:50 | 恢复 | 2.720 | 79 | 86 | 91 | 1 | 0 / 0 |
| 20:30:10 | 开启 | 2.959 | 65 | 72 | 76 | 1 | 0 / 0 |
| 20:30:10 | 关闭 | 2.741 | 77 | 108 | 1 | 1 | 0 / 0 |
| 20:30:10 | 恢复 | 2.670 | 77 | 84 | 88 | 1 | 0 / 0 |
| 20:36:24 | 开启 | 2.722 | 76 | 85 | 39 | 1 | 0 / 0 |
| 20:36:24 | 关闭 | 2.751 | 78 | 108 | 1 | 1 | 0 / 0 |
| 20:36:24 | 恢复 | 2.740 | 79 | 86 | 31 | 1 | 0 / 0 |

第一次尝试于 20:08:59 UTC 结束在 host 的 `logcat -T` 参数解析，采集阶段尚未开始。后续按夹具 PID 取日志。公开 HWUI 开关作用域为当前夹具进程。

[首轮记录](results/raw/B3-20261215T200950Z/summary.csv) · [复测记录](results/raw/B3-20261215T203010Z/summary.csv) · [30 Hz 记录](results/raw/B3-20261215T203624Z/summary.csv)

## 4. Perfetto 和 CPU

采集配置 65 秒，原始文件 15,995,164 字节。本机原始 trace 位于 `build/out/vd-smoke.perfetto-trace`。数据由 Perfetto `sched` slice 与同一 guest 的 phase 时间戳求交集得到。SF main 和 RenderEngine 是系统范围线程，app main、RenderThread 和 sink 按夹具 PID 归属。Trace Processor 的非零 error/data-loss 统计无记录。

**W2 Think 阶段 CPU ms/s**

| 策略 | App main | App RenderThread | SF main 全系统 | RenderEngine 全系统 | Sink thread |
|---|---:|---:|---:|---:|---:|
| B0 60 Hz | 54.644 | 653.750 | 21.576 | 333.567 | 7.326 |
| B1 30 Hz | 24.856 | 168.675 | 14.440 | 41.740 | 1.289 |
| B2 detach | 3.239 | 11.644 | 3.480 | 9.121 | 0.259 |

[按 phase 的 CPU 明细](results/derived/trace-20261215T202654Z/cpu-by-phase.csv) · [采集元数据与 SHA-256](results/derived/trace-20261215T202654Z/trace.json) · [丢失统计](results/derived/trace-20261215T202654Z/trace-health.csv)

## 5. 补丁系统验收状态

| 验收项 | 代码和可运行工具 | 实机状态 |
|---|---|---|
| F01 独立挂载与 App 启动 | 独立 adapter、logical ID、capture locator、CLI `create/launch` | 等待补丁镜像 |
| F02–F04 连续性与输入 | 夹具 STARTED 工作循环、真实 ACK 和平台 tap/swipe/text 路径。B0–B3 数据见上 | 普通 VD 与公开 HWUI 实测完成。AgentDisplay 待测 |
| F05 scoped 像素生产和常规输出 | ViewRoot gate、SF capture-only 分支及 trace marker | AgentDisplay 待测，gralloc/GPU 数据缺测 |
| F06 Pull freshness | BLAST commit、捕获前后 revision、`afterActionId`，循环验收脚本 | 等待补丁镜像 |
| F07–F10 Push 与旧动作竞争 | Widget/Window/Display 样本比较、自动图像合并交付、受限历史和 action revision gate | 等待补丁镜像。采样间隔间的瞬时变化缺测 |
| F11–F12 安全、释放、普通屏回归 | 目标 UID/用户/令牌校验、租约、secure 检查、释放与 transport 超时。已提供部分机器验收命令 | 等待补丁镜像。公开 AVD 夹具通过 force-stop 回收 VD |
| F13–F14 多显示和普通 App | 单服务管理至多 4 屏、2 屏隔离 smoke、原生 Settings smoke、独立 producer 降级状态 | 等待补丁镜像 |

本报告样本为工程 smoke。Pull/Push latency、实际 SF latch、regular-output 与离屏绘制次数、gralloc/GPU、旧 action 窗口和模型费用均无 AgentDisplay 实机样本。下一阶段运行命令、默认 deadline 和帧证据定义见 [README.md](README.md) 和 [DESIGN.md](DESIGN.md)。
