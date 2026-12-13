# 2026-12-13 重插复通后 `v46` 三波实机真判据记录（`DU-812` O-2 / `OBS-11` `RAW10_XL` Metal SoftISP / `DU-794..797`）

- **时间**：2026-12-13 17:15 – 19:50（UTC+8）
- **源码基线**：`origin/main` `153a74d0b3f74f7f05a60791a4e5391aafa9577e`（PR #11 已全绿合入，双核 `build-ci-v46` `379e64c3` / `build-gpu-v46` `9db6e349`，所有未终判开关维持默认关闭：`zizhan_outer_native=0`、`zizhan_cam_ife0=0`）
- **安全边界**：100% 静音无人值守（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`daily-use-regression.py --mode daily --dry-run` PASS）、零物理 UFS 分区写入、完整保留六大密封锚点与全部 OS 回退链。

---

## 一、三波执行总览

| 波次 | 镜像 / OS 窗口 | 冷静窗 & `usb-attach` | 实机真判据结论 | 关键开关决策 |
| --- | --- | --- | --- | --- |
| **Wave 1 (`DU-812` O-2)** | `out/phase54-v46-o2-silent` (`a250221d`) + `fix-phase53-v77-64g` | `uptime_s=2466 s` (`27.0 ℃`), **`PASS` (`2.820 s`)** | **`FAIL`（根因明确）**：`dispext0` 原生 `1080×2520` 出图 `swap #600` + 电源键唤醒通 + 0 `backboardd` kill / 0 崩，但 `dispext0` 抢占 `IOMobileFramebuffer` 主屏匹配致内屏 `disp0` 全程 `zc_tag=0` 黑屏，且窄屏桌面小组件重叠 | 维持 `zizhan_outer_native=0` 默认关 |
| **Wave 2 (`OBS-11` / `DU-14` / `DU-173`)** | OS 增量刷入 **`fix-phase54-v46-raw10xl-v78-64g`** (`OS f463eabdfc78`, `UI 89abe9eabe4c`, `ZizhanAudio.driver 459be146`) + `out/phase54-v46-cam-silent` (`aaa68e16`) | `uptime_s=2466 s` (`27.0 ℃`), **`PASS` (`2.817 s`)** | **硬件与内核管线 `PASS` / `obs11-camera-grader.py` 客观定级 `FAIL`（暗场 + `metal_us_median=33.4 ms`）**：`IMX766` `3.93 MiB` `RAW10_XL` (`raw10_mode=2`, `raw10=1`) 打通，`isp_us` 从 `333 ms` 降 **~35×** 至中位数 **`9.35 ms`** (`p90=9.90 ms`)，连续稳定 **`547/547` 帧零回退 `OV13B10`**，Turnip Metal 2×2 实机跑通，`DU-173` 连拍 4 张并回显缩略图，0 崩溃，`Health verdict=PASS`；但用户态 `metal_us_median=33,356 us` 超过 `20 ms` 且手机扣桌面属暗场（`luma8=1`） | 维持 `zizhan_cam_ife0=0` 默认关，待用户态 Metal 提速与白天有光实拍签收 |
| **Wave 3 (`DU-794..797`)** | `out/phase54-v46-default-silent` (`3b9da77b`) | `uptime_s=2467 s` (`27.1 ℃`), **`NO_FASTBOOT`** (`seen_fastboot_objects=false`) | **`BLOCKED / HARD-PARKED`（零重试止损）**：新端口在 Wave 2 回程 ABL 未枚举超时自动回安卓后，满 41m 冷静窗再入 ABL 仍命中 `NO_FASTBOOT`，按红线零重试停放 | 停放待下次物理重插或后续调度 |

---

## 二、Wave 1：`DU-812` 外屏原生化 O-2（`dispext0`）实机真判据剖析

