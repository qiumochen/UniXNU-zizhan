# 日常使用主力机就绪度总览报告（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

更新日期：2026-12-11（UTC+8）  
适用分支：`wip/2026-12-06-fix-cb-cm-wifi`（基于 `main` `c52aa60`）

本报告面向评估 Xiaomi MIX Fold 2（SM8475）运行 iPadOS 18.7.10（`22H374`）的**日常主力机就绪程度**，客观汇总 **12 大核心子系统**的实机定量证据、主机回归门禁覆盖、已知硬件/引擎边界，以及仅剩的 15 分钟人工在场签收项。

- 相关总台账见 [docs/progress/DAILY_USE_BACKLOG.md](progress/DAILY_USE_BACKLOG.md)。
- 100 款第三方应用兼容明细见 [APP-COMPAT-MATRIX.zh.md](APP-COMPAT-MATRIX.zh.md)。
- 系统架构与排障细节见 [DAILY-USE-ARCHITECTURE.zh.md](DAILY-USE-ARCHITECTURE.zh.md)、[COMPAT-FIXES-INDEX.zh.md](COMPAT-FIXES-INDEX.zh.md)、[SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)、[81 款实机与三大图形栈真因复盘](research/2026-12-11-photos-gpu-window-oom-and-85apps.md)、[Metal SoftISP v2 默认化定量评估](research/2026-12-11-metal-softisp-default-readiness.md) 与 [USB-A Fastboot 取证复盘](research/2026-12-11-usb-fastboot-forensics.md)。

---

## 一、12 大子系统主力机就绪度总表

