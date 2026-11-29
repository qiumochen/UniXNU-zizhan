# 存量内核第二半区深度对抗性审查（#3）与 `U-04` 12 GiB 内存安全回收核查（2026-11-29）

- **基线提交**：`fcabc45`（派生自 `wip/2026-11-17-audio-sensors`）
- **审查性质**：纯只读源码 / 设备树 / XNU 补丁对抗性审计 + 主机侧物理地址区间精确计算（未修改任何 C/C++/头文件/补丁，未触碰构建树或真机）
- **覆盖范围**：
  1. **审查范围 A（存量内核第二半区）**：`drivers/PongAdreno/`（含 `submit/`、`ArmSmmu4K/`、面板池补丁 `0011`/`0015`）、`drivers/PongWifi/`（含 `ath11k/` 与 `scripts/build-pong-ath11k.py` 生成补丁层）、`drivers/NativeUfs/`（含 `0006`、`tools/zizhan/phone/pinalloc.c`）、`drivers/PongPower/ZizhanCam*`（含 `0047` sysctl 桥接）；
  2. **审查范围 B（`U-04` 12 GiB 物理内存回收）**：`dts/zizhan.dts`、`configs/pong-memory-sm8475.json`、`drivers/DarwinBoot24/`、`patches/xnu-ipados18/0001-pong-darwin24.patch`，并对照 `nagatoquin33/UniXNU-diting @ d374c19501f9733757bc32a515328686dbfaa451`、`UniXNU/DarwinBoot @ 869e2af58165b75305c5f6c65a37e05162cdbe98` 及 `UniXNU/Adreno740 @ 1876c27c670d4ab26dcb9b4e81693db68f8c77c0`。

---

## 一、执行摘要与确认缺陷总表（按修复优先级排序）

### 1.1 核心结论

1. **存量内核第二半区共确认 13 项真实高/中/低危缺陷（`P0` 2 项、`P1` 7 项、`P2` 4 项）**：其中 **12 项可直接在离线主机先行修复并编写主机单测**，仅 `GPU-03`（熄屏/唤醒 GMU DDR 零带宽投票竞态）在离线修复后需真机复核待机功耗与亮屏首帧延迟。
2. **关键正证结论（无缺陷项明确排除）**：
   - **UFS LUN 4/5 只读门禁严密**：`drivers/NativeUfs/RootCommands.h:185-201` 与 `PongUfsTransport.cpp:825-844` 对 LUN 4/5 仅放行 10 字节 `READ(10)`（`cdb[0] == 0x28 && direction == 2`），`WRITE(10)` 严格限定 `lun == 0 && gHost.writable`，不存在任何写穿 Android `modem_a/b` 或 `modemst1/2`/`fsg` 的路径；
   - **GPU 栈帧对照上游 `Adreno740` 12 KiB 隐患**：本仓已将 `scratch_handles_[128]`（`1 KiB`）、`scratch_words_[784]`（`3.1 KiB`）和 `submit_buffers_[128]`（`3 KiB`）移至对象成员，且未引入上游 `OPT-E1` 写清单大数组，当前 `sizeof(Job) == 1,064 B`，暂未达到 `12 KiB` 栈爆点，但 `release()`/`submit()` 仍残留 `job = {}` / `*job = Job{}` 的 `1 KiB` 栈临时对象反模式（见 `GPU-04`）；
   - **相机与 Wi-Fi DMA 映射缓存属性**：相机 `carveout`（`kIOMapInhibitCache` Device 映射）全部采用 `volatile uint64_t` 逐字读写，未触发 `bzero`/`dc zva` 对齐异常；Wi-Fi 64 MiB 池已通过 `arena->map(kIOMapWriteCombineCache)` 获取 Normal-NC 视图且具备 `64 -> 32 -> 24 MiB` 降级回退。
3. **`U-04` 12 GiB 内存回收结论（推荐分两步实施，优先落地纯高地址 Tier 1）**：
   - `zizhan` 整机 `12,288 MiB` LPDDR5 中，XBL/Gunyah/TZ 预留空洞占 `239.0000 MiB`，39 段 `no-map` 保留区占 `604.1445 MiB`（**全部位于 `< 4 GiB`**）；高地址 `[0x8_0000_0000, 0xa_8000_0000)` 全部位于 **36-bit 物理地址空间内（最高 `42 GiB < 64 GiB`）**，所有 DMA 主控（GPU/Wi-Fi/UFS/Camera/VPU SMMU 均为 36-bit OAS，DPU/Audio 低端池独立保留）**零位宽越界风险**。
   - **推荐做（Tier 1，纯高地址零风险）**：升级 `DarwinBoot24` 至 `ExitBootServices` 终态内存表交接 + `DarwinReleaseOutsidePayload`（`DarwinBoot @ 869e2af`），不动 `< 4 GiB` 也不改 UEFI FD，即可零风险收回 `ClaimPongRam` 预留的 **`+256.0000 MiB`**（`[0xa_7000_0000, 0xa_8000_0000)`；若对比 M3 `AllocateHigh` 拷贝 `PONGFAT` 后的 `9,632 MiB` 则净收回 **`+352.0000 MiB`**），使 XNU 受管内存达 **`9,984.0000 MiB`（`9.75 GiB`）**。
   - **有条件推进（Tier 2，低端 `< 4 GiB` 回收约 `+358 ~ +383 MiB` 至 `~10,342 ~ 10,367 MiB`）**：**严禁直接照搬 `diting @ d374c19` 而不换配置**——本轮核查发现本仓仍沿用的 `configs/pong-memory-sm8475.json` 与 `zizhan` 6 段 `no-map` 保留区及 1 段物理空洞存在 **`102.5000 MiB` 重叠**，且 `uefi-zizhan` 的 `XBL RAMDUMP`（`[0x80640000, 0x80800000)`，`1.75 MiB`）为非 WB 的 `EfiConventionalMemory`，必须先替换为 `zizhan` 专属内存表并增加 `EFI_MEMORY_WB` 过滤及 `BOOTSTRAP_TABLE_SIZE` 扩容后方可上机。
   - **暂缓（Tier 3）**：裁剪 UEFI `MemoryMapLib.c` 中 `HYP Reserved`（`+183 MiB`）或 `OEM VM`/`MTE Reserved`（`592 MiB`）涉及 Gunyah Stage-2 / LPDDR5 MTE 固件保护边界，明确建议暂缓。

### 1.2 确认真实缺陷清单

