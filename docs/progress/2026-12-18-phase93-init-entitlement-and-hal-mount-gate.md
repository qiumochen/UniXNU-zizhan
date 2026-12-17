# Phase 93：永久封堵 `/pong/init` 签名缺权与音频 HAL 未挂载静默陷阱（100% 纯主机零触机）

- 日期：2026-12-18（UTC+8，00:47 – 01:05 CST）
- 分支：`wip/2026-12-18-phase93-init-ent-hal-gate`（基于 `origin/main` `6f57e24`，对应 PR #53）
- 并行与安全边界：**100% 纯主机零触机**（零 `adb`/`fastboot`/`usbkick`/`lan-rescue reboot`/实机 `os-trial-edit` 写入，仅执行 `--dry-run`，完整保护手机当前 `>149 min` 凉态冷却窗口，备 Phase 94 将合格 `/pong/init` 与 Carbon R11 C2 修复一次性合并刷入单一增量窗口 `v92-64g`）；**零 `drivers/`、`userland/` 与本机 `c2-carbon-r11-dossier.md` 改动**（与并行只读 Carbon R11 零冲突）；**严禁打包/交付任何 `*-attended` 在场有声包**；零 `work/` 删除；零 Bark 通知。

---

## 1. 结论先行

1. **任务 1 — `os-trial-edit.py::validate_init_binary()` 强制校验 `com.apple.private.bindfs-allow = true`（`HOST_VERIFIED`）**：
   - 在 `tools/zizhan/mac/os-trial-edit.py` 中升级 `inspect_macho64_metadata()`：除解析 64 位 arm64 Mach-O 与 `CSSLOT_CODEDIRECTORY` 4K 页大小外，继续扫描 `LC_CODE_SIGNATURE` SuperBlob 中的 `CSSLOT_ENTITLEMENTS`（`0xFADE7171` XML plist）与 `CSSLOT_DER_ENTITLEMENTS`（`0xFADE7172` ASN.1 DER 布尔键值对），实现跨平台纯 Python 解析（Linux CI 与 macOS 均生效）。
   - 强化 `validate_init_binary()`：同时校验 Mach-O 内嵌权限与 macOS `codesign -d --entitlements - --xml`（旧版兼容回退 `:-`），硬性要求任何拟刷入的 `/pong/init`（同时覆盖 `--init-prebuilt` 与源码构建 `--init` 路径）显式包含 `<key>com.apple.private.bindfs-allow</key><true/>`（严格 `is True`）；缺失、为 `false` 或 plist 损坏时立即报 `missing_required_entitlement:com.apple.private.bindfs-allow` / `invalid_required_entitlement:...` 中止，**绝不允许写入 OS 镜像**。
   - 加固 `build_init()` 与 `edit_image()`：`build_init()` 签名前先通过 `_verify_init_entitlements_plist()` 校验 `userland/init-entitlements.plist` 存在且含 `com.apple.private.bindfs-allow = true`，永远不回退为裸 adhoc 签名，并设 `0755` 后经 `validate_init_binary()` 复核；`edit_image(..., init=...)` 落盘前再次强制调用 `validate_init_binary()` 兜底；`--init --dry-run` 同步校验 `userland/init-entitlements.plist`。
   - 新增离线单测 `tools/zizhan/tests/init-entitlement-gate.py`（`3/3` PASS，已登记至 `tools/zizhan/mac/check-daily-use-host.py`）：覆盖纯 Python 合成 Mach-O 正反矩阵（XML/DER 合法 `true` PASS vs 裸 adhoc / `false` / 无关 key / 损坏 plist HARD-REJECT）及 macOS 真实 `xcrun --sdk iphoneos clang` + `codesign` 实编正反对照（带 `userland/init-entitlements.plist` `os-trial-edit.py --dry-run rc=0` vs 裸 adhoc 同类负样本 `rc=1` HARD-REJECT）。本机离线复测确认 `work/phase89-prebuild/init`（`c0c5f4dd`）被直接拒之门外（`rc=1`）。

2. **任务 2 — `run-wave-delivery-gate.py` & `zizhan-klog-doctor.py` 增设音频 HAL `bindfs` 挂载与加载硬检（`HOST_VERIFIED`）**：
   - **`tools/zizhan/mac/zizhan-klog-doctor.py`**：
     - 在 `_extract_redlines()` 中新增零容忍红线 `audio_hal_bindfs_failed`（匹配 `Pong init: Darwin24 board HAL view` 非零 `result` 或非零 `errno`，如 `result=-1 errno=1`），一旦命中直接置 `redlines.verdict=FAIL` 与 `overall_verdict=FAIL`；
     - 新增 `_extract_audio_hal()` 结构化字段 `audio_hal`（记录 `bindfs_observed` / `bindfs_result` / `bindfs_errno` / `bindfs_failed` / `factory_accepted_count` / `factory_accepted` / `audio_hal_not_loaded` / `status`），并在 Markdown 报告中新增「音频 HAL 挂载」行；
     - 新增 `--require-audio-hal` CLI 门禁（对无环绕或含早启日志但缺失 `ZizhanAudio HAL: AudioServerPlugIn factory accepted` 的日志硬判 `FAIL` 并标 `gate_reason=audio_hal_not_loaded`，同时对 2 MiB 环绕丢早启的日志不产生假阳性）。
   - **`tools/zizhan/mac/run-wave-delivery-gate.py`**：
     - `analyze_delivery_klog()` 新增 `audio_hal` 不变量提取；
     - `evaluate_delivery_gate_verdict()` 硬阻断 `audio_hal_bindfs_failed`（`result=-1` / 非零 `errno`）与无环绕/含早启日志缺失 `ZizhanAudio HAL: AudioServerPlugIn factory accepted` 的 `audio_hal_not_loaded`，同步升级 `failed_redlines` 读取 `redlines.categories` 计数字段；
     - `_run_gate_postprocessors()` 自动向 `zizhan-klog-doctor.py` 传入 `--strict --require-audio-hal`。
   - **离线正反回归与真实归档日志回放**：
     - `tools/zizhan/tests/zizhan-klog-doctor.py`（`33/33` PASS）与 `tools/zizhan/tests/run-wave-delivery-gate.py`（`11/11` PASS）均新增 `Wave A-2`（`result=0 errno=0` + `factory accepted` → `PASS`）、`Phase 91 Step 1`（`result=-1 errno=1` + 0 HAL → `FAIL audio_hal_bindfs_failed`）、`result=0` 但缺 `factory accepted`（→ `FAIL audio_hal_not_loaded`）及环绕免误杀对照；
     - 对本机 3 份真实归档日志离线回放验证：`Wave A-2` `PASS`（`0` 红线、`audio_hal.status=OK`），`Phase 91 Step 1` 与 `Phase 91 Step 3` 均被精准拦截为 `FAIL`（`redline_hits=1`, `audio_hal_bindfs_failed=1`, `audio_hal.status=BINDFS_FAILED`）。

