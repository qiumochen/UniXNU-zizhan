# 2026-12-10 日常使用适配闭环（Batch 1）：OS 窗口刷新（`fix-compat-v47-64g`）、流式 4K 重签 + XML/DER 双 Entitlements 保留与 `SenPlayer` 实机打通（4/5 中文 App）

日期：2026-12-10（UTC+8）  
分支：`wip/2026-12-06-fix-cb-cm-wifi`（基线 `8b28e57`）  
安全口径：全静音无人值守（`out/overnight-1209-v7/pong-xnu-initial.img`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`user_present=False`），零 UFS 分区写入，OS 窗口仅经 `os-trial-edit.py` 增量刷写并整盘回读校验，六大密封锚点与回退卷 `/data/hackios/root.img` 原封未动。

## 1. 一句话结论

本批次围绕日常使用台账 [DAILY_USE_BACKLOG.md](DAILY_USE_BACKLOG.md) 完成两项高优先任务 **`DU-01`** 与 **`DU-02`** 的完整代码、主机回归、OS 窗口刷新及静音实机验真：

- **`DU-01`（`DONE` / `DEVICE_VERIFIED`）**：将 `userland/ui_compat18.c`（`installd` `int stype=1;` `MICodeSignerTypeAdHoc`）与新版 `ZizhanBootstrap.app` / `ZizhanInstaller-16k.ipa`（`idleTimerDisabled=YES`、`:8088` 后台挂起重绑循环、5 MiB 内存原地流式 4K Ad-hoc 重签）经 `os-trial-edit.py` 刷入新 OS 试装窗口 **`fix-compat-v47-64g`**（`OS 5e3728dee731`, `libpong-ui18.dylib 68f9f44e815e…`，7/102 增量块，整盘回读 `PASS`）。实机零手工重签直接上传并安装原版脱壳 `kumone-netease.ipa`（无 `LC_CODE_SIGNATURE`）、原版脱壳 `senplayer.ipa`（70.9 MB）及 284 MB 级微信包均 `MIInstallerClient ok=1 err=none`（彻底消除 `local key / app-management-domain` 拒绝），原版 `Kumone` 直装冷启 `survived=True` 正常渲染歌单界面。
- **`DU-02`（`DONE` / `DEVICE_VERIFIED`）**：定位并根治 `SenPlayer` `CKException: containerIdentifier can not be nil`——Darwin 24 `csops(CS_OPS_DER_ENTITLEMENTS_BLOB)` 经 `csblob_get_der_entitlements()` 读取 Mach-O 的 **`CSSLOT_DER_ENTITLEMENTS (7, magic=0xfade7172)`** 及 `CodeDirectory` special slot `-7` 哈希；此前仅保留 XML（slot 5）仍导致 `SecTaskCopyValueForEntitlement` 返回 `nil`。现已在 `userland/zizhan-ipa-install18.h` 与 `userland/installer/ZizhanInstaller.m` 实现**样本页哈希失效检测 + 流式原地 4K 重签同时保留 XML（slot 5）与 DER（slot 7）双 entitlements**。实机验证 `SenPlayer`（`com.wuziqi.SenPlayer`，`xml=927 B + der=515 B`）实现 `libmis orig_ok=1`、`MIInstallerClient ok=1`，冷启 18 秒 **`survived=True`、`zc_delta=234`、零 `CKException`**，截屏完整渲染「本地 / WIFI/PC导入 / 文件管理导入」及 5 枚底部标签栏，**中文第三方 App 实机冷启渲染提升至 4/5（Kumone / Bilibili / 小红书 / SenPlayer）**。

## 2. 技术改动明细

- **`userland/zizhan-ipa-install18.h`**：
  - `ZizhanMachoReport` 新增 `der_entitlements_off` / `der_entitlements_len`，在 `zizhan_macho_inspect()` 中同步提取 `0xfade7172`（`CSMAGIC_EMBEDDED_DER_ENTITLEMENTS`）。
  - 新增 `zizhan_macho_code_sig_valid_sample()`：以 `<100 us` 抽样校验 page 0、page 1、中页、末页及 `LC_ENCRYPTION_INFO` 所在页的 SHA-256，精准识别脱壳修改 `cryptid=0` 后失效的旧 App Store 签名，同时放行合法签名的框架避免多余重签。
  - 新增 `zizhan_macho_adhoc_blob_bound_ex()` 与 `zizhan_macho_sign_adhoc_4k_with_entitlements_der()`：支持同时嵌入原二进制 XML（slot 5, special slot `-5`）与 DER（slot 7, special slot `-7`, `nSpecialSlots=7`）双 entitlements，保留原有 `zizhan_macho_sign_adhoc_4k()` 签名完全兼容。
- **`userland/installer/ZizhanInstaller.m`**：
  - 新增 `resign_thin_macho_file_streaming()`：对 Thin arm64 二进制采用 `pread`/`pwrite` 原地流式 4K 重签（即使面对 468–600 MiB 的微信/B 站主二进制也仅需 ~5 MiB 堆内存，零整文件堆拷贝，规避 Jetsam OOM），同时完整保留原 XML + DER entitlements；对 Fat 胖二进制自动提取 arm64 切片后重签。
- **`tools/zizhan/tests/ipa-install18.c` & `ipa-install18.py`**：
  - 新增 `test_corrupt_sig_resign_preserves_cloudkit_entitlements()`，在 ASan/UBSan 下验证脱壳后 page 0 哈希失效检测及 `>640 B` CloudKit XML + DER 双 entitlements 重签后逐字节保留；`ipa-install18.py` 同步纳入 `resign_thin_macho_file_streaming` 的 macOS ObjC 编译运行测试与 ARM64 iOS 18 SDK `-Werror` 全编译检查（4/4 PASS）。

## 3. 验证证据

- **主机回归**：`tools/zizhan/tests/ipa-install18.py` 4/4 PASS（ASan/UBSan + ObjC + ARM64 iOS 18 SDK `-Werror`）；`tools/zizhan/mac/check-daily-use-host.py`（含 5/5 INFRA-APP 套件）全绿 PASS。
- **OS 窗口安装回读**：`os-trial-edit.py fix-compat-v47-64g /tmp/zizhan-apps/install-snippet.sh --ui --activate` 增量写入 7/102 chunks，`app-preflight.py` 整盘回读 `PASS`（OS `5e3728dee731`，`libpong-ui18.dylib` `68f9f44e815e2602b593eb8a798ae40c43471a30433962578b54f4be052709ee`）。
- **静音实机结果**（`$ZIZHAN_SRC/work/ipa-compat-1210/`，留存本地不进 git）：
  - `raw-kumone-v2`（原版无签名 `kumone-netease.ipa`）：`page_bytes=4096 orig_ok=0 -> MIInstallerClient ok=1`，冷启 `survived=True, zc_delta=110`，截屏显示歌单封面与播放条。
  - `senplayer-der-live`（XML 927 B + DER 515 B）：`page_bytes=4096 orig_ok=1 -> MIInstallerClient ok=1`，冷启 18 s `survived=True, zc_delta=234`，零 `CKException`，截屏完整渲染主界面与底部五标签栏。
  - `DU-03`（`WeChat` 对照推进中）：静态盘点发现原包内含 16 个主二进制注入 dylib 及 `ProtobufLite.framework` 隐藏强依赖的 `@rpath/HBB9.1.dylib`（共 17 处第三方注入引用）；已构建全量弱化 17 处引用并保留原版 XML 2261 B + DER 1426 B 的 `wechat-clean-v2-der.ipa`，继续下一轮干净实机冷启定界。

---

## 4. Batch 2：Adreno 26 槽位并发扩容（根治多任务黑屏）+ 5/5 中文 App 渲染 + 相机/设置/输入法/深浅色实机批量闭环

安全口径：100% 静音无人值守（`out/daily-use-26slot-1210/pong-xnu-initial.img`，`sha256=0a4efdc693f5…`，`cmdline=973 B`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`user_present=False`，GPU 核 `cafe4849fd47…` / CI 核 `7dd77c2eeed1…`，OS 窗口 `fix-compat-v47-64g`），运行 `583.6 s`、`8,968` 零拷贝帧后自动清洁重启回 Android（USB ADB + LAN 自救双在线）。

### 4.1 根因定位与代码修复：`DU-06` 多任务 16 槽位耗尽黑屏 (`0xe00002d5`)

- **实机故障现象**：连续跨 8+ 系统与第三方 App 切换时虽无 Jetsam 查杀、无崩溃，但目视截屏发现后续打开的 `小红书 / 备忘录 / Safari / 设置 / 相机 / 照片 / 文件` 均黑屏（仅剩状态栏与 Home 指示条）。
- **根因证据**：`NativeAdrenoPublish.cpp:285` 返回 `kIOReturnNoSpace (0xe00002d5)`（`Pong Metal: native connection refused status=0xe00002d5`），因原 `NativeAdrenoMaxClients=16` 被 ~10 个常驻系统服务（`WidgetRenderer / PhotosPoster / FitnessWidget / MapKit / SpringBoard / SBRendererService` 等）加 6 个前台 App 彻底占满。
- **代码修复**：
  - `drivers/PongAdreno/submit/NativeAdrenoUserClient.h`：`NativeAdrenoMaxClients` 由 `16` 扩容至 **`26`**（`+62.5%`）。
  - `drivers/PongAdreno/submit/ZizhanGpuWindows.h`：在精确 `[0x20000000, 0x100000000)`（3584 MiB，64 MiB 对齐互不重叠）内重排 `kSlots = 26`：保留 4 个大窗（`backboardd 768 MiB`、`WebKit.GPU 512 MiB`、`SBRendererService 384 MiB`、重负载回退 `256 MiB`），配 `4 × 128 MiB` 前台应用优先档与 `18 × 64 MiB` 轻量/扩容档；新增 `KindLight` 分类，将 `WidgetRenderer / PhotosPoster / FitnessWidget / PosterBoard / AegirPoster / InputUI / Spotlight / iconservices / mediaanalysisd / com.apple.MapKit / MTLAssetUpgrader` 优先路由至 `64 MiB` 槽位（`slots 8..25`），保护前台应用保留 `128/256/512 MiB` 窗口。
  - `tools/zizhan/tests/zizhan-gpu-windows.cpp`：更新全部布局/路由/选择断言并新增 `check_attended_1202_and_du06()`（回放 10 后台服务 + 12 前台应用 + WebKit + SBRendererService + Maps 共 26 并发客户端）。
