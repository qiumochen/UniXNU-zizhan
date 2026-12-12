# 2026-12-09 凌晨无人值守闭环：原厂 CamX 软 ISP v2 + Metal Compute SoftISP + `IOSurfaceSharedEvent` 跨进程（Selector 36/38 + 共享原子页）+ `VPU-ENC-A` 硅上二分 + 第三方脱壳 IPA 预检

日期：2026-12-09（UTC+8）  
分支：`wip/2026-12-06-fix-cb-cm-wifi`（基线 `db9a3cc`）  
安全口径：全部实机运行严格执行 100% 静音无人值守（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，不含 `zizhan_audio_attended=1` / `zizhan_user_present=1` / `zizhan_haptics_dry=0`），零 UFS 分区写入（仅 `fastboot boot`），不合并 `main`，六大密封锚点原封未动。

## 1. 一句话结论

本轮无人值守通宵专项围绕 **Track A（相机标定、Metal GPU SoftISP、`IMX766 IFE_0 WM24`）**、**Track B（`IOSurfaceSharedEvent` 内核接线、18 系统 App、5 款第三方脱壳 IPA 预检与安装器抗挂起修复）**、**Track C（`VPU-ENC-A` 硬编环回硅上二分）** 完成全量编码、主机单测、双 defconfig 内核编译（`v5` → `v6`）及两轮静音实机验证（`vpu-enc-probe5-v5`、`overnight-1209-v5`）：

| 轨道 | 事项 | 结论 | 核心证据 |
| --- | --- | --- | --- |
| **Track A1** | 小米原厂 CamX Chromatix 标定软 ISP v2（双色温 CCM + 普朗克色域 AWB 钳制 + 径向 LSC + 双线性采样 + YCbCr 纯色度 3×3 降噪 + ISO 门控锐化） | **`DEVICE_VERIFIED`（暗光零偏色）** / 白天实景主观画质 `PENDING_ATTENDED` | `zizhan-cam-color.py` **209/209 PASS**；`overnight-1209-v5` 暗室三摄实采实现零色偏零彩噪：`1x(L=5.8 C=0.0 RGB=5.8/5.8/5.8)`、`06x(L=6.3 C=0.1 RGB=6.3/6.3/6.4)`、`front(L=11.1 C=0.0 RGB=11.1/11.1/11.1)` |
| **Track A2** | Metal Compute SoftISP (`userland/zizhan-cam-metal-isp.h` + `tools/zizhan/tests/cam-metal-isp.py`)，5×5 Malvar-He-Cutler 去马赛克 + LSC + 双色温 CCM + 高光软肩 sRGB OETF | **`HOST_VERIFIED`（真实 Metal GPU 实跑）** | 已接入 `check-daily-use-host.py`；在宿主机 Apple Silicon Metal GPU 实编实跑合成 RAW10 帧，中性灰 `ctr=(177,177,177)`、角部 LSC 提升 `cor=(193,193,193)` |
| **Track A3** | `IMX766` 主摄 `IFE_0 WM24` `mode=2/4/1` 实机扫频 | **`DEVICE_VERIFIED`（根因定位）** | `overnight-1209-v5` 实机证实 `CSID_0 RDI0` 已完整接收整帧（`bytes=3932160/3932160 = 2560×1536, crc=0`），`IFE_0 bus_ver=0x20020000` 在 2D `mode=2` 报 `szv=BIT(24)`、在 1D `mode=4/1` 报 `viol=BIT(24)` 且 `wm24_addr=0x0`；安全回退 `OV13B10`，零 SMMU 泄漏 |
| **Track B1** | XNU `0054-zizhan-iosurface-shared-event.patch`（Methods `36/38/40/41`、Traps `6/7`、只读 4 KiB 256 槽用户态映射原子页、Methods `21/44` 归属校验，支持 `zizhan_shared_event=0` 回退） | **`v5` 实机验证创建 + `v6` 补齐 Selector 38 与共享原子页（双核 `HOST_VERIFIED` 待真机复跑）** | `overnight-1209-v5` 实机日志出现 `IOSurfaceSharedEvent created eid=1..4`（0 panic），并捕获 `selector 38 not implemented (scalars 1 in, 4 out)`；反汇编 22H374 `IOSurface.framework` 精确确认 `-[IOSurfaceSharedEvent initWithOptions:]` / `initWithMachPort:` / `signaledValue` ABI 后，在 `v6` 补齐 Selector 38 与共享 4 KiB `signaledValue` 页 |
| **Track B2** | 18 款系统 App + `pong_vrr=1` + `DAILY-02` 联测（`overnight-1209-v5`） | **`17/18 PASS`**（`Maps` 因 `v5` 缺 Selector 38 黑屏，已在 `v6` 修复） | `0` 崩溃、`0` 红线；`Settings` 首启秒显、`Safari` 3/3 冷启 0 崩溃 + 1080p 弹幕全彩解码（`dec=31, roi_chroma=196.3, wifi=16.35 Mbps`）、`VRR` 切换 `vrr_err=0`、`DAILY-02` `max_inv=0` |
| **Track B3** | 5 款代表性脱壳中文 App IPA 静态预检 + `ZizhanInstaller` 挂起重绑修复 | **5/5 `READY_FOR_DEVICE`（主机预检）** / 实机侧载待 USB 重连后运行 `overnight-1209-v6` | 修复内嵌 fat `libellekit.dylib` 的 arm64 thin + 4K codesign padding 后 5/5 脱壳包均 `cryptid=0`；实机发现 iOS 后台挂起会使 `ZizhanInstaller :8088` socket defunct，已修复 `ZizhanInstaller.m` 重绑循环与 `zizhan-ipa-compat.py` 连接重试 |
| **Track C** | `VPU-ENC-A` (`zizhan_vpu_probe=5`) WC 零初始化修复 + 分步埋点实机二分（`vpu-enc-probe5-v5`） | **`HOST_VERIFIED`（硅上精准二分至 `session_enter` 之后）** | `cycle.sh` `vpu-enc-probe5-v5`（508 KB ramoops，安全回安卓 `29.1 °C`）证实通过 `smmu_ok (bank=71 ranges=857 tbl_pages=16)`、`PAS_AUTH_AND_RESET`、`SYS_INIT` 与 `STEP session_enter`，硬复位（`BootReason:2`，0 XNU panic）发生在 `zizhan_vpu_encode_probe5_run` 内部 |

