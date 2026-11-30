# Phase 3 `VPU-03b`：`VideoToolbox` / `MiniIOSurface` + `ZizhanVpuService` 用户态硬件解码端到端架构与接口真值设计

- **日期**：2026-11-30
- **基线版本**：`9c104aa9844e1fe541cdf600484717ab865808d9`（`wip/2026-11-29-next-candidate`，已合入 `VPU-01` `55b27776` 与 `VPU-02` `682904be` 真机验证成果）
- **目标平台**：Xiaomi MIX Fold 2（`zizhan`，SM8475，12 GiB LPDDR5）运行 iPadOS 18.7.10（`22H374` / Darwin 24）
- **验证级别**：`HOST_VERIFIED`（纯主机静态/二进制反汇编与源码真值调研；零驱动代码改动、零设备写入）

---

## 0. 核心结论速览（Executive Summary）

1. **用户态接入路径唯一正解：内核原生发布 `AppleVideoToolboxParavirtualizationDriver`（`VideoToolboxParavirtualizationSupport` 通道）+ 下沉独立板级引擎 `ZizhanVpuService`**
   - 经对 `22H374` `dyld_shared_cache_arm64` 一手反汇编核查：**`VTRegisterSupplementalVideoDecoderIfAvailable` 在 iPadOS 18（`22H374`）中根本不存在**（Xcode SDK `VTUtilities.h:61` 确认该符号直到 `ios(26.2)` 才引入，`22H374` 符号表命中为 `0`）；`/System/Library/VideoDecoders/*.videodecoder` 插件路径强制置位 `AllowSandboxedDecode = kCFBooleanFalse` 且需改动只读根卷；而 `libpong-ui18.dylib` DYLD 注入受限于 `kern_exec.c`（补丁 `0047`）白名单，无法覆盖系统解码主进程 `mediaserverd`、`mediaplaybackd`、`VTDecoderXPCService` 与 `com.apple.WebKit.GPU`（`.xpc`），也无法拦截 `FigVideoQueue` 对内部 `_VTSelectAndCreateVideoDecoderInstanceInternal` 的直接调用。
   - 相反，**`22H374` 原生完整内置 `VideoToolboxParavirtualizationSupport.framework`（`0x232832000`）与 `ParavirtualizedVideoDecoder`（`0x1929ce38c`）**：任何系统守护进程、WebKit GPU XPC 或第三方沙盒 App 在首次初始化解码器注册表时，都会自动通过 `IOServiceMatching("AppleVideoToolboxParavirtualizationDriver")` 探测内核宿主；当内核未发布该服务或拒绝超规格式时，**毫秒级无感回退至 Apple 原生软解（`H264SW.videocodec` / `VCPHEVC.videocodec`）**。
   - **一手发现的关键协议版本差异**：兄弟项目 `UniXNU-sheng`（面向 iPadOS 26/27）客端发送 `,ver = 5/6`，而 **`22H374`（iPadOS 18.7.10）客端硬编码发送 `guestProtocolVersion = 4`（`0x1929ce594: mov w2, #0x4`）**。底层 5 个 `IOUserClient` selector（`0..4`）及 `'vtpv'` 48 字节大端帧头与 `sheng` 100% 字节级一致，`zizhan` 宿主只需协商兼容 `,ver = 4`（允许 `4..6`）即可零用户态补丁打通全系统硬解。
2. **双层解耦内核架构，彻底消除 `UniXNU-sheng` 的两大历史包袱**
   - **下层 `ZizhanVpuService`（`IOService` + `ZizhanVpuUserClient`，`VPU-03b-1` 交付）**：直接驱动 SM8475 Iris2 HFI Gen2（复用 `ZizhanVpuPlan.h` + `ZizhanVpuDecodePlan.h`），拥有唯一 `PAS 9` 生命周期、`1500 ms` 空闲自动两阶段下电状态机与 APPS SMMU 双 SID `0x2180+0x2187` 页表域，向上暴露干净的 6 个 `ExternalMethod`（`OpenSession` / `Configure` / `DecodeFrame` / `Flush` / `CloseSession` / `QueryStats`），支持独立 CLI `vpu-bench18` 在无 GUI/VideoToolbox 干扰下完成多帧无人值守真机验收。
   - **上层 `ZizhanVtParavirtDriver`（服务名 `AppleVideoToolboxParavirtualizationDriver`，`VPU-03b-2` 交付）**：在内核内直接调用 `ZizhanVpuService` C++ 会话 API（**省去 `sheng` 中多余的 V4L2 ioctl 模拟转换层**），并直接调用本仓 XNU 补丁 `0001` 原生导出的 **`MiniIOSurfaceCopy(surface_id)`** 提取物理页与平面布局（**彻底抛弃 `sheng` 对 `IOSurfaceRootUserClient` selector 4 私有 `0xc68` 字节结构体硬编码偏移的脆弱依赖**）。
3. **`1500 ms` 动态空闲下电 + `<1 W` 深睡零回退闭环**
   - `decs` / `+dec` / `dsup` 查询阶段仅返回静态能力表，**0 寄存器写入、0 固件加载**，开机不播视频时 VPU 100% 维持 `ZIZHAN_VPU_PM_OFF`。
   - 最后一个活跃解码会话关闭（或暂停空闲释放）后 `1500 ms` 到期，100% 执行 `VPU-01/VPU-02` 已在真机实证（`vpu02-h264-r4-1130`：`pas_x0=0, td_rc=0, quarantine=0, asleep_ms=232128`）的 **Step 10 两阶段逆序下电 + SMMU 解映 + APSS DRV2 非零保底恢复（`mmcx=192, mxc=192, cx=64, MM0=floor`）+ 归零 `ZizhanSleep` 繁忙锁**，确保播完停播 `1.5 s` 内回到 `<1 W`（`-219 mA / 952 mW`）深睡基线。

---

## 1. 用户态接入路径最终选型（基于 `22H374` 真值实证）

### 1.1 四条候选技术路线实证对比

我们对 `22H374` 解包共享缓存（`<22H374 dyld_shared_cache_arm64>`）中的 `VideoToolbox.framework`（`0x1927ad000`）与 `VideoToolboxParavirtualizationSupport.framework`（`0x232832000`）、Xcode iOS SDK 头文件、本仓 XNU 补丁（`0001`、`0040`、`0047`）及兄弟仓库 `UniXNU-sheng`（`drivers/QcomIris/kernel/{VtParavirt.cpp,VtHost.cpp,VtWire.h}`）进行了逐指令核查，结论对比如下：

| 评估维度 | 方案 A：`VTRegisterSupplementalVideoDecoderIfAvailable` | 方案 B：`/System/Library/VideoDecoders/*.videodecoder` 插件 | 方案 C：`libpong-ui18.dylib` Hook `VTDecompressionSession*` | **方案 D（推荐）：内核 `AppleVideoToolboxParavirtualizationDriver` + `ZizhanVpuService`** |
| :--- | :--- | :--- | :--- | :--- |
| **`22H374` 符号存在性** | **不存在**（`nm`/符号表 `0` 命中；`VTUtilities.h:61` 标注 `ios(26.2)` 起才可用） | 存在（`_vtLoadVideoDecodersGuts` @ `0x192a1af34` 按固定路径白名单 `dlopen`） | 存在（公共 C 导出符号） | **100% 原生内置且默认激活**（`_vtLoadParavirtualizedVideoDecoders` @ `0x192ad470c`） |
| **进程覆盖范围** | 无效 | 仅限非沙盒进程（`_vtRegisterVideoDecoderWithInfoKeysAndValuesInternal2` @ `0x1929aa6c0` 置 `AllowSandboxedDecode = false`） | **漏掉核心解码进程**：补丁 `0047` 不注入 `mediaserverd`、`mediaplaybackd`、`VTDecoderXPCService` 及 `com.apple.WebKit.GPU`（跳过 `.xpc`/`.appex`） | **全系统 100% 覆盖**：`mediaserverd`、`VTDecoderXPCService`、`com.apple.WebKit.GPU`、Safari、B 站及任意第三方 IPA |
| **内部调用链兼容性** | 无效 | 走标准 `VTVideoDecoder` VTable | **不完整**：`AVPlayer` / `FigVideoQueue` 在框架内部调 `_VTSelectAndCreateVideoDecoderInstanceInternal`，绕过外部 DYLD PLT stub | **100% 原生注册表级集成**：注册为 rating `400` 硬件解码器，高于软解但保留完整自动降级链 |
| **OS 根卷与沙盒改动** | 无效 | 需改写只读根卷 `/System/Library/VideoDecoders/` 并修补沙盒 | 需扩大 `kern_exec.c` 全局 dylib 注入范围，增加系统守护进程崩溃风险 | **零根卷改动、零 XNU 沙盒补丁、零 dylib 注入依赖** |
| **4K / 异常回退安全性** | 无效 | 需插件自行桥接软解 | 需在 Hook 层手动重建软解会话 | **`dsta` 返回 `-12910` 时 Apple `VideoToolbox` 自动切换 `VCPAVC` / `VCPHEVC` 软解** |

