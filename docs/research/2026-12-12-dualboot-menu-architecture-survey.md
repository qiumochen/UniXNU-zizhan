# 高通骁龙（SM8475 / MIX Fold 2）双系统启动引导与菜单架构调研

- **日期**：2026-12-12
- **适用对象**：Xiaomi MIX Fold 2（`zizhan`, SM8475 / Gunyah EL1, A/B 分区含独立 `boot_b` 192 MiB + `recovery_b` 100 MiB + `logfs` 8 MiB + `rescue` 128 MiB）
- **调研缘由**：2026-12-12 实机再次暴露现有 M3 `boot_b`（A' DRAM magic + 暖重启）方案的根本短板——暖重启丢 magic 会陷入“XNU 菜单 → 默认安卓 → 暖重启”循环，不仅不优雅，还存在连撞 ~7 次触发 ABL 掉槽到旧 `slot_a` 的风险。
- **一句话结论**：**不要再让「默认进安卓」经过 UEFI + DRAM magic 暖重启！** 业界在高通 SM8xxx 上最健壮且优雅的架构是把逻辑彻底倒置——**底层切流（`recovery_b` 原生隔离 或 `BootShim` 默认直通 Android + 持久化一次性触发/按键拦截）** + **内核存储解耦（UEFI 仅占 ~2 MiB，从 UFS FAT/ESP 动态加载最新 `kernel.macho` 与 `unixnu.toml`，告别焊死在 `boot_b` 里的 96 MiB 固定包）** + **按需升级图形触控菜单（LVGL / `SimpleInit` 或 `rEFInd` 风格）**。

---

## 1. 复盘：我们当前 M3 方案（`boot_b` A' DRAM magic）的四大病根

参考实测记录（`BootShim.S`、M3 打包流程、2026-11-22 / 2026-12-12 实机现象）：

1. **路径倒置（最常用的 Android 反而最绕）**：每次正常开机都要先加载 192 MiB 的 `boot_b` → 跑完 UEFI 初始化 → 展示 10 秒纯文字菜单 → 默认选中 Android → 往物理内存 `0x880000000` 与 `0x85600000` 写 128×`0x5241` → **PSCI 暖重启** → ABL 重载 `boot_b` → BootShim 命中 magic 后才跳到原厂 Android 内核。
2. **DRAM 跨暖重启留存 magic 本质脆弱**：一旦某次复位清了 DRAM 或被 ABL 读盘缓存冲掉（如 2026-11-23 曾循环 4–8 分钟、2026-12-12 跑完 `ramoops-dump.img` 后再次复现），就会循环卡在菜单，且连续未标记启动成功约 7 次会触发 ABL 自动回退到旧固件的 `slot_a`。
3. **96 MiB iPadOS 内核焊死在 `boot_b` 中，升级极不优雅**：每次内核迭代，都必须重新刷写 `boot_b` 才能离线用上新内核。
4. **UI 与硬件交互简陋**：纯文字 UEFI 菜单、无触控/图标/多版本切换；同时 11-22 已实证，只要先进入了带高通闭源 `TzDxeLA / ScmDxeLA / ShmBridge / UFSDxe` 的 UEFI，就无法直接无重启跳回 Android（会在 `mount_all` 挂进 Mi Recovery）。

---

## 2. 同类开源项目方案横向调研（6 条路线）

### 路线 1：`recovery_b` 原生分区隔离 + 一键 `reboot recovery` / 音量上呼出（推荐，零改造最快最稳）
- **代表项目**：postmarketOS（将 `lk2nd` / UEFI 刷入 `recovery` 分区）、部分 Renegade / Mindows 双系统无损方案。
- **硬件前置核实（MIX Fold 2 实盘分区表）**：
  - `boot_b`（`/dev/block/sde43`）：**192 MiB** —— **100% 恢复为原厂 `boot_b.stock.img`**。
  - `recovery_b`（`/dev/block/sde56`）：**100 MiB（`104,857,600 B`）** —— MIX Fold 2 拥有独立的 `recovery_b` 分区。
  - 纯 UEFI 壳（不含 96 MiB ramdisk）仅 **~1.8 MiB**；即使暂时打包完整 `pong-xnu-initial.img`（~98 MiB）也落入 100 MiB 内。
- **核心机制**：
  - 正常开机 / 从 iPadOS 重启 → ABL 直接走 **100% 原厂未改动的 `boot_b`**，零 BootShim、零 UEFI、零暖重启、零循环重启、零掉槽风险。
  - 想进 iPadOS 时：**① 在安卓里点一键快捷方式（root 执行 `reboot recovery`）**，或 **② 关机/重启时按住「电源 + 音量上」** → ABL 原生引导 `recovery_b` 里的 UEFI / 菜单直进 iPadOS。
- **优缺点**：
  - 健壮性满分：Android 主引导链完全原厂化，绝无循环/掉槽风险；iPadOS 里重启自然回 Android。
  - 实现最简单：几乎不改 `BootShim` 汇编，利用 ABL 原生 `recovery` 分支即可。
  - 需提前实测一项硬件前提：高通 ABL 走 `recovery_b` 启动路径时，传给内核的 FDT / DRAM 窗口 / UFS / Gunyah 权限是否与走 `boot_b` 完全一致（须先静态核查 `abl_b`，任何分区刷写须由维护者本人在场明确授权）。

