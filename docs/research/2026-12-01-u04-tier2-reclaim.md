# Phase 3 `U-04` Tier 2：SM8475 `<4 GiB` 低地址内存扩容、`BOOTSTRAP_TABLE_SIZE` 数学核算与可落地方案设计（2026-12-01）

- **基线提交**：`524c890548fd65708eee4dcd439b1814dd34489c`（`origin/main`，已合入 `U-04` 内存表 `a7c3d733` 与 `U-04` Tier 1 `0e6689fa` 实机验真成果）
- **调研分支**：`wip/2026-12-01-u04-tier2-design`（泳道 C：纯源码 / 设备树 / 数学账本调研与架构设计，零内核代码改动、零真机触碰）
- **核查对象**：
  1. 本仓 `dts/zizhan.dts`、`configs/zizhan-memory-sm8475.json`、`configs/pong-memory-sm8475.json`、`scripts/zizhan_memory_profile.py`、`scripts/make-pong-adt-ipados18.py`、`drivers/DarwinBoot24/DarwinBootPkg/Driver/{DarwinBoot.c,ZizhanMemoryReclaim.h}`、`tools/zizhan/tests/{zizhan-memory-map.py,zizhan-memory-reclaim.c}`、`patches/xnu-ipados18/0001-pong-darwin24.patch`；
  2. 外部只读权威参考：`<uefi-zizhan>/Platforms/Xiaomi/zizhanPkg/Library/MemoryMapLib/MemoryMapLib.c` 与 `FdtBlob/sm8475-xiaomi-zizhan.dtb`、`<UniXNU-pin>/patches/xnu/native-4k-bootstrap-capacity.patch`、`<sheng>/dts/sheng.dts`、Apple 开源 `xnu-11417.140.69`（`43a90889846e00bfb5cf1d255cdc0a701a1e05a4`，Darwin 24.6.0）`osfmk/{arm,arm64,vm,mach}` 源码，以及 `u04-tier1-1130` 实机内核日志（SHA-256 `58fd89e9f0c3d2852ef3507544d50aa3786881b2970f1c2f9010189b844fc031`）。

---

## 0. 执行摘要与工程 Go / No-Go 裁决

### 0.1 核心结论速览

1. **完整 12 GiB（`12,288.0000 MiB`）物理内存真值闭环**：
   - 小米 MIX Fold 2（`zizhan`，SM8475）整机 `12 GiB` LPDDR5 由 `dts/zizhan.dts` `memory@80000000` 的 **6 段 DRAM Bank（`12,049.0000 MiB`）** 与 **3 处 XBL/TrustZone/Gunyah 预挖物理空洞（`239.0000 MiB`）** 精确构成（零未解释字节）。
   - 高地址 `>= 4 GiB`（`[0x8_0000_0000, 0xa_8000_0000)`，共 `10,240.0000 MiB`；`[0xa_8000_0000, 0xb_0000_0000)` 在 12 GiB 机型上**无物理 DRAM**）中，`U-04` Tier 1（`u04-tier1-1130`）已安全纳管 **`9,983.9375 MiB`（`2,555,888` 个 `4 KiB` 页）**；剩余 `256.0625 MiB` 仅为 `64 KiB` M3 魔数保护窗 + `73 MiB` 真 Gunyah EL2 空洞 + `183 MiB` 被 UEFI `.fd` `MemoryMapLib.c` 静态标为 `Reserv` 的 `HYP Reserved`，**加载器层已无可进一步零固件改动回收的高地址空间（`0 MiB`）**。
   - 低地址 `< 4 GiB`（`[0x8000_0000, 0x1_0000_0000)`，共 `2,048.0000 MiB`）扣除 `166 MiB` `TZApps` 物理空洞、全部 **39 段 `no-map`（`604.1445 MiB`）**、`1.75 MiB` 非缓存 `XBL RAMDUMP`、`713.2461 MiB` UEFI `Reserv`（含 `80 MiB` `OEM VM` + `512 MiB` `MTE Reserved` + `74.95 MiB` `VM PIL`）以及 `15.9688 MiB` UEFI FD/活跃栈/页表/`RtData` 后，共剩 **5 段 WB `EfiConventionalMemory`（毛重 `546.0000 MiB`）**。再扣除 `DarwinBoot24` 运行时常驻的 `128.0000 MiB` `pong-panel-pool`、`64 KiB` `pong-audio-dma` 及 DXE 堆中残留的 `BootServices*`/`RuntimeServices*` 页后：
     - **严格避开 DXE 堆 `[0xf800_0000, 0x1_0000_0000)`（`Tier 2a`）**：毛回收 **`+290.0000 MiB`**（`4 KiB` 对齐）/ **`+288.0000 MiB`**（`2 MiB` L2 块对齐）；
     - **含 DXE 堆终态 WB 空闲页（`Tier 2b`）**：毛回收 **`+358.0 ~ +383.0 MiB`**（`4 KiB` 对齐）/ **`+348.0 ~ +374.0 MiB`**（`2 MiB` L2 块对齐）。

2. **28 GiB 物理空洞与 `BOOTSTRAP_TABLE_SIZE` / `pmap` 跨度数学真值（澄清 11-29 初步假说）**：
   - **路径 A（朴素下探 `gPhysBase` 至 `< 4 GiB`，连续跨越 `[0x1_0000_0000, 0x8_0000_0000)` `28 GiB` 空洞，总跨度 `40.00 GiB`）**：触发 **4 道独立致命门禁**——① `start.s` `2 MiB` WB 块映射扫过 `TZApps`/`video_region`/Gunyah 空洞引发 EL2 Stage-2 XPU 同步中止；② 早期页表需求 `84` 页（`336 KiB`）击穿 `BOOTSTRAP_TABLE_SIZE`（`32` 页 = `128 KiB`）在开 MMU 前死循环；③ `physmap` 独占 `40.14 GiB` 撑爆 TTBR1 `48 GiB` KVA 窗口（仅 `zones` 即需 `24 GiB`）；④ `10,485,760` 页线性元数据膨胀 `+442.85 MiB`（`pmap` `+76.70 MiB` + `vm_pages[]` `+366.15 MiB`），**净收益反倒亏损 `-60 ~ -85 MiB`**。结论：**绝对禁止（HARD NO-GO）**。
   - **路径 B（复用 `0001-pong-darwin24.patch` 既有 `pong_ram_ranges[]` 稀疏多段紧凑索引架构，保持 `gPhysBase = 0x8_8020_0000` 主窗口不动）**：
     - 源码实证：`0001` 补丁**已完整实现跳过 28 GiB 空洞的紧凑页索引**（`mem_size = pong_ram_bytes`，`28 GiB` 空洞占 **0 字节** `pmap` 与 `vm_pages[]` 元数据！）。
     - **修正 11-29 对 `BOOTSTRAP_TABLE_SIZE` 的担忧**：`bootstrap_pagetables[BOOTSTRAP_TABLE_SIZE]`（`32` 页）仅在 `start.s` 映射 `4 GiB` 主窗口 `owned[0]`（实耗 `12` 页）并在 `arm_vm_init.c:1954-1959` 按紧凑 `dynamic_memory_begin - gVirtBase`（`~10.9 GiB` 仅需 `26 <= 32` 页）做静态预算检查；而 `pong_map_extra_bank()` 调用的 `alloc_ptpage(FALSE)` 在 `PONG`（无 KTRR/CTRR）下直接从主窗口 `avail_start`（`> 3.8 GiB` 空闲）分配页表，**根本不消耗 `BOOTSTRAP_TABLE_SIZE`**！若对 `< 4 GiB` 回收段强制 `2 MiB`（`ARM_TT_L2_SIZE`）对齐，额外 L3 页表消耗更是严格为 **`0 页（0 B）`**。
     - 路径 B 下每新增 `+356.00 MiB`（`2 MiB` 对齐）`< 4 GiB` RAM 的真实内核元数据开销仅 **`+5.0042 MiB`（`1.41%`）**（`pp_attr_table` `+0.17 MiB` + `pv_head_table` `+0.70 MiB` + `ptd_root_table` `+0.01 MiB` + `vm_pages[]` `48 B/页` `+4.12 MiB`），**净得可用 RAM `+351.00 MiB`（净转化率 `98.59%`）**。

3. **深度源码审计新发现的 3 处 XNU `< gPhysBase` 隐蔽缺陷与 2 处加载器约束**：
   - 即便走路径 B，直接放开 `< 4 GiB` 仍会踩中 `0001` 补丁未覆盖的 3 处内核边界与 2 处 UEFI 终态边界：
     1. **`osfmk/mach/arm/vm_param.h:341` `isphysmem(a)` 漏判所有扩展段（现网 `9,728 MiB` / Tier 1 已受波及的性能退化！）**：`isphysmem(a)` 仍用 `((a - gPhysBase) < gPhysSize)`，导致落在 `owned[1..N-1]`（占现网 `57.7%` 物理页及全部 `< 4 GiB` 页）上的每次可执行缺页都会在 `cache_sync_page()`（`osfmk/arm/caches.c:263-269`）退化为**全核 L1/L2/L3 按组/路全量刷 D-Cache（`FlushPoC_Dcache`）+ 全量清 I-Cache**，而非单页 `4 KiB` PoU 清理！
     2. **`osfmk/arm64/caches_asm.s:470-480` `invalidate_icache(..., phys=TRUE)` 地址下溢**：硬编码 `va = pa - gPhysBase + gVirtBase`，当 `pa < gPhysBase`（如 `< 4 GiB` 段或 `0x8_0000_0000` 段被 `kdp_vm` 物理清缓存）时无符号下溢访问未映射 KVA 触发内核态 Data Abort Panic。
     3. **`osfmk/vm/vm_resident.c:7142-7145` `vm_page_find_contiguous` 过早 `break`**：假设 `vm_pages[]` 按物理页号单调递增，遇到 `page_idx = 0`（`owned[0]` 位于 `0x8_8020_0000 > max_pnum`）立即 `break`，导致排在数组后部的 `< 4 GiB` 页对 `max_pnum = 0xfffff`（32-bit 连续物理内存请求）完全不可见。
     4. **`DarwinBoot.c` `ExitBootServices` 后的活跃 UEFI 栈与 DXE 堆碎片陷阱**：`zizhan_reclaim_post_exit_ram()` 执行时 CPU0 仍运行在 `< 4 GiB` 的 **UEFI Stack `[0xa760_d000, 0xa764_d000)`** 与 **UEFI MMU 页表 `[0xa760_2000, 0xa760_5000)`** 上，且正在遍历位于 DXE 堆 `[0xf800_0000, 0x1_0000_0000)` 内的 `Map` 池缓冲；因此 `[0xa700_0000, 0xa800_0000)` 必须整段硬拉黑，且 `< 4 GiB` 段必须按 `2 MiB` 块对齐裁剪以防 DXE 堆小碎片撑爆 `ptov_table` 线性查找表。

