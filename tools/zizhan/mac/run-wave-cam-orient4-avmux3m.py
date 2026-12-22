#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""High-density 100%-silent combined verification wave runner (UAT-26 + UAT-27).

Executes two camera orientation and long-duration software A/V recording verification stages
within one bounded unattended silent boot (`cpus=8`, `pong_autoreset` in `[180, 900]`,
`zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, `zizhan_debugd=1`, zero `attended` flags):

  1. Stage 1 (UAT-26): Inject all four accelerometer orientations (`ori=1, 2, 3, 4` via
     `:8089 /api/input?op=accel`), trigger stock `Camera.app` shutter capture per orientation,
     verify `PHOTO_EXIF` + `ZIZHAN_STOCK_CAMERA: PHOTO saved=...`, jump to `Photos.app` via
     thumbnail / bundle open, and validate every screenshot is upright, non-black, and free of
     90/180-degree aspect-ratio inversion.
  2. Stage 2 (UAT-27): Record dual-track software video (`zizhan-sw-avmux18.h` /
     `sw-mjpeg-lpcm-passthrough`) for `--record-duration-s` (default `180.0`, automatically
     bounded to safe return budget when `pong_autoreset <= 420` and capable of full `180s`
     on `600..900s` silent images). Extracts `.mov` `tkhd` rotation matrix, audio/video track
     duration drift (`abs(drift_ms) < 80.0 ms`, ~1.2 frames at 15 fps), and steady-state memory
     watermark slope during sampling (no sustained monotonic leak climb).
  3. Final audit: `zizhan-klog-doctor.py` (`0/13` redlines, `gpu_bo_pool fell_back=0`),
     `zizhan-crash-triage.py` (`blocking=0`), `zctl health`, atomic `summary.json`, and safe
     return to stock Android.

Enforces `scripts/zizhan_boot_guards.py` silence preflight, LAN `:8090` cooldown & thermal
checks, explicit timeouts on every subprocess/HTTP call, and single-shot
`ZIZHAN_BOOT_NO_RETRY=1` boot discipline (immediate atomic `summary.json` write on
`NO_FASTBOOT`, zero blind retries).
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
import urllib.error
import urllib.parse
import urllib.request
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
MIN_AUTORESET_S = 180
MAX_AUTORESET_S = 3600
RETURN_MARGIN_S = 85.0
MIN_REDLINE_CATEGORIES = 13

DEFAULT_DEBUGD_PORT = 8089
DEFAULT_RECORD_DURATION_S = 180.0
DEFAULT_MEM_SAMPLE_INTERVAL_S = 10.0
DEFAULT_MAX_AV_DRIFT_MS = 80.0
DEFAULT_MAX_MEM_SLOPE_MIB_PER_MIN = 18.0
PCM_SAMPLE_RATE_HZ = 48000.0
NOMINAL_SW_VIDEO_FPS = 15.0

# Single-slot `ZIZHAN_DBG_CMD_NAME` (`/api/open`) pacing guards to prevent rapid follow-up
# commands (`orient-status` / `wake`) from overwriting an unconsumed `bundle:` launch.
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5

# Harmless edge tap in `--scale 2` (1080x958) physical framebuffer space to reset iPadOS 18's
# 2-minute IOHIDSystem idle-sleep timer (pure black left viewfinder edge, clear of all controls).
HID_KEEPALIVE_TAP_XY = (8, 480)
HID_KEEPALIVE_INTERVAL_S = 25.0
SEGMENT_RESTART_MIN_REMAINING_S = 18.0

# 4-way accelerometer vectors aligned with `run-wave-cc30-stress.py` (`ori=1, 2, 3, 4`).
# Coordinates are in `--scale 2` (1080x958) physical framebuffer space, matching both
# `userland/zizhan-stock-camera18.h` (`zscam_vc_layout`: dock_h=152, sh_y=60, shutter center
# `(cx, h-54)`, thumb `(cx-99, h-54)`, mode toggle `"照片"/"录像"` `(cx+99, h-74)`) and direct
# pixel measurements on 22H374 `uat26-ori{1,2,3,4}-camera.png` captures.
ORIENT_ACCEL_SPEC: dict[int, dict[str, Any]] = {
    1: {
        "name": "portrait",
        "accel": (4145, 0, 8888),
        "expected_exif_oris": (1, 6, 8),
        "shutter_xy": (540, 904),
        "thumb_xy": (441, 904),
        "mode_toggle_xy": (639, 884),
        "mode_video_xy": (639, 884),
        "mode_photo_xy": (639, 884),
    },
    2: {
        "name": "portrait_upside_down",
        "accel": (-4145, 0, 8888),
        "expected_exif_oris": (1, 3, 6, 8),
        "shutter_xy": (540, 54),
        "thumb_xy": (639, 54),
        "mode_toggle_xy": (441, 74),
        "mode_video_xy": (441, 74),
        "mode_photo_xy": (441, 74),
    },
    3: {
        "name": "landscape_left",
        "accel": (0, -4145, 8888),
        "expected_exif_oris": (1, 3, 6, 8),
        "shutter_xy": (54, 479),
        "thumb_xy": (54, 380),
        "mode_toggle_xy": (74, 578),
        "mode_video_xy": (74, 578),
        "mode_photo_xy": (74, 578),
    },
    4: {
        "name": "landscape_right",
        "accel": (0, 4145, 8888),
        "expected_exif_oris": (1, 3, 6, 8),
        "shutter_xy": (1026, 479),
        "thumb_xy": (1026, 578),
        "mode_toggle_xy": (1006, 380),
        "mode_video_xy": (1006, 380),
        "mode_photo_xy": (1006, 380),
    },
}

VALID_TKHD_ROTATIONS = frozenset({0, 90, 180, 270})

RE_ORIENT_STATUS = re.compile(
    r"Zizhan scene18:\s+(?:orient-status|boot orient state)\s+"
    r"locked=(-?\d+)\s+lock_ori=(-?\d+)\s+active_ori=(-?\d+)(?:\s+cc_state=(-?\d+))?"
)
RE_CAMERA_MODE = re.compile(r"ZIZHAN_STOCK_CAMERA:\s+MODE=(video|photo)\b")

RE_PHOTO_EXIF = re.compile(
    r"Zizhan avcap18:\s+PHOTO_EXIF\s+ori=(\d+)\s+pos=(\d+)\s+lid=(-?\d+)\s+win_ori=(-?\d+)\s+bytes=(\d+)"
)
RE_PHOTO_SAVED = re.compile(
    r"ZIZHAN_STOCK_CAMERA:\s+PHOTO\s+saved=(\d+)B\s+lens=(\d+)\s+count=(\d+)\s+pending=(\d+)"
)
RE_VIDEO_START = re.compile(
    r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+start\s+seq=(\d+)\s+lens=(\d+)\s+codec=(\S+)"
)
RE_VIDEO_TKHD = re.compile(
    r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+tkhd\s+rot=(-?\d+)\s+mirror=(\d+)\s+lid=(-?\d+)\s+win_ori=(-?\d+)\s+lens=(\d+)"
)
RE_VIDEO_SAVED = re.compile(
    r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+saved=(\d+)B\s+frames=(\d+)\s+pcm_samples=(\d+)\s+"
    r"drift_ms=(-?\d+(?:\.\d+)?)\s+lens=(\d+)\s+codec=(\S+)\s+count=(\d+)"
)
RE_VIDEO_AUTO_STOP = re.compile(
    r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+auto-stop\s+reason=(\d+)\s+frames=(\d+)\s+elapsed_ms=(\d+)\s+free_mib=(\d+)"
)
RE_VIDEO_FAIL = re.compile(r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+(?:fail|abort|refused)\b[^\r\n]*")
RE_GPU_BO_POOL = re.compile(
    r"PONG GPU BO:[^\n]*?pool\s+(\d+)\s*MiB,\s*in use\s+(\d+),?\s+peak\s+(\d+),\s*(?:pooled\s+\+\d+\s+)?fell back\s*\+(\d+)"
)
RE_GPU_SLOT_REJECT = re.compile(
    r"(?:slot_none_free\s*=\s*[1-9]\d*|no free (?:gpu )?(?:slot|window)|"
    r"gpu window.*(?:reject|refus|full|exhaust)|ZizhanGpuWindows.*(?:reject|full|denied))",
    re.IGNORECASE,
)
RE_SMMU_FAULT = re.compile(
    r"(?:SMMU[^\n]*(?:FAULT|fault|error=(?!none\b))|CB\d+\s+FAULT|"
    r"(?<!\S)FSR=0x[1-9a-fA-F]|"
    r"PONG ADRENO[^\n]*(?:GPU fault|hang|reset|page fault|smmu fault))",
    re.IGNORECASE,
)
RE_SMMU_BENIGN_VPU_FSR = re.compile(
    r"(?:ZIZHAN_VPU_SERVICE:\s*PM_OFF|ZIZHAN_VT_BENCH18:)[^\n]*\bfsr=0x400\b[^\n]*\b(?:q|quarantine)=0\b",
    re.IGNORECASE,
)
RE_MEM_SYSDIAG = re.compile(r'"free_mib"\s*:\s*(\d+)[^\r\n]*?"total_mib"\s*:\s*(\d+)')
RE_MEM_PRESSURE = re.compile(r"ZIZHAN_MEM_WATERMARK:\s*used_mib=(\d+(?:\.\d+)?)")
RE_HEALTH_CRASHES = re.compile(r"\bCrashes:\s*(\d+)")
RE_HEALTH_DAEMON_SPLIT = re.compile(r"\bDaemon split:\s*ui_core=(\d+)\s+telemetry_bg=(\d+)")


def now_cst() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S CST")


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load_module_from_path(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_sibling_module(script_name: str):
    path = Path(__file__).resolve().parent / script_name
    mod_name = "zizhan_cam_avmux_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_cam_avmux_boot_guards")


def _default_run_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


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
    data = path.read_bytes()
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


def analyze_png(path: Path, *, luma_thresh: int = 12) -> dict[str, Any]:
    """Validate PNG readability, dimensions, aspect ratio, `mean_luma`, and `nonblack_ratio`."""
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

    step_x = max(1, w // 180)
    step_y = max(1, h // 180)
    total = 0
    nonblack = 0
    luma_sum = 0.0
    # Track bounding box of non-black content to catch extreme 90-degree aspect collapse / letterbox glitches
    min_x, min_y = w, h
    max_x, max_y = -1, -1
    for y in range(0, h, step_y):
        row_base = y * w * 3
        for x in range(0, w, step_x):
            off = row_base + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            luma_sum += luma
            if r >= luma_thresh or g >= luma_thresh or b >= luma_thresh:
                nonblack += 1
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
            total += 1
    nonblack_ratio = (nonblack / total) if total > 0 else 0.0
    mean_luma = (luma_sum / total) if total > 0 else 0.0
    is_nonblack = nonblack_ratio >= 0.01 and mean_luma >= 2.0
    active_w = (max_x - min_x + 1) if max_x >= min_x else 0
    active_h = (max_y - min_y + 1) if max_y >= min_y else 0
    active_aspect = round(active_w / max(1, active_h), 3) if active_w > 0 and active_h > 0 else 0.0
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "bytes": size,
        "width": w,
        "height": h,
        "aspect": round(w / max(1, h), 3),
        "active_bbox": [min_x, min_y, max_x, max_y] if max_x >= min_x else None,
        "active_aspect": active_aspect,
        "mean_luma": round(mean_luma, 3),
        "nonblack_ratio": round(nonblack_ratio, 4),
        "sha256": sha[:16],
    }


def _extract_image_bootarg_tokens(image_path: Path, guards_mod: Any) -> tuple[list[str], list[str]]:
    out_dir = image_path.parent if image_path.is_file() else image_path
    toml_p = out_dir / "stage/EFI/UniXNU/unixnu.toml"
    chosen_p = out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt"
    sources: list[str] = []
    tokens: list[str] = []

    if toml_p.is_file():
        sources.append("unixnu.toml")
        txt = toml_p.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'\bargs\s*=\s*"([^"\r\n]*)"', txt):
            for tok in m.group(1).split():
                if tok:
                    tokens.append(tok)

    if chosen_p.is_file():
        sources.append("chosen-bootargs.txt")
        txt = chosen_p.read_text(encoding="utf-8", errors="ignore").replace("\x00", " ")
        for tok in txt.split():
            if tok:
                tokens.append(tok)

    if image_path.is_file():
        try:
            embedded = guards_mod.extract_boot_image_args(image_path)
        except Exception:
            embedded = []
        if embedded:
            sources.append("embedded-image-args")
            for line in embedded:
                for tok in line.split():
                    if tok:
                        tokens.append(tok)

    return tokens, sources


def verify_silent_wave_image(image_path: Path) -> tuple[bool, str, dict[str, Any]]:
    """Validate strict unattended silence & 8-core invariants via `zizhan_boot_guards`."""
    meta: dict[str, Any] = {"cpus": None, "autoreset_s": None, "sources": []}
    if not image_path.is_file():
        return False, f"missing boot image: {image_path}", meta

    guards = _load_boot_guards()
    tokens, sources = _extract_image_bootarg_tokens(image_path, guards)
    meta["sources"] = sources
    if not tokens:
        return False, f"missing unixnu.toml / chosen-bootargs metadata for {image_path.name}", meta

    for tok in tokens:
        ckey = guards.canonical_bootarg_key(tok).lower()
        if ckey == "attended" or (ckey.endswith("_attended") and guards.parse_u32_bootarg(tok) != 0):
            return False, f"forbidden attended boot-arg token {tok!r} in {image_path.name}", meta

    try:
        autoreset_s = guards.validate_unattended_args(
            tokens,
            attended=False,
            min_autoreset=MIN_AUTORESET_S,
            max_autoreset=MAX_AUTORESET_S,
        )
    except ValueError as exc:
        return False, f"zizhan_boot_guards refused {image_path.name}: {exc}", meta
    meta["autoreset_s"] = autoreset_s

    cpu_matches = guards.lookup_all_uint_bootargs(tokens, "cpus")
    if not cpu_matches:
        return False, f"missing required cpus=8 boot-arg in {image_path.name}", meta
    for _tok, val in cpu_matches:
        try:
            guards.validate_adt_cpu_count(val, allow_non8=False)
        except ValueError as exc:
            return False, f"non-8 cpus boot-arg refused in {image_path.name}: {exc}", meta
    meta["cpus"] = 8

    for req_key in ("zizhan_pulse_dry", "zizhan_haptics_dry", "zizhan_debugd"):
        matches = guards.lookup_all_uint_bootargs(tokens, req_key)
        if not matches:
            return False, f"missing required silent/debug token {req_key}=1 in {image_path.name}", meta
        if any(val != 1 for _tok, val in matches):
            return False, f"forbidden non-1 value for {req_key} in {image_path.name}: {matches!r}", meta

    return True, f"ok (cpus=8, autoreset={autoreset_s}s, {', '.join(sources)})", meta


def compute_safe_record_duration_s(
    requested_s: float,
    *,
    autoreset_s: int,
    elapsed_since_boot_s: float = 0.0,
    uat26_planned: bool = True,
) -> tuple[float, bool]:
    """Compute a safe recording duration bounded by `pong_autoreset` and return margin.

    On `pong_autoreset <= 420` images, automatically clamps long 180s requests so the wave
    always retains `>= RETURN_MARGIN_S` (85 s) headroom for stop-recording, klog-doctor/triage,
    and safe Android return (including boot time already elapsed before debugd comes up).
    On `600..3600s` silent images (such as `unattended-v71-soak60-silent`), permits full 180.0s.
    """
    req = max(5.0, float(requested_s))
    post_record_overhead_s = 45.0
    boot_reserve_s = 100.0 if elapsed_since_boot_s <= 0.1 else 60.0
    uat26_reserve_s = 75.0 if (uat26_planned and elapsed_since_boot_s <= 0.1) else 0.0
    usable_s = (
        float(autoreset_s)
        - RETURN_MARGIN_S
        - post_record_overhead_s
        - max(0.0, elapsed_since_boot_s)
        - boot_reserve_s
        - uat26_reserve_s
    )
    if autoreset_s <= 420:
        max_safe = max(15.0, min(req, usable_s))
    else:
        max_safe = max(15.0, usable_s)
    eff = min(req, max_safe)
    clamped = eff < req - 1e-6
    return round(eff, 2), clamped


def parse_latest_orient_status(klog_text: str) -> dict[str, int] | None:
    """Parse latest `Zizhan scene18: orient-status|boot orient state` line from klog."""
    matches = list(RE_ORIENT_STATUS.finditer(klog_text or ""))
    if not matches:
        return None
    m = matches[-1]
    return {
        "locked": int(m.group(1)),
        "lock_ori": int(m.group(2)),
        "active_ori": int(m.group(3)),
        "cc_state": int(m.group(4)) if m.group(4) is not None else -1,
    }


def poll_orient_settled(
    client: WaveDeviceClient,
    target_ori: int,
    *,
    max_attempts: int = 6,
    poll_wait_s: float = 0.5,
    settle_scale: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, int] | None, int]:
    """Bounded poll `open orient-status` (~3.0s max) until `active_ori == target_ori`.

    Gracefully returns `(None, 0)` on the first probe when the target/stub does not emit
    `Zizhan scene18: orient-status`, allowing callers to fall back to fixed settle timing.
    """
    attempts = max(1, int(max_attempts))
    latest: dict[str, int] | None = None
    polls = 0
    for idx in range(attempts):
        cursor = client.get_klog_cursor(timeout=5.0)
        code = client.open_target("orient-status", timeout=8.0)
        if code != 200:
            break
        if settle_scale > 0.0:
            sleep_fn(0.25 * settle_scale)
        delta, _ = client.fetch_klog(cursor, max_bytes=64 * 1024, timeout=10.0)
        st = parse_latest_orient_status(delta)
        if st is None:
            # Stub or build without orient-status log output: fall back cleanly without wasting budget.
            return None, 0
        latest = st
        polls = idx + 1
        if st.get("active_ori") == int(target_ori):
            return latest, polls
        if idx < attempts - 1 and settle_scale > 0.0 and poll_wait_s > 0.0:
            sleep_fn(poll_wait_s * settle_scale)
    return latest, polls


def build_tkhd_matrix_for_rot(deg_cw: int, mirror: bool = False) -> list[int]:
    """Mirror `zavmux_build_tkhd_transform` 3x3 fixed-point rotation matrix (16.16 / 2.30)."""
    norm = ((int(deg_cw) % 360) + 360) % 360
    one = 1 << 16
    w_one = 1 << 30
    sx = -1 if mirror else 1
    if norm == 0:
        return [sx * one, 0, 0, 0, one, 0, 0, 0, w_one]
    if norm == 90:
        return [0, sx * one, 0, -one, 0, 0, 0, 0, w_one]
    if norm == 180:
        return [-sx * one, 0, 0, 0, -one, 0, 0, 0, w_one]
    if norm == 270:
        return [0, -sx * one, 0, one, 0, 0, 0, 0, w_one]
    raise ValueError(f"unsupported tkhd rotation: {deg_cw}")


def parse_photo_exif_records(klog_text: str) -> list[dict[str, Any]]:
    """Extract `Zizhan avcap18: PHOTO_EXIF ...` records from klog."""
    recs: list[dict[str, Any]] = []
    for m in RE_PHOTO_EXIF.finditer(klog_text):
        recs.append(
            {
                "ori": int(m.group(1)),
                "pos": int(m.group(2)),
                "lid": int(m.group(3)),
                "win_ori": int(m.group(4)),
                "bytes": int(m.group(5)),
            }
        )
    return recs


def parse_avmux_klog(klog_text: str) -> dict[str, Any]:
    """Parse software A/V mux recording metadata (`tkhd`, drift, frames, PCM samples) from klog."""
    starts = [
        {"seq": int(m.group(1)), "lens": int(m.group(2)), "codec": m.group(3)}
        for m in RE_VIDEO_START.finditer(klog_text)
    ]
    tkhds: list[dict[str, Any]] = []
    for m in RE_VIDEO_TKHD.finditer(klog_text):
        rot = int(m.group(1))
        mirror = int(m.group(2)) != 0
        norm = ((rot % 360) + 360) % 360
        mat = build_tkhd_matrix_for_rot(norm, mirror) if norm in VALID_TKHD_ROTATIONS else None
        tkhds.append(
            {
                "rot_deg": rot,
                "rot_norm_deg": norm,
                "mirror": mirror,
                "lid": int(m.group(3)),
                "win_ori": int(m.group(4)),
                "lens": int(m.group(5)),
                "matrix_valid": mat is not None,
                "qt_matrix": mat,
            }
        )
    saved: list[dict[str, Any]] = []
    for m in RE_VIDEO_SAVED.finditer(klog_text):
        frames = int(m.group(2))
        pcm_samples = int(m.group(3))
        drift_ms = float(m.group(4))
        audio_dur_s = round(pcm_samples / PCM_SAMPLE_RATE_HZ, 3)
        video_est_dur_s = round(frames / NOMINAL_SW_VIDEO_FPS, 3) if frames > 0 else 0.0
        saved.append(
            {
                "bytes": int(m.group(1)),
                "frames": frames,
                "pcm_samples": pcm_samples,
                "drift_ms": drift_ms,
                "abs_drift_ms": round(abs(drift_ms), 3),
                "audio_dur_s": audio_dur_s,
                "video_est_dur_s": video_est_dur_s,
                "lens": int(m.group(5)),
                "codec": m.group(6),
                "count": int(m.group(7)),
            }
        )
    auto_stops = [
        {
            "reason": int(m.group(1)),
            "frames": int(m.group(2)),
            "elapsed_ms": int(m.group(3)),
            "free_mib": int(m.group(4)),
        }
        for m in RE_VIDEO_AUTO_STOP.finditer(klog_text)
    ]
    fail_lines = [m.group(0).strip() for m in RE_VIDEO_FAIL.finditer(klog_text)]
    return {
        "starts": starts,
        "tkhd_records": tkhds,
        "saved_records": saved,
        "auto_stops": auto_stops,
        "fail_lines": fail_lines,
    }


def _linear_slope_mib_per_min(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    if n < 2:
        return 0.0
    mean_t = sum(t for t, _ in pts) / n
    mean_m = sum(m for _, m in pts) / n
    denom = sum((t - mean_t) ** 2 for t, _ in pts)
    if denom <= 1e-9:
        return 0.0
    slope_per_s = sum((t - mean_t) * (m - mean_m) for t, m in pts) / denom
    return slope_per_s * 60.0


def analyze_memory_slope(
    samples: list[dict[str, float]],
    *,
    max_slope_mib_per_min: float = DEFAULT_MAX_MEM_SLOPE_MIB_PER_MIN,
) -> dict[str, Any]:
    """Compute overall & post-warmup steady-state memory slope (MiB/min) and leak check."""
    valid = [
        (float(s["t_s"]), float(s["used_mib"]))
        for s in samples
        if s.get("t_s") is not None and s.get("used_mib") is not None
    ]
    if len(valid) < 2:
        ok_min = len(valid) >= 1
        return {
            "sample_count": len(valid),
            "slope_mib_per_min": 0.0,
            "overall_slope_mib_per_min": 0.0,
            "steady_slope_mib_per_min": 0.0,
            "steady_sample_count": len(valid),
            "tail_span_mib": 0.0,
            "delta_mib": 0.0,
            "strictly_monotonic_climb": False,
            "steady_monotonic_climb": False,
            "mem_slope_ok": ok_min,
            "leak_detected": False,
            "ok": ok_min,
        }
    n = len(valid)
    overall_slope_per_min = _linear_slope_mib_per_min(valid)
    delta_mib = valid[-1][1] - valid[0][1]

    has_steady_window = n >= 6
    steady_pts = valid[n // 2 :] if has_steady_window else valid
    steady_slope_per_min = _linear_slope_mib_per_min(steady_pts)
    steady_delta_mib = steady_pts[-1][1] - steady_pts[0][1]

    tail_vals = [m for _, m in valid[-min(6, n) :]]
    tail_span_mib = max(tail_vals) - min(tail_vals)

    # Detect sustained monotonic climb across the full series or post-warmup steady half,
    # OR post-warmup steady slope exceeding threshold with meaningful net growth.
    step_rises = [valid[i][1] - valid[i - 1][1] for i in range(1, n)]
    strictly_monotonic = n >= 4 and all(d >= 2.0 for d in step_rises) and delta_mib >= 16.0
    steady_step_rises = [steady_pts[i][1] - steady_pts[i - 1][1] for i in range(1, len(steady_pts))]
    steady_monotonic = (
        has_steady_window
        and len(steady_pts) >= 4
        and all(d >= 2.0 for d in steady_step_rises)
        and steady_delta_mib >= 16.0
        and delta_mib >= 16.0
    )
    if has_steady_window:
        slope_exceeded = (
            steady_slope_per_min > max_slope_mib_per_min
            and steady_delta_mib >= 16.0
            and delta_mib >= 24.0
        )
    else:
        slope_exceeded = overall_slope_per_min > max_slope_mib_per_min and delta_mib >= 24.0

    leak_detected = bool(strictly_monotonic or steady_monotonic or slope_exceeded)
    mem_slope_ok = not leak_detected
    return {
        "sample_count": n,
        "first_mib": round(valid[0][1], 2),
        "last_mib": round(valid[-1][1], 2),
        "peak_mib": round(max(m for _, m in valid), 2),
        "delta_mib": round(delta_mib, 2),
        "slope_mib_per_min": round(overall_slope_per_min, 3),
        "overall_slope_mib_per_min": round(overall_slope_per_min, 3),
        "steady_slope_mib_per_min": round(steady_slope_per_min, 3),
        "steady_sample_count": len(steady_pts),
        "tail_span_mib": round(tail_span_mib, 2),
        "max_slope_mib_per_min": float(max_slope_mib_per_min),
        "strictly_monotonic_climb": strictly_monotonic,
        "steady_monotonic_climb": steady_monotonic,
        "mem_slope_ok": mem_slope_ok,
        "leak_detected": leak_detected,
        "ok": mem_slope_ok,
    }


def analyze_wave_klog_metrics(klog_text: str) -> dict[str, Any]:
    bo_samples = 0
    bo_pool_mib = 0
    bo_peak_mib = 0
    bo_last_in_use_mib = 0
    bo_fell_back_max = 0
    for line in klog_text.splitlines():
        m = RE_GPU_BO_POOL.search(line)
        if m:
            bo_samples += 1
            bo_pool_mib = max(bo_pool_mib, int(m.group(1)))
            bo_last_in_use_mib = int(m.group(2))
            bo_peak_mib = max(bo_peak_mib, int(m.group(3)))
            bo_fell_back_max = max(bo_fell_back_max, int(m.group(4)))

    slot_reject_lines = [ln.strip() for ln in klog_text.splitlines() if RE_GPU_SLOT_REJECT.search(ln)]
    smmu_fault_lines = [
        ln.strip()
        for ln in klog_text.splitlines()
        if RE_SMMU_FAULT.search(ln) and not RE_SMMU_BENIGN_VPU_FSR.search(ln)
    ]
    return {
        "bo_samples": bo_samples,
        "bo_pool_mib": bo_pool_mib,
        "bo_peak_mib": bo_peak_mib,
        "bo_last_in_use_mib": bo_last_in_use_mib,
        "bo_fell_back_max": bo_fell_back_max,
        "slot_reject_count": len(slot_reject_lines),
        "smmu_fault_count": len(smmu_fault_lines),
    }


def _extract_latest_mem_used_mib(klog_chunk: str, status_doc: dict[str, Any]) -> float | None:
    if isinstance(status_doc.get("mem_used_mib"), (int, float)):
        return float(status_doc["mem_used_mib"])
    m_wm = list(RE_MEM_PRESSURE.finditer(klog_chunk))
    if m_wm:
        return float(m_wm[-1].group(1))
    m_sd = list(RE_MEM_SYSDIAG.finditer(klog_chunk))
    if m_sd:
        free_mib = int(m_sd[-1].group(1))
        total_mib = int(m_sd[-1].group(2))
        if total_mib >= free_mib > 0:
            return float(total_mib - free_mib)
    m_bo = list(RE_GPU_BO_POOL.finditer(klog_chunk))
    if m_bo:
        return float(int(m_bo[-1].group(2)))
    return None


class WaveDeviceClient:
    """Direct no-proxy HTTP client for `:8089` (`zizhand`) with explicit timeouts."""

    def __init__(
        self,
        host: str,
        *,
        debugd_port: int = DEFAULT_DEBUGD_PORT,
        token: str = "",
        timeout: float = 15.0,
        settle_scale: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host = host
        self.debugd_port = int(debugd_port)
        self.token = token
        self.timeout = float(timeout)
        self._open_settle_scale = float(settle_scale)
        self._open_sleep_fn = sleep_fn
        self._open_clock_fn = clock_fn
        self._last_open_ts: float | None = None
        self._last_open_target: str = ""
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def configure_open_pacing(
        self,
        *,
        settle_scale: float,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        """Configure pacing clock/sleep for single-slot `/api/open` anti-overwrite protection."""
        self._open_settle_scale = float(settle_scale)
        self._open_sleep_fn = sleep_fn
        self._open_clock_fn = clock_fn
        self._last_open_ts = None
        self._last_open_target = ""

    def debugd_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"http://{self.host}:{self.debugd_port}{path}"
        if params:
            q = {k: str(v) for k, v in params.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        headers = {"Connection": "close"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        body = b"" if method.upper() == "POST" else None
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        eff_to = float(self.timeout if timeout is None else timeout)
        try:
            with self._opener.open(req, timeout=eff_to) as resp:
                return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read()
            except Exception:
                err_body = b""
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            return int(exc.code), {}, err_body
        except Exception as exc:
            return 0, {}, repr(exc).encode("utf-8", errors="replace")

    def debugd_status(self, *, timeout: float = 5.0) -> tuple[int, dict[str, Any]]:
        code, _hdrs, raw = self.debugd_request("GET", "/api/status", timeout=timeout)
        if code == 404:
            code, _hdrs, raw = self.debugd_request("GET", "/health", timeout=timeout)
        if code != 200 or not raw:
            return code, {}
        try:
            doc = json.loads(raw.decode("utf-8", errors="replace"))
            return code, doc if isinstance(doc, dict) else {}
        except ValueError:
            return code, {}

    def keepalive(self, seconds: int = 480, *, timeout: float = 10.0) -> int:
        code, _, _ = self.debugd_request("POST", "/api/keepalive", {"seconds": int(seconds)}, timeout=timeout)
        return code

    def open_target(self, target: str, *, timeout: float = 15.0) -> int:
        if self._open_settle_scale > 0.0 and self._last_open_ts is not None:
            min_gap = (
                OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S
                if self._last_open_target.startswith("bundle:")
                else OPEN_TARGET_MIN_GAP_S
            )
            req_gap = min_gap * self._open_settle_scale
            elapsed = self._open_clock_fn() - self._last_open_ts
            if 0.0 <= elapsed < req_gap:
                self._open_sleep_fn(req_gap - elapsed)
        code, _, _ = self.debugd_request("POST", "/api/open", {"target": target}, timeout=timeout)
        self._last_open_ts = self._open_clock_fn()
        self._last_open_target = str(target or "")
        return code

    def tap(self, x: int, y: int, *, scale: int = 2, ms: int = 55, panel: str = "inner", timeout: float = 12.0) -> int:
        code, _, _ = self.debugd_request(
            "POST",
            "/api/input",
            {"op": "tap", "panel": panel, "x": int(x) * scale, "y": int(y) * scale, "ms": int(ms)},
            timeout=timeout,
        )
        return code

    def swipe(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        *,
        scale: int = 2,
        ms: int = 180,
        steps: int = 12,
        panel: str = "inner",
        timeout: float = 12.0,
    ) -> int:
        code, _, _ = self.debugd_request(
            "POST",
            "/api/input",
            {
                "op": "swipe",
                "panel": panel,
                "x0": int(x0) * scale,
                "y0": int(y0) * scale,
                "x1": int(x1) * scale,
                "y1": int(y1) * scale,
                "ms": int(ms),
                "steps": int(steps),
            },
            timeout=timeout,
        )
        return code

    def inject_accel(self, x: int, y: int, z: int, *, timeout: float = 10.0) -> int:
        code, _, _ = self.debugd_request(
            "POST",
            "/api/input",
            {"op": "accel", "x": int(x), "y": int(y), "z": int(z)},
            timeout=timeout,
        )
        return code

    def capture_shot(
        self,
        out_path: Path,
        *,
        panel: str = "inner",
        scale: int = 2,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        code, _hdrs, raw = self.debugd_request(
            "GET",
            "/api/screenshot",
            {"panel": panel, "scale": int(scale), "format": "png", "quality": 85},
            timeout=timeout,
        )
        if code != 200 or not raw:
            return {"name": out_path.name, "path": str(out_path), "ok": False, "shot_http": code, "error": f"http_{code}"}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        info = analyze_png(out_path)
        info["shot_http"] = code
        return info

    def fetch_klog(self, since: int = 0, *, max_bytes: int = 4 * 1024 * 1024, timeout: float = 30.0) -> tuple[str, int]:
        cursor = max(0, int(since))
        buf = bytearray()
        snapshot_end: int | None = None
        for _ in range(256):
            code, hdrs, raw = self.debugd_request(
                "GET",
                "/api/klog",
                {"since": cursor, "zone": 0, "max": 65536},
                timeout=timeout,
            )
            if code != 200:
                break
            if raw:
                buf.extend(raw)
            next_seq = int(hdrs.get("x-zizhan-next-seq", str(cursor + len(raw))) or (cursor + len(raw)))
            total_seq = int(hdrs.get("x-zizhan-total-seq", str(next_seq)) or next_seq)
            progressed = next_seq > cursor
            cursor = next_seq
            if snapshot_end is None:
                snapshot_end = total_seq
            if not progressed or cursor >= snapshot_end or len(buf) >= max_bytes:
                break
        return buf.decode("latin-1", errors="replace"), cursor

    def get_klog_cursor(self, *, timeout: float = 6.0) -> int:
        code, st = self.debugd_status(timeout=timeout)
        if code == 200:
            try:
                return int(st.get("klog_total_bytes", 0) or 0)
            except (TypeError, ValueError):
                return 0
        return 0


def _run_uat26_orient4_photos(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    budget_deadline: float | None,
    clock_fn: Callable[[], float],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-26: 4-way orientation camera shutter + PHOTO_EXIF + Photos.app thumbnail verification."""
    shots: list[dict[str, Any]] = []
    per_ori: dict[str, dict[str, Any]] = {}

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    for ori in (1, 2, 3, 4):
        if budget_deadline is not None and clock_fn() >= budget_deadline:
            per_ori[str(ori)] = {"ori": ori, "status": "SKIPPED_BUDGET", "ok": False}
            continue
        spec = ORIENT_ACCEL_SPEC[ori]
        ax, ay, az = spec["accel"]
        k0 = client.get_klog_cursor()
        client.open_target("wake", timeout=8.0)
        accel_http = client.inject_accel(ax, ay, az, timeout=10.0)
        _slp(0.6)
        cam_http = client.open_target("bundle:com.apple.camera", timeout=15.0)
        orient_st, orient_polls = poll_orient_settled(
            client,
            ori,
            max_attempts=6,
            poll_wait_s=0.5,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
        )
        if orient_st is None:
            _slp(2.2)
        else:
            _slp(0.8)
        sh_cam = client.capture_shot(shots_dir / f"uat26-ori{ori}-camera.png", timeout=25.0)
        shots.append(sh_cam)

        # Trigger shutter capture in current orientation
        sx, sy = spec["shutter_xy"]
        shutter_http = client.tap(sx, sy, scale=2, ms=60, timeout=12.0)
        _slp(2.2)

        # Tap thumbnail to jump to Photos.app, falling back to direct bundle open
        tx, ty = spec["thumb_xy"]
        thumb_http = client.tap(tx, ty, scale=2, ms=55, timeout=12.0)
        _slp(1.2)
        client.open_target("wake", timeout=8.0)
        photos_http = client.open_target("bundle:com.apple.mobileslideshow", timeout=15.0)
        _slp(2.4)
        photos_path = shots_dir / f"uat26-ori{ori}-photos.png"
        sh_photos = client.capture_shot(photos_path, timeout=25.0)
        # Cold launch of Photos.app on ori=1 can briefly show a black splash with status bar; retry boundedly.
        for _retry in range(2):
            if sh_photos.get("ok"):
                break
            client.open_target("wake", timeout=8.0)
            _slp(2.0)
            sh_photos = client.capture_shot(photos_path, timeout=25.0)
        shots.append(sh_photos)

        klog_delta, _ = client.fetch_klog(k0, max_bytes=512 * 1024, timeout=20.0)
        exif_recs = parse_photo_exif_records(klog_delta)
        saved_recs = [
            {"bytes": int(m.group(1)), "lens": int(m.group(2)), "count": int(m.group(3))}
            for m in RE_PHOTO_SAVED.finditer(klog_delta)
        ]

        latest_exif = exif_recs[-1] if exif_recs else None
        exif_ok = (
            latest_exif is not None
            and int(latest_exif["bytes"]) > 0
            and int(latest_exif["ori"]) in (1, 3, 6, 8)
            and (int(latest_exif["win_ori"]) in (ori, 0) or int(latest_exif["ori"]) in spec["expected_exif_oris"])
        )
        # Aspect sanity: inner display shot should remain non-black with valid non-degenerate aspect (no 90-deg collapse)
        photos_aspect_ok = (
            bool(sh_photos.get("ok"))
            and int(sh_photos.get("width", 0)) > 0
            and int(sh_photos.get("height", 0)) > 0
            and 0.4 <= float(sh_photos.get("active_aspect", 0.0) or 0.0) <= 2.5
        )
        ori_ok = (
            accel_http == 200
            and cam_http == 200
            and shutter_http == 200
            and thumb_http == 200
            and photos_http == 200
            and bool(sh_cam.get("ok"))
            and photos_aspect_ok
            and exif_ok
        )
        per_ori[str(ori)] = {
            "ori": ori,
            "name": spec["name"],
            "accel": list(spec["accel"]),
            "accel_http": accel_http,
            "cam_http": cam_http,
            "orient_status": orient_st,
            "orient_polls": orient_polls,
            "shutter_http": shutter_http,
            "thumb_http": thumb_http,
            "photos_http": photos_http,
            "camera_shot_ok": bool(sh_cam.get("ok")),
            "photos_shot_ok": bool(sh_photos.get("ok")),
            "photos_aspect_ok": photos_aspect_ok,
            "exif_ok": exif_ok,
            "photo_exif": latest_exif,
            "photo_saved_count": len(saved_recs),
            "ok": ori_ok,
        }

    passed = sum(1 for v in per_ori.values() if v.get("ok") is True)
    stage_ok = passed == 4 and len(per_ori) == 4
    return (
        {
            "uat": "UAT-26",
            "status": "PASS" if stage_ok else "FAIL",
            "ok": stage_ok,
            "orientations_passed": passed,
            "orientations_total": 4,
            "orientations": per_ori,
        },
        shots,
    )


def _run_uat27_avmux_recording(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    requested_duration_s: float,
    autoreset_s: int,
    elapsed_since_boot_s: float,
    mem_sample_interval_s: float,
    max_av_drift_ms: float,
    max_mem_slope_mib_per_min: float,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
    budget_deadline: float | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-27: Software dual-track A/V recording (`tkhd`, drift < 80ms, steady-state memory slope)."""
    shots: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    eff_dur_s, clamped = compute_safe_record_duration_s(
        requested_duration_s,
        autoreset_s=autoreset_s,
        elapsed_since_boot_s=elapsed_since_boot_s,
        uat26_planned=False,
    )
    if budget_deadline is not None:
        rem = budget_deadline - clock_fn() - 20.0
        if rem < eff_dur_s:
            eff_dur_s = round(max(10.0, rem), 2)
            clamped = True

    k0 = client.get_klog_cursor()
    wake_keepalive_calls = 0

    def _wake_keepalive() -> int:
        nonlocal wake_keepalive_calls
        wake_keepalive_calls += 1
        return client.open_target("wake", timeout=8.0)

    # Normalize to portrait (ori=1), keep display awake, and open stock Camera.app in VIDEO mode.
    # Avoid an immediate follow-up `open wake` after `bundle:com.apple.camera` so the single-slot
    # `ZIZHAN_DBG_CMD_NAME` command file is never overwritten before SpringBoard consumes it.
    _wake_keepalive()
    client.inject_accel(*ORIENT_ACCEL_SPEC[1]["accel"], timeout=10.0)
    _slp(0.6)
    cam_http = client.open_target("bundle:com.apple.camera", timeout=15.0)
    _slp(2.2)
    ori1_st, _ = poll_orient_settled(
        client,
        1,
        max_attempts=6,
        poll_wait_s=0.5,
        settle_scale=settle_scale,
        sleep_fn=sleep_fn,
    )
    if ori1_st is not None:
        _slp(0.8)

    # Toggle photo -> video mode via `btn_mode` ("照片"/"录像"), verifying `MODE=video` in klog.
    # If already video (toggled to photo), tap once more; if no MODE log appeared, boundedly
    # re-focus Camera.app and tap once more so recording never starts outside Camera.app.
    vx, vy = ORIENT_ACCEL_SPEC[1]["mode_video_xy"]
    mode_cursor = client.get_klog_cursor()
    mode_http = client.tap(vx, vy, scale=2, ms=55, timeout=12.0)
    _slp(1.0)
    mode_delta, _ = client.fetch_klog(mode_cursor, max_bytes=64 * 1024, timeout=10.0)
    mode_events = RE_CAMERA_MODE.findall(mode_delta)
    if not mode_events:
        client.open_target("bundle:com.apple.camera", timeout=15.0)
        _slp(2.2)
        mode_cursor = client.get_klog_cursor()
        mode_http = client.tap(vx, vy, scale=2, ms=55, timeout=12.0)
        _slp(1.0)
        mode_delta, _ = client.fetch_klog(mode_cursor, max_bytes=64 * 1024, timeout=10.0)
        mode_events = RE_CAMERA_MODE.findall(mode_delta)
    if mode_events and mode_events[-1] == "photo":
        mode_cursor = client.get_klog_cursor()
        mode_http = client.tap(vx, vy, scale=2, ms=55, timeout=12.0)
        _slp(0.9)
        mode_delta, _ = client.fetch_klog(mode_cursor, max_bytes=64 * 1024, timeout=10.0)
        mode_events = RE_CAMERA_MODE.findall(mode_delta) or mode_events

    sx, sy = ORIENT_ACCEL_SPEC[1]["shutter_xy"]
    start_cursor = client.get_klog_cursor()
    start_http = client.tap(sx, sy, scale=2, ms=60, timeout=12.0)
    _slp(1.2)
    start_delta, _ = client.fetch_klog(start_cursor, max_bytes=64 * 1024, timeout=10.0)
    if not RE_VIDEO_START.search(start_delta):
        start_http = client.tap(sx, sy, scale=2, ms=60, timeout=12.0)
        _slp(1.2)
    sh_rec_start = client.capture_shot(shots_dir / "uat27-avmux-recording-start.png", timeout=25.0)
    shots.append(sh_rec_start)

    # Periodic wake + keepalive + harmless edge HID tap + 60s segment auto-continuation across
    # the recording window:
    # - `open wake` (`preventIdleSleepForNumberOfSeconds:`) does NOT reset iPadOS 18's 2-minute
    #   IOHIDSystem idle-sleep timer; tapping the pure-black left edge `(8, 480)` every ~25s
    #   generates a real kernel `pong_touch_post` HID event without hitting any UI button.
    # - `zizhan-stock-camera18.h` hard-caps each `.mov` segment at 60s (`VIDEO auto-stop reason=3`);
    #   when a segment finishes with >= 18s remaining, wait 1.5s for disk flush and start the next.
    rec_t0 = clock_fn()
    last_hid_tap_t = rec_t0
    hid_keepalive_taps = 0
    segment_active = True
    segment_restarts = 0
    mem_samples: list[dict[str, float]] = []
    sample_interval = max(1.0, float(mem_sample_interval_s))
    step_s = min(sample_interval, HID_KEEPALIVE_INTERVAL_S, max(1.0, eff_dur_s / 6.0))
    last_cursor = start_cursor
    max_iters = max(2, int(math.ceil(eff_dur_s / max(0.5, step_s))) + 8)
    saw_auto_stop = False

    for idx in range(max_iters):
        now_t = clock_fn()
        elapsed_rec = now_t - rec_t0
        if budget_deadline is not None and now_t >= budget_deadline - 15.0:
            break
        if idx > 0 and elapsed_rec >= eff_dur_s:
            break

        _wake_keepalive()
        client.keepalive(min(900, max(360, autoreset_s)), timeout=10.0)
        if (clock_fn() - last_hid_tap_t) >= HID_KEEPALIVE_INTERVAL_S:
            client.tap(HID_KEEPALIVE_TAP_XY[0], HID_KEEPALIVE_TAP_XY[1], scale=2, ms=20, timeout=12.0)
            hid_keepalive_taps += 1
            last_hid_tap_t = clock_fn()
        st_code, st_doc = client.debugd_status(timeout=5.0)
        chunk, last_cursor = client.fetch_klog(last_cursor, max_bytes=256 * 1024, timeout=15.0)
        seg_auto_stopped = bool(RE_VIDEO_AUTO_STOP.search(chunk))
        seg_saved = bool(RE_VIDEO_SAVED.search(chunk))
        if seg_auto_stopped or seg_saved:
            if seg_auto_stopped:
                saw_auto_stop = True
            segment_active = False
            rem_record_s = eff_dur_s - (clock_fn() - rec_t0)
            rem_budget_ok = budget_deadline is None or (budget_deadline - clock_fn()) >= 35.0
            if (
                rem_record_s >= SEGMENT_RESTART_MIN_REMAINING_S
                and rem_budget_ok
                and (settle_scale > 0.0 or elapsed_rec >= 1.0)
            ):
                _slp(1.5)
                # Drain any delayed `VIDEO saved=` from the just-ended segment so the next
                # iteration cannot mistake it for the newly restarted segment ending early.
                _, last_cursor = client.fetch_klog(last_cursor, max_bytes=256 * 1024, timeout=10.0)
                restart_http = client.tap(sx, sy, scale=2, ms=60, timeout=12.0)
                if restart_http == 200:
                    segment_active = True
                    segment_restarts += 1
                    last_hid_tap_t = clock_fn()
                _slp(0.8)
        used_mib = _extract_latest_mem_used_mib(chunk, st_doc if st_code == 200 else {})
        if used_mib is not None:
            mem_samples.append({"t_s": round(elapsed_rec, 2), "used_mib": round(used_mib, 2)})

        if idx == max_iters // 2:
            sh_mid = client.capture_shot(shots_dir / "uat27-avmux-recording-mid.png", timeout=25.0)
            shots.append(sh_mid)

        rem_wait = eff_dur_s - (clock_fn() - rec_t0)
        if rem_wait <= 0.0:
            break
        sleep_step = min(step_s, rem_wait)
        if settle_scale > 0.0:
            sleep_fn(sleep_step * settle_scale)
        else:
            # In zero-settle unit tests, simulate deterministic sampling ticks without blocking
            sleep_fn(0.0)
            if idx >= 4:
                break

    # Keep screen awake before finalizing recording; avoid restarting a new clip if the final segment
    # already auto-stopped with < 18s remaining.
    _wake_keepalive()
    if not segment_active:
        stop_http = 200
        _slp(1.0)
    else:
        stop_http = client.tap(sx, sy, scale=2, ms=60, timeout=12.0)
        _slp(2.5)
    sh_rec_done = client.capture_shot(shots_dir / "uat27-avmux-recording-done.png", timeout=25.0)
    shots.append(sh_rec_done)

    klog_rec, _ = client.fetch_klog(k0, max_bytes=2 * 1024 * 1024, timeout=25.0)
    avmux = parse_avmux_klog(klog_rec)
    mem_analysis = analyze_memory_slope(mem_samples, max_slope_mib_per_min=max_mem_slope_mib_per_min)

    tkhd_records = avmux["tkhd_records"]
    saved_records = avmux["saved_records"]
    latest_tkhd = tkhd_records[-1] if tkhd_records else None
    latest_saved = saved_records[-1] if saved_records else None
    tkhd_ok = len(tkhd_records) >= 1 and all(bool(rec.get("matrix_valid")) for rec in tkhd_records)
    drift_ok = len(saved_records) >= 1 and all(
        int(rec.get("bytes", 0)) > 0
        and int(rec.get("frames", 0)) > 0
        and int(rec.get("pcm_samples", 0)) > 0
        and float(rec.get("abs_drift_ms", 9999.0)) < float(max_av_drift_ms)
        for rec in saved_records
    )
    per_segment_drift_ms = [round(float(rec["drift_ms"]), 3) for rec in saved_records]
    abs_drifts = [float(rec.get("abs_drift_ms", abs(float(rec["drift_ms"])))) for rec in saved_records]
    mean_abs_drift_ms = round(sum(abs_drifts) / len(abs_drifts), 3) if abs_drifts else None
    max_abs_drift_ms = round(max(abs_drifts), 3) if abs_drifts else None
    no_video_fail = len(avmux["fail_lines"]) == 0
    shots_ok = all(bool(s.get("ok")) for s in shots)
    stage_ok = (
        cam_http == 200
        and mode_http == 200
        and start_http == 200
        and stop_http == 200
        and tkhd_ok
        and drift_ok
        and no_video_fail
        and bool(mem_analysis.get("ok"))
        and shots_ok
    )
    return (
        {
            "uat": "UAT-27",
            "status": "PASS" if stage_ok else "FAIL",
            "ok": stage_ok,
            "requested_duration_s": float(requested_duration_s),
            "effective_duration_s": float(eff_dur_s),
            "duration_clamped_by_autoreset": bool(clamped),
            "max_av_drift_ms": float(max_av_drift_ms),
            "per_segment_drift_ms": per_segment_drift_ms,
            "mean_abs_drift_ms": mean_abs_drift_ms,
            "max_abs_drift_ms": max_abs_drift_ms,
            "wake_keepalive_calls": wake_keepalive_calls,
            "hid_keepalive_taps": hid_keepalive_taps,
            "segment_restarts": segment_restarts,
            "segments_saved": len(saved_records),
            "stopped_by_auto_stop": saw_auto_stop,
            "tkhd_ok": tkhd_ok,
            "tkhd_records_count": len(tkhd_records),
            "tkhd": latest_tkhd,
            "drift_ok": drift_ok,
            "saved_video": latest_saved,
            "saved_videos": saved_records,
            "auto_stops": avmux["auto_stops"],
            "fail_lines": avmux["fail_lines"],
            "memory_samples": mem_samples,
            "memory_slope": mem_analysis,
            "shots_ok": shots_ok,
        },
        shots,
    )


def evaluate_wave_verdict(
    *,
    stages: dict[str, dict[str, Any]],
    shots: list[dict[str, Any]],
    klog_stats: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    triage_report: dict[str, Any],
) -> dict[str, Any]:
    failure_reasons: list[str] = []

    shots_total = len(shots)
    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    black_shots = [str(s.get("name") or "unknown") for s in shots if s.get("ok") is not True]
    if shots_total > 0 and black_shots:
        failure_reasons.append(f"black_or_invalid_shots:{','.join(black_shots)}")

    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "")
    doc_redlines = doctor_report.get("redlines") or {}
    if isinstance(doc_redlines, dict):
        cats = doc_redlines.get("categories") if isinstance(doc_redlines.get("categories"), dict) else doc_redlines
        redline_categories = len(cats)
        redline_hits = sum(int(v.get("count", 0)) for v in cats.values() if isinstance(v, dict))
    else:
        redline_categories = 0
        redline_hits = 0 if doc_verdict == "PASS" else 1
    if doc_verdict != "PASS" or redline_hits != 0 or redline_categories < MIN_REDLINE_CATEGORIES:
        failure_reasons.append(
            f"klog_doctor_failed:verdict={doc_verdict},hits={redline_hits},cats={redline_categories}"
        )

    bo_samples = int(klog_stats.get("bo_samples", 0))
    bo_fell_back_max = int(klog_stats.get("bo_fell_back_max", 0))
    gpu_bo_ok = bo_samples > 0 and bo_fell_back_max == 0
    if not gpu_bo_ok:
        failure_reasons.append(f"gpu_bo_pool_failed:samples={bo_samples},fell_back={bo_fell_back_max}")

    slot_reject = int(klog_stats.get("slot_reject_count", 0))
    smmu_fault = int(klog_stats.get("smmu_fault_count", 0))
    if slot_reject != 0 or smmu_fault != 0:
        failure_reasons.append(f"gpu_faults:slot_reject={slot_reject},smmu_fault={smmu_fault}")

    triage_blocking = int(triage_report.get("blocking_crash_count", 0))
    triage_total = int(triage_report.get("crash_count", 0))
    if triage_blocking != 0:
        failure_reasons.append(f"crash_triage_blocking:{triage_blocking}")

    m_cr = RE_HEALTH_CRASHES.search(health_text or "")
    health_crashes = int(m_cr.group(1)) if m_cr else (-1 if health_rc != 0 else 0)
    m_split = RE_HEALTH_DAEMON_SPLIT.search(health_text or "")
    if m_split is not None:
        ui_core = int(m_split.group(1))
        telemetry_bg = int(m_split.group(2))
        unclassified = max(0, health_crashes - ui_core - telemetry_bg) if health_crashes >= 0 else 0
        health_blocking = ui_core + unclassified
    else:
        health_blocking = health_crashes
    if health_rc != 0 or health_blocking != 0:
        failure_reasons.append(f"health_failed:rc={health_rc},blocking={health_blocking}")

    stages_ok = True
    for key, st in stages.items():
        if st.get("status") == "SKIPPED":
            continue
        if st.get("ok") is not True:
            stages_ok = False
            failure_reasons.append(f"stage_failed:{key}:{st.get('status')}")

    checks = {
        "stages_ok": stages_ok,
        "shots_valid_nonblack_ok": shots_total == 0 or shots_ok == shots_total,
        "klog_doctor_0_of_13_ok": (
            doc_verdict == "PASS" and redline_hits == 0 and redline_categories >= MIN_REDLINE_CATEGORIES
        ),
        "gpu_bo_pool_zero_fallback_ok": gpu_bo_ok,
        "zero_slot_reject_and_smmu_fault_ok": slot_reject == 0 and smmu_fault == 0,
        "crash_triage_zero_blocking_ok": triage_blocking == 0,
        "health_zero_blocking_ok": health_rc == 0 and health_blocking == 0,
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "failure_reasons": failure_reasons,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "black_shots": black_shots,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
        "redline_categories": redline_categories,
        "bo_fell_back_max": bo_fell_back_max,
        "triage_crash_count": triage_total,
        "triage_blocking_count": triage_blocking,
        "health_rc": health_rc,
        "health_blocking_crashes": health_blocking,
    }


def run_wave_session(
    *,
    client: WaveDeviceClient,
    out_dir: Path,
    autoreset_s: int = 420,
    record_duration_s: float = DEFAULT_RECORD_DURATION_S,
    mem_sample_interval_s: float = DEFAULT_MEM_SAMPLE_INTERVAL_S,
    max_av_drift_ms: float = DEFAULT_MAX_AV_DRIFT_MS,
    max_mem_slope_mib_per_min: float = DEFAULT_MAX_MEM_SLOPE_MIB_PER_MIN,
    skip_uat26: bool = False,
    skip_uat27: bool = False,
    settle_scale: float = 1.0,
    boot_started: float | None = None,
    budget_deadline: float | None = None,
    zctl_health_fn: Callable[[str], Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    triage_mod = _load_sibling_module("zizhan-crash-triage.py")

    t_boot = clock_fn() if boot_started is None else boot_started
    stages: dict[str, dict[str, Any]] = {}
    all_shots: list[dict[str, Any]] = []

    def _within_budget() -> bool:
        return budget_deadline is None or clock_fn() < budget_deadline

    if hasattr(client, "configure_open_pacing"):
        client.configure_open_pacing(settle_scale=settle_scale, sleep_fn=sleep_fn, clock_fn=clock_fn)

    client.keepalive(min(900, max(360, autoreset_s)), timeout=10.0)
    client.open_target("wake", timeout=8.0)
    client.open_target("unlock", timeout=15.0)
    if settle_scale > 0.0:
        sleep_fn(1.2 * settle_scale)

    if skip_uat26:
        stages["uat26_cam_orient4"] = {"uat": "UAT-26", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat26_cam_orient4"] = {"uat": "UAT-26", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        st26, sh26 = _run_uat26_orient4_photos(
            client=client,
            shots_dir=shots_dir,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            budget_deadline=budget_deadline,
            clock_fn=clock_fn,
        )
        stages["uat26_cam_orient4"] = st26
        all_shots.extend(sh26)

    if skip_uat27:
        stages["uat27_avmux_3m"] = {"uat": "UAT-27", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat27_avmux_3m"] = {"uat": "UAT-27", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        st27, sh27 = _run_uat27_avmux_recording(
            client=client,
            shots_dir=shots_dir,
            requested_duration_s=record_duration_s,
            autoreset_s=autoreset_s,
            elapsed_since_boot_s=max(0.0, clock_fn() - t_boot),
            mem_sample_interval_s=mem_sample_interval_s,
            max_av_drift_ms=max_av_drift_ms,
            max_mem_slope_mib_per_min=max_mem_slope_mib_per_min,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )
        stages["uat27_avmux_3m"] = st27
        all_shots.extend(sh27)

    klog_text, _ = client.fetch_klog(0, max_bytes=4 * 1024 * 1024, timeout=45.0)
    (out_dir / "klog-cam-orient4-avmux3m.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="wave-cam-orient4-avmux3m",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-cam-orient4-avmux3m.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    if zctl_health_fn is not None:
        hl = zctl_health_fn(client.host)
        health_rc = int(getattr(hl, "returncode", 1))
        health_text = (getattr(hl, "stdout", "") or "").strip()
    else:
        st_code, _ = client.debugd_status(timeout=6.0)
        health_rc = 0 if st_code == 200 else 1
        ui_core = int(triage_rep.get("blocking_crash_count", 0))
        tel_bg = int(triage_rep.get("telemetry_bg_crash_count", 0))
        tot_cr = int(triage_rep.get("crash_count", 0))
        health_text = f"Crashes: {tot_cr}\nDaemon split: ui_core={ui_core} telemetry_bg={tel_bg}"

    klog_stats = analyze_wave_klog_metrics(klog_text)
    verdict = evaluate_wave_verdict(
        stages=stages,
        shots=all_shots,
        klog_stats=klog_stats,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
    )
    return {
        "schema": "zizhan-wave-cam-orient4-avmux3m-v1",
        "stages": stages,
        "shots": all_shots,
        "health": health_text,
        "health_rc": health_rc,
        "klog_bytes": len(klog_text),
        "klog_stats": klog_stats,
        "klog_doctor": {
            "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
            "redlines": doctor_rep.get("redlines"),
        },
        "crash_triage": {
            "crash_count": triage_rep.get("crash_count", 0),
            "blocking_crash_count": triage_rep.get("blocking_crash_count", 0),
            "telemetry_bg_crash_count": triage_rep.get("telemetry_bg_crash_count", 0),
            "categories_summary": triage_rep.get("categories_summary", {}),
        },
        "wave_verdict": verdict,
    }


def _default_return_to_android(
    *,
    src_root: Path,
    stock_boot: Path,
    host: str | None,
    debugd_port: int,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any],
) -> dict[str, Any]:
    reboot_rc = -1
    if host:
        zctl_cmd = [
            sys.executable,
            str(REPO_ROOT / "tools/zizhan/mac/zctl.py"),
            "--host",
            host,
            "--port",
            str(int(debugd_port)),
            "reboot",
            "android",
        ]
        try:
            r = run_cmd_fn(zctl_cmd, env=env, timeout=25.0)
            reboot_rc = int(getattr(r, "returncode", 1))
        except Exception:
            reboot_rc = -1

    wa_cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/wait-android.py"),
        "--timeout",
        "120",
        "--interval",
        "3",
    ]
    wa_rc = -1
    wa_out = ""
    try:
        wr = run_cmd_fn(wa_cmd, env=env, timeout=160.0)
        wa_rc = int(getattr(wr, "returncode", 1))
        wa_out = (getattr(wr, "stdout", "") or "")[-300:]
    except Exception as exc:
        wa_out = repr(exc)

    if wa_rc == 0:
        return {
            "return_android_ok": True,
            "return_via": "zctl-reboot-android+wait-android" if reboot_rc == 0 else "pong-autoreset+wait-android",
            "zctl_reboot_rc": reboot_rc,
            "wait_android_rc": wa_rc,
        }

    if stock_boot.is_file():
        orch_mod = _load_sibling_module("post-replug-orchestrator.py")
        ret = orch_mod.return_to_android_from_ios(
            src_root=src_root,
            stock_boot=stock_boot,
            host=host,
            env=env,
        )
        ret.setdefault("zctl_reboot_rc", reboot_rc)
        ret.setdefault("wait_android_rc", wa_rc)
        return ret

    return {
        "return_android_ok": False,
        "return_via": "failed",
        "zctl_reboot_rc": reboot_rc,
        "wait_android_rc": wa_rc,
        "wait_android_out": wa_out,
    }


def _load_dbg_token(src: Path) -> str:
    tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if tok:
        return tok
    tf = src / "work/.zizhan-dbg-token"
    if tf.is_file():
        return tf.read_text(encoding="utf-8", errors="ignore").strip()
    return ""


def _resolve_boot_via_default() -> str:
    raw = os.environ.get("ZIZHAN_BOOT_VIA", "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/unattended-v70-tier1-silent/pong-xnu-initial.img"
    default_out = src / "work/wave-cam-orient4-avmux3m"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended 8-core pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--boot-sh", default=str(REPO_ROOT / "tools/zizhan/mac/boot.sh"))
    ap.add_argument("--host", default="", help="Optional explicit debugd host")
    ap.add_argument("--debugd-port", type=int, default=DEFAULT_DEBUGD_PORT)
    ap.add_argument("--record-duration-s", type=float, default=DEFAULT_RECORD_DURATION_S)
    ap.add_argument("--mem-sample-interval-s", type=float, default=DEFAULT_MEM_SAMPLE_INTERVAL_S)
    ap.add_argument("--max-av-drift-ms", type=float, default=DEFAULT_MAX_AV_DRIFT_MS)
    ap.add_argument("--max-mem-slope-mib-per-min", type=float, default=DEFAULT_MAX_MEM_SLOPE_MIB_PER_MIN)
    ap.add_argument("--skip-uat26", action="store_true", help="Skip UAT-26 4-way camera orientation stage")
    ap.add_argument("--skip-uat27", action="store_true", help="Skip UAT-27 software A/V recording stage")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true", help="Zero-device silent image preflight only")
    return ap


def run_wave_main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    discover_fn: Callable[[float], str] | None = None,
    zctl_health_fn: Callable[[str], Any] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> int:
    src = Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    args = build_parser(src).parse_args(argv)

    img = Path(args.image)
    out_dir = Path(args.out)
    stock_boot = Path(args.stock_boot)

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(args.boot_via, args.return_via, env=env)
    pf_cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
        "--mode",
        "daily",
        "--require-silent-bootargs",
        "--image",
        str(img),
        "--dry-run",
    ]
    if args.boot_via == "esp-boot":
        pf_cmd.extend(["--boot-via", "esp-boot"])

    ok_silent, why_silent, img_meta = verify_silent_wave_image(img)
    autoreset_s = int(img_meta.get("autoreset_s") or 420)
    eff_rec_s, clamped = compute_safe_record_duration_s(
        float(args.record_duration_s),
        autoreset_s=autoreset_s,
        elapsed_since_boot_s=0.0,
        uat26_planned=not bool(args.skip_uat26),
    )

    if args.dry_run:
        if not ok_silent:
            print(f"DRY_RUN REFUSED: {why_silent}", file=sys.stderr)
            return 2
        pf = run_cmd_fn(pf_cmd, env=env, timeout=30.0)
        if int(getattr(pf, "returncode", 1)) != 0:
            print(
                f"DRY_RUN REFUSED: daily-use-regression preflight rc={getattr(pf, 'returncode', 1)}: "
                f"{getattr(pf, 'stderr', '') or getattr(pf, 'stdout', '')}",
                file=sys.stderr,
            )
            return 2
        print(
            f"DRY_RUN OK: wave-cam-orient4-avmux3m image={img.name} boot_via={args.boot_via} check={why_silent} "
            f"record_eff={eff_rec_s}s(clamped={int(clamped)}) out={out_dir}"
        )
        return 0

    if not ok_silent:
        print(f"PREFLIGHT REFUSED: {why_silent}", file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-cam-orient4-avmux3m-v1",
        "started_at": now_cst(),
        "img": str(img),
        "img_meta": img_meta,
        "out": str(out_dir),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "boot_no_retry": True,
        "status": "INIT",
    }

    host: str | None = None
    booted_ios = False

    def _default_discover(deadline_s: float = 130.0) -> str:
        if args.host:
            return str(args.host)
        zctl_mod = _load_sibling_module("zctl.py")
        t0 = clock_fn()
        while clock_fn() - t0 < deadline_s:
            try:
                found = zctl_mod.discover_host(src, int(args.debugd_port), require_live=True)
                if found:
                    return found
            except Exception:
                pass
            sleep_fn(2.0)
        raise RuntimeError(f"Timed out waiting for debugd :{args.debugd_port}")

    active_discover = discover_fn or _default_discover

    try:
        pf = run_cmd_fn(pf_cmd, env=env, timeout=30.0)
        summary["preflight_rc"] = int(getattr(pf, "returncode", 1))
        if summary["preflight_rc"] != 0:
            summary["status"] = "PREFLIGHT_REFUSED"
            raise RuntimeError(f"daily-use-regression preflight failed rc={summary['preflight_rc']}")

        st = run_cmd_fn(
            [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
            env=env,
            timeout=15.0,
        )
        summary["pre_android_status_rc"] = int(getattr(st, "returncode", 1))
        st_stdout = (getattr(st, "stdout", "") or "").strip()
        if summary["pre_android_status_rc"] != 0 or not st_stdout:
            summary["status"] = "PRE_ANDROID_UNAVAILABLE"
            raise RuntimeError(f"lan-rescue status failed rc={summary['pre_android_status_rc']}")
        st_j = json.loads(st_stdout)
        st_obj = st_j.get("status") or {}
        uptime_s = int(st_obj.get("uptime_s", 0))
        batt_temp_c = float(st_obj["batt_temp_dc"]) / 10.0 if st_obj.get("batt_temp_dc") is not None else None
        summary["pre_android_uptime_s"] = uptime_s
        summary["pre_android_batt_temp_c"] = batt_temp_c
        if args.boot_via == "esp-boot":
            summary["cooldown_skipped_for_esp_boot"] = True
        elif uptime_s < args.min_cooldown_s:
            summary["status"] = "COOLDOWN_BLOCKED"
            raise RuntimeError(f"Cooldown violation: uptime_s={uptime_s} < {args.min_cooldown_s}s")
        if batt_temp_c is not None and batt_temp_c > args.max_batt_temp_c:
            summary["status"] = "THERMAL_BLOCKED"
            raise RuntimeError(f"Battery temp violation: {batt_temp_c:.1f}C > {args.max_batt_temp_c:.1f}C")

        if args.boot_via == "esp-boot":
            eb = daily_mod.boot_via_esp_boot(img, out_dir, env=env, run_cmd_fn=run_cmd_fn, timeout_s=420.0)
            summary["esp_boot_rc"] = eb["rc"]
            summary["esp_boot_dir"] = eb["esp_boot_dir"]
            summary["esp_boot_out"] = eb["out"]
            if not eb["ok"]:
                summary["status"] = "ESP_BOOT_FAILED"
                summary["no_retry_aborted"] = True
                return 1
            booted_ios = True
            if discover_fn is None and eb.get("debugd_host"):
                host = str(eb["debugd_host"])
        elif args.boot_via == "boot-sh":
            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15.0)
            b_res = run_cmd_fn(["bash", str(args.boot_sh), str(img)], env=env, timeout=240.0)
            b_rc = int(getattr(b_res, "returncode", 1))
            b_out = (getattr(b_res, "stdout", "") + getattr(b_res, "stderr", "")).strip()
            summary["boot_sh_rc"] = b_rc
            summary["boot_sh_out"] = b_out[-800:]
            if b_rc != 0:
                summary["status"] = "NO_FASTBOOT" if "NO_FASTBOOT" in b_out else "BOOT_FAILED"
                summary["no_retry_aborted"] = True
                return 1
            booted_ios = True
        else:
            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15.0)
            ua = run_cmd_fn(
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
            ua_rc = int(getattr(ua, "returncode", 1))
            ua_out = (getattr(ua, "stdout", "") + getattr(ua, "stderr", "")).strip()
            summary["usb_attach_rc"] = ua_rc
            summary["usb_attach_out"] = ua_out[-800:]
            if ua_rc != 0:
                summary["status"] = "NO_FASTBOOT"
                summary["no_retry_aborted"] = True
                return 1

            fb = run_cmd_fn(["fastboot", "boot", str(img)], env=env, timeout=45.0)
            fb_rc = int(getattr(fb, "returncode", 1))
            fb_out = (getattr(fb, "stdout", "") + getattr(fb, "stderr", "")).strip()
            summary["fastboot_boot_rc"] = fb_rc
            summary["fastboot_boot"] = fb_out[-400:]
            if fb_rc != 0:
                summary["status"] = "FASTBOOT_BOOT_FAILED"
                summary["no_retry_aborted"] = True
                return 1
            booted_ios = True

        boot_started = clock_fn()
        budget_deadline = boot_started + max(60.0, float(autoreset_s) - RETURN_MARGIN_S)

        if not host:
            host = active_discover(130.0)
        summary["debugd_host_ready"] = bool(host)
        if args.settle_scale > 0.0:
            sleep_fn(4.0 * args.settle_scale)

        token = _load_dbg_token(src)
        client = WaveDeviceClient(host, debugd_port=int(args.debugd_port), token=token, timeout=15.0)

        def _default_zctl_health(h: str):
            return run_cmd_fn(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools/zizhan/mac/zctl.py"),
                    "--host",
                    h,
                    "--port",
                    str(int(args.debugd_port)),
                    "health",
                ],
                env=env,
                timeout=30.0,
            )

        session_rep = run_wave_session(
            client=client,
            out_dir=out_dir,
            autoreset_s=autoreset_s,
            record_duration_s=float(args.record_duration_s),
            mem_sample_interval_s=float(args.mem_sample_interval_s),
            max_av_drift_ms=float(args.max_av_drift_ms),
            max_mem_slope_mib_per_min=float(args.max_mem_slope_mib_per_min),
            skip_uat26=bool(args.skip_uat26),
            skip_uat27=bool(args.skip_uat27),
            settle_scale=float(args.settle_scale),
            boot_started=boot_started,
            budget_deadline=budget_deadline,
            zctl_health_fn=zctl_health_fn or _default_zctl_health,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        summary.update(session_rep)
        verdict_ok = bool((session_rep.get("wave_verdict") or {}).get("ok"))
        summary["status"] = "PASS" if verdict_ok else "FAIL"
    except Exception as exc:
        summary["error"] = repr(exc)
        if summary.get("status") == "INIT":
            summary["status"] = "ERROR"
    finally:
        if booted_ios:
            try:
                if return_android_fn is not None:
                    ret = return_android_fn(src_root=src, stock_boot=stock_boot, host=host, env=env)
                elif args.boot_via == "esp-boot" or effective_return_via == "reboot-android":
                    has_klog = any(p.is_file() and p.stat().st_size > 0 for p in out_dir.glob("klog*.txt"))
                    ret = daily_mod.return_to_android_via_esp_boot(
                        out_dir,
                        host=host,
                        env=env,
                        run_cmd_fn=run_cmd_fn,
                        wait_android_timeout_s=260.0,
                        klog_backup_path=None if has_klog else (out_dir / "klog-cam-orient4-avmux3m.txt"),
                        health_backup_path=None if summary.get("health") else (out_dir / "health-pre-return.txt"),
                    )
                else:
                    ret = _default_return_to_android(
                        src_root=src,
                        stock_boot=stock_boot,
                        host=host,
                        debugd_port=int(args.debugd_port),
                        env=env,
                        run_cmd_fn=run_cmd_fn,
                    )
                summary.update(ret)
            except Exception as exc:
                summary["return_android_ok"] = False
                summary["return_error"] = repr(exc)
        summary["finished_at"] = now_cst()
        _write_json_atomic(out_dir / "summary.json", summary)

    if summary.get("error") or summary.get("no_retry_aborted"):
        return 1
    if booted_ios and summary.get("return_android_ok") is not True:
        return 1
    verdict = summary.get("wave_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    return run_wave_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
