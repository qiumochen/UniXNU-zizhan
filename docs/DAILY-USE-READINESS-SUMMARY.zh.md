# 日常主力机可用性总表（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

更新日期：2026-12-21（UTC+8）

**结论**：Phase 102 人工在场全功能终验已全部通过，核心日用路径达到主力机可用水平。剩余演进聚焦三件事：刷入新版图形栈复验 `Maps`（`DU-176`）、落地 M4 无冷静窗热切内核，以及继续扩展相机与应用兼容。

本文严格区分真机实测（`DEVICE_VERIFIED`）与纯主机验证（`HOST_VERIFIED`）。明细记录见：
- 单页实时台账：[docs/progress/STATUS.md](progress/STATUS.md)
- 待人工可选体验：[docs/progress/HUMAN_CHECKLIST.md](progress/HUMAN_CHECKLIST.md)
- 第三方应用明细：[docs/APP-COMPAT-MATRIX.zh.md](APP-COMPAT-MATRIX.zh.md)
- 图形栈取证与 34 槽重平衡：[docs/research/2026-12-21-du176-pongmetal-vectorkit-forensics.md](research/2026-12-21-du176-pongmetal-vectorkit-forensics.md)
- `NO_FASTBOOT` 硬件边界与 M4 方案：[docs/research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md](research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md)

---

## 一、12 大核心子系统可用性总表

| # | 子系统 | 当前状态 | 实机与主机核心证据 | 已知边界与下一步 |
| ---: | --- | --- | --- | --- |
| 1 | 冷启动与内存 | `DEVICE_VERIFIED` | `SpringBoard` 约 6 秒冷启；默认 9,983.94 MiB 受管内存，可选 Tier 2 为 10,207.94 MiB；支持 8 核满核运行。 | Tier 2 维持可选开启，默认保持保守余量。 |
| 2 | 折叠双屏与显示 | `DEVICE_VERIFIED` | 内屏默认稳态 120 Hz（可选 `pong_vrr=1`）；外屏合盖锁屏与电源键亮灭已人工签收（`OBS-01`）；外屏与内屏切换无黑屏。 | 原生外屏驱动默认关闭，保留一键回退开关。 |
| 3 | 旋转与控制中心 | `DEVICE_VERIFIED` | Phase 102 已人工签收：`OBS-15` 75 dps 拿起防误旋、四向旋转与平放自愈；`OBS-16` 跨方向下拉控制中心，模块即时显示。 | 方向锁与媒体页在全方向均通过人工复核。 |
| 4 | 深睡与温控 | `DEVICE_VERIFIED` | 熄屏深睡功耗低于 1 W；60 分钟长稳 12/12 全通，零看门狗超时、零异常唤醒，电源键唤醒即时亮屏。 | 持续保持无人测试温度上限保护。 |
| 5 | Wi-Fi 与远程控制 | `DEVICE_VERIFIED` | 由 `unique-chip-id` 派生固定本地管理 MAC（`02:03:7f` 前缀）；DHCP 约 2.5 秒上线，250 ms 内顶栏亮标；支持 `zctl.py` 远程重启。 | 依赖常规 WPA2/5 GHz 路由；无 AirDrop 硬件支持。 |
| 6 | 蓝牙子系统 | `DEVICE_VERIFIED` | 3 Mbps UART 与 IBS 退避常驻稳定，系统设置可正常扫描周边蓝牙设备，无异常崩溃。 | 蓝牙耳机物理配对与音质听感归可选人工项（`PARK-05`）。 |
| 7 | 传感器与定位 | `DEVICE_VERIFIED` | SLPI 7 传感器 40 Hz 稳定上报；陀螺仪接入 CoreMotion，自动亮度平滑防闪烁；室内 GNSS 协议链路已通。 | 室外开阔天空 GPS 搜星归可选人工项（`PARK-03`）。 |
| 8 | 相机与录像 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | 默认 `OV13B10` 秒开拍照、`Camera.app -> Photos.app` 缩略图跳转与双轨录像均已实机签收；`IMX766` C-PHY 锁流与 SoftISP v3 已完成主机验证。 | `zizhan_cam_ife0=1` 维持可选开启，待白天亮场画质复测。 |
| 9 | 影音与硬解 | `DEVICE_VERIFIED` | `VPU-05` 1080p H.264/HEVC 零拷贝硬解默认开启；`OBS-14` 原生 B 站四向正立立体声、`OBS-17` Safari 与多应用切换不断流均已签收。 | 超过 1080p 或 10-bit 自动回退软解；硬件编码因平台限制停放。 |
| 10 | 图形栈与原生应用 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | 1536 MiB GPU BO 池零降级；18 款原生应用可正常启动，相册编辑静音波次脚本已主机验真；`Maps` OOM 根因已定位并补齐 `0022/0023/0006` 与 34 槽重平衡。 | 待执行 `metal-refresh.sh` 刷新机内图形库后，真机复验 `Maps`（`DU-176`）。 |
| 11 | 第三方应用生态 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | 100 款侧载应用已实机装通，90 款首屏渲染通过；`sdk 27.1` `/usr/lib/swift` `LC_RPATH` 自动注入与 `kobi` 关闭 Impeller 回退已完成主机验证。 | 未脱壳加密包与越狱专用工具不兼容；两项新修补待下轮静音实测。 |
| 12 | 双启动与运维工具 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `boot_b` 8 核加固双启动菜单已签收（默认 10 秒进原厂 Android，原厂 `boot_a`/`recovery_b` 100% 未动）；M4 UFS ESP 双槽位确定性同步工具已主机验真。 | 开发阶段 `ABL Fastboot` 受双层硬件边界约束，正推进 M4 零冷静窗方案。 |

