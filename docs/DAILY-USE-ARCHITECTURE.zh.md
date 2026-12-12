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
   - 动态刷新率 `pong_vrr=1`（静止降 60 Hz、交互升 120 Hz，`skips=0`，`wave-vrr10-v24` `10/10` + 2× 深睡实证）已随日用配置默认开启（保留 `pong_vrr=0` 与 `zizhan_daily=0` 一键回退）；L18 背光 DCS 与 TCS3720 ALS 自动调光、唤醒防爆闪就绪。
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
   - SLPI（PAS 12）40 Hz 7 传感器流（`zizhan_slpi=4` + `zizhan_sensors_all=1` + `zizhan_als_autobright=1` 默认开启）；用户态默认发布方向/ALS/加速度计及 **40 Hz CoreMotion 陀螺仪/传统磁力计虚拟 HID**（`zizhan_hid_gyro_mag=1` 默认开启、`=0` 回退；`=2` typed 磁力计事件保持严格 opt-in，见 [设计文档](research/2026-12-11-coremotion-gyro-mag-hid.md)）。
5. **多媒体、硬解、软 ISP 与原生相册**
   - **VPU-05 硬解**：默认开启 Iris2 PAS 9 1080p H.264/HEVC `VideoToolbox` 零拷贝硬解（`114–194 fps`，`quarantine=0`，支持动态分辨率与 B 帧；`>1088p` 或 10-bit 自动回退软解）。
   - **相机与零 VPU 录像**：三摄（`1x` / `0.6x` / 前置）默认开启 `zizhan_cam_stream=1` + `zizhan_cam_raw10=1` + **Adreno 730 Metal Compute SoftISP v2**（内核降耗 `96x`、暗室色偏 `C=0.074`，`DU-686` `6×` 相机 `metal_oom=0`，保留 `zizhan_cam_metal_isp=0` 一键回退原厂标定 CPU SoftISP v2 及单帧失败原子回退，`zizhan_cam_ife0=0` 保持默认关闭，见 [默认化评估](research/2026-12-11-metal-softisp-default-readiness.md) 与 [A/B 评估](research/2026-12-11-metal-vs-cpu-softisp-ab.md)）；原版 `Camera.app` 接管界面集成拍照/录像切换与零 VPU `sw-mjpeg-passthrough`（`ImageIO` + `AVAssetWriter(outputSettings: nil)`，优先写入 `NSTemporaryDirectory()` 沙盒安全路径，并配纯 C 双轨音视频同步助件 `userland/zizhan-sw-avmux18.h`）。
   - **原生 `Photos.app` 兼容**：Carbon 第 2 轮 `_MTLDevice` limits 补丁（`maxTex2D=16384x16384`）+ `DU-121`/`DU-565` VisionKit/`MPSKernel` 全局守卫（`zizhan_photos_vk_guard=0` / `zizhan_mps_guard=0` 可关闭）+ `KindHeavy` `256 MiB` 专槽，支持网格、全屏缩放、`.mov` 循环播放、蓝心收藏与 `(i)` EXIF 详情。
6. **第三方 App 兼容与侧载闭环**
   - 结合 `installd stype=1`、`thid_should_crash=0`、默认开启的 `zizhan_inject_apps=1`、XNU `0054` `IOSurfaceSharedEvent`、XNU `0055` 第三方容器原生 3P `IPC/EXC_GUARD` 策略（`zizhan_3p_ipc_policy=0` 可关闭）、`ZizhanInstaller` v2（`:8088` `256 KiB` 恒定内存流式上传、XML+DER 双 entitlements 保留、`cd_ident` 自动对齐、覆盖升级保数据）与 10 GB RAM Jetsam 扩容，已实机验证 **100/100 款用户 App 安装与 90 款目视截屏渲染 PASS**（`GFXPROBE 6/6`、`FULLSMOKE 9/9`）。

## 2. 常用运行时回退与诊断开关速查

