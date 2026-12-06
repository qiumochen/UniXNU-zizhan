# 2026-12-06：唤醒解锁 backboardd/CoreMotion 崩溃守卫与 Wi-Fi lost-discover 修复

源码：`4257f3aa7872a660112bebe2cb66b74b5c32fa2b`（分支 `wip/2026-12-06-fix-cb-cm-wifi`，基于 `505b5f2`）。

## 1. 在场复现与根因定位（`next-daily-polish-attended-1203`）

2026-12-06 在场首轮启动 `next-daily-polish-attended-1203`（`1b85d3401b9f…`）出现「自动锁屏熄屏 65 s → 电源键唤醒解锁后画面冻住约 8 s → SpringBoard 转圈重启恢复」现象，结合 klog（`1,855,714 B`，`64d4ce04c15d…`）与本地 `22H374` `dyld_shared_cache` 符号化/反汇编定位出三项问题：

1. **导火索：`CoreBrightness` `CBSliderCommitTelemetry` 炸掉 `backboardd`（`SIGABRT`）**
   - `-[CBSliderCommitTelemetry fillEntry:withTimestamp:slider:apce:andTrackedState:]` (`+344`) 调用 `[_displayContainer copyPropertyForKey:@"DisplayBrightness"]` 后未检查返回类型即调用 `-objectForKey:@"NitsPhysical"`（以及 `"RLuxStats"`）。
   - 在无原厂校准 Nits 表环境下，`"DisplayBrightness"` 返回标量 `__NSCFNumber`，触发未捕获 `NSInvalidArgumentException`，直接导致 `backboardd` `SIGABRT`，RunningBoard 随之强杀 `SpringBoard` 重拉。
2. **8 s 冻屏真凶：`CoreMotion` `CLOrientationNotifier::sendConfiguration()` 空指针解引用（`SIGSEGV` `far=0x0`）**
   - `CoreMotion`（`22H374` UUID `A4C6965C-DAF7-3C11-9FCE-E9C2DBA2C93B`）中 `CLOrientationNotifier::sendConfiguration()`（`__TEXT + 0x2b58c0`）在 `+0xe8` 处 `ldr x0, [x19, #0x180]; ldr x8, [x0]` 未判空直接解引用 `{0x20, 0x8a}` orientation HID 接口指针。
   - `backboardd` 重启后，`userland/touch.c` 的 `make_service` 在 2.0 s 超时后拆毁重建 `"Zizhan device orientation"`，窗口期内 `SpringBoard` / `backboardd` / `locationd` 连续命中空指针 `SIGSEGV`，触发 `launchd` 对 `backboardd` 的 8 s 重启节流。
3. **F-02 Wi-Fi `lost-discover` 实锤**
   - klog 明确输出 `wifi-net: dhcp link#1 lost-discover first-out 1 out 8 (discover 7 request 1) in offer 2 nak 0 ack-after 23968 ms`：一方面 WPA2 M4 完成后立刻发 `KEV_DL_LINK_ON` 早于固件/AP 加密通路完全生效（连 12-03 轮次也丢了第 1 个 DISCOVER），另一方面首个 DHCP ACK 到达前锁屏熄屏立即开启 `802.11 power save on` 导致 OFFER 丢包直到唤醒关闭省电。

## 2. 修复内容

- **`userland/zizhan-cb-cm-guard18.h` & `userland/ui_compat18.c`**：
  - 在 `backboardd` 中对 `CBSliderCommitTelemetry` 的 `addOrUpdateEntryWithTimestamp:slider:apce:andTrackedState:` 与 `fillEntry:withTimestamp:slider:apce:andTrackedState:` 增加非 `NSDictionary` 属性跳过守卫（保留原生亮度调节逻辑，释放复制对象防泄漏；回退开关 `zizhan_cb_telemetry_guard=0`）。
  - 校验 `22H374` `CoreMotion` exact UUID 与入口 4 指令 + `+0xe8` 空解引用点双指纹，以入口 RX trampoline 在 `[notifier + 0x180] == NULL` 时安全返回（覆盖 `backboardd` / `SpringBoard`；回退开关 `zizhan_coremotion_guard=0`）。
- **`userland/touch.c`**：
  - `make_service` 的 `opened` 等待窗口由 `2.0 s`（20×100 ms）放宽至 `5.0 s`（`ZIZHAN_TOUCH_OPEN_TENTHS = 50`），降低 `backboardd` 重建期误删重建频率。
