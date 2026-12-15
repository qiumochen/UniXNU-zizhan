# Phase 78 报告：`DU-173` Photos 密码锁系统边界定案与 `v61` 双 `256 MiB` GPU 窗口就绪（Wave 2 `NO_FASTBOOT` 止损）

日期：2026-12-16（UTC+8）  
基线：`origin/main` `26677bd`（PR #37 合入后）；本阶段 100% 静音无人引导（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零 UFS 分区写入、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷（保护白天在场签收基线）、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机运行与验收级别（严格区分 `DEVICE_VERIFIED` vs `HOST_VERIFIED`，零注水）

| 目标 / 编号 | 级别 | 本阶段实测 / 产出结论 |
| --- | --- | --- |
| **USB 零拔插记录** | **`DEVICE_VERIFIED`（Wave 1 PASS -> `18/20`；Wave 2 `NO_FASTBOOT` 止损 -> 累计 `18/21`）** | Wave 1（`00:48 CST`, 满 `60.7m` 冷静窗 `uptime_s=3642 s`, `26.5 °C`, `usb-attach-e8416425.json` PASS `kicks=2`, `dt_to_fastboot_s=109.162 s`, `pre_reset_to_reboot_s=2.923 s`, `dt_post_last_kick_s=0.012 s`, `fastboot boot 2.616 s`, 加固回程 `22.481 s` + 干净重启）；满 `45.9m` 冷静窗（`uptime_s=2777 s`, `26.7 °C`）发车 Wave 2 命中 `NO_FASTBOOT`（`usb-attach-b109de89.json`, `kicks=2`, `seen_fastboot_objects=false`），严格按红线立即零盲重试止损并等待 ABL 自动回退后经 `lan-rescue.py --force recover-usb` 清理回退态。 |
| **Wave 1：`DU-173`（11× 拍录 + `Photos.app` 多选删图 + `Settings` 密码锁边界定案）** | **定格 `DEVICE_VERIFIED`（核心用户能力 5×/3× 稳定闭环 + 无密码软钥匙串系统硬边界实屏定案，停止空转）** | 使用 100% 静音 `out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`）执行 `wave-phase78-v59-du173-photos`（`klog-cam-burst-photos.txt` `1,442,308 B`）：<br>① **Part A & `DU-234` 连续第 5 轮全绿**：11× 混合拍录（9 张三摄照片 `9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1`, `photo_album_err=0`, `thumb_updated=true mean_abs_diff=32.703` + 后置 `1x` `1,044,300 B / 39 帧 / 194,724 PCM / drift 66 ms` & 前置 `IMX596` `849,931 B / 40 帧 / 189,951 PCM / drift 67 ms` 2 段双轨 `.mov` `0` 错入库），图库由 `69 -> 80个项目`（`+11`），`health_rc=0`（`ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`）、`klog-doctor PASS` **`0/12` 红线**、`metal_oom_count=0`；<br>② **Part B 原生删图连续第 3 轮逐帧闭环（`du173_photos_delete_ok=true`）**：多选 2 视频（`12-photos-2-selected.png`）弹出原生气泡（`13-photos-delete-sheet.png`）点击红字「`删除2个视频`」`(908, 858)` -> 图库计数精确降至 **`78个项目`（`-2`）**（`14-photos-after-delete.png` / `20-photos-after-recover.png`）；<br>③ **实屏一锤定音「使用密码」/「最近删除」锁屏硬边界**：PR #37 修复的 `Settings -> App -> Z 索引 -> 照片` 一次精准打开 `设置 -> App -> 照片` 详情页（`16s4-settings-photos-pane.png`）并精确点击「`使用密码`」绿色 UISwitch `(1018, 393)`（`green_pixels=802, knob_pixels=553`）；实屏 `16s6-settings-photos-after-toggle.png` 证实点击后开关在无密码软钥匙串（`MiniAppleKeyStore: no-passcode software keybag`）/ `LocalAuthentication` 鉴权评估下弹回绿色原位（`green_pixels=802 -> 802`），切回「最近删除」（`16c-photos-after-settings-unlock.png`）仍为 🔒 锁屏页。按防打转红线定案该系统硬边界（非相机/相册/UI 缺陷），不再无限重试。 |
| **冷却窗交付 & Wave 2：`DU-176`（`v61` 双 `256 MiB` 重应用窗口 + Tier 2 `10,207 MiB` + 15-App 驻留）** | **`v61` 内核与静音 Tier 2 镜像 `HOST_VERIFIED` / `DU-176` 诚实维持 `IN_PROGRESS`** | 45.9m 冷静窗内完成 `ZizhanGpuWindows.h` 双 `256 MiB` 槽位改造（`640/512/384/2×256/3×128/18×64 MiB`，精确 `3584 MiB` / 64 MiB 对齐 / 26 槽位）、`zizhan-gpu-windows.cpp` ASan/UBSan 回归、`run-wave-tier2-apps15.py` 重型 App `5.5 s` 冷启等待+过渡黑屏单次重试+`heavy_client_windows` 解析（`6/6 PASS`）、双 defconfig `v61` 编译（GPU `4d3ac8f2` / CI `e853e061`，0 新增告警）及 100% 静音 Tier 2 镜像打包 `out/phase78-v61-tier2-silent/pong-xnu-initial.img`（`d967ccfe`，`cmdline=980 B <= 1020 B`，`daily-use-regression --dry-run` 与 `run-wave-tier2-apps15 --dry-run` 均 `OK`）。Wave 2 遇 `NO_FASTBOOT` 立即零盲重试止损，诚实维持 `DU-176` `IN_PROGRESS` 待下一清复波次首跑验真。 |
| **级联台账（`DU-334` / `DU-352`）** | **诚实维持 `TODO`** | 因 `DU-176` 尚待 `v61` 实机 0 崩溃验真，且 `DU-173` 留有无密码软钥匙串「最近删除」锁屏边界，严格按零注水原则维持 `TODO`。 |

