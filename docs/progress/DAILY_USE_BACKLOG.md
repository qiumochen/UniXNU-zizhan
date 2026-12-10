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
| **DU-05** | 第三方 App | 评估并纳入更多开源/无登录限制的日常实用工具 IPA（如 PDF/电子书阅读器、SSH/终端、媒体播放器、计算器/工具类）扩大兼容矩阵 | 至少新增 2–3 款免费/开源脱壳实用 IPA 通过 `zizhan-ipa-compat.py` 预检、实机安装、冷启与基础交互 PASS，记录结果 | `TODO` | 优先选开源/无登录墙的真实工具包 |
| **DU-06** | 多任务 / 稳定性 | 第三方大内存 App（Bilibili / 小红书 / 微信）与系统 App（Safari / Photos / Settings）连续前后台切换与重返稳定性验证 | 连续 `>=8` 次跨 App 切换存活率 100%、0 Jetsam 误杀前台/关键 daemon、GPU BO 池 `1024 MiB` 零降级、无黑屏 | `DONE` | 2026-12-10：捕获并根治 `NativeAdrenoMaxClients=16` 槽位耗尽黑屏（`0xe00002d5`），扩容至 **26 槽位 + `KindLight` 64 MiB 后台优先档**；双核（CI `7dd77c2e…` / GPU `cafe4849…`）+ `daily-use-26slot-1210` 10 分钟 11+ App 实机切换：`0` 槽位拒绝、`Files` 获新 `slot 16`、`0` Jetsam、`0` 黑屏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### B. 日常系统交互、输入法、文件/照片与本地通知

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-07** | 输入法 / 剪贴板 | 中/英文软键盘弹出、文本输入（Notes / Safari 地址栏）、`UIPasteboard` 剪贴板读写实机自动化验证与输入法缺陷修复 | 截屏实证软键盘完整渲染无错位/黑块；输入文本回显正常；跨进程剪贴板读写一致；0 `kbd`/`TextInput` 崩溃 | `DONE` | 2026-12-10：`Safari` 地址栏弹出英文 QWERTY 软键盘 + 剪贴板工具栏（`du07-safari-kbd.jpg`）；`备忘录` 新建笔记弹出简体中文拼音软键盘及候选栏（`我 你 在 这 不 是 一 好` + 光标，`du07-notes-after-typing.jpg`），0 `kbd`/`InputUI` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-08** | 文件 / 照片 / 分享 | `Photos` 与 `Files` 读写、写入照片至系统相册（DCIM/PHPhotoLibrary）、缩略图回显与 `UIActivityViewController` 分享表单实机验证 | 实机写入测试图片/文件后可在 `Photos` / `Files` 正常列举与打开；触发分享表单弹出渲染无崩溃；0 `assetsd`/`fileproviderd` 致命错误 | `IN_PROGRESS` | 2026-12-10：已验证 `Files` 渲染与相机写入 2 张照片入系统相册；Batch 3 捕获 `Photos` 点击后 `-[__NSSetM addObject:]: object cannot be nil` 异常，待定位修复并补测分享表单 |
| **DU-09** | 通知 / 本地化 | 本地通知（`UNUserNotificationCenter`）触发与弹窗交互、系统时间/时区/简体中文区域与中文字体渲染完整性核查 | 实机触发本地通知并成功展示/清除；系统时间、简体中文文案、emoji 与 CJK 混排截屏无缺字方块；0 `SpringBoard`/`UserNotifications` 崩溃 | `IN_PROGRESS` | 2026-12-10：锁屏农历+公历中文时钟（`12月10日周四 · 丙午年冬月初二`）及系统/第三方 CJK 字体渲染已实屏核验，待补主动触发本地通知横幅验证 |
| **DU-10** | 系统设置 | `Settings` 日常高频页面逐页实机遍历（Wi-Fi / 蓝牙 / 显示与亮度 / 通用关于本机 / 电池 / 辅助功能） | 全部高频二级页面点击可进、显示真实硬件/电池/网络信息、返回正常，0 崩溃 0 白屏 | `DONE` | 2026-12-10：实机逐页截屏遍历 `通用 / Wi-Fi / 蓝牙(实时扫描) / 电池 / 显示与亮度 / 关于本机(iOS 18.7.10, 照片 2, 可用 45.54 GB)` 6 大高频页，0 崩溃 0 白屏 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-11** | Safari 浏览 | `Safari` 日常多标签浏览、中文搜索输入、网页滚动与图片加载压测 | 连续打开多个真实网页、滚动、切标签、关闭标签 `>=5` 轮，0 `MobileSafari`/`WebKit` 崩溃，无白屏卡死 | `DONE` | 2026-12-10（Batch 3）：实机连续加载并滚动百度/必应/Apple CN/Bilibili/新浪新闻 5 个真实标签页并跨深睡保持渲染（`du24-r2-awake.jpg`），0 `MobileSafari` 崩溃（5 重载并行时 1 次 `WebKit.GPU` 单进程 Jetsam 自动无感恢复已归档至 `DU-27`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### C. 相机日常可用性深化

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-12** | 相机 / GPU | 将已 `HOST_VERIFIED` 的 **Metal Compute SoftISP**（`userland/zizhan-cam-metal-isp.h`）实机接入相机取景管线（提供运行时开关回退 CPU 路径），实机对比帧率、CPU 占用与成像质量 | 实机启用 Metal SoftISP 取景成功出帧、0 Metal/GPU 错误、色彩与 CPU 标定 v2 一致（暗室低色偏），记录 FPS 与 CPU 对比指标；开关关闭可无损回退 CPU | `DONE` | 2026-12-10（Batch 4 / `fix-metal-isp-v49-64g` / `gpu-v8`）：预编译 14,084 B `MTLB` AIR 经 `newLibraryWithData:` 在 **Adreno 730 Turnip Metal** 实机首通（`METAL_ISP READY`），**420+ 帧 ~16–20 fps（~6× 提速）**，内核 `isp_us` 降 **80–150×**（`320–350 ms -> 2.17–4.98 ms`），GPU 稳态 `10.5–30.0 ms/帧`，三摄+快门+缩略图 0 错误 0 崩溃；暗室高 ISO 尚缺 GPU 色度降噪故保持 `zizhan_cam_raw10=0` 默认 CPU 安全回退 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-13** | 相机 / 相册 | 实机打通并验证原版 `Camera.app` 拍照保存至系统相册（Photos/DCIM）、左下角缩略图回显、三摄（`0.6x / 1x / 前置`）切换与连拍体验 | 自动化点击原版 `Camera.app` 切三摄 + 按快门保存后，Photos/DCIM 新增有效 JPEG 且尺寸/色彩正常、缩略图更新、0 崩溃 | `DONE` | 2026-12-10：实机点击原版 `Camera.app` 切三摄（`1x / 0.6x / 前置 IMX596 1920x1080`）+ 连续快门保存 2 张，系统 `关于本机 → 照片` 计数=`2`；Batch 4 在 `zizhan-stock-camera18.h` 补齐左下角 `54×54` 实时缩略图回显并于 CPU/Metal 双路径实屏验真，0 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-14** | 相机 / 硬件 | 对 **`IMX766 IFE_0 WM24`** 开展有界深度排查（核对 Android / SM8475 VFE 680 `bus_ver=0x20020000` WM24 寄存器偏移、stride/format 与 IRQ 掩码） | 若定位到正确寄存器排布则实机抓出有效非零 `IMX766` 帧；若 3 个假设或 90 分钟无突破即明确记录已排除假设并 `PARKED`，保持安全回退 `OV13B10` | `TODO` | 严格 3 假设/90 分钟红线；已排除 `mode=2/4/1` 扫频 |
| **DU-15** | 相机 / 稳定性 | 相机高频启停（打开→切三摄→拍照→切后台→关闭→重开 ≥5 轮）长稳与内存/IOSurface/DMA 泄漏核查 | 5/5 轮正常出流、无卡死、无 SMMU fault、释放后无残留相机功耗/内存泄漏 | `DONE` | 2026-12-10：单会话实机 **11 次 `OPEN PASS` + 10 次 `CLOSED`** 高频启停切换，**10/10 `rails_off=1`**、**`0` SMMU fault**，末轮取景正常 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### D. 显示、折叠屏与 VRR 日用打磨

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-16** | 显示 / VRR | **`pong_vrr=1`** 长稳回归压测（连续 UI 交互 + 1080p 视频 + 息屏深睡唤醒 + 横竖屏切换），评估是否具备默认开启条件 | 全程 `vrr_err=0, skips=0, zc_timeouts=0`，记录静止/滑动/视频各场景切换次数与帧延迟中位数/p90，给出默认开启评估结论 | `DONE` | 2026-12-10（Batch 2+3）：跨 11-App 多任务、3 轮折叠、5 站点 Safari、5 轮深睡唤醒及 VPU-05 1080p 基准均 `to60=3 to120=3 skips=0 res=0, zc_timeouts=0`，控制面具备默认开启稳定性（主观顺滑度待在场签收） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-17** | 显示 / 多任务 | 四向屏幕旋转（0/90/180/270°）、Split View / Slide Over 分屏与多任务切换器过渡边界回归 | 旋转及分屏切换期间无撕裂/拉伸错位/黑帧、`SpringBoard`/`backboardd` 0 崩溃 | `TODO` | 重点验证 iPadOS 特色多窗口体验 |
| **DU-18** | 折叠屏 / 外屏 | 内屏↔外屏状态机自动化回归（虚拟合盖/展开 + 电源键亮灭 + 锁屏时钟与 `1:1`/`2:1` 缩放切回内屏 120 Hz） | 连续 `>=3` 轮虚拟合盖→外屏亮灭→展开恢复均 PASS，截屏核验分辨率与裁剪无回归 | `DONE` | 2026-12-10（Batch 3）：3/3 轮虚拟合盖→外屏 `1080×2520` 时钟（含第 2 轮电源键亮灭）→展开内屏 `inner_display_pwr=1` 恢复全通（`du18-r1-outer.jpg`），0 回归 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-19** | 显示 / 锁屏 | 锁屏/主屏/控制中心亮度调节、深色/浅色外观切换与动态壁纸交互长稳回归 | 控制中心连续调节亮度与外观切换 `>=10` 次 0 `CoreBrightness`/`AegirPoster`/`backboardd` 崩溃 | `DONE` | 2026-12-10：`设置 → 显示与亮度` 连续深色 OLED ↔ 浅色外观切换（`du19-dark-mode.jpg`）+ 控制中心亮度/音量面板下拉，0 `CoreBrightness`/`backboardd` 崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |

