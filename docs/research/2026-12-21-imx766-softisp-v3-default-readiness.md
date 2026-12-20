# IMX766 主摄默认转正与 SoftISP v3 预备定量评估

> **日期**：2026-12-21  
> **来源**：本仓公开实机记录（`2026-12-14` `v56` Wave 2、`2026-12-17` Phase 91 `v63-cam`、`2026-12-19` Gate #6 `v63-cam`、`2026-12-20` Gate #9B `v67-cam`）与本次纯主机测试（`UAT-25`、`UAT-28`）  
> **时效**：有效期至完成白天自然光实拍签收（`PARK-02`）或下次相机内核/Metal AIR 重编时复查  
> **一句话结论**：**IMX766（`IFE_0 WM24`）的硬件出流、`<20 ms` 实时处理耗时与异常回滚均已达标，当前只差维护者在白天自然光下看实拍样片拍板，即可决定是否将 `zizhan_cam_ife0` 默认由 `0` 改为 `1`。**

---

## 一、历史实机验证汇总（硬件锁流与实时耗时）

截至 2026-12-20，IMX766 主摄（`2048×1536 RAW10_XL`，3-trio C-PHY，经 `CSID_0 -> IFE_0 WM24` 直写 DRAM）已在 4 轮独立无人静音实机波次中连续通过验证，未出现一次意外回退到 `OV13B10` 或 SMMU 故障。

| 实机波次 | 内核 / 开关 | IMX766 锁流与回退 | 关键耗时与帧数 | 整机健康 |
| --- | --- | --- | --- | --- |
| `v56` Wave 2（12-14） | `v56-cam`（`ife0=1`） | 锁流成功，`fallback=0` | `isp_us=9.51 ms`，`metal_us=16.75 ms`，`562/562` 帧 | `0` 崩溃，暗场 `DARK_HARDWARE_ONLY` |
| Phase 91（12-17） | `v63-cam`（`ife0=1`） | **3/3 `C-PHY LOCKED`**，`wm24=0x9f540000` | `isp_us p50=15.95 ms`，`AF dac=860`，`207` 帧 | `0/12` 红线，`rails_off=1`，`SMMU disabled=1` |
| Gate #6（12-19） | `v63-cam`（`ife0=1`） | **3/3 `C-PHY LOCKED`**，`fallback=0` | `Camera -> Photos` 缩略图跳转通过，`photo_exif=2` | `0/13` 红线，`blocking=0` |
| Gate #9B Wave 2（12-20） | `v67-cam`（`ife0=1`） | **3/3 `C-PHY LOCKED`**，`fallback=0` | `Camera -> Photos` 通过，`37/37` 张零撕裂 PNG | `0/13` 红线，`blocking=0`，`8/8` 全绿 |

上述实机数据说明两件事：
1. **硬件链路已经稳定**：`v63-cam` 与 `v67-cam` 连续 3 轮门禁波次共 9 次开流全部一次锁定 `wm24=0x9f540000`，关闭后电源轨全部断电（`rails_off=1`），SMMU 上下文干净卸载（`disabled=1`）。
2. **吞吐满足日常取景**：`RAW10_XL` 内核预处理中位耗时降至 `9.51 ms`，Adreno 730 Turnip Metal `buf2` 管线中位耗时为 `16.75 ms`（低于 `20 ms` 实时线），首帧 JIT 预热后由 `1082 ms` 降至 `36.89 ms`。

---

## 二、UAT-25：SoftISP v3 画质增强定量对比（主机 A/B）

本次在 `userland/zizhan-cam-metal-isp.h` 与 `drivers/PongPower/ZizhanCamIsp.h` 中落地了 SoftISP v3（保留 `ZizhanCamMetalIspParams` 100 字节 ABI 与既有预编译 v2 `MTLB` AIR 不变，并支持 `enable_v3=0` 一键回退 v2），新增离线 4 象限 RAW10 合成测试卡与极端纯色 AWB 测试 `tools/zizhan/tests/zizhan-cam-softisp-v3.py`。

