# 第三方 App 实机兼容矩阵总表（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

本表汇总 `UniXNU-zizhan` 截至 **2026-12-11** 累计验证的 **100 款第三方 / 用户态应用**——**已达成 `100/100` 款全部实机直装成功（`MIInstallerClient ok=1`，`100%` 安装通过率）**，其中 **`90` 款实机首屏及交互目视截屏双核验 `DEVICE_RENDER_PASS`**（含 5/5 中文主流商业 App、3/3 自研设施 App 与 82 款纯原生开源日用/工具/影音/模拟器 App），其余 10 款均已逐一定界为 Flutter 3.29+/Impeller 引擎边界（4 款）、`sdk 27.1` 缺失 `@rpath`（`SameBoy`）、越狱/防重签自检边界（`misaka`/`TrollApps`/`ControlConfig`/`ESign`）或非越狱黑屏等待（`TrollStoreRemoteHelper`）。

- 相关侧载原理与排障流程见 [SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)。
- 日常主力机就绪度总览见 [DAILY-USE-READINESS-SUMMARY.zh.md](DAILY-USE-READINESS-SUMMARY.zh.md)。
- 核心驱动与用户态修复索引见 [COMPAT-FIXES-INDEX.zh.md](COMPAT-FIXES-INDEX.zh.md)。
- 81 款实机里程碑与图形栈三真因复盘见 [2026-12-11-photos-gpu-window-oom-and-85apps.md](research/2026-12-11-photos-gpu-window-oom-and-85apps.md)。
- Flutter 3.29+ / Impeller 四款应用根因剖析与回退边界见 [2026-12-21-flutter-impeller-compat-forensics.md](research/2026-12-21-flutter-impeller-compat-forensics.md)。
- 原生系统 App（18/18 含 `Photos` / `Camera` / `Safari` / `Files` / `Settings` / `Maps` / `Notes` 等）均已实机通测，进度记录见 [docs/progress/STATUS.md](progress/STATUS.md)。

---

## 一、总览统计

| 维度 | 数量 | 说明 |
| --- | ---: | --- |
| **矩阵总计** | **100 款** | 5 款中文商业 App + 3 款自研设施 App + 92 款开源日用/工具/影音/模拟器 App（第 8–20 批全量推进） |
| **实机已安装（`MIInstallerClient ok=1`）** | **100 款（100%）** | 原 96 款 + `DU-473`（`wave-du458-100apps-v20`）以新版 `ZizhanInstaller` 一次直装最后 4 款嵌套 `.framework` 修复包（`Streamer-iOS` / `Asspp` / `AppStorePlus` / `TrollDecrypt`）全数 `ok=1`，**达成 `100/100` 实机装通里程碑**（剩余可用数据卷 `>34 GiB`） |
| **实机冷启渲染 PASS（目视截屏双核验）** | **90 款** | 原 89 款 + `DU-557`（`wave-du495-v66`）无遮挡复拍 **`pocket8`**（`com.jevon.pocket8`）全彩像素风 `LIBRARY / 0 CARTRIDGES / Library Setup` 主界面目视确认 `DEVICE_RENDER_PASS`（**突破 `90/100` 目视渲染里程碑**） |
| **已知渲染引擎边界（Flutter 3.29+ / Impeller）** | **4 款** | `Anx-Reader` / `Kazumi` / `PiliPlus` / `kobi`（已安装，实机未改判，仍为 `DEVICE_VERIFIED` 4 款边界；`UAT-55` 主机剖析 `HOST_VERIFIED`：前 3 款已剥离 Skia，`kobi` 仍保留 Skia，已支持 `--disable-impeller` 写入 `FLTEnableImpeller=false` 待下轮静音波次实机复测） |
| **已安装已知早退 / 越狱专用 / 非越狱暗屏（纯原生）** | **6 款** | `SameBoy`（`sdk 27.1` 缺 `/usr/lib/swift` `LC_RPATH`，`UAT-54` 自动注入与 4K 重签已 `HOST_VERIFIED`，待下轮静音波次实机复测，暂维持既有实机计数）；`misaka`（KFD 自断言）；`TrollApps` / `ControlConfig`（0 崩溃存活，TrollStore/MDC 专用）；`ESign`（`ok=1` 启动 332 ms 主动 `exit(0)` 防重签自检）；`TrollStoreRemoteHelper`（`ok=1` 0 崩溃存活，无越狱 `posix_spawn EPERM` 后停留暗屏） |

---

## 二、100 款应用兼容总表

