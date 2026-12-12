# 2026-12-02 日用修补包 A（Item 48）：F-01 / F-03a / F-03b / F-06

分支 `wip/2026-12-02-fix-gpu-pool-safari-audio`，基于 `main` `c52aa60`。第一阶段 `9fa837c`（GPU 窗口扩容、BO 池 1024 MiB、Jetsam 规则）已在本机完成。本记录是第二阶段：核验并补全第一阶段，修复 Safari 视频无声（F-03b）和听筒首次无声（F-06）。证据来自 12-02 晚间 12 分钟在场体验 `next-defaulton-attended-1202` 的完整 klog（2.2 MB，存在仓库外，不入库）。下文引用 klog 的时间戳，不引用行号：不同工具处理 CRLF 的方式不同，行号会差约 200 行。

**状态边界**：本次改动均为 `HOST_VERIFIED`。用户态（`libpong-ui18`、`ZizhanAudio.driver`、兼容套件、init 注入表）需要随下一次 OS 窗口刷新上机，F-03b / F-06 的听感要等用户在场验收（`PENDING_ATTENDED`）。没有编译 XNU，也没有运行设备轮次。

## F-01 / F-03a：核验 `9fa837c`

| 项目 | 结论 |
| --- | --- |
| 窗口表 `ZizhanGpuWindows.h` | 16 个窗口互不重叠，覆盖 `[512 MiB, 4 GiB)`：backboardd 768 MiB（实测峰值 367 MiB 的 2.09 倍）、WebKit GPU 进程 512 MiB（原来 256 MiB 用到 254 MiB）、SBRendererService 384 MiB（原来 128 MiB 用到 126 MiB），普通客户端最后才占用大窗口；准入上限仍为 16 个 |
| BO 池 | `pong_gpu_pool_mib=1024`，申请失败时每次降 128 MiB，降到 512 MiB 后再对半减；命令行增加 1 字节，`boot-packaging-guards.py` 通过 |
| Jetsam | SBRendererService / WebKit.GPU / GPUExtension / MediaRemoteUI 只调高上限；LaunchAngel 作为 daemon 加载时，镜像出自己的 Angel 策略（解决 MediaRemoteUI、InputUI 在 6 MB 被杀，klog 22:47:19、22:47:59、22:48:46）。`zizhan-jetsam-render.py` 5 项通过 |
| **缺口（已补）** | `9fa837c` 新增的 `zizhan-gpu-windows.py` 和 `zizhan-jetsam-render.py` **没有接入任何 CI 入口**。现已接入 `check-daily-use-host.py`（三项），`zizhan-gpu-windows.py` 同时接入 `check-display-host.py`（`drivers/PongAdreno/**` 变动只会触发 Display 工作流） |
| **缺口（已补）** | `9fa837c` 改了 `PongAdrenoCp.cpp` 等文件，但 `porting.toml` 没有更新；以 `c52aa60` 为基准跑记录检查会失败（`update gpu findings or evidence`）。分支首次推送时 CI 没有基准，所以没拦住，开 PR 时会失败。本提交已在 gpu / packaging / diagnostics / location-sensors 等区域补上证据 |
| IOSurface 纹理缓存回收（参考 uke `docs/SAFARI-VIDEO.md`） | 本仓库前端已经是 uke 修复后的形态：`surfaceBuffer()` 用 `strongToWeakObjectsMapTable`，只复用仍被纹理或在途命令持有的导入，最多 256 项；导入用 `nmb_buffer_new_no_copy_releasing` 持有表面，runtime 在命令完成（fence 退休）后才回调 `releaseSurface`。纹理只 `CFRetain` 表面，不增加 IOSurface use count，所以 CVPixelBufferPool 能正常回收。uke 遇到的“强缓存”和“映射长期占用 use count”这两个问题在这里都不存在，本次不改代码。长时间播放时显存增长的根因是 WebKit GPU 进程只有 256 MiB 窗口，已由 `9fa837c` 处理 |
| `setRenderPipelineState: Invalid(Draw(AttachmentFormat(Color(2))))`（22:49:11.997） | 它前面 22:49:11.374 到 11.964 连续出现 `texture refused: OutOfMemory(Device)`：第 2 个颜色附件的纹理分配失败，渲染通道的附件格式就和管线不一致。这是 OOM 的下游症状。前端已经把它转成该命令缓冲的 `MTLCommandBufferStatusError`（`refuse:` 加 `failedLocally`），不会 abort。窗口扩容后 OOM 消失，这条也随之消失，不需要另加防御 |

## F-03b：Safari 播 B 站没有声音