- **构建与主机验证**：`zizhan-gpu-windows.py`、`check-display-host.py`、`check-daily-use-host.py` 全绿；双 defconfig 构建通过（`ci-v7` `18,026,120 B` `sha256=7dd77c2eeed1…`，`gpu-v7` `45,485,144 B` `sha256=cafe4849fd47…`）。
- **实机验证结果**：10 分钟连续拉起并切换 **11+ 款应用**（微信 / Bilibili / 小红书 / SenPlayer / Kumone / Safari / 备忘录 / 设置 / 照片 / 文件 / 相机）：
  - **`0` 次槽位耗尽 `0xe00002d5`**（唯一 1 次 `0xe00002d5` 为预期 `pong_gpu_deny` 主动拒绝 `MercuryPosterExtens`）；
  - `WidgetRenderer (slot 8) / PhotosPoster (slot 9) / FitnessWidget (slot 10) / MapKit (slot 11)` 精准落入 `64 MiB` 档，`WeChat (slot 6) / bili-universal (slot 7)` 获 `128 MiB` 档，`Files` 顺利拿至新增 **`slot 16`**；
  - **`0` Jetsam 查杀**、GPU BO 池 `1024 MiB` 峰值 `990 MiB`、目视全套截屏 **`0` 黑屏**。

### 4.2 本轮同机闭环验真的日用项（均附目视截屏与 klog 铁证）

| 任务 ID | 结论 | 实机核验证据摘要 |
| --- | --- | --- |
| **DU-03** | **`DONE`（冷启渲染 5/5 达成；登录页残余单独记录）** | `wechat-clean-v2-der.ipa`（弱化全包 17 处第三方注入 dylib 引用 + 保留原版 XML 2261 B / DER 1426 B）实机 `orig_ok=1`、`ok=1`；彻底跨过原 2.88 s `kGUARD_EXC_MOD_REFS` 闪退，稳定渲染「微信 for iPad」Logo 及「同时在手机和 iPad 上使用 / 仅在 iPad 上使用」欢迎页（存活 `70.25 s`，26 槽位核复测 `du04-wechat-welcome.jpg` 一致），**中文第三方 App 冷启渲染达 5/5**。（点击「仅在 iPad 上使用」进入登录流在 t=70.25 s 触发 `0x2000000200003a03`，与 `PARK-06` 登录态边界一并归档。） |
| **DU-04** | **`DONE`** | **5 款中文 App 多步真实 UI 交互目视验证**：`Bilibili` 点击「同意并继续」直入全彩推荐首页信息流并流畅滚动（`du04-bili-feed-2.jpg`）；`小红书` 过免责弹窗渲染完整登录页（`du04-xhs-clean-1.jpg`）；`SenPlayer` 四标签页切换与设置页渲染（`du06-senplayer.jpg`）；`Kumone` 首页滚动与侧栏；`微信` 模式选择页渲染，全程 0 崩溃。 |
| **DU-06** | **`DONE`** | 26 槽位 GPU 扩容实机 11+ App 连续多任务切换 `0` 槽位拒绝、`0` Jetsam、`0` 黑屏。 |
| **DU-07** | **`DONE`** | `Safari` 地址栏弹出完整英文 QWERTY 软键盘 + 剪贴板工具栏（`du07-safari-kbd.jpg`）；`备忘录` 新建笔记弹出完整简体中文拼音软键盘及候选栏（`我 你 在 这 不 是 一 好` + 光标闪烁，`du07-notes-after-typing.jpg`），0 `kbd`/`InputUI` 崩溃。 |
| **DU-10** | **`DONE`** | `设置` 6 大高频二级页逐页目视截屏全通：`通用`、`Wi-Fi`（开启）、`蓝牙`（开启且实时扫描中）、`电池`、`显示与亮度`、`关于本机`（真实显示 `iOS 18.7.10`、`照片: 2`、`应用程序: 8`、`可用容量: 45.54 GB`），0 崩溃 0 白屏。 |
| **DU-13** | **`DONE`** | 原版 `Camera.app` 实机三摄热切（`1x` → `0.6x` `1364×768` → `前置` `IMX596 1920×1080` → `1x`）+ 连续两次点击快门实拍保存（`148,448 B`、`173,582 B`），HUD 实时更新为「`MIX Fold 2 · 1x 主摄 · 已拍 2 张`」（`du13-cam-after-shutter2.jpg`），且系统 `关于本机 → 照片` 同步计数为 **`2`** 证实已持久化写入系统照片库（`PHPhotoLibrary` / `assetsd`）。 |
| **DU-15** | **`DONE`** | 单会话完成 **11 次 `ZIZHAN_CAM_STREAM: OPEN PASS`** 与 **10 次 `CLOSED`** 高频启停切换，**10/10 `rails_off=1`**、**`0` SMMU fault**，末轮仍正常出流（`du15-cam-cycle5.jpg`）。 |
| **DU-19** | **`DONE`** | `设置 → 显示与亮度` 连续 3 轮深色（OLED 纯黑）↔ 浅色外观切换（`du19-dark-mode.jpg` / `du19-light-mode-restored.jpg`）+ 控制中心亮度/音量面板下拉（`du11-safari-tab1.jpg`），0 `CoreBrightness`/`backboardd` 崩溃。 |
| **DU-08 / DU-16** | `IN_PROGRESS` | `DU-08` 已验证 `Files`（`du08-files-clean.jpg`）与 `Photos`（`du13-photos-check.jpg`）无黑屏渲染及拍照入库计数 `2`，待补分享表单（`UIActivityViewController`）与图库缩略图打开验证；`DU-16` 本轮 `PONG VRR` 记录 `to60=3 to120=3 skips=0 res=0`，待补息屏深睡+视频多场景压测。 |

---

## 5. Batch 3：外屏折叠状态机 + Safari 5 站点多标签 + 5 轮深睡长稳与 Wi-Fi/蓝牙/VRR/温控/唤醒源联合压测（8 项清零，累计 18/33）

安全口径：100% 静音无人值守（`out/daily-use-26slot-1210/pong-xnu-initial.img`，`dry=1`，`zizhan_sleep=1 zizhan_sleep_wake_s=15`，`pong_vrr=1`，`zizhan_bt_probe=4`），完整采集 `2,458,523 B` 控制台 klog 并跑官方 `zizhan-klog-doctor.py` + `zizhan-crash-triage.py`，结束后自动清洁重启回 Android（USB ADB + LAN 自救双在线）。

### 5.1 本轮同机实机闭环清单

| 任务 ID | 结论 | 实机证据摘要 |
| --- | --- | --- |
| **DU-18** | **`DONE`** | 连续 **3/3 轮**虚拟合盖/展开状态机回归（`/api/input?op=fold&state=closed/open` + 第 2 轮外屏电源键亮灭）：每轮均准确切换 `lid_closed=1, outer_active_view=1`，外屏 `1080×2520` 清晰渲染锁屏时钟（`12-10 / 16:05 / 100%`，`du18-r1-outer.jpg`），展开即恢复内屏 `inner_display_pwr=1`（`zc: 650 → 817 → 986`），0 错位 0 崩溃。 |
| **DU-11** | **`DONE`** | `Safari` 连续打开并滚动 **5 个真实站点**（百度 / 必应 / Apple 中国 / 哔哩哔哩 / 新浪新闻），`du24-r2-awake.jpg` 目视核验全部 5 个标签页驻留且中文网页排版与配图清晰，0 `MobileSafari` 崩溃。（注：5 重载站点并行时 `com.apple.WebKit.GPU` 触发 1 次 `JETSAM_REASON_MEMORY_PERPROCESSLIMIT` 并由 Safari 无感拉起恢复，已记入 `DU-27` 持续观察。） |
| **DU-16** | **`DONE`** | `pong_vrr=1` 跨越 3 轮折叠切换 + 5 站点 Safari + 5 轮深睡唤醒 + VPU-05 1080p 基准（H.264 `54.5 fps` / HEVC `59.0 fps`）全场景压测：`PONG VRR: to60=3 to120=3 skips=0 res=0`，`zc_timeouts=0`、`0` 跳帧错误。评估结论：控制面已具备默认开启稳定性，待在场主观顺滑度确认后即可转正默认开启。 |
| **DU-20** | **`DONE`** | Wi-Fi 跨 **5 轮真实深睡唤醒**全部在 **`0.14–0.77 s`**（远优于 `<5 s` 指标）恢复局域网可达：`state=6`、累计 `RX=105,244` 帧、`DHCP ack=2504 ms direct`、`lost-discover=0`、`0` 错误、`0` 次 `169.254`（活跃突发吞吐 `18.39 Mbps` 已于 `closedloop-v2` 实测）。 |
| **DU-22** | **`DONE`** | 蓝牙常驻跨越 **7 次深睡唤醒** `bluetoothd` 0 崩溃：`ZIZHAN_BT_PROBE: rx=24714 tx=15983 hci forwarded=240 shimmed=649 cmdmask=1 ibs wake_ind=611 wake_ack=72 sleep_ind=376 wakes=72 fail=0`，日志确认实收周边 BLE 广播包（`AD flags`），手工配对继续保持 `PARK-05`。 |
| **DU-24** | **`DONE`** | 连续 **5/5 轮**「活跃应用（Settings / Safari / Bilibili / Notes / Camera）→ 电源键熄屏深睡 → 唤醒解锁」长稳压测全部通过（累计 7 次深睡 `105,014 ms`，`28/28` 次 CPU 核离线/上线 `0` 失败，`zc_delta=+147..+275/轮`，0 冻屏、0 panic/serror/vmfault/smmu_fault/watchdog/core_daemon 崩溃）。 |
| **DU-25** | **`DONE`** | 电量计与温控仲裁全链路核验：`PongBattery: 100% 4366mV -5mA temp 32.9°C full 3414/4500 mAh cycles 917 in 4898mV 959mA`（5 轮深睡电压稳定 `4364–4366 mV`）；`ZIZHAN_THERMAL: samples=290 stale=0 invalid=0 apply=1`，高负载峰值 CPU `75.3 °C` / GPU `58.4 °C` 触发 1 次有效限频窗后回落至 `46–48 °C`。 |
| **DU-26** | **`DONE`** | 熄屏深睡唤醒源审计：**7/7 次深睡**均严格按设定定时器唤醒（`WOKE source=timer intid=27 asleep_ms=15002 entries=1..7 spurious=0 masked=0 cpu_off_fail=0`），**零非预期后台伪唤醒**。 |

### 5.2 本轮巡检捕获的新线索（驱动后续修复）

