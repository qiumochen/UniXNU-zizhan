# DU-176 / PongMetal / VectorKit 深水图形栈取证与 GPU 槽位重平衡

- **日期**：2026-12-21
- **来源**：源码审计（`drivers/PongMetal/`、`drivers/PongAdreno/submit/`、`patches/metal2vulkan/`、`patches/mesa/`、`userland/ui_compat18.c`）、活跃 22H374 系统镜像只读二进制取证（`PongAdrenoMetal.bundle`）、22H374 共享缓存反汇编（`Metal.framework`、`VectorKit.framework`、`MPSCore.framework`）及 Phase 76/77/85/100C 核日志交叉复盘
- **时效**：适用于 `UniXNU-zizhan` 22H374 图形栈（基线提交 `a7162260` 之上）；待真机执行 `metal-refresh.sh` 刷新 `PongAdrenoMetal.bundle` 并重编内核后需做真机复验
- **一句话结论**：`Maps/VectorKit` 在 3.92 秒内把 384 MiB 窗口吃满到 383/384 MiB，根因不是内核 IOVA 未归还或前端 ARC 泄漏，而是**机内 `PongMetalBridge.dylib` 与 `libvulkan_freedreno.dylib` 仍停留在 11 月 2 日旧构建（缺失 `0022`/`0023`/`0005`/`0006` 等内存与回收补丁）**，叠加 `metal2vulkan` 随窗口等比膨胀的 `heap/16` 大块分配（`384 MiB -> 24 MiB/块`）与 Turnip 256 槽延迟回收环；与此同时，已落地 `NativeBridgeMetalFrontend.mm` 6 项未答设备查询的诚实兜底与 `ZizhanGpuWindows.h` 34 槽重平衡（恢复 `backboardd` 640 MiB，保留 `Maps` 384 MiB）。

---

## 1. UAT-16：`Maps/VectorKit` 3.92 秒吃满 384 MiB 根因取证

### 1.1 最关键实证：机内活跃 GPU 二进制未包含 11 月 2 日之后的任何内存补丁

对当前活跃 22H374 系统镜像内 `/System/Library/Extensions/PongAdrenoMetal.bundle` 进行只读反汇编与哈希核验，结果如下：

| 文件 | 镜像内时间戳 | 大小 | 是否含最新仓库补丁 |
| :--- | :--- | :--- | :--- |
| `PongAdrenoMetal` | Nov 24 21:42 | 78 KiB | 仅含 `PongMetalPlugin.mm` 壳体（11-24 重编） |
| `PongMetalBridge.dylib` | **Nov 2 21:21** | 33.4 MiB | **缺失 `0022`、`0023` 及 11-02 后全部前端修复** |
| `libvulkan_freedreno.dylib` | **Nov 2 21:21** | 18.0 MiB | **缺失 `0005`（sysctl 堆探测）与 `0006`（OOM 排空重试）** |

反汇编逐项核对证据：
1. **`PongMetalBridge.dylib`（UUID `F8A657B8-41E9-33C0-8153-F0290EF68EA0`）**：
   - 仅包含 `0021-zizhan-keep-two-empty-blocks.patch`（`Memory::release_range` 中 `cmp x10, #0x1; b.hi` 保留 2 个空块）。
   - **不含 `0022-zizhan-compact-descriptor-pool.patch`**：`Memory::new` 无受限窗口 `4 MiB` slab 封顶（已在本轮由 `<= 256 MiB` 补齐至 `<= 512 MiB`），直接计算 `min(64 MiB, max(heap_bytes / 16, 4096))`；`Spares::give_descriptor_pool` 描述符上限仍为 `0x40000`（`1 << 18 = 262144`），而非缩容后的 `1 << 16 = 65536`。
   - **不含 `0023-zizhan-oom-trim-retry.patch`**：`memory::place` 遇到 OOM 时虽然调用了 `trim_empty_blocks`，但不统计实际释放块数，且当 `attempts == 1`（独占块或请求等于块长）时直接跳出错退出，不做修剪后重试。
   - **不含 11-02 之后的 `NativeBridgeMetalFrontend.mm` 修复**：缺少 `recommendedMaxWorkingSetSize`、`architecture`、`-[NBCommandBuffer finish]` 的 `leaveScheduling` 补丁、Phase 62 barrier/溢出检查，以及 `PongMetalAllocAccount` 统计钩子。
