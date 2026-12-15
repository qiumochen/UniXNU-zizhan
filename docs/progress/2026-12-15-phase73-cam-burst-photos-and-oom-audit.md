# Phase 73：相机连拍/相册闭环单波次尝试（`NO_FASTBOOT` 止损）与 `Camera` 后台 `metal_oom=623` 根因定界修复（2026-12-15）

- **日期与时间**：2026-12-15 14:47–15:05 CST（基线 `origin/main` = `15fd96c8dc91062babf8793a3ca8a771a69954c1`，PR #33 候选）
- **安全与红线遵守**：100% 静音无人配置（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`zizhan_outer_native=0`，`zizhan_cam_ife0=0`）、**零 UFS 分区写入**、**机内 OS 窗口维持 `fix-phase66-audit-v88-64g` 零重刷**、**六大密封锚点零修改**、**遇 `NO_FASTBOOT` 立即止损零盲重试**、零内核/驱动改动。

---

## 一、双层口径总览

### A. 用户可见里程碑与实机验真增量（严格区分 `DEVICE_VERIFIED` 与 `HOST_VERIFIED`）
- **实机验真增量（`DEVICE_VERIFIED`）**：**无新增**。原计划单波次合并验证 `DU-173`（10× 混合连拍 + `Photos.app` 多选删除/最近删除恢复）与 `DU-234`（前后置双轨录像 `tkhd` 方向复核）在进 fastboot 阶段命中 **`NO_FASTBOOT`**（连续 `11/11` 零拔插后第 12 次：`11/12`），按铁律立即止损零盲重试。`DU-173` 维持 `IN_PROGRESS`，`DU-234` 维持 `TODO`，绝不注水。
- **主机侧根因闭环与源码就绪（`HOST_VERIFIED`）**：
  1. **Phase 72 60 分钟长稳唯一非阻断告警 `Camera[347]`/`Camera[290]` `metal_oom_count=623` 精确根因定位并完成双点低风险源码修复**（未改内核、未刷机内 OS）：定位为 **① `Camera.app` 后台预热无条件启流** + **② `CIDetectorTypeQRCode` 每 20 帧缓存 CoreImage Metal 中间纹理耗尽 128 MiB 槽位**；修复已过 ASan/UBSan 与真实 `arm64-apple-ios18.0` `libpong-ui18.dylib` `-Wall -Wextra -Werror` 编译门禁，待下次 OS 窗口刷新后实机验真；
  2. **可复用单波次脚本落地**：新增 `tools/zizhan/mac/run-wave-cam-burst-photos.py` 与 `tools/zizhan/tests/run-wave-cam-burst-photos.py`（`4/4` PASS，接入 `check-daily-use-host.py`，内置 100% 静音校验、41m 冷静窗+温控门禁、PNG 有效性/ROI 差分校验、macOS Vision OCR 动态控件定位、`klog-doctor 0/12` 红线检查及 Phase 69 加固纯内存回程），物理重插前面板 USB-C 后可直接复用闭环 `DU-173` + `DU-234`。

### B. 工程 / 工具 / 文档增量
- 新增：`tools/zizhan/mac/run-wave-cam-burst-photos.py`、`tools/zizhan/tests/run-wave-cam-burst-photos.py`（注册至 `tools/zizhan/mac/check-daily-use-host.py`）；
- 源码加固：`userland/zizhan-stock-camera18.h`、`userland/zizhan-avcapture18.h`、`userland/zizhan-cam-proto.h` 及 ASan/UBSan 单测 `tools/zizhan/tests/stock-camera18.c`、`tools/zizhan/tests/avcapture18.c`；
- 台账与证据同步：本报告、`docs/progress/STATUS.md`、`docs/progress/DAILY_USE_BACKLOG.md`、`porting.toml`（`diagnostics` / `location-sensors`）。

---

## 二、目标 1：`DU-173` + `DU-234` 单波次尝试与 `NO_FASTBOOT` 止损记录

### 1. 脚本与离线预检（`HOST_VERIFIED`）
- 新建 `tools/zizhan/mac/run-wave-cam-burst-photos.py` 覆盖：
  - `DU-173` 相机 10× 混合连拍（后置 `1x` 4 张含 `100 ms` 急点防抖 + 后置 `1x` 双轨录像 + 前置 `IMX596` 双轨录像 + 前置 2 张 + `0.6x` 1 张 + 后置 `1x` 1 张，校验 `ZscamPhotoGate` 门禁与左下角 `54×54` 缩略图 ROI 变化）；
  - `DU-234` 后置 `1x`（`lens=1`）与前置 `IMX596`（`lens=2`）双轨 MJPEG + 48 kHz LPCM `.mov` 录像入库、`PHOTO_EXIF`/`tkhd` 旋转矩阵核验与 `Photos.app` 视频缩略图/预览核查；
  - `DU-173` `Photos.app` 多选删除 -> 侧栏 `最近删除` -> 恢复闭环（内置预编译 macOS Vision OCR 定位中文按钮并读取图库总数前后变化，非 macOS 自动降级确定性坐标，含工具栏亮起差分按钮定位）；
  - 严格前置门禁：`daily-use-regression.py --mode daily --require-silent-bootargs --dry-run`、41 分钟冷静窗（`uptime_s >= 2460`）、电池温度门禁（`<= 36.0 °C`）、`klog-doctor 0/12` 红线检查及 Phase 69 `return_to_android_from_ios()` 回程。
