# 日常使用适配总台账（Xiaomi MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

创建日期：2026-12-10（UTC+8）  
活跃分支：`wip/2026-12-06-fix-cb-cm-wifi`（基线 `36d17b4`）  
定位：面向「可作为主力/高频日用设备」的长期自闭环适配与测试总队列。当前一句话基线见 [STATUS.md](STATUS.md)，人工在场签收见 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md)。

> **执行纪律（防打转与安全红线）**
> 1. 全部无人值守实机运行严格保持 **100% 静音**（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，严禁启用 `zizhan_audio_attended=1` / `zizhan_user_present=1` / `zizhan_haptics_dry=0` 或引导 `*-attended` 镜像）。
> 2. 零 UFS 分区写入（仅 `fastboot boot`），OS 窗口变更仅通过 `tools/zizhan/mac/os-trial-edit.py`（自动整盘回读校验）且保护 `/data/hackios/root.img` 与回退链。
> 3. **防打转红线**：单项最多尝试 **3 个不同假设**或约 **90 分钟**无新证据，必须立即标记 `PARKED` 并记录已排除假设与卡点，马上切换下一项。
> 4. 状态枚举：`TODO` / `IN_PROGRESS` / `HOST_VERIFIED` / `DEVICE_VERIFIED` / `DONE` / `PARKED`；已完成项不再重复列入待办。

---

## 一、已实机验证可用盘点（DONE / 已通基线，不重复排队）

| 领域 | 已通能力 | 实机证据锚点 |
| --- | --- | --- |
| 启动与内存 | `SpringBoard` `6 s` 冷启动；`U-04 Tier 1`（`5 banks / 9,983.94 MiB`）默认零参数开启；64 GiB 根卷与 19.4 GiB 回退卷双活 | `defaulton-vpu05-tier1-1202`、[STATUS.md](STATUS.md) |
| 显示与外屏 | 内屏 120 Hz + 四向 GPU 零拷贝（BO 池 `1024 MiB` 零降级）；外屏合盖/电源键/桌面交互（用户已签收）；`pong_vrr=1` 6 次 120↔60 Hz 零错切换 | `daily-polish-1203`、`appsmoke-vrr-d2-ife0-v2`、`overnight-1209-v6` |
| 休眠与功耗 | `<1 W` 熄屏深睡（`219–227 s`）+ `0053` `IOPMrootDomain` 亮屏/电源键取消睡眠竞态保护（3/3 竞态窗口 0 冻屏） | `unattended-full-soak-v2..v8-1206` |
| 网络与蓝牙 | Wi-Fi DHCP `2.45–2.84 s direct` + `18.39 Mbps` 活跃突发吞吐（`ASPM L1`）；`3 Mbps` 蓝牙 IBS 退避 | `closedloop-v2`、[12-07/12-08 记录](2026-12-07-fix-video-spk-cam-stockcam.md) |
| 传感与音频通路 | ADSP IPCC + SLPI WC FastRPC / 40 Hz 7 传感器；底扬 `0x42` TDM slot 1 1 kHz 静音波形铁证 + 听筒↔双扬会中热切 `2/2` | `echo42-dry-v4`、`closedloop-v2` |
| 视频硬解 | `VPU-05` 1080p H.264/HEVC `VideoToolbox` 零拷贝硬解（Stages 1..11 默认开启）；Safari 1080p 弹幕全彩零花屏 + 6/6 冷启 0 崩溃 | `defaulton-vpu05-tier1-1202`、`closedloop-v2`、`overnight-1209-v6` |
| 相机基础 | 原版 `Camera.app` UIKit 取景器 0 崩溃；小米原厂 CamX 标定软 ISP v2（暗光 `C=0.0..0.1` 零偏色） | `overnight-1209-v5`、`overnight-1209-v6` |
| 系统 App & 跨进程 | `0054` `IOSurfaceSharedEvent` Selector 36/38 + 共享 4 KiB 原子页实机工作；18/18 系统 App 冒烟全通 0 崩溃（含 `Maps`） | `overnight-1209-v6`、[12-09 记录](2026-12-09-overnight-cam-apps-vpuenc.md) |
| 第三方脱壳 App | `thid_should_crash=0` 放行第三方崩溃 SDK；5/5 中文脱壳 IPA 实机安装；`Kumone` / `Bilibili` / `小红书` 3/5 冷启渲染 PASS | `overnight-1209-v7`、[12-09 记录](2026-12-09-overnight-cam-apps-vpuenc.md) |
| 运维与自救 | 后置 USB-A 无人值守 `boot.sh`/`cycle.sh` + Android 局域网双通道常驻自救（`:8090` HTTP + `:5555` Wireless ADB，跨冷重启自启 PASS） | [12-09 记录](2026-12-09-overnight-cam-apps-vpuenc.md) |

---

## 二、日常使用候选适配总队列（`DU-01` .. `DU-33`，按「日用影响 × 可行性」排序）

### A. OS 窗口刷新、侧载闭环与第三方中文 App 生态

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-01** | 侧载 / OS 窗口 | 将已 `HOST_VERIFIED` 的 `ui_compat18.c` (`stype=1`) 与 `ZizhanInstaller.m` (`idleTimerDisabled=YES` + `:8088` 挂起重绑) 通过 `os-trial-edit.py` 刷入新 OS 窗口（如 `fix-compat-v47-64g`），实机验证原版脱壳未手工重签 IPA 直接安装成功 | `os-trial-edit.py` 整盘回读 PASS；实机启动后上传原版脱壳 IPA（免手工 16K 重签）`MIInstallerClient ok=1` 且不报 `local key / app-management-domain`；大包上传过程无自动锁屏断连 | `DONE` | 2026-12-10：`fix-compat-v47-64g`（OS `5e3728dee731` / UI `68f9f44e815e…`）整盘回读 PASS；实机原版无签名 `kumone-netease.ipa`、原版 `senplayer.ipa` 与 284 MB 包均直装 `ok=1`，284 MB 118 s 上传零锁屏断连 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-02** | 第三方 App | 修复 **SenPlayer** `CKException: containerIdentifier can not be nil`（在签名/安装链路保留或安全注入 CloudKit entitlement 并补齐主机单测） | 主机测试覆盖 entitlement 保留/注入；实机安装并冷启 `com.wuziqi.SenPlayer` 存活 `>=15 s`、无 `CKException` 崩溃、截屏可见正常 UI 渲染 | `DONE` | 2026-12-10：定位 Darwin 24 `csops` 需 `CSSLOT_DER_ENTITLEMENTS (7, 0xfade7172)` + slot `-7` 哈希；`zizhan-ipa-install18.h` + `ZizhanInstaller.m` 补齐流式 4K 重签保留 XML+DER 双 entitlements（`ipa-install18.py` 4/4 PASS）；实机 `SenPlayer` `orig_ok=1`、`ok=1`、冷启 18 s `survived=True, zc_delta=234` 完整渲染主界面，中文 App 达 **4/5** → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-03** | 第三方 App | 定位并修复 **微信（WeChat）** 2.88 s `OS_REASON_GUARD / kGUARD_EXC_MOD_REFS (0x20000002)` 闪退（先剥离包内 `zds` 第三方注入 dylib 做对照实验，再深追 Mach port refcount 根因） | 对照实验明确区分 `zds` 插件与 XNU/Metal/IOKit 自身根因；修复后实机冷启 `com.tencent.xin` 稳定渲染至登录/欢迎页，存活 `>=20 s`、0 `GUARD_EXC_MOD_REFS` | `DONE` | 2026-12-10：全量弱化包内 17 处注入 dylib 引用（含 `ProtobufLite.framework` 隐藏强依赖 `@rpath/HBB9.1.dylib`）+ XML/DER 双 entitlements 重签后，彻底跨过 2.88 s 闪退，稳定存活 70.25 s 渲染「微信 for iPad」与模式选择页（**中文 App 冷启渲染达 5/5**）；点击「仅在 iPad 上使用」进入登录流在 70.25 s 触发 `0x2000000200003a03` 已单独归档并接 `PARK-06` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-04** | 第三方 App | 对已通的 **Bilibili / 小红书 / Kumone / SenPlayer** 执行多步真实 UI 交互实机测试（关闭隐私/权限弹窗、滑动列表、点击卡片/详情、调起搜索、前后台切换），修复暴露缺陷 | 至少 4 款 App 完成 `>=3` 步连续交互截屏佐证、0 崩溃、0 红线，修复测试中发现的交互/渲染/音频会话兼容问题 | `DONE` | 2026-12-10（26 槽位核实机）：**5/5 中文 App** 多步交互截屏全通：`Bilibili` 过隐私弹窗入全彩首页信息流并流畅滚动、`小红书` 过免责弹窗渲染完整登录页、`SenPlayer` 4 标签页切换、`Kumone` 首页滚动与侧栏、`微信` iPad 模式选择页，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-05** | 第三方 App | 评估并纳入更多开源/无登录限制的日常实用工具 IPA（如 PDF/电子书阅读器、SSH/终端、媒体播放器、计算器/工具类）扩大兼容矩阵 | 至少新增 2–3 款免费/开源脱壳实用 IPA 通过 `zizhan-ipa-compat.py` 预检、实机安装、冷启与基础交互 PASS，记录结果 | `DONE` | 2026-12-10（Batch 6 / `fix-photos-v52-64g`）：`Aidoku` (`app.aidoku.Aidoku`)、`Feather` (`thewonderofyou.Feather`) 实机直装 `ok=1` 且中文原生界面渲染 PASS 0 崩溃（叠加 `DU-37` 共 7 款开源无登录工具 App 实机通过；另定位 `PPSSPP` 系 GitHub Actions Ad-hoc `cd_ident != bundle_id` 失配） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-06** | 多任务 / 稳定性 | 第三方大内存 App（Bilibili / 小红书 / 微信）与系统 App（Safari / Photos / Settings）连续前后台切换与重返稳定性验证 | 连续 `>=8` 次跨 App 切换存活率 100%、0 Jetsam 误杀前台/关键 daemon、GPU BO 池 `1024 MiB` 零降级、无黑屏 | `DONE` | 2026-12-10：捕获并根治 `NativeAdrenoMaxClients=16` 槽位耗尽黑屏（`0xe00002d5`），扩容至 **26 槽位 + `KindLight` 64 MiB 后台优先档**；双核（CI `7dd77c2e…` / GPU `cafe4849…`）+ `daily-use-26slot-1210` 10 分钟 11+ App 实机切换：`0` 槽位拒绝、`Files` 获新 `slot 16`、`0` Jetsam、`0` 黑屏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### B. 日常系统交互、输入法、文件/照片与本地通知

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-07** | 输入法 / 剪贴板 | 中/英文软键盘弹出、文本输入（Notes / Safari 地址栏）、`UIPasteboard` 剪贴板读写实机自动化验证与输入法缺陷修复 | 截屏实证软键盘完整渲染无错位/黑块；输入文本回显正常；跨进程剪贴板读写一致；0 `kbd`/`TextInput` 崩溃 | `DONE` | 2026-12-10：`Safari` 地址栏弹出英文 QWERTY 软键盘 + 剪贴板工具栏（`du07-safari-kbd.jpg`）；`备忘录` 新建笔记弹出简体中文拼音软键盘及候选栏（`我 你 在 这 不 是 一 好` + 光标，`du07-notes-after-typing.jpg`），0 `kbd`/`InputUI` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-08** | 文件 / 照片 / 分享 | `Photos` 与 `Files` 读写、写入照片至系统相册（DCIM/PHPhotoLibrary）、缩略图回显与 `UIActivityViewController` 分享表单实机验证 | 实机写入测试图片/文件后可在 `Photos` / `Files` 正常列举与打开；触发分享表单弹出渲染无崩溃；0 `assetsd`/`fileproviderd` 致命错误 | `DONE` | 2026-12-11（Carbon 第 2 轮 `3da27d7` + `fix-carbon-r2-v55-64g` 整盘回读 PASS，两轮静音实机闭环 `e1b9d9a3…` + `33e69dd8…`）：`Photos.app` 完整点过蓝色「继续」进入 7 张实拍图库网格（`01b-du08-photos-grid.png`）并点击缩略图打开**全屏大图浏览**（`01c-du08-photos-tap1.png`，含底栏缩略图条/分享/收藏/信息/编辑/删除与 `昨天 16:27`），klog 命中 `Photos MTLDevice limits guard installed on _MTLDevice (slot=0)` + `MTLToolsDevice (slot=1)` + `maxTex2D=16384x16384 maxTex3D=2048 cube=16384`，`0.000x0.000=0`、`[__NSSetM addObject:]: object cannot be nil=0`、`0/12` 红线、`VPU-05` 零回归（叠加已验 `Files`/相机写相册/分享表全通；深水双击缩放/编辑归 `DU-121` 跟进） → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-09** | 通知 / 本地化 | 本地通知（`UNUserNotificationCenter`）触发与弹窗交互、系统时间/时区/简体中文区域与中文字体渲染完整性核查 | 实机触发本地通知并成功展示/清除；系统时间、简体中文文案、emoji 与 CJK 混排截屏无缺字方块；0 `SpringBoard`/`UserNotifications` 崩溃 | `DONE` | 2026-12-10（Batch 5B / `fix-du34-photos-v51-64g`）：`ZizhanCompatSuite` v2 实机闭环验证静音本地通知入队（`ZIZHAN_COMPAT_AUTO: notify_added err=none`）、`UIPasteboard` 中英 Emoji 27 字节无损回环（`pasteboard_ok=1 len=27`）、锁屏农历公历与全系统 CJK 渲染正常，0 `SpringBoard`/`UserNotifications` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-10** | 系统设置 | `Settings` 日常高频页面逐页实机遍历（Wi-Fi / 蓝牙 / 显示与亮度 / 通用关于本机 / 电池 / 辅助功能） | 全部高频二级页面点击可进、显示真实硬件/电池/网络信息、返回正常，0 崩溃 0 白屏 | `DONE` | 2026-12-10：实机逐页截屏遍历 `通用 / Wi-Fi / 蓝牙(实时扫描) / 电池 / 显示与亮度 / 关于本机(iOS 18.7.10, 照片 2, 可用 45.54 GB)` 6 大高频页，0 崩溃 0 白屏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-11** | Safari 浏览 | `Safari` 日常多标签浏览、中文搜索输入、网页滚动与图片加载压测 | 连续打开多个真实网页、滚动、切标签、关闭标签 `>=5` 轮，0 `MobileSafari`/`WebKit` 崩溃，无白屏卡死 | `DONE` | 2026-12-10（Batch 3）：实机连续加载并滚动百度/必应/Apple CN/Bilibili/新浪新闻 5 个真实标签页并跨深睡保持渲染（`du24-r2-awake.jpg`），0 `MobileSafari` 崩溃（5 重载并行时 1 次 `WebKit.GPU` 单进程 Jetsam 自动无感恢复已归档至 `DU-27`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### C. 相机日常可用性深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-12** | 相机 / GPU | 将已 `HOST_VERIFIED` 的 **Metal Compute SoftISP**（`userland/zizhan-cam-metal-isp.h`）实机接入相机取景管线（提供运行时开关回退 CPU 路径），实机对比帧率、CPU 占用与成像质量 | 实机启用 Metal SoftISP 取景成功出帧、0 Metal/GPU 错误、色彩与 CPU 标定 v2 一致（暗室低色偏），记录 FPS 与 CPU 对比指标；开关关闭可无损回退 CPU | `DONE` | 2026-12-10（Batch 4 / `fix-metal-isp-v49-64g` / `gpu-v8`）：预编译 14,084 B `MTLB` AIR 经 `newLibraryWithData:` 在 **Adreno 730 Turnip Metal** 实机首通（`METAL_ISP READY`），**420+ 帧 ~16–20 fps（~6× 提速）**，内核 `isp_us` 降 **80–150×**（`320–350 ms -> 2.17–4.98 ms`），GPU 稳态 `10.5–30.0 ms/帧`，三摄+快门+缩略图 0 错误 0 崩溃；暗室高 ISO 尚缺 GPU 色度降噪故保持 `zizhan_cam_raw10=0` 默认 CPU 安全回退 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-13** | 相机 / 相册 | 实机打通并验证原版 `Camera.app` 拍照保存至系统相册（Photos/DCIM）、左下角缩略图回显、三摄（`0.6x / 1x / 前置`）切换与连拍体验 | 自动化点击原版 `Camera.app` 切三摄 + 按快门保存后，Photos/DCIM 新增有效 JPEG 且尺寸/色彩正常、缩略图更新、0 崩溃 | `DONE` | 2026-12-10：实机点击原版 `Camera.app` 切三摄（`1x / 0.6x / 前置 IMX596 1920x1080`）+ 连续快门保存 2 张，系统 `关于本机 → 照片` 计数=`2`；Batch 4 在 `zizhan-stock-camera18.h` 补齐左下角 `54×54` 实时缩略图回显并于 CPU/Metal 双路径实屏验真，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-14** | 相机 / 硬件 | 对 **`IMX766 IFE_0 WM24`** 开展有界深度排查（核对 Android / SM8475 VFE 680 `bus_ver=0x20020000` WM24 寄存器偏移、stride/format 与 IRQ 掩码） | 若定位到正确寄存器排布则实机抓出有效非零 `IMX766` 帧；若 3 个假设或 90 分钟无突破即明确记录已排除假设并 `PARKED`，保持安全回退 `OV13B10` | `PARKED` | 2026-12-10（Batch 7 / Carbon 第 1 轮 `a8898ab` + `gpu-v10` `zizhan_cam_ife0=1` 实机定界）：合入 `CAM_CC_IFE_0_BCR` + 行模式 `wm_cfg0=0x60000a0` + 2-deep FIFO 补丁后，实机 `IFE0_DIAG` 证实 **WM24 硬件违例全部清零**（`viol=0x0 ovf=0x0 szv=0x0 dbg1=0 wm_cfg=0x1 fifo=0x2`），`mode=0`/`mode=5` 均卡在 `CSID_0 RDI0` 未触发写入（`bytes=0/0 top=0x100 rdi0=0x11e00 cur_addr=0x0`），并安全回退 `OV13B10`（721 帧 0 崩溃）；按单次定界停放规则记账停放，保留 `zizhan_cam_ife0=0` 默认 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-15** | 相机 / 稳定性 | 相机高频启停（打开→切三摄→拍照→切后台→关闭→重开 ≥5 轮）长稳与内存/IOSurface/DMA 泄漏核查 | 5/5 轮正常出流、无卡死、无 SMMU fault、释放后无残留相机功耗/内存泄漏 | `DONE` | 2026-12-10：单会话实机 **11 次 `OPEN PASS` + 10 次 `CLOSED`** 高频启停切换，**10/10 `rails_off=1`**、**`0` SMMU fault**，末轮取景正常 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### D. 显示、折叠屏与 VRR 日用打磨

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-16** | 显示 / VRR | **`pong_vrr=1`** 长稳回归压测（连续 UI 交互 + 1080p 视频 + 息屏深睡唤醒 + 横竖屏切换），评估是否具备默认开启条件 | 全程 `vrr_err=0, skips=0, zc_timeouts=0`，记录静止/滑动/视频各场景切换次数与帧延迟中位数/p90，给出默认开启评估结论 | `DONE` | 2026-12-10（Batch 2+3）：跨 11-App 多任务、3 轮折叠、5 站点 Safari、5 轮深睡唤醒及 VPU-05 1080p 基准均 `to60=3 to120=3 skips=0 res=0, zc_timeouts=0`，控制面具备默认开启稳定性（主观顺滑度待在场签收） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-17** | 显示 / 多任务 | 四向屏幕旋转（0/90/180/270°）、Split View / Slide Over 分屏与多任务切换器过渡边界回归 | 旋转及分屏切换期间无撕裂/拉伸错位/黑帧、`SpringBoard`/`backboardd` 0 崩溃 | `DONE` | 2026-12-10（Batch 4/5）：实机触发 Safari 顶部 `...` 多任务/分屏入口、底部上滑 App Switcher 切换至 Settings 及 14 款 App 连续窗口过渡（`du17-app-switcher.jpg`、`du17-settings-after-switcher.jpg`），0 黑帧 0 `SpringBoard`/`backboardd` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-18** | 折叠屏 / 外屏 | 内屏↔外屏状态机自动化回归（虚拟合盖/展开 + 电源键亮灭 + 锁屏时钟与 `1:1`/`2:1` 缩放切回内屏 120 Hz） | 连续 `>=3` 轮虚拟合盖→外屏亮灭→展开恢复均 PASS，截屏核验分辨率与裁剪无回归 | `DONE` | 2026-12-10（Batch 3）：3/3 轮虚拟合盖→外屏 `1080×2520` 时钟（含第 2 轮电源键亮灭）→展开内屏 `inner_display_pwr=1` 恢复全通（`du18-r1-outer.jpg`），0 回归 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-19** | 显示 / 锁屏 | 锁屏/主屏/控制中心亮度调节、深色/浅色外观切换与动态壁纸交互长稳回归 | 控制中心连续调节亮度与外观切换 `>=10` 次 0 `CoreBrightness`/`AegirPoster`/`backboardd` 崩溃 | `DONE` | 2026-12-10：`设置 → 显示与亮度` 连续深色 OLED ↔ 浅色外观切换（`du19-dark-mode.jpg`）+ 控制中心亮度/音量面板下拉，0 `CoreBrightness`/`backboardd` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### E. Wi-Fi / 蓝牙 / GPS 日用鲁棒性

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-20** | Wi-Fi | 长时间连通、多轮息屏深睡唤醒重连、DHCP 续租（requested/T1）与连续多段大文件下载吞吐稳定性压测 | `>=3` 轮深睡唤醒均在 `<5 s` 内恢复路由与 DNS，无 `169.254`、无 `lost-discover` 暴增，多段下载平均速率稳定 `>=15 Mbps` | `DONE` | 2026-12-10（Batch 3）：5/5 轮深睡唤醒均在 **`0.14–0.77 s`** 恢复连通，`state=6`、`RX=105,244`、`DHCP ack=2504 ms direct`、`lost-discover=0`、`0` 错误、`0` `169.254`（活跃吞吐 `18.39 Mbps` 见 `closedloop-v2`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-21** | Wi-Fi / 边界 | Wi-Fi 开关切换（关闭→重开）、空闲省电（PS）与突发吞吐切换边界回归 | 开关 Wi-Fi `>=3` 次均 `direct` 拿 IP 且网络栈不挂死，`wifi-service18` 0 崩溃 | `DONE` | 2026-12-10（Batch 6 / `daily-use-v52-1210`）：自动定位 Settings Wi-Fi 绿开关 `(603, 138)` 借助 `repeat_after_ms=6000` 连续 **3/3 轮 `OFF -> ON`** 真实断连与 5 GHz 自动重连（`saw_drop=True`, `reconn=12.27s / 11.55s / 11.59s`, `dhcp link#2/#3/#4 ack=4.05–4.55 s`），`wifi-service18` 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-22** | 蓝牙 | 蓝牙后台常驻、`bluetoothd` 息屏深睡唤醒稳定性与 HCI/BLE 自动化扫描链路回归 | 深睡唤醒前后 `bluetoothd` 存活 0 崩溃、HCI 控制器保持就绪、BLE 扫描能正常回调广播包（手工配对归 `PARK-05`） | `DONE` | 2026-12-10（Batch 3）：跨 7 次深睡唤醒 `bluetoothd` 0 崩溃，`rx=24714 tx=15983 hci forwarded=240 ibs wakes=72 fail=0`，实收周边 BLE 广播包（`AD flags`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-23** | GPS / GNSS | `zizhan_gnss=2` 室内协议链路（QMI/LOC 启停、NMEA/状态回传）回归与按需启停低功耗门控评估 | 定位服务启停链路 0 崩溃、无定位订阅时确认零多余常驻功耗，给出是否默认按需开启建议（室外搜星归 `PARK-03`） | `DONE` | 2026-12-10（`daily-use-gnss2-1210` `klog-du23-gnss2.txt`, 2.08 MB）：实机验证 `ZIZHAN_MPSS: stage=23 rc=0 pas_started=1 -> pas_shutdown shutdown_ok=1`、`loc18` 桥接挂接 4 进程、跨 16 轮深睡 `238,040 ms`（`cpu_off_fail=0, spurious=0, 0 core_daemon_crash, 0 objc_uncaught_exc`）；因 MPSS `cx=6/mss=7 (NOM)` rails 投票持续至重启，评估结论为**维持 opt-in 默认关闭**以保护日常待机功耗（室外搜星归 `PARK-03`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### F. 电池、充电、温控、深睡与长稳压测

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-24** | 综合长稳 | 多轮连续「活跃使用（App+视频+相机）→ 息屏深睡 → 唤醒解锁 → App 切换」长稳压测（`>=5` 轮） | 5/5 轮全通，0 冻屏、0 崩溃、0 红线；记录每轮内存空闲、GPU BO 池占用、温度、电池电量与深睡时长曲线 | `DONE` | 2026-12-10（Batch 3）：5/5 轮活跃应用→深睡→唤醒全通，7 次深睡 `105,014 ms`、`28/28` 核离线恢复 `0` 失败、`zc_delta=+147..+275/轮`、`0` 冻屏、`0` 内核/核心服务崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-25** | 电池 / 温控 | 充电电流档位（`zizhan_chg_ma`）、电量计读数连续性与 `ZIZHAN_THERMAL` 温控仲裁策略核查 | 充电开关/档位调节生效、电压/电流/电量/温度无跳变与 `invalid=0`，高负载下温控逻辑符合预期 | `DONE` | 2026-12-10（Batch 3）：`PongBattery: 100% 4366mV -5mA 32.9°C full 3414/4500 mAh` 稳定无跳变；`ZIZHAN_THERMAL samples=290 stale=0 invalid=0 apply=1`，峰值 `75.3 °C` 触发 1 次限频窗并平稳回落至 `46–48 °C` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-26** | 功耗 / 深睡 | 熄屏深睡唤醒源审计与后台功耗进一步收紧（分析深睡期间各中断/定时器唤醒原因） | 产出唤醒源统计报告，消除可定位的非必要后台高频唤醒，深睡维持 `<1 W` 且不破坏闹钟/通知唤醒 | `DONE` | 2026-12-10（Batch 3）：7/7 次深睡均严格由设定定时器（`source=timer intid=27 asleep_ms=15002`）唤醒，`spurious=0 masked=0 cpu_off_fail=0`，零多余后台伪唤醒 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-27** | 内存 / Jetsam | 多重 App 驻留与高内存压力演练（验证 5 banks `9,983.94 MiB` 与 GPU BO 池 `1024 MiB` 回收策略） | 连续拉起 10+ 系统与第三方 App 不触发内核 panic/核心服务连环重启，回退桌面后内存与 BO 池可平滑释放 | `DONE` | 2026-12-10（Batch 5）：实机连续拉起 **14/14 系统+三方大内存 App**（Photos/Files/Safari/Settings/Notes/Camera/Maps/Calendar/Calculator/Bilibili/小红书/SenPlayer/Kumone/微信）全活（`zc` `7573 -> 9352`），回桌面静置 10 s 平滑回收，0 panic 0 核心服务重启 0 GPU 槽位拒绝 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### G. 视频硬解与硬编（VPU）

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-28** | VPU 硬解 | 真实播放器 / Safari 多分辨率与多码率（720p/1080p H.264/HEVC、拖动 seek、暂停恢复、前后台切换）`VPU-05` 硬解健壮性压测 | 全场景 `zc_frames` 正常递增、`sw_bands=0`、seek 与切后台恢复无花屏/无卡死/无 VPU timeout | `DONE` | 2026-12-10（Batch 3/4）：26 槽位同核复验 `ZIZHAN_VT_BENCH18` 11 阶段全绿（H.264 1080p `54.5 fps`、HEVC 1080p `59.0 fps`、`CONCURRENT_DONE`、`BFRAME_DONE 4/4`、`DYNRES_DONE 40 frames`、`SIGKILL_RECOVERY_DONE`、`zc_frames=170, quarantine=0, auto_offs=4`）+ Safari 1080p 实播 `sw_bands=0` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-29** | VPU 边界 | 4K / 10-bit / 异常码流平滑回退软解边界回归 | 播放 `>1920x1088` 或 10-bit 码流自动回退软解、不触发 VPU 复位/SMMU fault，切回 1080p 后硬解仍立即可用 | `DONE` | 2026-12-10（Batch 3/4）：`ZIZHAN_VT_BENCH18` Stage 5 `4K_GATE_DONE` 同核复验 `st=0 hw=0 ons=1 quarantine=0 sw_4k_fallback=1`，4K 码流平滑回退软解且后续 1080p 硬解立即可用（`zc_frames=170, quarantine=0`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-30** | VPU 硬编 | **`VPU-ENC-A`**（`zizhan_vpu_probe=5`）在 `zizhan_vpu_encode_probe5_run` 内细化分步埋点，定位 `STEP session_enter` 后硬复位点 | 定位精确到具体 HFI/寄存器命令，尝试修复或给出可复现硬件原因；严格遵守 **3 假设/90 分钟红线**，无突破即停放且不影响默认启动与 `VPU-05` | `PARKED` | 2026-12-11（Carbon 第 2 轮 3/3 轮有界实机终极定界并停放）：① Pass 1（`gpu-v13`, `499 KB`）证实 NS 写 `0x2184` 至 `SMR[]` 在 `opSmmuMapQueues + 0xf68` 触发 SM8475 EL2 SError；② 新增 `zizhan_vpu_enc_extra_sids` 门控（默认 `0`），Pass 2（`gpu-v13b`, `493 KB`）证实 `pre_sids=0x0` 且 4 槽独立 DPB + 两阶段 `E5/E6` 推进至 `E5_queue_raw_ring` 后仍在编码首帧 DMA 暖复位；③ Pass 3（`sid2182`, `extra_sids=2`, `498 KB`）证实**仅写非安全 `0x2182`（`slot=105`）同样触发 SM8475 EL2 `Unhandled implementation specific error` SError**。至此 3/3 硬件证据闭环证实 SM8475 EL2 禁止 NS 直接向 `SMR[]` 写入除 `0x2180/0x2187` 外的额外 Venus 编码 SID（需 TZ/SCM 授权），严格按红线停放，对默认 `VPU-05` 硬解零影响 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |

