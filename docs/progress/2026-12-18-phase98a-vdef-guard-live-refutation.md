# Phase 98A 实机报告：落地 Carbon R13 `'vdef'` 守卫与路由探针、100% 静音单波次精确证伪与 Carbon R14 交接

日期：2026-12-18（UTC+8）  
基线源码：`origin/main` `4e908c9`（PR #60 候选分支 `wip/2026-12-18-phase98a-vdef-prewarm-guard`）  
内核镜像：冻结 `v63` 100% 静音核 `out/phase89-v63-obs15-16-silent/pong-xnu-initial.img`（`b8bfc3e9085573a6`，`cmdline=961 B`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，无 `zizhan_audio_prewarm=2`，零 `drivers/` 改动，零在场有声包）  
机内 OS 窗口：单窗口增量刷入 **`fix-phase98a-vdef-guard-v94-64g`**（`OS 851ffb1a95a0`，仅 `5/102` 增量块，整盘 SHA-256 回读 **`PASS`**；`libpong-ui18.dylib 4ef79df4394e`、`ZizhanAudio.driver 552e097bd978`，`/pong/init ad00613c46c3` 保持原封未动）

---

## 一、改动与纯主机门禁（`HOST_VERIFIED`）

1. **改动 A（`userland/ZizhanAudioVdefGuard.h` + `userland/ZizhanAudioPlugIn.c`，默认开启，`zizhan_vdef_guard=0` 一键回滚）**：
   - 在 `audiomxd` 内通过 `dlsym(RTLD_DEFAULT, ...)` 解析 `AudioObjectGetPropertyData` / `AudioDeviceStop`，在非 `ptrauth_calls`（`arm64`）路径下剥离高 17 位 PAC 位（严禁覆写 DSC `__AUTH` GOT）；
   - 在独立串行队列 `gVdefGuardQueue` 实现 `zizhan_vdef_drain_if_idle()`（受 `gIoUsers == 0 && gStartIOInFlight == 0` 保护，绝不在 `StopIO` 持锁栈内同步调用），解析 `CFSTR("VirtualAudioDevice_Default")` 查询 `'goin'`，若 `pre_running != 0 && io_users == 0` 最多循环 4 次 `AudioDeviceStop(vdefID, NULL)`，并接入 `StopIO` 归零后 `150 ms` `post_stopio` 与 Darwin 通知 `com.zizhan.audio.drain_vdef` 双触发；
   - 扩展 `tools/zizhan/tests/zizhan-audio-plugin.py`（ASan/UBSan 8 项状态机用例 + `arm64-apple-ios18.0 -Wall -Wextra -Werror -Werror=misleading-indentation` bundle 编译）`PASS`。
2. **改动 B（`userland/zizhan-audio-session18.h` + `userland/ui_compat18.c` + `tools/zizhan/tests/zizhan-audio-session18.c`）**：
   - 恢复 `AVAudioSession 0x20000000` 默认原生透传（`ZIZHAN_AVAS_PREWARM_MODE_DEFAULT = 1`，仅显式 `zizhan_audio_prewarm=0/2` 才干预）；
   - 在 `zizhan_haptics_dry=1` 且未设 `zizhan_haptic_prewarm_native` 时 swizzle `-[UIFeedbackGenerator prepare]` 为 no-op；
   - 在顶层非 `0x20000000` `AVAudioSession setActive:YES` 前发送 `notify_post("com.zizhan.audio.drain_vdef")` + `usleep(25000)`；
   - 在 `zizhan_hook_AudioQueueStart` 命中 `rc == -66681` 时输出 `ZIZHAN_AUDIO_START_ROUTE: <prog> rc=%d cat=%s out_port=%s out_uid=%s other=%d`，随后通知 `drain_vdef` + `usleep(60000)` 原地重试 1 次并记录 `retry_rc`（`AudioOutputUnitStart` `rc != 0` 同步输出 `ZIZHAN_AUDIO_START_ROUTE`）；
   - 主机全套件全绿：`zizhan-audio-plugin.py`、`zizhan-audio-session18.c`（ASan/UBSan）、`check-daily-use-host.py`、`check-display-host.py --cc clang`、`repo-hygiene.py`（5/5）、`os-trial-edit.py --dry-run`（`ok=true`）与 `run-wave-delivery-gate.py --dry-run`（`ok=true`）。

---

## 二、100% 静音单波次实机结果（`wave-phase98a-v63-v94-delivery-gate`，`16:07:51 – 16:14:15 CST`）

### 2.1 USB / 冷静窗 / 回程

- 刷入 `fix-phase98a-vdef-guard-v94-64g` 后自动执行 `1× lan-rescue.py reboot` 并严格等待冷静窗至 `preflight-host` `safe_for_fastboot_without_replug=true`（`uptime_s=2478 s`、`last_heavy_adb_age_s=2531.3 s`、`wired_adb_present=true`、`consecutive_no_fastboot_count=0`）。
- 前置 USB-C：`usb-attach-e44536ea.json` **`PASS`**（`kicks=0`、`dt_to_fastboot_s=14.745 s`、`fastboot boot 2.733 s`）；回程 `return_to_android_from_ios()` **`22.562 s (kicks=0)`** + 自动 `1× lan-rescue.py reboot (rc=0)`，于 `16:15 CST` 干净上线原厂 Android（`uptime_s=24 s`、`100%`、`34.3 °C`、有线 ADB 在线）。

### 2.2 全功能与门禁核验明细

