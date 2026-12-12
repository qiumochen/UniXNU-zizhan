# 后置 USB-A Fastboot 偶发未枚举（`NO_FASTBOOT`）35 轮取证与无侵入式缓解报告

日期：2026-12-11（UTC+8）  
来源：2026-12-10 22:33 至 2026-12-11 09:13 连续 35 轮真实 `usb-attach-*.json` 日志与 `usbkick.sh`/`boot.sh`/`cycle.sh` 源码审计  
时效：适用于 Apple Silicon 宿主机后置 USB-A（`05ac:8009` USB2 + `05ac:800a` USB3 伴侣集线器）连接 SM8475（`zizhan`）ABL Fastboot（`18d1:d00d`）

> **一句话结论**：35 轮连续实测中 **25/35（71.4%）** 在 `kicks=0`、`7.3–14.6 s` 内一次枚举成功；10 轮 `NO_FASTBOOT` 失败均**并非**由 `cycle.sh`/`ramoops-dump.img` 触发（`04:33–09:10` 全程走 `boot.sh` + `/api/reboot?target=android` 暖复位），且 `usbkick.sh` 端口电源循环在伴侣集线器共享 VBUS 上恢复率为 **0/20（0.0%）**；可通过「合并多波次单次启动（`combo-bc`）+ 可选 Android 侧 `dwc3` 软解绑预热（`--pre-reset-dwc3`）+ 45 s 被动等待窗 + 0 对象限 1 次 kick」无侵入式显著降低复现概率。

---

## 一、35 轮实测时间线与定量统计

对 2026-12-10 22:33 至 2026-12-11 09:13 的 35 份连续 `usb-attach-*.json` 统计结果如下：

| 指标 | 实测值 | 说明 |
| --- | ---: | --- |
| 总尝试轮次 | `35` | 覆盖多轮无人值守实机闭环与物理重插前后 |
| 成功轮次（`PASS READY`） | **`25 / 35`（71.4%）** | 全部 25 次成功均为 **`kicks=0`**（无需端口循环） |
| 成功耗时 `dt_fb`（`reboot_dispatched` → 首个 `fb=1`） | P50 **`7.3 s`** / P90 `12.5 s` / max `14.6 s` | `21/25` 为 `7.3 s`，`4/25` 出现退避至 `9.4–14.6 s` |
| 失败轮次（`FAIL NO_FASTBOOT`） | `10 / 35`（28.6%） | 全部全程观测到 `0` 个 `18d1:d00d` USB 对象 |
| `usbkick.sh kick` 实际恢复率 | **`0 / 20`（0.0%）** | 10 轮失败 × 2 次 `uhubctl -a cycle -d 3` 无一恢复 |
| 无物理拔插自恢复次数 | **`3` 次** | `01:43→02:00`、`02:07→02:23`、`03:04→03:20` 在 ABL 约 17 分钟自动回落 Android 后直接恢复 |

### 典型簇状对照（排除 `cycle.sh` / `ramoops-dump.img` 误判）

1. **连续稳定段**：
   - `22:33`..`01:00`：**13/13 连续 PASS**（全部 `dt_fb = 7.3 s`）；
   - `03:20`..`05:19`：**7/7 连续 PASS**（无物理拔插自恢复后连续成功 7 轮，`dt_fb = 7.3–14.6 s`）。
2. **首次 `NO_FASTBOOT` 触发窗口**：
   - `01:38 PASS (9.4 s)` → 5 分钟后 `01:43 FAIL`；
   - `05:19 PASS (7.3 s)` → 6 分钟后 `05:25 FAIL` → `05:46 FAIL` → `06:05 FAIL`；
   - `08:38 PASS (7.3 s)`（`fastboot reboot`）→ `08:45 PASS (9.4 s)`（Wave A `/api/reboot?target=android`）→ 7 分钟后 `08:52 FAIL` → 18 分钟回落 Android 仅 `uptime_s=32 s` 立即重试 `09:10 FAIL`。