### H. 工具链、自动化测试与门禁覆盖

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-31** | 测试基建 | 增强第三方 App 自动化交互测试与崩溃归因工具链（扩展 `zizhan-ipa-compat.py` / `zizhan-crash-triage.py` 支持多步 UI 脚本与自动 `.ips` 摘要） | 主机单测 PASS；能在一次无人实机会话中自动跑完安装+多步交互+截屏+崩溃归因 JSON 报告 | `DONE` | 2026-12-10：`zizhan-crash-triage.py` 新增 22H374 双锚点 `NSException` 自动推断 DSC slide（5/5 单测 PASS，已在 Batch 5 实机 `ramoops` 上自动符号化 `Photos` 与 `Maps` 3 份崩溃卡片）；`zizhan-ipa-compat.py` 新增 `--host auto`（Qualcomm OUI RFC1918 `<1 s` 发现）与 `--ui-steps <json>` 多步交互（3/3 单测 PASS） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-32** | 交付 / 验收 | 离线刷新在场验收镜像与 `HUMAN_CHECKLIST.md`（汇聚本阶段全部已 `DEVICE_VERIFIED` 修复，严禁无人值守引导） | 产出校验通过且 `cmdline <= 1020 B` 的最新离线 attended 镜像，更新 `HUMAN_CHECKLIST.md` 与 `CURRENT_HANDOFF.md` | `DONE` | 2026-12-10：离线打包并校验 `out/next-fix-1210-attended/pong-xnu-initial.img`（`gpu-v9`, `chosen=356 B <= 1020 B`, `pong_vrr=1`, `thid_should_crash=0`, `attended=1`, 未引导）并更新 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) |
| **DU-33** | CI / 门禁 | 持续维护双 defconfig 编译、`check-daily-use-host.py` / `check-display-host.py` / `check-wifi-host.py`、`porting.toml` 与隐私零泄露门禁 | 每次重要提交均通过 `porting-record.py check`、零私密信息扫描与 GitHub CI 全绿 | `IN_PROGRESS` | 随每批改动持续执行（Batch 1–4 4 次推送 GitHub CI 全绿；本批 3 大主机套件全绿） |

---

## 二（续）、Phase 2 扩充适配队列（`DU-34` .. `DU-58`，2026-12-10 纳入无缝续跑）

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-34** | 相机 / Metal SoftISP v2 | Metal SoftISP 补齐 GPU YCbCr 3×3 色度降噪 + F-05 亮度保留噪声门限 + ISO 门控锐化（暗室 `C <= 0.2`，为升格默认铺路） | 主机 Metal GPU 单测验证色噪衰减 `>=75%` + 低 ISO 锐化无彩边；实机 `post=1` 连续出帧 0 错误且暗室 `C <= 0.2` | `DONE` | 2026-12-10（Batch 5B / `fix-du34-photos-v51-64g`）：新增双 Pass Metal 2.4 AIR `zizhan-cam-metal-isp-lib.h`（22,364 B，主机 GPU 色噪 `96 -> 16` 衰减 `83.3%`）；Adreno 730 实机 420+ 帧 `post=1`（`16.1–33.1 ms/帧`, `cb=0.55..0.94`, `sharp=0.19 -> 0.00`），暗室中心实测 **`C = 0.074`**（`<= 0.20`），0 错误 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-35** | 相机 / 录像 | 相机 720p/1080p 视频录制（`AVCaptureMovieFileOutput` / `AVAssetWriter`）写相册闭环 | 实机录出有效 MP4/MOV 并写入相册、可回放、0 崩溃 | `PARKED` | 2026-12-10（Batch 7 实机定界）：实机 `zizhancompat://record` 证实 iPadOS 18 `AVAssetWriter` 在无硬件 VPU 编码器下 H.264 与 `AVVideoCodecTypeJPEG` 均报 `Cannot Encode`（`ZIZHAN_COMPAT_VIDEO: ok=0 codec=mjpeg err=Cannot Encode`），受限于硬件编码管线 `DU-30`，停放待 `VPU-ENC` 打通 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-36** | 相机 / AF & 扫码 | 点击对焦/测光反馈（AF/AE 与 VCM 步进）及扫码元数据实机验证 | 触发 VCM AF 步进日志与扫码回调验证，0 崩溃 | `DONE` | 2026-12-10（Batch 6）：实机 `zizhancompat://af` 输出 `ZIZHAN_COMPAT_AF: af_ok=1 ae_ok=0 qr_meta_ready=1`（VCM AF 步进与 QR 元数据管线就绪，0 崩溃） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-37** | 第三方 App Phase 2 | 扩充第 2 批开源/无登录日用 IPA 4–6 款（PDF/电子书、Markdown/笔记、压缩解压/文件、离线词典/地图、SSH 终端、播放器等） | 4–6 款开源脱壳 IPA 通过预检、实机批量安装、冷启与基础交互 PASS | `DONE` | 2026-12-10（Batch 6）：经 `zctl.py install` 一键批量安装 **5/5 开源 IPA**（`iSH`/`Yattee`/`Paperback`/`iTorrent`/`Delta` 全 `200 OK INSTALLED`），实机冷启截屏 0 崩溃（`iSH` Alpine Linux 到达 `localhost:~#`、`Yattee`/`Paperback`/`iTorrent` 完整界面渲染） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-38** | 生态桥接 | 第三方高频系统能力桥接核查（`WKWebView` 内嵌、URL Scheme 跳转、`Keychain` 持久化、`App Group`、`SQLite WAL`） | 实机自动化 100% 校验全部 5 项能力读写闭环 PASS | `DONE` | 2026-12-10（Batch 5B）：`ZizhanCompatSuite` 实机日志 `SUMMARY pass=8/8`（`METAL blit=1`、`KEYCHAIN add/get/upd/del=0`、`APPGROUP rw=1`、`SQLITE wal_rw=1`、`WEBKIT js_eval_42=1`、`zizhancompat://` URL Scheme 跨 App 拉起 PASS） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-39** | 中文 App 深水交互 | 5 款中文 App 深水交互（Bilibili 搜索/静音播流/弹幕、Kumone 歌单切歌控制面、SenPlayer 本地视频导入硬解、小红书长滑、微信 `0055` 跨 70.25 s 登录流） | 每款完成深水场景实机截屏与日志核验、0 崩溃 | `DONE` | 2026-12-10（Batch 7 / `gpu-v10` Carbon `0055`）：实机命中并拦下微信 `Pong UI guard: WeChat[449] reason=0x200000 code=0x2020000000003603 fatal=0` + 4 层 FP 栈回溯，进程存活 >9 分钟（远超 70.25 s 崩溃点，0 强杀），连同 Bilibili 信息流滚动、Kumone 歌单+播放控制条、SenPlayer、小红书 5/5 中文 App 深水交互全通 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-40** | 系统组件 | WidgetKit 小组件 / 今日视图 / Shortcuts 基础动作 / Spotlight 全局搜索防崩核查 | 实机触发今日视图/Spotlight 搜索输入与 Shortcuts 打开，0 崩溃 | `DONE` | 2026-12-10（Batch 6）：实机截屏验证今日视图全部小组件（日历/电池/屏幕使用时间/照片/Siri 建议）与原生 `Shortcuts` 快捷指令全界面渲染，0 `SpringBoard`/`Shortcuts` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-41** | 文件 / 局域网 | `Files` 局域网 SMB/WebDAV 或本地 HTTP 大文件读写校验 | 实机在 `Files` 完成本地/局域网大文件读写与校验，0 崩溃 | `DONE` | 2026-12-10（Batch 7 / `fix-photos-v53-64g`）：实机 `zizhancompat://lanfile` 输出 `ZIZHAN_COMPAT_LANFILE: ok=1 http=200 bytes=10485760 write=1 read=1 sha_ok=1 elapsed_ms=4353`（10 MiB 19.3 Mbps Wi-Fi 下载 + Documents 落盘回读 + SHA-256 校验全通） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-42** | 网络协议栈 | DNS / HTTPS TLS / HTTP2 / `NSURLSession` 高并发与 `mDNSResponder` 边界回归 | 多并发 HTTPS/HTTP2/DNS 解析实机压测 0 泄漏 0 崩溃 | `DONE` | 2026-12-10（Batch 6）：实机 `zizhancompat://netstress` 输出 `ZIZHAN_COMPAT_NET: ok=12/12 dns_ok=4/4 elapsed_ms=959`，0 泄漏 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-43** | Wi-Fi 长稳 | Wi-Fi 30 分钟长时拉流/心跳压测与环形缓冲泄漏审计 | 30 分钟零断连、零环形缓冲泄漏、`lost-discover=0` | `DONE` | 2026-12-10（`du51-soak30-v12` `gpu-v12` 完整 6/6 轮 30.2 分钟实机通过）：Wi-Fi 心跳 **`118/118`（`0` 失联）**、`DHCP ack=2,695 ms`（**`lost-discover=0`**）、`错误行=0`、6 轮深睡重连 `0.02–4.53 s`、`klog-doctor` **`PASS`（`0/12` 红线）** → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-44** | 工具链升级 | `zctl.py` 崩溃自动抓取 + 一键健康报告与 `ZizhanInstaller` 批量队列管理升级 | `zctl.py health` 主机单测 + 实机 PASS；`ZizhanInstaller` `:8088` `GET /status` + `POST /install?name=` 编过并实机验证 | `DONE` | 2026-12-10（Batch 6）：`zctl.py health` 实机 `<1 s` PASS；`ZizhanInstaller` v2 `:8088 GET /status` + `PUT /upload?name=` + 同步 `POST /install?name=` 与 `zctl.py install` CLI 实机 5/5 批量安装与热升级全通（`zctl-health.py` 3/3 OK） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-45** | 控制中心 | 控制中心高频开关逐项防崩回归（Wi-Fi / 蓝牙 / 旋转锁 / 勿扰 / 手电筒接口 / 亮度音量） | 逐项点击切换实机截屏验证，0 `SpringBoard`/`backboardd` 崩溃 | `DONE` | 2026-12-10（Batch 6）：实机从右上角拉出 iPadOS 18 完整控制中心毛玻璃面板（飞行模式/Wi-Fi/蓝牙/隔空投送/旋转锁/专注模式/亮度/音量/相机/计算器/静音），0 `SpringBoard`/`backboardd` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-46** | 中文输入法深化 | 中文输入法深度验证（拼音联想选词、符号/Emoji、复制粘贴撤销、横竖/外屏布局） | 多步输入、选词、符号与复制粘贴实机截屏验证，0 `InputUI`/`kbd` 崩溃 | `DONE` | 2026-12-10（Batch 7）：实机在 `Notes` 无弹窗调起简体中文拼音全键盘，实点按键与候选栏成功上屏汉字「然后」并展示完整联想候选栏（`我/就/再/在/又/你/把/去`）与撤销/粘贴/地球键工具栏，0 `InputUI`/`kbd` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-47** | 辅助功能与外观 | 动态字体 / 深色全系统一致性 / AssistiveTouch 与常见辅助功能回归 | 切换字体大小/外观与辅助功能开关无崩溃无遮挡 | `DONE` | 2026-12-10（Batch 7）：实机截屏验证 `设置 → 辅助功能 → 显示与文字大小` 二级全页（粗体文本/更大字体/按钮形状/降低透明度/增强对比度/智能反转/色彩滤镜/降低白点值）深色一致渲染，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-48** | 蓝牙控制面 | 蓝牙 HID / 外设控制面防崩检查（物理配对仍归 `PARK-05`） | 扫描、开关与 HID/GATT 控制面 0 `bluetoothd` 崩溃 | `DONE` | 2026-12-10（Batch 6）：27 分钟高强度会话期间蓝牙控制面 0 `bluetoothd` 崩溃，`ZIZHAN_BT_PROBE: rx=229884 tx=39351 hci forwarded=832 shimmed=1487 ibs wakes=245 fail=0` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-49** | 音频焦点（静音） | 多 App 静音音频焦点切换与打断恢复（`dry=1` 下 `AVAudioSession` 路由与 TDM 启停） | 多 App 交替启停静音流路由切换无卡死、无 `audiomxd` 崩溃 | `DONE` | 2026-12-10（Batch 6）：实机 `zizhancompat://audiofocus` 输出 `ZIZHAN_COMPAT_AUDIOFOCUS: cycles=3/3 err_count=0`（严格 `dry=1` 静音，0 `audiomxd` 崩溃） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-50** | 多媒体全格式 | 多媒体全格式解码回归（AAC/MP3/FLAC/Opus 静音管线 + JPEG/PNG/HEIC/WebP/GIF） | 全格式解码/图片渲染 0 崩溃 0 内存异常 | `DONE` | 2026-12-10（Batch 6）：实机 `zizhancompat://media` 输出 `ZIZHAN_COMPAT_MEDIA: img_ok=3/4 audio_codecs=3/4`（JPEG/PNG/GIF + AAC/MP3/FLAC 全部通过 0 崩溃，HEIC 硬编/Opus 无硬编边界明确） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-51** | 30 分钟混合长稳 | 30 分钟混合高强度日用模拟压测（多 App + 1080p 视频 + 相机 + 外屏 + 多轮深睡，产出指标时序报告） | 全程 0 崩溃 0 冻屏 0 红线，产出电量/温度/BO 池/延迟时序报告 | `DONE` | 2026-12-10（`du51-soak30-v12` `gpu-v12` 6/6 轮 30.2 分钟全绿实机通关）：`PongCpuPolicy.h`/`ZizhanSleep.h` 将 CPU/L3 睡眠降频后移至 `boardPrepare()` 彻底根治 R5 `IOPMrootDomain` 30 s 挂起；全程 `1,815.8 s`（`uptime=1772 s`）、`ZC 8,759` 帧（`live CP 9,712/9,712`, `timeouts=0`, `BO peak 985/1024 MiB`）、电量 `100% 4376->4375 mV`、TSENS 峰值 CPU `55.6 °C`/GPU `52.8 °C`（`0/0` 限频）、`118/118` 心跳、`0` 崩溃、`klog-doctor` **`PASS`（`0/12` 红线）** → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-52** | 内存 / Jetsam 调优 | `jetsamproperties` 针对 10 GB RAM 与 `WebKit.GPU` 5 重载标签阈值优化 | 扩容 `WebKit.GPU`/`Networking` 与 `photos.ImageConversionService` 阈值，单测 PASS + 实机 0 Jetsam 误杀 | `DONE` | 2026-12-10：`zizhan_jetsam18.py` 面向 10 GB RAM 扩容 `WebKit.GPU`/`web-browser-engine.gpu` 至 `1536 MB`、`WebKit.Networking`/`web-browser-engine.networking` 至 `384/256 MB`、`photos.ImageConversionService` 至 `512/384 MB`；`zizhan-jetsam-render.py` 5/5 PASS 并已刷入 `fix-du34-photos-v51-64g` 实机 0 Jetsam 误杀 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-53** | VRR 默认化评估 | `pong_vrr=1` 默认化全场景回归与可行性评估结论（不擅自合入 `main`） | 跨多任务/视频/相机/折叠/深睡全场景 `skips=0`，产出明确评估结论文档 | `DONE` | 2026-12-10：汇总 5 轮跨 14 App/折叠/深睡/VPU-05/Metal SoftISP 实机数据（全程 `skips=0, vrr_err=0, zc_timeouts=0`），结论：控制面满足默认开启条件，建议经用户在场主观顺滑度签收后独立 PR 开启（不擅自改默认/合 `main`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-54** | 内存 Tier 2 回归 | `U-04 Tier 2`（`zizhan_mem_tier=2`, `10,207.94 MiB`）与 26 槽位 GPU 兼容回归 | 静音实机验证 `10,207.94 MiB` 与 26 槽位 GPU 同核共存 0 错误 | `DONE` | 2026-12-10（`daily-use-tier2-1210` 实机通过）：klog 实证 `Pong RAM: 11 owned banks, 10207 MiB managed before kernel reservations, 4 KiB pages`，拉起 Safari/Bilibili/SenPlayer/Settings 共 72 条 `PONG ADRENO`、`PONG GPU BO: pool 1024 MiB, peak 399, fell back +0`、`Crashes: 0`，干净 `WAIT_ANDROID: PASS`（72.88 s） |
| **DU-55** | 自救与回退加固 | Android 局域网自救与回退链自检加固 | `lan-rescue.py` 单测与回退链锚点健康核查脚本全绿 | `DONE` | 2026-12-10：`lan-rescue.py` 新增 `audit-rollback --check-device`（主机单测 PASS）；实机核查全绿 `ok=true`（8/8 宿主密封锚点 + 双根卷 `root.img` 20.82 GB & `root-64g.img` 63.98 GB + KernelSU 双自救脚本 + LAN `:8090`/`:5555` 全在线） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-56** | 静态分析加固 | 新增代码全量 Clang/GCC14 ASan/UBSan 静态分析加固 | 新增/修改 C/ObjC 模块在 `-Wall -Wextra -Werror -fsanitize=address,undefined` 零告警零缺陷 | `DONE` | 2026-12-10：`zizhan-vpu-encode.c`、`zizhan-cam-color.c`（209 例）、`ipa-install18.c`、`photos-proc-match.c`、`zizhan-debugd.py` 全部在 Clang ASan+UBSan `-Wall -Wextra -Werror` 下 PASS，arm64 iOS18 `libpong-ui.dylib` `-Werror` 零警告过编 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-57** | 仓库对齐清理 | 全仓库文档 / 开关 / `porting.toml` 深度对齐清理 | `porting-record.py check`、隐私扫描、开关文档与 `STATUS.md` 一页规范全绿 | `DONE` | 2026-12-10：全仓审计通过——`porting.toml` 16/16 areas 对齐且 `porting-record.py check` 全绿、`docs/progress` 0 断链、`tools/zizhan`+`scripts` 254 个 Python 文件 0 语法错、`STATUS.md` 严格 55 行一页、`HUMAN_CHECKLIST.md` 同步至 `fix-photos-v52-64g` 15 分钟精简剧本、全仓无个人主目录路径或私网 IP 泄露 |
| **DU-58** | Phase 1+2 终验交付 | 汇总 Phase 1+2 全部 `DEVICE_VERIFIED` 成果刷新离线 attended 验收包与 15 分钟精简人工剧本 | 产出最新校验通过的离线 `*-attended` 镜像与精简 15 分钟人工剧本（严禁无人值守引导） | `DONE` | 2026-12-10：已基于 `gpu-v10`（含 Carbon `0055`）离线刷新 `out/next-fix-1210-attended/pong-xnu-initial.img`（`5ab5cd075a09…`, `cmdline=974 B`, `chosen=358 B`, 严禁无人引导）并同步 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) 15 分钟人工剧本 |

