# Phase 4 `INFRA-APP`：便携实时诊断/符号化一体机与本地第三方脱壳 IPA 自动化兼容性测试框架设计（2026-12-02）

- **基线提交**：`c9553c236823649c1e619f32cc00e4b4e92c57b3`（`origin/main`，已合入 Gate B 5.0：`U-04 Tier 2` `d83ebdc1`、XNU `0050` `494828cd` 与 `VPU-04` 1080p 双会话零拷贝硬解 `7b9cdecc`）
- **设计分支**：`wip/2026-12-02-infra-app-design`（泳道 C：纯只读工具链与用户态源码审计 + 可落地工程架构规格，零内核/驱动/现有脚本改动、零真机触碰）
- **审计范围**：
  1. 主机侧构建、轮次编排、日志解析、符号化与采证脚本：`tools/zizhan/mac/{cycle.sh,cycle-resume.sh,round.sh,pull-logfs.sh,klog.py,zlog.py,round-report.py,app-preflight.py,app-round-review.py,wifi-stage.py,frame-latency.py,zoom-cadence.py,tap-stall.py,sample-profile.py,dscsym.py,gsym.py,shot.py,shot-integrity.py,zctl.py,video8-collect.py,os-trial-edit.py,install_pinned.py}` 及 `tools/zizhan/mac/os-snippets/*`；
  2. 机内实时调试桥、崩溃捕获与第三方 IPA 安装链路：`userland/{init.c,ui_compat18.c,boot_snapshot18.c,zizhan-debug-proto.h,zizhan-debugd18.h,zizhan-app-diagnostic18.h,zizhan-oslog18.h,zizhan-ipa-install18.h}`、`userland/installer/{ZizhanInstaller.m,ZizhanCompatSuite.m,ZizhanDemoApp.m,build-apps.sh}`、`drivers/ArmDTPlatform/{ZizhanDebugBridge.h,ZizhanSleep.h}`、`drivers/PongAdreno/{PongAdrenoPlatform.cpp,PongAdrenoScanout.cpp}`、`drivers/PongWifi/PongWifiPlatform.cpp`、`drivers/PongPower/ZizhanVpuService.cpp` 以及 `patches/xnu-ipados18/{0001,0024,0029,0033,0047,0049}*`；
  3. 主机回归与 CI 边界：`.github/workflows/{porting-record.yml,daily-use-host.yml}`、`tools/zizhan/mac/check-daily-use-host.py`、`tools/zizhan/tests/{video8-collect.py,zizhan-debugd.py,ipa-install18.py}`。

---

## 0. 执行摘要与核心架构结论

1. **现状瓶颈定性**：
   - `tools/zizhan/mac/` 已有扎实的单点脚本（`klog.py` 无位翻转 4 MiB 双区落盘、`zctl.py` `:8089` 实时控制、`video8-collect.py` 采证完整性门禁、`ZizhanInstaller.app` v2 `<=12 GiB` 流式投递与 4K/16K 递归重签），但**缺少统一的机器可读诊断聚合层与第三方应用闭环测试层**。
   - 当前排障最耗时的五大手工痛点为：
     1. **日志碎片化与手工 A/B 抄表**：单轮 `1~2.2 MiB`（2 万～4 万行）`klog` 分散在 `zlog.py`、`round-report.py`、`wifi-stage.py`、`zoom-cadence.py` 四个互不兼容脚本中，且**完全缺失 VPU 硬解/硬编（`ZIZHAN_VPU_SERVICE` / `ZIZHAN_VT_BENCH18`）、平台深睡（`ZIZHAN_SLEEP: WOKE asleep_ms` / `cpu_off_fail`）、冷启动阶段耗时及 8 类零容忍红线的统一结构化输出與单变量 A/B 对比器**。
     2. **崩溃符号化覆盖不足 20%**：现有 `dscsym.py` 仅匹配 `Pong UI crash: ... exception=...` 单一格式，**无法解析** iOS 18 标准 `.ips` JSON v2、`0033` 的 `abort_with_payload`（`Pong UI crash: ... abort ns=...`）、`Zizhan App18 fatal signal=...` 以及内核 `panic` 回溯；同时不支持 `0x100000000..0x180000000` App 自有二进制/嵌套 `.dylib` 与 `22H374` `dyld_shared_cache` 的双地址空间自动分流符号化。
     3. **在线遥测缺少零开销一键聚合**：`backboardd` `:8089` 已原生开放 `/api/status`、白名单 `/api/sysctl`（覆盖 `vm.*`、`hw.*`、`kern.zizhan_*`、`kern.pong_*`）与双区 `/api/klog`，但尚无一体命令将内存/Jetsam 水位、电池/温控、Wi-Fi/GPU/VPU 状态与最新崩溃合成为单次无驻留快照。
     4. **第三方脱壳 IPA 缺少端到端自动化验证与兼容性台账**：`ZizhanInstaller.app` v2 支持 `:8088` `PUT /upload` 流式上传与 `MIInstallerClient` 递归补签，但尚无主机侧静态预检（`Info.plist` + 全量嵌套 Mach-O `cryptid` + `22H374` 私有框架/能力缺口扫描）、在线拉起存活/黑屏像素熵校验、自动崩溃归因与跨版本 `compat-matrix.json` 回归追踪器。
2. **核心工程原则**：
   - **纯主机 Python 3.12 标准库、零第三方依赖、零内核改动、零用户态源码改动**：全部新增能力通过 `zipfile`、`plistlib`、`struct`、`json`、`re`、`http.client`、`urllib`、`zlib`、`hashlib` 与系统工具（`llvm-symbolizer` / `atos` / `nm` / 可选 `ipsw`，缺失时自动优雅降级）实现。
   - **100% 尊重真实代码边界，绝不臆造不存在的 RPC**：机内无 `sshd`，`:8089` 无任意文件下载接口，`:8088` 仅提供 `GET /` 与 `PUT /upload?name=...`；所有在线编排均严格建立在已核实的真实端点与日志见证之上。
   - **绝对合规与隐私防线**：所有本地第三方 `.ipa` 输入与运行期产物强制隔离于仓库外 `$ZIZHAN_SRC/work/ipa-compat/`（程序内硬校验拒绝向 Git 仓库树内写入任何产物），Git 历史与单测 100% 使用运行期内存合成的微型空壳样本。
   - **并发泳道 100% 零文件冲突**：后续实施单 `INFRA-APP-IMPL` 仅在 `tools/zizhan/mac/` 与 `tools/zizhan/tests/` 下**新建 9 个独立文件**，不修改任何现有脚本、驱动、补丁或 `.github/workflows/*.yml`，与 `VPU-05`、`PERF-02A/02B`、`U-04`、`VPU-ENC`、`DAILY-02` 完全正交。

```mermaid
flowchart TD
    subgraph Phone["MIX Fold 2 真机运行态（零内核/零用户态改动）"]
        KLOG["pinned klog.pin (4 MiB)<br/>CONSOLE + DIAG 双区"]
        DBGD["backboardd :8089 (zizhan_debugd=1)<br/>/api/status | /api/sysctl | /api/klog<br/>/api/screenshot | /api/open | /api/input"]
        INST["ZizhanInstaller.app v2 :8088<br/>PUT /upload (<=12 GiB) + MIInstallerClient"]
    end

    subgraph Mod1["模块一：便携实时诊断与符号化基建 (tools/zizhan/mac/)"]
        DOC["zizhan-klog-doctor.py<br/>8 维结构化体检 + 单变量 A/B Diff + 8 红线门禁"]
        TRI["zizhan-crash-triage.py<br/>5 类崩溃源 + 22H374 DSC/App 双空间符号化 + 7 类根因卡"]
        SNAP["zizhan-telemetry-snap.py<br/>零常驻开销一键快照 (status + vm/hw/kern sysctl + klog)"]
    end

    subgraph Mod2["模块二：本地脱壳 IPA 自动化兼容性框架 ($ZIZHAN_SRC/work/ipa-compat/)"]
        IPA["本地脱壳 .ipa 目录<br/>(ZIZHAN_IPA_DIR, 严禁入库)"]
        COMP["zizhan-ipa-compat.py<br/>1. 静态预检 (cryptid/arm64/Entitlement/私有框架)<br/>2. 在线投递安装与拉起存活/黑屏检测<br/>3. 自动调模块一符号化与 8 类兼容归因"]
        MAT["compat-matrix.json + .md<br/>跨内核/用户态版本 FIXED / REGRESSED 追踪"]
    end

    KLOG --> DOC
    KLOG --> TRI
    DBGD --> SNAP
    SNAP --> DOC
    SNAP --> TRI
    IPA --> COMP
    COMP -->|":8088 PUT /upload"| INST
    COMP -->|":8089 open/tap/shot/klog"| DBGD
    COMP -->|"崩溃/异常日志"| TRI
    COMP -->|"运行窗口 klog"| DOC
    COMP --> MAT
```

---

## 1. 模块一：便携实时诊断、日志分析与崩溃符号化基建增强（`tools/zizhan/mac/`）

### 1.1 现有诊断与符号化工具链全面审计

逐文件只读核查 `tools/zizhan/mac/`、`userland/` 与 `patches/xnu-ipados18/`，当前工具链的真实能力与精确盲区如下表所示：

