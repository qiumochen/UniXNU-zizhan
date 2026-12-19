#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 73 100%-silent combined DU-173 & DU-234 single-wave verification runner.

Exercises in one unattended boot (`pong_autoreset=420`, `zizhan_pulse_dry=1 zizhan_haptics_dry=1`,
default-off `zizhan_outer_native=0`, `zizhan_cam_ife0=0`):
  1. DU-173 (Part A): Stock `Camera.app` 10x mixed photo + video burst across Rear 1x,
     Front IMX596, and Ultra-Wide 0.6x (8 photos incl. rapid 100ms debounce pair exercising
     `ZscamPhotoGate` + 2 dual-track MJPEG/48kHz LPCM videos), verifying bottom-left
     thumbnail update and 0 crashes.
  2. DU-234: Dual-track rear 1x (`lens=1`) and front IMX596 (`lens=2`) `.mov` recordings
     verified in klog (`VIDEO saved`, `pcm_samples`, `drift_ms`, `PHOTO_EXIF` orientation/
     `lid`/`win_ori`, expected QuickTime `tkhd` rotation matrix) and visually in `Photos.app`.
  3. DU-173 (Part B): Native `Photos.app` library ingestion, multi-select delete ->
     `最近删除` (Recently Deleted) -> recover round-trip with per-step screenshots,
     pixel-diff validation, and optional macOS Vision OCR target localization.
  4. `zctl health`, `zizhan-klog-doctor.py` 0/12 redline check, and Phase 69 hardened
     `return_to_android_from_ios()` clean return to stock Android.

Enforces 100% silence (`--require-silent-bootargs`), 41-minute cooldown (`uptime_s >= 2460`),
battery temperature ceiling (`<= 36.0 C`), and zero blind retries on `NO_FASTBOOT`.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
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

# Camera.app UI coordinates in `--scale 2` (1080x958) inner screenshot space
# Derived from userland/zizhan-stock-camera18.h (w=1080, h=958, dock_h=152, dock_y=806, cx=540)
CAM_BTN_06 = (460, 836)
CAM_BTN_1X = (540, 836)
CAM_BTN_FRONT = (620, 836)
CAM_BTN_SHUTTER = (540, 904)
CAM_BTN_MODE = (639, 884)
CAM_BTN_AF = (639, 922)
CAM_THUMB = (441, 904)
CAM_THUMB_ROI_NORM = (414 / 1080.0, 877 / 958.0, 468 / 1080.0, 931 / 958.0)

# Photos.app fallback coordinates in `--scale 2` (1080x958) space
PHOTOS_BTN_SELECT_FALLBACK = (995, 40)
PHOTOS_BTN_SIDEBAR_FALLBACK = (38, 40)
PHOTOS_BTN_TRASH_FALLBACK = (1030, 912)
PHOTOS_BOTTOM_BAR_ROI_NORM = (0.50, 0.87, 0.995, 0.99)
PHOTOS_TOP_BAR_ROI_NORM = (0.50, 0.02, 0.995, 0.09)

VISION_OCR_SWIFT = r'''
import Foundation
import Vision
import AppKit

let args = CommandLine.arguments
guard args.count >= 2 else { exit(1) }
let url = URL(fileURLWithPath: args[1])
guard let img = NSImage(contentsOf: url),
      let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    fputs("load failed\n", stderr)
    exit(2)
}
let w = Double(cg.width)
let h = Double(cg.height)
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.recognitionLanguages = ["zh-Hans", "en-US"]
req.usesLanguageCorrection = false
let handler = VNImageRequestHandler(cgImage: cg, options: [:])
try handler.perform([req])
var items: [[String: Any]] = []
for obs in req.results ?? [] {
    guard let top = obs.topCandidates(1).first else { continue }
    let bb = obs.boundingBox
    let x0 = bb.origin.x * w
    let y0 = (1.0 - bb.origin.y - bb.size.height) * h
    let x1 = (bb.origin.x + bb.size.width) * w
    let y1 = (1.0 - bb.origin.y) * h
    items.append([
        "text": top.string,
        "cx": Int(round((x0 + x1) * 0.5)),
        "cy": Int(round((y0 + y1) * 0.5)),
        "bbox": [Int(round(x0)), Int(round(y0)), Int(round(x1)), Int(round(y1))]
    ])
}
let data = try JSONSerialization.data(withJSONObject: items, options: [])
print(String(data: data, encoding: .utf8)!)
'''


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
    mod_name = "zizhan_cam_burst_" + script_name.replace("-", "_").replace(".py", "")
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


def analyze_png(
    path: Path,
    *,
    roi_norm: tuple[float, float, float, float] | None = None,
    luma_thresh: int = 16,
) -> dict[str, Any]:
    """Verify PNG validity, geometry, SHA-256, and non-black pixel ratio."""
    if not path.is_file():
        return {"path": str(path), "ok": False, "valid_png": False, "bytes": 0, "error": "missing"}
    raw = path.read_bytes()
    size = len(raw)
    sha = hashlib.sha256(raw).hexdigest()
    if size < 64 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"path": str(path), "ok": False, "valid_png": False, "bytes": size, "sha256": sha[:16], "error": "invalid_png_header"}
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception as exc:
        return {"path": str(path), "ok": False, "valid_png": False, "bytes": size, "sha256": sha[:16], "error": f"decode_error:{exc}"}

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
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "bytes": size,
        "width": w,
        "height": h,
        "nonblack_ratio": round(ratio, 4),
        "mean_luma": round(mean_luma, 2),
        "sha256": sha[:16],
    }


