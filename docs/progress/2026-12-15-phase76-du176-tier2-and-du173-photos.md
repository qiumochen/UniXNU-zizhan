# Phase 76 报告：`DU-176` Tier 2 15-App 实机定界、`DU-173` 相册多选删图真机闭环与 USB 自救审计

日期：2026-12-15（UTC+8）  
基线：`origin/main` `d1c5bdf`（PR #35 合入后）；本阶段零内核/驱动改动、零 UFS 分区写入、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷（保护白天在场签收基线）、100% 静音无人引导（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机运行与验收级别（严格区分 `DEVICE_VERIFIED` vs `HOST_VERIFIED`，零注水）

| 目标 / 编号 | 级别 | 本阶段实测 / 产出结论 |
| --- | --- | --- |
| **USB 零拔插自救链验证** | **`DEVICE_VERIFIED`（连续 `2/2` PASS，累计 `15/17`）** | 针对 Phase 75 Wave 2 `NO_FASTBOOT`，经局域网 `lan-rescue.py --force recover-usb` + 52.3 分钟冷静窗，本阶段 Wave 1（`20:51 CST`, `kicks=1`, `dt_to_fastboot_s=52.177 s`, `fastboot boot 2.717 s`, 回程 `24.061 s`）与满 45 分钟冷静窗后 Wave 2（`21:42 CST`, `kicks=2`, `dt_to_fastboot_s=109.405 s`, `fastboot boot 2.787 s`, 回程 `24.031 s`）**连续 2/2 零拔插一次 PASS**（与 Phase 74 合并统计：ABL 自动回退后 `lan-rescue.py --force recover-usb` 零物理重插复通率达 **`2/2`**）。 |
| **Wave 1：`DU-176`（`U-04 Tier 2` `10,207 MiB` + 15-App 驻留）** | **推进至 `IN_PROGRESS`（实机暴露 1 处真实 `Maps` 64 MiB 窗口耗尽缺陷）** | `out/phase74-v59-tier2-silent/pong-xnu-initial.img`（`556a5c65`, `zizhan_mem_tier=2`, 100% 静音）首次完成完整实机运行（`klog-tier2-apps15.txt` `2,016,050 B`）：<br>① **已实证通过项**：`boot-args` 含 `zizhan_mem_tier=2` 且用户态实测系统内存 **`10,207 MB`**；15/15 App 拉起 + 5/5 复访全部调度；7/7 截屏肉眼实证清晰非黑（`1080×958` JPEG）；**`0` GPU 槽位拒绝**（最高并发用到 `slot 23` / 24 槽位）；BO 池 `1536 MiB` 峰值 `1077 MiB`、`11/11` 采样点 `fell back +0`；`klog-doctor PASS` **`0/12` 红线**（`smmu_fault=0`、`jetsam=0`、`metal_oom_count=0`）、`health_rc=0`（`verdict=PASS`）。<br>② **实机新暴露 1 处真实系统缺陷（诚实推进 `IN_PROGRESS`，暂不 `DONE`）**：15-App 并发复访切回 `Maps` 时，**`Maps[381]` 触发 `SIGABRT | VectorKit received null buffer from Metal`（`PONG ADRENO: client Maps closed slot 14 peak 63 of 64 MiB`）**。根因锁定于 `drivers/PongAdreno/submit/ZizhanGpuWindows.h`：`Photos` 占用唯一 `256 MiB` `slot 3`，且 `SpringBoard`/`MobileSafari`/`MobileNotes`/`Files` 填满全部 4 个 `128 MiB` 槽位（`slot 4..7`），导致被归类为 `KindHeavy`（历史峰值 `207 MiB`）的 `Maps` 被迫落入 `64 MiB` 的 `slot 14`，复访渲染 3D 地图触顶 `63/64 MiB` 返回空缓冲。 |
| **Wave 2：`DU-173` Part B（`Photos.app` 多选删图 + 最近删除恢复）** | **删图半程首次 `DEVICE_VERIFIED` / 整体诚实维持 `IN_PROGRESS`** | `out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`, 100% 静音）满 45m 冷静窗（`uptime_s=2732 s`, `26.4 °C`）实机运行（`klog-cam-burst-photos.txt` `1,464,954 B`）：<br>① **Part A & `DU-234` 连续第 3 轮全绿**：11× 混合拍录（9 张三摄照片 `9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1` + 后置 `1x` `1,113,108 B / 43 帧 / 199,497 PCM / drift 67 ms` & 前置 `IMX596` `926,452 B / 44 帧 / 204,629 PCM / drift 67 ms` 2 段双轨 `.mov` `0` 错入库），图库从 `51 -> 62个项目`（`+11`），`health_rc=0`（`ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`）、`klog-doctor PASS` **`0/12` 红线**、`metal_oom_count=0`。<br>② **🏆 Part B 多选删图首次逐帧肉眼闭环（`du173_photos_delete_ok=true`）**：多选 2 个视频 → 点击确认气泡红色按钮「`删除2个视频`」`(908, 858)` → 确认气泡消失且图库总数确切从 **`62个项目` -> `60个项目`**（`-2`）→ 侧栏保持展开滚动成功进入「`最近删除`」（`recently_deleted_opened=true`）。<br>③ **实机暴露「最近删除」密码锁边界（诚实维持 `IN_PROGRESS`）**：进入「`最近删除`」后，iPadOS 18 原生展示🔒锁屏页「`输入密码查看此相簿` / `查看相簿`」；脚本准确点击 `(699, 560)`「`查看相簿`」后，因本移植使用无锁屏密码软钥匙串（`MiniAppleKeyStore: no-passcode software keybag published`）且未关闭 `Photos` 默认密码锁定开关，页面停在锁定页（`16` 与 `16b` 逐字节一致 `90,351 B`），未能进入恢复网格（`du173_photos_recover_ok=false`）。 |
| **级联台账（`DU-334` / `DU-352`）** | **诚实维持 `TODO`** | 因 `DU-176`（`Maps` 64 MiB 窗口竞争）与 `DU-173`（最近删除密码锁恢复）各自仍有 1 处明确系统收口点，按零注水原则维持 `TODO`，待 Phase 77 闭环后同步级联。 |

