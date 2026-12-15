# Phase 75 报告：`DU-173` 相册多选删除/恢复实机复核定因修复与 `DU-176` Tier 2 `NO_FASTBOOT` 止损记录

日期：2026-12-15（UTC+8）  
基线：`origin/main` `f1146d7`（PR #34 合入后）；本阶段零内核/驱动改动、零 UFS 分区写入、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷（保护白天在场签收基线）、100% 静音无人引导（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机运行与验收级别（严格区分 `DEVICE_VERIFIED` vs `HOST_VERIFIED`，零注水）

| 目标 / 编号 | 级别 | 本阶段实测 / 产出结论 |
| --- | --- | --- |
| **Wave 1：`DU-173` Part B（`Photos.app` 多选删图 + 最近删除恢复）** | **Part A & `DU-234` 再次 `DEVICE_VERIFIED` / 整体诚实维持 `IN_PROGRESS`** | `18:50:07–18:55:36 CST` 满冷静窗（`uptime_s=4347 s`、`26.5 °C`、`100%`）`usb-attach` 一次 `PASS`（`kicks=2`、`dt_to_fastboot_s=109.367 s`、`fastboot boot 2.775 s`，累计零拔插 **`13/14`**），Phase 69 加固回程 **`22.102 s`** 一次拉回原厂 Android，随后于 `18:55:46 CST` 补 1× 干净 `lan-rescue.py reboot`。<br>**实机结果（`klog-cam-burst-photos.txt` `1,367,008 B`）**：<br>① **Part A & `DU-234` 全绿复验**：原版 `Camera.app` 100% 静音再次完成 **11× 混合拍录**（9 张三摄照片 `9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1` + 后置 `1x` `1,193,810 B / 46 帧 / 209,018 PCM / drift 67 ms` 与前置 `IMX596` `940,077 B / 44 帧 / 211,497 PCM / drift 67 ms` 2 段双轨 `.mov` `0` 错入库），`Photos.app` 图库总数由 Phase 74 的 `40个项目` 精确递增至 **`51个项目`**（`+11`），`health_rc=0`（`verdict=PASS`, `ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`, `sb_execs=0`, `zc_tag=6,814`）、`klog-doctor PASS` **`0/12` 红线**、`metal_oom_count=0`。<br>② **Part B 肉眼复核精准定因（纯自动化脚本 UI 交互缺陷，零 iOS/内核故障）**：截屏目视确认已成功进入选择模式、勾选 2 个视频（蓝勾 +「已选择2个视频」）、点击右下角垃圾桶弹出原生红色确认气泡；但脚本命中 2 处 UI 逻辑缺陷导致未真正执行删除与进入「最近删除」（见第二节），严格按「本轮最多 1 次实机尝试」防空转纪律不盲目重试，诚实维持 `DU-173` `IN_PROGRESS` 并当场在主机侧修复脚本与回归单测（`5/5 PASS`）。 |
| **Wave 2：`DU-176`（`U-04 Tier 2` `10,207 MiB` + 15-App 驻留）** | **实机尝试 `NO_FASTBOOT` 立即止损（诚实维持 `TODO`）** | 严格执行 41 分钟只读 LAN `:8090` 冷静窗（期间零 ADB 轮询），`19:37:38 CST` 达标（`uptime_s=2463 s`、`26.5 °C`、`100%`），`preflight-host ok=true`（`uptime_s=2473 s`、有线 ADB 在线、`Port-USB-C@6` `connection_active=true`）。`19:38:00 CST` 使用 `out/phase74-v59-tier2-silent/pong-xnu-initial.img`（`556a5c65`）发起 `run-wave-tier2-apps15.py`，`lan_pre_reset_dwc3` 与 `lan_reboot_bootloader` 均成功发送，但跨 2 次有界 `usbkick` 周期枚举到 `0` 个 fastboot USB 对象（`NO_FASTBOOT`, `kicks=2`, `seen_fastboot_objects=false`，累计零拔插 **`13/15`**）。严格遵循红线**立即止损、零盲重试**，等待 ABL 超时自动回退原生 Android 后经局域网执行 `lan-rescue.py --force recover-usb`（`/usb-reset` + 干净 `/reboot`）清理回退态。 |
| **级联台账（`DU-334` / `DU-352`）** | **诚实维持 `TODO`** | 因依赖项 `DU-173` Part B 仍 `IN_PROGRESS` 且 `DU-176` 仍 `TODO`，严格按实机证据不提前级联结项。 |