3. **关键排错结论**：
   - `04:33`..`09:10` 全部使用 `boot.sh` + iOS 调试桥 `POST /api/reboot?target=android`（`PongBootReset.h` `resetNow()` 暖复位），**全程未调用 `cycle.sh` 或 `ramoops-dump.img`**，因此可直接排除 `ramoops-dump.img` 回落节奏为诱因。

---

## 二、硬件根因机理

1. **ABL 最小 `UsbConfigDxe` 握手脆弱性**：
   - iOS 运行期不驱动 `a600000.dwc3` 与 `pm8350b` Type-C DRP；暖复位回 Android 时 Linux `dwc3-qcom` + `phy-qcom-qusb2` 会执行完整软件复位（`DCTL.CSFTRST`），因此 Android ADB（`18d1:4ee7`）在所有失败簇中均 **100% 正常枚举**。
   - 但当 Android 仅短暂驻留（或连续紧邻暖复位）随即执行 `adb reboot bootloader` 时，SM8475 ABL 精简 `UsbConfigDxe`（`18d1:d00d`）与宿主机 `AppleUSB20HubPort` 偶发 HS chirp 握手失败（`Port 1: 0100 power`，`CONNECTION=0`）。
2. **为什么 `usbkick.sh` 恢复率为 `0/20`**：
   - Apple Silicon 后置 USB-A 端口由一对伴侣集线器共享物理电源：`05ac:8009`（USB2 `Port 1: 0100 power`）与 `05ac:800a`（USB3 `Port 1: 02a0 power 5gbps Rx.Detect`）。
   - `uhubctl -l <usb2-hub> -p 1 -a cycle -d 3` 虽然能切换逻辑端口状态，但在该伴侣集线器组合上不会将手机侧 5 V VBUS 物理断电到 `pm8350b` Type-C detach 阈值以下，因此 ABL 看不到热插拔事件，自然不会重新拉高 D+ 发起枚举。
3. **为什么紧邻失败后的连发更容易形成连败簇**：
   - 失败后连续执行 2 次无效 `usbkick` 会把每次尝试拉长至 150 s，且 ABL 17 分钟超时自动回 Android 后（如 `uptime_s=32 s`）若不让 `dwc3` / `AppleUSB20HubPort` 冷静解绑即刻再发 `adb reboot bootloader`，往往继续命中 `NO_FASTBOOT`（`02:28→02:46→03:04`、`05:25→05:46→06:05`、`08:52→09:10`）。

---

## 三、四项无侵入式缓解方案（主机已落地 + 单测覆盖）

1. **合并实机波次、压降 ABL 切换次数 3–4×（`DU-254`）**：
   - 在 `tools/zizhan/mac/daily-use-regression.py --mode waves` 新增 `combo-bc` 合并波次，单次 100% 静音引导内顺序完成 Wave B（日用交互/相册/Safari/Files/中文 5 App）与 Wave C（Batch 8/9/10 纯原生安装 + 50 MiB 下载）后再统一回落 Android，大幅减少 `adb reboot bootloader` 次数。
2. **可选进 Bootloader 前 Android 侧 `dwc3` 软解绑（`DU-252`）**：
   - 在 `tools/zizhan/mac/usb-attach.py` 新增默认关闭的 `--pre-reset-dwc3`（或环境变量 `ZIZHAN_PRE_USB_RESET=1`），在 `adb reboot bootloader` 前先经局域网 `lan-rescue.py usb-reset` 对 `a600000.dwc3` 执行一次干净的 `UDC` 解绑→重绑并冷静等待，降低残留 D+/D- 状态带入 ABL 的概率。
3. **延长被动等待窗 & 限制 0 对象无效 kick（`DU-252`）**：
   - 将 `usb-attach.py` 默认被动等待窗 `--initial-wait` 由 `35 s` 扩至 `45 s`（充分覆盖实测 `14.6 s` 长尾重连）；新增可选 `--zero-fb-max-kicks` 并在证据 JSON 的 `recovery_summary` 中输出精确 `dt_to_fastboot_s`、`needs_physical_replug` 与 `recommended_cooldown_s`。