| 类别 | 现有文件 | 已验证真实能力 | 排障痛点与结构性缺口 |
| --- | --- | --- | --- |
| **轮次与落盘** | `cycle.sh`、`klog.py`、`pull-logfs.sh`、`wait-android.py` | `klog.py` 在 deadline/panic 复位前以 FUA 原生块写入 `/data/hackios/klog.pin`（`CONSOLE` `2 MiB` `@0x85200000` + `DIAG` `2 MiB` `@0x85400000`），彻底规避热机 DRAM 自刷新位翻转；`wait-android.py` 验证 `ro.product.device==zizhan` 与 `sys.boot_completed==1`。 | 仅负责原始字节回收，不判断本轮功能或红线是否健康。 |
| **综合日志摘要** | `zlog.py`、`round-report.py`、`app-round-review.py` | `zlog.py` 打印 `boot-args`、电池电流分桶、CPU 离线、CPU 负载、GPU DCVS 中位数、温度峰值与 `--grep` 去重计数，并识别 `2 MiB` console 回绕；`round-report.py` 检查面板池槽位、CS4K、5 个内置苹果 App 生命周期与 `PONG SHOT` PNG 点亮率/色彩分布。 | 1. `zlog.py` 纯自由文本输出、无 JSON schema，无法机器对比 A/B；<br>2. `round-report.py` 写死 5 个系统 Bundle ID，**不含** GPU fence `avg/max/timeouts`、实时 CP 完成值、深睡 `asleep_ms`/`cpu_off_fail`、VPU `zc_frames`/`quarantine`/fps、以及统一红线（`SError` / `Data Abort` / `SMMU fault` / `IRQ storm` / `watchdog`）。 |
| **子系统专项解析** | `wifi-stage.py`、`frame-latency.py`、`zoom-cadence.py`、`tap-stall.py` | `wifi-stage.py` 按最后一次 `PCIe0 cold start` 提取 QCA6490 里程碑与 HTTPS 200；`zoom-cadence.py` 拆分 `open_blank`/`open_zoom`/`exit_zoom`/`home_settle` 四阶段帧间隔与 `PONG ZC` 尾部行。 | 各脚本独立运行、输出格式各异；Wi-Fi MHI M0/M2/M3 唤醒统计、TX 丢包/未确认包未结构化入表。 |
| **崩溃捕获与符号化** | `dscsym.py`、`gsym.py`、`sample-profile.py`、`0001`/`0024`/`0029`/`0033`、`zizhan-app-diagnostic18.h` | `0001`+`0024`+`0029` 在内核捕获 8 个固定系统守护进程 + 1 个 `pong_crash_name=<proc>`（限 31 字节、每进程前 4 次、`EXC_BREAKPOINT`/`EXC_BAD_INSTRUCTION`/`EXC_BAD_ACCESS`）；`0033` 捕获 `BlueTool`/`bluetoothd` 的 `abort_with_payload`；`dscsym.py` 索引解包后的 `DSC_DIR` 并调用 macOS `atos`。 | 1. **`dscsym.py` 正则单一**：只认 `Pong UI crash: ... exception=...`，遇到 `0033` `abort ns=...`、`Zizhan App18 fatal signal=...`、iOS 18 `.ips` JSON v2、dyld 缺符号或内核 `panic` 全部失效；<br>2. **无双地址空间路由**：第三方 App 自有代码帧（`< 0x180000000`）用 `cache_slide` 减算会得到错误偏移；<br>3. **工具链强耦合**：硬依赖 `DSC_DIR` 解包树与 macOS `atos`，无 `llvm-symbolizer` / `ipsw` / 无符号偏移优雅降级。 |
| **局域网实时控制** | `zctl.py`、`video8-collect.py`、`zizhan-debugd18.h`、`ZizhanDebugBridge.h` | `zizhan_debugd=1` 时驻留 `backboardd` `:8089`（跨 SpringBoard 崩溃存活，256-bit Bearer Token 常量时间鉴权），支持 `/api/status`、`/api/klog` (`zone=0|1`)、`/api/screenshot`、`/api/input`、`/api/open`、白名单 `/api/sysctl`、`/api/sample`、`/api/reload-ui`；`video8-collect.py` 实现 4 步归档、PNG/JPEG 校验与 Token 脱敏。 | 1. 无机内 `sshd`，`:8089` 亦无任意文件读取接口；<br>2. `zctl.py status` 未聚合白名单 `vm.*`/`hw.*`/`kern.*` sysctl 水位与双区 `klog` 异常摘要，排障时需手工连敲多条命令。 |

---

### 1.2 `tools/zizhan/mac/zizhan-klog-doctor.py`：`klog` 结构化体检与单变量 A/B 对比器

#### 1.2.1 CLI 接口契约

```bash
# 模式 1：单轮 klog 全维度体检（输出终端 Markdown 摘要 + 可选落盘 JSON/Markdown）
python3 tools/zizhan/mac/zizhan-klog-doctor.py "$ZIZHAN_SRC/logs/<run>.txt" \
  [--json "$ZIZHAN_SRC/logs/<run>.doctor.json"] \
  [--md "$ZIZHAN_SRC/logs/<run>.doctor.md"] \
  [--allow-jetsam-proc "<regex>"] \
  [--strict]

# 模式 2：单变量 A/B 对照报告（自动审计控制变量唯一性、Ring 回绕与正负向回归）
python3 tools/zizhan/mac/zizhan-klog-doctor.py \
  --baseline "$ZIZHAN_SRC/logs/<runA>.txt" \
  --candidate "$ZIZHAN_SRC/logs/<runB>.txt" \
  [--json "$ZIZHAN_SRC/logs/ab-<runA>-vs-<runB>.json"] \
  [--md "$ZIZHAN_SRC/logs/ab-<runA>-vs-<runB>.md"] \
  [--strict]
```

- **退出码契约**：
  - `0`：日志非空、所有零容忍红线计数为 `0`（A/B 模式下且候选轮无新增红线）；
  - `1`：命中任意零容忍红线（`REDLINE_FAIL`），或开启 `--strict` 时存在关键性能/深睡指标显著退化，或日志为空（`0 B`）；
  - `2`：CLI 参数非法或输入文件不存在。

#### 1.2.2 分区切分与多启动 / Ring Wrap 防呆预处理

1. **双区拆分**：解析 `klog.py` 头部 `^XNULOG v1 \(zizhan klog: reason (\d+), flush (\d+)\)`（映射 `1: deadline`, `2: panic`, `3: flip-mark`, `4: power-key`, `5: periodic`），并按 `^===== (CONSOLE|DIAG) @([0-9a-f]+) sig=([0-9a-f]+) start=([0-9a-f]+) size=([0-9a-f]+) =====$` 拆分 `console_text` 与 `diag_text`；同时兼容 `zctl.py log` 或 `XNULOG.TXT` 纯文本输入。
2. **最后一次冷启动定界**：若 `console_text` 含多次 `Darwin Kernel Version` 或 `PCIe0 cold start; power and bus clocks precede host MMIO`，默认截取最后一次冷启动起点作为本轮分析窗口，同时将历史残留段的 `panic` 单独记入 `prior_boot_panics` 备查。
3. **2 MiB 环形缓冲区回绕显式标注**：若当前窗口不含 `Darwin Kernel Version`，置 `ring_wrapped = true`，将冷启动一次性里程碑（如 `ArmCpu` 8 核注册、`Pong init`、`PONG RAM`）标记为 `"status": "UNKNOWN_RING_WRAPPED"`，**严禁将缺失的早期探针行静默记为 `PASS` 或 `FAIL`**。

#### 1.2.3 八大结构化指标提取表（精确对齐本仓源码格式）

