# Phase 74 报告：LAN 自救链零重插复通 + `DU-173`/`DU-234` 实机验收与 `DU-176` Tier 2 / 用户态离线预编

日期：2026-12-15（UTC+8）  
基线：`origin/main` `fc93621`（PR #33 合入后）；本阶段零内核/驱动改动、零 UFS 分区写入、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷（继续保护白天在场签收基线）、100% 静音无人引导（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 用户可见里程碑与实机验真增量（严格区分 `DEVICE_VERIFIED` vs `HOST_VERIFIED`）

| 领域 / 编号 | 级别 | 本阶段实测 / 产出结论 |
| --- | --- | --- |
| **USB/Fastboot 自动化自救链（无需物理重插）** | **`DEVICE_VERIFIED`** | 针对 Phase 73（`14:54 CST`）第 12 次尝试 `NO_FASTBOOT` 后 ABL 自动回退态，未请求物理拔插：先于 `16:49:05–16:49:10 CST` 经局域网 `:8090` 执行 `lan-rescue.py usb-reset`（HTTP 200）+ 干净 `lan-rescue.py reboot`（HTTP 200，刷新 `.zizhan-last-android-reboot`），`16:50:24 CST` 确认全新 Android 上线并严格守候满 41 分钟冷静窗（`uptime_s=2494 s`、`26.2 °C`、`100%`）；随后 **`17:31:30 CST` `usb-attach` 一次 `PASS`**（`1×` 有界 `usbkick`、`dt_to_fastboot_s=52.201 s`、`seen_fastboot_objects=true`），`fastboot boot` **`2.701 s`** 一次秒进（累计零拔插 **`12/13`**），Phase 69 加固回程 **`23.185 s`** 一次拉回原厂 Android，收尾再行 1× 干净 `lan-rescue.py reboot` 稳定待命（`17:38:57 CST` `uptime_s=76 s`、`100%`、`33.0 °C`）。 |
| **`DU-234`（前后置双轨录像 `tkhd` 旋转复核）** | **`DEVICE_VERIFIED`** | 原版 `Camera.app` 100% 静音实机录出 **2 段前后置双轨 `.mov`（`codec=sw-mjpeg-lpcm-passthrough`）**：后置 1× 主摄（`lens=1`：`1,063,091 B`, `40` 帧, `194,760` 48 kHz LPCM 样本, `drift_ms=67`）与前置 `IMX596`（`lens=2`：`892,865 B`, `42` 帧, `199,505` 样本, `drift_ms=67`），`video_fail_count=0`，两段 `0:04` 视频均成功入库 `Photos.app`（`10b-photos-grid.png` 目视可见）；同轮 9/9 `PHOTO_EXIF` 实证 `ori=8, lid=0, win_ori=1`（对应 Phase 57 `tkhd rot_deg=270, mirror=0`）；`health_rc=0`（`ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`, `sb_execs=0`, `zc_tag=6,687`, `BO pool 1536 MiB peak 957 fell back +0`, `metal_oom_count=0`）、`klog-doctor PASS` **`0/12` 红线**（`1,427,692 B`）。注：本次为暗场平放测试且显式 `VIDEO tkhd` klog 字段随 Phase 73 离线候选尚未刷入机内 OS，故诚实定级 `DEVICE_VERIFIED`（待亮场目视点开最新前后置回放正立后结项 `DONE`）。 |
| **`DU-173`（10× 混合连拍 + `Photos.app` 删除/恢复）** | **Part A `DEVICE_VERIFIED` / 整体维持 `IN_PROGRESS`** | **Part A 实机全通**：原版 `Camera.app` 单波次连续完成 **11× 混合拍录**（9 张三摄照片：`1x`×6 + 前置×2 + `0.6x`×1，`photo_album_err_count=0`，9/9 `PHOTO_EXIF ori=8` + 2 段前后置双轨录像，`video_fail_count=0`，`metal_oom_count=0`），`OPEN_PHOTOS requested saved=9 videos=2`（`ls_ws=1`）并成功打开 `Photos.app` 展示 `40个项目`。<br>**Part B 精准定界（纯脚本 UI 坐标偏移，零 iOS/内核缺陷）**：目视截屏确认进入「选择」模式后 iPadOS 18 图库网格向下平移至 `y=580..875`，脚本旧坐标 `row1_y=383` 落在顶部黑边留白区导致 `selected_count=0`；侧边栏「最近删除」贴底 `y=928` 点击受底边偏移落入上方「已隐藏」。已在本轮同步修复脚本坐标、侧边栏安全滚动及 `analyticsd` 非阻断判决口径并补单测（`4/4 PASS`），下波次即可一键闭环 Part B。 |
| **`DU-176`（`U-04 Tier 2` `10,207 MiB` + 15 App 驻留）** | **`HOST_VERIFIED`（维持 `TODO`）** | 离线打包 100% 静音 `out/phase74-v59-tier2-silent`（`zizhan-tier2`, `zizhan_mem_tier=2`, `cmdline=980 B <= 1020 B`, `ADT=642,392 B`, `pong_autoreset=420`, `--dry-run rc=0`），新增可复用单波次脚本 `tools/zizhan/mac/run-wave-tier2-apps15.py` + 单测（`4/4 PASS`，接入 `check-daily-use-host.py` 与 `WAVE_CATALOG`），随时可在 `DU-173` 后一键上机。 |
| **Phase 73 `libpong-ui18.dylib` 预编译 & `Metal2Vulkan` 离线构建评估** | **`HOST_VERIFIED`** | 离线编出 4K 页签名 `libpong-ui18.dylib` 候选（含 Phase 73 后台 `Camera` 零 OOM 与 `VIDEO tkhd` 日志，SHA-256 `99b88009350a…`，`588,160 B`，CodeDirectory `pageSize=4096`，`nm -gU` 导出符号与在役 `503b6783` 100% 一致，`stock-camera18.py` 3/3 + `avcapture18.py` 1/1 PASS，未刷入机内 OS）；完成 `Metal2Vulkan` + `0023-zizhan-oom-trim-retry.patch` 只读可构建性评估（工具链与 `PongMetalFrontend.o` `9a9b428c` 就绪，明确记录纯离线缺少外部 `steelbrain/metal2vulkan` 源码树与 `turnip` 产物）。 |

