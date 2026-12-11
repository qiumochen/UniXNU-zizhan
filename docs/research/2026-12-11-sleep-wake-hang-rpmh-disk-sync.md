# SM8475 深睡 `Sleep/Wake hang` 根因取证与 RPMh 降频后移修复（`DU-616`）

- **日期**：2026-12-11 / 2026-12-12（UTC+8）
- **状态**：**`DEVICE_VERIFIED`（`gpu-v24` 在 `DU-80` 60 分钟满贯长稳实机 12/12 轮全绿通过，`sleep_trans_max_s=0.139 s`，`0` panic、`0` hang）**
- **关联项**：`DU-51`、`DU-80`、`DU-616`、`DU-623`、`DU-627`、`DU-628`、`DU-638`、`DU-663`、`DU-665`、`DU-666`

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

## 六、2026-12-11 23:55 CST `gpu-v23` (`0058`) 一锤定音：XNU `userland_sysctl()` `EAGAIN` 无限内核自旋根因与彻底修复（`DU-628`）

在 `23:47–23:55 CST` 实跑完整规范包 `out/phase33-v23-silent`（`gpu-v23`，含 `0058-zizhan-pmrd-hang-forensics.patch`），Round 1 深睡（Sleep #8，此前 7 次深睡最大耗时 `0.30 s`）复现看门狗后，`0058` 遥测在**首轮即一锤定音**（零比特翻转 UFS klog `1,589,457 B`）：

```text
Zizhan avcap18: stopRunning (ZizhanCompatSuite) delivered=29
ZIZHAN_SLEEP: WILL_SLEEP lid=open power_key_ready=1 wake_after=15s tick_ms=250
PMRD_HANG_SVC: me=IOPMrootDomain state=27 drvCall=0x3 drvBusy=1 pendingAcks=0 calloutSvc=IOPMrootDomain calloutDrv=IOPMrootDomain calloutReason=0x3 calloutMs=35000
PMRD_HANG_SUSPEND: active=1 count=268 pid=300 name=ZizhanCompatSuit elapsed_ms=34999
PMRD_HANG_RD: phase=0x13 traceData=0x0 powerState=4 diskSync=0 diskSyncMs=0 willNotifyStage=2 willNotifyMs=35001
CORE 2: PC=0xfffffff0090c23cc (_sysctl_root + 0xf4), LR=0xfffffff0090c2420 (_sysctl_root + 0x148)
CORE 0,1,3,5,6,7: _machine_idle + 0xf8
```

### 1. 精确数学证明（4/4 历史 panic 100% 统一解释）

1. **为什么 `tasks_system_suspend()` 卡死在 `ZizhanCompatSuite[300]` 整整 `34,999 ms`**：
   - `IOPMrootDomain::willNotifyPowerChildren()` stage 2 调用 `tasks_system_suspend(TRUE)` → `task_suspend_internal(task)` → `place_task_hold()` → `task_wait_locked(task, FALSE)` → `thread_wait(thread, until_not_runnable=FALSE)`（`osfmk/kern/sched_prim.c:1783`）。
   - `thread_wait(thread, FALSE)` **仅**在 `thread_isoncpu(thread)` 为真时循环等待（不会等待阻塞/休眠线程）。因此 `ZizhanCompatSuite[300]` 的一个线程在 `CORE 2` 上**连续 35 秒停留在内核态未离开 CPU、未返回用户态**。
2. **为什么该线程连续 35 秒滞留在 `_sysctl_root` 且 4 次 panic 分别命中 `_sysctl_root` / `lck_rw_*` / `lck_mtx_*`**：
   - 核查 XNU `bsd/kern/kern_newsysctl.c:2155` `userland_sysctl()`：
     ```c
     do {
         req2 = *req;
         if (!string_is_canonical) {
             namestring[0] = '\0';
         }
         error = sysctl_root(FALSE, string_is_canonical, namestring, namestringlen, name, namelen, &req2);
     } while (error == EAGAIN);
     ```
   - 在 XNU `sysctl` ABI 中，**`EAGAIN` 是内核内部重试哨兵，永远不会返回给用户态**；任何 `SYSCTL_PROC` 处理函数返回 `EAGAIN`（或别名 `EWOULDBLOCK`）都会使 `userland_sysctl()` **陷入无上限、无 `thread_block()`、无 `AST_APC` 检查的内核死循环**！
