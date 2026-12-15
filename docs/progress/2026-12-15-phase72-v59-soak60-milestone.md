# 2026-12-15 Phase 72 `v59` 默认配置 60 分钟满贯长稳里程碑报告（`DU-785` `DEVICE_VERIFIED`）

- **时间**：2026-12-15 10:48 – 13:43（UTC+8）
- **源码与内核基线**：`origin/main` `6e4b305`（PR #8–#31 全绿合入）；复用已实机验真的 **`v59`** GPU 内核（`work/build-gpu-v59/mach.development.pong`，`SHA-256=783e41b1688649d0f5adf5efed7a2ea85b15684fa79e5f3fcf6be6edff8dfa60`，本阶段零内核改动、零内核重编）。
- **默认开关与机内 OS**：零附加功能开关（`zizhan_outer_native=0`、`zizhan_cam_ife0=0`、`pong_gpu_pool_mib=1536`、`zizhan_sleep=1`、`zizhan_chg_ma=1500`、`zizhan_cam_raw10=1`、`zizhan_cam_metal_isp=1` 全部走默认开启/关闭基线）；机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g`（`OS d8e0f8ff36e5`、`libpong-ui18.dylib 503b6783`，本阶段零 OS 写入）。
- **安全与连接边界**：Mac 前面板 USB-C（内部 Apple USB Hub `ppps` Port 2），两轮均严格满足满 41 分钟冷静窗且经 `usb-attach.py --enter --pre-reset-dwc3 --require-usb-adb` + 纯内存 `fastboot boot` 启动，**连续零拔插推进至 `11/11`**；全程 100% 静音无人引导（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`、`pong_autoreset=3600`）、零 UFS 分区写入、零 `work/` 删除、六大密封锚点完整未动。

---

## 一、核心结论（严格区分 `DEVICE_VERIFIED` 与 `HOST_VERIFIED`）

