# Phase 4 `PERF-01`：XNU / GPU / Wi-Fi / 功耗 / 用户态全栈性能瓶颈与耗电热点深度对抗审计及实施方案

- **日期**：2026-12-02
- **基线提交**：`c9553c236823649c1e619f32cc00e4b4e92c57b3`（`origin/main`，已合入 `XNU 0050` 多段 `isphysmem`、`VPU-04` 1080p 硬解与 `U-04` Tier 2）
- **目标平台**：Xiaomi MIX Fold 2（`zizhan`，SM8475，12 GiB LPDDR5）运行 iPadOS 18.7.10（`22H374` / Darwin 24）
- **审计性质**：泳道 C 纯只读源码级 + 真机日志证据级对抗审计与实施设计（零驱动/XNU/用户态代码修改，零设备触碰）
- **对标真机证据基线**（均取自干净无人值守/长稳真机日志脱敏相对引用）：
  - `logs/gateb5-combined-1201.txt`（`c9553c23` 前置合入验证：1080p H.264 `183.5 fps`、HEVC `177.4 fps`、GPU IB fence `798` 次 `avg=81 us / max=7906 us`、深睡 `asleep_ms=233894`）
  - `logs/xnu0050-isphysmem-1201.txt`（4 段 `9728 MiB` `isphysmem` 快路径、`PONG ZC` `avg=68 us / max=6847 us`、冷启动 `cntv` 全链路时间戳）
  - `logs/vpu04-1080p-1201.txt`（`XNU 0050` 合入前对照：1080p H.264 `36.1 fps`、HEVC `88.1 fps`）
  - `logs/video-8.txt`（10 分钟亮屏负载长稳：`11,481` 帧 `zcFlip`、`22,955` 次 GPU IB 提交、16 活跃 Metal 客户端、Wi-Fi/BT/DCVS/CPU 全周期计数）

---

## 0. 核心结论速览与量化收益总表（Executive Summary）

### 0.1 核心发现

上一轮修复 `0001-pong-darwin24.patch` 中单点漏网的 `isphysmem(a)` 慢路径退化（`XNU 0050`），使真机 1080p H.264 硬解暴涨 **`5.08x`**（`36.1 -> 183.5 fps`）、HEVC 暴涨 **`2.01x`**（`88.1 -> 177.4 fps`）。本轮对 `origin/main`（`c9553c23`）五大热路径做全量代码走查与真机日志逐帧/逐计数器交叉取证后，确认全栈仍存在 **6 项 `P0`（高收益、极小改动、极低风险）** 与 **6 项 `P1`（中高频吞吐/功耗/响应收益）** 真实瓶颈，同时明确排除了 **5 类 `P2/Skip`（已达最优或改动得不偿失/有正确性风险）** 伪热点：

1. **最隐蔽的“修一半漏一半”回归点（同构于 `isphysmem`）—— `PongAth11k.c:84` 无条件 `lx_irq_raise_all()` 旁路了 `POWER-06` 门控**：
   - 历史提交 `4ee02f5` 在 `scripts/build-pong-ath11k.py:53-58` 给 `lx_pump()` 加上了 `pong_wifi_irq_due(t)`（亮屏 `100 ms` / 熄屏 `500 ms`），**却漏掉了紧邻上一行 `drivers/PongWifi/ath11k/PongAth11k.c:84`（`nw_wifi_step`）里的无条件 `lx_irq_raise_all()`**！结果 Wi-Fi 工作线程每 `5 ms`（`200 Hz`）唤醒一次就强制把 ~16 路 MHI/CE/DP 中断全部标为 pending，每秒发起 **200 轮跨 PCIe 链路的非投递 BAR MMIO 读**，彻底打碎 ASPM L1 驻留——这直接解释了为何当年 `stby-raise` 真机实测亮屏电流 **`-841 mA -> -841 mA`（节省 `0 mA`）**，且所有日志恒为 `MHI dev_state 2 pm 0x4 M0 1 M2 0 M3 0`；与此同时，`PongWifiPlatform.cpp:753-755` 在有包可收发（`busy != 0`）时反而无条件 `IOSleep(1)`，人为给每个收发步长套上 `1+ ms` 延迟枷锁。
2. **120 Hz 显示合成热路径最大 CPU 空转源 —— `zcFlip()` 双重 `IODelay(100)` 忙等烧掉约 `62%` 单大核**：
   - `drivers/PongAdreno/PongAdrenoScanout.cpp:1563-1582, 1611-1614` 在等待 GPU 完成 fence 与 DPU VSync `CTL_FLUSH` 锁存时，未使用 `PongAdrenoCp.cpp:67` 已有的 GIC SPI 332 中断睡眠队列，而是全程 `IODelay(100)` 死循环忙等（fence 等待内每次还对 4 KiB 共享页做 `dc ivac` + 2 次 `dsb sy`）。`logs/video-8.txt:18926` 实测 `11,481` 帧平均每帧 `fence wait 1,018 us + latch wait 4,185 us = 5,203 us` 纯忙等（120 fps 下相当于 **`~62.4%` 单颗 P 核满载空转**，耗电约 `250–450 mW`）；同时查明了 `max` fence 偶现 `6.8–10.5 ms` 的精确根因（16 个客户端共享单环非抢占 FIFO + 跨客户端 `requestContextReset` 状态重装）。
3. **零用户死线程每秒空转 1,000 次 —— `nativeAdrenoMailboxPoller` 无条件 `IOSleep(1)`**：
   - `drivers/PongAdreno/submit/NativeAdrenoPublish.cpp:193-223, 311-314` 在 `backboardd` 打开 GPU slot 0 时无条件启动 `"sheng-gpu-mailbox"` 内核线程，永久执行 `IOSleep(1)`（**`1,000 Hz` 定时器中断 + 上下文切换**），而全仓 `Mesa`、`Metal2Vulkan` 与用户态没有任何组件映射过 `NativeAdrenoMailboxType`（`0xC0DE`，`mb_maps == 0`）。
4. **冷启动 `18.22 s` 的头号瓶颈 —— `cs_native4k_prepare` 单核 16 KiB 缓存读哈希占去 `11.30 s`（`62.0%`）+ `NativeUfs` 硬编码 `IOSleep(1500)`**：
   - `logs/xnu0050-isphysmem-1201.txt:568, 657, 667` 实证：从内核 `ArmCpu` 到 `SpringBoard` 首帧共 **`18.22 s`**，其中 **`+4.50..+15.80 s`（整整 `11.30 s`）** `launchd` 卡在 `cs_native4k_prepare`（`0001:3307-3409`）单线程以 `16 KiB` 步长顺序调用 `235,941` 次带页缓存的 `vn_rdwr` 读取 `3.60 GiB` `SystemOS` 共享缓存并串行计算 `7.20 GiB` SHA-256（其余 7 核空闲，同时把 `3.60 GiB` 只读页灌进 UBC 页缓存），且此前 `PongUfsTransport.cpp:624` 还在挂载 `SystemOS` 与 `Data` 之间硬睡了 `IOSleep(1500)`（`1.50 s`）。
5. **GPU DCVS 空闲“假唤醒翻倍”失控与控制台逐字节全系统屏障风暴**：
   - `logs/video-8.txt:18908` 抓到 `PONG GPU DCVS: busy 3%, level 8 (645 MHz) ... 6116 changes, boosts touch 0 wake 506`：仅 `3%` 负载下后台小组件微提交触发 `506` 次 `wakeMhz=0` 翻倍，把 GPU 顶上 `645–900 MHz` 并产生 `6,116` 次 GMU HFI 调频（此前 `ux-wake578` 已实测限制唤醒频率可省 **`-31 mA / -135 mW`**）；
   - `console_write_unbuffered(char c)`（`0001:11556-11560`）每输出 1 个字符就调 `pong_ramoops_console_write(&c, 1)`，在已是 `ml_io_map_wcomb`（Normal-NC）的 ramoops 缓冲上执行 **2 次 `dc civac` + 5 次 `dsb sy`（每字节 7 道全系统屏障）**，叠加 `bt_compat18.c:532` 默认开启的 `bluetoothd` `__TEXT` COW 补丁刷屏（单次启动 `843` 行 `Zizhan OI/HCI`）和 `ZizhanThermalService.h:300` 每秒无条件 `IOLog`。

### 0.2 P0 / P1 / P2-Skip 全景分级与量化收益矩阵

| 级别 | 编号 | 子系统与精确位置 | 触发频率（现状） | 核心量化收益预估 | 风险 | 归属实施单 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **P0** | `P0-1` | Wi-Fi：`PongAth11k.c:84`、`PongWifiPlatform.cpp:44,753-755,787-797` | 亮屏 `200 Hz` / 熄屏 `20 Hz` 全量 PCIe BAR 读；收发每步睡 `1 ms` | 空闲跨 PCIe MMIO 轮询降 **20x**（`200 -> <=10 Hz`，恢复 ASPM L1 省 **`~40–90 mW`**）；本地 DBI `0x830` 零链路捕获真 MSI；消除活跃收发每批 `+1–2 ms` 睡眠限速 | 极低 | `PERF-02A` |
| **P0** | `P0-2` | GPU：`NativeAdrenoPublish.cpp:193-223,311-314,412-418` | 全程常驻 **`1,000 Hz`**（`IOSleep(1)`，`mb_maps == 0`） | 消除 **`1,000 次/秒`（100%）** 无效定时器中断与线程切换，空闲省 **`~15–30 mW`** | 零风险 | `PERF-02A` |
| **P0** | `P0-3` | 显示/GPU：`PongAdrenoScanout.cpp:1563-1582,1600-1616`、`PongAdrenoCp.cpp:67,157` | 120 fps 下每帧平均忙等 **`5.20 ms`**（`IODelay(100)`） | 释放 120 Hz 合成/视频期间 **`~50–60%` 单颗 P 核利用率**（每帧省 `~4.5 ms` 忙等），活跃显示省电 **`~250–450 mW`** | 低 | `PERF-02A` |
| **P0** | `P0-4` | 启动/XNU/UFS：`PongUfsTransport.cpp:624`、`0001:3307-3409`、`RootTransportLayout.h:7` | 每次冷启动固定串行阻塞 **`1.50 s + 11.30 s`** | 冷启动（`ArmCpu` -> `SpringBoard`）由 **`18.2 s` 缩短至 `~9.5–11.5 s`（提速 `-6.5 ~ -8.5 s` / `~40%`）**，免除 `3.60 GiB` UBC 页缓存污染 | 低（分 a/b 两步） | `02A` (`4a`) / `02B` (`4b/c`) |
| **P0** | `P0-5` | GPU DCVS：`PongAdrenoPlatform.cpp:440,551-562,626`、`ZizhanGpuDcvs.h:47-59` | 空闲 `62.5 Hz`（`16 ms`）轮询 + `3%` 负载 `6,116` 次调频 | 亮屏静态/轻载省电 **`~31 mA / ~135 mW`**（已有历史单点真机实证），GMU HFI 调频次数降 **~90%**，空闲轮询 `62.5 -> 12.5 Hz` | 极低 | `PERF-02A` |
| **P0** | `P0-6` | 控制台/日志/BT：`0001:10740-10795,11556-11560`、`ZizhanThermalService.h:222,300`、`bt_compat18.c:532` | 每字节 7 道屏障；BT 每次启动 `843` 行；温控 `1 Hz` 刷屏 | 消除控制台输出 **~95% `dsb sy` / `dc civac`**，5 分钟日志量减 `~1,100+` 行，省去 `bluetoothd` 2 页 `__TEXT` COW 脏页 | 极低 | `PERF-02A` |
| **P1** | `P1-1` | 蓝牙 UART：`ZizhanBtProbe.h:290,346` | 全天候 **`500 Hz`**（`2 ms`）轮询 GENI MMIO（含 IBS 休眠态） | IBS 休眠/熄屏前内核唤醒由 **`500 Hz` 降至 `50 Hz`（降 10x）**（挂接 SE20 IRQ 则降至 `0 Hz`），省 **`~15–30 mW`** | 低 | `PERF-02B` |
| **P1** | `P1-2` | CPU 调频/L3：`PongCpuPolicy.h:51,226,249-271,365-393` | 全天候 **`125 Hz`**（`8 ms`）轮询触控 + L3 常驻 `1,804 MHz` | 触控响应由 `0–8 ms` 轮询变为 **`0 ms` 事件直唤醒**，调频线程唤醒降 **4x–12x**（`31 Hz` 亮屏 / `10 Hz` 熄屏），静态空闲 L3 降频省 **`~40–80 mW`** | 低 | `PERF-02B` |
| **P1** | `P1-3` | XNU 权限：`0001-pong-darwin24.patch:9591-9682`（`miniamfi`） | 每次 `IOTaskHasEntitlement` / 沙盒检查重跑 `OSUnserializeXML` | 复用 `cs_blob` 字典缓存后每个签名二进制仅解析 **1 次** XML，消除守护进程风暴期数千次堆分配与全局 `OSSymbol` 锁争用（省 `~0.3–0.6 s` CPU） | 低 | `PERF-02B` |
| **P1** | `P1-4` | ADSP / SLPI：`PongAdsp.cpp:660-698`、`ZizhanSlpi.cpp:817,843,960,1275`、`ZizhanSlpiStd.h:68`、`ZizhanSlpiSensors.h:184` | ADSP `10 Hz` 轮询（IRQ 已挂未开）；SLPI `100 Hz` 轮询 + `5,989` 次 `apps_std` 逐字节 UC 拷贝 | ADSP 空闲轮询 `10 -> 0.5 Hz`；SLPI 稳态轮询 `100 -> 40 Hz`，消除启动 `48` 次冗余 TZ `smc`、`1.08 MiB` Device-nGnRnE 逐字节读写与 `1024` 节点线性 `strcmp` | 低 | `PERF-02B` |
| **P1** | `P1-5` | 显示刷新率：`PongAdrenoScanout.cpp:762-767,1013-1033` | 亮屏纯静态画面仍恒定 `120.2 Hz` 自刷新读取 `16.68 MiB` 画布 | 静态 `>=600 ms` 自动切 `60 Hz`、触控/翻页瞬回 `120 Hz`（`3.6 ms`），静态显示内存/DSI 带宽减半（**`2.00 -> 1.00 GB/s`**），省电 **`~120–220 mW`** | 中低（带开关） | `PERF-02B` |
| **P1** | `P1-6` | 用户态/Wi-Fi 控制面：`ui_compat18.c:3508-3543`、`PongWifiNet.cpp:452,709-714` | `SpringBoard` 主线程每 `300 ms` 反射轮询；`wifid` 每次查询分配+逐字节清零 `20.5 KiB` | 消除展开态 `SpringBoard` 主线程 `3.33 Hz` 无效唤醒与 ObjC 反射；消除 `Pong80211UserClient` 每次 selector 0 的 `15,408` 次 `volatile` 单字节写与双缓冲堆抖动 | 极低 | `PERF-02B` |
| **Skip** | `Skip-1..5` | GPU `coh=1` BO 缓存、VPU NV12 `dc civac`、深睡 `250 ms` WFI 看门狗、`vm_compressor`/`pong_fast_move`、常驻音频/电池/相机空闲态 | 见第 4 节逐项举证 | **明确不改**：或已走硬件/零刷洗快路径，或移除会破坏非一致 DMA 像素正确性 / 电源键唤醒延迟 | — | 不派单 |

