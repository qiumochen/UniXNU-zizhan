# Phase 94（2026-12-18）：落地 Carbon R11 `BuiltIn Codec` 内置声卡契约 + 单窗口合刷 `fix-phase94-codec-init-v92-64g` + 100% 静音实机验真与 C2 假设证伪定界

- **时间**：2026-12-18 02:48 – 03:59 CST
- **源码基线**：`origin/main` `5a24d949cf440f0b87de05b86a895fae7f93eb58`（PR #53 合入态）→ PR #54 分支 `wip/2026-12-18-phase94-c2-builtin-codec`
- **硬红线恪守**：零 `drivers/` 内核修改（维持冻结 `v63` 36 槽静音内核 `b8bfc3e9`）、100% 静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零 UFS 分区写入、零 `*-attended` 在场有声包、零 `work/` 删除、零 Bark 通知。

---

## 1. 一句话结论

1. **正向工程交付全部 `DEVICE_VERIFIED`**：
   - 在 `userland/ZizhanAudioPlugIn.c` 完整落地 22H374 `iPad7,12` 原厂内置声卡契约（`UID="Codec"` + `kAudioDeviceTransportTypeBuiltIn ('bltn')` + 5 个子 `AudioControl` 对象 + 单参数回退 `zizhan_audio_legacy_thun=1`），并在单一增量窗口 **`fix-phase94-codec-init-v92-64g`** 合并刷入新 `ZizhanAudio.driver`（`648a5d42a89e`）+ Phase 93 合格 `init`（`ad00613c46c3`, `com.apple.private.bindfs-allow = true` + `MediaRemoteUI`）+ `libpong-ui18.dylib`（`19c87dcfc585`），全盘 SHA-256 回读 **`PASS`**。
   - 满 `46.8 min` 冷静窗后 100% 静音实机运行 `run-wave-delivery-gate.py`（`v63` `b8bfc3e9` + `v92-64g`）：
     - 彻底清零 Phase 91 `bindfs EPERM`（`Darwin24 board HAL view result=0 errno=0`、`AudioServerPlugIn factory accepted`、`audio_hal.status=OK`）；
     - 实证内置 `Codec` 路由 100% 生效：`ZizhanAudio HAL: routing mode=builtin-codec`、`mute set object=7 muted=1 -> volume set 1.0000 -> muted=0`、第三方 App（小红书 `discover`）实测路由由旧 `Thunderbolt, Volume: 0.05` 正式切换为 **`Audio Route Updated: Speaker, Volume: 0.5, Latency: 0.304`**（零 `Could not create PhysicalDevice` / 零 `std::logic_error` / 零 `set refused`）；
     - 全域零回归：`18/18` App 非黑屏与切屏、`Safari`/`Bilibili` `2/2` 视频运动、`Camera -> Photos` 缩略图直跳、`外屏 2/2 & 亮灭屏`、`SystemSounds` 锁屏音（`session=3 PASS nonzero=4642`）、`health_rc=0 (Crashes=0)`、`crash-triage total=0 / blocking=0`、`klog-doctor --strict PASS 0/12` 红线（含 `audio_hal_bindfs_failed=0`）、前置 USB-C 连续 `3/3 PASS`（累计 `12/14`, `fastboot boot 2.726 s`, `22.509 s` 回程 + 自动干净重启）。
