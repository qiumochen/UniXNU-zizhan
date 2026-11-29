# 存量用户态代码深度对抗性审查与 Phase 3 P0 上游补丁落地报告

- **日期**：2026-11-29
- **基线提交**：`fcabc4528bc98dd9a8e20d42f6fe8c979878b016`（`wip/2026-11-17-audio-sensors`）
- **交付分支**：`wip/2026-11-29-userland-review-p0`
- **验证级别**：`HOST_VERIFIED`（全部工作限定在用户态源码、`PongMetal` 前端、`Mesa`/`metal2vulkan` 补丁、宿主机单测与文档；未修改内核源码或 XNU 补丁，未触碰真机或既有镜像构建产物）

---

## 1. 概述与执行边界

本轮工作包含两部分：

1. **任务 A（存量用户态核心模块深度对抗性审查与修复）**：针对近期合入的四大用户态模块（`ZizhanInstaller.m` / `zizhan-ipa-install18.h`、`ui_compat18.c`、`zizhan-avcapture18.h` / `zizhan-cam-proto.h`、`zizhan-debugd18.h` / `zizhan-debug-proto.h`）逐文件排查真实安全边界、并发竞态、UAF/内存泄漏与协议边界缺陷并落地修复。
2. **任务 B（Phase 3 P0 上游快赢补丁精准吸收）**：基于一手上游提交，完成 **U-01**（Mesa Darwin 沙盒 `sysctl` 物理内存查询防 `WebKit.GPU` `OODMEM`）、**U-02**（`PongMetal` 失败 CommandBuffer `scheduledHandlers` 保序防 QQ/Electron ANGLE 死锁 + `NBBlitEncoder`/`NBRenderEncoder` 完备性 + `metal2vulkan` 描述符池与客户端 slab 紧凑化）与 **U-05**（`22H374` 软键盘 `AFPreferences` 同步 IPC 防冻修复）的移植、离线补丁回放与宿主机单测覆盖。

---

## 2. 任务 A：存量用户态核心代码对抗性审查与修复清单

### 2.1 `userland/installer/ZizhanInstaller.m` 与 `userland/zizhan-ipa-install18.h`

| 编号 | 严重度 | 真实缺陷与触发路径 | 修复方案 |
| :--- | :--- | :--- | :--- |
| A1-1 | 高危（安全） | `extract_zip_to_dir` 仅做粗糙字符串包含检查，未拦截 ZIP 条目中的符号链接（`AE_IFLNK`）与先建软链再写目标文件的 symlink race，且未检查 `archive_read_data < 0` 解压错误或 `ARCHIVE_EOF` 截断包。 | 新增纯 C `zizhan_ipa_safe_zip_relpath` 严格校验相对路径段（拒绝空路径、前导 `/`、`.`、`..`、反斜杠与控制字符）；仅允许解压 `S_IFREG` 与 `S_IFDIR`（遇到非常规条目直接失败），目标文件以 `O_WRONLY \| O_CREAT \| O_TRUNC \| O_NOFOLLOW \| O_CLOEXEC` 打开并校验 `archive_read_next_header == ARCHIVE_EOF` 与 `archive_read_data < 0`。 |
| A1-2 | 高危（功能/安全） | `inspect_or_sign_macho_file` 遇到完全无 `LC_CODE_SIGNATURE` 的裸 Mach-O 时未进入重签分支而直接返回 `YES`，导致未签名 dylib/可执行体在 16K 页内核校验下运行期崩溃；`sign_nested_bundles_in_app` 仅扫描单层 `Frameworks`/`PlugIns`，漏签 `.appex` 内嵌 `Frameworks`、`.bundle` 与 `.xpc`。 | 无签名 Mach-O 统一走原地 4K SHA-256 Ad-hoc 重签并在失败时返回 `NO`；实现带深度上限与 `lstat` 跳过符号链接的 `sign_nested_bundles_recursive`（由内向外递归签名子包后再签外层 bundle）。 |
| A1-3 | 高危（安全/可靠性） | `:8088` HTTP 流式上传以 `strstr` 找 `\r\n\r\n` 易受内嵌 `\0` 截断，未对 `?name=` 做百分号解码与 UTF-8 边界截断，在校验 `Content-Length` 前已打开目标文件，且直接覆盖同名 `.ipa` 在断连时留下半截损坏包。 | 限制头部 `<= 4 KiB` 并按原始字节扫描 `\r\n\r\n`；新增 `zizhan_ipa_sanitize_upload_name`（百分号解码、剥离目录前缀、拒绝控制字符/`.ipa` 空基名、按 UTF-8 码点边界安全截断）；前置校验 `0 < Content-Length <= 12 GiB` 后写入独立 `.part` 临时文件，`fsync` 成功后 `rename` 原子替换，异常断连自动 `unlink` `.part`；补齐 `SO_NOSIGPIPE`、`SO_RCVTIMEO`/`SO_SNDTIMEO` 与 `dispatch_once` 服务线程守卫。 |
| A1-4 | 中危（并发/可用性） | 表格点击安装/卸载直接在主线程同步调用 `installIpaAtPath:` / `uninstallBundleID:`，解压大型 IPA 会阻塞 UIKit 主运行循环甚至触发 Watchdog；HTTP 上传后的自动/手动安装与卸载之间无互斥保护；暂存目录曾使用 `0777` 权限。 | 引入全局 `gInstallerOpMutex` 串行化安装与卸载底层操作，UI 层引入 `opBusy` 状态守卫并将安装/卸载派发至后台队列执行、回主线程刷新 UI；`/private/var/tmp/zizhan-ipa-<UUID>` 暂存目录收紧至 `0755`。 |