---

## 1. 全栈基线画像：冷启动瀑布流与全系统唤醒账本

### 1.1 冷启动 `18.22 s` 硬件计数器（`cntv`）精确瀑布流

基于 `logs/xnu0050-isphysmem-1201.txt`（19.2 MHz `cntv` 硬件单调时钟，`ArmCpu` 首行 `cntv=22.950s` 记为 `+0.00 s`）：

| 阶段窗口（相对内核起点） | 耗时 | 占总启动比 | 实测日志锚点与内核行为 | 瓶颈定性 |
| :--- | :--- | :--- | :--- | :--- |
| `+0.00 .. +1.25 s` | `1.25 s` | `6.9%` | `ArmCpu` 8 核 SMP 上线、4 段 `9,728 MiB` RAM 注册、`PongUfsTransport` 初始化并挂载只读根卷与 `SystemOS`（`L188..275`） | 正常硬件初始化 |
| `+1.25 .. +2.75 s` | **`1.50 s`** | **`8.2%`** | `PongUfsTransport.cpp:624` 在发布 `SystemOS`（`i=0`）与 `Data`（`i=1`）之间硬编码执行 **`if (i) IOSleep(1500);`** | **`P0-4a` 纯人工死等** |
| `+2.75 .. +4.50 s` | `1.75 s` | `9.6%` | `Data` 卷 APFS 挂载（`/private/var`）、用户态 PID 1 `init` 预建目录并 `execve("/sbin/launchd.ios")` | 正常挂载交接 |
| **`+4.50 .. +15.80 s`** | **`11.30 s`** | **`62.0%`** | `launchd` 映射 `dyld_shared_cache` 触发 `cs_native4k_prepare()`（`0001:3307`）：`t=5s` 读 `882,579 KiB`（`L568`）→ `t=10s` `2,286,499 KiB`（`L657`）→ `t=15s` `3,775,059 KiB`（`3.60 GiB`，`2,523` 次 APFS 读，均速 `~282 MB/s`，`L667`）。期间 7 颗核心空闲（`43–47 °C`），单核串行做 `16 KiB` 缓存读 + 双重 SHA-256 | **`P0-4b/c` 头号启动瓶颈** |
| `+15.80 .. +18.22 s` | `2.42 s` | `13.3%` | `launchd` 正式进入 `main` 并发拉起守护进程群（CPU 温度 3 秒内 `47.3 -> 75.7 °C`，峰值 `88–91.9 °C`；期间高频触发 `miniamfi` XML 重复解析与控制台逐字节屏障），`+18.22 s` `backboardd` 切 `120 Hz` 且 `SpringBoard` 提交首帧 ZC 画面 | 受 **`P0-6` / `P1-3`** 放大 |

> **同样模式在用户态大体积 IPA / 系统框架首次冷加载时重现**：只要目标文件携带 `> 16 MiB` 单段 CodeDirectory 且首次触发 `ubc_cs_blob_add`，都会走同一套 `16 KiB` 单线程带缓存 `cs_native4k_prepare` 路径。

### 1.2 全系统常驻内核/守护线程周期性唤醒账本（`origin/main` 现状）

| 线程 / 定时器来源 | 精确源码位置 | 亮屏静态空闲唤醒率 | 熄屏未进深睡唤醒率 | 平台深睡（`ZizhanSleep`）状态 | 审计结论 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `nativeAdrenoMailboxPoller` | `NativeAdrenoPublish.cpp:193,313` | **`1,000 Hz`**（`IOSleep(1)`） | **`1,000 Hz`** | 停表冻结（非 0 核下线） | **`P0-2`**（`mb_maps==0` 纯空转） |
| `ZizhanBtProbe::serve` | `ZizhanBtProbe.h:346` | **`500 Hz`**（`2 ms` MMIO 读） | **`500 Hz`** | 停表冻结 | **`P1-1`**（IBS 休眠期仍 500 Hz） |
| `PongWifi` 工作线程 + 伪中断 | `PongWifiPlatform.cpp:63,756` + `PongAth11k.c:84` | **`200 Hz`**（每次全量读 PCIe BAR！） | **`20 Hz`**（每次全量读 PCIe BAR！） | `pong_wifi_prepare_sleep` 静默 | **`P0-1`**（旁路了 `raiseMs=100`） |
| `PongCpuPolicy::worker` | `PongCpuPolicy.h:249` | **`125 Hz`**（`8 ms` 查触控） | **`125 Hz`** | `pong_cpu_policy_set_sleep(1)` 降频 | **`P1-2`**（改为触控事件唤醒） |
| `ZizhanSlpi` GLINK 轮询 | `ZizhanSlpiSensors.h:184` | **`100 Hz`**（`10 ms`） | `2 Hz`（`500 ms`） | `pong_slpi_prepare_sleep` 静默 | **`P1-4`**（10 Hz 传感器配 25 ms 足够） |
| `PongAdreno` DCVS 线程 | `PongAdrenoPlatform.cpp:626`、`ZizhanGpuDcvs.h:47` | **`62.5 Hz`**（`16 ms`） | `4 Hz`（`250 ms`） | GMU Slumber 下电 | **`P0-5`**（触底空闲可放宽至 `80 ms`） |
| ST `pong_fts` 触控轮询 | `0001:12214` + `0042` | `125 Hz`（`8 ms` I2C/SPI FIFO） | **`0 Hz`**（`0042` 已静默） | 静默 | 已在 `0042` 优化，保持 |
| SPMI `pong_buttons` 轮询 | `0001:12035` + `0042` + `0048` | `50 Hz`（`20 ms` 本地 SPMI） | `10 Hz`（`100 ms`） | CPU0 `250 ms` WFI 采样恢复键 | 已优化，保持 |
| `PongAdsp` GLINK 线程 | `PongAdsp.cpp:660-698` | `10 Hz`（`100 ms`，未开事件模式） | `10 Hz` | 停表冻结 | **`P1-4`**（IPCC IRQ 已挂接可启用） |
| `SpringBoard` `cover_orient_lock_watch` | `userland/ui_compat18.c:3508,3542` | **`3.33 Hz`**（主线程 `300 ms`） | `3.33 Hz` | 冻结 | **`P1-6`**（展开态无需高频反射） |
| `ZizhanThermalService` | `ZizhanThermalService.h:295-305` | `1 Hz`（**每秒打一行 `IOLog`！**） | `1 Hz` | 冻结 | **`P0-6`**（静默常态每秒日志） |
| `ZizhanHallProbe` / `ZizhanOuterProbe` | `ZizhanHallProbe.h:221`、`ZizhanOuterProbe.h:168` | `20 Hz`（仅 `cover=1` 启用时） | `4 Hz` | 静默 | 默认 `cover=0` 不启动，低优先级 |
| `PongBattery` | `PongBattery.cpp:365` | `0.017 Hz`（`60 s`） | `0.017 Hz` | 冻结 | `Skip-5`（已极稀疏） |

> **统计直观对比**：仅在亮屏完全静止（无触控、无网络收发、无音频）状态下，`origin/main` 内核每秒仍发生 **`1000 (GPU mailbox) + 500 (BT) + 200 (Wi-Fi PCIe BAR) + 125 (CPU policy) + 100 (SLPI) + 62.5 (GPU DCVS) ≈ 1,987.5 次/秒`** 纯轮询线程唤醒！落地本方案 `P0 + P1` 后，同一静态场景轮询唤醒直降至 **`< 110 次/秒`（削减 `> 94%`）**，且跨 PCIe 链路的空闲非投递 MMIO 读从 `200 轮/秒` 降至 `<= 10 轮/秒`。

---

## 2. 五大热路径对抗审计综述

1. **域 1 —— XNU 内核与 UFS 存储（`patches/xnu-ipados18/`、`drivers/NativeUfs/`）**：
   - 核查完全部 50 个 XNU 补丁（`0001..0050`）：`0050` 已彻底修复 `isphysmem(a)` / `pmap_pong_pa_valid` 与 `caches_asm.s` 32-bit 截断，`logs/gateb5-combined-1201.txt` 中 `pmap` / `FlushPoC` 未见残余多段退化；`0045` 已启用原生 C `WKdm` 内存压缩并关闭 DEVELOPMENT 调度器卫生追踪与 UPL 调试栈；`MiniIOSurface.cpp`（`0001:8804`）的 `lockCommon`/`unlockCommon` 仅维护锁计数，零冗余缓存刷洗。
   - **命中的真实热点**：① `ubc_subr.c` 中 `cs_native4k_prepare`（`0001:3307-3409`）`16 KiB` 带缓存单核串行哈希 + `PongUfsTransport.cpp:624` `IOSleep(1500)` + `RootTransportLayout.h:7` `128 KiB` 单 PRDT 上限（`P0-4`）；② `pong_ramoops_console.h`（`0001:10740-10795`）+ `serial_console.c`（`0001:11556-11560`）逐字节 `dc civac` + 5×`dsb sy`（`P0-6`）；③ `miniamfi_entitlements.cpp`（`0001:9591-9682`）每次权限查询重跑 `OSUnserializeXML`（`P1-3`）。
