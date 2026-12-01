# Phase 3 一手源码调研（2b）：主摄 `IMX766` 迁 `IFE_0` RDI0 管线与原厂 `Camera.app` `FigCapture` 桩设计

- **调研时间**：`2026-11-29 17:32:53 +0800`
- **基线版本**：`fcabc4528bc98dd9a8e20d42f6fe8c979878b016`（派生自 `wip/2026-11-17-audio-sensors`）
- **目标设备与系统**：Xiaomi MIX Fold 2（`zizhan`，SM8475 / Snapdragon 8+ Gen 1），iPadOS 18.7.10（`22H374` / Darwin 24）
- **调研边界**：仅做一手源码、实机设备树、历史实验日志与 `22H374` dyld shared cache（DSC）只读静态逆向及架构设计；未修改任何内核或用户态代码，未执行实机刷写或引导。

---

## 一、一句话结论与性价比推荐

**结论：优先投入主摄 `IMX766` 迁往完整 `IFE_0` RDI0 管线（先以 `2048×1536` 4:1 像素合并 RAW10 单帧探针起步，暂缓 `8192×6144` 50MP QBC 全尺寸模式）；不建议投入补齐 `FigCapture` 私有对象桩去强推原厂 `CameraUI` 状态机（维持现有第三方 `AVCaptureSession` 生态为主；若后续希望桌面原厂「相机」图标可用，直接在 `_CAMApplicationMain` 入口前拦截挂载自研轻量 UIKit 取景器，工程性价比高一个数量级）。**

### 推荐执行优先级与投入产出矩阵

| 优先级 | 方案项 | 预估新增代码量 | 核心收益 | 主要风险与边界 | 决策建议 |
| :---: | --- | :---: | --- | --- | :---: |
| **P1（推荐首做）** | **`IMX766` → `csid_top` + `CSID_0` + `VFE_0`（`WM24`）RDI0 `2048×1536` RAW10 落盘** | 约 `220–280` 行纯 C（内核驱动增量） | 打通 1/1.56" 大底主摄 + `RumbaS4H` OIS + `DW9800V` AF；零 SMMU 改动复用现有 `8 MiB` `region23`；所有微信/支付宝/扫码/测试相机透明受益 | 必须修正历史笔记误写的 SM8250 基址 `0xacaf000`（SM8475 实为 `0x0ac62000`），并单独点亮 `CAM_CC_PLL3`（`432 MHz`）；探针失败可在 `<450 ms` 内无感回退 `OV13B10` | **值得立即立项实施**（以 `zizhan_cam_ife0=1` 单帧受控探针起步） |
| **P2（可选轻量增值）** | **原厂 `Camera.app` `_CAMApplicationMain` 入口级轻量 UIKit 取景器接管** | 约 `150–250` 行 Objective-C（`ui_compat18` 仅对 `com.apple.camera` 生效） | 让桌面系统「相机」图标点击不闪退、直接显示 `AVCaptureVideoPreviewLayer` 实时画面与快门拍照，绕开整套 `CameraUI`/`FigCapture` 私有耦合 | 不提供原厂人像光效、全景拼接（`ACTFramework`）、电影模式等 Apple ISP 专属滤镜 | 仅在用户明确需要点击原厂相机图标取景时实施 |
| **P3（暂缓）** | **`IMX766` `4096×3072`（12.5MP）或 `8192×6144`（50MP QBC）高分辨率静态拍照** | 约 `350–500` 行 + 新建大块连续物理内存保留区 | 获得 12.5MP 合并原片；50MP 需额外实现 Quad Bayer（4×4 QBC）软件重排（Remosaic）算法 | `8192×6144` RAW10 单帧高达 `60.0 MiB`（超出当前 `8 MiB` 保留区 `7.5` 倍），且 CPU 解包耗时无法用于实时预览 | 待 P1 `2048×1536` 30 fps 稳定后再评估 `12.5MP` 单帧静态抓拍 |
| **P4（明确不推荐）** | **伪造 `FigCapture` / `AVCaptureDeviceInternal` / `IOSurface` 私有桩强跑原厂 `CameraUI`** | `1,500–2,500+` 行高耦合逆向桩代码 | 仅服务 `com.apple.camera` 单一进程，对第三方 App 零增益 | 受制于 `AVCaptureSession` 内部私有方法绕过、`FigBaseObject` C 虚表、iOS 18 `AVCaptureSystem*` 相机控制断言与 `IOSurface` selector 46 缺失，极易随小版本更新崩坏 | **不建议投入** |

---

## 二、调研范围 1：主摄 `IMX766` 迁往完整 `IFE_0` RDI0 C-PHY 像素落盘设计

### 2.1 现有实机状态梳理与重大寄存器基址纠偏

#### （1）实机已验证通过的硬件链路
根据 `drivers/PongPower/ZizhanCamStream.h:358-489`、`drivers/PongPower/ZizhanCamIsp.h:221-297`、`drivers/PongPower/ZizhanImx766Regs.h:1-115` 以及实机日志 `compat-cam-2.klog.txt`（对应进度记录 `docs/progress/2026-11-27-tier2-campaign.md:61-65`），主摄前端链路已在 iPadOS 18.7.10 内核下实机闭环：

1. **供电与引脚时序**：`PM8008J`（QUP0 S5 `0x00994000` I2C `0x0d`）`LDO5 = 1.8 V`（VIO）、`LDO3/LDO4 = 3.104 V`（AF/OIS VDD）；板级 GPIO 稳压器 `GPIO42 = 1`（`2.8 V` VANA）、`GPIO70 = 1`（`1.8 V` AVDD1）、`GPIO68 = 1`（`1.104 V` VDIG）；`CAM_CC` `MCLK2`（RCG `0x15038` / CBCR `0x15050`，`GPIO102` func1 `19.2 MHz`）；`GPIO126` 复位释放。
2. **CCI0 Master 0 三器件握手与初始化**：在 `0x0ac15000`（`GPIO110/111`）总线上：
   - 主摄 **Sony `IMX766`**（7-bit `0x1a`）：寄存器 `0x0016` 读回芯片 ID `0x0766`，完成 `kZizhanImx766InitRegs`（275 项）+ `kZizhanImx766Mode2048x1536`（132 项）写入并拉高 `0x0100 = 0x01` 开流；
   - 光学防抖 **`RumbaS4H` OIS**（7-bit `0x24`）：完成 `kZizhanRumbaS4hCenterRegs` 居中锁死，实机日志确认 `ois_rc=0(done=7)`；
   - 音圈马达 **`DW9800V` VCM AF**（7-bit `0x0c`）：软复位释放并写入初始对焦码 `DAC = 420`。
3. **`CSIPHY0` 3-trio C-PHY 物理层锁定**：在 `0x0ace4000`（Titan 680 3PH v2.1.3，硬件版本 `0x20010003`）完成 Trio 0/1/2（lane 基址 `0x0000 / 0x0400 / 0x0800` + common `0x1000`）44 项序列配置，写入 `0x1000 = 0x0e`（3-trio 使能）与 `0x102c = 0xff`。

#### （2）关键纠偏：`0xacaf000` 是 SM8250 基址，SM8475 实机访问将直接触发总线异常
历史进度文档 `docs/progress/2026-11-27-tier2-campaign.md:63` 及任务背景中提到的「`IFE_0`（`0xacaf000`）」，经交叉核对上游 Linux 设备树与本机 Android 导出的真实设备树 `$ZIZHAN_SRC/work/camera-dt/zizhan-live.dts:27907-28004`：

- `0x0acaf000` 来自 **SM8250（Snapdragon 865 / Titan 480）** 的 `arch/arm64/boot/dts/qcom/sm8250.dtsi`（`vfe0: vfe@acaf000`）。
- 在 **zizhan（SM8475 / Titan 680 v1.1 `qcom,vfe680_110`）** 物理地址映射中，`cam_sfe1@aca6000` 长度为 `0x8000`（结束于 `0x0acae000`），下一个有效模块是 `csid_top@acb6000`；**`0x0acaf000` 落在未映射的 MMIO 空洞区**，若内核直接映射并读写 `0x0acaf000` 会立即引发同步外部中止（Synchronous External Abort / NOC Error）导致整机 Panic 重启。

