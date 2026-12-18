# 2026-12-19 独立 Carbon 全功能交付回归门禁 #6 终审通过报告（`DELIVERY_GATE_PASS`）

- **门禁执行时间**：`2026-12-19 03:02:24` – `2026-12-19 04:50:51`（UTC+8）
- **独立终审模型**：Gemini Carbon（`thought_level=high`）
- **唯一终审裁决**：**`DELIVERY_GATE_PASS`**
- **解冻授权结论**：**正式批准解冻构建唯一在场有声候选包（`$ZIZHAN_SRC/out/delivery-20261219-v63-v98-attended/pong-xnu-initial.img`），进入 Yuxuan 人工在场听音与全功能终验阶段。**

---

## 1. 候选基线与硬安全边界核验

| 项目 | 锁定基线 / 实测核验 | 状态 |
| --- | --- | --- |
| 主干代码与工具树 | `origin/main` `becd335`（PR #8–#68 全绿合入，零本地未提交改动） | **PASS** |
| 冻结静音核 `v63` | `$ZIZHAN_SRC/out/phase89-v63-obs15-16-silent/pong-xnu-initial.img`<br>SHA-256：`b8bfc3e9085573a6fbcf08f9cdef30e0cd19ddc3b4e69e6f49838bb3f4f855d4`（`kernel.macho` `c30492c6a2cc…`，`cmdline=961 B`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`） | **PASS** |
| 冻结静音核 `v63-cam` | `$ZIZHAN_SRC/out/phase89-v63-cam-silent/pong-xnu-initial.img`<br>SHA-256：`48a26d4c4e26739543248b63509c69df3d7d9af6cc7213c08e082ac41f5a5d70`（`kernel.macho` `c30492c6a2cc…`，`cmdline=961 B`，`zizhan_cam_ife0=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1`） | **PASS** |
| 机内活动 OS 窗口 | `fix-phase99a-safari-sync-uaf-v98-64g`（`/data/hackios/root-64g.img`，`pong_shngroot_4k=87919104`，全盘 SHA-256 回读 `PASS`，`handoff_consistency: 68/68 ok`）<br>`OS d628931269d5` / `UI d11dc329a88c` / `audio_hal f0d2e5e02ddc` / `init ad00613c46c3` | **PASS** |
| 无人值守静音与只读红线 | 全程 100% 静音（`PRM 42` + `amp_dry1_seen=true`，`live_audio_forbidden_hits=0`）；零 UFS 分区写入；零源码/OS 改动；门禁期间零未授权在场包（`out_dir_audit PASS unauthorized=0`） | **PASS** |
| 三波次冷静窗与前置 USB-C | Wave 1 前 `uptime_s=2694.0 s (44.9 min)`、Wave 2 前 `2583.0 s (43.05 min)`、Wave 3 前 `2573.0 s (42.88 min)`；三波次全部 `safe_for_fastboot_without_replug=true`、`wired_adb=true`、`kicks=0`、`consecutive_no_fastboot_count=0` | **PASS** |

---

## 2. Phase 98D–99A 关键闭环与门禁 #5 唯一否决项（`MobileSafari SIGSEGV`）根治复验

1. **`OBS-17`（C2 核心音频）闭环（Phase 98D–98H）**：
   - Phase 98D（PR #63）补齐 `ZizhanAudioPlugIn.c` `'cfsz'/'fsiz'/'fsz#'` 帧长契约（协商上限 `1024`）+ 空闲 `fsiz_reset` 与 `ui_compat18.c` `pref_io_reset`（`zizhan_fsiz_fix=0` 一键回滚），消除 `id=61`/`id=71` `fsiz: 1024 -> 4096` 跳变与冷启 `AudioQueueStart rc=-66681` 阻塞。
   - Phase 98E / 98F / 98H（PR #64–#67）纯主机加固 Safari 悬停/双条解静音、`20 s` `StopIO` 尾窗、阶段级 `session=<N>` 去串扰以及循环旧帧/跨阶段帧运动守卫（零放宽任何硬件/音频/画面硬判据）。
2. **门禁 #5 唯一否决项 `MobileSafari SIGSEGV`（UAF）实机根治验证（Phase 99A，PR #68 `becd335`）**：
   - 合入经过 `120,000` 次 ASan/UBSan 与 TSan 压测的 `userland/zizhan-safari-sync-uaf18.h`（仅对 `MobileSafari` 生效，`zizhan_safari_sync_lock=0` 一键回滚，见 [RQ9 根因归档](../research/2026-12-18-mobilesafari-syncagent-uaf-root-cause.md)）。
   - **Wave 1 (`wave-c-v63-cam`)**：明确记录钩子挂载于 `-[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy]`；连续触发 **5 次** `failed lookup: com.apple.SafariBookmarksSyncAgent, requestor = MobileSafari[345], error = 3: No such process` 下 **`MobileSafari` 零崩溃**，并顺利完成 Bilibili MV 有声播放。
   - **Wave 2 (`wave-a-delivery-gate`)**：同一 UAF 守卫在连续 **7 次** `failed lookup: com.apple.SafariBookmarksSyncAgent, requestor = MobileSafari[334], error = 3` 下 **`MobileSafari` 零崩溃**，首轮即直出非静音立体声播放。
   - 两波次合计 **12× `SafariBookmarksSyncAgent error=3` 冲击下 `MobileSafari SIGSEGV == 0`**，`crash-triage` 全三波次 `blocking == 0`。

---

## 3. 三波次全功能机器验收指标总表

| 验收维度 | Wave 1 (`wave-c-v63-cam`, `v63-cam` 首波) | Wave 2 (`wave-a-delivery-gate`, 标准 `v63`) | Wave 3 (`wave-b-obs15-16`, `OBS-15/16` 专项) | 判定 |
| --- | --- | --- | --- | --- |
| 时间窗口（UTC+8） | `03:03:22` – `03:10:03` | `03:54:13` – `04:00:33` | `04:45:07` – `04:48:37` | **PASS** |
| 内核镜像 SHA-256 | `48a26d4c4e267395…` (`v63-cam`) | `b8bfc3e9085573a6…` (`v63`) | `b8bfc3e9085573a6…` (`v63`) | **PASS** |
| USB Attach / 回程 | `2.724 s` boot / `22.786 s` 回 Android（`kicks=0`）+ 干净重启 | `2.738 s` boot / `22.603 s` 回 Android（`kicks=0`）+ 干净重启 | `2.735 s` boot / `22.529 s` 回 Android（`kicks=0`）+ 干净重启 | **PASS** |
| 波次主裁决 | `delivery_gate_verdict = PASS`（`reasons=[]`） | `delivery_gate_verdict = PASS`（`reasons=[]`） | `obs15_16_verdict = PASS`（`reasons=[]`） | **PASS** |
| `18/18` 应用拉起与驻留 | `18/18`（`spawned=18`, `nonblack=18`, `transition=18`） | `18/18`（`spawned=18`, `nonblack=18`, `transition=18`） | 专项波次（不涉及） | **PASS** |
| Safari 网页 A/V | `2/2` 运动对（`max_diff=53.161`，零循环/旧帧）；悬停二击解静音 `🔊`（`100`）；`session=3` 立体声 `nonzero=523,040`（`max_lr=11861/11861`, `starved=0`） | `2/2` 运动对（`max_diff=129.446`，零循环/旧帧）；首轮直出非静音 `🔊`；`session=3` 立体声 `nonzero=475,416`（`max_lr=12793/12793`, `starved=0`） | 专项波次（不涉及） | **PASS** |
| 原生 Bilibili A/V | 正立 `2/2` 运动对（`max_diff=59.274`）；`session=4` 立体声 `nonzero=779,821`（`>100,000`, `max_lr=13074/13074`, `starved=0`） | 正立 `2/2` 运动对（`max_diff=14.047`）；`session=4` 立体声 `nonzero=1,213,428`（`>100,000`, `max_lr=12138/12138`, `starved=0`） | 专项波次（不涉及） | **PASS** |
| 相机取景 / 拍照 → 照片 | **真实 `IMX766 C-PHY LOCKED ife0=1` ×3**（`WM24=['0x9f540000']`, `ov13b10_fallback=0`）；缩略图更新（`diff=32.728`）直跳《照片》（`photo_exif=2`, `opened_via=camera_thumb`） | 取景/快门/缩略图更新直跳《照片》（`open_pass=2`, `photo_exif=1`, `opened_via=camera_thumb`） | 专项波次（不涉及） | **PASS** |
| 外屏开合与深睡唤醒（`OBS-01`） | 外屏 `2/2`（`540x1260`）+ 唤醒 `1080x958` 120Hz（`saved_max=109`, `wake_120hz_rc0=4`） | 外屏 `2/2`（`540x1260`）+ 唤醒 `1080x958` 120Hz（`saved_max=2047`, `wake_120hz_rc0=4`） | 合盖自动竖屏锁 `{locked:1, ori:1}` → 展开解锁 `{locked:0, ori:1}` | **PASS** |
| `OBS-15` 四向旋转 & `OBS-16` 控制中心 | 开机校准 `locked=0, active_ori=1` | 开机校准 `locked=0, active_ori=1` | 25° 四向五步 `actual=[4,1,3,2,4] == expected`；冷启首拉 CC 直落第 1 页（`white_pct=6.493%`, `blue_px=2417`）；方向锁 `0->1->0`；第 2 页媒体页（`diff=7.897`, `nonblack=95.427%`）；`unbalanced_calls=0`, `nil_layer_state=0` | **PASS** |
| `zizhan-audio-timeline.py` | **`startio_healthy`**（`bindfs_ok=True`, `hal_loaded=True`, `mode=builtin-codec`, `playback_pass=5`, `stereo=5`, `err_66681=0`, `stall_pairs=0`） | **`startio_healthy`**（`bindfs_ok=True`, `hal_loaded=True`, `mode=builtin-codec`, `playback_pass=5`, `stereo=5`, `err_66681=0`, `stall_pairs=0`） | `bindfs_ok=True`, `hal_loaded=True`, `mode=builtin-codec`, `session=1/2 PASS`, `err_66681=0` | **PASS** |
| `klog-doctor --strict --require-audio-hal` | **`PASS`（`0/13` 红线）**（`2,733,910 B`, `dropped=0`, `BO peak 972/1536 MiB fell_back=0`, `DHCP 3222 ms direct`, `BT fail=0`, `VPU 171 frames`） | **`PASS`（`0/13` 红线）**（`2,755,934 B`, `dropped=0`, `BO peak 907/1536 MiB fell_back=0`, `DHCP 2476 ms`, `BT fail=0`, `VPU 170 frames`） | **`PASS`（`0/13` 红线）**（`1,340,147 B`, `DHCP 2707 ms`, `VPU 168 frames`, `audio_hal OK`） | **PASS** |
| `crash-triage` 阻断崩溃 | **`blocking = 0`**（`total=3`，全为后台非交互 `analyticsd`） | **`blocking = 0`**（`total=3`，全为后台非交互 `analyticsd`） | **`blocking = 0`**（`total=3`，全为后台非交互 `analyticsd`） | **PASS** |

---

## 4. `zizhan-delivery-gate-audit.py` 联合总审与 `54/54` 逐帧目视签字

- **联合总审机器裁决（`gate6-v63-v98/audit.json`）**：**`MACHINE_PASS`（`blocking_failure_count = 0`）**
  - `wave1_obs15_16`：`8/8 PASS`
  - `wave2_delivery`：`12/12 PASS`
  - `wave3_cam`：`7/7 PASS`（`core_cam_checks_ok = True`）
  - `out_dir_audit`：`PASS`（`freeze_since=2026-12-16`, `unauthorized=0`, `legacy_pre_freeze=34`）
- **Carbon 独立 `54/54` 必审 PNG + Wave 1 全套扩展帧逐帧目视签字结论**：
  - **主屏与 14 应用**：`1080×958` 横屏桌面及 14 款内置/第三方应用全部渲染清晰（小红书定位弹窗自动消解，微信干净落入登录页），无黑屏卡死或花屏。
  - **Safari & 原生 Bilibili**：Safari 播放 Bilibili 官方 MV 清晰呈现无斜杠非静音喇叭 `🔊` 与动态弹幕/画面推进；原生 Bilibili 正立播放 PVZ 融合版视频，比例正常无拉伸，持续输出 `> 475k` / `> 779k`–`1.21M` 立体声非零 PCM。
  - **相机 → 照片**：取景、快门计数器推进与点击左下角缩略图直跳原生《照片》（`◀ 相机`）闭环完整；凌晨室内暗场属预期 `DARK_HARDWARE_ONLY`，白天自然光清晰度与色彩留待人工在场验收。
  - **外屏与深睡唤醒**：外屏 `540×1260` 竖向锁屏时钟锐利居中，展开与深睡唤醒后内屏桌面/Dock/小组件完整恢复。
  - **`OBS-15` & `OBS-16`**：冷启首次下拉控制中心 100% 直落第 1 页主控页，方向锁开关提示（`旋转锁定：打开/关闭`）与第 2 页媒体大卡片清晰完整；25° 四向五步旋转 `[4, 1, 3, 2, 4]` 全部符合预期。

---

## 5. Phase 99B 唯一在场有声候选包纯主机打包与解冻门禁验真

依据 Carbon 交付门禁 #6 签字结论，Phase 99B 在 **100% 纯主机零触机**（手机继续安静停靠在纯净 Stock Android 待机、零启动有声镜像、零内核/OS 改动）条件下完成唯一在场有声候选包打包与校验：

- **唯一在场有声候选包**：`$ZIZHAN_SRC/out/delivery-20261219-v63-v98-attended/pong-xnu-initial.img`
- **镜像大小 / SHA-256**：`102,572,032 B` / `2de7f9e1610d91505f42e57467880b9e9c32dab93e901b00e800b85cd4b01033`
- **冻结内核逐字节一致**：`kernel.macho` SHA-256 `c30492c6a2cca37f7c29dfa190309af62bbc069ba91e8b579bc49d385cc3ae51`、`DarwinBoot24.efi` SHA-256 `2beccbb1f7e3d62f2e3828fbe1123df97393d4c794ace870869a64234876d9d4`（与 Gate #6 冻结 `v63` 静音核 100% 一致）
- **参数边界与安全隔离**：
  - `cmdline = 959 B <= 1020 B < 1024 B`（显式 `pong_shngroot_4k=87919104`、`pong_autoreset=0` 无 5 分钟自动重启）；
  - `/chosen zizhan-boot-args = 163 B`（含 NUL `164 B <= 1020 B`，总长 `1187 B <= 2047 B`，`dups=[]`）：`zizhan_cal_t=9269 zizhan_cal_b=8771 zizhan_audio_attended=1 zizhan_amp_lvl=1 zizhan_haptics_dry=0 zizhan_user_present=1 pong_inj=/pong/bt.dylib:BlueTool,bluetoothd`（无 `zizhan_pulse_dry=1`/`zizhan_haptics_dry=1`，保持默认 `zizhan_outer_native=0`、`zizhan_cam_ife0=0`）；
  - `daily-use-regression.py --mode smoke --dry-run` 返回 **`rc=2`（硬拒绝无人脚本误启）**；`zizhan_boot_guards.py preflight-cycle` 无 `--allow-attended-no-autoreset` 拒绝 `rc=2`，显式允许后返回 `rc=0`。
- **`zizhan-pre-attended-smoke.py --require-delivery-unlock` 解冻门禁验真**：
  - 传入 Gate #6 `audit.json` 与 Carbon 签字报告后，对 Wave A (`v63`)、Wave B (`OBS-15/16`)、Wave C (`v63-cam`) 三波次离线统一门禁全部返回 **`rc=0`（`GO FOR ATTENDED` / `ATTENDED_UNLOCK_READY`，`machine_verdict=MACHINE_PASS`，`blocking=0`，`pngs=54`）**。

人工在场验收步骤与一键启动命令见 [待人工验证清单（HUMAN_CHECKLIST.md）](HUMAN_CHECKLIST.md)。
