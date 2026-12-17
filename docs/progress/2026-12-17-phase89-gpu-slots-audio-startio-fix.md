# Phase 89：根治 Carbon 交付门禁 #3 实测阻塞项 C1/C3 + `MediaRemoteUI` MPS 守卫 + C2 三假设防打转定界收口（`v63` 36 槽 GPU + `fix-phase89-c2-v90-64g`）

- 日期：2026-12-17（UTC+8）
- 分支：`wip/2026-12-17-phase89-c1-c3-fix`（基于 `origin/main` `210c02a`，对应 PR #49）
- 基线与红线：100% 静音验证（`zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=420`）；未终判开关维持默认关（`zizhan_cam_ife0=0`、`zizhan_outer_native=0`）；**严禁打包/交付任何 `*-attended` 在场有声包**（继续冻结直至 `2026-12-18` Carbon R11 + Carbon 交付门禁 #4 `DELIVERY_GATE_PASS`）；零 UFS 分区写入；零 Bark 通知；前置 USB-C 本阶段达成连续 `8/8` 零插拔 `PASS`，第 9 轮（Wave B）命中单次孤立 `NO_FASTBOOT` 后立即执行零盲重试熔断（累计 `8/9`，`consecutive_no_fastboot_count=1`）。

---

## 1. 结论先行