下表列出从本机 `$ZIZHAN_SRC/work/camera-dt/zizhan-live.dts` 提取的 SM8475 相机子系统真实物理地址与中断号：

| 硬件模块 | `zizhan-live.dts` 节点与 `compatible` | 真实物理基址 | 映射大小 | GIC SPI（DT 值 / INTID） | 当前内核是否已映射 |
| --- | --- | :---: | :---: | :---: | :---: |
| `CAM_CC` | `qcom,camcc-waipio` | `0x0ade0000` | `0x20000` | — | 已映射（`ZizhanCamCapture.h:30`） |
| `CAMNOC` | `cam_camnoc` | `0x0ac19000` | `0x9000` | `459`（`491`） | 按需只读诊断 |
| `CSIPHY_0`（主摄 IMX766） | `csiphy0: qcom,csiphy-v2.1.3` (`cell-index=0`) | `0x0ace4000` | `0x2000` | `477`（`509`） | 已映射（`ZizhanCamStream.h:499`） |
| `CSIPHY_3`（超广角 OV13B10） | `csiphy3: qcom,csiphy-v2.1.3` (`cell-index=3`) | `0x0acec000` | `0x2000` | `480`（`512`） | 已映射（`ZizhanCamStream.h:501`） |
| **`CSID_TOP`（全功能 CSID 路由顶层）** | `csid_top`（`sm8450.dtsi` `csid_wrapper`） | **`0x0acb6000`** | **`0x1000`** | — | **需新增 `IOMemoryDescriptor` 映射** |
| **`CSID_0`（全功能 CSID680_110 #0）** | `qcom,csid680_110` (`cell-index=0`) | **`0x0acb7000`** | **`0x1000`**（DT `0xd00`） | `464`（`496`） | **需新增 `IOMemoryDescriptor` 映射** |
| `CSID_1` / `CSID_2` | `qcom,csid680_110` (`cell-index=1,2`) | `0x0acb9000` / `0x0acbb000` | `0x1000` | `466` / `468` | 不需要 |
| **`VFE_0` / `IFE_0`（全功能 VFE680_110 #0）** | `qcom,vfe680_110` (`cell-index=0`) | **`0x0ac62000`** | **`0xf000`** | `465`（`497`） | **需新增 `IOMemoryDescriptor` 映射** |
| `CSID_LITE_0`（当前 OV13B10 路径） | `qcom,csid_lite680_110` (`cell-index=0`) | `0x0acc6000` | `0x1000` | `469`（`501`） | 已映射（`ZizhanCamCapture.h:30`） |
| `VFE_LITE_0` / `IFE_LITE_0` | `qcom,vfe_lite680_110` (`cell-index=0`) | `0x0acc7000` | `0x1000` | `470`（`502`） | 已映射（`ZizhanCamCapture.h:30`） |

---

### 2.2 实机 `rx_irq=0x00400077` 逐位解码与 `CSID_LITE` 卡点根因

在 `compat-cam-2.klog.txt` 实机测试中，主摄 `IMX766` 接入 `CSIPHY0` + `CSID_LITE_0`（`0x0acc6000`）后，`CSID_CSI2_RX_IRQ_STATUS`（偏移 `+0x9c`）稳定读出 **`0x00400077`**，但 `VFE_LITE_0` 无像素帧落盘。对照 Qualcomm SM8475 一手头文件 `cam_ife_csid680.h:20-121` 与 `cam_ife_csid_hw_ver2.c:815-860` 逐位解码如下：

| 位域 | 掩码 | 实机值 | `cam_ife_csid680.h` 硬件定义 | 物理含义 |
| --- | :---: | :---: | --- | --- |
| `BIT(2:0)` | `0x00000007` | **`0x7`（全 1）** | `DL0_EOT_CAPTURED \| DL1_EOT_CAPTURED \| DL2_EOT_CAPTURED` | **3 组 C-PHY Trio（ABC）全部成功捕获包尾 EOT** |
| `BIT(6:4)` | `0x00000070` | **`0x7`（全 1）** | `DL0_SOT_CAPTURED \| DL1_SOT_CAPTURED \| DL2_SOT_CAPTURED` | **3 组 C-PHY Trio（ABC）全部成功捕获包头 SOT** |
| `BIT(9:8)` | `0x00000300` | `0` | `LONG_PKT_CAPTURED \| SHORT_PKT_CAPTURED` | 目标 VC/DT 未命中有效捕获条件 |
| `BIT(20:11)` | `0x001ff800` | **`0`（全 0）** | `ERROR_CPHY_PH_CRC`、`ERROR_CRC`、`ERROR_ECC`、`DL0..3_FIFO_OVERFLOW`、`SOT_MISSING` | **零物理层符号误码、零包头 CRC 错误、零 ECC 错误、零接收 FIFO 溢出** |
| `BIT(22)` | `0x00400000` | **`1`** | **`ERROR_UNMAPPED_VC_DT`** | **CSI-2 RX 收到了合法 MIPI 包，但其 `(VC, DT)` 未匹配当前启用通道或被 Lite 交叉路由丢弃** |

这证明 **`IMX766` 传感器时钟/供电、`CSIPHY0` v2.1.3 3-trio C-PHY CDR 时钟恢复与符号解调已经 100% 锁定通过**。未落盘的真实根因由两层耦合因素共同造成：

1. **Titan 680 全功能 `CSID_0` 与 `CSID_LITE_0` 的硬件拓扑与时钟域隔离**：
   - 在 Qualcomm `cam_ife_csid680_110.h` 与 `cam_ife_csid_lite680_110.h` 中，全功能 `CSID_0..2` 的 `.need_top_cfg = 1`，通过 `csid_top@0x0acb6000` 内部纵横开关（crossbar）直连 `IFE_0/1` 及 `SFE_0/1`，并由独立的 `cam_cc_csid_clk`（`0x1318c`）与 `cam_cc_csid_csiphy_rx_clk`（`0x15100`）驱动 3-trio C-PHY 宽总线解包器（支持每周期 4 像素 / 多 VC 交织缓存）。
   - 而 `CSID_LITE_0`（`.need_top_cfg = 0`，时钟为 `ife_lite_csid_clk` `0x1303c` + `ife_lite_cphy_rx_clk` `0x13044`）在 CamX 架构中仅设计用于低带宽辅助传感器（如超广角 D-PHY、PDAF/统计支路），未挂入 `csid_top` 主摄数据纵横路径。
2. **`kZizhanImx766Mode2048x1536`（`mode[3]`）开启了 3 曝光交织 DOL-HDR + 多 VC 辅助包**：
   - 检查本仓库从 `com.qti.sensormodule.zizhan_sunny_imx766_wide_i.bin` 提取的 `drivers/PongPower/ZizhanImx766Regs.h:92-108`：
     - `0x3800=0x01, 0x3801=0x01, 0x3802=0x02` 开启了 3 曝光交错输出；
     - `0x3066..0x308b` 在 `VC=0, 1, 2` 上开启了 `DT=0x30`（PDAF 像素包）；
     - `0x3901..0x390b` 同时配置了三组通道描述符：`{DT=0x2b, VC=0, Emb=0x12}`、`{DT=0x2b, VC=1, Emb=0x12}`、`{DT=0x2b, VC=2, Emb=0x12}`。
   - 因此传感器一开流便在总线上交错发送 `DT=0x12`（Embedded Data）、`DT=0x30`（PDAF）以及 `VC=0/1/2` 的 `DT=0x2b`（RAW10），必然置位 `BIT(22) ERROR_UNMAPPED_VC_DT`。
   - **一手诊断寄存器支持**：根据 `cam_ife_csid_hw_ver2.c:840-848` 与 `cam_ife_csid680.h:229-230`，读取 `CSID` 偏移 **`+0x210`（`CSI2_RX_CAP_UNMAP_LONG_PKT_HDR_0`）** 与 **`+0x214`（`HDR_1`）** 即可直接读出触发未映射中断的真实包头：
     - `Word Count = hdr0 & 0xffff`
     - `Data Type  = (hdr0 >> 16) & 0x3f`
     - `Virtual Ch = (hdr0 >> 22) & 0x1f`
   - 同时，`ZizhanImx766Regs.h:12,19` 注释表明原厂模块 bin 中除了 `mode[3]`（3-VC HDR `2048×1536`）外，还存在同分辨率同帧长（`fll=0x2460, llp=0x2270`）的 **`mode[10]`（常规单曝光 `2048×1536`）**。迁往 `CSID_0 + IFE_0` RDI0 时，既只绑定 `VC=0, DT=0x2b` 过滤提取长曝光主帧（未映射的 `DT=0x12/0x30` 与 `VC=1/2` 由硬件自动安全静默丢弃），也可对照验证 `mode[10]` 彻底消除多余 VC 带宽。

