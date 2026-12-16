# Phase 84 报告：前面板 USB-C `NO_FASTBOOT` 22 轮全量取证分析、USB/引导工具链与三大核心判据门禁脚本深度审计

日期：2026-12-16（UTC+8）  
基线：`origin/main` `3c4c537`（PR #43 CI `4/4` 全绿合入）；本阶段为 **100% 纯主机 / 离线高价值闭环，零实机触碰**——严格保持 `v61` 内核与双静音镜像冻结不变（`d967ccfe` / `ef9c7840`，零 `drivers/` 改动）、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷、`work/phase83-prebuild/` 与 3 份 `v59` 白天签收包及六大封存锚点原封不动、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机停放核验（只读复验，零盲重试）
- **多信号停放确认**：继续严格维持 Phase 79–83 硬止损停放（零 `fastboot`/`usb-attach`/`adb reboot`/`usbkick`/OS 写入）；只读运行 `lan-rescue.py --auto-uptime --check-wired-adb preflight-host` 确认尚无物理重插（`IOAccessoryManager Port-USB-C@6 ConnectionCount=1212`，较 `03:07 CST` `+0`；`Port-USB-C@5 ConnectionCount=346`；原生 Android 持续空载待机；Phase 80 门禁稳定锁定 `safe_for_fastboot_without_replug=false` / `recommended_action="physical_replug_required"` / `consecutive_no_fastboot_count=2`，`handoff_consistency 50/50 PASS`）。
- **诚实状态边界**：`DU-176` 维持 `IN_PROGRESS`，`DU-334`/`DU-352` 维持 `TODO`，实机波次严格停放待 1× 前面板 USB-C 物理重插，`v59` 白天在场签收包原封不动。

### 2. 纯主机离线闭环交付一览（全部 `HOST_VERIFIED`）

| 目标 | 变更/产物范围 | 结论与验证证据 |
| --- | --- | --- |
| **目标 1a：前面板 USB-C `NO_FASTBOOT` 22 轮全量脱敏取证研究** | [2026-12-16-front-usbc-no-fastboot-forensics.md](../research/2026-12-16-front-usbc-no-fastboot-forensics.md) | 只读解析 2026-12-14–16 完整 22 份原始 `usb-attach-*.json` 与 `post-abl-usb-audit.txt`：① `18/22` PASS（`81.8%`）vs `4/22` `NO_FASTBOOT`（`18.2%`，#12/#15/#21/#22），纠偏早期手写台账并定案 `kicks=0/1/2` 真实分布为 `4/10/4`；② 全部 14 次 `usbkick` 恢复 PASS 均在返回后 **`12–37 ms`（中位 `34 ms`）**即时枚举，后续 50 s 等待恢复率 `0%`；③ 3/4 次 `NO_FASTBOOT` 占据全 22 轮 `pre_reset_to_reboot_s` 最低 3 位（`2.767–2.882 s` < PASS 最小值 `2.892 s`）；④ 轮次 `1–11` `11/11`（`100%`）、单次孤立失败 `--force recover-usb` `2/2`（`100%`）自愈，但第 `21–22` 轮越过软件恢复边界；⑤ 排除 `uptime_s` / 电池温度 / 波次间隔伪因子，明确宿主机桌面进程争抢导致 ABL 自动回退 `+2` 计数器跳变规律，给出分层缓解建议。 |
| **目标 1b：USB / 引导入口工具链深度审计与加固** | `usb-attach.py`、`lan-rescue.py`、`usbkick.sh`、`boot.sh`、`cycle.sh` 及对应单测 | 修复 11 处真实缺陷与观测缺口：`usb-attach.py` 收尾原子落盘纯本机只读 `post_front_usbc_*` 快照 + `fsync` + `_env_float` 拒 `NaN/inf` + `collect_cooldown_advisory` 尊重 `ZIZHAN_DISABLE_LAN_RESCUE=1`；`lan-rescue.py` 对 `NO_FASTBOOT` 断开态退出采集的 `post_run` 快照叠加 `+2` ABL 自动回退开销（防误放行）并支持换口回退基线；`boot.sh` 修复 `reasons` 列表打印 `None` 与不可重试错误（`WRONG_PRODUCT`/`AMBIGUOUS_FASTBOOT`/`USB_HOST_LINK_DOWN`）防盲目 LAN 重启；`usbkick.sh` 校验 `PHONE_VID` + `mktemp` + 无尾换行兼容；`cycle.sh` 优先工作区 `USBKICK_SH` + 校验 `ZIZHAN_USB_OFF_AT` + `mktemp` 清理 `/tmp` logfs 镜像。 |
| **目标 2：核心真判据与在场签收门禁三大脚本深度审计** | `zizhan-klog-doctor.py`、`zizhan-crash-triage.py`、`zizhan-pre-attended-smoke.py` 及对应单测 | 逐行审计总计 ~274 KB 门禁代码，共根治 **30 处确凿缺陷**（`klog-doctor` 6 处、`crash-triage` 15 处、`pre-attended-smoke` 9 处，含 **P0 假阻断修复**：`evaluate_klog_gate()` 原未排除 `analyticsd`/`audioanalyticsd` 非阻断遥测崩溃致健康日志误判 `BLOCK`），全量补齐离线回归单测并跑通 `check-infra-app-host.py`（5/5 套件全绿）与 `check-daily-use-host.py`。 |

