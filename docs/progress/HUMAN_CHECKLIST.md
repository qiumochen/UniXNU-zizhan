# 待人工验证清单

> **✅ 2026-12-23 Phase 106（`v71` 8 核 + `fix-unattended-v71-turnip0007-v104-64g`，130 款应用，Carbon 门禁 #12 `DELIVERY_GATE_PASS`）当前推荐在场有声候选包就绪**：
> - **门禁结论**：独立 Carbon 交付门禁 #12（`UAT-67`）在 8 核 `v71` + 64 GiB 活动根卷 `v104-64g`（Mesa `0007`、130 款应用）上经 M4 `boot_b` 零冷静窗完成 3 波 100% 静音实机回归。机审 `MACHINE_PASS`（`blocking_failure_count=0`、`0/13` 红线），Carbon 逐帧目视审完 `96/96` 张 R2 PNG 与 `15/15` 张 R1 PNG 全绿，详见 [Phase 106 门禁 #12 与 130 应用归档](2026-12-23-phase106-gate12-pass-130apps-and-wave-completion.md)。
> - **当前推荐 8 核在场有声候选包（`UAT-68` 纯主机离线封装，严禁无人值守启动）**：
>   - 路径：`$ZIZHAN_SRC/out/delivery-20261223-v71-v104-attended/pong-xnu-initial.img`（`102,572,032 B`，SHA-256 `8cafe8f5fb295d04848fb9f34bf821ef47c4798df5be0dc260b1b70148a0ed7d`，预链 `kernel.macho` `751be56bb70a…` 与门禁 #12 静音包逐字节一致，随包 `DELIVERY_MANIFEST.json`）。
>   - 参数与防误启边界：`cmdline = 959 B <= 1020 B`（显式 `pong_autoreset=0`），`/chosen zizhan-boot-args = 163 B`（含 `zizhan_audio_attended=1 zizhan_amp_lvl=1 zizhan_haptics_dry=0 zizhan_user_present=1`，零 `zizhan_debugd=1`）；`daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` 返回 `rc=2` 硬拒绝无人脚本误启，`zizhan-delivery-gate-audit.py` 复验 `unauthorized_attended_packages=[]`。
>   - 本人在场一键临时引导命令（严格零分区写入，原厂 Android 与双根卷原封不动）：
>     ```bash
>     export ZIZHAN_SRC="$PWD/src.noindex"
>     ZIZHAN_USER_PRESENT=yes bash "$ZIZHAN_SRC/wt-fix-cb-cm-wifi/tools/zizhan/mac/boot.sh" \
>       "$ZIZHAN_SRC/out/delivery-20261223-v71-v104-attended/pong-xnu-initial.img"
>     ```
> - **回退候选包**：保留门禁 #11 已签收的 `$ZIZHAN_SRC/out/delivery-20261222-v71-v103-attended/pong-xnu-initial.img`（`f8344dfa2ffc…`）作上一版本在场回退包。
> - **人工阻塞项状态**：核心主力机路径全部保持全绿，**当前无阻塞人工项**；仅保留实验性 `zizhan_cam_ife0=1` 白天画质对比、蓝牙外设配对（`PARK-05`）与室外搜星（`PARK-03`）按需选做。

---

> **📜 历史回退包：2026-12-22 Phase 104（`v71` 8 核 + `fix-unattended-v70-gpu-apps-v103-64g`，Carbon 门禁 #11 `DELIVERY_GATE_PASS`）**：
> - **门禁结论**：独立 Carbon 交付门禁 #11（`UAT-67`，同步覆盖 `UAT-24`）在 8 核 `v71` + 64 GiB 活动 OS `fix-unattended-v70-gpu-apps-v103-64g` 上完成三波次 100% 静音实机回归、联合机审 `MACHINE_PASS`（`blocking_failure_count=0`）与 `100/100` 张 PNG 逐帧目视全绿（波次 1 `OBS-15/16` `14/14` + `15/15` PNG、波次 2 `18/18` 应用/音画/外屏深睡 `42/42` PNG、波次 3 `IMX766 C-PHY LOCKED 3/3` + 实拍入库 `Photos 107 -> 108` `43/43` PNG），详见 [Phase 104 门禁 #11 与 `UAT-68` 归档](2026-12-22-phase104-gate11-pass-and-v71-v103-candidate.md)。
> - **最新 8 核在场有声候选包（`UAT-68` 纯主机离线封装，严禁无人值守启动）**：
>   - 路径：`$ZIZHAN_SRC/out/delivery-20261222-v71-v103-attended/pong-xnu-initial.img`（`102,572,032 B`，SHA-256 `f8344dfa2ffc…` / `f8344dfa2ffcd3eda81da7aed9329dc9ef36022f133b28e26d45d12bc1338eef`，预链 `kernel.macho` `751be56bb70a…` 与门禁 #11 静音包逐字节一致，随包 `DELIVERY_MANIFEST.json`）。
>   - 参数与防误启边界：`cmdline = 960 B <= 1020 B`（显式 `pong_autoreset=0`），`/chosen zizhan-boot-args = 163 B`（含 `zizhan_audio_attended=1 zizhan_amp_lvl=1 zizhan_haptics_dry=0 zizhan_user_present=1`，零 `zizhan_debugd=1`）；`daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` 返回 `rc=2` 硬拒绝无人脚本误启，`zizhan-delivery-gate-audit.py` 复验 `unauthorized_attended_packages=[]`。
>   - 本人在场一键临时引导命令（严格零分区写入，原厂 Android 与双根卷原封不动）：
>     ```bash
>     export ZIZHAN_SRC="$PWD/src.noindex"
>     ZIZHAN_USER_PRESENT=yes bash "$ZIZHAN_SRC/wt-fix-cb-cm-wifi/tools/zizhan/mac/boot.sh" \
>       "$ZIZHAN_SRC/out/delivery-20261222-v71-v103-attended/pong-xnu-initial.img"
>     ```
> - **人工阻塞项状态**：Phase 102 既有 P0 项（`OBS-15`/`OBS-16`/固定 Wi-Fi MAC/`OBS-14`/`OBS-17`/`OBS-01`/`Camera -> Photos`/M3 `boot_b` 双启动）全部保持全绿，**当前无阻塞人工项**；仅保留实验性 `zizhan_cam_ife0=1` 白天画质对比、蓝牙外设配对（`PARK-05`）与室外搜星（`PARK-03`）按需选做。

---

> **✅ 2026-12-20 23:15 CST Phase 102（`v68` 8 核 + `fix-phase102-obs15-16-wifi-v102-64g`，Carbon 门禁 #10 `DELIVERY_GATE_PASS`）人工在场全项终验 `PASS` 结项记录**：
> - **实测会话**：2026-12-20 23:06–23:15 CST，Yuxuan 本人在场经 `boot_b` 加固版双系统启动菜单（`m3-v68-interactive-1220` `6dc0ecbcf65e…`，保留原厂 `recovery_b` 与 `boot_a` 100% 未动）进入 8 核 `v68` iPadOS 18.7.10，连续运行 `568 s`（`sb_execs=0`）并无线热重启自动返回原厂 Android：
>   - [x] **`OBS-15`（拿起防误旋、四向手持旋转与平放自愈）**：`PASS`。
>   - [x] **`OBS-16`（各方向及锁屏唤醒后手指下拉控制中心全模块即时显示）**：`PASS`。
>   - [x] **固定 Wi-Fi MAC、顶栏 Wi-Fi 图标秒亮、`zctl.py wait-boot` 与 iOS 无线远程重启**：`PASS`。
>   - [x] **`OBS-14`（原生 Bilibili 四向正立全屏与立体声外放）**：`PASS`。
>   - [x] **`OBS-17`（Safari 视频 + 多 App 连续切换不断声、音量键与 X 轴马达触感）**：`PASS`。
>   - [x] **`OBS-01`（合盖外屏时钟、电源键亮灭屏与展开恢复旋转）**：`PASS`。
>   - [x] **`OBS-11 / OBS-12`（原版 `Camera.app` 实拍点击缩略图直跳 `Photos.app`）**：`PASS`。
>   - [x] **M3 加固版 `boot_b` 离电脑双系统启动菜单（默认 10s 进原厂 Android / 菜单进 8 核 iPadOS）**：`PASS`。
> - **当前 8 核在场候选包（严禁无人值守启动）**：`$ZIZHAN_SRC/out/delivery-20261220-v68-v102-attended/pong-xnu-initial.img`（`8e080d79ebbb…`，随包 `DELIVERY_MANIFEST.json`）及带 `:8089` 无线重启交互包 `$ZIZHAN_SRC/out/phase102-v68-interactive-debugd/pong-xnu-initial.img`（`3b49d40bd499…`）。后续无阻塞性 P0 待人工项，仅保留实验性 `zizhan_cam_ife0=1` 主摄对比、蓝牙外设配对（`PARK-05`）与室外搜星（`PARK-03`）按需选做。

---

> **📜 历史归档：2026-12-20 10:10 CST 永久 Carbon 交付门禁 #9B `DELIVERY_GATE_PASS` 正式解冻公告**：
> - **永久「Carbon 全功能交付回归门禁 #9B」已通过**：独立 Carbon（`gemini-4-carbon`, `thought_level=high`）于 `2026-12-20 07:00–10:04 CST` 在冻结 `v67`/`v67-cam` 内核 + 机内活动 OS `fix-phase101f-bili-geom-v101-64g` 上完成三波次全功能回归、联合机审 **`MACHINE_PASS`（`blocking_failures=0`, `35/35` 检查项全绿）** 与 **`73` 张 PNG 逐帧目视（含 `57/57` 必审图）+ `94/94` PNG 逐行零黑带/零撕裂扫描 100% GREEN**，正式签发 **`DELIVERY_GATE_PASS`**（详见 [Phase 101 与门禁 #9B 终审通过报告](2026-12-20-phase101-obs14-15-16-gate9b-pass.md)）：
>   - [x] **Wave 1（标准 `v67`）`100% PASS`（`13/13`）**：冷启零注入原生正立 `wori=4`（`locked=0, active=home=sb=4`）、`18/18` App（`notes` 首拍即过）、Safari 立体声 `537,519` 帧（3× `SyncAgent error=3` 零崩）、Bilibili 正立立体声 `847,678` 帧（`sideways=False, open=0`）、`Camera→Photos`、外屏与深睡唤醒（`saved_max=2047`）、`audio-timeline startio_healthy (7/7)`、`0/13` 红线、`total=0/blocking=0`、`42/42` PNG 零撕裂。
>   - [x] **Wave 2（相机 `v67-cam`）`100% PASS`（`8/8`）**：真实 **`3× IMX766 C-PHY LOCKED ife0=1`**（`wm24=0x9f540000, ov13b10_fallback=0`）、`18/18` App、Safari `442,481` + Bilibili 正立 `898,379` 帧、`Camera→Photos`、`0/13` 红线、`blocking=0`、`37/37` PNG 零撕裂。
>   - [x] **Wave 3（`OBS-15/16` 专项 `wave-b-obs15-16-r2`）`100% PASS`（`14/14`）**：零 `op=accel` 平放冷启原生 `wori=4`、`hooks=4/4`、`prewarm=True`、首拉 `cc_state=2->0`（`white=6.441%, blue=2412`）、方向锁 `0->1->0`、P2 媒体（`diff=6.696`）、`[4,1,3,2,4]` 四窗同步 + `[4,1,3,2]` `20 pt` 状态栏下拉全部 `cc_state=2->0`（`settle_polls=0/1/0/0, recapture=False`）、live SLPI `acc=3 / norm=1.0091`、`OUTER-04` 闭环、`0/13` 红线、`blocking=0`、`15/15` PNG 零撕裂。
> - **唯一新解冻在场有声候选包**：`$ZIZHAN_SRC/out/delivery-20261220-v67-v101-attended/pong-xnu-initial.img`（`0059c1b10394…`，随包 `DELIVERY_MANIFEST.json`，`daily-use-regression.py --dry-run` 硬拒绝 `rc=2`；无人值守时段严禁启动，仅限 Yuxuan 本人在场手动引导）。旧版 `delivery-20261219-v63-v98-attended` 已由本次 Phase 101 `OBS-14/15/16` 90° 根治包替代。

---

## 2026-12-20 唯一新在场有声候选包与人工验收清单（`v67` + `fix-phase101f-bili-geom-v101-64g`，Carbon 门禁 #9B `DELIVERY_GATE_PASS`）

### 1. 唯一在场有声候选包信息（100% 纯主机打包，零触碰手机）