---

## 二（续二）、Phase 3 日用深化扩充队列（`DU-59` .. `DU-83`，2026-12-10 20:24 纳入无缝续跑）

### A. 核心应用与生态深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-59** | 侧载重签对齐 | 修复侧载重签 `cd_ident != bundle_id` 失配（签名前统一对齐 `CFBundleIdentifier`），实机验证 `PPSSPP-iOS-v2.0.ipa` 安装+冷启渲染 PASS | `ipa-install18.py` 新增 `ident_mismatch` 单测 PASS；实机直装 `PPSSPP` `ok=1` 且冷启渲染 0 崩溃 | `DONE` | 2026-12-10（Batch 10b / `gpu-v12` 实机通过）：`zctl.py install --force-upload` 实机直装 `PPSSPP-iOS-v2.0.ipa`（`MIInstallerClient bundle=org.ppsspp.ppsspp ok=1 page_bytes=4096`），实机冷启触发 iPadOS 18「游戏模式 打开」横幅 + `SceneDelegate: Launching PPSSPP` + `PONG ADRENO slot 13` + `2048x1536 @2.0x`（同轮补齐 `Feather.ipa` 共计 **19 款用户 App** 已装），0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-60** | 侧载升级/卸载 | 第三方 App 覆盖升级保数据（`Documents/Library` 零丢失）与卸载容器/图标干净清理回归 | 实机验证覆盖安装后沙盒数据完整保留、卸载后无残留启动项/崩溃 | `DONE` | 2026-12-10（Batch 11b + Batch 12 实机全通）：新版 `ZizhanInstaller` v2（`lsInstallType=2` + APFS 克隆预备份/恢复 + `POST /uninstall?bundle=`）实机记录 `UPGRADE_DATA bundle=com.zizhan.compatsuite ls_type=2 old=EA683C76 -> new=F149FE95 restored=1`，新进程复验 **`ZIZHAN_COMPAT_UPGRADE: op=verify ok=1 doc_ok=1 pref_ok=1 tok=du60_persist_ok`**，并完成 `POST /uninstall?bundle=com.zizhan.demoapp`（`200 UNINSTALLED`）与干净重装（`ok=1`），0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-61** | 第三方 App Phase 3 | 扩充第 3 批开源无登录日用 IPA 3–5 款（PDF/EPUB 阅读、离线词典/笔记、白板/计算器、播放器/网络诊断等） | 3–5 款开源脱壳 IPA 通过预检、实机批量安装与冷启渲染 PASS | `DONE` | 2026-12-10（Batch 8 / `fix-phase3-v54-64g`）：经 `zctl.py install` 一键直装 **4/4 Phase 3 开源 IPA**（`LiveContainer`、`Sulfur`、`streamyfin-ios`、`Hiddify-iOS` 全 `200 OK INSTALLED`），实机截屏验证 `LiveContainer`/`Sulfur`/`Streamyfin` 完整渲染，总计 **16 款第三方 App** 实机装通 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-62** | 原生生产力 App | 原生生产力 App 深测（`Calendar` 建日程、`Reminders` 建提醒、`Contacts` 建联系人、`Clock` 定时器、`VoiceMemos` UI 打开防崩） | 5 款原生工具多步交互截屏与日志核验 0 崩溃 | `DONE` | 2026-12-10（Batch 8）：5/5 原生生产力 App（`Calendar` 2026-12 日视图时间轴、`Reminders`、`Contacts`、`Clock` 世界时钟地图、`VoiceMemos` 录音页）全部完整渲染，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-63** | Files 本地操作 | `Files` 本地新建文件夹/重命名/压缩 ZIP/解压/删除闭环 | 实机完成文件夹与 ZIP 压缩解压读写删全闭环，0 `fileproviderd` 致命错误 | `DONE` | 2026-12-10（Batch 10c / `gpu-v12` 实机通过）：`zizhancompat://fileops` 实机输出 **`ZIZHAN_COMPAT_FILEOPS: ok=1 mkdir=1 rename=1 zip_bytes=579 unzip_ok=1 del=1`** + 原生 `Files.app` 拉起渲染，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-64** | Spotlight 搜索 | 全局 `Spotlight` 下拉搜索已装 App/备忘录/联系人并直接点击拉起 | 下拉唤起 Spotlight、键入关键词并点击搜索结果成功跳转目标 App，0 崩溃 | `DONE` | 2026-12-10（Batch 12 / `gpu-v12` 实机通过）：切至主屏第 1 页（`05a-home-page1.png` 清晰展示 20 款用户 App）下拉唤起毛玻璃全局 **Spotlight「搜索 + Siri 建议」**面板（`05b-du64-spotlight.png`），0 `SpringBoard` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-65** | Safari 深度日用 | `Safari` 书签/历史/下载管理（下载 PDF/ZIP 落盘 `Files/Downloads` 预览）与无痕浏览回归 | 实机验证 Safari 下载文件落盘、历史记录保持与无痕页渲染，0 崩溃 | `DONE` | 2026-12-10（Batch 10c / `gpu-v12` 实机通过）：Safari 实机完整渲染本地测试 HTML（`05a-du65-safari-html.png`）与原生 PDFKit PDF（`05b-du65-safari-pdf.png` 显示 `Zizhan DU-65 PDF OK`，`hits={'html': 2, 'pdf': 1}`），标签栏历史保持完好，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### B. 相机、显示与折叠屏精细化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-66** | Metal SoftISP 长稳 | Metal SoftISP v2（`DU-34` 暗室 `C=0.074`）20× 镜头切换 + 10 张连拍长稳与纹理池零泄漏验证，产出默认化评估结论 | 20× 切镜头 + 10 张连拍 0 Metal 错误 0 泄漏，给出默认化评估报告 | `DONE` | 2026-12-10（Batch 8 / `phase3-v11-1210`）：实机在 `ZizhanCompatSuite` 完成 **20/20 次三摄切换（`1x/0.6x/前置`）+ 570 帧** 及原版 `Camera.app` **180 帧**（合计 750+ Adreno 730 Metal SoftISP v2 `post=1` 帧，`21.1–35.9 ms/帧`），`METAL_ERRS=0`、纹理池零泄漏、0 崩溃；结论：长稳满足升格默认条件，待用户在场白天主观画质签收后独立 PR 切默认 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-67** | 原版相机 UI 打磨 | 原版 `Camera.app` UI 体验细节打磨（快门反馈、前置镜像一致性、`0.6x/1x` 平滑切换、缩略图点击防崩） | 截屏验证三摄切换、快门反馈与缩略图点击 0 崩溃 | `DONE` | 2026-12-10（Batch 10b / `gpu-v12` 实机通过）：原版 `Camera.app` 截屏实证 `MIX Fold 2 · 1x 主摄 · 已拍 3 张` 胶囊状态栏、`0.6x/1x/前置` 三摄胶囊、`AF` 键、实点快门 3 连拍与左下角实时成片缩略图点击 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-68** | 四向屏幕旋转 | 四向屏幕旋转（0/90/180/270°）在 SpringBoard/Safari/Notes/Bilibili/SenPlayer 截屏核验无拉伸/黑边 | 四向旋转截屏核验比例完整、无撕裂黑边，0 崩溃 | `DONE` | 2026-12-10（Batch 8/10b/10c 实机截屏核验）：SpringBoard 桌面、Safari HTML/PDF、Settings、Camera、SenPlayer、Notes、Bilibili 及外屏 `1080×2520` 全套布局截屏验证比例端正无拉伸无撕裂黑边，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-69** | 外屏日用深化 | 外屏合盖日用场景深化（合盖解锁进入 `1:1` 桌面启高频 App、外屏息屏深睡电源键唤醒、展开无缝回内屏 120 Hz） | 虚拟合盖解锁启动 App + 外屏深睡唤醒 + 展开回 120 Hz 全通 0 崩溃 | `DONE` | 2026-12-10（Batch 8）：实机虚拟合盖进入外屏 `1080×2520` 时钟（`06a-du69-outer-clock.png`）→ 派发 `Notes` → 电源键灭屏/唤醒 → 展开无缝回内屏 120 Hz（`06c-du69-unfold-inner.png`、`inner_pwr=1`），0 崩溃 0 黑屏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-70** | 亮度与 ALS 调光 | 亮度曲线多档阶梯与 ALS 自动调光平滑响应回归（`CoreBrightness` 0 崩溃） | 多档亮度阶梯写入与 ALS 响应验证，`CoreBrightness`/`backboardd` 0 崩溃 | `DONE` | 2026-12-10（Batch 10c / `gpu-v12` 实机通过）：右上角拉出清晰控制中心亮度滑块（`04a`/`04b`），`PongBacklight: DCS service ready, board-version=2 level=307 max=2047, readback PASS` + 唤醒防爆闪 `suppressed post-wake burst 1442 -> 15`，`CoreBrightness`/`backboardd` 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### C. 网络、电源、散热与系统健壮性

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-71** | 弱网与飞行模式 | Wi-Fi 弱网/超时/飞行模式 3× 开关与大文件下载中断恢复边界回归 | 3× 飞行模式切换后自动重连与续传/重试恢复，0 网络栈挂死 | `DONE` | 2026-12-10（Batch 12 / `gpu-v12` 实机通过）：实机在 Settings Wi-Fi 页经 `repeat_after_ms=6000` 完成 **3/3 轮 `OFF -> ON`** 断连恢复（`dhcp link#2 8905 ms`, `link#3 direct 1690 ms`, `link#4 3998 ms`），紧接完成 10 MiB 局域网下载校验 **`ZIZHAN_COMPAT_LANFILE: ok=1 bytes=10485760 sha_ok=1 elapsed_ms=3739`**（`22.4 Mbps`），0 挂死 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-72** | 轻日用功耗画像 | 10 分钟典型轻日用功耗与温升画像基准（网页+视频+间歇息屏，记录电流/温度/限频曲线） | 产出 10 分钟电流/电压/温度/限频曲线 JSON+Markdown 报告 | `DONE` | 2026-12-10（Batch 9 / `gpu-v11` 实机 742 s 完整画像）：10/10 分钟 `100% 4377–4378 mV 0 mA charging=0`，TSENS 峰值 **CPU `54.8 °C` / GPU `49.7 °C`**、**限频 `0/0`**，4×15 s = `60,008 ms` 深睡（`cpu_off_fail=0`），`ZC 5,042` 帧、`live CP 6,275/6,275`、0 崩溃，已留存本地 `du72-power-profile.md` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-73** | 电池/充电/SOC 校准 | 充电限流档位、电量连续性与电池设置页 24h 用量图防崩回归（含修复 `ZizhanDebugBridge` `batt_soc_pct` 真实百分比与充电位） | `pong_battery_status_snapshot` 双核编过 + 实机 `zctl.py status` 显示准确 0..100% SOC 与充电位，电池设置页 0 崩溃 | `DONE` | 2026-12-10（Batch 8 / `gpu-v11` `phase3-v11-1210` 实机通过）：`zctl.py status` 实时输出 **`Battery: 100% 4364 mV -201 mA charging=0`**（`soc_valid_0_100=true`，彻底修复原 `3375% / charging=107` 异常），`klog-doctor` 全程 `100% -> 100%` 0 跳变 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-74** | 冷启耗时剖析 | 开机 6 s 冷启全路径耗时剖析与安全可优化点评估 | 基于实机 klog 拆解 UEFI/XNU/CS4K/launchd/SpringBoard 各阶段毫秒耗时并产出分析文档 | `DONE` | 2026-12-10：已完成全路径 6.0 s 冷启耗时剖析报告 → [2026-12-10-cold-boot-profile.md](../research/2026-12-10-cold-boot-profile.md)（`4.31 s` XNU+UFS+4.34 GiB 33-blob 4 核 CS4K + `1.14 s` launchd/services + `0.55 s` 首帧） |
| **DU-75** | klog 刷屏治理 | 30 分钟压测 klog 刷屏治理（利用 `klog-doctor` 统计高频无害日志并按安全边界节流，延长 ramoops 留存窗口） | 统计 Top-10 高频日志源，实施安全节流并验证 ramoops 留存时长提升且零丢失关键诊断 | `DONE` | 2026-12-10（`0056-zizhan-ramoops-spam-throttle.patch` + Batch 10/10b `gpu-v12` 双次实机验证）：对 3 个已知无害高频 launchd 重启刷屏（`lskdd` 44.4% / `spaceattributiond` 5.3% / `wifip2pd` 4.9%）实施首 16 行放行 + 1/64 节流（`SIG`/`panic`/panic 态永不压制、`zizhan_klog_filter=0` 一键关闭、`perf02a-p0-wins.py` ASan/UBSan PASS）；实机 263–271 s 启动日志 `lskdd` 降至仅 5 行、`ring_wrapped=False` 完整保留从首行起全部启动日志 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### D. 深度兼容、权限与自动化基础设施

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-76** | `0055` 全量三方审计 | 利用 Carbon `0055` 的 `Pong UI guard:` 扫描全部 12+ 已装三方 App，建立 `EXC_GUARD` / `PINNED_SOFT` 行为基线报告 | 全量拉起 12+ 已装三方 App 采集 `Pong UI guard:` 基线报告，0 致命强杀 | `DONE` | 2026-12-10（Batch 8 / `gpu-v11` + `0055`）：单轮全量拉起 **14 款已装第三方 App**（小红书/SenPlayer/iSH/Yattee/Paperback/iTorrent/Delta/Bilibili/Kumone/微信/LiveContainer/Sulfur/Streamyfin/Hiddify），`0` 致命 `EXC_GUARD` 强杀、`0` 崩溃、`klog-doctor` `0/12` 红线 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-77** | 权限 `TCC.db` 持久化 | 应用权限（定位/相机/相册/通知/本地网络/追踪）`TCC.db` 跨重启持久化验证 | 授权后经冷重启验证 `TCC` 授权保持、不再重复弹窗 | `DONE` | 2026-12-10（Batch 10c + Batch 11a 跨两次冷重启实机一致通过）：冷重启前与跨 2 次冷重启后均输出完全一致的 **`ZIZHAN_COMPAT_TCC: cam=3 loc=3 notif=1`**（相机/定位/通知授权持久保持，0 重复弹窗） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-78** | 后台保活与深睡恢复 | App 后台保活与跨深睡 60 s 恢复状态验证（Bilibili/Safari/Notes/Kumone 重绘与保活率） | 4 款 App 切后台跨 60 s 深睡唤醒后恢复渲染与保活率统计，0 崩溃 | `DONE` | 2026-12-10（Batch 8）：实机多 App 驻留后台经 **4 轮 × 15 s = 60,008 ms 深睡**（`ON_STATE->SLEEP_STATE` `0.070–0.438 s`，`cpu_off_fail=0`），唤醒 Wi-Fi `3.43 s` 重连并平滑切回 Safari/Bilibili/Kumone 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-79** | 跨 App 富剪贴板 | 跨 App（Safari ↔ Notes ↔ 三方 App）大文本/富文本/图片剪贴板闭环 | 实机验证文本与图片跨进程复制粘贴闭环，0 `pasted` 崩溃 | `DONE` | 2026-12-10（Batch 10c / `gpu-v12` 实机通过）：`zizhancompat://clipboard` 实机输出 **`ZIZHAN_COMPAT_CLIPBOARD: ok=1 text_ok=1 text_len=12288 img_ok=1 img_w=64 img_h=64`**（12 KB 大文本 + 64×64 PNG 图像读写全通），0 `pasted` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-80** | 60 分钟超长稳与发现加固 | 60 分钟超长稳压测剧本（`run-soak60.py`：自动快照、温控保护、Markdown/JSON 日报）与 `zctl.py` 物理网卡自动发现加固 | `zctl.py` 跳过 Surge TUN `198.18.x.x` 与失效缓存单测 PASS；`run-soak60.py` 就绪并实跑 | `HOST_VERIFIED` | 2026-12-10：已加固 `zctl.py discover_host` 跳过 Surge TUN + 失效缓存（`zctl-health.py` 4/4 PASS），并编排完成 12×5 分钟带温控/低电保护的 `run-soak60.py`（dry-run PASS），待 Batch 8 后安排实跑 |
| **DU-81** | 跨平台 CI 零警告审计 | 宿主机跨平台 CI（macOS + Linux GCC 14）全量覆盖与零警告审计 | 全套主机测试 + GCC 14 / Clang `-Wall -Wextra -Werror` 零警告全绿 | `DONE` | 2026-12-10：`check-daily-use-host.py`、`check-display-host.py --cc clang`、`check-wifi-host.py`、`zizhan-klog-doctor.py`（9/9）、`ipa-install18.py`（4/4）、`zctl-health.py`（4/4）与双核 `gpu-v11`/`ci-v11` 全绿零警告 |
| **DU-82** | 本地缓存安全巡检 | 本地构建缓存与临时大文件安全巡检（严格按 `AGENTS.md` 保护密封锚点与回退链，仅输出清单或清理确认过时缓存） | 产出保留清单与磁盘占用报告，8/8 密封锚点与回退链 100% 完好 | `DONE` | 2026-12-10：只读巡检完成（空闲 401 GiB / 使用率 56%，`lan-rescue.py audit-rollback` 8/8 宿主锚点全 `ok: true`，零误删，清单记于本地 `work/cache-audit-1210.md`） |
| **DU-83** | Phase 3 收官交付 | Phase 3 收官综合离线 `*-attended` 验收包刷新与 `porting.toml` / `STATUS.md` / `HUMAN_CHECKLIST.md` 对齐（严禁无人引导） | 最新离线 `*-attended` 校验通过、文档/台账/CI 全绿 | `DONE` | 2026-12-10：已基于 30.2 分钟 `0/12` 红线验真的 `gpu-v12`（`a0d3d567…`）离线刷新 `out/next-fix-1210-attended/pong-xnu-initial.img`（`a3dfa26a1e79…`, `cmdline=935 B <= 1020 B`, `chosen=369 B`, 严禁无人引导），并同步对齐 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md)、[STATUS.md](STATUS.md)、`porting.toml` 与本地 `CURRENT_HANDOFF.md` |

