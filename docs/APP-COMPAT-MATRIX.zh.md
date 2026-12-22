# 第三方 App 实机兼容总表（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

本表汇总 `UniXNU-zizhan` 截至 **2026-12-23** 累计验证的 **130 款第三方 / 用户态应用**。已达成 `130/130` 款实机直装成功（`MIInstallerClient ok=1`，100%），其中 **118 款（90.8%）实机冷启渲染 `DEVICE_RENDER_PASS`**（含 5/5 中文主流商业 App、3/3 自研设施 App 与 110 款开源应用）。其余 12 款均已装通并定界：4 款属 Flutter 3.29+ / Impeller 引擎边界（`INSTALLED_IMPELLER_LIMIT`）、5 款属越狱 / 防重签自检 / 非越狱等待边界（`INSTALLED_*`）、3 款在 `UAT-56` 中自身进程触发崩溃（`INSTALLED_CRASH`）。

- 相关侧载原理与排障流程见 [SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)。
- 日常主力机就绪度总览见 [DAILY-USE-READINESS-SUMMARY.zh.md](DAILY-USE-READINESS-SUMMARY.zh.md)。
- 核心驱动与用户态修复索引见 [COMPAT-FIXES-INDEX.zh.md](COMPAT-FIXES-INDEX.zh.md)。
- 81 款实机里程碑与图形栈三真因复盘见 [2026-12-11-photos-gpu-window-oom-and-85apps.md](research/2026-12-11-photos-gpu-window-oom-and-85apps.md)。
- Flutter 3.29+ / Impeller 四款应用根因剖析与回退边界见 [2026-12-21-flutter-impeller-compat-forensics.md](research/2026-12-21-flutter-impeller-compat-forensics.md)。
- 原生系统 App（18/18 含 `Photos` / `Camera` / `Safari` / `Files` / `Settings` / `Maps` / `Notes` 等）均已实机通测，进度记录见 [docs/progress/STATUS.md](progress/STATUS.md)。

---

## 一、总览统计

### 1.1 状态统计

| 维度 | 数量 | 说明 |
| --- | ---: | --- |
| **总计** | **130 款** | 5 款中文商业 App + 3 款自研设施 App + 122 款开源日用/工具/浏览器/影音/模拟器/游戏引擎 App（第 1–26 批） |
| **实机已安装（`MIInstallerClient ok=1`）** | **130 款（100%）** | 原 100 款 + `UAT-56`（第 21–26 批）30 款新开源 4K IPA 经 `:8088` 一次直装 `30/30` 全部 `ok=1` |
| **实机冷启渲染 PASS（`DEVICE_RENDER_PASS`）** | **118 款（90.8%）** | 原 91 款 + `UAT-56` 新增 27 款：25 款自身时间窗 0 崩溃且首屏/二级页非黑，外加 `Prisim Browser` 与 `Monal` 自身进程 0 崩溃且首屏/二级页目视渲染正常（已剥离前序 `Reynard Browser` 后台 Helper 延迟退出） |
| **已知渲染引擎边界（`INSTALLED_IMPELLER_LIMIT`）** | **4 款（3.1%）** | `Anx-Reader` / `Kazumi` / `PiliPlus` / `kobi`（前 3 款已剥离 Skia；`UAT-55` 重打包 `kobi` 设 `FLTEnableImpeller=false` 后运行 `3.58 s` 仍触发 Flutter 运行时 `SIGABRT`） |
| **已知越狱 / 防重签早退 / 非越狱等待（`INSTALLED_*`）** | **5 款（3.8%）** | `misaka`（`INSTALLED_KFD_ASSERT`）；`TrollApps` / `TrollStoreRemoteHelper`（`INSTALLED_TROLLSTORE_WAIT`）；`ControlConfig`（`INSTALLED_MDC_WAIT`）；`ESign`（`INSTALLED_SELF_EXIT`） |
| **实机运行时自身进程崩溃（`INSTALLED_CRASH`）** | **3 款（2.3%）** | `UAT-56` 自身进程实测崩溃：`Reynard Browser`（Gecko Helper 子进程 `SIGSEGV`）、`Firebird Emu`（Qt OpenGL 上下文创建失败 `SIGABRT`）、`Flappy Bird`（SpriteKit/Metal `OutOfMemory(Device)` `SIGABRT`） |

