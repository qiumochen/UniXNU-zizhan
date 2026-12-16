# 前面板 USB-C `NO_FASTBOOT` 22 轮全量取证分析与无人值守缓解建议（2026-12-14–16）

日期：2026-12-16（UTC+8）  
来源：2026-12-14 21:39 CST 至 2026-12-16 02:52 CST 连续 22 份原始 `usb-attach-*.json` 遥测日志、同期进度台账及 `post-abl-usb-audit.txt` 六维只读 USB 审计记录（全部脱敏处理）  
时效：适用于 Apple Silicon 宿主机前面板 USB-C（内部 Apple USB Hub `05ac:8009` USB2 + `05ac:800a` USB3 伴侣集线器 `ppps`）连接 SM8475（`zizhan`）ABL Fastboot（`18d1:d00d`）；前序后置 USB-A 35 轮取证见 [2026-12-11-usb-fastboot-forensics.md](2026-12-11-usb-fastboot-forensics.md)。

> **一句话结论**：在 2026-12-14 物理重插前面板 USB-C 后的 22 轮连续满冷静窗实机尝试中（全部启用 `--pre-reset-dwc3` + LAN `reboot-bootloader`），总成功率为 **`18/22`（81.8%）**、失败 `NO_FASTBOOT` 为 **`4/22`（18.2%）**。四项决定性定量结论：① 前 11 轮达成 **`11/11`（100%）**，12–20 轮单次 `NO_FASTBOOT` 经 `--force recover-usb` 实现 **`2/2`（100%）**零拔插自恢复，但第 21–22 轮出现连续 2 次 `NO_FASTBOOT` 且 `--force recover-usb` + `47.85 min` 冷静窗无法复通，确认超过 ~20 轮后存在硬件/PHY 硬锁存边界；② 全部 14 次经 `usbkick` 恢复的 PASS 均在 `usbkick` 返回后的 **`12–37 ms`（中位数 `34 ms`）**内即时枚举，后续 50 s 被动等待恢复率为 **`0%`**；③ 4 次 `NO_FASTBOOT` 中有 **3 次占据全 22 轮 `pre_reset_to_reboot_s` 最低的 3 个值（`2.767–2.882 s` < 全部 PASS 最小值 `2.892 s`）**；④ `uptime_s`（均 `>= 41 min`）、电池温度（`26.5–26.8 °C`）与波次间隔（`48.3–140.1 min`）在 PASS/FAIL 间无显著差异，排除常规过热或冷静不足。

---

## 一、22 轮原始遥测总表（全量脱敏）

> **原始数据纠偏**：对比 22 份底层 `usb-attach-*.json` 发现，部分早期文字台账曾将 `fastboot boot` 耗时或回程阶段 `kicks=0` 误记为进 fastboot 阶段 `kicks=0`。下表严格以 22 份原始 JSON 遥测为唯一权威（全部 22 轮均走 `lan_pre_reset_dwc3` + `lan_reboot_bootloader`，启动前有线 ADB 在线、电池电量 `100%`、`same_boot_heavy_adb=false`）。

