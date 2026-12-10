# 2026-12-11 进度记录：DU-88 30m 纯息屏待机通关 + Carbon 第 2 轮（DU-08 Photos 破局 & DU-30 硬件定界）+ Phase 6 扩充

分支：`wip/2026-12-06-fix-cb-cm-wifi`  
目标：在 100% 静音无人值守（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零分区写入、严守 3 假设/90 分钟防打转红线前提下，完成 `DU-88` 30 分钟纯息屏待机零漂移审计、集成并实机验证 Carbon 第 2 轮双补丁（`DU-08` 原生 `Photos.app` 与 `DU-30` `VPU-ENC-A`），并无缝扩充推进 Phase 6（`DU-121..DU-140`）。

---

## 一、`DU-88` 30 分钟纯息屏待机与唤醒源零漂移审计（`DONE`）

- **实机条件**：`gpu-v12` 全量 `642 KB` ADT 100% 静音镜像（`55391a18…`, `zizhan_sleep_wake_s=180` × 10 轮 = 30 分钟纯息屏待机）。
- **核心观测（`klog` `1,589,907 B`, `SHA-256 3eca4b66cf01c2a4…`, `ring_wrapped=False`）**：
  - **10/10 轮（100%）全通**，总会话时长 `1,984.0 s`；
  - **平台深睡累计**：`asleep_ms=1,800,020 ms`（理论 `1,800,000 ms`，30 分钟总漂移仅 **`+20 ms` / `2.0 ms/轮` / `11 ppm`**）；
  - **唤醒与核离线**：`spurious=0`、`cpu_off_fail=0`、CPU 离线切换 **`22/22`（0 失败）**；
  - **电池与电压**：`100% -> 100%`，`4381 -> 4380 mV`（30 分钟纯息屏掉压仅 **`1 mV`**，电流 `0..-7 mA`）；
  - **零回归**：`VPU PASS`（`zc_frames=168`, `quarantine=0`）、`ZC 1,117` 帧（`timeouts=0`）、`0` 崩溃。

---

## 二、Carbon 第 2 轮双补丁集成与实机验真

### 1. `DU-08` 原生 `Photos.app`（`3da27d7` + `fix-carbon-r2-v55-64g`，首轮实机破局 `DEVICE_VERIFIED`）
- **修复内容**：新增 `userland/zizhan-photos-mtl-limits18.h` 并在 `userland/ui_compat18.c` 独立挂钩 `_MTLDevice` 与 `NativeBridgeMetalDevice`，原子补齐 1D/2D/3D/Cube 纹理上限（`maxTex2D=16384x16384 maxTex3D=2048 cube=16384`），并补齐 `-[PXGMetalTextureConverter transparentTexture]` 线程局部惰性恢复。
- **OS 窗口刷入**：经 `os-trial-edit.py` 增量刷入 **`fix-carbon-r2-v55-64g`**（OS `966b8410a4b4`、`libpong-ui18.dylib` `61716e9686f9…`、`changed chunks 5/102`、`app-preflight.py` 整盘回读 **`PASS`**）。
- **首轮实机验真（`carbon-r2-du08/klog.txt`, `1,280,921 B`, `SHA-256 e1b9d9a3fe44436f…`）**：
  - `klog-doctor` **`PASS`（`0/12` 红线）**，`VPU-05` 零回归（`zc_frames=168`, `1080p H.264=187.8 fps`, `1080p HEVC=183.6 fps`, `quarantine=0`）；
  - klog 精确命中：
    - `Pong UI18: Photos MTLDevice limits guard installed on _MTLDevice (slot=0)`
    - `Pong UI18: Photos MTLDevice limits guard installed on MTLToolsDevice (slot=1)`
    - `Pong UI18: MTLDevice limits patched maxTex2D=16384x16384 maxTex3D=2048 cube=16384`
  - 历史三大报错全部归零：**`0.000x0.000` = `0` 次**、**`[__NSSetM addObject:]: object cannot be nil` = `0` 次**、**`MobileSlideShow` 崩溃 = `0` 次**；
  - 截屏 `01a-du08-photos-launch.png` 完整渲染「照片 / 7张照片 / 最近的日子 > 昨天」及实拍缩略图与首次引导页（下一轮使用实测坐标 `(1731, 957)` 点过蓝色「继续」按钮完成大图浏览终验升级 `DONE`）。

