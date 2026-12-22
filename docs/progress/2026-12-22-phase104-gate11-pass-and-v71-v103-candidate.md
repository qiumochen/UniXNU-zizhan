# 2026-12-22 Phase 104（`v71` + `v103`）：Carbon 门禁 #11 全绿、`UAT-24` 锁流验真与 `UAT-68` 候选包就绪

- 日期：2026-12-22（UTC+8）
- 代码基线：`origin/main` `bc56d272dfc7f6d62a3f69a12acd51eaa28e01e6`（PR #91 已合入）
- 内核基线：双配置 `v71`（GPU `f2b6bc1236cf…` / CI `fa8e86af3cae…`），32 槽 GPU 窗口分配
- 机内 OS 窗口：64 GiB 活动根卷 `fix-unattended-v70-gpu-apps-v103-64g`（`pong_shngroot_4k=87919104`，`os_sha256=940620cdb3bb…`，`ui_sha256=29e3ed754cbf…`）
- 用户态组件：22H374 4K 签名重编 `PongAdrenoMetal.bundle`（`704cf855…` + `4a714276…`）与 `IPA 安装器 v2`
- 保护边界：零原始 UFS 分区刷写；`/data/hackios/root.img` 回退卷、`boot_b` 双启动菜单与原厂 `boot_a`/`recovery_b` 保持原样；无人静音回归与在场有声候选包严格隔离

## 一、核心结论

1. **PR #91 合入 `main`（`bc56d27`）**：新增 `tools/zizhan/mac/no-fastboot-self-heal.py` 并联动 `lan-rescue.py`，首次 `NO_FASTBOOT`（`consecutive_no_fastboot_count == 1`）支持单次有界自主自救，`count >= 2` 硬锁待人工拔插。
2. **独立 Carbon 门禁 #11（`UAT-67`）正式通过 `DELIVERY_GATE_PASS`**：三波次 100% 静音实机通过联合机审 `MACHINE_PASS`（`blocking_failure_count=0`），独立 Carbon 完成 `100/100` 张实机 PNG 逐帧 `read_file` 目视审查并全部放行。
3. **`UAT-24` 主摄锁流达成 `DEVICE_VERIFIED`**：波次 3（`zizhan_cam_ife0=1`）实现 `IMX766 C-PHY LOCKED` `3/3`（100% 锁流、零 SMMU fault），快门实拍写入原生 `Photos.app`（`107 -> 108 个项目`）。
4. **`UAT-68` 8 核在场有声候选包离线就绪（`HOST_VERIFIED`）**：零触机封装 `$ZIZHAN_SRC/out/delivery-20261222-v71-v103-attended/pong-xnu-initial.img`（`f8344dfa2ffc…`），防误启硬拒绝（`rc=2`）与目录审计均通过，严禁无人值守引导。

## 二、受试基线与 32 槽 GPU 窗口预算

本次门禁 #11 统一运行在 `v71` 双配置内核与 `fix-unattended-v70-gpu-apps-v103-64g` 活动根卷上，关键 GPU 固定槽位配额如下：

| 槽位 | 进程 | 预算上限 | 门禁 #11 实测峰值与拒绝数 |
| --- | --- | --- | --- |
| `slot 0` | `backboardd` | `640 MiB` | `live_peak=568 / 640 MiB`，`refused=0` |
| `slot 1` | `WebKit.GPU` | `512 MiB` | `live_peak=229 / 512 MiB`，`refused=0` |
| `slot 2` | `SBRendererService` | `256 MiB` | 波次 1 零拒，控制中心 12 模块完整渲染 |
| `slot 3` | `Maps` | `512 MiB` | 留待下一轮 `UAT-23` `v71-tier2` 瓦片底图实测 |
| `slot 4` | `Photos` | `256 MiB` | `live_peak=221 / 256 MiB`，`refused=0` |

## 三、门禁 #11 三波次实机与目视结果（`100/100` PNG 全绿）