4. **最终工程 Go / No-Go 裁决**：

| 方案分级 | 机制与地址范围 | 相对 Tier 1 (`9,983.94 MiB`) 增量毛收益 | 内核元数据开销 (`pmap` + `vm_pages`) | 相对 Tier 1 **净新增可用 RAM**（相对 `9,728 MiB` 累计净增） | 风险等级 | 工程裁决 |
| --- | --- | ---: | ---: | ---: | :---: | --- |
| **Tier 1（已合入 `main` opt-in）** | 高地址 `[0xa_7000_0000, 0xa_8000_0000)` 终态 WB 回收 | 基线（相对 `9,728 MiB` `+255.94 MiB`） | `3.60 MiB`（相对 `9,728M`） | **已实机验真 `9,983.9375 MiB`**（累计净增 **`+252.34 MiB`**；相对 M3 `9,632M` 净增 **`+347.00 MiB`**） | 极低 | **GO（维持主推，优先长稳转正）** |
| **路径 A：`<4 GiB` 下移 `gPhysBase`** | `gPhysBase = 0x8000_0000`，连续横跨 `28 GiB` 空洞（`40 GiB` 跨度） | `+358 ~ +383 MiB` | **`+442.85 MiB`**（且触发 3 处早期死机/Panic） | **`-84.85 ~ -59.85 MiB`（净收益为负！）** | 致命 | **HARD NO-GO（绝对否决）** |
| **Tier 3：高地址 `HYP Reserved` 裁剪** | 改 `<uefi-zizhan>` `MemoryMapLib.c` 拆 `[0x8_3000_0000, 0x8_4000_0000)` | `+183.00 MiB` | `+2.57 MiB` | **`+180.43 MiB`**（累计 `+432.77 MiB`） | 中高 | **NO-GO / 暂缓**（需重编刷入 UEFI `.fd`，紧邻 2 处 Gunyah EL2 空洞，仅 `+1.8%`） |
| **路径 B `Tier 2a`：`<4 GiB` 稀疏映射（不含 DXE 堆，`2 MiB` 对齐）** | `pong_ram_ranges[]` 纳管 Bank 0 四段 + `[0xf460_0000, 0xf800_0000)` | `+288.00 MiB` | `+4.05 MiB` | **`+283.95 MiB`**（累计 **`+536.29 MiB`**，总受管 `10,271.94 MiB`） | 低（需合入 3 处 XNU 修复） | **主线暂缓（DEFER：单级增量 `< +512 MiB` 门槛）；保留完整 opt-in 规格备选** |
| **路径 B `Tier 2b`：`<4 GiB` 稀疏映射（含 DXE 堆 WB，`2 MiB` 对齐）** | `Tier 2a` + `[0xf800_0000, 0x1_0000_0000)` 终态 `2 MiB` WB 空闲块 | `+348.00 ~ +374.00 MiB` | `+4.89 ~ +5.26 MiB` | **`+343.11 ~ +368.74 MiB`**（累计 **`+595.45 ~ +621.08 MiB`**，总受管 `~10,340 MiB`） | 低中（同上 + 终态 DXE 堆扫描） | **主线暂缓（DEFER：相对 Tier 1 单级净增 `~+351 MiB < +512 MiB`）；规格已完备可随时派工** |
| **独立推荐项：`0050` `isphysmem` / `invalidate_icache` 修复** | 仅修 XNU `vm_param.h` 与 `caches_asm.s` 的多段物理范围判定，**不启 `<4 GiB` 回收** | `0 MiB` | `0 B` | 消除现网 `9,728 MiB` / Tier 1 中 **`57.7%` 物理内存**在可执行缺页时的全核全缓存 `cisw` 刷新开销 | 极低 | **STRONG GO（强烈建议独立派给泳道 A 合入）** |

> **裁决总结**：
> 1. 相对已实机验真的 **Tier 1（`9,983.9375 MiB`）**，MIX Fold 2 整机在 `< 4 GiB` 物理上真实存在的全部可安全移交内存净增量上限为 **`+343 ~ +369 MiB`（`2 MiB` 对齐）** / **`+353 ~ +378 MiB`（`4 KiB` 对齐）**，**严格低于任务书设定的相对当前基线 `+512 MiB` 单级扩容收益门槛**（其余 `< 4 GiB` 空间已被 `604.14 MiB` `no-map`、`166 MiB` `TZApps` 空洞、`592 MiB` `OEM VM + MTE Reserved`、`128 MiB` DPU 面板池及其他固件保留区物理占满）。因此**不建议在当前里程碑冒 `< 4 GiB` 风险强推 Tier 2 上主线**，推荐继续以零元数据膨胀、零低地址风险的 **Tier 1（`9,983.9375 MiB`）** 作为扩容主方案。
> 2. 同时，若按相对出厂默认 `9,728 MiB` 基线累计核算，`Tier 1 + Tier 2b` 稀疏映射可实现 **`+595 ~ +621 MiB`（`> +512 MiB`，总受管 `~10,340 MiB`）** 净正收益。为此本文第 4 节给出了**可直接移交泳道 A/B 实施的完整最小改动规格与 39 段 `no-map` 校验器扩展方案**，并在发现层面额外锁定了一项立刻惠及现网 `9,728 MiB` / Tier 1 的 `isphysmem` 缓存同步性能修复。

---

## 1. MIX Fold 2 (`zizhan`) 完整 12 GiB 物理内存图谱审计

### 1.1 整机 `12,288.0000 MiB` 顶层物理包络（6 段 DRAM + 3 处预挖空洞）

核查 `dts/zizhan.dts:7`、`configs/zizhan-memory-sm8475.json:11-56` 与 `<uefi-zizhan>/Platforms/Xiaomi/zizhanPkg/FdtBlob/sm8475-xiaomi-zizhan.dtb`，整机 `12 GiB` LPDDR5 分布在两段物理包络 `[0x0_8000_0000, 0x1_0000_0000)`（低地址 `2,048.0000 MiB`）与 `[0x8_0000_0000, 0xa_8000_0000)`（高地址 `10,240.0000 MiB`）中，中间隔着 **`[0x1_0000_0000, 0x8_0000_0000)` 长达 `28.00 GiB`（`28,672.0000 MiB`）的无 DRAM 物理地址空洞**：

| 物理区间 | 长度（Hex） | 容量（MiB） | 归属类型 | 设备树 / 固件真值说明 |
| --- | :---: | ---: | --- | --- |
| `[0x0_8000_0000, 0x0_ea00_0000)` | `0x0_6a00_0000` | `1,696.0000` | **DRAM Bank 0** | 低地址主段，包含全部 39 段 `no-map`（`604.1445 MiB`）、UEFI FD/栈、面板池及 4 段 WB 空闲窗 |
| `[0x0_ea00_0000, 0x0_f460_0000)` | `0x0_0a60_0000` | `166.0000` | **物理空洞 #1** | `xbl_tzapps_carveout_hole@ea000000`：不在 `memory@80000000`（含 `trusted_apps_region@ea000000` `57M` + `trusted_apps_ext_region@ed900000` `59M` + XBL 尾部 `50M`；Nothing Phone (2) `pong` 此处空洞仅 `116M`，导致旧 `pong-memory-sm8475.json` 在 `[0xf140_0000, 0xf460_0000)` 溢出 `50.0 MiB`！） |
| `[0x0_f460_0000, 0x1_0000_0000)` | `0x0_0ba0_0000` | `186.0000` | **DRAM Bank 1** | 低地址高段（`0` 段 `no-map`）：前 `58 MiB` 为纯 WB 空闲区，后 `128 MiB` 含 UEFI `DXE Heap`（`124 MiB`）与 `pong-audio-dma` |
| *`[0x1_0000_0000, 0x8_0000_0000)`* | *`0x7_0000_0000`* | *`28,672.0000`* | *架构级地址空洞* | *SM8475 内存控制器未映射区间（不计入 `12,288 MiB` DRAM 容量，但决定线性跨度）* |
| `[0x8_0000_0000, 0x8_3990_0000)` | `0x0_3990_0000` | `921.0000` | **DRAM Bank 2** | 前 `768 MiB` 已归 XNU；后 `153 MiB` `[0x8_3000_0000, 0x8_3990_0000)` 被 UEFI `HYP Reserved` 粗粒度遮蔽 |
| `[0x8_3990_0000, 0x8_39f0_0000)` | `0x0_0060_0000` | `6.0000` | **物理空洞 #2** | `gunyah_hyp_carveout_hole1@839900000`：不在 `memory@80000000`，Gunyah EL2 Hypervisor 私有隔离区 |
| `[0x8_39f0_0000, 0x8_3bd0_0000)` | `0x0_01e0_0000` | `30.0000` | **DRAM Bank 3** | Linux 可用，但被 UEFI `HYP Reserved`（`0x8_3000_0000 + 0x1000_0000`）静态标为 `Reserv` |
| `[0x8_3bd0_0000, 0x8_4000_0000)` | `0x0_0430_0000` | `67.0000` | **物理空洞 #3** | `gunyah_hyp_carveout_hole2@83bd00000`：不在 `memory@80000000`，Gunyah EL2 Hypervisor 私有隔离区 |
| `[0x8_4000_0000, 0x9_0000_0000)` | `0x0_c000_0000` | `3,072.0000` | **DRAM Bank 4** | 已归 XNU（扣除 `[0x8_8000_0000, 0x8_8001_0000)` `64 KiB` M3 高地址魔数保护窗，实管 `3,071.9375 MiB`） |
| `[0x9_0000_0000, 0xa_8000_0000)` | `0x1_8000_0000` | `6,144.0000` | **DRAM Bank 5** | 默认基线管至 `0xa_7000_0000`（`5,888 MiB`）；Tier 1 已回收顶部 `256 MiB` `[0xa_7000_0000, 0xa_8000_0000)` |
| *`[0xa_8000_0000, 0xb_0000_0000)`* | *`0x0_8000_0000`* | *`0.0000`* | *无物理颗粒* | *16 GiB LPDDR5 机型扩展位；12 GiB `zizhan` 在 `>= 0xa_8000_0000` 无任何 DRAM* |
| **总计** | **`0x3_0000_0000`** | **`12,288.0000`** | **6 Banks + 3 Holes** | **DRAM `12,049.0000 MiB` + 物理空洞 `239.0000 MiB` = `12,288.0000 MiB`（`12.00 GiB`）** |