- **`drivers/PongWifi/{PongWifiNotify.h,PongWifiLease.h,PongWifiMsi.h,PongWifiNet.cpp,PongWifiPlatform.cpp}`**：
  - 在独立通知线程发 `PONG_WIFI_STEP_LINK_ON` 前，对 WPA2 加密关联加入默认 `250 ms`（`zizhan_wifi_linkon_delay_ms=<N>`，上限 `2000 ms`，`=0` 或 `zizhan_wifi_notify_legacy=1` 关闭）的冷静窗，并用 `gAssocGen` 世代号保证中途断开/重连自动取消过时 `LINK_ON`。
  - 在链路刚上线且尚未收到首个 DHCP ACK 的 `15 s` 有界窗口内（`pong_wifi_dhcp_ps_inhibit`），非深睡态抑制 802.11 PS（`pong_wifi_want_ps_dhcp`），深睡 `system_asleep=1` 仍优先开启省电不影响 `<1 W` 深睡功耗。

## 3. 验证证据

- **主机回归（`HOST_VERIFIED`）**：
  - `python3 tools/zizhan/tests/zizhan-cb-cm-guard18.py`（ASan/UBSan + 静态接线）：`PASS`
  - `wifi-notifications.c`、`wifi-dhcp-ack.c`、`wifi-msi-sleep.c`（macOS clang ASan/UBSan `-Werror=misleading-indentation`）：`PASS`
  - `python3 tools/zizhan/mac/check-display-host.py --cc clang` & `python3 tools/zizhan/mac/check-daily-use-host.py`：全套 `PASS`
- **双配置内核与用户态编译（`JOBS=4` 串行，共享树 APFS 快照还原）**：
  - `libpong-ui18.dylib`（iOS 18 SDK `-Wall -Wextra -Werror`）：`ebf2d0eab05982e3d1cec5037885655d635cdb8f399090256b36b0ad3c1535eb`
  - CI 内核 `pong_ipados18_ci_defconfig`：`18,006,136 B`，SHA-256 `88e5843f57b8cfa4a5f468cdf1f581877849e2a8cb2c6d294ba3c1b84333d881`
  - GPU 内核 `zizhan_ipados18_gpu_defconfig`：`45,430,448 B`，SHA-256 `fb49e105540cceb0a5b570586ec4c5ee473fab2e6f85061452a208c2ad9a0880`
- **OS 窗口增量刷写与整盘回读**：
  - `os-trial-edit.py fix-cb-cm-wifi-v38-64g --from daily-polish-v37-64g --activate`：仅替换 `/pong/libpong-ui18.dylib`（其余 `init` / `ZizhanAudio` / `ZizhanCompatSuite` / `vt-bench18` 校验零改动），OS 镜像 `ce4bd28056d7 -> 73b84590f967`（5/102 块），`app-preflight.py` 整盘回读 `PASS`；`root.img` 与 10-28 备份未动。
- **全静音真机实测 `fix-cb-cm-wifi-1206`（`DEVICE_VERIFIED` `PASS`）**：
  - 镜像：`out/fix-cb-cm-wifi-1206/pong-xnu-initial.img`（`102,572,032 B`，SHA-256 `ea7543240a08…`，`args=964 B`，全静音 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`pong_autoreset=240`），运行 `248 s` 自动返 Android（`WAIT_ANDROID: PASS`，`30.7 °C`）。
  - klog（`1,096,403 B`，SHA-256 `aaec649a043b…`）：
    - `ZIZHAN_CB_TELEMETRY: installed guard on CBSliderCommitTelemetry (ivar_off=32 add=1 fill=1)`
    - `Pong UI18: 22H374 CoreMotion sendConfiguration null-device guard selected`（`SpringBoard` 与 `backboardd` 双进程命中安装）
    - `wifi-net: association notifications delivered result 0 (link-on last, delay 250 ms)`
    - **`wifi-net: dhcp link#1 direct first-out 1 out 2 (discover 1 request 1) in offer 1 nak 0 ack-after 2667 ms`**（首包即过，0 丢包，从 `lost-discover` 转为 `direct`；拿到 ACK 后正常恢复 `802.11 power save on`）
    - GPU BO 池 `1024 MiB`（`result=0`，`fell back +0`）、`5 banks / 9983 MiB`、`SpringBoard 6 s`、VPU `vt-bench18` `PASS`（`zc_frames=170`，`quarantine=0`）、深睡 `165,596 ms`（`cpu_off_fail=0`）、`zizhan-klog-doctor.py --strict` **`8/8` 红线 = `0`**、`zizhan-crash-triage.py` **`0` 崩溃**。