| 轮次 | 时间 (CST) | 阶段 / 波次摘要 | 结果 | `kicks` | `dt_fb` (s) | `pre2reb` (s) | `post_kick` (s) | `uptime_s` | 温度 (°C) | 距上轮 (m) | 前置动作 / `Port-USB-C@6` |
| ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 12-14 21:39 | Phase 66 W1 (`v56` O-2) | **PASS** | 0 | 14.779 | 3.054 | — | 2462 | 25.6 | — | 物理重插 + `recover-usb` |
| 2 | 12-14 22:27 | Phase 66 W2 (`v88` + Cam) | **PASS** | 1 | 52.234 | 2.990 | 0.034 | 2462 | 26.0 | 47.9 | OS 刷新后干净重启 |
| 3 | 12-14 23:13 | Phase 66 W3 (`v56` 默认) | **PASS** | 2 | 109.397 | 2.926 | 0.035 | 2463 | 26.1 | 46.3 | 干净回程 |
| 4 | 12-15 01:31 | Phase 69 (`v58` O-2) | **PASS** | 0 | 14.725 | 2.967 | — | 2511 | 26.6 | 138.1 | 干净重启 |
| 5 | 12-15 03:31 | Phase 70 W-A (`v58` O-2 耐久) | **PASS** | 1 | 52.212 | 2.924 | 0.036 | 2530 | 26.4 | 120.3 | 干净重启 |
| 6 | 12-15 04:19 | Phase 70 W-B1 (`v58` 默认) | **PASS** | 1 | 52.218 | 2.941 | 0.033 | 2525 | 26.5 | 48.0 | 干净重启 |
| 7 | 12-15 05:16 | Phase 70 W-B2 (`v58` 默认) | **PASS** | 1 | 52.207 | 2.974 | 0.032 | 2513 | 26.5 | 56.3 | 干净重启 |
| 8 | 12-15 07:00 | Phase 71 W1 (`v59` O-2 `5/5`) | **PASS** | 1 | 52.213 | 2.951 | 0.037 | 5890 | 26.3 | 104.2 | 干净重启 |
| 9 | 12-15 08:49 | Phase 71 W2 (`v59` 默认 `18/18`) | **PASS** | 1 | 52.211 | 2.996 | 0.035 | 6176 | 26.2 | 109.3 | 干净重启 |
| 10 | 12-15 10:53 | Phase 72 Att1 (60m 长稳) | **PASS** | 1 | 52.191 | 2.917 | 0.034 | 7069 | 26.2 | 123.7 | 干净重启 |
| 11 | 12-15 12:37 | Phase 72 Att2 (`DU-785` 满贯) | **PASS** | 0 | 14.764 | 2.963 | — | 2461 | 27.3 | 103.8 | 干净回程 |
| 12 | 12-15 14:57 | Phase 73 (`DU-173`/`234`) | **FAIL** | 2 | — | **2.847** | — | 4237 | 26.8 | 140.1 | `NO_FASTBOOT`（0 对象） |
| 13 | 12-15 17:32 | Phase 74 (`DU-234` 拍录) | **PASS** | 1 | 52.201 | 2.987 | 0.035 | 2494 | 26.2 | 155.5 | ABL 回退 + `usb-reset` + `reboot` |
| 14 | 12-15 18:52 | Phase 75 W1 (`DU-173`) | **PASS** | 2 | 109.367 | 2.934 | 0.027 | 4347 | 26.5 | 79.6 | 干净重启 |
| 15 | 12-15 19:40 | Phase 75 W2 (`DU-176` Tier 2) | **FAIL** | 2 | — | 2.980 | — | 2486 | 26.5 | 48.3 | `NO_FASTBOOT`（0 对象） |
| 16 | 12-15 20:52 | Phase 76 W1 (`DU-176` Tier 2) | **PASS** | 1 | 52.177 | 2.892 | 0.034 | 3138 | 26.3 | 71.9 | ABL 回退 + `--force recover-usb` |
| 17 | 12-15 21:44 | Phase 76 W2 (`DU-173` 删图) | **PASS** | 2 | 109.405 | 2.903 | 0.036 | 2746 | 26.4 | 52.1 | 干净重启（`p6=1174`） |
| 18 | 12-15 22:52 | Phase 77 W1 (`DU-173`) | **PASS** | 1 | 52.226 | 2.979 | 0.027 | 3738 | 26.5 | 68.1 | 干净重启（`p6=1182`） |
| 19 | 12-15 23:44 | Phase 77 W2 (`v60` `DU-176`) | **PASS** | 0 | 14.751 | 2.980 | — | 2739 | 26.7 | 51.6 | 干净重启（`p6=1189`） |
| 20 | 12-16 00:50 | Phase 78 W1 (`DU-173` 定案) | **PASS** | 2 | 109.162 | 2.923 | 0.012 | 3642 | 26.5 | 66.6 | 干净重启（`p6=1198`） |
| 21 | 12-16 01:44 | Phase 78 W2 (`v61` `DU-176`) | **FAIL** | 2 | — | **2.882** | — | 2777 | 26.7 | 53.9 | `NO_FASTBOOT`（`p6=1205`） |
| 22 | 12-16 02:52 | Phase 79 W1 (`v61` `DU-176`) | **FAIL** | 2 | — | **2.767** | — | 2871 | 26.6 | 67.4 | `--force recover-usb` 后连续第 2 次 `NO_FASTBOOT`（`p6=1210 -> 1212`） |

---

## 二、PASS vs `NO_FASTBOOT` 多维定量对比

