# Carbon R13 诊断归档：`OBS-17` / C2（`audiomxd` CoreHaptics `'vdef'` 预热引用泄漏）22H374 指令级根因与可逆自愈方案

日期：2026-12-18（UTC+8）  
适用目标：Xiaomi MIX Fold 2（`zizhan`, SM8475）— iPadOS 18.7.10 / `22H374` / Darwin 24  
对应缺陷：`OBS-17` / C2（P0 · 阻塞交付）  
对应实现阶段：Phase 98A（冻结 `v63` 静音核 + 单窗口增量 OS `fix-phase98a-vdef-guard-v94-64g`，100% 仅改 `userland/`）

---

## 一、一句话核心结论

Phase 97C 双波次对照实机证伪了 R12-A/R12-B（即便 100% 跳过 `mediaplaybackd` ObjC `-[AVAudioSession setActive:YES withOptions:0x20000000 error:]`，冷启 `bili-universal` 仍 6× 命中 `AudioQueueStart rc=-66681 (dt_ms=3052..3100)` 与 `0 StartIO`）。Carbon R13（100% 只读零触机 22H374 DSC 反汇编 + 跨波次实机日志锚定）查清了指令级真凶：

1. **`MediaExperience` 中 `_cmsmUpdatePrewarmStateOfAudioDeviceAndVibrator` (`0x19381f764`) 整函数仅有一条 `ret` 指令**，故 `AVAudioSession 0x20000000` 从未触发 CoreAudio HAL `Prewarming`（彻底解释 R12-A/R12-B 为何双双失效）。
2. **真凶是 `audiomxd` 内部 CoreHaptics / `UIFeedbackGenerator` 预热路径**（`AVHapticServer doPrewarm:` -> `SynthOutput::StartPrewarm()` -> `AQMEIO_HAL::startNullIOProc()` -> `_AudioDeviceStart('vdef', NULL)`），它将默认虚拟音频设备 `'vdef'` (`VirtualAudioDevice_Default`) 的 `HALS_IOEngine2::mEngineState` 置为 `1 (Prewarming)`；随后 14-App + Safari 路由抖动触发 **`AQMEIO_HAL::RouteChanged` (`0x1a2ae518c`)**，Apple 原生代码直接清零 `mNullIOClients.size()`（`str xzr, [x19, #0x478]`）却**漏调 `_AudioDeviceStop('vdef', NULL)`**，导致后续 `AQMEIO_HAL::stopNullIOProc` 因 `size == 0` 提前返回，最终使物理 `ZizhanAudioPlugIn` 已 `StopIO`（`gIoUsers == 0`）而 `'vdef'` 永久卡死在 `mEngineState == 1 (Prewarming)`。
3. 此后冷启 `bili-universal` 调用 `AudioQueueStart` -> `_AudioDeviceStart('vdef', mIOProcID)` 时，`HALS_IOEngine2::_StartIO` (`0x1b762592c`) 因 `old_mEngineState (1) != 0` 算出 `isFirstStart = 0`，在 `HALS_PlugInEngine::_TellHardwareToStart` (`0x1b77776f4`) **短路跳过 `VA_StartIOProc` -> `ZizhanAudioPlugIn::StartIO` 并返回 `noErr (0)`**；`AQMEIO_Base::AwaitIOCycle(1)` (`0x1a29aa45c`) 死等 `3.000 s` 超时返回 `-66681`（`kAudioQueueErr_CannotStart`），回滚时经 `ChangeFromPlayingToPrewarming` 重新退回 `1 (Prewarming)`，形成恒定 `3.05 s` 死循环。

---

## 二、单一理论严密闭合三组跨波次核心事实