| # | 子系统 | 当前就绪等级 | 核心实机 / 定量证据 | 已知边界或待在场项 |
| ---: | --- | --- | --- | --- |
| 1 | **冷启动与内存管理** | `DAILY_READY` | `SpringBoard` **`6.0 s`** 冷启（`0052` 4 核 CS4K 验签 4.34 GiB = `4.2 s`）；默认 **`U-04 Tier 1`（`9,983.94 MiB`, 5 banks）** + opt-in `Tier 2`（`10,207.94 MiB`, 11 banks）；`DU-84` **5/5（100%）**连续冷启 0 红线；10 GB Jetsam 配额调优 | 4 核 CS4K 已逼近 UFS 顺序吞吐极限，维持默认 |
| 2 | **折叠双屏、显示与 VRR** | `DAILY_READY` | 内屏 120 Hz + 四向 GPU 零拷贝（`1024 MiB` BO 池零降级）；**外屏合盖/电源键/桌面交互已由用户签收**；`DU-128` 5/5 轮外屏↔内屏合盖+深睡 0 黑屏；`pong_vrr=1` 6 次 120↔60 Hz 零错切换；已补齐 Stage Manager/Split View/零尺寸窗口守卫 | `pong_vrr=1` 保持 opt-in，待在场主观观感评估是否默认开启 |
| 3 | **深睡、待机功耗与温控** | `DAILY_READY` | **`<1 W`** 息屏深睡；`DU-88` 30 分钟纯息屏待机 **10/10 PASS**（总漂移 `+20 ms` / `11 ppm`，掉压 `1 mV`，`cpu_off_fail=0`）；`0053` 取消睡眠竞态 + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard`；`DU-51` 30.2 分钟混合压测与 `DU-87` 20.5 分钟高 GPU 压测 0 崩溃 0 限频 | `DU-80` 60 分钟超长稳剧本已就绪待 USB 恢复后补跑 |
| 4 | **Wi-Fi 网络栈** | `DAILY_READY` | DHCP `2.45–2.84 s direct`（36 轮冷启 100% 拿地址，P50=`2,711 ms`）；实测单向 `18.39–22.4 Mbps`、双向并发 `23.24 Mbps`（`rx no buffer=0, input stalls=0`）；`DU-43` 30 分钟 118/118 心跳零断链；`DU-71`/`DU-132` 3× 开关与跨深睡恢复全通 | 依赖本地 WPA2/5 GHz 路由；AWDL/AirDrop 无硬件（`wifip2pd` 已由 `0056` 节流） |
| 5 | **蓝牙子系统** | `CONTROL_READY` | `3 Mbps` UART + IBS 退避实机常驻（`DU-48` 245 次 IBS 唤醒 0 失败）；`Settings -> Bluetooth` 实时扫描外设无崩溃；HCI/IBS 20 轮唤醒重同步与畸形包模糊测试通过 | 蓝牙耳机/音箱物理手工配对与音质验收归 `PARK-05`（需人在场） |
| 6 | **SLPI 7 传感器与定位** | `INDOOR_READY` | SLPI PAS 12 WC FastRPC 40 Hz 7 传感器（加速度/陀螺仪/磁力计/气压/ALS/距感/铰链角）实机常驻；ALS 低亮平滑步进与防闪烁滞回加固；opt-in `zizhan_gnss=2` 室内协议链路验证通过 | `GNSS-01` 室外开阔天空真实搜星归 `PARK-03`；opt-in 陀螺仪/磁力计虚拟 HID 桥待实机终验 |
| 7 | **相机、Metal SoftISP 与录像** | `NIGHT_READY` | 原版 `Camera.app` 0 崩溃取景、三摄（`0.6x`/`1x`/前置）拍照保存至系统相册与缩略图回显；**Adreno 730 Metal Compute SoftISP v2** 实机 750+ 帧（20× 切镜头，暗室色偏 `C=0.074`，96× 提速，宿主机 10 场景 `maxC=0.0000`，[默认化评估](research/2026-12-11-metal-softisp-default-readiness.md)）；**Wave A 实机验真原版相机零 VPU 双轨 MJPEG+LPCM 录像**（`13.13 MiB`, 41 帧 + 207,055 音频样本, `drift_ms=67`, 含 `tkhd` 四向旋转矩阵、`<512 MiB` 磁盘保护与 `DU-341` 切镜头安全停录）直入 `Photos` 且 `ZizhanCompatSuite` 录像 `photos_ok=1` | `CAM-04` 白天自然光主观画质归 `PARK-02`（完成后即可切换 Metal SoftISP 默认开启）；`IMX766` 主摄 `CSID_0 RDI0` 硬件定界停放（`DU-14`），默认 `OV13B10` 稳定回退 |
| 8 | **视频硬件解码（`VPU-05`）** | `DAILY_READY` | `VPU-05` 1080p H.264/HEVC `VideoToolbox` 零拷贝硬解默认开启（Stages 1..11，`114–194 fps`，`quarantine=0`）；Safari 1080p 弹幕播放全彩零花屏；>1080p/10-bit 自动安全回退软解；256 组畸形码流模糊测试 0 越界 | `VPU-ENC` 硬编因 SM8475 EL2 对非安全写 Venus SMR 注入 SError 定界停放（`DU-30`），录像已改走零 VPU 软件直通方案 |
| 9 | **系统原生应用（18/18）** | `DAILY_READY` | 18/18 原生系统 App 0 崩溃（含 `0054` 修复 `Maps`、Carbon 第 2 轮 `_MTLDevice` limits + VisionKit/MPS 守卫修复原生 `Photos.app`、`gpu-v20` 合入 `ZizhanGpuWindows KindHeavy` 固定分 `slot 3 256 MiB` 根治重多任务 64 MiB 纹理 OOM + XNU `0057` 放宽 `MiniIOSurface` 1D `L008` 线性宽度根治 `Spotlight` `0xe00002c2` + `NBDevice -architecture` 根治 `MTLAssetUpgraderD` `nil` 断言；`Safari`、`Files`、`Notes`、`Settings`、`Calendar`/`Reminders`/`Contacts`/`Clock` 全通） | `Weather` 实时预报依赖 Apple 服务端与蜂窝/位置服务不可用 |
| 10 | **第三方 App 侧载生态（100 款）** | `DAILY_READY` | 5/5 中文商业 App（**Bilibili / 小红书 / Kumone / SenPlayer / 微信**）冷启与深水交互全通（XNU `0055` 根治微信 70.25 s `kGUARD_EXC_MOD_REFS`）；**`DU-371` 实机直装第 15–17 批 15/15 款达成 81 款实机已安装 / 65 款实机目视渲染 `DEVICE_RENDER_PASS`** + 第 18–20 批 15 款零 Flutter 预检就绪（**总矩阵达 100 款里程碑**）；覆盖升级保数据（`DU-60`）、FAT64/嵌套 `.framework` `cd_ident` 与 `$(...)`/`${...}` 未展开宏清洗（`DU-338`/`DU-355`）、`DU-397` `/status queued_sizes` 防陈旧包复用、`DU-426`/`DU-434` KFD/MDC 提示与 Xcode 16 `*.debug.dylib` C 级拦截、`SIGPIPE` 防护与 81 图标多页压力验真 | 加密 FairPlay IPA（`cryptid=1`）显式拦截；Flutter 3.29+/Impeller（4 款已定界）；`SameBoy`（`sdk 27.1` 缺 `@rpath`）；`misaka`/`ControlConfig`/`TrollApps`（KFD/MDC/TrollStore 专用边界已定界）；4 款 `.framework` 修复包与第 18–20 批 15 款待下轮单次静音波次推进；账号登录态归 `PARK-06` |
| 11 | **音频与触感通路** | `SILENT_VERIFIED` | 硬件实证底扬 `0x42` TDM slot 1 收到完整 1 kHz 波形 + 听筒↔双扬会中热切 `2/2`；`dry=1` 静音锁不变量覆盖全部打断、256 轮连发与深睡唤醒路径（`DU-342` 8/8 音频套件 + `DU-363` `PongAudioPlugIn`/`ZizhanAudioPlugIn` 空指针与 48 kHz 校验 + `DU-439` `ZizhanAudioWakeSync` `ticks_per_frame<=0` 防 UB 守卫全绿） | `M1` 外放实声响度、主麦人声清晰度与 X 轴马达手感需用户物理在场签收（`PARK-01`） |
| 12 | **运维自救、回退链与 CI 门禁** | `DAILY_READY` | 非破坏性双根卷（64 GiB 活跃卷 + 19.4 GiB 完整回退卷，零 Android 分区写入）；Android `:8090`/`:5555` 局域网双通道常驻 + **四组 2×2 对照确证「干净重启后零重 ADB 会话 + ≥40m 冷静窗 + `pre_reset_dwc3_direct`」免拔插恢复规律（`DU-431` 固化 `same_boot_heavy_adb` 门控 + `DU-438` `os-trial-edit --reboot-android-after`）**；`klog-doctor` + `crash-triage` + `zctl verify-wave`（自动解析 `gfxprobe`/`Photos slot`/录像保存）+ `daily-use-regression` + `static-audit-shorten`（60 目标）+ 双核 `gpu-v20`/`ci-v20` + 机内 OS 窗口 `fix-phase17-v64-64g` 整盘回读 PASS + 三大主机套件 + GitHub Actions CI 全绿（已累计 **400 项 `DONE`**） | M3 离电脑启动 RAM 预演归 `PARK-04` |

---

## 二、仅剩的 15 分钟人工在场签收项（`HUMAN_CHECKLIST.md`）

上述 12 大子系统中所有可自动化客观指标均已完成无人实机或主机门禁验真，仅余以下需用户物理在场主观判断或涉及敏感凭据/不可逆决策的事项：

1. **M1 音频与触感主观签收（`PARK-01`，约 5 分钟）**：在场引导最新 `*-attended` 镜像，听感核验 Safari 视频外放、顶部听筒↔双扬热切、主麦录音与 X 轴线性马达震感。
2. **CAM-04 白天实景画质、双轨录像与 VRR 观感（`PARK-02` / `DU-53`，约 5 分钟）**：自然光下体验原版 `Camera.app` 三摄拍照/录像入库 `Photos.app` 与 `pong_vrr=1` 视觉流畅度。
3. **按需物理/凭据项（`PARK-03`..`PARK-06`，可选 5 分钟）**：室外 GPS 搜星、蓝牙耳机手工配对、微信扫码登录态体验、M3 离电脑启动两步零写入 RAM 预演。