### 1.2 全部 39 段 `no-map` 保留区逐段原名与固件属性核查

对照 `dts/zizhan.dts:12-50`、`sm8475-xiaomi-zizhan.dtb` 原始节点标签与 `<uefi-zizhan>` `MemoryMapLib.c:9-43`，全部 **39 段 `no-map` 保留区（共 `0x25c2_5000` B = `604.14453125 MiB`）** 均严格位于 `< 4 GiB` 的 Bank 0 内，且在 UEFI 中 **0 字节暴露为 `EfiConventionalMemory`**（38 段为 `Reserv`，仅 `region28@a7605000` 为 `RtData`）：

| `zizhan.dts` 节点 | 物理起止区间 | 大小（Hex / MiB） | 原始 Android FDT 节点名 | UEFI `MemoryMapLib` 映射 | XNU / 协处理器活跃引用状态 |
| --- | :---: | ---: | --- | --- | --- |
| `region0@80000000` | `[0x80000000, 0x80600000)` | `0x600000` (`6.0000`) | `hyp_region@80000000` | `HYP` (`Reserv`, `NS_DEVICE`) | Gunyah EL2 Hypervisor 驻留区（禁碰） |
| `region1@80600000` | `[0x80600000, 0x80640000)` | `0x040000` (`0.2500`) | `xbl_dtlog_region@80600000` | `DT BLOB` (`Reserv`, `WB_XN`) | XBL 设备树与引导日志（禁碰） |
| `region2@80800000` | `[0x80800000, 0x80860000)` | `0x060000` (`0.3750`) | `aop_image_region@80800000` | `AOP` (`Reserv`, `UC_XN`) | Always-On Processor 固件区（电源轨/睡眠生死线） |
| `region3@80860000` | `[0x80860000, 0x80880000)` | `0x020000` (`0.1250`) | `aop_cmd_db_region@80860000` | `AOP` (`Reserv`, `UC_XN`) | **`PongPower` / `PongAdreno` / `ZizhanSlpi` 活跃只读映射 `cmd-db`** |
| `region4@80880000` | `[0x80880000, 0x808a0000)` | `0x020000` (`0.1250`) | `aop_config_region@80880000` | `AOP` (`Reserv`, `UC_XN`) | AOP 配置表（禁碰） |
| `region5@808a0000` | `[0x808a0000, 0x808e0000)` | `0x040000` (`0.2500`) | `tme_crash_dump_region@808a0000` | `TME/UEFI Log` (`Reserv`) | TME 安全子系统崩溃转储区 |
| `region6@808e0000` | `[0x808e0000, 0x808e4000)` | `0x004000` (`0.0156`) | `tme_log_region@808e0000` | `TME/UEFI Log` (`Reserv`) | TME 运行日志区 |
| `region7@808e4000` | `[0x808e4000, 0x808f4000)` | `0x010000` (`0.0625`) | `uefi_log_region@808e4000` | `TME/UEFI Log` (`Reserv`) | XBL/UEFI 早期日志区 |
| `region8@80900000` | `[0x80900000, 0x80b00000)` | `0x200000` (`2.0000`) | `smem_region@80900000` | `SMEM` (`Reserv`, `UC_XN`) | **`PongAdsp` / `PongWifi` / `ZizhanSlpi` / `ZizhanMpss` 活跃共享内存 `SMEM`** |
| `region9@80b00000` | `[0x80b00000, 0x80c00000)` | `0x100000` (`1.0000`) | `cpucp_fw_region@80b00000` | `CUCP FW` (`Reserv`, `UC_XN`) | CPUCP 固件驻留区（EPSS/频点协调） |
| `region10@80c00000` | `[0x80c00000, 0x85200000)` | `0x4600000` (`70.0000`) | `cdsp_secure_heap_region@80c00000` | `CDSP Secure Heap` (`Reserv`) | QTEE Stage-2 XPU 隔离区（禁碰） |
| `region11@85200000` | `[0x85200000, 0x85700000)` | `0x500000` (`5.0000`) | ABL 动态注入 `ramoops_region` | `PIL Reserved` (`Reserv`) | **XNU `pong_ramoops_console` (`0x85200000`) + M3 低端魔数页 (`0x85600000`)** |
| `region12@85700000` | `[0x85700000, 0x85e00000)` | `0x700000` (`7.0000`) | `video_region@85700000` | `PIL Reserved` (`Reserv`) | **`ZizhanVpuService` / `VPU-01..03` Iris2 PAS 9 活跃固件 carveout** |
| `region13@88000000` | `[0x88000000, 0x89900000)` | `0x1900000` (`25.0000`) | `slpi_region@88000000` | `PIL Reserved` (`Reserv`) | **`ZizhanSlpi` PAS 12 7 传感器 DSP 活跃固件区** |
| `region14@89900000` | `[0x89900000, 0x8b900000)` | `0x2000000` (`32.0000`) | `cdsp_region@89900000` | `PIL Reserved` (`Reserv`) | CDSP PIL 保留区（PAS XPU 策略绑定） |
| `region15@8b900000` | `[0x8b900000, 0x8b910000)` | `0x010000` (`0.0625`) | `ipa_fw_region@8b900000` | `PIL Reserved` (`Reserv`) | IPA 固件保留区 |
| `region16@8b910000` | `[0x8b910000, 0x8b91a000)` | `0x00a000` (`0.0391`) | `ipa_gsi_region@8b910000` | `PIL Reserved` (`Reserv`) | IPA GSI 通道保留区 |
| `region17@8b91a000` | `[0x8b91a000, 0x8b91c000)` | `0x002000` (`0.0078`) | `gpu_microcode_region@8b91a000` | `PIL Reserved` (`Reserv`) | **`PongAdreno` Adreno 730 ZAP shader PAS 13 活跃驻留区** |
| `region18@8ba00000` | `[0x8ba00000, 0x8bb80000)` | `0x180000` (`1.5000`) | `spss_region_region@8ba00000` | `PIL Reserved` (`Reserv`) | Secure Processor 子系统区 |
| `region19@8bb80000` | `[0x8bb80000, 0x8bbe0000)` | `0x060000` (`0.3750`) | `spu_tz_shared_mem@8bb80000` | `PIL Reserved` (`Reserv`) | SPU-TZ 共享内存 |
| `region20@8bbe0000` | `[0x8bbe0000, 0x8bc00000)` | `0x020000` (`0.1250`) | `spu_modem_shared_mem@8bbe0000` | `PIL Reserved` (`Reserv`) | SPU-Modem 共享内存 |
| `region21@8bc00000` | `[0x8bc00000, 0x9ee00000)` | `0x13200000` (`306.0000`) | `mpss_region@8bc00000` | `PIL Reserved` (`Reserv`) | **`ZizhanMpss` 基带区 + `PongAdsp` 借用 `0x9e980000` 装入 PAS 36 DTB** |
| `region22@9ee00000` | `[0x9ee00000, 0x9f500000)` | `0x700000` (`7.0000`) | `cvp_region@9ee00000` | `PIL Reserved` (`Reserv`) | **`ZizhanSlpi` (`0x9ee00000`) / `ZizhanMpss` (`0x9ee20000`, `0x9f000000`) PAS 暂存与 rmtfs 区** |
| `region23@9f500000` | `[0x9f500000, 0x9fd00000)` | `0x800000` (`8.0000`) | `camera_region@9f500000` | `PIL Reserved` (`Reserv`) | **`ZizhanCamCapture` / `ZizhanCamStream` VFE-lite0 ISP 帧 DMA 活跃缓冲** |
| `region24@9fd00000` | `[0x9fd00000, 0xa2e00000)` | `0x3100000` (`49.0000`) | `adsp_region@9fd00000` | `PIL Reserved` (`Reserv`) | **`PongAdsp` PAS 1 音频/电源管理 DSP 活跃固件区**（比 `pong` 长 `42 MiB`） |
| `region25@a6b80000` | `[0xa6b80000, 0xa6e00000)` | `0x280000` (`2.5000`) | `xbl_ramdump_region@a6b80000` | `DBI Dump` (`Reserv`) | XBL DBI 崩溃转储保留区 |
| `region26@a6e00000` | `[0xa6e00000, 0xa6e40000)` | `0x040000` (`0.2500`) | `xbl_sc_region@a6e00000` | `DBI Dump` (`Reserv`) | XBL 系统缓存保留区 |
| `region27@a6f00000` | `[0xa6f00000, 0xa7000000)` | `0x100000` (`1.0000`) | `global_sync_region@a6f00000` | `Global Sync` (`Reserv`) | SoC 全局同步区 |
| `region28@a7605000` | `[0xa7605000, 0xa760d000)` | `0x008000` (`0.0312`) | ABL 注入 UEFI `Log Buffer` | `Log Buffer` (`RtData`, `WB_XN`) | UEFI 运行时日志缓冲 |
| `region29@b8000000` | `[0xb8000000, 0xbab00000)` | `0x2b00000` (`43.0000`) | `splash_region` (`cont_splash`) | `Display Reserved` (`Reserv`) | **GOP 内屏 `0xb8000000` + `ZizhanOuterProbe` 外屏 `0xb8fc9900` 活跃显存** |
| `region30@e0000000` | `[0xe0000000, 0xe0600000)` | `0x600000` (`6.0000`) | `qheebsp_reserved_region@e0000000` | `VM PIL` (`Reserv`) | Gunyah QHEE BSP 保留区 |
| `region31@e0600000` | `[0xe0600000, 0xe0a00000)` | `0x400000` (`4.0000`) | `cpusys_vm_region@e0600000` | `VM PIL` (`Reserv`) | CPUSYS VM 隔离区 |
| `region32@e0a00000` | `[0xe0a00000, 0xe0b00000)` | `0x100000` (`1.0000`) | `hyp_reserved_region@e0a00000` | `VM PIL` (`Reserv`) | Hypervisor 辅助保留区 |
| `region33@e55f3000` | `[0xe55f3000, 0xe55fc000)` | `0x009000` (`0.0352`) | `trust_ui_vm_qrtr@e55f3000` | `VM PIL` (`Reserv`) | Trusted UI VM QRTR 通道 |
| `region34@e55fc000` | `[0xe55fc000, 0xe5600000)` | `0x004000` (`0.0156`) | `trust_ui_vm_vblk0_ring@e55fc000` | `VM PIL` (`Reserv`) | Trusted UI VM 块环 |
| `region35@e5600000` | `[0xe5600000, 0xe5700000)` | `0x100000` (`1.0000`) | `trust_ui_vm_swiotlb@e5600000` | `VM PIL` (`Reserv`) | Trusted UI VM SWIOTLB |
| `region36@e8800000` | `[0xe8800000, 0xe8900000)` | `0x100000` (`1.0000`) | `tz_stat_region@e8800000` | `TZ STATS` (`Reserv`, `UC_XN`) | TrustZone 统计区 |
| `region37@e8900000` | `[0xe8900000, 0xe9b00000)` | `0x1200000` (`18.0000`) | `tags_region@e8900000` | `TZ STATS` + `QTEE` (`Reserv`) | TrustZone MTE/KeyMint 标签保护区 |
| `region38@e9b00000` | `[0xe9b00000, 0xea000000)` | `0x500000` (`5.0000`) | `qtee_region@e9b00000` | `QTEE` (`Reserv`, `UC_XN`) | Qualcomm QTEE 安全监控器核心区（禁碰） |