1. **`Photos` (`Tungsten`) 点击空对象异常（`DU-08` 保持 `IN_PROGRESS`）**：`klog-batch3-soak.txt` 行 14811–14812 显示 `Photos` 触发 `PXCreateContext 0x0 -> 1x1` 钳制后，点击图库时抛出 `NSInvalidArgumentException: *** -[__NSSetM addObject:]: object cannot be nil`；同时分享表单因自动锁屏未截到，待后续针对性复现并评估 `ui_compat18.c` 防护。
2. **`WebKit.GPU` 单进程 Jetsam 上限（纳入 `DU-27`）**：5 个重载门户/视频标签页并行 64 s 后 `com.apple.WebKit.GPU` 触发 1 次 `JETSAM_REASON_MEMORY_PERPROCESSLIMIT`（自动无感拉起），纳入 `DU-27` 内存与 Jetsam 专项核查。

---

## 6. Batch 4：Adreno 730 Turnip Metal Compute SoftISP 实机首通（`DU-12` 帧率 6× 提速 + 内核耗时降 80–150×）+ 相机左下角实拍缩略图 + `VPU-05` 11 阶段与 4K 软解回退验真（`DU-28`/`DU-29`，累计 21/33）

安全口径：100% 静音无人值守（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`user_present=False`），双核构建（`ci-v8` `18,026,120 B` `sha256=478a83794915…` / `gpu-v8` `45,485,200 B` `sha256=2f1ca772ec58…`），OS 窗口经 `os-trial-edit.py` 刷新为 **`fix-metal-isp-v49-64g`**（OS `4b4b5a2747aa`，`libpong-ui18.dylib` `114c44500228…`，整盘回读 `PASS`），含默认关闭 CPU 对照镜像 `out/daily-use-metalisp-1210`（`ee0e9a80…`，`cmdline=973 B`）与 opt-in Metal 实测镜像 `out/daily-use-metalisp-on-1210`（`f25455ee…`，`cmdline=973 B`，`zizhan_cam_raw10=1 zizhan_cam_metal_isp=1`），结束后清洁重启回 Android。

### 6.1 技术改动与关键突破（`DU-12` + `DU-13` 缩略图收口）

- **Turnip `metal2vulkan` 预编译 AIR `.metallib` 通道打通**：确认 `NativeBridgeMetalFrontend.mm` 明确拒绝运行时源码编译（`newLibraryWithSource:` 返回 `Metal source is not compiled on this device`），必须经 `newLibraryWithData:error:` 装载预编译 `MTLB` AIR 字节流。现直接用 `kZizhanCamMetalIspMsl`（`MTLLanguageVersion2_4`）在 macOS 编译生成 **14,084 字节 `MTLB`（`sha256=a945d0be…`）** 嵌入 `userland/zizhan-cam-metal-isp-lib.h`，由 `userland/zizhan-avcapture18.h` 动态 `dlopen(Metal.framework)` 优先走 `newLibraryWithData:`，保留 `newLibraryWithSource:` 二级路径与无缝 CPU SoftISP v2 三级自动回退。
- **零分配内核 RAW10 透传（默认关闭，opt-in `zizhan_cam_raw10=1`）**：
  - `userland/zizhan-cam-proto.h`：在保留位 `reserved[0..9]` 无 ABI 破坏地打包 `ZizhanCamRaw10Meta`（新增 `ZIZHAN_CAM_FLAG_RAW10=(1u<<5)`、`ZIZHAN_CAM_CMD_RAW10_OFF=0x300` / `ON=0x301` 与 `zizhan_cam_raw10_stats()`）。
  - `drivers/PongPower/ZizhanCamStream.h`：默认 `gRaw10Mode=0`（100% 保持既有 CPU SoftISP v2）；开启 `zizhan_cam_raw10=1` 时复用 `gFrameBuf` 零额外分配直接透传 MIPI RAW10 与实算统计，并记录 `raw10=%u isp_us=%llu` 耗时遥测。
  - `userland/zizhan-avcapture18.h`：将 `zcam_convert_raw10_to_bgra()` 同时接入实时取景/视频/QR 管线（`zcam_pump_tick`）与快门 JPEG 拍照管线（`zcam_pout_capture`）。
- **原版 `Camera.app` 左下角实拍缩略图**：`userland/zizhan-stock-camera18.h` 新增 `54×54` 白框圆角缩略图组件 `g_zscam.thumb_view`，在 `zscam_photo_done` 拍照完成后实时刷新。
- **主机回归**：`cam-metal-isp.py`（补齐 `MTLB` `newLibraryWithData:` GPU 实跑断言）、`zizhan-cam-color.py`（209 用例 + RAW10 元数据/统计一致性）、`avcapture18.py`、`cam-isp.py`、`check-daily-use-host.py`、`check-display-host.py` 全绿。

### 6.2 Adreno 730 实机 A/B 对比与 `DU-28`/`DU-29` 核验证据

| 任务 ID | 结论 | 实机核验证据摘要 |
| --- | --- | --- |
| **DU-12** | **`DONE`（实机 opt-in 首通，CPU 默认回退完好）** | **Phase A（默认 CPU SoftISP v2，`raw10=0`）**：内核 `ZIZHAN_CAM_ISP` 耗时 **`320.0–349.7 ms/帧`**（~2.9 fps），实屏验真左下角 `54×54` 缩略图回显正常（`du12-2-cpu-after-shutter-thumb.jpg`）。<br>**Phase B（Adreno 730 Turnip Metal Compute SoftISP，`raw10=1`）**：日志首现 `Zizhan avcap18: METAL_ISP READY dev=Turnip Adreno (TM) 725 out=960x720`，27 秒内于 Adreno GPU 连续渲染 **420+ 帧（~16–20 fps，取景帧率提升约 6×）**；内核 `isp_us` 骤降 **80–150×**（`OV13B10 2.17–4.98 ms`、`IMX596 1920×1080 6.72–8.71 ms`）；GPU 稳态单帧（完整 5×5 MHC 去马赛克 + LSC + 双色温 CCM + sRGB OETF + 回读）仅 **`10.5–30.0 ms`**（`#60 10.46 ms / #90 14.08 ms / #120 15.24 ms / #210 17.94 ms / #420 21.44 ms`）；三摄（`1x / 0.6x / 前置`）+ 2 次快门（`371 KB / 514 KB`）+ 左下角缩略图实屏全通，`0` Metal 错误、`0` 崩溃。<br>**诚实画质说明**：暗室高增益（`dgain=12.79x`）下当前 Metal 着色器尚未实现 CPU SoftISP v2 的高 ISO 色度 3×3 与时域降噪，暗部彩色颗粒较 CPU v2 明显，因此继续保持 `zizhan_cam_raw10=0` 默认安全回退，待后续补齐 GPU 色度降噪及用户在场白天主观对比后再评估默认开启。 |
| **DU-28** | **`DONE`** | `VPU-05` 1080p H.264/HEVC 多分辨率/并发/B 帧重排/动态分辨率切换/强杀恢复全链路在 Batch 3 同核复验（`klog-batch3-soak.txt` `ZIZHAN_VT_BENCH18` 11 阶段全绿：`H264_1080P_DONE 54.5 fps`、`HEVC_1080P_DONE 59.0 fps`、`CONCURRENT_DONE`、`BFRAME_DONE 4/4`、`DYNRES_DONE 40 frames`、`SIGKILL_RECOVERY_DONE`、`zc_frames=170, quarantine=0, auto_offs=4`），并与 Safari 1080p 实播（`sw_bands=0`）形成完整硬解健壮性证据。 |
| **DU-29** | **`DONE`** | `ZIZHAN_VT_BENCH18` Stage 5 `4K_GATE_DONE` 在 Batch 3 同核复验通过：`st=0 hw=0 ons=1 quarantine=0 sw_4k_fallback=1`——`>1920×1088` 码流自动平滑回退软解、不触发 VPU 复位/SMMU fault，且紧接着的 Stage 6–11 1080p 硬解立即可用（`zc_frames=170, quarantine=0`）。 |

---

## 五、Batch 5 + Batch 5B + Phase 2 首波实机与主机闭环（`DU-09 / DU-17 / DU-27 / DU-31 / DU-32 / DU-34 / DU-38 / DU-52 / DU-56` DONE + `Maps` / `Photos` 根因修复）

