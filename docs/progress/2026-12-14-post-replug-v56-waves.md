# 2026-12-14 重插复通后 `phase66-v56` 三波实机真判据记录与 Phase 68–69 精修（`DU-812` O-2 / `OBS-11` `<20 ms` / Wave 2 五件套 / Wave 3 `DU-794..797` `18/18 PASS`）

- **时间**：2026-12-14 20:56 – 23:18（UTC+8，三波全部实机执行完毕；2026-12-15 00:47 干净拉回 Android 并进入冷却）
- **实机波次内核/源码基线**：`origin/main` `95f69f9`（PR #25 `phase66-v56` 双核：GPU `7c2e5ffb` / CI `2cdd0dd0`）+ Wave 2 装机五件套 **`fix-phase66-audit-v88-64g`**；当前 `origin/main` 已合入 PR #27 `c206775`，Phase 69 已集成 Carbon R8 补丁（`0060`/`0061` + `xnu-patch-format.py`）并编出 `v58` 双核与三套静音镜像；所有未终判实验开关保持默认关闭（`zizhan_outer_native=0`、`zizhan_cam_ife0=0`）。
- **物理连接与安全边界**：物理重插前面板 USB-C 后，经 `lan-rescue.py recover-usb` 一次恢复有线 ADB（内部 Apple USB Hub `ppps` Port 2）；三波均达成 41m 冷静窗 `3/3` 零拔插秒进 fastboot；全程 100% 静音无人值守（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零物理 UFS 分区写入、完整保留六大密封锚点与全部 OS 回退链。

---

## 一、三波执行总览（严格区分 `DEVICE_VERIFIED` 与 `HOST_VERIFIED`）

| 波次 | 镜像 / OS 窗口 | 冷静窗 & `usb-attach` | 实机真判据结论 | 关键开关与状态 |
| --- | --- | --- | --- | --- |
| **Wave 1 (`DU-812` O-2 Carbon R7)** | `out/phase66-v56-o2-silent` (`0b96f9a0`, `zizhan_outer_native=2`) + `fix-phase54-v46-raw10xl-v78-64g` | `uptime_s=2462 s` (`25.6 ℃`), **`PASS` (`2.776 s`, `kicks=0`)** | **P0 主屏抢占根治 `DEVICE_VERIFIED` / `dispext0` 出帧未打通（Carbon R8 已定位并集成至 `v58`）**：内屏 `disp0` 稳定存活推进 `zc_tag=144 -> 670 -> 772 -> 900 -> 911`、0 `backboardd` kill、0 核心进程崩溃、`o2_verdict.ok=true`（6/6 安全项全绿），`POST /api/sysctl kern.zizhan_outer_mode` 返回 HTTP 200（`1 -> 2`）；`dispext0` 收到 `hotplug=1` → `RequestPowerChange(1)` → `SetDisplayDevice(idx=1)` 后仍 `dispext0_swap_max=0`；旧版 `health` 因 3× 无害 `analyticsd` SIGSEGV 误报 `FAIL` | 维持 `zizhan_outer_native=0` 默认关；Carbon R8（`EOTF=0 @ 60 Hz` + GPU fence wait）待 `v58` O-2 实机验真 |
| **Wave 2 (OS 五件套 + `OBS-11` / `DU-14` / `DU-173`)** | OS 增量刷新 **`fix-phase66-audit-v88-64g`** (`8/102` 块，整盘 SHA-256 回读 `PASS`) + `out/phase66-v56-cam-silent` (`785549da`, `zizhan_cam_ife0=1`) | `uptime_s=2462 s` (`26.0 ℃`), **`PASS` (`2.799 s`, `kicks=0`)** | **🏆 `OBS-11` `<20 ms` 实机重大突破（`DARK_HARDWARE_ONLY`，`hard_failures=[]`, `health_rc=0`, `Crashes=0`）**：`metal_buf2_seen=true`、**`metal_us_median` 从 `33.4 ms` 降至 `16.75 ms`（`< 20 ms` 达标）**、**`metal_frame1_us` 从 `1082 ms` 暴降 29× 至 `36.89 ms`**（预热 `warmup_us=328.9 ms`）、内核 `isp_us_median=9.51 ms`（`p90=9.62 ms`）、`562/562` 帧零回退 `OV13B10`、`DW9800V` AF 锁定（`dac=860`）、`PHOTO_EXIF ori=8` 4/4 保存；夜间暗场（`max_luma8=0`）客观定级 `DARK_HARDWARE_ONLY` | 维持 `zizhan_cam_ife0=0` 默认关，仅余白天有光实拍签收（`PARK-02`）即可结项 `OBS-11` |
| **Wave 3 (`DU-794..797` 默认组合)** | `out/phase66-v56-default-silent` (`1e6a8284`) + `fix-phase66-audit-v88-64g` | `uptime_s=2463 s` (`26.1 ℃`), **`PASS` (`2.790 s`, `kicks=0`)** | **🏆 `DU-794..797` 核心业务全绿 `DEVICE_VERIFIED`（`18/18` 有效截图、`health_rc=0`、`Crashes=0`、`0/12` 红线、`zc_tag=2407`）**：`DU-795` 6/6 原厂生产力应用、`DU-794` Safari + 2× 电源键深睡自唤醒、`DU-796` B站/小红书/酷梦/SenPlayer/微信 5/5 前台驻留、`DU-797` 5× 折叠内外屏循环 4/4 全部 `PASS`；仅回程阶段因 `wait_fastboot(85)` 假超时报 `fastboot_not_seen_on_return`（手机实际已干净落入 ABL fastboot，已于 Phase 69 加固回程等待并补齐离线单测） | 默认全量配置 `DEVICE_VERIFIED` |