2. **域 2 —— Adreno 730 GPU、120 Hz 显示与 VPU（`drivers/PongAdreno/`、`patches/mesa/`、`patches/metal2vulkan/`、`drivers/PongPower/ZizhanVpu*`）**：
   - 正证排除：`NativeAdrenoMemory.cpp` 在 `native_adreno_io_coherent == 1`（`coh=1`）下已跳过每次提交的 `publishMapped` / `acquireImported` 全量刷洗（`logs/video-8.txt:18910`：`skips=60/14/973520/452945`，`prepare=0 map=0 release=0 us`）；`Metal2Vulkan` `0021`/`0022` 已启用紧凑描述符池与管线缓存；`VPU-04` 1080p 已达 `183.5 / 177.4 fps` 且 `1500 ms` 自动下电闭环完好。
   - **命中的真实热点**：① `NativeAdrenoPublish.cpp:193,313` 零用户 `1,000 Hz` 邮箱轮询死线程（`P0-2`）；② `PongAdrenoScanout.cpp:1563-1582,1611-1614` `zcFlip()` 在 GPU fence 与 DPU VSync 锁存上的双重 `IODelay(100)` 忙等（烧 `~62%` P 核，`P0-3`）；③ `PongAdrenoPlatform.cpp:559` DCVS `wakeMhz=0` 微提交翻倍失控 + `16 ms` 触底轮询（`P0-5`）；④ 亮屏静态画面恒跑 `120.2 Hz`（`2.00 GB/s` 内存读，已备好 `panelSwitch60` 序列可做空闲 `60/120 Hz` 自适应切换，`P1-5`）。
3. **域 3 —— QCA6490 Wi-Fi 吞吐与省电（`drivers/PongWifi/`、`scripts/build-pong-ath11k.py`）**：
   - 正证排除：`PongWifiPlatform.cpp:629` 已默认开启 PCIe ASPM L1（`rc ctl -> 0x42, ep ctl -> 0x142`）与熄屏 802.11 PS（`psMode=2`），64 MiB DMA 池使用 `kIOMapWriteCombineCache`（Normal-NC）避免了收发路径逐包 `dc civac`。
   - **命中的真实热点**：① `PongAth11k.c:84` 残留无条件 `lx_irq_raise_all()` 使 `pong_wifi_irq_due` 门控形同虚设，叠加 SM8475 PCIe0 MSI 未走 `SPI 140`（`MSI=0`）而本地 RC `dbi.r(MsiStatus)`（`0x830`）实际已锁存 `0xc007f` 却从未被轮询清零，且活跃收发路径 `if(busy) IOSleep(1)` 每步强制睡 `1 ms`（`P0-1`）；② `PongWifiNet.cpp:452,709-714` 控制面每次 `wifid` ioctl 分配两块缓冲并做 `15,408` 次 `volatile` 单字节清零（`P1-6`）。
4. **域 4 —— 电源管理、深睡、CPU/L3、SLPI、ADSP、蓝牙与温控（`drivers/ArmCpu/`、`drivers/ArmDTPlatform/`、`drivers/PongPower/`）**：
   - 正证排除：纯电池平台深睡（`ZizhanSleep.h` + `ZizhanStandbyRpmh.cpp` + `0028` `processor_exit`）已稳定达到 **`-219 ~ -261 mA`（`952–1133 mW`）**，`asleep_ms` 达 `231–234 s / 300 s`，无需改动深睡序列。
   - **命中的真实热点**：① `ZizhanThermalService.h:300` 每秒无条件 `IOLog`（`P0-6`）；② `ZizhanBtProbe.h:346` 在 QCA6490 IBS 睡眠态仍 `500 Hz` 轮询 GENI UART MMIO（`P1-1`）；③ `PongCpuPolicy.h:51,249` 默认 `gL3Mode=1` 将 L3 焊死在 `1,804 MHz` 且每 `8 ms` 空转轮询触控（`P1-2`）；④ `PongAdsp.cpp:661` 默认未开已实现的 IPCC 中断唤醒，且 `ZizhanSlpi` 以 `kIOMapInhibitCache` 逐字节拷贝 `1.08 MiB` `apps_std` 数据 + 线性扫 `1024` 节点 + 启动连发 `48` 次诊断 `smc` + 稳态 `100 Hz` 轮询（`P1-4`）。
5. **域 5 —— 用户态常驻组件（`userland/`）**：
   - 正证排除：`sleepserver.m` 纯 XPC 事件驱动、`ZizhanAudioPlugIn.c` 建连后线程立即退出、`zizhan-avcapture18.h` 仅在 `startRunning..stopRunning` 期间创建 `50 ms` 帧拉取定时器、`touch.c` 阻塞于 `/dev/pong-*` `read()`，均无空闲泄漏或空转。
   - **命中的真实热点**：① `bt_compat18.c:532` 默认对 `bluetoothd` 注入 `__TEXT` COW 钩子并刷出 `843` 行控制台日志（`P0-6`）；② `ui_compat18.c:3508-3543` 在 `SpringBoard` 主队列每 `300 ms` 永久执行 `sysctlbyname` 与 ObjC 方法签名反射（`P1-6`）。

---

## 3. P0 与 P1 逐项深度规格说明（可直接交由泳道 B 编码）

---

### `[P0-1]` Wi-Fi：修复 `PongAth11k.c:84` 无条件伪中断旁路 + 接入本地 RC `MsiStatus` 零链路门控 + 解除 `busy` 每步 `1 ms` 限速

- **精确位置**：
  - `drivers/PongWifi/ath11k/PongAth11k.c:84`（`nw_wifi_step`）
  - `drivers/PongWifi/PongWifiPlatform.cpp:44, 63-64, 753-766, 787-797`
  - 参考关联：`scripts/build-pong-ath11k.py:53-58`（生成 `lx_pump` 门控补丁）
- **触发频率**：亮屏每 `5 ms`（**`200 Hz`**）、熄屏未深睡每 `50 ms`（**`20 Hz`**）触发全套 PCIe BAR MMIO 读；收发数据时每处理 1 步强制睡眠 `1+ ms`。
- **根因与真机日志量化证据**：
  1. `scripts/build-pong-ath11k.py:53-58` 将共享 `lx_rt.c` 中的 `lx_pump()` 改为 `if (pong_wifi_irq_due(t)) lx_irq_raise_all();`，意图把无 MSI 时的跨 PCIe MHI/CE 寄存器轮询压到 `100 ms`（亮屏）/ `500 ms`（熄屏）。然而 **`drivers/PongWifi/ath11k/PongAth11k.c:84` 的 `nw_wifi_step()` 仍写着 `lx_irq_raise_all(); lx_pump();`**——每次工作线程从 `5 ms` 超时醒来，先无条件把所有中断标为 pending，随后 `lx_pump()` 立即遍历 ~16 个 `ath11k`/`mhi` IRQ handler 跨 PCIe 链路发起非投递 BAR MMIO 读！
  2. 真机日志铁证：
     - `logs/gateb5-combined-1201.txt:8473-8474`：`PongWifi: runtime state=1 scans=1 BSS=0 frames=0 MSI=0 receiver=c007f dma-mib=64`、`PongWifi: MHI dev_state 2 pm 0x4 M0 1 M2 0 M3 0`；
     - `logs/xnu0050-isphysmem-1201.txt:8453` 与 `logs/video-8.txt:794..18082` 完全一致：无论关联与否，因每 `5 ms` 捅穿 PCIe BAR，链路无法维持 ASPM L1，且历史 `POWER-06` `stby-raise` 实验记录亮屏电流 **`-841 mA -> -841 mA`（零改善）** 正是由此单行漏网所致！
  3. 同时观察上面日志中的 **`MSI=0 receiver=c007f`**：SM8475 `pcie@1c00000` 的端点 MSI 经 GICv3 ITS 路由，不触发 `PARF_INT_ALL`（`SPI 140`），故 `irq()` 从未运行（`msiArrivals == 0`）；但 **SoC 本地 Root Complex DesignWare DBI 寄存器 `dbi.r(MsiStatus)`（偏移 `0x830`，纯本地 SoC MMIO，完全不经过 PCIe 物理链路！）确实硬件锁存了 QCA6490 发来的 MSI 位图 `0xc007f`**！只需在 `msiArrivals == 0` 时由工作线程读清本地 `dbi.r(MsiStatus)`，即可零链路开销获知端点真实中断到达。
  4. 在收发活跃路径上，`PongWifiPlatform.cpp:753-755` 写为 `if(busy) { IOSleep(1); }`，违背了 `nw_wifi_step()` 返回 `busy != 0` 代表环上仍有待处理帧的设计契约，导致连续 RX/TX 每批之间被硬插 `>= 1 ms` 调度延迟。
- **最小改动方案**：
  1. 在 `drivers/PongWifi/ath11k/PongAth11k.c:84` 删除冗余的 `lx_irq_raise_all();`，仅保留 `lx_pump();`，让 `lx_pump()` 内的 `pong_wifi_irq_due(t)` 真正接管伪中断节流。
  2. 在 `drivers/PongWifi/PongWifiPlatform.cpp:787-797` 的 `pong_wifi_irq_due(uint64_t t)` 中：当 `__atomic_load_n(&msiArrivals, __ATOMIC_RELAXED) == 0 && hostMmioReady && dbi.v` 时（确认 GIC SPI 140 未并发运行，零竞态），读取本地 `const uint32_t pending = dbi.r(MsiStatus);`；若 `pending != 0`，执行 `dbi.w(MsiStatus, pending); last = t; return 1;` 立即放行中断分发；若 `pending == 0`，仅在 `t - last >= effRaise`（`100 ms` 亮屏 / `500 ms` 熄屏保底安全网）时才返回 `1`。同时当 `st.state < NW_STA_AUTH` 且非扫描期时，将 `effIdle` 下限放宽至 `25 ms`。
  3. 在 `drivers/PongWifi/PongWifiPlatform.cpp:753-755` 引入有界连续排空预算：当 `busy != 0` 时允许连续内联循环最多 `16` 步（且单轮累计耗时 `<= 500 us`），仅在达到预算上限时才调用 `IOSleep(1)` 让出 CPU。
  4. 新增启动参数兜底：`zizhan_wifi_legacy_step=1` 一键恢复每步 `lx_irq_raise_all()` 与每步 `IOSleep(1)`。
- **风险与回归测试设计**：
  - 风险：若本地 `MsiStatus` 某一位漏清可能延迟最多 `effRaise`（`100 ms`）保底轮询，不会丢包或死锁；`msiArrivals == 0` 守卫保证若未来启用真 GIC MSI 绝不与硬中断 `irq()` 抢清 `MsiStatus`。
  - 主机单测：扩展 `tools/zizhan/tests/` 下 Wi-Fi MSI/调度单测（挂入 `tools/zizhan/mac/check-wifi-host.py`），覆盖：① `pending != 0` 立即返回 `1` 并 W1C；② `pending == 0` 在 `< 100 ms` 窗口内返回 `0`（零 `lx_irq_raise_all`）、到 `100 ms` 返回 `1`；③ `busy` 连续 `16` 步后触发一次让出。
