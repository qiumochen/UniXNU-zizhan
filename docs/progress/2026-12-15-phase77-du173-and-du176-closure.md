# Phase 77 报告：`v60` GPU 窗口分级实机验证（`DU-176` 定界 `Maps` 需 256 MiB）与 `DU-173` Photos 密码锁定位

日期：2026-12-15（UTC+8）  
基线：`origin/main` `b6cd989`（PR #36 合入后）；本阶段 100% 静音无人引导（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零 UFS 分区写入、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷（保护白天在场签收基线）、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机运行与验收级别（严格区分 `DEVICE_VERIFIED` vs `HOST_VERIFIED`，零注水）

| 目标 / 编号 | 级别 | 本阶段实测 / 产出结论 |
| --- | --- | --- |
| **USB 零拔插连续记录** | **`DEVICE_VERIFIED`（本轮 `2/2` PASS，累计 `17/19`）** | Wave 1（`22:52 CST`, 满 `62.3m` 冷静窗 `uptime_s=3738 s`, `kicks=1`, `dt_to_fastboot_s=52.226 s`, `pre_reset_to_reboot_s=2.979 s`, `dt_post_last_kick_s=0.027 s`, `fastboot boot 2.758 s`, 加固回程 `22.694 s`）与满 45.3m 冷静窗后 Wave 2（`23:44 CST`, `uptime_s=2739 s`, **`kicks=0`**, `dt_to_fastboot_s=14.751 s`, `pre_reset_to_reboot_s=2.980 s`, `fastboot boot 2.746 s`, 加固回程 `22.089 s` + 干净待机重启）**连续 2/2 零拔插一次 PASS**。 |
| **Wave 1：`DU-173`（`Photos.app` 多选删图 + `Settings` 密码锁解锁）** | **第 4 轮 11× 拍录 & 第 2 轮删图闭环 `DEVICE_VERIFIED` / 整体诚实维持 `IN_PROGRESS`** | 使用 100% 静音 `out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`）执行 `wave-phase77-v59-du173-photos`（`klog-cam-burst-photos.txt` `1,427,452 B`）：<br>① **Part A & `DU-234` 连续第 4 轮全绿**：11× 混合拍录（9 张三摄照片 `9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1` + 后置 `1x` `1,137,695 B / 44 帧 / 200,089 PCM / drift 67 ms` & 前置 `IMX596` `939,667 B / 44 帧 / 211,245 PCM / drift 66 ms` 2 段双轨 `.mov` `0` 错入库），图库从 `60 -> 71个项目`（`+11`），`health_rc=0`（`ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`）、`klog-doctor PASS` **`0/12` 红线**、`metal_oom_count=0`；<br>② **Part B 删图连续第 2 轮闭环（`du173_photos_delete_ok=true`）**：精确删除 2 视频后图库 `71 -> 69个项目`（`-2`），返回主图库侧栏回滚修复生效（`20-photos-after-recover.png` 清晰呈现主图库 `69个项目`）；<br>③ **实屏精准定位 `Settings -> App` UI 布局偏移（防空转单轮止损，`DU-173` 诚实维持 `IN_PROGRESS`）**：遇「最近删除」🔒锁屏页后成功自动切入 `Settings` 并点中左侧栏底部 `App` `(91, 894)`，但实屏截屏 `16s3-settings-apps-list.png` 证实 iPadOS 18 的 `App` 列表渲染在**右侧 detail pane（`x >= 360`，含最右侧 `A..Z/#` 字母索引栏 `x = 1065`、`M` 在 `y = 477`、`Z` 在 `y ≈ 790`）**，脚本误在左侧栏滚动致未命中「照片」。已当场修正 `disable_photos_passcode_lock_via_settings()` 改点字母索引 `Z`/`P` 并检索右侧列表，补齐 Phase 77 真实 OCR 单测（`6/6 PASS`），严格遵守单轮上限不复跑 Wave 1。 |
| **Wave 2：`DU-176`（`v60` `ZizhanGpuWindows.h` + Tier 2 `10,207 MiB` + 15-App 驻留）** | **`v60` `KindLight` 窗口分级实机 `DEVICE_VERIFIED` / `DU-176` 诚实维持 `IN_PROGRESS`** | 在 45m 冷静窗期间完成 `ZizhanGpuWindows.h` 优化与双 defconfig `v60` 编译（GPU `d3992dc8` / CI `38452829`）并打包静音 Tier 2 镜像 `out/phase77-v60-tier2-silent/pong-xnu-initial.img`（`9914b749`, `cmdline=980 B`, `zizhan_mem_tier=2`, `pong_autoreset=420`），满 45.3m 后实机运行 `wave-phase77-v60-du176-tier2`（`klog-tier2-apps15.txt` `2,016,351 B`）：<br>① **`v60` `KindLight` 归类 100% 实机生效**：`MobileNotes`（`slot 13, 64 MiB`）、`Files`（`slot 14, 64 MiB`）、`Preferences`（`slot 16, 64 MiB`）、`MobileCal`（`slot 18, 64 MiB`）、`Reminders`（`slot 19, 64 MiB`）、`MobileTimer`（`slot 20, 64 MiB`）全部落入 `64 MiB` 档且 0 崩溃；`Photos` 稳占 `slot 3 (256 MiB)`、**`Maps` 由 Phase 76 的 `64 MiB` 成功升格至 `slot 6 (128 MiB)`**、**`bili-universal` 升格至 `slot 7 (128 MiB)`**；<br>② **Tier 2 全套系统健康指标全绿**：`10,207 MiB`（`11 banks`）、`15/15` 启动 + `5/5` 复访、`0` GPU 槽位拒绝（最高 `slot 23`）、BO 池 `1536 MiB` 峰 `1061 MiB` `fell back +0`（`10/10`）、`0` SMMU 故障、`klog-doctor PASS` **`0/12` 红线**、`health_rc=0`；<br>③ **实机新揭示深层硬件容量门槛（诚实维持 `IN_PROGRESS`）**：即便已升级至 `128 MiB` `slot 6`，**`Maps[374]` 在 15-App 复访时仍打满 `PONG ADRENO: client Maps closed slot 6 peak 127 of 128 MiB`** 后触发 `SIGABRT | VectorKit received null buffer from Metal`！实证 Apple Maps VectorKit 在并发复访场景下刚需 **`>= 256 MiB` 窗口**（与历史 klog 实测峰 `207 MiB` 吻合），而当前 26 槽位布局仅 1 块 `256 MiB`（`slot 3`）被先启动的 `Photos`（历史峰 `181 MiB`）占满；另 `01-apps15-10.png` 抓到 `tv.danmaku.bilianime` `2.5 s` 冷启过渡黑屏（带底栏 Home 指示条）。 |
| **级联台账（`DU-334` / `DU-352`）** | **诚实维持 `TODO`** | 因 `DU-173`（`Settings -> App -> 照片` 密码锁关闭与恢复 `+2`）与 `DU-176`（双 `256 MiB` 槽位支撑 `Photos`+`Maps` 并发 0 崩溃）尚未双双 `DONE`，严格按零注水原则维持 `TODO`。 |