### 1. 已验证的正向突破
- `0060-zizhan-outer-native-o2.patch` 成功注册 `dispext0`（`1080×2520 @ 120 Hz, display-id=2`），并被 `IOMFB_FDR_Loader[69]`、`backboardd[43]`、`thermalmonitord[38]`、`MobileGestaltHelper[90]`、`PerfPowerServices[60]`、`fitcored[149]`、`WorldClockWidget[315]`、`AppStoreWidgetsExtension[318]` 原生打开。
- `backboardd` 向 `dispext0` 连续提交 600+ 帧（`O-2 dispext0 swap #600`, `ZIZHAN_OUTER_NATIVE frame #300`），全程 **0 `backboardd` kill**、**0 SpringBoard 重启（`sb_execs=0`）**、**0 崩溃（`Crashes=0`）**、**0 传统时钟闪烁（`legacy_clock_flashes=0`）**、**0 Wi-Fi 掉线**。
- 外屏实拍截图（`03-o2-folded-outer.png` 与电源键熄屏→再按电源键唤醒后的 `03b-o2-folded-after-power-wake.png`）均呈现清晰锐利的 `1080×2520` 状态栏与底部 Dock，且两次截图间时钟秒针正常推进，证实合盖态电源键唤醒与无解锁弹回路径有效。

### 2. 实机捕获的三项真实缺陷（判定 `FAIL` 的依据）
1. **主屏匹配被 `dispext0` 抢占（致命）**：`dispext0` 与主屏 `disp0` 同属 `IOMobileFramebuffer` 类且后注册，在 IOKit 匹配链表中抢占首位，导致 `backboardd` 全量绑定至 `dispext0`，内屏 `disp0` 全程未收到任何合成帧（`inner_pwr=1 zc_tag=0`），内屏截图全部返回 `HTTP 503 fb_unavailable (errno=16)`，开盖后 `o3_fail_04_unfold_inner_alive=false`，`Health verdict=FAIL`。
2. **外屏窄屏桌面小组件视觉重叠**：由两张外屏实拍图直观确认，SpringBoard 仍按 iPad 宽屏桌面布局坐标摆放小组件，在 `1080×2520` 竖屏下与左侧 App 图标列明显重叠（仅看脚本日志无法发现，必须结合实图定性）。
3. **控制面 `sysctl` 权限受限**：`POST /api/sysctl` 写 `kern.zizhan_outer_mode` 返回 `HTTP 400 sysctl_write_failed (errno=1 EPERM)`，未能验证外部 sysctl 热插拔切换（仅在 `fold open` 路径观测到 `hotplug connected=0`）。

**后续方向**：下一步需修正 `0060` 中 `dispext0` 的 IOKit 注册顺序/匹配属性（保证 `IOMobileFramebufferGetMainDisplay()` 恒定命中内屏 `disp0`，仅扩展副屏通道匹配 `dispext0`），同时评估是否需要结合窗口/网格布局适配或专门修复轮次解决窄屏组件重叠问题。

---

## 三、Wave 2：OS 窗口刷新（`v78`）与 `OBS-11` / `DU-14` `RAW10_XL` Metal SoftISP 实机验真

### 1. OS 窗口刷新（`fix-phase54-v46-raw10xl-v78-64g`）
- 经 `os-trial-edit.py` 增量写入 `/data/hackios/root-64g.img`（5/102 块变化，回退锚点 `fix-phase53-v77-64g` / `fix-phase52-v76-64g` / `root.img` 原封未动）：
  - `OS SHA-256`: `bbcd58216735 -> f463eabdfc78`
  - `/pong/libpong-ui18.dylib`: `1fb56162f81f -> 89abe9eabe4c`（含 `v46` `RAW10_XL` 4 MiB + Metal 2×2 超采样 + `0.92` JPEG + Phase 55 `DU-173` 连拍防抖/串行相册落盘门禁）
  - `/pong/audio-hal18/ZizhanAudio.driver`: 同步刷新至 Phase 55 `459be146af46`（含 `ZizhanAudioWakeSync.h` 深睡/SSR 多回调过期前跳防静音加固，`Info.plist` 字段与 `v74` 一致）
- `app-preflight.py` 全盘 SHA-256 回读 `PASS`，随即经 `lan-rescue.py reboot` 干净重启回 Android。