2. **`libvulkan_freedreno.dylib`（UUID `56C84F0F-9B9A-32E8-B561-11C9C9BA9908`）**：
   - **不含 `0005-zizhan-darwin-os-misc-sysctl.patch`**：`os_get_total_physical_memory` 仍调用 `sysconf(_SC_PHYS_PAGES)`，未导入 `sysctl`。
   - **不含 `0006-zizhan-darwin-bo-pressure-drain.patch`**：无 `darwin_drain_for_pressure` 符号，BO 回收日志无 `drains=%llu`。

### 1.2 四层缓冲生命周期清查

| 层次 | 关键文件 | 释放路径与阻塞/泄漏结论 |
| :--- | :--- | :--- |
| 内核驱动 | `drivers/PongAdreno/submit/NativeAdrenoUserClient.cpp` / `NativeAdrenoVm.cpp` / `NativeAdrenoMemory.cpp` | **无延迟队列、无泄漏**。`freeBo()` 同步执行 `submit_->retireCompleted()` -> `vm_->unmap()`（立即清除 SMMU 页表并删除 `ranges_`/`mappings_`/`index_` 区间）-> `entry->memory.release()`（同步归还物理 BO 池或释放 `IOBufferMemoryDescriptor`）。 |
| Metal 前端 | `drivers/PongMetal/NativeBridgeMetalFrontend.mm` | **无 ARC 循环引用泄漏**。`NBBuffer`/`NBTexture`/`NBHeap` 的 `dealloc` 立即调用 `nmb_*_release`；`NBCommandBuffer::finish` 立即将其移出 `gInFlight` 并清空 `_surfaces`/`_resourceOwners`/回调数组。 |
| Turnip 用户态 | `migration/ipados18/baseline/mesa-local.patch`（`tu_knl_darwin.cc`） | **存在 256 槽延迟回收环（`DARWIN_RETIRED_BOS = 256`）**。`darwin_bo_finish()` 把已释放 BO 连同 `dw.last_fence` 暂存环内，期间继续占着 `util_vma_heap` IOVA 与物理 BO，直到后续非阻塞轮询（`darwin_reap_locked()`）发现围栏完成才真正调 `BoFree`。**缺少 `0006` 时，OOM 瞬间不会短暂等待围栏并排空回收环，直接返回 `VK_ERROR_OUT_OF_DEVICE_MEMORY`**。 |
| `metal2vulkan` | `patches/metal2vulkan/0011` / `0021` / `0022` / `0023` | **主要放大器**（见 1.3 节）。 |

### 1.3 为何四次扩容出现 `63/64 -> 127/128 -> 255/256 -> 383/384 MiB` 单调吃满

核日志证实物理 BO 池从未枯竭：Phase 100C 中 `Maps[372]` 运行前后，`PONG GPU BO` 统计显示 `pool 1536 MiB`，`in use` 从 `708 MiB` 暴涨到峰值 `1059 MiB`（**实打实多占了 `+351 MiB` 物理 BO**，`fell back +0`，物理池仍有 `> 466 MiB` 余量），`Maps` 崩溃退出后立刻回落到 `750 -> 679 MiB`；第二次复访 `Maps` 时 `in use` 再次冲到 `972..1070 MiB`。

这一现象由四条机制叠加造成：
1. **无 `0022` 时的 `heap_bytes / 16` 等比膨胀**：
   `0011` 计算每块 slab 大小为 `min(64 MiB, max(heap_bytes / 16, 4096))`。每把窗口放大一档，单个 slab 同步变胖，永远只需要 16 块就会撞顶：
   - 64 MiB 窗口 -> `4 MiB/块`（63/64 MiB）
   - 128 MiB 窗口 -> `8 MiB/块`（127/128 MiB）
   - 256 MiB 窗口 -> `16 MiB/块`（255/256 MiB）
   - 384 MiB 窗口 -> **`24 MiB/块`**（383/384 MiB；15 块即占 360 MiB！）
