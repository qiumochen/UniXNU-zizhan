# Carbon R9 `DU-812` O-2 `dispext0` `1080×2520` 满屏原生输出路径反汇编取证报告

- **时间**：2026-12-15（UTC+8）
- **基线**：`origin/main` `1b078464f313a5eb77911eea0a6df98e4de3b41a`（独立隔离工作树，分支 `wip/carbon-1215-r9-o2-fullpanel`）
- **取证目标镜像**：iPadOS 18.7.10 `22H374` 原厂 dyld shared cache（`SpringBoard`、`SpringBoardFoundation`、`FrontBoardServices`、`BackBoardServices`、`QuartzCore`）及独立守护进程 `backboardd`
- **红线核验**：全程 **零设备 / 零 USB / 零 ADB / 零 fastboot / 零 OS 镜像接触**，`zizhan_outer_native=0` 默认行为 100% 未动。

---

## 一、一句话结论与架构决断

**结论：H1（iPadOS 18 Chamois / Extended Display 独立扩展外屏）与 H2（`dispext0` 端口属性 / overscan / `CAWindowServer` 克隆参数消除黑边）经 `22H374` 逐指令反汇编均被彻底证伪；强推交互式 `1080×2520` 满屏扩展外屏需跨 4 个私有框架/守护进程做高风险侵入改造且交互体验严重倒退（3 倍微缩桌面、无主屏图标网格、无锁屏密码盘、触控与软键盘仍绑死 `disp0`），判定诚实停放（Park），不造高风险补丁、不打转。**

1. **为什么 R8 `dispext0` 必出 `{0, 781, 1080, 958}`（上下 62% 黑边）**：
   - `QuartzCore` `CA::WindowServer::IOMFBDisplay::clone_update`（`0x18460d728..0x18460e060`）在镜像克隆模式下硬编码等比居中缩放 `scale = min(1080/2160, 2520/1916) = 0.5`，并在 `0x18460e034`（`IOMFBDisplay::allocate_buffer`）直接分配 **`1080×958`（`stride=4352`）** 的 `IOSurface`，向 `dispext0` 提交 `SWAP_SOURCE={0,0,1080,958}` → `SWAP_DEST={0,781,1080,958}`。
   - 在保持 `disp0`（`2160×1916`，画幅 `1.127:1`）零抢占的前提下，将近方屏源帧纯克隆到 `1080×2520`（画幅 `0.429:1`，21:9 细长外屏）在二维几何上必然三选一：上下留黑 62%（`1080×958`）、左右裁切 62%（`821×1916 -> 1080×2520`）或纵向拉伸 **2.63 倍**。
2. **为什么不强开 Chamois Extended Display（H1）**：
   - 除需跨进程 Hook `MobileGestalt`（`DeviceSupportsEnhancedMultitasking` bit 1，会连带改变内屏 `disp0` 多任务行为）、绕过强制硬件鼠标+硬件键盘门控（`requirePointer=YES` & `requireHardwareKeyboard=YES`）及补齐 EDID `hardwareIdentifier` 外，`SBDisplayScaleMapping`（`0x18ad3543c`）将外接屏固定按 27 寸桌面显示器（`3840×2160` `@2x` 起步）计算 `logicalScale = 2.0`，使 6.56 寸外屏变成 **`1080×2520 pt`（`2160×5040 px`）** 画布（字体与控件缩至正常手机 **33%**）；且 `SBExternalDisplayWindowSceneDelegate` **无主屏图标网格、无锁屏密码键盘**，`touch.c` 的 `Built-In` 触控数字化仪在 `backboardd` 中仍命中 `disp0` 而非 `dispext0`。
3. **最终外屏架构定案（H3 采纳方案）**：
   - **日常主力交互默认保持 `zizhan_outer_native=0`（`OUTER-04` + `OUTER-05` `1:1-full` + `DU-209` `zizhan-outer-fit18.h`）**：前台 App 窗口在 `disp0` 自动收敛为 `540×958 pt`（`1080×1916 px` `@2x` 真 Retina 9:16 竖屏），内核 1:1 无损点对点直拷至外屏 `y=220..2136`（线性清晰度为 `O-2` `1080×958` 克隆的 **2 倍**，像素量 **4 倍**），配合顶部状态栏（`y=136`）与底部五胶囊控制栏（`y=2212..2268`）覆盖 **~85% 有效屏高**（仅留圆角安全区），一键 `2:1` 瞬切全桌面，且触控、手势、软键盘、密码解锁 100% 原生零回归。
   - **保留 `zizhan_outer_native=2`（Carbon R8 `DU-812` O-2 `dispext0`）作为已验真 opt-in 原生第二屏通道**：用于承载 Apple 标准第二屏非交互场景（`UIScreen.screens[1]` / `AVKit` 外接视频投屏等通过 `SBNonInteractiveDisplayControllerPolicy` 触发 `disableMirroring` 后提交的 `{0, 0, 1080, 2520}` 零黑边全屏帧，内核 `zizhan_outer_native_blit_swap_bgra` 已原生 1:1 支持）。

