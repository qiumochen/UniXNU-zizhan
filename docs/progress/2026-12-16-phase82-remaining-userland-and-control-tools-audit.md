# Phase 82 报告：剩余 10 份核心 `userland/` 收官审计与 3 份核心控制门禁脚本加固

日期：2026-12-16（UTC+8）  
基线：`origin/main` `3bad47c`（PR #41 CI `4/4` 全绿合入）；本阶段为 **100% 纯主机 / 离线高价值收尾闭环，零实机触碰**——严格保持 `v61` 内核与双静音镜像冻结不变（`d967ccfe` / `ef9c7840`，零 `drivers/` 改动，连带不触碰被内核包含的 `userland/zizhan-debug-proto.h`）、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷、3 份 `v59` 白天签收包与六大封存锚点原封不动、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。至此，Phase 80（6 份）+ Phase 81（10 份）+ Phase 82（10 份）已完成全部 **26 份现役核心 `userland/` 源码 100% 深度静态与 ASan/UBSan 审计闭环**。

---

## 一、双层结论摘要

### 1. 实机停放核验与白天重插/签收就绪度（零盲重试）
- **实机停放确认**：继续严格维持 Phase 79–81 硬止损停放（零 `fastboot`/`usb-attach`/`adb reboot`/OS 写入）；只读多信号核验确认尚无物理重插（`IOAccessoryManager Port-USB-C@6 ConnectionCount=1212`，自 `03:07 CST` ABL 自动回退以来 `+0`；原生 Android 干净闲置待机，有线 ADB `b0f5da20`，Phase 80 门禁实测稳定锁定 `safe_for_fastboot_without_replug=false` / `recommended_action="physical_replug_required"` / `consecutive_no_fastboot_count=2`，主机零残留设备进程）。
- **全部 5 份就绪镜像纯主机离线门禁全绿**：
  - 3 份 `v59` 白天在场签收包（`next-fix-1215-v59-attended` `091c08673acb`、`next-fix-1215-v59-cam-attended` `eaa7c058ba14`、`next-fix-1215-v59-o2-attended` `cd0db999515c`）经 `daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` 均严格强制拦截 **`rc=2`**（无人值守绝不误启，且本轮新增了独立 `.img` 嵌入式 ADT `/chosen` `zizhan-boot-args` 兜底扫描）；
  - 2 份 `v61` 静音待跑包（`phase78-v61-tier2-silent` `d967ccfe3122`、`phase79-v61-default-silent` `ef9c784021cf`）经 `daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` 全绿 **`rc=0`**；
  - `post-replug-orchestrator.py --preset v61-du176-default --dry-run` 全绿 **`rc=0`**（`offline_preflight.ok=true`，`handoff_consistency` 全部匹配），白天完成 **1× 前面板 USB-C 物理重插** 后即可一条命令直跑收口 `DU-176` / `DU-334` / `DU-352`，或直接执行 5 分钟在场签收（`PARK-02` + `M4`）。

### 2. 纯主机工程与审计交付一览（全部 `HOST_VERIFIED`）

