#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 87 100%-silent full-feature delivery regression wave runner.

Closes all three Wave 2 coverage gaps audited by Carbon Delivery Gate #1 in one
bounded 100%-silent boot (`pong_autoreset=420`, `zizhan_pulse_dry=1`,
`zizhan_haptics_dry=1`, `zizhan_debugd=1`; supports both default `zizhan_cam_ife0=0`
and camera gate `zizhan_cam_ife0=1` silent images; NEVER contains Control Center
coordinates because OBS-15/OBS-16 are owned exclusively by `run-wave-obs15-16.py`):

  1. 18/18 stock + daily/Chinese app launch & non-black verification (`>=6.0s`
     cold-launch dwell for heavy apps including Bilibili, Xiaohongshu, Kumone,
     SenPlayer, and WeChat, with one bounded black-frame retry).
  2. Real Safari Bilibili video playback verification: opens a live playable
     video URL (default verified Bilibili MV, configurable via `--safari-video-url`),
     taps the player, captures consecutive frames to verify pixel motion
     (`mean_abs_diff` & `psnr_db` in pure stdlib), returns Home to flush
     `StopIO`, and audits WebKit/VPU + `ZIZHAN_AUDIO_DAEMON` non-zero PCM.
  3. Real native Bilibili App (`tv.danmaku.bilianime`) playback verification:
     `>=6.0s` cold launch, upright aspect & non-black feed check, taps the first
     video card `(200, 300)` (`--from-shot-scale 2`) and dismisses any location
     alert `(605, 535)`, captures consecutive playback frames for motion
     (`mean_abs_diff`/`psnr_db`), and returns Home to trigger `StopIO` stereo
     non-zero PCM in `ZIZHAN_AUDIO_DAEMON`.
  4. Stock `Camera.app` -> shutter -> bottom-left thumbnail update -> tap
     thumbnail -> `Photos.app` (`OBS-12`) using calibrated coordinates from
     `run-wave-cam-burst-photos.py` (`shutter=(540, 904)`, `thumb=(441, 904)`,
     `--from-shot-scale 2`, ROI `(414/1080, 877/958, 468/1080, 931/958)`).
  5. Outer cover fold/unfold cycles + short `<1 W` deep-sleep power-key wake
     (`OBS-01`), verifying outer/inner non-black frames and `ZIZHAN_DISPLAY_POWER`.
  6. Core klog invariants (Wi-Fi DHCP, BT IBS, 1536 MiB GPU BO pool `fell_back=0`,
     silent dry-run `PRM 42` + `dry=1` + `audio_output=0`), automatic
     `zizhan-klog-doctor.py --strict` (`doctor.json`) and `zizhan-crash-triage.py`
     (`crash-triage.json`), Phase 69 hardened `return_to_android_from_ios()`, and
     1x clean `lan-rescue.py reboot` standby.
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
from typing import Any, Callable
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
    ("kumone", "bundle:com.netease.cloudmusic"),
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
    {"bilibili", "xhs", "kumone", "senplayer", "wechat"}
)

# Verified Safari Bilibili playback URL & player coordinates (1080x958 scale=2 space)
DEFAULT_SAFARI_VIDEO_URL = "https://www.bilibili.com/video/BV1GJ411x7h7/"
SAFARI_PLAYER_TAP = (340, 450)
SAFARI_VIDEO_ROI_NORM: tuple[float, float, float, float] = (0.02, 0.28, 0.62, 0.67)

# Verified native Bilibili App playback coordinates from run-wave-phase53-v41.py (scale=2 space)
BILI_FIRST_CARD_TAP = (200, 300)
BILI_ALERT_DISMISS_TAP = (605, 535)
BILI_VIDEO_ROI_NORM: tuple[float, float, float, float] = (0.04, 0.08, 0.96, 0.72)

# Verified stock Camera.app -> Photos.app coordinates from run-wave-cam-burst-photos.py (scale=2 space)
CAM_BTN_SHUTTER = (540, 904)
CAM_THUMB = (441, 904)
CAM_THUMB_ROI_NORM: tuple[float, float, float, float] = (
    414 / 1080.0,
    877 / 958.0,
    468 / 1080.0,
    931 / 958.0,
)

