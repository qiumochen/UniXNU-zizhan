# 2026-12-02 晚间：日用修补包 B（Item 49）——相机 F-05、外屏 F-07、Wi-Fi F-02

分支 `wip/2026-12-02-fix-cam-outer-wifi`，基于 `main` `c52aa60`；第一阶段 `d2b2b62`（软 ISP 校色与合成色卡单测）之后由接力会话于 2026-12-03 00:33（UTC+8）完成。全部为主机侧修改与主机回归，**没有编译内核、没有上机**；三项都需要下一次在场轮次确认，状态均为 `HOST_VERIFIED`。

证据来源：2026-12-02 22:47–22:55 的 12 分钟在场实测 klog（约 2.2 MB，仅本机留存，不入库）。下文行号均为该 klog 的实际行号。

## F-05 相机偏绿、发糊，主摄 IMX766 回退 OV13B10

### `d2b2b62` 复核

- **Bayer 相位**：`zizhan_cam_bayer_phase()` 按窗口原点 `(x, y)` 奇偶切换 CFA（列移一位 `^1`，行移一位 `^2`），对枚举 `GRBG=0/RGGB=1/BGGR=2/GBRG=3` 逐项核对无误；90°/270° 转置、镜像与奇数裁剪偏移下，每个输出像素都在原生坐标取 2×2 窗口后再旋转，R/B 不会被当成 G。色卡单测覆盖 4 种 CFA × 4 个角度 × 镜像 × 1x/15x 增益 × 3 个传感器尺寸，共 192 例。
- **偏绿根因**：旧代码把随增益放大的降噪 coring 量加到每个通道的黑电平上，再做白平衡；室内高增益时 R/B 原始信号本来就弱，被扣掉的比例远大于 G，整帧发绿。现在顺序是黑电平 → 白平衡 → 在亮度上按同一比例 coring，色度比不变。白平衡增益范围从 0.55x–1.8x 放宽到 0.5x–4x（暖光下蓝通道需要约 3x）；暗场统计不足时用各传感器的先验增益，不再退回 1.0x/1.0x（原始 Bayer 数据本身就偏绿）。
- **发糊根因**：旧渲染把每个输出像素吸附到偶数 2×2 块，再对 4 块做盒式平均（相当于 4×4），OV13B10 的 768 列裁剪放大到 960 列时，每行只有约 192 个独立样本。现在只在缩小（每个输出像素对应 ≥2 个源像素）时保留 4×4 抗混叠；接近 1:1 时直接在源像素取窗口，仅在增益 ≥8x 时做 3×3 轻降噪。时域降噪的半混合带从 `2×th+8` 收窄到 `th+8`，减少手持拖影。
- **剩余的物理原因**：主摄失败时实际画面来自定焦超广角 OV13B10 的 1364×768 合并模式（klog 10276、12015 行 `req_pos=1 hw_pos=4`），分辨率和对焦本来就不如主摄；只有主摄出流才能根本改善。
- **CI**：`zizhan-cam-color.py` 原先没有任何回归脚本调用。现已加入 `check-daily-use-host.py`（Daily-use host regressions 工作流运行），并补充对内核 IMX766 诊断与回退路径的源码断言。

### `rx_irq=0x400077` 逐位拆解

klog 10273、12012 行：`ZIZHAN_CAM_STREAM: IMX766 CSIPHY0 rx_irq=0x400077 buf_done=0x0 -> fallback to OV13B10`。按 Qualcomm `cam_ife_csid_lite680.h` 的 RX IRQ 表：

| 位 | 值 | 含义 |
| --- | --- | --- |
| 0–2 | 1 | DL0–DL2 EOT：三个 C-PHY trio 都收到了包尾 |
| 3 | 0 | DL3 EOT：C-PHY 只有三个 trio，正常 |
| 4–6 | 1 | DL0–DL2 SOT：三个 trio 都收到了包头 |
| 7 | 0 | DL3 SOT：同上 |
| 11–20 | 0 | C-PHY 包头 CRC、ECC、CRC、各通道 FIFO 溢出：全部为 0 |
| 22 | 1 | `ERROR_UNMAPPED_VC_DT`：收到合法长包，但其 (VC, DT) 不匹配任何已启用通道 |

因此物理层、C-PHY 时钟恢复和包解码都已正常；问题在包路由之后。当前模式表 `kZizhanImx766Mode2048x1536`（模组的 mode[3]）开启了三曝光 DOL 交织：`0x3901..0x390b` 配置了 VC0/VC1/VC2 三路 RAW10 以及嵌入数据（DT 0x12）、PDAF（DT 0x30）。这些辅助流本来就会触发 bit 22，所以 **bit 22 本身不能证明 VC0 主帧没有到达**；`buf_done=0` 的原因可能在 VC/DT 路由、行宽、RDI0 溢出或 VFE-lite 写入中的任何一层。旧日志只打印 `0x9c` 和 `0x8c` 两个寄存器，无法区分。代码审查没有发现能确定的配置错误（RDI0 的 DT/VC 位置、C-PHY 选择位、3 trio 通道分配都与 Qualcomm 头文件一致），所以这次补的是能指出具体层级的诊断，并加一次有界重试。