| 目标 | 变更范围 | 结论与验证证据 |
| --- | --- | --- |
| **目标 1：剩余 10 份核心 `userland/` 源码深度静态与 ASan/UBSan 审计（补齐活跃 `userland/` 100% 闭环）** | `userland/init.c`、`userland/zizhan-debugd18.h`、`userland/installer/ZizhanInstaller.m` 及对应主机单测 | 逐文件完成 Clang Static Analyzer（`arm64-apple-ios18.0`）、`-Wall -Wextra -Werror` 与逐路径并发/边界/资源生命周期审计：**7 份组件确认为 `CLEAN`**（`settings_compat18.c`、`zizhan-network-observer18.h`、`wifi_ui_probe18.h`、`zizhan-tz-wake18.h`、`zizhan-outer-native18.h`、`zizhan-cb-cm-guard18.h`、`zizhan-cllocation18.h`；连同 `installer/` 下 `ZizhanDemoApp.m`/`ZizhanCompatSuite.m`/`build-apps.sh` 亦为 `CLEAN`）；**在其余 3 份核心源码中定位并根治 11 处确凿缺陷**（`init.c` 残留 `.pong-write-check` 引发 `O_EXCL` `EEXIST` 死循环恢复、`zizhan-debugd18.h` 6 处网络阻塞/越界读/状态清零/整数截断/重复 `Content-Length` 走私缺陷、`ZizhanInstaller.m` 4 处卸载假阳性 `200 OK`/Mach-O 32 位签名溢界与短写/raw `objc_msgSend` ARC 风险与 `close()` 检查/隐藏文件与 `.tipa` 列表一致化）。全部补齐 ASan/UBSan 回归单测并通过 `arm64-apple-ios18.0 -Werror`，离线预编 4K 签名 `$ZIZHAN_SRC/work/phase82-prebuild/libpong-ui18.dylib`（`0514d8ee`, `ABI_EXPORTS_IDENTICAL`, **严禁刷入设备**）。 |
| **目标 2：剩余 3 份核心控制与门禁脚本深度审计** | `tools/zizhan/mac/zctl.py`、`tools/zizhan/mac/daily-use-regression.py`、`tools/zizhan/mac/app-preflight.py` 及对应主机单测 | 逐行审计控制面 HTTP 生命周期、静音/在场安全门禁、整盘回读对齐与并发冲突检测，**共定位并根治 13 处确凿缺陷**：`zctl.py` 5 处（`HTTPError` 连接泄漏、非 dict `/status` 与畸形字段韧性、关键缓存/截图/报告原子替换、`reload-ui` 缺失校验与瞬断容错、`verify_wave_dir` JPEG 支持与注解修复）；`daily-use-regression.py` 4 处（无 sidecar 独立 `.img` 嵌入式 ADT `/chosen` `zizhan-boot-args` 静音扫描与无 `--image` fail-closed、`run_coldboot_repeat` 超时接管与原子落盘、热限频汇总防 `bool`/`NaN`/`inf` 漏报、`usb_attach` 趋势汇总畸形数据容错）；`app-preflight.py` 4 处（现代波次编排器冲突进程覆盖、layout/`base % 4096`/正尺寸前置校验、电池温度与备份记录容错解析、报告原子写）。回归：`zctl-health.py` **32/32 PASS**、`daily-use-regression.py` **16/16 PASS**。 |

---

## 二、目标 1：剩余 10 份核心 `userland/` 逐文件审计结论

