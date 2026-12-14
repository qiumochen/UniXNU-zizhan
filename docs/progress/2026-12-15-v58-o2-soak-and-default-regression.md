# 2026-12-15 Phase 70 `v58` O-2 多折/触控/深睡耐久实测与默认配置零回归验收报告

- **时间**：2026-12-15 03:30:38 – 05:20:13（UTC+8）
- **源码与内核基线**：`origin/main` `1b07846`（PR #8–#29 均 CI 全绿合入）；双 `defconfig` `v58` 内核未变动（GPU `12d53f7c` / CI `aa202bb3`）；机内 OS 窗口维持 Wave 2 实机验真五件套 `fix-phase66-audit-v88-64g`（`OS d8e0f8ff36e5`、`libpong-ui18.dylib 503b6783`）；**`zizhan_outer_native=0`、`zizhan_cam_ife0=0` 继续保持默认关闭**。
- **物理连接与安全边界**：Mac 前面板 USB-C（内部 Apple USB Hub `ppps` Port 2），每波严格执行干净 `lan-rescue.py reboot` + 满 41 分钟冷静窗（`uptime_s >= 2460 s`、`batt_temp <= 36.0 ℃`、`clean_reboot_gate.verified=true`），连续零拔插秒进 fastboot 推进至 **`7/7`**（`kicks=0`）；全程 100% 静音无人值守（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`、`pong_autoreset=420`）、零物理 UFS 分区写入、零 `work/` 删除、六大密封锚点完整未动。

---

## 一、核心结论（严格区分 `DEVICE_VERIFIED` 与实机客观边界）

1. **波次 A（`phase69-v58-o2-silent`，`4f7d756c`，`zizhan_outer_native=2`）——O-2 多折/触控/双深睡耐久核心链路 `DEVICE_VERIFIED`**：
   - 满 41m 冷静窗第 **`5/5`** 次零拔插秒进 fastboot（`2.805 s`，`kicks=0`），完成新建综合耐久脚本 `tools/zizhan/mac/run-wave-o2-soak.py` 实测并经 Phase 69 加固回程 **`25.122 s`** 一次干净拉回 Android；
   - **5 大项中 4 项一次全绿**：
     - **5× 连续折叠/展开循环（`fold_5x_cycles_ok=true`）**：`hotplug_connected=[1,0]×6`、`SetDisplayDevice=[2,1]×6`、`digital_out_mode_acks=6`、`dispext0_swap_max=120`、`centered_clone_dest_seen=true`（`{0,781,1080,958}`），每次开盖主屏 `disp0` `zc_tag` 严格单调推进（`144 → 444 → 590 → 758 → 928 → 1090 → 1345 → 1366`），0 `backboardd` kill、0 `sb_execs` 增长；
     - **合盖有效视口 `{0,781,1080,958}` 触控交互（`folded_touch_viewport_ok=true`）**：`ZIZHAN_OUTER_TOUCH_LIVE` 实录 **`events=42 / posted=42`**；有效视口内左滑实锤翻到桌面第 2 页（`mean_abs_diff=18.442`, `changed_ratio=0.2828`），右滑精准翻回第 1 页；黑边对照点击 `(540, 300)`（`y < 781`）0 幽灵触控、0 回弹锁屏；
     - **合盖 2× 深睡/电源键双唤醒（`folded_deep_sleep_wake_ok=true`）**：`folded_sleep_off=2`、`folded_wake_desktop=2`、0 `legacy_clock_flashes`、0 `stray_sleep_bounces`、0 Wi-Fi 掉线，每次唤醒外屏均清晰恢复出帧；
     - **健康与红线检查（`zero_regression_and_klog_doctor_ok=true`）**：`health_rc=0`、`Crashes=0`、`zizhan-klog-doctor.py` **`0/12` 红线**（`1,495,866 B`）。
   - **客观记录 2 条实机发现（不掩盖）**：
     - **(i) 合盖 App 抓拍窗口偏短（致 `folded_apps_roundtrip_ok=false`）**：`MobileNotes` 与 `Preferences` 均成功冷启并经 `key home` 顺滑切回桌面（0 崩溃），但首版脚本仅等 `3.0 s` 即截图，而 klog 实测 `MobileNotes` 耗时 `4.8 s` 才完成 exec→Metal 初始化、`Preferences` 耗时 `3.5–8.3 s`，致使 `04-app-notes-outer.png` 落在状态栏+Home 条深色冷启壳上（`mean_luma=0.23`）、`04-app-settings-outer.png` 落在底部半滑入转场帧上（设置菜单中文锐利无撕裂）。已将脚本默认 `--app-wait-s` 从 `3.0 s` 调优至 `6.0 s`（`HOST_VERIFIED`），原始实机结果完整留档不改写。
     - **(ii) 多折黑边旧路径抢跑残影（待后续收敛）**：第 5 次合盖截图 `02-fold-cyc5-outer.png` 居中 `{0,781,1080,958}` 原生桌面清晰无损，但上下黑边区偶发残留旧版 `ZizhanOuterProbe.h` `desktop_worker` 抢跑 `mode=1:1-full` blit 的大图标残影（电源键深睡唤醒切入纯 `mode=O-2` 后残影彻底消失）。本批不修改内核/驱动，交由后续波次或 Carbon R9 收敛。

2. **波次 B（`phase69-v58-default-silent`，`cc681658`，`zizhan_outer_native=0` / `zizhan_cam_ife0=0` 默认关）——默认配置内核与核心路径零回归 `DEVICE_VERIFIED`**：
   - **首跑（`wave-phase70-v58-default-attempt1`，`04:18–04:31 CST`）**：第 **`6/6`** 次零拔插秒进 fastboot（`2.816 s`）；`DU-795` 6/6、`DU-794` Safari B 站完整加载（`805.9 KB`）+ 2× 深睡唤醒（`1.01 MB` / `951.2 KB`）3/3、`DU-796` 5/5 中文 App 均 `0` 崩溃；在 `DU-797` 第 1 次合盖传统时钟（`04:23`）因脚本未对单次 `fold open` 超时重试，落入设计的 `12 s clock-timeout` + `4 s auto-sleep`，顺带实证 **`v58` 默认配置连续 `342,463 ms`（5 分 42 秒）`<1 W` 深睡零伪唤醒**（`spurious=0`, `cpu_off_fail=0`）并经 `autoreset-guard` 自动唤醒回到 ABL fastboot；回收完整 UFS `klog-recovered.txt`（`2,126,925 B`）：`klog-doctor` **`PASS`（`0/12` 红线、`0` 崩溃、`Wi-Fi DHCP direct_fast 3281 ms`、GPU BO 池 `1536 MiB peak 919 fell back +0`、`frames=3362`、`OBS-01 saved=276`）**。
   - **补跑（`wave-phase70-v58-default`，`05:14–05:19 CST`）**：加固 `DU-797` `fold open` 重试与 `open unlock` 后，满 41m 冷静窗第 **`7/7`** 次零拔插秒进 fastboot（`2.776 s`，`kicks=0`），完成 **`18/18` 有效截图**（`DU-795` 6/6 + `DU-794` 3/3 + `DU-796` 5/5 + `DU-797` 5× 折叠/展开 4/4），`OBS-01 saved=284`、`BO 池 1536 MiB peak 884 fell back +0`、`zc_tag=2779`、`sb_execs=0`、`ui_core=0`、`Wi-Fi DHCP direct_fast`，全部 11 项内核与核心守护进程红线均为 `0`，Phase 69 加固回程 **`22.675 s`** 一次干净拉回 Android（fastboot `18.835 s`, `kicks=0`）；补跑中记录到 1 例 22H374 用户态 `LaunchServices` 间歇竞态异常（`MobileSafari` `NSInvalidArgumentException: -[_LSApplicationExtensionRecordEnumerator _remoteObjectInterfaceClass]`，致该跑 `health_rc=1` / `objc_uncaught_exc=1`，首跑同镜像同路径 `0` 崩溃，与 `v58` 内核/驱动无关）。
   - 收尾已于 `05:20:12 CST` 执行 1× 干净 `lan-rescue.py reboot`，手机在 cool idle Android 待命。

---

## 二、波次 A（O-2 耐久实测 `wave-phase70-v58-o2-soak`）逐项数据

| 指标 | 实测结果 | 判定 |
| --- | --- | --- |
| 41m 冷静窗 & `usb-attach` | `uptime_s=2530 s`, `26.4 ℃`, `fastboot boot 2.805 s`, `kicks=0`（连续 `5/5`） | **PASS** |
| 5× 折叠/展开循环 | 5/5 轮 `folded_lid=1/view=3/inner_pwr=1`, `unfolded_lid=0/inner_pwr=1`, `zc_tag: 144→444→590→758→928→1090→1345→1366` | **PASS**（注：第 5 轮黑边见 1:1 抢跑残影） |
| `dispext0` 建链与呈现 | `hotplug=[1,0]×6`, `SetDisplayDevice=[2,1]×6`, `digital_out_mode_acks=6`, `dispext0_swap_max=120`, `native_frame_max=4`, `dst={0,781,1080,958}` | **PASS** |
| 合盖有效视口触控 | 黑边 `(540,300)` 0 误触/0 锁屏；左滑 `(960,1520)→(120,1520)` 翻至第 2 页（`mean_abs_diff=18.442`）、右滑翻回；`ZIZHAN_OUTER_TOUCH_LIVE events=42 posted=42` | **PASS** |
| 合盖 App 打开与回桌面 | `Notes` & `Settings` 均冷启并 `key home` 回桌面（0 崩溃）；因首版 `3.0 s` 抓拍早于冷启完成，`notes_shot_ok=false`（已调优默认 `6.0 s`） | **PARTIAL（冷启等待偏短）** |
| 合盖 2× 深睡电源键唤醒 | 2/2 次 `sleep_ms=6000` 恢复出帧（`folded_sleep_off=2`, `folded_wake_desktop=2`, `legacy_clock_flashes=0`, `stray_sleep_bounces=0`, `wifi_drops=0`） | **PASS** |
| 健康、红线与回程 | `health_rc=0`, `Crashes=0`, `klog-doctor 0/12`（`1,495,866 B`）, `o3_kills=0`, `sb_execs=0`; 回程 fastboot `18.848 s` → Android `25.122 s`（`kicks=0`） | **PASS** |

---

## 三、波次 B（`v58` 默认配置零回归 `phase69-v58-default-silent`）双跑对照

| 指标 | 首跑（`wave-phase70-v58-default-attempt1`） | 补跑（`wave-phase70-v58-default`） | 结论 |
| --- | --- | --- | --- |
| 41m 冷静窗 & `usb-attach` | `2525 s`, `26.5 ℃`, `2.816 s`, `kicks=0`（连续 `6/6`） | `2513 s`, `26.5 ℃`, `2.776 s`, `kicks=0`（连续 `7/7`） | **PASS** |
| `DU-795` 6 款系统 App | 6/6 有效截图，0 崩溃 | 6/6 有效截图，0 崩溃 | **PASS** |
| `DU-794` Safari + 2× 深睡唤醒 | 3/3（`805.9 KB` / `1.01 MB` / `951.2 KB`），0 崩溃 | 3/3 截图；偶发 1 例 22H374 `LaunchServices` `NSInvalidArgumentException`（`MobileSafari` `SIGABRT`） | 内核零回归；记录偶发用户态异常 |
| `DU-796` 5 款中文 App | 5/5 有效截图，0 崩溃 | 5/5 有效截图，0 崩溃 | **PASS** |
| `DU-797` 5× 折叠/展开 | 第 1 次合盖脚本未重试 `fold open` → 实证 **`342.46 s` `<1 W` 深睡**（`spurious=0`, `cpu_off_fail=0`） | 加固脚本后 **5/5 循环 4/4 截图**（共 `18/18`），`OBS-01 saved=284`, `zc_tag=2779` | **PASS** |
| GPU BO 池 / 内核红线 / DHCP | `1536 MiB peak 919 fell back +0`, `0/12` 红线, `0` 崩溃, `direct_fast 3281 ms`, `frames=3362` | `1536 MiB peak 884 fell back +0`, 11/11 内核与核心守护进程红线=0, `objc_uncaught_exc=1`, `direct_fast` | **内核零回归** |
| 回程拉回 Android | `autoreset-guard` 回 fastboot → 纯内存拉回 Android（`24.56 s`） | 加固 `return_to_android_from_ios` 一次成功（fastboot `18.835 s` → Android **`22.675 s`**, `kicks=0`） | **PASS** |

---

## 四、可复现工具与主机回归（`HOST_VERIFIED`）

- 新增独立 O-2 综合耐久 runner：[tools/zizhan/mac/run-wave-o2-soak.py](../../tools/zizhan/mac/run-wave-o2-soak.py)（不破坏既有 `run-wave-outer-o2.py`），内置零依赖标准库 PNG 解码/ROI 非黑与帧间像素差比对、`klog-doctor` 0/12 红线自动验收、41m 冷静窗 + 温控门禁、以及 Phase 69 加固回程。
- 新增离线单元测试：[tools/zizhan/tests/run-wave-o2-soak.py](../../tools/zizhan/tests/run-wave-o2-soak.py)（已接入 `check-daily-use-host.py`），覆盖静音与隐私红线、PNG ROI 解码、5/5 PASS 与触控未投递/画面无变化/时钟闪现/`backboardd` kill 回归检测。
- 后续动作：
  1. 保持默认开关 `zizhan_outer_native=0`、`zizhan_cam_ife0=0` 不变；
  2. 结合 Carbon R9（`dispext0` 全屏 `1080×2520` 扩展模式探索）一并消除 `ZizhanOuterProbe.h` 多折时旧版 `1:1-full` 抢跑 blit 与 `dispext0` 清黑竞态；
  3. 白天用户有空时进行 `PARK-02`（`OBS-11` 亮场实拍）与 `M4` 引导菜单在场签收（可顺带体验 O-2 外屏）。
