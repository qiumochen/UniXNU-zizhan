# RQ9 根因归档：22H374 `MobileSafari` SyncAgent XPC `_connection` 锁外无 retain UAF 竞态与最小加锁修复方案

日期：2026-12-18（UTC+8）  
适用目标：Xiaomi MIX Fold 2（`zizhan`, SM8475）— iPadOS 18.7.10 / `22H374` / Darwin 24  
关联问题：`PARK-07`（Wave B `MobileSafari` `SIGABRT`）及 8 天内 6 例同源 `MobileSafari` `SIGSEGV`（合计 7 例，~10%/波次）  
当前状态：离线就绪候选分支（`wip/2026-12-18-host-rq9-safari-uaf-fix`），已完成主机多线程 ASan/UBSan/TSan 压测与离线 `arm64-apple-ios18.0 -Werror` 编译及 22H374 DSC 符号验真；尚未合入 `main`、尚未上机实测。

---

## 一、背景与现象

在多轮长跑与交付门禁波次中，`MobileSafari` 在约 10% 的波次内偶发崩溃（8 天累计 7 例：6× `SIGSEGV` + 1× `PARK-07 SIGABRT`），均伴随后台 `SafariBookmarksSyncAgent` 瞬时退出/拒绝连接（XPC `error=3`）。早期只读符号化已确认崩溃完全位于 22H374 原厂框架内，与内核驱动、GPU 及既有 `libpong-ui18.dylib` 钩子无关。

进一步对 22H374 dyld shared cache（DSC）中的 `WebBookmarks.framework` 与 `SafariCore.framework` 进行指令级反汇编后，确认 7 例崩溃源自**同一类原厂并发缺陷**：两个 SyncAgent XPC 代理类在调用 `_setUpConnectionIfNeeded` 释放 `os_unfair_lock` 之后，**在锁外且未 `retain` 的情况下裸读 `_connection` 并发起 `objc_msgSend(..., @selector(remoteObjectProxy))`**，与 XPC invalidation 回调线程持锁置空并释放 `_connection` 形成经典 TOCTOU（Time-of-Check-to-Time-of-Use）Use-After-Free 竞态。

---

## 二、22H374 DSC 指令级根因定位

### 2.1 路径 A：`WebBookmarks.framework` — `WBTabGroupSyncAgentProxy`

- **Mach-O UUID**：`9A394B36-4B47-34D5-9FCF-0BE226CD956D`
- **关键实例变量**：
  - `_lock`（`os_unfair_lock`，偏移 `+0x8`，`-[WBTabGroupSyncAgentProxy init]` 中 `str wzr, [x19, #0x8]` 初始化为 `0`）
  - `_connection`（`NSXPCConnection *`，偏移 `+0x10`）
- **原厂加锁写入/销毁路径**：
  - `-[WBTabGroupSyncAgentProxy _setUpConnectionIfNeeded]`（`0x213ee3168`）：对 `[self + 0x8]` 加 `os_unfair_lock_lock`，若 `[self + 0x10] == nil` 则调用 `_setUpConnection` 与 `_setUpSyncObserverIfNeeded`（后者仅 `dispatch_async` 到 `_syncObserverQueue`，不递归重入），随后 `os_unfair_lock_unlock`。
  - `___44-[WBTabGroupSyncAgentProxy _setUpConnection]_block_invoke`（`0x213f03ddc`，XPC invalidation 回调，运行在 XPC 后台队列）：持 `_lock` 读取旧 `_connection`，将 `[self + 0x10]` 置 `nil` 并调用 `objc_release`，随后释放 `_lock`。
- **原厂漏洞点 — `-[WBTabGroupSyncAgentProxy _remoteObjectProxy]`（`0x213eee7a4`）**：

```text
213eee7b4: bl  _objc_msgSend$_setUpConnectionIfNeeded
213eee7b8: ldr x0, [x19, #0x10]          ; 漏洞：锁外、无 retain 裸读 self->_connection
213eee7bc: ldp x29, x30, [sp, #0x10]
213eee7c0: ldp x20, x19, [sp], #0x20
213eee7c4: b   _objc_msgSend$remoteObjectProxy  ; 尾调用，崩溃回溯中隐去本帧
```

- **为何同时表现为 `SIGSEGV` 与 `PARK-07 SIGABRT`**：
  - 当 `SafariBookmarksSyncAgent` 触发 `error=3` 失效时，XPC 回调线程在 `0x213eee7b4`（解锁）至 `0x213eee7c4`（发消息）窗口内持 `_lock` 置空并释放 `NSXPCConnection`。
  - 若已释放内存尚未复用或已被毒化，`objc_msgSend` 访存悬空 `isa` 触发 **`SIGSEGV`**；若槽位恰好被另一 ObjC 类复用，则抛出 `NSInvalidArgumentException`（unrecognized selector）触发 **`SIGABRT`**。
  - 由于 `0x213eee7c4` 是尾调用，调用方 `___44-[WBTabGroupSyncAgentProxy addSyncObserver:]_block_invoke`（`0x213ee39cc`）的崩溃回溯会直接跨过 `_remoteObjectProxy`，呈现出 `addSyncObserver:_block_invoke -> -[NSXPCConnection remoteObjectProxy]` 的帧序列（与 `PARK-07` 实测回溯完全吻合）。