3. **任务 3 — 离线预编合格 4K 签名 `$ZIZHAN_SRC/work/phase93-prebuild/init`（不刷机）+ 全套纯主机门禁全绿**：
   - 通过加固后的 `os-trial-edit.py::build_init()` 按规范源码编译并附带 `userland/init-entitlements.plist` 4K 签名产出本机离线候选 `$ZIZHAN_SRC/work/phase93-prebuild/init`：
     - 大小 `53,072 B`，SHA-256 `ad00613c46c35b5c72cec19ba12ca82a9f49fab0fa8bb764335389bb715ce69d`，静态无依赖 `arm64 MH_EXECUTE`，`pageSize=4096`，`codesign --verify --strict` PASS，内嵌 XML + DER 双槽位确认 `com.apple.private.bindfs-allow = true`，包含 Phase 89 `PONG_UI_EXTRA_PROCESSES` 完整列表（含 `MediaRemoteUI`）；
     - 同步保留 `$ZIZHAN_SRC/work/phase89-prebuild/libpong-ui18.dylib`（`592,928 B`, SHA-256 `19c87dcf...`）原封未动，备 Phase 94 与 Carbon R11 C2 修复合并刷入 `v92-64g`；
     - `os-trial-edit.py fix-phase94-c2-init-v92-64g --init-prebuilt .../phase93-prebuild/init --ui-prebuilt .../phase89-prebuild/libpong-ui18.dylib --dry-run` → **`ok=true` (`rc=0`)**；负样本 `--init-prebuilt .../phase89-prebuild/init --dry-run` → **`ok=false` (`rc=1`, `init_prebuilt:missing_required_entitlement:com.apple.private.bindfs-allow`)**。
   - **全套纯主机门禁全绿**：`check-daily-use-host.py`（含 `init-entitlement-gate.py` `3/3`、`os-trial-idempotency.py` `12/12`、`run-wave-delivery-gate.py` `11/11`、`zizhan-klog-doctor.py` `33/33` 等全部主机套件）PASS、`check-display-host.py --cc clang` PASS、`tests/repo-hygiene.py` `5/5` PASS、`porting-record.py check` PASS、双冻结 `v63` 静音镜像（`b8bfc3e9` & `48a26d4c --require-cam-ife0-lock`）`--dry-run` 全绿（`cmdline=961 B`、`handoff_consistency PASS`）。

---

## 2. 验证证据总览

| 验证项 | 类型 | 结论 | 关键指标 |
| --- | --- | --- | --- |
| `os-trial-edit.py::validate_init_binary()` `bindfs-allow` 权限硬门禁 | 纯主机单测 + 真实 `codesign` | **`HOST_VERIFIED`** | `tools/zizhan/tests/init-entitlement-gate.py` `3/3` PASS（含 Linux 纯 Python SuperBlob XML/DER 解析与 macOS 真实 `clang+codesign` 正反对照）；`os-trial-idempotency.py` `12/12` PASS；本机实测 `phase89-prebuild/init` (`c0c5f4dd`) 硬拦截 `rc=1` |
| `zizhan-klog-doctor.py` & `run-wave-delivery-gate.py` 音频 HAL `bindfs` / `factory accepted` 硬检 | 纯主机单测 + 真实 klog 回放 | **`HOST_VERIFIED`** | `tests/zizhan-klog-doctor.py` `33/33` PASS、`tests/run-wave-delivery-gate.py` `11/11` PASS；真实归档 klog 回放：`Wave A-2` `PASS`（`0` 红线、`OK`），`Phase 91 Step 1/3` 均 `FAIL`（`audio_hal_bindfs_failed=1`） |
| 离线预编 `$ZIZHAN_SRC/work/phase93-prebuild/init`（未刷机） | 纯主机离线构建 + `--dry-run` | **`HOST_VERIFIED`** | `53,072 B`，SHA-256 `ad00613c46c35b5c...`，`pageSize=4096`，`bindfs_allow=true`，含 `MediaRemoteUI`；`os-trial-edit.py --dry-run rc=0`（`phase89-prebuild/libpong-ui18.dylib` `19c87dcf` 完好保留） |
| 全套纯主机门禁与双 `v63` 静音镜像预检 | 纯主机门禁 | **`PASS`** | `check-daily-use-host.py`、`check-display-host.py --cc clang`、`tests/repo-hygiene.py` (`5/5`)、`porting-record.py check` 与双 `v63`（`b8bfc3e9` / `48a26d4c`）`--dry-run` 全绿，`out/` 零新增在场包，手机 100% 零触碰 |
