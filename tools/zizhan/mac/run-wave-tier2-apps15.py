#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 74 100%-silent DU-176 (U-04 Tier 2 10,207 MiB + 15-App Resident Soak) wave runner.

Exercises in one bounded silent boot (`zizhan_mem_tier=2`, `pong_autoreset=420`,
`zizhan_pulse_dry=1 zizhan_haptics_dry=1`, default-off `zizhan_outer_native=0`,
`zizhan_cam_ife0=0`):
  1. Verifies the packaged boot image uses `memory_profile=zizhan-tier2` and
     `zizhan_mem_tier=2` with 100% silent unattended boot-args.
  2. Launches 15 resident apps sequentially (stock + third-party/infra matrix)
     with periodic non-black screenshot verification, followed by a 5-app
     foreground round-trip re-activation pass to stress 26-slot GPU residency.
  3. Audits klog for Tier 2 managed RAM (`>= 10,200 MiB`, expected `10,207 MiB`),
     0 GPU slot rejections, 0 BO pool fallbacks/scattered allocations, 0 SMMU/GPU
     faults, `zctl health` `rc=0` / zero blocking crashes (non-blocking `analyticsd`
     `telemetry_bg` crashes are tolerated when `ui_core=0`), `zizhan-klog-doctor.py`
     `0/12` redlines, and (default-on) zero Phase 98G backboardd compositor stall.
     `--require-maps-384` additionally hard-gates DU-176 (`Maps` slot 3 window >= 384 MiB).
     Reports `compositor_stall` / `gpu_window_slots` / `safari_sync_guard` telemetry in `summary.json`.
  4. Returns cleanly to stock Android via Phase 69 hardened
     `return_to_android_from_ios()` (pure-RAM `boot_b.stock.img`).

Enforces 41-minute cooldown (`uptime_s >= 2460`), battery temp <= 36.0 C,
and immediate hard-stop with zero blind retries on `NO_FASTBOOT`.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import importlib.util
import json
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
MIN_TIER2_MANAGED_MIB = 10200
# DU-176 (v64/v71): Maps must own GPU window slot 3 with >= 384 MiB (or >= 512 MiB under --require-maps-512).
MAPS_REQUIRED_SLOT = 3
MAPS_REQUIRED_WINDOW_MIB = 384
MAPS_REQUIRED_WINDOW_512_MIB = 512

DEFAULT_APPS_15: tuple[str, ...] = (
    "bundle:com.apple.mobilesafari",
    "bundle:com.apple.mobilenotes",
    "bundle:com.apple.DocumentsApp",
    "bundle:com.apple.mobileslideshow",
    "bundle:com.apple.Preferences",
    "bundle:com.apple.Maps",
    "bundle:com.apple.mobilecal",
    "bundle:com.apple.reminders",
    "bundle:com.apple.mobiletimer",
    "bundle:tv.danmaku.bilianime",
    "bundle:com.xingin.discover",
    "bundle:com.wuziqi.SenPlayer",
    "bundle:com.tencent.xin",
    "bundle:com.zizhan.compatsuite",
    "bundle:com.zizhan.installer",
)

ROUNDTRIP_REVISIT_APPS: tuple[str, ...] = (
    "bundle:com.apple.mobilesafari",
    "bundle:tv.danmaku.bilianime",
    "bundle:com.xingin.discover",
    "bundle:com.apple.Maps",
    "bundle:com.apple.mobileslideshow",
)