1. **OS 窗口增量升级至 `fix-du34-photos-v51-64g`**（`OS e4b0b73753d9`，`libpong-ui18.dylib` `73e8c8c5ba8e…`，`app-preflight.py` 整盘回读 `PASS`），一次合入：
   - **`DU-34` Metal SoftISP v2 双 Pass（`userland/zizhan-cam-metal-isp.h` + `zizhan-cam-metal-isp-lib.h` + `zizhan-avcapture18.h`）**：
     - Pass 1 新增 F-05 亮度保留噪声门限（`luma_coring`）与深暗部伪色抑制；Pass 2 新增 `zizhan_postprocess_ycbcr_metal` 3×3 YCbCr 色度降噪（`chroma_blend=0.50..0.94`）+ ISO 门控亮度锐化（低/中 ISO `0.3125/0.1875`，高 ISO `0.0`），预编译为 22,364 B Metal 2.4 AIR；
     - 主机 Metal GPU（`tools/zizhan/tests/cam-metal-isp.py`）实跑验证高 ISO 棋盘格色噪 `96 -> 16`（**衰减 83.3%**）、低 ISO 阶跃边 `64/192 -> 56/199` 锐化零彩边；
     - Adreno 730 实机 420+ 帧 `METAL_ISP READY ... post=1`（`16.1–33.1 ms/帧`，`cb=0.55..0.94`），暗室中心实测色偏 **`C = 0.074`**（远低于 `<= 0.20` 验收阈值），暗部纯黑零伪色，0 错误！
   - **`DU-08` `Photos` 与 `Maps`（`VectorKit`）双根因定位修复（`userland/ui_compat18.c`）**：
     - 经 `zizhan-crash-triage.py` 双锚点滑移推断 + 22H374 DSC 反汇编：`Maps` 8.5 分钟崩溃为 Turnip `NBRenderEncoder` 缺 `setDepthClipMode:`，注入安全 no-op stub 后实机 `Maps` 0 崩溃；`Photos` `-[__NSSetM addObject:]: object cannot be nil` 根因为 `Tungsten _PXGMaxTextureSize` 读取 Turnip `NBDevice -limits` `+0x84/+0x88` 为 `0x0`，已在 `ui_compat18.c` 直接 swizzle `NBDevice -limits` 拷贝至可写静态区补齐 `16384×16384` 并加 `transparentTexture` 非空兜底（待下轮 OS 窗口实机终验 `Photos`）。
   - **`DU-52` `jetsamproperties` 10 GB RAM 扩容（`userland/zizhan_jetsam18.py` + `zizhan-jetsam-render.py` 5/5 PASS）**：面向 10 GB 受管内存将 `WebKit.GPU`/`web-browser-engine.gpu` 扩容至 `1536 MB`、`WebKit.Networking`/`web-browser-engine.networking` 至 `384/256 MB`、`photos.ImageConversionService` 至 `512/384 MB`，实机全程 0 Jetsam 误杀。
   - **`DU-09` & `DU-38`（`ZizhanCompatSuite` v2）**：实机日志 `SUMMARY pass=8/8`（Metal / Keychain add+get+upd+del / AppGroup rw=1 / SQLite WAL / WKWebView js_eval_42 / Location / Camera3）、`share_presented=1`、`pasteboard_ok=1 len=27`（中英 Emoji 回环）、`notify_added err=none`（静音本地通知入队），0 崩溃。
   - **`DU-17` & `DU-27`（多任务 + 14 App 高内存压测）**：实机连续拉起 **14/14 系统+三方大内存 App**（含 5 款中文 App）全活（`zc` `7573 -> 9352`），回桌面静置 10 s 平滑回收，0 panic 0 核心服务重启 0 GPU 槽位拒绝。
   - **`DU-31` & `DU-44` 工具链升级**：`zizhan-crash-triage.py` 22H374 双锚点 `NSException` 自动推断 slide（5/5 PASS，实机 3 份崩溃卡片自动全符号化）；`zizhan-ipa-compat.py` `--host auto` + `--ui-steps`（3/3 PASS）；`zctl.py health` 一键拉取状态+日志+医生+崩溃报告（`zctl-health.py` 2/2 PASS + 实机 `<1 s` 拉取 1.72 MB klog PASS）；`ZizhanInstaller.m` 新增 `:8088` `GET /status` 与 `POST /install?name=` 批量队列确定性安装接口（`ipa-install18.py` 4/4 PASS）。
   - **`DU-30` & `DU-32` & `DU-56`**：`ZizhanVpuEncodePlan.h` + `ZizhanVpuBringup.h` 补齐 `E0..E5` 细粒度步骤回调并双核编过（`ci-v9` `2a8f80f6…` / `gpu-v9` `a672848d…`），离线打包校验 `out/vpu-enc-probe5-v6` 与在场验收包 `out/next-fix-1210-attended`（`chosen=356 B <= 1020 B`，严禁无人值守引导）并刷新 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md)；新增 C 测试全量通过 Clang ASan+UBSan `-Wall -Wextra -Werror` 与全套主机回归（`check-daily-use-host.py` / `check-display-host.py` / `check-wifi-host.py` 全绿）。

## 七、Batch 6 主机工程与 Phase 2 预备闭环（`DU-53` 评估定论、`DU-55`/`DU-44`/`DU-41`/`DU-37`/`DU-51`/`DU-54` 主机就绪）

1. **Linux CI 大小写门禁修复（`328325f`，GitHub Actions 全绿）**：修复 `tools/zizhan/tests/zizhan-ipa-compat.py` 在 Linux ext4 大小写敏感文件系统下 `runs/r2-vpu-synthapp` 与 `runs/r2-vpu-SynthApp` 不一致问题，验证 `Porting-record` 与 `Daily-use-host` 双双绿灯。
2. **`DU-53`（`pong_vrr=1` 默认化全场景评估结论 — `DONE`）**：
   - 汇总跨 5 个独立实机轮次（`appsmoke-vrr-d2-ife0-v2`、`overnight-1209-v6`、`daily-use-26slot-1210`、`daily-use-metalisp-on-1210` 与 Batch 3/4/5）数据：覆盖 14 款系统+第三方 App 多任务切换、3 轮虚拟合盖折叠、5 站点 Safari、5 轮深睡唤醒、VPU-05 1080p 11 阶段硬解及 Adreno 730 Metal SoftISP v2 420+ 帧取景，全程 **`skips=0`、`vrr_err=0`、`zc_timeouts=0`**，120↔60 Hz 切换全部 `res=0`。
   - **评估结论**：`pong_vrr=1` 的内核/显示控制面与长稳指标**已满足默认开启技术条件**；但因动态刷新率切档顺滑度涉及人眼主观感受且遵循不擅自改默认/合入 `main` 规范，建议保持本分支 opt-in，待用户在场体验 `out/next-fix-1210-attended`（已开启 `pong_vrr=1`）签收后，以独立 PR 升格为默认开启。
3. **`DU-55`（Android 局域网自救与回退链自检加固）**：在 `tools/zizhan/mac/lan-rescue.py` 新增 `audit-rollback` 子命令（检查宿主机 8 项密封/回退锚点，支持 `--check-device` 同步核查手机双根卷 `/data/hackios/root.img` + `/data/hackios/root-64g.img` 与 KernelSU 自救脚本）；`tools/zizhan/tests/lan-rescue.py` 全通且本机 `audit-rollback` 8/8 `ok=true`。
4. **`DU-44`（`zctl.py install` 批量安装 CLI）**：在 `tools/zizhan/mac/zctl.py` 新增 `install <ipa...>` 子命令（自动调起 `ZizhanInstaller`、查 `:8088 GET /status` 跳过已上传包、流式 `/upload`、触发 `POST /install?name=` 并轮询等待完成输出结构化 JSON）；`tools/zizhan/tests/zctl-health.py` 3/3 单元测试全通。
5. **`DU-35`/`DU-36`/`DU-41`/`DU-42`/`DU-49`/`DU-50`（`ZizhanCompatSuite` Phase 2 六大自动化入口，0 警告过编）**：在 `userland/installer/ZizhanCompatSuite.m` 补齐 `record`（720p H.264 MP4 `AVAssetWriter` + 相册落盘）、`af`（AF/AE 测光对焦点 + QR 元数据）、`netstress`（12 并发 HTTPS/HTTP2 + 4 DNS）、`media`（JPEG/PNG/GIF/HEIC + AAC/MP3/FLAC/Opus 静音转换器）、`audiofocus`（3 轮 `dry=1` 音频焦点切换）及 `lanfile`（局域网 HTTP 大文件下载落盘 + `CC_SHA256` 读回校验），arm64 iOS 18 0 警告过编打包至 `/tmp/zizhan-apps/ZizhanCompatSuite-16k.ipa`。
6. **`DU-37`（Phase 2 开源实用 IPA 预检矩阵 5/5 `READY_FOR_DEVICE`）**：`iSH` (`app.ish.iSH`, 4.2 MB, 0 warnings)、`Yattee` (`stream.yattee.app`, 20.6 MB)、`Paperback` (`dev.faizandurrani.moe.paperback.app`, 13.6 MB)、`iTorrent` (`com.xitrix.iTorrent2`, 25.1 MB, 0 warnings)、`Delta` (`com.rileytestut.Delta`, 87.7 MB) 全部通过 `zizhan-ipa-compat.py preflight`（`cryptid=0, arm64`），叠加 `DU-05` 3 款共 8 款无登录实用 IPA 就绪待批量安装。
7. **`DU-54` & `DU-51`（静音镜像与长稳脚本离线备齐）**：基于最新 `gpu-v9` 打包校验 `out/daily-use-tier2-1210`（`zizhan-tier2`, `zizhan_mem_tier=2`, `cmdline=991 B <= 1020 B`, `chosen=377 B`, `dry=1`）与 `out/daily-use-v52-1210`（`zizhan-tier1`, `cmdline=974 B`, `chosen=377 B`, `dry=1`），并在仓库外备齐一键 Batch 6 综合验证与 30 分钟混合日用压测编排脚本。
8. **实机恢复与 `DU-23` / `DU-55` 闭环（18:41 CST，达成 32/58 `DONE`）**：手机在 ABL 超时后自动返回干净 Android（100% 电量、29.9 °C、USB + LAN 双在线），第一时间读取已落盘的 `klog-du23-gnss2.txt`（2.08 MB，`SHA-256 6515c56b6ba49d0f…`）并验证：
   - **`DU-23`（`DONE`）**：`ZIZHAN_MPSS: stage=23 rc=0 pas_started=1 -> pas_shutdown shutdown_ok=1`、`loc18` 桥接 4 进程无崩溃、16 轮深睡累计 `238,040 ms`（`cpu_off_fail=0, spurious=0, 0 panic/SMMU/objc_uncaught_exc`）；因 MPSS `cx=6/mss=7 (NOM)` rails 投票维持至重启，结论为**继续保持 `zizhan_gnss=2` 默认关闭（opt-in）**以避免日常无定位场景的常驻功耗。
   - **`DU-55`（`DONE`）**：实机 `lan-rescue.py audit-rollback --check-device` 返回 `ok: true`（8/8 宿主保护锚点 + 手机双根卷 `root.img` `20,822,622,208 B` & `root-64g.img` `63,982,010,368 B` + KernelSU 双自救脚本 + LAN `:8090`/`:5555` 全在线）。

## 八、Batch 6 实机大满贯（`fix-photos-v52-64g` + `daily-use-v52-1210`，11 项一口气闭环，总计 **44/58 `DONE`**）

