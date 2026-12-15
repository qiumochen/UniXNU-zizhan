# 2026-12-15 Phase 71 `v59` O-2 `5/5` 零残影满贯、默认开零回归双波实测与白天在场签收套装就绪报告

- **时间**：2026-12-15 06:48 – 08:53（UTC+8）
- **源码与内核基线**：基于 `origin/main` `db7f785`（PR #8–#30 CI 全绿合入）；本阶段编出双 `defconfig` **`v59`** 内核（`JOBS=4`，0 新增警告）：
  - `zizhan_ipados18_gpu_defconfig`（`gpu-v59`）：`783e41b1688649d0f5adf5efed7a2ea85b15684fa79e5f3fcf6be6edff8dfa60`
  - `pong_ipados18_ci_defconfig`（`ci-v59`）：`a216c63c61497d2dbf61cfe964f082f488cdd0b610d8eea0c965c00ac0fa065c`
- **默认开关与机内 OS**：所有未终判实验开关继续保持默认关闭（`zizhan_outer_native=0`、`zizhan_cam_ife0=0`）；机内 OS 窗口维持 Wave 2 实机验真五件套 `fix-phase66-audit-v88-64g`（`OS d8e0f8ff36e5`、`libpong-ui18.dylib 503b6783`，本阶段零 OS 写入）。
- **物理连接与安全边界**：Mac 前面板 USB-C（内部 Apple USB Hub `ppps` Port 2），每波严格满足满 41 分钟冷静窗（`uptime_s >= 2460 s`、`batt_temp <= 36.0 ℃`、`clean_reboot_gate.verified=true`），**连续零拔插秒进 fastboot 推进至 `9/9`**（`kicks=0`）；全程 100% 静音无人引导（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`、`pong_autoreset=420`）、零物理 UFS 分区写入、零 `work/` 删除、六大密封锚点完整未动。

---

## 一、核心结论（严格区分 `DEVICE_VERIFIED` 与 `HOST_VERIFIED`）

1. **目标 1a（`DEVICE_VERIFIED`）：根治 O-2 多折黑边旧 `1:1-full` 残影，波次 1 `wave-phase71-v59-o2-soak` 达成 `5/5` 满贯全绿**：
   - **根因与修复**：此前在 `zizhan_outer_native==2` 下展开开盖会重置 `native_frames_presented=0`，再次合盖后 `dispext0` 首帧到达前的 200–400 ms 内 `zizhan_outer_native_suppress_legacy_blit(2, ..., 0)` 返回 `0`，致使 `cover_desktop_worker` 抢跑执行旧版 `1:1-full` HUD/blit，并与未持 `fb_draw_lock` 的 `native_outer_present_swap()` 首帧清黑发生竞态，在上下黑边留下永久旧图标残影。
   - **外科收敛（严守默认 `zizhan_outer_native=0` 零改动）**：在 [ZizhanOuterNativePlan.h](../../drivers/ArmDTPlatform/ZizhanOuterNativePlan.h) 将 `zizhan_outer_native_suppress_legacy_blit(2u, ...)` 改为无条件返回 `1`，新增 `zizhan_outer_native_o2_should_clear_black()`；在 [ZizhanOuterProbe.h](../../drivers/ArmDTPlatform/ZizhanOuterProbe.h) 以叶锁 `fb_draw_lock` 串行化 `native_outer_present_swap()` 与 `cover_desktop_worker` 清黑路径；补齐 [outer-native-o1.cpp](../../tools/zizhan/tests/outer-native-o1.cpp) 6 轮折合双向竞态 ASan/UBSan 单测（`HOST_VERIFIED`）。
   - **波次 1 实机铁证（`phase71-v59-o2-silent` `2a67b800`，`06:59–07:04 CST`，第 `8/8` 次零拔插 `2.771 s`）**：
     - **`o2_soak_verdict.ok=true`（5/5 全绿）**：`fold_5x_cycles_ok=true`、`folded_touch_viewport_ok=true`、`folded_apps_roundtrip_ok=true`（`Notes` `mean_abs_diff=16.534` + `Settings` `24.701` 中文清晰无撕裂）、`folded_deep_sleep_wake_ok=true`、`zero_regression_and_klog_doctor_ok=true`；
     - **零残影像素级 + klog 双铁证**：klog 中 `ZIZHAN_OUTER_DESKTOP: ACTIVE ... mode=1:1-full` 为 **`0`** 次、`mode=O-2` **`8`** 次、全部 8/8 段 `SUMMARY blits=0`；对全部 15/15 外屏 PNG（含第 1–5 轮折合外屏图）执行逐像素扫描，上下黑边 `top_margin_nz=0 (max=0)`、`bot_margin_nz=0 (max=0)`，且已逐张目视复核 0 残影；
     - **零回归与回程**：`hotplug=[1,0]×6`、`SetDisplayDevice=[2,1]×6`、`digital_out_mode_acks=6`、`dispext0_swap_max=120`、内屏 `zc_tag 142→1351`、`0` `backboardd` kill、`sb_execs=0`、`events=42/posted=42`、2× 合盖深睡唤醒全通、`health_rc=0`、`Crashes=0`、`klog-doctor 0/12` 红线（`1,345,449 B`），加固回程 **`22.209 s`** 一次拉回 Android（`kicks=0`），随后执行 1× 干净 `lan-rescue.py reboot` 进入 41 分钟冷静窗。

2. **目标 1b（文档与架构定案入库）：Carbon R9 停放结论脱敏归档 + 台账刷新**：
   - 将已验收的 Carbon R9 `22H374` 反汇编报告脱敏归档至 [2026-12-15-carbon-r9-o2-fullpanel-verdict.md](../research/2026-12-15-carbon-r9-o2-fullpanel-verdict.md)；
   - 同步刷新 [DAILY_USE_BACKLOG.md](DAILY_USE_BACKLOG.md) 与 [STATUS.md](STATUS.md)：将连续多次实机验真的 `DU-794..797` 由过时的 `BLOCKED` 更新为 **`DONE`**，将 `DU-812` 更新为 **`DEVICE_VERIFIED`** 并明确最终外屏架构——日常默认主力维持 `zizhan_outer_native=0`（`OUTER-04/05` `1:1-full` ~85% 有效屏占比、真 Retina 清晰度与完整触控/软键盘/锁屏），opt-in `zizhan_outer_native=2`（Carbon R8 `dispext0`）保留为原生第二屏（支持 `UIScreen.screens[1]` + `disableMirroring` 的视频/投屏 App 自动全屏无黑边），交互式满屏 `dispext0` 扩展桌面凭 22H374 反汇编证据诚实停放。

3. **目标 2（有界排因结论，不魔改私有框架）：Phase 70 Wave B `MobileSafari` 偶发 `SIGABRT` 精确符号化根因**：
   - 经只读 22H374 `dyld_shared_cache_arm64`（推断 slide `0x1d1fc000`）逐帧符号化 `wave-phase70-v58-default/klog-full.txt:8721–8728` 调用栈：
     - `#5 Foundation -[NSXPCConnection remoteObjectProxy] + 20`（`0x181620fc4`）
     - `#6 WebBookmarks ___44-[WBTabGroupSyncAgentProxy addSyncObserver:]_block_invoke + 252`（`0x213ee39d0`）
     - `#7..#14 libdispatch / libsystem_pthread`（后台串行队列）
   - 异常发生前 `30 ms` 正好出现 `failed lookup: name = com.apple.SafariBookmarksSyncAgent, requestor = MobileSafari[320], error = 3: No such process`（因 `PARK-07` iCloud 停放未启动 `SafariBookmarksSyncAgent`）。
   - **根因结论**：属 22H374 原厂 `WebBookmarks` 在 XPC Mach lookup 立即返回 `ESRCH` 触发连接失效清理时，与后台队列并发调用 `-[NSXPCConnection remoteObjectProxy]` 之间的偶发竞态，导致已释放的 `_remoteObjectInterface` 堆槽被 `_LSApplicationExtensionRecordEnumerator` 复用而抛出 `NSInvalidArgumentException`。该路径完全在原厂 `WebBookmarks`/`Foundation` 内，与内核、`ZizhanOuter*` 或 `libpong-ui18.dylib` 无关（且在本次 Wave 2 `v59` 中 `MobileSafari` 0 崩溃、`objc_uncaught_exc=0`）。按红线如实落档不侵入式魔改私有框架，不改动已稳定的机内五件套 `fix-phase66-audit-v88-64g`。

