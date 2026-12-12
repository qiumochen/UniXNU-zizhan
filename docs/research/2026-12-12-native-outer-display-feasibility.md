# MIX Fold 2（zizhan）iPadOS 18 外屏原生化方案调研与难度评估

- **日期**：2026-12-12
- **适用平台**：Xiaomi MIX Fold 2（内屏 `2160×1916` 8.02" `DSI0/INTF_1`，外屏 `1080×2520` 6.56" 21:9 `DSI1/INTF_2/VIG2`，外屏触控 `ST FTS 0x3640` SE19 SPI，霍尔开关 `GPIO62`）+ iPadOS 18.7.10（`22H374`）
- **一句话结论**：**外屏完全有可能做到“真正原生可用（满屏 `1080×2520 @3x` = `360×840 pt`，自动命中 iPadOS 原生 `Compact` 单栏手机排版 + VIG2 GPU 零拷贝 120 Hz 直扫）”，硬件底座已 100% 就绪，真正的难点全在 iPadOS 闭源显示服务（`IOMobileFramebuffer` / `backboardd` / `CARenderServer` / `SpringBoard`）的运行时尺寸切换与触控路由。** 难度总体 **中–高**，最值得按 **路线 2A（无重载动态主屏模式切换）→ 路线 1（第二块原生 `IOMobileFramebuffer` 副屏）→ 路线 2B（主 FB 切换 + 2–3 s 轻量软重载桌面）** 的顺序做有界实机试验。

---

## 1. 现状诊断：为什么当前外屏“能用但不够优雅”？

1. **硬件层已全部打通（不是瓶颈）**：
   - 外屏面板（`DSI1 / INTF_2 / VIG2`，`1080×2520`，120 Hz，独立背光/TE/电源）已闭环；
   - 外屏触控芯片（`ST FTS 0x3640`，SE19 SPI）与霍尔合盖传感器（`GPIO62`）已闭环。
2. **瓶颈全在系统层（iPadOS 以为只有 1 块 `2160×1916` 内屏）**：
   - `MiniIOMobileFramebuffer`（`patches/xnu-ipados18/0001-pong-darwin24.patch`）目前硬编码只暴露 **1 块固定 `2160×1916`（逻辑 `1080×958 @2x`）主屏**，`kFBMethodSetDisplayDevice` 明确拒绝外部/第二显示设备；
   - 当前合盖交互靠 `ui_compat18.c`（`zizhan-outer-fit18.h`）把全屏窗口硬压成内屏中间的 `540×958` 细条，再裁剪/blit 到外屏 `1080×2520`；
   - 带来的体验割裂：上下黑边或比例受限于内屏高度（`958 pt` 而非 `840 pt` 21:9 满屏）、系统状态栏/锁屏/控制中心/SpringBoard 桌面仍按 iPad 内屏尺寸布局、无法享受真 `1080×2520` GPU 零拷贝直扫。

---

## 2. 关键洞察：为什么不需要把 iPadOS 改成 iPhone 形态就能获得原生手机排版？

- 外屏物理分辨率 `1080×2520`，若以 **`@3x`（原生 iPhone 像素密度 ~420 ppi）** 暴露，逻辑尺寸为 **`360 × 840 pt`**（接近 iPhone 13 mini / iPhone 15 窄竖屏）；
- iPadOS 18 **所有原生框架与现代第三方 App 都内置了 `UIUserInterfaceSizeClassCompact`（水平紧凑类）自适应布局**（原本就用于 iPad Slide Over / Split View 窄窗，阈值 `< 675 pt`）；
- 因此**完全不需要冒险动态篡改 `UIUserInterfaceIdiom`（iPad → iPhone）**——只要让 iPadOS 原生认为当前激活屏幕的逻辑尺寸是 `360 × 840 pt`（`@3x`），锁屏、通知、键盘、Safari、微信/B 站等几乎所有 App 都会**自动进入原生单栏手机排版**！

---

## 3. 四条原生化技术路线对比与难度评估

### 路线 2A（优先试 — 体验最接近真折叠屏，难度：中–高）
**机制：单主屏 `MiniIOMobileFramebuffer` 运行时双模式切换（免重启 `backboardd`/`SpringBoard`）**
- 在 `MiniIOMobileFramebuffer` 同时发布 2 个显示模式：
  - Mode 0（展开）：`2160×1916 @2x`（`1080×958 pt`，DPU 走 `DSI0`）
  - Mode 1（合盖）：`1080×2520 @3x`（`360×840 pt`，DPU VIG2 直扫 `DSI1` GPU `IOSurface`，零 CPU blit！）