| 优先级 | 编号 | 子系统 | 精确位置 | 缺陷摘要 | 适合离线主机先修 |
| :---: | :---: | :---: | --- | --- | :---: |
| **P0** | `CAM-01` | 相机 / SMMU | `drivers/PongPower/ZizhanCamCapture.h:216-236, 252-268` | `SmmuCamCtx::setup` 读回失败漏关已使能 CB、`teardown` 忽略 `must_retain_tables` 强行释放活跃 SMMU 页表物理页（内核页级 UAF） | **是** |
| **P0** | `CAM-02` | 相机 / 深睡 | `drivers/PongPower/ZizhanCamStream.h:825-838, 857-858, 941-943`；`drivers/ArmDTPlatform/ZizhanSleep.h:68` | `openHardware()` 长达 0.5–1.6 s 拉起与前后切镜期间 `zizhan_cam_sleep_busy()` 返回 `0`，平台深睡可中途断电活跃 ISP DMA 与 `CAM_CC` | **是** |
| **P1** | `GPU-01` | GPU BO / VM | `drivers/PongAdreno/submit/NativeAdrenoMemory.cpp:311-348`；`NativeAdrenoPublish.cpp:435-472` | 池化 GPU BO（`pooled_ == true`）归还 BO 池时漏调 `NativeAdrenoDisconnectPages`（`pmap_disconnect`），残留派生用户态 PTE 可跨进程 UAF | **是** |
| **P1** | `GPU-02` | 扫描输出 / 外屏 | `drivers/PongAdreno/PongAdrenoScanout.cpp:1360-1378, 1407-1441` | `publishCover` seqlock 写端缺奇序号后 store-store 栅栏导致撕裂读；`coverSeq == 0` 回退误把全零 `db[1]` VA 配对 `db[0]` PA | **是** |
| **P1** | `CAM-03` | 相机 / sysctl | `drivers/PongPower/ZizhanCamStream.h:647-713, 912-930`；`patches/xnu-ipados18/0047-*:77-99` | `kern.zizhan_cam_frame` 分 173 次 16 KiB 分块读取未钉住帧槽，跨帧/跨镜头撕裂且写端在 `gLock` 外直接覆写正被读取的缓冲 | **是** |
| **P1** | `CAM-04` | 相机 / KVA | `drivers/PongPower/ZizhanCamStream.h:250-286, 825-831`；`ZizhanCamCapture.h:40-48, 392-395` | `openHardware` 失败回退 OV13B10 未调 `teardown()` 直接覆写 `MmioWin::map`，每次泄漏 8+ MiB KVA 映射并遗留 GCC 相机时钟改动 | **是** |
| **P1** | `WIFI-01` | Wi-Fi / PCIe | `drivers/PongWifi/PongWifiPlatform.cpp:632-642, 682, 699-706` | SPI140 聚合中断累计 64 次非 MSI 事件（如 ASPM L1 链路事件）后**永久关闭硬件 MSI**，熄屏退化至 500 ms 轮询 | **是** |
| **P1** | `WIFI-02` | Wi-Fi / 深睡 | `drivers/PongWifi/PongWifiPlatform.cpp:683, 700, 727, 734-738`；`ZizhanSleep.h:233-245` | `pong_wifi_set_system_sleep(1)` 仅盲等 25 ms 不等 WMI PS / MHI DMA 排空即降 `SN7`/DDR；唤醒后亮屏前滞留 500 ms 慢轮询 | **是** |
| **P1** | `UFS-01` | 存储 / Panic | `drivers/NativeUfs/PongUfsTransport.cpp:328-344, 697-729`；`RootCommands.h:38-41` | 单次 `kIOReturnUnderrun` 或偶发 SCSI `UNIT ATTENTION` 永久置死 `gHost.ready` 卸载全盘；I/O 期间发生 panic 时 `pong_klog_flush(2)` 自毒化丢失落盘日志 | **是** |
| **P1** | `GPU-03` | GPU / DCVS | `drivers/PongAdreno/PongAdrenoPlatform.cpp:466, 513, 547-555` | 熄屏 `wantBus = 0u`（GMU DDR/CN0 零带宽投票）未检查环上活跃命令 `active`，且亮屏首帧最长滞后 `IOSleep(64)` 才恢复总线投票 | 代码可离线先修，需实机复核 |
| **P2** | `GPU-04` | 扫描输出 / 栈 | `drivers/PongAdreno/PongAdrenoScanout.cpp:581-599, 635-646`；`NativeAdrenoSubmit.cpp:262, 429` | 零拷贝画布槽释放未避开当前在扫 `dbShown`/`dbFlipped` 且无锁改 `db[].stride`；`Job{}` 聚合赋值残留 `1,064 B` 栈临时对象隐患 | **是** |
| **P2** | `CAM-05` | 相机 / CCI | `drivers/PongPower/ZizhanCamStream.h:582-604, 733-735, 891-909` | `applySensorAe` 遇 CCI NACK 未调 `zizhan_cci_reset_init_m` 锁死队列；GPIO 初值 `0` 跳过停机恢复；`camCtrl` 无锁交错与切镜残留旧帧 | **是** |
| **P2** | `WIFI-03` | Wi-Fi / 工具 | `drivers/PongWifi/PongWifiNet.cpp:330-340`；`tools/zizhan/phone/pinalloc.c:48-55, 81-106` | `if_output` 在网络深调用栈上分配 `2,000 B` 栈数组；`pinalloc create` 失败不回滚空 pinned 文件且未拒绝多段碎片 extent | **是** |

---

## 二、审查范围 A：各子系统逐项深度对抗审计证据

### 2.1 GPU 与扫描输出（`drivers/PongAdreno/`、`0011`、`0015`）

#### `[P1] GPU-01`：池化 GPU BO（`pooled_ == true`）释放时缺失 `pmap_disconnect` 导致残留用户态 PTE 跨进程 UAF
- **精确位置**：
  - `drivers/PongAdreno/submit/NativeAdrenoMemory.cpp:330-345`
  - `drivers/PongAdreno/submit/NativeAdrenoPublish.cpp:435-472`
- **触发机理**：
  1. `AGXDeviceUserClient::clientMemoryForType`（`NativeAdrenoPublish.cpp:452-453`）为了给用户态提供与 SMMU 一致的非缓存视图，使用裸物理地址段 `IOMemoryDescriptor::withAddressRanges(ranges, count, kIODirectionInOut | kIOMemoryTypePhysical64, nullptr)` 构造视图描述符并缓存于 `views_[]`。
  2. 当客户端调用 `BoFree` 或进程退出走 `clientClose -> teardownConnection` 时，虽然 `removeMappingForDescriptor` 会移除直接由 `clientMemoryForType` 建立的映射，但若用户态曾通过 Mach VM 接口（`mach_make_memory_entry_64`、`mach_vm_remap` 或 fork/inherit）为这些物理页建立了派生用户态 PTE，`removeMappingForDescriptor` 不会追踪也无法清除这些 PTE。
  3. 在 `NativeAdrenoMemory::release()` 中，离散分配路径（`descriptor_ != nullptr`，第 `330-343` 行）专门在第 `340` 行调用了 `NativeAdrenoDisconnectPages(spans_, span_count_)`（底层对每个物理页执行 `pmap_disconnect`）以强制摘除所有残留 CPU 映射；然而**默认主力分配路径——BO 物理池（`pooled_ == true`，容量 256–1024 MiB，此时 `descriptor_ == nullptr`）** 在第 `344` 行直接执行 `if (pooled_) { poolGive(pool_offset_, bytes_); ... }`，**完全漏调了 `NativeAdrenoDisconnectPages`**。
- **后果**：进程 A 释放池化 BO 后，其派生的用户态读写 PTE 仍然有效并指向 `pool.physical + pool_offset_`；当 `poolTake` 立即把同一物理区间分配给 `backboardd`、`SpringBoard` 或另一应用作为 GPU 命令缓冲（IB）或渲染目标时，旧进程可直接读写新进程的 GPU 命令流与像素数据，构成跨进程内存破坏与沙盒逃逸隐患。
- **最小修复建议**：
  ```cpp
  if (pooled_) {
      if (spans_ && span_count_) (void)NativeAdrenoDisconnectPages(spans_, span_count_);
      if (pool.write_combined && spans_ && span_count_)
          (void)NativeAdrenoSetPagesCacheMode(spans_, span_count_, true);
      poolGive(pool_offset_, bytes_);
      pooled_ = false; prepared_ = false; pool_offset_ = 0;
  }
  ```

