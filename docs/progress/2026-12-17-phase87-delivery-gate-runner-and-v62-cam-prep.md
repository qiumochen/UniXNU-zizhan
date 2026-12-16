# Phase 87 报告：按 Carbon 交付门禁 #1 审计退回意见补齐 `run-wave-delivery-gate.py` 3 项覆盖缺口 + 离线打包 `v62-cam` 静音门禁镜像

- **日期**：2026-12-17 04:48 – 05:00（UTC+8）
- **基线**：`origin/main` `d279ee2`（PR #8–#46 均 CI 全绿合入；冻结 `v62` 内核 GPU `20e5733d` / CI `6170a5d6`；机内 OS 窗口 `fix-phase86-obs15-16-v89-64g`；未终判开关继续默认关：`zizhan_outer_native=0`、`zizhan_cam_ife0=0`）
- **安全边界**：100% 纯主机离线（**ZERO USB / ADB / fastboot / LAN-write 触碰**）；**零 `drivers/` 源码改动**；**零在场有声包打包**；**零 `work/` 删除**；封存基线与密封锚点零修改。
- **🛑 永久交付硬门禁声明**：Carbon 交付门禁 #1（2026-12-17 03:11 CST）终判 **`DELIVERY_GATE_FAIL`**；本轮纯主机补齐其审计退回的全部 3 项脚本覆盖缺口并备妥 100% 静音 `v62-cam` 门禁镜像。在独立 **Carbon（`gemini-4-carbon`, `thought_level=high`）交付门禁 #2** 全绿 `DELIVERY_GATE_PASS` 之前，继续严禁打包或交付任何 `v62` 在场有声包（现有 3 份 `next-fix-1215-v59-*` 保持 `BLOCKED_BY_OBS15_OBS16`）。

---

## 一、Carbon 交付门禁 #1 审计终判留档（`DELIVERY_GATE_FAIL`，2026-12-17 03:11 CST）

1. **波次 1 单次孤立 `NO_FASTBOOT` 严守红线止损**：
   - 波次 1 在 `usb-attach` 阶段命中单次孤立 `NO_FASTBOOT`（`logs/usb-attach-98b5b475.json`, `kicks=2`, `pre_reset_to_reboot_s=2.945 s`, `seen_fastboot_objects=false`, `consecutive_no_fastboot_count=1`）。
   - Carbon 严守红线零盲重试立即止损，静待 ABL 自动回退至原厂 Android 后完成 `1× --force recover-usb`；至 04:46 CST 手机已在原厂 Android 干净静置 `98.1 分钟`（`uptime_s=5884 s`, `26.7 °C`, `100%`, `usb_state=CONFIGURED`, `safe_for_fastboot_without_replug=true`, `physical_replug_required=false`）。
2. **波次 2 既有脚本只读审计退回的 3 项真实覆盖缺口**（针对 `work/ipa-compat-1210/run-wave-phase54-daily-combo.py`）：
   - **缺口 1**：缺失原版 `Camera.app` → 快门 → 缩略图更新 → 点击缩略图跳 `Photos.app`（`OBS-12`）（脚本全程未拉起 `com.apple.camera` 与 `com.apple.mobileslideshow`）。
   - **缺口 2**：缺失真实 Safari B 站视频播放与原生 B 站 App 播放真判据（`du794` 仅停首页 6 s 未播放视频；`du796` 仅等 4.0 s `< 5.5 s` 冷启时长，未点击视频卡片、未计算帧间运动 `mean_abs_diff`/`PSNR` 且未退回桌面触发 `ZIZHAN_AUDIO_DAEMON StopIO` 非零 PCM）。
   - **缺口 3**：末尾残留 R10 修复前错误 `wori=4` 控制中心坐标（`swipe 1980 30 1980 620`），且结束未自动调用 `zizhan-klog-doctor.py --strict`（`doctor.json`）与 `zizhan-crash-triage.py`（`crash-triage.json`）。
