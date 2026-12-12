# 第三方 App 70 款实机语料深度复盘：Flutter 3.29+/Impeller、Xcode 27 SDK 与非兼容边界研究（DU-335/336/337）

- **日期**：2026-12-11（UTC+8）
- **适用分支**：`wip/2026-12-06-fix-cb-cm-wifi`（基于 `iPadOS 18.7.10 / 22H374`，Adreno 730 Turnip + Metal2Vulkan）
- **实机语料规模**：70 款真实脱壳/开源第三方与基础设施 IPA/TIPA（其中 **66 款已实机直装**、**57 款实机冷启渲染 `DEVICE_RENDER_PASS`**、4 款嵌套 `.framework` 签名失配已在 `ZizhanInstaller.m` 修复待复测）

---

## 一、70 款实机语料框架与编译 SDK 实测分布（DU-337）

对 70 款真实 IPA/TIPA 主二进制的 `LC_LOAD_DYLIB` / `LC_LOAD_WEAK_DYLIB` 与 `LC_BUILD_VERSION` 离线全量扫描结果如下：

1. **高频强链接框架覆盖度（100% 存在于 `22H374` DSC 并正常加载）**：
   - 基础与 UI：`CoreFoundation`（68）、`Foundation`（67）、`UIKit`（64）、`CoreGraphics`（59）、`Combine`（44）、`SwiftUI`（43 强 + 4 弱）、`QuartzCore`（42）；
   - 多媒体与图形：`CoreImage`（33）、`ImageIO`（32）、`AVFoundation`（32）、`WebKit`（25 强 + 1 弱）、`Photos`（23）、`AVFAudio`（23）、`AudioToolbox`（18）、`Metal`（17）；
   - 系统服务与现代框架：`Security`（38）、`CoreServices`（33）、`UserNotifications`（24）、`CoreLocation`（19）、`CryptoKit`（18 强 + 2 弱）、`SystemConfiguration`（18）、`LocalAuthentication`（10）、`Network`（7 强 + 2 弱）、`StoreKit`（7 强 + 1 弱）、`WidgetKit`（4）、`ActivityKit`（3 强 + 1 弱）、`CloudKit`（2）、`Vision`（2）、`ARKit`（2）、`CoreHaptics`（1 强 + 2 弱）、`CoreML`（1）、`VisionKit`（2 弱）、`TipKit`（2 弱）。
2. **编译 SDK 分布**：
   - 70 款语料中有 **32 款（45.7%）** 使用 Xcode 26.x / 27.x SDK 构建（`27.2.0`: 9、`26.2.0`: 8、`26.5.0`: 8、`27.1.0`: 7），其余主要分布在 `16.2`–`18.1`；
   - **关键结论**：只要应用未对仅在更高版本 DSC 才引入的 `@rpath/libswift*.dylib` 产生强链接依赖，Xcode 26/27 SDK 构建的纯原生 SwiftUI/UIKit 应用在 `22H374` 上依然高度兼容。

---

## 二、已定界的 4 类非兼容 / 早退根因与工程对策

| 类别 | 实测代表 App | 精确现象与根因 | 是否属系统通用缺口 | 当前工程对策 |
| --- | --- | --- | --- | --- |
| **1. 嵌套 `.framework` `cd_ident` 失配** | `Streamer-iOS` / `Asspp` / `AppStorePlus` / `TrollDecrypt`（4 款） | Wave C `installd` 拒装：`Frameworks/*.framework` 二进制 `CodeDirectory.ident`（如 `arm64-apple`、`ASPUL13`）与 `Info.plist` `CFBundleIdentifier` 不一致 | **是（安装器补签范围）** | **已根治**：`ZizhanInstaller.m` `sign_nested_bundles_recursive()` 已将 `.framework` 纳入 `reqExtId` 强制对齐（`fix-phase15-v62-64g` 整盘回读 PASS，下轮 Wave B2 复测直装） |
| **2. Flutter 3.29+ / Impeller 渲染引擎** | `Anx-Reader` / `Kazumi` / `PiliPlus` / `kobi`（4 款） | 直装成功，前台启动约 `3.3 s` 后 `SIGABRT`；Impeller Metal 后端初始化查询 `MTLDevice supportsFamily:MTLGPUFamilyApple*`、tile-shader / raster-order-groups 与特定纹理格式能力，上游 Turnip `NBDevice`（Adreno 730 Vulkan->Metal 映射层）暂未实现完整 Apple TBDR tile-memory 语义 | **属上游 GPU/Metal 桥接能力边界** | 1) `zizhan-ipa-compat.py` 自动识别 `Flutter.framework` 并标 **C 级高风险**，引导选择同类纯原生 Swift/ObjC 替代品；2) 长期需在上游 `Metal2Vulkan` / Turnip `NBDevice` 补齐 `supportsFamily:` 与 framebuffer fetch / tile shader 模拟（不在设备层盲目伪造特性位，防止渲染花屏或 GPU 挂死） |
| **3. Xcode 27 SDK 强链接缺失 Swift 运行时** | `SameBoy`（`1.0.5`，1 款） | 直装成功但冷启秒退 `SIGABRT`；`DU-275` 实锤主二进制以 `SDK 27.1.0` 硬链接 `@rpath/libswiftCoreMedia.dylib`，而 `22H374` DSC 不含该 Swift 并发/媒体桥接库且包内 `Frameworks/` 为空 | **属高版本 SDK 向后兼容边界** | `zizhan-ipa-compat.py` 已上线 `WARN_MISSING_RPATH_DYLIB` 与 `WARN_HIGH_SDK_NO_FRAMEWORKS`（`sdk >= 26.0` 且 `Frameworks/` 为空），上机前即可自动预警；用户侧优先选用 `SDK <= 18.x` 或自含 `Frameworks/` 的发行版 |
| **4. 依赖旧版内核漏洞的自断言工具** | `misaka`（`8.2.4`，1 款，**DU-335**） | Wave C 直装 `ok=1`，完成 UIKit/WebKit/通知初始化后于 `6.14 s` 主动 `SIGABRT`；klog 精确记录：`[puaf_init]: method_name = landa` → `Assertion failed: (kfd->perf.dev.fd > 0), function perf_init, file perf.h, line 87.` | **非系统兼容缺陷** | `misaka` 在启动时无条件触发针对 iOS 16 的 KFD 内核利用链；Darwin 24（iPadOS 18.7.10）已修复该漏洞面导致其自断言退出，属预期安全行为，无需也不应做绕过垫片 |

---

## 三、对日常主力机生态维护的指导原则

1. **优先纯原生 Swift/ObjC 生态**：70 款真实语料验证表明，零 Flutter、无强链接缺失 `@rpath`、无旧内核漏洞自断言的纯原生第三方 App 在 MIX Fold 2 上冷启渲染成功率极高（已达 **57 款实机渲染 PASS**，含 **5/5 中文主流商业 App**）。
2. **安装前静态预检拦截**：使用 `python3 tools/zizhan/mac/zizhan-ipa-compat.py preflight --batch-dir <dir> --report-zh` 一次性检出 `Flutter.framework`、`MinimumOSVersion > 18.7`、`WARN_MISSING_RPATH_DYLIB`、`WARN_HIGH_SDK_NO_FRAMEWORKS`、`Bundle ID` 冲突与嵌套 `.framework` 签名风险。
3. **不伪造缺失的 GPU 硬件特性**：对于 Impeller 等依赖 Apple TBDR tile shader 的引擎，保持诚实能力声明，待上游 Metal2Vulkan/Turnip 层具备真实实现后再评估解封。
