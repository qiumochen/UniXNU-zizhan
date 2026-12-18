# Phase 98B 实机报告：`audiomxd` 全设备表 `dev#/agrp/grup` + `AudioQueue 'aqcd'` 实测与泛化虚拟设备排空单波次验真

日期：2026-12-18（UTC+8）  
基线源码：`origin/main` `98a8e5c`（PR #61 候选分支 `wip/2026-12-18-phase98b-audiomxd-device-probe`）  
内核镜像：冻结 `v63` 100% 静音核 `out/phase89-v63-obs15-16-silent/pong-xnu-initial.img`（`b8bfc3e9085573a6`，`cmdline=961 B`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，零 `drivers/` 改动，零在场有声包）  
机内 OS 窗口：单窗口增量刷入 **`fix-phase98b-audiomxd-probe-v95-64g`**（`OS 581a5ff49f65`，仅 `5/102` 增量块，整盘 SHA-256 回读 **`PASS`**；`libpong-ui18.dylib 2a67a63c7629`、`ZizhanAudio.driver 15f3cbe9cac6`，`/pong/init ad00613c46c3` 保持原封未动）

---

## 一、改动与纯主机门禁（`HOST_VERIFIED`）

1. **改动 A（`userland/ZizhanAudioVdefGuard.h` + `userland/ZizhanAudioPlugIn.c`，默认开启，`zizhan_vdef_guard=0` 一键回滚）**：
   - 沿用 PAC 安全 `dlsym(RTLD_DEFAULT, ...)` + `ZIZHAN_STRIP_PAC_FN` 模式补齐解析 `AudioObjectGetPropertyDataSize`，零 DSC `__AUTH` GOT 覆写；
   - 在独立串行队列 `gVdefGuardQueue` 实现 `zizhan_hal_dump_and_guard(reason)`（触发点：`init_ready` 开机 3 s 后 1 次、`post_stopio` `StopIO` 归零 150 ms 后前 6 次、`notify` 前 8 次，防刷屏且绝不重入 `StartIO`/`StopIO` 持锁栈）：
     1. 查询并打印系统级 `dOut`（`'dOut'`）与 `sOut`（`'sOut'`）；
     2. 经 `'dev#'` 枚举 `audiomxd` 全部设备（上限 32 个），逐个查询并释放 `CFStringRef`/`CFArrayRef`，紧凑输出 `id/uid/livn/goin/gone/tran/agrp/grup`；
     3. **泛化虚拟设备排空自愈**：当 `gIoUsers == 0 && gStartIOInFlight == 0` 时，对任意 `uid` 以 `VirtualAudioDevice_` 开头且 `goin != 0` 的设备循环最多 4 次调用 `AudioDeviceStop(devID, NULL)` 并打印 `vdef_guard_drain`。
   - 扩展 `tools/zizhan/tests/zizhan-audio-plugin.py`（ASan/UBSan + `arm64-apple-ios18.0 -Wall -Wextra -Werror -Werror=misleading-indentation` bundle 编译）`PASS`。
2. **改动 B（`userland/zizhan-audio-session18.h` + `userland/ui_compat18.c` + `tools/zizhan/tests/zizhan-audio-session18.c`）**：
   - 补齐 `AVAudioSession` 全部 4 个 `setCategory:...` selector（`setCategory:error:`、`setCategory:withOptions:error:`、`setCategory:mode:options:error:`、`setCategory:mode:routeSharingPolicy:options:error:`）的顶层只读轨迹日志（保持 `category=...` 位于进程名之后兼容 `zizhan-audio-timeline.py`，不改动原有路由策略覆写逻辑）；
   - 在 `zizhan_hook_AudioQueueStart`（首次 `rc != 0` 及原地重试后）通过 `dlsym(RTLD_DEFAULT, "AudioQueueGetProperty")` 安全读取 `kAudioQueueProperty_CurrentDevice`（`'aqcd'`）与 `kAudioQueueProperty_IsRunning`（`'aqrn'`），并联动读取 `[AVAudioSession sharedInstance]` 的 `mode`、`sampleRate`、`IOBufferDuration`、`outputVolume`，输出完整 `ZIZHAN_AUDIO_START_ROUTE`；
   - 主机全套件全绿：`zizhan-audio-plugin.py`、`zizhan-audio-session18.c`（ASan/UBSan）、`check-daily-use-host.py`、`check-display-host.py --cc clang`、`repo-hygiene.py`（5/5）、`os-trial-edit.py --dry-run`（`ok=true`）与 `run-wave-delivery-gate.py --dry-run`（`ok=true`）。

---

## 二、100% 静音单波次实机结果（`wave-phase98b-v63-v95-delivery-gate`，`17:28 – 17:35 CST`）

### 2.1 USB / 冷静窗 / 回程