| 事实 | 指令级解释 |
| :--- | :--- |
| **为何 R12-A (`prewarm=0`) 与 R12-B (`prewarm=2`) 双双失效** | `_cmsmUpdatePrewarmStateOfAudioDeviceAndVibrator` 为单条 `ret`，`AVAudioSession 0x20000000` 根本不触碰 `HALS_IOPrewarmManager`；真正给 `'vdef'` 增加 `mPrewarmCount` 并经 `AQMEIO_HAL::RouteChanged` 泄漏的是 `audiomxd` 内的 `AVHapticServer -> SynthOutput::StartPrewarm -> AQMEIO_HAL::startNullIOProc`。 |
| **为何失败后 30 秒锁屏音（同 `client=76`）仍正常触发 `StartIO`** | 普通媒体走 `VirtualAudioDevice_Default` (`'vdef'`)，而开机音与锁屏音经 `_CMSessionMgrSystemSoundActivateForPID` / `CA_UISoundClient` 走独立虚拟设备 `VirtualAudioDevice_SystemLocal` (`'vsyl'`)。`'vsyl'` 拥有独立 `HALS_IOEngine2`（`mPrewarmCount == 0, mEngineState == 0`），因此正常穿透至 `ZizhanAudioPlugIn::StartIO`。 |
| **为何 Phase 95 达成 `5× StartIO PASS`** | Phase 95 `T0` 开机首个 App 即冷启 `bili-universal`（`'vdef'` 仍为 `0 Stopped`）；`T1` 仅单跑 `Calculator` 无后续多 App 路由重配交叠，`StopPrewarm` 正常归零；`T2`/`T3`（含 Safari 全程）期间 `bili-universal` 在后台持续保持播放流运行（`mEngineState == 2 Playing`），未落入“底层已停但 `'vdef'` 卡在 `1 Prewarming`”失步态。 |

---

## 三、22H374 指令级证据锚点

1. **预热入口（`AudioToolbox`）**：
   - `-[AVHapticServerInstance prewarm:]` (`0x1a295e5bc`) -> `-[AVHapticServer doPrewarm:]` (`0x1a296ad44`) -> `MultiOutputHapticSynth::startPrewarm()` (`0x1a2a3b574`) / `LegacyHapticSynth::startPrewarm()` (`0x1a2a57f90`) -> `SynthOutput::StartPrewarm()` (`0x1a29dd6b8`) -> `AQMEIO_HAL::startNullIOProc` (`0x1a2ae1248`)。
   - `0x1a2ae15fc..0x1a2ae1604`：`ldr w0, [x19, #0x78]; mov x1, #0x0; bl _AudioDeviceStart`（以 `inProcID = NULL` 对 `'vdef'` 发起 CoreAudio Prewarm，在 14-App 中段 `Calculator` 窗口对应 `2.0 s`、`write_mix=85`、`nonzero=0` 的静默 `session=2`）。
2. **引用计数泄漏点（`AudioToolbox`）**：
   - `AQMEIO_HAL::RouteChanged` (`0x1a2ae518c`) 在 `0x1a2ae51c8..0x1a2ae520c` 直接释放 `mNullIOClients` 节点并执行 `str xzr, [x19, #0x478]` 将 `size` 归零，全程漏调 `_AudioDeviceStop(mDeviceID, NULL)`。
   - `AQMEIO_HAL::stopNullIOProc` (`0x1a2ae16b0`) 在 `0x1a2ae16c4..0x1a2ae16cc` 读出 `size == 0` 直接跳过 `_AudioDeviceStop('vdef', NULL)`。
3. **`3.000 s` 超时与 `-66681` 死循环（`CoreAudio` + `AudioToolbox`）**：
   - `HALS_IOEngine2::_StartIO` (`0x1b762592c`)：`cmp w_old_state, #0x0; csel w24, wzr, w9, ne` 将 `isFirstStart` 清零；
   - `HALS_PlugInEngine::_TellHardwareToStart` (`0x1b77776f4`)：`cbz w3, 0x1b7777778` 跳过插件 `StartIO` 返回 `0 (noErr)`；
   - `AQMEIO_Base::AwaitIOCycle(1)` (`0x1a29aa550`) 装入 `#0xb2d05e00`（`3,000,000,000 ns` = `3.000 s`），无 IO 周期后超时回滚调用 `ChangeFromPlayingToPrewarming` (`0x1b763ff88`) 退回 `1 (Prewarming)` 并返回 `-66681`。

---

## 四、Phase 98A 最小可逆修复方案（100% 仅改 `userland/`，零内核改动，遵守 `arm64e` PAC 红线）