### 2. `DU-30` `VPU-ENC-A` `zizhan_vpu_probe=5`（`cb02616` + `v13b` 实机精确硬件定界）
- **Pass 1（`gpu-v13`, `carbon-r2-du30-v13.klog.txt`, `499,755 B`）**：
  - 实机在 `opSmmuMapQueues + 0xf68`（`str w15, [SMR[sl]]`）尝试将 TZ 保护的 `0x2184`（`secure_non_pixel_cb`）写入 NS `APPS_SMMU SMR[]` 时，SM8475 EL2/QHEE 立即注入 **`Unhandled implementation specific error`（SError）**，证实不可在 NS 侧向 `SMR[]` 写入 `secure_*` Venus StreamID（`0x2184/0x2181/0x2183`）。
- **门控与双核构建（`gpu-v13b` `947eb30e…` / `ci-v13b` `43c1308f…`）**：
  - 在 `drivers/PongPower/ZizhanVpuBringup.h` 为额外编码 SID 写入增加 `zizhan_vpu_enc_extra_sids=<mask>` 启动参数门控（默认 `0`，仅使用已验安全的 NS `0x2180+0x2187`），`check-daily-use-host.py` / `check-display-host.py --cc clang` / `check-wifi-host.py` 三大主机套件与双核编译 100% 全绿。
- **Pass 2（`gpu-v13b`, `carbon-r2-du30-v13b.txt`, `493,218 B`, `extra_sids=0`）**：
  - 成功消除 EL2 SError 并打印 `STEP smmu_ok bank=71 ranges=451 tbl_pages=16 enc_sids=0x0 pre_sids=0x0 ro_sids=0x0`（实证四个额外编码 SID 均未被预映射）；
  - Carbon 第 2 轮的 4 槽独立 `HFI_BUFFER_DPB`（`dpb_slots[0..3]`）与两阶段 `E5/E6` 顺利推进至 `E0 -> E1_open_ack=0x1 -> E2_raw_arp_queued -> E3_bs_bufs_queued -> E4_start_bs_ack=0x4 -> E4_start_raw_ack=0x5 -> E5_queue_raw_ring`，随后仍在编码首帧 DMA 触发硬件暖复位；
  - 已备好最终单次有界验证镜像 `carbon-r2-v13b-vpuenc-sid2182-1211`（`extra_sids=2`，仅测非安全 `0x2182` `VenusVencCCECopy`，绝不碰 `0x2184/0x2181/0x2183`），该轮结束后无论成败立即定界收口。

---

## 三、Phase 6 自动续补（`DU-121..DU-140`）与首批 6 项主机落地

