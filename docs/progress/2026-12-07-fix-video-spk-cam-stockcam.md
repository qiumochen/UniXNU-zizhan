# 2026-12-07 在场反馈专项修复、原版相机 UIKit 接管与 USB 恢复加固

时间：2026-12-07 晚（UTC+8）｜分支：`wip/2026-12-06-fix-cb-cm-wifi`（基线 `1b485dd4de868ac19720362975177d913d497ad1`）

## 结论

针对 2026-12-07 在场验收反馈（外屏已确认签收“没什么问题了”；余下三项为 B 站/Safari 加载慢且闪黑白花屏、底部扬声器 `0x42` 在听筒/双扬切换后无声、室内相机画质偏暗模糊偏色），叠加原版桌面 `Camera.app` 闪退与 USB `NO_FASTBOOT` 鲁棒性加固，本轮在独立 worktree 完成全部内核、用户态与测试基建改动：

1. **Safari / B 站慢缓冲与黑白花屏（两处根因同时修复）**：
   - **Wi-Fi 活跃突发窗口**（`drivers/PongWifi/PongWifiMsi.h`、`drivers/PongWifi/PongWifiPlatform.cpp`）：在亮屏且过去 `250 ms` 内有收发帧/`pong_wifi_wake` 活动时，将软件轮询周期从 `100 ms` 自动拉高到 `1 ms`（`PONG_WIFI_ACTIVE_IDLE_MS=1` / `PONG_WIFI_ACTIVE_RAISE_MS=1`），空闲 `250 ms` 后自动回退 `5/100 ms`、熄屏回退 `50/500 ms` 与 `ASPM L1`。同步完成 GIC SPI140 硬件 MSI 路由审计（SM8475 PCIe0 走外部 GICv3/ITS，保留零风险 `1 ms` 突发轮询，不冒进改写 RC 寄存器）。
   - **禁用 QuartzCore Detached Video Overlay**（`userland/ui_compat18.c`）：`backboardd` 设置 `CA_DISABLE_DETACHED=1`，并对 22H374 `QuartzCore`（UUID + prologue 校验，回退开关 `zizhan_ca_detach=1`）中的 `IOMFBDisplay::detachable_layer_impl`（`0x184613280`）与 `AppleDisplay::detachable_layer_impl`（`0x1844a8000`）打 `mov w0, #0; ret` 补丁，禁止视频层脱轨到 `MiniIOMobileFramebuffer` 未接管的 `layers 0x2/0x4/0x6/0x7` 硬件通道，全部经 Adreno Metal 合成器单层输出（首轮静音实机 `fix-1207-echo42-dry` 已在 `klog` 实证 `Pong UI18: 22H374 disable IOMFBDisplay detach selected`）。
2. **底部扬声器 `0x42` 听筒↔双扬热切换 + 静音 TDM slot 1 硬件回环诊断**：
   - `drivers/PongPower/{ZizhanAmpPulse.h,ZizhanCs35l41.h,ZizhanCs35l41.c,ZizhanSe15Prepare.cpp}`：新增 `zizhan_pulse_set_level()` 与 `daemon_amp_poll()` 会话中模式变更热切换（实时更新 `0x40` 音量档位、动态布防/撤防 `0x42`、在 `daemon_amp_disarm()` 与热切换重置单次 `5` 次预算，并打印 `0x40`/`0x42` 实时寄存器快照），同时扩展静音自测 `zizhan_audio_echo=2`（仅 `dry=1`）把底扬 `chip=1 (0x42)` 的 `ASPRX1 -> ASPTX1` 经 GPIO122 回环，用于无人值守硬件验真底扬 TDM slot 1 是否收到有效音频流。
