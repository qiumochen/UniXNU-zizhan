# 当前进度与接续入口

更新：2026-12-21（UTC+8）。本页只留当前有效状态，严格控在一页。

**一句话结论**：Phase 102（`v68` + `v102-64g`）已过 Carbon 交付门禁 #10 与人工在场全功能终验，核心日用零阻断；本轮完成 `DU-176` 图形栈取证与 `0022` `<= 512 MiB` 封顶、34 槽重平衡、M4 ESP 同步工具链及 `Photos.app` 编辑静音波次脚本，全部通过主机验证（`HOST_VERIFIED`），待下轮静音实机合验。

## 推进与门禁纪律

- 主线按用户可见功能验收，真机结果（`DEVICE_VERIFIED`）与主机结果（`HOST_VERIFIED`）严格分开。
- **Carbon 交付门禁为永久硬红线**：任何候选镜像在邀请人工在场前，必须先过独立 Carbon 全功能回归并全绿。
- 无人时段强制静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）与单次启动熔断（`ZIZHAN_BOOT_NO_RETRY=1`）。
- 本机私有路径、镜像哈希与现场进程记录保存在 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`，绝不入公仓。

## 当前基线（2026-12-21）

| 维度 | 证据级别 | 当前状态 |
| --- | --- | --- |
| Phase 102 日用基线 | `DEVICE_VERIFIED` | `OBS-15` 拿起防误旋与四向自愈、`OBS-16` 控制中心全模块显示、`OBS-14` B 站四向立体声、`OBS-17` 多应用不断流、`OBS-01` 外屏合盖深睡、`Camera -> Photos` 跳转全项签收。 |
| Wi-Fi 与远程控制 | `DEVICE_VERIFIED` | 由 `unique-chip-id` 派生固定本地管理 MAC（`02:03:7f` 前缀），开机 250 ms 内亮标，支持 `zctl.py wait-boot` 与局域网远程重启。 |
| 离电脑双启动与 USB | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `boot_b` 已落盘 8 核加固双启动菜单（默认 10 秒进原厂 Android，原厂 `boot_a`/`recovery_b` 未动）；`NO_FASTBOOT` 双层硬件边界已定案；M4 ESP 原地同步工具链已完成主机验证。 |
| GPU 与 `DU-176` | `HOST_VERIFIED` | 1536 MiB GPU BO 池 + 34 槽 3584 MiB 布局（`backboardd` 640 MiB、`WebKit.GPU` 512 MiB、`Maps` 384 MiB）；已查明机内图形库滞后根因，补齐 `0022` `<= 512 MiB` 4 MiB slab 封顶、`0023`/`0006` 与 6 项未答设备查询兜底。 |
| 相机、相册与应用生态 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | 默认 `OV13B10` 秒开已签收，三方应用装通 100 款、首屏渲染 90 款；可选 `IMX766` SoftISP v3、`sdk 27.1` `LC_RPATH` 注入、`kobi` Impeller 回退及 `run-wave-photos-edit.py` 均已主机验真。 |

## 里程碑与在办队列

| 项目 | 状态 | 验收要点 | 下一步动作 |
| --- | --- | --- | --- |
| M0–M3 日用与双启动 | `DONE` | Phase 102 人工全项终验通过，`boot_b` 8 核双启动菜单落盘可用。 | 维持稳定回退链，按阶段推进 M4。 |
| `DU-176` `Maps` 图形栈 | `HOST_VERIFIED` | `0022` `<= 512 MiB` 封顶、`0023`/`0006`、6 项前端兜底与 34 槽均过主机单测。 | 执行 `metal-refresh.sh` 刷新机内图形库并做静音实机复验。 |
| M4 UFS ESP 无冷静窗 | `HOST_VERIFIED` | `zizhan-esp-stage.py`、`esp-sync.py`、`fastbootd-rescue.py` 过离线单测。 | 结合在场窗口验证双槽位 FAT32 热切内核。 |
| `UAT-29` 相册编辑与三方修补 | `HOST_VERIFIED` | `run-wave-photos-edit.py`、Swift `LC_RPATH` 注入与 `kobi` 回退过主机单测。 | 纳入下轮静音波次实跑，核验 0/13 红线与零阻塞崩溃。 |

## 明确停放与不做边界

- **硬件与平台边界**：未脱壳加密 IPA（`cryptid=1`）、蜂窝网络、FairPlay DRM、iCloud/APNs、VPU 硬件编码（EL2 限制）保持停放。
- **默认关闭开关**：`zizhan_outer_native=0`（外屏原生实验）、`zizhan_cam_ife0=0`（`IMX766` 主摄实验）、`pong_vrr=0`（避免 L18 切频色偏），均保留运行时开启与一键回退。
- **可选人工体验**：`IMX766` 白天画质、蓝牙耳机配对（`PARK-05`）、室外 GPS 搜星（`PARK-03`），详见 [待人工清单](HUMAN_CHECKLIST.md)。

## 相关索引

- 可用性总表：[docs/DAILY-USE-READINESS-SUMMARY.zh.md](../DAILY-USE-READINESS-SUMMARY.zh.md)
- 应用兼容总表：[docs/APP-COMPAT-MATRIX.zh.md](../APP-COMPAT-MATRIX.zh.md)
- 图形栈取证：[docs/research/2026-12-21-du176-pongmetal-vectorkit-forensics.md](../research/2026-12-21-du176-pongmetal-vectorkit-forensics.md)
- `NO_FASTBOOT` 与 M4 方案：[docs/research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md](../research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md)
- 历史分日归档：[docs/progress/README.md](README.md)（含 [Phase 101 终审](2026-12-20-phase101-obs14-15-16-gate9b-pass.md)、[Phase 100C 证伪](2026-12-19-phase100c-v64-du176-maps384-falsification.md)）