- **在场复测镜像（仅离线打包，未引导）**：
  - `out/next-fix-cb-cm-wifi-attended-1206/pong-xnu-initial.img`（`102,572,032 B`，SHA-256 `d54413b4ebbf…`，`args=984 B`，`pong_autoreset=1800`）。

## 4. 二轮在场复测定位与收口：锁屏/唤醒竞态、静态 `locationd` 空解引用与 `AegirPoster` XR 降级（`fix-sleep-race-v4-1206` `GO FOR ATTENDED`）

在场复测 `next-fix-cb-cm-wifi-attended-1206` 确认前轮 `CoreBrightness` / `CoreMotion` 守卫已生效且无 `backboardd` 崩溃，但在「自动熄屏后 4–12 s 窗口内按电源键唤醒解锁」时再次出现画面冻死，并在 `35 s` 后触发内核 panic。同时合入 P0/P1 预检门禁分支 `wip/2026-12-06-infra-preflight-gate`（`1427330`）后，真机统一门禁捕获到全部三项阻塞项并逐一收口：

1. **锁屏/唤醒睡眠取消竞态（`Sleep/Wake hang detected @IOPMrootDomain.cpp:12939`）**：
   - **根因**：熄屏 `4 s` 后 `ZizhanSleep` 调用 `zizhan_pmrd_request_sleep()` 进入 `IOPMrootDomain` Phase 1（`kIOMessageSystemWillSleep`），并等待 `locationd` PM 通知超时（约 `8–10 s`）。若用户在此窗口内按电源键点亮并解锁，`backboardd` 亮屏但无人取消 `IOPMrootDomain` 待执行的 `ON_STATE -> SLEEP_STATE` 转换；一旦 `locationd` 超时，`IOPMrootDomain` 仍在亮屏前台状态下调用 `tasks_system_suspend(true)` 冻结全部用户态直至 `WATCHDOG_SLEEP_TIMEOUT (35 s)` panic。
   - **修复**：
     - `patches/xnu-ipados18/0053-zizhan-sleep-cancel-race.patch`：`bsd/dev/pong_buttons.c` 暴露原子电源键计数 `pong_buttons_power_seq()`；`iokit/Kernel/IOPMrootDomain.cpp` 新增 `zizhan_pmrd_set_sleep_cancel_hook()`，在 `askChangeDownDone()` 进入 `SLEEP_STATE` 前置 `*cancel = true`（打印 `PMRD: platform sleep cancelled before SLEEP_STATE`），在 `tasks_system_suspend(true)` 之前安全回退至 `ON_STATE`。
     - `drivers/ArmDTPlatform/{ZizhanDisplayPowerService.h,ZizhanSleepPlan.h,ZizhanSleep.h}`：亮屏 `target=on` 即刻回调 `zizhan_sleep_on_display_wake()` 幂等恢复 RPMh/CPU/GPU/Wi-Fi/MPSS 子系统并触发取消钩子（回退开关 `zizhan_sleep_cancel_guard=0`）；新增默认关闭的内核确定性竞态自测 `zizhan_sleep_race_test=<N>`。
2. **`locationd[48]` 启动 7.6–10.4 s 稳定 `SIGSEGV`（`far=0x0`）**：
   - **根因**：通过 `pong_crash_name=locationd` 捕获精确崩溃现场（`pc=0x1006e8c50`，ASLR `0x2da000` -> 未滑移 `0x10040ec50`）并反汇编 `22H374` `/usr/libexec/locationd`（UUID `140DD416-ACF5-3587-8D13-867B7AB4D70B`），证实 `locationd` 自身静态链接了一份独立的 `CLOrientationNotifier::sendConfiguration()`（`__TEXT + 0x40eb70`，空解引用点 `+0xdc`：`ldr x0, [x19, #0x180]; ldr x8, [x0]`），仅匹配 `CoreMotion.framework` UUID 无法覆盖。
   - **修复**：`0053` 为 `locationd` 放行 `/pong/libpong-ui18.dylib` 注入（回退 `zizhan_coremotion_guard=0`）；`userland/zizhan-cb-cm-guard18.h` 与 `userland/ui_compat18.c` 为 `CoreMotion.framework` 与 `/usr/libexec/locationd` 分别维护独立 UUID/双指纹校验与 trampoline，实现双份 `sendConfiguration()` 全覆盖。
