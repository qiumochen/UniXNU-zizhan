# 22H374 `IOMobileFramebuffer` & `QuartzCore` 动态切模逆向审计（`DU-808` / 实验 O-1 接口定型）

- **日期**：2026-12-12
- **状态**：主机二进制逆向完成（`22H374` `IOMobileFramebuffer.framework` + `QuartzCore.framework` + `FrontBoard`/`SpringBoard`）
- **关联文档**：[`2026-12-12-native-outer-display-feasibility.md`](2026-12-12-native-outer-display-feasibility.md)

## 一、核心结论

通过对 iPadOS 18.7.10（`22H374`）提取的 `IOMobileFramebuffer.framework` 与 `QuartzCore.framework` 实机二进制反汇编确认：**路线 2A（实验 O-1：单主屏 `disp0` 动态双模切换，免重启 `backboardd`）在系统框架层面存在完整、原生支持的内核→用户态闭环路径**。

此前我们的 `MiniIOMobileFramebuffer::publishModes()` 只在 IORegistry 发布了 **1 个** `TimingElements` 条目（`ID=1: 2160×1916`），导致 `QuartzCore` 直接跳过多模式管理路径。只要在 `opt-in` 开关（`zizhan_outer_native=1`，默认 `0`）下发布 **2 个** `TimingElements` 并补齐 `3` 个内核方法，即可在无需重启 `backboardd` 的前提下向 `QuartzCore` / `FrontBoard` 注入原生 `1080×2520` 模式。

---

## 二、22H374 精确符号与 selector 映射

### 1. `IOMobileFramebuffer.framework` 用户态→内核接口

| 用户态 API | IOKit `externalMethod` selector | 参数与实测行为 |
|---|---|---|
| `_kern_GetDisplaySize` | `8` (`kFBMethodGetDisplaySize`) | 0 scalar in → 2 scalar out `(width, height)`；缓存在 `fb+0x550`，当 `fb+0x550 == 0` 时重查内核 |
| `_kern_SetDisplayDevice` | `22` (`0x16`, `kFBMethodSetDisplayDevice`) | 1 scalar in `device (0..4)`；若 `fb+0x560 == 0`，**清空 `fb+0x550` 尺寸缓存** |
| `_kern_SetDigitalOutMode` | `23` (`0x17`, `kFBMethodSetDigitalOutMode`) | 2 scalar in `(colorID, timingID)`；若 `fb+0x560 == 0`，**清空 `fb+0x550` 尺寸缓存**，随后下次 `GetDisplaySize` 自动重查新尺寸 |
| `_IOMobileFramebufferGetDigitalOutMode` | `79` (`0x4f`, `kFBMethodGetBlock`, `in[0]=0x40`) | 返回 `0x2c` 字节块，`+4` 为 `{uint32_t colorID, uint32_t timingID}` |
| `_kern_GetSupportedDigitalOutModes` | 读取 IORegistry 属性 | 直接从服务节点读取 `TimingElements` 与 `ColorElements` 两个 `CFArray` |
| `_IOMobileFramebufferGetCanvasSizes` | 读 `fb+0x59c/0x5a0` | 先调 `GetDisplaySize` 填 `sizes[0]`；若 `fb+0x59c/0x5a0` 非零（或来自 IORegistry `canvas-width`/`canvas-height`），追加为 `sizes[1]` |
| `_IOMobileFramebufferSetCanvasSize` | `53` (`0x35`, `kFBMethodSetCanvasSize`) | 2 scalar in `(width, height)`，同时更新 `fb+0x59c/0x5a0` 与 `CFPreferences` |
| `_kern_ChangeFrameInfo` | `73` (`0x49`, `kFBMethodChangeFrameInfo`) | 2 scalar in `(3, infoType)` |
| `_IOMobileFramebufferEnableHotPlugDetectNotifications` | `72` (`0x48`, `kFBMethodNotifications`, `type=0`) | 注册热插拔异步 Mach 回调；内核通过 `sendAsyncResult64(ref, kIOReturnSuccess, {val_lo, val_hi}, 2)` 触发 `_IOMobileFramebufferHotPlugNotifyFunc` |

### 2. `QuartzCore.framework`（`CARenderServer` / `backboardd`）精确动态切模路径

1. **内置主屏 `disp0`（`type == 1`）支持多模式条件**（`CA::WindowServer::IOMFBDisplay::update_framebuffer_locked`, `0x1844b2f88..0x1844b301c`）：
   - `disp0`（`[this + 0x27c] == 1`）显式调用 `IOMobileFramebufferGetSupportedDigitalOutModes(fb, &timingArr, &colorArr)`。
   - **关键门槛**：当 `CFArrayGetCount(timingArr) > 1`（或 `CFArrayGetCount(colorArr) >= 2`）时，走入：
     1. `IOMFBDisplay::update_digital_modes(ModeSet&, preferredMode, timingArr, colorArr)`
     2. `IOMFBDisplay::fetch_current_iomfb_mode()`（读取 `kFBMethodGetBlock(0x40)`）
     3. `Display::set_all_modes(ModeSet, currentMode, preferredMode)`
   - 若 `count(timingArr) == 1 && count(colorArr) < 2`，则退回单固定模式，忽略所有 `TimingElements` 切换！