**现象**（22:47:53–22:49:18）：VPU 硬解正常，audiomxd 在本设备上执行了 7 次 `volume set`，说明媒体音量路由已经到达本设备；但整个时段 `ZIZHAN_AUDIO_SERVICE: start accepted` 和 `StartIO` 一次都没有出现。

**排查**

1. 本轮能起 IO 的会话：session 5（22:47:19，InputUI 重生时的系统音）、session 6（22:52:02，兼容套件 AudioQueue，mode Default）、session 7（22:53:30，合盖锁屏音），以及以往的测试 App。它们的 AVAudioSession 路由共享策略都是 **Default**。
2. WebKit 源码（`WebCore/platform/audio/cocoa/MediaSessionManagerCocoa.mm` 的 `updateSessionState`，`ios/AudioSessionIOS.mm` 的 `setCategory`）确认：iOS 上有声视频会设为 `AVAudioSessionCategoryPlayback` 加 `routeSharingPolicy = LongFormAudio`；视频播放还会把 IO buffer 设为 4096 帧（低功耗档）。这个会话属于 WebKit GPU 进程。
3. 长时（long-form）会话不走 App 自己的路由，而是走 MediaExperience 统一仲裁的系统长时路由（端点 / routing-session 机制）。本移植：
   - 为了避免 audiomxd 卡在 DiscoveryMode，关闭了 AirPlay 端点提供方（`init.c prepare_audio_policy`）；
   - 唯一的扬声器是 ASPL 设备，传输类型为 Thunderbolt，没有 Apple 内建端口描述（`ZizhanAudioPlugIn.c`；UniXNU 设备目录 dby-w09 记录也确认插件拿不到内建端口描述）。

   所以长时会话拿不到可启动的路由，IO 永远不会启动。音量仍然落到本设备，是因为系统音量路由不受会话策略影响。
4. 排除项：
   - klog 里 WebKit GPU 进程（pid 398 和重启后的 599）的 `failed lookup: com.apple.coremedia.admin`：只读挂载原版 22H374 OS 和 SystemOS cryptex 镜像后核对，没有任何 job、plist 或二进制提供这个名字，原机同样查找失败，属于无害探测。
   - 远程音频渲染服务 `samplebufferaudiorenderer` 由 `mediaplaybackd` 提供，已打包且按需启动。
   - HAL 属性：GPU 进程的会话只在策略上与能工作的会话不同。

**修复**（`userland/zizhan-audio-session18.h` 纯逻辑 + `ui_compat18.c` 钩子）

- `init` 的 `kern.exec_inject` 名单加入 `com.apple.WebKit.GPU`（203 / 512 字节）。`libpong-ui18` 在这个进程里**只**安装 AVAudioSession 路由共享策略钩子，不 dup2、不 sysctl、不装其他 App 策略。AVFAudio 是软链接加载的，所以用 `_dyld_register_func_for_add_image` 等它加载后再装。
- `setCategory:mode:routeSharingPolicy:options:error:` 把 LongFormAudio / LongFormVideo 降为 Default，Default 和 Independent 原样透传；getter `routeSharingPolicy` 对同一个会话仍返回请求值。否则 WebKit 每次更新都会认为 `needSessionUpdate` 为真，反复重配正在播放的会话。
- 同一钩子也装在 App 进程里，覆盖 App 自己请求 long-form 的情况。
- 回退：启动参数 `zizhan_longform_route=1` 恢复原生策略。
- 诊断：每次决策都打一行 `ZIZHAN_AUDIO_SESSION: <进程> category=… mode=… route_policy=1->0 ok=1`。HAL 新增 `client add/remove id= pid= bundle=`、`set refused …`（每种拒绝只记一次），`StartIO` 行带 client 和 users。下次在场如果仍然无声，可以直接看出会话有没有挂到本设备、在哪一步被拒绝。

## F-06：冷启后第一次点“顶部听筒试音”没有声音

**现象**：22:52:00 第一次点听筒，只有两行 `ZIZHAN_RECEIVER_MODE: earpiece-top-0x40 (1)`（分别来自 setMode 和 overrideOutputAudioPort 钩子），没有 StartIO。22:52:02 点双扬，`session=6` 的 `StartIO result=0`。22:52:05 在 session 6 运行中再点听筒，才听到声音。

**根因**

