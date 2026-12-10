# DU-122：无硬件 VPU 编码前提下相机纯软件录像（`AVAssetWriter` Passthrough MJPEG）可行性评估与原型设计

- 日期：2026-12-11
- 状态：`HOST_VERIFIED`（原型编译实跑通过，已集成入 `ZizhanCompatSuite.m` `zizhancompat://record` 第 3 级回退，待下轮实机解封 `DU-35`）
- 关联项：`DU-30`（`PARKED`）、`DU-35`（原 `PARKED`）、`DU-122`、`VPU-05`（零回归保护）

---

## 一、背景与硬件边界定界（`DU-30` 终判结论）

经过 Carbon 第 2 轮与三轮有界实机实证（`carbon-r2-du30-v13`、`carbon-r2-du30-v13b`、`carbon-r2-du30-sid2182`）：
1. SM8475 `APPS_SMMU` 仅向非安全世界（NS）预授权 Venus 解码 StreamID（`0x2180` / `0x2187`）；
2. 在 NS 侧向 `SMR[]` 写入任何额外编码 StreamID——无论是 TZ 保护的 `0x2184`（`secure_non_pixel_cb`）还是非安全编码 `0x2182`（`VenusVencCCECopy`）——SM8475 Gunyah/QHEE EL2 均在 `opSmmuMapQueues` `str w15, [SMR[sl]]` 立即注入 `Unhandled implementation specific error`（SError）；
3. 跳过额外 SID 写入（`zizhan_vpu_enc_extra_sids=0`）时，Iris2 编码首帧 DMA（`E5_queue_raw_ring`）仍因缺失编码专用 SID 映射触发硬件暖复位。

**结论**：`DU-30` 硬件 H.264 编码在无 TZ/SCM 授权下严格停放，且默认 `zizhan_vpu_enc_extra_sids=0` 严格保证 **`VPU-05` 1080p H.264/HEVC 零拷贝硬解零回归**。

---

## 二、`DU-35` 既往失败根因分析（为何 `AVAssetWriter` H.264/JPEG 均报 `Cannot Encode`）

在 Batch 6 实机跑 `zizhancompat://record` 时，`AVAssetWriterInput` 使用 `outputSettings` 分别请求：
- `AVVideoCodecTypeH264`（`.mp4`）
- `AVVideoCodecTypeJPEG`（`.mov`）

两者均返回 `err=Cannot Encode`（`AVErrorUnknown` / `VTCompressionSession` 创建失败）。原因是：**只要给 `AVAssetWriterInput` 传入非 `nil` 的 `outputSettings`，iOS `AVFoundation/MediaToolbox` 就会委托 `VideoToolbox` / `mediaserverd` 寻找平台硬件视频/JPEG 编码器驱动（`VTEncoder` / `AppleJPEGDriver`）**，而在本移植的 22H374 用户态中两者均无硬件后端。

---

## 三、破局方案：`ImageIO` 软件 JPEG + `AVAssetWriter` Passthrough（`outputSettings = nil`）

iOS `AVAssetWriterInput` 支持 **passthrough（透传封包）模式**：
- 当 `outputSettings == nil` 且提供 `sourceFormatHint`（由 `CMVideoFormatDescriptionCreate(kCFAllocatorDefault, kCMVideoCodecType_JPEG, W, H, NULL, &fmt)` 创建）时，`AVAssetWriter` **仅执行纯软件 QuickTime `.mov` 容器封装（`moov`/`mdat`/`stbl`），完全不调用 `VTCompressionSession` 或任何硬件编码驱动**。
- 每一帧相机 BGRA/YUV 像素缓冲区在应用进程内通过 Apple 原生 **`ImageIO`（`CGImageDestinationCreateWithData(..., "public.jpeg", ...)`）** 完成纯软件 JPEG 编码（`DU-50` 实机已验证 22H374 `ImageIO` JPEG 编解码 100% 可用），再封装为 `CMBlockBuffer` + `CMSampleBufferCreateReady` 喂给 `AVAssetWriterInput`。

### 架构数据流

```
Camera BGRA Frame (960x720 / 1280x720)
  -> ImageIO CGImageDestination ("public.jpeg", quality=0.75) [纯 CPU，DU-50 实机已验]
  -> CMBlockBuffer + CMSampleBuffer (kCMVideoCodecType_JPEG, 15..30 fps)
  -> AVAssetWriterInput(outputSettings: nil, sourceFormatHint: jfmt) [纯容器 mux，0 VTEncoder]
  -> QuickTime .mov (MJPEG)
  -> PHAssetChangeRequest creationRequestForAssetFromVideoAtFileURL: -> 原生 Photos.app 可播
```

---

## 四、主机原型实测基准（macOS ARM64）

使用独立无外置依赖测试程序对 30 帧 `960x720`（2.00 秒 @ 15 fps，质量 `0.75`）执行完整编码 + 封装 + `AVAssetImageGenerator` 回读解码验证：

| 指标 | 实测结果 |
| --- | --- |
| 编码 + 封包总耗时（30 帧 960×720） | **`80.8 ms`**（等效 **`371.5 fps`**，单帧 ~2.7 ms） |
| 产出文件大小 | `1,553,545 B`（约 `776 KB/s` @ 15 fps，画质 `0.75`） |
| `AVAssetWriter` 状态 | `AVAssetWriterStatusCompleted (2)`，写入 `30/30` 帧 |
| `AVURLAsset` 回读校验 | `tracks=1`（Video），`duration=2.00 s` |
| `AVAssetImageGenerator` 首帧解码校验 | `960x720` `PASS` |
| 硬件 VPU / `VTCompressionSession` 依赖 | **0**（100% 不触碰 `ZizhanVpuService`，`VPU-05` 零影响） |

---

## 五、性能预算、相册兼容与下一步实机验证

1. **手机端 CPU 预算（SM8475 Cortex-X2 + 3×A710）**：在 `960x720 @ 15 fps`（单帧间隔 `66.7 ms`）或 `1280x720 @ 24 fps`（单帧间隔 `41.7 ms`）下，ARM64 NEON 加速的 `ImageIO` JPEG 软件编码预计单帧耗时 `4–10 ms`，远低于实时帧预算，且与 Metal Compute SoftISP v2（GPU 承担去马赛克/降噪）天然互补不争抢核心。
2. **文件体积控制**：`quality=0.70–0.75` 下 720p@15fps 约 `0.8–1.5 MB/s`（1 分钟约 `50–90 MB`），在 `48 GiB` Data 卷上完全可用于日常短视频录制。
3. **代码集成与实机验证路径**：
   - 已作为第 3 级回退（`sw-mjpeg-passthrough`）写入 `userland/installer/ZizhanCompatSuite.m` 的 `zizhancompat://record` 路由，并 0 警告编译打包新版 `ZizhanCompatSuite-16k.ipa`；
   - 下一轮静音实机验证 `ZIZHAN_COMPAT_VIDEO: ok=1 codec=sw-mjpeg-passthrough frames=30 tracks=1 dur=2.00 photos_ok=1` 通过后，即可解封 `DU-35` 并进一步评估接入 `userland/zizhan-stock-camera18.h` 原版相机录像按钮（带音频 PCM 轨合并为下一步扩展）。