2. **诚实终判 `delivery_gate_verdict == FAIL`（仅余 C2 `OBS-17`）与关键科学证伪**：
   - 交付门禁最终裁定为 **`FAIL`**（`reasons: ["safari_stage_audio_pcm_missing:nonzero=0", "bilibili_stage_stereo_pcm_missing:stereo=0"]`）。
   - **本轮对照实证严格证伪了 Carbon R11“外接雷电 `'ptbo'` 被静默化导致 `'vdef'` 退化至 `Device_Null_Aspen`”的主假设**：在整机已实证运行内置扬声器 `'pspk'` (`Speaker`)、整机已无任何 `'ptbo'` 外接端口的条件下，14-App 序列后的原生 B 站 `bili-universal` 仍 100% 复现完全相同的 `3× setActive=1 ok=1` + `avcodec/Audio: first frame decoded` + **`SDL_MonitorGetErrorInternal[PlayProblem] block 6116 / 3114 / 3115 / 3070 / 3072 / 3377 / 3071 ms`**（解码时钟每 `3.08 s` 仅推进 `0.278 s` = 1 帧 `4096` 样点，音频渲染回调完全停摆）+ `ZizhanAudio HAL` 零 `StartIO`，而 38 秒后锁屏 `SystemSounds` 仍立即触发 `StartIO` 输出非零立体声 PCM。
   - **严守永久 Carbon 交付硬门禁**：`OBS-17` 维持 `IN_PROGRESS`，继续严格冻结一切 `*-attended` 在场有声包，暂不发车 Carbon 交付门禁 #4，建议将下一 Carbon 额度优先用于 **Carbon R12** 针对内置 `Speaker` 下仍零 `StartIO` + `PlayProblem 3.08 s` 渲染回调停摆的二次根因攻坚。

---

## 2. 源码修改与全套主机离线门禁（`HOST_VERIFIED`）

### 2.1 `userland/ZizhanAudioPlugIn.c`
严格按 `iPad7,12` (`Device_Codec_Aspen`) 契约落地内置声卡支持与一键回退：
- **默认内置身份**：`kBuiltinDeviceUID = "Codec"` + `kAudioDeviceTransportTypeBuiltIn ('bltn')`，并在 `Initialize()` 通过 `pthread_once` 读取 `kern.zizhan_bootargs`（失败回退 `kern.bootargs`）匹配独立词元 `zizhan_audio_legacy_thun=1`（开启即 100% 退回旧 `UID="ZizhanAudioDevice"` + `'thun'`），打印 `ZizhanAudio HAL: routing mode=builtin-codec|legacy-thun`。
- **5 个标准子 `AudioControl` 对象**：
  - `kSpeakerVolume = 6`（`'vlme'`/`'levl'`, `'outp'`, `element=4`）：与 `kVolume = 5` 共用 `gVolume` 并双向同步 `PropertiesChanged`；
  - `kSpeakerMute = 7`（`'mute'`/`'togl'`, `'outp'`, `element=4`）与 `kInMute = 8`（`'inpt'`, `element=0`, 仅 `captureReady()`）：实现 `'bcvl'` 读写、原子状态 `gOutMuted`/`gInMuted`、`syslog` 变更审计，并在 `DoIOOperation()` 中按硬件静音契约生效；
  - `kInDataSource = 9`（`'dsrc'`/`'slct'`, `'inpt'`, `element=0`, `'imic'` `"Built-In Microphone"`, 仅 `captureReady()`）与 `kOutDataSource = 10`（`'outp'`, `element=0`, `'ispk'` `"Built-In Speaker"`）：实现 `'scci'`/`'scai'`/`'scin'`（兼容 `GetPropertyDataSize` `q == NULL` 探测）。
- **3 处边界防护**：`AudioObjectID list[10]` 扩容 + `isStreamObject()` 流/控分离过滤；`o <= kMaxObject` 覆盖所有新增对象 `CustomPropertyInfoList`；`propertyData()` / `setPropertyData()` / `IsPropertySettable()` 统一校验 `legacyThun()` 与 `captureReady()` 非法对象守卫。

### 2.2 离线主机测试全绿
- `tools/zizhan/tests/zizhan-audio-plugin.py`：新增 10 项静态契约断言 + `arm64-apple-ios18.0 -Wall -Wextra -Werror -Werror=misleading-indentation` 实编校验 → **PASS**
- `tools/zizhan/tests/zizhan-audio-session18.py` → **PASS**
- `tools/zizhan/tests/init-entitlement-gate.py` → **3/3 PASS**
- `tools/zizhan/tests/run-wave-delivery-gate.py` → **11/11 PASS**
- `tools/zizhan/mac/check-daily-use-host.py` → **ALL PASS**
- `tools/zizhan/mac/check-display-host.py --cc clang` → **ALL PASS**

