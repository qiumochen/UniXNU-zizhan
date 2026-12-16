# Phase 83 报告：Phase 73–82 全套用户态候选包离线打包验证、M3/M4 引导工具审计与公开 README 里程碑收敛

日期：2026-12-16（UTC+8）  
基线：`origin/main` `bf324d3`（PR #42 CI `4/4` 全绿合入）；本阶段为 **100% 纯主机 / 离线高价值闭环，零实机触碰**——严格保持 `v61` 内核与双静音镜像冻结不变（`d967ccfe` / `ef9c7840`，零 `drivers/` 改动）、机内 OS 窗口维持五件套 `fix-phase66-audit-v88-64g` 不重刷、3 份 `v59` 白天签收包与六大封存锚点原封不动、默认开关继续维持 `zizhan_outer_native=0` 与 `zizhan_cam_ife0=0`。

---

## 一、双层结论摘要

### 1. 实机停放核验与白天重插/签收就绪度（零盲重试）
- **实机停放确认**：继续严格维持 Phase 79–82 硬止损停放（零 `fastboot`/`usb-attach`/`adb reboot`/OS 写入）；只读多信号核验确认尚无物理重插（`IOAccessoryManager Port-USB-C@6 ConnectionCount=1212`，较 `03:07 CST` `+0`；原生 Android 干净闲置待机，Phase 80 门禁实测稳定锁定 `safe_for_fastboot_without_replug=false` / `recommended_action="physical_replug_required"` / `consecutive_no_fastboot_count=2`，主机零残留设备进程）。
- **白天重插/签收一键就绪**：
  - 全部 5 份就绪镜像（3× `v59` 在场签收包 + 2× `v61` 静音待跑包）与 M3/M4 封存产物（`m3-standalone-1129` `ed20335e238d`、M4 Route 1 `8b82d0a33756`、M4 Route 2 `6faa3dbb3c2f`、`ZizhanMenu.efi` `df2f13db7455`）全部只读离线复验通过；
  - `post-replug-orchestrator.py --preset v61-du176-default --dry-run` 全绿 **`rc=0`**（`handoff_consistency` 全过）；白天完成 **1× 前面板 USB-C 物理重插**后即可直接执行双波次闭环 `DU-176` / `DU-334` / `DU-352`，或按 [待人工清单](HUMAN_CHECKLIST.md) 完成 5 分钟在场签收（`PARK-02` + `M4`）。

### 2. 纯主机离线闭环交付一览（全部 `HOST_VERIFIED`）

