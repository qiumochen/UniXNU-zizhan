# DAILY-01：SM8475 电池充电限流与温控安全、日用用户态/脚本加固及临时构建产物只读盘点方案

- **日期**：2026-12-02
- **基线分支 / 提交**：`origin/main` @ `c9553c236823649c1e619f32cc00e4b4e92c57b3`（工作分支 `wip/2026-12-02-daily01-design`）
- **任务属性**：Lane C 纯只读调研与工程架构设计（本轮 **0 代码修改、0 设备写入、0 构建产物/目录删除**；仅交付本方案文档与 `porting.toml` 记录）
- **并行边界**：与 `PERF-02A`（热点去轮询/日志节流）、`PERF-02B`（UBC 多核哈希/触摸唤醒/VRR/SLPI 合并）及 `VPU-05`（B-frame 重排/动态分辨率/默认常驻开关）严格正交、**0 文件/函数逻辑重叠**

---

## 执行摘要（先给结论）

### 1. 电池充电限流、80% 阈值保护与温控安全（Go / Conditional / Hard No-Go 裁决）

1. **`GO`（100% 安全，推荐纳入 `DAILY-02` 首批落地）**：
   - **修正两处只读遥测历史缺陷**：
     - **`BAT-1`（`BOARD_GET` `0x50` OEM 属性枚举错位）**：`ShengBattmgr.c:186-197` 沿用了 SM8550 (`sheng`) 的 OEM ID，与 `zizhan` 随附 `qti_battery_charger.ko`（SM8475 / `mi8450` 表，共 `0xb4` 项）发生偏移，导致实机日志出现 `errors=1`（把 `0x18` `bq2597x_bus_current` 当成 `pd_verifed` 读取，电荷泵关闭时报错）及 `gauges=2(100/30+4570/9090)`（把 `fg1_soc`/`fg1_temp`/`fg_voltage_max`/`fg_charge_current_max` 当作双电芯 `RM/FCC`）。按 `zizhan` 板级身份隔离切换真值枚举表，零写操作即可恢复双电芯 `fg1`/`fg2` 容量与快充握手遥测。
     - **`BAT-2`（`BmCharge` 单位截断）**：`zizhan` 的 `BATTERY_GET` prop `15`（`charge_counter`）固件直接返回 **`mAh`**（如 `3255`），`ShengBattmgr.c:255` 执行 `/ 1000` 后把 `AppleRawCurrentCapacity` 截断为 `3 mAh`。采用 `< 20000` 自适应单位判据即可无损修复。
   - **非持久化 ADSP GLINK 软限流与电池温度联动**：
     - 逆向 `zizhan` 原机 `qti_battery_charger.ko`（`battery_prop_map` @ `.rodata+0x2778`、`battery_psy_set_prop` @ `0x2f08`）与 `adsp.mbn` 证实：标准 `BC_BATTERY_STATUS_SET`（`opcode = 0x31`, `owner = 0x800a`）开放了两个纯 ADSP RAM 投票型（重启即清零、不写 PMIC NVM/SDAM）安全软限流入口：
       1. **`prop = 10`（`BATT_CHG_CTRL_LIM`）**：写入 **`0..15` 热限流档位索引**（原机 `dmesg` 实证 `num_thermal_levels: 16`，`0` 为不限流，`1..15` 映射小米 ADSP 内置 `set_thermal_limit` 阶梯表；**切勿**按高通公版 `restrict_chg_store` 误传 `uA` 数值）。
       2. **`prop = 12`（`BATT_CHG_CURRENT`）**：写入 **`uA` 恒流充电上限**（`"Kernel Set FCC to %u"` -> ADSP `vote_for_fcc` HLOS 投票端，安全下限钳位 `>= 500000 uA`，供桌面/无人值守通过可选 `zizhan_chg_ma=500..3000` 温和限流，默认 `0` 不干预）。
   - **补齐 5 处温控安全盲区（`T-1..T-5`）**：
     - 修复 `ZizhanTsensCore.h:69-71` 单次读取 `SN_STATUS` 无重试导致 `gateb5-combined-1201` 出现 `invalid=6/40 (15%)`（`82.4°C` 峰值漏读 `tsens0[5]` 且降温期阻断解限频）的问题（补 `VALID==0` 时最多 `2×5 µs` 有界重读）；
     - 去除 `ZizhanThermalService.h:243-259` 无意义的 `rootvnode` 等待与 `IOSleep(5000)` 启动盲窗（覆盖冷启动前 `18 s` 全核校验 `88.4°C` 尖峰）；
     - 纳入 `tsens0[1..4]`（CPU 簇/L3）与 `tsens1[8,9,14]`（Iris2 VPU / DDR / WLAN）；
     - 新增 `PongBattery` 原子温度快照导出与 `ZizhanThermalService` 电池温控联动（充电且唤醒时 `15 s` 轮询；电池 `>= 41.0°C` 递增 ADSP `prop=10` 充电热档位，`>= 43.0°C` 叠加 CPU/GPU EPSS 降频，`<= 39.0°C` 滞回释放；样本超龄 `> 45 s` 或 ADSP SSR 时自动回退 `SKIP`，绝不锁死旧状态）。
2. **`CONDITIONAL`（默认关闭，须主人在场完成单变量重启非持久化验证后才允许 opt-in 启用）**：
   - **80% 充电上限保护（小米 `BOARD_SET` `0x51` `prop = 0x27` `OEM_PROP_NIGHT_CHARGING`）**：`qti_battery_charger.ko` 的 `night_charging_store@0x6abc` 与 `adsp.mbn` 的 `"Charger NIGHT_CHARGING: value %d"` 证实该布尔开关是 MIUI 原生「夜间智能 80% 停充且维持 VBUS Buck 供系统（VSYS 不断电）」机制。但因 `adsp.mbn` 同时含有 `set_charging_props_to_sdam` 符号，在未做在场单变量试验验证其热重启回 Android 后是否残留于 PMIC SDAM 之前，**严禁在无人值守默认路径发送任何 `0x51` 写请求**。
3. **`HARD NO-GO`（100% 严禁触碰，红线锁死）**：
   - **严禁直接写 SPMI 寄存器**（`0xc42d000` / `0xc432000` 下的 `PM8350B` SCHG/QBG/FG、双 `BQ2597x`/`SMB1396` 电荷泵及充电 SDAM；全仓唯一合法的 SPMI 写操作仍是已验证的 `PongBootReset.h` `SDAM 0x48` 重启原因字节）。
   - **严禁调用 `BC_SET_SHIP_MODE`（`0x36`）**、`fg_seal_set`（`0x51/0xaf`）、`vbus_disable`（`0x51/0x05`）、`thermal_remove`（`0x51/0x53`）及 `fake_temp`/`fake_soc`/`fake_soh`（`0x52`/`0x5c`/`0x5d`）。
   - **严禁用 `OEM_PROP_INPUT_SUSPEND`（`0x51/0x25`）或 `USB_ICL = 0`（`0x33/5` 传 `0`）实现 80% 停充**：二者会直接关断 VBUS 输入 Buck，迫使整机完全靠电池放电（`-250..-1000 mA`），一旦无人值守期间系统挂起或异常未恢复，将把电池彻底耗干甚至引发低电保护无法自举。
   - **严禁向 `zizhan` 发送 SM8550 (`sheng`) 的 `0x51` OEM 写属性编号**（编号错位会误写相邻充电器开关）。

### 2. `system-apps`、日用用户态与脚本工具链加固（`DAILY-02` 共 8 项独立可落地方案）

排除 `PERF-02A`、`PERF-02B` 与 `VPU-05` 触及的所有代码区域后，定位出 **8 项高收益、低风险、100% 可主机单测覆盖**的独立改进项（`D2-01..D2-08`）：
- **`D2-01`（P0 防呆）**：修复 `ci_boot_ufs.sh` 缺少 `NAME` 合法性与封存锚点拦截（`rm -rf "$SRC/out/$NAME"` 风险）、无人值守打包未强制核验 `pong_autoreset`、`build-ipados18-bootimg-local.py` 未校验 `--chosen-blob zizhan-boot-args <= 1020 B`、以及 `cycle.sh` / `cycle-resume.sh` / `os-trial-edit.py` 回退路径与起跑前电池温度守卫缺口。
- **`D2-02`（P0 网络唤醒自愈）**：为 `wifi-service18`（及 `sleepserver`）补齐 `KeepAlive`、`POSIXSpawnType=Interactive`、`com.apple.private.memorystatus` 签名权限与 `com.apple.jetsamproperties.*.plist` `Version4.Daemon.Override` **16 MiB** 豁免（修复 22H374 全局默认 `6 MiB` Jetsam 杀死守护进程后深睡唤醒永久丢默认路由/DNS 的隐患），并修复 `refresh_jobs` 误删 `org.unixnu.zizhan.*` 与 `SNIPPET_*_AUTORUN=0` 残留自启 plist 的问题。
- **`D2-03`（P1 蓝牙重连稳健性）**：修复 `userland/bt_compat18.c:239-262` (`bt_virt_open`) 在 `-out` 打开失败回退时对 `O_WRONLY` 的 `write_fd` 执行 `dup()` 充当 `bt_virt_rx_fd` 导致 `read()` 必返 `EBADF` 的缺陷。
- **`D2-04`（P1 深睡唤醒时钟与时区同步）**：修复 `init.c:308-349` 更新 `localtime` 软链但未同步 `.GlobalPreferences.plist` `AppleTimeZone`，并在 `ui_compat18.c` 为 `SpringBoard` 补齐深睡唤醒后 `resetSystemTimeZone` 与锁屏/状态栏时钟立即刷新。
- **`D2-05`（P1 `system-apps` 相册兼容钩子遗漏）**：修复 `ui_compat18.c:4463,4509` 将 `"Photos"` 列入 `is_core_daemon_or_shell()` 导致跳过外屏 9:16 居中窗口约束、`UIImpactFeedbackGenerator` 与定位降级策略，且未兼容 `MobileSlideShow` 进程名的问题。
- **`D2-06`（P1 `MobileSafari` 地址栏回车提交）**：修复 `zizhan-keyboard-test18.h:68-89` 虚拟 HID 键盘缺少 `CountryCode`/`StandardType` 属性及中文首选语言下 `SFUnifiedBar` 单次回车仅确认候选词不触发网页导航的历史遗留问题（`app01-safari-1114s`）。
- **`D2-07`（P2 `ZizhanInstaller.m` 卸载卡顿与桌面图标落盘安全）**：补齐 `uninstallBundleID:` (`ZizhanInstaller.m:951`) 的 `if (!miDone)` 守卫以避免冗余重建 LaunchServices 数据库卡顿，并在改写 `IconState.plist` 重启 `SpringBoard` 前增加 `fsync` 与温和重载路径。
- **`D2-08`（P2 `ZizhanAudioPlugIn.c` 深睡/ADSP 重启时钟水位重同步）**：修复 `StartIO` / `DoIOOperation` (`ZizhanAudioPlugIn.c:488-574`) 在深睡唤醒或 ADSP 重置 `out_anchor_host`/`out_seq` 后因 `gZeroOrigin` 与 `out_written` 水位不连续引发的无声追赶窗口。