### 1.2 分类统计

| 功能分类 | 总数 | 实机装通 | 渲染 PASS | 未达 PASS 明细 |
| --- | ---: | ---: | ---: | --- |
| 中文主流商业 App | 5 | 5 | 5（100.0%） | 全通 |
| 自研日常基础设施 | 3 | 3 | 3（100.0%） | 全通 |
| 影音与媒体播放 | 11 | 11 | 9（81.8%） | `Kazumi`、`PiliPlus`（`INSTALLED_IMPELLER_LIMIT`） |
| 阅读、浏览与日常应用 | 14 | 14 | 11（78.6%） | `Anx-Reader`、`kobi`（`INSTALLED_IMPELLER_LIMIT`）；`Reynard Browser`（`INSTALLED_CRASH`） |
| 模拟器与游戏引擎 | 19 | 19 | 17（89.5%） | `Firebird Emu`、`Flappy Bird`（`INSTALLED_CRASH`） |
| 侧载、包管理与商店 | 25 | 25 | 23（92.0%） | `TrollApps`（`INSTALLED_TROLLSTORE_WAIT`）；`ESign`（`INSTALLED_SELF_EXIT`） |
| 系统定制、网络与开发工具 | 53 | 53 | 50（94.3%） | `misaka`（`INSTALLED_KFD_ASSERT`）；`ControlConfig`（`INSTALLED_MDC_WAIT`）；`TrollStoreRemoteHelper`（`INSTALLED_TROLLSTORE_WAIT`） |
| **合计** | **130** | **130** | **118（90.8%）** | **12 款已装定界** |

### 1.3 批次汇总

| 批次区间 | 编号范围 | 总数 | 实机装通 | 渲染 PASS |
| --- | --- | ---: | ---: | ---: |
| A. 首批中文主流商业 App | `#1`–`#5` | 5 | 5 | 5（100.0%） |
| B. 自研日常基础设施 | `#6`–`#8` | 3 | 3 | 3（100.0%） |
| C. 第 1–3 批开源工具与播放器 | `#9`–`#20` | 12 | 12 | 12（100.0%） |
| D. 第 4 批开源 App（含 4 款 Flutter） | `#21`–`#25` | 5 | 5 | 1（20.0%） |
| E. 第 5–7 批纯原生开源 App | `#26`–`#36` | 11 | 11 | 11（100.0%） |
| F. 第 8–14 批纯原生开源 App | `#37`–`#70` | 34 | 34 | 31（91.2%） |
| G–L. 第 15–20 批纯原生开源 App | `#71`–`#100` | 30 | 30 | 28（93.3%） |
| M–R. 第 21–26 批开源 App（`UAT-56`） | `#101`–`#130` | 30 | 30 | 27（90.0%） |
| **总计** | **`#1`–`#130`** | **130** | **130** | **118（90.8%）** |

---

## 二、130 款应用兼容总表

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
| 25 | **kobi** | 漫画阅读器 | **Flutter（保留 Skia）/ Impeller** | 第 4 批（`DU-89`/`DU-109`/`UAT-55`） | `INSTALLED_IMPELLER_LIMIT` | 实机写入 `FLTEnableImpeller=false` 重打包直装后，越过 Metal 初始化运行 `3.58 s` 仍触发 Flutter 运行时 `SIGABRT`，维持诚实引擎边界 |

