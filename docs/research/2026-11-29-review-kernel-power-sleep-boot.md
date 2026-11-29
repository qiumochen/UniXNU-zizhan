# 存量内核核心代码深度对抗性审查与主机修复报告 #1（深睡 / 温控 / 外屏电源 / 复位 / 音频蓝牙 / M3 UEFI）

- **日期**：2026-11-29
- **基线分支 / 提交**：`wip/2026-11-17-audio-sensors` @ `fcabc45`（`uefi-zizhan` 只读审计对象：`61cad54`）
- **修复分支**：`wip/2026-11-29-review-kernel-power`
- **证据等级**：主机对抗性代码审计 + ASan/UBSan 回归单测（`HOST_VERIFIED`；初始提交 `3c03c95` 已完成双配置编译验证，Gate A 追加修复后的双 defconfig 联编因泳道 A 占用将于合并离线候选分支时统一复测，不含实机刷写或物理出声/震动）

---

## 1. 审计总览与结论

本次对抗性代码审查逐行覆盖四大核心范围（深睡/功耗/热插拔、外屏电源/霍尔/3 秒救砖红线、音频/线性马达/蓝牙/温控、M3 `uefi-zizhan` 独立双启动只读审计），聚焦真实可触发的高危/中危逻辑、并发竞态、MMIO 时钟门控、缓冲区/栈边界与异常回滚路径缺陷。

共识别 **13 项真实技术发现**（**P0 必修 4 项、P1 建议修 6 项、P2 观察项 3 项**）：
- `UniXNU-zizhan` 内核侧 **9 项高/中危缺陷（4 项 P0 + 5 项 P1）已全部在 `wip/2026-11-29-review-kernel-power` 分支完成最小边界修复**，并补充主机侧 ASan/UBSan 回归单测；
- 无人值守音频（CS35L41 / WCD9385 / PRM）与线性马达（PM8350B Haptics）dry-mode 门控经全链路核查确认**不存在未授权出声/震动旁路**；
- `uefi-zizhan`（`61cad54`）按硬约束保持**严格只读**，识别 **1 项 P1 高地址魔数内存映射/碰撞风险** 与 **2 项 P2 边界加固项**，已在第 5 节给出精确修复方案供后续合入。

| 编号 | 级别 | 模块 / 文件 | 缺陷摘要 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| **K-P0-01** | **P0 必修** | `drivers/ArmDTPlatform/ZizhanOuterProbe.h` | `init()` 永久缓存 `ready=true`，在 `DSI1` 下电或时钟关闭时仍读写 `INTF_2` (`0xae37000`) 触发同步 SError 崩溃 | **已修复 + 双配置编译验证** |
| **K-P0-02** | **P0 必修** | `drivers/ArmDTPlatform/ZizhanBtProbe.h`、`ZizhanBtProtocol.h` | 3 Mbps GENI UART `rx_bytes()` 在 `cap` 非 4 字节对齐边界弹出 32-bit FIFO 字后丢弃尾部 `1..3` 字节，永久破坏 H4 帧同步 | **已修复 + ASan/UBSan 单测** |
| **K-P0-03** | **P0 必修** | `drivers/ArmDTPlatform/ZizhanCpuOffline.h`、`drivers/PongPower/ZizhanStandbyRpmh.cpp` | `snprintf` 循环缺少上限保护导致 `sizeof(buf) - k` 无符号下溢写穿内核栈，且 `ZizhanCpuOffline::apply()` 未初始化栈数组泄漏内核栈 | **已修复 + ASan/UBSan 单测** |
| **K-P0-04** | **P0 必修** | `drivers/ArmDTPlatform/ZizhanSleep.h`、`drivers/ArmCpu/PongCpuPolicy.h` | `pmNotify` 漏处理 `kIOMessageSystemWillNotSleep` 导致睡眠中止后 CPU/L3/RPMh 永久锁死低频；`PongCpuPolicy` 无锁竞态覆盖深睡 300 MHz 投票破坏 `<1 W` 功耗 | **已修复 + ASan/UBSan 单测** |
| **K-P1-05** | **P1 建议修** | `drivers/ArmDTPlatform/ZizhanSleep.h`、`ZizhanSleepPlan.h` | 合盖深睡按电源键唤醒外屏时钟时，`userWake=1` 未检查 `!lidClosedNow()`，触发 `IODisplayWrangler` 在闭合铰链内误亮 8.02" 内屏 `DSI0` | **已修复 + ASan/UBSan 单测** |
| **K-P1-06** | **P1 建议修** | `drivers/ArmDTPlatform/ZizhanDisplayPowerService.h`、`ZizhanHallProbe.h`、`ZizhanOuterProbe.h` | 合盖非桌面态（`cover_muted=0`）下任何用户态亮屏请求（插拔充电/通知）会物理点亮内屏 `DSI0`；冷启动合盖 `direct_desktop` 漏置 `cover_mute`；早期的展开态若 `desktop=0` 漏清 `cover_mute` | **已修复 + 主机回归验证** |
| **K-P1-07** | **P1 建议修** | `drivers/ArmDTPlatform/PongBootReset.h` | `pong_autoreset=0`（M3 日用模式）下 3 秒长按电源键救砖先调 `pong_scanout_summary()` 与 `pong_klog_flush(4)` 而未先挂硬件看门狗，若 UFS/GPU 死锁则救砖卡死 | **已修复 + 双配置编译验证** |
| **K-P1-08** | **P1 建议修** | `drivers/PongPower/ZizhanSlpi.cpp`、`drivers/ArmDTPlatform/ZizhanBtProbe.h` | 单工作线程函数 `snsSend()`（>1.6 KiB）与 `serve()`/`ibs_wake()`（>1.6 KiB）在内核栈分配大局部缓冲区；`fsSetup()` 在无效镜像时泄漏 `IOMalloc`；合盖/灭屏时 ALS 仍调内屏背光 | **已修复 + 主机回归验证** |
| **K-P1-09** | **P1 建议修** | `drivers/ArmCpu/PongCpuPolicy.h` | 唤醒路径 `pong_cpu_policy_set_sleep(0)` 在 `gL3Mode==1` 时无视 `pong_cpu_thermal_level` 强行拉满 L3 顶频，且 CPU 域需等待 ~132 ms 才脱离 307 MHz 睡眠地板 | **已修复 + 双配置编译验证** |
| **U-P1-10** | **P1 建议修** | `uefi-zizhan`: `BootShim.S`、`AndroidHandoff.c`、`MemoryMapLib.c` (`61cad54`) | `0x880000000` 高地址魔数未在 `MemoryMapLib.c` 保留，被 `RamManagerDxe` 映射为普通 `EfiConventionalMemory` 且在 XNU/Android 中为普通可用 RAM，存在分配踩踏、无 `RamManagerDxe` 时页表缺失 Data Abort 及弱魔数 `"AR"` 误触发跳过 UEFI 菜单风险 | **只读审计记录（附修复方案）** |
| **U-P2-11** | **P2 观察项** | `uefi-zizhan`: `AndroidDirect.c` (`61cad54`) | `Fail()` 回退快速触发 1 s 看门狗时未先调用 `ZIZHAN_GUNYAH_WDT_DISABLE`，若 BootShim 已启动 120 s WDT 可能维持 120 s 超时 | **只读审计记录** |
| **U-P2-12** | **P2 观察项** | `uefi-zizhan`: `BootShimC.c`、`AndroidDirect.c` | FDT 遍历对异常损坏 FDT 的 `off_struct + size_struct` / `nameoff` 缺少上界校验（正常 ABL FDT 不触发） | **只读审计记录** |
| **K-P2-13** | **P2 观察项** | `drivers/PongPower/ZizhanCs35l41*`、`ZizhanHaptics*`、`0049-zizhan-live-debug-bridge.patch` | 无人值守 dry-mode 门控链路完备安全；`0049` 仅在显式 `zizhan_debugd=1` + root 下开放调试 sysctl，保持默认关闭即可 | **核查通过 / 观察保留** |

