# 当前进度与接续入口

更新：2026-12-01 凌晨（UTC+8）。本页只保留**当前**状态，限一页。11-17 之前的完整台账原文在 [2026-11-17-status-archive.md](2026-11-17-status-archive.md)；规划依据见 [接手梳理与重新规划](../plan/2026-11-17-takeover-replan.md)。管理规则见 [AGENTS.md](../../AGENTS.md#progress-management)，本机操作细节在仓库外 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`。

## 推进规则（11-17 起）

- 一条主线 + 最多一条纯主机支线。主线按**用户能感知的功能**验收，“限定 PASS”只算过程证据。
- 里程碑最长 1 周，结束时做一次 ≤30 分钟的集中用户验收；需要人在场的步骤提前约时间。
- 同一问题连续 6 次设备轮或 1 天没有用户可见进展 → 停下复盘，换假设或挂起，并写在本页。
- 每天收尾在 Mac 上按主题本地提交；里程碑结束后推送。本页每次更新都要保持一页。

## 基线

| 项目 | 状态 |
| --- | --- |
| 源码 | **`main`（`a05159d`）保持已验证日常默认配置**；`wip/2026-11-29-next-candidate` 完成 **Gate B 终版 4.0 累计 15 条分支大满贯收敛**（在 Gate B 3.0 11 分支基础上合齐 `VPU-03a` 首帧 HEVC `probe=4`、`VPU-03b` 架构设计、`VPU-03b-1` `ZizhanVpuService` 动态上下电与 `VPU-03b-2` 原生 `VideoToolbox` + `MiniIOSurface` `y_offset=4096` 零拷贝硬解），默认 `configs/pong-memory-sm8475.json`（`9728 MiB`）、默认 `DarwinBoot24.efi` 及 `zizhan_vpu_probe`/`zizhan_vpu_service`/`zizhan_vpu_vt` 默认关闭零开销均零变动。 |
| 启动与密封锚点 | Mac 后部 USB-A `fastboot boot` 临时启动（自动返回、电源键 3 s 回 fastboot）；密封锚点 `build-play206/kernel`（`34c079dec983…`）、`out/video-8/pong-xnu-initial.img`（`b586aa1916b2…`）、`m3-standalone-1129/pong-xnu-aprime.img`（`ed20335e238d…`）原封未动。 |
| 手机安装 | 机内 `/data/hackios/root-64g.img` 依次经整盘 SHA-256 回读校验更新至 `vpu01-v29-64g`（`996b229a25ec…`）→ `vpu03b1-v32-64g`（`2bf94dfa7e45…`）→ **`vpu03b2-v34-64g`**（`aeab1503973c…`，本机暂存 `/pong/firmware/vpu20_4v.mbn` 绝不入 Git）；`19.4 GiB` 回退卷 `/data/hackios/root.img`（`20,822,622,208 B`）与 10-28 全分区备份 `100%` 原样保留。 |
| 默认能用（`main` 已实机验证） | 内屏 120 Hz + 四向 GPU 零拷贝、`<1 W` 熄屏深睡（`-219 mA / 952 mW`）、`48 GiB` Data + 主屏第 1 页三枚预置应用（`IPA 安装器` v2 / `扫码相机验证` / `兼容套件验证` 9 按钮台）、Wi-Fi、`3 Mbps` 蓝牙、SLPI 7 传感器 + 自动调光、双开关电池页、北京时间、温控。 |
| 11-30 至 12-01 无人值守实机验真（`DEVICE_VERIFIED`） | 1. **`video-8` & `f04277c3`/`v28` & `U-04` Tier 1**：`video-8`（`fcabc452`，`9272d2feece7…`，10m `22,955` IB fence、`0` panic）、`next-cand-sleep/v28-1130`（`f04277c3`，纯电池深睡 **`234,640 ms`** + `U-05` 键盘 + `avcap18` 3 处 UAF 修复）、`u04-tier1-1130`（`0e6689fa`，`58fd89e9f0c3…`，显式 opt-in **`9983.9375 MiB`** / 净增 **`+255.9375 MiB`**，深睡 **`230,880 ms`**）；<br>2. **`VPU-01` 握手 & `VPU-02` 首帧 H.264**：`vpu01-probe2-r3-1130`（`55b27776`，`2023ce4bcd20…`，`zizhan_vpu_probe=2` Step 0..10 `PASS`，深睡 **`231,377 ms`**）、`vpu02-h264-r4-1130`（`682904be`，`e3bc56ee7869…`，`zizhan_vpu_probe=3` `128x128` H.264 NV12 `y=82/u=104/v=152` 零误差 `PASS`，深睡 **`232,128 ms`**）；<br>3. **`VPU-03a` 首帧 HEVC 硬解**（`0b077b5d`，`logs/vpu03a-hevc-1130.txt` `59ca2938ac66…`）：`zizhan_vpu_probe=4` 双 SID `0x2180+0x2187`（`bank=71 slots=110,109`）单帧 `128x128` HEVC Main 8-bit 硬解 `PASS`（`filled=24576`，`y_avg=82 u_avg=104 v_avg=152 y_med=82 u_med=104 v_med=152` 零误差），`pas_x0=0 td_rc=0 fsr=0x400 quarantine=0`，深睡 **`232,132 ms`**；<br>4. **`VPU-03b-1` `ZizhanVpuService` 动态上下电多帧硬解**（`295b900e`，`logs/vpu03b1-service-r3-1130.txt` `03bba88532ec…`）：`zizhan_vpu_service=1` + `vpu-bench18` 双轮 `24` 帧（Round 1 `16` 帧 Annex-B + Round 2 `8` 帧 `AVCC` + `DISPLAY_ORDER` + `FLUSH_DRAIN`）零误差 `PASS`（`p50_us=1362 p90_us=1438`），双次 `1500 ms` 空闲自动两阶段下电 `PM_OFF ons=2 offs=2 auto=2 pas_x0=0 q=0`，深睡 **`234,605 ms`**；<br>5. **`VPU-03b-2` 原生 `VideoToolbox` + `MiniIOSurface` 零拷贝硬解**（`f5872f05`，`logs/vpu03b2-vt-r4-1130.txt` `f47834485185…`）：`zizhan_vpu_service=1 zizhan_vpu_vt=1` 经原生 `VTDecompressionSessionDecodeFrame` -> `AppleVideoToolboxParavirtualizationDriver (ver=4)` -> `MiniIOSurface`（`y_offset=4096` 页对齐零拷贝）：H.264 `16` 帧 `zc_delta=16`（`p50_us=2465 p90_us=3031`）+ HEVC `8` 帧 `zc_delta=8`（累计 **`zc_frames=24`**，`y=82/u=104/v=152` 零误差）+ `192B` 步幅回退 `bounce_frames=4` + `1500 ms` `PM_OFF auto=1 pas_x0=0 q=0` + `3840x2160` 4K 软解门控（`hw=0 ons=1`）+ `ZIZHAN_VT_BENCH18: PASS` `exit(0)`，深睡 **`231,393 ms`**（`0` panic/SError/VMFAULT/quarantine）。 |
| 保持 `HOST_VERIFIED` / `PENDING_ATTENDED`（待在场人工验证） | **外屏合盖手感**（`OUTER-04`/`05` 合盖进时钟、竖屏锁、外屏电源键亮灭屏）、**三摄主观成像**（`CAM-04` 方向/噪点/色彩主观画面）、**外放/听筒音质与马达手感**（`M1` 有声主观签收）、**真实播放器 App 硬解画面主观核验**、**M3 加固版重编 `.fd` 与独立双启动预演**均未经人工在场检验，严格维持 `HOST_VERIFIED` / `PENDING_ATTENDED`。 |
| 不能用 | 未脱壳加密 IPA（`cryptid=1`）、原厂系统 `Camera.app`（`FigCapture` 私有层未桩）、蜂窝数据（MPSS 锁定离线）、天气预报与 FairPlay DRM 流媒体（卡 FairPlay）；`>1920x1088@60` 或 10-bit 视频不走 VPU 硬解（自动回退原生软解）。 |

## 当前里程碑

| ID | 里程碑 | 状态 | 验收 | 下一动作 |
| --- | --- | --- | --- | --- |
| M0 | 收口与默认化 | DONE（11-28） | 已真机验证能力合入 `main` 默认配置；CI 全绿；本页一页 | `main`（`a05159d`）保持干净；Gate B 4.0 在 `wip/2026-11-29-next-candidate` 完成 15 条分支大满贯收敛。 |
| M1 | 能出声 + 麦克风 + 听筒/触感 | `PENDING_ATTENDED` | 双扬外放响亮、主麦录音清晰、VoiceChat 切顶部听筒、线性马达清脆 | 静音数据通路已验，待用户在场运行 `ZIZHAN_USER_PRESENT=yes` 主观听音与触感签收。 |
| M2 | 外屏 + 深睡 `<1 W` + 64G 应用与硬解生态 | `DEVICE_VERIFIED`（子项 `PENDING_ATTENDED`） | 深睡、`48 GiB`、`U-05`、`avcap18`、`U-04` Tier 1、`VPU-01..03` 全栈视频硬解已上机验真 | 待用户在场主观核验外屏合盖交互、三摄成像与播放器视频画面后，择机向 `main` 晋升。 |
| M3 | 离开电脑启动 | `HOST_VERIFIED` / `PENDING_ATTENDED` | 不接电脑开机：默认进安卓，菜单可选 `"iPadOS 18 (zizhan)"`；回退保留 | 待重编 M3 加固版 `.fd` 并在用户在场时执行零分区写入 RAM 预演。 |

## 专项与挂起边界（详见对应记录）

| ID | 当前状态与停点 | 记录 |
| --- | --- | --- |
| U-04 内存扩容 | Tier 1（`[0xa_7000_0000, 0xa_8000_0000)`，`9983.9375 MiB`）显式 opt-in 已 `DEVICE_VERIFIED`；默认保持 `9728 MiB`；`<4 GiB` Tier 2 待 `BOOTSTRAP_TABLE_SIZE` 扩容后再议 | [11-29 审查与 12G 设计](../research/2026-11-29-review-gpu-wifi-ufs-cam-and-12g.md) |
| VPU-01..03 视频硬解 | `zizhan_vpu_probe=2/3/4`（握手/H.264/HEVC 单帧）、`zizhan_vpu_service=1`（多帧 + `1500 ms` 自动下电）与 `zizhan_vpu_vt=1`（原生 `VideoToolbox` `ver=4` + `MiniIOSurface` `y_offset=4096` `<=1920x1088@60` H.264/HEVC 零拷贝硬解 + 4K 软解回退）全部 `DEVICE_VERIFIED`（默认关闭零开销）；在场主观播放验真待人工集中验收 | [11-30 VPU-03b VideoToolbox 桥接](../research/2026-11-30-vpu03-videotoolbox-bridge.md)、[11-29 VPU-01 设计](../research/2026-11-29-upstream-delta-and-vpu01.md) |
| OUTER-04/05 & CAM-04 & GNSS-01 | 代码与无人值守稳定性已验，但外屏合盖手感、三摄主观画质、窗边/户外搜星定位及蓝牙外设配对均保持 `HOST_VERIFIED` / `PENDING_ATTENDED` | [11-28 主机修复](2026-11-28-outer-cover-and-cam04-host.md)、[待人工清单](HUMAN_CHECKLIST.md) |

## 近期分日记录索引

- **2026-12-01（Gate B 4.0 十五条分支大满贯收敛 + `VPU-03a`/`03b` 全栈视频硬解真机静音验真）**：完成 `vpu03a-hevc-1130`（HEVC `probe=4` 零误差 `PASS`）、`vpu03b1-service-r3-1130`（`ZizhanVpuService` 24 帧 `p50=1362 us` + 双次 `1500 ms` `PM_OFF` `PASS`）与 `vpu03b2-vt-r4-1130`（原生 `VideoToolbox` + `MiniIOSurface` `zc_frames=24` `p50=2465 us` + `PM_OFF auto=1` + 4K 软解门控 `PASS`）真机验真并合拢双配置内核至 `wip/2026-11-29-next-candidate` → [11-30 VPU-03b 桥接](../research/2026-11-30-vpu03-videotoolbox-bridge.md)。
- **2026-11-30（Gate B 3.0 十一条分支收敛 + 五项真机静音验真）**：完成 `video-8`、`next-cand-1130`/`sleep`/`v28`、`u04-tier1-1130`（`9983.9375 MiB`）、`vpu01-probe2-r3-1130` 与 `vpu02-h264-r4-1130` 真机验真 → [11-29 审查与 12G](../research/2026-11-29-review-gpu-wifi-ufs-cam-and-12g.md)、[11-29 VPU-01 设计](../research/2026-11-29-upstream-delta-and-vpu01.md)。
- **2026-11-28 及更早**：`main` 默认化收口、`OUTER-04`/`05` & `CAM-04` & `DBG-01`、`<1 W` 深睡、`64 GiB` 根卷 → [11-28 主机修复](2026-11-28-outer-cover-and-cam04-host.md)、[11-27 二期战役](2026-11-27-tier2-campaign.md)。