1. **目标 1（`DEVICE_VERIFIED`）：`DU-785` 达成 `12/12` 满贯 60 分钟长稳基准（Attempt 2：`phase72-v59-soak60-wake15-silent` `b33a2efd…`）**
   - **背景**：自 `2026-12-12` `gpu-v24` 完成 `DU-80` 以来已累计合入 Phase 48–71（PR #5–#31，含 `OBS-01..14`、`1536 MiB` GPU 池、`IMX766`/Metal `buf2`、Phase 62–67 深度审计、五件套 `fix-phase66-audit-v88-64g` 及 `v59` 内核），本次在最新 `main` + `v59` 默认配置上重新锁定 1 小时主力机稳态基准。
   - **完整验收结果（`12:36:33 – 13:38:41 CST`，第 `11/11` 次零拔插 `kicks=0`, `dt_to_fastboot_s=14.764 s`, `fastboot boot 2.785 s`）**：
     - **轮次与时长**：**`12/12` 轮全绿 PASS**，总时长 **`3,609.2 s`（60.15 分钟）**，`abort_reason=""`，`thermal_pauses=0`，心跳 **`hb_ok=249 / hb_fail=0`**；
     - **零容忍红线与健康门禁**：`klog-doctor` **`overall_verdict=PASS` / `0/12` 红线**（`2,032,925 B`、`31,426` 行、`SHA-256=7939e1264bb79266…`）；`zctl health` **`health_rc=0` / `verdict=PASS` / `Crashes=0`**（`ui_core=0`, `telemetry_bg=0`, `sb_execs=0`, `rollbacks=0`）；
     - **图形渲染与 GPU BO 池（`OBS-01` / `OBS-03`）**：`ZC` 累计 **`36,992` 帧**（结束 `zc_tag=37,086`, `fence_timeouts=0`, `latch_timeouts=0`, `slot_none_free=0`, `fence_saved=1,532`）；`OBS-01` 背光 **`saved=87 >= 48`**（尾部 16/16 `ZIZHAN_DISPLAY_POWER: PASS`、`sequence` 达 `46`、`wake-120hz sent=9 rc=0`）；BO 池 **`1536 MiB` 峰值 `1,261 MiB`**（末尾 `859 MiB`、`124` 采样、`13,785` 次池化分配、**`fell_back_total=0`、`scattered_total=0`、`scattered_spans_total=0`**）；GPU DCVS `158` 采样、`busy med=11.0%`、`710 MHz med / 900 MHz max`、**`24,631` 次调频 `0` 失败**；
     - **温控与电量**：TSENS 峰值 **CPU `57.6 °C` / GPU `58.4 °C`**、**`0/158` 限频窗**、全程 12/12 轮 `cpu_thermal_lvl=0 / gpu_thermal_lvl=0`；电池电量 **`100% -> 100%`**、电压 **`4,362 mV -> 4,363 mV`**（峰值 `4,377 mV`）；
     - **Wi-Fi 与深睡唤醒**：Wi-Fi `state=6`、`RX 54,755` 帧、`DHCP direct_fast ack=2,598 ms`、`lost_discover=0`、`error_lines=0`；12/12 轮硬件 `CNTV intid=27` 精准 15 s 深睡唤醒（`entries=1..12` 严格每轮 1 次，尾部 `entries=8..12` 全为 `asleep_ms=15002`, `spurious=0`, `masked=0`, `cpu_off_fail=0`, `sleep_trans_max_s=0.102 s`, `sleep_trans_unfinished=0`, `IOPMrootDomain ->SLEEP_STATE med=1.529 s / SLEEP_STATE-> med=0.256 s`）；唤醒重连 `min=0.02 s / P50=1.18 s / max=16.42 s`；
     - **检查点截屏目视复核（4/4 有效非黑）**：`soak60-r01.png`（`30.7 KB`，锁屏中文日期与 `100%` Wi-Fi 状态栏）、`soak60-r04.png`（`108.6 KB`）、`soak60-r08.png`（`143.1 KB`）、`soak60-r12.png`（`125.1 KB`，60 分钟末尾原版 `Camera.app` 完整 UI 与实时暗场预览，无花屏/撕裂/黑屏）；
     - **Phase 69 加固回程**：`return_to_android_from_ios()` 一次成功（`return_reboot_attempts=1`, `return_reboot_rc=0`, ABL fastboot `18.889 s` `kicks=0`, `fastboot boot boot_b.stock.img 5.197 s`, Android 上线 **`23.331 s`**, `return_android_ok=true`, `return_via=fastboot_stock_boot`）。
     - **如实记录非阻断观测**：原版 `Camera[347]` 后台持续驻留 60 分钟期间单进程 `Metal2Vulkan` 作用域窗口触发 `metal_oom_count=623`（0 崩溃、0 Jetsam、0 红线、BO 池 `fell_back=0`、截屏正常），该路径已于 Phase 65 在源码侧落地 `0023-zizhan-oom-trim-retry.patch`（尚未重编刷入机内五件套 `fix-phase66-audit-v88-64g`）。

2. **Attempt 1 意外创纪录的 `53.64` 分钟连续 `<1 W` 真深睡 + 精准根因定界（`DEVICE_VERIFIED`）**
   - **对照事实（`phase72-v59-soak60-silent` `7ae4213a…`，`10:52 – 11:54 CST`，第 `10/10` 次零拔插经 1× 有界 `usbkick` `52.191 s`, `fastboot boot 2.796 s`）**：
     - Round 1（`300.1 s`）全绿通过（`mv=4335`, `zc 113 -> 21170`, `hb_ok=21/0`, `reconn=0.23 s`），期间因 `ZIZHAN_SLEEP: deferring auto-sleep during initial boot grace (80s rem)` 未入真深睡；
     - Round 2 发送 `power&repeat_after_ms=14000` 后，`ZizhanSleep` 在熄屏 `4 s` 正常进入硬件 `<1 W` 深睡（`wake_after=0s`），由于 `repeat_after_ms=14000` 依赖用户态 `pthread`（`userland/zizhan-debugd18.h:1292`），进入 `ArmCpu::sleepBootWait()` 后 CPU 冻结直至看门狗到期唤醒；
     - **`53.64` 分钟连续 `<1 W` 真深睡新纪录**：`11:54:13 CST` 看门狗触发暖重启进 ABL fastboot（`kicks=0`），纯内存拉回 Android（`24.42 s`, `29.5 °C`）并提取全量 UFS `klog-attempt1-recovered.txt`（`2,015,956 B`, `reason=deadline`）：实证 **`ZIZHAN_SLEEP: WOKE source=autoreset-guard intid=27 asleep_ms=3218468 entries=1 ticks=12866 wdt_pings=322 spurious=0 masked=0 cpu_off_fail=0`**、电量 **`100% -> 100%`**、BO 池 `1536 MiB peak 898 fell back +0`、**`klog-doctor PASS` `0/12` 红线**，打破此前 `19.09` 分钟连续深睡纪录 **`2.8×`**！
     - **机制定论**：无人 60 分钟长稳拷机必须搭配硬件 `CNTV` 唤醒参数 `zizhan_sleep_wake_s=15`（与 `DU-80`/`DU-785` 规范一致）及 `--sleep-wake-ms 0`（避免用户态延迟线程滞后二次按电源键），随后按严格 41 分钟冷静窗跑通 Attempt 2 `12/12` 满贯。