### E. 第 5–7 批纯原生开源 App（11 款 — 11/11 实机安装 + 11/11 渲染 PASS）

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
| 36 | **SameBoy** | GB/GBC 模拟器 | 原生 C/ObjC + UIKit | 第 7 批（`DU-151`/`DU-275`/`UAT-54`） | `DEVICE_RENDER_PASS` | Phase 105 `UAT-54` 自动注入 `/usr/lib/swift` `LC_RPATH` 并 4K 重签后经 `:8088` 直装冷启，进入 Game Boy 主界面并点开菜单（`mean_abs_diff=58.05`，`0` 崩溃），推动实机渲染升至 `91/100` |

### F. 第 8–14 批纯原生开源 App（34 款 — Wave C + `DU-473` 实机 `34/34` 直装成功、`31/34` 渲染 PASS）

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
| 50 | **misaka** (`8.2.4`) | 定制工具 | 原生 Swift / Metal + WKWebView | 第 10 批（`DU-216`） | `INSTALLED_KFD_ASSERT` | Wave C 直装 `ok=1`；`DU-335` 确认于 `6.14 s` 主动触发 iOS 16 KFD 利用链自断言 `assert(kfd->perf.dev.fd > 0)`（非系统兼容缺陷，见 [70 款语料复盘](research/2026-12-11-flutter-impeller-and-sdk27-gaps.md)） |
| 51 | **EhPanda** (`2.7.8`) | 漫画/图册阅读器 | 原生 SwiftUI / WKWebView | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染 0 崩溃 |
| 52 | **NineAnimator** (`1.2.7`) | 开源影音播放器 | 原生 Swift / WKWebView | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认紫色欢迎页与 Continue 按钮完整渲染 |
| 53 | **Protokolle** (`1.2.0`) | 系统日志查看器 | 原生 SwiftUI / UIKit | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `67.4%`） |
| 54 | **Helium** (`3.2.5`) | 系统状态悬浮窗 | 原生 SwiftUI / UIKit | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染 0 崩溃 |
| 55 | **TrollSpeed** (`2.0.13`) | 实时网速悬浮窗 | 原生 ObjC/Swift / UIKit | 第 11 批（`DU-255`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染（外区覆盖 `8.9%`） |
| 56 | **TrollFools** (`4.4-257`) | 插件管理工具 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认中英文免责声明页完整渲染 |
| 57 | **TrollApps** (`2.3`) | 开源应用目录 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`/`DU-396`） | `INSTALLED_TROLLSTORE_WAIT` | 直装 `ok=1` 且 0 崩溃存活（拿 GPU `slot 21`）；`DU-396` 确认启动检查 `/trollstorehelper`（`NOT_TROLLSTORE_MANAGED`）并阻塞等待外网源拉取，属 TrollStore 专用客户端预期行为 |
| 58 | **AirTroller** (`1.1.1`) | 局域网探索工具 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，目视确认 `AirTroller` 标题与搜索状态页完整渲染 |
| 59 | **TrollTools** (`3.0`) | 系统定制工具箱 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `16.3%`） |
| 60 | **DynamicCowTS** (`2.0`) | 界面定制工具 | 原生 SwiftUI / UIKit | 第 12 批（`DU-271`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `26.6%`） |
| 61 | **ParcelPal** (`1.3.0`) | 快递/包裹追踪 | 原生 SwiftUI / WKWebView | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机正常渲染 0 崩溃 |
| 62 | **WDBRemoveThreeAppLimit** (`1.0`) | 系统实用工具 | 原生 Swift / UIKit | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | `DU-371` 复核目视确认完整渲染原生首屏按钮与文案 0 崩溃 |
| 63 | **iosdm** (`1.0`) | 下载管理器 | 原生 Swift / UIKit | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机首屏正常渲染（外区覆盖 `5.0%`） |
| 64 | **AppStorePlus** (`2.3.15`) | 版本/商店查询工具 | 原生 ObjC / UIKit | 第 13 批（`DU-291`/`DU-473`） | `DEVICE_RENDER_PASS` | `DU-473` 修复嵌套 `ASPUL13.framework` `cd_ident` 后一次直装 `ok=1`，目视确认 iPad 双栏 `AppStore++ 2.3.15-7`（`Search Installed Apps`）完整渲染 0 崩溃 |
| 65 | **Evyrest** (`0.1`) | 开发者/图标工具 | 原生 SwiftUI / UIKit | 第 13 批（`DU-291`） | `DEVICE_RENDER_PASS` | Wave C 直装 `ok=1`，实机完整渲染首屏（外区覆盖 `67.0%`） |
| 66 | **ControlConfig** (`0.1.0`) | 控制中心定制工具 | 原生 SwiftUI / UIKit | 第 14 批（`DU-311`/`DU-396`） | `INSTALLED_MDC_WAIT` | 直装 `ok=1` 且 0 崩溃存活（输出 `ControlConfig version 0.1.0 (Alpha)`）；`DU-396` 确认启动尝试 iOS 16.1.2 MacDirtyCow `grant_full_disk_access` 与 GitHub API 更新检查，非系统缺陷 |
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

### M. 第 21 批开源浏览与通讯 App（5 款 — `UAT-56` 实机 `5/5` 直装成功、`4/5` 渲染 PASS、`1/5` 子进程崩溃）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 101 | **Legado（小浣熊阅读）** (`com.epiboly.legado`, `0.1.26`) | 电子书/小说阅读器 | 原生 SwiftUI / Metal + WKWebView（iOS 15.0） | 第 21 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 102 | **Onion Browser** (`com.miketigas.OnionBrowser`, `3.5.0`) | 隐私浏览器 | 原生 Swift / WKWebView（iOS 15.0） | 第 21 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 103 | **Reynard Browser** (`com.minh-ton.Reynard`, `0.25.1`) | Gecko 引擎浏览器 | 原生 Swift / Gecko + Metal（iOS 13.0） | 第 21 批（`UAT-56`） | `INSTALLED_CRASH` | 注入 `/usr/lib/swift` `LC_RPATH` 后 `:8088` 直装 `ok=1`，首屏与二级页非黑，但后台子进程 `com.minh-ton.Reynard.Helper.*` 连续触发 `SIGSEGV`（本窗 4 次 + 后台延迟退出 3 次，`FAIL_CRASH`） |
| 104 | **Prisim Browser** (`com.alzaden.prisim`, `1.0.5`) | 隐私广告拦截浏览器 | 原生 Swift / WKWebView（iOS 15.0） | 第 21 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，首屏与二级页实机渲染正常、自身进程 0 崩溃（同波前序 Reynard 后台 Helper 延迟退出已剥离） |
| 105 | **Monal** (`G7YU7X7KRJ.SworIM`, `6.4.24`) | 开源 XMPP 即时通讯 | 原生 ObjC/Swift / UIKit + WKWebView（iOS 14.0） | 第 21 批（`UAT-56`） | `DEVICE_RENDER_PASS` | 注入 `/usr/lib/swift` `LC_RPATH` 后 `:8088` 直装 `ok=1`，首屏与二级页实机渲染正常、自身进程 0 崩溃（同波前序 Reynard 后台 Helper 延迟退出已剥离） |

### N. 第 22 批开源影音与远程桌面 App（5 款 — `UAT-56` 实机 `5/5` 直装成功、`5/5` 渲染 PASS）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 106 | **Audion** (`com.audionplayer.audion`, `1.6.3`) | 本地音乐播放器 | 原生 Rust / WKWebView + Metal（iOS 14.0） | 第 22 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 107 | **OpenSpot** (`com.devx.openspot`, `3.1.5`) | 开源音乐播放器 | ReactNative / WKWebView（iOS 15.1） | 第 22 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 108 | **Moonlight** (`com.moonlight-stream.Moonlight`, `0.9.2`) | 局域网串流客户端 | 原生 ObjC / UIKit（iOS 8.0） | 第 22 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 109 | **OpenParsec** (`com.aigch.OpenParsec`, `2.0.0`) | 开源远程桌面客户端 | 原生 Swift / Metal（iOS 15.0） | 第 22 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 110 | **TwinDesk** (`com.twindesk.ios`, `3.3.5`) | 跨设备桌面协同 | WKWebView / Swift（iOS 16.0） | 第 22 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |

### O. 第 23 批开源效率与系统工具 App（5 款 — `UAT-56` 实机 `5/5` 直装成功、`4/5` 渲染 PASS、`1/5` 启动崩溃）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 111 | **Firebird Emu** (`com.adriweb.firebird-emu`, `1.5`) | TI-Nspire 科学计算器 | 原生 C++ / Qt + Metal（iOS 12.0） | 第 23 批（`UAT-56`） | `INSTALLED_CRASH` | `:8088` 直装 `ok=1`；冷启运行 `2.64 s` 时 Qt 报 OpenGL 2.0 上下文创建失败后主进程触发 `SIGABRT`（`FAIL_CRASH`） |
| 112 | **LegacyPadDisplay** (`com.example.legacypaddisplay`, `0.1.0`) | iPad 无线副屏工具 | 原生 Swift / Metal（iOS 12.0） | 第 23 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 113 | **OldOS** (`com.zurac.BudgetBuddy`, `1.0`) | 经典多合一工具套件 | 原生 SwiftUI / WKWebView（iOS 16.0） | 第 23 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 114 | **XPatcher** (`com.wh0ba.xpatcher`, `2.2`) | 二进制文件补丁工具 | 原生 C/ObjC / UIKit（iOS 9.0） | 第 23 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 115 | **OpenUU** (`ren.onekb.openuu`, `0.13.0`) | 开源网络辅助工具 | 原生 Swift / UIKit（iOS 17.0） | 第 23 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |

### P. 第 24 批开源复古电脑与街机模拟器 App（5 款 — `UAT-56` 实机 `5/5` 直装成功、`5/5` 渲染 PASS）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 116 | **MAME4iOS** (`com.example.mame4ios`, `2022.5`) | 街机模拟器 | 原生 C/ObjC / Metal（iOS 13.4） | 第 24 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 117 | **iDOS 2** (`com.litchie.idosgames`, `2.1`) | DOSBox 模拟器 | 原生 C/ObjC / UIKit（iOS 9.0） | 第 24 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 118 | **Mini vMac** (`net.namedfork.minivmac`, `2.6`) | 经典 Mac 模拟器 | 原生 C/ObjC / UIKit（iOS 13.4） | 第 24 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 119 | **Ready** (`at.spiderlab.c64`, `1.6.1`) | C64 复古电脑模拟器 | 原生 C/ObjC / UIKit（iOS 13.4） | 第 24 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 120 | **ActiveGS** (`com.yoshisuga.activeGS`, `2021.9`) | Apple II/IIgs 模拟器 | 原生 C++/ObjC / UIKit（iOS 13.0） | 第 24 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |

### Q. 第 25 批开源游戏与 3D 引擎 App（5 款 — `UAT-56` 实机 `5/5` 直装成功、`4/5` 渲染 PASS、`1/5` 启动崩溃）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 121 | **DevilutionX** (`com.diasurgical.devilutionx`, `1.5.5`) | 开源动作 RPG 引擎 | 原生 C++ / SDL + Metal | 第 25 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 122 | **VCMI** (`eu.vcmi.vcmiclient`, `1.7.5`) | 开源策略游戏引擎 | 原生 C++ / SDL + Metal（iOS 12.0） | 第 25 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`（含 26 个嵌套 4K 重签对象），冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 123 | **Xash3D FWGS** (`su.xash.engine`, `1.0`) | 开源 FPS 游戏引擎 | 原生 C / SDL（iOS 11.0） | 第 25 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 124 | **Flappy Bird** (`org.brandonplank.flappybird`, `4.5`) | 开源 Swift 休闲游戏 | 原生 Swift / SpriteKit（iOS 16.0） | 第 25 批（`UAT-56`） | `INSTALLED_CRASH` | `:8088` 直装 `ok=1`；冷启运行 `2.85 s` 时 SpriteKit/Metal 报 `surface import refused: no-copy buffer: OutOfMemory(Device)` 后主进程触发 `SIGABRT`（`FAIL_CRASH`） |
| 125 | **JSRF Unleashed** (`com.jumatt.jsrf-unleashed`, `0.6.10`) | 开源 3D 动作游戏引擎 | 原生 C / Metal（iOS 15.0） | 第 25 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |

