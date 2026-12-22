#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 88 100%-silent full-feature delivery regression wave runner.

Hardened against all four Carbon Delivery Gate #2 blocking classes (B1-B4) in one
bounded 100%-silent boot (`pong_autoreset=420`, `zizhan_pulse_dry=1`,
`zizhan_haptics_dry=1`, `zizhan_debugd=1`; supports both default `zizhan_cam_ife0=0`
and camera gate `zizhan_cam_ife0=1` silent images; NEVER contains Control Center
coordinates because OBS-15/OBS-16 are owned exclusively by `run-wave-obs15-16.py`):

  1. Orientation calibration (`wori=1` via `/api/input?op=accel` while calibrated
     `--from-shot-scale 2` taps run, restored to `state=auto` before fold/sleep)
     and incremental `X-Zizhan-Next-Seq` klog stitching (`klog-boot-early.txt` +
     full un-wrapped `klog-delivery-gate.txt`) so `PRM 42` is never lost to 2 MiB
     ring wrap and every pillar is audited on its own exact klog slice.
  2. 18/18 stock + daily/Chinese app launch & non-black verification (`kumone`
     fixed to `bundle:sb.moe.kumone`, `>=6.0s` cold-launch dwell for heavy
     apps, adjacent cross-app diff + `UIKitApplication:<bundle>` spawn check,
     plus deterministic pixel-verified SpringBoard alert detection & dismissal).
  3. Real Safari Bilibili video playback (`OBS-13`): `12.0s` page load, alert
     clearance before player tap `(340, 450)`, central video-canvas ROI excluding
     top/bottom control bars with strict 2-consecutive-pair motion (`t1->t2` AND
     `t2->t3`), and stage-sliced WebKit/VPU + `ZIZHAN_AUDIO_DAEMON` non-zero PCM.
  4. Real native Bilibili App (`OBS-14`): `>=12.0s` cold launch + Splash-exit
     feed-readiness check, alert clearance before card tap `(200, 300)` and on
     player entry, central video-canvas ROI 2-consecutive-pair motion, and
     stage-sliced `ZIZHAN_AUDIO_SESSION` / `ZIZHAN_BILI_AUDIO` + stereo PCM.
  5. Stock `Camera.app` -> shutter `(540, 904)` -> stage-sliced new `PHOTO_EXIF`
     + thumbnail ROI update -> tap `(441, 904)` -> `Photos.app` (`>=6.5s` dwell,
     `OBS-12`) with pre-shutter alert clearance.
  6. Outer cover fold/unfold cycles + Home 3s quiet dwell + short `<1 W` deep-
     sleep power-key wake (`repeat-after-ms 12000`, `OBS-01`), core klog
     invariants (`bo_pool_mib >= 1536 and bo_fell_back_max == 0`, Wi-Fi DHCP,
     BT IBS, `PRM 42` + `dry=1`), `zizhan-klog-doctor.py --strict` (`doctor.json`),
     `zizhan-crash-triage.py` (`crash-triage.json`), Phase 69 hardened
     `return_to_android_from_ios()`, and 1x clean `lan-rescue.py reboot` standby.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Iterable
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
MIN_HEAVY_DWELL_S = 6.0

# Verified iPadOS 18.7.10 (22H374) 18-app delivery gate matrix:
# 10 stock/utility + 4 heavy Chinese residency apps + 4 deep-pillar apps
# (Safari, Bilibili, Camera, Photos) = 18/18 distinct apps.
STOCK_DAILY_APPS_10: tuple[tuple[str, str], ...] = (
    ("settings", "bundle:com.apple.Preferences"),
    ("notes", "bundle:com.apple.mobilenotes"),
    ("calendar", "bundle:com.apple.mobilecal"),
    ("reminders", "bundle:com.apple.reminders"),
    ("contacts", "bundle:com.apple.MobileAddressBook"),
    ("clock", "bundle:com.apple.mobiletimer"),
    ("files", "bundle:com.apple.DocumentsApp"),
    ("calculator", "bundle:com.apple.calculator"),
    ("installer", "bundle:com.zizhan.installer"),
    ("compatsuite", "bundle:com.zizhan.compatsuite"),
)

CHINESE_RESIDENCY_APPS_4: tuple[tuple[str, str], ...] = (
    ("xhs", "bundle:com.xingin.discover"),
    ("kumone", "bundle:sb.moe.kumone"),
    ("senplayer", "bundle:com.wuziqi.SenPlayer"),
    ("wechat", "bundle:com.tencent.xin"),
)

PILLAR_APPS_4: tuple[tuple[str, str], ...] = (
    ("safari", "bundle:com.apple.mobilesafari"),
    ("bilibili", "bundle:tv.danmaku.bilianime"),
    ("camera", "bundle:com.apple.camera"),
    ("photos", "bundle:com.apple.mobileslideshow"),
)

DELIVERY_APPS_18: tuple[tuple[str, str], ...] = (
    STOCK_DAILY_APPS_10 + CHINESE_RESIDENCY_APPS_4 + PILLAR_APPS_4
)

HEAVY_APP_SLUGS: frozenset[str] = frozenset(
    {"bilibili", "xhs", "kumone", "senplayer", "wechat", "photos"}
)

# Phase 89 C3 + Phase 101G: Heavy / CoreData cold-launch apps poll until non-black up to max_s
# (WeChat took 20.4s in Gate #3; Notes rendered dark split-view chrome at 5.0s before list load in Gate #8).
COLD_POLL_MAX_S: dict[str, float] = {"wechat": 24.0, "notes": 15.0}
COLD_POLL_STEP_S: float = 2.5
# Interior 3-column split-view non-black gate (y in [5%, 95%], excluding status/home bars):
# Gate #3 Contacts.app dark empty split-view measured col0=(0.0595, 4.51) vs WeChat black=(0.0, 0.0).
SPLIT_COL_NONBLACK_RATIO_MIN: float = 0.045
SPLIT_COL_MEAN_LUMA_MIN: float = 2.5

# Phase 101A Gate #7: Unfolded MIX Fold 2 inner panel physical upright orientation is wori=4
# (camera bar top, USB-C bottom; 25-deg upright tilt SLPI vector (0, +4145, +8888)).
# Delivery gate verifies native cold-boot active_ori == 4 BEFORE applying WORI1_ACCEL_OVERRIDE
# solely for the legacy pixel-measured wori=1 tap fixtures below (restored to auto before fold/sleep).
WORI4_ACCEL_OVERRIDE: tuple[int, int, int] = (0, 4145, 8888)
WORI1_ACCEL_OVERRIDE: tuple[int, int, int] = (4145, 0, 8888)

# SpringBoard two-button system alert (1080x958 scale=2 wori=1) dismiss hotzones:
# Two-line alert ("打开定位服务来允许...确定你的位置"): bottom edge y=529, [取消] center (607, 508).
# Three-line alert fallback: (605, 535).
ALERT_DISMISS_2LINE_TAP: tuple[int, int] = (607, 508)
ALERT_DISMISS_3LINE_TAP: tuple[int, int] = (605, 535)

# Verified Safari Bilibili playback URL & player coordinates (1080x958 scale=2 wori=1 space)
DEFAULT_SAFARI_VIDEO_URL = "https://www.bilibili.com/video/BV1GJ411x7h7/"
SAFARI_PLAYER_TAP = (340, 450)
# Phase 89 C2: Pixel-measured "× 已静音开播 点击恢复音量" red-accent toast in 1080x958 scale=2 space
# (strictly left of the "试看30秒" pink pill at x>=233; tapping unmutes without pausing video).
SAFARI_UNMUTE_TOAST_TAP = (194, 521)
# Phase 96: Pixel-measured Bilibili web player bottom control bar speaker icon & safe reveal spacer
# (1080x958 scale=2 wori=1 space; Play/Pause is at x=39..50, progress bar at y~=562, "自动" at x>=360,
# speaker icon 🔇/🔊 at x=491..507 y=572..588; reveal tap at (260, 580) sits in empty bottom-bar space
# so it reveals an auto-hidden control bar without hitting Play/Pause, seek bar, or right-side buttons).
SAFARI_SPEAKER_UNMUTE_TAP = (500, 580)
SAFARI_CONTROL_BAR_REVEAL_TAP = (260, 580)
# Central video canvas strictly excluding top "+ 关注" overlay (y<=0.33) & bottom control bar (y>=0.59)
SAFARI_VIDEO_ROI_NORM: tuple[float, float, float, float] = (0.08, 0.34, 0.56, 0.57)

# Verified native Bilibili App playback coordinates (1080x958 scale=2 wori=1 space)
BILI_FIRST_CARD_TAP = (200, 300)
BILI_ALERT_DISMISS_TAP = ALERT_DISMISS_2LINE_TAP
# Player overlay reveal & pixel-measured '<' back chevron (from 03-bili-02-pre-dismiss.png) to stop IJKPlayer audio cleanly
BILI_PLAYER_CENTER_TAP = (340, 200)
BILI_PLAYER_BACK_TAP = (28, 48)
# Top-left video card ROI used to verify Bilibili has exited Splash/Loading into recommendation feed
BILI_FEED_CARD1_ROI_NORM: tuple[float, float, float, float] = (0.02, 0.10, 0.33, 0.34)
# Central iPad player canvas excluding right related-video list (x>=0.63), comments (y>=0.42), and bars
BILI_VIDEO_ROI_NORM: tuple[float, float, float, float] = (0.14, 0.08, 0.50, 0.36)

# Verified stock Camera.app -> Photos.app coordinates from run-wave-cam-burst-photos.py (scale=2 space)
CAM_BTN_SHUTTER = (540, 904)
CAM_THUMB = (441, 904)
CAM_THUMB_ROI_NORM: tuple[float, float, float, float] = (
    414 / 1080.0,
    877 / 958.0,
    468 / 1080.0,
    931 / 958.0,
)
PHOTOS_COLD_DWELL_S = 6.5
SAFARI_LOAD_DWELL_S = 12.0
SAFARI_POST_UNMUTE_DWELL_S = 2.5
BILI_COLD_DWELL_S = 12.0
STAGE_AUDIO_STOP_IO_MAX_WAIT_S = 20.0

REQUIRED_SIBLING_TOOLS: tuple[str, ...] = (
    "zctl.py",
    "lan-rescue.py",
    "usb-attach.py",
    "usbkick.sh",
    "esp-boot.py",
    "daily-use-regression.py",
    "zizhan-klog-doctor.py",
    "zizhan-crash-triage.py",
    "zizhan-audio-timeline.py",
    "post-replug-orchestrator.py",
)

# Klog regex patterns matched against verified SM8475 / zizhan console output
RE_WIFI_DHCP_ACK = re.compile(
    r"wifi-net:\s+dhcp\s+link#(\d+)\s+(\S+).*?ack-after\s+(\d+)\s+ms"
)
RE_BT_IBS = re.compile(
    r"ZIZHAN_BT_PROBE:\s+bridge\s+rx=(\d+)\s+tx=(\d+).*?ibs\b.*?wakes=(\d+)\s+fail=(\d+)"
)
RE_BT_ATTACH = re.compile(r"ZIZHAN_BT_PROBE:\s+bridge\s+attach=0\b")
RE_GPU_BO = re.compile(
    r"PONG GPU BO:.*?pool\s+(\d+)\s+MiB,\s+in use\s+(\d+)\s+peak\s+(\d+),\s+"
    r"pooled\s+\+(\d+)\s+fell back\s+\+(\d+)(?:,\s+scattered\s+\+(\d+))?"
)
RE_AUDIO_PRM_42 = re.compile(r"(?:ZIZHAN_AUDIO_PRM:\s+mode=42\b|audio_prm=42\b)")
RE_AUDIO_DRY_1 = re.compile(
    r"(?:ZIZHAN_AUDIO_DAEMON_AMP:\s+armed\s+dry=1\b|ZIZHAN_CS35L41:\s+daemon_amp_arm\b[^\n]*\bdry=1\b)"
)
RE_AUDIO_LIVE_FORBIDDEN = re.compile(
    r"(?:ZIZHAN_AUDIO_DAEMON_AMP:\s+armed\s+dry=0\b|\baudio_output=1\b)"
)
RE_AUDIO_SESSION_START = re.compile(r"ZIZHAN_AUDIO_DAEMON:\s+session=(\d+)\s+start\b")
RE_AUDIO_SESSION_PASS = re.compile(
    r"ZIZHAN_AUDIO_DAEMON:\s+session=(\d+)\s+PASS\s+has_out=(\d+).*?"
    r"nonzero=(\d+).*?(?:max_lr=(\d+)/(\d+)|max_abs=(\d+)).*?starved=(\d+)"
)
RE_AUDIO_HAL_BINDFS = re.compile(
    r"Pong init:\s+Darwin24 board HAL view\s+result=(-?\d+)\s+errno=(\d+)"
)
RE_AUDIO_HAL_FACTORY_ACCEPTED = re.compile(
    r"ZizhanAudio HAL:\s+AudioServerPlugIn factory accepted\b"
)
RE_BOOT_BANNER = re.compile(r"Darwin Kernel Version \S+")
RE_VPU_ACTIVE = re.compile(
    r"(?:ZIZHAN_VPU_SERVICE:\s+PM_ACTIVE|ZIZHAN_VPU_VT:\s+(?:dsta|emit)\b)"
)
RE_WEBKIT_OR_MEDIA = re.compile(
    r"(?:WebKit|mediaplaybackd|ZIZHAN_VPU_VT:|ZIZHAN_VPU_SERVICE:\s+PM_ACTIVE)"
)
RE_WEBKIT_AUDIO_PLAYBACK = re.compile(
    r"(?:ZIZHAN_AUDIO_SESSION|ZIZHAN_AVAS):\s+com\.apple\.WebKit\.GPU\s+"
    r"(?:category=AVAudioSessionCategoryPlayback\b[^\n]*\bok=1\b|setActive=1\b[^\n]*\bok=1\b)"
)
RE_BILI_AUDIO = re.compile(
    r"(?:ZIZHAN_BILI_AUDIO:\s+setActive=1\b[^\n]*\bok=1\b"
    r"|(?:ZIZHAN_AUDIO_SESSION|ZIZHAN_AVAS):\s+bili-universal\s+setActive=1\b[^\n]*\bok=1\b)"
)
RE_BILI_COMPAT = re.compile(r"ZIZHAN_BILI_COMPAT:")
RE_CAM_OPEN_PASS = re.compile(r"ZIZHAN_CAM_STREAM:\s+OPEN\s+PASS\b")
RE_CAM_PHOTO_EXIF = re.compile(r"PHOTO_EXIF\b")
RE_CAM_IMX766_LOCKED = re.compile(r"IMX766\s+C-PHY\s+LOCKED\b")
RE_OBS01_SAVED = re.compile(r"ZIZHAN_DISPLAY_POWER:\s+PASS\b[^\n]*\bsaved=(\d+)")
RE_OBS01_WAKE_120HZ = re.compile(r"ZIZHAN_DISPLAY_POWER:\s+wake-120hz\b[^\n]*\brc=0\b")
RE_SLEEP_ASLEEP_MS = re.compile(r"\basleep_ms=(\d+)")
RE_HEALTH_CRASHES = re.compile(r"\bCrashes:\s*(\d+)")
RE_HEALTH_FAIL = re.compile(r"verdict\s*[:=]\s*FAIL\b", re.IGNORECASE)
RE_UIKIT_SPAWN = re.compile(
    r"UIKitApplication:([A-Za-z0-9_.\-]+)\[[^\]]+\][^\n]*service spawned with pid (\d+)"
)
RE_ORIENT_STATUS = re.compile(
    r"Zizhan scene18:\s+(?:orient-status|boot orient state)\s+"
    r"locked=(-?\d+)\s+lock_ori=(-?\d+)\s+active_ori=(-?\d+)"
    r"(?:\s+cc_state=(-?\d+))?(?:\s+healed=(\d+))?(?:\s+fold_flag=(\d+))?"
    r"(?:\s+home_ori=(-?\d+))?(?:\s+sb_ori=(-?\d+))?(?:\s+cc_ori=(-?\d+))?"
)


def now_cst() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S CST")


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_sibling_module(filename: str):
    path = Path(__file__).resolve().parent / filename
    mod_name = "zizhan_delivery_gate_" + path.stem.replace("-", "_")
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sibling module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _default_run_cmd(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=timeout)


def _extract_image_boot_tokens(image_path: Path) -> list[str]:
    """Collect boot-arg key=value tokens from sidecar metadata or embedded ADT."""
    out_dir = image_path.parent
    tokens: list[str] = []
    candidate_files = [
        out_dir / "unixnu.toml",
        out_dir / "stage/EFI/UniXNU/unixnu.toml",
        out_dir / ".chosen-bootargs.txt",
        out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt",
        out_dir / "stage/EFI/UniXNU/kernel.macho.adt",
    ]
    for fp in candidate_files:
        if not fp.is_file():
            continue
        if fp.suffix == ".adt":
            raw = fp.read_bytes()
            for tok in re.findall(rb"[A-Za-z0-9_.\-/]+=[A-Za-z0-9_.\-,/]+", raw):
                tokens.append(tok.decode("ascii", errors="ignore"))
        else:
            txt = fp.read_text(encoding="utf-8", errors="ignore").replace("\x00", " ")
            for tok in re.split(r'[\s"\']+', txt):
                if tok:
                    tokens.append(tok)
    return tokens