| 维度 | 源码出处与精确匹配模式 | 提取字段与统计口径 |
| --- | --- | --- |
| **1. 冷启动里程碑 (`boot_milestones`)** | `ArmCpu.cpp` / `init.c` / `ui_compat18.c` / `PongAdrenoScanout.cpp`：<br>- `Darwin Kernel Version (\S+)` + `boot-args = ([^\r\n]*)`<br>- `PONG RAM: (\d+) owned banks, (\d+) MiB managed`<br>- `ArmCpu: start boot CPU` -> `ArmCpu: boot CPU running with GICv3/CNTV .* now=(0x[0-9a-f]+) freq=(0x[0-9a-f]+)` -> `ArmCpu: CPU (\d+) first boot completed`<br>- `Pong init: writable Data ready, created=(\d+) seed-errors=(\d+)`<br>- `Pong init: exec original /sbin/launchd\.ios`<br>- `Pong iPadOS18 adapter: backboardd \(22H374\)`<br>- `Pong iPadOS18 adapter: SpringBoard \(22H374\)`<br>- 首条 `MiniIOMobileFramebuffer: (\d+) frames in (5\d\d\d) ms` | `managed_ram_mib`、`owned_banks`、`cpus_online_count`（目标 `8`）、`data_seed_errors`（目标 `0`）、有序里程碑列表 `stages_reached[]`、行号跨度，以及当日志带前缀秒戳 `[  12.345]` 或 CNTV/绝对微秒戳时的 `armcpu_to_springboard_ms`（无时间戳行则诚实填 `null`，绝不估算）。 |
| **2. GPU Fence 与帧提交 (`gpu_fence`)** | `PongAdrenoScanout.cpp:76-85, 695`：<br>- `PONG ZC (\S+): frames (\d+) in-place (\d+), fence wait avg (\d+) max (\d+) us \(timeouts (\d+), mode (\d+) saved (\d+)\), latch wait avg (\d+) max (\d+) us \(timeouts (\d+)\)`<br>- `PONG FENCE live (\S+): observed=(\d+) submitted=(\d+) retired=(\d+)`<br>- `PONG FENCE (\S+): waits (\d+) timeouts (\d+).*wait snapshot submitted (\d+) completed (\d+)`<br>- `canvas slot NONE FREE` / `MiniIOMobileFramebuffer: (\d+) frames in 5\d\d\d ms` | 取最后一条汇总（通常为 `deadline`）：`zc_frames`、`zc_in_place_pct`、`fence_wait_avg_us`、`fence_wait_max_us`、`fence_timeouts`、`latch_wait_avg_us`、`latch_wait_max_us`、`latch_timeouts`、`slot_none_free`、`frames_5s_median`/`p90`；**严格区分 `live_submitted == live_retired`（真实硬件完成）与旧等待快照差值**。 |
| **3. DCVS 变频与驻留 (`dcvs`)** | `PongAdrenoPlatform.cpp:582` & `PongCpuPolicy.h:285-290`：<br>- `PONG GPU DCVS: busy (\d+)%, level (\d+) \((\d+) MHz\), % of 10 s at levels 3/6/9/11/13: (\d+)/(\d+)/(\d+)/(\d+)/(\d+), (\d+) changes, (\d+) failed, boosts touch (\d+) wake (\d+)`<br>- `Pong CPU: load 30s busy% ([\d ]+) clock (\d+)/(\d+)/(\d+) MHz` | `gpu_samples`、`gpu_busy_median_pct`/`p90_pct`、`gpu_mhz_median`、`level_residency_mean_pct`（`L3/L6/L9/L11/L13` 五档均值）、`gpu_total_changes`（末条累积值）、`gpu_dcvs_failed`、`touch_boosts`、`wake_boosts`、CPU 8 核平均忙闲比与三簇频率中位数。 |
| **4. Wi-Fi 唤醒 / 吞吐 / 误码 (`wifi`)** | `PongWifiPlatform.cpp:745-748` & `PongAth11k.c:119` & `PongWifiNet.cpp`：<br>- `PongWifi: runtime state=(\d+) scans=(\d+) BSS=(\d+) frames=(\d+) MSI=(\d+) receiver=([0-9a-f]+)(?: dma-mib=(\d+))?`<br>- `PongWifi: MHI dev_state (-?\d+) pm (0x[0-9a-f]+) M0 (\d+) M2 (\d+) M3 (\d+) dev_wake (-?\d+) pending (\d+) wake_set (\d+)`<br>- `wifi: keys installed .* \(tx acked (\d+), not acked (\d+), dropped (\d+)`<br>- `wifi-net: in arp (\d+) ip4 (\d+) dhcp (\d+)` / `Pong WiFi18: HTTPS test PASS status=(2\d\d) bytes=(\d+) error=0` | `last_state`、`dma_mib`、`rx_frames`、`msi_count`、`mhi_m0`/`m2`/`m3`（唤醒驻留计数）、`tx_acked`、`tx_not_acked`、`tx_dropped`、`dhcp_in`、`https_2xx_count`、`https_rx_bytes_total`、`wifi_err_lines`（`PongWifi[3]`/`PongWifi[4]` 计数，局域网 IP 脱敏为 `<LAN_IP>`）。 |
| **5. 电池稳态电流与温控 (`battery_thermal`)** | `zlog.py` 同源 `PongBattery:` + `ZIZHAN_DISPLAY_POWER:` + `ZIZHAN_SLEEP_BATT:` + `ZIZHAN_THERMAL:`：<br>- `PongBattery: (\d+)% (\d+)mV (-?\d+)mA temp (\d+) flags 0x\w+ usb (-?\d+)(?:.*? in (-?\d+)mV (-?\d+)mA)?`<br>- `ZIZHAN_SLEEP_BATT: .* deep_sleep_ma=(\d+) deep_sleep_mw=(\d+)`<br>- `ZIZHAN_THERMAL: summary max_cpu=(\d+) max_gpu=(\d+) cap=(\d+)/(\d+)` | 按 `(display_state, usb_present)` 四象限分桶，剔除每次亮灭屏切换后首个未稳定样本，输出稳态 `steady_ma_median`/`p90` 与 `steady_mw_median`/`p90`、`deep_sleep_mw`、`soc_start_end_pct`、`batt_temp_tenths_c_max`、`tsens_cpu_max_c`、`tsens_gpu_max_c`、`thermal_capped_windows`。 |
| **6. 深睡与核离线 (`sleep`)** | `ZizhanSleep.h:308, 508` & `ZizhanCpuOffline.h`：<br>- `ZIZHAN_SLEEP: WOKE source=(\S+) intid=(\d+) asleep_ms=(\d+) entries=(\d+) ticks=(\d+) wdt_pings=(\d+) spurious=(\d+) masked=(\d+) cpu_off_fail=(\d+)`<br>- `ZIZHAN_CPU_OFFLINE: display (off|on) -> (exit|start) cpus([^\r\n]*?) offline_mask=(\w+) in (\d+) ms` | `wake_events`、`asleep_ms_total`、`asleep_ms_max`、`wdt_pings_total`、`spurious_total`、`masked_total`、`cpu_off_fail_total`、`cpu_offline_transitions`、`cpu_offline_failed`、`cpu_exit_median_ms`。 |
| **7. VPU 硬解 / 硬编 (`vpu`)** | `ZizhanVpuService.cpp:1624, 1904` & `vt_bench18.c:96, 102, 110, 113`（及预留 `ZIZHAN_VT_ENC_BENCH18:`）：<br>- `ZIZHAN_VPU_SERVICE: PM_ACTIVE bank=(\d+) slots=(\d+),(\d+) irq206=(\d+) ons=(\d+)`<br>- `ZIZHAN_VPU_SERVICE: PM_OFF ons=(\d+) offs=(\d+) auto=(\d+) sleep=(\d+) pas_x0=(-?\d+) fsr=(0x[0-9a-f]+) q=(-?\d+)`<br>- `ZIZHAN_VT_BENCH18: (H264_1080P_DONE|HEVC_1080P_DONE|CONCURRENT_DONE|PASS|FAIL)([^\r\n]*)` | `pm_ons`、`pm_offs`、`auto_offs`、`pas_x0_nonzero_count`、`quarantine_max`、`vt_verdict`（`PASS`/`FAIL`/`SKIP`/`ABSENT`）、`zc_frames`、`bounce_frames`、`h264_1080p_fps`/`p50_us`/`p90_us`、`hevc_1080p_fps`/`p50_us`/`p90_us`、以及预留编码字段 `enc_h264_fps`/`enc_hevc_fps`/`enc_zc_frames`。 |
| **8. 零容忍红线门禁 (`redlines`)** | 覆盖全内核与守护进程致命异常（8 项独立计数器 + 首末次行号/原文快照）：<br>1. `panic`: `panic\(cpu \d+` \| `Debugger called:` \| `Invalid kernel stack pointer`<br>2. `serror`: `\bSError\b` \| `Asynchronous SError` \| `Unhandled implementation`<br>3. `data_abort`: `Kernel data abort` \| `\bData Abort\b` \| `synchronous exception.*ESR`<br>4. `vmfault`: `\bVMFAULT\b` \| `pong_panel_map_error`<br>5. `smmu_fault`: `SMMU FAULT` \| `owned SMMU fault=` \| `SMMU quarantine` \| `\bquarantine=[1-9]` \| `\bq=[1-9]`<br>6. `irq_storm`: `IRQ storm` \| `empty-IRQ storm persisted` \| `\bA2HWD\b` \| `watchdog_fired=1`<br>7. `jetsam`: `JETSAM_REASON_\w+` \| `memorystatus_kill_top_process` \| `crossed memory high watermark.*killed`（剔除 `--allow-jetsam-proc` 显式白名单）<br>8. `watchdog`: `watchdog timeout` \| `Spinlock timeout` \| `IPI timeout` \| `firmware initialization exceeded deadline` \| `SpringBoard trial timed out` | 每类输出 `{"count": N, "first_line": L, "samples": [...]}`；`redline_verdict = "PASS"` 当且仅当 8 类 `count` 全为 `0`（且日志总有效字节 `> 0`），否则为 `"FAIL"`。 |

#### 1.2.4 单变量 A/B 对照算法与控制前提校验

在 `--baseline <A> --candidate <B>` 模式下，`zizhan-klog-doctor.py` 先执行 **3 项实验有效性审查（Control Hygiene Gate）**，再生成指标差分表：

1. **单变量启动参数审计**：解析 A、B 的 `boot-args` 键值字典（忽略每次构建自动递增的 `epoch=` 时间戳参数），计算对称差集 `changed_boot_args`。若 `len(changed_boot_args) > 1`，报告顶部输出 `[!WARNING] 多变量混杂：检测到 N 项启动参数同时变化`，防止将复合改动误归因为单一优化。
2. **样本可比性审计**：对比两轮日志字节数、采样窗口数（如 `PongBattery` 样本数、`PONG ZC` 总帧数、`ZIZHAN_SLEEP` 周期数）及 `ring_wrapped` 状态。若某一轮样本数为 `0` 或相差超过 `50%`，对应指标标记 `INCOMPARABLE_SAMPLE_WINDOW`，不输出误导性的百分比涨跌。
3. **方向感知型回归分级**：
   - **越低越好指标**（`fence_wait_avg_us`, `fence_wait_max_us`, `fence_timeouts`, `gpu_total_changes`, `steady_mw_display_off_usb0`, `tx_dropped`, `tsens_cpu_max_c`）：相对恶化 `>= +15%` 且超过绝对噪声阈值（如 `fence_wait_avg_us` `> +15 us`、功耗 `> +50 mW`）标 `REGRESSED`；改善 `<= -10%` 标 `IMPROVED`；其余标 `NEUTRAL`。
   - **越高越好指标**（`asleep_ms_total`, `h264_1080p_fps`, `hevc_1080p_fps`, `zc_frames`, `frames_5s_median`）：相对提升 `>= +10%` 标 `IMPROVED`；下降 `<= -10%` 标 `REGRESSED`。
   - **红线指标**：`0 -> >0` 直接标 `BLOCKER_REGRESSION` 并令退出码返回 `1`。

---