2. **`0021` 空块常驻 + 半满预分配**：
   `0021` 在每个 `(Holds, memory_type)` 池中最多常驻 `KEPT_EMPTY_BLOCKS = 2` 个空块，叠加 `keep_room` 的半满预分配策略，在 `24 MiB/块` 下仅仅几个空闲与在用 slab 就吞掉超过 150–250 MiB。
3. **未缩容的描述符池**：
   机内缺失 `0022`，描述符池按 `MOST_DESCRIPTORS = 65536` / `DESCRIPTORS = 262144` 分配（每个描述符占 64–192 字节，直接吃掉数十 MiB IOVA 与物理 BO）；Phase 77 日志曾直接记录 `drawIndexedPrimitives: indexed draw: OutOfMemory(Device)`。
4. **缺 `0023` 与 `0006` 导致 OOM 时“修剪失效”**：
   即使上层已释放旧块，没有 `0023` 不会在独占/满块 OOM 时先 `trim_empty_blocks()` 再重试；即使 `vkFreeMemory` 调进 Turnip，没有 `0006` 这些块也被扣在 `DARWIN_RETIRED_BOS` 环里，下一次 `BoAlloc`/`util_vma_heap` 立即看到窗口已满而报错。

### 1.4 22H374 `VectorKit` 反汇编证据

对 22H374 共享缓存中的 `VectorKit.framework/VectorKit` 进行反汇编确认：
- `"VectorKit received null buffer from Metal"` 位于 `ggl::MetalResourceManager::newBuffer(ggl::Buffer const*)`。该函数**不存在循环重试或超大倍增请求**，只做单次 `[device newBufferWithLength:*(uint64_t*)(buf+0x28) options:...]`，收到 `nil` 立即 abort。
- 整个 `VectorKit` 仅有两处 `newBufferWithLength:options:` 调用点：`ggl::MetalDevice::createRenderer`（仅申请 `0x1f48 = 8008` 字节）和 `ggl::MetalResourceManager::newBuffer`（18 个内部调用方）。
- `MetalBufferCache` 默认缓存阈值非常高（`MetalBufferCacheCountThreshold = 5000`、`MetalBufferCacheCountMaximum = 35000`、`MetalBufferPruneThreshold = 50000`），且已删除资源要等到 `commandBufferCompleted` 回调推进围栏后才经 `deleteResource` 归还。在小窗口 + `24 MiB` 大 slab 下，哪怕只有几十个分散生命周期的小缓冲，也会迅速撑爆 16 个 slab。

### 1.5 仓库现有补丁 `0022` 的阈值盲区（已补齐 `<= 512 MiB`）

审查 `patches/metal2vulkan/0022-zizhan-compact-descriptor-pool.patch` 发现，其旧版 slab 封顶条件为 `heap_bytes <= (256 << 20)`。在当前布局下，`Maps` 窗口为 `384 MiB`、`WebKit.GPU` 窗口为 `512 MiB`，两者均高于 `256 MiB`。若不提升阈值，重编后 `Maps` 仍会拿到 `24 MiB/块` 的大 slab，`WebKit.GPU` 仍会拿到 `32 MiB/块`。

本次已将 `0022` 补丁提升为：
```rust
let cap_bytes = if heap_bytes <= (512 << 20) { 4 << 20 } else { BLOCK_BYTES };
```
这样 `Maps`（`384 MiB`）与 `WebKit.GPU`（`512 MiB`）的 pooled slab 均封顶在 `4 MiB`，同时保留 `backboardd`（`640 MiB` 合成器，`> 512 MiB`）的大块池策略，且与 `0023` 补丁上下文零冲突。对应主机断言已同步更新至 `tools/zizhan/tests/p0-upstream-gpu.py`（`HOST_VERIFIED`）。

