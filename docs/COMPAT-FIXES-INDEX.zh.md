# iPadOS 18 on MIX Fold 2 核心驱动与用户态兼容修复清单

本索引汇总 `UniXNU-zizhan`（Xiaomi MIX Fold 2 / `zizhan`，SM8475，iPadOS 18.7.10 / `22H374`）仓库中全部 XNU 内核补丁、核心平台驱动以及用户态兼容修复，并映射到各自的主机自动化回归门禁，便于日常维护与故障定位。

---

## 一、XNU 内核补丁分组索引（`patches/xnu-ipados18/`，共 57 份：`0001..0058`，无 `0007`）

| 分类 | 补丁编号与名称 | 核心作用 | 关键开关 / 回归门禁 |
| --- | --- | --- | --- |
| **基础架构与内存/启动** | `0001-pong-darwin24`, `0003-qsort-bounded-recursion`, `0004-pong-panic-reset-hook`, `0022-zizhan-kmem-range-diagnostics`, `0035-zizhan-chosen-boot-args`, `0050-zizhan-pong-multibank-isphysmem` | Darwin 24 平台引导、多 Bank 10 GB RAM（`U-04`）、`/chosen zizhan-boot-args` 超长参数透传、有界递归防栈溢出与 panic 复位 | `kmem-range-diagnostics.py`, `zizhan-memory-map.py`, `zizhan-memory-isphysmem.py`, `boot-packaging-guards.py` |
| **验签加速与冷启（6 s）** | `0017-zizhan-cs-cache-failure-stage`, `0019-zizhan-cs-cache-map-diagnostics`, `0052-zizhan-cs4k-parallel-and-amfi-cache` | 4 核并行 4 KiB 代码签名页哈希校验与 AMFI 缓存，将冷启压缩至 ~6 s | `perf02b-boot-power.py`, `xnu-patch-format.py` |
| **显示、GPU、折叠屏与 120 Hz/VRR** | `0006-pong-resource-notify-during-config`, `0009-zizhan-dpu-flip-cpu-frame`, `0011-zizhan-panel-pool-canvases`, `0012-zizhan-swapwait`, `0013-zizhan-latch-async`, `0014-zizhan-fast-core`, `0015-zizhan-panel-slot-mapping`, `0020-zizhan-display-power-observer`, `0021-zizhan-display-owner-accounting`, `0037-zizhan-fast-core-move`, `0039-zizhan-swap-fence-snapshot`, `0045-zizhan-ux-hygiene-upl-fastpath`, `0054-zizhan-iosurface-shared-event`, `0057-zizhan-minisurf-1d-width` | 内屏 120 Hz / VRR、外屏合盖切换、26 槽位 GPU 并发、异步 latch/swapwait、跨进程 `IOSurfaceSharedEvent`（修复原生 `Maps`/Metal 同步）与 `MiniIOSurface` 1D 线性缓冲宽度放宽至 16 MiB（根治 `Spotlight` `21504×1 L008` `0xe00002c2` `SIGABRT`） | `check-display-host.py`, `zizhan-gpu-windows.py`, `zizhan-shared-event.py`, `panel-pool.py`, `display-owner.py` |
| **触控、按键、外屏唤醒与深睡** | `0002-zizhan-fts`, `0010-pong-power-key-reset`, `0016-zizhan-scroll-probe`, `0018-zizhan-bounded-control-drag`, `0030-zizhan-touch-edge-drag`, `0042-zizhan-standby-input-quiesce`, `0044-zizhan-volume-key-click-pace`, `0046-zizhan-platform-sleep`, `0048-zizhan-cover-power-key`, `0053-zizhan-sleep-cancel-race` | 内/外屏触控与边缘拖拽、音量/电源键（含外屏合盖短按）、`<1 W` 真实深睡、PMRD 取消睡眠竞态修复（`0053`） | `zizhan-sleep.py`, `outer-touch.py`, `power-inject.py`, `volume-inject.py`, `hall-state.py` |
| **蓝牙、音频与传感器** | `0008-zizhan-amp`, `0023-zizhan-bt-uart`, `0025-zizhan-bt-identity`, `0038-zizhan-sensors-device`, `0041-zizhan-audio-hal-bindfs` | CS35L41 功放与 Audio HAL bindfs、QCA6490 蓝牙 `/dev/cu.bluetooth` UART 桥、SLPI 7 传感器节点 | `cs35l41-*.py`, `bt-virt-open.py`, `bt-hci-shim.py`, `slpi-sensors.py` |
| **第三方应用注入与安全策略** | `0031-zizhan-inject-extra`, `0040-zizhan-minisandbox-extension-issue`, `0047-zizhan-app-inject-and-cam-sysctl`, `0055-zizhan-3p-container-ipc-guard-policy` | 系统/第三方容器精准 dylib 注入、沙盒扩展签发、相机 sysctl（`DU-628` 消除 `sysctl_zizhan_cam_frame`/`cam_ctrl` 返回 `EAGAIN` 诱发 XNU `userland_sysctl()` 无限内核自旋并导致 `Sleep/Wake hang`）与第三方容器原生 3P `PINNED_SOFT` IPC 策略（根治微信等 70 s `kGUARD_EXC_MOD_REFS` 强杀） | `zizhan-inject18.py`, `photos-proc-match.py`, `zizhan-keychain18.py`, `sysctl-no-eagain.py`（回退开关 `zizhan_3p_ipc_policy=0`） |
| **调试、崩溃诊断与 ramoops** | `0005-pong-thread-diagnostics`, `0024-zizhan-crash-capture-bt`, `0026-zizhan-bt-syscall-trace`, `0027-zizhan-bt-stack-sample`, `0028-zizhan-cpu-exit`, `0029-zizhan-crash-name`, `0032-zizhan-bt-kctl-trace`, `0033-zizhan-bt-abort-trace`, `0034-zizhan-springboard-sample`, `0036-zizhan-sample-ipi`, `0043-zizhan-sample-proc`, `0049-zizhan-live-debug-bridge`, `0051-zizhan-ramoops-linebuf`, `0056-zizhan-ramoops-spam-throttle`, `0058-zizhan-pmrd-hang-forensics` | `:8089` 实时调试桥（`DU-628` 全面钳位 `EAGAIN -> EBUSY` 防 `userland_sysctl()` 自旋）、线程/崩溃栈采样、ramoops 行缓冲与高频日志节流、以及 `IOPMrootDomain` 35 s 看门狗零正常开销精准遥测（`PMRD_HANG_RD`/`SVC`/`BLOCKED`/`SUSPEND` 与 `ZIZHAN_PMRD_SLOW`，`DU-623`，已于 `v23` 实机一锤定音） | `zizhan-debugd.py`, `zizhan-klog-doctor.py`, `zizhan-crash-triage.py`, `sysctl-no-eagain.py`, `perf02b-boot-power.py`, `xnu-patch-format.py` |