---

### 2.3 `IFE_0` RDI0 最小硬件前置链路拆解（绕过 ISP IPP/PPP、绕过 CDM、免 UBWC）

上游 Linux 主线 `drivers/media/platform/qcom/camss/camss-csid-680.c` 与 `camss-vfe-680.c`（Linaro 2025 SM8450/SM8475 Titan 680 驱动）及 Qualcomm `cam_vfe680.h` 共同证实：**在 `IFE_0` 上跑 RDI0（Raw Dump Interface 0）完全不需要启动 `cam_cdm`（硬件命令流 DMA），不需要配置任何 `IPP/PPP` ISP 像素处理模块（`CLC_*`），也不需要启用 UBWC 压缩**——像素流从 `CSIPHY0` 经 `csid_top` 进入 `CSID_0 RDI0`，直接跨 CCIF 送入 `VFE_0 Bus WR` 的第 24 号写主控（`WM24`），线性写入 DRAM。

#### （1）电源域（GDSC，`CAM_CC` 基址 `0x0ade0000`）
对照 `camcc-sm8450.c:2591-2650` 与 `$ZIZHAN_SRC/work/camera-dt/zizhan-live.dts:27966,27990`：

1. **`titan_top_gdsc`**：偏移 **`0x131dc`**（现有代码已启用，`SW_COLLAPSE = BIT(0)` 清 0，轮询 `PWR_ON = BIT(31) == 1`）。
2. **`ife_0_gdsc`**：偏移 **`0x11004`**（父电源域为 `titan_top_gdsc`；使能顺序：`titan_top_gdsc` ON → `ife_0_gdsc` `0x11004` 清 `BIT(0)` → 轮询 `BIT(31) == 1`；下电逆序）。
3. **可选硬复位**：`CAM_CC_IFE_0_BCR` 位于偏移 **`0x11000`**（`BIT(0)` 置 1 延时 `10 us` 后清 0，可在探针清理或异常恢复时干净复位整个 `IFE_0` 逻辑）。

#### （2）`CAM_CC` 时钟树与必踩坑点（`CAM_CC_PLL3` 独立父时钟源）
对照上游 Linux `drivers/clk/qcom/camcc-sm8450.c:201-248,325-330,1118-1155,1650-1980` 与 `include/dt-bindings/clock/qcom,sm8450-camcc.h`：

> **关键硬件陷阱（必读）**：现有 `ZizhanCamIsp.h:87-103` 中所有 `IFE_LITE` / `CSID` 时钟均挂在 `CAM_CC_PLL0`（`1200 MHz`，`parent_map_0`）。但 **`cam_cc_ife_0_clk_src`（RCG `0x11018`）硬件多路选择器采用 `cam_cc_parent_map_2`，输入端根本没有连接 `PLL0`！** 其唯一可用高速父源是 **`CAM_CC_PLL3_OUT_EVEN`（`cfg_src = 6`）**。若照搬现有代码向 `0x1101c` 写入 `parent_sel = 1` 或 `3`，RCG 的 `CMD_UPDATE`（`0x11018 BIT(0)`）将因目标父时钟不存在而永久卡死超时！

`IFE_0` + `CSID_0` + `CSIPHY0` 所需的完整最小 `CAM_CC` 时钟表如下（保持现有 `camnoc_axi`、`cpas_ahb`、`cpas_fast_ahb` 开启）：

| 模块 | 时钟名（DT ID） | 寄存器偏移 | 父源选择与分频配置 | 目标频率 | 现状 |
| --- | --- | :---: | --- | :---: | --- |
| **PLL3** | `cam_cc_pll3`（`0x8e`）/ `pll3_out_even`（`0x8f`） | **`0x03000`** | Lucid EVO：`L=0x2d`（`45 × 19.2 = 864 MHz`），`ALPHA=0`，`USER_CTL(+0x18)=0x00000400`（`post_div_even=/2`），置位输出掩码锁相 | `864 MHz` VCO / **`432 MHz` EVEN** | **需新增使能函数** |
| `CSIPHY_0` | `cam_cc_csi0phytimer_clk_src`（`0x1a`） | RCG `0x150c8` | `PLL0_OUT_ODD`（`src=3`），`hid_div=1`（`/1`） | `400 MHz` | 已在 `ZizhanCamStream.h:392` 实现 |
| `CSIPHY_0` | `cam_cc_csi0phytimer_clk`（`0x19`）/ `csiphy0_clk`（`0x1b`） | CBCR `0x150e0` / `0x150e4` | `CLK_ENABLE = BIT(0)`，轮询 `BIT(31)==0` | `400 MHz` | 已在 `ZizhanCamStream.h:395` 实现 |
| **`CSID_0`** | `cam_cc_csid_clk_src`（`0x25`） | **RCG `0x13174`** | `parent_map_0`：`PLL0_OUT_MAIN`（`src=1`），`hid_div=5`（`/3`） | **`400 MHz`** | **需新增配置** |
| **`CSID_0`** | `cam_cc_csid_clk`（`0x24`） | **CBCR `0x1318c`** | `BIT(0)=1`，轮询 `BIT(31)==0` | `400 MHz` | **需新增开启** |
| **`CSID_0`** | `cam_cc_csid_csiphy_rx_clk`（`0x26`） | **CBCR `0x15100`** | 父源 `cphy_rx_clk_src`（RCG `0x1104c`，`PLL0_MAIN / 3 = 400 MHz`） | `400 MHz` | 已在 `ZizhanCamIsp.h:99,114` 开启 |
| **`IFE_0`** | `cam_cc_ife_0_clk_src`（`0x33`） | **RCG `0x11018`** | **`parent_map_2`：`PLL3_OUT_EVEN`（`src=6`），`hid_div=1`（`/1`）** | **`432 MHz`**（SVS 档） | **需新增配置** |
| **`IFE_0`** | `cam_cc_ife_0_fast_ahb_clk`（`0x35`） | **CBCR `0x11048`** | 父源 `fast_ahb_clk_src`（`0x10018`，`300 MHz`） | `300 MHz` | **需新增开启** |
| **`IFE_0`** | `cam_cc_cpas_ife_0_clk`（`0x0f`） | **CBCR `0x11038`** | 父源 `cpas_ahb_clk_src`（`19.2 MHz` XO） | `19.2 MHz` | **需新增开启** |
| **`IFE_0`** | `cam_cc_ife_0_clk`（`0x32`） | **CBCR `0x11030`** | 父源 `ife_0_clk_src`（`432 MHz`） | `432 MHz` | **需新增开启** |

> 注：`zizhan-live.dts:27991` 中列出的 `cam_cc_ife_0_dsp_clk`（CBCR `0x1103c`）仅服务 HVX DSP 协处理通路（`CLC_COMPDECOMP_HVX`），上游 `camss-vfe-680.c` 与 `sm8450.dtsi` 均证实 RDI0 直通模式无需开启该分支。`432 MHz` 的 `ife_0_clk` 在 4 像素/周期带宽下可轻松支撑 `>1.7 Gpix/s`，远超 `2048×1536 @ 30fps`（`94.4 Mpix/s`）需求，且运行在最低 SVS 电压档，不涉及高电压 corner 投票。