---

## 二、三大假设逐项反汇编取证

### 假设 1：原生 Extended Display / Stage Manager（Chamois）独立外屏

#### 1.1 四道硬门槛与精确反汇编地址

1. **门槛 A — 启动期 `MobileGestalt` 与 FeatureFlag 门控（`SpringBoardFoundation` + `SpringBoard`）**：
   - `-[SpringBoard _completeStartupAfterMainSceneConnect:]`（`SpringBoard` `0x1d264fe24..0x1d264ff2c`）：
     - `0x1d264fe24`: 调用 `_SBFIsChamoisExternalDisplayControllerAvailable()`；
     - `0x1d264fe2c: cbz w0, 0x1d264ff2c`：返回 `0` 时直接跳过 `SBSystemShellExtendedDisplayControllerPolicyFactory` 创建，`SpringBoard._extendedDisplayControllerProvider`（ivar `0x1f60dec74`）终身为 `nil`，`SBDisplayManager` 仅注册非交互式 `SBNonInteractiveDisplayControllerPolicyFactory`。
   - `_SBFIsChamoisExternalDisplayControllerAvailable`（`SpringBoardFoundation` `0x18acda940` → `_ChamoisExternalDisplayControllerDefaultValueFunction` `0x18acda994`）：
     - 先调 `___SBSupportedChamoisFeatures_block_invoke`（`0x18acdb5dc..0x18acdb650`）：
       - `MGGetBoolAnswer(@"DeviceSupportsSingleDisplayEnhancedMultitasking")`（CFString `0x1e7375288`）为真仅置 bit 0（`0x1`，单屏台前调度）；
       - `MGGetBoolAnswer(@"DeviceSupportsEnhancedMultitasking")`（CFString `0x1e73752a8`，M 系芯片专属）为真才置全位 `-1`（含 bit 1 `0x2`）。
     - `0x18acda9b4: tbnz w8, #0x1` 专门测试 **bit 1（`0x2`）**，随后还要通过 `_os_feature_enabled_impl("SpringBoard", "ChamoisExternalDisplayController")` / `"ChamoisExtendedDisplayLivingOn"`。在 `iPad7,12` 机型身份下 `sFeaturesMask == 0`，启动期即被静态裁掉。

2. **门槛 B — 运行期强制「硬件鼠标/触控板 + 硬件键盘 + 台前调度开启」门控（`SpringBoard`）**：
   - `-[SBExternalDisplayRuntimeAvailabilitySettings setDefaultValues]`（`SpringBoard` `0x1d26af8a8..0x1d26af8f4`）：
     - `0x1d26af8dc`: `[self setRequirePointer:YES]`（掩码 bit `0x1`）；
     - `0x1d26af8e8`: `[self setRequireHardwareKeyboard:YES]`（掩码 bit `0x2`）。
   - `-[SBSystemShellExtendedDisplayControllerPolicy _areRuntimeAvailabilityRequirementsMet]`（`0x1d2aa3770..0x1d2aa394c`）与 `_currentRuntimeMask`（`0x1d2aa396c..0x1d2aa39f0`）：
     - `0x1d2aa39bc`: 查询 `[mousePointerManager isHardwarePointingDeviceAttached]`（bit `0x1`）；
     - `0x1d2aa39c8`: 查询 `[UIKeyboardImpl isHardwareKeyboardAttached]`（bit `0x2`）；
     - 要求 `(runtimeMask & extendedDisplayRequirements) == extendedDisplayRequirements`（即**必须同时连接外接鼠标指针设备与物理键盘**）。
   - `-[SBSystemShellExtendedDisplayControllerPolicy reevaluateMirroringEnablement]`（`0x1d2aa3c84..0x1d2aa3d24`）：
     - 一旦未同时连接物理键鼠或未开启 Chamois（`windowManagementStyle == 0`），立即执行 `[externalDisplayDefaults setMirroringEnabled:YES]`，令 `_wantsControlOfDisplay`（`0x1d2aa336c`）返回 `NO`，控制权退回 `BKDisplayCloneMirroringManager` 居中克隆 `{0, 781, 1080, 958}`。