### 1.6 UAT-16 最小可行修复路径

1. **已落地 `0022` `<= 512 MiB` 阈值封顶（`HOST_VERIFIED`）**：确保 `Maps (384 MiB)` 与 `WebKit.GPU (512 MiB)` 稳定走 `4 MiB` slab，`backboardd (640 MiB)` 保留 `BLOCK_BYTES` 策略。
2. **使用 `tools/zizhan/mac/metal-refresh.sh` 刷新机内全部 3 个 GPU 二进制**：同步把 `0005` + `0006`（Turnip）、`0022`（含 `<= 512 MiB` 封顶）+ `0023`（`metal2vulkan`）以及含 `PongMetalAllocAccount` 和 UAT-17 兜底的新 `NativeBridgeMetalFrontend.mm` 刷入镜像。
3. **配合已有诊断开关做真机复验**：开启 `LiveWindow` 峰值/在用拆分日志与 `zizhan_metal_alloc_probe=1`，验证 `Maps` 在 384 MiB 窗口下的实占字节与 `peak` 是否同步降回安全水位。

---

## 2. UAT-17：6 项 `native-metal: no device answer` 选择器剖析与诚实兜底

### 2.1 `22H374` `_MTLDevice` 反汇编对照与调用方调查

在 `NativeBridgeMetalFrontend.mm` 中，`NBDeviceMethods` 将 `initLimits` 和 `initFeatureQueries` 置为空操作（避免套用 Apple GPU 参数表），`installAnswers()` 遍历 `nmb_device_answer_selector()` 时若 `nmb_device_answer()` 返回 `false`，就打印 `NBLOG(@"native-metal: no device answer: ...")`（同时使 `gProblems` +1 并污染 `gLastProblems`）并跳过该方法安装，让调用退回到基类 `_MTLDevice`。

反汇编 22H374 `Metal.framework` 的 `_MTLDevice` 实现，结果如下：

| 选择器 | 类型 | 未安装时 `_MTLDevice` 实际行为 | 潜在风险 | 本次诚实兜底值 |
| :--- | :--- | :--- | :--- | :--- |
| `maxComputeThreadgroupMemory` | Count | 读 `[self limits]+0x64` -> 返回 **`0`** | 与 `maxThreadgroupMemoryLength`（32768）矛盾；`MPSCore`/`MPSImage` 有调用，返 0 有除零或零 tile 风险 | 动态查询 `nmb_device_answer(gDevice, "maxThreadgroupMemoryLength")`（Adreno 730 为 `32768`），查不到仍不编造 |
| `maxVertexAmplificationCount` | Count | 读 `[self limits]+0xe4` -> 返回 **`0`** | 违反 Metal 规范（不支持放大时合法最小值为 `1`），返 0 存在下溢/除零陷阱 | **`1`**（不支持放大的规范最小值） |
| `gpuCoreCount` | Count | **`_MTLDevice` 未实现此选择器** | 未加 `respondsToSelector:` 保护的调用方直接触发 `doesNotRecognizeSelector:` 崩溃；返 0 又有除零风险 | **`1`**（保守下界：不编造 Apple GPU 核数，且防止崩溃与除零） |
| `isLargeMRTSupported` | Flag | `mov w0, #0; ret`（`NO`） | 启动日志与 `gProblems` 噪音 | **`NO (0)`**（Adreno 730 / metal2vulkan 不支持 Apple Large MRT） |
| `supportsComputeCompressedTextureWrite` | Flag | 查 `_featureQueries`（`nil`）-> `NO` | 启动日志与 `gProblems` 噪音 | **`NO (0)`**（Turnip/metal2vulkan 不支持计算着色器直写压缩纹理） |
| `supportsConditionalLoadStore` | Flag | 查 `_featureQueries`（`nil`）-> `NO` | 启动日志与 `gProblems` 噪音 | **`NO (0)`**（Apple TBDR 私有特性，硬件不支持） |