#### `[P1] GPU-02`：外屏镜像与实时截图 seqlock 写端内存序缺陷及初始回退地址错配
- **精确位置**：`drivers/PongAdreno/PongAdrenoScanout.cpp:511-519, 1360-1378, 1407-1441`
- **触发机理**：
  1. **写端单向屏障方向反置**：`publishCover`（第 `1366-1377` 行）实现顺序锁写端时：
     ```cpp
     const uint32_t s0 = (__atomic_load_n(&coverSeq, __ATOMIC_RELAXED) & ~1u) + 1u;
     __atomic_store_n(&coverSeq, s0, __ATOMIC_RELEASE); // AArch64: stlr
     coverVa = va;
     coverPhys = db[idx].phys;
     coverW = uint32_t(mode.width);
     coverH = uint32_t(mode.height);
     coverStride = ...;
     __atomic_store_n(&coverSeq, s1, __ATOMIC_RELEASE);
     ```
     C11/C++17 内存模型与 ARMv8 `stlr` 的释放语义只禁止**此前**的读写越过 `stlr` 向下重排，**完全允许其后的普通写（`coverVa`、`coverPhys`、`coverStride`）被编译器或 CPU store buffer 提升到 `stlr(&coverSeq, s0)` 之前生效**（Linux 内核 `write_seqcount_begin` 必须在写奇序号**之后**跟一条 `smp_wmb()` / `dmb ishst`）。并发读端 `pong_scanout_cover_snapshot`（外屏软件镜像线程或 `:8089` 实时帧桥接）在无锁读取时，可能观察到 `s0 == s1` 均为旧偶数，却拿到新帧的 `coverVa` 与旧帧的 `coverStride`（例如 presenter `8640` 与零拷贝槽 `8704` 切换瞬间）。
  2. **`coverSeq == 0` 回退槽错位**：第 `1429-1440` 行在 `coverSeq == 0` 时回退返回 `va = dbPoolMapping->getVirtualAddress()`，同时赋 `*phys_out = db[0].phys`。但由第 `511-518` 行与第 `497` 行可知，`db[0]` 是固件 `0xb8000000` splash 缓冲（`offset = ~0ull`，不在 `dbPoolMapping` 内），而 `dbPoolMapping` 基址对应的是 `lease[0]` 即 **`db[1]`**（尚未渲染的全零缓冲）。返回值不仅出现 `va`（`db[1]`）与 `phys`（`db[0]`）物理页不一致，且读出全黑画面。
- **最小修复建议**：在 `__atomic_store_n(&coverSeq, s0, __ATOMIC_RELAXED)` **之后**插入 `__atomic_thread_fence(__ATOMIC_RELEASE)`（编译为 `dmb ishst`），并将 `coverVa`/`coverPhys`/`coverW`/`coverH`/`coverStride` 改为 `__atomic_store_n(..., __ATOMIC_RELAXED)` / `__atomic_load_n(..., __ATOMIC_RELAXED)`；第 `1429` 行回退分支改为仅当 `dbShown > 0 && unsigned(dbShown) < dbN` 时返回 `(bufKernelVa(dbShown), db[dbShown].phys)`，否则返回 `0`。

#### `[P1] GPU-03`：熄屏/唤醒边界 GMU DDR 零带宽投票（`wantBus = 0u`）与在途 GPU 提交竞态
- **精确位置**：`drivers/PongAdreno/PongAdrenoPlatform.cpp:466, 513, 547-555`；`PongAdrenoPowerProfile.h:16-19`
- **触发机理**：
  1. 当 `zizhan_display_power_state() == 0`（熄屏）且 `zizhan_gpu_sleep_bus == 1`（默认开启）时，`dcvs` 线程在第 `547` 行计算：
     `const unsigned wantBus = (inOffState && sleepZeroBus && busyNs * 20 <= ns && want == floor) ? 0u : PongAdrenoPowerLevels[13 - want].bus;`
     其中 `bus = 0u` 对应 `PongAdrenoDdrBandwidth[0] = 0 KB/s`（撤掉 GMU 对 `SH0`、`MC0`、`CN0` 的总线带宽投票），随后第 `466` 行将轮询休眠拉长至 `IOSleep(64)`。
  2. 该判据**没有检查第 `513` 行已算出的 `active`（`CP_RB_RPTR != CP_RB_WPTR`）以及 `NativeAdrenoSubmit` 的在途 job 数**。熄屏后台仍存在约 24 次/秒的短促 GPU 提交（第 `439` 行注释已记录），单次忙时远低于 `64 ms × 5% = 3.2 ms`，导致即使采样当下环缓冲仍有未完成命令（`RPTR != WPTR`），`dcvs` 仍会将 GMU DDR/CN0 投票清零。
  3. 亮屏唤醒（`display_power_state: 0 -> 2 -> 1`）瞬间，`backboardd` 立即并发提交首帧合成负载，而 `dcvs` 无唤醒通知机制，最长需盲等 `64 ms` 才醒来把 `curBus` 从 `0` 恢复为非零档。
- **后果**：GPU CP/UCHE 在 GMU `CN0`/`MC0`/`SH0` 零投票窗口期发起高并发突发 DMA，若恰逢系统退出待机低频态，存在 NOC 背压超时与亮屏首帧卡顿风险。
- **最小修复建议**：第 `547` 行增加 `!active`（以及 `pong_gpu_fences` `submitted == retired`）条件才允许 `wantBus = 0u`；给 `dcvs` 增加基于 `assert_wait_timeout` 的事件唤醒接口，在显示电源恢复非零或 `curBus == 0u` 收到新 `submit` 时立即唤醒恢复总线投票。

#### `[P2] GPU-04`：零拷贝画布槽释放复用竞态 + 对照上游 `Adreno740` 12 KiB 内核栈临时对象核查
- **精确位置**：
  - `drivers/PongAdreno/PongAdrenoScanout.cpp:581-599, 635-646`
  - `drivers/PongAdreno/submit/NativeAdrenoSubmit.h:33-51`；`NativeAdrenoSubmit.cpp:262, 429`
- **审计与对照证据**：
  1. **画布槽在扫复用**：`MiniIOSurface` 销毁画布调用 `pong_panel_slot_give(slotPhys)`（`0011` 第 `30` 行 -> `PongAdrenoScanout.cpp:635`）时，仅持自旋锁 `slotLock` 即置 `slotUsed[i] = false`，未检查 DPU 当前是否正在扫描该槽（`slotDb[i] == dbShown || slotDb[i] == dbFlipped`）。随后新画布调用 `pong_panel_slot_take`（第 `595` 行）在不持 `scanout_gate` 的情况下改写 `db[slotDb[i]].stride = bytesPerRow` 并立即复用物理缓冲，可引起单帧画面闪烁/撕裂及与 `shotIdleCapture` / `publishCover` 读取 `db[].stride` 的数据竞争。
  2. **对照上游 `UniXNU/Adreno740 @ 1876c27c67`（`#797`）栈帧核查**：
     - 上游 `Adreno740` 因在 `Job` 结构体中加入 `NativeAdrenoSubmitManifest` 与 `writes[JobWriteMax]`，使 `sizeof(Job)` 膨胀至约 `12 KiB`，而 `release()` 中的 `job = {};` 与 `submit()` 中的 `*job = Job{};` 在 `clang++ -mkernel` 下会在栈上先构造完整匿名临时 `Job` 再拷贝，直接击穿 XNU `16 KiB` 内核栈。
     - 本仓当前状态：`scratch_handles_[128]`（`1,024 B`）、`scratch_words_[784]`（`3,136 B`）已是 `NativeAdrenoSubmit` 成员（`NativeAdrenoSubmit.h:49-50`），`submit_buffers_[128]`（`3,072 B`）已是 `NativeAdrenoUserClient` 成员，`nativeAdrenoMailboxPoller` 与 `gtDump` 大数组也已改为 `static`，当前 `sizeof(Job) == 1,064 B`，因此**现行二进制单次 `submit` 自有栈帧约 `1.3 KiB`（叠加 `is_io_connect_method` 约 `5.8 KiB`），暂不会溢出**。
     - 遗留隐患：`NativeAdrenoSubmit.cpp:262`（`job = {};`）与第 `429` 行（`*job = Job{};`）仍保留了该聚合赋值写法，不仅无谓消耗 `1,064 B` 栈空间，更是一颗合入上游 `OPT-E1` / `submitManifest` 时必炸的潜伏地雷。
- **最小修复建议**：`pong_panel_slot_give` 若发现槽位等于 `dbShown` 或 `dbFlipped` 则标记 `slotPendingFree[i] = true`，待下一次 `dbFlip` 切走后再置 `slotUsed[i] = false`；对照 `Adreno740 @ 1876c27c67` 为 `Job` 添加 `void reset() { memset(this, 0, sizeof(*this)); }` 并加 `static_assert(__is_trivially_copyable(Job))`，替换第 `262`、`429` 行的 `Job{}` 临时对象。

---

### 2.2 Wi-Fi 子系统（`drivers/PongWifi/`、`scripts/build-pong-ath11k.py`）