| 字段 | 锁定值 |
| --- | --- |
| 镜像路径 | `$ZIZHAN_SRC/out/delivery-20261220-v67-v101-attended/pong-xnu-initial.img` |
| 镜像大小 / SHA-256 | `102,572,032 B` / `0059c1b103941f8f223df192380cae4226b655570bcc6d86e25c41de7516ccbf` |
| 冻结内核 & 引导器 | `v67` 预链内核 `1b703e4660df3d6fd47cf3ccff9d14228331f00c305e6657115befb6bc6051b6`（与门禁 #9B 冻结 `v67`/`v67-cam` 逐字节一致）+ `DarwinBoot24.efi` `2beccbb1f7e3d62f…` + `DELIVERY_MANIFEST.json` |
| 机内活动 OS 窗口 | `fix-phase101f-bili-geom-v101-64g`（`/data/hackios/root-64g.img`，`pong_shngroot_4k=87919104`，`OS f61a380617ec`、`UI a3874d0d6f26`、`audio_hal f0d2e5e02ddc`、`init ad00613c46c3`） |
| 启动参数边界 | `cmdline = 959 B <= 1020 B`（显式 `pong_autoreset=0` 无 5 分钟自动重启）；`/chosen zizhan-boot-args = 163 B`（含 `zizhan_audio_attended=1 zizhan_user_present=1 zizhan_amp_lvl=1 zizhan_haptics_dry=0`，无 `zizhan_debugd=1` / `zizhan_pulse_dry=1` / `zizhan_haptics_dry=1`）；默认 `zizhan_outer_native=0`、`zizhan_cam_ife0=0` |
| 门禁与防误启校验 | 独立 Carbon 门禁 #9B **`DELIVERY_GATE_PASS`（`35/35` checks, `73` PNG 目视, `94/94` 零撕裂）**；`daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run` **`rc=2` 硬拒绝无人脚本误启** |

### 2. Yuxuan 本人在场一键启动命令（严禁无人值守执行）

确保手机通过 Mac Studio **前面板 USB-C** 连接且处于 Stock Android 桌面，在终端执行：

```bash
export ZIZHAN_SRC="$PWD/src.noindex"
ZIZHAN_USER_PRESENT=yes bash "$ZIZHAN_SRC/wt-fix-cb-cm-wifi/tools/zizhan/mac/boot.sh" \
  "$ZIZHAN_SRC/out/delivery-20261220-v67-v101-attended/pong-xnu-initial.img"
```

> **验完切回原厂 Android**：长按电源键回到 Fastboot 后执行 `fastboot boot "$ZIZHAN_SRC/../backup/2026-11-21-m3/boot_b.stock.img"`（零分区写入，原厂 Android 与 64 GiB iPadOS 双根卷原封不动）。

### 3. 人工在场重点验收清单（预计 10–15 分钟）

1. **[ ] 展开平放/手持四向旋转与按当前显示方向下拉控制中心（`OBS-15` & `OBS-16` 核心回归终验）**
   - 展开内屏平放桌面冷启，确认桌面直接正立显示（摄像头模组在顶部、USB-C 在底部，无 90° 横歪）；
   - 开机后**首次**按当前显示内容右上角状态栏下拉控制中心，确认直接完整显示**第 1 页主控页**（Wi-Fi/蓝牙/亮度/音量/方向锁），点按「旋转锁定」见 `旋转锁定：打开 / 关闭`，切换第 2 页媒体大卡片正常并可干净收起；
   - 手持内屏向四个方向（正立、顺时针 90°、逆时针 90°、倒置 180°）轻倾旋转，确认界面、状态栏与控制中心**始终严格朝当前物理握持方向正立**，且每个方向下按当前视觉右上角状态栏下拉均可顺滑拉出控制中心（零 90° 手势错乱）。
2. **[ ] 原生 Bilibili App 任意方向正立与出声（`OBS-14` 核心终验）**
   - 打开原生 **Bilibili**，分别在默认展开正立及旋转 90° 握持状态下浏览首页瀑布流与视频播放页，确认全屏正立铺满无 90° 侧躺错乱、`<` 返回键位置准确、视频画面流畅且立体声外放清晰同步。
3. **[ ] 扬声器外放立体声 + 线性马达触觉反馈（`OBS-17` 听音终验）**
   - 打开 **Safari** 播放带声视频确认双扬立体声外放洪亮清晰、音画同步无爆音，连续切换多个 App 后再进 B 站仍稳定出声；
   - 实体音量 `+ / -` 键平滑联动，交互点按体验 X 轴线性马达触感清脆自然。
4. **[ ] 白天自然光 `Camera -> Photos` 与 `IMX766` 相机实拍成片（`OBS-11 / PARK-02`）**
   - 在充足自然光下打开桌面原版 **`Camera.app`**，观察取景流畅度与色彩、快门实拍并点左下角缩略图直跳原生 **`Photos.app`** 查看成片清晰度与方向（如需同场对比实验性 `IMX766 IFE_0` RAW10 主摄实拍，可验毕主包后按需增打单枚 `zizhan_cam_ife0=1` 对比包）。
5. **[ ] 外屏合盖时钟、深睡唤醒与常用 18 款 App 流畅度（`OBS-01`）**
   - 合盖确认外屏 `540×1260` 竖向时钟正常、展开恢复内屏且自动解锁方向；短按电源键熄屏深睡再亮屏唤醒确认流畅无异常；随手切换设置、备忘录、微信、小红书等常用应用确认无闪退黑屏。
6. **[ ] （可选 · 另行拍板）`M4` 离电脑双系统引导菜单物理落盘决策**
   - [M4 交付就绪报告](2026-12-12-dualboot-m4-ready.md) 保持纯内存预演 PASS 就绪；本次验收零分区写入，是否授权落盘留待体验后单独拍板。

---

## 2026-12-19 归档：Gate #6 `v63` 在场候选包（已由 2026-12-20 `delivery-20261220-v67-v101-attended` 替代）

