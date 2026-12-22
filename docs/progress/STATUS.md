# 当前进度与接续入口

更新：2026-12-22（UTC+8）。本页只留当前有效状态，严格控在一页。

**一句话结论**：M4 `boot_b` 零冷静窗方案已实机落地（`zero_abl_fastboot=true`），机内已切至 `v71` + `v104-64g`（Mesa `0007`）；连续 6 轮零冷静窗实测中，`UAT-23` 10/10 零 `DeviceLost`、`UAT-48` 10 轮复网全通、`SameBoy` 实机通过使兼容表升至 **91/100**；门禁 #11 已签收的 `delivery-20261222-v71-v103-attended` 保持可用，`v104-64g` 待门禁 #12 通过后再封新版在场包。

## 推进与门禁纪律

- 主线按用户可见功能验收，真机结果（`DEVICE_VERIFIED`）与主机结果（`HOST_VERIFIED`）严格分开。
- **Carbon 交付门禁为永久硬红线**：任何候选镜像在邀请人工在场前，必须先过独立 Carbon 全功能回归并全绿。
- 无人时段强制静音（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）与单次启动熔断（`ZIZHAN_BOOT_NO_RETRY=1`）。
- 本机私有路径、镜像哈希与现场进程记录保存在 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`，绝不入公仓。

## 当前基线（2026-12-22）

| 维度 | 证据级别 | 当前状态 |
| --- | --- | --- |
| M4 零冷静窗 `boot_b` | `DEVICE_VERIFIED` | `rehearse-ram`、`fastbootd` 刷写（回读 `aafb90d700ed…`）与三步验收全通，原厂 `boot_a`/`recovery_b` 未动。 |
| 门禁基线与在场包 | `DEVICE_VERIFIED` + `HOST_VERIFIED` | `v71` + `v103-64g` 过 Carbon 门禁 #11（`100/100` PNG）；`delivery-20261222-v71-v103-attended` 就绪，`v104-64g` 待门禁 #12。 |
| GPU 与 `v104-64g` | `DEVICE_VERIFIED` | Mesa `0007` 激活（`os_sha256=b6db1a645d46…`）；`UAT-23` 10/10 零 `DeviceLost`（`Maps 376/512 MiB`、BO `1053/1536`）；瓦片深灰底满 3 假设停放。 |
| 网络、音频与存储 | `DEVICE_VERIFIED` | `UAT-48` 10 轮唤醒复网 `p50=323.5 ms`、`max=765.8 ms`；`UAT-40` 30 轮音频、`UAT-42` Safari 12 页、`UAT-46` 16 MiB 落盘子项均通。 |
| 相机与应用生态 | `DEVICE_VERIFIED` | `OV13B10` 签收，`IMX766 3/3 LOCKED`（`UAT-24`）验真；`SameBoy` 通过使第三方渲染达 `91/100`（装通 `100/100`）；`kobi` 维持引擎边界。 |

## 里程碑与在办队列

| 项目 | 状态 | 验收要点 | 下一步动作 |
| --- | --- | --- | --- |
| M4 `boot_b` 零冷静窗 | `DONE` | Stage 1–3 全通，`esp-oneshot` 直进静音 `v71` 且跳前清零，`zctl` 软重启回原厂 Android。 | 作为默认零冷静窗迭代通道长期复用。 |
| `UAT-67` / `UAT-68`（`v103`） | `DELIVERY_GATE_PASS` | 门禁 #11 三波次机审与 `100/100` PNG 全绿；`delivery-20261222-v71-v103-attended` 防误启 `rc=2`。 | 按需供人工在场体验；严禁无人引导。 |
| `UAT-23`/`48`/`54`（`v104`） | `DEVICE_VERIFIED` | `Maps` 零 `DeviceLost`、10 轮复网 `<766 ms`、`SameBoy` 实机渲染通过（`91/100`）。 | 已结项归档；`Maps` 矢量瓦片底图停放。 |
| `UAT-29`/`32`/`26`/`27` 与扩展波次 | `HOST_VERIFIED` | 脚本已完成坐标与防 2 分钟自动锁屏校准（PR #99/#100）；`standby120` 补齐 `zizhan_sleep_wake_s=900`。 | 回原厂 Android 后零冷静窗复跑并续跑剩余波次。 |
| `v71 + v104-64g` 门禁 #12 | `TODO` | 完整复测全功能三波次与 Carbon 目视审查，全绿前不封装新版在场包。 | 待扩展波次收敛后启动门禁 #12。 |

## 明确停放与不做边界

- **硬件与平台边界**：未脱壳加密 IPA（`cryptid=1`）、蜂窝网络、FairPlay DRM、iCloud/APNs、VPU 硬件编码（EL2 限制）与 Flutter 3.29+/Impeller 保持停放。
- **默认关闭开关**：`zizhan_outer_native=0`（外屏原生）、`zizhan_cam_ife0=0`（`IMX766` 主摄）、`pong_vrr=0`（防 L18 切频色偏），均保留运行时开启与回退。
- **已停放调优项与可选体验**：`Maps` 矢量瓦片深灰底满 3 假设停放；`IMX766` 白天画质、蓝牙耳机（`PARK-05`）、室外 GPS（`PARK-03`）见 [待人工清单](HUMAN_CHECKLIST.md)。

## 相关索引

- 总表：[可用性总表](../DAILY-USE-READINESS-SUMMARY.zh.md) · [应用兼容总表](../APP-COMPAT-MATRIX.zh.md)
- 近期进展：[Phase 105 M4 落盘与 `v104` 波次](2026-12-22-phase105-m4-zero-cooldown-bootb-and-v104-waves.md) · [Phase 104 门禁 #11 与 `UAT-68`](2026-12-22-phase104-gate11-pass-and-v71-v103-candidate.md) · [Phase 103B](2026-12-22-phase103b-uat11-m4-and-gate11-wave1.md)
- 专题研究：[DU-176 取证](../research/2026-12-21-du176-pongmetal-vectorkit-forensics.md) · [`NO_FASTBOOT` 与 M4](../research/2026-12-20-no-fastboot-root-cause-and-zero-cooldown-roadmap.md) · [历史归档](README.md)
