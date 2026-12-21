# 2026-12-21 Phase 103（`v70` + `v103`）首轮静音实机突破：`LiveWindow`、`backboardd 640 MiB`、`Maps` 108.4 秒驻留与 M4 ESP 同步

- 日期：2026-12-21（UTC+8）
- 代码基线：`origin/main` `8d44ab029e6c56928bedbd666b646113f73d2a24`（PR #84 已合入）
- 受试环境：8 核静音 Tier 2 `v70` 内核（GPU 内核 `c7c22d7e26a7…`，镜像 `8745390930ef…`）+ `22H374` 活动窗口 `fix-unattended-v70-gpu-apps-v103-64g`（全盘回读 `PASS`）
- 保护边界：零原始 UFS 分区刷写，`/data/hackios/root.img`、`v102-64g` 回退链、`boot_b`（`6dc0ecbcf65e…`）与原厂 `boot_a`/`recovery_b` 均未改动，无新增 `*-attended` 包

## 一、核心结论

本轮在无人静音条件下完成 Phase 103 首轮实机验证，**四项关键能力升级为 `DEVICE_VERIFIED`**，同时记录两项未完成边界：

1. **`UAT-10`（`DEVICE_VERIFIED`）**：256 MiB 双槽位 M4 FAT32 镜像 `/data/hackios/esp.img` 完成首次实机增量同步，写入 `125/256` 非零块，`inode` 不变，机端整文件 SHA-256 `ab645028725b…` 双重回读一致。
2. **`UAT-15` 与 `UAT-19`（`DEVICE_VERIFIED`）**：`v70 LiveWindow` 实时显存水印与 `backboardd 640 MiB` 槽位实机生效，Tier 2 15 应用波次 10/10 门禁全绿，`backboardd`、`Maps`、`Photos` 均为零拒绝且高存活驻留。
3. **`UAT-23`（`Maps` 驻留 `DEVICE_VERIFIED`；底图出图未完）**：`Maps` 单进程连续存活 `108.4+ 秒`，全程 `0 SIGABRT`、`0` 次重启、`0` 次 `buffer refused`，根治了 Phase 76–100C 在 3.92–5.48 秒必现的空缓冲崩退。
4. **未完成边界**：`Maps` 中央瓦片底图仍为黑色，且 `v70` 三波次 Carbon 交付门禁 #11 因前口 USB-C 触发 `NO_FASTBOOT` 已按零重试规则停机，待物理重插后继续。

## 二、`UAT-10`：M4 ESP 镜像实机增量同步

本次使用 `esp-sync.py --mode sync` 将离线生成的双槽位 M4 FAT32 镜像同步到机端 `/data/hackios/esp.img`，结果如下：

| 校验项 | 实机结果 | 结论 |
| --- | --- | --- |
| 镜像大小与写入块 | 256 MiB，增量写入 `125/256` 非零块 | `DEVICE_VERIFIED` |
| 文件原地性 | 原文件 `inode` 保持不变 | `DEVICE_VERIFIED` |
| 整文件校验 | 机端 SHA-256 `ab645028725b…` 双重回读一致 | `DEVICE_VERIFIED` |
| 裸 UEFI 挂载边界 | 需避开 Android `userdata` 文件层加密 | 待实机验证（`UAT-11`） |

需要明确说明边界：裸 UEFI `[[block_slice]]` 直接读取 `userdata` 底层块，会绕过 Android 文件系统，无法解密 `dm-default-key` 加密文件。后续动态挂载测试必须配合 PR #84 新增的 `pinned-raw` 模式（先用 `pinalloc` 分配单段固定区，再按物理边界直写）执行。

## 三、`UAT-15` 与 `UAT-19`：`v70 LiveWindow` 与 `backboardd 640 MiB`

机内 `22H374` OS 窗口已刷新新版 4K `PongAdrenoMetal.bundle`（`PongMetalBridge.dylib` `704cf855…` + `libvulkan_freedreno.dylib` `4a714276…`），包含 `0022 <= 512 MiB` 4 MiB slab 封顶、`0023` 修剪重试、`0006` 压力排空与 6 项未答查询兜底。