> 历史归档：`$ZIZHAN_SRC/out/delivery-20261219-v63-v98-attended/pong-xnu-initial.img`（`2de7f9e1610d…`，[Gate #6 报告](2026-12-19-carbon-delivery-gate6-pass.md)）在人工现场初验暴露展开内屏 90° 方向与下拉手势错乱后已暂停验收并由 Phase 101 + 门禁 #9B 签字的 `delivery-20261220-v67-v101-attended` 正式取代，仅作历史对比留档。

---

## 2026-12-15 Phase 71 归档：`v59` 在场签收套装（🛑 `BLOCKED_BY_OBS15_OBS16` — 禁止再交付人工验证）

> ⚠️ **状态：🛑 `BLOCKED_BY_OBS15_OBS16（禁止再交付人工验证）`**。2026-12-16 23:33 CST 人工实测 `next-fix-1215-v59-cam-attended` 暴露 P0 缺陷 `OBS-15` 与 `OBS-16`；以下 3 份 `v59` 镜像仅作历史记录与复现留档，**严禁再用于交付人工验证**。
>
> 当前历史基线：`v59` 双核（GPU `783e41b16886` / CI `a216c63c6149`，0 新增警告），未终判实验开关默认关闭（`zizhan_outer_native=0`、`zizhan_cam_ife0=0`）；机内 OS 窗口维持实机验真五件套 `fix-phase66-audit-v88-64g`（`OS d8e0f8ff36e5`、`libpong-ui18.dylib 503b6783`）。
>
> **✅ 最终外屏架构定案（[Carbon R9 反汇编取证](../research/2026-12-15-carbon-r9-o2-fullpanel-verdict.md) + Phase 71 `v59` 实机 `5/5` 满贯）**：
> - **日常默认主力维持 `zizhan_outer_native=0`（`OUTER-04/05` `1:1-full` + `DU-209`）**：~85% 有效屏占比、真 Retina `1080×1916` 清晰度、完整触控/软键盘/锁屏与一键 `2:1` 瞬切；
> - **opt-in `zizhan_outer_native=2`（Carbon R8 `DU-812` `dispext0`）保留为已验真原生第二屏**：支持 `UIScreen.screens[1]` + `disableMirroring` 的视频/投屏 App 自动无黑边全屏；Phase 71 `v59` 已彻底根治多折黑边旧 `1:1-full` 残影（`wave-phase71-v59-o2-soak` **5/5 全绿**、全部 15/15 外屏 PNG 上下黑边 `0` 非黑像素、`mode=1:1-full: 0`、`0/12` 红线）；交互式满屏 `dispext0` 扩展桌面已凭 22H374 反汇编证据诚实停放。
>
> **📦 历史 `v59` 离线无定时在场签收套装（🛑 `BLOCKED_BY_OBS15_OBS16 — 禁止再交付人工验证`，显式 `pong_autoreset=0`、`daily-use-regression.py --dry-run` 返回 `rc=2`）**：
> 1. **主力默认基线版（`zizhan_outer_native=0`, `zizhan_cam_ife0=0`）— 🛑 `BLOCKED_BY_OBS15_OBS16（禁止再交付人工验证）`**：
>    - 路径：`$ZIZHAN_SRC/out/next-fix-1215-v59-attended/pong-xnu-initial.img`
>    - SHA-256：`091c08673acb0a5e346e10aa9928e9c69802509d21dfe09d7464a3dc9d5906f1`（ADT `642,236 B`，`cmdline=960 B`）
>    ```bash
>    # BLOCKED_BY_OBS15_OBS16 — 仅历史归档，禁止再交付人工验证
>    ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/../backup/2026-11-21-m3/boot_b.stock.img" \
>      bash "$ZIZHAN_SRC/cycle.sh" \
>      "$ZIZHAN_SRC/out/next-fix-1215-v59-attended/pong-xnu-initial.img" \
>      next-fix-1215-v59-attended 1950
>    ```
> 2. **原 `PARK-02 / OBS-11` 主摄亮场签收专用版（`zizhan_cam_ife0=1`）— 🛑 `BLOCKED_BY_OBS15_OBS16（禁止再交付人工验证）`**：
>    - 路径：`$ZIZHAN_SRC/out/next-fix-1215-v59-cam-attended/pong-xnu-initial.img`
>    - SHA-256：`eaa7c058ba144a04972c8861cdaff2c27021bac6b57bf9e2ac1d1f00a7638a14`（ADT `642,256 B`，`cmdline=960 B`）
>    ```bash
>    # BLOCKED_BY_OBS15_OBS16 — 仅历史归档，禁止再交付人工验证
>    ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/../backup/2026-11-21-m3/boot_b.stock.img" \
>      bash "$ZIZHAN_SRC/cycle.sh" \
>      "$ZIZHAN_SRC/out/next-fix-1215-v59-cam-attended/pong-xnu-initial.img" \
>      next-fix-1215-v59-cam-attended 1950
>    ```
> 3. **原可选体验 O-2 原生第二屏版（`zizhan_outer_native=2`，零残影 `v59`）— 🛑 `BLOCKED_BY_OBS15_OBS16（禁止再交付人工验证）`**：
>    - 路径：`$ZIZHAN_SRC/out/next-fix-1215-v59-o2-attended/pong-xnu-initial.img`
>    - SHA-256：`cd0db999515c47291a3fdc8f3bd5fa7e8024e552342217074f5c730e58df9030`（ADT `642,260 B`，`cmdline=960 B`）
>    ```bash
>    # BLOCKED_BY_OBS15_OBS16 — 仅历史归档，禁止再交付人工验证
>    ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/../backup/2026-11-21-m3/boot_b.stock.img" \
>      bash "$ZIZHAN_SRC/cycle.sh" \
>      "$ZIZHAN_SRC/out/next-fix-1215-v59-o2-attended/pong-xnu-initial.img" \
>      next-fix-1215-v59-o2-attended 1950
>    ```
>
> **✅ 2026-12-14–15 无人实机核心验真一览**：
> - **Wave 2（五件套 `fix-phase66-audit-v88-64g` 装机回读 `PASS` + `OBS-11` `<20 ms` 突破）**：`metal_buf2_seen=true`、**`metal_us_median=16.75 ms`**（稳态 `frame#90..540` 16/16 `<20 ms`）、**`metal_frame1_us=36.89 ms`**（降 29×）、`isp_us_median=9.51 ms`、`562/562` 帧零回退、`PHOTO_EXIF ori=8` 4/4 保存、`hard_failures=[]`、`health_rc=0`、0 崩溃，夜间暗场定级 `DARK_HARDWARE_ONLY`。
> - **Phase 71 `v59` 波次 1（`phase71-v59-o2-silent`，`2a67b800`）**：连续第 `8/8` 次零拔插秒进（`2.771 s`, `kicks=0`），`run-wave-o2-soak.py` **5/5 全绿**（5× 折合 `zc_tag 142→1351` / 触控 `42/42` / `Notes`+`Settings` 往返 / 2× 深睡唤醒 / `0/12` 红线，15/15 外屏 PNG 上下黑边 0 残影、`mode=1:1-full: 0`）。
> - **Phase 71 `v59` 波次 2（`phase71-v59-default-silent`，`db40e393`，默认全关零回归）**：连续第 `9/9` 次零拔插秒进（`2.785 s`, `kicks=0`），**`18/18` 有效截图全绿**（`DU-794..797` `DONE`）、`health_rc=0`、`klog-doctor 0/12` 红线（`objc_uncaught_exc=0`）、`OBS-01 saved=2047` / `fence_saved=309`、`BO 池 1536 MiB peak 960 fell back +0`、`Wi-Fi DHCP direct_fast 2715 ms`、`22.661 s` 一次拉回 Android；收尾已于 `08:53 CST` 干净重启停在 cool idle Android 待命。

1. **（暂停 · `BLOCKED_BY_OBS15_OBS16` / 当前余 `OBS-17`）`PARK-02 / OBS-11` 相机亮场实拍签收**：原 `next-fix-1215-v59-*` 签收剧本已冻结；`OBS-15`/`OBS-16` 已在门禁 #2/#3 与 `v63` Wave B 实机清零，须待唯一剩余 P0 `OBS-17`（C2）根治并在新版 `v63` 候选上**通过独立 Carbon 交付门禁 #4 全绿 `DELIVERY_GATE_PASS`** 后，再按新签收包执行白天自然光三摄实拍与画质验收。
2. **（暂停 · 待新签收包一并拍板）`M4` 离电脑双系统引导菜单落盘决策**：[M4 交付就绪报告](2026-12-12-dualboot-m4-ready.md)（纯内存预演已实证 0 ms 直通原厂 Android `21.54 s`）保持就绪，未获明确授权前严格零分区写入。

---

## 2026-12-12 23:15–23:22 CST 人工在场验收结论与新 P0 缺陷建档

- **23:15–23:22 CST 人工签收 PASS**：
  - [x] **`OBS-06`**（Spotlight 下拉打字闪退）→ **PASS（已修复）**；
  - [x] **`OBS-07`/`OBS-02`**（亮屏黄色蒙屏/滑动发白）→ **PASS（无黄蒙屏）**；
  - [x] **`OBS-08`**（桌面/App 库原版相机图标可见与打开取景）→ **图标/打开 PASS**；
  - [x] **`OBS-03`**（Safari B 站网页加载改善）→ **加载改善**；
  - [x] **方向一（M4 引导菜单）全量预演就绪**：路线 2 倒置 `BootShim` 实机纯内存验证 **0 ms 默认直通 Android（`21.54 s`）**，严格零物理分区写入，见 [M4 交付就绪文档](2026-12-12-dualboot-m4-ready.md)。
- **23:15–23:22 CST 人工活捉新 P0 缺陷（已作为 Phase 52 最高优先级攻坚目标）**：
  - [x] **`OBS-13`（P0 · 已实机真判据闭环 `DONE`）**：**Safari 播放 B 站视频画面静止 + 无声音**——已将 `mediaplaybackd` 纳入 `/pong/init` `PONG_UI_EXTRA_PROCESSES` 并刷入 `fix-phase52-v74-64g`；实机 Safari 直开真实 B 站官方 MV（`bilibili.com`）+ 本地 720p H.264 High（`has_b_frames=2`, 44.1 kHz AAC）全通：**视频连续帧像素剧烈变化（`mv1->mv2 PSNR y=13.56 dB / avg=15.21 dB`，本地 240/240 帧 0 丢帧）+ 音频立体声 PCM 真实非零（`ZIZHAN_AUDIO_DAEMON session=4 PASS has_out=1 nonzero=2653346 max_lr=2786/2833 starved=0`，`audiomxd StartIO -> StopIO write_mix=22279`）**。
  - [x] **`OBS-14`（P0 · 已实机冷启真判据闭环 `DONE`）**：**原生 Bilibili App 播放视频黑屏 + 比例失调强制横屏**——`fix-phase53-v77-64g` 固化 `BFCApplicationDelegate application:supportedInterfaceOrientationsForWindow:` 方向钩子（`delSuppOri orig=0x1a -> ret=0x2` 命中 8 次）+ `AVSampleBufferDisplayLayer` 渲染后，`v41` 冷启实机 `0` 崩溃：`03-bili-play-t1.png` 首页与 `06-bili-play-t4.png` 视频播放页（《小时候是个破坏王》）100% 正立全屏铺满 `1080×958` 彩色高清播放，0 黑边、0 旋转、0 `bili_gl_renderer` 错误、`PSNR=6.10/11.54 dB`、`ZIZHAN_BILI_AUDIO setActive=1 ok=1` + `ZIZHAN_AUDIO_DAEMON` 立体声非零 PCM。
  - [ ] **`OBS-11`（P0 · 性能硬件已实机达标，仅余白天亮场签收 `PARK-02`）**：**原版相机取景清晰度**（2026-12-14 Wave 2 已在 `fix-phase66-audit-v88-64g` 五件套 + `phase66-v56-cam-silent` 实机跑通 `IMX766 RAW10_XL` `isp_us_median=9.51 ms`、`562/562` 帧零回退、`DW9800V` AF、`PHOTO_EXIF ori=8` 4/4 保存，**用户态 Metal `buf2` `metal_us_median=16.75 ms < 20 ms`、首帧 `36.89 ms`（降 29×）、`hard_failures=[]`、`health_rc=0`、0 崩溃**；夜间暗场定级 `DARK_HARDWARE_ONLY`，仅余上方第 1 步白天亮场实拍签收 `PARK-02`，期间默认 `zizhan_cam_ife0=0` 零回归）。
  - [x] **`OBS-12`（P0 · 已实机冷启闭环 `DONE`）**：**原版相机拍照后打不开相册**——`fix-phase52-v74-64g` 冷启实测 `Camera.app` 快门后点击左下角缩略图（`thumb_tap_diff=25.191`）顺滑拉起原生 `Photos.app`（`照片 · 21个项目` + `◀ 相机` 返回面包屑，0 崩溃）。
  - [ ] **`OBS-09` / 方向二（外屏 `1080×2520` 原生化 O-3，`zizhan_outer_native=3`）— 人工实测 `FAIL`（不可用，默认 `zizhan_outer_native=0` 零受影响）**：现场活捉 `O3-FAIL-01..04`，已撤回原乐观结论、PR #6 转 Draft，后续按优先级评估 O-2（`DU-812` 第二原生 `IOMobileFramebuffer` 副屏，3 假设/90 分钟上限），详见 [方向二复盘与 O-2 对比报告](2026-12-12-native-outer-display-verdict.md)。
- **当前最新离线无定时在场镜像（显式 `pong_autoreset=0`，`preflight-cycle rc=2` 强制拒绝无人引导，仅限本人在场手动使用）**：
  1. **主力默认基线版（`zizhan_outer_native=0` 零延迟传统外屏，可用）**：`$ZIZHAN_SRC/out/next-fix-1212-v35-attended/pong-xnu-initial.img`（`3dc873fb3ab09b31…`，ADT `642,236 B`，`cmdline=960 B`）
  2. **⚠️ O-3 实验样本（`ATTENDED FAIL — 不可用，仅留复现`）**：`$ZIZHAN_SRC/out/next-fix-1212-v35-outer-o3-attended/pong-xnu-initial.img`（`04e3ee78901ee084…`，不推荐使用）
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/../backup/2026-11-21-m3/boot_b.stock.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1212-v35-attended/pong-xnu-initial.img" \
    next-fix-1212-v35-attended 1950
  ```

## 2026-12-12（历史归档，已完成 `OBS-01..08` 复验并解锁 PR #5：`next-fix-1212-v26-attended`）

- **2026-12-12 09:46 CST 在场验收已签收与修复状态**：
  - [x] **`PARK-01`（双扬声器 + 听筒 + 音量键 + X 轴震动）已人工签收 `DONE / PASS`**（2026-12-12 09:46 CST）。
  - [x] **`PARK-07`（iCloud / APNs）已拍板维持 `PARKED` 暂放**。
  - [x] **现场活捉 8 项真缺陷（`OBS-01..08`）已全部根治并经 `wave-obs-v26-r3/r4` 静音实机复验 `PASS`（`gpu-v26` `be89a761e37f…` + `fix-obs08-v72-64g` `OS eb24d82baa47`, `UI 23ccfc792d6c`, `init adf924d3a439`，整盘回读 PASS，`0/12` 红线、`defaulton_profile_audit 10/10 + 7/7`、连续 `21/21` 零拔插）**：
    - `OBS-06` Spotlight 下拉打字 9 连 `MPSKernel.mm:60` 闪退已修复（实机拼音输入 0 崩溃）；
    - `OBS-08` 桌面/App 库原版「相机」图标可见性（`libMobileGestalt.dylib 0x12ac` `MGCopyMultipleAnswers` 统一跳板）已实机验真（桌面第 5 页、Dock 与 App 资源库均清晰可见原版「相机」与「Photo Booth」，点击预览正常）；
    - `OBS-07`/`OBS-02` 闪黄蒙屏与滑动发白已实机验真（稳态 120 Hz `pong_vrr=0`、原生 `CoreBrightness` `als_autobright=0`、`0xF0 0xA5 0xA5` 锁键闭合）；
    - `OBS-01` 深睡短按电源不亮与亮屏灰条纹已实机验真（3/3 亮灭屏 `saved=2047`、`wake-120hz sent=9 rc=0`、`suppressed=0`）；
    - `OBS-03` Safari/B 站 71× `OutOfMemory(Device)` 已实机验真（BO 池 `1536 MiB` peak `896 MiB` `fell_back=0`、`0 WebKit.GPU OOM`、B 站封面全彩清晰加载且旧标签已清）；
    - `OBS-04` 在场包强制显式 `pong_autoreset=0`（消除 5 分钟自动重启）与 `OBS-05` 前面板 USB-C 文案已闭环。
- **最新离线无定时在场验收镜像（严禁无人值守启动）**：
  - `$ZIZHAN_SRC/out/next-fix-1212-v26-attended/pong-xnu-initial.img`（`cf47047e7a7ad8d1…`，GPU 核 **`gpu-v26`** `be89a761e37f…`，完整 `642,356 B` ADT，`cmdline=959 B <= 1020 B`，`chosen=179 B`，**显式 `pong_autoreset=0`**，`pong_gpu_pool_mib=1536`，经 `daily-use-regression.py` 强制拒绝 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/../backup/2026-11-21-m3/boot_b.stock.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1212-v26-attended/pong-xnu-initial.img" \
    next-fix-1212-v26-attended 1950
  ```
- **下一次精简 10 分钟在场复验剧本（`PARK-01` 已签收不再重复）**：
  1. **（4 min）复验今日 6 项 P0 体验修复（`OBS-01/02/03/06/07/08`）**：确认桌面直接可见原版「相机」图标；下拉 Spotlight 输入文字不闪退；亮屏/滑动无黄色蒙屏或发白闪烁；熄屏深睡后短按电源键直接清晰亮屏无灰条纹；Safari 刷 B 站加载顺滑无灰块卡顿。
  2. **（4 min）CAM-04 白天实景画质与原版相机录像（`PARK-02`）**：白天开灯打开桌面原版 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」录一段短视频入库，在 `Photos.app` 查看全屏缩放与回放。
  3. **（2 min 可选）扩展物理项**：微信扫码登录态（`PARK-06`）、GNSS 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）、M3 离电脑启动预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall defaulton-main-v70-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-12（历史归档，已完成首轮签收：`PARK-01` PASS、`PARK-07` PARKED、活捉 `OBS-01..08`：`next-fix-1212-v25-attended`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[DU-80 60m 里程碑报告](2026-12-12-du80-soak60-milestone.md)、[100 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md)、[Metal SoftISP 默认化评估](../research/2026-12-11-metal-softisp-default-readiness.md)、[iCloud/APNs 全景调研](../research/2026-12-11-icloud-apns-non-apple-survey.md) 与 [USB-A Fastboot 取证复盘](../research/2026-12-11-usb-fastboot-forensics.md)）**：
  - [x] **开箱默认开启（`gpu-v25` `974b8405…` / `ci-v25` `ae642a3a…` + `defaulton-main-v70-64g` 整盘回读 PASS，`wave-defaulton-main-v25-r1` 零附加功能 boot-args 实机 `klog` 验真）**：`zizhan_sleep=1`（连续 `19.09` 分钟 `<1 W` 深睡 `cpu_off_fail=0`、`zizhan_sleep_wake_s=0`）、`zizhan_chg_ma=1500`（`1450 mA`）、`zizhan_slpi=4 + sensors_all + als_autobright + 40 Hz CoreMotion 陀螺仪`、`zizhan_bt_probe=4`、`zizhan_audio_service=1 + capture=1 + prm=42`（原生静音）、`zizhan_cam_stream=1 + raw10=1 + Metal SoftISP v2`、`pong_vrr=1`（120↔60 Hz 动态刷新率 `to60=3/to120=2/skips=0/errors=0`）、`zizhan_inject_apps=1` 与 `VPU-05` + `U-04 Tier 1` 均无需附加 boot-args 默认开启（保留一键 `=0` 与 `zizhan_daily=0` 回退）。
  - [x] **🏆 `DU-80` 60 分钟满贯长稳实机 `12/12` 全绿 + `wave-vrr10-v24` `10/10` VRR + `wave-phase43-v2-unlocked` 15 应用/三摄连拍全绿 + `18/18 = 100%` 三因子免拔插连胜**。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1212-v25-attended/pong-xnu-initial.img`（`c4678996b125cb2d…`，GPU 核 **`gpu-v25`** `974b8405ecfa…`，**完整 `642,236 B` ADT**，`cmdline=942 B <= 1020 B`，`chosen=163 B`，`dups=[]`，`feat_args=[]` 零多余功能参数；仅保留在场放声与震动门控 `zizhan_audio_attended=1 zizhan_user_present=1 zizhan_amp_lvl=1 zizhan_haptics_dry=0` 与单机校准，**仅离线打包、严禁无人值守启动**，经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1212-v25-attended/pong-xnu-initial.img" \
    next-fix-1212-v25-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-121` / `DU-141` / `DU-144` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库（默认 Metal SoftISP v2，如需对照 CPU SoftISP 可传 `zizhan_cam_metal_isp=0`）；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览，同时主观体验默认开启的 `pong_vrr=1` 120↔60 Hz 流畅度。
  3. **（5 min 可选）扩展物理项与 `PARK-07` 拍板**：微信扫码登录态体验（`PARK-06`）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）、M3 离电脑启动两步零写入 RAM 预演（`PARK-04`），并审阅 [iCloud/APNs 调研](../research/2026-12-11-icloud-apns-non-apple-survey.md) 决定是否启用 `PARK-07` 测试副号路线。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase43-v69-64g --activate` 或 `fix-phase40-v68b-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-12（历史归档，已由上方 `next-fix-1212-v25-attended` 取代：`next-fix-1212-v24-attended`，`gpu-v24` 🏆 `DU-80` 60 分钟满贯 `12/12` PASS、`sleep_trans_max_s=0.139 s` + `fix-phase40-v68b-64g` + 🏆 `100/100` 实机装通 / `90` 款目视渲染 PASS + `12/12` 三因子免拔插）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[DU-80 60m 里程碑报告](2026-12-12-du80-soak60-milestone.md)、[100 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md)、[深睡挂死根因复盘](../research/2026-12-11-sleep-wake-hang-rpmh-disk-sync.md)、[iCloud/APNs 全景调研](../research/2026-12-11-icloud-apns-non-apple-survey.md) 与 [USB-A Fastboot 取证复盘](../research/2026-12-11-usb-fastboot-forensics.md)）**：
  - [x] **🏆 `DU-80` 60 分钟满贯长稳实机 `12/12` 全绿收官（`gpu-v24` `6b56d430a75c…` + `out/phase37-v24-silent` `5f2a648c7620…`，第 11 次连续三因子零拔插 `2.747 s` PASS）**：总时长 `3606.6 s`，**`sleep_trans_max_s=0.139 s`**（较此前 `35,000 ms` `Sleep/Wake hang` 提升 250×），`panic=0`/`watchdog=0`/`pmrd_hang=null`/`thermal_pauses=0`，TSENS 峰值 CPU `49.3 °C` / GPU `52.4 °C`，电压 `4386 -> 4385 mV`（Δ `-1 mV`），`16,704` ZC 帧（`fence/latch_timeouts=0`），`5,654` DCVS 零错，4 张检查点截屏人工目视 PASS，干净重启回 Android（`45.7 s`）。
  - [x] **实机大满贯闭环 `wave-du567-v67`（`fix-phase28-v67-64g` 整盘回读 PASS）**：① **`ZIZHAN_COMPAT_GFXPROBE 6/6 ALL-GREEN`**；② **`ZIZHAN_COMPAT_FULLSMOKE 9/9 ALL-GREEN`**；③ **原生 `Photos.app` `DU-121` 20 秒全屏放大与 `DU-144` 双轨 `.mov` 流畅循环播放 0 崩溃**；④ **🏆 `100/100`（100%）第三方应用实机装通 / `90` 款目视截屏渲染 `DEVICE_RENDER_PASS` + `DU-150` 40 Hz 陀螺仪直通 `CoreMotion` + E1 8/8 云守护进程实机 0 崩溃（`DU-659`）**。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1212-v24-attended/pong-xnu-initial.img`（`f127297abb09…`，GPU 核 **`gpu-v24`** `6b56d430a75c…`，**完整 `642,576 B` ADT**，`cmdline=942 B <= 1020 B`，`dups=[]`，`chosen=399 B <= 1020 B`，含 `DU-628` `sysctl EAGAIN->EBUSY` 根治 + `0058` + `DU-616` RPMh 深睡降频后移 + `thid_should_crash=0` + `0055` + `0056` + `0057` + Carbon R3（默认 `ife0=0`）+ `DU-51` + `DU-155` + `DU-297`/`DU-359` + `KindHeavy` `Photos 256 MiB` + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1212-v24-attended/pong-xnu-initial.img" \
    next-fix-1212-v24-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 654 项均已无人实机/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-121` / `DU-141` / `DU-144` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项与 `PARK-07` 拍板**：微信扫码登录态体验（`PARK-06`）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）、M3 离电脑启动两步零写入 RAM 预演（`PARK-04`），并审阅 [iCloud/APNs 调研](../research/2026-12-11-icloud-apns-non-apple-survey.md) 决定是否启用 `PARK-07` 测试副号路线。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase24-v66-64g --activate` 或 `fix-phase17-v64-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11（历史归档，已由上方 `next-fix-1212-v24-attended` 取代：`next-fix-1211-v22-attended`，`gpu-v22` + `fix-phase28-v67-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[100 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md)、[图形栈真因复盘](../research/2026-12-11-photos-gpu-window-oom-and-85apps.md) 与 [USB-A Fastboot 取证复盘](../research/2026-12-11-usb-fastboot-forensics.md)）**：
  - [x] **`gpu-v22`（`4dafe09cae96…`）/`ci-v22`（`765e1102a3a6…`）落地 `DU-616` 关键内核稳定修复**：在 `DU-80` 60m 首跑实机取证（`8/8` 免拔插 PASS）中精准捕获重脏页下 `ZizhanStandbyRpmh` 息屏压低 DDR/SNOC/CX/MX 阻塞 `disk_sync_callout` 触发 `Sleep/Wake hang @IOPMrootDomain.cpp:12948` 的真因，改为 `WILL_SLEEP` 提速回全带宽、于 `ArmDTPlatform::sleepKernel()` 落盘后压入 `<1 W` 深睡低谷（主机 1000 步模糊 + 四大主机套件 + 双核全绿，同步备齐静音 `out/phase32-v22-silent`）。
  - [x] **实机大满贯闭环 `wave-du567-v67`（`fix-phase28-v67-64g` 整盘回读 PASS）**：① **`ZIZHAN_COMPAT_GFXPROBE 6/6 ALL-GREEN`**；② **`ZIZHAN_COMPAT_FULLSMOKE 9/9 ALL-GREEN`**；③ **原生 `Photos.app` `DU-121` 20 秒全屏放大与 `DU-144` 双轨 `.mov` 流畅循环播放 0 崩溃**；④ **🏆 `100/100`（100%）第三方应用实机装通 / `90` 款目视截屏渲染 `DEVICE_RENDER_PASS` + `DU-150` 40 Hz 陀螺仪直通 `CoreMotion`**。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v22-attended/pong-xnu-initial.img`（`c846ca8ae2de…`，GPU 核 **`gpu-v22`** `4dafe09cae96…`，**完整 `642,576 B` ADT**，`cmdline=962 B <= 1020 B`，`dups=[]`，`chosen=398 B <= 1020 B`，含 `DU-616` RPMh 深睡降频后移 + `thid_should_crash=0` + `0055` + `0056` + `0057` + Carbon R3（默认 `ife0=0`）+ `DU-51` + `DU-155` + `DU-297`/`DU-359` + `KindHeavy` `Photos 256 MiB` + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v22-attended/pong-xnu-initial.img" \
    next-fix-1211-v22-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 555+ 项均已无人实机/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-121` / `DU-141` / `DU-144` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase24-v66-64g --activate` 或 `fix-phase17-v64-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11（历史归档，已由上方 `next-fix-1211-v22-attended` 取代：`next-fix-1211-v21-attended`，`gpu-v21` + `fix-phase28-v67-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[100 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md)、[图形栈真因复盘](../research/2026-12-11-photos-gpu-window-oom-and-85apps.md) 与 [USB-A Fastboot 取证复盘](../research/2026-12-11-usb-fastboot-forensics.md)）**：
  - [x] **实机大满贯闭环 `wave-du567-v67`（`gpu-v21` `79443044…` / `ci-v21` `cdd51b12…` + `fix-phase28-v67-64g` 整盘回读 PASS，`usb-attach-kwhwmikl.json PASS` 达成 `7/7 = 100%` 三因子零拔插）**：① **`ZIZHAN_COMPAT_GFXPROBE 6/6 ALL-GREEN`**（`applegpu_g9p` + `mtl_workset_bytes=268,435,456` + `4 GiB maxBuf` + `UMA=true` + `32 KiB` + `iosurface_21504x1_l008=true`）；② **`ZIZHAN_COMPAT_FULLSMOKE 9/9 ALL-GREEN`**；③ **原生 `Photos.app` `DU-121` 20 秒全屏放大（`klog` 实锤 `DU-565` 精准拦截 `MPSCNNPoolingMax -> nil`, `mps_assert_abort_count=0`, `slot 3 256 MiB`, `metal_oom=0`）与 `DU-144` 原版相机双轨 `.mov` 流畅循环播放全通 0 崩溃**；④ **Carbon 第 3 轮 `DU-14` `IMX766` 首度点亮 `RUP_DONE=1` + `fifo=0x1` + `cur_addr=0x9f5400xx` DMA 启动**（默认 `ife0=0` 零回归）。
  - [x] **🏆 `100/100`（100%）第三方应用实机装通 / `90` 款目视截屏渲染 `DEVICE_RENDER_PASS` + `DU-150` 40 Hz 陀螺仪直通 `CoreMotion`**（机内 OS 窗口 **`fix-phase28-v67-64g`** 整盘 SHA-256 回读 PASS，`OS 686f5bd2de1d`，`libpong-ui18.dylib 1d76e229fb324f33…`）。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v21-attended/pong-xnu-initial.img`（`96e5b9110fc6…`，GPU 核 **`gpu-v21`** `79443044b431…`，**完整 `642,576 B` ADT**，`cmdline=942 B <= 1020 B`，`dups=[]`，`chosen=398 B <= 1020 B`，含 `thid_should_crash=0` + `0055` + `0056` + `0057` + Carbon R3 `af957b8`（默认 `ife0=0` 零回归）+ `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-297`/`DU-359` SLPI 保护 + `KindHeavy` `Photos 256 MiB` 窗口 + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v21-attended/pong-xnu-initial.img" \
    next-fix-1211-v21-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 540+ 项均已无人实机/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-121` / `DU-141` / `DU-144` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase24-v66-64g --activate` 或 `fix-phase17-v64-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11（历史归档，已由上方 `next-fix-1211-v21-attended` 取代：`next-fix-1211-v20-attended`，`gpu-v20` + `fix-phase28-v67-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[100 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md)、[图形栈真因复盘](../research/2026-12-11-photos-gpu-window-oom-and-85apps.md) 与 [USB-A Fastboot 取证复盘](../research/2026-12-11-usb-fastboot-forensics.md)）**：
  - [x] **实机捕获图形栈与 Photos 根因全部根治入盘（`gpu-v20` `84f97c91…` / `ci-v20` `c483739f…` 双核 + `fix-phase28-v67-64g` 整盘回读 PASS）**：① `ZizhanGpuWindows KindHeavy` 实机保障 `Photos` 固定 `slot 3 256 MiB`（`peak 149/256 MiB`, 0 OOM）；② XNU `0057-zizhan-minisurf-1d-width.patch` 实机 `ZIZHAN_COMPAT_GFXPROBE` 证 `iosurface_21504x1_l008=true`；③ `DU-565` 全局 `MPSKernel initWithDevice:`/`initWithCoder:device:` 守卫根治 `Photos` 全屏缩放 12.04 s `MPSKernel.mm:60 SIGABRT`；④ `DU-491`/`DU-511`/`DU-566` 补齐全局 `MTLDevice` `applegpu_g9p` + `class_addMethod 256 MiB` `workingSet` + `4 GiB maxBuf` + `UMA=YES` + `32 KiB` 共享内存；⑤ `DU-561` 补齐 Keychain `inet`/`klbl`/`kcls` 与组合 `v_PersistentRef`。
  - [x] **🏆 `100/100`（100%）第三方应用实机装通 / `90` 款目视截屏渲染 `DEVICE_RENDER_PASS` + `ZIZHAN_COMPAT_FULLSMOKE 9/9 ALL-GREEN` + `DU-150` 40 Hz 陀螺仪直通 `CoreMotion`**（机内 OS 窗口 **`fix-phase28-v67-64g`** 整盘 SHA-256 回读 PASS，`OS 686f5bd2de1d`，`libpong-ui18.dylib 1d76e229fb324f33…`；三因子零拔插实证 **`6/6 = 100%` PASS** vs `0/3` FAIL）。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v20-attended/pong-xnu-initial.img`（`a8995decc5c4…`，GPU 核 **`gpu-v20`** `84f97c91d63f…`，**完整 `642,576 B` ADT**，`cmdline=942 B <= 1020 B`，`dups=[]`，`chosen=398 B <= 1020 B`，含 `thid_should_crash=0` + `0055` + `0056` + `0057` + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-297`/`DU-359` SLPI 保护 + `KindHeavy` `Photos 256 MiB` 窗口 + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v20-attended/pong-xnu-initial.img" \
    next-fix-1211-v20-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 455+ 项均已无人实机/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-141` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase17-v64-64g --activate` 或 `fix-phase16-v63-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11（历史归档，已由上方 `next-fix-1211-v20-attended` 取代：`next-fix-1211-v19-attended`，`gpu-v19` + `fix-phase17-v64-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[85 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md) 与 [USB-A Fastboot 取证复盘](../research/2026-12-11-usb-fastboot-forensics.md)）**：
  - [x] **第 2 次免拔插冷静窗实机闭环 `DU-371`（`usb-attach-q2svk2xj.json PASS` + `klog 1.98 MiB`）**：44.4 分钟静置零重负载 ADB 后单次 `pre_reset_dwc3_direct` 免拔插直入 Fastboot；一次性将第 15–17 批 **15/15 款纯原生 IPA 全部装通（累计 81 款实机已装 / 65 款目视渲染 `DEVICE_RENDER_PASS`）**，原版 `Camera.app` 实机 `REC 5.6s · 1x 主摄 · 65 帧` 稳定录制，并在实机 klog 中精准捕获多任务后 `Photos.app` 落入 `slot 21` `64 MiB` 触发 `OutOfMemory(Device)` 的真实 GPU 窗口根因。
  - [x] **已刷入机内 OS 窗口 `fix-phase17-v64-64g`（`DU-372`）**：仅经 ADB `os-trial-edit.py` 增量 `5/102` 分块（OS `ce740bba6ec0`，`libpong-ui18.dylib` `a3ade30dad41…`，整盘 SHA-256 回读 `PASS`），含 `DU-354`/`DU-373` `zizhan-keychain18.h` 非 plist 过滤与 `kSecMatchLimitAll` 数组返回、`DU-358` 录像内存告警停录、`DU-376` `boot_snapshot18.c` 空指针守卫、`DU-377` Metal SoftISP 增益钳位与 `zizhan-debugd18.h` `SO_NOSIGPIPE` 套接字防护。
  - [x] **`gpu-v19`（`963d3a74661d…`）/`ci-v19`（`585bcb18041f…`）最新双核编过**：在 `drivers/PongAdreno/submit/ZizhanGpuWindows.h` 新增 `KindHeavy` 专槽（保障 `Photos`/`MobileSlideShow`/`Maps` 在 18 应用多任务后仍固定分配 `slot 3` `256 MiB`），同步离线打包 `out/phase18-v19-silent`（`44c7e6fe7e3f…`，`cmdline=961 B`, `ADT=642,556 B`, `dups=[]`, 100% 静音 `rc=0`）与下方在场验收包。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v19-attended/pong-xnu-initial.img`（`84bfff18212e…`，GPU 核 **`gpu-v19`** `963d3a74661d…`，**完整 `642,576 B` ADT**，`cmdline=942 B <= 1020 B`，`dups=[]`，`chosen=398 B <= 1020 B`，含 `thid_should_crash=0` + `0055` + `0056` + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-297`/`DU-359` SLPI 保护 + `KindHeavy` `Photos 256 MiB` 窗口 + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v19-attended/pong-xnu-initial.img" \
    next-fix-1211-v19-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 355+ 项均已无人实机/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-141` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase16-v63-64g --activate` 或 `fix-phase15-v62-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11（历史归档，已由上方 `next-fix-1211-v19-attended` 取代：`next-fix-1211-v18-attended`，`gpu-v18` + `fix-phase16-v63-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[80 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md) 与 [USB-A Fastboot 取证复盘](../research/2026-12-11-usb-fastboot-forensics.md)）**：
  - [x] **零物理拔插 Fastboot 突破 + `combo-bc` 实机满贯验收（`klog 481bb21d…` + `ace247b7…`，`12/12` 零容忍红线 = 0）**：长冷静窗下 `lan_pre_reset_dwc3` + `lan_reboot_bootloader` + `1× usbkick` 在 `3.1 s` 内无拔插恢复 `product: zizhan`；单次静音引导一举实机闭环 **`DU-146..154`**、**`DU-174`**（50 MiB SHA-256 `21.6 s`）与 **Wave C 新装 30/34 款纯原生开源 App**，叠加第 15–16 批 10 款预检就绪包，生态矩阵正式突破 **80 款（66 已安装 / 57 目视渲染 PASS）**！
  - [x] **已刷入机内 OS 窗口 `fix-phase16-v63-64g`**（仅经 ADB `os-trial-edit.py` 增量 `6/102` 分块，OS `10c32483a973`，`libpong-ui18.dylib` `cc8f2453bf78…`，整盘 SHA-256 回读 `PASS`）：含 `DU-318` 缓冲区修复、`.framework cd_ident` 对齐、`DU-338` 未展开宏清洗、`SIGPIPE` 忽略与 `DU-341` 录像切镜安全停录；Phase 17 源码新增 `DU-354` Keychain 非 plist 过滤 / `kSecMatchLimitAll` 数组返回、`DU-355` `${...}` 宏清洗、`DU-358` 内存告警停录与 `DU-363` 音频 HAL 空指针保护（待长冷静窗实机波次后再刷 `fix-phase17-v64-64g`）。
  - [x] **`gpu-v18`（`5375f4de216c…`）/`ci-v18`（`dd6e81b2cec9…`）最新双核编过**：合入 `DU-359` `ZizhanSlpiSensors.h` `milli_from_f32` `e==20` 单调钳位与 `step_autobright` 时钟回拨防卡死真实修复；同步离线打包 `out/phase17-v18-silent`（`dfb4b72a6374…`，`cmdline=961 B`, `ADT=642,556 B`, `dups=[]`, 100% 静音）与下方在场验收包。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v18-attended/pong-xnu-initial.img`（`718be938118d…`，GPU 核 **`gpu-v18`** `5375f4de216c…`，**完整 `642,576 B` ADT**，`cmdline=942 B <= 1020 B`，`dups=[]`，`chosen=399 B <= 1020 B`，含 `thid_should_crash=0` + `0055` + `0056` + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-297`/`DU-359` SLPI 时钟回拨与单调保护 + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v18-attended/pong-xnu-initial.img" \
    next-fix-1211-v18-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 335+ 项均已无人实机/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-141` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase15-v62-64g --activate` 或 `fix-phase12-v61-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11（历史归档，已由上方 `next-fix-1211-v17-attended` 取代：`next-fix-1211-v16-attended`，`gpu-v16` + `fix-phase10-v60-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[50 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[主力机就绪报告](../DAILY-USE-READINESS-SUMMARY.zh.md) 与 [12-11 记录](2026-12-11-carbon-r2-and-phase6.md)）**：
  - [x] **已刷入并实机验真机内 OS 窗口 `fix-phase10-v60-64g`**（仅经 ADB `os-trial-edit.py` 增量 `5/102` 分块，OS `a09eea5663cf`，`libpong-ui18.dylib` `c44b430d8e80…`，整盘 SHA-256 回读 `PASS`）：Wave A 100% 静音实机（`klog 794ec6d9…`）已闭环实证 **原版 `Camera.app` 零 VPU 录出 `13.13 MiB` 双轨 MJPEG+48 kHz LPCM `.mov`（41 帧 + 207,055 音频样本，`drift_ms=67`，含 `DU-213` 四向 `tkhd` 旋转矩阵）+ 5 张照片直入 `Photos`**（`DU-141`/`DU-169`）、`ZizhanCompatSuite` 视频入库 `photos_ok=1`（`DU-35`）、`fullsmoke 9/9`（`DU-190`）、`bleprobe`/`cjkfont`/`docuhash 4 MiB`（`DU-219`）与 `Photos` 5/5 VisionKit+MPS + 2/2 MTLDevice 守卫 0 崩溃；**累计 50 款用户 App 矩阵（36 款实机已装 / 31 款渲染 PASS + 第 8/9/10 批 14 款纯原生预检就绪）**。
  - [x] **`gpu-v16`（`eac5927f1f2c…`）/`ci-v16`（`d319b1ec8ae2…`）双核与 Phase 10 25/25 全绿收官（总台账 `200/250 DONE + 2 PARKED`）**：合入显示/VRR/低亮 ALS/外屏几何守卫（`DU-206..210`）、音频 `dry=1` 静音锁/蓝牙 IBS 重同步/VPU-05 畸形码流模糊/RTC 唤醒对齐（`DU-211..215`）、10 GB Jetsam 审计/运维降级单测/分层局域网自救/`--mode waves` 分波剧本（`DU-221..229`），三大全量主机套件 + `static-audit-shorten` 45/45 + `repo-hygiene` 3/3 全绿。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v16-attended/pong-xnu-initial.img`（`30e735ea368e…`，GPU 核 **`gpu-v16`** `eac5927f1f2c…`，**完整 `642,576 B` ADT**，`cmdline=943 B <= 1020 B`，`chosen=398 B <= 1020 B`，含 `thid_should_crash=0` + `0055` + `0056` + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-206..208` 霍尔/VRR/低亮加固 + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v16-attended/pong-xnu-initial.img" \
    next-fix-1211-v16-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 200 项均已无人实机/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-141` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase9-v59-64g --activate` 或 `fix-phase8-v58-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11 早（历史归档，已由上方 `next-fix-1211-v16-attended` 取代：`next-fix-1211-v15-attended`，`gpu-v15` + `fix-phase9-v59-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[45 款 App 兼容矩阵](../APP-COMPAT-MATRIX.zh.md)、[12-11 记录](2026-12-11-carbon-r2-and-phase6.md) 与 [12-10 全日闭环记录](2026-12-10-daily-use-sideload-apps.md)）**：
  - [x] **已刷入机内 OS 窗口 `fix-phase9-v59-64g`**（仅经 ADB `os-trial-edit.py` 增量 `7/102` 分块，OS `4d4172062660`，`libpong-ui18.dylib` `a1f6aaf548a5…`，`ZizhanInstaller-16k.ipa` `0e7271f6…`，`ZizhanCompatSuite-16k.ipa` `e2745c7e…`，整盘 SHA-256 回读 `PASS`）：集成 `DU-181`/`DU-183` 原版相机双轨 MJPEG+48 kHz LPCM 零 VPU 录制与 `<512 MiB` 磁盘/60 s 分段保护、`DU-188`/`DU-189` `ZizhanInstaller` FAT64 保留双 entitlements + `:8088` 磁盘余量/互斥锁/JSON 错误码、`DU-190` `zizhancompat://fullsmoke` 9 项一键冒烟、`DU-121` Photos VisionKit/MPS 守卫、`DU-150` opt-in `zizhan_hid_gyro_mag=1`；**累计 45 款用户 App 矩阵（36 款已实机安装 / 31 款渲染 PASS + 第 8/9 批 9 款纯原生预检 `READY_FOR_DEVICE`）**。
  - [x] **`gpu-v15`（`999958887fa6…`）/`ci-v15`（`1a80ae173295…`）双核与 Phase 9 25/25 项纯主机深化全绿（总台账 `172/205 DONE + 3 PARKED`）**：覆盖 1000 轮睡眠/取消形式化模糊测试、DHCP T1/T2 异常恢复、26 槽位 GPU 并发压测、温控滞回/充电限流、5 场景 Metal GPU SoftISP 基准（`maxC=0.0000`）、45 目标 `-Wshorten-64-to-32` 静态零警告门禁、XNU `0001..0056` 审计、`crash-triage` 6 类归因与历史 klog 趋势汇总。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v15-attended/pong-xnu-initial.img`（`60caedb3ec24…`，GPU 核 **`gpu-v15`** `999958887fa6…`，**完整 `642,576 B` ADT**，`cmdline=943 B <= 1020 B`，`chosen=399 B <= 1020 B`，含 `thid_should_crash=0` + `0055` + `0056` + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-73` 真电量 + Metal SoftISP v2 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v15-attended/pong-xnu-initial.img" \
    next-fix-1211-v15-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 172 项均已无人自动化/主机门禁验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机双轨录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-141` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase8-v58-64g --activate` 或 `fix-phase7-v57-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11 早（历史归档，已由上方 `next-fix-1211-v15-attended` 取代：`next-fix-1211-v14-attended`，`gpu-v14` + `fix-phase7-v57-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[12-11 记录](2026-12-11-carbon-r2-and-phase6.md) 与 [12-10 全日闭环记录](2026-12-10-daily-use-sideload-apps.md)）**：
  - [x] **已刷入机内 OS 窗口 `fix-phase7-v57-64g`**（OS `779bc8566353`，`libpong-ui18.dylib` `b3e379c5e4c2…`，整盘回读 `PASS`）：包含 Carbon 第 2 轮 **`DU-08` 原生 `Photos.app` `_MTLDevice` limits 补丁** + **`DU-121` 4 处 VisionKit/MPSCNNPoolingMax 守卫**（连续 3 次静音启动 `0` `MobileSlideShow` 崩溃、`0` `MPSCNNPoolingMax`）、**`DU-141` 原版 `Camera.app` 拍照/录像切换与零 VPU `sw-mjpeg-passthrough` 录制**、`DU-150` opt-in `zizhan_hid_gyro_mag=1` 陀螺仪/磁力计虚拟 HID 桥（默认关闭零风险）、`installd stype=1`、流式 4K 重签 XML+DER 双 entitlements、`cd_ident != bundle_id` 对齐、`DU-60` 覆盖升级保数据、`thid_should_crash=0`、`Maps` 0 崩溃与 10 GB RAM Jetsam 扩容；**实机已装 36 款用户 App（含 5/5 中文商业 App 与 27 款开源原生实用工具），31 款冷启渲染 PASS**。
  - [x] **`gpu-v14`（`9f4e1549…`）全场景无人长稳闭环**：
    - **`DU-155` `ZizhanAutosleepGuard` 睡眠高频竞态防护**：保持正常息屏精确 `4 s` `<1 W` 深睡的同时，为相机/VPU/音频 `busy 1->0` 退出增加 `4 s` 冷静窗（`zizhan_autosleep_post_busy_s`），两轮静音实机验证 `15,002 ms` 真深睡 `cpu_off_fail=0`、`0` panic；
    - **`DU-88` 30 分钟纯息屏待机 10/10 PASS**：累计深睡 `1,800,020 ms`（30 分钟总漂移仅 **`+20 ms` / `11 ppm`**）、`spurious=0`、`cpu_off_fail=0`、掉压仅 **`1 mV`（`4381 -> 4380 mV`）**、0 崩溃；
    - **`DU-51`/`DU-43` 30.2 分钟混合压测 + `DU-87` 20.5 分钟高 GPU 温升压测 + `DU-132`/`DU-133` 3/3 轮 Wi-Fi/相机/PPSSPP/深睡热循环 + `DU-84` 5/5 连续冷启 + `DU-128` 5/5 折叠合盖与合盖深睡**：全部 `0/12` 红线、0 崩溃、0 限频；
    - **Carbon 第 1 轮 XNU `0055`（3P 容器 IPC/EXC_GUARD 策略）实机验真**：根治微信 70.25 s `kGUARD_EXC_MOD_REFS` 强杀，25 款三方 App 巡检 `ipc_3p_guard_fatal=0`；`VPU-05` 1080p H.264/HEVC 零拷贝硬解全场景零回归（`zc_frames=169`, `quarantine=0`）。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-v14-attended/pong-xnu-initial.img`（`de22308715a1…`，GPU 核 **`gpu-v14`** `9f4e1549…`，**完整 `642,532 B` ADT**，`cmdline=973 B <= 1020 B`，`chosen=356 B <= 1020 B`，含 `pong_vrr=1` + `thid_should_crash=0` + `0055` + `0056` + `DU-51` 睡眠降频后移 + `DU-155` `ZizhanAutosleepGuard` + `DU-73` 真电量 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**，且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-v14-attended/pong-xnu-initial.img" \
    next-fix-1211-v14-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 138+ 项均已无人自动化验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原版相机录像、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-141` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` 拍照并切「录像」模式录一段短视频入库；打开原版桌面 `Photos.app` 查看刚拍照片/视频与全屏缩放浏览；滑动主屏/Safari 确认 `pong_vrr=1` 120↔60 Hz 切档顺滑无闪烁。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-photos-vk-v56-64g --activate` 或 `fix-carbon-r2-v55-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-11 早（历史归档，已由上方 `next-fix-1211-v14-attended` 取代：`next-fix-1211-attended`，`gpu-v13b` + `fix-carbon-r2-v55-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md)、[12-11 记录](2026-12-11-carbon-r2-and-phase6.md) 与 [12-10 全日闭环记录](2026-12-10-daily-use-sideload-apps.md)）**：
  - [x] **已刷入机内 OS 窗口 `fix-carbon-r2-v55-64g`**（OS `966b8410a4b4`，`libpong-ui18.dylib` `61716e9686f9…`，整盘回读 `PASS`）：集成 Carbon 第 2 轮 **`DU-08` 原生 `Photos.app` `_MTLDevice` limits 补丁**（实机零崩溃渲染图库网格与单图全屏浏览，`maxTex2D=16384x16384`，`0/12` 红线）、`installd stype=1`、流式 4K 重签 XML+DER 双 entitlements、`cd_ident != bundle_id` 对齐、`DU-60` 覆盖升级保数据、`thid_should_crash=0`、`Maps` 0 崩溃与 10 GB RAM Jetsam 扩容；**实机已装 32 款用户 App（含 5/5 中文商业 App 与 23 款开源原生实用工具），28/28 原生与混合应用冷启渲染 PASS**（4 款 Flutter 3.29+ Impeller 边界见 `DU-109`）。
  - [x] **`gpu-v13b`（`947eb30e…`）+ `gpu-v12` 全场景无人长稳闭环**：
    - **`DU-88` 30 分钟纯息屏待机 10/10 PASS**：累计深睡 `1,800,020 ms`（30 分钟总漂移仅 **`+20 ms` / `11 ppm`**）、`spurious=0`、`cpu_off_fail=0`、CPU 离线 `22/22`、掉压仅 **`1 mV`（`4381 -> 4380 mV`）**、0 崩溃；
    - **`DU-51`/`DU-43` 30.2 分钟混合压测 + `DU-87` 20.5 分钟高 GPU 温升压测 + `DU-84` 5/5 连续冷启（100%）+ `DU-128` 5/5 折叠合盖与合盖深睡**：全部 `0/12` 红线、0 崩溃、0 限频；
    - **Carbon 第 1 轮 XNU `0055`（3P 容器 IPC/EXC_GUARD 策略）实机验真**：根治微信 70.25 s `kGUARD_EXC_MOD_REFS` 强杀，存活 >9 分钟；`VPU-05` 1080p H.264/HEVC 零拷贝硬解全场景零回归（`zc_frames=169`, `quarantine=0`）。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1211-attended/pong-xnu-initial.img`（`9cb070520c61…`，GPU 核 **`gpu-v13b`** `947eb30e…`，**完整 `642,536 B` ADT**，`cmdline=986 B <= 1020 B`，`chosen=357 B <= 1020 B`，含 `pong_vrr=1` + `thid_should_crash=0` + `0055` + `0056` + `DU-51` 睡眠降频后移 + `DU-73` 真电量 + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1211-attended/pong-xnu-initial.img" \
    next-fix-1211-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余 124+ 项均已无人自动化验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质、原生 `Photos.app` 与 VRR 观感（`PARK-02` / `DU-08` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` + 快门保存；打开原版桌面 `Photos.app` 查看刚拍照片与全屏大图浏览；滑动主屏/Safari 确认 `pong_vrr=1` 120↔60 Hz 切档顺滑无闪烁。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-phase3-v54-64g --activate` 或 `fix-photos-v53-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-10 晚（历史归档，已由上方 `next-fix-1211-attended` 取代：`next-fix-1210-attended`，`gpu-v12` + `fix-phase3-v54-64g`）

