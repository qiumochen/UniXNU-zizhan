# XNU iPadOS 18.7 内核补丁全量静态安全审计（UAT-61）

- 日期：2026-12-21
- 基线提交：`4c16c5b1a9d0b55030f8b3d4fcfd59df313de2dd`
- 审计范围：`patches/xnu-ipados18/` 全量 61 个补丁（`0001`–`0062`，无 `0007`）及 `series`
- 自动化门禁：`tools/zizhan/tests/xnu-patch-safety-audit.py`

## 一、结论

**全量 61 个补丁在 4 个核心安全维度全部通过，未发现新的阻塞性内核缺陷。** 全部补丁均通过 `git apply --numstat` 格式校验，与 `series` 清单一一对应，无需改动已实机验证稳定的 `.patch` 文件。上一轮审计问题已在 `0062-zizhan-xnu-audit-fixes.patch` 完成修复。

## 二、四维度核查要点

1. **锁序与睡眠原语**：涉及锁的 14 个补丁中，自旋锁与关中断临界区均未调用睡眠或 `Z_WAITOK` 分配。`0062` 已将 `sysctl_zizhan_dbg_stage_ui` 拆出独立 `stage_ui_lock`，并为 `bt_kctl`、`zizhan_pm_callout` 与 `pong_ramoops` 补齐锁与中断保护。
2. **用户态拷贝边界**：涉及 `copyin`、`copyout`、`copyinstr`、`SYSCTL_IN` 与 `SYSCTL_OUT` 的 9 个补丁均校验上界与非空指针。字符串拷贝均保证 NUL 结尾，未发现未校验的有符号负长度转换。`0062` 已为 `zizhan_cam_frame` 与 `zizhan_dbg_ctl` 补充输出长度钳位。
3. **sysctl 返回码**：全部自定义 `SYSCTL_PROC` 与驱动回调零 `EAGAIN`/`EWOULDBLOCK` 返回。`0047` 与 `0049` 均显式将回调错误中的 `EAGAIN` 转为 `EBUSY`，避免触发 `userland_sysctl()` 内核忙等循环。
4. **可选探针失败回退**：`0002`–`0062` 全量 60 个设备层与特性补丁中 `panic()` 出现次数为 **0**。`0001` 中的 21 处 `panic()` 均属真实致命内核错误（init 失败、pmap 损坏、预链接段畸形、corecrypto 自检失败），符合探针策略。

## 三、全量 61 个补丁分类审计表

### 3.1 基础平台与高敏内核补丁（含锁、拷贝、sysctl 或 panic）

