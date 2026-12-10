# 零 VPU `sw-mjpeg-passthrough` 双轨录像（视频 + PCM/AAC 音轨）可行性与同步评估（`DU-142`）

- **日期**：2026-12-11
- **关联任务**：`DU-122`（单轨零 VPU 软件录像原型）、`DU-35`（相机录像闭环）、`DU-141`（原版 `Camera.app` 录像模式）
- **一句话结论**：在 `AVAssetWriter` QuickTime `.mov` 容器中同时挂载 **`kCMVideoCodecType_JPEG` passthrough 视频轨（`outputSettings: nil`）** 与 **48 kHz 16-bit 单声道 Linear PCM passthrough 音轨（`outputSettings: nil`）或 64 kbps AAC 音轨** 均在主机端一次编译实跑通过，实测 **343.3–452.9 fps**、双轨时长精确对齐 **`vdur=2.0000s / adur=2.0000s`（`av_drift_ms = 0.00 ms`）** 且完全绕过受 SM8475 EL2/SMMU 限制的 `VTCompressionSession` 硬件编码器。

---

## 1. 背景与约束

- `DU-30` 已硬件定界 SM8475 EL2 禁止非安全态向 Venus 编码 `SMR[]` 写入额外 SID（`0x2184`/`0x2182` 均触发 SError），默认 `VPU-05` 硬件解码不受影响。
- `DU-122` 已验证 `ImageIO CGImageDestination("public.jpeg") + CMVideoFormatDescriptionCreate(kCMVideoCodecType_JPEG) + AVAssetWriterInput(outputSettings: nil)` 单视频轨方案完全绕过 `VTCompressionSession` / `AppleJPEGDriver`，并在 `ZizhanCompatSuite.m` 落地为第 3 级录像回退 `sw-mjpeg-passthrough`。
- `DU-142` 进一步评估在保持「零硬件编码依赖 + 100% 无人静音安全」前提下，为 `.mov` 合并音频轨（Linear PCM passthrough 与 AAC 64 kbps）的格式兼容性、吞吐开销与音画同步误差。

---

## 2. 主机原型实测数据

原型程序在 macOS AVFoundation/CoreMedia/ImageIO 下使用 `-Wall -Wextra -Werror` 编译，构造 30 帧 `960×720 @ 15 fps`（`2.0000 s`）RGB 渐变测试图 + 同步 30 块 `48 kHz 16-bit mono` PCM（每帧 `3,200` 采样点，440 Hz 正弦波），写盘为 `AVFileTypeQuickTimeMovie` 后用 `AVURLAsset(AVURLAssetPreferPreciseDurationAndTimingKey: YES)` 与 `AVAssetImageGenerator` 回读验证轨道数、精确时长与首帧解码：

| 方案 | 视频轨 | 音轨设置 | 帧/块成功率 | 30 帧耗时 | 吞吐 | 输出体积（2 s） | `vdur` / `adur` | 音画时长漂移 | 首帧回读 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **`mjpeg_lpcm_passthrough`** | `kCMVideoCodecType_JPEG` (`outputSettings: nil`) | `kAudioFormatLinearPCM` 48 kHz 16-bit mono (`outputSettings: nil`) | `30/30` 视频 + `30/30` 音频 | **`87.4 ms`** | **`343.3 fps`** | `2,898,320 B`（`2.76 MiB`，其中 PCM 仅 `192 KB`） | `2.0000 s` / `2.0000 s` | **`0.00 ms`** | `960×720` PASS |
| **`mjpeg_aac_64k`** | `kCMVideoCodecType_JPEG` (`outputSettings: nil`) | `kAudioFormatMPEG4AAC` 48 kHz mono 64 kbps | `30/30` 视频 + `30/30` 音频 | **`66.2 ms`** | **`452.9 fps`** | `2,715,430 B`（`2.59 MiB`，其中 AAC 约 `16 KB`） | `2.0000 s` / `2.0000 s` | **`0.00 ms`** | `960×720` PASS |

---

## 3. 架构结论与选型建议

1. **首选音轨模式：Linear PCM 48 kHz 16-bit mono passthrough（`outputSettings: nil`）**
   - **零编解码器风险**：与视频轨一样 `outputSettings: nil`，完全不调用 `AudioConverter` / AAC 编码服务，消除沙盒/音频服务异常风险。
   - **体积极小**：48 kHz 16-bit 单声道码率仅 **`96 KB/s`（`768 kbps`）**，仅占 MJPEG 720p 视频流（`~1.3 MB/s`）的 **~6.6%**；录制 10 秒仅增加 `960 KB`。
   - **精确同步**：以第一帧视频 `CMSampleBufferGetPresentationTimeStamp` 作为 `startSessionAtSourceTime:` 锚点，音视频共享 `CMClockGetHostTimeClock()` 单调时钟即可保持 `< 1 ms` 同步误差；在主机原型按帧步长 `1/15 s` 对齐写入时实测 **`0.00 ms` 漂移**。
2. **无人静音红线兼容（`zizhan_pulse_dry=1`）**
   - 当内核处于无人静音模式（`zizhan_pulse_dry=1`）或未授予麦克风权限时，禁止触发真实麦克风/扬声器硬件通路：录像仅挂载视频轨，或由调用方显式选择静音零填充 PCM 轨（`memset(pcm, 0, nbytes)`），严守零声音/零硬件唤醒红线。
   - 在场实机验收（`zizhan_audio_attended=1`）时，可经 `AVCaptureAudioDataOutput` 将主麦 `CMSampleBuffer` 直接 passthrough 至 `AVAssetWriterInput(AVMediaTypeAudio, outputSettings: nil)`，无需额外重采样或硬编。
3. **后续接入路径**
   - **`DU-141`**：先在 `userland/zizhan-stock-camera18.h` 原版 `Camera.app` 落地单视频轨零 VPU `sw-mjpeg-passthrough` 录制保存至系统相册（零麦克风依赖、100% 静音兼容）。
   - **在场升级项**：待 `PARK-01`（主麦录音主观签收）通过后，再按本报告一键开启 `AVCaptureAudioDataOutput` LPCM passthrough 音轨。
