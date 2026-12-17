# Phase 90：`v63` Wave B `OBS-15/16` 实机 100% 闭环 + `fix-phase90-mps-v91-64g` 单变量刷入回读 + `2026-12-18` Carbon R11 C2 只读取证包与 `DU-176` 可行性简评

- 日期：2026-12-17（UTC+8，18:48 – 19:50 CST）
- 分支：`wip/2026-12-17-phase90-waveb-v91-c2dossier`（基于 `origin/main` `f367824`，对应 PR #50）
- 红线与边界：100% 静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=420`）；零 `drivers/` 改动、零重编 `v63` 内核（冻结 `c8003c3c` / `03c52c36` 与静音包 `b8bfc3e9` / `48a26d4c`）；严禁对 C2 发起第 4 条猜测性修改；**严禁打包/交付任何 `*-attended` 在场有声包**（继续冻结直至 `2026-12-18` Carbon R11 + Carbon 交付门禁 #4 `DELIVERY_GATE_PASS`）；零 UFS 分区写入；零 Bark 通知；零 `work/` 删除。

---

## 1. 结论先行

1. **Step 1 — Wave B（`v63` 36 槽核 `OBS-15`/`OBS-16` 零回归）实机 `100% PASS`（`DEVICE_VERIFIED`）**：
   - 在 `57.7 min` 凉态（`uptime_s=3463s`, `27.7 °C`, `100%`）下一次发车成功（`usb-attach-d42945f5.json PASS`, `kicks=2`, `dt_to_fastboot_s=109.372 s`, `pre_reset_to_reboot_s=3.042 s`, `fastboot boot 2.740 s`），将 Phase 89 孤立 `NO_FASTBOOT` 计数清零为 `0`。
   - 逐帧肉眼复核 `summary.json` / `doctor.json` / `crash-triage.json` 及全部关键 PNG：冷启**首拉控制中心第 1 页完整渲染**（`white=5.236% > 3.5%`, `blue=2417 > 400`, `nonblack=84.98%`）、方向锁定 `0 -> 1 (lock_ori=4) -> 0`（可见红锁图标与「旋转锁定：打开/关闭」横幅）、第 2 页媒体播放器（`diff=5.98`, `95.424%`）、背景点击关闭（`diff=43.264`）、**25° 四向旋转 `[4, 1, 3, 2, 4] == [4, 1, 3, 2, 4]`**、合盖/展开防残留标志 `1 -> 0`、SLPI/HID 右手系陀螺仪正极性（`hid_gyro_invert=0, hid_low_tilt=1`）、`Unbalanced calls=0`、`nil layer=0`、**`klog-doctor --strict PASS 0/12` 红线**（`1,286,082 B`，`slot_none_free=0`，`BO peak 429/1536 MiB fell_back=0`，`DHCP direct_fast 2638 ms`，`default_on 10/10`，`default_off_all_clean=true`）、**`crash-triage rc=0, total=0, blocking=0`**，纯内存 `24.899 s`（`kicks=0`）一次返回 Stock Android 并完成 `1× lan-rescue.py reboot`。
   - 至此，**冻结 `v63` 内核上的 `OBS-15`/`OBS-16` 零回归已完全实机闭环**（不再是 `PENDING_LIVE_WAVE_B`）。

2. **Step 2 — 单变量增量刷入 **`fix-phase90-mps-v91-64g`** 整盘回读 `PASS`（已激活并保留完整回退链）**：
   - 将 Phase 89 离线预编的 4K 签名产物（`libpong-ui18.dylib` `19c87dcf...`，含 C2 `bg_deactivate` + `MediaRemoteUI` MPS 守卫；`init` `c0c5f4dd...`，含 `PONG_UI_EXTRA_PROCESSES` `MediaRemoteUI`）通过 `os-trial-edit.py --activate --reboot-android-after --wait-fresh-android` 单变量增量刷入 64 GiB 根卷（仅写入 `6/102` 增量块）。
   - 哈希与校验：`os_sha256=885527778c95...`（原 `f0455bca4d53...`）、`ui_sha256=19c87dcfc585...`（原 `55cb0f0fb610...`）、`init=c0c5f4dd7d49...`、`manifest_sha256=1104fd34238b...`，`app-preflight.py` 整盘 SHA-256 回读 **`PASS`**，`NIGHT_OS_TRIAL` 切换为 `fix-phase90-mps-v91-64g`（保留 `v90-64g`/`v89-64g`/`v88-64g`/`root.img` 全部回退链），自动完成 `1× lan-rescue.py reboot` 并进入 `46.8 min`（`2810 s`）零 ADB 冷静窗。

3. **Step 3 — 产出 `2026-12-18` Carbon R11 C2 高密度只读取证包 + `DU-176` 纯主机可行性简评**：
   - 完整取证简报落盘于本机私有工作区 `$ZIZHAN_SRC/work/ipa-compat-1210/c2-carbon-r11-dossier.md`（脱敏核心摘要见第 2、3 节），未修改任何源码。
   - **活捉 C2 两项关键一手法证**：
     1. **`Wave A-2` `bili-universal bg_deactivate ok=0 err=560030580` 实为 `0x21616374 = '!act' = AVAudioSessionErrorCodeIsBusy`**（`userland/zizhan-audio-session18.h:221` 注释误标为 `'!ini'`），直接证明 `AudioSessionServer` 已认为 `bili-universal` 存在正在运行的活跃 I/O 对象（对应 `ijkplayer` 连续 `PlayProblem block 6199/3110/3062/3060 ms` 回调饥饿），但 `audiomxd` 全程未向 `ZizhanAudio HAL (client=68)` 调用 `StartIO`——而 38 秒后锁屏瞬间，同一 `audiomxd[86]` 进程立即为 `SystemSounds` 调起 `StartIO`（`session=3 PASS nonzero=4282`）；
     2. **逐帧目视纠偏 `bisect` `s2_bili`**：`s2_bili_after_s0_s1-04-play2.png` 与 `liveA-bili-play.png` 均被系统定位服务弹窗遮挡在首页，从未进入视频播放页（`0` 行 `ijkmp`/`AVAudioSession`），避免明日 Carbon R11 误将 `s0+s1` 归因为致病触发器；
     3. 结合 22H374 拆解 DSC，整理出 `MediaExperience`（`MXSessionManager(VAUtilities)` `systemSoundLocalVADID` vs `defaultVADID`/`musicVADID`、`_cmsmSetVADRouteConfiguration`、`_vaemSetRouteConfigurationDictionaryOnVAD`）与 `AudioSessionServer`（`mapSession:isInput:toDevice:`、`AudioSessionServerSetClientPlayState`、`activateSession:options:` bit 29 `0x20000000` 掩码）4 条精确切入路径。
   - **`DU-176`（`Maps >256 MiB`）可行性简评**：基于 Phase 85 实机峰值（`Maps[373]` `slot 4 peak 255/256 MiB` → `SIGABRT | VectorKit received null buffer from Metal`）与 `v63` 36 槽布局，推荐待 Carbon 交付门禁 #4 通过后再实施**不减 36 槽并发的方案 A**（`backboardd 640->576 MiB` [+209M / 1.57× 历史峰值] + `SBRendererService 320->256 MiB` [+74M / 1.41× 历史峰值] → 新增 `KindMaps` 优先 `slot 3 384 MiB`，`Photos` 保留 `slot 4 256 MiB`，其余 31 槽零改动），本轮严守零 `drivers/` 修改。

4. **Step 4 — `v63 + fix-phase90-mps-v91-64g` 实机交付门禁验真命中孤立 `NO_FASTBOOT` 熔断（`PENDING_LIVE_V91_GATE`）**：
   - `19:45 CST` 满 `46.8 min` 冷静窗（`uptime_s=2810s`, `28.1 °C`, `preflight-host ok=true`）发车 `run-wave-delivery-gate.py`，命中单次孤立 `NO_FASTBOOT`（`usb-attach-5f860298.json`, `kicks=2`, `pre_reset_to_reboot_s=2.897 s`, `seen_fastboot_objects=false`, `consecutive_no_fastboot_count=1`, 前置 USB-C 累计 `9/11`）。
   - 严格按硬熔断纪律**立即停止所有实机与 USB 操作（零盲重试）**，等待 ABL 自动回退原厂 Android（`~20:05–20:08 CST`）。诚实记录 **`fix-phase90-mps-v91-64g` 实机清零 `MediaRemoteUI` MPS 崩溃为 `PENDING_LIVE_V91_GATE`**（已落盘整盘回读 PASS，待 `2026-12-18` Carbon R11 + Carbon 交付门禁 #4 一并实机闭环）。

---

## 2. C2（`OBS-17`）脱敏实证对比与 Carbon R11 切入点摘要

| 实机波次 | `SystemSounds` (`session=1/3`) | `KumoneIOS` | Safari (`WebKit.GPU` + `mediaplaybackd`) | 原生 B 站 (`bili-universal`) | 关键结论 |
| --- | --- | --- | --- | --- | --- |
| `ab-diag`（净启直跑） | `StartIO PASS` (`vol=0.1660`) | `Playback 1->0`, `setActive=1`（打断 `session=2` -> `StopIO`） | `Ambient` + `mediaplaybackd 0x20000000` -> `StartIO=0` | **`a1_bili_pre` 1s 内 `StartIO PASS` (`2,457,908` 立体声 PCM, `max_lr=2790/2819`)**；`b2_bili_post_kumone` 再次 `StartIO` | 排除 `v63` 内核/HAL 音频退化 |
| `Gate3-w2` / `Wave A-1` / `Wave A-2`（14-App 序列后） | 首尾两次 `StartIO PASS` (`vol=0.1660`, `nonzero=4282..5165`) | `Playback 1->0`, `vol=0.0604`, `setActive=1`；Wave A-2 `bg_deactivate ok=1` | 未静音 `🔊` `00:07`、`WebKit.GPU Playback 1->0` + `setActive=1` + `mediaplaybackd 0x20000000` -> **`StartIO=0`** | `setActive=1 ok=1` ×3、`first frame decoded`、`PlayProblem 6199/3110/3062/3060 ms`、**`bg_deactivate err=560030580 ('!act' = IsBusy)`** -> **`StartIO=0`** | `AudioSessionServer` 已认为 B 站有活跃运行 I/O，却未触发 `ZizhanAudio HAL (client=68)` `StartIO` |
| `bisect` | `StartIO PASS` | 未跑 | `s0` 自动静音（`🔇`） | 逐帧复核确认被定位弹窗遮挡首页（`0` 行 `ijkmp`） | 不可作为 `s0+s1` 致病归因依据 |

**Carbon R11 4 条精准只读切入路径（22H374 DSC）**：
1. **`MediaExperience` VAD 分流**：`MXSessionManager(VAUtilities)` `systemSoundLocalVADID` vs `defaultVADID` / `musicVADID` / `lowLatencyVADID`、`-[MXCoreSession willRouteToOnDemandVADOnActivation]`、`_cmsmSetVADRouteConfiguration`、`_vaemSetRouteConfigurationDictionaryOnVAD`（为何 `SystemSounds` 恒通 `client=68`，而 `Playback` 在 14-App 后未落到 `ZizhanAudioDevice`）。
2. **`AudioSessionServer` 会话映射与活跃 I/O**：`-[AVAudioSessionServerPriv(ServerProtocol) mapSession:isInput:toDevice:]`、`AudioSessionServerSetClientPlayState`、`AudioSessionServerActivateWithFlags`（含 `0x20000000` bit 29 标志）→ `HALS_System::SetIOContextIsRunning` / `HALS_Device::Server_Internal_StartIOProcID`。
3. **`MXCoreSession` 应用状态/打断/后台断言**：`_CMSessionMgrHandleApplicationStateChange`、`_MXCoreSessionBeginInterruption_WithSecTaskAndFlags`、`playbackAssertionRef`（核查 `apps_18` 预启 `bili-universal` 后切后台 118s 再回前台，及 `mediaplaybackd` `0x20000000` 激活未失活是否锁住路由/打断状态）。
4. **附带细节**：`userland/zizhan-audio-session18.h:221` 宏名/注释将 `560030580`（`'!act'` `AVAudioSessionErrorCodeIsBusy`）误写为 `'!ini'`，待 Carbon R11 定案修复 C2 时一并清理。

---

## 3. 验证证据总览

| 验证项 | 类型 | 结论 | 关键指标 |
| --- | --- | --- | --- |
| Wave B（`v63` `b8bfc3e9` + `v90-64g` `run-wave-obs15-16.py`） | 100% 静音实机 + 逐帧目视 | **`PASS` (`DEVICE_VERIFIED`)** | `usb-attach-d42945f5.json PASS` (`2.740 s`, `consecutive_no_fastboot_count -> 0`)；首拉 CC P1 `white=5.236%/blue=2417`、方向锁 `0->1->0`、P2 媒体 `diff=5.98`、25° 四向旋转 `[4,1,3,2,4]`、合盖标志 `1->0`、右手系陀螺仪、`Unbalanced calls=0`、`0/12` 红线（`1,286,082 B`）、`crash=0 / blocking=0`、BO 峰 `429/1536 MiB fell_back=0`、`DHCP 2638 ms`、`24.899 s` 回原厂 Android + `1× reboot` |
| `fix-phase90-mps-v91-64g` 单变量增量刷入 | 实机刷写 + 整盘回读 | **`PASS` (`INSTALLED`)** | `6/102` 增量块、`os_sha256=885527778c95...`、`ui_sha256=19c87dcfc585...`、`init=c0c5f4dd7d49...`、`manifest_sha256=1104fd34238b...`、`app-preflight.py` 全盘回读 `PASS`、`NIGHT_OS_TRIAL` 激活（保留 `v90`/`v89`/`v88`/`root.img`）+ `1× reboot` |
| Carbon R11 C2 取证包 + `DU-176` 可行性简评 | 纯主机只读分析 | **`DONE`** | 落盘 `$ZIZHAN_SRC/work/ipa-compat-1210/c2-carbon-r11-dossier.md`（零 `drivers/` 改动、零 C2 猜测性修改） |
| `v63 + v91-64g` `run-wave-delivery-gate.py` | 100% 静音实机 | **`PENDING_LIVE_V91_GATE`**（孤立 `NO_FASTBOOT` 熔断） | 满 `46.8 min` 冷静窗（`uptime_s=2810s`, `28.1 °C`）发车命中 `usb-attach-5f860298.json`（`kicks=2`, `pre_reset_to_reboot_s=2.897 s`, `consecutive_no_fastboot_count=1`, 前置 USB-C `9/11`）；零盲重试硬熔断，待 ABL 自动回退后由 `2026-12-18` Carbon R11 + 门禁 #4 闭环 |
| 本地纯主机门禁（`porting-record.py check`、`repo-hygiene.py`、`check-daily-use-host.py`、隐私零泄露扫描、`handoff_consistency`） | 主机门禁 | **`PASS`** | 全量通过，零 `drivers/` diff，零 `*-attended` 包构建 |

---

## 4. 下一步（`2026-12-18 00:00+ CST`）

1. 等待手机由 ABL 自动回退回原厂 Android 后，在首次实机操作前执行 `1× lan-rescue.py --force recover-usb` + `>=45 min` 干净冷静窗（注意 `pre_reset_to_reboot_s=2.897 s` 信号；若再次命中 `NO_FASTBOOT` 则需 `1×` 物理重插前面板 USB-C）。
2. 启动 **`2026-12-18` Carbon R11**，直接携带 `$ZIZHAN_SRC/work/ipa-compat-1210/c2-carbon-r11-dossier.md` 一次性定案 C2（`OBS-17`）根因并产出最小精准修复。
3. 落地 C2 修复后启动独立 **Carbon 交付门禁 #4**（同步验真 `fix-phase90-mps-v91-64g` `MediaRemoteUI` MPS 守卫 `blocking=0` + C2 `StartIO` 双视频真立体声 PCM + `v63` 全功能零回归）；仅在 `DELIVERY_GATE_PASS` 后方可解冻构建 `v63-attended` 在场有声包，并在门禁后推进 `DU-176`（`Maps 384 MiB` 方案 A）。