#### `[P1] WIFI-01`：SPI140 全局中断累计 64 次空 MSI 后永久不可逆关闭硬件 MSI
- **精确位置**：`drivers/PongWifi/PongWifiPlatform.cpp:624-642, 682, 699-706, 724-730`
- **触发机理**：
  ```cpp
  void irq(void *) {
    unsigned pending = dbi.r(MsiStatus);
    if (pending) { dbi.w(MsiStatus, pending); __atomic_fetch_add(&msiArrivals, 1, __ATOMIC_RELAXED); }
    parf.w(0x228, ParfMsi0);
    static unsigned empty;
    empty = pending ? 0 : empty + 1;
    if (empty >= 64) { dbi.w(MsiEnable, 0); parf.w(0x22c, parf.r(0x22c) & ~ParfMsi0); }
    signalWorker();
  }
  ```
  `PcieGlobalIntid`（SPI140）是高通 PCIe0 RC PARF 的聚合中断线，除 MSI 外，PCIe 链路电源状态迁移（尤其是开机 30 秒后第 `682` 行 `enableAspm()` 开启 ASPM L1 后的链路唤醒/PM 事件）也可能触发一次 `MsiStatus == 0` 的中断脉冲。一旦出现连续 64 次 `pending == 0`，第 `640` 行直接将 `MsiEnable` 与 `ParfMsi0` 清零，且**全驱动没有任何重新打开 MSI 的恢复路径**。
- **后果**：硬件 MSI 在剩余运行期内彻底失效，驱动静默跌落至轮询兜底模式；熄屏时因 `effIdle = 50 ms`（第 `700` 行）且 `effRaise = 500 ms`（第 `727` 行），固件收包与控制事件响应延迟高达 `500 ms`，造成熄屏待机断流、DHCP 续租慢及唤醒网络假死感。
- **最小修复建议**：初始化时在 PARF 中断掩码寄存器中明确屏蔽除 `ParfMsi0` 外的非 MSI 子源；若仍触发连续空中断风暴，改为记录告警并做短时（如 100 ms）退避后由 `worker` 重新使能 `MsiEnable` 与 `ParfMsi0`，绝不永久自废 MSI。

#### `[P1] WIFI-02`：系统深睡 `pong_wifi_set_system_sleep` 25 ms 盲等竞态与 Dark Wake 慢轮询滞留
- **精确位置**：
  - `drivers/PongWifi/PongWifiPlatform.cpp:683, 700, 727, 733-738`
  - `drivers/ArmDTPlatform/ZizhanSleep.h:233-245`
- **触发机理**：
  1. **入睡无排空握手**：`ZizhanSleep::enterSleep`（`ZizhanSleep.h:233`）调用 `pong_wifi_set_system_sleep(1)`，后者仅执行 `gWifiSystemAsleep = 1; signalWorker(); IOSleep(25);`（`PongWifiPlatform.cpp:735-737`）。`worker` 线程是单线程协作式状态机，若此时正在执行扫描、跨频段重连或等待 WMI HTC credit（最长可达数秒），`25 ms` 到期时 WMI `STA_POWERSAVE` 尚未发出、PCIe MHI 环仍在活跃 DMA，而 `ZizhanSleep.h:237` 已立即把 PCIe ANoC（`SN7`）与 DDR（`MC0`/`SH0`）压至 `kBcmMin` 并关停从核进入 WFI。
  2. **唤醒后 Dark Wake 滞留省电慢轮询**：系统唤醒时 `ZizhanSleep.h:244` 调用 `pong_wifi_set_system_sleep(0)`，但在屏幕实际点亮前（例如 `lightDisplayAfterWake` 的 `400 ms` 窗口或仅唤醒 CPU 不亮屏的后台唤醒），`zizhan_display_power_state()` 仍为 `0`。第 `683`、`700`、`727` 行均以 `zizhan_display_power_state() == 0` 维持 `ps = 1`、`effIdle = 50 ms`、`effRaise = 500 ms`，导致唤醒初期网络收发被卡在半秒级慢轮询。
- **最小修复建议**：在 `PongWifiPlatform.cpp` 增加原子握手 `gWifiQuiesced`：`worker` 观察到 `gWifiSystemAsleep == 1` 后完成 `nw_wifi_set_ps(1)` 并暂停主动 MHI 轮询、置 `gWifiQuiesced = 1` 后阻塞在睡眠门上；`pong_wifi_set_system_sleep(1)` 有界轮询等待 `gWifiQuiesced == 1`（上限如 `150 ms`）；`pong_wifi_set_system_sleep(0)` 记录 `gWifiWakeBoostUntil = now() + 2000`，在此 2 s 窗口内强制退出 `500 ms` 慢轮询与 PS 态。

#### `[P2] WIFI-03`（前半）：`if_output` 网络发送热路径在 16 KiB 内核栈上分配 2 KiB 帧缓冲
- **精确位置**：`drivers/PongWifi/PongWifiNet.cpp:330-340`
- **触发机理**：`if_output` 第 `333` 行声明 `uint8_t frame[2000];` 并在栈上执行 `mbuf_copydata`。该函数由 XNU BSD 网络栈（如 `tcp_output -> ip_output -> dlil_output` 叠加 socket filter / NECP / BPF）同步调用，上游栈深已达数 KiB，继续在驱动出口压入 `2,000 B` 栈数组会显著压缩 16 KiB 内核栈安全余量。
- **最小修复建议**：改用 `IOMallocData(2000)` 预分配的每接口发送暂存缓冲（配合轻量互斥锁保护 `mbuf_copydata + nw_wifi_tx`），或让 `nw_wifi_tx` 直接遍历 `mbuf` 链分段拷入 TX ring。

> **Wi-Fi 其余重点项核查记录（确认安全）**：
> - **MHI / QMI / RDDM 故障路径**：`scripts/build-pong-ath11k.py:131-141` 在 `MHI_CB_SYS_ERROR / MHI_CB_FATAL_ERROR / MHI_CB_EE_RDDM` 回调入口直接拦截转调 `pong_ath11k_mhi_failed`（`PongAth11k.c:112-120`），只置 `nw_wifi_stats.last_err = -EIO` 而不重入 Linux 固件复位工作队列；`worker` 检测后停机并**保留 64 MiB DMA 池与 SMMU 页表不释放**（`PongWifiPlatform.cpp:708-713`），无死锁或 DMA UAF。
> - **DMA 64 MiB 分配回退与跨频段/跨 AP 清理**：`PongWifiPlatform.cpp:401-403` 已实现 `64 -> 32 -> 24 MiB` 三级分配回退；`scripts/build-pong-ath11k.py:230-256` 已修复替换连接先 `lx_cancel_delayed(&g_timer); teardown(...)` 发送真实 link-down，并在 `assign_vif_chanctx` 前刷新目标频段 `BSS_CHANGED_BASIC_RATES`（消除 2.4 GHz -> 5 GHz 遗留 CCK 速率问题）。

---

### 2.3 存储与根挂载（`drivers/NativeUfs/`、`0006`、`tools/zizhan/phone/pinalloc.c`）

#### 正证核查：UFS LUN 4 / LUN 5 只读门禁零写穿路径
- **核查位置**：`drivers/NativeUfs/RootCommands.h:185-201`、`drivers/NativeUfs/PongUfsTransport.cpp:688-695, 825-844`
- **证据链**：
  1. 唯一允许进入 `hostSubmit` 发往 UFSHCI 硬件的 SCSI 入口是 `hostScsiDir`（`RootCommands.h:185-201`），其采用硬编码白名单：仅当 `cdb[0] == 0x2a && lun == 0 && direction == 1 && cdbLength == 10 && gHost.writable` 时才放行写命令 `WRITE(10)`；
  2. `lun == 4` 与 `lun == 5` 仅匹配 `(lun == 4 || lun == 5) && cdb[0] == 0x28 && direction == 2 && cdbLength == 10`（设备到主机的只读 `READ(10)`）；
  3. LUN 0 写路径还在 `completeTransfer`（第 `688-695` 行）强制校验物理块区间严格落在 `SHNGROOT` 窗口 `[window.baseByte, window.baseByte + window.size)` 内。**确认不存在任何写穿 LUN 4/5 或越界改写 Android `userdata` 元数据的路径。**