3. **门槛 C — 外接显示器资格校验与 27 寸桌面显示器逻辑缩放（`SpringBoardFoundation` + `FrontBoardServices`）**：
   - `-[SBExternalDisplayDefaults displaySupportsExtendedDisplayMode:]`（`SpringBoardFoundation` `0x18ace0f10..0x18ace1034`）依次检查：
     - `[rootIdentity isExternal] != 0` 且 `[rootIdentity isAirPlayDisplay] != 0`（注：`-[FBSDisplayIdentity isAirPlayDisplay]` 位于 `FrontBoardServices` `0x19c095d7c`，实际判断 `self->_type == 1` 即 `@"TVOut"`，有线 `dispext0` 满足）；
     - `[rootIdentity connectionType] == 1`（Wired）；
     - `0x18ace0fb4`: `[displayConfiguration hardwareIdentifier] != nil`（当前 `MiniIOMobileFramebufferSecondary` 未合成 EDID UUID，默认返回 `nil`）；
     - `0x18ace0fe4..0x18ace1000`: `[[SBDisplayScaleMapping withDisplay:useNativeSize:] supportedScales] != 0`。
   - `+[SBDisplayScaleMapping withDisplay:useNativeSize:]`（`SpringBoardFoundation` `0x18ad3543c..0x18ad35ea8`）：
     - `0x18ad357a8`: 将物理分辨率归一化为横屏长短边 `d8 = min(w, h) = 1080.0`、`d9 = max(w, h) = 2520.0`；
     - 按 `@2x` 桌面显示器三档参考画布（Standard `3840×2160` / More Space `5120×2880` / Most Space `6016×3384`）反推 `logicalScale = max(refW / 2520.0, refH / 1080.0)`，Standard 档得出 **`logicalScale = 2.0`**（`_SBValidateLogicalScale` `0x18ad36570` 校验不超过 `6144×3456` 逻辑像素上限）。

4. **门槛 D — 即使强行 Hook 全部三道门槛后的致命产品/交互崩坏**：
   - **UI 物理尺寸微缩至 33%**：`logicalScale = 2.0`（`pointScale = 2.0`）令 6.56 寸（宽仅 `58.7 mm`）外屏呈现 **`1080×2520 pt`（`2160×5040 px`）** 桌面显示器画布（普通手机竖屏宽度为 `360..393 pt`），所有文字与触控热区缩小至 1/3，无法手指点按。
   - **无主屏图标网格、无锁屏密码盘**：`-[SBExternalDisplayWindowSceneDelegate scene:willConnectToSession:options:]`（`SpringBoard` `0x1d26df374`）仅装配壁纸、Floating Dock、鼠标指针管理、Stage Manager 与 `SBExternalDisplayCoverSheetController`（`0x1d2a4fe24`，合盖锁屏时仅盖一层毛玻璃遮罩等待 `_wakeScreenForMouseButtonDown:` `0x1d2a511ac`，**没有密码输入键盘，也没有 `SBIconController` 桌面图标网格**）。
   - **触控路由错位与内屏污染**：`userland/touch.c`（`make_service` 第 235–251 行、`send_touch` 第 318–329 行）注册的是单一 `Built-In = true`、`DisplayIntegrated = true` 虚拟数字化仪，`backboardd` `BKDirectTouchState` 将其绑定到 `_mainDisplayUUID`（`disp0`），外屏点击会打在休眠/静音的内屏 `disp0` 坐标上；且全局伪造 `DeviceSupportsEnhancedMultitasking=true` 会直接改变内屏 `disp0` 的多任务行为。

- **假设 1 判定**：**死路（证伪）**。无法通过轻量配置开启，且强改私有框架后的形态完全不适合折叠屏手机副屏。

---

### 假设 2：`dispext0` 端口 / 画幅 / Overscan / Clone 属性引导 `WindowServer` 满屏渲染

#### 2.1 `{0, 781, 1080, 958}` 的逐指令生成算数

反汇编 `QuartzCore` `CA::WindowServer::IOMFBDisplay::clone_update(Server*, Display*, Render::Update*, unsigned int&, bool&)`（`0x18460d728..0x18460e150`）：