| 开关 | 默认值 | 作用与排障用途 |
| --- | --- | --- |
| `zizhan_daily=0` | `1`（开） | 总控一键退回全默认关闭基线（显式单项参数优先） |
| `zizhan_mem_tier=0` | `1` (Tier 1) | 回退 `9,728 MiB` 基线内存布局；`=2` 开启 Tier 2 (`10,207 MiB`) |
| `pong_vrr=0` | `1`（开） | 关闭 120↔60 Hz 动态刷新率切换，回退静态 120 Hz |
| `zizhan_sleep=0` | `1`（开） | 关闭 `<1 W` 平台深睡（`zizhan_sleep_wake_s` 默认 `0` 关闭定时自动唤醒） |
| `zizhan_chg_ma=0` | `1500` | 取消 1500 mA 充电限流（或传入其他 mA 档位） |
| `zizhan_slpi=0` / `zizhan_hid_gyro_mag=0` | `4` / `1` | 关闭 SLPI 40 Hz 7 传感器或 40 Hz CoreMotion 陀螺仪（`=2` typed 磁力计保持默认关闭） |
| `zizhan_bt_probe=0` | `4` | 关闭 3 Mbps 蓝牙 IBS 桥接（`pong_wifi=0` 时自动跳过） |
| `zizhan_audio_service=0` / `zizhan_audio_prm=0` | `1` / `42` | 关闭原生静音音频服务与 PRM 42 守护（`zizhan_audio_attended` 严格默认 `0`） |
| `zizhan_cam_raw10=0` / `zizhan_cam_metal_isp=0` | `1` / 自动 | 回退内核 BGRA 或 CPU SoftISP v2（`zizhan_cam_ife0` 严格默认 `0`） |
| `zizhan_inject_apps=0` | `1`（开） | 关闭第三方容器与系统相机/浏览器应用兼容层注入 |
| `zizhan_sleep_cancel_guard=0` | `1` | 关闭 `0053` 亮屏/电源键取消睡眠保护 |
| `zizhan_sleep_cpu_early=1` | `0` | 恢复 `WillSleep` 阶段提前降频（对照 `DU-51`） |
| `zizhan_autosleep_post_busy_s=0` | `4` | 关闭后台子系统退出后 4 s 自动睡眠冷静窗（对照 `DU-155`） |
| `zizhan_3p_ipc_policy=0` | `1` | 关闭 XNU `0055` 第三方容器 3P IPC/EXC_GUARD 策略 |
| `zizhan_klog_filter=0` | `1` | 关闭 XNU `0056` ramoops 无害刷屏节流 |
| `zizhan_photos_vk_guard=0` | `1` | 关闭 `Photos.app` VisionKit/MPSCNNPoolingMax 降级守卫 |
| `zizhan_stock_camera=1` | `0` | 关闭原版 `Camera.app` UIKit 取景器接管 |
| `zizhan_debugd=1` | `0`（关） | 仅自动化/测试包显式开启 `:8089` 调试面（日常用户默认关闭） |

## 3. 宿主机自动化回归与安全门禁

- **三大主机套件**（零硬件要求、接入 GitHub Actions）：
  - `python3 tools/zizhan/mac/check-daily-use-host.py`（覆盖电源/睡眠/相机/安装器/回归编排/隐私断链/日志医生/崩溃归因等全量 ASan/UBSan + 边界单测）
  - `python3 tools/zizhan/mac/check-display-host.py --cc clang`
  - `python3 tools/zizhan/mac/check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`
- **统一回归与离线诊断入口**：
  - `tools/zizhan/mac/daily-use-regression.py`：强制拦截含 `attended` 路径或 `unixnu.toml` / `chosen-bootargs` / `kernel.macho.adt` 嵌入有声标志的镜像，以及 `<600 KB` 截断 ADT。
  - `tools/zizhan/mac/zctl.py triage <klog>`：纯离线一键联动 `zizhan-klog-doctor.py` + `zizhan-crash-triage.py` 输出红线与崩溃归因报告。
  - `tools/zizhan/tests/repo-hygiene.py`：全仓库 Python 语法编译、私密路径/局域网 IP 零泄露与公开 Markdown 内部链接断链扫描。

---

## 六、后置 USB-A Fastboot 偶发未枚举机理、诊断与物理恢复指引（DU-198）

### 1. 现象与底层机理
- 在 Apple Silicon / macOS 宿主机通过后置 USB-A 端口执行连续多轮 `Android -> fastboot -> iPadOS -> Android` 临时引导后，偶发出现 `adb reboot bootloader` 进入 ABL fastboot，但宿主机未枚举 `18d1:d00d`（`usb-attach.py` 返回 `NO_FASTBOOT`）。
- 实测机理：USB 2.0 集线器端口（`AppleUSB20HubPort`）在部分主机控制器上遇到快节奏 D+ 上拉切换后，软件端口断电周期（`uhubctl -a off` / `kPowerStateOff=0ms`）未必真正拉低物理 VBUS，导致端口状态锁死在 `0x0100 power`（`kPortStatConnectCount` 停滞、`connect=0`）；此时即便手机已处于 ABL fastboot 且 D+ 上拉有效，主机端仍不会重新发起 `USB Reset`。
- 另一方面，Android 内核的 `dwc3` USB gadget 与 ABL fastboot 使用独立初始化路径，因此在返回 Android 后，ADB 或局域网自救通道（`:8090` + `:5555`）往往仍保持完全在线。

