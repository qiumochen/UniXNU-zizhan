# Phase 97C 实机对照报告：`OBS-17`（C2）R12 `mediaplaybackd` 预热闩锁双模式实机证伪与 `AudioQueueStart -66681` 首证

日期：2026-12-18（UTC+8）  
分支 / PR：`wip/2026-12-18-phase97c-c2-prewarm-fix`（基线 `a20b3d7` / PR #58）  
对应内核 / OS 窗口：冻结 `v63` 静音核（默认 `b8bfc3e9` + `zizhan_audio_prewarm=2` 静音镜像 `0260b333`）+ 单窗口增量 OS **`fix-phase97c-prewarm-v93-64g`**（`OS b93c4ae75c73`, `libpong-ui18.dylib 85d7f4526ece`, `manifest 268333a2d78a`，全盘 SHA-256 回读 **`PASS`**）  
安全纪律：100% 静音（`zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, `PRM 42 + dry=1`）、零 `drivers/` 改动、零 UFS 分区写入、零 `*-attended` 在场有声包。

---

## 一、核心结论（诚实定级：`OBS-17` 维持 `IN_PROGRESS`）

Phase 97C 落地了 Carbon R12 方案的纯 `userland/` 可逆补丁（`zizhan_audio_prewarm=0/1/2` 策略 + `_AudioQueueStart` / `_AudioOutputUnitStart` 只读 GOT 计时探针 `ZIZHAN_AUDIO_START_PROBE`）及 Safari `:hover`-first 解静音加固，并在同一冻结 `v63` 静音核与 `fix-phase97c-prewarm-v93-64g` 窗口上完成了 **Wave 1（`mode=0` 剥离）** 与 **Wave 2（`mode=2` 完全跳过）** 双波次 100% 静音实机对照：

1. **首次在实机直接实锤 R12 探针侧错误码与耗时**：两波次均在冷启 `bili-universal` 上 6× 连续捕获：
   `ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3047..3100 avas_active=1`
   证实渲染卡死精确发生在 `AudioQueueStart` 内部等待 `3.000 s` `AwaitIOCycle` 超时并返回 `kAudioQueueErr_CannotStart (-66681)`。
2. **严格证伪 R12-A（剥离 `0x20000000`）与 R12-B（跳过 `mediaplaybackd` ObjC `AVAudioSession setActive`）两项假设**：
   - Wave 1（`mode=0`）实证 `mediaplaybackd` 两次 `prewarm_stripped=0x20000000->0x0`，但后续 `bili-universal` 仍 6× `rc=-66681` + `0 StartIO`；
   - Wave 2（`mode=2`）实证 `mediaplaybackd` 两次 `skipped_prewarm=1 raw_opts=0x20000000 mode=2`（**100% 拦截跳过，从未调用原生 ObjC `-[AVAudioSession setActive:withOptions:error:]`**），但后续 `bili-universal` **依然 6× 复现完全一致的 `rc=-66681 dt_ms=3052..3100` + `PlayProblem 6183/3337/3074/3069 ms` + `0 StartIO`**，而锁屏音效 `session=3` 仍正常触发 `StartIO`（`nonzero=4,722`）。
3. **其余全功能零回归且交付门禁基础设施持续强化**：
   - Wave 2 前置 USB-C 满冷静窗一发入魂 **`usb-attach PASS`（`kicks=0`, `dt_to_fastboot_s=14.335 s`, `fastboot boot 2.634 s`, 清零 `consecutive_no_fastboot_count -> 0`）**，`22.058 s`（`kicks=0`）一次返回原厂 Android 并完成干净重启待机；
   - Wave 2 达成 **`18/18` App PASS**、Safari/B 站 `2/2` 真运动、`Camera->Photos` 缩略图跳转、外屏折合 `2/2` 与亮灭屏唤醒、**`klog-doctor --strict PASS`（`0` 项失败红线，`BO 915/1536 MiB fell_back=0`, `DHCP 2526 ms direct`, `BT fail=0`, `PRM 42+dry=1`, `audio_hal OK`）**、**`crash-triage rc=0 total=0 blocking=0`**；
   - 逐帧审视 Wave 2 Safari 截图 `02-safari-03-play-t2.png -> 02-safari-08-unmuted.png` 活捉并顺手修复 `muted_toast` 点击后若底栏仍停在 `🔇`（`post_speaker_state == "muted"`）未衔接 `:hover`-first 喇叭二次点击的脚本断档（`tests/run-wave-delivery-gate.py` `13/13` 全绿）。

---

## 二、Wave 1 vs Wave 2 实机对照总表

| 维度 | Wave 1 (`zizhan_audio_prewarm=0` 剥离) | Wave 2 (`zizhan_audio_prewarm=2` 跳过) |
| :--- | :--- | :--- |
| 窗口时间（CST） | `2026-12-18 10:53:49 – 11:01:04` | `2026-12-18 12:49:59 – 12:56:28` |
| 静音镜像 SHA-256 | `b8bfc3e9085573a6` (`cmdline=961 B`) | `0260b333bb7ee47d` (`cmdline=961 B`) |
| OS 窗口 | `fix-phase97c-prewarm-v93-64g` (`OS b93c4ae75c73`, `UI 85d7f4526ece`) | 同左 |
| 前置 USB-C / 启动 | `usb-attach PASS`, `fastboot boot 2.719 s` | `usb-attach PASS` (`kicks=0`, `14.335 s`), `fastboot boot 2.634 s` |
| 回程 / 干净重启 | `fastboot_stock_boot 23.705 s` + `post_reboot rc=0` | `fastboot_stock_boot 22.058 s (kicks=0)` + `post_reboot rc=0` |
| 全量无环绕 klog | `2,687,902 B` (`dropped=0`, `audio_hal OK`) | `2,625,167 B` (`dropped=0`, `audio_hal OK`, `BuiltIn Codec Speaker`) |
| `mediaplaybackd` 拦截日志 | `2× prewarm_stripped=0x20000000->0x0` (`L18200/L18352`) | `2× skipped_prewarm=1 raw_opts=0x20000000 mode=2` (`L16673/L16753`) |
| `bili-universal` `AudioQueueStart` 探针 | **6× `rc=-66681 (0xfffefb87) dt_ms=3047..3086 avas_active=1`** | **6× `rc=-66681 (0xfffefb87) dt_ms=3052..3100 avas_active=1`** |
| `PlayProblem` / `decode_clock` | `5` 次（`4` 重度，最高 `6168 ms`），`stall_pairs=3` | `5` 次（`4` 重度，最高 `6183 ms`），`stall_pairs=3` |
| 播放 `StartIO` / 锁屏 `StartIO` | 播放 `0` / 锁屏 `session=3` `nonzero=4,814` | 播放 `0` / 锁屏 `session=3` `nonzero=4,722` |
| 14-App 中段 `session=2` 静音流 | `L10972–L11061`: `write_mix=77, nonzero=0` | `L10368–L10523`: `write_mix=85, nonzero=0` |
| `18/18` App / 运动 / 相机 / 外屏 | `18/18` / Safari+B站 `2/2` / `Camera->Photos` / 外屏 `2/2` | `18/18` / Safari+B站 `2/2` / `Camera->Photos` / 外屏 `2/2` |
| `klog-doctor` / `crash-triage` | `doctor PASS (0 失败)` / `blocking=1`（偶发 `mobilesafari SIGSEGV`） | **`doctor PASS (0 失败)` / `total=0, blocking=0`** |
| `delivery_gate_verdict` | `FAIL`（Safari/B 站 PCM + `blocking=1`） | `FAIL`（**仅余 Safari/B 站 PCM 两条 `OBS-17` 原因**） |
| `zizhan-delivery-gate-audit.py` | — | `MACHINE_FAIL`（精准锁死 `OBS-17/C2`，Wave 1 `OBS-15/16` 全绿） |

---

## 三、为下一跳（Carbon R13）锁定的 3 条关键新线索

结合 Phase 95（同核同 OS 反序 `5× StartIO PASS`）与 Phase 97C（Wave 1 剥离 + Wave 2 跳过 ObjC `setActive(0x20000000)` 仍 `rc=-66681 dt_ms=3052..3100`），已可排除「仅靠拦截 `mediaplaybackd` ObjC `AVAudioSession setActive` 即可解死锁」，下一跳只读反汇编与精准探针应直指以下三条路径：

1. **绕过 ObjC `AVAudioSession` 的 C/XPC 预热或激活路径**：核查 `mediaplaybackd`、`com.apple.WebKit.GPU` 与 `MediaExperience` 是否直接经 `CMSessionSetProperty` / `AudioSessionServer` XPC 发送 `Prewarm` / 路由配置而不经过 ObjC `-[AVAudioSession setActive:withOptions:error:]`。
2. **14-App 中段必现的 `session=2` 静音 `StartIO -> StopIO`（`nonzero=0, write_mix=77..85`）**：Wave 1（`L10972`, `10:56:25`）与 Wave 2（`L10368`, `12:51:56`）均在 `Calculator` / `MediaMLExtension` 启动窗内稳定触发一次 `2 s` 的纯零 `StartIO -> StopIO`，随后 `discover` 打印 `Audio Route Updated: Speaker`、`KumoneIOS` 完成 `setActive=1 -> bg_deactivate ok=1`；需查清哪一个前序进程/事件在冷启后首次打开并关闭（或半关闭）了 `VirtualAudioDevice_Default` (`'vdef'`)，导致后续冷启 `Playback` 客户端在 `HALS_IOEngine2::_StartIO` 短路跳过物理 `StartIO`。
3. **在 `ZizhanAudioPlugIn` / `audiomxd` 侧核查未实现属性与客户端状态**：对比 Phase 95（`T0` 先启 B 站成功）与 Phase 97C Wave 2（`14-App + Safari` 后失败）在 `audiomxd` 与 `ZizhanAudioPlugIn` 收到的全部 property get/set（含 `aerE`/`aerU`/`cfsz`/`dsOr` 等）及 `StartIO`/`StopIO` 客户端计数差异。

---

## 四、主机门禁与交付红线

- **主机测试全绿**：`zizhan-audio-session18.py`（ASan/UBSan `-Wall -Wextra -Werror` 覆盖 `mode=0/1/2` 策略）、`tests/run-wave-delivery-gate.py`（`13/13 PASS`，含 `:hover`-first 与 `muted_toast_then_speaker` 单测）、`check-daily-use-host.py`、`check-display-host.py --cc clang`、`tests/repo-hygiene.py`、`porting-record.py check --base a20b3d7`。
- **交付硬红线保持严格冻结**：`OBS-17`（C2）维持 `IN_PROGRESS`；所有 `v59` 在场包维持 `BLOCKED_BY_OBS15_OBS16`，严禁构建任何 `v63` `*-attended` 在场有声包，直至 C2 根治且独立 **Carbon 交付门禁 #4** 达成 `DELIVERY_GATE_PASS`。