### 2.2 路径 B：`SafariCore.framework` — `WBSSafariBookmarksSyncAgentConnection`

- **Mach-O UUID**：`586BA864-492B-38D5-A7B9-6D96E1B92DCF`
- **关键实例变量**：
  - `_connection`（`NSXPCConnection *`，偏移 `+0x8`）
  - `_connectionLock`（`os_unfair_lock`，偏移 `+0x10`，`init` 中 `str wzr, [x19, #0x10]` 初始化为 `0`）
- **原厂加锁销毁路径**：
  - `-[WBSSafariBookmarksSyncAgentConnection _connectionDidInvalidate]`（`0x1b3f4f600`）：持 `_connectionLock`（`[self + 0x10]`）置空 `[self + 0x8]` 并 `objc_release` 旧连接，随后解锁。
- **原厂漏洞点 — `-[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy]`（`0x1b3f4f67c`）**：

```text
1b3f4f68c: bl  _objc_msgSend$_setUpConnectionIfNeeded
1b3f4f690: ldr x0, [x19, #0x8]           ; 漏洞：锁外、无 retain 裸读 self->_connection
1b3f4f694: bl  _objc_msgSend$remoteObjectProxy
...
1b3f4f6a4: ldr x2, [x8, #0xd88]          ; __OBJC_PROTOCOL_REFERENCE_$_WBSSafariBookmarksSyncAgentProtocol
1b3f4f6a8: bl  _objc_msgSend$conformsToProtocol:
```

两处原厂实现共享完全一致的竞态根因；差异仅在于 `SafariCore` 路径会在取得代理对象后额外校验 `conformsToProtocol:@protocol(WBSSafariBookmarksSyncAgentProtocol)`，不满足时返回 `nil`。

---

## 三、最小零风险根治方案

实现封装于独立头文件 `userland/zizhan-safari-sync-uaf18.h`，并在 `userland/ui_compat18.c` 中仅做 4 行最小接入（`#include` + `MobileSafari` 进程门控调用），与同期主线补丁区域无交集。

### 3.1 作用域与回退开关

- **严格进程门控**：仅在 `strcmp(getprogname(), "MobileSafari") == 0` 时启用，对 `SpringBoard`、`backboardd`、`Photos` 及所有其他进程零侵入。
- **一键回退**：boot-arg `zizhan_safari_sync_lock=0`（缺省开启）在构造期直接跳过 `_dyld_register_func_for_add_image` 注册与 swizzle；若运行时被置位，替换 IMP 亦会直接透传原实现 `orig_imp`。

### 3.2 零硬编码偏移的动态发现与安全降级

通过 `_dyld_register_func_for_add_image` 配合原子快路径与 `os_unfair_lock` 幂等安装（严禁调用 `objc_copyClassList`，仅使用 `objc_lookUpClass`）：

1. 运行时查询 `class_getInstanceVariable` 定位锁 ivar（`_lock` / `_connectionLock`）与连接 ivar（`_connection`）。
2. 校验 `ivar_getTypeEncoding`：锁字段必须包含 `os_unfair_lock`（防止未来版本改用 `NSLock` 导致误锁），连接字段必须以 `@` 开头（ObjC 对象指针）。
3. 通过 `ivar_getOffset` 动态取得偏移并检查 `> 0`、互不相等且满足 `alignof(os_unfair_lock)` / `alignof(id)` 对齐。
4. 校验目标方法与 `_setUpConnectionIfNeeded` 均存在且参数个数为 2、目标返回类型为 `@`；`SafariCore` 路径同时校验 `objc_getProtocol("WBSSafariBookmarksSyncAgentProtocol") != NULL`。
5. 先完整写入槽位元数据并以 release 语义置位 `active`，再通过 `class_addMethod` / `method_setImplementation` 替换 IMP；上述任意校验失败则安全降级不安装，保留原厂行为。

### 3.3 加锁 + 强引用替换流程

1. 先在**无锁态**调用 `[self _setUpConnectionIfNeeded]`（匹配原厂顺序，避免与内部 `os_unfair_lock` 重入死锁）。
2. 对动态偏移处的 `os_unfair_lock` 加锁，拷贝 `_connection` 指针；若非 `nil`，在**锁内**调用 `objc_retain(conn)` 持有局部强引用，随即解锁。
3. 若 `conn == nil`（失效线程已先清空），直接返回 `nil`（ObjC 调用方对 `nil` 发消息安全空操作）。
4. 持局部强引用安全调用 `[conn remoteObjectProxy]`；若该槽位配置了协议校验（`SafariCore`），保留原厂 `[proxy conformsToProtocol:proto]` 过滤语义。
5. 若 `proxy != nil`，先 `objc_retain(proxy)` 再 `objc_release(conn)`，最后返回 `objc_autorelease(proxy)`，严格遵守 ObjC `+0` 返回约定，兼容 `NSProxy` 子类（`_NSXPCDistantObject`）与连接内部缓存代理两种生命周期模式，杜绝释放 `conn` 后产生二次悬空或内存泄漏。

