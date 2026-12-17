# Phase 88 报告：根治 Carbon 交付门禁 #2 全部 4 类脚本缺口（B1–B4）+ 单次静音实机自验与 4 项现场收口修复

- **日期**：2026-12-17 08:48 – 09:28（UTC+8）
- **基线**：`origin/main` `0d8031a`（PR #8–#47 均 CI 全绿合入；冻结 `v62` GPU 内核 `20e5733d` / CI `6170a5d6`；机内 OS 窗口维持 `fix-phase86-obs15-16-v89-64g`；未终判实验开关保持默认关：`zizhan_outer_native=0`、`zizhan_cam_ife0=0`）
- **安全边界**：**零 `drivers/` 源码改动**、**零重编 `v62` 内核**、**零刷新机内 OS 窗口**、**零打包/交付在场有声包**、**零 UFS 分区写入**、**零 `work/` 删除**；全程仅执行 **1 次** 100% 静音 RAM 引导实机自验（`out/phase86-v62-obs15-16-silent/pong-xnu-initial.img` `1576c302`），结束后已干净回到原厂 Android 静置冷却，零后续触机，保障 `>=11:00 CST` 无缝交给 **Carbon 交付门禁 #3**。
- **🛑 永久交付硬门禁声明**：Carbon 交付门禁 #2（2026-12-17 06:49–07:56 CST）终判 **`DELIVERY_GATE_FAIL`**（Wave 1 `OBS-15`/`OBS-16` **100% PASS** 且前置 USB-C **2/2 PASS**，Wave 2 暴露 4 类自动化脚本缺口、零 `drivers/` 缺陷，Wave 3 按早停跳过）。本轮完成 B1–B4 及单次实机自验活捉的 4 项现场细节收口后，`OBS-15`/`OBS-16` 继续维持 `DEVICE_VERIFIED`，**严禁在 Carbon 交付门禁 #3 给出 `DELIVERY_GATE_PASS` 前打包或交付任何 `*-attended` 在场包**。

---

## 一、Carbon 交付门禁 #2 终判与 4 类阻塞项（B1–B4）根治清单