| 波次 | 覆盖项 | 机器门禁 | Carbon 目视 | 关键实机数据 |
| --- | --- | --- | --- | --- |
| 波次 1 `wave-b-obs15-16` | `OBS-15/16` 四向旋转与控制中心 | `14/14 PASS` | `15/15` PNG | 原生 `wori=4`、四向 `[4,1,3,2,4]`、SLPI `acc=3`、`0/13` 红线 |
| 波次 2 `wave-a-delivery-gate-r3` | 18 应用、Safari/B 站音画、外屏深睡 | `PASS` | `42/42` PNG | `18/18` 应用、`StartIO 5/5`、BO 峰值 `757/1536 MiB`、`0/13` 红线 |
| 波次 3 `wave-c-v71-cam` | `UAT-24` `IMX766` 相机 + 全功能 | `PASS` | `43/43` PNG | `IMX766 LOCKED 3/3`、`Photos 107->108`、BO `780/1536 MiB`、`0/13` 红线 |

### 1. 波次 1：`wave-b-obs15-16`（`14/14 PASS`，`15/15` PNG 目视通过）

- 冷启动原生姿态：平放冷启直接进入 `wori=4`（`locked=0, active=home=sb=cc=4`），无 90° 误旋。
- 首次控制中心下拉：右上角首拉直达第 1 页主控页（`cc_state=2 -> 0`、`white_pct=6.074%`、`blue_pixels=2410`）。
- 方向锁与媒体大卡：方向锁开关 `0 -> 1 -> 0` 往返正常，第 2 页媒体大卡渲染变化明确（`diff=6.536`）。
- 四向旋转与合盖：`25°` 四向 `[4, 1, 3, 2, 4]` 四窗同步且四向 `20 pt` 状态栏下拉全通；`OUTER-04` 合盖展开通过；SLPI `accuracy=3`（`norm_g=1.0081`）；`0/13` 红线、`0` 崩溃。

### 2. 波次 2：`wave-a-delivery-gate-r3`（`PASS`，`42/42` PNG 目视通过）

- 应用冷启与驻留：`18/18` 应用全部通过，含 `IPA 安装器 v2`（展示 `102 个 IPA, 已装 100 个`）、微信、小红书自动消弹窗、Kumone 与 SenPlayer。
- 音画与硬件解码：Safari 网页 B 站 MV 非静音播放正常（`WebKit` `live_peak=229 / 512 MiB`、`refused=0`）；原生 B 站视频连续推进（`vpu_active_count=36`、`decode_clock_stall=0`）。
- 静音音频路径：`audio_timeline = startio_healthy`，`5/5` 立体声 `StartIO PASS`（`max_nonzero=994137`、`starved=0`、`err_66681=0`），全程 `dry=1` 保持 100% 物理静音。
- 相册、外屏与内存安全：`Camera -> Photos` 显示 `107 个项目`；2 轮合盖外屏 + `OBS-01` 深睡唤醒 `120 Hz`（`saved_max=1925`、`compositor_stall=false`）；`gpu_bo_pool` 峰值 `757/1536 MiB`（`fell_back=0`），`backboardd` `568 / 640 MiB` 与 `Photos` `221 / 256 MiB` 均零拒绝；`0/13` 红线、`ui_core_hits=0`。

### 3. 波次 3：`wave-c-v71-cam`（`zizhan_cam_ife0=1`，`PASS`，`43/43` PNG，同步完成 `UAT-24`）

- `IMX766` 主摄锁流与实拍：`IMX766 C-PHY LOCKED` 达成 `3/3`（100% 锁流，`open_pass_count=3`、`photo_exif_count=2`、`imx766_locked_count=3`），零 SMMU fault，快门实拍稳定入库 `Photos.app`（`107 -> 108 个项目`）。
- 全功能回归：`18/18` 应用、Safari/Bilibili 音画（`vpu_active_count=40`、`max_nonzero=958024`、`starved=0`）、2 轮外屏与深睡唤醒全部通过；`gpu_bo_pool` 峰值 `780/1536 MiB`（`fell_back=0`），`0/13` 红线、`ui_core_hits=0`。

## 四、`UAT-68`：8 核在场有声候选包离线封装（零触机）