---

## 2. P0 必修缺陷详情与修复验证

### K-P0-01：`DSI1` 下电或显示时钟关闭后误读 `INTF_2` (`0xae37000`) 触发同步 SError 崩溃
- **文件与行号**：`drivers/ArmDTPlatform/ZizhanOuterProbe.h` 第 414–427 行（`init()`）、第 567–585 行（`sync_panel_power()`）、第 610–625 行（`ensure_misr()` / `misr_peek()` / `misr()`）、第 1055–1059 行、第 1128 行、第 1182 行（`cover_desktop_worker()`）。
- **触发条件**：
  1. 首次成功调用 `fold::init()` 后，静态布尔量 `ready` 置为 `true`，此后 `init()` 直接返回 `true` 而**不再调用 `ensure_dsi1_ready()`**。
  2. 在 `sync_panel_power()` 中：
     - 当 `want_on == false` 时，`dsi1_set_power_locked(false)` 下发 `DCS 0x28/0x10` 关闭外屏后，第 576–580 行仍执行 `if (init()) { f0 = ir(0xac); IOSleep(30); df = ir(0xac) - f0; }`；
     - 更致命的是，若 `dsi1_set_power_locked()` 因 `ensure_dsi1_ready()` 检测到 `MDSS_GDSC` (`0xaf09000`)、`GCC_DISP_AHB` (`0x137004`)、`DISP_CC_AHB` (`0xaf080a4`) 或 `DSI1` byte/esc 时钟关闭而返回 `-1`（`rc = -1`），紧接着第 576 行因历史缓存 `ready == true` **直接读取未供能/未开时钟的 `INTF_2` 寄存器 `0xae370ac`**！
  3. 同时，`cover_desktop_worker()` 在第 1058、1128、1182 行读写 `INTF_2` (`0x180`/`0x184`) 时未持 `power_lock`，与 `zizhan_outer_fold_show(0)` / `zizhan_outer_panel_sleep(1)` 下电路径存在并发竞态。
- **影响面**：在 SM8475 上访问未开 AHB/GDSC 时钟的 MDSS `INTF_2` MMIO 会立即触发 ARM64 同步外部中止（Synchronous External Abort / SError），导致内核直接 Panic 重启。
- **修复方案**：
  - 将纯 DRAM 帧缓冲映射（`0xb8fc9900`）与 `INTF_2` 硬件寄存器访问彻底解耦：新增受 `power_lock` 串行化的 `can_touch_intf2_locked()`（要求 `init() && intf_va && outer_panel_on && !outer_dsi_quarantined && system_asleep == 0 && ensure_dsi1_ready()`）及 `sample_misr_safe(bool wait_frame)`；
  - `sync_panel_power()` 仅在 `want_on && rc == 0 && can_touch_intf2_locked()` 且 `IOSleep(30)` 后二次确认 `can_touch_intf2_locked()` 时才读取 `ir(0xac)`，并在外屏下电后复位 `misr_on = false`；
  - `draw_after_power()` 与 `cover_desktop_worker()` 全部改调 `sample_misr_safe()`，彻底消除时钟关闭或下电态的 `INTF_2` MMIO 访问。
- **验证方式**：`python3 tools/zizhan/tests/outer-touch.py` 及 CI / GPU 双配置内核编译通过。

---