- **真机 A/B 验收指标**：
  - 同包单变量对比 `zizhan_wifi_legacy_step=1`（对照）vs 默认新路径（实验）：
    1. `PongWifi: runtime` 中 `receiver=` 不再长期死锁在 `c007f`（随 W1C 清零跳变）；
    2. 关联、DHCP、DNS、HTTPS `200` 首字节延迟与 LAN 吞吐不退化（连续大包吞吐提升 / RTT 抖动下降）；
    3. 亮屏静置整机电池电流相比对照下降 **`>= 10–20 mA`（`40–90 mW`）**，深睡 `asleep_ms` 不退化。

---

### `[P0-2]` GPU：按需惰性启动 `nativeAdrenoMailboxPoller`，消除 `1,000 Hz` 常驻空转线程

- **精确位置**：`drivers/PongAdreno/submit/NativeAdrenoPublish.cpp:193-223, 303-318, 412-418`
- **触发频率**：`backboardd` 打开 GPU UserClient 后**每秒无条件唤醒 `1,000` 次**（`IOSleep(1)`），持续整个开机生命周期。
- **根因与真机日志量化证据**：
  - `NativeAdrenoPublish.cpp:311-314` 在首个客户端打开 `slot == 0` 时立即调用 `kernel_thread_start(nativeAdrenoMailboxPoller, ...)`；该线程（`L193-223`）死循环执行 `if (! NativeAdrenoUserClient::pollMailboxes()) IOSleep(1);`。
  - 核查 `NativeAdrenoPublish.cpp:412-418` 与全仓 `patches/mesa/`、`patches/metal2vulkan/`、`userland/`：共享内存邮箱 `NativeAdrenoMailboxType = 0xC0DE` 仅当客户端显式调用 `IOConnectMapMemory64(..., 0xC0DE, ...)` 时才会递增 `slot->mb_maps`；而当前 iPadOS 18 栈所有客户端 100% 走 `IOConnectCallMethod`（selector 2/5/6），**全系统 `mb_maps` 永远为 `0`**（`logs/video-8.txt` 全程无任何 mailbox 映射或提交）。因此该内核线程每次醒来扫 16 个空槽位后立刻再睡 `1 ms`，纯属无效定时器中断源。
- **最小改动方案**：
  - 删除 `NativeAdrenoPublish.cpp:311-314`（`initWithTask` / open 路径）中的无条件 `kernel_thread_start`。
  - 将线程启动下沉至 `clientMemoryForType(UInt32 type, ...)`（`L412-418`）：仅当 `type == NativeAdrenoMailboxType` 真正被映射、且原子或锁保护下的全局活跃邮箱映射计数 `gTotalMailboxMaps` 从 `0` 变为 `1` 时才首次启动 `nativeAdrenoMailboxPoller`；并在 `nativeAdrenoMailboxPoller` 循环顶部增加：当 `gTotalMailboxMaps == 0` 时调用 `assert_wait((event_t)&gTotalMailboxMaps, THREAD_UNINT); thread_block(THREAD_CONTINUE_NULL);` 零功耗休眠，绝不轮询。
- **风险与回归测试设计**：
  - 风险：**零**。现有 selector 提交路径完全不经过该线程；一旦未来任何测试工具映射 `0xC0DE`，`clientMemoryForType` 会立即拉起/唤醒该线程。
  - 主机验证：编译 `pong_ipados18_ci_defconfig` 与 `zizhan_ipados18_gpu_defconfig`（`-Wall -Wextra -Werror`）并跑通 `tools/zizhan/mac/check-display-host.py`。
- **真机 A/B 验收指标**：
  - `zizhan_sample=400` 线程采样中 `"sheng-gpu-mailbox"` / `nativeAdrenoMailboxPoller` 唤醒与 CPU 采样命中数为 **`0`**；`SpringBoard` 120 Hz 动画、`vt_bench18` Stages 1..8 100% PASS。

---

### `[P0-3]` 显示与 GPU：消除 `zcFlip()` 在 GPU Fence 与 DPU VSync 锁存上的双重 `IODelay(100)` 忙等（及 `7–10 ms` 尾延迟归因）

- **精确位置**：
  - `drivers/PongAdreno/PongAdrenoScanout.cpp:1563-1582`（`zcFlip` GPU fence 忙等）、`1600-1616`（`zcFlip` DPU `dbLatched()` 忙等）
  - `drivers/PongAdreno/PongAdrenoCp.cpp:58-76, 152-160, 450`（GIC SPI 332 `gpu->irq_count` 中断唤醒基础设施）
  - 关联尾延迟来源：`drivers/PongAdreno/submit/NativeAdrenoSubmit.cpp:421-430`（跨客户端 `requestContextReset`）
- **触发频率**：每次屏幕画面更新（最高 **`120 Hz`**），每帧在内核态死循环忙等 `3.5–5.2 ms`。
- **根因与真机日志量化证据**：
  1. **为何 `max` fence 偶现 `~7–8 ms`（长稳最高 `10.5 ms`）**：
     - `logs/gateb5-combined-1201.txt:9391`：`798` 次 IB fence `avg=81 us / max=7906 us`；`logs/xnu0050-isphysmem-1201.txt`：`avg=68 us / max=6847 us`；`logs/video-8.txt:18926, 18935-18941`：`11,481` 帧 `fence wait avg 1018 us (max 10497 us)`，同时活跃着 `backboardd`、`SpringBoard`、`WidgetRenderer_`、`FitnessWidget` 等 **16 个客户端**。
     - 源码根因：Adreno 730 当前运行于单硬件环（RB0）非抢占 FIFO 模式，且 `NativeAdrenoSubmit.cpp:425` 在每次切换客户端 slot 时置位 `requestContextReset()`（下一条 IB 重发完整 GPU 上下文初始化包）。当后台 `WidgetRenderer_` 在 GPU 处于 `324 MHz` 低频档刚投递一包重绘 IB，紧接着 `backboardd` 提交合成帧并调 `zcFlip()` 时，`backboardd` 的 fence 必须排在该后台 IB + 上下文切换之后完成，耗时恰为 `6.8–10.5 ms`（硬件真实执行耗时，并非丢中断）。
  2. **真正的 CPU/功耗灾难在“等待方式”**：
     - 用户态调 `NativeAdrenoMethodWaitFence` 时，`PongAdrenoCp.cpp:67` 会睡眠在 GIC SPI 332（`CP_INTERRUPT`）唤醒的 `event_t(&gpu->irq_count)` 上（`1 ms` 超时兜底，真中断微秒级唤醒）；
     - **唯独内核显示翻转热路径 `zcFlip()`（`PongAdrenoScanout.cpp:1563-1582`）完全没用 `gpu->irq_count`**，而是写成了最多 `200` 轮的 **`IODelay(100)` 纯忙等循环**，且每 `100 us` 都对整页 `4,096 B` fence 内存执行 `PongAdrenoInvalidatePoC(..., 4096)`（64 条 `dc ivac` + 2 条 `dsb sy`）！
     - 紧接着在 `PongAdrenoScanout.cpp:1611-1614`（默认 `pong_zc_async=0`），等待 DPU 下一次 120 Hz TE 硬件清零 `CTL_FLUSH`（平均半帧 **`4.185 ms`**，最大 **`8.824 ms`**）时，**又是一段最多 `200` 轮的 `IODelay(100)` 纯忙等**！
     - `logs/video-8.txt:18926` 实测：`11,481` 帧平均每帧忙等 `1,018 + 4,185 = 5,203 us`——在 120 fps 滑动或视频播放时，仅 `zcFlip` 一个函数就白白烧掉 **`120 × 5.20 ms = 624 ms/s`（`62.4%` 整颗大核算力）**！
- **最小改动方案**：
  1. **GPU Fence 中断睡眠等待**：在 `PongAdrenoCp.cpp` 导出轻量内核辅助函数 `bool pong_adreno_wait_fence_kern(uint32_t target, uint32_t timeout_us)`：先快速自旋重查 `<= 40 us`（覆盖 `avg=68–81 us` 的快完成帧，仅刷洗 `fenceOffset` 所在的 **单条 64 B cache line** 而非 `4,096 B` 整页！），若仍未完成则复用 `PongAdrenoCp.cpp:67` 的 `assert_wait_timeout(event_t(&gpu->irq_count), THREAD_UNINT, 1, NSEC_PER_MSEC)` 挂起让出 CPU，由 SPI 332 硬中断 `thread_wakeup` 精确唤醒。`zcFlip()`（`PongAdrenoScanout.cpp:1563-1582`）直接调用该函数替代 `IODelay(100)` 循环。
  2. **DPU VSync Latch 低自旋等待**：在 `PongAdrenoScanout.cpp:1601, 1611-1614` 等待 `dbLatched()` 时，前 `100 us` 检查未锁存后，改用短步长睡眠 `assert_wait_timeout(..., 400 * NSEC_PER_USEC)`（或读取 DPU `INTF_LINE_COUNT` 估算距帧末 `1916` 行的剩余微秒数，先睡去剩余时间的 `80%`，仅最后 `<= 150 us` 用 `IODelay(25)` 着陆），彻底消除 `4.18 ms` 的死循环空转，同时 100% 保持默认同步翻转语义（零撕裂、零旧缓冲提前释放风险）。保留启动参数 `pong_zc_spin=1` 一键回退旧忙等路径以供同包 A/B 对照。
- **风险与回归测试设计**：
  - 风险：XNU 定时器唤醒存在 `~100–200 us` 调度抖动；由于 `dbLatched()` 是硬件在 VSync 边沿自动锁存新缓冲（并非需要软件在微秒级窗口内写寄存器），多睡 `150 us` 只会让 `zcFlip` 返回用户态晚 `0.15 ms`（远小于 `8.33 ms` 帧周期），**绝不会错过当帧 VSync**！
  - 主机单测：在 `tools/zizhan/mac/check-display-host.py` 新增 fence/latch 等待状态机单测，校验单 cache-line 对齐、超时退出与中断唤醒计数。
- **真机 A/B 验收指标**：
  - 在 `pong_touch_synth=6` 120 Hz 连续滑动 + `vt_bench18` 1080p 硬解场景对比 `pong_zc_spin=1` vs 默认新路径：
    1. `backboardd` 在内核态（`zcFlip` / `delay_for_interval`）的 `zizhan_sample` 采样占比下降 **`>= 70%`**；
    2. 滑动平均帧率维持 `>= 118 fps`、`0` 撕裂、`0` fence timeout，活跃滑动整机电流下降 **`>= 40–80 mA`（`180–350 mW`）**。

---

### `[P0-4]` 冷启动与存储：消除 `NativeUfs` `1.5 s` 死等 + `cs_native4k_prepare` `1 MiB` `IO_NOCACHE` 4 核并行哈希

- **精确位置**：
  - `P0-4a`：`drivers/NativeUfs/PongUfsTransport.cpp:620-628`
  - `P0-4b`：`patches/xnu-ipados18/0001-pong-darwin24.patch:3307-3409`（`bsd/kern/ubc_subr.c` 中 `cs_native4k_prepare`，建议以独立增量补丁 `0051-zizhan-cs4k-parallel-nocache.patch` 叠加在 `series` 末尾，不直接手改万行 `0001`）
  - `P0-4c`（可选叠加）：`drivers/NativeUfs/RootTransportLayout.h:5-9`、`drivers/NativeUfs/RootCommands.h:68-82, 99-101`
