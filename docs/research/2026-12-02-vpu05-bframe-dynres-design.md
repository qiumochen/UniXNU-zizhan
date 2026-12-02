# Phase 4 `VPU-05`：真实视频流攻坚（B 帧重排 + `720p↔1080p` 动态切分辨率 + `SIGKILL` 强杀恢复 + 默认开启准入）真值调研与架构设计

- **日期**：2026-12-02
- **基线版本**：`c9553c236823649c1e619f32cc00e4b4e92c57b3`（`origin/main`，已合入 `VPU-03/04` 与 XNU `0050` 零拷贝及双会话并发真机验证基线）
- **目标平台**：Xiaomi MIX Fold 2（`zizhan`，SM8475，12 GiB LPDDR5）运行 iPadOS 18.7.10（`22H374` / Darwin 24）
- **验证级别**：`HOST_VERIFIED`（一手二进制反汇编真值核查 + 全栈修复设计 + 主机 `CoreMedia`/`VideoToolbox` 像素级交叉验证）

---

## 0. 核心结论速览（Executive Summary）

1. **B 帧出帧顺序与同步/异步契约唯一真值：宿主必须按 `DECODE_ORDER`（解码序，延迟 `0`）发射 `'Demt'`，携带原始非单调 `PTS` 交由上层显示队列按 `PTS` 排序**
   - 经逐指令反汇编 `<22H374 dyld_shared_cache_arm64>` 中 `VideoToolbox.framework` 的 `_VTDecoderSessionEmitDecodedFrame`（`0x1927b2a88`）-> `_vtDecompressionDuctEmitDecodedFrame`（`0x1927b2ba0..0x1927b2fbc`）与 `_vtDecompressionDuctDecodeSingleFrame`（`0x1927b25fc..0x1927b27f0`）确认：**`VTDecompressionDuct` 内部不存在任何帧重排缓冲**——每次宿主下发 `'Demt'`（携带 `,frm` token），客端从 `[duct + 0x30]` 字典查回该 `CMSampleBuffer` 绑定的原始 `presentationTimeStamp`、`duration` 与 `sourceFrameRefCon`，当场回调 `decompressionOutputCallback`（`0x1927b2ecc`）或 `outputHandler`（`0x1927b2f1c`）。
   - 在同步解码模式（`(decodeFlags & 0x9) == 0`，即未置位 `kVTDecodeFrame_EnableAsynchronousDecompression = 0x1` 与 `kVTDecodeFrame_1xRealTimePlayback = 0x8`）下，`_ParavirtualizedVideoDecoder_DecodeFrameWithOptions`（`0x192adfd74..0x192adff68`）通过 `_VTParavirtualizationGuestSendMessageToHostAndCopyReplySync`（`0x192adff3c`，超时 `_kVTParavirtualizationCodecOperationReplyTimeout` ≈ `2.1475 s`）阻塞等待宿主回复 `'dfrm'`，且调用方要求 `'dfrm'` 返回前该帧的 `'Demt'` 回调已完成。若宿主令固件按 `DISPLAY_ORDER` 延迟出帧，输入参考帧 `P3`（解码序 `I0, P3, B1, B2`，显示序 `I0, B1, B2, P3`）时固件会扣留 `P3` 等待后续 `B1/B2` 到齐，导致同步 `'dfrm(P3)'` 无法在返回前触发 `'Demt(P3)'`（违背 `VTDecompressionSessionDecodeFrame` 同步契约），且深 B 金字塔会耗尽 `PORT_RAW` 8 槽挂起缓冲。
   - 反汇编 `<local vpu20_4v.mbn>`（SM8475 Iris2 Xtensa 固件）`vDec_SetProperty_c2` 跳转表（`0x0010c0`）与 `h264DecSendIPSC`（`0x049d58`）确认：属性 `0x0300015b`（`HFI_PROP_DECODE_ORDER_OUTPUT`，表项 `0x5b -> 0x0356bf`）原生受支持，置 `1` 后固件置位 `[ctx + 0x40] |= 0x4` 与 `[ctx + 0x124] = 1`：参考帧（`I`/`P`/参考 `B`）仍完整保留在内部 UBWC `HFI_BUFFER_DPB` 槽位供双向运动补偿预测，而 VPSS 线性 NV12 `PORT_RAW` 输出延迟降为 `0`，每解完一帧（无论 `I`/`P`/`B`）当场触发 `PORT_RAW INPUT` 回调。这与兄弟项目 `<UniXNU-sheng>`（`drivers/QcomIris/kernel/VtHost.cpp` + `IrisSession.c`）的契约 100% 一致。
2. **同会话动态切分辨率（`1280x720 ↔ 1920x1080`）双路径真值：客端 `dcan -> dfin -> dfrm('fdsc')` 原地切换（不重发 `dsta`！）+ 固件带内 `DynamicIpsc`**
   - 反汇编 `_vtDecompressionSessionDecodeFrameCommon`（`0x1927e5318..0x1927e5454`）与 `.cold.2`（`0x192acca18..0x192acca48`）确认：当 `CMSampleBuffer` 的 `CMFormatDescription` 变化时，`22H374` 先发 `'dcan'`（携带新 `,fds`）询问 `,can`；若 `,can == 0` 直接报错 `-12916`（`kVTFormatDescriptionChangeNotSupportedErr`）并触发上层重建会话；若 `,can != 0`，客端自动调用 `_VTDecompressionSessionWaitForAsynchronousFrames`（发送 `'dfin'` 排空旧分辨率尾帧），**不再次发送 `'dsta'`**，而是直接在下一帧 `'dfrm'` 的 `'sbuf'` 容器内嵌入 `'fdsc'`（`0x66647363`）格式描述子原子（`_VTParavirtualizationCreateSerializedAtomDataBlockBufferForSampleBuffer` @ `0x192ad8dc4` -> `_vtParavirtualizationAtomWriterAppendCMFormatDescription` @ `0x192ad9268`）。
   - 同时，HLS/DASH/WebRTC 流还可能在 `CMFormatDescription` 不变时直接在 Annex-B/AVCC 码流内插入新分辨率 SPS/PPS，触发固件带内 `PORT_SETTINGS_CHANGED`（`DynamicIpsc`）。本设计在内核同时打通 **主动式 `'fdsc'` 切换** 与 **被动式带内 `DynamicIpsc` 切换**，在 `PORT_RAW` 安全停港后批量解映旧 `SurfaceCacheEntry` SMMU IOVA、调用 `MiniIOSurfaceDrop`、复位 `slot->nextSurfIova`、经 `'Dfub'` 归还客端挂起表面、下发新尺寸 `'Dpba'` 触发客端重建 `CVPixelBufferPool`（`0x1927b08f4`），再预拉取新尺寸 `IOSurface` 恢复 100% 零拷贝硬解。
3. **进程中途 `SIGKILL` 强杀恢复闭环：`<1 ms` 唤醒中断解码轮询 + 严格四层锁序逆序回收 + `1500 ms` `PM_OFF`**
   - 父进程对正在硬解的子进程发送 `SIGKILL` 时，XNU 任务销毁路径同步调用 `ZizhanVtParavirtUserClient::clientClose()` -> `invalidateAllSessions()`。通过将 `s->stopping` 升级为原子标志并联动 `zizhan_vpu_kern_wake_waiters()` 广播唤醒 `gIrqCount`，正在等待固件中断的 worker 线程在 `<1 ms` 内安全退出轮询（取代原先最长 `2000 ms` 的超时等待），随即执行 `STOP(PORT_RAW) -> STOP(PORT_BITSTREAM) -> SESSION_CLOSE -> SMMU unmap -> MiniIOSurfaceDrop`，确保 `smmu_quarantined == 0`、`1500 ms` 准时回落 `ZIZHAN_VPU_PM_OFF`（`pas_x0=0, fsr=0x400`），后续新进程/新会话硬解 100% 恢复。