- **最新状态（见 [日常使用总台账](DAILY_USE_BACKLOG.md) 与 [12-10 全日闭环记录](2026-12-10-daily-use-sideload-apps.md)）**：
  - [x] **已刷入机内 OS 窗口 `fix-phase3-v54-64g`**（OS `b484638fa02a`，UI `5d249e01cec3…`，整盘回读 `PASS`）：包含 `installd stype=1`、流式 4K 重签保留 XML+DER 双 entitlements、`DU-59` `cd_ident != bundle_id` 自动对齐重签、`DU-60` 覆盖升级保数据（`lsInstallType=2` + APFS 克隆保护）、`thid_should_crash=0`、`Maps` 0 崩溃、`DU-52` 10 GB RAM Jetsam 扩容及最新 `ZizhanInstaller` v2/`:8088` 与 `ZizhanCompatSuite` Phase 3；**5 款中文商业 App（`Kumone` / `Bilibili` / `小红书` / `SenPlayer` / `微信`）+ 12 款开源无登录工具 App（`Aidoku` / `Feather` / `PPSSPP` / `iSH` / `Yattee` / `Paperback` / `iTorrent` / `Delta` / `LiveContainer` / `Sulfur` / `Streamyfin` / `Hiddify`）等共 20 款用户 App 实机装通 0 崩溃**。
  - [x] **`gpu-v12` 30.2 分钟全量长稳压测 `PASS`（`0/12` 红线）**：在 `PongCpuPolicy.h`/`ZizhanSleep.h` 将 CPU/L3 睡眠降频后移至 `boardPrepare()` 根治重脏页 `IOPMrootDomain` 30 s 挂起，并新增 XNU `0056` ramoops 无害刷屏节流（`lskdd` `44.4% -> 5` 行）与 `DU-73` 真电量 `100% charging=0`；实机 6/6 轮 30.2 分钟（`1,815.8 s`）`ZC 8,759` 帧、`live CP 9,712/9,712`、`118/118` Wi-Fi 心跳（`0` 失联、`DHCP ack=2,695 ms`、`lost-discover=0`）、TSENS 峰值 CPU `55.6 °C`/GPU `52.8 °C`（`0/0` 限频）、`0` 崩溃、`0/12` 红线。
  - [x] **Carbon 第 1 轮 XNU `0055`（第三方容器原生 3P IPC/EXC_GUARD 策略）实机验真**：实机命中并拦下微信 `Pong UI guard: WeChat[449] reason=0x200000 fatal=0` + 4 层 FP 栈回溯，彻底根治原 70.25 s `kGUARD_EXC_MOD_REFS` 强杀，进程持续存活 >9 分钟 0 强杀（保留 `zizhan_3p_ipc_policy=0` 一键回退）。
  - [x] **Adreno 26 槽位并发扩容 + `U-04 Tier 2` (`10,207 MiB`) + Metal Compute SoftISP v2 20× 切镜头长稳通过**：`NativeAdrenoMaxClients` `16 -> 26`，14/14 App 并发驻留与 `zizhan_mem_tier=2` 共存 `0` 黑屏、`0` 槽位拒绝；Adreno 730 Metal SoftISP v2 双 Pass 连续 750+ 帧（20× 三摄切换 + 3 连拍，暗室 `C=0.074`，`METAL_ERRS=0`；默认仍保持 CPU SoftISP v2，可在场对比 `zizhan_cam_raw10=1`）。
  - [x] **全面日用与系统生态实机验证**：外屏合盖深睡展开 / 5 款原生生产力 App / `Files` 本地文件夹+ZIP 解压 / `Safari` HTML+PDF / 12 KB+图片富剪贴板 / `TCC.db` 跨冷重启持久化（`cam=3 loc=3 notif=1`）/ 控制中心亮度与背光 DCS 回读 / 10 分钟轻日用温升画像（CPU 54.8 °C 0 限频）/ 备忘录中文拼音选词上屏 / VPU-05 11 阶段 + 4K 软解回退 / `DU-55` 回退链自检全绿。
