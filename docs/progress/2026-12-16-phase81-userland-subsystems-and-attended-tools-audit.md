# Phase 81 报告：剩余 10 份核心 `userland/` 深度审计与白天签收/刷机工具链加固

日期：2026-12-16（UTC+8）  
基线：`origin/main` `d6ad8c4`（PR #40 CI 全绿合入）；本阶段为 **100% 纯主机 / 离线高价值闭环，零实机触碰**——严格保持 `v61` 内核与双静音镜像冻结不变（`d967ccfe` / `ef9c7840`，零 `drivers/` 改动）、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷、3 份 `v59` 白天签收包与六大封存锚点原封不动、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机停放核验与白天重插/签收就绪度（零盲重试）
- **实机停放确认**：继续严格维持 Phase 79/80 硬止损停放（零 `fastboot`/`usb-attach`/`adb reboot`/OS 写入）；只读多信号核验确认尚无物理重插（`IOAccessoryManager Port-USB-C@6 ConnectionCount=1212`，自 `03:07 CST` ABL 自动回退以来 `+0`；原生 Android 干净闲置在线，有线 ADB `b0f5da20`，Phase 80 门禁实测返回 `safe_for_fastboot_without_replug=false` / `recommended_action="physical_replug_required"`，主机零残留设备进程）。
- **全部 5 份就绪镜像纯主机离线门禁全绿**：
  - 3 份 `v59` 白天在场签收包（`next-fix-1215-v59-attended` `091c08673acb`、`next-fix-1215-v59-cam-attended` `eaa7c058ba14`、`next-fix-1215-v59-o2-attended` `cd0db999515c`）经 `daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` 均严格强制拦截 **`rc=2`**（无人值守绝不误启）；
  - 2 份 `v61` 静音待跑包（`phase78-v61-tier2-silent` `d967ccfe3122`、`phase79-v61-default-silent` `ef9c784021cf`）经 `daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` 全绿 **`rc=0`**；
  - `post-replug-orchestrator.py --preset v61-du176-default --dry-run` 全绿 **`rc=0`**（`offline_preflight.ok=true`，`handoff_consistency` 全部匹配），白天完成 **1× 前面板 USB-C 物理重插** 后即可一条命令直跑收口 `DU-176` / `DU-334` / `DU-352`，或直接执行 5 分钟在场签收（`PARK-02` + `M4`）。

### 2. 纯主机工程与审计交付一览（全部 `HOST_VERIFIED`）

| 目标 | 变更范围 | 结论与验证证据 |
| --- | --- | --- |
| **目标 1：10 份高频 `userland/` 日用核心源码静态与 ASan/UBSan 深度审计** | `userland/ZizhanAudioWakeSync.h`、`userland/ZizhanAudioPlugIn.c`、`userland/touch.c`、`userland/zizhan-keychain18.h`、`userland/zizhan-photos-mtl-limits18.h` 及对应主机单测 | 逐文件完成 Clang Static Analyzer（`arm64-apple-ios18.0`）、`-Wall -Wextra -Werror` 与逐路径并发/生命周期审计：**5 份确认为 `CLEAN`**（`zizhan-audio-session18.h`、`bt_compat18.c`、`wifi-service18.m`、`sleepserver.m`、`zizhan-sw-avmux18.h`，绝不硬凑风格改动）；**在其余 5 份文件中定位并根治 12 处确凿缺陷**（无锁音频时钟发布竞态与无符号回绕、HAL 引用计数下溢/空指针/`Float64->uint64_t` UB/短映射泄漏、HID 服务失败路径 CF+堆+`dispatch_queue_t` 泄漏与 ALS 溢出 UB、软钥匙串 `>=128 B` 长属性静默清空碰撞与 `704 B` 持久引用截断失败、Metal/Photos 5 套共享 Swizzle 跳板子类 `[super ...]` 无限栈溢出递归）。全部补齐 ASan/UBSan 回归单测并离线预编 4K 签名 `$ZIZHAN_SRC/work/phase81-prebuild/libpong-ui18.dylib`（`bc7d8685`, `ABI_EXPORTS_IDENTICAL`, **严禁刷入设备**）。 |
| **目标 2：4 份白天在场签收与安全刷机主机脚本深度审计** | `tools/zizhan/mac/os-trial-edit.py`、`tools/zizhan/mac/install_pinned.py`、`tools/zizhan/tests/os-trial-idempotency.py`、`tools/zizhan/tests/phase65-audit.py` | **`build-m4-dualboot.py` 与 `obs11-camera-grader.py` 确认为 `CLEAN`**（`build-m4-dualboot.py` 4/4、`obs11-camera-grader.py` 7/7、Phase 65/66 全绿）；**在 `os-trial-edit.py` 与 `install_pinned.py` 定位并根治 6 处确凿原子性/回退/防误写缺陷**：① 修复 `--reinstall` 回退旧 trial（如 `v89 -> v88`）未传 `--full` 时误沿用旧 `resume-install.json` `OS:*` 哈希导致跳过全部 OS 块只改写 `SHNGROOT` manifest 的严重回退缺口（新增 `prepare_reinstall_state()` 自动相对现役 trial 做精确增量差量或安全全量重刷并置 `manifest=False`，同步补齐封存锚点校验）；② `install_pinned.py` 在写脏块前先行原子落盘 `state['manifest']=False`，防中断后误标已同步，并补齐非 dict layout / `--spacer-gib <= 0` / 缺 `image` 友错；③ `os-trial-edit.py` 全部关键 JSON 与 `run-daily-10.sh` 改为临时文件原子 `os.replace`（保留权限并校验 3 项 `export` 全部命中）、`chunk_hashes()` 拒绝截断镜像、`validate_target_root_file()` 追加保护 19.4 GiB 回退根物理 `base` 偏移、`ACTIVE_DEVICE_WRITERS` 覆盖现代波次脚本与编排器、`--reinstall --dry-run` 校验目标 trial 完整性。 |

