# 日常使用主力机就绪度总览报告（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

更新日期：2026-12-12（UTC+8）  
适用分支：`wip/2026-12-06-fix-cb-cm-wifi`（基于 `main` `c52aa60`）

本报告面向评估 Xiaomi MIX Fold 2（SM8475）运行 iPadOS 18.7.10（`22H374`）的**日常主力机就绪程度**，客观汇总 **12 大核心子系统**的实机定量证据、主机回归门禁覆盖、已知硬件/引擎边界，以及仅剩的 15 分钟人工在场签收项。

- 相关总台账见 [docs/progress/DAILY_USE_BACKLOG.md](progress/DAILY_USE_BACKLOG.md)。
- 100 款第三方应用兼容明细见 [APP-COMPAT-MATRIX.zh.md](APP-COMPAT-MATRIX.zh.md)。
- 系统架构与排障细节见 [DAILY-USE-ARCHITECTURE.zh.md](DAILY-USE-ARCHITECTURE.zh.md)、[COMPAT-FIXES-INDEX.zh.md](COMPAT-FIXES-INDEX.zh.md)、[SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)、[DU-80 60 分钟满贯里程碑报告](progress/2026-12-12-du80-soak60-milestone.md)、[81 款实机与三大图形栈真因复盘](research/2026-12-11-photos-gpu-window-oom-and-85apps.md)、[Metal SoftISP v2 默认化定量评估](research/2026-12-11-metal-softisp-default-readiness.md) 与 [USB-A Fastboot 取证复盘](research/2026-12-11-usb-fastboot-forensics.md)。

---

## 一、12 大子系统主力机就绪度总表

