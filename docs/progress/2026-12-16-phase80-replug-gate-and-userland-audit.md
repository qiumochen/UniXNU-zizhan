# Phase 80 报告：`lan-rescue` 连续 `NO_FASTBOOT` 物理重插门禁加固、`v61` 重插双波次一键预设与核心 `userland/` 深度审计

日期：2026-12-16（UTC+8）  
基线：`origin/main` `7b8d730`（PR #39 CI 全绿合入）；本阶段为 **100% 纯主机 / 离线高价值加固，零实机触碰**——严格保持 `v61` 内核与双静音镜像冻结不变（`d967ccfe` / `ef9c7840`，零 `drivers/` 改动）、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷、3 份 `v59` 白天签收包与六大封存锚点原封不动、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机停放核验与重插直跑就绪度（零盲重试）
- **实机停放确认**：继续维持 Phase 79 硬止损停放（零 `fastboot`/`usb-attach`/`adb reboot`/OS 写入），只读多信号核验确认尚无物理拔插（`IOAccessoryManager Port-USB-C@6 ConnectionCount=1212`，自 `03:07 CST` ABL 回退 Android 以来 `+0`；干净闲置 Android `uptime_s=6331 s`、`wired_adb=1`、主机零残留设备进程）。
- **重插后 1 条命令无缝直跑就绪**：`tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default` 已完成全项离线 `--dry-run` 门禁实测（`offline_preflight.ok=true`, `rc=0`）；待白天完成 **1× 前面板 USB-C 物理重插** 后，一条命令即可自动接管 Wave 1 `DU-176`（`d967ccfe`）→ Clean 45m 只读 LAN 冷静窗（零 ADB 轮询）→ Wave 2 `v61` 默认开 `18/18`（`ef9c7840`），并仍诚实维持 `DU-176` `IN_PROGRESS`、`DU-334`/`DU-352` `TODO` 及 `v59` 白天签收套装。

### 2. 纯主机工程与审计交付一览（全部 `HOST_VERIFIED`）