### R. 第 26 批开源模拟器与软件源商店 App（5 款 — `UAT-56` 实机 `5/5` 直装成功、`5/5` 渲染 PASS）

| # | 应用名称 | 分类 | 技术栈 / 架构 | 批次 | 当前状态 | 实机验证结论与备注 |
| ---: | --- | --- | --- | --- | --- | --- |
| 126 | **DukeX** (`com.mafty.dukex`, `1.0.2`) | 开源主机模拟器 | 原生 C/Swift / Metal（iOS 16.0） | 第 26 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 127 | **AltLoad** (`com.mirazbakis.altload`, `2.9.0`) | 开源安装助手 | 原生 Swift / UIKit（iOS 17.4） | 第 26 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 128 | **iPadn** (`app.local.iPadn`, `2.3.5`) | 开源 IPA 下载工具 | 原生 Swift / WKWebView（iOS 16.0） | 第 26 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 129 | **ryP0** (`com.ry0.ryP0`, `2.3.2`) | 开源应用软件源目录 | 原生 SwiftUI / UIKit（iOS 17.0） | 第 26 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |
| 130 | **spanani Store** (`de.spanani.store`, `0.15.0`) | 开源应用商店客户端 | 原生 Swift / UIKit（iOS 17.0） | 第 26 批（`UAT-56`） | `DEVICE_RENDER_PASS` | `:8088` 直装 `ok=1`，冷启首屏与二级页非黑渲染正常（0 崩溃） |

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