4. **目标 3（`DEVICE_VERIFIED` + `HOST_VERIFIED`）：波次 2 `v59` 默认开 `18/18` 满贯零回归 + 刷新 3 份 `v59` 白天在场签收套装**：
   - **波次 2 实机铁证（`wave-phase71-v59-default`，`phase71-v59-default-silent` `db40e393`，`08:48–08:53 CST`，第 `9/9` 次零拔插 `2.785 s`）**：
     - **`daily_combo_verdict.ok=true`（`18/18` 有效截图全绿）**：`DU-795` 6/6、`DU-794` Safari B 站 + 2× 深睡唤醒 3/3（`915.9 KB` / `978.6 KB`）、`DU-796` 5 款中文 App 5/5、`DU-797` 5× 折叠/展开 4/4；
     - **全指标零回归**：`health_rc=0`（`verdict=PASS`, `ui_core=0`, `sb_execs=0`, `zc_tag=2857`）、`klog-doctor` **`overall_verdict=PASS` / `0/12` 红线**（`2,015,948 B`, `objc_uncaught_exc=0`）、`OBS-01` 背光 `saved=2047` + `wake-120hz sent=9 rc=0` + `fence_saved=309`（`>=48`, `frames=2752`, `fence/latch_timeouts=0`）、BO 池 **`1536 MiB in use 743 peak 960 fell back +0`**、`Wi-Fi DHCP direct_fast 2715 ms`（`rx_frames=9692`, `error_lines=0`）；
     - **回程与最终待命**：加固回程 `22.661 s` 一次拉回 Android（fastboot `19.774 s`, `kicks=0`, `boot_b.stock.img 4.829 s`）；随后于 `08:53:30 CST` 执行 1× 干净 `lan-rescue.py reboot`，手机停在 cool idle 原厂 Android 待命准备白天签收。
   - **5 份 `v59` 镜像（2 静音 + 3 白天在场签收）门禁全通（`HOST_VERIFIED`）**：详见下表及 [待人工清单](HUMAN_CHECKLIST.md)。

