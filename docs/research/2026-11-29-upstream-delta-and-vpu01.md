# Phase 3 一手源码调研：上游/兄弟项目增量巡检与 `VPU-01`（Iris2 硬件视频解码）可行性及首步设计

- **调研日期**：`2026-11-29`（UTC+8，纯主机只读源码/二进制/设备树核查，未修改内核或用户态代码，未触碰 `out/video-8` 与手机）
- **基线提交**：`wip/2026-11-17-audio-sensors` @ `fcabc45`（已合入 `main` `a05159d` 默认化配置及 `OUTER-04`/`OUTER-05`/`CAM-04`/`DBG-01` 主机实现）
- **适用范围**：Xiaomi MIX Fold 2（`zizhan`，SM8475）· iPadOS `18.7.10`（`22H374` / Darwin `24.6.0` / `xnu-11417.140.69`）

---

## 0. 一句话结论与 Phase 3 推荐推进排序

**一句话结论**：接完 `video-8` 在场终验与 `M3` 双启动预演后，**最值得最先落地的是「上游 3 项高价值低风险补丁定向吸收（Mesa 沙盒 `sysctl` 防 `WebKit.GPU` `OODMEM` + `AdrenoMetal` 失败 CB 同步与紧凑描述符池 + `diting` 同平台 12 GiB 内存求交/键盘防冻）」，紧接着立刻启动「`VPU-01`（SM8475 Iris2 `PAS 9` + HFI Gen2 + 内核 `AppleVideoToolboxParavirtualizationDriver`）最小安全握手探针」，而将「主摄 `IMX766` 迁往完整 `IFE_0` 与原厂 `Camera.app` `FigCapture` 适配」排在第三顺位。**

### 三条候选主线量化对比与排序依据

| 推荐顺位 | 候选方向 | 用户可见收益 | 核心发现与工程复杂度 | 系统卷/分区侵入度 | 功耗与内存风险 | 建议动作 |
| --- | --- | --- | --- | --- | --- | --- |
| **第 1 顺位（P0）** | **上游高价值补丁 cherry-pick**（Mesa `HW_MEMSIZE` + `AdrenoMetal` 同步/瘦身 + `diting` 12 GiB/键盘修复） | 直接消除 `WebKit.GPU`/严格沙盒 `heap.size=0` 导致的网页视频/WebGL `OODMEM`，修复 QQ（ANGLE）死锁与 Chromium/Dawn 渲染缺口，释放 `~1.5–2 GiB` 额外高地址 RAM | **低（0.5–1 天主机闭环）**：补丁边界极窄（50–250 行级），主要位于用户态 `patches/mesa/`、`drivers/PongMetal/` 与 `0001` 启动内存表 | **零分区写入**；GPU 库可通过 `os-trial-edit.py` 增量更新，内核改动仅走 `fastboot boot` | 显著**降低**第三方容器描述符池内存占用并扩充物理页余量，为后续 `VPU-01` 铺路 | `video-8` 合入 `main` 后作为 Phase 3 第一批纯主机快赢批次落地 |
| **第 2 顺位（P1）** | **`VPU-01`：SM8475 Iris2 硬件视频解码**（`vidc@aa00000` + `PAS 9` + `VtParavirt`） | Safari 在线视频、系统相册、B 站/抖音/微信视频号等全系统 H.264/HEVC 硬解，显著降低视频播放 CPU 占用与机身发热 | **中（探针 1 天，全链路 3–5 天）**：本轮一手反汇编证实 `22H374` 原厂内置 `VideoToolboxParavirtualizationSupport` 且 `Sandbox.kext` 原生放行其 UserClient，叠加本机自研 `MiniIOSurface` 与 `UniXNU-sheng` `QcomIris`（HFI Gen2 约 90% 通用）无需从零造轮子 | **零系统卷改动**！纯内核驱动 + RAM 启动即可生效，关闭开关自动无感回退苹果软解 `VCPAVC/VCPHEVC` | 若照搬 `sheng` 永久锁死 `mmcx/mxc` 投票会破坏 `<1 W` 深睡，且 4K DPB 需 `150–440 MiB`；须按本文 §2.3 做动态电源门控与 `1080p` 首期封顶 | 接手机跑 `video-8` 时顺手只读拉取 `vpu20_4v` 固件，随后先跑本文 §2.4 的只读/无副作用 `SYS_INIT` 握手探针（`zizhan_vpu_probe=2`） |
| **第 3 顺位（P2）** | **`CAM-05`：主摄 `IMX766` 完整 `IFE_0` 管线 + 原厂 `Camera.app`（`FigCapture`）** | 解锁 `IMX766` 物理直出像素（替代当前主摄位自动回退 `OV13B10` 裁切流）及系统自带相机图标可用 | **高（1–2 周+）**：第三方扫码/拍照已由 `CAM-03`/`CAM-04` `960×720` 软 ISP 满足；`IFE_0`（`0xacaf000`）Spectra 680 C-PHY 3-trio 解包无现成主线 SM8475 模板，`ISP.mediacapture` 亦需逆向对齐 `22H374` `CMCapture` vtable | **需挂载/改写系统层**（`/System/Library/MediaCapture` 与 `cameracaptured` 插件注入 + ADT `/arm-io/isp` 节点） | C-PHY/IFE 高速时钟与双 VFE DMA 若漏关将影响待机功耗 | 待 P0 补丁与 P1 `VPU-01` `1080p` 硬解闭环后再立项单攻 |

---

## 1. 范围 1：上游与兄弟项目近期增量巡检（截至 2026-11-29）

### 1.1 `upstream`（`Chengdong-Yu/UniXNU-pong`）状态变化与本机 `$ZIZHAN_SRC` 基线核对

1. **上游 `Chengdong-Yu/UniXNU-pong` 仓库架构拆分事实**：
   - 执行 `git fetch upstream`（`https://github.com/Chengdong-Yu/UniXNU-pong.git`）与 `gh api repos/Chengdong-Yu/UniXNU-pong` 均返回 **HTTP `404 Not Found`**：原作者在 `2026-11-02` 至 `2026-11-11` 期间将原单体仓库拆分为 13 个独立组件仓库（`Chengdong-Yu/pong-{adreno,adreno-metal,metal,power,arm-cpu,arm-dt-platform,darwin-boot24,ufs,usb,wifi,ram-block,software-aes,apple-keystore-state,baseband,boot-capture}`）后，已将原单体 `UniXNU-pong` 设为私有或下线。
   - 本仓库 `remotes/upstream/main` 保留了拆分前最后一次公开提交 `941aa2de07615a55d487f8f93188ff751ea8436a`（`2026-11-02`）；对比 `feeds.toml` / `unixnu.lock` 当前固定的 `f62243e56a30472deed9112631b2480ab461df3e`，两者之间的运行时修复（`a6a8a7f8ae49590412a5bc30bf996383f2fbdbb9` GPU 帧同步与 PAC 预备、`5c21a29b72e9e6f5e2c5a8f87cb490d9e4edab58` App cryptex alias 安装）此前已在 `zizhan` 演进过程中核对或覆盖；而 `2026-11-11` 新公开的 3 个 `native22G100` 组件仓库（`pong-software-aes`、`pong-apple-keystore-state`、`pong-baseband`）见下表评估。
2. **本机 `$ZIZHAN_SRC` 本地参考检出陈旧度核对**：
   - 经只读核查，本机 `$ZIZHAN_SRC` 下的外部参考目录仍停留在 10 月底至 11 月初快照，**尚未拉取 11 月中下旬 GitHub 上游增量**：