### 1.3 `< 4 GiB`（`2,048.0000 MiB`）无间隙逐字节切分与可安全移交区间账本

对 `[0x8000_0000, 0x1_0000_0000)` 执行 55 段无重叠、无空隙全覆盖核验（见 `tools/zizhan/tests/zizhan-memory-map.py:328-346`），除上表 `604.1445 MiB` `no-map` 与 `166.0000 MiB` `TZApps` 物理空洞外，其余 `1,277.8555 MiB` 的真实状态如下：

1. **必须永久排除的非 `no-map` 禁区（共 `731.8555 MiB`）**：
   - **`[0x8064_0000, 0x8080_0000)`（`1.7500 MiB`）`XBL RAMDUMP`**：`MemoryMapLib.c:11` 虽标为 `Conv`（`EfiConventionalMemory`），但属性为 `UNCACHED_UNBUFFERED_XN`（**无 `EFI_MEMORY_WB`**）。若未过滤 `EFI_MEMORY_WB` 交予 XNU 作普通回写页，将触发非缓存别名一致性损坏。
   - **UEFI `Reserv` 粗粒度覆盖缝隙（共 `714.1367 MiB`）**：`TME/UEFI Log` 尾垫 `[0x808f_4000, 0x8090_0000)`（`48 KiB`）、`PIL Reserved` 内部空隙 `[0x85e0_0000, 0x8800_0000)`（`34.0 MiB`）与 `[0x8b91_c000, 0x8ba0_0000)`（`0.8906 MiB`）、`DBI Dump` 前后缀 `[0xa600_0000, 0xa6b8_0000)`（`11.5 MiB`）与 `[0xa6e4_0000, 0xa6f0_0000)`（`0.75 MiB`）、`OEM VM` `[0xbb00_0000, 0xc000_0000)`（`80.0 MiB`）、`MTE Reserved` `[0xc000_0000, 0xe000_0000)`（`512.0 MiB`）、`VM PIL` 中动态 `trust_ui_vm_region` `[0xe0b0_0000, 0xe55f_3000)`（`74.9492 MiB`）及 `TZ STATS` 尾垫 `[0xe970_0000, 0xe980_0000)`（已含于 `region37@e8900000`）。上述区间在 UEFI 内存表中均为 `Type = EfiReservedMemoryType (0)`，`DarwinBoot24.efi` 在不重编固件 `.fd` 的前提下无法也不应触碰。
   - **`[0xa700_0000, 0xa800_0000)`（除 `region28` `32 KiB` 外共 `15.9688 MiB`）UEFI 核心运行区（高危陷阱！）**：包含 `FD Reserved` / `UEFI FD`（`4 MiB`）、`UEFI FD Reserved` `[0xa740_0000, 0xa760_0000)`（含 **M3 `PONG_DIRECT_RECORD` `0xa75ff000`**）、`4 KiB` 空隙 `0xa760_0000`、`Info Blk`（`RtData`）、**`MMU PageTables` `[0xa760_2000, 0xa760_5000)`**、**`UEFI Stack` `[0xa760_d000, 0xa764_d000)`**、`SEC Heap`、`Sched Heap`、`FV Region` 与 `UEFI RESV`（均为 `BsData`）。即便 `ExitBootServices` 之后在概念上 `BsData` 生命周期结束，**`DarwinBoot.c:987-1018` 执行 `zizhan_reclaim_post_exit_ram()` 与调用 `Enter()` 跳板之前，CPU0 的活跃 `SP` 栈指针与当前打开的 `TTBR0_EL1` 页表正驻留在该 `16 MiB` 窗内**！因此 `[0xa700_0000, 0xa800_0000)` 必须整段硬排除。

2. **5 段 `< 4 GiB` 可安全移交 XNU 的 WB `EfiConventionalMemory` 候选区间（毛重 `546.0000 MiB`）**：

| 序号 | 物理起止区间 | 所属 Bank | 毛容量（MiB） | 加载器 / UEFI 扣除项（实机 `u04-tier1-1130` 观测值） | `4 KiB` 对齐净增（MiB） | **`2 MiB` 块对齐净增（MiB）** |
| :---: | :---: | :---: | ---: | --- | ---: | ---: |
| L1 | `[0x0_a2e0_0000, 0x0_a600_0000)` | Bank 0 | `50.0000` | 无（位于 `adsp_region` 尾与 `DBI Dump` 头之间，起止天然 `2 MiB` 对齐） | **`+50.0000`** | **`+50.0000`** |
| L2 | `[0x0_a800_0000, 0x0_b800_0000)` | Bank 0 | `256.0000` | `DarwinBoot.c:895` `AllocateMaxAddress` 预留 **`128.0000 MiB` `pong-panel-pool`**（`u04-tier1-1130` 实测落在 `[0xaa00_0000, 0xb200_0000)`，余 `[0xa800_0000, 0xaa00_0000)` `32M` + `[0xb200_0000, 0xb800_0000)` `96M`） | **`+128.0000`** | **`+128.0000`** |
| L3 | `[0x0_bab0_0000, 0x0_bb00_0000)` | Bank 0 | `5.0000` | 无（起点 `0xbab0_0000` 仅 `1 MiB` 对齐；`2 MiB` 向上对齐至 `0xbac0_0000` 舍去首部 `1 MiB`） | **`+5.0000`** | **`+4.0000`** |
| L4 | `[0x0_e570_0000, 0x0_e880_0000)` | Bank 0 | `49.0000` | 无（起点 `0xe570_0000` 仅 `1 MiB` 对齐；`2 MiB` 向上对齐至 `0xe580_0000` 舍去首部 `1 MiB`） | **`+49.0000`** | **`+48.0000`** |
| L5a | `[0x0_f460_0000, 0x0_f800_0000)` | Bank 1 前段 | `58.0000` | 无（位于 `TZApps` 空洞后、DXE 堆 `0xf800_0000` 之下，起止天然 `2 MiB` 对齐） | **`+58.0000`** | **`+58.0000`** |
| L5b | `[0x0_f800_0000, 0x1_0000_0000)` | Bank 1 后段 | `128.0000` | 含 `124 MiB` `DXE Heap`（`0xf800_0000+0x7c0_0000`）+ 顶部 `4 MiB`：扣除 `BsCode`/`BsData`（含 `GetMap` 的 `Map` 缓冲）、`RtCode`/`RtData` 及 `64 KiB` `pong-audio-dma`（`u04-tier1-1130` 实测 `0xf9da_a000`）后终态 `Conv \| WB` 实余 | **`+68.0 ~ +93.0`** | **`+60.0 ~ +86.0`** |
| **合计** | **`Tier 2a`（L1–L5a，不含 DXE 堆）** | Bank 0+1 | `418.0000` | 仅扣 `128 MiB` `pong-panel-pool`，**零 DXE 堆碎片耦合** | **`+290.0000`** | **`+288.0000`** |
| **合计** | **`Tier 2b`（L1–L5b，含 DXE 堆 WB）** | Bank 0+1 | `546.0000` | 扣 `128 MiB` 面板池 + `64 KiB` 音频池 + DXE 堆非 `Conv` 占用 | **`+358.0 ~ +383.0`** | **`+348.0 ~ +374.0`** |

### 1.4 全子系统静态 PA / IOVA / DMA 冲突核对矩阵

逐一检索 `drivers/` 与 `patches/xnu-ipados18/` 中全部硬编码物理地址、SMMU IOVA 窗口及 `inMemory` / `withPhysicalAddress` 调用，确认上述 L1–L5 区间与所有子系统 **零静态 PA 冲突**：

