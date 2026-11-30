# 当前进度与接续入口

更新：2026-11-30 上午（UTC+8）。本页只保留**当前**状态，限一页。11-17 之前的完整台账原文在 [2026-11-17-status-archive.md](2026-11-17-status-archive.md)；规划依据见 [接手梳理与重新规划](../plan/2026-11-17-takeover-replan.md)。管理规则见 [AGENTS.md](../../AGENTS.md#progress-management)，本机操作细节在仓库外 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`。

## 推进规则（11-17 起）

- 一条主线 + 最多一条纯主机支线。主线按**用户能感知的功能**验收，“限定 PASS”只算过程证据。
- 里程碑最长 1 周，结束时做一次 ≤30 分钟的集中用户验收；需要人在场的步骤提前约时间。
- 同一问题连续 6 次设备轮或 1 天没有用户可见进展 → 停下复盘，换假设或挂起，并写在本页。
- 每天收尾在 Mac 上按主题本地提交；里程碑结束后推送。本页每次更新都要保持一页。

## 基线

| 项目 | 状态 |
| --- | --- |
| 源码 | **`main`（`a05159d`）保持已验证日常默认配置**；`wip/2026-11-29-next-candidate` 完成 **Gate B 终版 3.0 累计 11 条分支大满贯收敛**（内核/用户态对抗审查加固、P0 上游补丁 `U-01`/`U-02`/`U-05`、`U-04` Tier 1 显式内存回收、`VPU-01` Iris2 硬件握手桥接与 `VPU-02` 首帧 H.264 硬件解码闭环），默认 `configs/pong-memory-sm8475.json`（`9728 MiB`）、默认 `DarwinBoot24.efi` 与 `ZizhanVpuProbe.h` 默认 `0`/`1`/`2` 均零变动。 |
| 启动与密封锚点 | Mac 后部 USB-A `fastboot boot` 临时启动（自动返回、电源键 3 s 回 fastboot）；密封锚点 `build-play206/kernel`（`34c079dec983…`）、`out/video-8/pong-xnu-initial.img`（`b586aa1916b2…`）、`m3-standalone-1129/pong-xnu-aprime.img`（`ed20335e238d…`）原封未动。 |
| 手机安装 | 机内 `/data/hackios/root-64g.img` 依次经整盘 SHA-256 回读校验更新为 `sens-hal-v27-64g`（`ab0e2b0b6437…`）→ `next-cand-v28-64g`（`836141a61320…`，UI `72a6f216a7a0…`）→ **`vpu01-v29-64g`**（`996b229a25ec…`，本机暂存 `/pong/firmware/vpu20_4v.mbn` 绝不入 Git）；`19.4 GiB` 回退卷 `/data/hackios/root.img`（`sens-hal-v22`）与 10-28 全分区备份 `100%` 原样保留。 |
| 默认能用（`main` 已实机验证） | 内屏 120 Hz + 四向 GPU 零拷贝、`<1 W` 熄屏深睡（`-219 mA / 952 mW`）、`48 GiB` Data + 主屏第 1 页三枚预置应用（`IPA 安装器` v2 / `扫码相机验证` / `兼容套件验证` 9 按钮台）、Wi-Fi、`3 Mbps` 蓝牙、SLPI 7 传感器 + 自动调光、双开关电池页、北京时间、温控。 |
| 11-30 无人值守实机验真（`DEVICE_VERIFIED`） | 1. **`video-8`**（`fcabc452` + `sens-hal-v27-64g`，`video-8.klog.txt` `9272d2feece7…`）：10m 连续运行完成 `22,955` 笔 IB fence、BT `rx=50,309 tx=11,113 wakes=68 fail=0`、PRM 42 会话 `PASS`，`0` panic；<br>2. **`f04277c3` 收敛内核 + `v28` 用户态**：`next-cand-1130`（`ba305b6d3f01…`）、`next-cand-sleep-1130`（`8f4f7eb44c4b…`，纯电池深睡 **`234,640 ms`**）、`next-cand-v28-1130`（`410c03077948…`，见证 `U-05` 键盘 `AFPreferences` 修复 + `avcap18` 3 处 UAF 修复 + 深睡 **`229,853 ms`**），`0` panic / `0` VMFAULT；<br>3. **`U-04` Tier 1 内存回收**（`0e6689fa`，`u04-tier1-1130.klog.txt` `58fd89e9f0c3…`）：显式 opt-in `9728 MiB -> 9983.9375 MiB`（`10,468,917,248 B`，扣除 64 KiB M3 保护窗净增 **`+255.9375 MiB`**），`0` VMFAULT，深睡 **`230,880 ms`**；<br>4. **`VPU-01` Iris2 硬件握手**（`55b27776`，`vpu01-probe2-r3-1130.klog.txt` `2023ce4bcd20…`）：`zizhan_vpu_probe=2` Step 0..10 全链路 `PASS`，真实 `fw_ver="14:video-firmware.2.4-e54eca1aab44fc7d566690b7a743d0df968cbf93 PROD :pwlabld78"`，`smmu_bank=71 smmu_slot=110`，`pas_off_x0=0`，`teardown_rc=0`，`quarantine=0`，深睡 **`231,377 ms`** 零回退；<br>5. **`VPU-02` Iris2 首帧 H.264 硬件解码**（`682904be`，`logs/vpu02-h264-r4-1130.txt` `e3bc56ee7869…`）：`zizhan_vpu_probe=3` 双 SID（`0x2180+0x2187`，`bank=71 slots=110,109`）单帧 `128x128` H.264 IDR 硬解 Linear NV12 `PASS`（`codec=h264 w=128 h=128 filled=24576`，`y_avg=82 u_avg=104 v_avg=152 y_med=82 u_med=104 v_med=152` 零误差命中 `0x52/0x68/0x98`），`ipsc=1 closed=1 pas_x0=0 td_rc=0 fsr=0x400 quarantine=0`，`0` panic / `0` SError / `0` VMFAULT，深睡 **`232,128 ms`** 零回退。 |
| 保持 `HOST_VERIFIED` / `PENDING_ATTENDED`（待在场人工验证） | **外屏合盖手感**（`OUTER-04`/`05` 合盖进时钟、竖屏锁、外屏电源键亮灭屏）、**三摄主观成像**（`CAM-04` 方向/噪点/色彩主观画面）、**外放/听筒音质与马达手感**（`M1` 有声主观签收）、**M3 加固版重编 `.fd` 与独立双启动预演**均未经人工在场检验，严格维持 `HOST_VERIFIED` / `PENDING_ATTENDED`。 |
| 不能用 | 未脱壳加密 IPA（`cryptid=1`）、原厂系统 `Camera.app`（`FigCapture` 私有层未桩）、蜂窝数据（MPSS 锁定离线）、天气预报（卡 FairPlay）、用户态 `VideoToolbox` 多帧/HEVC 视频流硬解播放（`VPU-02` 当前仅在显式 `zizhan_vpu_probe=3` 下完成单帧 `128x128` H.264 IDR 硬解与会话下电闭环）。 |

## 当前里程碑

| ID | 里程碑 | 状态 | 验收 | 下一动作 |
| --- | --- | --- | --- | --- |
| M0 | 收口与默认化 | DONE（11-28） | 已真机验证能力合入 `main` 默认配置；CI 全绿；本页一页 | `main`（`a05159d`）保持干净；Gate B 3.0 在 `wip/2026-11-29-next-candidate` 完成 11 条分支收敛。 |
| M1 | 能出声 + 麦克风 + 听筒/触感 | `PENDING_ATTENDED` | 双扬外放响亮、主麦录音清晰、VoiceChat 切顶部听筒、线性马达清脆 | 静音数据通路已验，待用户在场运行 `ZIZHAN_USER_PRESENT=yes` 主观听音与触感签收。 |
| M2 | 外屏 + 深睡 `<1 W` + 64G 应用生态 | `DEVICE_VERIFIED`（子项 `PENDING_ATTENDED`） | 深睡、`48 GiB`、`U-05`、`avcap18`、`U-04` Tier 1、`VPU-01` 握手、`VPU-02` 首帧 H.264 硬解已上机验真 | 待用户在场主观核验外屏合盖交互手感与三摄成像视觉后，择机向 `main` 晋升。 |
| M3 | 离开电脑启动 | `HOST_VERIFIED` / `PENDING_ATTENDED` | 不接电脑开机：默认进安卓，菜单可选 `"iPadOS 18 (zizhan)"`；回退保留 | 待重编 M3 加固版 `.fd` 并在用户在场时执行零分区写入 RAM 预演。 |

## 专项与挂起边界（详见对应记录）

| ID | 当前状态与停点 | 记录 |
| --- | --- | --- |
| U-04 内存扩容 | Tier 1（`[0xa_7000_0000, 0xa_8000_0000)`，`9983.9375 MiB`）显式 opt-in 已 `DEVICE_VERIFIED`；默认保持 `9728 MiB`；`<4 GiB` Tier 2 待 `BOOTSTRAP_TABLE_SIZE` 扩容后再议 | [11-29 审查与 12G 设计](../research/2026-11-29-review-gpu-wifi-ufs-cam-and-12g.md) |
| VPU-01 / VPU-02 视频硬解 | `zizhan_vpu_probe=2` 固件握手与 `zizhan_vpu_probe=3` SM8475 Iris2 首帧 `128x128` H.264 NV12 硬解闭环均已 `DEVICE_VERIFIED`（默认关闭，`0`/`1`/`2` 零变动）；多帧/HEVC 解码与用户态 `VideoToolbox` 桥接属后续独立增量 | [11-29 上游与 VPU-01 设计](../research/2026-11-29-upstream-delta-and-vpu01.md) |
| OUTER-04/05 & CAM-04 & GNSS-01 | 代码与无人值守稳定性已验，但外屏合盖手感、三摄主观画质、窗边/户外搜星定位及蓝牙外设配对均保持 `HOST_VERIFIED` / `PENDING_ATTENDED` | [11-28 主机修复](2026-11-28-outer-cover-and-cam04-host.md)、[待人工清单](HUMAN_CHECKLIST.md) |

## 近期分日记录索引

- **2026-11-30（Gate B 3.0 十一条分支大满贯收敛 + 五项真机静音验真）**：完成 `video-8`、`next-cand-1130`/`sleep`/`v28`、`u04-tier1-1130`（`9983.9375 MiB`）、`vpu01-probe2-r3-1130`（Iris2 PAS 9 握手 `PASS`）与 `vpu02-h264-r4-1130`（Iris2 首帧 `128x128` H.264 NV12 硬解 `y=82/u=104/v=152` 零误差 `PASS`）真机验真并收口 `wip/2026-11-29-next-candidate` → [11-29 审查与 12G](../research/2026-11-29-review-gpu-wifi-ufs-cam-and-12g.md)、[11-29 VPU-01 设计](../research/2026-11-29-upstream-delta-and-vpu01.md)。
- **2026-11-28（`main` 默认化收口 + `wip` 主机修复）**：`main` 合入已验证默认配置；`wip` 完成 `OUTER-04`/`05`、`CAM-04`、`DBG-01` 主机实现与独立审查闭环 → [11-28 主机修复与审查](2026-11-28-outer-cover-and-cam04-host.md)。
- **2026-11-27 及更早**：`<1 W` 深睡（`952 mW`）、`64 GiB` 根卷、`IPA 安装器` v2、三摄/音频/传感器进展 → [11-27 二期战役](2026-11-27-tier2-campaign.md)、[11-27 凌晨 P0](2026-11-27-unattended-sleep-ipa-camera.md)、[11-26 晚间](2026-11-26-evening-unattended.md)。