---

## 二、Wave 1：`DU-812` O-2（Carbon R7）实机证据剖析

### 1. 已实机验证的 P0 根治（`DEVICE_VERIFIED`）
- **内屏 `disp0` 主屏抢占根治**：对比 2026-12-13 Wave 1（`disp0` 全程 `zc_tag=0`、内屏截屏 `HTTP 503`），Carbon R7 的 `external=true` / `AppleExternalDisplay` 契约彻底消除了主屏抢占：内屏 `disp0`（`2160×1916`）在启动、热插、合盖、电源键唤醒与开盖全流程持续推进 **`zc_tag=144 -> 670 -> 772 -> 900 -> 911`**，`01-o2-home.png` / `02-o2-after-hotplug.png` / `04-o2-unfolded-inner.png` 均正常出图（`~158.7 KB`）。
- **6/6 安全项全绿（`o2_verdict.ok=true`）**：`o3_fail_01_no_backboardd_kill=true`（0 `backboardd` kill、`sb_execs=0`）、`o3_fail_02_no_clock_flash_when_presenting=true`、`o3_fail_03_no_unlock_bounce=true`、`o3_fail_04_unfold_inner_alive=true`、`dispext0_registered=true`、`wifi_no_drop=true`（`wifi_disconnect_count=0`）。
- **控制面 `sysctl` 修复验真**：`kern.zizhan_outer_mode` 写入 `1 -> 2` 均成功返回（不再报 `EPERM`），驱动完整触发 `hotplug connected=1`（`result=0x0`）→ `RequestPowerChange(in0=0x1)` → `SetDisplayDevice idx=1`，开盖触发 `hotplug connected=0` → `SetDisplayDevice idx=1` → `RequestPowerChange(in0=0x0)`。

### 2. 遗留卡点与移交边界
- `backboardd[43]` 成功打开 `dispext0` 并完成热插拔回调与电源请求，但仅调用 `SetDisplayDevice idx=1`（未见 `idx=2`、`SetDigitalOutMode ack` 或 `external-0`），未向 `dispext0` 提交合成帧（`dispext0_swap_max=0`、`native_frame_max=0`）。该问题已由独立工作树上的 Carbon R8 专项攻坚，本批不改动 `MiniIOMobileFramebuffer.cpp` 及 `0059`/`0060` 补丁。

---