#### （3）SMMUv3 SID 映射（零改动直接复用现有 `SmmuCamCtx`）
核对 `$ZIZHAN_SRC/work/camera-dt/zizhan-live.dts:27057-27063`（`msm_cam_smmu_ife` 节点）与 `cam_vfe680.h:1727`：

- `msm_cam_smmu_ife` 的 `iommus = <&apps_smmu 0x0800 0x0460>`，即全功能 `IFE_0`、`IFE_1` 与 `IFE_LITE_0/1` 共享同一相机 SMMU 上下文域（Stream ID 范围 `0x0800..0x0c60`，其中 `IFE_0 RDI0` `WM24` 对应内部 `MID = 18`）。
- 本仓库 `drivers/PongPower/ZizhanCamCapture.h:32-33` 中的 `SmmuCamCtx` 已经将 `SID = 0x0800, mask = 0x0460` 的 Stage-1 页表恒等映射（`IOVA == PA`）到了 `region23` 相机保留内存 **`0x9f500000 .. 0x9fd00000`（共 `8 MiB`）**。
- **结论：`2048×1536` RDI0 落盘在 SMMUv3 层无需新增任何 STE/CD 页表项，100% 复用现有 `SmmuCamCtx` 安全边界。**

---

### 2.4 `CSID_LITE_0 + VFE_LITE_0` 与 `csid_top + CSID_0 + VFE_0` 寄存器序列精确对比

对照 `camss-csid-680.c`、`camss-vfe-680.c`、`cam_ife_csid680.h` 与 `cam_vfe680.h`，从现有 Lite 管线迁往 Full `IFE_0` RDI0 管线共有 **4 处决定成败的寄存器偏移/位域差异**：

| 差异点 | 现有 `CSID_LITE_0` / `VFE_LITE_0` | 目标 `csid_top` + `CSID_0` + `VFE_0` | 一手源码依据 |
| --- | --- | --- | --- |
| **1. `csid_top` 输出开关** | 无（Lite 直连 `VFE_LITE`） | 必须写 **`csid_top + 0x000 = 0x00000101`**（`OUTPUT_IFE_EN BIT(8) \| INTERNAL_CSID BIT(0)`） | `camss-csid-680.c:16-24,225-232`；`cam_ife_csid_hw_ver2.c` |
| **2. `CSID` `BUF_DONE` 中断位** | `0x8c` 的 **`BIT(1)`**（`offset = 1`） | `0x8c` 的 **`BIT(14)`（`0x00004000`，`offset = 14`）**（前 14 位分给了 IPP/PPP/UDI 通道） | `camss-csid-680.c:80-81`；`cam_ife_csid680.h` |
| **3. `VFE` Bus WR 公共寄存器基址** | **`+0x0200`**（如 `STATUS = 0x228`） | **`+0x0c00`**（如 `CGC_OVD = 0xc08`，`STATUS0 = 0xc28`，`VIOLATION = 0xc64`，`OVERFLOW = 0xc68`） | `camss-vfe-680.c:31-38`；`cam_vfe680.h:865-891` |
| **4. `VFE` RDI0 写主控（WM）编号与基址** | **`WM = 0`**，基址 **`+0x0400`**，`COMP_GRP_0` | **`WM = 24`**，基址 **`0xe00 + 24 × 0x100 = +0x2600`**，`COMP_GRP_14`（`0xc28` 的 **`BIT(14)`**），`.ubwc_regs = NULL` | `camss-vfe-680.c:39-108`；`cam_vfe680.h:1599-1628,1723-1736,2214-2220` |

#### 最小硬件寄存器启动序列（`2048×1536` MIPI RAW10，`stride = 2560`，`frame_bytes = 3,932,160`）

1. **配置 `VFE_0`（`0x0ac62000`）Bus WR `WM24`（先备好 DMA 接收端，再开流）**：
   - `VFE_0 + 0x0c08`（`BUS_WM_CGC_OVERRIDE`）= `0xffffffff`
   - `VFE_0 + 0x0034` / `0x0038`（`TOP_IRQ0/1_MASK`）= `0`（轮询模式关闭 GIC 中断风暴；`TOP_IRQ1_STATUS` `+0x0048` 的 `BIT(8)`/`BIT(9)` 可随时只读观测 RDI0 `SOF`/`EOF`）
   - `VFE_0 + 0x0c18`（`BUS_IRQ0_MASK`）= `0xffffffff`，`+0x0c20`（`BUS_IRQ0_CLEAR`）= `0xffffffff`，`+0x0c30`（`BUS_IRQ_GLOBAL_CLEAR`）= `1`
   - `VFE_0 + 0x2604`（`WM24_IMAGE_ADDR`）= `dst_iova`（如 `0x9f540000`，32 位直写字节物理地址，不右移 8 位）
   - `VFE_0 + 0x2608`（`WM24_FRAME_INCR`）= `3932160`（`0x003c0000`）
   - `VFE_0 + 0x260c`（`WM24_IMAGE_CFG_0`）= `(1536 << 16) | (2560 >> 4)` = `0x060000a0`
   - `VFE_0 + 0x2610`（`WM24_IMAGE_CFG_1`）= `0`
   - `VFE_0 + 0x2614`（`WM24_IMAGE_CFG_2`）= `2560`（`0x00000a00`）
   - `VFE_0 + 0x2618`（`WM24_PACKER_CFG`）= `0`（原始 MIPI RAW10 字节流直通，无需重打包，`.ubwc_regs = NULL` 天然免 UBWC）
   - `VFE_0 + 0x2660`（`WM24_MMU_PREFETCH_CFG`）= `1`，`+0x2664`（`MAX_OFFSET`）= `0xffffffff`
   - `VFE_0 + 0x2638` / `0x263c`（`FRAMEDROP_PERIOD / PATTERN`）= `0` / `1`
   - `VFE_0 + 0x2630` / `0x2634`（`IRQ_SUBSAMPLE_PERIOD / PATTERN`）= `0` / `1`
   - `VFE_0 + 0x2600`（`WM24_CFG`）= `1`（使能 `WM24`；在连续流模式下，每收到一帧 `COMP_GRP_14` 完成位，通过写 `+0x2604` 在槽位 A `0x9f540000` 与槽位 B `0x9f900000` 间切换实现无锁双缓冲 ping-pong）。
2. **打通 `csid_top`（`0x0acb6000`）并复位配置 `CSID_0`（`0x0acb7000`）**：
   - `csid_top + 0x000`（`CSID_TOP_IO_PATH_CFG0(0)`）= **`0x00000101`**
   - `CSID_0` 软硬复位：`+0x00c = 0x11`（`IMMEDIATE | LOCATION_COMPLETE`），`+0x010 = 0x07`（`HW | SW | IRQ`），轮询 `+0x07c & 1`（`RESET_DONE`）后写 `+0x084 = top`、`+0x014 = 1` 清中断。
   - `CSID_0` RDI0 解码通道（仅提取 `VC=0, DT=0x2b` RAW10 负载）：
     - `+0x544`（`RDI0_FRM_DROP_PERIOD`）= `0`
     - `+0x500`（`RDI0_CFG0`）= `(1 << 6) | (1 << 8) | (0xf << 12) | (0x2b << 16) | (0 << 22) | (0 << 27)`，随后置 `BIT(31)` 使能（`0x802bf140`）
     - `+0x510`（`RDI0_CFG1`）= `(1 << 0) | (1 << 2) | (1 << 4) | (0xf << 5) | (1 << 10) | (1 << 15)`（`PACKING_MIPI`）
     - `+0x54c = 0`，`+0x548 = 1`
   - `CSID_0` C-PHY 3-trio 接收前端：
     - `+0x200`（`CSI2_RX_CFG0`）= **`0x01102102`**（`lanes-1 = 2` 对应 3 trios；`lane_assign = 0x0210 << 4`；`phy_sel = (0 + 1) << 20` 选 `CSIPHY0`；`phy_type = 1 << 24` 选 **C-PHY**）
     - `+0x204`（`CSI2_RX_CFG1`）= `1`（开启 ECC 纠错）
     - `+0x018`（`REG_UPDATE_CMD`）= `(1 << 4) | (1 << 20)`（触发 RDI0 RUP + AUP），`+0x504`（`RDI0_CTRL`）= `1`（帧边界恢复接收）。