---

## 四、离线验证证据

### 4.1 宿主机多线程并发压测（ASan/UBSan + TSan）

测试源码：`tools/zizhan/tests/zizhan-safari-sync-uaf18.m`

- 构造与 22H374 一致布局的 `WBTabGroupSyncAgentProxy`、`WBSSafariBookmarksSyncAgentConnection`、模拟 `_NSXPCDistantObject` 的 `NSProxy` 子类，以及缺失 ivar / 错误锁类型 / 缺失 selector / 缺失 protocol 的降级对照组。
- 双线程高竞争压测：读线程每类循环 `60,000` 次（合计 `120,000` 次）调用 swizzle 后方法并校验返回代理活性；失效线程并发循环执行 `lock -> _connection = nil -> release` 模拟 `error=3` 瞬时 invalidation；结束后断言 `live_connections == 0 && live_proxies == 0`。
- **ASan + UBSan 实测**（`clang -Wall -Wextra -Werror -O1 -g -fno-objc-arc -fsanitize=address,undefined -fno-sanitize-recover=all`）：
  - `WBTabGroupSyncAgentProxy`：`60,000` 次读取 vs `69,710` 次并发失效，命中 `nil_race=1,143` 次竞态窗口，**0 UAF / 0 UB / 0 泄漏**。
  - `WBSSafariBookmarksSyncAgentConnection`：`60,000` 次读取 vs `49,999` 次并发失效，命中 `nil_race=3,922` 次竞态窗口，**0 UAF / 0 UB / 0 泄漏**。
  - 进程门控、缺失元数据安全降级、`conformsToProtocol:` 接受/拒绝、`zizhan_safari_sync_lock=0` 回退直调原实现全部 PASS。
- **TSan 实测**（`clang -Wall -Wextra -Werror -O1 -g -fno-objc-arc -fsanitize=thread`）：
  - `WBTabGroupSyncAgentProxy`：`60,000` 次读取 vs `176,456` 次并发失效（`nil_race=1,750`），**0 data race / 0 deadlock / 0 泄漏**。
  - `WBSSafariBookmarksSyncAgentConnection`：`60,000` 次读取 vs `125,323` 次并发失效（`nil_race=694`），**0 data race / 0 deadlock / 0 泄漏**。

### 4.2 离线 iOS 18 交叉编译与 22H374 DSC 符号核验

- 使用与 `userland/build-ipados18.py` 完全一致的 `xcrun --sdk iphoneos clang -target arm64-apple-ios18.0 -Os -fblocks -dynamiclib -Wall -Wextra -Werror -Wl,-no_fixup_chains` 参数编出 `libpong-ui18.dylib`（输出至临时目录验证后即清理）：
  - 编译 **0 警告 / 0 错误**。
  - 导出 ABI 符号（`nm -gU`）与 `origin/main` 基线 **100% 一致**（3 个导出符号，diff 为空）。
  - 链接动态库列表（`otool -L`）与基线 **100% 一致**（diff 为空）。
  - 新增 8 个未定义导入符号（`_method_getReturnType`、`_objc_autorelease`、`_objc_getProtocol`、`_objc_release_x21`、`_objc_retain_x20`、`_objc_retain_x8`、`_os_unfair_lock_lock`、`_os_unfair_lock_unlock`）已全部在 22H374 DSC 的 `libobjc.A.dylib` 与 `libsystem_platform.dylib` 导出表中逐一核验存在。

### 4.3 仓库卫生门禁

- `python3 tools/zizhan/tests/repo-hygiene.py` 全项通过（零宿主机私有路径、零局域网 IP、零失效内部链接、Python/Shell 语法全绿）。

---

## 五、后续合入与实机验收建议

1. **当前隔离状态**：本分支（`wip/2026-12-18-host-rq9-safari-uaf-fix`）保持离线独立就绪，不干扰冻结基线与当前实机门禁波次。
2. **后续合入步骤**：待当前门禁窗口结束后，将本分支无痛 rebase/cherry-pick 至目标集成分支，并按常规流程同步 `check-daily-use-host.py` 挂接与 `porting.toml` 证据登记。
3. **真机验收标准**：构建包含该补丁的候选 OS 窗口后，在 `MobileSafari` 冷启日志中确认两条 `MobileSafari SyncAgent UAF guard installed on ...` 安装记录，连续多波次 Safari 日用与 Bilibili 播放压测验证 `MobileSafari` 崩溃率归零，并完成独立 Carbon 全功能交付回归。