3. **三条实锤触发源**：
   - **主触发源（`0047-zizhan-app-inject-and-cam-sysctl.patch:72` `sysctl_zizhan_cam_frame`）**：当 `ZizhanCompatSuite` 调用 `camera/stop`（`ZIZHAN_CAM_CMD_OFF` → `ZizhanCamStream.h:1277` `zizhan_cam_pool_invalidate(&gFramePool)` 清空 `published_slot`）的同时，并发 `zcam_pump_tick()` 调用 `sysctlbyname("kern.zizhan_cam_frame", ...)`，`fn(NULL, 0, 0)` 返回 `total == 0`，**`sysctl_zizhan_cam_frame` 返回 `EAGAIN`**！线程立即在内核态以 100% CPU 永动循环：`lck_rw_lock_shared(&sysctl_geometry_lock)` → `_sysctl_root` 遍历 `sysctl__kern_children`（`0x23b4..0x23e8`）→ `lck_mtx_lock(&node_lock)` → `total==0` → `EAGAIN` → `lck_rw_done` → 永无止境！
   - **完美解释全部 4/4 历史 panic**：
     - `v23`：`CORE 2` 命中 `_sysctl_root + 0xf4`（遍历 `SLIST` 循环），`0058` 实锤 `pid=300 ZizhanCompatSuit`；
     - `klog-r7`：`CORE 3` 命中同一 13 指令循环 `_sysctl_root + 0x10c`（`LR = _sysctl_root + 0x148`）；
     - `v22`：`CORE 2 = _lck_rw_done + 0xfc`、`CORE 4 = _lck_rw_lock_shared + 0x44`（`sysctl_geometry_lock` 读写锁热点）；
     - `v21`：`CORE 4 = _lck_mtx_lock + 0x3c`、`CORE 5 = _lck_mtx_lock_contended + 0x338`（`sysctl_zizhan_cam_frame` 内 `node_lock` 竞争热点）。
   - **顺带清除两处潜伏同类地雷**：
     - `drivers/ArmDTPlatform/ZizhanDebugBridge.h:163`（`zizhan_dbg_fb_handler` 无帧缓冲时返回 `EAGAIN` → 直通 `sysctl_zizhan_dbg_fb`）；
     - `drivers/ArmDTPlatform/ZizhanOuterProbe.h:2101`（`zizhan_outer_inject_touch` 开盖未就绪时返回 `EAGAIN` → 直通 `sysctl_zizhan_dbg_ctl`）。

### 2. 彻底根治与永久防回归门禁（`DU-628` / `DU-663`）

1. **`patches/xnu-ipados18/0047-zizhan-app-inject-and-cam-sysctl.patch`**：`sysctl_zizhan_cam_frame()` 在 `total == 0` 时改返 `EBUSY`（永不返回 `EAGAIN`）；`sysctl_zizhan_cam_ctrl()` 对 `fn(val)` 显式钳位 `rc == EAGAIN ? EBUSY : rc`。
2. **`patches/xnu-ipados18/0049-zizhan-live-debug-bridge.patch`**：`sysctl_zizhan_dbg_fb()` 与 `sysctl_zizhan_dbg_ctl()` 对全部驱动回调返回值显式钳位 `err == EAGAIN ? EBUSY : err`。
3. **`drivers/ArmDTPlatform/ZizhanDebugBridge.h` & `ZizhanOuterProbe.h`**：两处 `return EAGAIN;` 均改为 `return EBUSY;`（用户态 `zizhan-debugd18.h` 已将 `EBUSY` 映射为 HTTP `409`）。
4. **永久静态门禁（`tools/zizhan/tests/sysctl-no-eagain.py`，已接入 `check-daily-use-host.py`）**：全量扫描 `patches/xnu-ipados18/*.patch` 全部自定义 `SYSCTL_PROC` 处理函数与关联驱动回调，静态强制保证零 `return EAGAIN`/`EWOULDBLOCK` 且 `0047`/`0049` 具备 `EAGAIN -> EBUSY` 兜底。

## 七、2026-12-12 00:41–01:43 CST `gpu-v24` 60 分钟满贯实机终验（`DU-80` `12/12` 结案）

在 `00:41:06 CST` 满 45 分钟干净冷静窗后，通过第 11 次连续三因子零拔插快启（`2.747 s`）引导 100% 静音 **`out/phase37-v24-silent`**（`gpu-v24`），完整跑通 `DU-80` 60 分钟满贯长稳（`12/12` 轮、`3606.6 s`，含 6× 相机巡检停流 + 6× 外屏合盖展开 + 12× 15 s 深睡）：

- **深睡转换耗时从 `35,000 ms` 看门狗挂死骤降至最大 `0.139 s`（提升 250×）**：`sleep_trans_unfinished=0`、`pmrd_hang=null`、`pmrd_slow_events=[]`、`cpu_off_fail=0`（`18/18` CPU 离线成功）；
- **核心稳定性零异常**：`panic=0`、`watchdog=0`、`jetsam=0`、`fence_timeouts=0`、`latch_timeouts=0`、`dcvs_failed=0`（`5,654` 次切换）、`thermal_pauses=0`（TSENS 峰值 CPU `49.3 °C` / GPU `52.4 °C`）、电压 `4386 -> 4385 mV`（Δ `-1 mV`）；
- **完整里程碑报告**：见 [2026-12-12-du80-soak60-milestone.md](../progress/2026-12-12-du80-soak60-milestone.md)。