- 刷入 `fix-phase98b-audiomxd-probe-v95-64g` 后自动执行 `1× lan-rescue.py reboot` 并严格静置至 `preflight-host` `safe_for_fastboot_without_replug=true`（`uptime_s=2504 s`、`last_heavy_adb_age_s=2557.1 s`、`wired_adb_present=true`、`consecutive_no_fastboot_count=0`）。
- 前置 USB-C：`usb-attach-ffa13c07.json` **`PASS`**（`kicks=0`、`dt_to_fastboot_s=14.734 s`、`fastboot boot 2.733 s`，累计 `17/20`）；回程 `return_to_android_from_ios()` **`22.563 s (kicks=0)`** + 自动 `1× lan-rescue.py reboot`，于 `17:36 CST` 干净上线原厂 Android（`uptime_s=31 s`、`100%`、`34.5 °C`、`usb_state=CONFIGURED`、有线 ADB 在线）。

### 2.2 全功能与门禁核验明细

| 核验维度 | 结果 | 实测摘要 |
| :--- | :---: | :--- |
| **`delivery_gate_verdict`** | **`FAIL`（仅余 `OBS-17/C2`）** | `reasons=["safari_stage_audio_pcm_missing:nonzero=0", "bilibili_stage_stereo_pcm_missing:stereo=0"]` |
| **`18/18` 应用启动与切屏** | **PASS** | `18/18` 非黑屏、`18/18` 进程拉起、`18/18` 切屏差分通过（`xhs` 1 击清弹窗、`wechat` poll2 PASS） |
| **Safari / B 站画面运动** | **PASS（画面）/ FAIL（音频）** | Safari `2/2` 运动（`max_diff=16.441`, `webkit_media_hits=144`）；B 站 `2/2` 正立运动（`max_diff=46.504`, `upright=true`）；两者阶段音频 `StartIO = 0` |
| **`Camera -> Photos`** | **PASS** | `viewfinder=true`、`thumb_updated=true`、`photos_opened=true (camera_thumb)`、`stage_photo_exif_count=1` |
| **外屏折合与深睡唤醒（`OBS-01`）** | **PASS** | `outer_ok=true`（2/2 540×1260 外屏时钟）、`sleep_wake_ok=true`、`saved_max=2047` |
| **`zizhan-klog-doctor.py --strict`** | **PASS** | `0/13` 红线失败（`audio_hal.status=OK`、`BO peak=934/1536 MiB fell_back=0`、`DHCP direct 2470 ms`、`BT fail=0`、`PRM 42 + dry=1`） |
| **`zizhan-crash-triage.py`** | **PASS** | `rc=0, total=3, blocking=0`（3 条均为非阻断 `analyticsd`） |
| **`zizhan-audio-timeline.py`** | **FAIL（`cold_startio_blocked`）** | `bindfs_ok=true`、`hal_loaded=true`、`mode=builtin-codec`、`playback_startio_pass=0`、`start_probe_err_66681=7`（含重试共 14× `-66681`，最大 `3145 ms`）、`decode_clock_stall_pairs=3`、锁屏 `session=3` 仍 `StartIO` `4,618` 帧 |
| **`zizhan-delivery-gate-audit.py`** | **`MACHINE_FAIL`** | `Wave 1 OBS-15/16` 全绿、`out/` 冻结校验 `PASS (unauthorized=0)`、`Wave 2` 严格仅在 `OBS-17/C2` 4 项报错 |

### 2.3 核心实机铁证：`audiomxd` 设备表全周期零漂移 + `WebKit.GPU`/`bili-universal` 全链路实测

1. **`audiomxd` 全设备表（`init_ready` ×1、`post_stopio` ×3、`notify` ×7，共 11 次全表快照 100% 恒定无漂移）**：
   ```text
   L4083..L23184: ZizhanAudio HAL: dev_table reason=<init_ready|post_stopio|notify> count=2 dOut=47 sOut=47 io_users=0
   L4084..L23185: ZizhanAudio HAL: dev id=61 uid=VirtualAudioDevice_Default livn=1 goin=0 gone=0 tran=0x00000000 agrp=[-] grup=[-]
   L4085..L23186: ZizhanAudio HAL: dev id=71 uid=VAD [vdef] AggDev 2 livn=1 goin=0 gone=0 tran=0x67727570 agrp=[35] grup=[Codec]
   ```
   - **一举证伪两条核心假说**：
     1. ❌ **不存在其他 `VirtualAudioDevice_*` 泄漏 `goin=1`**：`'dev#'` 中仅 2 个可见设备（`id=61 VirtualAudioDevice_Default` 与 `id=71 VAD [vdef] AggDev 2`），两者在启动、停流、`KumoneIOS`、`WebKit.GPU` 与 `bili-universal -66681` 全程均 `livn=1 goin=0 gone=0`；
     2. ❌ **`vdef=61` 并未从 `Codec` 解绑**：聚合设备 `id=71`（`VAD [vdef] AggDev 2`, `tran='grup'`）的活跃子设备列表 **`agrp=[35]`** 与全子设备列表 **`grup=[Codec]`** 从开机直至 `bili-universal` 14× `-66681` 全程完好无缺（且 20 s 后锁屏音 `session=3` 仍借 `client=76` 正常触发 `StartIO` `4,618` 帧）。