### 3. 只读磁盘盘点与安全分级清理方案（本轮 0 删除，须主人逐级拍板）

- **当前磁盘水位（`2026-12-02 01:55 CST` 实测）**：`/System/Volumes/Data` 总计 `926 GiB`，已用 `467 GiB`（`53%`），**剩余可用 `427 GiB`**，APFS 本地快照 `0` 个。
- **9 大绝对保护红线锚点 100% 核验完好**（详见第三部分表 3-1；特别查明手交简写 `$ZIZHAN_SRC/work/build-play206/kernel` 在磁盘上的真实物理路径为 **`$ZIZHAN_SRC/work/m1-firstsound/build-play206/kernel`**，清理脚本必须按真实路径硬锁保护）。
- **APFS 克隆假象预警**：`$ZIZHAN_SRC/work/userland-22H374/trial/` 下 10 个 `64g` `.cdr` 镜像 `du` 表观合计高达 `63.75 GiB`，但通过 `getattrlist(ATTR_CMNEXT_PRIVATESIZE)` 实测其**独占物理块合计仅 `8.6 MiB`**！盲目删除克隆 `.cdr` 几乎释放不了真实 `df` 空间，反而损失秒级回滚点。
- **三级可释放真实物理空间（`ATTR_CMNEXT_PRIVATESIZE` 口径，须主人确认后执行）**：
  - **Tier A（推荐首选，极低风险）**：22 个已合入 `main` 的 `11-28..12-01` 旧 `out/` 试验目录（`9.25 GiB`）+ 19 个已合入临时内核编译树 `work/*-build`（`1.17 GiB`）= **真实释放 `10.42 GiB`**（若保守保留所有 `pong-xnu-initial.img` 仅删 `stage/` 与中间载荷，仍可真实释放 **`8.32 GiB`**）。
  - **Tier B（中度范围，11 月中早期临时试验树与旧 M3 镜像）**：10 个早期构建/验证树（`10.78 GiB`）+ 21 组 `11-29` 之前的已废弃 `work/m3-*` 试验镜像（`7.78 GiB`，保留全部日志与 `manifest.json`）= **真实释放 `18.56 GiB`**。
  - **Tier C（目录整洁度治理）**：24 个已合入 `main` 且 `ahead=0, dirty=0` 的旧 Orca worktree（`319.8 MiB`）+ 3 个已合入旧 worktree（`23.1 MiB`）+ 5 个中间态 VPU OS 克隆镜像（真实 `3.2 MiB` / 消除 `du` 表观噪音 `31.88 GiB`）= **真实释放 `0.34 GiB`**（消除 `du` 表观膨胀 `32.22 GiB`）。
  - **三档合计**：最高可真实释放 **`29.32 GiB`** 物理磁盘空间（`du` 表观缩减 `~61.6 GiB`），且 100% 不触碰任何保护锚点与在研分支。

---

## 第一部分：SM8475 电池充电限流、80% 阈值保护与温控安全深度审计

### 1.1 现役电池与充电链路全量盘点

当前仓库的电池、充电、PMIC 与温控相关实现分布在以下分层模块中：

| 层级 | 文件与核心符号 | 当前职责与读写行为 |
| :--- | :--- | :--- |
| ADSP 远端处理器与 GLINK 传输 | `drivers/PongPower/PongAdsp.cpp` (`PongAdsp`, `PMIC_RTR_ADSP_APPS`) | 拉起 ADSP PAS `1`，建立 GLINK 通道 `"PMIC_RTR_ADSP_APPS"`；收到 `BC_NOTIFY_IND` (`0x07`) 时调用 `PongBattery::schedulePoll()`；SSR 致命中断位触发时调用 `dspState(0)` 重置通道状态 |
| GLINK `battery_charger` 协议编解码 | `drivers/PongPower/ShengBattmgr.{h,c}` (`sheng_bm_*`, owner `32778` / `0x800a`) | 封装 `0x30` (`BATTERY_GET`)、`0x32` (`USB_GET`)、`0x33` (`USB_SET`)、`0x50` (`BOARD_GET` OEM 读) 请求帧与响应解析，合成 IOKit `IOPMPowerSource` 字典字段 |
| 电源管理服务发布 | `drivers/PongPower/PongBattery.cpp` (`PongBattery::pollWork`, `publish`) | 默认 `60000 ms` 轮询（`zizhan_batt_ms=5000..60000`），每 10 轮读一次慢速属性（SOH/循环数/设计容量）；默认 `zizhan_batt_board=1` 轮询 9 个 OEM 属性；**唯一写路径**为显式指定 `pong_usb_sdp_ma=1..3000` 且处于 USB SDP(`1`)/CDP(`3`) 时发送一次 `0x33` prop `5` (`USB_INPUT_CURR_LIMIT`)，默认 `0` 为**纯只读** |
| 用户态电池 UI 与设置页 | `userland/zizhan-battery-ui18.h`, `userland/settings_compat18.c` | 从 `IOPMPowerSource` 读取 `CurrentCapacity`、`ExternalConnected`、`IsCharging`、`Voltage`、`InstantAmperage`、`Temperature`、`CycleCount` 渲染状态栏与设置电池页，无任何反向控制写接口 |
| 深睡前后电量差计量 | `drivers/ArmDTPlatform/ZizhanSleep.h:381-428` (`readBatterySnapshot`) | 深睡进出时读取 `IOPMPowerSource` 的电压、电流、`AppleRawCurrentCapacity` 计算睡眠平均功耗 |
| SoC TSENS 采样与 EPSS 温控 | `drivers/ArmDTPlatform/ZizhanTsensCore.h`, `ZizhanThermalPolicy.h`, `ZizhanThermalService.h`, `drivers/PongPower/PongCpuPolicy.h`, `drivers/PongAdreno/ZizhanGpuDcvs.h` | `1000 ms` 周期读取 `0x0c263000` (`tsens0`) 与 `0x0c265000` (`tsens1`)；按 `configs/zizhan-thermal-sm8475.json` 计算 CPU (`90°C` 钳位 / `85°C` 恢复) 与 GPU (`85°C` 钳位 / `80°C` 恢复) 热预算并下发 EPSS `PERF_STATE_DESIRED` (`0x18354300` Silver/Gold/Prime) 与 GPU DCVS `maxLevel` |

#### 硬件与老化基线（源自原机 `dmesg`、`battery` 转储与实机 `gateb5-combined-1201` 日志）
- **电芯与充电拓扑**：型号 `BM4V` 双串/并双电芯（主副独立电量计 `fg1` + `fg2`，固件配置名 `scpqchg2s_extfg_r1`），主 PMIC `PM8350B` 配合双电荷泵 `BQ2597x` / `SMB1396`。
- **真实健康度预警**：设计容量 `4500 mAh`，当前循环次数已达 **`917` 次**，满充标称容量衰减至 **`3404 mAh`（健康度约 `75.6%`）**。在 `gateb5-combined-1201` 插线试验期间，电量长期处于 `98%–100%`，双电芯端电压维持在 **`4438–4512 mV`** 高压浮充区间——对于近千次循环的折叠屏高密度电芯，长期满电高压叠加温升确实需要科学的软限流与温控保护。

### 1.2 现有只读遥测中新发现的两处确定性 Bug

通过对原机内核模块 `qti_battery_charger.ko`（`231,936 B`，ELF64 ARM64）进行纯内存只读反汇编与 `.rodata` 表提取，并与实机内核日志交叉印证，定位出两处现有只读遥测缺陷：

#### 缺陷 `BAT-1`：`ShengBattmgr.c:186-197` 的 `BOARD_GET` (`0x50`) 沿用 SM8550 枚举，与 SM8475 错位

`PongBattery.cpp:74` 默认开启 `zizhan_batt_board=1`，每轮发送 `opcode = 0x50` 查询 `ShengBattmgr.c:186-197` 硬编码的 9 个 OEM 属性编号。然而 SM8475 (`mi8450`, 共 `0xb4` 个 OEM 属性) 与 SM8550 (`sheng`) 在小米 `qti_battery_charger.ko` 中的枚举定义存在多处位移：

| 业务语义 | 当前代码查询 ID（SM8550 `sheng`） | `zizhan` SM8475 对应该 ID 的真实属性（反汇编实证） | `zizhan` SM8475 正确目标 ID | 实机日志观测到的异常现象 |
| :--- | :--- | :--- | :--- | :--- |
| 电池防伪认证 (`authentic`) | `0x03` (`BmOemAuthentic`) | `0x03` = `authentic`（一致） | **`0x03`** | 正常返回 `1` |
| 快充握手类型 (`real_type`) | `0x07` (`BmOemRealType`) | `0x07` = `verify_process`（握手进行中标志） | **`0x06`** (`real_type`) | 快充类型恒显示 `0` |
| USB PD 认证 (`pd_verifed`) | `0x18` (`BmOemPdVerified`) | `0x18` = `bq2597x_bus_current`（电荷泵母线电流） | **`0x13`** (`pd_verifed`) | 普通 USB 充电时电荷泵休眠，ADSP 返回错误码，直接导致 `mic-kern-2` 日志出现 **`errors=1, pd=0/0`** |
| 输入挂起状态 (`input_suspend`) | `0x2a` (`BmOemInputSuspend`) | `0x2a` = 其他内部标志 | **`0x25`** (`input_suspend`) | 状态位失真 |
| 协商最大功率 (`power_max`) | `0x33` (`BmOemPowerMax`) | `0x33` = 偏移属性 | **`0x2c`** (`power_max`) | 协商功率读数恒为 `0` |
| 主电芯剩余/满充 (`fg1_rm` / `fg1_fcc`) | `0x8a` / `0x8b` | `0x8a` = `fg1_soc` (`100`), `0x8b` = `fg1_temp` (`30°C`) | **`0x77` / `0x78`** (`fg1_rm` / `fg1_fcc`) | 实机打印 `gauges=2(100/30+...)`，把 `100%` 和 `30°C` 误当成主电芯 `mAh`！ |
| 副电芯认证与容量 (`slave_auth` / `fg2_rm` / `fg2_fcc`) | `0xa5` / `0xa6` / `0xa7` | `0xa5` = `fg_vendor`, `0xa6` = `fg_voltage_max` (`4570 mV`), `0xa7` = `fg_charge_current_max` (`9090 mA`) | **`0x88`** (`slave_authentic`), **`0x95` / `0x96`** (`fg2_rm` / `fg2_fcc`) | 实机打印 `gauges=2(...+4570/9090)`（甚至被写进了 `tools/zizhan/tests/sheng-battmgr.c:171` 注释），实为截止电压 `4570 mV` 与最大电流 `9090 mA`！ |

