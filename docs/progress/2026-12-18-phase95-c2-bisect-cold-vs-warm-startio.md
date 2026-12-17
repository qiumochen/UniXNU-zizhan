# Phase 95 / 96（2026-12-18）：C2（`OBS-17`）同核同窗口冷启 vs 热启 `StartIO` 精准二分归档 + Safari 解静音图标门禁加固

- **时间**：
  - **Phase 95（单波次 100% 静音实机二分）**：`2026-12-18 04:52:07 – 05:00:07 CST`（零代码修改、零内核重编、零 UFS/OS 窗口写入，与 Phase 94 完全比特级一致的 `v63 + fix-phase94-codec-init-v92-64g`）
  - **Phase 96（PR #55，100% 纯主机零触机）**：`2026-12-18 05:15 – 05:35 CST`（严守零触机冷却窗保护、零 `drivers/`/`userland/` 修改、零在场有声包）
- **源码基线**：`origin/main` `55c8d0e`（PR #54 合入态）→ PR #55 分支 `wip/2026-12-18-phase96-phase95-archive-safari-unmute`
- **硬红线恪守**：100% 静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零 UFS 分区写入、零 `*-attended` 在场有声包、零 `work/` 删除、严守永久 Carbon 全功能交付回归门禁。

---

## 1. 一句话核心结论

1. **Phase 95 单波次实机反转对照一锤定音（交接 Carbon R12 只读攻坚）**：
   - 在与 Phase 94 **100% 相同的冻结内核 `v63`（`b8bfc3e9`）与机上 OS 窗口 `fix-phase94-codec-init-v92-64g`（`BuiltIn Codec` + `bindfs_allow=true`）** 上，将原生 B 站 `bili-universal` 置于 `14-App + Safari` **之前**净启（`T0`）后再依次跑完 `T1`（10 系统 App）、`T2`（国产 4 App，含 `xhs`/`KumoneIOS`/`SenPlayer`/`WeChat`）与 `T3`（Safari `BV1GJ411x7h7` + `mediaplaybackd`），结果 **`bili-universal` 在 `T0 / T1 / T2 / T3` 全部 4 个阶段连续 `5× StartIO PASS`（`session=2, 5, 6, 7, 8, 9`），单段最高输出 `2,176,124` 帧满幅立体声非零 PCM（`max_lr=13058/13058`, `starved=0`）**。
   - **严格排除两类错误猜测**：① **`v92` 内置 `BuiltIn Codec` 自身完全健康**（`T0` 净启即输出 `1,011,969` 帧 `max_lr=12851/12851`，远高于旧雷电路由 `2790/2819`，`aerU`/`aerE`/`mute=1` 无罪）；② **`14-App` 与 Safari 并未永久打坏全局 HAL 或全局 `Playback` 路由**（已建立 `IOContext` 的老客户端在被 `KumoneIOS` 抢占 `StopIO` 后仍可瞬间重新 `StartIO` 恢复）。
   - **精确锁定 C2 唯一分界点**：同样一套 `v63 + v92-64g` 环境下，`14-App + Safari` 后的残留会话状态（尤以冷启 B 站前连续 `2×` 未 `deactivate` 的 `mediaplaybackd setActive=1 opts=0x20000000` 为共同特征）**仅阻断「全新冷启 `Playback` 客户端的首次 `AudioUnit`/`IOContext` 启动」**（Phase 94 `0 StartIO` + `PlayProblem 6116/3114 ms` + `bg_deactivate ok=1 err=0`），**却不阻断「已建立过 `IOContext` 的老客户端恢复 `StartIO`」**（Phase 95 `5× StartIO PASS` + `bg_deactivate err=560030580 '!act'`）。
2. **Phase 96 纯主机加固 Safari 播放解静音门禁（`HOST_VERIFIED`）**：
   - 逐帧目视复核 Phase 94 与历史 `Phase 91 Step 1/3`、`Wave A-2`、`Gate 3`、`ab-diag`/`bisect` 共 **49 张** Safari 实机截图，彻底查清 Safari 偶发停在 `WebKit.GPU Ambient` 未切 `Playback` 的两类脚本盲区：① `× 已静音开播 点击恢复音量` 横幅淡出后，播放器底栏仍明确展示带对角斜线的 **`🔇`** 静音扬声器图标（`Phase 91 Step 1` `05/06/07`、`bisect` `s0`）；② 自动隐藏底栏（`bar_hidden`）且 `WebKit.GPU` 仍停留在 `Ambient` 态时无安全揭示手段（`Phase 94` `05/06/07`）。
   - 在 `tools/zizhan/mac/run-wave-delivery-gate.py` 中新增纯 stdlib `detect_safari_muted_speaker_icon()` 与 `ensure_safari_unmuted()`（保留既有 `detect_safari_muted_toast()`，严格避开左端播放/暂停键与进度条，绝不盲点已解静音 `🔊`，绝不放松真运动与阶段 PCM 门禁）；**49/49 历史实机 PNG 回放 100% 精确分类（`6/6` 静音检出、`0` 已解静音误报）**，`tools/zizhan/tests/run-wave-delivery-gate.py` **`12/12` PASS**。