- **触发频率**：每次冷启动必触发 1 次（耗时 **`1.50 s + 11.30 s = 12.80 s`**，占总启动时间 **`70.3%`**）；首次冷加载未缓存大体积系统/第三方二进制时亦触发。
- **根因与真机日志量化证据**：
  1. `PongUfsTransport.cpp:624` 在循环发布两个 `IOMedia` 窗口（`i=0` 为 `SystemOS`，`i=1` 为 `Data`）时写了 `if (i) IOSleep(1500);`，无论 `SystemOS` 是否已在 `100 ms` 内完成 `IOStorage` 匹配，都硬睡满 **`1,500 ms`**。
  2. `logs/xnu0050-isphysmem-1201.txt:568, 657, 667` 实测 `cs_native4k_prepare` 读取 `dyld_shared_cache` 共 `3,775,059 KiB`（`3.60 GiB`）耗时 **`11.30 s`**：
     - `0001:3344-3385` 使用仅 `16 KiB`（`CS_PAGE_SIZE_16K`）缓冲循环 `235,941` 次调用 `vn_rdwr(UIO_READ, vp, ..., ioflg = 0, ...)`：
       - **隐患 A（页缓存污染）**：`ioflg = 0` 会把整整 **`3.60 GiB`（`943,764` 个 4K 页）** 塞入 XNU UBC 页缓存与 VM 活跃队列，而此后共享缓存由 `shared_region` 映射按需缺页，启动期全量塞入 UBC 纯属双倍内存周转与页回收开销；
       - **隐患 B（单核串行双重 SHA-256）**：每读完 `16 KiB` 就在当前单线程上先算 1 次 `16 KiB` SHA-256 校验原始 Apple CodeDirectory 槽位，再拆成 4 个 `4 KiB` 算 4 次 SHA-256 填入 `native4k` 表——合计在单颗核心上串行计算 **`7.20 GiB` SHA-256**（耗时约 `4.5–5.5 s` 纯 CPU）与串行等待 `2,523` 次 APFS->UFS 同步读（耗时约 `5.5–6.5 s` I/O），期间另外 7 颗 CPU 核完全闲置！
       - **隐患 C（UFS 128 KiB 切块）**：`RootTransportLayout.h:7` 设 `kDataMax = 131072`（`128 KiB`）且 `RootCommands.h:68-76` 仅填 1 个 PRDT 表项，导致 `3.60 GiB` 被切成 **`~30,276` 次** 独立轮询 SCSI `READ(10)` 命令。
- **最小改动方案**：
  1. **`P0-4a`（`PongUfsTransport.cpp:624`，归入 `PERF-02A`）**：将 `if (i) IOSleep(1500);` 替换为有界就绪轮询：在 `i == 1` 发布 `Data` 前，每 `20 ms` 检查窗口 `0`（`SystemOS`）的 `IOMedia` 客户端引用/挂接就绪标志（一旦非空再留 `50 ms` 稳定裕量即刻继续，上限仍封顶 `1,500 ms`），立省 **`~1.2–1.4 s`**。
  2. **`P0-4b`（增量 XNU 补丁 `0051`，归入 `PERF-02B`）**：仅当 `limit >= (16ULL << 20)`（大映射如 `dyld_shared_cache`）时启用大块流水线路径（小二进制保持原 `16 KiB` 路径零开销）：
     - 申请 `1 MiB`（`64 × 16 KiB`）临时 `kalloc_data` 缓冲，并以 `IO_NOCACHE` 标志调用 `vn_rdwr`（每次读 `1 MiB`，调用次数从 `235,941` 降为 **`3,687` 次**，且 `3.60 GiB` 不污染 UBC 页缓存）；
     - 对读入的 `64` 个独立 `16 KiB` 页，分发给最多 `3` 个辅助内核工作线程 + 当前线程（共 **4 核并行**，严格遵守 `<= 4` 并发与安全边界）同时计算 `16 KiB` 验签哈希与 `4 × 4 KiB` 目标哈希；任意一页 `memcmp` 验签不通过立即原子置错并中止返回失败，**100% 保持原有 Apple 签名验证强度不变**！
  3. **`P0-4c`（`NativeUfs`，归入 `PERF-02B`）**：将 `RootTransportLayout.h:7` 的 `kDataMax` 提升至 `524288`（`512 KiB`），并在 `RootCommands.h:68-76` 按 UFSHCI 标准每个 PRDT 表项最大 `256 KiB` 填充 `1..2` 个连续 PRDT 表项（`words[7]` 填入实际 PRDT 项数），使单次 `READ(10)` 吞吐翻 4 倍、命令往返降 4 倍。
- **风险与回归测试设计**：
  - 风险：`NativeUfs` 若对 PRDT 项数敏感，可通过启动参数 `zizhan_ufs_max_kib=128` 瞬时回退；`cs_native4k_prepare` 保留 `zizhan_cs4k_serial=1` 回退原串行路径，且篡改任意 1 字节必须 100% 触发与原路径完全相同的签名拒绝错误码。
  - 主机单测：① 在 `tools/zizhan/tests/xnu-patch-format.py` 验证 `0051` 零 fuzz 正反向回放；② 新增主机 C 单测（clang + gcc:14 ASan/UBSan）对 `1 MiB` 分块 + 4 线程并行 `cs_native4k` 做字节级比对（与单线程输出 `native4k` SHA-256 表 100% 逐字节一致，且注入第 0/31/63 页单比特翻转必检出失败）；③ 单测 `RootCommands.h` `128 KiB / 256 KiB / 512 KiB` PRDT 描述符字布局。
- **真机 A/B 验收指标**：
  - 对比 `logs/xnu0050-isphysmem-1201.txt` 基线（`18.22 s` 到首帧）：
    1. `cs_native4k_prepare` 阶段耗时由 **`11.30 s` 降至 `<= 5.5 s`**；
    2. `ArmCpu` 到 `SpringBoard` 首帧 ZC 总时间由 **`18.22 s` 降至 `<= 11.5 s`**（净快 **`>= 6.5 s`**），`0` CS 验签异常、`0` VMFAULT。

---

### `[P0-5]` GPU DCVS：抑制非触控微提交“假唤醒翻倍”（`wakeMhz` 门限）并放宽触底空闲轮询周期

- **精确位置**：
  - `drivers/PongAdreno/PongAdrenoPlatform.cpp:440-441, 551-562, 626`
  - `drivers/PongAdreno/ZizhanGpuDcvs.h:47-59`
- **触发频率**：亮屏空闲每 **`16 ms`（`62.5 Hz`）** 唤醒一次；后台小组件轻载（`3%` busy）10 分钟内触发 **`506` 次唤醒冲高与 `6,116` 次 GMU 调频**。
- **根因与真机日志量化证据**：
  1. `PongAdrenoPlatform.cpp:557-561`：当 `idle`（上一周期无提交）且本周期 `busyNs > 0` 时，无条件执行 `wake = levelFor(wakeMhz ? wakeMhz : (dcvsMHz(cur)*2 > 578 ? dcvsMHz(cur)*2 : 578))` 并锁死 `50 ms` 不许降频！
  2. `logs/video-8.txt:18908` 抓到惊人现场：**`PONG GPU DCVS: busy 3%, level 8 (645 MHz), % of 10 s at levels 3/6/9/11/13: 3/8/11/10/10, 6116 changes, 0 failed, boosts touch 0 wake 506`**！在 **0 次触控、仅 3% GPU 负载** 下，`WidgetRenderer_` 等后台每秒约 1–2 次、每次仅 `~100 us` 的微小提交反复命中 `idle -> busyNs > 0`，将频率阶梯式翻倍顶到 `578 -> 645 -> 900 MHz`，产生 `6,116` 次跨 GMU HFI 调频消息！
  3. 历史证据交叉印证：`docs/progress/2026-11-20-round3.md` 中 `ux-wake578` 真机实测将 `pong_gpu_dcvs_wake_mhz` 限制在 `578` 时，**亮屏功耗直接立省 `-31 mA`（约 `-135 mW`）**；当时未设默认仅因担心“无触控纯动画首帧重负载”缺更高频。
  4. 此外，`ZizhanGpuDcvs.h:54-58` 在亮屏且 GPU 已降回最低档（`idle == 1 && cur <= floor`）时仍返回 `poll_ms = 16`（`62.5 Hz`），而实际上每当有新 IB 提交或触控时，`pong_gpu_dcvs_on_submit()` 已会立即通过 `thread_wakeup(&dcvsEvent)` 唤醒 DCVS 线程，完全不需要在纯空闲地板档每 `16 ms` 醒来空看一眼 GMU 计数器！
- **最小改动方案**：
  1. **区分触控/重负载唤醒与后台微提交**：在 `PongAdrenoPlatform.cpp:557-561` 中，当 `!wakeMhz` 时：若存在活跃 `touchBoost` 或本周期 `busyNs >= 1500000ULL`（`>= 1.5 ms`，代表真实重绘/动画首帧），保留原翻倍冲高逻辑；若为无触控的微小后台提交（`busyNs < 1.5 ms`），唤醒上限封顶在 **`457 MHz`（或当 `busyNs < 400 us` 时保持 `floor = 324 MHz` 不冲高）**！这样既 100% 保住触控与重动画首帧满血响应，又彻底消灭 `3%` 负载爬上 `900 MHz` 的病态振荡。
  2. **地板档空闲自适应慢轮询**：在 `ZizhanGpuDcvs.h:47-59` 的 `zizhan_gpu_dcvs_sleep_ms()` 中，当 `!in_off_state && idle && cur <= floor`（已连续空闲且停在最低频档）时返回 **`80u`（`12.5 Hz`）**，一旦 `pong_gpu_dcvs_on_submit` 触发则微秒级恢复 `16 ms` 追踪。
- **风险与回归测试设计**：
  - 风险：极低；原 `pong_gpu_dcvs_wake_mhz=<N>` 与 `pong_gpu_dcvs_ms=16` 启动参数完全保留可随时覆盖。
  - 主机单测：更新 `tools/zizhan/tests/` 下 GPU DCVS 纯头文件单测（挂入 `check-display-host.py`），断言：① `idle && cur == floor` 返回 `80 ms`；② `busy > 0` 或 `cur > floor` 返回 `16 ms`；③ `busyNs = 150 us` 非触控不冲上 `578+ MHz`，而 `touch` 或 `busyNs = 2 ms` 正常冲高。
- **真机 A/B 验收指标**：
  - 亮屏静置 + 小组件驻留 5 分钟：`PONG GPU DCVS` 在 `busy <= 5%` 时驻留 `level 0..3`（`<= 457 MHz`）占比 **`>= 90%`**，调频次数下降 **`>= 80%`**，亮屏静态电流下降 **`~25–35 mA`**，且 `pong_touch_synth=6` 滑动帧率零退化。

---

### `[P0-6]` 控制台、温控与蓝牙日志减负：消除逐字节全系统屏障、静默常态 `1 Hz` 温控刷屏与 `bluetoothd` 默认 COW 钩子

- **精确位置**：
  - `patches/xnu-ipados18/0001-pong-darwin24.patch:10740-10795`（`osfmk/arm64/pong_ramoops_console.h`）与 `11548-11560`（`osfmk/console/serial_console.c`）—— 建议以增量补丁形式修改
  - `drivers/ArmDTPlatform/ZizhanThermalService.h:222-230, 299-304`
  - `userland/bt_compat18.c:420-424, 532-534`
- **触发频率**：`/dev/console` 每输出 **1 个字节** 触发 **2 次 `dc civac` + 5 次 `dsb sy`**；`ZizhanThermalService` 每 **`1,000 ms`** 无条件打一行 `IOLog`；`bluetoothd` 每次启动默认打 **`~843` 行** `Zizhan OI/HCI` 日志并脏化 2 个代码页。
- **根因与真机日志量化证据**：
  1. `0001:10726` 用 `ml_io_map_wcomb(0x85200000, ...)` 将 ramoops 映射为 ARM64 **Normal Non-Cacheable / Write-Combining** 内存（根本不进 CPU L1/L2 数据缓存！），但 `pong_ramoops_console_write`（`0001:10740-10795`）每次被调用仍执行 **2 次 `CleanPoC_DcacheRegion_Force`（内部各含 `dsb sy` + `dc civac` + `dsb sy`）+ 5 条显式 `dsb sy`**！更致命的是，`serial_console.c:11556-11560` 的 `console_write_unbuffered(char c)` 对所有用户态 `/dev/console` 输出**逐字节调用 `pong_ramoops_console_write(&c, 1)`**——输出 `500 KB` 文本就要在全系统广播 **`~350 万次 `dsb sy` 屏障`**，拖慢所有 8 颗核心的流水线与写缓冲！
  2. `logs/gateb5-combined-1201.txt` 实测统计：单次 5 分钟运行中，`Zizhan OI:` + `Zizhan HCI:` 占 **`843` 行**（源自 `userland/bt_compat18.c:532` 默认只要没传 `zizhan_bt_oilog=0` 就强行 `vm_protect(..., VM_PROT_COPY)` 改写 `bluetoothd` 只读 `__TEXT` 页钩取内部日志），`ZIZHAN_THERMAL: sample` 占 **`84+` 行**（`ZizhanThermalService.h:300` 在 `41–45 °C` `reason=NONE` 常态下仍每秒 `IOLog`，尽管 `L301-304` 已有周期 `summary` 汇总！）。