1. **源与目标尺寸装载**：
   - 从主屏 `disp0`（`x21`）装载 `src_w = 2160`、`src_h = 1916`（`[x21 + 0xd0]`），从副屏 `dispext0`（`x19`）当前 Timing 模式装载 `dst_w = 1080`、`dst_h = 2520`。
2. **硬编码等比内接缩放（Aspect-Fit `min`）**：
   - `0x18460dbb8`: 检查 `clone_flags & 0x2`（即 `"disableScaling"`）；未置位时进入 `0x18460dbc0..0x18460dbdc`：
     - 计算 `sx = 1080.0 / 2160.0 = 0.5`、`sy = 2520.0 / 1916.0 = 1.31524`；
     - `fcmp` + `fcsel` 无条件取较小值 **`scale = min(sx, sy) = 0.5`**。
   - `0x18460dc4c..0x18460dc78`: 计算居中矩形：
     - `vw = floor(0.5 * 2160 + 0.5) = 1080`
     - `vh = floor(0.5 * 1916 + 0.5) = 958`
     - `vx = (1080 - 1080) >> 1 = 0`
     - `vy = (2520 - 958) >> 1 = 781`
     - 生成 **`SWAP_DEST(0) = {0, 781, 1080, 958}`**。
   - `0x18460e034`: 调用 `IOMFBDisplay::allocate_buffer` 按缩放后目标视口尺寸直接分配 **`1080×958`（64B 对齐 `stride=4352`）** 的 `IOSurface`，与 R8 实机 `klog` 中的 `1080x958 stride=4352 src=0,0 1080x958 dst=0,781 1080x958` 逐字节吻合。

#### 2.2 穷举 `CAWindowServerDisplay` 与 `BKDisplayCloneMirroringManager` 全部参数

1. **`-[CAWindowServerDisplay addClone:options:]`（`QuartzCore` `0x1845c5b74..0x1845c5e50`）全量 6 个键**：
   - `"disableScaling"`（`0x1e6951ab8`，置位 `0x2`）：跳转 `0x18460dc28` 强制 `scale = 1.0`，输出左上角未缩放 `{0, 0, 2160, 1916}` 经 `1080×2520` 裁剪后的 `1080×1916`——**直接截断丢失内屏右半边 `x=1080..2159` 全部内容，且底部 `y=1916..2519` 仍留 `604 px` 黑边**；
   - `"disableRotation"`（`0x1e6951ad8`，置位 `0x4`）；
   - `"disableOverscan"`（`0x1e6951af8`，置位 `0x8`）；
   - `"disableYUV"`（`0x1e6951b18`，置位 `0x10`）；
   - `"replayContexts"`（`0x1e6951b38`，置位 `0x20`，Stevenote / Keynote 指定 `CAContext` 投屏）；
   - `"noReplayScaling"`（`0x1e6951b58`，置位 `0x40`）。
   - **结论**：`CAWindowServer` 克隆子系统**不存在任何** `aspectFill`、`centerCrop`、`customDestRect` 或 `canvasSize` 覆盖键。

2. **`backboardd` `BKDisplayCloneMirroringManager`（`0x10006cb40..0x10006d6cc`）与 `BackBoardServices`**：
   - `_NSStringFromBKSDisplayServicesCloneMirroringMode`（`BackBoardServices` `0x18a1da420`，字符串表 `0x1e720c4c0`）仅定义 4 种模式：`0 = 'default'`、`1 = 'forceMirroring'`、`2 = 'disableMirroring'`、`3 = 'replay'`。
   - `-[BKDisplayCloneMirroringManager _lock_evaluateConnectedDisplay:because:]`（`backboardd` `0x10006d1dc..0x10006d56c`）：物理外屏（`virtualDisplayMode == nil`）仅当客户端显式请求 `mode == 2 ('disableMirroring')`（`shouldDisable == 1`，`0x10006d3c8`）时调用 `[sourceDisplay removeClone:dest]`（`0x10006cffc`）退出克隆；否则一律走 `_lock_setupCloningToDestination:fromVirtualMode:hideByDefault:`（`0x10006d40c`）。
   - `-[BKDisplayCloneMirroringManager _lock_cloneMirroringOptionsSteveNote:contextIDs:]`（`0x10006d598..0x10006d6cc`）仅从 `BKSDefaults.localDefaults` 读取 `disableCAOverscan`、`disableCAScaling`、`disableCAYUV` 与 `_lock_cloneRotationDisabled`。