### E. Wi-Fi / 蓝牙 / GPS 日用鲁棒性

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-20** | Wi-Fi | 长时间连通、多轮息屏深睡唤醒重连、DHCP 续租（requested/T1）与连续多段大文件下载吞吐稳定性压测 | `>=3` 轮深睡唤醒均在 `<5 s` 内恢复路由与 DNS，无 `169.254`、无 `lost-discover` 暴增，多段下载平均速率稳定 `>=15 Mbps` | `DONE` | 2026-12-10（Batch 3）：5/5 轮深睡唤醒均在 **`0.14–0.77 s`** 恢复连通，`state=6`、`RX=105,244`、`DHCP ack=2504 ms direct`、`lost-discover=0`、`0` 错误、`0` `169.254`（活跃吞吐 `18.39 Mbps` 见 `closedloop-v2`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-21** | Wi-Fi / 边界 | Wi-Fi 开关切换（关闭→重开）、空闲省电（PS）与突发吞吐切换边界回归 | 开关 Wi-Fi `>=3` 次均 `direct` 拿 IP 且网络栈不挂死，`wifi-service18` 0 崩溃 | `TODO` | 避免日用开关飞行模式/Wi-Fi 失联 |
| **DU-22** | 蓝牙 | 蓝牙后台常驻、`bluetoothd` 息屏深睡唤醒稳定性与 HCI/BLE 自动化扫描链路回归 | 深睡唤醒前后 `bluetoothd` 存活 0 崩溃、HCI 控制器保持就绪、BLE 扫描能正常回调广播包（手工配对归 `PARK-05`） | `DONE` | 2026-12-10（Batch 3）：跨 7 次深睡唤醒 `bluetoothd` 0 崩溃，`rx=24714 tx=15983 hci forwarded=240 ibs wakes=72 fail=0`，实收周边 BLE 广播包（`AD flags`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-23** | GPS / GNSS | `zizhan_gnss=2` 室内协议链路（QMI/LOC 启停、NMEA/状态回传）回归与按需启停低功耗门控评估 | 定位服务启停链路 0 崩溃、无定位订阅时确认零多余常驻功耗，给出是否默认按需开启建议（室外搜星归 `PARK-03`） | `TODO` | 室内无卫星信号，仅验控制面与功耗门控 |