---

## 二、Phase 102 人工在场终验结论（`DEVICE_VERIFIED`）

**2026-12-20 晚间人工在场实测全部通过**，零阻断项。实测确认范围包括：
- 方向与手势：拿起不误旋、四向旋转准确、平放自愈（`OBS-15`）；跨方向下拉控制中心首屏、方向锁与媒体页正常（`OBS-16`）。
- 影音与触感：原生 B 站四向正立立体声播放（`OBS-14`）；Safari 视频与多应用切换不断声，双扬、听筒与 X 轴马达均正常（`OBS-17`）。
- 外屏与相机：合盖锁屏与电源键亮灭深睡唤醒正常（`OBS-01`）；原版相机实拍后点左下角缩略图可直跳相册。
- 网络与双启动：固定 `02:03:7f` 本地管理 Wi-Fi MAC 稳定复连、顶栏秒亮、局域网可远程重启；`boot_b` 双启动菜单 8 核稳定进入且默认 10 秒回原厂 Android。

---

## 三、USB、Fastboot 与 M4 双启动实况

开发运维与日常离电脑使用现分两套清晰路径：
- **双通道 USB 接入**：Mac 前置 USB-C 经 `tools/zizhan/mac/boot.sh` 或 `usb-attach.py --enter --pre-reset-dwc3` 受控切换，后置 USB-A 可作备用直连通道。
- **`NO_FASTBOOT` 双层硬件边界定案**：实证确认两项硬件限制：其一是 40 分钟内反复重启残留 PMIC Type-C 状态，其二是 Apple eUSB2 中继器在 `ABL Fastboot` 阶段的 `SET_ADDRESS` 枚举边界。脚本默认启用 `ZIZHAN_BOOT_NO_RETRY=1`，遇错立即落盘退出，不做盲重试。
- **离电脑双启动与 M4 工具链**：机内 `boot_b` 已落盘 8 核加固双启动菜单（`DEVICE_VERIFIED`），原厂 `boot_a` 与 `recovery_b` 保持原样。面向零冷静窗迭代的 M4 UFS ESP 双槽位确定性 FAT32 原地同步工具链（`zizhan-esp-stage.py`、`esp-sync.py`、`fastbootd-rescue.py`）已完成主机单测（`HOST_VERIFIED`）。

---

## 四、GPU、相机与应用生态最新进展

三块近期重点更新如下：
- **GPU 窗口与 `DU-176` 修复就绪（`HOST_VERIFIED`）**：内核侧已落地 1536 MiB GPU BO 池与 34 槽 3584 MiB 16 MiB 对齐窗口（`backboardd` 640 MiB、`WebKit.GPU` 512 MiB、`Maps` 384 MiB）。取证查明 `Maps` 3.92 秒吃满窗口源自机内 `PongMetalBridge.dylib` 与 `libvulkan_freedreno.dylib` 滞后于仓库补丁；仓库侧已补齐 `0022`（`<= 512 MiB` 客户端 slab 封顶 4 MiB）、`0023`（OOM 修剪重试）与 `0006`（延迟环排空），待实机刷新图形库后复验。
- **相机与相册测试基建（`DEVICE_VERIFIED` + `HOST_VERIFIED`）**：默认 `OV13B10` 路径秒开稳定；可选 `zizhan_cam_ife0=1` `IMX766` C-PHY 锁流与 SoftISP v3 已通过主机验证；新增 `Photos.app` 五步编辑静音波次脚本 `run-wave-photos-edit.py`（`HOST_VERIFIED`），待下轮静音波次实跑。
- **第三方应用生态（`DEVICE_VERIFIED` + `HOST_VERIFIED`）**：累计装通 100 款、首屏渲染通过 90 款；针对 `sdk 27.1` 应用缺 Swift 动态库路径及 `kobi` 触发 Impeller 断言，已完成 `/usr/lib/swift` `LC_RPATH` 自动注入与 `FLTEnableImpeller=false` 回退的主机验证，待下轮实机验证。

---

## 五、剩余可选人工体验项

所有核心主力机路径已签收，仅剩非阻断的物理环境体验项，详情见 [docs/progress/HUMAN_CHECKLIST.md](progress/HUMAN_CHECKLIST.md)：
1. `IMX766` 主摄（`zizhan_cam_ife0=1`）白天自然光实拍对比。
2. 蓝牙耳机物理手工配对与音质听感（`PARK-05`）。
3. 室外开阔天空 `zizhan_gnss=2` 真实搜星（`PARK-03`）。