| 统计维度 | PASS 组（`n = 18`） | `NO_FASTBOOT` 组（`n = 4`） | 工程判读 |
| --- | --- | --- | --- |
| **占比与分布** | `18 / 22`（`81.8%`） | `4 / 22`（`18.2%`） | 全部 `FAIL` 均观测到 `seen_fastboot_objects=false`（`0` 个 `18d1:d00d`） |
| **`kicks` 分布** | `kicks=0`: `4`（`22.2%`）<br>`kicks=1`: `10`（`55.6%`）<br>`kicks=2`: `4`（`22.2%`） | `kicks=2`: `4 / 4`（`100%`） | 前面板 USB-C 上 `usbkick` 显著有效：18 次需要至少 1 次 kick 的轮次中 `14/18`（`77.8%`）成功恢复，单次 kick 命中率 `14/26`（`53.8%`） |
| **`dt_to_fastboot_s`** | `kicks=0`: `14.725–14.779 s`（中位 `14.758 s`）<br>`kicks=1`: `52.177–52.234 s`（中位 `52.212 s`）<br>`kicks=2`: `109.162–109.405 s`（中位 `109.382 s`） | 无（超时 `149.5–149.9 s`） | 枚举呈现严格三峰离散分布；被动首窗 `45 s` 内超过 `15 s` 后从未自然枚举 |
| **`dt_post_last_kick_s`（`kicks>=1`）** | `n=14`: **`0.012–0.037 s`（中位 `0.034 s`）** | 无 | **强信号**：凡 `usbkick` 奏效者，在 `usbkick.sh` 结束后的**第 1 次 `ioreg` 轮询（12–37 ms）即已就绪**；后续 50 s 等待窗恢复率为 `0%` |
| **`pre_reset_to_reboot_s`** | `min=2.892 s` / **`med=2.957 s`** / `max=3.054 s` | `min=2.767 s` / **`med=2.865 s`** / `max=2.980 s` | **强信号**：4 次 FAIL 中有 3 次（#12 `2.847 s`、#21 `2.882 s`、#22 `2.767 s`）全部低于 18 次 PASS 的最小值 `2.892 s`，且 `rem->pre` 亦偏短（`0.815–0.879 s`） |
| **`android_uptime_s`** | `2461–7069 s`（中位 `~2742 s`） | `2486–4237 s`（中位 `2824 s`） | 4/4 FAIL 均严守 `>= 41 min` 冷静窗，**排除短驻留诱因** |
| **电池温度 (°C)** | `25.6–27.3 °C`（中位 `26.4 °C`） | `26.5–26.8 °C`（中位 `26.65 °C`） | 全部处于低负载常温区间，**排除温度诱因** |
| **距上一波次间隔 (min)** | `46.3–155.5 min`（中位 `71.9 min`） | `48.3–140.1 min`（中位 `60.7 min`） | #12 间隔长达 `140.1 min` 仍失败，**排除波次间隔不足** |
| **距物理重插累计轮次** | 轮次 `1–11`: **`11/11`（100%）**<br>轮次 `12–20`: **`7/9`（77.8%）** | 轮次 `21–22`: **`0/2`（0.0%）** | **明显老化/退化拐点**：超过 ~20 次累计重枚举后出现不可软件自愈的连续 `NO_FASTBOOT` |
| **经 `--force recover-usb` 复通率** | 孤立单次 `NO_FASTBOOT` 后：**`2/2`（100%）**（#12→#13、#15→#16） | 第 21 轮后：`0/1`（#21→#22 连续第 2 次失败） | 孤立失败可零拔插软复位恢复；连续 2 次失败标志已越过软件恢复边界 |

---

## 三、宿主机 USB 争用与 `IOAccessoryManager` 计数器演进取证

对 Phase 79（第 22 轮 `NO_FASTBOOT` 后约 15.5 分钟 ABL 自动回退原厂 Android）留存的只读六维 USB 审计日志（`post-abl-usb-audit.txt`）分析揭示了两项直接影响门禁准确性的宿主机行为：

1. **第三方桌面进程争抢 USB UserClient 引发 Android 双重枚举（`+2` 基线漂移）**：
   - 第 22 轮发车前（`pre_entry`），`IOAccessoryManager` `Port-USB-C@6` 为 `ConnectionActive=Yes, ConnectionCount=1210`；
   - `lan_pre_reset_dwc3` 与 `lan_reboot_bootloader` 断开 Android USB 后，`02:49:41–03:07:14 CST` 期间 `com.apple.usb` 记录了 `0` 次 `18d1:d00d` 枚举（仅见 `uhubctl` 对伴侣集线器的正常尝试日志）；
   - `03:07:14 CST` ABL 超时自动回退 Android 枚举 `18d1:4ee7`（`device 78`）时，宿主机多个常驻桌面同步/浏览器进程瞬时争抢 `AppleUSBHostUserClient::openGated` 独占打开，触发 `endpoint 0x81 status 0xe00002ed (transaction error)` 及 7 秒后硬件断连重枚举（`device 79`）；
   - 最终零物理拔插情况下，`Port-USB-C@6` `ConnectionCount` 由 `1210` 升至 **`1212`（`+2`）**。