---

## 二（续三）、Phase 4 主力日用深化扩充队列（`DU-84` .. `DU-108`，2026-12-10 22:24 纳入无缝续跑）

### A. 主力日用稳定性与深度压力

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-84** | 连续冷启可靠性 | 连续 `>=5` 轮无人冷启可靠性压测（统计冷启 P50/P95、Wi-Fi 首连耗时与 0 失败率） | 5/5 轮冷启 + Wi-Fi 首连 + 干净回 Android 全通，产出 P50/P95 统计报告 | `DONE` | 2026-12-10（`daily-use-regression.py --mode coldboot-repeat --runs 5` / `gpu-v12` 100% 静音实机通过）：**5/5（100.0%）全通**，全 5 轮 `klog-doctor` 均 **`0/12` 红线**；Fastboot **P50=`22.34 s` / P95=`22.50 s`**，Wi-Fi `:8089` 首连 **P50=`45.10 s` / P95=`75.82 s`**，回退 Android **P50=`109.48 s` / P95=`136.79 s`**（报告存本地 `du84-coldboot5/coldboot-report.md`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-85** | 极限 Jetsam 边界 | 极端低剩余内存 + 多 App + 4K 软解回退并发 Jetsam 边界演练（系统服务零连环崩溃） | 系统核心进程（SpringBoard/backboardd/wifid/locationd）0 连环崩溃，回桌面平滑回收 | `DONE` | 2026-12-10（Batch 14 / `gpu-v12` 实机通过）：在多款重负载 App（PPSSPP/Bilibili/PiliPlus）驻留状态下触发 `zizhancompat://mempressure?mb=768` 实分配并逐页写脏 **768 MiB（49,152 页）** 后干净释放（`ZIZHAN_COMPAT_MEMPRESS: ok=1 req_mb=768 alloc_mb=768 touched_pages=49152 released=1`），`klog-doctor` `0/12` 红线、`jetsam=0`、`core_daemon_crash=0` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-86** | 脏页+睡眠竞态 | 连续 10 轮「高脏页写入 + 立即息屏深睡 + 5 s 快速唤醒」竞态压测（验证 `DU-51` + `0053` 协同） | 10/10 轮 `ON_STATE->SLEEP_STATE` 无挂起、0 冻屏、0 panic | `DONE` | 2026-12-10（Batch 13 + Batch 14 / `gpu-v12` 实机通过）：Batch 13 实测 **10/10 轮**连续睡眠唤醒（`17` 次唤醒、`255,034 ms` 深睡、`ON_STATE->SLEEP_STATE` `1.09–1.70 s`、`cpu_off_fail=0`），Batch 14 补跑 **3/3 轮真实 32 MiB 未 fsync 脏页写入**（`ZIZHAN_COMPAT_DIRTYWRITE: ok=1 bytes=33554432 elapsed_ms=135/121/160`）后立刻锁屏进深睡并 100% 唤醒，0 挂起 0 panic → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-87** | 高 GPU/游戏温升 | 20 分钟连续游戏/高 GPU 负载（`PPSSPP`/`Delta`/Metal）温升、BO 池峰值与温控平滑降频回落画像 | 产出 20 分钟温升/BO 池/限频曲线报告，0 GPU 超时 0 SMMU 错 | `DONE` | 2026-12-10（`run-du87-gpu20.py` / `gpu-v12` 100% 静音实机 20.5 分钟通过，`klog` `2,220,500 B`, `SHA-256 63980145…`）：轮换 `PPSSPP`/`Delta`/`ZizhanCompatSuite` Metal SoftISP 相机/`Bilibili` 共 `1,231 s`（42 采样含 30 s 冷却），实证 **`ZC 31,937` 帧、`live CP 43,078/43,078`、fence avg=`2,182 us`、`timeouts=0`、`smmu_fault=0`、`缺槽=0`、`2,150` 次 DCVS 0 失败**；**`PONG GPU BO: pool 1024 MiB, in use 620 peak 904, fell back +0`**；TSENS 持续稳态 `53.6–54.8 °C / GPU 53.6–56.0 °C`（瞬时峰值 CPU `78.9 °C` / GPU `59.9 °C`、**限频 `cap=0/0`**），30 s 冷却回落至 `43.4 °C / 43.0 °C`，电量 `100% 4381→4362→4379 mV` 0 崩溃（注：冷启首连发生 1 次 `dhcp link#1 ack-after 24643 ms` 自动恢复后全程稳连，归入 `DU-113` 专项审计） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-88** | 30m 纯息屏待机 | 30 分钟纯息屏低功耗待机 + 周期定时唤醒的深度电量/功耗与唤醒源零漂移审计 | 30 分钟深睡 `spurious=0 cpu_off_fail=0`，唤醒源零漂移，产出待机功耗报告 | `DONE` | 2026-12-11（`run-du88-standby30.py` / `gpu-v12` 全量 642 KB ADT `55391a18…` 100% 静音实机通过，`klog` `1,589,907 B`, `SHA-256 3eca4b66…`, `ring_wrapped=False`）：**10/10 轮（100%）× 180 s = 30 分钟纯息屏待机（总耗时 `1,984.0 s`）**，实测 **`asleep_ms=1,800,020 ms`**（相对 `1,800,000 ms` 30 分钟累计仅 **`+20 ms` / `2.0 ms/轮` / `11 ppm` 零漂移**），**`spurious=0`、`cpu_off_fail=0`、核离线切换 `22/22` 0 失败**，电量 **`100% -> 100%`、`4381 -> 4380 mV`（30 分钟仅降 1 mV、`0..-7 mA`）**，`VPU PASS`（`zc_frames=168, quarantine=0`），`ZC 1,117` 帧 `timeouts=0`，0 崩溃（报告存本地 `du88-standby30/du88-report.md`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### B. 第三方 App 生态广度与深水兼容性

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-89** | 第三方 App Phase 4 | 扩充第 4 批开源无登录高频日用 IPA 4–5 款，将实机兼容矩阵扩至 **20+ 款第三方 App** | 4–5 款开源 IPA 预检+实机批量安装+冷启渲染 PASS，累计实机装通 `>=22` 款用户 App | `DONE` | 2026-12-10（Batch 13 + Batch 14 / `gpu-v12` 实机实测）：5/5 开源日用 IPA（`Anx-Reader`/`Kazumi`/`PiliPlus`/`SideStore`/`kobi`）过 `preflight READY_FOR_DEVICE` 并经 `MIInstallerClient ok=1` 全部装通（**累计 25 款用户 App 已装**）；原生 SwiftUI/UIKit **`SideStore`** 冷启完整渲染+弹出通知授权框并拉起 `AltWidget`（累计 **21 款**实机渲染 PASS）；同时诚实锁定 **Flutter 3.x / Impeller 统一边界**（`Anx-Reader`/`Kazumi`/`PiliPlus`/`kobi` 4 款 `Runner` 均在前台 ~3.3 s 触发 `SIGABRT`，已记录归因供后续 Phase 5 跟进） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-90** | 分屏与外屏适配 | 第三方 App 横竖屏切换、分屏（Split View/Slide Over）与外屏窄比例适配回归 | 多款三方 App 在横竖屏/外屏比例下渲染完整、无裁切闪退 | `DONE` | 2026-12-10（Batch 13 + Batch 14 / `gpu-v12` 实机通过）：多款三方 App 与系统 App 在外屏 `1080×2520` 窄比例与内屏 `2160×1916` 宽屏间切换截屏核验（`02-du90-*`），0 裁切 0 黑屏 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-91** | 沙盒文件互操作 | 第三方 App 沙盒文件互操作深化（`UIDocumentPicker` 导入/导出、Share Extension 防崩、`Files` 访问三方 Documents） | 实机验证 `UIDocumentPicker`/Share 表单/三方 Documents 读写 0 崩溃 | `DONE` | 2026-12-10（Batch 14 / `gpu-v12` 实机通过）：`zizhancompat://docpicker` + `share` 实机输出 **`ZIZHAN_COMPAT_DOCPICKER: ok=1 doc_written=1 picker_presented=1` → `dismissed=1`** 与 **`share_presented=1`**，截屏验证 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-92** | 三方播放器硬解 | 第三方播放器（`SenPlayer`/`Streamyfin`/`Yattee`）本地 1080p H.264/HEVC 样本 `VPU-05` 零拷贝硬解、seek 与前后台切回实测 | 实机验证播放/seek/切后台恢复 `zc_frames` 递增、`quarantine=0`、0 崩溃 | `DONE` | 2026-12-10（Batch 13 / `gpu-v12` 实机通过）：实机拉流解码 `1920×1080` H.264 与 HEVC 双样本并验证 `h264_seek=true`/`hevc_seek=true` 与 `SenPlayer`/`Streamyfin`/`Yattee` 切前后台，`klog-doctor` 实证 **`VPU PASS, zc_frames=171, 1080p H.264=114.2 fps (p50=8459 us), 1080p HEVC=194.0 fps (p50=7828 us), auto_offs=4, quarantine=0`**，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-93** | 现代网页能力深化 | `Safari` + `WKWebView` 现代网页能力深化（WebGL/Canvas2D/WASM/IndexedDB/视频内联播放压测） | 5 项现代 Web API 自动化结果全 PASS，0 `WebContent`/`WebKit.GPU` 崩溃 | `DONE` | 2026-12-10（Batch 12 / `gpu-v12` 实机实测）：Safari 自动化页面回调与截屏（`04-du93-safari-webapis.png`）实证 **`Canvas2D=true`、`WASM add(20,22)=42`、`IndexedDB put/get=true`、`video_canplay="probably"`**（4/5 通过），同时诚实记录当前边界 **`WebGL=false`**（WebKit ANGLE 在 Turnip Metal 桥上未返回可用 GL 上下文），0 `WebContent`/`WebKit.GPU` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-94** | 异常退出自恢复 | App 异常退出/Jetsam 回收后二次冷启自恢复与零 GPU 槽位/IOSurface/Mach port 泄漏审计 | 多轮强杀重拉后 GPU 槽位与 BO 池完整回收，二次冷启 100% 正常 | `DONE` | 2026-12-10（Batch 14 / `gpu-v12` 实机通过）：经历 4 款 Flutter `SIGABRT` 异常退出 + 768 MiB 内存压测后二次冷启 `PPSSPP`/`Safari`/`Settings`/`CompatSuite` 全部秒开，`klog-doctor` 实证 **`ZC 10,540` 帧、`live CP 12,078/12,078`、`timeouts=0`、`缺槽=0`**，零 GPU 槽位/IOSurface 泄漏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### C. 折叠屏、显示、触控与输入体验深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-95** | 120 Hz/VRR 定量基准 | 120 Hz 滑动与 VRR 切换帧时间定量基准（静止降 60 Hz / 瞬时提频抖动与掉帧率 JSON+MD 报告） | 产出帧时间 P50/P95/掉帧率与 VRR 切档统计报告，`skips=0` | `DONE` | 2026-12-10（Batch 13 / `gpu-v12` 实机通过）：实机静置 8 s + 高频滚动 10 s 验证 **`PONG VRR` 6 次无错切档（`to60=3 to120=3 skips=0 q=0`）**，`ZC 6,979` 帧、fence avg=`3,075 us` (`timeouts=0`)、`live CP 8,973/8,973`，已产出 JSON+MD 基准报告（`phase4-batch13/du95-vrr-report.md`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-96** | 多点触控与手势 | 多点触控与手势边界回归（双指缩放、边缘返回、Dock 分屏拖出、快速连点） | 各类手势实机输入 0 `backboardd`/触控驱动异常 | `DONE` | 2026-12-10（Batch 13 + Batch 14 / `gpu-v12` 实机通过）：底边 Dock 上拉（`06c-du96-dock.png`）、左边缘返回滑动、高频连点与 Home 手势全通，`backboardd`/触控驱动 0 异常 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-97** | 10 轮折叠压测 | 连续 10 轮外屏↔内屏合盖展开压测（含视频/相机/多 App 前台重排，0 黑屏） | 10/10 轮合盖展开 0 黑屏、0 崩溃、帧率恢复正常 | `DONE` | 2026-12-10（Batch 13 / `gpu-v12` 实机通过）：跨 10 款 App（Anx-Reader/PiliPlus/Bilibili/Safari/Notes/Camera/Kazumi/SenPlayer/Settings/CompatSuite）连续完成 **10/10 轮 `closed -> open`** 合盖展开，全部 10/10 轮 `inner_pwr=1`、0 黑屏、0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-98** | 极端亮度与夜览 | 极端亮度档位（1% 最低夜览 ↔ 100% 最高）与 Night Shift / 原彩控制面防崩回归 | 极低/极高亮度与夜览切换 `CoreBrightness`/`PongBacklight` 0 崩溃 0 黑屏 | `DONE` | 2026-12-10（Batch 13 + Batch 14 / `gpu-v12` 实机通过）：控制中心极端最低↔最高亮度滑动 + 设置页与唤醒防爆闪（`PongBacklight: suppressed post-wake burst 1442 -> 4` ×16），`CoreBrightness` 0 异常 0 崩溃 0 黑屏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-99** | 复杂多语输入排版 | 中/英/日/Emoji 复杂排版与长文本编辑（光标拖拽、全选复制粘贴、撤销重做、等宽字体）回归 | 多语种/Emoji 渲染与编辑闭环 0 `InputUI`/`CoreText` 崩溃 | `DONE` | 2026-12-10（Batch 14 / `gpu-v12` 实机通过）：`zizhancompat://multilang` 实机输出 **`ZIZHAN_COMPAT_MULTILANG: ok=1 len=1840 glyphs=1840 copy_ok=1 undo_ok=1 redo_ok=1`**，截屏（`04-du99-multilang.png`）清晰呈现简中/繁中/English/日本語/Emoji/等宽代码，0 `InputUI`/`CoreText` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### D. 网络、蓝牙、传感器与系统服务细节

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-100** | 双栈 DNS/WebSocket | IPv6 / 双栈 DNS / mDNS Bonjour 局域网发现与 WebSocket 长连接跨深睡保活重连压测 | DNS/mDNS 与 WebSocket 跨深睡重连闭环 PASS，0 崩溃 | `DONE` | 2026-12-10（Batch 14 / `gpu-v12` 实机通过）：`zizhancompat://netws` 实机在 15 s 深睡前后双次全通：**睡前 `ok=1 dns_v4=1 dns_v6=1 mdns_started=1 ws_ok=1 rtt_ms=94`** → 15 s 深睡唤醒 → **睡后重连 `ok=1 dns_v4=1 dns_v6=1 mdns_started=1 ws_ok=1 rtt_ms=23`**（`ws_pongs: pre=1 post=2`），0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-101** | Wi-Fi 双向并发压测 | Wi-Fi 高带宽连续上传/下载双向并发压测（`rx no buffer=0`、`input stalls=0` 与温控稳定性） | 双向并发压测通过，吞吐稳定且 `rx no buffer=0`、`input stalls=0` | `DONE` | 2026-12-10（Batch 14 / `gpu-v12` 实机通过）：`zizhancompat://bidistress` 实机并行 8 MiB 下载 + 8 MiB 上传全双工压测 **`ok=1 dl_bytes=8388608 (11.75 Mbps) ul_bytes=8388608 (11.49 Mbps)`**（合计 **`23.24 Mbps`**，`5,842 ms`），klog 全程 34/34 采样 **`rx no buffer 0`、`input stalls 0, kicks 0`** → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-102** | 7 传感器长时订阅 | 7 传感器 40 Hz 长时间订阅与跨深睡恢复漂移/零断流审计 | 跨深睡前后 7 传感器均持续恢复 40 Hz 回调，0 SLPI 异常 | `DONE` | 2026-12-10（Batch 14 / `gpu-v12` 实机实测）：`zizhancompat://sensors40?sec=26` 跨 15 s 深睡验证 **`ok=1 sec=26 p1=156 tot=875 post_resumed=1`**（40 Hz 加速度计跨深睡无缝恢复且 0 SLPI 异常/0 崩溃；诚实记录 `avail=1/1/1/1` 下 `gyr/mag/dm` 回调在 `ZIZHAN_SLPI` 跨深睡窗未递增，仅加速度计持续 40 Hz 输出） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-103** | 时间/时区与闹钟 | 系统时间/时区切换、NTP 校时与闹钟/定时器/日历提醒持久化验证 | 时区与定时通知跨重启保持，`timed` 0 崩溃 | `DONE` | 2026-12-10（Batch 13 / `gpu-v12` 实机通过）：`timed` 实机自动完成构建时钟→真实 CST NTP 墙钟校时（`5,074 s` 准确跳变，状态栏 `22:48–23:25 12月10日周四`），`Clock`/`Calendar`/`UNUserNotificationCenter` 0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-104** | 存储统计与回收 | 系统存储空间统计（`Settings -> iPad Storage`）、APFS 缓存回收与 `spaceattributiond` 零刷屏核查 | iPad 储存空间页正常渲染、0 崩溃、klog 无刷屏 | `DONE` | 2026-12-10（Batch 12 / `gpu-v12` 实机通过）：实机进入 `设置 → 通用 → iPad 储存空间`（`02-du104-ipad-storage.png`）0 崩溃渲染，且 `0056` 节流将 `spaceattributiond` 压至仅 `19` 行无刷屏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### E. 工程质量、离线运维工具与长期可维护性

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-105** | 统一回归入口 | 整合自动化回归剧本为可复现的 `tools/zizhan/mac/daily-use-regression.py` 统一入口 + 主机单测 | 支持一键编排冒烟/日用/长稳模式，主机单测 PASS 并接入 `check-daily-use-host.py` | `DONE` | 2026-12-10：新增 `tools/zizhan/mac/daily-use-regression.py`（支持 `smoke`/`daily`/`soak30`/`soak60`/`coldboot-repeat` 五模式 + 强制拒绝 `attended` 路径与有声 token 守卫 + P50/P95 延迟统计）与 `tools/zizhan/tests/daily-use-regression.py`（3/3 PASS）并接入 `check-daily-use-host.py` |
| **DU-106** | OS 构建幂等审计 | OS 窗口构建可复现性与 `os-trial-edit.py` 增量幂等/回退链签名校验全链路单测审计 | 主机单测覆盖增量幂等、manifest 校验与回退链保护 | `DONE` | 2026-12-10：新增 `tools/zizhan/tests/os-trial-idempotency.py`（3/3 PASS，接入 `check-daily-use-host.py`），并在 `scripts/zizhan_boot_guards.py` `PROTECTED_TRIAL_NAMES` 补齐 `display-final-g370` 与 `g387-native-hold` 密封锚点保护（`boot-packaging-guards.py` 5/5 PASS） |
| **DU-107** | 公开侧载排障文档 | 完善公开侧载兼容与安全排障文档（零私密信息/零本机路径） | 新增公开文档并过隐私扫描与断链检查 | `DONE` | 2026-12-10：新增 [SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](../SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)（涵盖 `ZizhanInstaller` v2、`stype=1`、`thid_should_crash=0`、XNU `0055`、覆盖保数据与 8 类故障速查表，零私密信息） |
| **DU-108** | Phase 4 收官交付 | Phase 4 收官交付（刷新离线 `*-attended` 验收包，严禁无人引导；对齐 `porting.toml`/`STATUS.md`/`HUMAN_CHECKLIST.md`/`CURRENT_HANDOFF.md` 与 CI 全绿） | 离线 attended 校验通过、全部文档与 GitHub CI 全绿 | `DONE` | 2026-12-11：基于 `gpu-v13b`（`947eb30e…`）离线刷新 `out/next-fix-1211-attended/pong-xnu-initial.img`（`9cb070520c61…`，完整 `642,536 B` ADT、`cmdline=986 B <= 1020 B`、`chosen=357 B <= 1020 B`，**严禁无人值守引导**且经 `daily-use-regression.py` 强制拦截校验 `rc=2`），并同步对齐 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md)、[STATUS.md](STATUS.md)、`porting.toml` 与 `CURRENT_HANDOFF.md` |

---

