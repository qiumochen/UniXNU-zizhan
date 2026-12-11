# DU-80 60 分钟满贯长稳里程碑报告（`gpu-v24` / `fix-phase28-v67-64g`）

- **测试日期**：2026-12-12（00:41–01:43 CST，100% 静音无人值守 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`，零 UFS 分区刷写）
- **内核 / 引导镜像**：`gpu-v24`（`6b56d430a75c778b`，合入 `DU-628` `sysctl` `EAGAIN -> EBUSY` 根治 + `0058` PMRD 精准观测） / `out/phase37-v24-silent`（`5f2a648c76204c3f`）
- **OS 窗口**：`fix-phase28-v67-64g`（64 GiB 非破坏性根卷）
- **前置快启记录**：第 11 次连续三因子零物理拔插快启 `PASS`（`2.747 s` 一次枚举 `READY`，零 `usbkick`，累计 `11/11 = 100%`）
- **总判定**：**`PASS_WITH_WARNINGS`（`DU-80` 里程碑达成：`12/12` 轮满贯、`3606.6 s` / 60.11 min、中止原因 `none`）**

## 一、核心量化指标

| 维度 | 实测结果 |
| :--- | :--- |
| 完成轮次与总时长 | **`12/12` 轮**，总时长 **`3606.6 s`**（60.11 min），`abort_reason=""` |
| 心跳与温控保护 | `hb_ok=244` / `hb_fail=2`（仅第 1 轮首次唤醒波动）/ `thermal_pauses=0` |
| 深睡进入转换耗时 | `sleep_trans_count=6`（尾部 2.03 MiB klog 环内）、`sleep_trans_unfinished=0`、**`sleep_trans_max_s=0.139 s`**（139 ms 上限，较此前 35,000 ms watchdog 挂死提升 **250×**）、`pmrd_hang=null`、`cpu_off_fail=0`（`18/18` CPU offline 成功） |
| 唤醒后重连耗时 | **P50 `0.13 s`** / R2–R12 范围 `0.02–0.24 s` / max `7.03 s`（仅 R1 首次） |
| 电池与温升 | `100% -> 100%`，`4386 mV -> 4385 mV`（Δ **`-1 mV`**），电池峰值 `31.9 °C`，TSENS 峰值 **CPU `49.3 °C` / GPU `52.4 °C`**，温控降频窗口 `0/171` |
| 显示零拷贝与 GPU DCVS | 累计 `16,704` ZC 帧，`fence_timeouts=0`、`latch_timeouts=0`、`slot_none_free=0`；`5,654` 次 GPU DCVS 切频 **`failed_transitions=0`** |
| GPU BO 池（1024 MiB） | 66 次采样：`in_use` 在 `741–938 MiB` 区间稳定波动（终值 `862 MiB`、峰值 `1006/1024 MiB`），41 次回退 scattered 全程无崩溃 |
| Wi-Fi 长稳 | `rx_frames=79,367`、`ip4_in=41,784`、`error_lines=0`、`input stalls=0`、`rx no buffer=0` |
| 内核红线（12 项） | **11/12 核心红线全 `0`**（`panic=0`, `serror=0`, `data_abort=0`, `vmfault=0`, `smmu_fault=0`, `irq_storm=0`, `jetsam=0`, `watchdog=0`, `core_daemon_crash=0`, `launchd_throttle=0`, `objc_uncaught_exc=0`）；仅 1 项非致命开机单次慢 DHCP（见第三节） |
| 视觉与回落验收 | 4 张跨全周期检查点截屏（`r01`/`r04`/`r08`/`r12`）均通过有效图像与人工目视核验（清晰锁屏+电量/Wi-Fi 图标，无花屏/黑屏）；60 min 结束干净重启回原生 Android（`45.7 s`） |

## 二、逐轮时序记录（12/12 轮，含 6× 相机巡检停流 + 6× 外屏合盖展开 + 12× 15 s 深睡）

| 轮次 | 累计(s) | 电压(mV) | 温控(CPU/GPU) | zc 帧增量 | 重连(s) |
| ---: | ---: | ---: | --- | ---: | ---: |
| 1 | 300.2 | 4386 | 0/0 | +2145 | 7.03 |
| 2 | 600.5 | 4386 | 0/0 | +1168 | 0.23 |
| 3 | 900.7 | 4386 | 0/0 | +1276 | 0.02 |
| 4 | 1200.9 | 4386 | 0/0 | +1101 | 0.23 |
| 5 | 1501.2 | 4386 | 0/0 | +1358 | 0.04 |
| 6 | 1801.4 | 4386 | 0/0 | +1108 | 0.12 |
| 7 | 2101.6 | 4386 | 0/0 | +1345 | 0.02 |
| 8 | 2401.8 | 4385 | 0/0 | +1307 | 0.24 |
| 9 | 2702.1 | 4386 | 0/0 | +1451 | 0.13 |
| 10 | 3002.3 | 4385 | 0/0 | +1345 | 0.03 |
| 11 | 3302.6 | 4385 | 0/0 | +1465 | 0.23 |
| 12 | 3602.8 | 4385 | 0/0 | +1439 | 0.02 |

## 三、五轮攻关演进对比（从 `Sleep/Wake hang` 根因锁定到 12/12 满贯）

| 试验轮次 | 内核版本 | 结果 | 关键观测与结论 |
| :--- | :--- | :--- | :--- |
| Run 1–3 | `gpu-v21` / `gpu-v22` | 分别在 R1/R2 触发 `Sleep/Wake hang` | 35 s watchdog 强杀；最初怀疑磁盘同步 / `RPMh` / PMRD |
| Run 4 | `gpu-v23`（含 `0058` PMRD 观测） | R1 触发 `Sleep/Wake hang` 但首次抓到精确现场 | `PMRD_HANG_SUSPEND: pid=300 name=ZizhanCompatSuit elapsed_ms=34999` + `CORE 2: PC=_sysctl_root+0xf4`，一锤定音锁定 `bsd/kern/kern_newsysctl.c` `while (error == EAGAIN)` 与 `0047` `sysctl_zizhan_cam_frame()` 返回 `EAGAIN` 无限内核自旋 |
| **Run 5（本次）** | **`gpu-v24`（`DU-628` 全量 `EAGAIN -> EBUSY`）** | **`12/12` 满贯 PASS（`3606.6 s`）** | **`sleep_trans_max_s=0.139 s`，`0` panic、`0` hang，彻底根治历史 4/4 阻塞并固化静态 CI 门禁 `sysctl-no-eagain.py`** |

## 四、60 分钟长稳暴露的 3 项非致命发现（透明记录与后续治理）

1. **后台 XPC 服务 `com.apple.mediaanalysisd.service` 5× `SIGABRT`（`MPSKernel.mm:60 Failed to get MPSDevice`）**：
   - 在运行约 45 分钟后的空闲时段，系统自动拉起 `mediaanalysisd-service` 执行后台媒体分析，因该进程不在 `libpong-ui18.dylib` 的注入白名单中，未能加载 `DU-565` `MPSKernel` 守卫而触发 5 次非致命后台退出（不影响前台 UI 与系统稳定性）。
   - **后续治理（Phase 40 `DU-685`）**：将 `mediaanalysisd-service` / `mediaanalysisd` / `photoanalysisd` 纳入 `exec_inject` 覆盖并补充主机单测，消除后台长跑 `SIGABRT`。
2. **`ZizhanCompatSuite` 在 6 轮相机巡检期间触发 10 次 `native-metal: OutOfMemory(Device)`**：
   - 出现于 R6/R8/R10 的 `camera/sweep` 期间（该测试套件当时运行在旧 OS 窗口 `fix-phase28-v67-64g`，尚未包含 `DU-671` 的 Metal 部分分配异常释放修复，且未在 `camera/stop` 主动回收 `zcam` Metal SoftISP 纹理缓存，叠加 `KindLight 64 MiB` GPU 窗口在多镜头频繁切换下偶发短暂 OOM，随后自动回退无崩溃）。
   - **后续治理（Phase 40 `DU-686`）**：在 `userland/zizhan-avcapture18.h` 停流时主动释放 Metal SoftISP 纹理缓存，并经 ADB-only 刷新 OS 试窗 `fix-phase40-v68-64g` 实机复验 `oom=0`。
3. **开机单次慢 DHCP（`link#1 lost-discover`, `ack-after 17666 ms`）**：
   - 仅开机首次关联发生 1 次（后续 60 分钟 `79,367` 帧零断连、零错误；因 `PongWifi` 周期状态摘要重复打印 `link#1` 累计值，被红线检查计为 `non_fatal_boot_dhcp_only=true`）。
   - 保持如实记录，并在 `zizhan-klog-doctor.py` 与 `daily-use-regression.py` 中清晰区分核心内核红线与开机单次慢 DHCP 告警。
