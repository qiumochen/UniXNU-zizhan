# SM8475 深睡 `Sleep/Wake hang` 根因取证与 RPMh 降频后移修复（`DU-616`）

- **日期**：2026-12-11（UTC+8）
- **状态**：代码、1000 步 ASan/UBSan 状态机模糊单测与双核（`gpu-v22`/`ci-v22`）已验证（`HOST_VERIFIED`），待 60 分钟满贯长稳实机终验
- **关联项**：`DU-51`、`DU-80`、`DU-616`、`DU-617`、`DU-618`

## 一、问题现象与实机时间线

在 `DU-80` 60 分钟满贯压测首轮（`out/phase30-v21-silent`, `gpu-v21`, 连续第 8 次三因子免拔插 Fastboot）的 Round 1 中，系统在集中冷启 10 款重负载应用（`Safari`、`WeChat`、`Bilibili`、`SenPlayer`、`Notes`、`DocumentsApp`、`Preferences`、`CompatSuite`、`MercuryPoster`、`WidgetRenderer`）后执行 15 s 深睡时触发内核看门狗 panic：

```text
panic(cpu 6 caller 0xfffffff009552b40): Sleep/Wake hang detected @IOPMrootDomain.cpp:12948
```

通过零比特翻转 UFS klog（`2,125,093 B`）逐次统计 `IOPMrootDomain` `Start Power State Trans.` → `Finish Power State Trans.`（`ON_STATE->SLEEP_STATE`，19.2 MHz 架构计时器）耗时，呈现清晰的脏页劣化阶梯：

| 睡眠序号 | 前置应用负载 | `ON_STATE->SLEEP_STATE` 耗时 | 结果 |
| --- | --- | --- | --- |
| Sleep #8 | 桌面空载 | `0.08 s` | 正常入睡 |
| Sleep #9 | 轻载 | `0.10 s` | 正常入睡 |
| Sleep #10 | 轻载 | `0.14 s` | 正常入睡 |
| Sleep #11 | 启动 `WeChat`（含 `apfs_trim_to_prev_fsize`） | `0.62 s` | 正常入睡 |
| Sleep #12 | 多款重应用脏页累积 | **`16.34 s`** | 逼近 30 s 红线 |
| Sleep #13 | 10 款重应用会话活跃后息屏 | **`> 30.0 s`** | **触发 `Sleep/Wake hang` panic** |

符号化 panic 现场：`CORE 4` 位于 `_lck_mtx_lock+0x3c`，`CORE 5` 位于 `_lck_mtx_lock_contended+0x338`，`CORE 0/1/2/3/7` 位于 `_machine_idle+0xf8`，`CORE 6` 为 30 s `IOPMrootDomain` 看门狗。

## 二、精确根因定位

对照 XNU `iokit/Kernel/IOPMrootDomain.cpp` 睡眠序列与本分支驱动源码：

1. **息屏 3 s（`drivers/PongPower/ZizhanStandbyRpmh.cpp`）**：后台 `worker()` 调用 `applyBusMask(3, "display off")`，将 **`MM0`、`SN2`（System NoC）、`SN7`、`MC0`（LPDDR5 内存控制器）与 `SH0`（LLCC/系统缓存）** 全部压至最小非零档位 `kBcmMin = 0x60004001`（`ab=1, ib=1`）。
2. **息屏 4 s（`drivers/ArmDTPlatform/ZizhanSleep.h`）**：`kIOMessageSystemWillSleep` 回调中，`DU-51` 已把 CPU/L3 的 300 MHz 降频推迟至 `boardPrepare()` 并重新拉起 CPU 2..7，但紧随其后的 `zizhan_standby_rpmh_sleep(1)` **既未恢复上述 5 条总线，又提前把 `cx.lvl` 压至 `64`、`mx.lvl` 压至 `192`**。
3. **`ON_STATE->SLEEP_STATE` 阶段（`IOPMrootDomain.cpp:3868 -> 1153`）**：`sysPowerDownHandler` 调度 `disk_sync_callout` → `sync_internal()` 向 UFS 刷新数十 MiB 的 APFS/SQLite/MMKV 脏页。此时虽然 CPU 核在线，但 DDR (`MC0`/`SH0`)、UFS 互联 (`SN2`) 与 `CX`/`MX` 电压均被锁死在深睡最低谷，导致本应 `< 0.3 s` 完成的落盘被拖慢 50–100×，在 10 款重应用脏页下直接超过 30 s 看门狗上限。