4. **默认开启（Default-ON）准入评估结论：架构与安全门禁在补齐 `D-1/D-2` 后已满足默认开启技术条件；建议待下一波真机验收 `VPU-05` Stage 9..11 通过后切为默认 ON（本分支严格保持 `zizhan_vpu_service=0` 与 `zizhan_vpu_vt=0` 默认 OFF 不变）**
   - 补齐缺失 `/pong/firmware/vpu20_4v.mbn` 时的无副作用快速失败（返回 `-12910` 自动无感回退 Apple 软解，`ons=0, offs=0`，单次限频日志，全程维持冷态 `PM_OFF` 零功耗）后，开机空载 0 寄存器访问、0 mW 额外功耗、无 boot-args 冲突。

---

## 1. 一手二进制真值核查（`<22H374>` vs `<UniXNU-sheng>` vs `<local vpu20_4v.mbn>`）

### 1.1 B 帧解码序 vs 显示序及同步/异步 `'dfrm'` / `'Demt'` 契约

#### （1）`<22H374 dyld_shared_cache_arm64>` 客端行为核实

| 关键函数 | `22H374` 虚拟地址 | 实证行为与寄存器/结构体偏移 |
| :--- | :--- | :--- |
| `_vtDecompressionDuctDecodeSingleFrame` | `0x1927b25fc..0x1927b27f0` | 为输入 `CMSampleBuffer` 分配单调递增的 64 位 `,frm` token，将 `{sbuf, presentationTimeStamp, duration, sourceFrameRefCon, decodeFlags}` 存入 `CFMutableDictionary` `[duct + 0x30]`，随后调用解码器 VTable `DecodeFrameWithOptions`；在 `0x1927b2784` 执行 `tst w20, #0x9`（检查 `kVTDecodeFrame_EnableAsynchronousDecompression = 0x1` 与 `kVTDecodeFrame_1xRealTimePlayback = 0x8`）决定同步或异步返回路径 |
| `_ParavirtualizedVideoDecoder_DecodeFrameWithOptions` | `0x192adfd74..0x192adff68` | 序列化 `,frm`、`,dfl`（`VTDecodeFrameFlags`）与 `,sbf`（`'sbuf'` 原子树）构造 `'dfrm'` 请求；在 `0x192adff18` 判断 `(decodeFlags & 0x1) == 0`：同步帧使用 `_kVTParavirtualizationCodecOperationReplyTimeout`（`~2.1475 s`），异步帧使用 `_kVTParavirtualizationDefaultReplyTimeout`，调用 `_VTParavirtualizationGuestSendMessageToHostAndCopyReplySync`（`0x192adff3c`）等待 `'dfrm'` 回复 |
| `_VTDecoderSessionEmitDecodedFrame` -> `_vtDecompressionDuctEmitDecodedFrame` | `0x1927b2a88` -> `0x1927b2ba0..0x1927b2fbc` | 客端收到宿主 `'Demt'`（在 `"com.apple.videotoolbox.paravirtualization.host-to-guest"` 队列上处理）后，以 `,frm` 查表 `[duct + 0x30]`，置 `[info + 0x50] = 1` 防止二次发射，取出原始 `CMSampleBuffer` 的 `presentationTimeStamp` 与 `duration`，解锁 `[duct + 0x48]` 后**零重排缓冲直接回调** `decompressionOutputCallback`（`0x1927b2ecc`）或 `outputHandler`（`0x1927b2f1c`） |
| `_VTParavirtualizationCreateSerializedAtomDataBlockBufferForSampleBuffer` | `0x192ad8bd0..0x192ad9060` | 除写入 `'stia'`（`0x73746961`，72 字节 `CMSampleTimingInfo`：`duration[0..23]`、`presentationTimeStamp[24..47]`、`decodeTimeStamp[48..71]`）外，当 `CMSampleBufferGetOutputPresentationTimeStamp` 有效时还额外写入 `'opts'`（`0x6f707473`，24 字节小端 `CMTime`） |

**精确结论**：
1. **出帧顺序必须是 `DECODE_ORDER`（解码序）**：`ParavirtualizedVideoDecoder` 只是 `VTDecompressionDuct` 下挂的底层 `VTVideoDecoder` 插件实例。Apple 媒体栈的重排发生在 `VTDecompressionSession` 之上的消费层（如 `FigVideoQueue`、`AVSampleBufferDisplayLayer`、WebKit `VideoFrame` 队列按回调给出的 `presentationTimeStamp` 排序上屏）。
2. **同步帧与异步帧在 `'DECODE_ORDER'` 下完全统一且无死锁**：
   - 异步帧（`dfl & 0x1 != 0`，Safari/AVPlayer 常规流媒体路径）：Selector 3 在 `ZizhanVtParavirt` 入队 `kWorkDfrm` 后立即向客端回复 `'dfrm'`（`,err = 0, ,inf = kVTDecodeInfo_Asynchronous`），worker 线程随后驱动硬件按解码序解出 `I0 -> P3 -> B1 -> B2`，每帧完成即发一条 `'Demt(,frm)'`，客端收到后附带各自原始 `PTS`（`0 -> 3 -> 1 -> 2`）回调上层。
   - 同步帧（`dfl & 0x1 == 0`）：Selector 3 入队 `kWorkDfrm`（`isSync = true`）后不立即发 `'dfrm'` 回复；worker 线程在 `DECODE_ORDER` 下解完当前帧（即使是参考帧 `P3` 也无需等待后续 `B1/B2`）、先向 `IOSharedDataQueue` 投递 `'Demt(,frm)'` 唤醒客端回调，紧接着投递 `'dfrm'` 回复唤醒 `SendAndWaitForReply`，100% 满足“同步 `DecodeFrame` 返回前回调已执行完毕”的契约。
3. **`kVTDecodeFrame_DoNotOutputFrame`（`0x2`）契约**：当播放器随机拖动进度条（Seek）做 GOP 前置参考帧预热（Preroll）时，`dfl` 置位 `0x2`（`ZIZHAN_VTPV_DEC_FLAG_DONT_EMIT`）。硬件**必须照常解码该帧以更新固件 DPB 参考槽**，但宿主**不得输出像素表面**：若该帧绑定了零拷贝 `IOSurface`，宿主须通过 `'Dfub'` 退还其 `,pbu` UUID，并向客端发送 `,uui = NULL`、`,ifd |= kVTDecodeInfo_FrameDropped (0x2)`、`,err = 0` 的 `'Demt'`。

#### （2）`<local vpu20_4v.mbn>` 固件 HFI Gen2 B 帧与 DPB 真值核实

- **固件属性分发表**：在 `vDec_SetProperty_c2` 跳转表（`0x0010c0`）中，属性 `0x0300015b`（`HFI_PROP_DECODE_ORDER_OUTPUT`，索引 `0x5b`）精确指向处理入口 `0x0356bf`（而非默认不支持分支 `0x0356f0`）。当载荷非零时，`0x0356bf` 将实例标志 `[ctx + 0x40]` 置位 `0x4` 并写 `[ctx + 0x124] = 1`，经 `0x0356e5` FLIX 包跳转 `0x035591` 返回成功。
- **OPB vs DPB 分离行为**：在 `h264DecSendIPSC`（`0x049d58`，关键分支 `0x049e2e..0x049e50`）中，固件在非原生 UBWC 输出（即我们使用的 `PORT_RAW = NV12 Linear` + 内部 `HFI_BUFFER_DPB = NV12 UBWC` 双缓冲分离架构）下检查 `decode_order`：
  - `PORT_RAW`（VPSS 线性转换输出口）重排延迟置为 `0`，`ZIZHAN_VPU_MULTI_MAX_RAW_SLOTS = 12u`（默认配置 `8` 个活跃槽位）对任意 B 帧层级均绰绰有余；
  - 内部 `HFI_BUFFER_DPB` 槽位仍严格按码流 SPS `max_num_ref_frames` / HEVC `sps_max_dec_pic_buffering_minus1` + 固件裕度（通常 `+4`）计算 `fw_min_count`。`ZizhanVpuMultiPlan.h` 已预留 `ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS = 20u`（覆盖 H.264/HEVC 规范最大 DPB 深度 `16` + 4 槽裕度）与 `ZIZHAN_VPU_MULTI_PTS_RING_SIZE = 256u` 时间戳侧带环，需通过主机单测显式锁死 `fw_min_count = 16` 高深度 B 帧参考槽注册路径。

