# 当前进度与接续入口

更新：2026-12-23（UTC+8）。本页只留当前有效状态，严格控在一页。

**一句话结论**：`v71` + `v104-64g`（Mesa `0007`、130 款应用）已通过独立 Carbon 交付门禁 #12（`DELIVERY_GATE_PASS`），新版 8 核在场候选包 `delivery-20261223-v71-v104-attended` 已离线就绪；第三方应用达 130/130 装通、118/130（90.8%）实机渲染通过，含 `UAT-36`（60m VRR）与 `UAT-51`（120m 待机 `442.0 mW`）在内的 `UAT-01..68` 共 68 项无人值守任务已全量收官，当前无待跑无人静音波次。

## 推进与门禁纪律

- 主线按用户可见功能验收，真机结果（`DEVICE_VERIFIED`）与主机结果（`HOST_VERIFIED`）严格分开。
- **Carbon 交付门禁为永久硬红线**：任何候选镜像在邀请人工在场前，必须先过独立 Carbon 全功能回归并全绿。
- 无人时段强制静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）与单次启动熔断（`ZIZHAN_BOOT_NO_RETRY=1`）。
- 本机私有路径、镜像哈希与现场进程记录保存在 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`，绝不入公仓。

## 当前基线（2026-12-23）

| 维度 | 证据级别 | 当前状态 |
| --- | --- | --- |
| 门禁 #12 与在场包 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `v71` + `v104-64g` 过门禁 #12（`96/96` R2 + `15/15` R1 PNG 全绿）；`delivery-20261223-v71-v104-attended`（`8cafe8f5fb29…`）离线就绪，`rc=2` 防误启通过。 |
| M4 零冷静窗 `boot_b` | `DEVICE_VERIFIED` | 三阶段落盘与门禁 #12 全程 `esp-boot` 验证通过（`0` 次进 `ABL Fastboot`），原厂 `boot_a`/`recovery_b` 未动。 |
| GPU 与图形栈 | `DEVICE_VERIFIED` | Mesa `0007`（`v104-64g`）`UAT-23` 10/10 零 `DeviceLost`、`UAT-29` 相册编辑全通、`UAT-32` 控制中心 `30/30` 通过。 |
| 相机、音视频与折合 | `DEVICE_VERIFIED` | `IMX766 3/3 LOCKED` 入库 `Photos 129->130`；`UAT-26/27` 四向 EXIF 与 3 分钟录像、`UAT-37` O-2、`UAT-38` 25 次折合、`UAT-30/41` 均通。 |
| 第三方应用生态 | `DEVICE_VERIFIED` | `UAT-56`/`UAT-60` 扩充至 **130/130 装通（100%）、118/130 实机渲染通过（90.8%）**；`ZizhanInstaller v2` 实显 `已装 130 个`。 |

## 里程碑与在办队列

| 项目 | 状态 | 验收要点 | 下一步动作 |
| --- | --- | --- | --- |
| 门禁 #12 与 `UAT-68`（`v104`） | `DELIVERY_GATE_PASS` | 3 波静音机审与 `111/111` PNG 全绿；`delivery-20261223-v71-v104-attended` 防误启 `rc=2`。 | 按需供人工在场体验；保留 `v103` 包作回退。 |
| 第三方应用扩表（`UAT-56`/`60`） | `DONE` | 第 21–26 批 30 款开源应用全装通（`27/30` 零崩溃），全量 `118/130` 渲染通过。 | 维持 `APP-COMPAT-MATRIX.zh.md` 诚实定界。 |
| 零冷静窗功能波次（`UAT-26..59`） | `DONE` | `UAT-26/27/29/30/32/37/38/41/42/46` 全通；`UAT-50/52/59` 与 `UAT-33/34/35/57` 已录边界。 | 归档至 Phase 106 公开文档，无需重复复跑。 |
| 长稳波次 `UAT-36`（60m VRR） | `DONE` | `3586.22 s`（`12/12` 轮、`to60=4/to120=2`、`skips=0`、`8/8` PNG 全绿），`123.24 s` 零 ABL 返程。 | 保持默认 `pong_vrr=0`，后续建议 `>=35%` 亮度启用。 |
| 长稳波次 `UAT-51`（120m 待机） | `DONE` | `8/8` 窗纯深睡 `7200.016 s`，均值 `442.0 mW`、切换 `0.1982 s`、`8/8 TIMER_RTC`，`0/13` 红线。 | `UAT-01..68` 68 项全量收官，无待跑无人静音波次。 |

## 明确停放与不做边界

- **硬件与平台边界**：未脱壳加密 IPA（`cryptid=1`）、蜂窝网络、FairPlay DRM、iCloud/APNs、VPU 硬件编码（EL2 限制）、无 JIT 模拟器与 Flutter 3.29+/Impeller 保持停放。
- **默认关闭开关**：`zizhan_outer_native=0`（外屏原生）、`zizhan_cam_ife0=0`（`IMX766` 主摄）、`pong_vrr=0`（防 L18 切频色偏），均保留运行时开启与回退。
- **已停放调优项与可选体验**：`Maps` 矢量瓦片深灰底满 3 假设停放；`IMX766` 白天画质、蓝牙耳机（`PARK-05`）、室外 GPS（`PARK-03`）见 [待人工清单](HUMAN_CHECKLIST.md)。

## 相关索引

- 总表：[可用性总表](../DAILY-USE-READINESS-SUMMARY.zh.md) · [应用兼容总表](../APP-COMPAT-MATRIX.zh.md)
- 近期进展：[Phase 106 门禁 #12 与 130 应用](2026-12-23-phase106-gate12-pass-130apps-and-wave-completion.md) · [Phase 105 M4 与 `v104`](2026-12-22-phase105-m4-zero-cooldown-bootb-and-v104-waves.md) · [Phase 104 门禁 #11](2026-12-22-phase104-gate11-pass-and-v71-v103-candidate.md)
- 专题研究：[DU-176 取证](../research/2026-12-21-du176-pongmetal-vectorkit-forensics.md) · [`NO_FASTBOOT` 与 M4](../research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md) · [历史归档](README.md)
