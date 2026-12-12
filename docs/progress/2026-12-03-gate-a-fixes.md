# 2026-12-03 日用收敛候选：Gate A 修复

分支 `wip/2026-12-03-daily-polish-candidate`，基于 `main` `c52aa60` 合入修补包 A（`2b77253`）和修补包 B（`227c3f4`）。
本页记录 Gate A 复核提出的 7 项修复（2 项 P1、5 项 P2），状态为 **`HOST_VERIFIED`**。
本轮没有设备轮次，没有写手机根卷，也没有编译 XNU；设备验收沿用修补包 A/B 的在场清单（[待人工清单](HUMAN_CHECKLIST.md)）。

## 修复内容

| 编号 | 位置 | 修复 | 回退 / 开关 |
| --- | --- | --- | --- |
| P1-A2 | `userland/zizhan-inject18.h`、`userland/init.c`、`userland/ui_compat18.c`、`userland/zizhan-audio-session18.h` | PID 1 把注入列表交给 `kern.exec_inject` 之前先过滤，读取启动参数的方式和库里的 `boot_option()` 一致：先读 `kern.zizhan_bootargs`（补丁 0035，含 /chosen），读不到再读 `kern.bootargs`。启动参数 `zizhan_webkit_gpu_inject=0` 时，从列表中去掉 `com.apple.WebKit.GPU`（只去这一项，其余顺序不变）；过滤出错就退回内置列表。库在 GPU 进程里也会检查同一个开关，作为兜底。钩子改为按 `zizhan_audio_hook_plan()` 计划安装：`zizhan_longform_route=1` 时不安装路由共享的 getter/setter（GPU 进程里不装任何 AVAudioSession 钩子），`zizhan_voicechat_native=1` 时不安装 VoiceChat 映射的四个钩子；两个开关都打开时，App 进程里只保留修补包 A 之前的 `setMode:error:` / `overrideOutputAudioPort:error:` 两个钩子。开关的作用是让对应的 `method_setImplementation` 不发生，而不是装上透传钩子。 | `zizhan_webkit_gpu_inject=0`、`zizhan_longform_route=1`、`zizhan_voicechat_native=1` |
| P2-A-GCC | `drivers/PongAdreno/submit/NativeAdrenoPublish.cpp` | `static_assert` 两边都是匿名枚举常量，改为先 `static_cast<unsigned>` 再比较，消除 GCC 的 `-Werror=enum-compare`。`zizhan-gpu-windows.py` 抽出这条断言，连同真实的 `NativeAdrenoMaxClients` 声明一起，用 `-Wenum-compare -Werror` 单独编译（CI 中用 GCC）。 | 无行为变化 |
| P2-A-Jetsam | `userland/zizhan_jetsam18.py`、`userland/build-ipados18.py` | 新增 `angel_labels(root)`。全新构建的 `jobs()` 和刷新路径 `refresh_jobs()` → `sync_refreshed_launchdaemons(angel_labels=…)` 都从它取 launch angel 集合，刷新后的 Jetsam 策略与全新构建逐字节一致；测试覆盖了原厂 Angel 段里没有的 ClockAngel。 | 无 |
| P2-A-VoiceChat | `userland/ui_compat18.c`、`userland/zizhan-audio-session18.h` | `gVoiceChatModeActive`、`gAudioSessionVoiceHooks` 改为 `_Atomic`。改用 `atomic_exchange` 记录本进程的听筒状态；只有本进程进入或离开 VoiceChat 时才写内核的 `ZIZHAN_RECEIVER_MODE`（`zizhan_audio_receiver_transition`），其他 App 设置 Default 不会把正在通话的听筒切回扬声器。端口 Override 只在本进程处于 VoiceChat 且 setter 成功时才写。原生 setter 失败时，用 CAS 撤回本次调用造成的状态和内核路由（`zizhan_audio_receiver_rollback`）；如果期间别的线程已经设置了新模式，以新模式为准。 | `zizhan_voicechat_native=1` |
| P1-B2 | `drivers/PongWifi/PongWifiNotify.h`、`drivers/PongWifi/PongWifiNet.cpp` | 入网通知默认按 F-02 的顺序发出：先身份/RSN，`KEV_DL_LINK_ON` 最后。启动参数 `zizhan_wifi_notify_legacy=1`（接口启动时读取一次）恢复修补包 B 之前的顺序（`LINK_ON` 先发），日志会注明当前用的是哪种顺序。`wifi-notifications.c` 双向验证：两种顺序发出的事件集合相同，只有 `LINK_ON` 的位置不同；入网失败时两种顺序都不会发 `LINK_ON`。 | `zizhan_wifi_notify_legacy=1` |
| P2-B-White | `userland/zizhan-cam-proto.h` | 白点 `span` 改为只减 `black_level`，与像素路径减去的黑电平一致（`noise_cor` 只在白平衡之后压低亮度噪声，不平移信号）。单测验证：1x 与 15x 模拟增益下数字增益相同，且落在 `peak - 64` 的期望区间内。 | 无 |
| P2-B-Clip | `drivers/ArmDTPlatform/ZizhanOuterTouchPlan.h` | 新增 `viewport_rows_from(dst_y0, vp_y0, vp_h)`。两个 blit 都按“起点 + 视口高度”裁剪到视口下沿；起点在视口外时什么都不写。用 `static_assert` 保证两个视口都在面板内。`outer-geometry.cpp` 对多个起点逐行检查哨兵像素。 | 无 |

本轮复核时补的两处：

- `tools/zizhan/tests/wifi-notifications.c` 里还有一处调用沿用旧的三参数签名，已改为四参数。不改的话，Wi-Fi host 回归会编译失败。
- `init.c` 原来只读 `kern.bootargs`，写在 /chosen 的 `zizhan_webkit_gpu_inject=0` 不会生效，已改为与 `boot_option()` 相同的读取顺序。

所有新增和修改的 C/C++ 单句 `if` 都带花括号。

## 主机验证（2026-12-03）

- 本机（Linux，没有编译器）：`check-daily-use-host.py` 列表里的纯 Python 项在 `ZIZHAN_HOST_NO_CC=1` 下全部通过，需要编译器的项全部放到 Mac 上跑。
- Mac 独立临时目录（结束后已删除，没有碰 Mac 工作区，也没有碰手机 USB）：
  - `xcrun --sdk iphoneos clang` 按 `compile_ui` / `compile_init` 的原样参数（`-Wall -Wextra -Werror`）编译 `libpong-ui18.dylib` 和 `init`，均通过；`init` 内含 `zizhan_webkit_gpu_inject=0`。
  - 单项回归（clang ASan/UBSan）：`zizhan-inject18`、`zizhan-audio-session18`、`zizhan-gpu-windows`、`zizhan-jetsam-render`、`zizhan-cam-color`、`outer-geometry` 均 PASS。
  - `check-wifi-host.py --cc clang --shared <Ath12kWifi@f6bf561>`（含 `wifi-notifications`、`wifi-dhcp-ack`）PASS；`check-display-host.py --cc clang` PASS；`check-daily-use-host.py` PASS。
- GCC（`-Werror=enum-compare` / `-Werror=misleading-indentation`）：本机和 Mac 都没有真正的 GCC，由 GitHub ubuntu CI 验证，结果见台账。

## 待在场

沿用修补包 A/B 的在场项。新增的三个回退开关（`zizhan_webkit_gpu_inject=0`、`zizhan_wifi_notify_legacy=1`，以及按计划不装钩子的 `zizhan_longform_route=1` / `zizhan_voicechat_native=1`）只在 A/B 对照时使用，默认都不需要设置。