| 核验维度 | 结果 | 实测摘要 |
| :--- | :---: | :--- |
| **`delivery_gate_verdict`** | **`FAIL`（仅余 `OBS-17/C2`）** | `reasons=["safari_stage_audio_pcm_missing:nonzero=0", "bilibili_stage_stereo_pcm_missing:stereo=0"]` |
| **`18/18` 应用启动与切屏** | **PASS** | `18/18` 非黑屏、`18/18` 进程拉起、`18/18` 切屏差分通过（`xhs` 1 击清弹窗、`wechat` poll1 PASS） |
| **Safari / B 站画面运动** | **PASS（画面）/ FAIL（音频）** | Safari `2/2` 运动（`max_diff=120.237`, `webkit_media_hits=141`, `vpu_active=2`）；B 站 `2/2` 正立运动（`max_diff=55.658`, `upright=true`）；两者阶段音频 `StartIO = 0` |
| **`Camera -> Photos`** | **PASS** | `viewfinder=true`、`thumb_updated=true`、`photos_opened=true (camera_thumb)`、`stage_photo_exif_count=1` |
| **外屏折合与深睡唤醒（`OBS-01`）** | **PASS** | `outer_ok=true`（2/2 540×1260 外屏时钟）、`sleep_wake_ok=true`、`saved_max=2047` |
| **`zizhan-klog-doctor.py --strict`** | **PASS** | `0/13` 红线失败（`audio_hal_bindfs_failed=0`、`audio_hal.status=OK`、`BO pool` `fell_back=0`、Wi-Fi DHCP、BT IBS、`PRM 42 + dry=1` 全部 PASS） |
| **`zizhan-crash-triage.py`** | **PASS** | `rc=0, total=3, blocking=0`（3 条均为非阻断后台遥测守护 `analyticsd`） |
| **`zizhan-audio-timeline.py`** | **FAIL（`cold_startio_blocked`）** | `bindfs_ok=true`、`hal_loaded=true`、`mode=builtin-codec`、`playback_startio_pass=0`、`start_probe_err_66681=7`（含重试共 14× `-66681`）、`decode_clock_stall_pairs=3`、锁屏 `session=3` 仍 `StartIO` `4,546` 帧 |
| **`zizhan-delivery-gate-audit.py`** | **`MACHINE_FAIL`** | `Wave 1 OBS-15/16` 全绿、`out/` 冻结校验 `PASS (unauthorized=0)`、`Wave 2` 严格仅在 `OBS-17/C2` 4 项报错 |

### 2.3 关键实测日志（精确命中 Carbon R13 证伪判据 2）

- `L1316`：`ZizhanAudio HAL: vdef_guard initialized notify_status=0`（守卫初始化成功，零 PAC 故障）
- `L14198 / L19715 / L19905 / L20098 / L20253 / L20440 / L20624 / L20864 / L21082 / L21383 / L21679`（11×）：
  `ZizhanAudio HAL: vdef_guard reason=notify vdef=61 pre_running=0 io_users=0`
- `L20096–L21933`（7× 首次 + 7× 原地重试 = 14×）：
  - `ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3052..3079 avas_active=1`
  - `ZIZHAN_AUDIO_START_ROUTE: bili-universal rc=-66681 cat=AVAudioSessionCategoryPlayback out_port=Speaker out_uid=Built-In Speaker other=0`
  - `ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart retry_rc=-66681 (0xfffefb87) dt_ms=3051..3087 avas_active=1`
- `L22806–L22860`（30 秒后锁屏音对照）：`ZizhanAudio HAL: StartIO result=0 client=76 users=1` -> `session=3 PASS nonzero=4546 max_lr=1066/1066`。

### 2.4 关键截图逐帧目视结论

- **Safari（`02-safari-03-play-t2.png`、`02-safari-08-unmuted.png`）**：播放器缓冲与 Rick Astley MV 弹幕播放画面正常，且左下角喇叭图标已处于非静音状态（`🔊`），但 `WebKit.GPU` 仍停留在 `Ambient`。
- **Bilibili（`03-bili-03-play-t1.png`、`03-bili-05-play-t3.png`）**：1080×958 正立全彩《PVZ 融合版 4.1》画面流畅推进，无黑边/旋转/花屏。
- **Camera → Photos（`04-cam-01..03`）**：`1x 主摄 已拍 0 张 -> 已拍 1 张` 拍照落盘后经缩略图正常跳入原版 `Photos.app` 相册页。
- **外屏与深睡唤醒（`05-fold-1-outer.png`、`05-sleep-post-wake.png`）**：540×1260 外屏时钟（`16:12`, `100%`）与唤醒后桌面均清晰完整。

---

## 三、结论与下一步（交接 Carbon R14，继续冻结在场包）

1. **诚实定级**：`OBS-17`（C2）继续维持 `IN_PROGRESS`；**严禁**发起 Carbon 交付回归门禁 #4，**严禁**打包或交付任何 `*-attended` 在场有声包。
2. **明确证伪收获**：实机证明 `VirtualAudioDevice_Default`（`vdef=61`）在 `AudioQueueStart` 失败前后的 `'goin'` 均为 `0`（并非 `mEngineState=1 Prewarming` 卡死），同时实锤 `bili-universal` 的 `AVAudioSession` 已处于 `Playback / Speaker / Built-In Speaker / other=0`，且 `L10739` 的 `session=2`（`nonzero=0`）在禁用 `UIFeedbackGenerator prepare` 后仍于 `Files` 末段触发。
3. **交接 Carbon R14 聚焦方向**：在 `audiomxd` 内对全部虚拟设备（`'vdef'`/`'vmus'`/`'vlow'`/`'vsyl'`）排查其 `UID`、`'goin'`、`kAudioAggregateDevicePropertyActiveSubDeviceList`（核查 `vdef=61` 是否已从 `Codec` 解绑）及 `bili-universal` 实际落入的 HAL 设备 ID，一举锁定 14-App 后导致 `AwaitIOCycle(1)` 3 秒超时的真正对象。