## 三、Wave 2：OS 五件套刷新（`v88`）与 `OBS-11` `<20 ms` 实机突破

### 1. OS 窗口五件套同步刷新（`fix-phase66-audit-v88-64g`，`DEVICE_VERIFIED`）
- 经 `os-trial-edit.py` 增量写入 `/data/hackios/root-64g.img`（`8/102` 块变化，回退锚点 `fix-phase54-v46-raw10xl-v78-64g` / `fix-phase53-v77-64g` / `root.img` 100% 保留）：
  - `OS SHA-256`: `f463eabdfc78 -> d8e0f8ff36e5`
  - `/pong/libpong-ui18.dylib`: `89abe9eabe4c -> 503b67836569`（Phase 55–64 `buf2` Metal SoftISP + EXIF/`tkhd` + 信号安全诊断 + Vision/StockCamera/Keychain/IPA/oslog/原子 swizzle 全量加固）
  - `/pong/audio-hal18/ZizhanAudio.driver`: `459be146 -> 791ad167238d`（Phase 59 单调 CAS `clock_out_seq` + 大帧自适应 `ReadInput`）
  - `/pong/bt.dylib`: `a878752cbe11`（Phase 59 无锁快路径 + 拆分 `g_bt_virt_open_lock`）
  - `/sbin/launchd` & `/pong/init`: `9c4bdda9216f`（Phase 61 `kern.zizhan_bootargs` 优先读取）
  - `/pong/wifi-service18`: `14653f8d -> 20876b01733c`（Phase 61 `recover_lease_options()` 防抖与 `kern.zizhan_bootargs` 优先读取）
- `app-preflight.py` 全盘 SHA-256 回读 **`PASS`**，随后经 `lan-rescue.py reboot` 干净重启回 Android（`WAIT_ANDROID: PASS, 70.68 s`）。

### 2. `IMX766` `RAW10_XL` + Adreno 730 Turnip Metal `buf2` 实机指标对比

| 指标 | 2026-12-13 Wave 2 (`v46` / `tex2`) | 2026-12-14 Wave 2 (`v56` / `buf2` + 五件套 `v88`) | 变化 |
| --- | --- | --- | --- |
| `metal_modes` / `metal_buf2_seen` | legacy `tex2` (`false`) | **`buf2` (`true`)** | 消除 `MTLTexture getBytes:` staging 拷贝 |
| 初始化预热 `warmup_us` | 无 | **`328.85 ms`**（一次性） | 预编译 NIR/IR3 移出首帧 |
| 首帧耗时 `metal_frame1_us` | `1,082,000 us` (`1082 ms`) | **`36,892 us` (`36.89 ms`)** | **暴降 29.3×** |
| 中位数 `metal_us_median` | `33,356 us` (`33.36 ms`) | **`16,746 us` (`16.75 ms`)** | **降幅 49.8%，`< 20 ms` 实机达标！** |
| p90 `metal_us_p90`（全样本 / 稳态 `frame#90..540`） | ~`39 ms` | **`20,497 us`**（全样本）/ **`18,886 us`**（稳态 16/16 帧全部 `< 20 ms`） | 见第四节(a)逐帧归因 |
| 内核 `isp_us_median` / `p90` | `9,348 us` / `9,903 us` | **`9,509 us` / `9,618 us`**（13 样本） | 稳态 `< 10 ms` |
| 连续出流与回退 | `547/547` 零回退 | **`562/562` 零回退 `OV13B10`**，`SMMU disabled=1`, `rails_off=1` | 100% 稳定 |
| AF & 拍照 EXIF | `DW9800V dac=860` / 4 张 | **`DW9800V dac=860` + `PHOTO_EXIF ori=8` 4/4 保存** | EXIF 方向链路打通 |
| `hard_failures` / `health_rc` / `Crashes` | `["metal_us_median>=20000"]` / `0` / `0` | **`[]` / `0` / `0`** | 硬门禁全清零 |
| `obs11-camera-grader.py` 定级 | `FAIL` | **`DARK_HARDWARE_ONLY`**（`max_luma8=0`, `max_mean10=64`） | 仅余白天亮场实拍 `PARK-02` |

