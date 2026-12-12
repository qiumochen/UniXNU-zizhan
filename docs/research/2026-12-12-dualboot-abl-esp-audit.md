# MIX Fold 2 (`zizhan`) 双系统引导分区、`abl_b` 启动链与 `UniXNU` UFS/ESP 动态加载二进制审计 (`DU-774`)

- **日期**：2026-12-12
- **状态**：纯主机只读二进制与源码审计完成（**零分区刷写、零修改密封锚点 `uefi-zizhan`**）
- **关联文档**：`docs/research/2026-12-12-dualboot-menu-architecture-survey.md`、`docs/research/2026-12-12-dualboot-gop-menu-design.md`
- **一句话结论**：原厂 `abl_b`（`LinuxLoader.efi`）二进制证实 `recovery_b`（100 MiB）在写入 `kernel_size > 0` 的 boot v4 镜像时可直接走 `"Booting Into Recovery Mode"` 独立加载内核（Unlocked 下放行 AVB 并发送同一 `Milestone Call`）；同时 `UniXNU` `Config.c` 已原生支持多卷扫描 `\EFI\UniXNU\unixnu.toml` 与 `[[block_slice]]`，可通过无 `unixnu.toml` 的极简 UEFI 壳体 + UFS 固定 FAT/ESP 文件彻底解耦 `boot_b`/`recovery_b` 的空间与镜像更新耦合。

---

## 一、原厂分区镜像头实测清单（只读离线备份核查）

以下数据来自本机离线保存的 MIUI V14.0.15.0 原厂分区镜像头（只读解析，未触碰手机任何分区）：

| 分区镜像 | 总容量 | 头部魔数 / 格式 | 关键字段实测 | 对双系统架构的含义 |
| --- | ---: | --- | --- | --- |
| `boot_b` | 192.00 MiB | `ANDROID!` boot v4 (`hdr_size=1584`) | `kernel_size=46,698,068 B` (44.53 MiB), `ramdisk_size=1,943,230 B` (1.85 MiB) | 足够容纳完整倒置 `BootShim` + 极简 UEFI 壳体 + 原厂 Android 内核（共约 47 MiB，远小于 192 MiB） |
| `recovery_b` | 100.00 MiB | `ANDROID!` boot v4 (`hdr_size=1584`) | `kernel_size=0`, `ramdisk_size=25,531,626 B` (24.35 MiB) | 原厂采用 `kernel_size=0` 复用 `boot_b` 内核 + `recovery_b` ramdisk；一旦写入 `kernel_size > 0` 独立镜像，将触发 `abl_b` 直接引导分支 |
| `vendor_boot_b` | 96.00 MiB | `VNDRBOOT` v4 (`page_size=4096`) | `ramdisk_size=21,699,616 B` (20.69 MiB) | 保持原厂只读不动；Android 正常启动与恢复模式共享 |
| `rescue` | 128.00 MiB | `ext2/3/4` (`0xef53`) | 128 MiB 空 ext4 文件系统（非 FAT32） | 默认不可直接被 UEFI `SimpleFileSystem`（仅支持 FAT）挂载，若要复用需格式化或保留不动改用 `userdata` 固定 FAT 切片 |
| `abl_b` | 8.00 MiB | ELF32 包装 + LZMA UEFI FV (`0x1078`) | 解压 FV 体积 `1,142,984 B`，首 `MZ` 位于 `0xb8` | 包含完整 Qualcomm `QcomModulePkg` `LinuxLoader.efi` |

---

## 二、`abl_b` (`LinuxLoader.efi`) 二进制字符串与启动链证据

对原厂 `abl_b` 偏移 `0x1078` 处的 LZMA UEFI Firmware Volume 解压后，定位到以下决定双系统可行性的精确证据：

