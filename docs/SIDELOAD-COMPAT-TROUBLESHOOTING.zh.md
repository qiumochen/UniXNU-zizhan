# 第三方脱壳 IPA 侧载兼容与排障指南（MIX Fold 2 / zizhan — iPadOS 18.7.10 / 22H374）

本指南汇总 `UniXNU-zizhan` 上运行与排查第三方已脱壳 IPA（`cryptid=0`）时的签名机制、内核/用户态兼容开关、自动化批量侧载流程与常见故障定位方法。

---

## 一、支持范围与安全边界

- **支持**：已脱壳（`LC_ENCRYPTION_INFO_64.cryptid == 0`）的 `arm64`（Thin 或 Universal Fat）iOS/iPadOS `.ipa` 应用包（4 KiB 与 16 KiB 代码签名页均支持），包含多 `.framework` / `.dylib` / `.appex` 嵌套二进制。
- **不支持（显式拦截）**：未脱壳的 App Store FairPlay 加密包（`cryptid != 0`）会在安装前由 `ZizhanInstaller` 直接拒绝并记录 `ZIZHAN_IPA_INSTALLER: REJECT ... cryptid=1`。
- **安全与隐私边界**：所有侧载均仅写入机内 iOS Data 卷（`/private/var/containers/`），不改动 Android 分区，不向日志或仓库输出任何凭据、私钥或设备标识。

---

## 二、侧载签名与兼容机制一览

### 1. 用户态 `ZizhanInstaller` v2（`userland/zizhan-ipa-install18.h` + `userland/installer/ZizhanInstaller.m`）
- **流式 4 KiB Ad-hoc 重签**：对无签名、脱壳后页哈希失效或 `cd_ident != CFBundleIdentifier` 的 Mach-O 自动执行流式 4 KiB Ad-hoc 重签（约 5 MiB 固定内存，适配百 MB 级商业 IPA）。
- **XML + DER 双 Entitlement 完整保留**：重签前提取并原样回写 `CSSLOT_ENTITLEMENTS (5, 0xfade7171)` 与 `CSSLOT_DER_ENTITLEMENTS (7, 0xfade7172)`，避免 CloudKit（`com.apple.developer.icloud-container-identifiers`）、App Groups、Multicast 等权限丢失。
- **`cd_ident != CFBundleIdentifier` 自动对齐与嵌套 `.framework` 宏清洗（`DU-338`/`DU-355`）**：针对部分 CI 构建 IPA（主二进制或嵌套 `.framework`/`.appex` 以工程名签名，或嵌套 `Info.plist` 残留未展开的 `$(PRODUCT_BUNDLE_IDENTIFIER)` / `${PRODUCT_NAME}` 等 Xcode 宏导致 `installd` `MISValidateSignature` 拒绝），由 `zizhan_ipa_ident_mismatch()` 与 `sign_nested_bundles_recursive()` 递归清洗 `CFBundleIdentifier`/`CFBundleExecutable` 宏并强制对齐 `cd_ident` 后执行 4 KiB Ad-hoc 重签。
- **沙盒 Keychain 非 plist 过滤与 `kSecMatchLimitAll`（`DU-354`/`DU-373`）**：`userland/zizhan-keychain18.h` 在沙盒 Keychain 回退路径中自动剥离 `SecAccessControlRef`/`LAContext`/`NSNull` 等非 plist CF 对象，避免现代生物识别应用存 Keychain 触发 `CFPropertyListCreateData` 失败（`-25291`），并在查询携带 `kSecMatchLimitAll` 时按 Apple 契约返回 `CFArrayRef`。
- **覆盖升级保数据**：检测到目标 `bundleID` 已安装时，自动切换 `MIInstallOptions.lsInstallType = 2`（Update），并在安装前对现有 Data 容器的 `Documents/` 与 `Library/Preferences/` 做 APFS 克隆保护；若 `installd` 分配了新容器 UUID 则自动无缝回填。
- **`:8088` 局域网批量接口**：支持 `GET /status`、`PUT /upload?name=<ipa>`（`256 KiB` 恒定内存流式写盘，最高 `12 GiB`，`O_CREAT|O_EXCL|O_NOFOLLOW` `.part.<uuid>` 原子 `fsync+rename`，任意中断自动清理分片）、`POST /install?name=<ipa>`（带非阻塞并发互斥锁，忙时返回 `409 ERR_BUSY_INSTALL_IN_PROGRESS`，配合 `zctl.py install` 有界退避自动重试）与受保护的 `POST /uninstall?bundle=<bid>`（显式拒绝 `com.apple.*` 与 `com.zizhan.installer`），内置后台挂起后 socket 重绑与 `idleTimerDisabled = YES` 防锁屏。