- **最新在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1210-attended/pong-xnu-initial.img`（`a3dfa26a1e79…`，GPU 核 `gpu-v12` `a0d3d567…` 含 `0055` + `0056` + `DU-51` 睡眠降频后移 + `DU-73` 真电量，`cmdline=935 B <= 1020 B`，`chosen=369 B`，`pong_vrr=1` + `thid_should_crash=0` + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1210-attended/pong-xnu-initial.img" \
    next-fix-1210-attended 1950
  ```
- **精简 15 分钟在场主观/物理签收剧本（其余均已无人自动化验真）**：
  1. **（5 min）M1 音频与触感主观签收（`PARK-01`）**：Safari 播 B 站带声视频核验外放实声与实体音量键；打开「兼容套件验证」依次点 `顶部听筒试音` → `双扬外放试音`（贴近底扬 `0x42` 确认响亮立体声）→ `X轴清脆震动`。
  2. **（5 min）CAM-04 白天实景画质与 VRR 观感（`PARK-02` / `DU-53`）**：白天开灯打开原版桌面 `Camera.app` 切 `0.6x / 1x / 前置` + 快门保存并看左下角缩略图；顺手滑动主屏/Safari 确认 `pong_vrr=1` 120↔60 Hz 切档人眼顺滑无闪烁。
  3. **（5 min 可选）扩展物理项**：微信扫码登录态体验（`PARK-06`，`0055` 已消除 70.25 s 闪退）、GNSS-01 室外搜星（`PARK-03`）、蓝牙耳机手工配对（`PARK-05`）与 M3 离电脑启动两步零写入 RAM 预演（`PARK-04`）。