## 2. 技术改动明细

### 2.1 Track A1 / A2 / A3：相机标定、Metal GPU SoftISP 与 `IMX766`
- **原厂标定提取**：只读采集设备原厂 CamX 调校二进制中 `cc13_ife_v2` 双色温 3×3 CCM 与 CCT 触发点（`OV13B10`、`IMX596`、`IMX766`），确认旧通用矩阵蓝通道增益偏低（`+1.344 / -0.273 G` 对比原厂 `+1.910 / -0.786 G`），直接导致此前弱光发黄与高 ISO 彩噪。
- **软 ISP v2（`userland/zizhan-cam-proto.h`、`drivers/PongPower/ZizhanCamStream.h`）**：
  - 新增 `zizhan_cam_awb_clamp_locus()`（普朗克色温双曲线钳制，避免暗光白平衡发散）。
  - 新增 `zizhan_cam_sensor_ccm_q8()`（按传感器与 AWB R/B 比值在原厂 Daylight/Warm 双矩阵间连续插值，行和恒为 256）。
  - 新增 `zizhan_cam_isp_raw10_to_bgra_calibrated()`（双线性分数坐标 Bayer 采样 + 径向二次 LSC 暗角补偿 + 双色温 CCM）。
  - 新增 `zizhan_cam_postprocess_bgra()`（堆上 scratch 缓冲的 YCbCr 纯色度 3×3 降噪，随 ISO 自适应增强 + ISO 门控亮度反锐化掩模）。
  - `tools/zizhan/tests/zizhan-cam-color.c` 新增 16 组标定回归用例，共 **209/209 PASS**。
- **Metal Compute SoftISP（`userland/zizhan-cam-metal-isp.h`、`tools/zizhan/tests/cam-metal-isp.py`）**：
  - 单 pass MSL 计算着色器 `zizhan_raw10_to_bgra_metal`，完整实现 MIPI RAW10 解包、5×5 Malvar-He-Cutler 梯度校正去马赛克、径向 LSC、双色温 CCM、高光软肩 roll-off 与 sRGB OETF；已接入 `tools/zizhan/mac/check-daily-use-host.py`，在 macOS 宿主机真实 Metal GPU 上编译并执行像素级断言。
- **`IMX766 IFE_0 WM24`（`drivers/PongPower/ZizhanCamIsp.h`、`drivers/PongPower/ZizhanCamStream.h`）**：
  - 新增 `wm_mode=4`（1D 字节宽度 `stride=0`）并在 `cphyCands[]` 扫频 `mode=2/4/1`；硅上证实 `CSID_0` 已抓满 `3932160/3932160 B`（`2560×1536`）零 CRC 错帧，问题收敛至 `VFE 680 (bus_ver=0x20020000)` `WM24` 寄存器排布差异。

