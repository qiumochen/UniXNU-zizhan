# Phase 98D 实机报告：22H374 `'cfsz'` 静态破译 + 最小可逆 `userland/` 帧长契约落地 + `OBS-17`/C2 单波次实机一击打通 `StartIO`

日期：2026-12-18（UTC+8）  
基线源码：`origin/main` `b7eb53f`（PR #63 候选分支 `wip/2026-12-18-phase98d-fsiz-contract`）  
内核镜像：冻结 `v63` 100% 静音核 `out/phase89-v63-obs15-16-silent/pong-xnu-initial.img`（`b8bfc3e9085573a6`，`cmdline=961 B`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，零 `drivers/` 改动，零在场有声包）  
机内 OS 窗口：单窗口增量刷入 **`fix-phase98d-fsiz-contract-v97-64g`**（`OS b7e1029501f3`，仅 `5/102` 增量块，整盘 SHA-256 回读 **`PASS`**；`libpong-ui18.dylib 0374bf161ed0`、`ZizhanAudio.driver f0d2e5e02ddc`，`/pong/init ad00613c46c3` 保持原封未动）

---

## 一、22H374 静态核查结论（`CoreAudio` / `AudioToolbox` / `MediaExperience` 反汇编 + Phase 95 vs 98C 对照）

1. **`'cfsz'`（`0x6366737a`）真实语义实锤为 `kAudioDevicePropertyCalculateBufferFrameSize`**：
   - `22H374` `CoreAudio` 符号与字符串证实：`HALS_PlugInDevice::HasProperty`/`GetPropertyDataSize`/`GetPropertyData` 将 `'cfsz'`（4 字节 `UInt32` 只读属性，接收可选 4 字节 `UInt32` qualifier 表示期望帧数）透传给 `AudioServerPlugIn`。
   - 调用链实锤：`HALS_IOContext_Legacy_Impl::SetBufferFrameSize(req)` → `_GetDevicesDesiredIOBufferFrameSize(req)` → `GetDevicesDesiredIOBufferFrameSize_EngineHelper(&out, engine, req)` → `HasProperty('cfsz')` / `GetPropertyData('cfsz', qs=4, q=&req)`，再经 `[min_frames, CalculateMaximumIOBufferFrameSize()]` 夹逼（上限 `min(floor(ZeroTimeStampPeriod * 0.375), 4096.0) = 4096.0`，因 `ZIZHAN_AUDIO_RING_FRAMES = 65536`）。
   - `CoreAudio` 中 `'fsiz'`（`kAudioDevicePropertyBufferFrameSize`）与 `'fsz#'`（`kAudioDevicePropertyBufferFrameSizeRange`）由 `HALS_IOContext` 承载（`HALB_Info::IsIOContextProperty`），这解释了为何 `id=35`/`id=72`（`Codec`）此前读 `'fsiz'` 为 `0`，而 `id=61`（`VirtualAudioDevice_Default`）与 `id=71`（`VAD [vdef] AggDev 2`）在 `Codec` 缺 `'cfsz'`（报 `2003332927 / 'who?'`）时被 `mediaplaybackd`/`WebKit.GPU` 直接抬升至 `4096`（`85.33 ms`）且不再回落。
2. **Phase 95（`5× StartIO PASS`）vs Phase 98C（`0 StartIO` + `18× -66681`）精确差异**：
   - Phase 95 `T0` 先启 `bili-universal` 时，`id=61`/`id=71` 处于默认 `fsiz=1024`（`21.33 ms`），跨 `T0–T3` 全部 `5× StartIO PASS` 且每轮 `frames / write_mix ≈ 1022`（精确 `1024` 帧模式）；
   - Phase 98C 在冷启 `bili-universal` 前经 `Safari`/`mediaplaybackd` 后 `id=61`/`id=71` 永久跃升至 `fsiz=4096`（`io_ms=85.33`），随后 `WebKit.GPU` 与 `bili-universal` 均 `0 StartIO` + `18× AudioQueueStart rc=-66681`（`3046..3102 ms`）。

---

## 二、最小可逆 `userland/` 因果干预与纯主机门禁（`HOST_VERIFIED`，`zizhan_fsiz_fix=0` 一键回滚）