### 2. 工程 / 工具增量（`HOST_VERIFIED`，其中 `usb-attach.py` 新字段已于 Wave 2 `DEVICE_VERIFIED`）
- **修复 `tools/zizhan/mac/run-wave-tier2-apps15.py` 4 处实机暴露的解析缺陷** + 真实日志回放单测（`4/4 -> 5/5 PASS`）：
  1. `analyze_png()` / `analyze_image()` 兼容 `zctl shot` 输出的 JPEG（SOF 维度解析 + macOS `sips` 转 PNG 像素采样，非 macOS 回退 SOF/EOI 结构校验）与 PNG，实机回放 Wave 1 `7/7` 截屏全部识别为有效非黑 `1080×958` JPEG；
  2. 修正 `RE_GPU_BO_POOL` 匹配实机真实行格式（`PONG GPU BO: m2 ...; pool 1536 MiB, in use 929 peak 1077, pooled +214 fell back +0, scattered +0 (0 spans)`），真实提取 `bo_samples=11` / `bo_peak_mib=1077` / `bo_fell_back_max=0`（`zero_bo_fallback_ok` 校验 `bo_samples > 0 and bo_fell_back_max == 0`，独立记录 `bo_scattered_total`）；
  3. 修正 `RE_SMMU_FAULT` 排除正常的 `SLPI error=none` 与非故障态 `ZIZHAN_VPU_SERVICE: PM_OFF` / `ZIZHAN_VT_BENCH18:` 中的 `fsr=0x400 (q|quarantine)=0`，并结合 `klog-doctor` `smmu_fault` 红线计数，实机回放 Wave 1 `smmu_fault_count=0`；
  4. `run_tier2_apps15_session()` 在拉起 15 款 App 前先抓一次早段 `klog-boot-early.txt` 并合并入 `analyze_tier2_klog()`，防止 15 App 日志刷满 2 MiB klog 环后卷掉开机第 0 秒的 `Pong RAM: 11 owned banks, 10207 MiB managed`。
- **USB 对比审计与 `tools/zizhan/mac/usb-attach.py` 诊断加固**（单测全绿且 Wave 2 实机生效）：
  - `build_recovery_summary()` 新增 `pre_reset_to_reboot_s`（`lan_pre_reset_dwc3` 到 `lan_reboot_bootloader` 实测间隔）与 `dt_post_last_kick_s`（末次 `usbkick` 完成到首个 `fastboot_objects=1` 延迟）；
  - `collect_cooldown_advisory()` 调用 `.py` 版 `lan-rescue.py` 时自动附带 `--auto-uptime`，并将 `android_uptime_s` 与 `IOAccessoryManager` 前面板 USB-C 状态（`front_usbc_connected`、`front_usbc_active_ports`、`front_usbc_connection_counts`）写入每次 `usb-attach-*.json` 审计快照。

---

## 二、Wave 1 实机详情与 `Maps` 64 MiB 窗口竞争根因（`DU-176`）