---

## 二、目标 1b：USB / 引导入口工具链修复明细（`HOST_VERIFIED`）

1. **`tools/zizhan/mac/usb-attach.py`（4 处修复）**：
   - 新增零网络、零设备触碰、有界（`4 s`）只读 `collect_front_usbc_snapshot()`（`ioreg -r -c IOPort -a`），收尾 `finally` 原子落盘 `post_front_usbc_connected` / `post_front_usbc_active_ports` / `post_front_usbc_connection_counts` 并补齐 `os.fsync()`；
   - `_env_float()` 增加 `math.isfinite()` 拒绝 `inf`/`nan`；
   - `collect_cooldown_advisory()` 尊重 `ZIZHAN_DISABLE_LAN_RESCUE=1` 避免离线/测试环境发 LAN 请求；
   - `build_recovery_summary()` 仅采信 `returncode in (0, None)` 的 `usbkick` 完成时间戳。
2. **`tools/zizhan/mac/lan-rescue.py`（1 处关键协同防误放行修复）**：
   - 结合 `post-abl-usb-audit.txt` 实证：当 `usb-attach.py` 于 `NO_FASTBOOT` 断开态退出（`post_front_usbc_connected=False`），15 分钟后 ABL 自动回退 Android 仍会自然产生 `+2`（`1210 -> 1212`）计数器跳变。在 `assess_usb_cooldown()` 中对 `post_front_usbc_connected is False` 叠加 `PRE_ENTRY_NO_FASTBOOT_SOFT_OVERHEAD (+2)`（总阈值 `+4`），防止 ABL 自动回退误骗过 `post_run` 重插门禁；同时当 `post_front_usbc_active_ports` 为空时回退取 `cooldown_advisory.front_usbc_active_ports` 以保留拔插换口即时放行能力。
3. **`tools/zizhan/mac/boot.sh`（3 处修复）**：
   - 修复 cooldown 告警打印 `cd.get('reason')` 对真实 `lan-rescue.py` `reasons` 列表输出 `None` 的缺陷（保留 legacy `reason` 兼容）；
   - 对 `WRONG_PRODUCT` / `AMBIGUOUS_FASTBOOT` / `USB_HOST_LINK_DOWN` 等不可重试错误直接 fail-closed 返回 2，不盲目发起 LAN `reboot`；
   - 规范 `$ASK` 写入与 `$SCRIPT_DIR/fastboot-boot.sh` 优先解析。
4. **`tools/zizhan/mac/usbkick.sh`（3 处修复）**：校验 `PHONE_VID` 为合法 4 位十六进制（否则返回 2）；`save_port()` 改用 `mktemp` 消除预测临时文件竞态；`kick()` 初始化局部变量并兼容无尾换行的 `phone-port.txt`。
5. **`tools/zizhan/mac/cycle.sh`（3 处修复）**：解析 `USBKICK_SH` 优先当前 `$REPO_ROOT/tools/zizhan/mac/usbkick.sh`（消除 worktree 误调封存旧版 `$S/usbkick.sh`）；入口校验 `ZIZHAN_USB_OFF_AT` 为非负整数；将 `/tmp/logfs-$RUN.img` 改为 `mktemp` 并在 `restore_usb_on_exit` trap 中自动清理。

---

## 三、目标 2：三大核心判据与门禁脚本深度审计修复明细（`HOST_VERIFIED`）

1. **`tools/zizhan/mac/zizhan-klog-doctor.py`（6 处修复，`32/32 PASS`）**：
   - 保留 `window_64m_near_oom` 并新增全槽位 `window_near_oom`（检出 Phase 77 `Maps` `127/128 MiB` 与 `v61` 双 `256 MiB` `slots 3-4` 近顶窗口）；
   - 统一全量统计 `native-metal: OutOfMemory(Device)`（修复存在带前缀 OOM 时跳过无前缀 OOM 的漏计）；
   - 新增 `scrub_json_obj()` 仅递归脱敏字符串叶值 + `allow_nan=False`，避免 `scrub_text(json.dumps(...))` 篡改 JSON 键名或破坏语法；
   - `slpi_errors` 排除 `error=none`/`err=0` 假阳性；`cm_acc/gyr/mag/dm` 统一限定 `ZIZHAN_COMPAT_SENSORS(?:40_P1)?:` 前缀防非 CoreMotion 行串扰；
   - `ZIZHAN_THERMAL` 合并 `summary` 与 `sample` 峰值防漏报末窗尖峰；非法 CLI 正则友好退出 `2`。