### 2. 源码、内核与主机工具增量（`HOST_VERIFIED`）
- **`drivers/PongAdreno/submit/ZizhanGpuWindows.h` + `drivers/PongAdreno/submit/NativeAdrenoPublish.cpp` + `tools/zizhan/tests/zizhan-gpu-windows.cpp`**（Clang C++17 ASan/UBSan `-Wall -Wextra -Werror` PASS + 双 defconfig `v61` 0 新增告警）：
  - 基于 582 次历史 klog 实测最大峰值（`backboardd` 峰 `367 MiB`、`WebKit GPU` 峰 `254 MiB`、`SBRendererService` 峰 `126 MiB`）与 Phase 77 Wave 2 实机定界（`Maps[374]` 在 `128 MiB` `slot 6` 触顶 `127/128 MiB` -> `SIGABRT`），严格保持 `kSlots = 26`、`[0x20000000, 0x100000000)` `3584 MiB`、64 MiB 对齐且两两不重叠，重新切分为：
    - `slot 0`: `640 MiB` (`backboardd`，保留 `1.74×` / `+273 MiB` 裕量)
    - `slot 1`: `512 MiB` (`WebKit GPU`，`> 2×` 峰值)
    - `slot 2`: `384 MiB` (`SBRendererService`，`> 3×` 峰值)
    - **`slots 3..4`: `2× 256 MiB` (`KindHeavy` `Photos` + `Maps` 并发双享)**
    - `slots 5..7`: `3× 128 MiB` (`SpringBoard` / `MobileSafari` / `bili-universal`)
    - `slots 8..25`: `18× 64 MiB` (`KindLight` 与多任务扩展)
  - 同步更新 `kOrderOther`/`kOrderLight`/`kOrderHeavy` 保护双 `256 MiB` 槽位 `3..4` 不被普通/轻量应用挤占，并在 `zizhan-gpu-windows.cpp` 新增 `check_phase78_du176_apps15_photos_and_maps_both_256m()` 精确回放 15-App 并发分配序列。
- **`tools/zizhan/mac/run-wave-tier2-apps15.py` + `tools/zizhan/tests/run-wave-tier2-apps15.py`**（`6/6 PASS`）：
  - 新增 `HEAVY_COLD_LAUNCH_APPS`（`tv.danmaku.bilianime` / `com.xingin.discover` / `com.wuziqi.SenPlayer` / `com.tencent.xin`）`--heavy-dwell-s 5.5` 冷启等待，消除 Phase 77 `01-apps15-10.png` B 站 `2.5 s` 冷启过渡黑屏误判；
  - `_cap()` 在首次截屏为黑帧时执行至多 1 次 `2.5 s` 有界重试（持续黑屏仍严格 FAIL）；
  - `analyze_tier2_klog()` 新增 `heavy_client_windows` 字段，自动提取 `Photos`/`Maps`/`bili-universal`/`backboardd` 实机分配槽位与窗口大小。

---

## 二、Wave 1 实测明细与 `v61` 双 defconfig 构建校验