3. **`AegirPoster` 天文锁屏壁纸扩展 `SIGABRT`（`CAMetalLayerInvalid` + `NUNICalliopeResourceManager pipelineState == nil`）**：
   - **根因**：`AegirPoster` 在 SDR 面板上请求 `MTLPixelFormatBGR10_XR_sRGB (555)`，首轮仅降级 `CAMetalLayer setPixelFormat:` 消除了 `CAMetalLayerInvalid`，但 `NUNICalliopeResourceManager` 的 8 条离屏管线均硬编码 `pixelFormat0 = 555`（Vulkan 无对应扩展色域格式）导致 `pipelineState == nil` 断言中止。
   - **修复**：`0053` 为 `AegirPoster` 放行注入（回退 `zizhan_cametal_xr_guard=0`）；`ui_compat18.c` 对 `CAMetalLayer`（含 `RGBA16Float`）及 `MTLRenderPipelineColorAttachmentDescriptorInternal` / `MTLTextureDescriptorInternal` / `MTLTileRenderPipelineColorAttachmentDescriptorInternal`（仅 `552..555 -> 80/81`，保留离屏 `RGBA16Float`）统一执行安全降级。
4. **主机门禁脚本修正**：
   - 修复 `tools/zizhan/mac/zizhan-klog-doctor.py` 中 `boot_starts` 误把 panic 栈内 `"Kernel version: Darwin Kernel Version ..."` 当作新启动边界而截断日志的 bug，并补齐单测 `test_panic_kernel_version_line_does_not_truncate_boot_slice`。

### 4.1 最终验证证据（`DEVICE_VERIFIED` `GO FOR ATTENDED`）

- **主机回归（`HOST_VERIFIED`）**：`zizhan-sleep.c`（ASan/UBSan）、`zizhan-cb-cm-guard18.py`（ASan/UBSan + 静态接线）、`check-display-host.py --cc clang`、`check-daily-use-host.py`、`check-infra-app-host.py`（5/5 套件含 `zizhan-klog-doctor.py` / `zizhan-crash-triage.py` / `zizhan-pre-attended-smoke.py`）全套 `PASS`。
- **双配置内核与用户态编译（`JOBS=4`，APFS 快照还原共享树）**：
  - `libpong-ui18.dylib`：`4effb4d8eafd118cac4b67069756868293f7a225b0957d9db2e7da9465900716`
  - CI 内核 `pong_ipados18_ci_defconfig`：`620424cf13b7deb15ce4893d03ad31c2de21abb6a02d5cd63479b01d74867f4d`
  - GPU 内核 `zizhan_ipados18_gpu_defconfig`：`cfd244e3c1a9e07b12bb6e1ecd363c3f1ce4a6c404db36be12a0718d05b6fab0`
- **OS 增量安装与整盘回读**：
  - `os-trial-edit.py fix-sleep-race-v41-64g --from fix-sleep-race-v40-64g --activate`：OS 镜像 `55456c4a035f -> 6e11bfb20a0f`（5/102 块），`app-preflight.py` 全盘回读 `PASS`；`root.img` 与 10-28 备份未动。
- **全静音真机竞态自测 + 统一门禁实测 `fix-sleep-race-v4-1206`（`DEVICE_VERIFIED` `GO FOR ATTENDED`）**：
  - 镜像：`out/fix-sleep-race-v3-1206/pong-xnu-initial.img`（`args=964 B`，全静音 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`zizhan_sleep_race_test=2 zizhan_sleep_wake_s=12`），运行 `186 s` 自动返 Android（`WAIT_ANDROID: PASS`，`32.8 °C`）。
  - klog（`1,393,758 B`，SHA-256 `96446d2e2d61…`）：
    - `ZIZHAN_SLEEP: ABORT_ON_DISPLAY_ON -> CANCEL_SLEEP -> PMRD: platform sleep cancelled before SLEEP_STATE -> ABORTED`（Round 1 `ZIZHAN_SLEEP_RACE: round=1/2 rc=0 aborted=1 disp_on=1 flips=229->275 entries=0->0 PASS`，结合 `v3` 同核实测已同时覆盖 `reason=wake-signal` 与 `reason=display-on disp=1` 两条取消路径，0 panic / 0 冻屏）。
    - 紧随取消后的 `<1 W` 深睡恢复：`ZIZHAN_SLEEP_RACE_DEEP: round=1/2` 与 `round=2/2` 均 `woke=1 disp_on=1 asleep_ms=12002 PASS`（`cpu_off_fail=0`）。
    - `ZIZHAN_CB_TELEMETRY` 与 `22H374 locationd sendConfiguration null-device guard` 命中安装（`v3` 亦记录 `SpringBoard` / `backboardd` / `locationd` 三进程跳过空指针），`locationd` 连续两轮 `0` 崩溃。
    - `zizhan-pre-attended-smoke.py --klog-only`：**`GO FOR ATTENDED`**，`klog-doctor --strict` **`0/12` 红线**，`crash-triage` **`0` 崩溃**；Wi-Fi DHCP `ack-after 2362 ms`（本轮有 1 次 `lost-discover` 告警，前轮 `v2`/`verify`/`smoke` 为 `direct`）。注：`v4` 180 s 窗口内 `PosterBoard` 未再次拉起 `AegirPoster`，其扩展 Metal 描述符降级为 `HOST_VERIFIED` 并已写入 `fix-sleep-race-v41-64g`。