### 1.3 `tools/zizhan/mac/zizhan-crash-triage.py`：一键崩溃抓取与 `22H374` 符号化流水线

#### 1.3.1 输入源发现与统一中间表示（`CrashRecord` IR）

为彻底终结手工翻找日志与算偏移的痛点，`zizhan-crash-triage.py` 将 **5 种异构崩溃源** 统一归一化为标准 `CrashRecord` 数据结构（含 `source_kind`, `process`, `bundle_id`, `pid`, `timestamp`, `exception_type`, `signal`, `mach_codes`, `abort_ns`, `abort_code`, `abort_reason`, `fault_addr`, `cache_slide`, `kernel_slide`, `images[]`, `frames[]`, `register_texts[]`）：

1. **iOS 18 `.ips` JSON v2（及传统文本 `.ips`/`.crash`）**：
   - 自动递归扫描 `--input <dir_or_file>` 下按修改时间倒序排列的 `*.ips` / `*.ips.ca.synced`（排除 `JetsamEvent-*.ips` 纯水位日志或将其归入独立 Jetsam 卡片）。
   - 解析首行元数据 JSON（`app_name`, `timestamp`, `os_version`, `bug_type`：`309` 常规进程崩溃、`298` Jetsam、`210` 内核 Panic）与次行主体 JSON（`procName`, `bundleInfo.CFBundleIdentifier`, `exception.{type,signal,codes,subtype}`, `termination.{namespace,code,indicator,reasons}`, `asi`, `faultingThread`, `threads[].frames[]`, `usedImages[]`）。
2. **XNU `Pong UI crash` 异常记录（`0001` / `0024` / `0029`）**：
   - 解析 `Pong UI crash: (\S+)\[(\d+)\] exception=(\d+) code=(\S+) pc=0x([0-9a-f]+) lr=0x([0-9a-f]+) sp=0x([0-9a-f]+) cache_slide=0x([0-9a-f]+)`、后续寄存器可读文本 `Pong UI crash: x(\d+) text=([^\r\n]+)` 与调用栈 `Pong UI crash: frame(\d+) lr=0x([0-9a-f]+)`。
3. **XNU `Pong UI crash` `abort_with_payload` 记录（`0033`）**：
   - 补齐现有 `dscsym.py` 漏掉的 `Pong UI crash: (\S+)\[(\d+)\] abort ns=(\d+) code=0x([0-9a-f]+) pc=0x([0-9a-f]+) lr=0x([0-9a-f]+) sp=0x([0-9a-f]+) cache_slide=0x([0-9a-f]+) why=([^\r\n]*)` 及其 `frame<N>` 链。
4. **用户态 `Zizhan App18 fatal` 与 `dyld` / `launchd` 退出日志（`zizhan-app-diagnostic18.h` / `ui_compat18.c`）**：
   - 关联同一进程的 `Zizhan App18 (\S+) image=(\S+) slide=([0-9a-f]+) cache=(0x[0-9a-f]+|\(null\)) bytes=([0-9a-f]+)` 与 `Zizhan App18 fatal signal=(\d+) pc=([0-9a-f]+) lr=([0-9a-f]+) sp=([0-9a-f]+) x0=([0-9a-f]+) x1=([0-9a-f]+) x2=([0-9a-f]+) x3=([0-9a-f]+)`，以及 `dyld\[\d+\]: Symbol not found: (\S+)` / `Library not loaded: (\S+)`。
5. **XNU 内核 `panic` 栈回溯**：
   - 解析 `panic\(cpu \d+ caller 0x([0-9a-f]+)\): ([^\r\n]+)`、`Kernel slide:\s+0x([0-9a-f]+)` 与 `lr:\s+0x([0-9a-f]+)\s+fp:\s+0x([0-9a-f]+)`。

#### 1.3.2 `22H374` `dyld_shared_cache` 与本地 `dSYM` / Mach-O 双空间符号化管线

```mermaid
flowchart LR
    ADDR["原始崩溃帧地址 PC / LR"] --> SPACE{"地址空间判定"}
    SPACE -->|"unslid >= 0x180000000<br/>或 source == 'P' (Shared Cache)"| DSC["22H374 dyld_shared_cache 空间<br/>unslid = addr - cache_slide"]
    SPACE -->|"0x100000000 <= addr < 0x180000000<br/>或命中 App / libpong-ui18 UUID"| APP["App / 嵌套 dylib / UI 适配层空间<br/>file_va = __TEXT.vmaddr + (addr - load_base)"]
    SPACE -->|"addr >= 0xfffffe0000000000"| KRN["Darwin 24 XNU 内核空间<br/>unslid = addr - kernel_slide"]

    DSC --> T1["Tier 1: DSC_DIR/.dscsym-index.json<br/>+ llvm-symbolizer / atos"]
    T1 -.->|"DSC_DIR 未提供"| T2["Tier 2: $ZIZHAN_DSC 整包<br/>+ ipsw dyld a2s"]
    T2 -.->|"无本地缓存"| T3["Tier 3: usedImages 偏移降级<br/>Framework + 0xOffset"]

    APP --> A1["UUID / 路径精确匹配本地 dSYM 或解压 Mach-O<br/>llvm-symbolizer -> atos -> 纯 Python LC_SYMTAB"]
    KRN --> K1["--kernel mach.development<br/>llvm-symbolizer -> atos -> nm -n 二分查找"]
```

- **关键防错设计**：
  1. **严格校验 `22H374` 版本与 UUID**：当输入为 `.ips` 且携带 `usedImages` UUID 时，优先校验本地 `DSC_DIR` 中目标 dylib 的 `LC_UUID`（`cmd == 0x1b`）是否一致；若不一致，在根因卡片标注 `UUID_MISMATCH_WARNING`，杜绝拿错其他版本系统库产生伪符号。
  2. **跨平台零外部工具强依赖**：符号化后端按 `llvm-symbolizer`（Homebrew LLVM / Linux CI 通用）-> `atos`（macOS Xcode）-> 纯 Python `LC_SYMTAB` + `nlist_64` 符号表二分查找 -> `<ImageName> + 0x<Offset>` 四级回退。即便在完全没有安装 Xcode、也没有 `22H374` 缓存的干净 Linux CI 容器中，也能通过纯 Python `LC_SYMTAB` 还原测试二进制函数名，或稳定降级输出模块内偏移。

#### 1.3.3 七大崩溃类别自动归因规则与根因卡片格式

| 归因类别码 (`category`) | 命中判据（按优先级从高到低匹配） | 根因卡片自动给出的排障指向 |
| --- | --- | --- |
| `DYLD_MISSING_SYMBOL` | `termination.namespace == 6` (`DYLD`)、`abort ns=6`、或日志含 `dyld[...]: Symbol not found` / `Library not loaded` | 提取缺失符号名、期望加载路径与调用方二进制；对照 `22H374` iPadOS vs iOS 专有私有框架差异（如 `FigCapture` / `WeatherDaemon`）。 |
| `JETSAM_OOM` | `bug_type == "298"`、`termination.namespace == 1` (`JETSAM`)、或 `JETSAM_REASON_*` | 提取被杀进程峰值内存 `footprint_mib`、触发原因（`per-process-limit` vs `vm-pageshortage`）及当前受管总内存（`9728 MiB` vs Tier 1 `9984 MiB`；若是后台守护进程提示核查 `Version4.Daemon.Override` `6 MB` 限额）。 |
| `SANDBOX_OR_CODESIGN` | `EXC_BAD_ACCESS` + `KERN_CODESIGN_ERROR` (`0x32`)、`CS_INVALID`、`cryptid != 0`、`EXC_GUARD`、`Sandbox: ... deny`、或 `RUNNINGBOARD`/`SPRINGBOARD` 启动拒绝 | 精确区分：① 未脱壳 App Store 加密二进制（`cryptid=1`）、② 未 4K/16K 补签嵌套 `.dylib`/`.appex`、③ 缺受限 Entitlement 或沙盒拦截。 |
| `METAL_GPU` | 崩溃线程前 6 帧命中 `PongMetal`、`metal2vulkan`、`vulkan_freedreno`、`AGXMetal`、`CAMetalLayer` 或伴随 `PONG FENCE` 超时 | 提取崩溃函数（如 VkFormat 转换、描述符集、ASTC 纹理上传或 BO 映射耗尽）并关联最后 4 条 `PONG IB fence`。 |
| `VIDEOTOOLBOX_MEDIA` | 崩溃线程前 6 帧命中 `VideoToolbox`、`VideoToolboxParavirtualizationSupport`、`CoreMedia`、`AVFoundation`、`ZizhanVtParavirt`、`avcap18` | 区分硬解/硬编 `vtpv` 会话异常、`>1080p`/10-bit 软解回退问题、`AVCaptureSession` 桥接或 CoreAudio 会话阻塞。 |
| `SIGSEGV_BAD_ACCESS` | `EXC_BAD_ACCESS` / `SIGSEGV` / `SIGBUS`（非签名错误） | 按 `far` 细分空指针解引用（`< 0x10000`）、Objective-C 消息转发野指针（`objc_msgSend` 高位指针损坏）与越界读写。 |
| `ABORT_OR_WATCHDOG` | `EXC_CRASH (SIGABRT)`、`EXC_BREAKPOINT` (`SIGTRAP` Swift runtime failure)、`0x8badf00d` 同步看门狗超时、或内核 `panic` | 提取 `NSException` / `asi` 断言原文（或 `Pong UI crash: x<N> text=`）；对 `0x8badf00d` 给出 `zctl.py sample <proc> 3` 采样指令。 |

---

### 1.4 便携实时遥测封装评估与设计：`tools/zizhan/mac/zizhan-telemetry-snap.py`

#### 1.4.1 零常驻耗电与零内核入侵可行性核查