1. **A（`userland/ZizhanAudioVdefGuard.h` + `userland/ZizhanAudioPlugIn.c`）**：
   - 补齐 `kDevice` 帧长契约（默认开启，`zizhan_fsiz_fix=0` 一键回退到 Phase 98C 行为）：
     - `'cfsz'`（`kAudioDevicePropertyCalculateBufferFrameSize`）：只读 `UInt32`，读取 4 字节 qualifier `req` 并经 `zizhan_hal_calc_buffer_frame_size(req, cur, true)` 合法协商收敛到 `[256..1024]`（从源头阻止聚合设备跳升至 `4096`），去重记录 `ZizhanAudio HAL: cfsz query req=%u reply=%u pid=%d`；
     - `'fsiz'`（`kAudioDevicePropertyBufferFrameSize`）：可读写 `UInt32`（默认 `1024`，校验 `[256..4096]` 并通知 `PropertiesChanged`，日志记录 `ZizhanAudio HAL: fsiz set req=%u prev=%u cur=%u pid=%d`）；
     - `'fsz#'`（`kAudioDevicePropertyBufferFrameSizeRange`）：只读 `AudioValueRange { 256.0, 4096.0 }`。
   - 在 `zizhan_hal_dump_and_guard()` 串行守卫中：将 `s->fsiz` 混入 FNV-1a 状态哈希以捕捉帧长跳变，并通过 PAC 安全的 `dlsym(RTLD_DEFAULT, "AudioObjectSetPropertyData")` + `ZIZHAN_STRIP_PAC_FN` 在空闲态（`gIoUsers == 0 && gStartIOInFlight == 0`）对任意非 `Codec` 设备且 `fsiz > 1024` 执行兜底复位 `1024`（`ZizhanAudio HAL: fsiz_reset dev=%u uid=%s pre=%u st=%d post=%u`）。
2. **B（`userland/zizhan-audio-session18.h` + `userland/ui_compat18.c`）**：
   - 在顶层非 `0x20000000` 预热的 `AVAudioSession setActive:YES` 之前（`drain_vdef` 之后，受 `zizhan_fsiz_fix=0` 门控），若当前 `IOBufferDuration > 0.030`（`> 1440` 帧 / `4096` 模式），主动调用 `[session setPreferredIOBufferDuration:(1024.0 / 48000.0) error:&ioErr]` 并记录 `ZIZHAN_AUDIO_SESSION: %s pref_io_reset pre_ms=%.2f target_ms=21.33 ok=%d err=%ld post_ms=%.2f`。
3. **纯主机单测与 4K 签名交叉编译全绿**：
   - 扩展 `tools/zizhan/tests/zizhan-audio-plugin.py`（`'cfsz'/'fsiz'/'fsz#'` 契约 + `fsiz_reset` 门控 ASan/UBSan + iOS 18 arm64 bundle `-Wall -Wextra -Werror -Werror=misleading-indentation`）与 `tools/zizhan/tests/zizhan-audio-session18.c`（`zizhan_audio_should_reset_io_buffer_before_activate` ASan/UBSan）；
   - 全套件 PASS：`zizhan-audio-plugin.py`、`zizhan-audio-session18.py`、`repo-hygiene.py`（5/5）、`check-daily-use-host.py`（含 5 套 INFRA-APP 套件）、4K 签名 `os-trial-edit.py --dry-run`（`ok=true`）与 `run-wave-delivery-gate.py --dry-run`（`ok=true`）。

---

## 三、100% 静音单波次实机验真（`wave-phase98d-v63-v97-delivery-gate`，`20:05 – 20:11 CST`）

### 3.1 USB / 冷静窗 / 回程

