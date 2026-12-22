# 日常主力机可用性总表（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

更新日期：2026-12-22（UTC+8）

**结论**：核心日用路径已通过 Phase 102 人工终验与门禁 #11（`v71` + `v103-64g`），达到主力机可用水平。Phase 105 进一步实机落盘 M4 `boot_b` 零冷静窗通道，并在 `v104-64g` 上完成 `Maps` 零 `DeviceLost` 驻留、`IMX766 3/3 LOCKED` 与 `SameBoy` 实机渲染（**91/100**）。

本文严格区分真机实测（`DEVICE_VERIFIED`）与纯主机验证（`HOST_VERIFIED`）。明细记录见：
- 单页实时台账：[docs/progress/STATUS.md](progress/STATUS.md)
- Phase 105 进展记录：[docs/progress/2026-12-22-phase105-m4-zero-cooldown-bootb-and-v104-waves.md](progress/2026-12-22-phase105-m4-zero-cooldown-bootb-and-v104-waves.md)
- 待人工可选体验：[docs/progress/HUMAN_CHECKLIST.md](progress/HUMAN_CHECKLIST.md)
- 第三方应用明细：[docs/APP-COMPAT-MATRIX.zh.md](APP-COMPAT-MATRIX.zh.md)
- 图形栈取证与 M4 方案：[DU-176 取证](research/2026-12-21-du176-pongmetal-vectorkit-forensics.md) · [`NO_FASTBOOT` 与 M4](research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md)

---

## 一、12 大核心子系统可用性总表

| # | 子系统 | 当前状态 | 实机与主机核心证据 | 已知边界与下一步 |
| ---: | --- | --- | --- | --- |
| 1 | 冷启动与内存 | `DEVICE_VERIFIED` | `SpringBoard` 约 6 秒冷启；默认 9,983.94 MiB 受管内存，Tier 2 实测 10,295 MiB；8 核满核运行。 | Tier 2 维持可选开启，默认保留保守余量。 |
| 2 | 折叠双屏与显示 | `DEVICE_VERIFIED` | 内屏稳态 120 Hz（可选 `pong_vrr=1`）；外屏合盖锁屏与电源键亮灭已人工签收（`OBS-01`）；切换无黑屏。 | 原生外屏驱动默认关闭，保留一键回退开关。 |
| 3 | 旋转与控制中心 | `DEVICE_VERIFIED` | `OBS-15` 防误旋、四向旋转与平放自愈，`OBS-16` 跨方向下拉首屏与方向锁均已人工签收并过门禁 #11。 | `UAT-32` 30 轮控制中心压力脚本已校准，待复跑。 |
| 4 | 深睡与温控 | `DEVICE_VERIFIED` | 熄屏深睡功耗低于 1 W；60 分钟长稳 12/12 全通，电源键即时亮屏；`standby120` 补齐 `zizhan_sleep_wake_s=900`。 | 保持无人测试温度上限保护，待跑 120 分钟待机波次。 |
| 5 | Wi-Fi 与远程控制 | `DEVICE_VERIFIED` | 固定 `02:03:7f` 本地 MAC、250 ms 亮标；`UAT-48` 10 轮唤醒复网 `p50=323.5 ms`、`max=765.8 ms`；支持 `zctl` 软重启。 | 依赖常规 WPA2/5 GHz 路由；无 AirDrop 硬件支持。 |
| 6 | 蓝牙子系统 | `DEVICE_VERIFIED` | 3 Mbps UART 与 IBS 退避常驻稳定，系统设置可正常扫描周边蓝牙设备，无异常崩溃。 | 蓝牙耳机物理配对与音质听感归可选人工项（`PARK-05`）。 |
| 7 | 传感器与定位 | `DEVICE_VERIFIED` | SLPI 7 传感器 40 Hz 稳定上报；陀螺仪接入 CoreMotion，自动亮度平滑；室内 GNSS 协议链路已通。 | 室外开阔天空 GPS 搜星归可选人工项（`PARK-03`）。 |
| 8 | 相机与录像 | `DEVICE_VERIFIED` | 默认 `OV13B10` 拍照、跳相册与双轨录像已签收；`UAT-24` `IMX766 C-PHY LOCKED 3/3` 且实拍入库相册。 | `zizhan_cam_ife0=1` 维持可选开启，待白天自然光画质对比。 |
| 9 | 影音与硬解 | `DEVICE_VERIFIED` | `VPU-05` 1080p 硬解默认开启；`OBS-14`/`17` 音画已签收；`UAT-40` 30 轮静音音频抢占 `startio_healthy`。 | 超过 1080p 或 10-bit 自动回退软解；硬件编码停放。 |
| 10 | 图形栈与原生应用 | `DEVICE_VERIFIED` | `v104-64g` 合入 Mesa `0007`；`UAT-23` 15 应用加 5 轮复访 `Maps 376/512 MiB` 零 `DeviceLost`，BO 峰值 `1053/1536`。 | `Maps` 中央矢量瓦片仍深灰底，满 3 假设诚实停放；`UAT-29` 待复跑。 |
| 11 | 第三方应用生态 | `DEVICE_VERIFIED` | 100 款侧载全数装通，**91 款**首屏渲染通过；`SameBoy` 自动注入 `LC_RPATH` 后实机过检。 | 未脱壳加密包、越狱专用工具及 Flutter 3.29+/Impeller（含 `kobi`）停放。 |
| 12 | 双启动与运维工具 | `DEVICE_VERIFIED` | M4 动态 ESP `boot_b` 三阶段落盘验收全通（`zero_abl_fastboot=true`），原厂 `boot_a`/`recovery_b` 字节未变。 | 迭代已免除 42 分钟 ABL 冷静窗；`v104-64g` 待过门禁 #12 再封新版在场包。 |