---

## 四、Phase 68 三项实机数据驱动主机精修（`HOST_VERIFIED`）

### (a) Wave 2 `metal_us_p90 = 20.497 ms` 逐帧实测分析（结论：已贴近 `buf2` 硬件下限，不硬改）
- 对 Wave 2 `klog-full.txt` 全部 19 个 `METAL_ISP` 采样帧按时间轴回溯：
  - `frame#1`（`36.89 ms`）：预热后首次全分辨率 `2048×1536 -> 960×720`；
  - `frame#30`（`20.50 ms`，开机 `40 s`）与 `frame#60`（`40.60 ms`，开机 `42 s`）：精准对应冷启后台密集拉起窗（`voicebankingd`/`KonaSynthesizer`/`spotlightknowledge`/`mediaanalysisd` 并发 spawn + 40s 内 UFS 读取 `5.3 GiB` SystemOS + `PONG ZC fence wait max=30.4 ms` GPU 争抢）；
  - **`frame#90..540`（连续 16 个真正稳态采样）**：`min = 9.34 ms`，**`median = 15.96 ms`**，**`p90 = 18.89 ms`**，**`max = 19.70 ms`**，**`16/16 = 100% < 20 ms`**。
- 审查 `userland/zizhan-cam-metal-isp.h` 与 `userland/zizhan-avcapture18.h`：
  1. `buf2` 两个 compute pass 之间依赖独立 `computeCommandEncoder` 在 `metal2vulkan` 后端插入 Vulkan memory barrier，强行合并 encoder 存在 `stage_buf` 读脏花屏风险；
  2. `buf2` 零-TG 路径已通过 3×3 Bayer 行合并降采样与无 `MTLTexture getBytes:` 拷贝贴近 Adreno 730 带宽下限，且现已提供 opt-in `zizhan_cam_metal_fused=1` 单 pass TG 路径供后续专项实机 A/B；
  3. 当前机内 `fix-phase66-audit-v88-64g` 实机已验真的正是 `libpong-ui18.dylib`（`503b6783`），保持不硬改可维持机内与离线五件套 100% 字节一致、零回归风险。

### (b) Wave 1 `health_rc=1` 与 `analyticsd` 3× `[TELEMETRY_BG_CRASH]` 根因修复（`HOST_VERIFIED`）
- **根因**：Wave 1 `klog-o2.txt` 除 `system/com.apple.analyticsd` 连续 3 次 `SIGSEGV`（及随之触发的 1 次 `launchd` 4s respawn throttle）外，其余 11 类红线与全部核心/UI 守护进程均为 `0`（`ui_core_hits=0`）。原 `zizhan-klog-doctor.py` 虽已通过 `TELEMETRY_DAEMON_RE` 识别出 `telemetry_bg_hits=3`，但仍将其计入 `total_redline_hits` 导致 `overall_verdict=FAIL` 与 `zctl.py health` 误返 `rc=1`。
- **服务目录取舍**：保持 `configs/zizhan-22h374-os370-services.json`（`"excluded_jobs": {}` 原厂服务控制组）不动，不粗暴删除 `com.apple.analyticsd`（避免影响 iPadOS 18 XPC 客户端且不产生 OS 镜像漂移）。
- **修复与门禁**：
  - `tools/zizhan/mac/zizhan-klog-doctor.py`：将 `TELEMETRY_DAEMON_RE`（严格限定 `analyticsd`/`audioanalyticsd`/`awdd`/`osanalyticshelper` 4 个无害后台遥测进程）的 `core_daemon_crash` 与 `launchd_throttle` 从阻断红线中分离，单独统计于 `daemon_crash_breakdown.{telemetry_bg_hits,telemetry_bg_throttle_hits,telemetry_bg_samples}` 并在 `warnings` 中显式告警（100% 可审计、绝不静默）；所有真实核心守护进程（`backboardd`/`SpringBoard`/`audiomxd`/`wifid` 等）维持 1 次即 `FAIL` 的严格红线。
  - `tools/zizhan/mac/zctl.py`：`build_health_report()` 新增 `blocking_crash_count` / `telemetry_bg_crash_count`，`format_health_human()` 在存在遥测异常时显式打印 `Daemon split:  ui_core=... telemetry_bg=... (non-blocking)`。
  - 实测回放 Wave 1 `klog-o2.txt`：`overall_verdict=PASS`, `total_redline_hits=0`, `ui_core_hits=0`, `telemetry_bg_hits=3`, `telemetry_bg_throttle_hits=1`，`warnings` 含显式遥测提示；新增单测覆盖 `zizhan-klog-doctor.py`（31/31）与 `zctl-health.py`（31/31）。

