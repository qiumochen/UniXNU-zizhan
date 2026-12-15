# Phase 79 报告：`v61` Wave 1 连续 `NO_FASTBOOT` 硬止损停放（需物理重插）与 `v61` 默认配置静音镜像离线就绪

日期：2026-12-16（UTC+8）  
基线：`origin/main` `05c0395`（PR #38 合入后）；本阶段严格遵守 100% 静音无人值守红线（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零 UFS 分区写入、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机状态与硬止损边界（严格区分 `DEVICE_VERIFIED` vs `HOST_VERIFIED`，零注水）

| 目标 / 编号 | 级别 | 本阶段实测 / 产出结论 |
| --- | --- | --- |
| **USB 零拔插记录 & 连续 `NO_FASTBOOT` 硬止损** | **`BLOCKED / STOPPED`（累计 `18/22`，确需 1× 前面板 USB-C 物理重插）** | 继 Phase 78 Wave 2（`01:44 CST`）`NO_FASTBOOT` 后，已完成 ABL 自动回退 + `lan-rescue.py --force recover-usb` + **满 `47.85m` 干净闲置 Android 冷静窗**（`uptime_s=2871 s`, `26.6 °C`, `batt_pct=100%`, `usb_state=CONFIGURED`, `preflight-host ok=true`, `wired_adb=1`, `Port-USB-C@6 USB2`）。于 `02:49:32 CST` 发车 Wave 1 仍再次命中 `NO_FASTBOOT`（`usb-attach-4da307a1.json`, `kicks=2`, `seen_fastboot_objects=false`, `pre_reset_to_reboot_s=2.767 s`）。按派单硬止损红线立即停放全部实机波次（零盲重试，取消 Wave 2），经只读 LAN 等待 ABL 于 `03:07:14 CST` 自动回退回原厂 Android 后完成多信号只读 USB 核验留档，明确记录**确需 1× 前面板 USB-C 物理重插**恢复 ABL fastboot 枚举。 |
| **Wave 1：`DU-176`（`v61` 双 `256 MiB` + Tier 2 `10,207 MiB` + 15-App）** | **诚实维持 `IN_PROGRESS`（未进入 iOS）** | `out/phase78-v61-tier2-silent/pong-xnu-initial.img`（`d967ccfe`）因连续第 2 次 `NO_FASTBOOT` 未能引导进 iOS，零注水维持 `IN_PROGRESS`；物理重插后即可零等待直接实机首跑验证 `Photos`（`slot 3`）+ `Maps`（`slot 4`）双 `256 MiB` 并发复访 `0` 崩溃。 |
| **纯主机交付：`v61` 默认配置静音镜像（Wave 2 预置包）** | **`HOST_VERIFIED`（离线打包 + 门禁全绿，未实机引导）** | 等待 ABL 自动回退期间零 USB/ADB 触机，基于已编妥的 `v61` GPU 内核（`4d3ac8f2`）离线打包并校验 100% 静音默认配置镜像 `out/phase79-v61-default-silent/pong-xnu-initial.img`（`ef9c784021cf249bf5b9bc76a73af6ce8cb9d76698a128c95e49f2b2b1c72d1d`，默认 Tier 1 `9,983.94 MiB`、`zizhan_outer_native=0`、`zizhan_cam_ife0=0`、`pong_autoreset=420`、`ADT=642,312 B`、`cmdline=961 B <= 1020 B`、`daily-use-regression --dry-run rc=0`）。 |
| **级联台账（`DU-334` / `DU-352`）与白天签收包** | **`DU-334`/`DU-352` 诚实维持 `TODO`；白天签收包维持已验真 `v59` 套装** | 因 `v61` Tier 2 与 `v61` Default 两波实机均因硬止损停放，严格不结项 `DU-334`/`DU-352`，亦不越级将白天在场签收包升级至未实机验证的 `v61`；继续保护并保留已实机验真的 3 份 `v59` 白天在场签收包（`out/next-fix-1215-v59-{attended,cam-attended,o2-attended}`），并在 [待人工清单](HUMAN_CHECKLIST.md) 顶部标注物理重插前置步骤。 |

### 2. 离线产物与宿主机门禁增量（`HOST_VERIFIED`）
- **`out/phase79-v61-default-silent/pong-xnu-initial.img`**（`102,572,032 B`，SHA-256 `ef9c784021cf249bf5b9bc76a73af6ce8cb9d76698a128c95e49f2b2b1c72d1d`）：
  - 基于 `v61` GPU 内核（`4d3ac8f29602b8a5c4bf136e48450e93a5d456682c2371710f2adc778888c9b0`）与 `zizhan-tier1` 默认内存配置（`9,983.94 MiB`，5 banks，`pong_shngroot_4k=87919104`）；
  - `ADT=642,312 B`、`cmdline=961 B`（含终止 NUL `962 B <= 1020 B`）、`chosen=136 B`（`zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1`）、`pong_autoreset=420`、默认未启用 `zizhan_outer_native` / `zizhan_cam_ife0` / `zizhan_mem_tier=2`；
  - `daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` 返回 **`DRY_RUN OK`（`rc=0`）**。

---

## 二、Wave 1 硬止损与 ABL 回退后多信号只读 USB 核验记录