| 阻塞类 | Carbon 交付门禁 #2 审计实锤 | Phase 88 在 `tools/zizhan/mac/run-wave-delivery-gate.py` 中的根治实现 |
| --- | --- | --- |
| **B1 (P0)** | 第 11 步小红书触发 SpringBoard 双行定位弹窗（底边 `y=529`，`[取消]` 中心 `(607, 508)`），而 `BILI_ALERT_DISMISS_TAP=(605, 535)` 偏低 `6 px` 点中遮罩致弹窗全程吞噬触控 | 新增纯 stdlib 三特征像素检测器 `detect_system_alert()`（水平分隔线 + 居中竖线 + 左右蓝色按钮标签）与零盲点消除助手 `dismiss_system_alerts()`，由 `sep_y` 自动推导精确 `[取消]` 坐标（双行 `(607, 508)` / 三行 `(605, 535)`）并复拍校验消失；在重型国产 App 后及 Safari/Bilibili/Camera 交互前自动清窗。在 Carbon Gate #2 真实 33 帧截图上回放达 **`33/33`（`clean_ok=12, alert_ok=21, mismatches=[]`）** |
| **B2 (P0)** | `kumone` 配错 Bundle ID `com.netease.cloudmusic` 致第 12 步实拍小红书（视觉假阳性 #1） | 经实机自验与历史 `UIKitApplication` 启动日志核准机上 Kumone 真实 Bundle ID 为 **`bundle:sb.moe.kumone`**（`KumoneIOS`，同时纠正历史脚本中曾误写的 `com.kumone.netease`）；为 `18/18` 应用新增相邻切屏帧差校验（`transition_ok`, `mean_abs_diff >= 1.5`）与全量日志 `UIKitApplication:<bundle_id> ... service spawned with pid` 进程拉起核对（`missing_spawns` 非空即判 `FAIL`） |
| **B3 (P0)** | 展开方向未锁标定 `wori=1`；Safari 8s 未加载完且旧 ROI 误把控制栏浮现当视频运动（视觉假阳性 #2）；B 站 7.5s 仍在 Splash；`Camera->Photos` 混用 `ZizhanCompatSuite` 的 `PHOTO_EXIF` 且 `Photos` 4s 拍到黑帧 | ① 起跑前查 `orient-status` 并通过 `/api/input?op=accel` 注入 `WORI1_ACCEL_OVERRIDE=(4145, 0, 8888)` 锁稳 `wori=1`，支柱 5 前及 `finally` 恢复 `state=auto`；<br>② 收紧中央画布 ROI（Safari `(0.08, 0.34, 0.56, 0.57)` 避开顶/底栏，B 站 `(0.14, 0.08, 0.50, 0.36)` 避开侧栏/评论/进度条），`evaluate_motion_sequence()` 强制连续双对帧运动 `min_moving_pairs=2` 并移除 Safari `full_frame` 回退（回放 Carbon Gate #2 Safari 假阳性已精准拦截 `moving_pairs=1 < 2 -> FAIL`）；<br>③ Safari 冷启显式先拉起 `bundle:com.apple.mobilesafari` 再开 URL（`12.0 s` + 防掉回桌面重试）；B 站冷启加 `is_bili_feed_ready()` 退出 Splash 轮询，播放结束先点视频中心 `(340, 200)` + 实测返回键 `<` `(28, 48)` 停止 `UIBackgroundModes: audio` 再 `key home` 刷出 `StopIO`（`RE_BILI_AUDIO` 同步兼容 `ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 ... ok=1`）；<br>④ 全部支柱改用**阶段级 klog 切片**（`analyze_stage_klog_{safari,bilibili,camera}`），彻底隔离 `ZizhanCompatSuite` 早启 `PHOTO_EXIF` 与早启音频会话；`Photos.app` 缩略图跳转与兜底等待均提升至 `6.5 s`（含 1× `2.5 s` 重试） |
| **B4 (P1)** | 18 款 App 日志超 `2 MiB` 环冲冲掉早启 `PRM 42`；GPU BO `scattered_max==0` 误杀正常早启 `scattered +7`；`zizhan_sleep_wake_s=0` 镜像上 `repeat_after_ms=12000` 在进入 `SLEEP_STATE` 后冻结用户态唤醒线程 | ① 新增 `IncrementalKlogCollector`（直调 `/api/klog?since=<seq>` 推进 `X-Zizhan-Next-Seq`），连上即存 `klog-boot-early.txt`，各阶段间增量拉取拼接无环绕 `klog-delivery-gate.txt`（并在 `finally` 保底落盘部分日志）；<br>② GPU BO 判据修正为 `bo_pool_mib >= 1536 and bo_fell_back_max == 0`（对齐 `tests/run-wave-tier2-apps15.py`）；<br>③ `verify_silent_image()` 解析 `sleep_wake_s`：`>0` 时走硬件定时器真深睡，`==0` 时（冻结 `v62` / `v62-cam` 门禁镜像）走 `key power --repeat-after-ms 2500`（在 `ZIZHAN_DISPLAY_POWER: PASS target=off` 之后、`~4s` `WILL_SLEEP` 之前可靠唤醒 `wake-120hz`，杜绝 `debugd` 被冻结在无定时唤醒的 `SLEEP_STATE` 中） |

---

## 二、单次 100% 静音实机自验与逐帧审图（`wave-phase88-delivery-gate-selftest`，2026-12-17 09:08–09:22 CST）

在完成第一版 B1–B4 代码与全量主机测试后，于 `09:08:27 CST`（手机原厂 Android 冷静窗 `uptime_s=4633 s`、`26.9 °C`、`100%`、`safe_for_fastboot_without_replug=true`）对冻结静音包 `out/phase86-v62-obs15-16-silent/pong-xnu-initial.img`（`1576c302`）执行了本轮唯一一次 100% 静音实机自验：

