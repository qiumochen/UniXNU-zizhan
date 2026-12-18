# Carbon R12 诊断归档：`OBS-17` / C2（14-App + Safari 后冷启 `Playback` 零 `StartIO`）22H374 机器码级唯一根因与最小可逆修复方案

日期：2026-12-18（UTC+8）  
适用目标：Xiaomi MIX Fold 2（`zizhan`, SM8475）— iPadOS 18.7.10 / `22H374` / Darwin 24  
对应缺陷：`OBS-17` / C2（P0 · 阻塞交付）  
对应实现阶段：Phase 97C（冻结 `v63` 静音核 + 单窗口增量 OS `fix-phase97c-prewarm-v93-64g`，100% 仅改 `userland/`）

---

## 一、背景与已排除假设总账（H1–H7）

在 Phase 89–95 跨 10 轮同架构实机对照中，交付门禁完整序列（`14-App -> Safari A/V -> 冷启 B 站`）稳定复现以下现象：

- **Phase 94（`v63 + v92-64g`，内置 `BuiltIn Codec` `Speaker` 路由）**：`bili-universal` 在 `14-App + Safari` 后冷启调用 `AVAudioSession setActive:YES` 成功返回 `ok=1 err=0`、VideoToolbox 正常解码画面运动，但音频渲染持续触发 `SDL_MonitorGetErrorInternal[PlayProblem] block 6116 / 3114 / 3070 ms`（`decode clock` 每 `~3.08 s` 仅推进 `+0.278 s = 3 × 4096 / 44100 Hz`），`ZizhanAudioPlugIn` 全程收到 **0 次 `StartIO`**；而 90 秒后锁屏音效 `lock.caf` 依然正常触发 `ZizhanAudioPlugIn: StartIO` 并输出 `4,642` 帧非零 PCM。
- **Phase 95（同机同核同 OS 反转顺序）**：在 `14-App + Safari` 之前先净启 B 站并逐步叠加 10 款系统应用、4 款第三方应用与 Safari，连续取得 **`5× StartIO PASS`**（最高 `2,176,124` 帧立体声非零 PCM、`starved=0`）。

跨轮次实机反证已彻底排除以下 7 项假设（后续禁止重复打转）：

| 编号 | 排除假设 | 实机证伪依据 |
| :--- | :--- | :--- |
| **H1** | GPU 26 槽耗尽 / `MediaRemoteUI` 崩溃 | `v63` 36 槽 + `v92` 全程 `blocking=0`、`0/12` 红线，Phase 94 仍 100% 复现 `0 StartIO`。 |
| **H2** | `KumoneIOS` 后台占焦未 `setActive:NO` | `v90`/`v92` 均已打印 `KumoneIOS bg_deactivate ok=1 err=0`；Phase 95 `T2` 打断后 B 站立即恢复 `1,388,238` 帧立体声 PCM。 |
| **H3** | Safari 自动静音配置或 `v63` 内核退化 | 同核同 OS Phase 95 `5× StartIO PASS`；单解静音无法清除 `mediaplaybackd` 遗留状态。 |
| **H4** | 外接雷电 `'ptbo'` 致 `'vdef'` 退化（R11 旧假设） | `v92` 切换 `iPad7,12 BuiltIn Codec`（实证 `Audio Route Updated: Speaker`，零 `'ptbo'`）后仍 100% 复现。 |
| **H5** | `v92` 内置 `BuiltIn Codec` 自身故障 / `mute=1` | Phase 95 `T0` 同核同 OS 净启 B 站首播即输出 `1,011,969` 帧立体声 PCM。 |
| **H6** | 14-App 或 Safari 永久损坏 `ZizhanAudio HAL` | Phase 94 失败后 90 s 锁屏音 `lock.caf` 经 `VirtualAudioDevice_SystemLocal` 仍正常触发 `StartIO`（`4,642` 帧），故障严格局限于 `VirtualAudioDevice_Default` (`'vdef'`)。 |
| **H7** | 前序 14 个 App 污染 `AudioSessionServer` | 零 14-App 参与、冷启后仅跑 `Safari -> Bilibili` 的对照波次同样 100% 复现 `0 StartIO` + `PlayProblem ~3.08 s`。 |