### 2.2 `userland/ui_compat18.c`

| 编号 | 严重度 | 真实缺陷与触发路径 | 修复方案 |
| :--- | :--- | :--- | :--- |
| A2-1 | 高危（并发/数据完整性） | 第三方容器沙盒文件型 Keychain（`PongKeychain.plist`）在多线程并发调用 `SecItemAdd`/`Update`/`Delete` 时存在无锁读-改-写覆盖丢失；非原子写盘在进程强杀时产生半截损坏 plist，后续加载静默返回空字典导致凭据永久无法写入；`>64` 属性条目时栈数组静默丢弃属性。 | 引入 `PongKeychain.plist.lock`（`flock(LOCK_EX)`）跨线程/跨句柄互斥与 `EINTR` 安全完整读取；检测到非空损坏文件时自动备份隔离为 `PongKeychain.plist.corrupt` 并重建空库；保存改为同目录 `mkstemp` + 完整写入 + `fsync` + `fchmod(0600)` + `rename` 原子替换；字典属性转换支持 `>64` 项动态堆分配并在退出时释放。 |
| A2-2 | 中危（安全） | `zizhan_container_group_url` 直接拼接客户端传入的 `groupID` 创建目录，未拦截 `..`、`/` 或符号链接目录。 | 新增 `zizhan_ipa_sanitize_app_group_id` 白名单校验（仅允许 `[A-Za-z0-9._-]`、非 `.`/`..`、长度 `1..160`），落盘后通过 `lstat` 确认目标为真实目录而非符号链接。 |
| A2-3 | 中危（显示/重入） | `zizhan_app_win_layout` 在非竖屏时硬编码还原为 `1080x958`（在外屏 `1:1` 桌面或不同旋转态下失真），首次布局未主动查询折叠态而依赖异步轮询，且 `setFrame:`/`setBounds:` 存在潜在递归重入。 | 改为动态读取窗口所属 `UIScreen.bounds`（兜底 `mainScreen.bounds`）还原全屏尺寸；首次进入时同步调用一次 `zizhan_cam_ctl_is_folded` 消除首帧竞态；增加线程局部重入守卫 `tl_in_win_layout`。 |
| A2-4 | 中危（内存安全/并发） | `zizhan_rebind_image_got` 解析 Mach-O 未校验 `sizeofcmds`、section 表与 `__LINKEDIT` 符号/间接表偏移边界；`pong_ui18_start` 在 `_dyld_register_func_for_add_image(zizhan_app_sandbox_image)` 前手动遍历 `_dyld_image_count()`，既与并发 `dlopen` 竞态又导致全量镜像被重复扫描两次；多个 runtime swizzle 安装入口缺少互斥锁。 | 为 Mach-O load command、section 数组、`symoff`/`nsyms`、`stroff`/`strsize` 与 `indirectsymoff` 补齐严格无符号边界检查；删除冗余且非线程安全的手动 `_dyld_image_count()` 循环（由 dyld 在内部锁下统一回调）；为策略安装入口补齐 `gPolicyInstallLock` 与 `gClPolicyLock`。 |

### 2.3 `userland/zizhan-avcapture18.h` 与 `userland/zizhan-cam-proto.h`