### 4.1 架构与 PAC 安全约束

- `ZizhanAudio.driver` 运行在 `audiomxd` 同进程地址空间内，但与 `libpong-ui18.dylib` 均以 `arm64` 编译（而系统 DSC 为 `arm64e`）。
- **严禁覆写 `audiomxd` 内系统 DSC `__AUTH` GOT**。统一采用 `dlsym(RTLD_DEFAULT, ...)` 获取 `AudioObjectGetPropertyData` / `AudioDeviceStop`，在非 `ptrauth_calls`（`arm64`）路径下按 `ZizhanAudioPlugIn.c` 既有 `setHostClock()` 同款模式剥离高 17 位 PAC 位（`((uintptr_t)(p) & ((1ULL << 47) - 1))`）后再调用，零 PAC 崩溃风险。

### 4.2 改动清单与可逆开关

1. **`userland/ZizhanAudioVdefGuard.h` + `userland/ZizhanAudioPlugIn.c`（默认开启，`zizhan_vdef_guard=0` 一键回滚）**：
   - 在独立串行队列 `gVdefGuardQueue` 上实现 `zizhan_vdef_drain_if_idle()`（绝不在 `StopIO` 持锁栈内同步调用）：仅当 `gIoUsers == 0 && gStartIOInFlight == 0` 时，通过 `'uidd'`（`kAudioObjectSystemObject = 1`, `CFSTR("VirtualAudioDevice_Default")`）解析 `vdefID` 并查询 `'goin'`（`kAudioDevicePropertyDeviceIsRunning`）；若 `pre_running != 0 && io_users == 0`，最多循环 4 次调用 `AudioDeviceStop(vdefID, NULL)` 直至 `post_running == 0` 或 `io_users != 0`，并通过 `syslog(LOG_NOTICE, "ZizhanAudio HAL: vdef_guard ...")` 输出实锤日志。
   - 双触发点：① `StopIO` 将 `gIoUsers` 归零后异步 `dispatch_after(150 ms, gVdefGuardQueue, "post_stopio")`；② `Initialize()` 注册 Darwin 通知 `com.zizhan.audio.drain_vdef`。
2. **`userland/zizhan-audio-session18.h` + `userland/ui_compat18.c`**：
   - 恢复 `AVAudioSession` `0x20000000` 默认原生透传（`ZIZHAN_AVAS_PREWARM_MODE_DEFAULT = 1`，仅显式 `zizhan_audio_prewarm=0/2` 才剥离/跳过）；
   - 在 `zizhan_haptics_dry=1` 且未设置 `zizhan_haptic_prewarm_native` 时 swizzle `-[UIFeedbackGenerator prepare]` 为 no-op，源头消除静音波次无谓触觉预热；
   - 在顶层非 `0x20000000` `AVAudioSession setActive:YES` 前发送 `notify_post("com.zizhan.audio.drain_vdef")` + `usleep(25000)`（受 `zizhan_vdef_guard=0` 门控）；
   - 在 `zizhan_hook_AudioQueueStart` 命中 `rc == -66681` 时输出 `ZIZHAN_AUDIO_START_ROUTE: <prog> rc=%d cat=%s out_port=%s out_uid=%s other=%d`，随后 `notify_post("com.zizhan.audio.drain_vdef")` + `usleep(60000)` 原地重试 1 次并记录 `retry_rc`（`AudioOutputUnitStart` `rc != 0` 同样输出 `ZIZHAN_AUDIO_START_ROUTE`）。
3. **主机回归单测**：扩展 `tools/zizhan/tests/zizhan-audio-plugin.py`（ASan/UBSan 状态机测试 + iOS 18 bundle 编译）与 `tools/zizhan/tests/zizhan-audio-session18.c`（ASan/UBSan 决策矩阵测试），全套纳入 `check-daily-use-host.py`。

---

## 五、Phase 98A 实机单波次验真记录（2026-12-18 16:07–16:15 CST — 精确命中证伪判据 2）