在此窗口上运行 `run-wave-tier2-apps15.py --require-maps-384 --strict-compositor-stall`，**10/10 门禁全绿**：

- 受管内存：`10207 MiB`（Tier 2 11 banks）。
- 应用与复访：`15/15` 应用冷启动通过，`5/5` 复访通过，`9/9` 截图非黑有效。
- 物理 BO 池：1536 MiB 池峰值 `998 MiB`，`fell_back=0`，留有 `538 MiB` 余量。
- 稳定性：`0/12` 内核红线，`0` 次 SMMU 缺页，`0` 次 GPU 槽位拒绝，`compositor_stall=False`，UI 核心守护进程 `0` 崩溃（仅后台非阻断 `analyticsd` 3 次），Safari 同步守卫拦截 `10` 次 `error=3` 零崩溃。

`v70 LiveWindow` 首次在真机打印出逐客户端实时存活水位，全部重负载进程均判定为 `TRUE_LIVE_DEMAND`：

| 客户端 | 槽位与配额 | `live_peak` / `peak` | 对象峰值与拒绝数 | 诊断结论 |
| --- | --- | --- | --- | --- |
| `backboardd` | slot 0 / 640 MiB | `594 / 607 MiB` | `objs=1109`, `refused=0` | `TRUE_LIVE_DEMAND` |
| `Maps` | slot 3 / 384 MiB | `344 / 347 MiB` | `objs=107`, `refused=0` | `TRUE_LIVE_DEMAND` |
| `Photos` | slot 4 / 256 MiB | `226 / 230 MiB` | `objs=286`, `refused=0` | `TRUE_LIVE_DEMAND` |
| `SBRendererService` | slot 2 / 256 MiB | `130 / 130 MiB` | `objs=22`, `refused=0` | `LOW_PRESSURE` |

两组数据直接回答了 Phase 100C 留下的关键疑问：

1. **`backboardd` 640 MiB 回归有效**：实机峰值 `607 MiB`、`refused=0`，彻底消除了 Phase 100C 收窄到 `576 MiB` 时触发的表面导入拒绝。
2. **`Maps` 不再存在无界泄漏**：水印按 `50% (199/199)` -> `75% (291/287)` -> `90% (peak=347, live_peak=344 MiB)` 递进，真实存活占比达 `99.1%`，证明新图形栈有效止住了碎片与缓冲堆积。

## 四、`UAT-23`：`Maps.app` 108.4 秒驻留与底图纹理边界

在整轮 15 应用轮巡与复访中，**`Maps` 单进程连续存活 `108.4+ 秒`**，全程 `0 SIGABRT`、`0` 次进程重启、`0` 次 `buffer refused`。对比此前四轮单调证伪（Phase 76/77/85/100C 在 3.92–5.48 秒吃满窗口并因 `VectorKit received null buffer` 崩退），空缓冲崩溃已实机根治。

目视与日志复核同时保留了一项诚实边界：

- 界面侧栏、状态栏与高德水印渲染清晰，但中央瓦片底图仍为黑色。
- 内核日志在 `Maps` 达到 `344/384 MiB` 后记录了 1 条 `native-metal: texture refused: OutOfMemory(Device)`。
- 这说明 `Maps` 主画布渲染目标纹理在 `344 MiB` 之上还需要超过 `40 MiB` 的连续空间。下一步可将 `Maps` 窗口配额提升至 `512 MiB`，再做一次静音实机验证确认瓦片出图。

## 五、当前未完成项与下一步

1. **`v70` 三波次 Carbon 交付门禁 #11（`UAT-67`）**：因前口 USB-C 触发 `NO_FASTBOOT`，已按零重试规则停机；待物理重插前口线缆后恢复三波次回归，未全绿前不解锁任何新在场有声包。
2. **`Maps` 瓦片出图验证**：在 `512 MiB` 窗口配额下复跑 `Maps` 实机测试，确认消除单次 `texture refused` 并点亮中央瓦片底图。
3. **`UAT-11` M4 动态挂载**：配合 PR #84 的 `pinned-raw` 模式与无内核 RAM 壳，实机验证从 `/data/hackios/esp.img` 切槽启动。