- **修复设计**：严格遵守仓库分层原则，保留 `ShengBattmgr` 中 SM8550 默认枚举不破坏 `PongPlatform24` 兼容性，新增 `sheng_bm_board_props_zizhan()`（仅在 `zizhan` 设备层启用），按 `{0x03, 0x06, 0x13, 0x25, 0x2c, 0x77, 0x78, 0x88, 0x95, 0x96}` 发起只读查询。

#### 缺陷 `BAT-2`：`ShengBattmgr.c:255` 将 `BmCharge` (`mAh`) 误除以 `1000`

- 在 `zizhan` 固件中，`BATTERY_GET` prop `17`/`18` (`charge_full_design` / `charge_full`) 单位为 `uAh`（如 `4,500,000` / `3,404,000`），但 prop `15` (`charge_counter` / `BmCharge`) 返回值本身已经是 **`mAh`**（实机读数 `3227–3255`）。
- `ShengBattmgr.c:255` 执行 `s->raw_mah = V(BmCharge) / 1000`，将 `3255 mAh` 截断成了 **`3 mAh`**（`ZizhanSleep.h:395` 曾被迫在睡眠统计侧单独写分支绕过，但 IORegistry 中 `AppleRawCurrentCapacity` 仍为 `3`）。
- **修复设计**：在 `ShengBattmgr.c:255` 采用无损量纲自适应：`int32_t raw_chg = V(BmCharge); s->raw_mah = (raw_chg > 0 && raw_chg < 20000) ? raw_chg : raw_chg / 1000;`（手机电池容量不可能达到 `20,000,000 mAh` 或低于 `20 mAh` 而不触发 `uAh` 量级，同时完美兼容返回 `uAh` 的机型与返回 `mAh` 的 `zizhan`）。

### 1.3 ADSP `qti_battery_charger` GLINK 写协议逆向与安全评估

在 `qti_battery_charger.ko` 中：
- `.rodata+0x2778` 处的 `battery_prop_map[25]` 为：`[0, 2, 3, 1, 46, 0, 14, 12, 8, 17, 33, 34, 29, 51, 6, 28, 7, 22, 24, 72, 62, 60, 0, 20, 21]`。
- `battery_psy_set_prop`（函数偏移 `0x2f08`）对 `BC_BATTERY_STATUS_SET`（`opcode = 0x31`, `owner = 0x800a`, `type = 1`, 24 字节消息体 `{hdr, prop_id, value}`）**仅开放了两个标准属性写入口**：

1. **`prop_id = 10`（`BATT_CHG_CTRL_LIM`，对应 Linux `POWER_SUPPLY_PROP_CHARGE_CONTROL_LIMIT = 33`）**：
   - `0x3034` 处先校验 `val >= 0 && val < bcdev->num_thermal_levels`（原机 `dmesg` 打印 `set thermal-level: 0 num_thermal_levels: 16`，`battery.txt` 显示 `CHARGE_CONTROL_LIMIT_MAX=16`）。
   - 校验通过后向 ADSP 发送 `0..15` 的**热限流档位索引**，触发 `adsp.mbn` 内的 `set_thermal_limit` 状态机（`0` = 解除热限流；`1..15` 按小米出厂标定的双电芯安全阶梯逐步关停电荷泵并下调主 PMIC FCC 直至 `~500 mA` 保底档）。
   - **关键排雷**：同模块内高通公版遗留的 `restrict_chg_store@0x41c0` 试图把微安值（`uA`）写往 `prop_id = 10`，在小米 ADSP 固件上属于语义不匹配的死代码——**我们绝不能向 `prop_id = 10` 写入微安数，必须严格传 `0..15` 整数档位！**
   - **安全性**：纯 ADSP RAM 投票变量，断电、热重启或 ADSP SSR 后自动归零，100% 不触碰 PMIC NVM/SDAM，完全满足无人值守异常退出后的自愈要求（**判定：`GO`**）。

2. **`prop_id = 12`（`BATT_CHG_CURRENT`，对应 Linux `POWER_SUPPLY_PROP_CONSTANT_CHARGE_CURRENT = 29`）**：
   - `0x2fe0` 处打印调试串 `"Kernel Set FCC to %u"`，将 `uA` 为单位的目标恒流上限发送给 ADSP 的 `vote_for_fcc`（HLOS 投票通道；ADSP 取所有硬件 JEITA、电芯内阻与 HLOS 投票中的**最小值**执行，绝不会突破硬件安全上限）。
   - **安全性**：同样是纯 ADSP RAM 投票，重启自动失效。只要在驱动侧强制钳位 `500000 <= fcc_ua <= 3000000`（严禁传 `0` 关断充电管），即可作为可选 `zizhan_chg_ma=500..3000`（默认 `0` 不发送）桌面慢充开关（**判定：`GO`**）。

3. **80% 充电阈值与停充机制对比（`0x51` OEM 写属性风险甄别）**：
   - **`OEM_PROP_INPUT_SUSPEND`（`opcode = 0x51`, `prop = 0x25`，见 `input_suspend_store@0x6888`）与 `USB_ICL = 0`（`0x33`, `prop = 5`, `val = 0`）**：会直接关闭 PM8350B 的 VBUS 输入 Buck 转换器，整机功耗全部由电池承担（插着 USB 线却以 `-250..-1000 mA` 持续掉电）。若长时回归或桌面放置时发生挂起，会把电池放空至欠压保护——**判定：`HARD NO-GO`（严禁用于限充或阈值保护）**。
   - **`OEM_PROP_NIGHT_CHARGING`（`opcode = 0x51`, `prop = 0x27`，见 `night_charging_store@0x6abc`）与 `OEM_PROP_SMART_BATT`（`prop = 0x58`，见 `smart_batt_store@0x7ad0`）**：对应 `adsp.mbn` 中的 `"Charger NIGHT_CHARGING: value %d"`，是 MIUI 原生「夜间 80% 停充保护」通道——保持 VBUS Buck 继续向 `VSYS` 供电（电池电流近似 `0 mA`，不消耗电池循环），仅在 `SoC >= 80%` 时抑制向电芯灌流。
   - **为何标为 `CONDITIONAL` 而非直接 `GO`**：对 `adsp.mbn` 的符号审计发现了 `set_charging_props_to_sdam`。在没有主人在场执行单变量验证（「写入 `0x27=1` -> 热重启回原生 Android -> 确认 Android 未被永久锁在 80% 停充且 `fastboot` 供电正常」）之前，存在跨重启写入 PMIC SDAM 的潜在耦合风险。因此本阶段将其列为 **`CONDITIONAL`（默认编译期/启动期关闭，待主人拍板安排在场单变量验证后再开放 `zizhan_batt_hold80=1`）**。

### 1.4 温控链路（`ZizhanThermalService` + `PongCpuPolicy`）五处盲区与竞态审计

结合源码与 `gateb5-combined-1201.txt`、`video-8.klog.txt` 实机日志逐行比对，定位出以下 5 处真实盲区：

| 编号 | 位置（文件与行号） | 实机证据 / 触发机理 | 后果 | `DAILY-02` 修复方案 |
| :--- | :--- | :--- | :--- | :--- |
| **`T-1`** | `drivers/ArmDTPlatform/ZizhanTsensCore.h:69-71` (`ReadSensorOnce`) | `gateb5-combined-1201.txt` 记录 `invalid=6/40` (**15%**)，`video-8.klog.txt` 记录 `invalid=10/100` (**10%**)。TSENS v2 硬件多路轮巡更新寄存器瞬间，`SN_STATUS` (`0xa0 + 4*i`) 的 `VALID` (`BIT(21)`) 会短暂置 `0` 几个微秒；当前代码仅读 1 次即判 `kInvalid` | `t_us=50900714`（`82.4°C` 升温尖峰）恰在峰值核 `tsens0[5]` 上发生瞬态漏读；`t_us=62908263` 降温期漏读则将 `cpu_fresh` 清零，打断连续 3 次全有效样本计数，延迟解除限频 | 参照 Linux `drivers/thermal/qcom/tsens-v2.c`，当 `VALID == 0` 时执行最多 **2 次、`IODelay(5)`（合计封顶 `10 µs`）** 的有界重读 |
| **`T-2`** | `drivers/ArmDTPlatform/ZizhanThermalService.h:261-320` + `PongBattery.cpp:58` | 温控线程只看 SoC TSENS（CPU `90°C` / GPU `85°C`），**完全未读取电池温度 `BmTemperature`**，且 `PongBattery` 默认 `60 s` 才轮询一次 | 折叠态散热受限或边快充边跑负载时，即使 `917` 次循环老电池已升至 `>= 42°C`，XNU 仍允许 Prime 核跑满 `2.99 GHz` 且不降充电档位，完全退化为依赖 ADSP 硬件 JEITA `45–48°C` 硬切断 | `PongBattery` 在 `online && awake` 时将轮询缩短为 `15 s`（休眠/拔线保持 `60 s`），导出无锁原子快照 `{temp_deci_c, mono_sec, usb_online}`；`ZizhanThermalService` 增加软联动：`>= 41.0°C` 阶梯上调 `prop=10` 热充电档位，`>= 43.0°C` 联动触发 CPU/GPU EPSS 温和降频，`<= 39.0°C` 滞回恢复 |
| **`T-3`** | `drivers/ArmDTPlatform/ZizhanThermalPolicy.h:84-96` | 仅纳入 `tsens0[5..12]`（CPU 核）与 `tsens1[2,3]`（GPU），忽略了 `configs/zizhan-thermal-sm8475.json` 已声明的 `tsens0[1..4]`（`cpuss-0..3` 簇/L3）以及 `tsens1[8,9,14]`（`video` Iris2 VPU、`ddr`、`wlan`） | `VPU-04` 硬解与 Wi-Fi 高吞吐并发时，VPU/DDR/WLAN 局部热点无软件监控覆盖 | 将 `tsens0[1..4]` 并入 CPU 域最大值计算；新增 SoC 辅助域 `aux_max`（覆盖 `tsens1[8,9,14]`），超 `85°C` 时协同触发系统热保护 |
| **`T-4`** | `drivers/ArmDTPlatform/ZizhanThermalService.h:243-259` | 启动线程循环等待 `rootvnode != NULL`（最长 `30 s`，尽管该驱动只映射 `/chosen/zizhan-tsens-v2` MMIO，根本不读任何文件！）随后又硬睡 `IOSleep(5000)` | 冷启动前 `18 s` 全核二进制验签阶段（历史记录曾达 `88.4°C` 瞬态峰值）处于温控真空盲窗 | 删除无用的 `rootvnode` 等待与 `IOSleep(5000)`，只要 `pong_thermal_domain_count() >= 3`（`PongCpuPolicy` 就绪）即刻进入 `1 Hz` TSENS 采样 |
| **`T-5`** | `drivers/PongPower/PongAdsp.cpp:706` + `PongBattery.cpp:399` | ADSP 发生致命错误触发 `dspState(0)` 时，`native_battery_stats` 保留最后一次采样值未标记过期 | 若温控直接读取旧电池温度，可能将失联前的 `43°C` 永久锁死在限频态，或把失联前的 `30°C` 当作实时安全温度 | 电池温度快照必须附带单调时钟戳 `mono_sec`；`ZizhanThermalService` 校验 `now_sec - mono_sec <= 45`，超龄或 `adsp_ready == false` 时将电池温控子状态置为 `SKIP`（释放电池源软投票，保留硬件 TSENS 独立保护） |