> **最终选型结论**：**采用方案 D（双层架构）**——下层建设干净独立的内核服务 `ZizhanVpuService`（供 `vpu-bench18` 直接确定性验证硬件多帧与电源状态机），上层在内核发布 `AppleVideoToolboxParavirtualizationDriver` 对接 `22H374` 原生 `VideoToolboxParavirtualizationSupport`。**不修改任何系统框架或用户态 dylib 即可覆盖全系统媒体栈**。

### 1.2 `22H374` 原生自动发现与传输层 ABI 真值（逐地址核实）

#### （1）自动发现调用链（`VideoToolbox` -> `VideoToolboxParavirtualizationSupport`）
1. 任意进程首次触发视频解码时，`_vtInitializeVideoDecoderRegistry` 先调用 `_vtLoadVideoDecodersGuts`（`0x192a1af34`）加载内置软解（`H264SW.videocodec` -> `VCPAVCRegisterDecoder`、`VCPHEVC.videocodec` -> `VCPHEVCRegisterDecoder`），随后在 `_VTAvoidHardwareDecoders() == 0`（`0x1929aa4d0`）时尾调用 `_vtLoadParavirtualizedVideoDecoders`（`0x192ad470c`）。
2. `_vtLoadParavirtualizedVideoDecoders` 调用 `_VTParavirtualizationIsRunningInGuest`（`0x192a969b0`）-> `___vtParavirtualizationGuestSetup_block_invoke`（`0x192a97ae4`）-> `_VTParavirtualizationGuestSupportSetUpWithHandlers`（`0x232833750`）。
3. `_VTParavirtualizationGuestSupportSetUpWithHandlers`（`0x232833750..0x232833ae0`）执行 `dispatch_once`：
   - 调用 `IOServiceMatching("AppleVideoToolboxParavirtualizationDriver")` + `IOServiceGetMatchingService(kIOMainPortDefault, matching)`；
   - 若未匹配到服务，立即返回 `-19090`（`0xffffb56e`），缓存到 `VideoToolbox` 全局标志 `data_1f2ae287c`，后续零开销直走软解；
   - 若匹配成功，调用 `IOServiceOpen(service, mach_task_self_, /*type=*/0, &connect)` 打开连接；
   - 调用 `IODataQueueAllocateNotificationPort()` 创建 Mach 通知端口，创建串行 GCD 队列 `"com.apple.videotoolbox.paravirtualization.host-to-guest"` 与 `DISPATCH_SOURCE_TYPE_MACH_RECV`，并通过 `IOConnectSetNotificationPort(connect, /*type=*/0, port, 0)` 绑定内核->客端通知；
   - 调用 `_vtParavirtualizationGuestSupportUpdateBuffersForSize(0x4000)` 初始化 `16 KiB` 共享缓冲。

#### （2）进程内（In-Process）与跨进程（OOP XPC）执行模型
- 反汇编 `_VTShouldRunVideoDecodersInProcess`（`0x1929cb08c`..`0x1929cb100`）：检查当前进程是否持有布尔型 Entitlement `"com.apple.videotoolbox.decode-in-process"`（`0x192b2a377`），且在 `FigServer_IsMediaplaybackd()` 为真且启用 OOP 解码时强制置 `0`。
- 因此在 `22H374` 真机运行态下：
  - 沙盒第三方 App、MobileSafari（`com.apple.WebKit.GPU`）通过系统 XPC 解码服务（`VTDecoderXPCService` / `mediaserverd`）或持有该 entitlement 的进程打开 `AppleVideoToolboxParavirtualizationDriver`；
  - 测试工具 `vpu-bench18 --vt` 签入 `com.apple.videotoolbox.decode-in-process = true` 时直接在当前进程内打开 `AppleVideoToolboxParavirtualizationDriver`，两种路径在内核侧统一汇聚为同一个 `AppleVideoToolboxParavirtualizationUserClient` 实例。

#### （3）`AppleVideoToolboxParavirtualizationUserClient` 5 个 ExternalMethod 精确签名

经反汇编 `VideoToolboxParavirtualizationSupport`（`0x232833890..0x232833d40`）核实，`22H374` 的 5 个 selector 与 `UniXNU-sheng/drivers/QcomIris/kernel/VtParavirt.cpp` 完全一致：

| Selector | 调用 API（`22H374` 地址） | Scalar In | Struct In | Scalar Out | 语义与内核行为 |
| :---: | :--- | :---: | :---: | :---: | :--- |
| **`0`** | `_vtParavirtualizationGuestSupportUpdateBuffersForSize` (`0x232833964`) | `1`: `{minSendBytes}`（初始 `0x4000`，按页扩容，上限 `16 MiB`） | `0` | `3`: `{sendCapacity, sendBufUserVA, dataQueueUserVA}` | 分配/扩容客端->内核共享发送缓冲（`IOBufferMemoryDescriptor`）与内核->客端 `IOSharedDataQueue`（建议 `256 KiB`），映射至客端进程地址空间并返回用户态 VA |
| **`1`** | `_VTParavirtualizationGuestSupportRegisterGuestUUID` (`0x232833b58`) | `0` | `16 B` (`CFUUIDBytes`) | `0` | 将解码会话的 16 字节 Guest UUID 注册绑定到当前 `IOUserClient` |
| **`2`** | `_VTParavirtualizationGuestSupportDeregisterGuestUUID` (`0x232833ba0`) | `0` | `16 B` (`CFUUIDBytes`) | `0` | 注销该 Guest UUID 并异步触发残留会话清理 |
| **`3`** | `_VTParavirtualizationGuestSupportSendRawMessageToHost` (`0x232833be8`) | `6`: `{msgBytes, surfID[0..4]}`（最多 5 个关联 `IOSurfaceID`） | `0` | `1`: `{hostStatus}` | 客端在持有全局 `os_unfair_lock`（`0x2687236f0`）期间，将 `'vtpv'` 消息写入 `sendBuf` 后陷入内核；**铁律：内核在 Selector 3 上下文绝不可同步阻塞等待客端回调（如 `Dbuf`），否则必死锁！** |
| **`4`** | `___VTParavirtualizationGuestSupportSetUpWithHandlers_block_invoke` (`0x232833910`) | `0` | `0` | `0` | 客端 `IODataQueueDequeue`（单条上限 `0x4000` 字节）排空通知队列后回调内核，内核若有积压大包或挂起项可继续投递 |

#### （4）`22H374` `'vtpv'` FigAtom 消息协议与 `,ver = 4` 兼容规范
- **帧头（48 B 大端）**：`[0..3] = 0x00000030`、`[4..7] = 'vtpv'`、`[8..11] = msgType`、`[12..15] = flags`（`1` 客端请求、`4` 宿主回复、`2` 宿主请求、`8` 客端回复、`0` 单向通知）、`[16..31] = guestUUID[16]`、`[32..39] = requestID`、`[40..47] = 0`。
- **关键版本兼容点**：`22H374` 在 `decs`（`0x192ad4810`）与 `+dec`（`0x1929ce58c..0x1929ce598`）中发送 `,ver = 4`（`=u32`），并在收到 `+dec` 回复后记录日志：
  `<<<< ParavirtualizedVideoDecoder >>>> %s: guestProtocolVersion %u hostProtocolVersion %u hostInfo %{public}@, guestBuildVersion %{public}@`（`0x192b32935`）。
  宿主回复 `,ver` 时应写 `guestVer >= 4 ? guestVer : 4`（兼容 `4..6`），`,hin` 返回 `bplist00` 字典 `{"BuildVersion": "22H374"}`。
