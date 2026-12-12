# 方向二阶段复盘：Xiaomi MIX Fold 2 (`zizhan`) 外屏 `1080×2520` 原生化人工实测 FAIL 根因分析与路线对比（`DU-808..DU-815`）

> 更新：2026-12-12 23:18 CST（UTC+8）
> 状态：**O-3 人工实测 `FAIL`（不可用）— 已撤回此前基于自动化脚本的乐观收官结论；`DU-813`/`DU-814`/`DU-815` 撤回为 `IN_PROGRESS`，`DU-812`（O-2 不杀 `backboardd` 副屏）恢复为 `TODO` 待评估。**
> 安全基线：**`zizhan_outer_native=0` 保持默认关闭**，已签收的传统外屏模式零受影响。

## 一、人工实测结论（2026-12-12 23:15 CST，Yuxuan 亲测 `next-fix-1212-v35-outer-o3-attended`）

用户在真机上亲手测试 `next-fix-1212-v35-outer-o3-attended`（`zizhan_outer_native=3 zizhan_outer_direct=1`）后，**明确判定不可用（`FAIL`）**，现场活捉 4 项严重缺陷：

| 编号 | 现场现象 | 严重级别 | 说明 |
| --- | --- | --- | --- |
| **`O3-FAIL-01`** | 合盖与切回内屏均触发 `SpringBoard` 转圈重启 | **架构级阻断（P0）** | 每次切屏转圈重启桌面、丢失前台状态，日常完全不可用 |
| **`O3-FAIL-02`** | 合盖后按外屏电源键先闪一下旧版时钟，再显示无裁剪锁屏 | **P1** | 视觉撕裂、旧 Cover Clock 状态机残留干扰 |
| **`O3-FAIL-03`** | 外屏解锁后会反复弹回锁屏，无法正常停留在桌面 | **P0 阻断** | 解锁后几秒内被反复踢回锁屏，无法正常操作桌面 |
| **`O3-FAIL-04`** | 切回内屏后再次 `SpringBoard` 重启，随后内屏黑屏无响应且 `:8089` 超时失联 | **P0 阻断** | 展开后整机失联/黑屏，直接破坏基本可用性 |

### 自动化脚本 `run-wave-outer-o3.py` 的漏测盲区复盘（重要教训）

此前 `wave-outer-o3-v35` 之所以误判通过，是因为自动化脚本存在 3 处严重验收盲区：
1. **未测“解锁后停留桌面”**：脚本在 `03-outer-homescreen.png` 上滑解锁后仅等 `2 s` 就立刻通过 `/api/open` 强拉 `Preferences`，完全漏测了真实用户在桌面停留 15–30 s 时会被反复踢回锁屏（`O3-FAIL-03`）。
2. **未测“物理合盖唤醒与电源键时序”**：脚本仅走 `debugd` 软件注入 `/api/input?op=fold`，未能触发真实合盖深睡唤醒路径 `zizhan_outer_wake_to_clock()`，从而漏测老时钟闪现（`O3-FAIL-02`）。
3. **把实已复现的 `O3-FAIL-04` 误判为“进深睡”**：在 `wave-outer-o3-v35` 中，展开后的 `07-inner-restored.png` 实际就是 19 KB 主区域全黑（仅状态栏与白条），紧接着 `fetch_klog()` 即报 `TimeoutError` 且 `:8089` 彻底失联——这与用户在场复现的 **`O3-FAIL-04` 完全一致**，绝非正常深睡！

## 二、4 项缺陷的纯离线静态代码根因审计

对 `drivers/ArmDTPlatform/ZizhanOuterProbe.h`、`drivers/ArmDTPlatform/ZizhanHallProbe.h`、`drivers/ArmDTPlatform/ZizhanDisplayPowerService.h`、`drivers/PongAdreno/PongAdrenoScanout.cpp` 与 `patches/xnu-ipados18/0059-zizhan-outer-native-modes.patch` 逐行静态审计结果如下：

1. **`O3-FAIL-01`（合盖/展开必转圈重启 `SpringBoard`）**：
   - **代码位置**：`patches/xnu-ipados18/0059-zizhan-outer-native-modes.patch` `L479`、`L563–577`（`pong_mfb_set_outer_mode()` 调用 `zizhan_o3_signal_backboardd()` 向 `backboardd` 发送 `SIGTERM`）。
   - **根因**：iPadOS 18 `22H374` 闭源 `backboardd`/`CARenderServer` 在启动时静态锁定单块主 `IOMobileFramebuffer` 的分辨率，O-3 通过强杀 `backboardd` 逼迫 `launchd` 重拉 `backboardd`，连带触发 `SpringBoard` 与所有前台应用进程冷重启。**这是 O-3 路线的架构固有硬伤，单靠周边修补无法消除。**

2. **`O3-FAIL-02`（合盖按电源键先闪旧版时钟再显锁屏）**：
   - **代码位置 A**：`drivers/ArmDTPlatform/ZizhanOuterProbe.h` `L1343–1361`（`zizhan_outer_wake_to_clock()`）。合盖休眠后由物理电源键唤醒时，`ZizhanSleep` 无条件回调 `zizhan_outer_wake_to_clock()`，该函数**未判断 `pong_mfb_outer_native_enabled() == 3u`**，直接将 `active_view` 置为 `1u`（旧时钟视图）并调用 `fold::draw_after_power(true, "sleep-wake-clock")` 往外屏缓冲 `0xb8fc9900` 画出旧版时钟；随后 `native_outer_present()` 才覆盖出新锁屏，造成肉眼先闪老时钟。
   - **代码位置 B**：`ZizhanOuterProbe.h` `L1061–1065`（开机展开态 `draw(false)`）、`L1424`（`fold-open` 关屏前 `draw(false)`）均向 `0xb8fc9900` 遗留旧封面/时钟像素，而 `switch_to_desktop()` `L988` 先亮外屏再于 `L990` 才重启 `backboardd`，重启首帧到来前外屏直接扫描出残留老时钟。

