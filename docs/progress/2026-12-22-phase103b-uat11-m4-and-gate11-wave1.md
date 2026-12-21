# 2026-12-22 Phase 103B（`v71` + `v103`）：`UAT-11` M4 无内核壳体实机挂载、门禁 #11 波次 1 全绿与全量静音波次预置收官

- 日期：2026-12-22（UTC+8）
- 代码基线：`origin/main` `a574cf9df426f324a0a62d1ec97f7aff3bb94355`（PR #86–#89 已合入）
- 受试环境：8 核静音 `v71` 内核（32 槽 `Maps 512 MiB`，GPU 内核 `f2b6bc1236cf…`）+ `22H374` 活动窗口 `fix-unattended-v70-gpu-apps-v103-64g`
- 保护边界：零原始 UFS 分区刷写，`/data/hackios/root.img`、`v102-64g` 回退链、`boot_b`（`6dc0ecbcf65e…`）与原厂 `boot_a`/`recovery_b` 均未改动，无新增 `*-attended` 包

## 一、核心结论

本轮在前口 USB-C 重插复验后完成两轮实机突破与最后一批离线基建收口：

1. **`UAT-11`（`DEVICE_VERIFIED`）**：`5.82 MiB` 无内核纯内存壳体在 `0.437 秒` 完成传输，直接挂载 `userdata` 单段连续 `pinned-raw` `esp.img` 并链式引导 8 核静音 `v71` 进入桌面，`0/13` 红线、`0` 崩溃。
2. **门禁 #11 波次 1 `OBS-15/16`（`DEVICE_VERIFIED`）**：`v71` + `v103-64g` 通过 `14/14` 机器指标与 `15/15` 实机 PNG 逐帧目视终审，四向旋转与四向控制中心下拉全绿。
3. **前口连续热切上限与安全停放**：重插后连续前 3 轮切换全部成功（`kicks` 为 `1 -> 2 -> 2`），第 4 轮进入门禁 #11 波次 2 时触发 `NO_FASTBOOT`，已按零盲重试纪律立即停放回原厂 Android。
4. **全清单离线基建 100% 收官（`HOST_VERIFIED`）**：补齐 `UAT-12` Type-C CC 软翻转探测工具、`UAT-36`/`UAT-51` 长稳执行器以及最后 4 套 8 核静音 `v71` 镜像，至此 `UAT-01..68` 全部纯主机任务与实机波次预置脚本均已完备。

## 二、`UAT-11`：M4 无内核 RAM 壳体动态挂载实机验真

配合 PR #87 修复的 `pinalloc` `FS_NOCOW_FL` 连续块分配与临时占位机制，机端 `/data/hackios/esp.img`（256 MiB）已落盘为单段物理连续切片，避开 `dm-default-key` 文件层加密。实机结果如下：

| 校验项 | 实机数据 | 结论 |
| --- | --- | --- |
| 裸块切片一致性 | 单段连续 256 MiB，机端与本地 SHA-256 `11fbb7e361a3…` 一致 | `DEVICE_VERIFIED` |
| 壳体体积与传输 | `6,103,040 B`（不含 XNU），`fastboot boot` 耗时 `0.437 s` | `DEVICE_VERIFIED` |
| 链式加载与健康度 | 动态加载 `BOOTAA64.EFI` + `DarwinBoot24.efi` + 8 核 `v71`，`0/13` 红线、`0` 崩溃 | `DEVICE_VERIFIED` |
| 遗留方向锁清理 | 幂等解除持久化控制中心方向锁（`locked: 1 -> 0`），纯内存回 Android 耗时 `23.005 s` | `DEVICE_VERIFIED` |

## 三、门禁 #11 波次 1（`OBS-15/16`）实机与逐帧目视结果

在 8 核静音 Tier 1 `v71`（镜像 `08e6171e9321…`）上运行 `run-wave-obs15-16.py`，**`14/14` 指标全过**：

- 冷启动原生姿态：`locked=0, lock_ori=0`，四窗口方向同为 `4`（平放防误旋生效）。
- 首次控制中心下拉：直接到达 `cc_state=2`（`settle_polls=0`，`white_pct=6.074%`，`blue_pixels=2410`），方向锁切换 `0 -> 1 -> 0` 与第二页媒体页（`mean_abs_diff=6.536`）正常，收起后归零 `cc_state=0`。
- 四向 `25°` 旋转与下拉：`[4, 1, 3, 2, 4]` 全程四窗口同步，四个方向顶栏 20 pt 下拉与收起均为 `cc_state=2 -> 0`（`recapture_used=false`）。
- 合盖与内核指标：`OUTER-04` 合盖锁定与展开解锁通过，SLPI `accuracy=3`（`norm_g=1.0081`），`SBRendererService` `246/256 MiB` 零拒，`backboardd` `305/337 of 640 MiB` 零拒，`0/13` 红线，`0` 崩溃。
- Carbon 逐帧目视：`15/15` 张 PNG 截图正立清晰，控制中心 12 个模块完整渲染，无撕裂与黑带。

## 四、波次 2 `NO_FASTBOOT` 物理成因与最后一批离线基建

对比同一次物理拔插后的连续 4 轮热切换时间线可见：集线器 `uhubctl` 断电 3 秒仅切断 VBUS，手机电池供电下 Type-C `CC1/CC2` 下拉并未断开。经过 3 轮热重启后，`pm8350b` 附着状态再次锁存，使第 4 轮 `ABL` 未拉起 `D+`。

停放等待期间已完成最后两项离线准备（零触机）：

1. **`UAT-12` CC 软翻转探测工具（`HOST_VERIFIED`）**：新增 `tools/zizhan/phone/typec-cc-refresh.sh` 与 `tools/zizhan/mac/run-wave-typec-cc-probe.py`（`16/16` 单测通过），支持在不进 `ABL` 的安全前提下测试 `/sys/class/typec/port0` 软翻转能否触发宿主机 `IOAccessoryManager` 连接计数递增。
2. **`UAT-36/37/51` 长稳执行器与 4 套 `v71` 静音包（`HOST_VERIFIED`）**：扩展受控静音 `ZIZHAN_MAX_UNATTENDED_AUTORESET <= 8100`，新增 `run-wave-vrr60-standby120.py`（`13/13` + `4/4` 单测通过），并离线预封装 `vrr60`、`outer-o2`、`soak60`、`standby120` 四套 8 核静音 `v71` 镜像。

## 五、下一步动作

待物理拔插一次前置 USB-C 并通过四信号复验后，继续执行门禁 #11 波次 2（全功能 18 应用 + 音画 + 外屏深睡）与波次 3（`v71-cam` `IMX766` + `UAT-24`），全绿签收后生成 `UAT-68` 候选包，再按序运行 `v71-tier2`（`Maps 512 MiB` 底图出图）与 `UAT-12` 等预置静音波次。
