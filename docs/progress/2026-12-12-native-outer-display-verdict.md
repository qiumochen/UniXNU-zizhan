# 方向二收官：Xiaomi MIX Fold 2 (`zizhan`) 外屏 `1080×2520` 原生化实机对比定论（`DU-808..DU-815`）

> 日期：2026-12-12（UTC+8）
> 范围：Phase 51 方向二（O-1 / O-2 / O-3 路线调研、内核实现、多轮 100% 静音实机验证与视觉/触控闭环终验）
> 安全基线：**`zizhan_outer_native=0` 保持严格 opt-in 默认关闭**，已签收的传统外屏合盖桌面/时钟模式零破坏；保留 `=0` 一键回退。

## 一、一句话结论

- **胜出路线：O-3（`zizhan_outer_native=3 zizhan_outer_direct=1` — 纯内核切换主 `IOMobileFramebuffer` 单 `TimingElement` + 仅轻量软重载 `backboardd`/`SpringBoard`，不断核、不断 Wi-Fi、不断内核态驱动 + 1:1 原生外屏物理触控）已通过多轮 100% 静音实机（`v33` / `v34` / `v35`）完整视觉与交互闭环验证（`DU-813` / `DU-814` `DEVICE_VERIFIED / DONE`）！**
- **O-1（`DU-810`）已按 3/3 假设防打转上限客观定界为 `PARKED`**：iPadOS 18 `22H374` 闭源 `backboardd` / `CARenderServer` 启动期静态锁定唯一主屏 `IOMobileFramebuffer` `TimingElement`，不消费运行时双 `TimingElement` 切换与 `hotplug` 事件。
- **O-2（`DU-812`）记为 `SUPERSEDED`（保留为远期可选）**：在 O-3 已经以 `1.84–3.05 s` 软重载（0 断网、0 重启内核、0 崩溃）、原生单栏 `Compact` UI 与 1:1 精确触控全面达成目标的前提下，不再为双 `IOMobileFramebuffer` + 闭源外接屏焦点路由额外投入高风险复杂度。

## 二、三条技术路线实机对比总表

| 维度 | 传统默认模式 (`zizhan_outer_native=0`, 默认) | O-1 动态双模式 (`DU-810`) | O-2 第二副屏实例 (`DU-812`) | **O-3 纯内核软重载 (`zizhan_outer_native=3`, 胜出)** |
| --- | --- | --- | --- | --- |
| 最终状态 | **默认开启（用户已签收）** | `PARKED`（3/3 假设闭环定界） | `SUPERSEDED`（已有更优解 O-3） | **`DEVICE_VERIFIED / DONE`（opt-in）** |
| 外屏画面分辨率与布局 | 内屏 `2160×1916` 缩放居中条 + 外屏快捷栏 | 无法触发 `backboardd` 动态切换 `CanvasSize` | 需绕过闭源外接扩展屏焦点/主屏锁定与触控 `displayUUID` 绑定 | **原生满屏 `1080×2520` 竖屏**（`540×1260 pt` / 原生单栏 `Compact` 设置页，0 黑边、0 拉伸） |
| 合盖切换体验 | 瞬时无重载（`0 s`） | — | — | 仅软重载 `backboardd`/`SpringBoard`（**`1.84–3.05 s` 重连，0 内核重启、0 Wi-Fi 断流**） |
| 物理触控映射 | 外屏触控映射至缩略视口 + 底部快捷胶囊 | — | — | **1:1 全屏归一化直通 `Pong touch HID`**（修复 `PointerLeave` 抬手坐标归零后精准命中锁屏上滑解锁与设置子项） |
| 深睡与电源键 | `<1 W` 深睡零故障 | 曾复现深睡唤醒阻断 | — | 实证 **`17.85 min`（`1,071,362 ms`, `cpu_off_fail=0`）深睡零故障** + `v35` 修复息屏电源键直唤桌面 |
| 展开恢复内屏 | 瞬时回 `2160×1916 @120 Hz` | — | — | 展开 `fold=open` 自动重发 `2160×1916` `TimingElement` 并软重载回宽屏内屏 |

## 三、O-3 关键工程突破与实机证据链