| 编号 | 严重度 | 真实缺陷与触发路径 | 修复方案 |
| :--- | :--- | :--- | :--- |
| A3-1 | 高危（UAF/竞态） | `ZizhanSessionCtx` 的 `inputs`/`outputs`/`preview_layers`/`position` 在主线程增删与 20 fps 后台泵队列 `zcam_pump_tick` 遍历之间无锁并发；`PongZizhanPreviewLayer18` 销毁或切换 `session` 时未从原 `preview_layers` 移除非持有裸指针，`AVCaptureSession` 销毁时也未清理关联对象上的 `OBJC_ASSOCIATION_ASSIGN` 裸引用，触发典型悬垂指针 UAF。 | 为 `ZizhanSessionCtx` 增加 `state_lock`，`zcam_pump_tick` 在锁内校验 `running` 与当前镜头 `position` 一致性并对 `preview_layers`/`outputs` 做带 `retain` 的栈快照，锁外派发并在回调末尾配对 `release`；为 `PongZizhanPreviewLayer18` 注册 `dealloc` 钩子并在重绑/销毁及 `zcam_sess_dealloc` 时双向清理 `preview_layers` 与 `kKeyPreviewSession`；泵队列启用 `DISPATCH_AUTORELEASE_FREQUENCY_WORK_ITEM` 防常驻内存堆积。 |
| A3-2 | 高危（UAF/泄漏） | `ZizhanOutDelegate` 以裸 `calloc` 挂在 `NSValue` 上（输出对象释放时泄漏且未 `dispatch_release` 队列），且应用线程调用 `setSampleBufferDelegate:nil queue:NULL` 与后台泵线程读取 `vd->delegate` 并发竞态。 | 改为 `NSMutableData` 托管 + 独立 `pthread_mutex_t`，通过 `zcam_out_del_update` 管理队列 `dispatch_retain`/`release`，`zcam_out_del_snapshot` 在锁内对 `delegate` 与 `queue` 取强引用快照传入异步回调，并在输出对象 `zcam_out_dealloc` 中有序销毁。 |
| A3-3 | 中危（状态机/传感器） | `zcam_sess_stop` 取消定时器时，若在途 `zcam_pump_tick` 刚完成判断并随后写 `kern.zizhan_cam_ctrl` 续租，会导致 `stopRunning` 后传感器重新上电常亮；`zcam_pout_capture` 未校验 `hdr->seq != 0`，且 450 ms 重试仍失败时静默丢弃回调导致拍照业务状态机永久挂起。 | `zcam_sess_stop` 立即发送 `ZIZHAN_CAM_CMD_OFF` 并在串行泵队列末尾追加二次确认关停；`zcam_pout_capture` 补齐 `hdr->seq != 0` 与 `stride` 校验，重试失败时在主队列回调 `AVFoundationErrorDomain`（`-11800`）`NSError`。 |
| A3-4 | 中危（几何/越界） | `zizhan_qr_scan_bgra` 计算二维码 `out_box` 时仅取 `TL`、`TR`、`BL` 并假设 `TR.x > TL.x && BL.y > TL.y`，当二维码处于 90°/180°/270° 旋转时包围盒宽高退化钳位为 `1x1`；图像转换辅助函数缺少 `stride < width * bpp` 下界防御。 | 计算 `TL`、`TR`、`BL` 与第四角点 `BR = TL + (TR - TL) + (BL - TL)` 四点的精确轴对齐 `min`/`max` 包围盒并裁剪至帧尺寸内；所有像素解包/旋转/二维码扫描入口补齐 `stride` 下界校验并将循环索引提升为 `uint32_t` 防 `uint16_t` 溢出。 |

### 2.4 `userland/zizhan-debugd18.h` 与 `userland/zizhan-debug-proto.h`