| 补丁编号 | 主题 | 涉及原语 | 审计结果 | 备注 |
|---|---|---|---|---|
| `0001` | `pong-darwin24` 基础移植 | 锁/拷贝/sysctl/panic | PASS | 21 处 `panic` 均属致命错误 |
| `0005` | 线程与手势诊断采样 | 互斥锁/task_lock | PASS | 采样在锁外执行，无持锁睡眠 |
| `0012` | IOMFB SwapWait 阻塞等待 | `IOLockSleepDeadline` | PASS | 50ms 上界，锁配对释放 |
| `0021` | 显示所有者计数与软件排空 | `fSwapLock` | PASS | 短临界区，无阻塞分配 |
| `0026` | BT 系统调用路径追踪 | `copyinstr` | PASS | 定长栈缓冲，判零后使用 |
| `0027` | BT 栈帧采样 | `copyin` | PASS | 16 字节对齐校验，定长 16B |
| `0033` | BT 异常退出回溯 | `copyinstr`/`copyin` | PASS | 预留 NUL 字节，失败写 0 |
| `0035` | `/chosen` 扩展启动参数 | `SYSCTL_STRING` | PASS | 只读启动参数，无 `EAGAIN` |
| `0038` | 传感器设备节点锁保护 | `lck_mtx_lock` | PASS | 最小临界区，锁配对释放 |
| `0040` | minisandbox 扩展签发替身 | `copyin`/`copyinstr`/`copyout` | PASS | 结构体 `_Static_assert` 校对 |
| `0047` | 应用注入与相机 sysctl | 互斥锁/`SYSCTL_OUT` | PASS | 显式钳位 `EAGAIN -> EBUSY` |
| `0049` | 实时调试桥接 sysctl | 互斥锁/`SYSCTL_IN/OUT` | PASS | 长度受限，多处钳位 `EBUSY` |
| `0052` | CS4K 并行校验与 AMFI 缓存 | `lck_mtx` + `kalloc_data` | PASS | 分配位于锁外，无嵌套锁 |
| `0054` | IOSurface SharedEvent | `gSurfaceLock` + 等待 | PASS | `IOLockSleepDeadline` 带超时 |
| `0055` | 第三方容器 IPC 防护策略 | `copyin` | PASS | 对齐与返回值检查完整 |
| `0058` | PMRD 挂起取证日志 | `fWatchdogLock` | PASS | 仅遍历计数与 `IOLog` |
| `0059` | 原生外屏模式与切换 sysctl | `fLock` + `SYSCTL_PROC` | PASS | 权限校验完整，无 `EAGAIN` |
| `0060` | 原生外屏 O-2 辅助显示面 | `IOLockAlloc` + `fLock` | PASS | 分配失败记录日志并回退 |
| `0061` | 输入与 IOMFB 竞态修复 | 原子自旋锁 + `fSwapLock` | PASS | 原子自旋区极短且无睡眠 |
| `0062` | XNU 审计专项修复 | 锁拆分 + 关中断 + 长度钳位 | PASS | 补齐 8 处锁序与上界保护 |

### 3.2 纯逻辑、诊断与驱动辅助补丁（无锁、无拷贝、无 sysctl、无 panic）

以下 41 个补丁均未新增内核锁、用户态拷贝、自定义 `sysctl` 或 `panic()`，统一 diff 与缩进检查全部 **PASS**：

| 分组 | 覆盖补丁编号 | 数量 | 审计结果 |
|---|---|---|---|
| 触控、功放与输入调优 | `0002`, `0008`, `0018`, `0030`, `0042`, `0044`, `0048` | 7 | PASS |
| 显示帧、槽位与表面修复 | `0006`, `0009`, `0011`, `0013`, `0015`, `0020`, `0039`, `0057` | 8 | PASS |
| 调度、内存与电源回退 | `0003`, `0004`, `0010`, `0014`, `0028`, `0037`, `0045`, `0046`, `0050`, `0053` | 10 | PASS |
| 日志、蓝牙与崩溃诊断 | `0016`, `0017`, `0019`, `0022`, `0023`, `0024`, `0025`, `0029`, `0032`, `0034`, `0036`, `0043`, `0051`, `0056` | 14 | PASS |
| 用户态注入与音频挂接 | `0031`, `0041` | 2 | PASS |

## 四、自动化门禁规则

新增 `tools/zizhan/tests/xnu-patch-safety-audit.py`，在主机侧固化以下检查并附带合成负例测试：

1. **格式与清单一致性**：全量补丁必须通过 `git apply --numstat`，且与 `series` 完全一致、符合 `NNNN-(zizhan|pong|qsort)-*.patch` 命名规范。
2. **禁止 sysctl 返回 EAGAIN**：新增 `SYSCTL_PROC` 处理函数内不得出现 `return EAGAIN;` 或 `return EWOULDBLOCK;`。
3. **禁止关中断/自旋锁内睡眠**：`ml_set_interrupts_enabled(FALSE)`、`lck_spin_lock` 或原子自旋锁获取后至释放前，禁止调用 `IOSleep`、`msleep`、`thread_block` 或 `Z_WAITOK` 分配。
4. **拷贝长度与负值防护**：`copyin`、`copyout`、`SYSCTL_IN`、`SYSCTL_OUT` 第三参数禁止出现明显负常量或未校验的裸有符号负偏移表达式。
5. **可选探针零 panic 与缩进安全**：`0002` 及后续补丁禁止新增 `panic()` 调用；新增 C/C++ 单行 `if` 后不得紧跟更高缩进的误导语句。