### 1.5 SM8475 电池与温控操作安全边界总表（Go / Conditional / Hard No-Go）

| 操作类别 | 具体接口 / 寄存器 / Opcode | 持久性 | 裁决结论 | 工程依据与安全护栏 |
| :--- | :--- | :--- | :--- | :--- |
| 只读标准属性查询 | GLINK `0x30` (`BATTERY_GET`), `0x32` (`USB_GET`), `0x04`/`0x07` (`NOTIFY`) | 无副作用 | **`GO`** | 已在机验证数百次；唤醒充电态 `15 s` / 常规 `60 s` 兼顾实时性与低功耗 |
| SM8475 板级 OEM 只读遥测 | GLINK `0x50` (`BOARD_GET`) 仅查 `zizhan` 核实 ID：`0x03,0x06,0x13,0x25,0x2c,0x77,0x78,0x88,0x95,0x96` | 无副作用 | **`GO`** | 消除 `BAT-1` 的 `errors=1` 与假双电芯读数；保留 `zizhan_batt_board=0` 一键关闭开关 |
| ADSP 阶梯热充电限流 | GLINK `0x31` (`BATTERY_SET`) `prop = 10` (`BATT_CHG_CTRL_LIM`), `val = 0..15` | ADSP RAM（重启清零） | **`GO`** | 小米原厂 16 档热限流标准通道；驱动硬校验 `0 <= val <= 15`，退出或降温写 `0` |
| ADSP 恒流充电软上限 | GLINK `0x31` (`BATTERY_SET`) `prop = 12` (`BATT_CHG_CURRENT`), `val = 500000..3000000` (`uA`) | ADSP RAM（重启清零） | **`GO`（Opt-in）** | 默认关闭（`zizhan_chg_ma=0`）；显式启用时硬钳位 `500..3000 mA`，绝不传 `0` |
| USB SDP/CDP 输入限流 | GLINK `0x33` (`USB_SET`) `prop = 5` (`USB_INPUT_CURR_LIMIT`), `val = 500000..3000000` (`uA`) | ADSP RAM（拔插/重启清零） | **`GO`（Opt-in）** | 现役已实现（`pong_usb_sdp_ma`），补充下限 `>= 500 mA` 防呆，防止误配低流断供 |
| TSENS 重读与全传感器覆盖 | MMIO 只读 `0x0c263000` / `0x0c265000` + EPSS `PERF_STATE_DESIRED` `0x18354300` | SoC 寄存器（重启恢复） | **`GO`** | 解决 `T-1..T-5` 盲区，纯只读传感器 + 已充分验证的 EPSS 频率上限接口 |
| MIUI 原生 80% 夜间停充 | GLINK `0x51` (`BOARD_SET`) `prop = 0x27` (`OEM_PROP_NIGHT_CHARGING`, `0/1`) | **待验证是否写 SDAM** | **`CONDITIONAL`** | 维持 `VSYS` 供电不漏电，但须主人在场完成单变量重启非持久化验证后方可开放 opt-in |
| 输入挂起 / 零电流断充 | GLINK `0x51` `prop = 0x25` (`input_suspend`) 或 `0x33` `prop = 5, val = 0` | 可能跨软重启残留 | **`HARD NO-GO`** | 切断 VBUS Buck 迫使插线状态下纯靠电池放电，存在耗干电池死锁风险 |
| 船运断电 / 电量计封签 / 伪造温度 | GLINK `0x36` (`BC_SET_SHIP_MODE`), `0x51` `0xaf` (`fg_seal_set`), `0x05` (`vbus_disable`), `0x53` (`thermal_remove`), `0x52`/`0x5c`/`0x5d` (`fake_*`) | **硬件锁死 / 破坏保护** | **`HARD NO-GO`** | 船运模式直接切断电池 FET 导致远端无法唤醒；伪造温度/移除温控直接危及双电芯安全 |
| 底层 PMIC / 电荷泵 SPMI 直写 | SPMI `0xc42d000` / `0xc432000` 写 `PM8350B` SCHG/QBG/FG、`BQ2597x`/`SMB1396`、充电 SDAM | **NVM / SDAM 硬件级** | **`HARD NO-GO`** | 绕过 ADSP 仲裁极易破坏双电荷泵均流与硬件过压/过流保护，代码层与评审层永久禁止 |

---

## 第二部分：`system-apps`、日用用户态与脚本工具链健壮性审计及 `DAILY-02` 实施方案

### 2.1 与并行开发线的严格非重叠边界声明

为确保多工作树零冲突合入，`DAILY-02` 实施范围已逐文件排除以下在研改动：
- **绝不触碰 `PERF-02A` 范围**：`PongAth11k.c` / `PongWifiPlatform.cpp` MSI W1C、`NativeAdrenoPublish.cpp` fence 轮询、`PongAdrenoScanout.cpp` `zcFlip()`、`PongUfsTransport.cpp` 休眠延时、`ZizhanGpuDcvs.h` 3% 唤醒抖动、XNU `0051` ramoops 行缓冲、`ZizhanThermalService.h:300` 常规 `IOLog` 静默开关、`bt_compat18.c:532` `zizhan_bt_oilog` 开关。
- **绝不触碰 `PERF-02B` 范围**：XNU `0052` UBC 多线程哈希与 512 KiB PRDT、`ZizhanBtProbe.h` IBS 退避、`PongCpuPolicy.h` 触摸提频、`miniamfi_entitlements.cpp` 缓存、`PongAdsp.cpp:660` / `ZizhanSlpi*` 传感器合并、`ZizhanPanelVrr.h` VRR、`ui_compat18.c:3508-3543` (`cover_orient_lock_watch` 反射缓存与 `1500 ms` 轮询周期) 及 `PongWifiNet.cpp` 分配优化。
- **绝不触碰 `VPU-05` 范围**：`drivers/ZizhanVpu/*`、`ZizhanVtParavirt.cpp`、B-frame 重排、动态分辨率 IPSC 及默认 `zizhan_vpu_service=1 zizhan_vpu_vt=1` 切换。

### 2.2 日用痛点与守护进程 / 系统应用 / 脚本审计发现

1. **22H374 `runningboardd` 全局 `6 MiB` Jetsam 陷阱审计**：
   - 在 iPadOS 18.7.10 (`22H374`) 中，`com.apple.jetsamproperties.J171/J172.plist` 的 `Version4.Daemon.Override.Global` 将所有未单独登记的 LaunchDaemon 硬限制在 **`6 MiB` `InactiveHardMemoryLimit`**（此前 `vpu-bench18` 在 `8.69 MiB` RSS 时即被 `Jetsam` 秒杀，直至 `76b10661` 补齐双层声明才解决）。
   - 全面扫描仓库自建守护进程发现：**`org.unixnu.zizhan.wifi-service`（`userland/wifi_service_stage.py:59-61`）既没有 `KeepAlive`、也没有 `JetsamProperties`、没有 `com.apple.private.memorystatus` 签名权限、更未写入 `com.apple.jetsamproperties.*.plist` Override**！而 `wifi-service18` 链接了 Foundation / Security / CoreFoundation 并执行 HTTPS/DHCP 租约修复，一旦因后台内存压力超过 `6 MiB` 被杀，`launchd` **永远不会重启它**，直接导致深睡唤醒或路由器重续租后默认路由与 DNS 永久断联！同理，`com.apple.sleepd`（`sleepserver`，`userland/build-ipados18.py:1057`）也缺少 `Version4.Daemon.Override` 登记。
   - 此外，`userland/build-ipados18.py:1461` (`refresh_jobs`) 重建任务缓存时会无差别清空 `LaunchDaemons/*.plist` 并覆写 `jetsamproperties`，把 `os-trial-edit.py` 注入的 `org.unixnu.zizhan.wifi-service` 及测试项全部抹掉；而 `vpu-bench-stage.sh:60` / `vt-bench-stage.sh:73` 在二次以 `SNIPPET_*_AUTORUN=0` 运行时不会清理旧镜像中已存在的自启 LaunchDaemon plist。