### F. 电池、充电、温控、深睡与长稳压测

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-24** | 综合长稳 | 多轮连续「活跃使用（App+视频+相机）→ 息屏深睡 → 唤醒解锁 → App 切换」长稳压测（`>=5` 轮） | 5/5 轮全通，0 冻屏、0 崩溃、0 红线；记录每轮内存空闲、GPU BO 池占用、温度、电池电量与深睡时长曲线 | `DONE` | 2026-12-10（Batch 3）：5/5 轮活跃应用→深睡→唤醒全通，7 次深睡 `105,014 ms`、`28/28` 核离线恢复 `0` 失败、`zc_delta=+147..+275/轮`、`0` 冻屏、`0` 内核/核心服务崩溃 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-25** | 电池 / 温控 | 充电电流档位（`zizhan_chg_ma`）、电量计读数连续性与 `ZIZHAN_THERMAL` 温控仲裁策略核查 | 充电开关/档位调节生效、电压/电流/电量/温度无跳变与 `invalid=0`，高负载下温控逻辑符合预期 | `DONE` | 2026-12-10（Batch 3）：`PongBattery: 100% 4366mV -5mA 32.9°C full 3414/4500 mAh` 稳定无跳变；`ZIZHAN_THERMAL samples=290 stale=0 invalid=0 apply=1`，峰值 `75.3 °C` 触发 1 次限频窗并平稳回落至 `46–48 °C` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-26** | 功耗 / 深睡 | 熄屏深睡唤醒源审计与后台功耗进一步收紧（分析深睡期间各中断/定时器唤醒原因） | 产出唤醒源统计报告，消除可定位的非必要后台高频唤醒，深睡维持 `<1 W` 且不破坏闹钟/通知唤醒 | `DONE` | 2026-12-10（Batch 3）：7/7 次深睡均严格由设定定时器（`source=timer intid=27 asleep_ms=15002`）唤醒，`spurious=0 masked=0 cpu_off_fail=0`，零多余后台伪唤醒 → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-27** | 内存 / Jetsam | 多重 App 驻留与高内存压力演练（验证 5 banks `9,983.94 MiB` 与 GPU BO 池 `1024 MiB` 回收策略） | 连续拉起 10+ 系统与第三方 App 不触发内核 panic/核心服务连环重启，回退桌面后内存与 BO 池可平滑释放 | `TODO` | 确保 10 GB 受管内存可用不虚标 |

