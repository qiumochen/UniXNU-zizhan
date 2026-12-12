# M4 双系统引导菜单重构就绪报告（零分区写入 / 纯主机 + 纯内存预演包）

- 日期：2026-12-12（UTC+8）
- 状态：**`READY_FOR_USER_FLASH`（路线 2 倒置 0 ms 直通原生 Android 已在实机纯内存 `fastboot boot` 实证 `PASS`；路线 1 1.82 MiB v4 壳体、10 KB `ZizhanMenu.efi`、Android 切换脚本与 UFS ESP 暂存校验工具全套 `HOST_VERIFIED`；严格零物理分区写入，安全边界与落盘/回退剧本全部就绪，待用户在场签收落盘）**
- 关联文档：
  - [双系统启动菜单架构调研](../research/2026-12-12-dualboot-menu-architecture-survey.md)
  - [ABL `recovery_b` 与 UFS ESP 权限审计](../research/2026-12-12-dualboot-abl-esp-audit.md)
  - [PMIC SDAM 触发位规范](../research/2026-12-12-dualboot-sdam-trigger-spec.md)
  - [GOP 图形卡片菜单设计](../research/2026-12-12-dualboot-gop-menu-design.md)
- 密封锚点保护：原始 `uefi-zizhan`、`UniXNU-zizhan`、`m3-standalone-1129` 与 `/data/hackios/root.img` **100% 零改动**；所有构建均在仓库外独立隔离目录 `$ZIZHAN_SRC/work/uefi-zizhan-m4/` 完成。

---

## 1. 为什么 M4 彻底解决 M3 的两大致命痛点

| 痛点 | M3 旧方案局限 | M4 重构根治方案 |
| --- | --- | --- |
| **暖重启掉入菜单/安卓循环** | 默认进入 UEFI，必须依赖 RAM magic `0x5241` 才进 Android；热重启清 RAM 即反复落回菜单 | **路线 1（首选）**：`boot_b` 保持原厂 100% 未动，1.8 MiB 最小 UEFI 放入独立 `recovery_b`（100 MiB），日常开机 0 干预原生 Android；<br>**路线 2（备选）**：`BootShimInverted.S` 反转极性，默认 **0 ms 直通原生 Android**，仅在一次性 `0x494F` 触发位存在时清零 + `dc civac` 后进 UEFI（挂 120 s Gunyah WDT 自动回落） |
| **96 MiB 固定 `PONGFAT` 耦合** | 每次更新内核或启动参数都要重打包并刷写 192 MiB 整个 `boot_b` | `ramdisk_size=0` / `pongfat_embedded_bytes=0`，运行时从 UFS FAT/ESP 动态读取 `unixnu.toml` 与多版本 `kernel.macho`（`zizhan-esp-stage.py` 负责校验和暂存） |
| **纯字符菜单简陋** | 仅支持简单文本行列表 | `tools/zizhan/uefi/ZizhanMenu.c` 编译为 10 KB ARM64 PE32+ `ZizhanMenu.efi`，基于 `userland/zizhan-gop-menu-layout.h` 实现 5 卡片 GOP 图形界面 + 音量键/电源键导航 + 底部倒计时条 |

---

## 2. 本机已构建与校验的产物清单（零分区写入）

所有工具均已通过 `tools/zizhan/mac/check-daily-use-host.py`（ASan/UBSan + Python unittest）：

| 组件 | 仓库源文件 | 独立产物 | 大小 / 格式 | SHA-256（摘要） | 当前状态 |
| --- | --- | --- | --- | --- | --- |
| GOP 图形菜单 EFI | `tools/zizhan/uefi/ZizhanMenu.c` + `userland/zizhan-gop-menu-layout.h` | `$ZIZHAN_SRC/work/uefi-zizhan-m4/out/ZizhanMenu.efi` | `10,240 B` / ARM64 PE32+ (`0xaa64`) | `df2f13db74550536…` | `HOST_VERIFIED` (`DU-802`) |
| 倒置 BootShim | `tools/zizhan/uefi/BootShimInverted.S` + `userland/zizhan-bootshim-policy.h` | `$ZIZHAN_SRC/work/uefi-zizhan-m4/out/BootShimInverted.bin` | `3,583 B` / AArch64 flat bin | `257b87b0ff980572…` | `HOST_VERIFIED` (`DU-804`) |
| **路线 1 预演包** | `tools/zizhan/mac/build-m4-dualboot.py stage-route1` | `$ZIZHAN_SRC/work/uefi-zizhan-m4/out/route1-bundle/m4-route1-recovery-rehearsal.img` | `1,904,640 B` (`1.82 MiB <= 100 MiB`, v4, `ramdisk_size=0`) | `m4-route1-manifest.json` 校验 | `HOST_VERIFIED`（`DU-803` 待在场恢复原厂 `boot_b` + 创建/写入 ESP 后首启验证，严禁无人值守裸跑触发 WDT 落回旧 M3 `boot_b`） |
| **路线 2 预演包** | `tools/zizhan/mac/build-m4-dualboot.py stage-route2` | `$ZIZHAN_SRC/work/uefi-zizhan-m4/out/route2-bundle/m4-route2-inverted-ram-test.img` | `52,842,496 B` (`50.4 MiB`, v4, `android_offset=0x400000`, `pongfat=0`) | `6faa3dbb3c2f3c4a…` | **`DEVICE_VERIFIED` (`DU-804` 纯内存 `1.534 s` 发送 → 0 ms 直通原生 Android `21.543 s` `boot_completed=1`)** |
| Android 一键切换脚本 | `tools/zizhan/phone/reboot-to-ipados.sh` | 同左（配套 `tools/zizhan/tests/reboot-to-ipados.py` 2/2 PASS） | POSIX sh（`--mode recovery\|sdam`, `--check-only`, `--dry-run`） | — | `HOST_VERIFIED` (`DU-805`) |
| UFS ESP 暂存与核验 | `tools/zizhan/mac/zizhan-esp-stage.py` | 同左（配套 `tools/zizhan/tests/zizhan-esp-stage.py` 2/2 PASS） | Python 3（多槽位 `unixnu.toml` + SHA-256 清单） | — | `HOST_VERIFIED` (`DU-790`) |

