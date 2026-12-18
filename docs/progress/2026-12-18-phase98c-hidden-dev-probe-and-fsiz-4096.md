# Phase 98C 实机报告：`dOut=47` 与全量 `'ownd'` 隐藏 CoreAudio 设备透视、`hdev_guard_drain` 验真与 `fsiz: 1024 -> 4096` 跳变发现

日期：2026-12-18（UTC+8）  
基线源码：`origin/main` `fb18863`（PR #62 候选分支 `wip/2026-12-18-phase98c-hidden-dev-probe`）  
内核镜像：冻结 `v63` 100% 静音核 `out/phase89-v63-obs15-16-silent/pong-xnu-initial.img`（`b8bfc3e9085573a6`，`cmdline=961 B`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，零 `drivers/` 改动，零在场有声包）  
机内 OS 窗口：单窗口增量刷入 **`fix-phase98c-hidden-dev-probe-v96-64g`**（`OS 27c0924b36d3`，仅 `6/102` 增量块，整盘 SHA-256 回读 **`PASS`**；`libpong-ui18.dylib 1a1bedcb1c40`、`ZizhanAudio.driver 5160ccfedfb9`，`/pong/init ad00613c46c3` 保持原封未动）

---

## 一、改动与纯主机门禁（`HOST_VERIFIED`）

1. **改动 A（`userland/ZizhanAudioVdefGuard.h` + `userland/ZizhanAudioPlugIn.c`，默认开启，`zizhan_vdef_guard=0` 一键回滚）**：
   - 在独立串行队列 `gVdefGuardQueue` 升级 `zizhan_hal_dump_and_guard(reason)`（严格沿用 PAC 安全 `dlsym(RTLD_DEFAULT, ...)` + `ZIZHAN_STRIP_PAC_FN`，零 DSC `__AUTH` GOT 覆写）：
     1. **全对象/全隐藏设备枚举**：合并 `kAudioObjectPropertyOwnedObjects`（`'ownd'`，上限 128）、系统默认输出 `dOut`/`sOut`、可见 `'dev#'` 设备，并额外扫描 `id=2..128` 中所有能成功读取 `kAudioDevicePropertyDeviceUID`（`'uid '`）的对象，按 ID 去重排序；
     2. **先全量只读打印、后空闲排空自愈**：Pass 1 完整采集并打印全部设备的 `cls`（`'clas'`）、`hidn`（`'hidn'`）、`uid`、`livn`、`goin`、`gone`、`tran`、`sr`（`'nsrt'`）、`fsiz`（`'fsiz'`）、`agrp`、`grup`（严格 `CFRelease`，预算：`init_ready` ×1、`post_stopio` 前 4 次、`notify` 前 6 次 + 状态变更增量触发）；Pass 2 仅在 `gIoUsers == 0 && gStartIOInFlight == 0` 时对任意非物理 `Codec`（`strcmp(uid, "Codec") != 0` 且非 `ZizhanAudioDevice`）且 `goin != 0` 的设备执行有界 `AudioDeviceStop(devID, NULL)`（最多 4 次）并记录 `hdev_guard_drain`。
   - 在 `tools/zizhan/tests/zizhan-audio-plugin.py` 新增 Phase 98C 静态契约（`'ownd'`/`'clas'`/`'hidn'`/`'nsrt'`/`'fsiz'`、`hdev` 先于 `hdev_guard_drain`）及去重排序、FNV-1a 哈希与非 `Codec` 排空门控 ASan/UBSan 单测 + iOS 18 arm64 bundle 编译检查（`-Wall -Wextra -Werror -Werror=misleading-indentation`）`PASS`。
