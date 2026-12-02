# 当前进度与接续入口

更新：2026-12-03 凌晨（UTC+8）。本页只保留**当前**状态，限一页。11-17 之前的完整台账原文在 [2026-11-17-status-archive.md](2026-11-17-status-archive.md)；规划依据见 [接手梳理与重新规划](../plan/2026-11-17-takeover-replan.md)。管理规则见 [AGENTS.md](../../AGENTS.md#progress-management)，本机操作细节在仓库外 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`。

## 推进规则（11-17 起）

- 一条主线 + 最多一条纯主机支线。主线按**用户能感知的功能**验收，“限定 PASS”只算过程证据。
- 里程碑最长 1 周，结束时做一次 ≤30 分钟的集中用户验收；需要人在场的步骤提前约时间。
- 同一问题连续 6 次设备轮或 1 天没有用户可见进展 → 停下复盘，换假设或挂起，并写在本页。
- 每天收尾在 Mac 上按主题本地提交；里程碑结束后推送。本页每次更新都要保持一页。

## 基线

| 项目 | 状态 |
| --- | --- |
| 源码 | **`main` 已晋升 `2d7be2d0`**（Gate B 6.0 合拢 Phase 4 六分支并通过 `gateb6-combined-1202` `DEVICE_VERIFIED` `PASS`）；当前分支 **`wip/2026-12-02-defaulton-vpu05-tier1`**（内核源码 `b35a9ae4`）将 **`VPU-05` 硬解（`zizhan_vpu_service=1`、`zizhan_vpu_vt=1`，保留 `=0` 回退及 `zizhan_vpu_probe!=0` 自动避让）** 与 **`U-04 Tier 1`（`zizhan-tier1` `9,983.9375 MiB`，保留 `--memory-profile baseline` / `zizhan_mem_tier=0` 回退与 `zizhan-tier2` 严格 opt-in）** 切换为默认开启，并通过零附加参数全静音真机实测 **`defaulton-vpu05-tier1-1202` `DEVICE_VERIFIED` `PASS`**（`pong_vrr=0` 与 `configs/pong-memory-sm8475.json` 保持未动）。 |
| 启动与密封锚点 | Mac 后部 USB-A `fastboot boot` 临时启动（自动回退 `boot_b.img` `754e6bd0…`、电源键 3 s 回 fastboot）；六大密封锚点 `UniXNU-zizhan`（`fcabc45`）、`uefi-zizhan`（`61cad54`）、`build-play206/kernel`（`34c079dec983…`）、`out/video-8/pong-xnu-initial.img`（`b586aa1916b2…`）、`m3-standalone-1129/pong-xnu-aprime.img`（`ed20335e238d…`）、`root.img`（`20,822,622,208 B`）原封未动；已用最新默认全开同核（GPU `833304c875ab…`）离线打包在场体验镜像 **`out/next-defaulton-attended-1202/pong-xnu-initial.img`**（`102,572,032 B`，`args=982 B`，`chosen=420 B` `[-37 B]`，`9f62904dba78…`，严禁无人值守启动；旧 `next-phase4-attended-1202` `4c9d7d4010e2…` 保留）及 `m3-hardened-build-1201`（`267edf561859…`，`direct=0`）。 |
| 手机安装 | 机内 `/data/hackios/root-64g.img`（`63,982,010,368 B`，mtime `1795760468` 零写入）保持整盘回读验真的 **`vpu05-v36-64g`**（含 Stages 1..11 `/pong/vt-bench18` 与 256 MB Jetsam 三保险；本机 `/pong/firmware/vpu20_4v.mbn` 绝不入 Git）；`19.4 GiB` 回退卷 `/data/hackios/root.img` 与 10-28 全分区备份 `100%` 保留。 |
| 默认能用（本分支已零附加参数真机验证） | **`9,983.94 MiB`（5 banks `U-04 Tier 1`）受管内存**、**`VPU-05` 1080p H.264/HEVC `VideoToolbox` 零拷贝硬解**（冷启 `PM_OFF`、无会话 `1500 ms` 自动下电）、**`SpringBoard` `6 s` 冷启动**（4 核并行 `CS4K` + `miniamfi` 缓存 `256/5` + UFS `512 KiB` 双 PRDT & `80 ms` APFS 轮询）、内屏 120 Hz + 四向 GPU 零拷贝（DCVS `220 MHz`）、`<1 W` 熄屏深睡、Wi-Fi `ASPM L1`、`3 Mbps` 蓝牙 IBS 退避、ADSP IPCC + SLPI WC FastRPC / 40 Hz 7 传感器、双开关电池页与扩展温控仲裁。 |
| 12-01 至 12-02 无人值守实机验真（`DEVICE_VERIFIED`） | 1. **Gate B 5.0（`c9553c23`）& Phase 4 单线**：`gateb5-combined-1201`（`48a3514c45a5…`）、`perf02b-boot-power-1202`（`7292062539be…`）、`u04-tier2-optin-1202`（`45087685ea88…`：11 banks **`10,207.94 MiB`**）、`vpu05-bframe-dynres-r4-1202`（`f62efed0ddc7…`）；<br>2. **Gate B 6.0 五合一终验 `gateb6-combined-1202`（`main` `2d7be2d0` / 核 `fd726854`）**（CI `713c4709cee4…`、GPU `c4502838070d…`、镜像 `30bf3ce64043…`、`logs/gateb6-combined-1202.txt` `f088186e3a09…`）：`SpringBoard 6 s`、`VPU-05` Stages 1..11 `zc_frames=171`、深睡 `227,638 ms`、`8/8` 红线 = `0`；<br>3. **`Default-ON` 零附加参数终验 `defaulton-vpu05-tier1-1202`（`b35a9ae4`）**（CI `b817895d4c89…` `18,006,000 B`、GPU `833304c875ab…` `45,429,464 B`、静音镜像 `1bfff39f5fff…` `102,572,032 B` `args=962 B` `chosen=263 B [-37 B]`、`logs/defaulton-vpu05-tier1-1202.txt` `1,078,139 B` `34e5bf976ffb…`；不传 `ZIZHAN_MEM_PROFILE` 与 `zizhan_vpu_*`）：默认启用 **`5 owned banks` / `10,468,917,248 B`（`9,983.9375 MiB`）**、**`SpringBoard 6 s`**、**`ZIZHAN_VT_BENCH18: PASS exit(0)`** 全 Stages 1..11（`29,894 ms`、`zc_frames=169`、`bounce_frames=4`、1080p H.264 `p50=8873 us` / HEVC `p50=8067 us`、B 帧 `reordered=4/4 zc_delta=36`、同槽 HFI 热重配 `DYNRES_DONE 40/40 ZC`、`SIGKILL` `168.4 ms` 恢复 + `4x PM_OFF auto=4`、`quarantine=0`）、GPU ZC `450` 帧（`fence avg=97/max=13010 us`、`timeouts=0`、live CP `512/512`）、`DAILY-02` 电池（`3299/4500 mAh`）与温控（`50` 样本 `0` 异常）、深睡 **`221,606 ms`**（`cpu_off_fail=0`）、`zizhan-klog-doctor.py --strict` **`8/8` 红线 = `0`**、`WAIT_ANDROID: PASS`（`30.0°C`）。 |
| 保持 `HOST_VERIFIED` / `PENDING_ATTENDED` | 未随本次零根卷写入刷入 OS 窗口的用户态改动（`ui_compat18.c`、`bt_compat18.c`、`ZizhanAudioPlugIn.c`、`init.c`、`touch.c`、`ZizhanInstaller.m`）与显式 opt-in `pong_vrr=1` 维持 **`HOST_VERIFIED`**；**外屏合盖手感**（`OUTER-04`/`05`）、**三摄主观成像**（`CAM-04`）、**外放/听筒音质与马达手感**（`M1`）、**真实播放器 App 硬解画面**及 **`m3-hardened-build-1201` `direct=0` RAM 预演**维持 **`PENDING_ATTENDED`**。 |
| 不能用 | 未脱壳加密 IPA（`cryptid=1`）、原厂系统 `Camera.app`（`FigCapture` 私有层未桩）、蜂窝数据（MPSS 锁定离线）、天气预报与 FairPlay DRM 流媒体；`>1920x1088@60` 或 10-bit 视频自动回退软解；VPU 硬编（`VPU-ENC`）仅完成 `GO` 设计，留待 Phase 5 实现。 |

## 当前里程碑

| ID | 里程碑 | 状态 | 验收 | 下一动作 |
| --- | --- | --- | --- | --- |
| M0 | Gate B 6.0 总收敛 & 默认转正 | `DEVICE_VERIFIED` | 六分支已合入 `main`（`2d7be2d0`）；本分支完成 `U-04 Tier 1` 与 `VPU-05` 默认开启及 `defaulton-vpu05-tier1-1202` 零附加参数真机实测；本页一页 | 待 Gate A 复核签收后合入 `main`。 |
| M1 | 能出声 + 麦克风 + 听筒/触感 | `PENDING_ATTENDED` | 双扬外放响亮、主麦录音清晰、VoiceChat 切顶部听筒、线性马达清脆 | 静音通路已验，待用户在场运行 `out/next-defaulton-attended-1202` 主观听音与触感签收。 |
| M2 | 外屏 + 深睡 `<1 W` + 64G 应用与硬解生态 | `DEVICE_VERIFIED`（用户态增量 `HOST_VERIFIED`，主观项 `PENDING_ATTENDED`） | 默认开启 `9,983.94 MiB`、`6 s` 冷启动、深睡 `221.6 s`、`VPU-05` Stages 1..11（`zc_frames=169`）零附加参数验真 | 待用户在场主观核验外屏合盖、三摄成像与真实播放器 1080p 硬解画面。 |
| M3 | 离开电脑启动 | `HOST_VERIFIED` / `PENDING_ATTENDED` | 不接电脑开机：默认进安卓，菜单可选 `"iPadOS 18 (zizhan)"`；回退保留 | 待用户在场用 `m3-hardened-build-1201`（`direct=0`）执行两步零写入 RAM 预演。 |

## 专项与挂起边界（详见对应记录）

| ID | 当前状态与停点 | 记录 |
| --- | --- | --- |
| PERF-01/02 & DAILY-02 | `PERF-02A/02B` 与 `DAILY-02` 内核/驱动链路已在 `gateb6-combined-1202` 及 `defaulton-vpu05-tier1-1202` 同核 `DEVICE_VERIFIED`（`SpringBoard 6 s`、DCVS `220 MHz`、电池/扩展温控正常）；用户态源码增量与 `pong_vrr=1` 保持 `HOST_VERIFIED` | [12-02 PERF 审计](../research/2026-12-02-perf01-audit-plan.md)、[12-02 DAILY 设计](../research/2026-12-02-daily01-design.md) |
| U-04 内存与 XNU 0050 | `zizhan-tier1`（`9983.94 MiB`，5 banks，0 附加 cmdline 字节）已在 `defaulton-vpu05-tier1-1202` 零参数默认开启 `DEVICE_VERIFIED`；保留 `--memory-profile baseline`（100% 逐字节原 `9728 MiB` ADT）与运行时 `zizhan_mem_tier=0` 回退；Tier 2（`zizhan_mem_tier=2`，`10,207.94 MiB`）保持严格 opt-in | [12-01 Tier 2 调研](../research/2026-12-01-u04-tier2-reclaim.md) |
| VPU-05 硬解 & VPU-ENC 硬编 | `VPU-05` Stages 1..11 已在 `defaulton-vpu05-tier1-1202` 零附加参数默认开启 `DEVICE_VERIFIED`（冷启 `PM_OFF`，`4x PM_OFF auto=4`，缺固件单次 `SKIP` 软解回退，`=0` 零开销关停，`zizhan_vpu_probe!=0` 自动避让）；`VPU-ENC` 留待 Phase 5 `SID 0x2184 / hyp_assign` | [12-02 VPU-05 设计](../research/2026-12-02-vpu05-bframe-dynres-design.md)、[12-02 VPU-ENC 设计](../research/2026-12-02-vpu-enc-design.md) |
| 日用修补包 B（F-05/F-07/F-02） | `HOST_VERIFIED`：软 ISP 校色/清晰度（`d2b2b62`）与 IMX766 CSID 分层诊断+有界 VC 重试（保留 OV13B10 回退）；外屏 1:1 布局表与 blit 视口裁剪（主屏 Dock/小组件完整显示需修补包 A 的 `ui_compat18.c` 收窄 SpringBoard）；Wi-Fi 关联通知改为身份/RSN 先、`LINK_ON` 后，并新增 DHCP 上线时间线日志。待在场轮次看 `IMX766 DIAG class=` 与 `wifi-net: dhcp link#` | [12-02 修补包 B](2026-12-02-fix-cam-outer-wifi.md) |
| Gate A 修复（日用收敛候选） | `HOST_VERIFIED`：分支 `wip/2026-12-03-daily-polish-candidate`（`c52aa60` + 修补包 A/B）完成 7 项 Gate A 修复。WebKit GPU 注入可用 `zizhan_webkit_gpu_inject=0` 关闭，init 先读 `kern.zizhan_bootargs` 再读 `kern.bootargs`；`zizhan_longform_route=1` / `zizhan_voicechat_native=1` 改为不安装对应的 AVAudioSession 钩子，而不是装透传钩子；VoiceChat 听筒状态原子化，只有本进程进入或离开 VoiceChat 时才写内核路由，setter 失败时撤回；Wi-Fi 入网通知可用 `zizhan_wifi_notify_legacy=1` 恢复旧顺序；另有 GCC enum-compare、Jetsam 刷新路径的 angel 集合、白点黑电平、外屏视口裁剪四项。主机回归已在 Mac 临时目录全部跑完；设备验收沿用修补包 A/B 的在场项 | [12-03 Gate A 修复](2026-12-03-gate-a-fixes.md) |
| INFRA-APP & 在场清单 | 4 套零依赖主机工具（`klog-doctor` / `crash-triage` / `telemetry-snap` / `ipa-compat`）已接入 `check-daily-use-host.py`；外屏/三摄/音频/M3 待在场验收 | [12-02 INFRA-APP 设计](../research/2026-12-02-infra-app-design.md)、[待人工清单](HUMAN_CHECKLIST.md) |

## 近期分日记录索引

- **2026-12-03 凌晨（Gate A 修复，分支 `wip/2026-12-03-daily-polish-candidate`，`HOST_VERIFIED`）**：修补包 A/B 合入后，按 Gate A 复核完成 2 项 P1、5 项 P2 修复，并补上 `wifi-notifications.c` 中漏改的旧签名调用。F-06 的实际行为现在是：VoiceChat 改用 Default 会话；只有本进程进入或离开 VoiceChat 时才布防或撤防听筒，其他 App 设置 Default 不影响别人的听筒；setter 失败时撤回。`zizhan_voicechat_native=1` 时只保留修补包 A 之前的 `setMode:` / Override 两个钩子 → [12-03 Gate A 修复](2026-12-03-gate-a-fixes.md)。
- **2026-12-02 深夜（日用修补包 A，分支 `wip/2026-12-02-fix-gpu-pool-safari-audio`，`HOST_VERIFIED` / 待在场）**：在 `9fa837c` 的 GPU 窗口、BO 池 1024 MiB 和 Jetsam 修复（F-01 / F-03a）之上，接入之前没进 CI 的两个测试并补齐 `porting.toml`。F-03b：WebKit 有声视频使用 LongFormAudio 路由共享，在本移植上拿不到可启动的路由，改为 Default；钩子只装在 `com.apple.WebKit.GPU`，可用 `zizhan_longform_route=1` 回退。F-06：VoiceChat 改用 Default 会话，并先由内核布防听筒；兼容套件显式激活会话并记录每一步状态，可用 `zizhan_voicechat_native=1` 回退。HAL 增加客户端和被拒属性的诊断日志 → [12-02 修补包 A](2026-12-02-daily-fix-pack-a.md)。
- **2026-12-02 晚间（`Default-ON` `VPU-05` + `U-04 Tier 1` 零附加参数真机实测 `defaulton-vpu05-tier1-1202` `PASS`）**：不设 `ZIZHAN_MEM_PROFILE`、不传 `zizhan_vpu_*`（`chosen-bootargs` 缩短 `37 B`），实测默认 `5 banks / 9,983.94 MiB`、`SpringBoard 6 s`、`VPU-05` Stages 1..11 `zc_frames=169`、深睡 `221,606 ms`、`8/8` 红线 = `0`，离线备好 `out/next-defaulton-attended-1202` → [12-02 VPU-05](../research/2026-12-02-vpu05-bframe-dynres-design.md)、[12-01 Tier 2](../research/2026-12-01-u04-tier2-reclaim.md)。
- **2026-12-02 下午（`main` 晋升 `2d7be2d0`：Gate B 6.0 `gateb6-combined-1202` 五合一终验 `PASS`）**：合拢 Phase 4 六分支并完成同槽 HFI 热重配与 `ZizhanSleep` 空闲计时修复，`SpringBoard 6 s`、`VPU-05` Stages 1..11 `zc_frames=171`、深睡 `227,638 ms` → [12-02 PERF](../research/2026-12-02-perf01-audit-plan.md)。
- **2026-11-28 至 12-01 晚间**：Gate B 5.0（`c9553c23`：`XNU 0050 + VPU-04`）、`VPU-01..03b`、`OUTER-04`/`05` & `CAM-04` & `DBG-01`、`<1 W` 深睡、`64 GiB` 根卷 → [11-30 VPU-03b](../research/2026-11-30-vpu03-videotoolbox-bridge.md)、[11-29 VPU-01](../research/2026-11-29-upstream-delta-and-vpu01.md)。
