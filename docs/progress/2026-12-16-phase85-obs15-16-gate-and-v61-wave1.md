# Phase 85 实机与治理记录：P0 阻塞缺陷 `OBS-15`/`OBS-16` 建档、永久「Carbon 全功能交付回归门禁」落盘与 `v61` Wave 1 实机定界

日期：2026-12-16 23:35 – 2026-12-17 00:25（UTC+8）  
基线：`origin/main` `a30f342`（PR #44 合入后），活跃分支 `wip/2026-12-06-fix-cb-cm-wifi`  
安全与静音不变量：**100% 静音**（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、**零 UFS 分区写入**、**零 `drivers/` 改动**（`v61` 内核与双静音镜像冻结）、**机内 OS 窗口 `fix-phase66-audit-v88-64g` 不重刷**、**零 `work/` 删除**、**绝不生成或宣传可交付人工验证的新在场包**。

---

## 一、永久「Carbon 全功能交付回归门禁」与 `OBS-15`/`OBS-16` 建档

2026-12-16 23:33 CST 人工在场体验 `next-fix-1215-v59-cam-attended` 暴露两项 P0 交付阻塞缺陷，维护者明确指示继续无人值守推进并设立永久交付硬门禁：

1. **永久「Carbon 全功能交付回归门禁」（已落盘至 `AGENTS.md`、`STATUS.md`、`HUMAN_CHECKLIST.md`、`DAILY_USE_BACKLOG.md` 及本机工作手册）**：
   - 今后任何面向人工验收/交付的候选版本，必须先由独立的 **Carbon（`gemini-4-carbon`, `thought_level=high`）** 逐项完成全功能交付回归清单并全绿 PASS（涵盖旋转屏幕与传感器方向 `OBS-15`、首次及多次右上角下拉控制中心首屏+方向锁+媒体播放器页 `OBS-16`、Safari/B 站音画、相机/相册、外屏合盖与深睡唤醒、音频/震动不变量、Wi-Fi/蓝牙、多应用驻留与 GPU 窗口、`0/12` 内核红线及逐帧截屏人工目视复核），未通过前严禁交付或邀请人工验证；
   - **优先级与额度**：Carbon 交付回归门禁优先级严格高于普通 1A 疑难攻坚，必须优先为交付回归预留额度；
   - 现有 3 份 `next-fix-1215-v59-{attended,cam-attended,o2-attended}` 已在 `HUMAN_CHECKLIST.md` 全部冻结并标为 **`BLOCKED_BY_OBS15_OBS16（禁止再交付人工验证）`**。
2. **正式建档两项 P0 交付阻塞缺陷（`IN_PROGRESS`）**：
   - **`OBS-15`（旋转屏幕/传感器方向错乱）**：真机物理旋转屏幕时传感器方向错乱、屏幕显示方向不对；
   - **`OBS-16`（首次下拉控制中心首屏空白）**：首次从右上角下拉控制中心，第一页内容完全不显示（空白），但可上下滑动切至媒体播放器页；
   - Carbon 第 10 轮（R10）只读根因与 22H374 DSC 深度剖析已并行启动，结论供 Phase 86 直接落地根治。

---

## 二、满 41 分钟冷静窗恢复 `v61` Wave 1 实机结果（前置 USB-C 复通 PASS + `Maps` `256 MiB` 新边界定案）

### 1. 冷静窗与前置门禁
- 2026-12-16 `23:34:40 CST` 经纯内存 `fastboot boot backup/2026-11-21-m3/boot_b.stock.img` 干净拉回原厂 Android（位于前面板 USB-C `Port-USB-C@5` / `uhubctl 8-3 Port 1`，已由维护者物理重插复位 PHY）；
- 全程 41 分钟冷静窗内零 ADB 命令，仅低频只读 LAN `:8090` 监测；
- 2026-12-17 `00:16:47 CST` 满窗放行：`usbkick.sh remember -> 8-3 1`、`lan-rescue.py --auto-uptime --check-wired-adb preflight-host` 返回 `ok=true`、`wired_adb=1`、`uptime_s=2526 s`（`42.1 min`）、`26.7 °C`、`100%`、`safe_for_fastboot_without_replug=true`、`handoff_consistency 50/50`、`post-replug-orchestrator --preset v61-du176-default --dry-run rc=0`。

### 2. Wave 1：`v61` Tier 2（`d967ccfe`, `wave-phase80-v61-du176-tier2`）实机真判据