---

## 二、22H374 DSC 机器码级唯一根因证明

Carbon R12（100% 纯只读）结合 `22H374` `AudioToolbox`、`CoreAudio` 与 `VirtualAudio.plugin` 反汇编，完整闭环了 `VirtualAudioDevice_Default` (`'vdef'`) 空流预热闩锁死锁：

### 2.1 双虚拟音频设备隔离边界（`AudioToolbox`）

- `AQIONodeClient::SetRoutingBehaviorFromDictionary` 与静态虚拟设备路由表将媒体类 `Playback`/`Ambient` 客户端（`bili-universal`、`com.apple.WebKit.GPU`、`mediaplaybackd`）映射至 **`VirtualAudioDevice_Default` (`'vdef'`)**，将系统提示音（`SpringBoard` 锁屏音 `lock.caf`）映射至 **`VirtualAudioDevice_SystemLocal`**。
- 两者拥有各自独立的 `HALS_IOEngine2` 状态机，底层共同汇聚到 `ZizhanAudioPlugIn`（内置扬声器 `'pspk'`）。因此 `'vdef'` 死锁不影响 `SystemLocal` 锁屏音。

### 2.2 Step 1：`mediaplaybackd` 私有预热位 `opts=0x20000000` 将空闲 `'vdef'` 闩锁在空流 `EngineState::Prewarming (1)`

1. 全系统所有进程中，唯有 Safari / `AVPlayer` 后台守护进程 `mediaplaybackd` 会携带 Apple 私有预热位 **`0x20000000` (`1UL << 29`, `AVAudioSessionSetActiveOption_Prewarm`)** 调用 `-[AVAudioSession setActive:YES withOptions:0x20000000 error:]`。
2. 在 `CoreAudio` 中：
   - `HALS_IOContext_Legacy_Impl::Server_Internal_StartIOProcID` 在 `inIOProcID == NULL` 时将预热启动判定为 **`PlayRequest::Prewarm (1)`**；
   - `HALS_IOPrewarmManager::Start(PlayRequest)` 递增 `mPrewarmCount`（`[engine + 0x420]`），将 `HALS_IOEngine2::mEngineState`（`[engine + 0x430]`）从 **`0 (Off)` 推进至 `1 (Prewarming)`**。
3. 在 `VirtualAudio.plugin` 的 `VirtualAudio_Device::StartIOEngine` 中，Safari 静音/WebKit 分离预热瞬间活跃输出/输入流链表（`[va_dev + 0x2b0]` / `[va_dev + 0x308]`）为空，函数直接短路跳过下游物理子设备 `ZizhanAudioPlugIn::StartIO` 并返回 `noErr`。
4. Safari 退后台时，`com.apple.WebKit.GPU` 规整调用 `setActive:NO`，但后台守护进程 `mediaplaybackd` **既不调用 `setActive:NO`，也不接收 UIKit `UIApplicationDidEnterBackgroundNotification`**，导致 `'vdef'` 被永久遗留在 **`mPrewarmCount >= 1, mPlayCount == 0, mEngineState == 1 (Prewarming)` 但底层 `ZizhanAudioPlugIn` `users == 0` 未启动** 的半死状态。

### 2.3 Step 2：后续冷启 `Playback` 客户端在 `HALS_IOEngine2::_StartIO` 短路返回 `noErr` 并死等 `3.000 s` 超时 `-66681`

1. 冷启 `bili-universal` 调用 `AudioQueueStart` -> `audiomxd` `AQMEIO_Base::StartIO_Sync()` -> `AQMEIO_HAL::StartIO_Primitive()` -> `AudioDeviceStart(vdef, mIOProcID)`（`PlayRequest::Play = 0`）。
2. 进入 `CoreAudio` `HALS_IOEngine2::_StartIO` 后：
   - `ldar` 读出旧态 **`oldEngineState == 1 (Prewarming)`**；
   - 因 `oldEngineState != 0`，指令 `cmp w8, #0x0; csel w24, wzr, w9, ne` 将 **`needHardwareStart` 清零为 `0`**；
   - `stlr` 将 `mEngineState` 改写为 `2 (Playing)` 后，因 `needHardwareStart == 0` 直接跳过硬件流与 IO 周期启动，返回 **`0` (`noErr`)**。
