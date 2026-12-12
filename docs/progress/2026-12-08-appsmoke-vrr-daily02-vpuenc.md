# 2026-12-08 无人值守专项进展：18 款常见 App 冒烟矩阵、`pong_vrr=1` / `DAILY-02` 实机验真、`IMX766 IFE_0` 深度取证、`VPU-ENC-A` 与 `IOSurfaceSharedEvent`

- 日期：2026-12-08（UTC+8）
- 分支：`wip/2026-12-06-fix-cb-cm-wifi`（基于 `ceb3efa`）
- 静音铁律：全部无人值守实机轮次严格锁定 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`（`user_present=0`，零物理出声/震动，零 UFS 分区刷写）。

## 1. 常见 App 自动化冒烟矩阵（18 款真机实测）+ 第三方 IPA 预检闭环

- **能力落地**（`tools/zizhan/mac/zizhan-pre-attended-smoke.py` + `tools/zizhan/tests/zizhan-pre-attended-smoke.py`，11/11 单元测试通过）：
  - 基于 22H374 系统镜像只读提取精确 Bundle ID，内置 12 款 `core` + 6 款 `extra` = **18 款常见应用**（设置、Safari、原版相机、照片、文件、备忘录、日历、时钟、计算器、提醒事项、地图、语音备忘录、通讯录、快捷指令、无边记、App Store、IPA 安装器、兼容套件）。
  - 新增 `--app-smoke core|all`、`--app-smoke-list`、`--ipa-dir`（复用 `zizhan-ipa-compat.py` 自动扫描第三方 `.ipa` 脱壳/架构/框架兼容性并自动追加到冒烟队列）、`--safari-cold-stress N`、`--verify-daily02` 与 `--verify-vrr`，统一输出 JSON（`app_results`、`ipa_preflight`）与 Markdown 报告表。
- **两轮全静音真机实测**：
  1. **`appsmoke-1208-v1`**（`fix-1207-closedloop-v3` 静音镜像）：**18/18 App 全部冷启存活，`0` 崩溃，`0/12` 红线（`klog-doctor PASS`）**，Wi-Fi **`21.14 Mbps`（`1,587 ms`）**、DHCP `2,713 ms direct`（`lost-discover=0`），`Safari` 冷启压测 **`4/4` PASS**，离线 `--klog-only --verify-daily02` 复核 **`GO FOR ATTENDED`**。视觉审图定位并修复 3 处脚本细节：
     - 内屏 `2160×1916` 弹窗“取消”精确坐标修正为 **`(1136, 814)`**（原 `(1230, 1006)` 偏出按钮）；
     - `safari_klog_evidence` 的 GPU BO `fell back` 校验收窄到 18 款 App 轮测之前（Safari 期间 `fell back +0`，仅 14+ 款重型 App 连续驻留达 992/1024 MiB 时出现 5 次回退，0 崩溃）；
     - 同步补全 `evaluate_daily02_klog()` 对真实 `PongBattery: ... full N design M mAh` 与 `ZIZHAN_THERMAL:` 日志格式的匹配。
  2. **`appsmoke-vrr-d2-ife0-v2`**（`gpu-v4` 核 `a2569a90…`，`appsmoke-vrr-d2-ife0-v4` 静音镜像）：
     - **`(1136, 814)` 成功清掉系统定位弹窗**，截屏实证 Safari 1080p 彩条视频完整解码渲染（`vid=1920px, dec=31, roi_luma=55.5, roi_chroma=93.9, sw_bands=0, black=0/3`，Wi-Fi **`17.62 Mbps`**），备忘录/照片/原版相机等无弹窗遮挡；
     - **`safari_cold_stress` `6/6` PASS（0 崩溃）**，`compositor_alive`（`zc_flipped_tag 311 -> 11,620`，`+11,309` 帧），`hot_ui_sb_execs 0 -> 0`，`crash-triage = 0` 崩溃，干净回安卓。
     - 同时顺手修复实测暴露的两处脚本边界：弹窗点击提前到 `open_url` 之前（避免点击视频中心触发暂停），以及 `drain_klog()` 在 2 MiB 控制台环形缓冲区回绕后自动切到尾部窗口避免返回 `0 B`。

## 2. `PERF-02B` (`pong_vrr=1`) 与 `DAILY-02` 实机验真（`DEVICE_VERIFIED`）

- **`PERF-02B` (`pong_vrr=1`)**：在 `appsmoke-vrr-d2-ife0-v2`（2,122,111 B UFS klog）中完成 18 款 App + 6 轮 Safari 冷启 + 11,309 帧全链路实机验证：
  - `PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)`
  - 连续 **6 次实机动态切换**（`120 -> 60 -> 120 -> 60 -> 120 -> 60 -> 120 Hz`），`to60=3 to120=3`，**每次均为 `res=0 skips=0 q=0`，`vrr_err=0`，`zc_timeouts=0`**。
- **`DAILY-02`**：同份 klog 证实：
  - `PongBattery: 100% 4443mV ... full 3314 design 4500 mAh cycles 917`（非截断真实 mAh）；
  - `zizhan_chg_ma=1500` 充电软限流生效（输入电流由 `1597/1750 mA` 平滑收口到 **`1450 mA`**）；
  - `ZIZHAN_THERMAL: summary ... samples=10..30 stale=0 invalid=0 apply=1`（`valid=ffff/ffff` 全通道有效，且在 `appsmoke-1208-v1` 中实测热降频 `level 4->3->2->1->0` 正常回退）；
  - `wifi-service18` / `sleepserver` `0` 次 Jetsam 击杀，`MobileSlideShow` 钩子已挂载。

## 3. `IMX766` 50MP 主摄 `IFE_0 WM24` 深度取证

- 对照上游 Linux `camss-vfe-680.c` / `camss-csid-680.c` 补齐 `drivers/PongPower/ZizhanCamIsp.h` 与 `ZizhanCamStream.h`：
  - 写入 `VFE_0 + 0x0c08 = 0xffffffff`（`BUS_WM_CGC_OVERRIDE`），清除 TOP/BUS IRQ，在 `startWm()` 前清 `CSID_0 + 0x018 = 0`，并依次扫描 `wm_mode = 0 / 1 / 3`（含 `>>8` 移位 1D MIPI RAW 寻址），主机 `cam-isp.py` `PASS`。
- **`appsmoke-vrr-d2-ife0-v2` 实机读回**：
  - `CSID_0` 完整接收 `3,932,160 / 3,932,160 B`（`2048×1536` RAW10、`crc=0`、`pkts=9620`、`rdi0=0x20f11ff8` 含 `RUP_DONE`）；
  - `VFE_0`（`ver=0x30000000 bus_ver=0x20020000 cgc=0xfffffff top1=0x300 szv=0x0`）在全部 3 种 `wm_mode` 下仍回读 `wm24_addr=0x0` 并报 `viol=0x1000000 (BIT(24))`；
  - `<450 ms` 自动无损回退 `OV13B10`，SMMU `teardown disabled=1 retain_tables=0`，0 崩溃。后续再查 Titan 680 `VFE_0` RDI0 双缓冲 `REG_UPDATE` / `axi_clk` 门控路径，不阻塞日常三摄使用。

## 4. Phase 5 `VPU-ENC-A`（`zizhan_vpu_probe=5`）与跨进程 `IOSurfaceSharedEvent`

- **`VPU-ENC-A`（H.264 128×128 硬件编码 + 即时硬件解码像素环回）**：
  - 新增纯 C 规划与状态机 `drivers/PongPower/ZizhanVpuEncodePlan.h`（严格遵循 SM8475 `vpu20_4v.mbn` HFI Gen2 编码协议：独立 IOVA 窗口 `0x28000000`、VPU2 内部缓冲 `ARP/BIN/COMV/NON_COMV/LINE/DPB`、先 `START(BITSTREAM)` 后 `START(RAW)`、`DRAIN` 仅发 `PORT_RAW`、有序 `STOP->RELEASE(ARP)->CLOSE` 与 Annex-B `SPS+PPS+IDR` 校验）。
  - 接入 `ZizhanVpuBringup.h`（独立堆分配 `Probe5EncCtx`，编出码流直接喂给 `zizhan_vpu_decode_h264_probe3_run()` 做像素闭环 + 完整 Step 10 下电与 SMMU 隔离保护）和 `ZizhanVpuProbe.h`（opt-in `zizhan_vpu_probe=5`，默认关闭零影响）。
  - 新增严格协议校验主机测试 `tools/zizhan/tests/zizhan-vpu-encode.{c,py}`（macOS clang ASan/UBSan `PASS zizhan-vpu-encode`），已接入 `check-daily-use-host.py`。
  - 静音验证镜像 `out/vpu-enc-probe5-v4/pong-xnu-initial.img`（`66f76acc…`，`cmdline=941 B`）已完成 100% 静音真机首跑（`cycle.sh` `vpu-enc-probe5-v2`，`227,714 B` ramoops klog，SHA-256 `7d45c122722c…`，手机于 `30.4 °C` 干净回安卓 `WAIT_ANDROID: PASS`）：
    - `ZizhanVpuService` 自动让路零冲突，`probe5Thread` 成功完成固件解析、双 DMA 分配（`enc_iova=0x28000000..0x2828d000 enc_bytes=0x284000 dec_iova=0x26000000..0x272de000`）与 APPS SMMU 分配（`SMMU bank=71 slots=110,109 init_sctlr=0x1136671a`）；
    - 在 `SMMU bank=71` 后约 `5–6 ms`（启动 `41 s`）可复现触发硬复位进 fastboot（`BootReason:2`，未打印 `ZIZHAN_VPU_PROBE5: PASS/FAIL`，`klog state=0`）。因此 **`VPU-ENC-A` 保持 `HOST_VERIFIED`（真机首跑 `FAIL` / 待加阶段面包屑与 `zizhan_vpu_wc_zero` 二分定位）**；因 `zizhan_vpu_probe=5` 默认关闭，对默认启动与 `VPU-05` 硬解零影响。
- **跨进程 `IOSurfaceSharedEvent`（Darwin 24 ABI 取证 + 核心状态机）**：
  - 结合 `appsmoke-1208-v1` 实机 klog（`Maps`、`Photos`、`icloudmailagent` 实际命中 `MiniIOSurface` selector `36 / 40 / 41`）与 Darwin 24 `IOSurface.framework` 反汇编，精确锚定 5 个内核入口：Method `36`（`createSharedEvent`）、Async Method `40`（`addEventListener`）、Method `41`（`removeEventListener`）、Trap `6`（`waitUntilSignaledValue`）、Trap `7`（`setSignaledValue`）。
  - 新增纯 C 内核就绪核心状态机 `drivers/PongAdreno/ZizhanSharedEventPlan.h` 与主机 ASan/UBSan 测试 `tools/zizhan/tests/zizhan-shared-event.{c,py}`（`PASS zizhan-shared-event`，验证跨进程引用计数、单调递增与回滚守卫、多监听阈值派发与客户端断连清理），已接入 `check-display-host.py`（本期暂不动 `MiniIOSurface.cpp` 补丁，零回归风险）。

## 5. 构建、主机回归与离线在场镜像

- 双 defconfig 内核（`JOBS=4`，零错误）：
  - CI `pong_ipados18_ci_defconfig`：`18,023,336 B`，SHA-256 `becccba44274409cb82910a4553aae5fd6778d9951b2aaed25f1a3bcfb070609`
  - GPU `zizhan_ipados18_gpu_defconfig`：`45,465,472 B`，SHA-256 `a2569a901cdd3bc986d81233a4415fc9d2d5181a486b992f58dafc89b3eff5f8`
- 4 套本地主机回归全绿：`check-infra-app-host.py`（5/5）、`check-display-host.py`（含 `zizhan-shared-event`）、`check-wifi-host.py`、`check-daily-use-host.py`（含 `zizhan-vpu-encode`、`cam-isp`）。
- 新版离线在场镜像：`out/next-fix-1208-attended/pong-xnu-initial.img`（`7185755359f0…`，`cmdline=953 B`，`gpu-v4` 核 + `pong_vrr=1` 已实机验证，**仅离线打包、未无人启动**）。