- **最小改动方案**：
  1. **Ramoops 屏障收敛 + 单字符行缓冲**：在 `pong_ramoops_console.h` 中，因映射已是 `ml_io_map_wcomb`（Normal-NC），移除无效的 `CleanPoC_DcacheRegion_Force`，改用轻量内存序 `dmb oshst` 保序写指针与正文，仅在遇到 `'\n'` 或批量块写结束时执行 **1 次 `dsb sy`** 刷出 Write-Combine 缓冲（崩溃复位前 `panic` 路径仍保留强制 `dsb sy`）；并在 `console_write_unbuffered` 增加锁内 `128 B` 行缓冲（遇 `'\n'` 或满 `128 B` 一次刷入 ramoops），将屏障频率降低 **`~60x–100x`**。
  2. **`bt_compat18.c` 诊断钩子改为默认关闭（Opt-in）**：将 `userland/bt_compat18.c:532` 从 `if (strstr(args, "zizhan_bt_oilog=0") == NULL)` 改为 **`if (strstr(args, "zizhan_bt_oilog=1") != NULL)`**（日常默认零 `__TEXT` COW 补丁、零刷屏；排障时传 `zizhan_bt_oilog=1` 完整开启）。
  3. **温控常态每秒日志静默**：在 `ZizhanThermalService.h:300` 中，仅在以下任一条件满足时才打印单次 `sample`：① 前 3 次初始采样；② 限频档位/原因发生变化（`d.cpu_level != prev_cpu || d.gpu_level != prev_gpu`）；③ `s.max_cpu_mc >= 75000` 高温预警；④ 显式传入 `zizhan_thermal_verbose=1`。保留原有的周期 `ZIZHAN_THERMAL: summary` 行不变，确保监控可观测性零损失。
- **风险与回归测试设计**：
  - 风险：极低；Normal-NC 上的 `dsb sy`（按行触发 + panic 必触发）在硬件架构上 100% 保证 DRAM 落盘，不会丢失 panic 最后一行。
  - 主机单测：更新 `tools/zizhan/tests/thermal-policy.py` 与 `check-daily-use-host.py` 中的日志边界断言；编译 `libpong-ui18` / `bt_compat18`（`-Werror`）。
- **真机 A/B 验收指标**：
  - 5 分钟标准运行 klog 体积减少 **`>= 120 KB`**，`Zizhan OI:` 行数由 `843 -> 0`（蓝牙功能 `BT-01` 正常扫描连接），常态低温 `ZIZHAN_THERMAL: sample` 刷屏归零而 `summary` 正常输出，panic/autoreset 的 ramoops 尾部完整性 100% 保留。

---

### `[P1-1]` 蓝牙：在 QCA6490 IBS 睡眠态与熄屏空闲期自适应退避 `ZizhanBtProbe` `500 Hz` UART 轮询

- **精确位置**：`drivers/ArmDTPlatform/ZizhanBtProbe.h:64-85, 290, 323-364`
- **触发频率**：全天候每 **`2 ms`（`500 Hz`）** 唤醒内核线程并跨总线读取 QUP SE20 GENI UART（`0x894000`）MMIO。
- **根因与真机日志量化证据**：
  - `ZizhanBtProbe::serve()`（`L346`）固定调用 `rx_bytes(se, serve_in, sizeof serve_in, 2)`，无数据时每次 `IOSleep(1)` 两次共 `2 ms`（`500 Hz`）。
  - `logs/video-8.txt` 实测 QCA6490 蓝牙控制器在无活跃 ACL/SCO 流量时会主动发送 `HCI_IBS_SLEEP_IND (0xFE)` 进入 UART 低功耗睡眠（`ibs.asleep == 1`，10 分钟内 `wakes=68`），但在 `ibs.asleep == 1` 且主机 `tx_head == tx_tail` 期间，`serve()` 依然以 `500 Hz` 空读空的 GENI RX FIFO！
- **最小改动方案**：
  - 在 `ZizhanBtProbe::serve()` 中：当 `ibs.asleep != 0 && tx_head == tx_tail`（控制器已宣告 IBS 休眠且主机无待发包）时，改用 `assert_wait_timeout((event_t)&tx_head, THREAD_UNINT, zizhan_display_power_state() == 0 ? 25 : 15, kMillisecondScale)`（并在 `uart_tx_hook` 入队 TX 字节时调用 `thread_wakeup((event_t)&tx_head)` 零延迟唤醒发包！）；一旦收到控制器唤醒字节 `0xFD`（GENI RX FIFO 硬件缓冲 64 字节绝不溢出 `115200/3M` 单字节 `0xFD`），立即切回 `1–2 ms` 高速收发模式直至下一次 `0xFE`。
  - （进阶可选）挂接 SE20 GENI GIC SPI 中断（RX watermark / stale + `0xFD` 唤醒），实现 IBS 睡眠期 `0 Hz` 纯中断驱动。
- **风险与回归测试设计**：
  - 主机单测：扩展 `tools/zizhan/tests/bt-hci-shim.c`（clang + gcc:14 ASan/UBSan），验证 `0xFE -> sleep_ack` 进入 `15/25 ms` 慢轮询、主机 TX `0 ms` 即时唤醒、对端 `0xFD -> 0xFC` 毫秒级恢复高速收包零丢字节。
- **真机 A/B 验收指标**：
  - 蓝牙开启静置时 `ZizhanBtProbe` 线程唤醒从 `500 Hz` 降至 `<= 66 Hz`（熄屏 `<= 40 Hz`），`BT fail=0`，BLE 广播扫描与已配对设备重连延迟无感知变化。

---

### `[P1-2]` CPU 调频与 L3：触控事件直唤醒替代 `125 Hz` 空轮询 + 静态空闲自适应降 L3 频率

- **精确位置**：
  - `drivers/ArmCpu/PongCpuPolicy.h:51, 226, 248-271, 365-393, 475-490`
  - `patches/xnu-ipados18/0001-pong-darwin24.patch:12214`（`bsd/dev/pong_fts.c` 触控上报处，调用弱符号钩子）
- **触发频率**：`PongCpuPolicy::worker` 每 **`8 ms`（`125 Hz`）** 唤醒一次（其中 3/4 的 tick 仅检查 `pong_touch_activity` 后立即 `continue`）；EPSS L3 缓存在全部亮屏/熄屏未深睡时间内 **100% 锁死在最高档 `1,804.8 MHz`**。
- **根因与真机日志量化证据**：
  1. `PongCpuPolicy.h:249-271` 注释写明：`IOSleep(8)` 唯一目的是在约一帧内看到 `pong_touch_activity` 变化，而真正的负载采样调频每 `4` 个 tick（`32 ms`）才执行一次——这导致无触控和熄屏期间每秒多出 **`94–115` 次** 无效唤醒，且触控刚按下时反而有平均 `4 ms`（最坏 `8 ms`）的轮询滞后！
  2. `logs/gateb5-combined-1201.txt:541`：`Pong CPU: L3 enable 1 LUT=16 300000-1804800 kHz`——因 `gL3Mode` 默认为 `1`（`L51`），只要未过热（`!thermalNow`），即使 8 核负载全为 `0–2%`，L3 共享缓存与互连仍全天候跑在 **`1,804.8 MHz`**！此前历史试验 `g173`（`l3Mode=2` 纯比例跟随）之所以在“返回桌面动画尾段”略慢，是因为手指刚抬起（`boost` 结束）而动画尾段还在跑时 L3 立刻随单核瞬时频率掉档。
- **最小改动方案**：
  1. **触控 `0 ms` 事件直唤醒 + 熄屏慢采样**：导出 `extern "C" void pong_cpu_policy_on_touch(void)`，在 `pong_fts.c` 递增 `pong_touch_activity` 时直接调用 `thread_wakeup(&gTouchWakeEvent)`；`PongCpuPolicy::worker` 改用 `assert_wait_timeout` 在亮屏睡 **`32 ms`（`31.25 Hz`）**、熄屏（`zizhan_display_power_state() == 0`）睡 **`100 ms`（`10 Hz`）**——既把触控升频延迟从 `0–8 ms` 压到 **`0 ms`**，又砍掉 `75%–92%` 的轮询唤醒！
  2. **带长尾保持的智能 L3 档位（`l3Mode=3` 新默认，`pong_cpu_l3=1` 一键恢复常驻满频）**：在触控期间 + **抬手后 `800 ms` 动画惯性尾窗**（完整覆盖 SpringBoard 返回桌面/缩放收尾动画！）或任一核心簇 `load >= 30%` 时，L3 100% 锁满 `1,804.8 MHz`；仅当无触控已超过 `1,000 ms` 且全核最大负载 `< 15%`（纯静态阅读/待机）时，才将 L3 平滑降至 `614.4 MHz`（熄屏未深睡降至 `300 MHz`）。
- **风险与回归测试设计**：
  - 风险：低；保留 `pong_cpu_l3=1` 启动参数 100% 恢复历史静态满频行为以供严格同核 A/B。
  - 主机单测：抽取 L3 状态机纯头文件函数至 `tools/zizhan/tests/`，验证触控瞬间满频、`800 ms` 惯性尾窗保持（覆盖 `g173` 回归点）、`>1,000 ms` 静态降频及过热即时限幅。
- **真机 A/B 验收指标**：
  - 对照 `pong_cpu_l3=1` vs 默认 `l3Mode=3`：`exit_zoom` / `open_zoom` p50/p90 帧耗时不退化（误差 `<= 0.5 ms`），亮屏静态电流下降 **`>= 8–18 mA`（`35–80 mW`）**。

---

### `[P1-3]` XNU `miniamfi`：复用 `cs_blob` 字典缓存，根除每次权限检查重复 `OSUnserializeXML`

- **精确位置**：`patches/xnu-ipados18/0001-pong-darwin24.patch:9591-9682`（`iokit/Kernel/miniamfi_entitlements.cpp`，建议以独立补丁 `0052-zizhan-miniamfi-blob-cache.patch` 叠加）
- **触发频率**：每次 `IOTaskHasEntitlement`、`IOUserClient::copyClientEntitlement`、`minisandbox_priv_grant` 调用均触发（守护进程启动风暴与日常 XPC/IOKit 打开期间达 **数千次**）。
- **根因与真机日志量化证据**：
  - `miniamfi_entitlements.cpp:9592-9621` 的 `copy_entitlements(struct proc *proc)` 每次被调用时，都从 `csproc_get_blob(proc)` 取出原始 XML 字节流，执行 `kalloc` 拷贝添加 `'\0'`，再完整跑一遍 **`OSUnserializeXML()`**（在全局 `OSSymbol` 池锁下动态分配 50–300 个 `OSDictionary`/`OSString`/`OSBoolean` 对象），查完单个布尔键后立刻整棵树 `release()` 销毁！
  - 在 `+15.8..+22.0 s` `launchd` 并发拉起数十个系统守护进程期间（`logs/xnu0050-isphysmem-1201.txt` 中 CPU 温度 3 秒飙升 `28 °C` 的区间），同一进程的 entitlements 往往被连续查询 10–40 次，每次都在内核堆和 `OSSymbol` 锁上重复解析同一份几千字节的 XML。
  - 事实上，XNU 原生 `kern_cs.c` 已经自带线程安全的每 `cs_blob` 字典槽位 API：**`cs_blob_entitlements_dictionary_copy(blob)`** 与 **`cs_blob_entitlements_dictionary_set(blob, dict)`**！