- **完整消息集（`22H374` VTable `0x1e8264c20` 逐项对齐）**：
  - 客端 -> 宿主：`decs`（枚举解码器，回复 `,dec` 数组含 `avc1` 与 `hvc1`/`hev1`，rating `400`）、`+dec`（创建实例，含 `,cid` `,cod` `,ver` `,gin`）、`dsup`（返回 `{"UsingHardwareAcceleratedVideoDecoder": {}}`）、`dcop`（返回 `UsingHardwareAcceleratedVideoDecoder = true`）、`dset`（设置属性）、`dsta`（`StartSession` @ `0x192adf200`，传入 `,fds` QuickTime `ImageDescription`）、`dcan`（`CanAcceptFormatDescription` @ `0x192adf3c4`，检查同编码参数无缝切换 `,can`）、`dsav`（`CopySerializableProperties` @ `0x192adf2cc`）、`dfrm`（`DecodeFrameWithOptions` @ `0x192adfd74`，传入 `,frm` 帧号与 `,sbf` 序列化 `CMSampleBuffer`，回复 `,err = 0, ,inf = 1`）、`dfin`（`FinishDelayedFrames` @ `0x192adf460`）、`dinv`（`Invalidate` @ `0x1929d00f4`）、`-dec`（`Finalize` @ `0x1929d02c8`）。
  - 宿主 -> 客端回调（经 `IOSharedDataQueue` 异步下发，单包严格 `<= 0x4000` 字节）：
    - `Dpba`（`0x1929cece0` 分支）：下发目标像素缓冲池字典 `,pba`（指定 `'420v'`、128 字节行对齐、32 行高度底部扩展、4096 平面页对齐）；
    - `Dbuf`（`0x1929cee00` 分支）：携带 `,frm` 与 `,ppo`，触发客端调用 `_VTDecoderSessionCreatePixelBufferWithOptions`（`0x1929cee74`）分配 `CVPixelBuffer` 并通过 Selector 3 回复 `,pbu`（16B UUID）及 `surfID[0]`（`IOSurfaceID`）；
    - `Demt`（`0x1929cecd0` 分支）：解码完成交还帧（携带 `,frm`、`,ifd` 帧标志、`,pbu` 像素缓冲 UUID、`,dro` 是否丢帧）；
    - `Dfub`（`0x1929cecb0` 分支）：释放未使用的挂起像素缓冲 UUID 列表。

---

## 2. 内核 `ZizhanVpuService` (`IOService` + `IOUserClient`) 精确契约

### 2.1 服务注册、模块归属与沙盒白名单机制

1. **驱动分层与构建隔离**：
   - 遵循 `AGENTS.md` 板级分层铁律，所有新增文件位于 `drivers/PongPower/`（或独立子目录 `drivers/PongPower/vpu/`，挂入 `scripts/build-pong-power-native.py`），命名带 `ZizhanVpu*` / `ZizhanVt*` 前缀，不触碰 `PongPlatform24` 公共标识。
   - 在精简云端 CI 配置（`pong_ipados18_ci_defconfig`，未开启 `CONFIG_XNU_PONG_POWER`）下不参与编译或提供零依赖内联空桩，确保双 defconfig 100% 干净链接。
2. **双服务发布与启动参数门控**：
   - **`ZizhanVpuService`**（`IOService` 类名与匹配名均为 `"ZizhanVpuService"`，客户端 `ZizhanVpuUserClient`）：由 `zizhan_vpu_service=1` 启用（后续在 `ZizhanDailyProfile.h` 验收达标后转默认开启，`zizhan_vpu_service=0` 一键关闭）。当检测到一次性自检 `zizhan_vpu_probe=2/3/4` 正在运行时，等待自检完成 Step 10 下电后再对外接受 `OpenSession`。
   - **`ZizhanVtParavirtDriver`**（`IOService` 类名与匹配名严格为 `"AppleVideoToolboxParavirtualizationDriver"`，客户端 `AppleVideoToolboxParavirtualizationUserClient`）：由 `zizhan_vt_vpu=1` 启用，内部持有 `ZizhanVpuService*` 直接指针。
3. **沙盒（`MiniSandbox` / `Sandbox.kext`）放行真值**：
   - 核查本仓 `patches/xnu-ipados18/0001-pong-darwin24.patch`（`kern_minimac.c:2936` 与 `IOUserClient.cpp:4609-4660`）：
     - `AppleVideoToolboxParavirtualizationDriver` 是 Apple 系统媒体沙盒（`mediaserverd`、`VTDecoderXPCService`、`com.apple.WebKit.GPU` 及应用容器 profile）原生放行的标准虚拟化解码驱动类名，**无需任何 XNU / Sandbox 补丁**；
     - 对于自定义的 `ZizhanVpuService`，复用本仓 `ZizhanAudioService.cpp:140` 与 `PongAdrenoNativeGlue.cpp:53` 已验证的 `native_sandbox_grant()` 机制，在 `ZizhanVpuService::start()` 中设置：
       ```cpp
       setProperty("NativeSandboxGrantProcess",
                   "vpu-bench18,ZizhanCompatSuit,ZizhanDemoApp,mediaserverd,VTDecoderXPCServ");
       ```
       > **注意 16 字节进程名截断细节**：`IOUserClient.cpp:4621` 中 `proc_selfname(name, 17)` 读取 `p_comm` 最多 16 个可见字符（`ZizhanCompatSuite` 截断为 `"ZizhanCompatSuit"`，`VTDecoderXPCService` 截断为 `"VTDecoderXPCServ"`），`native_sandbox_grant` 支持完整名字或前 16 字节前缀匹配，此处显式对齐可确保任何 MAC 策略组合下 100% 放行。

### 2.2 `ZizhanVpuUserClient` ExternalMethod 表与共享内存契约

`ZizhanVpuUserClient` 通过 `IOServiceOpen(service, mach_task_self(), 0, &connect)` 打开，所有结构体采用显式固定宽度整数与 64 位自然对齐，头部含 `abi_version = 0x5a565031u` (`'ZVP1'`)：

| Selector | 名称 | 输入（Scalar / Struct） | 输出（Scalar / Struct） | 功能契约与错误码 |
| :---: | :--- | :--- | :--- | :--- |
| **`0`** | `OpenSession` | `StructIn`: `ZizhanVpuOpenArgs` (32 B) | `StructOut`: `ZizhanVpuOpenOut` (32 B) | 校验 `zizhan_vpu_decode_budget_allow(width, height, fps)` 与并发槽；若硬件处于 `PM_OFF` 则冷启动 Iris2（Steps 0..8）；分配会话槽与 `256 MiB` IOVA 子窗口，发送 `HFI_CMD_OPEN`。超预算返回 `kIOReturnUnsupported`，忙超限返回 `kIOReturnBusy` |
| **`1`** | `Configure` | `StructIn`: `ZizhanVpuConfigArgs` (1088 B，含最大 1024 B `avcC`/`hvcC`/Annex-B extradata) | `ScalarOut[0]`: `min_output_buffers` | 解析或保存 SPS/PPS/VPS 参数集，配置输入格式（`ANNEXB=0` / `AVCC=1` / `HVCC=2`）、输出像素格式（`'420v'`/`'420f'`）与输出序（`DISPLAY_ORDER=0` / `DECODE_ORDER=1`），下发 Stage 1 属性并启动 `PORT_BITSTREAM` |
| **`2`** | `DecodeFrame` | `StructIn`: `ZizhanVpuDecodeArgs` (64 B) | `StructOut`: `ZizhanVpuDecodeOut` (96 B) | 提交共享输入环 `[ring_offset, bytes)` 中的一帧码流（自动完成 AVCC/HVCC -> Annex-B 转换与首帧/IDR 参数集前置），可选绑定目标 `dst_iosurface_id`（`0` 则输出到会话共享输出槽）；支持同步等待出帧或异步排队（`ZIZHAN_VPU_DEC_FLAG_ASYNC`） |
| **`3`** | `Flush` | `StructIn`: `ZizhanVpuFlushArgs` (16 B: `session_id`, `mode`, `timeout_ms`) | `StructOut`: `ZizhanVpuFlushOut` (32 B) | `mode = 0 (DRAIN)`：发送 `HFI_CMD_DRAIN(PORT_BITSTREAM)` 排空重排队列尾帧并保持会话可继续投喂；`mode = 1 (RESET/SEEK)`：执行 `STOP + START` 清空在途帧并在下个 IDR/IRAP 恢复 |
| **`4`** | `CloseSession` | `ScalarIn[0]`: `session_id` | `0` | 幂等执行 `HFI_CMD_STOP(BITSTREAM)` -> `HFI_CMD_STOP(RAW)` -> `HFI_CMD_CLOSE`，解映会话全部 SMMU IOVA，释放 `MiniIOSurface` 引用；若 `active_sessions == 0`，立即启动 **`1500 ms` 空闲下电定时器**（进程崩溃触发 `clientClose` 时自动对名下所有会话执行同一路径） |
| **`5`** | `QueryStats` | `ScalarIn[0]`: `session_id`（`0` 查全局） | `StructOut`: `ZizhanVpuStatsOut` (256 B) | 无锁/轻锁快照读取电源状态 `pm_state`、活跃会话数、累计上下电次数、入/出/丢帧计数、零拷贝/回弹拷贝帧数、SMMU `bank/slots/quarantined`、最近一次 `hfi_err` 及 140 字节 `sfr` 固件断言尾部 |

