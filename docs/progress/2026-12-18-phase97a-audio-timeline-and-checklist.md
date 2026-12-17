# Phase 97A（2026-12-18）：纯主机落地 `zizhan-audio-timeline.py` 音频时间线诊断器 + 同步交付门禁清单

- **时间**：`2026-12-18 06:50 – 07:05 CST`（100% 纯主机零触机、短平快收口，与并行只读 **Carbon R12** 零冲突）
- **源码基线**：`origin/main` `bdcb7e9`（PR #55 合入态）→ PR #56 分支 `wip/2026-12-18-phase97a-audio-timeline-and-checklist`
- **硬红线恪守**：100% 零设备触碰（零 `adb`/`fastboot`/`lan-rescue` 写入或引导）、零 `drivers/`/`userland/`/`wave-*` 修改、冻结 `v63` 静音核与 `v92-64g`、零 `*-attended` 在场有声包、零 `work/` 删除、零隐私入库。

---

## 1. 一句话核心结论

1. **落地零外部依赖音频全链路取证器 `tools/zizhan/mac/zizhan-audio-timeline.py`（`HOST_VERIFIED`）**：
   - 纯 Python stdlib 只读解析单个 `klog` 或波次目录（自动按时序拼接 `klog-boot-early.txt` + 主 `klog` 并去重、容忍 console ring NUL 字节与行内交错），结构化输出 `--json`、紧凑人类摘要与 `--compare <dirA> <dirB>` 差异对比；
   - 离线单元测试 `tools/zizhan/tests/zizhan-audio-timeline.py` **`7/7 PASS`** 并已接入 `tools/zizhan/mac/check-daily-use-host.py`；
   - 本机只读实日志回放 100% 精准识别 Phase 91 `hal_not_mounted`、Phase 94 `cold_startio_blocked` 与 Phase 95 `startio_healthy`（`5× StartIO PASS`），为即将启动的 Phase 97B（Carbon R12 C2 修复实机验真）与 Carbon 交付门禁 #4 提供一键机器可读音频取证能力。
2. **同步刷新 `HUMAN_CHECKLIST.md` 与 `STATUS.md` 至最新 `v63 + v92-64g` 实态**：
   - 将 `HUMAN_CHECKLIST.md` 永久交付门禁公告由 `2026-12-17` Phase 87 / Gate #1 / `v62` 同步至 Carbon 交付门禁 #1/#2/#3 真实状态与 `v63 + fix-phase94-codec-init-v92-64g` 清零项（`OBS-15`/`OBS-16` 门禁 #2/#3 及 Phase 90 Wave B `100% PASS`、C1/C3/`MediaRemoteUI` MPS/`bindfs_allow`/`BuiltIn Codec Speaker` `18/18` App、`blocking=0`、`0/12` 红线）；
   - 明确登记当前唯一剩余 P0 交付阻塞项 **`OBS-17`（C2：`14-App + Safari` 后新建冷启 `Playback` 客户端零 `StartIO`，并行只读 Carbon R12 定因中）**，严守全部 `v59` 在场包 `BLOCKED_BY_OBS15_OBS16` 及零 `v63` `*-attended` 包冻结直至独立 Carbon 交付门禁 #4 `DELIVERY_GATE_PASS`。

---

## 2. `zizhan-audio-timeline.py` 核心能力与实日志脱敏回放汇总

### 2.1 结构化提取字段
- `hal_mount`：`Darwin24 board HAL view`（`bindfs_ok` / `bindfs_result` / `bindfs_errno`）、`AudioServerPlugIn factory accepted`（`audio_hal_loaded`）、`routing mode=...`、`mute set object=...` / `volume set` 状态变迁、应用侧 `Audio Route Updated` 与未实现属性选择器统计；
- `daemon_sessions` & `daemon_summary`：关联 `ZIZHAN_AUDIO_DAEMON` `start`/`PASS` 与 `ZizhanAudio HAL` `StartIO`/`StopIO`，按阶段精准归类 `playback`、`boot_or_system_sound`、`silent` 与 `active_unclosed`（输出 `nonzero`、`max_lr`、`starved`、`has_out`、`write_mix`）；
- `av_session_events`：按进程与全局聚合 `Ambient` vs `Playback` 类别、`setActive(1/0)`、`opts=0x20000000` 未失活计数、`bg_deactivate`（含 `err=560030580 / '!act'` IsBusy 计数）；
- `play_problems`：`PlayProblem` 阻塞计数/严重阻塞（`>=2500 ms`）/最大时长、`decode clock` 音频回调停摆特征对（`dt_ms >= 2000` 且 `0 < d_clock <= 0.40 s`）与 `SystemSounds`（含锁屏短音）计数；
- `diagnosis` & `--compare`：自动判定 `hal_not_mounted` / `cold_startio_blocked` / `startio_healthy` / `startio_degraded` / `no_playback_exercised` / `insufficient_log`，并支持双波次一键对比。