| # | 子系统 | 当前就绪等级 | 核心实机 / 定量证据 | 已知边界或待在场项 |
| ---: | --- | --- | --- | --- |
| 1 | **冷启动与内存管理** | `DAILY_READY` | `SpringBoard` **`6.0 s`** 冷启（`0052` 4 核 CS4K 验签 4.34 GiB = `4.2 s`）；默认 **`U-04 Tier 1`（`9,983.94 MiB`, 5 banks）** + opt-in `Tier 2`（`10,207.94 MiB`, 11 banks）；`DU-84` **5/5（100%）**连续冷启 0 红线；10 GB Jetsam 配额调优 | 4 核 CS4K 已逼近 UFS 顺序吞吐极限，维持默认 |
| 2 | **折叠双屏、显示与 VRR** | `DAILY_READY` | 内屏 **120↔60 Hz 动态 VRR（`pong_vrr=1` 默认开启，`=0`/`zizhan_daily=0` 一键回退）** + 四向 GPU 零拷贝（`1024 MiB` BO 池零降级）；**外屏合盖/电源键/桌面交互已由用户签收**；`DU-128` 5/5 轮外屏↔内屏合盖+深睡 0 黑屏；**`DU-177` `wave-phase42` 10/10 轮极速外屏合盖↔内屏展开压测（`outer_fold_power_pass_count=21`、`outer_fold_close_pass_count=10`, 全 `rc=0 quarantine=0`）含锁屏通知堆叠 0 黑屏**；**`DU-175`/`DU-723` `wave-vrr10-v24` `10/10` 轮动静交替 + 2× 深睡零错零跳帧（`to60_max=3/to120_max=3/skips_max=0/errors=0`, `sleep_trans_max_s=0.167 s`, `3/3` 解锁截屏 PASS）+ `wave-defaulton-main-v25-r1` 零参数实机默认激活（`to60=3/to120=2/skips=0/errors=0`）**；已补齐 Stage Manager/Split View/零尺寸窗口守卫 | 保留 `pong_vrr=0` 一键回退，在场体验动态 VRR 观感 |
| 3 | **深睡、待机功耗与温控** | `DAILY_READY` | **`<1 W`** 息屏深睡；`DU-88` 30 分钟纯息屏待机 **10/10 PASS**（总漂移 `+20 ms` / `11 ppm`，掉压 `1 mV`，`cpu_off_fail=0`）；`0053` 取消睡眠竞态 + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-616` RPMh 两段式降频；`0058` 在 `v23` 一锤定音锁定 `DU-80` 全部 4 次 35 s 看门狗真因（`0047` `sysctl_zizhan_cam_frame` 返回 `EAGAIN` 致 XNU `userland_sysctl()` 无限内核自旋），`DU-628` 在 **`gpu-v24`** 全链路根治并加永久门禁 `sysctl-no-eagain.py`；**🏆 `DU-80` 60 分钟满贯长稳（`out/phase37-v24-silent`, `gpu-v24`）实机 `12/12` 全通（`3606.6 s`, `sleep_trans_max_s=0.139 s`, `0` panic/`0` hang/`0` 限频，TSENS 峰值 CPU `49.3 °C` / GPU `52.4 °C`，Δ `-1 mV`，`16,704` ZC 帧，`5,654` DCVS 零错）** | 60m 长跑新暴露的 2 项非致命发现均已于 Phase 40 实机 `wave-phase40-v68`（`fix-phase40-v68b-64g`, `0/12` 红线 `PASS`）根治验真（`DU-685` `init result=0`、`DU-686` 6× 相机 `oom=0`、`sleep_trans_max_s=0.047 s`） |
| 4 | **Wi-Fi 网络栈** | `DAILY_READY` | DHCP `2.45–2.84 s direct`（36 轮冷启 100% 拿地址，P50=`2,711 ms`）；实测单向 `18.39–22.4 Mbps`、双向并发 `23.24 Mbps`（`rx no buffer=0, input stalls=0`）；`DU-43` 30 分钟 118/118 心跳零断链；`DU-71`/`DU-132` 3× 开关与跨深睡恢复全通 | 依赖本地 WPA2/5 GHz 路由；AWDL/AirDrop 无硬件（`wifip2pd` 已由 `0056` 节流） |
| 5 | **蓝牙子系统** | `CONTROL_READY` | `3 Mbps` UART + IBS 退避实机常驻（`DU-48` 245 次 IBS 唤醒 0 失败）；`Settings -> Bluetooth` 实时扫描外设无崩溃；HCI/IBS 20 轮唤醒重同步与畸形包模糊测试通过 | 蓝牙耳机/音箱物理手工配对与音质验收归 `PARK-05`（需人在场） |
| 6 | **SLPI 7 传感器与定位** | `INDOOR_READY` | SLPI PAS 12 WC FastRPC 40 Hz 7 传感器 + **`DU-150` 40 Hz 陀螺仪进入 `CoreMotion` `CMMotionManager` 与 ALS 自动亮度均已默认开启**（`wave-defaulton-main-v25-r1` 零参数实机 `ZIZHAN_SLPI: RUNNING` + `Zizhan sensors HID: accelerometer/orientation/ambient light/gyro/compass (legacy) opened`）；ALS 低亮平滑步进与防闪烁滞回加固；opt-in `zizhan_gnss=2` 室内协议链路验证通过（默认保持 `zizhan_gnss=0`） | `GNSS-01` 室外开阔天空真实搜星归 `PARK-03`；`zizhan_hid_gyro_mag=2` typed 磁力计事件维持严格默认关闭（待 `DU-734` 实机验证） |
| 7 | **相机、Metal SoftISP 与录像** | `NIGHT_READY` | 原版 `Camera.app` 0 崩溃取景、三摄（`0.6x`/`1x`/前置）拍照保存至系统相册与缩略图回显；**`zizhan_cam_stream=1` + `zizhan_cam_raw10=1` + Adreno 730 Metal Compute SoftISP v2 已默认开启**（保留 `zizhan_cam_metal_isp=0` 一键回退 CPU SoftISP v2 与原子单帧降级；实机 750+ 帧暗室 `C=0.074`、96× 提速、`DU-686` 6× 相机 `metal_oom=0`、`wave-phase43-v2-unlocked` 5/5 三摄 15 张真拍，[默认化评估](research/2026-12-11-metal-softisp-default-readiness.md)）；**Wave A + `DU-456` 两轮实机验真原版相机零 VPU 双轨 MJPEG+LPCM 录像**直入 `Photos` 并流畅循环播放（`DU-144`） | `CAM-04` 白天自然光主观画质归 `PARK-02`（如有色偏可一键 `zizhan_cam_metal_isp=0`）；`IMX766` 主摄 `zizhan_cam_ife0=0` 维持默认关闭以保障 `OV13B10` 秒开（`DU-14` 停放待末段 `buf_done`） |
| 8 | **视频硬件解码（`VPU-05`）** | `DAILY_READY` | `VPU-05` 1080p H.264/HEVC `VideoToolbox` 零拷贝硬解默认开启（Stages 1..11，`114–194 fps`，`quarantine=0`）；Safari 1080p 弹幕播放全彩零花屏；>1080p/10-bit 自动安全回退软解；256 组畸形码流模糊测试 0 越界 | `VPU-ENC` 硬编因 SM8475 EL2 对非安全写 Venus SMR 注入 SError 定界停放（`DU-30`），录像已改走零 VPU 软件直通方案 |
| 9 | **系统原生应用（18/18）** | `DAILY_READY` | 18/18 原生系统 App 0 崩溃（含 `0054` 修复 `Maps`、Carbon 第 2 轮 `_MTLDevice` limits + VisionKit/MPS 守卫修复原生 `Photos.app`；**`wave-du567-v67` 与 `wave-phase42-e3-photos-fold` 实机全通 `Photos` `slot 3 256 MiB`（`metal_oom=0`）、`DU-121` 20 s 全屏放大 0 崩溃（`DU-565` 拦下 `MPSCNNPoolingMax -> nil`, `mps_assert_abort_count=0`）、`DU-144` `0:04` 双轨 `.mov` 流畅循环播放及 `DU-145`/`DU-598` 心形收藏实心切换 + `(i)` EXIF 详情面板完整展开**；`Safari`、`Files`、`Notes`、`Settings`、`Calendar`/`Reminders`/`Contacts`/`Clock` 全通） | `Weather` 实时预报依赖 Apple 服务端与蜂窝/位置服务不可用 |
| 10 | **第三方 App 侧载生态（100 款）** | `DAILY_READY` | 5/5 中文商业 App（**Bilibili / 小红书 / Kumone / SenPlayer / 微信**）冷启与深水交互全通（XNU `0055` 根治微信 70.25 s `kGUARD_EXC_MOD_REFS`）；**`DU-473` + `DU-557` 达成 `100/100` 款（100%）实机已安装 / `90` 款实机目视截屏双核验 `DEVICE_RENDER_PASS`**（机内 48 GiB Data 剩余 `>34 GiB`）；`ZizhanInstaller` v2 `:8088` `/status`、HTTP `411`/`400` 边界、嵌套 `.framework` 宏清洗与 `500 ms _exit(0)` 同启自升级重载全部实机验真；**`wave-du567-v67` 实机达成 `ZIZHAN_COMPAT_GFXPROBE 6/6 ALL-GREEN`（`applegpu_g9p` + `256 MiB workset` + `4 GiB maxBuf` + `UMA=true` + `32 KiB tgMem` + `iosurface_21504x1_l008=true`）与 `ZIZHAN_COMPAT_FULLSMOKE 9/9 ALL-GREEN`** | 加密 FairPlay IPA（`cryptid=1`）显式拦截；Flutter 3.29+/Impeller（4 款）；`SameBoy`（缺 `@rpath`）；`misaka`/`ControlConfig`/`TrollApps`/`TrollStoreRemoteHelper`（KFD/MDC/TrollStore 边界）；`ESign`（332 ms 防重签主动 `exit(0)`）；账号登录态归 `PARK-06` |
| 11 | **音频与触感通路** | `SILENT_VERIFIED` | 硬件实证底扬 `0x42` TDM slot 1 收到完整 1 kHz 波形 + 听筒↔双扬会中热切 `2/2`；`dry=1` 静音锁不变量覆盖全部打断、256 轮连发与深睡唤醒路径（`DU-342` 8/8 音频套件 + `DU-363` `PongAudioPlugIn`/`ZizhanAudioPlugIn` 空指针与 48 kHz 校验 + `DU-439` `ZizhanAudioWakeSync` `ticks_per_frame<=0` 防 UB 守卫全绿） | `M1` 外放实声响度、主麦人声清晰度与 X 轴马达手感需用户物理在场签收（`PARK-01`） |
| 12 | **运维自救、回退链与 CI 门禁** | `DAILY_READY` | 非破坏性双根卷（64 GiB 活跃卷 + 19.4 GiB 完整回退卷，零 Android 分区写入）；Android `:8090`/`:5555` 局域网双通道常驻 + **21 轮受控实验实证三因子必要充分律 = `18/18 = 100%` 免拔插快启（`0/3` 缺任一因子）**；**`wave-defaulton-main-v25-r1` 零附加功能参数实机 `klog` 验真 8 组默认化开关全激活 + `19.09` 分钟连续 `<1 W` 深睡**；`wave-phase43-v2-unlocked` 全解锁验证 `5/5` 三摄 15 张真拍 + `15/15` 应用常驻 + `5/5` `cam+sleep` + `GFXPROBE 6/6` + `8/8` 截屏 PASS；**`DU-660` 有界试验 E3 零账号风险局域网通知中继实机验证原生中文静音横幅与跨重启锁屏通知堆叠直达**；`klog-doctor` + `crash-triage` + `zctl verify-wave` + `daily-use-regression` + `run-soak60.py` + `run-wave-{phase43,vrr10,gyromag2,defaulton-smoke}.py` + `daily-profile-defaults.py` + `sysctl-no-eagain.py` + `static-audit-shorten`（60 目标）+ 双核 **`gpu-v25`/`ci-v25`** + **`DU-80` 60 分钟满贯 `12/12` PASS** + 四大主机套件 + GitHub Actions 4/4 CI 全绿（已累计 **727 项 `DONE`**） | M3 离电脑启动 RAM 预演归 `PARK-04`；iCloud/APNs 账号凭据归 `PARK-07` |

---

## 二、仅剩的 15 分钟人工在场签收项（`HUMAN_CHECKLIST.md`）

上述 12 大子系统中所有可自动化客观指标均已完成无人实机或主机门禁验真，仅余以下需用户物理在场主观判断或涉及敏感凭据/不可逆决策的事项：

1. **M1 音频与触感主观签收（`PARK-01`，约 5 分钟）**：在场引导最新 `*-attended` 镜像，听感核验 Safari 视频外放、顶部听筒↔双扬热切、主麦录音与 X 轴线性马达震感。
2. **CAM-04 白天实景画质、双轨录像与 VRR 观感（`PARK-02` / `DU-53`，约 5 分钟）**：自然光下体验原版 `Camera.app` 三摄拍照/录像入库 `Photos.app` 与 `pong_vrr=1` 视觉流畅度。
3. **按需物理/凭据项（`PARK-03`..`PARK-06`，可选 5 分钟）**：室外 GPS 搜星、蓝牙耳机手工配对、微信扫码登录态体验、M3 离电脑启动两步零写入 RAM 预演。