---

## 二、人工终验与门禁 #11 基线（`DEVICE_VERIFIED`）

**Phase 102 人工在场终验与 Phase 104 Carbon 门禁 #11（`v71` + `v103-64g`）均已全绿通过**，零阻断项：
- 方向与手势：拿起不误旋、四向旋转准确、平放自愈（`OBS-15`）；跨方向下拉控制中心首屏、方向锁与媒体页正常（`OBS-16`）。
- 影音与触感：原生 B 站四向正立立体声播放（`OBS-14`）；Safari 视频与多应用切换不断声，双扬、听筒与马达正常（`OBS-17`）。
- 外屏与相机：合盖锁屏与电源键深睡唤醒正常（`OBS-01`）；默认 `OV13B10` 实拍直跳相册，可选 `IMX766` 主摄锁流 `3/3` 入库相册（`UAT-24`）。
- 现有在场包：`delivery-20261222-v71-v103-attended` 已通过门禁 #11 并离线就绪，供按需人工体验。

---

## 三、M4 零冷静窗双启动实况（`DEVICE_VERIFIED`）

开发迭代与日常离电脑双启动现已统一到 M4 `boot_b` 方案：
- **三阶段实机落盘通过**：Stage 1 内存演练（`189.7 s`）确认 `ZIZ1SHOT` 跳前清零回读全零；Stage 2 用户态 `fastbootd` 仅刷 `boot_b`（`5.28 s`，192 MiB 回读 `aafb90d700ed…`），原厂 `boot_a` 与 `recovery_b` 分毫不差；Stage 3 三步免冷静窗验收全绿。
- **彻底告别 42 分钟冷静窗**：`esp-oneshot` 在 `76.7 s` 内直进 8 核静音 `v71`（`0` 红线），`zctl reboot android` 在 `74.1 s` 内软重启回原厂 Android 且标记保持全零。随后已连续完成 6 轮 0 秒等待、0 次进 `ABL Fastboot` 的实机波次。
- **安全回退保留**：默认开机 10 秒进原厂 Android；`ABL Fastboot` 仅保留作极端应急路径，且默认保持 `ZIZHAN_BOOT_NO_RETRY=1`。

---

## 四、`v104-64g` 图形栈、休眠复网与生态最新进展

Phase 105 在 `v71` + `v104-64g`（`os_sha256=b6db1a645d46…`）上取得三项实机推进：
- **图形栈零 `DeviceLost`（`DEVICE_VERIFIED`）**：机内已刷新 Mesa `0007` 4K 版 `libvulkan_freedreno.dylib`（`264c1e5d4fb6…`）。`UAT-23` 跑完 15 应用轮巡加 5 轮复访，**10/10 全绿**，`Maps` 在 `512 MiB` 槽位 `live_peak=376 MiB`、`refused=0`、`OOM=0`、`DeviceLost=0`，全局 BO 池 `1053/1536 MiB`（`fell_back=0`）。中央矢量街道瓦片仍呈深灰底，已满 3 轮假设诚实停放。
- **休眠复网与日常压力子项（`DEVICE_VERIFIED`）**：`UAT-48` 10 轮休眠唤醒复网全部低于 `766 ms`（`p50=323.5 ms`）。同批还确认 `UAT-40` 30 轮静音音频 `startio_healthy`、`UAT-42` Safari 12 标签页零崩溃与 `UAT-46` 16 MiB `111 ms` 落盘通过。
- **第三方生态升至 91/100（`DEVICE_VERIFIED`）**：`SameBoy` 经 `/usr/lib/swift` `LC_RPATH` 自动注入后直装冷启并点开菜单（`mean_abs_diff=58.05`，`0` 崩溃），渲染通过数升至 `91/100`。`kobi` 关闭 Impeller 后越过 Metal 初始化运行 `3.58 s` 触发 Flutter `SIGABRT`，诚实维持引擎边界。
- **待复跑与门禁 #12（`HOST_VERIFIED`）**：`UAT-29`/`32`/`26`/`27` 脚本已校准，`standby120` 镜像已补齐 `zizhan_sleep_wake_s=900`，待回原厂 Android 后零冷静窗复跑，并推进 `v104-64g` Carbon 门禁 #12。

---

## 五、剩余可选人工体验项

核心主力机路径已全部签收，仅剩非阻断的物理环境体验项，详情见 [docs/progress/HUMAN_CHECKLIST.md](progress/HUMAN_CHECKLIST.md)：
1. `IMX766` 主摄（`zizhan_cam_ife0=1`）白天自然光实拍对比。
2. 蓝牙耳机物理手工配对与音质听感（`PARK-05`）。
3. 室外开阔天空 `zizhan_gnss=2` 真实搜星（`PARK-03`）。