| 目标 | 变更/产物范围 | 结论与验证证据 |
| --- | --- | --- |
| **目标 1：Phase 73–82 全套受影响用户态候选包离线打包与校验（严禁刷入设备）** | `$ZIZHAN_SRC/work/phase83-prebuild/`（`libpong-ui18.dylib`、`ZizhanAudio.driver`、`init`、`ZizhanInstaller.app` + `ZizhanBootstrap.app`、`manifest.json`） | 4 份受 Phase 73 + 80–82 累计 26 处修复影响的现役用户态组件全部在 `arm64-apple-ios18.0 -Wall -Wextra -Werror` 下离线编译通过、4K 签名并逐项严格校验（`page_size=4096`、`codesign --verify --strict` 全过）：`libpong-ui18.dylib`（`590,880 B`, `0514d8ee`, `ABI_EXPORTS_IDENTICAL` to active `503b6783`）、`ZizhanAudio.driver`（`70,736 B`, `195dc4e5`, `STRUCTURE_AND_EXPORTS_IDENTICAL` to active `791ad167238d`）、`init`（`53,072 B`, `622e6ed1`, static freestanding, entitlements 与现役 `9c4bdda9216f` 100% 一致）、`ZizhanInstaller.app`（`162,800 B`, `ee2afa2d`, 15 entitlements）及 `ZizhanBootstrap.app`（`162,800 B`, `663a46c6`, 15 entitlements）。输出 `manifest.json`，并经 `os-trial-edit.py --ui-prebuilt ... --audio-hal ... --init-prebuilt ... --dry-run` 全链路离线校验 **`ok=true`**；机内现役 `fix-phase66-audit-v88-64g` 100% 原封未动。 |
| **目标 2：M3/M4 双系统引导剩余 2 份主机工具审计与封存产物复验** | `tools/zizhan/mac/check-m3-standalone.py`、`tools/zizhan/mac/zizhan-esp-stage.py` 及对应单测 | 逐行审计并根治 6 处真实边界/校验/原子写/注入缺陷（`check-m3-standalone.py` 3 处、`zizhan-esp-stage.py` 3 处），补齐回归单测（`m3-standalone-preflight.py` PASS、`zizhan-esp-stage.py` `3/3 PASS`、`build-m4-dualboot.py` `4/4 PASS`）；只读离线复验现有 M3/M4 封存产物（`check-m3-standalone.py` `M3_STANDALONE_PREFLIGHT: PASS`，M4 Route 1/2 与 `ZizhanMenu.efi` SHA-256 全匹配）。 |
| **目标 3：公开 `README.md` 与 `README_EN.md` 里程碑大收敛** | `README.md`、`README_EN.md` | 从 `2026-12-11` 对齐至 `2026-12-16` `origin/main` 基线：严格区分 `DEVICE_VERIFIED` / `HOST_VERIFIED` / `PENDING_ATTENDED` / `PARKED`，准确纳入 Phase 72 60 分钟满贯长稳（`DU-785` `12/12`, `0/12` 红线）与 `53.64` 分钟连续 `<1 W` 真深睡纪录、`U-04 Tier 1` `9,983.94 MiB`、`1536 MiB` BO 池、`IMX766 IFE_0 WM24` 硬件出流 + `RAW10_XL` Metal SoftISP `16.75 ms < 20 ms`（`zizhan_cam_ife0=0` 默认关）、`DU-812` O-2 `dispext0` `5/5` 零残影耐久（`zizhan_outer_native=0` 默认关 / `=2` opt-in）、`DU-234`/`DU-173` 连拍双轨录像与多选删图及无密码软钥匙串锁屏边界、`M1 / PARK-01` 已签收、M4 双系统引导路线 2 纯内存 0 ms 直通 Android 与路线 1 就绪状态；零注水、零隐私泄露。 |

---

## 二、目标 1：Phase 73–82 全套用户态候选包离线预编与校验明细（未刷入设备）

所有 4 份受影响组件均以 `$ZIZHAN_SRC/wt-fix-cb-cm-wifi`（`bf324d3`）源码在独立离线目录 `$ZIZHAN_SRC/work/phase83-prebuild/` 编译、4K 签名并生成 `manifest.json`（`flashed_to_device=false`）：