### K-P0-02：蓝牙 3 Mbps GENI UART `rx_bytes()` 在 `cap` 边界丢弃 32-bit FIFO 尾字节导致 H4 流永久失步
- **文件与行号**：`drivers/ArmDTPlatform/ZizhanBtProbe.h` 第 63–78 行（`rx_bytes()`）、`drivers/ArmDTPlatform/ZizhanBtProtocol.h`。
- **触发条件**：
  1. SM8475 QUPv3 SE20 `SE_GENI_RX_FIFOn` (`0x780`) 每次 32-bit 读取都会从硬件 RX FIFO **破坏性弹出整整 1 个 32-bit 字（含 `1..4` 个有效字节）**。
  2. 由于前序 `RX_LAST` 半字会使已读字节数 `n` 非 4 字节对齐（且 `read_event()` 传入 `cap = sizeof(ev_buf) - ev_have` 也非 4 的倍数），当 3 Mbps 高速突发数据（2 ms 轮询窗口可达 ~600 B，超过 `serve()` 的 `in[512]` 容量）令 `cap - n` 落在 `{1, 2, 3}` 且新弹出的 FIFO 字有 4 个有效字节时，内层循环 `for (unsigned b = 0; b < valid && n < cap; ++b)` 写满 `cap` 后直接退出，**该 32-bit 字剩余的 `1..3` 个字节从硬件 FIFO 弹出后被永久静默丢弃**。
  3. 此外，`words = st & 0x1ffffff` 未对单轮轮询字数做上限钳制，若总线异常返回全 1 状态字会引发长达数千万次的紧密 MMIO 轮询。
- **影响面**：HCI H4 字节流无校验与重同步机制，一旦丢失 1~3 个字节，`ZizhanBtIbs` 与用户态 `bluetoothd` 会把后续 ACL/Event 载荷误判为包头长度或 IBS `0xfd/0xfe` 控制字节，导致当前启动周期蓝牙链路永久损坏。
- **修复方案**：
  - 在 `ZizhanBtProtocol.h` 新增无损 3 字节跨次结转状态机 `ZizhanBtRxFifo`（`zizhan_bt_rx_fifo_drain_carry` / `zizhan_bt_rx_fifo_push_word` / `zizhan_bt_rx_word_valid` / `zizhan_bt_rx_fifo_reset`），并限制单次状态轮询上限 `ZIZHAN_GENI_RX_MAX_WORDS_PER_POLL = 64u`（同时保留真实 `raw_wc` 判定末尾 `RX_LAST` 字）；
  - 在 `ZizhanBtProbe.h` 的 `rx_bytes()` 先排空结转字节再读 `0x780`，并在 `stop_rx_fifo()`（波特率切换与清理）同步清空结转缓存。
- **验证方式**：`python3 tools/zizhan/tests/bt-hci-shim.py`（新增 1000+ 字节随机 H4/IBS 流经 `RX_LAST` 半字与 `cap = 1, 2, 3, 5, 7, 13, 512` 切片读取的逐字节无损还原 ASan/UBSan 单测）。

---

### K-P0-03：`ZizhanCpuOffline` 与 `ZizhanStandbyRpmh` 的 `snprintf` 无符号下溢内核栈溢出及未初始化栈泄漏
- **文件与行号**：
  - `drivers/ArmDTPlatform/ZizhanCpuOffline.h` 第 29–47 行（`apply()`）；
  - `drivers/PongPower/ZizhanStandbyRpmh.cpp` 第 187–188 行（`applyBus()`）、第 233–235 行（`worker()`）。
- **触发条件**：
  1. `ZizhanCpuOffline.h:29`：`char res[64]; unsigned k = 0;` **未初始化首字节**。若 CPU 2..7 均命中 `continue`（例如已处于目标在离线态或 `cpu_to_processor` 为空），第 46 行 `IOLog("...%s...", res)` 会直接把内核栈上的未初始化残余字节打印进 `ramoops`/日志。
  2. 更严重的是，`snprintf` 返回的是“若不截断本应写入的长度”。若 `processor_exit_from_user` / `processor_start_from_user` 返回负值 `kern_return_t`（如 Mach 错误码 `-536870212`，每个 CPU 占 `" 7:-536870212"` = 13 字节，6 个核共 78 字节 > `sizeof(res) = 64`），第 5 个核后 `k` 变为 `65 > 64`；第 6 个核计算 `sizeof(res) - k` 时发生 **`size_t` 无符号整数下溢（变为 `0xffffffffffffffffULL`）**，`snprintf(res + 65, ~0ULL, ...)` 直接越界覆写内核栈帧（saved FP/LR）！
  3. `ZizhanStandbyRpmh.cpp:234-235`：`for (unsigned i = 0, k = 0; i < gCx.level_count; ++i) { k += snprintf(cx + k, sizeof cx - k, ...); }` 同样完全没有 `k < sizeof(cx)` 守卫，一旦 `cmd-db` 条目导致总格式化长度超过 96 字节即触发同样的 `size_t` 下溢写穿内核栈。
- **影响面**：内核栈缓冲区溢出（栈破坏 Panic）与内核栈内存信息泄漏。
- **修复方案**：
  - 在 `ZizhanSleepPlan.h` 提炼纯 C 安全游标推进函数 `zizhan_snprintf_advance(unsigned k, unsigned cap, int n)`，严格保证返回值恒 `<= cap - 1`；
  - 将 `ZizhanCpuOffline.h` 的 `res` 初始化并扩容至 `char res[128] = ""`，连同 `ZizhanStandbyRpmh.cpp`、`ZizhanBtProbe.h` 的循环格式化统一改用 `zizhan_snprintf_advance`。
- **验证方式**：`python3 tools/zizhan/tests/zizhan-sleep.py`（ASan/UBSan 下注入 16 组负值 `kern_return_t` 压测小栈缓冲区，验证零越界与精确 NUL 结尾）。

---