2. **改动 B（`userland/ui_compat18.c`）**：
   - 在 `ZIZHAN_AUDIO_START_ROUTE` 中安全追加 `[AVAudioSession sharedInstance]` 的 `secondaryAudioShouldBeSilencedHint`（`sec_sil=%d`）与 `outputLatency`（`out_lat=%.3f`），经 `method_abi` 运行期校验零风险。
   - 全套主机门禁全绿：`zizhan-audio-plugin.py`、`zizhan-audio-session18.c`（ASan/UBSan）、`check-daily-use-host.py`、`check-display-host.py --cc clang`、`repo-hygiene.py`（5/5）、4K 签名 `os-trial-edit.py --dry-run`（`ok=true`）与 `run-wave-delivery-gate.py --dry-run`（`ok=true`）。

---

## 二、100% 静音单波次实机结果（`wave-phase98c-v63-v96-delivery-gate`，`18:46 – 18:53 CST`）

### 2.1 USB / 冷静窗 / 回程

- 刷入 `fix-phase98c-hidden-dev-probe-v96-64g` 后自动执行 `1× lan-rescue.py reboot` 并安静等待满 `41.8 min` 冷静窗（`preflight-host`：`uptime_s=2507 s`、`last_heavy_adb_age_s=2561.4 s`、`safe_for_fastboot_without_replug=true`、`wired_adb_present=true`、`consecutive_no_fastboot_count=0`）。
- 前置 USB-C：`usb-attach-d9bd083e.json` **`PASS`**（`kicks=0`、`dt_to_fastboot_s=14.772 s`、`fastboot boot 2.742 s`，累计 `18/21`）；回程 `return_to_android_from_ios()` **`22.572 s (kicks=0)`** + 自动 `1× lan-rescue.py reboot`，于 `18:55 CST` 干净上线原厂 Android（`uptime_s=36 s`、`100%`、`34.5 °C`、`usb_state=CONFIGURED`、有线 ADB 在线）。

### 2.2 全功能与门禁核验明细

| 核验维度 | 结果 | 实测摘要 |
| :--- | :---: | :--- |
| **`delivery_gate_verdict`** | **`FAIL`（仅余 `OBS-17/C2`）** | `reasons=["safari_stage_audio_pcm_missing:nonzero=0", "bilibili_stage_stereo_pcm_missing:stereo=0"]` |
| **`18/18` 应用启动与切屏** | **PASS** | `18/18` 非黑屏、`18/18` 进程拉起、`18/18` 切屏差分通过（`xhs` 1 击清弹窗、`wechat` poll2 PASS） |
| **Safari / B 站画面运动** | **PASS（画面）/ FAIL（音频）** | Safari `2/2` 运动（`max_diff=28.834`, `webkit_media_hits=152`, `webkit_playback_hits=2`）；B 站 `2/2` 正立运动（`max_diff=27.019`, `upright=true`）；两者阶段音频 `StartIO = 0` |
| **`Camera -> Photos`** | **PASS** | `viewfinder=true`、`thumb_updated=true`、`photos_opened=true (camera_thumb)`、`stage_photo_exif_count=1` |
| **外屏折合与深睡唤醒（`OBS-01`）** | **PASS** | `outer_ok=true`（2/2 540×1260 外屏时钟）、`sleep_wake_ok=true`、`saved_max=110` |
| **`zizhan-klog-doctor.py --strict`** | **PASS** | `0/13` 红线失败（`audio_hal.status=OK`、`BO peak=994/1536 MiB fell_back=0`、`DHCP ack 2497 ms`、`BT fail=0`、`PRM 42 + dry=1`） |
| **`zizhan-crash-triage.py`** | **PASS** | `rc=0, total=3, blocking=0`（3 条均为非阻断 `analyticsd`） |
| **`zizhan-audio-timeline.py`** | **FAIL（`cold_startio_blocked`）** | `bindfs_ok=true`、`hal_loaded=true`、`mode=builtin-codec`、`playback_startio_pass=0`、`start_probe_err_66681=9`（含重试共 18× `-66681`，最大 `3102 ms`）、`decode_clock_stall_pairs=4`、`bg_deactivate_err_is_busy_560030580=1`、锁屏 `session=3` 仍 `StartIO` `4,802` 帧 |
| **`zizhan-delivery-gate-audit.py`** | **`MACHINE_FAIL`** | `Wave 1 OBS-15/16` 全绿、`out/` 冻结校验 `PASS (unauthorized=0)`、`Wave 2` 严格仅在 `OBS-17/C2` 4 项报错 |