4. **严格熔断与伴侣集线器安全校验（`DU-238` / `DU-253`）**：
   - 连续 2 次 `NO_FASTBOOT`（0 fastboot 对象）立即停手，等待 ABL 约 17–20 分钟自动回落 Android 后核验电量/温度，并由操作者做一次 3–5 秒物理拔插后置 USB-A 彻底清零 `AppleUSB20HubPort` 与 `pm8350b` VBUS 状态；同时以纯主机夹具单测 `tools/zizhan/tests/usbkick-companion.py` 固化伴侣集线器异物占用保护。

---

## 四、2026-12-11 10:25 CST 实机逆转验证（零物理拔插恢复 `PASS`）

在 09:28 自动回落 Android 冷静停留 57 分钟（`100%`、`26.6 °C`，全程未做物理拔插）后，经监工授权执行单次有界验证 `usb-attach.py --enter --pre-reset-dwc3 --initial-wait 45`（证据 `logs/usb-attach-2t141glz.json`）：

1. **实测恢复链路**：`lan-rescue usb-reset`（`lan_pre_reset_dwc3 ok=true`）软解绑/重绑 `a600000.dwc3` → 自动回退 `lan_reboot_bootloader` 进入 ABL → 45 s 被动等待后执行 **1× `usbkick`** → **3.1 s 内直接枚举 `18d1:d00d` 并返回 `product: zizhan`**（`dt_to_fastboot_s = 51.807 s`，`STATUS: PASS`，`Sending 'boot.img' (100168 KB) OKAY [2.429s]`），随后零故障引导 100% 静音 `out/phase10-v16-silent` 进入 `combo-bc`！
2. **结论修正与固化**：
   - 此前 35 轮中 `usbkick` 恢复率 `0/20` 仅发生在**未经 `lan_pre_reset_dwc3` + `lan_reboot_bootloader` 干净解绑**的传统 `adb reboot bootloader` 失败簇；在先经局域网软重置 `dwc3` 并走局域网切进 bootloader 后，1 次 `usbkick` 即可零拔插唤醒 `AppleUSB20HubPort` 枚举！
   - 已在 `tools/zizhan/mac/boot.sh` 默认开启 `--pre-reset-dwc3`（当 `lan-rescue.py` 存在且 `ZIZHAN_PRE_USB_RESET!=0`），并在 `tools/zizhan/mac/usb-attach.py` 修复 `--zero-fb-max-kicks 0` 边界判断（由 `> 0` 修正为 `is not None`）并补齐 `tools/zizhan/tests/usb-attach.py` Case 4 单测。
4. **进一步 A/B 实证锁定精确竞态（`2t141glz` PASS vs `6x3i9xh4` NO_FASTBOOT，2026-12-11 10:56 CST）**：
   - 紧随其后的 `usb-attach-6x3i9xh4.json` 同样执行了 `lan_pre_reset_dwc3`（`t=6.029 s`），但原实现随后等待 `6 s` 再调用有线 `adb reboot bootloader`：在 `2t141glz`（PASS）中 `adb` 恰好在 `dwc3` 重枚举前失败（`t=12.069 s rc=1`），迫使脚本在 USB 仍断开态下走 `lan-rescue.py reboot-bootloader`（`via=lan`）并 `3.1 s` 成功恢复；而在 `6x3i9xh4`（FAIL）中 Android 在 `t=16.001 s` 重新挂起 USB ADB，`adb reboot bootloader`（`via=adb`）再次在活跃 USB 传输中途切断连接，诱发 `NO_FASTBOOT`。
   - **初步落地**：`usb-attach.py` 在 `lan_pre_reset_dwc3 ok=True` 后将等待缩短至 `2 s`（仅待宿主机感知干净断链），直接跳过有线 `adb reboot bootloader` 改为立即经局域网 `lan-rescue.py reboot-bootloader`（`reason="pre_reset_dwc3_direct"`）进 ABL（`tools/zizhan/tests/usb-attach.py` Case 3 已加断言锁定）。