def verify_silent_image(
    image_path: Path,
    *,
    allow_cam_ife0: bool = True,
    allow_outer_o2: bool = False,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify boot image exists and enforces 100%-silent bounded unattended boot-args.

    Accepts both default (`zizhan_cam_ife0=0` / omitted) and camera gate
    (`zizhan_cam_ife0=1`) silent images when `allow_cam_ife0=True`, while
    strictly rejecting any audible/attended or unbounded `pong_autoreset=0` image.
    """
    image_path = Path(image_path)
    meta: dict[str, Any] = {
        "cam_ife0_enabled": False,
        "outer_native_mode": 0,
        "pong_autoreset_s": None,
        "sleep_wake_s": 0,
        "cmdline_bytes": None,
    }
    if not image_path.is_file():
        return False, f"missing image: {image_path}", meta

    tokens = _extract_image_boot_tokens(image_path)
    if not tokens:
        return False, f"missing unixnu.toml / ADT boot-args metadata for {image_path.parent.name}", meta

    # Check unixnu.toml cmdline length budget if present (DarwinBoot24 hard limit <= 1020 B)
    for toml_p in (image_path.parent / "stage/EFI/UniXNU/unixnu.toml", image_path.parent / "unixnu.toml"):
        if toml_p.is_file():
            txt = toml_p.read_text(encoding="utf-8", errors="ignore")
            m_args = re.search(r'^args\s*=\s*"([^"]*)"', txt, re.MULTILINE)
            if m_args:
                cmdline_len = len(m_args.group(1).encode("utf-8"))
                meta["cmdline_bytes"] = cmdline_len
                if cmdline_len > 1020:
                    return False, f"cmdline exceeds 1020 B limit ({cmdline_len} B)", meta
                break

    for req in ("zizhan_debugd=1", "zizhan_pulse_dry=1", "zizhan_haptics_dry=1"):
        if req not in tokens:
            return False, f"missing required silent/debug token {req} in {image_path.parent.name}", meta

    for tok in tokens:
        if tok == "zizhan_pulse_dry=0":
            return False, "forbidden zizhan_pulse_dry=0 token", meta
        if tok == "zizhan_haptics_dry=0":
            return False, "forbidden zizhan_haptics_dry=0 token", meta
        if tok.startswith("zizhan_audio_attended=") and tok != "zizhan_audio_attended=0":
            return False, f"forbidden attended audio token {tok}", meta
        if tok.startswith("zizhan_user_present=") and tok != "zizhan_user_present=0":
            return False, f"forbidden user_present token {tok}", meta
        if tok.startswith("zizhan_tone_x=") and tok != "zizhan_tone_x=0":
            return False, f"forbidden tone token {tok}", meta
        if tok.startswith("zizhan_outer_native="):
            try:
                omode = int(tok.split("=", 1)[1], 0)
            except ValueError:
                return False, f"malformed outer token {tok}", meta
            meta["outer_native_mode"] = omode
            if omode == 0:
                continue
            if omode == 2 and allow_outer_o2:
                continue
            return False, f"forbidden experimental outer token {tok}", meta
        if tok.startswith("zizhan_cam_ife0="):
            try:
                cmode = int(tok.split("=", 1)[1], 0)
            except ValueError:
                return False, f"malformed cam_ife0 token {tok}", meta
            meta["cam_ife0_enabled"] = cmode != 0
            if cmode != 0 and not allow_cam_ife0:
                return False, f"forbidden experimental ife0 token {tok}", meta
        if tok.startswith("pong_autoreset="):
            try:
                ar_s = int(tok.split("=", 1)[1], 0)
            except ValueError:
                return False, f"malformed pong_autoreset token {tok}", meta
            meta["pong_autoreset_s"] = ar_s
            if ar_s <= 0:
                return False, f"forbidden unbounded {tok} in unattended image", meta
        if tok.startswith("zizhan_sleep_wake_s=") or tok.startswith("platform-sleep-wake-after="):
            try:
                meta["sleep_wake_s"] = max(0, int(tok.split("=", 1)[1], 0))
            except ValueError:
                return False, f"malformed sleep wake token {tok}", meta

    if meta["pong_autoreset_s"] is None:
        return False, "missing bounded pong_autoreset=<sec> token", meta

    return True, "ok", meta


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgb(path: Path) -> tuple[int, int, bytes]:
    """Decode an 8-bit grayscale/RGB/RGBA non-interlaced PNG using stdlib only."""
    data = Path(path).read_bytes()
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file")
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(data):
        chunk_len, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        pos += 8
        if pos + chunk_len + 4 > len(data):
            raise ValueError("truncated PNG chunk")
        chunk = data[pos : pos + chunk_len]
        pos += chunk_len + 4
        if ctype == b"IHDR":
            if chunk_len < 13:
                raise ValueError("bad IHDR")
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk[:13])
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break
    if width <= 0 or height <= 0 or bit_depth != 8 or interlace != 0:
        raise ValueError(f"unsupported PNG format: {width}x{height} depth={bit_depth} interlace={interlace}")
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}.get(color_type, 0)
    if bpp == 0:
        raise ValueError(f"unsupported PNG color_type={color_type}")
    raw = zlib.decompress(b"".join(idat_parts))
    stride = width * bpp
    expected = height * (stride + 1)
    if len(raw) < expected:
        raise ValueError(f"short PNG IDAT: got {len(raw)} < {expected}")

    out = bytearray(width * height * 3)
    prev = bytearray(stride)
    cur = bytearray(stride)
    in_off = 0
    out_off = 0
    for _y in range(height):
        ftype = raw[in_off]
        in_off += 1
        row_in = raw[in_off : in_off + stride]
        in_off += stride
        if ftype == 0:
            cur[:] = row_in
        elif ftype == 1:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + left) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (row_in[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"unknown PNG filter={ftype}")

        if bpp == 3:
            out[out_off : out_off + stride] = cur
            out_off += stride
        elif bpp == 4:
            for i in range(0, stride, 4):
                out[out_off] = cur[i]
                out[out_off + 1] = cur[i + 1]
                out[out_off + 2] = cur[i + 2]
                out_off += 3
        elif bpp == 1:
            for i in range(stride):
                g = cur[i]
                out[out_off] = g
                out[out_off + 1] = g
                out[out_off + 2] = g
                out_off += 3
        elif bpp == 2:
            for i in range(0, stride, 2):
                g = cur[i]
                out[out_off] = g
                out[out_off + 1] = g
                out[out_off + 2] = g
                out_off += 3
        prev, cur = cur, prev
    return width, height, bytes(out)


def analyze_png(
    path: Path,
    *,
    roi_norm: tuple[float, float, float, float] | None = None,
    luma_thresh: int = 16,
) -> dict[str, Any]:
    """Verify PNG validity, dimensions, SHA-256, and non-black pixel coverage."""
    path = Path(path)
    if not path.is_file():
        return {"path": str(path), "name": path.name, "ok": False, "valid_png": False, "bytes": 0, "error": "missing"}
    raw = path.read_bytes()
    size = len(raw)
    sha = hashlib.sha256(raw).hexdigest()
    if size < 64 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return {
            "path": str(path),
            "name": path.name,
            "ok": False,
            "valid_png": False,
            "bytes": size,
            "sha256": sha[:16],
            "error": "invalid_png_header",
        }
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception as exc:
        return {
            "path": str(path),
            "name": path.name,
            "ok": False,
            "valid_png": False,
            "bytes": size,
            "sha256": sha[:16],
            "error": f"decode_error:{exc}",
        }

    if roi_norm is not None:
        x0 = max(0, min(w - 1, int(round(roi_norm[0] * w))))
        y0 = max(0, min(h - 1, int(round(roi_norm[1] * h))))
        x1 = max(x0 + 1, min(w, int(round(roi_norm[2] * w))))
        y1 = max(y0 + 1, min(h, int(round(roi_norm[3] * h))))
    else:
        x0, y0, x1, y1 = 0, 0, w, h

    step_x = max(1, (x1 - x0) // 180)
    step_y = max(1, (y1 - y0) // 180)
    total = 0
    nonblack = 0
    luma_sum = 0
    for y in range(y0, y1, step_y):
        row_base = y * w * 3
        for x in range(x0, x1, step_x):
            off = row_base + x * 3
            r = rgb[off]
            g = rgb[off + 1]
            b = rgb[off + 2]
            mx = r if r >= g and r >= b else (g if g >= b else b)
            total += 1
            luma_sum += mx
            if mx >= luma_thresh:
                nonblack += 1
    ratio = (nonblack / total) if total > 0 else 0.0
    mean_luma = (luma_sum / total) if total > 0 else 0.0
    full_nonblack = ratio >= 0.01 and mean_luma >= 2.0

    # Phase 89 C3: Horizontal 3-column interior split-view check (y in [5%, 95%]) so dark-mode
    # split-view apps with an empty detail pane (e.g. Contacts.app) pass while pure-black screens
    # with only top status bar + bottom home indicator (e.g. cold-launching WeChat) remain rejected.
    split_col_ok = False
    max_col_nb = 0.0
    max_col_luma = 0.0
    if roi_norm is None and w >= 12 and h >= 20:
        iy0 = max(1, int(round(0.05 * h)))
        iy1 = min(h - 1, int(round(0.95 * h)))
        if iy1 > iy0:
            col_step_y = max(1, (iy1 - iy0) // 180)
            for ci in range(3):
                cx0 = int(round(ci * w / 3.0))
                cx1 = max(cx0 + 1, int(round((ci + 1) * w / 3.0)))
                col_step_x = max(1, (cx1 - cx0) // 60)
                c_tot = 0
                c_nb = 0
                c_lsum = 0
                for y in range(iy0, iy1, col_step_y):
                    row_base = y * w * 3
                    for x in range(cx0, cx1, col_step_x):
                        off = row_base + x * 3
                        r = rgb[off]
                        g = rgb[off + 1]
                        b = rgb[off + 2]
                        mx = r if r >= g and r >= b else (g if g >= b else b)
                        c_tot += 1
                        c_lsum += mx
                        if mx >= luma_thresh:
                            c_nb += 1
                if c_tot > 0:
                    c_ratio = c_nb / float(c_tot)
                    c_luma = c_lsum / float(c_tot)
                    if c_ratio > max_col_nb:
                        max_col_nb = c_ratio
                    if c_luma > max_col_luma:
                        max_col_luma = c_luma
                    if c_ratio >= SPLIT_COL_NONBLACK_RATIO_MIN and c_luma >= SPLIT_COL_MEAN_LUMA_MIN:
                        split_col_ok = True

    is_nonblack = full_nonblack or split_col_ok
    aspect = round(w / float(max(1, h)), 3)
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "split_column_nonblack": split_col_ok,
        "max_col_nonblack_ratio": round(max_col_nb, 4),
        "max_col_mean_luma": round(max_col_luma, 2),
        "bytes": size,
        "width": w,
        "height": h,
        "aspect_ratio": aspect,
        "nonblack_ratio": round(ratio, 4),
        "mean_luma": round(mean_luma, 2),
        "sha256": sha[:16],
    }


def wait_for_app_ready(
    *,
    idx: int,
    slug: str,
    initial_dwell_s: float,
    capture_fn: Callable[[str], tuple[Path, dict[str, Any]]],
    sleep_fn: Callable[[float], Any] = time.sleep,
    max_poll_s: float | None = None,
    poll_step_s: float = COLD_POLL_STEP_S,
) -> tuple[Path, dict[str, Any], float, int]:
    """Wait for an app launch to render a non-black frame, with bounded cold-launch polling."""
    sleep_fn(initial_dwell_s)
    elapsed_s = float(initial_dwell_s)
    p_shot, s_info = capture_fn(f"01-app-{idx:02d}-{slug}.png")
    poll_attempts = 0
    cap_s = float(COLD_POLL_MAX_S.get(slug, 0.0)) if max_poll_s is None else float(max_poll_s)
    if not s_info.get("ok"):
        if cap_s > elapsed_s:
            step = max(0.5, float(poll_step_s))
            while not s_info.get("ok") and elapsed_s + 1e-6 < cap_s:
                poll_attempts += 1
                wait_now = min(step, cap_s - elapsed_s)
                sleep_fn(wait_now)
                elapsed_s += wait_now
                p_shot, s_info = capture_fn(f"01-app-{idx:02d}-{slug}-poll{poll_attempts}.png")
        else:
            poll_attempts = 1
            sleep_fn(poll_step_s)
            elapsed_s += float(poll_step_s)
            p_shot, s_info = capture_fn(f"01-app-{idx:02d}-{slug}-retry.png")
    return p_shot, s_info, round(elapsed_s, 1), poll_attempts


def compute_frame_motion(
    path_a: Path,
    path_b: Path,
    *,
    roi_norm: tuple[float, float, float, float] | None = None,
    diff_thresh: int = 8,
) -> dict[str, Any]:
    """Compute pure-stdlib RGB mean_abs_diff, changed pixel ratio, and PSNR (dB)."""
    try:
        wa, ha, rgba = decode_png_rgb(Path(path_a))
        wb, hb, rgbb = decode_png_rgb(Path(path_b))
    except Exception as exc:
        return {"ok": False, "error": f"decode_error:{exc}", "mean_abs_diff": 0.0, "psnr_db": 99.0}

    if (wa, ha) != (wb, hb) or not rgba:
        return {
            "ok": False,
            "error": f"size_mismatch:{wa}x{ha}_vs_{wb}x{hb}",
            "mean_abs_diff": 0.0,
            "psnr_db": 99.0,
        }

    if roi_norm is not None:
        x0 = max(0, min(wa - 1, int(round(roi_norm[0] * wa))))
        y0 = max(0, min(ha - 1, int(round(roi_norm[1] * ha))))
        x1 = max(x0 + 1, min(wa, int(round(roi_norm[2] * wa))))
        y1 = max(y0 + 1, min(ha, int(round(roi_norm[3] * ha))))
    else:
        x0, y0, x1, y1 = 0, 0, wa, ha

    step_x = max(1, (x1 - x0) // 240)
    step_y = max(1, (y1 - y0) // 240)
    samples = 0
    changed = 0
    abs_sum = 0
    sq_sum = 0
    for y in range(y0, y1, step_y):
        row = y * wa * 3
        for x in range(x0, x1, step_x):
            off = row + x * 3
            dr = abs(rgba[off] - rgbb[off])
            dg = abs(rgba[off + 1] - rgbb[off + 1])
            db = abs(rgba[off + 2] - rgbb[off + 2])
            abs_sum += dr + dg + db
            sq_sum += dr * dr + dg * dg + db * db
            if dr >= diff_thresh or dg >= diff_thresh or db >= diff_thresh:
                changed += 1
            samples += 1

    if samples == 0:
        return {"ok": False, "error": "empty_roi", "mean_abs_diff": 0.0, "psnr_db": 99.0}

    n_ch = samples * 3
    mean_abs = abs_sum / float(n_ch)
    mse = sq_sum / float(n_ch)
    psnr_db = 99.0 if mse <= 1e-9 else (10.0 * math.log10((255.0 * 255.0) / mse))
    return {
        "ok": True,
        "samples": samples,
        "mean_abs_diff": round(mean_abs, 3),
        "changed_ratio": round(changed / float(samples), 4),
        "psnr_db": round(psnr_db, 2),
        "moving": mean_abs >= 1.5 and psnr_db < 42.0,
    }


def detect_safari_muted_toast(path: Path) -> dict[str, Any]:
    """Detect Bilibili web player's '× 已静音开播 点击恢复音量' muted-autoplay toast in scale=2 PNG.

    Inspects the normalized ROI x in [0.135..0.214], y in [0.532..0.558] (strictly left of the
    '试看30秒' pill at x>=0.216) for pink/red CTA text over the dark translucent toast box.
    """
    path = Path(path)
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception as exc:
        return {"detected": False, "error": f"decode_error:{exc}"}
    if w < 100 or h < 80:
        return {"detected": False, "width": w, "height": h, "reason": "too_small"}

    x0 = max(0, int(0.135 * w))
    x1 = min(w, int(0.214 * w))
    y0 = max(0, int(0.532 * h))
    y1 = min(h, int(0.558 * h))
    if x1 <= x0 or y1 <= y0:
        return {"detected": False, "width": w, "height": h, "reason": "empty_roi"}

    pink = 0
    dark = 0
    total = 0
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            off = row + x * 3
            r = rgb[off]
            g = rgb[off + 1]
            b = rgb[off + 2]
            total += 1
            if r >= 150 and (r - g) >= 50 and (r - b) >= 30:
                pink += 1
            if r <= 65 and g <= 65 and b <= 65:
                dark += 1

    pink_ratio = pink / float(max(1, total))
    dark_ratio = dark / float(max(1, total))
    detected = pink_ratio >= 0.03 and dark_ratio >= 0.40
    return {
        "detected": detected,
        "width": w,
        "height": h,
        "pink_px": pink,
        "pink_ratio": round(pink_ratio, 4),
        "dark_ratio": round(dark_ratio, 3),
        "tap_xy": SAFARI_UNMUTE_TOAST_TAP if detected else None,
    }


def detect_safari_muted_speaker_icon(path: Path) -> dict[str, Any]:
    """Detect Bilibili web player's muted speaker icon (🔇) vs unmuted (🔊) or hidden control bar.

    Dynamically locates the player canvas bottom/right white boundaries (supporting both early
    narrow-header pby~=614 and full desktop pby~=604 layouts), confirms the bottom control bar is
    visible via the adjacent gear icon (⚙️) and speaker body, and distinguishes 🔇 from 🔊 by the
    diagonal mute-slash pixels across the top-left and bottom-right corners of the speaker glyph.
    Returns exact scale=2 tap coordinates centered on the speaker icon (never near Play/Pause),
    plus a safe non-interactive bottom-bar spacer `reveal_tap_xy` for revealing hidden bars.
    """
    path = Path(path)
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception as exc:
        return {
            "detected": False,
            "control_bar_visible": False,
            "speaker_state": "decode_error",
            "error": f"decode_error:{exc}",
            "tap_xy": None,
            "reveal_tap_xy": SAFARI_CONTROL_BAR_REVEAL_TAP,
        }
    if w < 100 or h < 80:
        return {
            "detected": False,
            "control_bar_visible": False,
            "speaker_state": "too_small",
            "width": w,
            "height": h,
            "tap_xy": None,
            "reveal_tap_xy": SAFARI_CONTROL_BAR_REVEAL_TAP,
        }

    # 1. Locate player bottom edge (transition into bright white danmaku input bar)
    pby = int(round(0.6305 * h))
    y_scan0 = max(1, int(round(0.56 * h)))
    y_scan1 = min(h, int(round(0.67 * h)))
    x_scan0 = max(0, int(round(0.04 * w)))
    x_scan1 = min(w, int(round(0.56 * w)))
    step_x = max(1, (x_scan1 - x_scan0) // 60)
    for y in range(y_scan0, y_scan1):
        row = y * w * 3
        whites = 0
        tot = 0
        for x in range(x_scan0, x_scan1, step_x):
            off = row + x * 3
            if rgb[off] >= 225 and rgb[off + 1] >= 225 and rgb[off + 2] >= 225:
                whites += 1
            tot += 1
        if tot > 0 and whites / float(tot) >= 0.75:
            pby = y
            break

    # 2. Locate player right edge (transition into bright white sidebar margin)
    prx = int(round(0.621 * w))
    rx0 = max(1, int(round(0.58 * w)))
    rx1 = min(w, int(round(0.68 * w)))
    ry0 = max(0, pby - int(round(0.20 * h)))
    ry1 = max(ry0 + 1, pby - int(round(0.04 * h)))
    step_y = max(1, (ry1 - ry0) // 30)
    for x in range(rx0, rx1):
        whites = 0
        tot = 0
        for y in range(ry0, ry1, step_y):
            off = (y * w + x) * 3
            if rgb[off] >= 225 and rgb[off + 1] >= 225 and rgb[off + 2] >= 225:
                whites += 1
            tot += 1
        if tot > 0 and whites / float(tot) >= 0.75:
            prx = x
            break

    def _is_white_icon(r: int, g: int, b: int) -> bool:
        mn = r if r <= g and r <= b else (g if g <= b else b)
        mx = r if r >= g and r >= b else (g if g >= b else b)
        return mn >= 170 and (mx - mn) <= 40

    def _box_white(bx0: int, by0: int, bx1: int, by1: int) -> tuple[int, int]:
        cnt = 0
        tot = 0
        for y in range(max(0, by0), min(h, by1)):
            row = y * w * 3
            for x in range(max(0, bx0), min(w, bx1)):
                off = row + x * 3
                if _is_white_icon(rgb[off], rgb[off + 1], rgb[off + 2]):
                    cnt += 1
                tot += 1
        return cnt, max(1, tot)

    bar_cy = max(1, pby - int(round(0.025 * h)))
    reveal_y = min(957, max(1, int(round(bar_cy * (958.0 / float(h))))))
    reveal_tap_xy = (SAFARI_CONTROL_BAR_REVEAL_TAP[0], reveal_y)

    # Gear icon (⚙️) sits ~0.125*w left of prx; speaker icon sits ~0.158*w left of prx
    gear_cx = prx - int(round(0.125 * w))
    spk_cx_est = prx - int(round(0.158 * w))
    g_hw = max(3, int(round(0.011 * w)))
    g_hh = max(3, int(round(0.012 * h)))
    gear_px, gear_tot = _box_white(gear_cx - g_hw, bar_cy - g_hh, gear_cx + g_hw + 1, bar_cy + g_hh + 1)
    gear_ratio = gear_px / float(gear_tot)

    s_hw = max(4, int(round(0.014 * w)))
    s_hh = max(4, int(round(0.014 * h)))
    sx0 = max(0, spk_cx_est - s_hw)
    sx1 = min(w, spk_cx_est + s_hw + 1)
    sy0 = max(0, bar_cy - s_hh)
    sy1 = min(h, bar_cy + s_hh + 1)
    spk_px = 0
    spk_tot = 0
    sum_x = 0
    sum_y = 0
    for y in range(sy0, sy1):
        row = y * w * 3
        for x in range(sx0, sx1):
            off = row + x * 3
            if _is_white_icon(rgb[off], rgb[off + 1], rgb[off + 2]):
                spk_px += 1
                sum_x += x
                sum_y += y
            spk_tot += 1
    spk_ratio = spk_px / float(max(1, spk_tot))
    bar_visible = gear_ratio >= 0.12 and spk_ratio >= 0.08

    if not bar_visible or spk_px <= 0:
        return {
            "detected": False,
            "control_bar_visible": False,
            "speaker_state": "bar_hidden",
            "width": w,
            "height": h,
            "player_bottom_y": pby,
            "player_right_x": prx,
            "gear_ratio": round(gear_ratio, 4),
            "speaker_body_ratio": round(spk_ratio, 4),
            "slash_tl_px": 0,
            "slash_tl_ratio": 0.0,
            "slash_br_px": 0,
            "slash_br_ratio": 0.0,
            "tap_xy": None,
            "reveal_tap_xy": reveal_tap_xy,
        }

    cx = int(round(sum_x / float(spk_px)))
    cy = int(round(sum_y / float(spk_px)))
    # Top-left slash corner: empty dark background on 🔊 (0.000..0.018), diagonal white stroke on 🔇 (~0.232)
    tl_x0 = cx - max(2, int(round(0.010 * w)))
    tl_x1 = cx - max(1, int(round(0.0035 * w)))
    tl_y0 = cy - max(2, int(round(0.010 * h)))
    tl_y1 = cy - max(1, int(round(0.004 * h)))
    tl_px, tl_tot = _box_white(tl_x0, tl_y0, tl_x1 + 1, tl_y1 + 1)
    tl_ratio = tl_px / float(tl_tot)

    # Bottom-right slash tail: sparse arc edge on 🔊 (0.054..0.071), strong diagonal stroke on 🔇 (0.179..0.214)
    br_x0 = cx + max(1, int(round(0.004 * w)))
    br_x1 = cx + max(2, int(round(0.010 * w)))
    br_y0 = cy + max(1, int(round(0.005 * h)))
    br_y1 = cy + max(2, int(round(0.011 * h)))
    br_px, br_tot = _box_white(br_x0, br_y0, br_x1 + 1, br_y1 + 1)
    br_ratio = br_px / float(br_tot)

    detected = tl_ratio >= 0.12 and br_ratio >= 0.15
    tap_x = min(1079, max(0, int(round(cx * (1080.0 / float(w))))))
    tap_y = min(957, max(0, int(round(cy * (958.0 / float(h))))))
    return {
        "detected": detected,
        "control_bar_visible": True,
        "speaker_state": "muted" if detected else "unmuted",
        "width": w,
        "height": h,
        "player_bottom_y": pby,
        "player_right_x": prx,
        "speaker_center_xy": [cx, cy],
        "gear_ratio": round(gear_ratio, 4),
        "speaker_body_ratio": round(spk_ratio, 4),
        "slash_tl_px": tl_px,
        "slash_tl_ratio": round(tl_ratio, 4),
        "slash_br_px": br_px,
        "slash_br_ratio": round(br_ratio, 4),
        "tap_xy": (tap_x, tap_y) if detected else None,
        "reveal_tap_xy": reveal_tap_xy,
    }


def ensure_safari_unmuted(
    *,
    recent_frames: list[Path],
    all_frames: list[Path] | None = None,
    klog_slice_fn: Callable[[], str],
    capture_fn: Callable[[str], tuple[Path, dict[str, Any]]],
    tap_fn: Callable[[tuple[int, int]], Any],
    sleep_fn: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    """Ensure Bilibili web player in Safari is unmuted without ever pausing playback or muting 🔊.

    Priority order:
      1. Visible muted-autoplay toast ('× 已静音开播 点击恢复音量') on recent frames -> tap toast CTA.
         If post-tap speaker state is 'muted', chain _tap_speaker_with_hover_fallback(); if it is
         'bar_hidden' (or otherwise not confirmed 'unmuted'), safely reveal the control bar via
         `reveal_tap_xy`, re-check speaker state, skip secondary tap when already 'unmuted' (or
         still hidden with WebKit.GPU already in Playback), else chain _tap_speaker_with_hover_fallback().
      2. Visible muted speaker icon (🔇) in the bottom control bar on recent frames -> tap speaker icon.
      3. Visible unmuted speaker icon (🔊) on the latest frame -> do nothing (zero false-positive taps).
      4. Auto-hidden control bar ('bar_hidden') while either an earlier frame showed the muted toast OR
         klog shows WebKit.GPU has not transitioned out of Ambient into Playback -> tap the safe empty
         bottom-bar spacer `reveal_tap_xy` (never center Play/Pause or seek bar), re-inspect the
         revealed frame, and tap unmute ONLY if toast or 🔇 is confirmed.
    """
    frames_recent = list(recent_frames or [])
    frames_all = list(all_frames) if all_frames is not None else list(frames_recent)

    def _speaker_action_label(res_spk: dict[str, Any]) -> str:
        if res_spk.get("slider_tap_xy") is not None:
            return "speaker_hover_slider"
        if res_spk.get("hover_second_tap"):
            return "speaker_hover_click2"
        return "speaker_tap"

    def _tap_speaker_with_hover_fallback(raw_xy: tuple[Any, Any]) -> dict[str, Any]:
        tx, ty = int(raw_xy[0]), int(raw_xy[1])
        tap_fn((tx, ty))
        sleep_fn(1.5)
        p_after, _ = capture_fn("02-safari-08-unmuted.png")
        post_icon = detect_safari_muted_speaker_icon(p_after)
        first_post_state = post_icon.get("speaker_state")
        hover_second_tap = False
        hover_trigger_state: str | None = None
        hover_skipped_already_playback = False
        slider_tap_xy: list[int] | None = None
        extra_taps: list[list[int]] = []

        if first_post_state != "unmuted":
            # Phase 98H: On iPadOS Safari :hover-first, the 1st tap on the speaker icon can
            # expand the vertical volume=0 popup while the bottom control bar simultaneously
            # hides (`speaker_state == "bar_hidden"`, e.g. Phase 98G 02-safari-08-unmuted.png).
            # Guard against re-muting if WebKit.GPU already entered AVAudioSessionCategoryPlayback
            # during a bar_hidden transition; otherwise chain 2nd speaker tap + volume-track tap.
            if first_post_state != "muted" and RE_WEBKIT_AUDIO_PLAYBACK.search(klog_slice_fn() or ""):
                hover_skipped_already_playback = True
                sleep_fn(2.5)
            else:
                hover_trigger_state = str(first_post_state or "unknown")
                tap_fn((tx, ty))
                hover_second_tap = True
                extra_taps.append([tx, ty])
                sleep_fn(1.5)
                p_after, _ = capture_fn("02-safari-08b-unmuted-click2.png")
                post_icon = detect_safari_muted_speaker_icon(p_after)
                second_post_state = post_icon.get("speaker_state")

                need_slider_tap = second_post_state == "muted" or (
                    second_post_state != "unmuted"
                    and not RE_WEBKIT_AUDIO_PLAYBACK.search(klog_slice_fn() or "")
                )
                if need_slider_tap:
                    # Page remembered volume=0 (or bar stayed hidden without Playback promotion):
                    # tap ~75% up the vertical volume track directly above the speaker icon
                    # (e.g. (500, 500) for (500, 580)), which raises volume without ever re-muting.
                    sy = max(1, ty - 80)
                    tap_fn((tx, sy))
                    slider_tap_xy = [tx, sy]
                    extra_taps.append([tx, sy])
                    sleep_fn(1.5)
                    p_after, _ = capture_fn("02-safari-08c-unmuted-slider.png")
                    post_icon = detect_safari_muted_speaker_icon(p_after)

                # Allow WebKit.GPU to promote AVAudioSession to Playback and stream PCM.
                sleep_fn(4.0)
        else:
            # First tap already confirmed unmuted; wait remaining settle window.
            sleep_fn(2.5)

        out_extra: dict[str, Any] = {
            "tap_xy": [tx, ty],
            "first_tap_speaker_state": first_post_state,
            "post_speaker_state": post_icon.get("speaker_state"),
            "post_shot": p_after.name,
            "hover_second_tap": hover_second_tap,
        }
        if hover_trigger_state is not None:
            out_extra["hover_trigger_state"] = hover_trigger_state
        if hover_skipped_already_playback:
            out_extra["hover_skipped_already_playback"] = True
        if slider_tap_xy is not None:
            out_extra["slider_tap_xy"] = slider_tap_xy
        if extra_taps:
            out_extra["extra_taps"] = extra_taps
        return out_extra

    def _tap_muted_toast_with_fallback(
        mt: dict[str, Any],
        *,
        source_frame: str,
        method_prefix: str,
        extra_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        extra = dict(extra_fields or {})
        tap_xy = tuple(mt.get("tap_xy") or SAFARI_UNMUTE_TOAST_TAP)
        toast_xy = (int(tap_xy[0]), int(tap_xy[1]))
        tap_fn(toast_xy)
        sleep_fn(4.0)
        p_after, _ = capture_fn("02-safari-08-unmuted.png")
        post_icon = detect_safari_muted_speaker_icon(p_after)
        initial_post_state = post_icon.get("speaker_state")

        if initial_post_state == "unmuted":
            return {
                **mt,
                **extra,
                "detected": True,
                "tapped": True,
                "method": method_prefix,
                "unmute_action": f"{method_prefix}:confirmed_unmuted",
                "source_frame": source_frame,
                "tap_xy": [toast_xy[0], toast_xy[1]],
                "post_speaker_state": "unmuted",
                "post_shot": p_after.name,
            }

        if initial_post_state == "muted":
            spk_xy = tuple(post_icon.get("tap_xy") or SAFARI_SPEAKER_UNMUTE_TAP)
            res_spk = _tap_speaker_with_hover_fallback(spk_xy)
            return {
                **mt,
                **extra,
                "detected": True,
                "tapped": True,
                "method": f"{method_prefix}_then_speaker",
                "unmute_action": f"{method_prefix}->post_muted->{_speaker_action_label(res_spk)}",
                "source_frame": source_frame,
                "toast_tap_xy": [toast_xy[0], toast_xy[1]],
                "initial_post_speaker_state": initial_post_state,
                **res_spk,
            }

        # Phase 98E: post_speaker_state is "bar_hidden" (or otherwise unconfirmed != "unmuted").
        # Safely reveal the control bar via the empty bottom-bar spacer (never center Play/Pause!),
        # re-check speaker state, skip secondary tap if already unmuted, else chain :hover-first.
        reveal_raw = post_icon.get("reveal_tap_xy") or SAFARI_CONTROL_BAR_REVEAL_TAP
        reveal_xy = (int(reveal_raw[0]), int(reveal_raw[1]))
        tap_fn(reveal_xy)
        sleep_fn(1.0)
        p_rev, _ = capture_fn("02-safari-08a-reveal-bar.png")
        rev_icon = detect_safari_muted_speaker_icon(p_rev)
        rev_state = rev_icon.get("speaker_state")

        if rev_state == "unmuted":
            return {
                **mt,
                **extra,
                "detected": True,
                "tapped": True,
                "method": f"{method_prefix}_bar_hidden_confirmed_unmuted",
                "unmute_action": (
                    f"{method_prefix}->{initial_post_state}->reveal_bar->already_unmuted_skip_speaker"
                ),
                "source_frame": source_frame,
                "toast_tap_xy": [toast_xy[0], toast_xy[1]],
                "tap_xy": [toast_xy[0], toast_xy[1]],
                "initial_post_speaker_state": initial_post_state,
                "reveal_tapped": True,
                "reveal_tap_xy": [reveal_xy[0], reveal_xy[1]],
                "reveal_shot": p_rev.name,
                "revealed_speaker_state": rev_state,
                "post_speaker_state": "unmuted",
                "post_shot": p_rev.name,
            }

        stage_klog_after = klog_slice_fn() or ""
        webkit_playback_after = bool(RE_WEBKIT_AUDIO_PLAYBACK.search(stage_klog_after))
        if rev_state != "muted" and webkit_playback_after:
            return {
                **mt,
                **extra,
                "detected": True,
                "tapped": True,
                "method": f"{method_prefix}_bar_hidden_already_playback",
                "unmute_action": (
                    f"{method_prefix}->{initial_post_state}->reveal_bar->"
                    f"{rev_state}_webkit_playback_skip_speaker"
                ),
                "source_frame": source_frame,
                "toast_tap_xy": [toast_xy[0], toast_xy[1]],
                "tap_xy": [toast_xy[0], toast_xy[1]],
                "initial_post_speaker_state": initial_post_state,
                "reveal_tapped": True,
                "reveal_tap_xy": [reveal_xy[0], reveal_xy[1]],
                "reveal_shot": p_rev.name,
                "revealed_speaker_state": rev_state,
                "webkit_playback_seen": True,
                "post_speaker_state": rev_state,
                "post_shot": p_rev.name,
            }

        spk_xy = tuple(rev_icon.get("tap_xy") or SAFARI_SPEAKER_UNMUTE_TAP)
        res_spk = _tap_speaker_with_hover_fallback(spk_xy)
        return {
            **mt,
            **extra,
            "detected": True,
            "tapped": True,
            "method": f"{method_prefix}_bar_hidden_then_speaker",
            "unmute_action": (
                f"{method_prefix}->{initial_post_state}->reveal_bar->"
                f"{rev_state}->{_speaker_action_label(res_spk)}"
            ),
            "source_frame": source_frame,
            "toast_tap_xy": [toast_xy[0], toast_xy[1]],
            "initial_post_speaker_state": initial_post_state,
            "reveal_tapped": True,
            "reveal_tap_xy": [reveal_xy[0], reveal_xy[1]],
            "reveal_shot": p_rev.name,
            "revealed_speaker_state": rev_state,
            "webkit_playback_seen": webkit_playback_after,
            **res_spk,
        }

    # 1. Inspect recent frames (newest first) for muted toast or visible speaker icon state
    latest_icon: dict[str, Any] | None = None
    latest_icon_frame = ""
    for pf in reversed(frames_recent):
        mt = detect_safari_muted_toast(pf)
        if mt.get("detected"):
            return _tap_muted_toast_with_fallback(
                mt,
                source_frame=pf.name,
                method_prefix="muted_toast",
            )
        ic = detect_safari_muted_speaker_icon(pf)
        if latest_icon is None:
            latest_icon = ic
            latest_icon_frame = pf.name
        if ic.get("detected"):
            tap_xy = tuple(ic.get("tap_xy") or SAFARI_SPEAKER_UNMUTE_TAP)
            res_tap = _tap_speaker_with_hover_fallback(tap_xy)
            return {
                **ic,
                "detected": True,
                "tapped": True,
                "method": "speaker_icon_muted",
                "unmute_action": f"speaker_icon_muted->{_speaker_action_label(res_tap)}",
                "source_frame": pf.name,
                **res_tap,
            }

    # 2. If the latest frame already shows the unmuted 🔊 icon, never tap
    if latest_icon and latest_icon.get("speaker_state") == "unmuted":
        return {
            **latest_icon,
            "detected": False,
            "tapped": False,
            "method": "already_unmuted",
            "unmute_action": "already_unmuted:no_tap",
            "source_frame": latest_icon_frame,
        }

    # 3. Control bar was auto-hidden on recent frames: check earlier toast & WebKit Playback klog
    prior_toast_frame = ""
    for pf in reversed(frames_all):
        if pf in frames_recent:
            continue
        if detect_safari_muted_toast(pf).get("detected"):
            prior_toast_frame = pf.name
            break

    stage_klog = klog_slice_fn() or ""
    webkit_playback_seen = bool(RE_WEBKIT_AUDIO_PLAYBACK.search(stage_klog))
    if webkit_playback_seen and not prior_toast_frame:
        return {
            **(latest_icon or {}),
            "detected": False,
            "tapped": False,
            "method": "bar_hidden_already_playback",
            "unmute_action": "bar_hidden_already_playback:no_tap",
            "webkit_playback_seen": True,
            "source_frame": latest_icon_frame,
        }

    # Reveal hidden control bar safely via empty bottom-bar spacer (never center Play/Pause!)
    reveal_xy = tuple((latest_icon or {}).get("reveal_tap_xy") or SAFARI_CONTROL_BAR_REVEAL_TAP)
    tap_fn((int(reveal_xy[0]), int(reveal_xy[1])))
    sleep_fn(1.0)
    p_rev, _ = capture_fn("02-safari-08a-reveal-bar.png")

    rev_toast = detect_safari_muted_toast(p_rev)
    if rev_toast.get("detected"):
        return _tap_muted_toast_with_fallback(
            rev_toast,
            source_frame=p_rev.name,
            method_prefix="revealed_muted_toast",
            extra_fields={
                "reveal_tapped": True,
                "reveal_tap_xy": [int(reveal_xy[0]), int(reveal_xy[1])],
                "reveal_shot": p_rev.name,
                "prior_toast_frame": prior_toast_frame,
                "webkit_playback_seen": webkit_playback_seen,
            },
        )

    rev_icon = detect_safari_muted_speaker_icon(p_rev)
    if rev_icon.get("detected"):
        tap_xy = tuple(rev_icon.get("tap_xy") or SAFARI_SPEAKER_UNMUTE_TAP)
        res_tap = _tap_speaker_with_hover_fallback(tap_xy)
        return {
            **rev_icon,
            "detected": True,
            "tapped": True,
            "method": "revealed_speaker_icon_muted",
            "unmute_action": f"bar_hidden->reveal_bar->speaker_icon_muted->{_speaker_action_label(res_tap)}",
            "reveal_tapped": True,
            "reveal_tap_xy": [int(reveal_xy[0]), int(reveal_xy[1])],
            "reveal_shot": p_rev.name,
            "prior_toast_frame": prior_toast_frame,
            "webkit_playback_seen": webkit_playback_seen,
            "source_frame": p_rev.name,
            **res_tap,
        }

    rev_method = (
        "revealed_already_unmuted"
        if rev_icon.get("speaker_state") == "unmuted"
        else "revealed_bar_still_hidden"
    )
    return {
        **rev_icon,
        "detected": False,
        "tapped": False,
        "method": rev_method,
        "unmute_action": f"bar_hidden->reveal_bar->{rev_method}",
        "reveal_tapped": True,
        "reveal_tap_xy": [int(reveal_xy[0]), int(reveal_xy[1])],
        "reveal_shot": p_rev.name,
        "prior_toast_frame": prior_toast_frame,
        "webkit_playback_seen": webkit_playback_seen,
        "source_frame": p_rev.name,
    }


def detect_system_alert(path: Path) -> dict[str, Any]:
    """Detect a centered iOS SpringBoard two-button system alert in a scale=2 wori=1 PNG.

    Checks three independent structural features of SBAlertItemsController dialogs:
      1. Full-card horizontal separator above the button bar (x=0.384..0.616, y=0.45..0.60)
      2. Centered vertical button divider (x~=0.50) below the horizontal separator
      3. iOS system-blue accent button labels in both left and right halves
    Returns exact scale=2 `[取消]` right-button tap coordinates derived from `sep_y`.
    """
    path = Path(path)
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception as exc:
        return {"detected": False, "error": f"decode_error:{exc}"}

    if w < 100 or h < 80 or w < h:
        return {"detected": False, "width": w, "height": h, "reason": "non_inner_geometry"}

    x_left = max(2, int(round(0.384 * w)))
    x_right = min(w - 3, int(round(0.616 * w)))
    y_min = max(2, int(round(0.45 * h)))
    y_max = min(h - 10, int(round(0.60 * h)))
    step_x = max(1, (x_right - x_left) // 84)

    best_sep_y = 0
    best_sep_hits = 0
    best_sep_total = 1
    for y in range(y_min, y_max):
        row = y * w * 3
        pr = (y - 1) * w * 3
        nr = (y + 1) * w * 3
        hits = 0
        total = 0
        for x in range(x_left, x_right, step_x):
            off = x * 3
            r = rgb[row + off]
            rp = rgb[pr + off]
            rn = rgb[nr + off]
            if (r - rp >= 6 and r - rn >= 6) or (rp - r >= 6 and rn - r >= 6):
                hits += 1
            total += 1
        if hits > best_sep_hits:
            best_sep_y = y
            best_sep_hits = hits
            best_sep_total = max(1, total)

    sep_ratio = best_sep_hits / float(best_sep_total)
    if sep_ratio < 0.65:
        return {
            "detected": False,
            "width": w,
            "height": h,
            "sep_y": best_sep_y,
            "sep_ratio": round(sep_ratio, 3),
        }

    btn_h = max(8, int(round(0.045 * h)))
    vy0 = min(h - 2, best_sep_y + max(2, int(round(0.003 * h))))
    vy1 = min(h - 1, best_sep_y + max(6, int(round(0.040 * h))))
    mid_x = w // 2
    dx_nb = max(1, int(round(0.002 * w)))
    vdiv_hits = 0
    vdiv_total = max(1, vy1 - vy0)
    for y in range(vy0, vy1):
        row = y * w * 3
        matched = False
        for x in (mid_x - 1, mid_x, mid_x + 1):
            if x - dx_nb < 0 or x + dx_nb >= w:
                continue
            r = rgb[row + x * 3]
            rl = rgb[row + (x - dx_nb) * 3]
            rr = rgb[row + (x + dx_nb) * 3]
            if (r - rl >= 6 and r - rr >= 6) or (rl - r >= 6 and rr - r >= 6):
                matched = True
                break
        if matched:
            vdiv_hits += 1
    vdiv_ratio = vdiv_hits / float(vdiv_total)

    by0 = min(h - 1, best_sep_y + 2)
    by1 = min(h, best_sep_y + btn_h)
    lx0 = max(0, int(round(0.385 * w)))
    lx1 = max(lx0 + 1, int(round(0.495 * w)))
    rx0 = max(lx1 + 1, int(round(0.505 * w)))
    rx1 = min(w, int(round(0.615 * w)))
    bl = 0
    br = 0
    for y in range(by0, by1):
        row = y * w * 3
        for x in range(lx0, lx1):
            off = row + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            if b >= 140 and (b - r) >= 50 and g >= 60:
                bl += 1
        for x in range(rx0, rx1):
            off = row + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            if b >= 140 and (b - r) >= 50 and g >= 60:
                br += 1

    half_area = max(1, (by1 - by0) * max(1, lx1 - lx0))
    min_blue = max(2, int(round(0.010 * half_area)))
    detected = sep_ratio >= 0.65 and vdiv_ratio >= 0.50 and bl >= min_blue and br >= min_blue

    # Map detected right-button center into 1080x958 scale=2 tap space
    tap_x = int(round(0.562 * 1080.0))
    tap_y_raw = best_sep_y + max(3, int(round(0.023 * h)))
    tap_y = min(957, int(round(tap_y_raw * (958.0 / float(h)))))
    return {
        "detected": detected,
        "width": w,
        "height": h,
        "sep_y": best_sep_y,
        "sep_ratio": round(sep_ratio, 3),
        "vdiv_ratio": round(vdiv_ratio, 3),
        "blue_left": bl,
        "blue_right": br,
        "tap_xy": (tap_x, tap_y),
    }


def dismiss_system_alerts(
    *,
    capture_fn: Callable[[str], tuple[Path, dict[str, Any]]],
    tap_fn: Callable[[tuple[int, int]], Any],
    sleep_fn: Callable[[float], Any] = time.sleep,
    label: str,
    initial_shot: tuple[Path, dict[str, Any]] | None = None,
    max_attempts: int = 3,
) -> dict[str, Any]:
    """Deterministically detect and dismiss SpringBoard system alerts without blind screen taps."""
    events: list[dict[str, Any]] = []
    dismissed_count = 0
    if initial_shot is not None:
        cur_path, cur_info = initial_shot
    else:
        cur_path, cur_info = capture_fn(f"{label}-alert-probe.png")

    det = detect_system_alert(cur_path)
    attempts = 0
    tried_taps: list[tuple[int, int]] = []
    while det.get("detected") and attempts < max_attempts:
        attempts += 1
        if attempts == 1:
            tap_xy = tuple(det.get("tap_xy") or ALERT_DISMISS_2LINE_TAP)
        elif attempts == 2:
            tap_xy = ALERT_DISMISS_2LINE_TAP if ALERT_DISMISS_2LINE_TAP not in tried_taps else ALERT_DISMISS_3LINE_TAP
        else:
            tap_xy = ALERT_DISMISS_3LINE_TAP
        tried_taps.append((int(tap_xy[0]), int(tap_xy[1])))
        tap_fn((int(tap_xy[0]), int(tap_xy[1])))
        sleep_fn(1.0)
        cur_path, cur_info = capture_fn(f"{label}-alert-dismiss-{attempts}.png")
        post_det = detect_system_alert(cur_path)
        cleared = not bool(post_det.get("detected"))
        if cleared:
            dismissed_count += 1
        events.append(
            {
                "attempt": attempts,
                "pre_sep_y": det.get("sep_y"),
                "tap_xy": [int(tap_xy[0]), int(tap_xy[1])],
                "post_detected": bool(post_det.get("detected")),
                "post_sep_y": post_det.get("sep_y"),
                "post_shot": cur_path.name,
            }
        )
        det = post_det

    return {
        "label": label,
        "attempts": attempts,
        "dismissed_count": dismissed_count,
        "remaining_alert": bool(det.get("detected")),
        "clean_path": cur_path,
        "clean_info": cur_info,
        "events": events,
    }


def is_bili_feed_ready(
    path: Path,
    *,
    roi_norm: tuple[float, float, float, float] = BILI_FEED_CARD1_ROI_NORM,
    min_sat_ratio: float = 0.08,
    min_edge_ratio: float = 0.04,
) -> dict[str, Any]:
    """Check whether native Bilibili App has exited uniform Splash/Loading into colorful video cards."""
    try:
        w, h, rgb = decode_png_rgb(Path(path))
    except Exception as exc:
        return {"ready": False, "error": f"decode_error:{exc}"}
    x0 = max(0, min(w - 1, int(round(roi_norm[0] * w))))
    y0 = max(0, min(h - 1, int(round(roi_norm[1] * h))))
    # Host Task #46: the ROI never extends past the decoded image (a tiny/odd capture used to index past the buffer).
    x1 = min(w, max(x0 + 4, int(round(roi_norm[2] * w))))
    y1 = min(h, max(y0 + 2, int(round(roi_norm[3] * h))))
    if x1 - x0 < 2 or y1 <= y0:
        return {"ready": False, "error": f"roi_outside_image:{w}x{h}"}
    step = max(1, min((x1 - x0) // 100, (y1 - y0) // 70))
    sat = 0
    edge = 0
    total = 0
    for y in range(y0, y1, step):
        row = y * w * 3
        for x in range(x0, x1 - step, step):
            off = row + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            rn = rgb[row + (x + step) * 3]
            mx = r if r >= g and r >= b else (g if g >= b else b)
            mn = r if r <= g and r <= b else (g if g <= b else b)
            if mx - mn >= 24:
                sat += 1
            if abs(r - rn) >= 12:
                edge += 1
            total += 1
    sat_ratio = sat / float(max(1, total))
    edge_ratio = edge / float(max(1, total))
    return {
        "ready": sat_ratio >= min_sat_ratio and edge_ratio >= min_edge_ratio,
        "sat_ratio": round(sat_ratio, 4),
        "edge_ratio": round(edge_ratio, 4),
    }


def detect_home_bar_orientation(
    path: Path,
    *,
    expected_ori: int = 1,
    min_contrast: float = 60.0,
) -> dict[str, Any]:
    """Detect which screen edge carries the iPadOS Home Indicator pill to catch 90-deg sideways apps.

    On a 1080x958 inner panel calibrated to wori=1, the Home Bar is a centered uniform pill along
    the bottom edge. When an app twists 90 degrees sideways (e.g. OBS-14 Bilibili rotating to
    ori=3/4 while SpringBoard is at wori=1), the Home Bar appears vertically along the left or
    right edge even though physical PNG dimensions remain 1080x958.
    """
    expected_edge_map = {1: "bottom", 2: "top", 3: "left", 4: "right"}
    expected_edge = expected_edge_map.get(int(expected_ori), "bottom")
    perp_edges = ("left", "right") if expected_edge in ("bottom", "top") else ("top", "bottom")
    try:
        w, h, rgb = decode_png_rgb(Path(path))
    except Exception as exc:
        return {
            "ok": False,
            "error": f"decode_error:{exc}",
            "expected_ori": int(expected_ori),
            "expected_edge": expected_edge,
            "edge": "unknown",
            "scores": {},
            "sideways_detected": False,
            "upright_ok": False,
        }
    if w < 100 or h < 100:
        return {
            "ok": False,
            "error": f"too_small:{w}x{h}",
            "expected_ori": int(expected_ori),
            "expected_edge": expected_edge,
            "edge": "unknown",
            "scores": {},
            "sideways_detected": False,
            "upright_ok": False,
        }

    def _lum(off: int) -> float:
        return 0.299 * rgb[off] + 0.587 * rgb[off + 1] + 0.114 * rgb[off + 2]

    def _scan_horiz(y0: int, y1: int) -> tuple[float, int]:
        cx0, cx1 = int(round(0.40 * w)), int(round(0.60 * w))
        wl0, wl1 = int(round(0.22 * w)), int(round(0.34 * w))
        wr0, wr1 = int(round(0.66 * w)), int(round(0.78 * w))
        best = (0.0, -1)
        for y in range(max(0, y0), min(h, y1)):
            row = y * w * 3
            c = [_lum(row + x * 3) for x in range(cx0, cx1)]
            if not c:
                continue
            c_avg = sum(c) / len(c)
            c_std = (sum((v - c_avg) ** 2 for v in c) / len(c)) ** 0.5
            if c_std > 12.0:
                continue
            wings = [_lum(row + x * 3) for x in range(wl0, wl1)] + [_lum(row + x * 3) for x in range(wr0, wr1)]
            w_avg = sum(wings) / max(1, len(wings))
            contrast = abs(w_avg - c_avg)
            if contrast > best[0]:
                best = (contrast, y)
        return round(best[0], 1), best[1]

    def _scan_vert(x0: int, x1: int) -> tuple[float, int]:
        cy0, cy1 = int(round(0.35 * h)), int(round(0.65 * h))
        wt0, wt1 = int(round(0.12 * h)), int(round(0.24 * h))
        wb0, wb1 = int(round(0.76 * h)), int(round(0.88 * h))
        best = (0.0, -1)
        for x in range(max(0, x0), min(w, x1)):
            c = [_lum((y * w + x) * 3) for y in range(cy0, cy1)]
            if not c:
                continue
            c_avg = sum(c) / len(c)
            c_std = (sum((v - c_avg) ** 2 for v in c) / len(c)) ** 0.5
            if c_std > 12.0:
                continue
            wings = [_lum((y * w + x) * 3) for y in range(wt0, wt1)] + [_lum((y * w + x) * 3) for y in range(wb0, wb1)]
            w_avg = sum(wings) / max(1, len(wings))
            contrast = abs(w_avg - c_avg)
            if contrast > best[0]:
                best = (contrast, x)
        return round(best[0], 1), best[1]

    margin_y = max(18, int(round(0.025 * h)))
    margin_x = max(18, int(round(0.025 * w)))
    raw_scores = {
        "bottom": _scan_horiz(h - margin_y, h - 2),
        "top": _scan_horiz(2, margin_y),
        "left": _scan_vert(2, margin_x),
        "right": _scan_vert(w - margin_x, w - 2),
    }
    scores = {k: v[0] for k, v in raw_scores.items()}
    best_edge = max(scores, key=lambda k: scores[k])
    best_score = scores[best_edge]
    detected_edge = best_edge if best_score >= min_contrast else "none"
    expected_score = scores[expected_edge]
    sideways_score = max(scores[perp_edges[0]], scores[perp_edges[1]])
    sideways_detected = sideways_score >= min_contrast and sideways_score > expected_score * 1.5
    upright_ok = (not sideways_detected) and (detected_edge in ("none", expected_edge))
    return {
        "ok": True,
        "expected_ori": int(expected_ori),
        "expected_edge": expected_edge,
        "edge": detected_edge,
        "scores": scores,
        "sideways_detected": sideways_detected,
        "upright_ok": upright_ok,
    }


def evaluate_bilibili_upright_orientation(
    feed_info: dict[str, Any],
    feed_path: Path,
    play_paths: Sequence[Path] = (),
    *,
    expected_ori: int = 1,
) -> dict[str, Any]:
    """Combine physical PNG aspect ratio with pixel-level Home Bar orientation anti-sideways check."""
    bili_aspect = float(feed_info.get("aspect_ratio") or 0.0)
    aspect_ok = 1.00 <= bili_aspect <= 1.25 and bool(feed_info.get("ok"))
    feed_orient = detect_home_bar_orientation(feed_path, expected_ori=expected_ori)
    play_orient: dict[str, Any] | None = None
    if play_paths:
        play_orient = detect_home_bar_orientation(play_paths[-1], expected_ori=expected_ori)
    sideways_detected = bool(feed_orient.get("sideways_detected")) or bool(
        play_orient and play_orient.get("sideways_detected")
    )
    orient_ok = bool(feed_orient.get("upright_ok")) and (
        True if play_orient is None else bool(play_orient.get("upright_ok"))
    )
    return {
        "expected_ori": int(expected_ori),
        "aspect_ok": aspect_ok,
        "sideways_detected": sideways_detected,
        "orient_ok": orient_ok,
        "upright_aspect_ok": aspect_ok and orient_ok and not sideways_detected,
        "feed": feed_orient,
        "play": play_orient,
    }


def _file_sha256_full(path: Path) -> str:
    """Return full 64-hex SHA-256 of a file, or empty string if missing."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _normalize_hash_lookup(hashes: Iterable[str] | None) -> tuple[set[str], set[str]]:
    """Split iterable of full (64-hex) or 16-hex prefix SHA-256 strings into lookup sets."""
    full_set: set[str] = set()
    prefix16_set: set[str] = set()
    if not hashes:
        return full_set, prefix16_set
    for raw_h in hashes:
        tok = str(raw_h or "").strip().lower()
        if not tok:
            continue
        if len(tok) >= 64:
            full_set.add(tok[:64])
            prefix16_set.add(tok[:16])
        elif len(tok) >= 16:
            prefix16_set.add(tok[:16])
    return full_set, prefix16_set


def evaluate_motion_sequence(
    frame_paths: list[Path],
    *,
    roi_norm: tuple[float, float, float, float] | None = None,
    min_mean_abs_diff: float = 1.5,
    max_psnr_db: float = 42.0,
    min_moving_pairs: int = 2,
    allow_leading_black: bool = False,
    prior_frame_hashes: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Evaluate consecutive playback frames for non-black content and sustained real video motion.

    Requires at least `min_moving_pairs` (default 2) CONSECUTIVE non-black frame pairs to exceed
    pixel-motion thresholds inside the central video ROI, rejecting one-shot control-bar fade-ins,
    non-consecutive fade-in/fade-out oscillations (`[T, F, T]`), black-to-poster transitions,
    static 00:00 placeholders, and Phase 98H frozen-swapchain loops (cyclic old-frame oscillation
    such as `A -> B -> A` or `A -> B -> C -> A`, insufficient unique frame hashes in the active
    window, or cross-stage stale frame hashes matching `prior_frame_hashes`). When
    `allow_leading_black=True`, leading black loading frames (e.g. player `00:00/00:00` before
    first decoded video frame) are excluded from the non-black motion streak while still requiring
    all subsequent frames to be non-black and to yield at least `min_moving_pairs` consecutive
    non-black moving pairs of strictly distinct, non-stale frames.
    """
    frame_info = [analyze_png(p, roi_norm=roi_norm) for p in frame_paths]
    frame_hashes: list[str] = []
    for p, fi in zip(frame_paths, frame_info):
        h_full = _file_sha256_full(p)
        frame_hashes.append(h_full)
        if h_full:
            fi["sha256_full"] = h_full
    leading_black = 0
    for fi in frame_info:
        if fi.get("ok"):
            break
        leading_black += 1

    pairs: list[dict[str, Any]] = []
    pair_flags: list[bool] = []
    for idx in range(len(frame_paths) - 1):
        m = compute_frame_motion(frame_paths[idx], frame_paths[idx + 1], roi_norm=roi_norm)
        m["pair"] = f"{frame_paths[idx].name}->{frame_paths[idx + 1].name}"
        both_nonblack = bool(frame_info[idx].get("ok")) and bool(frame_info[idx + 1].get("ok"))
        is_valid_move = (
            both_nonblack
            and bool(m.get("ok"))
            and float(m.get("mean_abs_diff", 0.0)) >= min_mean_abs_diff
            and float(m.get("psnr_db", 99.0)) <= max_psnr_db
        )
        m["nonblack_moving"] = is_valid_move
        pairs.append(m)
        pair_flags.append(is_valid_move)

    nonblack_count = sum(1 for fi in frame_info if fi.get("ok"))
    active_start = leading_black if allow_leading_black else 0
    active_indices = list(range(active_start, len(frame_paths)))
    active_frames = frame_info[active_start:]
    req_pairs = max(1, int(min_moving_pairs))
    active_nonblack_ok = len(active_frames) >= (req_pairs + 1) and all(
        fi.get("ok") for fi in active_frames
    )

    # Phase 98H: Full SHA-256 deduplication, non-adjacent cyclic-loop detection, and
    # cross-stage stale-frame rejection against frozen compositor swapchain buffers.
    active_hashes = [frame_hashes[i] for i in active_indices if frame_hashes[i]]
    unique_active_frames = len(set(active_hashes))
    seen_closed: set[str] = set()
    cyclic_hashes: list[str] = []
    prev_h: str | None = None
    for h in active_hashes:
        if prev_h is not None and h != prev_h:
            seen_closed.add(prev_h)
        if h in seen_closed and h not in cyclic_hashes:
            cyclic_hashes.append(h)
        prev_h = h
    cyclic_frame_repeat = bool(cyclic_hashes)

    prior_full, prior_prefix16 = _normalize_hash_lookup(prior_frame_hashes)
    stale_prior_frames: list[dict[str, str]] = []
    if prior_full or prior_prefix16:
        for idx in active_indices:
            h = frame_hashes[idx]
            if not h:
                continue
            if h in prior_full or h[:16] in prior_prefix16:
                stale_prior_frames.append({"frame": frame_paths[idx].name, "sha256": h[:16]})
    stale_prior_frame_detected = bool(stale_prior_frames)

    moving_count = sum(1 for flag in pair_flags if flag)
    max_consec = 0
    cur_consec = 0
    has_unique_moving_streak = False
    for idx, flag in enumerate(pair_flags):
        if flag:
            cur_consec += 1
            if cur_consec > max_consec:
                max_consec = cur_consec
            if cur_consec >= req_pairs:
                streak_start = idx - req_pairs + 1
                streak_hashes = [
                    frame_hashes[k]
                    for k in range(streak_start, streak_start + req_pairs + 1)
                    if frame_hashes[k]
                ]
                if len(streak_hashes) == (req_pairs + 1) and len(set(streak_hashes)) == (req_pairs + 1):
                    has_unique_moving_streak = True
        else:
            cur_consec = 0
    trailing_consec = cur_consec

    unique_frames_ok = unique_active_frames >= (req_pairs + 1) and has_unique_moving_streak
    motion_ok = (
        active_nonblack_ok
        and max_consec >= req_pairs
        and unique_frames_ok
        and not cyclic_frame_repeat
        and not stale_prior_frame_detected
    )
    rejection_reason: str | None = None
    if not motion_ok:
        if stale_prior_frame_detected:
            rejection_reason = "stale_prior_frame"
        elif cyclic_frame_repeat:
            rejection_reason = "cyclic_frame_repeat"
        elif active_nonblack_ok and max_consec >= req_pairs and not unique_frames_ok:
            rejection_reason = "insufficient_unique_frames"

    max_diff = max(
        (
            float(p.get("mean_abs_diff", 0.0))
            for i, p in enumerate(pairs)
            if p.get("ok") and bool(frame_info[i].get("ok")) and bool(frame_info[i + 1].get("ok"))
        ),
        default=0.0,
    )
    min_psnr = min(
        (
            float(p.get("psnr_db", 99.0))
            for i, p in enumerate(pairs)
            if p.get("ok") and bool(frame_info[i].get("ok")) and bool(frame_info[i + 1].get("ok"))
        ),
        default=99.0,
    )
    return {
        "ok": motion_ok,
        "frames_total": len(frame_paths),
        "frames_nonblack": nonblack_count,
        "leading_black_frames": leading_black,
        "unique_active_frames": unique_active_frames,
        "cyclic_frame_repeat": cyclic_frame_repeat,
        "cyclic_hashes": [h[:16] for h in cyclic_hashes],
        "stale_prior_frame_detected": stale_prior_frame_detected,
        "stale_prior_frames": stale_prior_frames,
        "rejection_reason": rejection_reason,
        "moving_pairs": moving_count,
        "max_consecutive_moving_pairs": max_consec,
        "trailing_consecutive_moving_pairs": trailing_consec,
        "min_moving_pairs_required": req_pairs,
        "max_mean_abs_diff": round(max_diff, 3),
        "min_psnr_db": round(min_psnr, 2),
        "frames": frame_info,
        "pairs": pairs,
    }


def sample_motion_with_tail_extension(
    *,
    capture_fn: Callable[[int], Path],
    sleep_fn: Callable[[float], Any] = time.sleep,
    roi_norm: tuple[float, float, float, float] | None = None,
    initial_frames: int = 3,
    max_extra_frames: int = 1,
    interval_s: float = 2.5,
    min_mean_abs_diff: float = 1.5,
    max_psnr_db: float = 42.0,
    min_moving_pairs: int = 2,
    allow_leading_black: bool = True,
    prior_frame_hashes: Iterable[str] | None = None,
) -> tuple[list[Path], dict[str, Any]]:
    """Capture playback frames and append bounded tail frame(s) only when tail motion is active.

    Defends against a single brief static/low-motion intro interval or a leading `00:00/00:00`
    black loading frame without ever relaxing the strict `>= min_moving_pairs` consecutive
    non-black central-ROI motion requirement.
    """
    n_init = max(2, int(initial_frames))
    frames: list[Path] = []
    for fi in range(1, n_init + 1):
        frames.append(capture_fn(fi))
        if fi < n_init:
            sleep_fn(interval_s)

    motion = evaluate_motion_sequence(
        frames,
        roi_norm=roi_norm,
        min_mean_abs_diff=min_mean_abs_diff,
        max_psnr_db=max_psnr_db,
        min_moving_pairs=min_moving_pairs,
        allow_leading_black=allow_leading_black,
        prior_frame_hashes=prior_frame_hashes,
    )
    extra_used = 0
    max_extra = max(0, int(max_extra_frames))
    req_pairs = max(1, int(min_moving_pairs))
    while not motion.get("ok") and extra_used < max_extra:
        if motion.get("cyclic_frame_repeat") or motion.get("stale_prior_frame_detected"):
            break
        trailing = int(motion.get("trailing_consecutive_moving_pairs") or 0)
        remaining = max_extra - extra_used
        # Extend ONLY when the tail is already in real non-black motion and remaining extra
        # frames can satisfy `req_pairs` consecutive moving pairs (never waste time or accept
        # frozen `[F, F]` or overlay-only `[T, F]` sequences).
        if trailing < 1 or (trailing + remaining) < req_pairs:
            break
        extra_used += 1
        sleep_fn(interval_s)
        frames.append(capture_fn(n_init + extra_used))
        motion = evaluate_motion_sequence(
            frames,
            roi_norm=roi_norm,
            min_mean_abs_diff=min_mean_abs_diff,
            max_psnr_db=max_psnr_db,
            min_moving_pairs=min_moving_pairs,
            allow_leading_black=allow_leading_black,
            prior_frame_hashes=prior_frame_hashes,
        )
    motion["extra_frames_captured"] = extra_used
    return frames, motion


def parse_last_orient_status(klog_text: str) -> dict[str, int] | None:
    """Return the latest parsed `Zizhan scene18: orient-status|boot orient state` record."""
    matches = list(RE_ORIENT_STATUS.finditer(klog_text or ""))
    if not matches:
        return None
    m = matches[-1]
    rec: dict[str, int] = {
        "locked": int(m.group(1)),
        "lock_ori": int(m.group(2)),
        "active_ori": int(m.group(3)),
        "cc_state": int(m.group(4)) if m.group(4) is not None else -1,
        "healed": int(m.group(5)) if m.group(5) is not None else 0,
        "fold_flag": int(m.group(6)) if m.group(6) is not None else -1,
    }
    if m.group(7) is not None:
        rec["home_ori"] = int(m.group(7))
    if m.group(8) is not None:
        rec["sb_ori"] = int(m.group(8))
    if m.group(9) is not None:
        rec["cc_ori"] = int(m.group(9))
    return rec


def extract_expected_bundle_id(target: str) -> str:
    """Resolve expected iOS bundle ID from a DELIVERY_APPS_18 target spec or Safari URL."""
    t = (target or "").strip()
    if t.startswith("bundle:"):
        return t[len("bundle:") :]
    if t.startswith("http://") or t.startswith("https://"):
        return "com.apple.mobilesafari"
    return t


def parse_audio_sessions(
    klog_text: str,
    *,
    allowed_session_ids: set[int] | list[int] | tuple[int, ...] | None = None,
    exclude_session_ids: set[int] | list[int] | tuple[int, ...] | None = None,
    require_started_in_slice: bool = False,
    filter_to_started_when_present: bool = False,
) -> dict[str, Any]:
    """Parse ZIZHAN_AUDIO_DAEMON PASS sessions from a full or stage-sliced klog string.

    When stage-sliced de-crosstalk is enabled (`require_started_in_slice=True`,
    `filter_to_started_when_present=True`, `allowed_session_ids`, or `exclude_session_ids`),
    delayed `session=<N> PASS` lines belonging to a prior stage are partitioned into
    `ignored_foreign_sessions` and never credited to the current stage.
    """
    text = klog_text or ""
    started_ids_raw = [int(m.group(1)) for m in RE_AUDIO_SESSION_START.finditer(text)]
    started_ids_unique = list(dict.fromkeys(started_ids_raw))
    exclude_set = {int(x) for x in exclude_session_ids} if exclude_session_ids else set()
    owned_started_ids = [sid for sid in started_ids_unique if sid not in exclude_set]
    owned_started_set = set(owned_started_ids)

    effective_allowed: set[int] | None
    if allowed_session_ids is not None:
        effective_allowed = {int(x) for x in allowed_session_ids} - exclude_set
        if require_started_in_slice:
            effective_allowed &= owned_started_set
    elif require_started_in_slice:
        effective_allowed = owned_started_set
    elif filter_to_started_when_present and owned_started_set:
        effective_allowed = owned_started_set
    else:
        effective_allowed = None

    audio_sessions: list[dict[str, Any]] = []
    ignored_foreign_sessions: list[dict[str, Any]] = []
    for m in RE_AUDIO_SESSION_PASS.finditer(text):
        lr_l = int(m.group(4)) if m.group(4) is not None else int(m.group(6))
        lr_r = int(m.group(5)) if m.group(5) is not None else int(m.group(6))
        rec = {
            "session": int(m.group(1)),
            "has_out": int(m.group(2)),
            "nonzero": int(m.group(3)),
            "max_l": lr_l,
            "max_r": lr_r,
            "starved": int(m.group(7)),
        }
        sid = rec["session"]
        if sid in exclude_set or (effective_allowed is not None and sid not in effective_allowed):
            ignored_foreign_sessions.append(rec)
        else:
            audio_sessions.append(rec)

    passed_owned_ids = {s["session"] for s in audio_sessions}
    active_session_ids = [sid for sid in owned_started_ids if sid not in passed_owned_ids]
    nonzero_pcm_sessions = [
        s for s in audio_sessions if s["has_out"] >= 1 and s["nonzero"] > 0 and (s["max_l"] > 0 or s["max_r"] > 0)
    ]
    stereo_pcm_sessions = [
        s for s in nonzero_pcm_sessions if s["max_l"] > 0 and s["max_r"] > 0
    ]
    return {
        "ok": len(nonzero_pcm_sessions) >= 1,
        "stereo_ok": len(stereo_pcm_sessions) >= 1,
        "session_starts": len(started_ids_raw),
        "started_session_ids": owned_started_ids,
        "active_session_ids": active_session_ids,
        "sessions_total": len(audio_sessions),
        "nonzero_sessions": len(nonzero_pcm_sessions),
        "stereo_sessions": len(stereo_pcm_sessions),
        "sessions": audio_sessions[-10:],
        "ignored_foreign_sessions": ignored_foreign_sessions[-10:],
    }


def analyze_stage_klog_safari(
    stage_klog: str,
    *,
    prior_klog: str | None = None,
    require_started_in_slice: bool | None = None,
) -> dict[str, Any]:
    """Audit Safari stage klog slice for WebKit/VPU activity and Safari's own non-zero PCM."""
    text = stage_klog or ""
    exclude_ids = (
        {int(m.group(1)) for m in RE_AUDIO_SESSION_START.finditer(prior_klog)}
        if prior_klog is not None
        else None
    )
    req_started = (
        bool(require_started_in_slice)
        if require_started_in_slice is not None
        else (prior_klog is not None)
    )
    pcm = parse_audio_sessions(
        text,
        exclude_session_ids=exclude_ids,
        require_started_in_slice=req_started,
        filter_to_started_when_present=True,
    )
    vpu_hits = len(RE_VPU_ACTIVE.findall(text))
    webkit_hits = len(RE_WEBKIT_OR_MEDIA.findall(text))
    webkit_playback_hits = len(RE_WEBKIT_AUDIO_PLAYBACK.findall(text))
    return {
        "bytes": len(text),
        "webkit_media_hits": webkit_hits,
        "webkit_playback_hits": webkit_playback_hits,
        "vpu_active_count": vpu_hits,
        "audio_pcm": pcm,
        "ok": webkit_hits >= 1 and bool(pcm.get("ok")),
    }


def analyze_stage_klog_bilibili(
    stage_klog: str,
    *,
    prior_klog: str | None = None,
    require_started_in_slice: bool | None = None,
) -> dict[str, Any]:
    """Audit native Bilibili stage klog slice for Bilibili audio activation and stereo non-zero PCM."""
    text = stage_klog or ""
    exclude_ids = (
        {int(m.group(1)) for m in RE_AUDIO_SESSION_START.finditer(prior_klog)}
        if prior_klog is not None
        else None
    )
    req_started = (
        bool(require_started_in_slice)
        if require_started_in_slice is not None
        else (prior_klog is not None)
    )
    pcm = parse_audio_sessions(
        text,
        exclude_session_ids=exclude_ids,
        require_started_in_slice=req_started,
        filter_to_started_when_present=True,
    )
    bili_audio_hits = len(RE_BILI_AUDIO.findall(text))
    bili_compat_hits = len(RE_BILI_COMPAT.findall(text))
    return {
        "bytes": len(text),
        "bili_audio_active_hits": bili_audio_hits,
        "bili_compat_hits": bili_compat_hits,
        "audio_pcm": pcm,
        "ok": bool(pcm.get("stereo_ok")) and (bili_audio_hits >= 1 or bili_compat_hits >= 1),
    }


def analyze_stage_klog_camera(stage_klog: str) -> dict[str, Any]:
    """Audit Camera->Photos stage klog slice for fresh PHOTO_EXIF (never conflating CompatSuite)."""
    text = stage_klog or ""
    open_pass = len(RE_CAM_OPEN_PASS.findall(text))
    photo_exif = len(RE_CAM_PHOTO_EXIF.findall(text))
    imx_locked = len(RE_CAM_IMX766_LOCKED.findall(text))
    return {
        "bytes": len(text),
        "open_pass_count": open_pass,
        "photo_exif_count": photo_exif,
        "imx766_locked_count": imx_locked,
        "ok": open_pass >= 1 and photo_exif >= 1,
    }


class IncrementalKlogCollector:
    """Lossless incremental klog stitcher using debugd `X-Zizhan-Next-Seq` cursors.

    Pulling early after boot and between every major pillar prevents the 2 MiB kernel
    console ring from wrapping away early boot invariants (`ZIZHAN_AUDIO_PRM: mode=42`,
    `ZIZHAN_DAILY`) while providing exact byte-offset stage slices for per-pillar auditing.
    """

    def __init__(
        self,
        fetch_chunk_fn: Callable[[int, int], tuple[bytes, int, int, int]],
        *,
        max_chunk_bytes: int = 65536,
    ) -> None:
        self._fetch_chunk = fetch_chunk_fn
        self._max_chunk_bytes = max_chunk_bytes
        self.next_seq: int = 0
        self.total_seq: int = 0
        self.dropped_total: int = 0
        self.pulls: int = 0
        self._buf = bytearray()
        self.marks: dict[str, int] = {}

    def pull(self, *, max_chunks: int = 128) -> int:
        """Pull all unread console bytes starting from `self.next_seq`."""
        self.pulls += 1
        added = 0
        for _ in range(max_chunks):
            raw, nseq, tseq, dropped = self._fetch_chunk(self.next_seq, self._max_chunk_bytes)
            if dropped > 0:
                self.dropped_total += dropped
            if raw:
                self._buf.extend(raw)
                added += len(raw)
            self.total_seq = max(self.total_seq, tseq)
            if nseq <= self.next_seq:
                break
            self.next_seq = nseq
            if nseq >= tseq:
                break
        return added

    def mark(self, name: str, *, pull_first: bool = True) -> int:
        if pull_first:
            self.pull()
        off = len(self._buf)
        self.marks[name] = off
        return off

    def slice_text(self, start_off: int, end_off: int | None = None) -> str:
        end = len(self._buf) if end_off is None else end_off
        return bytes(self._buf[max(0, start_off) : max(0, end)]).decode("latin-1", errors="replace")

    def full_bytes(self) -> bytes:
        return bytes(self._buf)

    def full_text(self) -> str:
        return bytes(self._buf).decode("latin-1", errors="replace")

    def stats(self) -> dict[str, Any]:
        return {
            "total_bytes": len(self._buf),
            "next_seq": self.next_seq,
            "total_seq": self.total_seq,
            "pulls": self.pulls,
            "dropped_total": self.dropped_total,
            "marks": dict(self.marks),
        }


def wait_for_stage_audio_pass(
    klog_collector: IncrementalKlogCollector,
    stage_start_off: int,
    *,
    min_wait_s: float = 3.5,
    max_wait_s: float = STAGE_AUDIO_STOP_IO_MAX_WAIT_S,
    poll_interval_s: float = 1.0,
    nudge_after_s: float = 6.0,
    require_stereo: bool = False,
    nudge_fn: Callable[[], Any] | None = None,
    sleep_fn: Callable[[float], Any] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Wait for audio session(s) started in `[stage_start_off, ...]` to flush `PASS` via StopIO.

    De-crosstalk invariant (Phase 98F):
      - Excludes session IDs started prior to `stage_start_off` and requires `session=<N> PASS`
        to match a `session=<N> start` opened within this stage slice (`require_started_in_slice=True`).
      - Continues polling (up to `max_wait_s`, default 20.0 s to cover iPadOS 18 WebKit.GPU/audiomxd
        ~13.5 s StopIO idle tail) while any stage-owned session remains unclosed (`active_session_ids`),
        so delayed StopIO never leaks into the next stage or triggers premature exit.
    """
    t0 = monotonic_fn()
    if min_wait_s > 0:
        sleep_fn(min_wait_s)
    prior_text = klog_collector.slice_text(0, stage_start_off)
    prior_started_ids = {int(m.group(1)) for m in RE_AUDIO_SESSION_START.finditer(prior_text)}
    pcm = parse_audio_sessions(
        "",
        exclude_session_ids=prior_started_ids,
        require_started_in_slice=True,
    )
    nudged = False
    while True:
        klog_collector.pull()
        stage_text = klog_collector.slice_text(stage_start_off)
        pcm = parse_audio_sessions(
            stage_text,
            exclude_session_ids=prior_started_ids,
            require_started_in_slice=True,
        )
        target_ok = bool(pcm.get("stereo_ok")) if require_stereo else bool(pcm.get("ok"))
        has_active = bool(pcm.get("active_session_ids"))
        if target_ok and not has_active:
            return pcm
        elapsed = monotonic_fn() - t0
        if elapsed >= max_wait_s:
            return pcm
        if not nudged and nudge_fn is not None and elapsed >= nudge_after_s:
            nudge_fn()
            nudged = True
        sleep_fn(poll_interval_s)


def analyze_delivery_klog(klog_text: str) -> dict[str, Any]:
    """Extract Wi-Fi DHCP, BT IBS, GPU BO pool, audio dry-run/PCM, VPU, Camera, spawns, and OBS-01."""
    text = klog_text or ""

    dhcp_matches = list(RE_WIFI_DHCP_ACK.finditer(text))
    dhcp_acks = [
        {"link": int(m.group(1)), "mode": m.group(2), "ack_ms": int(m.group(3))}
        for m in dhcp_matches
    ]

    bt_ibs_matches = list(RE_BT_IBS.finditer(text))
    bt_ibs_last = None
    if bt_ibs_matches:
        m = bt_ibs_matches[-1]
        bt_ibs_last = {
            "rx": int(m.group(1)),
            "tx": int(m.group(2)),
            "wakes": int(m.group(3)),
            "fail": int(m.group(4)),
        }
    bt_attached = bool(RE_BT_ATTACH.search(text)) or (bt_ibs_last is not None)
    bt_ibs_ok = bt_attached and (bt_ibs_last is None or bt_ibs_last["fail"] == 0)

    bo_matches = list(RE_GPU_BO.finditer(text))
    bo_pool_mib = 0
    bo_peak_mib = 0
    bo_fell_back_max = 0
    bo_scattered_max = 0
    for m in bo_matches:
        bo_pool_mib = max(bo_pool_mib, int(m.group(1)))
        bo_peak_mib = max(bo_peak_mib, int(m.group(3)))
        bo_fell_back_max = max(bo_fell_back_max, int(m.group(5)))
        if m.group(6) is not None:
            bo_scattered_max = max(bo_scattered_max, int(m.group(6)))
    # Align with run-wave-tier2-apps15.py: allow normal early scatter-gather (+7 spans), require fell_back==0
    bo_pool_ok = bool(bo_matches) and bo_pool_mib >= 1536 and bo_fell_back_max == 0

    prm42_seen = bool(RE_AUDIO_PRM_42.search(text))
    dry1_seen = bool(RE_AUDIO_DRY_1.search(text))
    live_audio_forbidden_hits = len(RE_AUDIO_LIVE_FORBIDDEN.findall(text))
    silence_invariant_ok = prm42_seen and dry1_seen and live_audio_forbidden_hits == 0

    audio_pcm = parse_audio_sessions(text)
    bindfs_matches = list(RE_AUDIO_HAL_BINDFS.finditer(text))
    bindfs_observed = len(bindfs_matches) > 0
    bindfs_result = int(bindfs_matches[-1].group(1)) if bindfs_matches else None
    bindfs_errno = int(bindfs_matches[-1].group(2)) if bindfs_matches else None
    bindfs_failed = any(
        int(m.group(1)) != 0 or int(m.group(2)) != 0 for m in bindfs_matches
    )
    factory_accepted_count = len(RE_AUDIO_HAL_FACTORY_ACCEPTED.findall(text))
    factory_accepted = factory_accepted_count > 0
    has_early_boot = bool(RE_BOOT_BANNER.search(text)) or bindfs_observed
    audio_hal_not_loaded = bool(has_early_boot and not bindfs_failed and not factory_accepted)
    audio_hal_ok = (not bindfs_failed) and (factory_accepted if has_early_boot else True)
    spawned_bundles = sorted({m.group(1) for m in RE_UIKIT_SPAWN.finditer(text)})

    vpu_active_count = len(RE_VPU_ACTIVE.findall(text))
    webkit_media_hits = len(RE_WEBKIT_OR_MEDIA.findall(text))
    bili_audio_active_hits = len(RE_BILI_AUDIO.findall(text))
    bili_compat_hits = len(RE_BILI_COMPAT.findall(text))

    cam_open_pass_count = len(RE_CAM_OPEN_PASS.findall(text))
    cam_photo_exif_count = len(RE_CAM_PHOTO_EXIF.findall(text))
    cam_imx766_locked_count = len(RE_CAM_IMX766_LOCKED.findall(text))

    obs01_saved_vals = [int(m.group(1)) for m in RE_OBS01_SAVED.finditer(text)]
    obs01_wake_120hz_count = len(RE_OBS01_WAKE_120HZ.findall(text))
    asleep_ms_vals = [int(m.group(1)) for m in RE_SLEEP_ASLEEP_MS.finditer(text)]

    return {
        "wifi_dhcp": {
            "ok": len(dhcp_acks) >= 1,
            "ack_count": len(dhcp_acks),
            "last": dhcp_acks[-1] if dhcp_acks else None,
        },
        "bt_ibs": {
            "ok": bt_ibs_ok,
            "attached": bt_attached,
            "samples": len(bt_ibs_matches),
            "last": bt_ibs_last,
        },
        "gpu_bo_pool": {
            "ok": bo_pool_ok,
            "samples": len(bo_matches),
            "pool_mib": bo_pool_mib,
            "peak_mib": bo_peak_mib,
            "fell_back_max": bo_fell_back_max,
            "scattered_max": bo_scattered_max,
        },
        "silence_invariant": {
            "ok": silence_invariant_ok,
            "prm42_seen": prm42_seen,
            "amp_dry1_seen": dry1_seen,
            "live_audio_forbidden_hits": live_audio_forbidden_hits,
        },
        "audio_hal": {
            "ok": audio_hal_ok,
            "bindfs_observed": bindfs_observed,
            "bindfs_result": bindfs_result,
            "bindfs_errno": bindfs_errno,
            "bindfs_failed": bindfs_failed,
            "factory_accepted_count": factory_accepted_count,
            "factory_accepted": factory_accepted,
            "has_early_boot": has_early_boot,
            "not_loaded": audio_hal_not_loaded,
        },
        "audio_pcm": audio_pcm,
        "spawned_bundles": spawned_bundles,
        "video_pipeline": {
            "vpu_active_count": vpu_active_count,
            "webkit_media_hits": webkit_media_hits,
            "bili_audio_active_hits": bili_audio_active_hits,
            "bili_compat_hits": bili_compat_hits,
        },
        "camera": {
            "open_pass_count": cam_open_pass_count,
            "photo_exif_count": cam_photo_exif_count,
            "imx766_locked_count": cam_imx766_locked_count,
        },
        "obs01_sleep": {
            "saved_max": max(obs01_saved_vals, default=0),
            "saved_samples": len(obs01_saved_vals),
            "wake_120hz_rc0_count": obs01_wake_120hz_count,
            "asleep_ms_samples": asleep_ms_vals,
            "ok": (max(obs01_saved_vals, default=0) >= 48) or (obs01_wake_120hz_count >= 1),
        },
    }


def evaluate_delivery_gate_verdict(
    *,
    apps_18_report: dict[str, Any],
    safari_av: dict[str, Any],
    bilibili_av: dict[str, Any],
    camera_photos: dict[str, Any],
    outer_sleep: dict[str, Any],
    klog_invariants: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_rc: int,
    doctor_report: dict[str, Any],
    crash_triage_rc: int,
    crash_triage_report: dict[str, Any],
    require_cam_ife0_lock: bool = False,
    boot_orient_status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute strict quantitative PASS/FAIL verdict across every delivery gate pillar."""
    reasons: list[str] = []

    # Phase 101A Gate #7: When live boot_orient_status is provided (always passed in main()),
    # unfolded cold boot BEFORE any op=accel must natively unlock & land upright wori=4.
    if boot_orient_status is not None:
        if boot_orient_status.get("locked") != 0:
            reasons.append(f"boot_orient_locked:{boot_orient_status}")
        if boot_orient_status.get("active_ori") != 4:
            reasons.append(f"boot_orient_not_upright_wori4:{boot_orient_status}")
        for wk in ("home_ori", "sb_ori"):
            wv = boot_orient_status.get(wk)
            if wv is not None and int(wv) > 0 and int(wv) != 4:
                reasons.append(f"boot_orient_window_mismatch:{wk}={wv}")

    apps_total = int(apps_18_report.get("total") or 0)
    apps_ok = int(apps_18_report.get("nonblack_ok") or 0)
    if apps_total < 18 or apps_ok < apps_total:
        reasons.append(f"apps_18_incomplete:{apps_ok}/{apps_total}")
    missing_spawns = list(apps_18_report.get("missing_spawns") or [])
    if missing_spawns:
        reasons.append(f"apps_18_missing_spawns:{','.join(missing_spawns)}")
    transition_failed = list(apps_18_report.get("transition_failed") or [])
    if transition_failed:
        reasons.append(f"apps_18_transition_stale:{','.join(transition_failed)}")

    safari_motion = safari_av.get("motion") or {}
    if not safari_motion.get("ok"):
        saf_extra = ""
        if safari_motion.get("rejection_reason"):
            saf_extra = f",reason={safari_motion.get('rejection_reason')}"
        reasons.append(
            f"safari_video_no_motion:pairs={safari_motion.get('moving_pairs')},"
            f"diff={safari_motion.get('max_mean_abs_diff')},psnr={safari_motion.get('min_psnr_db')}{saf_extra}"
        )
    safari_stage = safari_av.get("stage_klog")
    if isinstance(safari_stage, dict):
        if int(safari_stage.get("webkit_media_hits") or 0) < 1:
            reasons.append("safari_stage_webkit_or_vpu_missing")
        if not (safari_stage.get("audio_pcm") or {}).get("ok"):
            reasons.append(
                f"safari_stage_audio_pcm_missing:nonzero={(safari_stage.get('audio_pcm') or {}).get('nonzero_sessions')}"
            )
    elif int((klog_invariants.get("video_pipeline") or {}).get("webkit_media_hits") or 0) < 1:
        reasons.append("safari_webkit_or_vpu_missing_in_klog")

    bili_motion = bilibili_av.get("motion") or {}
    if not bili_motion.get("ok"):
        bili_extra = ""
        if bili_motion.get("rejection_reason"):
            bili_extra = f",reason={bili_motion.get('rejection_reason')}"
        reasons.append(
            f"bilibili_video_no_motion:pairs={bili_motion.get('moving_pairs')},"
            f"diff={bili_motion.get('max_mean_abs_diff')},psnr={bili_motion.get('min_psnr_db')}{bili_extra}"
        )
    bili_orient_check = bilibili_av.get("orientation_check")
    if isinstance(bili_orient_check, dict) and bili_orient_check.get("sideways_detected"):
        reasons.append(
            f"bilibili_sideways_90deg:feed_edge={(bili_orient_check.get('feed') or {}).get('edge')},"
            f"play_edge={(bili_orient_check.get('play') or {}).get('edge')},"
            f"expected_ori={bili_orient_check.get('expected_ori')}"
        )
    if not bilibili_av.get("upright_aspect_ok", False):
        reasons.append("bilibili_aspect_ratio_invalid")
    bili_stage = bilibili_av.get("stage_klog")
    if isinstance(bili_stage, dict):
        if not (bili_stage.get("audio_pcm") or {}).get("stereo_ok"):
            reasons.append(
                f"bilibili_stage_stereo_pcm_missing:stereo={(bili_stage.get('audio_pcm') or {}).get('stereo_sessions')}"
            )
        if int(bili_stage.get("bili_audio_active_hits") or 0) < 1 and int(bili_stage.get("bili_compat_hits") or 0) < 1:
            reasons.append("bilibili_stage_audio_or_compat_missing")

    audio_pcm = klog_invariants.get("audio_pcm") or {}
    if not audio_pcm.get("ok") or not audio_pcm.get("stereo_ok"):
        reasons.append(
            f"audio_pcm_nonzero_missing:nonzero_sessions={audio_pcm.get('nonzero_sessions')},stereo={audio_pcm.get('stereo_sessions')}"
        )

    if not camera_photos.get("viewfinder_ok"):
        reasons.append("camera_viewfinder_blank_or_missing")
    if not camera_photos.get("thumb_updated"):
        reasons.append(f"camera_thumb_not_updated:{camera_photos.get('thumb_diff')}")
    if not camera_photos.get("photos_opened") or camera_photos.get("opened_via") != "camera_thumb":
        reasons.append(
            f"camera_thumb_to_photos_failed:opened={camera_photos.get('photos_opened')},via={camera_photos.get('opened_via')}"
        )
    cam_stage = camera_photos.get("stage_klog")
    if isinstance(cam_stage, dict):
        if int(cam_stage.get("photo_exif_count") or 0) < 1:
            reasons.append("camera_stage_photo_exif_missing")
        if int(cam_stage.get("open_pass_count") or 0) < 1:
            reasons.append("camera_stage_open_pass_missing")
    if require_cam_ife0_lock and int((klog_invariants.get("camera") or {}).get("imx766_locked_count") or 0) < 1:
        reasons.append("cam_ife0_imx766_lock_missing")

    if not outer_sleep.get("outer_ok"):
        reasons.append("outer_cover_shots_failed")
    if not outer_sleep.get("sleep_wake_ok"):
        reasons.append("deep_sleep_wake_failed")
    if not (klog_invariants.get("obs01_sleep") or {}).get("ok"):
        reasons.append("obs01_display_power_invariant_missing")

    if not (klog_invariants.get("wifi_dhcp") or {}).get("ok"):
        reasons.append("wifi_dhcp_ack_missing")
    if not (klog_invariants.get("bt_ibs") or {}).get("ok"):
        reasons.append("bt_ibs_invariant_failed")
    if not (klog_invariants.get("gpu_bo_pool") or {}).get("ok"):
        reasons.append(f"gpu_bo_pool_failed:{klog_invariants.get('gpu_bo_pool')}")
    if not (klog_invariants.get("silence_invariant") or {}).get("ok"):
        reasons.append(f"silence_invariant_failed:{klog_invariants.get('silence_invariant')}")
    audio_hal = klog_invariants.get("audio_hal")
    if isinstance(audio_hal, dict):
        if audio_hal.get("bindfs_failed"):
            reasons.append(
                f"audio_hal_bindfs_failed:result={audio_hal.get('bindfs_result')},errno={audio_hal.get('bindfs_errno')}"
            )
        elif audio_hal.get("not_loaded") or (audio_hal.get("has_early_boot") and not audio_hal.get("factory_accepted")):
            reasons.append("audio_hal_not_loaded:missing_AudioServerPlugIn_factory_accepted")
        elif not audio_hal.get("ok", True):
            reasons.append("audio_hal_not_loaded")

    m_cr = RE_HEALTH_CRASHES.search(health_text or "")
    health_crashes = int(m_cr.group(1)) if m_cr else -1
    if health_rc != 0 or bool(RE_HEALTH_FAIL.search(health_text or "")):
        reasons.append(f"zctl_health_failed:rc={health_rc}")

    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "UNKNOWN")
    redlines = doctor_report.get("redlines") or {}
    redline_cats = redlines.get("categories") if isinstance(redlines.get("categories"), dict) else redlines
    failed_redlines = [
        k for k, v in redline_cats.items()
        if isinstance(v, dict) and (v.get("failed") or int(v.get("count") or 0) > 0)
    ]
    if doctor_rc != 0 or doc_verdict != "PASS" or failed_redlines:
        reasons.append(f"klog_doctor_failed:rc={doctor_rc},verdict={doc_verdict},redlines={failed_redlines}")
    comp_stall = doctor_report.get("compositor_stall")
    comp_stall_detected = isinstance(comp_stall, dict) and comp_stall.get("detected") is True
    if comp_stall_detected:
        reasons.append(f"compositor_stall_detected:{comp_stall.get('max_streak_frames')}")

    blocking_crashes = int(crash_triage_report.get("blocking_crash_count") or 0)
    if crash_triage_rc != 0 or blocking_crashes > 0:
        reasons.append(f"crash_triage_failed:rc={crash_triage_rc},blocking={blocking_crashes}")

    return {
        "verdict": "PASS" if not reasons else "FAIL",
        "reasons": reasons,
        "apps_18": f"{apps_ok}/{apps_total}",
        "health_crashes": health_crashes,
        "blocking_crashes": blocking_crashes,
        "doctor_verdict": doc_verdict,
        "failed_redlines": failed_redlines,
        "compositor_stall_detected": comp_stall_detected,
    }


def _resolve_boot_via_default(env: dict[str, str] | None = None) -> str:
    environ = os.environ if env is None else env
    raw = str(environ.get("ZIZHAN_BOOT_VIA") or "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def run_dry_run_preflight(
    *,
    image: Path,
    stock_boot: Path,
    src_root: Path,
    env: dict[str, str],
    expected_sha256_prefix: str = "",
    check_handoff: bool = True,
    allow_cam_ife0: bool = True,
    allow_outer_o2: bool = False,
    boot_via: str = "usb-attach",
    return_via: str | None = None,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
) -> dict[str, Any]:
    """Run complete offline preflight checks without touching any phone/USB/LAN."""
    errors: list[str] = []
    checks: dict[str, Any] = {}

    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(boot_via, return_via, env=env)
    daily_boot_via = "esp-boot" if boot_via == "esp-boot" else "boot-sh"
    zero_abl_return = (boot_via == "esp-boot") or (effective_return_via == "reboot-android")

    img_ok, img_why, img_meta = verify_silent_image(
        image, allow_cam_ife0=allow_cam_ife0, allow_outer_o2=allow_outer_o2
    )
    img_sha = _sha256_file(image) if image.is_file() else ""
    sha_ok = (not expected_sha256_prefix) or img_sha.startswith(expected_sha256_prefix)
    checks["image"] = {
        "ok": img_ok and sha_ok,
        "path": str(image),
        "reason": img_why,
        "sha256": img_sha[:16] if img_sha else "",
        "sha256_full": img_sha,
        "expected_sha256_prefix": expected_sha256_prefix,
        "sha256_ok": sha_ok,
        **img_meta,
    }
    if not img_ok:
        errors.append(f"silent_image_gate:{img_why}")
    if not sha_ok:
        errors.append(f"image_sha256_mismatch:expected={expected_sha256_prefix},actual={img_sha[:16]}")

    # Canonical silence gate via daily-use-regression.py --mode smoke --require-silent-bootargs --dry-run
    reg_script = REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"
    if image.is_file() and reg_script.is_file():
        reg_cmd = [
            sys.executable,
            str(reg_script),
            "--mode",
            "smoke",
            "--require-silent-bootargs",
            "--boot-via",
            daily_boot_via,
            "--return-via",
            effective_return_via,
            "--image",
            str(image),
            "--dry-run",
        ]
        if allow_outer_o2:
            reg_cmd.append("--allow-outer-o2")
        pf = run_cmd_fn(reg_cmd, env=env, timeout=30)
        pf_ok = int(getattr(pf, "returncode", 1)) == 0
        checks["daily_use_regression_smoke"] = {
            "ok": pf_ok,
            "rc": int(getattr(pf, "returncode", 1)),
            "output": (getattr(pf, "stdout", "") + getattr(pf, "stderr", "")).strip()[:240],
        }
        if not pf_ok:
            errors.append(f"daily_use_regression_smoke_failed:rc={getattr(pf, 'returncode', 1)}")
    else:
        checks["daily_use_regression_smoke"] = {"ok": False, "reason": "missing_image_or_script"}
        errors.append("daily_use_regression_smoke_missing")

    # Zero-ABL esp-boot offline preflight when --boot-via esp-boot is selected
    if boot_via == "esp-boot":
        esp_script = REPO_ROOT / "tools/zizhan/mac/esp-boot.py"
        if image.is_file() and esp_script.is_file():
            ep_cmd = [
                sys.executable,
                str(esp_script),
                "preflight",
                "--image",
                str(image),
            ]
            if allow_outer_o2:
                ep_cmd.append("--allow-outer-o2")
            ep = run_cmd_fn(ep_cmd, env=env, timeout=30)
            ep_ok = int(getattr(ep, "returncode", 1)) == 0
            checks["esp_boot_preflight"] = {
                "ok": ep_ok,
                "rc": int(getattr(ep, "returncode", 1)),
                "output": (getattr(ep, "stdout", "") + getattr(ep, "stderr", "")).strip()[:240],
            }
            if not ep_ok:
                errors.append(f"esp_boot_preflight_failed:rc={getattr(ep, 'returncode', 1)}")
        else:
            checks["esp_boot_preflight"] = {"ok": False, "reason": "missing_image_or_script"}
            errors.append("esp_boot_preflight_missing")

    # Verify required sibling toolchain files exist
    tool_dir = REPO_ROOT / "tools/zizhan/mac"
    missing_tools = [t for t in REQUIRED_SIBLING_TOOLS if not (tool_dir / t).is_file()]
    checks["toolchain"] = {
        "ok": len(missing_tools) == 0,
        "checked": len(REQUIRED_SIBLING_TOOLS),
        "missing": missing_tools,
    }
    if missing_tools:
        errors.append(f"missing_tools:{','.join(missing_tools)}")

    # Verify stock Android rollback boot image (optional when zero-ABL return-android is active)
    sb_present = stock_boot.is_file() and stock_boot.stat().st_size > 0
    sb_ok = sb_present or zero_abl_return
    checks["stock_boot"] = {
        "ok": sb_ok,
        "present": sb_present,
        "skipped_for_zero_abl_return": bool(zero_abl_return and not sb_present),
        "path": str(stock_boot),
        "bytes": stock_boot.stat().st_size if stock_boot.is_file() else 0,
    }
    if not sb_ok:
        errors.append(f"missing_stock_boot:{stock_boot}")

    # Handoff SHA-256 consistency check (via lan-rescue.py verify_handoff_hashes)
    if check_handoff:
        try:
            lr = _load_sibling_module("lan-rescue.py")
            hc = lr.verify_handoff_hashes(src_root)
            checks["handoff_consistency"] = hc
            if not hc.get("ok"):
                errors.append(f"handoff_consistency_failed:{hc.get('mismatches')}")
        except Exception as exc:
            checks["handoff_consistency"] = {"ok": False, "error": str(exc)}
            errors.append(f"handoff_consistency_error:{exc}")
    else:
        checks["handoff_consistency"] = {"ok": True, "skipped": True}

    ok = len(errors) == 0
    return {
        "ok": ok,
        "status": "DRY_RUN OK" if ok else "DRY_RUN FAILED",
        "boot_via": boot_via,
        "return_via": effective_return_via,
        "zero_abl_fastboot": boot_via == "esp-boot",
        "zero_abl_return": zero_abl_return,
        "errors": errors,
        "checks": checks,
    }


def _run_gate_postprocessors(
    *,
    klog_path: Path,
    out_dir: Path,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
) -> tuple[int, dict[str, Any], int, dict[str, Any]]:
    """Run zizhan-klog-doctor.py --strict --strict-compositor-stall and zizhan-crash-triage.py, emitting JSON artifacts."""
    doctor_json = out_dir / "doctor.json"
    doc_p = run_cmd_fn(
        [
            sys.executable,
            str(REPO_ROOT / "tools/zizhan/mac/zizhan-klog-doctor.py"),
            "--strict",
            "--require-audio-hal",
            "--strict-compositor-stall",
            "--quiet",
            str(klog_path),
            "--json",
            str(doctor_json),
        ],
        env=env,
        timeout=60,
    )
    doc_rc = int(getattr(doc_p, "returncode", 1))
    doc_obj: dict[str, Any] = {}
    if doctor_json.is_file():
        try:
            doc_obj = json.loads(doctor_json.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            doc_obj = {"overall_verdict": "PARSE_ERROR"}
    else:
        doc_obj = {"overall_verdict": "MISSING_OUTPUT"}
        _write_json_atomic(doctor_json, doc_obj)

    triage_json = out_dir / "crash-triage.json"
    tri_p = run_cmd_fn(
        [
            sys.executable,
            str(REPO_ROOT / "tools/zizhan/mac/zizhan-crash-triage.py"),
            str(klog_path),
            "--json",
            str(triage_json),
            "--quiet",
        ],
        env=env,
        timeout=60,
    )
    tri_rc = int(getattr(tri_p, "returncode", 1))
    tri_obj: dict[str, Any] = {}
    if triage_json.is_file():
        try:
            tri_obj = json.loads(triage_json.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            tri_obj = {"crash_count": -1, "blocking_crash_count": 1}
    else:
        tri_obj = {"crash_count": 0, "blocking_crash_count": 0}
        _write_json_atomic(triage_json, tri_obj)

    return doc_rc, doc_obj, tri_rc, tri_obj


def run_audio_timeline_telemetry(
    *,
    out_dir: Path,
    klog_path: Path | None = None,
    summary: dict[str, Any] | None = None,
    load_module_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Invoke zizhan-audio-timeline.py to emit audio-timeline.json and compact summary fields.

    Pure stdlib, read-only klog analysis; catches any unexpected error as a warning so it
    never crashes or disrupts the delivery-gate wave wrap-up.
    """
    loader = load_module_fn or _load_sibling_module
    try:
        tl_mod = loader("zizhan-audio-timeline.py")
        target: Path | None = None
        if klog_path is not None and klog_path.is_file() and klog_path.parent != out_dir:
            target = klog_path
        elif out_dir.is_dir():
            try:
                tl_mod.discover_klog_files(out_dir)
                target = out_dir
            except FileNotFoundError:
                target = klog_path if (klog_path is not None and klog_path.is_file()) else None
        elif klog_path is not None and klog_path.is_file():
            target = klog_path

        if target is None:
            raise FileNotFoundError(f"no klog input available for audio timeline in {out_dir.name}")

        report = tl_mod.analyze_path(target)
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(out_dir / "audio-timeline.json", report)

        hm = report.get("hal_mount") or {}
        ds = report.get("daemon_summary") or {}
        avt = (report.get("av_session_events") or {}).get("totals") or {}
        sp = report.get("start_probes") or {}
        pp = report.get("play_problems") or {}
        dg = report.get("diagnosis") or {}
        compact: dict[str, Any] = {
            "ok": True,
            "artifact": "audio-timeline.json",
            "verdict": dg.get("verdict"),
            "bindfs_ok": bool(hm.get("bindfs_ok")),
            "hal_loaded": bool(hm.get("audio_hal_loaded")),
            "routing_mode": hm.get("routing_mode"),
            "playback_startio_pass": int(ds.get("playback_pass_count") or 0),
            "playback_stereo_pass": int(ds.get("playback_stereo_pass_count") or 0),
            "max_playback_nonzero_pcm": int(ds.get("max_playback_nonzero") or 0),
            "opts_0x20000000_unreleased": int(avt.get("opts_0x20000000_unreleased_total") or 0),
            "prewarm_stripped_total": int(avt.get("prewarm_stripped_total") or 0),
            "prewarm_skipped_total": int(avt.get("prewarm_skipped_total") or 0),
            "start_probe_total": int(sp.get("total_count") or 0),
            "start_probe_ok_count": int(sp.get("ok_count") or 0),
            "start_probe_err_66681_count": int(sp.get("err_66681_count") or 0),
            "start_probe_max_dt_ms": int(sp.get("max_dt_ms") or 0),
            "decode_clock_stall_pairs": int(pp.get("decode_clock_stall_pairs") or 0),
            "severe_block_count": int(pp.get("severe_block_count") or 0),
            "reasons": list(dg.get("reasons") or []),
        }
    except Exception as exc:
        print(f"[audio-timeline-warn] {exc}", flush=True)
        compact = {
            "ok": False,
            "artifact": "audio-timeline.json",
            "warning": str(exc),
            "verdict": "error",
            "bindfs_ok": False,
            "hal_loaded": False,
            "routing_mode": None,
            "playback_startio_pass": 0,
            "playback_stereo_pass": 0,
            "max_playback_nonzero_pcm": 0,
            "opts_0x20000000_unreleased": 0,
            "prewarm_stripped_total": 0,
            "prewarm_skipped_total": 0,
            "start_probe_total": 0,
            "start_probe_ok_count": 0,
            "start_probe_err_66681_count": 0,
            "start_probe_max_dt_ms": 0,
            "decode_clock_stall_pairs": 0,
            "severe_block_count": 0,
            "reasons": [f"audio_timeline_error:{exc}"],
        }

    if summary is not None:
        summary["audio_timeline"] = compact
    return compact


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase89-v63-obs15-16-silent/pong-xnu-initial.img"
    default_out = src / "work/ipa-compat-1210/wave-phase89-v63-delivery-gate"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="100%-silent boot image path")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, JSON reports")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b image for pure-RAM return")
    ap.add_argument(
        "--boot-via",
        choices=("usb-attach", "boot-sh", "esp-boot"),
        default=_resolve_boot_via_default(),
        help="Boot transport: usb-attach (default), boot-sh, or esp-boot (zero-ABL, also via ZIZHAN_BOOT_VIA=esp-boot)",
    )
    ap.add_argument(
        "--return-via",
        choices=("fastboot", "reboot-android"),
        default=None,
        help="Android return transport (defaults to reboot-android under esp-boot or ZIZHAN_RETURN_VIA)",
    )
    ap.add_argument("--expected-phys-offset", type=int, default=None)
    ap.add_argument("--expected-sha256-prefix", default="", help="Optional expected SHA-256 prefix for --image")
    ap.add_argument("--safari-video-url", default=DEFAULT_SAFARI_VIDEO_URL, help="Playable video URL for Safari pillar")
    ap.add_argument("--heavy-dwell-s", type=float, default=6.5, help="Cold-launch dwell for heavy apps (clamped >=6.0s)")
    ap.add_argument("--fold-cycles", type=int, default=2, help="Outer cover fold/unfold cycles (default 2)")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--require-cam-ife0-lock", action="store_true", help="Require IMX766 C-PHY LOCKED in klog")
    ap.add_argument("--allow-outer-o2", action="store_true", help="Allow zizhan_outer_native=2 silent images")
    ap.add_argument("--skip-handoff-check", action="store_true", help="Skip CURRENT_HANDOFF.md SHA check in --dry-run")
    ap.add_argument("--skip-post-reboot", action="store_true", help="Skip 1x clean lan-rescue.py reboot after return")
    ap.add_argument("--already-in-fastboot", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="Run full offline preflight without touching the phone")
    return ap


def main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] | None = None,
    discover_fn: Callable[[float], str] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    src = Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    args = build_parser(src).parse_args(argv)

    heavy_dwell_s = max(MIN_HEAVY_DWELL_S, float(args.heavy_dwell_s))
    fold_cycles = max(1, int(args.fold_cycles))
    img = Path(args.image)
    out_dir = Path(args.out)
    stock_boot = Path(args.stock_boot)

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    os.environ["PATH"] = env["PATH"]

    active_run_cmd = run_cmd_fn or _default_run_cmd
    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(args.boot_via, args.return_via, env=env)

    preflight = run_dry_run_preflight(
        image=img,
        stock_boot=stock_boot,
        src_root=src,
        env=env,
        expected_sha256_prefix=args.expected_sha256_prefix,
        check_handoff=not args.skip_handoff_check,
        allow_cam_ife0=True,
        allow_outer_o2=args.allow_outer_o2,
        boot_via=args.boot_via,
        return_via=effective_return_via,
        run_cmd_fn=active_run_cmd,
    )
    if args.dry_run:
        print(json.dumps({"dry_run": True, **preflight}, indent=2, ensure_ascii=False))
        return 0 if preflight["ok"] else 1

    if not preflight["ok"]:
        raise SystemExit(f"delivery-gate preflight FAILED: {preflight['errors']}")

    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    cam_ife0_in_img = bool((preflight.get("checks", {}).get("image") or {}).get("cam_ife0_enabled"))
    require_ife0 = bool(args.require_cam_ife0_lock or cam_ife0_in_img)

    summary: dict[str, Any] = {
        "started_at": now_cst(),
        "img": str(img),
        "img_sha256": (preflight.get("checks", {}).get("image") or {}).get("sha256_full", ""),
        "cam_ife0_enabled": cam_ife0_in_img,
        "out": str(out_dir),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "preflight": preflight,
        "apps_18": {},
    }
    zctl_mod = _load_sibling_module("zctl.py")
    booted_ios = False
    host: str | None = None

    def _zctl(h: str, *zargs: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/zctl.py")]
        if h:
            cmd += ["--host", h]
        cmd += list(zargs)
        return active_run_cmd(cmd, env=env, timeout=timeout)

    def _default_discover(deadline_s: float = 130.0) -> str:
        t0 = time.monotonic()
        while time.monotonic() - t0 < deadline_s:
            try:
                found = zctl_mod.discover_host(src, 8089, require_live=True)
                if found:
                    return found
            except Exception:
                pass
            sleep_fn(2.0)
        raise RuntimeError("Timed out waiting for debugd :8089")

    active_discover = discover_fn or _default_discover

    def _shot(h: str, name: str, *, panel: str = "inner") -> tuple[Path, dict[str, Any]]:
        path = shots_dir / name
        zargs = ["shot", "--format", "png", "--scale", "2", "-o", str(path)]
        if panel != "inner":
            zargs = ["shot", "--panel", panel, "--format", "png", "--scale", "2", "-o", str(path)]
        p = _zctl(h, *zargs, timeout=25.0)
        info = analyze_png(path)
        info["shot_rc"] = p.returncode
        print(f"[shot] {name} ok={info.get('ok')} bytes={info.get('bytes', 0)}", flush=True)
        return path, info

    def _tap_scale2(h: str, xy: tuple[int, int]) -> subprocess.CompletedProcess[str]:
        return _zctl(h, "tap", str(xy[0]), str(xy[1]), "--from-shot-scale", "2", timeout=15.0)

    try:
        if args.already_in_fastboot and args.boot_via != "esp-boot":
            fbd = active_run_cmd(["fastboot", "devices"], env=env, timeout=15.0)
            summary["fastboot_devices_pre"] = (
                (getattr(fbd, "stdout", "") or "") + (getattr(fbd, "stderr", "") or "")
            ).strip()
            if "fastboot" not in (getattr(fbd, "stdout", "") or ""):
                raise RuntimeError(
                    f"--already-in-fastboot requested but no fastboot device found: {getattr(fbd, 'stdout', '')!r}"
                )
        else:
            # Read-only LAN :8090 cooldown & thermal check before any USB/ADB entry
            st_p = active_run_cmd(
                [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
                env=env,
                timeout=20.0,
            )
            if int(getattr(st_p, "returncode", 1)) != 0:
                raise RuntimeError(
                    f"lan-rescue status failed rc={getattr(st_p, 'returncode', 1)}: {getattr(st_p, 'stderr', '')}"
                )
            lan_st = json.loads(getattr(st_p, "stdout", "{}") or "{}").get("status") or {}
            uptime_s = int(lan_st.get("uptime_s") or 0)
            batt_c = float(lan_st.get("batt_temp_dc") or 0) / 10.0
            summary["pre_android_status"] = lan_st
            if args.boot_via == "esp-boot":
                summary["cooldown_skipped_for_esp_boot"] = True
            elif uptime_s < args.min_cooldown_s:
                raise RuntimeError(f"cooldown gate failed: uptime_s={uptime_s} < {args.min_cooldown_s}")
            if batt_c > args.max_batt_temp_c:
                raise RuntimeError(f"thermal gate failed: batt_c={batt_c:.1f} > {args.max_batt_temp_c:.1f}")

            if args.boot_via != "esp-boot":
                active_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=20.0)
                ph_p = active_run_cmd(
                    [
                        sys.executable,
                        str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"),
                        "--auto-uptime",
                        "--check-wired-adb",
                        "preflight-host",
                    ],
                    env=env,
                    timeout=25.0,
                )
                ph_out = getattr(ph_p, "stdout", "") or ""
                ph_obj = json.loads(ph_out) if ph_out.strip().startswith("{") else {}
                summary["preflight_host"] = ph_obj
                usb_cd = ph_obj.get("usb_cooldown") if isinstance(ph_obj.get("usb_cooldown"), dict) else {}
                if not usb_cd.get("safe_for_fastboot_without_replug"):
                    raise RuntimeError(f"preflight-host blocked fastboot: {usb_cd or ph_obj}")

        if args.boot_via == "esp-boot":
            eb = daily_mod.boot_via_esp_boot(
                img,
                out_dir,
                env=env,
                run_cmd_fn=active_run_cmd,
                timeout_s=420.0,
                expected_phys_offset=args.expected_phys_offset,
                allow_outer_o2=bool(args.allow_outer_o2),
            )
            summary["esp_boot_rc"] = eb["rc"]
            summary["esp_boot_dir"] = eb["esp_boot_dir"]
            summary["esp_boot_out"] = eb["out"]
            if not eb["ok"]:
                raise RuntimeError(f"esp-boot.py boot FAILED rc={eb['rc']}: {eb['out'][-300:]}")
            booted_ios = True
            if eb.get("debugd_host"):
                host = str(eb["debugd_host"])
            print("[esp-boot]", eb["rc"], eb["esp_boot_dir"], flush=True)
        elif args.boot_via == "boot-sh":
            b_res = active_run_cmd(
                ["bash", str(REPO_ROOT / "tools/zizhan/mac/boot.sh"), str(img)],
                env=env,
                timeout=240.0,
            )
            summary["boot_sh_rc"] = int(getattr(b_res, "returncode", 1))
            summary["boot_sh_out"] = (
                (getattr(b_res, "stdout", "") or "") + (getattr(b_res, "stderr", "") or "")
            ).strip()[-800:]
            if summary["boot_sh_rc"] != 0:
                raise RuntimeError(f"boot.sh FAILED rc={summary['boot_sh_rc']}: {summary['boot_sh_out']}")
            booted_ios = True
        else:
            if not args.already_in_fastboot:
                # Single canonical usb-attach attempt (hard-stop zero blind retry on NO_FASTBOOT)
                att_p = active_run_cmd(
                    [
                        sys.executable,
                        str(REPO_ROOT / "tools/zizhan/mac/usb-attach.py"),
                        "--enter",
                        "--pre-reset-dwc3",
                        "--require-usb-adb",
                    ],
                    env=env,
                    timeout=240.0,
                )
                summary["usb_attach_rc"] = int(getattr(att_p, "returncode", 1))
                summary["usb_attach_out"] = (
                    (getattr(att_p, "stdout", "") or "") + (getattr(att_p, "stderr", "") or "")
                ).strip()[-1500:]
                print("[usb-attach]", summary["usb_attach_rc"], summary["usb_attach_out"], flush=True)
                if summary["usb_attach_rc"] != 0:
                    raise RuntimeError(f"usb-attach FAILED rc={summary['usb_attach_rc']} (hard-stop zero blind retry)")

            fb_p = active_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45.0)
            summary["fastboot_boot"] = (
                (getattr(fb_p, "stdout", "") or "") + (getattr(fb_p, "stderr", "") or "")
            ).strip()
            if int(getattr(fb_p, "returncode", 1)) != 0:
                raise RuntimeError(
                    f"fastboot boot FAILED rc={getattr(fb_p, 'returncode', 1)}: {summary['fastboot_boot']}"
                )
            booted_ios = True
            print("[fastboot boot]", summary["fastboot_boot"], flush=True)

        if not host:
            host = active_discover(130.0)
        summary["debugd_host"] = host
        print("[debugd]", host, flush=True)
        tok = zctl_mod.load_token(argparse.Namespace(token_file=None), src)
        cli_box: list[Any] = [zctl_mod.ZizhanClient(host, 8089, tok, 25.0)]
        accel_overridden = False

        def _refresh_cli(h: str) -> None:
            cli_box[0] = zctl_mod.ZizhanClient(h, 8089, tok, 25.0)

        def _req(method: str, path: str, params: dict[str, Any] | None = None) -> tuple[int, str]:
            st_c, _, body = cli_box[0].request(method, path, params)
            return st_c, body.decode("utf-8", errors="replace")

        def _fetch_klog_chunk(since: int, max_bytes: int) -> tuple[bytes, int, int, int]:
            try:
                _, hdrs, raw = cli_box[0].request("GET", "/api/klog", {"since": since, "zone": 0, "max": max_bytes})
                nseq = int(hdrs.get("x-zizhan-next-seq") or (since + len(raw)))
                tseq = int(hdrs.get("x-zizhan-total-seq") or nseq)
                dropped = int(hdrs.get("x-zizhan-dropped") or 0)
                return raw, nseq, tseq, dropped
            except BaseException as exc:
                print(f"[klog-pull-warn] since={since}: {exc}", flush=True)
                return b"", since, since, 0

        klog_collector = IncrementalKlogCollector(_fetch_klog_chunk)
        system_alerts_log: list[dict[str, Any]] = []

        def _dismiss_alerts(label: str, initial_shot: tuple[Path, dict[str, Any]] | None = None) -> dict[str, Any]:
            res = dismiss_system_alerts(
                capture_fn=lambda nm: _shot(host, nm),
                tap_fn=lambda xy: _tap_scale2(host, xy),
                sleep_fn=time.sleep,
                label=label,
                initial_shot=initial_shot,
                max_attempts=3,
            )
            system_alerts_log.append(
                {
                    "label": res["label"],
                    "attempts": res["attempts"],
                    "dismissed_count": res["dismissed_count"],
                    "remaining_alert": res["remaining_alert"],
                    "events": res["events"],
                }
            )
            if res["attempts"] > 0:
                print(
                    f"[alert] {label} attempts={res['attempts']} dismissed={res['dismissed_count']} "
                    f"remaining={res['remaining_alert']}",
                    flush=True,
                )
            return res

        def _query_orient_status(wait_s: float = 0.8) -> dict[str, int] | None:
            try:
                _req("POST", "/api/open", {"target": "orient-status"})
            except BaseException:
                _zctl(host, "open", "orient-status", timeout=15.0)
            time.sleep(wait_s)
            klog_collector.pull()
            return parse_last_orient_status(klog_collector.full_text())

        def _wait_stage_audio_pass(
            stage_start_off: int,
            *,
            min_wait_s: float = 3.5,
            max_wait_s: float = STAGE_AUDIO_STOP_IO_MAX_WAIT_S,
            require_stereo: bool = False,
        ) -> dict[str, Any]:
            return wait_for_stage_audio_pass(
                klog_collector,
                stage_start_off,
                min_wait_s=min_wait_s,
                max_wait_s=max_wait_s,
                require_stereo=require_stereo,
                nudge_fn=lambda: _zctl(host, "key", "home", timeout=15.0),
                sleep_fn=time.sleep,
                monotonic_fn=time.monotonic,
            )

        time.sleep(4.0)
        _zctl(host, "keepalive", "360", timeout=15.0)
        _zctl(host, "open", "unlock", timeout=15.0)
        time.sleep(2.5)

        # B4: Capture early boot klog immediately before 18 heavy apps can wrap the 2 MiB console ring
        klog_collector.pull()
        early_bytes = klog_collector.full_bytes()
        (out_dir / "klog-boot-early.txt").write_bytes(early_bytes)
        klog_collector.mark("boot_early_end", pull_first=False)
        print(f"[klog-early] bytes={len(early_bytes)} next_seq={klog_collector.next_seq}", flush=True)

        # B3: Check boot orientation and lock unfolded panel into calibrated wori=1 via /api/input?op=accel
        boot_orient = _query_orient_status(1.0)
        summary["boot_orient_status"] = boot_orient
        ax, ay, az = WORI1_ACCEL_OVERRIDE
        try:
            _req("POST", "/api/input", {"op": "accel", "x": ax, "y": ay, "z": az})
            accel_overridden = True
            time.sleep(2.5)
        except BaseException as exc:
            print(f"[orient-warn] accel override failed: {exc}", flush=True)
        cal_orient = _query_orient_status(0.8)
        summary["calibrated_orient_status"] = cal_orient
        print(f"[orient] boot={boot_orient} calibrated={cal_orient}", flush=True)

        p_home, _ = _shot(host, "00-home-unlocked.png")
        prev_app_shot_path: Path = p_home

        apps_18_entries: dict[str, dict[str, Any]] = {}

        # === Pillar 1a: 10 Stock/Utility + 4 Chinese Daily Residency Apps ===
        for idx, (slug, target) in enumerate(STOCK_DAILY_APPS_10 + CHINESE_RESIDENCY_APPS_4, start=1):
            dwell = heavy_dwell_s if slug in HEAVY_APP_SLUGS else 2.5
            _zctl(host, "open", target, timeout=20.0)
            p_shot, s_info, actual_dwell_s, poll_attempts = wait_for_app_ready(
                idx=idx,
                slug=slug,
                initial_dwell_s=dwell,
                capture_fn=lambda nm: _shot(host, nm),
                sleep_fn=time.sleep,
            )
            # B1: Clear any SpringBoard system alert triggered by heavy/Chinese apps (e.g. XHS location prompt)
            if slug in HEAVY_APP_SLUGS or detect_system_alert(p_shot).get("detected"):
                al = _dismiss_alerts(f"01-app-{idx:02d}-{slug}", initial_shot=(p_shot, s_info))
                if al["dismissed_count"] > 0:
                    p_shot = al["clean_path"]
                    s_info = al["clean_info"]
            trans_diff = compute_frame_motion(prev_app_shot_path, p_shot, roi_norm=None, diff_thresh=8)
            trans_ok = bool(trans_diff.get("ok")) and float(trans_diff.get("mean_abs_diff", 0.0)) >= 1.5
            apps_18_entries[slug] = {
                "target": target,
                "bundle_id": extract_expected_bundle_id(target),
                "dwell_s": actual_dwell_s,
                "poll_attempts": poll_attempts,
                "shot": s_info,
                "transition_diff": trans_diff,
                "transition_ok": trans_ok,
            }
            prev_app_shot_path = p_shot
            if idx % 4 == 0:
                klog_collector.pull()
                _zctl(host, "keepalive", "360", timeout=15.0)

        # === Pillar 2: Safari Bilibili Real Video Playback (OBS-13) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
        safari_klog_start = klog_collector.mark("safari_start")
        # Foreground Safari explicitly first so LaunchServices never drops the URL to Home after WeChat
        _zctl(host, "open", "bundle:com.apple.mobilesafari", timeout=20.0)
        time.sleep(3.5)
        _zctl(host, "open", args.safari_video_url, timeout=20.0)
        time.sleep(SAFARI_LOAD_DWELL_S)
        p_saf_0, saf_0_info = _shot(host, "02-safari-01-loaded.png")
        saf_home_diff = compute_frame_motion(p_home, p_saf_0, roi_norm=None, diff_thresh=8)
        if not saf_home_diff.get("ok") or float(saf_home_diff.get("mean_abs_diff", 0.0)) < 5.0:
            _zctl(host, "open", "bundle:com.apple.mobilesafari", timeout=20.0)
            time.sleep(2.5)
            _zctl(host, "open", args.safari_video_url, timeout=20.0)
            time.sleep(10.0)
            p_saf_0, saf_0_info = _shot(host, "02-safari-01b-loaded-retry.png")
        al_saf = _dismiss_alerts("02-safari-preplay", initial_shot=(p_saf_0, saf_0_info))
        if al_saf["dismissed_count"] > 0:
            p_saf_0 = al_saf["clean_path"]
            saf_0_info = al_saf["clean_info"]
        saf_trans = compute_frame_motion(prev_app_shot_path, p_saf_0, roi_norm=None, diff_thresh=8)
        apps_18_entries["safari"] = {
            "target": args.safari_video_url,
            "bundle_id": "com.apple.mobilesafari",
            "dwell_s": SAFARI_LOAD_DWELL_S,
            "shot": saf_0_info,
            "transition_diff": saf_trans,
            "transition_ok": bool(saf_trans.get("ok")) and float(saf_trans.get("mean_abs_diff", 0.0)) >= 1.5,
        }
        saf_prior_hashes = {
            h for h in (_file_sha256_full(p_home), _file_sha256_full(prev_app_shot_path)) if h
        }
        prev_app_shot_path = p_saf_0

        _tap_scale2(host, SAFARI_PLAYER_TAP)
        time.sleep(4.0)
        saf_frames: list[Path] = []
        for fi in range(1, 4):
            pf, _ = _shot(host, f"02-safari-0{fi + 1}-play-t{fi}.png")
            saf_frames.append(pf)
            if fi < 3:
                time.sleep(2.5)
        safari_motion = evaluate_motion_sequence(
            saf_frames,
            roi_norm=SAFARI_VIDEO_ROI_NORM,
            min_moving_pairs=2,
            prior_frame_hashes=saf_prior_hashes,
        )
        saf_all_frames: list[Path] = list(saf_frames)
        # Bounded 1x retry if initial tap only focused/buffered the web player
        if not safari_motion["ok"]:
            _dismiss_alerts("02-safari-retry", initial_shot=(saf_frames[-1], analyze_png(saf_frames[-1])))
            _tap_scale2(host, SAFARI_PLAYER_TAP)
            time.sleep(4.0)
            saf_retry_frames: list[Path] = []
            for fi in range(1, 4):
                pf, _ = _shot(host, f"02-safari-0{fi + 4}-retry-t{fi}.png")
                saf_retry_frames.append(pf)
                if fi < 3:
                    time.sleep(2.5)
            safari_motion_retry = evaluate_motion_sequence(
                saf_retry_frames,
                roi_norm=SAFARI_VIDEO_ROI_NORM,
                min_moving_pairs=2,
                prior_frame_hashes=saf_prior_hashes,
            )
            safari_motion_retry["attempt"] = 2
            safari_motion = safari_motion_retry
            saf_frames = saf_retry_frames
            saf_all_frames.extend(saf_retry_frames)
        # Phase 89/96 C2: Unmute Bilibili web player if muted-autoplay toast OR bottom-right 🔇 icon
        # is visible (or if the control bar auto-hid while WebKit.GPU remained in Ambient), so
        # WebKit.GPU transitions Ambient -> Playback without ever tapping Play/Pause or muting 🔊.
        def _safari_klog_now() -> str:
            klog_collector.pull()
            return klog_collector.slice_text(safari_klog_start)

        safari_unmute_info = ensure_safari_unmuted(
            recent_frames=saf_frames,
            all_frames=saf_all_frames,
            klog_slice_fn=_safari_klog_now,
            capture_fn=lambda nm: _shot(host, nm),
            tap_fn=lambda xy: _tap_scale2(host, xy),
            sleep_fn=time.sleep,
        )
        # Phase 98F: Allow newly unmuted WebKit.GPU Playback stream to pump steady stereo PCM,
        # then return Home and wait up to 20.0 s so WebKit.GPU/audiomxd StopIO (~13.5 s idle tail)
        # flushes inside Safari's stage slice. Never call `open about:blank` here: iOS SpringBoard
        # does not register the `about:` scheme and pops an unhandled 1-button "Unsupported URL"
        # modal alert that blocks `key home` and subsequent Bilibili/Camera touch events.
        if safari_unmute_info.get("tapped"):
            time.sleep(SAFARI_POST_UNMUTE_DWELL_S)
        _zctl(host, "key", "home", timeout=15.0)
        _wait_stage_audio_pass(
            safari_klog_start,
            min_wait_s=3.5,
            max_wait_s=STAGE_AUDIO_STOP_IO_MAX_WAIT_S,
        )
        safari_klog_end = klog_collector.mark("safari_end")
        safari_stage_klog = analyze_stage_klog_safari(
            klog_collector.slice_text(safari_klog_start, safari_klog_end),
            prior_klog=klog_collector.slice_text(0, safari_klog_start),
        )
        summary["safari_av"] = {
            "url": args.safari_video_url,
            "loaded_shot": saf_0_info,
            "motion": safari_motion,
            "unmute_toast": safari_unmute_info,
            "unmute_action": safari_unmute_info.get("unmute_action"),
            "stage_klog": safari_stage_klog,
        }

        # === Pillar 3: Native Bilibili App Real Video Playback (OBS-14) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
        bili_klog_start = klog_collector.mark("bili_start")
        _zctl(host, "open", "bundle:tv.danmaku.bilianime", timeout=20.0)
        time.sleep(max(9.0, heavy_dwell_s))
        bili_prior_paths: list[Path] = [p_home, p_saf_0, *saf_all_frames]
        p_bili_feed, bili_feed_info = _shot(host, "03-bili-01-feed.png")
        bili_prior_paths.append(p_bili_feed)
        al_bili_feed = _dismiss_alerts("03-bili-feed", initial_shot=(p_bili_feed, bili_feed_info))
        if al_bili_feed["dismissed_count"] > 0:
            p_bili_feed = al_bili_feed["clean_path"]
            bili_feed_info = al_bili_feed["clean_info"]
            bili_prior_paths.append(p_bili_feed)
        feed_ready = is_bili_feed_ready(p_bili_feed)
        bili_poll_idx = 0
        while not feed_ready.get("ready") and bili_poll_idx < 3:
            bili_poll_idx += 1
            time.sleep(3.5)
            p_bili_feed, bili_feed_info = _shot(host, f"03-bili-01-feed-wait{bili_poll_idx}.png")
            bili_prior_paths.append(p_bili_feed)
            al_poll = _dismiss_alerts(f"03-bili-feed-wait{bili_poll_idx}", initial_shot=(p_bili_feed, bili_feed_info))
            if al_poll["dismissed_count"] > 0:
                p_bili_feed = al_poll["clean_path"]
                bili_feed_info = al_poll["clean_info"]
                bili_prior_paths.append(p_bili_feed)
            feed_ready = is_bili_feed_ready(p_bili_feed)
        bili_prior_hashes = {h for h in (_file_sha256_full(p) for p in bili_prior_paths) if h}
        bili_trans = compute_frame_motion(prev_app_shot_path, p_bili_feed, roi_norm=None, diff_thresh=8)
        apps_18_entries["bilibili"] = {
            "target": "bundle:tv.danmaku.bilianime",
            "bundle_id": "tv.danmaku.bilianime",
            "dwell_s": round(9.0 + 3.5 * bili_poll_idx, 1),
            "feed_ready": feed_ready,
            "shot": bili_feed_info,
            "transition_diff": bili_trans,
            "transition_ok": bool(bili_trans.get("ok")) and float(bili_trans.get("mean_abs_diff", 0.0)) >= 1.5,
        }
        prev_app_shot_path = p_bili_feed

        _tap_scale2(host, BILI_FIRST_CARD_TAP)
        time.sleep(5.5)
        p_bili_pre, bili_pre_info = _shot(host, "03-bili-02-pre-dismiss.png")
        _dismiss_alerts("03-bili-player", initial_shot=(p_bili_pre, bili_pre_info))
        time.sleep(2.5)
        def _bili_play_shot(fi: int) -> Path:
            nm = f"03-bili-0{fi + 2}-play-t{fi}.png" if fi <= 3 else f"03-bili-05b-play-t{fi}.png"
            pf, _ = _shot(host, nm)
            return pf

        bili_frames, bili_motion = sample_motion_with_tail_extension(
            capture_fn=_bili_play_shot,
            sleep_fn=time.sleep,
            roi_norm=BILI_VIDEO_ROI_NORM,
            initial_frames=3,
            max_extra_frames=1,
            interval_s=2.5,
            min_moving_pairs=2,
            allow_leading_black=True,
            prior_frame_hashes=bili_prior_hashes,
        )
        # Bounded 1x retry if player was still buffering initial video frames
        if not bili_motion["ok"]:
            _dismiss_alerts("03-bili-retry", initial_shot=(bili_frames[-1], analyze_png(bili_frames[-1])))
            time.sleep(4.0)

            def _bili_retry_shot(fi: int) -> Path:
                nm = f"03-bili-0{fi + 5}-retry-t{fi}.png" if fi <= 3 else f"03-bili-08b-retry-t{fi}.png"
                pf, _ = _shot(host, nm)
                return pf

            _, bili_motion_retry = sample_motion_with_tail_extension(
                capture_fn=_bili_retry_shot,
                sleep_fn=time.sleep,
                roi_norm=BILI_VIDEO_ROI_NORM,
                initial_frames=3,
                max_extra_frames=1,
                interval_s=2.5,
                min_moving_pairs=2,
                allow_leading_black=True,
                prior_frame_hashes=bili_prior_hashes,
            )
            bili_motion_retry["attempt"] = 2
            bili_motion = bili_motion_retry
        bili_expected_ori = int((cal_orient or {}).get("active_ori") or 1)
        bili_orient_check = evaluate_bilibili_upright_orientation(
            bili_feed_info,
            p_bili_feed,
            bili_frames,
            expected_ori=bili_expected_ori,
        )
        upright_aspect_ok = bool(bili_orient_check["upright_aspect_ok"])
        # Exit Bilibili video player via '<' back button BEFORE key home so IJKPlayer stops
        # background audio (UIBackgroundModes: audio) and flushes ZIZHAN_AUDIO_DAEMON StopIO PCM
        _tap_scale2(host, BILI_PLAYER_CENTER_TAP)
        time.sleep(0.8)
        _tap_scale2(host, BILI_PLAYER_BACK_TAP)
        time.sleep(1.5)
        _zctl(host, "key", "home", timeout=15.0)
        _wait_stage_audio_pass(
            bili_klog_start,
            min_wait_s=4.0,
            max_wait_s=STAGE_AUDIO_STOP_IO_MAX_WAIT_S,
            require_stereo=True,
        )
        _zctl(host, "open", "wake", timeout=15.0)
        time.sleep(1.0)
        bili_klog_end = klog_collector.mark("bili_end")
        bili_stage_klog = analyze_stage_klog_bilibili(
            klog_collector.slice_text(bili_klog_start, bili_klog_end),
            prior_klog=klog_collector.slice_text(0, bili_klog_start),
        )
        summary["bilibili_av"] = {
            "feed_shot": bili_feed_info,
            "feed_ready": feed_ready,
            "upright_aspect_ok": upright_aspect_ok,
            "orientation_check": bili_orient_check,
            "motion": bili_motion,
            "stage_klog": bili_stage_klog,
        }

        # === Pillar 4: Stock Camera.app -> Shutter -> Thumb ROI -> Photos.app (OBS-12) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
        cam_klog_start = klog_collector.mark("cam_start")
        _zctl(host, "open", "bundle:com.apple.camera", timeout=20.0)
        time.sleep(7.5)
        p_cam1, cam1_info = _shot(host, "04-cam-01-viewfinder.png")
        al_cam = _dismiss_alerts("04-cam-pre-shutter", initial_shot=(p_cam1, cam1_info))
        if al_cam["dismissed_count"] > 0:
            p_cam1 = al_cam["clean_path"]
            cam1_info = al_cam["clean_info"]
        cam_trans = compute_frame_motion(prev_app_shot_path, p_cam1, roi_norm=None, diff_thresh=8)
        apps_18_entries["camera"] = {
            "target": "bundle:com.apple.camera",
            "bundle_id": "com.apple.camera",
            "dwell_s": 7.5,
            "shot": cam1_info,
            "transition_diff": cam_trans,
            "transition_ok": bool(cam_trans.get("ok")) and float(cam_trans.get("mean_abs_diff", 0.0)) >= 1.5,
        }
        prev_app_shot_path = p_cam1

        _tap_scale2(host, CAM_BTN_SHUTTER)
        time.sleep(3.0)
        p_cam2, cam2_info = _shot(host, "04-cam-02-after-shutter.png")
        thumb_diff = compute_frame_motion(p_cam1, p_cam2, roi_norm=CAM_THUMB_ROI_NORM, diff_thresh=8)
        thumb_updated = bool(thumb_diff.get("ok")) and float(thumb_diff.get("mean_abs_diff", 0.0)) >= 2.0

        _tap_scale2(host, CAM_THUMB)
        time.sleep(PHOTOS_COLD_DWELL_S)
        p_photos, photos_info = _shot(host, "04-cam-03-photos-via-thumb.png")
        if not photos_info.get("ok"):
            time.sleep(2.5)
            p_photos, photos_info = _shot(host, "04-cam-03-photos-via-thumb-retry.png")
        al_photos = _dismiss_alerts("04-photos-via-thumb", initial_shot=(p_photos, photos_info))
        if al_photos["dismissed_count"] > 0:
            p_photos = al_photos["clean_path"]
            photos_info = al_photos["clean_info"]
        jump_diff = compute_frame_motion(p_cam2, p_photos, roi_norm=None, diff_thresh=8)
        thumb_jump_ok = bool(photos_info.get("ok")) and bool(jump_diff.get("ok")) and float(jump_diff.get("mean_abs_diff", 0.0)) >= 4.0
        opened_via = "camera_thumb"
        if not thumb_jump_ok:
            _zctl(host, "open", "bundle:com.apple.mobileslideshow", timeout=20.0)
            time.sleep(PHOTOS_COLD_DWELL_S)
            p_photos, photos_info = _shot(host, "04-cam-03b-photos-fallback.png")
            if not photos_info.get("ok"):
                time.sleep(2.5)
                p_photos, photos_info = _shot(host, "04-cam-03b-photos-fallback-retry.png")
            opened_via = "bundle_fallback"
        photos_trans = compute_frame_motion(p_cam2, p_photos, roi_norm=None, diff_thresh=8)
        apps_18_entries["photos"] = {
            "target": "bundle:com.apple.mobileslideshow",
            "bundle_id": "com.apple.mobileslideshow",
            "opened_via": opened_via,
            "dwell_s": PHOTOS_COLD_DWELL_S,
            "shot": photos_info,
            "transition_diff": photos_trans,
            "transition_ok": bool(photos_trans.get("ok")) and float(photos_trans.get("mean_abs_diff", 0.0)) >= 1.5,
        }
        prev_app_shot_path = p_photos
        # Go Home so Camera.app cleanly releases sensor rails
        _zctl(host, "key", "home", timeout=15.0)
        time.sleep(3.0)
        cam_klog_end = klog_collector.mark("cam_end")
        cam_stage_klog = analyze_stage_klog_camera(
            klog_collector.slice_text(cam_klog_start, cam_klog_end)
        )
        summary["camera_photos"] = {
            "viewfinder_ok": bool(cam1_info.get("ok")),
            "after_shutter_shot": cam2_info,
            "thumb_diff": thumb_diff,
            "thumb_updated": thumb_updated,
            "thumb_jump_diff": jump_diff,
            "photos_opened": bool(photos_info.get("ok")),
            "opened_via": opened_via,
            "photos_shot": photos_info,
            "stage_klog": cam_stage_klog,
        }

        # Restore live SLPI accel before fold/sleep pillar
        if accel_overridden:
            try:
                _req("POST", "/api/input", {"op": "accel", "state": "auto"})
                accel_overridden = False
                time.sleep(0.8)
            except BaseException as exc:
                print(f"[orient-warn] accel restore failed: {exc}", flush=True)

        # === Pillar 5: Outer Cover Fold/Unfold + <1 W Deep-Sleep Wake (OBS-01) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
        klog_collector.pull()
        outer_shots: list[dict[str, Any]] = []
        inner_after_fold_shots: list[dict[str, Any]] = []
        for cyc in range(1, fold_cycles + 1):
            _zctl(host, "fold", "closed", timeout=15.0)
            time.sleep(1.8)
            _, out_sh = _shot(host, f"05-fold-{cyc}-outer.png", panel="outer")
            outer_shots.append(out_sh)
            fo = _zctl(host, "fold", "open", timeout=15.0)
            if fo.returncode != 0:
                time.sleep(1.0)
                _zctl(host, "fold", "open", timeout=15.0)
            time.sleep(1.8)
            _zctl(host, "open", "unlock", timeout=15.0)
            time.sleep(2.0)
            _, in_sh = _shot(host, f"05-fold-{cyc}-inner.png", panel="inner")
            inner_after_fold_shots.append(in_sh)
        _zctl(host, "fold", "auto", timeout=15.0)
        klog_collector.pull()

        # B4: Display power-off & wake (OBS-01).
        # CRITICAL (Phase 72 / Phase 88): when zizhan_sleep_wake_s == 0, entering full SLEEP_STATE
        # (~4s after key power) halts all CPUs and freezes debugd's userspace repeat_after_ms thread
        # until pong_autoreset fires. Use hardware-timer deep sleep ONLY when sleep_wake_s > 0;
        # otherwise use repeat-after-ms 2500ms (after ZIZHAN_DISPLAY_POWER target=off, before WILL_SLEEP).
        sleep_wake_s = int((preflight.get("checks", {}).get("image") or {}).get("sleep_wake_s") or 0)
        _zctl(host, "key", "home", timeout=15.0)
        if sleep_wake_s > 0:
            time.sleep(3.0)
            _zctl(host, "key", "power", timeout=15.0)
            time.sleep(float(sleep_wake_s) + 4.0)
        else:
            time.sleep(1.5)
            _zctl(host, "key", "power", "--repeat-after-ms", "2500", timeout=15.0)
            time.sleep(5.5)
        host = active_discover(45.0)
        _refresh_cli(host)
        _zctl(host, "keepalive", "360", timeout=15.0)
        _zctl(host, "open", "unlock", timeout=15.0)
        time.sleep(2.5)
        _, wake_sh = _shot(host, "05-sleep-post-wake.png", panel="inner")
        outer_ok = (
            len(outer_shots) == fold_cycles
            and all(s.get("ok") for s in outer_shots)
            and all(s.get("ok") for s in inner_after_fold_shots)
        )
        summary["outer_sleep"] = {
            "fold_cycles": fold_cycles,
            "sleep_mode": f"hardware_timer_{sleep_wake_s}s" if sleep_wake_s > 0 else "display_power_repeat_2500ms",
            "outer_ok": outer_ok,
            "outer_shots": outer_shots,
            "inner_after_fold_shots": inner_after_fold_shots,
            "sleep_wake_ok": bool(wake_sh.get("ok")),
            "sleep_wake_shot": wake_sh,
        }

        # === Pillar 6: Health, Full Un-Wrapped Stitched Klog, Invariants, Doctor & Crash-Triage ===
        hl = _zctl(host, "health", timeout=25.0)
        health_text = (hl.stdout or "").strip()
        health_rc = hl.returncode
        summary["health"] = health_text
        summary["health_rc"] = health_rc

        klog_collector.mark("final_end")
        klog_bytes = klog_collector.full_bytes()
        klog_text = klog_collector.full_text()
        klog_path = out_dir / "klog-delivery-gate.txt"
        klog_path.write_bytes(klog_bytes)
        summary["klog_bytes"] = len(klog_bytes)
        summary["klog_collector"] = klog_collector.stats()
        summary["system_alerts"] = system_alerts_log

        klog_inv = analyze_delivery_klog(klog_text)
        summary["klog_invariants"] = klog_inv

        # Finalize 18/18 app matrix with cross-app transition & UIKitApplication spawn checks (B2)
        spawned_set = set(klog_inv.get("spawned_bundles") or [])
        missing_spawns: list[str] = []
        transition_failed: list[str] = []
        for slug, target in DELIVERY_APPS_18:
            entry = apps_18_entries.get(slug) or {}
            bid = extract_expected_bundle_id(target)
            is_spawned = bid in spawned_set
            entry["bundle_id"] = bid
            entry["spawned_in_klog"] = is_spawned
            if not is_spawned:
                missing_spawns.append(f"{slug}({bid})")
            if not entry.get("transition_ok", False):
                transition_failed.append(slug)
            apps_18_entries[slug] = entry
        nonblack_ok = sum(
            1 for slug, _ in DELIVERY_APPS_18 if (apps_18_entries.get(slug, {}).get("shot") or {}).get("ok")
        )
        summary["apps_18"] = {
            "total": len(DELIVERY_APPS_18),
            "nonblack_ok": nonblack_ok,
            "spawned_ok": len(DELIVERY_APPS_18) - len(missing_spawns),
            "missing_spawns": missing_spawns,
            "transition_ok": len(DELIVERY_APPS_18) - len(transition_failed),
            "transition_failed": transition_failed,
            "entries": apps_18_entries,
        }

        doc_rc, doc_obj, tri_rc, tri_obj = _run_gate_postprocessors(
            klog_path=klog_path, out_dir=out_dir, env=env, run_cmd_fn=active_run_cmd
        )
        summary["klog_doctor"] = {
            "rc": doc_rc,
            "verdict": doc_obj.get("overall_verdict") or doc_obj.get("verdict"),
            "redlines": doc_obj.get("redlines"),
            # Phase 98G / DU-176 telemetry; None when an older doctor.json lacks the keys.
            "compositor_stall": doc_obj.get("compositor_stall"),
            "gpu_window_slots": doc_obj.get("gpu_window_slots"),
        }
        summary["crash_triage"] = {
            "rc": tri_rc,
            "total": tri_obj.get("crash_count"),
            "blocking": tri_obj.get("blocking_crash_count"),
        }
        run_audio_timeline_telemetry(out_dir=out_dir, klog_path=klog_path, summary=summary)

        verdict = evaluate_delivery_gate_verdict(
            apps_18_report=summary["apps_18"],
            safari_av=summary["safari_av"],
            bilibili_av=summary["bilibili_av"],
            camera_photos=summary["camera_photos"],
            outer_sleep=summary["outer_sleep"],
            klog_invariants=klog_inv,
            health_rc=health_rc,
            health_text=health_text,
            doctor_rc=doc_rc,
            doctor_report=doc_obj,
            crash_triage_rc=tri_rc,
            crash_triage_report=tri_obj,
            require_cam_ife0_lock=require_ife0,
            boot_orient_status=boot_orient or {},
        )
        summary["delivery_gate_verdict"] = verdict
    except Exception as exc:
        summary["error"] = str(exc)
    finally:
        if "klog_collector" in locals() and not (out_dir / "klog-delivery-gate.txt").is_file():
            try:
                partial_bytes = klog_collector.full_bytes()
                if partial_bytes:
                    (out_dir / "klog-delivery-gate.txt").write_bytes(partial_bytes)
                    summary.setdefault("klog_bytes", len(partial_bytes))
                    summary.setdefault("klog_collector", klog_collector.stats())
            except Exception:
                pass
        if "audio_timeline" not in summary and (out_dir / "klog-delivery-gate.txt").is_file():
            run_audio_timeline_telemetry(
                out_dir=out_dir,
                klog_path=out_dir / "klog-delivery-gate.txt",
                summary=summary,
            )
        if booted_ios:
            if host and "accel_overridden" in locals() and accel_overridden:
                try:
                    _req("POST", "/api/input", {"op": "accel", "state": "auto"})
                except BaseException:
                    pass
            klog_file = out_dir / "klog-delivery-gate.txt"
            health_file = out_dir / "health-pre-return.txt"
            try:
                if return_android_fn is not None:
                    ret = return_android_fn(src_root=src, stock_boot=stock_boot, host=host, env=env)
                elif args.boot_via == "esp-boot" or effective_return_via == "reboot-android":
                    print("[return] Returning to stock Android via esp-boot return-android (zero-ABL)...", flush=True)
                    ret = daily_mod.return_to_android_via_esp_boot(
                        out_dir,
                        host=host,
                        env=env,
                        run_cmd_fn=active_run_cmd,
                        klog_backup_path=klog_file,
                        health_backup_path=None if summary.get("health") else health_file,
                    )
                else:
                    if not klog_file.is_file() or klog_file.stat().st_size == 0:
                        summary["pre_return_klog"] = daily_mod.save_debugd_klog_snapshot(
                            host, klog_file, env=env, run_cmd_fn=active_run_cmd
                        )
                    if not summary.get("health") and (not health_file.is_file() or health_file.stat().st_size == 0):
                        summary["pre_return_health"] = daily_mod.save_debugd_health_snapshot(
                            host, health_file, env=env, run_cmd_fn=active_run_cmd
                        )
                    print("[return] Returning to fastboot -> stock Android (pure-RAM boot_b.stock.img)...", flush=True)
                    orch_mod = _load_sibling_module("post-replug-orchestrator.py")
                    ret = orch_mod.return_to_android_from_ios(
                        src_root=src,
                        stock_boot=stock_boot,
                        host=host,
                        env=env,
                    )
                summary["android_return"] = ret
                print(
                    f"[WAIT_ANDROID] ok={ret.get('return_android_ok')} "
                    f"via={ret.get('return_via')} dt={ret.get('return_android_s')}s",
                    flush=True,
                )
                if (
                    args.boot_via != "esp-boot"
                    and effective_return_via != "reboot-android"
                    and ret.get("return_android_ok")
                    and not args.skip_post_reboot
                ):
                    rb_p = active_run_cmd(
                        [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"],
                        env=env,
                        timeout=30.0,
                    )
                    summary["post_clean_reboot"] = {
                        "rc": int(getattr(rb_p, "returncode", 1)),
                        "out": (
                            (getattr(rb_p, "stdout", "") or "") + (getattr(rb_p, "stderr", "") or "")
                        ).strip()[:240],
                    }
            except Exception as exc:
                summary["android_return_error"] = str(exc)
        summary["finished_at"] = now_cst()
        _write_json_atomic(out_dir / "summary.json", summary)

    verdict_str = (summary.get("delivery_gate_verdict") or {}).get("verdict", "FAIL")
    print(json.dumps({"verdict": verdict_str, "summary": str(out_dir / "summary.json")}, ensure_ascii=False))
    return 0 if verdict_str == "PASS" and "error" not in summary else 1


if __name__ == "__main__":
    raise SystemExit(main())