配套 `clientMemoryForType(uint32_t type, IOOptionBits *options, IOMemoryDescriptor **memory)`：
- `type = 0`（`kZizhanVpuMemInputRing`）：映射当前会话专属 `4 MiB`（`4 x 1 MiB` 或 `2 x 2 MiB`）页对齐用户态可写比特流缓冲，避免每帧大块 `copyin`；
- `type = 1`（`kZizhanVpuMemSharedRawOut`）：仅在 `VPU-03b-1` CLI 直通验证模式（`dst_iosurface_id == 0`）下按需分配映射 `4 MiB` Linear NV12 输出缓冲，供 `vpu-bench18` 直接读取 Y/UV 平面做字节级校验。

```c
/* ZizhanVpuAbi.h 核心结构体精确定义（纯 C11，主机与内核共用） */
#define ZIZHAN_VPU_ABI_VERSION          0x5a565031u /* 'ZVP1' */
#define ZIZHAN_VPU_MAX_HW_SESSIONS      2u          /* 硬并发上限（VtHost 软上限 2 / 硬驱逐 3） */
#define ZIZHAN_VPU_MAX_WIDTH            1920u
#define ZIZHAN_VPU_MAX_HEIGHT           1088u
#define ZIZHAN_VPU_MAX_FPS              60u
#define ZIZHAN_VPU_CMD_TIMEOUT_MS       500u
#define ZIZHAN_VPU_FRAME_TIMEOUT_MS     2000u

typedef struct {
    uint32_t abi_version;
    uint32_t codec;          /* 1 = H.264 (AVC), 2 = HEVC (H.265) */
    uint32_t width;
    uint32_t height;
    uint32_t fps_num;
    uint32_t fps_den;
    uint32_t flags;          /* bit0: DECODE_ORDER, bit1: ZERO_COPY_IOSURFACE */
    uint32_t reserved;
} ZizhanVpuOpenArgs;         /* 32 B */

typedef struct {
    uint32_t session_id;
    uint32_t ring_bytes;
    uint32_t max_frame_bytes;
    uint32_t hw_pm_state;
    uint64_t session_iova_base;
    uint64_t reserved;
} ZizhanVpuOpenOut;          /* 32 B */

typedef struct {
    uint32_t session_id;
    uint32_t flags;          /* bit0: SYNC_WAIT, bit1: KEYFRAME, bit2: EOS */
    uint64_t frame_id;
    int64_t  pts_us;
    uint32_t ring_offset;
    uint32_t bitstream_bytes;
    uint32_t dst_iosurface_id; /* 0 = 输出到 kZizhanVpuMemSharedRawOut */
    uint32_t timeout_ms;
    uint64_t reserved[2];
} ZizhanVpuDecodeArgs;       /* 64 B */

typedef struct {
    int32_t  status;         /* 0 = OK, >0 = EAGAIN/NEED_MORE, <0 = HFI/errno */
    uint32_t out_flags;      /* bit0: HAS_OUTPUT, bit1: ZERO_COPY, bit2: BOUNCE_COPY, bit3: DROPPED */
    uint64_t out_frame_id;
    int64_t  out_pts_us;
    uint32_t coded_width;
    uint32_t coded_height;
    uint32_t crop_left;
    uint32_t crop_top;
    uint32_t crop_width;
    uint32_t crop_height;
    uint32_t y_stride;
    uint32_t uv_stride;
    uint32_t uv_offset;
    uint32_t filled_bytes;
    uint32_t pic_type;
    uint32_t decode_lat_us;
    uint64_t reserved[2];
} ZizhanVpuDecodeOut;        /* 96 B */
```

### 2.3 `1500 ms` 动态空闲电源门控状态机（保 `<1 W` 深睡零回退）

本状态机直接驱动 `drivers/PongPower/ZizhanVpuPlan.h` 中已通过 Gate A 审查与 ASan/UBSan 单测的 `ZizhanVpuPmTracker`（`ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS = 1500u`），在所有路径上建立**四条硬不变量**：

```mermaid
stateDiagram-v2
    [*] --> PM_OFF : 内核启动 (decs/+dec/dsup 静态秒回, 0 MMIO/0 PAS9)
    PM_OFF --> PM_BOOTING : OpenSession / dsta 首个合法流\nzizhan_vpu_note_hw_busy(+1)
    PM_BOOTING --> PM_ACTIVE : Steps 0..8 成功\n(RPMh -> PLL0/GDSC -> SMMU -> PAS9 -> HFI_INIT)
    PM_BOOTING --> PM_OFF : 启动失败 -> 逆序回滚 Step 10\nzizhan_vpu_note_hw_busy(-1)
    PM_ACTIVE --> PM_ACTIVE : 多帧硬解 / 新建或关闭非末尾会话\n(active_sessions >= 1)
    PM_ACTIVE --> PM_IDLE_TIMER : 末尾会话关闭 (active_sessions == 0)\n单次 IOTimerEventSource (+1500 ms)
    PM_IDLE_TIMER --> PM_ACTIVE : <1500 ms 内新会话到达\n取消定时器 (0 ms 热复用!)
    PM_IDLE_TIMER --> PM_POWERING_OFF : >=1500 ms 到期仍 active_sessions == 0
    PM_POWERING_OFF --> PM_OFF : 100% 执行 Step 10 两阶段下电\n+ SMMU 解映 + DRV2 保底恢复\n+ zizhan_vpu_note_hw_busy(-1)
    PM_ACTIVE --> PM_SLEEP_SUSPENDED : ZizhanSleep WillSleep 强制抢占\n(<=300ms 排空关闭会话 + 完整 Step 10)
    PM_IDLE_TIMER --> PM_SLEEP_SUSPENDED : ZizhanSleep WillSleep 立即触发 Step 10
    PM_SLEEP_SUSPENDED --> PM_OFF : ZizhanSleep WillPowerOn / WillNotSleep\n(按需在下一 IDR/IRAP 重建)
```

1. **开机与静默期零唤醒不变量**：
   - `ZizhanVpuService::start()` 与 `AppleVideoToolboxParavirtualizationDriver::start()` **不加载固件、不申请 SMMU Context Bank、不投 RPMh 票、不打开 `VIDEO_CC` 时钟**。
   - 当 `mediaserverd` / `VTDecoderXPCService` 启动并发送 `decs`、`+dec`、`dsup`、`dcop` 时，内核直接返回内存中的静态编解码器描述字典（`avc1` / `hvc1` / `hev1`，`<= 1920x1088@60`），`pm_state` 保持 `ZIZHAN_VPU_PM_OFF`，繁忙锁保持 `0`。
