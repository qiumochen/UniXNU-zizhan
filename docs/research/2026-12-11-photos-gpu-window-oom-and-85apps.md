# 81 款应用实机里程碑与实机 klog 捕获的三大图形栈真因复盘（Photos GPU OOM / Spotlight 1D IOSurface / MTLArchitecture）

日期：2026-12-11（UTC+8）  
适用分支：`wip/2026-12-06-fix-cb-cm-wifi`（基于 `main` `c52aa60`）  
关联总台账：[DAILY_USE_BACKLOG.md](../progress/DAILY_USE_BACKLOG.md)（`DU-371` / `DU-394` / `DU-395` / `DU-396` / `DU-400`）  
关联文档：[APP-COMPAT-MATRIX.zh.md](../APP-COMPAT-MATRIX.zh.md)、[COMPAT-FIXES-INDEX.zh.md](../COMPAT-FIXES-INDEX.zh.md)、[USB-A Fastboot 取证复盘](2026-12-11-usb-fastboot-forensics.md)

---

## 一、背景与里程碑总览

在完成 **44.4 分钟纯静置冷静窗**（`uptime_s=2663`，零重负载 ADB）后，本轮无人值守实机波次（`DU-371`，`out/phase17-v18-silent` + `fix-phase16-v63-64g`，100% 静音 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`）连续第 2 次通过 `pre_reset_dwc3_direct` 在**零物理线缆拔插**条件下直入 Fastboot 并自动回落 Android（`WAIT_ANDROID PASS 72.9 s`）。

本轮单次引导达成以下实机里程碑，同时通过完整 `1.98 MiB` 内核日志捕获了 3 个此前仅在重多任务与长期系统运行中才会暴露的深层图形栈真实缺陷：

| 维度 | 实机实证结果 |
| --- | --- |
| **第三方纯原生侧载装机** | 第 15–17 批 **15/15** 款纯原生开源 IPA 首次直装全部 `MIInstallerClient ok=1`，机内已装应用数突破 **81 款**（累计 **65 款**目视截屏 `DEVICE_RENDER_PASS`） |
| **新增目视渲染代表应用** | `LiLite`（原生中文 B 站视频客户端）、`BatteryInfo`（真实中文电池健康 `4500 mAh / 3450 mAh / 32.30 °C / 4.40 V`）、`Antoine`（实时采集 1,469 条系统日志）、`winston`、`ForgeSign`、`BatSign`、`MetalHUDLauncher`、`WDBRemoveThreeAppLimit` |
| **原版相机双轨录制** | 原版 `Camera.app` 实机稳定进入 `REC 5.6s · 1x 主摄 · 65 帧`（~11.6 fps，零 VPU 软件直通双轨 MJPEG + 48 kHz LPCM） |
| **零物理拔插冷静窗因果闭环** | 连续第 2 次满 ≥40 分钟静置冷静窗直入 Fastboot 成功（`2t141glz` 56m PASS + `q2svk2xj` 44.4m PASS vs `k_jbvo6l` 重负载 ADB 后 2m FAIL） |

---

## 二、真因一：重多任务下 `Photos.app` 落入 `64 MiB` 槽位触发 Metal 纹理 OOM

### 1. 实机现场证据
在连续拉起 18 个第三方应用后打开原生 `Photos.app` 时，虽然 `_MTLDevice -limits`（`16384×16384`）与 5/5 VisionKit/MPS 守卫全部正常命中（`0.000x0.000 = 0`、`NSSetM nil = 0`），且已渲染出 14 项图库缩略图，但随即在 `klog` 中爆发 22 次 `OutOfMemory(Device)`：

```text
PONG ADRENO: client Photos slot 21 window 64 MiB
2026-12-11 12:24:38.275 Photos[300:3408] native-metal: texture refused: texture: OutOfMemory(Device)
2026-12-11 12:24:39.429 Photos[300:3408] native-metal: texture over buffer refused: OutOfMemory(Device)
PONG ADRENO: client Photos closed slot 21 peak 63 of 64 MiB
```

### 2. 源码根因
在 `drivers/PongAdreno/submit/ZizhanGpuWindows.h` 中，26 个不相交 32-bit GPU VA 窗口布局为：
- `slot 0..3`：`768 / 512 / 384 / 256 MiB`
- `slot 4..7`：`4 × 128 MiB`
- `slot 8..25`：`18 × 64 MiB`

此前 `Photos` 被归入 `KindOther`，其槽位分配顺序 `kOrderOther` 将全部 18 个 `64 MiB` 槽位（`8..25`）排在前面、`256 MiB`（`slot 3`）排在最后。因此当系统中仅运行少量进程时，`Photos` 或能避开瓶颈；一旦后台活跃进程较多，`Photos` 被迫落入 `slot 21`（仅 `64 MiB`），14 张缩略图 + 全屏解码纹理立刻撑爆至 `63/64 MiB` 触发设备 OOM，而 **`256 MiB` 的 `slot 3` 始终空闲浪费**。

### 3. 最小安全修复（合入 `gpu-v19` / `gpu-v20`）
在 `drivers/PongAdreno/submit/ZizhanGpuWindows.h` 新增 `KindHeavy = 4`：
- 仅精确匹配高显存原生前台应用：`Photos`、`MobileSlideShow`、`Maps`（保持 `PhotosPoster`、`PhotosReliveWidget` 等后台扩展仍归 `KindLight` 64 MiB，`Camera` 留在 `KindOther` 避免与 `Maps` 争槽）；
- `kOrderHeavy` 优先分配 `slot 3 (256 MiB)` → `slot 4..7 (128 MiB)` → `slot 2/1` → `8..25`；
- 在 `tools/zizhan/tests/zizhan-gpu-windows.cpp` 新增 `check_photos_256m_multitask_isolation()`，完整复现 18 个三方应用常驻后打开 `Photos` 稳定获得 `slot 3 (256 MiB)` 且零泄漏。

---

## 三、真因二：`Spotlight[285]` 因 `MiniIOSurface` 拒绝 1D `21504×1 L008` 线性缓冲触发 `SIGABRT`

### 1. 实机现场证据
`Spotlight[285]` 运行 408 秒后崩溃前 1 毫秒在 `klog` 留下精确失败记录：

```text
MiniIOSurface: create failed 0xe00002c2: 21504x1 format 0x4c303038 alloc 0
com.apple.xpc.launchd ... (UIKitApplication:com.apple.Spotlight [285]) exited due to SIGABRT
```

### 2. 源码根因
`0x4c303038` 为 FourCC `'L008'`（8-bit 单通道线性缓冲），`21504 × 1` 仅需 **21.5 KiB** 内存（常见于 CoreText / CoreGraphics 字形线性缓存或索引块）。然而 `iokit/Kernel/MiniIOSurface.cpp` 中的 `surfaceCreate()` 将 2D 纹理单边上限 `MINISURF_MAX_DIMENSION`（`16384`）无差别套用在 `height == 1` 的 1D 线性缓冲上，直接返回 `kIOReturnBadArgument (0xe00002c2)`，导致 `Spotlight` 断言中止。

### 3. 最小安全修复（XNU 补丁 `0057-zizhan-minisurf-1d-width.patch`，合入 `gpu-v20`）
- 新增 `MINISURF_MAX_1D_WIDTH = (16u << 20)`（16 MiB）与 `surfaceDimensionsValid(width, height, eh)`：
  - 仅当 `height == 1 && eh == 1` 时放宽 `width <= 16 MiB`；
  - 所有 2D surface（`height > 1` 或 `eh > 1`）严格维持 `<= 16384` 零变化；
- 在调用 `alignUp()` 计算 `bytesPerRow` 前显式校验 `minRow <= MINISURF_MAX_ALLOC - MINISURF_ROW_ALIGN`（512 MiB 上限），彻底杜绝 1D 大宽度叠加高 `bytesPerElement` 时的 32 位整数截断溢出；
- 已纳入 `tools/zizhan/tests/zizhan-shared-event.py` ASan/UBSan 边界单测并编入双配置 `ci-v20` / `gpu-v20` 内核。

---

## 四、真因三：`MTLAssetUpgraderD` 因 `NBDevice -architecture` 返回 `nil` 连续 `SIGABRT`

### 1. 实机现场证据
`klog` 中记录到 `MTLAssetUpgraderD` 连续两次加载真实 Vulkan-backed Metal 设备后立即断言中止：

```text
Pong Metal: real device returned to matching stock discovery status=0x0
+[MTLLoader sliceIDForDevice:legacyDriverVersion:airntDriverVersion:]:685: failed assertion `Target device architecture is nil'
com.apple.xpc.launchd ... (com.apple.MTLAssetUpgraderD [350]) exited due to SIGABRT
```