| 字段 | 锁定值 |
| --- | --- |
| 镜像路径 | `$ZIZHAN_SRC/out/delivery-20261222-v71-v103-attended/pong-xnu-initial.img` |
| 镜像大小 / SHA-256 | `102,572,032 B` / `f8344dfa2ffcd3eda81da7aed9329dc9ef36022f133b28e26d45d12bc1338eef` |
| 预链 `kernel.macho` | `79,536,128 B` / `751be56bb70a6fff3b95f805861bc950145d0d64cfc7dde6298dd2ed90af69b2`（与门禁 #11 `unattended-v71-tier1-silent` 逐字节一致） |
| 启动参数边界 | `cmdline = 960 B <= 1020 B`（显式 `pong_autoreset=0`）；`/chosen zizhan-boot-args = 163 B`（含 `zizhan_audio_attended=1 zizhan_amp_lvl=1 zizhan_haptics_dry=0 zizhan_user_present=1`，零 `zizhan_debugd=1`） |
| 清单与防误启校验 | 随包生成 `DELIVERY_MANIFEST.json`；`daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run --image ...` 返回 `rc=2` 硬拒绝；`zizhan-delivery-gate-audit.py` 复验 `unauthorized_attended_packages=[]` |

## 五、单次有界自救与 `UAT-12` 实机验证、以及 M4 免冷静窗 `esp-oneshot` 就绪

1. **`UAT-12` 与 `no-fastboot-self-heal.py` 实机验真（`DEVICE_VERIFIED`）**：
   - 第 3 次热切换尝试启动 `UAT-23` 时触发首次 `NO_FASTBOOT`（`count == 1`），脚本零盲重试停机。
   - `no-fastboot-self-heal.py` 被动等待 `843.9 s` 自动回落原厂 Android 后，在真机执行 `UAT-12` `typec-cc-refresh.sh`：实测 SM8475 Type-C CC 由 ADSP `ucsi_glink` 独占（`port_type=unavailable`），`dwc3` UDC 软解绑/重绑成功（`rc=0`）但不拉低物理 CC `Rd`（宿主机连接计数 `delta=0`，结论 `NO_CC_EDGE_OBSERVED_SOFT_ONLY`）。
   - 随后经 Wi-Fi 执行 `recover-usb --force`（`/usb-reset` + 干净 `/reboot`），有线 ADB 恢复在线，单次自救标记生效并进入 42 分钟冷静窗（`SELF_HEAL_ONCE_COOLDOWN_42M`）。
2. **M4 免冷静窗 `esp-oneshot` + `m3-handoff-menu` 候选包离线就绪（`HOST_VERIFIED`，零分区刷写）**：
   - 真机只读检查发现小米原厂 GKI 5.10 的 `/sys/bus/nvmem/devices/spmi_sdam1/nvmem` 暴露 `size=0`，用户态读取返回 0 字节 EOF。
   - `ZizhanSliceChain.c`、`build-m4-slice-shell.py`、`esp-boot.py` 与 `build-m4-esp-aprime.py` 已升级默认 `esp-oneshot` 路径：利用 `esp.img` FAT32 保留扇区 `[4096, 8192)` 写入一次性标记 `ZIZ1SHOT`（含 IEEE CRC32），Stage-1 通过 `UniXNU` `[[block_slice]]` `writable = true` 在跳入 Stage-2 前先清零、刷盘并回读全零确认；标记为空时默认 10 秒倒计时进 `AndroidHandoff.efi` 回原厂 Android（`43/43` 单测通过，待人工在场经 0 秒冷静窗 `fastbootd` 授权刷入 `boot_b` 后即可彻底免除 42 分钟 ABL 冷静窗）。

## 六、后续静音波次计划

1. **`UAT-23`（`v71-tier2` `Maps 512 MiB`）**：在单次自救冷静窗到期后执行唯一一次有界重试，验证 `512 MiB` 槽位下中央瓦片底图渲染与多应用驻留。
2. **`UAT-26..59` 扩展静音波次**：继续按序运行相册编辑、控制中心 30 次压力、音频/Safari、相机四向/音画合成、多任务分屏与折合、60 分钟 VRR 及 120 分钟待机等静音回归。