---

### 1.2 流中动态切分辨率（`1280x720 ↔ 1920x1080`）协议与状态机真值

#### （1）`<22H374>` 同会话切分辨率控制流与 `'fdsc'` 线格式

反汇编 `_vtDecompressionSessionDecodeFrameCommon`（`0x1927e5318..0x1927e5454`）、`_VTDecompressionSessionCanAcceptFormatDescription`（`0x1927e5618..0x1927e572c`）、`_ParavirtualizedVideoDecoder_CanAcceptFormatDescription`（`0x192adf3c4..0x192adf45c`）与 `_vtParavirtualizationAtomWriterAppendCMFormatDescription`（`0x192ad9268..0x192ad9628`）揭示完整时序与一个关键区分：
- **外层公开查询 API vs 解码主路径差异**：公开函数 `_VTDecompressionSessionCanAcceptFormatDescription` 在 `0x1927e56e8` 硬编码了用户态同尺寸检查（`cmp x23, x22; b.ne` 返回 `0`），仅同尺寸参数集变化才下探解码器；**但实际解码主路径 `_vtDecompressionSessionDecodeFrameCommon`（`0x1927e5348..0x1927e5378`）绕过该外层包装，直接调用底层解码器 VTable `[vtable + 0x30]` -> `_ParavirtualizedVideoDecoder_CanAcceptFormatDescription`（`0x192adf3c4`），零尺寸过滤直接向宿主发送 `'dcan'`！**

```
客端 VTDecompressionSessionDecodeFrame(sbuf_new_res)
  ├─ 检测到 !CFEqual(sbuf_fmt, duct->currentFmt)
  ├─ 1. 直接调 VTable->CanAcceptFormatDescription ──► 发送 'dcan'(,fds = 新 ImageDescription)
  │     ──► 宿主校验同编码类型 & 尺寸 <= 1920x1088 ──► 回复 ,can = 1（若跨编码回复 0 则报错 -12916）
  ├─ 2. 自动调用 WaitForAsynchronousFrames ──► 发送 'dfin' 排空全部旧分辨率在途帧
  ├─ 3. 更新 duct->currentFmt（注意：客端【不会】重新发送 'dsta'！）
  └─ 4. 发送首帧新分辨率 'dfrm'，其 ',sbf' -> 'sbuf' 容器内自动附带 'fdsc' 原子树！
```

`'sbuf'` 内嵌 `'fdsc'`（`0x66647363`）精确字节级布局（外层原子头为大端 `[u32be size][u32be type]` 标准 FigAtom，内层标量载荷为小端）：
- `'mdia'`（`0x6d646961`，载荷 4B）：`u32le('vide' = 0x76696465)`；
- `'vdim'`（`0x7664696d`，载荷 8B）：`+0: u32le(width)`，`+4: u32le(height)`；
- `'codc'`（`0x636f6463`，载荷 4B）：`u32le(codec_fourcc)`（`'avc1'` / `'hvc1'` / `'hev1'`）；
- `'extn'`（`0x6578746e`）-> `'dict'`（`0x64696374`）-> 若干 `'keyv'`（`0x6b657976`）键值对：
  - 键原子：`'idxk'`（`0x6964786b`，2B `u16le` 索引表下标；`_vtParavirtualizationInitializeIndexedKeys` @ `0x1929b4474` 共 212 项 `sIndexedKeys` 表中外层与内层字典共用查表：下标 `49` = `0x0031` 对应 `SampleDescriptionExtensionAtoms`，`62` = `0x003e` 对应 `FieldCount`，`84` = `0x0054` 对应 `FullRangeVideo`，内层 `105` = `0x0069` 对应 `"avcC"`，`112` = `0x0070` 对应 `"hvcC"`）或 `'strk'`（`0x7374726b`，`bplist00` 字符串键）；
  - 值原子：`'dict'`（嵌套字典）、`'datv'`（`0x64617476`，`bplist00` `CFData`，内含原始 `avcC`/`hvcC` box 字节）、`'bulv'` / `'nmbv'`，以及**复用 `'strk'` FourCC 的 `CFString` 值**（`22H374` 不存在 `'strv'`，`'keyv'` 内首个 `'idxk'`/`'strk'` 为键，后续 `'strk'` 为字符串值）。

当宿主解析到新分辨率后向客端投递 `'Dpba'`（携带新宽高与新 `BytesPerRowAlignment = 128` / `ExtendedPixelsBottom` 的 `,pba` 字典），客端 `'Dpba'` 分支（`0x192ae0278`）调用 `_VTDecoderSessionSetPixelBufferAttributes`（`0x1927b08f4`）原子替换 `[session + 0x38]` 并递增池代数 `[session + 0x4c]`，下一次宿主请求 `'Dbuf'` 时客端即从新建的新尺寸 `CVPixelBufferPool` 分配 `IOSurface`。

---

## 2. 现有代码隐患全量排查清单

通过对 `drivers/PongPower/{ZizhanVpuAbi.h,ZizhanVpuMultiPlan.h,ZizhanVpuService.h,ZizhanVpuService.cpp,ZizhanVtPvProto.h,ZizhanVtParavirt.cpp}` 逐行审计，共定位 **8 处真实隐患**：