2. **休眠唤醒与外屏/内屏切换链路审计**：
   - **内/外屏开合切换**：`ZizhanHallProbe.h` + `ZizhanDisplayPowerService.h` + `ui_compat18.c:3545-3780` 已有完备的 `hall_folded` 消抖、背光切换与外屏 `1080×2520` 9:16 居中裁剪；但在 `system-apps` 分发入口 `ui_compat18.c:4463`，`"Photos"` 被误放入 `is_core_daemon_or_shell()` 名单，导致系统相册跳过了外屏 9:16 窗口约束与定位/触觉兼容层！
   - **蓝牙传输层重连**：`bt_compat18.c:239-262` (`bt_virt_open`) 在 `/dev/cu.bluetooth` 二次打开 `-out` 返回 `EBUSY` 时，把只写 `O_WRONLY` 的 `write_fd` 直接 `dup()` 给读通道 `bt_virt_rx_fd`，引发后续每次 `read()` 返回 `EBADF`。
   - **时钟与时区**：`ZizhanSleep.h:303` 在深睡期间保持 CPU 0 屏蔽中断 `250 ms` WFI 步进，硬件 `CNTVCT` 连续不丢秒；但 `init.c:341` 处理 `pong_tz=` 时仅改了 `/private/var/db/timezone/localtime` 软链而未同步 `.GlobalPreferences.plist` 的 `AppleTimeZone`，且长睡眠唤醒后 `SpringBoard` 锁屏/状态栏时钟在整分定时器触发前可能滞后最多 `60 s`。
   - **音频唤醒衔接**：`ZizhanAudioPlugIn.c:488-574` 在深睡唤醒或 ADSP SSR 后若 `gControl->out_seq` / `out_anchor_host` 重置，而 `gZeroOrigin` 与 `out_written` 未对齐，会出现 `t <= written` 的短暂静音追赶窗。
3. **打包与无人值守试验脚本防呆审计**：
   - `ci_boot_ufs.sh:11-16`：`OUT=$SRC/out/$NAME; rm -rf "$OUT"` 未校验 `NAME` 字符集且未拦截 `video-8`、`next-vpu04-isphysmem-attended-1201`、`gateb5-combined-1201`、`u04-tier1-1130` 等封存目录；且无人值守打包未自动补齐或强制核验 `pong_autoreset`。
   - `build-ipados18-bootimg-local.py:135`：虽然校验了 `cmdline < 1024 B`，但未校验 `--chosen-blob zizhan-boot-args=... <= 1020 B`（XNU 补丁 `0035` 中 `zizhan_boot_args_all` 缓冲区为 `2048 B`，若 cmdline 接近 `1024 B` 且 `zizhan-boot-args` 超 `1020 B` 将触发截断或 `sysctl` `ENOMEM`）。
   - `cycle.sh` / `cycle-resume.sh`：`cycle.sh` 未在 `fastboot boot "$IMG"` 前解包校验镜像内 `unixnu.toml` 是否真的含有非零 `pong_autoreset=<1..3600>`（防止手误打进无回退镜像卡死在 iOS），也未校验起跑前 Android 电池温度（`>= 43°C` 应缓跑降温）及 `ZIZHAN_ANDROID_RETURN_IMG` 的已知良品哈希；`cycle-resume.sh:40-68` 则尚未同步 `cycle.sh` 的 `900 s` / 2-kick 上限与 `wait-android.py` 验收器。

### 2.3 `DAILY-02` 可直接落地实施清单（按优先级与收益/风险比排序）

| ID | 优先级 | 目标文件、函数与精确行号 | 改动内容摘要 | 收益 / 风险 | 主机单测设计（无需真机即可 100% 回归） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`D2-01`** | **P0** | 1. `tools/zizhan/mac/ci_boot_ufs.sh:11-16,174-183`<br>2. `scripts/build-ipados18-bootimg-local.py:132-137`<br>3. `scripts/build-ipados18-prelinked-boot.py:33-35,85-90`<br>4. `tools/zizhan/mac/cycle.sh:13-33,53-60`<br>5. `tools/zizhan/mac/cycle-resume.sh:40-68`<br>6. `tools/zizhan/mac/os-trial-edit.py:111` (`guard`) | 1. `ci_boot_ufs.sh` 强制校验 `NAME =~ ^[A-Za-z0-9._-]+$` 并硬拒绝覆盖封存锚点目录；非 `ATTENDED=1` 时默认注入/强制要求 `pong_autoreset=<60..3600>` 且拒绝启用 `zizhan_audio_attended=1`。<br>2. `build-ipados18-bootimg-local.py` 同时校验 `len(cmdline) < 1024` 与 `zizhan-boot-args <= 1020 B`。<br>3. `cycle.sh` 在 `fastboot boot` 前只读扫描 `$IMG` 内 `PONGFAT1` / `unixnu.toml` 确认含有效 `pong_autoreset`、校验回退 `boot_b.img` SHA-256（默认 `754e6bd0...`）、起跑前若 Android 电池 `>= 43.0°C` 则拒绝热起跑；同步升级 `cycle-resume.sh` 与 `os-trial-edit.py` `guard()`。 | **极高收益 / 极低风险**（纯宿主脚本守卫，彻底封堵误覆写锚点与无回退锁机隐患） | 新增 `tools/zizhan/tests/boot-packaging-guards.py`：构造伪造封存名、非法路径、`>1020 B` boot-args、缺失 `pong_autoreset` 的测试镜像与高温 mock `adb`，断言 100% 非零退出拦截；合法输入 100% 放行；接入 `check-daily-use-host.py` |
| **`D2-02`** | **P0** | 1. `userland/wifi_service_stage.py:37-73` (`stage_wifi_service`)<br>2. `userland/build-ipados18.py:539-545,1046-1062,1461-1471` (`refresh_jobs`)<br>3. `tools/zizhan/mac/os-snippets/vpu-bench-stage.sh:60-78` & `vt-bench-stage.sh:73-95` | 1. 为 `org.unixnu.zizhan.wifi-service` 增加 `KeepAlive={'SuccessfulExit': False}`、`ThrottleInterval=5`、`POSIXSpawnType='Interactive'`、`JetsamProperties={'JetsamMemoryLimit': 16384, 'JetsamPriority': 18}`、`com.apple.private.memorystatus` 签名权限，并在 `com.apple.jetsamproperties.*.plist` 写入 `ActiveSoft=16, InactiveHard=16, Priority=140`（同步为 `com.apple.sleepd` 登记 `16 MiB` Override）。<br>2. `refresh_jobs` 保留已有 `org.unixnu.zizhan.*` 守护项与对应 Jetsam Override；当 `SNIPPET_*_AUTORUN=0` 时显式移除残留自启 plist。 | **极高收益 / 低风险**（根除后台 `6 MiB` Jetsam 杀死 `wifi-service18` 导致深睡后断网不自愈的问题） | 新增 `tools/zizhan/tests/jetsam-stage-policy.py`：在临时目录合成模拟 `22H374` `LaunchDaemons` + 二进制 `jetsamproperties.J171.plist`，运行 `wifi_service_stage.py`、`refresh_jobs` 与 `AUTORUN=1->0` 切换，用 `plistlib` + `ldid -e` 校验双层 Jetsam 限额、权限与幂等清理 |
| **`D2-03`** | **P1** | `userland/bt_compat18.c:239-262` (`bt_virt_open`) 及对应 `close` 拦截路径 | 将 `/dev/cu.bluetooth` 打开标志统一改为 `O_RDWR | O_NOCTTY`（仅在纯测试 FIFO 单向管道不支持 `O_RDWR` 时回退分立打开），并在 `dup(write_fd)` 前通过 `fcntl(write_fd, F_GETFL)` 确认含可读权限（`O_RDWR`），同时在 `close()` 时同步清空缓存的 `write_fd`，消除 `EBADF` 与悬空 FD 复用。 | **高收益 / 低风险**（修复 `bluetoothd` 软复位重开串口时的确定性 `EBADF` 读失败） | 新增 `tools/zizhan/tests/bt-virt-open.{c,py}`：在 macOS clang 与 Linux `gcc:14` ASan/UBSan 下模拟 `-out` `EBUSY` 回退、`close` 后重开与双向 `read`/`write`，断言 `0` 次 `EBADF` |
| **`D2-04`** | **P1** | 1. `userland/init.c:308-349` (`prepare_runtime_paths`)<br>2. `userland/ui_compat18.c:4578-4605` (`pong_ui18_start` `SpringBoard` 分支) | 1. `init.c` 在根据 `pong_tz=` 更新 `/private/var/db/timezone/localtime` 时，校验目标 zoneinfo 文件存在后原子同步 `/private/var/Managed Preferences/mobile/.GlobalPreferences.plist`（或 `/var/mobile/Library/Preferences/.GlobalPreferences.plist`）中的 `AppleTimeZone`。<br>2. `SpringBoard` 注册 `IOPMrootDomain` 系统唤醒回调：当唤醒跨度 `>= 5 s` 时在主线程调用 `[NSTimeZone resetSystemTimeZone]`、发送 `NSSystemClockDidChangeNotification` 并触发锁屏/状态栏时间视图立即重绘。 | **中高收益 / 低风险**（消除深睡唤醒后锁屏/状态栏时钟短时停滞与日程/Foundation 时区不一致） | 新增 `tools/zizhan/tests/tz-wake-sync.py`：验证非法路径穿越 `pong_tz=../../etc` 被拒、合法 `Asia/Shanghai` 软链与二进制 plist 同步一致、唤醒时间差防抖逻辑正确 |
| **`D2-05`** | **P1** | `userland/ui_compat18.c:4459-4516` (`is_core_daemon_or_shell`, `pong_ui18_start`) | 1. 从 `is_core_daemon_or_shell()` (`line 4463`) 移除 `"Photos"`，使其正常挂载 `zizhan_app_sandbox_compat_policy`（含外屏 `1080×2520` 9:16 窗口约束与触觉反馈兼容）及 `zizhan_cllocation_policy`。<br>2. 将 `line 4509` 的 `!strcmp(name, "Photos")` 扩展为同时匹配 `"Photos"` 与 `"MobileSlideShow"`，挂载 `photos_context_image` 后不再提前跳过通用 App 兼容层（避免重复挂载采用 `dispatch_once` 守卫）。 | **中高收益 / 低风险**（补齐系统相册在外屏折叠态下的 9:16 布局与防崩溃保护） | 新增 `tools/zizhan/tests/photos-proc-match.{c,py}`：编译提取进程分发判定矩阵，验证 `SpringBoard`、`Preferences`、`Photos`、`MobileSlideShow` 及第三方 App 各自命中的 hook 集合精确无误 |
| **`D2-06`** | **P1** | `userland/zizhan-keyboard-test18.h:68-89,145-195` (`zizhan_kbd_service_matches`, `zizhan_kbd_worker`) | 1. 对匹配的虚拟 HID 键盘服务（`PrimaryUsagePage == 1 && PrimaryUsage == 6`）补齐 `CountryCode = 33` (ANSI) 与 `StandardType = 0` 属性回包，避免 UIKit 将其识别为未知布局键盘。<br>2. 新增可选 `zizhan_key_submit=2`（仅在自动化键盘注入或显式开启时生效）：在中文输入法环境下发送地址栏 URL 后，支持 `Escape` 关闭候选浮层或间隔 `350 ms` 的双段提交，解决 `MobileSafari` `SFUnifiedBar` 吞掉单次 `Return` 仅上屏文本不跳转的问题。 | **中收益 / 极低风险**（打通 `MobileSafari` 硬件键盘/自动化 URL 导航闭环，默认不影响常规按键） | 扩展 `tools/zizhan/tests/keyboard-scenario.py`：覆盖键盘 HID 属性字典回包、`zizhan_key_submit=2` 事件时序与边界参数校验 |
| **`D2-07`** | **P2** | `userland/installer/ZizhanInstaller.m:945-955` (`uninstallBundleID:`), `1191-1251` (`pin_zizhan_apps_to_springboard_page1`) | 1. 对齐安装路径（`line 1146`），在 `uninstallBundleID:` (`line 951`) 增加 `if (!miDone)` 判断后再调用 `_LSPrivateRebuildApplicationDatabasesForSystemApps:...`，消除卸载成功后的多秒级全局数据库重复重建卡顿。<br>2. 写入 `IconState.plist` 后对文件及父目录执行 `fsync()`，优先尝试 `SIGTERM` 优雅重启 `SpringBoard`（超 `2 s` 未退出再回退 `SIGKILL`），若首次开机 `IconState.plist` 尚未生成则记录清晰跳过日志不报错。 | **中收益 / 极低风险**（提升应用卸载响应速度与桌面图标持久化可靠性） | 扩展 `tools/zizhan/tests/ipa-install18.py`：验证 `miDone=YES/NO` 两条分支对 `_LSPrivateRebuild...` 的调用次数（`0` vs `1`）及缺失/损坏 `IconState.plist` 时的安全降级 |
| **`D2-08`** | **P2** | `userland/ZizhanAudioPlugIn.c:488-574` (`ZizhanAudio_StartIO`, `ZizhanAudio_DoIOOperation`) | 在 `StartIO` 与 `DoIOOperation` 中记录上次观测到的内核共享页 `gControl->out_seq`；当深睡唤醒或 ADSP 重启导致 `out_seq` 变化或 `out_written == 0` 时，立即将 `gZeroOrigin` 与当前 `out_written` 重新对齐并递增 `gZeroSeed` 通知 CoreAudio `audiomxd` 重建时间戳映射，消除 `t <= written` 水位错位静默窗。 | **中收益 / 低风险**（加固日用多次深睡唤醒后的外放/听筒首帧出声稳定性，不改内核音频驱动） | 扩展 `tools/zizhan/tests/zizhan-audio-plugin.py`：在共享内存模拟页上注入深睡 `mach_absolute_time` 大跨度跳变与 `out_seq` 重置，断言首轮 `DoIOOperation` 立即推进 `out_written` 无死锁/静默窗 |