| 子系统 | 驱动静态 PA / IOVA 引用真值 | 与 L1–L5（`<4 GiB` 回收段）及高地址段冲突核定 |
| --- | --- | --- |
| **Adreno 730 GPU** (`PongAdreno`) | 微码 ZAP 固定 `0x8b91a000`（`region17`）；`cmd-db` `0x80860000`（`region3`）；`0x2000_0000..0x1_0000_0000` 为 GPU SMMU CB0 **虚拟 IOVA 窗口**而非 CPU PA；GPU SMMU OAS = `36-bit`（`< 0x10_0000_0000`） | **零冲突** |
| **内外屏显示与 DPU** (`PongAdrenoScanout` / `ZizhanOuterProbe`) | 启动显存 `0xb800_0000+0x2b0_0000`（内屏 `0xb800_0000`、外屏 `0xb8fc_9900`）位于 `region29` `no-map`；DPU 零拷贝 `128 MiB` `pong-panel-pool` 由加载器以 `EfiReservedMemoryType` 从 L2 预先切走且显式 `step_exclusion` | **零冲突** |
| **Wi-Fi** (`PongWifi` QCA6490) | 共享内存 `SMEM` `0x8090_0000`（`region8`）；64 MiB DMA 环经 APPS SMMU（`0x1500_0000`，`36-bit` OAS）映射至 PCIe IOVA `0x8000_0000..0x8400_0000`，物理页来自 XNU 常规页池 | **零冲突** |
| **UFS 3.1 存储** (`NativeUfs`) | 控制器 MMIO `< 0x0200_0000`；`ramoops` 控制台位于 `0x8520_0000`（`region11`）；`128 KiB` 传输缓冲走固定 IOVA `0x1000_0000` 经 APPS SMMU `36-bit` OAS 映射 | **零冲突** |
| **SLPI 传感器与 MPSS** (`ZizhanSlpi` / `ZizhanMpss`) | 固件区 `0x8800_0000`（`region13`）、`0x8bc0_0000`（`region21`）与 PAS/rmtfs 窗口 `0x9ee0_0000..0x9f50_0000`（`region22`）全属 `no-map` + `PIL Reserved` | **零冲突** |
| **ADSP 音频与电源** (`PongAdsp`) | 固件区 `0x9fd0_0000+0x310_0000`（`region24`），PAS 36 DTB 借用 `0x9e98_0000`（`region21` 内）；`64 KiB` `pong-audio-dma` 为 `EfiReservedMemoryType` 且显式 `step_exclusion` | **零冲突** |
| **Iris2 视频硬解** (`ZizhanVpu*`) | PAS 9 固件区固定 `0x8570_0000+0x70_0000`（`region12`）；HFI 队列、DPB/内部缓冲与 `MiniIOSurface` 零拷贝帧均经 APPS SMMU `SID 0x2180/0x2184` 映射至 VPU IOVA `0x2580_0000..0xe000_0000`（`36-bit` OAS） | **零冲突** |
| **三摄 ISP** (`ZizhanCam*`) | VFE-lite0 帧缓冲固定 `0x9f50_0000+0x80_0000`（`region23` `no-map`） | **零冲突** |

---

## 2. XNU `BOOTSTRAP_TABLE_SIZE`、`arm_vm_init` 与 `pmap` 跨度数学核算

### 2.1 Darwin 24 (`PONG`) 页粒度与地址空间编译期真值

核查 `patches/xnu-ipados18/0001-pong-darwin24.patch`（`MASTER.arm64.pong`、`pexpert/pexpert/arm64/PONG.h:1-34`、`osfmk/arm/pmap/pmap.h:115-138`）及 `u04-tier1-1130.klog.txt` 实机启动日志：

- **硬件与内核页大小**：未定义 `APPLE_ARM64_ARCH_FAMILY` 与 `__ARM_16K_PG__`，因此 **`ARM_PGBYTES = PAGE_SIZE = 4,096 B`（`4 KiB`）**；定义 `__ARM64_PMAP_SUBPAGE_L1__ = 1`，页表层级为 **`L1 = 1 GiB`、`L2 = 2 MiB`（`ARM_TT_TWIG_SIZE`）、`L3 = 4 KiB`**。
- **监控器状态**：`NO_MONITOR = 1`（`XNU_MONITOR = 0`、`CONFIG_SPTM = 0`），无 `!KERNEL_INTEGRITY_KTRR/CTRR` 只读页表锁死约束。
- **TTBR1 内核虚拟地址窗口**：`gVirtBase = 0xfffffff0_00000000`，`VM_MAX_KERNEL_ADDRESS = 0xfffffffb_ffffffff`（可用总跨度恰好 **`48.00 GiB`**）。在 `u04-tier1-1130` 实机日志中，`physmap` 结束于 `0xfffffff2_c3800000`（占 `~11.05 GiB`），其后 `compressor`（`4,736 MiB`）、`zones`（`24,576 MiB` = `24 GiB`）、`gIOKitPageableFixed`（`1,536 MiB`）与 `kmem_*` 一直排布到 `0xfffffffb_fe43a000`，距 `VM_MAX_KERNEL_ADDRESS` 仅余 **`27.77 MiB`**。
- **核心元数据结构精确字节数（经 `clang -arch arm64` 与实机页账双重交叉验证）**：
  - `sizeof(pp_attr_t) = 2 B`（`pmap_data.h:1117`）；
  - `sizeof(pv_entry_t *) = 8 B`（`pmap_data.c:638`）；
  - `PT_INDEX_MAX = 1`，`sizeof(pt_desc_t) = 32 B`，`sizeof(ptd_info_t) = 4 B`，`MAX_L2_CLINE_BYTES = 64 B` $\Rightarrow$ 每 `4 KiB` 页容纳 **`ptd_per_page = 112` 个 PTD**（`3,584 B` `pt_desc` + `448 B` `ptd_info` = `4,032 B <= 4,096 B`，见 `pmap_data.c:578-608`）；
  - `XNU_VM_HAS_LINEAR_PAGES_ARRAY = 1`（`vm_page.h:90`），不携带尾部 `vmp_phys_page` 字段，**`sizeof(struct vm_page) = 48 B`**。
  - **实机页数反向验算（零误差吻合）**：`u04-tier1-1130` 总受管 `10,468,917,248 B = 2,555,888` 页；日志打印 `vm_page_bootstrap: 2487092 free pages, 68796 wired pages`（`2,487,092 + 68,796 = 2,555,888`！）。按 `vm_resident.c:2383-2387` 公式 `divisor = PAGE_SIZE + sizeof(struct vm_page) = 4096 + 48 = 4144 B`，`vm_pages[]` 线性数组占用 `2,487,092 × 48 B = 119,380,416 B`（`29,146` 页 = **`113.8516 MiB`**），与早期内核镜像/ramdisk/`pmap` 占用的 `39,650` 页（`154.88 MiB`）相加恰好等于实测 `68,796` wired pages。

### 2.2 路径 A（下探 `gPhysBase` 跨越 28 GiB 空洞）的四重致命失效证明

若不用稀疏多段表，而是直接将 `Args->PhysicalBase`（`gPhysBase`）从高地址 `0x8_8020_0000` 下移到 `< 4 GiB`（例如 `0x8000_0000` 或 `0xa2e0_0000`，物理上界 `0xa_8000_0000`，总跨度 `S = 39.34 ~ 40.00 GiB`），将同时撞毁以下 **4 道硬约束**：

1. **门禁 A1 — `start.s` 早期 `2 MiB` 块映射触发 Gunyah EL2 Stage-2 XPU 同步中止**：
   `osfmk/arm64/start.s` `create_bootstrap_mapping` 对 `[gPhysBase, gPhysBase + BA_MEM_SIZE)` 全段无差别建立 `CACHE_ATTRINDX_WRITEBACK` 可缓存 `2 MiB` L2 Block 映射。CPU 分支预测与预取器一旦投机读取 `[0xea00_0000, 0xf460_0000)`（`TZApps`）、`0xe9b0_0000`（`QTEE`）或 `[0x8_3990_0000, 0x8_4000_0000)`（Gunyah EL2 空洞），立即触发 EL2 Stage-2 权限违例死机。
2. **门禁 A2 — 击穿 `BOOTSTRAP_TABLE_SIZE`（`32` 页 = `128 KiB`）导致开 MMU 前死循环**：
   按 `arm_vm_init.c:1954-1959` 精确公式：
   $$\text{l1\_entries} = 1 + \left\lceil \frac{\text{bytes\_mapped}}{1\text{ GiB}} \right\rceil = 1 + 40 = 41, \quad \text{pages\_used} = 2 \times (\text{l1\_entries} + 1) = 84\text{ 页 } (336\text{ KiB})$$
   远超 `0001-pong-darwin24.patch:10132` 定义的 `BOOTSTRAP_TABLE_SIZE = ARM_PGBYTES * 32`（`32` 页 = `128 KiB`；`<UniXNU-pin>/patches/xnu/native-4k-bootstrap-capacity.patch` 默认更是仅 `16` 页 = `64 KiB`），在 `start.s` `Lbootstrap_tables_exhausted` 直接停机（连 `ramoops` 控制台都尚未初始化）。
3. **门禁 A3 — 撑爆 TTBR1 `48 GiB` 内核虚拟地址空间**：
   `physmap_end = physmap_base + 40 GiB + 72 * 2 MiB` 将推高至 `~0xfffffffa_0b200000`，距 `VM_MAX_KERNEL_ADDRESS`（`0xfffffffb_ffffffff`）仅剩 **`7.93 GiB`**，连 `zones` 子图（固定需求 `24 GiB`）的三分之一都放不下，在 `arm_vm_init.c:1945` 或 `zone_bootstrap` 必然 Panic。