3. 上层 `AQMEIO_Base::StartIO_Sync()` 收到 `noErr` 后进入 `AQMEIO_Base::AwaitIOCycle(1)`，等待常量 **`3,000,000,000 ns`（精确 `3.000 s`）** 首帧 IO 回调；因硬件 IO 从未启动，回调率 0 Hz，满 `3.000 s` 超时后调用 `StopIO_Primitive()` 并向客户端返回 **`-66681` (`0xfffefb87`, `kAudioQueueErr_CannotStart`)**。
4. `StopIO_Primitive()` 将 `mPlayCount` 减回 `0`，但由于 `mediaplaybackd` 泄漏的 `mPrewarmCount >= 1`，状态机走 `ChangeFromPlayingToPrewarming` 退回 **`1 (Prewarming)`** 永不归零——形成永久 `1 <-> 2` 空转死循环（每次重试预填 3 块 `4096` 样点缓冲推进 `decode clock +0.2786 s` 后卡死 `3.000 s`）。

### 2.4 为何 Phase 95 同机同核 `5× StartIO PASS` 必不触发

- `T0`/`T1`/`T2` 全部在 Safari 运行之前执行（`mPrewarmCount == 0`，每次 `0 -> 2 -> 0` 干净起停）。
- `T3 Safari` 启动前，仍停留在播放页的 B 站已先一步启动 `session=8` 进入真正推流的 `mEngineState == 2 (Playing)`（`users=1`）并连续推流 81 秒完整包住整个 `T3 Safari` 窗口；因此 `mediaplaybackd` 的 `0x20000000` 发生在活跃流非空的 `2 (Playing)` 态，从未触发 `0 -> 1` 空流预热闩锁。

### 2.5 同源次级分支（R12-B）双保险覆盖

纯静态反汇编无法 100% 排除的唯一边界是：**剥离 `0x20000000` 后，`mediaplaybackd` 以 `opts=0x0` 激活且退后台不释放的空闲 `CMSession` 是否仍对 `'vdef'` 产生二次路由干扰（R12-B）**。因此补丁在单一 `userland/` 窗口内同时提供默认剥离模式（`mode=0`）、原生回退（`mode=1`）与跳过 `mediaplaybackd` 纯预热激活（`mode=2`），无需二次编译即可单参数切换验证。

---

## 三、最小可逆修复方案（100% 仅改 `userland/`，零内核/`init` 改动）

### 3.1 启动参数矩阵（`/chosen zizhan-boot-args`）

| 启动参数 | `prewarm_mode` | 行为语义 | 用途 |
| :--- | :---: | :--- | :--- |
| 缺省或 `zizhan_audio_prewarm=0` | `0` | `setActive:YES` 时精准剥离 `0x20000000ul`（保留 `NotifyOthers` 等其他标志位） | 默认生产修复（根除 R12-A 空流预热闩锁） |
| `zizhan_audio_prewarm=1` | `1` | 100% 原生透传 | 单参数零重编回退 |
| `zizhan_audio_prewarm=2` | `2` | 对 `mediaplaybackd` 纯预热激活（`active=YES && opts == 0x20000000ul`）直接返回 `YES`，其余仅剥离 `0x20000000ul` | 单参数兜底 R12-B |
| `zizhan_audio_probe=0` | — | 关闭 `_AudioQueueStart` / `_AudioOutputUnitStart` GOT 只读探针 | 探针零侵入回退 |

### 3.2 代码改动清单

1. **`userland/zizhan-audio-session18.h`**：新增 `ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM` (`0x20000000ul`)、`zizhan_audio_should_skip_prewarm_activate()` 与 `zizhan_audio_effective_activate_options()`（纯 C 零外部依赖，便于主机 ASan/UBSan 回归）。
2. **`userland/ui_compat18.c`**：
   - 在 `zizhan_avas_set_active_options` 接入 `zizhan_audio_prewarm_mode()`（基于缓存 `boot_option()`），默认剥离 `0x20000000ul` 并向 `orig` 及单次重试路径统一传入 `eff_opts`；输出向后兼容 `zizhan-audio-timeline.py` 正则的日志 `ZIZHAN_AUDIO_SESSION: <proc> setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0`（`mode=2` 跳过时输出 `skipped_prewarm=1 raw_opts=0x20000000 mode=2`）。
   - 复用 `zizhan_rebind_image_got` 对应用镜像中的 `_AudioQueueStart` 与 `_AudioOutputUnitStart` 接入只读计时探针 `ZIZHAN_AUDIO_START_PROBE`（记录 `rc`、`dt_ms`、`avas_active`，限流 `< 16` 条或 `rc != 0 || dt_ms >= 500` 必打，`zizhan_audio_probe=0` 可关闭）。