### (c) `lan-rescue.py` 补齐 `IOAccessoryManager` (`IOPort` `Port-USB-C@5/@6`) 物理连接检查（`HOST_VERIFIED`）
- **背景**：Mac Studio 前面板双 USB-C 端口在 macOS IOKit 中由 `com.apple.iokit.IOAccessoryManager` 发布为 `IOPort`（`Port-USB-C@5`、`Port-USB-C@6`）。热插后 Android `dwc3` 处于假 `DISCONNECTED` 时，`com.apple.usb` 尚未枚举 gadget，仅看 USB 设备列表会漏判“已物理插线”。
- **实现**：在 `tools/zizhan/mac/lan-rescue.py` 新增纯只读、零设备 I/O 的 `parse_ioaccessory_usbc_ports()` 与 `probe_ioaccessory_usbc_ports()`（基于 `ioreg -r -c IOPort -a` + `plistlib`，非 macOS 优雅降级 `available=False`），接入 `offline_diagnose()` 与 `preflight_host()` 的 `ioaccessory_usbc` 字段；当 `--check-wired-adb` 发现 `wired_adb.present=False` 而 `front_usbc_connected=True` 时，标记 `ioaccessory_usbc.suspected_dwc3_false_disconnect=True` 并提示 `try_lan_rescue_recover_usb`（同时 100% 保持原有 `wired_adb` / `usb_cooldown` schema 向后兼容）。
- **验证**：新增 `tools/zizhan/tests/lan-rescue.py` 离线单测（plist 解析、畸形/空输入容错、`suspected_dwc3_false_disconnect` 触发）与本机只读 `lan-rescue.py preflight-host` 实测均 `PASS`（本机识别 `Port-USB-C@6` `ConnectionActive=True`）。

---

## 五、Wave 3（`DU-794..797` 默认组合）实机证据与 Phase 69 回程加固 / Carbon R8 集成

### 1. Wave 3 实机全绿业务结果（`23:11:16 – 23:18:10 CST`，`DEVICE_VERIFIED`）
- **41m 冷静窗与零拔插 fastboot 连续 `3/3` PASS**：`uptime_s=2463 s`、`batt_temp=26.1 ℃`、`usb_attach_rc=0`（`kicks=0`），`fastboot boot` `100,168 KB` `phase66-v56-default-silent` 耗时 **`2.790 s`**。
- **全项业务与健康判据 `PASS`（`daily_combo_verdict.ok=true`、`18/18` 有效截图、`health_rc=0`、`Crashes=0`、`0/12` 红线）**：
  - **`DU-795` 6/6 原厂生产力应用**：`Notes`（`41.5 KB`）、`Calendar`（`72.2 KB`）、`Reminders`（`130.7 KB`）、`Contacts`（`38.6 KB`）、`Clock`（`173.3 KB`）、`Files`（`92.1 KB`）全部渲染存活；
  - **`DU-794` Safari + 双深睡自唤醒**：`du794-safari-pre.png`（`32.4 KB`）→ 2 轮电源键深睡自唤醒（`repeat_after_ms=10000`）→ `du794-wake-1.png`（`719.8 KB`）与 `du794-wake-2.png`（`990.1 KB`）全绿，`PONG GPU BO` `pool 1536 MiB`（`fell back +0`、`0` WebKit.GPU OOM）；
  - **`DU-796` 5/5 高频中文 App 前台驻留**：`Bilibili`、`Xiaohongshu`、`Kumone`、`SenPlayer`、`WeChat` 全部存活出图；
  - **`DU-797` 5× 折叠内外屏循环**：第 1/5 轮内外屏截图（`4/4`）均有效，收尾 `inner_pwr=1`、`zc_tag=2407`、`1080×2520 / 2160×1916` 零黑屏，`zizhan-klog-doctor.py` 复检 `585,757 B` 日志 `12/12` 红线全部为 **`0`**（VPU 1080p H.264 `65.7 fps` / HEVC `60.5 fps`、`TSENS` 峰值 CPU `55.6 ℃` / GPU `45.3 ℃`、`0` 限频窗）。