### 2. 分级诊断步骤（严禁无限重试）
1. **停止继续调用 `fastboot` / `uhubctl`**：若 `usb-attach.py` 在有界尝试内返回 `NO_FASTBOOT` 且证据 JSON 中包含 `diagnostic_hint`（`0` 个 fastboot USB 对象），立即停止重试，避免反复切端口。
2. **宿主机离线自检**：
   ```bash
   python3 tools/zizhan/mac/lan-rescue.py diagnose
   python3 tools/zizhan/mac/lan-rescue.py status
   ```
   核对 8/8 密封与回退锚点完整、设备处于干净 Android 且电量/温度健康。
3. **区分 ADB 掉线 vs Fastboot 物理锁死**：
   - 若仅 Android 态 ADB 消失，先经局域网自救尝试 `lan-rescue.py recover-usb`（仅触发 `dwc3` gadget 软重置，不刷任何分区）；
   - 若 Android ADB 在线但进入 fastboot 仍不枚举 `18d1:d00d`（`kPortStatConnectCount` 不增长），则属于物理端口/线缆 VBUS 锁死，需要人工物理重插。

### 3. 物理恢复流程
1. 拔下后置 USB-A 端或手机端 Type-C 线缆，静置 **3–5 秒** 让集线器端口彻底放电释放锁存；
2. 重新插紧至**宿主机后置 USB-A 端口**（避免前排或非受控扩展坞）；
3. 确认 `adb devices` 恢复在线后，再用有界工具 `tools/zizhan/mac/boot.sh` / `cycle.sh` 执行单次验证。

---

## 七、全栈安全防线与工程韧性加固（Phase 14–15）

1. **驱动与内核时间/边界安全**：
   - `drivers/PongPower/ZizhanSlpiSensors.h` `step_quiesce()` 增补 `now_ms < q.off_since_ms` 无符号回绕保护，防止系统校时/时钟回拨导致传感器静默超时误判；已随 `gpu-v17` / `ci-v17` 双核编译落袋。
   - `tools/zizhan/tests/static-audit-shorten.py` 扩充至 **60 个核心 C/C++ 目标**（`-Wall -Wextra -Werror` + Clang `-Wshorten-64-to-32`），跨 macOS Clang 与 Ubuntu Linux GCC 14 全绿。
2. **用户态侧载与兼容层加固**：
   - `userland/installer/ZizhanInstaller.m`：在 `sign_nested_bundles_recursive()` 中将 `.framework` 纳入 `cd_ident == CFBundleIdentifier` 强制对齐（根治多框架第三方 IPA 安装失败），并在 `main()` 全局 `signal(SIGPIPE, SIG_IGN)`、增补 `431` 超长头区分、重复 `Content-Length` 拒绝与 `.tipa` 列举。
   - `userland/settings_compat18.c` / `userland/ui_compat18.c`：修复 `ui_escape` 空指针/截断与 `ui_battery_inputs` 未初始化栈缓冲区及 `snprintf` 返回值下溢，收紧 `sysctlbyname("hw.product")` NUL 边界。
3. **无人值守静音与零拔插 USB-A 自救防线**：
   - `tools/zizhan/mac/daily-use-regression.py` 镜像级静音扫描精确解析嵌入 `args="..."` 命令行（避免内核 `.rodata` 日志字面量误报），确保任何含 `zizhan_audio_attended=1` / `zizhan_user_present=1` / `zizhan_pulse_dry=0` / `zizhan_haptics_dry=0` 的镜像在无人模式一律以 `rc=2` 拒启。
   - `tools/zizhan/mac/usb-attach.py` + `boot.sh`：基于 `2t141glz`（PASS）vs `6x3i9xh4`（FAIL）A/B 实证，默认在 `lan_pre_reset_dwc3` 断链后 `2 s` 内直接经局域网派发 `reboot-bootloader`（`pre_reset_dwc3_direct`），避免有线 ADB 重连后中途断链诱发集线器锁存。
4. **CI 防超时与离线诊断聚合**：
   - `.github/workflows/daily-use-host.yml` 去除重复 INFRA-APP 子套件并将超时上调至 `10 min`，稳定约 4 分钟全绿；`zctl.py report-waves`、`zizhan-klog-doctor.py`（SLPI/VRR 指标）与 `daily-use-regression.py`（60m 长稳断点摘要）构成完整离线分析闭环。
