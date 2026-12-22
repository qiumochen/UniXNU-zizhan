# 2026-12-22 Phase 105：M4 `boot_b` 零冷静窗落盘与 `v104` 六轮实机波次

- 日期：2026-12-22（UTC+8）
- 代码基线：`origin/main` `d6d1aba`（含 PR #99 实机坐标校准与 PR #100 防自动锁屏及 CNTV 唤醒校验）
- 内核基线：双配置 `v71`（GPU `f2b6bc1236cf…`，预链 `751be56bb70a…`），保持 32 槽 GPU 窗口分配
- 活动根卷：64 GiB 根卷 `v104-64g`（`pong_shngroot_4k=87919104`，`os_sha256=b6db1a645d46…`）
- 图形栈更新：Mesa `0007` 4K 签名 `libvulkan_freedreno.dylib`（`264c1e5d4fb6…`）
- 保护边界：仅通过用户态 `fastbootd` 刷写 `boot_b`；原厂 `boot_a`、`recovery_b` 与回退卷均保持原样

## 一、核心结论

1. **M4 `boot_b` 零冷静窗方案已实机全量落地（`DEVICE_VERIFIED`）**。三阶段验收一次通过，后续测试不再依赖 `ABL Fastboot`，彻底免除 42 分钟冷静窗。
2. **`v104-64g` 根治多应用并发假性 `DeviceLost`（`DEVICE_VERIFIED`）**。`UAT-23` 10/10 通过，`Maps` 在 `512 MiB` 槽位零 OOM、零 `SIGABRT`、零 `DeviceLost`。
3. **休眠复网与 `SameBoy` 实机通过（`DEVICE_VERIFIED`）**。`UAT-48` 10 轮恢复最慢 `765.8 ms`；`UAT-54` `SameBoy` 实机渲染通过，总表升至 **91/100**。
4. **校准脚本与 `standby120` 镜像已就绪（`HOST_VERIFIED`）**。`UAT-29`/`32`/`26`/`27` 脚本已校准，8 核静音 `standby120` 镜像已补齐 `zizhan_sleep_wake_s=900`。

## 二、M4 动态 ESP `boot_b` 三阶段落盘实证（`DEVICE_VERIFIED`）

| 阶段 | 执行方式 | 耗时 | 关键校验与结果 |
| --- | --- | --- | --- |
| Stage 1 内存演练 | `rehearse-ram` 零写入 | `189.7 s` | `ZIZ1SHOT` 武装 `95d587cbedf5…`，跳前清零回读全零，`0` 红线 |
| Stage 2 刷写 `boot_b` | 用户态 `fastbootd` | `5.28 s` | `is_userspace=yes`，仅刷 `boot_b`，192 MiB 回读 `aafb90d700ed…` |
| Stage 3 三步验收 | `zero_abl_fastboot=true` | `222.4 s` | 10s 回原厂 Android、直进静音 `v71`、软重启回原厂全通 |

- Stage 1 零写入演练：在内存中验证 `Clear-Before-Jump` 跳前清零链路，启动后回读保留扇区确认 `all_zero=true`，内核红线 `0`。
- Stage 2 安全刷盘：用户态 `fastbootd` 仅写入 `boot_b`（`192 MiB` 整盘回读匹配 `aafb90d700ed…`）。刷后回读核实原厂 `boot_a`（`f0f85a1bacc3…`）与 `recovery_b`（`31eafc7baa51…`）分毫不差。
- Stage 3 免冷静窗循环：默认 10 秒菜单进原厂 Android 用时 `71.5 s`；`esp-oneshot` 直进 8 核静音 `v71` 用时 `76.7 s`（`0` 红线）；`zctl reboot android` 软重启回原厂 Android 用时 `74.1 s`，回读确认 `ZIZ1SHOT` 保持全零。

## 三、`v104-64g` 整盘激活与六轮零冷静窗实机波次

机内已通过增量刷写并整盘回读激活 `v104-64g`（合入 Mesa `0007` 补丁版 `libvulkan_freedreno.dylib` `264c1e5d4fb6…`，`os_sha256=b6db1a645d46…`）。随后依托 M4 `boot_b` 连续跑完 6 轮 0 秒等待、0 次进 `ABL Fastboot` 的实机波次：