2. **`1500 ms` 空闲自动两阶段彻底下电不变量**：
   - 使用 `IOTimerEventSource` **单次触发**（`setTimeoutMS(1500)`），严禁周期性轮询线程。
   - 定时器到期且在 `vpu_hw_lock` 下确认 `active_sessions == 0` 后，**100% 严格按 `VPU-01/VPU-02` 真机零误差验证通过的 Step 10 序列下电**：
     1. 确认所有 HFI 会话已完成 `HFI_CMD_CLOSE`（**严禁在 `PAS_SHUTDOWN(9)` 前发送 `HFI_CMD_POWER_COLLAPSE`**，避免 Xtensa 自进入 PC 与 AP 侧控制器下电竞争）；
     2. 调用 Gunyah/TZ `PAS_SHUTDOWN(9)` 并校验 `x0 == 0`；
     3. 执行两阶段 `MVS0 -> MVS0C` 下电：读取 `WRAPPER_CORE_POWER_STATUS (0x000b0080)` 门控 `VCODEC_SS_IDLE0..3`，完成 `WRAPPER_DEBUG_BRIDGE_LPI_CONTROL` `0x7 -> 0x0` 全握手，依次关断 `VIDEO_CC_MVS0_CBCR` -> `MVS0_GDSCR` -> `MVS0C_GDSCR` -> `GCC_VIDEO_AXI0_CLK_ARES` `1000 us` 脉冲 -> RCG2 停靠 `BI_TCXO` -> 关断 `VIDEO_CC_PLL0`（保留 `GCC_VIDEO_AHB_CLK` 与 `XO_CLK` 常开）；
     4. 在 `pong_smmu_lease_lock()` 下调用 `ArmSmmu4KDisableOwnedContext` 禁用 Context Bank，恢复双 SMR/S2CR 槽位（`0x2180` 与 `0x2187`），并在 `quarantine == 0` 时释放页表；
     5. **恢复 APSS DRV2 共享电源轨非零保底投票**：`mmcx = 192 (SVS_L1)`、`mxc = 192 (SVS_L1)`、`cx = 64 (LOW_SVS)`、`MM0 = boot init floor | BCM_COMMIT`（绝不写 `0`，保护 120 Hz DPU 扫描输出不断流）；
     6. 置 `pm_state = ZIZHAN_VPU_PM_OFF`，释放 `ZizhanSleep` 硬件繁忙计数（`zizhan_vpu_sleep_busy = 0`）。
   - 至此，硬件状态与从未启动过 VPU 的冷机状态 **100% 等价**，灭屏后由 `ZizhanStandbyRpmh` 压低睡眠总线投票并进入 `-219 mA / 952 mW`（`<1 W`）深睡。
3. **系统睡眠（`ZizhanSleep`）协同与抢占不变量**：
   - 在 `drivers/ArmDTPlatform/ZizhanSleepPlan.h` 的 `zizhan_autosleep_due()` 中接入 `vpu_busy`（与 `audio_busy`、`cam_busy` 并列）：屏幕点亮或后台正在硬解期间禁止误触发自动睡眠；
   - 当用户主动短按电源键或合盖触发 `IOPMrootDomain` `kIOMessageSystemWillSleep` 时，`ZizhanSleep.h` 在 600 ms 相机排空旁调用 `zizhan_vpu_sleep_preempt()`：若处于 `IDLE_TIMER` 则立即取消定时器提前执行 Step 10；若仍有残留活跃会话，则在 `<= 300 ms` 预算内强制 `STOP + CLOSE` 会话（保存 `VtHost` 的 `dsta` 启动参数与最近 sync sample 重放缓存）并完整执行 Step 10 下电，100% 释放繁忙锁放行 CPU 1..7 `PSCI CPU_OFF` 深睡。唤醒后首个帧到达时自动透明热恢复会话。

### 2.4 SMMU 双 SID `0x2180+0x2187` 与 `MiniIOSurface` 内存安全设计

#### （1）`MiniIOSurface` 内核直取与 `128 × 32 = 4096` 零拷贝数学恒等式
- 核查本仓 `patches/xnu-ipados18/0001-pong-darwin24.patch`（第 `6812..7550`、`9076` 行）：
  - XNU 内核已原生导出 `MiniIOSurface *MiniIOSurfaceCopy(uint32_t id)` 与 `void MiniIOSurfaceDrop(MiniIOSurface *s)`；
  - `MiniIOSurface::init` 通过 `IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task, kIODirectionInOut | kIOMemoryKernelUserShared, PAGE_SIZE + alloc, PAGE_SIZE)` 分配底层内存：第 `0` 页（`0..0xfff`）固定为 `minisurf_shared + minisurf_aux`，**像素数据首地址 `s->kpixels = s->kbase + PAGE_SIZE` 天然对齐 4 KiB 页边界**！
- **零拷贝几何完全匹配证明**：
  - Iris2 `HFI_COLOR_FMT_NV12 (0x02)` 要求：`y_stride = ALIGN(width, 128)`，`y_scanlines = ALIGN(height, 32)`，UV 平面起始字节偏移 `uv_offset = y_stride * y_scanlines`，`uv_stride = ALIGN(width, 128)`。
  - 注意到恒等式：**$\text{128 B} \times \text{32 rows} = \text{4096 B}$（恰好 1 个 4 KiB 物理页！）**。对于任意正整数分辨率 $(W, H)$，$\text{ALIGN}(W, 128) \times \text{ALIGN}(H, 32)$ **恒为 `4096` 的整数倍**！
  - 因此，`VtHost` 在 `dsta` 阶段通过 `Dpba` 向客端 `VideoToolbox` 下发像素缓冲池属性字典时，只需精确指定：
    - `PixelFormatType = 875704438`（`'420v'`，full-range 流用 `'420f'` `875704422`）
    - `Width = width`, `Height = height`
    - `BytesPerRowAlignment = 128`（覆盖 `MiniIOSurface` 默认的 `64`）
    - `ExtendedPixelsBottom = ALIGN(height, 32) - height`
    - `PlaneAlignment = 4096`
  - `MiniIOSurface::init` 据此算出的 `planes[0]`（`offset = 0, bpr = ALIGN(W,128), height_padded = ALIGN(H,32)`）与 `planes[1]`（`offset = ALIGN(W,128) * ALIGN(H,32), bpr = ALIGN(W,128)`）与 Iris2 硬件 NV12 DMA 布局 **100% 逐字节重合，实现真正的 0 CPU 拷贝直写 `IOSurface`**！
- **非对齐回弹拷贝兜底（Bounce-Copy Fallback）**：
  - 若上层调用者在 `VTDecompressionSessionCreate` 中强行覆盖 `destinationImageBufferAttributes`（例如强制 `BytesPerRowAlignment = 64`、无 `ExtendedPixelsBottom`、或传入用户态自管内存 `s->client != nullptr`），内核在首次绑定该 `MiniIOSurface` 时检查：
    ```c
    bool zero_copy_ok = (s->memory != nullptr) && (s->client == nullptr) &&
                        (s->format == '420v' || s->format == '420f') &&
                        (s->planeCount == 2) &&
                        (s->planes[0].offset == 0) &&
                        (s->planes[0].bpr == zizhan_vpu_nv12_y_stride(w)) &&
                        (s->planes[1].bpr == zizhan_vpu_nv12_uv_stride(w)) &&
                        (s->planes[1].offset == zizhan_vpu_nv12_y_stride(w) * zizhan_vpu_nv12_y_scanlines(h)) &&
                        (s->allocSize >= zizhan_vpu_nv12_buffer_size(w, h));
    ```
  - 一旦任一条件不满足，自动回退至会话内部预映射的 `IOBufferMemoryDescriptor` Linear NV12 槽接收硬件 DMA，完成后按行拷贝有效 `width × height` Y 与 `width × (height/2)` UV 到 `s->pixels() + s->planes[p].offset`，递增 `__atomic_add_fetch(&s->shared()->seed, 1, __ATOMIC_RELEASE)`，确保 100% 兼容任意奇异缓冲配置。
  - **Cache 一致性铁律**：由于 `MiniIOSurface` 用户态/GPU Turnip 映射为 Write-Back Cacheable，而 Iris2 `SID 0x2187` 写 DRAM 不经过 CPU L1/L2 私有缓存，零拷贝入队前必须对 `[kpixels, kpixels + buf_size)` 执行 `dc civac`（Clean & Invalidate to PoC，清除 CPU 脏行防止写回覆盖 DMA），出帧交还 `Demt` 前再次执行 `dc civac` + `dsb sy` 并递增 `seed`，确保 Adreno 730 Turnip / CPU 读到最新像素！