4. **门禁 A4 — `28 GiB` 空洞导致 `pmap` + `vm_pages[]` 元数据吞噬 `+442.85 MiB`（净收益倒挂为负！）**：
   当 `mem_size = 40 GiB`（`npages = 10,485,760`）时：
   - `pp_attr_table`：`10,485,760 × 2 B = 20.0000 MiB`（较 Tier 1 暴增 `+15.1250 MiB`）；
   - `pv_head_table`：`10,485,760 × 8 B = 80.0000 MiB`（较 Tier 1 暴增 `+60.5000 MiB`）；
   - `ptd_root_table`：`366` 页 = `1.4297 MiB`（`+1.0781 MiB`）；
   - 若线性 `vm_pages[]` 覆盖全跨度：`10,485,760 × 48 B = 480.0000 MiB`（暴增 `+366.1484 MiB`）。
   四项合计额外吃掉 **`+442.8515 MiB` 真物理 RAM**，比 `< 4 GiB` 可回收总量（`+358 ~ +383 MiB`）还多出 **`60 ~ 85 MiB`**！

### 2.3 路径 B（`PongPlatform24` 稀疏多段紧凑索引架构）精确字节账本

核查 `0001-pong-darwin24.patch:10157-10232, 10296-10502, 12055-12132` 证实：**`PongPlatform24` 早已用紧凑页索引彻底绕开了 28 GiB 空洞问题**：

1. **主窗口锚定高地址，`28 GiB` 空洞零元数据膨胀**：
   - `Args->PhysicalBase`（`gPhysBase`）保持在 Bank 4/5 内的 `4 GiB` 连续主窗口 `owned[0]`（实测 `0x8_8020_0000..0x9_8020_0000`，`gPhysSize = real_phys_size = 4 GiB`）。
   - 其余所有高低地址段作为 `owned[1..N-1]` 填入 `pong_ram_ranges[1..N-1]`，每个段记录紧凑起始页号 `first_page = cumulative_bytes >> 12`，并令 **`mem_size = pong_ram_bytes`**（纯拥有段字节之和，`0001:10488`）。
   - `pa_index(pa)`（`pmap_data.h:102` $\rightarrow$ `pmap_pong_pa_index`）、`pmap_page_object_offset(pa)`（`pmap_data.c:1213`）、`VM_PAGE_GET_PHYS_PAGE(m)`（`vm_page.h:439`）与 `vm_page_find_canonical(pnum)`（`vm_resident.c:2843`）全部基于紧凑索引 `[0, atop(pong_ram_bytes))` 运作。事实上，现网 `9,728 MiB` 与 Tier 1 中的 `owned[1..3]`（`0x8_0000_0000`、`0x8_4000_0000`、`0x8_8001_0000`）**本来就已经位于 `gPhysBase`（`0x8_8020_0000`）之下**（正如 `0001:10159-10160` 注释所言：*“PA - gPhysBase may underflow for a bank below the primary one”*）！

2. **`BOOTSTRAP_TABLE_SIZE` 与 `alloc_ptpage()` 真实分配路径核查（重要澄清）**：
   - `start.s` 仅对 `BA_MEM_SIZE = 4 GiB` 主窗口建立早期恒等/KVA 映射，仅消耗 `bootstrap_pagetables` `32` 页中的 **`12` 页**（V=P 与 KVA 各 `1` 页 L1 + `5` 页 L2）。
   - `arm_vm_init.c:1954-1959` 的 `DEVELOPMENT` 断言按**紧凑虚拟跨度** `bytes_mapped = dynamic_memory_begin - gVirtBase` 核算：即使加上 `+383 MiB` `< 4 GiB` 段，`bytes_mapped` 仅从 `~10.55 GiB` 增至 `~10.93 GiB` $\Rightarrow$ `l1_entries = 1 + ceil(10.93) = 12` $\Rightarrow$ **`pages_used = 2 * (12 + 1) = 26 页 <= 32 页`**，完全不会触发 `BOOTSTRAP_TABLE_SIZE` Panic（上限可达 `14.0 GiB` 受管内存）。
   - 更关键的是，`arm_vm_physmap_init` 调用 `pong_map_extra_bank()` 为额外段补齐 L3 页表时，所调 `alloc_ptpage(FALSE)`（`arm_vm_init.c:456-481`）在无 KTRR/CTRR 的 `PONG` 上走 `vaddr = phystokv(avail_start); avail_start += ARM_PGBYTES;`，**直接从 `4 GiB` 主窗口的 `avail_start` 切页，消耗 `bootstrap_pagetables` 0 字节**！且若将 `< 4 GiB` 段按 `2 MiB`（`ARM_TT_L2_SIZE`）对齐，`pong_map_extra_bank()`（`0001:10416-10424`）全程走 `2 MiB` L2 Block 映射，连 `avail_start` 上的额外 L3 页表都是 **0 页**！

3. **各方案精确字节级元数据与净收益对照总账本**：

$$\Delta \text{PMAP}(\Delta B) = \frac{\Delta B}{4096}\times (2 + 8) + \Delta N_{\text{ptd\_pages}}\times 4096 + N_{\text{unaligned}}\times 8192, \quad \Delta \text{VM\_PAGES}(\Delta B') = \left\lceil \frac{\Delta B'}{4096 + 48} \right\rceil \times 48$$

| 指标项 | 默认基线 (`9,728 MiB`) | **Tier 1 (`DEVICE_VERIFIED`)** | **路径 B `Tier 2a`（不含 DXE 堆，`2 MiB` 对齐）** | **路径 B `Tier 2b`（含 DXE 堆中值，`2 MiB` 对齐）** | **路径 A（朴素下移 `gPhysBase` 跨 `28 GiB` 空洞）** |
| --- | ---: | ---: | ---: | ---: | ---: |
| XNU `mem_size` 受管总字节 | `10,200,547,328 B` (`9,728.0000 MiB`) | `10,468,917,248 B` (`9,983.9375 MiB`) | `10,770,907,136 B` (`10,271.9375 MiB`) | `10,842,210,304 B` (`10,339.9375 MiB`) | `42,949,672,960 B` (`40,960.0000 MiB` 跨度) |
| 总物理页数 `npages` (`4 KiB`) | `2,490,368` | `2,555,888` | `2,629,616` | `2,647,024` | `10,485,760` |
| `bootstrap_pagetables` 预算页数 | `26 / 32` 页 (`PASS`) | `26 / 32` 页 (`PASS`) | `26 / 32` 页 (`PASS`) | `26 / 32` 页 (`PASS`) | **`84 / 32` 页 (`HANG`)** |
| TTBR1 `physmap` 结束剩余 KVA | `~37.20 GiB` (`PASS`) | `~36.95 GiB` (`PASS`) | `~36.67 GiB` (`PASS`) | `~36.60 GiB` (`PASS`) | **`~7.86 GiB` (`PANIC`)** |
| `pp_attr_table` (`2 B/页`) | `4.7500 MiB` | `4.8750 MiB` | `5.0156 MiB` | `5.0488 MiB` | `20.0000 MiB` |
| `pv_head_table` (`8 B/页`) | `19.0000 MiB` | `19.5000 MiB` | `20.0625 MiB` | `20.1953 MiB` | `80.0000 MiB` |
| `ptd_root_table` (`112 PTD/页`) | `0.3398 MiB` (`87` 页) | `0.3516 MiB` (`90` 页) | `0.3594 MiB` (`92` 页) | `0.3633 MiB` (`93` 页) | `1.4297 MiB` (`366` 页) |
| 额外段首尾 L3 页表 | `0.0000 MiB` | `0.0078 MiB` (`2` 页) | `0.0078 MiB` (`2` 页) | `0.0078 MiB` (`2` 页) | — |
| `vm_pages[]` 线性数组 (`48 B/页`) | `~110.90 MiB` | **`113.8516 MiB`** (`29,146` 页) | `117.1869 MiB` | `117.9750 MiB` | `480.0000 MiB` |
| **相对 Tier 1 元数据总增量** | `-3.60 MiB` | `0.0000 MiB` | **`+4.0463 MiB`** (`1.40%`) | **`+5.0042 MiB`** (`1.41%`) | **`+442.8515 MiB`** |
| **相对 Tier 1 净增可用自由 RAM** | `-252.34 MiB` | **`0.0000 MiB`（锚点）** | **`+283.9537 MiB`** | **`+350.9958 MiB`**（区间 `+343.1 ~ +368.7 MiB`） | **`-84.85 ~ -59.85 MiB`** |
| **相对默认 `9,728 MiB` 累计净增** | `0.00 MiB` | **`+252.34 MiB`** | **`+536.29 MiB`** | **`+603.34 MiB`** | 负收益 / 无法启动 |

### 2.4 路径 B 下新发现的 3 处 XNU `< gPhysBase` 隐蔽缺陷（必读）

尽管 `0001` 补丁已完备处理 `pmap` 与 `vm_pages[]` 紧凑索引，本次全树扫描在 `osfmk` 非 `pmap` 路径中揪出了 **3 处仍假定单段连续内存 `[gPhysBase, gPhysBase + gPhysSize)` 的漏网代码**：

1. **缺陷 K-1（高价值发现，现网 `9,728 MiB` 与 Tier 1 均已触发）：`osfmk/mach/arm/vm_param.h:341` `isphysmem(a)` 漏判扩展段，导致全核缓存按组/路全刷风暴**
   - 现状：`#define isphysmem(a) (((vm_address_t)(a) - gPhysBase) < gPhysSize)` 仅认 `owned[0]`（`4,096 MiB`）。
   - 后果：在 `osfmk/arm/caches.c:257-270` `cache_sync_page(ppnum_t pp)` 中：
     ```c
     if (isphysmem(paddr)) {
         InvalidatePoU_IcacheRegion(phystokv(paddr), PAGE_SIZE); // 仅刷单页 64 条缓存行 (4 KiB)
     } else {
         FlushPoC_Dcache();     // 遍历 Cortex-X2/A710/A510 L1/L2/L3 全部 set/way 执行 dc cisw！
         InvalidatePoU_Icache(); // ic ialluis 广播全核清指令缓存！
     }
     ```
     现网 `9,728 MiB` 中有 `5,632 MiB`（`57.9%`）、Tier 1 中有 `5,887.9 MiB`（`59.0%`）位于 `owned[1..4]`；若再加入 `< 4 GiB` 段，比例更高。凡可执行代码页分配在这些段上，`vm_fault_enter` 调用 `cache_sync_page` 时全部误走 `else` 慢路径！同理 `dcache_incoherent_io_flush64` / `store64` 也会因 `!isphysmem` 退化走 `pmap_map_cpu_windows_copy` 窗口重映射。
   - 最小修复：在 `vm_param.h` `#ifdef PONG` 分支将 `isphysmem(a)` 改为 `pmap_pong_pa_valid((uint64_t)(a))`（`pong_ram_ranges` 全部段均已映射进 `ptov_table`，`phystokv(paddr)` 对所有拥有段恒成立）。

