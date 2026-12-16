# UniXNU-zizhan

[简体中文](README.md) | **English**

A [UniXNU](https://github.com/UniXNU/UniXNU) format 2 device repository for the Xiaomi MIX Fold 2 (zizhan, Qualcomm SM8475). It targets **iPadOS 18.7.10 (22H374)** with Darwin 24.6.0 / XNU 11417.140.69, using iPad7,11 (J171AP) as the system restore input and **iPad7,12** as the default ADT runtime identity.

This repository is derived from [UniXNU-pong](https://github.com/Chengdong-Yu/UniXNU-pong) for the Nothing Phone (2) and keeps its full history. Both phones use the SM8475, so the SoC layer, the PongPlatform24 component and most drivers are reused. The zizhan changes are the commits after pong `64ddf28`.

- Firmware: [uefi-zizhan](https://github.com/qiumochen/uefi-zizhan) (uefi-pong plus `Platforms/Xiaomi/zizhanPkg`)
- User capability & readiness docs (Chinese): [docs/FEATURES.zh.md](docs/FEATURES.zh.md) · [Daily-Use Readiness Summary](docs/DAILY-USE-READINESS-SUMMARY.zh.md) · [100-App Compatibility Matrix](docs/APP-COMPAT-MATRIX.zh.md) · [Sideload Troubleshooting](docs/SIDELOAD-COMPAT-TROUBLESHOOTING.zh.md) · [Compatibility Fixes Index](docs/COMPAT-FIXES-INDEX.zh.md)
- Current ledger (Chinese): [docs/progress/STATUS.md](docs/progress/STATUS.md) · [Daily-Use Backlog](docs/progress/DAILY_USE_BACKLOG.md)
- Structured porting record: [porting.toml](porting.toml)
- Development notes (Chinese): [docs/progress/](docs/progress/), dated, with each run's configuration, result and root cause

![iPadOS home screen on the inner panel](docs/evidence/2026-10-30-u3-ipados-homescreen.jpg)

## Status (as of 2026-12-16)

> Evidence levels strictly distinguish **`DEVICE_VERIFIED`** (tested on real hardware), **`HOST_VERIFIED`** (offline build/unit tests only), **`PENDING_ATTENDED`** (awaiting in-person sign-off), and **`PARKED`** (bounded hardware/platform limitation). All unfinalized experimental switches remain default OFF (`zizhan_outer_native=0`, `zizhan_cam_ife0=0`).

| Area | State |
| --- | --- |
| Boot / dual-boot | `fastboot boot` of UEFI -> UniXNU menu (`iPadOS 18 (zizhan)` by default) -> DarwinBoot24 -> XNU (`~6 s` `SpringBoard` cold boot, `DEVICE_VERIFIED`). **No partition is written**; every run returns to Android. `ci_boot_ufs.sh` packs board runtime switches into `/chosen zizhan-boot-args` to keep the DarwinBoot command line below 1020 bytes. **M4 dual-boot menu**: Route 2 inverted `BootShimInverted` passed in-RAM `fastboot boot` rehearsal with **0 ms default handoff to stock Android** (`21.54 s` `boot_completed=1`, `DEVICE_VERIFIED`); Route 1 `recovery_b` 1.82 MiB minimal UEFI shell + `ZizhanMenu.efi` GOP card menu + `zizhan-esp-stage.py` UFS ESP toolchain and M3 preflight (`check-m3-standalone.py`) are `HOST_VERIFIED`, with physical partition flashing kept **`PENDING_ATTENDED`** |
| CPU / memory | 8 cores (4xA510, 3xA710, 1xX2) as an AMP machine with zizhan frequency caps (2.02 / 2.75 / 3.00 GHz), UI threads prefer the X2, and DEVELOPMENT sched-hygiene / UPL debug hot paths are disabled by default (patch 0045, cutting SpringBoard runnable wait by 32.7%); **`U-04 Tier 1` (5 banks / `9,983.94 MiB` managed RAM)** is enabled by default with zero extra args (`DEVICE_VERIFIED`), alongside opt-in `Tier 2` (`zizhan_mem_tier=2`, 11 banks / `10,207.94 MiB`, heavy multi-app residency in progress) |
| Storage / apps | Supports non-destructive contiguous root files in Android `/data` (retaining the 19.4 GiB rollback root alongside an expanded **64 GiB root / 48 GiB Data** volume). Fixes APFS root-mount deadlock (0006), `minisandbox` extension tokens (0040), 3P container `PINNED_SOFT` IPC guard policy (0055), and Keychain wildcard/persistent-ref/`agrp` isolation & AppGroup sandbox fallback; ships **`ZizhanInstaller` v2** (`:8088` streaming sideloader with 4K re-signing, XML+DER entitlement preservation, nested `.framework` `cd_ident`/macro sanitization, and live-verified same-boot self-upgrade reload); **18/18 stock system apps** PASS; `ZizhanCompatSuite` achieves **`fullsmoke 9/9 ALL-GREEN`** on silicon; **100-app third-party matrix achieves `100/100` installed on silicon and `90` visually rendered PASS** (incl. Safari & native Bilibili fullscreen color+audio playback and 5/5 major Chinese apps); **stock `Camera.app` 11x burst + dual-track `.mov` video capture and `Photos.app` multi-select deletion are `DEVICE_VERIFIED`** (`DU-234`/`DU-173`), with the Recently Deleted passcode lock / Use Passcode switch bounce documented as a no-passcode software keybag (`LocalAuthentication`) boundary |
| Display / cover | 2160x1916 inner panel at **steady 120 Hz** by default (`pong_vrr=0` avoids L18 OLED refresh-switch color shift; `pong_vrr=1` remains opt-in `120 <-> 60 Hz`), DPU zero-copy scanout, real L18 DCS brightness + ALS auto-brightness, and 4-way (`0/90/180/270` deg) zero-copy rotation. **Cover display architecture finalized**: default `zizhan_outer_native=0` (cover clock & `1:1` full-height cover desktop with ST FTM5 touch, user-signed `DEVICE_VERIFIED`); opt-in **`zizhan_outer_native=2` (O-2 native second display `dispext0` `1080x2520 @ 60 Hz` centered viewport)** passed **`5/5` fold/unfold + touch + cover sleep/wake zero-ghosting soak** (`DU-812` `DEVICE_VERIFIED`); O-3 (`=3`) retired (`PARKED`) |
| Touch / input | Inner ST FTS over GPIO bit-banged SPI: tapping, scrolling, multi-touch gestures, and native CJK/English/Emoji keyboards & clipboard work on `iPad7,12`; touch scan quiesces and SPMI button polling relaxes while screen is off (0042); physical volume keys have single-step pacing (0044) |
| GPU / VPU | Adreno 730 with Turnip and metal2vulkan, **`1536 MiB` BO pool** (262,144 VM spans, zero OOM) with 26 disjoint client VA windows (512 MiB for WebKit GPU, 256 MiB `KindHeavy` slot for `Photos`; dual `256 MiB` `Photos`+`Maps` concurrent windows `HOST_VERIFIED` pending live recheck), ASTC and global third-party Metal (`pong_metal_global=1`) enabled by default; fills `MTLDevice` `limits`/`architecture`/`recommendedMaxWorkingSetSize` and relaxes 1D `MiniIOSurface` linear width (XNU `0057`); **`VPU-05` (SM8475 Iris2) 1080p H.264/HEVC `VideoToolbox` zero-copy hardware video decode** enabled by default (`DEVICE_VERIFIED`, `>1920x1088` or 10-bit falls back cleanly to software); `VPU-ENC` hardware encode is `PARKED` (`DU-30`, SM8475 EL2 SError) |
| Battery / sleep / thermal | ADSP + PMIC GLINK reports dual-cell voltage, SOH, cycle count and Watts (`zizhan_chg_ma=1500` default). **Sub-1 W deep platform sleep + PMRD cancel-sleep race fix (0053) + boot DHCP sleep guard**: **Phase 72 60-minute default-profile full soak passed `12/12` rounds (`DU-785` `DONE`, `3,609 s`, `0` crashes, `0/12` redlines, `1536 MiB` BO pool peak `1261 MiB` zero fallback, TSENS peak CPU `57.6 C` / GPU `58.4 C` zero throttling)** and set a **`53.64`-minute (`3,218 s`) continuous `<1 W` true deep-sleep record with zero spurious wakes (`100% -> 100%`, `DEVICE_VERIFIED`)**, alongside two-bank TSENS step-throttling and `Asia/Shanghai` default timezone |
| Audio / mic / haptics | Enables CoreAudio `ZizhanAudio.driver` HAL by default when local CS35L41 blobs are present (AudioReach + dual CS35L41 `400 kHz` burst bring-up + top `0x40` earpiece VoiceChat routing + WCD9385 physical AMIC1 capture) plus PM8350B X-axis linear motor haptics, **signed off in person on 2026-12-12 (`M1 / PARK-01` `DONE`)**; unattended boots stay silent/dry (`zizhan_pulse_dry=1 zizhan_haptics_dry=1`), while `ZIZHAN_USER_PRESENT=yes` enables speaker output and haptics |
| Wi-Fi | Enabled by default alongside GPU. Native Settings join, saved credentials, WPA2/DHCP (`2.45-2.84 s direct`) / HTTPS (`18.39 Mbps`), dual-stack/WebSocket, airplane-mode toggles, and retention across 60-minute soak and deep platform sleep/wake cycles pass (`DEVICE_VERIFIED`) |
| Bluetooth | Enabled by default at **3 Mbps** (`552 ms` rampatch download on QCA6490 SE20 UART + `VIRT` H4 bridge + `/pong/bt.dylib` + persistent `/private/var/MobileBluetooth` pairing directories + IBS backoff). Settings scans nearby devices; manual pairing and audio remain `PENDING_ATTENDED` |
| Sensors | Enables the SLPI 7-sensor DSP by default when `sensors-fs.bin` is present (`zizhan_slpi=4`: accel/gyro 4-way rotation, mag, baro, ALS auto-brightness, cover proximity pocket guard and `hinge_angle` fold follow), quiescing streams on screen-off and resuming on wake (`DEVICE_VERIFIED`) |
| Camera / GNSS / cellular | Stock `Camera.app` and third-party `AVCaptureSession` both work (`DEVICE_VERIFIED`): **`IMX766` main camera `IFE_0 WM24` hardware streaming is `DEVICE_VERIFIED` (`DU-14`: `2048x1536` C-PHY lock + `DW9800V` 2-stage AF + `RAW10_XL` Metal SoftISP `buf2` median `16.75 ms < 20 ms`, `562/562` zero fallback)**, kept **`zizhan_cam_ife0=0` default OFF** (falling back to `OV13B10`) pending daytime bright-scene image quality sign-off (`PARK-02 / OBS-11` `PENDING_ATTENDED`); 3-camera switching, 11x burst photo capture, and rear `1x` / front `IMX596` zero-VPU dual-track MJPEG+LPCM `.mov` video recording into `Photos.app` are `DEVICE_VERIFIED` (`DU-234`/`DU-173`). MPSS stays offline (cellular `PARKED`); opt-in `zizhan_gnss=2` stays default OFF (outdoor fix `PENDING_ATTENDED`) |

## Hardware differences from Pong

| | Pong | zizhan |
| --- | --- | --- |
| Inner panel | 1080x2412 | 2160x1916 command-mode DSC, 60/120 Hz (plus a 1080x2520 outer panel) |
| Touch | Goodix Berlin-D | Inner ST FTS (`fts-pri` on SPI0; SE4 is GSI-only), outer ST FTM5 (`fts-sec` on SPI2) |
| Second DRAM range | 0xf1400000 + 0xec00000 | 0xf4600000 + 0xba00000 |
| ADSP carveout | 0x85700000 + 0x2800000 | 0x9fd00000 + 0x3100000 |
| Battery property IDs | QTI standard | Xiaomi: shifted by one after 12 |
| Amplifiers | 2xTFA9873 | 2xCS35L41 |

## Build

The build host is an Apple silicon Mac with full Xcode, Homebrew llvm@18, lld, dtc and Python 3.12. The pipeline actually used is in [`tools/zizhan/mac/`](tools/zizhan/mac/); every script finds its work directory through `ZIZHAN_SRC` (default `~/zizhan`):

```text
$ZIZHAN_SRC/
  UniXNU-zizhan/   this repository
  uefi-zizhan/     firmware repository (with submodules)
  UniXNU-pin/      UniXNU 0fc0fc1f9ddd0fbd4787738afef38667df5e0a95 (fetched by the scripts)
  sheng/           UniXNU-sheng 08cde20 (fetched by ci_prep.sh)
  work/  out/  logs/  venv/
```

| Step | Script |
| --- | --- |
| Firmware FD and UEFI boot image | `build_fw.sh`, `build_bootimg.py` -> `out/zizhan-uefi.img` |
| Dependencies (sheng, Apple OSS sources, DarwinBoot24) | `ci_prep.sh` |
| Kernel | `DEFCONFIG=zizhan_ipados18_gpu_defconfig ci_kernel.sh` |
| Userland and root image install | `userland/build-ipados18.py` (see [migration/ipados18](migration/ipados18/README.zh.md)), `os-trial-edit.py`, `install_pinned.py` |
| Boot image | `PROFILE=zizhan_ipados18_gpu ci_boot_ufs.sh NAME <root image 4K block>` |
| One unattended device run | `zround.sh` / `cycle.sh IMG RUN`: boot -> watchdog reset to fastboot -> RamoopsDump to logfs -> back in Android, log fetched |
| Partial refresh | `metal-refresh.sh`, `ui-refresh.sh`, `fw-refresh.sh` (rewrite only the OS window of the root image) |
| Diagnostics | `zlog.py`, `zoom-cadence.py`, `gsym.py` / `dscsym.py`, `settings-ui.py` |

Local development builds both the reduced CI configuration and the full device configuration; GitHub Actions supplements those checks:

| Workflow | Trigger |
| --- | --- |
| `Porting record` | Runs on every push and PR to validate structure and changed-area coverage, including documentation-only commits. |
| Display, Wi-Fi and daily-use host regressions | Run automatically when relevant sources, tests, workflows or shared inputs change (or manually); skipped on documentation-only commits. |
| `zizhan macOS build` | Manual `workflow_dispatch` (`task=kernel` or `task=disk-probe`). Default cloud kernel builds disable Wi-Fi, Adreno and backlight and do not replace full local builds or hardware checks. |

The upstream catalog lists this repository. Unified `scripts/package.sh` and the 22H374 defconfig mapping are present; full package-action adoption awaits upstream Darwin24/UFS release support ([packaging follow-up](docs/progress/2026-11-06-boot-release-followup.md#release-01)).

## Private inputs

The repository holds source, patches, configuration and scripts only. Prepare these locally and **do not commit them**:

- Apple's 22H374 restore and the components extracted from it ([proprietary-files.txt](proprietary-files.txt));
- the phone's own firmware and board files: Adreno 730 `a730_sqe.fw`, `gmu_gen70000.bin`, `a730_zap.*`; ADSP / SLPI / MPSS images (merged by `tools/zizhan/mdt2mbn.py`) and sensor calibration seeds (`tools/zizhan/mac/sensors-fs-pack.py`);
- userland images, the root image and partition backups.

## Risks

- Back up every partition first. The default flow only uses `fastboot boot` and keeps the root in a contiguous file on `/data`, but it needs an unlocked bootloader and root.
- The daily profile enables two-bank TSENS step-throttling by default (CPU 90 C / GPU 85 C). Disabling it with `zizhan_daily=0` or running sustained stress rounds still heats the phone; `cycle.sh` waits for the battery to cool before starting the next run.

## Credits and license

- [UniXNU](https://github.com/UniXNU/UniXNU) and its components;
- [UniXNU-pong](https://github.com/Chengdong-Yu/UniXNU-pong) and [uefi-pong](https://github.com/Chengdong-Yu/uefi-pong) by Chengdong-Yu, the base of this port;
- [UniXNU-sheng](https://github.com/UniXNU/UniXNU-sheng), the reference for the battery protocol, reset and timeout settings.

Device-level code is BSD-2-Clause-Patent ([LICENSE](LICENSE)). Imported components keep their own licenses and SPDX identifiers; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This project is not affiliated with Apple, Xiaomi or Nothing.
