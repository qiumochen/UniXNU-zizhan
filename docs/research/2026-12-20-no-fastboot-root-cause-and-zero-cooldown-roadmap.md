# SM8475 (`zizhan`) `NO_FASTBOOT` 双层硬件成因定案与零冷静窗迭代架构

- 日期：2026-12-20（UTC+8）
- 来源：Mac Studio 前置 USB-C（`05ac:8009`/`05ac:800a` 伴侣集线器）与后置原生雷电 4 口（`AppleHPMInterfaceType10` + `AppleSynopsysUSB40XHCI`）实时 `IORegistry` 硬件寄存器对照、`abl_b`（`LinuxLoader.efi`）与 `recovery_b`（`init.recovery.qcom.rc`）二进制审计、加固版双系统启动菜单实机闭环记录
- 时效：长期适用（直至切换为 UFS ESP 动态内核加载）
- 一句话结论：`NO_FASTBOOT` 并非线材或前面板桥接芯片偶发故障，而是手机侧 `ABL`（`UsbConfigDxe`）在短驻留热重启后未拉起 USB 2.0 `D+` 握手电阻，叠加 Apple Silicon 后置雷电口 eUSB2 中继器对 `ABL Fastboot` 的 `SET_ADDRESS` 兼容缺陷；通过启用加固版双启动菜单 + UFS ESP 动态内核更新，可将日常内核/用户态迭代彻底从 `ABL Fastboot` 与 41 分钟冷静窗中解耦。

---

## 一、两层硬件根因实证

### 1. 手机侧主因：`ABL` `UsbConfigDxe` 未开启 `D+` 1.5 kΩ 上拉

在从未参与过历史压力轮次的后置原生雷电 4 端口（`Port-USB-C@1`）上，当 Android 开机驻留不足 40 分钟即热重启切入 `ABL Fastboot` 时，宿主机 Type-C PD 控制器（`AppleHPMInterfaceType10`）寄存器实测如下：

| 寄存器字段 | 实测值 | 物理含义 |
| --- | --- | --- |
| `ConnectionActive` | `Yes` | Type-C CC 通道物理连接正常 |
| `IOAccessoryUSBConnectString` | `"Device"` | 手机 `Rd`（5.1 kΩ）下拉识别正常 |
| `DataRoleDescription` | `"Host"` | 宿主机已切为 USB Host 并正常供出 VBUS |
| `TransportsActive` | `("CC")` | **仅有 CC 活跃，`USB2` 与 `USB3` 均未激活** |
| `USB2 DataRateDescription` | `"None"` | **手机未在 `D+` 上拉起 High-Speed/Full-Speed 握手电平** |

对照同端口、同一根线缆切入原厂 `Recovery`（「连接小米助手」）或 `Android` 时的表现：
- 原厂 `recovery_b` 内置 `init.recovery.qcom.rc` 在开机 `init` 阶段由完整 Linux 5.10 内核 `dwc3-msm` 驱动强制执行 `a600000.ssusb/mode: idle -> peripheral` 硬件复位，**无需任何冷静窗、100% 在 1 秒内完成枚举**（包括由 `adb reboot fastboot` 切入的 Linux 用户态 `fastbootd`）。
- 反之，手机 `ABL` 内的精简 UEFI `UsbConfigDxe` 依赖 `pm8350b` Type-C 附着状态翻转才启动 `DWC3` `RUN_STOP`；当 Android 侧 ADSP `pmic_glink` / `ucsi_glink` 刚在短驻留或重负载 ADB 后热重启时，`ABL` 读到的附着状态未刷新，既不主动开启 `D+` 上拉，也无后台自检重连轮询。

### 2. 宿主机侧次生边界：后置雷电口 eUSB2 中继器 `SET_ADDRESS` 失败

在后置雷电 4 口处于 `ABL Fastboot` 期间执行物理拔插，手机 `pm8350b` 收到 CC 边沿中断后确实拉起了 `D+`（`usb-drd0-port-hs` 的 `kPortStatConnectCount` 递增），但 `AppleSynopsysUSB40XHCI` 随即记录：

- `Usb2Repeater = Yes`
- `kPortStatAddressFailureCount = 1`
- `kPortStatEnumerationFailureCount = 1`