为防止活跃队列低于 5 项，已向 [DAILY_USE_BACKLOG.md](DAILY_USE_BACKLOG.md) 续补 Phase 6（20 项）并在主机侧率先完成并验绿 6 项（累计达 **116/140 DONE**）：
- **`DU-131`（`DONE`）**：完成 CoreMotion `gyro`（`type=18`, `mrad/s`）/`mag`（`type=19`, `milli-uT`）虚拟 HID 桥接可行性与 `zizhan_hid_gyro_mag=1` opt-in 设计报告 [2026-12-11-coremotion-gyro-mag-hid.md](../research/2026-12-11-coremotion-gyro-mag-hid.md)。
- **`DU-135`（`DONE`）**：在 `tools/zizhan/tests/lan-rescue.py` 新增密封锚点缺失确定性拦截负例校验（删除 `out/video-8` 必返 `rc=1`）。
- **`DU-136`（`DONE`）**：在 `tools/zizhan/mac/zizhan-klog-doctor.py` 新增 `compat_guards` 体检维度（自动提取 `DU-08` Photos limits、`0055` 3P IPC 拦截、`DU-30` `PROBE5` 状态），单测增至 10/10 PASS 并在真实 `carbon-r2-du08/klog.txt` 准确解析 `guard_slots=2, limits_patched=1`。
- **`DU-137`（`DONE`）**：在 `tools/zizhan/tests/os-trial-idempotency.py` 新增损坏 manifest 与回退链循环检测单测（4/4 PASS）。
- **`DU-138`（`DONE`）**：在 `tools/zizhan/tests/ipa-install18.py` 新增 `:8088` 批量路由错误码（400/404/500）、系统 Bundle ID 卸载保护与 `idleTimerDisabled=YES` 单测（6/6 PASS）。
- **`DU-139`（`DONE`）**：刷新公开指南 [SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](../SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)，`repo-hygiene.py` 3/3 全绿（0 语法错、0 私密泄露、0 断链）。
- **`DU-125`（预检就绪）**：已下载并过 `zizhan-ipa-compat.py preflight`（`READY_FOR_DEVICE`，零 Flutter）3 款第 6 批纯原生开源 IPA（`JitterbugLite`、`UTM-Remote`、`PojavLauncher`），待下轮实机一并直装渲染。

---

## 四、`live-phase6-mega` 8 项实机批量收口与 `DU-30` Pass 3 最终硬件定界（达 `124/140 DONE + 3 PARKED`）

### 1. `live-phase6-mega`（100% 静音 `dry=1`，`out/carbon-r2-v13b-du08-1211` `3c000aac…` + `fix-carbon-r2-v55-64g`）
- **核心遥测（`klog` `2,146,414 B`, `SHA-256 33e69dd8cc9abb6d…`）**：`klog-doctor` **`PASS`（`0/12` 红线）**，Wi-Fi DHCP `2,769 ms direct`，`VPU-05 PASS`（`zc_frames=169`, `quarantine=0`），`ZC 4,426` 帧（`live CP 4,831/4,831`, `timeouts=0`），`compat_guards` 精确解析 `photos_mtl_guard_slots=2, photos_mtl_limits_patched=1, photos_zero_ctx_hits=0`。
- **同轮实机闭环 8 项升级 `DONE`**：
  - **`DU-08`（`DONE`）**：在 `fix-carbon-r2-v55-64g` 实测点过 Photos 首次引导蓝色「继续」按钮 `(1731, 957)`，完整渲染 7 张实拍照片网格（`01b-du08-photos-grid.png`），点击缩略图成功进入**单图全屏浏览页**（`01c-du08-photos-tap1.png`：清晰显示全屏实拍照片、「昨天 16:27」与底部胶片缩略条及分享/收藏/信息/编辑/删除工具栏），`0.000x0.000` = `0` 次、`[__NSSetM addObject:]` nil = `0` 次、`0/12` 红线（后续全屏双击缩放触发 `Photos[737] SIGABRT`，诚实保持 `DU-121` 为 `IN_PROGRESS` 单独追查）。
  - **`DU-115`（`DONE`）**：验证 `Settings -> 多任务与手势`（`03a-du115-multitask-settings.png`，分屏浏览与侧拉 + 四/五指手势）及 Safari 顶栏分屏入口切换，0 崩溃。
  - **`DU-117`（`DONE`）**：验证 `Settings -> 电池`（`02a-du117-battery.png`，电池百分比 ON + 低电量模式开关正常渲染），0 崩溃。
  - **`DU-124`（`DONE`）**：`Safari -> Bilibili -> Kumone -> SenPlayer` 多 App 静音音频/媒体焦点轮换（`06a`–`06c`），0 `mediaserverd`/HAL 崩溃。
  - **`DU-125`（`DONE`）**：第 6 批 3/3 纯原生开源 IPA（`JitterbugLite` `com.osy86.JitterbugLite`、`UTM-Remote` `com.utmapp.UTM-Remote`、`PojavLauncher` `net.kdt.pojavlauncher`）直装 `MIInstallerClient ok=1` 且首次冷启均完整渲染中文界面（`05a`–`05c`），实机用户 App 总量增至 **32 款已装 / 28 款原生与混合应用验证渲染 PASS**。
  - **`DU-127`（`DONE`）**：完整拉出 iPadOS 18 控制中心（`04a-du127-control-center.png`）与今日视图小组件（`03c`），0 `SpringBoard`/`backboardd` 崩溃。
  - **`DU-128`（`DONE`）**：**5/5 轮**外屏↔内屏合盖展开（`inner_pwr=1` 全部通过）叠加 **2 轮合盖态深睡唤醒**（`asleep_ms=30,004 ms`、`cpu_off_fail=0`、CPU 离线 `8/8` 零失败），0 黑屏、0 崩溃。
  - **`DU-130`（`DONE`）**：`Settings` 二级页面（电池、多任务与手势、辅助功能、搜索与 App 列表）无白屏、0 崩溃。