- **镜像与前检**：`out/phase74-v59-tier2-silent/pong-xnu-initial.img`（`556a5c65`, `zizhan_mem_tier=2`, `memory_profile=zizhan-tier2`, `pong_autoreset=420`, `cmdline=980 B`），前置 `preflight-host ok=true`（`uptime_s=3138 s`, `26.3 °C`, `100%`, 有线 ADB 在线, `Port-USB-C@6` `USB2`, `handoff_consistency 41/41`）。
- **核心指标（`klog-tier2-apps15.txt` `2,016,050 B`）**：
  - `boot-args` 含 `zizhan_mem_tier=2`，用户态应用实测系统物理内存 `10,207 MB`（开机早期 `Pong RAM:` 行被 2 MiB 环形缓冲卷出，已通过新增 `klog-boot-early.txt` 根治）；
  - 15 款 App 顺序拉起（`launched_ok=15/15`）+ 5 款重负载 App 复访（`revisit_ok=5/5`），7/7 截屏（`00-tier2-boot-home` / `01-apps15-{05,10,15}` / `02-revisit-{01,05}` / `03-tier2-final-home`）逐帧肉眼复核均清晰无黑屏；
  - 26 槽位 GPU 并发：最高用到 `slot 23`（24 个槽位），**`slot_reject_count=0`**；
  - GPU BO 池（`11` 采样点）：`pool 1536 MiB`，峰值 `peak 1077 MiB`，末尾 `in use 929 MiB`，**`11/11` `fell back +0`**（仅启动最早期 1 次初始化 `scattered +7 (7 spans)`，后 10 次全为 `scattered +0`）；
  - `klog-doctor PASS` **`0/12` 红线**（`smmu_fault=0`、`jetsam=0`、`panic=0`、`core_daemon_crash=0`、`metal_oom_count=0`），`health_rc=0`（`verdict=PASS`, `zc_tag=2,415`, `sb_execs=0`）。
- **唯一崩溃 `Maps[381]` 完整证据链**：
  - 槽位分配顺序：`slot 0 (768M)=backboardd`、`slot 1 (512M)=WebKit.GPU`、`slot 2 (384M)=SBRendererService`、`slot 3 (256M)=Photos`、`slot 4 (128M)=SpringBoard`、`slot 5 (128M)=MobileSafari`、`slot 6 (128M)=MobileNotes`、`slot 7 (128M)=Files`；
  - 第 6 款 App `Maps[381]` 启动时全部 `>=128 MiB` 槽位（`1..7`）已被占满，被迫落入 `64 MiB` 的 `slot 14`；
  - 在第 2 轮复访切回 `Maps` 时 klog 精确记录：
    - `PONG ADRENO: client Maps closed slot 14 peak 63 of 64 MiB`
    - `exited due to SIGABRT | VectorKit received null buffer from Metal`
  - **下步修复方向（Phase 77 独立内核小改）**：在 `drivers/PongAdreno/submit/ZizhanGpuWindows.h` 中将 `MobileNotes` / `Files` / `Preferences` 等轻量系统 App 归入 `KindLight`（优先 `64 MiB` 槽位 `8..25`），为 `Maps` / `Photos` / 第三方重图形 App 保留充足的 `128/256 MiB` 窗口。

---

## 三、Wave 2 实机详情与「最近删除」密码锁根因（`DU-173` Part B）

- **镜像与前检**：Wave 1 回程后执行 1× 干净 `lan-rescue.py reboot` 并经纯只读 LAN `:8090` 稳妥冷却 **45.1 分钟**（`uptime_s=2705 -> 2732 s`, `26.4 °C`, `100%`, `preflight-host ok=true`, `Port-USB-C@6 USB2`）。使用 `out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`, 100% 静音）于 `21:42:25–21:48:09 CST` 运行。
- **Part A & `DU-234`（连续第 3 轮全绿）**：
  - `photo_saved_count=9`（三摄 `1x`/`front`/`0.6x`，`9/9 PHOTO_EXIF ori=8, lid=0, win_ori=1`，`photo_album_err_count=0`，`thumb_updated=true` `mean_abs_diff=32.703`）；
  - `video_saved_count=2`（`video_fail_count=0`，`codec=sw-mjpeg-lpcm-passthrough`）：后置 `1x` `1,113,108 B / 43 帧 / 199,497 PCM / drift 67 ms`，前置 `IMX596` `926,452 B / 44 帧 / 204,629 PCM / drift 67 ms`；
  - `health_rc=0`（`verdict=PASS`, `ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`, `sb_execs=0`, `zc_tag=6,579`），`klog-doctor PASS` **`0/12` 红线**（`1,464,954 B`），`metal_oom_count=0`。