1. **双分支 Recovery 加载逻辑（`0xd785a` vs `0xd7876`）**：
   - 当 `recovery_b` 镜像头 `kernel_size == 0`（原厂 Mi Recovery 默认形态）：`abl_b` 走 `"Booting into Recovery Mode via Boot"`（`0xd7876`），从 `boot_b` 读取内核并与 `recovery_b` ramdisk 拼装。
   - 当 `recovery_b` 镜像头 `kernel_size > 0`（独立 UEFI/BootShim 镜像形态）：`abl_b` 走 **`"Booting Into Recovery Mode"`**（`0xd785a`），直接加载并跳转到 `recovery_b` 内的内核字段。
   - 配套边界检查字符串（`0xdce3d` / `0xdd0d4` / `0xdd113` / `0xdd36c`）均面向 boot v3/v4 镜像头尺寸与 ramdisk/dtbo 溢出校验；`0xd7c70` `"Invalid vendor_boot partition. Skipping"` 表明即使无定制 `vendor_boot` 也不会硬失败。
2. **Unlocked Bootloader AVB 放行与 TZ Milestone Call（`0xd7bd7` / `0xd7944`）**：
   - `0xd7bd7`：`"State: Unlocked, AvbSlotVerify returned %a, continue boot"` —— 解锁状态下 `recovery_b` 自定义镜像无需 OEM 签名即可放行。
   - `0xd7944`：`"Sending Milestone Call"` —— `LinuxLoader` 在跳转内核前调用同一条 `SendMilestoneCall` 路径，进入 EL1 前的 TZ/Hyp 里程碑状态与 `boot_b` 主流程同源。
3. **物理组合键与原厂热键映射（`0x6bc53..0x6bcb7`）**：
   - `0x6bc53`：`"Please Press Volumeup more than 3s to Enter System"`
   - `0x6bc86`：`"Please Press VolumeDown more than 3s to PowerOff"`
   - `0x6bcb7`：`"Please Press VolumeUp then VolumeDown more than 3s to FastbootMode"`
   - 以及 `0x6b751`：`"Fastboot=%d, Recovery:%d"`（常规短按/重启标志进 `reboot-recovery` `0xe5bca`）。
   - **设计启示**：在倒置 `BootShim` 方案中，**音量下（Vol-）留给原厂 Fastboot**，仅将 **短按/保持音量上（Vol+）** 与 **PMIC SDAM 一次性软件触发位** 分配给 UniXNU / 启动菜单，完全不与小米原厂 Fastboot 救砖组合键冲突。

### 仍需一次在场实机核验的唯一硬件前提（不猜测）

- 虽然 `abl_b` 二进制证明 `recovery_b` 走同一 `LinuxLoader` + `Milestone Call`，但 **在 `recovery_b` 路径下 TZ/Gunyah/SMMU 对 UFS/GPU/ADSP/SLPI 的最终运行期权限是否与 `boot_b` 100% 等价**，仍须等用户本人在场授权后做一次受控验证（或首选 **路线 2：倒置 `boot_b` BootShim**，直接天然复用已验证的 `boot_b` TZ/SMMU 上下文，零权限差异风险）。

---

## 三、`UniXNU` `Config.c` UFS / ESP 动态加载机制审计

对本机冻结的 `UniXNU` 源码 `package/UniXNUPkg/Library/UniXNULib/Config.c` 的只读审计确认了两项关键能力（无需修改 `UniXNU` 核心加载逻辑即可解耦 96 MiB 固定包）：

1. **多卷自动发现 `unixnu.toml`（`UniXNUConfigLoad`, L1528–1563）**：
   - 加载优先级：`Self->DeviceHandle`（启动 `UniXNU.efi` 的卷，如内存 `PONGFAT`）优先；若该卷不存在 `\EFI\UniXNU\unixnu.toml`（且无解析错误），`Config.c` 自动调用 `gBS->LocateHandleBuffer(ByProtocol, &gEfiSimpleFileSystemProtocolGuid, ...)` 依次扫描 **所有 UEFI 可见 FAT 卷**（包括 UFS `logfs` / 独立 ESP 分区 / 虚拟块设备暴露的 FAT 卷）。
   - **关键陷阱**：当前 M3 镜像把 `unixnu.toml` 与整份 `kernel.macho` / `adt` 一起塞进了 `PONGFAT`，导致 `Self->DeviceHandle` 总是命中且整个 `boot_b` 膨胀至 ~96 MiB，每次更新内核都必须重打包整个 `boot_b`。
   - **解耦方案**：极简 UEFI 壳体镜像（仅 `BootShim` + `UEFI FD` + 极简 `BOOTAA64.EFI`/`UniXNU.efi`，约 `2.5–3.5 MiB`）**不内嵌 `unixnu.toml`**，而是让 `UniXNUConfigLoad` 自动从 UFS FAT 卷加载 `\EFI\UniXNU\unixnu.toml`、`kernel.macho`、`kernel.macho.adt` 及固件切片。