| 目标 | 变更范围 | 结论与验证证据 |
| --- | --- | --- |
| **目标 1：连续 `NO_FASTBOOT` 物理重插门禁硬缺口修复** | `tools/zizhan/mac/lan-rescue.py`、`tools/zizhan/tests/lan-rescue.py` | 根治 `last_usb_attach_age_s > 3600 s` 时在连续 `>=2` 次 `NO_FASTBOOT` 且未物理重插下误翻绿 `recommended_action="ready"` 的高危缺口。新增尾部连续 `NO_FASTBOOT` 计数（`consecutive_no_fastboot_count`）、`IOAccessoryManager` 前面板 USB-C `connection_count` 基准区分（`post_run` 需 `>= +2`、`pre_entry` 计入 `+2` `pre_reset_dwc3`+ABL 回退软件增量故需 `>= +4`、若有 `NO_FASTBOOT` 后软件 `reboot` 再加 `+3` 防 `--force recover-usb` 误放行、支持前面板物理换口直接放行）、旧格式无 `connection_count` 安全降级（仅接受新 `PASS` 或显式 `work/.zizhan-physical-replug` 标记）。本机真实只读 `preflight-host --auto-uptime --check-wired-adb` 实测返回 `safe_for_fastboot_without_replug=false`、`recommended_action="physical_replug_required"`、`consecutive_no_fastboot_count=2`、`front_usbc_connection_delta=+2 < +4`。 |
| **目标 2：`post-replug-orchestrator.py` 新增 `v61` 双波次直跑预设** | `tools/zizhan/mac/post-replug-orchestrator.py`、`tools/zizhan/tests/post-replug-orchestrator.py` | 新增向后兼容 `--preset v61-du176-default`（默认仍为 `legacy-3wave` 不破坏旧预设与单测）：Wave 1 `out/phase78-v61-tier2-silent/pong-xnu-initial.img`（`d967ccfe`）→ `run-wave-tier2-apps15.py` → 自动 1× `lan-rescue.py reboot` + Clean `45m`（`2700 s`）只读 LAN 冷静窗（零 ADB 轮询）→ Wave 2 `out/phase79-v61-default-silent/pong-xnu-initial.img`（`ef9c7840`）→ `run-wave-phase54-daily-combo.py`；新增镜像 SHA-256 前缀校验、`tier2_verdict` 硬止损门禁、`handoff_consistency` 离线核查与 `--confirm-replugged` 显式标记写入。本机 `--preset v61-du176-default --dry-run` 实跑 `rc=0` 全绿，单测 `6/6 PASS`。 |
| **目标 3：6 份核心 `userland/` 静态与 ASan/UBSan 深度审计** | `userland/zizhan-avcapture18.h`、`tools/zizhan/tests/avcapture18.{c,py}` | 对 6 份核心用户态源码执行 Clang Static Analyzer（`arm64-apple-ios18.0`）、严格告警编译与逐路径审计：**5 份确认为 `CLEAN`**（`zizhan-stock-camera18.h`、`zizhan-cam-proto.h`、`zizhan-cam-metal-isp.h`、`zizhan-ipa-install18.h`、`ui_compat18.c`，不硬凑改动且保持 `zizhan-cam-proto.h` 零内核漂移）；**在 `userland/zizhan-avcapture18.h` 定位并根治 3 处确凿资源/并发缺陷**（① `zcam_sess_start` 在 `state_lock` 外调用 `dispatch_resume(t)` 导致并发 `stopRunning` 可能释放挂起 `dispatch_source_t` 触发 `SIGILL` / UAF，及创建失败时 `ctx->running` 卡死；② CoreImage QR 路径 `CIDetector` 失败时覆盖 `+1` `ctx->ci_context` 泄漏及 `zcam_sess_dealloc` `q==NULL` 分支遗漏释放 `qr_detector`/`ci_context`；③ `zcam_get_sess_ctx` `NSValue` 装箱失败时泄漏 4 MiB `frame_buf` 与上下文）。补充 40× 多线程并发 `startRunning`/`stopRunning` 竞态与 `q==NULL` 析构回归单测，C + macOS ObjC 双双在 Clang `-fsanitize=address,undefined -Werror` 下 PASS，并离线刷新 4K 签名 `work/phase80-prebuild/libpong-ui18.dylib`（`3a574000`, `nm -gU` 100% ABI 一致，**严禁刷入设备**）。 |

---

## 二、目标 1–3 技术细节与实测证据

### 1. `lan-rescue.py` 连续 `NO_FASTBOOT` + `IOAccessoryManager` 物理重插门禁
- **现场复现与根因剖析**：
  - `2026-12-16 04:47 CST` 时，`$ZIZHAN_SRC/logs` 尾部已有连续 2 条 `FAIL / NO_FASTBOOT`（`usb-attach-b109de89.json` `01:44 CST` + `usb-attach-4da307a1.json` `02:52 CST`）。原 `assess_usb_cooldown()` 仅检查单次 `last_usb_attach_age_s < 3600 s`，超时后自动回到 `safe_for_fastboot_without_replug=true`（`recommended_action="ready"`）。
  - 进一步对 12 条实机日志的 `IOAccessoryManager Port-USB-C@6 ConnectionCount` 追踪表明：`usb-attach.py` 在 `enter()` **之前**采集 `cooldown_advisory.front_usbc_connection_counts`（`4da307a1` 记录 `1210`），而 `lan_pre_reset_dwc3` + `reboot_bootloader` + ABL 自动回退 Android 本身就会在零物理拔插下让 `ConnectionCount` 增长 `+2`（`1210 -> 1212`），且 `--force recover-usb` 还会再增 `+3`。