#### （2）共享 SMMU 域 + 会话子池 + `ArmSmmu4KLive` 动态映射 + Quarantine 防 UAF
- **SMMU 拓扑与 IOVA 空间划分**：
  - SM8475 Iris2 仅有唯一一对硬件 Stream ID：`SID 0x2180`（mask `0x0400`，固件队列/比特流/内部 BIN/COMV/LINE/PERSIST 缓冲，只走 32-bit Non-Pixel 域）与 `SID 0x2187`（mask `0x0400`，QC08C DPB 与 Linear NV12 RAW 输出缓冲）。
  - 因此，`ZizhanVpuService` 在 `PM_BOOTING` 阶段申请 **1 个共享 Context Bank（`ASID 0x2180`）+ 2 个 SMR/S2CR 槽位**，使用本仓已完备验证的 **`drivers/PongAdreno/ArmSmmu4K/ArmSmmu4KLive.h`** 初始化动态 4K 页表池（预分配中间级 L1/L2/L3 页表页，全部叶表项初始为 invalid）：
    - `[0x25800000, 0x25c00000)`（`4 MiB`）：全局 HFI Command/Message/Debug Queue + `+0x3fe000` `8 KiB` SFR（`PM_BOOTING` 期间一次性映射，整个 `PM_ACTIVE` 周期常驻）；
    - `[0x26000000, 0x36000000)`（`256 MiB`）：Session 0 专属 IOVA Arena（内部缓冲 + 输入环 + `MiniIOSurface` 散列 4K 页槽，每段前后强制留 `4 KiB` 未映射 Guard Page）；
    - `[0x36000000, 0x46000000)`（`256 MiB`）：Session 1 专属 IOVA Arena；
    - `[0x46000000, 0x56000000)`（`256 MiB`）：Session 2 软驱逐过渡备用 Arena（远低于 `0xe0000000` 32-bit 固件天花板）。
- **`MiniIOSurface` 物理页校验与按 ID 缓存映射**：
  - 从 `s->memory` 偏移 `PAGE_SIZE` 起按 `4096 B` 枚举每页物理地址 `pa`，逐页强制执行 `zizhan_vpu_pa_range_valid(pa, 4096)`（`< 64 GiB` 36-bit 上限、4K 对齐、不落入 `[0x85700000, 0x85e00000)` `video_region`）；若有任意一页不满足，拒绝零拷贝并无缝切回 Bounce-Copy。
  - 因为 `VideoToolbox` 的 `CVPixelBufferPool` 会循环复用固定的 `6..16` 个 `IOSurfaceID`，会话内建立 `SurfaceSlotCache[32]`：首次见到某 `surface_id` 时调用 `MiniIOSurfaceCopy(id)` 获取强引用，并在 `pong_smmu_lease_lock()` 下调用 **`ArmSmmu4KLiveMapContextBatchExclusive`** 一次性写入该 surface 全部 4K 叶表项、刷洗页表缓存并执行单次 ASID TLB 同步；后续数百帧再次使用同一 `surface_id` 时 **直接命中已映射 IOVA，0 页表修改、0 锁竞争**！
- **与 `ZizhanCamCapture` / `ZizhanSlpi` / `PongAdreno` 零冲突共存**：
  - 所有访问 APPS SMMU 全局寄存器（SMR/S2CR 扫描、Context Bank 启停、`ArmSmmu4KLive` 页表事务与 TLB 同步）的操作，100% 包裹在 `pong_smmu_lease_lock()` / `pong_smmu_lease_unlock()` 内，且持锁期间仅做纯内存/MMIO 寄存器读写（`< 500 us`），绝不睡眠或等待固件响应。
- **异常 Quarantine 绝不 UAF 铁律**：
  - **解映生命周期定序**：`HFI_CMD_STOP(PORT_RAW)` / `HFI_CMD_CLOSE`（或异常时 `PAS_SHUTDOWN(9)` 彻底停死硬件 DMA） **必须先于** `ArmSmmu4KLiveUpdateContextBatch(map=0)` / `ArmSmmu4KDisableOwnedContext`，而 SMMU 页表解映与 TLB 同步成功 **必须先于** `MiniIOSurfaceDrop(s)` 与 `IOBufferMemoryDescriptor::release()`！
  - 若 SMMU 解映或 Context Bank 禁用返回任何非 `ArmSmmu4KSuccess` 状态（或 `must_retain_resources != 0`），立即置位全局熔断标志 `gVpuSmmuQuarantined = 1`，**故意泄漏（永久 retain，绝不调用 `MiniIOSurfaceDrop` 或 `release()`）该页表、HFI 队列、内部缓冲及当时已映射的 `MiniIOSurface` 实例**，保证其底层物理页在本次开机周期内绝不回到 XNU `vm_page` 空闲池，从根源上杜绝 DMA Use-After-Free！

---

## 3. 从 `probe=3/4` 到真实多帧流的最小增量清单

下表精确界定现有 `drivers/PongPower/ZizhanVpuDecodePlan.h`（`VPU-02` 已真机验证 H.264，`VPU-03a` 正在合入 HEVC）的直接复用边界与新增模块清单：

| 子模块 | 复用 / 新增 | 既有资产或新增文件 | 精确工程规格与 SM8475 `vpu20_4v.mbn` 约束 |
| :--- | :---: | :--- | :--- |
| **HFI Gen2 封包与会话状态机骨架** | **100% 复用** | `ZizhanVpuDecodePlan.h` | 复用 `HFI_CMD_OPEN` / `SUBSCRIBE_MODE` / `START` / `BUFFER` / `SETTINGS_CHANGE` / `RESUME` / `DRAIN` / `STOP` / `CLOSE` 编解码与 `[0x03000100..0x03000177]` 属性校验；**严禁发送 VPU3 专属 `0x03000193 (COMV_BUFFER_COUNT)` 与 `0x03000184 (OPB_ENABLE)`** |
| **H.264 / HEVC 内部缓冲大小计算与 Bank 0 签名保持** | **100% 复用** | `ZizhanVpuDecodePlan.h` (+ `VPU-03a` HEVC) | 复用 H.264 与 HEVC 的 `BIN` / `COMV` / `NON_COMV` / `LINE` / `PERSIST` / `QC08C DPB` / `Linear NV12` 公式；Stage 3 释放 Bank 0 时严格回传 Stage 1 注册时的原始 `(base_address, buffer_size)`，且不在 `RESUME` 前阻塞死等延迟的 96B `RELEASE_DONE` |
| **1. `avcC` / `hvcC` -> Annex-B 流式转换器** | **新增（纯 C）** | `ZizhanVpuNalConvert.h` | 解析 QuickTime `ImageDescription`（`=fds`）中的 `avcC`（提取 1/2/4 字节长度前缀宽度、SPS、PPS）与 `hvcC`（提取长度前缀宽度、VPS、SPS、PPS、`numTemporalLayers`）；首帧及每个 IDR（AVC type 5）/ IRAP（HEVC types 16..21）前自动前置带 `00 00 00 01` 的参数集；将每帧 `sdat` 长度前缀 NAL 转为 `00 00 00 01` Annex-B，拦截整数溢出或截断包 |
| **2. 多槽输入环与 `frame_id <-> PTS` 映射表** | **新增（纯 C）** | `ZizhanVpuMultiPlan.h` | 将 `probe=3` 单槽 `bitstream` 扩展为 `4..8` 槽输入环（每槽 `1..2 MiB`）；将单调 `frame_id` 写入 `ZizhanVpuHfiBuffer::timestamp`，旁路维护 256 项环形表记录 `{frame_id, pts_us, guest_req_id, flags}`；收到 `PORT_BITSTREAM` 96B 返回包即释放对应输入槽 |
| **3. 解码序（`0x0300015b`）与显示序双模式输出控制** | **新增（~60 行）** | `ZizhanVpuMultiPlan.h` | 已核实本地 `vpu20_4v.mbn` 内置 `HFI_PROP_DECODE_ORDER_OUTPUT (0x0300015b)`（合法落在 `<= 0x177` 跳转表内）：<br>• **`VtHost` 模式默认开启 `0x0300015b = 1`（解码序零延迟出帧）**：解决含 B 帧流在客端同步 `dfrm` 下被固件扣留等待重排导致的死等超时，交由 Apple `VideoToolbox` 原生重排队列按 `PTS` 重排显示；<br>• **`ZizhanVpuUserClient` 裸调支持 `DISPLAY_ORDER`（默认）与 `DECODE_ORDER` 双模式**：显示序由固件 `QC08C` DPB 自动完成 I/P/B POC 重排，流尾经 `HFI_CMD_DRAIN(PORT_BITSTREAM)` 刷出尾帧 |
| **4. `PORT_RAW` 输出槽闭环回收流水线** | **新增（纯 C）** | `ZizhanVpuMultiPlan.h` | `QC08C` 内部 DPB 缓冲（`fw_min` 个，1080p H.264 典型 `8..18` 个）常驻固件内部作参考帧池；`PORT_RAW` 维持 `6..12` 个在飞 Linear NV12 槽（`MiniIOSurface` 零拷贝槽或内部缓冲槽），每当一帧消费/交还 `Demt` 后立即获取下一空闲槽通过 `HFI_CMD_BUFFER(PORT_RAW)` 重新入队 |
| **5. 流中动态分辨率切换（`DynamicIpsc`）** | **新增（~120 行）** | `ZizhanVpuMultiPlan.h` | 处理播放中途自适应码率切换触发的二次 `PORT_SETTINGS_CHANGE`：排空在飞 `PORT_RAW` -> `HFI_CMD_STOP(RAW)` -> 按原签名释放旧尺寸 Bank 1 / DPB -> 通知 `VtHost` 发送新 `Dpba` 更新 `IOSurface` 几何 -> 分配映射新缓冲 -> `START(RAW)` + `RESUME(BITSTREAM)` |
| **6. `INTID 206` 硬件中断驱动唤醒** | **新增（内核适配）** | `ZizhanVpuService.cpp` | 绑定设备树 `vidc@0x0aa00000` 中断（SPI 174 = GIC `INTID 206`）至 `IOInterruptEventSource`，在 ISR/Filter 中写 `WRAPPER_INTR_CLEAR (0xb0014)` 与 `CPU_CS_A2HSOFTINTCLR (0xa101c)` 并唤醒会话工作线程，将 `probe=3` 的 `IODelay/IOSleep` 轮询升级为零忙等事件驱动（保留 `5 ms` 超时兜底） |