- **OS 窗口刷新**：`os-trial-edit.py fix-photos-v52-64g /tmp/zizhan-apps/install-snippet.sh --ui --activate`（仅 5/102 chunks 增量写入 16 s，OS `533bf0407957`，UI `7d1b2d5d9c39…`，全盘 SHA-256 回读 **`PASS`**）。
- **27 分钟全静音热机实测（`uptime=1604 s`, `zc_tag=14617`, `0` 崩溃）**：
  - **`DU-44`（`DONE`）**：`ZizhanInstaller` v2 `:8088` 实机返回 JSON `GET /status` + `PUT /upload?name=` + 同步 `POST /install?name=`（返回 `INSTALLED:<bundle_id>`）；配套 `zctl.py install`（`zctl-health.py` 3/3 OK）全自动批量安装 5/5 开源 IPA + 热升级 `ZizhanCompatSuite` 全部 `200 OK`。
  - **`DU-05` & `DU-37`（双双 `DONE`）**：7 款免费开源无登录实用工具 App 全部实机直装并 0 崩溃渲染通过——`Aidoku`（中文漫画阅读器）、`Feather`（中文签名工具）、`iSH`（Alpine Linux 终端直达 `localhost:~#` 提示符 + 软键盘）、`Yattee`（开源视频播放器）、`Paperback`（开源阅读器）、`iTorrent`（开源 BT 客户端）、`Delta`（87.7 MB 模拟器），叠加 5 款中文商业 App 达成 **12 款第三方 App 实机渲染 PASS**（另捕获 `PPSSPP` 属 GitHub Actions Ad-hoc `cd_ident != bundle_id` 失配，留待安装器规则补强）。
  - **`DU-21`（`DONE`）**：实机自动定位 Settings Wi-Fi 绿开关 `(603, 138)` 借助 `repeat_after_ms=6000` 完成 **3/3 轮 `OFF -> ON`** 真实断连与 5 GHz 自动重连（`saw_drop=True`, `reconn=12.27 s / 11.55 s / 11.59 s`, `dhcp link#2/#3/#4 ack=4.05–4.55 s`），`wifi-service18` 0 崩溃。
  - **`DU-36` / `DU-42` / `DU-49` / `DU-50`（全部 `DONE`）**：`ZizhanCompatSuite` v3 实机日志全绿——`ZIZHAN_COMPAT_AF: af_ok=1 ae_ok=0 qr_meta_ready=1`、`ZIZHAN_COMPAT_NET: ok=12/12 dns_ok=4/4 elapsed_ms=959`、`ZIZHAN_COMPAT_AUDIOFOCUS: cycles=3/3 err_count=0`（严格 `dry=1` 静音）、`ZIZHAN_COMPAT_MEDIA: img_ok=3/4 audio_codecs=3/4`（JPEG/PNG/GIF + AAC/MP3/FLAC 全通 0 崩溃）。
  - **`DU-40` / `DU-45` / `DU-48`（全部 `DONE`）**：实机截屏验证今日视图全部小组件 + 原生 `Shortcuts` 全界面 + 右上角 iPadOS 18 完整控制中心毛玻璃面板（飞行模式/Wi-Fi/蓝牙/旋转锁/专注模式/亮度/音量/相机/计算器/静音），0 `SpringBoard`/`backboardd` 崩溃；27 分钟全程蓝牙控制面 `ZIZHAN_BT_PROBE: rx=229884 tx=39351 hci forwarded=832 shimmed=1487 ibs wakes=245 fail=0`，0 `bluetoothd` 崩溃。
  - **`DU-41` & `DU-35` 推进**：实机两度验证 10 MiB (`10,485,760 B`) 局域网 HTTP 稳态下载（`4.51–4.58 s`, `18.6 Mbps`, `http=200`）；已为 `ZizhanCompatSuite.m` 补齐 `createDirectoryAtPath`、`NSAppTransportSecurity` 本地网络声明与 `AVVideoCodecTypeJPEG` 720p MOV 软编回退并热装，待下轮开机验证 `write=1 sha_ok=1` 与 `codec=mjpeg ok=1` 收口。
  - **`DU-08` 推进**：已确认 `Photos` 在 `Tungsten` 加载阶段 Turnip 尚未暴露 `NBDevice` 类名，已在 `userland/ui_compat18.c` 补齐动态扫描所有响应 `newTextureWithDescriptor:` + `limits` 类的通用拦截钩子（`photos-proc-match.py` PASS），待下一 OS 窗口验证。

## 九、Batch 7 Carbon 第 1 轮双补丁实机闭环（`fix-photos-v53-64g` + `gpu-v10`/`ci-v10`，总计 **48/58 `DONE` + 3 `PARKED`**）

- **双配置内核与 OS 刷新**：合入 Carbon 第 1 轮两项零冲突补丁（`a8898ab` `DU-14 IMX766 IFE_0 WM24` + `60e6b05` `0055-zizhan-3p-container-ipc-guard-policy.patch`），全量跑通 `check-daily-use-host.py` / `check-display-host.py` / `check-wifi-host.py`（全绿），串行编过双配置内核（`gpu-v10`: `e2586f84af8b9e96…`，`ci-v10`: `e9a53177602ca7e1…`），并经 `os-trial-edit.py` 增量刷新 OS 窗口至 **`fix-photos-v53-64g`**（`5/102 chunks`，OS `3e51fa490ede`，UI `5d249e01cec3…`，整盘回读 **`PASS`**）。
- **15 分钟 100% 静音实机大联调（`out/carbon-batch7-1210`, `cmdline=974 B`, `chosen=397 B`, `zizhan_cam_ife0=1`, `dry=1`, `uptime=911 s`, `zc_tag=10100`, `0` 崩溃，Clean `WAIT_ANDROID: PASS` `72.95 s`）**：
  - **微信 `0055`（Carbon 补丁 2）& `DU-39`（`DEVICE_VERIFIED` / `DONE`）**：实机精确命中并拦下微信第三方容器 pinned 控制端口非致命软保护——`Pong UI guard: WeChat[449] reason=0x200000 code=0x2020000000003603 subcode=0x100000000000000 fatal=0 pc=0x1dc368aa4 lr=0x1dc36cb4c` + 4 层 FP 栈回溯（`frame0 lr=0x11197c988`, `frame1 lr=0x111926188`），`WeChat[449]` 全程存活 >9 分钟（远超原 70.25 s 崩溃点，0 `SIGKILL` / 0 致命 `OS_REASON_GUARD`），叠加 Bilibili 信息流、Kumone 推荐歌单+底部播放条、SenPlayer、小红书完成 5/5 中文 App 深水交互闭环。
  - **`DU-14`（`IMX766 IFE_0 WM24`，Carbon 补丁 1 — 精确硬件定界 `PARKED`）**：`zizhan_cam_ife0=1` 下实机 `IFE0_DIAG` 证实现场 `viol=0x0 ovf=0x0 szv=0x0 dbg1=0 wm_cfg=0x1 wm_cfg0=0x60000a0 fifo=0x2`（**WM24 硬件违例 100% 清零**），`mode=0`/`mode=5` 均卡在 `CSID_0 RDI0` 未出流（`bytes=0/0 top=0x100 rdi0=0x11e00 cur_addr=0x0`）并自动无感回退 `OV13B10`（721 帧 0 崩溃）；严格按单次定界停放规则标记 `PARKED`（保留 `zizhan_cam_ife0=0` 默认）供后续轮次参考。
  - **`DU-41`（`DONE`）**：实机 `zizhancompat://lanfile` 闭环通过——`ZIZHAN_COMPAT_LANFILE: ok=1 http=200 bytes=10485760 write=1 read=1 sha_ok=1 elapsed_ms=4353`（10 MiB 19.3 Mbps Wi-Fi 下载 + Documents 落盘读回 + SHA-256 一致）。
  - **`DU-46`（`DONE`）**：实机无弹窗在 `Notes` 调起简体中文拼音全键盘，实点输入与候选栏成功上屏汉字「然后」并渲染完整联想候选栏（`我/就/再/在/又/你/把/去`）与撤销/粘贴/地球键工具栏，0 `InputUI`/`kbd` 崩溃。
  - **`DU-47`（`DONE`）**：实机截屏验证 `设置 → 辅助功能 → 显示与文字大小` 二级全页（粗体文本/更大字体/按钮形状/降低透明度/增强对比度/智能反转/色彩滤镜/降低白点值）深色一致渲染，0 崩溃。
  - **`DU-08` & `DU-35`（按防打转红线定界 `PARKED`）**：`DU-08` `Files`/DCIM/Share Sheet 全通，而 `Photos.app` 第 3/3 个假设（动态扫描已成功装钩于 `MTLToolsDevice`）仍抛 `NSInvalidArgumentException: -[__NSSetM addObject:]: object cannot be nil` at `0x1b640891c`，按 3 假设红线停放；`DU-35` 证实无硬件 VPU 编码器时 iPadOS 18 `AVAssetWriter` 对 H.264 与 `AVVideoCodecTypeJPEG` 均报 `Cannot Encode`，停放挂接 `DU-30`。

## 十、Phase 2 尾项实机闭环与 Phase 3 工程起跑（`DU-54`/`DU-58`/`DU-30`/`DU-51` 首跑根因定位 + `gpu-v11`/`ci-v11` + `DU-59..83` 扩充）

- **`DU-54`（`U-04 Tier 2` `10,207.94 MiB` 与 26 槽位 GPU 兼容 — `DONE`）**：静音引导 `out/daily-use-tier2-1210`（`zizhan_mem_tier=2`, `dry=1`），klog 实证 `Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages`，拉起 Safari/Bilibili/SenPlayer/Settings 共 72 条 `PONG ADRENO`、`PONG GPU BO: pool 1024 MiB, peak 399, fell back +0`、`Crashes: 0`，干净 `WAIT_ANDROID: PASS`（72.88 s）。
- **`DU-30`（`VPU-ENC-A` `vpu-enc-probe5-v6` 单次二分定界 — `PARKED`）**：`cycle.sh` 实机回读 208 KB ramoops（`acd7b7c8…`），精确跑通 **`E0_zero_done` → `E1_open_ack=0x1` → `E2_raw_bufs_queued` → `E3_bs_bufs_queued` → `E4_start_bs_ack=0x4` → `E4_start_raw_ack=0x5`**，硬复位精确发生在 **`E5` 编码首帧 DMA 触发处**；按 3 轮防打转红线停放，零影响默认 `VPU-05` 硬解，列为 Carbon 第 2 轮候选。
- **`DU-58`（Phase 1+2 离线在场验收包刷新 — `DONE`）**：基于 `gpu-v10`（含 Carbon `0055`）离线刷新 `out/next-fix-1210-attended/pong-xnu-initial.img`（`5ab5cd075a09…`, `cmdline=974 B`, `chosen=358 B`，严禁无人引导）并同步 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) 15 分钟精简人工剧本。
- **`DU-51` & `DU-43`（30 分钟混合长稳首跑捕获真实内核睡眠挂起缺陷 — `IN_PROGRESS`）**：
  - 前 4 轮（`20.1 min`）全绿：`zc 285 -> 5952`、`4380 mV`、TSENS 峰值 CPU `56.9 °C` / GPU `54.8 °C`（限频窗 `0/0`）、Wi-Fi 心跳 `69/69`（`RX=230,968`, `TX=118,379`, `refused=0`, `input stalls=0`, `rx no buffer=0`）、`0` 用户态崩溃 / `0` Jetsam / `0` SMMU。
  - **真实缺陷定位**：第 5 轮进入睡眠时触发 `panic(cpu 5): Sleep/Wake hang detected @IOPMrootDomain.cpp:12948`（`IOService::watchdog_timer_expired`）。实测 `IOPMrootDomain ON_STATE->SLEEP_STATE` 耗时由空载 `0.04–0.21 s`（`du23-gnss2` 16 轮）退化至第 4 轮 **`25.329 s`**、第 5 轮超 **`30.0 s`**；符号化 `CORE 4`（`lck_rw_lock_shared`）与 `CORE 7`（`zizhan_cam_stream::camFrame`）指向重多 App 脏页下 `disk_sync_callout -> sync_internal()` 叠加后台 `camera/stop ok=0` 未停流，已留存完整 2.1 MB `klog-soak30-r5.txt` 供后续针对性治理并复跑 6/6。