跨框架扫描 22H374 共享缓存证实：`VectorKit`、`MapKit`、`GeoServices`、`QuartzCore`、`CoreImage`、`RenderBox` 均**没有引用**这 6 个选择器，因此它们**不是** `Maps/VectorKit` OOM 的诱因；引用方主要在 `MPSCore`（4 项）与 `MPSImage`（`maxComputeThreadgroupMemory`）。

### 2.2 前端实现与部署边界澄清

- **实现位置**：`drivers/PongMetal/NativeBridgeMetalFrontend.mm` 新增 `deviceAnswerFallback()`，**仅在 `nmb_device_answer()` 返回 `false` 时触发**。未来若 Rust 运行时本身能实测并回答其中任意一项，运行时结果自动优先；若出现新的未知未答选择器，仍照常记录 `native-metal: no device answer` 诊断日志。
- **主机验证**：在 `tools/zizhan/tests/p0-upstream-gpu.py` 中启用了 ObjC++ `-fsanitize=address,undefined -fno-sanitize-recover=all -Werror -Wmisleading-indentation` 实跑三组场景（6 项兜底值 + 零启动噪音、开启 `ZIZHAN_METAL_ALLOC_ACCOUNT=1`、运行时原生回答优先 + 未知选择器保留报错），并通过 `arm64-apple-ios18.0` 交叉编译语法检查。
- **部署边界重要澄清**：查看 `scripts/build-pong-metal-bridge.py` 与 `scripts/build-pong-metal-plugin.py` 确认，`NativeBridgeMetalFrontend.mm` 编译成 `PongMetalFrontend.o` 后是**静态链接进 `PongMetalBridge.dylib`** 的，而 `PongAdrenoMetal`（78 KiB）只包含 `PongMetalPlugin.mm`。因此部署 `NativeBridgeMetalFrontend.mm` 修改不需要修改 Rust 代码（若已有 `libpong_metal_bridge.a` 缓存也不必重编 Rust），但**必须重新链接并替换 `PongMetalBridge.dylib`**，不能只替换 `PongAdrenoMetal` 可执行体。鉴于机内 `PongMetalBridge.dylib` 与 `libvulkan_freedreno.dylib` 均停留在 11 月 2 日旧版，推荐通过 `metal-refresh.sh` 一次性完整刷新整个 `PongAdrenoMetal.bundle`。

---

## 3. UAT-18：`Maps` 中 `DeviceSupportsASTC 0` 的定案结论

核查 `userland/ui_compat18.c`（L1226–1247、L8341–8346）及 `VectorKit` 反汇编，定案如下：
1. **现状是有意设计的防黑屏保护**：`userland/ui_compat18.c` 中 `gestalt_process` 仅包含 `SpringBoard`、`Preferences`、`backboardd`、`lsd`，因此即便开启 `pong_astc=1`，`Maps` 及其他普通应用查询 `MobileGestalt` 的 `DeviceSupportsASTC` 仍返回 `0`。注释（L1230–1232）明确记录了历史实测：强行对其他进程打开 `DeviceSupportsASTC=1` 曾导致 `Weather` 等应用整屏画黑（因为 `QuartzCore` `CADeviceSupportsASTC` 会将压缩纹理不经 CPU 解码直接交付未完全对齐的 CA 路径）。
2. **与 `Maps` OOM 及地图画布黑屏无关**：
   - `VectorKit` 全二进制内**不查询 `DeviceSupportsASTC`**；它对 GPU 纹理能力的判断走 Metal 的 `supportsFamily:` 与自身 `loadASTCTexture` / `daVinciASTCTextureSideLoadEnabled` 逻辑。
   - `Maps` 处于 `DeviceSupportsASTC 0` 时，仅其 UIKit/CoreAnimation 常规图标与控件走 CPU 解码（与 `Safari`、`Photos`、`Camera` 等全部正常应用完全一致；Phase 100C 截图中 `Maps` 顶栏按钮与底部高德字样均清晰可见，黑的是尚未完成渲染就因 OOM abort 的地图画布）。