> **注**：第一部分裁决为 **`GO`** 的内核电池遥测修正（`BAT-1`/`BAT-2`）与温控安全加固（`T-1..T-5` + ADSP `0x31` `prop=10` 软联动）建议在 `DAILY-02` 中拆分为独立子提交（如 `DAILY-02K` 内核电源温控篇 + `DAILY-02U` 用户态与工具链篇），分别通过 `tools/zizhan/tests/sheng-battmgr.py`、`tools/zizhan/tests/thermal-policy.py` 与双 defconfig 内核编译验证后再安排受控实机试验。

---

## 第三部分：已合入过时临时构建产物的只读磁盘盘点与安全清理方案

> **严格红线声明**：本节所有数据均在 `2026-12-02 01:55 CST` 通过**纯只读命令**（`df`、`du -sk`、`shasum -a 256`、`git -C ... status/rev-parse` 及只读 `getattrlist(ATTR_CMNEXT_PRIVATESIZE)`）采集；**本轮执行了 0 次文件删除、移动或改写**。根据全局规则，删除文件属于不可逆操作，下文清理命令仅供主人在拍板确认具体分级后执行。

### 3.1 全局磁盘水位与目录分布总览

- **所在卷（`/System/Volumes/Data`）**：总容量 `926 GiB`，已用 `467 GiB`（`53%`），**当前剩余可用 `427 GiB`**，APFS 本地快照数 `0`（`2026-11-29` 第一轮 Tier-A 清理曾释放 `329.27 GiB`，随后 `11-30..12-01` 多轮 VPU / Gate B 编译与试验净增约 `27.6 GiB`）。
- **项目根目录（记为 `$ZIZHAN_ROOT`，其源码与构建主目录为 `$ZIZHAN_SRC`）及 `<orca-workspaces>/UniXNU-zizhan/` 占用拆解**：

| 顶层路径（脱敏占位符） | `du` 表观大小 | 物理空间特征说明 |
| :--- | ---: | :--- |
| `$ZIZHAN_SRC/work/userland-22H374/` | `132.02 GiB` | **含大量 APFS `cp -c` 写时复制克隆**：其中 `trial/` 下 10 个 `64g` `.cdr` 表观 `63.75 GiB`，但真实独占物理块（`privatesize`）合计仅 **`8.6 MiB`**！真实物理占用主要在基准母盘与 `prepared/`、`decrypted/`、`restore/`（均属现役保护资产） |
| `$ZIZHAN_SRC/work/`（除 `userland-22H374/` 外其余 88 项） | `45.32 GiB` | 含共享缓存 `pong-work` (`9.49 GiB`)、`dsc-22H374` (`4.21 GiB`)、保护锚点 `m3-hardened-build-1201` (`3.51 GiB` du / `2.42 GiB` priv)，以及可清理的 19 个 `*-build` 树与 11 月早期试验树 |
| `$ZIZHAN_ROOT/<ipsw-cache>/` | `13.02 GiB` | 官方 IPSW / Restore 原始固件缓存（**共享保护红线，0 触碰**） |
| `$ZIZHAN_SRC/out/`（26 个子目录 + 2 个镜像） | `11.11 GiB` | 100% 独立物理块（无 APFS 克隆）；其中 4 个目录 + 2 个工具镜像属保护/基线资产（`1.87 GiB`），其余 **22 个历史试验目录（`9.25 GiB`）已全部合入 `main`** |
| `$ZIZHAN_ROOT/logs/` | `3.81 GiB` | 历次实机试验 klog、截图与诊断归档（**历史证据保护，0 触碰**） |
| `$ZIZHAN_SRC/verify/` | `3.03 GiB` | 11 月初独立复核临时树（真实独占 `privatesize = 751.1 MiB`，其余与主树共享克隆块） |
| `$ZIZHAN_SRC/uefi-zizhan/` | `2.93 GiB` | UEFI 源码与编译工具链检出（**红线锚点 #2，0 触碰**） |
| `$ZIZHAN_ROOT/backup/` | `1.82 GiB` | 含 `2026-10-28-V14.0.15.0` 全分区原始备份 `1.51 GiB`（**救砖红线，0 触碰**） |
| `<orca-workspaces>/UniXNU-zizhan/`（30 个 worktree） | `0.38 GiB` | `386.6 MiB`：其中 **6 个活跃/未合入 worktree 严禁触碰**，24 个已合入 `main` 且干净的旧 worktree 共 `319.8 MiB` |

### 3.2 绝对保护红线清单（9 大核心锚点 + 现役基线与在研分支，100% 只读核验通过）

> **关键路径防呆发现（极其重要）**：任务交接文档中的简写路径 `$ZIZHAN_SRC/work/build-play206/kernel` 在本地磁盘上的**真实物理路径为 `$ZIZHAN_SRC/work/m1-firstsound/build-play206/kernel`**（该目录整体 `532.9 MiB`）。任何后续清理脚本必须同时将 `$ZIZHAN_SRC/work/m1-firstsound` 列入硬锁白名单，严禁因只匹配顶层 `work/build-play206` 而误伤 `m1-firstsound`！

| 锚点编号 | 保护对象路径（脱敏表示） | 实测字节数 / Git 状态 | 实测完整 SHA-256 / Commit SHA | 核验状态 |
| :---: | :--- | :--- | :--- | :---: |
| **#1** | `$ZIZHAN_SRC/UniXNU-zizhan` | `371.9 MiB`, `dirty = 0`（干净检出） | `fcabc4528bc98dd9a8e20d42f6fe8c979878b016` (`wip/2026-11-17-audio-sensors`) | **PASS (完好)** |
| **#2** | `$ZIZHAN_SRC/uefi-zizhan` | `2.93 GiB`, `dirty = 0`（干净检出） | `61cad54cff927e06f0019d8562a922c37eb0302c` (`claude/2026-11-22-m3-direct`) | **PASS (完好)** |
| **#3** | `$ZIZHAN_SRC/work/m1-firstsound/build-play206/kernel`<br>*(简写别名：`work/build-play206/kernel`)* | `45,155,584 B`（所在目录 `532.9 MiB`） | `34c079dec9834e85c93a3d339d4d5d002b93a057c4b1a4afe6d5aa564186a2c0` | **PASS (完好)** |
| **#4** | `$ZIZHAN_SRC/out/video-8/pong-xnu-initial.img` | `102,572,032 B`（所在目录 `430.3 MiB`） | `b586aa1916b2b3bf142efab0252eab1ca77aa09f697ef5bfb879ec761d9c1ae5` | **PASS (完好)** |
| **#5** | `$ZIZHAN_SRC/work/m3-standalone-1129/pong-xnu-aprime.img` | `201,326,592 B`（所在目录 `288.2 MiB`） | `ed20335e238d0d4afddfb13bd69c4879b335f3efb1f3251ab688f61e6b5d9a70` | **PASS (完好)** |
| **#6a** | `$ZIZHAN_SRC/work/m3-hardened-build-1201/SILICIUM_UEFI.fd` | `3,145,728 B`（所在目录 `3,590.2 MiB`） | `990635a8c03a9de2be579a9079e9487b00fdbf77952b43b23723076867a1057e` | **PASS (完好)** |
| **#6b** | `$ZIZHAN_SRC/work/m3-hardened-build-1201/pong-xnu-aprime.img` | `201,326,592 B` | `267edf561859388f6ca8d8e167d18a34a21fabe688c8fc87ff10f75ee9dc257f` | **PASS (完好)** |
| **#7** | `$ZIZHAN_SRC/out/next-vpu04-isphysmem-attended-1201/pong-xnu-initial.img` | `102,572,032 B`（所在目录 `431.0 MiB`） | `8754f7f8f3094bf10dc761da73d7f958ffda709b982c2f2aa61405b4be56829b` | **PASS (完好)** |
| **#8** | `$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img` | `201,326,592 B`（原机 Android 强制回退镜像） | `754e6bd04ab9f7a24cd26b4b9aa5c974ff6333156c98aa30317d61a2c1f1a7c3` | **PASS (完好)** |
| **#9** | 机内 `/data/hackios/root.img` (`20,822,622,208 B`) + 现役 `/data/hackios/root-64g.img` (`vpu04-v35-64g`) + 宿主基准 OS 镜像 (`vpu04-v35-64g`, `vpu03b2-v34-64g`, `next-cand-v28-64g`, `sens-hal-v27-64g`, `sens-hal-v26-64g`, `prepared/`, `decrypted/`, `restore/`, `template/`) + 共享缓存 (`pong-work`, `dsc-22H374`, `pong-inputs`, `firmware`, `sensors-vendor`, `bt-fw`, `<ipsw-cache>`, `backup`, `logs`, `UniXNU-pin`, `UniXNU-review-20261104`, `sheng`, `venv`) | 只读核验存在且 0 触碰（本轮严格不执行 `adb`） | 还包括最新合入基线产物：`out/gateb5-combined-1201/pong-xnu-initial.img` (`e0baab38dc9d...`)、`out/u04-tier1-1130` (`26e194225484...`)、`out/zizhan-uefi.img` (`8b82d0a341c4...`)、`out/ramoops-dump.img` (`45e32b4832c2...`) 及 `work/next-candidate-gateb5-build` | **PASS (完好)** |