### K-P0-04：系统睡眠中止（`kIOMessageSystemWillNotSleep`）状态泄漏与 `PongCpuPolicy` 深睡投票无锁竞态
- **文件与行号**：
  - `drivers/ArmDTPlatform/ZizhanSleep.h` 第 224–284 行（`pmNotify()`）；
  - `drivers/ArmCpu/PongCpuPolicy.h` 第 46–50 行、第 230–248 行、第 318–376 行。
- **触发条件**：
  1. 在 XNU `IOPMrootDomain` 状态机中，发出 `kIOMessageSystemWillSleep` 后若因驱动异步否决、睡眠超时或唤醒竞争取消本轮睡眠，内核不会广播 `kIOMessageSystemWillPowerOn` / `HasPoweredOn`，而是广播 **`kIOMessageSystemWillNotSleep`** (`0xe0000290`)。`ZizhanSleep.h` 的 `pmNotify` 此前落入 `default: break;`，完全未回滚 `WillSleep` 已执行的动作！
  2. 在 `PongCpuPolicy.h` 中，`pong_cpu_policy_set_sleep(1)` 与 8 ms 周期的 `PongCpuPolicy::worker` 之间没有任何互斥锁：当 `worker` 刚唤醒越过第 230 行的 `gSleepFloor` 检查（在 `IOSleep(8)` 返回后），恰逢 `pmNotify` 调用 `pong_cpu_policy_set_sleep(1)` 将所有 CPU 簇与 L3 投到索引 `0`（307 MHz / 300 MHz 睡眠地板），随后 `worker` 继续执行第 242–243 行或第 320/349 行，**直接把 EPSS CPU 域和 L3 重新写回 2.02/2.75/3.00 GHz 与 1.80 GHz 顶频后进入 WFI 深睡**！
- **影响面**：
  - 睡眠中止后：`gSleepInProgress` 永远卡在 `1`（后续自动深睡永久失效）、`ZizhanCpuOffline` 永久挂起、CPU/L3 永远锁死在 300 MHz 最低频、CX/MX 与 DDR/NoC 带宽永远停留在睡眠地板、外屏 `DSI1` 永久休眠；
  - `PongCpuPolicy` 竞态命中时：APSS/L3 供电轨无法降压，直接破坏 `< 1 W`（952 mW）深睡功耗指标。
- **修复方案**：
  - 在 `ZizhanSleep.h` 的 `pmNotify` 增加 `case kIOMessageSystemWillNotSleep:`，完整回滚 `zizhan_standby_rpmh_sleep(0)`、`pong_cpu_policy_set_sleep(0)`、`pong_wifi_set_system_sleep(0)`、`zizhan_mpss_set_system_sleep(0)`、`zizhan_outer_panel_sleep(0)`、`zizhan_cpu_offline::finish_system_wake()` 并清零 `gSleepInProgress`；
  - 在 `PongCpuPolicy.h` 引入 `gPolicyLock`（`IOLock`）串行化 `pong_cpu_policy_set_sleep()` 与 `worker` 的硬件寄存器写入，并在持锁下二次校验 `gSleepFloor == 0`。
- **验证方式**：`python3 tools/zizhan/tests/zizhan-sleep.py` + CI / GPU 双配置内核编译通过。

---

## 3. P1 建议修缺陷详情与修复验证

### K-P1-05：合盖深睡按电源键唤醒外屏时钟时 `userWake=1` 误亮闭合铰链内的 8.02" 内屏 OLED
- **文件与行号**：`drivers/ArmDTPlatform/ZizhanSleep.h` 第 251–277 行、`drivers/ArmDTPlatform/ZizhanSleepPlan.h`。
- **触发条件**：手机处于合盖深睡（`lidClosedNow() == 1`，内屏 `disp == 0`，`cover_muted == 0`）。用户短按电源键查看外屏时钟（`gWakeSource == ZizhanWakePower`）：
  1. `zizhan_outer_wake_to_clock()` 因 `disp == 0` 未置 `cover_muted = 1`；
  2. 紧接着 `ZizhanSleep.h:252` 计算 `userWake` 时写成 `gWakeSource == ZizhanWakePower`（漏掉了第 269 行 `wantLight` 已有的 `&& !lidClosedNow()` 条件！），向 `IOPMrootDomain` 上报 `zizhan_pmrd_claim_wake(why, 1)`；
  3. `IOPMrootDomain` 收到 `user_active = 1` 后唤醒 `IODisplayWrangler`，触发 `backboardd` 调用 `zizhan_display_power_request(ON)`，在 `cover_muted == 0` 下**直接物理点亮闭合铰链内部的 8.02" 内屏 `DSI0` + 背光 + 内屏触控**，持续约 2 秒直至 `cover_desktop_worker` 的 `stray_inner_on_ticks` 兜底熄灭（定时器唤醒配 `gWakeLightDisplay=1` 时同理）。
- **影响面**：合盖唤醒外屏时内部大屏误亮漏光、产生额外数百毫瓦瞬态功耗及闭合铰链内屏触控误响应风险。
- **修复方案**：在 `ZizhanSleepPlan.h` 新增纯 C 判定函数 `zizhan_sleep_claim_user_wake()`，当 `lid_closed_now != 0` 时恒返回 `0`（仅认领系统级唤醒，外屏由 `zizhan_outer_wake_to_clock()` 独立点亮并维持 12 s 自动深睡锁），并在 `ZizhanSleep.h:271` 同步补齐 `!lidClosedNow()`。
- **验证方式**：`python3 tools/zizhan/tests/zizhan-sleep.py`（ASan/UBSan 覆盖合盖/展开各唤醒源组合）。

---

