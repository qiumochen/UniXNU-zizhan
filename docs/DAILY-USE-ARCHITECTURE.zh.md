# Xiaomi MIX Fold 2 (`zizhan`) iPadOS 18.7.10 日用适配架构与排障总览

> 适用版本：iPadOS 18.7.10 (`22H374`, `iPad7,12`) on Qualcomm SM8475 (`zizhan`)  
> 相关文档：[当前进度](progress/STATUS.md) · [日常使用总台账](progress/DAILY_USE_BACKLOG.md) · [第三方 IPA 侧载兼容与排障](SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md) · [待人工验证清单](progress/HUMAN_CHECKLIST.md)

## 1. 全栈架构分层

1. **启动与内存（UEFI / DarwinBoot24 / U-04）**
   - 非破坏性临时启动：`fastboot boot` 引导 RAM 镜像，不修改 Android `boot_a`/`boot_b` 或系统分区；非破坏性 64 GiB 根卷与 19.4 GiB 回退根卷并存。
   - **6 秒冷启**：UFS 512 KiB 2-PRDT + 4 线程并行 `cs_native4k_prepare` + AMFI 缓存；冷启路径剖析见 [2026-12-10-cold-boot-profile.md](research/2026-12-10-cold-boot-profile.md)。
   - **受管内存**：默认开启 `U-04 Tier 1`（`9,983.94 MiB`，5 banks；`zizhan_mem_tier=0` 一键回退 `9,728 MiB`）；`U-04 Tier 2`（`10,207.94 MiB`，11 banks）保持严格 opt-in（`zizhan_mem_tier=2`）。
2. **显示、折叠屏与 GPU（Adreno 730 / Turnip / VRR）**
   - 内屏 8.02" 120 Hz 四向零拷贝扫描输出（`1024 MiB` GPU BO 池 + `NativeAdrenoMaxClients=26` 独立 32-bit 窗口分配）；外屏 6.56" `1080×2520` 支持物理霍尔/铰链自动合盖切换、外屏时钟、`1:1`/`2:1` 桌面与电源键亮灭（已签收）。
   - 动态刷新率 `pong_vrr=1`（静止降 60 Hz、交互升 120 Hz，`skips=0`）作为 opt-in 就绪；L18 背光 DCS 与 TCS3720 ALS 自动调光、唤醒防爆闪就绪。
3. **深睡、温控与电源（`<1 W` 平台休眠 + 竞态防护）**
   - 正常熄屏 4 秒进入 `<1 W` 真深睡（PSCI CPU_OFF + RPMh 投票 + Gunyah 看门狗 250 ms 轻拍；30 分钟纯待机漂移仅 `+20 ms / 11 ppm`，掉压 `1 mV`）。
   - 三层竞态与防挂死保护：
     - **XNU `0053` 取消睡眠竞态保护**（`zizhan_sleep_cancel_guard=0` 可关闭）：亮屏/电源键到达时安全中止 `IOPMrootDomain` `askChangeDownDone()`；
     - **`DU-51` 睡眠降频后移**：将 CPU/L3 300 MHz 降频移至 `boardPrepare()`（`disk_sync_callout` 之后，根治重脏页 30 s 挂起；`zizhan_sleep_cpu_early=1` 可回退）；
     - **`DU-155` `ZizhanAutosleepGuard`**：相机/VPU/音频 `busy 1->0` 退出后附加 4 s 冷静窗（`zizhan_autosleep_post_busy_s`），防止后台子系统拆链撞高频自动睡眠。
   - 双 Bank TSENS-v2 扩展温控仲裁（`90 °C` CPU / `85 °C` GPU）与真实百分比电池快照。
4. **无线连接与传感器（Wi-Fi / BT / SLPI / GNSS）**
   - Wi-Fi（Ath11k/QCA6490，ASPM L1 + DBI `0x830` W1C）：DHCP `2.4–2.8 s direct`，双向并发吞吐 `23.24 Mbps`（`rx no buffer=0`、`input stalls=0`），支持飞行模式切换与跨深睡秒级重连。
   - 蓝牙 `3 Mbps` QCA6490 IBS 休眠退避（`zizhan_bt_ibs_legacy=1` 回退）。
   - SLPI（PAS 12）40 Hz 7 传感器流；用户态默认发布方向/ALS/加速度计虚拟 HID，另提供默认关闭的 `zizhan_hid_gyro_mag=1` 陀螺仪/磁力计虚拟 HID 桥接（[设计文档](research/2026-12-11-coremotion-gyro-mag-hid.md)）。