#### `[P1] UFS-01`：非致命单次错误永久卸载全盘根存储 + Panic 并发 I/O 时 `pong_klog_flush(2)` 丢失落盘日志
- **精确位置**：
  - `drivers/NativeUfs/PongUfsTransport.cpp:328-344, 697-729`
  - `drivers/NativeUfs/RootCommands.h:38-41, 224-233`
- **触发机理**：
  1. **非硬件毒化错误误杀整盘**：`completeTransfer`（第 `709-710, 727-728` 行）规定只要 `result != kIOReturnSuccess && result != kIOReturnNotWritable` 就调用 `transportFailure(...)`，而 `transportFailure`（第 `126` 行）无条件置 **`gHost.ready = false`** 且不可恢复。这导致两类完全健康的场景直接杀死全机根文件系统：
     - 调用方 `IOMemoryDescriptor` 剩余长度小于请求块数，`buffer->readBytes/writeBytes` 返回短拷贝触发 `result = kIOReturnUnderrun`（纯软件参数不匹配，UFS 硬件毫发无损）；
     - UFS 设备偶发返回一次非零 SCSI status（例如电源状态转换后的 `CHECK CONDITION` / `UNIT ATTENTION`，此时 `RootCommands.h:231` 返回 `kIOReturnNotReady`，但 **`gHost.poisoned` 仍为 `false`**——对比 `pong_ufs_read_lun` 第 `836` 行专门对每个块做了 3 次重试以消化 `UNIT ATTENTION`，而主根队列 `completeTransfer` 居然 0 次重试直接判死刑！）。
  2. **Panic 与热路径 `pong_klog_flush` 缺陷**：
     - 当内核在任意 APFS 读写进行中（`UTRLDBR` `0x58 != 0`）触发 panic 时，`pong_klog_flush(2)`（第 `331-342` 行）因 `panicking == true` 跳过 `gHost.lock` 直接调 `hostWrite4kLocked`；`hostSubmit`（`RootCommands.h:38-41`）看到 `read32(gHost.hc, 0x58) != 0` 立即置 `gHost.poisoned = true; gHost.ready = false;` 并返回 `kIOReturnBusy`，导致**凡是伴随磁盘 I/O 发生的 panic 均无法将崩溃日志写入 `klog.pin`**。
     - 非 panic 里程碑刷盘（如 `PongAdrenoScanout.cpp:980` 在持 `scanout_gate` 锁时调用 `pong_klog_flush(3)`）同步刷写 `4 MiB + 4 KiB`（33 次 128 KiB UFS 写），长时间阻塞扫描输出门锁与根 I/O 锁。
- **最小修复建议**：
  1. 在 `completeTransfer` 中对 `!gHost.poisoned` 的 `hostRead4kLocked` / `hostWrite4kLocked` 失败增加最多 2 次重试（必要时发一次 `REQUEST SENSE` 清 `UNIT ATTENTION`）；仅当 `gHost.poisoned == true` 时才调用 `transportFailure` 停用控制器，`kIOReturnUnderrun` 仅向单次请求回调报错。
  2. `pong_klog_flush(2)` 在 `panicking` 分支若检测到 `read32(gHost.hc, 0x58) != 0`，先有界轮询 `pollTransferSlot`（如 `50 ms`）等待在途单命令自然收尾后再复用槽 0 刷盘；非 panic `pong_klog_flush` 改投异步线程或移出 `scanout_gate`。

#### `[P2] WIFI-03`（后半 / `pinalloc.c`）：`pinalloc create` 缺乏失败清理、整数溢出校验及单段连续 extent 硬门禁
- **精确位置**：`tools/zizhan/phone/pinalloc.c:48-55, 81-106`
- **触发机理**：
  1. `parse()`（第 `48-55` 行）对命令行字节数未做 `uint64_t` 乘法溢出检查，也未拒绝 `size == 0` 或非 `4096` 整数倍大小；
  2. `create`（第 `81-90` 行）执行 `openat(O_CREAT | O_EXCL)` -> `F2FS_IOC_SET_PIN_FILE` -> `fallocate`：若 `fallocate` 因 `/data` 连续空间不足失败，`die("fallocate", r)` 直接退出而未 `unlinkat` 刚创建的空 pinned 文件，下次重跑即因 `O_EXCL` 报 `EEXIST`；
  3. `create` 末尾调用 `FIEMAP` 仅打印前 8 段 extent 即返回 `0`，未强制校验 `fm.mapped == 1` 且无 `FIEMAP_EXTENT_UNWRITTEN | FIEMAP_EXTENT_DELALLOC | FIEMAP_EXTENT_ENCODED` 标志（而 `NativeUfs` 只支持单个连续物理块窗口）。
- **最小修复建议**：`parse()` 增加溢出与 `4096` 对齐检查；`fallocate` 失败先 `unlinkat(AT_FDCWD, argv[2], 0)` 再退出；`create` 末尾若 `fm.mapped != 1` 或 `e[0].len < size` 或带非常规 extent 标志则报错清理并以非零码退出。

---

### 2.4 相机内核驱动（`drivers/PongPower/ZizhanCam*`、`0047`）

#### `[P0] CAM-01`：`SmmuCamCtx::setup` / `teardown` APPS SMMU 页表物理页 Use-After-Free
- **精确位置**：`drivers/PongPower/ZizhanCamCapture.h:215-236, 252-268`
- **触发机理**：
  1. **触发路径 A（`setup()` 半途失败）**：第 `216` 行 `ArmSmmu4KProgramDisabledContext(&io, bank, &cc, 4096, &prog)` 成功后，APPS SMMU（`0x15000000`）的上下文组 `bank` 已被置为 **`SCTLR.M = 1`（地址翻译开启）且 `TTBR0` 指向 `tables` 的物理页 `table_pa`**。紧接着第 `223-229` 行写入 `S2CR[slot]`、`SMR[slot]` 并做读回比对；若第 `226` 行读回不一致，`break` 跳出时 **`installed` 仍为 `false`**。随后外层清理调用 `teardown()`（第 `253` 行）：因 `if (installed)` 为假，直接跳过 `ArmSmmu4KDisableOwnedContext` 和 `SMR/S2CR` 回滚，在第 `266` 行执行 `tables->release()` 将 64 KiB 页表内存归还 XNU 页分配器！
  2. **触发路径 B（`teardown()` 停用或 `TLBSYNC` 超时）**：即使 `installed == true`，第 `258` 行 `(void)ArmSmmu4KDisableOwnedContext(&io, bank, &cc, 2048, &dis);` 忽略了返回值及 `dis.must_retain_tables` 硬件安全标志（当 CB `SCTLR.M` 未清零或 `TLBSYNC` 忙超时，`ArmSmmu4KLive`/`ArmSmmu4KProgram` 明确要求保留页表内存绝不可释放），第 `266` 行仍无条件 `tables->release()`。
  3. 此外，`PongUfsTransport.cpp:165-182` 启动时在**未持 `pong_smmu_lease_lock` 锁**的情况下扫描并占用 APPS SMMU CB（`PongWifiPlatform.cpp:646` 因此专门等待 `pong_ufs_ready()` 后才触碰 SMMU），而相机 `SmmuCamCtx::setup` 未检查 `pong_ufs_ready()`。
- **后果**：活跃 APPS SMMU 上下文继续使用或缓存已被 XNU 重分配给内核栈、页表或用户进程的物理页作为 SMMU L1/L2/L3 页表，造成灾难性内存破坏或 SMMU/XPU 异常。
- **最小修复建议**：`SmmuCamCtx::setup` 入口先校验 `pong_ufs_ready()`；拆分 `bool cb_programmed` 与 `bool smr_installed`；`setup()` 读回失败在锁内立即恢复 `old_smr`/`old_s2cr` 并调 `ArmSmmu4KDisableOwnedContext`；`teardown()` 仅当 `st == ArmSmmu4KSuccess && dis.disabled_verified && !dis.must_retain_tables` 时才 `tables->release()`，否则将 `tables` 指针置空泄漏隔离（64 KiB）并打印告警。