3. **结论**：**不要**为了 `Maps` 盲目扩大 `gestalt_process` 白名单；应先通过 UAT-16 刷新图形栈消除 `Maps` OOM，再观察地图画布是否直接出图。

---

## 4. UAT-19：`ZizhanGpuWindows.h` 34 槽安全重平衡

### 4.1 问题背景

`v64`（36 槽）为给 `Maps` 腾出 `384 MiB`（`+128 MiB`），把 `backboardd`（slot 0）从 `640 MiB` 压缩到 `576 MiB`。Phase 100C 核日志 `L10300` 记录到 `backboardd` 在连续运行 9 款应用后出现瞬态 OOM：
`native-metal: surface import refused: no-copy buffer: OutOfMemory(Device) | native-metal: texture refused: texture: OutOfMemory(Device)`。

### 4.2 重平衡方案（零越界、16 MiB 对齐、保留全部大窗）

将末尾 `32 MiB` 的 `KindDaemon` 槽位从 `14` 个微调为 `12` 个（释放 `2 × 32 = 64 MiB`），完整归还给 `backboardd`（slot 0 恢复 **`640 MiB`**），同时保持 `Maps`（slot 3）`384 MiB` 及其他全部大/中/小窗口不变：

| 槽位 | 类别 / 主要归属 | 大小 | 地址区间 | 合计 |
| :--- | :--- | :--- | :--- | :--- |
| slot 0 | `backboardd`（恢复 640 MiB） | 640 MiB | `[0x20000000, 0x48000000)` | 640 MiB |
| slot 1 | `WebKit.GPU` | 512 MiB | `[0x48000000, 0x68000000)` | 512 MiB |
| slot 2 | `SBRendererService` | 256 MiB | `[0x68000000, 0x78000000)` | 256 MiB |
| slot 3 | `KindMaps`（`Maps`） | 384 MiB | `[0x78000000, 0x90000000)` | 384 MiB |
| slot 4 | `KindHeavy`（`Photos`） | 256 MiB | `[0x90000000, 0xA0000000)` | 256 MiB |
| slots 5–7 | `KindOther`（前 3 个前景应用） | 3 × 128 MiB | `[0xA0000000, 0xB8000000)` | 384 MiB |
| slots 8–13 | `KindOther`（普通前景应用） | 6 × 64 MiB | `[0xB8000000, 0xD0000000)` | 384 MiB |
| slots 14–21 | `KindLight`（轻量系统工具） | 8 × 48 MiB | `[0xD0000000, 0xE8000000)` | 384 MiB |
| slots 22–33 | `KindDaemon`（后台守护/小组件） | 12 × 32 MiB | `[0xE8000000, 0x100000000)` | 384 MiB |

- **总计**：`640 + 512 + 256 + 384 + 256 + 384 + 384 + 384 + 384 = 3584 MiB`，精确覆盖 `[0x20000000, 0x100000000)`，全部 16 MiB 对齐且零重叠。
- **并发余量**：34 槽仍高于 Gate #3 30 并发客户端需求（31 并发含 Maps 后仍余 3 槽）且远高于旧 `v62` 的 26 槽。
- **同步修改文件**：
  - `drivers/PongAdreno/submit/ZizhanGpuWindows.h`（`kSlots = 34`、窗口表、搜索顺序、`static_assert`）
  - `drivers/PongAdreno/submit/NativeAdrenoUserClient.h`（`NativeAdrenoMaxClients = 34`，与 `NativeAdrenoPublish.cpp` 的 `static_assert` 一致）
  - `drivers/PongAdreno/submit/NativeAdrenoPublish.cpp`（同步更新注释）
  - `tools/zizhan/tests/zizhan-gpu-windows.cpp`（验证 34 槽不相交、Gate #3 30 客户端零拒绝、50 轮 15-App 复访、1000 步随机洗牌、`backboardd == 640 MiB`、`Maps == 384 MiB`，ASan/UBSan 全绿）