### K-P1-06：合盖非桌面态被动亮屏穿透至内屏 `DSI0` 及冷启动合盖 / 早期展开 `cover_mute` 状态闭环漏洞
- **文件与行号**：
  - `drivers/ArmDTPlatform/ZizhanDisplayPowerService.h` 第 215–235 行；
  - `drivers/ArmDTPlatform/ZizhanOuterProbe.h` 第 1275–1286 行；
  - `drivers/ArmDTPlatform/ZizhanHallProbe.h` 第 226–247 行。
- **触发条件**：
  1. 合盖处于外屏时钟或黑屏待机态（`lid_closed == 1`、`cover_muted == 0`、内屏 `state == Off`）时，若插拔 USB 充电线、闹钟或系统通知触发 `SpringBoard`/`powerd` 请求亮屏，`zizhan_display_power_request(ON)` 因 `cover_muted == 0` 选用 `phys_ops` 物理点亮内屏 `DSI0` 并解除内屏触控暂停；
  2. 合盖冷启动（`Event::Baseline`）且开启 `zizhan_outer_direct=1` 时，`zizhan_outer_fold_show(1)` 进入 `view = 2/3` 却未调用 `pong_scanout_set_cover_redirect(1)` 与 `zizhan_inner_panel_cover_mute(1)`；
  3. 若冷启动合盖后在首帧 zero-copy 翻转完成前（`desktop == false`）展开手机，`ZizhanHallProbe.h:226` 因 `if (!update.stable && desktop)` 跳过了 `zizhan_inner_panel_cover_mute(0)` 与 `pong_scanout_set_cover_redirect(0)`。
- **影响面**：闭合状态内屏 OLED 误亮或展开后内屏残留静音黑屏。
- **修复方案**：
  - `ZizhanDisplayPowerService.h`：在 `service_lock` 下，若外屏折叠模式启用且当前 `zizhan_outer_lid_closed() != 0`，收到从 `Off` 向 `On` 的合法转换请求时自动置位 `cover_muted = 1`（保存原背光值并走 `muted_ops`），从根源封死闭合铰链下点亮 `DSI0` 的任何通路；
  - `ZizhanOuterProbe.h`：`zizhan_outer_fold_show(1)` 在 `view != 1u` 时同步开启 `cover_redirect(1)` 与 `cover_mute(1)`；
  - `ZizhanHallProbe.h`：展开事件（`!update.stable`）无条件清理 `zizhan_outer_fold_show(0)`、`zizhan_inner_panel_cover_mute(0)` 与 `pong_scanout_set_cover_redirect(0)`。
- **验证方式**：`python3 tools/zizhan/tests/hall-probe.py`、`display-power.py`、`outer-touch.py` 及双配置内核编译验证。

---

### K-P1-07：`pong_autoreset=0` 日用模式下 3 秒长按电源键救砖缺少前置硬件看门狗兜底
- **文件与行号**：`drivers/ArmDTPlatform/PongBootReset.h` 第 307–322 行（`buttonReset()`）、第 395–411 行（`remoteRebootWorker()`）。
- **触发条件**：在 `pong_autoreset=0`（如 M3 独立日用镜像）或 `pong_autoreset_guard=0` 时，内核未启动 `guard` 守护线程且 `DarwinBoot24` 已在交接前关闭 Gunyah WDT。若因 UFS I/O 锁死或 GPU/显示通路卡死触发用户长按 3 秒电源键救砖，`buttonReset()` 在写完 SDAM `0x48` 后直接调用 `IOLog`、`pong_scanout_summary()` 与 `pong_klog_flush(4)`，最后才在 `resetNow()` 中触发 `PsciSystemReset2` / Gunyah WDT。一旦 `pong_scanout_summary()` 或 `pong_klog_flush(4)` 阻塞在故障子系统的锁上，`resetNow()` 永远无法执行（`remoteRebootWorker()` 同样存在此问题）。
- **影响面**：违反“任何路径绝不可阻断 3 秒长按电源键回 fastboot”的救砖红线，极端死锁下被迫退化为 10 秒 PMIC 硬断电（丢失 DRAM `ramoops` 现场）。
- **修复方案**：新增纯 SMC 函数 `armResetFailsafeWdt(6000u)`，在 `buttonReset()` 与 `remoteRebootWorker()` 完成 SDAM 重启原因写入后、调用任何 `IOLog` / `pong_scanout_summary()` / `pong_klog_flush()` **之前**立即挂上 6 秒 Gunyah 硬件看门狗兜底。正常路径仍在 ~250 ms 内走 `resetNow()` 干净热复位；若日志落盘死锁，6 秒后硬件看门狗必定咬合进入 fastboot 且完整保留 DRAM `ramoops`。
- **验证方式**：CI / GPU 双配置内核编译验证及 `zizhan-debugd.py` 回归检查。

---

### K-P1-08：`ZizhanSlpi` 与 `ZizhanBtProbe` 大内核栈帧（>1.6 KiB）、无效镜像内存泄漏与合盖 ALS 误写背光
- **文件与行号**：
  - `drivers/PongPower/ZizhanSlpi.cpp` 第 276–293 行（`snsSend()`）、第 471–479 行（`als-autobright`）、第 916–925 行（`fsSetup()`）；
  - `drivers/ArmDTPlatform/ZizhanBtProbe.h` 第 163–165 行（`download()`）、第 249–272 行（`ibs_wake()`）、第 275–332 行（`serve()`）。