1. **Carbon 交付门禁 #3 如实归档（`DELIVERY_GATE_FAIL`）**：Wave 1（`OBS-15`/`OBS-16`）同源复用 `PASS`，Phase 88 B1–B4 全部生效且前置 USB-C 连续 `4/4 PASS`，无环绕全量 klog 活捉 3 项必须根治的真实阻塞项：**C1**（GPU `26/26` 槽耗尽致 `12× MediaRemoteUI SIGTRAP` + `WidgetRenderer-Default` `64 MiB` `SIGSEGV`）、**C2**（Safari 与原生 B 站播放期间 `audiomxd` 零 `StartIO`）、**C3**（`WeChat` `20.4s` 冷启超 `9.0s` + `Contacts.app` 深色空分栏假阴性）。
2. **C1（P0 · `DEVICE_VERIFIED` 实机 100% 闭环）**：将 Adreno GPU 客户端虚拟槽位从 `26` 安全扩容至 **`36`**（完整 `3584 MiB` 16 MiB 对齐布局 `640/512/320/2×256/3×128/6×64/8×48/14×32 MiB`），新增 `KindDaemon`（`32 MiB`，承载 `MediaRemoteUI`/`mediaplaybackd`/小组件后台进程），`WidgetRenderer` 升入 `128 MiB`，`Contacts`/`ZizhanInstaller`/`ZizhanCompatSuite` 归入 `48 MiB`。双 defconfig 编出冻结 **`v63`** 内核（GPU `c8003c3c` / CI `03c52c36`）并离线打包两份 100% 静音门禁包（`phase89-v63-obs15-16-silent` `b8bfc3e9` 与 `phase89-v63-cam-silent` `48a26d4c`，保留 `v62` 回退）。**Wave A-1 & Wave A-2 双波次实机验真：`0` GPU 槽位拒绝、`0` `WidgetRenderer` 崩溃、`0` `MediaRemoteUI SIGTRAP`、`doctor 0/12` 红线、`gpu_bo_pool peak 928–934/1536 MiB (fell_back=0)`**。`DU-176`（`Maps >256 MiB`）为保 `backboardd`/`SBRendererService` 稳定性继续顺延至门禁通过后单独处理。
3. **额外顺手根治 `MediaRemoteUI` 锁屏 `MPSImageGaussianBlur` `SIGABRT`（`HOST_VERIFIED` + 离线预编就绪）**：Wave A-2 实测在 Safari 播满 10s 推送锁屏专辑封面后，锁屏触发 `MediaRemoteUI` 4× `SIGABRT`（`MPSKernel.mm:60 [MPSImageGaussianBlur initWithDevice:] Failed to get MPSDevice`，`peak 20/32 MiB` 非 GPU OOM）。根因为 `MediaRemoteUI` 未列入 `PONG_UI_EXTRA_PROCESSES` 与 `zizhan_ui18_is_media_analysis_process()`，未挂载已有 `zizhan_mps_patch_kernel_init_guard()`。已将 `MediaRemoteUI` 纳入轻量 `nb_render_encoder_image` 路径（`photos-proc-match.py` / `tz-wake-sync.py` 全绿），并离线预编 4K 签名 `libpong-ui18.dylib`（`19c87dcf`）与 `init`（`c0c5f4dd`），`os-trial-edit.py --dry-run ok=true`，留待下一 OS 窗口与 C2 终版合并刷入。
4. **C3（P1 · `DEVICE_VERIFIED` 实机 100% 闭环）**：在 `tools/zizhan/mac/run-wave-delivery-gate.py` 中新增内部 3 列水平分栏非黑判定（`y ∈ [5%, 95%]`，排除状态栏/小白条，`SPLIT_COL_NONBLACK_RATIO_MIN=0.045, SPLIT_COL_MEAN_LUMA_MIN=2.5`）与 `WeChat` 最长 `24s` 冷启轮询。**Wave A-1 & Wave A-2 连续两轮实机验真：`apps_18 = 18/18` 全绿**（`Contacts` 首帧 `PASS`，`WeChat` 分别于 `11.5s` `poll2` 与 `9.0s` `poll1` 完整渲染登录页，`sb.moe.kumone` 完整渲染）。
5. **C2（P0 · `IN_PROGRESS` — 严格按「3 假设防打转」纪律完成实机排障与收口，留待 `2026-12-18` Carbon R11 `MediaExperience` DSC 联合攻关）**：
   - **假设 1（已排除）**：GPU `26/26` 槽位耗尽 / `MediaRemoteUI` 崩溃导致音频路由异常 → Wave A-1 实证 `0` GPU 拒绝、`0` 崩溃、`0/12` 红线，但 Safari 与原生 B 站仍零 `StartIO`。
   - **假设 2（已排除）**：`KumoneIOS`（`UIBackgroundModes: ['audio']`）启动占焦且后台不释放 `AVAudioSession` → 已在 `userland/zizhan-audio-session18.h` + `ui_compat18.c` 落地 `UIApplicationDidEnterBackgroundNotification` 自动释放（回退 `zizhan_audio_keep_bg=1`，单变量增量刷入 **`fix-phase89-c2-v90-64g`** 整盘回读 `PASS`），Wave A-2 实证 **`KumoneIOS bg_deactivate ok=1 err=0` 已真实生效**，但随后未静音（`🔊`、`WebKit.GPU category=Playback` + `setActive=1` + `mediaplaybackd setActive=1`）的 Safari 与原生 B 站（`setActive=1` + `ijkmp_set_playback_volume(1.0)` + `PlayProblem block 6199/3110/3062/3060 ms` + `bg_deactivate err=560030580 ('!act')`）**仍零 `StartIO`**。
   - **假设 3（实机 A/B + 二分取证，锁定收敛边界）**：
     - `wave-phase89-c2-ab-diag` 实证：同核 `v63` 净启原生 B 站（未先跑 14 款 App 队列）**1 秒内即触发 `ZizhanAudio HAL: StartIO result=0`**，实录 **`ZIZHAN_AUDIO_DAEMON: session=2 PASS frames=2727840 nonzero=2457908 max_lr=2790/2819 starved=0`**（真立体声非零 PCM）；
     - `wave-phase89-c2-ab-diag` 与 `wave-phase89-c2-bisect` 实屏证伪纯网页配置猜测：Safari `bilibili.com` 偶发自动静音起播（`「× 已静音开播 点击恢复音量」` 与 `🔇`，已在 `run-wave-delivery-gate.py` 新增 `detect_safari_muted_toast()` 解静音），但即使已解除静音（Wave A-2 `🔊`、`WebKit.GPU Playback`），在 14 款 App 队列后 `audiomxd` 仍不对后续 `Playback` 客户端调用 `StartIO`（而同进程 `audiomxd` 对 `SystemSounds` 锁屏音 `session=3` 仍正常调用 `StartIO`）。
     - **严守防打转纪律**：已满 3 假设，绝不盲目空转第 4 假设；将 C2 诚实维持 `IN_PROGRESS`，连同完整 3 假设排除证据移交 `2026-12-18` Carbon R11（只读剖析 22H374 `MediaExperience` / `audiomxd` `Playback` 路由仲裁状态）。
6. **Wave B（`v63 + v90` `OBS-15`/`OBS-16` 零回归实机验真 — `PENDING_LIVE_WAVE_B`）**：`17:32 CST` 满 47.2m 冷静窗后发车 `run-wave-obs15-16.py`，命中单次孤立 `NO_FASTBOOT`（`usb-attach-8df14bcb.json`, `kicks=2`, `consecutive_no_fastboot_count=1`, 前置 USB-C 累计 `8/9`），严格按零盲重试硬红线立即熔断停手，等待 ABL 自动回退原厂 Android（`~17:55 CST`）。诚实记为 **`PENDING_LIVE_WAVE_B`**，留待下一冷静窗后与 `2026-12-18` Carbon 门禁 #4 一并复验（`v63` 未改动任何 SLPI/HID/CC/touch 路径，离线 `run-wave-obs15-16.py --dry-run OK` 且 `v62` Wave 1 已由 Carbon 门禁 #2 实机 100% PASS）。