3. **开启 `CSIPHY0` 与 `IMX766` 流输出**：复用已验证的 `zizhan_csiphy_cphy_enable(..., 3)` 与 `IMX766` `0x0100 = 0x01`。
4. **帧完成判定**：轮询 `CSID_0 + 0x08c` 的 **`BIT(14)`**（`0x4000`）与 `VFE_0 + 0x0c28` 的 **`BIT(14)`**（`0x4000`），并核对 `VFE_0 + 0x2670`（`WM24_ADDR_STATUS_0`）已推进至 `dst_iova + 3932160`（或最后一拍地址）且 `+0x0c64 / +0x0c68 / +0x0c70` 全为 `0`。

---

### 2.5 分辨率档位、内核内存/CPU/功耗/稳定性风险评估

Sony `IMX766` 是一颗 **50MP Quad Bayer（QBC 4×4 同色邻接阵列）** 传感器。对照 `ZizhanImx766Regs.h:9-22` 各硬件输出模式，资源消耗与风险对比如下：

| 传感器模式 | 输出尺寸 | MIPI RAW10 行跨度（16B 对齐） | 单帧体积 | 双缓冲需求 | 现有 `8 MiB` `region23` 兼容性 | 滤色阵列与 CPU 实时处理可行性 |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| **`mode[3]` / `mode[10]`（4:1 像素合并）** | **`2048 × 1536`**（3.15 MP） | `2560 B` | **`3.75 MiB`**（`3,932,160 B`） | `7.50 MiB` | **直接容纳**（`0x9f540000` + `0x9f900000` 共 `7.5 MiB <= 7.75 MiB` 可用空间） | 传感器片内已合并为标准 2×2 Bayer，现有 `zizhan_cam_build_preview_rgba` 仅需 `<2 ms/帧`，支持 30 fps 实时预览 |
| `mode[1]` / `mode[8]`（默认 12.5MP 合并） | `4096 × 3072`（12.58 MP） | `5120 B` | `15.00 MiB` | `30.00 MiB` | **超出 `region23`**（需扩充 DT 保留区并新增 SMMU 映射） | 标准 2×2 Bayer；CPU 解包耗时约 `8–12 ms`，适合单帧静态拍照，不适合常驻预览 |
| `mode[0]` / `mode[7]`（全尺寸 50MP 原片） | `8192 × 6144`（50.33 MP） | `10240 B` | **`60.00 MiB`** | `120.00 MiB` | **超出 `region23` 达 `7.5` 倍** | **输出为 4×4 Quad Bayer 原始阵列**，直接按普通 2×2 去马赛克会产生严重网格伪影；纯 CPU QBC Remosaic 单帧耗时 `>150 ms` 且 C-PHY 符号率飙升 |

**风险结论**：
- **切勿首步上 `8192×6144` 50MP 全尺寸模式**：它会同时引入保留内存重构、SMMU 页表扩容、高速 C-PHY 时序裕量缩窄与 QBC 软件重排四重变量。
- **首步固定采用 `2048×1536`（`3.75 MiB`/帧）**：像素面积等效 `2.0 μm` 融合大像素，进光量与信噪比已是 `OV13B10` 的数倍，且**零内存扩容、零 SMMU 改动、零 ISP 固件依赖**。
- **MMCX 共享域稳定性红线**：`CAM_CC`（`0x0ade0000`）与正在点亮内折屏的 `MDSS / DISP_CC` 共享 `MMCX` 电源轨。任何时候严禁关闭 `MMCX` 顶层电源，下电时仅关闭相机自建的 `ife_0_gdsc`（`0x11004`）及相机专用时钟分支，不动 `PLL0` 被其他活动单元引用的状态。

---

### 2.6 最小安全首步设计（单帧受控 RDI0 探针 + `<1 s` 无感回退 `OV13B10`）

遵循仓库《Probe policy》，设计受启动参数 / sysctl 门控的最小安全首步（默认关闭，置 `zizhan_cam_ife0=1` 启用）：

1. **受控单帧 DMA 探针流程（总耗时预算 `<= 450 ms`，严格 `< 1 s`）**：
   - **Step 1（`~5 ms`）**：映射 `csid_top`（`0x0acb6000`）、`CSID_0`（`0x0acb7000`）、`VFE_0`（`0x0ac62000`）；预先将目标缓冲区 `0x9f540000`（长 `0x3c0000`）填充哨兵魔数 `0xdeadc0de`，刷新 CPU D-Cache。
   - **Step 2（`~15 ms`）**：开启 `titan_top_gdsc` → `ife_0_gdsc`（`0x11004`）→ 锁相 `CAM_CC_PLL3`（`0x3000` `432 MHz`）→ 配置 `csid_clk_src`（`0x13174`）与 `ife_0_clk_src`（`0x11018` `src=6`）→ 开启 `CSID_0` / `IFE_0` 4 个时钟分支（任一轮询超时 `10 ms` 立即跳至 Step 6 回滚）。
   - **Step 3（`~40 ms`）**：按已验证序列上电 `IMX766` + `RumbaS4H` OIS 居中 + `DW9800V` AF 归位，核对芯片 ID `0x0766`。
   - **Step 4（`~20 ms`）**：配置 `VFE_0 WM24`（单帧落盘至 `0x9f540000`，`FRAMEDROP_PATTERN = 1`）→ 写 `csid_top + 0x000 = 0x101` → 复位配置 `CSID_0 RDI0`（`VC=0, DT=0x2b`）→ 启动 `CSIPHY0` 3-trio C-PHY → 写 `IMX766` `mode[3]`（若首帧仍报 `UNMAPPED_VC_DT` 且无 `VC=0` 长包，支持由 `zizhan_cam_ife0=2` 切换对照 `mode[10]` 单 VC 表）并置 `0x0100 = 0x01`。
   - **Step 5（最多轮询 `180 ms`，每 `2 ms` 一次）**：等待 `VFE_0 + 0x0c28 & BIT(14)` 且 `CSID_0 + 0x08c & BIT(14)`。无论成功或超时，一次性快照打印**黄金诊断寄存器组**：
     - `CSID_0`：`0x7c`（`TOP_IRQ`）、`0x8c`（`BUF_DONE`）、`0x9c`（`RX_IRQ`）、**`0x210`（`UNMAP_LONG_PKT_HDR_0`）**、`0x240`（`TOTAL_PKTS`）、`0xec`（`RDI0_IRQ`）；
     - `VFE_0`：`0x48`（`TOP_IRQ1` SOF/EOF）、`0xc28`（`BUS_IRQ0`）、`0xc64`（`CCIF_VIOLATION`）、`0xc68`（`OVERFLOW`）、`0xc70`（`IMAGE_SIZE_VIOLATION`）、**`0x2670`（`WM24_ADDR_STATUS_0`）**。
   - **Step 6（逆序停机与无感回退，`~25 ms`）**：
     - 若判定 `PASS`（`WM24_ADDR_STATUS_0` 完整走完 `3,932,160 B`、零违规溢出、缓冲区非全 0/非哨兵且 Bayer 统计有效）：保持 `IFE_0` 管线进入双缓冲常驻流服务（`0x9f540000` / `0x9f900000` 交替）。
     - 若任意步骤超时或异常（记录 `FAIL` 原因码与寄存器快照，绝不 Panic）：立即按严格逆序关闭 `IMX766 0x0100=0` → `VFE_0 WM24 0x2600=0` → `CSID_0 0x504=0, 0x500&=~BIT(31)` → 恢复 `csid_top + 0x000 = 0x1` → 关 `IFE_0/CSID_0` 分支并将 `0x11018/0x13174` 切回 XO → 关 `PLL3` → 收起 `ife_0_gdsc` → 下电 `IMX766` 电源轨，**随即无缝调用现有已验证的 `OV13B10`（`CSIPHY3 + CSID_LITE_0 + VFE_LITE_0`）开流路径**。总切换延迟 `< 450 ms`，上层 App 不断流、不报错。