### 2. 源码、内核与主机工具增量（`HOST_VERIFIED` + `v60` 实机验证）
- **`drivers/PongAdreno/submit/ZizhanGpuWindows.h` + `tools/zizhan/tests/zizhan-gpu-windows.cpp`**（ASan/UBSan + 双 defconfig `v60` 0 新增告警 + Wave 2 实机生效）：
  - 基于 Phase 76 Wave 1 与全量历史 klog 峰值，将 `MobileNotes`（`<= 32 MiB`）、`Files`、`Preferences`、`MobileCal`、`Reminders`、`MobileTimer`、`Calculator`、`Weather`、`Shortcuts`、`mediaplaybackd` 归入 `KindLight`（优先 `64 MiB` `slots 8..25`），保持 `kWindows` 总 `3584 MiB` 与 26 槽位不变量；
  - 新增 `check_phase77_du176_apps15_maps_keeps_128m()` 回归用例覆盖 Phase 76 15-App 并发分配序列。
- **`tools/zizhan/mac/run-wave-cam-burst-photos.py` + `tools/zizhan/tests/run-wave-cam-burst-photos.py`**（`6/6 PASS`）：
  - 新增 `detect_settings_switch_state()`、`is_recently_deleted_locked()`、`find_photos_passcode_switch_label()` 与 `disable_photos_passcode_lock_via_settings()`（先试 `pane:PHOTOS`，再走侧栏 `App` -> 右侧 detail pane 字母索引 `Z`/`P` -> `照片`/`Photos` -> 识别绿开关幂等关闭并拦截 LA 鉴权弹窗）；
  - 修复「最近删除」返回主图库时左侧栏向上回滚露出顶部「照片」入口（Wave 1 已实屏验证 `20-photos-after-recover.png` 准确回到主图库 `69个项目`）。