### 路线 2：「倒置触发」BootShim 默认直通 Android + 持久一次性信号 / 按键拦截（推荐，保留原厂 Recovery）
- **代表项目**：Project Aloha（`Mu-Aloha` / `SurfaceDuoPkg`）BootShim 早期按键分支、`lk2nd` PMIC GPIO 拦截、Asahi `m1n1` 固件级路由思想。
- **核心机制**：
  - `BootShim` 处于 EL1、MMU 关闭、在 UEFI 和高通闭源 DXE 启动之前执行（2026-11-22 `ZIZHAN_FORCE_ANDROID=1` 已实机实证从 `BootShim` 直跳原厂 Android 内核 28 秒正常进系统、零污染）。
  - **默认分支 = 0 ms 直跳原厂 Android 内核**（不进 UEFI、不暖重启、零 DRAM magic、零循环风险）。
  - **仅在满足以下任一条件时进入 UEFI 菜单 / iPadOS**：
    1. **持久化一次性触发位**：Android 侧一键工具写入 **PMIC SDAM 保留寄存器（`PongBootReset.h` 已实机验通 SPMI MMIO 读写）** 或 UFS `misc` / `androidboot.bootreason` 标志，`BootShim` 读取命中后立刻清零并进入 UEFI；
    2. **硬件兜底按键**：开机瞬间按住 **音量上键**（`BootShim` 轮询 PMIC/TLMM GPIO 状态），不依赖安卓即可随时呼出 UEFI 菜单。
- **优缺点**：
  - 健壮性极高：即使 UEFI 或 iPadOS 崩溃，断电/强制重启后触发位已清零，必然 0 ms 安全直进原厂 Android。
  - 保留原厂 Mi Recovery（不占 `recovery_b`）。
  - 需修改 `BootShim` 补充 ~30–50 行 SPMI SDAM / GPIO 读取逻辑并用宿主+RAM 测试验透。

### 路线 3：内核与引导解耦（UFS FAT/ESP 动态加载 `kernel.macho` + `unixnu.toml`）——强烈建议叠加在路线 1 或 2 上
- **代表项目**：Renegade Project (`edk2-msm`)、Asahi (`m1n1` + ESP)、UniXNU 原生多卷扫描机制（`UniXNULib/Config.c` 原生遍历 `EFI_SIMPLE_FILE_SYSTEM_PROTOCOL` 卷查找 `\EFI\UniXNU\unixnu.toml`）。
- **核心机制**：
  - `boot_b` / `recovery_b` 里只放 **~1.8 MiB 的纯 UEFI 壳**（不再塞 96 MiB 固定 `PONGFAT`）。
  - `kernel.macho`、`DarwinBoot24.efi`、`unixnu.toml` 和多个版本（稳定版 / 测试版 / 回退版）放在独立 FAT/ESP 空间（如只读验证的未用 `rescue` 128 MiB 分区或固定块偏移镜像）。
- **收益**：在安卓侧拷贝新内核即可免刷 `boot_b` 热更新 iPadOS 内核，并保留多版本一键回退。

### 路线 4：图形触控启动菜单（`BigfootACA/simple-init` LVGL / 极简自绘 GOP 卡片菜单）——UI 层叠加升级
- **代表项目**：`BigfootACA/simple-init`（Renegade Project 标配 LVGL 触摸+音量键 UEFI 菜单）、`rEFInd`。
- **注意边界**：只解决 UI 交互体验，不能消除高通闭源 `TzDxeLA/UFSDxe` 启动后不能直接回 Android 的问题——必须先以路线 1 或 2 解决底层健壮性，再升级图形菜单。

### 路线 5：`WOA-Helper` / Mindows 双镜像 `dd` 互刷 `boot_b`（不推荐）
- 每次切换都写 UFS 分区；一旦 iPadOS 启动崩溃，机内无法自己写回 `boot_b`，失去独立回安卓能力。

### 路线 6：`U-Boot` (`qcom_defconfig`) 替代 UEFI（不推荐）
- SM8475 上游 U-Boot 缺 MIX Fold 2 完整面板/UFS/Gunyah 适配，重写 `DarwinBoot24.efi` 依赖的 Mu-Silicium HOB 与协议成本极高。

---

## 3. 综合对比与分阶段推荐架构

| 维度 | 现状 M3 (`boot_b` A' DRAM magic) | 路线 1 (`recovery_b` 隔离) | 路线 2 (`BootShim` 倒置直通) | 路线 1/2 + 路线 3 (UFS/ESP 解耦) + 路线 4 (图形菜单) |
| --- | --- | --- | --- | --- |
| 日常开机进安卓速度 | 慢（进 UEFI + 10s 菜单 + 暖重启） | 极快（100% 原厂直进） | 极快（0 ms BootShim 直跳） | 极快 |
| 防循环重启 / 防掉 `slot_a` | 依赖 DRAM magic，已复现循环 | 100% 根治 | 100% 根治 | 100% 根治 |
| 离线热更 iPadOS 内核 | 焊死在 `boot_b` | 需叠加路线 3 | 需叠加路线 3 | 安卓侧拷文件即更，多版本回退 |
| 保留原厂 Mi Recovery | 保留 | 被占用（可 fastboot 临时进） | 完整保留 | 视底层选 1 或 2 |
| 菜单交互与颜值 | 纯文字 | 纯文字（可叠加路线 4） | 纯文字（可叠加路线 4） | LVGL / GOP 卡片大图标菜单 |

### 分两步推进（全部先做零分区刷写的纯主机/RAM 预研，任何分区操作须维护者本人在场授权）
1. **第一步（底座重构 — 根治循环重启 + 免刷热更内核）**：先纯主机核实 `abl_b` 进 `recovery_b` 的 FDT/DRAM/UFS/Gunyah 权限边界、`BootShim` PMIC SDAM/GPIO 读位逻辑，以及 `UniXNU` 从 UFS FAT 动态加载 `unixnu.toml`/`kernel.macho` 的原盘解析路径。
2. **第二步（交互升级 — 优雅体验）**：评估轻量 GOP 卡片菜单 vs LVGL `SimpleInit` 内存/帧缓冲预算与音量键/触控输入集成方案。