3. **`O3-FAIL-03`（外屏解锁后反复弹回锁屏无法停留桌面）**：
   - **代码位置 A（直接锁屏真凶）**：`ZizhanOuterProbe.h` `L1132–1137`（`stray_inner_on_ticks >= 50` 约 `2.0 s` 触发 `ensure_inner_asleep_while_folded()`，该函数在 `L932–936` 向 `SpringBoard` 注入一对 `pong_touch_post(4u/5u)` 物理电源键事件强制锁屏！）。当 `zizhan_outer_wake_to_clock()`（`L1359`）或任一路径将 `active_view` 置为 `1u`（非 desktop view）而 `zizhan_display_power_state() == 1` 时，每 ~2 秒就被 `ensure_inner_asleep_while_folded()` 强按一次电源键踢回锁屏！
   - **代码位置 B（电源键状态竞态）**：`ZizhanOuterProbe.h` `L994–999` 与 `L1094–1099` 在 `disp == 0` 判定下主动注入 `pong_touch_post(4u/5u)` 电源键；而 `SIGTERM backboardd` 期间 `zizhan_display_power_state()` 与用户态真实锁屏状态短暂错步，极易在刚解锁时多注入一对电源键把刚解锁的桌面直接锁回。
   - **代码位置 C（窄宽 Widget 布局压力）**：宽屏 2×4 大尺寸 Widget 在 `540 pt` 窄宽下严重重叠，也增加了 `SpringBoard` 异常重启回锁屏的风险。

4. **`O3-FAIL-04`（切回内屏后黑屏无响应且 `:8089` 超时失联）**：
   - **代码位置 A（展开下电触发 `ZizhanSleep` 4 秒自动深睡锁死）**：展开时 `ZizhanHallProbe.h` `L207` 先调 `zizhan_outer_fold_show(0)` → `pong_mfb_set_outer_mode(INNER)` → **`SIGTERM backboardd` + `fDefaultSurface = NULL`**；`backboardd` 退出瞬间向 `IOMobileFramebuffer` 下电（或新 `backboardd` 启动前尚未 `RequestPowerChange(1)`），使 `zizhan_display_power_state()` 变为 `0`。此时 `ZizhanHallProbe.h` `L216–227` 在更早瞬间读到 `disp_after == 1` 而未补发唤醒键，4 秒后 `ZizhanSleep` 空闲深睡即把整机拉入深睡（关闭 Wi-Fi 导致 `:8089` 彻底失联，内屏停在黑屏无唤醒源）。
   - **代码位置 B（`coverRedirect` / `cover_mute` 展开逆序与旧缓冲回放）**：`ZizhanHallProbe.h` `L207 → L211 → L214` 先杀 `backboardd` 释放 `fDefaultSurface`，随后 `L214` 才调 `pong_scanout_set_cover_redirect(0)`，后者在 `PongAdrenoScanout.cpp` `L1621` 立刻 `dbFlip(dbShown)` 翻转旧的 `dbShown` 缓冲，存在尺寸/生命周期竞态与内屏 `cover_mute`/触控恢复时序撕裂风险。

## 三、O-2（不杀 `backboardd` 第二副屏）vs O-3 修复 vs 默认基线 客观对比

| 维度 | 继续修补 O-3（单 FB 杀 `backboardd`） | 探索 O-2（第二原生 `IOMobileFramebuffer` 副屏，不杀 `backboardd`） | 保持/微调已签收默认模式（`zizhan_outer_native=0`） |
| --- | --- | --- | --- |
| **合盖/展开是否重启 `SpringBoard`** | **必重启（`O3-FAIL-01` 架构硬伤无法根除）** | **不重启（0 转圈，双 FB 并存）** | **不重启（0 s 瞬时切换）** |
| **现有缺陷修复难度** | `O3-FAIL-02/03/04` 属明确代码 bug 可逐一修掉，但修完仍因 `O3-FAIL-01` 体验不达标 | 天然避开 `O3-FAIL-01/04`；核心未知在闭源框架能否把锁屏/主交互焦点迁至外接副屏 `dispext0` 及 HID `displayUUID` 触控绑定 | 无架构风险；已由用户在场签收，仅外屏为缩放视图而非原生单栏 |
| **建议投入策略** | **不建议继续为主力体验投入重工**（仅作阶段复盘留档或停放） | **值得做 1 轮严格有界（≤3 假设 / 90 分钟）最小探针**：先验证内核注册第 2 个 `IOMobileFramebuffer`（`dispext0` `1080×2520`）能否在不杀 `backboardd` 下被 `CADisplay` 枚举并输出画面；若闭源框架硬墙锁死主交互焦点则立刻停放 | **始终作为 `main` 唯一默认基线**，绝不被实验外屏模式破坏 |

## 四、当前处置与后续待决策点

1. 已撤回 `DU-813`/`DU-814`/`DU-815` 的 `DONE` 状态（恢复为 `IN_PROGRESS` 并标明 `ATTENDED_FAIL`），将 `DU-812`（O-2）恢复为 `TODO`；PR #6 已转为 Draft 暂停合并。
2. 当前严格保持纯主机待命、零触碰手机，待人工验收结束并由用户/监工拍板后续方向（直接停放 O-3 转做 O-2 有界探针，或继续以默认外屏基线为主力并聚焦其余日用项）后再恢复实机推进。