### 2. 工程 / 工具增量（`HOST_VERIFIED`）
- 修复 `tools/zizhan/mac/run-wave-cam-burst-photos.py` 4 项由 Wave 1 真实截屏暴露的 `Photos.app` 交互与防假阳性缺陷：
  1. 新增 `find_confirm_action_target(items, action="delete"|"recover")`：过滤 iPadOS 确认气泡上半部灰字说明句（如「`这些视频将从图库中删除。`」/「`删除”中保留30天。`」），优先匹配下方真实红色/确认动作短按钮（如「`删除2个视频`」「`恢复2个视频`」，取 `max cy`）；
  2. 在 `11-photos-select-mode.png` 补读 `item_count_before`（修复 `10b` 主视图顶部无项目数时 `count_before=None` 触发兜底假阳性的问题），并在 `parse_photos_item_count()` 中限制 `cy <= 220` 且排除「`已选择` / `删除` / `恢复`」等底部文案；
  3. 强化 `delete_confirmed` 判据：无项目数对比时也必须同时满足删除气泡截图 `sha256` 变化且气泡消失，杜绝弹窗未消失却误报 `delete_confirmed=true`；
  4. 新增 `is_photos_sidebar_visible(items)`：若左侧边栏（`x <= 320` 含「`更多项目` / `已隐藏` / `固定精选集` / `最近删除`」等）已处于展开态，禁止盲目点击 `(38, 40)` 折叠侧边栏，直接上滑侧边栏露出并进入「最近删除」。
- 扩充 `tools/zizhan/tests/run-wave-cam-burst-photos.py`（`4/4 -> 5/5 PASS`），以 Phase 75 真实 `13-photos-delete-sheet.png` OCR 快照构造全流程回归单测，并通过 `check-daily-use-host.py` 全量主机套件与 `repo-hygiene.py`。

---

## 二、Wave 1 实机详情与肉眼复核定因（`DU-173` Part B）

### 2.1 引导、拍照/录像与系统健康
- **镜像**：`out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`，`v59` GPU 核，100% 静音，`pong_autoreset=420`），机内 OS 保持 `fix-phase66-audit-v88-64g`。
- **Part A & `DU-234` 数据**：
  - `photo_saved_count=9`（三摄 `1x` / 前置 / `0.6x` 全覆盖，`9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1`，`photo_album_err_count=0`，`thumb_updated=true` `mean_abs_diff=32.679`）；
  - `video_saved_count=2`（`video_fail_count=0`，`codec=sw-mjpeg-lpcm-passthrough`）：
    - 后置 `1x`（`lens=1`）：`1,193,810 B`、`46` 帧、`209,018` 48 kHz LPCM 样本、`drift_ms=67`（`04-cam-rec-1x-active.png` 目视确认红条 `REC 1.5s · 1x 主摄 · 15 帧`）；
    - 前置 `IMX596`（`lens=2`）：`940,077 B`、`44` 帧、`211,497` 48 kHz LPCM 样本、`drift_ms=67`（`07-cam-rec-front-active.png` 目视确认红条 `REC 1.8s · 前置自拍 · 20 帧`）；
  - 系统健康：`health_rc=0`（`verdict=PASS`, `ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`, `sb_execs=0`, `rollbacks=0`, `zc_tag=6,814`），`klog-doctor PASS` **`0/12` 红线**（`1,367,008 B`），`metal_oom_count=0`、`camera_oom_count=0`。