## 三、架构级最小修复（`DU-616`）

利用 `IOPlatformExpert::sleepKernel()`（`iokit/Kernel/IOPMrootDomain.cpp:2963`）在 **`Finish Power State Trans.` 与 `disk_sync_callout` 全部完成之后、进入 `IOCPUSleepKernel()` 之前的正常线程上下文** 调用的天然锚点（无需新增 XNU 补丁，无需在关中断态改写 RPMh 睡眠锁）：

1. **纯 C 状态机（`drivers/ArmDTPlatform/ZizhanSleepPlan.h`）**：新增 `ZizhanRpmhSleepState` 与 4 个纯 C 转移函数（`zizhan_rpmh_sleep_prepare` / `commit` / `early` / `wake`），保证任意 `display-off` / `WILL_SLEEP` / `CANCEL_SLEEP` / `sleepKernel` / `WillPowerOn` 交错路径下，落盘窗口硬件恒为高带宽高电压、深睡态恒为低谷、唤醒/取消零多余写且幂等。
2. **两段式 RPMh 降频（`drivers/PongPower/ZizhanStandbyRpmh.cpp`）**：
   - `zizhan_standby_rpmh_prepare_sleep()`：在 `WILL_SLEEP` 锁定 `sleep_active=1, floor_pending=1`；若息屏已压低 `CX/MX` 或总线，按「先升电压（`MX→CX`）后升总线（`sleep-sync-boost`）」顺序恢复全速供 `disk_sync_callout` 落盘。
   - `zizhan_standby_rpmh_commit_sleep()`：在 `ArmDTPlatform::sleepKernel()` 内按「先降总线（`system-sleep`）后降电压（`CX→MX`）」顺序压入 `<1 W` 深睡低谷。
   - 保留 `zizhan_sleep_rpmh_early=1` 启动参数一键回退旧路径，并同步在 `ArmDTPlatform.cpp` 补齐精简 CI 核（`pong_ipados18_ci_defconfig`）弱桩。
3. **工具链闭环（`DU-617` / `DU-618`）**：
   - `tools/zizhan/mac/zizhan-klog-doctor.py` 新增 `ON_STATE->SLEEP_STATE` 耗时统计（`sleep_trans_max_s`、`sleep_trans_over_5s`、`sleep_trans_unfinished`、`sleep_aborted_count`、`sleep_sync_boost_count`），过滤正常 `CANCEL_SLEEP` 并在落盘 `>= 5 s` 或未完成时自动告警指向 `DU-616`。
   - `tools/zizhan/mac/zizhan-crash-triage.py` 新增 `SleepWake` 归因家族直接映射至 `DU-51`/`DU-616`。

## 四、验证覆盖

- **主机 ASan/UBSan**：`tools/zizhan/tests/zizhan-sleep.py` 新增 `test_rpmh_deferred_sleep()`（含 NULL 安全、正常双段、提前取消零冗余写、旧参数回退及 1000 步确定性状态机模糊测试）PASS。
- **全量主机套件**：`check-display-host.py`、`check-wifi-host.py`、`check-daily-use-host.py`、`zizhan-klog-doctor.py`（19/19，含真实 R1 日志复核 `max_s=16.34, unfinished=1, aborted=2`）、`zizhan-crash-triage.py`（10/10）、`static-audit-shorten.py`（60/60）、`xnu-patch-format.py`（12/12）全部 PASS。
- **双核编译与打包**：`ci-v22` 与 `gpu-v22`（`JOBS=4`）0 警告编过，离线备齐 100% 静音 `out/phase32-v22-silent`（`preflight-cycle/dry-run rc=0`）与在场 `out/next-fix-1211-v22-attended`（`dry-run rc=2`）。

## 五、2026-12-11 21:58 CST `gpu-v22` 实机证伪（假设 1/3）与三份 klog 交叉取证（`DU-623`）

在 `21:49–21:58 CST` 满 46 分钟冷静窗后完成连续第 9 次三因子免拔插 Fastboot（`9/9 = 100%`）并实跑 `out/phase32-v22-silent`（`gpu-v22`，含 `DU-616`），获得**决定性证伪证据**（零比特翻转 UFS klog `1,763,722 B`）：