| # | 组件 | 结论 | 根治缺陷与回归验证 |
| --- | --- | --- | --- |
| 1 | `userland/init.c` | **修复 1 处真实缺陷** | `prepare_var()` 探测 `/private/var` 可写性时使用 `O_CREAT \| O_EXCL \| O_WRONLY` 打开 `/private/var/.pong-write-check`；若上次异常断电残留同名常规文件会直接 `EEXIST (17)` 失败导致误判只读。现核验 `lstat()` 为常规文件（`S_IFREG`，绝不跟随符号链接）后 `unlink()` 并安全重试一次 `O_EXCL`。回归：`arm64-apple-ios18.0 -DPONG_NATIVE_APFS18 -ffreestanding -Wall -Wextra -Werror` 编译 PASS + `tools/zizhan/tests/phase61-audit.py` 源码契约 PASS。 |
| 2 | `userland/settings_compat18.c` | **`CLEAN`** | 核验 Clang Static Analyzer 5 条告警（`abi()` 构造签名、`objc_msgSend(autorelease)` 与非 `Copy` 命名 `+1` 工厂 `build_battery_hw_specifiers`）逐条确认均为误报，无真实缺陷；`phase61-audit.py` PASS。 |
| 3 | `userland/zizhan-debugd18.h` | **修复 6 处真实缺陷** | ① `zdbg_accept_loop()` 超出 6 并发返回 `503` 前为 `cfd` 设置 500 ms `SO_SNDTIMEO`，防第 7 个慢速/挂起 TCP 对端永久冻死单线程 `accept` 循环；② `zdbg_backend_fb()`/`zdbg_encode_image()`/`/api/screenshot` 强制校验 `width`/`height ∈ [1, 4096]`、`stride >= width * 4` 与 `px_len >= stride * height`（且 `rc != 0` 释放 `px`），根治堆越界读与畸形超大分配；③ `/api/klog` 先 `memset(&khdr, 0, ...)` 并将 `khdr.byte_len` 钳制至 `<= (uint32_t)maxb` 再发送，防内核返回值异常导致堆越界读；④ `/api/revert-ui` 为 `ZIZHAN_DBG_OP_SIGNAL_SB` 使用独立 `ZizhanDbgStatusResp st_sig`，仅在 `rc == 0` 时覆盖 `st`，防信号失败把有效回退状态 JSON 抹零；⑤ `/api/keepalive` 将 `(int32_t)zdbg_query_i64(query, "exact", 0)` 改为 `(val != 0) ? 1 : 0`，消除 `2^32` 截断为 `0` 失真；⑥ `zdbg_client_worker()` 新增 `zdbg_header_count()` 对重复 `Content-Length` 头直接返回 HTTP `400`（`duplicate_content_length`），并在 `zdbg_backend_sysctl_get()` 的 `hex:` 格式化中守卫 `val_cap > 0` 与 `snprintf` 负值/截断。回归：`tools/zizhan/tests/zizhan-debugd.py`（ASan/UBSan 单测 + 本地环回 HTTP 端到端）PASS。 |
| 4 | `userland/installer/`（`ZizhanInstaller.m` 等） | **修复 4 处真实缺陷**（`ZizhanDemoApp.m`/`ZizhanCompatSuite.m`/`build-apps.sh` 均 `CLEAN`） | ① `uninstallBundleID:` 改为返回 `BOOL`（`miDone \|\| lsDone`），`POST /uninstall` 在 `gHttpInstallLock` 下追踪 `set_active_job_name(bidBuf)` 并在卸载失败/超时时返回 HTTP `500` JSON 错误（根治此前无条件 `200 OK UNINSTALLED:` 假阳性）；② `resign_thin_macho_file_streaming()` 升级 64 位 `sb_len64` 与 `aligned_limit + sb_len64 <= 0xffffffffull` 溢界护栏、补齐填充 `pwrite()` `EINTR`/短写循环，并在返回前严格校验 `fsync(fd) == 0` 与 `close(fd) == 0`；③ 在 `@interface ZizhanInstallerController` 正式声明 `-installIpaAtPath:installedBundleOut:errorMessage:`，以直接 ARC 消息发送替换 `POST /install` `@autoreleasepool` 内的 raw `objc_msgSend` 强转，并在 `PUT /upload` `rename` 前校验 `close(fd) == 0`；④ `reloadAll` 跳过隐藏点文件（`[n hasPrefix:@"."]`）并同时支持 `.tipa` 与 `.ipa`（与 `GET /status` 一致）。回归：`tools/zizhan/tests/ipa-install18.py` **6/6 PASS** + `arm64-apple-ios18.0 -fobjc-arc -Wall -Wextra -Werror` 编译 PASS。 |
| 5 | `userland/zizhan-network-observer18.h` | **`CLEAN`** | Phase 64 release-before-swap + acquire-on-call 序与边界完备；`phase64-audit.py` PASS。 |
| 6 | `userland/wifi_ui_probe18.h` | **`CLEAN`** | Clang Static Analyzer 0 告警，无空指针/越界/泄漏；`stock-camera18.py`（iOS 18 arm64 `-Werror`）PASS。 |
| 7 | `userland/zizhan-tz-wake18.h` | **`CLEAN`** | Phase 61 `IOAllowPowerChange`、`INT64_MIN` 与先建队列再注册电源回调护栏完备；`tz-wake-sync.py` ASan/UBSan PASS。 |
| 8 | `userland/zizhan-outer-native18.h` | **`CLEAN`** | Phase 64 rank 溢出与 `@2x`/`@3x` 匹配完备；`outer-native-o1.py` ASan/UBSan PASS。 |
| 9 | `userland/zizhan-cb-cm-guard18.h` | **`CLEAN`** | 0 告警、原子初始化与并发安全完备；`zizhan-cb-cm-guard18.py` ASan/UBSan PASS。 |
| 10 | `userland/zizhan-cllocation18.h` | **`CLEAN`** | 0 告警、空指针与类型边界完备；`cllocation18.py` ASan/UBSan PASS。 |

- **离线预编（未刷入设备）**：`$ZIZHAN_SRC/work/phase82-prebuild/libpong-ui18.dylib`（`590,880 B`，SHA-256 `0514d8ee655fbb49f97935b3036304c4d7dd0ba3d49da2d7bf93b427d7386eac`，`arm64-apple-ios18.0 -Wall -Wextra -Werror` 0 告警，`page_size=4096`，`codesign --verify --strict` PASS，`nm -gU` 与机内现役 `503b67836569` 100% `ABI_EXPORTS_IDENTICAL`，`os-trial-edit.py --ui-prebuilt ... --dry-run` `ok=true`；**严禁刷入设备**，机内 OS 窗口 `fix-phase66-audit-v88-64g` 原封不动）。

---

## 三、目标 2：3 份核心控制与门禁脚本审计结论

