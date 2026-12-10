# DU-123：Metal Compute SoftISP v2 vs CPU SoftISP v2 同景 A/B 定量对比与默认化评估报告

- 日期：2026-12-11
- 工具：`tools/zizhan/mac/zizhan-isp-ab-compare.py`（零依赖纯标准库，单测 `tools/zizhan/tests/zizhan-isp-ab-compare.py` 已接入 `check-daily-use-host.py`）
- 数据来源：真实实机 100% 静音日志 `batch4-metalisp/klog-phaseA-cpu.txt`（`raw10=0` CPU SoftISP v2 基线）vs `batch8-phase3/klog-pinned.txt`（`raw10=1, post=1` Adreno 730 Turnip Metal SoftISP v2，20× 三摄切换 + 3 连拍实跑）与 `DU-34` 暗室实拍色偏观测

---

## 一、核心定量 A/B 结果

| 维度 | CPU SoftISP v2 (`raw10=0`) | Metal Compute SoftISP v2 (`raw10=1, post=1`) | 变化 / 加速比 |
| --- | --- | --- | --- |
| 内核侧 ISP P50 耗时 | `338.02 ms`（`n=3`，`320.0–349.7 ms`） | **`3.52 ms`**（`n=30`，`2.47–5.33 ms`） | **`96.0x` 降低** |
| GPU 双 Pass 计算 P50 耗时 | N/A（全 CPU） | **`25.16 ms`**（`max frame#570`，Adreno 730 Turnip Metal） | 含 Pass 1 RAW10/F-05 + Pass 2 3×3 YCbCr 降噪 & ISO 锐化 |
| 端到端单帧 P50 耗时 | `338.02 ms`（~3.0 fps） | **`28.68 ms`**（~16–20 fps 实际管线） | **`11.8x` 提速** |
| 双 Pass 后处理激活 (`post=1`) | 内核软件实现 | `post_frames=27` / `no_post=0`（100% 激活） | `cb_mean=0.75`, `sharp_mean=0.10` |
| Metal 错误 / CPU 回退计数 | N/A | **`0`** | 门禁要求 `0` |
| 暗室色偏 `C = hypot(R-G, G-B)` | `<= 0.10` | **`0.074`**（`DU-34` 实拍实测） | 门禁要求 `<= 0.25` |
| 长稳与内存池 | 稳定 | `DU-66` 20× 切镜头 + 连拍累计 `750+` 帧、0 纹理泄漏、0 崩溃 | 门禁要求 `0` 泄漏 |

---

## 二、默认化可行性判定

- **自动化定量门禁结果**：**`READY_FOR_ATTENDED_DEFAULT_EVAL`**
  1. 端到端加速比 `11.8x >= 5.0x`（内核 ISP 耗时降低 `96.0x`，极大释放内核 CPU 占用）；
  2. 双 Pass 3×3 YCbCr 色度降噪与 ISO 门控锐化（`post=1`）100% 激活，暗室色偏 `C=0.074` 与 CPU SoftISP v2（`<= 0.10`）齐平；
  3. 20× 连续三摄切换与连拍 750+ 帧实现 `0` Metal 报错、`0` CPU 回退、`0` 纹理泄漏；
  4. 当未来结合 `DU-122` 纯软件 `ImageIO` JPEG 录像（CPU 负责每帧 JPEG 压缩）时，将去马赛克与色度降噪卸载至 Adreno 730 Metal GPU 是保证 15–24 fps 流畅录像的关键前置。

## 三、当前默认开关策略（保守合规）

遵循「涉及人眼白天主观画质验收与不擅自更改主线默认配置」原则：
- 本分支默认配置维持 **`zizhan_cam_raw10=0`**（CPU SoftISP v2 零回归基线）不变；
- 提供一键启动参数 **`zizhan_cam_raw10=1 zizhan_cam_metal_isp=1`** 在场体验对比；
- 待用户在场完成白天实景（`CAM-04`）下 Metal SoftISP v2 vs CPU SoftISP v2 的主观清晰度、肤色与高光宽容度对比签收后，再以独立 PR 评估升格为默认开启。