#### 额外严禁触碰的活跃 / 未合入 Git Worktree 清单（共 8 个，0 触碰）
1. `<orca-workspaces>/UniXNU-zizhan/daily01-design`（当前本任务工作树 `wip/2026-12-02-daily01-design`）
2. `<orca-workspaces>/UniXNU-zizhan/perf01-audit-design`（`ahead=1`，并行已提交待合入）
3. `<orca-workspaces>/UniXNU-zizhan/perf02a-p0-wins`（`ahead=1, dirty=9`，并行活跃开发中）
4. `<orca-workspaces>/UniXNU-zizhan/vpu-enc-design`（`ahead=1`，并行已提交待合入）
5. `<orca-workspaces>/UniXNU-zizhan/vpu05-bframe-dynres`（`dirty=10`，并行活跃开发中）
6. `<orca-workspaces>/UniXNU-zizhan/perf02b-deep-opt`（若已创建或即将派发，一律保留）
7. `$ZIZHAN_SRC/wt-codex-therm`（`wip/2026-11-18-thermal-daily`，`ahead=3` 未合入历史参考提交）
8. `$ZIZHAN_SRC/wt-power-merge`（`wip/2026-11-18-power-merge`，`ahead=1` 未合入历史参考提交）

---

### 3.3 可安全归档 / 清理的分级盘点清单（须经主人拍板确认后执行）

#### 第一级（Tier A — 强烈推荐首选）：已合入 `main` (`c9553c23`) 的 `11-28..12-01` 过程试验目录与临时编译树
- **真实物理可释放空间（`ATTR_CMNEXT_PRIVATESIZE`）**：**`10.42 GiB`（`10,672.3 MiB`）**（无 APFS 克隆共享，删多少释放多少真实 `df` 空间！）
  - *保守子选项（Tier A-Lite）*：若希望连这 22 个历史目录里的 `pong-xnu-initial.img` 也一并留档，仅删除其内部可 100% 重新打包生成的 `stage/`、`payload-fat.img`、`payload.ramdisk` 与 `kernel-ipados18.macho`，亦可**真实释放 `8.32 GiB`**，且所有 `.json`/`.txt` 构建清单 100% 原地保留。

| 子项 | 路径范围（`$ZIZHAN_SRC/...`） | 数量 | `du` 表观 | 真实物理可释放 (`privatesize`) | 为何可安全清理 |
| :--- | :--- | :---: | ---: | ---: | :--- |
| **A1** | `out/{daily-10, daily-1129, m3-ios-1128, m3-ios-1129, main-vpu03-attended-1201, next-cand-1130, soak-1128, video-5}`（8 个）+ `out/vpu01-probe2-{,r2-,r3-}1130`（3 个）+ `out/vpu02-h264-{,r2-,r3-,r4-}1130`（4 个）+ `out/{vpu03a-hevc-1130, vpu03b1-service-1130}`（2 个）+ `out/vpu03b2-vt-{,r3-,r4-}1130`（3 个）+ `out/{vpu04-1080p-1201, xnu0050-isphysmem-1201}`（2 个） | 22 个目录 | `9,472.6 MiB` (`9.25 GiB`) | **`9,472.6 MiB` (`9.25 GiB`)** | 对应源码已通过 Gate B 2.0 / 3.0 / 4.0 / 5.0 全部合入 `main` (`c9553c23`)；其设备运行 klog 与 SHA-256 证据早已独立归档于 `$ZIZHAN_ROOT/logs/` 与 `porting.toml`；现役综合镜像 `gateb5-combined-1201`、`next-vpu04-isphysmem-attended-1201`、`video-8`、`u04-tier1-1130` 均不在列 |
| **A2** | `work/{gateB2-1130-build, gateB3-1130-build, next-cand-1130-build, next-candidate-gateb4-build, u04-tier1-1130-build}`（5 个）+ `work/vpu01-probe2-{,r2-,r3-}1130-build`（3 个）+ `work/vpu02-h264-{,r2-,r3-,r4-}1130-build`（4 个）+ `work/{vpu03a-hevc-1130-build, vpu03b1-service-1130-build}`（2 个）+ `work/vpu03b2-vt-{,r3-,r4-}1130-build`（3 个）+ `work/{vpu04-1080p-1201-build, xnu0050-isphysmem-1201-build}`（2 个） | 19 个目录 | `1,199.7 MiB` (`1.17 GiB`) | **`1,199.7 MiB` (`1.17 GiB`)** | 纯单次试验 `.o` / `.macho` 中间编译目录，全部已被 `work/next-candidate-gateb5-build` 与 `main` 取代；不触碰 `m1-firstsound/build-play206` 与 `pong-work` 共享基底 |

#### 第二级（Tier B — 按需可选）：11 月中早期临时试验编译树与 `11-29` 前旧版 M3 过程镜像
- **真实物理可释放空间（`ATTR_CMNEXT_PRIVATESIZE`）**：**`18.56 GiB`（`19,008.0 MiB`）**

| 子项 | 路径范围（`$ZIZHAN_SRC/...`） | `du` 表观 | 真实物理可释放 (`privatesize`) | 为何可安全清理与注意事项 |
| :--- | :--- | ---: | ---: | :--- |
| **B1** | `work/native-day-20261114` (`4,099.1M`), `work/gpu` (`3,694.0M`), `verify/` (`3,107.0M` du / `751.1M` priv), `work/app01-panelpool-128-gpu-tree` (`636.8M`), `work/app01-panelpool-128-ci` (`492.8M`), `work/unattended-20261117-20h` (`434.9M`), `work/app01-20261114` (`368.9M`), `work/power02-unattended-1107` (`265.6M`), `work/statusbar-20261116` (`240.4M`), `UniXNU-zizhan.pre-publish` (`221.5M` du / `53.7M` priv) | `13,561.0 MiB` (`13.24 GiB`) | **`11,037.3 MiB` (`10.78 GiB`)** | 均为 `2026-11-04..11-17` 阶段性特性攻关时的临时源码副本与构建输出，早已合入 `fcabc452` / `c9553c23`；执行前建议保留目录内 `< 1 MiB` 的 `.md`/`.json`/`.log` 文本纪要，仅删其中的编译树与 `.img`/`.macho` 大文件 |
| **B2** | `work/{m3-bisect, m3-fix2, m3-aprime, m3-fix, m3-magic-1..3, m3-magic-ios, m3-direct-1..6, m3-standalone-1125..1128, m3-notz-1, m3-force-android, m3-1121, m3-t0a, m3-t0b, m3-wdt-1, m3-final}` 内的 `.img` / `.fd` / `Build/` 二进制产物（共 21 组） | `8,546.7 MiB` (`8.35 GiB`) | **`7,970.7 MiB` (`7.78 GiB`)** | 均为 `11-21..11-28` 攻关 M3 standalone 过程中的被淘汰迭代包，已被保护锚点 **#5** (`m3-standalone-1129`) 与 **#6** (`m3-hardened-build-1201`) 完全取代；保留各目录下的日志与 `manifest.json` 即可完整追溯实验史 |

#### 第三级（Tier C — 目录整洁度治理，真实释放空间小但消除 `du` 噪音）：已合入干净 Worktree 与中间态 APFS 克隆镜像
- **真实物理可释放空间（`ATTR_CMNEXT_PRIVATESIZE`）**：**`0.34 GiB`（`346.1 MiB`）**；**`du` 表观体积缩减**：**`32.22 GiB`**

| 子项 | 路径范围 | `du` 表观 | 真实物理可释放 (`privatesize`) | 为何可清理及防呆提示 |
| :--- | :--- | ---: | ---: | :--- |
| **C1** | `<orca-workspaces>/UniXNU-zizhan/` 下 **24 个已合入 `main` 且 `ahead=0, dirty=0` 的旧 worktree**：`cam-ife0-research`, `fix-gpu-wifi-ufs-cam`, `gateA-fix-gpu-wifi-ufs-cam`, `gateA-kernel-power`, `gateA-userland-p0`, `gateA-vpu-memmap`, `next-candidate`, `offline-hygiene`, `phase3-research`, `review-gpu-wifi-ufs-cam`, `review-kernel-power`, `review-userland-p0`, `u04-tier1-reclaim`, `u04-tier2-design`, `vpu01-probe-core`, `vpu01-probe2-bridge`, `vpu02-h264-decode`, `vpu03a-hevc-decode`, `vpu03b-vt-design`, `vpu03b1-vpu-service`, `vpu03b2-videotoolbox`, `vpu04-1080p-multisession`, `xnu-isphysmem-fix`, `zizhan-memory-map`；以及 `$ZIZHAN_SRC/{wt-codex-1117, wt-codex-1118, unixnu-f62243e}`（3 个） | `342.9 MiB` (`0.33 GiB`) | **`342.9 MiB` (`0.33 GiB`)** | 经 `git rev-list --left-right --count origin/main...HEAD` 逐一核实 `ahead == 0` 且 `git status --porcelain` 为空。**注意**：Orca worktree 建议由主人在 Orca 侧归档关闭，或确认无关联会话后再执行 `git worktree remove` |
| **C2** | `$ZIZHAN_SRC/work/userland-22H374/trial/` 下的 5 个过渡态 VPU 试验克隆镜像：`vpu01-v29-64g`, `vpu03b1-v30-64g`, `vpu03b1-v31-64g`, `vpu03b1-v32-64g`, `vpu03b2-v33-64g`（保留 `vpu04-v35-64g`、`vpu03b2-v34-64g`、`next-cand-v28-64g`、`sens-hal-v27-64g`、`sens-hal-v26-64g`） | `32,640.0 MiB` (`31.88 GiB`) | **`3.2 MiB`** | **特别提示主人**：这 5 个 `.cdr` 与现役 `v35-64g` 共享 99.99% 的 APFS 克隆物理块，删掉它们只能释放 **`3.2 MiB`** 真实磁盘空间，仅用于减少 `du` 统计干扰，不急于删除 |