1. **机内开销核查**：
   - 默认启动（`DEBUGD=0`，未传 `zizhan_debugd=1`）时，`ZizhanDebugBridge` 所有 `kern.zizhan_dbg_*` 全部门控关闭，`backboardd` 不创建监听线程，**常驻功耗与内存开销严格为 0**。
   - 当排障显式开启 `zizhan_debugd=1` 时，`backboardd` 仅维护单个阻塞在 `accept()` 上的监听套接字（`:8089`），**无任何后台轮询定时器**；每次请求采用短连接（`Connection: close`），处理完立即释放，不会干扰 CPU 离线（`ZizhanCpuOffline`）或熄屏深睡（仅当主动发请求且未加 `--no-keepalive` 时才顺延 `pong_autoreset` 租约）。
2. **现有 `:8089` 白名单能力盘点（无需改一行内核或 `zizhan-debugd18.h` 即可读取）**：
   - `GET /api/status`：直接返回 `uptime_ms`、`autoreset_rem_s`、`lid_closed`、`outer_active_view`、`inner_display_pwr`、`zc_flipped_tag`、`batt_soc_pct`、`batt_mv`、`batt_ma`、`batt_charging`、`cpu_thermal_lvl`、`gpu_thermal_lvl`、`hot_ui_state`、`hot_ui_rollbacks`。
   - `GET /api/sysctl?name=<oid>`：`userland/zizhan-debug-proto.h:205-236` 的 `zizhan_dbg_sysctl_name_valid()` **已放行** `vm.*`、`hw.*`、`kern.boottime`、`kern.bootargs`、`kern.osversion`、`kern.zizhan_*`（不含内部 `kern.zizhan_dbg_*`）与 `kern.pong_*`！因此主机脚本可直接按需读取：
     - 内存与 Jetsam 系统水位：`hw.memsize`、`vm.pages`、`vm.page_free_count`、`vm.page_speculative_count`、`vm.page_pageable_internal_count`、`vm.compressor_bytes_used`、`vm.memory_pressure`（不存在的 OID 在 `:8089` 返回 `404` JSON，客户端记 `null` 即可，零异常副作用）；
     - 硬件与策略状态：`hw.ncpu`、`hw.product`、`kern.osversion`、`kern.bootargs`、`kern.zizhan_inject_apps`、`kern.zizhan_cam_ctrl`。
   - `GET /api/klog?zone=0&since=<tot-131072>&max=65536`（分 2 窗拉取最近 `128 KiB` `CONSOLE`）与 `GET /api/klog?zone=1&since=<pmsg_tot-65536>&max=65536`（拉取最近 `64 KiB` `DIAG`）：从中实时解析各进程的 `crossed memory high watermark` / `JETSAM_REASON_*`、最新 `ZIZHAN_THERMAL` 毫摄氏度、最新 `PongWifi` / `PONG GPU DCVS` / `ZIZHAN_VPU_SERVICE` 行、以及最新 `Pong UI crash` / `Zizhan App18 fatal` 崩溃记录。
3. **诚实能力边界说明**：
   - `:8089` 目前不提供遍历全量进程 RSS 表（`proc_pid_rusage`）或直接通过 HTTP 下载 `/private/var/mobile/Library/Logs/CrashReporter/*.ips` 文件的端点。
   - **架构取舍**：本轮 `INFRA-APP-IMPL` 严格遵守“零内核/零用户态改动”边界，通过独立脚本 `tools/zizhan/mac/zizhan-telemetry-snap.py` 组合上述三个现成 `:8089` 只读接口（默认附带 `--no-keepalive` 选项以免干扰待机测量），在 `< 250 ms` 内完成一次零驻留实时快照并直接调用 `zizhan-klog-doctor` 与 `zizhan-crash-triage` 内存库输出报告，同时复用 `video8-collect.py` 同款 `scrub_text` 自动抹除 Bearer Token、本机绝对路径与局域网 IP。

---

## 2. 模块二：第三方脱壳 IPA 自动化兼容性测试框架（严格本地脱敏，零资产入库）

### 2.1 合规、安全与隐私硬红线（四层纵深防御）

1. **仓库零第三方资产红线**：
   - Git 仓库（含本文档、后续 `tools/zizhan/mac/` 实现代码、`tools/zizhan/tests/` 单测及所有 JSON/Markdown 模板）**严禁**包含任何外部存储下载链接/域名、分享口令或访问凭据、真实商业 `.ipa` 包、第三方 App 图标/二进制切片、真实商业 Bundle ID 清单或本机个人路径。
2. **输入与产物强制仓外隔离（`$ZIZHAN_SRC/work/ipa-compat/`）**：
   - 输入目录优先级：`--ipa-dir <PATH>` > 环境变量 `ZIZHAN_IPA_DIR` > 默认 `$ZIZHAN_SRC/work/ipa-compat/ipas/`。
   - 工作与台账目录优先级：`--work-dir <PATH>` > 默认 `$ZIZHAN_SRC/work/ipa-compat/`（下设 `runs/<ts>-<slug>/` 与 `compat-matrix.json` / `compat-matrix.md`）。
   - **代码级仓库防污染门禁（Repo-Write Guard）**：`zizhan-ipa-compat.py` 启动时将 `REPO = Path(__file__).resolve().parents[3]` 与 `--work-dir` / `--out` 解析后的真实路径（`Path.resolve()`）比对；一旦目标输出路径落在 `REPO` 子树内，立即报错退出（`SystemExit("SECURITY_ERROR: IPA compatibility outputs must stay outside the git repository")`），从机制上杜绝误执行 `git add` 泄露测试数据。
