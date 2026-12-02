# Phase 4 `VPU-ENC`：SM8475 Iris2 硬件视频编码（`22H374` `VideoToolbox` 硬编桥接）深度真值调研与架构方案

- **日期**：2026-12-02
- **基线版本**：`c9553c236823649c1e619f32cc00e4b4e92c57b3`（`origin/main`，已合入 `VPU-01..04` 1080p 双会话零拷贝硬解及 `XNU 0050` 多 Bank 物理内存修复）
- **目标平台**：Xiaomi MIX Fold 2（`zizhan`，SM8475，12 GiB LPDDR5）运行 iPadOS 18.7.10（`22H374` / Darwin 24）
- **验证级别**：`HOST_VERIFIED`（100% 基于 `22H374` `dyld_shared_cache_arm64` 反汇编、`vpu20_4v.mbn` Xtensa 机器码核验与 Linux 主线 `iris` 交叉对账；纯只读设计，零内核源码改动、零设备触碰）
- **工程裁决**：**`VERDICT: GO`**
- **2026-12-03 更正**：编码器 `HFI_BUFFER_ARP` 不属于 Bank 0（`SID 0x2180`），也不在 E8 中经 HFI 释放。下游 waipio `msm_vidc` 把非安全编码会话的 ARP 放在 `venus_sec_non_pixel`（`SID 0x2184`、`VMID 0xb`、IOVA `[0x01000000, 0x25800000)`），并且只在 CLOSE 之后销毁。实现与来源见 [Phase 5A 记录](../progress/2026-12-03-vpu-enc-phase5a.md)；下文 §2.3/§2.4 中对应表述以该记录为准。

---

## 0. 核心结论速览（Executive Summary）

1. **最终裁决：`VERDICT: GO`（原生免补丁全系统 `VTCompressionSession` 硬编完全可行）**
   - **`22H374` 原生内置 `ParavirtualizedVideoEncoder` 且与硬解 100% 共用同一宿主驱动**：经对 `22H374` `dyld_shared_cache_arm64` 中 `VideoToolbox.framework` 与 `VideoToolboxParavirtualizationSupport.framework` 逐指令反汇编核实，iPadOS 18.7.10 原生无条件启用 `_vtLoadParavirtualizedVideoEncoders`（`0x192ad6d7c`），复用与 `ParavirtualizedVideoDecoder` **完全相同的内核服务 `"AppleVideoToolboxParavirtualizationDriver"`、完全相同的 `ExternalMethod 0..4`、完全相同的 48B 大端 `'vtpv'` 帧头及 `guestProtocolVersion = 4`（`0x1929c6fb8`）**。无需任何私有客户端 Entitlement、无需改动只读根卷或注入用户态 dylib，即可覆盖相册剪辑导出、ReplayKit 录屏（`replayd`）、实时音视频推流（`avconferenced`）及任意第三方 App。
   - **超规自动无感回退**：反汇编 `_VTCompressionSessionCreateWithOptions`（`0x1927bab68..0x1927baca4`）证实，当内核宿主在 `'esta'`（`StartSession`）对 `>1920x1088`（4K）、奇数宽高、10-bit HDR 或硬件双槽满载返回错误码（如 `-12910`）时，`VideoToolbox` 自动递增候选索引（`add x4, x23, #1`）无缝回退至 Apple 内置 CPU 软编器，零崩溃风险。
2. **三大反汇编实证线协议关键陷阱（盲写必踩坑，已在方案中前置闭环）**
   - **陷阱 1 —— OOP 独立编码守护进程 `videocodecd` 与 `replayd` 沙盒放行**：`22H374` 的 `_VTShouldRunVideoEncodersInProcess`（`0x1929ae7bc`）与 `_VTRemoteCompressionClientGetConnection`（`0x192a8f734`）在 `SeparateCodecProcess_Encode == 1` 时将第三方 App 的 `VTCompressionSession` 通过 FigRPC 路由至 **`"com.apple.coremedia.videocodecd.compressionsession"`（进程名 `videocodecd`）**，录屏走 **`replayd`**。现有 `ZIZHAN_VTPV_SANDBOX_GRANT_LIST` 缺少 `videocodecd`、`replayd` 与 `VTEncoderXPCServ`，Phase B 必须补齐 16 字节 `p_comm` 白名单。同时本仓 `MiniIOSurface`（`minisurf_lookup_kernel`）按全局 `surfaceID` 直接在内核查物理页，天然跨越 App -> `videocodecd` -> 内核三层边界，无需 `UniXNU-sheng` 的 `IOSurfaceRootUserClient` 跨任务句柄转换。
   - **陷阱 2 —— 双布尔标志门控的输入 `CVPixelBuffer` 释放契约**：反汇编 `_paravirtualizedVideoEncoder_forgetPendingFramePixelBufferByUUID`（`0x1929c8c60`）证实，客端以 16B `',uui'` 为键将每帧输入 `CVPixelBuffer` 强引用保存在 `[storage + 0x58]` 字典中，**仅当 `'efrm'` 同步回复置位 `"PVEncodeFrameDidComplete"` 且 `'Eemt'` 回调携带 `',uui'`（或 `',ui+'`）置位 `"PVFrameWasEmitted"` 两者同时为真时才释放**。宿主在所有 `'Eemt'`（含丢帧/异常分支）中若漏填 `',uui'`，客端输入 `IOSurface` 池将 100% 永久泄漏耗尽。
   - **陷阱 3 —— `IOSharedDataQueue` 单包 `16 KiB` 上限与 `'Eemt'` 多分片续传 + `'fdsc'`/`'sary'` 小端结构体格式**：`22H374` 的 `IODataQueueDequeue` 缓冲硬上限为 `0x4000`（`16,384 B`），而 1080p IDR 帧编码输出常达 `30..250 KiB`。反汇编 `_vtParavirtualizationGuestDecodeMessage`（`0x192b1c56c`）与 `_vtParavirtualizationSendMessageWithContinuations`（`0x192b1c6ac`）证实，宿主必须使用 `flags = 0x12`（`HOST_REQUEST | CONTINUATION`）将 `',sbf'` 拆分为多个 `<= 16,384 B` 的独立顶层 `'vtpv'` 包，最后一包置 `flags = 0x02`；且 `'sbuf'` 内首帧格式描述子原子名严格为 **`'fdsc'`（`0x66647363`，非 `'sfds'`）**，叶子内存块（`'mdia'`/`'vdim'`/`'codc'`/`'stia'`/`'ssiz'`/`'idxk'`）均为 **ARM64 小端**。
3. **SM8475 `vpu20_4v.mbn` HFI Gen2 硬件编码真值清晰可控**
   - 反汇编 `vpu20_4v.mbn`（Xtensa LX7 ELF32）证实：`VenusHostDriver_CreateSession`（`0x75498`）原生支持 **`HFI_CODEC_ENCODE_AVC = 2`** 与 **`HFI_CODEC_ENCODE_HEVC = 4`**，完整包含 `venus_venc_c2_driver.c`（虚表 `0xf2840..0xf2878`、属性表 `0xf2880..0xf2b9c`），复用完全相同的 **`PAS 9`、`VIDEO_CC`（`MVS0`/`MVS0C`）、INTID `206`、APPS SMMU 双流 `SID 0x2180`（Non-Pixel）+ `SID 0x2187`（Pixel）及 `1500 ms` Step 10 两阶段自动下电状态机**。
   - 1080p 单路硬编仅需 **`~48.43 MiB`（H.264）/ `~47.73 MiB`（HEVC）** 内核非连续 DMA 内存（不足 1080p HEVC 硬解 `~205 MiB` 的四分之一），加上最多 32 槽零拷贝 `MiniIOSurface` 输入映射（`~96 MiB`）合计 `~144.43 MiB`，完全容纳于现有单会话 **`384 MiB`（`0x18000000`）SMMU 子区间**内，无需改动全局页表页数（`600` 页）或全局映射跨度上限（`196,608` 段），天然支持 **`1 解码 + 1 编码` 1080p 全硬件零拷贝转码导出**。

---

## 1. 核查项一：`22H374` `dyld_shared_cache_arm64` 原生编码半虚拟化协议真值

### 1.1 自动发现链路与共用驱动核实

对 `22H374` `dyld_shared_cache_arm64` 中 `VideoToolbox.framework`（基址 `0x1927ad000`）与 `VideoToolboxParavirtualizationSupport.framework`（基址 `0x232832000`）反汇编核实如下：

| 阶段 | `22H374` 符号与虚拟地址 | 机器码实证行为 |
| :--- | :--- | :--- |
| **注册表初始化** | `_vtInitializeVideoEncoderRegistry` (`0x1929b126c`) | 先加载内置 CPU 软编器，随后检查 `_VTAvoidHardwareEncoders` (`0x1929b148c`) == `0`，无条件尾调用 `b _vtLoadParavirtualizedVideoEncoders` (`0x192ad6d7c`) |
| **宿主服务匹配** | `_VTParavirtualizationGuestSupportSetUpWithHandlers` (`0x232833750`) | 与解码器共用同一个 `dispatch_once` 单例连接：`IOServiceMatching("AppleVideoToolboxParavirtualizationDriver")` + `IOServiceOpen(..., type=0)` + `ExternalMethod 0..4` |
| **编码器枚举** | `_vtLoadParavirtualizedVideoEncoders` (`0x192ad6d7c`) | 发送同步 `'vtpv'` 消息 `'encs'`（`0x656e6373`，`flags = 1`），携带 `',ver' = 4`（`=u32`）；解析宿主回复 `',enc'`（`=pls` 数组）并逐项调用 `_vtRegisterVideoEncoderWithInfoKeysAndValuesInternal` (`0x1929b14bc`) |
| **编码器类工厂** | `_ParavirtualizedVideoEncoder_CreateInstance` (`0x1929c6dac`) | 绑定虚表 `0x1e8264b68`（含 `CopySupportedPropertyDictionary`、`SetProperty`、`CopyProperty`、`StartSession`、`PrepareToEncodeFrames`、`EncodeFrame`、`CompleteFrames`、`CopySerializableProperties`、`SetMultipleProperties`、`Invalidate`、`Finalize`） |
| **失败自动降级** | `_VTCompressionSessionCreateWithOptions` (`0x1927bab68..0x1927baca4`) | 按 `VTRating` 降序尝试候选编码器；若 `'esta'`（`StartSession`）返回非 `0` `OSStatus`（如 `-12910`），循环执行 `add x4, x23, #1` 自动回退至内置软编器 |

