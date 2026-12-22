# 2026-12-23 Phase 106：门禁 #12 全绿、130 款应用与多波次收口

- 日期：2026-12-23（UTC+8）
- 代码基线：`origin/main` `128f971c88e7de059a7b4d850a74d2ebc6cebc5f`（含 PR #102–#110）
- 内核基线：双配置 `v71`（GPU `f2b6bc1236cf…` / CI `fa8e86af3cae…`，预链 `751be56bb70a…`）
- 活动根卷：64 GiB 根卷 `fix-unattended-v71-turnip0007-v104-64g`（`pong_shngroot_4k=87919104`，`os_sha256=b6db1a645d46…`）
- 传输与保护：全程经 M4 `boot_b` `esp-boot` 零冷静窗执行；原厂 `boot_a`、`recovery_b` 与回退卷未改动

## 一、核心结论

1. **独立 Carbon 交付门禁 #12（`UAT-67`，`v71` + `v104-64g`）签发 `DELIVERY_GATE_PASS`**。3 波静音实测零进 `ABL Fastboot`、机审 `MACHINE_PASS`（`blocking_failure_count=0`），Carbon 逐帧目视审完 `96/96` 张 R2 PNG 与 `15/15` 张 R1 PNG 全绿。
2. **`UAT-68` 新版 8 核在场候选包已离线封装（`HOST_VERIFIED`）**。产物为 `$ZIZHAN_SRC/out/delivery-20261223-v71-v104-attended/pong-xnu-initial.img`（`8cafe8f5fb29…`），通过防误启 `rc=2` 与目录审计，严禁无人值守引导。
3. **第三方应用兼容总表扩充至 `130` 款（`DEVICE_VERIFIED`）**。`UAT-56` 新增第 21–26 批 30 款开源 4K 应用全部装通，全量达 130/130 装通（100%）、118/130 实机渲染通过（90.8%）。
4. **全部 `UAT-01..68` 共 68 项无人值守任务全量收官（`DEVICE_VERIFIED`）**。含 `UAT-36`（60 分钟 VRR）与 `UAT-51`（120 分钟待机深睡）在内的 41 项纯主机与 27 项静音实机任务均已完成或如实定界。

## 二、Carbon 交付门禁 #12 实机与目视结果（`DEVICE_VERIFIED`）

本次门禁 #12 全程运行在 M4 `boot_b` 零冷静窗通道，3 波均零红线（`0/13`）、零阻断崩溃、100% 物理静音（`dry=1`）：

| 波次 | 覆盖项 | 机器门禁 | Carbon 目视 | 关键实机数据 |
| --- | --- | --- | --- | --- |
| Wave 1 | `OBS-15/16` 旋转与控制中心 | `14/14 PASS` | `15/15` R2 + `15/15` R1 | 原生 `wori=4`、四向 `[4,1,3,2,4]`、首拉第 1 页、`0/13` 红线 |
| Wave 2 | 18 应用、Safari/B 站、外屏深睡 | `PASS` | `39/39` PNG | `18/18` 应用、`已装 130 个`、`StartIO 5/5`、`0/13` 红线 |
| Wave 3 | `IMX766` 主摄 + 全功能 | `PASS` | `42/42` PNG | `IMX766 LOCKED 3/3`、`Photos 129->130`、`0/13` 红线 |

- Wave 1（`gate12-wave1-obs15-16`）：冷启直接进入原生正立 `wori=4`（`locked=0`）。首次下拉控制中心直达第 1 页（`cc_state=2 -> 0`，`white_pct=6.074%`，`blue_pixels=2417`）。方向锁 `0 -> 1 -> 0` 与第 2 页媒体大卡（`diff=6.538`）均正常。`25°` 四向旋转与四向 `20 pt` 下拉全部通过，`SBRendererService` `246/256 MiB` 与 `backboardd` `305/334` of `640 MiB` 均零拒绝。
- Wave 2（`gate12-wave2-delivery-tier1`）：`18/18` 应用全部渲染正常，`ZizhanInstaller v2` 实显 `已装 130 个`。Safari 与原生 B 站音视频连续推进，`StartIO 5/5` 立体声 `max_nonzero=918,468`、`starved=0`、`dry=1`。`Camera -> Photos` 显示 `129 个项目`，2 轮合盖外屏与 `OBS-01` 深睡唤醒（`saved_max=682`）全通。
- Wave 3（`gate12-wave3-delivery-cam`，`zizhan_cam_ife0=1`）：`IMX766 C-PHY LOCKED` 达成 `3/3`（`wm24=0x9f540000`，零回退、零 SMMU fault），快门实拍入库 `Photos`（`129 -> 130 个项目`）。`18/18` 应用与音画回归（`StartIO 5/5`、`max_nonzero=648,855`、`starved=0`）、2 轮合盖与深睡唤醒全通。
- 非阻断说明：桌面平放冷启时，Wave 3 首次 `sb_orient_ready` 采样短暂读到 `ori=1`，随后即刻归正为 `wori=4` 并完成桌面与全量 `18/18` 应用验收，不影响 `DELIVERY_GATE_PASS`。