### 2.3 核心实机铁证：彻底揭秘 `dOut=47` 与全量 5 个 CoreAudio 设备 + 活捉 `fsiz: 1024 -> 4096` 跳变

1. **全量 CoreAudio 设备全周期快照（覆盖 `'ownd'` + `'dev#'` + `dOut`/`sOut` + `id=2..128` 扫描，共 18 次触发：10 次全量 `dev_table` + 8 次 `hdev_guard` 摘要）**：
   - 整个 `audiomxd` 内**有且仅有 5 个 AudioDevice**（`count=5 vis=2 ownd=5 dOut=47 sOut=47`），**不存在任何其他隐藏 `VirtualAudioDevice_*`（如 `'vsyl'`/`'vmus'`/`'vlow'`）**，且全部 5 个设备在 `init_ready` → `post_stopio`（×3）→ `notify`（×14）全程维持 **`livn=1 goin=0 gone=0`**（**`hdev_guard_drain = 0`**，彻底封死所有 HAL 层隐藏设备 `goin=1` 泄漏盲区）：

   | `id` | `cls` | `hidn` | `uid` | `tran` | `sr` | `fsiz`（`init_ready` → `KumoneIOS`） | `fsiz`（`WebKit.GPU` → `bili-universal` → `session=3`） | `livn/goin/gone` | `agrp` | `grup` |
   | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
   | `35` | `0x61646576` (`adev`) | `0` | `Codec` | `0x626c746e` (`bltn`) | `48000` | `0` | `0` | `1/0/0` | `[-]` | `[-]` |
   | **`47`** (`dOut`/`sOut`) | `0x61646576` (`adev`) | `0` | **`Null_Device`** | `0x6e756c6c` (`null`) | **`44100`** | `0` | `0` | `1/0/0` | `[-]` | `[-]` |
   | **`61`** | `0x61646576` (`adev`) | `0` | **`VirtualAudioDevice_Default`** | `0x00000000` | `48000` | **`1024`** | **`4096`** | `1/0/0` | `[-]` | `[-]` |
   | **`71`** | `0x61616767` (`aagg`) | `0` | **`VAD [vdef] AggDev 2`** | `0x67727570` (`grup`) | `48000` | **`1024`** | **`4096`** | `1/0/0` | `[35]` | `[Codec]` |
   | `72` | `0x61646576` (`adev`) | `0` | `Codec`（`AggDev 2` 子设备代理） | `0x626c746e` (`bltn`) | `48000` | `0` | `0` | `1/0/0` | `[-]` | `[-]` |

   - **`dOut=47 sOut=47` 真相大白**：就是系统默认的 **`Null_Device`**（`tran='null'`, `sr=44100`, `goin=0`），并非卡死的隐藏虚拟设备；
   - **🔥 本波次全新突破线索 — `fsiz` 在 Safari 阶段由 `1024` 永久跳变为 `4096`（`85.33 ms`）**：
     - `L4149`（`init_ready`）、`L6693`（`session=1` 后）、`L11199`（`session=2` 后）、`L14729`（`18:49:01`, `KumoneIOS setActive=1` 前）：`id=61 (VirtualAudioDevice_Default)` 与 `id=71 (VAD [vdef] AggDev 2)` 均为 **`fsiz=1024`**（`21.33 ms`）；
     - 经 `L18354/L18579`（`mediaplaybackd setActive=1 opts=0x20000000` ×2）后，在 **`L19104`（`18:50:22`, `WebKit.GPU setActive=1` 触发 `notify`）** 瞬间，`id=61` 与 `id=71` 的 `fsiz` 同步跃升为 **`4096`**（`85.33 ms`），并在随后的 `bili-universal`（`L22283..L22907`）乃至锁屏音 `session=3`（`L25538`）全程保持 `4096` 不再回落！
     - 同时 `ZizhanAudioPlugIn.c` 未实现 `'fsiz'` / `'fsz#'`（且开机 `L3242` 记录 `selector=cfsz error=2003332927`），导致物理设备 `id=35`/`id=72` 均报告 `fsiz=0`。