# Heavy third-party apps that need >2.5s on cold launch before their first non-black frame renders
# (Phase 77 Wave 2 01-apps15-10.png caught bili-universal black splash at 2.5s).
HEAVY_COLD_LAUNCH_APPS: frozenset[str] = frozenset(
    {
        "bundle:tv.danmaku.bilianime",
        "bundle:com.xingin.discover",
        "bundle:com.wuziqi.SenPlayer",
        "bundle:com.tencent.xin",
    }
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


def _load_sibling_module(script_name: str):
    path = Path(__file__).resolve().parent / script_name
    mod_name = "zizhan_tier2_apps15_" + script_name.replace("-", "_").replace(".py", "")
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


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


def _parse_jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """Parse width/height from JPEG SOF0/SOF1/SOF2 marker using stdlib only."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG file")
    pos = 2
    n = len(data)
    while pos + 4 <= n:
        while pos < n and data[pos] != 0xFF:
            pos += 1
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            break
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            raise ValueError("truncated JPEG segment")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if seg_len < 7:
                raise ValueError("short JPEG SOF")
            height, width = struct.unpack(">HH", data[pos + 3 : pos + 7])
            if width <= 0 or height <= 0:
                raise ValueError(f"invalid JPEG dimensions {width}x{height}")
            return width, height
        pos += seg_len
    raise ValueError("JPEG SOF marker not found")


def _sample_rgb_metrics(w: int, h: int, rgb: bytes, size_bytes: int, fmt: str) -> dict[str, Any]:
    total_px = w * h
    if total_px == 0:
        return {"ok": False, "error": "zero_pixels", "bytes": size_bytes}
    step = max(1, total_px // 4096)
    sampled = 0
    nonblack = 0
    luma_sum = 0.0
    for px in range(0, total_px, step):
        o = px * 3
        r, g, b = rgb[o], rgb[o + 1], rgb[o + 2]
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        luma_sum += luma
        if r > 6 or g > 6 or b > 6:
            nonblack += 1
        sampled += 1
    mean_luma = round(luma_sum / max(1, sampled), 3)
    nonblack_ratio = round(nonblack / max(1, sampled), 4)
    return {
        "ok": mean_luma >= 2.0 and nonblack_ratio >= 0.01,
        "format": fmt,
        "bytes": size_bytes,
        "width": w,
        "height": h,
        "mean_luma": mean_luma,
        "nonblack_ratio": nonblack_ratio,
    }


def analyze_png(path: Path) -> dict[str, Any]:
    """Validate screenshot (PNG or JPEG from `zctl shot`) readability and non-black content."""
    if not path.is_file() or path.stat().st_size == 0:
        return {"ok": False, "error": "missing_or_empty", "bytes": 0}
    size_bytes = path.stat().st_size
    try:
        head = path.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": f"read_error:{exc}", "bytes": size_bytes}

    if head[:8] == b"\x89PNG\r\n\x1a\n":
        try:
            w, h, rgb = decode_png_rgb(path)
        except Exception as exc:
            return {"ok": False, "error": f"decode_error:{exc}", "bytes": size_bytes}
        return _sample_rgb_metrics(w, h, rgb, size_bytes, "png")

    if head[:2] == b"\xff\xd8":
        try:
            w, h = _parse_jpeg_dimensions(head)
        except Exception as exc:
            return {"ok": False, "error": f"jpeg_header_error:{exc}", "bytes": size_bytes}
        sips_bin = "/usr/bin/sips"
        if Path(sips_bin).is_file():
            with tempfile.TemporaryDirectory(prefix="zizhan-jpg2png-") as td:
                tmp_png = Path(td) / "shot.png"
                try:
                    conv = subprocess.run(
                        [sips_bin, "-s", "format", "png", str(path), "--out", str(tmp_png)],
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )
                    if conv.returncode == 0 and tmp_png.is_file():
                        pw, ph, rgb = decode_png_rgb(tmp_png)
                        return _sample_rgb_metrics(pw, ph, rgb, size_bytes, "jpeg")
                except Exception:
                    pass
        # Fallback when sips is unavailable (e.g. Linux CI): require valid SOF + EOI + non-trivial payload
        has_eoi = head.endswith(b"\xff\xd9") or (b"\xff\xd9" in head[-64:])
        return {
            "ok": bool(has_eoi and w >= 64 and h >= 64 and size_bytes >= 1024),
            "format": "jpeg",
            "bytes": size_bytes,
            "width": w,
            "height": h,
        }

    return {"ok": False, "error": "decode_error:unsupported_image_header", "bytes": size_bytes}


analyze_image = analyze_png


def _decode_image_rgb(path: Path) -> tuple[int, int, bytes]:
    """Decode PNG (or JPEG via macOS sips when available) into (width, height, rgb_bytes)."""
    head = path.read_bytes()
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return decode_png_rgb(path)
    if head[:2] == b"\xff\xd8":
        sips_bin = "/usr/bin/sips"
        if Path(sips_bin).is_file():
            with tempfile.TemporaryDirectory(prefix="zizhan-alert-jpg-") as td:
                tmp_png = Path(td) / "shot.png"
                conv = subprocess.run(
                    [sips_bin, "-s", "format", "png", str(path), "--out", str(tmp_png)],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if conv.returncode == 0 and tmp_png.is_file():
                    return decode_png_rgb(tmp_png)
        raise ValueError("jpeg_sips_unavailable")
    raise ValueError("unsupported_image_header")


def detect_system_alert(path: Path) -> dict[str, Any]:
    """Detect a centered iOS SpringBoard two-button system alert in an inner-panel scale=2 capture.

    Mirrors `run-wave-delivery-gate.py`'s three independent structural checks so normal UI screens
    yield zero false positives (and therefore zero blind taps):
      1. Full-card horizontal separator above the button bar (`x in [0.384..0.616]`, `y in [0.45..0.60]`)
      2. Centered vertical button divider (`x ~= 0.50`) below the horizontal separator
      3. iOS system-blue accent button text in both left and right halves
    Supports both landscape (`wori=1`, 1080x958) and portrait (`wori=4`, 958x1080) inner-panel frames
    while rejecting narrow outer-panel frames.
    """
    path = Path(path)
    try:
        w, h, rgb = _decode_image_rgb(path)
    except Exception as exc:
        return {"detected": False, "error": f"decode_error:{exc}"}

    if w < 100 or h < 80:
        return {"detected": False, "width": w, "height": h, "reason": "too_small"}
    aspect = w / float(h)
    if aspect < 0.75 or aspect > 1.35:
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
            "tap_xy": None,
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

    tap_x = int(round(0.562 * w))
    tap_y = min(h - 1, best_sep_y + max(3, int(round(0.023 * h))))
    return {
        "detected": detected,
        "width": w,
        "height": h,
        "sep_y": best_sep_y,
        "sep_ratio": round(sep_ratio, 3),
        "vdiv_ratio": round(vdiv_ratio, 3),
        "blue_left": bl,
        "blue_right": br,
        "tap_xy": (tap_x, tap_y) if detected else None,
    }


def dismiss_system_alert_if_present(
    *,
    shot_path: Path,
    host: str,
    zctl_fn: Callable[..., Any],
    sleep_fn: Callable[[float], None] = time.sleep,
    reopen_target: str | None = None,
    dwell_s: float = 1.0,
    max_attempts: int = 2,
) -> dict[str, Any]:
    """Dismiss a centered two-button iOS system alert ONLY when `detect_system_alert` matches."""
    det = detect_system_alert(shot_path)
    if not det.get("detected"):
        return {
            "detected": False,
            "dismissed": False,
            "attempts": 0,
            "remaining_alert": False,
            "events": [],
        }

    events: list[dict[str, Any]] = []
    attempts = 0
    dismissed = False
    while det.get("detected") and attempts < max_attempts:
        attempts += 1
        tap_xy = det.get("tap_xy")
        if not tap_xy:
            break
        tx, ty = int(tap_xy[0]), int(tap_xy[1])
        zctl_fn(host, "tap", str(tx), str(ty), "--from-shot-scale", "2", timeout=15)
        if dwell_s > 0:
            sleep_fn(min(1.0, dwell_s))
        if reopen_target:
            zctl_fn(host, "open", reopen_target, timeout=25)
            if dwell_s > 0:
                sleep_fn(min(1.5, dwell_s))
        zctl_fn(host, "shot", "--scale", "2", "-o", str(shot_path), timeout=25)
        post_det = detect_system_alert(shot_path)
        cleared = not bool(post_det.get("detected"))
        if cleared:
            dismissed = True
        events.append(
            {
                "attempt": attempts,
                "pre_sep_y": det.get("sep_y"),
                "tap_xy": [tx, ty],
                "reopen_target": reopen_target,
                "post_detected": bool(post_det.get("detected")),
            }
        )
        det = post_det

    return {
        "detected": True,
        "dismissed": dismissed,
        "attempts": attempts,
        "remaining_alert": bool(det.get("detected")),
        "events": events,
    }


def verify_tier2_silent_image(image_path: Path) -> tuple[bool, str]:
    """Check Tier 2 memory profile, `zizhan_mem_tier=2`, and silent/default-off invariants."""
    out_dir = image_path.parent if image_path.is_file() else image_path
    toml_p = out_dir / "stage/EFI/UniXNU/unixnu.toml"
    chosen_p = out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt"
    build_json_p = out_dir / "build.json"

    if not image_path.is_file():
        return False, f"missing image: {image_path}"

    tokens: list[str] = []
    for fp in (toml_p, chosen_p):
        if fp.is_file():
            txt = fp.read_text(encoding="utf-8", errors="ignore").replace("\x00", " ")
            for tok in re.split(r'[\s"\']+', txt):
                if tok:
                    tokens.append(tok)
    if not tokens:
        return False, f"missing unixnu.toml and .chosen-bootargs.txt metadata for {out_dir.name}"

    tier_vals = [t.split("=", 1)[1] for t in tokens if t.startswith("zizhan_mem_tier=")]
    if not tier_vals or tier_vals[-1] != "2":
        return False, f"expected effective zizhan_mem_tier=2 in {out_dir.name}, got {tier_vals!r}"

    for req in ("zizhan_debugd=1", "zizhan_pulse_dry=1", "zizhan_haptics_dry=1"):
        if req not in tokens:
            return False, f"missing required silent/debug token {req} in {out_dir.name}"

    for tok in tokens:
        if tok.startswith("zizhan_audio_attended=") and tok != "zizhan_audio_attended=0":
            return False, f"forbidden attended audio token {tok} in {out_dir.name}"
        if tok.startswith("zizhan_outer_native=") and tok != "zizhan_outer_native=0":
            return False, f"forbidden experimental outer token {tok} in {out_dir.name}"
        if tok.startswith("zizhan_cam_ife0=") and tok != "zizhan_cam_ife0=0":
            return False, f"forbidden experimental ife0 token {tok} in {out_dir.name}"
        if tok == "pong_autoreset=0":
            return False, f"forbidden unbounded pong_autoreset=0 in unattended image {out_dir.name}"

    if build_json_p.is_file():
        try:
            bj = json.loads(build_json_p.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, f"unreadable build.json: {exc}"
        if bj.get("memory_profile") != "zizhan-tier2":
            return False, f"expected build.json memory_profile='zizhan-tier2', got {bj.get('memory_profile')!r}"

    return True, "ok"


RE_PONG_RAM = re.compile(r"Pong RAM:\s*(\d+)\s+owned banks,\s*(\d+)\s+MiB managed")
RE_GPU_BO_POOL = re.compile(
    r"PONG GPU BO:[^\n]*?pool\s+(\d+)\s*MiB,\s*in use\s+(\d+),?\s+peak\s+(\d+),\s*(?:pooled\s+\+\d+\s+)?fell back\s*\+(\d+)"
)
RE_GPU_BO_SCATTERED = re.compile(r"scattered\s*=?\s*\+?(\d+)")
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
# Legacy Metal2Vulkan string, native-metal `OutOfMemory(Device)` (buffer/texture/surface import refused) and the
# VectorKit null-buffer abort that follows it. Same matching rule as `zizhan-telemetry-snap.py` (`OutOfMemory(Device)` |
# `VectorKit received null buffer from Metal`) plus the legacy string; counted per line (a line carrying several
# matches, e.g. `buffer refused` + `texture refused`, still counts once).
RE_METAL_OOM = re.compile(
    r"Metal2Vulkan Out of memory|OutOfMemory\(Device\)|VectorKit received null buffer from Metal",
    re.IGNORECASE,
)
# Subset that is an actual OOM report (excludes the launchd `null buffer` abort reason, counted as a SIGABRT).
RE_METAL_OOM_REPORT = re.compile(r"Metal2Vulkan Out of memory|OutOfMemory\(Device\)", re.IGNORECASE)
# `Maps[372:4579] native-metal: ...` (decimal pid) written by Maps itself; never the launchd `Maps[05d7]...[372]` line.
RE_MAPS_PROC_TAG = re.compile(r"\bMaps\[\d+[:\]]")
RE_MAPS_ABORT = re.compile(
    r"(?:SIGABRT|VectorKit received null buffer from Metal|exited abnormally)", re.IGNORECASE
)
RE_MAPS_ANY = re.compile(r"\bMaps\[|com\.apple\.Maps\b")
_SAMPLE_MAX_CHARS = 240
RE_SAMPLE_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
RE_SAMPLE_HOME = re.compile(r"/(?:Users|home)/[^/\s]+")


def _sanitize_sample(line: str) -> str:
    """Truncate and scrub a klog sample so it is safe to put in a public-ish report."""
    out = RE_SAMPLE_HOME.sub("<home>", RE_SAMPLE_IPV4.sub("<ip>", line.strip()))
    return out[:_SAMPLE_MAX_CHARS]
RE_ZC_TAG = re.compile(r"PONG ZC:[^\n]*frames=(\d+)")
RE_GPU_CLIENTS = re.compile(r"(?:PONG ADRENO|ZizhanGpuWindows)[^\n]*slot\s*=?\s*(\d+)")
RE_GPU_CLIENT_WINDOW = re.compile(r"PONG ADRENO:\s*client\s+(\S+)\s+slot\s+(\d+)\s+window\s+(\d+)\s+MiB")
RE_HEALTH_CRASHES = re.compile(r"\bCrashes:\s*(\d+)")
# `zctl health` prints this line (always suffixed `(non-blocking)`, even when ui_core>0), so parse the numbers.
RE_HEALTH_DAEMON_SPLIT = re.compile(r"\bDaemon split:\s*ui_core=(\d+)\s+telemetry_bg=(\d+)")


def analyze_tier2_klog(klog_text: str, *, early_klog_text: str = "") -> dict[str, Any]:
    """Parse klog metrics required to qualify DU-176 (Tier 2 RAM + 26-slot GPU residency)."""
    combined_ram_text = (early_klog_text + "\n" + klog_text) if early_klog_text else klog_text
    ram_banks = 0
    managed_mib = 0
    for m in RE_PONG_RAM.finditer(combined_ram_text):
        ram_banks = int(m.group(1))
        managed_mib = int(m.group(2))

    bo_samples = 0
    bo_pool_mib = 0
    bo_peak_mib = 0
    bo_last_in_use_mib = 0
    bo_fell_back_max = 0
    bo_scattered_max = 0
    bo_scattered_total = 0
    for line in klog_text.splitlines():
        m = RE_GPU_BO_POOL.search(line)
        if m:
            bo_samples += 1
            bo_pool_mib = max(bo_pool_mib, int(m.group(1)))
            bo_last_in_use_mib = int(m.group(2))
            bo_peak_mib = max(bo_peak_mib, int(m.group(3)))
            bo_fell_back_max = max(bo_fell_back_max, int(m.group(4)))
            ms = RE_GPU_BO_SCATTERED.search(line)
            if ms:
                sc = int(ms.group(1))
                bo_scattered_max = max(bo_scattered_max, sc)
                bo_scattered_total += sc

    slot_reject_lines = [ln.strip() for ln in klog_text.splitlines() if RE_GPU_SLOT_REJECT.search(ln)]
    smmu_fault_lines = [
        ln.strip()
        for ln in klog_text.splitlines()
        if RE_SMMU_FAULT.search(ln) and not RE_SMMU_BENIGN_VPU_FSR.search(ln)
    ]
    klog_lines = klog_text.splitlines()
    metal_oom_lines = [ln for ln in klog_lines if RE_METAL_OOM.search(ln)]
    metal_oom_count = len(metal_oom_lines)
    maps_metal_oom_count = sum(
        1
        for ln in klog_lines
        if RE_MAPS_PROC_TAG.search(ln) and "launchd" not in ln and RE_METAL_OOM_REPORT.search(ln)
    )
    maps_sigabrt_count = sum(
        1 for ln in klog_lines if "launchd" in ln and RE_MAPS_ANY.search(ln) and RE_MAPS_ABORT.search(ln)
    )
    zc_frames_max = max((int(m.group(1)) for m in RE_ZC_TAG.finditer(klog_text)), default=0)
    gpu_slots_seen = sorted({int(m.group(1)) for m in RE_GPU_CLIENTS.finditer(klog_text)})
    heavy_client_windows: dict[str, dict[str, int]] = {}
    for m in RE_GPU_CLIENT_WINDOW.finditer(klog_text):
        cname, cslot, cmib = m.group(1), int(m.group(2)), int(m.group(3))
        if cname in ("Photos", "MobileSlideShow", "Maps", "bili-universal", "backboardd"):
            heavy_client_windows[cname] = {"slot": cslot, "window_mib": cmib}

    return {
        "ram_banks": ram_banks,
        "managed_mib": managed_mib,
        "tier2_ram_verified": managed_mib >= MIN_TIER2_MANAGED_MIB,
        "bo_samples": bo_samples,
        "bo_pool_mib": bo_pool_mib,
        "bo_peak_mib": bo_peak_mib,
        "bo_last_in_use_mib": bo_last_in_use_mib,
        "bo_fell_back_max": bo_fell_back_max,
        "bo_scattered_max": bo_scattered_max,
        "bo_scattered_total": bo_scattered_total,
        "slot_reject_count": len(slot_reject_lines),
        "slot_reject_samples": slot_reject_lines[:5],
        "smmu_fault_count": len(smmu_fault_lines),
        "smmu_fault_samples": smmu_fault_lines[:5],
        "metal_oom_count": metal_oom_count,
        "metal_oom_samples": [_sanitize_sample(ln) for ln in metal_oom_lines[:5]],
        "maps_metal_oom_count": maps_metal_oom_count,
        "maps_sigabrt_count": maps_sigabrt_count,
        "zc_frames_max": zc_frames_max,
        "gpu_slots_seen_count": len(gpu_slots_seen),
        "gpu_slots_max_index": max(gpu_slots_seen) if gpu_slots_seen else -1,
        "heavy_client_windows": heavy_client_windows,
    }


def _maps_status_from_mib(mib: int | None) -> str:
    if mib is None:
        return "ABSENT"
    if mib >= MAPS_REQUIRED_WINDOW_MIB:
        return "OK_384"
    if mib >= 256:
        return "LEGACY_256"
    return "UNDERSIZED"


def _observe_maps_window(klog_stats: dict[str, Any], gpu_window_slots: dict[str, Any] | None) -> dict[str, Any]:
    """DU-176 Maps window observation from `klog_stats.heavy_client_windows` and doctor `gpu_window_slots`.

    `slot3_384m_ok` requires at least one source and every available source to report slot 3 with >= 384 MiB
    (and `gpu_window_slots.maps_status in ("OK_384", "OK_512")` when present). `slot3_512m_ok` additionally
    requires every available source to report slot 3 with >= 512 MiB.
    """
    sources: list[tuple[int | None, int]] = []
    hw = (klog_stats.get("heavy_client_windows") or {}).get("Maps")
    if isinstance(hw, dict) and hw.get("window_mib") is not None:
        sources.append((hw.get("slot"), int(hw["window_mib"])))
    gws_status: str | None = None
    if isinstance(gpu_window_slots, dict):
        gm = (gpu_window_slots.get("clients") or {}).get("Maps")
        if isinstance(gm, dict) and gm.get("max_window_mib") is not None:
            sources.append((gm.get("slot"), int(gm["max_window_mib"])))
        gws_status = gpu_window_slots.get("maps_status")
    if sources:
        slot, mib = min(sources, key=lambda sm: sm[1])  # worst case across sources
    else:
        slot, mib = None, None
    status = _maps_status_from_mib(mib)
    if mib is None:
        actual = "ABSENT"
    else:
        actual = f"{status}@slot{slot}/{mib}MiB"
    ok_status = gws_status is None or gws_status in ("OK_384", "OK_512")
    ok = (
        bool(sources)
        and all(sl == MAPS_REQUIRED_SLOT and mi >= MAPS_REQUIRED_WINDOW_MIB for sl, mi in sources)
        and ok_status
    )
    ok_512 = (
        bool(sources)
        and all(sl == MAPS_REQUIRED_SLOT and mi >= MAPS_REQUIRED_WINDOW_512_MIB for sl, mi in sources)
        and ok_status
    )
    return {
        "status": status,
        "slot": slot,
        "window_mib": mib,
        "actual": actual,
        "slot3_384m_ok": ok,
        "slot3_512m_ok": ok_512,
    }


def evaluate_tier2_verdict(
    *,
    klog_stats: dict[str, Any],
    apps_launched: list[dict[str, Any]],
    revisit_results: list[dict[str, Any]],
    shots: list[dict[str, Any]],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    min_apps: int = 15,
    require_maps_384: bool = False,
    require_maps_512: bool = False,
    strict_compositor_stall: bool = True,
    gpu_window_slots: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute strict DU-176 verdict.

    - Crashes: `Daemon split: ui_core=0 telemetry_bg=N` (analyticsd background telemetry) is non-blocking; any
      `ui_core > 0`, any crash beyond the `ui_core + telemetry_bg` split (e.g. an app `Maps SIGABRT`), or
      `Crashes > 0` without a `Daemon split` line, blocks.
    - `strict_compositor_stall` (default on): a Phase 98G backboardd compositor stall in `doctor_report` blocks.
      Reports without a `compositor_stall` key (legacy data) are never penalised.
    - `require_maps_384` (default off): DU-176 hard gate, Maps must hold slot 3 with a >= 384 MiB window.
      The observed `maps_window_status` (OK_384 / LEGACY_256 / UNDERSIZED / ABSENT) is always reported.
    """
    failure_reasons: list[str] = []
    m_cr = RE_HEALTH_CRASHES.search(health_text or "")
    crashes = int(m_cr.group(1)) if m_cr else (-1 if health_rc != 0 else 0)
    m_split = RE_HEALTH_DAEMON_SPLIT.search(health_text or "")
    daemon_split: dict[str, int] | None = (
        {"ui_core": int(m_split.group(1)), "telemetry_bg": int(m_split.group(2))} if m_split else None
    )
    if daemon_split is not None:
        # `zctl health` counts every crash in `Crashes:` but only splits daemon crashes into ui_core / telemetry_bg.
        # Non-telemetry app crashes (e.g. `Maps SIGABRT`, Phase 80 `Crashes: 5` with `ui_core=0 telemetry_bg=3`)
        # land in neither bucket and must still block DU-176; only the analyticsd-style `telemetry_bg` share is exempt.
        unclassified = max(0, crashes - daemon_split["ui_core"] - daemon_split["telemetry_bg"]) if crashes >= 0 else 0
        blocking_crashes = daemon_split["ui_core"] + unclassified
        if daemon_split["ui_core"] > 0:
            failure_reasons.append(f"ui_core_crash:{daemon_split['ui_core']}")
        if unclassified > 0:
            failure_reasons.append(f"non_telemetry_crash:{unclassified}")
    else:
        blocking_crashes = crashes
        if crashes != 0:
            failure_reasons.append(f"crashes_without_daemon_split:{crashes}")
    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "")
    doc_redlines = doctor_report.get("redlines") or {}
    doc_smmu_count = 0
    if isinstance(doc_redlines, dict):
        cats = doc_redlines.get("categories") if isinstance(doc_redlines.get("categories"), dict) else doc_redlines
        redline_hits = sum(1 for v in cats.values() if isinstance(v, dict) and int(v.get("count", 0)) > 0)
        if isinstance(cats.get("smmu_fault"), dict):
            doc_smmu_count = int(cats["smmu_fault"].get("count", 0))
    else:
        redline_hits = 0 if doc_verdict == "PASS" else 1

    stall_raw = doctor_report.get("compositor_stall")
    compositor_stall: dict[str, Any] | None = dict(stall_raw) if isinstance(stall_raw, dict) else None
    stall_detected = bool(compositor_stall and compositor_stall.get("detected"))
    if stall_detected and strict_compositor_stall:
        failure_reasons.append(f"compositor_stall_detected:{compositor_stall.get('max_streak_frames')}")

    gws: dict[str, Any] | None = (
        gpu_window_slots if isinstance(gpu_window_slots, dict)
        else (doctor_report.get("gpu_window_slots") if isinstance(doctor_report.get("gpu_window_slots"), dict) else None)
    )
    maps_obs = _observe_maps_window(klog_stats, gws)
    live_probe = (gws or {}).get("live_window_probe") if isinstance(gws, dict) else None
    live_probe = live_probe if isinstance(live_probe, dict) else {}
    maps_live_diagnosis = str(live_probe.get("maps_diagnosis") or "UNOBSERVED")
    maps_live_peak_mib = ((live_probe.get("clients") or {}).get("Maps") or {}).get("live_peak_mib")
    maps_sigabrt = int(klog_stats.get("maps_sigabrt_count", 0) or 0)
    maps_oom = int(klog_stats.get("maps_metal_oom_count", 0) or 0)

    launched_ok = sum(1 for a in apps_launched if int(a.get("rc", 1)) == 0)
    revisit_ok = sum(1 for a in revisit_results if int(a.get("rc", 1)) == 0)
    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    shots_total = len(shots)

    checks = {
        "tier2_ram_10207_mib_ok": bool(klog_stats.get("tier2_ram_verified")),
        "apps_15_launched_ok": launched_ok >= min_apps,
        "roundtrip_revisit_ok": revisit_ok >= len(revisit_results) and len(revisit_results) > 0,
        "shots_valid_nonblack_ok": shots_total > 0 and shots_ok == shots_total,
        "zero_gpu_slot_reject_ok": int(klog_stats.get("slot_reject_count", 1)) == 0,
        "zero_bo_fallback_ok": (
            int(klog_stats.get("bo_samples", 0)) > 0
            and int(klog_stats.get("bo_fell_back_max", 1)) == 0
        ),
        "zero_smmu_fault_ok": int(klog_stats.get("smmu_fault_count", 1)) == 0 and doc_smmu_count == 0,
        "zero_redline_and_zero_crash_ok": (
            health_rc == 0
            and blocking_crashes == 0
            and doc_verdict == "PASS"
            and redline_hits == 0
        ),
        "zero_compositor_stall_ok": not (strict_compositor_stall and stall_detected),
    }
    if require_maps_384:
        window_ok = bool(maps_obs["slot3_384m_ok"])
        maps_ok = window_ok and maps_sigabrt == 0 and maps_oom == 0
        checks["maps_slot3_384m_ok"] = maps_ok
        if not window_ok:
            failure_reasons.append(f"maps_window_not_384m:{maps_obs['actual']}")
        if maps_sigabrt > 0 or maps_oom > 0:
            # A 384 MiB window that Maps then OOMs/aborts on is not a pass (Phase 100C: OK_384 then SIGABRT 3.9 s later).
            failure_reasons.append(f"maps_crashed_after_384m:sigabrt={maps_sigabrt},oom={maps_oom}")
    if require_maps_512:
        window_512_ok = bool(maps_obs["slot3_512m_ok"])
        maps_512_ok = window_512_ok and maps_sigabrt == 0 and maps_oom == 0
        checks["maps_slot3_512m_ok"] = maps_512_ok
        if not window_512_ok:
            failure_reasons.append(f"maps_window_not_512m:{maps_obs['actual']}")
        if maps_sigabrt > 0 or maps_oom > 0:
            failure_reasons.append(f"maps_crashed_after_512m:sigabrt={maps_sigabrt},oom={maps_oom}")
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "failure_reasons": failure_reasons,
        "blocking_crashes": blocking_crashes,
        "daemon_split": daemon_split,
        "compositor_stall_detected": stall_detected,
        "strict_compositor_stall": bool(strict_compositor_stall),
        "require_maps_384": bool(require_maps_384),
        "require_maps_512": bool(require_maps_512),
        "maps_window_status": maps_obs["status"],
        "maps_window_mib": maps_obs["window_mib"],
        "maps_slot": maps_obs["slot"],
        "maps_sigabrt_count": maps_sigabrt,
        "maps_metal_oom_count": maps_oom,
        "maps_live_diagnosis": maps_live_diagnosis,
        "maps_live_peak_mib": maps_live_peak_mib,
        "launched_ok": launched_ok,
        "revisit_ok": revisit_ok,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "crashes": crashes,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
    }