2. **缺陷 K-2（安全隐患）：`osfmk/arm64/caches_asm.s:467-481` `invalidate_icache(..., phys=TRUE)` 无符号减法下溢**
   - 现状：当 `w2 (phys) != 0` 时，汇编直接计算 `x0 = x0 - gPhysBase + gVirtBase`，未查 `ptov_table`。
   - 后果：一旦 `kdp_vm.c` 等调用方对 `pa < gPhysBase`（包括现网 `0x8_0000_0000..0x8_8020_0000` 及 `< 4 GiB` 段）传入 `phys = TRUE`，`x0` 下溢至非法虚拟地址引发内核崩溃。
   - 最小修复：`PONG` 下当 `w2 != 0` 时先 `bl EXT(phystokv)` 再跳入 `InvalidatePoU_IcacheRegion`。

3. **缺陷 K-3（32-bit 连续分配语义）：`osfmk/vm/vm_resident.c:7142-7145` `vm_page_find_contiguous` 过早中止**
   - 现状：`if (max_pnum && VM_PAGE_GET_PHYS_PAGE(m) > max_pnum) { break; }` 假设 `vm_pages[]` 按物理地址升序排列。
   - 后果：由于 `owned[0]`（`pnum >= 0x880200`）排在 `vm_pages[0..]` 最前面，任何带 `max_pnum = 0xfffff`（如 `IOBufferMemoryDescriptor::inTaskWithPhysicalMask(..., 0x00000000fffff000ULL)`）的 32-bit DMA 分配在检查第 `0` 个元素时立即 `break` 返回 `KERN_NO_SPACE`，完全扫不到排在 `vm_pages[]` 尾部的 `< 4 GiB` 物理页。
   - 最小修复：`#ifdef PONG` 下将该处 `break;` 改为 `RESET_STATE_OF_RUN(); goto did_consider;`，使扫描继续跨过 `> 4 GiB` 段命中 `< 4 GiB` 段。

---

## 3. 高地址剩余可安全回收区间评估（`0x8_0000_0000..0xb_0000_0000`）

在不跨越 `28 GiB` 空洞的高地址区间 `[0x8_0000_0000, 0xb_0000_0000)` 内逐段清点：

| 高地址子区间 | 容量（MiB） | 当前归属与硬件状态 | 零元数据膨胀回收可行性与风险评级 |
| --- | ---: | --- | --- |
| `[0x8_0000_0000, 0x8_3000_0000)` | `768.0000` | Bank 2 前段：**已在基线与 Tier 1 归 XNU 管理** | 已回收（`0 MiB` 剩余） |
| `[0x8_3000_0000, 0x8_3990_0000)` | `153.0000` | Bank 2 尾段：Linux 可用，但被 `<uefi-zizhan>` `MemoryMapLib.c:43` `HYP Reserved`（`0x830000000+0x10000000`）静态标为 `Reserv` | **Tier 3（`NO-GO` / 暂缓）**：加载器见 `EfiReservedMemoryType` 无法回收；必须改 `MemoryMapLib.c` 重编 `.fd`，且紧贴下方 `6 MiB` 真 Gunyah EL2 空洞 |
| `[0x8_3990_0000, 0x8_39f0_0000)` | `6.0000` | **Gunyah EL2 物理空洞 #2**（不在 `memory@80000000`） | **绝对不可回收**（Stage-2 XPU 隔离，触碰即死机） |
| `[0x8_39f0_0000, 0x8_3bd0_0000)` | `30.0000` | Bank 3：同上被 UEFI `HYP Reserved` 覆盖 | **Tier 3（`NO-GO` / 暂缓）**：夹在两处真 Gunyah EL2 空洞正中间，需重编 `.fd`，收益仅 `+30 MiB`（与上段合计毛 `+183 MiB` / 净 `+180.4 MiB`），风险收益比极差 |
| `[0x8_3bd0_0000, 0x8_4000_0000)` | `67.0000` | **Gunyah EL2 物理空洞 #3**（不在 `memory@80000000`） | **绝对不可回收**（Stage-2 XPU 隔离） |
| `[0x8_4000_0000, 0x8_8000_0000)` | `1,024.0000` | Bank 4 前段：**已在基线与 Tier 1 归 XNU 管理** | 已回收（`0 MiB` 剩余） |
| `[0x8_8000_0000, 0x8_8001_0000)` | `0.0625` | M3 `BootShim` / `AndroidHandoff` `0x5241×128` 魔数页 `64 KiB` 保护窗 | **必须保留**（保障 M3 双启动契约，仅 `64 KiB`） |
| `[0x8_8001_0000, 0xa_7000_0000)` | `7,935.9375` | Bank 4 后段 + Bank 5 主体：**已在基线与 Tier 1 归 XNU 管理** | 已回收（`0 MiB` 剩余） |
| `[0xa_7000_0000, 0xa_8000_0000)` | `256.0000` | Bank 5 顶段：**已在 `U-04` Tier 1（`0e6689fa`）实机验真回收** | **已完成回收（`DEVICE_VERIFIED`）** |
| `[0xa_8000_0000, 0xb_0000_0000)` | `0.0000` | 12 GiB 机型无物理 DRAM | 无物理内存 |

> **附：关于 MPSS / CDSP / Camera / VPU 等 PIL 保留区能否回收的核查结论**
> 1. 上述全部协处理器保留区均位于 **`< 4 GiB` Bank 0**（`0x80c0_0000..0xa2e0_0000`），**不在 `>= 4 GiB` 高地址区**；
> 2. 它们同时具有 `dts/zizhan.dts` `no-map` 属性、UEFI `PIL Reserved`（`EfiReservedMemoryType` + `UNCACHED_UNBUFFERED_XN`）属性以及 QTEE PAS / Gunyah Stage-2 XPU 策略绑定，且其中绝大部分已被本仓驱动实际使用（`PongAdsp` 用 `adsp_region@9fd00000` 及 `mpss_region` 内 `0x9e980000` 存放 PAS 36 DTB、`ZizhanSlpi`/`ZizhanMpss` 用 `slpi_region@88000000` / `mpss_region@8bc00000` / `cvp_region@9ee00000`、`ZizhanCam*` 用 `camera_region@9f500000`、`ZizhanVpuService` 用 `video_region@85700000`、`PongAdreno` 用 `gpu_microcode@8b91a000`）。**39 段 `no-map` 中可安全移交 XNU 作通用 WB 内存的字节数严格为 `0 B`**。

---

## 4. `DarwinBoot24.efi`、XNU 补丁与 `tools/zizhan/tests/` 最小可落地设计规格（Opt-In）

若后续为 4K 多路视频 DPB 或重度多任务后台驻留决定启用路径 B（`Tier 1 + Tier 2b`，相对 `9,728 MiB` 累计净增 **`~+603 MiB`**，总受管 **`~10,340 MiB`**），以下为严格隔离、零触碰默认 `9,728 MiB` 与已验真 `tier1` 的最小实施规格（可直接分派泳道 A / B 执行）：

### 4.1 严格 Opt-In 安全边界契约（四层门锁）

1. **默认零变动**：`configs/pong-memory-sm8475.json`、默认 `--memory-profile baseline`（`9,728 MiB`）及已验真 `--memory-profile zizhan-tier1`（`9,983.9375 MiB`，`/chosen/zizhan-memory-tier1` `version = 1`）保持 **100% 字节级不变**。
2. **显式打包门锁**：新增 `--memory-profile zizhan-tier2`（别名 `tier2`；`ci_boot_ufs.sh` 对应 `ZIZHAN_MEM_PROFILE=tier2`），仅在该模式下将 `configs/zizhan-memory-sm8475.json` 的 `allocatable`（5 段 `<4 GiB` + 4 段 `>=4 GiB` 共 9 段）编码进 `/chosen/pong-allocatable-ram`，并写入 `/chosen/zizhan-memory-tier1` **`version = 2`**（24 字节：`<QQQ> (2, 0x8_8000_0000, 0x10000)`）；独立产出加载器至隔离目录 `mac-build/darwinboot24-tier2/DarwinBoot24.efi`。
3. **运行时加载器门锁**：即使镜像打包为 `zizhan-tier2`，`DarwinBoot24.efi` 仍必须检测到命令行显式带 **`zizhan_mem_tier=2`**（或默认允许降级开关：传 `zizhan_mem_tier=1` 立即退回纯高地址 Tier 1 `9,983.9375 MiB`，传 `zizhan_mem_tier=0` 退回 `9,728 MiB`，传 `pong_ram_banks=0` 退回 `4,096 MiB` 单主窗）。
4. **`ExitBootServices` 前后双阶段隔离**：
   - **`ExitBootServices` 之前（`ClaimPongRam`）**：维持 `Start = MAX(..., 0x1_0000_0000ULL)` **绝对不碰 `< 4 GiB`**，确保 UEFI DXE 堆、`Root->Close`、日志落盘与固件 `ExitBootServices` 回调拥有充裕低端内存；
   - **`ExitBootServices` 之后（`zizhan_reclaim_post_exit_ram`）**：仅在终态 `Map` 上对 `Type == EfiConventionalMemory && (Attribute & EFI_MEMORY_WB)` 描述符求交，且对 `< 4 GiB` 段强制执行 **`2 MiB`（`0x200000`）块对齐内缩裁剪**（`seg_start = (cur + 0x1fffffULL) & ~0x1fffffULL`，`seg_end = next_cut & ~0x1fffffULL`）。此举一举三得：① `pong_map_extra_bank` 额外 L3 页表恒为 `0` 页；② `< 4 GiB` 新增 `ptov_table` 表项封顶 `<= 7` 项（总 `ptov_index <= 12 << 72`，保护 `phystokv()` 线性查找热路径性能）；③ 自动滤除 DXE 堆内夹杂在 `BsData`/`RtData` 之间的亚 `2 MiB` 零碎空隙。