### 2. `installd` 与内核侧兼容开关
- **`installd` 签名类型修正（`userland/ui_compat18.c`）**：22H374 `InstalledContentLibrary.framework` 中 `orig_ok=0` 路径使用 `stype=1`（`MICodeSignerTypeAdHoc`），使原版脱壳 IPA 免手工重签即可直接由 `MIInstallerClient` 接纳。
- **`thid_should_crash=0`（默认开启）**：解除第三方崩溃收集 SDK（如 Crashlytics 等）调用 `task_set_exception_ports` 时触发的 `OS_REASON_GUARD 0x2000000600000000`（`kGUARD_EXC_EXCEPTION_BEHAVIOR_ENFORCE`）启动秒退。
- **XNU `0055`（第三方容器原生 3P IPC/EXC_GUARD 策略，默认开启）**：`MiniAMFI` 赋予的 `CS_PLATFORM_BINARY` 会导致 Darwin 24 误把第三方 App 当作 Apple 一方进程施加 `TASK_CONTROL_PORT_PINNED_HARD` 强杀；`0055` 精确针对 `/private/var/containers/Bundle/Application/` 路径恢复原生 3P `TASK_CONTROL_PORT_PINNED_SOFT (0x09)` 策略，并在非致命拦截时打印 `Pong UI guard:` 8 层帧指针栈回溯（回退开关：`zizhan_3p_ipc_policy=0`）。
- **`_MTLDevice` / `NativeBridgeMetalDevice` 纹理上限守卫（`userland/zizhan-photos-mtl-limits18.h`）**：在 `Photos.app` 与使用 `-[MTLDevice limits]` 的图形组件中，将 Turnip `NBDevice` 原本为 0 的 1D/2D/3D/Cube 纹理上限原子补齐至 `16384×16384` / `2048` / `16384`，消除 `0.000×0.000` 空纹理崩溃；可通过 `zizhan-klog-doctor.py` 的 `compat_guards` 字段自动核验。
- **Adreno 26 槽位 GPU 并发与 10 GB Jetsam 调优**：`NativeAdrenoMaxClients` 扩容至 26 槽位，配合 `zizhan_jetsam18.py` 针对 `WebKit.GPU`/`Networking` 与 10 GB RAM 放宽阈值，支持 14+ 系统与第三方 App 同时驻留零黑屏。
- **已知渲染引擎边界（Flutter 3.29+ / Impeller）**：纯原生 Swift/ObjC/UIKit/SwiftUI/SDL/Metal-2D 应用均稳定渲染（累计 **100 款用户 App** 矩阵：已实机装通 **100/100 款**、目视截屏渲染 PASS **90 款**，详见 [APP-COMPAT-MATRIX.zh.md](APP-COMPAT-MATRIX.zh.md)）；但 Flutter 3.29+ 已移除 `FLTEnableImpeller=false` 并强制通过 Impeller 调用 `-[MTLDevice supportsFamily:]`，当前 Turnip `NBDevice` 未暴露 Apple GPU Family tile-shader/framebuffer-fetch 扩展，会导致此类 Flutter `Runner` 在前台建 surface 后约 `3.3 s` 触发 `SIGABRT`。

---

## 三、命令行一键预检与批量安装流程

1. **宿主机离线预检（不连手机即可筛出加密/缺 slice 包）**：
   ```bash
   python3 tools/zizhan/mac/zizhan-ipa-compat.py --preflight-only /path/to/ipas/
   ```
2. **通过 `zctl.py` 局域网一键上传并安装**：
   ```bash
   python3 tools/zizhan/mac/zctl.py install --force-upload /path/to/app1.ipa /path/to/app2.ipa
   ```