| 波次 / 子项 | 证据级别 | 核心实机数据与结论 |
| --- | --- | --- |
| `UAT-23` `Maps 512 MiB` | `DEVICE_VERIFIED` | **10/10 PASS**；15 应用加 5 轮复访，`live_peak=376 MiB`、`DeviceLost=0`、`0/13` 红线 |
| `UAT-48` 休眠唤醒复网 | `DEVICE_VERIFIED` | **10/10 PASS**；10 轮恢复 `min=135.4 ms`、`p50=323.5 ms`、`p90=606.1 ms`、`max=765.8 ms` |
| `UAT-54` `SameBoy` 侧载 | `DEVICE_VERIFIED` | **`DEVICE_RENDER_PASS`**；注入 `/usr/lib/swift` `LC_RPATH`，直装冷启并开菜单 |
| `UAT-40`/`42`/`46`/`iSH` | `DEVICE_VERIFIED`（子项） | 30 轮音频 `startio_healthy`、Safari 12 页零崩溃、16 MiB `111 ms` 落盘与 `iSH` 均通 |
| `UAT-55` `kobi` 复测 | `DEVICE_VERIFIED`（边界） | 设 `FLTEnableImpeller=false` 越过 Metal 初始化运行 `3.58 s` 后 `SIGABRT`，维持边界 |

### 1. `UAT-23`：多应用并发零 `DeviceLost` 与瓦片底图停放

- `Maps` 分配在 `512 MiB` 槽位（`slot 3`），跑完 15 款应用轮巡与 5 轮复访，实测 `live_peak=376 MiB`、`peak=395 MiB`、`refused=0`、`OOM=0`、`SIGABRT=0`。
- 全局 BO 池峰值 `1053/1536 MiB`（`fell_back=0`），内核红线 `0/13`，彻底消除多应用并发下 Turnip 提交繁忙引发的假性 `DeviceLost`。
- 截屏显示顶栏、搜索侧栏与高德水印渲染清晰，但中央矢量街道瓦片仍呈深灰底。该方向已满 3 轮假设验证，按规范诚实归档停放。

### 2. `UAT-48` / `UAT-54` / `UAT-55` 与同批实机子项

- `UAT-48` 休眠复网：10 轮熄屏唤醒后网络全部自动恢复，延迟 `135.4–765.8 ms`（中位数 `323.5 ms`），远低于 `< 3000 ms` 门槛。
- `UAT-54` `SameBoy`：自动注入 `/usr/lib/swift` `LC_RPATH` 并 4K 重签后经 `:8088` 直装冷启，进入 Game Boy 主界面并点开菜单（`mean_abs_diff=58.05`，`0` 崩溃）。第三方兼容总表实机渲染通过数从 `90/100` 升至 **91/100**（安装通过保持 `100/100`）。
- `UAT-55` `kobi`：关闭 Impeller（`FLTEnableImpeller=false`）直装后越过 Metal 初始化，但运行 `3.58 s` 后触发 Flutter 运行时 `SIGABRT`，维持 4 款 Flutter/Impeller 引擎边界。
- 同批已采实机子项：`UAT-40` 30/30 轮静音音频抢占 `startio_healthy`（`0` 次 `-66681`，活跃设备 `fsiz=1024`）；`UAT-42` `MobileSafari` 12 标签页零崩溃且零 WebKit OOM；`UAT-46` 16 MiB `111 ms` 落盘、ZIP 往返与沙盒哈希均通；`iSH` 深水复验通过。
- 校准后待复跑项：`UAT-29`、`UAT-32`、`UAT-26/27` 已基于本轮实机截图坐标与防 2 分钟自动锁屏完成脚本校准（PR #99 / PR #100），待回原厂 Android 后零冷静窗复跑。

## 四、`standby120` 重封装与后续门禁计划（`HOST_VERIFIED`）

| 交付 / 准备项 | 状态 | 关键参数与校验结论 |
| --- | --- | --- |
| `unattended-v71-standby120-silent` | `HOST_VERIFIED` | 零内核重编，`cpus=8`、`pong_autoreset=7800`、`zizhan_sleep_wake_s=900` |
| 新镜像校验与审计 | `HOST_VERIFIED` | SHA-256 `f7fe7a95b0ce…`，`dry-run` 返回 `0` 无拦截，未授权在场包为空 |
| 现有在场候选包（`v103`） | `DELIVERY_GATE_PASS` | `delivery-20261222-v71-v103-attended` 已过门禁 #11，继续保留供按需体验 |

- 下一步计划：回到原厂 Android 后，利用 M4 零冷静窗通道复跑已校准波次与剩余扩展波次（含 `standby120`）。
- `v104-64g` 交付纪律：须先完整跑通独立 Carbon 门禁 #12 并全绿，再封装新版在场有声候选包。

## 五、相关文档

- 当前单页台账：[docs/progress/STATUS.md](STATUS.md)
- 日常可用性总表：[docs/DAILY-USE-READINESS-SUMMARY.zh.md](../DAILY-USE-READINESS-SUMMARY.zh.md)
- 第三方应用兼容表：[docs/APP-COMPAT-MATRIX.zh.md](../APP-COMPAT-MATRIX.zh.md)
- 上一阶段记录：[Phase 104 门禁 #11 与 `UAT-68` 候选包](2026-12-22-phase104-gate11-pass-and-v71-v103-candidate.md)