---

## 3. 单窗口增量合刷 `fix-phase94-codec-init-v92-64g`（`INSTALLED` + 全盘回读 `PASS`）

- 离线通过 `userland/build-ipados18.py::compile_zizhan_audio()` 构建 4K 签名 `ZizhanAudio.driver`（`87,568 B`, `648a5d42a89e8bc8...`, `page_size=4096`, `codesign -vv` PASS, `_ZizhanAudio_Create`）。
- 基于当前激活窗口 `fix-phase90-mps-v91-64g` 一次性增量合刷并激活 **`fix-phase94-codec-init-v92-64g`**（`os-trial-edit.py --dry-run ok=true` → 正式刷入仅变更 **`6/102`** 增量块，23 s 写完）：
  - `os_sha256`: `291a7c3308a09a14b66c7974ee1312f6db5249d92a52b90068c8a7fa2cd924c4`
  - `audio_hal_sha256`: `648a5d42a89e8bc84cff43bb2cc1f4e45ee4d2c0eafd6d30e67d65da8dc55b0c`
  - `init_sha256`: `ad00613c46c35b5c72cec19ba12ca82a9f49fab0fa8bb764335389bb715ce69d`（Phase 93 预编，`com.apple.private.bindfs-allow = true` + `MediaRemoteUI`）
  - `ui_sha256`: `19c87dcfc585ee8a1795f9b1b3747f59edf2472699ea363e9bd7e388ab0bcc91`（与 `v91-64g` 逐字节一致，零 UI 变量）
  - `manifest_sha256`: `7eb59490a21c4fb67097a6c8a752d561fa6e2e16a097d1915758567770fee555`
- `app-preflight.py` 全盘 SHA-256 回读 **`PASS`**；回退锚点 `v91`/`v90`/`v89`/`v88`/`root.img` 100% 保留；随后自动执行 `1× lan-rescue.py reboot` 并完成 **`46.8 min`**（`uptime_s=2809 s`, `28.1 °C`）零 ADB 冷静窗。

---

## 4. 100% 静音实机验真明细（`wave-phase94-v63-v92-delivery-gate`）

- **启动与回程**：前置 USB-C 连续 **`3/3` PASS**（累计 `12/14`, `consecutive_no_fastboot_count=0`, `fastboot boot 2.726 s`）；回程 `fastboot_stock_boot` **`22.509 s` (`kicks=0`)** + 自动 `1× lan-rescue.py reboot` 干净停靠原厂 Android。
- **逐项核验结果**：