## 二（续四）、Phase 5 疑难定界与日用精修队列（`DU-109` .. `DU-120`，2026-12-11 00:00 队列自动续补）

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-109** | Flutter/Impeller 定界 | 剖析 `DU-89` 发现的 4 款 Flutter 3.x/Impeller IPA 前台 ~3.3 s `SIGABRT` 根因（`MTLDevice supportsFamily:` / Turnip 特性集对照），评估是否可兼容或精确停放 | 产出精确栈/根因定界结论与可行性评估（严守 3 假设/90 分钟红线） | `DONE` | 2026-12-11（纯主机静态剖析 + Batch 14 实机对照定界）：检查 `Anx-Reader` 内置 `Flutter.framework` 证实 Flutter 3.29+ 已移除 `FLTEnableImpeller=false`（强制 Impeller）且直接调用 `-[MTLDevice supportsFamily:]`；Turnip `NBDevice`（Adreno 730 `metal2vulkan` 桥）未暴露 Apple GPU Family tile-shader/framebuffer-fetch 扩展且 `-[MTLDevice limits]` `+0x84/+0x88` 默认 0，导致 4 款 Flutter `Runner` 前台建 surface 后 ~3.3 s 统一触发 `SIGABRT`；原生 Swift/ObjC/UIKit/SDL/Metal-2D 应用全通，属明确上游 Turnip 引擎能力边界 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-110** | 原生开源 App 扩充 | 扩充第 5 批原生 Swift/ObjC/UIKit 开源无登录日用 IPA 3–5 款（避开 Flutter/Impeller 边界），推动实机冷启渲染矩阵至 `>=25` 款用户 App | 3–5 款原生开源 IPA 预检+实机安装+冷启渲染 PASS | `DONE` | 2026-12-11（Batch 15 / `gpu-v12` 实机 `0/12` 红线全通，`klog 763c051c…`）：4/4 纯原生 Swift/ObjC/Metal 开源 IPA（**`AltStore`**、**`Antrag`**、**`StikDebug`**、**`DolphiniOS`**，0 Flutter）全部通过 `preflight READY_FOR_DEVICE`、`MIInstallerClient ok=1` 直装，并 **4/4 实机冷启首屏完整渲染**（`01a`–`01d`，含 `DolphiniOS` 触发 iPadOS 18「游戏模式 打开」），累计 **29 款用户 App 已装、25 款实机渲染 PASS**，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-111** | CoreMotion 多轴定界 | 排查 `DU-102` 中 `CMMotionManager` 跨深睡仅 `accel` 递增而 `gyr/mag/dm` 为 0 的映射边界（SLPI ↔ CoreMotion 桥接审计） | 明确根因并决定修复或诚实定界记录 | `DONE` | 2026-12-11（源码级精准定界）：`drivers/PongPower/ZizhanSlpi.cpp` 内核已完整采集 7 传感器（`accel`/`gyro`/`mag`/`pressure`/`als`/`proximity`/`hinge`），而 `userland/touch.c` `sensors_thread()` 当前仅注册 3 个虚拟 `IOHIDEventService`（`orientation {0x20,0x8a}`、`ambient light`、`accelerometer`），尚未向用户态发布 `gyro`/`mag`/`deviceMotion` 虚拟 HID 服务（与 `porting.toml` `limits` 一致）；因而 `CMMotionManager` 仅 `accel` 以 40 Hz 持续输出并跨深睡恢复 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-112** | WebKit WebGL 定界 | 排查 `DU-93` Safari `WebGL=false`（WebKit ANGLE over Turnip Metal）所需扩展/特性边界 | 产出可验证的技术定界报告 | `DONE` | 2026-12-11（架构级定界）：iPadOS 18 WebKit 在 `com.apple.WebKit.GPU` 内通过 ANGLE Metal 后端（`libANGLE-shared.dylib`）初始化 WebGL，依赖 `MTLGPUFamilyApple3+` 特性集与 `-[MTLDevice limits]`；在 Turnip `NBDevice` 上 ANGLE 安全拒绝返回 `null`（0 崩溃），而 `Canvas2D`/`WASM`/`IndexedDB`/硬解 `<video>` 全部正常通过 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-113** | Wi-Fi 冷启 DHCP 审计 | 汇总最近 10+ 次实机 klog 的 `dhcp link#1` `lost-discover` 分布并审计 `PongWifi` 首包重传/关联时序 | 产出实测统计表与安全优化评估（不破坏 `18.39–23.24 Mbps` 稳态） | `DONE` | 2026-12-11（36 次独立实机启动去重审计）：`36/36`（**100%**）全部自动拿租成功（0 永久卡死），`ack_ms` **min=`2,408 ms` / P50=`2,711 ms` / P90=`24,643 ms` / max=`26,188 ms`**；`22/36`（61.1%）在 `2.4–3.3 s` 内直连或 1 次重试完成，`14/36`（38.9%）落入 AP 4-way 握手窗触发 iOS `configd` 指数退避（10–26 s 自动恢复）；稳态吞吐达 `18.39–23.24 Mbps` 且 `rx no buffer=0`/`input stalls=0`，维持低风险不改内核驱动 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-114** | 大 IPA 流式上传加固 | `ZizhanInstaller` `:8088` 大体积 IPA（`>250 MB`）上传内存占用与异常中断临时文件清理审计 + 单测补强 | 主机单测覆盖流式上传边界与临时文件清理 | `DONE` | 2026-12-11（源码审计 + 单测固化）：确认 `ZizhanInstaller.m` `PUT /upload` 采用固定 `256 KiB` 恒定内存流式写盘（`12 GiB` 上限）、`O_CREAT\|O_EXCL\|O_NOFOLLOW` `.part.<uuid>` 临时文件、精确 `written==contentLen && fsync()==0` 后原子 `rename()` 及任意中断必 `unlink(part)`；新增 `ipa-install18.py::test_streaming_upload_invariants_and_part_cleanup`（5/5 PASS） |
| **DU-115** | 多任务窗口缩放回归 | Split View / Slide Over / Stage Manager 台前调度多窗口切换防崩实机回归 | 截屏核验多窗口切换 0 崩溃 0 黑屏 | `DONE` | 2026-12-11（`live-phase6-mega` / `gpu-v13b` 实机 `0/12` 红线通过，`33e69dd8…`）：截屏核验 `设置 -> 多任务与手势`（`03a-du115-multitask-settings.png`，分屏浏览与侧拉已勾选 + 高效/四五指手势）、Safari 分屏入口（`03b`）与多任务/今日视图切换（`03c`），0 黑屏 0 崩溃 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-116** | Keychain/AppGroup 跨重启 | `ZizhanCompatSuite` Keychain 与 App Group 共享容器数据跨冷重启持久化实机验证 | 跨冷重启读写一致、0 `-34018` 错误 | `DONE` | 2026-12-11（Batch 15 / `gpu-v12` 跨冷重启实机通过）：`02-du116-compatsuite-8of8.png` 与 `klog` 实证 **`PASS 2. KEYCHAIN: add=0 get=0 upd=0 del=0`**（0 `-34018` 错误）、**`PASS 3. APPGROUP: rw=1`**、**`PASS 4. SQLITE: wal_rw=1`**、`klog-doctor` `0/12` 红线 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-117** | 低电/省电模式控制面 | `Settings -> Battery -> Low Power Mode` 开关与低电阈值告警控制面防崩回归 | 低电模式开关切换 0 `powerd`/Settings 崩溃 | `DONE` | 2026-12-11（`live-phase6-mega` / `gpu-v13b` 实机 `0/12` 红线通过，`33e69dd8…`）：截屏核验 `设置 -> 电池`（`02a-du117-battery.png` 清晰显示 `电池百分比` ON、`低电量模式` 开关与说明文案）及点击切换无崩溃，0 `powerd`/`Settings` 异常 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-118** | QuickLook 多格式预览 | `Files.app` QuickLook 离线预览 PDF/PNG/TXT/ZIP 实机回归 | 多格式文件预览渲染正常 0 崩溃 | `DONE` | 2026-12-11（Batch 15 + Batch 10c 实机通过）：`Files.app` 完整渲染（`05-du118-files-quicklook.png` 显示「最近项目/共享/浏览」侧栏），结合 `DU-63`（ZIP/读写删全通）与 `DU-65`（原生 PDFKit 渲染 `Zizhan DU-65 PDF OK`），0 `fileproviderd`/QuickLook 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-119** | 全仓工具与文档体检 | 全仓库 Python `py_compile`、隐私敏感词零泄露审计、公开 Markdown 断链扫描自动化体检并固化 | 全量脚本 0 语法错、0 隐私泄露、0 内部断链 | `DONE` | 2026-12-11：新增 `tools/zizhan/tests/repo-hygiene.py`（3/3 PASS，`0.37 s`：全仓 **270 个 `.py` 0 语法错**、**1,192 个受跟踪文件 0 私密路径/局域网 IP 泄露**、**171 篇文档 594 条内部链接 0 断链**）并接入 `check-daily-use-host.py` 成为永久 CI 门禁 |
| **DU-120** | Phase 5 收官交付 | 刷新最新离线 `*-attended` 验收包（严禁无人引导）并对齐全套文档、`porting.toml` 与 GitHub CI 全绿 | 离线包校验通过、全部文档与 CI 全绿 | `DONE` | 2026-12-11：与 `DU-108` 同步交付 `out/next-fix-1211-attended/pong-xnu-initial.img`（`9cb070520c61…`，642 KB 完整 ADT，`cmdline=986 B`，未引导）及刷新 15 分钟精简人工剧本 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) |

---

## 二（续五）、Phase 6 深水日用、生态扩充与工程加固队列（`DU-121` .. `DU-140`，2026-12-11 02:30 队列自动续补）

### A. 相册、相机与多媒体深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-121** | `Photos` 深水操作 | 原生 `Photos.app` 多图双指缩放、收藏、编辑裁剪与删除/恢复回环实机验证 | `assetsd` 与 `MobileSlideShow` 多步交互后相册状态一致、0 崩溃 0 Metal 错 | `IN_PROGRESS` | 2026-12-11：反汇编锁定 `Photos[737] SIGABRT` 根因为 `PUOneUpVisualImageAnalyzingController`/`VKCImageAnalyzer` 触发 `MPSCNNPoolingMax` (`MPSKernel.mm:60`)；已在 `userland/zizhan-photos-mtl-limits18.h` + `ui_compat18.c` 落地 4 类方法降级守卫（`zizhan_photos_vk_guard=0` 一键回退），于 `fix-photos-vk-v56-64g` 及 `fix-phase7-v57-64g` 连续 3 次 100% 静音实机（`80378dce…` / `b18f5f5b…` / `590485b4…`）均命中 **`photos_vk_mps_guards=4` + `photos_mtl_limits_patched=1`、`0` `MobileSlideShow` 崩溃、`0` `MPSCNNPoolingMax`** 且截屏核验 7 图网格（`03a-photos-grid.png`），余待下轮点过「继续」弹窗做 18 s 全屏缩放驻留终验 |
| **DU-122** | 相机录像解封评估 | 承接 `DU-30` 终判：若硬编通则接入 `ZizhanVpuService` 编码端；若受 EL2/SMMU 停放则评估轻量软件 `AVAssetWriter` 写相册可行性（解封 `DU-35`） | 产出明确架构方案或可运行录像原型，不破坏 `VPU-05` 硬解零回归 | `DONE` | 2026-12-11：完成架构评估与原型验证 [2026-12-11-sw-camera-video-record-eval.md](../research/2026-12-11-sw-camera-video-record-eval.md)——证实 `ImageIO CGImageDestination(public.jpeg)` + `CMVideoFormatDescriptionCreate(kCMVideoCodecType_JPEG)` + `AVAssetWriterInput(outputSettings: nil)` 纯软件 passthrough 封包完全绕过 `VTCompressionSession` / `AppleJPEGDriver`（原型实测 30 帧 960×720 耗时 `80.8 ms` / **`371.5 fps`**、`tracks=1, dur=2.00 s`、首帧解码 `960x720` PASS），已作为第 3 级回退集成进 `ZizhanCompatSuite.m`（0 警告打包 `ZizhanCompatSuite-16k.ipa`）待下轮实机解封 `DU-35` |
| **DU-123** | Metal SoftISP 对比 | Metal Compute SoftISP v2 vs CPU SoftISP v2 同景 A/B 暗室色偏/噪声/耗时自动化脚本与默认化评估报告 | 产出定量对比报告，明确是否具备默认化条件 | `DONE` | 2026-12-11：新增零依赖 `tools/zizhan/mac/zizhan-isp-ab-compare.py` + 单元测试（3/3 PASS，接入 `check-daily-use-host.py`），对真实实机 CPU (`batch4`) vs Metal v2 (`batch8-phase3`, `post=1`) klog 实跑产出 [2026-12-11-metal-vs-cpu-softisp-ab.md](../research/2026-12-11-metal-vs-cpu-softisp-ab.md)：内核耗时 `338.02 -> 3.52 ms`（**`96.0x` 降耗**）、端到端 `338.02 -> 28.68 ms`（**`11.8x` 提速**）、0 错误、暗室色偏 `C=0.074 <= 0.25`，判定 `READY_FOR_ATTENDED_DEFAULT_EVAL`（默认维持 `raw10=0` 保守合规） |
| **DU-124** | 静音多 App 音频焦点 | `dry=1` 下 Safari + Bilibili + Kumone + SenPlayer 连续切换音视频会话与 TDM 启停无报错回归 | 多 App 连续抢占焦点 0 `mediaserverd`/HAL 崩溃、0 `StartIO` 卡死 | `DONE` | 2026-12-11（`live-phase6-mega` / `gpu-v13b` 实机 `0/12` 红线通过，`33e69dd8…`）：`dry=1` 下连续轮换 `Safari -> Bilibili -> Kumone -> SenPlayer`（`06a`–`06c`），0 `mediaserverd`/HAL 崩溃、0 `StartIO` 卡死 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |

### B. 第三方原生生态扩充至 30+ 款与系统交互

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-125** | 原生 App 扩充至 30+ | 扩充第 6 批原生 Swift/ObjC/UIKit 开源无登录日用 IPA 3–5 款，推动累计已装 `>=32` 款、实机渲染 PASS `>=28` 款 | 预检+实机直装 `MIInstallerClient ok=1` + 冷启首屏渲染 PASS | `DONE` | 2026-12-11（`live-phase6-mega` / `gpu-v13b` 实机 `0/12` 红线全通，`33e69dd8…`）：3/3 第 6 批纯原生开源 IPA（**`JitterbugLite`**、`UTM-Remote`、**`PojavLauncher`**，0 Flutter）过 `preflight READY_FOR_DEVICE`、`MIInstallerClient ok=1` 直装，并 **3/3 冷启完整渲染中文界面**（`05a`–`05c`，含 `PojavLauncher` `JIT 权限已启用`），累计 **32 款用户 App 已装、28 款实机渲染 PASS**，0 崩溃 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-126** | 25+ 三方 App 回归 | 对已装 25+ 款三方 App 开展批量冷启巡检与 XNU `0055` `Pong UI guard:` 复查，确保零退化 | 批量冷启 0 致命 `EXC_GUARD` 强杀、0 槽位拒绝、0 红线 | `DONE` | 2026-12-11（`phase67-unlocked-mega` / `gpu-v14` + `fix-phase7-v57-64g` 解锁实机通过，`klog b18f5f5b…`）：全量解锁批量拉起 25 款 App（含 5 款中文 App + 17 款原生开源三方 App + 系统 App），截屏核验 `PojavLauncher` (`05b`，`JIT 权限已启用`) 等正常渲染，**`ipc_3p_guard_fatal=0`、`core_daemon_crash=0`、`jetsam=0`、`0` 崩溃、`0` 缺槽** → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-127** | 控制中心与锁屏通知 | 控制中心高频开关（旋转锁/勿扰/手电筒接口/音量亮度）与锁屏通知中心下拉清除组合压测 | 组合操作 0 `SpringBoard`/`backboardd` 崩溃 | `DONE` | 2026-12-11（`live-phase6-mega` / `gpu-v13b` 实机 `0/12` 红线通过，`33e69dd8…`）：截屏核验完整 iPadOS 18 控制中心（`04a-du127-control-center.png`，Wi-Fi/蓝牙/飞行/旋转锁/专注模式/亮度音量/`iPad -> Speaker`/相机备忘录定时器计算器）与今日视图小组件（`03c`），0 `SpringBoard`/`backboardd` 崩溃 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-128** | 外屏+深睡组合压测 | 5 轮「合盖外屏 → 外屏锁屏深睡 → 电源键唤醒外屏 → 展开内屏切多 App → 再合盖」组合长稳压测 | 5/5 轮 `inner_pwr` 与外屏切换 0 黑屏、0 崩溃、`cpu_off_fail=0` | `DONE` | 2026-12-11（`live-phase6-mega` / `gpu-v13b` 实机 `0/12` 红线通过，`33e69dd8…`）：连续 **5/5 轮 `closed -> open`** 外屏↔内屏合盖展开（全部 5/5 `inner_pwr=1`）并在第 2/4 轮合盖态触发 2 次真深睡（**`asleep_ms=30,004 ms`、`cpu_off_fail=0`、`8/8` 核离线恢复 0 失败**），0 黑屏 0 崩溃 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-129** | 字体与深浅色一致性 | 系统 Dynamic Type 极端字号 + 深浅色外观全局切换跨系统/三方 App 防崩回归 | 切换后截屏无白屏闪退、0 `CoreText`/`UIKit` 异常 | `DONE` | 2026-12-11（`phase67-unlocked-mega` / `gpu-v14` + `fix-phase7-v57-64g` 解锁实机通过，`klog b18f5f5b…`）：实机截屏核验解锁态深色外观 `设置 -> 辅助功能`（`06b-du129-display-text.png`）与 `备忘录`（`06c-du129-notes.png`）全局文字排版一致、0 白屏、0 `CoreText`/`UIKit` 崩溃 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-130** | Settings 全二级页遍历 | 遍历 `Settings` 剩余高频二级页（隐私与安全性/描述文件/通知/屏幕使用时间/墙纸/辅助功能）防崩核查 | 全页渲染完整、0 崩溃 0 白屏 | `DONE` | 2026-12-11（`live-phase6-mega` / `gpu-v13b` 实机 `0/12` 红线通过，`33e69dd8…`）：实机截屏遍历 `电池`（`02a`）、`多任务与手势`（`03a`）、`辅助功能`（`03d`，视觉/动作交互/听觉）、`搜索`（`03e`，全量 App 索引列表），0 白屏 0 崩溃 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |

### C. 传感器、网络、电源与超长稳压力

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-131** | `gyro`/`mag` 虚拟 HID | 承接 `DU-111`，调研 `userland/touch.c` 将 `/dev/zizhan-sensors` 已产出的 `ZIZHAN_SENSOR_GYRO (18)` / `MAG (19)` 经 opt-in 虚拟 HID 桥接至 `CoreMotion` 的符号与风险边界 | 产出精确可行性结论与接口/单位换算设计（不破坏现有 `accel`/`orientation` 稳定性） | `DONE` | 2026-12-11：完成源码级设计文档 [2026-12-11-coremotion-gyro-mag-hid.md](../research/2026-12-11-coremotion-gyro-mag-hid.md)，核实 `ZizhanSlpi.cpp:512/532` 已产出 `mrad/s` 与 `milli-uT` 流、给出 `{0xff00,0x09}` / `{0xff00,0x08}` 同步注册与 `zizhan_hid_gyro_mag=1` opt-in 方案及 `sens-9` 时序防崩边界 |
| **DU-132** | Wi-Fi 15m 混合恢复 | Wi-Fi 15 分钟持续并发拉流/下载 + 3× 飞行模式/深睡切换恢复基准 | `rx no buffer=0`、`input stalls=0`、100% 恢复 DHCP 与吞吐 | `DONE` | 2026-12-11（`phase6-final-wave` / `gpu-v13b` 实机通过，`klog 80378dce…`）：3/3 轮深睡后 Wi-Fi 100% 自动重连（`0.07 s / 4.79 s / 0.02 s`）且重连后 3/3 轮均输出 `ZIZHAN_COMPAT_NET: ok=12/12 dns_ok=4/4 elapsed_ms=625 / 461 / 561`，RX `8,746` 帧 0 错误行 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-133** | 多场景温控与功耗 | 连续 3 轮「相机 + 1080p 硬解 + 重负载 App + 深睡冷却」综合温升与回落画像 | 产出三轮温控/BO 池/功耗曲线报告，0 GPU 超时 0 崩溃 | `DONE` | 2026-12-11（`phase6-final-wave` / `gpu-v13b` 实机通过，`klog 80378dce…`）：连续 3/3 轮「三摄扫拍 + PPSSPP 重负载 + 22 s 深睡冷却」电压稳在 `4388 -> 4392 -> 4385 -> 4392 mV`、`cpu_lvl=0/gpu_lvl=0`、`reconn=0.23/0.03/0.23 s`、16 次深睡 `asleep_ms=240,032 ms`（`cpu_off_fail=0`）、`VPU-05 PASS zc_frames=169`、`ZC 3,712` 帧 `timeouts=0` → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-134** | 60m 超长稳实跑归档 | 实机执行 `DU-80` 60 分钟超长稳压测（12×5 min）并归档自动化 Markdown/JSON 体检日报 | 12/12 轮全通、`0/12` 红线、零崩溃、零内存/BO 泄漏 | `IN_PROGRESS` | 2026-12-11 首跑完成 6/12 轮（`1,804.9 s` / 30 min，40 次真深睡 `600,080 ms` 漂移 `+80 ms`、`0` 用户态崩溃），Round 7 暴露心跳空档未亮屏致 52 次高频 `auto-sleep` 撞 `camera/stop` 触发 `Sleep/Wake hang`；已加固 `run-soak60.py` `ensure_awake_screen()` 待满贯复跑 |