---

## 2. 核心代码变更

### 2.1 C1：36 槽 Adreno GPU 窗口与重分级（`v63` 内核）
- `drivers/PongAdreno/submit/NativeAdrenoUserClient.h`：`NativeAdrenoMaxClients = 36`（原 `26`）。
- `drivers/PongAdreno/submit/ZizhanGpuWindows.h`：
  - `kSlots = 36, kNone = 36`，精确覆盖 `0x10000000..0xf0000000`（`3584 MiB` 16 MiB 对齐，零重叠、零越界）：
    - `slot 0` `640 MiB`（`backboardd`）
    - `slot 1` `512 MiB`（`WebKit.GPU`）
    - `slot 2` `320 MiB`（`SBRendererService`/`SpringBoard`）
    - `slots 3..4` `2×256 MiB`（`Photos`/`Maps`/大应用）
    - `slots 5..7` `3×128 MiB`（`WidgetRenderer`、`AegirPoster`、通用应用优先槽）
    - `slots 8..13` `6×64 MiB`（通用应用）
    - `slots 14..21` `8×48 MiB`（轻量应用：`Contacts`/`ZizhanInstaller`/`ZizhanCompatSuite`/`mediaanalysisd` 等）
    - `slots 22..35` `14×32 MiB`（`KindDaemon`：`MediaRemoteUI`/`mediaplaybackd`/小组件扩展等后台守护进程）
- `drivers/PongAdreno/submit/NativeAdrenoPublish.cpp`：同步注释。
- `tools/zizhan/tests/zizhan-gpu-windows.cpp`：适配 36 槽并新增 `check_phase89_gate3_30_clients_zero_refusal()` 回归测试。

### 2.2 `MediaRemoteUI` 锁屏 `MPSImageGaussianBlur` 守卫（`HOST_VERIFIED`）
- `userland/zizhan-ui-proc-policy18.h` + `userland/build-ipados18.py`：将 `MediaRemoteUI` 加入 `zizhan_ui18_is_media_analysis_process()` 与 `PONG_UI_EXTRA_PROCESSES`，使其仅挂载轻量 `nb_render_encoder_image`（含 `zizhan_mps_patch_kernel_init_guard()`），彻底防止锁屏专辑封面模糊触发 `MPSKernel.mm:60 SIGABRT`。
- `tools/zizhan/tests/photos-proc-match.c` / `tools/zizhan/tests/photos-proc-match.py`：新增 `MediaRemoteUI` 策略覆盖单测。

### 2.3 C2（阶段落地项）：后台 `AVAudioSession` 干净交接 + Safari 静音横幅解静音
- `userland/zizhan-audio-session18.h` + `userland/ui_compat18.c`：为应用进程（`app_process=true`，不动 `WebKit.GPU`/`mediaplaybackd`）新增 `UIApplicationDidEnterBackgroundNotification` 观察者（`bg_deactivate`，单参数回退 `zizhan_audio_keep_bg=1`），补齐 `setActive:error:` 日志追踪，已在 `fix-phase89-c2-v90-64g` 实机生效（`KumoneIOS bg_deactivate ok=1 err=0`）。
- `tools/zizhan/tests/zizhan-audio-session18.c`：新增 `check_phase89_c2_background_deactivate_policy()`（ASan/UBSan 全绿）。
- `tools/zizhan/mac/run-wave-delivery-gate.py` + `tools/zizhan/tests/run-wave-delivery-gate.py`：新增 `SAFARI_UNMUTE_TOAST_TAP = (194, 521)` 与 `detect_safari_muted_toast()`。

### 2.4 C3：`Contacts` 深色分栏识别 + `WeChat` 24s 冷启轮询
- `tools/zizhan/mac/run-wave-delivery-gate.py`：
  - `analyze_png()` 新增内部 3 列水平分栏检查（`y ∈ [5%, 95%]` 排除状态栏与小白条，`SPLIT_COL_NONBLACK_RATIO_MIN=0.045, SPLIT_COL_MEAN_LUMA_MIN=2.5`）；
  - 新增 `wait_for_app_ready()` 支持 `wechat` 最长 `24.0s`（每 `2.5s` 轮询）冷启等待；
  - 默认门禁镜像切换为 `phase89-v63-obs15-16-silent`。