#### `[P0] CAM-02`：相机 `openHardware()` 拉起与切镜窗口期 `zizhan_cam_sleep_busy()` 漏报空闲，与平台深睡竞态
- **精确位置**：
  - `drivers/PongPower/ZizhanCamStream.h:825-838, 857-858, 941-943`
  - `drivers/ArmDTPlatform/ZizhanSleep.h:68, 224-243`
- **触发机理**：
  - `ZizhanSleep.h:68` 依赖 `zizhan_cam_sleep_busy()` 决定是否拒绝进入深睡（`ZIZHAN_SLEEP: busy (camera active), defer`）；
  - 但 `ZizhanCamStream.h:941-943` 实现为 `return __atomic_load_n(&gActiveSensor, __ATOMIC_ACQUIRE) != 0;`，而 `gActiveSensor` 在 `streamWorker` 第 `838` 行——**即 `sess.openHardware(...)` 完整执行完毕之后**才置为非零，且在关闭/前后切镜（第 `858` 行）时立即清零再进入下一轮 `openHardware()`。
  - `openHardware()` 内含 C-PHY 相位扫描（最多 `6 × 160 ms`）与 VCM 对焦清晰度扫描（`7 × 100 ms`），总耗时长达 **0.5 ~ 1.6 秒**，期间 Titan GDSC、`CAM_CC`、CCI0、PM8008J、APPS SMMU 与 VFE-lite0 DMA 全数处于上电活跃态。
- **后果**：用户在打开相机或切换前后置的 1 秒窗口内若合盖或恰逢空闲睡眠触发，平台直接降下 `MM0`/`MC0`/`SH0`/`CX`/`MX` 电源轨并停核进入 WFI，导致正在运行的 ISP DMA 与相机时钟域访问挂死系统。
- **最小修复建议**：引入计数或布尔标志 `gCamHwInFlight`，在 `streamWorker` 准备调用 `sess.openHardware` 前先置 `1`（并可复核系统未处于睡眠流程），在 `sess.teardown()` 完成后最后置 `0`；`zizhan_cam_sleep_busy()` 判断 `gCamHwInFlight != 0 || gActiveSensor != 0`。

#### `[P1] CAM-03`：`kern.zizhan_cam_frame` 173 次分块拷贝未绑定帧槽，导致画面撕裂、前后摄拼接及无锁覆写竞争
- **精确位置**：
  - `patches/xnu-ipados18/0047-zizhan-app-inject-and-cam-sysctl.patch:77-99`
  - `drivers/PongPower/ZizhanCamStream.h:647-713, 912-930`
- **触发机理**：
  1. `sysctl_zizhan_cam_frame`（`0047` 第 `82-95` 行）将 `2,764,864 B`（`64 B` 头 + `960×720×4` BGRA）拆成 **173 次 `16 KiB` 循环**：每次调 `camFrame(buf, want, off)` 后调 `SYSCTL_OUT(req, buf, got)`（拷贝到用户态页时允许触发缺页阻塞睡眠）。
  2. `camFrame`（`ZizhanCamStream.h:920-928`）在**每一次 `16 KiB` 调用时独立加锁读取当前的 `gPublishedIdx`**！只要一次 `2.76 MiB` sysctl 读取耗时跨过一帧（`~32 ms`），前 `k` 块读自槽 `0`（旧帧甚至旧摄像头），后 `173-k` 块读自槽 `1`（新帧/新摄像头）。
  3. 更严重的是，写端 `captureOneFrame`（第 `657-677` 行）在 **`gLock` 锁外**直接向后台槽 `gPublishedBuf[idx]` 写入 `2.76 MiB` 像素与二维码图案，仅在第 `705-709` 行翻转 `gPublishedIdx` 时短暂持锁。一旦某个读线程因用户页换入停顿超过两帧（`~65 ms`），写端翻转两次后就会在锁外直接覆写读端正在 `memcpy` 的同一缓冲。
- **最小修复建议**：采用**三缓冲池（3 slots：1 正在发布、1 最新已发布、1 供活跃读者钉住）+ 每槽 `in_use` 计数**，或让 `sysctl_zizhan_cam_frame` 在 `off == 0` 时分配/获取固定槽句柄并在整个 `sysctl` 生命周期内钉住同一槽位，写端挑选 `idx != published && in_use[idx] == 0` 的空闲槽写入。

#### `[P1] CAM-04`：`openHardware()` 失败回退未调 `teardown()` 直接覆写 `MmioWin::map`，泄漏 8+ MiB KVA 与相机时钟
- **精确位置**：
  - `drivers/PongPower/ZizhanCamCapture.h:40-48, 392-395`
  - `drivers/PongPower/ZizhanCamStream.h:250-286, 825-831`
- **触发机理**：
  1. `MmioWin::open(pa, sz)`（`ZizhanCamCapture.h:40-46`）未检查 `this->map != nullptr`，直接用新映射覆盖 `map` 成员。
  2. `StreamSession::openHardware` 在第 `256`、`266`、`280` 行早退返回 `false` 时均未调用 `teardown()`（第 `253` 行已改写的 GCC 相机时钟与前面已映射的最多 20 个 MMIO/carveout 窗口均保持存活；`ZizhanCamCapture.h:392-394` 单帧抓拍也有同类早退漏恢复 `s_gcc`）。
  3. `streamWorker`（第 `825-830` 行）在 `sess.openHardware(1)` 或 `openHardware(2)` 返回 `false` 后，**在同一个局部对象 `sess` 上直接调用 `sess.openHardware(4)`** 回退超广角 OV13B10，导致第一次打开的所有 `IOMemoryMap*`（包含 `8 MiB` `carveout` 映射）引用计数泄漏、KVA 永不释放。
- **最小修复建议**：`MmioWin::open()` 首行先执行 `close()`；`openHardware()` 所有失败分支统一在出口调用 `teardown()`。

#### `[P2] CAM-05`：自动曝光 CCI NACK 未复位队列、GPIO 零初值漏恢复及 `camCtrl` 租约竞态
- **精确位置**：`drivers/PongPower/ZizhanCamStream.h:582-604, 733-735, 891-909`
- **触发机理**：
  1. `applySensorAe`（第 `589-597` 行）连续下发 6–7 条 CCI I2C 寄存器写却忽略全部返回值，遇到偶发总线 NACK/超时未调用 `zizhan_cci_reset_init_m(cci, 0)` 复位挂起的硬件队列，导致后续 AE 及 `teardown()` 的 `0x0100=0` 停流命令全部连锁超时；
  2. `teardown()` 第 `733-735` 行以 `if (mclk.va && s_mclk)` 判断是否恢复 TLMM GPIO，但高通 GPIO 默认 `0x00000000`（输入、无拉、2 mA）是合法且常见的上电初值，`s_mclk == 0` 会导致停机后跳过恢复，使断电后的传感器引脚仍挂在 MCLK/CCI 功能态上；
  3. `camCtrl`（第 `891-898` 行）在 `gLock` 锁外分两步写 `gDesiredMode` 和 `gLeaseUntilTicks`，并发心跳与 `CMD_OFF` 可能交错；且关闭或切镜时未使旧传感器的 `gPublishedSeq` 失效，切镜瞬间仍可读出旧镜头残留帧。
- **最小修复建议**：`applySensorAe` 遇任一 `wrSensorReg` 失败立即调 `zizhan_cci_reset_init_m(cci, 0)` 并中止当轮更新；增加显式 `bool pins_saved` 标志恢复 `s_mclk`/`s_pad0`/`s_pad1`；将 `gDesiredMode`、`gLeaseUntilTicks` 与切镜清帧序号收归 `gLock` 原子更新。

---

## 三、审查范围 B：`U-04` 12 GiB 高地址物理内存安全回收核查