2. **`tools/zizhan/mac/zizhan-crash-triage.py`（15 处修复，`14/14 PASS`）**：
   - `MachOImageInfo` 扩展多代码段识别（`__TEXT_EXEC`/`__KLD`/`__PLK_TEXT_EXEC`/`__PRELINK_TEXT`）修复真实 XNU ARM64 内核 `lookup_symtab` 100% 失灵；先读 4 B 魔数并检验 `is_file()` 防 FIFO 阻塞与非 Mach-O 大文件整读；
   - `AdaptiveSymbolizer` 修复 `pc=0x0` 空指针伪造 `app + 0x0`、低于滑移基址误判 DSC、`usedImages` 非零 size 越界回退、`.dscsym-index.json` 路径穿越与坏结构崩溃，以及 `llvm-symbolizer`/`atos`/`ipsw` 非 UTF-8 输出未捕获异常；
   - `parse_ips_file` 全面加固非 dict/null/`NaN`/`bool` 畸形 JSON、BOM 头与 `bug_type=210` 非标准 Panic 兜底，限定仅 `EXC_BAD_ACCESS`/`SIGSEGV`/`SIGBUS` 提取 `fault_addr`；
   - `parse_log_crashes` 向前扫 `4096 B` 提取真实多行 `0058` `PMRD_HANG_*` 并按下一 `panic(` 截断；`launchd_sig_re` 兼容无微秒时间戳并保留 Phase 76/77 `Maps` `VectorKit received null buffer from Metal` 尾注；`jet_re` 补齐 `UIKitApplication:*[...]` 应用 Jetsam 解析；优化 ObjC 异常引号/滑移优先级及信号映射；
   - 归类与退出码收敛：补入 `audioanalyticsd`/`awdd` 遥测白名单、防 `TelemetryBG` 被下游家族覆盖、`SError` 严格限定内核/硬件上下文防 `+0x2184`/`LEVEL2` 误报、`AudioDaemonSilent` 优先于 `AudioBT`、更新 Metal OOM 指引至 `v61` 双 `256 MiB slots 3-4`、新增 `blocking_crash_count`/`telemetry_bg_crash_count` 并使 `--fail-on-crash` 按阻断崩溃判定、递归 `scrub_json_obj` + `--proc` 正则校验 + 目录扫描补齐 `.klog`。
3. **`tools/zizhan/mac/zizhan-pre-attended-smoke.py`（9 处修复，`13/13 PASS`）**：
   - **P0 假阻断修复**：`evaluate_klog_gate()` 过滤非阻断 `TELEMETRY_BG_CRASH`（含 `analyticsd`/`audioanalyticsd`/`awdd`/`osanalyticshelper`），与 `klog-doctor` 及 `zctl.py` 口径 100% 统一，健康日志不再被误判 `BLOCK`；同步在 `triage_summary` 输出 `blocking_crash_count`/`telemetry_bg_crash_count`；
   - `run_live_smoke()` 统一用 `_extract_current_boot_console()` 切分最新冷启边界防前次冷启日志串扰；`--allow-daemon-crash` 同步匹配 `bundle_id`；
   - `silence_invariant` 扩展覆盖 `zizhan_user_present` / `zizhan_tone_x` / 任意非零 `zizhan_audio_attended`，且非静音态同步拒绝 `open_url` / `app_smoke` / `safari_cold_stress`；
   - `SmokeHttpClient` 与 `run_live_smoke()` 加固非 dict JSON、`HTTPError.close()` 防句柄泄漏、`_safe_int` 拦截 `None`/`NaN`/`inf`/`bool` 与坏 `X-Zizhan-*-Seq` 头、IPv6 `[::1]` 拆分、`/beacon` 过滤非有限浮点、`Range` 严格校验返回 416、`evaluate_daily02_klog` 取最大 `errors=`、`evaluate_vrr_klog` 排除 `120<->60 Hz` 横幅与 `errors=0`、CLI 参数范围/正则校验、`discover_host(..., port=args.port)` 及 `scrub_json_obj(..., allow_nan=False)`。

---

## 四、全量门禁验证与下一步

- **主机全量门禁（全部实跑通过，零 `drivers/` 改动）**：
  - `usb-attach.py`、`usbkick-companion.py`、`lan-rescue.py`、`boot-packaging-guards.py`；
  - `check-infra-app-host.py`（5/5：`zizhan-klog-doctor.py` 32/32、`zizhan-crash-triage.py` 14/14、`zizhan-pre-attended-smoke.py` 13/13、`zizhan-telemetry-snap.py` 3/3、`zizhan-ipa-compat.py` 14/14）；
  - `check-display-host.py --cc clang`、`check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`、`check-daily-use-host.py`、`repo-hygiene.py`、`porting-record.py check --base origin/main`、`post-replug-orchestrator.py --preset v61-du176-default --dry-run`（`rc=0`，`v61` 双静音镜像 SHA-256 `d967ccfe`/`ef9c7840` 不变、`handoff_consistency` PASS）及全量改动隐私零泄露扫描。
- **下一步**：
  1. 白天 **1× 物理重插** Mac Studio 前面板 USB-C 数据线；
  2. 重插后运行 `python3 tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default --run --confirm-replugged` 实机闭环 `DU-176` / `DU-334` / `DU-352`（或先完成 `v59` 5 分钟白天在场签收 `PARK-02` + `M4`）。