### 2. 工程 / 工具 / 文档增量
- 新增 `tools/zizhan/mac/run-wave-tier2-apps15.py` 与 `tools/zizhan/tests/run-wave-tier2-apps15.py`（`4/4 PASS`），接入 `tools/zizhan/mac/check-daily-use-host.py` 与 `tools/zizhan/mac/daily-use-regression.py`（`WAVE_CATALOG` 新增 `wave-phase74-tier2-apps15`）。
- 增强 `tools/zizhan/mac/lan-rescue.py`：新增 `recover-usb --force` 可选开关（默认行为不变），在 ABL 自动回退后即便 wired ADB 可见也能一键执行 `/usb-reset` + `/reboot` 并刷新 `.zizhan-last-android-reboot`（`tools/zizhan/tests/lan-rescue.py` 新增强制路径单测 `PASS`）。
- 加固 `tools/zizhan/mac/run-wave-cam-burst-photos.py` 与单测（`4/4 PASS`）：对齐 Phase 68 `Daemon split: ui_core=0 telemetry_bg=... (non-blocking)` 口径、修复 iPadOS 18 `Photos.app` 选择模式网格选图坐标（优先使用 `11-photos-select-mode.png` OCR 徽章定位 + 实测满行 `y=830/635` 回退）以及侧边栏「最近删除」贴底（`cy > 850`）先安全滚动再点击。

---

## 二、目标 1：自动化自救链与 41 分钟干净冷静窗实证

1. **发现的真实工具边界**：`16:48:52 CST` 首次调用 `lan-rescue.py recover-usb` 时，因手机已由 ABL 自动退回 Android 且 wired ADB 可见，`recover-usb` 按既有逻辑返回 `{"ok": true, "step": "already_visible"}`，未触发 `/usb-reset` 与 `/reboot`。
2. **立即执行完整局域网自救链**：
   - `16:49:05 CST`：`lan-rescue.py usb-reset` → HTTP 200 (`usb_reset_scheduled`)；
   - `16:49:10 CST`：`lan-rescue.py reboot` → HTTP 200 (`rebooting_android`)，刷新 `.zizhan-last-android-reboot`；
   - `16:50:24 CST`：纯只读 LAN `:8090` 确认全新干净 Android 上线（`uptime_s=25 s`, `batt_pct=100`, `27.1 °C`, `usb_state=CONFIGURED`, `udc=a600000.dwc3`）；
   - `16:50–17:31 CST`：采用自包含只读 LAN `:8090` 子进程每 60 s 守候（期间零 ADB 轮询），于 `17:31:06 CST` 达到 `uptime_s=2468 s`、`26.2 °C`、`100%`；
   - `17:31:16 CST`：满窗后复核 `adb devices -l`（在线）、`uhubctl -l 8-3`（Port 2 `0503` 高速连接）、`IOAccessoryManager`（`Port-USB-C@6` `connection_active=true`）与 `lan-rescue.py --auto-uptime --check-wired-adb preflight-host`（`ok=true`, `handoff_consistency 40/40`, `usb_cooldown.recommended_action="ready"`）。
3. **结论**：自救链 + 满 41m 冷静窗完全清除了 Phase 73 的 `NO_FASTBOOT` 瞬态，随后 `usb-attach` 一次成功，免除人工物理重插。为避免后续再次因 `already_visible` 短路遗漏重启，本轮已为 `lan-rescue.py recover-usb` 补齐 `--force` 选项。