3. **相机主摄 `IMX766` 完整 `IFE_0` RDI0 硬件链路 + 室内长曝光/软 ISP 调优**：
   - `drivers/PongPower/{ZizhanCamIsp.h,ZizhanCamStream.h}`：实现 `CAM_CC_PLL3`（`0x3000`, `L=0x2d` `864/432 MHz`）、`ife_0_gdsc` + `csid_clk_src` + `ife_0_clk_src(src=6)` 门控、`csid_top@0x0acb6000` + `CSID_0@0x0acb7000` + `VFE_0@0x0ac62000` `WM24`（`COMP_GRP_14=BIT(14)`）原生 RAW10 抓帧，自动探测 `addrShifted=0/1`，超时 `<450 ms` 严格逆序下电并无损回退 `OV13B10`（回退开关 `zizhan_cam_ife0=0`）。
   - 室内曝光与软 ISP（`drivers/PongPower/ZizhanCamStream.h`、`userland/zizhan-cam-proto.h`）：动态拉长 `OV13B10`（`3160` 行）与 `IMX596`（`3100` 行）`VTS`、放宽 `waitNextRawFrame` 至 `180 ms`；收窄 `noise_cor` 上限 `18->6`、降低高亮跨度底噪阈值 `220->80`、下调暗部去饱和门限 `gw<24 -> gw<6`、仅在 `>=12x` 高增益启用空间滤波。
4. **原版桌面 `Camera.app`（`com.apple.camera`）UIKit 取景器接管**：
   - 新增 `userland/zizhan-stock-camera18.h` 并接入 `userland/ui_compat18.c`（停用旧 `1200 ms` 延迟叠层，回退开关 `zizhan_stock_camera=1`）：在 `Camera` 进程中把 `+[CAMCaptureEngine preheatCaptureResources]` 置空并接管 `CAMApplicationDelegate` 全部生命周期，直接构建原生 UIKit 全屏取景器（`0.6x / 1x / 前置` 胶囊、圆形快门存系统相册、点按 AF、实时二维码横幅、退后台 `0 mW` 停流）。
5. **无人值守基建与 USB 恢复加固**：
   - `tools/zizhan/mac/zizhan-pre-attended-smoke.py`：纯标准库 PNG ROI 像素质量分析（亮度/饱和度/锐度/水平黑带计数）、`/bench-4m.bin` 4 MiB Wi-Fi 吞吐测速、弹幕+视频页、任务切换器上滑抓拍与 `MiniIOMobileFramebuffer layers 0x[2467]` 零容忍门禁、`compat_audio_soak` 快切与 `compat_camera_soak` 三摄单镜取图。
   - `tools/zizhan/mac/{usb-attach.py,boot.sh,cycle.sh}`：放宽 `initial_wait` `25->35 s`、`kick_interval` `35->50 s`、允许 `--max-kicks 0..3`，并优先选用同目录 worktree 脚本。

## 构建、主机回归与实机状态（诚实边界）

- **双配置内核编译（`JOBS=4` 串行）**：`PASS`（`work/fix-1207-build/`，共享构建树与 `components.toml` 已自 APFS 快照完整还原）
  - CI `pong_ipados18_ci_defconfig`：`0f681729b869e547adbf8f4117370198e242ee57af5732df1bdff8d200ba311a`
  - GPU `zizhan_ipados18_gpu_defconfig`：`cc87ac11dcd7f1267a561b5fece7777c13329044e076dc94ca49bc1ba1755c02`
- **64 GiB 根卷 OS 刷新与全盘回读**：`PASS`
  - 已激活 **`fix-video-cam-spk-v46-64g`**（`libpong-ui18.dylib = aaec70b6463a3d0b7c47cc62400b1534d2aeb5adc1b550e415f3d15103b6a1b8`，6/102 增量块写入 + `app-preflight.py` 整盘哈希回读 `PASS`；含 `CA_DISABLE_DETACHED`、`QuartzCore` detach 补丁、新版软 ISP 与原版 `Camera.app` UIKit 取景器接管）。
