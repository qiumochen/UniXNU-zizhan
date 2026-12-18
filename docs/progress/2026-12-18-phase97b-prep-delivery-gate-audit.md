# Phase 97B-Prep（2026-12-18）：纯主机接入 `audio-timeline` 交付门禁遥测 + 落地 Carbon 交付门禁总审器 `zizhan-delivery-gate-audit.py`

- **时间**：`2026-12-18 08:48 – 09:05 CST`（100% 纯主机零触机、短平快收口，与并行只读 **Carbon R12** 零冲突）
- **源码基线**：`origin/main` `4aefd2c`（PR #56 合入态）→ PR #57 分支 `wip/2026-12-18-phase97b-prep-delivery-gate-audit`
- **硬红线恪守**：100% 零设备触碰（零 `adb`/`fastboot`/`lan-rescue` 写入或引导）、零 `drivers/`/`userland/`/`wave-*` 修改、冻结 `v63` 静音核与 `v92-64g`、零 `*-attended` 在场有声包、零 `work/` 删除、零隐私入库。

---

## 1. 一句话核心结论

1. **`run-wave-delivery-gate.py` 收尾自动落盘音频时间线遥测（`HOST_VERIFIED`）**：
   - 新增纯 stdlib `run_audio_timeline_telemetry()`，在波次收尾自动动态调用 `zizhan-audio-timeline.py` 写出 `audio-timeline.json`，并将关键字段（`verdict`、`hal_loaded`、`routing_mode`、`playback_startio_pass`、`max_playback_nonzero_pcm`、`decode_clock_stall_pairs` 等）写入 `summary.json["audio_timeline"]`；异常仅记录告警绝不崩毁主流程，同时将 `zizhan-audio-timeline.py` 纳入 `REQUIRED_SIBLING_TOOLS` 预检。
   - **零放宽任何既有硬门禁**（Safari/B 站真运动与阶段非零立体声 PCM、`0/12` 红线、`blocking==0`、`audio_hal_bindfs_failed` 等 100% 保持原样）。
   - `tools/zizhan/tests/run-wave-delivery-gate.py` 扩充至 **`13/13 PASS`**（覆盖 `startio_healthy` 拼接落盘、`cold_startio_blocked` 特征提取与异常隔离容错）。
2. **新增零外部依赖「Carbon 交付门禁总审器」`tools/zizhan/mac/zizhan-delivery-gate-audit.py`（`HOST_VERIFIED`）**：
   - 一键只读聚合核验 Wave 1（`--wave-obs15-16`）、Wave 2（`--wave-delivery`）、可选 Wave 3（`--wave-cam`）与可选输出目录（`--out-dir`，防冻结后违规新建 `*-attended` 包），支持 `--json` 与结构化检查表输出，并自动产出 `visual_review_pngs` 清单供 Carbon 逐帧 `read_file` 目视复核。
   - **永久防越权硬锁**：无论机器项是否全绿，输出始终强制置 `carbon_visual_signoff_required: true` 且 `final_delivery_gate_ready: false`，绝不允许脚本单方面绕过独立 Carbon 逐帧目视签收。
   - 离线单测 `tools/zizhan/tests/zizhan-delivery-gate-audit.py` **`5/5 PASS`** 并已注册进 `tools/zizhan/mac/check-daily-use-host.py`。

---

## 2. 本机三波次历史真实组合只读回放自证摘要（零原始日志/隐私入库）

只读回放真实三波次组合（`wave-phase90-v63-v90-obs15-16` + `wave-phase94-v63-v92-delivery-gate` + `wave-phase91-v63-cam-v91-precheck` + `--out-dir $ZIZHAN_SRC/out`）：

- **总体判定**：**`machine_verdict = MACHINE_FAIL`**（`blocking_failure_count = 5`，CLI 退出码 `1`），`carbon_visual_signoff_required = true`，`final_delivery_gate_ready = false`，产出 `visual_review_png_count = 57`（Wave 1 `11` 张 + Wave 2 `42` 张 + Wave 3 `4` 张）。
- **分波次核验结果**：

| 波次 / 审计面 | 历史实测波次 | 关键项状态 | 精准捕获详情 |
| :--- | :--- | :--- | :--- |
| **Wave 1 (`OBS-15`/`OBS-16`)** | `wave-phase90-v63-v90-obs15-16` | **`PASS`（8/8 全绿）** | `verdict=PASS`、四向旋转 `[4,1,3,2,4]`、CC 首拉 `white_pct=5.236` / `blue_pixels=2417`、方向锁 `1->0`、P2 媒体 `diff=5.98`、`0/12` 红线、`blocking=0`、`11/11` PNG 齐全 |
| **Wave 2 (`delivery-gate`)** | `wave-phase94-v63-v92-delivery-gate` | **`FAIL`（精准锁死 `OBS-17/C2`）** | `18/18` App、`Camera->Photos`、`outer_sleep` (`saved_max=2047`)、`0/13` 红线、`blocking=0`、`PRM 42 + dry=1`、Wi-Fi/BT/BO、`31/31` 必需 PNG 全绿；精准报出 `delivery_gate_verdict=FAIL`、`safari_stage_audio_pcm_missing`、`bilibili_stage_stereo_pcm_missing` 与 `audio_timeline`（`bindfs_ok=True`, `hal_loaded=True`, `routing_mode=builtin-codec`, **`verdict=cold_startio_blocked`**, `playback_startio_pass=0`, `decode_clock_stall_pairs=6`） |
| **Wave 3 (`v63-cam`)** | `wave-phase91-v63-cam-v91-precheck` | **`core_cam_checks_ok=True` / `audio_hal_bindfs=FAIL`** | 6/6 相机与稳定关键项全绿（`IMX766 IFE_0 WM24=['0x9f540000']` 3/3 锁流、`ov13b10_fallback=0`、`0/12` 红线、`blocking=0`、`Camera->Photos`、`3/3` PNG）；同时精准检出 `v91` 预检时的历史 `bindfs` 缺权状态（`result=-1, errno=1, hal_loaded=False, verdict=hal_not_mounted`） |
| **`out_dir_audit`** | `$ZIZHAN_SRC/out` | **`PASS`** | `freeze_since=2026-12-16` 后违规新增 `*-attended` 包 `0`（仅存 34 份冻结前历史目录） |

---

## 3. 主机全套件验证与下一步

- 纯主机全套件门禁（`tests/run-wave-delivery-gate.py` `13/13`、`tests/zizhan-delivery-gate-audit.py` `5/5`、`check-daily-use-host.py`、`check-display-host.py --cc clang`、`tests/repo-hygiene.py`、`porting-record.py check --base 4aefd2c`、只读 `lan-rescue.py preflight-host --check-wired-adb`）全绿。
- **下一步**：`$ZIZHAN_SRC/wt-fix-cb-cm-wifi` 恢复干净对齐 `origin/main` 待命；手机继续保持 100% 干净原厂 Android 满冷静窗，待并行只读 **Carbon R12** 落盘 `carbon-r12-c2-startio-rootcause.md` 后零等待进入 **Phase 97C** 实机验真与独立 **Carbon 交付门禁 #4**。