- **修复设计**：
  - 按 `(mtime, name)` 倒序扫描有效已进入的 `usb-attach-*.json`，统计尾部连续 `NO_FASTBOOT` 次数 `consecutive_no_fastboot_count`；
  - 当 `consecutive_no_fastboot_count >= 2` 时，仅当满足以下任一真实物理重插证据才解除 `physical_replug_required`：
    1. 存在新于末次 `NO_FASTBOOT` 的显式标记 `$ZIZHAN_SRC/work/.zizhan-physical-replug`；
    2. `IOAccessoryManager` 检测到前面板 USB-C 换口（如 `Port-USB-C@6 -> Port-USB-C@5` 且新端口 `connection_count` 递增）；
    3. `IOAccessoryManager` 同口 `connection_count` 增量达到阈值：`post_run` 基准需 `>= +2`，`pre_entry` 基准需 `>= +4`（扣减 `+2` `NO_FASTBOOT`/ABL 回退软件增量），若末次 `NO_FASTBOOT` 后执行过软件 `lan-rescue.py reboot` / `--force recover-usb` 再额外 `+3` 防误放行；
    4. 旧版日志缺失 `front_usbc_connection_counts` 或非 macOS 环境时安全降级，严格要求新 `PASS` 或显式物理重插标记。
- **本机只读实测（`2026-12-16 04:52 CST`）**：
  - `lan-rescue.py --auto-uptime --check-wired-adb preflight-host` 返回 `ok=true`、`wired_adb.present=true`、`auto_uptime.uptime_s=6331.0`、`handoff_consistency 47/47 PASS`，同时 **`usb_cooldown.safe_for_fastboot_without_replug=false`**、**`recommended_action="physical_replug_required"`**、`consecutive_no_fastboot_count=2`、`front_usbc_baseline_source="pre_entry"`、`front_usbc_connection_delta=2`、`reasons=["consecutive_no_fastboot_needs_physical_replug(count=2,delta=+2<+4,baseline=pre_entry)"]`。

### 2. `post-replug-orchestrator.py` `--preset v61-du176-default` 离线门禁实测
- **单命令入口（待 1× 前面板 USB-C 物理重插后使用）**：
  - 离线门禁自检：`python3 tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default --dry-run`
  - 重插后双波次直跑：`python3 tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default --run --confirm-replugged`
- **本机 `--dry-run` 实测（`rc=0`, `offline_preflight.ok=true`, `errors=[]`）**：
  - `image:wave1-v61-du176-tier2`：`sha256=d967ccfe31227928`（匹配 `d967ccfe`）、`daily-use-regression --require-silent-bootargs --dry-run rc=0`；
  - `script:wave1-v61-du176-tier2`：`run-wave-tier2-apps15.py --dry-run rc=0`（`DRY_RUN OK`）；
  - `image:wave2-v61-default-daily-combo`：`sha256=ef9c784021cf249b`（匹配 `ef9c7840`）、`daily-use-regression --require-silent-bootargs --dry-run rc=0`；
  - `script:wave2-v61-default-daily-combo`：`run-wave-phase54-daily-combo.py --dry-run rc=0`（`DRY_RUN OK`）；
  - `handoff_consistency`：`ok=true`（`checked=47, mismatches=[]`）；`stock_boot`：`ok=true`（`201,326,592 B`）。

### 3. 核心 `userland/` 6 文件逐一审计结论
- `userland/zizhan-avcapture18.h` — **修复 3 处真实缺陷（`HOST_VERIFIED`）**：
  1. `zcam_sess_start()`：将 `dispatch_source_create` 失败检查前移至设置 `ctx->running = 1` 之前，并将 `dispatch_resume(t)` 移入 `ctx->state_lock` 临界区内执行，消除并发 `stopRunning` 释放挂起 `dispatch_source_t` 触发 `libdispatch SIGILL` 及 `dispatch_resume` UAF 竞态；
  2. `zcam_pump_tick()` & `zcam_sess_dealloc()`：`CIDetectorTypeQRCode` 创建失败时立即释放并清零 `+1` `ctx->ci_context`（防止每 60 帧泄漏一个 `CIContext`），并补齐 `zcam_sess_dealloc()` `q == NULL` 分支对 `qr_detector`/`ci_context` 的释放；
  3. `zcam_get_sess_ctx()`：`NSValue valueWithPointer:` 失败时完整回收 `outputs`/`inputs`/`queue`/`frame_buf`（4 MiB）/`state_lock`/`ctx` 并返回 `NULL`。