3. **相机门禁镜像前置要求**：若后续拟交付 `v62-cam-attended`（`zizhan_cam_ife0=1`），必须有对应 100% 静音 `v62-cam` 门禁镜像通过 Carbon 门禁，不得跳过。

---

## 二、目标 1：版本受控全功能交付回归脚本 `tools/zizhan/mac/run-wave-delivery-gate.py`

新增零外部依赖、CI 覆盖的权威全功能交付回归脚本 `tools/zizhan/mac/run-wave-delivery-gate.py` 与离线单测 `tools/zizhan/tests/run-wave-delivery-gate.py`（`6/6 PASS`，已接入 `tools/zizhan/mac/check-daily-use-host.py`）：

| Carbon 交付门禁要求 / 审计缺口 | `run-wave-delivery-gate.py` 闭环实现与定量真判据 | 对应离线单测 |
| --- | --- | --- |
| 100% 静音前置防误跑 | 启动前强制 `verify_silent_image()` + `daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run`（拒绝任何在场有声/`pong_autoreset=0`/O-3/`cmdline>1020 B` 镜像；同时支持默认 `zizhan_cam_ife0=0` 与静音 `zizhan_cam_ife0=1` 镜像） | `test_verify_silent_image_default_cam_and_rejections`、`test_dry_run_preflight_and_postprocessors_offline` |
| `18/18` 系统与日用 App 启动非黑屏 | `DELIVERY_APPS_18`（10 款系统/工具 + 4 款中文重型驻留 App + Safari/Bilibili/Camera/Photos 4 大专项 App = 18/18 去重），重型 App 冷启驻留强制 `>=6.0 s`（含 1× 2.5 s 黑帧重试） | `test_app_matrix_and_no_stale_cc_coordinates` |
| 缺口 2a：Safari B 站真实视频播放（`OBS-13`） | 打开可播 B 站视频页（默认 `BV1GJ411x7h7`，支持 `--safari-video-url`），点击播放器 `(340, 450)` `--from-shot-scale 2`，连抓 3 帧计算纯 stdlib `mean_abs_diff`（`>=1.5`）与 `psnr_db`（`<=42.0 dB`），退回桌面刷出 `StopIO`，核验 `WebKit/VPU` 与 `ZIZHAN_AUDIO_DAEMON` 非零 PCM | `test_motion_and_thumbnail_roi_detection`、`test_klog_invariants_and_audio_pcm_parsing` |
| 缺口 2b：原生 Bilibili App 真实播放（`OBS-14`） | `>=7.5 s` 冷启 `tv.danmaku.bilianime`，校验正立比例（`1.00..1.25`）非黑屏，复用 `run-wave-phase53-v41.py` 坐标点击首张视频卡 `(200, 300)` 与定位弹窗 `(605, 535)`，连抓 3 帧校验运动（`mean_abs_diff`/`psnr_db`），`key home` 触发 `StopIO` 核验 `ZIZHAN_AUDIO_DAEMON` 非零立体声 PCM | `test_motion_and_thumbnail_roi_detection`、`test_klog_invariants_and_audio_pcm_parsing` |
| 缺口 1：原版 `Camera.app` → `Photos.app`（`OBS-12`） | 复用 `run-wave-cam-burst-photos.py` 标定坐标：拉起 `com.apple.camera` 校验非黑取景 → 快门 `(540, 904)` `--from-shot-scale 2` → 校验左下角缩略图 ROI `(414/1080, 877/958, 468/1080, 931/958)` 变化（`>=2.0`）→ 点击缩略图 `(441, 904)` 跳 `Photos.app` 截屏核验转场帧差（`>=4.0`；回退 `bundle` 时如实标记失败不造假） | `test_motion_and_thumbnail_roi_detection`、`test_evaluate_verdict_pass_and_degraded_failures` |
| 外屏合盖 + `<1 W` 深睡唤醒（`OBS-01`） | 2 轮虚拟折合外屏 `--panel outer` + 展开内屏非黑截屏 + `fold auto`，短深睡 `key power --repeat-after-ms 10000` 唤醒校验非黑屏与 `ZIZHAN_DISPLAY_POWER saved>=48 / wake-120hz rc=0` | `test_klog_invariants_and_audio_pcm_parsing`、`test_evaluate_verdict_pass_and_degraded_failures` |
| 缺口 3：零错误 CC 坐标 + 双门禁自动落盘 + 加固回程 | 全文零残留任何控制中心坐标（`OBS-15`/`OBS-16` 专由 `run-wave-obs15-16.py` 负责）；解析 Wi-Fi DHCP / BT IBS / `1536 MiB fell_back=0` BO 池 / `PRM 42 + dry=1 + audio_output=0` 静音不变量；自动执行 `zizhan-klog-doctor.py --strict`（`doctor.json`）与 `zizhan-crash-triage.py`（`crash-triage.json`）；收尾经 Phase 69 `return_to_android_from_ios()` + 1× 干净 `lan-rescue.py reboot` | `test_app_matrix_and_no_stale_cc_coordinates`、`test_dry_run_preflight_and_postprocessors_offline` |