1. **核心内核改动（默认 `zizhan_outer_native=0` 零影响）**：
   - `MiniIOMobileFramebuffer`：在 `zizhan_outer_native=3` 合盖/展开时动态改写单个 `TimingElement`（`1080×2520` ↔ `2160×1916`），通过 `MiniIOSurfaceDrop` 安全释放旧尺寸缓冲并仅向 `backboardd` 发送软重载信号，内核与 `Ath12kWifi` / 蓝牙 / SLPI / UFS 保持连续在线。
   - `ZizhanOuterProbe.h`（`v35` 终验版修复 4 处实机边界缺陷）：
     1. **`PointerLeave` (`0x33`) 抬手坐标保真**：FTS 外屏抬手事件硬件坐标为 `(0, 0)`；改用 `tracker.last_x[d.finger], tracker.last_y[d.finger]` 投递抬手，彻底根治外屏点击/上滑在抬手瞬间瞬移左上角被 UIKit 取消的问题。
     2. **合盖熄屏按电源键直唤 O-3 桌面**：`o3_mode == true` 且 `cur_view == 0` 时调用 `switch_to_desktop()` 而非传统 Cover Clock（`active_view=1`）。
     3. **宽限期息屏态电源键不误关外屏**：`cur_view != 0 && display_power == 0` 时改为向 `backboardd` 投递按键唤醒并刷新 `desktop_enter_ms`，不再误入 `blank_cover("power-key-off")`。
     4. **Respring 宽限窗口**：O-3 模式下 `off_grace_ms` 由 `15 s` 放宽至 `35 s`，防止 `SpringBoard` 冷重载期间提前息屏。
2. **三轮实机演进与终验结果**：
   - `wave-outer-o3-v33` / `wave-combo-du14-o3-v34`（`30/30` 零拔插）：实证 `1.84–3.05 s` 软重载不断网、600 帧原生 `1080×2520` GPU 帧、`SBFLockScreenDateView frame=0.0/0.0/540.0/1260.0`、`Preferences[408]` 启动与 `17.85 min` 深睡零故障。
   - **`wave-outer-o3-v35`（`32/32` 零拔插，`out/outer-o3-v35-silent`，100% 静音）视觉与触控全闭环 PASS**：
     - `01-inner-pre-fold.png`：合盖前 `2160×1916` 宽屏内屏桌面正常；
     - `02-outer-lockscreen.png`：**满屏 `1080×2520` 原生竖屏锁屏**（日期/大号时间/右上角 Wi-Fi 与 100% 电量/底部 Home Indicator，0 黑边）；
     - `03-outer-homescreen.png`：**1:1 外屏物理触控上滑解锁直达原生竖屏桌面**（顶部状态栏、4 列应用图标、底部 Dock 完整渲染）；
     - `04-outer-settings.png`：**原生 `Compact` 单栏竖屏「设置」界面**（搜索框、Apple 账户、无线/通用/显示/相机/通知全单栏清晰排布）；
     - `05-outer-settings-tapped.png`：**1:1 外屏物理触控精准点击 `(540, 1100)` 进入「Wi-Fi」子页**（`< 设置` 返回按钮、Wi-Fi 图标、网络列表开关均正常渲染，实证零坐标漂移）；
     - `07-inner-restored.png`：展开 `fold=open` 后自动切回 `2160×1916` 宽屏内屏比例（状态栏与底部 Home Indicator 正常）。
   - *已知客观边界（诚实记录）*：iPadOS 桌面宽屏 2×4 大尺寸 Widget 在 540 pt 窄宽下存在与邻近图标的轻微排版重叠（iPadOS 原生 SpringBoard 网格布局策略，不影响单栏 App、锁屏与设置页体验）；合盖/展开需等待 `~2–12 s` 完成 `backboardd`/`SpringBoard` 软重载，因此更适合作为 **opt-in 进阶体验模式** 与零延迟传统外屏模式并存。

## 四、默认策略与启用方式

- **默认基线不变（`zizhan_outer_native=0`）**：零附加参数启动保持用户已签收的零延迟传统外屏模式（无任何回归风险）。
- **一键启用 O-3 原生外屏**：在打包或启动参数中加入 `zizhan_outer_native=3 zizhan_outer_direct=1`；如需切回传统模式只需去掉参数或显式传 `zizhan_outer_native=0`。
- **离线在场体验包（仅供本人在场手动引导，严禁无人值守使用）**：已提供基于 `gpu-v35` 打包且显式 `pong_autoreset=0` 的默认在场包 `out/next-fix-1212-v35-attended` 与 O-3 原生外屏体验包 `out/next-fix-1212-v35-outer-o3-attended`。