## 三、`UAT-68`：新版 8 核在场有声候选包离线封装（`HOST_VERIFIED`）

| 字段 | 锁定值 |
| --- | --- |
| 镜像路径 | `$ZIZHAN_SRC/out/delivery-20261223-v71-v104-attended/pong-xnu-initial.img` |
| 大小 / SHA-256 | `102,572,032 B` / `8cafe8f5fb295d04848fb9f34bf821ef47c4798df5be0dc260b1b70148a0ed7d` |
| 预链 `kernel.macho` | `79,536,128 B` / `751be56bb70a6fff3b95f805861bc950145d0d64cfc7dde6298dd2ed90af69b2` |
| 启动参数边界 | `cpus=8`、`zizhan-tier1`、`cmdline=959 B`、显式 `pong_autoreset=0`、`/chosen=163 B` |
| 安全与门禁复核 | 无 `zizhan_debugd=1` 或 `dry=1`；防误启 `--dry-run` 返回 `rc=2`；`unauthorized_attended_packages=[]` |

- 预链 `kernel.macho` 与门禁 #12 静音包 `unattended-v71-tier1-silent` 逐字节一致，零内核重编、零触碰真机。
- `/chosen` 参数与 `v103-attended` 逐字节一致，随包写入 `DELIVERY_MANIFEST.json` 并完成 5 个已签收在场包的目录总审。

## 四、第三方应用兼容总表扩充至 `130` 款（`UAT-56` / `UAT-60`）

- PR #106 将 `UAT-56` 升级为两阶段前台连续侧载，并加入 `:8088` 唤醒与暗色界面判定。
- 第 21–26 批 30 款开源 4K 重签应用一次装通 **30/30**，`60/60` 张首屏与二级页截屏非黑，`27/30` 零自身崩溃。
- PR #108 已同步更新应用总表：累计 **130/130 装通（100%）、118/130 实机渲染通过（90.8%）**；其余 12 款已明确归类（4 款 Flutter/Impeller、5 款越狱/自检、3 款自身进程崩溃）。

## 五、零冷静窗功能波次实测收口（`DEVICE_VERIFIED`）

以下波次全部经 M4 `boot_b` 零冷静窗执行，均零进 `ABL Fastboot`、零内核红线（`0/13`）：

| 波次 | 结果 | 关键实测指标 |
| --- | --- | --- |
| `UAT-32` 控制中心 30 轮 | `PASS` | `30/30` 全通，12 模块 `min_pop=1.0`、`max_anims=0`、`unbalanced_calls=0` |
| `UAT-29` 相册编辑全流程 | `PASS` | 网格滑动回滚、双指缩放、进入编辑（`diff=17.71`）、删改通过，BO `542/1536M` |
| `UAT-26` + `UAT-27` 相机与录像 | `PASS` | 四向 EXIF `ori=8/6/3/1` `4/4`；3 段录像 `180.0 s`、漂移 `[-10,-62,+67] ms` |
| `UAT-37` 外屏 O-2 原生 | `PASS` | `zizhan_outer_native=2` 外屏 `dispext0` 点亮与展开回切 `6/6` 全通 |
| `UAT-38`/`30`/`41`/`42`/`46` | `PASS` | `25/25` 折合唤醒、`vt_bench18` 动态分辨率、`48 kHz` 麦环、Safari 12 页、`Files` |
| `UAT-36` 60 分钟 VRR 长稳 | `PASS` | `3586.22 s`（`Uptime=3437 s`），`12/12` 轮，`to60=4/to120=2`，`skips=0/errors=0`，`8/8` PNG |
| `UAT-51` 120 分钟待机深睡 | `PASS` | `8/8` 个 900s CNTV 窗，纯深睡 `7200.016 s`，均值 `442.0 mW`，切换 `<=0.1982 s`，`8/8 TIMER_RTC` |