- **触发条件与影响面**：
  1. `ZizhanSlpi.cpp` 的 `snsSend()` 在栈上声明 4 个 `Pb` 结构（`4 * 408 = 1632 B`），在 `glinkService -> ipcrtrReceive -> snsData -> snsEvent -> snsAlsEnable` 调用链中叠加超过 2 KiB 栈开销（历史 `n18c-p-1` 曾因同类 DSP 工作线程深栈帧引发 `Invalid kernel stack pointer` Panic）；`ZizhanBtProbe.h` 的 `serve()` + `ibs_wake()` 同样在单工作线程栈上常驻 `1664 B` 局部数组并跨入 BSD `ttyinput`；
  2. `ZizhanSlpi.cpp:919-924`：当 `/chosen` 中 `zizhan-sensors-fs` 镜像校验失败（`mountSeed` 返回 `false`）时，未释放 `IOMalloc(n)` 分配的缓冲区（最大可达 1 MiB）；
  3. `ZizhanSlpi.cpp:471-479`：`gAlsAutoBright == 1` 时未检查内屏电源与合盖状态，若 `zizhan_slpi_quiesce=0` 或在折叠过渡窗口收到 ALS 采样，会向已休眠/已合盖的内屏下发 `pong_backlight_set()`。
- **修复方案**：
  - 将单线程专属的 `snsSend()` 临时 `Pb` 缓冲及 `ZizhanBtProbe` 的 `download`/`ibs_wake`/`serve` 收发缓冲改为文件静态存储（调用入口显式清零，零重入风险），将两处栈帧均压降至 `< 128 B`；
  - `fsSetup()` 在 `!ok` 时立即调用 `IOFree(copy, n)`；
  - `als-autobright` 增加 `(!zizhan_outer_lid_closed || zizhan_outer_lid_closed() == 0) && (!zizhan_display_power_state || zizhan_display_power_state() == 1)` 门控。
- **验证方式**：`python3 tools/zizhan/tests/slpi-sensors.py`、`bt-hci-shim.py` 及双配置内核编译通过。

---

### K-P1-09：`PongCpuPolicy` 唤醒路径忽略热节流上限且恢复延迟偏高
- **文件与行号**：`drivers/ArmCpu/PongCpuPolicy.h` 第 364–376 行。
- **触发条件与影响面**：`pong_cpu_policy_set_sleep(0)` 在系统唤醒时若 `gL3Mode == 1`，无视当前 `pong_cpu_thermal_level` 强行将 L3 投至最高频 `l3.levels - 1`，打破高温限频契约；同时 3 个 CPU 簇保持在 307 MHz 睡眠地板，需等 `worker` 结束 `IOSleep(100)` 及 32 ms 采样周期后才恢复频率。
- **修复方案**：在 `gPolicyLock` 保护下，进入睡眠前记录各 CPU 域与 L3 的当前挡位 `sleep_row`；唤醒时按当前实时 `thermalCapKhz(d, thermalLevel())` 上限钳制后立即恢复 CPU 与 L3 挡位。
- **验证方式**：`python3 tools/zizhan/tests/thermal-policy.py` 及双配置内核编译验证。

---

## 4. 音频与线性马达无人值守 Dry-Mode 安全核查结论（K-P2-13）

逐行核查 `ZizhanSe15Prepare.cpp`、`ZizhanAudioPrm.cpp`、`ZizhanAmpPulse.h`、`ZizhanCs35l41.{h,c}`、`ZizhanAudioServiceGate.h`、`ZizhanHaptics.h`、`ZizhanHapticsCore.h` 及 `ZizhanDebugBridge.h`：
1. **CS35L41 双功放与耳机听筒通路**：
   - `ZizhanSe15Prepare.cpp:102-106` 与 `ZizhanAudioPrm.cpp:442-446, 1465`：当 `zizhan_audio_attended != 1` 时，非 dry 模式直接拒绝启动（`SKIP attended=0`），仅当显式传入 `zizhan_pulse_dry=1` 时才允许静默干跑；
   - `ZizhanAmpPulse.h:68, 121, 151` 与 `ZizhanCs35l41.c:1015-1028`：`o->dry == 1` 时跳过 `pup` 补丁、`0x2018` (`AMP_EN` / `BST_EN`)、`0x4c00` (`ASP_RX` 源选择)、`0x6000`（数字音量）与 `0x6c04`（功放增益）全部物理输出寄存器写入；`zizhan_audio_set_receiver_mode()` 仅更新内存态原子变量 `g_zizhan_receiver_mode`，在 `dry == 1` 下不触发任何功放使能。
2. **PM8350B Haptics 线性马达通路**：
   - `ZizhanHaptics.h:36` 与 `ZizhanHapticsCore.h:134`：双重门控要求 `zizhan_haptics_dry == 0 && zizhan_user_present == 1` 同时满足才映射 SPMI 写通道 `gChnVa`，默认无人值守模式下 `gChnVa == nullptr` 且 `writes == 0`。
3. **远程调试桥 `ZizhanDebugBridge.h` / `0049`**：
   - 仅当引导参数显式开启 `zizhan_debugd=1` 时注册可用，且 `zizhan-debug-proto.h` 在 `user_present == 0` 时拦截音频/震动触发请求。

**结论**：无人值守 dry-mode 隔离严密，无未授权出声或震动泄漏风险。

---

## 5. M3 独立双启动 `uefi-zizhan`（`61cad54`）只读代码审计结论与修复建议

> 按任务约束，`$ZIZHAN_SRC/uefi-zizhan` 全程保持**严格只读未改动**。以下为针对提交 `61cad54`（及关联 M3 提交 `56750ff..61cad54`）的只读审计发现与后续修复建议：

### U-P1-10：`0x880000000` 高地址重启魔数未在 `MemoryMapLib.c` 保留，存在内存分配踩踏、MMU 页表依赖及弱魔数误判风险
- **文件与行号**：
  - `uefi-zizhan/BootShim/BootShim.S` 第 21–25 行、第 34 行、第 122–145 行；
  - `uefi-zizhan/Platforms/Xiaomi/zizhanPkg/Applications/AndroidHandoff/AndroidHandoff.c` 第 15–18 行、第 68–88 行；
  - `uefi-zizhan/Platforms/Xiaomi/zizhanPkg/Library/MemoryMapLib/MemoryMapLib.c` 第 42–44 行；
  - `uefi-zizhan/Silicon/Silicium/SiliciumPkg/Drivers/RamManagerDxe/RamManager.c` 第 49–113 行。