### A. 中文主流商业 App（5 款 — 5/5 实机安装 + 5/5 渲染与深水交互 PASS）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与关键机制 |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | **Bilibili**（哔哩哔哩） | 视频 / 社区 | 原生 ObjC/Swift + UIKit | 首批（`DU-04`/`DU-39`） | `DEVICE_RENDER_PASS` | 过隐私弹窗入全彩首页信息流、流畅滚动、搜索与多步 UI 交互 0 崩溃 |
| 2 | **小红书**（RedNote） | 社区 / 图文 | 原生 ObjC/Swift + UIKit | 首批（`DU-04`/`DU-39`） | `DEVICE_RENDER_PASS` | 过免责弹窗完整渲染登录页与长滑视图 0 崩溃（登录后页归 `PARKED`） |
| 3 | **Kumone** | 音乐客户端 | 原生 Swift/UIKit | 首批（`DU-01`/`DU-39`） | `DEVICE_RENDER_PASS` | 原版脱壳 IPA 免手工重签直装 `ok=1`；歌单、侧栏与播放控制条渲染 0 崩溃 |
| 4 | **SenPlayer** | 媒体播放器 | 原生 Swift + CloudKit + VT | 首批（`DU-02`/`DU-39`） | `DEVICE_RENDER_PASS` | `ZizhanInstaller` 保留 XML+DER 双 entitlements 根治 `CKException`；4 标签页切换与硬解 0 崩溃 |
| 5 | **WeChat**（微信） | 即时通讯 | 原生 ObjC/C++ + UIKit | 首批（`DU-03`/`DU-39`） | `DEVICE_RENDER_PASS` | 弱化包内 17 处第三方注入 dylib + XNU `0055` 恢复 3P `PINNED_SOFT`，跨过 70.25 s 存活 >9 分钟 0 强杀（登录态归 `PARKED`） |

### B. 自研日常基础设施 App（3 款 — 3/3 实机安装 + 3/3 渲染 PASS）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与关键机制 |
| ---: | --- | --- | --- | --- | --- | --- |
| 6 | **ZizhanInstaller** | 侧载安装器 | 原生 ObjC + UIKit | 基础设施 | `DEVICE_RENDER_PASS` | 流式 4K 重签、FAT64 支持、XML+DER 双保留、`:8088` 流式 `PUT /upload` + 互斥锁 + 磁盘余量门禁；`UAT-54`/`UAT-58` 主机新增 `/usr/lib/swift` `LC_RPATH` 自动注入、解包前 ZIP64/余量预检与 `Watch/` 清理（`HOST_VERIFIED`） |
| 7 | **ZizhanCompatSuite** | 兼容冒烟套件 | 原生 ObjC + UIKit/WebKit/AVF | 基础设施 | `DEVICE_RENDER_PASS` | 覆盖 Keychain / AppGroup / SQLite / WebKit / Pasteboard / Notify / FileOps / SWVideo / TCC 及 `zizhancompat://fullsmoke` |
| 8 | **ZizhanDemoApp** | 硬件/UI 验证 | 原生 ObjC + UIKit | 基础设施 | `DEVICE_RENDER_PASS` | 系统基础渲染、多任务、外屏/内屏切换与手势基准验证 |

### C. 第 1–3 批开源无登录工具与播放器（12 款 — 12/12 实机安装 + 12/12 渲染 PASS）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与关键机制 |
| ---: | --- | --- | --- | --- | --- | --- |
| 9 | **Aidoku** | 漫画阅读器 | 原生 Swift / UIKit | 第 1 批（`DU-05`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，中文原生界面完整渲染 0 崩溃 |
| 10 | **Feather** | 签名/包管理 | 原生 Swift / UIKit | 第 1 批（`DU-05`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，原生界面渲染与浏览 0 崩溃 |
| 11 | **iSH** | Linux 终端 | 原生 ObjC/C（x86 模拟） | 第 2 批（`DU-37`） | `DEVICE_RENDER_PASS` | Alpine Linux 完整冷启到达 `localhost:~#` 提示符 0 崩溃 |
| 12 | **Yattee** | 视频播放器 | 原生 SwiftUI / AVKit | 第 2 批（`DU-37`） | `DEVICE_RENDER_PASS` | 主界面完整渲染、网络列表与播放入口 0 崩溃 |
| 13 | **Paperback** | 阅读器 | 原生 Swift / UIKit | 第 2 批（`DU-37`） | `DEVICE_RENDER_PASS` | 书架与设置页完整渲染 0 崩溃 |
| 14 | **iTorrent** | BT 下载工具 | 原生 Swift / C++ | 第 2 批（`DU-37`） | `DEVICE_RENDER_PASS` | 界面完整渲染、本地任务管理 0 崩溃 |
| 15 | **Delta** | 多机种模拟器 | 原生 Swift / Metal / UIKit | 第 2 批（`DU-37`） | `DEVICE_RENDER_PASS` | 完整主界面渲染、20 分钟 GPU/温控压测验证 0 崩溃 |
| 16 | **PPSSPP** | PSP 模拟器 | 原生 C++/ObjC + Metal/GLES | 第 3 批（`DU-59`） | `DEVICE_RENDER_PASS` | 修复 `cd_ident != bundle_id` 后直装 `ok=1`；触发 iPadOS 18「游戏模式」+ `2048×1536 @2.0x` 渲染 |
| 17 | **LiveContainer** | 容器运行器 | 原生 ObjC / UIKit | 第 3 批（`DU-61`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，主界面完整渲染 0 崩溃 |
| 18 | **Sulfur** | 实用工具 | 原生 Swift / UIKit | 第 3 批（`DU-61`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，主界面完整渲染 0 崩溃 |
| 19 | **Streamyfin** | 媒体播放器 | 原生 / 跨端 UI | 第 3 批（`DU-61`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，完整界面渲染 0 崩溃 |
| 20 | **Hiddify-iOS** | 网络/代理工具 | 跨端 UI + NetworkExtension | 第 3 批（`DU-61`） | `DEVICE_RENDER_PASS` | 直装 `ok=1` 并通过冷启验证 0 系统异常 |

