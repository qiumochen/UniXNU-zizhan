# 2026-12-15 Phase 69 Carbon R8 `DU-812` O-2 `dispext0` 首次实机原生出帧验真报告（`phase69-v58-o2-silent`）

- **时间**：2026-12-15 01:30:59 – 01:33:40（UTC+8）
- **源码与内核基线**：`origin/main` `aba913d`（PR #28 合入 Carbon R8 补丁与 Phase 69 回程加固）、`v58` 双 `defconfig` 内核（GPU `12d53f7c` / CI `aa202bb3`，0 新增告警）、100% 静音镜像 `out/phase69-v58-o2-silent`（`4f7d756c`，`cmdline=962 B`，`pong_autoreset=420`，`zizhan_outer_native=2`）；机内 OS 窗口维持 Wave 2 实机验真五件套 `fix-phase66-audit-v88-64g`（`OS d8e0f8ff36e5`、`libpong-ui18.dylib 503b6783`）。
- **物理连接与安全边界**：Mac 前面板 USB-C（内部 Apple USB Hub `ppps` Port 2），满 41m 冷静窗（`uptime_s=2511 s`，`batt_temp=26.6 ℃`，`clean_reboot_gate.verified=true`），零拔插连续 **`4/4`** 秒进 fastboot（`usb_attach_rc=0`，`kicks=0`，`fastboot boot=2.800 s`）；全程 100% 静音无人值守（`zizhan_pulse_dry=1 zizhan_haptics_dry=1`）、零物理 UFS 分区写入、六大密封锚点完整未动；**`zizhan_outer_native=0` 继续保持默认关闭**。

---

## 一、一句话结论

**🏆 Carbon R8 `DU-812` O-2 `dispext0` 首次实机打通 22H374 原生出帧全链路（`DEVICE_VERIFIED`）！**

`phase69-v58-o2-silent` 在零用户态改动的前提下，100% 印证了 Carbon R8 对 `22H374 QuartzCore` 的二进制反汇编定位：副屏 `dispext0` 发布 `1080×2520 @ 60 Hz, EOTF=0` 后，首次通过 `0x184616cd8`（`SignalType==2` SDR Gamma）与 `0x18451dfb4`（`<= 60.5f` 模式优选）门槛，触发 `backboardd[43]` 完整执行 `hotplug connected=1 -> RequestPowerChange(1) -> SetDisplayDevice(idx=2) -> SetDigitalOutMode(external-0: 1,1 -> 1080x2520) -> SwapBegin/SwapEnd #1..#8 -> ZIZHAN_OUTER_NATIVE frame #1..#4` 居中克隆原生呈现（`dst={0,781,1080,958}`），同时保持主屏 `disp0`（`2160×1916 @ 120 Hz`）全程零抢占、零 `backboardd` kill、零崩溃、零红线（`0/12`），且折叠 5s 驻留、电源键熄屏唤醒与开盖回内屏全流程一次全绿；Phase 69 加固后的回程编排（`return_to_android_from_ios()`）也在 `18.88 s` 检出 fastboot（`kicks=0`）并在 `22.528 s` 干净拉回原生 Android。

---

## 二、逐项实机遥测与判据（`wave-phase69-v58-o2`）

| 检查项 | 2026-12-14 Wave 1（Carbon R7 `v56`） | 2026-12-15 Phase 69（Carbon R8 `v58`） | 判定 |
| --- | --- | --- | --- |
| 41m 冷静窗 & `usb-attach` | `2462 s`, `25.6 ℃`, `2.776 s`, `kicks=0` | **`2511 s`, `26.6 ℃`, `2.800 s`, `kicks=0`**（连续 `4/4` 零拔插） | **PASS** |
| `dispext0` 注册与发布模式 | `1080×2520 @ 120 Hz` (`EOTF=1`) | **`1080×2520 @ 60 Hz ID=1 EOTF=0`**, `id=2` | **PASS** |
| `dispext0_clients` | `["backboardd[43]"]` | **`["backboardd[43]"]`** | **PASS** |
| `hotplug` 序列 | `[1, 0]` | **`[1, 0]`**（`result=0x0`，零 `backboardd` kill） | **PASS** |
| `set_display_device_indices` / `idx2` | `[1, 1]` / `false`（卡死） | **`[2, 1]` / `true`**（首次突破 `idx=2`！） | **PASS** |
| `digital_out_mode_acks` / `external0_seen` | `0` / `false` | **`1` / `true`**（`external-0: 1,1 -> 1080x2520`） | **PASS** |
| `dispext0_swap_max` / `presenting_frames` | `0` / `false` | **`8` / `true`**（首次原生出帧！） | **PASS** |
| `native_frame_max` / `swap_dest_rects` | `0` / `[]` | **`4`** / **`["{0,781,1080,958}"]`**（`1080×958 stride=4352`） | **PASS** |
| `centered_clone_dest_seen` / `full_panel_dest_seen` | `false` / `false` | **`true`** / `false`（`BKTVOutController` 居中克隆） | **PASS（居中克隆）** |
| `o3_backboardd_kills` / `sb_execs` | `0` / `0` | **`0` / `0`** | **PASS** |
| `legacy_clock_flashes` / `stray_sleep_bounces` | `0` / `0` | **`0` / `0`** | **PASS** |
| `wifi_disconnect_count` / DHCP | `0` | **`0`**（DHCP `2688 ms`, RX `2624` 帧） | **PASS** |
| `o2_verdict.ok`（6/6 安全项） | `true`（仅安全项） | **`true`（6/6 安全项 + `dispext0_presenting_frames=true`）** | **PASS** |
| 内屏 `inner_pwr` / `zc_tag` 推进 | `1` / `144 -> 911` | **`1` / `129 -> 353 -> 369 -> 498 -> 512`**（开盖秒回内屏） | **PASS** |
| `health_rc` / `Crashes` / `klog-doctor` | `1`（旧版 `analyticsd` 误判）/ `0` | **`0` (`verdict=PASS`) / `0` / `0/12` 红线**（`1,319,415 B`） | **PASS** |
| 回程拉回 Android（Phase 69 加固） | `true` (`22.608 s`) | **`true`**（`return_reboot_attempts=1`, fastboot `18.88 s`, `kicks=0`, Android **`22.528 s`**） | **PASS** |