### 2. 源码根因
`drivers/PongMetal/NativeBridgeMetalFrontend.mm` 的 `NBDeviceMethods` 刻意将 `_MTLDevice` 的 `initLimits` / `initFeatureQueries` / `initGPUFamilySupport` / `initWorkarounds` 置空以避免错误宣称 Apple GPU 特性，但未重写 `- (id)architecture`，导致父类默认返回 `nil`。当 `MTLLoader` 调 `sliceIDForDevice:` 查询目标设备架构切片时，直接触发 `Target device architecture is nil` 强断言。

### 3. 最小安全修复（合入 `drivers/PongMetal/NativeBridgeMetalFrontend.mm`）
- 在 `NBDeviceMethods` 实现线程安全懒缓存的 `- (id)architecture`：动态查找 `MTLArchitecture` 类并以 `cpuType = 0x1000013`、`cpuSubtype = 0x51`、`revision = @"A0"` 构造实例，准确返回匹配本机还原身份 `iPad7,11`（A10 Fusion）的 **`applegpu_g9p`**；
- 已在 `tools/zizhan/tests/p0-upstream-gpu.py`（macOS 真 `Metal.framework` 实跑 `u02_frontend_test`）中实测断言 `[dev architecture].name == @"applegpu_g9p"` 并通过 arm64 iOS 18 `-Werror` 零警告编检。

