# 日常主力机可用性总表（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

更新日期：2026-12-23（UTC+8）

**结论**：`v71` + `v104-64g`（Mesa `0007`、130 款应用）已通过独立 Carbon 交付门禁 #12（`DELIVERY_GATE_PASS`），新版 8 核在场候选包 `delivery-20261223-v71-v104-attended` 已离线就绪。第三方应用升至 130/130 装通、118/130（90.8%）实机渲染通过，含 60 分钟 VRR 与 120 分钟待机深睡在内的 `UAT-01..68` 共 68 项无人值守任务已全量收官。

本文严格区分真机实测（`DEVICE_VERIFIED`）与纯主机验证（`HOST_VERIFIED`）。明细记录见：
- 单页实时台账：[docs/progress/STATUS.md](progress/STATUS.md)
- Phase 106 进展记录：[docs/progress/2026-12-23-phase106-gate12-pass-130apps-and-wave-completion.md](progress/2026-12-23-phase106-gate12-pass-130apps-and-wave-completion.md)
- 待人工可选体验：[docs/progress/HUMAN_CHECKLIST.md](progress/HUMAN_CHECKLIST.md)
- 第三方应用明细：[docs/APP-COMPAT-MATRIX.zh.md](APP-COMPAT-MATRIX.zh.md)
- 图形栈取证与 M4 方案：[DU-176 取证](research/2026-12-21-du176-pongmetal-vectorkit-forensics.md) · [`NO_FASTBOOT` 与 M4](research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md)

---

## 一、12 大核心子系统可用性总表

| # | 子系统 | 当前状态 | 实机与主机核心证据 | 已知边界与下一步 |
| ---: | --- | --- | --- | --- |
| 1 | 冷启动与内存 | `DEVICE_VERIFIED` | `SpringBoard` 约 6 秒冷启；默认 9,983.94 MiB 受管内存，Tier 2 实测 10,295 MiB；8 核满核运行。 | Tier 2 维持可选开启，默认保留保守余量。 |
| 2 | 折叠双屏与显示 | `DEVICE_VERIFIED` | 内屏 120 Hz 稳态；`UAT-38` 25/25 折合、`UAT-37` 外屏 O-2 `6/6`、`UAT-36` 60 分钟 `pong_vrr=1` `PASS`（`skips=0, errors=0`）。 | 默认保持 `pong_vrr=0` 与外屏关闭；动态 VRR 建议 `<35%` 锁 120 Hz、`>=35%` 开启。 |
| 3 | 旋转与控制中心 | `DEVICE_VERIFIED` | 门禁 #12 四向旋转与控制中心全绿；`UAT-32` 30 轮快慢/旋转/锁屏下拉控制中心 `30/30 PASS`。 | 平放冷启偶见短暂 `ori=1` 后旋即归正 `wori=4`。 |
| 4 | 深睡与温控 | `DEVICE_VERIFIED` | `UAT-51` 120 分钟待机深睡 `PASS`（均值 `442.0 mW < 1 W`、最大切换 `0.1982 s < 0.3 s`、`8/8 TIMER_RTC` 零伪唤醒）；`UAT-52` 满载 `74.6/93.5 °C < 95 °C`。 | 深睡待机与温控门禁已全量达标，无待跑长稳队列。 |
| 5 | Wi-Fi 与远程控制 | `DEVICE_VERIFIED` | 固定 `02:03:7f` 本地 MAC；`UAT-48` 10 轮唤醒复网 `p50=323.5 ms`、`max=765.8 ms`；支持 `zctl` 软重启。 | 依赖常规 WPA2/5 GHz 路由；无 AirDrop 硬件支持。 |
| 6 | 蓝牙子系统 | `DEVICE_VERIFIED` | 3 Mbps UART 常驻稳定；`UAT-50` 5/5 BLE 探测零 H4 失步、零 `bluetoothd` 崩溃。 | 蓝牙耳机物理配对与音质听感归可选人工项（`PARK-05`）。 |
| 7 | 传感器与定位 | `DEVICE_VERIFIED` | SLPI 7 传感器 40 Hz 稳定上报；陀螺仪接入 CoreMotion，自动亮度平滑；室内 GNSS 链路已通。 | 室外开阔天空 GPS 搜星归可选人工项（`PARK-03`）。 |
| 8 | 相机与录像 | `DEVICE_VERIFIED` | `IMX766 3/3 LOCKED` 入库 `Photos 129->130`；`UAT-26` 四向 EXIF `4/4`、`UAT-27` 3 分钟录像漂移 `<=67 ms`。 | `zizhan_cam_ife0=1` 维持可选开启，待白天自然光画质对比。 |
| 9 | 影音与硬解 | `DEVICE_VERIFIED` | `VPU-05` 1080p 硬解默认开启；`UAT-30` 动态分辨率、`UAT-41` `48 kHz` 静音麦环与门禁 #12 `StartIO 5/5` 全通。 | 超过 1080p 或 10-bit 自动回退软解；硬件编码停放。 |
| 10 | 图形栈与原生应用 | `DEVICE_VERIFIED` | Mesa `0007` 根治 `DeviceLost`（`UAT-23` `10/10`）；`UAT-29` 相册编辑（`diff=17.71`）与 `UAT-42`/`46` 全通。 | `Maps` 中央矢量瓦片深灰底停放；22H374 分屏/PiP 见边界。 |
| 11 | 第三方应用生态 | `DEVICE_VERIFIED` | `130/130` 装通（100%），**118/130（90.8%）** 实机渲染通过；`ZizhanInstaller v2` 实显 `已装 130 个`。 | 加密包、无 JIT 模拟器、越狱工具与 Flutter/Impeller 停放。 |
| 12 | 双启动与运维工具 | `DEVICE_VERIFIED` | M4 `boot_b` 零冷静窗支撑门禁 #12 与十余轮功能波次（`0` 次进 `ABL Fastboot`）；原厂分区未动。 | 推荐在场包更新为 `delivery-20261223-v71-v104-attended`。 |