| 编号 | 严重度 | 真实缺陷与触发路径 | 修复方案 |
| :--- | :--- | :--- | :--- |
| A4-1 | 高危（DoS/鉴权绕过风险） | `zdbg_client_worker` 先根据未鉴权请求头的 `Content-Length` 分配并接收最多 `4 MiB` 请求体（`/api/reload-ui`），进入 `zdbg_handle_http` 后才校验 Token；未授权连接可并发消耗堆内存与占满全部 6 个工作线程。同时 `strstr` 查找 `\r\n\r\n` 可被请求头内嵌 `\0` 欺骗，超长 URL 被静默截断为合法前缀路径。 | 先按原始字节扫描 `\r\n\r\n` 并拒绝头部含 `\0` 的请求（返回 `400`），超 8 KiB 头部返回 `431`，URL/`path`/`query` 超长返回 `414 URI Too Long`；在解析 `Content-Length` 和 `malloc` 请求体**之前**强制执行 `zdbg_check_request_auth`（未授权直接返回 `401` 零堆分配）；为单连接引入 15 秒 `CLOCK_MONOTONIC` 总时限防慢速滴灌占槽；`accept` 立即设置 `FD_CLOEXEC`。 |
| A4-2 | 中危（密码学/参数边界） | `zizhan_dbg_token_eq` 循环次数随 `exp_len` 变化且 `(uint32_t)(exp_len ^ prov_len)` 在 64 位平台上存在高 32 位截断风险；`zdbg_query_i64` 未检查 `strtoll` 的 `ERANGE`，且 `/api/input` 将负 `ms`/`steps` 直接强转为 `uint32_t` 回绕成超大时长；DT token 尾部换行会导致精确匹配失败。 | `zizhan_dbg_token_eq` 改为固定 `ZIZHAN_DBG_TOKEN_MAX_LEN` 轮比较并使用 `volatile size_t diff`；`zdbg_query_i64` 补齐 `ERANGE` 检查，输入时长/步数统一经 `zdbg_clamp_u32` 钳位；`zizhan_debugd_start_backboard` 自动剥离 `kern.zizhan_dbg_token` 尾部空白/换行，命令投递临时文件补齐 `O_CLOEXEC`。 |

---

## 3. 任务 B：Phase 3 P0 上游快赢补丁落地记录

### 3.1 U-01：Mesa Darwin 沙盒 `HW_MEMSIZE` 查询防 `WebKit.GPU` `OODMEM`

- **上游来源**：`UniXNU/UniXNU @ edbf64a4ab98c83600797c5803b76dccf0125fd2`（`patches/mesa/mesa-darwin-os-misc-sysctl.patch`）。
- **根因与本机适配分析**：
  - Mesa `src/util/os_misc.c` 中 `#if HAVE_SYSCONF` 分支优先于 `#elif DETECT_OS_APPLE`，在 iPadOS `com.apple.WebKit.GPU` 等严格 Seatbelt 沙盒内 `sysconf(_SC_PHYS_PAGES)` 失败导致 `tu_get_system_heap_size(device)` 返回 `0`（Release `-DNDEBUG` 下不触发断言），进而使所有 Vulkan 显存分配立即报 `VK_ERROR_OUT_OF_DEVICE_MEMORY`。
  - **关键本机冲突消解**：上游 `Adreno740` 无客户端作用域 IOVA 限制，直接写 `device->heap.size = (memsize * 3) / 4` 或 `4 GiB`；而本机 `patches/mesa/0001-pong-scoped-gpu-heap.patch` 依赖 `device->heap.size = MIN2(tu_get_system_heap_size(device), info->va_size);` 将非渲染服务客户端限制在各自的 GPU VA 窗口内（普通 App `170 MiB`、`WebKit.GPU` `256 MiB`、`backboardd` `2 GiB`），且 `scripts/build-pong-turnip.py` 通过该精确表达式做幂等检测。
- **落地方案**：
  - 新增 `patches/mesa/0005-zizhan-darwin-os-misc-sysctl.patch` 并在 `scripts/build-pong-turnip.py` 按 `'HAVE_SYSCONF && !DETECT_OS_APPLE'` 标记幂等应用。
  - `os_misc.c` 的 `os_get_total_physical_memory` 与 `os_get_page_size` 改为 `#if HAVE_SYSCONF && !DETECT_OS_APPLE`，切回 Apple 原生 `sysctl({CTL_HW, HW_MEMSIZE})` 与 `PAGE_SIZE`。
  - `tu_knl_darwin.cc` 完整保留 `MIN2(tu_get_system_heap_size(device), info->va_size)`，当 `device->heap.size == 0 && info->va_size > 0` 时读取 `HW_MEMSIZE`（`3/4` 物理内存，极端失败兜底 `4 GiB`）并通过 `MIN2(fallback, info->va_size)` 严格封顶于当前连接 `va_size`。

### 3.2 U-02：`PongMetal` 失败 CB 回调保序与 `metal2vulkan` 描述符池/客户端 Slab 紧凑化