| 维度 | 结果 | 精确实机证据 |
| :--- | :--- | :--- |
| `/pong/init` `bindfs` 与 HAL 挂载 | **PASS** | `L389 Darwin24 board HAL view result=0 errno=0`；`L1465 AudioServerPlugIn factory accepted`；`audio_hal.status=OK` |
| `BuiltIn Codec` 内置路由 | **PASS** | `L1472 routing mode=builtin-codec`；`L3597 mute=1` → `L3617 vol=1.0000` → `L3667 mute=0`；`L13130 discover`: **`Audio Route Updated: Speaker, Volume: 0.5, Latency: 0.304`**；零 `Could not create PhysicalDevice` / 零 `std::logic_error` |
| `SystemSounds` 与开机音频 | **PASS** | `session=1` 开机（`nonzero=42009, max_lr=1369/1369`）、`session=2`（`write_mix=62`）、`session=3` 锁屏音（`L25169 StartIO`, `nonzero=4642, max_lr=1066/1066`）全绿 |
| `18/18` 应用矩阵 & 弹窗清除 | **PASS** | `18/18` 非黑屏 / 拉起 / 切屏 PASS；小红书弹窗 1 击清零；`WeChat` `poll2` `11.5 s` PASS |
| Safari / 原生 B 站视频运动 | **PASS** | Safari `2/2` 运动（`diff=39.011/4.957`）；B 站 `2/2` 真运动（`diff=9.611/10.454`, 尾部 `03-bili-05b-play-t4.png` 生效，肉眼确认彩色实播） |
| `Camera -> Photos` & 外屏/亮灭屏 | **PASS** | 拍照 `「已拍 1 张」` + 缩略图直跳相册（`diff=32.694/21.096`, `photo_exif=2`）；外屏 `2/2`（清晰显示时钟与电量）+ 亮灭屏 `OBS-01 saved=2047` |
| 稳定性与内核红线 | **PASS** | `health_rc=0 (Crashes=0)`；`crash-triage total=0 / blocking=0`；`klog-doctor --strict PASS 0/12` 红线（`2,703,043 B` 无环绕，`slot_none_free=0`, `BO peak 962/1536 MiB fell_back=0`, `DHCP 3259 ms`, `BT fail=0`, `PRM 42 + dry=1`, `default_on 10/10`） |
| **Safari / B 站阶段级音频 PCM（C2）** | **FAIL** | `safari_stage_audio_pcm_missing:nonzero=0`（本轮缓冲后停在 `WebKit.GPU Ambient` 未切 `Playback`）；`bilibili_stage_stereo_pcm_missing:stereo=0`（`3× setActive=1 ok=1` + `avcodec/Audio: first frame decoded`，但持续 `PlayProblem block 6116/3114/3115/3070/3072/3377/3071 ms`、`StartIO=0`） |

---

## 5. 证伪结论与交接 Carbon R12 的关键新线索

1. **R11 主假设已由受控对照实机证伪**：在已经彻底消除外接 `'ptbo'` 端口、整机稳定路由至内置扬声器 `'pspk'`（`Audio Route Updated: Speaker`）的环境下，14-App 后的原生 B 站 C2 症状（`PlayProblem 6116 / 3114 ms` + `0 StartIO`）100% 复现。
2. **新活捉的关键机制反常（供 Carbon R12 切入）**：
   - **音频时钟步进规律排除“空设备 `NullIOProc` 正常跑”**：Phase 94 klog 清晰显示 B 站 `decode clock` 每 `~3.08 s` 才前进 `0.278 s`（`0.093 -> 0.372 -> 0.650 -> 0.929 -> 1.207 -> 1.486 -> 1.765`），即每次严格卡满 `ijkplayer` 3 秒超时才丢出 1 块 `4096` 样点，说明 **B 站进程内的 `AudioUnit`/`AudioQueue` 渲染回调完全未被触发（IOContext 处于停摆/挂起状态，而非 `NullIOProc` 按 1x 实时吞吐）**。
   - **对比 `BuiltIn Speaker` 下的行为变化**：① 开机初始化 `L3617` 写 `volume=1.0000` 后，后续 `KumoneIOS` / `bili-universal` / `SystemSounds` 全程未再触发 HAL `volume set`；② B 站退出播放器后 `L23562 bg_deactivate ok=1 err=0`（不再出现 `Wave A-2` 的 `560030580 '!act'`）；③ `ZizhanAudio HAL` 收到两项 BuiltIn 模式新增未实现查询 `object=2 selector=aerU` 与 `selector=aerE`（另原有 `dsOr`/`cfsz`）。
   - **建议下一步（Carbon R12 只读攻坚 + 最小诊断）**：① 在 22H374 DSC 中核查 `AudioToolbox`/`AudioQueue`/`AURemoteIO` 启动后为何在 14-App（尤其是 `ZizhanCompatSuite`/`discover`/`KumoneIOS`/`SenPlayer`/`WeChat`/`mediaplaybackd`）后挂死渲染回调而不调用 `ZizhanAudio HAL StartIO`，同时排查 `aerU`/`aerE` 属性缺失是否影响 `Device_Codec_Aspen` 或 `MediaExperience` 路由切换；② 结合单波次分段二分定位 14-App 中的确切最小触发 App，并记录 `AudioOutputUnitStart`/`AudioQueueStart` 返回码与 `AVAudioSession.currentRoute` 实时快照。