---

### 3.4 供主人拍板后执行的带强校验分级清理命令模板（本轮未执行）

> **执行前提**：当前可用空间高达 **`427 GiB`**，完全不阻塞任何并行编译或镜像打包。若主人希望回收空间，推荐**仅执行 Step 0（锚点复核）+ Tier A（释放 `10.42 GiB`）**；每段脚本均内置 SHA-256 锚点预检，任一锚点不符立即 `exit 1` 中止。

#### Step 0：执行任何清理前的强制 9 大红线锚点校验（只读预检，必须先跑通）

```bash
export PATH=$HOME/.local/bin:/opt/homebrew/bin:$PATH
: "${ZIZHAN_SRC:?请先导出 ZIZHAN_SRC}"

check_sha() {
  local f="$1" want="$2" got
  [ -f "$f" ] || { echo "FATAL: missing protected file $f" >&2; return 1; }
  got="$(shasum -a 256 "$f" | awk '{print $1}')"
  [ "$got" = "$want" ] || { echo "FATAL: sha mismatch on $f: got $got != $want" >&2; return 1; }
}

[ "$(git -C "$ZIZHAN_SRC/UniXNU-zizhan" rev-parse HEAD)" = "fcabc4528bc98dd9a8e20d42f6fe8c979878b016" ]
[ -z "$(git -C "$ZIZHAN_SRC/UniXNU-zizhan" status --porcelain)" ]
[ "$(git -C "$ZIZHAN_SRC/uefi-zizhan" rev-parse HEAD)" = "61cad54cff927e06f0019d8562a922c37eb0302c" ]
[ -z "$(git -C "$ZIZHAN_SRC/uefi-zizhan" status --porcelain)" ]

check_sha "$ZIZHAN_SRC/work/m1-firstsound/build-play206/kernel" "34c079dec9834e85c93a3d339d4d5d002b93a057c4b1a4afe6d5aa564186a2c0"
check_sha "$ZIZHAN_SRC/out/video-8/pong-xnu-initial.img" "b586aa1916b2b3bf142efab0252eab1ca77aa09f697ef5bfb879ec761d9c1ae5"
check_sha "$ZIZHAN_SRC/work/m3-standalone-1129/pong-xnu-aprime.img" "ed20335e238d0d4afddfb13bd69c4879b335f3efb1f3251ab688f61e6b5d9a70"
check_sha "$ZIZHAN_SRC/work/m3-hardened-build-1201/SILICIUM_UEFI.fd" "990635a8c03a9de2be579a9079e9487b00fdbf77952b43b23723076867a1057e"
check_sha "$ZIZHAN_SRC/work/m3-hardened-build-1201/pong-xnu-aprime.img" "267edf561859388f6ca8d8e167d18a34a21fabe688c8fc87ff10f75ee9dc257f"
check_sha "$ZIZHAN_SRC/out/next-vpu04-isphysmem-attended-1201/pong-xnu-initial.img" "8754f7f8f3094bf10dc761da73d7f958ffda709b982c2f2aa61405b4be56829b"
check_sha "$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" "754e6bd04ab9f7a24cd26b4b9aa5c974ff6333156c98aa30317d61a2c1f1a7c3"
check_sha "$ZIZHAN_SRC/out/gateb5-combined-1201/pong-xnu-initial.img" "e0baab38dc9dafc8bb8eb6da31f82e66a90fbcf6a5b057f4b2390cc0b6e8354b"
echo "ANCHOR_PREFLIGHT_OK"
```

#### Tier A 执行命令（须主人确认后执行：释放 `10.42 GiB`，保留各目录 `.json`/`.txt` 元数据）

```bash
# 仅在 Step 0 输出 ANCHOR_PREFLIGHT_OK 且主人明确批准 Tier A 后执行：
set -euo pipefail
: "${ZIZHAN_SRC:?}"

TIER_A_OUT=(
  daily-10 daily-1129 m3-ios-1128 m3-ios-1129 main-vpu03-attended-1201
  next-cand-1130 soak-1128 video-5
  vpu01-probe2-1130 vpu01-probe2-r2-1130 vpu01-probe2-r3-1130
  vpu02-h264-1130 vpu02-h264-r2-1130 vpu02-h264-r3-1130 vpu02-h264-r4-1130
  vpu03a-hevc-1130 vpu03b1-service-1130
  vpu03b2-vt-1130 vpu03b2-vt-r3-1130 vpu03b2-vt-r4-1130
  vpu04-1080p-1201 xnu0050-isphysmem-1201
)
for name in "${TIER_A_OUT[@]}"; do
  d="$ZIZHAN_SRC/out/$name"
  [ -d "$d" ] || continue
  rm -rf "$d/stage" "$d/payload-fat.img" "$d/payload.ramdisk" "$d/kernel-ipados18.macho" "$d/pong-xnu-initial.img"
done

TIER_A_BUILD=(
  gateB2-1130-build gateB3-1130-build next-cand-1130-build next-candidate-gateb4-build u04-tier1-1130-build
  vpu01-probe2-1130-build vpu01-probe2-r2-1130-build vpu01-probe2-r3-1130-build
  vpu02-h264-1130-build vpu02-h264-r2-1130-build vpu02-h264-r3-1130-build vpu02-h264-r4-1130-build
  vpu03a-hevc-1130-build vpu03b1-service-1130-build
  vpu03b2-vt-1130-build vpu03b2-vt-r3-1130-build vpu03b2-vt-r4-1130-build
  vpu04-1080p-1201-build xnu0050-isphysmem-1201-build
)
for name in "${TIER_A_BUILD[@]}"; do
  d="$ZIZHAN_SRC/work/$name"
  [ -d "$d" ] && rm -rf "$d"
done
```

#### Tier B 执行命令（须主人确认后执行：额外释放最多 `18.56 GiB`，保留 `.json`/`.log`/`.md` 纪要）

```bash
# 仅在 Step 0 输出 ANCHOR_PREFLIGHT_OK 且主人明确批准 Tier B 后执行：
set -euo pipefail
: "${ZIZHAN_SRC:?}"

# B2: 清理 11-29 之前的旧版 M3 试验大体积镜像（硬锁跳过 m3-standalone-1129 与 m3-hardened-build-1201）
TIER_B_M3=(
  m3-bisect m3-fix2 m3-aprime m3-fix m3-magic-1 m3-magic-2 m3-magic-3 m3-magic-ios
  m3-direct-1 m3-direct-2 m3-direct-3 m3-direct-4 m3-direct-5 m3-direct-6
  m3-standalone-1125 m3-standalone-1126 m3-standalone-1127 m3-standalone-1128
  m3-notz-1 m3-force-android m3-1121 m3-t0a m3-t0b m3-wdt-1 m3-final
)
for name in "${TIER_B_M3[@]}"; do
  d="$ZIZHAN_SRC/work/$name"
  [ -d "$d" ] || continue
  find "$d" -maxdepth 2 \( -name "*.img" -o -name "*.fd" -o -name "*.fv" -o -name "*.macho" \) -delete
  rm -rf "$d/Build" "$d/stage"
done

# B1: 清理 11 月中早期临时试验编译树
rm -rf \
  "$ZIZHAN_SRC/work/native-day-20261114" \
  "$ZIZHAN_SRC/work/gpu" \
  "$ZIZHAN_SRC/verify" \
  "$ZIZHAN_SRC/work/app01-panelpool-128-gpu-tree" \
  "$ZIZHAN_SRC/work/app01-panelpool-128-ci" \
  "$ZIZHAN_SRC/work/unattended-20261117-20h" \
  "$ZIZHAN_SRC/work/app01-20261114" \
  "$ZIZHAN_SRC/work/power02-unattended-1107" \
  "$ZIZHAN_SRC/work/statusbar-20261116" \
  "$ZIZHAN_SRC/UniXNU-zizhan.pre-publish"
```

#### Tier C 执行命令（须主人确认且在 Orca 侧无对应会话占用后执行：释放 `0.34 GiB`，消除 `32.22 GiB` 表观噪音）

```bash
# 仅在主人确认对应 Orca 会话已关闭并批准 Tier C 后执行：
set -euo pipefail
: "${ZIZHAN_SRC:?}"
: "${ORCA_WT_ROOT:?请指定 <orca-workspaces>/UniXNU-zizhan 目录}"

for wt in wt-codex-1117 wt-codex-1118 unixnu-f62243e; do
  [ -d "$ZIZHAN_SRC/$wt" ] && git -C "$ZIZHAN_SRC/UniXNU-zizhan" worktree remove "$ZIZHAN_SRC/$wt"
done

MERGED_ORCA_WTS=(
  cam-ife0-research fix-gpu-wifi-ufs-cam gateA-fix-gpu-wifi-ufs-cam gateA-kernel-power
  gateA-userland-p0 gateA-vpu-memmap next-candidate offline-hygiene phase3-research
  review-gpu-wifi-ufs-cam review-kernel-power review-userland-p0 u04-tier1-reclaim
  u04-tier2-design vpu01-probe-core vpu01-probe2-bridge vpu02-h264-decode
  vpu03a-hevc-decode vpu03b-vt-design vpu03b1-vpu-service vpu03b2-videotoolbox
  vpu04-1080p-multisession xnu-isphysmem-fix zizhan-memory-map
)
for wt in "${MERGED_ORCA_WTS[@]}"; do
  p="$ORCA_WT_ROOT/$wt"
  [ -d "$p" ] || continue
  # 双重硬护栏：绝不移除有未提交改动或领先 origin/main 的 worktree
  [ -z "$(git -C "$p" status --porcelain)" ] || continue
  [ "$(git -C "$p" rev-list --count origin/main..HEAD)" = "0" ] || continue
  git -C "$p" worktree remove "$p"
done
```