1. **前置 USB-C 连续 `3/3 PASS`**：`usb-attach` 一次通过（`fastboot boot 2.727 s`），`consecutive_no_fastboot_count` 保持 `0`。
2. **多项核心修复当场实机逐帧验证 `PASS`**：
   - **B1 实机一击清窗**：`01-app-11-xhs.png` 检出小红书双行定位弹窗，首击即彻底关闭（`attempts=1, dismissed=1, remaining=False`），`01-app-11-xhs-alert-dismiss-1.png`、`01-app-13-senplayer.png` 及后续全部界面零弹窗遮挡。
   - **B3 方向锁定与原生 B 站 1080p 真播放**：`boot_orient` & `calibrated_orient` 稳定 `active_ori=1`；`03-bili-01-feed.png`（24 KB Splash）自动轮询至 `03-bili-01-feed-wait1.png`（405 KB 彩色信息流，`sat_ratio=0.2794, edge_ratio=0.3853`）；点击首卡后 `03-bili-03..05-play-t1..t3.png` 肉眼逐帧证实 1080p 真实电影画面连续推进（`moving_pairs=2/2`, `mean_abs_diff=64.144 / 63.023`, `PSNR=10.53 / 10.34 dB`, `bili_audio_active_hits=1`, `bili_compat_hits=22`）。
   - **B3 原版 `Camera.app` → 缩略图 → `Photos.app`（`OBS-12`）实机全通**：`04-cam-02-after-shutter.png` 清晰显示 `「MIX Fold 2 · 1x 主摄 · 已拍 1 张」`、`thumb_diff=32.697`、`stage_klog.photo_exif_count=1`、`open_pass_count=2`，点击缩略图成功直接拉起原生 `Photos.app`（`04-cam-03-photos-via-thumb-retry.png`，`opened_via="camera_thumb"`, `jump_diff=18.059`）。
   - **B4 早启日志完整留存与零红线**：`klog-boot-early.txt`（`981,333 B`, `ring_wrapped=False`）完整保留 `ZIZHAN_AUDIO_PRM: mode=42`、`ZIZHAN_DAILY: profile=1`、`ZIZHAN_AUDIO_DAEMON_AMP: armed dry=1` 与 `wifi-net: dhcp link#1 direct ack-after 2973 ms`，`zizhan-klog-doctor.py --strict` 判 **`PASS`（`0/12` 红线）**；`05-fold-1/2-outer.png` 外屏时钟 `09:13` / `100%` 清晰完整。
3. **本轮单次实机自验高价值活捉并已在脚本内收口的 4 项现场细节**（按“单次实机上限 + 满 45 min 冷静窗保护 Carbon Gate #3”纪律，修后转纯主机单测闭环、不二次碰机）：
   - ① 实屏 `01-app-12-kumone.png` 暴露机上 Kumone 真实 Bundle ID 为 **`sb.moe.kumone`**（`KumoneIOS`），已修正并补入单测；
   - ② 实屏 `02-safari-01-loaded.png` 暴露微信之后直接 `open https://...` 偶发落回主屏，已改为先显式拉起 `bundle:com.apple.mobilesafari` 再开 URL 并加主屏帧差防掉重试；
   - ③ 实机证实 B 站 `UIBackgroundModes: audio` 下单按 `key home` 不停播音频导致 `StopIO` 未在 10s 内刷出，已补实测点击视频中心 `(340, 200)` + `<` 返回键 `(28, 48)` 退出播放页再 `key home`；
   - ④ 实机复现 Phase 72 根因：`zizhan_sleep_wake_s=0` 镜像在 `key home` 静置后真正进入 `SLEEP_STATE` 会冻结用户态 `repeat_after_ms=12000` 线程直至 `pong_autoreset` 硬件看门狗复位回 fastboot（`09:20:50 CST` 自动回 fastboot，经纯 RAM `fastboot boot boot_b.stock.img` + `1× lan-rescue.py reboot` 于 `09:22:47 CST` 回到干净原厂 Android 待命）。脚本已按 `sleep_wake_s==0` 切换为安全 `repeat-after-ms 2500` 亮灭屏路径，并在 `finally` 持久化部分 klog。

---

## 三、离线验证、安全收尾与下一步

- **主机测试全绿**：
  - `python3 -m unittest -v tools/zizhan/tests/run-wave-delivery-gate.py`：**`7/7 PASS`**（覆盖 B1 像素弹窗检测/消除、B2 `sb.moe.kumone` 与拉起/切屏防假阳性、B3 中央 ROI 双对帧运动 + B 站 Splash 判定 + 阶段切片隔离、B4 增量拼接防环绕保留 `PRM 42` + `scattered +7 / fell_back 0` + `sleep_wake_s` 解析）；
  - `check-daily-use-host.py`、`check-display-host.py --cc clang`、`repo-hygiene.py`、`porting-record.py check` 全部 `PASS`；
  - 双静音镜像离线 `--dry-run` 均 `ok=true`（`phase86-v62-obs15-16-silent` `1576c302`、`phase87-v62-cam-silent` `9fb063f5`，均检出 `sleep_wake_s=0`）；
  - `git diff drivers/` 为空，零隐私信息泄露。
- **手机待命状态**：自 `09:22:47 CST` 起稳定停放在干净原厂 Android（`usb_state=CONFIGURED`, `wired_adb=1`, `consecutive_no_fastboot_count=0`, `100%`），至 `11:00 CST` 将自然积累 **>95 分钟** 连续凉态冷静窗，随时无缝交给 **Carbon 交付门禁 #3**。