- 离线验证：`python3 tools/zizhan/tests/run-wave-cam-burst-photos.py -v` **4/4 PASS**，`--dry-run` 在 `out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393`）输出 **`DRY_RUN OK`**。

### 2. 实机尝试与 `NO_FASTBOOT` 止损证据
- **引导镜像**：`out/phase71-v59-default-silent/pong-xnu-initial.img`（`db40e393ac170331…`，`v59` 默认全关 100% 静音、`pong_autoreset=420`）；
- **前置检查（14:54:34 CST）**：`preflight_rc=0`、`vision_ocr_ready=true`、只读 Android 状态 `uptime_s=4237 s`（70.6 分钟 > 41 分钟）、电量 `100%`、电池温度 `26.8 °C`、`usb_state=CONFIGURED`、有线 ADB 在线（`hub 8-3 port 2`）；
- **关键时间线（本地脱敏摘要，对应证据 `usb-attach-a48c628f.json`）**：
  - `t=5.05 s`：有线 ADB 在线，`usbkick.sh remember` 记录 `hub 8-3 port 2`；
  - `t=6.00 s`：`lan_pre_reset_dwc3` HTTP 200（`usb_reset_scheduled`）；
  - `t=8.85 s`：`lan_reboot_bootloader` HTTP 200（`rebooting_bootloader`），手机切入 ABL fastboot；
  - `t=53.85 s` / `t=111.00 s`：两次有界 `usbkick` 重置 `hub 8-3 port 2`，全程 `0` 个 fastboot USB 对象枚举；
  - `t=149.81 s`（14:57:06 CST）：`usb-attach.py` 返回 `rc=2`（`NO_FASTBOOT`，`kicks=2`，`seen_fastboot_objects=false`，`needs_physical_replug=true`），脚本**立即中止、零盲重试**，未执行 `fastboot boot`，未触碰机内数据。
- **恢复路径**：手机在 ABL fastboot 约 17–20 分钟后（`~15:12–15:15 CST`）自动返回原厂 Android；下一次执行 fastboot 实机波次或白天在场签收前，建议人工物理拔插一次前面板 USB-C 线以消除主机侧端口枚举卡滞。

---

## 三、目标 2：Phase 72 `Camera` `metal_oom_count=623` 精准根因定位与源码修复

### 1. 日志铁证（基于 Phase 72 Attempt 1 恢复日志与 Attempt 2 完整 60 分钟 `klog.txt`）

对 Phase 72 两次实机原始日志的精确交叉解析推翻了「`Camera` 落入 `64 MiB` 槽位」的初步猜测，锁定了**双重确定性根因**：

| 观测维度 | 实测日志数据 | 结论 |
| --- | --- | --- |
| **`Camera` GPU 窗口槽位** | Attempt 1：`PONG ADRENO: client Camera slot 7 window 128 MiB`（`KindOther`，非 `64 MiB`） | 根因**不是** `ZizhanGpuWindows.h` 槽位偏小；扩大槽位只会推迟而非消除 OOM |
| **持续后台流式帧数** | Attempt 2 未打开 `Camera.app`，但 `Zizhan avcap18: METAL_ISP` 持续输出 `frame#15300..#27720`（整个 60 分钟累计 27,720+ 帧） | **根因 ①**：`SpringBoard` 开机后台预热 `Camera.app`（`UIApplicationStateBackground=2`）时，`zscam_setup_session()` 无条件设 `g_zscam.running_desired = true` 并调用 `startRunning`，且未订阅 `NSNotificationCenter` 后台通知，导致 `Camera` 在后台持续跑 60 分钟 Metal SoftISP |
| **首次 OOM 触发帧** | Attempt 1（`Camera[347]`）：`frame#1..#810` 为 **0 OOM**；**`frame#821`** 首次出现 `native-metal: texture refused: texture: OutOfMemory(Device)` | `820 / 20 = 41` 次 CoreImage 调用 × ~`3 MiB`（`960×720 BGRA` 中间纹理）≈ `123 MiB`，恰好填满 `128 MiB` GPU 窗口 |
| **稳态 OOM 精确周期** | Attempt 2（`Camera[290]`）：跨 `12,420` 帧（`15300..27720`）命中 **`623` 次 OOM**，`12,420 / 623 = 19.94` 帧/次（时间间隔中位 **`1.58 s`**，来自多个并发工作线程 TID） | **根因 ②**：`userland/zizhan-avcapture18.h` 中 `(ctx->frames_delivered % 20u) == 1u` 每 20 帧调用 `CIDetectorTypeQRCode featuresInImage:`；尽管传入软件 `CIContext`，iPadOS 18 CoreImage 内部仍基于 `_CIMetalDeviceIsSupported()=1` 创建并缓存 Metal 中间纹理（未禁 `kCIContextCacheIntermediates`、未调 `clearCaches`），41 次调用后占满 `128 MiB` 窗口，此后每 20 帧稳定触发一次非致命纹理拒绝 |
| **为何 0 崩溃且不影响 `METAL_ISP`** | `METAL_ISP`（`mode=buf2`）在 `READY` 时一次性预分配常驻 buffer，稳态 `13–19 ms` 不依赖新纹理；`0023-zizhan-oom-trim-retry.patch` 仅释放空闲块，无法回收 CoreImage 持有的活跃缓存纹理 | 解释了为何 623 次 OOM 下 `Crashes=0`、`health_rc=0`、`BO fell_back=0`，但必须从 `Camera` 后台启流与 CoreImage 中间缓存两处根治 |