| 编号 | 所在模块与位置 | 隐患根因描述 | 触发后果 |
| :---: | :--- | :--- | :--- |
| **`B-1`** | `ZizhanVtPvProto.h:1286` | `'sbuf'` 解析器仅读取 `'stia'` 的 `PTS`，未兜底解析 `'opts'`（`0x6f707473`，`OutputPresentationTimeStamp`），且未提取 `'stia'` `+48..71` 的 `decodeTimeStamp` | 仅携带 `'opts'` 的 `CMSampleBuffer` 会发生 `PTS` 回落为 `0`，无法观测 `PTS != DTS` 重排诊断信息 |
| **`B-2`** | `ZizhanVpuMultiPlan.h:1575` | `DynamicIpsc` 重排队内部 `PORT_RAW` 槽位时未检查槽位是否仍在 `ready_fifo` 待弹出队列中，直接用 `0xA5` 哨兵字节覆盖 `ly->raw[slot]` | 非零拷贝/显示序模式下 `DynamicIpsc` 切换点前尚未被调用方取走的尾帧像素被哨兵字节污染 |
| **`R-1`** | `ZizhanVtParavirt.cpp:719-720` | `openAndConfigureVpuSession` 以首帧 `fd->width x fd->height`（如 `1280x720`）规划会话固定 IOVA 布局 `max_coded_width/height` | 同会话从 `720p` 切向 `1080p` 时新尺寸超出 `ly->max_coded_*`，`DynamicIpsc` 直接以 `ERR_UNSUPPORTED` 失败 |
| **`R-2`** | `ZizhanVtParavirt.cpp:1545-1565` | `'dcan'` 处理函数仅检查目标格式本身是否合法，未校验 `tmpFmt.abi_codec == s->savedFormat.abi_codec` 及 `!s->invalidated` | 跨编码切换（如 `avc1 -> hvc1`）错误返回 `,can = 1` 而非返回 `,can = 0` 让 `VideoToolbox` 重建会话 |
| **`R-3`** | `ZizhanVtPvProto.h:1286-1340` | `zizhan_vtpv_parse_sbuf` 未解析 `'sbuf'` 内嵌的 `'fdsc'` 格式描述原子 | 同会话 `720p -> 1080p` 切换时客端不重发 `'dsta'`，宿主丢失新 `avcC`/`hvcC` 参数集（新 SPS/PPS 未注入码流），固件无法感知新分辨率或解码花屏 |
| **`R-4`** | `ZizhanVpuMultiPlan.h:1740-2100`<br>`ZizhanVpuService.cpp:2158-2260`<br>`ZizhanVtParavirt.cpp:876-920` | ① `DynamicIpsc` 在 `zero_copy_mode == 1` 下无法原地重绑新尺寸 `IOSurface`；② `slot->surfCache[32]` 保留旧 `720p` `MiniIOSurface` 引用且 `nextSurfIova` 单调递增不回收；③ 未向客端发 `'Dfub'` 退旧表面与新 `'Dpba'` 重建池；④ `Bank 0 <-> Bank 1 <-> Bank 0` 多次往返切换未排空 `prev_bank` 的 `release_cmd_ack_count` | 零拷贝模式下动态切分辨率失败或退化拷贝、旧表面泄漏、多次切换耗尽 `384 MiB` 会话 IOVA 子窗口 |
| **`K-1`** | `ZizhanVtParavirt.cpp:950,1741`<br>`ZizhanVpuService.cpp`<br>`ZizhanVpuMultiPlan.h:1985` | `s->stopping` 非原子，且 `clientClose()`（`SIGKILL`）时 worker 线程若正卡在 `zizhan_vpu_multi_decode_frame` 等待硬件中断，需傻等 `2000 ms` 轮询超时才退出 | `SIGKILL` 后句柄回收延迟最高达 `2 s`，拖慢新会话抢占与 `1500 ms` 空闲下电窗口 |
| **`D-1/D-2`** | `ZizhanVpuService.cpp:1612,1655,1910`<br>`ZizhanVtPvProto.h:1928-1945` | ① 缺失 `vpu20_4v.mbn` 时每次刷屏日志，且回滚路径误递增 `gHwPowerOffs++` 打印伪造 `PM_OFF ons=0 offs=1`；② `zizhan_vtpv_status_to_vt_err` 将 `ERR_FW_MISSING` / `ERR_QUARANTINED` / `ERR_BUSY` 映射为 `-12909`/`-12911` 而非 `-12910`（`kVTVideoDecoderUnsupportedDataFormatErr`） | 无固件环境下上层播放器收到硬错误中断播放而非自动回退 Apple 软解，且电源计数失真 |

---

## 3. 内核修复精确设计

### 3.1 B 帧重排、时间戳兼容与 `DoNotOutputFrame` 闭环（修复 `B-1`、`B-2`）

1. **DPB 深度与时间戳侧带环核验**：
   - `ZizhanVpuMultiPlan.h` 采用 `ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS = 20u`（高于 H.264/HEVC 规范最大 DPB 深度 `16`）、`ZIZHAN_VPU_MULTI_MAX_RAW_SLOTS = 12u` 与 `ZIZHAN_VPU_MULTI_PTS_RING_SIZE = 256u`，单会话 `384 MiB`（`0x18000000`）IOVA 子窗口内预留充裕空间（内部 DPB + RAW 约 `205 MiB`，32 个缓存零拷贝 1080p `MiniIOSurface` 约 `96 MiB`，余量 `> 80 MiB`）。
2. **兼容 `'opts'` 与 `decodeTimeStamp`（`B-1`）**：
   - `ZizhanVtPvParsedSbuf` 增加 `has_dts` / `dts_us`（解析 `'stia'` 偏移 `+48..71` 的 `decodeTimeStamp`），并在 `'stia'` 缺失或 `PTS` 无效时解析 `'opts'`（`0x6f707473`，24B LE `CMTime`）作为兜底 `PTS`。
3. **保护 `ready_fifo` 未弹出帧与支持 `kVTDecodeFrame_DoNotOutputFrame`（`B-2`）**：
   - 在 `zizhan_vpu_multi_requeue_raw_slot()` 中增加 `zizhan_vpu_multi_slot_in_ready_fifo()` 守卫，绝不向仍在 `ready_fifo` 等待上层消费的槽位写入哨兵字节或提前重入队；
   - 当帧携带 `ZIZHAN_VTPV_DEC_FLAG_DONT_EMIT`（`kVTDecodeFrame_DoNotOutputFrame = 0x2`）时，硬件照常解码更新 DPB，宿主通过 `'Dfub'` 退回该帧绑定的零拷贝 `,pbu` UUID，并向客端发送 `,uui = NULL`、`,ifd = info_flags | ZIZHAN_VTPV_INFO_FRAME_DROPPED (0x2)`、`,err = 0` 的 `'Demt'`。

### 3.2 动态分辨率切换（`1280x720 ↔ 1920x1080`）统一零拷贝状态机（修复 `R-1..R-4`）

1. **会话固定池按最大支持尺寸 `1920x1088` 规划，运行时按实际尺寸配置（`R-1`）**：
   - `ZizhanVtParavirt` 在 `openAndConfigureVpuSession` 中将 `ZizhanVpuOpenArgs.{width, height}` 设为 `ZIZHAN_VPU_MAX_WIDTH (1920)` 与 `ZIZHAN_VPU_MAX_HEIGHT (1088)`，使内部暂存缓冲与双 Bank DPB 槽位天然覆盖 `<= 1080p` 任意分辨率上切/下切；而 `ZizhanVpuConfigArgs` 仍传入首帧真实 `fd->width x fd->height`。
2. **`'dcan'` 严格同编码校验 + 非递归零堆分配 `'fdsc'` 解析器（`R-2`、`R-3`）**：
   - `'dcan'` 仅在 `s->hasSavedFormat && !s->invalidated && tmpFmt.abi_codec == s->savedFormat.abi_codec` 且尺寸 `64..1920 x 64..1088` 时返回 `,can = 1`，跨编码（`avc1 <-> hvc1`）或超规格 4K 明确返回 `,can = 0`；
   - 在 `zizhan_vtpv_parse_sbuf_ex` 中实现纯非递归、零动态内存分配的 `'fdsc'` 解析器（解析大端 FigAtom 头与小端 `'mdia'`/`'vdim'`/`'codc'`/`'extn'`/`'dict'`/`'keyv'`/`'idxk'`/`'strk'`/`'datv'`/`'bulv'`/`'nmbv'`，与 `zizhan_vtpv_parse_fds` 共享 `zizhan_vtpv_validate_codec_config` 校验器抽取新 `avcC`/`hvcC` 参数集并填充 `sbuf.has_fdsc` + `sbuf.fdsc`），栈帧严格 `< 256 B` 并纳入 2500 次变异模糊测试语料。