3. **`tools/zizhan/tests/zizhan-audio-session18.c`**：新增 `check_phase97c_prewarm_latch_policy()`，全量覆盖 `mode=0/1/2`、`NotifyOthers` 保留、`setActive:NO`、`NULL` 进程名与跨进程边界，纳入 `check-daily-use-host.py` 门禁。

---

## 四、实机验真判定准则

在冻结 `v63` 默认静音核 + `fix-phase97c-prewarm-v93-64g` 上复跑完整交付门禁序列（`14-App -> Safari A/V -> 冷启 B 站 -> Camera->Photos -> 外屏/深睡`），要求同时满足：

1. 观测到 `mediaplaybackd` 预热位被剥离：`ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0`；
2. 冷启 `bili-universal` 命中 `ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=0 (0x0) dt_ms=<50`，无 `-66681` / `3000 ms` `PlayProblem` 阻塞；
3. Safari & B 站阶段均触发 `ZizhanAudioPlugIn: StartIO` 并输出立体声非零 PCM（`nonzero > 100,000`、`max_lr > 1000`、`starved=0`），`delivery_gate_verdict == PASS`、`audio_timeline.verdict == startio_healthy`、`18/18` App、`0/12` 内核红线、`blocking=0`，且 `zizhan-delivery-gate-audit.py` 输出 `MACHINE_PASS`（保留 `carbon_visual_signoff_required=true` 待独立 Carbon 交付门禁 #4 终审）。

---

## 五、Phase 97C 实机双波次对照结果（2026-12-18 10:53–12:56 CST）

在冻结 `v63` 静音核 + `fix-phase97c-prewarm-v93-64g`（`OS b93c4ae75c73`, `UI 85d7f4526ece`）上完成双波次 100% 静音实机对照（详单见 [Phase 97C 报告](../progress/2026-12-18-phase97c-c2-prewarm-live-refutation.md)）：

- **探针层面实机确认（PASS）**：两波次均在冷启 `bili-universal` 上 6× 连续捕获 `ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3047..3100 avas_active=1`，首次在实机实锤 3.000 s `AwaitIOCycle` 超时与 `-66681` 错误码。
- **修复假设层面双双证伪（R12-A / R12-B 均未解死锁）**：
  - **Wave 1（`zizhan_audio_prewarm=0` 剥离模式，`b8bfc3e9`）**：命中 `2× mediaplaybackd prewarm_stripped=0x20000000->0x0`，仍 6× `rc=-66681` + `0 StartIO`；
  - **Wave 2（`zizhan_audio_prewarm=2` 完全跳过模式，`0260b333`）**：命中 `2× mediaplaybackd skipped_prewarm=1 raw_opts=0x20000000 mode=2`（完全跳过原生 ObjC `setActive`），`18/18` App / `0` 红线 / `blocking=0` 全绿，但 `bili-universal` **仍 6× 命中 `rc=-66681 dt_ms=3052..3100` + `0 StartIO`**（锁屏 `session=3` 仍正常 `StartIO` `4,722` 帧）。
- **结论**：阻断 `mediaplaybackd` ObjC `AVAudioSession setActive(0x20000000)` 并非解除 `OBS-17` 的充分条件（`OBS-17` 维持 `IN_PROGRESS`）。已保留可逆参数与 `ZIZHAN_AUDIO_START_PROBE` 探针，交接 **Carbon R13** 转向排查绕过 ObjC `AVAudioSession` 的 C/XPC 预热路径及 14-App 中段必现的 `session=2` 静音流之后 `'vdef'` 状态机退化根因。