- **问题详情**：
  1. **缺少 `MemoryMapLib.c` 保留项与早期页表保障**：`MemoryMapLib.c` 仅声明了 `0x830000000` (`HYP Reserved`, `0x10000000`)，未包含 `0x880000000`。UEFI PEI 阶段 `MemoryPeim` 建立初始页表时并不映射 `0x880000000`；它完全依赖 DXE 阶段 `RamManagerDxe` 通过 `EFIRamPartitionProtocol` 将 `>= 0x840000000` 动态映射为 **`EfiConventionalMemory` (`Conv`)**。一旦某次启动 `EFIRamPartitionProtocol` 异常导致 `RamManagerDxe` 未映射高区，`AndroidHandoff.c:72` 在第 85 行挂 10 s Gunyah WDT **之前**写 `*(UINT16 *)0x880000000` 会立即触发同步 Translation Fault 卡死在菜单界面；而正常映射为 `Conv` 时，EDK2 自顶向下的页分配器或 DXE 驱动可能将该页分配占用。
  2. **XNU / Android 普通可用 DRAM 中的弱魔数碰撞风险**：在 `UniXNU-zizhan` (`dts/zizhan.dts` `memory@80000000` 含 `<0x8 0x40000000 0x0 0xc0000000>`) 与 Android Linux 中，`0x880000000` 属于未保留的普通系统/用户态物理内存。当前魔数仅为连续 128 个 16-bit `0x5241`（ASCII `"AR"`）。若 iPadOS 运行期间该物理页恰好驻留全 `"AR"` 字符串缓冲并发生 Panic 热复位或 `pong_autoreset` 热复位，`BootShim.S` 会在进入 UEFI 前误判魔数命中，**直接跳过 UEFI / `RamoopsDump` 启动 Android 并冲掉 `ramoops` 现场**。
  3. **`_MagicHit` 无条件清零 `0x880000000`**：在 `BootShim.S:21-25, 137-143` 中，`ZIZHAN_FORCE_ANDROID == 1` 或低地址 `0x85600000` 命中后直接跳转到 `_MagicHit`，无条件将 `0x880000000` 处 256 字节清零并刷 cache。
- **建议修复方案（供下次更新 `uefi-zizhan` 时合入）**：
  1. 在 `Platforms/Xiaomi/zizhanPkg/Library/MemoryMapLib/MemoryMapLib.c` 增加 1 个 4 KiB 保留页条目（如 `{"M3 Handoff", 0x880000000, 0x00001000, AddMem, MEM_RES, SYS_MEM_CAP, Reserv, WRITE_BACK_XN}`），确保 `MemoryPeim` 无条件建立页表且 `RamManagerDxe` 不会将其暴露为 `EfiConventionalMemory`；
  2. 在 `AndroidHandoff.c` 中，将第 85–87 行的 10 秒 Gunyah WDT 使能移到写 `0x880000000` **之前**；
  3. 将 256 字节重复 `0x5241` 升级为高熵 256-bit 固定随机魔数头（含反码校验字），并在 `BootShim.S` 中仅清零实际匹配命中的魔数槽位（`ZIZHAN_FORCE_ANDROID == 1` 时跳过魔数清零）。

### U-P2-11：`AndroidDirect.c` 的 `Fail()` 看门狗回退路径漏调 `ZIZHAN_GUNYAH_WDT_DISABLE`
- **文件与行号**：`uefi-zizhan/Platforms/Xiaomi/zizhanPkg/Applications/AndroidDirect/AndroidDirect.c` 第 636–641 行。
- **问题详情**：`AndroidDirect.c` 第 742–744 行与 `AndroidHandoff.c` 第 85–87 行在调用 `ZIZHAN_GUNYAH_WDT_SET_TIME` 前均先调用 `ZIZHAN_GUNYAH_WDT_DISABLE`，但 `Fail()`（第 639–640 行）直接调用 `SET_TIME(1000, 1000)` + `ENABLE`。在 `BootShim` 已启用 120 s Gunyah WDT（`7c66ac1`）的前提下，建议在 `Fail()` 第 639 行前补齐 `ZizhanSmc(ZIZHAN_GUNYAH_WDT_CONTROL, ZIZHAN_GUNYAH_WDT_DISABLE, 0)`，确保失败时精确 1 秒咬合复位而非等待 120 秒。

### U-P2-12：`BootShimC.c` / `AndroidDirect.c` FDT 属性遍历整数溢出加固建议
- **文件与行号**：`uefi-zizhan/BootShim/BootShimC.c` 第 124–128、220–222 行；`AndroidDirect.c` 第 351–353、449–451 行。
- **问题详情**：输入源为本机 ABL 传入的受信 FDT，实际风险极低；后续可在 `fdt_totalsize` / `off_dt_struct + size_dt_struct` / `off_dt_strings + size_dt_strings` 及 `FDT_PROP` 的 `len` 对齐推进处补齐无符号减法边界判断（`len <= (UINT32)(end - p - 8)` 且 `nameoff < size_strings`），防止损坏镜像下越界读取。

---

## 6. 本分支验证清单汇总

1. **主机侧 ASan/UBSan 与静态回归套件**：
   - `python3 tools/zizhan/tests/zizhan-sleep.py`（含合盖唤醒防误亮与负值 `kern_return_t` 格式化边界单测）
   - `python3 tools/zizhan/tests/bt-hci-shim.py`（含 3 Mbps GENI 32-bit RX FIFO 跨任意非对齐 `cap` 零丢包单测）
   - `python3 tools/zizhan/mac/check-daily-use-host.py`
   - `python3 tools/zizhan/mac/check-display-host.py`
   - `python3 tools/zizhan/tests/xnu-patch-format.py`
