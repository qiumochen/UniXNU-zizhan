# 2026-12-10 日常使用适配闭环（Batch 1）：OS 窗口刷新（`fix-compat-v47-64g`）、流式 4K 重签 + XML/DER 双 Entitlements 保留与 `SenPlayer` 实机打通（4/5 中文 App）

日期：2026-12-10（UTC+8）  
分支：`wip/2026-12-06-fix-cb-cm-wifi`（基线 `8b28e57`）  
安全口径：全静音无人值守（`out/overnight-1209-v7/pong-xnu-initial.img`，`zizhan_pulse_dry=1 zizhan_haptics_dry=1`，`user_present=False`），零 UFS 分区写入，OS 窗口仅经 `os-trial-edit.py` 增量刷写并整盘回读校验，六大密封锚点与回退卷 `/data/hackios/root.img` 原封未动。

## 1. 一句话结论

本批次围绕日常使用台账 [DAILY_USE_BACKLOG.md](DAILY_USE_BACKLOG.md) 完成两项高优先任务 **`DU-01`** 与 **`DU-02`** 的完整代码、主机回归、OS 窗口刷新及静音实机验真：

- **`DU-01`（`DONE` / `DEVICE_VERIFIED`）**：将 `userland/ui_compat18.c`（`installd` `int stype=1;` `MICodeSignerTypeAdHoc`）与新版 `ZizhanBootstrap.app` / `ZizhanInstaller-16k.ipa`（`idleTimerDisabled=YES`、`:8088` 后台挂起重绑循环、5 MiB 内存原地流式 4K Ad-hoc 重签）经 `os-trial-edit.py` 刷入新 OS 试装窗口 **`fix-compat-v47-64g`**（`OS 5e3728dee731`, `libpong-ui18.dylib 68f9f44e815e…`，7/102 增量块，整盘回读 `PASS`）。实机零手工重签直接上传并安装原版脱壳 `kumone-netease.ipa`（无 `LC_CODE_SIGNATURE`）、原版脱壳 `senplayer.ipa`（70.9 MB）及 284 MB 级微信包均 `MIInstallerClient ok=1 err=none`（彻底消除 `local key / app-management-domain` 拒绝），原版 `Kumone` 直装冷启 `survived=True` 正常渲染歌单界面。
- **`DU-02`（`DONE` / `DEVICE_VERIFIED`）**：定位并根治 `SenPlayer` `CKException: containerIdentifier can not be nil`——Darwin 24 `csops(CS_OPS_DER_ENTITLEMENTS_BLOB)` 经 `csblob_get_der_entitlements()` 读取 Mach-O 的 **`CSSLOT_DER_ENTITLEMENTS (7, magic=0xfade7172)`** 及 `CodeDirectory` special slot `-7` 哈希；此前仅保留 XML（slot 5）仍导致 `SecTaskCopyValueForEntitlement` 返回 `nil`。现已在 `userland/zizhan-ipa-install18.h` 与 `userland/installer/ZizhanInstaller.m` 实现**样本页哈希失效检测 + 流式原地 4K 重签同时保留 XML（slot 5）与 DER（slot 7）双 entitlements**。实机验证 `SenPlayer`（`com.wuziqi.SenPlayer`，`xml=927 B + der=515 B`）实现 `libmis orig_ok=1`、`MIInstallerClient ok=1`，冷启 18 秒 **`survived=True`、`zc_delta=234`、零 `CKException`**，截屏完整渲染「本地 / WIFI/PC导入 / 文件管理导入」及 5 枚底部标签栏，**中文第三方 App 实机冷启渲染提升至 4/5（Kumone / Bilibili / 小红书 / SenPlayer）**。

## 2. 技术改动明细

