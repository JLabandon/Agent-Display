# Android 16 QPR2 源码审计

所有路径以 AOSP 根目录为基准。清单及两棵已审计源码的 SHA 见 [source-pins.json](environment/source-pins.json)。补丁保存 [frameworks/base](patches/frameworks-base.patch) 和 [frameworks/native](patches/frameworks-native.patch) 的完整 diff。

| 路径 | 固定源码调用点 | V1 接入 |
|---|---|---|
| `frameworks/base/services/core/java/com/android/server/display/` | `VirtualDisplayAdapter.VirtualDisplayDevice`、`DisplayDeviceRepository.onDisplayDeviceEvent`、`LogicalDisplayMapper`、`LogicalDisplay.configureDisplayLocked` | 新 adapter 注册到同一个 repository。LogicalDisplay 继续设置层栈、viewport、尺寸、投影，并向 SF 传递 Agent 输出位 |
| 同上 | `DisplayManagerService.configureDisplayLocked`、`getViewportType` | 复用 DMS 的虚拟 viewport 和触控路由，保留系统电源管理 |
| `frameworks/native/services/surfaceflinger/` | `SurfaceFlinger.processDisplayAdded`、`setupNewDisplayDeviceInternal`、`processDisplayChanged`、`addOutputsToRefreshArgs` | 现有虚拟设备建屏依赖 Surface，采用 T1。Agent 输出位随原 display flags 事务设置，周期性与 async cursor 输出跳过目标显示 |
| 同上 | `SurfaceFlinger.buildWindowInfos`、`captureDisplay`、`captureScreenCommon` | 保留 window info 管线和 SF 自带的 display token 捕获路径 |
| `frameworks/native/libs/gui/LayerState.cpp` | `DisplayState::sanitize` | display flag 事务要求现有 `ACCESS_SURFACE_FLINGER` 权限，普通设备仍走 DMS 同一写入点 |
| `frameworks/base/core/java/android/view/` | `ViewRootImpl.performTraversals`、`performDraw`、`registerCallbackForPendingTransactions`、`mergeWithNextTransaction` | 在绘制步骤加入 per-root gate。保留已有同步路径。通过帧相关 BLAST 事务的 commit callback 记录证据 |
| 同上 | `Display.getFlags`、`updateDisplayInfoLocked`、`IWindow.executeCommand` | 身份来自不可变的 display flags，挂起状态读取动态 DisplayInfo。系统窗口查询复用已有 one-way Binder 入口 |
| `frameworks/base/services/core/java/com/android/server/wm/` | `WindowState.getTouchableRegion`、`isSecureLocked`、`ActivityTaskSupervisor.isCallerAllowedToLaunchOnDisplay` | WMS 复制窗口状态，释放全局锁后才查询应用。App 启动复用 private display owner 检查 |
| `frameworks/base/core/java/android/window/ScreenCaptureInternal.java` | `captureDisplay`、`ScreenCaptureListener`、`ScreenshotHardwareBuffer` | 使用已有 capture path，按期限收结果，再在受控流程复制、关闭缓冲和编码 |
| `frameworks/base/services/core/java/com/android/server/input/InputShellCommand.java` | `MotionEvent.setDisplayId`、`InputManagerGlobal.injectInputEvent` | 复用正常 InputDispatcher 路径，增加会话授权及 revision gate |

## 复核边界

本机完成了上述源码逐点核对、补丁在固定提交上的前后向应用和 Java 语法解析。Soong 类型检查、SDK API 检查、JNI 和 SF 链接、SELinux/权限实际覆盖、以设备 trace 确认回执顺序，均列入 Linux 阶段。公开 API 的进程级 HWUI 探针运行在未打补丁的 AVD，没有参与 AgentDisplay 的系统绘制控制。

## 修订接入点

| 执行域 | 已核对的调用点 | 运行时待证据 |
|---|---|---|
| App 主线程 | View 的交互属性 setter、ViewRootImpl layout 和绘制 gate、IWindowSession 单向结构报告 | 按 display 迁移或重建 renderer 后的覆盖，RT 自有动画与复杂裁剪 |
| WM / DMS | InputMonitor 更新输入窗口事务之前复制结构，DMS 逻辑配置回调 | 已应用的 InputDispatcher 遮挡和 region 与 WMS 描述的偏差 |
| SF / JNI | BLAST callback 将 frame 与 SurfaceControl layer ID 关联。ScreenCaptureInternal 传递帧下界，SF 对实际截图快照检查，JNI 等待捕获 fence | JNI/AIDL 联编、目标镜像 BLAST frame 对齐、捕获 fence 与 pixel oracle 的关联 |
| 测量 | ViewRoot 记录实际 HWUI produced-buffer 回调。SF RenderSurface 记录受控 GPU 虚拟显示成功 queue。捕获代码报告实际快照 frame 与截图 buffer ID | HWC-only 输出、真实 imported bytes、线程 CPU 与分场景 trace |
| 传输 | Shell Binder 入口验证 caller，复制 fd 后移交 worker。控制与订阅限流。服务不持 WM/DMS 锁等待 PNG 或终端 | 断线、背压、耗尽、user switch 与在途释放的镜像实测 |
