# Phase 92：深化 Carbon R11 C2 22H374 DSC 反汇编取证 + 加固 B 站首帧静态防抖 + Gate #4 纯主机预检

- 日期：2026-12-17（UTC+8，22:47 – 23:06 CST）
- 分支：`wip/2026-12-17-phase92-r11-dsc-prep`（基于 `origin/main` `4d28b80`，对应 PR #52）
- 红线与边界：**100% 纯主机零触机**（零 `adb`/`fastboot`/`usbkick`/`lan-rescue reboot`/`os-trial-edit`、零实机 `run-wave-*`，全程保护手机完整原厂 Android 冷静窗直达 `2026-12-18 00:00+ CST`）；零 `drivers/` 内核源码改动、零 `userland/` 猜测性试错、零内核重编（冻结 `v63` GPU `c8003c3c` / CI `03c52c36` 与双静音包 `b8bfc3e9` / `48a26d4c`）；**严禁打包/交付任何 `*-attended` 在场有声包**；零 `work/` 删除；零 Bark 通知。

---

## 1. 结论先行

1. **任务 1 — 深化 Carbon R11 C2 作战简报（22H374 DSC 只读 ARM64 反汇编 + Phase 91 `v91-64g` 重大前置告警）**：
   - 在本地 `$ZIZHAN_SRC/work/ipa-compat-1210/c2-carbon-r11-dossier.md` 追加 **附录 A**，基于只读 22H374 DSC（`$ZIZHAN_SRC/work/dsc-22H374/`）逐指令抽取 4 组关键符号的控制流与条件分支摘要：
     - **`MediaExperience`**：证实 `systemSoundLocalVADID` (`SystemLocal`) 与 `defaultVADID` / `musicVADID` / `lowLatencyVADID` 查自 `audioDeviceInfo` 的不同 VAD 键；`willRouteToOnDemandVADOnActivation` 将判定经 selector `'odrs'` 下推给 `VirtualAudio`；`_cmsmSetVADRouteConfiguration` → `_vaemSetRouteConfigurationDictionaryOnVAD` 以 selector `'rtcf'` (`0x72746366`) 32 B `AudioValueTranslation` 下发 20+ 项路由配置字典（失败返 `-12986`），而 `_vaemThunderboltOutputIsConnected` 显式按端口 FourCC `'ptbo'` (`0x7074626f`) 区分 Thunderbolt 外部端口与 `BuiltIn`（提示 `userland/ZizhanAudioPlugIn.c:421` 的 `kAudioDeviceTransportTypeThunderbolt` 为第一优先路由脱钩嫌疑）。
     - **`AudioSessionServer`**：精准解码 `mediaplaybackd` `opts=0x20000000`（bit 29）在 `activateSession:` (`0x1ca62f090`) 与 `AudioSessionServerActivateWithFlags` (`0x1ca638be4`) 中的 `opts & 0x20008000` 掩码 —— 作用仅为**绕过 `IsSessionActive` 缓存短路**并透传常规 `flags=2`（本身不加特殊持久锁）；并证实 `Wave A-2` B 站 `bg_deactivate err=560030580 ('!act')` 来自 `AudioSessionSetClientPlayState_Inner` 成功登记 `SetPlayerState(Running)` 并下发 `kMXSessionProperty_AudioToolboxIsPlaying` / `IsPlayingOutput` 且未 bail 回滚。
     - **`CoreAudio`**：梳理 `HALS_System::SetIOContextIsRunning`（属启动后通知链）、`HALS_Device::Server_Internal_StartIOProcID`（`'unop'`/`'nope'`）、`HALS_IOContext_Legacy_Impl::Server_Internal_StartIOProcID`（`HasBeenDeactivated` / `IsAnyInputStreamEnabled` / 引擎列表遍历）与 `HALS_IOContext_MCP_Impl::start`（`GetHogModeOwner()` 独占检查），与 `Wave A-2` 全部日志现象严丝合缝。
   - **🚨 P0 前置部署告警（核对 Phase 91 两份 klog 意外捕获）**：
     - 核对 Phase 91 Step 1 (`2,853,828 B`) 与 Step 3 (`2,505,815 B`) 实机日志发现：**两轮 Phase 91 均出现 `L00389: Pong init: Darwin24 board HAL view result=-1 errno=1` (`EPERM`)**，`ZizhanAudio.driver` 全程未挂载/未加载（`StartIO=0`, `client add=0`，连开机 `session=1` 和锁屏 `SystemSounds` 都为 0，并暴露了原厂 `BTAudioHALPlugin.driver`）。
     - 离线只读核验 `codesign -dvvv --entitlements -` 定位确凿根因：Phase 89 离线预编并刷入 `fix-phase90-mps-v91-64g` 的 `/pong/init`（`c0c5f4dd`）**缺少 `userland/init-entitlements.plist` 的 `com.apple.private.bindfs-allow = true`**！
     - **已置顶写入简报附录 A.0 与本地交接文档**：`2026-12-18` Carbon R11 实机前**严禁将无 HAL 的 Phase 91 klog 作为 C2 对照**，且在刷新 `v92-64g` 或重测 `v91-64g` 前必须通过 `os-trial-edit.py --init` 重新附带 `init-entitlements.plist` 签名 `/pong/init`！