| 本地目录（相对于 `$ZIZHAN_SRC`） | 本地 HEAD SHA（日期） | 远端仓库与 `2026-11-29` 最新 HEAD SHA | 差距说明 |
| --- | --- | --- | --- |
| `sheng` | `08cde20edc32`（`2026-10-26`） | `UniXNU/UniXNU-sheng` @ `279a5668eb4268dfbdc4f9ec607c4edb84263460`（`2026-11-29`） | **落后约 1 个月**；本地不含 `drivers/QcomIris`（`VtParavirt`/`VtHost`）、睡眠恢复、双电芯修复与 M4.8–M5.0 GPU 优化 |
| `UniXNU` / `UniXNU-pin` | `40d21cc65171`（`10-28`）/ `0fc0fc1f9ddd`（`10-27`） | `UniXNU/UniXNU` @ `47657585ad2b357de7d544e7bd94057d0cef6c13`（`2026-11-29`） | 本地落后 `798+` 提交；不含 `patches/mesa/mesa-darwin-os-misc-sysctl.patch` 与新版组件锁 |
| `UniXNU-pong` | `db132965b075`（`2026-10-28`） | 单体仓已 `404`；组件仓最新 `2026-11-11` | 本仓库 `remotes/upstream/main`（`941aa2de0761`）已比 `$ZIZHAN_SRC/UniXNU-pong` 更新 |
| `uefi-pong` / `uefi-zizhan` | `87c10fd77037`（`10-28`）/ `61cad54cff92`（`11-23`） | `Chengdong-Yu/uefi-pong` @ `997ae23d4ef5`（`2026-11-07`） | `uefi-pong` 11-07 仅为 `Mu_Basecore`/`Binaries`/`Silicium-ACPI` 子模块常规 bump，`uefi-zizhan` 已含 M3 双启动看门狗与 `>4 GiB` Android magic 修复 |

### 1.2 上游、组织组件与兄弟项目增量可复用清单（2026-11 中下旬）