---

## 二、Wave 1（`DU-173`）与 Wave 2（`DU-176` `v60`）关键实测明细

### 1. Wave 1：`wave-phase77-v59-du173-photos`（`22:51:25–22:56:59 CST`）
- **镜像与前检**：`out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`），满 `62.3m` 冷静窗（`uptime_s=3738 s`, `26.5 °C`, `100%`, `preflight-host ok=true`, `Port-USB-C@6 USB2`, `handoff_consistency 41/41`）。
- **相机 11× 混合拍录 & `DU-234`**：`photo_saved=9`（`9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1`, `photo_album_err=0`）、`video_saved=2`（后置 `1x` `1,137,695 B / 44 f / 200,089 PCM / drift 67 ms`；前置 `IMX596` `939,667 B / 44 f / 211,245 PCM / drift 66 ms`，`video_fail=0`）、`health_rc=0`（`ui_core=0`, `telemetry_bg=3`）、`klog-doctor PASS 0/12`、`metal_oom=0`。
- **Photos 删图与 Settings 定位**：`item_count_before=71` -> 多选 2 视频点红字「`删除2个视频`」`(908, 858)` -> `item_count_after_delete=69`（`delete_confirmed=true`）-> 打开「`最近删除`」见🔒锁屏 -> 切 `Settings` 点 `App (91, 894)` 打开右侧 `App` 列表（`16s3-settings-apps-list.png` 实证 `App` 列表位于右侧 detail pane `x >= 360` 且字母索引栏在 `x = 1065`）-> 返回 `Photos` 侧栏上滑点「`照片`」回到主图库 `69个项目` -> 加固回程 `22.694 s` + 干净重启（`22:57:15 CST`）。

### 2. Wave 2：`wave-phase77-v60-du176-tier2`（`23:43:42–23:47:04 CST`）
- **双 defconfig `v60` 构建与静音打包**：
  - GPU（`zizhan_ipados18_gpu_defconfig`）：`d3992dc81527b0c68400d7e4eb5788934bc0f9e7498389bfa40e25dbe5b24305`（`ZizhanGpuWindows.h` 0 新增告警）；
  - CI（`pong_ipados18_ci_defconfig`）：`384528299ec5d131a2e5bcdc6e3add329f277c1caa4830737a9cb4d067975fe1`；
  - 100% 静音 Tier 2 镜像：`out/phase77-v60-tier2-silent/pong-xnu-initial.img`（`9914b749037a4bbdace8eeb1cdaca2c197ed63ffe0814b7ab290520f16849b27`，`cmdline=980 B <= 1020 B`，`ADT=642,392 B`，`zizhan_mem_tier=2`，`pong_autoreset=420`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`daily-use-regression --dry-run rc=0`）。