---

## 三、调研范围 2：原厂系统 `Camera.app`（`CAMApplication`）启动 ~267 ms `SIGSEGV` 根因与 `FigCapture` 最小兼容评估

### 3.1 启动阶段精确调用链还原（基于 `Camera.app` 二进制与 `22H374` DSC 反汇编）

在历史实验 `cam-stock-1`（对应进度记录 `docs/progress/2026-11-27-unattended-sleep-ipa-camera.md:83-85`）中，系统原厂 `/Applications/Camera.app/Camera` 启动后无需权限弹窗（系统应用自带相机 TCC 授权），但在 **~267 ms** 处因 `SIGSEGV` 退出。

通过对本机提取的 `22H374` `Camera.app/Camera` 可执行文件及 `$ZIZHAN_SRC/work/dsc-22H374` 中的私有框架 `CameraUI.framework`、`AVFCapture.framework`、`CMCapture.framework` 进行指令级反汇编，完整还原其 0–267 ms 双线程并发调用链如下：

1. **进程入口（主线程，`0 ms`）**：
   - `Camera` 主程序入口 `0x1000018bc` 直接跳转调用 `CameraUI` 导出函数 **`_CAMApplicationMain`（`0x1ddb6ba78`）**。
2. **UI 启动前抢先预热（`0–50 ms`，异步派发至 `session-queue`）**：
   - `_CAMApplicationMain` 在 `0x1ddb6babc` 处**先于 `UIApplicationMain` 执行 `+[CAMCaptureEngine preheatCaptureResources]`（`0x1ddb6bb24`）**，创建串行队列 `"com.apple.camera.capture-engine.session-queue"` 并异步投递三个预热闭包：
     - `__prewarmAVCaptureSession`（`0x1ddb6bbf4`）：分配真实 `AVCaptureSession` 实例；
     - `____prewarmAudioVideoDeviceTypes_block_invoke`（`0x1ddb6fbbc`）：调用 `_AVGestaltGetBoolAnswer`（`0x1a067ac84`）查询硬件多摄拓扑；
     - `____prewarmAudioVideoDevices_block_invoke`（`0x1ddb6fde0`）：在 `0x1ddb6fe84` 调用 `+[AVCaptureDeviceDiscoverySession discoverySessionWithDeviceTypes:mediaType:0 position:0]`。此时 `userland/zizhan-avcapture18.h:1580-1620` 的兼容层返回了我们合成的 **`PongZizhanCaptureDevice18`** 对象，预热闭包将其缓存进全局数组，并在 `0x1ddb6ff9c` 调用 `+[AVCaptureDeviceInput deviceInputWithDevice:error:]` 生成 `PongZizhanCaptureInput18`（注意：该桩类直接继承 `NSObject`，并非真实 `AVCaptureDeviceInput` 子类）。
3. **UIKit 启动与子系统装配（`50–267 ms`，主线程 ↔ `session-queue` 汇合）**：
   - `UIApplicationMain` 拉起 `CAMApplication` 与 `CAMApplicationDelegate`；
   - `-[CAMApplicationDelegate application:didFinishLaunchingWithOptions:]`（`0x1ddb6bc98`）实例化 **`[[CAMSubsystems alloc] initWithLaunchOptions:]`（`0x1ddc8bd0c`）**，依次构建：
     1. `+[CAMCaptureCapabilities capabilities]` → `-[CAMCaptureCapabilities initWithHostProcess:0]`（`0x1ddcafcb0`）：连调 48+ 项 `_AVGQCapture*` 设备能力查询（内部走 `_AVGestaltGetDeviceFeatures` `0x1a068b124` → `+[FigCaptureCameraParameters sharedInstance]` `0x1a46a0000` → `_FigCaptureGetModelSpecificName` `0x1a463d350` 与 `_FigCaptureSourceRemoteCopyCaptureSources` `0x1a4670168` 向 `cameracaptured` 请求远端 `FigCaptureSource` 列表，因无 Apple H13/H14 ISP 驱动返回空集）；
     2. `-[CAMCaptureController initWith...]` → **`-[CAMCaptureEngine initWithPowerController:captureController:options:]`（`0x1ddd01748`）**；
     3. `CAMViewfinderViewController`（`0x1ddc0440c`）与 `[window makeKeyAndVisible]`（`0x1ddb6bf54`）。

---

### 3.2 导致 ~267 ms `SIGSEGV` 与取景阻断的四重根因定位

当前 `userland/zizhan-avcapture18.h` 之所以能让微信、支付宝、扫码器与自研测试相机稳定运行（`CAM-03`），是因为第三方 App 只调用公开的 `AVCaptureDevice` / `AVCaptureSession` / `AVCaptureVideoDataOutput` / `AVCaptureVideoPreviewLayer` API。而原厂 `CameraUI` 与 `AVFCapture` 深度共享私有内部状态，反汇编定位出以下 **4 个必崩/必断卡点**：

#### 根因 A（直接击穿公有 Hook）：`setControlsDelegate:queue:` 直调私有 `_commitConfiguration` 进入真实 `FigCaptureSession` 建图
- 在 `-[CAMCaptureEngine initWithPowerController:captureController:options:]` 的 `0x1ddd01a8c` 处，引擎对预热好的 `AVCaptureSession` 调用了 iOS 18 相机控件接口 **`-[AVCaptureSession setControlsDelegate:queue:]`（`0x1a06a8454`）**。
- 反汇编 `AVFCapture` `0x1a06a84f4 .. 0x1a06a8560` 可见，该方法**没有调用公开的 `beginConfiguration` / `commitConfiguration`**（即完全绕过了 `zizhan-avcapture18.h:1625-1626` 的 Method Swizzling！），而是直接发送内部私有消息 **`-[AVCaptureSession _beginConfiguration]`** 与 **`-[AVCaptureSession _commitConfiguration]`（`0x1a0693c98`）**！
- `_commitConfiguration` 随即进入真实 **`-[AVCaptureSession _buildAndRunGraph:]`（`0x1a0693f70`）** → `_updateDeviceActiveFormatsAndActiveConnections`（`0x1a067f938`）→ `_createFigCaptureSession`（`0x1a06aae88`），直接遍历会话对象并尝试与 `cameracaptured` 建立底层 `FigCaptureSession` 图。

#### 根因 B（直接触发 `SIGSEGV` 空指针解引用）：`PongZizhanCaptureDevice18` 的 `_internal == NULL`、`activeFormat == nil` 与 `FigBaseObject` C 虚表解引用
- 在 `userland/zizhan-avcapture18.h:1229-1259` 中，合成设备 `PongZizhanCaptureDevice18` 动态注册为 `AVCaptureDevice` 的子类，但初始化时跳过 `-[AVCaptureDevice initSubclass]` 而直接调用了 `[NSObject init]`。因此其对象头偏移 `+0x08` 处的 **`AVCaptureDeviceInternal *_internal` 指针恒为 `NULL`**，且 `formats` 返回 `@[]`、`activeFormat` 返回 `nil`（`zizhan-avcapture18.h:1267-1268`）。
- 当 `CAMCaptureEngine` 与 `-[CAMCaptureEngineDevice initWithEngine:captureDevice:]`（`0x1ddb77dec`）接管预热阶段拿到的 `PongZizhanCaptureDevice18` 后：
  1. 在格式选型路径 `-[CAMCaptureEngineDevice _highestQualityDeviceFormatForVideoConfiguration:videoEncodingBehavior:enableProResVideo:wantDolbyVision:]`（`0x1ddbdc6a4`）与上下文同步路径 `-[CAMCaptureEngine _updateContext:]`（`0x1ddb76b6c`）中，`CameraUI` 取出 `[device activeFormat]` → `[format formatDescription]`（均为 `NULL`），**未经判空直接传入 CoreMedia 纯 C 函数 `_CMVideoFormatDescriptionGetDimensions(CMVideoFormatDescriptionRef desc)`（调用点 `0x1ddd7aed8`）**，解引用 `NULL` 结构体偏移立即触发 **`SIGSEGV`（`KERN_INVALID_ADDRESS` near `0x0`）**！
  2. 同时，任何未被 `PongZizhanCaptureDevice18` 逐一重写的 `AVCaptureDevice` 父类方法一旦被 `CameraUI` 调用，都会读取 `[self->_internal ...]`（`ldr x8, [x0, #0x8]`），或取出底层 `FigCaptureSourceRef` 执行 **`FigBaseObjectGetVTable`（`AVFCapture` `0x1a067ae20`：`ldr x8, [x0, #0x8]; ldr x4, [x8, #0x30]; br x4`）**；哪怕伪造一个空壳 `AVCaptureDeviceFormat` 子类，其父类方法（如 `0x1a067acc8`）也会立即解引用 `[format->_internal figCaptureSourceFormat]`（`+0x8`）触发 `SIGSEGV`。