### D. 第 4 批开源 App（5 款 — 5/5 实机安装，1 款原生渲染 PASS + 4 款定界 Flutter 3.29+/Impeller）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与已知边界 |
| ---: | --- | --- | --- | --- | --- | --- |
| 21 | **SideStore** | 侧载商店 | 原生 SwiftUI / UIKit | 第 4 批（`DU-89`） | `DEVICE_RENDER_PASS` | 冷启完整渲染、正常弹出通知授权框并拉起 `AltWidget` |
| 22 | **Anx-Reader** | 电子书阅读器 | **Flutter 3.29+ / Impeller** | 第 4 批（`DU-89`/`DU-109`） | `INSTALLED_IMPELLER_LIMIT` | 已装通 `ok=1`；前台 ~3.3 s `SIGABRT`（强制 Impeller 依赖 Turnip 缺失的 Apple GPU Family tile/framebuffer-fetch） |
| 23 | **Kazumi** | 番剧播放器 | **Flutter 3.29+ / Impeller** | 第 4 批（`DU-89`/`DU-109`） | `INSTALLED_IMPELLER_LIMIT` | 同上（Flutter 3.29+ Impeller 上游 Turnip 能力边界） |
| 24 | **PiliPlus** | B 站第三方客户端 | **Flutter 3.29+ / Impeller** | 第 4 批（`DU-89`/`DU-109`） | `INSTALLED_IMPELLER_LIMIT` | 同上（建议同场景使用已通的原生 Bilibili 客户端） |
| 25 | **kobi** | 漫画阅读器 | **Flutter（保留 Skia）/ Impeller** | 第 4 批（`DU-89`/`DU-109`/`UAT-55`） | `INSTALLED_IMPELLER_LIMIT` | 实机仍按未过渲染统计；`UAT-55` 剖析确认其 `Flutter.framework` 仍保留 Skia 后端，已支持 `--disable-impeller` 写入 `FLTEnableImpeller=false`（`HOST_VERIFIED`，待实机复测） |

### E. 第 5–7 批纯原生开源 App（11 款 — 11/11 实机安装 + 10/11 渲染 PASS）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与关键机制 |
| ---: | --- | --- | --- | --- | --- | --- |
| 26 | **AltStore** | 侧载商店 | 原生 Swift / UIKit | 第 5 批（`DU-110`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，首屏完整渲染 0 崩溃 |
| 27 | **Antrag** | 系统工具 | 原生 SwiftUI / UIKit | 第 5 批（`DU-110`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，首屏完整渲染 0 崩溃 |
| 28 | **StikDebug** | 调试/开发工具 | 原生 Swift / UIKit | 第 5 批（`DU-110`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，首屏完整渲染 0 崩溃 |
| 29 | **DolphiniOS** | Wii/GC 模拟器 | 原生 C++/ObjC + Metal | 第 5 批（`DU-110`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，首屏完整渲染并触发 iPadOS 18「游戏模式」 |
| 30 | **JitterbugLite** | 远程调试工具 | 原生 Swift / UIKit | 第 6 批（`DU-125`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，中文原生界面完整渲染 0 崩溃 |
| 31 | **UTM-Remote** | 虚拟机远程客户端 | 原生 SwiftUI / UIKit | 第 6 批（`DU-125`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，中文原生界面完整渲染 0 崩溃 |
| 32 | **PojavLauncher** | Java/MC 启动器 | 原生 ObjC / Metal | 第 6 批（`DU-125`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，完整渲染中文界面且显示 `JIT 权限已启用` |
| 33 | **iNDS** | NDS 模拟器 | 原生 ObjC/C++ + UIKit | 第 7 批（`DU-151`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，首次冷启完整渲染原生界面 0 崩溃 |
| 34 | **Cowabunga** | 系统定制工具 | 原生 SwiftUI / UIKit | 第 7 批（`DU-151`） | `DEVICE_RENDER_PASS` | 直装 `ok=1`，首次冷启完整渲染原生界面 0 崩溃 |
| 35 | **UTM-HV** | 虚拟机（143.7 MiB） | 原生 SwiftUI / QEMU | 第 7 批（`DU-151`） | `DEVICE_RENDER_PASS` | 百 MB 级大包流式直装 `ok=1`，首次冷启完整渲染原生界面 |
| 36 | **SameBoy** | GB/GBC 模拟器 | 原生 C/ObjC + UIKit | 第 7 批（`DU-151`/`DU-275`/`UAT-54`） | `INSTALLED_EARLY_EXIT` | 实机直装 `ok=1`；原包以 `sdk 27.1` 链接 `@rpath/libswiftCoreMedia.dylib` 且缺少 `LC_RPATH`；`UAT-54` 已实现主机与机内自动注入 `/usr/lib/swift` `LC_RPATH` 与 4K 重签（实包 `otool -l` 与 `codesign -dv` 已 `HOST_VERIFIED`，待下轮静音波次实机复测） |