| 评估指标 | SoftISP v2 基线 | SoftISP v3 实测 | 达标门槛 | 结果 |
| --- | --- | --- | --- | --- |
| 暗部色度噪声标准差（CPU，ISO 4x/12x） | `14.95 / 13.50` | 相对 v2 **下降 `43.1%`** | 下降 `>= 25%` | PASS |
| 暗部色度噪声标准差（Apple M4 Max Metal GPU） | 3×3 均匀色度盒滤波 | 相对 v2 **下降 `55.1%`** | 下降 `>= 25%` | PASS |
| 高对比文字边缘亮度梯度保持率 | `100%`（基准） | CPU **`100.0%`** / Metal **`96.0%`** | 保持 `>= 95%` | PASS |
| 高光 `[0.85, 2.50]` 滚降单调性 | `>1.0` 硬削顶平台 | $C^1$ 连续（斜率 `1.0`），`0` 反转 | 严格单调无反转 | PASS |
| 大面积纯色 AWB 误差（88% 黄墙 / 蓝屏） | `1.693` / `2.060` | **`0.010` / `0.010`**（降幅 `>99%`） | 无失控偏色 | PASS |

补充边界说明：
- **三项核心改动**：① 轻量 5-tap 分离式亮度引导双边色度降噪（仅滤波 `R-G`/`B-G`，完全保持 `Y=(R+2G+B)/4` 亮度边缘，总采样 `5+5=10` 点接近 v2 的 `9` 点）；② `[0.85, 1.0]` 区间精确 $C^1$ 有理高光肩部滚降（含内核纯整数 Q16 版本）；③ AWB 剔除暗噪/过曝饱和像素与高色度纯色墙像素，并约束 `R/B` 增益比在传感器先验的物理窗口内。
- **离线 AIR 重编前提**：当前本机 Xcode 尚未安装 `MetalToolchain` 组件（`xcrun -sdk iphoneos metal` 不可用），因此本次保持现有 `userland/zizhan-cam-metal-isp-lib.h`（v2 AIR）与 100 字节参数结构零破坏，同时已完成 `kZizhanCamMetalIspV3Msl` 在 macOS Metal GPU 上的源码直编实跑与 `arm64-apple-ios18.0 -Werror` 语法核验。后续装好 `MetalToolchain` 后即可直接重编 v3 AIR 并以开关控制灰度启用。

---

## 三、UAT-28：CCI / PM8008 / 三摄切换故障注入验证

本次逐行审计了 `drivers/PongPower/ZizhanCci.h`、`drivers/PongPower/ZizhanPm8008.h` 与 `drivers/PongPower/ZizhanCamSafety.h`，修补了 4 类隐患：
1. **`ZizhanPm8008.h` 上电中途失败漏回滚**：原 `zizhan_pm8008_rails_on()` 在第 2 或第 3 路 LDO 失败时直接返回，前面已开的 LDO 留在高电平。现已改为自动逆序关断所有已开及半开供电轨并清零 `*done`，同时补齐 `ldo==0` 下溢与空指针守卫。
2. **`ZizhanCci.h` 时钟失败漏回滚与计数溢出**：`zizhan_cci_clocks_on_for()` 改为仅记录并逆序回滚本次新开启的分支/GDSC；`zizhan_cci_wait()` 消除 `polls==UINT_MAX` 死循环风险；`zizhan_cci_read16_m()` 在 Q1 读失败时自动排空有界（`<=16` 字）RX FIFO 残留，并新增 `zizhan_cci_recover_m()` 恢复卡死总线。
3. **`ZizhanCamSafety.h` 三摄切换事务协调器**：新增纯 C 零 OS 依赖的 `ZizhanCamSwitchCtrl`，统一管理 `1x`（IMX766）/ `0.6x`（OV13B10）/ 前摄（IMX596）的 PM8008 供电轨引用计数、CCI 总线锁、中断回滚与非法传感器编号拦截。