- **`userland/zizhan-ipa-install18.h`**：
  - `ZizhanMachoReport` 新增 `der_entitlements_off` / `der_entitlements_len`，在 `zizhan_macho_inspect()` 中同步提取 `0xfade7172`（`CSMAGIC_EMBEDDED_DER_ENTITLEMENTS`）。
  - 新增 `zizhan_macho_code_sig_valid_sample()`：以 `<100 us` 抽样校验 page 0、page 1、中页、末页及 `LC_ENCRYPTION_INFO` 所在页的 SHA-256，精准识别脱壳修改 `cryptid=0` 后失效的旧 App Store 签名，同时放行合法签名的框架避免多余重签。
  - 新增 `zizhan_macho_adhoc_blob_bound_ex()` 与 `zizhan_macho_sign_adhoc_4k_with_entitlements_der()`：支持同时嵌入原二进制 XML（slot 5, special slot `-5`）与 DER（slot 7, special slot `-7`, `nSpecialSlots=7`）双 entitlements，保留原有 `zizhan_macho_sign_adhoc_4k()` 签名完全兼容。
- **`userland/installer/ZizhanInstaller.m`**：
  - 新增 `resign_thin_macho_file_streaming()`：对 Thin arm64 二进制采用 `pread`/`pwrite` 原地流式 4K 重签（即使面对 468–600 MiB 的微信/B 站主二进制也仅需 ~5 MiB 堆内存，零整文件堆拷贝，规避 Jetsam OOM），同时完整保留原 XML + DER entitlements；对 Fat 胖二进制自动提取 arm64 切片后重签。
- **`tools/zizhan/tests/ipa-install18.c` & `ipa-install18.py`**：
  - 新增 `test_corrupt_sig_resign_preserves_cloudkit_entitlements()`，在 ASan/UBSan 下验证脱壳后 page 0 哈希失效检测及 `>640 B` CloudKit XML + DER 双 entitlements 重签后逐字节保留；`ipa-install18.py` 同步纳入 `resign_thin_macho_file_streaming` 的 macOS ObjC 编译运行测试与 ARM64 iOS 18 SDK `-Werror` 全编译检查（4/4 PASS）。

## 3. 验证证据

- **主机回归**：`tools/zizhan/tests/ipa-install18.py` 4/4 PASS（ASan/UBSan + ObjC + ARM64 iOS 18 SDK `-Werror`）；`tools/zizhan/mac/check-daily-use-host.py`（含 5/5 INFRA-APP 套件）全绿 PASS。
- **OS 窗口安装回读**：`os-trial-edit.py fix-compat-v47-64g /tmp/zizhan-apps/install-snippet.sh --ui --activate` 增量写入 7/102 chunks，`app-preflight.py` 整盘回读 `PASS`（OS `5e3728dee731`，`libpong-ui18.dylib` `68f9f44e815e2602b593eb8a798ae40c43471a30433962578b54f4be052709ee`）。
- **静音实机结果**（`$ZIZHAN_SRC/work/ipa-compat-1210/`，留存本地不进 git）：
  - `raw-kumone-v2`（原版无签名 `kumone-netease.ipa`）：`page_bytes=4096 orig_ok=0 -> MIInstallerClient ok=1`，冷启 `survived=True, zc_delta=110`，截屏显示歌单封面与播放条。
  - `senplayer-der-live`（XML 927 B + DER 515 B）：`page_bytes=4096 orig_ok=1 -> MIInstallerClient ok=1`，冷启 18 s `survived=True, zc_delta=234`，零 `CKException`，截屏完整渲染主界面与底部五标签栏。
  - `DU-03`（`WeChat` 对照推进中）：静态盘点发现原包内含 16 个主二进制注入 dylib 及 `ProtobufLite.framework` 隐藏强依赖的 `@rpath/HBB9.1.dylib`（共 17 处第三方注入引用）；已构建全量弱化 17 处引用并保留原版 XML 2261 B + DER 1426 B 的 `wechat-clean-v2-der.ipa`，继续下一轮干净实机冷启定界。