---

## 4. 分阶段可真机无人值守验收的最小里程碑拆分

严格遵循“小步闭环、每步可真机无人值守独立验收、默认零回退”原则，将 `VPU-03b` 拆分为 3 个递进里程碑（均以后置 USB-A `cycle.sh` 临时 `fastboot boot` + `pong_autoreset` 自动回退执行）：

### 4.1 Step 1（`VPU-03b-1`）：`ZizhanVpuService` + `1500 ms` 动态上下电 + `vpu-bench18` 多帧硬解闭环

- **范围与交付物**：
  - 纯 C 计划与转换头：`drivers/PongPower/ZizhanVpuAbi.h`、`ZizhanVpuNalConvert.h`、`ZizhanVpuMultiPlan.h`；
  - 内核服务：`drivers/PongPower/ZizhanVpuService.{h,cpp}`（含 `ZizhanVpuUserClient`、`INTID 206` 中断源、`ArmSmmu4KLive` 映射、`1500 ms` 空闲 Step 10 自动上下电与 `ZizhanSleep` 抢占钩子，受 `zizhan_vpu_service=1` 门控，默认 `0`）；
  - 独立用户态基准工具：`userland/vpu-bench18.c`（自包含生成版权干净的 120 帧 H.264 I/P/B AVCC 流与 HEVC HVCC 流，通过 `ZizhanVpuUserClient` 连续硬解并校验每帧 Y/U/V 像素指纹与吞吐率）；
  - 主机门禁测试：`tools/zizhan/tests/zizhan-vpu-service.{c,py}`（覆盖 AVCC/HVCC 畸形包边界、多帧环形队列、DynamicIpsc、`1500 ms` 空闲上下电循环与睡眠抢占状态机，通过 macOS Clang + Linux `gcc:14` ASan/UBSan 及双 defconfig 内核编译）。
- **真机无人值守验收判据（`PASS` 标准）**：
  1. 启动后运行 `vpu-bench18` 前：`QueryStats` 显示 `pm_state == OFF`、`hw_power_ons == 0`；
  2. 连续硬解 `>= 120` 帧 720p/1080p H.264（含 SPS/PPS + I/P/B）与 HEVC（待 `VPU-03a` 合入后联测，否则先验 H.264 多帧并显式标记 HEVC `SKIP`）：`frames_out == frames_in`、像素校验 `0` 误差、1080p 解码吞吐 `>= 60 fps`、`quarantine == 0`、`fsr == 0x400/0x0`；
  3. `CloseSession` 后静置 `2000 ms` 再次 `QueryStats`：`pm_state == OFF`、`hw_power_offs == 1`、`zizhan_vpu_sleep_busy == 0`；紧接着再次运行第二轮 120 帧硬解（验证 `OFF -> ACTIVE -> OFF -> ACTIVE -> OFF` 热循环 100% 幂等，`hw_power_ons == 2, hw_power_offs == 2`）；
  4. 测试结束后自动灭屏进入平台深睡：`asleep_ms >= 180,000`、`cpu_off_fail == 0`、纯电池睡眠放电维持 `< 1 W` 基线，`0 panic / 0 SError / 0 VMFAULT`，按时回退 Android。

### 4.2 Step 2（`VPU-03b-2`）：`AppleVideoToolboxParavirtualizationDriver` + `MiniIOSurface` 零拷贝标准 API 闭环

- **范围与交付物**：
  - 协议与宿主桥接层：`drivers/PongPower/ZizhanVtWire.h`、`ZizhanVtParavirt.{h,cpp}`、`ZizhanVtHost.{h,cpp}`（兼容 `22H374` `,ver = 4`，直连 `ZizhanVpuService` 与 `MiniIOSurfaceCopy` 零拷贝 + 非对齐 Bounce-Copy 兜底，受 `zizhan_vt_vpu=1` 门控）；
  - 主机门禁测试：`tools/zizhan/tests/zizhan-vt-wire.{c,py}`（覆盖 `bplist00` 编解码、`'vtpv'` `,ver=4` 全消息回环、超长消息分片与畸形 FigAtom 模糊测试）；
  - 用户态标准 API 验证：`vpu-bench18 --vt` 与 `ZizhanCompatSuite` 新增标准 `VTDecompressionSessionCreate` + `VTDecompressionSessionDecodeFrame` 测试项（零私有符号调用）。
- **真机无人值守验收判据（`PASS` 标准）**：
  1. `VTCopySupportedPropertyDictionaryForEncoder` / `VTSessionCopyProperty(..., kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder)` 返回 `kCFBooleanTrue`；
  2. `vpu-bench18 --vt` 通过系统原生 `VideoToolbox.framework` 解码 1080p H.264/HEVC MP4 样本流：每帧 `CVPixelBufferGetIOSurface(pixelBuffer) != NULL`，像素抽样校验 `PASS`，`QueryStats` 证实默认路径 `zero_copy_frames == frames_out` 且 `bounce_copy_frames == 0`；
  3. 负向对照测试：① 强制传入 `BytesPerRowAlignment = 64` 时自动命中 `bounce_copy_frames > 0` 且像素无损；② 传入 `3840x2160` 4K 流时 `dsta` 返回 `-12910`，`VideoToolbox` 自动无缝回退软解成功出帧；
  4. 销毁 `VTDecompressionSession` 后 `1.5 s` 内 VPU 自动完成 Step 10 下电，后续平台深睡 `<1 W` 零回退。

### 4.3 Step 3（`VPU-03b-3`）：1080p60 热控压力、多会话驱逐与 Safari / B 站 / 系统播放器联调

- **范围与交付物**：
  - 多会话软硬驱逐（`Soft=2, Hard=3` LRU `makeRoom` + Sync Sample 重放缓冲 `MaxReplay=16`）、HEVC 时间层过载丢帧保护、以及播放中直接按电源键睡眠/唤醒恢复加固；
  - 无人值守 15 分钟浸泡测试（`AVPlayer` 本地 1080p60 MP4 循环播放 + `MobileSafari` `<video>` 标签 + 第三方视频 App 实测 + 5 次锁屏深睡/唤醒穿插）。
- **真机验收判据（`PASS` 标准）**：
  - 15 分钟内 `0 panic / 0 SError / 0 VMFAULT / quarantine == 0`，TSENS CPU/GPU 峰值温度 `< 80 °C`，`MiniIOSurface` 与内核 `IOMalloc` 净泄漏为 `0`，120 Hz Metal 合成帧率稳定（按 `AGENTS.md` 性能规范同时记录样本数、中位数/P90 帧间隔及完整截图验证可见视频画面，不以面板刷新率冒充视频帧率），停播息屏后 `<1 W` 深睡正常。

---

## 5. 风险矩阵与红线对照