- **Part B 逐帧肉眼复核**：
  - `10b-photos-grid.png`：图库 `62个项目`（上轮 `51 + 11`）；
  - `12-photos-2-selected.png`：多选 2 个视频，底栏显示「`已选择2个视频`」；
  - `13-photos-delete-sheet.png`：弹出原生删除确认气泡；
  - `14-photos-after-delete.png`：Phase 75 修复后的 `find_confirm_action_target()` 准确点击红色「`删除2个视频`」`(908, 858)`，气泡消失，顶部图库确切从 **`62个项目` 减至 `60个项目`**（`du173_photos_delete_ok=true`）；
  - `15b-photos-sidebar-scrolled.png` -> `16-photos-recently-deleted.png`：侧栏保持展开滚动露出「`最近删除`」并点击 `(95, 550)` 成功进入，但页面展示 iPadOS 18 原生锁定界面「🔒 `输入密码查看此相簿` / `查看相簿`」；
  - `16b-recently-deleted-unlocked.png`：脚本点击 `(699, 560)`「`查看相簿`」后，因 `MiniAppleKeyStore: no-passcode software keybag published` 无锁屏密码且未关闭 Photos 默认密码锁定，画面未解锁（`16` 与 `16b` 均 `90,351 B` 逐字节一致），故 `du173_photos_recover_ok=false`。
  - **下步收口方向（Phase 77）**：关闭 `Photos` 的「使用密码（Use Passcode）」锁定开关（或在 `Settings -> Apps -> Photos` 切换关闭）后再执行「最近删除」恢复闭环，即可验证图库计数从 `N-2` 确切回升至 `N`。

---

## 四、横向 USB 对比审计（15 次连续实机 `usb-attach` 统计）

综合 Phase 66–76 共 15 次满冷静窗实机 `usb-attach` 记录（含 Phase 75 `90ed2a3f` PASS `kicks=2`、`bfa42383` `NO_FASTBOOT` 与 Phase 76 `dda2a811` PASS `kicks=1`、`e8f5f08b` PASS `kicks=2`）：
1. **枚举时间高度确定**：所有 `kicks=1` PASS 的 `dt_to_fastboot_s` 严格落在 `52.177–52.234 s`，所有 `kicks=2` PASS 严格落在 `109.367–109.405 s`，末次 `usbkick` 完成后到出现 `fastboot_objects=1` 延迟仅 **`~30–36 ms`**（Wave 2 新字段实测 `pre_reset_to_reboot_s=2.903 s`、`dt_post_last_kick_s=0.036 s`）。
2. **单次 `NO_FASTBOOT` 可零拔插自救**：累计 2 次 `NO_FASTBOOT`（`a48c628f`、`bfa42383`）在 ABL 超时自动回退原生 Android 后，均通过 `lan-rescue.py --force recover-usb`（`/usb-reset` + 干净 `/reboot`）+ 41–52m 冷静窗于下一次 100% 零物理重插复通（`2/2`）。
3. **工具可观测性补齐**：`usb-attach.py` 已接入 `--auto-uptime` 与 `IOAccessoryManager` 前面板 USB-C 快照及 `pre_reset_to_reboot_s` / `dt_post_last_kick_s`，并在 Wave 2 实机落盘验证。

---

## 五、门禁与后续动作

- **宿主机门禁**：`tools/zizhan/tests/run-wave-tier2-apps15.py`（`5/5`）、`tools/zizhan/tests/usb-attach.py`（全绿）、`tools/zizhan/mac/check-daily-use-host.py`（全绿）、`tools/zizhan/tests/repo-hygiene.py`（全绿）、`porting-record.py check --base origin/main`（全绿）。
- **收尾设备态**：Wave 2 加固回程（`24.031 s`）后已执行最终 1× 干净 `lan-rescue.py reboot`，手机停驻于干净闲置原生 Android 待机态（`usb_state=CONFIGURED`、有线 ADB 在线、`Port-USB-C@6 USB2` 活跃），机内五件套 `fix-phase66-audit-v88-64g` 完好未动。
- **下一明确动作**：
  1. Phase 77 小步闭环两处实机定位的系统收口点：① `ZizhanGpuWindows.h` 将轻量系统 App（`MobileNotes`/`Files`/`Preferences`）归入 `KindLight` 避免 15-App 并发把 `Maps` 挤入 `64 MiB` 槽位，复验 `DU-176` 满贯 `0` 崩溃；② 关闭 `Photos` 「使用密码」锁定开关，复验 `DU-173` 「最近删除」恢复 `+2`；两项均闭环后级联结项 `DU-334` 与 `DU-352`；
  2. 白天用户在场 5 分钟签收：亮场实拍 `PARK-02`（结项 `OBS-11` + `DU-234` 亮场回放终判）与 `M4` 引导菜单落盘决策。