def compare_png_roi(
    path_a: Path,
    path_b: Path,
    *,
    roi_norm: tuple[float, float, float, float] | None = None,
    diff_thresh: int = 10,
) -> dict[str, Any]:
    """Compare two same-size PNGs within an optional normalized ROI."""
    try:
        wa, ha, rgba = decode_png_rgb(path_a)
        wb, hb, rgbb = decode_png_rgb(path_b)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "mean_abs_diff": 0.0, "changed_ratio": 0.0}
    if wa != wb or ha != hb:
        return {"ok": False, "error": f"size_mismatch:{wa}x{ha}_vs_{wb}x{hb}", "mean_abs_diff": 0.0, "changed_ratio": 0.0}
    if roi_norm is not None:
        x0 = max(0, min(wa - 1, int(round(roi_norm[0] * wa))))
        y0 = max(0, min(ha - 1, int(round(roi_norm[1] * ha))))
        x1 = max(x0 + 1, min(wa, int(round(roi_norm[2] * wa))))
        y1 = max(y0 + 1, min(ha, int(round(roi_norm[3] * ha))))
    else:
        x0, y0, x1, y1 = 0, 0, wa, ha

    step_x = max(1, (x1 - x0) // 180)
    step_y = max(1, (y1 - y0) // 180)
    total = 0
    changed = 0
    abs_sum = 0.0
    for y in range(y0, y1, step_y):
        row_base = y * wa * 3
        for x in range(x0, x1, step_x):
            off = row_base + x * 3
            d = (
                abs(rgba[off] - rgbb[off])
                + abs(rgba[off + 1] - rgbb[off + 1])
                + abs(rgba[off + 2] - rgbb[off + 2])
            ) / 3.0
            total += 1
            abs_sum += d
            if d >= diff_thresh:
                changed += 1
    mean_diff = (abs_sum / total) if total > 0 else 0.0
    changed_ratio = (changed / total) if total > 0 else 0.0
    return {
        "ok": True,
        "mean_abs_diff": round(mean_diff, 3),
        "changed_ratio": round(changed_ratio, 4),
    }


def detect_lit_button_in_diff(
    before_path: Path,
    after_path: Path,
    *,
    roi_norm: tuple[float, float, float, float],
    diff_thresh: int = 24,
    prefer_rightmost: bool = True,
) -> dict[str, Any]:
    """Find newly-lit toolbar icon cluster (e.g. Trash icon enabled after selecting items)."""
    try:
        wa, ha, rgba = decode_png_rgb(before_path)
        wb, hb, rgbb = decode_png_rgb(after_path)
    except Exception as exc:
        return {"found": False, "error": str(exc)}
    if wa != wb or ha != hb:
        return {"found": False, "error": "size_mismatch"}
    x0 = max(0, min(wa - 1, int(round(roi_norm[0] * wa))))
    y0 = max(0, min(ha - 1, int(round(roi_norm[1] * ha))))
    x1 = max(x0 + 1, min(wa, int(round(roi_norm[2] * wa))))
    y1 = max(y0 + 1, min(ha, int(round(roi_norm[3] * ha))))

    # Bin changed pixels into 16px horizontal buckets to isolate distinct toolbar buttons.
    buckets: dict[int, list[tuple[int, int]]] = {}
    for y in range(y0, y1, 2):
        row_base = y * wa * 3
        for x in range(x0, x1, 2):
            off = row_base + x * 3
            la = (rgba[off] + rgba[off + 1] + rgba[off + 2]) / 3.0
            lb = (rgbb[off] + rgbb[off + 1] + rgbb[off + 2]) / 3.0
            # Require icon became noticeably brighter or changed chroma strongly.
            dc = (
                abs(rgba[off] - rgbb[off])
                + abs(rgba[off + 1] - rgbb[off + 1])
                + abs(rgba[off + 2] - rgbb[off + 2])
            ) / 3.0
            if dc >= diff_thresh and lb >= la + 8.0:
                bidx = x // 24
                buckets.setdefault(bidx, []).append((x, y))

    # Merge adjacent non-empty buckets into connected horizontal button clusters.
    active = sorted(k for k, pts in buckets.items() if len(pts) >= 4)
    if not active:
        return {"found": False, "clusters": []}
    clusters: list[dict[str, Any]] = []
    cur_pts: list[tuple[int, int]] = []
    prev_k = active[0] - 2
    for k in active:
        if k > prev_k + 1 and cur_pts:
            cx = int(round(sum(p[0] for p in cur_pts) / len(cur_pts)))
            cy = int(round(sum(p[1] for p in cur_pts) / len(cur_pts)))
            clusters.append({"cx": cx, "cy": cy, "pixels": len(cur_pts)})
            cur_pts = []
        cur_pts.extend(buckets[k])
        prev_k = k
    if cur_pts:
        cx = int(round(sum(p[0] for p in cur_pts) / len(cur_pts)))
        cy = int(round(sum(p[1] for p in cur_pts) / len(cur_pts)))
        clusters.append({"cx": cx, "cy": cy, "pixels": len(cur_pts)})

    if not clusters:
        return {"found": False, "clusters": []}
    # In iPadOS Photos bottom toolbar, the rightmost icons are Trash and (...); pick
    # rightmost if single cluster, or rightmost cluster with >=12px (if two rightmost are close,
    #Trash is typically left of (...) or the rightmost itself).
    chosen = clusters[-1] if prefer_rightmost else clusters[0]
    return {"found": True, "cx": chosen["cx"], "cy": chosen["cy"], "pixels": chosen["pixels"], "clusters": clusters}


def detect_settings_switch_state(
    png_path: Path,
    row_cy: int,
    *,
    x_min: int = 680,
    x_max: int = 1055,
    band_half_h: int = 20,
) -> dict[str, Any]:
    """Inspect a Settings row's UISwitch color band to determine ON (green) vs OFF state."""
    try:
        w, h, rgb = decode_png_rgb(png_path)
    except Exception as exc:
        return {"ok": False, "is_on": False, "error": str(exc)}
    xa = max(0, min(w - 1, int(x_min)))
    xb = max(xa + 1, min(w, int(x_max)))
    ya = max(0, min(h - 1, int(row_cy) - band_half_h))
    yb = max(ya + 1, min(h, int(row_cy) + band_half_h))

    green_xs: list[int] = []
    green_ys: list[int] = []
    knob_xs: list[int] = []
    knob_ys: list[int] = []
    for y in range(ya, yb):
        row_base = y * w * 3
        for x in range(xa, xb):
            off = row_base + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            # iOS/iPadOS UISwitch ON track green (~(52,199,89) light / (48,209,88) dark)
            if g >= 145 and (g - r) >= 55 and (g - b) >= 40:
                green_xs.append(x)
                green_ys.append(y)
            # UISwitch circular white knob
            if r >= 220 and g >= 220 and b >= 220:
                knob_xs.append(x)
                knob_ys.append(y)

    if len(green_xs) >= 24:
        gx0, gx1 = min(green_xs), max(green_xs)
        gy0, gy1 = min(green_ys), max(green_ys)
        cx = int(round((gx0 + gx1) * 0.5))
        cy = int(round((gy0 + gy1) * 0.5))
        return {
            "ok": True,
            "is_on": True,
            "green_pixels": len(green_xs),
            "knob_pixels": len(knob_xs),
            "cx": cx,
            "cy": cy,
        }
    cx = int(round((min(knob_xs) + max(knob_xs)) * 0.5)) if len(knob_xs) >= 16 else int(round((xa + xb) * 0.5))
    cy = int(round((min(knob_ys) + max(knob_ys)) * 0.5)) if len(knob_ys) >= 16 else int(row_cy)
    return {
        "ok": True,
        "is_on": False,
        "green_pixels": len(green_xs),
        "knob_pixels": len(knob_xs),
        "cx": cx,
        "cy": cy,
    }


def is_recently_deleted_locked(items: list[dict[str, Any]]) -> bool:
    """Return True when iPadOS Photos Recently Deleted shows the passcode lock screen."""
    lock_markers = (
        "输入密码查看此相簿",
        "查看相簿",
        "View Album",
        "Use Passcode to View",
        "Enter Passcode to View",
        "已锁定",
    )
    return find_ocr_target(items, lock_markers, x_min=300) is not None


def find_photos_passcode_switch_label(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Locate the '使用密码' / 'Use Passcode' toggle label in Settings -> Apps -> Photos."""
    labels = (
        "使用密码",
        "Use Passcode",
        "使用面容 ID",
        "使用面容ID",
        "Use Face ID",
        "使用触控 ID",
        "使用触控ID",
        "Use Touch ID",
    )
    return find_ocr_target(items, labels, x_min=320, y_min=80, y_max=920)


def disable_photos_passcode_lock_via_settings(
    *,
    host: str,
    cap_fn: Callable[..., tuple[Path, dict[str, Any], list[dict[str, Any]]]],
    tap_fn: Callable[[int, int], Any],
    swipe_fn: Callable[[int, int, int, int, int], Any],
    zctl_fn: Callable[..., Any],
    slp_fn: Callable[[float], None],
) -> dict[str, Any]:
    """Open Settings -> Apps -> Photos and turn off '使用密码' / 'Use Passcode' idempotently."""
    info: dict[str, Any] = {
        "attempted": True,
        "opened_photos_settings": False,
        "switch_label": None,
        "initial_is_on": None,
        "toggled": False,
        "final_is_on": None,
        "blocked_by_auth": False,
        "disabled_ok": False,
        "trace": [],
    }
    photos_page_markers = (
        "使用密码",
        "Use Passcode",
        "使用面容",
        "Use Face ID",
        "使用触控",
        "Use Touch ID",
        "已隐藏",
        "Hidden Album",
        "显示“已隐藏”相簿",
        "共享相簿",
        "Shared Albums",
        "自动播放视频",
        "Auto-Play Videos",
        "查看完整 HDR",
        "View Full HDR",
    )

    def _on_photos_settings(ocr_items: list[dict[str, Any]]) -> bool:
        return find_ocr_target(ocr_items, photos_page_markers, x_min=320) is not None

    # 1. Try direct prefs URL first (`prefs:root=PHOTOS` via `pane:PHOTOS`), then fallback to sidebar Apps -> Photos.
    zctl_fn(host, "open", "pane:PHOTOS", timeout=20)
    slp_fn(3.2)
    p_set, _, ocr_set = cap_fn("16s1-settings-photos-direct.png", run_ocr=True)
    on_photos = _on_photos_settings(ocr_set)
    info["trace"].append({"step": "open_pane_photos", "on_photos": on_photos})

    if not on_photos:
        # Open Settings explicitly if needed, then navigate left sidebar -> App / Apps -> Photos
        if find_ocr_target(ocr_set, ("设置", "Settings", "通用", "General", "App", "Apps"), x_max=400) is None:
            zctl_fn(host, "open", "bundle:com.apple.Preferences", timeout=20)
            slp_fn(3.0)
            p_set, _, ocr_set = cap_fn("16s2-settings-root.png", run_ocr=True)
            on_photos = _on_photos_settings(ocr_set)

        # Scroll left sidebar down to find 'App' / 'Apps' (or direct '照片' on older layout)
        apps_entry = None
        for idx in range(5):
            if on_photos:
                break
            direct_photos = find_ocr_target(ocr_set, ("照片", "Photos"), x_max=340, y_min=80, y_max=920, exact=True)
            if direct_photos is not None:
                info["trace"].append({"step": "tap_sidebar_photos", "xy": [int(direct_photos["cx"]), int(direct_photos["cy"])]})
                tap_fn(int(direct_photos["cx"]), int(direct_photos["cy"]))
                slp_fn(2.2)
                p_set, _, ocr_set = cap_fn("16s3-settings-photos-pane.png", run_ocr=True)
                on_photos = _on_photos_settings(ocr_set)
                break
            apps_entry = find_ocr_target(ocr_set, ("App", "Apps"), x_max=340, y_min=100, y_max=920, exact=True)
            if apps_entry is not None:
                break
            swipe_fn(160, 820, 160, 180, 260)
            slp_fn(1.4)
            p_set, _, ocr_set = cap_fn(f"16s2b-settings-sidebar-scroll{idx + 1}.png", run_ocr=True)

        if not on_photos and apps_entry is not None:
            info["trace"].append({"step": "tap_apps", "xy": [int(apps_entry["cx"]), int(apps_entry["cy"])]})
            tap_fn(int(apps_entry["cx"]), int(apps_entry["cy"]))
            slp_fn(2.0)
            p_set, _, ocr_set = cap_fn("16s3-settings-apps-list.png", run_ocr=True)
            # Phase 77 live layout: iPadOS 18 Settings -> Apps renders the alphabetical app list in
            # the RIGHT detail pane (x >= 360), with an A..Z/# index bar at x=1065 (M at y=477,
            # Z at y~790 for Chinese '照片' / P at y~549 for English 'Photos').
            is_zh_settings = find_ocr_target(ocr_set, ("默认 App", "设置", "相机", "通用"), x_max=1040) is not None
            idx_target = find_ocr_target(
                ocr_set, ("Z",) if is_zh_settings else ("P",), x_min=1030, y_min=150, y_max=860, exact=True
            )
            idx_xy = (int(idx_target["cx"]), int(idx_target["cy"])) if idx_target else ((1065, 790) if is_zh_settings else (1065, 549))
            info["trace"].append({"step": "tap_apps_index", "xy": list(idx_xy), "zh": is_zh_settings, "ocr": bool(idx_target)})
            tap_fn(idx_xy[0], idx_xy[1])
            slp_fn(1.4)
            p_set, _, ocr_set = cap_fn("16s3a-settings-apps-index-jump.png", run_ocr=True)

            # Search right detail pane (x_min=360, x_max=1020) for '照片' / 'Photos', scrolling right pane if needed
            for idx in range(6):
                ph_row = find_ocr_target(ocr_set, ("照片", "Photos"), x_min=360, x_max=1020, y_min=80, y_max=920, exact=True)
                if ph_row is not None:
                    info["trace"].append({"step": "tap_apps_photos", "xy": [int(ph_row["cx"]), int(ph_row["cy"])]})
                    tap_fn(int(ph_row["cx"]), int(ph_row["cy"]))
                    slp_fn(2.2)
                    p_set, _, ocr_set = cap_fn("16s4-settings-photos-pane.png", run_ocr=True)
                    on_photos = _on_photos_settings(ocr_set)
                    break
                swipe_fn(700, 820, 700, 220, 240)
                slp_fn(1.2)
                p_set, _, ocr_set = cap_fn(f"16s3b-settings-apps-scroll{idx + 1}.png", run_ocr=True)

    info["opened_photos_settings"] = on_photos
    if not on_photos:
        return info

    # 2. Scroll the right-hand Photos detail pane to find '使用密码' / 'Use Passcode' toggle
    sw_label = find_photos_passcode_switch_label(ocr_set)
    for idx in range(5):
        if sw_label is not None:
            break
        swipe_fn(700, 800, 700, 240, 260)
        slp_fn(1.4)
        p_set, _, ocr_set = cap_fn(f"16s5-settings-photos-scroll{idx + 1}.png", run_ocr=True)
        sw_label = find_photos_passcode_switch_label(ocr_set)

    if sw_label is None:
        info["trace"].append({"step": "passcode_switch_not_found"})
        return info

    info["switch_label"] = sw_label.get("text")
    row_cy = int(sw_label["cy"])
    sw_state = detect_settings_switch_state(p_set, row_cy)
    info["initial_switch_state"] = sw_state
    info["initial_is_on"] = bool(sw_state.get("is_on"))
    info["trace"].append({"step": "found_passcode_switch", "label": sw_label.get("text"), "row_cy": row_cy, "state": sw_state})

    if not sw_state.get("is_on"):
        # Idempotent: already OFF
        info["final_is_on"] = False
        info["disabled_ok"] = True
        return info

    # Tap the ON switch to turn it OFF
    tx, ty = int(sw_state["cx"]), int(sw_state["cy"])
    info["toggled"] = True
    info["trace"].append({"step": "tap_passcode_switch", "xy": [tx, ty]})
    tap_fn(tx, ty)
    slp_fn(2.2)
    p_after, _, ocr_after = cap_fn("16s6-settings-photos-after-toggle.png", run_ocr=True)

    auth_prompt = find_ocr_target(
        ocr_after,
        ("输入密码", "Enter Passcode", "需要密码", "Passcode Required", "验证失败", "Authentication"),
        y_min=80,
    )
    sw_label_after = find_photos_passcode_switch_label(ocr_after)
    after_cy = int(sw_label_after["cy"]) if sw_label_after is not None else row_cy
    sw_after = detect_settings_switch_state(p_after, after_cy)
    info["final_switch_state"] = sw_after
    info["final_is_on"] = bool(sw_after.get("is_on"))

    if auth_prompt is not None and bool(sw_after.get("is_on")):
        info["blocked_by_auth"] = True
        info["auth_prompt_text"] = auth_prompt.get("text")
        cancel_auth = find_ocr_target(ocr_after, ("取消", "Cancel"), y_min=80)
        if cancel_auth is not None:
            tap_fn(int(cancel_auth["cx"]), int(cancel_auth["cy"]))
            slp_fn(1.0)
        info["disabled_ok"] = False
    else:
        info["disabled_ok"] = not bool(sw_after.get("is_on"))
    return info


class VisionOcrHelper:
    """Optional pre-compiled macOS Vision OCR helper (gracefully disabled off-macOS)."""

    def __init__(self, work_dir: Path, *, enabled: bool = True) -> None:
        self.work_dir = work_dir
        self.enabled = enabled and (sys.platform == "darwin") and (shutil.which("swiftc") is not None)
        self.bin_path: Path | None = None
        self.compile_error: str | None = None

    def prepare(self) -> bool:
        if not self.enabled:
            return False
        self.work_dir.mkdir(parents=True, exist_ok=True)
        src = self.work_dir / ".vision_ocr_helper.swift"
        out = self.work_dir / ".vision_ocr_helper"
        try:
            src.write_text(VISION_OCR_SWIFT, encoding="utf-8")
            p = subprocess.run(["swiftc", "-O", str(src), "-o", str(out)], capture_output=True, text=True, timeout=60)
            try:
                src.unlink()
            except OSError:
                pass
            if p.returncode != 0 or not out.is_file():
                self.compile_error = (p.stderr or p.stdout or f"rc={p.returncode}").strip()[:240]
                return False
            self.bin_path = out
            return True
        except Exception as exc:
            self.compile_error = repr(exc)
            return False

    def cleanup(self) -> None:
        if self.bin_path is not None:
            try:
                self.bin_path.unlink()
            except OSError:
                pass
            self.bin_path = None

    def __call__(self, png_path: Path) -> list[dict[str, Any]]:
        if not self.bin_path or not self.bin_path.is_file() or not png_path.is_file():
            return []
        try:
            p = subprocess.run([str(self.bin_path), str(png_path)], capture_output=True, text=True, timeout=20)
            if p.returncode != 0 or not p.stdout.strip():
                return []
            data = json.loads(p.stdout)
            return data if isinstance(data, list) else []
        except Exception:
            return []


def find_ocr_target(
    items: list[dict[str, Any]],
    keywords: tuple[str, ...] | list[str],
    *,
    x_min: int = 0,
    x_max: int = 10000,
    y_min: int = 0,
    y_max: int = 10000,
    exact: bool = False,
) -> dict[str, Any] | None:
    """Locate the first OCR item matching any keyword within coordinate bounds."""
    for kw in keywords:
        for it in items:
            txt = str(it.get("text", "")).strip()
            cx = int(it.get("cx", -1))
            cy = int(it.get("cy", -1))
            if not (x_min <= cx <= x_max and y_min <= cy <= y_max):
                continue
            if exact:
                if txt == kw:
                    return it
            else:
                if kw in txt:
                    return it
    return None


def find_confirm_action_target(
    items: list[dict[str, Any]],
    *,
    action: str,
    y_min: int = 100,
    y_max: int = 920,
) -> dict[str, Any] | None:
    """Locate the clickable destructive/confirm button inside an iPadOS Photos popover/sheet.

    Filters out descriptive header sentences (e.g. '这些视频将从图库中删除。',
    '删除”中保留30天。', 'will be deleted') and prefers short action labels
    ('删除2个视频', '删除2个项目', '删除', '恢复2个视频', 'Delete 2 Videos', 'Recover')
    sitting lowest in the popover (`max cy`).
    """
    if action == "delete":
        strict_re = re.compile(
            r"^(?:删除(?:\s*\d+\s*(?:个项目|张照片|个视频|项)|照片|视频|项目)?|Delete(?:\s+\d+\s+(?:Items?|Photos?|Videos?)|\s+(?:Photo|Video|Item))?)$",
            re.IGNORECASE,
        )
        kw_tokens = ("删除", "Delete")
        desc_tokens = ("将从", "保留", "最近删除", "。 ", "。", "will be", "30 day", "30天", "图库中", "已选择")
    else:
        strict_re = re.compile(
            r"^(?:全部恢复|恢复(?:\s*\d+\s*(?:个项目|张照片|个视频|项)|照片|视频|项目)?|Recover(?:\s+All|\s+\d+\s+(?:Items?|Photos?|Videos?)|\s+(?:Photo|Video|Item))?)$",
            re.IGNORECASE,
        )
        kw_tokens = ("全部恢复", "恢复", "Recover All", "Recover")
        desc_tokens = ("将恢复", "。 ", "。", "will be", "图库中", "已选择")

    strict_hits: list[dict[str, Any]] = []
    fallback_hits: list[dict[str, Any]] = []
    for it in items:
        txt = str(it.get("text", "")).strip()
        cx = int(it.get("cx", -1))
        cy = int(it.get("cy", -1))
        if not (0 <= cx <= 10000 and y_min <= cy <= y_max):
            continue
        if any(dt in txt for dt in desc_tokens):
            continue
        if strict_re.fullmatch(txt):
            strict_hits.append(it)
        elif len(txt) <= 18 and any(kw in txt for kw in kw_tokens):
            fallback_hits.append(it)

    pool = strict_hits or fallback_hits
    if not pool:
        return None
    # The actual confirm button sits below any explanatory text inside the popover/sheet.
    pool.sort(key=lambda d: (int(d.get("cy", 0)), -len(str(d.get("text", "")))), reverse=True)
    return pool[0]


def is_photos_sidebar_visible(items: list[dict[str, Any]]) -> bool:
    """Return True if the iPadOS Photos left sidebar is already expanded on screen."""
    sidebar_markers = (
        "最近删除",
        "Recently Deleted",
        "更多项目",
        "Utilities",
        "固定精选集",
        "Pinned Collections",
        "已隐藏",
        "Hidden",
        "最近存储",
        "最近查看",
        "最近编辑",
        "导入项目",
    )
    return find_ocr_target(items, sidebar_markers, x_max=320, y_min=60) is not None


def parse_photos_item_count(items: list[dict[str, Any]]) -> int | None:
    """Extract Photos library total count (e.g. '51个项目', '31张照片') from header OCR items."""
    for it in items:
        txt = str(it.get("text", "")).strip()
        cy = it.get("cy")
        if cy is not None and int(cy) > 220:
            continue
        if any(prefix in txt for prefix in ("已选择", "删除", "恢复", "Selected", "Delete", "Recover")):
            continue
        m = re.search(r"(\d+)\s*(?:个项目|项|张照片|个视频|Items?|Photos?)", txt)
        if m:
            return int(m.group(1))
    return None


def parse_selected_count(items: list[dict[str, Any]]) -> int:
    """Extract Photos multi-select count (e.g. '已选择2个项目', '已选择2张照片')."""
    for it in items:
        txt = str(it.get("text", "")).strip()
        m = re.search(r"已选择\s*(\d+)", txt)
        if m:
            return int(m.group(1))
        m2 = re.search(r"(\d+)\s*(?:Selected|Photo[s]? Selected|Item[s]? Selected)", txt, re.IGNORECASE)
        if m2:
            return int(m2.group(1))
    return 0


def parse_video_duration_badges(items: list[dict[str, Any]], *, max_y: int = 560) -> list[dict[str, Any]]:
    """Return grid video duration badges (e.g. '0:03', '0:04') sorted left-to-right/top-to-bottom."""
    badges = []
    for it in items:
        txt = str(it.get("text", "")).strip()
        cy = int(it.get("cy", 9999))
        if cy <= max_y and re.fullmatch(r"\d+:\d{2}", txt):
            badges.append(it)
    badges.sort(key=lambda d: (int(d.get("cy", 0)) // 70, int(d.get("cx", 0))))
    return badges


def expected_video_tkhd_spec(lid_closed: int, win_ori: int, lens_tag: int, unmirror_front: int = 0) -> dict[str, Any]:
    """Mirror userland/zizhan-cam-proto.h + zizhan-sw-avmux18.h tkhd transform spec."""
    # Inner panel (lid_closed == 0): UIInterfaceOrientation 1=Portrait(90CW), 2=PortraitUpsideDown(270CW),
    # 3=LandscapeRight(0), 4=LandscapeLeft(180); default/unknown -> 0 or 270 matching zizhan-cam-proto.h
    if lid_closed:
        turns = 1
    else:
        turns_map = {1: 3, 2: 1, 3: 0, 4: 2}
        turns = turns_map.get(int(win_ori), 0)
    rot_deg = (turns & 3) * 90
    mirror = 1 if (lens_tag == 2 and unmirror_front != 0) else 0
    return {"rot_deg": rot_deg, "tkhd_mirror": mirror, "lid_closed": lid_closed, "win_ori": win_ori, "lens_tag": lens_tag}


def analyze_cam_burst_klog(klog_text: str) -> dict[str, Any]:
    """Parse DU-173 & DU-234 camera/video/EXIF/OOM telemetry from full klog."""
    ready_hits = re.findall(r"ZIZHAN_STOCK_CAMERA:\s+READY\s+lens=(\d+)\s+running=(\d+)", klog_text)
    photo_saved = [
        {"bytes": int(b), "lens": int(l), "count": int(c), "pending": int(p)}
        for b, l, c, p in re.findall(
            r"ZIZHAN_STOCK_CAMERA:\s+PHOTO\s+saved=(\d+)B\s+lens=(\d+)\s+count=(\d+)\s+pending=(\d+)",
            klog_text,
        )
    ]
    photo_album_errs = len(re.findall(r"ZIZHAN_STOCK_CAMERA:\s+PHOTO\s+album_save\s+err", klog_text))
    mode_switches = re.findall(r"ZIZHAN_STOCK_CAMERA:\s+MODE=(\w+)", klog_text)
    video_starts = [
        {"seq": int(s), "lens": int(l), "codec": c}
        for s, l, c in re.findall(
            r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+start\s+seq=(\d+)\s+lens=(\d+)\s+codec=(\S+)",
            klog_text,
        )
    ]
    video_saved = [
        {
            "bytes": int(b),
            "frames": int(f),
            "pcm_samples": int(pcm),
            "drift_ms": int(dr),
            "lens": int(l),
            "codec": c,
            "count": int(cnt),
        }
        for b, f, pcm, dr, l, c, cnt in re.findall(
            r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+saved=(\d+)B\s+frames=(\d+)\s+pcm_samples=(\d+)\s+"
            r"drift_ms=(-?\d+)\s+lens=(\d+)\s+codec=(\S+)\s+count=(\d+)",
            klog_text,
        )
    ]
    video_fails = len(re.findall(r"ZIZHAN_STOCK_CAMERA:\s+VIDEO\s+(?:fail|abort|refused)", klog_text))
    open_photos_hits = len(re.findall(r"ZIZHAN_STOCK_CAMERA:\s+OPEN_PHOTOS\s+requested", klog_text))
    photo_exif = [
        {"ori": int(o), "pos": int(pos), "lid": int(lid), "win_ori": int(wo), "bytes": int(b)}
        for o, pos, lid, wo, b in re.findall(
            r"PHOTO_EXIF\s+ori=(\d+)\s+pos=(\d+)\s+lid=(\d+)\s+win_ori=(-?\d+)\s+bytes=(\d+)",
            klog_text,
        )
    ]
    tkhd_lines = [ln.strip() for ln in klog_text.splitlines() if "tkhd" in ln.lower()]
    metal_oom_lines = [ln.strip() for ln in klog_text.splitlines() if "Out of memory" in ln or "metal_oom" in ln]
    camera_oom_lines = [ln for ln in metal_oom_lines if "Camera[" in ln]

    rear_videos = [v for v in video_saved if v["lens"] in (1, 4) and v["frames"] > 0 and v["pcm_samples"] > 0]
    front_videos = [v for v in video_saved if v["lens"] == 2 and v["frames"] > 0 and v["pcm_samples"] > 0]

    # Derive expected tkhd transforms from observed PHOTO_EXIF lid/win_ori
    sample_lid = photo_exif[0]["lid"] if photo_exif else 0
    sample_win_ori = photo_exif[0]["win_ori"] if photo_exif else 3
    derived_tkhd = {
        "rear_1x": expected_video_tkhd_spec(sample_lid, sample_win_ori, 1),
        "front_imx596": expected_video_tkhd_spec(sample_lid, sample_win_ori, 2),
    }

    return {
        "camera_ready_count": len(ready_hits),
        "photo_saved_count": len(photo_saved),
        "photo_saved": photo_saved,
        "photo_album_err_count": photo_album_errs,
        "photo_lenses_seen": sorted({p["lens"] for p in photo_saved}),
        "mode_switches": mode_switches,
        "video_start_count": len(video_starts),
        "video_saved_count": len(video_saved),
        "video_saved": video_saved,
        "video_fail_count": video_fails,
        "rear_dual_track_videos": len(rear_videos),
        "front_dual_track_videos": len(front_videos),
        "mixed_burst_total": len(photo_saved) + len(video_saved),
        "open_photos_requested": open_photos_hits,
        "photo_exif_count": len(photo_exif),
        "photo_exif_orientations": sorted({e["ori"] for e in photo_exif}),
        "photo_exif_sample": photo_exif[:12],
        "tkhd_explicit_in_klog": len(tkhd_lines) > 0,
        "tkhd_klog_lines": tkhd_lines[:20],
        "derived_tkhd_spec": derived_tkhd,
        "metal_oom_count": len(metal_oom_lines),
        "camera_oom_count": len(camera_oom_lines),
    }


def evaluate_cam_burst_verdict(
    *,
    klog_stats: dict[str, Any],
    thumb_updated: bool,
    photos_report: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    strict_compositor_stall: bool = True,
) -> dict[str, Any]:
    """Evaluate DU-173 & DU-234 outcomes strictly without inflating partial steps.

    - Crashes: `Daemon split: ui_core=0 telemetry_bg=N` (analyticsd background telemetry) is non-blocking;
      `blocking_crashes = ui_core + max(0, Crashes - ui_core - telemetry_bg)`, so an app crash outside both
      buckets (e.g. `Camera`/`Photos` SIGABRT: `Crashes: 5` + `ui_core=0 telemetry_bg=3`) still blocks, and a
      `Crashes > 0` without any `Daemon split` line blocks.
    - `strict_compositor_stall` (default on): a Phase 98G backboardd compositor stall in `doctor_report` blocks.
      Reports without a `compositor_stall` key (legacy data) are never penalised.
    """
    failure_reasons: list[str] = []
    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "")
    redlines = doctor_report.get("redlines")
    if isinstance(redlines, dict):
        redline_hits = int(redlines.get("total_redline_hits", 0))
    elif isinstance(redlines, list):
        redline_hits = sum(1 for r in redlines if isinstance(r, dict) and r.get("status") == "FAIL")
    else:
        redline_hits = 0 if doc_verdict == "PASS" else 1
    crashes_m = re.search(r"Crashes:\s*(\d+)", health_text or "")
    crash_count = int(crashes_m.group(1)) if crashes_m else (-1 if health_rc != 0 else 0)
    # Phase 68 parity: non-blocking Apple telemetry daemon crashes (`analyticsd`, `ui_core=0`) do not fail
    # health. `zctl health` counts every crash in `Crashes:` but only splits daemon crashes into ui_core /
    # telemetry_bg; foreground app crashes land in neither bucket and must still block (Task #25 / Phase 80).
    split_m = re.search(r"Daemon split:\s*ui_core=(\d+)\s+telemetry_bg=(\d+)", health_text or "")
    if split_m:
        ui_core_crashes = int(split_m.group(1))
        telemetry_bg_crashes = int(split_m.group(2))
        unclassified = max(0, crash_count - ui_core_crashes - telemetry_bg_crashes) if crash_count >= 0 else 0
        blocking_crashes = ui_core_crashes + unclassified
        if ui_core_crashes > 0:
            failure_reasons.append(f"ui_core_crash:{ui_core_crashes}")
        if unclassified > 0:
            failure_reasons.append(f"non_telemetry_crash:{unclassified}")
    else:
        ui_core_crashes = crash_count
        telemetry_bg_crashes = 0
        blocking_crashes = crash_count
        if crash_count != 0:
            failure_reasons.append(f"crashes_without_daemon_split:{crash_count}")

    stall_raw = doctor_report.get("compositor_stall")
    compositor_stall: dict[str, Any] | None = dict(stall_raw) if isinstance(stall_raw, dict) else None
    stall_detected = bool(compositor_stall and compositor_stall.get("detected"))
    if stall_detected and strict_compositor_stall:
        failure_reasons.append(f"compositor_stall_detected:{compositor_stall.get('max_streak_frames')}")

    burst_10x_ok = (
        klog_stats.get("camera_ready_count", 0) >= 1
        and klog_stats.get("mixed_burst_total", 0) >= 10
        and klog_stats.get("photo_saved_count", 0) >= 8
        and klog_stats.get("video_saved_count", 0) >= 2
        and klog_stats.get("photo_album_err_count", 0) == 0
        and klog_stats.get("video_fail_count", 0) == 0
        and thumb_updated
    )
    du234_dual_track_ok = (
        klog_stats.get("rear_dual_track_videos", 0) >= 1
        and klog_stats.get("front_dual_track_videos", 0) >= 1
        and klog_stats.get("video_fail_count", 0) == 0
        and bool(photos_report.get("photos_opened"))
    )
    photos_delete_ok = bool(photos_report.get("delete_confirmed"))
    photos_recover_ok = bool(photos_report.get("recover_confirmed"))
    zero_redline_ok = (
        health_rc == 0
        and blocking_crashes == 0
        and doc_verdict == "PASS"
        and redline_hits == 0
    )
    zero_compositor_stall_ok = not (strict_compositor_stall and stall_detected)

    checks = {
        "du173_burst_10x_ok": burst_10x_ok,
        "du173_photos_delete_ok": photos_delete_ok,
        "du173_photos_recover_ok": photos_recover_ok,
        "du234_dual_track_rear_and_front_ok": du234_dual_track_ok,
        "zero_redline_and_zero_crash_ok": zero_redline_ok,
        "zero_compositor_stall_ok": zero_compositor_stall_ok,
    }
    if health_rc != 0:
        failure_reasons.append(f"health_rc:{health_rc}")
    if doc_verdict != "PASS":
        failure_reasons.append(f"doctor_verdict:{doc_verdict or 'MISSING'}")
    if redline_hits > 0:
        failure_reasons.append(f"redline_hits:{redline_hits}")
    return {
        "ok": all(checks.values()),
        "du173_burst_only_ok": burst_10x_ok and zero_redline_ok and zero_compositor_stall_ok,
        "du173_full_ok": (
            burst_10x_ok and photos_delete_ok and photos_recover_ok and zero_redline_ok and zero_compositor_stall_ok
        ),
        "du234_ok": du234_dual_track_ok and zero_redline_ok and zero_compositor_stall_ok,
        "checks": checks,
        "crash_count": crash_count,
        "ui_core_crashes": ui_core_crashes,
        "telemetry_bg_crashes": telemetry_bg_crashes,
        "blocking_crashes": blocking_crashes,
        "compositor_stall_detected": stall_detected,
        "strict_compositor_stall": bool(strict_compositor_stall),
        "failure_reasons": failure_reasons,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
    }


def _derive_wave_telemetry(
    klog_text: str,
    *,
    doctor_report: dict[str, Any] | None = None,
    doctor_mod: Any = None,
) -> dict[str, Any]:
    """`compositor_stall` / `gpu_window_slots` / `safari_sync_guard` telemetry, isomorphic to Task #22-#24.

    Extractors are reused verbatim from `zizhan-telemetry-snap.py` (single definition). The stall comes from the
    doctor report when present. A telemetry failure never aborts a wave: it is recorded as
    `{"status": "ERROR", "error": ...}`.
    """
    out: dict[str, Any] = {}
    try:
        snap = _load_sibling_module("zizhan-telemetry-snap.py")
        stall_doc = (doctor_report or {}).get("compositor_stall")
        if isinstance(stall_doc, dict):
            out["compositor_stall"] = dict(stall_doc)
        else:
            out["compositor_stall"] = snap._derive_compositor_stall(klog_text, doctor_mod)
        out["gpu_window_slots"] = snap._derive_gpu_window_slots(klog_text, doctor_mod)
        out["safari_sync_guard"] = snap._derive_safari_sync_guard_summary(klog_text)
    except Exception as exc:  # noqa: BLE001 - telemetry must not abort a device wave
        err = {"status": "ERROR", "error": repr(exc)}
        out.setdefault("compositor_stall", err)
        out.setdefault("gpu_window_slots", err)
        out.setdefault("safari_sync_guard", err)
    return out


def run_cam_burst_photos_session(
    *,
    host: str,
    out_dir: Path,
    zctl_fn: Callable[..., Any],
    ocr_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    rec_duration_s: float = 3.5,
    settle_scale: float = 1.0,
    strict_compositor_stall: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Run the full DU-173 + DU-234 session against a live debugd host."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    rep: dict[str, Any] = {"shots": {}, "ocr_snapshots": {}, "photos": {}, "burst_steps": []}

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    def _cap(name: str, *, run_ocr: bool = False) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
        path = shots_dir / name
        p = zctl_fn(host, "shot", "--panel", "inner", "--format", "png", "--scale", "2", "-o", str(path), timeout=25)
        info = analyze_png(path)
        info["shot_rc"] = int(getattr(p, "returncode", 1))
        rep["shots"][name] = info
        ocr_items: list[dict[str, Any]] = []
        if run_ocr and ocr_fn is not None and info.get("valid_png"):
            ocr_items = ocr_fn(path) or []
            rep["ocr_snapshots"][name] = ocr_items
        return path, info, ocr_items

    def _tap(x: int, y: int) -> Any:
        return zctl_fn(host, "tap", str(x), str(y), "--from-shot-scale", "2", timeout=15)

    def _swipe(x0: int, y0: int, x1: int, y1: int, ms: int = 240) -> Any:
        return zctl_fn(
            host, "swipe", str(x0), str(y0), str(x1), str(y1),
            "--from-shot-scale", "2", "--ms", str(ms), timeout=15,
        )

    # 0. Unlock & Home baseline
    zctl_fn(host, "keepalive", "360", timeout=15)
    zctl_fn(host, "open", "unlock", timeout=15)
    _slp(2.5)
    _cap("00-home-unlocked.png")

    # 1. Launch stock Camera.app
    zctl_fn(host, "open", "bundle:com.apple.camera", timeout=20)
    _slp(8.0)
    zctl_fn(host, "keepalive", "360", timeout=15)
    p_cam_init, _, _ = _cap("01-cam-initial-1x.png")

    # 2. DU-173 + DU-234: 10x mixed photo + video burst across 1x, Front IMX596, and 0.6x
    # Photo #1 (Rear 1x) + thumbnail update verification
    _tap(*CAM_BTN_SHUTTER)
    _slp(2.0)
    p_cam_p1, _, _ = _cap("02-cam-after-photo1.png")
    thumb_diff = compare_png_roi(p_cam_init, p_cam_p1, roi_norm=CAM_THUMB_ROI_NORM, diff_thresh=8)
    thumb_updated = bool(thumb_diff.get("ok")) and float(thumb_diff.get("mean_abs_diff", 0.0)) >= 2.0
    rep["thumb_diff_after_photo1"] = thumb_diff
    rep["thumb_updated"] = thumb_updated
    rep["burst_steps"].append({"idx": 1, "kind": "photo", "lens": "1x"})

    # Photo #2 + rapid 100ms debounce bounce tap (exercises ZscamPhotoGate 250ms debounce)
    _tap(*CAM_BTN_SHUTTER)
    _slp(0.10)
    _tap(*CAM_BTN_SHUTTER)
    _slp(1.6)
    rep["burst_steps"].append({"idx": 2, "kind": "photo+debounce_bounce", "lens": "1x"})

    # Photo #3 & #4 (Rear 1x)
    _tap(*CAM_BTN_SHUTTER)
    _slp(1.6)
    rep["burst_steps"].append({"idx": 3, "kind": "photo", "lens": "1x"})
    _tap(*CAM_BTN_SHUTTER)
    _slp(2.0)
    rep["burst_steps"].append({"idx": 4, "kind": "photo", "lens": "1x"})

    # Switch to Video mode -> Video #5 (DU-234 Rear 1x dual-track MJPEG + 48kHz LPCM)
    _tap(*CAM_BTN_MODE)
    _slp(1.2)
    _cap("03-cam-video-mode-1x.png")
    _tap(*CAM_BTN_SHUTTER)
    _slp(max(1.5, rec_duration_s * 0.5))
    _cap("04-cam-rec-1x-active.png")
    _slp(max(1.5, rec_duration_s * 0.5))
    _tap(*CAM_BTN_SHUTTER)
    _slp(3.5)
    _cap("05-cam-after-rec-1x.png")
    rep["burst_steps"].append({"idx": 5, "kind": "video_dual_track", "lens": "1x"})

    # Switch to Front IMX596 -> Video #6 (DU-234 Front dual-track MJPEG + 48kHz LPCM)
    _tap(*CAM_BTN_FRONT)
    _slp(4.0)
    _cap("06-cam-front-video-ready.png")
    _tap(*CAM_BTN_SHUTTER)
    _slp(max(1.5, rec_duration_s * 0.5))
    _cap("07-cam-rec-front-active.png")
    _slp(max(1.5, rec_duration_s * 0.5))
    _tap(*CAM_BTN_SHUTTER)
    _slp(3.5)
    _cap("08-cam-after-rec-front.png")
    rep["burst_steps"].append({"idx": 6, "kind": "video_dual_track", "lens": "front"})

    # Switch back to Photo mode -> Photos #7..#8 (Front), #9 (0.6x), #10 (1x)
    _tap(*CAM_BTN_MODE)
    _slp(1.2)
    _tap(*CAM_BTN_SHUTTER)
    _slp(1.6)
    rep["burst_steps"].append({"idx": 7, "kind": "photo", "lens": "front"})
    _tap(*CAM_BTN_SHUTTER)
    _slp(1.8)
    rep["burst_steps"].append({"idx": 8, "kind": "photo", "lens": "front"})

    _tap(*CAM_BTN_06)
    _slp(3.5)
    _tap(*CAM_BTN_SHUTTER)
    _slp(2.0)
    rep["burst_steps"].append({"idx": 9, "kind": "photo", "lens": "0.6x"})

    _tap(*CAM_BTN_1X)
    _slp(3.5)
    _tap(*CAM_BTN_SHUTTER)
    _slp(2.5)
    rep["burst_steps"].append({"idx": 10, "kind": "photo", "lens": "1x"})
    p_cam_end, _, _ = _cap("09-cam-after-10x-burst.png")
    if not thumb_updated:
        thumb_diff_end = compare_png_roi(p_cam_init, p_cam_end, roi_norm=CAM_THUMB_ROI_NORM, diff_thresh=8)
        rep["thumb_diff_after_10x"] = thumb_diff_end
        if bool(thumb_diff_end.get("ok")) and float(thumb_diff_end.get("mean_abs_diff", 0.0)) >= 2.0:
            thumb_updated = True
            rep["thumb_updated"] = True

    zctl_fn(host, "keepalive", "360", timeout=15)

    # 3. Open native Photos.app (first try tapping Camera.app bottom-left thumbnail, fallback bundle launch)
    _tap(*CAM_THUMB)
    _slp(4.0)
    p_photos_init, sh_photos_init, ocr_photos = _cap("10-photos-via-thumb.png", run_ocr=True)
    photos_marker = find_ocr_target(ocr_photos, ("选择", "照片", "个项目", "Select", "Photos", "Library"))
    opened_via = "camera_thumb"
    if photos_marker is None and ocr_fn is not None:
        zctl_fn(host, "open", "bundle:com.apple.mobileslideshow", timeout=20)
        _slp(4.5)
        p_photos_init, sh_photos_init, ocr_photos = _cap("10b-photos-grid.png", run_ocr=True)
        photos_marker = find_ocr_target(ocr_photos, ("选择", "照片", "个项目", "Select", "Photos", "Library"))
        opened_via = "bundle_launch"

    photos_opened = bool(sh_photos_init.get("ok")) and (photos_marker is not None or ocr_fn is None)
    count_before = parse_photos_item_count(ocr_photos)
    video_badges_before = parse_video_duration_badges(ocr_photos)
    photos_rep: dict[str, Any] = {
        "photos_opened": photos_opened,
        "opened_via": opened_via,
        "item_count_before": count_before,
        "video_badges_before": video_badges_before,
        "select_entered": False,
        "selected_count": 0,
        "delete_sheet_seen": False,
        "delete_confirmed": False,
        "item_count_after_delete": None,
        "recently_deleted_opened": False,
        "recover_sheet_seen": False,
        "recover_confirmed": False,
        "item_count_after_recover": None,
        "steps_trace": [],
    }

    # 4. DU-173 Photos.app multi-select delete -> Recently Deleted -> Recover
    if photos_opened:
        sel_btn = find_ocr_target(ocr_photos, ("选择", "Select"), y_max=100)
        sel_xy = (int(sel_btn["cx"]), int(sel_btn["cy"])) if sel_btn else PHOTOS_BTN_SELECT_FALLBACK
        photos_rep["steps_trace"].append({"step": "tap_select", "xy": list(sel_xy), "ocr": bool(sel_btn)})
        _tap(*sel_xy)
        _slp(1.6)
        p_sel_mode, _, ocr_sel_mode = _cap("11-photos-select-mode.png", run_ocr=True)
        cancel_btn = find_ocr_target(ocr_sel_mode, ("取消", "Cancel"), y_max=100)
        photos_rep["select_entered"] = (cancel_btn is not None) or (ocr_fn is None)
        if count_before is None:
            count_before = parse_photos_item_count(ocr_sel_mode)
            photos_rep["item_count_before"] = count_before

        # Pick 2 populated grid cells in iPadOS 18 Select mode (the full-screen Library grid
        # shifts downward once `最近的日子` collapses: cells sit in y=580..875, with the bottom
        # row around y=835). Prefer live OCR video-duration badges in `11-photos-select-mode.png`
        # (offset up-left into the thumbnail center), falling back to full middle/bottom rows.
        sel_badges = parse_video_duration_badges(ocr_sel_mode)
        if len(sel_badges) >= 2:
            b1, b2 = sel_badges[-1], sel_badges[-2]
            pick1 = (max(60, int(b1["cx"]) - 30), max(120, int(b1["cy"]) - 42))
            pick2 = (max(60, int(b2["cx"]) - 30), max(120, int(b2["cy"]) - 42))
            row1_y, row2_y = pick1[1], 635
        else:
            pick1, pick2 = (540, 830), (640, 830)
            row1_y, row2_y = 830, 635

        _tap(*pick1)
        _slp(0.6)
        _tap(*pick2)
        _slp(1.4)
        p_picked, _, ocr_picked = _cap("12-photos-2-selected.png", run_ocr=True)
        sel_cnt = parse_selected_count(ocr_picked)
        if sel_cnt == 0 and ocr_fn is not None:
            _tap(540, row2_y)
            _slp(0.6)
            _tap(640, row2_y)
            _slp(1.4)
            p_picked, _, ocr_picked = _cap("12b-photos-2-selected-retry.png", run_ocr=True)
            sel_cnt = parse_selected_count(ocr_picked)
        photos_rep["selected_count"] = sel_cnt
        photos_rep["steps_trace"].append({
            "step": "pick_2_items",
            "pick1": list(pick1),
            "pick2": list(pick2),
            "row1_y": row1_y,
            "row2_y": row2_y,
            "selected_count": sel_cnt,
        })

        # Locate Trash icon: OCR text first, then newly-lit toolbar cluster diff, then fallback
        trash_ocr = find_ocr_target(ocr_picked, ("删除", "Delete"), y_min=80)
        if trash_ocr is not None:
            trash_xy = (int(trash_ocr["cx"]), int(trash_ocr["cy"]))
            trash_via = "ocr"
        else:
            bot_diff = detect_lit_button_in_diff(p_sel_mode, p_picked, roi_norm=PHOTOS_BOTTOM_BAR_ROI_NORM, prefer_rightmost=True)
            top_diff = detect_lit_button_in_diff(p_sel_mode, p_picked, roi_norm=PHOTOS_TOP_BAR_ROI_NORM, prefer_rightmost=True)
            photos_rep["trash_diff_bottom"] = bot_diff
            photos_rep["trash_diff_top"] = top_diff
            if bot_diff.get("found"):
                # If two clusters lit on bottom-right (Trash + '...'), pick the cluster left of '...' if >=2 clusters
                cls = bot_diff.get("clusters") or []
                chosen_c = cls[-2] if len(cls) >= 2 and (cls[-1]["cx"] - cls[-2]["cx"]) <= 120 else cls[-1]
                trash_xy = (int(chosen_c["cx"]), int(chosen_c["cy"]))
                trash_via = "bottom_diff"
            elif top_diff.get("found"):
                trash_xy = (int(top_diff["cx"]), int(top_diff["cy"]))
                trash_via = "top_diff"
            else:
                trash_xy = PHOTOS_BTN_TRASH_FALLBACK
                trash_via = "fallback"

        photos_rep["steps_trace"].append({"step": "tap_trash", "xy": list(trash_xy), "via": trash_via})
        _tap(*trash_xy)
        _slp(1.6)
        _, sh_del_sheet, ocr_del_sheet = _cap("13-photos-delete-sheet.png", run_ocr=True)
        del_confirm = find_confirm_action_target(ocr_del_sheet, action="delete", y_min=100)
        # If first trash_xy tapped '...' instead of Trash, look for '删除' in popover or try rightmost cluster
        if del_confirm is None and trash_via == "bottom_diff":
            cls = (photos_rep.get("trash_diff_bottom") or {}).get("clusters") or []
            if len(cls) >= 2:
                alt_xy = (int(cls[-1]["cx"]), int(cls[-1]["cy"]))
                if alt_xy != trash_xy:
                    photos_rep["steps_trace"].append({"step": "tap_trash_alt", "xy": list(alt_xy)})
                    _tap(*alt_xy)
                    _slp(1.6)
                    _, sh_del_sheet, ocr_del_sheet = _cap("13b-photos-delete-sheet-alt.png", run_ocr=True)
                    del_confirm = find_confirm_action_target(ocr_del_sheet, action="delete", y_min=100)

        photos_rep["delete_sheet_seen"] = del_confirm is not None
        if del_confirm is not None:
            dxy = (int(del_confirm["cx"]), int(del_confirm["cy"]))
            photos_rep["steps_trace"].append({"step": "confirm_delete", "xy": list(dxy), "text": del_confirm.get("text")})
            _tap(*dxy)
            _slp(2.5)
        elif ocr_fn is None:
            _slp(1.0)

        _, sh_after_del, ocr_after_del = _cap("14-photos-after-delete.png", run_ocr=True)
        delete_sheet_dismissed = (
            bool(del_confirm is not None)
            and sh_after_del.get("sha256") != sh_del_sheet.get("sha256")
            and find_confirm_action_target(ocr_after_del, action="delete", y_min=100) is None
        )
        photos_rep["delete_sheet_dismissed"] = delete_sheet_dismissed

        # Exit select mode if still active (up to 2 taps in case first tap dismissed a popover)
        for _exit_idx in range(2):
            cancel_after = find_ocr_target(ocr_after_del, ("取消", "Cancel"), y_max=100)
            if cancel_after is None:
                break
            _tap(int(cancel_after["cx"]), int(cancel_after["cy"]))
            _slp(1.4)
            shot_name = "14b-photos-after-delete-grid.png" if _exit_idx == 0 else "14c-photos-after-delete-grid.png"
            _, _, ocr_after_del = _cap(shot_name, run_ocr=True)

        count_after_del = parse_photos_item_count(ocr_after_del)
        photos_rep["item_count_after_delete"] = count_after_del
        if count_before is not None and count_after_del is not None:
            photos_rep["delete_confirmed"] = count_after_del < count_before
        else:
            photos_rep["delete_confirmed"] = bool(delete_sheet_dismissed)

        zctl_fn(host, "keepalive", "360", timeout=15)

        # Open Sidebar -> Recently Deleted (`最近删除`) -> Recover
        # Phase 75 live lesson: if the left sidebar is already expanded on screen, do NOT tap the
        # sidebar toggle button (tapping it collapses the sidebar and hides `最近删除`).
        sidebar_already_open = is_photos_sidebar_visible(ocr_after_del)
        if sidebar_already_open:
            ocr_sidebar = ocr_after_del
            photos_rep["steps_trace"].append({"step": "sidebar_already_open"})
        else:
            photos_rep["steps_trace"].append({"step": "tap_sidebar_toggle", "xy": list(PHOTOS_BTN_SIDEBAR_FALLBACK)})
            _tap(*PHOTOS_BTN_SIDEBAR_FALLBACK)
            _slp(1.8)
            _, _, ocr_sidebar = _cap("15-photos-sidebar.png", run_ocr=True)
        rd_btn = find_ocr_target(ocr_sidebar, ("最近删除", "Recently Deleted"), x_max=480)
        if rd_btn is None:
            # Scroll left sidebar down to expose Utilities / 最近删除
            _swipe(120, 760, 120, 220, ms=260)
            _slp(1.5)
            _, _, ocr_sidebar = _cap("15b-photos-sidebar-scrolled.png", run_ocr=True)
            rd_btn = find_ocr_target(ocr_sidebar, ("最近删除", "Recently Deleted"), x_max=480)
            if rd_btn is None:
                # If Utilities ('更多项目') is collapsed, tap it to expand
                util_btn = find_ocr_target(ocr_sidebar, ("更多项目", "Utilities"), x_max=480)
                if util_btn is not None:
                    _tap(int(util_btn["cx"]), int(util_btn["cy"]))
                    _slp(1.5)
                    _, _, ocr_sidebar = _cap("15c-photos-sidebar-utilities.png", run_ocr=True)
                    rd_btn = find_ocr_target(ocr_sidebar, ("最近删除", "Recently Deleted"), x_max=480)

        if rd_btn is not None:
            # Phase 74 live lesson: when `最近删除` sits near the bottom Home indicator (y > 850),
            # scroll the sidebar slightly upward first and re-OCR so the tap cannot land on `已隐藏`.
            if int(rd_btn["cy"]) > 850 and ocr_fn is not None:
                _swipe(120, 760, 120, 380, ms=260)
                _slp(1.4)
                _, _, ocr_sidebar_safe = _cap("15d-photos-sidebar-safe-scroll.png", run_ocr=True)
                rd_btn_safe = find_ocr_target(ocr_sidebar_safe, ("最近删除", "Recently Deleted"), x_max=480)
                if rd_btn_safe is not None:
                    rd_btn = rd_btn_safe
            rxy = (int(rd_btn["cx"]), int(rd_btn["cy"]))
            photos_rep["steps_trace"].append({"step": "open_recently_deleted", "xy": list(rxy), "text": rd_btn.get("text")})
            _tap(*rxy)
            _slp(2.5)
            _, _, ocr_rd = _cap("16-photos-recently-deleted.png", run_ocr=True)
            # Handle optional "查看相簿" unlock button if present
            view_album = find_ocr_target(ocr_rd, ("查看相簿", "View Album"))
            if view_album is not None:
                _tap(int(view_album["cx"]), int(view_album["cy"]))
                _slp(2.0)
                _, _, ocr_rd = _cap("16b-recently-deleted-unlocked.png", run_ocr=True)

            # Phase 77: If iPadOS 18 Recently Deleted remains locked under no-passcode keybag,
            # open Settings -> Apps -> Photos to turn off '使用密码' / 'Use Passcode' idempotently,
            # then return to Photos.app and refresh Recently Deleted.
            if is_recently_deleted_locked(ocr_rd) and ocr_fn is not None:
                zctl_fn(host, "keepalive", "360", timeout=15)
                set_unlock = disable_photos_passcode_lock_via_settings(
                    host=host,
                    cap_fn=_cap,
                    tap_fn=_tap,
                    swipe_fn=_swipe,
                    zctl_fn=zctl_fn,
                    slp_fn=_slp,
                )
                photos_rep["settings_passcode_unlock"] = set_unlock
                photos_rep["steps_trace"].append({
                    "step": "settings_disable_photos_passcode",
                    "opened": set_unlock.get("opened_photos_settings"),
                    "disabled_ok": set_unlock.get("disabled_ok"),
                    "blocked_by_auth": set_unlock.get("blocked_by_auth"),
                })
                zctl_fn(host, "open", "bundle:com.apple.mobileslideshow", timeout=20)
                _slp(2.5)
                _, _, ocr_rd = _cap("16c-photos-after-settings-unlock.png", run_ocr=True)
                if is_recently_deleted_locked(ocr_rd) and set_unlock.get("disabled_ok"):
                    # Bounce off another sidebar item (e.g. '个人收藏' / '重复项目' / '最近存储') and back to force VC reload
                    bounce = find_ocr_target(
                        ocr_rd,
                        ("个人收藏", "Favorites", "最近存储", "Recently Saved", "视频", "Videos"),
                        x_max=340,
                        y_min=80,
                        y_max=900,
                    )
                    if bounce is not None:
                        _tap(int(bounce["cx"]), int(bounce["cy"]))
                        _slp(1.5)
                    rd_again = find_ocr_target(ocr_rd, ("最近删除", "Recently Deleted"), x_max=340, y_min=80, y_max=920)
                    if rd_again is not None:
                        _tap(int(rd_again["cx"]), int(rd_again["cy"]))
                        _slp(2.2)
                    else:
                        _tap(*rxy)
                        _slp(2.2)
                    _, _, ocr_rd = _cap("16d-recently-deleted-refreshed.png", run_ocr=True)

            photos_rep["recently_deleted_locked"] = is_recently_deleted_locked(ocr_rd)
            photos_rep["recently_deleted_opened"] = (
                find_ocr_target(ocr_rd, ("最近删除", "Recently Deleted", "选择", "Select")) is not None
            )

            # Tap 选择 inside 最近删除
            rd_sel = find_ocr_target(ocr_rd, ("选择", "Select"), x_min=500, y_max=110)
            if rd_sel is not None:
                _tap(int(rd_sel["cx"]), int(rd_sel["cy"]))
                _slp(1.6)
                p_rd_sel, _, ocr_rd_sel = _cap("17-recently-deleted-select.png", run_ocr=True)
                rec_all = find_confirm_action_target(ocr_rd_sel, action="recover", y_min=100, y_max=950)
                if rec_all is None:
                    # Prefer OCR video-duration badges inside the Recently Deleted grid (x >= 340),
                    # falling back to top-left and lower grid cells.
                    rd_badges = [b for b in parse_video_duration_badges(ocr_rd_sel, max_y=860) if int(b.get("cx", 0)) >= 340]
                    if len(rd_badges) >= 2:
                        rb1, rb2 = rd_badges[-1], rd_badges[-2]
                        rp1 = (max(350, int(rb1["cx"]) - 30), max(120, int(rb1["cy"]) - 42))
                        rp2 = (max(350, int(rb2["cx"]) - 30), max(120, int(rb2["cy"]) - 42))
                    else:
                        rp1, rp2 = (400, 260), (520, 260)
                    _tap(*rp1)
                    _slp(0.6)
                    _tap(*rp2)
                    _slp(1.2)
                    p_rd_picked, _, ocr_rd_sel = _cap("17b-recently-deleted-picked.png", run_ocr=True)
                    rec_all = find_confirm_action_target(ocr_rd_sel, action="recover", y_min=100, y_max=950)
                    if rec_all is None and parse_selected_count(ocr_rd_sel) == 0 and ocr_fn is not None:
                        _tap(400, 780)
                        _slp(0.6)
                        _tap(520, 780)
                        _slp(1.2)
                        p_rd_picked, _, ocr_rd_sel = _cap("17c-recently-deleted-picked-retry.png", run_ocr=True)
                        rec_all = find_confirm_action_target(ocr_rd_sel, action="recover", y_min=100, y_max=950)
                    if rec_all is None and ocr_fn is not None:
                        # On iPadOS 18, Recover may sit inside bottom-right '...' action menu after selecting items
                        rd_bot = detect_lit_button_in_diff(
                            p_rd_sel, p_rd_picked, roi_norm=PHOTOS_BOTTOM_BAR_ROI_NORM, prefer_rightmost=True
                        )
                        if rd_bot.get("found"):
                            _tap(int(rd_bot["cx"]), int(rd_bot["cy"]))
                            _slp(1.4)
                            _, _, ocr_rd_menu = _cap("17d-recently-deleted-more-menu.png", run_ocr=True)
                            rec_all = find_confirm_action_target(ocr_rd_menu, action="recover", y_min=100, y_max=950)

                if rec_all is not None:
                    photos_rep["steps_trace"].append({"step": "tap_recover", "xy": [int(rec_all["cx"]), int(rec_all["cy"])], "text": rec_all.get("text")})
                    _tap(int(rec_all["cx"]), int(rec_all["cy"]))
                    _slp(1.6)
                    _, _, ocr_rec_conf = _cap("18-recently-deleted-recover-confirm.png", run_ocr=True)
                    conf_btn = find_confirm_action_target(ocr_rec_conf, action="recover", y_min=100, y_max=950)
                    photos_rep["recover_sheet_seen"] = conf_btn is not None
                    if conf_btn is not None:
                        photos_rep["steps_trace"].append({"step": "confirm_recover", "xy": [int(conf_btn["cx"]), int(conf_btn["cy"])], "text": conf_btn.get("text")})
                        _tap(int(conf_btn["cx"]), int(conf_btn["cy"]))
                        _slp(2.5)
                    _cap("19-recently-deleted-after-recover.png", run_ocr=True)

            # Return to main Photos library (scroll left sidebar back to top if '照片'/'Library' was scrolled out)
            lib_btn = find_ocr_target(ocr_sidebar, ("照片", "Library"), x_max=420, y_min=60, y_max=220)
            if lib_btn is None and ocr_fn is not None:
                _swipe(120, 260, 120, 820, ms=260)
                _slp(1.4)
                _, _, ocr_sb_top = _cap("19b-photos-sidebar-top.png", run_ocr=True)
                lib_btn = find_ocr_target(ocr_sb_top, ("照片", "Library"), x_max=340, y_min=60, y_max=260)
            if lib_btn is not None:
                _tap(int(lib_btn["cx"]), int(lib_btn["cy"]))
                _slp(2.2)
            else:
                zctl_fn(host, "open", "bundle:com.apple.mobileslideshow", timeout=20)
                _slp(2.5)
            _, _, ocr_after_rec = _cap("20-photos-after-recover.png", run_ocr=True)
            count_after_rec = parse_photos_item_count(ocr_after_rec)
            photos_rep["item_count_after_recover"] = count_after_rec
            if count_before is not None and count_after_rec is not None:
                photos_rep["recover_confirmed"] = (
                    photos_rep["delete_confirmed"] and count_after_rec >= count_before
                )
            elif photos_rep["recover_sheet_seen"]:
                photos_rep["recover_confirmed"] = True

            # 5. DU-234 Video thumbnail/preview visual inspection
            vid_badges = parse_video_duration_badges(ocr_after_rec) or video_badges_before
            photos_rep["video_badges_after"] = vid_badges
            if vid_badges:
                # Tap rightmost video badge (newest Front IMX596 recording)
                newest_v = vid_badges[-1]
                _tap(int(newest_v["cx"]), max(100, int(newest_v["cy"]) - 36))
                _slp(2.5)
                _cap("21-photos-video-front-preview.png")
                if len(vid_badges) >= 2:
                    # Swipe left-to-right to inspect preceding item (Rear 1x recording)
                    _swipe(220, 480, 860, 480, ms=220)
                    _slp(2.0)
                    _cap("22-photos-video-rear-preview.png")

    rep["photos"] = photos_rep

    # 6. Return Home, run health, dump klog, run klog-doctor
    zctl_fn(host, "key", "home", timeout=15)
    _slp(2.5)
    _cap("23-final-home.png")

    hl = zctl_fn(host, "health", timeout=25)
    health_text = (getattr(hl, "stdout", "") or "").strip()
    health_rc = int(getattr(hl, "returncode", 1))
    rep["health"] = health_text
    rep["health_rc"] = health_rc

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=40)
    klog_text = getattr(klog_p, "stdout", "") or ""
    (out_dir / "klog-cam-burst-photos.txt").write_text(klog_text, encoding="utf-8", errors="replace")
    rep["klog_bytes"] = len(klog_text)

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="phase73-v59-cam-burst-photos",
        strict_compositor_stall=strict_compositor_stall,
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)
    rep["klog_doctor"] = {
        "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
        "redlines": doctor_rep.get("redlines"),
    }

    klog_stats = analyze_cam_burst_klog(klog_text)
    rep["cam_burst_klog"] = klog_stats
    rep["strict_compositor_stall"] = bool(strict_compositor_stall)
    rep.update(_derive_wave_telemetry(klog_text, doctor_report=doctor_rep, doctor_mod=doctor_mod))
    rep["cam_burst_verdict"] = evaluate_cam_burst_verdict(
        klog_stats=klog_stats,
        thumb_updated=thumb_updated,
        photos_report=photos_rep,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        strict_compositor_stall=strict_compositor_stall,
    )
    return host, rep


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase71-v59-default-silent/pong-xnu-initial.img"
    default_out = src / "work/ipa-compat-1210/wave-phase73-v59-cam-burst-photos"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img))
    ap.add_argument("--out", default=str(default_out))
    ap.add_argument("--stock-boot", default=str(default_stock))
    ap.add_argument("--rec-duration-s", type=float, default=3.5)
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--no-ocr", action="store_true", help="Disable macOS Vision OCR helper")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--strict-compositor-stall",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="BLOCK when a Phase 98G backboardd compositor stall is detected (default: on; --no-strict-compositor-stall observes only)",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    src = DEFAULT_SRC
    args = build_parser(src).parse_args(argv)

    img = Path(args.image)
    out_dir = Path(args.out)
    stock_boot = Path(args.stock_boot)

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    os.environ["PATH"] = env["PATH"]

    if args.dry_run:
        if not img.is_file():
            raise SystemExit(f"missing image: {img}")
        pf = _default_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "daily",
                "--require-silent-bootargs",
                "--image",
                str(img),
                "--dry-run",
            ],
            env=env,
            timeout=30,
        )
        if pf.returncode != 0:
            raise SystemExit(f"preflight failed rc={pf.returncode}: {pf.stdout}\n{pf.stderr}")
        print(
            f"DRY_RUN OK: phase73-cam-burst-photos (DU-173 10x + DU-234 dual-track, rec={args.rec_duration_s:.1f}s) "
            f"image={img.name} out={out_dir} strict_compositor_stall={bool(args.strict_compositor_stall)}"
        )
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "started_at": now_cst(),
        "img": str(img),
        "out": str(out_dir),
        "strict_compositor_stall": bool(args.strict_compositor_stall),
    }
    zctl_mod = _load_sibling_module("zctl.py")
    ocr_helper = VisionOcrHelper(out_dir, enabled=not args.no_ocr)
    host: str | None = None
    booted_ios = False

    def _zctl(h: str, *zargs: str, timeout: float = 30.0):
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

    try:
        if not img.is_file():
            raise RuntimeError(f"missing image: {img}")
        if not stock_boot.is_file():
            raise RuntimeError(f"missing stock boot: {stock_boot}")

        pf = _default_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "daily",
                "--require-silent-bootargs",
                "--image",
                str(img),
                "--dry-run",
            ],
            env=env,
            timeout=30,
        )
        summary["preflight_rc"] = pf.returncode
        if pf.returncode != 0:
            raise RuntimeError(f"preflight FAILED rc={pf.returncode}: {(pf.stdout + pf.stderr)[-400:]}")

        # Precompile macOS Vision OCR helper BEFORE touching the phone
        ocr_ready = ocr_helper.prepare()
        summary["vision_ocr_ready"] = ocr_ready
        if ocr_helper.compile_error:
            summary["vision_ocr_error"] = ocr_helper.compile_error
        print(f"[ocr] ready={ocr_ready}", flush=True)

        # Cooldown & thermal gate via read-only LAN :8090 BEFORE touching ADB/USB
        st = _default_run_cmd(
            [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
            env=env,
            timeout=15,
        )
        summary["pre_android_status"] = st.stdout.strip()
        if st.returncode != 0 or not st.stdout.strip():
            raise RuntimeError(f"lan-rescue status failed rc={st.returncode}: {st.stderr.strip()}")
        st_j = json.loads(st.stdout)
        st_obj = st_j.get("status") or {}
        uptime_s = int(st_obj.get("uptime_s", 0))
        batt_temp_c = float(st_obj.get("batt_temp_dc", 0)) / 10.0 if st_obj.get("batt_temp_dc") is not None else None
        if uptime_s < args.min_cooldown_s:
            raise RuntimeError(f"Cooldown violation: uptime_s={uptime_s} < {args.min_cooldown_s}s")
        if batt_temp_c is not None and batt_temp_c > args.max_batt_temp_c:
            raise RuntimeError(f"Battery temp violation: {batt_temp_c:.1f}C > {args.max_batt_temp_c:.1f}C")

        _default_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15)

        ua = _default_run_cmd(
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
        summary["usb_attach_rc"] = ua.returncode
        summary["usb_attach_out"] = (ua.stdout + ua.stderr).strip()
        print("[usb-attach]", ua.returncode, summary["usb_attach_out"], flush=True)
        if ua.returncode != 0:
            # Hard-stop with zero blind retries on NO_FASTBOOT
            return 1

        fb = _default_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45)
        summary["fastboot_boot"] = (fb.stdout + fb.stderr).strip()
        if fb.returncode != 0:
            raise RuntimeError(f"fastboot boot failed rc={fb.returncode}: {summary['fastboot_boot']}")
        booted_ios = True
        print("[fastboot boot]", summary["fastboot_boot"], flush=True)

        host = _discover(130.0)
        summary["debugd_host"] = host
        print("[debugd]", host, flush=True)
        time.sleep(4.0)

        host, session_rep = run_cam_burst_photos_session(
            host=host,
            out_dir=out_dir,
            zctl_fn=_zctl,
            ocr_fn=(ocr_helper if ocr_ready else None),
            rec_duration_s=args.rec_duration_s,
            strict_compositor_stall=args.strict_compositor_stall,
        )
        summary.update(session_rep)
        print("[cam_burst_verdict]", json.dumps(summary.get("cam_burst_verdict"), ensure_ascii=False), flush=True)
    except Exception as exc:
        summary["error"] = repr(exc)
        print("[error]", summary["error"], flush=True)
    finally:
        ocr_helper.cleanup()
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
    verdict = summary.get("cam_burst_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
