# 当前进度与接续入口

更新：2026-12-08 晚（UTC+8）。本页只保留**当前**状态，限一页。11-17 之前的完整台账原文在 [2026-11-17-status-archive.md](2026-11-17-status-archive.md)；规划依据见 [接手梳理与重新规划](../plan/2026-11-17-takeover-replan.md)。管理规则见 [AGENTS.md](../../AGENTS.md#progress-management)，本机操作细节在仓库外 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`。

## 推进规则（11-17 起）

- 一条主线 + 最多一条纯主机支线。主线按**用户能感知的功能**验收，“限定 PASS”只算过程证据。
- 里程碑最长 1 周，结束时做一次 ≤30 分钟的集中用户验收；需要人在场的步骤提前约时间。
- 同一问题连续 6 次设备轮或 1 天没有用户可见进展 → 停下复盘，换假设或挂起，并写在本页。
- 每天收尾在 Mac 上按主题本地提交；里程碑结束后推送。本页每次更新都要保持一页。

## 基线

| 项目 | 状态 |
| --- | --- |
| 源码 | **`main` 已晋升 `c52aa60`**（PR #4：Gate B 6.0 + Default-ON VPU-05/U-04 Tier 1）。当前日用修复分支 **`wip/2026-12-06-fix-cb-cm-wifi`** 已完成 12-07/12-08 全套在场反馈修复与晚间 1–5 号无人值守专项（4/4 主机套件 + 双核 CI `becccba4…` / GPU `a2569a90…` 全绿）：**Wi-Fi 抗信标 `120 ms / 2 ms` 活跃突发**（`17.62–21.14 Mbps`，DHCP `2.45–2.84 s direct`）、**禁用 Detached Video Overlay**（`detached_overlay_swaps=0, sw_bands=0`）、**底扬 `0x42` 会中热切 + TDM slot 1 1 kHz 波形实证**、**原版 `Camera.app` UIKit 取景器**、**18 款常见 App 冒烟矩阵 + 第三方 IPA 预检**（`18/18` 存活、`0` 崩溃）、**`MobileSafari` 6 轮冷启压测（`6/6` 0 崩溃）**、**`pong_vrr=1` 60↔120 Hz 6 次实机动态切换（`res=0 skips=0 zc_timeouts=0`）**、**`DAILY-02`（`3314/4500 mAh`、`zizhan_chg_ma=1500 -> 1450 mA` 软限流、`ZIZHAN_THERMAL invalid=0`）**、**`VPU-ENC-A`（`zizhan_vpu_probe=5` H.264 硬编+硬解环回，`HOST_VERIFIED` 待真机首跑）**与 **`IOSurfaceSharedEvent` Darwin 24 核心状态机（`HOST_VERIFIED`）**。回退开关均保留。 |
| 启动与密封锚点 | Mac 后部 USB-A `fastboot boot` 临时启动（电源键 3 s 回 fastboot）；六大密封锚点原封未动。最新离线备齐镜像（均 `args<=981 B`）：静音全量 **`out/appsmoke-vrr-d2-ife0-v4`**（`2ffab05b…`）、静音硬编环回 **`out/vpu-enc-probe5-v4`**（`66f76acc…`）、**新版在场验收 `out/next-fix-1208-attended/pong-xnu-initial.img`**（`71857553…`，GPU 核 `a2569a90…`，含实机已验 `pong_vrr=1`，仅离线打包、未引导，严禁无人值守启动）；`m3-hardened-build-1201`（`direct=0`）保留。 |
| 手机安装 | 机内 `/data/hackios/root-64g.img`（`pong_shngroot_4k=87919104` 不变）的 OS 窗口为 **`fix-video-cam-spk-v46-64g`**（OS `25213a0cf98e…`、`libpong-ui18.dylib` `aaec70b6463a…`，整盘回读 `PASS`）；`ZizhanCompatSuite` v2.2 仍在 Data 卷；回退 `os-trial-edit.py --reinstall soak-auto-v44-64g`。`19.4 GiB` `/data/hackios/root.img` 与 10-28 全分区备份 `100%` 保留。 |
| 默认能用（本分支已零附加参数真机验证） | **`9,983.94 MiB`（5 banks `U-04 Tier 1`）受管内存**、**`VPU-05` 1080p H.264/HEVC `VideoToolbox` 零拷贝硬解**、**`SpringBoard` `6 s` 冷启动**、内屏 120 Hz + 四向 GPU 零拷贝（BO 池 `1024 MiB` 零降级）、**外屏合盖/电源键/桌面交互（12-07 用户已签收）**、`<1 W` 熄屏深睡 + **熄屏唤醒 `PMRD` 安全取消竞态保护**、**Wi-Fi DHCP `2.45–2.84 s direct` + `18.39 Mbps` 活跃突发吞吐**（`ASPM L1`）、`3 Mbps` 蓝牙 IBS 退避、ADSP IPCC + SLPI WC FastRPC / 40 Hz 7 传感器、**原版 `Camera.app` UIKit 取景器**、双开关电池页与扩展温控仲裁。 |
| 12-06 至 12-08 实机验真与当前停点 | 1. **12-06 全静音闭环 `unattended-full-soak-v2..v8-1206`**：`v7` 20/20 全过 0 崩溃，`v4/v5/v6` `GO FOR ATTENDED` → [12-06 记录](2026-12-06-fix-cb-cm-wifi.md)；<br>2. **12-08 静音全链路闭环（`echo42-dry-v3/v4` + `closedloop-v1/v2`，0 红线、0 崩溃）**：`echo42-dry-v4` `GO FOR ATTENDED` 且硬件实证底扬 `0x42` TDM slot 1 收到完整 1 kHz 波形（`loud=47010, maxabs=653, toggles0=1019`）；`closedloop-v2` 实证 Wi-Fi **`18.39 Mbps`** / DHCP `2845 ms direct`、Safari 1080p 全彩+弹幕零花屏（`sw_bands=0, detached_overlay_swaps=0`）、底扬会中热切 `2/2`、原版 `Camera.app` 截屏 0 崩溃与白天三摄自然色彩（唯一未过子项系桌面定位弹窗遮挡 Safari 暂停 `t=0.0`，脚本已补自动取消；`v3` 复跑在 11:14 遇 `NO_FASTBOOT` 即停手，ABL 约 20 分钟自动回安卓） → [12-07/12-08 记录](2026-12-07-fix-video-spk-cam-stockcam.md)。 |
| 保持 `PENDING_ATTENDED`（外屏已签收，仅余 3 项 + M3） | B 站/Safari 实播无花屏与有声（`M1`）、底扬 `0x42` 听筒↔双扬主观实声（`M1`）、白天原版 `Camera.app` + 三摄主观画质（`CAM-04`）、`m3-hardened-build-1201`（`direct=0`）两步零写入 RAM 预演 → [待人工清单](HUMAN_CHECKLIST.md)。 |
| 不能用 | 未脱壳加密 IPA（`cryptid=1`）、蜂窝数据（MPSS 锁定离线）、天气预报与 FairPlay DRM 流媒体；`>1920x1088@60` 或 10-bit 视频自动回退软解；`IMX766` 主摄 `IFE_0 WM24` 仍受 `wm24_addr=0` 制约回退 `OV13B10`；VPU 硬编（`VPU-ENC`）留待 Phase 5。 |

## 当前里程碑

| ID | 里程碑 | 状态 | 验收 | 下一动作 |
| --- | --- | --- | --- | --- |
| M0 | Gate B 6.0 总收敛 & 默认转正 | `DEVICE_VERIFIED` | 六分支已合入 `main`（`2d7be2d0`）；`Default-ON` 与日用修补包 A/B 已在 `daily-polish-1203` 同核真机验证；本页一页 | 待协调方决定把 `wip/2026-12-03-daily-polish-candidate` 合入 `main`。 |
| M1 | 能出声 + 麦克风 + 听筒/触感 | `PENDING_ATTENDED` | 双扬外放响亮、主麦录音清晰、VoiceChat 切顶部听筒、线性马达清脆、Safari 视频有声 | 静音通路与新 HAL 加载已验，待用户在场运行 `out/next-daily-polish-attended-1203` 主观听音与触感签收。 |
| M2 | 外屏 + 深睡 `<1 W` + 64G 应用与硬解生态 | `DEVICE_VERIFIED`（主观项 `PENDING_ATTENDED`） | 默认 `9,983.94 MiB`、`6 s` 冷启动、深睡 `219.6 s`、`VPU-05` Stages 1..11、GPU BO 池 `1024 MiB` 零降级 | 待用户在场主观核验外屏合盖与布局、三摄成像与真实播放器 1080p 硬解画面。 |
| M3 | 离开电脑启动 | `HOST_VERIFIED` / `PENDING_ATTENDED` | 不接电脑开机：默认进安卓，菜单可选 `"iPadOS 18 (zizhan)"`；回退保留 | 待用户在场用 `m3-hardened-build-1201`（`direct=0`）执行两步零写入 RAM 预演。 |

## 专项与挂起边界（详见对应记录）

| ID | 当前状态与停点 | 记录 |
| --- | --- | --- |
| PERF-01/02 & DAILY-02 | `PERF-02A/02B`（含 opt-in **`pong_vrr=1` 实机 6 次 120↔60 Hz 零错误切换**）与 **`DAILY-02`**（`3314/4500 mAh`、`zizhan_chg_ma=1500 -> 1450 mA`、`ZIZHAN_THERMAL invalid=0`、`MobileSlideShow` 钩子）均已在 `appsmoke-vrr-d2-ife0-v2` 同核 **`DEVICE_VERIFIED`** | [12-08 专项记录](2026-12-08-appsmoke-vrr-daily02-vpuenc.md)、[12-02 PERF 审计](../research/2026-12-02-perf01-audit-plan.md) |
| U-04 内存与 XNU 0050 | `zizhan-tier1`（`9983.94 MiB`，5 banks，0 附加 cmdline 字节）已在 `defaulton-vpu05-tier1-1202` 零参数默认开启 `DEVICE_VERIFIED`；保留 `--memory-profile baseline`（100% 逐字节原 `9728 MiB` ADT）与运行时 `zizhan_mem_tier=0` 回退；Tier 2（`zizhan_mem_tier=2`，`10,207.94 MiB`）保持严格 opt-in | [12-01 Tier 2 调研](../research/2026-12-01-u04-tier2-reclaim.md) |
| VPU-05 硬解 & VPU-ENC 硬编 | `VPU-05` Stages 1..11 零参数默认开启 `DEVICE_VERIFIED`；Phase 5 **`VPU-ENC-A`（`zizhan_vpu_probe=5` H.264 编解环回，默认关闭）**已完成主机测试与真机首跑（`vpu-enc-probe5-v2` `7d45c122…` 过 DMA/SMMU `bank=71` 后触发复位，维持 `HOST_VERIFIED` 待二分定位）；`IOSurfaceSharedEvent` 核心状态机 `HOST_VERIFIED` | [12-08 专项记录](2026-12-08-appsmoke-vrr-daily02-vpuenc.md)、[12-02 VPU-ENC 设计](../research/2026-12-02-vpu-enc-design.md) |
| 日用修补包 B（F-05/F-07/F-02） | `HOST_VERIFIED`：软 ISP 校色/清晰度（`d2b2b62`）与 IMX766 CSID 分层诊断+有界 VC 重试（保留 OV13B10 回退）；外屏 1:1 布局表与 blit 视口裁剪（主屏 Dock/小组件完整显示需修补包 A 的 `ui_compat18.c` 收窄 SpringBoard）；Wi-Fi 关联通知改为身份/RSN 先、`LINK_ON` 后，并新增 DHCP 上线时间线日志。待在场轮次看 `IMX766 DIAG class=` 与 `wifi-net: dhcp link#` | [12-02 修补包 B](2026-12-02-fix-cam-outer-wifi.md) |
| Gate A 修复（日用收敛候选） | Gate A Round 2 `APPROVE`（0 P0 / 0 P1）；内核侧（GPU 池、Wi-Fi 通知顺序与 DHCP 时间线）与用户态加载已在 `daily-polish-1203` `DEVICE_VERIFIED`；需要人操作的 F-02/F-03b/F-05/F-06 仍为 `PENDING_ATTENDED` | [12-03 Gate A 修复](2026-12-03-gate-a-fixes.md)、[12-03 终验](2026-12-03-daily-polish-1203.md) |
| INFRA-APP & 在场清单 | 4 套零依赖主机工具（`klog-doctor` / `crash-triage` / `telemetry-snap` / `ipa-compat`）已接入 `check-daily-use-host.py`；外屏/三摄/音频/M3 待在场验收 | [12-02 INFRA-APP 设计](../research/2026-12-02-infra-app-design.md)、[待人工清单](HUMAN_CHECKLIST.md) |

## 近期分日记录索引

- **2026-12-08 晚（18 款 App 冒烟矩阵 + `pong_vrr=1` / `DAILY-02` 实机验真 + `IMX766 IFE_0` 深度取证 + `VPU-ENC-A` & `IOSurfaceSharedEvent`）**：两轮全静音实机（`appsmoke-1208-v1`、`appsmoke-vrr-d2-ife0-v2`）验证 18/18 App 存活 0 崩溃、Safari 6/6 冷启 0 崩溃、`pong_vrr=1` 6 次 120↔60 Hz 切换 `res=0/skips=0/zc_timeouts=0`、`DAILY-02`（`3314/4500 mAh`、`zizhan_chg_ma=1500 -> 1450 mA`、`ZIZHAN_THERMAL invalid=0`）；补齐 `VPU-ENC-A`（`zizhan_vpu_probe=5`）与 `IOSurfaceSharedEvent` 核心状态机并双核（CI `becccba4…` / GPU `a2569a90…`）+ 4/4 主机套件全绿；离线备齐 `out/next-fix-1208-attended`（`71857553…`） → [12-08 晚专项记录](2026-12-08-appsmoke-vrr-daily02-vpuenc.md)。
- **2026-12-07 至 12-08 上午（在场反馈 3 项专项修复 + 原版 `Camera.app` UIKit 接管 + 100% 静音全链路实机闭环）**：外屏已签收；实机闭环验证 Wi-Fi 4 MiB 吞吐 `1.60 -> 18.39 Mbps`（DHCP `2451–2845 ms direct`）、Safari 1080p 全彩+弹幕零花屏（`sw_bands=0, detached_overlay_swaps=0`）、底扬 `0x42` TDM slot 1 1 kHz 波形铁证（`47,010` 响样本 / `maxabs=653` / `1019` 过零）+ 会中热切 `2/2`、原版 `Camera.app` 0 崩溃全屏取景与白天三摄自然色彩，0 红线 0 崩溃；离线备齐 `next-fix-1207-attended` → [12-07/12-08 记录](2026-12-07-fix-video-spk-cam-stockcam.md)。
- **2026-12-06 晚（锁屏唤醒竞态 + `locationd`/`AegirPoster` 收口 `fix-sleep-race-v4-1206` `GO FOR ATTENDED`）**：合入 P0/P1 门禁分支 `wip/2026-12-06-infra-preflight-gate`（`1427330`），修复二轮在场冻死根因（`0053-zizhan-sleep-cancel-race.patch` + `ZizhanSleep` 在 `IOPMrootDomain` `askChangeDownDone()` 进入 `SLEEP_STATE` 前按亮屏/电源键信号安全取消睡眠）、`locationd` 静态 `CLOrientationNotifier::sendConfiguration()` 空指针 `SIGSEGV` 与 `AegirPoster` XR 格式降级；`fix-sleep-race-v41-64g` 增量刷机回读通过，全静音真机竞态自测 + 统一门禁 **`GO FOR ATTENDED`**（`0/12` 红线、`0` 崩溃、`locationd` `0` 崩溃、2 轮 `<1 W` 深睡恢复 `PASS`），离线备好 `out/next-fix-sleep-race-attended-1206` → [12-06 记录](2026-12-06-fix-cb-cm-wifi.md)。
- **2026-12-03 凌晨（日用收敛候选终验 `daily-polish-1203` `PASS`）**：`430385d3` 双配置编译；`os-trial-edit.py` 把修补包用户态增量刷进 64G 根卷（`daily-polish-v37-64g`，`ce4bd28056d7…`）；全静音零附加参数真机实测 GPU 池 `1024 MiB` 零降级、`SpringBoard 6 s`、Stages 1..11 `PASS`、深睡 `219,634 ms`、`8/8` 红线 = `0`；离线备好 `out/next-daily-polish-attended-1203`（`1b85d3401b9f…`，未引导） → [12-03 记录](2026-12-03-daily-polish-1203.md)。
- **2026-12-03 凌晨（Gate A 修复，分支 `wip/2026-12-03-daily-polish-candidate`，`HOST_VERIFIED`）**：修补包 A/B 合入后，按 Gate A 复核完成 2 项 P1、5 项 P2 修复，并补上 `wifi-notifications.c` 中漏改的旧签名调用。F-06 的实际行为现在是：VoiceChat 改用 Default 会话；只有本进程进入或离开 VoiceChat 时才布防或撤防听筒，其他 App 设置 Default 不影响别人的听筒；setter 失败时撤回。`zizhan_voicechat_native=1` 时只保留修补包 A 之前的 `setMode:` / Override 两个钩子 → [12-03 Gate A 修复](2026-12-03-gate-a-fixes.md)。
- **2026-12-02 深夜（日用修补包 A，分支 `wip/2026-12-02-fix-gpu-pool-safari-audio`，`HOST_VERIFIED` / 待在场）**：在 `9fa837c` 的 GPU 窗口、BO 池 1024 MiB 和 Jetsam 修复（F-01 / F-03a）之上，接入之前没进 CI 的两个测试并补齐 `porting.toml`。F-03b：WebKit 有声视频使用 LongFormAudio 路由共享，在本移植上拿不到可启动的路由，改为 Default；钩子只装在 `com.apple.WebKit.GPU`，可用 `zizhan_longform_route=1` 回退。F-06：VoiceChat 改用 Default 会话，并先由内核布防听筒；兼容套件显式激活会话并记录每一步状态，可用 `zizhan_voicechat_native=1` 回退。HAL 增加客户端和被拒属性的诊断日志 → [12-02 修补包 A](2026-12-02-daily-fix-pack-a.md)。
- **2026-12-02 晚间（`Default-ON` `VPU-05` + `U-04 Tier 1` 零附加参数真机实测 `defaulton-vpu05-tier1-1202` `PASS`）**：不设 `ZIZHAN_MEM_PROFILE`、不传 `zizhan_vpu_*`（`chosen-bootargs` 缩短 `37 B`），实测默认 `5 banks / 9,983.94 MiB`、`SpringBoard 6 s`、`VPU-05` Stages 1..11 `zc_frames=169`、深睡 `221,606 ms`、`8/8` 红线 = `0`，离线备好 `out/next-defaulton-attended-1202` → [12-02 VPU-05](../research/2026-12-02-vpu05-bframe-dynres-design.md)、[12-01 Tier 2](../research/2026-12-01-u04-tier2-reclaim.md)。
- **2026-12-02 下午（`main` 晋升 `2d7be2d0`：Gate B 6.0 `gateb6-combined-1202` 五合一终验 `PASS`）**：合拢 Phase 4 六分支并完成同槽 HFI 热重配与 `ZizhanSleep` 空闲计时修复，`SpringBoard 6 s`、`VPU-05` Stages 1..11 `zc_frames=171`、深睡 `227,638 ms` → [12-02 PERF](../research/2026-12-02-perf01-audit-plan.md)。
- **2026-11-28 至 12-01 晚间**：Gate B 5.0（`c9553c23`：`XNU 0050 + VPU-04`）、`VPU-01..03b`、`OUTER-04`/`05` & `CAM-04` & `DBG-01`、`<1 W` 深睡、`64 GiB` 根卷 → [11-30 VPU-03b](../research/2026-11-30-vpu03-videotoolbox-bridge.md)、[11-29 VPU-01](../research/2026-11-29-upstream-delta-and-vpu01.md)。