3. **恶意/异常压缩包沙盒防护**：
   - 静态预检全程在内存流式读取 `Info.plist` 与 Mach-O 头部/加载命令表，**无需将数 GB 的资源文件落盘解压到主机**；即使需提取主二进制/嵌套 `.dylib` 供符号化，也严格执行同 `zizhan-ipa-install18.h` 一致的路径清洗（拒绝 `..`、前导 `/`、`\`、控制字符、ZIP 符号链接 `S_IFLNK` 以及单文件大小上限）。
4. **日志与看板脱敏**：
   - 所有落盘日志自动过滤 `ZIZHAN_DBG_TOKEN`、`$HOME`、`$ZIZHAN_SRC` 与手机局域网 IP；额外支持 `--anonymize-export <out.md>` 导出仅含匿名编号（`APP-001`）、引擎/框架标签与兼容状态的统计报表。

---

### 2.2 `tools/zizhan/mac/zizhan-ipa-compat.py` 四阶段自动化测试流水线

#### 阶段一：纯主机静态预检器（`preflight` 子命令）

无需连接手机，对单个 `.ipa` 或整个 `$ZIZHAN_IPA_DIR` 批量扫描，输出 `preflight.json`：

1. **包结构与 `Info.plist` 校验**：
   - 定位 `Payload/<Name>.app/Info.plist`（通过标准库 `plistlib.loads` 同时兼容 XML 与 `bplist00`）；
   - 提取并校验：`CFBundleIdentifier`、`CFBundleExecutable`、`CFBundleShortVersionString`、`CFBundleVersion`、`MinimumOSVersion`（对比目标系统 `18.7.10`，若 `> 18.7.10` 标 `REJECT_MIN_OS`）、`UIDeviceFamily`（`1`=iPhone 居中 `9:16` 兼容窗口、`2`=iPad 全屏）、`UIRequiredDeviceCapabilities`（扫描 `telephony`、`arkit`、`nfc`、`gps`、`metal` 等硬件依赖声明）。
2. **全量递归 Mach-O 架构、脱壳与签名校验**：
   - 覆盖主二进制 `Payload/<Name>.app/<CFBundleExecutable>` 及递归 `Frameworks/*.dylib`、`Frameworks/*.framework/<Exe>`、`PlugIns/*.appex/<Exe>`、`Extensions/*`、`XPCServices/*`（与 `ZizhanInstaller.m:348` `sign_nested_bundles_recursive` 保持完全一致的遍历规则，跳过纯资源 `.bundle`）：
     - **架构检查**：解析 Thin `MH_MAGIC_64` (`0xfeedfacf`) 或 Fat `FAT_CIGAM` (`0xcafebabe` / `0xcafebabf`)，要求必须包含 `CPU_TYPE_ARM64` (`0x0100000c`)；仅含 32-bit `armv7` 直接判 `REJECT_NO_ARM64`；若 `cpusubtype` 为 `arm64e` (`0x02`) 且带 PAC section，发出 `WARN_ARM64E_ABI` 提示。
     - **脱壳硬校验（`cryptid == 0`）**：解析 `LC_ENCRYPTION_INFO_64` (`0x2c`) / `LC_ENCRYPTION_INFO` (`0x21`)。只要主程序或**任意一个嵌套动态库/AppEx** 存在 `cryptid != 0`，立即判 `REJECT_FAIRPLAY_ENCRYPTED` 并列出具体未脱壳文件路径。
     - **签名与 4K 补签可行性检查**：解析 `LC_CODE_SIGNATURE` (`0x1d`) -> `CSMAGIC_CODEDIRECTORY` (`0xfade0c02`) 的 `pageSize`（`4096` 或 `16384`）及内嵌 `CSMAGIC_EMBEDDED_ENTITLEMENTS` (`0xfade7171`)；若二进制完全无签名，核查其是否为 Thin `arm64` 且 `first_sect_fileoff - (32 + sizeofcmds) >= 16`（预测 `ZizhanInstaller` 的 `zizhan_macho_sign_adhoc_4k` 能否成功原地补签）。
3. **动态库依赖与高风险能力特征画像**：
   - 解析所有 Mach-O 的 `LC_LOAD_DYLIB` (`0x0c`) / `LC_LOAD_WEAK_DYLIB` (`0x80000018`) 及字符串表特征：
     - **引擎与图形栈识别**：`UnityFramework` (`Unity`)、`Flutter.framework` (`Flutter`)、`Metal.framework` / `MetalKit` / `SceneKit` (`Metal`)、`WebKit.framework` (`WKWebView`)；
     - **多媒体与外设识别**：`VideoToolbox` / `AVFoundation`（可受益于 `VPU-04/05` 1080p 硬解与 `avcap18` 三摄桥）、`AudioToolbox` / `AVFAudio` / `CoreHaptics`、`CoreLocation`（`cllocation18` 桥接）；
     - **已知高风险能力预警**：链接 `CoreMotion`（原生 `CMMotionManager` 未实现 -> `WARN_COREMOTION`）、`ARKit` / `RealityKit`（`WARN_ARKIT_UNSUPPORTED`）、`FairPlay` / `AVContentKeySession`（DRM 流媒体 -> `WARN_FAIRPLAY_DRM`）、或强链接不在 `$ZIZHAN_DSC` 索引中的私有系统框架（若本地存在 `DSC_DIR/.dscsym-index.json`，静态阶段直接比对路径给出 `REJECT_MISSING_PRIVATE_FRAMEWORK`）。

#### 阶段二：安全安装与沙盒执行（核查真实代码能力，不臆造 RPC）

经只读核查 `ZizhanInstaller.m`、`zizhan-debugd18.h`、`ui_compat18.c` 与 `os-trial-edit.py`，本仓库当前真实支持的安装与执行机制如下：

| 机制 | 代码实证 | 适用场景与真实限制 |
| --- | --- | --- |
| **通路 A（主推，在线流式投递 + 远程自动化）：`ZizhanInstaller` `:8088` + `zizhand` `:8089`** | `ZizhanInstaller.m:599` `PUT /upload?name=<safe>.ipa` 流式直写 `48 GiB` Data 分区 `/private/var/mobile/Documents/IPAs/`（`<= 12 GiB`）；`zctl.py` (`:8089`) 提供 `open bundle:<id>`、`tap`、`shot`、`log`、`sample`、`keepalive`。 | **零 OS 镜像重刷、支持 GB 级大包**。注意真实边界：`:8088` 目前**无**免点击 `POST /install` HTTP RPC，需由主机先清空或独立命名上传，再通过 `zctl.py` 交互点击 `ZizhanInstaller` 列表项（或用户在场一键点按），并以 `/api/klog` 中 `ZIZHAN_IPA_INSTALLER: INSTALL ... ok=1` 作为唯一安装完成证据。 |
| **通路 B（小包离线预置备选）：`os-trial-edit.py` + 临时 staging snippet** | `os-trial-edit.py` APFS clone 派生隔离 trial OS 镜像，挂载 `$M` 将小型测试 `.ipa` 放入 `$M/pong/ipas/`，增量块刷写 OS 窗口。 | 仅适合 `< 100 MiB` 固定回归小包；不适合批量商业大包（避免撑满固定容量的只读 OS 窗口及反复写 UFS）。 |
| **通路 C（纯主机 CI / 无真机演练）：`--dry-run` 与 `--mock-endpoint`** | 本地临时目录 + 回环 Mock `:8088`/`:8089` 服务（对齐 `tools/zizhan/tests/video8-collect.py` 模式）。 | 零手机接触，100% 覆盖静态预检、HTTP 流式上传、安装见证、存活/黑屏/闪退监控、符号化归因与矩阵生成。 |

**在线单包测试状态机（`run` 子命令，每步均有硬超时与日志见证）**：

1. **前置健康检查（Pre-check）**：调用 `:8089` `GET /api/status` 确认 `zizhan_debugd=1` 在线、电池电量 `>= 20%`、剩余看门狗租约充足（需要时 `POST /api/keepalive?seconds=600`），记录起始 `klog` 序列号 `seq0`。
2. **投递与安装见证（Stage & Install Witness）**：
   - 若 `--assume-installed` 未开启：执行 `POST /api/open?target=unlock` 与 `POST /api/open?target=bundle:com.zizhan.installer`，等待 `:8088` 就绪后流式 `PUT /upload?name=<sanitized_slug>.ipa`（256 KiB 分块 + 校验 HTTP `200`）。
   - 触发安装动作（支持 `--auto-tap-installer` 固定内屏列表坐标触发 + 弹窗确认，或 `--prompt-tap` 半自动等待），以 `0.5 s` 间隔轮询 `/api/klog?since=<seq>`（上限 `90 s`）：
     - 观察到 `ZIZHAN_IPA_INSTALLER: INSTALL ipa=... bundle=<bid> page_bytes=... ok=1 err=none` -> 记 `install = PASS`；
     - 观察到 `ZIZHAN_IPA_INSTALLER: REJECT` / `REJECT_NESTED` / `ok=0` -> 立即提取 `reason`/`err` 记 `install = FAIL` 并进入归因阶段；
     - 超时未见 `INSTALL` 行 -> 记 `install = FAIL (INSTALL_TIMEOUT)`，**绝不因 HTTP 上传 200 就假定已安装**。
3. **拉起与存活监控窗口（Launch & Survival Monitor，默认 `--survive-seconds 20`，可配 `15` / `30`）**：
   - 记录拉起前游标 `seq_launch`，调用 `POST /api/open?target=bundle:<bundle_id>`。
   - **启动见证（`0..6 s`）**：必须在增量 `klog` 中观察到 `Pong UI18: open-bundle <bundle_id> returned=1` 或 `UIKitApplication:<bundle_id>[...] service spawned with pid <pid>`；若 `returned=0` 且重试后仍无 `spawned`，判定 `LAUNCH_FAILED`。
   - **存活轮询（`0..survive_seconds`）**：每 `1.0 s` 拉取增量 `klog`：
     - 一旦检测到目标进程崩溃或异常退出（`UIKitApplication:<bundle_id>.*exited`、`Pong UI crash: <exec>`、`Zizhan App18 fatal`、`JETSAM_REASON_`、`dyld.*Symbol not found`），立即截断等待，记录实际存活秒数 `survived_s` 并抓一帧现场截图后转入崩溃归因；
     - 若存活满 `survive_seconds` 未退出，在 `t = 5 s` 与 `t = survive_seconds` 各采集一帧内屏 PNG 截图（`/api/screenshot?panel=inner&scale=2&format=png`），校验 PNG CRC 完整性并计算像素点亮率 `lit_percent`、唯一颜色数 `unique_colours` 与有效内容行数 `content_rows`：
       - 若 `lit_percent < 1.0%` 或 `unique_colours <= 2` 或 `content_rows == 0`（全黑/纯色冻结）：自动调用 `POST /api/sample?proc=<CFBundleExecutable[:31]>&seconds=3` 抓取内核线程栈并标记为 `WARN_BLACK_OR_FROZEN`（遵循 `CLAUDE.md` “全黑无报错绝不算 PASS” 准则！）；
       - 画面有真实非纯色 UI 内容且全程零崩溃、零新增内核红线 -> 判定为 **`PASS_ALIVE_RENDERED`**！
4. **环境收尾（Cleanup）**：发送 `POST /api/input?op=key&name=home` 返回主屏，归档本轮脱敏增量 `klog.txt`、`shot-t5.png`、`shot-tend.png`、`triage.json` 与单包报告。

> [!NOTE]
> **关于进程名精确崩溃栈捕获的实用技巧（零内核改动）**：由源码审计可知，XNU `0029-zizhan-crash-name.patch` 的 `pong_crash_name=<proc>` 在每次启动首次异常时解析，最多匹配 31 字节 `p_comm`；而 `userland/ui_compat18.c:4495` 在 `zizhan_app_diag=1` 时会自动为**所有注入了 `libpong-ui18.dylib` 的容器第三方 App** 注册 `SIGILL`/`SIGTRAP`/`SIGABRT`/`SIGSEGV` 处理器并输出 `Zizhan App18 <proc> image=... slide=...` 与 `Zizhan App18 fatal signal=... pc=... lr=...`！因此批量测试多个不同 IPA 时，只需在启动镜像带上 `zizhan_debugd=1 zizhan_app_diag=1`（无需每换一个 App 重打包 `pong_crash_name`），`zizhan-crash-triage.py` 即可通吃所有第三方 App 的致命信号首帧 PC/LR 与 slide！对个别需 12 层深栈复现的疑难 App，再针对性加 `pong_crash_name=<CFBundleExecutable[:16]>` 复测即可。

#### 阶段三：十维兼容性归因决策树

`zizhan-ipa-compat.py` 将静态预检特征、安装日志、运行期 `klog`、像素点亮检验与模块一 `zizhan-crash-triage.py` 符号化结果融合，输出唯一主因码 `verdict_code`：

| `verdict_code` | 状态分级 | 触发条件 |
| --- | :---: | --- |
| `PASS_ALIVE_RENDERED` | `PASS` | 静态通过 + `INSTALL ok=1` + 存活满 `15s/30s` + 截图非黑屏（`content_rows > 0`、`unique_colours > 2`）+ 零红线。 |
| `WARN_BLACK_OR_FROZEN` | `FAIL` | 进程未闪退但截图全黑/纯色或 `0x8badf00d` 主线程卡死（附 `ZIZHAN_SAMPLE` 采样栈）。 |
| `FAIL_ENCRYPTED_IPA` | `FAIL` | 静态预检或 `ZizhanInstaller` 检出主程序/嵌套库 `cryptid != 0`（App Store 未脱壳包）。 |
| `FAIL_ARCH_OR_MIN_OS` | `FAIL` | 缺 `arm64` 切片、损坏 Mach-O/ZIP、或 `MinimumOSVersion > 18.7.10`。 |
| `FAIL_CODESIGN_PADDING` | `FAIL` | 未签名胖二进制或 Mach-O Header 空隙不足无法合成 4K Ad-hoc 签名。 |
| `FAIL_ENTITLEMENT_SANDBOX` | `FAIL` | `MIInstallerClient` 签名/权限拒绝、`CS_INVALID`、`EXC_GUARD` 或未适配沙盒守护进程拦截。 |
| `FAIL_JETSAM_OOM` | `FAIL` | 存活期内触发 `JETSAM_REASON_*` 内存强杀（关联峰值水位与当前 `9728 / 9984 MiB` 配置）。 |
| `FAIL_DYLD_PRIVATE_SYMBOL` | `FAIL` | `dyld` 报缺失框架或符号（`abort ns=6` / `Symbol not found`）。 |
| `FAIL_METAL_GPU` | `FAIL` | 符号化栈命中 `PongMetal` / `metal2vulkan` / Turnip 或触发 GPU fence timeout / `DeviceLost`。 |
| `FAIL_MEDIA_CAMERA_SENSOR` | `FAIL` | 崩溃或致命错误命中 `VideoToolbox`、`AVFoundation`、`AudioToolbox`、`CoreMotion` 或 FairPlay DRM。 |

#### 阶段四：兼容性矩阵台账格式（`$ZIZHAN_SRC/work/ipa-compat/compat-matrix.json`）

每次执行自动增量更新本地 `$ZIZHAN_SRC/work/ipa-compat/compat-matrix.json` 并重新渲染 `compat-matrix.md` 看板，支持按内核/OS 迭代追踪正负向变化（`FIXED` / `REGRESSED` / `NEW` / `UNCHANGED`）：

```json
{
  "schema": "zizhan-ipa-compat-matrix-v1",
  "updated_at": "2026-12-02T03:00:00+08:00",
  "apps": {
    "sha256:0123456789abcdef...": {
      "app_slug": "synthetic-video-player",
      "bundle_id": "com.example.syntheticplayer",
      "version": "1.2.0 (42)",
      "static_profile": {
        "arm64": true,
        "cryptid": 0,
        "code_sig_page_bytes": 16384,
        "min_os": "16.0",
        "frameworks": ["UIKit", "Metal", "AVFoundation", "VideoToolbox"],
        "warnings": []
      },
      "history": [
        {
          "run_id": "20261201-base",
          "git_sha": "524c890548fd65708eee4dcd439b1814dd34489c",
          "os_trial": "vpu04-v35-64g",
          "boot_flags": "default",
          "verdict_code": "FAIL_MEDIA_CAMERA_SENSOR",
          "survived_s": 4.2,
          "lit_percent": 0.0,
          "crash_top_symbol": "VideoToolbox: VTDecompressionSessionDecodeFrame + 0x114"
        },
        {
          "run_id": "20261202-cand",
          "git_sha": "c9553c236823649c1e619f32cc00e4b4e92c57b3",
          "os_trial": "vpu04-v35-64g",
          "boot_flags": "zizhan_vpu_service=1 zizhan_vpu_vt=1",
          "verdict_code": "PASS_ALIVE_RENDERED",
          "survived_s": 30.0,
          "lit_percent": 78.4,
          "crash_top_symbol": null
        }
      ],
      "latest_verdict": "PASS_ALIVE_RENDERED",
      "delta_vs_prev": "FIXED"
    }
  }
}
```

---

## 3. 模块三：`INFRA-APP-IMPL` 实施单拆分、零冲突边界与主机单测矩阵

### 3.1 `INFRA-APP-IMPL` 独占新增文件清单与并发零冲突核验

为确保与同批并行推进的 **`VPU-05`**（`drivers/PongPower/ZizhanVpu*`, `userland/vt_bench18.c`, `tools/zizhan/tests/zizhan-vpu-*`, `zizhan-vt-pv.*`）、**`PERF-02A/02B`**（`drivers/PongWifi/`, `drivers/PongAdreno/`, `drivers/NativeUfs/`, `patches/xnu-ipados18/`, `userland/ui_compat18.c`）、**`U-04`**（`configs/zizhan-memory-*`, `drivers/DarwinBoot24/`, `tools/zizhan/tests/zizhan-memory-*`）、**`VPU-ENC`**（`drivers/PongPower/`, `userland/vt_enc*`）及 **`DAILY-02`**（`drivers/ArmDTPlatform/`, `tools/zizhan/mac/check-daily-use-host.py`, `.github/workflows/daily-use-host.yml`）实现 **100% 零文件冲突**：

- **硬隔离策略**：`INFRA-APP-IMPL` **不修改任何现有已追踪代码文件**（不改 `zctl.py`、不改 `dscsym.py`、不改 `check-daily-use-host.py`、不改 `.github/workflows/daily-use-host.yml`、不改 `userland/` 或 `drivers/`），**全部 9 个源码/单测文件均为全新路径**；待 Gate B 统一合流时，仅需在 `check-daily-use-host.py` 与 `daily-use-host.yml` 各追加 1 行挂入 `check-infra-app-host.py` 即可。

| 序号 | 操作 | 独占文件路径 | 职责说明 | 子包归属（可选双人并行） |
| :---: | :---: | --- | --- | :---: |
| 1 | **新增** | `tools/zizhan/mac/zizhan-klog-doctor.py` | `klog` 8 维结构化体检、Ring wrap 识别、8 类零容忍红线门禁与单变量 A/B 对比报告（JSON + Markdown） | `IMPL-1`（诊断与符号化） |
| 2 | **新增** | `tools/zizhan/mac/zizhan-crash-triage.py` | 5 类崩溃源统一解析、`22H374` DSC + App Mach-O + XNU 内核多级自适应符号化、7 类根因卡片生成器 | `IMPL-1`（诊断与符号化） |
| 3 | **新增** | `tools/zizhan/mac/zizhan-telemetry-snap.py` | 基于 `:8089` 现成 `/api/status` + 白名单 `/api/sysctl` + 双区 `/api/klog` 的零常驻开销一键快照与脱敏归档器 | `IMPL-1`（诊断与符号化） |
| 4 | **新增** | `tools/zizhan/tests/zizhan-klog-doctor.py` | `zizhan-klog-doctor.py` 完整主机单测套件（纯合成 `klog` 样本，零私有输入） | `IMPL-1`（诊断与符号化） |
| 5 | **新增** | `tools/zizhan/tests/zizhan-crash-triage.py` | `zizhan-crash-triage.py` 完整主机单测套件（动态生成微型 Mach-O 符号表、假 DSC 索引与 5 类崩溃日志） | `IMPL-1`（诊断与符号化） |
| 6 | **新增** | `tools/zizhan/tests/zizhan-telemetry-snap.py` | `zizhan-telemetry-snap.py` 回环 Mock `:8089` HTTP 服务测试（覆盖正常、超时、0 字节、404 OID 与 Token 脱敏） | `IMPL-1`（诊断与符号化） |
| 7 | **新增** | `tools/zizhan/mac/zizhan-ipa-compat.py` | 第三方脱壳 `.ipa` 静态预检、`:8088`/`:8089` 在线沙盒测试编排、仓库写入防呆与 `compat-matrix.{json,md}` 追踪器 | `IMPL-2`（IPA 兼容框架） |
| 8 | **新增** | `tools/zizhan/tests/zizhan-ipa-compat.py` | 运行期动态合成 8 种微型空壳 `.ipa` ZIP + Mock `:8088`/`:8089` 端到端单测套件 | `IMPL-2`（IPA 兼容框架） |
| 9 | **新增** | `tools/zizhan/mac/check-infra-app-host.py` | `INFRA-APP` 独立一键主机回归总入口（串行执行上述 4 套测试，并发度 `= 1 <= 4`，耗时 `< 10 s`） | `IMPL-2`（统一入口） |

> *注：发布提交时按仓库 `porting-record.py check --base` 规范，由于 `diagnostics`（`tools/**`）与 `location-sensors`（`tools/zizhan/mac/**`）同时匹配 `tools/zizhan/mac/*.py`，`INFRA-APP-IMPL` 提交时须同时在 `diagnostics` 与 `location-sensors` 两处 `evidence` 追加记录（`location-sensors` 注明共享 `tools/zizhan/mac/` 新增纯主机工具，SLPI/相机/GNSS 运行时行为零变动）。若拆分为 `IMPL-1` + `IMPL-2` 并行派单，双方通过 `zizhan-klog-doctor.py --json` 与 `zizhan-crash-triage.py --json` CLI JSON Schema 解耦，互不 import 内部私有函数。*

---

### 3.2 主机单测矩阵设计（100% 合成样本，macOS + Ubuntu Python 3.12 双平台全绿）

所有单测均在 `tempfile.TemporaryDirectory()` 内用 Python `struct` / `zlib` / `zipfile` / `plistlib` **实时生成字节级真实的合成样本**，绝不向仓库提交任何二进制夹具或真实日志切片：

#### 3.2.1 `tools/zizhan/tests/zizhan-klog-doctor.py`（10 组用例）

1. **`healthy_gateb5_klog`**：合成包含 `XNULOG v1` 双区头、`ArmCpu` 0..7 核上线、`Pong init`、`SpringBoard (22H374)`、`PONG ZC deadline: frames 798 ... fence wait avg 81 max 7906 us (timeouts 0)`、`PONG FENCE live ... submitted=798 retired=798`、`PONG GPU DCVS` 6 条窗口、`PongWifi` MHI/HTTPS 200、`PongBattery` 亮屏/熄屏纯电池样本、`ZIZHAN_SLEEP: WOKE ... asleep_ms=233894 ... cpu_off_fail=0`、`ZIZHAN_VT_BENCH18: PASS ... zc_frames=80` 且 0 红线的完整日志 -> 断言退出码 `0`、8 大维度字段精确匹配、`redline_verdict == "PASS"`。
2. **`ring_wrapped_klog`**：移除 `Darwin Kernel Version` 与早期 `ArmCpu` 行，保留后半段运行日志 -> 断言 `ring_wrapped == True`、启动阶段标 `UNKNOWN_RING_WRAPPED` 而非 `FAIL`、稳态指标正常输出。
3. **`stale_wait_snapshot_vs_live_cp`**：合成 `PONG FENCE` 旧等待快照 `submitted 763 completed 762`，但 `PONG FENCE live` 为 `submitted=763 retired=763` -> 断言医生报告判定实时 CP 已完成，不误报 GPU 挂死。
4. **`redlines_matrix_8_kinds`**：参数化逐一注入 `panic(cpu 2...)`、`Asynchronous SError`、`Kernel data abort`、`VMFAULT`、`PongWifi: owned SMMU fault=0x40000002`、`ZIZHAN_VPU_SERVICE: PM_OFF ... q=1`、`PCIe0 SPI140 empty-IRQ storm persisted`、`JETSAM_REASON_MEMORY_PERPROCESSLIMIT`、`Spinlock timeout` -> 断言每一类均使 `redline_verdict == "FAIL"`、退出码 `1`，且行号与原文精确命中；测试 `--allow-jetsam-proc "vt_stress_neg"` 豁免受控负向测试进程。
5. **`ab_single_variable_improvement`**：`klogA`（`fence wait avg 185 us`, `h264_1080p_fps=36.1`）对比仅改 1 个参数后的 `klogB`（`fence wait avg 68 us`, `h264_1080p_fps=183.5`） -> 断言 `control_hygiene == "SINGLE_VARIABLE"`、两项均标 `IMPROVED`、退出码 `0`。
6. **`ab_multi_variable_and_regression`**：`klogB` 同时改动 3 个 `boot-args` 且 `asleep_ms` 从 `234000` 跌至 `120000` 并新增 1 次 `SMMU quarantine` -> 断言触发多变量警告、`asleep_ms` 标 `REGRESSED`、红线标 `BLOCKER_REGRESSION`、退出码 `1`。
7. **`empty_or_corrupt_log_rejected`**：`0 B` 文件或全空白文件 -> 断言退出码 `1`、绝不返回 `PASS`。

#### 3.2.2 `tools/zizhan/tests/zizhan-crash-triage.py`（9 组用例）

1. **`ips_v2_sigsegv_dual_space_symbolication`**：在临时目录用 C 编译器（或纯 Python 构造带 `LC_UUID` + `LC_SYMTAB` `nlist_64` 的最小合法 `MH_MAGIC_64` 二进制）生成模拟 `DSC_DIR` 框架 dylib（`__TEXT.vmaddr = 0x190000000`）与 App 主程序（`__TEXT.vmaddr = 0x100000000`），合成标准 iOS 18 两行 `.ips` JSON（含 `cache_slide` 与 `usedImages`） -> 断言同时精确还原 `>= 0x180000000` 系统框架符号与 `< 0x180000000` App 自有函数符号，归类为 `SIGSEGV_BAD_ACCESS`（区分 `far=0x10` 空指针）。
2. **`pong_ui_crash_exception_and_reg_text`**：合成 `Pong UI crash: kbd[122] exception=1 ...` + `Pong UI crash: x0 text=NSInvalidArgumentException...` -> 断言还原全部 `frame0..N` 并提取寄存器异常文本。
3. **`pong_ui_crash_abort_dyld_missing_symbol`**：合成 `0033` 格式 `Pong UI crash: DemoApp[301] abort ns=6 code=0x4 ... why=Symbol not found: _FigCaptureSourceCopySources` -> 断言归类为 `DYLD_MISSING_SYMBOL` 并提取 `_FigCaptureSourceCopySources`。
4. **`zizhan_app18_fatal_signal`**：合成 `Zizhan App18 MyReader image=/var/containers/.../MyReader slide=4a8000 ...` + `Zizhan App18 fatal signal=11 pc=1004a8120 lr=190001040 ...` -> 断言自动关联同一进程的 `slide=0x4a8000` 完成 PC 偏移解算。
5. **`ips_jetsam_298_and_sandbox_codesign`**：分别合成 `.ips` `bug_type="298"`（Jetsam）与 `EXC_BAD_ACCESS` `KERN_CODESIGN_ERROR` (`subcode=0x32`) -> 断言准确归入 `JETSAM_OOM` 与 `SANDBOX_OR_CODESIGN`。
6. **`metal_and_videotoolbox_classification`**：分别合成栈顶位于 `libvulkan_freedreno.dylib` 与 `VideoToolboxParavirtualizationSupport` 的崩溃记录 -> 断言准确归入 `METAL_GPU` 与 `VIDEOTOOLBOX_MEDIA`。
7. **`graceful_degradation_no_dsc`**：不传 `DSC_DIR` 且清空 `ZIZHAN_DSC` 环境变量 -> 断言工具**零崩溃退出（rc=0）**，`symbolication_tier == "unsymbolicated_offset"`，准确输出 `<ImageName> + 0x<Offset>` 与根因分类卡片。

#### 3.2.3 `tools/zizhan/tests/zizhan-telemetry-snap.py`（5 组用例）

1. **`dry_run_rehearsal`**：`--dry-run` 零网络调用生成 `SKIP` 模板。
2. **`live_mock_snapshot_happy`**：启动本地 `127.0.0.1:0` `ThreadingHTTPServer` 模拟 `:8089`（校验 Bearer Token，响应 `/api/status`、白名单 `/api/sysctl` 含 `200` 与不存在 OID 的 `404`、以及 `zone=0/1` `/api/klog`） -> 断言一键生成 `snapshot.json` 与 `snapshot.md`，且输出文件中 **0 处泄露 Token、`$HOME` 或局域网 IP**。
3. **`partial_timeout_and_empty_guard`**：模拟单个请求超时或返回 `0 B` -> 断言单步标 `FAIL` 且不阻断其余步骤采集，整体退出码为 `1`（绝不虚报 `PASS`）。

#### 3.2.4 `tools/zizhan/tests/zizhan-ipa-compat.py`（9 组端到端合成 `.ipa` 用例）

运行期用 Python 动态打包 8 个微型 `.ipa`（每个 `< 12 KiB`，纯标准库 `zipfile` + `plistlib` + `struct` 生成合法 Mach-O 64/Fat 头与加载命令）：

1. **`ipa_valid_16k_metal_vt.ipa`**：合法 `Info.plist` + Thin `arm64` `cryptid=0` + `16 KiB` SHA-256 `CodeDirectory` + `LC_LOAD_DYLIB` 引用 `Metal`/`VideoToolbox` -> 静态预检 `READY_FOR_DEVICE`；接入 Mock `:8088`（校验流式 `PUT /upload` 字节数一致）+ Mock `:8089`（返回 `INSTALL ok=1`、`open-bundle returned=1`、20s 无退出、非黑屏渐变 PNG 截图） -> 最终判定 `PASS_ALIVE_RENDERED`。
2. **`ipa_encrypted_main.ipa`** 与 **`ipa_encrypted_nested_dylib.ipa`**：主程序 `cryptid=1`，以及主程序 `cryptid=0` 但 `Frameworks/PaySDK.dylib` `cryptid=1` -> 断言两者均在静态预检阶段直接拦截为 `FAIL_ENCRYPTED_IPA`。
3. **`ipa_armv7_only.ipa`** 与 **`ipa_min_os_19.ipa`**：32-bit `0xfeedface` 二进制与 `MinimumOSVersion = "19.0"` -> 静态拦截为 `FAIL_ARCH_OR_MIN_OS`。
4. **`ipa_zip_traversal_and_symlink.ipa`**：含 `Payload/../../evil` 路径穿越条目或 `S_IFLNK` 符号链接条目 -> 静态预检立即安全拒绝，**0 字节落盘写出**。
5. **`ipa_unsigned_tight_header.ipa`**：无 `LC_CODE_SIGNATURE` 且 `first_sect_fileoff` 紧贴 `sizeofcmds` 无 16 字节空隙 -> 静态拦截为 `FAIL_CODESIGN_PADDING`。
6. **`live_black_screen_hung`**：Mock `:8089` 存活满窗口但返回全黑（RGB 全 `0`）PNG 截图 -> 断言自动触发 `/api/sample` 请求并归因为 `WARN_BLACK_OR_FROZEN`（绝不误判 `PASS`！）。
7. **`live_crash_dyld_and_jetsam`**：Mock `:8089` 在拉起后第 `3 s` 分别注入 `dyld: Symbol not found` 与 `JETSAM_REASON_MEMORY_PERPROCESSLIMIT` 日志 -> 断言提前结束等待、调起 `zizhan-crash-triage` 精确归因为 `FAIL_DYLD_PRIVATE_SYMBOL` 与 `FAIL_JETSAM_OOM`。
8. **`repo_write_guard_enforced`**：故意传入 `--work-dir <REPO>/out-bad` -> 断言立即被仓库防污染守卫拦截退出（非 0 退出码），仓库工作树保持 `100%` 干净。
9. **`compat_matrix_fixed_and_regressed_diff`**：模拟同一 `ipa_sha256` 在两轮不同 `git_sha` 下从 `FAIL_MEDIA_CAMERA_SENSOR -> PASS_ALIVE_RENDERED` 及反向退化 -> 断言 `$TMP/work/ipa-compat/compat-matrix.json` 与 `.md` 准确生成 `FIXED` 与 `REGRESSED` 演进标记。