### G. 视频硬解与硬编（VPU）

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-28** | VPU 硬解 | 真实播放器 / Safari 多分辨率与多码率（720p/1080p H.264/HEVC、拖动 seek、暂停恢复、前后台切换）`VPU-05` 硬解健壮性压测 | 全场景 `zc_frames` 正常递增、`sw_bands=0`、seek 与切后台恢复无花屏/无卡死/无 VPU timeout | `DONE` | 2026-12-10（Batch 3/4）：26 槽位同核复验 `ZIZHAN_VT_BENCH18` 11 阶段全绿（H.264 1080p `54.5 fps`、HEVC 1080p `59.0 fps`、`CONCURRENT_DONE`、`BFRAME_DONE 4/4`、`DYNRES_DONE 40 frames`、`SIGKILL_RECOVERY_DONE`、`zc_frames=170, quarantine=0, auto_offs=4`）+ Safari 1080p 实播 `sw_bands=0` → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-29** | VPU 边界 | 4K / 10-bit / 异常码流平滑回退软解边界回归 | 播放 `>1920x1088` 或 10-bit 码流自动回退软解、不触发 VPU 复位/SMMU fault，切回 1080p 后硬解仍立即可用 | `DONE` | 2026-12-10（Batch 3/4）：`ZIZHAN_VT_BENCH18` Stage 5 `4K_GATE_DONE` 同核复验 `st=0 hw=0 ons=1 quarantine=0 sw_4k_fallback=1`，4K 码流平滑回退软解且后续 1080p 硬解立即可用（`zc_frames=170, quarantine=0`） → [12-10 记录](2026-12-10-daily-use-sideload-apps.md) |
| **DU-30** | VPU 硬编 | **`VPU-ENC-A`**（`zizhan_vpu_probe=5`）在 `zizhan_vpu_encode_probe5_run` 内细化分步埋点，定位 `STEP session_enter` 后硬复位点 | 定位精确到具体 HFI/寄存器命令，尝试修复或给出可复现硬件原因；严格遵守 **3 假设/90 分钟红线**，无突破即停放且不影响默认启动与 `VPU-05` | `HOST_VERIFIED` | `vpu-enc-probe5-v5` 已二分至 `STEP session_enter` 之后 |

### H. 工具链、自动化测试与门禁覆盖

| ID | 领域 | 目标 | 验收标准 | 状态 | 证据 / 备注 |
| --- | --- | --- | --- | --- | --- |
| **DU-31** | 测试基建 | 增强第三方 App 自动化交互测试与崩溃归因工具链（扩展 `zizhan-ipa-compat.py` / `zizhan-crash-triage.py` 支持多步 UI 脚本与自动 `.ips` 摘要） | 主机单测 PASS；能在一次无人实机会话中自动跑完安装+多步交互+截屏+崩溃归因 JSON 报告 | `TODO` | 显著降低后续每轮实机验证成本 |
| **DU-32** | 交付 / 验收 | 离线刷新在场验收镜像与 `HUMAN_CHECKLIST.md`（汇聚本阶段全部已 `DEVICE_VERIFIED` 修复，严禁无人值守引导） | 产出校验通过且 `cmdline <= 1020 B` 的最新离线 attended 镜像，更新 `HUMAN_CHECKLIST.md` 与 `CURRENT_HANDOFF.md` | `TODO` | 待首批关键修复（`DU-01..DU-04` / `DU-12` 等）实机验真后刷新 |
| **DU-33** | CI / 门禁 | 持续维护双 defconfig 编译、`check-daily-use-host.py` / `check-display-host.py` / `check-wifi-host.py`、`porting.toml` 与隐私零泄露门禁 | 每次重要提交均通过 `porting-record.py check`、零私密信息扫描与 GitHub CI 全绿 | `IN_PROGRESS` | 随每批改动持续执行 |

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