| 编号 | 风险场景 | 触发根因 | 架构级预防与熔断对策 |
| :---: | :--- | :--- | :--- |
| **R-01** | `22H374` `VideoToolbox` 静默拒绝硬解或握手失败 | `22H374` 客端发 `,ver = 4`，若照搬 `sheng` 硬编码只认 `,ver >= 5` 会导致 `+dec` 失败 | `ZizhanVtHost` 显式兼容 `,ver` `4..6`（回显客端请求的协议版本），并在主机单测中固定回放 `22H374` 真实二进制消息向量 |
| **R-02** | 客端与内核互锁死锁（进程卡死在 `VTDecompressionSessionDecodeFrame`） | 客端在 Selector 3 持全局 `os_unfair_lock`（`0x2687236f0`）陷入内核；若内核在 Selector 3 线程同步发 `Dbuf` 并等客端通过 Selector 3 回复，必死锁 | **铁律**：Selector 3 仅将请求入队或立即返回 `,inf = 1`；所有 `Dbuf` / `Demt` 交互 100% 由会话专属内核工作线程异步经 `IOSharedDataQueue` 发起 |
| **R-03** | 客端 `os_unfair_lock_recursive_abort` 崩溃 | 播放器收齐所需帧后在 `Demt` 回调外销毁会话，若迟到的重排尾帧在 `dinv` 期间重入锁触发递归锁中止（`sheng` 11-04 实踩坑） | `VtHost` 默认启用 `HFI_PROP_DECODE_ORDER_OUTPUT (0x0300015b) = 1` 消除固件内部滞留帧；`dinv` 置 `invalidating = true` 后立即停止向客端投递 `Demt` |
| **R-04** | `MiniIOSurface` 提前释放导致 SMMU DMA Use-After-Free（内核随机内存踩踏） | 用户态异常退出释放 `CVPixelBufferPool`，若物理页在 Iris2 `SID 0x2187` 仍在写或 SMMU 未解映前回到 XNU 空闲页池，必引发致命踩踏 | 绑定零拷贝槽时调用 `MiniIOSurfaceCopy` 持有内核强引用；严格执行 `STOP/CLOSE (或 PAS_SHUTDOWN) -> ArmSmmu4K 解映 + TLB 同步 -> MiniIOSurfaceDrop`；解映失败立即置 `gVpuSmmuQuarantined=1` 并永久保留该 `MiniIOSurface` 绝不释放 |
| **R-05** | SM8475 `vpu20_4v.mbn` 返回 `0x04000003` / `0x05000003` 固件崩溃 | 误发 VPU3 属性 `0x03000193`，或 Stage 3/DynamicIpsc 释放 Bank 0 时传入重算后的新尺寸而非注册时的旧尺寸 | 100% 复用 `ZizhanVpuDecodePlan.h` 已过真机验证的 `[0x03000100..0x03000177]` 白名单与原始 `(base_address, buffer_size)` 槽位签名账本 |
| **R-06** | 下电后 120 Hz 内外屏黑屏或 NOC SError | 下电时把共享 APSS DRV2 `mmcx`/`mxc`/`MM0` 投票清 `0`，或未完成 `MVS0 -> MVS0C` LPI 握手及 `PAS_SHUTDOWN(9)` 先行顺序 | 严格复用 `ZizhanVpuPlan.h` Step 10：先 `PAS_SHUTDOWN(9)` 再两阶段 `MVS0/MVS0C` 下电，RPMh 严格恢复至 `zizhan` DT 非零初始保底（`192/192/64/floor`） |
| **R-07** | 零拷贝画面花屏/横纹（Cache 脏行覆盖或 Stride 错位） | CPU 缓存脏行在 DMA 期间回写覆盖 NV12，或调用方自定义非 128 对齐 `IOSurface` | 入队前与出帧后双向执行 `dc civac` + `dsb sy` 并更新 `minisurf_shared::seed`；几何不满足 `128×32` 时 100% 自动降级 Bounce-Copy |
| **R-08** | 多标签页/锁屏播放器撑爆内存或耗尽会话槽 | Safari/系统壁纸同时打开多个解码器但延迟销毁，占满 `IOSurface` 池与 IOVA | 限制 `SoftDeviceSessions = 2, HardDeviceSessions = 3`，超限时自动 LRU 驱逐空闲会话（保留最近 16 帧 sync sample 供无缝恢复）；`>1080p60` 在 `dsta` 直接返回 `-12910` 交软解 |
| **R-09** | 后台暂停视频阻止系统进入 `<1 W` 深睡 | 会话打开后暂停不发 `CloseSession`，若长期持有硬件电源与睡眠繁忙锁将导致待机漏电 `~1.8 W` | ① 会话连续空闲无输入超时自动释放底层硬件会话并触发 `1500 ms` Step 10 下电；② `ZizhanSleep` `WillSleep` 强制抢占排空下电 |
| **R-10** | `IOSharedDataQueue` 单包溢出丢消息 | `22H374` 客端 `IODataQueueDequeue` 栈缓冲上限固定为 `0x4000`（`16 KiB`） | 宿主写入 `IOSharedDataQueue` 的每条消息硬校验 `size <= 0x4000`（`Dpba`/`Dbuf`/`Demt` 实际仅 `80..512 B`） |

### 泳道 C 红线核查清单
- [x] 未执行任何 `adb` / `fastboot` / `cycle.sh` 设备或 USB 命令；
- [x] 未触碰 `$ZIZHAN_SRC/work/pong-work` 或运行 `ci_kernel.sh`；
- [x] 未修改 `main` 分支，未改动任何内核/驱动/用户态源码文件（仅新增本设计文档与更新 `porting.toml`）；
- [x] 零 Apple 二进制、零高通专有固件（`vpu20_4v.mbn` 仅本地只读校验，绝不入库）、零本机私有路径或用户名入库。

---

## 6. 权威核查来源索引（Sanitized Primary References）

1. **本仓已验证实现与补丁**：
   - `drivers/PongPower/ZizhanVpuPlan.h`（SM8475 Iris2 10 步硬件握手、两阶段逆序下电、`1500 ms` `ZizhanVpuPmState` 状态机与 `1920x1088@60` 预算门控）
   - `drivers/PongPower/ZizhanVpuDecodePlan.h` & `ZizhanVpuBringup.h`（`VPU-01/VPU-02` 真机验证通过的 HFI Gen2 会话编解码、Bank 0 签名校验、双 SID `0x2180+0x2187` 映射与 Quarantine）
   - `drivers/PongAdreno/ArmSmmu4K/ArmSmmu4KLive.h` & `drivers/PongPower/ZizhanCamCapture.h`（`pong_smmu_lease_lock` 全局租约与动态 4K 页表增量更新/审计）
   - `drivers/ArmDTPlatform/ZizhanSleep.h` & `ZizhanSleepPlan.h`（`<1 W` 平台深睡协调器与 `audio_busy`/`cam_busy` 繁忙门控）
   - `patches/xnu-ipados18/0001-pong-darwin24.patch`（`MiniIOSurfaceCopy`/`MiniIOSurfaceDrop`、`s->kpixels = s->kbase + PAGE_SIZE`、`MiniSandbox` 与 `native_sandbox_grant` 16 字节 `p_comm` 匹配逻辑）
   - `patches/xnu-ipados18/0047-zizhan-app-inject-and-cam-sysctl.patch`（`kern_exec.c` `/pong/libpong-ui18.dylib` 注入范围边界）
2. **兄弟项目参考**：
   - `UniXNU/UniXNU-sheng`：`drivers/QcomIris/kernel/{VtParavirt.cpp,VtHost.cpp,VtWire.h}`、`drivers/QcomIris/src/{IrisSession.c,IrisBuffers.c}`（对比识别出 `,ver=4` vs `v5/v6`、`0x03000193` VPU3 差异及 `MiniIOSurfaceCopy` 替代 `0xc68` 逆向偏移的优化空间）。
3. **目标系统只读真值（不入库）**：
   - iPadOS 18.7.10（`22H374`）`dyld_shared_cache_arm64`：`VideoToolboxParavirtualizationSupport`（`0x232833750..0x232833d40`）与 `VideoToolbox`（`0x1929aa480..0x1929aa968`、`0x1929cb08c`、`0x1929ce38c..0x1929d0ae4`、`0x192a1af34`、`0x192a969b0..0x192a97c94`、`0x192ad470c`、`0x192adf200..0x192adff68`）。
   - SM8475 本地 `vpu20_4v.mbn`（`14:video-firmware.2.4-e54eca1aab44fc7d566690b7a743d0df968cbf93 PROD :pwlabld78`）：确认支持 `HFI_PROP_DECODE_ORDER_OUTPUT (0x0300015b)`。