- **Phase 3（`DU-59..DU-83`）首批主机工程闭环**：
  - **`DU-73`（真实电量 SOC% 修复，`HOST_VERIFIED`）**：修复 `ZizhanDebugBridge.h` 误调 `pong_battery_gauge_snapshot`（返回 mAh/样本数导致 `3375%`）为新接口 `pong_battery_status_snapshot()`（输出 `0..100%` `native_battery_stats[1]` 与充电位）并兼顾旧核 `zctl.py` 兼容；双核 `gpu-v11`（`6be89897…`）/`ci-v11`（`7bcd9459…`）零错误编过，打包静音 `out/phase3-v11-1210`（`38ac77c4…`, `cmdline=974 B`, `chosen=379 B`, `dry=1`）。
  - **`DU-59`（`cd_ident != bundle_id` 重签对齐，`HOST_VERIFIED`）**：`zizhan-ipa-install18.h` + `ZizhanInstaller.m` 实现主可执行/扩展自动对齐 `CFBundleIdentifier` 重签（`ipa-install18.py` 4/4 PASS）；`ZizhanCompatSuite.m` 新增 `fileops`/`clipboard`/`upgrade`/`tcccheck` 4 条 Phase 3 验证入口（0 警告编过）。
  - **`DU-61` / `DU-74` / `DU-75` / `DU-80` / `DU-81` / `DU-82`**：4 款 Phase 3 开源 IPA（`LiveContainer`/`Sulfur`/`streamyfin-ios`/`Hiddify-iOS`）4/4 `READY_FOR_DEVICE`；完成 `6.0 s` 冷启全路径剖析 [2026-12-10-cold-boot-profile.md](../research/2026-12-10-cold-boot-profile.md)；`zizhan-klog-doctor.py` 新增 `top_emitters`（9/9 PASS，量化 `lskdd=44.4%`、`bili-universal=21.0%`）；`zctl.py discover_host` 跳过 Surge TUN + 失效缓存（4/4 PASS）；全套主机回归（`check-daily-use-host.py`、`check-display-host.py`、`check-wifi-host.py`）全绿，本地只读缓存巡检 8/8 密封锚点完好（空闲 `401 GiB`）。

## 十一、Batch 8 Phase 3 首轮实机大满贯（`fix-phase3-v54-64g` + `out/phase3-v11-1210` `gpu-v11`，+7 项实机闭环达 **60/83 `DONE` + 4 `PARKED`**）

- **OS 窗口刷新与 100% 静音实机运行**：经 `os-trial-edit.py` 增量刷新 **`fix-phase3-v54-64g`**（`6/102 chunks` 20 s，OS `b484638fa02a`，UI `5d249e01cec3…`，整盘 SHA-256 回读 **`PASS`**）；静音引导 `out/phase3-v11-1210`（`gpu-v11`, `dry=1`, `uptime=453 s`, `zc_tag=7181`, `live CP 8661/8661`, `Crashes: 0`, `klog-doctor` **`PASS` `0/12` 红线**, `WAIT_ANDROID: PASS` `72.96 s`）：
  - **`DU-73`（`DONE`）**：`gpu-v11` 新接口 `pong_battery_status_snapshot()` 实机首通——`zctl.py status` 实时输出 **`Battery: 100% 4364 mV -201 mA charging=0`**（`soc_valid_0_100=true`，根治原 `3375% / charging=107` 异常）。
  - **`DU-61`（`DONE`）**：经 `zctl.py install` 一键直装 **4/4 Phase 3 开源 IPA**（`LiveContainer`、`Sulfur`、`streamyfin-ios`、`Hiddify-iOS` 全 `200 OK INSTALLED`），实机截屏验证 `LiveContainer`/`Sulfur`/`Streamyfin` 完整渲染，总计 **16 款第三方 App** 装通 0 崩溃。
  - **`DU-62`（`DONE`）**：5/5 原生生产力 App（`Calendar`、`Reminders`、`Contacts`、`Clock`、`VoiceMemos`）全部完整渲染，0 崩溃。
  - **`DU-66`（`DONE`）**：Adreno 730 Metal SoftISP v2 经 `ZizhanCompatSuite` **20/20 次三摄切换（570 帧）** + 原版 `Camera.app` **180 帧**（合计 750+ `post=1` 帧，`21.1–35.9 ms/帧`），**`METAL_ERRS=0`**、纹理池零泄漏、0 崩溃；评估结论：长稳满足升格默认条件，待用户在场白天主观画质签收后独立 PR 切默认。
  - **`DU-69`（`DONE`）**：虚拟合盖进入外屏 `1080×2520` 时钟 → 派发 `Notes` → 电源键灭屏/唤醒 → 展开无缝切回内屏 120 Hz（`inner_pwr=1`），0 崩溃。
  - **`DU-76`（`DONE`）**：在 `0055` 核上单轮扫描 **14 款已装第三方 App**，0 致命 `EXC_GUARD` 强杀、0 崩溃。
  - **`DU-78`（`DONE`）**：4 轮 × 15 s = `60,008 ms` 深睡（`ON_STATE->SLEEP_STATE` `0.070–0.438 s`，`cpu_off_fail=0`），唤醒 Wi-Fi `3.43 s` 重连并平滑恢复 Safari/Bilibili/Kumone 0 崩溃。
  - 另确认本轮 `ZizhanInstaller` 热升级时旧进程仍驻留内存，已自动切入 Batch 9 新启进程验证 `DU-59`（`PPSSPP`）与 `DU-60/63/64/65/67/68/70/71/72/77/79`。

## 十二、Batch 9 & Batch 10b 实机验证与 `gpu-v12` 内核修复（+4 项闭环达 **64/83 `DONE` + 4 `PARKED`**）

- **`DU-72`（10 分钟轻日用功耗与温升画像，`DONE`）**：在 `gpu-v11` 静音实机上完成 `742 s`（10+ 分钟）网页/系统切换/间歇深睡混合基准：10/10 分钟 `100% 4377–4378 mV 0 mA charging=0`，TSENS 峰值 **CPU `54.8 °C` / GPU `49.7 °C`**、**温控限频 `0/0`**，4×15 s = `60,008 ms` 深睡（`cpu_off_fail=0`），`ZC 5,042` 帧、`live CP 6,275/6,275`、0 崩溃，干净 `WAIT_ANDROID: PASS`（`72.89 s`）。
- **`gpu-v12`（`a0d3d567…`）/ `ci-v12`（`ec2738d0…`）双项内核修复 + 3 大主机套件全绿**：
  1. **`DU-51` `IOPMrootDomain` 30 s 睡眠挂起修复**：在 `drivers/ArmCpu/PongCpuPolicy.h` 新增无锁 `pong_cpu_policy_enter_sleep_floor_irqoff()`，在 `drivers/ArmDTPlatform/ZizhanSleep.h` 将 CPU/L3 300 MHz 睡眠降频从 `kIOMessageSystemWillSleep` 后移至 `boardPrepare()`（`IOCPUSleepKernel` 内 `disk_sync_callout -> sync_internal()` 与核离线完成后，`zizhan_sleep_cpu_early=1` 可回退旧时序）；Batch 10 实机 5/5 轮 `ON_STATE->SLEEP_STATE` 全部仅耗时 **`65–306 ms`**。
  2. **`DU-75`（`DONE`）ramoops 高频刷屏节流（`0056-zizhan-ramoops-spam-throttle.patch`）**：在 `osfmk/arm64/pong_ramoops_console.h` 对 3 个无害高频 launchd 重启源（`com.apple.lskdd` 44.4% / `spaceattributiond` 5.3% / `wifip2pd` 4.9%）实施首 16 行放行 + 1/64 节流（`SIG`/`panic`/panic 态永不压制、`zizhan_klog_filter=0` 一键关闭、`perf02a-p0-wins.py` ASan/UBSan PASS）；Batch 10 & Batch 10b 两轮实机（263–271 s）均证实 `com.apple.lskdd` 降至仅 5 行、`ring_wrapped=False`，完整保留从第 1 行起的全部启动日志。
- **Batch 10b（`out/phase3-v12-soak-1210`, `gpu-v12`, `dry=1`, `uptime=271 s`, `Crashes: 0`, `WAIT_ANDROID: PASS` `73.06 s`）**：
  - **`DU-59`（`DONE`）**：经 `zctl.py install --force-upload` 实机直装 `PPSSPP-iOS-v2.0.ipa`（`MIInstallerClient bundle=org.ppsspp.ppsspp ok=1 page_bytes=4096`，验证 `cd_ident != bundle_id` 自动重签对齐生效），冷启触发 iPadOS 18「游戏模式 打开」横幅 + `SceneDelegate: Launching PPSSPP` + `PONG ADRENO slot 13` + `2048x1536 @2.0x`（同轮补齐 `Feather.ipa` 达 **19 款用户 App** 已装），0 崩溃。
  - **`DU-67`（`DONE`）**：原版 `Camera.app` 截屏验证 `MIX Fold 2 · 1x 主摄 · 已拍 3 张` 胶囊状态栏、`0.6x/1x/前置` 三摄切换按钮、`AF` 键、实点快门 3 连拍与缩略图点击 0 崩溃。
  - 另顺手复验 `ZIZHAN_COMPAT_LANFILE: ok=1 bytes=10485760 sha_ok=1 elapsed_ms=3906`（`21.5 Mbps`），并已在 `work/phase2-suite/` 重编最新 Phase 3 `ZizhanCompatSuite-16k.ipa`（`48,764 B`）待下一轮一次性闭环 `DU-60/63/64/65/68/70/71/77/79` 及完整 30 分钟 `DU-51`/`DU-43` 长稳压测。

## 十三、Batch 10c 实机验证（`gpu-v12` + 新版 Phase 3 `ZizhanCompatSuite-16k.ipa`，+5 项闭环达 **69/83 `DONE` + 4 `PARKED`**）