REQUIRED_SIBLING_TOOLS: tuple[str, ...] = (
    "zctl.py",
    "lan-rescue.py",
    "usb-attach.py",
    "usbkick.sh",
    "daily-use-regression.py",
    "zizhan-klog-doctor.py",
    "zizhan-crash-triage.py",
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
RE_AUDIO_SESSION_PASS = re.compile(
    r"ZIZHAN_AUDIO_DAEMON:\s+session=(\d+)\s+PASS\s+has_out=(\d+).*?"
    r"nonzero=(\d+).*?(?:max_lr=(\d+)/(\d+)|max_abs=(\d+)).*?starved=(\d+)"
)
RE_VPU_ACTIVE = re.compile(
    r"(?:ZIZHAN_VPU_SERVICE:\s+PM_ACTIVE|ZIZHAN_VPU_VT:\s+(?:dsta|emit)\b)"
)
RE_WEBKIT_OR_MEDIA = re.compile(
    r"(?:WebKit|mediaplaybackd|ZIZHAN_VPU_VT:|ZIZHAN_VPU_SERVICE:\s+PM_ACTIVE)"
)
RE_BILI_AUDIO = re.compile(r"ZIZHAN_BILI_AUDIO:\s+setActive=1\b[^\n]*\bok=1\b")
RE_BILI_COMPAT = re.compile(r"ZIZHAN_BILI_COMPAT:")
RE_CAM_OPEN_PASS = re.compile(r"ZIZHAN_CAM_STREAM:\s+OPEN\s+PASS\b")
RE_CAM_PHOTO_EXIF = re.compile(r"PHOTO_EXIF\b")
RE_CAM_IMX766_LOCKED = re.compile(r"IMX766\s+C-PHY\s+LOCKED\b")
RE_OBS01_SAVED = re.compile(r"ZIZHAN_DISPLAY_POWER:\s+PASS\b[^\n]*\bsaved=(\d+)")
RE_OBS01_WAKE_120HZ = re.compile(r"ZIZHAN_DISPLAY_POWER:\s+wake-120hz\b[^\n]*\brc=0\b")
RE_SLEEP_ASLEEP_MS = re.compile(r"\basleep_ms=(\d+)")
RE_HEALTH_CRASHES = re.compile(r"\bCrashes:\s*(\d+)")
RE_HEALTH_FAIL = re.compile(r"verdict\s*[:=]\s*FAIL\b", re.IGNORECASE)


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
    is_nonblack = ratio >= 0.01 and mean_luma >= 2.0
    aspect = round(w / float(max(1, h)), 3)
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "bytes": size,
        "width": w,
        "height": h,
        "aspect_ratio": aspect,
        "nonblack_ratio": round(ratio, 4),
        "mean_luma": round(mean_luma, 2),
        "sha256": sha[:16],
    }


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


def evaluate_motion_sequence(
    frame_paths: list[Path],
    *,
    roi_norm: tuple[float, float, float, float] | None = None,
    min_mean_abs_diff: float = 1.5,
    max_psnr_db: float = 42.0,
) -> dict[str, Any]:
    """Evaluate consecutive playback frames for non-black content and real video motion."""
    frame_info = [analyze_png(p, roi_norm=roi_norm) for p in frame_paths]
    pairs: list[dict[str, Any]] = []
    for idx in range(len(frame_paths) - 1):
        m = compute_frame_motion(frame_paths[idx], frame_paths[idx + 1], roi_norm=roi_norm)
        m["pair"] = f"{frame_paths[idx].name}->{frame_paths[idx + 1].name}"
        pairs.append(m)

    nonblack_count = sum(1 for fi in frame_info if fi.get("ok"))
    moving_pairs = [
        p
        for p in pairs
        if p.get("ok")
        and float(p.get("mean_abs_diff", 0.0)) >= min_mean_abs_diff
        and float(p.get("psnr_db", 99.0)) <= max_psnr_db
    ]
    max_diff = max((float(p.get("mean_abs_diff", 0.0)) for p in pairs if p.get("ok")), default=0.0)
    min_psnr = min((float(p.get("psnr_db", 99.0)) for p in pairs if p.get("ok")), default=99.0)
    return {
        "ok": len(frame_paths) >= 2 and nonblack_count == len(frame_paths) and len(moving_pairs) >= 1,
        "frames_total": len(frame_paths),
        "frames_nonblack": nonblack_count,
        "moving_pairs": len(moving_pairs),
        "max_mean_abs_diff": round(max_diff, 3),
        "min_psnr_db": round(min_psnr, 2),
        "frames": frame_info,
        "pairs": pairs,
    }