- 单窗口增量刷入 `fix-phase98d-fsiz-contract-v97-64g`（`5/102` 块，整盘回读 `PASS`）后自动 `1× lan-rescue.py reboot` 并安静等待满 **`41.9 min`** 冷静窗（`preflight-host`：`uptime_s=2514 s`、`last_heavy_adb_age_s=2567.3 s`、`safe_for_fastboot_without_replug=true`、`wired_adb_present=true`、`consecutive_no_fastboot_count=0`）。
- 前置 USB-C：`usb-attach-83905430.json` **`PASS`**（`kicks=0`、`dt_to_fastboot_s=14.728 s`、`fastboot boot 2.735 s`，累计 `19/22`）；回程 `return_to_android_from_ios()` **`22.615 s (kicks=0)`** + 自动 `1× lan-rescue.py reboot`，于 `20:12 CST` 干净上线原厂 Android（`uptime_s=22 s`、`100%`、`34.1 °C`、`usb_state=CONFIGURED`、有线 ADB 在线）。

### 3.2 🔥 历史性突破：`OBS-17` / C2 核心音频链路实机一击转绿（Phase 98C vs 98D A/B 对照）

| 指标 | Phase 98C（基线 `v96-64g`） | Phase 98D（本轮 `v97-64g`） | 变化 |
| :--- | :--- | :--- | :--- |
| 开机 `'cfsz'` 协商 | `selector=cfsz error=2003332927 ('who?')` | **`L3618: cfsz query req=1024 reply=1024 pid=0`** | **报错清零** |
| 全程 `id=61`/`id=71` `fsiz` | `L19104` 永久跃升 **`1024 -> 4096`** | **全程恒定 `fsiz=1024`**（零跳变 `4096`；`fsiz_reset=0`, `pref_io_reset=0`） | **根源阻断 4096 跳变** |
| Safari 阶段 HAL `StartIO` | `0 StartIO` | **`session=3 StartIO PASS`**（`frames=814,560`, `write_mix=799`, `starved=0`） | **打通 `StartIO`**（详见 3.4 注） |
| **`14-App + Safari` 后原生 B 站 `AudioQueueStart`** | `18× rc=-66681`（`dt_ms=3046..3102`, `io_ms=85.33`） | **`2/2 rc=0`（`dt_ms=406 ms / 0 ms`），`0× -66681`** | **从 `18×` 归零！** |
| **`14-App + Safari` 后原生 B 站 PCM** | `0 StartIO`, `0` 帧, `4` 对 `decode clock` 停摆 | **`session=4 PASS`: `nonzero=1,197,446`, `max_lr=11318/11318`, `starved=0`, `write_mix=1,496`, `0` 停摆** | **彻底转绿！** |
| 后续阶段 `StartIO` | 仅锁屏 `session=3` `4,802` 帧 | **`session=5/6/7` 连续 `3× StartIO PASS`**（各 `10,092` 帧 `max_lr=1066/1066`, `write_mix=155`） | **全链路畅通** |
| **`zizhan-audio-timeline.py` 诊断** | `cold_startio_blocked` (`playback_pass=0`) | **`startio_healthy`**（**`playback_startio_pass=4, stereo=4, max_nonzero=1,197,446, starved=0`**） | **彻底转绿！** |

### 3.3 全功能与门禁核验明细

| 核验维度 | 结果 | 实测摘要 |
| :--- | :---: | :--- |
| **`18/18` 应用启动与切屏** | **PASS** | `18/18` 非黑屏、`18/18` 进程拉起、`18/18` 切屏差分通过（`xhs` 1 击清弹窗、`wechat` poll2 PASS） |
| **原生 B 站音画全链路（`bilibili_av`）** | **PASS** | `2/2` 正立运动（`max_diff=13.268`, `upright=true`）+ **真立体声 PCM `PASS`（`session=4`, `nonzero=1,197,446`, `max_lr=11318/11318`）** |
| **`audio_timeline` 音频时间线** | **PASS** | **`startio_healthy`**（`bindfs_ok=true`, `hal_loaded=true`, `mode=builtin-codec`, `playback_startio_pass=4`, `start_probe_ok=2/2`, `err_66681=0`, `decode_clock_stall_pairs=0`） |
| **Safari 画面与音频阶段（`safari_av`）** | **画面 PASS / 音频 `nonzero=0`（脚本双悬浮条未点到解静音）** | 画面 `2/2` 运动（`max_diff=121.195`, `webkit_media_hits=139`）+ HAL **`session=3 StartIO PASS (write_mix=799)`**；因双悬浮条误判 `bar_hidden` 致网页留在 `Ambient`（见 3.4） |
| **`Camera -> Photos`** | **PASS** | `viewfinder=true`、`thumb_updated=true`、`photos_opened=true (camera_thumb)`、`stage_photo_exif_count=1` |
| **外屏折合与深睡唤醒（`OBS-01`）** | **PASS** | `outer_ok=true`（2/2 540×1260 外屏时钟）、`sleep_wake_ok=true`、`saved_max=2047` |
| **`zizhan-klog-doctor.py --strict`** | **PASS** | `0/13` 红线失败（`klog=2,666,900 B dropped=0`, `audio_hal.status=OK`, `BO peak=957/1536 MiB fell_back=0`, `DHCP ack 3259 ms direct`, `BT fail=0`, `VPU 170 帧`, `PRM 42 + dry=1`） |
| **`zizhan-crash-triage.py`** | **PASS** | `rc=0, total=3, blocking=0`（3 条均为非阻断 `analyticsd`） |
| **`delivery_gate_verdict` / `audit`** | **诚实记 `FAIL`（仅剩 1 项网页解静音脚本项）** | `reasons=["safari_stage_audio_pcm_missing:nonzero=0"]`；`out/` 冻结校验 `PASS (unauthorized=0)` |