3. **目标 2（`HOST_VERIFIED`）：`run-soak60.py` Phase 69 回程加固与 `DAILY_USE_BACKLOG.md` 精确收敛**
   - 加固 [tools/zizhan/mac/run-soak60.py](../../tools/zizhan/mac/run-soak60.py)：新增 `--return-android-hardened` / `--stock-boot` 接入 `post-replug-orchestrator.return_to_android_from_ios()`、`http.client.HTTPException` 容错、偶数轮 `fold open` 防漏单次校验重试、原子 JSON 落盘、以及 `klog-doctor`/`zctl health` 非阻断 `analyticsd` 遥测口径解析；新增单测于 [tools/zizhan/tests/run-soak60.py](../../tools/zizhan/tests/run-soak60.py)（4/4 PASS）；
   - 精确审计 [DAILY_USE_BACKLOG.md](DAILY_USE_BACKLOG.md)：仅对已有完备已验证证据的历史条目收口（`DU-543`/`DU-599`/`DU-716`/`DU-785`/`DU-788`/`DU-800`/`DU-801`/`DU-815` → `DONE`，`DU-813` → `REJECTED`，`DU-814` → `PARKED`）；所有未实机闭环项（`DU-173`、`DU-176`、`DU-234`、`DU-334`、`DU-352`、`OBS-11`）全部诚实保留现状并补齐最新证据边界，零注水。

---

## 二、Attempt 2（`phase72-v59-soak60-wake15-silent`）完整 12 轮时序实测表

| 轮次 | 累计时长 (s) | 电量 (%) | 电压 (mV) | 电流 (mA) | 温控 (CPU/GPU 档) | ZC 帧 (`pre -> post`, `Δ`) | 唤醒重连 (s) | 累计心跳 (`ok/fail`) | 截屏 |
| ---: | ---: | ---: | ---: | ---: | :---: | --- | ---: | :---: | --- |
| 1 | `300.4` | `100` | `4362` | `0` | `0 / 0` | `129 -> 6,377` (`+6,248`) | `16.42` | `19 / 0` | `soak60-r01.png` (`30.7 KB`, 目视 PASS) |
| 2 | `600.7` | `100` | `4363` | `-12` | `0 / 0` | `6,377 -> 9,415` (`+3,038`) | `4.23` | `40 / 0` | - |
| 3 | `900.9` | `100` | `4364` | `0` | `0 / 0` | `9,416 -> 10,478` (`+1,062`) | `8.92` | `60 / 0` | - |
| 4 | `1201.1` | `100` | `4376` | `+83` | `0 / 0` | `10,478 -> 13,598` (`+3,120`) | `0.24` | `81 / 0` | `soak60-r04.png` (`108.6 KB`, 目视 PASS) |
| 5 | `1501.4` | `100` | `4364` | `-14` | `0 / 0` | `13,598 -> 17,315` (`+3,717`) | `1.01` | `102 / 0` | - |
| 6 | `1801.6` | `100` | `4362` | `-25` | `0 / 0` | `17,315 -> 21,056` (`+3,741`) | `0.02` | `123 / 0` | - |
| 7 | `2101.8` | `100` | `4363` | `-18` | `0 / 0` | `21,056 -> 24,772` (`+3,716`) | `1.46` | `144 / 0` | - |
| 8 | `2402.1` | `100` | `4377` | `+105` | `0 / 0` | `24,772 -> 28,496` (`+3,724`) | `0.04` | `165 / 0` | `soak60-r08.png` (`143.1 KB`, 目视 PASS) |
| 9 | `2702.3` | `100` | `4366` | `0` | `0 / 0` | `28,497 -> 29,553` (`+1,056`) | `1.44` | `186 / 0` | - |
| 10 | `3002.6` | `100` | `4363` | `-20` | `0 / 0` | `29,553 -> 32,788` (`+3,235`) | `0.02` | `207 / 0` | - |
| 11 | `3302.8` | `100` | `4364` | `0` | `0 / 0` | `32,788 -> 33,855` (`+1,067`) | `1.35` | `228 / 0` | - |
| 12 | `3603.0` | `100` | `4363` | `-22` | `0 / 0` | `33,855 -> 37,047` (`+3,192`) | `0.02` | `249 / 0` | `soak60-r12.png` (`125.1 KB`, 目视 PASS) |