### 2.2 本机只读历史日志回放实测摘要（零原始日志入库）

| 历史波次 | 拼接去重行数 | `hal_mount` | `daemon_summary` | `av_session_events` 关键项 | `play_problems` / `SystemSounds` | 自动判定 `verdict` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Phase 91**（`wave-phase91-v63-v91-delivery-gate`） | `26,513`（去重 `7,653`） | `bindfs_ok=False` (`result=-1, errno=1`), `loaded=False`, `routes=[<empty>]` | `hal_StartIO=0`, `playback=0` | `Ambient=1, Playback=1, opts_0x20000000_unrel=2` | `PlayProblem=7(severe=6, max=6143ms)`, `stall_pairs=4`, `SystemSounds=0` | **`hal_not_mounted`** |
| **Phase 94**（`wave-phase94-v63-v92-delivery-gate`） | `27,579`（去重 `7,841`） | `bindfs_ok=True`, `loaded=True`, `mode=builtin-codec`, `mute=[obj7:1->0]`, `routes=[Speaker]` | `hal_StartIO=3`, `playback=0`, `syssound=2`, `silent=1` | `Ambient=1, Playback=1, opts_0x20000000_unrel=2, bg_busy=0` | `PlayProblem=8(severe=7, max=6116ms)`, `stall_pairs=6(stalled=True)`, `SystemSounds=2(lock_clicks=1)` | **`cold_startio_blocked`** |
| **Phase 95**（`wave-phase95-c2-culprit-bisect`） | `29,224`（去重 `7,895`） | `bindfs_ok=True`, `loaded=True`, `mode=builtin-codec`, `mute=[obj7:1->0]`, `routes=[Speaker]` | `hal_StartIO=9`, **`playback=5 (stereo=5)`**, `max_pb_nz=2,176,124`, `max_lr=13058/13058`, `starved=0` | `Ambient=1, Playback=1, opts_0x20000000_unrel=1, bg_busy=3 ('!act')` | `PlayProblem=18(severe=4, max=3504ms)`, `stall_pairs=0(stalled=False)`, `SystemSounds=1` | **`startio_healthy`** |

- **`--compare Phase 94 Phase 95` 核心差异**：
  - `verdict: cold_startio_blocked -> startio_healthy`
  - `playback_startio_pass: 0 -> 5 (+5)`，`hal_startio_total: 3 -> 9 (+6)`
  - `max_playback_nonzero_pcm: 0 -> 2,176,124 (+2,176,124)`
  - `decode_clock_stall_pairs: 6 -> 0 (-6)`，`severe_play_problems(>=2500ms): 7 -> 4 (-3)`，`bg_deactivate_err_is_busy('!act'): 0 -> 3 (+3)`

---

## 3. 主机全套件验证与下一步

- 全套纯主机门禁（`tests/zizhan-audio-timeline.py` `7/7`、`check-daily-use-host.py`、`check-display-host.py --cc clang`、`tests/repo-hygiene.py`、`porting-record.py check --base bdcb7e9`、只读 `lan-rescue.py preflight-host --check-wired-adb`）全绿通过。
- **下一步**：手机继续保持 100% 干净原厂 Android 满冷静窗待命，等待并行只读 **Carbon R12** 定案 C2（`OBS-17`）根因后零等待进入 **Phase 97B** 集成与实机验真，再由独立 **Carbon 交付门禁 #4** 终审。