### 2.2 Track B1 / B2 / B3：`IOSurfaceSharedEvent`、系统 App 与第三方脱壳 IPA 基建
- **XNU `patches/xnu-ipados18/0054-zizhan-iosurface-shared-event.patch`**（`v5` 实机发现缺 Selector 38 后，反汇编 22H374 `IOSurface.framework` 完成 `v6` 完整闭环）：
  - `-[IOSurfaceSharedEvent initWithOptions:]` 依次调用 Selector 36（返回 `out[0]=port`、`out[1]=user_va`）与 Selector 38（`in[0]=port`，返回 `out[0]=port, out[1]=user_va, out[2]=traceID, out[3]=options`）；跨进程 `initWithMachPort:` 直接调用 Selector 38；`-[IOSurfaceSharedEvent signaledValue]` 在用户态无锁直接解引用 `*(uint64_t *)user_va`。
  - 内核侧在 `IOCoreSurfaceRoot::start` 分配单一 4 KiB 共享页（`gSharedEventPage`，256 × `uint64_t` 槽位），每个 `IOSurfaceRootUserClient` 首次使用时只读映射至 `fTask`（`kIOMapReadOnly`），关闭/析构时统一释放；`trapSignalSharedEvent`（Trap 7）原子更新共享页并 `IOLockWakeup`，`trapWaitSharedEvent`（Trap 6）通过有界 `IOLockSleepDeadline`（≤5000 ms）等待；Selector `21/44` 校验证实 surface 句柄存在后返回成功；提供 `zizhan_shared_event=0` 运行时回退。
- **安装器与侧载工具稳健性**：
  - `userland/installer/ZizhanInstaller.m`：`http_server_thread` 改为外层重绑循环，当 iOS `runningboardd` 挂起导致监听 socket defunct（`accept()` 返回错误）时自动关闭并重建 `:8088`。
  - `tools/zizhan/mac/zizhan-ipa-compat.py`：拉起 `com.zizhan.installer` 后对 `:8088` 上传增加有界重试，避免启动竞态 `ConnectionRefusedError`。

### 2.3 Track C：`VPU-ENC-A` (`zizhan_vpu_probe=5`)
- `drivers/PongPower/ZizhanVpuEncodePlan.h`：将非 volatile `zizhan_vpu_mem_zero_local` 替换为 `zizhan_vpu_wc_zero(req->enc_backing_va, ly->total_backing_bytes)` 以确保 WC DMA 内存安全清零。
- `drivers/PongPower/ZizhanVpuBringup.h`：新增 `STEP smmu_ok`、`STEP session_enter`、`STEP enc_done` 三个埋点；`vpu-enc-probe5-v5` 实机证实复位发生在 `STEP session_enter` 之后的编码会话内部，对默认启动与 `VPU-05` 零影响。

## 3. 验证记录与构建产物

- **宿主机回归（全绿）**：
  - `check-daily-use-host.py`（含 `zizhan-cam-color.py` 209 cases、`cam-metal-isp.py` Apple M4 Max GPU、`cam-isp.py`、`zizhan-vpu-encode.py`、`check-infra-app-host.py` 5/5 套件）、`check-display-host.py`（含 `zizhan-shared-event.py`）、`check-wifi-host.py`、`xnu-patch-format.py`（11/11）全部 PASS。
- **双 defconfig 内核编译（`v6`，含 `0054` Selector 36/38 + 共享 4 KiB 页）**：
  - CI (`pong_ipados18_ci_defconfig`, `18,026,120 B`)：`196b1dad8e4ee02a9e1a2208796a809d8b833bd664a945f541f47a95bf4fc44a`
  - GPU (`zizhan_ipados18_gpu_defconfig`, `45,485,088 B`)：`59b85c3f4ee52199c8af819666014dd3e327346cdf8ecead3b343a6af14ce00a`
- **实机静音运行**：
  1. `vpu-enc-probe5-v5`（`cycle.sh`，ramoops `508,232 B`，回安卓 `29.1 °C`）：通过 `smmu_ok` + `PAS_AUTH_AND_RESET` + `SYS_INIT` + `STEP session_enter`，随后硬复位（`BootReason:2`），零 XNU panic。
  2. `overnight-1209-v5`（`zizhan-pre-attended-smoke.py`，实时 klog `2,039,582 B`，`0` 崩溃、`0` 红线）：暗室三摄零偏色（`C=0.0..0.1`）、`IOSurfaceSharedEvent created eid=1..4`、17/18 App PASS（`Maps` 指向缺 Selector 38，已于 `v6` 补齐）、`VRR` 与 `DAILY-02` PASS；干净重启回 Android。
  3. 启动 `overnight-1209-v6` 时在 `adb reboot bootloader` 后触发 Mac Studio 后置 USB-A 约 1/10 概率的 `AppleUSB20HubPort` fastboot 枚举丢失（单次 VBUS 循环未重附着），依规立即停手避免循环重试，手机处于安全状态待物理重插 USB 后继续 `v6` 验证与 5 款脱壳 IPA 实测。
