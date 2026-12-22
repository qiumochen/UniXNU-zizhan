# 当前进度与接续入口

更新：2026-12-22（UTC+8）。本页只留当前有效状态，严格控在一页。

**一句话结论**：`v71` + `v103-64g` 已通过独立 Carbon 门禁 #11（`UAT-67` `DELIVERY_GATE_PASS`，三波次机器全绿 + `100/100` PNG 目视通过）与 `UAT-24`（`IMX766 3/3 LOCKED` `DEVICE_VERIFIED`），`UAT-68` 候选包 `delivery-20261222-v71-v103-attended` 已离线就绪；`UAT-12` 与单次 `NO_FASTBOOT` 自救已实机验证，M4 免冷静窗 `esp-oneshot` 双启镜像已离线备妥。

## 推进与门禁纪律

- 主线按用户可见功能验收，真机结果（`DEVICE_VERIFIED`）与主机结果（`HOST_VERIFIED`）严格分开。
- **Carbon 交付门禁为永久硬红线**：任何候选镜像在邀请人工在场前，必须先过独立 Carbon 全功能回归并全绿。
- 无人时段强制静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）与单次启动熔断（`ZIZHAN_BOOT_NO_RETRY=1`）。
- 本机私有路径、镜像哈希与现场进程记录保存在 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`，绝不入公仓。

## 当前基线（2026-12-22）

| 维度 | 证据级别 | 当前状态 |
| --- | --- | --- |
| Phase 104 门禁基线 | `DEVICE_VERIFIED` | `v71` + `v103-64g` 独立 Carbon 门禁 #11 `DELIVERY_GATE_PASS`（三波次 `MACHINE_PASS` + `100/100` PNG 目视全绿，`0/13` 红线、`0` 阻塞崩溃）。 |
| Wi-Fi、远程与自救 | `DEVICE_VERIFIED` | `02:03:7f` 固定 MAC、250 ms 亮标、`zctl.py wait-boot` 与无线重启已签收；`no-fastboot-self-heal.py` 与 `UAT-12`（ADSP 独占 CC，软重置 `delta=0`）已实机验证。 |
| 双启动与 M4 ESP | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `boot_b` 已落盘 8 核双启动菜单；`UAT-10` / `UAT-11` 实机通过；免冷静窗 M4 `esp-oneshot`（`esp.img +4096` 跳前清零 + `AndroidHandoff`）已离线备妥（`43/43` 单测通过）。 |
| GPU 与 `DU-176` | `DEVICE_VERIFIED`（底图待续） | 32 槽 `v71` 门禁波次 2/3 BO 峰值 `757–780/1536 MiB`（`fell_back=0`）、`backboardd 568/640`、`WebKit 229/512`、`Photos 221/256` 零拒；`v71` `Maps 512 MiB` 瓦片底图待测。 |
| 相机、相册与生态 | `DEVICE_VERIFIED` | `OV13B10` 已签收；`UAT-24` `IMX766 C-PHY LOCKED` `3/3`（零 SMMU fault、实拍入库 `Photos 107 -> 108`）实机验真；`18/18` 应用与 `IPA 安装器 v2`（`102` 包已装 `100`）通过。 |

## 里程碑与在办队列

| 项目 | 状态 | 验收要点 | 下一步动作 |
| --- | --- | --- | --- |
| M0–M3 日用与双启动 | `DONE` | Phase 102 人工全项终验通过，`boot_b` 8 核双启动菜单落盘可用。 | 维持稳定回退链，按阶段推进 M4 与扩展回归。 |
| `UAT-10`–`12` 与 M4 免冷静窗 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `UAT-10`/`11` 裸 UFS 动态引导与 `UAT-12` CC 软探测已实机验真；`esp-boot.py` 与 `m3-handoff-menu` `esp-oneshot` `192 MiB` 镜像已离线就绪。 | 待人工在场经 0 秒冷静窗 `fastbootd` 授权刷入 `boot_b`，彻底免除 42 分钟冷静窗。 |
| `UAT-67` / `UAT-24` 门禁 #11 | `DELIVERY_GATE_PASS` | 三波次机器全绿（`blocking=0`）+ `100/100` PNG Carbon 目视通过；波次 3 `IMX766 3/3 LOCKED`（`UAT-24` `DEVICE_VERIFIED`）。 | 已结项；新候选包交 `UAT-68` 按需在场体验。 |
| `UAT-68` 在场有声候选包 | `HOST_VERIFIED`（离线就绪） | `delivery-20261222-v71-v103-attended`（`f8344dfa2ffc…`，`kernel.macho 751be56bb70a…`）防误启 `rc=2` 且审计 `unauthorized=[]`。 | 严禁无人值守引导；按需供人工在场体验，见 [待人工清单](HUMAN_CHECKLIST.md)。 |
| `UAT-23` / `UAT-26..59` | `HOST_VERIFIED`（静音波次待跑） | `v71` `Maps 512 MiB` 静音包与 11 套剩余静音波次执行器均已离线就绪。 | 自救冷静窗到期后执行 `UAT-23` `Maps 512 MiB` 有界单次重试，再序跑 `UAT-26..59`。 |

## 明确停放与不做边界

- **硬件与平台边界**：未脱壳加密 IPA（`cryptid=1`）、蜂窝网络、FairPlay DRM、iCloud/APNs、VPU 硬件编码（EL2 限制）保持停放。
- **默认关闭开关**：`zizhan_outer_native=0`（外屏原生）、`zizhan_cam_ife0=0`（`IMX766` 主摄）、`pong_vrr=0`（防 L18 切频色偏），均保留运行时开启与一键回退。
- **可选人工体验**：`IMX766` 白天画质、蓝牙耳机配对（`PARK-05`）、室外 GPS 搜星（`PARK-03`），详见 [待人工清单](HUMAN_CHECKLIST.md)。

## 相关索引

- 可用性总表：[docs/DAILY-USE-READINESS-SUMMARY.zh.md](../DAILY-USE-READINESS-SUMMARY.zh.md)
- 应用兼容总表：[docs/APP-COMPAT-MATRIX.zh.md](../APP-COMPAT-MATRIX.zh.md)
- Phase 104 / 103 进展：[Phase 104 门禁 #11 全绿与 `UAT-68` 候选包](2026-12-22-phase104-gate11-pass-and-v71-v103-candidate.md) · [Phase 103B `UAT-11` 与波次 1](2026-12-22-phase103b-uat11-m4-and-gate11-wave1.md) · [Phase 103 首轮突破](2026-12-21-phase103-v70-livewindow-maps-residency.md)
- 图形栈取证与 M4 方案：[DU-176 取证](../research/2026-12-21-du176-pongmetal-vectorkit-forensics.md) · [`NO_FASTBOOT` 与 M4](../research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md)
- 历史分日归档：[docs/progress/README.md](README.md)（含 [Phase 101 终审](2026-12-20-phase101-obs14-15-16-gate9b-pass.md)、[Phase 100C 证伪](2026-12-19-phase100c-v64-du176-maps384-falsification.md)）