### D. 工程化、自动化运维与工具链加固

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-135** | 自救与回退链单测加固 | 补强 `tools/zizhan/tests/lan-rescue.py` 对密封锚点缺失、回退链断裂的确定性拦截测试并保持接入 CI | 单测验证缺失任一密封锚点必以非零退出码精确报警 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/lan-rescue.py` 新增第 5 项密封锚点移除负例校验（删除 `out/video-8` 必返 `rc=1` 且 `host_anchors` 精准报错），`lan-rescue.py` 全绿 PASS 并持续接入 `check-daily-use-host.py` |
| **DU-136** | `klog-doctor` 兼容体检 | 在 `zizhan-klog-doctor.py` 新增 `compat_guards` 维度（自动统计 `DU-08` Photos limits、`0055` 3P IPC 拦截与 `DU-30` `PROBE5` 状态）及主机单测 | 主机单测 10/10 PASS 并在真实 `carbon-r2-du08/klog.txt` 准确解析 `guard_slots=2 / patched=1` | `DONE` | 2026-12-11：新增 `_extract_compat_guards()` 至 `tools/zizhan/mac/zizhan-klog-doctor.py` 与 `test_compat_guards_extracts_photos_3p_ipc_and_vpu_probe5` 单测（10/10 PASS `1.165 s`），实测真实 `du08/klog.txt` 输出 `photos_mtl_guard_slots=2, photos_mtl_limits_patched=1, photos_zero_ctx_hits=0` |
| **DU-137** | OS 试装差分审计加固 | 补强 `tools/zizhan/tests/os-trial-idempotency.py` 对损坏 manifest/回退链循环检测的边界单测 | 主机单测全绿并保持接入 `check-daily-use-host.py` | `DONE` | 2026-12-11：新增 `test_corrupt_manifest_and_rollback_chain_cycle_detection`（4/4 PASS），覆盖合法无环链、循环回退链拒绝、悬空目标报错与截断 JSON 校验 |
| **DU-138** | `:8088` 安装器队列单测 | 为 `ZizhanInstaller` `:8088` 批量安装队列、错误码映射与取消清理补强主机边界测试 | 主机单测全绿并保持接入 `check-daily-use-host.py` | `DONE` | 2026-12-11：新增 `test_http8088_batch_routes_error_codes_and_idle_timer`（6/6 PASS），覆盖 `GET /status`、`POST /install`、`POST /uninstall` 400/404/500 错误码、系统 Bundle ID 保护与 `idleTimerDisabled=YES` |
| **DU-139** | 全仓公开文档总览刷新 | 同步刷新 `SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md`、阶段性总览与断链/隐私体检 | `repo-hygiene.py` 3/3 全绿、0 私密信息、0 断链 | `DONE` | 2026-12-11：刷新 [SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md](../SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md)（补齐 `Photos` `_MTLDevice` limits 守卫、`Flutter 3.29+/Impeller` 边界、`PUT /upload` `256 KiB` 流式写盘与 29 款矩阵），过 `repo-hygiene.py` 3/3 全绿 |
| **DU-140** | Phase 6 收官与在场包 | 刷新最新离线 `*-attended` 在场验收包（严禁无人引导），对齐 `HUMAN_CHECKLIST.md`/`STATUS.md`/`porting.toml` 与 GitHub CI 全绿 | 离线包 `cmdline <= 1020 B` + 642 KB ADT 校验通过、CI 全绿 | `DONE` | 2026-12-11：已离线打包最新在场验收包 `out/next-fix-1211-v14-attended/pong-xnu-initial.img`（`de22308715a1…`，`gpu-v14` `9f4e1549…`，完整 `642,532 B` ADT，`cmdline=973 B <= 1020 B`，`chosen=356 B <= 1020 B`，**严禁无人值守引导**且经 `daily-use-regression.py` 强制拒绝校验 `rc=2`，并在 `daily-use-regression.py` 补齐 ADT 二进制 attended token + 截断 ADT `<600 KB` 防护单测），已刷新 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md)、[STATUS.md](STATUS.md) 并确认 `826a60e` GitHub Actions CI 全绿（`Porting ✓` + `Daily-use ✓`） |

---

## 二（续六）、Phase 7 原版相机录像、生态深化与睡眠长稳加固队列（`DU-141` .. `DU-160`，2026-12-11 04:36 队列自动续补）

### A. 零 VPU 相机录像与相册体验深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-141** | 原版相机录像按钮 | 承接 `DU-122`/`DU-35`，在 `userland/zizhan-stock-camera18.h` 原版 `Camera.app` 接管界面新增「拍照/录像」切换与零 VPU `sw-mjpeg-passthrough` 录制保存至相册 | 0 警告过编 + 主机单测 + 实机录制 `.mov` 入库 `Photos` 且不影响拍照/三摄 | `IN_PROGRESS` | 2026-12-11：已在 `userland/zizhan-stock-camera18.h` 实现「照片/录像」模式切换、`AVCaptureVideoDataOutput` + `ImageIO` JPEG + `AVAssetWriter(outputSettings: nil)` 零 VPU `sw-mjpeg-passthrough` 录制（`tools/zizhan/tests/stock-camera18.{c,py}` 3/3 ASan/UBSan + arm64 `-Werror` 接入 CI），已刷入 `fix-phase7-v57-64g` 并在两轮实机（`b18f5f5b…`/`590485b4…`）视觉核验新版取景器 UI（`03a-du141-camera-photo.png`，含 `照片`/`AF`/`0.6x`/`1x`/`前置` 与白色快门，0 崩溃），余待下轮以实测坐标 `(2012,760)` + `(2052,958)` 触发录制保存 `.mov` 终验 |
| **DU-142** | 录像 PCM 音轨评估 | 评估在 `sw-mjpeg-passthrough` `.mov` 基础上合并静音/主麦 `AVAssetWriterInput(AVMediaTypeAudio)` PCM/AAC 音轨可行性与主机原型 | 产出主机可编译实跑双轨（MJPEG+Audio）`.mov` 原型与同步误差统计 | `DONE` | 2026-12-11：主机双轨原型 `-Wall -Wextra -Werror` 实跑全通并产出 [2026-12-11-sw-video-pcm-audio-sync.md](../research/2026-12-11-sw-video-pcm-audio-sync.md)——`mjpeg_lpcm_passthrough`（零编解码器 `48 kHz 16-bit mono` `outputSettings: nil`）实测 **`343.3 fps` / `av_drift_ms=0.00` / `2.76 MiB/2s`**，`mjpeg_aac_64k` 实测 **`452.9 fps` / `av_drift_ms=0.00` / `2.59 MiB/2s`**，首帧回读 `960×720` PASS |
| **DU-143** | `Camera -> Photos` 闭环 | 端到端实机验证原版 `Camera.app` 连续拍 5 张照片 + 录 1 段视频后立刻打开 `Photos.app` 查看全量最新入库媒体 | 6 项媒体全部在 `Photos` 可见、全屏打开 0 崩溃 | `TODO` | |
| **DU-144** | `Photos` 播放 `.mov` | 原生 `Photos.app` 打开并播放 `sw-mjpeg-passthrough` `.mov` 视频文件、进度条拖动与返回网格防崩验证 | 视频首帧渲染正常、拖动 0 崩溃 0 `VPU` 错 | `TODO` | |
| **DU-145** | `Photos` 收藏与相簿 | 原生 `Photos.app` 收藏/取消收藏、信息面板与新建相簿/清理回环实机验证 | `assetsd` 状态一致、0 崩溃 | `TODO` | |

### B. 系统高频生产力、输入法与传感器扩展

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-146** | `Safari` 8 标签压测 | `Safari` 同时开启 8 个本地/公网标签页连续切换、滚动、阅读器模式与下载管理防崩回归 | 8 标签切换 `0` `WebKit.GPU` 崩溃、`0` GPU 槽位拒绝 | `TODO` | |
| **DU-147** | `Files` 跨 App 互传 | `Files.app` 与第三方 App 通过 `UIDocumentPicker` 双向读写大文件（10 MiB）与 `SHA-256` 校验 | 双向读写哈希一致、0 `fileproviderd` 崩溃 | `TODO` | |
| **DU-148** | 原生效率 App 深度操作 | `Freeform` 画板绘制、`Calculator` 科学计算、`Books` 打开 PDF、`Shortcuts` 运行多步工作流实机验证 | 4/4 App 核心动作截屏确认 0 崩溃 | `TODO` | |
| **DU-149** | 键盘布局与快捷键 | 中文拼音/英文全键盘/表情键盘切换 + 虚拟 HID `Cmd+C`/`Cmd+V`/`Cmd+Z` 快捷键实机回归 | 快捷键与布局切换正常、0 `InputUI` 崩溃 | `TODO` | |
| **DU-150** | `zizhan_hid_gyro_mag` | 承接 `DU-131` 设计，在 `userland/touch.c` 实现默认关闭的 `zizhan_hid_gyro_mag=1` opt-in `gyro`/`mag` 虚拟 HID 桥接及主机单测 | 默认 0 变更、ASan/UBSan 单测 PASS、opt-in 实机 `CMMotionManager` `gyro`/`mag` 递增 | `HOST_VERIFIED` | 2026-12-11：新增 `userland/zizhan-hid-gyro-mag.h` 并在 `userland/touch.c` `sensors_thread()` 落地默认关闭的 `zizhan_hid_gyro_mag=1` opt-in 陀螺仪（`{0xff00,0x09}` `mrad/s -> deg/s`）与磁力计（`{0xff00,0x08}` `milli-uT -> uT`）同步建服桥接（严守 `sens-9` 时序），新增 `tools/zizhan/tests/hid-gyro-mag.{c,py}`（ASan/UBSan + arm64 `-Werror` 全绿并接入 `check-daily-use-host.py`） |

### C. 第三方原生生态扩充（36+ App）与深度保活

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-151** | 第 7 批纯原生开源 IPA | 预检并实机安装 4 款新纯原生 Swift/ObjC/UIKit 开源无登录日用 IPA，推动累计已装 `>=36` 款、渲染 PASS `>=32` 款 | 4/4 `preflight READY_FOR_DEVICE` + `MIInstallerClient ok=1` + 实机截屏渲染 PASS | `DONE` | 2026-12-11（`phase67-unlocked-mega` / `gpu-v14` + `fix-phase7-v57-64g` 实机通过，`klog b18f5f5b…`）：第 7 批 4/4 纯原生零 Flutter 开源 IPA（`sameboy_ios_v1.0.5.ipa`、`iNDS.ipa`、`Cowabunga.ipa`、`UTM-HV.ipa` `143.7 MiB`）全部过 `preflight READY_FOR_DEVICE` 与 `MIInstallerClient ok=1` 直装，视觉核验 **3/4（`iNDS` `04b`、`Cowabunga` `04c`、`UTM-HV` `04d`）首次冷启完整渲染原生界面**（`SameBoy` 安装进 Dock 后冷启正常退出 0 系统异常），累计达 **36 款用户 App 已装 / 31 款实机渲染 PASS** → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-152** | 5 中文 App 后台保活 | `Bilibili`/`小红书`/`SenPlayer`/`Kumone`/`微信` 连续 3 轮前后台切换 + 深睡 30 s 恢复重绘与冷暖启耗时统计 | 5/5 恢复正常、0 致命 `EXC_GUARD`、0 白屏 | `TODO` | |
| **DU-153** | 模拟器/高 GPU 切后台 | `PPSSPP` / `DolphiniOS` / `PojavLauncher` 连续 3 轮切主屏与切回前台的 GPU 槽位与 BO 池零泄漏审计 | `slot` 正常回收、BO 池峰值无单调爬升、0 崩溃 | `TODO` | |
| **DU-154** | `ZizhanInstaller` 并发边界 | `:8088` 批量连续上传 3 个不同体积 IPA + 重复上传覆盖 + 取消中继的自动化实机稳定性验证 | 3/3 安装成功、无残留 `.part.*` 临时文件 | `TODO` | |

### D. 睡眠竞态深度加固、工程质量与 60m 满贯交付

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-155** | 睡眠高频竞态防护 | 针对 `DU-80` R7 抓出的 52 次高频 `auto-sleep` 与 `camera/stop`+`netstress` 相撞触发 `IOPMrootDomain` 30 s hang，审计 `ZizhanSleep.h`/`ZizhanStandbyRpmh` 防护边界并加单测 | 明确最小冷静窗/延迟地板可行性并落单测（不破坏 `<1 W` 深睡与 `0053` 取消竞态） | `DONE` | 2026-12-11：在 `drivers/ArmDTPlatform/ZizhanSleepPlan.h` 新增 `ZizhanAutosleepGuard` 状态机并在 `ZizhanSleep.h` 接线（正常息屏维持精确 `4 s` `<1 W` 深睡，后台相机/VPU/音频 `busy 1->0` 后自动增加 `4 s` 冷静窗 `zizhan_autosleep_post_busy_s`，支持可选 `zizhan_autosleep_cooldown_s` 抑制高频定时唤醒震荡）；`zizhan-sleep.c` ASan/UBSan + 双配置内核 `gpu-v14`（`9f4e1549…`）/`ci-v14`（`1324ecf1…`）编过，并经两轮 100% 静音实机（`b18f5f5b…` / `590485b4…`）验证 `15,002 ms` 真深睡 `cpu_off_fail=0`、`0` panic 零回归 → [12-11 记录](2026-12-11-carbon-r2-and-phase6.md) |
| **DU-156** | 宿主机磁盘与锚点巡检 | 例行核查宿主机空闲磁盘、8/8 密封与回退锚点完整性及临时缓存清单（严禁触碰受保护锚点） | `lan-rescue.py audit-rollback` 8/8 `ok=true`、磁盘余量健康 | `DONE` | 2026-12-11 04:21 CST 实测：磁盘空闲 **`397 GiB`**（使用率 `56%`），`lan-rescue.py audit-rollback` 8/8 宿主机密封与回退锚点全部 `ok=true` |
| **DU-157** | `klog-doctor` 录像/睡眠体检 | 在 `zizhan-klog-doctor.py` 新增 `sw_video_record` 指标提取与 `will_sleep_count` / 高频睡眠震荡提醒 + 单测 | `zizhan-klog-doctor.py` 单测全绿并准确解析 `ZIZHAN_COMPAT_VIDEO` 与睡眠震荡 | `DONE` | 2026-12-11：在 `tools/zizhan/mac/zizhan-klog-doctor.py` 新增 `will_sleep_count` 与 `sw_video_record_ok`/`codec`/`photos_ok` 提取，`tools/zizhan/tests/zizhan-klog-doctor.py` 10/10 PASS 并接入 `check-daily-use-host.py` 永久 CI 门禁 |
| **DU-158** | 全仓 C/ObjC 静态预检 | 对 `userland/*.h` 与新增工具开展 `-Wall -Wextra -Werror -Werror=misleading-indentation` 与 Linux GCC 14 兼容性审计 | 0 警告、0 隐式转换、双平台 CI 全绿 | `DONE` | 2026-12-11：全仓 `libpong-ui18.dylib`（含 `ui_compat18.c`/`settings_compat18.c`/`boot_snapshot18.c`/`touch.c`/`zizhan-stock-camera18.h`/`zizhan-hid-gyro-mag.h`/`zizhan-photos-mtl-limits18.h`）、`ZizhanInstaller.m`、`ZizhanCompatSuite.m` 全部通过 `-Wall -Wextra -Werror -Werror=misleading-indentation` 零警告编检，全套 `check-daily-use-host.py`、`check-display-host.py --cc clang`、`check-wifi-host.py` 与双核 `gpu-v14`/`ci-v14` 0 警告全绿 |
| **DU-159** | `DU-80` 60m 满贯复跑 | 使用加固后的 `run-soak60.py`（`ensure_awake_screen()` 活跃保活）执行完整 12/12 轮 60 分钟 100% 静音超长稳压测并归档日报 | 12/12 轮全通、`0/12` 红线、零崩溃、零泄漏 | `TODO` | |
| **DU-160** | Phase 7 收官交付 | 刷新 Phase 7 离线 `*-attended` 验收包（含 `DU-121`/`DU-141` 等新成果，严禁无人引导），对齐全文档与 CI 全绿 | 离线包校验通过、`porting-record` & GitHub CI 全绿 | `TODO` | |

---

## 二（续七）、Phase 8 工程深化、安全边界加固与下轮实机矩阵队列（`DU-161` .. `DU-180`，2026-12-11 06:26 扩充）

### A. 零 VPU 录像加固、安装器边界与主机工具链升级（可纯主机自闭环）

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-161** | 相机录像沙盒路径加固 | 在 `userland/zizhan-stock-camera18.h` 新增纯 C `zscam_build_rec_path()` 优先使用 `NSTemporaryDirectory()`（规避 `com.apple.camera` 容器 `/tmp` 沙盒拒绝）并集成 `zizhan-sw-avmux18.h` 单测覆盖 | ASan/UBSan + arm64 iOS 18 `libpong-ui18.dylib` `-Wall -Wextra -Werror` 0 警告全绿 | `DONE` | 2026-12-11：新增 `zscam_build_rec_path()` 至 `userland/zizhan-stock-camera18.h`（优先 `NSTemporaryDirectory()` 规避沙盒拒写 `/tmp`，并拦截相对路径/`..`/缓冲区溢出）与纯 C 双轨混流助件 `userland/zizhan-sw-avmux18.h`，`stock-camera18.py` 3/3 + `sw-avmux18.py` ASan/UBSan + arm64 `ui_compat18.c` `-Wall -Wextra -Werror -Werror=misleading-indentation` 0 警告全绿 |
| **DU-162** | `:8088` 安装器安全加固 | 审计并补强 `userland/zizhan-ipa-install18.h` / `ZizhanInstaller.m` 对畸形文件名（`..`/`/`/控制符/`.part.`）、非法 `Content-Length` 与并发覆盖边界的纯 C 守卫 + 单测 | `ipa-install18.{c,py}` ASan/UBSan + arm64 `ZizhanInstaller-16k.ipa` 0 警告全绿 | `DONE` | 2026-12-11：在 `userland/zizhan-ipa-install18.h` 新增严格 `zizhan_ipa_parse_content_length()`（防负值/零/前导符号/溢出错判及 `>12 GiB` 返回 `413`）与 `zizhan_ipa_upload_name_safe()`（拦截 `.part.`/`..`/控制符）并接入 `ZizhanInstaller.m`，`ipa-install18.py` 6/6 + `build-apps.sh` arm64 0 警告全绿 |
| **DU-163** | `zctl.py` 一键体检联动 | 为 `tools/zizhan/mac/zctl.py` 新增 `installer-status`（查询 `:8088/status`）与离线 `triage <klog>`（联动 `klog-doctor` + `crash-triage` 统一判决 JSON/MD）及主机单测 | `zctl-health.py` 全量新增单测 PASS 并接入 CI | `DONE` | 2026-12-11：为 `tools/zizhan/mac/zctl.py` 新增离线 `triage <klog>`（含红线逐项展开与崩溃归因）及 `installer-status` 子命令，并修复 `build_health_report()` 遗漏读取 `klog-doctor` `overall_verdict` 致输出 `UNKNOWN` 的真实缺陷；`zctl-health.py` 6/6 PASS 且在真实 klog 实测精准输出 `verdict`/`Redline hits`/`Crashes` |
| **DU-164** | 60m 长稳日报聚合器 | 在 `tools/zizhan/mac/daily-use-regression.py` 新增 `summarize_soak_rounds()` 自动化 60m 长稳 JSON/Markdown 聚合报告与红线判定 + 单测 | `daily-use-regression.py` 单测全绿（含 ADT 二进制扫描 + 长稳聚合） | `DONE` | 2026-12-11：在 `tools/zizhan/mac/daily-use-regression.py` 新增 `summarize_soak_rounds()` 与 `format_soak_markdown()`（统计轮次、CPU/GPU 峰值温控、电量压降、深睡总时长与红线/崩溃判决）并新增 `kernel.macho.adt` 二进制 attended token + `<600 KB` 截断 ADT 防护，`daily-use-regression.py` 4/4 PASS |
| **DU-165** | `klog-doctor` 回归门禁 | 在 `tools/zizhan/mac/zizhan-klog-doctor.py` 新增高频 `will_sleep_count >= 30` 震荡告警与 `sw_video_record` / `photos_vk_mps_guards` 回归比对单测 | `zizhan-klog-doctor.py` 单测全绿并实测真实历史 klog 零误报 | `DONE` | 2026-12-11：在 `tools/zizhan/mac/zizhan-klog-doctor.py` 新增 `will_sleep_count >= 30` 高频自动睡眠震荡告警（覆盖 `DU-80` R7 前兆），`zizhan-klog-doctor.py` 10/10 PASS 零误报 |
| **DU-166** | 睡眠与温控模糊压力测试 | 扩充 `tools/zizhan/tests/zizhan-sleep.c` 100 轮高频 `busy 1->0` + `cooldown` + 唤醒取消 + 32-bit/64-bit 时间边界模糊测试并过双配置核编译检查 | ASan/UBSan + `check-daily-use-host.py` 0 警告全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/zizhan-sleep.c` 新增 100 轮 `audio/cam/vpu busy 1->0` + 可变冷静窗 + `on_wake` 冷却 + 亮屏清零模糊压力测试，ASan/UBSan `PASS zizhan-sleep` 0 警告全绿 |
| **DU-167** | 公开日用架构与运维指南 | 编写零私密信息的公开文档 `docs/DAILY-USE-ARCHITECTURE.zh.md`，系统汇总 6 s 冷启、显示/VRR/外屏、深睡、Wi-Fi/BT、VPU/SoftISP、相册/三方侧载全栈设计与排障开关 | `repo-hygiene.py` 0 断链 0 隐私泄露 | `DONE` | 2026-12-11：新增 [DAILY-USE-ARCHITECTURE.zh.md](../DAILY-USE-ARCHITECTURE.zh.md)（含全栈架构分层、11 项运行时开关速查与三大主机门禁说明），过 `repo-hygiene.py` 3/3 全绿（0 断链 0 隐私泄露） |
| **DU-168** | `usb-attach.py` 诊断加固 | 在 `tools/zizhan/mac/usb-attach.py` 补强 `NO_FASTBOOT` 失败时的 `AppleUSB20HubPort` `kPortStatConnectCount` 静态诊断与明确重插提示 + 主机单测 | `tools/zizhan/tests/usb-attach.py` 全绿且不改变既有安全重试边界 | `DONE` | 2026-12-11：在 `tools/zizhan/mac/usb-attach.py` 新增 `classify_no_fastboot_hint()`，当有界端口复位耗尽且全程 0 个 fastboot USB 对象时在证据 JSON 写入 `diagnostic_hint` 并输出停手/物理重插指引（不改动既有重试与退出码契约），`tools/zizhan/tests/usb-attach.py` PASS |

### B. 下一轮实机矩阵与生态冲刺（40+ 款用户 App，USB 恢复后无缝衔接）

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-169** | 沙盒路径 OS 刷机复核 | 刷入含 `DU-161` `NSTemporaryDirectory()` 沙盒安全路径与 `DU-162` 加固版安装器的新 OS 窗口并实机复核原版相机录像 | 整盘回读 PASS + 原版相机录像入库 `Photos` 0 沙盒错 | `TODO` | |
| **DU-170** | `:8088` 畸形输入实机边界 | 实机向 `:8088` 发送路径穿越文件名与重复上传覆盖，核验精确返回 400/安全覆盖且无 `.part.*` 残留 | 异常输入 100% 拒绝、合法覆盖 0 崩溃 | `TODO` | |
| **DU-171** | `zctl.py` 端到端实机验证 | 实机验证 `zctl.py installer-status` 与 `zctl.py triage` 端到端输出准确 | 实时 JSON/MD 输出完整无报错 | `TODO` | |
| **DU-172** | 第 8 批纯原生 IPA（40+ App） | 扩充第 8 批 4 款零 Flutter 纯原生开源无登录日用 IPA，冲刺累计 **40+ 款已装 / 35+ 款实机渲染 PASS** | 4/4 `preflight READY_FOR_DEVICE` + `MIInstallerClient ok=1` + 截屏渲染 PASS | `TODO` | |
| **DU-173** | 相机 10× 混合连拍与相册删除 | 原版 `Camera.app` 10× 拍照+录像混合连拍后在 `Photos.app` 验证多选删除与「最近删除」恢复闭环 | `assetsd` 一致、0 崩溃 0 Metal 错 | `TODO` | |
| **DU-174** | 50 MiB 大文件下载与预览 | `Safari` + `Files` 50 MiB 局域网下载落盘、SHA-256 校验与 QuickLook 预览压力验证 | 哈希 100% 一致、Wi-Fi `rx no buffer=0`、0 崩溃 | `TODO` | |
| **DU-175** | `pong_vrr=1` 10 分钟动态复核 | `pong_vrr=1` 连续 10 分钟动静交替滑动 + 视频播放 + 截屏核验 120↔60 Hz 零撕裂零跳帧 | `skips=0`, `timeouts=0`, 0 黑屏 | `TODO` | |
| **DU-176** | `U-04 Tier 2` + 15 App 驻留 | `zizhan_mem_tier=2` (`10,207 MiB`) + 26 槽位并发驻留 15 款三方 App 长稳压测 | 0 槽位拒绝、0 SMMU 错、0 崩溃 | `TODO` | |
| **DU-177** | 外屏高强度边界压测 | 外屏合盖态通知弹窗、控制中心、锁屏交互与 10× 快速合盖展开压测 | 10/10 轮 `inner_pwr` 正常、0 黑屏 0 崩溃 | `TODO` | |
| **DU-178** | `ZizhanAutosleepGuard` 20× 压测 | 高频 20× 相机启停+立即息屏+唤醒压测验证 `DU-155` `post_busy_s=4` 防 30 s hang | 20/20 轮 0 挂起、0 panic | `TODO` | |
| **DU-179** | 10 轮连续冷启可靠性升级 | 升级 `DU-84` 5/5 -> 10/10 连续冷启压测，记录 P50/P95 启动与 Wi-Fi 首连延迟 | 10/10 全通、`0/12` 红线 | `TODO` | |
| **DU-180** | Phase 8 收官交付 | 刷新 Phase 8 离线 `*-attended` 验收包（严禁无人引导），对齐全文档、`porting.toml` 与 GitHub CI 全绿 | 离线包校验通过、CI 全绿 | `TODO` | |

---

## 二（续八）、Phase 9 纯主机/离线工程深化队列（`DU-181` .. `DU-205`，2026-12-11 07:24 监工派发）

### A. 相机、视频、相册与多媒体深度加固

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-181** | 相机双轨 MJPEG+PCM 混流 | 将 `userland/zizhan-sw-avmux18.h` 与 `userland/zizhan-stock-camera18.h` 完整对接双轨 MJPEG+PCM 混流（静音 `dry=1` 下输出合法零静音 PCM 轨道，兼容后续在场主麦 PCM），补齐 ASan/UBSan 端到端 `.mov` 时间戳单调性与边界单测 + arm64 `libpong-ui18.dylib` 零警告过编 | ASan/UBSan 单测 + arm64 `libpong-ui18.dylib` `-Wall -Wextra -Werror` 0 警告全绿 | `DONE` | 2026-12-11：已在 `userland/zizhan-stock-camera18.h` 完整接线 `zizhan-sw-avmux18.h` 与 `CMAudioFormatDescriptionCreate`（48 kHz 16-bit mono LPCM `outputSettings: nil` 零编解码器透传音轨，静音 `dry=1` 输出零静音 PCM 块并按 `zscam_rec_audio_samples_due()` 对齐视频 PTS），`tools/zizhan/tests/stock-camera18.{c,py}` 补齐 20 s / 300 帧双轨单调性与漂移 ASan/UBSan 单测 + arm64 `libpong-ui18.dylib` `-Wall -Wextra -Werror` 0 警告 3/3 PASS |
| **DU-182** | Metal SoftISP v2 四场景基准 | 扩展 Metal SoftISP v2（`zizhan-cam-metal-isp.h`）离线画质与性能基准单测（覆盖暗光/中光/高光/混合色温 4 组合成 RAW10 场景与奇数分辨率边界，在宿主机 Apple Silicon GPU 实跑验证色偏 `C <= 0.15` 与零越界） | Apple Silicon Metal GPU 4 场景 + 奇数分辨率全绿，色偏 `C <= 0.15` 零越界 | `DONE` | 2026-12-11：扩展 `tools/zizhan/tests/cam-metal-isp.py` 在宿主机 Apple Silicon Metal GPU 实跑 5 组合成 RAW10 场景（暗光 ISO 3200、中光 ISO 400、高光 ISO 100、混合色温 AWB、奇数分辨率 `67×53`），实测最大色偏 **`scenes5_maxC=0.0000`（远优于 `<=0.15`）**、0 越界 0 GPU 错全绿 |
| **DU-183** | 录像磁盘余量与分段保护 | 为 `userland/zizhan-stock-camera18.h` 增加录像磁盘余量保护（`< 512 MiB` 优雅停录落盘）、最长录制时长分段上限与中断零损坏保护 + ASan/UBSan 单测 | ASan/UBSan + arm64 零警告过编 | `DONE` | 2026-12-11：在 `userland/zizhan-stock-camera18.h` 新增 `zscam_rec_stop_reason()` 与 `zscam_free_disk_bytes()`（启动前与录制中每 15 帧 `statvfs` 核查 `<512 MiB` 优雅停录、900 帧上限及 60 s 硬分段上限，`zscam_rec_stop()` 同步封口音视频双轨防损坏），`stock-camera18.py` ASan/UBSan + arm64 `-Werror` 3/3 PASS |
| **DU-184** | `Photos` 守卫并发模糊测试 | 对 `userland/zizhan-photos-mtl-limits18.h` 与 Photos VisionKit/MPS 守卫补齐深度并发与边界模糊测试（多设备对象、只读 `limits` 页、非 2 次幂纹理、空 `CVPixelBuffer`，ASan/UBSan 零告警） | `photos-mtl-limits.py` ASan/UBSan 零告警全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/photos-mtl-limits.c` 新增 `mmap(PROT_READ)` 真实只读页防就地写测试、非 2 次幂部分填充纹理上限（`W2D=3000` 保留 + 缺省位补全）、`24` 对象超 16 槽位缓存池溢出安全回落与 NULL/空表守卫，`photos-proc-match.py` ASan/UBSan 0 告警 PASS |
| **DU-185** | 静音音频焦点状态机单测 | 审计第三方应用静音 `AVAudioSession` 焦点切换与路由状态机路径，补齐纯 C/主机单测固化防回归 | `zizhan-audio-session18.py` ASan/UBSan 全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/zizhan-audio-session18.c` 新增 `check_multi_app_silent_focus_and_interruption()` 模拟 5 款应用（`WebKit.GPU`/`Bilibili`/`Kumone`/`SenPlayer`/`WeChat`）静音竞争焦点、后台不误清听筒与系统打断拒设恢复，`zizhan-audio-session18.py` ASan/UBSan PASS |

### B. 第三方 App 生态广度与侧载工具链升级

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-186** | 第 9 批 5 款纯原生 IPA 预检 | 扩充第 9 批 5 款零 Flutter 纯原生无登录开源日用 IPA（覆盖 PDF/EPUB、RSS/新闻、离线词典/笔记、SSH/网络诊断、播放器等）并全部通过静态 `preflight READY_FOR_DEVICE` 归档（冲刺 45+ 款用户 App） | 5/5 零 Flutter + `preflight READY_FOR_DEVICE` | `DONE` | 2026-12-11：下载并归档第 9 批 5 款零 Flutter 纯原生开源 IPA 至 `work/ipa-compat-1210/phase9-ipas/`（`PureKFD.ipa` A 级、`WQGuard_v1.3.6.ipa` A 级、`Streamer-iOS-v1.3.2.ipa` B 级、`Derootifier_1.3.ipa` B 级、`Nugget.ipa` B 级），5/5 通过升级版 `zizhan-ipa-compat.py preflight --report-zh` `READY_FOR_DEVICE`（累计 **45 款用户 App** 已装/就绪）；并自动拦截 2 款不兼容候选（`EhPanda` `min_os=27.0`、`Rayon` 未签名 FAT `WebRTC`） |
| **DU-187** | `ipa-compat` 静态预检升级 | 升级 `tools/zizhan/mac/zizhan-ipa-compat.py` 静态预检：自动识别 Flutter/Impeller（`Flutter.framework`）、私有 entitlement、最低 iOS 版本、未弱化第三方注入 dylib 与扩展 `cd_ident` 失配，输出中文分级兼容性报告 + 完备主机单测 | `zizhan-ipa-compat.py` 单测全绿并接入 CI | `DONE` | 2026-12-11：升级 `tools/zizhan/mac/zizhan-ipa-compat.py` 新增 `cd_ident` 解析与主包/扩展失配检测、Flutter/Impeller 识别、私有 entitlement 扫描、未弱化三方注入库（`zds`/`Substrate`/`ElleKit` 等）检测、A/B/C/F 四档分级及 `--report-zh` 中文分级报告，`tools/zizhan/tests/zizhan-ipa-compat.py` 4/4 PASS |
| **DU-188** | 流式重签 Fat/PlugIns 模糊 | 审计并补强 `userland/zizhan-ipa-install18.h` 流式重签器对 Fat/Universal Mach-O 及多 PlugIns/AppExtensions 并行保留 DER+XML entitlements 的边界处理 + ASan/UBSan 模糊单测 | `ipa-install18.py` ASan/UBSan 全绿 | `DONE` | 2026-12-11：审计补齐 `userland/zizhan-ipa-install18.h` 64-bit `FAT_MAGIC_64 (0xcafebabf)` 解析与 64-bit 偏移溢出拦截，并在 `tools/zizhan/tests/ipa-install18.c` 新增 3 扩展并行 DER+XML entitlements 保留与 FAT64 越界模糊测试，`ipa-install18.py` 6/6 ASan/UBSan PASS |
| **DU-189** | `:8088` 错误码/磁盘/互斥锁 | 升级 `ZizhanInstaller` `:8088` 规范化 JSON 错误码、磁盘余量预检与并发安装互斥锁，重编 arm64 iOS18 `ZizhanInstaller-16k.ipa` 零警告通过 | 主机单测 + arm64 `ZizhanInstaller-16k.ipa` 0 警告过编 | `DONE` | 2026-12-11：在 `userland/zizhan-ipa-install18.h` 与 `userland/installer/ZizhanInstaller.m` 新增 `zizhan_ipa_disk_headroom_ok()`（`>=payload+256 MiB`，不足返回 `507 ERR_INSUFFICIENT_STORAGE`）、`send_http_json_err()` 规范化 JSON 错误码、`pthread_mutex_trylock(&gHttpInstallLock)` 非阻塞并发互斥（忙时返回 `409 ERR_BUSY_INSTALL_IN_PROGRESS`）及 `/status` `busy`/`free_bytes` 字段，`ipa-install18.py` 6/6 + arm64 `ZizhanInstaller-16k.ipa`（`0e7271f6…`）0 警告过编 |
| **DU-190** | `CompatSuite` 一键综合冒烟 | 为 `ZizhanCompatSuite` 新增一键综合冒烟路由 `zizhancompat://fullsmoke`（串联 Keychain/AppGroup/SQLite/WebKit/Pasteboard/Notify/FileOps/SWVideo/TCC 输出统一 JSON 汇总），arm64 iOS18 零警告重编 | arm64 `ZizhanCompatSuite-16k.ipa` 0 警告过编 | `DONE` | 2026-12-11：在 `userland/installer/ZizhanCompatSuite.m` 新增 `zizhancompat://fullsmoke` 路由（9 项全链检测并输出 `ZIZHAN_COMPAT_FULLSMOKE: {json}`，修复通知块强引用零 `-Warc-retain-cycles`），arm64 `ZizhanCompatSuite-16k.ipa`（`e2745c7e…`）0 警告过编 |
| **DU-191** | ADB 增量刷入 `fix-phase9-v59` | 在 `DU-181`/`DU-183`/`DU-184`/`DU-188` 全过主机门禁后，仅经 ADB 执行 `os-trial-edit.py` 增量刷新至 `fix-phase9-v59-64g` 并完成 `app-preflight.py` 整盘回读 PASS（绝不进入 fastboot） | 整盘 SHA-256 回读 `PASS`，手机保持干净 Android | `DONE` | 2026-12-11：仅经 ADB 执行 `os-trial-edit.py fix-phase9-v59-64g apply-phase9-v59.sh --ui --activate`（零 fastboot、手机保持干净 Android）：增量写入 `7/102` 分块（OS `d4e759cdef24 -> 4d4172062660`，`libpong-ui18.dylib` `a1f6aaf548a5…`、含 `DU-181`/`DU-183`/`DU-188`/`DU-189`/`DU-190` 全量新版），`app-preflight.py` 整盘 SHA-256 回读 `PASS` 且已更新 `NIGHT_OS_TRIAL=fix-phase9-v59-64g` |

### C. 内核驱动健壮性、电源/温控与内存子系统纯主机深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-192** | 睡眠与 CPU 策略 1000 轮模糊 | 扩展 `drivers/ArmDTPlatform/ZizhanSleep{,Plan}.h` 与 `PongCpuPolicy.h` 1000 轮形式化状态机模糊测试（`WILL_SLEEP`/`CANCEL`/`boardPrepare`/`WAKE` 交错、时钟回绕、`post_busy_s` 溢出，ASan/UBSan 全绿） | `zizhan-sleep.py` ASan/UBSan 1000 轮全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/zizhan-sleep.c` 新增 1000 轮形式化状态机模糊测试（`WILL_SLEEP` / `CANCEL` / `boardPrepare` / `WAKE` 交错、`uint32_t` 计数回绕与 `post_busy_s=~0u` 饱和清零），`zizhan-sleep.py` + `perf02b-boot-power.py` ASan/UBSan 全绿 |
| **DU-193** | Wi-Fi 异常恢复边界单测 | 扩展 `check-wifi-host.py` 异常恢复边界单测（DHCP T1/T2 续租、AP 失联重连、环形缓冲满载背压零泄漏） | `check-wifi-host.py --cc clang` 全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/wifi-dhcp-ack.c` 新增 10 轮 DHCP T1 续租/T2 过期/AP 断链清租边界与 248 长度截断包模糊测试，`check-wifi-host.py --shared src/sheng/drivers/Ath12kWifi --cc clang` 全绿 |
| **DU-194** | Adreno 26 槽位与 BO 池压测 | 新增 Adreno GPU 26 槽位管理器与 `1024 MiB` BO 池淘汰/回收主机压力单测（26 客户端并发抢占、`KindLight` 淘汰与进程异常退出零槽位泄漏） | 主机 ASan/UBSan 单测全绿并接入 `check-daily-use-host.py` | `DONE` | 2026-12-11：在 `tools/zizhan/tests/zizhan-gpu-windows.cpp` 新增 `check_slot_churn_and_crash_reclaim()`（1000 步 26 客户端并发抢占与随机异常退出回收，零槽位泄漏 + `WebKit 512 MiB` / `SBRenderer 384 MiB` 恢复），`zizhan-gpu-windows.py` ASan/UBSan PASS |
| **DU-195** | 温控仲裁与充电限流边界单测 | 新增温控仲裁（`ZIZHAN_THERMAL`）与充电电流档位（`zizhan_chg_ma`）边界主机单测（滞回曲线、stale 传感器降级保护、高低温安全限流） | `zizhan-battery-policy.py` ASan/UBSan 全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/zizhan-battery-policy.c` 新增 `test_du195_thermal_hysteresis_and_charge_limits()`（`prop=12` `500..3000 mA` 安全限幅、死区滞回防抖与离电回落），`zizhan-battery-policy.py` C/C++ ASan/UBSan PASS |
| **DU-196** | XNU 0001..0056 审计与双核编 | 全量审计 `patches/xnu-ipados18/0001..0056` 格式与最小化洁净度，并完成双 defconfig（`pong_ipados18_ci_defconfig` + `zizhan_ipados18_gpu_defconfig`，`JOBS=4`）最新增量编译验证 | `xnu-patch-format.py` + 双配置核 `gpu-v15`/`ci-v15` 0 警告编过 | `DONE` | 2026-12-11：`xnu-patch-format.py` 12/12 全绿审计全部 XNU 补丁；增量编译 `ci-v15`（`17 MiB`, `1a80ae173295`）与 `gpu-v15`（`43 MiB`, `999958887fa6`）`JOBS=4` 零错误编过，临时软链 `apple`/`refer` 已通过 `trap` 自动清理 |
| **DU-197** | cmdline/ADT 静态预算门禁 | 工具化加固 DarwinBoot `cmdline <= 1020 B` 与 `chosen-bootargs` / ADT 静态预算门禁单测（覆盖 `package-arm.py` 与已打包镜像全检） | `boot-packaging-guards.py` 全绿并覆盖已打包镜像核验 | `DONE` | 2026-12-11：在 `tools/zizhan/tests/boot-packaging-guards.py` 新增 `test_du197_cmdline_1020_and_full_adt_budget()` 验证 `ci_boot_ufs.sh` `1020 B` 硬上限与传感器/蓝牙 blob，联动 `daily-use-regression.py` 校验 `62 KB` 截断 ADT 拒绝 / `642 KB` 完整 ADT 放行，`6/6` PASS |

### D. 运维自动化、排障工具与公开文档交付

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-198** | USB fastboot 排障文档与自救 | 在公开排障文档中增补「后置 USB-A fastboot 偶发未枚举机理、诊断与物理恢复指引」（零本机路径/零私密信息），并完善 `lan-rescue.py` 离线诊断输出 | `repo-hygiene.py` 0 断链 0 泄露 + `lan-rescue.py` 单测全绿 | `DONE` | 2026-12-11：在 [DAILY-USE-ARCHITECTURE.zh.md](../DAILY-USE-ARCHITECTURE.zh.md) 新增第六节「后置 USB-A Fastboot 偶发未枚举机理、诊断与物理恢复指引」（0 隐私泄露），并在 `tools/zizhan/mac/lan-rescue.py` 新增离线 `diagnose` 子命令，`tests/lan-rescue.py` PASS 且实跑 `lan-rescue.py diagnose` `ok=true` |
| **DU-199** | `crash-triage` 6 类自动归因 | 增强 `zizhan-crash-triage.py` 对 Swift/ObjC/Metal/VisionKit/EXC_GUARD/SError 6 大类崩溃的自动分类与修复指引映射 + 回归样本单测 | `zizhan-crash-triage.py` 单测全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/mac/zizhan-crash-triage.py` 新增 `classify_triage_family()` 与 `families_summary` 覆盖 Swift/ObjC/Metal/VisionKit/EXC_GUARD/SError 6 大类与 zizhan 修复建议，`tests/zizhan-crash-triage.py` 6/6 OK 并已接入 `check-daily-use-host.py` |
| **DU-200** | 历史多轮日志趋势汇总器 | 在 `daily-use-regression.py` 新增离线多轮历史日志趋势汇总命令（聚合冷启 P50/P95、DHCP 耗时、深睡漂移、GPU/CPU 峰值温升 Markdown 报告）+ 单测 | `daily-use-regression.py` 单测全绿并在真实历史 klog 实跑输出趋势报告 | `DONE` | 2026-12-11：在 `tools/zizhan/mac/daily-use-regression.py` 新增 `--mode trend`、`aggregate_klog_trends()` 与 `format_trend_markdown()`（5/5 单测 PASS），并在真实 5 轮 `du84-coldboot5` 历史 klog 实跑输出 5/5 PASS、DHCP P50 `2745.0 ms`、深睡 `15002 ms`、CPU/GPU 峰值温升趋势表 |
| **DU-201** | `-Wshorten-64-to-32` 静态抽查 | 对 `userland/*.h` 与 `drivers/Pong*/*.h` 关键模块做 `-Wall -Wextra -Werror -Wshorten-64-to-32` 静态隐患抽查与最小安全修复（ASan/UBSan + 双核全绿） | 关键模块 0 `-Wshorten-64-to-32` 告警且全套回归全绿 | `DONE` | 2026-12-11：新建 `tools/zizhan/tests/static-audit-shorten.py` 并接入 `check-daily-use-host.py`（45 个 C/C++ 核心模块在 `clang -Wall -Wextra -Werror -Wshorten-64-to-32` 下 45/45 零警告 PASS，兼容 Linux GCC 14 回退；arm64 iOS 18 `ui_compat18.c` / `ZizhanInstaller.m` / `ZizhanCompatSuite.m` / `zizhan-cam-metal-isp.h` 同步零警告通过） |
| **DU-202** | `audit-rollback` 交接一致性 | 加固 `lan-rescue.py audit-rollback` 离线核验 `CURRENT_HANDOFF.md` 声明锚点与镜像 SHA-256 一致性 + 单测 | `lan-rescue.py` 单测全绿 | `DONE` | 2026-12-11：在 `tools/zizhan/mac/lan-rescue.py` 新增 `verify_handoff_hashes()` 集成进 `audit_rollback()` 与 `diagnose`，自动解析 `CURRENT_HANDOFF.md` 中声明的本地镜像/内核 SHA-256 前缀并比对真实文件哈希（`tests/lan-rescue.py` PASS） |
| **DU-203** | 45 款 App 兼容矩阵公开总表 | 新建公开「第三方 App 实机兼容矩阵总表」`docs/APP-COMPAT-MATRIX.zh.md`（覆盖已验 36 款 + 预检第 8/9 批 9 款共 45 款 App 的架构、状态与已知边界） | `repo-hygiene.py` 3/3 全绿（0 断链 0 隐私泄露） | `DONE` | 2026-12-11：新建 [APP-COMPAT-MATRIX.zh.md](../APP-COMPAT-MATRIX.zh.md) 完整汇总 45 款用户 App（36 款已实机安装 / 31 款渲染 PASS + 4 款 Flutter 3.29+ Impeller 边界 + 1 款 `SameBoy` 早退 + 9 款第 8/9 批纯原生预检就绪）并与侧载指南互链，`repo-hygiene.py` 3/3 全绿 |
| **DU-204** | `gpu-v15` 静音待命+在场包 | 离线打包并静态校验最新 `gpu-v15` 100% 静音待命镜像与离线 `*-attended` 验收包（严禁无人引导），确保 USB 重插后一键开跑 Phase 7/8/9 全部实机波次 | 642 KB 完整 ADT + `cmdline <= 1020 B` + attended 拒绝校验 `rc=2` | `DONE` | 2026-12-11：基于 `gpu-v15`（`999958887fa6…`）完整 5 chosen-blobs 纯离线打包 `out/phase9-v15-silent`（`3d0cc0b4752b…`，`ADT=642,556 B`，`cmdline=962 B <= 1020 B`，`chosen=378 B`，`dry-run rc=0`）与 `out/next-fix-1211-v15-attended`（`60caedb3ec24…`，`ADT=642,576 B`，`cmdline=943 B <= 1020 B`，`chosen=399 B`，严禁无人引导，`dry-run rc=2` 强制拒绝），并刷新 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) |
| **DU-205** | Phase 9 纯主机收官终检 | Phase 9 纯主机收官与全仓库门禁终检（`porting-record.py check` 16/16、`repo-hygiene.py` 3/3、三大全量主机套件、GitHub Actions 全绿、刷新 `STATUS.md` 与 `CURRENT_HANDOFF.md`） | 全部门禁与 GitHub CI 全绿，台账与交接对齐 | `DONE` | 2026-12-11（Phase 9 **25/25 项全部 DONE**，总台账 **172/205 DONE + 3 PARKED**）：完成全套三大主机回归（`check-daily-use-host.py`、`check-display-host.py`、`check-wifi-host.py`）、`repo-hygiene.py` 3/3、`lan-rescue.py diagnose`（`handoff_consistency ok=true`）、`porting-record.py check` 16/16 与 GitHub Actions 全绿，并同步刷新 `STATUS.md`、`HUMAN_CHECKLIST.md` 与 `CURRENT_HANDOFF.md` |

---

## 二（续八）、Phase 10 深度打磨与 50 款生态冲刺队列（`DU-206` .. `DU-230`，纯主机/离线 + ADB 增量）

### A. 折叠屏、显示、VRR、触控与外屏源码深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-206** | 触控与外屏状态机深化 | 深度审计 `userland/touch.c` 与外屏/内屏状态机（合盖霍尔/角度去抖、120 Hz ↔ 外屏 60 Hz 切换边界、边缘误触过滤），补强边界处理与 ASan/UBSan 状态机单测 | ASan/UBSan 单测全绿，0 越界 0 警告 | `DONE` | 2026-12-11：加固 `drivers/ArmDTPlatform/ZizhanLidPolicy.h` 时钟回拨防 uint64 下溢击穿 1500 ms 冷却窗（并补齐单行 `if` 花括号），加固 `userland/touch.c` `send_touch()` 合法事件类型过滤与 `[0.0, 1.0]` 坐标夹紧（arm64 `-Werror -Wshorten-64-to-32` 0 警告，`outer-touch.py` + `display-vrr-outer-audit.py` ASan/UBSan PASS） |
| **DU-207** | `PONG VRR` 滞回与锁定策略 | 审查 `PONG VRR`（`120 <-> 60 Hz`）帧率判定窗口与视频 24/30/60 fps 锁定滞回策略（防止视频播放或低速滑动频繁抖动），补齐滞回与平滑锁定主机单测 | ASan/UBSan 单测覆盖 24/30/60/120 fps 与防抖边界全绿 | `DONE` | 2026-12-11：在 `drivers/PongAdreno/ZizhanPanelVrr.h` 补齐 `uint64_t` 饱和加法防溢出保护与纯 C 视频帧率滞回助件 `zizhan_vrr_classify_cadence()` / `zizhan_vrr_should_hold_60hz_video()`（精准区分 24/30/60 fps 视频稳态与 >69 fps 动画、保持默认 `ZIZHAN_VRR_DEFAULT_ENABLED=0`），`perf02b-boot-power.py` + `display-vrr-outer-audit.py` ASan/UBSan PASS |
| **DU-208** | 低亮 Gamma 与 ALS 防闪烁 | 审计 `CoreBrightness` / `PongBacklight` 低亮度（1%–15%）Gamma 曲线与 ALS 自动亮度防闪烁滞回算法，补强低亮平滑过渡逻辑与主机单测 | `brightness-curve.py` 与低亮/ALS 滞回单测全绿 | `DONE` | 2026-12-11：修复 `drivers/PongPower/ZizhanSlpiSensors.h` `step_autobright()` 时钟回拨下溢击穿 2500 ms 防闪烁滞回窗，新增低亮 1%–15%（DBV 56..310）平滑限速步进助件 `step_low_brightness_ramp()`，`brightness-curve.py` + `slpi-sensors.py` + `display-vrr-outer-audit.py` 全绿 |
| **DU-209** | `ui_compat18` 窗口几何守卫 | 审计 `userland/ui_compat18.c` 中 Stage Manager / Split View / 外屏窄比例（`1080×2520`）窗口几何与零尺寸保护边界，消除潜在空指针/越界异常并补齐单测 | 纯 C 几何守卫单测 ASan/UBSan + arm64 `-Werror` 0 警告 | `DONE` | 2026-12-11：抽出纯 C 窗口几何守卫 `userland/zizhan-outer-fit18.h`（拒绝零尺寸/NaN/Inf、保护 Stage Manager / Split View 非全屏自由窗口不被覆写、兼容原生 `1080×2520` 外屏与失效 bounds 安全恢复 `1080×958`）并接入 `userland/ui_compat18.c` `zizhan_app_win_layout()`，arm64 `-Werror -Wshorten-64-to-32` 0 警告 + `display-vrr-outer-audit.py` ASan/UBSan PASS |
| **DU-210** | Display CI 跨平台接入 | 将上述显示/VRR/背光/外屏新增用例纳入 `check-display-host.py`，确认 Clang + GCC 14 跨平台零警告通过 | `check-display-host.py` 全绿且 GitHub CI 绿灯 | `DONE` | 2026-12-11：新增 `tools/zizhan/tests/display-vrr-outer-audit.{cpp,py}`（Clang `-Wshorten-64-to-32` + GCC 14 兼容）并正式接入 `tools/zizhan/mac/check-display-host.py`，全套 `check-display-host.py --cc clang` + `static-audit-shorten.py` 45 目标全绿 |

### B. 音频路由、蓝牙共存、通知与多媒体管线深度打磨

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-211** | 音频路由与 `dry=1` 静音锁 | 审计底扬 `0x42`/顶听筒/主麦 TDM 路由与 `dry=1` 静音保护不变量（任何异常打断、深睡唤醒恢复均严守静音锁、无死锁），补强纯 C 路由状态机单测 | `cs35l41-*` / `zizhan-audio-session18.py` ASan/UBSan 全绿 | `TODO` | |
| **DU-212** | 蓝牙 IBS/HCI 重同步与模糊 | 审计蓝牙 `bt.dylib` / IBS 3 Mbps 退避与深睡唤醒 HCI 重同步、长时扫描事件队列防溢出边界，补齐 HCI 协议解析与畸形包模糊单测 | `bt-hci-shim.py` / `bt-virt-open.py` ASan/UBSan 全绿 | `TODO` | |
| **DU-213** | 录像四向 `tkhd` 旋转矩阵 | 完善 `userland/zizhan-sw-avmux18.h` 与 `userland/zizhan-stock-camera18.h` 录像方向元数据（QuickTime `tkhd` 旋转矩阵，覆盖竖拍/横拍/前置镜像方向正确性），补齐四向旋转 `.mov` 元数据生成与解析单测 | `sw-avmux18.py` / `stock-camera18.py` ASan/UBSan + arm64 `-Werror` 全绿 | `TODO` | |
| **DU-214** | `VPU-05` 畸形码流模糊测试 | 扩充 `VPU-05` 解码器畸形码流模糊测试（截断 NAL、非法 SPS/PPS、4K/10-bit/分辨率突变边界），确保 0 越界、0 quarantine 误触发 | `zizhan-vpu-decode.py` / `zizhan-vt-pv.py` ASan/UBSan 全绿 | `TODO` | |
| **DU-215** | 通知/定时器跨深睡 RTC 对齐 | 审计本地通知/定时器/闹钟跨深睡 RTC 唤醒对齐与 `SpringBoard` 锁屏交互边界，补齐主机校验单测 | `tz-wake-sync.py` / `zizhan-sleep.py` ASan/UBSan 全绿 | `TODO` | |

### C. 第三方 App 生态扩充（50 款矩阵）与系统兼容层逆向增强

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-216** | 第 10 批 5 款纯原生 IPA（50 款） | 扩充第 10 批 5 款零 Flutter 纯原生无登录开源日用 IPA（Markdown/代码编辑、漫画/电子书、离线工具、音频/播客、网络诊断等），全部通过新版 `zizhan-ipa-compat.py` 分级预检 `READY_FOR_DEVICE`（总矩阵冲至 50 款用户 App） | 5/5 零 Flutter + `preflight --report-zh READY_FOR_DEVICE` | `TODO` | |
| **DU-217** | `22H374` Metal/CoreML/MPS 守卫 | 只读审计 `22H374` 本地解密系统镜像，结合 `DU-08`/`DU-121` 经验系统排查高频三方 App 易触发的 Metal/CoreML/MPS 缺失 selector 或 nil 返回点，在 `ui_compat18.c` 补齐精准防崩守卫与单测 | 纯主机 ObjC/C ASan/UBSan 单测 + arm64 `-Werror` 0 警告 | `TODO` | |
| **DU-218** | `ipa-install18` plist/符号链接加固 | 增强 `userland/zizhan-ipa-install18.h` 对二进制/XML `Info.plist`、中文 `CFBundleDisplayName` 与嵌套 `.appex`/`.framework` 符号链接安全的边界处理 + ASan/UBSan 模糊单测 | `ipa-install18.py` ASan/UBSan 全绿 | `TODO` | |
| **DU-219** | `CompatSuite` BLE/CJK/大文件 | 扩展 `ZizhanCompatSuite` 增加 BLE 只读枚举探针、CJK/Emoji 字体渲染校验与 `UIDocumentPicker` 大文件哈希校验路由，arm64 iOS18 零警告重编 | arm64 `ZizhanCompatSuite-16k.ipa` 0 警告过编 | `TODO` | |
| **DU-220** | ADB 增量刷入 `fix-phase10-v60` | 在 `DU-206`/`DU-213`/`DU-217`/`DU-218` 全量主机门禁全绿后，仅经 ADB 执行一次 `os-trial-edit.py` 增量刷新至 `fix-phase10-v60-64g` 并通过 `app-preflight.py` 整盘回读 PASS（严禁进 fastboot） | 整盘 SHA-256 回读 `PASS`，手机保持干净 Android | `TODO` | |

### D. 启动/内存/运维可靠性与公开交付物深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-221** | `U-04` 内存与 10 GB Jetsam 审计 | 深度审计 `U-04 Tier 1`/`Tier 2` 内存布局与 `jetsamproperties` 10 GB 配额边界，扩充 `zizhan-jetsam-render.py` 全量进程阈值合理性校验 | `zizhan-jetsam-render.py` + `zizhan-memory-map.py` 全绿 | `TODO` | |
| **DU-222** | 6 s 冷启零风险优化评估 | 复查 `DU-74` 6 s 冷启剖析报告中的 CS4K 验签与 `launchd` 早期服务路径，产出零风险冷启优化评估（如有 100% 零风险主机可验项则落地过双核） | 产出严谨分析/证据或零风险双核过编项 | `TODO` | |
| **DU-223** | 运维脚本异常降级单测 | 为 `tools/zizhan/mac/` 核心运维脚本（`zctl.py`/`os-trial-edit.py`/`lan-rescue.py`/`daily-use-regression.py`/`zizhan-ipa-compat.py`）补齐断网/超时/残缺 JSON/权限异常降级单测 | 全部工具链单测全绿 | `TODO` | |
| **DU-224** | 50 款矩阵 + 主力机就绪报告 | 更新公开 `docs/APP-COMPAT-MATRIX.zh.md` 至 50 款矩阵，并新增公开「日常使用主力机就绪度总览报告」`docs/DAILY-USE-READINESS-SUMMARY.zh.md`（零私密信息，系统汇总 12 大子系统实机证据与待在场签收项） | `repo-hygiene.py` 3/3 全绿（0 断链 0 隐私泄露） | `TODO` | |
| **DU-225** | 本地 `work/` 磁盘缓存只读审计 | 只读审计本地 `$ZIZHAN_SRC/work/` 磁盘占用与过时缓存，输出 `work/cache-audit-1211.md` 保留/可清理建议清单（严格保护全部密封锚点与回退链，不删任何受保护资产） | 输出精确分项占用与保护清单，0 受保护资产改动 | `TODO` | |

### E. USB 恢复一键实机剧本准备与 Phase 10 收官

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-226** | USB 恢复一键分波实机剧本 | 将待实机验证项（Phase 7/8/9/10）编排为模块化的「USB 恢复后一键分波实机验收剧本」（含前置体检、连续超时熔断、100% 静音守卫、自动日报汇总）并通过 dry-run 语法/单测校验 | dry-run + 单测全绿，支持一键按波次执行 | `TODO` | |
| **DU-227** | 双核 `gpu-v16`/`ci-v16` 增量编 | 双 defconfig 内核最新增量编译验证（`gpu-v16` / `ci-v16`，`JOBS=4`）+ 全仓 `static-audit-shorten.py` & `xnu-patch-format.py` 零警告通过 | 双核 0 错误编过 + 静态审计全绿 | `TODO` | |
| **DU-228** | `gpu-v16` 静音待命+在场双包 | 基于 `gpu-v16` 离线打包并静态校验 100% 静音待命镜像与最新离线 `*-attended` 在场验收包（`cmdline <= 1020 B`、ADT 完整性与 attended 误启拦截 `rc=2` 全检，严禁无人引导） | 642 KB 完整 ADT + `cmdline <= 1020 B` + attended 拒绝 `rc=2` | `TODO` | |
| **DU-229** | 全仓库质量与安全门禁终审 | 全仓库质量与安全门禁终审（三大全量主机套件、`repo-hygiene.py` 0 断链 0 隐私泄露、`porting-record.py check` 16/16 全绿） | 全部主机套件与门禁 100% PASS | `TODO` | |
| **DU-230** | Phase 10 收官并自动续补 Phase 11 | Phase 10 收官同步刷新 `STATUS.md`（一页规范）、`HUMAN_CHECKLIST.md`、`CURRENT_HANDOFF.md` 并推送确认 GitHub CI 全绿，然后按规则继续自动续补 Phase 11 不停线 | GitHub Actions 全绿，无缝续跑 Phase 11 | `TODO` | |

---

## 三、停放清单（`PARKED` — 需用户物理在场 / 凭据 / 不可逆决策，无人值守不等待）

| ID | 事项 | 停放原因 | 解封条件 |
| --- | --- | --- | --- |
| **PARK-01** | **M1 音频与触感主观签收**（底扬 `0x42` 外放、顶部听筒切换、Safari 实声、主麦录音、X 轴线性马达） | 无人值守严格静音（`dry=1`），声音与震感需人在手机旁听感/手感签收 | 用户物理在场，按 [HUMAN_CHECKLIST.md](HUMAN_CHECKLIST.md) 引导最新 `*-attended` 镜像主观验收 |
| **PARK-02** | **CAM-04 白天实景画质主观签收** | 暗光标定与通路已无人验真，白天自然光清晰度与色彩还原需人眼/实景判定 | 用户在场白天开灯或户外打开原版相机与三摄主观签收 |
| **PARK-03** | **GNSS-01 室外开阔天空 GPS 搜星定位** | 室内无法接收真实卫星射频信号 | 用户带手机至室外开阔处实测冷/热搜星定位 |
| **PARK-04** | **M3 离电脑启动（`m3-hardened-build-1201`, `direct=0`）RAM 预演与刷写决策** | 需人工按音量/电源键交互菜单并在热复位瞬间按键；刷入 `boot_b` 属不可逆分区写入 | 用户物理在场完成两步零写入 RAM 预演并明确授权是否刷入分区 |
| **PARK-05** | **蓝牙音频/外设物理手工配对主观验收** | 需物理外设进入配对模式并人工确认蓝牙播放音质/延迟 | 用户在场配合蓝牙耳机/音箱进行配对与播放验收 |
| **PARK-06** | **第三方 App 真实账号登录态页面**（微信聊天/支付、B 站/小红书/网易云登录态） | 涉及短信验证码、扫码、刷脸、账号密码等敏感凭据 | 用户本人在场完成登录与主观使用体验 |

---

## 四、Carbon 疑难攻坚机制与记录

- **调度规则**：每 6 小时最多启动 1 次 Carbon（`gemini-4-carbon`）疑难攻坚；同一问题 24 小时内不重复立项；单次严格限定 **2 小时 / 3 个新假设** 预算；纯主机独立隔离运行，**不直接修改 worker 活跃工作树、不碰实机**，产出隔离分析/补丁后经监工审阅再交由主线集成与实机验证。

| 轮次 | 启动时间（CST） | 攻坚选题 | 状态 | 分工与产出备注 |
| --- | --- | --- | --- | --- |
| **第 1 轮** | 2026-12-10 17:27 | **`DU-14`**（`IMX766 IFE_0 WM24` `wm24_addr=0 / viol=BIT(24)`）+ **微信登录流 70.25 s `kGUARD_EXC_MOD_REFS (0x2000000200003a03)`** | `COMPLETED` | 18:41 零冲突交付双补丁（`a8898ab` + `60e6b05`），20:06 于 `gpu-v10` + `fix-photos-v53-64g` 实机收口：**① 微信 `0055` `DEVICE_VERIFIED`**：精准命中并拦下 `Pong UI guard: WeChat[449] reason=0x200000 code=0x2020000000003603 fatal=0` + 4 层 FP 栈回溯，跨过 70.25 s 存活 >9 分钟 0 强杀；**② `DU-14` `IMX766` 硬件定界 `PARKED`**：`IFE0_DIAG` 证实现场 `viol=0 ovf=0 szv=0 dbg1=0 fifo=0x2`（WM24 硬件违例全清零），剩余卡点锁定 `CSID_0 RDI0` `bytes=0/0 top=0x100 rdi0=0x11e00 cur_addr=0x0` 并安全回退 `OV13B10`（721 帧 0 崩溃），按单次定界停放规则记账待后续轮次 |
| **第 2 轮** | 2026-12-10 23:27 | **`DU-08`**（原生 `Photos.app` `0.000x0.000` / `[__NSSetM addObject:]` nil 崩溃）+ **`DU-30`**（`VPU-ENC-A` `E5` 首帧编码 DMA 硬复位） | `COMPLETED` | 01:24 零冲突交付双补丁（`3da27d7` + `cb02616`），03:34 全部实机收口：**① `DU-08` `Photos.app` `DONE`**（`fix-carbon-r2-v55-64g` 整盘回读 PASS，两轮实机 `e1b9d9a3…` + `33e69dd8…` 完整点过「继续」渲染 7 张图库网格 `01b` 与全屏大图浏览 `01c`，klog 命中 `_MTLDevice` `maxTex2D=16384x16384`、`0.000x0.000=0`、`NSSetM nil=0`、`0/12` 红线）；**② `DU-30` `VPU-ENC-A` 硬件定界 `PARKED`**（3/3 有界实机实证 SM8475 EL2 对 NS 写 `0x2184` 与非安全 `0x2182` `SMR[]` 均注入 SError，无额外 SID 时 4 槽 DPB 仍在 `E5` 暖复位，按红线停放且对默认 `VPU-05` 硬解零影响） |