- 参考 iPadOS 18 原生 **Display Zoom（“默认 ↔ 更多空间”）** 机制：通过 `IOMobileFramebuffer` 模式/画布变更回调（`setCanvasSize` / `CADisplayMode` / `FBSDisplayLayoutMonitor`）通知 `CARenderServer`、`backboardd` 和 `SpringBoard` 动态切换当前画布与像素密度，**不杀进程、不丢前台 App**。
- **关键风险（需实机验证）**：iPadOS 18 的 `backboardd` / `SpringBoard` 是否允许**运行时改变主屏宽高比（从横方变竖长）+ scale（2x → 3x）**而不发生坐标矩阵错乱、触控偏移或 `SpringBoard` 崩溃。
- **难度**：★★★★☆（中–高，约 3–5 天可出有界实机验证结果）。

### 路线 1（平行预研 — 苹果官方原生态多屏管线，难度：高）
**机制：内核动态注册第 2 块原生 `IOMobileFramebuffer`（外接/副屏实例，`1080×2520 @3x`）**
- 走 iPadOS 18 原生支持的双屏管线（类似 M 系 iPad 插 USB-C DisplayPort 外接显示器）：
  - 内核注册第 2 个 `IOMobileFramebuffer` 节点绑定到外屏 `DSI1/VIG2`，合盖时发原生热插拔上线事件并熄内屏，开盖时热拔出并亮内屏；
  - 完全零 Respring、独立 `IOSurface` 零拷贝 120 Hz 渲染。
- **关键硬骨头（需逐项攻破）**：
  1. **解除非 M 系外接扩展屏限制**：当前身份 `iPad7,12` 默认只支持外接镜像；需在 `MobileGestalt` / `SpringBoard` 打开扩展显示（`ExternalDisplay` / Stage Manager 外部画布能力键）；
  2. **外接屏默认不支持触控 & 无独立锁屏**：iPadOS 默认假设外接屏是键鼠显示器！需要把外屏 SE19 FTS 的 `IOHIDEvent` 绑定到副屏 `displayUUID`/上下文，并处理合盖后的锁屏/主屏焦点迁移（否则合盖后外屏只显示壁纸+空桌面，锁屏还在内屏）。
- **难度**：★★★★★（高，内核双 FB 实例 + 扩展屏解锁 + 副屏触控路由 + 锁屏焦点四关联动，约 1–2 周）。

### 路线 2B（最稳保底原生方案 — 100% 原生满屏，难度：低–中）
**机制：主 `MiniIOMobileFramebuffer` 切换 `1080×2520 @3x` + 轻量软重载 `backboardd`/`SpringBoard`（约 2–3 秒，不断核/不断 Wi-Fi）**
- 如果路线 2A 实证 iPadOS `backboardd` 强缓存主屏边界无法热切、路线 1 副屏触控/锁屏限制太重，则合盖后用户**主动按电源键唤醒外屏时**（避免随手合盖误触发）：
  1. 内核把唯一主 `IOMobileFramebuffer` 切换为 `1080×2520 @3x` + `VIG2` 直扫 `DSI1`；
  2. 仅重启用户态 `backboardd` + `SpringBoard`（耗时约 2–3 秒，内核/Wi-Fi/蓝牙/音频驱动/后台任务不断）；
  3. 之后外屏就是 **100% 原生无妥协的 iOS/iPadOS 主屏**（原生锁屏、原生状态栏、原生全屏键盘、原生触控、原生 `Compact` App 排版、真 120 Hz GPU 零拷贝）。
- **代价**：开合切换进系统时需要等待 2–3 秒桌面软重载（类似轻量 Respring），正在运行的 App 会走 iOS 状态恢复重新拉起。
- **难度**：★★★☆☆（低–中，3 天内可实机跑通闭环）。

### 路线 3（备选兜底，不作主攻）：现有架构 GPU 硬件缩放 + 21:9 视口优化
- 仅把现有 CPU blit 换为 DPU/GPU 硬件缩放并微调 `zizhan-outer-fit18.h`，无法突破内屏逻辑高度与原生系统 UI 限制，作为防退化基线保留。

---

## 4. 无人值守有界试验顺序（全部保留 `=0` 一键回退，绝不破坏已签收现有外屏）

1. **实验 O-1（路线 2A 探针）**：盘点 `22H374` `IOMobileFramebuffer.framework` / `backboardd` / `WindowServer` 的动态 `setCanvasSize` / `DisplayMode` 回调与 `Display Zoom` 路径；在 `MiniIOMobileFramebuffer` 新增 opt-in 双模式实验开关（默认关），静音实机验证不杀 `backboardd` 动态切 `1080×2520 @3x` 是否能触发 `SpringBoard` + App 正常重排与触控对齐。
2. **实验 O-2（路线 1 探针）**：评估在 `MiniIOMobileFramebuffer` 发布第二个独立 `IOService`（外屏实例）时 `backboardd` 是否识别为第二块 `CADisplay`，并验证扩展屏能力键与副屏触控事件绑定可行性。
3. **实验 O-3（路线 2B 对比）**：若 O-1/O-2 任一遇闭源硬墙，实测主 FB 切 `1080×2520 @3x` + 轻量 `backboardd/SpringBoard` 软重载的真实切换耗时、内存与前台恢复表现，形成可落地的最终推荐方案与开关。