---

## 二、核心平台驱动与算法模块（`drivers/`）

| 模块路径 | 核心职责与已修复关键问题 | 对应主机回归门禁 |
| --- | --- | --- |
| `drivers/ArmDTPlatform/ZizhanDailyProfile.h` + `ArmDTPlatform.cpp` | 开箱默认配置策略（`zizhan_daily=1`：`sleep=1`/`chg_ma=1500`/`slpi=4+sensors_all+als_autobright`/`bt_probe=4`/`audio_service+capture+prm=42` 原生静音/`cam_raw10=1`/`pong_vrr=1`/`zizhan_inject_apps=1`；保留单项 `=0` 与总开关 `zizhan_daily=0` 一键回退；严格维持 `ife0`/`gnss`/`modem`/`debugd`/`sleep_wake_s`/`attended` 默认关闭） | `tools/zizhan/tests/daily-profile-defaults.py` |
| `drivers/ArmDTPlatform/ZizhanSleep{,Plan}.h` + `drivers/PongPower/ZizhanStandbyRpmh.cpp` | `<1 W` 深睡编排、`ZizhanAutosleepGuard`（后台相机/VPU/音频忙转闲增加 `post_busy_s=4` 冷静窗）与 RPMh 两段式睡眠降频（`WILL_SLEEP` 先 `sleep-sync-boost` 恢复全速、`ArmDTPlatform::sleepKernel()` 再压入深睡低谷，`DU-616`） | `tools/zizhan/tests/zizhan-sleep.py` |
| `drivers/PongAdreno/ZizhanGpuDcvs.h` & `submit/ZizhanGpuWindows.h` & `ZizhanSharedEventPlan.h` | GPU 26 槽位并发管理（新增 `KindHeavy` 保障 `Photos`/`Maps` 固定分配 `slot 3 256 MiB` 根治 64 MiB 纹理 OOM）、睡眠延迟降频（根治深睡前低频卡死）、`IOSurfaceSharedEvent` 64-bit 单调与防回退状态机 | `zizhan-gpu-windows.py`, `zizhan-shared-event.py`, `check-display-host.py` |
| `drivers/PongMetal/NativeBridgeMetalFrontend.mm` | Turnip Vulkan-backed Metal 前端：补齐 `NBDevice -architecture`（`applegpu_g9p` `0x1000013/0x51`，`DU-395`）与 `-recommendedMaxWorkingSetSize`（`256 MiB` 安全预算上限，`DU-433`），根治 `MTLAssetUpgraderD` `nil` 断言与零工作集异常 | `tools/zizhan/tests/p0-upstream-gpu.py` |
| `drivers/PongPower/ZizhanSlpiSensors.h` | SLPI 7 传感器（加速度/陀螺/磁力/气压/光感/距感/霍尔）解析；修复 `milli_from_f32` `e==20` 过冲与自动亮度时钟回拨重锚（`DU-359`） | `tools/zizhan/tests/slpi-sensors.py`, `check-display-host.py` |
| `drivers/PongPower/ZizhanBatteryPolicy.h` | 电池电量计、`500..3000 mA` 安全限流与 TSENS 多温区滞回限频策略 | `zizhan-battery-policy.py`, `thermal-policy.py`, `tsens-probe.py` |
| `drivers/PongPower/ZizhanVpu*.h` | SM8475 IRIS2 `VPU-05` 1080p H.264/HEVC 零拷贝硬解管线（`VPU-ENC` 硬件定界停放且默认零影响） | `zizhan-vpu-plan.py`, `zizhan-vpu-decode.py`, `zizhan-vpu-service.py`, `zizhan-vt-pv.py` |
| `drivers/PongWifi/`（配共享 `Ath12kWifi`） | QCA6490 Wi-Fi 驱动、DHCP ACK 租约捕获、5 GHz BSSID 漫游单调代次防乱序（`DU-343`），以及 `PongWifiBatchPlan.h` RX/TX 环批处理与自适应 MSI 合并策略（`UAT-49`，`zizhan_wifi_batch=0/1` 一键回退，空闲/息屏/深睡零延迟退出合并以保 ASPM L1，`HOST_VERIFIED`） | `tools/zizhan/mac/check-wifi-host.py`, `tools/zizhan/tests/pongwifi-batch-plan.py` |