```mermaid
sequenceDiagram
    participant App as App / ReplayKit / Photos
    participant Daemon as videocodecd / mediaserverd / replayd
    participant KPv as AppleVideoToolboxParavirtualizationDriver
    participant KVpu as ZizhanVpuService (PAS 9 Iris2)

    App->>Daemon: VTCompressionSessionCreate (FigRPC / In-Process)
    Daemon->>KPv: Selector 3: 'encs' (,ver=4)
    KPv-->>Daemon: 'encs' reply (,ver=4, ,enc=[avc1@400, hvc1@400])
    Daemon->>KPv: Selector 1: RegisterGuestUUID + Selector 3: '+enc' (,cod, ,cid, ,ver=4)
    KPv-->>Daemon: '+enc' reply (,err=0, ,ver=4, ,hin)
    Daemon->>KPv: Selector 3: 'esup' / 'ecop' / 'eset' / 'emul'
    Daemon->>KPv: Selector 3: 'esta' (,vid='=wxh' w,h)
    alt 超出 <=1920x1088@60 或双槽满载
        KPv-->>Daemon: 'esta' reply (,err=-12910) -> 自动回退 Apple CPU 软编
    else 准入通过
        KPv-->>Daemon: IOSharedDataQueue: 'Epba' (flags=0, 128x32 y_offset=4096 NV12 池属性)
        KPv-->>Daemon: 'esta' reply (,err=0)
        loop 逐帧硬编
            App->>Daemon: VTCompressionSessionEncodeFrame (MiniIOSurfaceID)
            Daemon->>KPv: Selector 3: 'efrm' (surfID[0], ,frm, ,pts='=tim', ,dur='=tim', ,uui)
            KPv-->>Daemon: 'efrm' sync reply (,err=0, ,inf=1 Async) -> 置位 PVEncodeFrameDidComplete
            KPv->>KVpu: MiniIOSurface 零拷贝 SID 0x2187 + HFI_CMD_BUFFER(PORT_RAW)
            KVpu-->>KPv: HFI FBD (PORT_BITSTREAM Annex-B) -> 转 avcC/hvcC + 'sbuf'
            KPv-->>Daemon: IOSharedDataQueue: 'Eemt' (<=16KiB 分片 0x12..0x02, ,frm, ,uui, ,sbf)
            Daemon->>KPv: Selector 3: 'Eemt' guest reply (flags=8, ,err=0) -> 释放 CVPixelBuffer
        end
        Daemon->>KPv: Selector 3: 'ecfr' (Drain) -> 'einv' -> '-enc' + Selector 2: DeregisterUUID
        KPv->>KVpu: HFI STOP/CLOSE -> 1500 ms 空闲后执行 Step 10 下电
    end
```

### 1.2 进程模型（In-Process vs OOP XPC）与沙盒白名单增量

反汇编 `_VTShouldRunVideoEncodersInProcess`（`0x1929ae7bc`）与 `_VTRemoteCompressionClientGetConnection`（`0x192a8f734`）揭示了 `22H374` 编码端与解码端的关键进程差异：

1. **客户端进程路由真值**：
   - 仅当调用进程持有布尔 Entitlement `"com.apple.videotoolbox.encode-in-process"`（`0x192b2a2fc`）且非 `mediaplaybackd` 时，才在当前进程直接打开 `AppleVideoToolboxParavirtualizationDriver`（后续 CLI 基准工具 `vt-enc-bench18` 将签入该 Entitlement 以实现确定性单进程闭环测试）。
   - 普通第三方沙盒 App 与系统组件通过 `_VTCompressionSessionRemote_Create`（`0x1929aabb4`）走跨进程 FigRPC：
     - 当特征开关 `SeparateCodecProcess_Encode == 0` 时，连接 `"com.apple.coremedia.compressionsession"`（宿主为 `mediaserverd`）；
     - 当 **`SeparateCodecProcess_Encode == 1`（iOS/iPadOS 18 默认路径）** 时，连接 **`"com.apple.coremedia.videocodecd.compressionsession"`（独立守护进程 `videocodecd`）**；
     - 系统录屏（`ReplayKit`）由 `replayd` 发起编码，实时音视频由 `avconferenced` 发起，XPC 编码扩展服务名为 `VTEncoderXPCService`（16 字节 `p_comm` 截断为 `VTEncoderXPCServ`）。