---

## 3. 无人值守纯内存预演剧本（零分区写入，下阶段冷静窗自动执行）

> 以下命令**绝不触碰任何物理分区**，全部仅在 RAM 执行：

1. **路线 2（0 ms 默认直通 Android 验证，`DU-804`）— ✅ 2026-12-12 16:37 CST 实机纯内存 `PASS`**：
   ```bash
   fastboot boot "$ZIZHAN_SRC/work/uefi-zizhan-m4/out/route2-bundle/m4-route2-inverted-ram-test.img"
   python3 tools/zizhan/mac/wait-android.py
   ```
   - 实测结果：`Sending 'boot.img' (51604 KB) OKAY [1.236s] / Booting OKAY [0.291s]` → 无按键、无 `0x494F` 触发位时 0 ms 直接跳入原厂 Android 内核 → `WAIT_ANDROID: PASS attempts=8 elapsed=21.543 s reason=boot_completed=1 product=zizhan`，有线 ADB（`100%`, `35.2 °C`）与局域网自救 `:8090/:5555` 全在线，彻底告别 M3 `boot_b` 暖重启死循环（零物理分区写入）。
   - 同机只读核验 PMIC nvmem 节点：`/sys/bus/nvmem/devices/spmi_sdam0/of_node -> .../qcom,pmk8350@0/sdam@7000`（`spmi_sdam0..9` 存在，`stat` 报告 `size=0`，路线 1 `recovery_b` + `reboot recovery` 仍为最稳首选）。
2. **路线 1（1.8 MiB 极简 UEFI 壳验证，`DU-803`）— ⚠️ 无人值守安全门控（已审计）**：
   - 经只读审计 `UniXNULib/Config.c`（`LocateHandleBuffer(gEfiSimpleFileSystemProtocolGuid)` 查找 `\EFI\UniXNU\unixnu.toml`）与 `BootShim.S`（120 s Gunyah WDT）：在严格零 UFS 分区写入的无人值守阶段，手机 UFS 上尚未创建 ESP FAT 分区，且物理 `boot_b` 仍保留旧 M3 镜像；若无人值守裸跑无 `PONGFAT` 的 1.82 MiB UEFI 壳体，120 s WDT 复位后会直接落入物理 `boot_b` 的 M3 暖重启循环。
   - 因此路线 1 实机首启归类为**用户在场落盘前首步纯内存预演**（先在场恢复原厂 `boot_b.stock.img` 并用 `zizhan-esp-stage.py` 写入 ESP 后执行）：
   ```bash
   fastboot boot "$ZIZHAN_SRC/work/uefi-zizhan-m4/out/route1-bundle/m4-route1-recovery-rehearsal.img"
   ```
3. **Android 侧 PMIC SDAM 只读预检（`DU-805`）**：
   ```bash
   adb shell sh /data/local/tmp/reboot-to-ipados.sh --mode sdam --check-only
   ```
   - 验收标准：确认 `sdam` 字节 `0x54 == 0x00` 且权限/路径匹配。

---

## 4. 用户在场签收后的安全落盘与一键回退（⚠️ 严禁无人值守执行）

仅当上述纯内存预演 100% 通过且**用户在手机旁明确授权**后，才可执行首选 **路线 1（`recovery_b` 隔离，零修改 `boot_b`）**：

```bash
# 1) 落盘前先备份现有 recovery_b（只读）
# 2) 仅刷写 recovery_b（boot_b 保持 100% 原厂不变！）
fastboot flash recovery_b "$ZIZHAN_SRC/work/uefi-zizhan-m4/out/route1-bundle/m4-route1-recovery-rehearsal.img"
fastboot reboot

# 日常：默认直接进 Android；想进 iPadOS 时在 Android 执行：
#   su -c "sh /data/local/tmp/reboot-to-ipados.sh --mode recovery"  (即 reboot recovery)
# 一键彻底回退（随时可恢复原厂 recovery_b 或纯内存拉起原厂 boot_b）：
fastboot boot "$BACKUP_DIR/boot_b.stock.img"
# fastboot flash recovery_b "$BACKUP_DIR/recovery_b.stock.img"
```