1. **假设 1（RPMh 总线/电压降频拖慢 `disk_sync_callout`）实机证伪为主因（但保留 `DU-616` 作为清洁睡眠状态机优化）**：
   - `v22` 在 Sleep #1（`0.22 s`）、Sleep #2（`0.09 s`）正常完成两段式 `sleep-sync-boost` + `ArmDTPlatform::sleepKernel()` `system-sleep`；
   - Sleep #3（`run-soak60.py` Round 1 后）`WILL_SLEEP` **已成功把全部 5 条总线与 `CX/MX` 恢复全速**（`ZIZHAN_STANDBY_BW: sleep-sync-boost`），且 `Start Power State Trans.` → `DK: allowPowerChange` 之后的全部 **`35.047 s`** 内 **`PONG_UFS IO` 计数 100% 冻结（`OS n=28966, SystemOS n=22580, Data n=79083, busy=0ms`，零磁盘 I/O）**；
   - 核查 XNU `bsd/vfs/vfs_syscalls.c` 进一步确认 `sync_timeout_seconds = 5`，`sync_internal()` 自身不可能阻塞 35 s；而 `IOServicePMPrivate.h:495` 定义 ARM64 `WATCHDOG_SLEEP_TIMEOUT = 35` s（精确匹配 `v21` `35.089 s` 与 `v22` `35.047 s`）。
2. **三份独立实机挂死 klog（`klog-r7` / `v21` / `v22`）交叉符号化铁证**：
   - 三次挂死均在 `DK: allowPowerChange` 后 `launchd` 立即停止拉起 `lskdd`（PID 1 已冻结），却在 `t = 35.0 s` panic 瞬间仍有 1–2 颗核心持续运行内核态路径：
     - **`klog-r7`（`v13b`, UUID `148BB32C-…`, 精确符号化）**：`CORE 3 PC = _sysctl_root + 0x10c`, `LR = _sysctl_root + 0x148`（`bl _strlcat`，仅在 `!from_kernel && !string_is_canonical` 时执行，**100% 证实 `t = 35.0 s` 仍有用户态进程在执行数字 `sysctl()`**）；
     - **`v22`（UUID `D5B8353F-…`, 精确符号化）**：`CORE 2 = _lck_rw_done + 0xfc`、`CORE 4 = _lck_rw_lock_shared + 0x44`（与 `sysctl_geometry_lock` 读写锁路径一致）；
     - **`v21`（UUID `D6EAD297-…`, 精确符号化）**：`CORE 4 = _lck_mtx_lock + 0x3c`、`CORE 5 = _lck_mtx_lock_contended + 0x338`。
   - **推论**：在 `ON_STATE->SLEEP_STATE` 期间，`tasks_system_suspend(TRUE)` 尚未全部完成（或在其之前的某 `IOServicePM` 阶段/单进程 `task_suspend_internal -> task_wait_locked` 发生阻塞），由于 ARM64 上游 `IOPMrootDomain::sleepWakeDebugTrig(true)` 删去了全部阶段转储，导致现场盲飞。
3. **假设 2 前置精确取证补丁（`DU-623` → `patches/xnu-ipados18/0058-zizhan-pmrd-hang-forensics.patch`，编入 `gpu-v23` / `ci-v23`）**：
   - 在零正常路径开销前提下，为 `IOService::watchdog_timer_expired`、`IOPMrootDomain::sleepWakeDebugTrig`、`disk_sync_callout`、`willNotifyPowerChildren` 与 `osfmk/kern/task.c` `tasks_system_suspend` 增加结构化阶段/驱动/进程遥测（`PMRD_HANG_RD` / `PMRD_HANG_SVC` / `PMRD_HANG_BLOCKED` / `PMRD_HANG_SUSPEND` + 任何 `>= 500 ms` 慢阶段自动打印 `ZIZHAN_PMRD_SLOW:`）；
   - 配套升级 `zizhan-klog-doctor.py`（`DU-624`）与 `zizhan-crash-triage.py`（`DU-625`），于下一 46 分钟冷静窗实跑 `out/phase33-v23-silent` 直接一锤定音锁定精确阻塞阶段/驱动/PID。