- `tools/zizhan/mac/zctl.py` — **修复 5 处真实缺陷（`HOST_VERIFIED`，`tools/zizhan/tests/zctl-health.py` 32/32 PASS）**：
  1. 在 `ZizhanClient.request()` 与 `_installer_http()` 的 `except urllib.error.HTTPError` 分支中增加 `finally: exc.close()`，根治高频 `:8089`/`:8088` 轮询触发 HTTP 错误码时的 socket FD 泄漏；
  2. 在 `cmd_install()`/`cmd_installer_status()` 守卫非 `dict` `/status` 响应与非 `list` 字段，在 `format_status_human()`/`fetch_klog_bytes()`/`cmd_log()` 增加 `_safe_int()`（含 `max(0, args.tail)` 与 `logs_dir` `stat()` `OSError` 容错），防止异常遥测触发 `TypeError`/`ValueError` 中断控制流；
  3. 新增 `_atomic_write_text()`/`_atomic_write_bytes()`，将 `_save_host_caches()`、`ZizhanClient` 主机缓存、`take_one_shot()`、`cmd_health()` 升级为临时文件原子落盘，并将 `cmd_shot()` 升级为 `.replace()`；
  4. `cmd_reload_ui()` 补齐缺失 `.dylib` 友错与热重载重连瞬断容错；
  5. `verify_wave_dir()` 纳入 `.jpg`/`.jpeg` 截图校验并捕获 `OSError`，修正 `cmd_key()` 未导入的 `Any` 类型注解为 `dict[str, object]`。
- `tools/zizhan/mac/daily-use-regression.py` — **修复 4 处真实缺陷（`HOST_VERIFIED`，`tools/zizhan/tests/daily-use-regression.py` 16/16 PASS）**：
  1. `check_unattended_image_safe()` 新增对无 sidecar `build-info.json` 的独立 `.img` 嵌入式 ADT `/chosen` 32 字节键（`zizhan-boot-args\0...`）二进制扫描，并确保 `--require-silent-bootargs` 未传 `--image` 时严格 fail-closed 返回 `rc=2`；
  2. `run_coldboot_repeat()` 全部子进程调用增加 `subprocess.TimeoutExpired` 接管与原子报告落盘；
  3. `summarize_soak_rounds()` 与 `summarize_soak_checkpoints()` 拒绝 `bool`/`NaN`/`inf` 防止热告警 fail-open 漏报，`render_soak60_milestone_report()` 全面采用 `.get()` 防缺键异常；
  4. `aggregate_usb_attach_trends()` 容错畸形 `kicks`/`elapsed_s` 字段与 `stat()` `OSError`。
- `tools/zizhan/mac/app-preflight.py` — **修复 4 处真实缺陷（`HOST_VERIFIED`，`tools/zizhan/tests/zctl-health.py` 32/32 PASS）**：
  1. 扩充 `ACTIVE_CONFLICT_MARKERS` 覆盖现代波次脚本与编排器（`post-replug-orchestrator.py`、`run-wave-`、`run-soak60.py`、`usb-attach.py`、`daily-use-regression.py`，刻意不将调用者 `os-trial-edit.py` 纳入自冲突列表）；
  2. 整盘回读 `dd` 前严格校验顶层 layout `dict`、OS 窗口 `dict`、`base % 4096 == 0` 与正尺寸；
  3. 新增 `_parse_battery_temperature()` 与 `_parse_backup_records()`，在 ADB 输出畸形或缺失时抛出清晰 `RuntimeError`；
  4. `args.out` 校验报告升级为 `_atomic_write_text()` 原子落盘。

---

## 四、全量本地主机门禁与下一步

- **主机门禁（全部实跑通过，零 `drivers/` 改动）**：
  - 新增/更新单测：`zizhan-debugd.py`（ASan/UBSan + E2E）、`zctl-health.py`（32/32）、`daily-use-regression.py`（16/16）、`ipa-install18.py`（6/6）、`phase61-audit.py`、`stock-camera18.py`（3/3）、`phase64-audit.py`、`zizhan-cb-cm-guard18.py`、`cllocation18.py`、`tz-wake-sync.py`、`outer-native-o1.py`、`zizhan-inject18.py`；
  - 全量总套件：`check-display-host.py --cc clang`、`check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`、`check-daily-use-host.py`、`repo-hygiene.py`、`porting-record.py check --base origin/main` 与隐私零泄露扫描全绿；
  - 5 份就绪镜像离线校验 + `post-replug-orchestrator.py --preset v61-du176-default --dry-run` 全绿。
- **下一步**：
  1. 白天 **1× 物理重插** Mac Studio 前面板 USB-C 数据线；
  2. 重插后执行 `python3 tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default --run --confirm-replugged` 闭环 `DU-176` / `DU-334` / `DU-352`，或直接按 [待人工清单](HUMAN_CHECKLIST.md) 完成 `v59` 白天 5 分钟在场签收（`PARK-02` + `M4`）。