- **上游来源**：`UniXNU/AdrenoMetal @ e14b5d02e8155cc1e16d2bdd83f1619ba18fcbba` 与 `8ae847d826014e0b73fbc8bce201d900531be8f2`。
- **根因与本机差异对齐**：
  1. **失败 CB `scheduledHandlers` 死锁修复（`NativeBridgeMetalFrontend.mm`）**：此前本地 `NBCommandBuffer` 在前端编码拒绝（`encodeFailure`）或运行时提交失败进入 `finish` 时，直接清空 `_scheduledHandlers` 而未调用回调。QQ / Electron 内置 ANGLE Metal 后端在 `addScheduledHandler:` 中递增 `mScheduledSerial`，一旦单帧出现受限命令被拒，`EGL_ClientWaitSyncKHR` 将永久死锁。现修复为：引入 `completionDelivered` 标志，在 `finish` 中若 `!_schedulingDelivered` 则先在当前线程按序执行全部 `scheduledHandlers` 并 `dispatch_group_leave(_schedulingHandlers)`，随后再派发 `completedHandlers`；同时修复 `didSchedule` 单次投递守卫，并支持 CB 完成后晚注册的 `addScheduledHandler:` / `addCompletedHandler:` 异步立即触发。
  2. **纹理视图元数据与编码器完备性（`NativeBridgeMetalFrontend.mm`）**：
     - 核查确认本机 `NBTexture`（第 398–399 行）已直接委托 `nmb_texture_parent_relative_level(_handle)` 与 `nmb_texture_parent_relative_slice(_handle)` 返回精确视图偏移（宿主机实机前端测试实测 `levels:(2,1) slices:(3,1)` 精确返回 `2` 与 `3`）。
     - 在宿主回放测试中额外发现并补齐了 `NBBlitEncoder` 缺失的标准 `MTLBlitCommandEncoder` 带 `options:(MTLBlitOption)` 重载（`MTLBlitOptionNone` 正常转发，非零未支持选项安全调用 `refuse:` 转入 `MTLCommandBufferStatusError` 而非抛出未捕获 `NSInvalidArgumentException` 崩溃），以及 `NBRenderEncoder` 兼容 iOS SDK 的 `memoryBarrierWithScope:`（`kRenderTargetsScope = static_cast<MTLBarrierScope>(1u << 2)`）与 `memoryBarrierWithResources:count:afterStages:beforeStages:` 校验。
  3. **`metal2vulkan` 描述符池与受限客户端 Slab 紧凑化（`0022-zizhan-compact-descriptor-pool.patch`）**：
     - 上游 `AdrenoMetal` 针对新版 `m2v`（`floor.rs`）缩减描述符与 `ALLOCATION_LEN`。本机 `metal2vulkan` 基线为 `720ef1c`（`SEMANTICS_VERSION = 1698`），其 Set 1 全局堆描述符数组与句柄表容量由 `crates/metal2vulkan/src/memory/handles.rs` 的 `SEARCH_STEPS` 控制。
     - 新增 `patches/metal2vulkan/0022-zizhan-compact-descriptor-pool.patch` 并接入 `scripts/build-pong-metal-bridge.py`：
       - `handles.rs`：`SEARCH_STEPS: 16 -> 14`，使 `TABLE_CAPACITY` 由 `65536` 缩减 4 倍至 `16384`（仍完整覆盖 `resource_ids.rs` 的 `ID_LIMIT = 16381`，Set 1 纹理句柄表与描述符数组内存占用直降 75%），同步将 `cache/mod.rs` 的 `SEMANTICS_VERSION` 递增为 `1699` 使旧着色器缓存安全失效；
       - `descriptor_arena.rs` / `spares.rs`：单池最大集合数 `MOST: 1024 -> 256`、`MOST_DESCRIPTORS: 65536 -> 16384`，设备备用池 `DESCRIPTOR_POOLS: 32 -> 16`、`DESCRIPTORS: 262144 -> 65536`；
       - `memory.rs`：仅当设备堆 `heap_bytes <= 256 MiB`（普通第三方容器 App `170 MiB` 与 `WebKit.GPU` `256 MiB`）时将 `pooled_bytes` 上限收紧至 `4 MiB`，**完整保留 `backboardd`（`2 GiB` 窗口）在 `0021-zizhan-keep-two-empty-blocks.patch` 下的 `64 MiB` × 2 合成块池**，避免桌面缩放动画回归。

### 3.3 U-05：`22H374` 软键盘 `AFPreferences` 同步 IPC 防冻修复