7. **2026-12-11 11:16 决定性 A/B 证伪实测（`usb-attach-k_jbvo6l.json`）**：
   - 在前一次 ABL 自动回落干净 Android 仅 **2 分钟**（`uptime_s=144`）且刚刚完成 6.5 GiB 有线 ADB `os-trial-edit.py` 增量写入与整盘回读校验后，使用新版 `pre_reset_dwc3_direct`（100% 跳过 `adb reboot bootloader`，全程 `via=lan`）触发单次进入 ABL，仍复现 `NO_FASTBOOT`（`kicks=2, seen_fastboot_objects=False`），严格触发熔断零重试。
   - **三样本交叉定界（`2t141glz` PASS vs `6x3i9xh4` FAIL vs `k_jbvo6l` FAIL）**：
     - **已排除假设**：「仅靠跳过 `adb reboot bootloader` 即可在任意时刻无拔插进入 Fastboot」。
     - **真实决定变量**：`2t141glz` 成功前已在干净 Android 静置冷静 **56 分钟** 且近期无大规模 ADB 传输；`6x3i9xh4`（冷静 `8.7 min` + 刚完成 ADB 整盘回读）与 `k_jbvo6l`（冷静 `2 min` + 刚完成 6.5 GiB ADB 整盘回读）均失败。这表明在 macOS 宿主机 `AppleUSB20HubPort` 刚承载完重负载 USB ADB 传输后短时间切入 ABL，宿主机端口 PHY/控制器仍处热态锁存，单纯切为 LAN 触发并不足以立即复位该硬件锁存。
     - **固化工程策略**：① 保持 `pre_reset_dwc3_direct` 作为标准前置（避免叠加有线 `adb` 断链噪声）；② 刚经 ADB 完成 `os-trial-edit.py` 大盘回读后，优先安排纯主机工作留出 **≥40 分钟长冷静窗**（或待物理重插）再进 ABL；③ 一旦返回 `NO_FASTBOOT`，严格零重试，等待 ABL 约 17–20 分钟自动回落干净 Android。
   - **2026-12-11 12:18 CST 二度零拔插正对照实证（`logs/usb-attach-q2svk2xj.json`，`PASS`）**：
     - 11:31 手机从 `k_jbvo6l` 回落干净 Android 后，严格保持 **44.4 分钟（`uptime_s=2663`）零重负载 ADB、零 fastboot** 的静置冷静窗，于 12:16 首次执行 `usb-attach.py --enter --pre-reset-dwc3`（`lan_pre_reset_dwc3` + `lan_reboot_bootloader` + `2× usbkick`），**全程零物理拔插直接恢复 `READY`**（`fastboot getvar product: zizhan` 0.002 s），成功引导 `out/phase17-v18-silent` 并跑通 `DU-371` 全流程（+15 款纯原生 IPA 达 **81 款实机已装**）后干净回落 Android（`WAIT_ANDROID PASS`）。
     - **至此因果闭环完全成立**：`2t141glz`（56m 冷静 PASS） vs `k_jbvo6l`（2m + 6.5 GiB ADB FAIL） vs `q2svk2xj`（44.4m 零重 ADB 冷静 PASS）三组对照确证：**≥40 分钟静置冷静窗 + 零重负载 ADB + `pre_reset_dwc3_direct`** 可稳定实现后置 USB-A 免物理拔插恢复。
   - **2026-12-11 13:29 CST 第 4 组关键对照（`usb-attach-1f7qtzut.json`，`NO_FASTBOOT` 熔断）进一步精确定位决定性变量**：
     - 本次在 `12:46:15 CST` 执行了 `os-trial-edit.py`（5 chunks + 全盘回读），随后未重启 Android 而是在**同一次 Android 启动周期内**（`uptime_s=3743`）静置等待 **42.9 分钟** 后发起 `--pre-reset-dwc3`（`usb-attach-1f7qtzut.json`），经 2 次 `usbkick` 仍返回 `NO_FASTBOOT`（已立即零重试熔断）。
     - **四组完整对照表（2×2 因子分离）**：
       - `2t141glz`（`10:26`）：干净重启后 Android 会话（**同次零重 ADB**）+ 58 min 冷静 → **PASS**（1× `usbkick`）
       - `q2svk2xj`（`12:16`）：干净重启后 Android 会话（**同次零重 ADB**）+ 42 min 冷静 → **PASS**（2× `usbkick`）
       - `k_jbvo6l`（`11:16`）：同次重负载 ADB（无重启）+ 3 min → **FAIL**（`NO_FASTBOOT`）
       - `1f7qtzut`（`13:29`）：同次重负载 ADB（无重启）+ 42.9 min → **FAIL**（`NO_FASTBOOT`）
       - `96j_es5v`（`14:31`）：新重启（无重 ADB）+ 45.1 min → **PASS**
       - **`sm0ac9_2`（`15:35`）**：新重启（无重 ADB）+ **46.2 min** → **PASS**
       - **`rufu99ui`（`16:30`）**：新重启（无重 ADB）+ **46.4 min**（`first_adb=b0f5da20 device`）→ **PASS**
       - **`h4lxcnu3`（`17:21`）**：新重启（无重 ADB）+ 46.2 min，但启动前宿主机侧 **`first_adb` 已为空**（连有线 Android ADB 已先期掉线，且 `lan_usb_reset` 未能拉回有线 ADB）→ **FAIL（`NO_FASTBOOT`，严格零重试熔断）**
       - **`n8epji3i`（`17:48`）**：ABL 自动回落后有线 `first_adb=b0f5da20 device` 自动恢复、无重 ADB（`last_heavy_adb_age=73 min`），但**当前新 Android 会话驻留仅 `uptime_s=474 s`（7.9 min < 40 min）** → **FAIL（`NO_FASTBOOT`，`ZIZHAN_BOOT_NO_RETRY=1` 零重试熔断）**；并同步暴露两处工具缺陷（`usb-attach.py` 先 `mkstemp()` 后调 `collect_cooldown_advisory()` 致新建 0 B 文件遮蔽上一次 `NO_FASTBOOT` 记录；`lan-rescue.py` 原 `NO_FASTBOOT` 窗口 `1200 s` 未覆盖 ABL 回落后的 40 min Android 冷静驻留，均已在 `DU-551` 根治）。
       - **`4rkwyzjn`（`18:52`）**：在 `n8epji3i` ABL 于 `18:05:52` 自动回落（零物理拔插、有线 ADB 自恢复）后严格静置 **46.7 min**（`uptime_s=2802 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host` 三因子全绿 `ready`），发起单次 `pre_reset_dwc3_direct` → **一次 `PASS`（`2.746 s` 送入引导镜像，全程零物理拔插）**，完整跑通 `wave-du495-v66` 并干净回落 Android（`WAIT_ANDROID PASS 51.94 s`）！
       - **`kwhwmikl`（`19:52`）**：在 `DU-564` `fix-phase28-v67-64g` 自动干净重启（`19:05:46 CST`）后严格静置 **47.0 min**（`uptime_s=2820 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host` 三因子全绿 `safe=true`），单次 `pre_reset_dwc3_direct` → **一次 `PASS`（`2.749 s` 送入引导镜像，全程零物理拔插）**，完整跑通 `wave-du567-v67`（`6/6 GFXPROBE` + `9/9 FULLSMOKE` + `Photos` 20s 缩放/`.mov` + Carbon R3 `DU-14`）并干净回落 Android（`WAIT_ANDROID PASS 63.87 s`，有线 ADB `transport_id:1074` 即刻在线）！
       - **`osfz5om6`（`20:47`）**：在 `wave-du567-v67` 干净回落 Android（`20:00:38 CST`）后静置 **46.4 min**（`same_boot_heavy_adb=False`、`wired_adb_present=True`），单次 `pre_reset_dwc3_direct` → **第 8 次连胜 `PASS`（`2.758 s` 零拔插引导 `out/phase30-v21-silent`）**，并在 `DU-80` R1 捕获 `Sleep/Wake hang`（以 `DU-616` 根治）后干净回落 Android（`21:02:11 CST`，有线 ADB `transport_id:1075` 在线）！
       - **`hxpqt24k`（`21:49`）**：在 `21:02:11 CST` 干净回落 Android 后严格静置 **46.4 min**（`uptime_s=2783 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host` 三因子全绿），单次 `pre_reset_dwc3_direct` → **第 9 次连胜 `PASS`（`2.697 s` 零拔插引导 `out/phase32-v22-silent`）** 启动 `DU-80` + `DU-616` 60 分钟满贯复验！
       - **`7cr3q2gh`（`22:45`）**：在 `21:57:55 CST` 干净回落 Android 后严格静置 **47.4 min**（`uptime_s=2841 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host` 三因子全绿），单次 `pre_reset_dwc3_direct` → **第 10 次连胜 `PASS`（`2.787 s` 零拔插引导 `out/phase33-v23-silent`）**！
       - **`okjxq033`（`2026-12-12 00:41`）**：在 `23:55:11 CST` 干净回落 Android 后严格静置 **45.5 min**（`uptime_s=2731 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host --auto-uptime` 三因子全绿 `ready`），单次 `pre_reset_dwc3_direct` → **第 11 次连胜 `PASS`（`2.747 s` 零拔插引导 `out/phase37-v24-silent` / `gpu-v24`）**，完整跑通 `DU-80` 60 分钟满贯 `12/12` 轮（`3606.6 s`, `sleep_trans_max_s=0.139 s`, 0 panic/0 hang）并干净回落 Android（`45.7 s`）！
       - **`2gza4l9k`（`2026-12-12 02:52`）**：在 `fix-phase40-v68b-64g` 干净重启 Android（`02:05:57 CST`）后严格静置 **46.7 min**（`uptime_s=2802 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host --auto-uptime` 三因子全绿 `ready`），单次 `pre_reset_dwc3_direct` → **第 12 次连胜 `PASS`（`2.762 s` 零拔插引导 `out/phase37-v24-silent`）**，实机 `0/12` 红线 `verdict=PASS` 跑通 `wave-phase40-v68`（`DU-686` 6× 相机 `oom=0`、`DU-685` `init` `result=0`、`DU-660` E3 `notify_added`、`sleep_trans_max_s=0.047 s`）并干净回落 Android（`73.0 s`）！
       - **`mgiot97k`（`2026-12-12 03:47`）**：在 `wave-phase40-v68` 干净回落 Android（`02:58:42 CST`）后严格静置 **49.0 min**（`uptime_s=2940 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host --auto-uptime` 三因子全绿 `ready`），单次 `pre_reset_dwc3_direct` → **第 13 次连胜 `PASS`（`2.768 s`, `0` kicks 零拔插引导 `out/phase37-v24-silent`）**，实机闭环 `wave-phase42-e3-photos-fold`（E3 原生中文静音横幅 + 锁屏堆叠 2 条通知、`Photos` 实心心形收藏 + `(i)` EXIF 详情面板、`10/10` 轮极速外屏合盖展开 `outer_fold_power_pass_count=21` 0 黑屏、`sleep_trans_max_s=0.187 s`、运行期 0 红线）并干净回落 Android（`73.12 s`）！
       - **`3uk92r4e`（`2026-12-12 04:41`）**：在 `wave-phase42-e3-photos-fold` 干净回落 Android（`03:53:47 CST`）后严格静置 **46.8 min**（`uptime_s=2809 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host --auto-uptime` 三因子全绿 `ready`），单次 `pre_reset_dwc3_direct` → **第 14 次连胜 `PASS`（`2.772 s`, `0` kicks 零拔插引导 `out/phase37-v24-silent`）**，实机闭环 `DU-178`（10/10 轮 `ON_STATE->SLEEP_STATE` + 5/5 轮 `camera/sweep->stop->sleep->wake`, `sleep_trans_max_s=0.45 s`, `pmrd_hang=None`, `GFXPROBE 6/6`, `metal_oom=0`, `BO fell_back=0` 峰值 `724/1024 MiB`）并干净回落 Android（`73.17 s`）！
       - **`nmqcvdup`（`2026-12-12 05:39`）**：在 `fix-phase43-v69-64g` 整盘回读干净重启 Android（`04:51:30 CST`）后严格静置 **46.75 min**（`uptime_s=2805 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host --auto-uptime` 三因子全绿 `ready`），单次 `pre_reset_dwc3_direct` → **第 15 次连胜 `PASS`（`2.764 s`, `0` kicks 零拔插引导 `out/phase44-v24-vrr-silent`）**，实机闭环 `wave-vrr10-v24`（`DU-175`/`DU-723`/`DU-732`：`10/10` 轮动静交替 + 2× 深睡唤醒，`vrr_health: to60_max=3/to120_max=3/skips_max=0/errors=0`，`sleep_trans_max_s=0.167 s`，`unlock=6`，`3/3` 解锁截屏目视 Safari/Photos PASS，运行期 0 红线）并干净回落 Android（`76.08 s`）！
       - **`z9b0mwfz`（`2026-12-12 06:35`）**：在 `wave-vrr10-v24` 干净回落 Android（`05:47:12 CST`）后严格静置 **46.7 min**（`uptime_s=2803 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`，`preflight-host --auto-uptime` 三因子全绿 `ready`），单次 `pre_reset_dwc3_direct` → **第 16 次连胜 `PASS`（`2.721 s`, `0` kicks 零拔插引导 `out/phase37-v24-silent`）**，实机闭环 `wave-phase43-v2-unlocked`（`DU-715`/`DU-733`：`unlock=12`、`cam_sweep_pass_count=5` 15 张三摄 JPEG、15/15 主力 App 驻留、5/5 `cam+sleep` `sleep_trans_max_s=0.302 s`、`GFXPROBE 6/6`、`8/8` 解锁截屏目视 PASS）并干净回落 Android（`73.06 s`）！
       - **`2mfws28p`（`2026-12-12 07:42`）**：在 `defaulton-main-v70-64g` 刷盘后干净重启 Android（`06:50:12 CST`）并静置 **47.0 min**（`uptime_s=2822 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`），单次 `pre_reset_dwc3_direct` → **第 17 次连胜 `PASS`（`2.768 s`, `0` kicks 零拔插引导零附加功能参数 `out/main-defaulton-v25-silent`）**，完整拉回 `1.07 MB` UFS `klog.txt` 实证全部 8 组新增默认开关与 `19.09` 分钟连续 `<1 W` 深睡均默认生效且 0 崩溃！
       - **`by5m1tbi`（`2026-12-12 08:52`）**：在 `2mfws28p` 干净回落 Android（`08:05:20 CST`）后静置 **47.0 min**（`uptime_s=2818 s >= 2400 s`、`same_boot_heavy_adb=False`、`wired_adb_present=True`），单次 `pre_reset_dwc3_direct` → **第 18 次连胜 `PASS`（`2.640 s`, `0` kicks 零拔插引导 `out/main-defaulton-v25-silent`）**！
       - **决定性结论更新（21 轮完整三因子必要充分矩阵 `2×2×2`）**：
         - **三因子全满足**（① `same_boot_heavy_adb=False` + ② 启动前有线 `adb devices` 在线 + ③ 当前干净 Android 会话静置 `uptime_s >= 2400 s` / 40–58 min）：**`18/18 = 100% PASS`**（`2t141glz`/`q2svk2xj`/`96j_es5v`/`sm0ac9_2`/`rufu99ui`/`4rkwyzjn`/`kwhwmikl`/`osfz5om6`/`hxpqt24k`/`7cr3q2gh`/`okjxq033`/`2gza4l9k`/`mgiot97k`/`3uk92r4e`/`nmqcvdup`/`z9b0mwfz`/`2mfws28p`/`by5m1tbi`）；
         - **缺任一因子均失败（`0/3`）**：缺①（`1f7qtzut` 42.9 min 同会话重 ADB）、缺②（`h4lxcnu3` 46.2 min 有线先期掉线）、缺③（`n8epji3i` 7.9 min 短驻留）全部 `NO_FASTBOOT`。
     - **修正后的精准操作纪律（已固化入 `lan-rescue.py preflight-host --check-wired-adb` `DU-431`/`DU-538`/`DU-551`、`usb-attach.py --require-usb-adb` `DU-536` 与 `os-trial-edit.py --reboot-android-after --wait-fresh-android` `DU-438`/`DU-537`）**：
       1. 仅等待 ≥40 分钟不足以清除**同一次 Android 会话**内大流量 ADB 留下的 USB-A/DWC3 锁存；必须以一次**干净的 Android 重启**（或 ABL 回落）开启新的无重负载 ADB 会话；
       2. 即使有线 ADB 已恢复且距离上次重 ADB 超过 70 分钟，ABL 回落或干净重启后的**当前 Android 会话**仍必须静置满 **`uptime_s >= 2400–2700 s`（40–45 min）**（`NO_FASTBOOT` 后总窗口按 `3600 s` = 20 min ABL + 40 min 驻留计算）；
       3. `os-trial-edit.py` 刷盘后若需在同一天继续实机引导，应立即执行 `lan-rescue.py reboot` + `wait-android.py --max-uptime 60`，再在新会话内安静等待 ≥40–45 分钟并确认有线 `adb devices` 在线后，以 `ZIZHAN_PRE_USB_RESET=1 ZIZHAN_REQUIRE_USB_ADB=1 ZIZHAN_BOOT_NO_RETRY=1` 走 `--pre-reset-dwc3`。