3. **零拷贝表面缓存安全淘汰、IOVA 回收与统一 `DynamicIpsc` 重配置状态机（`R-4`）**：
   - **`evictSessionSurfaceCacheLocked(VpuSessionSlot *slot, bool resetNextIova)`**（严格仅在 `PORT_RAW` 已 `SESSION_STOP` 停港后调用，杜绝 VPU DMA 写后解映）：遍历 `slot->surfCache[0..31]`，收集全部有效 IOVA 区间执行 `pong_smmu_unmap_vpu` 批量解映（刷 TLB），逐一调用 `MiniIOSurfaceDrop(e->surf)` 释放内核物理页 pin（若解映异常则转入 quarantine 绝不 Drop），清零缓存并在 `resetNextIova == true` 时将 **`slot->nextSurfIova` 复位至 `align4096(slot->layout.iova_end + ZIZHAN_VPU_SURF_IOVA_GUARD)`**，实现无限次切分辨率 **0 IOVA 泄漏、0 `MiniIOSurface` 泄漏**。
   - **主动式 `'fdsc'` 与被动式带内切换完全收敛至统一硬件 `DynamicIpsc` 状态机**：
     1. 若首帧新分辨率 `'dfrm'` 携带 `sbuf.has_fdsc`，`handleWorkerDfrm` 先调用 `zizhan_vpu_kern_update_nal_params(vpuHandle, &sbuf.fdsc)` 更新 NAL 转换器参数集（置 `sent_params = 0`）并更新 `s->savedFormat`，使该帧进入硬件前自动前置注入新分辨率 VPS/SPS/PPS，由固件在精确码流边界触发 `PORT_SETTINGS_CHANGED`（与无 `'fdsc'` 的带内裸流切换 100% 同构）；
     2. 当固件上报 `PORT_SETTINGS_CHANGED` 且 `ms->zero_copy_mode != 0` 时：若 `ready_fifo` 仍有旧分辨率尾帧，先逐帧弹出并置位 `ZIZHAN_VPU_OUT_FLAG_DRC_PENDING` 供 `ZizhanVtParavirt` 正常发射 `'Demt'`；待旧帧排空后，`zizhan_vpu_multi_prepare_dynamic_zc_reconfig` 执行 `SESSION_STOP(PORT_RAW)`，记录旧槽位并返回 `ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE (2)`；
     3. `ZizhanVpuService` 拦截 `ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE` 立即执行 `evictSessionSurfaceCacheLocked(slot, true)` 并向 `ZizhanVtParavirt` 返回新宽高；
     4. `ZizhanVtParavirt` 经 `'Dfub'` 退还全部客端挂起旧表面 UUID，复位 `s->bounceMode = false`，下发新尺寸 `'Dpba'` 触发客端重建 `CVPixelBufferPool`，调用 `replenishZeroCopySurfaces` 预拉取新尺寸 `IOSurface`，再以 `bitstreamBytes = 0` 重入 `zizhan_vpu_kern_decode_bitstream` 完成 `zizhan_vpu_multi_setup_output`（有界排空 `prev_bank` 的 `release_cmd_ack_count >= 4`，确保 `Bank 0 <-> Bank 1 <-> Bank 0` 任意往返切换无竞态）、`START(PORT_RAW)` 与 `RESUME(PORT_BITSTREAM)`，当场产出新分辨率首帧，全程保持 100% 零拷贝！

### 3.3 中途 `SIGKILL` 异常强杀恢复设计（修复 `K-1`）

1. **严格无死锁四层锁序**：
   - `ZizhanVtParavirtUserClient::fClientLock` -> `VtKernelSession::lock` / `gVpuLock` -> `pong_smmu_lease_lock` -> `gIrqLock`（叶子互斥锁，内部绝不反向拿上层锁）。
   - `clientClose()` 在 `fClientLock` 下摘除会话引用后**释放 `fClientLock`** 再调用 `invalidateSessionResources(s)`，避免与 worker 线程发生锁反转。
2. **`<1 ms` 极速中断硬件等待且保持优雅停港序列**：
   - 在 `VtKernelSession` 维护无锁原子标志 `stoppingFlag`（`__atomic_store_n(&s->stoppingFlag, 1u, __ATOMIC_RELEASE)`）；
   - 在 `ZizhanVpuService` 为会话槽提供 `zizhan_vpu_kern_set_owner_abort`（仅挂载到 `decode_bitstream` 与 `drain_step` 的 `ZizhanVpuMultiIo::owner_aborted`，**绝不挂载到 `closeSlotLocked`**，从而保证关闭路径仍能完整跑完 HFI 停港命令）与 `zizhan_vpu_kern_wake_waiters()`（在 `gIrqLock` 下递增 `gIrqCount` 并广播 `thread_wakeup(&gIrqCount)`）。
   - 当子进程收到 `SIGKILL` 进入 `clientClose()` 时，`invalidateSessionResources` 置 `stoppingFlag = 1` 并调用 `zizhan_vpu_kern_wake_waiters()`：正在 `waitForIrqOrPoll` 睡眠等待固件中断的 worker 线程在 `<1 ms` 内醒来并返回 `ZIZHAN_VPU_STATUS_ERR_ABORTED (-114)`，随即由 `closeSlotLocked` 完整执行 `STOP(PORT_RAW) -> STOP(PORT_BITSTREAM) -> SESSION_CLOSE -> SMMU unmap -> MiniIOSurfaceDrop` 并挂载 `1500 ms` 空闲下电定时器。

### 3.4 缺失固件优雅降级与默认开启（Default-ON）准入评估（修复 `D-1`、`D-2`）

1. **缺失固件零副作用快速降级（`D-1`、`D-2`）**：
   - 在 `powerOnHardwareLocked` 开头先检查 `FwSource::openAny()` 是否能定位有效 `vpu20_4v.mbn`；若文件不存在，使用静态布尔标志限频打印单条 `ZizhanVpuService: SKIP fw-missing (falling back to software)`，**不触碰 GCC/GDSCR/SMMU/PAS 硬件，不递增 `gHwPowerOffs`，不打印伪造的 `PM_OFF`**，直接返回 `ZIZHAN_VPU_STATUS_ERR_FW_MISSING (-102)`；
   - 在 `powerOffHardwareLocked` 中仅当 `hw->hfiInitialized` 为真（即硬件真正上过电）时才递增 `gHwPowerOffs` 并记录 `PM_OFF`；
   - 在 `zizhan_vtpv_status_to_vt_err` 中将 `ERR_FW_MISSING (-102)`、`ERR_QUARANTINED (-110)` 与 `ERR_BUSY (-109)` 统一映射为 `ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT (-12910)`：当 `dsta` 返回 `-12910` 时，`22H374` `_VTSelectAndCreateVideoDecoderInstanceInternal` 自动尝试注册表下一优先级解码器（Apple 原生 `H264SW.videocodec` / `VCPHEVC.videocodec`），用户态 App 与 Safari 收到 `OSStatus = 0` 无感软解播放！

2. **默认开启（Default-ON）四维准入评估表**：

| 准入维度 | 核查结果 | 证据与门禁行为 |
| :--- | :---: | :--- |
| **1. 无 `/pong/firmware/vpu20_4v.mbn` 优雅降级** | **PASS（主机实证）** | `dsta` 返回 `-12910` 自动切 Apple 软解，`OSStatus=0`；`hw_pm_state == PM_OFF`、`ons=0`、`offs=0`、冷态 `0 mW`，单次 `SKIP` 日志无刷屏 |
| **2. 开机空载功耗与深睡基线** | **PASS（真机已实证）** | `decs`/`+dec`/`dsup` 纯内存静态表响应，开机不播视频 0 寄存器访问、0 固件加载；停播 `1500 ms` 自动两阶段 `PAS_SHUTDOWN` 回 `<1 W` 深睡（`VPU-03/04` 实测 `938..952 mW`） |
| **3. boot-args 与 CLI 工具冲突排查** | **PASS（无冲突）** | `vpu-bench18` 仅在显式指定 `zizhan_vpu_bench=1` 时运行，且当 `zizhan_vpu_vt=1` 激活时 `vt-bench18` 独占验收路径；未来改为默认 ON 时只需支持 `zizhan_vpu_service=0` / `zizhan_vpu_vt=0` 显式回退开关（与 `ZizhanSleep` 等驱动惯例一致） |
| **4. 真实流媒体三大刚需闭环（B 帧 + 动态切分辨率 + `SIGKILL`）** | **`HOST_VERIFIED`（待真机验收）** | 本分支完成全部内核修复与 `vt_bench18` Stage 9..11 压测；按项目门禁规范，硬件特性晋升默认 ON 前须完成一次受控真机跑通 Stage 1..11 |