def _derive_wave_telemetry(
    klog_text: str,
    *,
    early_klog_text: str = "",
    doctor_report: dict[str, Any] | None = None,
    doctor_mod: Any = None,
) -> dict[str, Any]:
    """`compositor_stall` / `gpu_window_slots` / `safari_sync_guard` telemetry, isomorphic to Task #22/#23.

    Extractors are reused verbatim from `zizhan-telemetry-snap.py` (single definition). The stall comes from the
    doctor report (single klog, so cumulative `PONG ZC` counters are never double-sampled); window slots and the
    Safari guard also scan the early-boot klog because those lines can wrap out of the 2 MiB ring.
    A telemetry failure never aborts a wave: it is recorded as `{"status": "ERROR", "error": ...}`.
    """
    combined = (early_klog_text + "\n" + klog_text) if early_klog_text else klog_text
    out: dict[str, Any] = {}
    try:
        snap = _load_sibling_module("zizhan-telemetry-snap.py")
        stall_doc = (doctor_report or {}).get("compositor_stall")
        if isinstance(stall_doc, dict):
            out["compositor_stall"] = dict(stall_doc)
        else:
            out["compositor_stall"] = snap._derive_compositor_stall(klog_text, doctor_mod)
        out["gpu_window_slots"] = snap._derive_gpu_window_slots(combined, doctor_mod)
        out["safari_sync_guard"] = snap._derive_safari_sync_guard_summary(combined)
    except Exception as exc:  # noqa: BLE001 - telemetry must not abort a device wave
        err = {"status": "ERROR", "error": repr(exc)}
        out.setdefault("compositor_stall", err)
        out.setdefault("gpu_window_slots", err)
        out.setdefault("safari_sync_guard", err)
    return out


