# Phase 100C/100D：`v64` Tier 2 实机证伪 `DU-176 Maps 384 MiB` 假设 + 全仓波次/主控工具栈统一收口

- 日期：2026-12-19（Phase 100C 静音实机验真 + Phase 100D 纯主机汇总收口）
- 基线：`origin/main` `e46a551`（PR #71 已合入）→ 分支 `wip/2026-12-19-phase100c-du176-maps384-live-verify`（PR #72）
- 实机受试镜像（Phase 100C 静音 Tier 2）：`$ZIZHAN_SRC/out/phase100c-v64-tier2-silent/pong-xnu-initial.img`（`102,572,032 B`，SHA-256 `6038b69288a0…`，prelinked `kernel-ipados18.macho` `bc2b8f55f35d…`，memory profile `zizhan-tier2` `10,207 MiB`，100% 静音 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`）+ 机内活跃 OS 窗口 `fix-phase99a-safari-sync-uaf-v98-64g`（零改动）
- 保护边界：已通过独立 Carbon 交付门禁 #6（`DELIVERY_GATE_PASS`）的唯一在场有声候选包 `$ZIZHAN_SRC/out/delivery-20261219-v63-v98-attended/pong-xnu-initial.img`（`2de7f9e1610d…`）原封未动；Phase 100D 全程 100% 纯主机零触机，零 `drivers/` / `userland/` / OS 窗口改动，零新增 `*-attended` 包。

---

## 1. 结论先行（诚实证伪与止损）

1. **`DU-176`（`Maps slot 3 window 384 MiB` 方案 A）实机证伪，`DU-176` 诚实维持 `IN_PROGRESS`**：
   - Phase 100C 基于 `v64` 静音 Tier 2 镜像运行含 `com.apple.Maps` 的 15-App 压测波次（前置 USB-C `Port-USB-C@5` 一次通过，`usb-attach-28a55891.json PASS`, `kicks=0`, `dt_to_fastboot_s=14.705 s`）。
   - 实机证实 `v64` 方案 A 的 **`Maps slot 3 window 384 MiB`** 精准生效，但 `Maps` 仅运行 **`3.92 s`** 即吃满 **`383/384 MiB`**，再次触发 **`SIGABRT | VectorKit received null buffer from Metal`**。
   - 同时实机观测到 **`Maps` 主地图画布黑屏**、**6 项 `native-metal` 能力无应答**、以及 **`DeviceSupportsASTC 0`**。
   - 连同 Phase 76 / 77 / 85，四轮受控实机已形成严格单调证伪链（**`63/64 -> 127/128 -> 255/256 -> 383/384 MiB`**）：每扩大一次 GPU IOVA 窗口上限，`Maps/VectorKit` 均几乎瞬时吃满新上限并触发同一空缓冲 `SIGABRT`。由此**正式证伪「单纯扩容 GPU 槽位配额可根治 `Maps/VectorKit` OOM」的假设**，立即止损并停止继续切分/挤压其他进程 GPU 窗口。
2. **根因转向源码层法医剖析（Host Task #28）**：
   - 后续 `DU-176` 攻关转向 `PongAdreno` / `native-metal`（含 Metal2Vulkan / 缓冲释放回收路径、6 项未应答能力与 `DeviceSupportsASTC 0` 路径）的只读源码法医剖析，查清无界 GPU 内存消耗与地图画布黑屏的真实根因后再设计最小修复。
3. **同波次高价值正向收获**：
   - `U-04 Tier 2` 受管内存 **`10,207 MiB`**（11 banks）全波次稳定运行；
   - **`15/15` 应用冷启动 + `5/5` 复访**全部达成；
   - **`0/13` 内核红线**、**`compositor_stall=False`**；
   - **`safari_sync_guard=ARMED`**（本轮再捕获 `5` 次 `SafariBookmarksSyncAgent error=3` 零崩溃，跨门禁与演进波次累计 **`23` 次** 零崩溃）；
   - **`WidgetRenderer_Defa` 命中 `slot 6 128 MiB`**，**彻底清零 Phase 85 暴露的 `WidgetRenderer 64/64 MiB SIGSEGV`**；
   - **`gpu_bo_pool peak 1070/1536 MiB (fell_back=0)`**，零池溢出回退。
4. **新捕获风险登记（`L10300` `backboardd 576 MiB` 瞬态 OOM）**：
   - 在 15-App 重压下，`v64` 中由 `640 -> 576 MiB` 收窄的 `backboardd`（`slot 0 576 MiB`）于 **`L10300`** 出现 **`1` 次瞬态 `surface import refused: no-copy buffer: OutOfMemory(Device)`**。
   - 该风险仅出现在 `v64`（`576 MiB`）重压路径，**完全不影响**已通过 Carbon 交付门禁 #6 的唯一在场有声候选包 `out/delivery-20261219-v63-v98-attended/pong-xnu-initial.img`（`2de7f9e1610d…`，仍使用 `v63` 内核 `backboardd 640 MiB`）。该线索已正式纳入根因剖析与 `v64` 复审项，在明确成因并复核 `backboardd` 余量前，绝不以 `v64` 替代 `v63-v98-attended`。

---

## 2. 四轮单调证伪实证对照表（Phase 76 -> 100C）

| 阶段 | 内核 / 布局 | `Maps` 实得槽位与上限 | 实测 GPU 峰值 | 崩溃表现与附加实证 | 结论 |
| --- | --- | --- | --- | --- | --- |
| Phase 76 Wave 1 | `v59`（26 槽默认） | 跌入 `64 MiB` 槽位 | **`63 / 64 MiB`** | 顶满窗口触发 OOM / 崩溃 | 初次定界 `Maps` 窗口不足 |
| Phase 77 Wave 2 | `v60`（`KindLight` 分层） | `slot 6` `128 MiB` | **`127 / 128 MiB`** | `Maps[374]` 触顶触发 `VectorKit SIGABRT` | `128 MiB` 仍被吃满 |
| Phase 85 Wave 1 | `v61`（双 `256 MiB`） | `slot 4` `256 MiB` | **`255 / 256 MiB`** | `Maps[373]` 运行 `59.1 s` 触发 `SIGABRT \| VectorKit received null buffer from Metal`（`oom=8`）；另 `WidgetRenderer[234]` 触顶 `64/64 MiB` `SIGSEGV` | `256 MiB` 仍被吃满；同时发现 `WidgetRenderer` 缺口 |
| **Phase 100C** | **`v64`（方案 A 36 槽）** | **`slot 3` `384 MiB`** | **`383 / 384 MiB`** | **`Maps` 仅 `3.92 s` 吃满 `383/384 MiB`，触发 `SIGABRT \| VectorKit received null buffer from Metal`；主地图画布黑屏、6 项 `native-metal` 能力无应答、`DeviceSupportsASTC 0`**；正向：`WidgetRenderer_Defa slot 6 128 MiB` 清零 `SIGSEGV`；风险：`L10300 backboardd`（`slot 0 576 MiB`）1× 瞬态 `surface import refused: no-copy buffer: OutOfMemory(Device)` | **四点单调证伪成立**：窗口扩容无法根治无界消耗，转向 `PongAdreno` / `native-metal` 内存释放与能力缺失法医剖析 |

---

## 3. Phase 100C 同波次健康与回归矩阵

| 维度 | Phase 100C 实机结果 | 备注 |
| --- | --- | --- |
| 前置 USB-C 引导 | `PASS`（`usb-attach-28a55891.json`，`Port-USB-C@5`，`kicks=0`，`dt_to_fastboot_s=14.705 s`） | 零物理拔插 |
| Tier 2 受管内存 | `10,207 MiB`（`zizhan-tier2` 11 banks） | 稳定 |
| 15-App 并发压测 | `15/15` 冷启 + `5/5` 复访 | `Maps` 除外零阻塞崩溃 |
| 内核红线 & 合成器停摆 | `0/13` 红线、`compositor_stall=False` | 严格模式全绿 |
| Safari 同步守卫 | `safari_sync_guard=ARMED`，新增 `5` 次 `error=3` 零崩（累计 `23` 次） | Phase 99A 补丁持续有效 |
| `WidgetRenderer` 窗口 | `WidgetRenderer_Defa slot 6 128 MiB`，`0` 崩溃 | 彻底清零 Phase 85 `64/64 MiB SIGSEGV` |
| GPU BO 池 | `gpu_bo_pool peak 1070/1536 MiB (fell_back=0)` | 零溢出回退 |
| 新登记风险 | `L10300` `backboardd`（`slot 0 576 MiB`）`1×` 瞬态 `surface import refused: no-copy buffer: OutOfMemory(Device)` | 仅限 `v64` 重压路径，已纳入复审；不影响 `v63-v98-attended` |

---

## 4. Phase 100D 纯主机工具栈全仓收口（Host Task #24–#27，PR #72）

在 Stock Android 冷却窗内，本单 100% 纯主机零触机汇总合入 Host Task #24–#27（含 Maps 截图补采），使全仓 **100% 活跃波次执行器与 `zctl.py`** 统一接入 `backboardd` 合成器停摆严格门禁（`--strict-compositor-stall`）与 `compositor_stall` / `gpu_window_slots` / `safari_sync_guard` 三件套遥测：

| 任务 | 变更文件 | 核心能力 | 单测结果 |
| --- | --- | --- | --- |
| Task #24（含 `eaad2f2`） | `tools/zizhan/mac/run-wave-tier2-apps15.py`、`tools/zizhan/tests/run-wave-tier2-apps15.py` | 接入合成器停摆严格门禁、`--require-maps-384` 硬验收与 Maps 首启/复访截图补采、Safari 同步守卫遥测，修正 `analyticsd` 非阻断崩溃口径 | `12/12 PASS` |
| Task #25 | `tools/zizhan/mac/run-wave-cam-burst-photos.py`、`tools/zizhan/tests/run-wave-cam-burst-photos.py` | 修复 Daemon split 前台非遥测应用崩溃漏拦（`blocking_crashes`），接入合成器停摆严格门禁与三件套遥测 | `11/11 PASS` |
| Task #26 | `tools/zizhan/mac/zctl.py`、`tools/zizhan/tests/zctl-health.py` | `health`/`triage`/`verify-wave` 接入 `--strict-compositor-stall` 与三件套遥测，修正 Daemon split 误导性 `(non-blocking)` 标签（存在阻塞崩溃时改标 `(blocking=N)`） | `37/37 PASS` |
| Task #27 | `tools/zizhan/mac/run-wave-{vrr10,defaulton-smoke,gyromag2}.py` 及对应 3 份单测 | 最后 3 条活跃波次执行器统一接入 `--strict-compositor-stall` 与三件套遥测，停摆命中总判决硬 FAIL | `7/7` + `9/9` + `6/6`（全绿） |

---

## 5. 下一步动作

1. **在场验收（最高优先）**：保持唯一通过独立 Carbon 交付门禁 #6 的 `$ZIZHAN_SRC/out/delivery-20261219-v63-v98-attended/pong-xnu-initial.img`（`2de7f9e1610d…`）原封未动，待 Yuxuan 在场按 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) 完成 6 项体验终验；
2. **`DU-176` 与 `v64` 复审**：待并行只读源码法医剖析（Host Task #28）给出 `Maps/VectorKit` 无界消耗、6 项无应答 `native-metal` 能力、`DeviceSupportsASTC 0` 及 `L10300` `backboardd 576 MiB` 瞬态 OOM 的根因结论后，再决策精准修复方案（不再盲目扩容或挤压 GPU 槽位）。