### 3.1 `zizhan` 12 GiB（`12,288.0000 MiB`）全量物理地址账本

基于 `dts/zizhan.dts`（由实机 MIUI `V14.0.15.0.TLRCNXM` live FDT 生成）、`uefi-zizhan` `MemoryMapLib.c`、`drivers/DarwinBoot24/DarwinBootPkg/Driver/DarwinBoot.c` 及 `patches/xnu-ipados18/0001-pong-darwin24.patch` 逐字节核算，整机 `12 GiB`（`0x3_0000_0000` B = `12,288.0000 MiB`）物理分布如下：

| 物理地址区间 | 大小（十六进制） | 大小（MiB） | `zizhan.dts` 状态 | UEFI `MemoryMapLib` 状态 | 当前 XNU 状态与安全属性 |
| --- | :---: | ---: | --- | --- | --- |
| `[0x0080000000, 0x00ea000000)` | `0x06a000000` | `1,696.0000` | Bank 0（含全部 39 段 `no-map` 共 `604.1445 MiB`） | 保留区 + UEFI 栈/堆 + `OEM VM`(80M) + `MTE Reserved`(512M) + `360.0039 MiB` WB `Conv` | **未纳入 XNU**（仅借用 `pong-panel-pool` / `pong-audio-dma`） |
| `[0x00ea000000, 0x00f4600000)` | `0x00a600000` | `166.0000` | **不在 `memory@80000000`**（XBL/TZ 预挖空洞 #1） | `TZApps Reserved`（`Reserv`） | **绝对禁区**（TrustZone XPU 硬隔离） |
| `[0x00f4600000, 0x0100000000)` | `0x00ba00000` | `186.0000` | Bank 1（0 段 `no-map`） | 含 `DXE Heap`（`124 MiB`），全段 WB `Conv` | **未纳入 XNU**（UEFI DXE 主堆所在段） |
| `[0x0800000000, 0x0830000000)` | `0x030000000` | `768.0000` | Bank 2 前段（0 段 `no-map`） | WB `EfiConventionalMemory` | **已由 XNU 管理**（当前 `9,728 MiB` 组成之一） |
| `[0x0830000000, 0x0839900000)` | `0x009900000` | `153.0000` | Bank 2 后段（Linux 可用） | 被粗粒度 `HYP Reserved`（`0x830000000+0x10000000`）标为 `Reserv` | 未纳入 XNU（受 UEFI `Reserv` 阻挡） |
| `[0x0839900000, 0x0839f00000)` | `0x000600000` | `6.0000` | **不在 `memory@80000000`**（Gunyah 空洞 #2） | `HYP Reserved`（`Reserv`） | **绝对禁区**（Gunyah EL2 Hypervisor） |
| `[0x0839f00000, 0x083bd00000)` | `0x001e00000` | `30.0000` | Bank 3（Linux 可用） | `HYP Reserved`（`Reserv`） | 未纳入 XNU（受 UEFI `Reserv` 阻挡） |
| `[0x083bd00000, 0x0840000000)` | `0x004300000` | `67.0000` | **不在 `memory@80000000`**（Gunyah 空洞 #3） | `HYP Reserved`（`Reserv`） | **绝对禁区**（Gunyah EL2 Hypervisor） |
| `[0x0840000000, 0x0a70000000)` | `0x230000000` | `8,960.0000` | Bank 4 + Bank 5 主体（0 段 `no-map`） | WB `EfiConventionalMemory`（含 4 GiB 主窗口） | **已由 XNU 管理**（`768 + 8,960 = 9,728 MiB`） |
| `[0x0a70000000, 0x0a80000000)` | `0x010000000` | **`256.0000`** | Bank 5 顶部（0 段 `no-map`） | WB `EfiConventionalMemory`（M3 下顶部 `96 MiB` 为 `PONGFAT` 副本） | **可零风险回收（Tier 1）**：仅因旧 `ClaimPongRam` 预留 256 MiB 固件池而闲置 |
| **合计校验** | `0x300000000` | **`12,288.0000`** | `memory` `12,049 MiB` + 预挖空洞 `239 MiB` | 39 段 `no-map`（`604.1445 MiB`）**0 字节暴露为 `Conv`** | 当前基线 `9,728 MiB`（M3 `AllocateHigh` 下为 `9,632 MiB`） |

> **为什么当前恰好是 `9,728 MiB`？**
> 高端 `>= 32 GiB` 物理 RAM 共 `10,167 MiB`，被 UEFI `HYP Reserved`（`256 MiB`，含 `73 MiB` 真 Gunyah 空洞 + `183 MiB` 粗粒度覆盖）切剩 `768 MiB + 9,216 MiB = 9,984 MiB`；随后 `DarwinBoot.c:569` 的 `ClaimPongRam` 在 `ExitBootServices` 之前主动放弃顶部 `256 MiB`（`PoolStart = PoolEnd - SIZE_256MB`），最终只向 XNU 交接 `9,984 - 256 = 9,728 MiB`（而在 M3 UEFI 中，`PongBootMemoryDxe` 的 `AllocateHigh` 先从顶部切走 `96 MiB` `EfiReservedMemoryType` 存放 `PONGFAT` 镜像，`ClaimPongRam` 再退让 `256 MiB`，实际受管内存进一步降至 `9,632 MiB`）。

### 3.2 对照 `diting @ d374c19` 与 `DarwinBoot @ 869e2af` 发现的 `zizhan` 专属高危陷阱

若按 `nagatoquin33/UniXNU-diting @ d374c19501f9733757bc32a515328686dbfaa451` 与 `UniXNU/DarwinBoot @ 869e2af58165b75305c5f6c65a37e05162cdbe98` 方案将 `/chosen/darwinboot-memory-outside` 与允许表求交后纳入 XNU，**本轮审计发现了 3 处 `zizhan` 绝不能直接照搬的硬差异**：

1. **陷阱 1（致命）：现行 `scripts/make-pong-adt-ipados18.py:222-224` 仍加载 Nothing Phone (2) 的 `configs/pong-memory-sm8475.json`！**
   - 今日未出事的唯一原因是旧 `ClaimPongRam`（`DarwinBoot.c:564`）硬钳位 `>= 0x1_0000_0000` 忽略了全部低端条目。
   - 一旦放开 `< 4 GiB`，`pong-memory-sm8475.json` 的 `allocatable` 与 `dts/zizhan.dts` 的 `no-map` 保留区及物理空洞存在 **`102.5000 MiB` 重叠**：
     - `[0x85600000, 0x85700000)`（`1.0 MiB`）撞上 `zizhan` 5 MiB `region11@85200000`（ramoops/pstore）；
     - `[0xa0400000, 0xa2e00000)`（`42.0 MiB`）撞上 `zizhan` 49 MiB `region24@9fd00000`；
     - `[0xa6b80000, 0xa6e00000)`（`2.5 MiB`）、`[0xa6f00000, 0xa7000000)`（`1.0 MiB`）、`[0xe0000000, 0xe0600000)`（`6.0 MiB`）、`[0xe0a00000, 0xe0b00000)`（`1.0 MiB`）分别撞上 `region25`/`27`/`30`/`32`；
     - `[0xf1400000, 0xf4600000)`（`50.0 MiB`）落在 `zizhan` 低端 `TZApps` 预挖空洞内。
   - **要求**：必须先由 `dts/zizhan.dts` 生成 `configs/zizhan-memory-sm8475.json`。