- `UAT-51`（`uat51-standby120`，`pong_autoreset=7800`、`zizhan_sleep_wake_s=900`）120 分钟待机深睡明细：`8/8` 个 `900 s` 硬件 CNTV 定时器深睡窗口全部完成（总墙钟 `7569.25 s`、窗口睡眠合计 `7392.23 s`、内核纯深睡 `7200.016 s`）。平均待机功耗 **`442.0 mW`**（门禁 `< 1000.0 mW`，稳态窗 `87.66–153.44 mW`），电量 `100.0% -> 100.0%`、电压 `4475.0 -> 4386.0 mV`、最高电池温度 `31.0 °C`、分钟级时序 `122` 条。8 次睡眠切换最大耗时 `0.1982 s`（`0.0398–0.1982 s`，门禁 `< 0.3 s`，`unfinished=0`、`aborted=0`）。全部 8 次唤醒均来自 `TIMER_RTC:timer:intid=27`（`spurious_total=0`、`masked_total=0`、`cpu_off_fail=0`）。全程 `0/13` 内核红线（`klog` `1,692,578 B`）、`0` 崩溃，零 ABL 软重启 `77.98 s`（`esp-return` `73.57 s`）返回原厂 Android。
- `UAT-36`（`uat36-vrr60`，`pong_vrr=1`）60 分钟长稳明细：墙钟 `3586.22 s`（iPadOS `Uptime=3437 s`），`12/12` 轮全部完成，`to60=4`、`to120=2`、`skips=0`、`res_errors=0`、`quarantines=0`、`errors=0`，`0/13` 内核红线、`crash_count=0`，`8/8` 张截屏经 Carbon 逐帧审阅全绿，全程零进 `ABL Fastboot` 并以 `123.24 s` 安全返程原厂 Android。如实记录：4 个亮度档位 `brightness_applied=false`（脚本未改写实际背光），切频集中在前段与 15% 档位；后续若开启动态刷新率，建议 `<35%` 亮度锁 120 Hz、`>=35%` 开动态 VRR（默认保持 `pong_vrr=0` 不变）。
- `UAT-27` 双轨软件录像明细：连续 3 段累计 `180.0 s`（音频 `170.88 s`、`1857` 帧），单段音画漂移均不超过 `80 ms`，稳态内存斜率 `17.27 MiB/min`，BO 峰值 `779/1536 MiB`。
- `UAT-41` 静音麦克风采集环：采样 `205,056` 帧（`48 kHz`），`overflow=0`，全程保持物理静音无越界。
- `UAT-50` / `UAT-52` / `UAT-59` 实测与诚实边界：
  - `UAT-50` 蓝牙探测 `5/5` BLE 通过，零 H4 失步、零 `bluetoothd` 崩溃（脚本记录 1 张黑屏采样）。
  - `UAT-52` 双 bank TSENS 满载 `peak_gpu=74.6 °C`、`peak_cpu=93.5 °C < 95 °C`，退出即回落（峰值短暂高于脚本 `88 °C` 软阈值）。
  - `UAT-59` 5 款核心应用冷启中位数 `1446–1914 ms`（零阻断崩溃，其中小红书首轮冷启采样偏暗）。
  - `UAT-33/34/35/57` 如实记录 22H374 分屏、画中画、四向软键盘部分通过与 `PPSSPP`/`Delta` 无 JIT 边界。

## 六、收官状态与相关文档

- 无人队列收官：本轮 `UAT-01..68` 共 **68/68** 项无人值守任务已零遗留收官，手机安全停放在原厂 Android，零物理分区改动。
- 人工体验就绪：新版 8 核在场有声候选包 `delivery-20261223-v71-v104-attended` 已通过门禁 #12 与防误启校验，随时可供人工在场体验，保留 `v103` 包作回退。
- 工具链修复（`HOST_VERIFIED`）：PR #110 已在 `scripts/zizhan_boot_guards.py`、`tools/zizhan/mac/zizhan-esp-stage.py`、`tools/zizhan/mac/esp-sync.py`、`tools/zizhan/mac/esp-boot.py` 与 `scripts/build-ipados18-prelinked-boot.py` 补齐 `ZIZHAN_MAX_UNATTENDED_AUTORESET` 透传，默认上限仍锁定 `3600 s`，显式开启硬上限锁定 `8100 s`。
- 相关索引：[单页台账](STATUS.md) · [可用性总表](../DAILY-USE-READINESS-SUMMARY.zh.md) · [应用兼容总表](../APP-COMPAT-MATRIX.zh.md) · [待人工清单](HUMAN_CHECKLIST.md)