- `userland/zizhan-stock-camera18.h` — **CLEAN**（Clang Static Analyzer + 严格告警 + 录像/连拍状态机/UTF-8 截断/保存队列复核无确凿缺陷，`stock-camera18.py 3/3 PASS`）。
- `userland/zizhan-cam-proto.h` — **CLEAN**（被 `drivers/PongPower/ZizhanCamStream.h` 共享引用，核验边界安全，零改动以保持已打包 `v61` 内核零漂移）。
- `userland/zizhan-cam-metal-isp.h` — **CLEAN**（ISO 参数/时序平滑 NaN 防护/MSL 边界与无锁 in-flight CAS 均干净，`cam-metal-isp.py` M4 Max GPU PASS）。
- `userland/zizhan-ipa-install18.h` — **CLEAN**（Mach-O/SuperBlob/CodeDirectory/ZIP EOCD/路径穿越/Content-Length/UTF-8 清洗与无锁安装锁边界完整，`ipa-install18.py 6/6 PASS`）。
- `userland/ui_compat18.c` — **CLEAN**（`arm64-apple-ios18.0` 严格告警零 warning；Clang Static Analyzer 报出的 CF 命名规则与 `method_abi` 非空前置告警逐条核实均为误报）。
- **离线预编（未刷入设备）**：`$ZIZHAN_SRC/work/phase80-prebuild/libpong-ui18.dylib`（`588,144 B`，SHA-256 `3a574000a398f2954c3e83e458138eeba39a9c3a0964fdce0406be825fb0ad08`，`arm64-apple-ios18.0 -Wall -Wextra -Werror` 0 警告，`codesign --verify --strict` + `pageSize=4096` PASS，`nm -gU` 与机内现役 `503b6783` 100% `ABI_EXPORTS_IDENTICAL`）。

---

## 三、全套主机门禁与下一步

- **主机门禁（全部实跑通过，零内核改动）**：
  - `python3 tools/zizhan/tests/lan-rescue.py`（PASS，含 Phase 80 连续 `NO_FASTBOOT` 物理重插门禁全场景）；
  - `python3 tools/zizhan/tests/post-replug-orchestrator.py`（`6/6 PASS`）+ `post-replug-orchestrator.py --preset v61-du176-default --dry-run`（`rc=0`）；
  - `python3 tools/zizhan/tests/avcapture18.py`（C + macOS ObjC 双 Clang `-fsanitize=address,undefined -Werror`，含 40× 并发 `startRunning`/`stopRunning` 竞态与 `q==NULL` 析构测试）；
  - `python3 tools/zizhan/tests/stock-camera18.py`（`3/3 PASS`，含 `arm64-apple-ios18.0 libpong-ui18.dylib -Werror`）；
  - `python3 tools/zizhan/tests/ipa-install18.py`（`6/6 PASS`）、`cam-metal-isp.py`（M4 Max GPU PASS）、`cam-isp.py`、`cam-safety.py`；
  - `check-display-host.py --cc clang`、`check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`、`check-daily-use-host.py`、`repo-hygiene.py`（`5/5 PASS`）、`porting-record.py check --base origin/main`（ALL PASS）。
- **下一步**：
  1. **白天 10 秒物理重插**：拔插一次 Mac Studio 前面板 USB-C 数据线；
  2. **重插后 1 条命令直跑 `v61` 双波次**：`python3 tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default --run --confirm-replugged`（自动依次验真 `DU-176` 双 `256 MiB` 与 `v61` 默认开 `18/18` 零回归），或直接按 [待人工清单](HUMAN_CHECKLIST.md) 完成 `v59` 白天 5 分钟在场签收（`PARK-02` + `M4`）。
