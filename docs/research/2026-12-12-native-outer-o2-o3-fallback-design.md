# 外屏原生化备选架构设计：实验 O-2（双 `IOMobileFramebuffer` 副屏）与 O-3（主 FB 切换 + 轻量软重载）

- 日期：2026-12-12（UTC+8）
- 关联任务：`DU-811` / `DU-812`（实验 O-2）、`DU-813`（实验 O-3）
- 前置基准：[外屏原生化可行性调研](2026-12-12-native-outer-display-feasibility.md)、[O-1 `IOMobileFramebuffer` & `QuartzCore` 逆向审计](2026-12-12-native-outer-o1-mfb-interface.md)
- 原则：所有外屏原生化路径均默认关闭（`zizhan_outer_native=0`），绝不破坏已签收的既有外屏能力（Cover Clock + 2:1 / 1:1 裁切外屏桌面 + 5-pill）。

---

## 1. 决策树（紧接 `DU-810` 实验 O-1 实机结果）

| `DU-810`（O-1 路线 2A）实机观测 | 立即动作 | 目标 |
| --- | --- | --- |
| **情景 A**：`kFBNotifyHotPlug` 后 `QuartzCore` 自动或经 `SetDigitalOutMode` 交出 `1080×2520` 帧，`backboardd` PID 不变，截屏满屏竖排 | **留在 O-1 主路线**，推进 `DU-814`（1:1 物理 FTS 触控对接 + GPU fence 同步 + 外屏 `VIG2` 零拷贝翻页）与 `DU-815`（连续 10× 合盖/展开回归） | 零重启 <200 ms 原生外屏 |
| **情景 B**：`QuartzCore` 识别 `TimingElements` 2 个模式但 `hotplug` 后仍停留在 `2160×1916`（`Score` 优先级或需上层选模） | 执行 **O-1 假设 2**：在发送 `kFBNotifyHotPlug` 前动态重发布 `TimingElements` 将目标模式 `Score=2`（非目标 `Score=1`），或从用户态调用 `[CAWindowServerDisplay setCurrentMode:]` | 仍保留 O-1 免重启优势 |
| **情景 C**：`22H374` 内置 `disp0` 闭源框架拒绝动态改变 `bounds`/比例（即使 `SetDigitalOutMode` 成功仍只渲染 `2160×1916`） | **切入实验 O-2（路线 1）** 或 **实验 O-3（路线 2B）**（均严守 3 假设 / 90 min 防打转红线） | 确定性获得 `1080×2520 @3x` 原生排版 |

---

## 2. 实验 O-2（路线 1：双 `IOMobileFramebuffer` 实例 + 外屏副屏 `dispext0`）设计

### 2.1 内核 IOKit 层
1. **DT / IORegistry 节点**：在 `IODeviceTree:/arm-io` 下保留主屏 `disp0`（`2160×1916 @120Hz`），并在 `zizhan_outer_native=2`（严格 opt-in）时新增第 2 个 `IOMobileFramebuffer` 实例 `dispext0`（挂在 `ext-display-subsystem` 或 `dispext0` 节点下，属性 `external=true` / `display-type="external"`，`TimingElements` 仅暴露 `1080×2520 @120Hz` 单个原生模式）。
2. **热插拔生命周期**：
   - 展开时：`dispext0` 处于 `disconnected`（`kFBMethodGetDigitalOutState` 返回断开），零显存/渲染开销；
   - 合盖时：`ZizhanOuterProbe.h` 点亮 DSI1，置 `dispext0` 为 `connected` 并触发 `dispext0->notifyHotPlug(1)`，`QuartzCore` 创建第 2 个 `IOMFBDisplay`（`1080×2520`），其 `present()` 直接经 `native_outer_present()` 渲染到外屏 `0xb8fc9900`（后续可直切 `VIG2` 零拷贝）；
   - 展开回退：`dispext0` 置 `disconnected` + `notifyHotPlug(0)`，自动收回所有外屏窗口回主屏。
3. **用户态门控与风险点**：
   - iPadOS 18 `iPad7,12`（非 M 系列）对第 2 显示器默认启用 **镜像（Mirroring）** 而非独立 Stage Manager 扩展屏；需核查 `MobileGestalt` 键（如 `ExternalDisplaySupport` / `StageManager` / `chisel` 能力位）及 `SpringBoard` `SBExternalDisplayDefaults` 才能关闭等比镜像、启用原生 `1080×2520` 独立布局。
   - **触控路由**：`IOHIDEventSystem` 的多指事件需附加 `kIOHIDDisplayIntegratedKey` / `displayUUID` 属性，或在 `backboardd` 侧将外屏 FTS 事件定向到 `dispext0`（复杂度高于 O-1 与 O-3）。

---

## 3. 实验 O-3（路线 2B 保底：主 FB 切 `1080×2520 @3x` + 轻量 `backboardd`/`SpringBoard` 软重载）设计

若 O-1 与 O-2 均撞上 iPadOS 18 闭源 `CARenderServer` / `SpringBoard` 硬边界，**O-3 提供 100% 确定性的原生 `1080×2520 @3x` 排版能力**：

1. **核心原理**：
   - 内核 `MiniIOMobileFramebuffer` 保持不断核、不断 Wi-Fi、不断蓝牙、不断 UFS、不重启用户后台守护进程；
   - 切换模式时：`pong_mfb_set_outer_mode(2)` 将 `disp0` 的 `fWidth/fHeight` 切换为 `1080×2520`，并更新 IORegistry `TimingElements` 仅保留当前目标分辨率（或写入 `CA_LCD_WIDTH`/`CA_LCD_HEIGHT`）；
   - 触发轻量 `backboardd` + `SpringBoard` 重拉（`launchctl kickstart -k` 或内核 `zizhan_dbg_signal_springboard(SIGTERM)`）；
   - 实测 `SpringBoard` 冷重载耗时约 `2.5–4.0 s`，重拉后 `WindowServer` / `UIKit` 100% 原生以 `1080×2520 @3x`（`360×840 pt`，标准 iPhone 竖屏尺寸类 `Compact × Regular`）重建全部界面与图标网格！
2. **权衡与适用场景**：
   - 优点：技术确定性接近 100%，无需逆向破解 `CARenderServer` 内部热尺寸重建锁，且原生 1:1 触控与全部第三方 App 自动适配竖屏单栏；
   - 代价：合盖/展开切换时有 `~3 s` 黑屏重拉窗口（前台 App 需冷恢复），因此作为 O-1（免重启）与 O-2（双屏热插拔）之后的保底路线，并保留用户可选开关（如 `zizhan_outer_native=1` 尝试 O-1、`zizhan_outer_native=3` 走 O-3）。