离线 C++17 ASan/UBSan 故障注入测试 `tools/zizhan/tests/zizhan-cam-cci-pm8008-faults.py` 实跑覆盖 **40 个确定性故障点**（高于 32 项门槛）：

| 故障类别 | 注入点数量 | 覆盖场景 | 退出后硬件/状态断言 | 结果 |
| --- | --- | --- | --- | --- |
| PM8008 上电/下电与读回故障 | 14 项 | 第 `1..10` 步 I2C 错、VSET/ENABLE 读回失配、下电中途出错、越界参数 | 全部 LDO 关闭，引用计数归 `0` | PASS |
| CAM_CC / CCI 时钟部分失败 | 6 项 | GDSC 超时、3 路 XO RCG 超时、2 路分支 CBCR 超时 | 新开时钟与 GDSC 全逆序关闭 | PASS |
| CCI 总线事务与 FIFO 残留 | 11 项 | 复位超时、Q0/Q1 NACK、超时/错误伴随 FIFO 残留、25 字溢出、表写失败、ID 错配 | RX FIFO 清空、总线锁归 `0`、下一次 100% 恢复 | PASS |
| 三摄切换中断与非法输入 | 9 项 | `1x/0.6x/前摄` 第 `0..4` 步打断、关流超时、7 种非法索引、空指针、3 轮连切 | `busy=0`、`refs=0`、活动会话不受非法输入影响 | PASS |

---

## 四、IMX766 默认转正切换条件与回退策略

| 条件项 | 当前状态 | 切换要求 |
| --- | --- | --- |
| 硬件锁流与 SMMU/电源轨零泄漏 | **已达标**（实机 3 轮连续 3/3 锁流 + 40 项主机故障回滚） | 保持 `ov13b10_fallback=0` 与 `SMMU disabled=1` |
| 实时处理耗时（`<20 ms`） | **已达标**（`isp_us=9.51 ms`、`metal_us=16.75 ms`） | 保持稳态帧率无回退 |
| SoftISP v3 画质算法与回退开关 | **主机已达标**（暗部彩噪 `-43.1%/-55.1%`，文字边缘 `100%/96%`） | 待主机补齐 `MetalToolchain` 重编 AIR 后合入实机 |
| 白天自然光实景主观观感（`PARK-02`） | **待维护者最终拍板** | 白天窗边/室外检查偏色、高光不过曝、文字清晰度与对焦速度 |

**零风险切换与回退方式**：
- **一键开启验证**：在启动参数加入 `zizhan_cam_ife0=1` 即可启用 `IMX766` 主摄全管线，无需刷写分区。
- **零风险一键回退**：默认保持 `zizhan_cam_ife0=0`（走已长期签收的 `OV13B10` 路径）；即使未来转正为默认 `1`，仍永久保留 `zizhan_cam_ife0=0` 逃生开关，且内核在 `IMX766` 开流异常时仍自动回退 `OV13B10`，不会导致 `Camera.app` 黑屏或崩溃。

---

## 五、溯源索引

- 历史实机记录：`docs/progress/2026-12-14-post-replug-v56-waves.md`、`docs/progress/2026-12-17-phase91-v91-mps-live-and-v63-cam-precheck.md`、`docs/progress/2026-12-19-carbon-delivery-gate6-pass.md`、`docs/progress/2026-12-20-phase101-obs14-15-16-gate9b-pass.md`
- 既有 Metal SoftISP v2 评估：`docs/research/2026-12-11-metal-softisp-default-readiness.md`
- 本次源码与离线回归：`userland/zizhan-cam-metal-isp.h`、`drivers/PongPower/ZizhanCamIsp.h`、`drivers/PongPower/ZizhanCci.h`、`drivers/PongPower/ZizhanPm8008.h`、`drivers/PongPower/ZizhanCamSafety.h`、`tools/zizhan/tests/zizhan-cam-softisp-v3.py`、`tools/zizhan/tests/zizhan-cam-cci-pm8008-faults.py`