### 2. `IMX766` `RAW10_XL` + Adreno 730 Metal SoftISP 实机数据
- **硬件锁定与出流**：`IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 prof=0 settle=0x15 bd=0x4000 bus0=0x0 wm24=0x9f540000 fifo=0x1`，`OPEN PASS req_pos=1 hw_pos=1 res=2048x1536->960x720`，`ZIZHAN_CAM_STREAM: raw10_mode=2`，连续稳定出流 **`547/547` 帧零回退 `OV13B10`**；`DW9800V` 精扫 AF 一次锁焦（`ZIZHAN_CAM_AF: LOCKED dac=860 discarded=10`）；关闭时 `SMMU teardown disabled=1`、`rails_off=1`、`Health verdict=PASS`、`Crashes=0`。
- **内核 `isp_us` 暴降 ~35×**：全部 13 个内核稳态样本均走 `raw10=1`，**`isp_us_median = 9,348 us`（`9.35 ms`）、`isp_us_p90 = 9,903 us`（`9.90 ms`）**，较 `v43` CPU SoftISP（`333 ms`）提速约 **35×**，大幅优于 `< 20 ms` 目标。
- **用户态 Turnip Metal 2×2 实机跑通与瓶颈定位**：`Zizhan avcap18: METAL_ISP READY dev=Turnip Adreno (TM) 725 out=960x720 post=1`，持续跑满 `frame#1..480+`；但首帧管线编译耗时 `1,082 ms`，稳态含 `post=1` 同步等待中位数 **`metal_us_median = 33,356 us`（`33.4 ms`，区间 `19.2–39.7 ms`）**，触发 `obs11-camera-grader.py` 硬判据 `metal_us_median=33356 >= 20000`。
- **`DU-173` 连拍/相册落盘实拍验证**：实拍前后对比显示顶部状态栏由 `已拍 0 张` 推进至 `已拍 4 张`，左下角缩略图实时渲染实拍内容，全程 0 崩溃；桌面近距暗场纹理无明显绿偏（`green_over_r=0.908`, `green_over_b=0.961`）。
- **新 `ZizhanAudio.driver` 实机验证**：`audiomxd[89]` 成功加载新 `ZizhanAudio.driver` 并完成 `StartIO result=0`。
- **客观定级**：`obs11-camera-grader.py` 输出 `verdict=FAIL`（`scene_class=dark`, `obs11_ready=false`, `hard_failures=["metal_us_median=33356 >= 20000"]`）。因此继续保持 **`zizhan_cam_ife0=0` 默认关**，下一步针对用户态 Turnip Metal `33.4 ms -> <20 ms` 做双缓冲/异步提交或 2×2 shader 带宽优化，并安排白天有光实拍签收（`PARK-02`）。

---

## 四、Wave 3 与 USB-C 新端口 `NO_FASTBOOT` 对比证据

- 物理重插后手机改挂至前面板新端口（由原 Port 2 变为 Port 1），连续达成 **2/2 次 41m 冷静窗 `usb-attach` 秒进 fastboot**（Wave 1 `2.820 s`、Wave 2 `2.817 s`）。
- 但在 Wave 2 结束经 `zctl reboot fastboot` 返回 ABL 时，回程 ABL 首次出现 USB 未枚举（单次有界 `usbkick` 未拉起，遵守零重复 kick 红线；ABL 约 15 分钟自动超时于 `19:04 CST` 自行回到 Android 且有线 ADB 恢复正常）。
- 随后按严格 41 分钟冷静窗（`uptime_s=2467 s`, `27.1 ℃`, `usb_state=CONFIGURED`）于 `19:44 CST` 发车 Wave 3（`out/phase54-v46-default-silent`），经完整 LAN `dwc3` 预复位与 2× 有界端口复位后再次命中 **`NO_FASTBOOT`**（`seen_fastboot_objects=false`, `needs_physical_replug=true`）。
- **结论与止损动作**：新端口 Port 1 与原端口 Port 2 行为一致——一旦出现未枚举的 ABL 超时周期，后续仅靠软件复位与冷静窗仍会再次命中 `NO_FASTBOOT`。按零重试止损红线立即停放 Wave 3（`DU-794..797`），等待 ABL 自动回原厂 Android，后续视需要择机物理重插后再发车。