# Host Task #32: read-only foreground-bundle observation for screenshots. As of this writing `/api/status`
# (`zdbg_format_status_json`) exposes NO foreground/frontmost bundle field, so the observation degrades to
# `observed_bundle=None, foreground_match=None`; the probe list below makes the guard light up automatically if a
# future debugd adds one of these keys. We never tap/click anything to discover the foreground app.
FOREGROUND_BUNDLE_STATUS_KEYS = (
    "foreground_bundle",
    "foreground_bundle_id",
    "frontmost_bundle",
    "frontmost_bundle_id",
    "front_bundle",
    "fg_bundle",
)


def extract_expected_bundle(target: str | None) -> str | None:
    """Expected foreground bundle id for a launch/revisit target (`bundle:<id>`; http(s) -> Safari); else `None`."""
    t = (target or "").strip()
    if t.startswith("bundle:"):
        return t[len("bundle:"):].strip() or None
    if t.startswith("http://") or t.startswith("https://"):
        return "com.apple.mobilesafari"
    return None


def observe_foreground_bundle(status_doc: Any) -> tuple[str | None, str | None]:
    """`(bundle_id, status_key)` from a `zctl status` JSON doc, or `(None, None)` when no foreground field exists."""
    if not isinstance(status_doc, dict):
        return None, None
    for key in FOREGROUND_BUNDLE_STATUS_KEYS:
        val = status_doc.get(key)
        if isinstance(val, dict):
            val = val.get("bundle_id") or val.get("bundle")
        if isinstance(val, str) and val.strip():
            return val.strip(), key
    return None, None