> **默认开启最终结论**：完成本分支修复后，`ZizhanVpuService` + `ZizhanVtParavirt` 在架构安全性、无固件软解回退、空载零功耗与异常恢复上**已全部满足默认开启（Default-ON）准入条件**。初始实现分支严格保持 `zizhan_vpu_service=0`、`zizhan_vpu_vt=0` 默认 OFF 门控不变；在 `vpu05-bframe-dynres-r4-1202` 与 `gateb6-combined-1202` 跑通 `vt-bench18` Stages 1..11 达成 `DEVICE_VERIFIED` 并合入 `main`（`2d7be2d0`）后，后续分支 `wip/2026-12-02-defaulton-vpu05-tier1` 已将 `zizhan_vpu_service` 与 `zizhan_vpu_vt` 切换为默认 `1`（保留 `=0` 零开销紧急回退开关，并在 `zizhan_vpu_probe != 0` 且未显式传 `zizhan_vpu_service=1` 时自动避让关闭）。

---

## 4. `vt_bench18` Stage 9..11 与主机回归验证矩阵

在保留既有 Stage 1..8 及 256 MB Jetsam 内存水位三保险的基础上，新增三大真实场景压测阶段（总耗时控制在 `<= 15 s`，远低于 `40 s` 上限）：

1. **Stage 9 — `BFRAME_DONE`**：使用 `libx264`（Main/High Profile，`bf=2`）与 `libx265`（Main Profile，`bframes=2`）生成的 12 帧逐帧异色测试流（经 macOS 原生 `CoreMedia` + `VideoToolbox` 软解交叉验证 `PTS != DTS`、`OSStatus=0`、像素精确一致），硬解校验 0 回调错误、12 个 `PTS` 集合完整不丢不重、回调乱序对数 `h264_reordered >= 4` 且 `hevc_reordered >= 4`、`hw_accel=1`、每帧像素 `tl/mid/br` 零误差，并分别在 H.264 与 HEVC 上执行 6 帧 `kVTDecodeFrame_DoNotOutputFrame` 预热轮次验证精确标记 `(infoFlags & kVTDecodeInfo_FrameDropped) != 0` 不污染输出计数，四轮合计精确命中 `zc_delta == 36`（`12 + 12 + 6 + 6`）。
2. **Stage 10 — `DYNRES_DONE`**：在**同一个 `VTDecompressionSession`** 上直接通过 `VTDecompressionSessionDecodeFrame` 连续无缝硬解 `1280x720`（6 帧）-> `1920x1080`（8 帧）-> `1280x720`（6 帧）（覆盖 H.264 与 HEVC 共 40 帧，并验证跨编码样本精准返回 `-12916` `kVTFormatDescriptionChangeNotSupportedErr`），校验 0 错误、`zc_delta == 40`（全程维持 100% 零拷贝）、两档分辨率采样点像素零误差、`smmu_quarantined == 0`。
3. **Stage 11 — `SIGKILL_RECOVERY_DONE`**：`fork()` 子进程（独立提升 Jetsam 水位至 256 MB）打开硬解会话并在循环解码中途通过管道通知父进程；父进程立即发送 `kill(pid, SIGKILL)` 并 `waitpid` 确认信号终止，核验 `smmu_quarantined == 0`，等待 `2100 ms` 核验准确回落 `PM_OFF`（`pas_x0=0`、无 SMMU 故障、`autosuspend_offs` 递增），紧接着在父进程再跑一轮 1080p 硬解确认 100% 满血恢复。

---

## 5. Gate A Round 1 独立审查闭环记录（基于 `f11d62e307771542b65a866c56ae3b86406b0fca`）

针对 `f11d62e3` 的 `2 P0 + 4 P1 + 3 P2` 共 9 项审查发现已全量闭环并补齐确定性主机单测：

1. **`P0-1`（`closeSlotLocked` 休眠过早中断与 `QUARANTINE_SESSION` 先解映后 DMA 风险）**：
   - `closeSlotLocked` 严禁挂载 `sleepInProgressUserCb`（否则 `zizhan_sleep_in_progress() != 0` 时第 0 次轮询即短路 `STOP/CLOSE`，而同伴活跃会话使 VPU 尚未 `PAS_SHUTDOWN`）；改为通过 `zizhan_vpu_close_select_io_policy` 仅在 `gSleepPreemptDeadlineMs != 0` 时挂载 `sleepPreemptExpiredCb`（`300 ms` 预算），普通关闭在 `sleep_in_progress` 下仅收紧 `cmd_poll_limit = 50u`；
   - 当 `zizhan_vpu_multi_close` 返回 `ZIZHAN_VPU_STATUS_ERR_QUARANTINED` 且硬件尚未 `PAS_SHUTDOWN`（如另一活跃会话仍在运行）时，`zizhan_vpu_close_may_unmap_slot_smmu` 阻止提前解映该槽位 `inputRing`/`decodeBuf`/`surfCache` 的 SMMU IOVA，推迟至硬件真正执行 `PAS_SHUTDOWN(9)` 后再统一解映并释放物理页，彻底消除活跃 VPU DMA 写后解映窗口；
   - `zizhan_vpu_sleep_preempt()` 入口在获取 `gVpuLock` 前先调用 `zizhan_vpu_kern_wake_waiters()` 唤醒正在等待中断的工作线程，消除休眠抢占锁竞争等待。
2. **`P0-2`（`WillSleep` 跨分辨率重开及 `FirstIpsc` 前 `'fdsc'` 切换的 `'Dpba'` 同步）**：
   - `VtKernelSession` 独立追踪最后一次向客端通告的 `dpbaWidth` / `dpbaHeight`，并在 `ZizhanVpuService` 导出 `zizhan_vpu_kern_is_output_started`（同时在 `output_started == 0 && ipsc_received == 0` 时由 `zizhan_vpu_kern_update_nal_params` 同步更新 `hfi.{src_*, dst_*, crop_*}`）；
   - `handleWorkerDfrm` 在调用 `replenishZeroCopySurfaces(s)` 之前检查：若会话处于 `output_started == 0`（含 `WillSleep` 唤醒重开或首帧 `FirstIpsc` 前收到新 `'fdsc'`）且 `fdscResChanged` 或 `savedFormat.{width,height} != dpba{Width,Height}`，立即经 `'Dfub'` 退还全部挂起旧表面、更新 `s->width/height` 与 `dpbaWidth/dpbaHeight`、发送新尺寸 `'Dpba'` 并清零 `fdscResChanged`，确保首帧即拉取新尺寸 `IOSurface` 走 100% 零拷贝。