2. **内核热插拔回调自动触发重枚举**（`CA::WindowServer::IOMFBServer::hotplug_callback`, `0x1845e60f4..0x1845e6268`）：
   - 收到 `kFBNotifyHotPlug`（`type == 0`）后，直接调用 `CA::WindowServer::Server::update_display_modes_locked(true)` → `IOMFBDisplay::update_display_modes(true)` → `update_framebuffer_locked(0x46)`。
   - 若模式变化或上层调用 `CAWindowServerDisplay setCurrentMode:` → `IOMFBDisplay::set_mode(mode)` → `update_framebuffer_locked(0x84)`：
     - 调用 `IOMobileFramebufferSetDigitalOutMode(fb, colorID, timingID)`（selector `23`）；
     - 若旧表面超出新模式缩放上限，先 `set_all_layers_to_null`；
     - 调用 `Display::set_size(newDisplaySize, newCanvasSize, newScale)` 与 `Display::set_mode(newMode)`，实时广播给 `FrontBoard`（`FBSDisplayMonitor`）与 `SpringBoard`！

3. **辅助发现（供实验 O-2 / O-3 参考）**：
   - `IOMobileFramebufferCreateDisplayList` 扫描 `IODeviceTree:/arm-io` 下 `device_type = "display-subsystem"` 与 `"ext-display-subsystem"` 节点（为 **实验 O-2** 注册 `disp1` 副屏提供精确 DT 契约）。
   - `IOMFBDisplay::set_physical_and_canvas_sizes` 读取 `IOMobileFramebufferGetDisplaySize` + `IOMobileFramebufferGetCanvasSizes` 最后一个条目，且支持 `CA_LCD_WIDTH` / `CA_LCD_HEIGHT` / `CA_CANVAS_WIDTH` / `CA_CANVAS_HEIGHT` 环境变量（为 **实验 O-3** 软重载保底提供确定性回退）。

---

## 三、实验 O-1（`DU-809` / `DU-810`）最小原型设计

所有改动严格门控于 `zizhan_outer_native=1`（默认 `0`，零影响现有签收外屏与内屏路径）：

1. **内核 `MiniIOMobileFramebuffer`（新补丁 `0059-zizhan-outer-native-modes.patch`）**：
   - 仅当 `zizhan_outer_native != 0` 时：
     - `publishModes()` 发布 2 个 `TimingElements`：
       - `ID=1`：`2160×1916`（`SyncRate = 120<<16`，内屏默认）
       - `ID=2`：`1080×2520`（`SyncRate = 120<<16`，外屏原生）
     - `kFBMethodSetDigitalOutMode (23)`：校验 `colorID == 1 && (timingID == 1 || timingID == 2)`，切换 `fActiveTimingID` / `fActiveWidth` / `fActiveHeight`，返回 `kIOReturnSuccess`；
     - `kFBMethodGetDisplaySize (8)` 与 `kFBMethodGetBlock (0x40)` 返回当前 `fActiveWidth`/`fActiveHeight` 与 `{1, fActiveTimingID}`；
     - `kFBMethodNotifications (72)` 保存 `type == 0`（`kFBNotifyHotPlug`）端口并导出 `pong_mfb_set_active_mode(uint32_t timing_id)` / `pong_mfb_notify_hotplug(uint64_t val)` 供 `ZizhanOuterProbe` 或 `zizhan_debugd` 触发。
2. **外屏扫描输出（`PongAdrenoScanout` / `ZizhanOuterProbe`）**：
   - 当 `fActiveTimingID == 2`（收到 `1080×2520` GPU 帧）时，外屏渲染器跳过 `2160×1916 → 540×958` 缩放路径，改为 **1:1 无缩放直接拷贝/扫描到 `0xb8fc9900`（后续可切 `VIG2` 零拷贝翻页）**；
   - 外屏触控 `ZizhanOuterTouchPlan` 同步切换为 **1:1 物理坐标映射**（不再映射回 `2160×1916` 中心条带）。
3. **验证与防打转判据（`DU-810` 静音实机）**：
   - 成功标准：`backboardd` PID 不变（零重启），`QuartzCore` 日志记录模式切换为 `1080×2520`，截屏确认为完整竖屏布局无拉伸/黑边，切回 `ID=1` 无缝恢复 `2160×1916 @120Hz`。
   - 停放/降级判据：若 3 个假设内 `SpringBoard` / `UIKit` 拒绝内置 `disp0` 跨宽高比动态重排（或 `scale` 锁死 `@2x` 导致图标错位），按序切入 **实验 O-2**（双 `IOMobileFramebuffer` `ext-display-subsystem`）或 **实验 O-3**（`1080×2520` 主 FB + 轻量 `backboardd`/`SpringBoard` 软重载，不断核不断网）。