- **上游来源**：`nagatoquin33/UniXNU-diting @ 22875f514e73c84ef464989b58d0cd63dcf3de5b`。
- **本机核查结论**：本机 `userland/var/mobile/Library/Preferences/`、`userland/build-ipados18.py` 与 `userland/ui_compat18.c` 此前均未预置 `com.apple.assistant.support.plist` 或 `com.apple.assistant.backedup.plist`。由于移植环境跳过了 Setup.app，这两个域缺失 `Assistant Enabled`、`Dictation Enabled` 与 `Session Language`，在 `22H374` 上弹出软键盘时 `UIKeyboard` 会在主线程高频调用 `-[AFPreferences _languageCodeWithFallback:]` 触发同步 IPC 卡顿甚至吞键。
- **落地方案**：
  1. 新增 `userland/var/mobile/Library/Preferences/com.apple.assistant.support.plist`（`Assistant Enabled = false`、`Dictation Enabled = false`）与 `com.apple.assistant.backedup.plist`（`Session Language = "zh-CN"`），并加入 `userland/build-ipados18.py` 全量 Data 镜像预置列表。
  2. 新增纯 C 规划头文件 `userland/zizhan-assistant-prefs18.h`，并在 `userland/ui_compat18.c` 的 `SpringBoard`、`Preferences` 与 `InputUI` 进程启动路径中调用 `zizhan_assistant_defaults()`：
     - 仅在目标键缺失（`CFPreferencesCopyValue == NULL`）时写入默认值并按需 `CFPreferencesSynchronize`，**绝不覆盖用户后续手动修改的偏好**，且第二次启动起零磁盘同步开销；
     - 支持启动参数 `zizhan_assistant_defaults=0` 显式关闭；
     - `InputUI` 执行完 `zizhan_assistant_defaults()` 后立即 `return`，避免系统远程键盘宿主进程误入第三方容器 App 的 `9:16` 视口缩放与沙盒钩子。

---

## 4. 主机验证结果汇总（`HOST_VERIFIED`）

1. **iOS 18 交叉编译与严格告警检查（输出仅写 `/tmp` 临时文件并已清理）**：
   - `xcrun --sdk iphoneos clang -arch arm64 -miphoneos-version-min=18.0 -Wall -Wextra -Werror` 编译 `userland/ui_compat18.c`：通过（0 error）。
   - `xcrun --sdk iphoneos clang -arch arm64 -miphoneos-version-min=18.0 -fobjc-arc -Wall -Wextra -Werror` 编译 `userland/installer/ZizhanInstaller.m`：通过（0 error）。
   - `xcrun clang++ -target arm64-apple-ios18.0 -DPONG_GUEST_22H374=1 -std=c++17 -fobjc-arc -fblocks -Wall -Wextra -Werror` 编译 `drivers/PongMetal/NativeBridgeMetalFrontend.mm`：通过（0 error）。
2. **离线补丁干净度与幂等双向回放校验**：
   - `patches/mesa/0005-zizhan-darwin-os-misc-sysctl.patch` 在隔离 `/tmp` Mesa 树上通过 `git apply --check`、`git apply` 与 `git apply --reverse --check`。
   - `patches/metal2vulkan/0022-zizhan-compact-descriptor-pool.patch` 在隔离 `/tmp` `metal2vulkan` 树上通过 `git apply --check`、`git apply` 与 `git apply --reverse --check`。
3. **新增与扩展宿主机 ASan/UBSan 单测及全量回归套件**：
   - `python3 tools/zizhan/tests/ipa-install18.py`：PASS（含 ZIP 路径穿越、URL 编码/UTF-8 截断文件名净化与 AppGroup 白名单校验）。
   - `python3 tools/zizhan/tests/avcapture18.py`：PASS（含异常 stride 拦截与 90°/180°/270° 旋转二维码四点包围盒校验）。
   - `python3 tools/zizhan/tests/zizhan-debugd.py`：PASS（含固定上限常数时间 Token 比较、未授权 `4 MiB` `Content-Length` 零分配 `401` 拦截、头部内嵌 NUL `400` 拦截、超长 URI `414` 拦截与负时长钳位）。
   - `python3 tools/zizhan/tests/p0-upstream-gpu.py`：PASS（含 U-01/U-02 补丁结构校验、ASan/UBSan 窗口上限数学验证，以及 macOS 实机编译运行 `NativeBridgeMetalFrontend.mm` 验证失败 CB `scheduled -> completed` 顺序、晚注册异步回调、`NBBlitEncoder` `options:` 拒绝、`NBRenderEncoder` 屏障校验与 `NBTexture` 视图偏移）。
   - `python3 tools/zizhan/tests/assistant-prefs18.py`：PASS（含 plist 模板校验、纯 C 8 状态组合 ASan/UBSan 校验及 macOS CoreFoundation 实机 `zizhan_assistant_defaults` 抽取回放）。
   - `python3 tools/zizhan/mac/check-daily-use-host.py` 与 `python3 tools/zizhan/mac/check-display-host.py`：全部 PASS。
   - 固定版本 `porting-record.py check --base origin/wip/2026-11-17-audio-sensors`：结构与变更归属校验通过。