| 编号 | 领域 | 来源仓库与精确提交 SHA | 核心路径 | 解决什么痛点 | 对 `zizhan` 适配成本与风险 | 建议优先级 |
| --- | --- | --- | --- | --- | --- | --- |
| **U-01** | GPU / WebKit | [`UniXNU/UniXNU` @ `edbf64a4ab98c83600797c5803b76dccf0125fd2`](https://github.com/UniXNU/UniXNU/commit/edbf64a4ab98c83600797c5803b76dccf0125fd2)（`2026-11-28`） | `patches/mesa/mesa-darwin-os-misc-sysctl.patch`（`src/util/os_misc.c`、`tu_knl_darwin.cc`） | Darwin 严格沙盒（如 `com.apple.WebKit.GPU`）下 `sysconf(_SC_PHYS_PAGES)` 失败返回 `0`，与本机 `patches/mesa/0001-pong-scoped-gpu-heap.patch` 的 `MIN2(tu_get_system_heap_size, info->va_size)` 叠加会导致 Vulkan `heap.size == 0` 报 `VK_ERROR_OUT_OF_DEVICE_MEMORY`；改走 `sysctl(CTL_HW, HW_MEMSIZE)` 兜底 | **极低成本 / 极低风险**：仅约 25 行用户态 Mesa 补丁，保留本机 `MIN2(..., info->va_size)` 上限即可兼容 | **P0** |
| **U-02** | GPU / 第三方容器兼容 | [`UniXNU/AdrenoMetal` @ `e14b5d02e8155cc1e16d2bdd83f1619ba18fcbba`](https://github.com/UniXNU/AdrenoMetal/commit/e14b5d02e8155cc1e16d2bdd83f1619ba18fcbba) + [`8ae847d826014e0b73fbc8bce201d900531be8f2`](https://github.com/UniXNU/AdrenoMetal/commit/8ae847d826014e0b73fbc8bce201d900531be8f2)（`2026-11-29`） | `NativeBridgeMetalFrontend.mm`、`bridge/patches/0014-runtime-m65-compact-descriptor-pool-and-slabs.patch` | 1. 修复失败 CommandBuffer 未触发 `scheduledHandlers` 导致 QQ 等基于 ANGLE-on-Metal 应用同步死锁，并补齐迟到注册 handler 的异步补发；<br>2. 纹理视图记录 `parentRelativeLevel/Slice`；<br>3. 将 `m2v` 描述符数组（`TEXTURES 65536→16384`、`LEVEL_ELEMENTS 65536→4096`、`SAMPLERS 4000→2000`）与 Slab 紧凑化，显著降低多容器并发驻留内存 | **低成本 / 低风险**：本机 `drivers/PongMetal/NativeBridgeMetalFrontend.mm:1115` 当前仍为旧版同步数组追加（已完成态注册会漏调），可精准移植前端逻辑与 `m2v` 常量补丁 | **P0** |
| **U-03** | GPU / Dawn & WebGPU | [`UniXNU/AdrenoMetal` @ `364b42f6c3c9a0d73ca5a70495c2457a7ce28b27`](https://github.com/UniXNU/AdrenoMetal/commit/364b42f6c3c9a0d73ca5a70495c2457a7ce28b27)（`2026-11-29`） | `NativeBridgeMetalFrontend.mm`、`bridge/NativeMetalObjects.{h,rs}` | 补齐 Chromium/Dawn Metal 所需的 Blit 选项、Pass/Queue 描述符、间接绘制（Indirect Draw）、`textureBarrier` 与顶点纹理范围选择器，提升内嵌现代 WebEngine/游戏引擎兼容性 | **低–中成本 / 低风险**：需核对 `8ae847d82601` 的 iOS SDK `MTLBarrierScope` 可用性宏守卫，配有 `dawn_metal_selectors_host.mm` 单测 | **P1** |
| **U-04** | 12 GiB 内存映射 | [`nagatoquin33/UniXNU-diting` @ `d374c19501f9733757bc32a515328686dbfaa451`](https://github.com/nagatoquin33/UniXNU-diting/commit/d374c19501f9733757bc32a515328686dbfaa451)（`2026-11-19`）+ [`UniXNU/DarwinBoot` @ `869e2af58165b75305c5f6c65a37e05162cdbe98`](https://github.com/UniXNU/DarwinBoot/commit/869e2af58165b75305c5f6c65a37e05162cdbe98)（`2026-11-28`） | `patches/xnu-ipados18/0001-diting-darwin24.patch`、`DarwinBoot.c` | 同为 SM8475 + `22H374` 的 `diting` 通过将窗口外额外物理内存与 `darwinboot-memory-outside` 求交并剔除保留区，在 `12 GiB` 机型上安全回收 `0x9_0000_0000` 以上空闲段（本机 `porting.toml` 目前受管 RAM 为 `9728 MiB`，尚余约 `2 GiB` 物理孔洞后高段未合入） | **中成本 / 中风险**：**严禁照抄 `diting` 保留区地址**（`zizhan` 第二段 DRAM `0xf4600000` 与 ADSP `0x9fd00000` 均与 Pong/Diting 不同），须严格以 `dts/zizhan.dts` 39 段 `no-map` 保留区生成本机白名单并验证 `ArmSmmu4K` 36-bit 物理地址上界 | **P1**（建议在 `VPU-01` 开放 4K 解码前完成） |
| **U-05** | 输入 / 键盘冻结 | [`nagatoquin33/UniXNU-diting` @ `22875f514e73c84ef464989b58d0cd63dcf3de5b`](https://github.com/nagatoquin33/UniXNU-diting/commit/22875f514e73c84ef464989b58d0cd63dcf3de5b)（`2026-11-19`） | `userland/ui_compat18.c`、`com.apple.assistant.{backedup,support}.plist` | 定位并修复 `22H374` 软键盘弹出时 `AFPreferences`（Siri/听写助手偏好查询）触发的同步 IPC 冻结风暴 | **低成本 / 低风险**：同 OS 版本（`22H374`），可先在实机日志核查键盘输入场景是否存在同类 `AFPreferences` 阻塞再按需合入 `ui_compat18.c` | **P0**（轻量核查合入） |
| **U-06** | VPU / 硬件视频解码 | [`UniXNU/UniXNU-sheng` @ `279a5668eb4268dfbdc4f9ec607c4edb84263460`](https://github.com/UniXNU/UniXNU-sheng/tree/279a5668eb4268dfbdc4f9ec607c4edb84263460/drivers/QcomIris)（首发 `9252d988c0b6`，演进至 `2026-11-29`） | `drivers/QcomIris/{include,src,kernel,tests}/`、`package/VideoProbe.cpp` | 完整实现高通 Iris VPU 纯 C 状态机（HFI Gen2 队列/包封装/V4L2 会话/DPB 缓冲计算）+ 内核 `AppleVideoToolboxParavirtualizationDriver`（`VtParavirt.cpp` + `VtHost.cpp`），跑通 H.264 / HEVC 硬解 | **中成本 / 可控风险**：协议层与测试套件为 `BSD-2-Clause-Patent` / Linux `v7.3.3` 锁定实现，约 90% 可直接用于 `zizhan`；需替换板级 `ZizhanVideoCc`（SM8475 `LUCID_OLE` PLL0）、`MiniIOSurface` 直查适配及深睡动态投票（详见 §2） | **P1**（`VPU-01` 核心底座） |
| **U-07** | 视频解码插件（备选） | [`coreycusick/ios-hotdogg` @ `add03fb9307f554de7316c3045f27bdb216c4e05`](https://github.com/coreycusick/ios-hotdogg/commit/add03fb9307f554de7316c3045f27bdb216c4e05)（`2026-11-29`，源自 `ios-guacamole` `a4704bf62eeb`） | `docs/vt-plugins.md`、`userland/vtplugin/sweet_vtdec.c` | 逆向厘清 `VideoToolbox` 无条件 `dlopen("/System/Library/VideoDecoders/ExampleIPB.videodecoder")` 并调用 `VTRegisterVideoDecoderWithInfo`（`CMBaseClass v1` + `VTVideoDecoderClass v3`，`Rating=100`）的插件机制，用 FFmpeg 加速软解 | **文档参考价值极高，但代码暂不直接引入**：`zizhan` 走 **U-06** 内核 `VtParavirt` 路径可免改系统卷且免跨沙盒自定义 IOKit 白名单；`vt-plugins.md` 留作未来 VP9/AV1 软硬混合扩展参考 | **P2**（架构参考） |
| **U-08** | GPU 内核栈与接线回退 | [`UniXNU/Adreno740` @ `1876c27c670d4ab26dcb9b4e81693db68f8c77c0`](https://github.com/UniXNU/Adreno740/commit/1876c27c670d4ab26dcb9b4e81693db68f8c77c0) + [`UniXNU/AdrenoMetal` @ `59ec7970ee36c74e02d3dc928e05c3ee953212dc`](https://github.com/UniXNU/AdrenoMetal/commit/59ec7970ee36c74e02d3dc928e05c3ee953212dc)（`2026-11-28`） | `Adreno740` submit 路径、`bridge/patches/0012-runtime-m6-wired-memory-reclaim.patch` | 1. 消除 GPU `submit/release/submitManifest` 中 `12 KiB` 内核栈临时数组；<br>2. 内存压力下回收 `m2v` 空闲 wired BO 块 | **中成本**：本机 `11-18` 已做过一轮内核栈审计（`3090f6e77b66`）且已有 `0021-zizhan-keep-two-empty-blocks.patch`；可对比 `PongAdreno` 提交路径栈帧大小，仅在确有大栈帧时定向瘦身 | **P2** |
| **U-09** | 原生 AIR→IR3 驱动 | [`UniXNU/NativeMetal` @ `ed1ac63e1560812135eeaf1ef1be6c9f80560351`](https://github.com/UniXNU/NativeMetal/commit/ed1ac63e1560812135eeaf1ef1be6c9f80560351)（`2026-11-27`） | 全仓（`air-to-nir-v9`、`pm4-a740`、`objc`） | 绕过 `metal2vulkan + Turnip`，直接将 Apple AIR 编译为 NIR/IR3 并发射 Adreno 740 PM4 的独立 macOS Metal bundle | **高成本 / 当前不适用**：针对 Adreno 740（A740 PM4/寄存器与本机 Adreno 730 存在代际差异）且面向 macOS `MTLGPUFamilyMac1` ABI，本机 `PongMetal + Turnip` 已稳定跑通 `120 Hz` 与第三方容器 `8/8` | **暂不引入** |
| **U-10** | 相机 `FigCapture` | [`coreycusick/ios-hotdogg` @ `01fc37139a068fa6be12ae21c4d3e4032db31b8d`](https://github.com/coreycusick/ios-hotdogg/tree/01fc37139a068fa6be12ae21c4d3e4032db31b8d/userland/camera) + [`akshaynexus/OneiOS` @ `98fac8c5d8b4409ae546a486ef2ec37fa5c707f0`](https://github.com/akshaynexus/OneiOS/blob/98fac8c5d8b4409ae546a486ef2ec37fa5c707f0/docs/ports-2026-11-25-hw.md) | `userland/camera/{README.md,camera_device.c,capture_hooks.c}` | 内核发布 `AppleCamera` 服务触发 `cameracaptured` 加载 `/System/Library/MediaCapture/ISP.mediacapture`（`ISPCaptureDeviceCreate`），实现 `FigCaptureDevice v1` + `FigCaptureStream v3` 并通过 `capture_hooks.c` 跳过人像滤镜预热/防抖/GNR 崩溃，打通原厂 `Camera.app` | **高成本**：上述源码针对 iOS `27.2`（`24B119`）vtable，本机 `22H374` 实有 `H9ISP.mediacapture`（`0x238159000`），需重新核对 `22H374` `CMCapture` 结构体偏移并设计系统目录 bindfs 挂载 | **P2**（排在 `VPU-01` 之后） |
| **U-11** | 软件 AES / KeyStore | [`Chengdong-Yu/pong-software-aes` @ `54f0365ebeaf`](https://github.com/Chengdong-Yu/pong-software-aes/commit/54f0365ebeaf) + [`UniXNU/SoftwareAES` @ `e060206f9128b40569edf12b46991828fa4633d3`](https://github.com/UniXNU/SoftwareAES/commit/e060206f9128b40569edf12b46991828fa4633d3) + [`UniXNU/AppleKeyStoreState` @ `a6f1434d08d6dbf235a55dfa612d95155aaeb788`](https://github.com/UniXNU/AppleKeyStoreState/commit/a6f1434d08d6dbf235a55dfa612d95155aaeb788) | `NativeAES.cpp`、`NativeKeyStoreEvents.cpp` | 1. 为 `22H374` 提供软件 `IOAESAccelerator`（解除 `AppleImage4` 对 `/defaults` 的等待，对应本机 `porting.toml` storage `next_action`，且 `b8cecefa720f` 新增基于 `unique-chip-id` 派生的 `0x899` wrapping key）；<br>2. 修复多用户 KeyStore 会话句柄返回 `kIOReturnNotFound` | **低–中成本**：注意它**不能**解锁苹果硬件 UID/GID 密钥（因此**不能**修好天气 App 的 Mescal/FairPlay 签名，见 `2026-11-19-weather-fairplay.md`），但可干净消除启动期 `IOAESAccelerator` 等待与 `MiniAppleKeyStore` 句柄边界告警 | **P2** |
| **U-12** | 平台睡眠与无线唤醒 | [`UniXNU/ArmCpu` @ `4b81740933a3463e1fffa644ca7ebeb575f9e16b`](https://github.com/UniXNU/ArmCpu/commit/4b81740933a3463e1fffa644ca7ebeb575f9e16b) + [`UniXNU/UniXNU-sheng` @ `002ad09b378bda10c04ce19996ba297e445bc39f`](https://github.com/UniXNU/UniXNU-sheng/commit/002ad09b378bda10c04ce19996ba297e445bc39f)（`2026-11-17`） | `ArmCpuSleep.h`、`Ath12kWifi` wake scan | 公共组件化平台睡眠钩子与唤醒后 Wi-Fi 扫描年龄刷新 | **无需重复引入**：本机 `POWER-08`（`8b76797a41e3`、`dd8a2458ecb0`）已在实机完成 `ArmCpuSleep` + 外屏 `DSI1` 下电 + GMU/RPMh 压降，纯电池深睡达 **`952 mW`**（稳态 `730 mW`），领先公共基线；仅后续排查长待机跨 AP 重连时可对照 `9642ad387b2b` 的扫描老化处理 | **暂不引入**（本机已闭环） |
| **U-13** | 电池充电与健康通知 | [`UniXNU/UniXNU-sheng` @ `73e0c313469e69bdec838353b1b894c1956ac31e`](https://github.com/UniXNU/UniXNU-sheng/commit/73e0c313469e69bdec838353b1b894c1956ac31e)（`11-27`）；[`mariqnetr/hakios-shennong` @ `98a3f97a2aabe057b184818ba090513a66282457`](https://github.com/mariqnetr/hakios-shennong/blob/98a3f97a2aabe057b184818ba090513a66282457/src/battery/bh_notify.c) | `ShengBattmgr.c`、`PongBattery.cpp`；`src/battery/bh_notify.c` | 1. `sheng` PR `#147` 补发 `AppleRawExternalConnected` 并修正非 PD 瓦数与双电芯比例（本机 `11-27` 已实现双电芯电压与 `BmPowerMax`）；<br>2. `hakios-shennong` 后台每 30 s 强写 `UPOAware=0x4e4f` 与 `ageAwareMitigationState=2` 绕过健康页转圈 | **`AppleRawExternalConnected` 可轻量核对；`bh_notify.c` 明确拒绝引入**：伪造 `UPOAware`/`ageAwareMitigationState=2` 直接违反本仓库 `AGENTS.md` 严禁伪造硬件状态与 `userland/zizhan-battery-ui18.h` 已确认的干净双开关电池页策略 | **暂不引入** |
| **U-14** | 命令行省字节与打包 | [`UniXNU/UniXNU-sheng` @ `fb43924f8da3611a41b0e4bcd287f89d4543dea9`](https://github.com/UniXNU/UniXNU-sheng/commit/fb43924f8da3611a41b0e4bcd287f89d4543dea9)（`2026-11-28`） | XNU `PE_builtin_boot_args` | 将已稳定默认化的内核内部参数迁入编译期内置参数（保留命令行 `=0` 覆盖能力），释放约 `50 B` `boot-args` 空间 | **低成本 / 实用技巧**：本机 `out/video-8` / `out/daily-1129` 命令行已达 **`992 B`**（逼近 DarwinBoot24 `1020/1024 B` 红线）；新增 `VPU-01` 开关时优先默认关闭（缺省即 `0`，不占字节），必要时可清理已默认化旧参数 | **P1**（工程规范采纳） |

---

## 2. 范围 2：`VPU-01`（SM8475 Iris2 硬件视频解码）深度可行性与最小安全首步设计

### 2.1 本机已验证边界与实机设备树硬件真值表

#### 2.1.1 已有实机证据复盘与关键误区澄清

1. **为什么 `PAS_IS_SUPPORTED(9)` 返回 `pas_x0=0, pas_supported=0` 反而是 TZ 支持 `PAS 9` 的确凿正证据**：
   - 在 `drivers/PongPower/ZizhanVpuProbe.h`（`soak-1128` 实机 `ZIZHAN_VPU_PROBE: PASS pas_id=9 pas_x0=0 pas_supported=0`）以及 `ZizhanSlpi.cpp:1261` / `ZizhanMpss.cpp:548` 对 `PAS ID 0..47` 的全量扫描中，本机 QTEE TZ（`MIUI V14.0.15.0`）统一输出：
     `pas_supported_mask=0 error_mask=0xfff1e3430ded`。
   - 将低 16 位 `0x0ded = 0b0000_1101_1110_1101` 按位取反可得**零错误返回（`x0 == 0`）的受支持外设集合**：
     **`{1 (ADSP), 4 (MPSS), 9 (Iris2 VPU), 12 (SLPI), 13 (Adreno ZAP), 14, 15, ...}`**。
   - 本机 QTEE 对所有不合法/未授权 PAS ID 直接返回非零负错 `x0`，而对受支持外设统一返回 **`x0 = 0, x1 = 0`**——其中 `PAS 1`（ADSP）、`PAS 4`（MPSS）与 `PAS 12`（SLPI）均已在本机通过 `PAS_INIT_IMAGE → PAS_MEM_SETUP → PAS_AUTH_AND_RESET` 真机引导成功。因此 **`PAS 9` 处于本机 TZ 完全放行的同一白名单内**。
2. **Gunyah Stage-2 XPU 保护边界**：
   - `dts/zizhan.dts:24` 中 `region12@85700000`（实机 live DT `video_region@85700000`，大小 `0x700000` = `7 MiB`，**注意与 Pong 的 `0x9fd00000` 不同，Pong 的 `0x85700000` 是 ADSP**）在未调用 `PAS_INIT_IMAGE(9)` 前处于 Gunyah/QTEE Stage-2 XPU 封锁态，EL1 任何直接读/写都会立即触发同步外部中止（Synchronous External Abort）。
   - 对比 `VideoProbe.cpp:295` 与本机 `ZizhanSlpi.cpp:1270`：ELF/MDT 元数据缓冲区 `meta` **必须在 XNU 普通受管 RAM 中分配**传给 `PAS_INIT_IMAGE(9, meta_pa)`；只有 TZ 验签通过（及 `relocatable` 镜像完成 `PAS_MEM_SETUP(9, 0x85700000, span)`）后，Stage-2 XPU 才会向 EL1 开放 `0x85700000` 窗口供写入固件段，并在 `PAS_AUTH_AND_RESET(9)` 时重新锁归 VPU 微控制器独占（此步前 EL1 **必须先 `unmap`** 该窗口）。
3. **既有探针注释偏移勘误**：
   - `ZizhanVpuProbe.h:4` 注释所写 `GCC video branch clocks (0x138000)` 系早期跨代参考残留（实际代码第 75 行只映射了安全的 `0x00162000` `APCS_CLOCK_BRANCH_ENA_VOTE`）；经核对主线 Linux `drivers/clk/qcom/gcc-sm8450.c`（`@ 4f069ab1ec24`），SM8475 上 `GCC_VIDEO_BCR` 物理基址为 **`0x00142000`**（`0x100000 + 0x42000`）。

#### 2.1.2 MIX Fold 2（`zizhan`）Iris2 硬件资源真值表（源自本机 live FDT 与 SM8475 源码）

| 资源类别 | MIX Fold 2 本机精确值 | 一手来源 |
| --- | --- | --- |
| 控制器节点与兼容串 | `msm_vidc: qcom,vidc@aa00000`，`reg = <0x0aa00000 0xf0000>`，`compatible = "qcom,msm-vidc", "qcom,msm-vidc-waipio", "qcom,msm-vidc-iris2"`，4 条 VPP 管线（`vpu20_4v`） | `$ZIZHAN_SRC/work/camera-dt/zizhan-live.dts`（行 `32242–32267`） |
| 固件与 PAS ID | `vidc,firmware-name = "vpu20_4v"`（`vpu20_4v.mbn` 或 `vpu20_4v.mdt + .bXX`），`pas-id = <0x09>` | 同上（行 `32247, 32262`） |
| 固件保留物理内存 | `video_region@85700000`：`base = 0x85700000, size = 0x700000`（`7 MiB`，`no-map`） | `dts/zizhan.dts:24` |
| GIC 中断 | `interrupts = <0x0 0xae 0x4>` → GIC SPI `174`（`0xae`），高电平触发，**GIC INTID = `206`（`32 + 174`）** | `zizhan-live.dts`（行 `32264`） |
| `GCC` 视频时钟与复位 | 基址 `0x00100000`：`GCC_VIDEO_BCR = +0x42000`、`GCC_VIDEO_AHB_CLK = +0x42004`、`GCC_VIDEO_AXI0_CLK = +0x42018`（`ARES` bit 2，延迟 `1000 us`）、`GCC_VIDEO_XO_CLK = +0x42028` | `torvalds/linux` @ `4f069ab1ec24` `drivers/clk/qcom/gcc-sm8450.c:3085,3350,3401` |
| `VIDEO_CC` 时钟与 GDSC | `clock_videocc: clock-controller@aaf0000`（`reg = <0x0aaf0000 0x10000>`，`qcom,cape-videocc`）：<br>• **SM8475 专属 `LUCID_OLE` `video_cc_pll0`（`+0x0000`）**：`l=0x1e, alpha=0, config_ctl=0x20485699, config_ctl_hi=0x00182261, config_ctl_hi1=0x82aa299c, test_ctl_hi=0x3, test_ctl_hi1=0x9000, test_ctl_hi2=0x34, user_ctl_hi=0x5`（**切勿混用 SM8450 的 `LUCID_EVO` 参数**）<br>• `video_cc_mvs0_clk_src` RCG：`+0x8000`（频点 `576 / 720 / 1014 / 1098 / 1332 MHz`）<br>• 控制器域 `iris-ctl-supply`：`video_cc_mvs0c_gdsc`（`0x0aaf804c`）、`mvs0c_div2`（`+0x806c`）、`mvs0c_clk`（`+0x8064`，`core_clk`，允许速率 `240 / 338 / 366 / 444 MHz`）<br>• 编解码核域 `vcodec-supply`：`video_cc_mvs0_gdsc`（`0x0aaf809c`，支持 `HW_CTRL_TRIGGER` bit 1）、`mvs0_div`（`+0x80b8`）、`mvs0_clk`（`+0x80b0`，`vcodec_clk`）<br>• 常开分支：`VIDEO_CC_AHB_CLK (+0x80e4)`、`VIDEO_CC_XO_CLK (+0x8114)`、`VIDEO_CC_SLEEP_CLK (+0x8130)` | `zizhan-live.dts`（行 `814–832, 1163–1186, 32250–32259`）；`torvalds/linux` @ `4f069ab1ec24` `drivers/clk/qcom/videocc-sm8450.c:466–579` |
| RPMh 电源轨与总线 | `vdd_mm-supply` → `mmcx.lvl`（`pm8350c_s2` / `pm8450_s4`）；`vdd_mxc-supply` → `mxc.lvl`；互连 `venus-ddr` / `venus-llcc` / `venus-cnoc` 对应 `cmd-db` BCM **`MM0`**（及 `MC0`/`SH0`） | `zizhan-live.dts`（行 `818–819, 32245–32246`）；`drivers/PongPower/ZizhanStandbyRpmh.cpp:43` |
| APPS SMMU Context Bank | `apps_smmu@15000000`（`EXIDS=0`，78 个 CB，120 个 SMR）：<br>• **`venus_ns`（固件队列/SFR/比特流/内部非像素缓冲）**：`SID = 0x2180`（mask `0x400`），`dma-coherent`，IOVA 池 `0x25800000..0xe0000000`（避开低位 `tz_cp_config_vpu2` `0..0x25800000`）<br>• **`venus_ns_pixel`（非安全解码像素帧）**：`SID = 0x2187`（mask `0x400`），`dma-coherent`，IOVA 池 `0x00100000..0xe0000000`<br>• 安全 CB（`0x2181/0x2183/0x2184`）仅供 DRM，非 DRM 硬解无需映射 | `zizhan-live.dts`（行 `18963–18978, 32270–32325`） |
| 预设寄存器与 UBWC 参数 | `qcom,reg-presets = <0xb0088 0x0 0x11>`（`WRAPPER_CORE_CLOCK_CONFIG = 0`）；LPDDR5 默认 **`UBWC_CONFIG(max_channels=8, mal_length=32, hbb=16, swzl1=0, swzl2=1, swzl3=1, spread=1)`**；`tz_cp_config_vpu2 = (0, 0x25800000, 0x01000000, 0x24800000)` | `zizhan-live.dts:32248`；`LowTension/android_kernel_xiaomi_sm8475` @ `39382bf760cc` `msm_vidc_waipio.c:3288` |

---

### 2.2 全链路五段拆解与两大关键源码突破

```mermaid
flowchart LR
    A["App / WebKit.GPU / Photos<br/>VTDecompressionSession"] -->|"IOServiceOpen(type 0)<br/>Sandbox.kext 原生放行"| B["内核 VtParavirt + VtHost<br/>AppleVideoToolboxParavirtualizationDriver"]
    B -->|"MiniIOSurfaceCopy(sid)<br/>直取 NV12 平面物理页"| C["PongIris 核心 (复用 sheng QcomIris)<br/>HFI Gen2 队列 + V4L2 状态机"]
    C -->|"APPS SMMU 0x15000000<br/>SID 0x2180 / 0x2187 (IOVA >= 0x25800000)"| D["vidc@aa00000 (Iris2 vpu20_4v)<br/>PAS 9 + SM8475 LUCID_OLE VideoCC"]
```

#### 突破 1：SM8475 `vpu20_4v.mbn` 的混合代际真相——`UniXNU-sheng` `QcomIris` 核心约 90% 可直接复用

交叉比对主线 Linux `drivers/media/platform/qcom/iris/`（`@ 4f069ab1ec24`）、SM8475 主线移植仓 `alghiffaryfa19/asphalt-mainline`（`@ 6c58ad812979` `iris_platform_vpu2.c:45,174`）与小米 SM8475 官方下游内核 `LowTension/android_kernel_xiaomi_sm8475`（`@ 39382bf760cc` `msm_vidc_iris2.c`），厘清了一个极易踩坑的代际命名差异：

1. **HFI 协议代际**：主线旧 `venus` 驱动曾把 SM8250 标为 `HFI_VERSION_6XX`（对应新 `iris` 驱动的 `iris_hfi_gen1`），但 **SM8450 / SM8475（`waipio` / `cape`，`vpu20_4v.mbn`）使用的是 `iris_hfi_gen2_data`（包头 `qcom_iris_hfi_header` 32 B + 子包 `qcom_iris_hfi_packet` 32 B、`VIDEO_ARCH_LX = 1`、`HFI_CMD_INIT = 0x01000001`）**，与 SM8550（`UniXNU-sheng` `vpu30_4v.mbn`）**字节级完全一致**。
2. **VPU Wrapper 寄存器与下电时序**：在小米 SM8475 `msm_vidc_iris2.c:127–263, 494–573` 中，寄存器偏移（`CPU_CS = 0xa0000`、`WRAPPER = 0xb0000`、`WRAPPER_TZ = 0xc0000`、`AON = 0xe0000`、`AON_MVP_NOC_RESET = 0x1f000`）以及硬件下电流程（轮询 4 路 `VCODEC_SS_IDLE_STATUSn 0x70+4*i` → `AON_WRAPPER_MVP_NOC_RESET_REQ 0x3/0x0` 握手 → `CPU_CS_AHB_BRIDGE_SYNC_RESET 0x3→0x2→0x0`）与 `UniXNU-sheng` 的 `drivers/QcomIris/src/IrisVpu.c` **完全吻合**（主线 `iris_vpu2.c` 仅面向 SM8250，反而省略了 SM8475 必需的 MVP NoC 与 AHB 桥复位）。
3. **结论**：`UniXNU-sheng`（`BSD-2-Clause-Patent`）下的 `IrisHfi.c`、`IrisSystem.c`、`IrisSession.c`、`IrisBuffers.c`、`IrisIova.c`、`IrisMmu.c`、`IrisCore.c`、`IrisMedia.cpp` 及其全部宿主机单测可直接引入，仅需编写 SM8475 专属的 `ZizhanVideoCc.h`（处理 `LUCID_OLE` `PLL0` 与 `0x142000` `GCC` 分支）与板级 `ZizhanVideoProbe.cpp`。

#### 突破 2：iPadOS `18.7.10`（`22H374`）用户态接入路径一手反汇编实证——内核 `VtParavirt` + 自研 `MiniIOSurface` 最优

对本机已提取的 `22H374` `dyld_shared_cache` 与 `kernelcache.release.iPad7,11_12` 进行只读符号/反汇编与沙盒字节码检索，对比了社区现有的两条接入路径：

| 对比维度 | 路径 A（推荐）：内核发布 `AppleVideoToolboxParavirtualizationDriver`（`VtParavirt` + `VtHost`） | 路径 B（备选）：用户态 `/System/Library/VideoDecoders/ExampleIPB.videodecoder`（`ios-hotdogg`） |
| --- | --- | --- |
| **`22H374` 原厂支持度（已实证）** | **100% 原生内置且非空桩**：<br>1. `VideoToolboxParavirtualizationSupport`（`0x232833750` `_VTParavirtualizationGuestSupportSetUpWithHandlers`）真实调用 `IOServiceMatching("AppleVideoToolboxParavirtualizationDriver")` 与 `IOServiceOpen`；<br>2. `VideoToolbox`（`0x1929ce38c`）完整包含 `_ParavirtualizedVideoDecoder_{CreateInstanceWithSpecification,StartSession,DecodeFrame,FinishDelayedFrames}` 及 `'vtpv'` FigAtom 编解码器（Rating `400`，高于苹果软解 `0`） | `22H374` `VideoToolbox` 同样含 `com.apple.videotoolbox.videodecoder.ipb` 加载项，调用 `VTRegisterVideoDecoderWithInfo`（`CMBaseClass v1` + `VTVideoDecoderClass v3`） |
| **沙盒（`Sandbox.kext`）放行性** | **原厂直接放行**：`kernelcache.release.iPad7,11_12` 中 `AppleVideoToolboxParavirtualizationUserClient` 与 `AGXGLContext` 并列出现 4 次，`WebKit.GPU`、`mediaserverd` 及第三方沙盒 App 可直接 `IOServiceOpen` | `VTRegisterVideoDecoderWithInfo` 强制写死 `AllowSandboxedDecode = false`，且用户态无法直访 SMMU/MMIO，仍需额外穿透沙盒访问自定义内核驱动 |
| **系统镜像侵入度与回退** | **零系统分区改动**！不改 `/System`、不重签 `OS` 镜像；未传 `zizhan_vpu=1` 时不发布该 IOKit 服务，进程 `dispatch_once` 自动落回苹果自带软解 `VCPAVC`/`VCPHEVC` | 需向只读系统卷或通过 bindfs 注入 arm64e/arm64 Mach-O 插件并维护重签名 |
| **`IOSurface` 像素落盘优势** | **本机比 `sheng` 更稳固**：`sheng` 需逆向闭源 `IOSurface.kext` 的 `0xc68` 字节锁结构偏移；而本机 XNU 补丁 `0001` **自带开源 `MiniIOSurface.cpp`**，内核可直接通过 `MiniIOSurfaceCopy(sid)` 获取目标 `420v`/`420f` 表面的 `IOMemoryDescriptor`、两平面偏移与 `bytesPerRow`，零私有偏移脆弱性，且 `drivers/PongMetal/NativeBridgeMetalFrontend.mm:466` 已支持双平面 YCbCr 表面转纹理显示 | 需在 `videocodecd` 用户态进程通过 `VTDecoderSessionCreatePixelBuffer` 拷入后再跨 XPC 传回渲染进程 |

---

### 2.3 关键工程风险与针对性防护设计

1. **风险 1：Gunyah Stage-2 XPU 与 Write-Combine 映射上的 `DC ZVA` 崩溃**
   - **机理**：① `PAS_INIT_IMAGE(9)` 前或 `PAS_AUTH_AND_RESET(9)` 后访问 `0x85700000+0x700000` 会触发 Stage-2 XPU 外部中止；② 本机历史教训（`CLAUDE.md` 行 `204` 及 `ZizhanCamCapture.h:66`）已证实，在非缓存 / Write-Combine 映射上调用标准 `bzero()` 触发 `dc zva` 指令会导致核冻结或对齐异常。
   - **对策**：严格执行「普通 RAM 放 `meta` → `PAS_INIT_IMAGE(9)` → `PAS_MEM_SETUP(9)` → `kIOMapWriteCombineCache` 映射 `0x85700000` → 逐 8 字节 `volatile uint64_t` 循环清零 BSS 尾段 → `dsb sy` → **立即 `unmap`** → `PAS_AUTH_AND_RESET(9)` → `MP_VIDEO_VAR(0, 0x25800000, 0x01000000, 0x24800000)`」。
2. **风险 2：破坏 `POWER-08` 纯电池 `<1 W`（`952 mW`）熄屏深睡**
   - **机理**：`UniXNU-sheng` 的 `VideoProbe.cpp:212` 在首次上电后将 `mmcx.lvl`、`mxc.lvl` 与 `MM1` 永久投票在 `Nominal (256)` 从不释放；若在 `zizhan` 照搬，不仅 `video_cc_mvs0c_gdsc` 常开耗电，还会与本机 `ZizhanStandbyRpmh.cpp` 熄屏压降 `MM0 / MC0 / SH0` 及 `cx=64 / mx=192` 的深睡策略正面冲突，直接破坏 `<1 W` 待机。
   - **对策**：**禁止永久持有 RPMh 投票**。采用引用计数 + 空闲 `autosuspend`（例如最后会话关闭或空闲 `1500 ms` 后）：依次执行 `HFI_CMD_POWER_COLLAPSE` → `powerOffHardware`（关 `MVS0` GDSC）→ `powerOffController`（关 `MVS0C` GDSC 与 `GCC_VIDEO_AXI0_CLK`）→ 将 VPU 在 `mmcx.lvl` / `mxc.lvl` / `MM0` 上的活跃投票降回 `0`（交还 `ZizhanStandbyRpmh` 统一管理）；系统进入 `ZizhanSleep` 前若 VPU 仍处于唤醒态，挂钩强制执行 `iris_pm_suspend`，唤醒后再按需重开。
3. **风险 3：解码内部缓冲（DPB / Bin）挤爆 `9728 MiB` 受管 RAM 或 `884 MiB` `KMA_DATA` 窗口**
   - **机理**：`UniXNU-sheng` 实测（`porting.toml` `video` 节）单路 **4K HEVC/H.264 会话需 `150–440 MiB` 内部缓冲**（`50 MiB` bitstream bin + 每 4 帧 `33 MiB` 运动矢量 + 每参考帧 `12.6–16.8 MiB`）。本机当前 `KMA_DATA` 内核虚拟地址窗口仅约 `884 MiB`（`2026-11-14` 已观测到 `64 MiB` 连续内核映射压力），若用内核常驻虚拟映射分配必将触发 `ENOMEM` 甚至连带打挂 Wi-Fi。
   - **对策**：
     - 所有 VPU 缓冲必须使用 `IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task, kIODirectionInOut, size, (1ull << 36) - 1)`（**不带 `kIOMemoryPhysicallyContiguous`**，仅 `prepare()` 固定离散物理页并通过 APPS SMMU 聚合成连续 IOVA，零 `kernel_map` 大块 KVA 占用）；
     - 首期实现（`VPU-01a`）在 `VtHost` `dsta` 阶段将硬解上限保守门控在 **`<= 1920×1088 @ 60fps`（单会话内部缓冲仅约 `25–48 MiB`）**，超出分辨率（如 `4K`）直接在 `dsta` 返回不支持，由 `VideoToolbox` 原生无感回退软解；待 **U-04**（`12 GiB` 高地址内存回收）合入并压测通过后再放开 `4K`。
4. **风险 4：APPS SMMU（`0x15000000`）上下文竞争与 IOVA 分区冲突**
   - **机理**：本机 APPS SMMU（`EXIDS=0`）同时服务 UFS、Wi-Fi、GPU、相机（`SID 0x0800`）；且 `venus_ns` 的非安全 IOVA 必须从 **`0x25800000`** 起步（避开 `0..0x25800000` 的 `tz_cp_config_vpu2` 受保护区间），否则触发 TZ XPU 拦截。
   - **对策**：严格复用 `ZizhanCamCapture.h:126` 已真机验证的 `pong_smmu_lease_lock()` 互斥锁，从高编号空闲 CB 向下挑选未启用 Context Bank，检查 `ASID`（如 `0x2180`）无冲突，将 `SID 0x2180`（`venus_ns`）与 `SID 0x2187`（`venus_ns_pixel`，或按掩码合并前逐条校验无现有 SMR 重叠）映射到同一 `ArmSmmu4K` 页表，每次修改页表项后执行 `dc civac` + `dsb sy`，IOVA 分配器固定在 `[0x25800000, 0xe0000000)`。

---

### 2.4 最小安全首步设计：`zizhan_vpu_probe=2`（无副作用 `PAS 9` + HFI `SYS_INIT` 握手探针）

遵循 `AGENTS.md` 探针策略（默认关闭、有界超时、任何失败均记录原因并完整回滚返回正常启动，绝不以 panic/死循环展示结果），将 `VPU-01` 拆解为**零用户态耦合、零分区刷写**的最小可证伪首步探针：

- **可证伪假设**：在 MIX Fold 2 的 iPadOS 18 EL1 环境下，通过本机提取的 `vpu20_4v` 固件依次完成 RPMh `mmcx/mxc/MM0` 投票、SM8475 `LUCID_OLE` `VIDEO_CC` 上电、APPS SMMU `SID 0x2180` 映射（`IOVA >= 0x25800000`）、`PAS 9` 验签启动与 `MP_VIDEO_VAR` 配置后，向 `vidc@aa00000` 写入 HFI Gen2 队列并发起 `HFI_CMD_INIT` + `HFI_PROP_IMAGE_VERSION`，能在 `<= 500 ms` 内收到 GIC `INTID 206`（或消息队列应答）读回真实固件版本号，随后完成 `POWER_COLLAPSE`、`PAS_SHUTDOWN(9)` 与全资源逆序释放，不影响正常进桌面、`<1 W` 深睡与自动回 `fastboot`。
- **前置准备（手机接回时只读采集 1 次，留在本机仓库外）**：
  1. 在 Android 态通过 `adb shell` 只读定位并拉取 `/vendor/firmware_mnt/image/vpu20_4v*` 或 `/vendor/firmware/vpu20_4v*`（若为离散 `.mdt + .bXX`，用现有 `tools/zizhan/mdt2mbn.py` 合并为本地 `$ZIZHAN_SRC/work/firmware/vpu/vpu20_4v.mbn`，校验 ELF 段跨度 `<= 0x700000` 并记录 SHA-256，绝不入库）；
  2. 通过启动镜像 FAT 载荷或现有 `/pong/firmware/` 只读挂载路径提供给探针（不改系统分区）。
- **单轮 10 步有界状态机（开关：`zizhan_vpu_probe=2`，默认 `0` 完全不运行；总预算 `<= 5000 ms`）**：
  1. **Step 1（固件预检）**：解析 `vpu20_4v.mbn` ELF/MDT 头，确认 `qcom_mdt_span <= 0x700000`；缺失或不合法则打 `ZIZHAN_VPU_PROBE2: SKIP reason=no-fw` 并退出线程。
  2. **Step 2（RPMh 临时投票）**：从 `cmd-db`（`0x80860000`）查 `mmcx.lvl`、`mxc.lvl`（投 `Nominal=256`）与 `MM0`（投最小非零带宽），记录旧票以便 Step 10 恢复。
  3. **Step 3（`GCC` + `VIDEO_CC` 上电）**：使能 `GCC_VIDEO_AHB_CLK (0x142004)`、`GCC_VIDEO_XO_CLK (0x142028)`、`GCC_VIDEO_AXI0_CLK (0x142018)`；按 SM8475 `LUCID_OLE` 表配置并锁定 `video_cc_pll0 (0xaaf0000)`，切 `mvs0_clk_src (0xaaf8000)` 至 `720 MHz`，依次打开 `mvs0c_gdsc (0xaaf804c)` → `mvs0c_clk (0xaaf8064)` → `mvs0_gdsc (0xaaf809c)` → `mvs0_clk (0xaaf80b0)`（每步轮询超时 `<= 5 ms`）。
  4. **Step 4（APPS SMMU 队列域建立）**：持 `pong_smmu_lease_lock()` 分配 1 个空闲 CB（`ASID=0x2180`），分配 `4 MiB` 离散页缓冲（含 `4 KiB` SFR + `~3 MiB` Cmd/Msg/Dbg 三队列，对齐 `1 MiB` UC 区）映射至 `IOVA = 0x25800000`，绑定 `SMR` `SID=0x2180 (mask=0x400)`。
  5. **Step 5（`PAS 9` 认证与复位释放）**：普通物理连续页装入 MDT metadata → `PAS_INIT_IMAGE(9, meta_pa)` →（若 `relocatable`）`PAS_MEM_SETUP(9, 0x85700000, span)` → `kIOMapWriteCombineCache` 映射 `0x85700000` 写入各段并用 8 字节循环清零尾段 → `dsb sy` → **`unmap(0x85700000)`** → `PAS_AUTH_AND_RESET(9)` → `MP_VIDEO_VAR(0, 0x25800000, 0x01000000, 0x24800000)`。
  6. **Step 6（VPU 控制器冷启动）**：初始化三队列头与 `sfr[0]=4096`，写 `WRAPPER_CORE_CLOCK_CONFIG (0xb0088) = 0`，解掩码 `WRAPPER_INTR_MASK (0xb0010)`，写 `UC_REGION_ADDR/SIZE`、`QTBL_ADDR/INFO=1`、`SFR_ADDR=sfr_iova+1`、`CTRL_INIT (0xa0048)=1`、`SCIACMDARG3=1`，以 `50 us × 1000`（`50 ms` 上界）轮询 `CTRL_STATUS (0xa004c)` 非零且无错误位 `0x4`，随后写 `H2XSOFTINTEN=1`、`X2RPMH=0`。
  7. **Step 7（HFI Gen2 `SYS_INIT` + `IMAGE_VERSION` 握手）**：向 `CmdQ` 写入 `qcom_iris_system_init`（含 LPDDR5 `UBWC(8,32,16,0,1,1,1)` 属性）与 `qcom_iris_system_image_version` 请求，敲门铃 `CPU_IC_SOFTINT (0xa0150) = 1`。
  8. **Step 8（有界接收与 SFR 诊断）**：以 `5 ms × 100`（`500 ms` 上界）轮询 `WRAPPER_INTR_STATUS` / `MsgQ`（首步甚至无需挂全局 GIC ISR，纯有界轮询即可零副作用完成验证；若失败则顺带从 `sfr` 缓冲区拷出固件的子系统失败原因字符串 `SFR message`）。
  9. **Step 9（干净硬件/控制器下电与 `PAS_SHUTDOWN(9)`）**：无论 Step 6–8 成功或失败，按序执行：若已初始化则发 `HFI_CMD_POWER_COLLAPSE` 并等 `PC_READY + WFI`（`<= 5 ms`）→ 轮询 4 路 `VCODEC_SS_IDLE_STATUSn` + `MVP_NOC_RESET` + `AHB_BRIDGE_SYNC_RESET` → 关 `mvs0_clk` / `mvs0_gdsc` → LPI 握手并关 `mvs0c_clk` / `mvs0c_gdsc` / `GCC_VIDEO_AXI0_CLK` → 调用 `PAS_SHUTDOWN(9)`（首次返回 `0xffcfffb8` 时按 `ZizhanSlpi` 经验等待 `50 ms` 重试 1 次）。
  10. **Step 10（SMMU 与 RPMh 完整还原）**：持 `pong_smmu_lease_lock()` 禁用 CB 并恢复原 `SMR/S2CR`，释放 `4 MiB` 队列内存，释放 RPMh 临时投票，打印单行结构化结论：
      `ZIZHAN_VPU_PROBE2: PASS ctrl_status=0x... init_done=1 pas_off_x0=0 smmu_restored=1 fw_ver="..."`（或 `FAIL step=N rc=... sfr="..."`），线程干净退出。

#### 验收标准与明确停止条件（Stop Conditions）

- **通过标准（`PASS`）**：
  1. 主机侧：纯 C 协议与 `ZizhanVideoCc` 状态机通过 Clang ASan/UBSan 单元回归，`pong_ipados18_ci_defconfig` 与 `zizhan_ipados18_gpu_defconfig` 双配置零警告链接通过，启动命令行 `< 1020 B`。
  2. 设备侧（单次临时 `fastboot boot`，带 `pong_autoreset` 与 3 s 电源键复位回路）：新鲜日志出现 `ZIZHAN_VPU_PROBE2: PASS ... init_done=1 pas_off_x0=0 smmu_restored=1` 且读出非空 `fw_ver` 字符串；桌面截图完整，同轮进入熄屏深睡无异常，到期自动干净返回 Android，`0` panic。
- **停止条件（触发任一条即立即停止重复上机，保留首轮日志复盘）**：
  1. 若 `PAS_INIT_IMAGE(9)` / `PAS_AUTH_AND_RESET(9)` / `MP_VIDEO_VAR` 返回非零 `x0/x1`：严禁盲目重跑或强读 `0x85700000`，先核对本机提取的 `vpu20_4v.mbn` 段哈希、签名链版本及 `zizhan-live.dts` 的 `secure_*_cb` 参数；
  2. 若触发同步外部中止或总线挂死导致看门狗复位回 `fastboot`：立即通过 `RamoopsDump` 定位精确失败 `step`（重点排查未开钟 MMIO 偏移或 WC 内存缓存指令），未在主机侧定位到确切寄存器根因前绝不启动第二次设备轮；
  3. 遵循 `STATUS.md` 全局止损红线：若连续 `3` 次不同单变量修正在设备上仍未收到 `HFI_CMD_INIT` 应答，立即将 `VPU-01` 标记受阻点挂起，不消耗在场时间。

---

## 3. 引用来源清单（全部已核对固定版本）

1. **本仓库（`qiumochen/UniXNU-zizhan` @ `fcabc45`）**：`drivers/PongPower/ZizhanVpuProbe.h`、`drivers/PongPower/QcomScm.h`、`drivers/PongPower/ZizhanSlpi.cpp`、`drivers/PongPower/ZizhanMpss.cpp`、`drivers/PongPower/ZizhanCamCapture.h`、`drivers/PongPower/ZizhanStandbyRpmh.cpp`、`drivers/PongMetal/NativeBridgeMetalFrontend.mm`、`patches/mesa/0001-pong-scoped-gpu-heap.patch`、`patches/xnu-ipados18/0001-pong-darwin24.patch`（`MiniIOSurface.cpp`）、`dts/zizhan.dts`、`docs/progress/2026-11-27-tier2-campaign.md`、`docs/progress/2026-11-28-outer-cover-and-cam04-host.md`、`docs/research/2026-11-17-battery-health-inputs.md`、`docs/research/2026-11-19-weather-fairplay.md`。
2. **本机只读硬件与固件输入（仓库外 `$ZIZHAN_SRC`）**：MIX Fold 2 实机导出设备树 `$ZIZHAN_SRC/work/camera-dt/zizhan-live.dts`（`MIUI V14.0.15.0.TLRCNXM`）；iPadOS `18.7.10`（`22H374`）提取缓存 `$ZIZHAN_SRC/work/dsc-22H374/System/Library/{Frameworks/VideoToolbox.framework,PrivateFrameworks/VideoToolboxParavirtualizationSupport.framework}` 与 `$ZIZHAN_SRC/work/bt-kc/22H374__iPad7,11_12/kernelcache.release.iPad7,11_12`。
3. **UniXNU 组织仓库**：
   - `UniXNU/UniXNU` @ `47657585ad2b357de7d544e7bd94057d0cef6c13` 及 `edbf64a4ab98c83600797c5803b76dccf0125fd2`（`patches/mesa/mesa-darwin-os-misc-sysctl.patch`）
   - `UniXNU/UniXNU-sheng` @ `279a5668eb4268dfbdc4f9ec607c4edb84263460`（`drivers/QcomIris/**`、`package/VideoProbe.cpp`、`porting.toml`）及 `fb43924f8da3611a41b0e4bcd287f89d4543dea9`、`73e0c313469e69bdec838353b1b894c1956ac31e`、`4da14116b5c80830e015a1d22601a6892be892da`
   - `UniXNU/AdrenoMetal` @ `a4f768f65f08cd7c1b1e33588a1d600774641049`（含 `8ae847d826014e0b73fbc8bce201d900531be8f2`、`e14b5d02e8155cc1e16d2bdd83f1619ba18fcbba`、`364b42f6c3c9a0d73ca5a70495c2457a7ce28b27`、`59ec7970ee36c74e02d3dc928e05c3ee953212dc`）
   - `UniXNU/Adreno740` @ `18384cb4f5ed73538c05c16ee5e66b8015f39028`（含 `1876c27c670d4ab26dcb9b4e81693db68f8c77c0`）
   - `UniXNU/NativeMetal` @ `ed1ac63e1560812135eeaf1ef1be6c9f80560351`
   - `UniXNU/DarwinBoot` @ `98f528dd3c367c22de8635254494b52a0d67e343`（含 `869e2af58165b75305c5f6c65a37e05162cdbe98`）
   - `UniXNU/SoftwareAES` @ `e060206f9128b40569edf12b46991828fa4633d3`（含 `b8cecefa720f657311f210a0819df077e518a07f`）
   - `UniXNU/AppleKeyStoreState` @ `309cf58559f4671cc8541c9375440801a698c671`（含 `a6f1434d08d6dbf235a55dfa612d95155aaeb788`）
   - `UniXNU/XnuPrelink` @ `34c80648e10bb08c13c44502e165fab37342049f`（含 `e1b222b7403073fbfd79fedbcbbb2632a313abbd`）
   - `UniXNU/ArmCpu` @ `73c2360509690986d0d44b4da7236a653b91d0d7`（含 `4b81740933a3463e1fffa644ca7ebeb575f9e16b`）
4. **上游 Pong 与社区兄弟仓库**：
   - `Chengdong-Yu/pong-software-aes` @ `54f0365ebeaf`、`Chengdong-Yu/uefi-pong` @ `997ae23d4ef5`
   - `nagatoquin33/UniXNU-diting` @ `8451e9de61c5eb6144bcb888609bff5a5efc34d6`（含 `d374c19501f9733757bc32a515328686dbfaa451`、`22875f514e73c84ef464989b58d0cd63dcf3de5b`）
   - `coreycusick/ios-hotdogg` @ `01fc37139a068fa6be12ae21c4d3e4032db31b8d`（含 `add03fb9307f554de7316c3045f27bdb216c4e05`）及 `coreycusick/ios-guacamole` @ `95b9a3449360fb51555919775ae67bb1976cc7ee`
   - `akshaynexus/OneiOS` @ `98fac8c5d8b4409ae546a486ef2ec37fa5c707f0`、`xaxaapple/s25ver` @ `4b530c764978eff2f55ea5cfcc34a3125126d3c3`、`mariqnetr/hakios-shennong` @ `98a3f97a2aabe057b184818ba090513a66282457`、`lenzhang/UniXNU-xiaomipad8pro` @ `751a0a12a6169c1af1d1d9f3e2b7ae2a8bd004cb`
5. **Linux 主线与小米 SM8475 内核源码**：
   - `torvalds/linux` @ `4f069ab1ec243e6b60dc438772905855c60774e8`（`drivers/media/platform/qcom/iris/{iris_vpu_common.c,iris_vpu2.c,iris_platform_vpu2.c,iris_platform_vpu3x.c,iris_probe.c}`、`drivers/clk/qcom/{videocc-sm8450.c,gcc-sm8450.c}`）
   - `alghiffaryfa19/asphalt-mainline` @ `6c58ad81297913ccb911dca5934354051d3ae483`（`drivers/media/platform/qcom/iris/iris_platform_vpu2.c`）
   - `LowTension/android_kernel_xiaomi_sm8475` @ `39382bf760ccf05a8fb4dddee7138ecac02d4a59`（`techpack/video/driver/platform/waipio/src/msm_vidc_waipio.c`、`techpack/video/driver/variant/iris2/src/msm_vidc_iris2.c`、`techpack/video/driver/vidc/src/venus_hfi.c`）