2. **`NativeSandboxGrantProcess` 必改白名单**：
   - [`drivers/PongPower/ZizhanVtPvProto.h`](../../drivers/PongPower/ZizhanVtPvProto.h#L40-L41) 现有白名单仅包含解码相关进程，Phase B 必须扩展为：
     ```c
     #define ZIZHAN_VTPV_SANDBOX_GRANT_LIST \
         "vt-bench18,vt-enc-bench18,vpu-bench18,ZizhanCompatSuit,ZizhanDemoApp," \
         "mediaserverd,mediaplaybackd,videocodecd,replayd," \
         "VTDecoderXPCServ,VTEncoderXPCServ,com.apple.WebKit,avconferenced"
     ```
   - 同时在 [`drivers/PongPower/ZizhanVpuAbi.h`](../../drivers/PongPower/ZizhanVpuAbi.h#L27-L28) 的 `ZIZHAN_VPU_SANDBOX_GRANT_LIST` 中追加 `vt-enc-bench18`（供查询 `ZizhanVpuSelQueryStats` 零拷贝/下电统计计数器）。

### 1.3 `'encs'` 注册字典精确键名与类型（注意与 `'decs'` 的类型差异）

反汇编 `_vtLoadParavirtualizedVideoEncoders`（`0x192ad6d7c..0x192ad7240`）与 `_vtRegisterVideoEncoderWithInfoKeysAndValuesInternal`（`0x1929b14bc`）提取的字符串常量（`0x192b2753d..0x192b27baa`）证实，`'encs'` 回复中 `',enc'` 数组的每个字典项**必须严格遵循下表类型**（注意：解码器 `'decs'` 的 `"VTCodecTypes"` 为字符串数组，而编码器 `'encs'` 的 `"VTCodecType"` **必须是 32/64 位整型 FourCC**，客端读取整型后用 `rev` 指令翻转为 4 字符 ASCII）：

| 字典键名（`CFString`） | 必填 | `bplist00` 值类型 | H.264 推荐值 | HEVC 推荐值 | `22H374` 反汇编依据 |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `"VTCodecType"` | **是** | **`Integer`** | `0x61766331` (`'avc1'`) | `0x68766331` (`'hvc1'`) | `0x192ad7014`: `FigCFDictionaryGetInt32IfPresent`；若传字符串直接忽略该编码器 |
| `"VTCodecName"` | **是** | `CFString` | `"H.264"` | `"HEVC"` | `0x192b27549` |
| `"VTRating"` | **是** | `Integer` | `400` | `400` | `0x192b2784e`；高于内置 CPU 软编器，优先匹配硬编 |
| `"CMClassImplementationName"` | **是** | `CFString` | `"Zizhan Iris2 Hardware Video Encoder (AVC)"` | `"Zizhan Iris2 Hardware Video Encoder (HEVC)"` | `0x192b27857` |
| `"CMClassImplementationID"` | **是** | `CFString` | `"com.unixnu.zizhan.videoencoder.iris2.avc"` | `"com.unixnu.zizhan.videoencoder.iris2.hevc"` | `0x192b27871`；客端转存为 `"VTHostEncoderID"` 并在 `'+enc'` 的 `',cid'` 原样回传 |
| `"Hide"` | 否 | `Boolean` | `false` | `false` | `0x1929b15e8`：传 `false` 置能力标志 `0x202`（`IsHardwareAccelerated \| AllowSandboxedEncode`） |

### 1.4 `'vtpv'` 编码消息全集与 `'para'` 原子线格式真值表

所有消息共用 48 字节大端 `'vtpv'` 头（`[0..3]=0x00000030`, `[4..7]='vtpv'`, `[8..11]=msgType`, `[12..15]=flags`, `[16..31]=guestUUID`, `[32..39]=requestID`, `[40..47]=0`）及 16B 头部的 `'para'` 子原子（`[0..3]=be32(16+valLen)`, `[4..7]='para'`, `[8..11]=keyFourCC`, `[12..15]=valTypeFourCC`, `[16..]=payload`）：

| FourCC (`hex`) | 方向与 `flags` | `22H374` 函数地址 | 请求 `'para'` 键值与编码格式 | 回复 `'para'` 键值与内核语义 |
| :--- | :--- | :--- | :--- | :--- |
| **`'encs'`** (`0x656e6373`) | Guest->Host `0x01` -> `0x04` | `0x192ad6d7c` | `',ver'` (`'=u32'`, 值 `4`) | `',ver'` (`'=u32'`, 值 `4`) + `',enc'` (`'=pls'`, 见 §1.3)；**0 硬件唤醒** |
| **`'+enc'`** (`0x2b656e63`) | Guest->Host `0x01` -> `0x04` | `0x1929c6dac` | `',cod'` (`'=s32'`, `'avc1'`/`'hvc1'`), `',ver'` (`'=u32'`, `4`), `',cid'` (`'=pls'` String), 可选 `',gin'` (`'=pls'`) | **必填三项**（缺一即报错 `-12909`）：`',err'` (`'=s32'`, `0`), `',ver'` (`'=u32'`, `4`), `',hin'` (`'=pls'`, `{"VTHostBuildVersion": "22H374"}`)；仅建轻量软件上下文，**0 硬件唤醒** |
| **`'esup'`** (`0x65737570`) | Guest->Host `0x01` -> `0x04` | `0x1929c9d6c` | 无参数 | `',err'` (`'=s32'`, `0`) + `',sup'` (`'=pls'` 支持属性字典，见下文清单) |
| **`'ecop'`** (`0x65636f70`) | Guest->Host `0x01` -> `0x04` | `0x192adc4b4` & `0x192adc93c` | **双模复用**：<br>① 带 `',key'` (`'=pls'` String)：`CopyProperty`<br>② **不带 `',key'`**：`CopySerializableProperties` | ① 带 `',key'`：返回 `',err'` + `',val'` (`'=pls'`)；其中 `"UsingHardwareAcceleratedVideoEncoder"` **必须返回 `true`**，未知/只写属性返回 `',err' = -12900` (`kVTPropertyNotSupportedErr`)<br>② 不带 `',key'`：返回 `',err' = 0`（可选 `',pro'` 空字典 `{}`） |
| **`'eset'`** (`0x65736574`) | Guest->Host `0x01` -> `0x04` | `0x1929c947c` | `',key'` (`'=pls'` String) + `',val'` (`'=pls'` 任意 plist 值) | 更新软件会话参数（码率/帧率/GOP/Profile/RealTime/AllowFrameReordering 等）；若硬件已启动且属动态属性（码率/强制关键帧）则入队动态更新；返回 `',err' = 0`（明确不支持的键返回 `-12900`） |
| **`'emul'`** (`0x656d756c`) | Guest->Host `0x01` -> `0x04` | `0x192adc730` | `',pro'` (`'=pls'` Dictionary) | 批量遍历键值复用 `'eset'` 逻辑，返回 `',err' = 0` |
| **`'esta'`** (`0x65737461`) | Guest->Host `0x01` -> `0x04` | `0x192adc5e4` | **`',vid'`** (`0x2c766964`, 值类型 **`'=wxh'`** `0x3d777868`：**8B 大端** `be32(width) \|\| be32(height)`，实证于 `0x192b1c8d4`) | 校验分辨率（偶数宽高、`128..1920` x `128..1088`）与 `ZizhanVpuService` 2 槽预算；超规返回 `',err' = -12910` 触发自动软编回退；通过则通过 `IOSharedDataQueue` 投递单向 `'Epba'`（`flags = 0`）并返回 `',err' = 0` |
| **`'epfr'`** (`0x65706672`) | Guest->Host `0x01` -> `0x04` | `0x192adca10` | 无参数 (`PrepareToEncodeFrames`) | 若底层 Iris2 编码会话尚未启动，异步/工作线程执行按需上电与 HFI `OPEN/START`，返回 `',err'` |
| **`'efrm'`** (`0x6566726d`) | Guest->Host `0x01` -> `0x04` | `0x1929c98a8` | Selector 3 `scalarInput[1] = surfID[0]`（输入 `MiniIOSurfaceID`）+ `'para'`：<br>- `',frm'` (`'=s64'`, 8B 大端帧令牌)<br>- `',pts'` (`'=tim'` `0x3d74696d`：**24B 大端** `{be64(val), be32(scale), be32(flags), be64(epoch)}` 实证于 `0x192b1c99c`)<br>- `',dur'` (`'=tim'`, 24B 大端)<br>- `',uui'` (`'=uui'`, 16B 输入像素缓冲跟踪 UUID)<br>- 可选 `',fpr'` (`'=pls'` 帧选项字典，如 `"ForceKeyFrame": true`)<br>- 可选 `',pat'` (`'=pls'` 色彩空间附件字典) | 在 Selector 3 内校验并引用 `MiniIOSurfaceCopy(surfID[0])`，将编码任务投递至会话专属工作线程后**立即非阻塞返回** `',err' = 0, ',inf' = 1`（`kVTEncodeInfo_Asynchronous`），严禁在 Selector 3 内长耗时阻塞 |
| **`'ecfr'`** (`0x65636672`) | Guest->Host `0x01` -> `0x04` | `0x192adc688` | `',pts'` (`'=tim'`, 24B 大端截止时间戳，`CompleteFrames`) | 等待工作队列排空所有已入队 `'efrm'` 并完成全部 `'Eemt'` 投递（若流水线仍有在途帧则向 `PORT_RAW` 发 `HFI_CMD_DRAIN`），最后回复 `',err' = 0` |
| **`'einv'`** (`0x65696e76`) | Guest->Host `0x01` -> `0x04` | `0x1929c8ee0` | 无参数 (`Invalidate`) | 中止在途帧（对未发出 `'Eemt'` 的挂起 `',uui'` 补发丢帧 `'Eemt'` 以防客端泄漏）、关闭底层 Iris2 会话、回复 `',err' = 0` |
| **`'-enc'`** (`0x2d656e63`) | Guest->Host `0x00`（单向） | `0x1929c90b4` | 无参数 (`Finalize`) | 幂等清理会话资源（随后客端调用 Selector 2 注销 UUID） |
| **`'Epba'`** (`0x45706261`) | Host->Guest `0x00`（单向） | `0x1929c7f1c` | `',pba'` (`'=pls'` Dictionary)：<br>`PixelFormatType = [0x34323076 ('420v'), 0x34323066 ('420f')]`<br>`Width = w`, `Height = h`<br>`BytesPerRowAlignment = 128`<br>`ExtendedPixelsBottom = align32(h) - h`<br>`PlaneAlignment = 4096`<br>`IOSurfaceProperties = {}` | 引导客端 `CVPixelBufferPool` 直接分配满足 Iris2 `SID 0x2187` 零拷贝约束的 `MiniIOSurface`（用 `flags = 0` 异步通知，无需客端回复，彻底规避 Selector 3 死锁） |
| **`'Eemt'`** (`0x45656d74`) | Host->Guest `0x12..0x02` -> `0x08` | `0x1929c8468` | - `',frm'` (`'=s64'`, 对应 `'efrm'` 帧令牌)<br>- `',err'` (`'=s32'`, `0` 或错误码)<br>- `',inf'` (`'=u32'`, `VTEncodeInfoFlags`: `1=Async`, `2=FrameDropped`)<br>- **`',uui'`** (`'=uui'`, **必填**，原样回传 `'efrm'` 的 16B UUID)<br>- `',sbf'` (`'=sbf'`, 序列化 `'sbuf'` 字节流，超 `16 KiB` 按 §1.5 分片) | 客端重组 `',sbf'`、反序列化 `CMSampleBuffer` 回调上层 App、释放 `',uui'` 对应的输入 `CVPixelBuffer`，并经 Selector 3 回复 `flags = 0x08` + `',err' = 0` |

> **`'esup'` 最小完备支持属性表（`',sup'` 字典，每个键映射空属性描述字典 `{}`）**：
> `"UsingHardwareAcceleratedVideoEncoder"`（必选）、`"AllowFrameReordering"`、`"AverageBitRate"`、`"ConstantBitRate"`、`"DataRateLimits"`、`"ExpectedFrameRate"`、`"MaxKeyFrameInterval"`、`"MaxKeyFrameIntervalDuration"`、`"ProfileLevel"`、`"RealTime"`、`"Quality"`、`"MaximizePowerEfficiency"`、`"H264EntropyMode"`（仅 AVC）、`"EncodeFrameOption_ForceKeyFrame"`、`"ColorPrimaries"`、`"TransferFunction"`、`"YCbCrMatrix"`。

### 1.5 `'Eemt'` 超 `16 KiB` 多分片续传与 `'sbuf'` 内部原子布局真值

#### （1）`IOSharedDataQueue` `<= 16,384 B` 多包续传线格式（`0x192b1c56c` & `0x192b1c6ac`）
- `22H374` 客端接收缓冲固定为 `16,384 B`（`0x4000`）。当单帧 `'sbuf'` 较大（例如 1080p IDR 帧）导致单个 `'vtpv'` 包超过 `16,384 B` 时，宿主拆分为 $K$ 个独立 `'vtpv'` 包顺序写入 `IOSharedDataQueue`（共用相同的 `msgType = 'Eemt'`、`guestUUID` 与 `requestID`）：
  - **第 `0` 片**：若仅有 1 片则 `flags = 0x02`（`HOST_REQUEST`），否则 `flags = 0x12`（`HOST_REQUEST | CONTINUATION`）；包含完整元数据原子 `',frm'` + `',err'` + `',inf'` + `',uui'`，以及首个 `',sbf'`（值类型 `'=sbf'`，切片长度 `<= 16,160 B`）；
  - **第 `1 .. K-2` 片**：`flags = 0x12`，仅包含单个 `'para'` 原子 `',sbf'`（值类型 `'=sbf'`，切片长度 `<= 16,320 B`）；
  - **第 `K-1` 片（末片）**：`flags = 0x02`（清除 `0x10` 续传位），仅包含末尾 `'para'` 原子 `',sbf'`（值类型 `'=sbf'`）。
- 客端 `_vtParavirtualizationGuestDecodeMessage` 检测到 `(flags & 0x10) != 0` 时将每片 `'=sbf'` 净荷追加至累积 `CFMutableData`，直到收到 `(flags & 0x10) == 0` 的末片才触发 `_paravirtualizedVideoEncoder_handleEmitFrame` 并回复一次 `flags = 0x08`。
- 若 `IOSharedDataQueue::enqueue` 因队列满返回 `false`（如超大 1080p IDR 连发 8+ 分片占满 `256 KiB` 队列），宿主工作线程将剩余分片挂入待发队列，先发 Mach 通知唤醒客端排空，并在客端回调 **Selector 4** 时继续投递剩余分片，实现 100% 无损流控。

#### （2）`'sbuf'`（`0x73627566`）反序列化精确结构（`0x1929b5160` & `0x192ad8aec`）
所有原子头均为 **8 字节大端** `be32(total_atom_bytes) || be32(atom_fourcc)`，但叶子结构体净荷在 `22H374` 中由 `_vtParavirtualizationAtomWriterAppendAtomWithMemoryBlock`（`0x192ad93c8`）直接按主机字节序拷贝，因此**所有数值型叶子负载均为 ARM64 小端（Little-Endian）**：

```text
['sbuf' (0x73627566)]
 ├── ['fdsc' (0x66647363)]  <-- 首帧或编码参数变更时必带（客端缓存在 [storage+0x38] 供后续帧复用）
 │    ├── ['mdia' (0x6d646961)] : 4B LE uint32 = 0x76696465 ('vide')
 │    ├── ['vdim' (0x7664696d)] : 8B LE struct { int32_t width; int32_t height; }
 │    ├── ['codc' (0x636f6463)] : 4B LE uint32 = 0x61766331 ('avc1') 或 0x68766331 ('hvc1')
 │    └── ['extn' (0x6578746e)] : CMFormatDescription Extensions
 │         └── ['dict' (0x64696374)]
 │              └── ['keyv' (0x6b657976)]
 │                   ├── ['strk' (0x7374726b)] : bplist00 CFString "SampleDescriptionExtensionAtoms"
 │                   └── ['dtve' (0x64747665)] : bplist00 CFDictionary {"avcC": <CFData>} 或 {"hvcC": <CFData>}
 ├── ['stia' (0x73746961)]  <-- 72B LE CMSampleTimingInfo { duration(24B), pts(24B), dts(24B) }
 ├── ['sdat' (0x73646174)]  <-- AVCC/HVCC 码流净荷：[be32(nal_len) || nal_bytes]...（剥离 VPS/SPS/PPS，仅含 SEI + VCL Slice）
 ├── ['ssiz' (0x7373697a)]  <-- 4B LE uint32 = len('sdat' payload)
 └── ['sary' (0x73617279)]  <-- CMSampleAttachmentsArray（关键帧/非关键帧标记，实证于 0x1929b448c）
      └── ['aray' (0x61726179)]
           └── ['dict' (0x64696374)]
                └── ['keyv' (0x6b657976)]
                     ├── ['idxk' (0x6964786b)] : 2B LE uint16 = 0 (映射 kCMSampleAttachmentKey_NotSync)
                     └── ['dtve' (0x64747665)] : bplist00 Boolean — IDR 同步帧填 false，P/B 非同步帧填 true
```

---

## 2. 核查项二：SM8475 `vpu20_4v.mbn` 固件 HFI Gen2 硬件编码真值

### 2.1 固件镜像结构与编码 Codec ID 实证

只读解析 SM8475 Iris2 固件 `vpu20_4v.mbn`（Tensilica Xtensa LX7 ELF32 小端，入口 `0x0f500000`，代码与只读数据段 `VirtAddr 0x00001000..0x000e8bb0`，读写数据段 `VirtAddr 0x000f0000..0x000f3ff0`）：

- **会话工厂分发（`VenusHostDriver_CreateSession` @ `0x75498..0x754ca`）**：
  - `HFI_PROP_CODEC`（`0x03000100`，`PORT_NONE = 0`，`PAYLOAD_U32_ENUM = 9`）：
    - `1` -> `HFI_CODEC_DECODE_AVC`（已由 `VPU-02` 真机验证）；
    - **`2` -> `HFI_CODEC_ENCODE_AVC`**（实例化 `venus_venc_c2_driver.c` H.264 编码器，虚表 `0xf2840`）；
    - `3` -> `HFI_CODEC_DECODE_HEVC`（已由 `VPU-03a` 真机验证）；
    - **`4` -> `HFI_CODEC_ENCODE_HEVC`**（实例化 `venus_venc_c2_driver.c` HEVC 编码器，虚表 `0xf2840`）。
- **硬件拓扑与电源复用**：
  - 编码与解码位于同一 `vpu20_4v.mbn` 镜像内，共享同一个 **`PAS 9`** 远程处理器、同一组 **`VIDEO_CC`（`MVS0` / `MVS0C`）与 `LUCID_OLE` PLL**、同一个 **4 MiB `UC_REGION`（`CMD_Q` / `MSG_Q` / `DBG_Q` @ IOVA `0x25800000`）**、同一个 **GIC SPI `INTID 206`**，以及完全相同的 **APPS SMMU 双 Context Bank（`SID 0x2180` Non-Pixel + `SID 0x2187` Pixel）** 与 **`1500 ms` 空闲两阶段 Step 10 动态下电流程**。

### 2.2 编码器最小必填 HFI 属性集与固件强制校验位

反汇编 `venc_c2SetProperty`（`0x858f0..0x88560`）、属性描述表（`0xf2880..0xf2b9c`）及 `venc_c2Start`（`0x8462c..0x84938`）并对照 Linux 主线 `drivers/media/platform/qcom/iris/{iris_hfi_gen2.c,iris_hfi_gen2_command.c,iris_ctrls.c}`，确认 `venc_c2Start` 强制检查以下必填位（未置位则直接报错 `"SW does not set all required RAW/BITSTREAM port properties"` 并返回 `HFI_ERROR_INVALID_STATE`）：
- **`PORT_RAW (2)` 强制位 `[1:0] == 0x3`**（`0x848f9..0x8491e`）：Bit 0 = `HFI_PROP_COLOR_FORMAT`，Bit 1 = `HFI_PROP_RAW_RESOLUTION`；
- **`PORT_BITSTREAM (1)` 强制位 `[2:1] == 0x6`**（`0x848b1..0x848e8`）：Bit 1 = `HFI_PROP_BITSTREAM_RESOLUTION`，Bit 2 = `HFI_PROP_CROP_OFFSETS`（且 `0x836c1` 强制校验 `left_offset == 0 && top_offset == 0`）。

完整最小可控编码属性集如下：

| 端口 (`port`) | 属性名与 HFI ID | Payload 类型 | 编码值计算规则 | 固件机器码 / 主线依据 |
| :--- | :--- | :---: | :--- | :--- |
| `PORT_NONE (0)` | `HFI_PROP_CODEC` (`0x03000100`) | `U32_ENUM (9)` | `2` (`ENCODE_AVC`) / `4` (`ENCODE_HEVC`) | `0x75498..0x754ca` |
| `PORT_NONE (0)` | `HFI_PROP_STAGE` (`0x0300010a`) | `U32 (1)` | VBR 填 `2` (`STAGE_2`)；CBR 填 `1` (`STAGE_1`) | `iris_set_stage` (`iris_ctrls.c:540`) |
| `PORT_NONE (0)` | `HFI_PROP_PIPE` (`0x0300010b`) | `U32 (1)` | `4`（SM8475 Iris2 4-pipe VPP） | `iris_platform_vpu2.c:166` |
| `PORT_RAW (2)` | `HFI_PROP_COLOR_FORMAT` (`0x03000101`) | `U32_ENUM (9)` | `1` (`HFI_COLOR_FMT_NV12` 8-bit 线性双平面) | **必填 Bit 0** (`0x848fc`) |
| `PORT_RAW (2)` | `HFI_PROP_RAW_RESOLUTION` (`0x03000178`) | `32_PACKED (0xa)` | `(width << 16) \| height` | **必填 Bit 1** (`0x86e08`) |
| `PORT_RAW (2)` | `HFI_PROP_CROP_OFFSETS` (`0x03000105`) | `64_PACKED (0xd)` | `u32[0] = 0` (`left=0, top=0`), `u32[1] = 0` (`right=0, bottom=0`；输入端按原始 `width x height` 无对齐填充裁切) | `0x836c1` & `msm_venc_input_set_prop` |
| `PORT_RAW (2)` | `HFI_PROP_LINEAR_STRIDE_SCANLINE` (`0x03000104`) | `64_PACKED (0xd)` | `u32[0] = (align128(w) << 16) \| align32(h)`<br>`u32[1] = (align128(w) << 16) \| (align32(h) / 2)` | `iris_hfi_gen2_command.c:524` |
| `PORT_RAW (2)` | `HFI_PROP_SIGNAL_COLOR_INFO` (`0x03000155`) | `32_PACKED (0xa)` | BT.709 / BT.601 + Video/Full Range 打包字（`'420f'` 置 `full_range=1`） | `iris_hfi_gen2_packet.c:79` |
| `PORT_RAW (2)` | `HFI_PROP_BUFFER_HOST_MAX_COUNT` (`0x03000123`) | `U32 (1)` | `64` | `iris_hfi_gen2.c:555` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_BITSTREAM_RESOLUTION` (`0x03000103`) | `32_PACKED (0xa)` | `(align_w << 16) \| align_h`（H.264 按 `16` 对齐，HEVC 按 `32` 对齐） | **必填 Bit 1** (`0x8360b`, `iris_hfi_gen2_command.c:186`) |
| `PORT_BITSTREAM (1)` | `HFI_PROP_CROP_OFFSETS` (`0x03000105`) | `64_PACKED (0xd)` | `u32[0] = 0` (`left=0, top=0`), `u32[1] = ((align_w - w) << 16) \| (align_h - h)`（仅在 `PORT_BITSTREAM` 扣回 LCU/MB 对齐差值） | **必填 Bit 2** (`0x848b4`) |
| `PORT_BITSTREAM (1)` | `HFI_PROP_FRAME_RATE` (`0x0300010c`) | `Q16 (8)` | `fps_int << 16`（默认 `30 << 16 = 0x001e0000`） | `iris_hfi_gen2_command.c:621` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_PROFILE` (`0x03000107`) | `U32_ENUM (9)` | H.264：`0=Baseline`, `1=ConstrainedBaseline`, `2=Main`, `4=High`；HEVC：`0=Main` | `iris_hfi_gen2.c:194..218` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_LEVEL` (`0x03000108`) | `U32_ENUM (9)` | H.264：`0=L1.0, 1=L1b, 2=L1.1, 3=L1.2, 4=L1.3, 5=L2.0` .. `11=L4.0` .. `13=L4.2`（`0x82b72`）；HEVC：按分辨率自适应 `L3.1/L4.1` | `0x82b72..0x82d60` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_TIER` (`0x03000109`) | `U32_ENUM (9)` | 仅 HEVC：`0 = Main Tier` / `1 = High Tier` | `iris_hfi_gen2_command.c:602` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_CABAC_SESSION` (`0x03000121`) | `U32_ENUM (9)` | 仅 H.264：Baseline/ConstrainedBaseline 填 `0`（CAVLC），Main/High 填 `1`（CABAC） | `iris_hfi_gen2.c:350` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_SEQ_HEADER_MODE` (`0x03000149`) | `U32_ENUM (9)` | **`4` (`HFI_SEQ_HEADER_PREFIX_WITH_SYNC_FRAME`)**：每个 IDR 同步帧前缀内联输出 VPS/SPS/PPS，确保 1 帧输入严格对应 1 帧输出 | `0x87b4d` & `iris_ctrls.c:658` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_RATE_CONTROL` (`0x0300012a`) | `U32_ENUM (9)` | `0 = HFI_RC_VBR_CFR`（默认）或 `1 = HFI_RC_CBR_CFR` | `0x8605d` & `iris_hfi_gen2_defines.h:60` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_TOTAL_BITRATE` (`0x0300013b`) | `U32 (1)` | 目标码率 bps（如 1080p 默认 `8,000,000`，支持运行期动态更新） | `iris_ctrls.c:728` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_TOTAL_PEAK_BITRATE` (`0x0300017c`) | `U32 (1)` | 峰值码率 bps（CBR 下填 `== TOTAL_BITRATE`） | `0x865ab` & `iris_ctrls.c:753` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_MAX_GOP_FRAMES` (`0x03000146`) | `U32 (1)` | GOP 长度（帧数，默认 `2 * fps - 1 = 59`；全 I 帧填 `1`） | `0x85dd4` & `iris_hfi_gen2.c:339` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_MAX_B_FRAMES` (`0x03000147`) | `U32 (1)` | **`0`**（低延迟 P-only，消除编码端 B 帧重排与 PTS/DTS 偏移复杂度） | `iris_hfi_gen2.c:651` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_BUFFER_HOST_MAX_COUNT` (`0x03000123`) | `U32 (1)` | `64` | `iris_hfi_gen2.c:560` |
| `PORT_BITSTREAM (1)` | `HFI_PROP_COMV_BUFFER_COUNT` (`0x03000193`) | `U32 (1)` | `4`（在入队 `HFI_BUFFER_COMV` 前发送） | `iris_hfi_gen2_command.c:1275` |
| `PORT_RAW (2)` | `HFI_PROP_REQUEST_SYNC_FRAME` (`0x03000145`) | `U32_ENUM (9)` | 运行期动态触发强制关键帧（`ForceKeyFrame`）：填 **`2` (`HFI_SYNC_FRAME_REQUEST_WITH_PREFIX_SEQ_HDR`)** | `0x85dbe` & `iris_hfi_gen2_defines.h:97` |

### 2.3 SMMU Bank 0 / Bank 1 编码内部缓冲精确公式与容量表

经反汇编 `VenusVencCodecSetBuffer`（`0xb8c46..0xb93da`、跳转表 `0x5e30`、SMMU 域校验函数 `0xb3150` 及单块 DPB 切片函数 `0xba210 -> 0xb56e0`）并与 Linux 主线 `iris_vpu_buffer.c`（`iris_vpu_buf_size`，SM8475 VPU2 走 `size_vpss_line_buf` 分支）逐字节比对，编码会话内部缓冲及数据缓冲的 Bank 归属与尺寸如下：

1. **SMMU Bank 与 HFI 类型精确映射（`venc_c2Start` @ `0x8482c..0x8484a` 强制校验 `[ctx+616]` 位 `0..4` 与位 `15:8`）**：
   - **Bank 0（`SID 0x2180`，Non-Pixel，`0xb3150` 参数 `6/7`，以下 `aw = align(w, lcu), ah = align(h, lcu)`）**：
     - `HFI_BUFFER_ARP`（`0x9`，`PORT_NONE = 0`，个数 `1`）：固定 `HFI_BUFFER_ARP_ENC = 204,800 B`（`200 KiB`）；
     - `HFI_BUFFER_BIN`（`0x7`，`PORT_BITSTREAM = 1`，个数 `1`）：`hfi_buffer_bin_enc(aw, ah, stage, lcu, pipes=4, rc_type)`；
     - `HFI_BUFFER_COMV`（`0xa`，`PORT_BITSTREAM = 1`，个数 `1`）：`hfi_buffer_comv_enc(aw, ah, lcu, num_recon=2, codec)`（`HFI_MAX_COL_FRAME = 6`）；
     - `HFI_BUFFER_NON_COMV`（`0xb`，`PORT_BITSTREAM = 1`，个数 `1`）：`hfi_buffer_non_comv_enc(aw, ah, pipes=4, lcu, codec)`（HEVC 额外 `+ 256 B`）；
     - `HFI_BUFFER_LINE`（`0x8`，`PORT_BITSTREAM = 1`，个数 `1`）：`hfi_buffer_line_enc(aw, ah, is_10bit=0, pipes=4, lcu, codec)`（含 VPU2 `size_vpss_line_buf`）；
     - `HFI_BUFFER_BITSTREAM`（`0x1`，`PORT_BITSTREAM = 1`，个数 `4`）：每槽 `size_bin_bitstream_enc(aw, ah, rc_type)`（4 KiB 对齐，或直接复用每槽 `2 MiB` 的 `inputRingBuf`）。
   - **Bank 1（`SID 0x2187`，Pixel，`0xb3150` 参数 `8`）**：
     - `HFI_BUFFER_DPB`（`0x6`，`PORT_BITSTREAM = 1`，个数 **`1`**）：对应主线 `BUF_SCRATCH_2`，尺寸 `hfi_buffer_scratch2_enc(aw, ah, num_ref=1, is_10bit=0) = (qc08c_recon_bytes * 4) + 4096`（固件 `0xba210 -> 0xb56e0` 在 C2 模式下自动将该单块连续 IOVA 切分为 `num_ref + 3 = 4` 帧 QC08C UBWC 重建参考帧）；
     - `HFI_BUFFER_VPSS`（`0xd`，`PORT_RAW = 2`）：当 `raw_w == dst_w && raw_h == dst_h` 且未开启自适应模糊时尺寸为 **`0 B`（无需分配与入队）**；
     - `HFI_BUFFER_RAW`（`0x2`，`PORT_RAW = 2`）：零拷贝直映客端 `MiniIOSurface`（最多 32 槽 IOVA 缓存），并配 `2` 个内核回退槽 `rawBounce[0..1]`（每槽 `align4096(align128(w) * align32(h) * 3 / 2)`）。

2. **典型分辨率编码缓冲精确字节数核算表（按 LCU 对齐尺寸 `(aw, ah)` 计算，`STAGE_2` VBR, `pipes = 4`, `num_ref = 1`, 8-bit NV12）**：

| 规格与编码标准 | `ARP` (B0) | `BIN` (B0) | `COMV` (B0) | `NON_COMV` (B0) | `LINE` (B0) | `DPB/SCR2` (B1) | 单槽码流 `BS` (B0) | 单帧 `RAW` NV12 (B1) | 单路总内核 RAM（含 4 槽 BS + 2 槽 Bounce） |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`128x128` H.264** (`probe=5`) | `204,800` | `1,278,464` | `10,752` | `266,240` | `309,504` | `135,168` | `122,880` | `24,576` | **`2.62 MiB`**（B0 `2.45` + B1 `0.18`） |
| **`128x128` HEVC** | `204,800` | `1,278,464` | `4,608` | `265,472` | `307,200` | `135,168` | `122,880` | `24,576` | **`2.62 MiB`**（B0 `2.44` + B1 `0.18`） |
| **`1280x720` H.264** | `204,800` | `9,563,648` | `436,224` | `392,448` | `509,952` | `5,804,032` | `864,256` | `1,413,120` | **`22.12 MiB`**（B0 `13.89` + B1 `8.23`） |
| **`1280x720` HEVC** (`1280x736`) | `204,800` | `9,787,904` | `207,872` | `299,264` | `500,736` | `5,804,032` | `884,736` | `1,413,120` | **`22.11 MiB`**（B0 `13.88` + B1 `8.23`） |
| **`1920x1080` H.264** (`1920x1088`) | `204,800` | `21,661,184` | `983,040` | `542,720` | `628,224` | `12,636,160` | `1,961,984` | `3,133,440` | **`48.43 MiB`**（B0 `30.40` + B1 `18.03`） |
| **`1920x1080` HEVC** (`1920x1088`) | `204,800` | `21,661,184` | `458,752` | `345,600` | `617,472` | `12,636,160` | `1,961,984` | `3,133,440` | **`47.73 MiB`**（B0 `29.70` + B1 `18.03`） |

### 2.4 端口启动顺序、属性订阅、`HFI_CMD_DRAIN` 与有序销毁状态机

反汇编 `venc_c2QBuf`（`0x83d98..0x83ec8`）、`venc_c2EmptyBufferDone`（`0x83ed0..0x840d4`）、`venc_c2FillBufferDone`（`0x840d8..0x844e8`）、`venc_c2Stop`（`0x84e28..0x85670`）及 `venc_c2Drain`（`0x856a0..0x856d8`）得出以下固件状态铁律：

1. **数据缓冲入队时机铁律（与解码器相同，违反即静默丢包）**：
   - `venc_c2QBuf` 在 `0x83de4..0x83de9` 检查 `PORT_BITSTREAM` 状态字 `[ctx + 0x42c] == 2`（`STARTED`），在 `0x83e01..0x83e0c` 检查 `PORT_RAW` 状态字 `[ctx + 0x428] in {2, 3, 4}`；**若在 `HFI_CMD_START` 完成前提前入队 `HFI_BUFFER_BITSTREAM` 或 `HFI_BUFFER_RAW`，函数直接跳转 `0x83dcd` 返回 `0` 且不入队**！
   - 相反，内部缓冲（`ARP`/`BIN`/`COMV`/`NON_COMV`/`LINE`/`DPB`）**必须在 `HFI_CMD_START` 之前入队**，否则 `venc_c2Start`（`0x84888`）报错 `"SW does not set all required BITSTREAM port internal buffers"`。
2. **精确 8 步编码会话生命周期序列**：
   - **Step E1（打开与全局配置）**：发 `HFI_CMD_OPEN(session_id)`（等 ACK） -> 发 `PORT_NONE` 属性 `HFI_PROP_CODEC (2/4)`、`HFI_PROP_STAGE`、`HFI_PROP_PIPE (4)`。
   - **Step E2（配置 `PORT_RAW` + 入队 `ARP`）**：发 `PORT_RAW (2)` 属性（`COLOR_FORMAT=1`、`RAW_RESOLUTION`、`CROP_OFFSETS`、`LINEAR_STRIDE_SCANLINE`、`SIGNAL_COLOR_INFO`、`BUFFER_HOST_MAX_COUNT=64`） -> 入队 `HFI_BUFFER_ARP (9)`（`PORT_NONE`）。
   - **Step E3（配置 `PORT_BITSTREAM` + 入队内部缓冲）**：发 `PORT_BITSTREAM (1)` 属性（`BITSTREAM_RESOLUTION`、`CROP_OFFSETS`、`FRAME_RATE`、`PROFILE`、`LEVEL`、`[TIER]`、`[CABAC_SESSION]`、`SEQ_HEADER_MODE=4`、`RATE_CONTROL`、`TOTAL_BITRATE`、`[TOTAL_PEAK_BITRATE]`、`MAX_GOP_FRAMES`、`MAX_B_FRAMES=0`、`BUFFER_HOST_MAX_COUNT=64`、`COMV_BUFFER_COUNT=4`） -> 依次入队 `BIN (7)`、`COMV (10)`、`NON_COMV (11)`、`LINE (8)`、`DPB (6)`（均挂 `PORT_BITSTREAM`，置 `HFI_BUF_HOST_FLAGS_CB_NON_SECURE = 0x200`）。
   - **Step E4（订阅输出帧类型 + 双端口启动）**：向 `PORT_BITSTREAM (1)` 发送 `HFI_CMD_SUBSCRIBE_MODE`（`0x0100000b`，`HOST_FLAGS_NONE`，`PAYLOAD_U32_ARRAY`，`{HFI_MODE_PROPERTY (2), HFI_PROP_PICTURE_TYPE (0x03000162)}`；注：不同于解码器 `vDec_SubscribeMode@0x037e0e`，真机 `vpu-enc-a-probe5-1202` 与 `venc_c2SetSubscribeMode@0x08ca28..0x08ccc3` 反汇编实证编码器置位 `[ctx+0x538]` 后于 `0x08cc89` 直接返回 `0`，**不回发 `MSG_Q` 响应包**，故不置 `RESPONSE_REQUIRED` 且与 `START(PORT_BITSTREAM)` 一并敲门铃），使 `venc_c2FillBufferDone`（`0x84287..0x842f9`）在每帧输出包内附带 `HFI_PROP_PICTURE_TYPE`（`1 = IDR`, `2 = P`, `4 = B`, `8 = I`） -> 发 `HFI_CMD_START(PORT_BITSTREAM = 1)`（等 ACK） -> 发 `HFI_CMD_START(PORT_RAW = 2)`（等 ACK）。
   - **Step E5（预挂载输出码流环）**：将 4 个空闲 `HFI_BUFFER_BITSTREAM (1)` 槽入队 `PORT_BITSTREAM (1)`。
   - **Step E6（逐帧编码循环）**：若本帧请求 `ForceKeyFrame` 则先发 `HFI_PROP_REQUEST_SYNC_FRAME = 2`（`PORT_RAW`） -> 对输入 NV12 执行缓存清理（`dc cvac`） -> 发 `HFI_CMD_BUFFER(PORT_RAW = 2, HFI_BUFFER_RAW = 2, timestamp = pts_us)` -> 轮询/IRQ 等待固件返回：
     - `PORT_RAW` 的 `HFI_CMD_BUFFER`（`EBD`）：回收输入槽引用；
     - `PORT_BITSTREAM` 的 `HFI_CMD_BUFFER`（`FBD`）+ 同消息内 `HFI_PROP_PICTURE_TYPE`：对 `[iova, data_offset + data_size)` 对应的内核 VA 执行 **`dc civac`** 失效后读取 `data_size` 字节 Annex-B 码流，随即将该 `HFI_BUFFER_BITSTREAM` 槽重新入队 `PORT_BITSTREAM`。
   - **Step E7（排空 `DRAIN`）**：`venc_c2Drain`（`0x856a0`）强制校验 **`port == 2`（`PORT_RAW`）**（发往 `PORT_BITSTREAM` 会直接报 `"HFI_CMD_DRAIN has to be input port cmd"`！）。当在途帧数 `> 0` 时发 `HFI_CMD_DRAIN(PORT_RAW = 2, PAYLOAD_NONE)`，收集剩余 `FBD` 直至收到 `HFI_CMD_DRAIN` 完成通知（`venc_c2EmptyBufferDone@0x8409f..0x840c1` `'Send DRAIN Done'`，其 `pkt_flags = 0` 而异常路径 `0x8574b` 置 `FW_FLAGS_SESSION_ERROR`）及 `HFI_BUF_FW_FLAG_LAST (0x10000000)`；若在途帧数为 `0`，直接在宿主侧立即返回成功（免超时等待）。
   - **Step E8（有序停止与关闭）**：`HFI_CMD_STOP(PORT_RAW = 2)`（等 ACK） -> `HFI_CMD_STOP(PORT_BITSTREAM = 1)`（等 ACK，固件在 `0x853ce..0x85555` 自动释放并返回内部缓冲） -> 发送 `HFI_CMD_BUFFER(PORT_NONE, HFI_BUFFER_ARP, flags |= HFI_BUF_HOST_FLAG_RELEASE)` -> `HFI_CMD_CLOSE(session_id)`（等 ACK） -> 在 `pong_smmu_lease_lock()` 下解映本会话全部 Bank 0/1 IOVA（校验 `unmapped == true`），若活跃会话数归零则启动共享 `1500 ms` 定时器进入 Step 10 两阶段下电。

---

## 3. 核查项三：与现有 `ZizhanVpuService` / `AppleVideoToolboxParavirtualizationDriver` 复用边界

### 3.1 模块复用度与最小代码增量评估

现有 `VPU-03b / VPU-04` 双层架构天然适配读写双向扩展，**超过 80% 的底层基础设施可 100% 原样复用，零重复建设**：

| 子系统层级 | 100% 直接复用（零改动） | 编码新增 / 扩展点（最小增量） | 预估净增代码量 |
| :--- | :--- | :--- | :---: |
| **硬件电源与固件层**<br>(`ZizhanVpuPlan.h`, `ZizhanVpuFw.h`) | `PAS 9` 启停、`VIDEO_CC` 时钟/复位、RPMh 投票、INTID `206` 中断锁、4 MiB `CMD_Q`/`MSG_Q`、`1500 ms` Step 10 下电、`ZizhanSleep` `WillSleep` `300 ms` 抢占、SMMU 故障熔断 `quarantine` | **0 改动** | `0` LOC |
| **纯 C 编码规划与协议头**<br>(新增 `ZizhanVpuEncodePlan.h`, 扩展 `ZizhanVpuNalConvert.h`) | HFI Gen2 包头构建器、3-pass 响应解析框架、4 KiB 守卫页切片分配器 | ① `ZizhanVpuEncodePlan.h`：编码内部缓冲计算公式、编码 HFI 状态机、128x128 NV12 测试源生成与 Annex-B 校验器；<br>② `ZizhanVpuNalConvert.h`：Annex-B 起始码扫描 -> 提取 VPS/SPS/PPS 生成 ISO `avcC`/`hvcC` 记录 + 4B 大端长度前缀 `'sdat'` 转换器 | `~550` LOC |
| **内核服务层**<br>(`ZizhanVpuAbi.h`, `ZizhanVpuService.{h,cpp}`) | `VpuHwRuntime` 单例、2 个硬件会话槽池、SMMU 600 页页表池与 `196,608` 跨度表、32 槽 `MiniIOSurface` IOVA 缓存、`clientClose` 异常回收 | 会话槽标记 `is_encoder`（共享 `ZIZHAN_VPU_MAX_HW_SESSIONS = 2`），新增内核内部钩子 `zizhan_vpu_kern_open_encode` / `configure_encode` / `encode_surface_or_raw` / `drain_encode` 及 `ExternalMethod` 编码选择子，增加非破坏性只读缓存清理 `cleanOnlyToPoc` (`dc cvac`) | `~420` LOC |
| **半虚拟化桥接层**<br>(`ZizhanVtPvProto.h`, `ZizhanVtParavirt.cpp`) | `IOUserClient` Selectors `0..4`、48B `'vtpv'` 编解码、`bplist00` 读写器、UUID 会话表、每会话异步工作线程 | ① 补齐 `videocodecd,replayd,VTEncoderXPCServ,vt-enc-bench18` 沙盒白名单；<br>② 新增 `'encs'`/`'+enc'`/`'esup'`/`'ecop'`/`'eset'`/`'emul'`/`'esta'`/`'epfr'`/`'efrm'`/`'ecfr'`/`'einv'`/`'-enc'` 处理分支；<br>③ 新增 `'Epba'`、`'fdsc'`/`'sary'`/`'sbuf'` 序列化器及 `<=16 KiB` `0x12..0x02` `'Eemt'` 分片投递器（配 Selector 4 背压续发） | `~520` LOC |
| **基准自检与主机单测**<br>(`ZizhanVpuBringup.h`, `vt_enc_bench18.c`, `tests/`) | `vt-bench-stage.sh` 三层 Jetsam `256 MB` 提权模板、macOS clang + Linux GCC 14 ASan/UBSan 测试脚手架 | Phase A `zizhan_vpu_probe=5`（`~140` LOC）+ Phase B `userland/vt_enc_bench18.c`（`~320` LOC）+ 主机单测 `zizhan-vpu-encode.{c,py}` 与 `zizhan-vt-pv` 编码用例 | `~460` LOC |

### 3.2 SMMU 预算与 `MiniIOSurface` `128 x 32 = 4096` 零拷贝几何证明

1. **双会话并发 SMMU IOVA 与物理跨度预算（零扩容需求）**：
   - 现有单会话 IOVA 子区间跨度为 **`384 MiB`（`0x18000000`）**：槽 0 `[0x26000000, 0x3e000000)`，槽 1 `[0x3e000000, 0x56000000)`。
   - 最严苛并发场景（**相册 1080p HEVC 硬解 + 1080p H.264 硬编实时转码**）：
     - 槽 0（1080p HEVC 硬解）：内部/DPB/RAW `~205 MiB` + 32 槽零拷贝输出表面 `~96 MiB` = **`~301 MiB < 384 MiB`**（最坏 4K 离散页约 `53,000 + 24,576 = 77,576` 段）；
     - 槽 1（1080p H.264 硬编）：内部/DPB/BS/Bounce **`~48.43 MiB`** + 32 槽零拷贝输入表面 `~96 MiB` = **`~144.43 MiB << 384 MiB`**（最坏 4K 离散页约 `12,397 + 24,576 = 36,973` 段）；
     - 双槽合计 SMMU 4K 段数上界 `77,576 + 36,973 + 1,024 (UC_REGION) = 115,573 << kMaxGlobalSmmuRanges (196,608)`，L3 页表占用完全落在既有 `600` 页配额内。
2. **输入 `MiniIOSurface` 零拷贝恒等式与两级回退**：
   - 当 `'Epba'` 指定 `BytesPerRowAlignment = 128`、`ExtendedPixelsBottom = align32(h) - h`、`PlaneAlignment = 4096` 时，客端 CoreVideo 在 `MiniIOSurface` 偏移 `0` 处存放 24B `CVPlanarPixelBufferInfo_YCbCrBiPlanar`，Y 平面始于 `y_offset = 4096`，UV 平面始于 `uv_offset = y_offset + align4096(y_stride * y_scanlines)`。
   - 由于 $y\_stride = 128 \cdot m$ 且 $y\_scanlines = 32 \cdot n$，恒有：
     $$y\_stride \times y\_scanlines = (128 \times 32) \cdot (m \cdot n) = 4096 \cdot (m \cdot n)$$
     即**任意分辨率下 Y 平面字节数天然是 `4096` 的整数倍**，`uv_offset - y_offset == y_stride * y_scanlines` 恒成立，100% 契合 Iris2 `HFI_COLOR_FMT_NV12` 对紧邻双平面的硬件寻址要求！
   - 若调用方传入非池分配的外部 `CVPixelBuffer`（如 `bpr = 384` 非 `align128(w)`、`uv_offset` 带额外间隙或 `y_offset` 非 4K 对齐），`zizhan_vtpv_surface_zero_copy_ok()` 自动返回 `0`，由内核按行拷入 `rawBounce[0..1]`（Y 拷 `height` 行并清零底部扩展行，UV 拷 `(height + 1) >> 1` 行），实现 100% 兼容。
3. **DMA 缓存一致性读写不对称规范**：
   - **编码输入（CPU/GPU 写 -> Iris2 `SID 0x2187` 读）**：提交 `HFI_CMD_BUFFER(PORT_RAW)` 前执行 **`dc cvac` + `dsb sy`**（仅写回脏行至 PoC，不驱逐调用方预览线程仍在读取的只读缓存行）；
   - **编码输出（Iris2 `SID 0x2180` 写 -> CPU 读）**：收到 `FBD` 后、CPU 扫描 Annex-B 起始码前，对输出码流槽 `[va + data_offset, va + data_offset + align64(data_size))` 执行 **`dc civac` + `dsb sy`**，彻底消除循环复用码流槽上的投机预取脏读。

### 3.3 核心工程风险与前置消解矩阵

| 编号 | 风险点 | 根因定位 | 前置消解措施 |
| :---: | :--- | :--- | :--- |
| **R-1** | 客端输入 `IOSurface` 池耗尽卡死 | `[storage+0x58]` 需 `'efrm'` 回复与 `'Eemt'` 携带 `',uui'` 双标志才释放 | 封装统一 `emitEncodedFrameOrDrop()`：正常输出、主动丢帧、`WillSleep` 中断、`einv` 清退全路径强制附带原 16B `',uui'` |
| **R-2** | 1080p IDR 帧触发 `-19091` 解包失败或队列满丢包 | `IOSharedDataQueue` 单包上限 `16 KiB`、总容量 `256 KiB` | 实现严格 `<= 16,384 B` 的 `0x12..0x02` 多包分片器；`enqueue` 满时挂入待发队列并由 Selector 4 唤醒续发 |
| **R-3** | 系统录屏或第三方 App 硬编连不上内核服务 | iPadOS 18 默认走独立 `videocodecd` / `replayd` 进程 | `ZIZHAN_VTPV_SANDBOX_GRANT_LIST` 显式纳入 `videocodecd,replayd,VTEncoderXPCServ` |
| **R-4** | B 帧重排导致时间戳错位与低延迟推流抖动 | B 帧需 `DTS != PTS` 及额外参考帧缓冲 | Phase B 默认设 `HFI_PROP_MAX_B_FRAMES = 0`（P-only，`PTS == DTS`），对 `'eset'` 的 `AllowFrameReordering` 接受但内部保持 `0` B 帧（符合 `VideoToolbox` 允许编码器少用 B 帧的规范） |
| **R-5** | 编码中途合盖休眠导致 PSCI `CPU_OFF` 超时或 UAF | 活跃 DMA 期间进入 `kIOMessageSystemWillSleep` | 100% 复用 `zizhan_vpu_sleep_preempt()`（`300 ms` 预算收尾 `STOP/CLOSE/PAS_SHUTDOWN(9)` + SMMU 解映），对挂起帧回传 `FrameDropped` `'Eemt'`（带 `',uui'`）释放表面，唤醒后遇下个帧自动置 `ForceKeyFrame` 重建会话 |

---

## 4. 核查项四：工程 `Go / No-Go` 裁决与泳道 B 分步实施蓝图

### 4.1 正式裁决

- **裁决结论**：**`VERDICT: GO`**
- **依据**：`22H374` 原生内置 `ParavirtualizedVideoEncoder` 且与已真机跑通的 `AppleVideoToolboxParavirtualizationDriver` 100% 共用传输层；SM8475 `vpu20_4v.mbn` 的 `HFI_CODEC_ENCODE_AVC (2)` / `HEVC (4)` 属性、缓冲尺寸与状态机已由固件机器码与主线 `iris` 双重锁定；单路 1080p 编码内存仅 `~48 MiB`，零新增系统休眠或 SMMU 架构风险。
- **排期建议**：直接派发泳道 B 按 **Phase A（内核自回环探针）-> Phase B（`ZizhanVpuService` + `VideoToolbox` 全栈桥接）** 两步窄增量落地，保持所有默认启动项（`zizhan_vpu_probe=0`、`zizhan_vpu_service=0`、`zizhan_vpu_vt=0`）100% 零回归。

### 4.2 Phase A 实施规格：`VPU-ENC-A`（内核 `zizhan_vpu_probe=5` 128x128 H.264 硬编 + 硬解回环自校验）

1. **目标与边界**：
   - 在不引入任何用户态/VideoToolbox 变量的前提下，用一次无人值守临时启动实证 SM8475 `vpu20_4v.mbn` 的 `HFI_CODEC_ENCODE_AVC (2)` 硬件编码闭环与 Step 10 干净下电。
   - 保持 `zizhan_vpu_probe=0/1/2/3/4` 既有行为 100% 字节级不变；仅当 `zizhan_vpu_probe=5` 显式传入时运行，失败记录 `ZIZHAN_VPU_PROBE5: FAIL reason=...` 并安全退回正常启动，绝不 panic。
2. **交付文件清单**：
   - `drivers/PongPower/ZizhanVpuEncodePlan.h`（纯 C 零 IOKit 依赖头文件）：实现 `hfi_buffer_{bin,comv,non_comv,line,scratch2}_enc` 计算器、4 KiB 守卫页布局器（`128x128` 合计 `2.62 MiB`）、8 步编码 HFI 组包/解析状态机、合成 `128x128` 纯色 NV12 帧生成器（`Y=0x52 (82), U=0x68 (104), V=0x98 (152)`，`24,576 B`）及纯 C Annex-B 码流校验器 `zizhan_vpu_h264_enc_bitstream_valid()`（验证存在合法 4B 起始码及非空 `SPS(7) + PPS(8) + IDR(5)` NAL）。
   - `drivers/PongPower/ZizhanVpuBringup.h` & `drivers/PongPower/ZizhanVpuProbe.h`：接入 `mode == 5`：
     1. 执行 Step 1..9 冷上电与 `SYS_INIT`；
     2. 运行 `HFI_CODEC_ENCODE_AVC (2)` 会话（`128x128@30fps`，Constrained Baseline L2.0，`SEQ_HEADER_MODE=4`，`MAX_GOP_FRAMES=30`，`MAX_B_FRAMES=0`，`TOTAL_BITRATE=500000`），提交 1 帧合成 NV12（`dc cvac`），等待 `EBD` + `FBD` + `DRAIN(PORT_RAW)`，执行 `dc civac` 后校验输出码流 `bytes >= 32 && bytes <= 65536` 且通过 `zizhan_vpu_h264_enc_bitstream_valid()`，按 Step E8 关闭编码会话；
     3. **同机硬解回环自证**：在同一次上电周期内，将该硬件编码产出的真实 Annex-B 字节流直接喂入既有已验证的 `HFI_CODEC_DECODE_AVC (1)` 128x128 硬解流程（预填 `0xA5` 哨兵），校验硬解还原出的 NV12 平面均值/中位数满足 `|y - 82| <= 8 && |u - 104| <= 8 && |v - 152| <= 8`；
     4. 执行 Step 10 两阶段逆序下电，输出单行 `<220 B` 日志：`ZIZHAN_VPU_PROBE5: PASS codec=avc_enc_dec w=128 h=128 bs_bytes=... pic_type=1 y_avg=... u_avg=... v_avg=... pas_x0=0 q=0`。
   - `tools/zizhan/tests/zizhan-vpu-encode.{c,py}`（挂入 `check-daily-use-host.py`）：覆盖缓冲尺寸断言、守卫页无重叠断言、模拟固件状态机正负向用例（端口未启动入队拒绝、`PORT_BITSTREAM` 误发 `DRAIN` 拒绝、超时回收），通过 macOS clang + Linux `gcc:14` ASan/UBSan 及双 defconfig（`pong_ipados18_ci_defconfig` / `zizhan_ipados18_gpu_defconfig`）`JOBS=4` 编译。
3. **Phase A 准出判据**：
   - 真机 `zizhan_vpu_probe=5` 临时启动日志出现 `ZIZHAN_VPU_PROBE5: PASS` + `TEARDOWN ... pas_x0=0 td_rc=0 fsr=0x400 quarantine=0`，SLPI 正常复用 SMMU 槽位，深睡 `asleep_ms >= 200000` 且 `0 panic / 0 SError / 0 VMFAULT`。

### 4.3 Phase B 实施规格：`VPU-ENC-B`（`ZizhanVpuService` 硬编引擎 + `VideoToolbox` 桥接 + `vt-enc-bench18`）

1. **交付文件清单**：
   - `drivers/PongPower/ZizhanVpuNalConvert.h`：新增 `zizhan_vpu_annexb_to_avcc_hvcc()`（扫描 Annex-B 提取最新 `VPS/SPS/PPS` 拼装 `avcC`/`hvcC` 扩展块，并将 `SEI` + VCL Slice 原地/缓冲转换为 4B 大端长度前缀 `'sdat'`，全程无符号防溢出边界检查）。
   - `drivers/PongPower/ZizhanVpuAbi.h` & `drivers/PongPower/ZizhanVpuService.{h,cpp}`：
     - 在 `ZizhanVpuOpenArgs::flags` 增加 `ZIZHAN_VPU_OPEN_FLAG_ENCODER = (1u << 2)`，新增编码配置结构 `ZizhanVpuEncConfigArgs`（码率模式、目标/峰值码率、帧率、GOP、Profile/Level、色彩空间）与 `ZizhanVpuSelEncodeFrame = 6`（以及对应的 `zizhan_vpu_kern_*_encode` 内核直调 API）；
     - `ZizhanVpuStatsOut` 新增 `enc_zero_copy_frames`、`enc_bounce_frames`、`enc_frames_out` 统计项；
     - 编码与解码共享 `ZIZHAN_VPU_MAX_HW_SESSIONS = 2` 槽位池、`1500 ms` 空闲自动下电定时器与 `WillSleep` 抢占钩子。
   - `drivers/PongPower/ZizhanVtPvProto.h` & `drivers/PongPower/ZizhanVtParavirt.cpp`：
     - 更新 `ZIZHAN_VTPV_SANDBOX_GRANT_LIST`（含 `videocodecd,replayd,VTEncoderXPCServ,vt-enc-bench18`）；
     - 实现 §1.4 全部编码消息处理、`'Epba'` 池属性下发、`'fdsc'`/`'sary'`/`'sbuf'` 构造器、双标志防泄漏 `emitEncodedFrameOrDrop()` 及 `<=16 KiB` `0x12..0x02` `'Eemt'` 多包分片与 Selector 4 流控续传。
   - `userland/vt_enc_bench18.c` & `tools/zizhan/mac/os-snippets/vt-enc-bench-stage.sh`（签入 `com.apple.videotoolbox.encode-in-process`、`com.apple.videotoolbox.decode-in-process` 与 `com.apple.private.memorystatus`，配置 256 MB 三层 Jetsam 豁免）：执行 **7 阶段端到端无人值守自检**：
     - **Stage 1（`128x128` H.264 零拷贝硬编 + 硬解像素回环）**：创建原生 `VTCompressionSession`（断言 `kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder == kCFBooleanTrue`），从 `VTCompressionSessionGetPixelBufferPool` 取池分配 `'420v'` 表面编码 16 帧（含第 8 帧 `kVTEncodeFrameOptionKey_ForceKeyFrame = true`），验证 `enc_zero_copy_frames` 精确 `+16`、`avcC` 非空、首帧与第 8 帧 `NotSync == false`、其余 P 帧 `NotSync == true`，并送入 `VTDecompressionSession` 验证还原像素 `|y-82|<=8, |u-104|<=8, |v-152|<=8`；
     - **Stage 2（`128x128` HEVC 零拷贝硬编 + 硬解回环）**：编码 8 帧 HEVC Main，验证 `hvcC`、`enc_zero_copy_frames` `+8` 与回环解码像素；
     - **Stage 3（非对齐 `BytesPerRowAlignment=192` 外部表面回退）**：构造 `bpr=384` 的外部 `CVPixelBuffer` 编码 4 帧，验证自动走 `enc_bounce_frames` `+4` 且回环像素正确；
     - **Stage 4（`1920x1080` H.264 16 帧零拷贝硬编 + `>16 KiB` 多分片验证）**：构造高纹理棋盘/渐变图案使首帧 IDR `> 24 KiB`（强制覆盖 `'Eemt'` `0x12..0x02` 多分片重组路径），统计 16 帧吞吐 fps 与 `p50/p90` 延迟并做硬解抽样像素核验；
     - **Stage 5（`1920x1080` HEVC 16 帧零拷贝硬编）**：验证 1080p CTB-32（`1920x1088` 编码高 + `bottom_crop = 8`）`hvcC` 尺寸为精确 `1920x1080` 且硬解无绿边；
     - **Stage 6（`1080p 硬解 + 1080p 硬编` 双线程并发转码 + `1500 ms` 动态下电）**：双线程同时跑 12 帧 1080p 硬解与 12 帧 1080p 硬编（占满 2 个硬件槽），先关 1 路等待 `1700 ms` 验证 `hw_pm_state == ACTIVE (2)`，再关第 2 路等待 `2200 ms` 验证 `PM_OFF auto>=1 pas_x0=0 q=0`；
     - **Stage 7（`3840x2160` 4K 自动软编回退门控）**：创建 4K `VTCompressionSession` 编码 1 帧，断言 `status == 0`、`UsingHardwareAcceleratedVideoEncoder == kCFBooleanFalse`、`quarantine == 0`，打印 `ZIZHAN_VT_ENC_BENCH18: PASS`。
2. **Phase B 准出判据**：
   - 主机 `zizhan-vpu-encode.py`、`zizhan-vt-pv.py`、`zizhan-vpu-service.py`（macOS clang & Linux `gcc:14` ASan/UBSan）与双 defconfig 内核链接全绿；
   - 真机 `zizhan_vpu_service=1 zizhan_vpu_vt=1` 无人值守运行 Stage 1..7 输出 `ZIZHAN_VT_ENC_BENCH18: PASS exit(0)`，随后锁屏深睡 `asleep_ms >= 200000`、`cpu_off_fail=0`、`quarantine=0`、`0 panic / 0 Jetsam`。