- **回退**：OS 窗口回退用 `os-trial-edit.py --reinstall fix-photos-v53-64g --activate` 或 `fix-du34-photos-v51-64g --activate`（回退根卷 `/data/hackios/root.img` 全程保护）。

## 2026-12-08 晚（历史归档，已由上方 `next-fix-1210-attended` 取代）

- **最新状态（见 [12-08 晚专项记录](2026-12-08-appsmoke-vrr-daily02-vpuenc.md) 与 [12-07/12-08 记录](2026-12-07-fix-video-spk-cam-stockcam.md)）**：
  - [x] **外屏合盖/电源键/桌面交互（`OUTER-04` / `OUTER-05`）**：**已于 2026-12-07 在场签收 PASS**（“外屏没什么问题了”）。
  - [x] **Wi-Fi 吞吐加速 + DHCP 直连（无人实机已验）**：4 MiB LAN 测速稳定 **`17.62–21.14 Mbps`（11x+ 提升）**，DHCP `2451–2845 ms direct`。
  - [x] **Safari 1080p 视频与弹幕零花屏 + 6 轮冷启压测（无人实机已验）**：`closedloop-v2` 与 `appsmoke-vrr-d2-ife0-v2` 实证 `vid=1920px, dec=31, sw_bands=0, detached_overlay_swaps=0, pool_fallback=False`，`safari_cold_stress` **`6/6` 轮 0 崩溃**，`(1136, 814)` 已自动清掉定位弹窗。
  - [x] **18 款常见 App 自动化冒烟矩阵（无人实机已验）**：`appsmoke-1208-v1` 与 `appsmoke-vrr-d2-ife0-v2` 实测设置、Safari、原版相机、照片、文件、备忘录、日历、时钟、计算器、提醒事项、地图、语音备忘录、通讯录、快捷指令、无边记、App Store、IPA 安装器、兼容套件 **18/18 存活、0 崩溃**。
  - [x] **`PERF-02B` (`pong_vrr=1`) + `DAILY-02`（无人实机已验）**：`appsmoke-vrr-d2-ife0-v2` 实测 `pong_vrr=1` 连续 **6 次 120↔60 Hz 动态切换（`res=0 skips=0 zc_timeouts=0`）**，`PongBattery` `3314/4500 mAh`，`zizhan_chg_ma=1500 -> 1450 mA` 软限流生效，`ZIZHAN_THERMAL invalid=0`，0 次核心 Jetsam 击杀。
  - [x] **底扬 `0x42` TDM slot 1 波形 + 会中热切（无人静音已验）**：`fix-1207-echo42-dry-v4` 实采 **`48,384` 帧 / `47,010` 响样本 / `maxabs=653` / `1019` 过零（精确 1.0 kHz）**，`GO FOR ATTENDED`（0 红线 0 崩溃）；`closedloop-v2` 实证听筒↔双扬会中热切 `2/2` 实时更新 `0x42`。
  - [x] **原版 `Camera.app` 0 崩溃取景 + 白天三摄实景色彩（无人实机截屏已验）**：`open-url.png` 与三摄对冰箱实拍均白平衡自然、无绿偏、无闪退（`IMX766` `IFE_0 WM24` 仍 `<450 ms` 无损回退 `OV13B10`，不阻塞正常使用）。
  - **机内已刷好最新 `fix-video-cam-spk-v46-64g`**（`libpong-ui18.dylib` `aaec70b6463a…`，整盘回读 `PASS`），配套最新 GPU 内核 **`a2569a90…`**（`gpu-v4`）。