### 2. 低风险用户态源码修复（`HOST_VERIFIED`，零内核改动、暂不刷机内 OS）

1. **`userland/zizhan-stock-camera18.h`（阻止后台预热启流 + 补齐通知生命周期 + 显式 `tkhd` 日志）**：
   - 新增纯 C 可测门禁 `zscam_should_autostart_for_app_state(long app_state)`：仅在 `UIApplicationStateActive (0)` 或前台启动过渡 `UIApplicationStateInactive (1)` 时自动 `startRunning`，`UIApplicationStateBackground (2)` 后台预热仅完成镜头配置、**绝不启动摄像头/Metal SoftISP**；
   - 在 `zscam_app_did_finish()` 中通过 `NSNotificationCenter` 同时监听 `UIApplicationDidEnterBackgroundNotification`、`UIApplicationDidBecomeActiveNotification` 与 `UIApplicationWillEnterForegroundNotification`，确保 UIScene 路径退后台也可靠停流释放预览与传感器；
   - 在录像首帧 `setTransform:` 后补充打印 `ZIZHAN_STOCK_CAMERA: VIDEO tkhd rot=%d mirror=%d lid=%d win_ori=%ld lens=%d`，便于后续 `DU-234` 实机直接从 klog 核对 `tkhd` 旋转矩阵。
2. **`userland/zizhan-cam-proto.h` + `userland/zizhan-avcapture18.h`（杜绝 CoreImage 中间纹理累积）**：
   - 新增纯 C 门禁 `zizhan_cam_should_run_ci_qr(frames_delivered, ci_qr_disabled)`（默认每 60 帧采样一次，保留 `zizhan_cam_ci_qr=0` 运行时开关；低开销零 Metal ISO-18004 C QR 扫描器仍维持每 4 帧高频运行）；
   - 创建 CoreImage `CIContext`/`CIDetector` 时显式传入 `kCIContextCacheIntermediates = kCFBooleanFalse`，每次 `featuresInImage:` 后及 `zcam_sess_stop()` 退后台时调用 `[ctx->ci_context clearCaches]` 立即归还中间纹理。
3. **主机侧验证结果**：
   - `python3 tools/zizhan/tests/stock-camera18.py -v`：**3/3 PASS**（含 ASan/UBSan C 单测 + 真实 `arm64-apple-ios18.0` `libpong-ui18.dylib` `-Wall -Wextra -Werror` 编译通过）；
   - `python3 tools/zizhan/tests/avcapture18.py -v`：**PASS**（C11 ASan/UBSan + macOS ObjC 运行时测试通过）；
   - 本阶段严格保持机内 OS 窗口 `fix-phase66-audit-v88-64g` 不重刷，上述源码将在下次 OS 窗口更新时一并刷入并实机验证 `metal_oom_count -> 0`。

---

## 四、后续动作

1. **物理重插前面板 USB-C 后**：
   - 优先支持用户白天 5 分钟在场签收（`PARK-02` 亮场三摄清晰度结项 `OBS-11` + `M4` 双系统引导菜单落盘决策，详见 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md)）；
   - 或直接运行 `python3 tools/zizhan/mac/run-wave-cam-burst-photos.py` 一次性闭环 `DU-173`（10× 连拍 + `Photos.app` 删除/恢复）与 `DU-234`（前后置双轨录像方向对比）。
2. **下次 OS 窗口更新时**：将本阶段已 `HOST_VERIFIED` 的 `libpong-ui18.dylib`（含 `Camera` 后台预热防启流 + CoreImage `clearCaches` + 显式 `VIDEO tkhd` 日志）与 Phase 65 `0023-zizhan-oom-trim-retry.patch` 一并纳入，再做长稳复核确认 `metal_oom_count == 0`。