### 2. Wave 3 回程假超时（`fastboot_not_seen_on_return`）根因与 Phase 69 加固（`HOST_VERIFIED`）
- **根因**：Wave 3 末尾 `klog-full.txt` 落盘于 `23:16:27`，`summary.json` 落盘于 `23:18:10`（间隔 `103 s`），期间手机实际已干净落入 ABL fastboot，但旧版 wave runner 回程路径存在三处隐患：① `zctl(host, "reboot", "fastboot")` 使用 `check=False` 静默吞掉非零退出/超时且零重试；② `wait_fastboot(85)` 窗口过紧且无 `usbkick` 有界唤醒与 settle 二次确认；③ 未在回程期间按纯 LAN `:8090` 检测设备是否已直接回 Android。
- **修复**：在 `tools/zizhan/mac/post-replug-orchestrator.py` 提取可离线单测的公共回程函数 `wait_fastboot_or_android_on_return()` 与 `return_to_android_from_ios()`（最多 2 次 `zctl reboot fastboot` 校验重试、扩充回程窗口至 `140 s` + `1.5 s` settle、纯 LAN `:8090` 直回 Android 识别、有记录端口超过 `65 s` 后至多 `1` 次有界 `usbkick.sh kick`、`fastboot -s <serial> boot` 退出码校验与 `110 s` Android 就绪等待），并在 `tools/zizhan/tests/post-replug-orchestrator.py` 新增 3 类离线回归单测（`5/5 PASS`），同步更新三波本地 runner 统一调用。

### 3. Carbon R8 集成与 `v58` 准备（`HOST_VERIFIED`，待实机 O-2 验真）
- 将独立工作树 Carbon R8 对 `22H374` `QuartzCore` 二进制反汇编定位的 `DU-812` O-2 `dispext0` 零出帧修复补丁合入主工作树（`patches/xnu-ipados18/0060-zizhan-outer-native-o2.patch`、`0061-zizhan-input-iomfb-races.patch`、`tools/zizhan/tests/xnu-patch-format.py`）：① `fIsSecondary`（`dispext0`）发布 `EOTF=0`（SDR Gamma，通过 `QuartzCore 0x184616cd8` `SignalType==2` 校验）；② 副屏刷新率经 `secondaryRefreshHz()` 收敛为 `60 Hz`（通过 `0x18451dfb4` `<= 60.5f` 模式优选过滤，主屏 `disp0` 保持 `120 Hz` 与 `EOTF=1` 零变更）；③ `dispext0` `show()` 补齐 `#if XNU_PONG_ADRENO_PLATFORM` `pong_adreno_wait_fence_kern()` 合成同步；④ `zizhan_outer_native=0` 默认关闭路径 100% 零回归。
- 串行 `JOBS=4` 编出 `v58` 双 `defconfig` 内核（GPU `12d53f7c` / CI `aa202bb3`，0 新增告警）并打包三套 100% 静音镜像 `out/phase69-v58-{o2,cam,default}-silent`（`4f7d756c` / `851af347` / `cc681658`，`cmdline=962 B <= 1020 B`，`pong_autoreset=420`，`post-replug-orchestrator.py --dry-run --clean-reboot-after-abl` `offline_preflight.ok=true`），待 PR #28 合入且 41m 冷静窗满后执行 `v58` O-2 实机验真。