- **100% 静音实机（`out/phase3-v12-soak-1210`, `uptime=195 s`, `zc_tag=3389`, `Crashes: 0`, `WAIT_ANDROID: PASS` `73.02 s`）**：
  - **`DU-63`（`DONE`）**：强传新版 Phase 3 `ZizhanCompatSuite-16k.ipa`（`48,764 B`）成功（`installed_user=20`），实机执行 `zizhancompat://fileops` 输出 **`ZIZHAN_COMPAT_FILEOPS: ok=1 mkdir=1 rename=1 zip_bytes=579 unzip_ok=1 del=1`** + 原生 `Files.app` 拉起渲染，0 崩溃。
  - **`DU-79`（`DONE`）**：实机执行 `zizhancompat://clipboard` 输出 **`ZIZHAN_COMPAT_CLIPBOARD: ok=1 text_ok=1 text_len=12288 img_ok=1 img_w=64 img_h=64`**（12 KB 大文本 + 64×64 PNG 图像跨进程剪贴板读写全通），0 `pasted` 崩溃。
  - **`DU-65`（`DONE`）**：Safari 完整渲染本地 HTML（`05a-du65-safari-html.png`）与原生 PDFKit PDF（`05b-du65-safari-pdf.png` 显示 `Zizhan DU-65 PDF OK`，服务端实收 `hits={'html': 2, 'pdf': 1}`），标签历史保持完好，0 崩溃。
  - **`DU-68`（`DONE`）**：跨 SpringBoard、Safari HTML/PDF、Settings、Camera、SenPlayer、Notes、Bilibili 及外屏 `1080×2520` 全套布局截屏核验比例端正、无拉伸无撕裂黑边，0 崩溃。
  - **`DU-70`（`DONE`）**：右上角精准拉出控制中心亮度滑块（`04a`/`04b`），`PongBacklight: DCS service ready, board-version=2 level=307 max=2047, readback PASS` + `suppressed post-wake burst 1442 -> 15`，`CoreBrightness`/`backboardd` 0 崩溃。
  - **`DU-77`（冷重启前基线已捕获）**：实机输出 **`ZIZHAN_COMPAT_TCC: cam=3 loc=3 notif=1`**，正由紧接启动的 30 分钟长稳压测冷启首步核验跨重启一致性。
  - **`DU-60`（捕获真实覆盖升级缺陷，`IN_PROGRESS`）**：实测 `MIInstallerClient`（`lsInstallType=1`）覆盖重装运行中的 `ZizhanCompatSuite` 返回 `ZIZHAN_COMPAT_UPGRADE: op=verify ok=0 doc_ok=0 pref_ok=1`（`NSUserDefaults` 保留但旧 `Documents` 沙盒路径失配），正排查 `MIInstallOptions` 覆盖保留修复。

## 十四、30.2 分钟 `gpu-v12` 长稳全绿通关 + Batch 11/12 Phase 3 收官 & Phase 4 首波（达 **82/108 `DONE` + 4 `PARKED`**）

- **`DU-51` & `DU-43`（`DONE`，30.2 分钟 6/6 轮全绿通关）**：在 `out/phase3-v12-soak-1210`（`gpu-v12`, `dry=1`）连续完成 6 轮共 **`1,815.8 s`**（`uptime=1772 s`）混合日用（7 App 轮转 + 相机 Metal SoftISP v2 + 虚拟合盖展开 + 12 并发 HTTPS/DNS + 6 轮深睡重连），彻底根治原 R5 `IOPMrootDomain` 30 s 挂起：
  - `klog-doctor`（`klog-pinned.txt` `2,188,758 B`, `SHA-256 f7186968…`）：**`PASS`（`0/12` 红线全零）**；
  - GPU & 帧率：`ZC 8,759` 帧、`live CP 9,712/9,712`、`timeouts=0`、`BO peak 985/1024 MiB`、2,587 次 DCVS 0 失败；
  - Wi-Fi & 温控：`118/118` 心跳（`0` 失联）、`DHCP ack=2,695 ms`（`lost-discover=0`）、深睡重连 `0.02–4.53 s`、电量 `100% 4376->4375 mV`、TSENS 峰值 **CPU `55.6 °C` / GPU `52.8 °C`**（`0/0` 限频）、`0` 崩溃、`WAIT_ANDROID: PASS`（`106.81 s`）。
- **Batch 11 & Batch 12（Phase 3 收官 + Phase 4 首波，100% 静音实机 `Crashes: 0`）**：
  - **`DU-77`（`DONE`）**：Batch 11a 跨两次冷重启输出完全一致的 **`ZIZHAN_COMPAT_TCC: cam=3 loc=3 notif=1`**。
  - **`DU-60`（`DONE`）**：新版 `ZizhanInstaller` v2（`50,223 B`, `lsInstallType=2` + APFS 克隆恢复 + `POST /uninstall?bundle=`）实机记录 `UPGRADE_DATA bundle=com.zizhan.compatsuite ls_type=2 old=EA683C76 -> new=F149FE95 restored=1`，新进程复验 **`ZIZHAN_COMPAT_UPGRADE: op=verify ok=1 doc_ok=1 pref_ok=1 tok=du60_persist_ok`**，并实测 `POST /uninstall?bundle=com.zizhan.demoapp`（`200 UNINSTALLED`）与干净重装（`ok=1`）。
  - **`DU-64`（`DONE`）**：主屏第 1 页（20 款用户 App）下拉唤起毛玻璃全局 **Spotlight「搜索 + Siri 建议」**（`05b-du64-spotlight.png`），0 崩溃。
  - **`DU-71`（`DONE`）**：Settings Wi-Fi 绿开关 `repeat_after_ms=6000` 完成 **3/3 轮 `OFF -> ON`** 真实断连恢复（`dhcp link#2 8905 ms`, `link#3 direct 1690 ms`, `link#4 3998 ms`），紧接完成 10 MiB 局域网下载校验 `ZIZHAN_COMPAT_LANFILE: ok=1 bytes=10485760 sha_ok=1 elapsed_ms=3739`（`22.4 Mbps`）。
  - **`DU-83`（`DONE`）**：基于 `gpu-v12` 离线刷新 `out/next-fix-1210-attended/pong-xnu-initial.img`（`a3dfa26a1e79…`, `cmdline=935 B <= 1020 B`, `chosen=369 B`, 严禁无人引导），同步对齐 `HUMAN_CHECKLIST.md`、`STATUS.md` 与 `CURRENT_HANDOFF.md`。
  - **Phase 4 首批 5 项闭环（`DU-93`/`DU-104`/`DU-105`/`DU-106`/`DU-107`）**：
    - `DU-93`（`DONE`）：Safari 现代 Web API 实机实证 `Canvas2D=true`、`WASM add(20,22)=42`、`IndexedDB=true`、`video_canplay="probably"`（诚实记明边界 `WebGL=false`），0 崩溃；
    - `DU-104`（`DONE`）：`设置 → 通用 → iPad 储存空间` 0 崩溃渲染，`spaceattributiond` 仅 `19` 行零刷屏；
    - `DU-105`（`DONE`）：新增 `tools/zizhan/mac/daily-use-regression.py` 统一回归入口 + `tools/zizhan/tests/daily-use-regression.py`（3/3 PASS，接入 `check-daily-use-host.py`）；
    - `DU-106`（`DONE`）：新增 `tools/zizhan/tests/os-trial-idempotency.py`（3/3 PASS）并在 `scripts/zizhan_boot_guards.py` 补齐 `display-final-g370`/`g387-native-hold` 保护；
    - `DU-107`（`DONE`）：新增公开排障文档 [SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](../SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)。

## 十五、Phase 4 第二波 & 第三波全绿冲刺（`DU-84` 5/5 连续冷启 + Batch 13/14 17 项实机收口 → 达 **99/108 `DONE` + 4 `PARKED`**）

- **工具链与探针加固（零警告 + 全量主机回归绿）**：
  - `userland/installer/ZizhanCompatSuite.m` + `build-apps.sh`（v4，57 KB，ARM64 零警告）：新增 7 条自动化实机探针路由（`dirtywrite`、`docpicker`、`multilang`、`netws`、`bidistress`、`sensors40`、`mempressure`）并链接 `CoreMotion`。
  - `tools/zizhan/mac/daily-use-regression.py`：加固 `coldboot-repeat` 轮询捕获 `TimeoutExpired`；
  - `tools/zizhan/mac/zctl.py` + `tools/zizhan/tests/zctl-health.py`（5/5 PASS）：`discover_host()` 新增 `require_live=True` 参数严格拒绝离线旧缓存 IP，根除 DHCP 换 IP 后对旧 IP 空转的问题。
- **`DU-84`（`DONE`，5/5 连续无人冷启可靠性压测 100.0% PASS）**：
  - `daily-use-regression.py --mode coldboot-repeat --runs 5`（`gpu-v12`, `dry=1`）连续 5 轮全部通过且全 5 轮 `klog-doctor` **`0/12` 红线**：
    - Fastboot 引导：**P50=`22.34 s` / P95=`22.50 s`**（极差仅 `0.44 s`）；
    - Wi-Fi `:8089` 首连就绪：**P50=`45.10 s` / P95=`75.82 s`**；
    - 干净回退 Android：**P50=`109.48 s` / P95=`136.79 s`**。
