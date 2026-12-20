# Flutter 3.29+ / Impeller 四款应用 SIGABRT 根因剖析与回退边界（UAT-55）

- 日期：2026-12-21（UTC+8）
- 目标平台：Xiaomi MIX Fold 2（`zizhan`，SM8475，iPadOS 18.7.10 / `22H374`，Turnip `NBDevice`）
- 证据等级：静态二进制剖析与日志复盘（`HOST_VERIFIED`，尚未做新实机复测）

## 一、先说结论

四款应用在真机拿到 `MTLDevice` 后约 `16–23 ms` 内自触发 `SIGABRT`，全程未分配任何显存（`peak 0 of 64 MiB`）。

对四款 IPA 内 `Flutter.framework/Flutter` 的二进制剖析发现，它们并不属于同一版本引擎。

1. **`Anx-Reader`、`Kazumi`、`PiliPlus`（3 款）已彻底移除 Skia 后端**：二进制内含 `Impeller opt-out unavailable.`，不含 `FlutterDarwinContextMetalSkia`。向 `Info.plist` 写入 `FLTEnableImpeller=false` 无法绕过 Impeller，也不会恢复启动。
2. **`kobi`（1 款）仍保留完整 Skia Metal 后端**：二进制内含 `FlutterDarwinContextMetalSkia` 与 `GrDirectContext`，无停用提示。对该类旧版 Flutter 包写入 `FLTEnableImpeller=false` 具备回退到 Skia 的结构条件，待下轮静音波次实机复测。
3. **本批次已完成主机侧工具支持**：`tools/zizhan/mac/zizhan-ipa-compat.py` 新增可选 `--disable-impeller` 与 Skia 存活检测，可精准区分“可回退”与“已剥离 Skia”。

---

## 二、真机崩溃时间线实证（假设 1）

复查第 4 批实机日志（`phase4-batch13` / `phase4-batch14`）中四款应用的退出记录，现象完全一致：

1. 应用正常通过 `MIInstallerClient ok=1` 安装并启动 `Runner` 进程。
2. `Runner` 打开 Adreno GPU 槽位并调用 `MTLCreateSystemDefaultDevice()`，成功拿到 Turnip `NBDevice`（`real device returned to matching stock discovery status=0x0`）。
3. 随后仅隔 `16–23 ms`，`Runner` 未申请任何纹理或缓冲区就关闭槽位（`closed slot ... peak 0 of 64 MiB`），紧接着自发 `SIGABRT` 退出（总运行约 `3.36–4.03 s`）。

这排除了“显存 OOM”或“首帧渲染死锁”假设，将崩溃精准锁定在 `FlutterDarwinContextMetalImpeller` 初始化 `impeller::ContextMTL` 阶段。

---

## 三、四款应用 Flutter 二进制拆解对比（假设 2）

对本地归档的四款 IPA（只读解包分析 `Flutter.framework/Flutter`）进行符号与字符串检索，结果如下：

| 应用 | 二进制大小 / MinOS | 停用提示 | Skia 后端 | `FLTEnableImpeller=false` |
| --- | --- | --- | --- | --- |
| `Anx-Reader 1.14.0` | `8.58 MiB` / `15.2` | 有 | 已剥离 | 不可行（引擎拒绝关闭） |
| `Kazumi 2.4.9` | `9.41 MiB` / `15.0` | 有 | 已剥离 | 不可行（引擎拒绝关闭） |
| `PiliPlus 2.2.1` | `9.43 MiB` / `15.0` | 有 | 已剥离 | 不可行（引擎拒绝关闭） |
| `kobi 0.0.22` | `9.94 MiB` / `12.0` | 无 | 完整保留 | **候选可行**（待实机验证） |

补充实证：`kobi` 二进制内同时保留 `FlutterDarwinContextMetalSkia`、`GrDirectContext::performDeferredCleanup`、`GrDirectContext::createBackendTexture` 与 `Could not create the SkSurface from the CAMetalLayer.`。前三款则只剩 `FlutterDarwinContextMetalImpeller.mm` 与 `ios_surface_metal_impeller.mm`，Skia 渲染代码已在编译期被裁剪。

---

## 四、Impeller Metal 初始化卡点定位（假设 3）

结合四款 `Flutter.framework` 字符串与 `drivers/PongMetal/NativeBridgeMetalFrontend.mm` 源码，初始化失败指向两条直接原因：

1. **Apple GPU 家族与 `framebuffer_fetch` / tile 能力校验**：四款二进制均在初始化阶段调用 `-[MTLDevice supportsFamily:]`，且内嵌 `48–65` 处 `framebuffer_fetch` 与 `31` 处 `tile` 相关引用。`NBDevice` 诚实返回不支持 tile shader（`tileWidth = 0`，`dispatchThreadsPerTile:` 拒绝），且不伪造 `MTLGPUFamilyApple*` 家族位。
2. **内嵌 Impeller metallib 编译链路**：`ContextMTL::Create` 会立即调用 `-[MTLDevice newLibraryWithData:error:]` 加载内置着色器库。若其中依赖 Apple TBDR 特性（如 `color(0)` 输入附件或 tile memory）导致 `nmb_library_new()` 返回空，`FlutterDarwinContextMetalImpeller` 会直接触发 `Could not create Metal Impeller Context.` 并中止进程。

---

## 五、本批次工程落地与下一步最小修复方向

### 已落地（`HOST_VERIFIED`）

- `tools/zizhan/mac/zizhan-ipa-compat.py` 预检新增细粒度 Flutter 检测：区分 `flutter_impeller_optout_available`（保留 Skia）与 `flutter_skia_stripped`（已剥离 Skia）。
- 新增重打包选项 `--disable-impeller`（及机内安装器对应配置键校验），在 IPA 的 `Info.plist` 写入 `FLTEnableImpeller = false`；若检测到二进制已剥离 Skia，则明确告警而不误导。

### 下一步最小修复方向

1. **优先验证可回退样本**：下一轮静音波次实机复测经 `--disable-impeller` 重打包的 `kobi`，确认 `FLTEnableImpeller=false` 能否切回 Skia 渲染出首屏。
2. **上游 `PongMetal` / `Metal2Vulkan` 诊断**：在 `NativeBridgeMetalFrontend.mm` 的 `newLibraryWithData:error:` 增加一次诊断日志，记录 Impeller 首个失败着色器的精确错误原因。
3. **按真实能力补齐而非伪造**：若卡点在 `framebuffer_fetch` 混合着色器，应在上游 Vulkan 侧通过 subpass input attachment 做真实实现，绝不在 `supportsFamily:` 盲目伪造 Apple GPU 家族位。