#### 根因 C（iOS 18 新增相机控制崩溃点）：`AVCaptureSystem*` 硬件控件初始化断言与 KVO 异常
- 反汇编 `-[CAMCaptureEngineDevice initWithEngine:captureDevice:]`（`0x1ddb77eb4 .. 0x1ddb77f90`）显示，iOS 18 的 `CameraUI` 无条件为每个摄像头设备创建三个系统级相机控制对象：
  - **`-[AVCaptureSystemZoomSlider initWithDevice:]`（`0x1a073d338`）**：在 `[device activeFormat]` / `systemRecommendedVideoZoomRange` 上读取缩放区间并向 `"videoZoomFactor"` 注册底层状态监听；
  - **`-[AVCaptureSystemExposureBiasSlider initWithDevice:]`（`0x1a0732134`）**：在 `0x1a07321b0` 处读取 `[device minExposureTargetBias]` 与 `[device maxExposureTargetBias]`——由于 `PongZizhanCaptureDevice18` 未重写这两个方法，父类 `AVCaptureDevice`（`0x1a06fa868`）因 `_internal == NULL` 返回 `0.0f`，命中 `0x1a07321cc` 的 `fcmp s0, #0.0` 检查，直接抛出 **`NSInvalidArgumentException`（不支持曝光补偿）** 终止进程；
  - **`-[AVCaptureSystemLensSelector initWithDevice:action:]`（`0x1a06dd26c`）**：查询虚拟多摄切换焦点表。

#### 根因 D（即便越过启动后的取景与拍照壁垒）：`IOSurface` 预览帧通知与 `AVCapturePhotoOutput` 全套私有管线
- 即使把上述 A/B/C 全部打桩绕过，`CAMPreviewView`（`0x1ddb73eec`）与 `CAMCaptureEngine` 并不像第三方 App 那样仅靠 `CALayer.contents = CGImageRef` 就能驱动完整状态机：
  - 它监听私有通知 `_AVCaptureVideoPreviewLayerDidStartRunningNotification` 与 `_AVCaptureOutputNotificationInfoVideoPreviewFrameSurface`（强依赖真实 `IOSurfaceRef` 句柄做首帧消隐动画、切换模糊过渡与网格测光，而当前 zizhan 内核侧 `AppleIOSurface` selector 46 仍未实现）；
  - 它强依赖 `AVCapturePhotoOutput`（`AVCaptureResolvedPhotoSettings`、RAW/HEIF 回调状态机）、`AVCaptureVideoThumbnailOutput`（实时滤镜缩略图流）、`AVCaptureMetadataOutput`（人脸/二维码框）以及 `ACTFramework`（全景合成），缺任一环节都会卡死在黑屏遮罩（blur shield）或快门灰置状态。

---

### 3.3 补齐原厂 `Camera.app` `FigCapture` 桩的工作量评估与取舍建议

若要通过伪造底层/中层桩让原厂 `CameraUI` 状态机真正进入可交互取景页，至少需要补齐以下 **5 层私有 ABI 桩（合计约 `1,500–2,500+` 行高脆弱度代码）**：

1. **会话私有内部路径拦截（`~250` 行）**：Hook `-[AVCaptureSession _beginConfiguration]`、`_commitConfiguration`、`_buildAndRunGraph:`、`setControlsDelegate:queue:`、`addConnection:`、`canAddConnection:`，并把 `PongZizhanCaptureInput18` 改为真实 `AVCaptureDeviceInput` 内存布局兼容类。
2. **合成 `AVCaptureDeviceFormat` + 真实 `CMVideoFormatDescriptionRef` 桩（`~350` 行）**：使用 `CMVideoFormatDescriptionCreate(NULL, kCVPixelFormatType_32BGRA, width, height, NULL, &desc)` 构造非空 `CMFormatDescriptionRef`，并重写 `AVCaptureDeviceFormat` 超过 35 个被 `CAMCaptureEngineDevice` 调用的属性（`videoSupportedFrameRateRanges`、`systemRecommendedVideoZoomRange`、`isPhotoFormat`、`supportedMaxPhotoDimensions`、`isVideoBinned` 等，漏掉任何一个都会落回 `_internal == NULL` 触发 `SIGSEGV`）。
3. **补全 `PongZizhanCaptureDevice18` 40+ 个硬件控制属性与 KVO 兼容（`~350` 行）**：补齐 `minExposureTargetBias`（如 `-4.0f`）/ `maxExposureTargetBias`（`+4.0f`）、`videoZoomFactor`（`1.0`）、`minAvailableVideoZoomFactor` / `maxAvailableVideoZoomFactor`、`isSubjectAreaChangeMonitoringEnabled`、`focusPointOfInterest`、`ISO`、`exposureDuration`、`lensPosition` 等，满足 `AVCaptureSystemZoomSlider` / `ExposureBiasSlider` 校验。
4. **`CAMCaptureCapabilities` / `_AVGestalt` 特征裁剪（`~250` 行）**：拦截 `CAMCaptureCapabilities` 或 `_AVGestaltGetBoolAnswer`，逐项关停 Live Photo、电影模式、慢动作、全景、深度人像、ProRAW、ProRes、前后同录等无硬件支撑的模式页签，防止用户滑动模式拨盘立即崩溃。
5. **输出管线桩与首帧解锁（`~500–800` 行）**：实现合成 `AVCapturePhotoOutput`（构造私有 `AVCapturePhoto` 与 `AVCaptureResolvedPhotoSettings` 触发快门回调）、`AVCaptureVideoThumbnailOutput` 空桩，并介入 `CAMViewfinderViewController` 解除首帧 `IOSurface` 模糊遮罩。

#### 性价比裁决
- **保持并打磨第三方 `AVCaptureSession` 生态（推荐主线）**：当前 `userland/zizhan-avcapture18.h` 仅用约 `500` 行干净的公有 API 层适配，就已经稳定驱动微信视频/扫一扫、支付宝扫码、系统级二维码识别与测试相机；一旦完成 **调研范围 1（`IMX766` → `IFE_0` RDI0）**，整个第三方应用生态立即零改动获得 1/1.56" OIS 主摄画质提升。
- **放弃 `FigCapture` 深水区私有桩**：投入 `2,000+` 行逆向私有桩只能服务 `Camera.app` 一个进程，对微信/支付宝/FaceTime 零帮助，且完全绑死 `22H374` DSC 内部方法签名。
- **若确实需要点击桌面原厂「相机」图标可用（低成本替代路径）**：既然 `Camera` 主程序在 `0x1000018bc` 只做了一件事——调用 `_CAMApplicationMain`，未来若需要桌面原厂图标可用，只需在 `ui_compat18` 中当 `bundleIdentifier == "com.apple.camera"` 时拦截 `_CAMApplicationMain`，直接调用标准 `UIApplicationMain` 挂载一个 200 行以内的纯公有 `UIKit + AVCaptureSession + AVCaptureVideoPreviewLayer + 相册保存` 极简相机界面即可，既完全规避 `CameraUI`/`FigCapture` 崩溃链，又零维护负担。