### 2.2 逐帧肉眼复核定位 Part B 两处脚本缺陷
对 `10b-photos-grid.png`、`11-photos-select-mode.png`、`12-photos-2-selected.png`、`13-photos-delete-sheet.png`、`14-photos-after-delete.png`、`14b-photos-after-delete-grid.png`、`15-photos-sidebar.png`、`15b-photos-sidebar-scrolled.png` 逐帧肉眼核验：
1. **多选与弹框已真实生效**：`11` 进入选择模式左上角明确显示「`图库 / 51个项目`」；`12` 准确勾选 2 个视频（蓝勾 +「`已选择2个视频`」，垃圾桶图标亮蓝）；`13` 准确点击垃圾桶 `(999, 912)` 弹出原生删除确认气泡。
2. **缺陷 1（误点说明文案 + 假阳性判决）**：确认气泡内 OCR 识别出上方灰字说明「`这些视频将从图库中删除。`」（`cx=863, cy=791`）与下方红字按钮「`删除2个视频`」（`cx=908, cy=858`）。旧 `find_ocr_target()` 命中了首条包含「`删除`」的灰字说明 `(863, 791)`，点击无效（`13` 与 `14` PNG SHA-256 同为 `b11a04ea`）；随后因 `10b` 未读到 `count_before`（为 `None`），旧逻辑退回 `bool(del_confirm)` 误判 `delete_confirmed=true`（实际图库仍为 `51个项目` 未删）。
3. **缺陷 2（侧边栏已展开被误关）**：`10b`–`14b` 左侧边栏始终处于展开态（底部已露「`更多项目`」「`已隐藏`」），旧脚本未检测侧边栏状态即点击 `(38, 40)`，反而将侧边栏折叠收起（`15` 全屏图库无侧边栏），后续滑动无法露出「`最近删除`」。

两处问题均为纯测试脚本 UI 定位缺陷，未发现任何 iPadOS `Photos.app`、`assetsd` 或内核异常；均已修复并通过真实 OCR 回归单测（`5/5 PASS`）。

---

## 三、Wave 2 `NO_FASTBOOT` 止损与自救记录

- **冷静窗与前置核验**：Wave 1 回程后于 `18:55:46 CST` 完成 1× 干净 `lan-rescue.py reboot`，经纯只读 LAN `:8090` 等待满 41 分钟（零 ADB 轮询），`19:37:38 CST` 实测 `uptime_s=2463 s`、`26.5 °C`、`100%`、`usb_state=CONFIGURED`；`19:37:46 CST` `preflight-host` 返回 `ok=true`（`uptime_s=2473 s`、有线 ADB 在线、`Port-USB-C@6` `connection_active=true`、`handoff_consistency 41/41`）。
- **止损记录**：`19:38:00–19:40:31 CST` 执行 `run-wave-tier2-apps15.py` 时，2 轮有界 `usbkick` 均未见 fastboot USB 对象（`NO_FASTBOOT`, `kicks=2`, `seen_fastboot_objects=false`）。立即零盲重试止损，保留 `summary.json` 与 `usb-attach` 证据，并启动有界只读等待脚本待 ABL 自动退回 Android 后执行 1× `lan-rescue.py --force recover-usb`（`/usb-reset` + 干净 `/reboot`）清除回退态、重新进入干净闲置待机窗。

---

## 四、门禁与后续动作

- 宿主机门禁：`tools/zizhan/tests/run-wave-cam-burst-photos.py`（`5/5`）、`tools/zizhan/tests/run-wave-tier2-apps15.py`（`4/4`）、`tools/zizhan/mac/check-daily-use-host.py`（全绿）、`tools/zizhan/tests/repo-hygiene.py`（`5/5`）、`porting-record.py check --base origin/main`（全绿）。
- 下一明确动作：
  1. 待本轮 ABL 自动回退 + `lan-rescue.py --force recover-usb` 满 41m 冷静窗（或若再次出现连续 `NO_FASTBOOT` 则由用户在场重插前面板 USB-C）后，依次复跑已修复的 `run-wave-cam-burst-photos.py` 收口 `DU-173` Part B，以及 `run-wave-tier2-apps15.py`（`out/phase74-v59-tier2-silent`）收口 `DU-176`，完成后同步级联闭环 `DU-334` 与 `DU-352`；
  2. 白天用户在场 5 分钟签收（机内五件套 `fix-phase66-audit-v88-64g` 完好未动）：亮场实拍 `PARK-02`（结项 `OBS-11` + `DU-234` 亮场回放终判）与 `M4` 引导菜单落盘决策。
