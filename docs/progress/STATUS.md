# 当前进度与接续入口

更新：2026-12-01 晚间（UTC+8）。本页只保留**当前**状态，限一页。11-17 之前的完整台账原文在 [2026-11-17-status-archive.md](2026-11-17-status-archive.md)；规划依据见 [接手梳理与重新规划](../plan/2026-11-17-takeover-replan.md)。管理规则见 [AGENTS.md](../../AGENTS.md#progress-management)，本机操作细节在仓库外 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`。

## 推进规则（11-17 起）

- 一条主线 + 最多一条纯主机支线。主线按**用户能感知的功能**验收，“限定 PASS”只算过程证据。
- 里程碑最长 1 周，结束时做一次 ≤30 分钟的集中用户验收；需要人在场的步骤提前约时间。
- 同一问题连续 6 次设备轮或 1 天没有用户可见进展 → 停下复盘，换假设或挂起，并写在本页。
- 每天收尾在 Mac 上按主题本地提交；里程碑结束后推送。本页每次更新都要保持一页。

## 基线

| 项目 | 状态 |
| --- | --- |
| 源码 | **`main` 已晋升至 `524c8905`**（Gate B 4.0 十五条分支合入，4/4 GitHub Actions 全绿）；`wip/2026-12-01-next-candidate` 完成 **Gate B 5.0 大满贯收敛与联合全静音真机终验**（合入 `U-04 Tier 2` 真值调研 `d83ebdc1`、XNU `0050` 多段内存修复 `494828cd` 与 `VPU-04` 1080p H.264/HEVC 零拷贝硬解 + 双会话并发 `7b9cdecc`；双配置内核 `539f1b20…`/`1cca04f3…`），默认 `configs/pong-memory-sm8475.json`（`9728 MiB`）、默认 `DarwinBoot24.efi` 及 `zizhan_vpu_probe`/`zizhan_vpu_service`/`zizhan_vpu_vt` 默认关闭零开销均零变动。 |
| 启动与密封锚点 | Mac 后部 USB-A `fastboot boot` 临时启动（自动返回、电源键 3 s 回 fastboot）；密封锚点 `build-play206/kernel`（`34c079dec983…`）、`out/video-8/pong-xnu-initial.img`（`b586aa1916b2…`）、`m3-standalone-1129/pong-xnu-aprime.img`（`ed20335e238d…`）、`uefi-zizhan`（`61cad54`）原封未动；已离线备好新版在场体验镜像 `out/next-vpu04-isphysmem-attended-1201`（`8754f7f8f309…`）及 M3 加固版 `m3-hardened-build-1201/pong-xnu-aprime.img`（`267edf561859…`，`SILICIUM_UEFI.fd` `990635a8c03a…`，`direct=0`）。 |
| 手机安装 | 机内 `/data/hackios/root-64g.img` 保持整盘 SHA-256 回读验真的 **`vpu04-v35-64g`**（`d5594ad1004f…`，含 256 MB Jetsam 三保险与 Stage 1..8 `/pong/vt-bench18` `f1246e36f7c5…`；本机暂存 `/pong/firmware/vpu20_4v.mbn` 绝不入 Git）；`19.4 GiB` 回退卷 `/data/hackios/root.img`（`20,822,622,208 B`）与 10-28 全分区备份 `100%` 原样保留。 |
| 默认能用（`main` 已实机验证） | 内屏 120 Hz + 四向 GPU 零拷贝、`<1 W` 熄屏深睡（`-219 mA / 952 mW`）、`48 GiB` Data + 主屏第 1 页三枚预置应用（`IPA 安装器` v2 / `扫码相机验证` / `兼容套件验证` 9 按钮台）、Wi-Fi、`3 Mbps` 蓝牙、SLPI 7 传感器 + 自动调光、双开关电池页、北京时间、温控。 |
| 11-30 至 12-01 无人值守实机验真（`DEVICE_VERIFIED`） | 1. **Gate B 4.0（已进 `main` `524c8905`）**：`video-8`（10m `22,955` IB fence、`0` panic）、`next-cand-sleep/v28`（深睡 **`234,640 ms`** + `U-05` + `avcap18`）、`u04-tier1-1130`（显式 opt-in **`9983.9375 MiB`**）、`vpu01..vpu03b2-vt-r4-1130`（`128x128` H.264/HEVC 原生 `VideoToolbox` `ver=4` + `MiniIOSurface` `y_offset=4096` `zc_frames=24` `PASS`）；<br>2. **单线 `XNU 0050` & `VPU-04`**：`xnu0050-isphysmem-1201`（`494828cd`，`a268f8892e94…`：GPU `fence wait avg=68/max=6847 us` 创近 11 轮最低、深睡 **`234,621 ms`**）；`vpu04-1080p-1201`（`7b9cdecc`，`c9aee038513c…`：Stage 1..8 `zc_frames=80`、1080p H.264 `36.1 fps`/HEVC `88.1 fps`、深睡 **`231,113 ms`**）；<br>3. **Gate B 5.0 同核联跑终验 `gateb5-combined-1201`**（`3ee6ac32`，`logs/gateb5-combined-1201.txt` `48a3514c45a5…`）：`XNU 0050 + VPU-04` 同核协同消除 `owned[1..3]` 全核 set/way `FlushPoC_Dcache` 风暴，Stage 1..8 `ZIZHAN_VT_BENCH18: PASS`（`zc_frames=80`、`bounce_frames=4`、`0` Jetsam、`exit(0)`）：**1080p H.264 `p50=6834 us` / `p90=11642 us`（`-77.5%`）/ `183.5 fps`（`5.08x`）**、**1080p HEVC `p50=8064 us` / `p90=13223 us`（`-52.3%`）/ `177.4 fps`（`2.01x`）**、双并发 `2x12` 帧 + `1500 ms` `PM_OFF auto=2`，GPU `fence wait avg=81/max=7906 us`（`798` IB fence），深睡 **`233,894 ms`**，`0` 异常，`WAIT_ANDROID: PASS`（`30.1°C`）。 |
| 保持 `HOST_VERIFIED` / `PENDING_ATTENDED`（待在场人工验证） | **外屏合盖手感**（`OUTER-04`/`05`）、**三摄主观成像**（`CAM-04`）、**外放/听筒音质与马达手感**（`M1`）、**真实播放器 App 1080p 硬解画面主观核验**（`VPU-04`）、**`m3-hardened-build-1201` `direct=0` 两步零写入 RAM 预演**均未经人工在场检验，严格维持 `HOST_VERIFIED` / `PENDING_ATTENDED`。 |
| 不能用 | 未脱壳加密 IPA（`cryptid=1`）、原厂系统 `Camera.app`（`FigCapture` 私有层未桩）、蜂窝数据（MPSS 锁定离线）、天气预报与 FairPlay DRM 流媒体（卡 FairPlay）；`>1920x1088@60` 或 10-bit 视频不走 VPU 硬解（自动回退原生软解）。 |

## 当前里程碑

| ID | 里程碑 | 状态 | 验收 | 下一动作 |
| --- | --- | --- | --- | --- |
| M0 | 收口与默认化 | DONE（12-01 更新） | Gate B 4.0 合入 `main`（`524c8905`），4/4 CI 全绿；本页一页 | `wip/2026-12-01-next-candidate` 完成 Gate B 5.0 联合真机终验并等待用户审阅后晋升。 |
| M1 | 能出声 + 麦克风 + 听筒/触感 | `PENDING_ATTENDED` | 双扬外放响亮、主麦录音清晰、VoiceChat 切顶部听筒、线性马达清脆 | 静音数据通路已验，待用户在场运行 `next-vpu04-isphysmem-attended-1201` 主观听音与触感签收。 |
| M2 | 外屏 + 深睡 `<1 W` + 64G 应用与硬解生态 | `DEVICE_VERIFIED`（子项 `PENDING_ATTENDED`） | 深睡、`48 GiB`、`U-04` Tier 1、`XNU 0050`、`VPU-01..04` 同核 1080p 硬解（`183.5/177.4 fps`）已验真 | 待用户在场主观核验外屏合盖交互、三摄成像与 1080p 播放器视频画面。 |
| M3 | 离开电脑启动 | `HOST_VERIFIED` / `PENDING_ATTENDED` | 不接电脑开机：默认进安卓，菜单可选 `"iPadOS 18 (zizhan)"`；回退保留 | 加固版 `.fd`（`990635a8…`）与 `direct=0` 镜像已备好，待用户在场执行两步零写入 RAM 预演。 |

## 专项与挂起边界（详见对应记录）

| ID | 当前状态与停点 | 记录 |
| --- | --- | --- |
| U-04 内存与 XNU 0050 | 默认保持 `9728 MiB`；Tier 1（`9983.9375 MiB`）与 XNU `0050`（单线 + 同核 `gateb5-combined-1201`）已 `DEVICE_VERIFIED`；Tier 2 真值核定连续降 `gPhysBase` 为 **NO-GO**，稀疏 `<4 GiB` 净增 `+284~+369 MiB < +512 MiB` 门槛故维持 **DEFER** | [12-01 Tier 2 真值调研](../research/2026-12-01-u04-tier2-reclaim.md) |
| VPU-01..04 视频硬解 | 原生 `VideoToolbox` `ver=4` + `MiniIOSurface` `y_offset=4096` 同核 `XNU 0050` 实测 `1920x1080` H.264 **`183.5 fps`** / HEVC **`177.4 fps`** 零拷贝硬解、双会话并发（`2x12` 帧）及 `1500 ms` 自动下电已 `DEVICE_VERIFIED`（默认关闭零开销）；在场主观播放待人工验收 | [11-30 VPU-03b VideoToolbox 桥接](../research/2026-11-30-vpu03-videotoolbox-bridge.md) |
| M3 & 外屏/三摄/GNSS | `m3-hardened-build-1201`（`direct=0` + `0x880000000` 256-bit 魔数）离线预检 `PASS`；外屏手感、三摄主观画质与户外搜星保持 `HOST_VERIFIED` / `PENDING_ATTENDED` | [待人工清单](HUMAN_CHECKLIST.md)、[11-28 主机修复](2026-11-28-outer-cover-and-cam04-host.md) |

## 近期分日记录索引

- **2026-12-01 晚间（`main` 晋升 `524c8905` + Gate B 5.0 同核联跑终验 `gateb5-combined-1201` `PASS`）**：`main` 合并 PR #1（`524c8905`）；合拢 `U-04 Tier 2`（`d83ebdc1`）、`XNU 0050`（`494828cd`）与 `VPU-04`（`7b9cdecc`），完成同核真机终验 `gateb5-combined-1201`（Stage 1..8 `zc_frames=80`、1080p H.264 `183.5 fps` / HEVC `177.4 fps`、深睡 `233,894 ms` `PASS`）并交付在场镜像 `next-vpu04-isphysmem-attended-1201` 与 M3 `m3-hardened-build-1201` → [12-01 Tier 2 调研](../research/2026-12-01-u04-tier2-reclaim.md)。
- **2026-11-30 至 12-01 凌晨（Gate B 3.0/4.0 收敛与 `VPU-01..03b` 全栈硬解验真）**：完成 `video-8`、`u04-tier1-1130`、`vpu01..vpu03b2-vt-r4-1130` 实机静音验真 → [11-30 VPU-03b 桥接](../research/2026-11-30-vpu03-videotoolbox-bridge.md)、[11-29 VPU-01 设计](../research/2026-11-29-upstream-delta-and-vpu01.md)。
- **2026-11-28 及更早**：`main` 默认化收口、`OUTER-04`/`05` & `CAM-04` & `DBG-01`、`<1 W` 深睡、`64 GiB` 根卷 → [11-28 主机修复](2026-11-28-outer-cover-and-cam04-host.md)、[11-27 二期战役](2026-11-27-tier2-campaign.md)。