在冻结 `v63` 静音核（`b8bfc3e9`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，无 `zizhan_audio_prewarm=2`）+ 单窗口增量 `fix-phase98a-vdef-guard-v94-64g`（`OS 851ffb1a95a0`、`UI 4ef79df4394e`、`audio_hal 552e097bd978`，整盘 SHA-256 回读 `PASS`）上完成 100% 静音交付门禁单波次（详单见 [Phase 98A 报告](../progress/2026-12-18-phase98a-vdef-guard-live-refutation.md)）：

1. **守卫与探针链路 100% 生效（零崩溃、零 PAC 异常、零死锁）**：
   - `L1316`：`ZizhanAudio HAL: vdef_guard initialized notify_status=0`；
   - `L14198 / L19715 / L19905 / L20098 / L20253 / L20440 / L20624 / L20864 / L21082 / L21383 / L21679`（共 `11×`）：成功通过 PAC 剥离后的 `AudioObjectGetPropertyData('uidd')` 将 `VirtualAudioDevice_Default` 解析为 **`vdef=61`**，实时读出 `kAudioDevicePropertyDeviceIsRunning ('goin')`。
2. **严格命中 Carbon R13 证伪判据 2（直接证伪 `'vdef' mEngineState=1 Prewarming` 泄漏假说）**：
   - 在 `KumoneIOS` 激活前、`bili-universal` 每次 `setActive=1` 前以及每次 `AudioQueueStart rc=-66681` 后，实测 **`vdef=61` 全程 `pre_running=0 io_users=0`**（即 `'vdef'` 的 `HALS_IOEngine2::mEngineState` 本身已是 `0 Stopped`，从未卡在 `1 Prewarming`）；
   - 同波次首次捕获完整路由快照：**`ZIZHAN_AUDIO_START_ROUTE: bili-universal rc=-66681 cat=AVAudioSessionCategoryPlayback out_port=Speaker out_uid=Built-In Speaker other=0`**（`7×` 首次 + `7×` 原地重试 = `14×` 均返回 `-66681`，`dt_ms=3051..3087 ms`，`0` 次播放 `StartIO`，锁屏音 `session=3` 仍 `StartIO` `4,546` 帧）；
   - `delivery_gate_verdict == FAIL`（仅余 `OBS-17/C2`），其余全功能全绿（前置 USB-C `kicks=0` `2.733 s`、`18/18` App、`Safari/B 站` 2/2 运动、`Camera→Photos`、外屏与深睡、`0/13` 红线、`crash-triage blocking=0`、`22.562 s` 回 Android + 干净重启）。
3. **交接 Carbon R14 的 3 条全新实锤线索**：
   - **线索 1（排除 `'vdef'` `Prewarming` 后直指子设备解绑或非 `'vdef'` 目标设备）**：既然 `vdef=61` 的 `'goin' == 0` 且 `bili-universal` `out_uid=Built-In Speaker`，下一步在 `audiomxd` 内对 `kAudioHardwarePropertyDevices` 全部虚拟设备（`'vdef'`/`'vmus'`/`'vlow'`/`'vsyl'` 等）只读转储其 `UID`、`'goin'`、`kAudioAggregateDevicePropertyActiveSubDeviceList` 与 `kAudioDevicePropertyStreams`，即可一锤定音区分“B 站实际启动的是另一虚拟设备”还是“`vdef=61` 的活跃子设备表已丢弃 `Codec`”；
   - **线索 2（`session=2` 并非来自 `Calculator` 的 `UIFeedbackGenerator prepare`）**：即使已将应用侧 `-[UIFeedbackGenerator prepare]` swizzle 为 no-op，`L10739`（`16:09:47`，`Files` 窗口末尾、`Calculator` 尚未分配 GPU 槽之前）仍稳定触发 `session=2`（`write_mix=61`, `nonzero=0`）；
   - **线索 3（Safari 控制栏已呈 `🔊` 解静音态但 `WebKit.GPU` 仍滞留 `Ambient`）**：逐帧目视 `02-safari-03-play-t2.png` 与 `02-safari-08-unmuted.png` 确认画面与弹幕正常播放、左下角喇叭图标已非静音，但 `WebKit.GPU` 未向 `Playback` 迁移。