3. **`overscan` 与 `CAWindowServerDisplay.scale` / `__BKSGetExternalDisplayScale`**：
   - `overscan`（`[x19 + 0x3c]`，`0x18460dc0c`）仅向内缩小补偿电视边框（乘数 `<= 1.0`），不会纵向放大；
   - `CA::WindowServer::Server::set_scale`（`QuartzCore` `0x1845df478`，写入 `[Display + 0x80/+0x88]` 并调用 `Display::update_geometry` `0x18451ccb4`）以及 `__BKSGetExternalDisplayScale`（`BackBoardServices` `0x18a1aab2c`）**仅在 `removeClone:` 后的独立非克隆 `CAContext` 渲染路径生效**，`IOMFBDisplay::clone_update` 完全不读取 `[Display + 0x80]`。

- **假设 2 判定**：**死路（证伪）**。不存在任何端口属性或 `WindowServer` 参数可将 `2160×1916` 克隆为无黑边、无裁切、无 2.63 倍拉伸畸变的 `1080×2520`。

---

### 假设 3：合盖零崩溃全屏/高屏占比呈现工程路径对比与取舍

结合上述反汇编与代码库现有实现（`ZizhanOuterProbe.h`、`ZizhanOuterNativePlan.h`、`ZizhanOuterTouchPlan.h`、`ui_compat18.c` 第 5721–5774 行 `zizhan_app_win_layout`、`zizhan-outer-fit18.h`、`touch.c`），四条候选工程路径对比如下：

| 维度 | 路径 3A：现网默认 `zizhan_outer_native=0`（`OUTER-05` `1:1-full` + `DU-209` 窄窗适配 + `2:1` 瞬切） | 路径 3B：R8 `zizhan_outer_native=2`（`O-2` `dispext0` GPU 居中克隆 + 标准 `TVOut` 副屏） | 路径 3C：`UIScreen.screens[1]` 自建满屏 `UIWindow`（`SBNonInteractiveDisplayControllerPolicy`） | 路径 3D：单屏 `disp0` 动态切 `1080×2520`（`O-1` / `O-3`） |
| --- | --- | --- | --- | --- |
| **主画面像素与清晰度** | **`1080×1916 px`（`540×958 pt @2x` 真 Retina 1:1 点对点，零缩放模糊）** | 克隆态 `1080×958 px`（`@1x` 半分辨率）；独立视频副屏态 `1080×2520 px` | `1080×2520 px`（`{0,0,1080,2520}`，`full_panel_dest_seen=true`） | `1080×2520 px`（`O-1` 主画布卡在 `2160×1916`；`O-3` 需杀 `backboardd`） |
| **有效屏占比 / 黑边** | **~85% 屏高有效利用**（`y=220..2136` 76% 画面 + `y=136` 状态栏 + `y=2212` 五胶囊栏，仅留圆角安全区） | 克隆态仅 **38%**（上下 62% 纯黑边）；独立副屏视频态 **100%** | 100%（无黑边），但**无法承载主屏交互 App** | 100%，但 iPad 四列桌面小组件横向重叠（`R7 §1.1`） |
| **第三方 App 竖屏布局** | **原生 9:16 手机竖屏布局**（`DU-209` 自动收敛全屏窗口至 `{270,0,540,958}` pt，且支持 `2:1` 一键看全宽桌面） | `1080×958 pt` 平板近方屏缩印，字小且上下留空 | 仅限主动适配 `UIScreen.screens[1]` 的外接投屏/只读视图 | iPad `UIUserInterfaceIdiomPad` 下强压 `540 pt` 宽引发主屏重叠 |
| **触控、手势与软键盘** | **100% 原生可用**（`touch.c` 直通 `disp0` + 边缘手势 + 软键盘 + 密码盘 + 物理五胶囊） | 克隆视口内线性映射可用，无底部五胶囊栏与 `1:1` 放大档 | **交互死路**：`SBNonInteractiveDisplayControllerPolicy`（`0x1d2bd8050`）定位为非交互屏，`touch.c` 与软键盘均留在 `disp0` | `O-3` 每次开合盖杀 `backboardd` 黑屏 2–4s、断渲染上下文并重锁屏 |
| **`disp0` 零抢占 & `0` kill** | **满足（`0` hotplug、`0` kill）** | **满足（`0` `disp0` 改模、`0` kill）** | 满足（`0` kill，但无法交互通用 App） | **不满足**（`O-1` 实机失效，`O-3` 违反零 kill 红线） |
| **私有框架侵入风险** | **极低**（仅公开 `UIWindow.frame` 布局收敛，已在主线长期实机验真） | **零用户态侵入**（纯内核 `IOMobileFramebuffer` 副屏协议） | 若只做只读看板为低风险；若强迁交互 App/主屏则为高危死路 | 已在 Phase 57 / R7 实机停放 |