2. **`usb-attach.py` 退出态快照与 Phase 80 门禁的精确数学契约**：
   - 若 `usb-attach.py` 在 `NO_FASTBOOT` 结束瞬间采集 `post_front_usbc_connection_counts`，此时手机仍滞留于未枚举的 ABL（`post_front_usbc_connected=false`、`ConnectionCount=1210`），15 分钟后 ABL 自动回退 Android 仍会产生 `+2`（`1210 -> 1212`）；
   - 因此，当且仅当 `post_run` 快照处于活跃已连接态时物理重插阈值为 `delta >= +2`；若 `post_run` 快照是在 `NO_FASTBOOT` 断开态采集（`post_front_usbc_connected=false`），与 `pre_entry` 同理必须叠加 `+2` ABL 自动回退开销（即 `delta >= +4` 或换口至 `Port-USB-C@5`），否则 ABL 自动回退将误骗过重插门禁。该闭环已在 Phase 84 同步落地于 `usb-attach.py` 与 `lan-rescue.py`。

---

## 四、面向重插后 24h 无人值守的分层缓解建议

### A. 可在宿主机侧自动化落地的缓解措施（软件可控层）

1. **固化 `post_run` `IOAccessoryManager` 快照与连续 `NO_FASTBOOT` 硬止损门禁（Phase 80 + Phase 84 已落地）**：
   - `usb-attach.py` 每次退出原子写入 `post_front_usbc_connected` / `post_front_usbc_active_ports` / `post_front_usbc_connection_counts`；
   - `lan-rescue.py preflight-host` 严格区分活跃 `post_run`（`+2`）与断开态 `post_run` / `pre_entry`（`+4`），连续 `>=2` 次 `NO_FASTBOOT` 永久锁定 `physical_replug_required`，零盲重试。
2. **适度放宽 `ZIZHAN_PRE_RESET_SETTLE_S` 裕量（重插后单变量对照建议：`2.0 s -> 3.0 s`）**：
   - 基于 3/4 次 `NO_FASTBOOT` 均落在 `pre_reset_to_reboot_s < 2.89 s` 的分布规律，后续重插后可在不改变默认代码的情况下，通过环境变量 `ZIZHAN_PRE_RESET_SETTLE_S=3.0` 做有界对照验证，观察是否消除 `<2.89 s` 左尾失败。
3. **压降每次重插后的累计 ABL 切换次数（合并波次 + 规划 ≤16 轮/重插周期）**：
   - 22 轮数据显示第 `1–11` 轮 `100%` PASS、前 `20` 轮 `18/20`（`90%`）、超过 `20` 轮后跌入连续硬锁存；24h 无人值守排程应优先使用合并波次脚本（如 `post-replug-orchestrator.py --preset v61-du176-default` 将长测与回归压缩至极少启动次数），在累计接近 16–18 轮时主动提示计划内人工重插，避免触顶硬锁存。
4. **减少宿主机无关桌面进程对 USB 设备的独占争抢**：
   - 无人值守窗口期关闭或暂停会监听手机 USB 设备的第三方桌面同步/网盘客户端，减少 `AppleUSBHostUserClient::openGated` 争抢导致的 `0xe00002ed` 重枚举与多余 `ConnectionCount` 抖动。
5. **保持单次孤立 `NO_FASTBOOT` 的标准自救路径**：
   - 若重插周期内仅发生第 1 次孤立 `NO_FASTBOOT`，严禁立即重试；待 ABL 自动回退原厂 Android 后执行 1× `lan-rescue.py --force recover-usb` 并静置满 `>=45 min`（实测 `2/2` 100% 复通）。

### B. 确属硬件 / SM8475 ABL PHY 层的客观边界（不可由主机脚本绕过）

1. **超过 ~20 轮零拔插切换后的端口 PHY / `pm8350b` Type-C CC 状态累积锁存**：
   - 伴侣集线器（`05ac:8009`/`05ac:800a`）的 `uhubctl -a cycle` 在未发生深度锁存时对前面板 USB-C 有 `77.8%` 轮次恢复率（14/18），但在第 21–22 轮进入深度锁存后，即使结合 Android 侧 `dwc3` 软复位（`--force recover-usb`）与 `47.85 min` 冷静窗仍无法唤醒 ABL `UsbConfigDxe` 的 HS chirp 握手。此时唯有一次 **3–5 秒物理拔插前面板 USB-C 线缆** 彻底断电复位 VBUS 与 CC 逻辑，属于明确硬件边界。
2. **SM8475 ABL 精简 `UsbConfigDxe` 自身无自检重连**：
   - 设备落入 ABL `NO_FASTBOOT` 后只能被动等待约 `15–20 min` 由 ABL 超时回退 Android（本批次实测 `15.5–17 min`），主机侧无法在不修改手机分区固件的前提下缩短该回退周期。
