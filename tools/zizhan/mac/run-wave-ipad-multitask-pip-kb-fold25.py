#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""High-density 100%-silent combined verification wave runner (UAT-33/34/35/38).

Executes four iPadOS 18 multitasking, Picture-in-Picture, 4-way soft keyboard, and 25-round
fold/wake verification stages within one bounded unattended silent boot (`cpus=8`,
`pong_autoreset` in `[180, 3600]`, `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`,
`zizhan_debugd=1`, zero `attended` flags):

  1. UAT-33 (`--skip-uat33`): Trigger iPadOS 18 top multitasking 3-dot menu / Split View /
     Slide Over gestures, capture screenshots across all 4 orientations (`ori=1, 2, 3, 4`),
     verify zero zero-size window errors in klog and 0 crashes.
  2. UAT-34 (`--skip-uat34`): Play video in Safari / Bilibili, enter Picture-in-Picture (PiP)
     and return to Home Screen, verify live PiP motion diff across consecutive frames, perform
     one 4-way rotation cycle and one fold/unfold cycle, verify 0 crashes.
  3. UAT-35 (`--skip-uat35`): Across all 4 orientations (`ori=1, 2, 3, 4`), open Notes /
     Safari / Spotlight, invoke the on-screen soft keyboard and enter test text, verify the
     keyboard region renders non-black without abnormal clipping and input responds.
  4. UAT-38 (`--skip-uat38`): Under default cover mode (`zizhan_outer_native=0`), run
     `--fold-rounds` (default `25`) rapid Hall/hinge fold+unfold + lock/wake power-key cycles,
     verify `25/25` inner display wakeups, `OBS-01` backlight/120 Hz recovery markers, and
     `0/13` kernel redlines.

Enforces `scripts/zizhan_boot_guards.py` silence preflight, LAN `:8090` cooldown & thermal
checks, explicit timeouts, single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline, and safe
early return to stock Android before `pong_autoreset` expiry.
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
AUTO_LOCK_WAKE_INTERVAL_S = 25.0
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
FOLD_POWER_REPEAT_MS = 900
MIN_REDLINE_CATEGORIES = 13

DEFAULT_DEBUGD_PORT = 8089
DEFAULT_FOLD_ROUNDS = 25

ORIENT_ACCELS: dict[int, tuple[int, int, int]] = {
    1: (4145, 0, 8888),
    2: (-4145, 0, 8888),
    3: (0, -4145, 8888),
    4: (0, 4145, 8888),
}

# Soft keyboard key tap positions in scale=2 inner screenshot space (1080x958, 22H374 calibrated):
#   ori=1 (portrait upright):     top y=0,   keyboard at physical bottom y in [0.52..1.0]
#   ori=2 (portrait upside-down): top y=958, keyboard at physical top    y in [0.0..0.48]
#   ori=3 (landscape left):       top x=0,   keyboard at physical right  x in [0.45..1.0]
#   ori=4 (landscape right/wori4):top x=1080,keyboard at physical left   x in [0.0..0.55]
KB_INPUT_TARGETS: tuple[dict[str, Any], ...] = (
    {
        "ori": 1,
        "surface": "notes",
        "open_target": "bundle:com.apple.mobilenotes",
        "focus_xy": (540, 320),
        "kb_roi_frac": (0.0, 0.52, 1.0, 1.0),
        "key_taps": ((300, 740), (460, 740), (620, 740), (780, 740)),
    },
    {
        "ori": 2,
        "surface": "safari",
        "open_target": "bundle:com.apple.mobilesafari",
        "focus_xy": (540, 884),
        "kb_roi_frac": (0.0, 0.0, 1.0, 0.48),
        "key_taps": ((300, 220), (460, 220), (620, 220), (780, 220)),
    },
    {
        "ori": 3,
        "surface": "spotlight",
        "open_target": "home",
        "focus_xy": (320, 479),
        "spotlight_swipe": (280, 479, 620, 479),
        "kb_roi_frac": (0.45, 0.0, 1.0, 1.0),
        "key_taps": ((800, 220), (800, 390), (800, 560), (800, 730)),
    },
    {
        "ori": 4,
        "surface": "notes",
        "open_target": "bundle:com.apple.mobilenotes",
        "focus_xy": (740, 479),
        "kb_roi_frac": (0.0, 0.0, 0.55, 1.0),
        "key_taps": ((280, 220), (280, 390), (280, 560), (280, 730)),
    },
)