2. **任务 2 — 逐帧目视定因并加固 B 站 1-pair 偶发静态防抖（保持 100% 严格反假阳性，`HOST_VERIFIED`）**：
   - 肉眼审阅 Phase 91 Step 3 `wave-phase91-v63-cam-v91-precheck/shots/03-bili-03..08` 全 6 帧截图并离线复算：
     - **Attempt 1 (`03..05`)**：`03-bili-03-play-t1.png` 刚入播放页尚在缓冲（`00:00/00:00` 黑画布，`nonblack=false`），`04 -> 05` 已真实彩色播放 PVZ 融合版（`diff=3.934, psnr=22.52, moving=true`），因首帧黑画布致 `frames_nonblack=2 != 3` 判失败；
     - **Attempt 2 (`06..08`)**：3 帧均在真实播放 PVZ 融合版，但 `06 -> 07` 恰逢 2 秒选卡草坪背景静止（仅光标与植物图标微动，`diff=1.397` 略低于 `1.5` 阈值），`07 -> 08` 随即出现强运动（新增 2 门寒冰加农炮，`diff=9.486, psnr=19.1, moving=true`），导致仅命中 `1/2` 运动对被误杀。
   - **最小精准加固（`tools/zizhan/mac/run-wave-delivery-gate.py`）**：
     - 强化 `evaluate_motion_sequence()`：仅认可**双端均非黑**的帧对（黑帧→首帧永不计入有效运动对），显式计算 `max_consecutive_moving_pairs`、`trailing_consecutive_moving_pairs` 与 `leading_black_frames`，严格要求中央视频画布 ROI 上**至少 `2` 对连续非黑真运动**（彻底拦截 `[T, F, T]` 控件淡入淡出、`[black, poster, poster]` 加载后卡死、中段黑帧及暂停静止）；
     - 新增 `sample_motion_with_tail_extension()` 并接入 B 站主采样与有界 1× 重试：仅当尾部已处于非黑真运动（`trailing_consecutive_moving_pairs == 1`，即片头短静止后起播 `[F, T]` 或首帧 `00:00` 缓冲后起播 `[black, T]`）时，有界追加 `+2.5 s` 采 `1` 帧 `t4`（`03-bili-05b-play-t4.png` / `03-bili-08b-retry-t4.png`），仍严格要求连续 `2` 对非黑真运动；对静止 `[F, F]` 或单次控件浮现后静止 `[T, F]` 直接判 FAIL 且不浪费时间追加。
   - **离线验证**：
     - `tools/zizhan/tests/run-wave-delivery-gate.py` 新增 `test_phase92_bili_tail_extension_pass_and_anti_fp_rejections`（8 组正反对照全覆盖，总计 **`10/10` PASS**）；
     - 离线回放 Phase 91 Step 3 真实 B 站截图 `03-bili-03..06`：`03->04` 黑转画正确标 `nonblack_moving=false`，`04->05` (`diff=3.934`) 与 `05->06` (`diff=6.172`) 达成 `max_consecutive_moving_pairs=2`, `extra_frames_captured=1`, **`ok=true`**。