---

## 三、目标 2：冷静窗纯主机离线高价值交付

### 3.1 `libpong-ui18.dylib` 离线预编译与验证（`HOST_VERIFIED`，零设备写入）
- 沿用 `userland/build-ipados18.py:compile_ui` 完全一致的 `arm64-apple-ios18.0 -Os -fblocks -dynamiclib -Wall -Wextra -Werror -Wl,-no_fixup_chains` 与 `codesign --force --sign - --pagesize 4096` 配方，在独立目录离线编出包含 Phase 73 `Camera` 后台零 OOM 修复与 `VIDEO tkhd` klog 的新候选：
  - 产物尺寸：`588,160 B`，SHA-256 前缀：`99b88009350a…`；
  - `codesign --verify --strict` 通过，Mach-O `LC_CODE_SIGNATURE` CodeDirectory `pageSize=4096` 实测确认；
  - `nm -gU` 导出符号与机内在役 `503b6783` **完全一致（空 diff）**，二进制内确认包含 `zizhan_cam_ci_qr=0` 与 `ZIZHAN_STOCK_CAMERA: VIDEO tkhd rot=%d mirror=%d lid=%d win_ori=%ld lens=%d`；
  - `tools/zizhan/tests/stock-camera18.py`（3/3 含 iOS 18 arm64 `-Werror`）与 `tools/zizhan/tests/avcapture18.py`（C+ObjC ASan/UBSan）全绿 `PASS`；
  - 在役备份 `503b6783` 与机内 OS 窗口 `fix-phase66-audit-v88-64g` 均原封未动。

### 3.2 `Metal2Vulkan` + Phase 65 `0023-zizhan-oom-trim-retry.patch` 离线可构建性只读评估
- **本机已就绪项**：
  - `rustc 1.99.1` / `cargo 1.99.1`（满足 `build-pong-metal-bridge.py` 要求 `rust-version="1.98"`），`rustup target` 已装 `aarch64-apple-ios`，`~/.cargo/registry/cache` 存有 290 个 crate 缓存（含 `ash-0.38.0+1.3.281.crate`）；
  - Xcode iPhoneOS SDK 交叉编译链可用，已离线编出 `PongMetalFrontend.o`（`397,680 B`，SHA-256 `9a9b428c…`，`-Werror` 0 告警），`tools/zizhan/tests/p0-upstream-gpu.py` `PASS`；
  - 仓库内 `patches/metal2vulkan/0008..0023`（含 Phase 65 `0023-zizhan-oom-trim-retry.patch`）齐全且已在 `scripts/build-pong-metal-bridge.py` 注册。
- **纯离线缺口（有界定论，不打转）**：
  - `scripts/build-pong-metal-bridge.py --translator <path>` 需要上游 `steelbrain/metal2vulkan` 固定 commit（`624bab3918de5b978e1101517abca2b4fa426565`，`development` 分支，且预合入上游 NativeMetal bridge 补丁），以及 `build-pong-metal-plugin.py` 所需的 `libvulkan_freedreno.dylib`；
  - 本机工作区无 `work/gpu` 与 `.cache/gpu-reference/metal2vulkan` 源码树（`work/research-20261113/sources/steelbrain/metal2vulkan` 仅存 `README.md`，无 `crates/`）。因此纯离线环境下暂不强行重编 `PongMetalBridge.dylib`；且因 Phase 73 用户态 `libpong-ui18.dylib` 已从源头消除后台 `Camera` 27,720 帧与 QR 中间纹理泄漏，不阻塞当前任何用户可见主线。