---

## 2. Phase 95 实机二分证据台账（`v63 + fix-phase94-codec-init-v92-64g`，100% 静音）

- **启动、静音与健康不变量**：
  - 前置 USB-C `usb-attach` **PASS**（连续 **`4/4`** 零拔插 PASS，`kicks=1`，`dt_to_fastboot_s=52.203 s`，`fastboot boot 2.737 s`，`consecutive_no_fastboot_count=0`）；
  - 全量无环绕 klog `2,678,662 B`（`29,224` 行，`dropped_total=0`）；`Darwin24 board HAL view result=0 errno=0`、`AudioServerPlugIn factory accepted`、`routing mode=builtin-codec`、`discover Audio Route Updated: Speaker, Volume: 0.5, Latency: 0.304`、`PRM 42 + dry=1` 100% 静音；
  - `klog-doctor --strict --require-audio-hal` **PASS (`rc=0`, `0/12` 红线)**、`crash-triage` **PASS (`rc=0, total=0, blocking=0`)**、`health_rc=0`；
  - 回程：`return_to_android_from_ios()` `fastboot_stock_boot` `26.153 s (kicks=0)` + `1× lan-rescue.py reboot (rc=0)` 干净回原厂 Android。

### 2.1 四阶段实测结果

| 阶段 | 顺序与内容 | `StartIO` / `StopIO`（klog 行号） | `ZIZHAN_AUDIO_DAEMON PASS`（`nonzero` / `max_lr`） | 阶段结论 |
| :--- | :--- | :--- | :--- | :--- |
| **`boot_early`** | BuiltIn Codec 初始化 + 开机音 | `L5963` (`session=1`) / `L6614` | `nonzero=41,974`, `max_lr=1369/1369`, `starved=0` | **PASS**（`mute 1->0`, `vol=1.0`, `aerU/aerE` 正常） |
| **`T0`（净启 B 站）** | 14-App 之前首启原生 `bili-universal`（真运动 `2/2, max_diff=17.376`） | **`L10991`** (`session=2`) / `L13407` | **`nonzero=1,011,969`**, **`max_lr=12851/12851`**, `starved=0` | **StartIO PASS**（彻底排除 `v92` BuiltIn Codec 自身故障） |
| **`T1`（10 系统 App -> B 站）** | 10 系统 App（`Calculator` `session=3`, `CompatSuite` `session=4`）后切回 B 站（播放推进至 `00:21`） | **`L17766`** (`session=5`) / `L18125`；**`L18160`** (`session=6`) | **`nonzero=216,679`**, **`max_lr=9947/9947`**, `starved=0` | **StartIO PASS**（10 系统 App 未破坏 `StartIO`） |
| **`T2`（国产 4 App -> B 站）** | `xhs` (`Speaker`) + `KumoneIOS`（`Playback setActive=1` 正常抢占停止 `session=6`）+ `SenPlayer` + `WeChat` 后切回 B 站（推进至 `00:58`） | `session=6` `L22092` 停；`KumoneIOS bg_deactivate ok=1` (`L22934`) 后 B 站 **`L22943`** (`session=7`) / `L26021` | `session=6`: **`356,676`** (`13033/13033`)<br>`session=7`: **`1,388,238`** (`12986/12986`), `starved=0` | **StartIO PASS**（国产 4 App 未永久杀死 `StartIO`） |
| **`T3`（Safari -> B 站）** | Safari `BV1GJ411x7h7`（`WebKit.GPU Ambient` + `mediaplaybackd setActive=1 opts=0x20000000`）后切回 B 站（推进至 `01:45`） | **`L26053`** (`session=8`) / `L29018`；**`L29060`** (`session=9`) | **`nonzero=2,176,124`**, **`max_lr=13058/13058`**, `starved=0` | **StartIO PASS**（Safari / `mediaplaybackd` 未杀死已存 B 站的 `StartIO`） |

> **诚实说明实验细节**：`T0` 退出播放页时 `<` 按钮触发了 B 站「登录」浮层，因此 `T1/T2/T3` 切回 B 站时进程仍停留在原播放页（截图清晰可见进度由 `00:21 -> 00:58 -> 01:45` 连续推进）。恰因这一路径，形成了比普通线性二分更具决定性的「冷启创建 vs 既有 `IOContext` 恢复」受控对照。

### 2.2 Phase 94 vs Phase 95 同核同窗口精准对照（移交 Carbon R12）