- **在场验收镜像**：`$ZIZHAN_SRC/out/next-fix-1208-attended/pong-xnu-initial.img`（`7185755359f0…`，`args=953 B`，GPU 核 `a2569a90…`，含已验 `pong_vrr=1` + 有声/马达/外屏/三摄/原版相机/debugd 打开，**仅离线打包、未引导，严禁无人值守启动**）。
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-1208-attended/pong-xnu-initial.img" \
    next-fix-1208-attended 1950
  ```
- **仅剩需您在场（白天开灯约 5 分钟）验收的主观/物理项**：
  1. **Safari 播 B 站实测（加载速度 + 画面 + 声音）**：若桌面弹出「打开定位服务」提示先点**取消**；打开 B 站视频确认加载迅速、全屏与上滑任务切换器**零黑白花屏/黑屏**、且能正常听到视频声音并调实体音量键。
  2. **底部扬声器 `0x42` 与顶部听筒切换实声（`M1`）**：打开「兼容套件验证」，先点 `顶部听筒试音`（仅顶部微缝听筒发声），紧接着点 `双扬外放试音`，贴近**机身底部扬声器开孔**确认底部清晰出声，并顺手体验 `X轴清脆震动`。
  3. **原版桌面 `Camera.app` 与白天三摄画质（`CAM-04`）**：白天开灯直接点桌面原版「相机」图标确认不闪退、实时取景、切 `0.6x / 1x / 前置`、点白色快门保存相册；对准冰箱主观核验清晰度与色彩还原。
  4. **（可选）M3 离电脑启动两步零写入 RAM 预演**：按下方 `m3-hardened-build-1201`（`direct=0`）说明执行。
- **新增异常对照开关**：`zizhan_ca_detach=1`（恢复系统原 detached overlay）、`zizhan_cam_ife0=0`（跳过 `IMX766 IFE_0` 直走 `OV13B10`）、`zizhan_stock_camera=1`（关闭原版 `Camera.app` UIKit 接管）。回退 OS 窗口用 `os-trial-edit.py --reinstall soak-auto-v44-64g --activate`。

## 2026-12-06 深夜（历史归档）：全静音自动化闭环与锁屏竞态验收（`next-fix-sleep-race-attended-1206`，已由上方 12-07 镜像取代）

- **镜像位置**：`$ZIZHAN_SRC/out/next-fix-sleep-race-attended-1206/pong-xnu-initial.img`（`c374e95fb7c1…`，GPU 核 `ca5e684fe04e…`，含 `zizhan_debugd` `backboardd` `uid=501` 鉴权修复、`0053` 锁屏/唤醒睡眠取消竞态保护与 `locationd`/`CoreBrightness`/`CoreMotion`/`AegirPoster` 全部守卫）。挂载机内已刷新的 **`soak-auto-v44-64g`** 64 GiB 根卷（`libpong-ui18.dylib` `b990733f61be…` 含异步 `open_url_bg`，且**新版 `ZizhanCompatSuite` v2.2 已永久装入机内 Data 卷，无需手动重装**）；有声/马达/外屏/三摄/debugd 打开，`pong_autoreset=1800`（30 分钟自动回 fastboot），长按电源键 3 秒随时回 fastboot。
- **在场一键临时启动（零分区写入，只在用户在场时执行）**：
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-sleep-race-attended-1206/pong-xnu-initial.img" \
    next-fix-sleep-race-attended-1206 1950
  ```
- **已由真机全静音无人自动化闭环（无需人工重复测，详情见 [12-06 记录](2026-12-06-fix-cb-cm-wifi.md)）**：
  - [x] **熄屏深睡 + 锁屏唤醒竞态窗口（3/3 轮）**：`unattended-full-soak-v2..v8-1206` 验证 `<1 W` 真深睡（`12,002 ms` `auto-wake`）+ `3.35s / 3.60s / 3.85s` 竞态窗口唤醒解锁（`CANCEL_SLEEP` + `ABORTED`），`0` 冻屏、`0` `SpringBoard`/`backboardd` 重启。
  - [x] **控制中心亮度滑块连续 10 轮压力测试（F-01）**：`CBSliderCommitTelemetry` 守卫生效，10/10 轮滑块提交与恢复，`hot_ui_sb_execs 0 -> 0`。
  - [x] **Safari 1080p H.264+AAC 30 s 视听与滚动压测（F-03a / F-03b 通路）**：`v6`/`v7` 实机拉流播放 + 滚动截屏 `black_shots=0/3`、`WebKit.GPU` 音频钩子与 `StartIO result=0`、`pool_fallback=False`（附注：`v3`/`v8` 捕获到偶发 `MobileSafari` 冷启 1.2s `SIGSEGV`，二次点击可正常打开，已记为后续专项跟踪项）。
  - [x] **`ZizhanCompatSuite` v2.2 听筒/双扬冷启路由（F-06 通路，静音 `dry=1`）**：`v7`/`v8` 实测 `zizhancompat://audio/earpiece -> speaker` 首次冷启即切 `AVAudioSessionModeVoiceChat` / `Default`，双路 `aq_start=0`、`retried=0`。
  - [x] **三摄遍历抓拍（F-05 / CAM-04 通路）**：`v7`/`v8` 实测 `zizhancompat://camera/sweep` `1x / 0.6x / front` 三摄均出 `960x720` JPEG（`pass=1`），klog 记录 `IMX766 DIAG class=rdi-overflow -> fallback to OV13B10`。
  - [x] **外屏虚拟合盖 + 锁屏时钟截屏 + 电源键亮灭 + 展开恢复（F-02 / OUTER-04 / OUTER-05 通路）**：`v2`/`v7`/`v8` 实机截获 `540x1260` 清晰外屏时钟 PNG，电源键熄/亮外屏与展开内屏恢复均 `PASS`。
  - [x] **Wi-Fi DHCP 首租 `direct`**：`v2`/`v3`/`v5`/`v8` 均在 `2.4–2.7 s` 内直连拿 IP（`lost-discover=0`）。
- **仅剩需您在场 5–10 分钟人工验收的物理/主观项**：
  1. **有声外放、顶部听筒、Safari 实声与 X 轴线性马达（`M1`）**：打开 Safari 播一段带声视频验证外放音量与实体音量键；打开「兼容套件验证」依次点 `X轴清脆震动`、`顶部听筒试音`（贴耳听顶部微缝听筒首次即响）、`双扬外放试音`（恢复立体声）。
  2. **实体霍尔合盖外屏交互与实体电源键（`OUTER-04` / `OUTER-05`）**：物理合盖确认外屏竖屏大字时钟不乱转，双击/上滑解锁看 `1:1`/`2:1` 外屏桌面与底部五胶囊，短按物理电源键熄灭/点亮外屏（内屏不亮），物理展开恢复内屏 120 Hz。
  3. **三摄主观画质与二维码扫码（`CAM-04`）**：在「兼容套件验证」中切 `1x 主摄` / `0.6x 超广角` / `前置镜头`，主观核验展开/合盖握持方向正立、前置镜像自然、色彩与清晰度，并对准二维码确认自动识别。
  4. **锁屏唤醒真手复核 + 1080p 视频体感（`VPU-05`）**：实体电源键熄屏等 5–8 秒后再按电源键点亮解锁，确认真手零冻屏；顺便体验 1080p 网页视频拖动进度条流畅度与无绿边。
  5. **（可选）M3 离电脑启动两步零写入 RAM 预演**：按下方 `m3-hardened-build-1201`（`direct=0`）说明执行，确认后再决定是否刷入 `boot_b`。
- **异常对照开关（仅在某项出现异常时使用）**：`zizhan_sleep_cancel_guard=0`、`zizhan_cb_telemetry_guard=0`、`zizhan_coremotion_guard=0`、`zizhan_cametal_xr_guard=0`、`zizhan_wifi_linkon_delay_ms=0`、`zizhan_wifi_notify_legacy=1`、`zizhan_longform_route=1`、`zizhan_voicechat_native=1`、`zizhan_webkit_gpu_inject=0`。
- **回退**：根卷回到上一版用 `os-trial-edit.py --reinstall fix-sleep-race-v41-64g --activate` 或 `daily-polish-v37-64g --activate`（需手机在 Android、无轮次运行）。

## 2026-12-06（早期归档）：初版唤醒崩溃守卫在场验收（`next-fix-cb-cm-wifi-attended-1206`，已由上方 `next-fix-sleep-race-attended-1206` 取代）