### 修改

- `ZizhanCamIsp.h`：新增 `zizhan_csid_lite_arm_diag()`，每次尝试启动 RDI0 后执行：把 `CSI2_RX_CAPTURE_CTRL`（`0x208`）设为捕获 (VC, RAW10) 的第一个长包和 C-PHY 包头，打开 RDI0 路径状态位（只轮询，CSID 中断未接入），并清除旧 RX 状态。`zizhan_csid_lite_snapshot()` 读取 `0x9c/0x210/0x214/0x220/0x22c/0x240/0x248/0x7c/0x8c/0xec/0x520/0x524`（偏移来自上述 Qualcomm 头文件）。`zizhan_csid_classify()` 按数据通路顺序给出失败层级：`no-link`、`phy-error`、`vc-remap`、`no-image-dt`、`line-width`、`rdi-overflow`、`frame-geometry`、`write-master`。
- `ZizhanCamStream.h`：C-PHY 扫描的每个候选失败后打印一行 `IMX766 DIAG try=… class=…`（含未映射包的 VC/DT/WC、捕获到的 VC0 RAW10 行头、包数、CRC、RDI0 状态和字节计数）。只有当硬件证明 VC0 上没有图像行、RDI0 没有输入、而未映射包恰好是完整的 RAW10 图像行（WC=2560）在另一个 VC 上时，才把 RDI0 改到那个 VC 再等 160 ms（每个候选最多一次）；PDAF、嵌入数据不会触发。之后每帧的恢复路径沿用实际出帧的 VC。其余情况维持原有的 `-> fallback to OV13B10`。
- `cam-isp.c`：按 `0x400077` 实测值及 7 种失败形态做确定性单测。

下次在场轮次只要看 `IMX766 DIAG` 的 `class`：`line-width` 说明 DOL 行带附加信息，需要换单曝光 mode[10]；`write-master` 说明 RDI0 已收到整帧，问题在 VFE-lite 写入；`rdi-overflow` 说明 CSID-lite 带宽不够，应按 [11-29 调研](../research/2026-11-29-cam-ife0-and-camera-app.md) 迁到全功能 `CSID_0 + IFE_0`。

## F-07 外屏底栏与桌面 Dock/小组件

证据：klog 13914 行 `ZIZHAN_OUTER_DESKTOP: ACTIVE viewport=1080x1916@y220 mode=1:1-full pill=1`，13930 行 `scale_q8=144`；同期锁屏视图日志 `CSProminentDisplayView frame=0.0/0.0/1080.0/958.0`。

### 根因

- iOS 逻辑屏是 1080×958 pt（2160×1916 px），SpringBoard 按这个宽度排布主屏图标、Dock 和小组件。1:1 满高模式按设计只把内屏第 540–1619 列（中间 540 pt）原样拷到外屏 1080×1916 视口。第三方 App 合盖时由 `ui_compat18.c` 的 app-fit 把窗口收进这 540 pt，所以 App 完整；**SpringBoard 主屏没有收窄**，所以 Dock 两端、左右两列小组件被裁掉，看起来比例异常。新单测 `test_home_dock_visibility` 定量复现：横跨 1840 px 的 Dock 在 1:1 中只剩 1080 列，在 2:1 总览中完整显示（920 列）。
- 外屏五胶囊底栏本身的绘制和触控坐标原先是两份手写常量（绘制 `y=2212`、触控 `2180..2300`、各胶囊 x 范围在两处各写一遍）。本次逐像素核对，两份常量目前一致，但没有任何约束防止以后改动其中一份。另外两个 blit 都只按面板底边裁剪：只要源帧高于 1916 行（转场或其它扫描模式），1:1 blit 就会一路写到 `y=2380`，盖住底部分隔线和整排胶囊；2:1 blit 会写到锁屏胶囊所在的 `y=1900` 以下。这是底栏可能显示不全的一个确定性路径。

### 修改

- `ZizhanOuterTouchPlan.h`：新增 1:1 满高布局表（状态栏、上下分隔线、胶囊 y、5 个胶囊的 x 范围及动作），用 `static_assert(full_layout_valid())` 在编译期检查：视口与分隔线不重叠、底栏在触控带内且距底边 ≥180 px、胶囊左右各留 ≥32 px 避开圆角、胶囊互不重叠。触控命中改为查同一张表。`blit_1to1_crop_bgra` 最多写 1916 行，`blit_2to1_bgra` 最多写 958 行，任何源尺寸都不会再覆盖视口下方的 UI。
- `ZizhanOuterProbe.h`：五胶囊底栏、分隔线和状态栏从同一张表绘制，图标按各自胶囊居中计算（与旧像素位置逐一核对完全相同）。“合盖居中时钟 → 上滑进 1:1 外屏桌面 → 五胶囊 VOL-/HOME/ZOOM/CLOCK/VOL+” 的交互没有改动。
- 新增 `outer-geometry.{cpp,py}`，已接入 `check-display-host.py`，`display-host.yml` 增加 `drivers/ArmDTPlatform/ZizhanOuter*` 与该测试的触发路径。

