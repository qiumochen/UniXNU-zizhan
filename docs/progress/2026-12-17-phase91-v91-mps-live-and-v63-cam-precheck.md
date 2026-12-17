# Phase 91：实机闭环 `v63 + v91-64g` `MediaRemoteUI` MPS 守卫（`blocking == 0`）+ `v63-cam` 静音实机预检 + 纯主机清理

- 日期：2026-12-17（UTC+8，20:48 – 22:25 CST）
- 分支：`wip/2026-12-17-phase91-v91-live-cam-precheck`（基于 `origin/main` `b89a0ff`，对应 PR #51）
- 红线与边界：100% 静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=420`）；零 `drivers/` 改动、零重编 `v63` 内核（冻结 `c8003c3c` / `03c52c36` 与静音包 `b8bfc3e9` / `48a26d4c`）；零重刷机上 OS 窗口（保持 `fix-phase90-mps-v91-64g` `OS 885527778c95`）；严禁对 C2 发起第 4 条猜测性修复；**严禁打包/交付任何 `*-attended` 在场有声包**（继续冻结直至 `2026-12-18` Carbon R11 + Carbon 交付门禁 #4 `DELIVERY_GATE_PASS`）；零 UFS 分区写入；零 Bark 通知；零 `work/` 删除。

---

## 1. 结论先行

1. **Step 1 — 实机 100% 静音验真 `v63 + fix-phase90-mps-v91-64g` 全功能零回归（`wave-phase91-v63-v91-delivery-gate`）**：
   - 满 `47.2 min` 原厂 Android 冷静窗（`uptime_s=2831s`, `last_usb_attach_age_s=3733.4s`, `28.3 °C`, `safe_for_fastboot_without_replug=true`）发车，`usb-attach-2cdf650f.json` 一次 **`PASS`**（`kicks=2`, `dt_to_fastboot_s=109.379 s`, `pre_reset_to_reboot_s=2.939 s`, `dt_post_last_kick_s=0.036 s`, `fastboot boot 2.729 s`），**将 `consecutive_no_fastboot_count` 清零回 `0`**（前置 USB-C 累计 `10/12`）。
   - 核心实测与逐帧目视复核：
     - **`18/18` App 全绿**（`nonblack_ok=18, spawned_ok=18, transition_ok=18`，含 `Contacts` 3 列深色分栏、`XHS` 1-tap 清弹窗、`WeChat` poll2 `11.5s`）；
     - **Safari & 原生 B 站 `2/2` 真彩色视频运动**：Safari `moving_pairs=2/2`（`diff=16.899/10.917`, `PSNR=15.86/18.71 dB`, `webkit_media_hits=144`, `vpu_active_count=2`），原生 B 站 `feed_ready=true`, `moving_pairs=2/2`（`diff=6.405/40.585`, `PSNR=23.01/13.32 dB`, `bili_audio_active_hits=3`）；
     - **`Camera -> Photos` 缩略图直跳**（`viewfinder_ok=true`, `thumb_diff=32.532`, `opened_via=camera_thumb`, `jump_diff=21.145`, `photo_exif_count=1`）；
     - **外屏折合 `2/2` 与亮灭屏恢复**（`OBS-01 saved_max=2047`, `wake_120hz_rc0_count=4`）；
     - **零红线与零崩溃**：`health_rc=0 (Crashes=0)`、**`klog-doctor --strict PASS 0/12` 红线**（`2,853,828 B`, `dropped_total=0`, `slot_none_free=0`, `BO peak 947/1536 MiB fell_back=0`, `DHCP direct_fast 2988 ms`, `BT rx=70083/tx=9353/wakes=48/fail=0`, `PRM 42 + dry=1`, `default_on 10/10`, `default_off_all_clean=true`）、**`crash-triage rc=0, total=0, blocking=0`**；
     - 唯一未过项仅为按停放预期留待 `2026-12-18` Carbon R11 的 3 条 C2 `StartIO` 判据。
   - 诚实注记：Step 1 回程遭遇 `fastboot_not_seen_on_return`（`elapsed_s=140.036s, kicks=1`），未做盲重试，静候 ABL 自然回退原厂 Android（`21:18 CST` 确认回落 `uptime_s=196s`），随后执行 `1× lan-rescue.py --force recover-usb` 清理 ABL 回退态并完整冷却 `46.2 min`。

2. **Step 2 — 冷静窗纯主机零风险清理、Carbon Gate #3 O1 只读定因与 `v63-cam` 离线校验（`HOST_VERIFIED`）**：
   - **常量与注释精准纠错（零运行行为变化）**：修正 `userland/zizhan-audio-session18.h` 中误将 `560030580L`（`0x21616374 = '!act' = AVAudioSessionErrorCodeIsBusy`）标为 `ZIZHAN_AVAS_ERR_NOT_INITIALIZED /* '!ini' */` 的宏名与注释（更正为 `ZIZHAN_AVAS_ERR_IS_BUSY`，同时核正 `561145187L` `'!rec'` 与单测 `560161140L` `'!cat'` 注释，保持 `zizhan_audio_is_transient_activate_error()` 返回集合完全不变），并在 `tools/zizhan/tests/zizhan-audio-session18.c` 新增 5 项 FourCC 位移断言；ASan/UBSan + `-Wall -Wextra -Werror` 与 `check-daily-use-host.py` / `check-display-host.py --cc clang` 全绿。
   - **Carbon Gate #3 观察项 O1（`/api/screenshot` 16 px 水平黑带）只读源码审视**：完整结论见第 2 节（本轮不改任何实机二进制）。
   - **`phase89-v63-cam-silent` 离线门禁校验**：SHA-256 `48a26d4c4e267395...`、`cam_ife0_enabled=true`、`cmdline=961 B <= 1020 B`、`daily-use-regression --dry-run rc=0`、`run-wave-delivery-gate.py --require-cam-ife0-lock --dry-run rc=0`（`handoff_consistency 59/59`）。

3. **Step 3 — 满 `46.2 min` 冷静窗 `v63-cam`（`zizhan_cam_ife0=1`）100% 静音实机预检 + `MediaRemoteUI` MPS 守卫正面实机直击（`wave-phase91-v63-cam-v91-precheck`，`DEVICE_VERIFIED`）**：
   - 满 `46.2 min` 干净冷静窗（`uptime_s=2772s`, `28.6 °C`, `consecutive_no_fastboot_count=0`, `safe_for_fastboot_without_replug=true`）发车，`usb-attach-8e40c22d.json` 一次 **`PASS`**（`kicks=1`, `dt_to_fastboot_s=52.199 s`, `pre_reset_to_reboot_s=2.963 s`, `dt_post_last_kick_s=0.035 s`, `fastboot boot 2.743 s`），**前置 USB-C 连续 `2/2` PASS（累计 `11/13`）**。
   - **🏆 `fix-phase90-mps-v91-64g` `MediaRemoteUI` MPS 守卫正面实机直击铁证（正式晋升 `DEVICE_VERIFIED`）**：
     - 本波次 `MediaRemoteUI[445]` 实际拉起并分配 `slot 29 32 MiB`（`nslog:MediaRemoteUI` `293` 行）；
     - 锁屏唤醒瞬间（`Zizhan lockfix` / `ZIZHAN_DISPLAY_POWER: PASS target=on sequence=4`），`klog L22689` 实机直击命中守卫：`Pong UI18: MPSKernel initWithDevice: blocked unsupported Metal device (NativeBridgeMetalDevice) on MPSImageGaussianBlur -> nil`；
     - `doctor.json` 实证 **`mps_guard_installed=1, mps_init_blocked=1, mps_assert_abort_count=0`**，**`crash-triage.json` `rc=0, total=0, blocking=0`**（将 Phase 89 Wave A-2 的 `4× MediaRemoteUI SIGABRT` 实机彻底清零为 `0`！）。
   - **🏆 `v63-cam`（`zizhan_cam_ife0=1`）`IMX766 IFE_0 WM24` 硬件锁流与整机零雷区实证（为明日 Carbon Gate #4 Wave 3 扫清全部隐患）**：
     - **`IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 prof=0 settle=0x15 lanes=0x210 vc=0 rx_irq=0x400d77 bd=0x4000 bus0=0x0 wm24=0x9f540000 fifo=0x1`**（`imx766_locked_ife0=true`, `imx766_locked_count=3`, `ov13b10_fallback_count=0`, `AF LOCKED dac=860 discarded=10` ×4, `RAW10 ISP p50=15.95 ms`, `Metal SoftISP buf2`, `closed_frames_max=207`, `rails_off=1`, `SMMU teardown disabled=1`）；
     - 原版 `Camera.app` 取景（`04-cam-01`「已拍 0 张」）→ 快门拍照（`04-cam-02`「已拍 1 张」，`thumb_diff=32.728`, `PHOTO_EXIF ori=8`）→ 点击缩略图直跳 `Photos.app`（`04-cam-03-retry`, `jump_diff=18.1`, 左上角可见 `◀ 相机`）；
     - **`18/18` App 全绿**、Safari `moving_pairs=2/2`（`diff=38.434/8.572`）、原生 B 站彩色实播（目视 `03-bili-06/08` PVZ 融合版新增 2 门寒冰加农炮，`t2->t3 diff=9.486`，`t1->t2` 短暂停顿 `1.397` 仅 1 对过阈）、外屏折合 `2/2` + 亮灭屏恢复、`health_rc=0 (Crashes=0)`、**`klog-doctor --strict PASS 0/12` 红线**（`2,505,815 B`, `slot_none_free=0`, `BO peak 934/1536 MiB fell_back=0`, `PRM 42 + dry=1`）、**`crash-triage total=0, blocking=0`**；
     - 回程 `return_to_android_from_ios()` `fastboot_stock_boot` **`23.903 s`（`kicks=0`）** 一次成功并自动触发 `1× lan-rescue.py reboot`。

---

## 2. Carbon Gate #3 观察项 O1（`/api/screenshot` 16 px 黑带）只读源码审视笔记

Carbon 交付门禁 #3 曾记录 4 张内屏截图偶现单条约 `16 px` 水平黑色扫描撕裂带（不影响屏幕真实显示）。只读核查 `userland/zizhan-debugd18.h` 与 `drivers/ArmDTPlatform/ZizhanDebugBridge.h` 确认精确成因：

1. **用户态路径**（`userland/zizhan-debugd18.h:433-481, 1175-1241`）：`/api/screenshot` 经 `zdbg_backend_fb()` 发起两次 `sysctlbyname("kern.zizhan_dbg_fb", ...)`（尺寸探测 + 读取载荷）后调用 `ImageIO` 编码 PNG/JPEG，未对 `fbhdr.seq` 做一致性复核或重采。
2. **内核态路径**（`drivers/ArmDTPlatform/ZizhanDebugBridge.h:123-217`）：`fbSnapshot()` 在 L153 调用一次 `seq = pong_scanout_cover_snapshot(&iva, &iphys, &src_w, &src_h, &src_stride)` 获取当前正在 120 Hz（`8.33 ms/帧`）扫描输出的 GPU 表面裸指针 `src_va`，随后在 L201–211 按行下采样并按 `kChunkCap = 16384 B`（`scale=2` 时每 `~3` 行 `4320 B/行`，整帧约 `320` 次 `emit_fn` / `copyout`）分批拷出用户态——全程既未锁住当前 scanout 缓冲回收，也未在复制完成后复核 `seq` 变化。当 GPU/合成器在跨毫秒 `copyout` 期间回收/清零该帧缓冲时，单个 chunk（`3–4` 下采样行 ≈ `16 px`）即读到清零中的黑色扫描带。
3. **门禁通过后的低风险优化建议（本轮零二进制改动）**：
   - 将下采样结果先一次性紧凑写入内核单块临时缓冲（`scale=2` 仅 `~4.1 MiB`，单次扫描 `< 0.5 ms`，消除 `320× copyout` 在活跃扫描面上的窗口暴露）后再统一 `emit_fn`；并在复制前后比对 `pong_scanout_cover_snapshot()` 返回的 `seq`，若翻帧则有界重采 `1×`（绝不返回 `EAGAIN`）。

---

## 3. 验证证据总览

| 验证项 | 类型 | 结论 | 关键指标 |
| --- | --- | --- | --- |
| Step 1 `v63 + v91-64g` 交付门禁全功能回归（`wave-phase91-v63-v91-delivery-gate`） | 100% 静音实机 + 目视 | **整机零回归 PASS**（仅余停放 C2） | `usb-attach-2cdf650f.json PASS` (`2.729 s`, `NO_FASTBOOT -> 0`, 累计 `10/12`)；`18/18` App、Safari/B 站 `2/2` 真运动、`Camera->Photos`、外屏/亮灭屏全绿；`doctor 0/12`（`2,853,828 B`, `slot_none_free=0`, `BO 947/1536 MiB fell_back=0`, `DHCP 2988 ms`, `PRM 42+dry=1`）；**`crash-triage total=0, blocking=0`** |
| Step 2 `zizhan-audio-session18.h` `'!act'` 纠错 + 主机全套件 | 纯主机单测 | **`PASS` (`HOST_VERIFIED`)** | `560030580L` 更正为 `ZIZHAN_AVAS_ERR_IS_BUSY`（`'!act'`）+ 5 项 FourCC 断言；`zizhan-audio-session18` ASan/UBSan、`check-daily-use-host.py`、`check-display-host.py --cc clang`、`v63-cam --require-cam-ife0-lock --dry-run rc=0` 全绿 |
| Step 3 `v63-cam`（`zizhan_cam_ife0=1`）+ `v91-64g` 预检（`wave-phase91-v63-cam-v91-precheck`） | 100% 静音实机 + 目视 | **`DEVICE_VERIFIED`**（MPS 守卫 + IMX766 锁流双闭环） | `usb-attach-8e40c22d.json PASS` (`2.743 s`, 连续 `2/2`, 累计 `11/13`)；**`MediaRemoteUI[445]` `L22689` 正面命中 `MPSKernel initWithDevice: blocked ... MPSImageGaussianBlur -> nil`（`mps_init_blocked=1, mps_assert_abort_count=0`, `4× SIGABRT -> 0`, `blocking=0`）**；**`IMX766 C-PHY LOCKED ife0=1 wm24=0x9f540000`（3/3 锁流、`ov13b10_fallback=0`、`AF dac=860`、`RAW10 ISP p50=15.95 ms`、`Metal buf2`）**；`18/18` App、`Camera->Photos`、`0/12` 红线、`23.903 s` 回 Android + `1× reboot` |
| 本地主机与仓库门禁 | 主机门禁 | **`PASS`** | `repo-hygiene.py`、`porting-record.py check`、`handoff_consistency`、隐私零泄露扫描全绿，零 `drivers/` diff，零 `*-attended` 包构建 |

---

## 4. 交接给 `2026-12-18 00:00+ CST`（Carbon R11 & 交付门禁 #4）

1. **所有前置隐患已全部清零**：
   - `v63` 36 槽核 `OBS-15`/`OBS-16` 零回归（Phase 90 Wave B `100% PASS`）；
   - `fix-phase90-mps-v91-64g` `MediaRemoteUI` MPS 守卫（Phase 91 Step 3 实机直击 `mps_init_blocked=1, blocking=0` `DEVICE_VERIFIED`）；
   - `v63-cam`（`zizhan_cam_ife0=1`）`IMX766 IFE_0 WM24` + `Metal SoftISP buf2` + `Camera->Photos` 全功能零崩溃（Phase 91 Step 3 `DEVICE_VERIFIED`）；
   - 前置 USB-C 连续 `2/2` PASS、`consecutive_no_fastboot_count=0`。
2. **唯一剩余 P0 交付阻塞项**：`OBS-17`（C2：14 款 App 后 `audiomxd` 对 `Playback` 零 `StartIO`）。`2026-12-18 00:00+ CST` 携带 `$ZIZHAN_SRC/work/ipa-compat-1210/c2-carbon-r11-dossier.md` 启动 **Carbon R11** 根因定案并集成最小修复，随后执行独立 **Carbon 交付门禁 #4**，在 `DELIVERY_GATE_PASS` 前继续严格冻结所有 `*-attended` 在场有声包。
