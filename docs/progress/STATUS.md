# 当前进度与接续入口

更新：2026-12-21（UTC+8）。本页只留当前有效状态，严格控在一页。

**一句话结论**：Phase 102（`v68` + `v102-64g`）已过 Carbon 交付门禁 #10 与人工终验；Phase 103（`v70` + `v103-64g`）首轮静音实机突破，`UAT-10` ESP 增量同步、`UAT-15` `LiveWindow`、`UAT-19` `backboardd 640 MiB` 与 `Maps` `108.4 s` 零 `SIGABRT` 全部升级为 `DEVICE_VERIFIED`，当前仅余 `Maps` 瓦片底图（`344/384 MiB` 单次纹理拒绝 -> 待测 `512 MiB`）与 Carbon 门禁 #11（前口 USB-C 触发 `NO_FASTBOOT` 零重试停机待重插后继续）。

## 推进与门禁纪律

- 主线按用户可见功能验收，真机结果（`DEVICE_VERIFIED`）与主机结果（`HOST_VERIFIED`）严格分开。
- **Carbon 交付门禁为永久硬红线**：任何候选镜像在邀请人工在场前，必须先过独立 Carbon 全功能回归并全绿。
- 无人时段强制静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）与单次启动熔断（`ZIZHAN_BOOT_NO_RETRY=1`）。
- 本机私有路径、镜像哈希与现场进程记录保存在 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`，绝不入公仓。

## 当前基线（2026-12-21）

| 维度 | 证据级别 | 当前状态 |
| --- | --- | --- |
| Phase 102 日用基线 | `DEVICE_VERIFIED` | `OBS-15` 拿起防误旋与四向自愈、`OBS-16` 控制中心全模块、`OBS-14` B 站立体声、`OBS-17` 多应用不断流、`OBS-01` 外屏深睡、`Camera -> Photos` 全项签收。 |
| Wi-Fi 与远程控制 | `DEVICE_VERIFIED` | 由 `unique-chip-id` 派生固定本地管理 MAC（`02:03:7f` 前缀），开机 250 ms 内亮标，支持 `zctl.py wait-boot` 与局域网远程重启。 |
| 双启动与 M4 ESP | `DEVICE_VERIFIED` | `boot_b` 已落盘 8 核双启动菜单；`UAT-10` / `UAT-11` 实机通过（`5.82 MiB` 无内核 RAM 壳 `0.437 s` 挂载裸 UFS `pinned-raw` `esp.img` 进 8 核 `v71`，`0/13` 红线）。 |
| GPU 与 `DU-176` | `DEVICE_VERIFIED`（驻留） | `v70` + `v103-64g` 10/10 门禁全绿（`0/12` 红线、BO 峰值 `998/1536 MiB`）；`LiveWindow`、`backboardd 640 MiB`（`594/607 MiB` 零拒）与 `Maps` `108.4 s` 零 `SIGABRT` 实机验真；中央瓦片待测 `512 MiB`。 |
| 相机、相册与生态 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `OV13B10` 秒开已签收，三方应用装通 100 款、首屏渲染 90 款；`IMX766` SoftISP v3、`LC_RPATH` 注入、`kobi` 回退及相册编辑波次已主机验真。 |

## 里程碑与在办队列

| 项目 | 状态 | 验收要点 | 下一步动作 |
| --- | --- | --- | --- |
| M0–M3 日用与双启动 | `DONE` | Phase 102 人工全项终验通过，`boot_b` 8 核双启动菜单落盘可用。 | 维持稳定回退链，按阶段推进 M4。 |
| `UAT-10` / `UAT-11` M4 ESP | `DEVICE_VERIFIED` | `pinned-raw` 单段连续 `esp.img`（`11fbb7e361a3…`）与 `5.82 MiB` 无内核 RAM 壳动态加载 8 核 `v71` 进桌面，`0/13` 红线、`0` 崩溃。 | 作为零重编壳体的高速切核基线保持就绪。 |
| `UAT-15` / `UAT-19` / `UAT-23` | `DEVICE_VERIFIED`（底图待续） | `LiveWindow`（`TRUE_LIVE_DEMAND`）、`backboardd 640 MiB` 零拒、`Maps` `108.4 s` 零 `SIGABRT` 实机通过；`v71` `Maps 512 MiB` 已主机验真。 | 门禁 #11 后实机启动 `v71-tier2` 验证瓦片底图出图。 |
| `UAT-67` Carbon 门禁 #11 | `IN_PROGRESS` | 前口 USB-C 重插复验已通过并清除遗留屏幕方向锁（`locked: 1 -> 0`），正在按 42m 冷静窗推进 `v71` + `v103-64g` 三波次独立回归。 | 完成三波次回归与 Carbon 逐帧 PNG 目视终审。 |
| `UAT-26..59` 扩展静音波次 | `HOST_VERIFIED` | 相册编辑、控制中心 30 轮、音频/Safari、相机四向/录像、多任务/PiP/键盘/25 轮合盖、VPU/蓝牙/温控及批量侧载全套脚本过单测。 | 门禁 #11 后按序纳入静音实机波次核验。 |

## 明确停放与不做边界

- **硬件与平台边界**：未脱壳加密 IPA（`cryptid=1`）、蜂窝网络、FairPlay DRM、iCloud/APNs、VPU 硬件编码（EL2 限制）保持停放。
- **默认关闭开关**：`zizhan_outer_native=0`（外屏原生）、`zizhan_cam_ife0=0`（`IMX766` 主摄）、`pong_vrr=0`（防 L18 切频色偏），均保留运行时开启与一键回退。
- **可选人工体验**：`IMX766` 白天画质、蓝牙耳机配对（`PARK-05`）、室外 GPS 搜星（`PARK-03`），详见 [待人工清单](HUMAN_CHECKLIST.md)。

## 相关索引

- 可用性总表：[docs/DAILY-USE-READINESS-SUMMARY.zh.md](../DAILY-USE-READINESS-SUMMARY.zh.md)
- 应用兼容总表：[docs/APP-COMPAT-MATRIX.zh.md](../APP-COMPAT-MATRIX.zh.md)
- Phase 103 首轮突破：[docs/progress/2026-12-21-phase103-v70-livewindow-maps-residency.md](2026-12-21-phase103-v70-livewindow-maps-residency.md)
- 图形栈取证与 M4 方案：[DU-176 取证](../research/2026-12-21-du176-pongmetal-vectorkit-forensics.md) · [`NO_FASTBOOT` 与 M4](../research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md)
- 历史分日归档：[docs/progress/README.md](README.md)（含 [Phase 101 终审](2026-12-20-phase101-obs14-15-16-gate9b-pass.md)、[Phase 100C 证伪](2026-12-19-phase100c-v64-du176-maps384-falsification.md)）