| # | 组件 | 目标编译/签名参数 | 字节数 | 候选 SHA-256（前 12 位） | 现役机内基线对照与严格校验结论 |
| --- | --- | --- | ---: | --- | --- |
| 1 | `libpong-ui18.dylib` | `arm64-apple-ios18.0 -Os -fblocks -dynamiclib -Wall -Wextra -Werror -Wl,-no_fixup_chains` + `--pagesize 4096` | `590,880` | `0514d8ee655f` | `codesign --verify --strict` PASS；`page_size=4096`；`install_name=/pong/libpong-ui18.dylib`；`nm -gU` 3 导出符号与现役 `503b67836569` 100% **`ABI_EXPORTS_IDENTICAL`**；仅依赖系统框架 |
| 2 | `ZizhanAudio.driver` | `arm64-apple-ios18.0 -Os -fblocks -bundle -fvisibility=hidden -Wall -Wextra -Werror -Wl,-no_fixup_chains` + `--pagesize 4096` | `70,736` | `195dc4e53e87` | `codesign --verify --strict --deep` PASS；`page_size=4096`；`CFBundleIdentifier=org.unixnu.zizhan.audio`；`nm -gU`（`T _ZizhanAudio_Create`）、`Info.plist`、目录结构与依赖均与现役 `791ad167238d` 100% **`STRUCTURE_AND_EXPORTS_IDENTICAL`** |
| 3 | `init` | `arm64-apple-ios18.0 -Os -static -nostdlib -ffreestanding -Wall -Wextra -Werror -Wl,-e,_start -Wl,-pagezero_size,0x100000000 -Wl,-no_fixup_chains` + `--pagesize 4096 --entitlements userland/init-entitlements.plist` | `53,072` | `622e6ed1c7f6` | `codesign --verify --strict` PASS；`page_size=4096`；static freestanding（`0` dylib 依赖）；entitlements（`com.apple.private.bindfs-allow: true`）与现役 `9c4bdda9216f` 100% 一致 |
| 4 | `ZizhanInstaller.app`（及配套 `ZizhanBootstrap.app`） | `arm64-apple-ios18.0 -fobjc-arc -O2 -Wall -Wextra -Werror` + `--pagesize 4096` + 对应 entitlements | `162,800` | `ee2afa2da0d6`（`Bootstrap`: `663a46c6b1b7`） | `codesign --verify --strict --deep` PASS；`plutil -lint Info.plist` PASS；`page_size=4096`；15 项 `MobileInstallation`/`LaunchServices`/网络 entitlements 完整匹配 |

- **`os-trial-edit.py --dry-run` 全链路离线兼容验证**：执行 `os-trial-edit.py phase83-offline-dryrun-check --ui-prebuilt ... --audio-hal ... --init-prebuilt ... --dry-run` 返回 **`ok=true`**（`from_trial="fix-phase66-audit-v88-64g"`、`sealed_anchors_ok=true`、`injections_count=3`、`errors=[]`），未触碰 ADB、未挂载或改写任何镜像，机内现役 OS 窗口 `fix-phase66-audit-v88-64g`（`OS d8e0f8ff36e5`）保持 100% 原封不动。

---

## 三、目标 2：M3/M4 引导主机工具审计与封存产物复验结论

1. **`tools/zizhan/mac/check-m3-standalone.py` — 修复 3 处真实缺陷（`HOST_VERIFIED`，`m3-standalone-preflight.py` PASS）**：
   - **清单结构与越界校验加固**：在 `verify_m3_package()` 拒绝非 `dict` 清单与缺失子对象，严格校验 `output.sha256`/`inputs.stock_boot.sha256` 为合法 64 位十六进制 SHA-256（防止生成必败的紧急回退脚本），并对 `bootshim.bytes`、BootShim 符号偏移、`PONGFAT` 偏移与 `Android` 头偏移补齐边界检查，避免裸抛 `KeyError`/`struct.error`/`OSError`；
   - **`PONGFAT1` 头+载荷全量 SHA-256 闭环**：在原有流式 CRC32 单遍读取中同步累计 `pf_hdr + fat_payload` 的 SHA-256 与 `manifest["pongfat"]["sha256"]` 比对，补齐 `--no-sha` 模式下 `PONGFAT1` 4096 B 头部篡改盲区；
   - **`emit_scripts()` 密封锚点保护 + `shlex.quote` 防注入 + 原子写**：接入 `zizhan_boot_guards.validate_output_dir(out_dir)` 禁止覆盖 `m3-standalone-1129` 等密封锚点目录；对生成脚本中全部路径参数采用 `shlex.quote()` 消除含空格/`$`/反引号路径在回退刷机脚本中的 shell 注入风险；改为临时文件 + `chmod 0755` + `os.replace` 原子落盘。