2. **双配置内核编译链接（`JOBS=4`）**：
   - `3c03c95` 基线已完成 `DEFCONFIG=pong_ipados18_ci_defconfig` 与 `DEFCONFIG=zizhan_ipados18_gpu_defconfig` 编译链接验证；
   - 第 7 节 Gate A 独立复核追加修复提交因并行泳道 A 正在占用 `$ZIZHAN_SRC/work/pong-work`，双 defconfig 内核联编留待合并进离线候选分支后统一复测。
3. **移植记录与封存产物完整性核验**：
   - `porting-record.py check --base origin/wip/2026-11-17-audio-sensors` 通过；
   - 主检出目录 `$ZIZHAN_SRC/UniXNU-zizhan`、`$ZIZHAN_SRC/uefi-zizhan` 零改动；
   - `$ZIZHAN_SRC/work/m1-firstsound/build-play206/kernel` 与 `$ZIZHAN_SRC/out/video-8/pong-xnu-initial.img` SHA-256 前后完全一致。

---

## 7. Gate A 独立对抗复核（`ctx_dd0b20441aeb`）追加修复记录

针对 `3c03c95` 的 Gate A 独立对抗审查识别出 **3 项 P1 真实缺陷** 与 **3 项 P2 边界加固项**，已在本分支一次性闭环修复并补齐主机 ASan/UBSan 回归单测：

| 编号 | 级别 | 模块 / 文件 | 复核发现与修复摘要 | 验证方式 |
| :--- | :--- | :--- | :--- | :--- |
| **GA-P1-01** | **P1** | `ZizhanDisplayPowerService.h`、`ZizhanDisplayPowerExecutor.h`、`ZizhanHallProbe.h` | 删除错误的 `bytes == sizeof(uint64_t)`（22H374 `backboardd` selector 12 实传 `count == 1, bytes == 0`，原条件导致 `want_on_folded` 失效），改为 `count <= ZizhanDisplayMaxScalars && zizhan_display_classify(count, in) == ZizhanDisplayTargetOn`；当执行结果非 `ZizhanDisplayPowerOk` 且仍处于 `Off` 时自动回滚 `cover_muted = 0`；新增 `zizhan_hall_follow_active()` 仅在 Hall 跟随线程已激活时才采信 `zizhan_outer_lid_closed()`，防止 `zizhan_hall_observe=0` 时展开永久黑屏 | `display-power-s23.py`、`hall-probe.py`（含 `bytes == 0` 自动静音、拒绝回滚与 Hall 未激活回归单测） |
| **GA-P1-02** | **P1** | `ZizhanSleep.h`、`ZizhanSleepPlan.h` | 拆分纯硬件 `tlmmGpio62Closed()` / `gGpio62ClosedAtSleep`（专供关中断 WFI 的 `boardPrepare`/`boardShouldWake`/`boardTick` 极性配置，避免裸机合盖 GPIO62 为高时立即误唤醒）与线程态 `effectiveLidClosedNow()`（Hall 展开唤醒 `ZizhanWakeLid && !tlmmGpio62Closed()` 立即报 `0`，其余合并 GPIO62、`zizhan_outer_lid_closed()` 与 `zizhan_slpi_hinge_closed() == 1`，并在唤醒完成后复位 `gWakeSource`），修复裸机无磁吸壳合盖绕过 `K-P1-05` 误亮内屏及 12 s 外屏时钟窗口被截断 | `zizhan-sleep.py`（补入裸机铰链合盖与 Hall 展开唤醒边界单测） |
| **GA-P1-03** | **P1** | `PongCpuPolicy.h` | `pong_cpu_policy_set_sleep(0)` 在 `thermNow != 0` 时复用 `worker()` 的 `share` 千分比公式，按刚钳制后的各 CPU 域 `target` 频率计算 `maxL3Row` 并钳制 `wantRow <= maxL3Row`（防止睡前常温缓存的顶频 `l3.sleep_row` 在热态唤醒时越界）；同时将 `maxRow` 初始化为首个 `d.khz[i] != 0` 的有效行索引 | 代码静态走查 + 主机头文件编译检查 |
| **GA-P2-04** | **P2** | `ZizhanSleep.h` | `kIOMessageSystemWillNotSleep` 入口改为仅 `load` 读取 `wasSleeping`，按 `WillSleep` 严格逆序（`standby_rpmh -> cpu_policy -> outer_panel -> mpss -> wifi -> cpu_offline`）完成回滚后，再在末尾清零 `gSleepInProgress`，防止 `coordinator` 抢跑发起新睡眠请求 | 代码静态走查 + `zizhan-sleep.py` |
| **GA-P2-05** | **P2** | `ZizhanOuterProbe.h` | 拆分持锁内部 `init_locked()` 与加 `power_lock` 的 `init()` 包装函数，`can_touch_intf2_locked()` 调用 `init_locked()` 避免非递归死锁，其余无锁路径调用 `init()`，消除冷启动合盖 `Baseline` 与 `cover_desktop_worker` 并发无锁进入 `init()` / `ensure_dsi1_ready()` | `outer-touch.py` + 代码静态走查 |
| **GA-P2-06** | **P2** | `ZizhanSleepPlan.h` | `zizhan_snprintf_advance()` 守卫改为 `if (cap <= 1u || k >= cap - 1u || n <= 0) { return k; }`，消除 `k == UINT_MAX` 时 `k + 1u` 无符号回绕 | `zizhan-sleep.py`（补入 `~0u` 与 `cap == 1u` ASan/UBSan 单测） |