### 3.3 `DU-176`（`U-04 Tier 2` `10,207 MiB` + 15 App 驻留）离线静音镜像与复用脚本
- 基于既有 `v59` GPU 核（`783e41b1`）与 Tier 2 `DarwinBoot24.efi`（`83b1c5d8b56c`，含 `zizhan_mem_tier=2`）离线打包 100% 静音镜像 `out/phase74-v59-tier2-silent/pong-xnu-initial.img`：
  - SHA-256：`556a5c65dd01…`，`memory_profile=zizhan-tier2`，`cmdline=980 B <= 1020 B`，`ADT=642,392 B`，`pong_autoreset=420`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1`，默认开关保持 `zizhan_outer_native=0`/`zizhan_cam_ife0=0`；
  - `daily-use-regression.py --mode daily --require-silent-bootargs --dry-run` `rc=0`，`run-wave-tier2-apps15.py --dry-run` `DRY_RUN OK`。
- 新增 `tools/zizhan/mac/run-wave-tier2-apps15.py` + `tools/zizhan/tests/run-wave-tier2-apps15.py`（`4/4 PASS`）：强制校验 `zizhan-tier2` + 静音门禁 + 41m 冷静窗 + 15 款应用驻留与 5 款重型应用前台回切 + klog 解析（`managed_mib >= 10200`、`slot_reject=0`、`BO fell_back=0/scattered=0`、`SMMU fault=0`）+ `klog-doctor 0/12` + Phase 69 纯内存回程。

---

## 四、目标 3：1× 实机验收 `DU-173` + `DU-234` 完整数据与目视核验

- **引导与回程**：`17:31:30–17:36:41 CST`，镜像 `out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`, `v59` GPU 核，100% 静音，`pong_autoreset=420`），机内 OS `fix-phase66-audit-v88-64g`。
  - `usb-attach`: `PASS`（`kicks=1`, `dt_to_fastboot_s=52.201 s`, `seen_fastboot_objects=true`），`fastboot boot` **`2.701 s`**；
  - Phase 69 加固回程：`return_android_ok=true`（`via=fastboot_stock_boot`, `return_reboot_attempts=1`, **`23.185 s`** 拉回原厂 Android）；
  - `17:36:53 CST` 执行 1× 干净 `lan-rescue.py reboot`，`17:38:57 CST` 只读 LAN `:8090` 确认 cool idle Android 在线（`uptime_s=76 s`, `100%`, `33.0 °C`, `usb_state=CONFIGURED`）。
- **相机与双轨录像实机指标（`klog-cam-burst-photos.txt`, `1,427,692 B`）**：
  - 11× 混合拍录：`photo_saved_count=9`（`lens=1`×6、`lens=2`×2、`lens=4`×1，`photo_album_err_count=0`，9/9 `PHOTO_EXIF ori=8, lid=0, win_ori=1`）+ `video_saved_count=2`（后置 `1x` `1,063,091 B / 40 帧 / 194,760 PCM / drift 67 ms`；前置 `IMX596` `892,865 B / 42 帧 / 199,505 PCM / drift 67 ms`，`video_fail_count=0`）；
  - 系统健康：`health_rc=0`（`verdict=PASS`, `ui_core=0`, `telemetry_bg=3` 非阻断 `analyticsd`, `sb_execs=0`, `rollbacks=0`, `zc_tag=6,687`, `BO pool 1536 MiB peak 957 fell back +0 scattered +0`, `metal_oom_count=0`），`klog-doctor PASS` **`0/12` 红线**；
  - 截屏目视核验：`04-cam-rec-1x-active.png`（红条 `REC 1.4s · 1x 主摄 · 15 帧`）、`07-cam-rec-front-active.png`（红条 `REC 1.4s · 前置自拍 · 15 帧`）、`10b-photos-grid.png`（`40个项目` 网格底部新增两段 `0:04` 视频）、`11-photos-select-mode.png`（确认网格下移至 `y=580..875`）、`15-photos-sidebar.png` / `16-photos-recently-deleted.png`（确认贴底 `y=928` 点击偏移落入「已隐藏」）、`21/22`（`Photos.app` 视频回放器正常播放无崩溃）、`23-final-home.png`（桌面正常）。
- **脚本闭环修复与真实回放**：修复 `run-wave-cam-burst-photos.py` 3 处问题后，将本次实机 `summary.json` + `doctor.json` 回放通过新判决器，输出 `du173_burst_only_ok=true`、`du234_ok=true`、`zero_redline_and_zero_crash_ok=true`、`du173_full_ok=false`（诚实反映 Part B 删除/恢复待下波次复跑）。

---

## 五、本机门禁与后续动作

- 宿主机全套验证：`check-daily-use-host.py`（含新增 `run-wave-tier2-apps15.py` `4/4`、更新后的 `run-wave-cam-burst-photos.py` `4/4`、`lan-rescue.py` `--force`、`daily-use-regression.py` `15/15`、`phase65-audit.py` `10/10`）、`repo-hygiene.py`（`5/5`）、`porting-record.py check --base origin/main` 全绿通过。
- 下一明确动作：
  1. **白天在场 5 分钟签收**（机内五件套 `fix-phase66-audit-v88-64g` 完好未动）：亮场实拍 `PARK-02`（结项 `OBS-11` + `DU-234` 亮场回放终判）与 `M4` 引导菜单落盘决策；
  2. **下一无人在场静音波次**：① 复跑已修正坐标的 `run-wave-cam-burst-photos.py` 闭环 `DU-173` Part B 删除/恢复；② 一键运行 `run-wave-tier2-apps15.py`（`out/phase74-v59-tier2-silent`）闭环 `DU-176`；③ 待白天签收完成后择机将离线 4K 签名 `libpong-ui18.dylib`（`99b88009`）刷入 OS 窗口实机验真 Phase 73 后台 `Camera` 零 OOM。