- **最新在场验收镜像（仅离线打包，未引导）**：
  - `out/next-fix-sleep-race-attended-1206/pong-xnu-initial.img`（`102,572,032 B`，SHA-256 `c374e95fb7c1…`，`args=943 B`，`pong_autoreset=1800`，搭载最新 GPU 核 `ca5e684fe04e…` 及可用 `zizhan_debugd=1`）。
  - 其余纯物理与主观体感项（听筒/双扬实声、马达触感、物理霍尔合盖手感、三摄主观成像与二维码扫码、M3 RAM 预演）已收拢为精简版 5–10 分钟人工清单，维持 `PENDING_ATTENDED`。

## 5. 全静音局域网 `zizhan_debugd` 实机自动化闭环（`unattended-full-soak-v2..v8-1206`）

在用户放行 macOS Local Network 权限后，打通并完成了真机局域网全静音自动化闭环，消除了原清单中绝大多数可自动化重复操作，同时顺手根治了两个长期潜伏的基建问题：

1. **修复 `zizhan_debugd` 历史内核鉴权缺陷（`patches/xnu-ipados18/0053-zizhan-sleep-cancel-race.patch`）**：
   - **根因**：iPadOS `22H374` 的 `/usr/libexec/backboardd` 以 `UserName=mobile`（`uid=501`）运行，而 `0049` 的 `zizhan_dbg_root_authorized()` 仅放行 `kauth_cred_issuser()`（`uid=0`），导致 `backboardd` 调用 `sysctlbyname("kern.zizhan_dbg_token")` 恒返 `EPERM`，自 2026-11-28 以来始终输出 `ZIZHAN_DEBUGD: SKIP missing /chosen/zizhan-dbg-token`。
   - **修复**：在 `0053` 中抽出 `zizhan_dbg_is_rootfs_platform_binary()`（严格校验 `csproc_get_platform_binary` + `MNT_ROOTFS` + 精确 `vn_getpath`）并向 `/usr/libexec/backboardd` 放行令牌读取（保持 `0049` 补丁原样不动）。重编双配置内核：CI `1a904c7676a6…`，GPU `ca5e684fe04e…`；实机首次输出 `ZIZHAN_DEBUGD: READY 0.0.0.0:8089 auth=bearer-token user_present=0`。
2. **修复 `userland/ui_compat18.c` `open_url_on_main` 同步 XPC 自死锁**：
   - **根因**：`LSApplicationWorkspace openSensitiveURL:withOptions:` 经 `lsd -> FrontBoard` 回调 SpringBoard 主线程，在 SpringBoard 主队列同步调用必然导致 `~10 s × 3` 阻塞自死锁并返回 `ok=0`（这也是历史上 `pong_open` 始终返回 `false` 的根因）。
   - **修复**：`bundle:` 优先主队列直接调用 `launchApplicationWithIdentifier:suspended:`；URL 路径复制参数后异步派发到全局队列 `open_url_bg()` 执行 `LSApplicationWorkspace`，失败时回退主队列 `applicationOpenURL:` / 异步 `openURL:options:completionHandler:`。同时修复 `tools/zizhan/mac/os-trial-edit.py` 在独立 worktree 下 `--ui` 误用固定主仓路径编译的问题，经 `os-trial-edit.py soak-auto-v44-64g --ui --activate` 增量刷新 `libpong-ui18.dylib`（`b990733f61be…`，OS `926d811342be…`，整盘回读 `PASS`）。