---

## 三、关键内核时序与视觉证据

### 1. 内核精确建链与生命周期时序（`klog-o2.txt`, `1,319,415 B`, `0/12` 红线）
1. **启动与注册**：`O-2 dispext0 TimingElement published (1080x2520 @ 60 Hz ID=1 EOTF=0)` → `O-2 secondary dispext0 registered (1080x2520 @ 60 Hz, id=2)` → `backboardd[43]` 打开 `dispext0` UserClient。
2. **热插拔原生建链出帧**：`O-2 dispext0 hotplug connected=1`（`result=0x0`）→ `RequestPowerChange(in0=0x1)` → **`SetDisplayDevice idx=2`** → **`SetDigitalOutMode ack (external-0: 1,1 -> 1080x2520)`** → 连续提交 `O-2 dispext0 swap #1..#8 1080x958 stride=4352 src=0,0 1080x958 dst=0,781 1080x958 outerFn=1` → 驱动回调 `ZIZHAN_OUTER_NATIVE: frame #1..#4 1080x958 stride=4352 dst=0,781 1080x958 rows=958 scale_q8=144`。
3. **合盖电源键深睡唤醒**：`ZIZHAN_OUTER_FOLD: cover->blank reason=power-key-off prev_view=3 prev_display=1 slept=1 end_display=0` → `O-2 dispext0 RequestPowerChange(in0=0x0)` → `toggle clock->desktop view=3 prev_display=0 woke=1` → `ZIZHAN_OUTER_DESKTOP: ACTIVE viewport=1080x2520@native mode=O-2 pill=0` → `O-2 dispext0 RequestPowerChange(in0=0x1)`。
4. **开盖优雅回退内屏**：`O-2 dispext0 hotplug connected=0` → `ZIZHAN_OUTER_FOLD: open black misr=ad495edf` → `SetDisplayDevice idx=1` → `RequestPowerChange(in0=0x0)` → 内屏 `disp0` 恢复持续 120 Hz 呈现（`zc_tag=512`，`0` 丢帧超时）。

### 2. 视觉截图核验（5/5 有效非黑 PNG）
- `01-o2-home.png`（`155.1 KB`）、`02-o2-after-hotplug.png`（`155.8 KB`）、`04-o2-unfolded-inner.png`（`155.2 KB`）：主屏 `2160×1916` 桌面全程清晰存活，开盖后时钟秒针继续走动，无黑屏或 respring。
- `03-o2-folded-outer.png`（`56.1 KB`）、`03b-o2-folded-after-power-wake.png`（`56.3 KB`）：外屏 `1080×2520` 中央精准居中渲染 `1080×958` 完整桌面（`dst={0,781,1080,958}`），色彩与字体锐利、零撕裂、零图标重叠，且电源键熄屏唤醒前后时钟秒针明显向前走动，验证原生帧持续刷新。

---

## 四、客观边界与后续决策点（不擅自更改默认开关）

1. **当前行为边界**：
   - `zizhan_outer_native=0` 保持默认关闭不变，本次仅在 opt-in `zizhan_outer_native=2` 上完成首次原生出帧突破；
   - 当前原生出帧走 `BKTVOutController` 居中克隆路径（`centered_clone_dest_seen=true`：`1080×958 @ y=781`，上下留黑），而非 `1080×2520` 全屏独立竖屏扩展（`full_panel_dest_seen=false`）；
   - 热插拔测试顺序中 `sysctl kern.zizhan_outer_mode 2` 先于 `fold closed` 触发，致使 `swap #1..#7` 落在外屏上电前，合盖瞬间可见 1 次旧版 `mode=1:1-full`（`blits=1`）随后切换原生 `frame #1..#4`，电源键唤醒后直接进入 `mode=O-2`。
2. **后续可选方向（交监工拍板）**：
   - 若满足当前零用户态侵入的居中原生克隆架构，可进入在场手感/触控验收（`PARK-02` 期间顺带体验）；
   - 若期望 `dispext0` 原生满屏 `1080×2520`（无上下黑边）及外屏独立触控路由优化，可再立项 Carbon R9 评估 `WindowServer` / Stage Manager 外接屏扩展模式。