---

## 二、目标 1：10 份核心 `userland/` 逐文件审计结论

| # | 文件 | 结论 | 根治缺陷与回归验证 |
| --- | --- | --- | --- |
| 1 | `userland/ZizhanAudioWakeSync.h` | **修复 2 处真实缺陷** | ① `zizhan_audio_hal_try_rebase_clock_newer()` 原先在更新 `zero_origin`/`clock_initialized`/`zero_seed` 之前就 CAS 发布偶数 `clock_out_seq`，并发 `GetZeroTimeStamp` / `DoIOOperation` 可读到新 `seq` 配旧 `zero_origin` 导致写游标卡死；改用 `clock_out_seq` bit 0 奇数位锁存发布期间状态，并在读侧补齐有界稳定等待/序列读；② `zizhan_audio_hal_reconcile_write_cursor()` 中 `cursor + frames <= written` 改写为无回绕形式 `(uint64_t)frames <= written && cursor <= written - (uint64_t)frames`。回归：`tools/zizhan/tests/zizhan-audio-plugin.py` 新增 Test 8 并发大跨度 `zero_origin` 跌落（`500000 -> 480`）+ `UINT64_MAX - 100` 回绕 ASan/UBSan 全绿。 |
| 2 | `userland/ZizhanAudioPlugIn.c` | **修复 3 处真实缺陷** | ① `Release()` TOCTOU `load + fetch_sub` 在并发减至 0 时可下溢为 `UINT_MAX`，改为与 `RemoveDeviceClient()` 一致的 CAS 循环；② `setPropertyData()` 补齐 `if (!data)` 空指针保护；③ `DoIOOperation()` 对 `info->mOutputTime.mSampleTime` 先校验 `isfinite && > 0.0` 再转 `uint64_t` 消除负值/NaN UB，且 `mapType()` 在 `size < minimum` 时立即 `IOConnectUnmapMemory64` 防可选捕获映射泄漏。回归：`zizhan-audio-plugin.py` 协议检查 + `arm64-apple-ios18.0 -Wall -Wextra -Werror` bundle 编译 PASS。 |
| 3 | `userland/zizhan-audio-session18.h` | **`CLEAN`** | 纯无状态策略函数，空指针/边界完备；`zizhan-audio-session18.py` ASan/UBSan PASS。 |
| 4 | `userland/bt_compat18.c` | **`CLEAN`** | 核验虚拟 H4 双锁状态机、HCI 过滤与 interpose 路径，Clang Static Analyzer 3 条告警逐一核实均不可达或良性，无真实缺陷；`perf02a-p0-wins.py` + `bt-virt-open.py` PASS。 |
| 5 | `userland/wifi-service18.m` | **`CLEAN`** | Clang Static Analyzer（ARC）0 告警；`SCDynamicStore` 会话、socket FD 与 `CFBridgingRelease` 所有路径平衡；`phase61-audit.py` PASS。 |
| 6 | `userland/touch.c` | **修复 3 处真实缺陷** | ① `make_service()` 早期分配失败路径（`!made/!properties/...` 与 `!pairs`）完整释放已分配堆内存与 CF 对象，将 Clang Static Analyzer 告警由 5 清零至 0；② `input_thread`/`buttons_thread`/`sensors_thread` 补齐 `dispatch_queue_create()` `+1` 对象 `dispatch_release(q)` 及空检查，消除非 ARC C 队列泄漏；③ `ZIZHAN_SENSOR_LIGHT` 改用无符号 `((uint32_t)ml + 500u) / 1000u` 消除大光强有符号加法溢出 UB。回归：`stock-camera18.py`（含 `arm64-apple-ios18.0 -Werror` 编译 `touch.c`）3/3 PASS。 |
| 7 | `userland/sleepserver.m` | **`CLEAN`** | 唯一 Static Analyzer 告警（`rawAlloc`）已核实为跨 `objc_msgSend(initWithMachServiceName:)` 所有权转移误报（Phase 61 已验证），无真实缺陷。 |
| 8 | `userland/zizhan-keychain18.h` | **修复 2 处真实缺陷** | ① `CFStringGetCString()` 在属性 UTF-8 长度 `>= 128 B`（如长 OAuth/CloudKit `svce`/`acct`/`agrp`）或 `704 B` `v_PersistentRef` 回写 `kbuf[704]` 时静默失败留空串导致不同条目碰撞覆盖；新增 `zizhan_kc_copy_utf8_trunc()` 基于 `CFStringGetBytes()` 按合法 UTF-8 字符边界安全截断，并将 `kbuf` 扩至 `705 B` 保障 `704 B` 持久引用无损回环；② `zizhan_kc_strip_non_plist()` 在 `CFDictionaryRemoveValue` 前跳过空键。回归：`zizhan-keychain18.c` 新增 `>=128 B` 长 ASCII/CJK 键防碰撞与 `704 B` 持久引用回环 ASan/UBSan PASS。 |
| 9 | `userland/zizhan-sw-avmux18.h` | **`CLEAN`** | 零告警、帧间隔/采样限额与 `tkhd` 16.16 定点矩阵边界安全；`sw-avmux18.py` ASan/UBSan PASS。 |
| 10 | `userland/zizhan-photos-mtl-limits18.h` | **修复 2 处真实缺陷** | ① 全部 5 套 Metal/Photos ObjC Swizzle 表（`limits`/`architecture`/`recommendedMaxWorkingSetSize`/`maxBufferLength`/`maxThreadgroupMemoryLength`）原先共享单一 C 跳板按 `object_getClass(self)` 查表，当基类与子类同时被 hook 且子类调用 `[super ...]` 时必然重入子类 `orig_imp` 触发无限栈溢出递归；重构为每槽位独立静态 O(1) 跳板（`ZIZHAN_MTL_DEFINE_SLOT_TRAMPOLINES`，保留 `zizhan_photos_mtl_device_limits_imp` 兼容包装供 `ui_compat18.c` 调用）；② `architecture` 跳板复用已取 `cur` 避免 fallback 为 `nil` 时二次调用 `orig`，`zizhan_mtl_hook_workset_class` 将 `class_addMethod` 纳入 `g_zizhan_mtl_ws_lock` 消除并发竞态。回归：`photos-mtl-limits.c` 新增 5 选择器 `objc_msgSendSuper` 跨层调用 ASan/UBSan 单测（修复前必栈溢出，修复后全绿）PASS。 |

