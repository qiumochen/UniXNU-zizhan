# 当前进度与接续入口

更新：2026-12-02 下午（UTC+8）。本页只保留**当前**状态，限一页。11-17 之前的完整台账原文在 [2026-11-17-status-archive.md](2026-11-17-status-archive.md)；规划依据见 [接手梳理与重新规划](../plan/2026-11-17-takeover-replan.md)。管理规则见 [AGENTS.md](../../AGENTS.md#progress-management)，本机操作细节在仓库外 `$ZIZHAN_SRC/work/CURRENT_HANDOFF.md`。

## 推进规则（11-17 起）

- 一条主线 + 最多一条纯主机支线。主线按**用户能感知的功能**验收，“限定 PASS”只算过程证据。
- 里程碑最长 1 周，结束时做一次 ≤30 分钟的集中用户验收；需要人在场的步骤提前约时间。
- 同一问题连续 6 次设备轮或 1 天没有用户可见进展 → 停下复盘，换假设或挂起，并写在本页。
- 每天收尾在 Mac 上按主题本地提交；里程碑结束后推送。本页每次更新都要保持一页。

## 基线

| 项目 | 状态 |
| --- | --- |
| 源码 | **`main` 已晋升 `2d7be2d0`**（Gate B 6.0 合拢 Phase 4 六分支并通过五合一真机终验 `gateb6-combined-1202` `DEVICE_VERIFIED` `PASS`）；当前分支 **`wip/2026-12-02-defaulton-vpu05-tier1`** 将已全量真机验真的 **`VPU-05` 硬解（`zizhan_vpu_service=1`、`zizhan_vpu_vt=1`，保留 `=0` 回退及 `zizhan_vpu_probe!=0` 自动避让）** 与 **`U-04 Tier 1`（`zizhan-tier1` `9,983.9375 MiB`，保留 `--memory-profile baseline` / `zizhan_mem_tier=0` 回退与 `zizhan-tier2` 严格 opt-in）** 切换为默认开启（本次默认开关切换为 **`HOST_VERIFIED`**，待 Gate A 复核 + Lane A 零附加参数真机实测升格 `DEVICE_VERIFIED`；`pong_vrr=0` 与 `configs/pong-memory-sm8475.json` 保持未动）。 |
| 启动与密封锚点 | Mac 后部 USB-A `fastboot boot` 临时启动（自动回退 `boot_b.img` `754e6bd0…`、电源键 3 s 回 fastboot）；六大密封锚点 `UniXNU-zizhan`（`fcabc45`）、`uefi-zizhan`（`61cad54`）、`build-play206/kernel`（`34c079dec983…`）、`out/video-8/pong-xnu-initial.img`（`b586aa1916b2…`）、`m3-standalone-1129/pong-xnu-aprime.img`（`ed20335e238d…`）、`root.img`（`20,822,622,208 B`）原封未动；已用同核（GPU `c4502838070d…`）离线打包最新在场体验镜像 **`out/next-phase4-attended-1202/pong-xnu-initial.img`**（`102,572,032 B`，`args=982 B`，`4c9d7d4010e2…`，严禁无人值守启动）及 `m3-hardened-build-1201`（`267edf561859…`，`direct=0`）。 |
| 手机安装 | 机内 `/data/hackios/root-64g.img`（`63,982,010,368 B`，mtime `1795760468` 零写入）保持整盘回读验真的 **`vpu05-v36-64g`**（含 Stages 1..11 `/pong/vt-bench18` 与 256 MB Jetsam 三保险；本机 `/pong/firmware/vpu20_4v.mbn` 绝不入 Git）；`19.4 GiB` 回退卷 `/data/hackios/root.img` 与 10-28 全分区备份 `100%` 保留。 |
| 默认能用（`main` / 候选内核已实机验证） | **`SpringBoard` `6 s` 冷启动**（4 核并行 `CS4K` + `miniamfi` 缓存 `256/5` + UFS `512 KiB` 双 PRDT & `80 ms` APFS 就绪轮询）、内屏 120 Hz + 四向 GPU 零拷贝（DCVS 稳态 `220 MHz`）、`<1 W` 熄屏深睡、Wi-Fi `ASPM L1`、`3 Mbps` 蓝牙 IBS 退避、ADSP IPCC 事件唤醒 + SLPI WC FastRPC / 40 Hz 7 传感器、双开关电池页（`0x50` OEM + `BmCharge mAh`）与 TSENS 扩展温控仲裁。 |
| 12-01 至 12-02 无人值守实机验真（`DEVICE_VERIFIED`） | 1. **Gate B 5.0（`main` `c9553c23`）**：`gateb5-combined-1201`（`48a3514c45a5…`：`XNU 0050 + VPU-04` Stages 1..8 `zc_frames=80`、1080p `183.5/177.4 fps`、深睡 `233,894 ms`）；<br>2. **Phase 4 单线验真**：`perf02b-boot-power-1202`（`7292062539be…`：`SpringBoard 6 s`、深睡 `231,138 ms`）、`u04-tier2-optin-1202`（`45087685ea88…`：11 banks **`10,207.94 MiB`**、深睡 `232,622 ms`）、`vpu05-bframe-dynres-r4-1202`（`f62efed0ddc7…`：Stages 1..11 `zc_frames=170`）；<br>3. **Gate B 6.0 五合一联合终验 `gateb6-combined-1202`（`fd726854`）**（CI `713c4709cee4…` `18,006,000 B`、GPU `c4502838070d…` `45,429,464 B`、静音镜像 `30bf3ce64043…` `args=1002 B`、`logs/gateb6-combined-1202.txt` `1,132,649 B` `f088186e3a09…`；保留 R1 `59c315bf…`/R2 `01a1accd…`/R3 `2c2c1bea…` 诊断对照）：**`SpringBoard 6 s`**（`-62.5%`）、**`ZIZHAN_VT_BENCH18: PASS exit(0)`** 全 Stages 1..11（`25,409 ms`、`zc_frames=171`、`bounce_frames=4`、1080p H.264 `184.5 fps` `p50=7800 us`、HEVC `p50=8061 us`、B 帧 `reordered=4/4 zc_delta=36`、同槽零分配 HFI 热重配 `DYNRES_DONE 40/40 ZC`、`SIGKILL` `70.8 ms` 恢复 + `4x PM_OFF auto=4`、`quarantine=0`）、`DAILY-02` 电池（`3302/4500 mAh` `cycles=917`）与扩展温控无误报、深睡 **`227,638 ms`**（`cpu_off_fail=0`）、`zizhan-klog-doctor.py --strict` **`8/8` 红线 = `0`**、`WAIT_ANDROID: PASS`（`30.3°C`）。 |
| 保持 `HOST_VERIFIED` / `PENDING_ATTENDED` | 未随本次零根卷写入刷入 OS 窗口的用户态改动（`ui_compat18.c`、`bt_compat18.c`、`ZizhanAudioPlugIn.c`、`init.c`、`touch.c`、`ZizhanInstaller.m`）与显式 opt-in `pong_vrr=1` 维持 **`HOST_VERIFIED`**；**外屏合盖手感**（`OUTER-04`/`05`）、**三摄主观成像**（`CAM-04`）、**外放/听筒音质与马达手感**（`M1`）、**真实播放器 App 硬解画面**及 **`m3-hardened-build-1201` `direct=0` RAM 预演**维持 **`PENDING_ATTENDED`**。 |
| 不能用 | 未脱壳加密 IPA（`cryptid=1`）、原厂系统 `Camera.app`（`FigCapture` 私有层未桩）、蜂窝数据（MPSS 锁定离线）、天气预报与 FairPlay DRM 流媒体；`>1920x1088@60` 或 10-bit 视频自动回退软解；VPU 硬编（`VPU-ENC`）仅完成 `GO` 设计，留待 Phase 5 实现。 |

## 当前里程碑

| ID | 里程碑 | 状态 | 验收 | 下一动作 |
| --- | --- | --- | --- | --- |
| M0 | Gate B 6.0 总收敛 & 默认转正 | `HOST_VERIFIED`（基底 `2d7be2d0` 已 `DEVICE_VERIFIED`） | 六分支已合入 `main`；本分支完成 `U-04 Tier 1` 与 `VPU-05` 默认开启及主机全门禁；本页一页 | 待 Gate A 复核 + Lane A 零附加参数真机实测确认后升格 `DEVICE_VERIFIED`。 |
| M1 | 能出声 + 麦克风 + 听筒/触感 | `PENDING_ATTENDED` | 双扬外放响亮、主麦录音清晰、VoiceChat 切顶部听筒、线性马达清脆 | 静音通路已验，待用户在场运行 `out/next-phase4-attended-1202` 主观听音与触感签收。 |
| M2 | 外屏 + 深睡 `<1 W` + 64G 应用与硬解生态 | `DEVICE_VERIFIED`（用户态增量 `HOST_VERIFIED`，主观项 `PENDING_ATTENDED`） | `6 s` 冷启动、深睡 `227.6 s`、`U-04` Tier 1/2、`VPU-05` Stages 1..11（`zc_frames=171`）同核验真 | 待用户在场主观核验外屏合盖、三摄成像与真实播放器 1080p 硬解画面。 |
| M3 | 离开电脑启动 | `HOST_VERIFIED` / `PENDING_ATTENDED` | 不接电脑开机：默认进安卓，菜单可选 `"iPadOS 18 (zizhan)"`；回退保留 | 待用户在场用 `m3-hardened-build-1201`（`direct=0`）执行两步零写入 RAM 预演。 |

## 专项与挂起边界（详见对应记录）

| ID | 当前状态与停点 | 记录 |
| --- | --- | --- |
| PERF-01/02 & DAILY-02 | `PERF-02A/02B` 与 `DAILY-02` 内核/驱动链路已在 `gateb6-combined-1202` 同核 `DEVICE_VERIFIED`（`SpringBoard 6 s`、DCVS `220 MHz`、电池/扩展温控正常）；用户态源码增量与 `pong_vrr=1` 保持 `HOST_VERIFIED` | [12-02 PERF 审计](../research/2026-12-02-perf01-audit-plan.md)、[12-02 DAILY 设计](../research/2026-12-02-daily01-design.md) |
| U-04 内存与 XNU 0050 | 本分支将已真机验真的 `zizhan-tier1`（`9983.94 MiB`，5 banks，0 附加 cmdline 字节）切为默认打包档位（`HOST_VERIFIED`），保留 `--memory-profile baseline`（100% 逐字节原 `9728 MiB` ADT）与运行时 `zizhan_mem_tier=0` 回退；Tier 2（`zizhan_mem_tier=2`，`10,207.94 MiB`）保持严格 opt-in | [12-01 Tier 2 调研](../research/2026-12-01-u04-tier2-reclaim.md) |
| VPU-05 硬解 & VPU-ENC 硬编 | `VPU-05` Stages 1..11 已在 `gateb6-combined-1202` `DEVICE_VERIFIED`；本分支切为默认开启（冷启 `PM_OFF`，缺固件单次 `SKIP` 软解回退，`=0` 零开销关停，`zizhan_vpu_probe!=0` 自动避让，切换本身 `HOST_VERIFIED`）；`VPU-ENC` 留待 Phase 5 `SID 0x2184 / hyp_assign` | [12-02 VPU-05 设计](../research/2026-12-02-vpu05-bframe-dynres-design.md)、[12-02 VPU-ENC 设计](../research/2026-12-02-vpu-enc-design.md) |
| INFRA-APP & 在场清单 | 4 套零依赖主机工具（`klog-doctor` / `crash-triage` / `telemetry-snap` / `ipa-compat`）已接入 `check-daily-use-host.py`；外屏/三摄/音频/M3 待在场验收 | [12-02 INFRA-APP 设计](../research/2026-12-02-infra-app-design.md)、[待人工清单](HUMAN_CHECKLIST.md) |

## 近期分日记录索引

- **2026-12-02 下午（Gate B 6.0 六分支总收敛与 `gateb6-combined-1202` 五合一真机终验 `PASS`）**：合拢 Phase 4 六分支并完成同槽零分配 HFI `fdsc` 热重配与 `ZizhanSleep` 媒体忙碌空闲计时修复，`SpringBoard 6 s`、`VPU-05` Stages 1..11 `zc_frames=171`、深睡 `227,638 ms`、`8/8` 红线 = `0` 全绿，离线备好 `out/next-phase4-attended-1202` → [12-02 VPU-05](../research/2026-12-02-vpu05-bframe-dynres-design.md)、[12-02 PERF](../research/2026-12-02-perf01-audit-plan.md)。
- **2026-12-01 晚间（`main` 晋升 `c9553c23`：Gate B 5.0 `gateb5-combined-1201` `PASS`）**：合拢 `U-04 Tier 2`、`XNU 0050` 与 `VPU-04`（Stages 1..8 `zc_frames=80`、1080p `183.5/177.4 fps`、深睡 `233,894 ms`） → [12-01 Tier 2 调研](../research/2026-12-01-u04-tier2-reclaim.md)。
- **2026-11-28 至 12-01 凌晨**：`VPU-01..03b` 全栈验真、`OUTER-04`/`05` & `CAM-04` & `DBG-01`、`<1 W` 深睡、`64 GiB` 根卷 → [11-30 VPU-03b 桥接](../research/2026-11-30-vpu03-videotoolbox-bridge.md)、[11-29 VPU-01 设计](../research/2026-11-29-upstream-delta-and-vpu01.md)、[11-28 主机修复](2026-11-28-outer-cover-and-cam04-host.md)。
