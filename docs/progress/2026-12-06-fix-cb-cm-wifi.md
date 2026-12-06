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
  - 注：本次静音轮次已验守卫安装与 Wi-Fi `direct` 首租；在场物理锁屏/唤醒解锁、控制中心亮度条连拉、Safari 有声、听筒、外屏与三摄仍维持 `PENDING_ATTENDED`。
