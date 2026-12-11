# 非苹果硬件 / 移植 iOS（UniXNU）实现 iCloud、APNs 等苹果云服务方案全景调研

- **日期**：2026-12-11（UTC+8）
- **目标设备**：Xiaomi MIX Fold 2（`zizhan` / SM8475，运行 `iPadOS 18.7.10 / 22H374`，`UniXNU-zizhan`）
- **参考起点**：酷安动态 `https://www.coolapk.com/feed/75528817`（`#Hackios# #UniXNU# #iOS26#`）
- **边界声明**：本报告仅做公开资料调研、离线协议分析与只读系统基线体检；任何涉及登录个人或测试 Apple ID、输入账号密码/2FA 验证码、提取物理 Mac 一次性硬件激活凭据或越狱真机证书桥接的实操，均严格停放（`PARK-07`）待维护者亲自评估授权。

---

## 一、酷安参考动态解码（`feed/75528817`）

公开网页端原文要点（2026-12-11 读取）：

- **标签与目标机**：`#Hackios# #UniXNU# #iOS26#`（高通平台非苹果手机移植）
- **核心进展摘录**：
  > 「更新，APNs 已经实现了，感觉没想象中的难度，这下低垂果实了，只有硬件 sep 是硬骨头」
  > 「icloud 部分非强依赖 sep 功能已实现」
  > 「APNs 推送也有眉目了，在推进中」
- **工程解读与局限**：
  - 该帖为阶段动态（未公开补丁源码），但明确印证了：**在非苹果高通硬件的 UniXNU 移植环境（无硬件 SEP）下，APNs 推送通道与非强依赖 SEP 的 iCloud 子功能均存在可行路线，真正不可逾越的硬件信任根边界是硬件 SEP 绑定功能**。
  - 这一结论与同期开源的 `GiordanoSconti/vphone-icloud`（无硬件 SEP 的虚拟 iOS 环境，2026-12 更新）的实测结论完全一致。

---

## 二、全网主流非苹果硬件 iCloud / APNs / iMessage / FaceTime 方案横向梳理

综合公开开源项目与协议研究，归纳出 **7 类** 代表性方案：