- **离线预编（未刷入设备）**：`$ZIZHAN_SRC/work/phase81-prebuild/libpong-ui18.dylib`（`590,816 B`，SHA-256 `bc7d8685ad1e0c023d79ce62678773429bfba5d86692dd453c7e4658698c2173`，`arm64-apple-ios18.0 -Wall -Wextra -Werror` 0 告警，`page_size=4096`，`codesign --verify --strict` PASS，`nm -gU` 与机内现役 `503b67836569` 100% `ABI_EXPORTS_IDENTICAL`，`os-trial-edit.py --ui-prebuilt ... --dry-run` `ok=true`；**严禁刷入设备**，机内 OS 窗口 `fix-phase66-audit-v88-64g` 原封不动）。

---

## 三、目标 2：4 份在场签收与刷机主机脚本审计结论

- `tools/zizhan/mac/build-m4-dualboot.py` — **`CLEAN`**（Android Boot v4 校验、PE32+ ARM64 校验、原子写入、路径穿越防线与 Route 1/2 复检完整；`tools/zizhan/tests/build-m4-dualboot.py` 4/4 + `phase65-audit.py` PASS）。
- `tools/zizhan/mac/obs11-camera-grader.py` — **`CLEAN`**（暗/亮场景分层、有限浮点校验、NaN/bool/缺图防线完整；`tools/zizhan/tests/obs11-camera-grader.py` 7/7 + `phase66-audit.py` PASS）。
- `tools/zizhan/mac/os-trial-edit.py` — **修复 4 处真实缺陷（`HOST_VERIFIED`）**：
  1. 新增 `prepare_reinstall_state()` 修复 `--reinstall` 回退旧 trial 时沿用旧 `OS:*` 哈希导致 0 块写入却覆写 `SHNGROOT` manifest 的严重缺陷，并在 `--reinstall` 补齐 `check_sealed_anchors()` 与目录检查；
  2. `chunk_hashes()` 补齐短读检查（截断镜像立即抛 `ValueError`）；
  3. 全部 `ufs-layout.json` / `resume-install.json` / `prepared-only.json` 与 `run-daily-10.sh` 升级为 `_atomic_write_text()` 原子替换（保留 `0755` 权限），`activate()` 用 `re.subn` 强制验证 3 项 `export` 全部精确命中；
  4. `validate_target_root_file()` 追加拒绝保护回退根物理 `base == 113987584 * 4096`，`ACTIVE_DEVICE_WRITERS` 覆盖 `post-replug-orchestrator.py` / `run-wave-` / `run-soak60.py` / `usb-attach.py`，`--reinstall --dry-run` 校验目标 trial 文件完整性。回归：`tools/zizhan/tests/os-trial-idempotency.py` **12/12 PASS**。