def analyze_delivery_klog(klog_text: str) -> dict[str, Any]:
    """Extract Wi-Fi DHCP, BT IBS, GPU BO pool, audio dry-run/PCM, VPU, Camera, and OBS-01 metrics."""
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
    bo_pool_ok = bool(bo_matches) and bo_pool_mib >= 1536 and bo_fell_back_max == 0 and bo_scattered_max == 0

    prm42_seen = bool(RE_AUDIO_PRM_42.search(text))
    dry1_seen = bool(RE_AUDIO_DRY_1.search(text))
    live_audio_forbidden_hits = len(RE_AUDIO_LIVE_FORBIDDEN.findall(text))
    silence_invariant_ok = prm42_seen and dry1_seen and live_audio_forbidden_hits == 0

    audio_sessions: list[dict[str, Any]] = []
    for m in RE_AUDIO_SESSION_PASS.finditer(text):
        lr_l = int(m.group(4)) if m.group(4) is not None else int(m.group(6))
        lr_r = int(m.group(5)) if m.group(5) is not None else int(m.group(6))
        audio_sessions.append(
            {
                "session": int(m.group(1)),
                "has_out": int(m.group(2)),
                "nonzero": int(m.group(3)),
                "max_l": lr_l,
                "max_r": lr_r,
                "starved": int(m.group(7)),
            }
        )
    nonzero_pcm_sessions = [
        s for s in audio_sessions if s["has_out"] >= 1 and s["nonzero"] > 0 and (s["max_l"] > 0 or s["max_r"] > 0)
    ]
    stereo_pcm_sessions = [
        s for s in nonzero_pcm_sessions if s["max_l"] > 0 and s["max_r"] > 0
    ]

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
        "audio_pcm": {
            "ok": len(nonzero_pcm_sessions) >= 1,
            "stereo_ok": len(stereo_pcm_sessions) >= 1,
            "sessions_total": len(audio_sessions),
            "nonzero_sessions": len(nonzero_pcm_sessions),
            "stereo_sessions": len(stereo_pcm_sessions),
            "sessions": audio_sessions[-10:],
        },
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
) -> dict[str, Any]:
    """Compute strict quantitative PASS/FAIL verdict across every delivery gate pillar."""
    reasons: list[str] = []

    apps_total = int(apps_18_report.get("total") or 0)
    apps_ok = int(apps_18_report.get("nonblack_ok") or 0)
    if apps_total < 18 or apps_ok < apps_total:
        reasons.append(f"apps_18_incomplete:{apps_ok}/{apps_total}")

    safari_motion = safari_av.get("motion") or {}
    if not safari_motion.get("ok"):
        reasons.append(
            f"safari_video_no_motion:diff={safari_motion.get('max_mean_abs_diff')},psnr={safari_motion.get('min_psnr_db')}"
        )
    if int((klog_invariants.get("video_pipeline") or {}).get("webkit_media_hits") or 0) < 1:
        reasons.append("safari_webkit_or_vpu_missing_in_klog")

    bili_motion = bilibili_av.get("motion") or {}
    if not bili_motion.get("ok"):
        reasons.append(
            f"bilibili_video_no_motion:diff={bili_motion.get('max_mean_abs_diff')},psnr={bili_motion.get('min_psnr_db')}"
        )
    if not bilibili_av.get("upright_aspect_ok", False):
        reasons.append("bilibili_aspect_ratio_invalid")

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

    m_cr = RE_HEALTH_CRASHES.search(health_text or "")
    health_crashes = int(m_cr.group(1)) if m_cr else -1
    if health_rc != 0 or bool(RE_HEALTH_FAIL.search(health_text or "")):
        reasons.append(f"zctl_health_failed:rc={health_rc}")

    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "UNKNOWN")
    redlines = doctor_report.get("redlines") or {}
    failed_redlines = [k for k, v in redlines.items() if isinstance(v, dict) and v.get("failed")]
    if doctor_rc != 0 or doc_verdict != "PASS" or failed_redlines:
        reasons.append(f"klog_doctor_failed:rc={doctor_rc},verdict={doc_verdict},redlines={failed_redlines}")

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
    }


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
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
) -> dict[str, Any]:
    """Run complete offline preflight checks without touching any phone/USB/LAN."""
    errors: list[str] = []
    checks: dict[str, Any] = {}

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
        pf = run_cmd_fn(
            [
                sys.executable,
                str(reg_script),
                "--mode",
                "smoke",
                "--require-silent-bootargs",
                "--image",
                str(image),
                "--dry-run",
            ],
            env=env,
            timeout=30,
        )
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

    # Verify stock Android rollback boot image
    sb_ok = stock_boot.is_file() and stock_boot.stat().st_size > 0
    checks["stock_boot"] = {
        "ok": sb_ok,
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

    return {"ok": len(errors) == 0, "errors": errors, "checks": checks}


def _run_gate_postprocessors(
    *,
    klog_path: Path,
    out_dir: Path,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
) -> tuple[int, dict[str, Any], int, dict[str, Any]]:
    """Run zizhan-klog-doctor.py --strict and zizhan-crash-triage.py, emitting JSON artifacts."""
    doctor_json = out_dir / "doctor.json"
    doc_p = run_cmd_fn(
        [
            sys.executable,
            str(REPO_ROOT / "tools/zizhan/mac/zizhan-klog-doctor.py"),
            "--strict",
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


def main(argv: list[str] | None = None) -> int:
    src = DEFAULT_SRC
    default_img = src / "out/phase86-v62-obs15-16-silent/pong-xnu-initial.img"
    default_out = src / "work/ipa-compat-1210/wave-phase87-delivery-gate"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="100%-silent boot image path")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, JSON reports")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b image for pure-RAM return")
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
    args = ap.parse_args(argv)

    heavy_dwell_s = max(MIN_HEAVY_DWELL_S, float(args.heavy_dwell_s))
    fold_cycles = max(1, int(args.fold_cycles))
    img = Path(args.image)
    out_dir = Path(args.out)
    stock_boot = Path(args.stock_boot)

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    os.environ["PATH"] = env["PATH"]

    preflight = run_dry_run_preflight(
        image=img,
        stock_boot=stock_boot,
        src_root=src,
        env=env,
        expected_sha256_prefix=args.expected_sha256_prefix,
        check_handoff=not args.skip_handoff_check,
        allow_cam_ife0=True,
        allow_outer_o2=args.allow_outer_o2,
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
        return _default_run_cmd(cmd, env=env, timeout=timeout)

    def _discover(deadline_s: float = 130.0) -> str:
        t0 = time.monotonic()
        while time.monotonic() - t0 < deadline_s:
            try:
                found = zctl_mod.discover_host(src, 8089, require_live=True)
                if found:
                    return found
            except Exception:
                pass
            time.sleep(2.0)
        raise RuntimeError("Timed out waiting for debugd :8089")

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
        if args.already_in_fastboot:
            fbd = _default_run_cmd(["fastboot", "devices"], env=env, timeout=15.0)
            summary["fastboot_devices_pre"] = (fbd.stdout + fbd.stderr).strip()
            if "fastboot" not in fbd.stdout:
                raise RuntimeError(f"--already-in-fastboot requested but no fastboot device found: {fbd.stdout!r}")
        else:
            # Read-only LAN :8090 cooldown & thermal check before any USB/ADB entry
            st_p = _default_run_cmd(
                [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
                env=env,
                timeout=20.0,
            )
            if st_p.returncode != 0:
                raise RuntimeError(f"lan-rescue status failed rc={st_p.returncode}: {st_p.stderr}")
            lan_st = json.loads(st_p.stdout).get("status") or {}
            uptime_s = int(lan_st.get("uptime_s") or 0)
            batt_c = float(lan_st.get("batt_temp_dc") or 0) / 10.0
            summary["pre_android_status"] = lan_st
            if uptime_s < args.min_cooldown_s:
                raise RuntimeError(f"cooldown gate failed: uptime_s={uptime_s} < {args.min_cooldown_s}")
            if batt_c > args.max_batt_temp_c:
                raise RuntimeError(f"thermal gate failed: batt_c={batt_c:.1f} > {args.max_batt_temp_c:.1f}")

            _default_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=20.0)
            ph_p = _default_run_cmd(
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
            ph_obj = json.loads(ph_p.stdout) if ph_p.stdout.strip().startswith("{") else {}
            summary["preflight_host"] = ph_obj
            usb_cd = ph_obj.get("usb_cooldown") if isinstance(ph_obj.get("usb_cooldown"), dict) else {}
            if not usb_cd.get("safe_for_fastboot_without_replug"):
                raise RuntimeError(f"preflight-host blocked fastboot: {usb_cd or ph_obj}")

            # Single canonical usb-attach attempt (hard-stop zero blind retry on NO_FASTBOOT)
            att_p = _default_run_cmd(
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
            summary["usb_attach_rc"] = att_p.returncode
            summary["usb_attach_out"] = (att_p.stdout + att_p.stderr).strip()[-1500:]
            print("[usb-attach]", att_p.returncode, summary["usb_attach_out"], flush=True)
            if att_p.returncode != 0:
                raise RuntimeError(f"usb-attach FAILED rc={att_p.returncode} (hard-stop zero blind retry)")

        fb_p = _default_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45.0)
        summary["fastboot_boot"] = (fb_p.stdout + fb_p.stderr).strip()
        if fb_p.returncode != 0:
            raise RuntimeError(f"fastboot boot FAILED rc={fb_p.returncode}: {summary['fastboot_boot']}")
        booted_ios = True
        print("[fastboot boot]", summary["fastboot_boot"], flush=True)

        host = _discover(130.0)
        summary["debugd_host"] = host
        print("[debugd]", host, flush=True)
        time.sleep(4.0)
        _zctl(host, "keepalive", "360", timeout=15.0)
        _zctl(host, "open", "unlock", timeout=15.0)
        time.sleep(2.5)
        _shot(host, "00-home-unlocked.png")

        apps_18_entries: dict[str, dict[str, Any]] = {}

        # === Pillar 1a: 10 Stock/Utility + 4 Chinese Daily Residency Apps ===
        for idx, (slug, target) in enumerate(STOCK_DAILY_APPS_10 + CHINESE_RESIDENCY_APPS_4, start=1):
            dwell = heavy_dwell_s if slug in HEAVY_APP_SLUGS else 2.5
            _zctl(host, "open", target, timeout=20.0)
            time.sleep(dwell)
            _, s_info = _shot(host, f"01-app-{idx:02d}-{slug}.png")
            if not s_info.get("ok"):
                time.sleep(2.5)
                _, s_info = _shot(host, f"01-app-{idx:02d}-{slug}-retry.png")
            apps_18_entries[slug] = {"target": target, "dwell_s": dwell, "shot": s_info}
            if idx % 5 == 0:
                _zctl(host, "keepalive", "360", timeout=15.0)

        # === Pillar 2: Safari Bilibili Real Video Playback (OBS-13) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
        _zctl(host, "open", args.safari_video_url, timeout=20.0)
        time.sleep(8.0)
        p_saf_0, saf_0_info = _shot(host, "02-safari-01-loaded.png")
        apps_18_entries["safari"] = {
            "target": args.safari_video_url,
            "dwell_s": 8.0,
            "shot": saf_0_info,
        }
        _tap_scale2(host, SAFARI_PLAYER_TAP)
        time.sleep(3.0)
        saf_frames: list[Path] = []
        for fi in range(1, 4):
            pf, _ = _shot(host, f"02-safari-0{fi + 1}-play-t{fi}.png")
            saf_frames.append(pf)
            if fi < 3:
                time.sleep(2.5)
        safari_motion = evaluate_motion_sequence(saf_frames, roi_norm=SAFARI_VIDEO_ROI_NORM)
        # Fallback full-frame motion check if player layout shifts slightly
        if not safari_motion["ok"]:
            safari_motion_full = evaluate_motion_sequence(saf_frames, roi_norm=None)
            if safari_motion_full["ok"]:
                safari_motion = safari_motion_full
                safari_motion["roi_fallback"] = "full_frame"
        # Return Home so WebKit/mediaplaybackd flushes StopIO PCM summary
        _zctl(host, "key", "home", timeout=15.0)
        time.sleep(3.5)
        summary["safari_av"] = {
            "url": args.safari_video_url,
            "loaded_shot": saf_0_info,
            "motion": safari_motion,
        }

        # === Pillar 3: Native Bilibili App Real Video Playback (OBS-14) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
        bili_dwell = max(7.5, heavy_dwell_s)
        _zctl(host, "open", "bundle:tv.danmaku.bilianime", timeout=20.0)
        time.sleep(bili_dwell)
        _, bili_feed_info = _shot(host, "03-bili-01-feed.png")
        if not bili_feed_info.get("ok"):
            time.sleep(2.5)
            _, bili_feed_info = _shot(host, "03-bili-01-feed-retry.png")
        apps_18_entries["bilibili"] = {
            "target": "bundle:tv.danmaku.bilianime",
            "dwell_s": bili_dwell,
            "shot": bili_feed_info,
        }
        _tap_scale2(host, BILI_FIRST_CARD_TAP)
        time.sleep(5.0)
        _shot(host, "03-bili-02-pre-dismiss.png")
        _tap_scale2(host, BILI_ALERT_DISMISS_TAP)
        time.sleep(3.0)
        bili_frames: list[Path] = []
        for fi in range(1, 4):
            pf, _ = _shot(host, f"03-bili-0{fi + 2}-play-t{fi}.png")
            bili_frames.append(pf)
            if fi < 3:
                time.sleep(2.5)
        bili_motion = evaluate_motion_sequence(bili_frames, roi_norm=BILI_VIDEO_ROI_NORM)
        bili_aspect = float(bili_feed_info.get("aspect_ratio") or 0.0)
        # Inner panel scale=2 upright geometry is 1080x958 (aspect 1.127)
        upright_aspect_ok = 1.00 <= bili_aspect <= 1.25 and bool(bili_feed_info.get("ok"))
        # Return Home to flush Bilibili ZIZHAN_AUDIO_DAEMON StopIO stereo PCM
        _zctl(host, "key", "home", timeout=15.0)
        time.sleep(4.0)
        _zctl(host, "open", "wake", timeout=15.0)
        time.sleep(1.0)
        summary["bilibili_av"] = {
            "feed_shot": bili_feed_info,
            "upright_aspect_ok": upright_aspect_ok,
            "motion": bili_motion,
        }

        # === Pillar 4: Stock Camera.app -> Shutter -> Thumb ROI -> Photos.app (OBS-12) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
        _zctl(host, "open", "bundle:com.apple.camera", timeout=20.0)
        time.sleep(7.5)
        p_cam1, cam1_info = _shot(host, "04-cam-01-viewfinder.png")
        apps_18_entries["camera"] = {
            "target": "bundle:com.apple.camera",
            "dwell_s": 7.5,
            "shot": cam1_info,
        }
        _tap_scale2(host, CAM_BTN_SHUTTER)
        time.sleep(2.5)
        p_cam2, cam2_info = _shot(host, "04-cam-02-after-shutter.png")
        thumb_diff = compute_frame_motion(p_cam1, p_cam2, roi_norm=CAM_THUMB_ROI_NORM, diff_thresh=8)
        thumb_updated = bool(thumb_diff.get("ok")) and float(thumb_diff.get("mean_abs_diff", 0.0)) >= 2.0

        _tap_scale2(host, CAM_THUMB)
        time.sleep(4.0)
        p_photos, photos_info = _shot(host, "04-cam-03-photos-via-thumb.png")
        jump_diff = compute_frame_motion(p_cam2, p_photos, roi_norm=None, diff_thresh=8)
        thumb_jump_ok = bool(photos_info.get("ok")) and bool(jump_diff.get("ok")) and float(jump_diff.get("mean_abs_diff", 0.0)) >= 4.0
        opened_via = "camera_thumb"
        if not thumb_jump_ok:
            _zctl(host, "open", "bundle:com.apple.mobileslideshow", timeout=20.0)
            time.sleep(4.0)
            _, photos_info = _shot(host, "04-cam-03b-photos-fallback.png")
            opened_via = "bundle_fallback"
        apps_18_entries["photos"] = {
            "target": "bundle:com.apple.mobileslideshow",
            "opened_via": opened_via,
            "shot": photos_info,
        }
        # Go Home so Camera.app cleanly releases sensor rails
        _zctl(host, "key", "home", timeout=15.0)
        time.sleep(3.0)
        summary["camera_photos"] = {
            "viewfinder_ok": bool(cam1_info.get("ok")),
            "after_shutter_shot": cam2_info,
            "thumb_diff": thumb_diff,
            "thumb_updated": thumb_updated,
            "thumb_jump_diff": jump_diff,
            "photos_opened": bool(photos_info.get("ok")),
            "opened_via": opened_via,
            "photos_shot": photos_info,
        }

        # Finalize 18/18 app matrix summary
        nonblack_ok = sum(1 for slug, _ in DELIVERY_APPS_18 if (apps_18_entries.get(slug, {}).get("shot") or {}).get("ok"))
        summary["apps_18"] = {
            "total": len(DELIVERY_APPS_18),
            "nonblack_ok": nonblack_ok,
            "entries": apps_18_entries,
        }

        # === Pillar 5: Outer Cover Fold/Unfold + <1 W Deep-Sleep Wake (OBS-01) ===
        _zctl(host, "keepalive", "360", timeout=15.0)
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

        # Short <1 W deep-sleep + power-key wake (repeat_after_ms=10000)
        _zctl(host, "key", "power", "--repeat-after-ms", "10000", timeout=15.0)
        time.sleep(13.5)
        host = _discover(45.0)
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
            "outer_ok": outer_ok,
            "outer_shots": outer_shots,
            "inner_after_fold_shots": inner_after_fold_shots,
            "sleep_wake_ok": bool(wake_sh.get("ok")),
            "sleep_wake_shot": wake_sh,
        }

        # === Pillar 6: Health, Full Klog, Invariants, Doctor (--strict) & Crash-Triage ===
        hl = _zctl(host, "health", timeout=25.0)
        health_text = (hl.stdout or "").strip()
        health_rc = hl.returncode
        summary["health"] = health_text
        summary["health_rc"] = health_rc

        full_lp = _zctl(host, "log", "--since", "0", timeout=45.0)
        klog_text = full_lp.stdout or ""
        klog_path = out_dir / "klog-delivery-gate.txt"
        klog_path.write_text(klog_text, encoding="utf-8", errors="replace")
        summary["klog_bytes"] = len(klog_text)

        klog_inv = analyze_delivery_klog(klog_text)
        summary["klog_invariants"] = klog_inv

        doc_rc, doc_obj, tri_rc, tri_obj = _run_gate_postprocessors(
            klog_path=klog_path, out_dir=out_dir, env=env
        )
        summary["klog_doctor"] = {
            "rc": doc_rc,
            "verdict": doc_obj.get("overall_verdict") or doc_obj.get("verdict"),
            "redlines": doc_obj.get("redlines"),
        }
        summary["crash_triage"] = {
            "rc": tri_rc,
            "total": tri_obj.get("crash_count"),
            "blocking": tri_obj.get("blocking_crash_count"),
        }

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
        )
        summary["delivery_gate_verdict"] = verdict
    except Exception as exc:
        summary["error"] = str(exc)
    finally:
        if booted_ios:
            print("[return] Returning to fastboot -> stock Android (pure-RAM boot_b.stock.img)...", flush=True)
            try:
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
                if ret.get("return_android_ok") and not args.skip_post_reboot:
                    rb_p = _default_run_cmd(
                        [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"],
                        env=env,
                        timeout=30.0,
                    )
                    summary["post_clean_reboot"] = {
                        "rc": rb_p.returncode,
                        "out": (rb_p.stdout + rb_p.stderr).strip()[:240],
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