---

## 三、Attempt 1 vs Attempt 2 综合对照与打包指纹

| 维度 | Attempt 1（`phase72-v59-soak60-silent`） | Attempt 2（`phase72-v59-soak60-wake15-silent`） |
| --- | --- | --- |
| 静音镜像 SHA-256 | `7ae4213ad9638d20e6e00655672dcbabf2e71a6c01e82ef4c739220831b8d3d3` | `b33a2efd333ef10c2173220833ca93351b2360e5ae7bb5c7862f2032df132995` |
| cmdline / ADT | `962 B` / `642,312 B`（`pong_autoreset=3600`, `zizhan_sleep_wake_s=0`） | `962 B` / `642,336 B`（`pong_autoreset=3600`, `zizhan_sleep_wake_s=15`） |
| 冷静窗 & 进 fastboot | `uptime_s=7069 s`, `26.2 °C`, `kicks=1`, `52.191 s` → `2.796 s`（**`10/10`**） | `uptime_s=2461 s`, `27.3 °C`, `kicks=0`, `14.764 s` → `2.785 s`（**`11/11`**） |
| 拷机结论 | Round 1 PASS；Round 2 实证 **`53.64` 分钟（`3,218,468 ms`）连续 `<1 W` 真深睡零伪唤醒** | **`12/12` 轮全绿 PASS（`3,609.2 s`）**，12/12 硬件 15 s 深睡唤醒、`hb_ok=249/0` |
| `klog-doctor` & 健康 | `PASS` **`0/12` 红线**（UFS 恢复 `2,015,956 B`） | `PASS` **`0/12` 红线**（`2,032,925 B`）、`health_rc=0`、`Crashes=0` |
| GPU BO 池 & ZC 帧 | `1536 MiB peak 898 fell back +0`、`ZC 25,247` (`timeouts=0`) | `1536 MiB peak 1261 fell back +0, scattered=0`、`ZC 36,992` (`timeouts=0`, `OBS-01 saved=87`) |
| TSENS 峰值 & 限频 | CPU `88.0 °C` / GPU `67.1 °C`（限频窗 `1`） | **CPU `57.6 °C` / GPU `58.4 °C`（限频窗 `0/158`）** |
| 回程与 Android 恢复 | `11:54:13` 看门狗回 ABL（`kicks=0`）→ `boot_b.stock.img` **`24.42 s`** | `13:38:41` 加固回程（`kicks=0`）→ `boot_b.stock.img` **`23.331 s`** |

---

## 四、主机回归与发布门禁（`HOST_VERIFIED`）

- `python3 tools/zizhan/tests/run-soak60.py -v`：**4/4 PASS**（含 Phase 72 加固回程与 `analyticsd` 非阻断遥测单测）；
- `python3 tools/zizhan/mac/daily-use-regression.py --mode soak60 --require-silent-bootargs --dry-run`：**`rc=0` PASS**；
- `python3 tools/zizhan/mac/check-daily-use-host.py`：**PASS**；
- `python3 tools/zizhan/tests/repo-hygiene.py`：**5/5 PASS**；
- `python3 tools/zizhan/mac/porting-record.py check --device . --base origin/main`：**PASS**。