### 4.2 精确最小文件修改清单

| 泳道 | 目标文件 | 最小改动内容 |
| :---: | --- | --- |
| **泳道 A（XNU 补丁）** | `patches/xnu-ipados18/0050-zizhan-banked-ram-lowmem-hygiene.patch` + `patches/xnu-ipados18/series` | ① `osfmk/mach/arm/vm_param.h:341`：`#ifdef PONG` 下声明 `bool pmap_pong_pa_valid(uint64_t)` 并令 `isphysmem(a)` 调 `pmap_pong_pa_valid((uint64_t)(a))`（建议独立先行合入，直接消除现网 `57.7%` 页面的全缓存 `FlushPoC_Dcache` 退化）；<br>② `osfmk/arm64/caches_asm.s:470-480`：`PONG` 下 `invalidate_icache` 当 `w2 != 0` 时调用 `EXT(phystokv)` 替代 `x0 - gPhysBase + gVirtBase`；<br>③ `osfmk/vm/vm_resident.c:7142-7145`：`PONG` 下 `vm_page_find_contiguous` 将 `> max_pnum` 分支由 `break;` 改为 `RESET_STATE_OF_RUN(); goto did_consider;`；<br>④ `osfmk/arm/pmap/pmap.h:132`（纵深防御）：`BOOTSTRAP_TABLE_SIZE` 由 `ARM_PGBYTES * 32` 扩至 `ARM_PGBYTES * 48`（仅增 `64 KiB` 静态页表池）。 |
| **泳道 B（Loader & 脚本）** | `drivers/DarwinBoot24/DarwinBootPkg/Driver/ZizhanMemoryReclaim.h` + `DarwinBoot.c` | ① 新增 `ZIZHAN_TIER2_VERSION = 2ULL`、`ZIZHAN_LOW_RAM_FLOOR = 0x80000000ULL`、`ZIZHAN_L2_BLOCK_MASK = 0x1FFFFFULL` 与 **`ZIZHAN_UEFI_CORE_GUARD_BASE = 0xA7000000ULL` / `END = 0xA8000000ULL`**（整段封死 UEFI FD/活跃栈/页表/`RtData`/M3 `0xa75ff000`）；<br>② 扩展命令行解析支持 `zizhan_mem_tier={0,1,2}`（`ver == 1` 最高激活级别 `1` 锁死 `>= 4 GiB`；`ver == 2` 需 `tier == 2` 才放开 `[0x8000_0000, 0x1_0000_0000)`，传 `tier=1` 仍仅收高地址 Tier 1）；<br>③ 对 `cur < 0x1_0000_0000ULL` 的交集片段统一按 `2 MiB` 块边界向内取整，并内置 39 段 `no-map` 静态区间表（或包裹包络表）二次兜底校验。 |
| **泳道 B（配置 & 打包）** | `scripts/zizhan_memory_profile.py`、`scripts/pong_adt_contract.py`、`scripts/build-ipados18-bootimg-local.py`、`tools/zizhan/mac/ci_boot_ufs.sh` | 新增 `zizhan-tier2`（别名 `tier2`）编码 `cfg['allocatable']` + `<QQQ>(2, 0x880000000, 0x10000)`，并在 `build-ipados18-bootimg-local.py` 增加旧 Tier 1 加载器无法用于 `zizhan-tier2` 的标记符号拒收门禁。 |
| **泳道 B（宿主机单测）** | `tools/zizhan/tests/zizhan-memory-map.py` + `tools/zizhan/tests/zizhan-memory-reclaim.c` | 见 4.3 节 39 段 `no-map` 全覆盖负向注入与 ASan/UBSan 校验器规格。 |

### 4.3 `tools/zizhan/tests/` 39 段 `no-map` 零重叠与终态碎片校验器扩展规格

在现有 `zizhan-memory-map.py` 与 `zizhan-memory-reclaim.c` 基础上新增 4 组宿主机确定性门禁（macOS `clang` + Linux `gcc:14` `-fsanitize=address,undefined -Wall -Wextra -Werror` + iOS 18 `-mkernel`）：

1. **全量 39 段 `no-map` + 3 处空洞恶意固件注入扫掠测试（`test_tier2_all_39_nomap_and_holes_rejected`）**：
   由 Python 从 `dts/zizhan.dts` 自动生成包含全部 39 段 `no-map`、3 处物理空洞、`[0x8064_0000, 0x8080_0000)` `XBL RAMDUMP`、`[0xa700_0000, 0xa800_0000)` UEFI 栈/FD 区、`[0xaa00_0000, 0xb200_0000)` `pong-panel-pool` 与 `[0xf9da_a000, 0xf9db_a000)` `pong-audio-dma` 的合成恶意 UEFI `Map`（故意全部伪造为 `EfiConventionalMemory | EFI_MEMORY_WB`），断言 `zizhan_reclaim_post_exit_ram` 输出的 `owned[]` 与上述 **46 处禁区的交集严格为 `0` 字节**。
2. **`< 4 GiB` `2 MiB` 块对齐与 `ptov_table` 容量不变量测试（`test_tier2_dxe_heap_fragmentation_2m_coalesce`）**：
   在 DXE 堆 `[0xf800_0000, 0x1_0000_0000)` 内构造 40 段交替出现的 `4 KiB` `BsData` / `RtData` 与空闲 `Conv` 碎片，断言：① 所有入选 `< 4 GiB` `owned[i]` 均满足 `((start | size) & 0x1fffffULL) == 0`（零额外 L3 页表）；② 总 `owned_count <= 12`（远低于 `ZIZHAN_RAM_MAX_BANKS = 64` 与 `PTOV_TABLE_SIZE = 72`）；③ `Map` 自身所在的 `BsData` 描述符及 `RtData` 零字节入选。
3. **命令行运行时降级矩阵自测（`test_tier2_cmdline_downgrade_matrix`）**：
   验证 `ver == 2` ADT 下：默认/`zizhan_mem_tier=2` 启用 Tier 2；`zizhan_mem_tier=1` 精确回退至 Tier 1（`9,983.9375 MiB`，`< 4 GiB` 零入选）；`zizhan_mem_tier=0` 精确回退至 `9,728 MiB`；`pong_ram_banks=0` 精确回退至 `4,096 MiB`。
4. **基线与 Tier 1 零回归哈希见证**：
   断言 `encode_memory_profile_chosen(None)` 与 `'baseline'`、`'zizhan-tier1'` 产出的 ADT 字节流与改动前 **100% 逐字节一致**。

---

## 5. 最终工程建议与下一步行动路线

1. **当前决策（严守高信噪比工程原则）**：
   - **对朴素下移 `gPhysBase` 跨 28 GiB 空洞方案给出明确 `NO-GO`**（4 处致命硬件/内核阻断，且元数据膨胀 `+442.85 MiB` 导致净收益为负）。
   - **对修改 UEFI `.fd` 裁剪高地址 `HYP Reserved`（Tier 3，`+180.4 MiB` 净收益）给出明确 `NO-GO`**（触碰固件 `.fd` 与 Gunyah EL2 边界，收益 `< 2%`）。
   - **对 `< 4 GiB` 稀疏映射回收（路径 B `Tier 2a/2b`）给出 `DEFER（主线暂缓，规格就绪备选）`**：虽然复用 `0001` 紧凑索引后元数据开销仅 `~5.0 MiB`、技术完全可行，但受限于手机 `< 4 GiB` 真实的固件保留与 `128 MiB` 面板池占用，相对已实机验真的 **Tier 1（`9,983.9375 MiB`）** 其单级净增上限仅 **`+284 ~ +369 MiB`**（未达相对当前验真高水位 `+512 MiB` 的大幅扩容门槛），当前 `9,983.9375 MiB` 已足以支撑日常桌面、WebKit、Metal 应用及 1080p/4K 视频解码工作集。
2. **推荐最高性价比后续动作（按优先级排序）**：
   - **动作 1（零风险收益已到手）**：初始验证期保持默认出厂 `9,728 MiB` 锚点稳定，推进已 `DEVICE_VERIFIED` 的 **`ZIZHAN_MEM_PROFILE=tier1`（`9,983.9375 MiB`，零元数据膨胀、零低地址耦合）** 长稳浸泡与 M3 独立启动预演收口（注：`gateb6-combined-1202` 合入 `main` `2d7be2d0` 后，分支 `wip/2026-12-02-defaulton-vpu05-tier1` 已将 `zizhan-tier1` 切为默认打包档位，保留 `--memory-profile baseline` / `zizhan_mem_tier=0` 完整回退与 `zizhan-tier2` 四层门锁 opt-in）。
   - **动作 2（高价值独立内核优化）**：将本文第 2.4 节发现的 **`isphysmem(a)` $\rightarrow$ `pmap_pong_pa_valid(a)` 与 `invalidate_icache` 物理地址修复** 作为独立小补丁派给泳道 A 合入，无需开启 `< 4 GiB` 内存即可立即消除现网 `9,728 MiB` / Tier 1 上近 **60% 物理内存页**在可执行缺页时的全核全缓存按组/路刷新开销。
   - **动作 3（按需启用备选包）**：仅当后续实测多路 4K 视频或大型游戏确实出现 `9,984 MiB` 下的 Jetsam 压力时，直接按本文第 4 节规格派工实施 `ZIZHAN_MEM_PROFILE=tier2`（`2 MiB` 块对齐路径 B），把受管内存进一步推至封顶水位 **`~10,272 ~ 10,340 MiB`**。