---

## 三、目标 2：离线打包 100% 静音 `v62-cam` 门禁镜像（`HOST_VERIFIED`，零 `drivers/` 改动，零在场有声包）

基于已冻结 `work/build-gpu-v62/mach.development.pong`（SHA-256 `20e5733d15ebcd24f3bbad2c07ad3aba64756d4b86df8e8efc08bf4350783412`）离线打包：

- **产物路径**：`$ZIZHAN_SRC/out/phase87-v62-cam-silent/pong-xnu-initial.img`（`102,572,032 B`）
- **SHA-256**：`9fb063f55baa072213dc2a2e01455b5d2a4efcb5db81e384e53ae34e04aac79c`
- **ADT & 预算**：`642,352 B`、`cmdline = 962 B <= 1020 B`、`memory_profile = zizhan-tier1`、`pong_shngroot_4k = 87919104`、`pong_autoreset = 420`
- **`/chosen zizhan-boot-args`**：`zizhan_cam_ife0=1 zizhan_outer_native=0 zizhan_pulse_dry=1 zizhan_haptics_dry=1 zizhan_debugd=1`（+ 蓝牙注入与单机校准）
- **双离线门禁校验**：
  - `daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` → `DRY_RUN OK`（`rc=0`）
  - `run-wave-delivery-gate.py --dry-run`（分别验 `phase86-v62-obs15-16-silent` `1576c302` 与 `phase87-v62-cam-silent` `9fb063f5`）→ 均 `ok=true`（`rc=0`），并反向验证 `next-fix-1215-v59-attended` 被严格拒绝（`rc=1` / `daily-use-regression rc=2`）。

---

## 四、主机门禁与下一步

- **主机门禁全绿**：`check-display-host.py --cc clang`、`check-wifi-host.py --shared "$ZIZHAN_SRC/Ath12kWifi" --cc clang`、`check-daily-use-host.py`（含新单测 `run-wave-delivery-gate.py` `6/6 PASS`）、`repo-hygiene.py`（`5/5`）、`porting-record.py check`、隐私零泄露扫描 `0` 命中、`git diff drivers/` 为空。
- **下一步唯一高优**：PR #47 合入 `origin/main` 后，手机已处于满冷静窗原厂 Android，可直接触发独立 **Carbon（`gemini-4-carbon`, `thought_level=high`）交付门禁 #2**（波次 1 `run-wave-obs15-16.py` 验 `phase86-v62-obs15-16-silent` + 波次 2 `run-wave-delivery-gate.py` 验 `phase86-v62-obs15-16-silent` / 按需验 `phase87-v62-cam-silent`）。