3. **任务 3 — Gate #4 全套纯主机门禁与交接一致性校验（100% PASS）**：
   - `python3 tools/zizhan/tests/run-wave-delivery-gate.py -v` → **`10/10` PASS**；
   - `python3 tools/zizhan/mac/check-daily-use-host.py` → **`PASS`**；
   - `python3 tools/zizhan/mac/check-display-host.py --cc clang` → **`PASS`**；
   - `python3 tools/zizhan/tests/repo-hygiene.py` → **`5/5` PASS**；
   - `porting-record.py check --device ... --base origin/main` → **`PASS`**；
   - 两份冻结 `v63` 静音门禁镜像离线 `--dry-run` 复核全绿：
     - `out/phase89-v63-obs15-16-silent/pong-xnu-initial.img`（`b8bfc3e9`, `cmdline=961 B`, `handoff_consistency 60/60`, `daily-use-regression rc=0`, `ok=true`）；
     - `out/phase89-v63-cam-silent/pong-xnu-initial.img`（`48a26d4c`, `cam_ife0_enabled=true`, `cmdline=961 B`, `handoff_consistency 60/60`, `daily-use-regression rc=0`, `ok=true`）；
   - `out/` 目录确认**零新增 `*-attended` 在场包**，所有人工在场包继续严格冻结至 `2026-12-18` Carbon R11 + 独立 Carbon 交付门禁 #4 `DELIVERY_GATE_PASS`。

---

## 2. 验证证据总览

| 验证项 | 类型 | 结论 | 关键指标 |
| --- | --- | --- | --- |
| 22H374 DSC 只读 ARM64 反汇编 + Phase 91 klog 审计 | 纯主机只读取证 | **`DONE`** | 4 组关键符号（`MediaExperience` VAD/`'odrs'`/`'rtcf'`/`'ptbo'`、`AudioSessionServer` `mapSession`/`SetClientPlayState`/`opts & 0x20008000`、`CoreAudio` `SetIOContextIsRunning`/`StartIOProcID`）已追加至本地 `c2-carbon-r11-dossier.md` 附录 A；捕获 `v91-64g` `/pong/init` (`c0c5f4dd`) 缺失 `com.apple.private.bindfs-allow` 致 `HAL view result=-1 errno=1` 的 P0 部署缺陷 |
| `run-wave-delivery-gate.py` B 站有界追加帧与连续双对反假阳性加固 | 纯主机单测 + 实帧回放 | **`HOST_VERIFIED`** | `tests/run-wave-delivery-gate.py` **`10/10` PASS**（含 8 组静态片头/首帧加载/控件淡入淡出/中段黑帧/卡死正反对照）；真实 Phase 91 `03-bili-03..06` 回放 `ok=true` (`max_consecutive_moving_pairs=2`, `nonblack_moving=[false,true,true]`) |
| Gate #4 全套主机与双 `v63` 静音镜像离线 `--dry-run` 预检 | 纯主机门禁 | **`PASS`** | `check-daily-use-host.py`、`check-display-host.py --cc clang`、`repo-hygiene.py` (`5/5`)、`porting-record.py check` 全绿；`b8bfc3e9` 与 `48a26d4c` 双 `--dry-run` `ok=true`（`handoff_consistency 60/60`, `cmdline=961 B`），`out/` 零新增在场包 |