- **镜像位置**：`$ZIZHAN_SRC/out/next-fix-cb-cm-wifi-attended-1206/pong-xnu-initial.img`（`d54413b4ebbf…`，GPU 核 `fb49e105…`，源码 `4257f3aa`）。它挂载机内已刷新的 `fix-cb-cm-wifi-v38-64g` 64 GiB 根卷，包含 `CoreBrightness CBSliderCommitTelemetry` 守卫、`CoreMotion sendConfiguration` 空指针守卫、Wi-Fi `250 ms` `LINK_ON` 冷静窗与 DHCP 首租抑制 PS，有声/马达/外屏/三摄/debugd 打开，`pong_autoreset=1800`（30 分钟自动回 fastboot），长按电源键 3 秒随时回 fastboot。同核静音镜像已通过无人值守轮次 `fix-cb-cm-wifi-1206`（见 [12-06 记录](2026-12-06-fix-cb-cm-wifi.md)）。
- **在场一键临时启动（零分区写入，只在用户在场时执行）**：
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-fix-cb-cm-wifi-attended-1206/pong-xnu-initial.img" \
    next-fix-cb-cm-wifi-attended-1206 1950
  ```
- **先做一步**：手机里已安装的「兼容套件验证」仍是旧版。进系统后用「IPA 安装器」从 `/pong/ipas/ZizhanCompatSuite-16k.ipa` 重装，听筒测试项才是新版行为。
- **验收要点**（细则见 [12-06 记录](2026-12-06-fix-cb-cm-wifi.md)、[修补包 A 记录](2026-12-02-daily-fix-pack-a.md#待用户在场验收加入-human_checklist)、[修补包 B 记录](2026-12-02-fix-cam-outer-wifi.md)）：
  0. **锁屏唤醒与亮度回归（本次新修）**：自动锁屏熄屏数秒后按电源键点亮并解锁，确认不再出现 8 秒冻屏或 SpringBoard 转圈重启；反复拖动控制中心亮度条不炸 `backboardd`。
  1. 控制中心拖动亮度、反复开合 10 次，SpringBoard 不重启（F-01）；Safari 刷 B 站 5 分钟以上，不闪黑（F-03a）。
  2. Safari 播 B 站视频**有声**，音量键有效（F-03b）；klog 中出现 `ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU … route_policy=1->0` 和 `StartIO result=0`。
  3. 冷启兼容套件后**第一次**点“顶部听筒试音”就从听筒出声；再点双扬，恢复立体声（F-06）。
  4. 合盖看外屏：锁屏时钟、1:1/2:1 缩放、底栏五胶囊与电源键亮灭正常（F-02 / OUTER-04 / OUTER-05）；打开相机看三摄方向、主摄颜色与清晰度，klog 有 `IMX766 DIAG class=`（F-05 / CAM-04）。
  5. Wi-Fi 连接设置页快速拿到局域网 IP、不卡 `169.254`（klog 确认 `wifi-net: dhcp link#1 direct`）。
  6. 异常对照开关：`zizhan_cb_telemetry_guard=0`、`zizhan_coremotion_guard=0`、`zizhan_wifi_linkon_delay_ms=0`、`zizhan_wifi_notify_legacy=1`、`zizhan_longform_route=1`、`zizhan_voicechat_native=1`、`zizhan_webkit_gpu_inject=0`。
  7. 一并完成 `M1` 双扬/听筒/马达主观签收与 1080p 硬解播放体感。
- **回退**：根卷回到上一版用 `os-trial-edit.py --reinstall daily-polish-v37-64g --activate`（需手机在 Android、无轮次运行）。

## 2026-12-03（历史）：日用收敛候选在场验收（`next-daily-polish-attended-1203`）

- **镜像位置**：`$ZIZHAN_SRC/out/next-daily-polish-attended-1203/pong-xnu-initial.img`（`1b85d3401b9f…`，GPU 核 `a2bdbd019815…`，源码 `430385d3`）。它挂载机内已刷新的 `daily-polish-v37-64g` 64 GiB 根卷，有声/马达/外屏/三摄/debugd 打开，`pong_autoreset=1800`（30 分钟自动回 fastboot），长按电源键 3 秒随时回 fastboot。同核静音镜像已通过无人值守轮次 `daily-polish-1203`（见 [12-03 记录](2026-12-03-daily-polish-1203.md)）。
- **在场一键临时启动（零分区写入，只在用户在场时执行）**：
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-daily-polish-attended-1203/pong-xnu-initial.img" \
    next-daily-polish-attended-1203 1950
  ```
- **先做一步**：手机里已安装的「兼容套件验证」是旧版。进系统后用「IPA 安装器」从 `/pong/ipas/ZizhanCompatSuite-16k.ipa` 重装，第 3 项才是新版行为。
- **验收要点**（细则见 [修补包 A 记录](2026-12-02-daily-fix-pack-a.md#待用户在场验收加入-human_checklist)、[修补包 B 记录](2026-12-02-fix-cam-outer-wifi.md)）：
  1. 控制中心拖动亮度、反复开合 10 次，SpringBoard 不重启（F-01）；Safari 刷 B 站 5 分钟以上，不闪黑（F-03a）。
  2. Safari 播 B 站视频**有声**，音量键有效（F-03b）；klog 中出现 `ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU … route_policy=1->0` 和 `StartIO result=0`。
  3. 冷启兼容套件后**第一次**点“顶部听筒试音”就从听筒出声；再点双扬，恢复立体声（F-06）。
  4. 合盖看外屏：主屏 Dock 和小组件完整显示、比例正确（F-02）；打开相机看主摄颜色与清晰度，klog 有 `IMX766 DIAG class=`（F-05）。
  5. 如果第 2 或第 3 项仍然无声，分别用 `zizhan_longform_route=1`、`zizhan_voicechat_native=1` 做 A/B 对照，并保留 klog。
  6. 如果 Safari 有声视频导致 `com.apple.WebKit.GPU` 崩溃或被沙盒拒绝，用 `zizhan_webkit_gpu_inject=0` 让它不再加载 UI 库（见 [12-03 Gate A 修复](2026-12-03-gate-a-fixes.md)）。Wi-Fi 入网后 DHCP 变慢或不上线时，用 `zizhan_wifi_notify_legacy=1` 对照旧的通知顺序，并保留 `wifi-net: dhcp link#` 日志。
  7. 一并完成 `OUTER-04`/`05` 外屏合盖交互、`CAM-04` 三摄成像、`M1` 双扬/听筒/马达主观签收与 1080p 硬解播放体感（检查细则同下方 12-01 与 11-28 清单）。
- **回退**：根卷回到上一版用 `os-trial-edit.py --reinstall vpu05-v36-64g`（需手机在 Android、无轮次运行）；旧在场镜像 `out/next-defaulton-attended-1202` 保留，但它挂的是同一个根卷。

## 2026-12-01 晚间：`VPU-04` 1080p 硬解在场体验与 `m3-hardened-build-1201`（`direct=0`）两步零写入 RAM 预演

### 1. 旧版在场体验镜像（已由上方 12-03 镜像取代；机内根卷现为 `daily-polish-v37-64g`，下列根卷描述仅为历史）
- **镜像位置**：`$ZIZHAN_SRC/out/next-vpu04-isphysmem-attended-1201/pong-xnu-initial.img`（挂载机内已激活 `vpu04-v35-64g` 64 GiB 根卷，`pong_autoreset=1800` 30 分钟看门狗自动回退，长按电源键 3 秒随时退回 `fastboot`）。
- **在场一键临时启动（零分区写入）**：
  ```bash
  ZIZHAN_ANDROID_RETURN_IMG="$ZIZHAN_SRC/work/codex-1117/boot/boot_b.img" \
    bash "$ZIZHAN_SRC/cycle.sh" \
    "$ZIZHAN_SRC/out/next-vpu04-isphysmem-attended-1201/pong-xnu-initial.img" \
    next-vpu04-attended-1201 1950
  ```
- **体感验收要点**：
  1. **验 `VPU-04` 1080p H.264/HEVC 零拷贝硬解播放体感**：进系统约 17 秒一次性开机自检 `vt-bench18` 自动跑完退出并在 `1.5 s` 后下电；随后打开本地视频播放器或 Safari / 网页视频播放 `<=1920x1080@60` H.264/HEVC 8-bit 视频，主观确认画面色彩无绿边/裁切错位、拖动进度条无卡死、双视频切换顺滑，播放 `4K`（`3840x2160`）视频可自动平滑回退原生软解。
  2. **一并完成 `OUTER-04`/`05` 外屏合盖交互、`CAM-04` 三摄成像与 `M1` 双扬/听筒/马达主观签收**（检查细则同下方 11-28 清单第 2–4 项）。

### 2. M3 加固版 `m3-hardened-build-1201`（`direct=0`）两步零分区写入 RAM 预演提醒
- **重要前置说明**：离线取证已确认 `work/m3-standalone-1129` 因开启 `direct=1`（不复位直跳污染 QSEE/KeyMint）**不可用于实机 Android 切换**（仅作历史密封锚点保留）；请统一使用 `$ZIZHAN_SRC/work/m3-hardened-build-1201/pong-xnu-aprime.img`（内含加固版 `SILICIUM_UEFI.fd` `990635a8c03a…`、`0x880000000` `Reserv` 256-bit 强魔数双槽交接与 `direct=0` 热复位链路）。
- 因机内闪存 `boot_b` 当前仍驻留旧 `2026-11-22` 镜像（仅识别旧弱魔数），在**不刷写任何分区**的前提下，请分两步完成 RAM 预演：
  1. **预演 A（验菜单显示与选 `iPadOS 18 (zizhan)` 启动）**：手机进 `fastboot`（确认 `current-slot: b`），执行 `fastboot boot "$ZIZHAN_SRC/work/m3-hardened-build-1201/pong-xnu-aprime.img"`；确认菜单默认项为 **`Android`**（10 秒倒计时）、第二项为 **`iPadOS 18 (zizhan)`**，用音量键选 `iPadOS 18 (zizhan)` 按电源键确认可正常挂载 64 GiB 根卷进桌面（长按电源键 3 秒回 `fastboot`）。
  2. **预演 B（零写入验 `Android` 256-bit 魔数跨热复位交接）**：在 `fastboot` 下第 1 次执行 `fastboot boot "$ZIZHAN_SRC/work/m3-hardened-build-1201/pong-xnu-aprime.img"` 并在菜单选 **`Android`**（或等倒计时归零触发热复位）；**黑屏热复位瞬间按住音量下键停在 `fastboot`**（避开闪存旧 `boot_b` 且保留自刷新 DRAM 内 `0x880000000` 魔数），立即第 2 次执行同一条 `fastboot boot "$ZIZHAN_SRC/work/m3-hardened-build-1201/pong-xnu-aprime.img"`，确认 `BootShim` 直接命中魔数跳过菜单并在约 12 秒内进入原厂 Android 且正常解密挂载 `/data`。两步均通过后再决定是否刷入 `boot_b`。

---

## 历史待验背景与已完成人工项归档

### 2026-11-28 下午：`video-8` 外屏/三摄/有声验收检查细则（供上方在场验收对照）
- **当前状态说明（详见 [11-28 主机修复与审查记录](2026-11-28-outer-cover-and-cam04-host.md)）**：
  - `OUTER-04`（合盖外屏锁屏时钟/`1:1` 默认与强制竖屏锁）、`OUTER-05`（外屏物理电源键亮灭屏与深睡联动）、`CAM-04`（前后摄 `90°/270°` 方向修正 + 原生坐标 Bayer 解马赛克 + 时域降噪 + sRGB CCM）代码与 10 分钟无人值守稳定性已在 `video-8` 验真；机内 `/data/hackios/root-64g.img` 现已升级至 `vpu04-v35-64g`，`19.4 GiB` 回退卷 `/data/hackios/root.img` `100%` 原样保留（历史密封包 `out/video-8` 与 `work/m3-standalone-1129` 保留在本地，日常在场验收改用上方 12-01 新版镜像）。
- **具体交互核对项**：
  1. **验外屏锁屏时钟、竖屏锁定与电源键（`OUTER-04` + `OUTER-05`）**：物理合盖确认进锁屏大字时钟且转动不乱转；上滑/双击解锁进 `1:1` 正竖屏桌面，底部五胶囊可切 `ZOOM`（`1:1 ↔ 2:1`）或回时钟；短按电源键外屏熄灭（内屏不亮）、再按点亮，展开手机恢复内屏 120 Hz 与四向旋转。
  2. **验三摄方向、降噪色彩与二维码扫码（`CAM-04`）**：打开「兼容套件验证」或「扫码相机验证」，切换 `1x 主摄`、`0.6x 超广角`、`前置镜头`，确认合盖与展开各握持方向取景正立、前置自拍镜像自然、对准二维码自动识别并点击 `拍照 JPEG`。
  3. **复核音频/线性马达与 `<1 W` 深睡**：点击 `X轴清脆震动`、`顶部听筒试音`、`双扬外放试音` 确认触感与声音路由正常。

### 早期已完成人工项归档
- **2026-11-27 晚间 `video-7` 在场实测**：确认主屏幕第 1 页三枚预置应用图标、「兼容套件验证」9 按钮交互台、`8/8` 自检、持续相机出流与 X 轴线性马达正常，并记录 `CAM-04` / `OUTER-04` / `OUTER-05` 三项待修反馈。
- **2026-11-26 下午次轮（`video-2`）与凌晨首轮（`video-1`）主验收**：确认双扬外放、麦克风录音回放音调、应用开合动画、蓝牙可见性与物理合盖外屏基础显示正常。