---

## 四、一手源码、实机设备树、实验日志与 DSC 符号引用索引

### 1. 本仓库源码与进度记录
- `drivers/PongPower/ZizhanCamStream.h:358-560`：`IMX766`（`0x1a`）+ `RumbaS4H` OIS（`0x24`）+ `DW9800V` AF（`0x0c`）+ `CSIPHY0` 3-trio C-PHY 上电点亮及自动回退 `OV13B10` 现有实现。
- `drivers/PongPower/ZizhanCamIsp.h:36-142,221-435`：`CAM_CC_PLL0`、`CSIPHY` D-PHY/C-PHY、`CSID_LITE_0` 与 `VFE_LITE_0` 寄存器编程序列。
- `drivers/PongPower/ZizhanCamCapture.h:28-38`：`CAM_CC`、`CSID_LITE_0`、`VFE_LITE_0` MMIO 映射及 `SmmuCamCtx`（`SID 0x0800, mask 0x0460` → `0x9f500000..0x9fd00000` `8 MiB` 保留区）。
- `drivers/PongPower/ZizhanImx766Regs.h:9-22,81-114`：`zizhan_sunny_imx766_wide_i` 14 组传感器模式注释、`kZizhanImx766Mode2048x1536`（含 `0x3800..0x390b` 多 VC/DT 配置）与 `RumbaS4H` 居中寄存器表。
- `userland/zizhan-avcapture18.h:1229-1655`：`PongZizhanCaptureDevice18`、`PongZizhanCaptureInput18` 与 `AVCaptureSession` 公有 API 兼容层实现。
- `docs/research/2026-11-19-camera-feasibility.md`、`docs/progress/2026-11-27-tier2-campaign.md:61-65`、`docs/progress/2026-11-27-unattended-sleep-ipa-camera.md:83-85`、`docs/progress/2026-11-28-outer-cover-and-cam04-host.md`。

### 2. 本机实机设备树与实验日志（`$ZIZHAN_SRC`，不入库）
- `$ZIZHAN_SRC/work/camera-dt/zizhan-live.dts:27057-27063,27907-28004`：SM8475 `msm_cam_smmu_ife`、`csid_top@acb6000`、`qcom,csid680_110@acb7000`、`qcom,vfe680_110@ac62000` 真实物理地址、中断号与时钟绑定。
- `$ZIZHAN_SRC/work/camera-dt/bins/com.qti.sensormodule.zizhan_sunny_imx766_wide_i.bin`：小米 MIX Fold 2 原厂主摄 CamX 模组二进制参数表。
- 实机串口/ramoops 日志 `compat-cam-2.klog.txt`（`IMX766` ID `0x0766`、`ois_rc=0(done=7)`、`rx_irq=0x400077`）与 `cam-stock-1.klog.txt`（原厂 `Camera.app` 启动实验）。

### 3. 上游 Linux 主线与 Qualcomm SM8475 `camera-kernel` 参考源码
- Linux 主线 `torvalds/linux`（v6.14+）：
  - `drivers/clk/qcom/camcc-sm8450.c` & `include/dt-bindings/clock/qcom,sm8450-camcc.h`：`cam_cc_pll3`（`0x3000`）、`cam_cc_ife_0_clk_src`（`0x11018`，`parent_map_2`）、`ife_0_gdsc`（`0x11004`）、`csid_clk_src`（`0x13174`）及各 CBCR 偏移；
  - `drivers/media/platform/qcom/camss/camss-csid-680.c`：`CSID_TOP_IO_PATH_CFG0`（`+0x000 = 0x101`）、`BUF_DONE_IRQ_STATUS_RDI_OFFSET`（Lite `1` vs Full `14`）、RDI0 序列；
  - `drivers/media/platform/qcom/camss/camss-vfe-680.c`：Full `VFE_680` Bus 公共偏移 `+0xc00`、`RDI_WM(0) = 24`（`+0x2600`）、无全局复位直通序列；
  - `arch/arm64/boot/dts/qcom/sm8450.dtsi` vs `sm8250.dtsi`：核实 `0xacaf000` 属于 SM8250 `vfe0` 而非 SM8450/SM8475。
- Qualcomm SM8475 `techpack/camera`（`camera-kernel`，参考 `Pzqqt/android_kernel_xiaomi_marble` 分支 `13`）：
  - `drivers/cam_isp/isp_hw_mgr/isp_hw/ife_csid_hw/cam_ife_csid680.h`、`cam_ife_csid680_110.h`、`cam_ife_csid_lite680_110.h`、`cam_ife_csid_hw_ver2.c`：`CSI2_RX_IRQ_STATUS` 位定义、`BIT(22) ERROR_UNMAPPED_VC_DT`、`0x210 CAP_UNMAP_LONG_PKT_HDR_0` 与 `need_top_cfg` 差异；
  - `drivers/cam_isp/isp_hw_mgr/isp_hw/vfe_hw/vfe_bus/cam_vfe_bus_ver3.c`、`cam_vfe_bus_ver3.h`、`vfe17x/cam_vfe680.h`、`cam_vfe680_110.h`：`BUS Client 24 RDI0`（`0x2600`、`COMP_GRP_14`、`.ubwc_regs = NULL`、`MID = 18`）硬件描述表。

### 4. iPadOS 18.7.10（`22H374`）二进制与 DSC 关键符号地址
- `/Applications/Camera.app/Camera`：`0x1000018bc`（`bl _CAMApplicationMain`）。
- `CameraUI.framework`（`$ZIZHAN_SRC/work/dsc-22H374`）：
  - `_CAMApplicationMain`：`0x1ddb6ba78`（`0x1ddb6babc` 调用 `+[CAMCaptureEngine preheatCaptureResources]` `0x1ddb6bb24`）；
  - `____prewarmAudioVideoDevices_block_invoke`：`0x1ddb6fde0`（`0x1ddb6fe84` 枚举设备、`0x1ddb6ff9c` 创建 `AVCaptureDeviceInput`）；
  - `-[CAMApplicationDelegate application:didFinishLaunchingWithOptions:]`：`0x1ddb6bc98` → `-[CAMSubsystems initWithLaunchOptions:]`：`0x1ddc8bd0c`；
  - `-[CAMCaptureCapabilities initWithHostProcess:]`：`0x1ddcafcb0`；
  - `-[CAMCaptureEngine initWithPowerController:captureController:options:]`：`0x1ddd01748`（`0x1ddd01a8c` 调用 `setControlsDelegate:queue:`）；
  - `-[CAMCaptureEngineDevice initWithEngine:captureDevice:]`：`0x1ddb77dec`（`0x1ddb77eb4..0x1ddb77f90` 创建 `AVCaptureSystem*` 控件；`0x1ddbdc6a4` 格式选型；`0x1ddd7aed8` 调用 `_CMVideoFormatDescriptionGetDimensions`）；
  - `-[CAMPreviewView initWithFrame:]`：`0x1ddb73eec`。
- `AVFCapture.framework` & `CMCapture.framework`（`$ZIZHAN_SRC/work/dsc-22H374`）：
  - `-[AVCaptureSession setControlsDelegate:queue:]`：`0x1a06a8454` → `-[AVCaptureSession _commitConfiguration]`：`0x1a0693c98` → `-[AVCaptureSession _buildAndRunGraph:]`：`0x1a0693f70` → `_createFigCaptureSession`：`0x1a06aae88`；
  - `-[AVCaptureSystemZoomSlider initWithDevice:]`：`0x1a073d338`；
  - `-[AVCaptureSystemExposureBiasSlider initWithDevice:]`：`0x1a0732134`（`0x1a07321cc` `minExposureTargetBias == 0.0` 异常检查）；
  - `-[AVCaptureSystemLensSelector initWithDevice:action:]`：`0x1a06dd26c`；
  - `_FigCaptureSourceRemoteCopyCaptureSources`：`0x1a4670168`；`+[FigCaptureCameraParameters sharedInstance]`：`0x1a46a0000`。