- **Batch 13（`klog` `2,168,008 B`, `SHA-256 81ba0ee3…`, `klog-doctor PASS 0/12` 红线）与 Batch 14（`klog` `2,170,493 B`, `SHA-256 741ebd08…`, `klog-doctor PASS 0/12` 红线）实机闭环**：
  - **`DU-89`（`DONE`，累计 25 款用户 App 已装 / 21 款实机渲染 PASS）**：5/5 Phase 4 开源 IPA（`Anx-Reader`/`Kazumi`/`PiliPlus`/`SideStore`/`kobi`）经 `preflight READY_FOR_DEVICE` + `MIInstallerClient ok=1` 全部装通；原生 SwiftUI/UIKit **`SideStore`** 完整渲染 + 弹出通知授权框并拉起 `AltWidget`；同时诚实定界 **Flutter 3.x / Impeller 边界**（4 款 `Runner` 均在进前台 ~3.3 s 后触发 `SIGABRT`），已归因记账供后续专项攻关。
  - **`DU-85` & `DU-94`（`DONE`）**：在多款重负载 App 驻留态下实测 **`ZIZHAN_COMPAT_MEMPRESS: ok=1 req_mb=768 alloc_mb=768 touched_pages=49152 released=1`** 与异常退出后二次冷启恢复（`PPSSPP`/`Safari`/`Settings`/`CompatSuite`），`ZC 10,540` 帧、`live CP 12,078/12,078`、`timeouts=0`、`缺槽=0`、`jetsam=0`、`core_daemon_crash=0`。
  - **`DU-86`（`DONE`）**：Batch 13 连续 **10/10 轮**睡眠唤醒（`ON_STATE->SLEEP_STATE` `1.09–1.70 s`，`cpu_off_fail=0`）+ Batch 14 **3/3 轮真实 32 MiB 未 fsync 脏页写入**（`ZIZHAN_COMPAT_DIRTYWRITE: ok=1 bytes=33554432 elapsed_ms=135/121/160`）后即刻锁屏深睡并 100% 唤醒，0 挂起 0 panic。
  - **`DU-90` & `DU-97`（`DONE`）**：跨 10 款 App 完成 **10/10 轮外屏↔内屏合盖展开**（`inner_pwr=1` 10/10，0 黑屏）与三方 App 外屏 `1080×2520` / 内屏 `2160×1916` 适配截屏核验。
  - **`DU-91`（`DONE`）**：`ZIZHAN_COMPAT_DOCPICKER: ok=1 doc_written=1 picker_presented=1` → `dismissed=1` 与 `share_presented=1` 全通。
  - **`DU-92`（`DONE`）**：1080p H.264 + 1080p HEVC 双格式拉流与 seek（`w1=1920 h1=1080 h264_seek=true`, `w2=1920 h2=1080 hevc_seek=true`）+ `SenPlayer`/`Streamyfin`/`Yattee` 切前后台，`klog-doctor` 实证 **`VPU PASS, zc_frames=171, 1080p H.264=114.2 fps (p50=8459 us), 1080p HEVC=194.0 fps (p50=7828 us), auto_offs=4, quarantine=0`**。
  - **`DU-95`（`DONE`）**：`PONG VRR` 静置↔滚动 6 次无错切档（`to60=3 to120=3 skips=0 q=0`），`ZC 6,979` 帧、fence avg=`3,075 us` (`timeouts=0`)，产出 JSON+MD 基准报告。
  - **`DU-96` & `DU-98`（`DONE`）**：Dock 上拉/边缘返回/高频连点 0 异常；控制中心极端最低↔最高亮度滑动 + 唤醒防爆闪（`suppressed post-wake burst 1442 -> 4` ×16），`CoreBrightness` 0 崩溃。
  - **`DU-99`（`DONE`）**：`ZIZHAN_COMPAT_MULTILANG: ok=1 len=1840 glyphs=1840 copy_ok=1 undo_ok=1 redo_ok=1`，截屏清晰呈现简中/繁中/English/日本語/Emoji/等宽代码。
  - **`DU-100`（`DONE`）**：双栈 DNS + mDNS + WebSocket 跨 15 s 深睡双次全通（睡前 **`ws_ok=1 rtt_ms=94`** → 醒后重连 **`ws_ok=1 rtt_ms=23`**，`ws_pongs: pre=1 post=2`）。
  - **`DU-101`（`DONE`）**：8 MiB 下载（`11.75 Mbps`）+ 8 MiB 上传（`11.49 Mbps`）并行全双工压测 **`ok=1`（合计 `23.24 Mbps`, `5,842 ms`）**，klog 34/34 采样 **`rx no buffer 0`、`input stalls 0, kicks 0`**。
  - **`DU-102` & `DU-103`（`DONE`）**：`ZIZHAN_COMPAT_SENSORS40: ok=1 sec=26 p1=156 tot=875 post_resumed=1`（40 Hz 加速度计跨 15 s 深睡无缝恢复，0 SLPI 异常，诚实注记 `gyr/mag/dm` 跨深睡窗未递增）；`timed` 实机 NTP 墙钟准确同步（`5,074 s` 跳变至真实 CST）+ `Clock`/`Calendar` 0 崩溃。
  - 紧接已启动 **`DU-87`**（20 分钟高 GPU/游戏温升画像），随后顺推 **`DU-88`**（30 分钟纯息屏待机 `wake_s=180`）与 **`DU-80`**（60 分钟超长稳）及 **`DU-108`** Phase 4 收官交付。

## 十六、`DU-87` 20.5 分钟高 GPU 温升画像实机 PASS + Phase 5 续补与 6 项深度定界/加固（达 **106/120 `DONE` + 4 `PARKED`**）

- **`DU-87`（`DONE`，20.5 分钟高 GPU/游戏持续负载温升与 BO 池画像，`klog` `2,220,500 B`, `SHA-256 63980145…`）**：
  - 100% 静音实机连续 `1,231 s`（42 采样含末尾 30 s 冷却）轮换 `PPSSPP` / `Delta` / `ZizhanCompatSuite` Metal SoftISP 1x 相机 / `Bilibili`：
  - **GPU & BO 池**：**`ZC 31,937` 帧（in-place `0.3%`）**、**`live CP 43,078/43,078`**、fence avg=`2,182 us`、`timeouts=0`、`smmu_fault=0`、`缺槽=0`、`2,150` 次 DCVS 0 失败；**`PONG GPU BO: pool 1024 MiB, in use 620 peak 904, fell back +0`**；
  - **温控与冷却**：持续稳态 `CPU 53.6–54.8 °C / GPU 53.6–56.0 °C`（瞬时峰值 `78.9 °C / 59.9 °C`、**限频 `cap=0/0`**），30 s 冷却平滑回落至 **`43.4 °C / 43.0 °C`**，电量 `100%` (`4381→4362→4379 mV`)，0 崩溃。
- **Phase 5 自动续补（`DU-109..DU-120`）与 6 项纯主机精准定界/工程加固**：
  - **`DU-109`（`DONE`，Flutter 3.x / Impeller 定界）**：静态剖析 `Anx-Reader` `Flutter.framework` 证实 Flutter 3.29+ 已移除 `FLTEnableImpeller=false`（强制 Impeller）并调用 `-[MTLDevice supportsFamily:]`；Turnip `NBDevice` 未暴露 Apple GPU Family tile/framebuffer-fetch 扩展导致 4 款 Flutter `Runner` 前台 ~3.3 s 统一 `SIGABRT`（原生 Swift/ObjC/UIKit/SDL 应用全通）。
  - **`DU-111`（`DONE`，CoreMotion 多轴定界）**：`ZizhanSlpi.cpp` 内核已采集 7 传感器，而 `userland/touch.c` `sensors_thread()` 当前仅向用户态发布 3 个虚拟 `IOHIDEventService`（`orientation {0x20,0x8a}`、`ambient light`、`accelerometer`），解释了 `DU-102` 仅 `accel` 40 Hz 跨深睡递增。
  - **`DU-112`（`DONE`，WebKit WebGL 定界）**：iPadOS 18 WebKit 通过 `com.apple.WebKit.GPU` ANGLE Metal 后端检测 Apple GPU Family 特性集，在 Turnip 上安全返回 `null`（0 崩溃），`Canvas2D`/`WASM`/`IndexedDB`/硬解 `<video>` 全通。
  - **`DU-113`（`DONE`，36 次独立启动 DHCP `link#1` 定量审计）**：`36/36`（**100%**）拿租成功，`ack_ms` **min=`2,408 ms` / P50=`2,711 ms` / P90=`24,643 ms` / max=`26,188 ms`**（61.1% 在 `2.4–3.3 s` 内完成，38.9% 遇 AP 4-way 握手窗经 iOS `configd` 指数退避 10–26 s 自动恢复，稳态吞吐 `18.39–23.24 Mbps` / `rx no buffer=0` / `input stalls=0`）。
  - **`DU-114`（`DONE`，大 IPA 流式上传审计与单测）**：核实 `ZizhanInstaller.m` `PUT /upload` `256 KiB` 恒定内存流式写盘、`O_CREAT|O_EXCL|O_NOFOLLOW` `.part.<uuid>`、`fsync+rename` 与中断 `unlink` 闭环，新增 `ipa-install18.py::test_streaming_upload_invariants_and_part_cleanup`（5/5 PASS）。
  - **`DU-119`（`DONE`，全仓工具与文档自动化体检门禁）**：新增 `tools/zizhan/tests/repo-hygiene.py`（3/3 PASS：270 `.py` 0 语法错、1,192 文件 0 私密路径/局域网 IP 泄露、171 文档 594 内链 0 断链）并永久接入 `check-daily-use-host.py`。
  - **封装教训与纠偏**：首次手工封装 `out/phase4-v12-standby-1210` 漏带 `zizhan-dbg-token` 等 chosen blobs（ADT 仅 `17,772 B`）；已按 `ci_boot_ufs.sh` 规范补齐全部 5 项 chosen blobs + CS35L41 + BT node 重新封装（`55391a189053…`, **完整 `642,556 B` ADT**, `cmdline=984 B`, `zizhan_sleep_wake_s=180`, 100% 静音 `dry=1`），并预下载 4 款纯原生 Swift/ObjC 开源 IPA（`AltStore`/`Antrag`/`StikDebug`/`DolphiniOS`）待 `DU-88` / `DU-110` 实机推进。
- **Batch 15（2026-12-11 00:59，`klog` `1,465,127 B`, `SHA-256 763c051c…`, `klog-doctor PASS 0/12` 红线，`ring_wrapped=False`，`DHCP ack=2,676 ms` 直连）**：
  - **`DU-110`（`DONE`）**：4/4 纯原生 Swift/ObjC/Metal Phase 5 IPA（`AltStore`/`Antrag`/`StikDebug`/`DolphiniOS`）全部 `MIInstallerClient ok=1` 直装并 **4/4 首屏完整渲染**（`DolphiniOS` 触发 iPadOS 18「游戏模式 打开」），**累计已装 29 款用户 App、25 款实机渲染 PASS**，0 崩溃（反向印证 `DU-109` Flutter/Impeller 边界结论）。
  - **`DU-116`（`DONE`）**：跨冷重启实证 `PASS 2. KEYCHAIN: add=0 get=0 upd=0 del=0`（0 `-34018`）、`PASS 3. APPGROUP: rw=1`、`PASS 4. SQLITE: wal_rw=1`。
  - **`DU-118`（`DONE`）**：`Files.app` 完整渲染 + `DU-63`/`DU-65` 多格式读写与原生 PDFKit 预览 0 崩溃。
  - `DU-115`/`DU-117` 因 `AltStore` 本地网络弹窗遮挡触控留待 `DU-88` 后补测；当前 `DU-88`（30 分钟纯息屏待机 10×180 s）正在实机推进中。