---

## 二、人工终验与门禁 #12 基线（`DEVICE_VERIFIED`）

**Phase 102 人工终验与 Phase 106 Carbon 门禁 #12（`v71` + `v104-64g`）均已全绿通过**，零阻断项：
- 方向与手势：四向旋转准确、平放自愈（`OBS-15`）；首拉控制中心第 1 页、方向锁、媒体页与 `UAT-32` 30 轮压测全通（`OBS-16`）。
- 影音与触感：Safari 与原生 B 站立体声同步（`StartIO 5/5`、`starved=0`），`UAT-30` 硬解与 `UAT-41` 静音麦克风采集环通过。
- 相机与相册：`IMX766 C-PHY LOCKED 3/3` 实拍入库 `Photos`（`129 -> 130`）；`UAT-26` 四向 EXIF `ori=8/6/3/1`、`UAT-27` 3 分钟双轨软件录像与 `UAT-29` 相册编辑流程全通。
- 当前推荐在场包：`delivery-20261223-v71-v104-attended`（`8cafe8f5fb29…`，防误启 `rc=2`）已离线就绪；保留门禁 #11 的 `delivery-20261222-v71-v103-attended`（`f8344dfa2ffc…`）作回退包。

---

## 三、M4 零冷静窗双启动实况（`DEVICE_VERIFIED`）

开发迭代与日常离电脑双启动现已统一到 M4 `boot_b` 方案：
- **三阶段实机落盘通过**：Stage 1 内存演练确认 `ZIZ1SHOT` 跳前清零；Stage 2 用户态 `fastbootd` 仅刷 `boot_b`（回读 `aafb90d700ed…`），原厂 `boot_a` 与 `recovery_b` 未动；Stage 3 三步免冷静窗验收全绿。
- **稳定零冷静窗运行**：Phase 105–106 连续完成二十余轮零等待、零进 `ABL Fastboot` 的功能波次与门禁 #12 三波次采集。
- **安全回退保留**：默认开机 10 秒进原厂 Android；`ABL Fastboot` 仅保留作极端应急路径，且默认保持 `ZIZHAN_BOOT_NO_RETRY=1`。

---

## 四、`v104-64g` 图形栈、应用生态与最新波次实况

Phase 105–106 在 `v71` + `v104-64g`（`os_sha256=b6db1a645d46…`）上完成主力机收口验证：
- **图形栈与原生应用（`DEVICE_VERIFIED`）**：Mesa `0007` 彻底消除并发 `DeviceLost`（`UAT-23` 10/10 全绿，BO 峰值 `1053/1536 MiB`）；`UAT-29` 相册网格、缩放、进入编辑（`diff=17.71`）与删改通过；`UAT-32` 30 轮控制中心全通。
- **相机、录像与双屏（`DEVICE_VERIFIED`）**：`UAT-26` 四向实拍 EXIF 全部正确；`UAT-27` 连续 3 段软件录像 `180.0 s` 音画漂移不超过 `67 ms`；`UAT-37` 外屏 O-2 `6/6` 与 `UAT-38` 25 次折合唤醒全通。
- **第三方生态升至 130 款（`DEVICE_VERIFIED`）**：`UAT-56` 新增第 21–26 批 30 款开源 4K 应用全部装通，累计 **130/130 装通（100%）、118/130 实机渲染通过（90.8%）**；其余 12 款已明确归类边界。
- **长稳全量收官（`DEVICE_VERIFIED`）**：`UAT-36`（60 分钟 `pong_vrr=1`，`3586.22 s`、`skips=0, errors=0`、`8/8` PNG 全绿）与 `UAT-51`（120 分钟待机深睡，平均 `442.0 mW < 1 W`、最大切换 `0.1982 s < 0.3 s`、`8/8 TIMER_RTC` 零伪唤醒、`0/13` 红线）均已实机 `PASS`，`UAT-01..68` 共 68 项无人值守任务零遗留收官。

---

## 五、收官状态与剩余可选人工体验项

本轮 68 项无人值守任务与核心主力机路径已全部签收，新版 8 核在场候选包 `delivery-20261223-v71-v104-attended` 随时可供人工体验。仅剩非阻断的物理环境体验项，详情见 [docs/progress/HUMAN_CHECKLIST.md](progress/HUMAN_CHECKLIST.md)：
1. `IMX766` 主摄（`zizhan_cam_ife0=1`）白天自然光实拍对比。
2. 蓝牙耳机物理手工配对与音质听感（`PARK-05`）。
3. 室外开阔天空 `zizhan_gnss=2` 真实搜星（`PARK-03`）。