- **最小改动方案**：
  - 在 `copy_entitlements(struct proc *proc)` 中：拿到 `cs_blob *blob` 后，先调 `OSDictionary *cached = (OSDictionary *)cs_blob_entitlements_dictionary_copy(blob);`，命中则直接 O(1) 返回（自带 +1 引用计数）；未命中时才执行一次 `OSUnserializeXML`（顺带兼容 `0xfa/0xde/0x71/0x71` DER 头跳过），解析成功后调用 `cs_blob_entitlements_dictionary_set(blob, dict)` 挂入 `cs_blob`（随 `cs_blob_free` 自动释放，**零内存泄漏**）。
- **风险与回归测试设计**：
  - 风险：极低；`cs_blob` 的 entitlements 在进程生命周期内不可变，且 `cs_blob_free`（`ubc_subr.c` 原生路径）已负责释放 `csb_entitlements` 字典引用；对任何调用方若会就地修改返回字典则只对 `copyClientEntitlement` 做浅拷贝或核查只读调用点（`miniamfi` 内部 3 个调用点均为纯只读 `getObject`）。
  - 主机验证：`xnu-patch-format.py` 正反向回放 + CI/GPU 双 defconfig 内核编译零警告。
- **真机 A/B 验收指标**：
  - 新增原子计数器日志（在 `summary` 打印一次）：启动 30 秒内 `miniamfi` 缓存命中率 **`>= 90%`**（例如 `hits > 2000, parses < 150`），守护进程启动阶段耗时缩短、`0` Jetsam / 沙盒异常。

---

### `[P1-4]` ADSP 与 SLPI：启用 `PongAdsp` 已就绪 IPCC 中断唤醒 + 优化 `ZizhanSlpi` `apps_std` 内存映射/哈希与稳态轮询

- **精确位置**：
  - `drivers/PongPower/PongAdsp.cpp:660-698`、`drivers/PongPower/ZizhanAdspWait.h:1-60`
  - `drivers/PongPower/ZizhanSlpi.cpp:802-845, 958-960, 1275-1282`
  - `drivers/PongPower/ZizhanSlpiStd.h:21-28, 67-73`
  - `drivers/PongPower/ZizhanSlpiSensors.h:184-189`
- **触发频率**：ADSP 常驻 `10 Hz`（`100 ms`）轮询；SLPI 亮屏常驻 **`100 Hz`（`10 ms`）** 轮询，且启动期执行 `48` 次诊断 `smc` 与 **`5,989` 次** `apps_std` 调用（逐字节读写 `1.08 MiB` Device-nGnRnE 内存 + 线性扫描 `1024` 节点）。
- **根因与真机日志量化证据**：
  1. **ADSP**：`PongAdsp.cpp:660` 已挂接硬件 IPCC GIC SPI（`gIrq`）并实现了无丢唤醒竞态的 `ZizhanAdspWait.h`（且 `porting.toml:586` 记载 `POWER-02` 事件候选已上机通过），但 `eventMode` 默认仍为 `0`（`poll-100ms`）。
  2. **SLPI**（对照 `logs/gateb5-combined-1201.txt:7955`：`ZIZHAN_SLPI: stage=10 ... apps_std=5989 open=405 read_b=403287 write_b=673128`）：
     - `ZizhanSlpi.cpp:805, 817, 843, 960` 将 FastRPC 共享缓冲映射为 `kIOMapInhibitCache`（Device-nGnRnE），并用 `for` 循环**逐字节 `volatile` 拷贝**总计 `1,076,415 B`（`1.03 MiB`）传感器配置与校准数据；
     - `ZizhanSlpiStd.h:67-72` 的 `find()` 每次按路径查找虚拟文件时，都对最多 `kNodes = 1024` 个节点线性调用 `strcmp`；
     - `ZizhanSlpi.cpp:1278-1282` 每次正常启动都无条件循环 `id = 0..47` 发起 **48 次纯诊断性质的 `PAS_IS_SUPPORTED` TrustZone `smc #0` 陷入**；
     - `ZizhanSlpiSensors.h:188` 在初始化早已完成（`gSnsStage >= 10`）、加速度计仅以 `10 Hz`（`100 ms`）上报的稳态下，仍保持 `10 ms`（`100 Hz`）GLINK 轮询。
- **最小改动方案**：
  1. 在 `ZizhanSlpi.cpp:805` 将普通 DRAM FastRPC 池映射由 `kIOMapInhibitCache` 改为 `kIOMapWriteCombineCache`（Normal-NC，配合字对齐拷贝 + 单次 `dsb sy`，与 `PongWifi` arena 一致）；在 `ZizhanSlpiStd.h` 的 `Node` 结构体增加 `uint32_t hash`（FNV-1a），`find()` 先比对 32-bit 整数 `hash` 再调 `strcmp`；将 `ZizhanSlpi.cpp:1278-1282` 的 `0..47` 全量 PAS 扫描收进 `zizhan_slpi_diag=1` 开关；在 `ZizhanSlpiSensors.h:188` 当 `!fast_bringup`（即 `stage >= 10` 稳态）时将亮屏 `poll_sleep_ms` 由 `10u` 放宽至 **`25u`（`40 Hz`）**。
  2. 将 `PongAdsp.cpp:660` 在 `gIrq != 0` 时默认启用事件等待（保底超时设为 `2,000 ms` 安全网，`zizhan_adsp_events=0` 可一键退回 `100 ms` 轮询）。
- **风险与回归测试设计**：
  - 主机单测：跑通并扩展 `tools/zizhan/tests/` 中 SLPI `apps_std`、传感器休眠与 `adsp-wait` 单测（clang + gcc:14 ASan/UBSan）。
- **真机 A/B 验收指标**：
  - `ZIZHAN_SLPI` 初始化完成时间缩短，`apps_std=5989` 零错误到达 `stage=10`，屏幕自动旋转延迟 `< 150 ms`，`PongBattery` 电量/电流更新与深睡 `asleep_ms` 100% 正常。

---

### `[P1-5]` 显示：亮屏静态画面 `120 Hz <-> 60 Hz` 自适应刷新率切换（`pong_vrr`）

- **精确位置**：`drivers/PongAdreno/PongAdrenoScanout.cpp:762-767, 1013-1033, 1550-1620`、`drivers/PongPower/PongDsiLease.h`
- **触发频率**：亮屏每分每秒——即使画面一动不动，DPU `AUTOREFRESH` 仍以 **`120.2 Hz`** 连续扫描 `2160×1916×4 B`（`16.68 MiB`）主画布，持续消耗 **`2.00 GB/s`** LPDDR5 + LLCC + DPU + DSI0 带宽。
- **根因与真机日志量化证据**：
  - `logs/gateb5-combined-1201.txt:9422`：`INTF_1 ... frames 120.2/s`；
  - `PongAdrenoScanout.cpp:762-767` **已经内置并真机验证过**（见 `porting.toml:591` `g374-live-fence-control` / `g375-live-60hz`）完整的三星 L18 面板 `panelSwitch120` 与 `panelSwitch60` DCS 指令序列及 `PongDsiTiming` 租约锁（单次切换耗时仅 `~3.6 ms`），目前仅在启动固定选档，尚未接入运行期空闲降档！
- **最小改动方案**：
  - 新增可控开关 `pong_vrr`（首轮合入可设默认 `1`，`pong_vrr=0` 锁死静态 120 Hz）：
    - 当内屏亮屏（`zizhan_display_power_state() == 1` 且非外屏镜像态）、距最近一次 `zcFlip` 画面提交 **且** 距最近一次 `pong_touch_activity` 均已超过 **`600 ms`** 时，由后台低频检查在持 `PongDsiTiming` 租约且确认当前不在 `zcFlip` 翻转窗口的条件下下发 `panelSwitch60`，将面板自刷新降至 **`60 Hz`**（带宽立减 **`1.00 GB/s`**）；
    - 一旦检测到 `pong_touch_activity` 变化（手指刚碰屏幕，甚至早于第一帧合成提交！）或连续 `>= 2` 帧间隔 `< 20 ms` 的动态提交，立即切回 `panelSwitch120`。
- **风险与回归测试设计**：
  - 风险：DCS 切换必须严格与背光/睡眠 DSI 事务通过已有 `PongDsiLease` 互斥，且熄屏前不再发切换包；`pong_vrr=0` 提供零成本瞬时回退。
  - 主机单测：扩展 `tools/zizhan/mac/check-display-host.py` 的 DSI 租约并发与状态机测试，验证亮屏->空闲60Hz->触控120Hz->熄屏全转换无租约冲突、无背光期间交叉发包。
- **真机 A/B 验收指标**：
  - 对比 `pong_vrr=0` vs `pong_vrr=1`：亮屏静态桌面 `INTF_1` 帧计数器在空闲期由 `120.2/s` 降至 **`~60.1/s`**，整机亮屏静态电流显著下降 **`>= 25–50 mA`（`110–220 mW`）**；滑动瞬间恢复 `120 Hz`，无黑闪、无残影、无 DSI FIFO 超时。

---

### `[P1-6]` 用户态与 Wi-Fi 控制面：收敛 `SpringBoard` `300 ms` 主线程反射轮询与 `PongWifiNet` 每次查询 `20.5 KiB` 堆抖动

- **精确位置**：
  - `userland/ui_compat18.c:3508-3543, 4601`（`cover_orient_lock_watch`）
  - `drivers/PongWifi/PongWifiNet.cpp:451-456, 707-716`
- **触发频率**：
  - `SpringBoard` 主 UI 线程每 **`300 ms`（`3.33 Hz`）** 永久唤醒；
  - `wifid` 每次 selector 0 查询分配/释放 `15,408 B + 5,120 B = 20,528 B` 内核堆，并逐字节写 `15,408` 次 `volatile uint8_t`。
- **根因与真机日志量化证据**：
  1. `ui_compat18.c:3508-3543` 在 `SpringBoard` 主队列无限循环 `dispatch_after_f(..., 300 * NSEC_PER_MSEC, ...)`：每次即使折叠状态根本没变（`closed == was_closed`），也先跑一次 `sysctlbyname("kern.zizhan_cam_ctrl")` 再跑 `objc_getClass` + `class_getInstanceMethod` + `method_copyArgumentType` 字符串反射！
  2. `PongWifiNet.cpp:709-714` 的 `Pong80211UserClient::externalMethod` 每次调用都 `IOMallocData(15408)`，并在析构器里用 `volatile uint8_t *v` 逐字节循环 `15,408` 次写 `0`（初衷是擦除 `assoc_request` 中的 WPA 密码，但实际上 `99%` 的调用只是 `wifid` 轮询 RSSI/SSID/link state，见 `logs/gateb5-combined-1201.txt:5831-5933`）；进入 `apple80211()`（`L452`）后在已持全局互斥锁 `IOLockLock(gLock)` 的情况下又每次 `IOMallocData(5120)` + `IOFreeData(5120)`！
- **最小改动方案**：
  1. 在 `ui_compat18.c:3508-3543` 中：① 用 `dispatch_once` 缓存 ObjC 类/selector/ABI 校验结果，零运行期重复反射；② 读取 `sysctl` 后若 `closed == was_closed` 立即重排定时器直接 `return`；③ 当内屏正常展开（`!closed`）且未启用外屏模式时，将轮询周期由 `300 ms` 放宽至 **`1,500 ms`**（合盖态保持 `300 ms` 或接入 Darwin notify）。
  2. 在 `PongWifiNet.cpp` 中：① 将 `apple80211()` 内的 `Out`（`5,120 B`）改为受已有 `gLock` 保护的静态驻留对象（每次仅 `bzero` 实际用到的头部/载荷，零堆分配）；② 将 `Apple80211MethodRequest`（`15,408 B`）改为挂在 `Pong80211UserClient` 实例成员上（配 `IOLock` 串行每实例调用，在 `stop/free` 时释放一次），且仅当 `cmd == APPLE80211_IOC_ASSOCIATE`（携带密钥的关联请求）时才对 `assoc_request` 子结构执行安全擦除！
