#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-29 100%-silent Photos.app interactive & editing single-wave verification runner.

Exercises `com.apple.mobileslideshow` (`Photos.app`) in one bounded unattended silent boot
(`pong_autoreset=<60..3600>`, `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, `zizhan_debugd=1`,
no `zizhan_audio_attended=1`):
  1. Step 1: Photos library grid rapid vertical scroll (down/up stress).
  2. Step 2: Open a single photo, double-tap zoom in, pan, and double-tap restore to 1x.
  3. Step 3: Enter Edit mode, crop + 90-degree rotate, and save edits.
  4. Step 4: Duplicate/delete a test copy and recover it from Recently Deleted (`最近删除`).
  5. Step 5: Verify every screenshot (`mean_luma` / `nonblack_ratio`), run `zizhan-klog-doctor.py`
     (`0/13` redlines + `gpu_bo_pool fell_back=0`), run `zizhan-crash-triage.py` (`blocking=0`),
     atomically write `summary.json`, and cleanly return to stock Android.

Enforces `scripts/zizhan_boot_guards.py` unattended silence preflight, LAN `:8090` cooldown &
thermal checks, and single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline (immediate `summary.json`
write and exit on `NO_FASTBOOT`, zero blind retries).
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
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
EDIT_MODE_MIN_MEAN_ABS_DIFF = 0.8
MIN_REDLINE_CATEGORIES = 13

# Fallback coordinates in `--scale 2` (1080x958) raw inner display space under wori=4
# (90 deg CCW upright unfolded panel: +x = visual down, -x = visual up, +y = visual left, -y = visual right).
# Measured directly against live 22H374 Photos.app captures (15 shots across R0 & R1):
#   - 00-photos-launch.png: bright grid tiles at x=[543..647], y=[213..424]; sidebar=(40,918), select=(39,89).
#   - 02a/02b single photo: bottom bar x=1024 -> trash=(1023,336), edit=(1025,428) [sliders y=418..439],
#     info=(1024,478) [solid blue circle y=468..489 when open], favorite=(1024,528), share=(1024,620);
#     top bar x=43 -> more=(43,21), back=(43,936);
#     Info popover close 'x' circle (when popover open): center=(96,50) [x=82..110, y=36..65].
PHOTOS_GRID_CELL_FALLBACK = (595, 370)
GRID_SCROLL_SWIPE = (820, 320, 220, 320)
GRID_SCROLL_RETURN_SWIPE = (220, 320, 820, 320)
PHOTOS_CENTER_FALLBACK = (540, 480)
PHOTOS_INFO_CLOSE_FALLBACK = (96, 50)
PHOTOS_BTN_INFO_FALLBACK = (1024, 478)
PHOTOS_BTN_EDIT_FALLBACK = (1025, 428)
PHOTOS_BTN_CROP_FALLBACK = (992, 368)
PHOTOS_BTN_ROTATE_FALLBACK = (48, 855)
PHOTOS_BTN_DONE_FALLBACK = (48, 56)
PHOTOS_BTN_MORE_FALLBACK = (43, 21)
PHOTOS_BTN_TRASH_FALLBACK = (1023, 336)
PHOTOS_BTN_DEL_CONFIRM_FALLBACK = (920, 336)
PHOTOS_BTN_BACK_FALLBACK = (43, 936)
PHOTOS_BTN_SIDEBAR_FALLBACK = (40, 918)
PHOTOS_RD_FALLBACK = (780, 820)
PHOTOS_BTN_SELECT_FALLBACK = (39, 89)
PHOTOS_RD_CELL_FALLBACK = (220, 840)
PHOTOS_RECOVER_FALLBACK = (1024, 90)
RE_VIDEO_DURATION_OCR = re.compile(r"^(?:\d{1,2}:\d{2}|[tT]\d:\d)$")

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
    mod_name = "zizhan_photos_edit_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_photos_edit_boot_guards")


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


def analyze_png(path: Path, *, luma_thresh: int = 12, min_luma: float = 2.0) -> dict[str, Any]:
    """Validate PNG readability, dimensions, `mean_luma`, `nonblack_ratio`, and dark-UI glyphs."""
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
    bright_80 = 0
    max_luma = 0.0
    luma_sum = 0.0
    for y in range(0, h, step_y):
        row_base = y * w * 3
        for x in range(0, w, step_x):
            off = row_base + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            luma_sum += luma
            if luma > max_luma:
                max_luma = luma
            if luma >= 80.0:
                bright_80 += 1
            if r >= luma_thresh or g >= luma_thresh or b >= luma_thresh:
                nonblack += 1
            total += 1
    nonblack_ratio = (nonblack / total) if total > 0 else 0.0
    mean_luma = (luma_sum / total) if total > 0 else 0.0
    bright_80_ratio = (bright_80 / total) if total > 0 else 0.0
    bright_80_est_px = bright_80 * step_x * step_y
    min_bright_px = min(400, max(16, int(round(w * h * 0.002))))
    dark_ui_nonblack = (
        max_luma >= 180.0
        and bright_80_ratio >= 0.0008
        and bright_80_est_px >= min_bright_px
    )
    is_nonblack = (nonblack_ratio >= 0.01 and mean_luma >= min_luma) or dark_ui_nonblack
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "dark_ui_nonblack": bool(dark_ui_nonblack),
        "bytes": size,
        "width": w,
        "height": h,
        "mean_luma": round(mean_luma, 3),
        "max_luma": round(max_luma, 1),
        "nonblack_ratio": round(nonblack_ratio, 4),
        "bright_80_ratio": round(bright_80_ratio, 5),
        "bright_80_est_px": int(bright_80_est_px),
        "sha256": sha[:16],
    }


def compare_png_diff(path_a: Path, path_b: Path, *, diff_thresh: int = 8) -> dict[str, Any]:
    """Compute sampled mean absolute RGB diff between two PNG screenshots."""
    try:
        wa, ha, rgba = decode_png_rgb(path_a)
        wb, hb, rgbb = decode_png_rgb(path_b)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "mean_abs_diff": 0.0, "changed_ratio": 0.0}
    if wa != wb or ha != hb:
        return {"ok": False, "error": f"size_mismatch:{wa}x{ha}_vs_{wb}x{hb}", "mean_abs_diff": 0.0, "changed_ratio": 0.0}
    step_x = max(1, wa // 160)
    step_y = max(1, ha // 160)
    total = 0
    changed = 0
    diff_sum = 0.0
    for y in range(0, ha, step_y):
        row_base = y * wa * 3
        for x in range(0, wa, step_x):
            off = row_base + x * 3
            d = (
                abs(rgba[off] - rgbb[off])
                + abs(rgba[off + 1] - rgbb[off + 1])
                + abs(rgba[off + 2] - rgbb[off + 2])
            ) / 3.0
            diff_sum += d
            total += 1
            if d >= diff_thresh:
                changed += 1
    return {
        "ok": True,
        "mean_abs_diff": round(diff_sum / max(1, total), 3),
        "changed_ratio": round(changed / max(1, total), 4),
    }


class VisionOcrHelper:
    """Optional pre-compiled macOS Vision OCR helper (disabled off-macOS or when --no-ocr)."""

    def __init__(self, work_dir: Path, *, enabled: bool = True) -> None:
        self.work_dir = work_dir
        self.enabled = enabled and (sys.platform == "darwin") and (shutil.which("swiftc") is not None)
        self.bin_path: Path | None = None
        self.compile_error: str | None = None

    def prepare(self) -> bool:
        if not self.enabled:
            return False
        self.work_dir.mkdir(parents=True, exist_ok=True)
        src = self.work_dir / ".vision_ocr_photos_edit.swift"
        out = self.work_dir / ".vision_ocr_photos_edit"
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


def pick_bright_photo_grid_cell(
    png_path: Path,
    *,
    ocr_items: list[dict[str, Any]] | None = None,
    fallback: tuple[int, int] = PHOTOS_GRID_CELL_FALLBACK,
    min_mean_luma: float = 35.0,
    min_nonblack_ratio: float = 0.40,
    max_cy_ratio: float | None = 0.62,
) -> dict[str, Any]:
    """Deterministically pick a bright, high-contrast still-photo cell in the Photos grid.

    Scans the left-side photo grid region (`x in [0.09*w .. 0.598*w]`, `y in [0.02*h .. 0.98*h]`,
    constrained by default to `cy <= int(h * 0.62)` to avoid Featured/Collections/sidebar cards)
    of a `wori=4` (`1080x958`) screenshot using stdlib PNG decoding only. Excludes dark-room
    captures (`mean_luma < 35`), mostly-black tiles with text badges, flat blue UI pills, and
    video thumbnails (when OCR reports a duration badge like `0:04`). Falls back cleanly to
    `fallback` if the entire grid is dark or unreadable.
    """
    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception as exc:
        return {
            "found": False,
            "xy": [int(fallback[0]), int(fallback[1])],
            "cx": int(fallback[0]),
            "cy": int(fallback[1]),
            "mean_luma": 0.0,
            "contrast": 0.0,
            "nonblack_ratio": 0.0,
            "candidates": 0,
            "error": str(exc),
        }

    roi_x0 = max(0, int(round(w * 0.09)))
    roi_x1 = min(w, int(round(w * 0.598)))
    roi_y0 = max(0, int(round(h * 0.02)))
    roi_y1 = min(h, int(round(h * 0.98)))
    roi_w = max(1, roi_x1 - roi_x0)
    roi_h = max(1, roi_y1 - roi_y0)

    cell_w = max(8, min(72, roi_w // 4))
    cell_h = max(8, min(72, roi_h // 4))
    step_x = max(4, cell_w // 2)
    step_y = max(4, cell_h // 2)

    scale_x = w / 1080.0
    scale_y = h / 958.0
    video_boxes: list[tuple[int, int, int, int]] = []
    for it in ocr_items or ():
        txt = str(it.get("text", "")).strip()
        if RE_VIDEO_DURATION_OCR.match(txt):
            vx = int(it.get("cx", -1))
            vy = int(it.get("cy", -1))
            if vx >= 0 and vy >= 0:
                video_boxes.append(
                    (
                        int(round(vx - 105 * scale_x)),
                        int(round(vy - 105 * scale_y)),
                        int(round(vx + 25 * scale_x)),
                        int(round(vy + 105 * scale_y)),
                    )
                )

    xs = list(range(roi_x0, max(roi_x0 + 1, roi_x1 - cell_w + 1), step_x))
    last_x = roi_x1 - cell_w
    if last_x >= roi_x0 and (not xs or xs[-1] != last_x):
        xs.append(last_x)
    ys = list(range(roi_y0, max(roi_y0 + 1, roi_y1 - cell_h + 1), step_y))
    last_y = roi_y1 - cell_h
    if last_y >= roi_y0 and (not ys or ys[-1] != last_y):
        ys.append(last_y)

    max_cy = int(h * max_cy_ratio) if max_cy_ratio is not None else None
    px_sx = max(1, cell_w // 18)
    px_sy = max(1, cell_h // 18)
    best_solid: tuple[float, float, float, float, int, int, list[int]] | None = None
    best_any: tuple[float, float, float, float, int, int, list[int]] | None = None
    candidates = 0

    for y0 in ys:
        y1 = min(h, y0 + cell_h)
        cy = (y0 + y1) // 2
        if max_cy is not None and cy > max_cy:
            continue
        for x0 in xs:
            x1 = min(w, x0 + cell_w)
            cx = (x0 + x1) // 2
            if any(vx0 <= cx <= vx1 and vy0 <= cy <= vy1 for vx0, vy0, vx1, vy1 in video_boxes):
                continue
            n = 0
            luma_sum = 0.0
            luma_sq = 0.0
            nb = 0
            blue_ui = 0
            for y in range(y0, y1, px_sy):
                row_base = y * w * 3
                for x in range(x0, x1, px_sx):
                    off = row_base + x * 3
                    r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
                    lu = 0.299 * r + 0.587 * g + 0.114 * b
                    luma_sum += lu
                    luma_sq += lu * lu
                    if lu >= 18.0:
                        nb += 1
                    if b >= 140 and b >= r + 50:
                        blue_ui += 1
                    n += 1
            if n == 0:
                continue
            mean_l = luma_sum / n
            contrast = max(0.0, (luma_sq / n) - (mean_l * mean_l)) ** 0.5
            nb_ratio = nb / n
            blue_ratio = blue_ui / n
            if mean_l < min_mean_luma or nb_ratio < min_nonblack_ratio or blue_ratio >= 0.65:
                continue
            candidates += 1
            score = contrast * nb_ratio + 0.25 * min(mean_l, 200.0)
            rec = (score, contrast, mean_l, nb_ratio, cx, cy, [x0, y0, x1, y1])
            if nb_ratio >= 0.80 and (best_solid is None or rec > best_solid):
                best_solid = rec
            if best_any is None or rec > best_any:
                best_any = rec

    winner = best_solid or best_any
    if winner is None:
        return {
            "found": False,
            "xy": [int(fallback[0]), int(fallback[1])],
            "cx": int(fallback[0]),
            "cy": int(fallback[1]),
            "mean_luma": 0.0,
            "contrast": 0.0,
            "nonblack_ratio": 0.0,
            "candidates": 0,
        }
    return {
        "found": True,
        "xy": [winner[4], winner[5]],
        "cx": winner[4],
        "cy": winner[5],
        "score": round(winner[0], 2),
        "contrast": round(winner[1], 2),
        "mean_luma": round(winner[2], 2),
        "nonblack_ratio": round(winner[3], 4),
        "box": winner[6],
        "candidates": candidates,
    }


def _scan_strip_clusters_y(
    rgb: bytes,
    w: int,
    h: int,
    x0: int,
    x1: int,
    y0: int,
    y1: int,
    predicate: Callable[[int, int, int], bool],
    *,
    min_px: int,
    max_gap: int,
) -> list[dict[str, Any]]:
    clusters: list[dict[str, Any]] = []
    cur_pts: list[tuple[int, int]] = []
    gap = 0
    for y in range(max(0, y0), min(h, y1)):
        row_base = y * w * 3
        row_hit = False
        for x in range(max(0, x0), min(w, x1)):
            off = row_base + x * 3
            if predicate(rgb[off], rgb[off + 1], rgb[off + 2]):
                cur_pts.append((x, y))
                row_hit = True
        if row_hit:
            gap = 0
        elif cur_pts:
            gap += 1
            if gap > max_gap:
                if len(cur_pts) >= min_px:
                    xs = [p[0] for p in cur_pts]
                    ys = [p[1] for p in cur_pts]
                    clusters.append(
                        {
                            "px": len(cur_pts),
                            "cx": (min(xs) + max(xs)) // 2,
                            "cy": (min(ys) + max(ys)) // 2,
                            "bbox": [min(xs), min(ys), max(xs), max(ys)],
                        }
                    )
                cur_pts = []
                gap = 0
    if len(cur_pts) >= min_px:
        xs = [p[0] for p in cur_pts]
        ys = [p[1] for p in cur_pts]
        clusters.append(
            {
                "px": len(cur_pts),
                "cx": (min(xs) + max(xs)) // 2,
                "cy": (min(ys) + max(ys)) // 2,
                "bbox": [min(xs), min(ys), max(xs), max(ys)],
            }
        )
    return clusters


def find_photo_single_bottom_controls(png_path: Path) -> dict[str, Any]:
    """Locate single-photo bottom capsule controls (trash/edit/info/favorite/share) in wori=4.

    Scans the dark bottom control strip (`x in [0.922*w .. 0.976*w]`, strictly below the
    filmstrip and above the Home indicator) for iOS system-blue icon clusters. The central
    3-icon pill always groups `(edit, info, favorite)` in ascending `y` with spacing ~50 px,
    flanked by `trash` (smaller `y`) and `share` (larger `y`).
    """
    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception:
        return {}
    if w < 120 or h < 120:
        return {}
    scale = h / 958.0
    x0 = int(round(w * 0.922))
    x1 = int(round(w * 0.976))
    y0 = int(round(h * 0.28))
    y1 = int(round(h * 0.72))
    clusters = _scan_strip_clusters_y(
        rgb,
        w,
        h,
        x0,
        x1,
        y0,
        y1,
        lambda r, _g, b: b >= 120 and b >= r + 40,
        min_px=max(8, int(round(25 * scale * scale))),
        max_gap=max(2, int(round(6 * scale))),
    )
    out: dict[str, Any] = {"clusters": clusters}
    d_min = max(8, int(round(30 * scale)))
    d_max = max(16, int(round(75 * scale)))
    d_tol = max(4, int(round(20 * scale)))
    outer_min = max(14, int(round(60 * scale)))

    triplet: tuple[int, int, int] | None = None
    for i in range(len(clusters) - 2):
        d1 = clusters[i + 1]["cy"] - clusters[i]["cy"]
        d2 = clusters[i + 2]["cy"] - clusters[i + 1]["cy"]
        if d_min <= d1 <= d_max and d_min <= d2 <= d_max and abs(d1 - d2) <= d_tol:
            triplet = (i, i + 1, i + 2)
            break
    if triplet is not None:
        i0, i1, i2 = triplet
        out["edit"] = (int(clusters[i0]["cx"]), int(clusters[i0]["cy"]))
        out["info"] = (int(clusters[i1]["cx"]), int(clusters[i1]["cy"]))
        out["favorite"] = (int(clusters[i2]["cx"]), int(clusters[i2]["cy"]))
        out["edit_px"] = int(clusters[i0]["px"])
        out["info_px"] = int(clusters[i1]["px"])
        out["favorite_px"] = int(clusters[i2]["px"])
        if i0 > 0 and (clusters[i0]["cy"] - clusters[i0 - 1]["cy"]) >= outer_min:
            out["trash"] = (int(clusters[i0 - 1]["cx"]), int(clusters[i0 - 1]["cy"]))
        if i2 + 1 < len(clusters) and (clusters[i2 + 1]["cy"] - clusters[i2]["cy"]) >= outer_min:
            out["share"] = (int(clusters[i2 + 1]["cx"]), int(clusters[i2 + 1]["cy"]))
    return out


def detect_photo_info_popover(
    png_path: Path,
    *,
    ocr_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect whether the Photos.app Info (`信息`) popover is open and locate its close/toggle controls.

    Uses three complementary signals:
      1. OCR items in the top-left popover area (`x <= 480, y <= 480`) matching `信息` / `添加说明` /
         `无相机信息` / `无镜头信息` / `Add a Caption`.
      2. Pixel detection of the dark-gray popover card + light-gray circular close (`x`) button
         near `(96, 50)` in `1080x958` `wori=4` space.
      3. Solid-blue highlighted bottom-bar `i` (`info`) button at `(1024, 478)` (filled blue disc
         `px >= 250` and high center blue fill compared to outlined neighbor icons).
    """
    reasons: list[str] = []
    close_xy: tuple[int, int] | None = None
    info_btn_xy: tuple[int, int] | None = None

    info_ocr_keywords = ("信息", "添加说明", "无相机信息", "无镜头信息", "Add a Caption")
    if ocr_items:
        hit = find_ocr_target(
            ocr_items,
            info_ocr_keywords,
            x_min=0,
            x_max=480,
            y_min=0,
            y_max=480,
        )
        if hit is not None:
            reasons.append(f"ocr:{str(hit.get('text', '')).strip()}")

    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception:
        return {
            "open": bool(reasons),
            "reasons": reasons,
            "close_xy": PHOTOS_INFO_CLOSE_FALLBACK if reasons else None,
            "info_btn_xy": None,
        }

    if w >= 240 and h >= 240:
        scale_x = w / 1080.0
        scale_y = h / 958.0
        scale = min(scale_x, scale_y)

        # Signal 2: Dark-gray Info popover card in top-left + circular 'x' close icon near (96, 50)
        card_total = 0
        card_gray = 0
        out_total = 0
        out_dark = 0
        cx0, cx1 = int(round(w * 0.045)), int(round(w * 0.36))
        cy0, cy1 = int(round(h * 0.025)), int(round(h * 0.40))
        step = max(2, int(round(8 * scale)))
        for y in range(cy0, cy1, step):
            row_base = y * w * 3
            for x in range(cx0, cx1, step):
                off = row_base + x * 3
                r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
                if 16 <= r <= 58 and 16 <= g <= 58 and 16 <= b <= 62 and (max(r, g, b) - min(r, g, b)) <= 12:
                    card_gray += 1
                card_total += 1
        ox0, ox1 = int(round(w * 0.45)), int(round(w * 0.85))
        for y in range(cy0, cy1, step):
            row_base = y * w * 3
            for x in range(ox0, ox1, step):
                off = row_base + x * 3
                r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
                if r <= 12 and g <= 12 and b <= 12:
                    out_dark += 1
                out_total += 1
        card_gray_ratio = card_gray / max(1, card_total)
        out_dark_ratio = out_dark / max(1, out_total)
        # Also verify the 'x' close button bright pixels inside x=[0.055..0.125]*w, y=[0.025..0.095]*h
        bx0, bx1 = int(round(w * 0.055)), int(round(w * 0.125))
        by0, by1 = int(round(h * 0.025)), int(round(h * 0.095))
        x_pts: list[tuple[int, int]] = []
        ring_pts = 0
        for y in range(by0, by1):
            row_base = y * w * 3
            for x in range(bx0, bx1):
                off = row_base + x * 3
                r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
                if r >= 100 and g >= 100 and b >= 100 and abs(r - b) <= 20:
                    x_pts.append((x, y))
                elif 42 <= r <= 95 and 42 <= g <= 95 and 42 <= b <= 98 and abs(r - b) <= 15:
                    ring_pts += 1
        min_x_px = max(6, int(round(18 * scale * scale)))
        min_ring_px = max(20, int(round(140 * scale * scale)))
        if (
            card_gray_ratio >= 0.45
            and (out_dark_ratio >= 0.35 or bool(reasons))
            and len(x_pts) >= min_x_px
            and ring_pts >= min_ring_px
        ):
            xs = [p[0] for p in x_pts]
            ys = [p[1] for p in x_pts]
            span_x = max(xs) - min(xs)
            span_y = max(ys) - min(ys)
            if span_x <= int(round(36 * scale_x)) and span_y <= int(round(36 * scale_y)):
                close_xy = ((min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2)
                reasons.append("pixel_info_close_x")

        # Signal 3: Bottom-bar `info` (i) solid-blue active highlight
        bot = find_photo_single_bottom_controls(png_path)
        if bot.get("info"):
            ix, iy = int(bot["info"][0]), int(bot["info"][1])
            info_px = int(bot.get("info_px", 0))
            neighbor_px = max(1, int(bot.get("edit_px", 0)), int(bot.get("favorite_px", 0)))
            rad = max(2, int(round(4 * scale)))
            b_sum = 0
            r_sum = 0
            cnt = 0
            for y in range(max(0, iy - rad), min(h, iy + rad + 1)):
                row_base = y * w * 3
                for x in range(max(0, ix - rad), min(w, ix + rad + 1)):
                    off = row_base + x * 3
                    r_sum += rgb[off]
                    b_sum += rgb[off + 2]
                    cnt += 1
            mean_b = b_sum / max(1, cnt)
            mean_r = r_sum / max(1, cnt)
            min_filled_px = max(30, int(round(250 * scale * scale)))
            if info_px >= min_filled_px and info_px >= int(neighbor_px * 1.5) and mean_b >= 150.0 and (mean_b - mean_r) >= 90.0:
                info_btn_xy = (ix, iy)
                reasons.append("pixel_info_btn_active_blue")

    is_open = bool(reasons)
    if is_open and close_xy is None:
        close_xy = PHOTOS_INFO_CLOSE_FALLBACK
    return {
        "open": is_open,
        "reasons": reasons,
        "close_xy": close_xy,
        "info_btn_xy": info_btn_xy,
    }


def find_photo_single_top_controls(png_path: Path) -> dict[str, tuple[int, int]]:
    """Locate single-photo top bar blue controls (`more` at top-right, `back` at top-left) in wori=4."""
    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception:
        return {}
    if w < 120 or h < 120:
        return {}
    scale = h / 958.0
    x0 = int(round(w * 0.020))
    x1 = int(round(w * 0.068))
    out: dict[str, tuple[int, int]] = {}
    more_cl = _scan_strip_clusters_y(
        rgb,
        w,
        h,
        x0,
        x1,
        int(round(h * 0.005)),
        int(round(h * 0.065)),
        lambda r, _g, b: b >= 120 and b >= r + 40,
        min_px=max(8, int(round(18 * scale * scale))),
        max_gap=max(4, int(round(12 * scale))),
    )
    if more_cl:
        best = max(more_cl, key=lambda c: c["px"])
        out["more"] = (int(best["cx"]), int(best["cy"]))
    back_cl = _scan_strip_clusters_y(
        rgb,
        w,
        h,
        x0,
        x1,
        int(round(h * 0.935)),
        int(round(h * 0.995)),
        lambda r, _g, b: b >= 120 and b >= r + 40,
        min_px=max(8, int(round(20 * scale * scale))),
        max_gap=max(2, int(round(8 * scale))),
    )
    if back_cl:
        best = max(back_cl, key=lambda c: c["px"])
        out["back"] = (int(best["cx"]), int(best["cy"]))
    return out


def find_photo_edit_crop_control(png_path: Path) -> tuple[int, int] | None:
    """Locate the Crop mode tab icon in iPadOS 18 Edit mode (`wori=4`) via pixel clustering.

    Handles both portrait bottom-bar mode strip (`Adjust / Filters / Crop` along `y`, picking
    smallest `y` = visual right-most tab) and regular-width left rail (`x` stack along visual
    left `y > 0.88*h`, picking largest `x` = visual bottom-most tab).
    """
    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception:
        return None
    if w < 120 or h < 120:
        return None
    scale = h / 958.0
    min_px = max(10, int(round(30 * scale * scale)))
    max_gap = max(3, int(round(8 * scale)))
    # 1. Visual bottom bar (wori=4 portrait edit layout)
    bot_cl = _scan_strip_clusters_y(
        rgb,
        w,
        h,
        int(round(w * 0.89)),
        int(round(w * 0.97)),
        int(round(h * 0.25)),
        int(round(h * 0.75)),
        lambda r, g, b: (0.299 * r + 0.587 * g + 0.114 * b) >= 145.0,
        min_px=min_px,
        max_gap=max_gap,
    )
    if len(bot_cl) >= 3:
        d_min = max(12, int(round(45 * scale)))
        d_max = max(30, int(round(180 * scale)))
        for i in range(len(bot_cl) - 2):
            d1 = bot_cl[i + 1]["cy"] - bot_cl[i]["cy"]
            d2 = bot_cl[i + 2]["cy"] - bot_cl[i + 1]["cy"]
            if d_min <= d1 <= d_max and d_min <= d2 <= d_max and abs(d1 - d2) <= int(round(45 * scale)):
                return (int(bot_cl[i]["cx"]), int(bot_cl[i]["cy"]))
    # 2. Visual left rail (wori=4 regular-width edit layout: Adjust / Filters / Crop stacked along +x)
    rail_x0 = int(round(w * 0.25))
    rail_x1 = int(round(w * 0.75))
    rail_y0 = int(round(h * 0.88))
    rail_y1 = int(round(h * 0.975))
    rail_cl: list[dict[str, Any]] = []
    cur_pts: list[tuple[int, int]] = []
    gap = 0
    for x in range(max(0, rail_x0), min(w, rail_x1)):
        col_hit = False
        for y in range(max(0, rail_y0), min(h, rail_y1)):
            off = (y * w + x) * 3
            lu = 0.299 * rgb[off] + 0.587 * rgb[off + 1] + 0.114 * rgb[off + 2]
            if lu >= 145.0:
                cur_pts.append((x, y))
                col_hit = True
        if col_hit:
            gap = 0
        elif cur_pts:
            gap += 1
            if gap > max_gap:
                if len(cur_pts) >= min_px:
                    xs_p = [p[0] for p in cur_pts]
                    ys_p = [p[1] for p in cur_pts]
                    rail_cl.append({"cx": (min(xs_p) + max(xs_p)) // 2, "cy": (min(ys_p) + max(ys_p)) // 2})
                cur_pts = []
                gap = 0
    if len(cur_pts) >= min_px:
        xs_p = [p[0] for p in cur_pts]
        ys_p = [p[1] for p in cur_pts]
        rail_cl.append({"cx": (min(xs_p) + max(xs_p)) // 2, "cy": (min(ys_p) + max(ys_p)) // 2})
    if len(rail_cl) >= 3:
        scale_x = w / 1080.0
        d_min_x = max(12, int(round(45 * scale_x)))
        d_max_x = max(30, int(round(180 * scale_x)))
        for i in range(len(rail_cl) - 2):
            d1 = rail_cl[i + 1]["cx"] - rail_cl[i]["cx"]
            d2 = rail_cl[i + 2]["cx"] - rail_cl[i + 1]["cx"]
            if d_min_x <= d1 <= d_max_x and d_min_x <= d2 <= d_max_x and abs(d1 - d2) <= int(round(45 * scale_x)):
                return (int(rail_cl[i + 2]["cx"]), int(rail_cl[i + 2]["cy"]))
    return None


def find_photo_edit_rotate_control(png_path: Path) -> tuple[int, int] | None:
    """Locate the 90-degree Rotate icon in visual top-left of Crop mode (`wori=4`)."""
    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception:
        return None
    if w < 120 or h < 120:
        return None
    scale = h / 958.0
    clusters = _scan_strip_clusters_y(
        rgb,
        w,
        h,
        int(round(w * 0.022)),
        int(round(w * 0.082)),
        int(round(h * 0.72)),
        int(round(h * 0.96)),
        lambda r, g, b: (0.299 * r + 0.587 * g + 0.114 * b) >= 150.0,
        min_px=max(8, int(round(20 * scale * scale))),
        max_gap=max(2, int(round(7 * scale))),
    )
    # Visual left-to-right is descending `y`: Flip is largest `y`, Rotate 90 deg is 2nd largest `y`.
    if len(clusters) >= 2:
        by_left = sorted(clusters, key=lambda c: c["cy"], reverse=True)
        return (int(by_left[1]["cx"]), int(by_left[1]["cy"]))
    return None


def find_yellow_done_button(png_path: Path) -> tuple[int, int] | None:
    """Locate the yellow `完成` / `Done` pill button in Edit mode (`wori=4` top-right or bottom-right)."""
    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception:
        return None
    if w < 120 or h < 120:
        return None
    scale = h / 958.0
    min_px = max(12, int(round(60 * scale * scale)))
    max_gap = max(3, int(round(8 * scale)))
    is_yellow = lambda r, g, b: r >= 200 and g >= 145 and b <= 90 and (r - b) >= 110
    best: dict[str, Any] | None = None
    for x0_f, x1_f in ((0.015, 0.095), (0.90, 0.98)):
        cl = _scan_strip_clusters_y(
            rgb,
            w,
            h,
            int(round(w * x0_f)),
            int(round(w * x1_f)),
            int(round(h * 0.008)),
            int(round(h * 0.22)),
            is_yellow,
            min_px=min_px,
            max_gap=max_gap,
        )
        for c in cl:
            if best is None or c["px"] > best["px"]:
                best = c
    if best is None:
        return None
    return (int(best["cx"]), int(best["cy"]))


def detect_recently_deleted_unlock_button(
    png_path: Path,
    *,
    max_page_mean_luma: float = 25.0,
    min_blue_px: int | None = None,
) -> dict[str, Any]:
    """Detect iPadOS 18 Recently Deleted lock gate's blue '查看相簿' / 'View Album' button.

    Scans `[0.45*w .. 0.72*w] x [0.38*h .. 0.62*h]` for iOS system-blue button pixels
    (`b >= 140 and (b - r) >= 75`) when the overall page is dark (`mean_luma < 25.0`).
    Returns shot-space `(cx, cy)` coordinates matching `zctl tap --from-shot-scale 2`.
    """
    try:
        w, h, rgb = decode_png_rgb(Path(png_path))
    except Exception as exc:
        return {
            "detected": False,
            "xy": None,
            "cx": None,
            "cy": None,
            "blue_px": 0,
            "mean_luma": 0.0,
            "error": str(exc),
        }
    if w < 64 or h < 64:
        return {
            "detected": False,
            "xy": None,
            "cx": None,
            "cy": None,
            "blue_px": 0,
            "mean_luma": 0.0,
        }

    step_x = max(1, w // 180)
    step_y = max(1, h // 180)
    total = 0
    luma_sum = 0.0
    for y in range(0, h, step_y):
        row_base = y * w * 3
        for x in range(0, w, step_x):
            off = row_base + x * 3
            luma_sum += 0.299 * rgb[off] + 0.587 * rgb[off + 1] + 0.114 * rgb[off + 2]
            total += 1
    page_mean_luma = (luma_sum / total) if total > 0 else 0.0

    roi_x0 = max(0, int(round(w * 0.45)))
    roi_x1 = min(w, int(round(w * 0.72)))
    roi_y0 = max(0, int(round(h * 0.38)))
    roi_y1 = min(h, int(round(h * 0.62)))
    xs: list[int] = []
    ys: list[int] = []
    for y in range(roi_y0, roi_y1):
        row_base = y * w * 3
        for x in range(roi_x0, roi_x1):
            off = row_base + x * 3
            r = rgb[off]
            b = rgb[off + 2]
            if b >= 140 and (b - r) >= 75:
                xs.append(x)
                ys.append(y)

    scale = min(w / 1080.0, h / 958.0)
    eff_min_px = int(min_blue_px) if min_blue_px is not None else max(12, int(round(40 * scale * scale)))
    if page_mean_luma >= max_page_mean_luma or len(xs) < eff_min_px:
        return {
            "detected": False,
            "xy": None,
            "cx": None,
            "cy": None,
            "blue_px": len(xs),
            "mean_luma": round(page_mean_luma, 3),
        }

    xs.sort()
    ys.sort()
    cx = xs[len(xs) // 2]
    cy = ys[len(ys) // 2]
    return {
        "detected": True,
        "xy": [cx, cy],
        "cx": cx,
        "cy": cy,
        "blue_px": len(xs),
        "bbox": [xs[0], ys[0], xs[-1], ys[-1]],
        "mean_luma": round(page_mean_luma, 3),
    }


def find_ocr_target(
    items: list[dict[str, Any]],
    keywords: tuple[str, ...] | list[str],
    *,
    x_min: int = 0,
    x_max: int = 10000,
    y_min: int = 0,
    y_max: int = 10000,
    exact: bool = False,
    exclude_substrings: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    """Locate the first OCR item matching any keyword within coordinate bounds."""
    for kw in keywords:
        for it in items:
            txt = str(it.get("text", "")).strip()
            if exclude_substrings and any(ex in txt for ex in exclude_substrings):
                continue
            cx = int(it.get("cx", -1))
            cy = int(it.get("cy", -1))
            if not (x_min <= cx <= x_max and y_min <= cy <= y_max):
                continue
            if exact:
                if txt == kw:
                    return it
            elif kw in txt:
                return it
    return None


def _extract_image_bootarg_tokens(image_path: Path, guards_mod: Any) -> tuple[list[str], list[str]]:
    """Collect boot-arg tokens from sibling metadata (`unixnu.toml`, `.chosen-bootargs.txt`) and image."""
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


def verify_silent_photos_image(image_path: Path) -> tuple[bool, str]:
    """Validate unattended silence invariants via `zizhan_boot_guards` before touching hardware.

    Refuses any image that:
      - does not exist or lacks recognizable boot-args metadata;
      - contains `zizhan_audio_attended=1`, `zizhan_user_present=1`, `pong_autoreset=0`,
        or any audible/haptic-enabling token (checked via `zizhan_boot_guards.validate_unattended_args`);
      - lacks explicit `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, or `zizhan_debugd=1`.
    """
    if not image_path.is_file():
        return False, f"missing boot image: {image_path}"

    guards = _load_boot_guards()
    tokens, sources = _extract_image_bootarg_tokens(image_path, guards)
    if not tokens:
        return False, f"missing unixnu.toml / chosen-bootargs metadata for {image_path.name}"

    try:
        guards.validate_unattended_args(tokens, attended=False, min_autoreset=60, max_autoreset=3600)
    except ValueError as exc:
        return False, f"zizhan_boot_guards refused {image_path.name}: {exc}"

    for req_key in ("zizhan_pulse_dry", "zizhan_haptics_dry", "zizhan_debugd"):
        matches = guards.lookup_all_uint_bootargs(tokens, req_key)
        if not matches:
            return False, f"missing required silent/debug token {req_key}=1 in {image_path.name}"
        if any(val != 1 for _tok, val in matches):
            return False, f"forbidden non-1 value for {req_key} in {image_path.name}: {matches!r}"

    return True, f"ok ({', '.join(sources)})"


def analyze_photos_klog(klog_text: str) -> dict[str, Any]:
    """Parse GPU BO pool fallback, GPU slot rejection, and SMMU fault metrics from klog."""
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


def evaluate_photos_edit_verdict(
    *,
    steps: dict[str, dict[str, Any]],
    shots: list[dict[str, Any]],
    klog_stats: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    triage_report: dict[str, Any],
) -> dict[str, Any]:
    """Compute strict UAT-29 Photos.app interactive & editing verdict."""
    failure_reasons: list[str] = []

    shots_total = len(shots)
    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    black_shots = [str(s.get("name") or "unknown") for s in shots if s.get("ok") is not True]
    if shots_total == 0 or black_shots:
        failure_reasons.append(f"black_or_invalid_shots:{','.join(black_shots) or 'none'}")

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

    required_steps = (
        "step1_grid_scroll",
        "step2_zoom_restore",
        "step3_edit_crop_rotate_save",
        "step4_delete_and_recover",
    )
    steps_ok = all(bool((steps.get(k) or {}).get("ok")) for k in required_steps)
    for k in required_steps:
        if not bool((steps.get(k) or {}).get("ok")):
            failure_reasons.append(f"step_failed:{k}")

    checks = {
        "steps_five_stage_ok": steps_ok,
        "shots_valid_nonblack_ok": shots_total > 0 and shots_ok == shots_total,
        "klog_doctor_0_of_13_ok": (
            doc_verdict == "PASS" and redline_hits == 0 and redline_categories >= MIN_REDLINE_CATEGORIES
        ),
        "gpu_bo_pool_zero_fallback_ok": gpu_bo_ok,
        "zero_slot_reject_and_smmu_fault_ok": (
            int(klog_stats.get("slot_reject_count", 0)) == 0
            and int(klog_stats.get("smmu_fault_count", 0)) == 0
        ),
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


def run_photos_edit_session(
    *,
    host: str,
    out_dir: Path,
    zctl_fn: Callable[..., Any],
    ocr_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    settle_scale: float = 1.0,
) -> tuple[str, dict[str, Any]]:
    """Run the 5-step Photos.app interactive & editing stress suite against live `:8089`."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots: list[dict[str, Any]] = []
    ocr_snapshots: dict[str, list[dict[str, Any]]] = {}
    steps: dict[str, dict[str, Any]] = {}
    last_open_ts: float | None = None
    last_open_target = ""

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    def _rc(res: Any) -> int:
        return int(getattr(res, "returncode", 1))

    def _open_target(target: str, *, timeout: float = 15.0) -> Any:
        nonlocal last_open_ts, last_open_target
        if settle_scale > 0.0 and last_open_ts is not None:
            min_gap = (
                OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S
                if last_open_target.startswith("bundle:")
                else OPEN_TARGET_MIN_GAP_S
            )
            req_gap = min_gap * settle_scale
            elapsed = clock_fn() - last_open_ts
            if 0.0 <= elapsed < req_gap:
                sleep_fn(req_gap - elapsed)
        res = zctl_fn(host, "open", target, timeout=timeout)
        last_open_ts = clock_fn()
        last_open_target = str(target or "")
        return res

    def _cap(name: str, *, run_ocr: bool = False) -> tuple[Path, dict[str, Any], list[dict[str, Any]]]:
        path = shots_dir / name
        r = zctl_fn(
            host, "shot", "--panel", "inner", "--format", "png", "--scale", "2", "-o", str(path), timeout=25
        )
        info = analyze_png(path) if _rc(r) == 0 else {"name": name, "ok": False, "error": f"shot_rc={_rc(r)}"}
        info["shot_rc"] = _rc(r)
        info["name"] = name
        replaced = False
        for i, existing in enumerate(shots):
            if existing.get("name") == name:
                shots[i] = info
                replaced = True
                break
        if not replaced:
            shots.append(info)
        items: list[dict[str, Any]] = []
        if run_ocr and ocr_fn is not None and info.get("valid_png"):
            items = ocr_fn(path) or []
            ocr_snapshots[name] = items
        return path, info, items

    def _tap(x: int, y: int, *, ms: int = 55) -> int:
        r = zctl_fn(host, "tap", str(x), str(y), "--from-shot-scale", "2", "--ms", str(ms), timeout=15)
        return _rc(r)

    def _swipe(x0: int, y0: int, x1: int, y1: int, *, ms: int = 180) -> int:
        r = zctl_fn(
            host,
            "swipe",
            str(x0),
            str(y0),
            str(x1),
            str(y1),
            "--from-shot-scale",
            "2",
            "--ms",
            str(ms),
            timeout=15,
        )
        return _rc(r)

    def _dismiss_info_popover_if_open(
        shot_name: str,
        png_path: Path,
        shot_info: dict[str, Any],
        ocr_items: list[dict[str, Any]],
        cmd_rcs: list[int],
    ) -> tuple[Path, dict[str, Any], list[dict[str, Any]], bool]:
        if not shot_info.get("valid_png"):
            return png_path, shot_info, ocr_items, False
        det = detect_photo_info_popover(png_path, ocr_items=ocr_items)
        if not det.get("open"):
            return png_path, shot_info, ocr_items, False
        dismiss_xy = det.get("close_xy") or PHOTOS_INFO_CLOSE_FALLBACK
        cmd_rcs.append(_tap(int(dismiss_xy[0]), int(dismiss_xy[1])))
        _slp(0.9)
        png_path, shot_info, ocr_items = _cap(shot_name, run_ocr=True)
        if shot_info.get("valid_png"):
            det2 = detect_photo_info_popover(png_path, ocr_items=ocr_items)
            if det2.get("open"):
                fallback_xy = det2.get("info_btn_xy") or det.get("info_btn_xy") or PHOTOS_BTN_INFO_FALLBACK
                cmd_rcs.append(_tap(int(fallback_xy[0]), int(fallback_xy[1])))
                _slp(0.9)
                png_path, shot_info, ocr_items = _cap(shot_name, run_ocr=True)
        return png_path, shot_info, ocr_items, True

    # Pre-step 0: Keepalive, wake + unlock (avoid stray wori=4 Today View swipe), and launch Photos.app
    zctl_fn(host, "keepalive", "480", timeout=15)
    _open_target("wake", timeout=15)
    _slp(0.65)
    _open_target("unlock", timeout=15)
    _slp(1.5)
    r_open = _open_target("bundle:com.apple.mobileslideshow", timeout=25)
    _slp(3.5)
    p_launch, sh_launch, ocr_launch = _cap("00-photos-launch.png", run_ocr=True)

    # Step 1: Photos grid rapid vertical scroll along wori=4 vertical x-axis at y=320 (inside grid)
    s1_rcs = [
        _rc(r_open),
        _swipe(*GRID_SCROLL_SWIPE, ms=180),
        _swipe(*GRID_SCROLL_RETURN_SWIPE, ms=140),
        _swipe(*GRID_SCROLL_RETURN_SWIPE, ms=140),
        _swipe(760, 320, 260, 320, ms=160),
    ]
    _slp(1.5)
    p_scrolled, sh_scrolled, ocr_scrolled = _cap("01-photos-grid-scrolled.png", run_ocr=True)
    grid_diff = compare_png_diff(p_launch, p_scrolled)
    # Scroll back up from Collections/Featured to the top photo library grid (2 reverse swipes)
    s1_rcs.append(_swipe(*GRID_SCROLL_RETURN_SWIPE, ms=180))
    _slp(0.35)
    s1_rcs.append(_swipe(*GRID_SCROLL_RETURN_SWIPE, ms=180))
    _slp(1.2)
    p_returned, sh_returned, ocr_returned = _cap("01b-photos-grid-returned.png", run_ocr=True)
    steps["step1_grid_scroll"] = {
        "ok": (
            all(rc == 0 for rc in s1_rcs)
            and bool(sh_launch.get("ok"))
            and bool(sh_scrolled.get("ok"))
            and bool(sh_returned.get("ok"))
        ),
        "command_rcs": s1_rcs,
        "launch_shot_ok": bool(sh_launch.get("ok")),
        "scrolled_shot_ok": bool(sh_scrolled.get("ok")),
        "returned_shot_ok": bool(sh_returned.get("ok")),
        "grid_diff": grid_diff,
        "return_diff": compare_png_diff(p_scrolled, p_returned),
    }

    # Step 2: Pick bright high-contrast still photo -> open -> dismiss any Info popover -> zoom -> pan -> restore 1x
    s2_rcs: list[int] = []
    info_popover_dismissed = False
    grid_pick = pick_bright_photo_grid_cell(p_returned, ocr_items=ocr_returned)
    grid_cell_source = "returned_grid" if grid_pick.get("found") else "fallback"
    launch_pick = (
        pick_bright_photo_grid_cell(p_launch, ocr_items=ocr_launch)
        if sh_launch.get("valid_png")
        else {"found": False}
    )
    if launch_pick.get("found"):
        if not grid_pick.get("found"):
            grid_pick = launch_pick
            grid_cell_source = "launch_fallback"
        elif (
            (float(grid_pick.get("score", 0.0)) < 70.0 or float(grid_pick.get("mean_luma", 0.0)) < 80.0)
            and float(launch_pick.get("score", 0.0)) >= float(grid_pick.get("score", 0.0)) + 20.0
            and float(launch_pick.get("mean_luma", 0.0)) >= 90.0
        ):
            grid_pick = launch_pick
            grid_cell_source = "launch_higher_score_fallback"
    grid_cell_xy = (int(grid_pick["cx"]), int(grid_pick["cy"]))
    s2_rcs.append(_tap(*grid_cell_xy))
    _slp(1.8)
    p_single, sh_single, ocr_single = _cap("02a-photo-single.png", run_ocr=True)
    # If iPadOS 18's first-run "按最近项目排序" tip consumed the first tap and kept us on the library grid,
    # tap the same bright grid cell once more to actually open the single photo.
    still_on_library = (
        find_ocr_target(ocr_single, ("图库", "按最近项目排序", "Library")) is not None
        and not (sh_single.get("valid_png") and find_photo_single_bottom_controls(p_single).get("edit"))
    )
    if still_on_library:
        s2_rcs.append(_tap(*grid_cell_xy))
        _slp(1.8)
        p_single, sh_single, ocr_single = _cap("02a-photo-single.png", run_ocr=True)
    p_single, sh_single, ocr_single, dismissed_a = _dismiss_info_popover_if_open(
        "02a-photo-single.png", p_single, sh_single, ocr_single, s2_rcs
    )
    info_popover_dismissed = info_popover_dismissed or dismissed_a

    # Double-tap center to zoom in
    s2_rcs.append(_tap(*PHOTOS_CENTER_FALLBACK, ms=40))
    _slp(0.08)
    s2_rcs.append(_tap(*PHOTOS_CENTER_FALLBACK, ms=40))
    _slp(1.0)
    # Pan horizontally along wori=4 y-axis (never swipe -x / visual-up, which opens Photos' Info sheet!)
    s2_rcs.append(_swipe(540, 620, 540, 380, ms=180))
    _slp(0.8)
    p_zoomed, sh_zoomed, _ = _cap("02b-photo-zoomed.png")

    # Double-tap center to restore 1x view
    s2_rcs.append(_tap(*PHOTOS_CENTER_FALLBACK, ms=40))
    _slp(0.08)
    s2_rcs.append(_tap(*PHOTOS_CENTER_FALLBACK, ms=40))
    _slp(1.0)
    p_restored, sh_restored, ocr_restored = _cap("02c-photo-zoom-restored.png", run_ocr=True)
    p_restored, sh_restored, ocr_restored, dismissed_c = _dismiss_info_popover_if_open(
        "02c-photo-zoom-restored.png", p_restored, sh_restored, ocr_restored, s2_rcs
    )
    info_popover_dismissed = info_popover_dismissed or dismissed_c
    steps["step2_zoom_restore"] = {
        "ok": (
            all(rc == 0 for rc in s2_rcs)
            and bool(sh_single.get("ok"))
            and bool(sh_zoomed.get("ok"))
            and bool(sh_restored.get("ok"))
        ),
        "command_rcs": s2_rcs,
        "grid_cell_xy": list(grid_cell_xy),
        "grid_cell_source": grid_cell_source,
        "grid_cell_pick": grid_pick,
        "info_popover_dismissed": info_popover_dismissed,
        "single_vs_zoomed_diff": compare_png_diff(p_single, p_zoomed),
        "zoomed_vs_restored_diff": compare_png_diff(p_zoomed, p_restored),
    }

    # Step 3: Enter Edit mode -> Crop + 90-degree Rotate -> Save
    zctl_fn(host, "keepalive", "480", timeout=15)
    s3_rcs: list[int] = []
    edit_btn = find_ocr_target(ocr_restored, ("编辑", "Edit"))
    bottom_ctrls = find_photo_single_bottom_controls(p_restored) if sh_restored.get("valid_png") else {}
    if edit_btn is None and not bottom_ctrls.get("edit") and ocr_fn is not None:
        # Only tap center to reveal chrome when BOTH OCR text and bottom blue icon capsule are absent
        s3_rcs.append(_tap(*PHOTOS_CENTER_FALLBACK))
        _slp(0.8)
        p_reveal, sh_reveal, ocr_restored = _cap("03a0-photo-toolbar-reveal.png", run_ocr=True)
        edit_btn = find_ocr_target(ocr_restored, ("编辑", "Edit"))
        if sh_reveal.get("valid_png"):
            bottom_ctrls = find_photo_single_bottom_controls(p_reveal)
    if edit_btn is not None:
        edit_xy = (int(edit_btn["cx"]), int(edit_btn["cy"]))
        edit_source = "ocr"
    elif bottom_ctrls.get("edit"):
        edit_xy = tuple(bottom_ctrls["edit"])
        edit_source = "pixel_capsule"
    else:
        edit_xy = PHOTOS_BTN_EDIT_FALLBACK
        edit_source = "fallback"
    s3_rcs.append(_tap(*edit_xy))
    _slp(2.2)
    p_edit, sh_edit, ocr_edit = _cap("03a-photo-edit-mode.png", run_ocr=True)
    single_vs_edit_diff = compare_png_diff(p_restored, p_edit)
    edit_retry_used = False
    if (not single_vs_edit_diff.get("ok")) or float(single_vs_edit_diff.get("mean_abs_diff", 0.0)) < EDIT_MODE_MIN_MEAN_ABS_DIFF:
        # Bounded single retry: ensure Info popover is closed, tap center to reveal toolbar,
        # re-detect bottom capsule edit sliders, and tap edit once more.
        edit_retry_used = True
        p_edit, sh_edit, ocr_edit, dismissed_e = _dismiss_info_popover_if_open(
            "03a-photo-edit-mode.png", p_edit, sh_edit, ocr_edit, s3_rcs
        )
        if dismissed_e:
            info_popover_dismissed = True
        s3_rcs.append(_tap(*PHOTOS_CENTER_FALLBACK))
        _slp(0.8)
        p_retry_rev, sh_retry_rev, ocr_retry_rev = _cap("03a1-photo-edit-retry-reveal.png", run_ocr=True)
        retry_btn = find_ocr_target(ocr_retry_rev, ("编辑", "Edit"))
        retry_bot = find_photo_single_bottom_controls(p_retry_rev) if sh_retry_rev.get("valid_png") else {}
        if retry_btn is not None:
            edit_xy = (int(retry_btn["cx"]), int(retry_btn["cy"]))
            edit_source = "ocr_retry"
        elif retry_bot.get("edit"):
            edit_xy = tuple(retry_bot["edit"])
            edit_source = "pixel_capsule_retry"
        else:
            edit_xy = PHOTOS_BTN_EDIT_FALLBACK
            edit_source = "fallback_retry"
        s3_rcs.append(_tap(*edit_xy))
        _slp(2.2)
        p_edit, sh_edit, ocr_edit = _cap("03a-photo-edit-mode.png", run_ocr=True)
        single_vs_edit_diff = compare_png_diff(p_restored, p_edit)
    edit_entered_ok = (
        bool(single_vs_edit_diff.get("ok"))
        and float(single_vs_edit_diff.get("mean_abs_diff", 0.0)) >= EDIT_MODE_MIN_MEAN_ABS_DIFF
    )

    crop_btn = find_ocr_target(ocr_edit, ("裁剪", "Crop"))
    crop_px = find_photo_edit_crop_control(p_edit) if (crop_btn is None and sh_edit.get("valid_png")) else None
    if crop_btn is not None:
        crop_xy = (int(crop_btn["cx"]), int(crop_btn["cy"]))
        crop_source = "ocr"
    elif crop_px is not None:
        crop_xy = crop_px
        crop_source = "pixel"
    else:
        crop_xy = PHOTOS_BTN_CROP_FALLBACK
        crop_source = "fallback"
    s3_rcs.append(_tap(*crop_xy))
    _slp(1.5)
    p_crop, sh_crop, ocr_crop = _cap("03b-photo-edit-crop.png", run_ocr=True)

    rot_btn = find_ocr_target(ocr_crop, ("旋转", "Rotate"))
    rot_px = find_photo_edit_rotate_control(p_crop) if (rot_btn is None and sh_crop.get("valid_png")) else None
    if rot_btn is not None:
        rot_xy = (int(rot_btn["cx"]), int(rot_btn["cy"]))
        rot_source = "ocr"
    elif rot_px is not None:
        rot_xy = rot_px
        rot_source = "pixel"
    else:
        rot_xy = PHOTOS_BTN_ROTATE_FALLBACK
        rot_source = "fallback"
    s3_rcs.append(_tap(*rot_xy))
    _slp(1.2)
    # Visual horizontal inward crop drag along wori=4 right crop edge (avoids triggering Info swipe-up)
    s3_rcs.append(_swipe(480, 140, 480, 220, ms=220))
    _slp(1.0)
    p_rot, sh_rot, ocr_rot = _cap("03c-photo-edit-rotated.png", run_ocr=True)

    done_btn = find_ocr_target(ocr_rot, ("完成", "Done"))
    done_px = find_yellow_done_button(p_rot) if (done_btn is None and sh_rot.get("valid_png")) else None
    if done_btn is not None:
        done_xy = (int(done_btn["cx"]), int(done_btn["cy"]))
        done_source = "ocr"
    elif done_px is not None:
        done_xy = done_px
        done_source = "pixel_yellow"
    else:
        done_xy = PHOTOS_BTN_DONE_FALLBACK
        done_source = "fallback"
    s3_rcs.append(_tap(*done_xy))
    _slp(2.5)
    p_saved, sh_saved, ocr_saved = _cap("03d-photo-edit-saved.png", run_ocr=True)
    steps["step3_edit_crop_rotate_save"] = {
        "ok": (
            all(rc == 0 for rc in s3_rcs)
            and bool(sh_edit.get("ok"))
            and bool(sh_crop.get("ok"))
            and bool(sh_rot.get("ok"))
            and bool(sh_saved.get("ok"))
            and edit_entered_ok
        ),
        "command_rcs": s3_rcs,
        "edit_xy": list(edit_xy),
        "edit_source": edit_source,
        "edit_retry_used": edit_retry_used,
        "edit_entered_ok": edit_entered_ok,
        "crop_xy": list(crop_xy),
        "crop_source": crop_source,
        "rotate_xy": list(rot_xy),
        "rotate_source": rot_source,
        "done_xy": list(done_xy),
        "done_source": done_source,
        "single_vs_edit_diff": single_vs_edit_diff,
        "edit_vs_rotated_diff": compare_png_diff(p_edit, p_rot),
        "rotated_vs_saved_diff": compare_png_diff(p_rot, p_saved),
    }

    # Step 4: Duplicate (when menu offers it) -> Delete test copy -> Recently Deleted -> Recover
    s4_rcs: list[int] = []
    duplicated = False
    p_cur_photo = p_saved
    sh_cur_photo = sh_saved
    more_btn = find_ocr_target(ocr_saved, ("更多", "More", "..."))
    top_ctrls = find_photo_single_top_controls(p_saved) if (more_btn is None and sh_saved.get("valid_png")) else {}
    more_xy: tuple[int, int] | None = None
    if more_btn is not None:
        more_xy = (int(more_btn["cx"]), int(more_btn["cy"]))
    elif top_ctrls.get("more"):
        more_xy = tuple(top_ctrls["more"])
    if more_xy is not None:
        s4_rcs.append(_tap(*more_xy))
        _slp(1.0)
        _, _, ocr_more = _cap("04a0-photo-more-menu.png", run_ocr=True)
        dup_btn = find_ocr_target(ocr_more, ("复制", "Duplicate"))
        if dup_btn is not None:
            s4_rcs.append(_tap(int(dup_btn["cx"]), int(dup_btn["cy"])))
            _slp(1.6)
            duplicated = True
            p_cur_photo, sh_cur_photo, ocr_saved = _cap("04a1-photo-duplicated.png", run_ocr=True)
        else:
            s4_rcs.append(_tap(*PHOTOS_CENTER_FALLBACK))
            _slp(0.6)

    trash_btn = find_ocr_target(ocr_saved, ("删除", "Delete"))
    saved_bottom = find_photo_single_bottom_controls(p_cur_photo) if (trash_btn is None and sh_cur_photo.get("valid_png")) else {}
    if trash_btn is not None:
        trash_xy = (int(trash_btn["cx"]), int(trash_btn["cy"]))
    elif saved_bottom.get("trash"):
        trash_xy = tuple(saved_bottom["trash"])
    else:
        trash_xy = PHOTOS_BTN_TRASH_FALLBACK
    s4_rcs.append(_tap(*trash_xy))
    _slp(1.4)
    _, sh_del_sheet, ocr_del_sheet = _cap("04a-photo-delete-sheet.png", run_ocr=True)

    del_confirm = find_ocr_target(
        ocr_del_sheet,
        ("删除照片", "删除1张照片", "Delete Photo", "删除", "Delete"),
        exclude_substrings=("最近删除", "保留", "图库中", "will be", "30天", "30 day"),
    )
    del_confirm_xy = (int(del_confirm["cx"]), int(del_confirm["cy"])) if del_confirm else PHOTOS_BTN_DEL_CONFIRM_FALLBACK
    s4_rcs.append(_tap(*del_confirm_xy))
    _slp(2.0)
    p_after_del, sh_after_del, ocr_after_del = _cap("04b-photo-after-delete.png", run_ocr=True)

    # Return to library / sidebar and open Recently Deleted
    back_btn = find_ocr_target(ocr_after_del, ("返回", "照片", "Library", "Back"), x_max=220)
    after_top = find_photo_single_top_controls(p_after_del) if (back_btn is None and sh_after_del.get("valid_png")) else {}
    if back_btn is not None:
        back_xy = (int(back_btn["cx"]), int(back_btn["cy"]))
    elif after_top.get("back"):
        back_xy = tuple(after_top["back"])
    else:
        back_xy = PHOTOS_BTN_BACK_FALLBACK
    s4_rcs.append(_tap(*back_xy))
    _slp(1.6)
    _, _, ocr_grid_back = _cap("04b2-photos-grid-back.png", run_ocr=True)

    rd_btn = find_ocr_target(ocr_grid_back, ("最近删除", "Recently Deleted"))
    if rd_btn is None:
        s4_rcs.append(_tap(*PHOTOS_BTN_SIDEBAR_FALLBACK))
        _slp(1.4)
        _, _, ocr_sb = _cap("04b3-photos-sidebar.png", run_ocr=True)
        rd_btn = find_ocr_target(ocr_sb, ("最近删除", "Recently Deleted"))
        if rd_btn is None:
            # Scroll visual left sidebar down along wori=4 x-axis (y=820 is visual left)
            s4_rcs.append(_swipe(760, 820, 220, 820, ms=220))
            _slp(1.2)
            _, _, ocr_sb = _cap("04b4-photos-sidebar-scroll.png", run_ocr=True)
            rd_btn = find_ocr_target(ocr_sb, ("最近删除", "Recently Deleted"))

    rd_xy = (int(rd_btn["cx"]), int(rd_btn["cy"])) if rd_btn else PHOTOS_RD_FALLBACK
    s4_rcs.append(_tap(*rd_xy))
    _slp(2.0)
    p_rd, sh_rd, ocr_rd = _cap("04c-recently-deleted.png", run_ocr=True)
    recently_deleted_gate_unlocked = False
    rd_unlock_det = (
        detect_recently_deleted_unlock_button(p_rd)
        if sh_rd.get("valid_png")
        else {"detected": False, "xy": None, "cx": None, "cy": None, "blue_px": 0, "mean_luma": 0.0}
    )
    rd_unlock_xy: tuple[int, int] | None = None
    if rd_unlock_det.get("detected") and rd_unlock_det.get("xy"):
        rd_unlock_xy = (int(rd_unlock_det["cx"]), int(rd_unlock_det["cy"]))
    else:
        ocr_view_album = find_ocr_target(ocr_rd, ("查看相簿", "View Album"))
        if ocr_view_album is not None and float(sh_rd.get("mean_luma", 100.0)) < 25.0:
            rd_unlock_xy = (int(ocr_view_album["cx"]), int(ocr_view_album["cy"]))
    if rd_unlock_xy is not None:
        s4_rcs.append(_tap(*rd_unlock_xy))
        _slp(1.5)
        p_rd, sh_rd, ocr_rd = _cap("04c-recently-deleted.png", run_ocr=True)
        recently_deleted_gate_unlocked = True

    sel_btn = find_ocr_target(ocr_rd, ("选择", "Select"))
    sel_xy = (int(sel_btn["cx"]), int(sel_btn["cy"])) if sel_btn else PHOTOS_BTN_SELECT_FALLBACK
    s4_rcs.append(_tap(*sel_xy))
    _slp(1.2)
    s4_rcs.append(_tap(*PHOTOS_RD_CELL_FALLBACK))
    _slp(1.0)
    _, _, ocr_rd_sel = _cap("04c2-recently-deleted-selected.png", run_ocr=True)

    rec_btn = find_ocr_target(ocr_rd_sel, ("恢复", "全部恢复", "Recover", "Recover All"))
    rec_xy = (int(rec_btn["cx"]), int(rec_btn["cy"])) if rec_btn else PHOTOS_RECOVER_FALLBACK
    s4_rcs.append(_tap(*rec_xy))
    _slp(1.4)
    _, _, ocr_rec_conf = _cap("04d-recover-confirm.png", run_ocr=True)

    rec_conf = find_ocr_target(ocr_rec_conf, ("恢复照片", "恢复", "Recover Photo", "Recover"))
    if rec_conf is not None:
        s4_rcs.append(_tap(int(rec_conf["cx"]), int(rec_conf["cy"])))
        _slp(2.0)
    _, sh_after_rec, _ = _cap("04e-library-restored.png", run_ocr=True)

    steps["step4_delete_and_recover"] = {
        "ok": (
            all(rc == 0 for rc in s4_rcs)
            and bool(sh_del_sheet.get("ok"))
            and bool(sh_after_del.get("ok"))
            and bool(sh_rd.get("ok"))
            and bool(sh_after_rec.get("ok"))
        ),
        "command_rcs": s4_rcs,
        "duplicated_copy": duplicated,
        "trash_xy": list(trash_xy),
        "recently_deleted_xy": list(rd_xy),
        "recently_deleted_gate_unlocked": recently_deleted_gate_unlocked,
        "recently_deleted_unlock_xy": list(rd_unlock_xy) if rd_unlock_xy is not None else None,
        "recently_deleted_unlock_detect": rd_unlock_det,
        "recover_xy": list(rec_xy),
    }

    # Step 5: Health + klog-doctor (0/13 redlines, gpu_bo_pool fell_back=0) + crash-triage (blocking=0)
    hl = zctl_fn(host, "health", timeout=25)
    health_text = (getattr(hl, "stdout", "") or "").strip()
    health_rc = _rc(hl)

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=45)
    klog_text = getattr(klog_p, "stdout", "") or ""
    (out_dir / "klog-photos-edit.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="uat29-photos-edit",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    triage_mod = _load_sibling_module("zizhan-crash-triage.py")
    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-photos-edit.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    klog_stats = analyze_photos_klog(klog_text)
    verdict = evaluate_photos_edit_verdict(
        steps=steps,
        shots=shots,
        klog_stats=klog_stats,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
    )
    steps["step5_verify_health_klog_triage"] = {
        "ok": verdict["ok"],
        "shots_ok": verdict["shots_ok"],
        "shots_total": verdict["shots_total"],
        "doctor_verdict": verdict["doctor_verdict"],
        "redline_hits": verdict["redline_hits"],
        "redline_categories": verdict["redline_categories"],
        "bo_fell_back_max": verdict["bo_fell_back_max"],
        "triage_blocking_count": verdict["triage_blocking_count"],
    }

    rep: dict[str, Any] = {
        "schema": "zizhan-wave-photos-edit-v1",
        "bundle_id": "com.apple.mobileslideshow",
        "steps": steps,
        "shots": shots,
        "ocr_snapshots": ocr_snapshots,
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
        "photos_edit_verdict": verdict,
    }
    return host, rep


def _resolve_boot_via_default() -> str:
    raw = os.environ.get("ZIZHAN_BOOT_VIA", "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase74-v59-tier2-silent/pong-xnu-initial.img"
    default_out = src / "work/uat29-photos-edit-wave"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--no-ocr", action="store_true", help="Disable macOS Vision OCR and use fallback coordinates")
    ap.add_argument("--dry-run", action="store_true", help="Run zero-device silence preflight only and exit 0 on pass")
    return ap


def run_wave_main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    discover_fn: Callable[[float], str] | None = None,
    zctl_fn: Callable[..., Any] | None = None,
    ocr_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    src = DEFAULT_SRC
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

    ok_silent, why_silent = verify_silent_photos_image(img)
    if args.dry_run:
        if not ok_silent:
            print(f"DRY_RUN REFUSED: {why_silent}", file=sys.stderr)
            return 2
        pf = run_cmd_fn(pf_cmd, env=env, timeout=30)
        if int(getattr(pf, "returncode", 1)) != 0:
            print(
                f"DRY_RUN REFUSED: daily-use-regression preflight rc={getattr(pf, 'returncode', 1)}: "
                f"{getattr(pf, 'stderr', '') or getattr(pf, 'stdout', '')}",
                file=sys.stderr,
            )
            return 2
        print(f"DRY_RUN OK: uat29-photos-edit image={img.name} boot_via={args.boot_via} check={why_silent} out={out_dir}")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-photos-edit-v1",
        "started_at": now_cst(),
        "img": str(img),
        "out": str(out_dir),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "boot_no_retry": True,
        "status": "INIT",
    }

    host: str | None = None
    booted_ios = False
    ocr_helper: VisionOcrHelper | None = None

    def _default_zctl(h: str, *zargs: str, timeout: float = 30.0):
        cmd = [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/zctl.py")]
        if h:
            cmd += ["--host", h]
        cmd += list(zargs)
        return run_cmd_fn(cmd, env=env, timeout=timeout)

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
        if not ok_silent:
            summary["status"] = "PREFLIGHT_REFUSED"
            raise RuntimeError(f"silent image gate failed: {why_silent}")
        if effective_return_via == "fastboot" and not stock_boot.is_file():
            summary["status"] = "PREFLIGHT_REFUSED"
            raise RuntimeError(f"missing stock boot: {stock_boot}")

        pf = run_cmd_fn(pf_cmd, env=env, timeout=30)
        summary["preflight_rc"] = int(getattr(pf, "returncode", 1))
        if summary["preflight_rc"] != 0:
            summary["status"] = "PREFLIGHT_REFUSED"
            raise RuntimeError(
                f"daily-use-regression preflight failed rc={summary['preflight_rc']}: "
                f"{(getattr(pf, 'stdout', '') + getattr(pf, 'stderr', ''))[-300:]}"
            )

        # Read-only LAN :8090 cooldown & thermal check before touching USB/fastboot
        st = run_cmd_fn(
            [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
            env=env,
            timeout=15,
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

        # Single-shot boot discipline: ZIZHAN_BOOT_NO_RETRY=1 -> immediate abort & summary write on NO_FASTBOOT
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
            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15)
            b_res = run_cmd_fn(
                ["bash", str(REPO_ROOT / "tools/zizhan/mac/boot.sh"), str(img)],
                env=env,
                timeout=240,
            )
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
            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15)
            ua = run_cmd_fn(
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
            ua_rc = int(getattr(ua, "returncode", 1))
            ua_out = (getattr(ua, "stdout", "") + getattr(ua, "stderr", "")).strip()
            summary["usb_attach_rc"] = ua_rc
            summary["usb_attach_out"] = ua_out[-800:]
            if ua_rc != 0:
                summary["status"] = "NO_FASTBOOT"
                summary["no_retry_aborted"] = True
                return 1

            fb = run_cmd_fn(["fastboot", "boot", str(img)], env=env, timeout=45)
            fb_rc = int(getattr(fb, "returncode", 1))
            fb_out = (getattr(fb, "stdout", "") + getattr(fb, "stderr", "")).strip()
            summary["fastboot_boot_rc"] = fb_rc
            summary["fastboot_boot"] = fb_out[-400:]
            if fb_rc != 0:
                summary["status"] = "FASTBOOT_BOOT_FAILED"
                summary["no_retry_aborted"] = True
                return 1
            booted_ios = True

        if not host:
            host = active_discover(130.0)
        summary["debugd_host_ready"] = bool(host)
        if args.settle_scale > 0.0:
            sleep_fn(4.0 * args.settle_scale)

        active_ocr = ocr_fn
        if active_ocr is None and not args.no_ocr:
            ocr_helper = VisionOcrHelper(out_dir, enabled=True)
            if ocr_helper.prepare():
                active_ocr = ocr_helper

        host, session_rep = run_photos_edit_session(
            host=host,
            out_dir=out_dir,
            zctl_fn=active_zctl,
            ocr_fn=active_ocr,
            sleep_fn=sleep_fn,
            settle_scale=args.settle_scale,
        )
        summary.update(session_rep)
        verdict_ok = bool((session_rep.get("photos_edit_verdict") or {}).get("ok"))
        summary["status"] = "PASS" if verdict_ok else "FAIL"
    except Exception as exc:
        summary["error"] = repr(exc)
        if summary.get("status") == "INIT":
            summary["status"] = "ERROR"
    finally:
        if ocr_helper is not None:
            ocr_helper.cleanup()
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
                        klog_backup_path=None if has_klog else (out_dir / "klog-photos-edit.txt"),
                        health_backup_path=None if summary.get("health") else (out_dir / "health-pre-return.txt"),
                    )
                else:
                    orch_mod = _load_sibling_module("post-replug-orchestrator.py")
                    ret = orch_mod.return_to_android_from_ios(
                        src_root=src,
                        stock_boot=stock_boot,
                        host=host,
                        env=env,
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
    verdict = summary.get("photos_edit_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    return run_wave_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