### 3.4 关键截图逐帧目视与唯一剩余项精确定位

- **Safari（`shots/02-safari-03-play-t2.png`、`02-safari-04-play-t3.png`、`02-safari-08-unmuted.png`）**：
  - `02-safari-04-play-t3.png` 清晰显示播放器左下角同时叠出两条提示条：上方「登录 免费享高清视频 [试看30秒]」（`y≈490`）与下方「已静音开播 点击恢复音量」（`y≈547`）。
  - `run-wave-delivery-gate.py` 估算点击 `(194, 521)` 落偏后返回 `post_speaker_state="bar_hidden"`，因脚本仅对 `"muted"` 而未对 `"bar_hidden"`（且 `webkit_playback_hits=0`）二次触发 `_tap_speaker_with_hover_fallback()`，导致网页播放器停在静音 `AVAudioSessionCategoryAmbient`（`webkit_playback_hits=0`），故 HAL `session=3` 虽已 **`StartIO PASS (write_mix=799)`** 却只收到全零静音流。这属于测试脚本解静音兜底缺口，**并非音频 HAL/C2 故障**。
- **Bilibili（`shots/03-bili-05-play-t3.png`）**：1080×958 正立全彩《PVZ 融合版 4.2》流畅播放，与 `session=4` 1,197,446 帧真立体声 PCM 严格同步。
- **Camera → Photos（`shots/04-cam-03-photos-via-thumb-retry.png`）**：经缩略图跳入原版 `Photos.app`（左上角 `◀ 相机` 到位）。
- **外屏与深睡唤醒（`shots/05-fold-1-outer.png`、`05-sleep-post-wake.png`）**：540×1260 外屏时钟（`12-18`, `20:10`, `100%`）与唤醒桌面清晰无残影。

---

## 四、结论与下一步

1. **`OBS-17` / C2 核心根因实机彻底攻克**：补齐 `ZizhanAudioPlugIn.c` 的 22H374 `'cfsz'`（`kAudioDevicePropertyCalculateBufferFrameSize`）/`'fsiz'`/`'fsz#'` 帧长契约及空闲复位守卫后，彻底消除 `fsiz: 1024 -> 4096` 永久跳变，`14-App + Safari` 后冷启原生 B 站 `AudioQueueStart` 从 `18× rc=-66681` 清零为 `2/2 rc=0`，真立体声 PCM `1,197,446` 帧（`max_lr=11318/11318, starved=0`），`audio-timeline` 转为 **`startio_healthy`**（`playback_startio_pass=4`）。
2. **严守交付冻结红线**：本单严禁打包任何 `*-attended` 在场有声包。下一步只需极小纯主机补丁加固 `run-wave-delivery-gate.py` 中 `muted_toast` 点击后 `post_speaker_state == "bar_hidden"` 且 `webkit_playback_hits == 0` 时的二次解静音兜底，即可直接启动独立 **Carbon 全功能交付回归门禁 #4**（验证双全绿 `DELIVERY_GATE_PASS` 后方可解冻交付）。