1. 兼容套件的顺序是：PlayAndRecord，`setMode:VoiceChat`，Override None，然后直接 `AudioQueueStart`，也就是在**未激活**的会话上隐式激活。VoiceChat 要求 MediaExperience 建立语音路由（内建 receiver 加内建麦克风语音处理），这个 ASPL 设备描述不出这种路由，激活失败，IO 不启动。所有错误都传了 `error:nil` 并被忽略，App 无从得知。
2. 第三次点能出声，是因为 session 6 已在运行，新队列直接混进了正在运行的 IO。
3. 本机“听筒”根本不是 CoreAudio 路由，而是内核在 StartIO 布防功放时读取的 `ZIZHAN_CAM_CMD_AUDIO_RECEIVER`（只开 0x40，-12 dB）。

**修复**

- `setMode:` 和 `setCategory:mode:options:` / `…routeSharingPolicy…` 收到 VoiceChat 时：先向内核发 RECEIVER（保证 StartIO 前已经布防），再把 **Default** 交给 AVAudioSession（就是第二次点能启动 IO 的那种会话），getter `mode` 对该会话返回 AVFAudio 自己的 `AVAudioSessionModeVoiceChat` 常量。Override Speaker 仍然优先；切回 Default 恢复双扬。
- AVFAudio 的便捷 setter 会转调完整 setter。用线程局部深度计数保证只有最外层调用做决策；嵌套调用只把 VoiceChat 映射为 Default，不动内核路由。`setCategory:error:` 和 `setCategory:withOptions:error:` 以透传方式挂上深度标记。
- 回退：`zizhan_voicechat_native=1` 让 VoiceChat 原样透传（内核仍按 VoiceChat 布防听筒）。
- 12-03 Gate A 更新：上面两种回退现在都不会安装对应的钩子；听筒只在本进程进入或离开 VoiceChat 时才写，setter 失败时撤回。见 [12-03 Gate A 修复](2026-12-03-gate-a-fixes.md)。
- 兼容套件：顺序改为类别、模式、端口、显式 `setActive:YES`，然后启动队列。启动失败时释放队列，重新激活后重试一次。`ZIZHAN_COMPATSUITE: ACTION …[category= mode=(…) port= active=(code) aq_start= retried=]` 写出每一步的实际结果。

**已知限制**：功放的 receiver / stereo 只在 StartIO 布防时读取一次（`ZizhanCs35l41.c daemon_amp_arm`）。会话进行中切换模式，要等下一次 StartIO 才生效（22:52:05 那次实际仍是双扬布防）。改成运行中重布防需要修改内核并做功放时序验证，本次不做。

## 验证（主机）

| 检查 | 位置 | 结果 |
| --- | --- | --- |
| `zizhan-audio-session18.py`（静态接线 + `zizhan-audio-session18.c` ASan/UBSan：WebKit 6 次更新只重配 1 次、冷启第一次点听筒、调用中重设类别、各回退参数） | Mac clang，临时目录 | PASS |
| `libpong-ui18`（`ui_compat18.c` 等 4 个文件，iOS 18 SDK，`-Wall -Wextra -Werror`） | Mac | 编译通过 |
| `zizhan-audio-plugin.py`（含 iOS 18 HAL bundle 编译与唤醒同步 ASan） | Mac | PASS |
| `ZizhanCompatSuite.m`（`-fobjc-arc -Wall -Werror -fsyntax-only`） | Mac | 通过 |
| `zizhan-gpu-windows.py`（ASan/UBSan）、`tz-wake-sync.py`（含新注入名单的 init 编译）、`photos-proc-match.py` | Mac | PASS |
| `boot-packaging-guards.py`、`jetsam-stage-policy.py`、`zizhan-jetsam-render.py`、`userland-policy-audit.py`、`service-policy.py`、`bringup-policy.py` | 本机 Python | PASS |
| GitHub Actions 四项（Porting record / Daily-use / Display / Wi-Fi） | 云端 | 见提交后记录 |

## 待用户在场验收（加入 HUMAN_CHECKLIST）

1. 刷入包含本次用户态的 OS 窗口后，Safari 打开 B 站视频，确认有声音，音量键有效；klog 中应出现 `ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU … route_policy=1->0 ok=1` 和 `client add … bundle=com.apple.WebKit.GPU`（或 mediaplaybackd），随后是 `StartIO result=0`。
2. 冷启兼容套件后**第一次**就点“顶部听筒试音”：应从听筒出声，ACTION 行显示 `active=1(0) aq_start=0 retried=0`、`mode=1(AVAudioSessionModeVoiceChat)`；再点双扬，应恢复立体声。
3. 如果仍然无声：用 `zizhan_longform_route=1` 或 `zizhan_voicechat_native=1` 做 A/B 对照，并保留 HAL 的 `set refused` 和 `client add` 行。
