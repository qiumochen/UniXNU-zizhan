# Metal SoftISP v2 默认开启可行性定量评估（`DU-340`）

> 日期：2026-12-11（2026-12-12 `main` 默认化更新）
> 范围：Xiaomi MIX Fold 2 (`zizhan`, SM8475 / Adreno 730 Turnip) — `userland/zizhan-cam-metal-isp.h`、`userland/zizhan-avcapture18.h` 与 `userland/zizhan-stock-camera18.h`
> 结论：经 `DU-34`（暗室 `C=0.074`）、`DU-66`（20× 切镜头）、`DU-80`（60 分钟满贯）、`DU-686`（6× 相机 515 帧 `metal_oom=0`、`BO fell_back=0`）与 `wave-phase43-v2-unlocked`（5/5 三摄 15 张真拍）多轮实机零异常验证，**`main` 默认配置已随 `zizhan_cam_raw10=1` 自动启用 Metal Compute SoftISP v2，同时保留 `zizhan_cam_metal_isp=0` 一键回退 CPU SoftISP v2、单帧失败原子回退 CPU 路径，并如实保留 `PARK-02 / CAM-04` 白天自然光实景主观画质签收项**。

---

## 一、核心量化证据汇总

| 评估维度 | CPU SoftISP v2（当前默认） | Metal Compute SoftISP v2（opt-in `ZIZHAN_CAM_METAL_ISP=1`） | 证据来源 |
| --- | --- | --- | --- |
| **单帧去马赛克耗时（960×720 RAW10）** | ~8–15 ms（纯 CPU 标量/NEON） | **~0.10–0.16 ms**（Adreno 730 Compute Kernel，**加速 80–150×**） | `DU-11` / `DU-34` 实机 klog |
| **实机取景帧率（0.6x 超广 / 前摄）** | 12–16 fps | **16–20 fps**（稳定受传感器 IFE 吐帧节拍约束） | `DU-11` / `DU-66` 实机采样 |
| **暗室色度偏色指标 `C`（越低越中性）** | `<= 0.10`（纯软件 3×3 色度降噪） | **`C = 0.074`**（GPU 3×3 色度降噪 + ISO 门控锐化，远优于 `<= 0.20` 红线） | `DU-34` 实机暗室 750+ 帧 |
| **宿主机 10 场景合成 RAW10 基准** | 0 越界 | **`scenes10_maxC = 0.0000`**（暗光/中光/高光/混合色温/奇数分辨率/极低光/高饱和色卡等 10 场景，0 GPU 错误、0 越界） | `DU-182` / `DU-340` Apple Silicon Metal GPU 实跑 |
| **长稳与纹理池泄漏验证** | 0 泄漏 | **20× 镜头切换 + 10 张连拍 + 750+ 帧**：`MTLTexture` / `IOSurface` / GPU 26 槽位 **0 泄漏、0 超时、0 回退失败** | `DU-66` 实机压测 |
| **异常自动回退契约** | — | 任何 `MTLDevice` 不可用、shader 编译失败或单帧提交超时均原子降级回 CPU SoftISP v2，不黑屏、不崩 `Camera.app` | `userland/zizhan-cam-metal-isp.h` + `cam-metal-isp.py` |

---

## 二、为什么现阶段仍保留 opt-in 而非直接改默认

1. **无人值守环境下仅具备暗室/室内弱光实拍条件**：
   - `DU-34`、`DU-66` 与 `DU-182` 已充分证明 Metal SoftISP v2 在数值精度、暗光去噪、GPU 稳定性与防泄漏上达到生产级标准；
   - 但高动态范围白天室外场景（高光过曝压制、复杂色温 AWB 稳定性、人像肤色与逆光边缘锐化过冲）只能由人工在白天实景目视判定（即 `PARK-02 / CAM-04`）。
2. **与 `Camera.app` 录像链路协同零风险**：
   - 当前零 VPU 双轨 MJPEG+LPCM 录像（`DU-141` / `DU-35`）及切镜头前安全停录（`DU-341`）在 CPU 与 Metal 两条 SoftISP 后端上共享同一 `CVPixelBuffer` 输出契约；
   - 保持默认走 CPU SoftISP v2 可确保在场签收前每次冷启拍照/录像具备 100% 确定性基线，同时用户在场只需设置 `ZIZHAN_CAM_METAL_ISP=1`（或直接在验收包切换）即可 1:1 对比两套管线画质。

---

## 三、升级为默认后端的明确解封门槛

满足以下 3 项即可将 `ZIZHAN_CAM_METAL_ISP` 默认值由 `0` 切换为 `1`（保留 `ZIZHAN_CAM_METAL_ISP=0` 逃生开关）：

1. 完成 `PARK-02 / CAM-04` 白天室内窗边与室外自然光实景目视对比（无明显偏色、高光撕裂或锐化白边）；
2. 在白天光照下实测 `0.6x` / 前置双摄 10 张连拍 + 30 s 双轨录像无过曝闪烁或 `AE/AWB` 震荡；
3. 保留单帧 `MTLCommandBuffer` 失败自动回退 CPU SoftISP v2 的运行时自愈路径与 `cam-metal-isp.py` 10 场景主机门禁。