### 2. `DU-30` Pass 3 最终单次边界实测（`carbon-r2-du30-sid2182`，严格定界维持 `PARKED`）
- **实测结果（`carbon-r2-du30-sid2182.klog.txt`, `498,459 B`, `SHA-256 f451c0b1817af3d1…`, `zizhan_vpu_probe=5 zizhan_vpu_enc_extra_sids=2`）**：
  - 行 `4361`: `ZIZHAN_VPU_PROBE5: binding extra sid[1]=0x2182 mask=0x400 slot=105`
  - 行 `4362`: `panic(cpu 5 caller 0xfffffff0094fe308): Unhandled implementation specific error`
- **硬件最终结论**：综合 Pass 1（`0x2184` EL2 SError）、Pass 2（`extra_sids=0` `pre_sids=0x0` 编码首帧 `E5_queue_raw_ring` DMA 暖复位）与 Pass 3（`0x2182` 同样触发 SM8475 EL2/QHEE `Unhandled implementation specific error`），硬件铁证 SM8475 EL2 禁止 NS 侧直接向 `APPS_SMMU SMR[]` 写入任何额外 Venus 编码 StreamID（仅预授权 `0x2180/0x2187` 允许 NS 使用），且无 TZ/SCM 授权无法在内核直接开启硬件编码。按 3 假设防打转红线正式定界 **`DU-30` 维持 `PARKED`**（默认 `zizhan_vpu_enc_extra_sids=0` 对 `VPU-05` 零拷贝硬解零影响），后续相机录像（`DU-35`）转向纯软件 `AVAssetWriter` / MJPEG 路线（`DU-122`）解封。

---

## 五、并行主机突破（`DU-108`/`120`/`122`/`123` `DONE` + `DU-121` `HOST_VERIFIED`，达 `128/140 DONE + 3 PARKED`）