2. **`tools/zizhan/mac/zizhan-esp-stage.py` — 修复 3 处真实缺陷（`HOST_VERIFIED`，`zizhan-esp-stage.py` `3/3 PASS`）**：
   - **TOML 字符串防注入与重复 `block_slice` 拒绝**：在 `render_unixnu_toml()` 与 `parse_block_slice_spec()` 新增 `_validate_toml_basic_string()`，拒绝 `title`/`boot_args`/`kernel_rel`/`partition`/`name` 中的反斜杠 `\`、引号 `"` 与控制字符，拒绝 `bool` 型 `timeout_s` 及重名 `block_slice`；
   - **先校验后落盘 + 原子暂存**：在 `stage_esp_tree()` 中拒绝 0 字节空内核并在创建目录或复制文件前完成 `render_unixnu_toml()` 校验，随后以临时文件 + `os.replace` 原子写入 `kernel.macho`、`kernel.macho.adt`、`unixnu.toml` 与 `esp-manifest.json`，杜绝异常留下半残 ESP 目录；
   - **`verify_esp_tree()` 完整性与路径穿越防护**：拒绝空或缺失必需 3 文件（`kernel.macho`/`kernel.macho.adt`/`unixnu.toml`）的清单（根治空 `"files": {}` 空过漏洞），并拒绝绝对路径、`..` 穿越、符号链接逃逸与畸形 `sha256`/`bytes` 元数据。
3. **现役 M3/M4 封存产物只读离线复验（零写入）**：
   - `check-m3-standalone.py --manifest $ZIZHAN_SRC/work/m3-standalone-1129/manifest.json`：**`M3_STANDALONE_PREFLIGHT: PASS`**（`pong-xnu-aprime.img` `ed20335e238d`、`stock_boot_b` `754e6bd04ab9`、`PONGFAT` CRC32 + SHA-256 全通过）；
   - M4 独立产物核验 PASS：Route 1 `m4-route1-recovery-rehearsal.img`（`1,904,640 B`, `8b82d0a33756`）、Route 2 `m4-route2-inverted-ram-test.img`（`52,842,496 B`, `6faa3dbb3c2f`）、`ZizhanMenu.efi`（`10,240 B`, `df2f13db7455`）SHA-256 与清单 100% 匹配。

---

## 四、目标 3 & 4：公开 README 收敛、全量主机门禁与下一步

- **公开文档收敛**：`README.md` 与 `README_EN.md` 已同步更新至 `2026-12-16` `origin/main` 基线，全面补齐 Phase 72 60 分钟满贯长稳与 `53.64` 分钟真深睡纪录、`IMX766 IFE_0 WM24` + `RAW10_XL` `16.75 ms`、`DU-812` O-2 `5/5` 零残影、`DU-234`/`DU-173`、M1 音频签收与 M4 双系统引导就绪状态，同时严守默认关闭开关说明与零隐私泄露边界。
- **全量主机门禁（全部实跑通过，零 `drivers/` 改动）**：
  - `m3-standalone-preflight.py`、`zizhan-esp-stage.py`（`3/3`）、`build-m4-dualboot.py`（`4/4`）；
  - `check-display-host.py --cc clang`、`check-wifi-host.py --shared <sheng>/drivers/Ath12kWifi --cc clang`、`check-daily-use-host.py`、`repo-hygiene.py`、`porting-record.py check --base origin/main`、隐私零泄露扫描、`os-trial-edit.py --dry-run` 及 `post-replug-orchestrator.py --preset v61-du176-default --dry-run`（`handoff_consistency`）全绿。
- **下一步**：
  1. 白天 **1× 物理重插** Mac Studio 前面板 USB-C 数据线；
  2. 重插后执行 `python3 tools/zizhan/mac/post-replug-orchestrator.py --preset v61-du176-default --run --confirm-replugged` 闭环 `DU-176` / `DU-334` / `DU-352`，或直接按 [待人工清单](HUMAN_CHECKLIST.md) 完成 `v59` 白天 5 分钟在场签收（`PARK-02` + `M4`）。