---

## 二、波次 1 与波次 2 实机指标总览

| 维度 | 波次 1：`wave-phase71-v59-o2-soak`（`zizhan_outer_native=2`） | 波次 2：`wave-phase71-v59-default`（默认全关零回归） |
| --- | --- | --- |
| 静音镜像 & SHA-256 | `phase71-v59-o2-silent` (`2a67b80078de…`, `962 B`, ADT `642,336 B`) | `phase71-v59-default-silent` (`db40e393ac17…`, `962 B`, ADT `642,312 B`) |
| 41m 冷静窗 & 零拔插 | `uptime_s=5890 s`, `26.3 ℃`, `2.771 s`, `kicks=0`（连续 **`8/8`**） | `uptime_s=6176 s`, `26.2 ℃`, `2.785 s`, `kicks=0`（连续 **`9/9`**） |
| 核心功能验收 | **5/5 全绿**：5×折合(`zc_tag 142→1351`) + 触控(`42/42`, diff `18.808`) + `Notes`/`Settings` 往返(`16.534`/`24.701`) + 2×深睡唤醒 | **`18/18` 截图全绿**：`DU-795` 6/6 + `DU-794` Safari/2×深睡 3/3 + `DU-796` 5中文 App 5/5 + `DU-797` 5×折合 4/4 |
| 专项验证指标 | `mode=1:1-full: 0` / `mode=O-2: 8` / `blits=0`；**15/15 外屏 PNG 上下黑边 `0` 非黑像素** | `OBS-01 saved=2047` / `fence_saved=309`；`BO 池 1536 MiB peak 960 fell back +0`；`Wi-Fi DHCP direct_fast 2715 ms` |
| 健康与红线 | `health_rc=0`, `Crashes=0`, `klog-doctor 0/12`（`1,345,449 B`） | `health_rc=0`, `ui_core=0`, `klog-doctor 0/12`（`2,015,948 B`, `objc_uncaught_exc=0`） |
| 回程与收尾 | fastboot `18.89 s` (`kicks=0`) → Android **`22.209 s`** + 1× 干净重启 | fastboot `19.774 s` (`kicks=0`) → Android **`22.661 s`** + 1× 干净重启（cool idle 待命） |

---

## 三、`v59` 离线无定时白天在场签收套装（`HOST_VERIFIED`，严禁无人引导）

三份在场包均显式写入 `pong_autoreset=0`、`cmdline=960 B <= 1020 B`、`ADT > 642 KB`，并逐一通过 `daily-use-regression.py --mode daily --dry-run` 强制拒绝门禁（**`rc=2`**）：

| 镜像目录 | 定位 | 附加开关 | SHA-256 | ADT / cmdline |
| --- | --- | --- | --- | --- |
| `$ZIZHAN_SRC/out/next-fix-1215-v59-attended` | 白天主力默认基线 | 无（`zizhan_outer_native=0`, `zizhan_cam_ife0=0`） | `091c08673acb0a5e346e10aa9928e9c69802509d21dfe09d7464a3dc9d5906f1` | `642,236 B` / `960 B` |
| `$ZIZHAN_SRC/out/next-fix-1215-v59-cam-attended` | 白天 3 分钟 `PARK-02 / OBS-11` 亮场主摄签收 | `zizhan_cam_ife0=1` | `eaa7c058ba144a04972c8861cdaff2c27021bac6b57bf9e2ac1d1f00a7638a14` | `642,256 B` / `960 B` |
| `$ZIZHAN_SRC/out/next-fix-1215-v59-o2-attended` | 白天可选体验零残影 O-2 原生第二屏 | `zizhan_outer_native=2` | `cd0db999515c47291a3fdc8f3bd5fa7e8024e552342217074f5c730e58df9030` | `642,260 B` / `960 B` |

---

## 四、主机回归与发布门禁（`HOST_VERIFIED`）

- 双 `defconfig` `v59`（`JOBS=4`，0 新增警告）：`zizhan_ipados18_gpu_defconfig`（`783e41b1`）与 `pong_ipados18_ci_defconfig`（`a216c63c`）；
- `python3 tools/zizhan/mac/check-display-host.py --cc clang`：**PASS**（含 `outer-native-o1` 6 轮折合双向竞态 ASan/UBSan + `fb_draw_lock` 源码契约）；
- `python3 tools/zizhan/tests/xnu-patch-format.py`：**PASS**（15/15）；
- `python3 tools/zizhan/mac/check-wifi-host.py --shared $ZIZHAN_SRC/sheng/drivers/Ath12kWifi`：**PASS**；
- `python3 tools/zizhan/mac/check-daily-use-host.py`：**PASS**（含 5/5 INFRA-APP 套件）；
- `repo-hygiene.py` & `porting-record.py check --base origin/main`：**PASS**。