### 1. Wave 1：`wave-phase79-v61-du176-tier2`（`02:49:32–02:52:04 CST`）
- **入场前检（全部通过）**：`out/phase78-v61-tier2-silent/pong-xnu-initial.img`（`d967ccfe`），`preflight-host ok=true`（`recommended_action="ready"`、`wired_adb=1`、`Port-USB-C@6 connection_active=true USB2`、`handoff_consistency 47/47 PASS`），干净闲置 Android `uptime_s=2871 s`（`47.85m > 45m`）、`26.6 °C`、`batt_pct=100%`、`usb_state=CONFIGURED`、`udc=a600000.dwc3`。
- **硬止损触发**：`usb-attach` 经 LAN `:8090` 依次完成 `lan_pre_reset_dwc3` 与 `lan_reboot_bootloader`（`pre_reset_to_reboot_s=2.767 s`），但在 2 轮有界 `usbkick` 期间始终未出现 `0x18d1:0xd00d` fastboot USB 对象（`usb-attach-4da307a1.json`，`status="FAIL"`, `reason="NO_FASTBOOT"`, `kicks=2`, `seen_fastboot_objects=false`, `needs_physical_replug=true`）。
- **连续性判据**：自 `01:44 CST` Phase 78 Wave 2 命中 `NO_FASTBOOT` 后，已完成 ABL 自动回退、`lan-rescue.py --force recover-usb` 强制 USB 复位重启与满 `47.85m` 冷静窗，仍再次出现 `NO_FASTBOOT`（连续 `2/2` 失败，累计零拔插 `18/22`）。立即硬止损并停放实机波次，不执行任何盲重试或 Wave 2 引导。

### 2. ABL 自动回退与只读多信号 USB 核验（`03:07:14–03:08:41 CST`）
- **只读 LAN 等待**：零 USB/ADB 触碰轮询 LAN `:8090`，于 `03:08:26 CST` 监测到手机自动从 ABL 超时回退回原厂 Android 在线（内核 USB 日志确认 `03:07:14 CST` 重新枚举 `0x18d1/4ee7` 480 Mbps，约 `15.5 min` 回退）。
- **六维只读核验结果（`03:08:38 CST`）**：
  1. **LAN 状态**：`os="android"`, `uptime_s=94 s`, `batt_pct=100%`, `batt_temp=30.4 °C`, `usb_state="CONFIGURED"`, `udc="a600000.dwc3"`, `usb_config="adb"`；
  2. **主机前检（`preflight-host`）**：`ok=true`、`wired_adb.present=true`、`handoff_consistency 47/47 PASS`、`usb_cooldown.safe_for_fastboot_without_replug=false`（`reasons=["recent_no_fastboot_abl_return", "short_android_uptime"]`）；
  3. **有线 ADB**：`<serial> device` 正常在线；
  4. **Hub 端口（`uhubctl -l 8-3`）**：`Apple USB2 Hub [ppps]` `Port 2: 0503 power highspeed enable connect [18d1:4ee7 Xiaomi MIX Fold 2]`，USB3 伴随集线器保持 `Rx.Detect`；
  5. **I/O 控制器（`IOAccessoryManager`）**：`Port-USB-C@6` `ConnectionActive=Yes`、`ConnectionCount=1212`（较 Wave 1 前 `1210` 递增 `2`）、`TransportsActive=("USB2")`；
  6. **主机 USB 日志（`com.apple.usb` 近 20m）**：`02:49:41 CST` Android ADB 断开进入 ABL 后，两次 `usbkick` 期间无任何 fastboot 枚举事件，直至 `03:07:14 CST` ABL 回退 Android 才重新枚举 `0x18d1:0x4ee7`；主机零残留设备进程。
- **结论**：Android 侧 ADB 枚举可自动恢复，但当前物理连接在进入 ABL fastboot 后持续无法完成高速枚举；必须经由 **1× 前面板 USB-C 物理重插** 复位主客端 PHY/CC 链路后再恢复实机波次。

---

## 三、全套宿主机门禁与下一步

- **宿主机门禁（全部实跑通过）**：
  - `CXX=clang++ python3 tools/zizhan/tests/zizhan-gpu-windows.py`（ASan/UBSan `-Wall -Wextra -Werror` PASS）；
  - `python3 tools/zizhan/tests/xnu-patch-format.py`（`15/15 PASS`）；
  - `python3 tools/zizhan/mac/check-display-host.py --cc clang`（ALL PASS）；
  - `python3 tools/zizhan/mac/check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`（ALL PASS）；
  - `python3 tools/zizhan/mac/check-daily-use-host.py`（ALL PASS，含 5/5 INFRA-APP 套件）；
  - `python3 tools/zizhan/tests/repo-hygiene.py`（`5/5 PASS`）；
  - `python3 tools/zizhan/mac/daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run --image .../out/phase79-v61-default-silent/pong-xnu-initial.img`（`DRY_RUN OK`, `rc=0`）；
  - `porting-record.py check --base origin/main`（ALL PASS）。
- **下一步**：
  1. **需人工操作（10 秒）**：物理拔插一次 Mac Studio 前面板 USB-C 数据线（复位 ABL fastboot PHY/CC 链路）；
  2. **重插后实机波次（双包均已离线验签就绪）**：
     - Wave 1：`out/phase78-v61-tier2-silent/pong-xnu-initial.img`（`d967ccfe`）跑通 `DU-176`（`Photos`+`Maps` 双 `256 MiB` `0` 崩溃 -> 结项 `DU-176` 及评估 `DU-334`/`DU-352`）；
     - Wave 2：`out/phase79-v61-default-silent/pong-xnu-initial.img`（`ef9c7840`）跑通默认开 `18/18` 零回归 -> 刷新 `v61` 白天在场签收包；
  3. **白天 5 分钟在场签收**：在 `v61` 未实机验真前，仍可直接沿用已实机验真的 3 份 `v59` 在场签收包与未重刷五件套 `fix-phase66-audit-v88-64g` 完成 `PARK-02`（`OBS-11` 亮场三摄画质）与 `M4` 引导菜单落盘决策（见 [待人工清单](HUMAN_CHECKLIST.md)）。