2. **陷阱 2（高危）：上游 `DarwinBoot @ 869e2af` 的 `DarwinDescriptorRange` 未过滤 `EFI_MEMORY_WB`，会误收 `XBL RAMDUMP` 非缓存区！**
   - `uefi-zizhan` `MemoryMapLib.c` 将 `[0x80640000, 0x80800000)`（`1.75 MiB`，`"XBL RAMDUMP"`）标记为 `Type = EfiConventionalMemory`（`Conv`），但内存属性为 **`UNCACHED_UNBUFFERED_XN`**（无 `EFI_MEMORY_WB`），且该段不在 `zizhan.dts` 的 39 段 `no-map` 中，长度 `>= 1 MiB`、`64 KiB` 对齐。
   - 旧 `ClaimPongRam`（`DarwinBoot.c:559`）检查了 `!(D->Attribute & EFI_MEMORY_WB)`，而上游 `MemoryWindow.h:39-48` 的 `DarwinDescriptorRange` 仅检查 `Descriptor->Type == EfiConventionalMemory`。若不加 `EFI_MEMORY_WB` 过滤且不在 JSON 中剔除 `[0x80640000, 0x80800000)`，XNU 会将该段映射为 Write-Back 普通内存页。
3. **陷阱 3（启动稳定性）：低端碎片区会挤压 `BOOTSTRAP_TABLE_SIZE`（`32` 页 = `128 KiB`）早期页表池！**
   - `0001-pong-darwin24.patch:10132, 10414-10442` 中，每个非 `2 MiB` 对齐的额外内存段首尾都会在 `pong_map_extra_bank` 里调用 `alloc_ptpage(FALSE)` 分配 `4 KiB` L3 页表页。纳入低端 `64 KiB` 对齐碎片段前，应将 `BOOTSTRAP_TABLE_SIZE` 从 `32` 页上调至 `48` 或 `64` 页（或对低端段按 `2 MiB` 对齐裁剪）。

### 3.3 全系统 DMA 物理地址位宽（32-bit vs 36-bit）越界风险核查

`zizhan` 全部高地址物理 RAM 位于 `[0x08_0000_0000, 0x0a_8000_0000)`，**最高物理地址为 `0x0a_8000_0000`（`42 GiB`），最高有效位为 bit 35，严格小于 `36-bit` 上限 `0x10_0000_0000`（`64 GiB`）**。逐主控核查如下：

| 子系统 / DMA 主控 | 硬件地址翻译与位宽限制 | 源码校验位置 | 回收后越界风险判定 |
| --- | --- | --- | --- |
| **CPU / XNU PMAP** | Cortex-X2/A710/A510 PARange `>= 36-bit`；`pong_ram_init` 上限 `12ULL << 30`（`12 GiB`），紧凑页索引 `pmap_pong_pa_index` 不随物理空洞跨度膨胀 | `0001-pong-darwin24.patch:10162-10232, 10308-10369` | **无风险**（若含 `< 4 GiB` 段需扩 `BOOTSTRAP_TABLE_SIZE`） |
| **GPU / GMU (`PongAdreno` + `ArmSmmu4K`)** | GPU SMMU（`0x03da0000`）`IDR2` OAS = **36-bit（`64 GiB`）**；HFI/ring/BO/页表均显式校验 `< (1ULL << 36)` | `PongAdrenoCp.cpp:338`、`PongAdrenoPlatform.cpp:86, 286`、`ArmSmmu4KLive.c` | **无风险**（`42 GiB < 64 GiB`） |
| **DPU 扫描输出 (`SSPP_SRC0_ADDR`)** | 显示 SMMU 旁路，寄存器为 **32-bit 裸物理地址（`< 4 GiB`）** | `PongAdrenoScanout.cpp:477, 508`、`DarwinBoot.c:841-854` | **无风险**（专用 `128 MiB` `pong-panel-pool` 在 `< 4 GiB` 预先保留并从 XNU 排除） |
| **Wi-Fi (`PongWifi` QCA6490 PCIe)** | APPS SMMU（`0x15000000`）OAS = **36-bit**，逐页校验 `pa < (1ULL << 36)`；PCIe RC/EP 使用 32-bit IOVA `0x80000000..0x84000000` 经 SMMU 映射 | `PongWifiPlatform.cpp:386, 444, 451` | **无风险** |
| **存储 (`NativeUfs` UFSHCI)** | UFSHCI `CAP.64AS` 开启 + APPS SMMU **36-bit OAS**，128 KiB 传输缓冲走固定 IOVA `0x10000000` 经 SMMU 映射，上层块读写经 CPU `memcpy` | `PongUfsTransport.cpp:155, 165`、`SmmuTakeover.h:36-39` | **无风险** |
| **相机 (`ZizhanCam*` VFE-lite0)** | ISP 帧写入固定 `< 4 GiB` 保留区 `0x9f500000`（`8 MiB`）；APPS SMMU 页表校验 `table_pa <= (1ULL << 36) - 65536` | `ZizhanCamCapture.h:21, 123, 350` | **无风险** |
| **音频 (`pong-audio-dma`)** | ADSP 32-bit 共享周期缓冲由 `DarwinBoot24` 在 `< 4 GiB` 预先保留 `64 KiB` `EfiReservedMemoryType` | `DarwinBoot.c:772-780, 818-821` | **无风险**（在 XNU 侧同步做 `exclude_span` 双保险） |
| **视频 (`Iris2 VPU` `vidc@aa00000`)** | 固件区固定于 `< 4 GiB` `region12@85700000`（`7 MiB`）；数据面走 APPS SMMU `SID 0x2180`（36-bit OAS） | `ZizhanVpuProbe.h:2-5, 81` | **无风险**（后续实现 VPU 驱动时使用 32-bit IOVA 经 SMMU 映射即可） |

### 3.4 可回收区间分级汇总表与实施决策建议

| 分级方案 | 精确新增物理地址区间 | 新增可回收容量 | 实施后 XNU 受管总量 | 风险等级与明确建议 |
| --- | --- | ---: | ---: | --- |
| **Tier 1（纯高地址终态表 + Payload 释放）** | `[0x0a70000000, 0x0a80000000)`（M3 `AllocateHigh` 下为 `[0x0a6a000000, 0x0a80000000)`） | **`+256.0000 MiB`**（相对 M3 实得为 **`+352.0000 MiB`**） | **`9,984.0000 MiB`（`9.75 GiB`）** | **零风险 —— 强烈推荐立即做**。完全不碰 `< 4 GiB`、不碰 39 段 `no-map`、不碰 Gunyah `HYP Reserved`、不改 UEFI FD，仅消除 `ClaimPongRam` 256 MiB 冗余预留并释放已验证的 `DARWIN_INPUT_PAYLOAD_DISK`。 |
| **Tier 2（Tier 1 + `< 4 GiB` WB 空闲区交集）** | `[0x00a2e00000, 0x00a6000000)` (`50M`) + `[0x00a8000000, 0x00b8000000)` (扣 `128M` 面板池剩 `128M`) + `[0x00bab00000, 0x00bb000000)` (`5M`) + `[0x00e5700000, 0x00e8800000)` (`49M`) + `[0x00f4600000, 0x0100000000)` (扣 DXE 堆 `BootServices*` 剩 `~126–151M`) | **约 `+358 ~ +383 MiB`**（叠加 Tier 1 共 **`+614 ~ +735 MiB`**） | **`~10,342 ~ 10,367 MiB`（`~10.11 GiB`）** | **低风险（有 3 项硬前置）—— 推荐作为第二单变量实验推进**。必须先完成：① 生成 `configs/zizhan-memory-sm8475.json` 替换 `pong` 表；② `DarwinOutsideRanges` 强制检查 `EFI_MEMORY_WB`（排除 `0x80640000` `XBL RAMDUMP`）；③ `BOOTSTRAP_TABLE_SIZE` 扩至 `48+` 页并对 `pong-panel-pool`、`pong-audio-dma` 与 GOP FB 执行 `exclude_span`。 |
| **Tier 3（裁剪 UEFI `HYP Reserved` / `OEM VM` / `MTE Reserved`）** | `[0x0830000000, 0x0839900000)` (`153M`) + `[0x0839f00000, 0x083bd00000)` (`30M`) 等 | 理论 `+183 MiB`（高）/`+122 MiB`（低） | — | **中高风险 —— 明确建议暂缓**。需重编 UEFI FD，且可能触碰高通固件 Gunyah Stage-2 / LPDDR5 MTE 硬件标签区保护，收益不足 2%，不值得引入启动链未知风险。 |