- **45.3m 冷静窗与实机分配对照**：
  - 纯只读 LAN `:8090` 冷静窗满 `45.3m`（`uptime_s=2716 -> 2739 s`, `26.7 °C`, `100%`, `preflight-host ok=true`），`usb-attach` `kicks=0` `14.751 s` 秒进 fastboot，`fastboot boot 2.746 s`；
  - 实机 `PONG ADRENO` 槽位分配对照 Phase 76：
    - `slot 0 (768M)=backboardd`、`slot 1 (512M)=WebKit.GP`、`slot 2 (384M)=SBRendererService`、`slot 3 (256M)=Photos`；
    - `slot 4 (128M)=SpringBoard`、`slot 5 (128M)=MobileSafari`、**`slot 6 (128M)=Maps`（Phase 76 原 `slot 14 64M`）**、**`slot 7 (128M)=bili-universal`（Phase 76 原 `slot 19 64M`）**；
    - `slots 8..23 (64M)` 依次容纳 `cameracaptured`/`WidgetRenderer`/`FitnessWidget`/`PhotosPoster`/`PhotosRelive`/`MobileNotes`/`Files`/`PosterBoard`/`Preferences`/`MapKit.Sn`/`MobileCal`/`Reminders`/`MobileTimer`/`discover`/`ZizhanCompatSuite`/`WeChat`，**`slot_reject_count=0`**；
  - 实机崩溃定界：`Maps[374]` 在 15-App 复访中触发 `OutOfMemory(Device)` 并录得 `PONG ADRENO: client Maps closed slot 6 peak 127 of 128 MiB` -> `exited due to SIGABRT | VectorKit received null buffer from Metal`；`klog-doctor PASS 0/12`、`health_rc=0`、BO 池 `1536 MiB peak 1061 MiB fell back +0`、`smmu_fault=0`、加固回程 `22.089 s` + 最终干净重启（`23:47:16 CST`）。

---

## 三、全套本地门禁与下步（Phase 78）清晰收口方案

- **宿主机门禁**：`zizhan-gpu-windows.cpp`（Clang C++17 ASan/UBSan `-Wall -Wextra -Werror` PASS）、`tools/zizhan/tests/run-wave-cam-burst-photos.py`（`6/6 PASS`）、`tools/zizhan/tests/xnu-patch-format.py`（`15/15 PASS`）、`tools/zizhan/mac/check-display-host.py --cc clang`（ALL PASS）、`tools/zizhan/mac/check-wifi-host.py --cc clang`（ALL PASS）、`tools/zizhan/mac/check-daily-use-host.py`（ALL PASS）、`tools/zizhan/tests/repo-hygiene.py`（ALL PASS）、`porting-record.py check --base origin/main`（ALL PASS）。
- **Phase 78 明确双收口点**：
  1. **`DU-176`（`v61` 双 `256 MiB` 重应用窗口）**：在 `ZizhanGpuWindows.h` 保持 `3584 MiB` 32-bit IOVA 空间与 26 槽位不变量下，提供 **`2× 256 MiB`** 重应用槽位（例如由 `backboardd 640M`（`1.74×` 历史峰 `367M`）+ `WebKit 512M` + `SBRendererService 384M` + `2× 256M`（`Photos` 与 `Maps` 并发双享 `256 MiB`）+ `3× 128M` + `18× 64M` = `3584 MiB`），同时在 `run-wave-tier2-apps15.py` 给 `bili-universal` 截屏适当延长冷启等待，一举闭环 `DU-176` `0` 崩溃；
  2. **`DU-173`**：直接用本轮已按真实 `16s3` 截屏修好的 `run-wave-cam-burst-photos.py`（`Settings -> App -> Z -> 照片 -> 关闭「使用密码」`）验证最近删除解锁与恢复 `+2`；两项均 `DONE` 后立即级联闭环 `DU-334` 与 `DU-352`。