2. **四类 `setCategory:` 轨迹与 `AudioQueue 'aqcd'` 实测铁证**：
   - `L13351`：`discover category=AVAudioSessionCategoryPlayback opts=0x1 sel=setCategoryOpts ok=1 err=0`
   - `L14141..L15831`：`KumoneIOS category=AVAudioSessionCategoryPlayback route_policy=1->0 opts=0x0 ok=1` → `setActive=1 ok=1` → `bg_deactivate ok=1 err=0`
   - `L17275..L18606`：`com.apple.WebKit.GPU` 首次实测完整切换轨迹：`Ambient -> setActive=1 -> Ambient -> Playback (route_policy=1->0 opts=0x0 ok=1) -> Ambient -> setActive=0`，**证明 Safari `WebKit.GPU` 确已切入 `Playback + setActive=1`，但同样零 `StartIO`**！
   - `L20131..L22555`：`bili-universal category=AVAudioSessionCategoryPlayback sel=setCategory ok=1 err=0` → `setActive=1 opts=0x0 ok=1` → 7× 首次 + 7× 重试 = **14× `AudioQueueStart rc=-66681 (dt_ms=3050..3145)`**：
     ```text
     ZIZHAN_AUDIO_START_ROUTE: bili-universal rc=-66681 cat=AVAudioSessionCategoryPlayback mode=AVAudioSessionModeDefault out_port=Speaker out_uid=Built-In Speaker other=0 aq_dev=AQDefaultDevice aq_run=0 sr=48000 io_ms=85.33 vol=0.50
     ```
     确认 `AudioQueue` 明确指向 `AQDefaultDevice`、`sr=48000`、`io_ms=85.33`（4096 帧 @ 48 kHz）、`vol=0.50`、`other=0`，却在 `3.05 s` 内始终未触发 `Codec` (`id=35`) 的 `StartIO`。
   - **新线索**：系统默认输出设备 **`dOut=47 sOut=47`** 不在 `'dev#'` 可见设备列表中（为隐藏设备 ID `47`，区别于 `Codec=35`、`vdef=61`、`AggDev 2=71`）；此外 `Files[393]` 窗口的静默 `session=2`（`write_mix=77, nonzero=0`）仍在 `Calculator` 前触发。

### 2.4 关键截图逐帧目视结论

- **Safari（`02-safari-08b-unmuted-click2.png`）**：Rick Astley MV 播放至 `00:19 / 03:33`，音量条清晰处于 `100` 非静音态（`🔊`），弹幕滚动正常。
- **Bilibili（`03-bili-05-play-t3.png`）**：1080×958 正立全彩《PVZ 融合版 4.2》实况流畅播放（`max_diff=46.504`）。
- **Camera → Photos（`04-cam-03-photos-via-thumb-retry.png`）**：经缩略图跳入原版 `Photos.app`（左上角 `◀ 相机` 返回标与 `stage_photo_exif_count=1` 均到位）。
- **外屏与深睡唤醒（`05-fold-1-outer.png`、`05-sleep-post-wake.png`）**：540×1260 外屏 AOD（`12-18`, `17:33`, `100%`）与唤醒后桌面均清晰无残影。

---

## 三、结论与下一步（交接极速 Carbon R14 / 隐藏 `dOut=47` 与 `AQDefaultDevice` 根因定案，继续冻结在场包）

1. **诚实定级**：`OBS-17`（C2）继续维持 `IN_PROGRESS`；**严禁**解冻或打包任何 `*-attended` 在场有声包，交付门禁严格留待根治后的独立 **Carbon 交付回归门禁 #4**。
2. **彻底收窄根因范围**：Phase 98B 一波实测彻底排除了 `audiomxd` 可见 HAL 层的两类猜想（既无其他虚拟设备 `goin=1` 泄漏，也无 `VAD [vdef] AggDev 2` 与 `Codec` 解绑），同时证实 `Safari WebKit.GPU` 与 `bili-universal` 均已正常配置 `Playback + setActive=1` 且 `AudioQueue` 绑定 `AQDefaultDevice (48kHz / 85.33ms)`。
3. **下一步最小靶向方向**：直接排查 `dOut=47`（隐藏设备 `id=47` 的 UID/`goin`/`gone`/`agrp`/`grup`）以及 `AQDefaultDevice` → `AQMEIO_HAL` → `HALS_IOContext` / `MediaExperience` 播放权限仲裁（为何 `14-App + Safari` 后新建的 `Playback` `AudioQueue`/`WebKit.GPU` 在 `VAD [vdef] AggDev 2` 绑定 `Codec` 且空闲时仍 3 秒超时不入 `StartIO`，而 `SystemSounds` 锁屏音 `client=76` 可直通 `StartIO`）。