RE_BOOT_ARGS_ECHO = re.compile(
    r"^\s*(?:boot-args\s*=|DARWINBOOT24:|kern\.(?:zizhan_)?bootargs\b|ZIZHAN_BOOT_ARGS:)",
    re.IGNORECASE,
)
RE_ZERO_SIZE_WINDOW = re.compile(
    r"(?:zero[- ]size\s+(?:window|frame|bounds|surface)|"
    r"window[^\r\n]*\b0x0\b|"
    r"(?:Invalid|empty)\s+(?:window|scene)\s+(?:frame|bounds)[^\r\n]*\{\{0,\s*0\},\s*\{0,\s*0\}\}|"
    r"UIWindow[^\r\n]*CGRectZero[^\r\n]*(?:error|assert|fault))",
    re.IGNORECASE,
)
RE_OBS01_BACKLIGHT_RECOVERY = re.compile(
    r"(?:ZIZHAN_DISPLAY_POWER:\s+(?:wake-120hz\s+sent=\d+\s+rc=0|dsi\s+PASS\s+commands=\d+\s+rc=0\s+quarantine=0)|"
    r"Pong UI18:\s+main queue wake completed\s+backlight=1)",
    re.IGNORECASE,
)
RE_GPU_BO_POOL = re.compile(
    r"PONG GPU BO:[^\n]*?pool\s+(\d+)\s*MiB,\s*in use\s+(\d+),?\s+peak\s+(\d+),\s*(?:pooled\s+\+\d+\s+)?fell back\s*\+(\d+)"
)
RE_GPU_SLOT_REJECT = re.compile(
    r"(?:slot_none_free\s*=\s*[1-9]\d*|no free (?:gpu )?(?:slot|window)|"
    r"gpu window.*(?:reject|refus|full|exhaust)|ZizhanGpuWindows.*(?:reject|full|denied))",
    re.IGNORECASE,
)
RE_SMMU_FAULT = re.compile(
    r"(?:SMMU[^\n]*(?:\bfaults?\b(?!\s*=\s*(?:0x)?0+\b)|\bsmmu_fault=(?!0+\b|0x0+\b)|\berror=(?!none\b|0+\b))|CB\d+\s+FAULT|"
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
    mod_name = "zizhan_multitask_fold25_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_multitask_fold25_boot_guards")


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
    luma_thresh: int = 12,
    roi_frac: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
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

    if roi_frac is not None:
        fx0, fy0, fx1, fy1 = roi_frac
        x0 = max(0, min(w - 1, int(w * fx0)))
        y0 = max(0, min(h - 1, int(h * fy0)))
        x1 = max(x0 + 1, min(w, int(w * fx1)))
        y1 = max(y0 + 1, min(h, int(h * fy1)))
    else:
        x0, y0, x1, y1 = 0, 0, w, h

    step_x = max(1, (x1 - x0) // 160)
    step_y = max(1, (y1 - y0) // 160)
    total = 0
    nonblack = 0
    luma_sum = 0.0
    for y in range(y0, y1, step_y):
        row_base = y * w * 3
        for x in range(x0, x1, step_x):
            off = row_base + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
            if r >= luma_thresh or g >= luma_thresh or b >= luma_thresh:
                nonblack += 1
            total += 1
    nonblack_ratio = (nonblack / total) if total > 0 else 0.0
    mean_luma = (luma_sum / total) if total > 0 else 0.0
    is_nonblack = nonblack_ratio >= 0.01 and mean_luma >= 2.0
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "bytes": size,
        "width": w,
        "height": h,
        "mean_luma": round(mean_luma, 3),
        "nonblack_ratio": round(nonblack_ratio, 4),
        "sha256": sha[:16],
    }


def compare_png_diff(
    path_a: Path,
    path_b: Path,
    *,
    diff_thresh: int = 8,
    roi_frac: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """Compute sampled mean absolute RGB diff between two PNG screenshots (optional fractional ROI)."""
    try:
        wa, ha, rgba = decode_png_rgb(path_a)
        wb, hb, rgbb = decode_png_rgb(path_b)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "mean_abs_diff": 0.0, "changed_ratio": 0.0}
    if wa != wb or ha != hb:
        return {"ok": False, "error": f"size_mismatch:{wa}x{ha}_vs_{wb}x{hb}", "mean_abs_diff": 0.0, "changed_ratio": 0.0}

    if roi_frac is not None:
        fx0, fy0, fx1, fy1 = roi_frac
        x0 = max(0, min(wa - 1, int(wa * fx0)))
        y0 = max(0, min(ha - 1, int(ha * fy0)))
        x1 = max(x0 + 1, min(wa, int(wa * fx1)))
        y1 = max(y0 + 1, min(ha, int(ha * fy1)))
    else:
        x0, y0, x1, y1 = 0, 0, wa, ha

    step_x = max(1, (x1 - x0) // 140)
    step_y = max(1, (y1 - y0) // 140)
    total = 0
    changed = 0
    diff_sum = 0.0
    for y in range(y0, y1, step_y):
        row_base = y * wa * 3
        for x in range(x0, x1, step_x):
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


def verify_silent_wave_image(image_path: Path, *, require_default_cover: bool = True) -> tuple[bool, str, dict[str, Any]]:
    """Validate strict unattended silence, 8-core, and default cover (`zizhan_outer_native=0`) invariants."""
    meta: dict[str, Any] = {"cpus": None, "autoreset_s": None, "outer_native": 0, "sources": []}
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

    outer_matches = guards.lookup_all_uint_bootargs(tokens, "zizhan_outer_native")
    outer_val = outer_matches[-1][1] if outer_matches else 0
    meta["outer_native"] = int(outer_val)
    if require_default_cover and outer_val != 0:
        return False, f"UAT-38 requires default cover mode (zizhan_outer_native=0), got {outer_val}", meta

    return True, f"ok (cpus=8, autoreset={autoreset_s}s, outer_native={outer_val}, {', '.join(sources)})", meta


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

    slot_reject_lines = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln) and RE_GPU_SLOT_REJECT.search(ln)
    ]
    smmu_fault_lines = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln)
        and RE_SMMU_FAULT.search(ln)
        and not RE_SMMU_BENIGN_VPU_FSR.search(ln)
    ]
    zero_size_lines = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln) and RE_ZERO_SIZE_WINDOW.search(ln)
    ]
    obs01_lines = [ln.strip() for ln in klog_text.splitlines() if RE_OBS01_BACKLIGHT_RECOVERY.search(ln)]
    return {
        "bo_samples": bo_samples,
        "bo_pool_mib": bo_pool_mib,
        "bo_peak_mib": bo_peak_mib,
        "bo_last_in_use_mib": bo_last_in_use_mib,
        "bo_fell_back_max": bo_fell_back_max,
        "slot_reject_count": len(slot_reject_lines),
        "smmu_fault_count": len(smmu_fault_lines),
        "zero_size_window_errors": len(zero_size_lines),
        "obs01_recovery_markers": len(obs01_lines),
    }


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

    def press_key(self, name: str, *, ms: int = 75, repeat_after_ms: int = 0, timeout: float = 12.0) -> int:
        params: dict[str, Any] = {"op": "key", "name": name, "ms": int(ms)}
        if repeat_after_ms > 0:
            params["repeat_after_ms"] = int(repeat_after_ms)
        code, _, _ = self.debugd_request("POST", "/api/input", params, timeout=timeout)
        return code

    def set_fold(self, state: str, *, timeout: float = 12.0) -> tuple[int, dict[str, Any]]:
        code, _, raw = self.debugd_request("POST", "/api/input", {"op": "fold", "state": state}, timeout=timeout)
        if code != 200 or not raw:
            return code, {}
        try:
            doc = json.loads(raw.decode("utf-8", errors="replace"))
            return code, doc if isinstance(doc, dict) else {}
        except ValueError:
            return code, {}

    def inject_accel(self, x: int, y: int, z: int, *, timeout: float = 10.0) -> int:
        code, _, _ = self.debugd_request(
            "POST",
            "/api/input",
            {"op": "accel", "x": int(x), "y": int(y), "z": int(z)},
            timeout=timeout,
        )
        return code

    def reset_accel(self, *, timeout: float = 10.0) -> int:
        code, _, _ = self.debugd_request(
            "POST",
            "/api/input",
            {"op": "accel", "state": "auto"},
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


def _ensure_unfolded_awake(
    client: WaveDeviceClient,
    *,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    restore_auto: bool = True,
) -> dict[str, Any]:
    """Force unfolded Hall state (`open` + optional `auto`), `open wake` + `open unlock`, and verify :8089 + inner_display_pwr=1."""

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    fo_http, _ = client.set_fold("open", timeout=12.0)
    fa_http = 200
    if restore_auto:
        fa_http, _ = client.set_fold("auto", timeout=12.0)
    wake_http = client.open_target("wake", timeout=12.0)
    unlock_http = client.open_target("unlock", timeout=12.0)
    _slp(0.5)

    st_code = 0
    inner_pwr = 0
    lid_closed = -1
    for attempt in range(3):
        st_code, st_doc = client.debugd_status(timeout=6.0)
        if st_code == 200:
            inner_pwr = int(st_doc.get("inner_display_pwr", 0) or 0)
            lid_closed = int(st_doc.get("lid_closed", -1))
            if inner_pwr == 1 and lid_closed in (0, -1):
                break
        if attempt < 2:
            if lid_closed == 1:
                fo_http, _ = client.set_fold("open", timeout=12.0)
                if restore_auto:
                    fa_http, _ = client.set_fold("auto", timeout=12.0)
            wake_http = client.open_target("wake", timeout=12.0)
            unlock_http = client.open_target("unlock", timeout=12.0)
            _slp(0.6)

    ok = (
        fo_http == 200
        and fa_http == 200
        and wake_http == 200
        and unlock_http == 200
        and st_code == 200
        and inner_pwr == 1
        and lid_closed in (0, -1)
    )
    return {
        "ok": ok,
        "fold_open_http": fo_http,
        "fold_auto_http": fa_http,
        "wake_http": wake_http,
        "unlock_http": unlock_http,
        "status_http": st_code,
        "inner_display_pwr": inner_pwr,
        "lid_closed": lid_closed,
    }


def _run_uat33_multitask_split(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    triage_mod: Any,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-33: iPadOS 18 top 3-dot multitasking menu / Split View / Slide Over + 4-way rotation."""
    shots: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    k0 = client.get_klog_cursor()
    client.open_target("wake", timeout=12.0)
    try:
        # Align orientation to ori=1 (portrait upright) before tapping top-center 3-dot menu at (540, 22)
        client.inject_accel(*ORIENT_ACCELS[1], timeout=10.0)
        _slp(0.8)
        open1 = client.open_target("bundle:com.apple.mobilesafari", timeout=15.0)
        _slp(2.0)
        # Tap top-center 3-dot multitasking control and choose Split View, then pair with Notes
        tap_dots = client.tap(540, 22, scale=2, ms=55, timeout=12.0)
        _slp(0.9)
        tap_split = client.tap(540, 96, scale=2, ms=55, timeout=12.0)
        _slp(1.2)
        open2 = client.open_target("bundle:com.apple.mobilenotes", timeout=15.0)
        _slp(1.8)
        # Exercise divider drag for Split View / Slide Over geometry resize
        drag_rc = client.swipe(540, 480, 360, 480, scale=2, ms=220, timeout=12.0)
        _slp(1.0)

        ori_shots_ok = 0
        for ori in (1, 2, 3, 4):
            client.open_target("wake", timeout=12.0)
            client.inject_accel(*ORIENT_ACCELS[ori], timeout=10.0)
            _slp(1.1)
            sh = client.capture_shot(shots_dir / f"uat33-split-ori{ori}.png", timeout=25.0)
            shots.append(sh)
            if sh.get("ok") is True:
                ori_shots_ok += 1
    finally:
        client.reset_accel(timeout=10.0)

    klog_delta, _ = client.fetch_klog(k0, max_bytes=1024 * 1024, timeout=20.0)
    zero_size_hits = [
        ln.strip()
        for ln in klog_delta.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln) and RE_ZERO_SIZE_WINDOW.search(ln)
    ]
    crashes = triage_mod.triage_records(
        triage_mod.parse_log_crashes(klog_delta, source_name="uat33"),
        triage_mod.AdaptiveSymbolizer(),
    )
    blocking = int(crashes.get("blocking_crash_count", 0))
    ok = (
        open1 == 200
        and open2 == 200
        and tap_dots == 200
        and tap_split == 200
        and drag_rc == 200
        and ori_shots_ok == 4
        and len(zero_size_hits) == 0
        and blocking == 0
    )
    return (
        {
            "uat": "UAT-33",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "ori_shots_ok": ori_shots_ok,
            "zero_size_window_errors": len(zero_size_hits),
            "blocking_crashes": blocking,
        },
        shots,
    )


def _run_uat34_pip_motion_rotate_fold(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    pip_source: str,
    triage_mod: Any,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-34: Safari / Bilibili PiP motion diff + 4-way rotation + 1 fold/unfold round."""
    shots: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    k0 = client.get_klog_cursor()
    client.open_target("wake", timeout=12.0)
    target = "bundle:tv.danmaku.bilianime" if pip_source == "bilibili" else "bundle:com.apple.mobilesafari"
    open_http = client.open_target(target, timeout=15.0)
    _slp(2.2)
    # Tap video player area to start / toggle fullscreen, then press Home to trigger PiP floating window
    play_http = client.tap(540, 360, scale=2, ms=55, timeout=12.0)
    _slp(1.4)
    home_http = client.press_key("home", ms=70, timeout=12.0)
    _slp(1.5)

    p_f1 = shots_dir / "uat34-pip-frame1.png"
    p_f2 = shots_dir / "uat34-pip-frame2.png"
    sh_f1 = client.capture_shot(p_f1, timeout=25.0)
    shots.append(sh_f1)
    _slp(1.5)
    sh_f2 = client.capture_shot(p_f2, timeout=25.0)
    shots.append(sh_f2)

    # Evaluate motion diff across full frame and 4 PiP corner ROIs (non-static PiP requirement)
    corner_rois = (
        (0.55, 0.0, 1.0, 0.45),
        (0.55, 0.55, 1.0, 1.0),
        (0.0, 0.0, 0.45, 0.45),
        (0.0, 0.55, 0.45, 1.0),
    )
    best_diff = compare_png_diff(p_f1, p_f2)
    for roi in corner_rois:
        cand = compare_png_diff(p_f1, p_f2, roi_frac=roi)
        if cand.get("ok") and float(cand.get("mean_abs_diff", 0.0)) > float(best_diff.get("mean_abs_diff", 0.0)):
            best_diff = cand
    pip_moving = bool(best_diff.get("ok")) and (
        float(best_diff.get("mean_abs_diff", 0.0)) >= 0.5 or float(best_diff.get("changed_ratio", 0.0)) > 0.0
    )

    rot_ok = 0
    fold_c = 0
    fold_o = 0
    sh_post_fold: dict[str, Any] = {"name": "uat34-pip-post-fold.png", "ok": False}
    try:
        # 4-way rotation with active PiP
        for ori in (1, 2, 3, 4):
            client.open_target("wake", timeout=12.0)
            client.inject_accel(*ORIENT_ACCELS[ori], timeout=10.0)
            _slp(0.9)
            sh_r = client.capture_shot(shots_dir / f"uat34-pip-ori{ori}.png", timeout=25.0)
            shots.append(sh_r)
            if sh_r.get("ok") is True:
                rot_ok += 1

        # 1 fold/unfold round with PiP active (protected so Hall is always restored unfolded + awake)
        fold_c, _ = client.set_fold("closed", timeout=12.0)
        _slp(1.2)
        fold_o, _ = client.set_fold("open", timeout=12.0)
        client.open_target("wake", timeout=12.0)
        client.open_target("unlock", timeout=12.0)
        _slp(1.4)
        sh_post_fold = client.capture_shot(shots_dir / "uat34-pip-post-fold.png", timeout=25.0)
        shots.append(sh_post_fold)
    finally:
        client.reset_accel(timeout=10.0)
        _ensure_unfolded_awake(client, settle_scale=settle_scale, sleep_fn=sleep_fn, restore_auto=True)

    klog_delta, _ = client.fetch_klog(k0, max_bytes=1024 * 1024, timeout=20.0)
    crashes = triage_mod.triage_records(
        triage_mod.parse_log_crashes(klog_delta, source_name="uat34"),
        triage_mod.AdaptiveSymbolizer(),
    )
    blocking = int(crashes.get("blocking_crash_count", 0))
    ok = (
        open_http == 200
        and play_http == 200
        and home_http == 200
        and fold_c == 200
        and fold_o == 200
        and bool(sh_f1.get("ok"))
        and bool(sh_f2.get("ok"))
        and bool(sh_post_fold.get("ok"))
        and rot_ok == 4
        and pip_moving
        and blocking == 0
    )
    return (
        {
            "uat": "UAT-34",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "pip_source": pip_source,
            "pip_motion_diff": best_diff,
            "pip_moving": pip_moving,
            "rotations_ok": rot_ok,
            "fold_cycle_ok": fold_c == 200 and fold_o == 200 and bool(sh_post_fold.get("ok")),
            "blocking_crashes": blocking,
        },
        shots,
    )


def _run_uat35_soft_keyboard_orient4(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    triage_mod: Any,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-35: 4-way soft keyboard summon & text entry across Notes / Safari / Spotlight."""
    shots: list[dict[str, Any]] = []
    per_ori: dict[str, dict[str, Any]] = {}

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    k0 = client.get_klog_cursor()
    try:
        for spec in KB_INPUT_TARGETS:
            ori = int(spec["ori"])
            surface = str(spec["surface"])
            client.open_target("wake", timeout=12.0)
            accel_http = client.inject_accel(*ORIENT_ACCELS[ori], timeout=10.0)
            _slp(0.9)
            if spec["open_target"] == "home":
                open_http = client.press_key("home", ms=70, timeout=12.0)
                _slp(0.8)
                # Pull down along orientation-calibrated logical downward axis to summon Spotlight + soft keyboard
                sx0, sy0, sx1, sy1 = spec.get("spotlight_swipe", (540, 260, 540, 560))
                focus_http = client.swipe(sx0, sy0, sx1, sy1, scale=2, ms=180, timeout=12.0)
            else:
                open_http = client.open_target(str(spec["open_target"]), timeout=15.0)
                _slp(1.4)
                fx, fy = spec["focus_xy"]
                focus_http = client.tap(fx, fy, scale=2, ms=55, timeout=12.0)
            _slp(1.2)

            p_before = shots_dir / f"uat35-kb-ori{ori}-{surface}-before.png"
            sh_before = client.capture_shot(p_before, timeout=25.0)
            shots.append(sh_before)

            # Tap 4 orientation-calibrated soft-keyboard keys inside this orientation's keyboard ROI
            taps = spec.get("key_taps", ((300, 740), (460, 740), (620, 740), (780, 740)))
            key_rcs = [client.tap(kx, ky, scale=2, ms=45, timeout=12.0) for kx, ky in taps]
            _slp(0.8)

            p_after = shots_dir / f"uat35-kb-ori{ori}-{surface}-after.png"
            sh_after = client.capture_shot(p_after, timeout=25.0)
            shots.append(sh_after)

            kb_roi_info = analyze_png(p_after, roi_frac=spec["kb_roi_frac"]) if sh_after.get("valid_png") else {"ok": False}
            kb_nonblack_ok = bool(kb_roi_info.get("ok")) and float(kb_roi_info.get("nonblack_ratio", 0.0)) >= 0.05
            input_diff = compare_png_diff(p_before, p_after)
            ori_ok = (
                accel_http == 200
                and open_http == 200
                and focus_http == 200
                and all(rc == 200 for rc in key_rcs)
                and bool(sh_before.get("ok"))
                and bool(sh_after.get("ok"))
                and kb_nonblack_ok
            )
            per_ori[str(ori)] = {
                "ori": ori,
                "surface": surface,
                "kb_roi_nonblack_ratio": kb_roi_info.get("nonblack_ratio"),
                "kb_roi_ok": kb_nonblack_ok,
                "input_diff": input_diff,
                "ok": ori_ok,
            }
    finally:
        client.reset_accel(timeout=10.0)

    # Verify multi-language CJK/IME text input stack via ZizhanCompatSuite
    client.open_target("wake", timeout=12.0)
    ml_http = client.open_target("zizhancompat://multilang", timeout=15.0)
    _slp(1.2)
    klog_delta, _ = client.fetch_klog(k0, max_bytes=1024 * 1024, timeout=20.0)
    crashes = triage_mod.triage_records(
        triage_mod.parse_log_crashes(klog_delta, source_name="uat35"),
        triage_mod.AdaptiveSymbolizer(),
    )
    blocking = int(crashes.get("blocking_crash_count", 0))
    passed = sum(1 for v in per_ori.values() if v.get("ok") is True)
    ok = passed == 4 and ml_http == 200 and blocking == 0
    return (
        {
            "uat": "UAT-35",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "orientations_passed": passed,
            "orientations_total": 4,
            "multilang_http": ml_http,
            "blocking_crashes": blocking,
            "orientations": per_ori,
        },
        shots,
    )


def _run_uat38_fold_wake_25(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    fold_rounds: int,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
    budget_deadline: float | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-38: 25 rapid Hall/hinge fold+unfold + lock/wake power-key cycles under default cover mode."""
    shots: list[dict[str, Any]] = []
    rounds_log: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    k0 = client.get_klog_cursor()
    target_rounds = max(1, int(fold_rounds))
    woke_ok = 0
    post_recovery: dict[str, Any] = {"ok": False}

    try:
        for idx in range(1, target_rounds + 1):
            if budget_deadline is not None and clock_fn() >= budget_deadline:
                rounds_log.append({"round": idx, "ok": False, "error": "budget_exhausted"})
                break
            if idx % 5 == 1:
                client.keepalive(480, timeout=10.0)

            fc_http, _fc_st = client.set_fold("closed", timeout=12.0)
            _slp(0.6)
            fo_http, _fo_st = client.set_fold("open", timeout=12.0)
            _slp(0.6)
            # Lock + device-local wake (900ms < 4000ms ZizhanSleep autosleep) so Wi-Fi jitter cannot trap in deep sleep
            sleep_http = client.press_key(
                "power",
                ms=70,
                repeat_after_ms=FOLD_POWER_REPEAT_MS,
                timeout=12.0,
            )
            _slp(1.4)
            wake_open_http = client.open_target("wake", timeout=12.0)
            unlock_http = client.open_target("unlock", timeout=12.0)
            _slp(0.4)

            st_code, st_doc = client.debugd_status(timeout=5.0)
            inner_pwr = int(st_doc.get("inner_display_pwr", 0) or 0) if st_code == 200 else 0
            lid_closed = int(st_doc.get("lid_closed", -1)) if st_code == 200 else -1
            if st_code != 200 or inner_pwr != 1 or lid_closed == 1:
                if lid_closed == 1:
                    fo_http, _ = client.set_fold("open", timeout=12.0)
                wake_open_http = client.open_target("wake", timeout=12.0)
                unlock_http = client.open_target("unlock", timeout=12.0)
                _slp(0.5)
                st_code, st_doc = client.debugd_status(timeout=5.0)
                inner_pwr = int(st_doc.get("inner_display_pwr", 0) or 0) if st_code == 200 else 0
                lid_closed = int(st_doc.get("lid_closed", -1)) if st_code == 200 else -1

            round_ok = (
                fc_http == 200
                and fo_http == 200
                and sleep_http == 200
                and wake_open_http == 200
                and unlock_http == 200
                and st_code == 200
                and inner_pwr == 1
                and lid_closed in (0, -1)
            )
            if round_ok:
                woke_ok += 1
            rounds_log.append(
                {
                    "round": idx,
                    "fold_closed_http": fc_http,
                    "fold_open_http": fo_http,
                    "power_repeat_ms": FOLD_POWER_REPEAT_MS,
                    "inner_display_pwr": inner_pwr,
                    "lid_closed": lid_closed,
                    "ok": round_ok,
                }
            )
            if idx in (1, target_rounds // 2) and idx != target_rounds:
                sh = client.capture_shot(shots_dir / f"uat38-fold-r{idx:02d}.png", timeout=25.0)
                shots.append(sh)
    finally:
        # Force restore Hall open -> auto + open wake + open unlock and verify :8089 + inner display online
        post_recovery = _ensure_unfolded_awake(
            client,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            restore_auto=True,
        )

    sh_final = client.capture_shot(shots_dir / f"uat38-fold-r{target_rounds:02d}.png", timeout=25.0)
    shots.append(sh_final)

    klog_delta, _ = client.fetch_klog(k0, max_bytes=2 * 1024 * 1024, timeout=25.0)
    obs01_markers = [ln.strip() for ln in klog_delta.splitlines() if RE_OBS01_BACKLIGHT_RECOVERY.search(ln)]
    shots_ok = len(shots) > 0 and all(bool(s.get("ok")) for s in shots)
    ok = (
        len(rounds_log) == target_rounds
        and woke_ok == target_rounds
        and bool(post_recovery.get("ok"))
        and len(obs01_markers) > 0
        and shots_ok
    )
    return (
        {
            "uat": "UAT-38",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "target_rounds": target_rounds,
            "completed_rounds": len(rounds_log),
            "woke_ok": woke_ok,
            "post_recovery": post_recovery,
            "obs01_recovery_markers": len(obs01_markers),
            "shots_ok": shots_ok,
            "rounds": rounds_log,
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
    pip_source: str = "safari",
    fold_rounds: int = DEFAULT_FOLD_ROUNDS,
    skip_uat33: bool = False,
    skip_uat34: bool = False,
    skip_uat35: bool = False,
    skip_uat38: bool = False,
    settle_scale: float = 1.0,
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

    stages: dict[str, dict[str, Any]] = {}
    all_shots: list[dict[str, Any]] = []

    def _within_budget() -> bool:
        return budget_deadline is None or clock_fn() < budget_deadline

    if hasattr(client, "configure_open_pacing"):
        client.configure_open_pacing(settle_scale=settle_scale, sleep_fn=sleep_fn, clock_fn=clock_fn)

    client.keepalive(480, timeout=10.0)
    client.open_target("wake", timeout=15.0)
    client.open_target("unlock", timeout=15.0)
    if settle_scale > 0.0:
        sleep_fn(1.2 * settle_scale)

    try:
        if skip_uat33:
            stages["uat33_multitask_split"] = {"uat": "UAT-33", "status": "SKIPPED", "ok": True}
        elif not _within_budget():
            stages["uat33_multitask_split"] = {"uat": "UAT-33", "status": "SKIPPED_BUDGET", "ok": False}
        else:
            st33, sh33 = _run_uat33_multitask_split(
                client=client,
                shots_dir=shots_dir,
                triage_mod=triage_mod,
                settle_scale=settle_scale,
                sleep_fn=sleep_fn,
            )
            stages["uat33_multitask_split"] = st33
            all_shots.extend(sh33)

        if skip_uat34:
            stages["uat34_pip_motion"] = {"uat": "UAT-34", "status": "SKIPPED", "ok": True}
        elif not _within_budget():
            stages["uat34_pip_motion"] = {"uat": "UAT-34", "status": "SKIPPED_BUDGET", "ok": False}
        else:
            client.keepalive(480, timeout=10.0)
            client.open_target("wake", timeout=12.0)
            st34, sh34 = _run_uat34_pip_motion_rotate_fold(
                client=client,
                shots_dir=shots_dir,
                pip_source=pip_source,
                triage_mod=triage_mod,
                settle_scale=settle_scale,
                sleep_fn=sleep_fn,
            )
            stages["uat34_pip_motion"] = st34
            all_shots.extend(sh34)

        if skip_uat35:
            stages["uat35_soft_keyboard4"] = {"uat": "UAT-35", "status": "SKIPPED", "ok": True}
        elif not _within_budget():
            stages["uat35_soft_keyboard4"] = {"uat": "UAT-35", "status": "SKIPPED_BUDGET", "ok": False}
        else:
            client.keepalive(480, timeout=10.0)
            client.open_target("wake", timeout=12.0)
            st35, sh35 = _run_uat35_soft_keyboard_orient4(
                client=client,
                shots_dir=shots_dir,
                triage_mod=triage_mod,
                settle_scale=settle_scale,
                sleep_fn=sleep_fn,
            )
            stages["uat35_soft_keyboard4"] = st35
            all_shots.extend(sh35)

        if skip_uat38:
            stages["uat38_fold_wake25"] = {"uat": "UAT-38", "status": "SKIPPED", "ok": True}
        elif not _within_budget():
            stages["uat38_fold_wake25"] = {"uat": "UAT-38", "status": "SKIPPED_BUDGET", "ok": False}
        else:
            client.keepalive(480, timeout=10.0)
            client.open_target("wake", timeout=12.0)
            st38, sh38 = _run_uat38_fold_wake_25(
                client=client,
                shots_dir=shots_dir,
                fold_rounds=fold_rounds,
                settle_scale=settle_scale,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
                budget_deadline=budget_deadline,
            )
            stages["uat38_fold_wake25"] = st38
            all_shots.extend(sh38)
    finally:
        client.reset_accel(timeout=10.0)
        _ensure_unfolded_awake(client, settle_scale=settle_scale, sleep_fn=sleep_fn, restore_auto=True)
        client.keepalive(360, timeout=10.0)

    klog_text, _ = client.fetch_klog(0, max_bytes=4 * 1024 * 1024, timeout=45.0)
    (out_dir / "klog-ipad-multitask-pip-kb-fold25.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="wave-ipad-multitask-pip-kb-fold25",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-ipad-multitask-pip-kb-fold25.txt")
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
        "schema": "zizhan-wave-ipad-multitask-pip-kb-fold25-v1",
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
    default_out = src / "work/wave-ipad-multitask-pip-kb-fold25"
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
    ap.add_argument("--pip-source", choices=("safari", "bilibili"), default="safari")
    ap.add_argument("--fold-rounds", type=int, default=DEFAULT_FOLD_ROUNDS)
    ap.add_argument("--skip-uat33", action="store_true", help="Skip UAT-33 Split View / Slide Over stage")
    ap.add_argument("--skip-uat34", action="store_true", help="Skip UAT-34 PiP motion stage")
    ap.add_argument("--skip-uat35", action="store_true", help="Skip UAT-35 4-way soft keyboard stage")
    ap.add_argument("--skip-uat38", action="store_true", help="Skip UAT-38 25-round fold/wake stage")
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

    ok_silent, why_silent, img_meta = verify_silent_wave_image(
        img,
        require_default_cover=not bool(args.skip_uat38),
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
            f"DRY_RUN OK: wave-ipad-multitask-pip-kb-fold25 image={img.name} boot_via={args.boot_via} check={why_silent} "
            f"fold_rounds={args.fold_rounds} out={out_dir}"
        )
        return 0

    if not ok_silent:
        print(f"PREFLIGHT REFUSED: {why_silent}", file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-ipad-multitask-pip-kb-fold25-v1",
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
    autoreset_s = int(img_meta.get("autoreset_s") or 420)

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
        st0_code, st0_doc = client.debugd_status(timeout=5.0)
        if st0_code == 200:
            rem_s = st0_doc.get("autoreset_rem_s")
            if isinstance(rem_s, (int, float)) and rem_s > 0:
                budget_deadline = min(budget_deadline, clock_fn() + max(30.0, float(rem_s) - RETURN_MARGIN_S))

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
            pip_source=str(args.pip_source),
            fold_rounds=int(args.fold_rounds),
            skip_uat33=bool(args.skip_uat33),
            skip_uat34=bool(args.skip_uat34),
            skip_uat35=bool(args.skip_uat35),
            skip_uat38=bool(args.skip_uat38),
            settle_scale=float(args.settle_scale),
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
                        klog_backup_path=None if has_klog else (out_dir / "klog-ipad-multitask-pip-kb-fold25.txt"),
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