2. **`ZIZHAN_AUDIO_START_ROUTE` 新增字段实测铁证**：
   ```text
   L22717..L24935 (18×): ZIZHAN_AUDIO_START_ROUTE: bili-universal rc=-66681 cat=AVAudioSessionCategoryPlayback mode=AVAudioSessionModeDefault out_port=Speaker out_uid=Built-In Speaker other=0 aq_dev=AQDefaultDevice aq_run=0 sr=48000 io_ms=85.33 vol=0.50 sec_sil=0 out_lat=0.304
   ```
   - `sec_sil=0` 排除系统二次音频静默（`secondaryAudioShouldBeSilencedHint == NO`）；
   - `io_ms=85.33`（精确对应 `4096 / 48000`）与 `out_lat=0.304`（304 ms）直接印证 `bili-universal` 正是在 **`fsiz=4096`** 状态下调用 `AudioQueueStart` 并连续 `18×` 超时 `3046..3102 ms` 返回 `-66681`（而 `SystemSounds` 锁屏音 `session=3` 走非 `AQDefaultDevice` 路径仍成功触发 `StartIO client=76` 输出 `4,802` 帧）。

### 2.4 关键截图逐帧目视结论

- **Safari（`shots/02-safari-08b-unmuted-click2.png`）**：Rick Astley MV 播放至 `00:19 / 03:33`，音量滑条清晰处于 `100` 非静音态（`🔊`），彩色弹幕正常。
- **Bilibili（`shots/03-bili-05b-play-t4.png`）**：1080×958 正立全彩《PVZ融合 4.0》实况流畅播放（`max_diff=27.019`）。
- **Camera → Photos（`shots/04-cam-03-photos-via-thumb-retry.png`）**：经缩略图跳入原版 `Photos.app`（左上角 `◀ 相机` 返回标与 `stage_photo_exif_count=1` 到位）。
- **外屏与深睡唤醒（`shots/05-fold-1-outer.png`、`shots/05-sleep-post-wake.png`）**：540×1260 外屏 AOD（`12-18`, `18:52`, `100%`）与唤醒后桌面清晰无残影。

---

## 三、结论与下一步（彻底封死 HAL 隐藏设备盲区，新靶点指向 `fsiz=1024->4096` 与 `AQDefaultDevice -> HALS_IOContext`）

1. **诚实定级**：`OBS-17`（C2）继续维持 `IN_PROGRESS`；**严禁**解冻或打包任何 `*-attended` 在场有声包，最终交付严格留待 C2 根治后的独立 **Carbon 交付回归门禁 #4**。
2. **封死全部 HAL 隐藏设备猜想**：全量 5 个 CoreAudio 设备（含 `dOut=47 = Null_Device`）全程 `goin=0 gone=0`、`hdev_guard_drain=0`、`agrp=[35] grup=[Codec]` 恒定、`sec_sil=0`。
3. **高价值下一步靶点（零消耗 Carbon 配额即可验证，或作为 Carbon 终局分析铁证）**：
   - 核查 **`fsiz: 1024 -> 4096`**（`L19104` `mediaplaybackd/WebKit.GPU` 之后永久抬升至 4096 帧）与 `ZizhanAudioPlugIn.c` 缺失 `kAudioDevicePropertyBufferFrameSize` (`'fsiz'`) / `BufferFrameSizeRange` (`'fsz#'`) / `ZeroTimeStampPeriod`（以及 `SafetyOffset=1920 < 4096`）的交互——为何 `fsiz=1024` 时冷启 `bili-universal` 在 Phase 95 能通 `StartIO`，而 `fsiz=4096`（`io_ms=85.33`）后 `WebKit.GPU` 与冷启 `bili-universal` 均在 `AQDefaultDevice -> HALS_IOContext` 处 3.05 s 超时 `-66681`！