#### 3.1 为什么 `UIScreen.screens[1]` 只能做非交互投屏/看板而不能替代交互主屏

反汇编 `SpringBoard` `-[SBNonInteractiveDisplayControllerPolicy assertionPreferencesForDisplay:displayConfiguration:]`（`0x1d2bd8050..0x1d2bd8130`）：
- 当应用在 `UIScreen.screens[1]` 上创建场景且 `[clientSettings disablesMirroring] == YES`（`0x1d2bd80d0`）时，该策略调用 `[prefs setWantsControlOfDisplay:YES]`（`0x1d2bd8100`），通知 `backboardd` 将克隆模式设为 `BKSDisplayServicesCloneMirroringMode = 2 ('disableMirroring')`，从而触发 `[mainDisplay removeClone:externalDisplay]`（`backboardd` `0x10006cffc`），令 `CAWindowServer` 向 `dispext0` 输出满屏 **`{0, 0, 1080, 2520}`**。
- 但该策略赋予的场景角色固定为 **`UIWindowSceneSessionRoleExternalDisplayNonInteractive`**（Apple 专为 HDMI/AirPlay 电视投屏设计的非交互演示角色）：既不接管主屏 `SBIconController`、锁屏密码键盘、控制中心或系统输入法（`UITextEffectsWindow` 固定渲染在 `mainScreen`），同时 `touch.c` 的 `Built-In` / `DisplayIntegrated` 触控服务在 `backboardd` 中始终对 `disp0` 做命中测试。

---

## 三、最终采纳方案与 Phase 71 落地联动

1. **最终外屏架构定案（已于 Phase 71 采纳并入账）**：
   - **`zizhan_outer_native=0`（`OUTER-04` + `OUTER-05` `1:1-full` + `DU-209`）作为日常外屏唯一默认主力**：在零 `backboardd` kill、零 `disp0` 模式篡改的前提下，提供 `1080×1916` 真 `@2x` Retina 点对点清晰度、前台 App 自动 `540×958 pt` 窄屏原生排版、顶底状态/五胶囊栏 **~85% 有效满屏观感**、完整触控/软键盘/锁屏与 `2:1` 全桌面瞬切。
   - **`zizhan_outer_native=2`（Carbon R8 `DU-812` O-2 `dispext0`）保留为已验真 opt-in 原生第二屏（`DEVICE_VERIFIED`）**：支持 `UIScreen.screens[1]` + `disableMirroring` 的视频/投屏类 App 自动获得 `{0, 0, 1080, 2520}` 无黑边全屏，普通克隆态由 `zizhan_outer_native_blit_swap_bgra` 居中呈现 `{0, 781, 1080, 958}`；交互式满屏 `dispext0` 扩展桌面凭本报告 `22H374` 反汇编证据诚实停放。
2. **Phase 71 已落地轻量收口（对应微调选型 A）**：
   - 在 `drivers/ArmDTPlatform/ZizhanOuterNativePlan.h` 与 `drivers/ArmDTPlatform/ZizhanOuterProbe.h` 中仅针对 `zizhan_outer_native==2` 无条件抑制旧版 `cover_desktop_worker` `1:1-full` 抢跑绘制，并用 `fb_draw_lock` 串行化 `native_outer_present_swap` 与清黑路径，根治多折黑边旧 `1:1-full` 残影与合盖首帧旧视口闪烁（`zizhan_outer_native=0` 默认主路径零改动）。

---

## 四、主机验证与隐私核验记录

1. **隔离取证与主机门禁**：
   - 隔离分支取证全程零设备/USB/OS 接触；
   - `python3 tools/zizhan/mac/check-display-host.py`：**PASS**；
   - `python3 tools/zizhan/tests/xnu-patch-format.py`：**PASS**。
2. **隐私扫描**：
   - 全文无个人主目录路径、无局域网 IP、无设备序列号、无 SSID/BSSID、无密钥/凭证。