### F. 第 8–14 批纯原生开源 App（34 款 — Wave C 实机 `30/34` 安装成功、`26` 款确认渲染 PASS、`4` 款已根治嵌套 `.framework` 签名待复测）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与根因备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 37 | **DebToIPA** (`1.1.1`) | 包转换工具 | 原生 Swift / UIKit | 第 8 批（`DU-172`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机截屏完整渲染大标题与导入按钮 |
| 38 | **ModMyIPA** (`1.0.2`) | IPA 编辑工具 | 原生 Swift / UIKit | 第 8 批（`DU-172`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机截屏完整渲染暗色主界面与操作菜单 |
| 39 | **SideInstaller** | 安装辅助工具 | 原生 Swift / UIKit | 第 8 批（`DU-172`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `67.8%`） |
| 40 | **WDBFontOverwrite** | 字体工具 | 原生 SwiftUI / UIKit | 第 8 批（`DU-172`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `50.6%`） |
| 41 | **PureKFD** | 插件/定制工具 | 原生 SwiftUI / UIKit | 第 9 批（`DU-186`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `20.4%`） |
| 42 | **WQGuard** (`1.3.6`) | 网络/安全工具 | 原生 Swift / UIKit | 第 9 批（`DU-186`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `43.8%`） |
| 43 | **Streamer-iOS** (`1.3.2`) | 媒体播放器 | 原生 Swift / UIKit | 第 9 批（`DU-186`/`DU-473`） | `DEVICE_RENDER_PASS` | `DU-473` 新 `ZizhanInstaller` 修复嵌套 `Libswscale.framework` `cd_ident` 后一次直装 `ok=1`，目视确认 `Select a provider`（`TMDB`/`FlixHQ`/`Akwam`/`Done`）与中文条款完整渲染 0 崩溃 |
| 44 | **Derootifier** (`1.3`) | 包转换工具 | 原生 Swift / UIKit | 第 9 批（`DU-186`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `16.9%`） |
| 45 | **Nugget** | 系统工具 | 原生 SwiftUI / UIKit | 第 9 批（`DU-186`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `37.8%`） |
| 46 | **Asspp** (`4.2.2`) | 应用管理工具 | 原生 Swift / Metal | 第 10 批（`DU-216`/`DU-473`） | `DEVICE_RENDER_PASS` | `DU-473` 修复嵌套 `libssl.framework` `cd_ident` 后一次直装 `ok=1`，目视确认中文「爱啪思道 `4.2.0`」（`主页/账户/搜索/下载/设置`）完整渲染 0 崩溃 |
| 47 | **KSign** | 签名/管理工具 | 原生 Swift / WKWebView | 第 10 批（`DU-216`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏并入桌面/Dock |
| 48 | **TrollBox16** | 多功能工具箱 | 原生 Swift / UIKit | 第 10 批（`DU-216`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `12.5%`） |
| 49 | **TrollInstallerX** (`1.0.3`) | 系统工具 | 原生 ObjC/Swift / UIKit | 第 10 批（`DU-216`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `67.8%`） |
| 50 | **misaka** (`8.2.4`) | 定制工具 | 原生 Swift / Metal + WKWebView | 第 10 批（`DU-216`） | `INSTALLED_KFD_ASSERT` | Wave C 直装 `ok=1`；`DU-335` 实锤于 `6.14 s` 主动触发 iOS 16 KFD 利用链自断言 `assert(kfd->perf.dev.fd > 0)`（非系统兼容缺陷，见 [70 款语料复盘](research/2026-12-11-flutter-impeller-and-sdk27-gaps.md)） |
| 51 | **EhPanda** (`2.7.8`) | 漫画/图册阅读器 | 原生 SwiftUI / WKWebView | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染 0 崩溃 |
| 52 | **NineAnimator** (`1.2.7`) | 开源影音播放器 | 原生 Swift / WKWebView | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认紫色欢迎页与 Continue 按钮完整渲染 |
| 53 | **Protokolle** (`1.2.0`) | 系统日志查看器 | 原生 SwiftUI / UIKit | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `67.4%`） |
| 54 | **Helium** (`3.2.5`) | 系统状态悬浮窗 | 原生 SwiftUI / UIKit | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染 0 崩溃 |
| 55 | **TrollSpeed** (`2.0.13`) | 实时网速悬浮窗 | 原生 ObjC/Swift / UIKit | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染（外区覆盖 `8.9%`） |
| 56 | **TrollFools** (`4.4-257`) | 插件管理工具 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认中英文免责声明页完整渲染 |
| 57 | **TrollApps** (`2.3`) | 开源应用目录 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`/`DU-396`） | `INSTALLED_TROLLSTORE_WAIT` | 直装 `ok=1` 且 0 崩溃存活（拿 GPU `slot 21`）；`DU-396` 实锤启动检查 `/trollstorehelper`（`NOT_TROLLSTORE_MANAGED`）并阻塞等待外网源拉取，属 TrollStore 专用客户端预期行为 |
| 58 | **AirTroller** (`1.1.1`) | 局域网探索工具 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认 `AirTroller` 标题与搜索状态页完整渲染 |
| 59 | **TrollTools** (`3.0`) | 系统定制工具箱 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `16.3%`） |
| 60 | **DynamicCowTS** (`2.0`) | 界面定制工具 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `26.6%`） |
| 61 | **ParcelPal** (`1.3.0`) | 快递/包裹追踪 | 原生 SwiftUI / WKWebView | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机正常渲染 0 崩溃 |
| 62 | **WDBRemoveThreeAppLimit** (`1.0`) | 系统实用工具 | 原生 Swift / UIKit | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | `DU-371` 复核目视确认完整渲染原生首屏按钮与文案 0 崩溃 |
| 63 | **iosdm** (`1.0`) | 下载管理器 | 原生 Swift / UIKit | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染（外区覆盖 `5.0%`） |
| 64 | **AppStorePlus** (`2.3.15`) | 版本/商店查询工具 | 原生 ObjC / UIKit | 第 13 批（`DU-291`/`DU-473`） | `DEVICE_RENDER_PASS` | `DU-473` 修复嵌套 `ASPUL13.framework` `cd_ident` 后一次直装 `ok=1`，目视确认 iPad 双栏 `AppStore++ 2.3.15-7`（`Search Installed Apps`）完整渲染 0 崩溃 |
| 65 | **Evyrest** (`0.1`) | 开发者/图标工具 | 原生 SwiftUI / UIKit | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `67.0%`） |
| 66 | **ControlConfig** (`0.1.0`) | 控制中心定制工具 | 原生 SwiftUI / UIKit | 第 14 批（`DU-311`/`DU-396`） | `INSTALLED_MDC_WAIT` | 直装 `ok=1` 且 0 崩溃存活（输出 `ControlConfig version 0.1.0 (Alpha)`）；`DU-396` 实锤启动尝试 iOS 16.1.2 MacDirtyCow `grant_full_disk_access` 与 GitHub API 更新检查，非系统缺陷 |
| 67 | **Dopamine** (`3.0.13`) | 开源系统工具 | 原生 ObjC/Swift / UIKit | 第 14 批（`DU-311`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认 `Dopamine iOS 15.0-18.7.1 (arm64)` 中文主界面完整渲染 |
| 68 | **Picasso** (`3.1`) | 主题/美化工具 | 原生 SwiftUI / UIKit | 第 14 批（`DU-311`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认暗色绿主题 `Welcome Version 3.1` 登录/导航页完整渲染 |
| 69 | **Serotonin** (`1.2.1`) | 开源系统工具 | 原生 SwiftUI / UIKit | 第 14 批（`DU-311`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `57.4%`） |
| 70 | **TrollDecrypt** (`1.2.4`) | IPA 工具 | 原生 ObjC / Universal FAT | 第 14 批（`DU-311`/`DU-473`） | `DEVICE_RENDER_PASS` | `DU-473` 经 `DU-338` 未展开 `$(PRODUCT_BUNDLE_IDENTIFIER)` 宏清洗 + `.framework` 对齐后一次直装 `ok=1`，目视确认中文「解密应用」完整列出机内已装应用与图标 0 崩溃（**达成 100/100 实机装通！**） |

### G. 第 15 批高实用纯原生开源 App（5 款 — 实机 `5/5` 直装 + **`5/5` 目视渲染 PASS**）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 71 | **winston** (`lo.cafe.winston`) | 社区阅读器 | 原生 SwiftUI / UIKit（iOS 17.0） | 第 15 批（`DU-339`/`DU-371`） | `DEVICE_RENDER_PASS` | `DU-371` 直装 `ok=1`，目视确认原生首屏完整渲染 0 崩溃 |
| 72 | **LiLite** (`com.liuliuya.PiliNative`, `1.0.71`) | 中文视频客户端 | 原生 SwiftUI / AVKit（iOS 17.0） | 第 15 批（`DU-339`/`DU-371`） | `DEVICE_RENDER_PASS` | `DU-371` 直装 `ok=1`，目视确认原生中文 B 站界面完整渲染 0 崩溃 |
| 73 | **LBox** (`Lolendor.LBox`) | 实用工具箱 | 原生 SwiftUI / UIKit（iOS 17.6） | 第 15 批（`DU-339`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生首屏渲染 0 崩溃 |
| 74 | **IPAID** (`com.shplash.ipaid`, `2.0`) | 包管理 / 分析工具 | 原生 Swift / UIKit（iOS 14.0） | 第 15 批（`DU-339`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生首屏渲染 0 崩溃 |
| 75 | **ForgeSign** (`com.forgesign.mobile`, `2.8.9`) | 签名与开发工具 | 原生 Swift / UIKit（iOS 16.0） | 第 15 批（`DU-339`/`DU-371`） | `DEVICE_RENDER_PASS` | `DU-371` 直装 `ok=1`，目视确认原生界面完整渲染 0 崩溃 |

### H. 第 16 批高实用纯原生开源 App（5 款 — 实机 `5/5` 直装 + **`5/5` 目视渲染 PASS**）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 76 | **BatteryInfo** (`com.developlab.BatteryInfo`, `1.2.2`) | 电池健康信息 | 原生 Swift / UIKit（iOS 12.2） | 第 16 批（`DU-357`/`DU-371`） | `DEVICE_RENDER_PASS` | `DU-371` 直装 `ok=1`，目视确认中文真实电池健康界面（`4500 mAh / 3450 mAh / 32.30 °C / 4.40 V`）完整渲染 |
| 77 | **Antoine** (`com.serena.Antoine`, `1.3`) | 系统日志查看器 | 原生 Swift / UIKit（iOS 13.0） | 第 16 批（`DU-357`/`DU-371`） | `DEVICE_RENDER_PASS` | `DU-371` 直装 `ok=1`，目视确认实时抓取 1,469 条系统日志完整渲染 |
| 78 | **MuffinStore** (`dev.mineek.muffinstore`, `1.3`) | 应用版本工具 | 原生 ObjC/Swift / UIKit | 第 16 批（`DU-357`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生界面渲染 0 崩溃 |
| 79 | **SuperIcons** (`com.huami.SuperIcons`, `2.1-4`) | 图标定制工具 | 原生 Swift / UIKit（iOS 14.0） | 第 16 批（`DU-357`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生界面渲染 0 崩溃 |
| 80 | **TrollNonce** (`com.opa334.trollnonce`, `1.1.2`) | 系统实用工具 | 原生 ObjC / UIKit | 第 16 批（`DU-357`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生界面渲染 0 崩溃 |

### I. 第 17 批高实用纯原生开源 App（5 款 — 实机 `5/5` 直装 + **`5/5` 目视渲染 PASS**）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 81 | **BatSign** (`app.batsign.ios`, `0.0.4`) | 签名与包管理工具 | 原生 Swift / UIKit（iOS 16.0） | 第 17 批（`DU-384`/`DU-371`） | `DEVICE_RENDER_PASS` | `DU-371` 直装 `ok=1`，目视确认原生界面完整渲染 0 崩溃 |
| 82 | **MetalHUDLauncher** (`com.wurezhwe.metalhud`, `1.5.5`) | Metal 性能 HUD 工具 | 原生 Swift / UIKit（iOS 16.0） | 第 17 批（`DU-384`/`DU-371`） | `DEVICE_RENDER_PASS` | `DU-371` 直装 `ok=1`，目视确认原生界面完整渲染 0 崩溃 |
| 83 | **iOSIL2CPPDumper** (`com.zexis.iosil2cppdumper`, `1.5.3`) | 开发者二进制工具 | 原生 Swift / UIKit（iOS 15.0） | 第 17 批（`DU-384`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生界面渲染 0 崩溃 |
| 84 | **SysExplorer** (`com.sysexplorer.SysExplorer`, `1.1.1`) | 系统文件/进程浏览器 | 原生 Swift / UIKit（iOS 15.0） | 第 17 批（`DU-384`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生界面渲染 0 崩溃 |
| 85 | **MyGoMusic** (`com.egoist.mygomusic.ios`, `0.1.24.10`) | 开源音乐播放器 | 原生 SwiftUI / AVKit（iOS 16.0） | 第 17 批（`DU-384`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 清屏复核目视确认完整原生音乐界面渲染 0 崩溃 |

### J. 第 18 批高实用纯原生开源 App（5 款 — `DU-456` + `DU-557` 实机 **`5/5` 直装成功、`5/5` 目视渲染 PASS**）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 86 | **BuildBox** (`com.mikevillarroel.buildbox`, `2.1.9`) | 构建/效率工具 | 原生 UIKit / Swift（iOS 18.0） | 第 18 批（`DU-404`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `Catalog/Compile/Sign/Signed/About` 主界面完整渲染 0 崩溃 |
| 87 | **pocket8** (`com.jevon.pocket8`, `1.6.2`) | PICO-8 游戏模拟器 | 原生 / WKWebView（iOS 15.0） | 第 18 批（`DU-404`/`DU-456`/`DU-557`） | `DEVICE_RENDER_PASS` | `DU-557`（`wave-du495-v66`）无弹窗复拍目视确认紫色像素风 `LIBRARY / 0 CARTRIDGES / Library Setup` 完整渲染 0 崩溃（**推动目视渲染突破 `90/100`**） |
| 88 | **Cluckabunga** (`com.leminlimez.Cluckabunga`, `2.2.1`) | 系统实用工具 | 原生 UIKit / Swift（iOS 16.0） | 第 18 批（`DU-404`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `Cluckabunga v2.2.1`（`Apply tweaks`/`Respring`）完整渲染 0 崩溃 |
| 89 | **TrollLock** (`org.haxi0.TrollLock`, `1.1`) | 锁屏定制工具 | 原生 UIKit / Swift（iOS 15.0） | 第 18 批（`DU-404`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `Custom Lock` 开关主界面完整渲染 0 崩溃 |
| 90 | **PurePKG** (`uwu.lrdsnow.purepkg`, `2.0.2`) | 开源包管理器 | 原生 / WKWebView（iOS 13.0，`.tipa`） | 第 18 批（`DU-404`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `Browse/Installed/Search` 与 5 个软件源完整渲染 0 崩溃 |

### K. 第 19 批高实用纯原生开源 App（5 款 — `DU-456` 实机 **`5/5` 直装成功 + `5/5` 目视渲染 PASS**）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 91 | **mdc0** (`com.34306.mdc0`, `2.0`) | 系统实用工具 | 原生 UIKit / Swift（iOS 15.0） | 第 19 批（`DU-417`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `mdc0` 彩色功能卡片（`Hide Dock`/`Transparent Noti` 等）完整渲染 0 崩溃 |
| 92 | **PakePlus** (`com.xiaoshen.pakeplus.ios`, `0.0.1`) | 网页应用容器 | 原生 WKWebView / Swift（iOS 15.6） | 第 19 批（`DU-417`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `WKWebView` 实载完整中文网页内容渲染 0 崩溃 |
| 93 | **DLiPA** (`com.ahmedbafkir.dlipa`, `1.4`) | IPA 下载与管理工具 | 原生 UIKit / Swift（iOS 13.0） | 第 19 批（`DU-417`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认中文底栏（`搜索/下载/账号/设置`）完整渲染 0 崩溃 |
| 94 | **appdb** (`it.ned.appdb-ios`, `1.1.6`) | 应用商店客户端 | 原生 Metal + WKWebView（iOS 12.0） | 第 19 批（`DU-417`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `Featured/Categories/Search/Downloads/Settings/Updates` 完整渲染 0 崩溃 |
| 95 | **Whitelist** (`ca.bomberfish.Whitelist`, `1.1.0`) | 系统配置工具 | 原生 UIKit / Swift（iOS 15.0） | 第 19 批（`DU-417`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `Whitelist 1.1.0` 多开关与 `Apply` 界面完整渲染 0 崩溃 |

### L. 第 20 批高实用纯原生开源 App（5 款 — `DU-456` 实机 **`5/5` 直装成功、`3/5` 目视渲染 PASS**，**96/100 实机装通**）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 96 | **Crest** (`com.johndie.crest`, `1.1.9`) | 无损音乐播放器 | 原生 Swift / Metal（iOS 15.0） | 第 20 批（`DU-437`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `CREST` 引导页（`Files`/`Wi-Fi Transfer`/`Bit-Perfect`/`Continue`）完整渲染 0 崩溃 |
| 97 | **ESign** (`p3.xyz.yyyue.esign`, `5.0.2`) | 中文签名与文件管理 | 原生 ObjC / WKWebView（iOS 11.0） | 第 20 批（`DU-437`/`DU-456`） | `INSTALLED_SELF_EXIT` | `DU-456` 直装 `ok=1`；冷启 332 ms 后自身主动调用 `exit(0)`（零内核崩溃，商业闭源包防重签自检定界） |
| 98 | **OVinfoPro** (`nl.ovapi.ios.ovinfo`, `2.0.3`) | 实时公交/出行查询 | 原生 UIKit / WKWebView（iOS 10.0） | 第 20 批（`DU-437`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认 `Nearby/Favorites/Recents/Line/Map` 导航栏完整渲染 0 崩溃 |
| 99 | **ExtractApp** (`com.developlab.ExtractApp`, `1.2.3`) | IPA 提取工具 | 原生 Swift / UIKit（iOS 12.2，`.tipa`） | 第 20 批（`DU-437`/`DU-456`） | `DEVICE_RENDER_PASS` | `DU-456` 直装 `ok=1`，目视确认中文 `App列表` 成功枚举机内已装应用（小红书/B 站/Kumone/SenPlayer/微信等）与图标 0 崩溃 |
| 100 | **TrollStoreRemoteHelper** (`chaoge.TrollStoreRemoteHelper`, `1.4.1`) | 局域网远程管理工具 | 原生 ObjC/Swift / UIKit（iOS 10.0，`.tipa`） | 第 20 批（`DU-437`/`DU-456`/`DU-557`） | `INSTALLED_TROLLSTORE_WAIT` | `DU-456` 直装 `ok=1`；`DU-557` 复核 0 崩溃存活（完成 `native-metal` 初始化后受非越狱 `posix_spawn EPERM` 限制停留暗屏，属 TrollStore 专用工具边界） |

---

## 三、预检自动拦截示例与避坑建议

升级后的 `tools/zizhan/mac/zizhan-ipa-compat.py preflight --report-zh` 会在上机前自动识别以下 8 类高风险特征：

1. **Flutter 3.29+ / Impeller 框架（`Flutter.framework`）**：直接标红提示上游 Turnip `NBDevice` 缺失 Apple GPU Family tile-shader 扩展，推荐选择同类纯原生 Swift/ObjC 替代品。
2. **最低系统版本高于 `18.7`**：例如 `EhPanda 3.1.0`（声明 `MinimumOSVersion=27.0`）会被直接分级拦截为 `F` 级。
3. **未签名或坏片 FAT Mach-O 依赖**：例如含未签名 Universal `WebRTC.framework` 的候选包会在预检阶段标记风险。
4. **未弱化第三方注入 dylib**（`zds` / `Substrate` / `ElleKit` 等）：提前告警可能引发 `dyld` 缺失或 `kGUARD_EXC_MOD_REFS`，提醒清理或弱化引用。
5. **主程序或 `.appex` 扩展 `cd_ident != CFBundleIdentifier`**：提前标注将由 `ZizhanInstaller` v2 的 `zizhan_ipa_ident_mismatch()` 在安装时自动对齐。
6. **缺失内嵌的强链接 `@rpath/*.dylib`（`WARN_MISSING_RPATH_DYLIB`）**：例如 `SameBoy` 强链接 `@rpath/libswiftCoreMedia.dylib` 但包内 `Frameworks/` 为空，避免上机后 `dyld` 早退。
7. **超高编译 SDK 且空 `Frameworks/`（`WARN_HIGH_SDK_NO_FRAMEWORKS`）**：解析 `LC_BUILD_VERSION` / `LC_VERSION_MIN_IPHONEOS`，对 `sdk >= 26.0` 且无内嵌框架的候选包提前发出跨 SDK 符号风险提示。
8. **Xcode 16 Debug 预览包缺失 `*.debug.dylib`（`WARN_XCODE16_DEBUG_DYLIB`，`C_HIGH_RISK`）**：如 `Geranium-1.1.4.tipa` 误打包 Debug 构建强链接 `@rpath/Geranium.debug.dylib`，预检直接降为 C 级拦截，避免白跑上机流程。

---

## 四、最新主机侧修复进展（`HOST_VERIFIED`，待实机复测）

以下修复已完成主机单测与实包改写验证，尚未计入上方实机 `90/100` 渲染通过数：

| 任务 | 修复内容 | 验证范围 | 证据状态 | 下一步 |
| --- | --- | --- | --- | --- |
| `UAT-54` | `sdk 27.1` 缺 `@rpath/libswift*.dylib` 时自动原地注入 `/usr/lib/swift` `LC_RPATH` 并 4K 重签 | `zizhan-ipa-compat.py` + `zizhan-ipa-install18.h` + `ZizhanInstaller.m`；`SameBoy` 实包 `otool -l` / `codesign -dv` 通过 | `HOST_VERIFIED` | 下轮静音波次实机复测 `SameBoy` |
| `UAT-55` | 剖析 4 款 Flutter 应用并区分 Skia 存活；新增 `repack --disable-impeller` 写入 `FLTEnableImpeller=false` | `Anx-Reader`/`Kazumi`/`PiliPlus` 确认剥离 Skia；`kobi` 保留 Skia 并改写验证 | `HOST_VERIFIED` | 下轮静音波次实机复测重打包 `kobi` |
| `UAT-58` | `ZizhanInstaller` v2 加固：解包前 ZIP64 EOCD 与 `2.5x + 128 MiB` 余量预检、跳过 `Watch/`、嵌套包递归重签与畸形包防护 | `ipa-install18.py`（含 2048 轮 ASan+UBSan 模糊测试 0 崩溃）与 `zizhan-ipa-compat.py` | `HOST_VERIFIED` | 随下次安装器发版上机复验 |