在实机后台执行 `DU-80`/`DU-134` 60 分钟 100% 静音超长稳压测期间，纯主机零设备并行完成 5 项高价值收口：
1. **`DU-108` / `DU-120`（`DONE` — 离线在场验收包刷新）**：基于 `gpu-v13b`（`947eb30e…`）离线打包 **`$ZIZHAN_SRC/out/next-fix-1211-attended/pong-xnu-initial.img`**（`SHA-256 9cb070520c61…`，完整 **`642,536 B` ADT**，`cmdline=986 B <= 1020 B`，`chosen=357 B <= 1020 B`，**严禁无人值守引导**且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`），并同步刷新 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) 15 分钟精简在场剧本。
2. **`DU-121`（`HOST_VERIFIED` — `Photos.app` 全屏 `SIGABRT` 精确根因修复）**：
   - 从 `live-phase6-mega/klog.txt` 第 `14777` 行抓出实证：`/Library/Caches/com.apple.xbs/Sources/MetalPerformanceShaders/MPSCore/Filters/MPSKernel.mm:60: failed assertion '[MPSCNNPoolingMax initWithDevice:] Failed to get MPSDevice.'`；
   - 反汇编 `22H374` `PhotosUIPrivate` + `VisionKitCore` + `MPSCore` 锁定完整调用链：`Photos` 打开单图全屏 ~3–5 s 后，`+[PUOneUpVisualImageAnalyzingController canPerformAnalysisWithEnabled:browsingViewModel:assetViewModel:]` 自动触发 `VisionKitCore` (`+[VKCImageAnalyzer deviceSupportsImageAnalysis]` / `supportedAnalysisTypes`) -> `MediaAnalysis` -> `MPSCNNPoolingMax`，在非 Apple AGX GPU（Turnip Vulkan `NativeBridgeMetalDevice`）上 `MPSDevice::GetMPSDevice` 返回 `NULL` 导致进程 `SIGABRT` 自杀；
   - 在 `userland/zizhan-photos-mtl-limits18.h` 与 `userland/ui_compat18.c` 新增幂等互斥的 `zizhan_photos_patch_vk_mps_guard_default()`（仅限 `Photos`/`MobileSlideShow`，一键回退开关 `zizhan_photos_vk_guard=0`），通过 Apple 自身 4 个能力类方法返回 `NO`/`0` 优雅关闭后台 Visual Look Up/抠图，并在 `tools/zizhan/tests/photos-mtl-limits.c` 新增真实 ObjC runtime 单元测试（macOS ASan/UBSan + iOS 18 arm64 `-Werror` 过编）及 `zizhan-klog-doctor.py` `photos_vk_mps_guards` 体检项（10/10 PASS），待 60m 压测结束后刷 OS 窗口实机闭环。
3. **`DU-122`（`DONE` — 零硬件 VPU 软件录像原型与评估）**：产出 [2026-12-11-sw-camera-video-record-eval.md](../research/2026-12-11-sw-camera-video-record-eval.md)，验证 `ImageIO CGImageDestination("public.jpeg")` + `CMVideoFormatDescriptionCreate(kCMVideoCodecType_JPEG)` + `AVAssetWriterInput(outputSettings: nil)` 纯软件透传封包完全绕过 `VTCompressionSession` / `AppleJPEGDriver`（原型实测 30 帧 960×720 耗时 `80.8 ms` / **`371.5 fps`**、`tracks=1, dur=2.00 s`、首帧解码 `960x720` PASS），已作为第 3 级回退集成入 `userland/installer/ZizhanCompatSuite.m` 并 0 警告编译 `ZizhanCompatSuite-16k.ipa` 待下轮实机解封 `DU-35`。
4. **`DU-123`（`DONE` — Metal vs CPU SoftISP v2 同景定量 A/B 工具与报告）**：新增纯标准库 `tools/zizhan/mac/zizhan-isp-ab-compare.py` 与 `tools/zizhan/tests/zizhan-isp-ab-compare.py`（3/3 PASS，接入 `check-daily-use-host.py`），对真实实机 CPU (`batch4`) vs Metal v2 (`batch8-phase3`) 日志跑出 [2026-12-11-metal-vs-cpu-softisp-ab.md](../research/2026-12-11-metal-vs-cpu-softisp-ab.md)：内核 P50 `338.02 -> 3.52 ms`（**`96.0x` 降耗**）、端到端 `338.02 -> 28.68 ms`（**`11.8x` 提速**）、`0` 错误、暗室 `C=0.074 <= 0.25`，判定 `READY_FOR_ATTENDED_DEFAULT_EVAL`（默认保持 `raw10=0` 保守合规）。

---

## 六、Phase 6 收尾 + Phase 7 自动续补（`DU-141..DU-160`）与 `gpu-v14` / `fix-phase7-v57-64g` 实机推进（达 `138/160 DONE + 3 PARKED`）

### 1. 纯主机架构与安全加固落地
- **`DU-141`（`IN_PROGRESS`，主机全绿 + 实机新版取景器渲染 PASS）**：在 `userland/zizhan-stock-camera18.h` 原版 `Camera.app` UIKit 接管界面新增「照片/录像」模式切换按钮（`zscamOnMode`）与基于 `AVCaptureVideoDataOutput` + `ImageIO CGImageDestination("public.jpeg")` + `AVAssetWriter(outputSettings: nil)` 的零 VPU `sw-mjpeg-passthrough` 录制保存至相册（`15 fps` 限速、`900` 帧 60 s 上限、切后台自动收尾、0 `VTCompressionSession` 依赖）；新增 `tools/zizhan/tests/stock-camera18.{c,py}`（3/3 ASan/UBSan + iOS 18 arm64 `-Wall -Wextra -Werror` 通过并接入 `check-daily-use-host.py`）。
- **`DU-142`（`DONE`）**：完成双轨零 VPU 软件录像（MJPEG + LPCM/AAC 音轨）主机原型实测与同步报告 [2026-12-11-sw-video-pcm-audio-sync.md](../research/2026-12-11-sw-video-pcm-audio-sync.md)：`mjpeg_lpcm_passthrough`（48 kHz 16-bit mono `outputSettings: nil`）达 **`343.3 fps`**、`mjpeg_aac_64k` 达 **`452.9 fps`**，双轨时长误差 **`av_drift_ms=0.00 ms`**、首帧解码 `960×720` PASS。
- **`DU-150`（`HOST_VERIFIED`）**：新增 `userland/zizhan-hid-gyro-mag.h` 并在 `userland/touch.c` `sensors_thread()` 实现严格 opt-in（默认关闭，`zizhan_hid_gyro_mag=1` 开启）的 SLPI 陀螺仪（`{0xff00,0x09}`, `mrad/s -> deg/s`）与磁力计（`{0xff00,0x08}`, `milli-uT -> uT`）同步虚拟 HID 桥接，新增 `tools/zizhan/tests/hid-gyro-mag.{c,py}`（ASan/UBSan + arm64 `-Werror` 接入 CI）。
- **`DU-155`（`DONE` — 睡眠高频竞态防护 + 双核 `gpu-v14`/`ci-v14` 实机零回归）**：针对 `DU-80` 60m 首跑 Round 7（已完成 6/12 轮 `1,804.9 s` / 40 次真深睡 `600,080 ms` 仅 `+80 ms` 漂移、0 崩溃，R7 暴露 52 次 19 s 高频 `auto-sleep` 与 `camera/stop` 相撞触发 `IOPMrootDomain` 30 s hang），在 `drivers/ArmDTPlatform/ZizhanSleepPlan.h` 新增 `ZizhanAutosleepGuard` 状态机并在 `drivers/ArmDTPlatform/ZizhanSleep.h` 接线：正常息屏保持精确 `4 s` `<1 W` 深睡，后台相机/VPU/音频 `busy 1->0` 后自动增加 `4 s` 冷静窗（`zizhan_autosleep_post_busy_s`，合计 `8 s`），并支持可选 `zizhan_autosleep_cooldown_s`；通过 `tools/zizhan/tests/zizhan-sleep.c` ASan/UBSan 与双配置内核 **`gpu-v14`（`9f4e1549…`） / `ci-v14`（`1324ecf1…`）** 编译并完成两轮 100% 静音实机验真。
- **`DU-156`/`DU-157`/`DU-158`（均 `DONE`）**：宿主机空闲 `397 GiB` + 8/8 密封锚点 `ok=true`；`zizhan-klog-doctor.py` 新增 `will_sleep_count` 与 `sw_video_record_*`（10/10 PASS 接入 `check-daily-use-host.py`）；全仓 `libpong-ui18.dylib`、`ZizhanInstaller.m`、`ZizhanCompatSuite.m` 通过 `-Wall -Wextra -Werror -Werror=misleading-indentation` 零警告静态审计，且三大主机套件（`check-daily-use-host.py` / `check-display-host.py --cc clang` / `check-wifi-host.py`）全绿。

### 2. OS 窗口增量刷新（`fix-phase7-v57-64g`）与三波 100% 静音实机验真
- **新试装窗口**：经 `os-trial-edit.py` 增量刷入 **`fix-phase7-v57-64g`**（`OS ba085097f93b -> 779bc8566353`，变更 `5/102` chunks，`libpong-ui18.dylib b3e379c5e4c2…` 集齐 `DU-121` + `DU-141` + `DU-150`，`app-preflight.py` 整盘回读 **`PASS`**），配套打包 100% 静音 **`out/phase7-v14-silent/pong-xnu-initial.img`**（`a452c1c7…`，`gpu-v14` + 完整 `642,556 B` ADT，`dry=1`）。
- **波次 1（`phase6-final-wave`, `klog 80378dce…`）**：
  - **`DU-132`（`DONE`）**：3/3 深睡后 Wi-Fi `0.07/4.79/0.02 s` 自动重连且 3/3 `ZIZHAN_COMPAT_NET: ok=12/12 dns_ok=4/4`（RX `8,746` 帧 0 错）；
  - **`DU-133`（`DONE`）**：3/3「相机+PPSSPP+深睡」温控画像（`4388->4392->4385->4392 mV`，`cpu_lvl=0/gpu_lvl=0`，16 次深睡 `240,032 ms`，`VPU-05 PASS zc_frames=169`）。
- **波次 2（`phase67-unlocked-mega`, `klog b18f5f5b…`, `0` panic/`0` crash/`0` jetsam）**：
  - **`DU-151`（`DONE`）**：第 7 批 4/4 纯原生零 Flutter 开源 IPA（`sameboy_ios_v1.0.5.ipa`、`iNDS.ipa`、`Cowabunga.ipa`、`UTM-HV.ipa` `143.7 MiB`）全过 `preflight` 与 `MIInstallerClient ok=1`，视觉核验 **`iNDS` / `Cowabunga` / `UTM-HV` 3/4 首屏完整渲染**，累计推升至 **36 款用户 App 已装 / 31 款实机渲染 PASS**；
  - **`DU-126`（`DONE`）**：解锁态 25 款 App 批量巡检，`ipc_3p_guard_fatal=0`、`core_daemon_crash=0`、`0` 缺槽；
  - **`DU-129`（`DONE`）**：解锁态深色外观 `Settings -> 辅助功能` 与 `Notes` 截屏核验一致；
  - **`DU-155`（`DONE`）**：`gpu-v14` 实机 `15,002 ms` 真深睡 `cpu_off_fail=0`、CPU 离线 `2/2` 0 失败、0 崩溃。
- **波次 3（`phase7-laser-wave`, `klog 590485b4…`, `ring_wrapped=False`, `0` panic/`0` crash）**：
  - **`DU-121`（守卫连续 3 轮命中）**：连续 3 轮均实证 `photos_vk_mps_guards=4` + `photos_mtl_limits_patched=1`、`0` `MobileSlideShow` 崩溃、`0` `MPSCNNPoolingMax`，截屏核验 `03a-photos-grid.png` 7 图网格；
  - **`DU-141`（新版取景器实机就绪）**：截屏核验新版 `Camera.app` 取景器（`03a-du141-camera-photo.png` / `01c-cam-video-mode.png` 显示 `照片`/`AF`/`0.6x`/`1x`/`前置` 与白色快门，0 崩溃）并精确校准物理触控坐标（快门 `raw (2052,958)`、模式 `raw (2012,760)`）；
  - **`DU-35`（锁定最后一步 TCC 描述键）**：热启 `zizhancompat://record` 实机跑通 `sw-mjpeg-passthrough` 写盘并进入 `PHPhotoLibrary` 阶段（`OS_REASON_TCC` 提示缺 `NSPhotoLibraryAddUsageDescription`），已永久补入 `userland/installer/build-apps.sh` 并重签 `ZizhanCompatSuite-16k-du122-v2.ipa` 待 ABL 复位回安卓后实机闭环。