3. **一键采集设备健康快照与崩溃摘要**：
   ```bash
   python3 tools/zizhan/mac/zctl.py health --save-dir /tmp/zizhan-health
   python3 tools/zizhan/mac/zizhan-klog-doctor.py /tmp/zizhan-health/klog.txt
   python3 tools/zizhan/mac/zizhan-crash-triage.py /tmp/zizhan-health/klog.txt
   ```

---

## 四、常见故障特征与快速定位表

| 现象 / 日志关键词 | 根因定位 | 处理 / 验证方式 |
| --- | --- | --- |
| `ZIZHAN_IPA_INSTALLER: REJECT ... cryptid=1` | IPA 含 FairPlay 加密段（未脱壳） | 仅使用已脱壳（`cryptid=0`）或开源构建的 IPA |
| `CKException: containerIdentifier can not be nil` | 重签时丢失 XML/DER CloudKit entitlements | 确认运行含 Slot 5+7 双保留逻辑的 `ZizhanInstaller` v2 重新安装 |
| `OS_REASON_GUARD 0x2000000600000000` | 第三方崩溃 SDK 触发 `kGUARD_EXC_EXCEPTION_BEHAVIOR_ENFORCE` | 确认内核启动参数包含 `thid_should_crash=0`（`ci_boot_ufs.sh` 默认已带） |
| `OS_REASON_GUARD 0x20000002`（`kGUARD_EXC_MOD_REFS`） | 第三方容器被误施加 1P `PINNED_HARD` 策略 | 确认内核包含 XNU 补丁 `0055` 且未设 `zizhan_3p_ipc_policy=0`；在 klog 检索 `Pong UI guard:` 确认 `fatal=0` |
| `MIInstallerClient` 拒绝安装且 `cd_ident != CFBundleIdentifier` | 外部 CI Ad-hoc 签名 ID 与 `Info.plist` 不一致 | 使用包含 `zizhan_ipa_ident_mismatch()` 的 `ZizhanInstaller` v2 重装 |
| `Connection refused` on `:8088` | 设备处于锁屏状态或 `ZizhanInstaller` 尚未切至前台 | 先解锁屏幕并拉起 `com.zizhan.installer`，等待 `:8088` 就绪后重试 |
| 覆盖重装后 `Documents/` 数据清空 | 旧版安装器误传 `lsInstallType=1` 触发新建容器 UUID | 升级至含 `DU-60` 修复（`lsInstallType=2` + APFS 克隆恢复）的 `ZizhanInstaller` v2 |
| `zctl.py` 无法自动发现手机 `:8089` | 宿主机存在代理虚拟网卡（如 `198.18.x.x`）或旧 IP 缓存失效 | 确认使用新版 `zctl.py`（自动跳过 TUN 网卡与失效缓存、`require_live=True`），或显式传入 `--host <LAN_IP>` |
| Flutter 3.29+ 应用前台 ~3.3 s `SIGABRT` | 强制 Impeller 调用 `-[MTLDevice supportsFamily:]` 需 Apple GPU Family tile/framebuffer-fetch 扩展 | 属上游 Turnip Metal 桥已知边界；同类场景优先选用纯原生 Swift/ObjC/UIKit 替代应用 |
| `Photos.app` 启动报 `0.000x0.000` 或 `[__NSSetM addObject:]: object cannot be nil` | 旧版 `libpong-ui18.dylib` 未挂钩 `_MTLDevice -limits` | 升级至含 `zizhan-photos-mtl-limits18.h` 的 OS 窗口并通过 `zizhan-klog-doctor.py` 核验 `photos_mtl_limits_patched >= 1` |
| 嵌套 `.framework` 报 `WARN_UNEXPANDED_XCODE_MACRO` 或 `MIInstallerClient` 签验失败 | 第三方 IPA 嵌套框架 `Info.plist` 含未展开 `$(...)`/`${...}` 宏或 `cd_ident` 失配 | 运行 `zizhan-ipa-compat.py preflight` 提前定位，并用含 `DU-338`/`DU-355` 递归清洗重签逻辑的 `ZizhanInstaller` v2 直装 |
| 生物识别/银行类 App 存 Keychain 返回 `-25291` 或 `kSecMatchLimitAll` 类型异常 | 字典中含 `SecAccessControlRef`/`LAContext` 非 plist 对象导致序列化失败 | 升级至含 `DU-354`/`DU-373`（`userland/zizhan-keychain18.h`）的 `libpong-ui18.dylib` |