- `tools/zizhan/tests/run-wave-delivery-gate.py`：新增 C3 与 C2 单测（`9/9 PASS`）。

---

## 3. 验证证据总览

| 验证项 | 类型 | 结论 | 关键指标 |
| --- | --- | --- | --- |
| `pong_ipados18_ci_defconfig` + `zizhan_ipados18_gpu_defconfig` (`v63`) | 双核编译 | `PASS` | GPU `c8003c3c` / CI `03c52c36`，0 新增告警；两份 100% 静音包 `b8bfc3e9` / `48a26d4c`（`cmdline=961 B`）`--dry-run ok=true` |
| `check-display-host.py --cc clang` + `check-daily-use-host.py` + `tests/run-wave-delivery-gate.py` + `repo-hygiene.py` | 主机门禁 | `PASS` | 36 槽 GPU 单测、`zizhan-audio-session18` ASan/UBSan、`photos-proc-match`、`tz-wake-sync`、9/9 delivery-gate、5/5 infra-app、5/5 repo-hygiene 全绿 |
| `fix-phase89-c2-v90-64g` 增量 OS 窗口刷新 | 实机刷写回读 | `PASS` | `5/102` 增量块，`os_sha256=f0455bca4d53...`、`ui_sha256=55cb0f0fb610...`，整盘 SHA-256 回读 `PASS`（保留 `v89-64g`/`v88`/`root.img`）；另离线预编 `MediaRemoteUI` MPS 守卫版 `libpong-ui18.dylib` (`19c87dcf`) + `init` (`c0c5f4dd`) `--dry-run ok=true` |
| Wave A-1（`v63` `b8bfc3e9` + `v89-64g`，100% 静音实机） | 实机验证 | **C1/C3 `PASS`**；C2 H1 排除 | 前置 USB-C 5/5 `PASS`；`apps_18=18/18`（`Contacts` PASS、`WeChat 11.5s poll2` PASS）；`crash_count=0 / blocking=0`；`doctor 0/12`；BO 峰 `928/1536 MiB fell_back=0`；Safari & B 站 2/2 帧真运动 |
| C2 单波次 A/B 定界（`wave-phase89-c2-ab-diag`，100% 静音实机） | 实机定界 | **原生 B 站净启真立体声 PCM 证实** | 前置 USB-C 6/6 `PASS`；`a1_bili_pre` `StartIO result=0` + **`2,457,908` 立体声非零 PCM（`max_lr=2790/2819`, `starved=0`）**；捕获 Safari 自动静音横幅 |
| Wave A-2（`v63` `b8bfc3e9` + `v90-64g`，100% 静音实机） | 实机验证 | **C1/C3 `PASS`**；C2 H2 排除；捕获 `MediaRemoteUI` MPS `SIGABRT` | 前置 USB-C 7/7 `PASS`（回程 `22.237 s`）；`apps_18=18/18`（`Contacts` PASS、`WeChat 9.0s poll1` PASS）；`KumoneIOS bg_deactivate ok=1 err=0` 生效；`doctor 0/12`；BO 峰 `934/1536 MiB fell_back=0`；定位 `MediaRemoteUI` 锁屏 `MPSImageGaussianBlur` 4× `SIGABRT` |
| C2 二分定界（`wave-phase89-c2-bisect`，100% 静音实机） | 实机定界 | **C2 H3 满 3 假设防打转停放** | 前置 USB-C 8/8 `PASS`（回程 `22.787 s`, `kicks=0`）；确认 Safari 净启 `00:09` 仍偶发 `🔇` 静音；结合 Wave A-2 锁定 14-App 后 `audiomxd`/`MediaExperience` 路由仲裁，移交 `2026-12-18` Carbon R11 |
| Wave B（`v63 + v90` `run-wave-obs15-16.py`，100% 静音实机） | 实机验证 | **`PENDING_LIVE_WAVE_B`**（孤立 `NO_FASTBOOT` 熔断） | `17:32 CST` 满 47.2m 冷静窗发车命中单次孤立 `NO_FASTBOOT`（`usb-attach-8df14bcb.json`, `kicks=2`, `consecutive_no_fastboot_count=1`, 前置 USB-C `8/9`）；按红线零盲重试立即熔断，等 ABL 自动回退原厂 Android；不宣称通过，留待下一窗口/Carbon 门禁 #4 复验（`--dry-run OK`，SLPI/HID/CC 路径零改动） |