即 Apple Silicon 原生雷电口所带的 eUSB2 电平中继器与高通 `ABL` 早期 `UsbfnDwc3` 在 `SET_ADDRESS` 阶段存在时序不兼容（对 Linux 内核 `dwc3-msm` 驱动下的 `Android` / `Recovery` / `fastbootd` 则 100% 兼容）。前置 USB-C 端口因经由内部 3.3 V USB 2.0 集线器（无 `Usb2Repeater`），在端口彻底断电释放后可正常完成 `ABL Fastboot` 枚举，但连续约 20 轮零拔插热切换后仍会累积触发手机侧 `pm8350b` 状态锁存。

---

## 二、分层根治方案（彻底告别 41 分钟冷静窗）

### 1. 已实机落地（第一阶段）：加固版 `boot_b` 双启动菜单 + 无线双向切换

- **彻底绕开日常启动对 `ABL Fastboot` 的依赖**：`boot_b` 刷入经 `check-m3-standalone.py` 预检与整盘回读校验的加固版双启动镜像（`0x880000000` `> 4 GiB` 保留区 256-bit 交接魔数 + 120 s 硬件看门狗 + `direct = 0` 热复位干净回落原厂内核）：
  - 开机默认 10 秒倒计时自动进入原厂 **Android**（无需电脑、不卡死、不掉槽位）；
  - 菜单选择 **`iPadOS 18 (zizhan)`** 直接加载 8 核 `v68` iPadOS 18.7.10；
  - 从 iPadOS 执行 `zctl.py reboot android`（或调试页点击 `Reboot Android`）可直接无线热重启回菜单并在 10 秒后自动回到原厂 Android，**全程零 USB 连线、零按键、零冷静窗**。
- **保留 100% 原厂 `recovery_b` 独立救砖生命线**：
  - 严禁覆盖 `recovery_b` 为非 v4 大 ramdisk 镜像。保留原厂 `recovery_b` 后，任何极端槽位异常（如 `slot-unbootable:b=yes`）均可通过「电源键 + 音量上键 → 连接小米助手 → `adb reboot fastboot`」进入 Linux 内核驱动的 `fastbootd`，0 秒冷静窗执行 `fastboot set_active b` 或恢复分区。

### 2. 下一阶段演进（第二阶段）：M4 UFS ESP 动态内核加载（免重刷 `boot_b`）

为进一步消除「每次重编 XNU 内核需更新一次 `boot_b`」的开销，按已就绪的 `tools/zizhan/mac/zizhan-esp-stage.py` 与 `tools/zizhan/mac/build-m4-dualboot.py` 推进：
1. 在 `/data/hackios/esp.img` 建立固定物理扇区的 FAT32 切片（通过 `UniXNU` 原生 `[[block_slice]]` 挂载，**零改动 GPT 分区表**）；
2. 将 `kernel.macho`、`kernel.macho.adt` 与多槽位 `unixnu.toml` 放入 `esp.img`；
3. 后续编译完新内核后，仅需在 Android 或 iPadOS 下通过局域网 / 有线 ADB 更新 `esp.img` 内对应文件（约 1–2 秒）并软重启，即可在 15 秒内启动新内核验证，保留上一版已知良好内核作为菜单同屏一键回退项。

### 3. 工具链防呆护栏

1. **严禁给 `ci_boot_ufs.sh` 传入 `CPUS=4`**：该脚本中的 `CPUS` 参数直接透传为 XNU ADT `cpu_count`（而非主机编译并发数），在 SM8475 异构 4+3+1 架构下设为 4 会屏蔽全部大核与超大核导致卡在早期控制台日志页；编译并发统一通过构建脚本的 `-j4` 控制，镜像打包固定保持 8 核（`cpu_count=8`）。
2. **凡需分区恢复优先走 Linux `fastbootd`**：当需要执行 `set_active b` 或分区级恢复而 `ABL Fastboot` 未握手时，优先通过 Android `adb reboot fastboot` 或原厂 Recovery「连接小米助手 → `adb reboot fastboot`」走 Linux `dwc3-msm` 通道，不再等待 41 分钟 `ABL` 冷静窗。