- **离线备齐镜像（均 `cmdline <= 1000 B`）**：
  - 静音 `v6` 全量验证镜像：`out/overnight-1209-v6/pong-xnu-initial.img`（`1e773c905c32…`，`cmdline=1000 B`，`dry=1`）
  - 静音 `v7` 全量验证镜像（新增 `thid_should_crash=0`）：`out/overnight-1209-v7/pong-xnu-initial.img`（`c9fbb296f16b…`，`cmdline=972 B`，`dry=1`）
  - **在场验收镜像（仅离线打包，未引导，严禁无人值守启动）**：`out/next-fix-1209-attended/pong-xnu-initial.img`（`7b90e89243bf…`，GPU 核 `59b85c3f…`，含新标定 Soft-ISP v2、`IOSurfaceSharedEvent` Selector 36/38 共享页、`thid_should_crash=0`、`pong_vrr=1`、`zizhan_audio_attended=1`）

## 4. 上午实机续跑与 5 款真实脱壳中文 App 实测闭环（08:21–09:23 CST）

### 4.1 Android 端局域网双通道常驻自救守护（实机冷重启验证通过）
- 为避免后续无人值守再受 Mac 后置 USB 枚举偶发丢失阻断，在手机 Android 侧（仅 `/data/adb/`，零系统分区写入）部署 KernelSU `late_start` 自启动双通道救援服务：
  - `:8090` 局域网 HTTP 自救接口（强制校验 RFC1918 来源 + 256-bit Bearer Token；无鉴权返回 `401`），支持 `GET /status`、`POST /usb-reset`（免重启软复位 `a600000.dwc3` USB gadget + `adbd`）、`POST /adb-tcp`、`POST /reboot`、`POST /reboot-bootloader`。
  - `:5555` RSA 鉴权 Wireless ADB 备用通道。
- 仓库新增零硬编码宿主机客户端 `tools/zizhan/mac/lan-rescue.py`（动态 ARP 发现 + `ProxyHandler({})` 绕过本地代理）与主机单测 `tools/zizhan/tests/lan-rescue.py`（已接入 `check-daily-use-host.py`），并将 `lan-rescue.py recover-usb` 接入 `tools/zizhan/mac/boot.sh` 作为 fastboot 附着失败时的自动恢复链。
- 实机验证：从 iPadOS 执行 `reboot target=android` 完整冷重启后，Android 开机 28 s 内自动拉起 `:8090` 与 `:5555`，`lan-rescue.py status` 直接返回 `200 OK`。

### 4.2 `overnight-1209-v6` 实机门禁：`Maps` 修复达 `18/18` App 全通 + `IOSurfaceSharedEvent` 实机打通
- `overnight-1209-v6`（GPU 核 `59b85c3f…`，100% 静音）在真机上跑通：
  - **`0054` `IOSurfaceSharedEvent` Selector 36 + 38 + 共享 4 KiB 原子页硅上实证**：早期启动日志直接捕获 `IOSurfaceSharedEvent created eid=1..3` 与 `IOSurfaceSharedEvent lookup eid=1..3 va=0x100ebe000..010`；`selector 38 not implemented` 彻底清零。
  - **18/18 系统 App 冒烟全通过、0 崩溃、0 红线**：此前 `v5` 黑屏的 `Maps`（`com.apple.Maps`）本轮正常渲染高德地图底图与权限弹窗（`L=197.1/9.1, ZC=+136`）；`klog-doctor` 0 红线、`crash-triage` 0 崩溃、`DAILY-02` PASS、`Safari` 3/3 冷启与 1080p 弹幕全彩解码（`dec=31, roi_chroma=198.4, wifi=16.76 Mbps`）。
  - 早期启动日志同样实证 `PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)` 6 次 120↔60 Hz 切换（`res=0, skips=0`）。