### 方案 1：真机密码学代理桥接（`vphone-icloud` / `VPhoneCliAKD` 模式）
- **代表项目**：[`GiordanoSconti/vphone-icloud`](https://github.com/GiordanoSconti/vphone-icloud)、`Lakr233/vphone-cli`
- **核心原理**：
  - 将登录与推送中强绑定硬件/SEP/FairPlay 的 3 类密码学计算委托给一台常驻真机越狱 iPhone，经宿主机中转注入目标 iOS 的 `akd` 与 `Preferences`（在自控内核/注入层的 `zizhan` 上可直接用原生 `pong_inj` dylib 替代 Frida）：
    1. **Anisette / ADI**（`X-Apple-I-MD` / `X-Apple-I-MD-M` / `X-Apple-I-MD-LU` / `X-Mme-Device-Id` / `X-MMe-Client-Info`）：每 10 s 刷新（过期触发 GSA `HTTP 434 / ec=-22421`），需整组身份一致（否则 `ec=-22410`），在 `AKNativeAnisetteService` 处替换并关闭 BAA；
    2. **APNs Push Token**：经 `AKAppleIDPushHelperService` 的 `publicAPSTokenString` 注入，过 `postdata` / `liveness` 设备注册（HTTP 200）；
    3. **AppleAccount Absinthe / NAC**：将 `Preferences` 中 `AAAbsintheContext`（init / key establishment / sign）代理到真机执行。
- **已知边界**：
  - 已通：Settings 登录 Apple ID、SRP 密码认证（`ec=0`）、获取 `com.apple.account.AppleAccount` 会话与非 SEP 强依赖的 iCloud 同步入口。
  - 未通：App Store / 媒体与购买登录（`accountsd` 直连 `com.apple.adid` 报 `-45017/-45061` + `fpinit.itunes.apple.com/v1/signSapSetup` Mescal HTTP 500）、iCloud 钥匙串信任圈 / 高级数据保护（`cdpd` / Octagon / SEP）、硬件 SEP 锁屏密码。
- **前置条件与风险**：需常驻亮屏越狱真机 + 专用测试副号，维护成本高且存在账号风控风险。

### 方案 2：协议逆向直连 + 一次性白果硬件激活（`RustPush` / `OpenBubbles` / `pypush` 模式）
- **代表项目**：[`OpenBubbles`](https://openbubbles.app)、[`RustPush`](https://github.com/jjtech-fcc/rustpush)
- **核心原理**：
  - 原生实现苹果私有通信协议栈：**APNs 长连（`courier.push.apple.com:5223`）+ IDS + 部分 CloudKit API**。
  - **激活与身份来源**：一次性从一台真实物理 Mac（禁止使用虚拟机）提取硬件激活数据（`MacRegistrationData` 及 Albert 首次签发的设备推送证书与私钥），之后可脱离宿主机直连苹果 APNs/IDS 服务器。
- **对本项目的核心参考价值**：
  - 证实了只要具备合法签发的 APNs 客户端证书+私钥，无需硬件 SEP 即可维持原生 `courier.push.apple.com:5223` 双向 TLS 长连接与推送分发。
- **风险**：违反服务条款，存在临时风控或封号风险（仅限授权副号）。

### 方案 3：设备激活证书迁移 / 重用（`MobileActivation` + `apsd` 证书链）
- **核心原理**：
  - iOS `apsd` 建立 `courier.push.apple.com:5223` 双向 TLS 长连的核心凭据是苹果激活服务器（`albert.apple.com`）签发的 **X.509 设备推送证书 + 私钥**（存于系统 Keychain / `activation_record.plist`）。
  - 跳过激活会导致缺失该证书从而无法获取 APNs Device Token；提供合法独立设备证书（注意不可与真机同时在线抢连，否则 `courier` 互踢）或通过本地协议代理桥接回 `apsd` XPC 分发，即可恢复第三方 App 普通远程推送。

### 方案 4：独立私有 Anisette 服务（`anisette-v3-server` / `Provision` / `SideStore` 模式）
- **核心原理**：本地私有容器运行 `CoreADI` 生成 GrandSlam（`gsa.apple.com`）Anisette 认证头（严禁使用公共共享池以免触发 `-80045` / `HTTP 503`）。
- **局限**：仅覆盖 GrandSlam 认证与开发者自签，不包含 APNs 推送证书、NAC（`AAAbsintheContext`）、App Store `AMSAnisette type=2` 或 SEP/Octagon 同步。

### 方案 5：Hackintosh（OpenCore）三码洗白 + `en0` 内建模式
- **适用性判断**：**不可直接套用于 ARM64 iPadOS 18**（iPadOS 激活强校芯片 ECID / BAA / 工厂证书，无 x86 SMBIOS 宽容通道）。
- **可借鉴工程实践**：固定 `en0` 主网卡与稳定 MAC、持久化设备标识（`IOPlatformUUID` / 稳定 Keychain 存储），避免跨重启硬件指纹漂移。

### 方案 6：macOS 15+ Apple `Virtualization.framework` 原生 VM iCloud
- **适用性判断**：**不可移植（死路）**。强依赖宿主机 Apple Silicon 硬件 SEP 闭源派生协议，仅支持 macOS Guest。

### 方案 7：零账号风险自建局域网中继推送（宿主机 → `zizhan` 原生 `UNUserNotificationCenter` 横幅）
- **核心原理**：不伪造任何苹果身份、不触碰 Apple ID；宿主机或轻量中继接收外部事件后，经局域网鉴权接口触发 `zizhan` 上原生 iPadOS 通知中心/横幅展示（如 `zizhancompat://notify?title=...&body=...`）。
- **优势**：零封号风险、零真机证书依赖，可立即作为 APNs 打通前的日用保底通知通道。

---

## 三、`zizhan`（`iPadOS 18.7.10 / 22H374`）现状实证与分档评估

### 1. 源码与真实设备 klog 基线（E1 离线初检，2026-12-11 实证）
- **源码确认**：`userland/build-ipados18.py` 中仅排除了 `com.apple.fairplayd.A2`；所有核心云/推送守护进程均保留在系统镜像内。
- **双份真实设备 `klog` 生命周期实证**（`wave-du567-v67` 与 `du80-soak60-v22-forensics` 两轮实机 100% 一致）：

| 守护进程 | 启动次数 (`xpcproxy`) | 进入 `running` | 异常退出 (`exits`) | 崩溃 (`crashes`) | 捕获到的内核/接口边界 |
| --- | ---: | ---: | ---: | ---: | --- |
| `com.apple.apsd` | 1 | 1 | 0 | 0 | 正常常驻，0 崩溃（待进一步采缺证书/TLS 日志） |
| `com.apple.akd` | 1 | 1 | 0 | 0 | 正常常驻，0 崩溃 |
| `com.apple.cloudd` | 1 | 1 | 0 | 0 | 正常常驻，0 崩溃 |
| `com.apple.accountsd` | 1 | 1 | 0 | 0 | 正常常驻，0 崩溃 |
| `com.apple.amsaccountsd` | 1 | 1 | 0 | 0 | 正常常驻，0 崩溃 |
| `com.apple.identityservicesd` | 1 | 1 | 0 | 0 | 正常常驻，0 崩溃 |
| `com.apple.fairplaydeviceidentityd` | 1 | 1 | 0 | 0 | 正常常驻，0 崩溃 |
| `com.apple.mobileactivationd` | 1 | 1 | 0 | 0 | 常驻 0 崩溃；命中 **`MiniAppleKeyStore: mobileactivationd selector 0x2b unsupported`** |

### 2. APNs `courier.push.apple.com:5223` 零凭据只读 TLS 实证（E2 宿主机实测）
2026-12-11 宿主机零凭据只读探测结果（不发送任何账号、Token 或客户端证书）：
- 不带 ALPN 连接 `courier.push.apple.com:5223`：服务端返回旧 CA 链（`CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`）；
- 带 `ALPN=["apns-security-v3", "apns-pack-v1"]` 组合：服务端返回 `SSL: BAD_EXTENSION`；
- **仅带 `ALPN=["apns-security-v3"]` + SNI `courier.push.apple.com`**：**一次握手成功**（`TLSv1.3`, `TLS_AES_256_GCM_SHA384`, 服务器证书 `CN=courier.push.apple.com`, `Issuer=Apple Server Authentication CA`，直接通过系统信任根校验）。
- 配套纯离线帧编解码与探针工具已落地于 `tools/zizhan/mac/zizhan-apns-proto.py`（参考 `RustPush` Courier 二进制 TLV 帧格式：`cmd: u8 + len: u32be + items[(id: u8, len: u16be, val)]`）并通过 `tools/zizhan/tests/zizhan-apns-proto.py` 回归。

### 3. 分档可行性总表

| 档位 | 目标能力 | 推荐路线 | 可行性 | 关键前置条件 / 风险 |
| --- | --- | --- | --- | --- |
| **A 档：无人值守可直接推进（零账号风险）** | E1 云守护进程基线与 `apsd` 卡点体检；E2 `courier.push.apple.com:5223` 协议帧/TLS 离线原型；E3 零风险宿主机→`zizhan` 原生 `UNUserNotificationCenter` 横幅中继；稳定 `en0` / Keychain 底座 | 方案 2（协议层）+ 方案 3（边界分析）+ 方案 5（指纹底座）+ 方案 7（本地通知中继） | **高** | 零 Apple ID、零真机证书、100% 静音安全 |
| **B 档：原理可移植，严格停放等维护者授权（`PARK-07`）** | 原生 APNs Device Token 签收；非强依赖 SEP 的 iCloud 基础登录与同步（通讯录/日历/提醒/部分 CloudKit）；iMessage / FaceTime | 方案 2（`RustPush` + 物理 Mac 一次性激活）与 方案 1（`pong_inj` 替代 Frida 桥接 `akd`/Anisette/Absinthe）+ 方案 4（私有本地 Anisette） | **中高** | 需维护者明确授权使用专用副号及是否提取物理 Mac / 越狱真机凭据；存在苹果风控风险 |
| **C 档：硬件信任根死路（不投入死磕）** | App Store 原生登录下载与加密 FairPlay App（`cryptid=1`）；iCloud 钥匙串 ADP / Octagon；Apple Pay / Face ID / 硬件 SEP 锁屏密码 / BAA 强认证服务 | 无通用纯软件绕过 | **极低** | 已有成熟替代：`100/100` 脱壳 IPA 原生安装器 + `zizhan-keychain18` 本地持久化 |

---

## 四、后续有界试验与停放清单

1. **E1（实机只读体检，`DU-656` / `DU-659`）**：通过 `zizhan-klog-doctor.py` 新增的 `cloud_daemons` 摘要器，在常规静音实机波次自动提取 8 个云守护进程状态与 `MiniAppleKeyStore` 不支持 selector 明细。
2. **E2（纯主机协议分析与离线原型，`DU-657`）**：已完成 `courier.push.apple.com:5223` `ALPN=apns-security-v3` `TLSv1.3` 零凭据实测与 `tools/zizhan/mac/zizhan-apns-proto.py` 离线 Courier TLV 帧编解码及单元测试。
3. **E3（零账号风险局域网原生通知中继，`DU-658` / `DU-660`）**：扩展 `ZizhanCompatSuite` `zizhancompat://notify?title=...&body=...` 静音本地横幅路由，并落地 `tools/zizhan/mac/zizhan-notify-relay.py` 与端到端 mock 单元测试，待下一常规静音实机窗口顺带验收横幅截屏。
4. **`PARK-07`（人工停放）**：涉及真实/测试 Apple ID 登录、密码/2FA、物理 Mac 一次性硬件激活凭据提取或越狱真机桥接的一切操作，均明确停放等待维护者拍板。

---

## 五、参考来源

1. 酷安动态 `#Hackios# #UniXNU# #iOS26#`：`https://www.coolapk.com/feed/75528817`
2. `GiordanoSconti/vphone-icloud`：`https://github.com/GiordanoSconti/vphone-icloud`
3. `OpenBubbles` & `RustPush`：`https://openbubbles.app`、`https://github.com/jjtech-fcc/rustpush`
4. `SideStore` / `anisette-v3-server`：`https://sidestore.io`
5. 本仓库关联模块：`userland/build-ipados18.py`、`userland/ui_compat18.c`、`userland/zizhan-keychain18.h`、`tools/zizhan/mac/zizhan-apns-proto.py`、`tools/zizhan/mac/zizhan-notify-relay.py`