| 检查项 | 实机观测结果 | 判定 |
| --- | --- | --- |
| 前置 USB-C Fastboot 附着 | `usb-attach-eb8edce6.json`：`kicks=1`, `dt_to_fastboot_s=52.201 s`, `pre_reset_to_reboot_s=2.997 s`, `dt_post_last_kick_s=0.035 s`, `fastboot boot 2.738 s`（重插后 1/1 复通） | **PASS** |
| `U-04 Tier 2` 内存 | `11 banks / 10,207 MiB` 受管内存 | **PASS** |
| 15 应用驻留 + 5 应用复访 | `15/15` 启动 + `5/5` 复访均 `rc=0` | **PASS** |
| 7 帧截屏逐帧目视复核 | `7/7` 非黑有效 `1080×958`：`00` 任务切换器/Dock、`01-05` 设置、`01-10` **B 站全彩首页（Phase 78 5.5 s 冷启等待根治黑屏闪屏）**、`01-15` IPA 安装器（`102 IPA / 已装 100`）、`02-01` Safari、`02-05`/`03` Photos（`78个项目`） | **PASS** |
| GPU 槽位分配与 BO 池 | `0` 槽位拒绝（最高 `slot 22`）；BO 池 `1536 MiB peak 1113 MiB fell_back=0`；`0` SMMU fault；**`v61` 双 `256 MiB` 生效：`Photos slot 3 256 MiB`、`Maps slot 4 256 MiB`、`bili-universal slot 7 128 MiB`** | **PASS（架构生效）** |
| `klog-doctor --strict` | **`PASS`，`0/12` 零容忍红线**（`klog-tier2-apps15.txt` `2,016,085 B`、`ZC 2432`、VPU-05 `PASS` 1080p H.264 `108.6 fps` / HEVC `195.9 fps`、`DHCP 2436 ms`） | **PASS** |
| 崩溃归因 (`zizhan-crash-triage.py`) | 共 5 条：`3× analyticsd` 非阻断遥测崩溃 + **`Maps[373]` `SIGABRT | VectorKit received null buffer from Metal`**（`PONG ADRENO: client Maps closed slot 4 peak 255 of 256 MiB`, `ran for 59146ms`, `oom=8`）+ **`WidgetRenderer-Default[234]` `SIGSEGV`**（`slot 9 peak 64 of 64 MiB`） | **FAIL（实锤边界）** |
| 加固回程与干净待命 | `return_to_android_from_ios()` `fastboot_stock_boot` **`23.567 s`** 一次回 Android + 1× 干净 `lan-rescue.py reboot` 停放于 cool idle 原厂 Android | **PASS** |

### 3. 严格遵守中止规则与真实定界结论
- **Wave 1 失败硬止损**：`post-replug-orchestrator.py` 按设计中止（`aborted_at=wave1-v61-du176-tier2`, `abort_reason=tier2_verdict_failed`），严格遵守「Wave 1 失败不盲烧 Wave 2」红线，取消 Wave 2（`ef9c7840`）以免无效消耗设备周期；
- **关键新定界（`DU-176` 诚实维持 `IN_PROGRESS`，`DU-334`/`DU-352` 维持 `TODO`）**：连续三代实机阶梯实验（Phase 76 `v59` `64 MiB -> peak 63` → Phase 77 `v60` `128 MiB -> peak 127` → Phase 85 `v61` `256 MiB -> peak 255`）确凿证明，即使 `v61` 成功给并发的 `Photos`（`slot 3`）和 `Maps`（`slot 4`）各分配 `256 MiB`，Apple `Maps` `VectorKit` 3D 瓦片在 15 应用并发回访期间仍会在 ~59 s 内耗尽完整 `256 MiB` IOVA 窗口（复现 Phase 49 `DU-777` 边界）；同时后台 `WidgetRenderer-Default[234]` 亦触顶 `64 MiB` `slot 9`。后续需从 `Maps` 窗口进一步升级（如 `384 MiB` 或 Turnip BO 回收/LRU 压力触发）而非继续微调 `256 MiB`。

---

## 三、本轮采集到的 `OBS-15` 实机传感器线索与 `OBS-16` 状态

1. **`OBS-15`（Wave 1 `klog-tier2-apps15.txt` 一手实机轴向对照证据）**：
   - 平放桌面面朝上时，SLPI 原始输出为 `ZIZHAN_SLPI: sensors accel=575(321,332,9938)`（原始 Android 坐标系 `raw ≈ (+0.033g, +0.034g, +1.013g)`）；
   - 经 `drivers/PongPower/ZizhanSlpi.cpp:473` `rotate_imu_axes(raw, gImuRot, v)` 与 `userland/touch.c:769` 三轴取反后，实际送入 CoreMotion/IOHID 的加速度计事件为 **`Zizhan sensors HID: accel #1000 0.034 -0.033 -1.010 g`**（实证当前 `gImuRot` 对加速度计进行了 `90°` 轴交换/旋转 `v=(-raw_y, +raw_x, +raw_z)` 再由 `touch.c` 三轴取反得 `(+raw_y/g, -raw_x/g, -raw_z/g)`），平放上报 `Zizhan sensors HID: orientation -1 -> 5 sent=1`（FaceUp），陀螺仪静置输出 `Zizhan sensors HID: gyro -0.17 -0.46 0.06 dps`（注意 `touch.c:725` 陀螺仪路径未做三轴取反）。该实机实测轴向对照已交接供 Phase 86 与 Carbon R10 根因结论合流根治。
2. **`OBS-16`（控制中心首次下拉首屏空白）**：
   - 因严格遵守「Wave 1 失败不盲烧 Wave 2」红线，原挂接于 Wave 2 末尾的 `zctl` 右上角首次下拉控制中心截屏探针已随 Wave 2 同步中止（零违章启动），将在 Phase 86 结合 Carbon R10 的 22H374 DSC 根因剖析开展专项实机复现与修复验真。

---

## 四、主机门禁与收尾核查
- 仅改动仓库文档与 `porting.toml`（`drivers/` 与 `userland/` 零改动，冻结 `v61` 镜像 SHA-256 维持 `d967ccfe`/`ef9c7840` 不变）；
- 全量主机回归（`check-display-host.py`、`check-wifi-host.py`、`check-daily-use-host.py`、`repo-hygiene.py`、`porting-record.py check`、隐私零泄露扫描、`post-replug-orchestrator --preset v61-du176-default --dry-run`）全绿通过；
- 手机停放于 cool idle 原厂 Android，零残留设备进程，密封锚点 `UniXNU-zizhan` 维持 `fcabc45`，零 `work/` 删除。