### 4.3 5 款真实脱壳中文 App 实机侧载与冷启实测 + 两大通用兼容根因修复
- **根因 1（`installd` `orig_ok=0` 误判 local key）**：首次上传未签名的真实脱壳包 `kumone-netease.ipa` 时，实机捕获 `MIInstallerClient` 报错 `was signed with a local key but did not specify either the com.apple.developer.app-management-domain entitlement`。反汇编 22H374 `InstalledContentLibrary.framework`（`-[MICodeSigningVerifier _getMICodeSignerTypeFromMISInfoDict:...]` 与 `MICodeSigningInfo`）证实：`libmis` `kMISValidationInfoSignerType=6` 映射为 `MICodeSignerTypeLocalSigningKey (5)`，而 **`AdHoc` 应为 `1`（`MICodeSignerTypeAdHoc`）**。已修复 `userland/ui_compat18.c`（`int stype=1;`），并在 `tools/zizhan/tests/ipa-install18.py` 补齐防回退单测；同时为 `ZizhanInstaller.m` 增加 `application.idleTimerDisabled = YES` 防止大包上传期间 60 s 自动锁屏中断 `:8088`，并修正 `zizhan-ipa-compat.py` Row 0 点击坐标 `(656, 956)` 与 LAN 代理绕过。
- **根因 2（第三方崩溃 SDK 触发 `OS_REASON_GUARD 0x2000000600000000`）**：首轮实机冷启 `SenPlayer` 与 `小红书` 均在初始化 Firebase Crashlytics / 崩溃捕获 SDK 调用 `task_set_exception_ports` 时被 XNU `osfmk/kern/ipc_tt.c` 以 `kGUARD_EXC_EXCEPTION_BEHAVIOR_ENFORCE` 强制 SIGKILL。核对 XNU 源码确认 `TUNABLE(bool, thid_should_crash, "thid_should_crash", true)` 支持直接通过启动参数 **`thid_should_crash=0`** 放行。已将 `thid_should_crash=0` 纳入 `tools/zizhan/mac/ci_boot_ufs.sh` 默认参数并在 `overnight-1209-v7` 实机验证生效。
- **5 款脱壳中文 App 实机结果汇总（`overnight-1209-v7`，`thid_should_crash=0`）**：

| App | Bundle ID | 体积 | 实机安装 | `v7` 冷启实测 | 关键观测与根因 |
| --- | --- | --- | --- | --- | --- |
| **Kumone（网易云音乐）** | `sb.moe.kumone` | 8.4 MB | **`PASS` (`ok=1`)** | **`PASS_ALIVE_RENDERED`** | 完整侧边栏 + Wi-Fi 实载首页歌单封面 + `AVAudioSessionCategoryPlayback ok=1` + Adreno GPU 渲染，0 崩溃 |
| **Bilibili（哔哩哔哩）** | `tv.danmaku.bilianime` | 252 MB | **`PASS` (`ok=1`)** | **`PASS_ALIVE_RENDERED`** | 10 个 App Extensions 全签过装；冷启完整渲染隐私协议页与主界面，`zc_delta=+306`，0 崩溃 |
| **小红书** | `com.xingin.discover` | 185 MB | **`PASS` (`ok=1`)** | **`PASS_ALIVE_RENDERED`** | **`thid_should_crash=0` 直接修复**（`v6` 秒退 → `v7` 完整渲染隐私保护弹窗与系统定位权限弹窗，`zc_delta=+211`，0 崩溃） |
| **SenPlayer** | `com.wuziqi.SenPlayer` | 71 MB | **`PASS` (`ok=1`)** | `FAIL_ENTITLEMENT` (`SIGABRT` @ 651 ms) | 已过 Crashlytics（不再触发 `OS_REASON_GUARD`），随后因裸 Ad-hoc 签名未带 CloudKit `icloud-container-identifiers` entitlement 抛出 `CKException: containerIdentifier can not be nil`（后续补签时保留/注入 CloudKit entitlement 即可） |
| **微信（WeChat）** | `com.tencent.xin` | 347 MB | **`PASS` (`ok=1`, 17.4 s)** | `FAIL_MACH_PORT_GUARD` (`0x20000002` @ 2.88 s) | 成功加载 Flutter/Cronet/FFmpeg/OpenSSL/WidgetExt、弹出系统通知权限框并打开 Adreno GPU slot 13 与 Turnip Metal；于 2.88 s 触发 `GUARD_TYPE_MACH_PORT / kGUARD_EXC_MOD_REFS (0x2000000200003703)`（伴随第三方注入插件 `zds` 日志），待后续针对性定位 |

- **全量宿主机套件**：`check-daily-use-host.py`（含新增 `lan-rescue.py` 与 `ipa-install18.py` 4/4）、`check-display-host.py`、`check-infra-app-host.py`（5/5）全部 PASS；手机已安全重启回 Android（`batt=100%`, `30.8 °C`, USB + LAN `:8090`/`:5555` 双通道在线）。