### 1. Wave 1：`wave-phase78-v59-du173-photos`（`00:48:45–00:54:55 CST`）
- **前检与进出**：`out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`），满 `60.7m` 冷静窗（`uptime_s=3642 s`, `26.5 °C`, `100%`, `preflight-host ok=true`, `Port-USB-C@6 USB2`, `handoff_consistency 44/44`）；`usb-attach` PASS（`kicks=2`, `dt_to_fastboot_s=109.162 s`, `pre_reset_to_reboot_s=2.923 s`, `dt_post_last_kick_s=0.012 s`），`fastboot boot 2.616 s`，加固回程 `22.481 s`（`kicks=0`, `fastboot_stock_boot`）+ 干净待机重启（`00:55:05 CST`）。
- **相机 11× 混合拍录 & `DU-234`**：`photo_saved=9`（`1x`/`front`/`0.6x`，`9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1`，`photo_album_err=0`，`thumb_updated=true mean_abs_diff=32.703`）、`video_saved=2`（后置 `1x` `1,044,300 B / 39 f / 194,724 PCM / drift 66 ms`；前置 `IMX596` `849,931 B / 40 f / 189,951 PCM / drift 67 ms`，`video_fail=0`）、`health_rc=0`（`ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`）、`klog-doctor PASS 0/12`（`1,442,308 B`）、`metal_oom=0`。
- **Photos 删图与 Settings 密码锁边界实屏定案**：`item_count_before=80` -> 多选 2 视频点击红字「`删除2个视频`」`(908, 858)` -> `item_count_after_delete=78`（`delete_confirmed=true`）-> 切 `Settings -> App (91, 894) -> Z (1065, 790) -> 照片 (476, 813)` 打开照片设置页（`16s4-settings-photos-pane.png`）-> 精确点击「`使用密码`」开关 `(1018, 393)`（`green_pixels=802`）-> `16s6-settings-photos-after-toggle.png` 实证开关受无密码软钥匙串 / `LocalAuthentication` 硬拦阻弹回原位（`green_pixels=802 -> 802`）-> 返回主图库 `20-photos-after-recover.png` 完整呈现 `78个项目`。

### 2. `v61` 双 defconfig 编译与静音 Tier 2 打包（`HOST_VERIFIED`）
- **GPU 内核（`zizhan_ipados18_gpu_defconfig`, `JOBS=4`）**：`4d3ac8f29602b8a5c4bf136e48450e93a5d456682c2371710f2adc778888c9b0`（`ZizhanGpuWindows.h` 0 新增告警）。
- **CI 内核（`pong_ipados18_ci_defconfig`, `JOBS=4`）**：`e853e06154a88bfe2fd8d3e5f235a5815f226b0dfbb1ccd7762a142ac61340e7`（0 告警）。
- **100% 静音 Tier 2 镜像**：`out/phase78-v61-tier2-silent/pong-xnu-initial.img`（`d967ccfe31227928b59f7b7c5bbdbfdfb4c02f209323f413ea685d2d9705c43d`，`102,572,032 B`，`ADT=642,392 B`，`cmdline=980 B <= 1020 B`，`memory_profile=zizhan-tier2`，`zizhan_mem_tier=2`，`pong_autoreset=420`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`zizhan_outer_native=0`，`zizhan_cam_ife0=0`，`daily-use-regression --dry-run rc=0`、`run-wave-tier2-apps15 --dry-run rc=0`）。
- **Wave 2 止损记录**：满 `45.9m` 只读 LAN 冷静窗（`uptime_s=2755 -> 2777 s`, `26.7 °C`, `preflight-host ok=true`）发车 `wave-phase78-v61-du176-tier2` 命中 `NO_FASTBOOT`（`usb-attach-b109de89.json`, `kicks=2`, `seen_fastboot_objects=false`），严格零盲重试止损，等待 ABL 自动回退后执行 `lan-rescue.py --force recover-usb` 清理回退态。

---

## 三、全套本地门禁与下一步

- **宿主机门禁**：`zizhan-gpu-windows.py`（Clang C++17 ASan/UBSan `-Wall -Wextra -Werror` PASS）、`tools/zizhan/tests/run-wave-tier2-apps15.py`（`6/6 PASS`）、`tools/zizhan/tests/xnu-patch-format.py`（`15/15 PASS`）、`tools/zizhan/mac/check-display-host.py --cc clang`（ALL PASS）、`tools/zizhan/mac/check-wifi-host.py --cc clang`（ALL PASS）、`tools/zizhan/mac/check-daily-use-host.py`（ALL PASS）、`tools/zizhan/tests/repo-hygiene.py`（ALL PASS）、`porting-record.py check --base origin/main`（ALL PASS）。
- **下一步**：
  1. 清理回退态并满 `>= 45m` 冷静窗（或物理重插一次前面板 USB-C）后，直接引导已打包验签的 `out/phase78-v61-tier2-silent/pong-xnu-initial.img`（`d967ccfe`）实机跑通 `wave-phase79-v61-du176-tier2`，验证 `Photos` (`slot 3 256 MiB`) + `Maps` (`slot 4 256 MiB`) 并发复访 `0` 崩溃收口 `DU-176 -> DONE`；
  2. 白天用户在场时，沿用未重刷的 `fix-phase66-audit-v88-64g` 与 3 份 `v59` 在场签收包完成 5 分钟 `PARK-02`（`OBS-11` 亮场三摄画质）与 `M4` 引导菜单落盘决策。
