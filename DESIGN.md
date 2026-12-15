# V1 实现和接口

## 显示和渲染

```mermaid
flowchart TD
  C["ADB 客户端"] --> S["AgentDisplayService"]
  S --> D["AgentDisplayAdapter"]
  D --> W["逻辑显示与窗口"]
  S --> V["ViewRoot 帧证据"]
  W --> F["SurfaceFlinger"]
  V --> F
  F --> S
```

`AgentDisplayAdapter` 为每个会话创建一个 private、trusted、own-content-only 的逻辑显示设备，保留独立输入 viewport，显示移除时销毁该显示的任务。运行态和输入继续走 DMS、WMS、ATMS、InputDispatcher 现有路径。窗口焦点按显示作用域管理，系统常规电源状态仍生效。T1 的 ImageReader 保留建屏需要的 Surface，原型从未持续读取它。SF 的 Agent 标记阻止这个显示加入常规输出列表，layer transaction 和输入窗口信息仍由原管线处理。

`FLAG_AGENT_RENDER_SUSPENDED` 随逻辑显示状态分发。ViewRoot 跳过允许延迟的空闲硬件 draw，保留布局、输入和业务更新。首帧、WMS/BLAST 同步、待合并事务等必要工作可继续。软件绘制、SurfaceView、TextureView 和 WebView 走常规生产，观察会带相应降级证据。这个判断只作用于目标 ViewRoot，所以同进程普通屏拥有独立 gate。RenderThread 自有动画、系统合成层、部分不可识别的自定义 GPU producer 需要在启动环境中测量剩余工作。

每个观察持有一个 demand。首个 demand 启用目标显示绘制，最后一个 demand 完成后回到空闲策略。ViewRoot 帧请求经过 app 线程，强制绘制，将 commit listener 合入指定 BLAST frame，要求 HWUI 回报 produced buffer，等待 SF transaction committed 回执。基于 SF display token 的捕获请求在这些回执之后发出。元数据记录实际回执和时间。该证据是原生 View 路径的因果下界，需在启动环境用 trace 和夹具像素状态验证。独立 producer、自定义 Accessibility node provider 和无回执窗口降级为 `UNVERIFIED`，默认 gate 拒绝以此为输入来源。

## 观察与输入顺序

Pull 和 Push 调用同一个生产器。捕获前后采样交互状态。同一操作最多两次捕获尝试，带总期限。观察保存捕获时 revision，Push 另保存对应的 event revision。捕获期间发生可见版本变动会重试并可能返回 `UNSTABLE`。

| 比较项 | 原型数据 | 覆盖边界 |
|---|---|---|
| Widget | 当前目标窗口的原生 View 树，比较可交互属性、enabled、裁剪后 bounds、parent/child 路径和 view ID | 不读取文本。无可用 View 树或虚拟 Accessibility 节点时记录未知 |
| Window | WMS 可见窗口顺序、frame、touchable region、focus、input flags 和 window type | Touch occlusion 的详细 InputDispatcher policy 仍需真机核对 |
| Display | 逻辑宽高、rotation、density 和电源状态 | 图像与输入使用逻辑像素坐标 |

订阅首次采样建立基线。后台命令约每 100 ms 采样，观察请求与动作入口也会采样。每个确认的 revision 可产生独立 Push。订阅忙于生产图片时持续变化可能跨过采样边界。其间未采到的瞬时状态无法回放。未被新一轮采样确认的变化不会增加 revision。32 项滚动历史保留已确认事件，追不上时显式返回 overflow。图片较晚时同时携带 `eventRevision` 和 `interactionRevisionAtSnapshot`。渲染完成前发生的旧动作可以由 service gate 拒绝。gate 检查与 InputDispatcher 实际派发之间仍存在竞争窗口。

`act` 注入目标 display ID 的触摸事件。捕获请求接收本会话已完成的 `afterActionId`。InputDispatcher 完成回执表示输入事件完成派发，任务成功由测试夹具 ACK 和截图共同验收。原型 CLI 支持 tap、swipe 和受限的 ASCII 键盘输入。Fixture 和 WMS 能采集窗口变化，IME、手势、键盘文字输入、旋转和多显示回归的覆盖待 Linux 验收。

## 权限、生命周期与传输

- 研究命令仅在 debuggable 镜像接受 ADB shell UID。会话以随机 generation、随机 owner token、当前 Android 用户和设备逻辑 ID 绑定。它以 ADB shell 用户域为信任边界。
- 同物理机的其他授权 ADB shell 共享 UID。令牌文件由 CLI 以 `0600` 创建，命令结果和仓库数据不保存令牌。应用侧窗口查询由 system UID 发起且匹配 AgentDisplay ID。
- Launch 经过标准 `am start --user … --display …` 私屏 owner 校验。SF 捕获使用目标 token，并依赖 WMS secure/policy 检查、保护内容策略及 SF 返回的安全层信息。截图缓冲区在编码或失败后关闭。
- 会话最多 4 个，每屏最多 4 个生产 demand、1 个订阅、每次最多 16 个可见窗口。窗口 RPC 使用受限 pipe 和期限，PNG 上限 16 MiB。长期订阅占用一个 shell 调用，事件输出走流式背压，每帧 transport 写入期限为 5 秒。
- 显式 `release` 移除显示并关闭内部 reader。ADB 消失时，后续流 I/O 错误或最长 120 秒的订阅期限结束订阅。空闲会话由五分钟租约回收。用户切换与 display removal 也由租约检查路径清扫。

### 线上格式

Create、Status、Act 和 Release 返回 JSON。Pull/Subscribe 使用大端序双 `uint32` 头，随后依次是 UTF-8 元数据和 PNG。头部两个数值分别是元数据字节数和图片字节数。READY、失败帧的图片长度为 0。目标字段包含 `displayId`、`generation`、`captureLocator`、尺寸、旋转和逻辑坐标系。计时字段为 guest `elapsedRealtimeNanos`。Host 丢弃决策使用独立的 host monotonic 时钟。