3. **升级 `ZizhanCompatSuite` v2.2（`zizhancompat://` 自动化 URL）与 `zizhan-pre-attended-smoke.py` `--full-soak`**：
   - `userland/installer/{ZizhanCompatSuite.m,build-apps.sh}` 新增 `zizhancompat://audio/{earpiece,speaker}` 与 `zizhancompat://camera/{sweep,lens,stop}` 入口并记录 ASCII `ZIZHAN_COMPAT_AUTO:` 证据行；已在 `v2` 轮次经 `ZizhanInstaller` 永久升级装入机内 Data 卷（`INSTALL ... bundle=com.zizhan.compatsuite page_bytes=16384 ok=1`）。
   - `tools/zizhan/mac/zizhan-pre-attended-smoke.py` 修正 `/api/open` `target` 字段、补齐 `/api/fold` + PNG 非黑帧亮度检测 + 本地 `ffmpeg` 1080p H.264+AAC HTTP 压测服务 + 随机 MAC DHCP 轮换子网自动探测，并将全套测试接入 `tools/zizhan/tests/zizhan-pre-attended-smoke.py`（`check-infra-app-host.py` 5/5 套件、`check-daily-use-host.py`、`check-display-host.py` 全部 `PASS`）。
4. **真机全静音闭环证据汇总（全程 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`user_present=0`）**：
   - **`unattended-full-soak-v7-1206`（`1,596,162 B`，310 s，返 Android `35.3 °C`）**：**`20/20` 项交互与日志证据全部 `PASS`、`0` 崩溃**：
     - `silence_invariant` (`user_present=0`)、`sleep_wake_1`（真深睡 `12,002 ms` `auto-wake`）、`race_wake_1..3`（`3.35s / 3.60s / 3.85s` 3/3 轮 `pwr=1 zc` 推进 `nonblack=True luma=160.3 sb=0`、`CANCEL_SLEEP` + `ABORTED`）、`unlock_and_brightness`（10/10 轮控制中心亮度滑块，`hot_ui_sb_execs 0 -> 0`）；
     - `safari_video_soak` + `safari_klog_evidence`（30 s 1080p+AAC，`html_hits=1 mp4_hits=3 scrolls=6 black_shots=0/3`，`webkit_audio_hook=True startio_ok=True pool_fallback=False`，截屏已目视核验清晰渲染且锁屏 Now Playing 卡片可见）；
     - `compat_audio_soak` + `compat_audio_klog_evidence`（`ZIZHAN_COMPAT_AUTO: audio=earpiece/speaker ... aq_start=0 retried=0`，截屏清晰显示完整日志）；
     - `compat_camera_soak` + `compat_camera_klog_evidence`（`1x=960x720:27207 06x=960x720:125213 front=960x720:143730 pass=1` + `IMX766 DIAG class=rdi-overflow -> fallback to OV13B10`）；
     - `outer_fold_soak`（`540x1260` 清晰外屏时钟截屏 + 电源键亮灭 + 展开内屏 `unfold_inner_pwr=1`）；
     - 注：`v7` 仅因开机首次 DHCP 恰好撞上两轮 12 s 强制深睡触发 `ack-after=23251 ms` 单项门禁告警。
   - **`unattended-full-soak-v4/v5/v6/v8-1206` 交叉验真**：
     - `v4` / `v5` / `v6` 离线整盘 klog 门禁全部输出 **`GO FOR ATTENDED`**（**`0/12` 红线、`0` 崩溃**，Wi-Fi DHCP `2407–2735 ms`）；
     - `v8` 验证 **`0/12` 红线**、Wi-Fi DHCP **`direct` `2668 ms / lost-discover=0`**、以及 `race_wake_1..3` / 10 轮控制中心 / 听筒+双扬 / 三摄遍历 / 外屏合盖全部复现 `PASS`。
   - **如实记录的偶发问题（未遮掩）**：`v3`（`mobilesafari[331]`）与 `v8`（`mobilesafari[332]`）各出现 1 次 `MobileSafari` 冷启约 1.2 s 时的 `SIGSEGV`（紧随 `failed lookup: com.apple.SafariBookmarksSyncAgent` 之后；`v6`/`v7` 则零崩溃并完成 30 s 1080p 视听滚动）。人工验收若首次点开 Safari 闪退，再次点击即可正常进入，后续将用 `pong_crash_name=MobileSafari` 单独定位根因。
