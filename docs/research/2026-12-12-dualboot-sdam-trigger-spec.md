# MIX Fold 2 (`zizhan`) Android 侧 PMIC SDAM 一次性切换触发器规范 (`DU-791`)

- **日期**：2026-12-12
- **状态**：纯主机零写入协议规范完成（与 `userland/zizhan-bootshim-policy.h` 常量 100% 对齐，**零硬件写操作、零分区刷写**）
- **关联代码**：`drivers/ArmDTPlatform/BootResetCore.h`、`userland/zizhan-bootshim-policy.h`、`tools/zizhan/tests/zizhan-bootshim-policy.c`

---

## 一、SPMI / SDAM 槽位隔离不变量（与原厂重启原因零冲突）

SM8475 (`zizhan`) 上已由 `drivers/ArmDTPlatform/BootResetCore.h` 与 `PongBootReset.h` 实机验证的 SPMI v7 PMIC 仲裁器事实：

| 参数 | 数值 | 说明 |
| --- | --- | --- |
| SPMI Arbiter Core / Cnfg / Obsrvr / Chnls | `0x0c400000` / `0x0c42d000` / `0x0c440000` / `0x0c500000` | `qcom,ee = 0`（APSS 所有权） |
| SDAM 外设 PPID | `0x071`（PMIC SID 0 基址 `0x7100`） | 断电/热复位保持的非易失刮擦区 |
| **原厂重启原因槽位（严禁复用）** | `BR_REBOOT_CELL = 0x48`（bits 7:1，`0=normal, 2=bootloader`） | 由 ABL、Android `reboot` 与 XNU `PongBootReset` 独占 |
| **倒置 BootShim 专用一次性触发槽位** | **`ZBS_SDAM_TRIGGER_CELL = 0x54`** | 与 `0x48` 偏移相隔 12 字节，互不干扰原厂 `reboot bootloader` / `reboot recovery` |

> **安全前提（实施前必须验证一次只读快照）**：未来在用户本人在场授权下，首次接入前须在 Android root 下只读 dump `sdam@7100` 偏移 `0x54` 在连续 3 次正常重启/充电周期中恒为 `0x00`（证实原厂 MIUI/ABL 未占用该字节）；若被占用则切换至另一经只读证实空闲的 SDAM 字节并同步更新 `ZBS_SDAM_TRIGGER_CELL`。

---

## 二、协议状态字与原子读清状态机

| 字节值 | 常量名 | 语义 |
| --- | --- | --- |
| `0x00` | `ZBS_SDAM_MAGIC_NONE` | 默认态：BootShim **0 ms 直通 Android**，不启动 UEFI、不动 FDT |
| `0x5A` | `ZBS_SDAM_MAGIC_UNIXNU` | 一次性触发：BootShim 先写 `0x00` 并读回验证成功，再启动 Gunyah WDT (120 s) 并进入 UEFI 直启 UniXNU |
| `0x5B` | `ZBS_SDAM_MAGIC_MENU` | 一次性触发：BootShim 先写 `0x00` 并读回验证成功，再启动 Gunyah WDT (120 s) 并进入 UEFI GOP 卡片菜单 |
| 其余任意非零值 | 未知/脏值 | **严格安全失败回落**：视为无效，0 ms 直通 Android（绝不误入 UEFI） |

### 关键防变砖 / 防循环不变量

1. **先清后跳（Clear-Before-Jump）**：BootShim 读到 `0x5A` / `0x5B` 后，**必须在跳转到 UEFI 之前**将 `0x54` 写回 `0x00` 并经 SPMI Observer 通道读回确认 `== 0x00`；若写回或读回验证失败，立即拒绝进入 UEFI 并返回 `ZBS_REASON_SDAM_CLEAR_FAILED` → **0 ms 回落原厂 Android**。
2. **Fastboot 组合键最高优先级**：一旦采样到 `Vol-` 按下（小米原厂 Fastboot 组合键），BootShim 立即顺手清除任何挂起的 SDAM 触发位并退出到原厂链路，绝不抢占救砖 Fastboot。
3. **崩溃/掉电自愈**：因触发位在进 UEFI 前已原子清零，哪怕后续 UEFI、UniXNU 或 XNU 发生任何崩溃/看门狗咬死/电量耗尽，下一次上电必然自动 0 ms 回到原厂 Android。

---

## 三、Android 端一键切换交互流（规划，待用户在场启用）

1. 用户在 Android 桌面点击快捷方式「重启进入 iPadOS」（或「进入双系统菜单」）；
2. Android 侧轻量工具通过 `nvmem` / `spmi` 仅向 `ZBS_SDAM_TRIGGER_CELL` 写入 `0x5A`（或 `0x5B`）并读回核验；
3. 随后执行标准 `svc power reboot`（**不修改**原厂 `0x48` 重启原因槽位）；
4. ABL 加载 `boot_b` → 倒置 `BootShim` 命中 `0x5A` → 原子清零 `0x54` 为 `0x00` → 武装 120 s Gunyah WDT → 进入极简 UEFI 从 UFS ESP（由 `tools/zizhan/mac/zizhan-esp-stage.py` 生成）动态加载 `\EFI\UniXNU\unixnu.toml` 与 `kernel.macho` 启动 iPadOS 18。
5. 当用户从 iPadOS 正常重启、长按电源键复位或电量耗尽再次开机时，`0x54` 已为 `0x00`，手机 **0 ms 直接回到原厂 Android**。