3. **`P1-1`（`PORT_BITSTREAM` `HFI_PROP_NO_OUTPUT`/损毁丢帧隔离、`DECODE_ORDER` 零超时与 `frameMeta[64]` 满环安全驱逐）**：
   - `zizhan_vpu_multi_parse_msg` Pass 2 按 `pkt_port` 严格隔离 `PORT_BITSTREAM` 与 `PORT_RAW` 的 `NO_OUTPUT`/损毁/溢出标志；当 `HFI_BUFFER_BITSTREAM` 带回 `NO_OUTPUT`/损毁/溢出（或非 `LAST` 空 `HFI_BUFFER_RAW` 损毁）时递增 `ms->frames_dropped` 并从 `pts_ring` 弹出对应 `tag`，`DECODE_ORDER` 立即退出轮询置位 `ZIZHAN_VPU_OUT_FLAG_DROPPED` 由 `handleWorkerDfrm` 补发 `Demt(FRAME_DROPPED, 0)`；
   - `frameMeta[64]` 满载时通过 `zizhan_vtpv_frame_meta_record_ex` 安全驱逐最老表项并补发 `Demt(FRAME_DROPPED, 0)`（及同步 `dfrm` 回复），杜绝客端 `[duct + 0x30]` 泄漏与 `WaitForAsynchronousFrames` 永久挂起。
4. **`P1-2`（`CMTimeFlags` 位掩码修正）**：`zizhan_vtpv_parse_cmtime_le` 改为 `((fl & 0x1du) == 1u && scale > 0)`，兼容 `kCMTimeFlags_HasBeenRounded (0x2)`（即 `fl == 0x3`）同时拒绝 `PositiveInfinity`/`NegativeInfinity`/`Indefinite`。
5. **`P1-3`（动态切分辨率表面淘汰隔离统一）**：`ZizhanVpuUserClient::handleDecodeFrame`/`handleFlush` 与 `zizhan_vpu_kern_decode_bitstream`/`zizhan_vpu_kern_drain_step` 统一检查 `evictSessionSurfaceCacheLocked(slot, true)` 返回值，发生 SMMU 隔离时立即返回 `ZIZHAN_VPU_STATUS_ERR_QUARANTINED`。
6. **`P1-4`（`owner_aborted` 覆盖 `configure`/`setup_output` 及全部 `wait_flag` 失败分支）**：补齐 `setup_output` 中 `subscribe_raw_ack_count < 2` 循环的 `owner_aborted`/`sleep_aborted` 快速中断，所有 `wait_flag` 失败统一经 `zizhan_vpu_multi_wait_fail_status` 返回精确状态码（`ERR_ABORTED` / `ERR_SLEEPING` / `ERR_TIMEOUT`），并在 `zizhan_vpu_kern_configure` 绑定 `slot->ownerAbortFn`。
7. **`P2-1..P2-3`（`drain_step`/`flush` 处理 `dynamic_ipsc_pending`、Stage 9 双编码预热与精确计数、`'fdsc'` 扩展字典键过滤与 6 MiB `mappedRanges` 延后分配）**：`drain_step`/`flush` 在尾帧排空后处理挂起的 `dynamic_ipsc_pending`；`zizhan_vtpv_parse_fdsc_atom` 仅扫描 `idxk == 49` 或 `"SampleDescriptionExtensionAtoms"` 子字典；`powerOnHardwareLocked` 在固件打开与 ELF 校验通过后才分配并清零 `196608 * 32 B`（6 MiB）`mappedRanges`。

---

## 6. 首轮真机 `vpu05-bframe-dynres-1202` `'fdsc'` 线协议校准闭环（基于 `df9d42c8f4bbc55a788388e9a0d47f5b1e9f3695`）

首轮真机无人值守实测 `vpu05-bframe-dynres-1202` 验证深睡（`asleep_ms = 222,884 ms`、`cpu_off_fail = 0`）与 `zizhan-klog-doctor.py` 8/8 红线全绿，同时精准捕获 `ZizhanVtPvProto.h` 对真实 `22H374` `'sbuf'` 内嵌 `'fdsc'` 的 3 处线协议细节偏差（导致 Stage 1 第 0 帧返回 `-12909`），已一次性增量修复：

1. **主根因（`zizhan_vtpv_scan_sdea_dict()`）**：`22H374` 在序列化内层 `SampleDescriptionExtensionAtoms`（`'idxk' = 49`）子字典时同样查询 212 项 `sIndexedKeys` 索引表，将 `"avcC"` 编码为 `'idxk' = 105 (0x0069)`、`"hvcC"` 编码为 `'idxk' = 112 (0x0070)`；新增 `ZIZHAN_VTPV_ATOM_IDXK`（`clen == 2u`，`u16le`）匹配 `105u`/`112u` 并保留 `'strk'` 兼容。
2. **次根因 A（`zizhan_vtpv_parse_fdsc_atom()`）**：外层 `'extn'` 字典的 `FullRangeVideo` 同样采用 `'idxk' = 84 (0x0054)` 编码；补充 `(has_idxk && idxk_val == 84u)` 匹配。
3. **次根因 B（两处 `'keyv'` 子循环 `has_key` 门控与 `CFString` / `CFNumber` 兼容）**：`22H374` 中 `CFString` **值**（如 `FormatName = "AVC Coding"`、`YCbCrMatrix` 等）同样复用 `'strk'` FourCC（不存在 `'strv'`）；在内外两层 `'keyv'` 循环引入 `has_key` 门控，仅将首个 `'idxk'`/`'strk'` 作为键解析（同时兼容结构合法的 UTF-16BE `0x60` `bplist00` 键与 IEEE-754 浮点 `0x20` `'nmbv'` 扩展项），后续作为 `CFString` 值出现的 `'strk'` 安全跳过，绝不覆写 `kstr` 或在未知键/UTF-16 字符串值上误报 `-12909`。

---

## 7. 第 2 轮真机 `vpu05-bframe-dynres-r2-1202` Stage 1 `idx=0` / `idx=6` `-12911` 固件根因定位与闭环（基于 `006039edd32c56c0550ed5617413cb55ad8112e0`）

第 2 轮零写入真机实测 `vpu05-bframe-dynres-r2-1202`（`logs/vpu05-bframe-dynres-r2-1202.txt`）安全回 Android（`WAIT_ANDROID: PASS`、`asleep_ms = 223,373 ms`、`cpu_off_fail = 0`、`PM_OFF pas_x0=0 fsr=0x400 q=0`），**100% 消除了 `-12909`**，并在 `PM_ACTIVE` 后约 `338 ms` 暴露出 Stage 1 H.264 混合同步/异步 16 帧轮次中仅 `idx=0` 与 `idx=6` 返回 `-12911`（`cb=14/16 fails=2`、`PM_OFF auto=0`）。逆向核对 `vpu20_4v.mbn` Xtensa 机器码与 `22H374` `VideoToolbox` 反汇编后，完整定位并闭环两处固件契约根因：

1. **主根因 #1 — `idx=0` 返回 `-12911`（`~338 ms` = `~88 ms` 180 MiB `decodeBuf` 分配映射 + `250 ms` 轮询超时）**：
   - `ZizhanVpuMultiPlan.h` 的 `zizhan_vpu_multi_setup_output()` 在发送 `HFI_CMD_RESUME(PORT_BITSTREAM)` **之前**阻塞轮询 `st->release_cmd_ack_count < 4u`（`250 × 1 ms = 250 ms`）；
   - 核对 `vpu20_4v.mbn` Xtensa 代码（`vDec_QBuf` @ `0x036a01`: `'Release buffer %x addr %x received, actual releasing is delayed'` -> `vDec_Resume_c2` @ `0x035c07`: `'Releasing delay internal buffer %x addr %x'`）：当 `PORT_BITSTREAM` 处于 `FirstIpsc` / `DynamicIpsc` 暂停态时，Iris2 对 `RELEASE` 内部缓冲区（`BIN/COMV/NON_COMV/LINE`）仅标记延迟释放而**不回发 `HFI_CMD_BUFFER (0x01000009)` ACK**，直到收到 `HFI_CMD_RESUME(PORT_BITSTREAM)` 时才在 `vDec_Resume_c2` 内先解绑 `prev_bank` 再挂载 `next_bank`（双 Bank IOVA 物理隔离无重叠）；
   - 因此在 `HFI_CMD_RESUME` 前死等 4 个 release ACK 必然在 `idx=0` 触发 `ZIZHAN_VPU_STATUS_ERR_TIMEOUT (-111) -> -12911`（且同样会阻塞 Stage 10 `DynamicIpsc`）。修复：恢复与 `main`（`c9553c23`）及 `ZizhanVpuDecodePlan.h` 一致的单次非阻塞轮询后立即发送 `HFI_CMD_RESUME`。
