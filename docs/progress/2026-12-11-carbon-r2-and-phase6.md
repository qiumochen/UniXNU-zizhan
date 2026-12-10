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