## 四、近期修复与实机复测进展

以下汇总近期四项侧载与兼容验证进展：

| 任务 | 修复 / 验证内容 | 验证范围 | 证据状态 | 下一步 |
| --- | --- | --- | --- | --- |
| `UAT-54` | `sdk 27.1` 缺 `@rpath/libswift*.dylib` 时自动原地注入 `/usr/lib/swift` `LC_RPATH` 并 4K 重签 | `SameBoy` 经 `:8088` 实机直装进入主界面并点开菜单（`mean_abs_diff=58.05`，`0` 崩溃），计入原 `91/100` | `DEVICE_VERIFIED` | 已结项 |
| `UAT-55` | 剖析 4 款 Flutter 应用并新增 `repack --disable-impeller` 写入 `FLTEnableImpeller=false` | `kobi` 实机直装越过 Metal 初始化运行 `3.58 s` 触发 Flutter 运行时 `SIGABRT` | `DEVICE_VERIFIED` | 维持 4 款引擎边界 |
| `UAT-56` | 第 21–26 批 30 款新开源 4K IPA 实机批量直装、首屏/二级页截屏与崩溃归因 | `30/30` 装通、`60/60` 截屏非黑、`27/30` 渲染 `DEVICE_RENDER_PASS`、`3/30` 自身进程崩溃（`INSTALLED_CRASH`）；内核红线 `0/13`、GPU BO 池峰值 `693/1536 MiB`（`0` 回退 / `0` 槽拒绝 / `0` SMMU 故障）；累计升至 `130/130` 装通、`118/130`（`90.8%`）渲染 PASS | `DEVICE_VERIFIED` | 跟踪 3 款崩溃原因（Gecko Helper / Qt GL / SpriteKit OOM） |
| `UAT-58` | `ZizhanInstaller` v2 加固：解包前 ZIP64 EOCD 与 `2.5x + 128 MiB` 余量预检、跳过 `Watch/`、嵌套包递归重签与畸形包防护 | `ipa-install18.py`（含 2048 轮 ASan+UBSan 模糊测试 0 崩溃）与 `zizhan-ipa-compat.py` | `HOST_VERIFIED` | 随下次安装器发版上机复验 |