2. **主根因 #2 — `idx=6` 零耗时返回 `-12911` + `PM_OFF auto=0`（以及 Stage 9 B 帧乱序回收零拷贝安全）**：
   - `idx=0` 超时返回时 `Au0`（`tag=1`）仍留在暂停的 `PORT_BITSTREAM` 队列且 `st->bank_queued[0]` 已被清零；`idx=1`（`Au1`，`tag=2`）再次进入 `setup_output` 时跳过等待并发出 `HFI_CMD_RESUME`，固件连续解出 `Au0` 与 `Au1`，使 `ready_fifo` 留存 1 帧错位缓存并令 **`>= 2` 个 `PORT_RAW` 槽位同时空闲**；
   - 核对 `vpu20_4v.mbn`（`dx_h264Dec_SetBuffers` @ `0x044a04`: `'DYN_DPB:Updated/Attached buffer at Index %d'` 与 `vbuffer.c` `VBUF_AttachBuf` @ `0x0d6d44`: `'VBUF_TRACK: attach buffer duplicated:%x id:%x ref:%x'` -> `'BUFFER port %d type %d error %x'` @ `0x026984`）：Iris2 在 `DYN_DPB[b.index]` 与 `VBUF_TRACK` 中按 `IOVA` 追踪零拷贝输出表面；旧 `zizhan_vpu_multi_bind_zc_slot()` 贪心选取最小空闲 `raw_slot`，导致 `idx=5` 尾部将 `CVPixelBufferPool` 回收的 `S3` 绑到 `b.index = 1`（而 `DYN_DPB[3]` 仍登记着 `IOVA(S3)`），固件当场回发 `HFI_CMD_BUFFER(FW_FLAGS_SESSION_ERROR)`。`idx=6` 送入 `Au6`（保持 DPB 连续，故 `idx=7..15` 像素全过）后 `0 ms` 读到该 `SESSION_ERROR -> ZIZHAN_VPU_STATUS_ERR_HFI_SESSION (-110) -> -12911`；`idx=15` 尾部的表面补齐同样留下一个重复 IOVA 的 `SESSION_ERROR`，被 `dinv` 关闭会话时 `zizhan_vpu_multi_close` `0 ms` 消费而走 `ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW`（`PM_OFF auto=0`）；
   - 修复：将零拷贝槽位上限扩至 `ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS = 32u` 并引入 `ms->raw_slot_registered_iova[32]`，在整个 `PORT_RAW` 周期内将每个 `surf_iova` 与稳定的 `HFI_BUFFER_RAW` `b.index` **1:1 固定绑定**（仅在 `STOP(PORT_RAW)`、`FLUSH_RESET`、`prepare_dynamic_zc_reconfig` 时清空，并拒绝重复绑定仍在飞表面 `ZIZHAN_VPU_STATUS_ERR_BUSY`），同时消除 Stage 9 B 帧显示重排乱序归还表面时的同类隐患。
3. **防御性收口与低噪故障诊断日志**：
   - `zizhan_vtpv_emit_decoded_output()` 当 `zizhan_vtpv_frame_meta_pop()` 未命中（孤儿解码输出帧）时直接经 `'Dfub'` 归还零拷贝表面，绝不伪造 `guest_frame_ref` 发出悬空 `'Demt'`；`DECODE_ORDER` 增设 `zizhan_vpu_pts_has_tag()` 防止仍在 `pts_ring` 中的在飞 `cur_hw_tag` 被误判 `DROPPED`；`returnAbortedZeroCopySurfaces()` 改为循环排空；
   - 在 `ZizhanVtParavirt.cpp`（`dfrm FAIL`）与 `ZizhanVpuService.cpp`（`decode FAIL` / `close FAULT`）补齐每会话限流 1 次、仅失败分支触发的 `<190 B` `IOLog` 精准原因码日志，正常解码路径零额外日志。

---

## 8. 第 3 轮真机 `vpu05-bframe-dynres-r3-1202` `WRAPPER_INTR_STATUS` 非 `A2HWD` 位误报 `0x05000001` 修复（基于 `a0983957dad4985d6014dee6d1194a99cfafc214`）

第 3 轮零写入真机实测 `vpu05-bframe-dynres-r3-1202`（`logs/vpu05-bframe-dynres-r3-1202.txt`）**100% 消除了 Stage 1 `-12911`**，跑通 **Stages 1..8 全绿**（1080p H.264 `185.7 fps`、HEVC `205.4 fps`）与 **Stage 9 第 1 子轮 H.264 720p B 帧重排 12/12 全绿**，深睡 `asleep_ms = 224,846 ms` 且 8/8 红线全绿；仅在 Stage 9 第 2 子轮 HEVC 720p B 帧 `sess=9 fid=2` 命中 1 次 `hfi=0x5000001 pkt=0x1000009 out=1 sfr="Init SFR msg, NOT an error "`（同轮 `fid=3..12` 共 11 帧零误差通过）：

1. **精确根因**：`ZizhanVpuMultiPlan.h`（`zizhan_vpu_multi_poll`）与 `ZizhanVpuService.cpp`（`vpuSpiIrq` 及 Step 8 `SYS_INIT` 轮询）使用 `(intr & ~ZIZHAN_VPU_WRAPPER_INTR_A2H) != 0u` 判定看门狗硬故障，将 HEVC 硬件管线在帧间/切片完成时正常置位的非 `A2H`/`A2HWD` 子模块状态位误判为 `0x05000001`（`ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT`）；而 `ZizhanVpuDecodePlan.h` 与上游 `IrisVpu.c`（`qcom_iris_vpu_watchdog`）仅判定 **`BIT(3)`（`ZIZHAN_VPU_WRAPPER_INTR_A2HWD`）**。
2. **闭环修复**：
   - 在 `ZizhanVpuPlan.h` 定义 `ZIZHAN_VPU_WRAPPER_INTR_HOST_UNMASK = A2H | A2HWD`（`0xCu`）与 `ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK = ~0xCu`（`0xfffffff3u`），`zizhan_vpu_vidc_preset_and_boot()` 初始化 `WRAPPER_INTR_MASK` 时显式写入 `0xfffffff3u`，确保 GIC `INTID 206` 仅放行 `BIT(2)`（`A2H`）与 `BIT(3)`（`A2HWD`），屏蔽全部 `~0xCu` 子模块杂位；
   - 在 `ZizhanVpuMultiPlan.h` 抽离统一内联助手 `zizhan_vpu_handle_wrapper_intr()` 供 `vpuSpiIrq`、Step 8 `SYS_INIT` 与 `zizhan_vpu_multi_poll()` 共用：仅当 `BIT(2)`（`A2H`）置位时写 `CPU_CS_A2HSOFTINTCLR = 1u` 清除对应软中断；**仅当 `BIT(3)`（`A2HWD`）置位时**才判定看门狗硬故障 `0x05000001` 并在 `WRAPPER_INTR_MASK` 屏蔽 `BIT(3)` 防中断风暴，对 `BIT(0)`/`BIT(1)`/`BIT(4)`/`BIT(8)`/`BIT(30)` 等非 `A2HWD` 状态位绝不误报 `SYS_ERROR`。