| 维度 | Phase 94（交付门禁 `FAIL`） | Phase 95（本轮二分 `PASS`） |
| :--- | :--- | :--- |
| 内核 / OS 窗口 | `v63 (b8bfc3e9)` + `fix-phase94-codec-init-v92-64g` | **100% 比特级一致** |
| BuiltIn Codec 初始化 | `bindfs=0`, `mode=builtin-codec`, `mute 1->0`, `vol=1.0`, `Speaker` | **100% 一致** |
| `14-App + Safari` 与 B 站冷启顺序 | `14-App + Safari` 在 B 站冷启**之前** | `14-App + Safari` 在 B 站 `T0` 首次 `StartIO` **之后** |
| `mediaplaybackd` 激活记录 | **2 次** `setActive=1 opts=0x20000000`（无 `setActive=0`，与 Phase 89 `Wave A-2` 失败现场完全一致） | **1 次** `setActive=1 opts=0x20000000` |
| B 站 `StartIO` 与渲染回调 | **0 次 `StartIO`**；持续 `PlayProblem 6116/3114 ms`（`0.278 s / 3.08 s`）；退后台 `bg_deactivate ok=1 err=0`（`IOContext` 从未 running） | **5 次 `StartIO PASS`**（最高 `2,176,124` 帧 `13058/13058`）；运行中 `bg_deactivate err=560030580 '!act'` |

---

## 3. Phase 96 纯主机加固：Safari 解静音图标与隐藏控制栏安全检测（`HOST_VERIFIED`）

### 3.1 逐帧视觉复核根因（49 张实机截图对照）
- **`Phase 91 Step 1`（`02-safari-04..07`）**：attempt 1 末帧 `04` 出现了 `× 已静音开播 点击恢复音量` 横幅；attempt 2（`05/06/07`）开始时横幅已淡出，但播放器底栏明确展示带斜线的 **`🔇`** 扬声器图标（`(500, 580)`）。旧脚本仅在 `saf_frames` 上查横幅导致漏检，使 `WebKit.GPU` 全程停在 `Ambient`。
- **`Phase 94`（`02-safari-05..07`）**：画面真实播放（`diff=39.011/4.957`），但底部控制栏已自动隐藏（`bar_hidden`），且 klog 中 `WebKit.GPU` 从未切出 `Ambient`（`webkit_playback_hits=0`）。
- **`Wave A-2` / `Gate 3` / `Phase 91 Step 3`**：已解静音时底栏显示无斜线声波图标 **`🔊`**（或隐藏底栏但 klog 已记录 `WebKit.GPU category=AVAudioSessionCategoryPlayback` + `setActive=1`）。

### 3.2 纯 stdlib 加固实现（`tools/zizhan/mac/run-wave-delivery-gate.py`）
1. **`detect_safari_muted_speaker_icon(path)`**：
   - 动态定位播放器底边（白色弹幕条 `pby`，兼容早期窄顶栏 `pby≈614` 与完整桌面栏 `pby≈604`）和右边（白色侧栏 `prx`），由齿轮 `⚙️` 与扬声器像素密度先判定控制栏是否可见（`control_bar_visible`）；
   - 通过扬声器左上角与右下角对角斜线中性高亮像素占比（实机 `🔇`: `tl=0.232, br=0.179–0.214` vs 实机 `🔊`: `tl=0.000–0.018, br=0.054–0.071`）精准区分 `muted` / `unmuted` / `bar_hidden`，返回精确扬声器中心坐标（`~ (500, 580)`，距左端播放/暂停键 `x=44` 超 `450 px`）及安全底栏空白区揭示坐标 `reveal_tap_xy=(260, 580)`。
2. **`ensure_safari_unmuted(...)`**：
   - 优先级：`detect_safari_muted_toast()` → `detect_safari_muted_speaker_icon()`（见 `🔇` 才点扬声器，见 `🔊` 零点击）→ 若 `bar_hidden` 且仅当 klog 确认 `WebKit.GPU` 仍停在 `Ambient`（或前序帧曾见静音横幅）时，点安全底栏空白处 `(260, 580)`（严禁点中心画布防暂停、严禁盲点扬声器防静音）再复查截屏确认后才点击解静音；
   - `analyze_stage_klog_safari()` 新增 `webkit_playback_hits` 遥测，**零放松任何运动或阶段非零 PCM 硬门禁**。
3. **验证证据**：
   - 历史 49 张实机截图回放：**`6/6` 静音 `🔇` 精准检出、`25/25` 非静音 `🔊`（含 `pby=614` 与密集弹幕）零误报、`18/18` 隐藏栏零误报**；
   - `tools/zizhan/tests/run-wave-delivery-gate.py` 新增 `test_phase96_safari_muted_speaker_icon_and_ensure_unmuted` 覆盖正反几何与 6 路状态机，**`12/12` PASS**；
   - 全套纯主机门禁（`check-daily-use-host.py`、`check-display-host.py --cc clang`、`repo-hygiene.py`、`porting-record.py check`）与冻结 `v63` 双静音镜像 `--dry-run` 全绿。

---

## 4. 下一步

- 维持 `OBS-17` `IN_PROGRESS` 与人工在场有声包严格冻结，等待 **Carbon R12**（携带本报告与 Phase 94 证据的只读 DSC 深度定位）给出冷启 vs 热启 `StartIO` 终极根因方案，随即进入 Phase 97 集成与实机验真，再交由独立 Carbon 交付门禁 #4 终审。