def foreground_match(expected: str | None, observed: str | None) -> bool | None:
    """`True`/`False` only when both sides are known; `None` = cannot tell (never a silent PASS)."""
    if not expected or not observed:
        return None
    return expected == observed


def summarize_foreground_guard(shots: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-shot `expected_bundle` / `observed_bundle` / `foreground_match` into `summary.json` (observation only)."""
    expected = [s for s in shots if s.get("expected_bundle")]
    matched = [s["name"] for s in expected if s.get("foreground_match") is True]
    mismatched = [s["name"] for s in expected if s.get("foreground_match") is False]
    unknown = [s["name"] for s in expected if s.get("foreground_match") is None]
    interface = "status_field" if any(s.get("observed_bundle") for s in shots) else "unavailable"
    return {
        "interface": interface,
        "status_keys_probed": list(FOREGROUND_BUNDLE_STATUS_KEYS),
        "shots_with_expected_bundle": len(expected),
        "matched": len(matched),
        "mismatched": len(mismatched),
        "unknown": len(unknown),
        "mismatched_shots": mismatched,
        "note": (
            "observation only; does not affect tier2_verdict. interface=unavailable means `/api/status` has no "
            "foreground-bundle field, so a screenshot is NOT proof the expected app was in front "
            "(e.g. a com.xingin.discover location prompt must not be read as Maps evidence)."
        ) if interface == "unavailable" else "observation only; does not affect tier2_verdict.",
    }


def run_tier2_apps15_session(
    *,
    host: str,
    out_dir: Path,
    zctl_fn: Callable[..., Any],
    apps: tuple[str, ...] = DEFAULT_APPS_15,
    revisit_apps: tuple[str, ...] = ROUNDTRIP_REVISIT_APPS,
    dwell_s: float = 2.5,
    heavy_dwell_s: float = 5.5,
    revisit_dwell_s: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    require_maps_384: bool = False,
    require_maps_512: bool = False,
    strict_compositor_stall: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Run the 15-app resident launch + 5-app revisit pass on an already-booted iOS host."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots: list[dict[str, Any]] = []
    apps_launched: list[dict[str, Any]] = []
    revisit_results: list[dict[str, Any]] = []
    alert_dismissals: list[dict[str, Any]] = []
    capture_maps_shots = bool(require_maps_384 or require_maps_512)

    def _cap(
        name: str,
        *,
        retry_black_s: float = 2.5,
        target: str | None = None,
        status_doc: dict[str, Any] | None = None,
        clear_alert: bool = False,
    ) -> dict[str, Any]:
        dest = shots_dir / name
        r = zctl_fn(host, "shot", "--scale", "2", "-o", str(dest), timeout=25)
        info = analyze_png(dest) if getattr(r, "returncode", 1) == 0 else {"ok": False, "error": f"shot_rc={getattr(r, 'returncode', 1)}"}
        if not info.get("ok") and dwell_s > 0 and retry_black_s > 0:
            sleep_fn(retry_black_s)
            r2 = zctl_fn(host, "shot", "--scale", "2", "-o", str(dest), timeout=25)
            info2 = analyze_png(dest) if getattr(r2, "returncode", 1) == 0 else {"ok": False, "error": f"shot_rc={getattr(r2, 'returncode', 1)}"}
            info2["retried_after_black"] = True
            info = info2
        if clear_alert and info.get("ok") and dest.is_file():
            al = dismiss_system_alert_if_present(
                shot_path=dest,
                host=host,
                zctl_fn=zctl_fn,
                sleep_fn=sleep_fn,
                reopen_target=target,
                dwell_s=revisit_dwell_s if revisit_dwell_s > 0 else dwell_s,
            )
            if al.get("detected"):
                alert_dismissals.append({"shot": name, "target": target, **al})
                info = analyze_png(dest)
                info["alert_dismissed"] = bool(al.get("dismissed"))
                info["alert_attempts"] = int(al.get("attempts", 0))
        info["name"] = name
        # Host Task #32: read-only foreground bundle bookkeeping (never changes `ok`, so `shots_valid_nonblack_ok` is intact).
        expected_bundle = extract_expected_bundle(target)
        observed_bundle, observed_key = observe_foreground_bundle(status_doc)
        info["expected_bundle"] = expected_bundle
        info["observed_bundle"] = observed_bundle
        info["observed_bundle_source"] = observed_key
        info["foreground_match"] = foreground_match(expected_bundle, observed_bundle)
        shots.append(info)
        return info

    def _status_snap() -> dict[str, Any]:
        st = zctl_fn(host, "status", timeout=15)
        raw = (getattr(st, "stdout", "") or "").strip()
        try:
            doc = json.loads(raw)
            if isinstance(doc, dict):
                return doc
        except Exception:
            pass
        return {}

    zctl_fn(host, "keepalive", "600", timeout=15)
    # Capture early boot klog before 15-app traffic wraps the 2 MiB ring past `Pong RAM: 11 owned banks, 10207 MiB`
    early_klog_p = zctl_fn(host, "log", "--since", "0", timeout=30)
    early_klog_text = getattr(early_klog_p, "stdout", "") or ""
    if early_klog_text:
        (out_dir / "klog-boot-early.txt").write_text(early_klog_text, encoding="utf-8", errors="replace")
    zctl_fn(host, "open", "unlock", timeout=15)
    if dwell_s > 0:
        sleep_fn(min(1.5, dwell_s))
    zctl_fn(host, "swipe", "1080", "1850", "1080", "400", "--ms", "220", timeout=15)
    if dwell_s > 0:
        sleep_fn(min(1.5, dwell_s))

    _cap("00-tier2-boot-home.png")

    # Pass 1: Launch all 15 resident apps sequentially
    for idx, target in enumerate(apps, 1):
        r = zctl_fn(host, "open", target, timeout=25)
        wait_s = max(dwell_s, heavy_dwell_s) if (dwell_s > 0 and target in HEAVY_COLD_LAUNCH_APPS) else dwell_s
        if wait_s > 0:
            sleep_fn(wait_s)
        snap = _status_snap()
        apps_launched.append({
            "index": idx,
            "target": target,
            "dwell_s": wait_s,
            "rc": int(getattr(r, "returncode", 1)),
            "batt_mv": snap.get("batt_mv"),
            "cpu_thermal_lvl": snap.get("cpu_thermal_lvl"),
            "uptime_ms": snap.get("uptime_ms"),
        })
        if idx in (5, 10, 15) or idx == len(apps):
            _cap(f"01-apps15-{idx:02d}.png", target=target, status_doc=snap, clear_alert=(target == "bundle:com.apple.Maps"))
        elif capture_maps_shots and target == "bundle:com.apple.Maps":
            _cap(f"01-apps15-{idx:02d}-maps.png", target=target, status_doc=snap, clear_alert=True)

    # Pass 2: Round-trip foreground re-activation across heavy apps
    for idx, target in enumerate(revisit_apps, 1):
        r = zctl_fn(host, "open", target, timeout=25)
        if revisit_dwell_s > 0:
            sleep_fn(revisit_dwell_s)
        snap = _status_snap()
        revisit_results.append({
            "index": idx,
            "target": target,
            "rc": int(getattr(r, "returncode", 1)),
            "batt_mv": snap.get("batt_mv"),
            "cpu_thermal_lvl": snap.get("cpu_thermal_lvl"),
        })
        if idx in (1, len(revisit_apps)):
            _cap(f"02-revisit-{idx:02d}.png", target=target, status_doc=snap, clear_alert=True)
        elif capture_maps_shots and target == "bundle:com.apple.Maps":
            _cap(f"02-revisit-{idx:02d}-maps.png", target=target, status_doc=snap, clear_alert=True)

    zctl_fn(host, "key", "home", timeout=15)
    if dwell_s > 0:
        sleep_fn(min(2.0, dwell_s))
    _cap("03-tier2-final-home.png")

    hl = zctl_fn(host, "health", timeout=25)
    health_text = (getattr(hl, "stdout", "") or "").strip()
    health_rc = int(getattr(hl, "returncode", 1))

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=45)
    klog_text = getattr(klog_p, "stdout", "") or ""
    (out_dir / "klog-tier2-apps15.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="phase74-v59-tier2-apps15",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    klog_stats = analyze_tier2_klog(klog_text, early_klog_text=early_klog_text)
    telemetry = _derive_wave_telemetry(
        klog_text,
        early_klog_text=early_klog_text,
        doctor_report=doctor_rep,
        doctor_mod=doctor_mod,
    )
    verdict = evaluate_tier2_verdict(
        klog_stats=klog_stats,
        apps_launched=apps_launched,
        revisit_results=revisit_results,
        shots=shots,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        min_apps=min(15, len(apps)),
        require_maps_384=require_maps_384,
        require_maps_512=require_maps_512,
        strict_compositor_stall=strict_compositor_stall,
        gpu_window_slots=telemetry["gpu_window_slots"],
    )
    rep: dict[str, Any] = {
        "schema": "zizhan-wave-tier2-apps15-v1",
        "apps_launched": apps_launched,
        "revisit_results": revisit_results,
        "shots": shots,
        "alert_dismissals": alert_dismissals,
        "foreground_bundle_guard": summarize_foreground_guard(shots),
        "health": health_text,
        "health_rc": health_rc,
        "klog_bytes": len(klog_text),
        "klog_doctor": {
            "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
            "redlines": doctor_rep.get("redlines"),
        },
        "tier2_klog": klog_stats,
        "tier2_verdict": verdict,
        "require_maps_384": bool(require_maps_384),
        "require_maps_512": bool(require_maps_512),
        "strict_compositor_stall": bool(strict_compositor_stall),
        "maps_window_status": verdict["maps_window_status"],
        "maps_live_diagnosis": verdict["maps_live_diagnosis"],
        "maps_live_peak_mib": verdict["maps_live_peak_mib"],
        "compositor_stall": telemetry["compositor_stall"],
        "gpu_window_slots": telemetry["gpu_window_slots"],
        "safari_sync_guard": telemetry["safari_sync_guard"],
    }
    return host, rep


def _resolve_boot_via_default() -> str:
    raw = os.environ.get("ZIZHAN_BOOT_VIA", "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase74-v59-tier2-silent/pong-xnu-initial.img"
    default_out = src / "work/ipa-compat-1210/wave-phase74-v59-tier2-apps15"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img))
    ap.add_argument("--out", default=str(default_out))
    ap.add_argument("--stock-boot", default=str(default_stock))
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
    ap.add_argument("--dwell-s", type=float, default=2.5)
    ap.add_argument("--heavy-dwell-s", type=float, default=5.5)
    ap.add_argument("--revisit-dwell-s", type=float, default=2.0)
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--strict-compositor-stall",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="BLOCK when a Phase 98G backboardd compositor stall is detected (default: on; --no-strict-compositor-stall observes only)",
    )
    ap.add_argument(
        "--require-maps-384",
        action="store_true",
        default=False,
        help="DU-176 (v64) hard gate: require Maps GPU window slot 3 with >= 384 MiB (default: observe maps_window_status only)",
    )
    ap.add_argument(
        "--require-maps-512",
        action="store_true",
        default=False,
        help="DU-176 (v71) hard gate: require Maps GPU window slot 3 with >= 512 MiB and zero Maps Metal OOM / SIGABRT",
    )
    return ap


def main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] | None = None,
    discover_fn: Callable[[float], str] | None = None,
    zctl_fn: Callable[..., Any] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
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
    os.environ["PATH"] = env["PATH"]

    active_run_cmd = run_cmd_fn or _default_run_cmd
    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(args.boot_via, args.return_via, env=env)
    daily_boot_via = "esp-boot" if args.boot_via == "esp-boot" else "boot-sh"

    ok_t2, why_t2 = verify_tier2_silent_image(img)
    if args.dry_run:
        if not ok_t2:
            raise SystemExit(f"tier2 image gate failed: {why_t2}")
        pf = active_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "daily",
                "--require-silent-bootargs",
                "--boot-via",
                daily_boot_via,
                "--return-via",
                effective_return_via,
                "--image",
                str(img),
                "--dry-run",
            ],
            env=env,
            timeout=30,
        )
        if int(getattr(pf, "returncode", 1)) != 0:
            raise SystemExit(
                f"preflight failed rc={getattr(pf, 'returncode', 1)}: "
                f"{getattr(pf, 'stdout', '')}\n{getattr(pf, 'stderr', '')}"
            )
        print(
            f"DRY_RUN OK: phase74-tier2-apps15 (DU-176 zizhan_mem_tier=2 + 15 apps, dwell={args.dwell_s:.1f}s) "
            f"boot_via={args.boot_via} return_via={effective_return_via} "
            f"image={img.name} out={out_dir} require_maps_384={bool(args.require_maps_384)} "
            f"require_maps_512={bool(args.require_maps_512)} "
            f"strict_compositor_stall={bool(args.strict_compositor_stall)}"
        )
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "started_at": now_cst(),
        "img": str(img),
        "out": str(out_dir),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "require_maps_384": bool(args.require_maps_384),
        "require_maps_512": bool(args.require_maps_512),
        "strict_compositor_stall": bool(args.strict_compositor_stall),
    }
    host: str | None = None
    booted_ios = False

    def _default_zctl(h: str, *zargs: str, timeout: float = 30.0):
        cmd = [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/zctl.py")]
        if h:
            cmd += ["--host", h]
        cmd += list(zargs)
        return active_run_cmd(cmd, env=env, timeout=timeout)

    active_zctl = zctl_fn or _default_zctl

    def _default_discover(deadline_s: float = 130.0) -> str:
        zctl_mod = _load_sibling_module("zctl.py")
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

    try:
        if not ok_t2:
            raise RuntimeError(f"tier2 image gate failed: {why_t2}")
        if effective_return_via == "fastboot" and not stock_boot.is_file():
            raise RuntimeError(f"missing stock boot: {stock_boot}")

        pf = active_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "daily",
                "--require-silent-bootargs",
                "--boot-via",
                daily_boot_via,
                "--return-via",
                effective_return_via,
                "--image",
                str(img),
                "--dry-run",
            ],
            env=env,
            timeout=30,
        )
        summary["preflight_rc"] = int(getattr(pf, "returncode", 1))
        if summary["preflight_rc"] != 0:
            raise RuntimeError(
                f"preflight FAILED rc={summary['preflight_rc']}: "
                f"{(getattr(pf, 'stdout', '') + getattr(pf, 'stderr', ''))[-400:]}"
            )

        # Cooldown & thermal gate via read-only LAN :8090 BEFORE touching ADB/USB
        st = active_run_cmd(
            [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
            env=env,
            timeout=15,
        )
        st_stdout = (getattr(st, "stdout", "") or "").strip()
        summary["pre_android_status"] = st_stdout
        if int(getattr(st, "returncode", 1)) != 0 or not st_stdout:
            raise RuntimeError(
                f"lan-rescue status failed rc={getattr(st, 'returncode', 1)}: {(getattr(st, 'stderr', '') or '').strip()}"
            )
        st_j = json.loads(st_stdout)
        st_obj = st_j.get("status") or {}
        uptime_s = int(st_obj.get("uptime_s", 0))
        batt_temp_c = float(st_obj.get("batt_temp_dc", 0)) / 10.0 if st_obj.get("batt_temp_dc") is not None else None
        summary["pre_android_uptime_s"] = uptime_s
        summary["pre_android_batt_temp_c"] = batt_temp_c
        if args.boot_via == "esp-boot":
            summary["cooldown_skipped_for_esp_boot"] = True
        elif uptime_s < args.min_cooldown_s:
            raise RuntimeError(f"Cooldown violation: uptime_s={uptime_s} < {args.min_cooldown_s}s")
        if batt_temp_c is not None and batt_temp_c > args.max_batt_temp_c:
            raise RuntimeError(f"Battery temp violation: {batt_temp_c:.1f}C > {args.max_batt_temp_c:.1f}C")

        if args.boot_via == "esp-boot":
            eb = daily_mod.boot_via_esp_boot(
                img,
                out_dir,
                env=env,
                run_cmd_fn=active_run_cmd,
                timeout_s=420.0,
            )
            summary["esp_boot_rc"] = eb["rc"]
            summary["esp_boot_dir"] = eb["esp_boot_dir"]
            summary["esp_boot_out"] = eb["out"]
            if not eb["ok"]:
                raise RuntimeError(f"esp-boot.py boot failed rc={eb['rc']}: {eb['out'][-300:]}")
            booted_ios = True
            if eb.get("debugd_host"):
                host = str(eb["debugd_host"])
        elif args.boot_via == "boot-sh":
            active_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15)
            b_res = active_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/boot.sh"), str(img)], env=env, timeout=240)
            b_rc = int(getattr(b_res, "returncode", 1))
            b_out = ((getattr(b_res, "stdout", "") or "") + (getattr(b_res, "stderr", "") or "")).strip()
            summary["boot_sh_rc"] = b_rc
            summary["boot_sh_out"] = b_out[-800:]
            if b_rc != 0:
                return 1
            booted_ios = True
        else:
            active_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15)

            ua = active_run_cmd(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools/zizhan/mac/usb-attach.py"),
                    "--enter",
                    "--pre-reset-dwc3",
                    "--require-usb-adb",
                ],
                env=env,
                timeout=240,
            )
            summary["usb_attach_rc"] = int(getattr(ua, "returncode", 1))
            summary["usb_attach_out"] = ((getattr(ua, "stdout", "") or "") + (getattr(ua, "stderr", "") or "")).strip()
            print("[usb-attach]", summary["usb_attach_rc"], summary["usb_attach_out"], flush=True)
            if summary["usb_attach_rc"] != 0:
                # Hard-stop with zero blind retries on NO_FASTBOOT
                return 1

            fb = active_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45)
            summary["fastboot_boot"] = ((getattr(fb, "stdout", "") or "") + (getattr(fb, "stderr", "") or "")).strip()
            if int(getattr(fb, "returncode", 1)) != 0:
                raise RuntimeError(
                    f"fastboot boot failed rc={getattr(fb, 'returncode', 1)}: {summary['fastboot_boot']}"
                )
            booted_ios = True
            print("[fastboot boot]", summary["fastboot_boot"], flush=True)

        if not host:
            host = active_discover(130.0)
        summary["debugd_host"] = host
        print("[debugd]", host, flush=True)
        if args.dwell_s > 0:
            sleep_fn(4.0)

        host, session_rep = run_tier2_apps15_session(
            host=host,
            out_dir=out_dir,
            zctl_fn=active_zctl,
            dwell_s=args.dwell_s,
            heavy_dwell_s=args.heavy_dwell_s,
            revisit_dwell_s=args.revisit_dwell_s,
            sleep_fn=sleep_fn,
            require_maps_384=args.require_maps_384,
            require_maps_512=args.require_maps_512,
            strict_compositor_stall=args.strict_compositor_stall,
        )
        summary.update(session_rep)
        print("[tier2_verdict]", json.dumps(summary.get("tier2_verdict"), ensure_ascii=False), flush=True)
    except Exception as exc:
        summary["error"] = repr(exc)
        print("[error]", summary["error"], flush=True)
    finally:
        if booted_ios:
            klog_file = out_dir / "klog-tier2-apps15.txt"
            if not klog_file.is_file() or klog_file.stat().st_size == 0:
                summary["pre_return_klog"] = daily_mod.save_debugd_klog_snapshot(
                    host,
                    klog_file,
                    env=env,
                    run_cmd_fn=active_run_cmd,
                )
            try:
                if return_android_fn is not None:
                    ret = return_android_fn(src_root=src, stock_boot=stock_boot, host=host, env=env)
                elif effective_return_via == "reboot-android":
                    print("[return] Returning to stock Android via esp-boot return-android (zero-ABL)...", flush=True)
                    ret = daily_mod.return_to_android_via_esp_boot(
                        out_dir,
                        host=host,
                        env=env,
                        run_cmd_fn=active_run_cmd,
                        klog_backup_path=klog_file,
                    )
                else:
                    print("[return] Returning to fastboot -> stock Android (pure-RAM boot_b.stock.img)...", flush=True)
                    orch_mod = _load_sibling_module("post-replug-orchestrator.py")
                    ret = orch_mod.return_to_android_from_ios(
                        src_root=src,
                        stock_boot=stock_boot,
                        host=host,
                        env=env,
                    )
                summary.update(ret)
                print(
                    f"[WAIT_ANDROID] ok={ret.get('return_android_ok')} "
                    f"via={ret.get('return_via')} dt={ret.get('return_android_s')}s",
                    flush=True,
                )
            except Exception as exc:
                summary["return_android_ok"] = False
                summary["return_error"] = repr(exc)
                print("[warn] return recovery error:", exc, flush=True)
        summary["finished_at"] = now_cst()
        _write_json_atomic(out_dir / "summary.json", summary)
        print(f"[done] summary saved to {out_dir / 'summary.json'}", flush=True)

    if summary.get("error"):
        return 1
    if booted_ios and summary.get("return_android_ok") is not True:
        return 1
    verdict = summary.get("tier2_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