---

## 五、附带排查：`ControlConfig` 与 `TrollApps` 首屏黑底定界及工具链加固

1. **`ControlConfig` (`0.1.0`) 与 `TrollApps` (`2.3`) 实锤非系统缺陷（`DU-396`）**：两款应用均 `MIInstallerClient ok=1` 安装成功且 **0 崩溃存活**（`ControlConfig` 输出 `ControlConfig version 0.1.0 (Alpha)`、`TrollApps` 正常获取 `slot 21`）；静态逆向证实 `ControlConfig` 启动即调用 iOS 16.1.2 MacDirtyCow `grant_full_disk_access` 并访问外网 GitHub API 检查更新，`TrollApps` 启动检查 `/trollstorehelper` / `NOT_TROLLSTORE_MANAGED` 并阻塞等待外网源拉取，属越狱/TrollStore 专用应用预期行为。
2. **侧载工具链防陈旧复用（`DU-397`）**：`ZizhanInstaller.m` `/status` JSON 新增 `queued_sizes` 字节大小映射，`zctl.py install` 默认比对本地与机内文件大小（变动自动重传，对旧版无 `queued_sizes` 安装器自动刷新自研工具包），彻底杜绝自升级测试脚本漏传 `--force-upload` 复用旧包的隐患。
3. **诊断器沉淀（`DU-401` / `DU-403`）**：上述 3 类实机指纹均已合入 `zizhan-klog-doctor.py`（`gpu_surface_anomalies`）与 `zizhan-crash-triage.py`，并在真实 `DU-371` 日志上实现 100% 检出（`oom=22, near_64m=1, minisurf_fail=1, mtl_arch_nil=2`）。