## 5. Gate A 独立对抗审查（`ctx_f594d8cb1a2b`）复核修复记录

针对 `b194bce7` 的独立对抗审查确认 Phase 3 P0 补丁（U-01 / U-02 / U-05）全部通过，并检出任务 A 用户态代码中的 **3 项 P1 真实缺陷与 3 项 P2 加固项**，已在同一分支一次性闭环修复并补齐回归测试：

| 级别 | 模块与位置 | 审查检出问题 | 闭环修复方案与回归覆盖 |
| :--- | :--- | :--- | :--- |
| **P1-1** | `userland/zizhan-debugd18.h` (`zdbg_client_worker`, `zdbg_handle_http`) | `kZdbgWebHtml` 为零敏感状态的纯静态前端空壳，`zctl.py web` 通过 `#token=`（RFC 3986 fragment 不发送服务端）传参且页面加载后剥离 `?token=`；无差别前置鉴权导致 `zctl.py web` 打开与浏览器刷新必现 `401`。 | 新增 `zdbg_is_public_static_get`，仅当请求为 `GET`、路径精确匹配 `"/"`、`"/index.html"` 或 `"/favicon.ico"`（返回 `204`）且无非零 `Content-Length` 时允许免鉴权返回静态空壳；携带非零 `Content-Length` 仍在 `malloc` 前立即拒绝（`401`），全部 `/api/*` 与 `POST` 路由继续在解析/分配请求体前强制 Token 鉴权。`zizhan-debugd.py` 补齐无 Token `GET /` `200`、无 Token `GET /` 带 `4 MiB` `Content-Length` `401` 拒绝及无 Token `GET /api/status` `401` 断言。 |
| **P1-2** | `userland/zizhan-avcapture18.h` (`ZizhanOutDelegate`, `preview_layers`, `kKeyPreviewSession`, `zcam_sess_dealloc`) | `ZizhanOutDelegate.delegate`、`ctx->preview_layers` 与 `kKeyPreviewSession` 仍持有非归零裸指针，在多线程析构/切会话窗口存在 3 条悬垂指针/复活 UAF 路径；`zcam_sess_dealloc` 在持有 `ctx->state_lock` 时调用 `CFRelease(inputs/outputs)` 存在输出/输入析构重入死锁风险。 | 统一迁移至 `<objc/runtime.h>` 纯 C 原子归零弱引用 API（`objc_storeWeak` / `objc_loadWeakRetained` / `objc_destroyWeak`）：`ZizhanOutDelegate.delegate` 弱引用存储/强快照/析构销毁；`ctx->preview_layers` 改为固定地址弱引用槽数组并在 `zcam_pump_tick` / 重绑时自动清理已归零槽位（同时补齐 `AVCaptureVideoPreviewLayer` `+alloc` 快路径拦截）；`kKeyPreviewSession` 改为带 `dealloc -> objc_destroyWeak` 的 `PongZizhanWeakBox18`（`gWeakAssocLock` 叶子锁保护），detach 前先 `objc_loadWeakRetained` 持有 `oldSess` 直至返回后 `release`；`zcam_sess_dealloc` 及输入/输出移除均将 `CFRelease`/`release` 移至 `pthread_mutex_unlock(&ctx->state_lock)` 之后。`avcapture18.{c,py}` 新增实机 `<objc/runtime.h>` 弱引用自动归零、层切换与重入 `dealloc` 零死锁测试。 |
| **P1-3** | `userland/installer/ZizhanInstaller.m` (`sign_nested_bundles_recursive`, `installIpaAtPath:`) | 递归重签辅助函数丢弃 `inspect_or_sign_macho_file` 返回值，嵌套 `.dylib`/`.framework`/`.appex`/`.xpc` 含 FairPlay 加密或补签失败时仍继续安装；在校验 Mach-O 前提前 `chmod 0755`，且 `.bundle` 纯资源文件可能误触发错误。 | `sign_nested_bundles_recursive` / `sign_nested_bundles_in_app` 改为返回 `BOOL` 并透传 `NSString **errOut`，`installIpaAtPath:` 失败即清理 `stageRoot`、释放 `gInstallerOpMutex` 并返回 `NO`；对 `.dylib`/`.framework`/`.appex`/`.xpc` 遇到 FairPlay 加密、无 header 空隙、无 arm64 切片（含 32 位 `0xfeedface`）或截断立即报错中止；对 `.bundle` 资源包遇到 `ZIZHAN_IPA_ERR_NOT_MACHO`（含 `<64B` 非 Mach-O 文件）安全跳过；移除所有前置 `chmod 0755`，仅在 Mach-O 校验与签名通过后赋予执行权限。`ipa-install18.py` 新增嵌套 `.dylib`/`.appex`/`.framework`/`.bundle` 签名策略实测。 |
| **P2-1** | `userland/zizhan-ipa-install18.h` & `userland/installer/ZizhanInstaller.m` | `zizhan_ipa_safe_zip_relpath` 误拒 `zip -r app.ipa .` 常见的无害前导 `./` 条目；崩溃遗留的隐藏 `.part.` 分片未清理；`opBusy` 期间刷新覆盖进度文案；浏览器预连接占满 30 秒首包读头超时阻塞单线程 `accept`。 | 新增 `zizhan_ipa_clean_zip_relpath` 兼容无害 `.`/`./`（`extract_zip_to_dir` 跳过纯 `.`/`./` 目录条目并规范化单点段，继续严禁任何 `..`）并补齐 `ipa-install18.c` 单测；启动时清理 `/var/mobile/Documents/IPAs` 下遗留 `.part.` 临时文件；`reloadAll` 在 `self.opBusy == YES` 时保留当前操作提示；HTTP 首包读头设为 3 秒 `SO_RCVTIMEO` + 5 秒总上限（空预连接直接关闭），进入 `PUT /upload` 流式接收后再恢复 30 秒超时。 |
| **P2-2** | `userland/ui_compat18.c` (`zizhan_rebind_image_got`) | `__LINKEDIT` 上界仅取 `linkedit->filesize`，未防御畸形镜像 `filesize > vmsize` 越过实际映射页边界。 | 要求 `vmsize` 与 `filesize` 均非零，上界改取 `MIN(linkedit->filesize, linkedit->vmsize)`。 |
| **P2-3** | `userland/zizhan-avcapture18.h` & `userland/zizhan-cam-proto.h` | CoreImage `CIDetectorTypeQRCode` 慢路径漏写 `kKeyQrBounds`（回退固定硬编码框），`transformedMetadataObjectForMetadataObject:` 未映射到 `previewLayer` 坐标，且 `valueWithCGRect:` 依赖 UIKit 分类。 | 新增 `zizhan_cam_norm_qr_from_ci_bounds` 将 `CIQRCodeFeature` 左下原点像素框翻转裁剪为左上原点归一化 `[0..1]` 框并由 Foundation `NSData` 封装；`transformedMetadataObjectForMetadataObject:` 按 `ResizeAspectFill`/`ResizeAspect`/`Resize` 返回映射到 `previewLayer.bounds` 坐标的克隆元数据对象（不污染原对象归一化 `bounds`），并在 `avcapture18.c` 验证。 |

---

## 6. 遗留边界与后续实机动作

- 本分支所有改动的当前证据等级均为 `HOST_VERIFIED`（尚未重新构建完整 Turnip / `PongMetalBridge.dylib` 产物写入手机 OS 窗口，也未在真机启动验证）。
- 待内核并行构建任务收口且真机空闲后，可按顺序执行：
  1. 使用 `scripts/build-pong-turnip.py` 与 `scripts/build-pong-metal-bridge.py` 编译含 U-01/U-02 的 `libvulkan_freedreno.dylib` 与 `PongMetalBridge.dylib`，以及编译签名含任务 A + Gate A 复核修复 + U-05 的 `libpong-ui18.dylib` 与 `ZizhanInstaller.app`；
  2. 通过增量 OS 窗口试用流程部署并在真机验证 Safari/`WebKit.GPU` 网页渲染、第三方 Electron/ANGLE 应用或 `ZizhanCompatSuite` Metal 提交、首次呼出软键盘响应延迟、`zctl.py web` 控制台及 `ZizhanInstaller` v2 上传安装闭环。
