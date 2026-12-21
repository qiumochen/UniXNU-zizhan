# 当前进度与接续入口

更新：2026-12-22（UTC+8）。本页只留当前有效状态，严格控在一页。

**一句话结论**：Phase 103B 实机打通 `UAT-11`（`5.82 MiB` 无内核 RAM 壳 `0.437 s` 挂载裸 UFS 连续段 `esp.img` 引导 8 核 `v71`）并通过 Carbon 门禁 #11 波次 1 `OBS-15/16`（`14/14` + `15/15` PNG 目视全绿）；`UAT-01..68` 全部 41 项纯主机任务与剩余静音波次执行器及 8 套 `v71` 静音镜像已 100% 离线就绪，波次 2 因第 4 轮连续热切触发 `NO_FASTBOOT` 零重试安全停放待重插。

## 推进与门禁纪律

- 主线按用户可见功能验收，真机结果（`DEVICE_VERIFIED`）与主机结果（`HOST_VERIFIED`）严格分开。
- **Carbon 交付门禁为永久硬红线**：任何候选镜像在邀请人工在场前，必须先过独立 Carbon 全功能回归并全绿。
- 无人时段强制静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）与单次启动熔断（`ZIZHAN_BOOT_NO_RETRY=1`）。
- 本机私有路径、镜像哈希与现场进程记录保存在 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`，绝不入公仓。

## 当前基线（2026-12-22）

| 维度 | 证据级别 | 当前状态 |
| --- | --- | --- |
| Phase 102 日用基线 | `DEVICE_VERIFIED` | `OBS-15` 拿起防误旋与四向自愈、`OBS-16` 控制中心全模块、`OBS-14` B 站立体声、`OBS-17` 多应用不断流、`OBS-01` 外屏深睡、`Camera -> Photos` 全项签收。 |
| Wi-Fi 与远程控制 | `DEVICE_VERIFIED` | 由 `unique-chip-id` 派生固定本地管理 MAC（`02:03:7f` 前缀），开机 250 ms 内亮标，支持 `zctl.py wait-boot` 与局域网远程重启。 |
| 双启动与 M4 ESP | `DEVICE_VERIFIED` | `boot_b` 已落盘 8 核双启动菜单；`UAT-10` / `UAT-11` 实机通过（`5.82 MiB` 无内核壳 `0.437 s` 挂载裸 UFS `pinned-raw` `esp.img` 进 8 核 `v71`，`0/13` 红线）。 |
| GPU 与 `DU-176` | `DEVICE_VERIFIED`（驻留） | `v70` + `v103-64g` 10/10 门禁全绿（BO 峰值 `998/1536 MiB`）；`LiveWindow`、`backboardd 640 MiB` 零拒与 `Maps` `108.4 s` 零 `SIGABRT` 实机验真；`v71` `Maps 512 MiB` 待点亮。 |
| 相机、相册与生态 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `OV13B10` 秒开已签收，三方应用装通 100 款、首屏渲染 90 款；`IMX766` SoftISP v3、`LC_RPATH` 注入、`kobi` 回退与全部扩展静音波次已主机验真。 |

## 里程碑与在办队列

| 项目 | 状态 | 验收要点 | 下一步动作 |
| --- | --- | --- | --- |
| M0–M3 日用与双启动 | `DONE` | Phase 102 人工全项终验通过，`boot_b` 8 核双启动菜单落盘可用。 | 维持稳定回退链，按阶段推进 M4。 |
| `UAT-10` / `UAT-11` M4 ESP | `DEVICE_VERIFIED` | 单段连续 `pinned-raw` `esp.img`（`11fbb7e361a3…`）与 `5.82 MiB` 无内核壳动态加载 8 核 `v71` 进桌面，`0/13` 红线、`0` 崩溃。 | 保持就绪；重插后可配合 `UAT-12` 验证 Type-C CC 软翻转。 |
| `UAT-15` / `UAT-19` / `UAT-23` | `DEVICE_VERIFIED`（底图待续） | `LiveWindow`、`backboardd 640 MiB` 零拒、`Maps` `108.4 s` 零 `SIGABRT` 实机通过；`v71` `Maps 512 MiB` 静音包已编好。 | 门禁 #11 后实机启动 `v71-tier2` 验证瓦片底图出图。 |
| `UAT-67` Carbon 门禁 #11 | `BLOCKED`（波次 1 `PASS`） | 波次 1 `OBS-15/16` `14/14` + `15/15` PNG 目视全绿；波次 2 因第 4 轮热切 `NO_FASTBOOT` 零重试安全停放原厂 Android。 | 待前口 USB-C 拔插一次后继续波次 2 与波次 3，全绿后封装 `UAT-68`。 |
| `UAT-12` / `UAT-26..59` 静音波次 | `HOST_VERIFIED` | 全套 12 个静音波次执行器（含 `UAT-12` CC 软翻转与 `UAT-36/51` 60m VRR/120m 待机）及 8 套 `v71` 静音包全部就绪。 | 门禁 #11 后按序纳入静音实机波次核验。 |

## 明确停放与不做边界

- **硬件与平台边界**：未脱壳加密 IPA（`cryptid=1`）、蜂窝网络、FairPlay DRM、iCloud/APNs、VPU 硬件编码（EL2 限制）保持停放。
- **默认关闭开关**：`zizhan_outer_native=0`（外屏原生）、`zizhan_cam_ife0=0`（`IMX766` 主摄）、`pong_vrr=0`（防 L18 切频色偏），均保留运行时开启与一键回退。
- **可选人工体验**：`IMX766` 白天画质、蓝牙耳机配对（`PARK-05`）、室外 GPS 搜星（`PARK-03`），详见 [待人工清单](HUMAN_CHECKLIST.md)。

## 相关索引

- 可用性总表：[docs/DAILY-USE-READINESS-SUMMARY.zh.md](../DAILY-USE-READINESS-SUMMARY.zh.md)
- 应用兼容总表：[docs/APP-COMPAT-MATRIX.zh.md](../APP-COMPAT-MATRIX.zh.md)
- Phase 103 进展：[Phase 103B `UAT-11` 与门禁 #11 波次 1](2026-12-22-phase103b-uat11-m4-and-gate11-wave1.md) · [Phase 103 首轮突破](2026-12-21-phase103-v70-livewindow-maps-residency.md)
- 图形栈取证与 M4 方案：[DU-176 取证](../research/2026-12-21-du176-pongmetal-vectorkit-forensics.md) · [`NO_FASTBOOT` 与 M4](../research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md)
- 历史分日归档：[docs/progress/README.md](README.md)（含 [Phase 101 终审](2026-12-20-phase101-obs14-15-16-gate9b-pass.md)、[Phase 100C 证伪](2026-12-19-phase100c-v64-du176-maps384-falsification.md)）