### 未在本包内解决

要让主屏 Dock/小组件在 1:1 模式里完整显示，需要合盖时让 SpringBoard 主屏也按 540 pt 宽排布，改动点在 `ui_compat18.c`（属于修补包 A 的文件范围，本包不能碰）。在此之前，合盖桌面可以点 ZOOM 胶囊切到 2:1 总览，查看完整的 Dock 和小组件。

## F-02 连 Wi-Fi 后长时间显示 169.254

证据：klog 1220–1223 行 en0 已是 `192.168.x.y（私网地址）`，入 19 651 包、出 13 788 包，**DHCP 入 2、出 6**；2089 行 `wifid … processIPv4Changes: … firstIPUpdateAfterSSIDTransition:(null)`（22:48:05.475）；紧接着 2101 行 `Pong WiFi18: supplemental route removed (native route and DNS)`，即原生服务在这一刻才发布路由和 DNS；17158 行唤醒后 DHCP 变为入 3、出 7（一次正常续租）。klog 环形缓冲从 22:47:10 开始，关联瞬间已被覆盖。

### 分析

- 出 6、入 2 说明本次链路上，客户端有 4 个 DHCP 报文没有得到应答，之后才完成 OFFER/ACK；这段重试期间 IPConfiguration 先给出 169.254，而 helper 依据已捕获的真实 ACK 补发的路由/DNS 让 B 站已经能用。
- 驱动的关联通知派发顺序是：**先 `KEV_DL_LINK_ON`，再** AssocDone、SSID/BSSID 变化、链路质量和 RSN 握手完成。Apple IO80211 驱动通常的顺序与此相反：网络身份和 WPA2 握手完成先发布，数据链路最后上线（这一点来自对原生驱动行为的理解，本机尚无原生驱动日志对照）。ipconfigd 和 wifid 都在链路上线时开始工作（决定是否沿用旧租约、记录 SSID 切换时间），旧顺序下它们会先看到一个尚未公布身份和握手状态的链路，这与 `firstIPUpdateAfterSSIDTransition:(null)` 一致。
- 4 个未应答报文究竟是在数据通路就绪前丢失的 DISCOVER，还是对旧网络租约的 INIT-REBOOT REQUEST（服务器按 RFC 2131 4.3.2 应保持沉默），现有日志无法区分：逐包 DHCP 日志只记录开机后的前 24 个包，早已滚出环形缓冲。

### 修改（低风险）

- `PongWifiNotify.h` / `PongWifiNet.cpp`：关联成功的派发顺序改为 AssocDone → SSID → BSSID → LinkChanged →（WPA2 时）RSN 握手完成 → `KEV_DL_LINK_ON`；关联失败仍只发 AssocDone，不会上线链路。事件内容和数量不变，只调整顺序。
- `PongWifiLease.h` / `PongWifiNet.cpp`：新增只读 DHCP 时间线，每次链路上线后统计到第一个 ACK 之前的出站总数、DISCOVER/REQUEST 数、OFFER/NAK 数和耗时，并在已有 15 秒周期流量日志中输出一行 `wifi-net: dhcp link#N <class> first-out … ack-after … ms`。`class` 为 `direct` / `lost-discover` / `stale-init-reboot` / `retried`，环形缓冲滚动后仍能看到。不修改、不发送任何报文。
- `wifi-notifications.c`、`wifi-dhcp-ack.c`：覆盖新的派发顺序、两种 6 出 2 入的模式及 NAK 情况。

下一次在场连 Wi-Fi，看 `dhcp link#` 行：`lost-discover` 说明链路上线早于数据通路可用，下一步应把上线推迟到首个加密数据帧确认之后；`stale-init-reboot` 说明 ipconfigd 沿用了别的网络的租约，SSID 先于上线发布这一修正应当直接消除它；`direct` 且 Settings 仍显示 169.254，则问题在 Settings/wifid 读取的服务状态，不在驱动。

## 主机验证

在 Mac 的独立临时目录中完成（不碰工作区和手机），macOS clang、ASan/UBSan、`-Werror`：

- `python3 tools/zizhan/tests/zizhan-cam-color.py`：`PASS cases=192`
- `python3 tools/zizhan/tests/cam-isp.py`：`PASS cam-isp`（含 IMX766 CSID 诊断 7 种形态）
- `python3 tools/zizhan/tests/avcapture18.py`：OK
- `python3 tools/zizhan/tests/outer-geometry.py`、`outer-touch.py`：PASS
- `python3 tools/zizhan/mac/check-display-host.py --cc clang`：全部 PASS
- `wifi-dhcp-ack.c`、`wifi-notifications.c`：PASS
- `ZizhanCamStream.h`、`ZizhanOuterProbe.h` 用最小内核头桩做 `-fsyntax-only`，`PongWifiNet.cpp` 用 macOS Kernel.framework 头做 `-fsyntax-only`：改动行无错误，剩余报错都来自桩中缺失的内核或 `nw_abi.h` 符号。

GitHub Actions 的结果见提交说明和最终汇报。双配置内核链接和真机验证留给下一个 Lane A 在场轮次。