- `tools/zizhan/mac/install_pinned.py` — **修复 2 处真实缺陷（`HOST_VERIFIED`）**：
  1. 在写入首个脏块前先行原子落盘 `state['manifest'] = False`，防止中途失败后 `state.json` 误标 manifest 同步；
  2. 补齐非 dict 顶层 layout JSON 检查、`--spacer-gib <= 0` 拒绝与缺失 `w['image']` 友好退出。回归：`tools/zizhan/tests/phase65-audit.py` **10/10 PASS**。

---

## 四、全量本地主机门禁与下一步

- **主机门禁（全部实跑通过，零 `drivers/` 改动）**：
  - 新增/更新单测：`zizhan-audio-plugin.py`、`zizhan-keychain18.py`、`photos-proc-match.py`（含 `photos-mtl-limits.c`）、`phase64-audit.py`、`stock-camera18.py`（3/3）、`os-trial-idempotency.py`（12/12）、`phase65-audit.py`（10/10）、`phase66-audit.py`（7/7）、`build-m4-dualboot.py`（4/4）、`obs11-camera-grader.py`（7/7）、`boot-packaging-guards.py`（11/11）；
  - 全量总套件：`check-display-host.py --cc clang`、`check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`、`check-daily-use-host.py`、`repo-hygiene.py`、`porting-record.py check --base origin/main` 与隐私零泄露扫描全绿；
  - 5 份就绪镜像离线校验 + `post-replug-orchestrator.py --preset v61-du176-default --dry-run` 全绿。
- **下一步**：
  1. 白天 **1× 物理重插** Mac Studio 前面板 USB-C 数据线；
  2. 重插后执行 `python3 tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default --run --confirm-replugged` 闭环 `DU-176` / `DU-334` / `DU-352`，或直接按 [待人工清单](HUMAN_CHECKLIST.md) 完成 `v59` 白天 5 分钟在场签收（`PARK-02` + `M4`）。