---

## 三、用户态兼容层与核心应用（`userland/`）

| 模块路径 | 核心职责与已修复关键问题 | 对应主机回归门禁 |
| --- | --- | --- |
| `userland/ui_compat18.c` + `userland/zizhan-keychain18.h` | 系统与三方 App 注入库：`installd` `stype=1` 免重签接纳、CoreBrightness/CoreMotion/CAMetalLayer XR 守卫、Keychain 非 plist 值剥离与 `kSecMatchLimitAll`/数值 `m_Limit>1` `CFArrayRef` 包装、`r_PersistentRef`/`v_PersistentRef` 往返及 `r_Attributes+r_PersistentRef` 组合返回、`kSecClassInternetPassword`（`srvr`/`ptcl`/`port`）、`kSecClassKey`（`atag`/`klbl`/`kcls`/`labl`）与 `kSecClassCertificate`/`kSecClassIdentity`（`issr`/`slnr`/`pkhh`/`subj` + 17 键过滤防畸形参数，`DU-453`/`DU-561`/`DU-572`）防碰撞、缺 `acct` 按 `svce` 通配查/改/删、`kSecAttrSynchronizable`/`kSecUseDataProtectionKeychain` 回退与 `kSecAttrAccessGroup` (`agrp`) 隔离 + 局部 `SecItemUpdate` 保留未改字段与原子改键（`DU-354`/`DU-373`/`DU-478`/`DU-497`）、AppGroup 沙盒回退与 `Library/Preferences` 自动建目录（`DU-463`）、AVAudioSession `CFString` 校验、外屏布局原子时钟保护 | `zizhan-keychain18.py`, `zizhan-cb-cm-guard18.py`, `zizhan-audio-session18.py`, `zizhan-inject18.py` |
| `userland/zizhan-photos-mtl-limits18.h` | 为 Turnip `NBDevice` 补齐 `_MTLDevice -limits` 1D/2D/3D/Cube 纹理上限、VisionKit 能力禁用 + 全局 **`-[MPSKernel initWithDevice:]` / `-[MPSKernel initWithCoder:device:]` / `-[MPSKernel copyWithZone:device:]` 拦截守卫**（根治 `Photos` 全屏放大 12 s `MPSKernel.mm:60 [MPSCNNPoolingMax initWithDevice:] Failed to get MPSDevice SIGABRT`，`DU-565`/`DU-571`，回退 `zizhan_mps_guard=0`），以及全注入进程全局生效的 `-architecture`（升级 `nil`/空/`"Unknown"` 为 `applegpu_g9p`，`DU-413`/`DU-491`）、`-recommendedMaxWorkingSetSize`（含 iOS `_MTLDevice` 缺失声明时 `class_addMethod` 注入 `256 MiB`，`DU-433`/`DU-566`）、`-maxBufferLength`（`>=256 MiB`）、`-hasUnifiedMemory`（`YES`）、`-maxThreadgroupMemoryLength`（`32 KiB`）与 `maxThreadsPerThreadgroup` 零除安全兜底（`DU-511`/`DU-571`）运行时兜底 | `tools/zizhan/tests/photos-proc-match.py` |
| `userland/zizhan-stock-camera18.h` + `userland/zizhan-sw-avmux18.h` | 原版 `Camera.app` 拍照与零 VPU 双轨 MJPEG+LPCM `.mov` 录像入库；支持 `NSTemporaryDirectory()` 沙盒路径、四向 `tkhd` 旋转矩阵、`<512 MiB` 磁盘保护、切镜自动停录（`DU-341`）、内存告警停录（`DU-358`）、60 s 段尾音频夹紧/失败回滚（`DU-432`）与真实轨尾漂移 `zavmux_end_drift_ms()`（`<=2 ms`, `DU-475`） | `stock-camera18.py`, `sw-avmux18.py`, `avcapture18.py` |
| `userland/zizhan-cam-metal-isp.h` | Adreno 730 两段式 Metal Compute SoftISP v2（5×5 Malvar-He-Cutler 去马赛克 + 传感器光心坐标系 LSC + 零尺寸/步幅越界保护 `DU-435` + CCM + YCbCr 3×3 色度降噪 + ISO 门控锐化），极端增益防 32-bit 溢出（`DU-377`） | `cam-metal-isp.py`, `zizhan-cam-color.py`, `zizhan-isp-ab-compare.py` |
| `userland/zizhan-ipa-install18.h` + `userland/installer/ZizhanInstaller.m` + `tools/zizhan/mac/zizhan-ipa-compat.py` | 流式 4 KiB Ad-hoc 重签（保留 XML+DER 双 Entitlements）、嵌套 `.framework`/`.appex` 宏清洗与 `cd_ident` 对齐（`DU-338`/`DU-355`）、`sdk 27.1` 自动注入 `/usr/lib/swift` `LC_RPATH`（`UAT-54`，`HOST_VERIFIED`）、Flutter Skia 存活检测与可选 `FLTEnableImpeller=false` 重打包（`UAT-55`，`HOST_VERIFIED`）、解包前 ZIP64 EOCD 与 `2.5x+128 MiB` 磁盘余量预检/`Watch/` 清理/畸形归档与 Mach-O 模糊防护（`UAT-58`，`HOST_VERIFIED`）、覆盖升级保数据与 `:8088` 流式上传并发互斥锁 | `ipa-install18.py`, `zctl-health.py`, `tools/zizhan/tests/zizhan-ipa-compat.py` |
| `userland/settings_compat18.c` + `userland/zizhan-debugd18.h` | Settings 电池健康/辅助树空指针与类查询守卫（`DU-398`）；`:8089` 实时调试桥客户端套接字 `SO_NOSIGPIPE` 防突发断链崩溃（`DU-399`）、`/api/screenshot` `stride=` 别名回退（`DU-451`）、`/api/open` 自动规范化 `url:<scheme>://` 前缀（`DU-474`）与控制字符/CRLF 注入拦截（`DU-500`） | `zizhan-debugd.py`, `battery-ui18.py` |
| `userland/bt_compat18.c` + `userland/zizhan-bt-virt-open18.h` | `BlueTool`/`bluetoothd` VIRT 串口桥接与 `MobileGestalt` 适配；`pthread_once` 线程安全初始化、`zizhan_bt_script` 数字范围校验、`g_bt_virt_lock` 并发锁与 `snprintf` 钳位（`DU-374`） | `bt-virt-open.py`, `bt-hci-shim.py` |
| `userland/wifi-service18.m` | `en0` DHCP 配置与 `SCDynamicStore` 路由/DNS 补偿；`state_key` 前缀守卫防 `NSRangeException`、`setup_session` 释放同步清 key 与 `IPv4` 字典类型校验（`DU-375`） | `check-wifi-host.py` |
| `userland/PongAudioPlugIn.c` + `userland/ZizhanAudioPlugIn.c` + `userland/ZizhanAudioWakeSync.h` | AudioServerPlugIn 48 kHz 路由、静音门控与深睡时钟重同步；补齐 `gHost`/`DoIOOperation` 入口空指针守卫（`DU-363`）与 `ticks_per_frame <= 0` 非法步长防 UB 守卫（`DU-439`） | `zizhan-audio-plugin.py`, `cs35l41-ring.py`, `cs35l41-service-gate.py` |
| `userland/touch.c` + `userland/zizhan-hid-gyro-mag.h` + `userland/zizhan-cllocation18.h` | 内/外屏触控桥、默认开启 `zizhan_hid_gyro_mag=1`（40 Hz 陀螺仪进 `CoreMotion`，`DU-150`）与严格 opt-in `=2`/`zizhan_compass_type=2`（`IOHIDEventCreateCompassEventWithType(2,1)`，`DU-531`）、GNSS 航向 `[0,360)` 归一与越界钳位（`DU-539`/`DU-728`），以及纯内存离线位置缓存、TTL 过期校验、NaN/Inf 拒收与室内无星超时快速回退（`UAT-53`，`HOST_VERIFIED`） | `outer-touch.py`, `hid-gyro-mag.py`, `cllocation18.py` |
| `tools/zizhan/mac/{usb-attach,lan-rescue,wait-android,boot.sh,os-trial-edit,daily-use-regression,run-soak60,run-wave-*,zctl,zizhan-klog-doctor,zizhan-crash-triage}.*` | 运维自救闭环：`--require-usb-adb` / `USB_HOST_LINK_DOWN` 防盲踢（`DU-536`）、`preflight-host --check-wired-adb --auto-uptime` 门控、`os-trial-edit` 双根卷硬拦截保护 `/data/hackios/root.img`（`DU-757`）、`daily-use-regression` 兼容零参数默认化镜像与 `wave-defaulton-main-v25`（`DU-755`）、全波次脚本（含 `run-soak60.py`）动态 DHCP 重发现与默认 `repeat_after_ms=14000` 自唤醒（`DU-744`/`DU-759`）、`klog-doctor` & `zctl verify-wave` 自动输出 `defaulton_profile_audit` 10/10 审计（`DU-748`/`DU-754`）与 `crash-triage` `AudioDaemonSilent`/`DefaultOnRegression` 规则（`DU-758`） | `usb-attach.py`, `lan-rescue.py`, `wait-android.py`, `daily-use-regression.py`, `run-soak60.py`, `run-wave-*.py`, `zctl-health.py`, `os-trial-idempotency.py`, `zizhan-klog-doctor.py`, `zizhan-crash-triage.py` |

---

## 四、统一宿主机验证入口

```bash
# 1. 全量日用回归（含 60 目标 -Wshorten-64-to-32 静态审计、ASan/UBSan、基础设施 5 套件）
python3 tools/zizhan/mac/check-daily-use-host.py

# 2. 显示 / VRR / 外屏 / GPU DCVS / 传感器回归
python3 tools/zizhan/mac/check-display-host.py --cc clang

# 3. Wi-Fi / DHCP / 漫游回归（需指向共享 Ath12kWifi 驱动）
python3 tools/zizhan/mac/check-wifi-host.py --shared ../sheng/drivers/Ath12kWifi --cc clang

# 4. 仓库隐私与断链卫生审计
python3 tools/zizhan/tests/repo-hygiene.py
```