5. **多媒体、硬解、软 ISP 与原生相册**
   - **VPU-05 硬解**：默认开启 Iris2 PAS 9 1080p H.264/HEVC `VideoToolbox` 零拷贝硬解（`114–194 fps`，`quarantine=0`，支持动态分辨率与 B 帧；`>1088p` 或 10-bit 自动回退软解）。
   - **相机与零 VPU 录像**：三摄（`1x` / `0.6x` / 前置）支持原厂标定 CPU SoftISP v2（默认）与 Adreno 730 Metal Compute SoftISP v2（opt-in `zizhan_cam_raw10=1 zizhan_cam_metal_isp=1`，内核降耗 `96x`、暗室色偏 `C=0.074`，见 [A/B 评估](research/2026-12-11-metal-vs-cpu-softisp-ab.md)）；原版 `Camera.app` 接管界面集成拍照/录像切换与零 VPU `sw-mjpeg-passthrough`（`ImageIO` + `AVAssetWriter(outputSettings: nil)`，优先写入 `NSTemporaryDirectory()` 沙盒安全路径，并配纯 C 双轨音视频同步助件 `userland/zizhan-sw-avmux18.h`）。
   - **原生 `Photos.app` 兼容**：Carbon 第 2 轮 `_MTLDevice` limits 补丁（`maxTex2D=16384x16384`）+ `DU-121` 4 处 VisionKit/`MPSCNNPoolingMax` 降级守卫（`zizhan_photos_vk_guard=0` 可关闭），支持网格与全屏缩放浏览。
6. **第三方 App 兼容与侧载闭环**
   - 结合 `installd stype=1`、`thid_should_crash=0`、XNU `0054` `IOSurfaceSharedEvent`、XNU `0055` 第三方容器原生 3P `IPC/EXC_GUARD` 策略（`zizhan_3p_ipc_policy=0` 可关闭）、`ZizhanInstaller` v2（`:8088` `256 KiB` 恒定内存流式上传、XML+DER 双 entitlements 保留、`cd_ident` 自动对齐、覆盖升级保数据）与 10 GB RAM Jetsam 扩容，已实机验证 36 款用户 App 安装与 31 款原生/商业 App 冷启渲染。

## 2. 常用运行时回退与诊断开关速查

| 开关 | 默认值 | 作用与排障用途 |
| --- | --- | --- |
| `zizhan_mem_tier=0` | `1` (Tier 1) | 回退 `9,728 MiB` 基线内存布局；`=2` 开启 Tier 2 (`10,207 MiB`) |
| `pong_vrr=1` | `0` | 开启 120↔60 Hz 动态刷新率切换 |
| `zizhan_sleep_cancel_guard=0` | `1` | 关闭 `0053` 亮屏/电源键取消睡眠保护 |
| `zizhan_sleep_cpu_early=1` | `0` | 恢复 `WillSleep` 阶段提前降频（对照 `DU-51`） |
| `zizhan_autosleep_post_busy_s=0` | `4` | 关闭后台子系统退出后 4 s 自动睡眠冷静窗（对照 `DU-155`） |
| `zizhan_3p_ipc_policy=0` | `1` | 关闭 XNU `0055` 第三方容器 3P IPC/EXC_GUARD 策略 |
| `zizhan_klog_filter=0` | `1` | 关闭 XNU `0056` ramoops 无害刷屏节流 |
| `zizhan_photos_vk_guard=0` | `1` | 关闭 `Photos.app` VisionKit/MPSCNNPoolingMax 降级守卫 |
| `zizhan_cam_raw10=1 zizhan_cam_metal_isp=1` | `0` | 开启 Adreno 730 Metal Compute SoftISP v2 |
| `zizhan_hid_gyro_mag=1` | `0` | 开启 opt-in 陀螺仪/磁力计虚拟 HID 桥接 |
| `zizhan_stock_camera=1` | `0` | 关闭原版 `Camera.app` UIKit 取景器接管 |

## 3. 宿主机自动化回归与安全门禁

- **三大主机套件**（零硬件要求、接入 GitHub Actions）：
  - `python3 tools/zizhan/mac/check-daily-use-host.py`（覆盖电源/睡眠/相机/安装器/回归编排/隐私断链/日志医生/崩溃归因等全量 ASan/UBSan + 边界单测）
  - `python3 tools/zizhan/mac/check-display-host.py --cc clang`
  - `python3 tools/zizhan/mac/check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`
- **统一回归与离线诊断入口**：
  - `tools/zizhan/mac/daily-use-regression.py`：强制拦截含 `attended` 路径或 `unixnu.toml` / `chosen-bootargs` / `kernel.macho.adt` 嵌入有声标志的镜像，以及 `<600 KB` 截断 ADT。
  - `tools/zizhan/mac/zctl.py triage <klog>`：纯离线一键联动 `zizhan-klog-doctor.py` + `zizhan-crash-triage.py` 输出红线与崩溃归因报告。
  - `tools/zizhan/tests/repo-hygiene.py`：全仓库 Python 语法编译、私密路径/局域网 IP 零泄露与公开 Markdown 内部链接断链扫描。