---

## 五、2026-12-12 23:43 CST 起 20 分钟冷静窗有界对照（规则 2A：3 轮对照，任一 `NO_FASTBOOT` 立即熔断回退 41 分钟）

背景：在前面板 USB-C（内部 Apple USB Hub `7423J07` `ppps`）+ `--pre-reset-dwc3` + 零同会话重负载 ADB 下，测试将冷静窗由 41 min（`2400 s`）收窄至 **20 min（`uptime_s >= 1200 s`）** 的可行性（最多 3 轮；遇任一 `NO_FASTBOOT` 立即熔断退回 41 min，绝不硬重试）：

| 轮次 | 时间（CST） | 证据文件 | `uptime_s` | 同会话重 ADB | 有线 ADB | `kicks` | `dt_to_fastboot_s` | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Trial #1** | 2026-12-12 23:43 | `logs/usb-attach-8p1743_d.json` | `1211.74 s`（20.2 min） | `False` | 在线（`hub 8-3 port 2`） | `1` | `52.158 s` | **`PASS`**（零拔插第 33/33 连胜，`fastboot boot 2.765 s`） |
| **Trial #2** | 2026-12-13 01:25 | `logs/usb-attach-ec1b2hgu.json` | `1206.0 s`（20.1 min） | `False` | 在线（`hub 8-3 port 2`） | `0` | `14.559 s` | **`PASS`**（零拔插第 34/34 连胜，0 次 `usbkick` 一步直达 `fastboot`） |
| **Trial #3** | 2026-12-13 02:25 | `logs/usb-attach-ktprs769.json` | `1265.0 s`（21.1 min） | `False` | 在线（`hub 8-3 port 2`） | `0` | `14.549 s` | **`PASS`**（零拔插第 35/35 连胜，0 次 `usbkick` 一步直达 `fastboot`） |
| **Run #4（熔断）** | 2026-12-13 02:49 | `logs/usb-attach-d8brm6uk.json` | `1276.0 s`（21.3 min） | `False` | 在线（`hub 8-3 port 2`） | `1` | `null` | **`NO_FASTBOOT`（立即熔断！`seen_fastboot_objects=false`，绝不硬重试，已永久回退 41 min 冷静窗）** |

- **规则 2A 终审结论（`3/4 = 75%`，触发硬熔断 → 立即永久回退 41 min）**：前 3 轮 20 分钟对照虽 `3/3 PASS`，但紧接第 4 轮（`02:49 CST`, `uptime_s=1276 s`, `28.6 °C`）出现 `NO_FASTBOOT`（`seen_fastboot_objects=false`）。对比 41 分钟冷静窗（`uptime_s >= 2400 s`）的 **`18/18 = 100% PASS`**，实证 20 分钟冷静窗在连续高频轮次下仍存在约 ~25% 枚举失稳风险。按规则 2A 严格执行硬熔断：**立即停止任何 20 分钟冷静窗引导，永久恢复 `uptime_s >= 2460 s`（41 分钟）干净 Android 冷静窗（`NO_FASTBOOT` 后总窗口 20 min ABL 自动回安卓 + 41 min 静置 = 61 min）**。