- **主机回归套件（5/5 全绿）**：
  - `tools/zizhan/tests/zizhan-pre-attended-smoke.py`：**8/8 PASS**（含新增 `analyze_png_region`、`detached_overlay_swaps` 红线阻断及 `ui_compat18`/`zizhan-stock-camera18` 契约测试）
  - `tools/zizhan/mac/check-infra-app-host.py`：**PASS**
  - `tools/zizhan/mac/check-wifi-host.py --shared <Ath12kWifi>`：**PASS**（含 `wifi-msi-sleep.c` `250 ms` 活跃突发窗用例）
  - `tools/zizhan/mac/check-display-host.py`：**PASS**
  - `tools/zizhan/mac/check-daily-use-host.py`：**PASS**（含 `cs35l41-pulse.cpp` 会话中热切换、`cam-isp.c` `IFE_0 WM24 BIT(14)`、`zizhan-cam-color.py` 193 例、`usb-attach.py`）
- **实机验证状态与阻塞如实记录**：
  - **已真机确认（`fix-1207-echo42-dry` 22:55 轮，100% 静音）**：新 GPU 核 `cc87ac11…` + `v45` 启动通过 `zizhan-pre-attended-smoke.py --klog-only` **`GO FOR ATTENDED`**（`0/12` 红线、`0` 崩溃），Wi-Fi 活跃突发内核顺利扫描 10 网络并在 `2383 ms` 拿到 DHCP ACK，`klog` 明确印证 `Pong UI18: 22H374 disable IOMFBDisplay detach selected`（因该轮自 fastboot 直启未挂 UFS `klog`，开屏前早期 `ZIZHAN_AUDIO_ECHO` 已被 1.3 MB DRAM ramoops 环回覆盖）。
  - **23:42 轮阻塞（`NO_FASTBOOT`）**：`v46` 刷机回读成功后执行 `fix-1207-echo42-dry-r2` 时，Android 派发 `adb reboot bootloader` 后发生与历史上 `v22r1`/`v23` 相同的苹果 USB2 Hub 枚举丢失；同时复现并记录 `uhubctl -a cycle -d 6` 在 macOS 上会被 `AppleUSB20Hub` 立刻拉回通电、必须带 `-r 30 -w 100` 才能真正保持断电；经一次有界 `-r 30 -w 100` 恢复仍未枚举后，按无人值守安全规则立即停止重复 USB 冲击，转入主机收尾。
  - **已离线备齐三份镜像（未重复触碰手机，全部通过 `cmdline <= 1020 B` 检查）**：
    1. 静音回环包 `out/fix-1207-echo42-dry/pong-xnu-initial.img`（`035d0eaa9179…`，`args=941 B`，`dry=1`）
    2. 静音全闭环包 `out/fix-1207-closedloop-v1/pong-xnu-initial.img`（`7df387a07ce8…`，`args=942 B`，`dry=1`，`zizhan_debugd=1`）
    3. **在场验收包 `out/next-fix-1207-attended/pong-xnu-initial.img`**（`a0fe883ff567…`，`args=943 B`，`pong_autoreset=1800`，`zizhan_audio_attended=1 zizhan_user_present=1 zizhan_amp_lvl=1 zizhan_haptics_dry=0 zizhan_debugd=1`，**仅离线打包、未引导**）

## 待下次手机重连后的单命令闭环

手机物理重插/手动回 Android 或 fastboot 后：
1. 先跑两轮 100% 静音实机闭环（验证 `0x42` TDM slot 1 回环、Wi-Fi 4 MiB 吞吐 `Mbps`、Safari 1080p+弹幕零花屏/零 detached swaps、`IMX766 IFE_0 WM24` 抓帧、原版 `Camera.app` 截屏与 `MobileSafari` 3 次冷启稳定性）。
2. 白天开灯且用户在场时，一键引导 `out/next-fix-1207-attended/pong-xnu-initial.img` 验收：B 站实播、底部扬声器实声、原版 `Camera.app` + 三摄对冰箱清晰度/色彩主观签收。