- **风险与回归测试设计**：
  - 主机验证：`libpong-ui18.dylib` iOS 18 SDK `-Wall -Wextra -Werror` 编译通过；`check-wifi-host.py` 与双 defconfig 内核编译通过。
- **真机 A/B 验收指标**：
  - `SpringBoard` 空闲主线程唤醒减少 `80%`，Wi-Fi 设置页打开、自动重连与 RSSI 显示 100% 正常，WPA 密钥绝不残留或回显。

---

## 4. P2 / Skip 清单（经源码与真机证据明确排除，坚决不折腾）

| 编号 | 排查对象与精确位置 | 排除/暂缓原因与实证依据 |
| :--- | :--- | :--- |
| **`Skip-1`** | GPU 导入 `MiniIOSurface` 提交路径缓存刷洗（`NativeAdrenoMemory.cpp`、`MiniIOSurface.cpp:8804`） | **已处于硬件最优快路径**：Adreno 730 SMMU 已开启 `native_adreno_io_coherent = 1`（`coh=1`），`logs/video-8.txt:18910` 实证 `skips=60/14/973520/452945`，`prepare=0 map=0 release=0 us`，且 `MiniIOSurface::lockCommon` 零缓存刷洗。（仅有一处极低频 `P2`：`NativeAdrenoVm.cpp:178` 首次映射面板池 carveout BO 时调 `pmap_valid_page`，全生命周期仅开机执行数次，耗时 `< 50 us`，无需动）。 |
| **`Skip-2`** | VPU 1080p 零拷贝 `MiniIOSurface` `cleanToPoc`（`drivers/PongPower/ZizhanVpuService.cpp:2168, 2348`） | **严禁删除（正确性红线）**：`MiniIOSurface` 物理页以 Write-Back 属性映射（`0001:6936`），而 Iris2 VPU SID `0x2187` 经非一致路径直写 DRAM；删除 DMA 前后 `dc civac` 会导致 CPU 脏行回写覆盖解码器输出或 CPU 读到旧缓存像素，且合入 `XNU 0050` 后 1080p 已达 **`183.5 / 177.4 fps`**（单帧仅 `5.4 ms`），毫无瓶颈。 |
| **`Skip-3`** | 平台深睡期间 CPU 0 `250 ms` WFI 看门狗节拍（`drivers/ArmDTPlatform/ZizhanSleep.h:83, 219`、`ArmCpuSleep.h`） | **已收敛至甜点**：此前已从 `100 ms` 放宽至 `250 ms`（`4 Hz` 掩码 WFI，CPU 占空比 `< 0.05%`），纯电池深睡实测已达 **`-219 ~ -261 mA`（`952–1133 mW`）**；继续拉长会让物理电源键亮屏与 3 秒强制复位的响应变钝，收益 `< 2 mW`，得不偿失。 |
| **`Skip-4`** | XNU `vm_compressor` 算法与 `0037` `pong_fast_move` 异构迁移参数 | **已验证结论不翻案**：`0045` 已启用原生 `WKdm` 压缩器；`0037` `pong_fast_move` 已在 `docs/progress/2026-11-23-round6.md` 完成真机同包 A/B（中位 `183 vs 166 ms` 无正收益），按仓库准则无新证据绝不重启。 |
| **`Skip-5`** | 常驻 `PongBattery`、`sleepserver`、`ZizhanAudioPlugIn`、`zizhan-avcapture18`、`touch.c` | **纯事件驱动或极低频**：`PongBattery` 60 秒一次；`sleepserver` 纯 XPC 回调；`ZizhanAudioPlugIn` 建连后辅助线程立即退出；`zizhan-avcapture18` 的 `50 ms` 定时器仅在相机 App 活跃预览窗口内存在（`stopRunning` 立即 `dispatch_source_cancel`）；`touch.c` 阻塞在内核字符设备 `read()`。 |

---

## 5. 可直接派单的泳道 B 实施包切分方案（文件零重叠，支持并行/分批）

为确保每个泳道 B worker 改动面最小、职责边界清晰、**修改文件集合 100% 互不重叠**（仅 `porting.toml` 在合流 Gate B 统一汇总或各自登记），将上述全部 12 项 `P0 + P1` 切分为 **2 个独立泳道 B 实施单**：

### 实施单 1：`PERF-02A` —— GPU / Wi-Fi / 控制台 / UFS 挂载延迟核心快路径（纯 `P0` 低风险高收益包）

- **包含条目**：`P0-1`、`P0-2`、`P0-3`、`P0-4a`、`P0-5`、`P0-6`
- **独占修改文件清单**（零触碰 `ubc_subr.c` / `miniamfi` / `ArmCpu` / `PongPower`）：
  1. `drivers/PongWifi/ath11k/PongAth11k.c`
  2. `drivers/PongWifi/PongWifiPlatform.cpp`、`drivers/PongWifi/PongWifiMsi.h`
  3. `drivers/PongAdreno/submit/NativeAdrenoPublish.cpp`
  4. `drivers/PongAdreno/PongAdrenoCp.cpp`、`drivers/PongAdreno/PongAdrenoScanout.cpp`（仅 `zcFlip` fence/latch 等待段）
  5. `drivers/PongAdreno/PongAdrenoPlatform.cpp`、`drivers/PongAdreno/ZizhanGpuDcvs.h`
  6. `drivers/NativeUfs/PongUfsTransport.cpp`（仅 `L624` 有界就绪轮询）
  7. `drivers/ArmDTPlatform/ZizhanThermalService.h`
  8. `userland/bt_compat18.c`
  9. `patches/xnu-ipados18/0051-zizhan-ramoops-linebuf.patch` + `series`（控制台行缓冲与 Normal-NC 屏障收敛）
  10. 对应主机单测：`tools/zizhan/tests/`（Wi-Fi IRQ 门控、DCVS 睡眠与唤醒门限、显示等待）
- **必跑主机门禁**：
  - `python3 tools/zizhan/tests/xnu-patch-format.py`
  - `python3 tools/zizhan/mac/check-display-host.py`
  - `python3 tools/zizhan/mac/check-wifi-host.py --shared <ath12k-shared-dir>`
  - `python3 tools/zizhan/mac/check-daily-use-host.py` + Docker `gcc:14 -Wall -Wextra -Werror -fsanitize=address,undefined`
  - 双配置内核构建（`JOBS=4`）：`DEFCONFIG=pong_ipados18_ci_defconfig` 与 `DEFCONFIG=zizhan_ipados18_gpu_defconfig`
- **预期合入收益**：消除 `1,000 Hz` GPU 死线程 + 砍掉 `20x` Wi-Fi 空闲跨 PCIe BAR 轮询 + 释放 120 Hz 合成 `~50–60%` 单颗大核忙等 + 亮屏静态 DCVS 省 `~31 mA` + 冷启动快 `~1.3 s` + 根治控制台屏障与日志刷屏。

### 实施单 2：`PERF-02B` —— XNU CS4K 并行冷启动加速、权限缓存、全子系统轮询收敛与 60/120 Hz 自适应刷新

- **包含条目**：`P0-4b/c`、`P1-1`、`P1-2`、`P1-3`、`P1-4`、`P1-5`、`P1-6`
- **独占修改文件清单**（与 `PERF-02A` 零文件冲突；若并发开发，`PongAdrenoScanout.cpp` 的 `P1-5` 可在 `02A` 合入后跟进或通过独立头文件 `drivers/PongAdreno/ZizhanPanelVrr.h` 隔离）：
  1. `patches/xnu-ipados18/0052-zizhan-cs4k-parallel-and-amfi-cache.patch`（含 `ubc_subr.c` `1 MiB` `IO_NOCACHE` 4 线程 SHA-256、`miniamfi_entitlements.cpp` `cs_blob` 字典缓存、`pong_fts.c` 触控事件唤醒钩子）
  2. `drivers/NativeUfs/RootTransportLayout.h`、`drivers/NativeUfs/RootCommands.h`（`512 KiB` 双 PRDT + `zizhan_ufs_max_kib` 回退开关）
  3. `drivers/ArmDTPlatform/ZizhanBtProbe.h`（IBS 休眠退避 + TX 即时唤醒）
  4. `drivers/ArmCpu/PongCpuPolicy.h`（触控事件直唤醒 + `l3Mode=3` 800 ms 尾窗自适应 L3）
  5. `drivers/PongPower/PongAdsp.cpp`、`drivers/PongPower/ZizhanSlpi.cpp`、`drivers/PongPower/ZizhanSlpiStd.h`、`drivers/PongPower/ZizhanSlpiSensors.h`
  6. `drivers/PongAdreno/ZizhanPanelVrr.h`（`pong_vrr` 60/120 Hz 空闲切换状态机）
  7. `userland/ui_compat18.c`、`drivers/PongWifi/PongWifiNet.cpp`
  8. 对应主机单测：`tools/zizhan/tests/`（CS4K 4 线程字节级一致性与篡改拒绝单测、UFS 双 PRDT 布局单测、BT IBS 退避、L3 尾窗策略、VRR 租约状态机）
- **必跑主机门禁**：同 `PERF-02A` 全套 macOS + Linux `gcc:14` ASan/UBSan + iOS 18 SDK `libpong-ui18.dylib` `-Werror` + CI/GPU 双配置内核构建（`JOBS=4`）。
- **预期合入收益**：冷启动再快 **`~5.5–7.0 s`**（总启动迈入 **`~10 s` 级**）+ 静态亮屏再省 **`~180–330 mW`**（60 Hz VRR + L3 降频 + BT/SLPI/ADSP 轮询收敛）+ 触控升频 `0 ms` 瞬时响应。

---

## 6. 真机无人值守单变量 A/B 验收规程（供 Gate B 执行）

严格遵守 `AGENTS.md` 设备试验铁律（后置 USB-A、临时 `fastboot boot`、必带 `pong_autoreset=300` 及 3 秒电源键复位、命令行 `< 1024 B`、先备份不动 `/data` 锚点）：

1. **基线对照轮（`perf02-ctrl`）**：在同一安装态 OS 上使用带回退开关的同版内核（或 `c9553c23` 封存锚点 `gateb5-combined-1201`）跑 1 轮标准 300 s 周期（前 90 s：冷启动计时 + `vt_bench18` 1080p Stages 1..8 + `pong_touch_synth=6` 滑动；中段 60 s：亮屏纯静态测量 `PongBattery` 平均电流、DCVS 驻留、Wi-Fi `receiver`/HTTPS 200；后段 150 s：熄屏纯电池深睡测量 `asleep_ms` 与睡眠电流）。
2. **实验验收轮（`perf02-cand`）**：开启全部默认优化跑完全匹配的 300 s 剧本，逐项核验：
   - **冷启动耗时**：`cntv`（`ArmCpu` -> `SpringBoard` 首帧）较基线缩短 **`>= 6.0 s`**；
   - **亮屏静态电流**：`PongBattery` 稳态采样较基线改善 **`>= 50–80 mA`（`~220–350 mW`）**；
   - **活跃流畅度与硬解**：`vt_bench18` H.264 `>= 180 fps` / HEVC `>= 175 fps`、`pong_touch_synth=6` 零丢帧退化、`backboardd` 内核忙等采样降 `>= 70%`；
   - **深睡与稳定性红线**：`asleep_ms >= 225,000 ms`（若同为 300 s 纯深睡剧本）或对应窗口深睡占比不退化，全程 **`0` panic、`0` SError、`0` VMFAULT、`0` SMMU quarantine、`0` Wi-Fi/BT 断连**，`WAIT_ANDROID: PASS`。