2. **原生 `[[block_slice]]` 零 GPT 分区表改动支持（`Config.c`, L1431–1458）**：
   - `UniXNU` 已内置 `[[block_slice]]` 解析（字段 `partition`, `name`, `offset`, `length`, `writable`, `enabled`），可将 `userdata` 上固定物理扇区（pin 过的连续镜像文件，例如 `/data/hackios/esp.img` 或现有 `root-64g.img`）直接映射为 UEFI 块设备。
   - **收益**：无需调整任何 GPT 分区大小或冒险动 `userdata` 边界；Android 端可直接挂载或覆盖更新 `/data/hackios/esp.img` 中的 `kernel.macho` / `unixnu.toml`，实现「Android/macOS 零刷分区更新 iPadOS 内核」。

---

## 四、推荐的双路线对比与零刷写前置验证路径

| 维度 | 路线 A（首选稳妥）：倒置 `boot_b` `BootShim` + 极简 UEFI 壳 + UFS ESP | 路线 B（备选纯隔离）：`recovery_b` 独立壳 + 原厂 `boot_b` 零修改 |
| --- | --- | --- |
| 日常冷启 Android 耗时与可靠性 | **0 ms 跳转原厂内核**（复用已实机验证 `ZIZHAN_FORCE_ANDROID=1` 路径，零 UEFI 启动、零 DRAM 魔数丢失循环） | 原厂 `boot_b` 零改动，100% 原始路径 |
| TZ / SMMU / GPU / SLPI 权限等价性 | **100% 等价**（原生 `boot_b` 上下文） | 需一次在场实机核验 `recovery_b` 下无 TZ 额外降权 |
| 切换进入 iPadOS 方式 | Android 快捷方式写 PMIC SDAM 一次性位重启，或开机按住 Vol+ 进 GOP 菜单 | `adb reboot recovery` / Android 快捷方式「重启到恢复模式」或开机按住 Vol+ |
| 保留原厂 Mi Recovery | 100% 保留 `recovery_b` 原厂恢复能力 | 需放弃或从菜单链回原厂 Recovery |
| 内核/DTB 更新方式 | 更新 UFS ESP / `esp.img` 文件，**无需重刷 `boot_b`** | 更新 UFS ESP / `esp.img` 文件，**无需重刷 `recovery_b`** |
| 崩溃/断电自恢复 | SDAM 触发位在进 UEFI 前已原子清零 → 下次自动 0 ms 回 Android | 常规冷启自动回原厂 `boot_b` Android |

### 严格零刷写实施步骤（当前阶段全部主机可测，刷写必须等用户在场授权）

1. **纯主机验证（本阶段已完成/进行中）**：
   - `DU-774`（本文档）：`abl_b` / `recovery_b` / `Config.c` 二进制与源码定界。
   - `DU-775`：`userland/zizhan-bootshim-policy.h` 倒置 BootShim 状态机与 ASan/UBSan 全路径单测（覆盖 SDAM 一次性读清、Vol+ 去抖、Vol- Fastboot 避让、损坏偏移兜底）。
   - `DU-776`：`docs/research/2026-12-12-dualboot-gop-menu-design.md` + `userland/zizhan-gop-menu-layout.h` 自绘 GOP 卡片菜单设计、资源预算与主机几何测试。
2. **未来用户在场授权后的受控验证（当前严格禁止）**：
   - 先仅通过 `fastboot boot`（纯内存、零写入）加载新版极简 UEFI 壳 + GOP 菜单，确认 Android 默认直通、Vol+ 进菜单、UFS ESP 引导 iPadOS 均 100% 稳定；
   - 经用户本人在场逐项确认后再择机讨论是否刷入 `boot_b` 或 `recovery_b`。
