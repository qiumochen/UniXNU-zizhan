#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""100%-silent long-soak verification wave runner for UAT-36 (vrr60) and UAT-51 (standby120).

Two modes are supported on 8-core unattended silent images (`cpus=8`,
`zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, `zizhan_debugd=1`, zero attended
flags, zero partition writes):

  - `--mode vrr60` (UAT-36): 60-minute brightness-banded dynamic VRR (`pong_vrr=1`,
    default bands 0.15 / 0.35 / 0.65 / 0.90, 3 rounds x 5 min per band) alternating
    active 120 Hz scrolling and idle 60 Hz desktop dwell with non-black screenshot
    verification, incremental klog PONG VRR telemetry (`to60`, `to120`, `skips`,
    `errors`), hard gate (`errors == 0`, `skips == 0`, `to60 > 0`, `to120 > 0`),
    and structured `vrr_feasibility` + `vrr-feasibility.md` policy report.

  - `--mode standby120` (UAT-51): 120-minute pure standby deep-sleep drain &
    wakeup-source histogram wave (default 8 windows x 15 min, clamped automatically
    to `pong_autoreset - 180s`). Captures pre/post battery telemetry, triggers
    deep sleep via `/api/power` or `/api/input` with `repeat_after_ms` wake,
    computes `avg_standby_mw` (gate `< 1000.0 mW`) with explicit data-source
    attribution, `sleep_trans_max_s` (gate `< 0.3 s`), categorized
    `wakeup_histogram` (GIC IRQ / SPMI / GLINK / Wi-Fi / Timer), minute-level
    `standby-power-timeseries.json`, and `standby-power-report.md`.

Safety invariants:
  - Enforces `scripts/zizhan_boot_guards.py` silence + autoreset preflight.
  - Enforces single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline (NO_FASTBOOT
    immediately hard-stops without retry).
  - Enforces pre-boot cooldown/thermal checks and runtime thermal/low-battery abort.
  - Always returns to stock Android safely and triggers 1x clean `lan-rescue.py reboot`
    by default (`--skip-post-reboot` to opt out), writing `summary.json` atomically.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import http.client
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
RUNTIME_MAX_BATT_TEMP_C = 42.0
DEFAULT_MAX_THERMAL_LVL = 3
DEFAULT_MIN_BATT_MV = 3500
DEFAULT_RETURN_MARGIN_S = 180.0
MIN_STANDBY_RETURN_MARGIN_S = 180.0
DEFAULT_DEBUGD_PORT = 8089
MIN_REDLINE_CATEGORIES = 12

VRR60_DEFAULT_MIN_AUTORESET_S = 1800
STANDBY120_DEFAULT_MIN_AUTORESET_S = 3600
MAX_LONGSOAK_AUTORESET_S = 8100

# Source-verified kernel / userland sleep & wake bounds:
# - userland/zizhan-debugd18.h: /api/power is absent (404); /api/input repeat_after_ms is clamped to [500, 15000] ms
#   and runs in a userspace pthread (zdbg_delayed_input_thread) that freezes once ZizhanSleep enters SLEEP_STATE.
# - drivers/ArmDTPlatform/ZizhanSleep.h: default zizhan_autosleep_s=4s after display_off (gBootGraceS=90s with debugd).
# - drivers/ArmCpu/ArmCpu.cpp: hardware CNTV wake timer out of WFI comes solely from zizhan_sleep_wake_s /
#   platform-sleep-wake-after (0 = ARMCPU_SLEEP_NEVER -> sleeps until pong_autoreset -> ABL Fastboot!).
DEBUGD_REPEAT_AFTER_MIN_MS = 500
DEBUGD_REPEAT_AFTER_MAX_MS = 15000
DEFAULT_KERNEL_AUTOSLEEP_S = 4
DEFAULT_KERNEL_BOOT_GRACE_S = 90
SAFE_USERSPACE_REPEAT_MAX_MS = 2500
STANDBY_WINDOW_OVERHEAD_S = 35.0
VRR_MAX_IDLE_SLICE_S = 30.0
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
HID_KEEPALIVE_TAP_XY = (8, 480)

DEFAULT_BRIGHTNESS_BANDS: tuple[float, ...] = (0.15, 0.35, 0.65, 0.90)
LOW_BRIGHTNESS_LOCK_THRESHOLD = 0.35
DEFAULT_VRR_ROUNDS_PER_BAND = 3
DEFAULT_VRR_ROUND_S = 300.0
DEFAULT_VRR_ACTIVE_SWIPES = 6
DEFAULT_VRR_IDLE_DWELL_S = 4.0

DEFAULT_STANDBY_WINDOWS = 8
DEFAULT_STANDBY_WINDOW_SLEEP_S = 900.0
DEFAULT_BATTERY_CAPACITY_MAH = 4500.0
DEFAULT_MAX_STANDBY_MW = 1000.0
DEFAULT_MAX_SLEEP_TRANS_S = 0.3

VRR_SCROLL_APPS: tuple[str, ...] = (
    "bundle:com.apple.mobilesafari",
    "bundle:com.apple.mobilenotes",
    "bundle:com.apple.Preferences",
    "bundle:tv.danmaku.bilianime",
    "bundle:com.apple.mobileslideshow",
)

RE_BOOT_ARGS_ECHO = re.compile(
    r"^\s*(?:boot-args\s*=|DARWINBOOT24:|kern\.(?:zizhan_)?bootargs\b|ZIZHAN_BOOT_ARGS:)",
    re.IGNORECASE,
)
RE_WIFI_MHI_TELEMETRY = re.compile(r"PongWifi:\s+MHI\s+dev_state\b", re.IGNORECASE)

# --- VRR klog regexes ---
RE_VRR_ENABLED = re.compile(r"PONG VRR:\s+(?:opt-in\s+)?enabled\b", re.IGNORECASE)
RE_VRR_TARGET = re.compile(
    r"PONG VRR:\s+target=(\d+)\s+res=(\d+)\s+cur=(\d+)\s+to60=(\d+)\s+to120=(\d+)\s+skips=(\d+)\s+q=(\d+)"
)
RE_VRR_SUMMARY = re.compile(
    r"PONG VRR:\s+summary\b[^\r\n]*?\bto60=(\d+)[^\r\n]*?\bto120=(\d+)"
    r"(?:[^\r\n]*?\bskips=(\d+))?(?:[^\r\n]*?\berrors=(\d+))?",
    re.IGNORECASE,
)
RE_VRR_LEGACY_SWITCH = re.compile(r"PONG VRR:[^\r\n]*?(?:switch|rate|hz|->)[^\r\n]*", re.IGNORECASE)

# --- Standby / Battery / Power / Sleep / Wakeup klog regexes ---
RE_SLEEP_BATT = re.compile(
    r"ZIZHAN_SLEEP_BATT:[^\r\n]*?\bdeep_sleep_ma=(-?\d+)\s+deep_sleep_mw=(-?\d+)"
)
RE_PONG_BATTERY = re.compile(
    r"PongBattery:\s+(?P<pct>\d+)%\s+(?P<mv>\d+)mV\s+(?P<ma>-?\d+)mA\s+"
    r"temp\s+(?P<temp>-?\d+)\s+flags\s+0x\w+\s+usb\s+(?P<usb>-?\d+)"
    r"(?:[^\r\n]*?\bin\s+(?P<vin>-?\d+)mV\s+(?P<iin>-?\d+)mA)?"
)
RE_PONG_POWER_PMIC = re.compile(
    r"(?:PONG POWER|PMIC)[^\r\n]*?(?:"
    r"\bmw=(?P<mw>\d+(?:\.\d+)?)"
    r"|\b(?:vbat|mv)=(?P<mv>\d+)(?:mV)?[^\r\n]*?\b(?:ibat|ma)=(?P<ma>-?\d+)(?:mA)?"
    r"|\b(?:ibat|ma)=(?P<ma2>-?\d+)(?:mA)?[^\r\n]*?\b(?:vbat|mv)=(?P<mv2>\d+)(?:mV)?"
    r")",
    re.IGNORECASE,
)
RE_SLEEP_TRANS_EVENT = re.compile(
    r"(?:\[System Event\]\s+\[(\d+)\]\s+\[INFO\]\s+\[Subsystem:\s+iopmrd\]\s+"
    r"\[Event:\s+(Start|Finish) Power State Trans\.\]\s+\(ON_STATE->SLEEP_STATE,[^\r\n]*?\bgen\s+(\d+),)"
    r"|(ZIZHAN_SLEEP:\s+(?:ABORTED|WILL_NOT_SLEEP)\b|PMRD:\s+platform sleep cancelled)"
)
RE_SLEEP_TRANS_DIRECT = re.compile(
    r"(?:sleep_trans_ms=(?P<ms>\d+(?:\.\d+)?)|sleep_trans_s=(?P<sec>\d+(?:\.\d+)?))",
    re.IGNORECASE,
)
RE_ZIZHAN_SLEEP_WOKE = re.compile(
    r"ZIZHAN_SLEEP:\s+WOKE\s+source=(\S+)\s+intid=(\d+)\s+asleep_ms=(\d+)"
)
RE_GENERIC_WAKE_LINE = re.compile(
    r"(?:wake(?:up)?[\s_:-]+(?:source|reason|irq|src)|"
    r"ZIZHAN_SLEEP:\s+WOKE|"
    r"GIC[^\r\n]*wake|"
    r"SPMI[^\r\n]*wake|"
    r"GLINK[^\r\n]*wake|"
    r"(?:PongWifi|ath11k|MHI)[^\r\n]*wake|"
    r"(?:CNTV|RTC|timer|alarm)[^\r\n]*wake)",
    re.IGNORECASE,
)
RE_INTID = re.compile(r"\b(?:intid|irq)=?(\d+)\b", re.IGNORECASE)
RE_WAKE_SRC = re.compile(r"\b(?:source|reason|src)=([A-Za-z0-9_.:/-]+)", re.IGNORECASE)


def now_cst() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S CST")


def _write_json_atomic(path: Path, obj: Any) -> None:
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


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = text.encode("utf-8")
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
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_sibling_module(script_name: str):
    path = Path(__file__).resolve().parent / script_name
    mod_name = "zizhan_longsoak_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_longsoak_boot_guards")


def _default_run_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


def _normalize_temp_c(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if abs(val) >= 1000.0:
        return round(val / 100.0, 2)
    if abs(val) >= 100.0:
        return round(val / 10.0, 2)
    return round(val, 2)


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


def analyze_png(path: Path, *, luma_thresh: int = 12) -> dict[str, Any]:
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
    for y in range(0, h, step_y):
        row_base = y * w * 3
        for x in range(0, w, step_x):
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


def verify_wave_image(
    image_path: Path,
    *,
    mode: str,
    min_autoreset: int | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Validate silent unattended 8-core image invariants for `vrr60` or `standby120`."""
    meta: dict[str, Any] = {
        "mode": mode,
        "cpus": None,
        "autoreset_s": None,
        "pong_vrr": None,
        "sleep_wake_s": 0,
        "autosleep_s": DEFAULT_KERNEL_AUTOSLEEP_S,
        "boot_grace_s": DEFAULT_KERNEL_BOOT_GRACE_S,
        "sources": [],
    }
    if mode not in ("vrr60", "standby120"):
        return False, f"unsupported mode {mode!r}", meta
    if not image_path.is_file():
        return False, f"missing boot image: {image_path}", meta

    attended_path_re = re.compile(r"(?<!un)attended", re.IGNORECASE)
    if attended_path_re.search(image_path.name) or attended_path_re.search(image_path.parent.name):
        return False, f"refused attended image path: {image_path.parent.name}/{image_path.name}", meta

    guards = _load_boot_guards()
    tokens, sources = _extract_image_bootarg_tokens(image_path, guards)
    meta["sources"] = sources
    if not tokens:
        return False, f"missing unixnu.toml / chosen-bootargs metadata for {image_path.name}", meta

    for tok in tokens:
        ckey = guards.canonical_bootarg_key(tok).lower()
        if ckey == "attended" or (ckey.endswith("_attended") and guards.parse_u32_bootarg(tok) != 0):
            return False, f"forbidden attended boot-arg token {tok!r} in {image_path.name}", meta

    default_min_ar = VRR60_DEFAULT_MIN_AUTORESET_S if mode == "vrr60" else STANDBY120_DEFAULT_MIN_AUTORESET_S
    eff_min_ar = int(default_min_ar if min_autoreset is None else min_autoreset)
    if not (60 <= eff_min_ar <= MAX_LONGSOAK_AUTORESET_S):
        return False, f"invalid --min-autoreset={eff_min_ar} (expected 60..{MAX_LONGSOAK_AUTORESET_S})", meta

    try:
        autoreset_s = guards.validate_unattended_args(
            tokens,
            attended=False,
            min_autoreset=eff_min_ar,
            max_autoreset=MAX_LONGSOAK_AUTORESET_S,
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

    # Match ArmCpu.cpp:321-323 first-wins precedence: platform-sleep-wake-after -> zizhan_sleep_wake_s
    sleep_wake_s = guards.lookup_uint_bootarg(tokens, "platform-sleep-wake-after", None)
    if sleep_wake_s is None:
        sleep_wake_s = guards.lookup_uint_bootarg(tokens, "zizhan_sleep_wake_s", 0)
    autosleep_s = guards.lookup_uint_bootarg(tokens, "zizhan_autosleep_s", DEFAULT_KERNEL_AUTOSLEEP_S)
    boot_grace_s = guards.lookup_uint_bootarg(tokens, "zizhan_sleep_boot_grace_s", DEFAULT_KERNEL_BOOT_GRACE_S)
    meta["sleep_wake_s"] = int(sleep_wake_s or 0)
    meta["autosleep_s"] = int(autosleep_s if autosleep_s is not None else DEFAULT_KERNEL_AUTOSLEEP_S)
    meta["boot_grace_s"] = min(300, int(boot_grace_s if boot_grace_s is not None else DEFAULT_KERNEL_BOOT_GRACE_S))

    if mode == "vrr60":
        vrr_matches = guards.lookup_all_uint_bootargs(tokens, "pong_vrr")
        if not vrr_matches or any(val != 1 for _tok, val in vrr_matches):
            return (
                False,
                f"vrr60 requires explicit pong_vrr=1 in {image_path.name} (got {vrr_matches!r})",
                meta,
            )
        meta["pong_vrr"] = 1

    extra_desc = ", pong_vrr=1" if mode == "vrr60" else f", sleep_wake_s={meta['sleep_wake_s']}s"
    return True, f"ok (mode={mode}, cpus=8, autoreset={autoreset_s}s{extra_desc}, {', '.join(sources)})", meta


def resolve_standby_sleep_plan(
    *,
    autoreset_s: int,
    return_margin_s: float,
    windows: int,
    requested_window_sleep_s: float,
    kernel_sleep_wake_s: int,
    autosleep_s: int = DEFAULT_KERNEL_AUTOSLEEP_S,
    boot_grace_s: int = DEFAULT_KERNEL_BOOT_GRACE_S,
) -> dict[str, Any]:
    """Align standby120 window duration & wake mechanism to kernel ArmCpu/ZizhanSleep/zizhand limits.

    Ensures the final wakeup always leaves >= 180 s before `pong_autoreset` so `zctl reboot android`
    never loses the race into ABL Fastboot.
    """
    eff_return_margin_s = max(MIN_STANDBY_RETURN_MARGIN_S, float(return_margin_s))
    usable_s = max(0.0, float(autoreset_s) - eff_return_margin_s)
    req_windows = max(1, int(windows))
    req_sleep_s = max(0.5, float(requested_window_sleep_s))
    k_wake_s = max(0, int(kernel_sleep_wake_s))
    k_autosleep_s = max(1, int(autosleep_s))
    k_boot_grace_s = max(0, int(boot_grace_s))

    if k_wake_s > 0:
        per_win_cost_s = float(k_wake_s) + float(k_autosleep_s) + STANDBY_WINDOW_OVERHEAD_S
        avail_for_windows = max(0.0, usable_s - float(k_boot_grace_s))
        max_safe_windows = int(avail_for_windows // per_win_cost_s) if per_win_cost_s > 0 else 0
        eff_windows = min(req_windows, max(0, max_safe_windows))
        return {
            "wake_mechanism": "kernel_cntv_timer",
            "safe_for_unattended_live": eff_windows >= 1,
            "kernel_sleep_wake_s": k_wake_s,
            "autosleep_s": k_autosleep_s,
            "boot_grace_s": k_boot_grace_s,
            "effective_window_sleep_s": float(k_wake_s),
            "effective_windows": eff_windows,
            "max_safe_windows": max_safe_windows,
            "repeat_after_ms": 0,
            "debugd_repeat_max_ms": DEBUGD_REPEAT_AFTER_MAX_MS,
            "safe_userspace_repeat_max_ms": SAFE_USERSPACE_REPEAT_MAX_MS,
            "effective_return_margin_s": eff_return_margin_s,
            "block_reason": (
                ""
                if eff_windows >= 1
                else f"kernel_sleep_wake_s={k_wake_s}s + overhead exceeds autoreset={autoreset_s}s - margin={eff_return_margin_s}s"
            ),
        }

    req_ms = int(round(req_sleep_s * 1000.0))
    if req_ms <= SAFE_USERSPACE_REPEAT_MAX_MS:
        clamped_ms = max(DEBUGD_REPEAT_AFTER_MIN_MS, min(SAFE_USERSPACE_REPEAT_MAX_MS, req_ms))
        per_win_cost_s = (clamped_ms / 1000.0) + 15.0
        max_safe_windows = int(usable_s // per_win_cost_s) if per_win_cost_s > 0 else 0
        eff_windows = min(req_windows, max(0, max_safe_windows))
        return {
            "wake_mechanism": "userspace_repeat_pre_willsleep",
            "safe_for_unattended_live": eff_windows >= 1,
            "kernel_sleep_wake_s": 0,
            "autosleep_s": k_autosleep_s,
            "boot_grace_s": k_boot_grace_s,
            "effective_window_sleep_s": round(clamped_ms / 1000.0, 3),
            "effective_windows": eff_windows,
            "max_safe_windows": max_safe_windows,
            "repeat_after_ms": clamped_ms,
            "debugd_repeat_max_ms": DEBUGD_REPEAT_AFTER_MAX_MS,
            "safe_userspace_repeat_max_ms": SAFE_USERSPACE_REPEAT_MAX_MS,
            "effective_return_margin_s": eff_return_margin_s,
            "block_reason": "",
        }

    return {
        "wake_mechanism": "blocked_no_kernel_wake_timer",
        "safe_for_unattended_live": False,
        "kernel_sleep_wake_s": 0,
        "autosleep_s": k_autosleep_s,
        "boot_grace_s": k_boot_grace_s,
        "effective_window_sleep_s": round(SAFE_USERSPACE_REPEAT_MAX_MS / 1000.0, 3),
        "effective_windows": 0,
        "max_safe_windows": 0,
        "repeat_after_ms": SAFE_USERSPACE_REPEAT_MAX_MS,
        "debugd_repeat_max_ms": DEBUGD_REPEAT_AFTER_MAX_MS,
        "safe_userspace_repeat_max_ms": SAFE_USERSPACE_REPEAT_MAX_MS,
        "effective_return_margin_s": eff_return_margin_s,
        "block_reason": (
            f"image has zizhan_sleep_wake_s=0 while window_sleep_s={req_sleep_s}s exceeds pre-WILL_SLEEP "
            f"safe repeat_after_ms cap ({SAFE_USERSPACE_REPEAT_MAX_MS}ms; debugd hard max={DEBUGD_REPEAT_AFTER_MAX_MS}ms, "
            f"ZizhanSleep autosleep={k_autosleep_s}s freezes userspace threads); repackage with zizhan_sleep_wake_s=<sec> "
            "for unattended <1W deep sleep without trapping into ABL Fastboot"
        ),
    }


def parse_brightness_bands(raw: str) -> list[float]:
    parts = [p.strip() for p in (raw or "").split(",") if p.strip()]
    if not parts:
        return list(DEFAULT_BRIGHTNESS_BANDS)
    out: list[float] = []
    for p in parts:
        val = float(p)
        if not (0.05 <= val <= 1.0):
            raise ValueError(f"brightness band {val} out of range [0.05, 1.0]")
        out.append(round(val, 3))
    return out


# ---------------------------------------------------------------------------
# UAT-36 (vrr60) Klog Parsing & Feasibility Evaluation
# ---------------------------------------------------------------------------


def _filter_non_bootargs_klog(klog_text: str) -> str:
    return "\n".join(ln for ln in (klog_text or "").splitlines() if not RE_BOOT_ARGS_ECHO.search(ln))


def parse_vrr_klog(klog_text: str) -> dict[str, Any]:
    """Parse PONG VRR telemetry (`to60`, `to120`, `skips`, `errors`) from klog."""
    clean_klog = _filter_non_bootargs_klog(klog_text)
    enabled = bool(RE_VRR_ENABLED.search(clean_klog))
    target_hits = list(RE_VRR_TARGET.finditer(clean_klog))
    to60 = max((int(m.group(4)) for m in target_hits), default=0)
    to120 = max((int(m.group(5)) for m in target_hits), default=0)
    skips = max((int(m.group(6)) for m in target_hits), default=0)
    res_errors = sum(1 for m in target_hits if int(m.group(2)) != 0)
    quarantines = sum(1 for m in target_hits if int(m.group(7)) != 0)

    summary_errors = 0
    for ms in RE_VRR_SUMMARY.finditer(clean_klog):
        to60 = max(to60, int(ms.group(1)))
        to120 = max(to120, int(ms.group(2)))
        if ms.group(3) is not None:
            skips = max(skips, int(ms.group(3)))
        if ms.group(4) is not None:
            summary_errors = max(summary_errors, int(ms.group(4)))

    legacy_lines = RE_VRR_LEGACY_SWITCH.findall(clean_klog)
    legacy_errors = sum(
        1
        for ln in legacy_lines
        if re.search(r"\bres=[1-9]|\bskips=[1-9]|\b(?:fail|failed|error|timeout)\b", ln, re.IGNORECASE)
    )
    errors = res_errors + quarantines + summary_errors + legacy_errors
    hard_gate_ok = errors == 0 and skips == 0 and to60 > 0 and to120 > 0
    return {
        "enabled": enabled,
        "target_events": len(target_hits),
        "to60": to60,
        "to120": to120,
        "skips": skips,
        "res_errors": res_errors,
        "quarantines": quarantines,
        "legacy_errors": legacy_errors,
        "errors": errors,
        "hard_gate_ok": hard_gate_ok,
    }


def build_vrr_feasibility(
    band_records: list[dict[str, Any]],
    overall_vrr: dict[str, Any],
    shots: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build structured `vrr_feasibility` policy evaluation across brightness bands."""
    low_bands: list[dict[str, Any]] = []
    mid_high_bands: list[dict[str, Any]] = []
    for rec in band_records:
        lvl = float(rec.get("brightness", 0.0))
        entry = {
            "brightness": lvl,
            "brightness_pct": int(round(lvl * 100)),
            "zone": "low_lt_35pct" if lvl < LOW_BRIGHTNESS_LOCK_THRESHOLD else "mid_high_ge_35pct",
            "l18_gamma_jump_risk": lvl < LOW_BRIGHTNESS_LOCK_THRESHOLD,
            "rounds_completed": int(rec.get("rounds_completed", 0)),
            "to60_delta": int(rec.get("to60_delta", 0)),
            "to120_delta": int(rec.get("to120_delta", 0)),
            "skips_delta": int(rec.get("skips_delta", 0)),
            "errors_delta": int(rec.get("errors_delta", 0)),
            "shots_ok": int(rec.get("shots_ok", 0)),
            "shots_total": int(rec.get("shots_total", 0)),
            "brightness_applied": bool(rec.get("brightness_applied", False)),
            "recommended_mode": "lock_120hz" if lvl < LOW_BRIGHTNESS_LOCK_THRESHOLD else "dynamic_vrr_60_120hz",
        }
        if lvl < LOW_BRIGHTNESS_LOCK_THRESHOLD:
            low_bands.append(entry)
        else:
            mid_high_bands.append(entry)

    all_shots_ok = len(shots) > 0 and all(bool(s.get("ok")) for s in shots)
    hard_gate_ok = bool(overall_vrr.get("hard_gate_ok"))
    mid_high_clean = (
        all(b["skips_delta"] == 0 and b["errors_delta"] == 0 for b in mid_high_bands)
        if mid_high_bands
        else hard_gate_ok
    )

    if hard_gate_ok and all_shots_ok and mid_high_clean:
        recommendation = "lock_120hz_below_35pct_dynamic_vrr_at_or_above_35pct"
        policy_summary_zh = (
            "建议采用分段策略：低亮度 (<35%) 锁 120 Hz 防止 L18 面板伽马跳变，"
            "中高亮度 (>=35%) 开启 60<->120 Hz 动态 VRR。"
        )
    else:
        recommendation = "hold_vrr_disabled_pending_fix"
        policy_summary_zh = (
            "本轮 VRR 硬门禁或非黑抓图未全绿，暂不建议开启默认 VRR；"
            "修复异常后再复测低亮度 (<35%) 锁 120 Hz + 中高亮度 (>=35%) 动态 VRR 策略。"
        )

    return {
        "schema": "zizhan-uat36-vrr-feasibility-v1",
        "hard_gate_ok": hard_gate_ok,
        "shots_all_nonblack": all_shots_ok,
        "low_brightness_threshold": LOW_BRIGHTNESS_LOCK_THRESHOLD,
        "overall_vrr": overall_vrr,
        "policy_recommendation": recommendation,
        "policy_summary_zh": policy_summary_zh,
        "bands": low_bands + mid_high_bands,
        "low_bands_summary": {
            "count": len(low_bands),
            "to60_delta_total": sum(b["to60_delta"] for b in low_bands),
            "to120_delta_total": sum(b["to120_delta"] for b in low_bands),
            "skips_delta_total": sum(b["skips_delta"] for b in low_bands),
            "errors_delta_total": sum(b["errors_delta"] for b in low_bands),
            "policy": "lock_120hz_prevent_l18_gamma_jump",
        },
        "mid_high_bands_summary": {
            "count": len(mid_high_bands),
            "to60_delta_total": sum(b["to60_delta"] for b in mid_high_bands),
            "to120_delta_total": sum(b["to120_delta"] for b in mid_high_bands),
            "skips_delta_total": sum(b["skips_delta"] for b in mid_high_bands),
            "errors_delta_total": sum(b["errors_delta"] for b in mid_high_bands),
            "policy": "enable_dynamic_vrr_60_120hz",
        },
    }


def format_vrr_feasibility_md(feasibility: dict[str, Any]) -> str:
    ov = feasibility.get("overall_vrr") or {}
    lines = [
        "# UAT-36 (`vrr60`) 分亮度档位动态 VRR 可行性评估报告",
        "",
        f"- 硬门禁结论：`{'PASS' if feasibility.get('hard_gate_ok') else 'FAIL'}`"
        f"（`to60={ov.get('to60', 0)}`, `to120={ov.get('to120', 0)}`, "
        f"`skips={ov.get('skips', 0)}`, `errors={ov.get('errors', 0)}`）",
        f"- 截屏非黑核验：`{'PASS' if feasibility.get('shots_all_nonblack') else 'FAIL'}`",
        f"- 推荐策略：`{feasibility.get('policy_recommendation')}`",
        f"- 结论说明：{feasibility.get('policy_summary_zh')}",
        "",
        "## 分亮度档位切换统计",
        "",
        "| 亮度档 | 区间分类 | 完成轮次 | to60 增量 | to120 增量 | skips 增量 | errors 增量 | 非黑抓图 | 建议模式 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for b in feasibility.get("bands") or []:
        lines.append(
            f"| {b['brightness']:.2f} ({b['brightness_pct']}%) | {b['zone']} | {b['rounds_completed']} | "
            f"{b['to60_delta']} | {b['to120_delta']} | {b['skips_delta']} | {b['errors_delta']} | "
            f"{b['shots_ok']}/{b['shots_total']} | `{b['recommended_mode']}` |"
        )
    lines.extend(
        [
            "",
            "## L18 面板分段策略说明",
            "",
            "- **低亮度 `< 35%`**：锁 `120 Hz`，避免 OLED L18 面板在低灰阶 60<->120 Hz 切换时出现可感知伽马/亮度跳变。",
            "- **中高亮度 `>= 35%`**：开启 `60 <-> 120 Hz` 动态 VRR，在静止阅读/桌面停留期降频至 60 Hz 省电，在滚动/动画期即时切回 120 Hz。",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# UAT-51 (standby120) Klog Parsing, Power Slope & Wakeup Histogram
# ---------------------------------------------------------------------------


def _match_wakeup_category(text: str) -> str | None:
    probe = text.lower()
    if any(k in probe for k in ("spmi", "pmic", "pon", "pwrkey", "power_key", "key_power")):
        return "SPMI_PMIC"
    if any(k in probe for k in ("glink", "adsp", "slpi", "ipcc", "smd", "rpmh")):
        return "GLINK_IPC"
    if any(k in probe for k in ("wifi", "wlan", "ath11k", "pongwifi", "mhi", "pcie")):
        return "WIFI"
    if any(k in probe for k in ("timer", "cntv", "rtc", "alarm", "tick", "wdt", "watchdog")):
        return "TIMER_RTC"
    if any(k in probe for k in ("gic", "irq", "intid", "spi", "ppi", "gpio")):
        return "GIC_IRQ"
    return None


def _classify_wakeup_source(line: str, source_name: str = "") -> str:
    if source_name:
        by_src = _match_wakeup_category(source_name)
        if by_src is not None:
            return by_src
    # Strip standard ZIZHAN_SLEEP telemetry counters (`ticks=... wdt_pings=...`) so they do not misclassify IRQ wakes as TIMER_RTC.
    cleaned = re.sub(r"\b(?:ticks|wdt_pings|asleep_ms|entries|spurious|masked|cpu_off_fail)=\d+\b", "", line)
    return _match_wakeup_category(cleaned) or "OTHER"


def parse_wakeup_histogram(klog_text: str) -> dict[str, Any]:
    """Aggregate wakeup events in klog into categorized & sorted wakeup_histogram."""
    cat_counts: Counter[str] = Counter()
    sig_counts: Counter[str] = Counter()
    woke_events: list[dict[str, Any]] = []

    for raw_line in klog_text.splitlines():
        line = raw_line.strip()
        if not line or RE_BOOT_ARGS_ECHO.search(line) or RE_WIFI_MHI_TELEMETRY.search(line):
            continue
        mw = RE_ZIZHAN_SLEEP_WOKE.search(line)
        if mw:
            src = mw.group(1)
            intid = int(mw.group(2))
            asleep_ms = int(mw.group(3))
            cat = _classify_wakeup_source(line, src)
            sig = f"{cat}:{src}:intid={intid}"
            cat_counts[cat] += 1
            sig_counts[sig] += 1
            woke_events.append(
                {
                    "category": cat,
                    "source": src,
                    "intid": intid,
                    "asleep_ms": asleep_ms,
                }
            )
            continue
        if RE_GENERIC_WAKE_LINE.search(line):
            ms = RE_WAKE_SRC.search(line)
            mi = RE_INTID.search(line)
            src = ms.group(1) if ms else "line"
            intid = int(mi.group(1)) if mi else None
            cat = _classify_wakeup_source(line, src)
            sig = f"{cat}:{src}:intid={intid}" if intid is not None else f"{cat}:{src}"
            cat_counts[cat] += 1
            sig_counts[sig] += 1

    sorted_cats = sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    sorted_sigs = sorted(sig_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return {
        "total_wakeups": sum(cat_counts.values()),
        "zizhan_sleep_woke_count": len(woke_events),
        "by_category": dict(sorted_cats),
        "top_sources": [{"signature": k, "count": v} for k, v in sorted_sigs[:20]],
        "asleep_ms_total": sum(e["asleep_ms"] for e in woke_events),
    }


def parse_sleep_transitions(klog_text: str) -> dict[str, Any]:
    """Parse ON_STATE->SLEEP_STATE transition durations (s) from klog."""
    pending_start: dict[int, int] = {}
    durations_s: list[float] = []
    aborted = 0
    for m in RE_SLEEP_TRANS_EVENT.finditer(klog_text):
        if m.group(4):
            aborted += 1
            if pending_start:
                pending_start.pop(max(pending_start), None)
            continue
        tick = int(m.group(1))
        kind = m.group(2)
        gen = int(m.group(3))
        if kind == "Start":
            pending_start[gen] = tick
        elif kind == "Finish" and gen in pending_start:
            dt = tick - pending_start.pop(gen)
            if dt >= 0:
                durations_s.append(round(dt / 19_200_000.0, 4))

    for md in RE_SLEEP_TRANS_DIRECT.finditer(klog_text):
        if md.group("ms") is not None:
            durations_s.append(round(float(md.group("ms")) / 1000.0, 4))
        elif md.group("sec") is not None:
            durations_s.append(round(float(md.group("sec")), 4))

    return {
        "sleep_trans_count": len(durations_s),
        "sleep_trans_unfinished": len(pending_start),
        "sleep_trans_aborted": aborted,
        "sleep_trans_durations_s": durations_s,
        "sleep_trans_max_s": round(max(durations_s), 4) if durations_s else 0.0,
    }


def parse_standby_power_klog(klog_text: str) -> dict[str, Any]:
    """Extract battery, ZIZHAN_SLEEP_BATT, and PONG POWER/PMIC power samples from klog."""
    sleep_batt_mw: list[float] = []
    sleep_batt_ma: list[float] = []
    for ma_s, mw_s in RE_SLEEP_BATT.findall(klog_text):
        sleep_batt_ma.append(abs(float(ma_s)))
        sleep_batt_mw.append(abs(float(mw_s)))

    pong_power_mw: list[float] = []
    for mp in RE_PONG_POWER_PMIC.finditer(klog_text):
        if mp.group("mw") is not None:
            pong_power_mw.append(abs(float(mp.group("mw"))))
        elif mp.group("mv") is not None and mp.group("ma") is not None:
            pong_power_mw.append(round(abs(float(mp.group("mv")) * float(mp.group("ma"))) / 1000.0, 2))
        elif mp.group("mv2") is not None and mp.group("ma2") is not None:
            pong_power_mw.append(round(abs(float(mp.group("mv2")) * float(mp.group("ma2"))) / 1000.0, 2))

    batt_samples: list[dict[str, Any]] = []
    for mb in RE_PONG_BATTERY.finditer(klog_text):
        pct = int(mb.group("pct"))
        mv = int(mb.group("mv"))
        ma = int(mb.group("ma"))
        temp_c = _normalize_temp_c(int(mb.group("temp")))
        usb = int(mb.group("usb"))
        mw = round((mv * abs(ma)) / 1000.0, 2) if ma != 0 else None
        batt_samples.append(
            {
                "batt_pct": pct,
                "batt_mv": mv,
                "batt_ma": ma,
                "temp_c": temp_c,
                "usb": usb,
                "power_mw": mw,
            }
        )

    return {
        "sleep_batt_mw": sleep_batt_mw,
        "sleep_batt_ma": sleep_batt_ma,
        "pong_power_mw": pong_power_mw,
        "batt_samples": batt_samples,
    }


def analyze_standby_experiment(
    *,
    windows: list[dict[str, Any]],
    klog_text: str,
    total_sleep_s: float,
    battery_capacity_mah: float = DEFAULT_BATTERY_CAPACITY_MAH,
    max_standby_mw: float = DEFAULT_MAX_STANDBY_MW,
    max_sleep_trans_s: float = DEFAULT_MAX_SLEEP_TRANS_S,
) -> dict[str, Any]:
    """Compute UAT-51 standby power, sleep_trans_max_s, wakeup_histogram, and minute timeseries."""
    power_klog = parse_standby_power_klog(klog_text)
    sleep_trans = parse_sleep_transitions(klog_text)
    wakeup_hist = parse_wakeup_histogram(klog_text)

    # Determine avg_standby_mw with explicit, honest data-source precedence
    avg_standby_mw: float | None = None
    power_source = "unavailable"
    status_mws: list[float] = []
    mv_points: list[float] = []
    pct_points: list[float] = []
    for w in windows:
        for side in ("pre", "post"):
            rec = w.get(side) or {}
            mv = rec.get("batt_mv")
            ma = rec.get("batt_ma")
            pct = rec.get("batt_pct")
            if isinstance(mv, (int, float)) and mv > 0:
                mv_points.append(float(mv))
            if isinstance(pct, (int, float)) and pct >= 0:
                pct_points.append(float(pct))
            if isinstance(mv, (int, float)) and mv > 0 and isinstance(ma, (int, float)) and ma != 0:
                status_mws.append(round((float(mv) * abs(float(ma))) / 1000.0, 2))

    klog_batt_mws = [float(s["power_mw"]) for s in power_klog["batt_samples"] if s.get("power_mw") is not None]
    if not mv_points:
        mv_points = [float(s["batt_mv"]) for s in power_klog["batt_samples"] if s.get("batt_mv")]
    if not pct_points:
        pct_points = [float(s["batt_pct"]) for s in power_klog["batt_samples"] if s.get("batt_pct") is not None]

    if power_klog["sleep_batt_mw"]:
        avg_standby_mw = round(sum(power_klog["sleep_batt_mw"]) / len(power_klog["sleep_batt_mw"]), 2)
        power_source = "klog_zizhan_sleep_batt_mw"
    elif power_klog["pong_power_mw"]:
        avg_standby_mw = round(sum(power_klog["pong_power_mw"]) / len(power_klog["pong_power_mw"]), 2)
        power_source = "klog_pong_power_pmic"
    elif status_mws:
        avg_standby_mw = round(sum(status_mws) / len(status_mws), 2)
        power_source = "status_batt_mv_ma"
    elif klog_batt_mws:
        avg_standby_mw = round(sum(klog_batt_mws) / len(klog_batt_mws), 2)
        power_source = "klog_pong_battery_mv_ma"
    elif len(pct_points) >= 2 and total_sleep_s > 0 and pct_points[0] >= pct_points[-1]:
        delta_pct = max(0.0, pct_points[0] - pct_points[-1])
        avg_v = (sum(mv_points) / len(mv_points)) / 1000.0 if mv_points else 3.85
        hours = max(total_sleep_s / 3600.0, 1.0 / 3600.0)
        energy_mwh = (delta_pct / 100.0) * float(battery_capacity_mah) * avg_v
        avg_standby_mw = round(energy_mwh / hours, 2)
        power_source = "derived_soc_capacity_slope"
    elif len(mv_points) >= 2 and total_sleep_s > 0:
        # Fallback OCV approximation over ~800 mV active Li-ion span (4.30 V -> 3.50 V)
        delta_mv = max(0.0, mv_points[0] - mv_points[-1])
        est_frac = min(1.0, delta_mv / 800.0)
        avg_v = (mv_points[0] + mv_points[-1]) / 2000.0
        hours = max(total_sleep_s / 3600.0, 1.0 / 3600.0)
        avg_standby_mw = round((est_frac * float(battery_capacity_mah) * avg_v) / hours, 2)
        power_source = "derived_voltage_slope_fallback"

    # Build minute-level timeseries across total_sleep_s (at least 1 minute per window)
    timeseries: list[dict[str, Any]] = []
    minute_idx = 0
    for w_idx, w in enumerate(windows, start=1):
        w_dur_s = max(60.0, float(w.get("actual_sleep_s") or w.get("planned_sleep_s") or 60.0))
        n_mins = max(1, int(round(w_dur_s / 60.0)))
        pre = w.get("pre") or {}
        post = w.get("post") or {}
        mv0 = pre.get("batt_mv")
        mv1 = post.get("batt_mv") if post.get("batt_mv") is not None else mv0
        ma0 = pre.get("batt_ma")
        ma1 = post.get("batt_ma") if post.get("batt_ma") is not None else ma0
        pct0 = pre.get("batt_pct")
        pct1 = post.get("batt_pct") if post.get("batt_pct") is not None else pct0
        t0 = pre.get("temp_c")
        t1 = post.get("temp_c") if post.get("temp_c") is not None else t0
        w_mw = w.get("window_power_mw")
        if w_mw is None:
            w_mw = avg_standby_mw
        w_wakes = int(w.get("wakeups_count") or 0)
        for m in range(n_mins):
            frac = (m + 1) / float(n_mins)
            mv_i = round(mv0 + (mv1 - mv0) * frac, 1) if isinstance(mv0, (int, float)) and isinstance(mv1, (int, float)) else mv0
            ma_i = round(ma0 + (ma1 - ma0) * frac, 1) if isinstance(ma0, (int, float)) and isinstance(ma1, (int, float)) else ma0
            pct_i = round(pct0 + (pct1 - pct0) * frac, 2) if isinstance(pct0, (int, float)) and isinstance(pct1, (int, float)) else pct0
            tc_i = round(t0 + (t1 - t0) * frac, 2) if isinstance(t0, (int, float)) and isinstance(t1, (int, float)) else t0
            timeseries.append(
                {
                    "minute_idx": minute_idx,
                    "window": w_idx,
                    "elapsed_min": minute_idx + 1,
                    "batt_mv": mv_i,
                    "batt_ma": ma_i,
                    "batt_pct": pct_i,
                    "temp_c": tc_i,
                    "power_mw": w_mw,
                    "power_source": w.get("power_source") or power_source,
                    "wakeups_in_window": w_wakes if m == n_mins - 1 else 0,
                }
            )
            minute_idx += 1

    sleep_trans_max_s = float(sleep_trans["sleep_trans_max_s"])
    power_gate_ok = avg_standby_mw is not None and 0.0 <= avg_standby_mw < float(max_standby_mw)
    sleep_trans_gate_ok = (
        sleep_trans["sleep_trans_unfinished"] == 0
        and sleep_trans_max_s < float(max_sleep_trans_s)
        and (sleep_trans["sleep_trans_count"] > 0 or wakeup_hist["zizhan_sleep_woke_count"] > 0)
    )

    return {
        "schema": "zizhan-uat51-standby120-v1",
        "avg_standby_mw": avg_standby_mw,
        "max_standby_mw_gate": float(max_standby_mw),
        "power_gate_ok": power_gate_ok,
        "power_data_source": power_source,
        "sleep_trans_max_s": sleep_trans_max_s,
        "max_sleep_trans_s_gate": float(max_sleep_trans_s),
        "sleep_trans_gate_ok": sleep_trans_gate_ok,
        "sleep_trans": sleep_trans,
        "wakeup_histogram": wakeup_hist,
        "batt_mv_start": mv_points[0] if mv_points else None,
        "batt_mv_end": mv_points[-1] if mv_points else None,
        "batt_pct_start": pct_points[0] if pct_points else None,
        "batt_pct_end": pct_points[-1] if pct_points else None,
        "total_sleep_s": round(float(total_sleep_s), 2),
        "timeseries_minutes": len(timeseries),
        "timeseries": timeseries,
        "ok": power_gate_ok and sleep_trans_gate_ok,
    }


def format_standby_power_report_md(analysis: dict[str, Any], windows: list[dict[str, Any]]) -> str:
    wh = analysis.get("wakeup_histogram") or {}
    lines = [
        "# UAT-51 (`standby120`) 2 小时纯待机深睡功耗与唤醒源剖析报告",
        "",
        f"- 平均待机功耗：`{analysis.get('avg_standby_mw')} mW`"
        f"（门禁 `< {analysis.get('max_standby_mw_gate')} mW` -> "
        f"`{'PASS' if analysis.get('power_gate_ok') else 'FAIL'}`，来源：`{analysis.get('power_data_source')}`）",
        f"- 最大睡眠切换耗时：`{analysis.get('sleep_trans_max_s')} s`"
        f"（门禁 `< {analysis.get('max_sleep_trans_s_gate')} s` -> "
        f"`{'PASS' if analysis.get('sleep_trans_gate_ok') else 'FAIL'}`）",
        f"- 电量区间：`{analysis.get('batt_pct_start')}% -> {analysis.get('batt_pct_end')}%`，"
        f"电压区间：`{analysis.get('batt_mv_start')} mV -> {analysis.get('batt_mv_end')} mV`，"
        f"总待机时长：`{analysis.get('total_sleep_s')} s`（分钟级样本 `{analysis.get('timeseries_minutes')}` 条）",
        "",
        "## 分窗口待机采样",
        "",
        "| 窗口 | 计划(s) | 实际(s) | 睡前(mV/mA/%) | 醒后(mV/mA/%) | 估算功耗(mW) | 睡眠方式 | 窗口唤醒数 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for w in windows:
        pre = w.get("pre") or {}
        post = w.get("post") or {}
        lines.append(
            f"| {w.get('window')} | {w.get('planned_sleep_s')} | {w.get('actual_sleep_s')} | "
            f"{pre.get('batt_mv')}/{pre.get('batt_ma')}/{pre.get('batt_pct')}% | "
            f"{post.get('batt_mv')}/{post.get('batt_ma')}/{post.get('batt_pct')}% | "
            f"{w.get('window_power_mw')} | `{w.get('sleep_method')}` | {w.get('wakeups_count', 0)} |"
        )

    lines.extend(
        [
            "",
            "## 唤醒源直方图 (`wakeup_histogram`)",
            "",
            f"- 总唤醒事件：`{wh.get('total_wakeups', 0)}`（`ZIZHAN_SLEEP: WOKE`：`{wh.get('zizhan_sleep_woke_count', 0)}`）",
            "",
            "| 唤醒源分类 | 次数 |",
            "| --- | --- |",
        ]
    )
    by_cat = wh.get("by_category") or {}
    if by_cat:
        for cat, cnt in by_cat.items():
            lines.append(f"| `{cat}` | {cnt} |")
    else:
        lines.append("| (none) | 0 |")

    top_sources = wh.get("top_sources") or []
    if top_sources:
        lines.extend(["", "### Top 唤醒签名", ""])
        for item in top_sources[:10]:
            lines.append(f"- `{item['signature']}`: {item['count']}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Device HTTP Client (:8089)
# ---------------------------------------------------------------------------


class LongSoakClient:
    """Direct no-proxy HTTP client to `:8089` (`zizhand`) with circuit breaker."""

    def __init__(
        self,
        host: str,
        *,
        debugd_port: int = DEFAULT_DEBUGD_PORT,
        token: str = "",
        timeout: float = 15.0,
        max_consec_fail: int = 3,
        settle_scale: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host = host
        self.debugd_port = int(debugd_port)
        self.token = token
        self.timeout = float(timeout)
        self.max_consec_fail = int(max_consec_fail)
        self.consec_fail = 0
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

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        check_breaker: bool = False,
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
                data = resp.read()
                self.consec_fail = 0
                return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, data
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
            self.consec_fail = 0
            return int(exc.code), {}, err_body
        except (OSError, http.client.HTTPException) as exc:
            self.consec_fail += 1
            if check_breaker and self.consec_fail >= self.max_consec_fail:
                raise RuntimeError(f"circuit_breaker:{self.consec_fail}_consecutive_failures:{exc}") from exc
            return 0, {}, repr(exc).encode("utf-8", errors="replace")

    def debugd_status(self, *, timeout: float = 6.0, check_breaker: bool = False) -> tuple[int, dict[str, Any]]:
        code, _hdrs, raw = self.request("GET", "/api/status", timeout=timeout, check_breaker=check_breaker)
        if code == 404:
            code, _hdrs, raw = self.request("GET", "/health", timeout=timeout, check_breaker=check_breaker)
        if code != 200 or not raw:
            return code, {}
        try:
            doc = json.loads(raw.decode("utf-8", errors="replace"))
            return code, doc if isinstance(doc, dict) else {}
        except ValueError:
            return code, {}

    def keepalive(self, seconds: int = 1800, *, timeout: float = 10.0) -> int:
        code, _, _ = self.request("POST", "/api/keepalive", {"seconds": int(seconds)}, timeout=timeout)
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
        code, _, _ = self.request("POST", "/api/open", {"target": target}, timeout=timeout)
        self._last_open_ts = self._open_clock_fn()
        self._last_open_target = str(target or "")
        return code

    def tap(self, x: int, y: int, *, scale: int = 2, ms: int = 20, panel: str = "inner", timeout: float = 12.0) -> int:
        code, _, _ = self.request(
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
        ms: int = 200,
        steps: int = 12,
        panel: str = "inner",
        timeout: float = 12.0,
    ) -> int:
        code, _, _ = self.request(
            "POST",
            "/api/input",
            {
                "op": "swipe",
                "panel": panel,
                "x0": int(x0),
                "y0": int(y0),
                "x1": int(x1),
                "y1": int(y1),
                "ms": int(ms),
                "steps": int(steps),
            },
            timeout=timeout,
        )
        return code

    def press_key(
        self,
        name: str,
        *,
        ms: int = 80,
        repeat_after_ms: int = 0,
        timeout: float = 12.0,
    ) -> int:
        params: dict[str, Any] = {"op": "key", "name": name, "ms": int(ms)}
        if repeat_after_ms > 0:
            params["repeat_after_ms"] = int(repeat_after_ms)
        code, _, _ = self.request("POST", "/api/input", params, timeout=timeout)
        return code

    def set_brightness(self, level: float) -> dict[str, Any]:
        """Set display backlight brightness via :8089, or record register snapshot without crashing."""
        lvl = max(0.05, min(1.0, float(level)))
        lvl_255 = int(round(lvl * 255))
        for path, params in (
            ("/api/backlight", {"level": f"{lvl:.2f}"}),
            ("/api/brightness", {"level": f"{lvl:.2f}"}),
            ("/api/sysctl", {"name": "kern.zizhan_backlight_level", "value": str(lvl_255)}),
        ):
            code, _, raw = self.request("POST", path, params, timeout=8.0)
            if code == 200:
                return {
                    "applied": True,
                    "method": path,
                    "target_level": round(lvl, 3),
                    "response": raw.decode("utf-8", errors="replace")[:160],
                }
        # Fallback: snapshot current brightness/backlight status without crashing
        snap: dict[str, Any] = {}
        sc, st = self.debugd_status(timeout=5.0)
        if sc == 200:
            for k in ("backlight", "backlight_level", "brightness", "inner_display_pwr"):
                if k in st:
                    snap[k] = st[k]
        gc, _, graw = self.request("GET", "/api/sysctl", {"name": "kern.zizhan_backlight_level"}, timeout=5.0)
        if gc == 200 and graw:
            snap["sysctl_backlight"] = graw.decode("utf-8", errors="replace").strip()[:120]
        return {
            "applied": False,
            "method": "snapshot_fallback",
            "target_level": round(lvl, 3),
            "snapshot": snap,
        }

    def trigger_deep_sleep(self, sleep_s: float, *, kernel_sleep_wake_s: int = 0) -> dict[str, Any]:
        """Request deep sleep aligned to kernel CNTV wake timer or safe pre-WILL_SLEEP userspace repeat.

        Never sends an un-wakable `press_key("power", repeat_after_ms=0)` when `kernel_sleep_wake_s == 0`,
        because `ZizhanSleep.h` freezes userspace threads and turns off Wi-Fi 4 s after display-off, which
        would trap the phone in deep sleep until `pong_autoreset` drops it into ABL Fastboot.
        """
        k_wake_s = max(0, int(kernel_sleep_wake_s))
        if k_wake_s > 0:
            rc = self.press_key("power", ms=80, repeat_after_ms=0, timeout=10.0)
            return {
                "ok": rc == 200,
                "method": "kernel_cntv_timer_power_key",
                "repeat_after_ms": 0,
                "kernel_sleep_wake_s": k_wake_s,
                "http": rc,
                "auto_wake": True,
            }

        req_ms = max(DEBUGD_REPEAT_AFTER_MIN_MS, int(round(max(0.5, float(sleep_s)) * 1000.0)))
        code, _, _raw = self.request(
            "POST",
            "/api/power",
            {"op": "sleep", "repeat_after_ms": req_ms},
            timeout=10.0,
        )
        if code == 200:
            return {
                "ok": True,
                "method": "api_power_repeat",
                "repeat_after_ms": req_ms,
                "kernel_sleep_wake_s": 0,
                "http": code,
                "auto_wake": True,
            }

        # Real zizhand lacks /api/power (404), clamps /api/input repeat_after_ms to [500, 15000] ms,
        # and ZizhanSleep.h enters SLEEP_STATE (~4 s after screen-off), freezing zdbg_delayed_input_thread.
        # Only pre-WILL_SLEEP repeat_after_ms <= SAFE_USERSPACE_REPEAT_MAX_MS (2500 ms) is safe without
        # a kernel zizhan_sleep_wake_s hardware CNTV timer.
        if DEBUGD_REPEAT_AFTER_MIN_MS <= req_ms <= SAFE_USERSPACE_REPEAT_MAX_MS:
            rc = self.press_key("power", ms=80, repeat_after_ms=req_ms, timeout=10.0)
            return {
                "ok": rc == 200,
                "method": "api_input_power_repeat_pre_willsleep",
                "repeat_after_ms": req_ms,
                "kernel_sleep_wake_s": 0,
                "http": rc,
                "auto_wake": True,
            }

        return {
            "ok": False,
            "method": "refused_unbounded_deep_sleep",
            "repeat_after_ms": 0,
            "kernel_sleep_wake_s": 0,
            "http": 0,
            "auto_wake": False,
            "error": (
                f"refused_unbounded_deep_sleep:req_ms={req_ms}>"
                f"safe_pre_willsleep_max_ms={SAFE_USERSPACE_REPEAT_MAX_MS}"
                f"(debugd_max_ms={DEBUGD_REPEAT_AFTER_MAX_MS},kernel_sleep_wake_s=0)"
            ),
        }

    def capture_shot(
        self,
        out_path: Path,
        *,
        panel: str = "inner",
        scale: int = 2,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        code, _hdrs, raw = self.request(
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

    def fetch_klog(self, since: int = 0, *, max_bytes: int = 6 * 1024 * 1024, timeout: float = 30.0) -> tuple[str, int]:
        cursor = max(0, int(since))
        buf = bytearray()
        snapshot_end: int | None = None
        for _ in range(256):
            code, hdrs, raw = self.request(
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


# ---------------------------------------------------------------------------
# Runtime Helpers (Thermal/Battery Guard, Doctor/Triage, Sessions)
# ---------------------------------------------------------------------------


def _extract_batt_snapshot(status: dict[str, Any], klog_chunk: str = "") -> dict[str, Any]:
    pct = status.get("batt_soc_pct", status.get("batt_pct"))
    mv = status.get("batt_mv")
    ma = status.get("batt_ma")
    temp_c = _normalize_temp_c(status.get("batt_temp_dc", status.get("temp_dc")))
    cpu_lvl = status.get("cpu_thermal_lvl")
    gpu_lvl = status.get("gpu_thermal_lvl")

    if klog_chunk:
        pk = parse_standby_power_klog(klog_chunk)
        if pk["batt_samples"]:
            last = pk["batt_samples"][-1]
            if pct is None:
                pct = last["batt_pct"]
            if mv is None:
                mv = last["batt_mv"]
            if ma is None:
                ma = last["batt_ma"]
            if temp_c is None:
                temp_c = last["temp_c"]

    return {
        "batt_pct": pct,
        "batt_mv": mv,
        "batt_ma": ma,
        "temp_c": temp_c,
        "cpu_thermal_lvl": cpu_lvl,
        "gpu_thermal_lvl": gpu_lvl,
    }


def _check_runtime_safety(
    snap: dict[str, Any],
    *,
    max_thermal_lvl: int,
    runtime_max_batt_temp_c: float,
    min_batt_mv: int,
) -> str | None:
    cpu_lvl = snap.get("cpu_thermal_lvl")
    if isinstance(cpu_lvl, (int, float)) and int(cpu_lvl) >= int(max_thermal_lvl):
        return f"thermal_abort:cpu_thermal_lvl={int(cpu_lvl)}>={int(max_thermal_lvl)}"
    temp_c = snap.get("temp_c")
    if isinstance(temp_c, (int, float)) and float(temp_c) > float(runtime_max_batt_temp_c):
        return f"thermal_abort:batt_temp_c={float(temp_c):.1f}>{float(runtime_max_batt_temp_c):.1f}"
    mv = snap.get("batt_mv")
    if isinstance(mv, (int, float)) and int(mv) > 0 and int(mv) < int(min_batt_mv):
        return f"low_battery_abort:batt_mv={int(mv)}<{int(min_batt_mv)}"
    return None


def _run_doctor_and_triage(
    klog_text: str,
    out_dir: Path,
    *,
    label: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    triage_mod = _load_sibling_module("zizhan-crash-triage.py")

    doctor_rep = doctor_mod.analyze_klog(klog_text.encode("latin-1", errors="replace"), label=label)
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name=f"klog-{label}.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    doc_verdict = str(doctor_rep.get("overall_verdict") or doctor_rep.get("verdict") or "")
    redlines = doctor_rep.get("redlines") or {}
    if isinstance(redlines, dict):
        cats = redlines.get("categories") if isinstance(redlines.get("categories"), dict) else redlines
        redline_categories = len(cats)
        redline_hits = sum(int(v.get("count", 0)) for v in cats.values() if isinstance(v, dict))
    else:
        redline_categories = 0
        redline_hits = 0 if doc_verdict == "PASS" else 1

    blocking_crashes = int(triage_rep.get("blocking_crash_count", 0))
    meta = {
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
        "redline_categories": redline_categories,
        "doctor_ok": doc_verdict == "PASS" and redline_hits == 0 and redline_categories >= MIN_REDLINE_CATEGORIES,
        "crash_count": int(triage_rep.get("crash_count", 0)),
        "blocking_crash_count": blocking_crashes,
        "triage_ok": blocking_crashes == 0,
    }
    return doctor_rep, triage_rep, meta


def run_vrr60_session(
    *,
    client: LongSoakClient,
    out_dir: Path,
    brightness_bands: list[float] | tuple[float, ...] = DEFAULT_BRIGHTNESS_BANDS,
    rounds_per_band: int = DEFAULT_VRR_ROUNDS_PER_BAND,
    round_s: float = DEFAULT_VRR_ROUND_S,
    active_swipes: int = DEFAULT_VRR_ACTIVE_SWIPES,
    idle_dwell_s: float = DEFAULT_VRR_IDLE_DWELL_S,
    max_thermal_lvl: int = DEFAULT_MAX_THERMAL_LVL,
    runtime_max_batt_temp_c: float = RUNTIME_MAX_BATT_TEMP_C,
    min_batt_mv: int = DEFAULT_MIN_BATT_MV,
    settle_scale: float = 1.0,
    budget_deadline: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Execute UAT-36 brightness-banded VRR60 session and emit vrr-feasibility.md."""
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    if hasattr(client, "configure_open_pacing"):
        client.configure_open_pacing(settle_scale=settle_scale, sleep_fn=sleep_fn, clock_fn=clock_fn)

    client.keepalive(3600, timeout=10.0)
    client.open_target("wake", timeout=15.0)
    client.open_target("unlock", timeout=15.0)
    _slp(1.2)

    klog_parts: list[str] = []
    klog_cursor = 0
    chunk0, klog_cursor = client.fetch_klog(klog_cursor, timeout=20.0)
    if chunk0:
        klog_parts.append(chunk0)

    prev_vrr = parse_vrr_klog("".join(klog_parts))
    band_records: list[dict[str, Any]] = []
    all_shots: list[dict[str, Any]] = []
    abort_reason = ""
    total_rounds_done = 0
    vrr_wake_pulses = 1
    hid_keepalive_taps = 0

    def _sleep_vrr_idle_guarded(
        total_s: float,
        *,
        band_idx: int,
        round_idx: int,
        stop_quietly_on_budget: bool = False,
    ) -> str:
        """Dwell in <=30s slices (preserving >=8s pure idle windows for 120->60Hz VRR) with edge HID keepalive."""
        nonlocal vrr_wake_pulses, hid_keepalive_taps
        if settle_scale <= 0.0 or total_s <= 0.0:
            return ""
        rem = float(total_s)
        since_keepalive = 0.0
        while rem > 0.5:
            if budget_deadline is not None:
                budget_left = budget_deadline - clock_fn()
                if budget_left <= 0.5:
                    if stop_quietly_on_budget:
                        return ""
                    return f"budget_deadline_band_{band_idx}_round_{round_idx}"
                rem = min(rem, budget_left)
            slice_s = min(rem, VRR_MAX_IDLE_SLICE_S)
            sleep_fn(slice_s * settle_scale)
            rem -= slice_s
            since_keepalive += slice_s
            # Pulse wake + harmless left-edge HID tap AFTER completing the >=8s idle slice so
            # 120->60Hz VRR downshift completes undisturbed while resetting iPadOS 2-min idle timer.
            client.open_target("wake", timeout=12.0)
            client.tap(HID_KEEPALIVE_TAP_XY[0], HID_KEEPALIVE_TAP_XY[1], scale=2, ms=20, timeout=12.0)
            vrr_wake_pulses += 1
            hid_keepalive_taps += 1
            if since_keepalive >= 90.0:
                client.keepalive(1800, timeout=10.0)
                since_keepalive = 0.0
            if rem > 0.5:
                sc_i, st_i = client.debugd_status(timeout=6.0)
                if sc_i != 200 or st_i.get("uptime_ms") is None:
                    return f"disconnect_band_{band_idx}_round_{round_idx}_dwell"
                s_err = _check_runtime_safety(
                    _extract_batt_snapshot(st_i),
                    max_thermal_lvl=max_thermal_lvl,
                    runtime_max_batt_temp_c=runtime_max_batt_temp_c,
                    min_batt_mv=min_batt_mv,
                )
                if s_err:
                    return s_err
        return ""

    for b_idx, level in enumerate(brightness_bands, start=1):
        if abort_reason:
            break
        if budget_deadline is not None and clock_fn() >= budget_deadline:
            abort_reason = f"budget_deadline_reached_before_band_{b_idx}"
            break

        br_res = client.set_brightness(level)
        band_shots: list[dict[str, Any]] = []
        band_rounds = 0
        band_to60_start = prev_vrr["to60"]
        band_to120_start = prev_vrr["to120"]
        band_skips_start = prev_vrr["skips"]
        band_errors_start = prev_vrr["errors"]

        for r in range(1, max(1, int(rounds_per_band)) + 1):
            if budget_deadline is not None and clock_fn() >= budget_deadline:
                abort_reason = f"budget_deadline_band_{b_idx}_round_{r}"
                break

            r_t0 = clock_fn()
            client.keepalive(1800, timeout=10.0)
            client.open_target("wake", timeout=12.0)
            vrr_wake_pulses += 1
            st_code, st_doc = client.debugd_status(timeout=6.0)
            if st_code != 200 or st_doc.get("uptime_ms") is None:
                abort_reason = f"disconnect_band_{b_idx}_round_{r}"
                break

            snap = _extract_batt_snapshot(st_doc)
            safety_err = _check_runtime_safety(
                snap,
                max_thermal_lvl=max_thermal_lvl,
                runtime_max_batt_temp_c=runtime_max_batt_temp_c,
                min_batt_mv=min_batt_mv,
            )
            if safety_err:
                abort_reason = safety_err
                break

            # Active 120 Hz scroll burst
            app = VRR_SCROLL_APPS[(total_rounds_done) % len(VRR_SCROLL_APPS)]
            client.open_target(app, timeout=15.0)
            _slp(0.8)
            for s in range(max(1, int(active_swipes))):
                if s % 2 == 0:
                    client.swipe(1080, 1450, 1080, 480, ms=220, steps=12)
                else:
                    client.swipe(1080, 480, 1080, 1450, ms=220, steps=12)
                _slp(0.35)

            # Idle 60 Hz desktop dwell (>=4s uninterrupted window, chunked at <=30s if long)
            client.press_key("home", ms=75)
            dwell_abort = _sleep_vrr_idle_guarded(idle_dwell_s, band_idx=b_idx, round_idx=r)
            if dwell_abort:
                abort_reason = dwell_abort
                break

            if r == 1 or r == rounds_per_band:
                pct_tag = int(round(level * 100))
                sh = client.capture_shot(shots_dir / f"vrr60-b{pct_tag:02d}-r{r:02d}.png", timeout=25.0)
                band_shots.append(sh)
                all_shots.append(sh)

            # Fill remaining round budget in <=30s wake-guarded idle slices (never >120s unattended!)
            if settle_scale > 0.0 and round_s > 0.0:
                rem_round = round_s - (clock_fn() - r_t0)
                if budget_deadline is not None:
                    rem_round = min(rem_round, max(0.0, budget_deadline - clock_fn()))
                if rem_round > 0.5:
                    fill_abort = _sleep_vrr_idle_guarded(
                        rem_round,
                        band_idx=b_idx,
                        round_idx=r,
                        stop_quietly_on_budget=True,
                    )
                    if fill_abort:
                        abort_reason = fill_abort
                        break

            chunk_r, klog_cursor = client.fetch_klog(klog_cursor, timeout=20.0)
            if chunk_r:
                klog_parts.append(chunk_r)
            band_rounds += 1
            total_rounds_done += 1

        cur_vrr = parse_vrr_klog("".join(klog_parts))
        band_records.append(
            {
                "band_index": b_idx,
                "brightness": round(float(level), 3),
                "brightness_applied": bool(br_res.get("applied")),
                "brightness_method": br_res.get("method"),
                "brightness_snapshot": br_res.get("snapshot"),
                "rounds_completed": band_rounds,
                "to60_delta": max(0, cur_vrr["to60"] - band_to60_start),
                "to120_delta": max(0, cur_vrr["to120"] - band_to120_start),
                "skips_delta": max(0, cur_vrr["skips"] - band_skips_start),
                "errors_delta": max(0, cur_vrr["errors"] - band_errors_start),
                "shots_ok": sum(1 for s in band_shots if s.get("ok") is True),
                "shots_total": len(band_shots),
            }
        )
        prev_vrr = cur_vrr

    # Final wake + keepalive + incremental klog flush
    client.open_target("wake", timeout=12.0)
    client.keepalive(600, timeout=10.0)
    chunk_end, klog_cursor = client.fetch_klog(klog_cursor, timeout=30.0)
    if chunk_end:
        klog_parts.append(chunk_end)
    full_klog = "".join(klog_parts)
    _write_text_atomic(out_dir / "klog-vrr60.txt", full_klog)

    overall_vrr = parse_vrr_klog(full_klog)
    feasibility = build_vrr_feasibility(band_records, overall_vrr, all_shots)
    _write_json_atomic(out_dir / "vrr-feasibility.json", feasibility)
    _write_text_atomic(out_dir / "vrr-feasibility.md", format_vrr_feasibility_md(feasibility))

    doctor_rep, triage_rep, dt_meta = _run_doctor_and_triage(full_klog, out_dir, label="vrr60")

    failure_reasons: list[str] = []
    if abort_reason:
        failure_reasons.append(abort_reason)
    if not overall_vrr["hard_gate_ok"]:
        failure_reasons.append(
            f"vrr_hard_gate_failed:to60={overall_vrr['to60']},to120={overall_vrr['to120']},"
            f"skips={overall_vrr['skips']},errors={overall_vrr['errors']}"
        )
    if not all_shots or any(s.get("ok") is not True for s in all_shots):
        failure_reasons.append("vrr60_black_or_missing_shots")
    if not dt_meta["doctor_ok"]:
        failure_reasons.append(
            f"klog_doctor_failed:verdict={dt_meta['doctor_verdict']},hits={dt_meta['redline_hits']}"
        )
    if not dt_meta["triage_ok"]:
        failure_reasons.append(f"crash_triage_blocking:{dt_meta['blocking_crash_count']}")

    ok = len(failure_reasons) == 0
    return {
        "schema": "zizhan-wave-vrr60-v1",
        "mode": "vrr60",
        "uat": "UAT-36",
        "rounds_completed": total_rounds_done,
        "rounds_target": len(brightness_bands) * max(1, int(rounds_per_band)),
        "wake_pulses": vrr_wake_pulses,
        "hid_keepalive_taps": hid_keepalive_taps,
        "abort_reason": abort_reason,
        "klog_bytes": len(full_klog),
        "vrr_metrics": overall_vrr,
        "vrr_feasibility": feasibility,
        "shots": all_shots,
        "klog_doctor": {
            "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
            "redline_hits": dt_meta["redline_hits"],
            "redline_categories": dt_meta["redline_categories"],
        },
        "crash_triage": {
            "crash_count": triage_rep.get("crash_count", 0),
            "blocking_crash_count": triage_rep.get("blocking_crash_count", 0),
            "telemetry_bg_crash_count": triage_rep.get("telemetry_bg_crash_count", 0),
        },
        "failure_reasons": failure_reasons,
        "wave_verdict": {"ok": ok, "failure_reasons": failure_reasons},
    }


def run_standby120_session(
    *,
    client: LongSoakClient,
    out_dir: Path,
    windows: int = DEFAULT_STANDBY_WINDOWS,
    window_sleep_s: float = DEFAULT_STANDBY_WINDOW_SLEEP_S,
    kernel_sleep_wake_s: int = 0,
    autosleep_s: int = DEFAULT_KERNEL_AUTOSLEEP_S,
    boot_grace_s: int = DEFAULT_KERNEL_BOOT_GRACE_S,
    battery_capacity_mah: float = DEFAULT_BATTERY_CAPACITY_MAH,
    max_standby_mw: float = DEFAULT_MAX_STANDBY_MW,
    max_sleep_trans_s: float = DEFAULT_MAX_SLEEP_TRANS_S,
    max_thermal_lvl: int = DEFAULT_MAX_THERMAL_LVL,
    runtime_max_batt_temp_c: float = RUNTIME_MAX_BATT_TEMP_C,
    min_batt_mv: int = DEFAULT_MIN_BATT_MV,
    settle_scale: float = 1.0,
    budget_deadline: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Execute UAT-51 standby120 deep-sleep drain & wakeup-source histogram session."""
    out_dir.mkdir(parents=True, exist_ok=True)

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    if hasattr(client, "configure_open_pacing"):
        client.configure_open_pacing(settle_scale=settle_scale, sleep_fn=sleep_fn, clock_fn=clock_fn)

    k_wake_s = max(0, int(kernel_sleep_wake_s))
    k_autosleep_s = max(1, int(autosleep_s))
    k_boot_grace_s = max(0, int(boot_grace_s))

    client.open_target("wake", timeout=12.0)
    klog_parts: list[str] = []
    klog_cursor = 0
    chunk0, klog_cursor = client.fetch_klog(klog_cursor, timeout=20.0)
    if chunk0:
        klog_parts.append(chunk0)

    win_count = max(1, int(windows))
    win_records: list[dict[str, Any]] = []
    abort_reason = ""
    stopped_for_return_margin = False
    total_sleep_s = 0.0

    for w_idx in range(1, win_count + 1):
        client.keepalive(int(max(600, (k_wake_s if k_wake_s > 0 else window_sleep_s) + 300)), timeout=10.0)
        sc_pre, st_pre = client.debugd_status(timeout=8.0)
        if sc_pre != 200 or st_pre.get("uptime_ms") is None:
            abort_reason = f"disconnect_pre_window_{w_idx}"
            break

        uptime_s = float(st_pre.get("uptime_ms") or 0) / 1000.0
        boot_grace_rem_s = max(0.0, float(k_boot_grace_s) - uptime_s) if (w_idx == 1 and k_wake_s > 0) else 0.0

        rem_budget: float | None = None
        if budget_deadline is not None:
            rem_budget = budget_deadline - clock_fn()

        if k_wake_s > 0:
            # Hardware CNTV timer in ArmCpu.cpp always sleeps for fixed `k_wake_s` seconds;
            # never shrink `eff_sleep_s` below `k_wake_s`, and refuse launching a window that could
            # intrude into the final >=180s return margin before pong_autoreset!
            eff_sleep_s = float(k_wake_s)
            need_s = eff_sleep_s + float(k_autosleep_s) + STANDBY_WINDOW_OVERHEAD_S + boot_grace_rem_s
            if rem_budget is not None and rem_budget < need_s:
                if win_records:
                    stopped_for_return_margin = True
                else:
                    abort_reason = (
                        f"budget_deadline_insufficient_window_{w_idx}:rem={rem_budget:.1f}s<need={need_s:.1f}s"
                    )
                break
        else:
            eff_sleep_s = float(window_sleep_s)
            if rem_budget is not None:
                if rem_budget <= 20.0:
                    if win_records:
                        stopped_for_return_margin = True
                    else:
                        abort_reason = f"budget_deadline_reached_window_{w_idx}"
                    break
                remaining_windows = max(1, win_count - w_idx + 1)
                max_share = max(0.5, (rem_budget - 15.0) / float(remaining_windows))
                eff_sleep_s = min(eff_sleep_s, max_share)

        k_pre, klog_cursor = client.fetch_klog(klog_cursor, timeout=20.0)
        if k_pre:
            klog_parts.append(k_pre)
        pre_snap = _extract_batt_snapshot(st_pre, k_pre)
        safety_err = _check_runtime_safety(
            pre_snap,
            max_thermal_lvl=max_thermal_lvl,
            runtime_max_batt_temp_c=runtime_max_batt_temp_c,
            min_batt_mv=min_batt_mv,
        )
        if safety_err:
            abort_reason = safety_err
            break

        sl_t0 = clock_fn()
        sleep_cmd = client.trigger_deep_sleep(eff_sleep_s, kernel_sleep_wake_s=k_wake_s)
        if not sleep_cmd.get("ok"):
            abort_reason = str(sleep_cmd.get("error") or f"sleep_trigger_failed_window_{w_idx}:http={sleep_cmd.get('http')}")
            break

        if settle_scale > 0.0 and eff_sleep_s > 0.0:
            extra_s = (float(k_autosleep_s) if k_wake_s > 0 else 0.0) + 1.5
            sleep_fn((eff_sleep_s + extra_s) * settle_scale)

        # Wait for post-wake debugd reconnection (account for boot_grace on window 1 under CNTV timer)
        reconn_ok = False
        st_post: dict[str, Any] = {}
        reconn_window_s = max(45.0, boot_grace_rem_s + 45.0) if settle_scale > 0.0 else 2.0
        reconn_dl = clock_fn() + reconn_window_s
        max_polls = max(30, int(reconn_window_s / 1.5) + 5)
        for _ in range(max_polls):
            sc_post, st_post = client.debugd_status(timeout=6.0)
            if sc_post == 200 and st_post.get("uptime_ms") is not None:
                reconn_ok = True
                break
            if clock_fn() >= reconn_dl:
                break
            _slp(1.5)

        if not reconn_ok:
            abort_reason = f"wake_reconnect_lost_window_{w_idx}"
            break

        # Keep screen & Wi-Fi awake while sampling post-wake telemetry and before next window/return
        client.open_target("wake", timeout=12.0)
        client.keepalive(int(max(600, eff_sleep_s + 300)), timeout=10.0)

        actual_sleep_s = round(max(eff_sleep_s if settle_scale == 0.0 else (clock_fn() - sl_t0), 0.1), 2)
        total_sleep_s += actual_sleep_s

        k_post, klog_cursor = client.fetch_klog(klog_cursor, timeout=25.0)
        if k_post:
            klog_parts.append(k_post)
        post_snap = _extract_batt_snapshot(st_post, k_post)

        # Estimate window-local power & wakeups
        w_pk = parse_standby_power_klog(k_post)
        w_wh = parse_wakeup_histogram(k_post)
        w_mw: float | None = None
        w_src = "window_inherited"
        if w_pk["sleep_batt_mw"]:
            w_mw = round(sum(w_pk["sleep_batt_mw"]) / len(w_pk["sleep_batt_mw"]), 2)
            w_src = "klog_zizhan_sleep_batt_mw"
        elif w_pk["pong_power_mw"]:
            w_mw = round(sum(w_pk["pong_power_mw"]) / len(w_pk["pong_power_mw"]), 2)
            w_src = "klog_pong_power_pmic"
        elif isinstance(post_snap.get("batt_mv"), (int, float)) and isinstance(post_snap.get("batt_ma"), (int, float)) and post_snap["batt_ma"] != 0:
            w_mw = round((float(post_snap["batt_mv"]) * abs(float(post_snap["batt_ma"]))) / 1000.0, 2)
            w_src = "status_batt_mv_ma"

        win_records.append(
            {
                "window": w_idx,
                "planned_sleep_s": round(eff_sleep_s, 2),
                "actual_sleep_s": actual_sleep_s,
                "sleep_method": sleep_cmd.get("method"),
                "repeat_after_ms": sleep_cmd.get("repeat_after_ms"),
                "kernel_sleep_wake_s": k_wake_s,
                "pre": pre_snap,
                "post": post_snap,
                "window_power_mw": w_mw,
                "power_source": w_src,
                "wakeups_count": int(w_wh["total_wakeups"]),
            }
        )

        post_safety_err = _check_runtime_safety(
            post_snap,
            max_thermal_lvl=max_thermal_lvl,
            runtime_max_batt_temp_c=runtime_max_batt_temp_c,
            min_batt_mv=min_batt_mv,
        )
        if post_safety_err:
            abort_reason = post_safety_err
            break

    client.open_target("wake", timeout=12.0)
    client.keepalive(600, timeout=10.0)
    chunk_end, klog_cursor = client.fetch_klog(klog_cursor, timeout=30.0)
    if chunk_end:
        klog_parts.append(chunk_end)
    full_klog = "".join(klog_parts)
    _write_text_atomic(out_dir / "klog-standby120.txt", full_klog)

    analysis = analyze_standby_experiment(
        windows=win_records,
        klog_text=full_klog,
        total_sleep_s=total_sleep_s,
        battery_capacity_mah=battery_capacity_mah,
        max_standby_mw=max_standby_mw,
        max_sleep_trans_s=max_sleep_trans_s,
    )
    _write_json_atomic(
        out_dir / "standby-power-timeseries.json",
        {
            "schema": "zizhan-uat51-standby-timeseries-v1",
            "avg_standby_mw": analysis["avg_standby_mw"],
            "power_data_source": analysis["power_data_source"],
            "sleep_trans_max_s": analysis["sleep_trans_max_s"],
            "wakeup_histogram": analysis["wakeup_histogram"],
            "windows": win_records,
            "timeseries": analysis["timeseries"],
        },
    )
    _write_text_atomic(out_dir / "standby-power-report.md", format_standby_power_report_md(analysis, win_records))

    doctor_rep, triage_rep, dt_meta = _run_doctor_and_triage(full_klog, out_dir, label="standby120")

    failure_reasons: list[str] = []
    if abort_reason:
        failure_reasons.append(abort_reason)
    if not analysis["power_gate_ok"]:
        failure_reasons.append(
            f"standby_power_gate_failed:avg_mw={analysis['avg_standby_mw']}>={max_standby_mw}"
        )
    if not analysis["sleep_trans_gate_ok"]:
        failure_reasons.append(
            f"sleep_trans_gate_failed:max_s={analysis['sleep_trans_max_s']}>={max_sleep_trans_s}"
        )
    if not dt_meta["doctor_ok"]:
        failure_reasons.append(
            f"klog_doctor_failed:verdict={dt_meta['doctor_verdict']},hits={dt_meta['redline_hits']}"
        )
    if not dt_meta["triage_ok"]:
        failure_reasons.append(f"crash_triage_blocking:{dt_meta['blocking_crash_count']}")

    ok = len(failure_reasons) == 0
    return {
        "schema": "zizhan-wave-standby120-v1",
        "mode": "standby120",
        "uat": "UAT-51",
        "windows_completed": len(win_records),
        "windows_target": win_count,
        "kernel_sleep_wake_s": k_wake_s,
        "stopped_for_return_margin": stopped_for_return_margin,
        "abort_reason": abort_reason,
        "klog_bytes": len(full_klog),
        "avg_standby_mw": analysis["avg_standby_mw"],
        "power_data_source": analysis["power_data_source"],
        "sleep_trans_max_s": analysis["sleep_trans_max_s"],
        "wakeup_histogram": analysis["wakeup_histogram"],
        "standby_analysis": {k: v for k, v in analysis.items() if k != "timeseries"},
        "windows": win_records,
        "klog_doctor": {
            "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
            "redline_hits": dt_meta["redline_hits"],
            "redline_categories": dt_meta["redline_categories"],
        },
        "crash_triage": {
            "crash_count": triage_rep.get("crash_count", 0),
            "blocking_crash_count": triage_rep.get("blocking_crash_count", 0),
            "telemetry_bg_crash_count": triage_rep.get("telemetry_bg_crash_count", 0),
        },
        "failure_reasons": failure_reasons,
        "wave_verdict": {"ok": ok, "failure_reasons": failure_reasons},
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
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=("vrr60", "standby120"), required=True, help="Wave mode: vrr60 (UAT-36) or standby120 (UAT-51)")
    ap.add_argument("--image", default="", help="Silent unattended 8-core pong-xnu-initial.img")
    ap.add_argument("--out", default="", help="Output directory for logs, reports, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--boot-sh", default=str(REPO_ROOT / "tools/zizhan/mac/boot.sh"))
    ap.add_argument("--host", default="", help="Optional explicit debugd host")
    ap.add_argument("--debugd-port", type=int, default=DEFAULT_DEBUGD_PORT)
    ap.add_argument("--min-autoreset", type=int, default=None, help="Override minimum pong_autoreset (s) for short smoke tests")
    ap.add_argument("--return-margin-s", type=float, default=DEFAULT_RETURN_MARGIN_S, help="Early wrap-up margin before pong_autoreset expiry (s)")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--runtime-max-batt-temp-c", type=float, default=RUNTIME_MAX_BATT_TEMP_C)
    ap.add_argument("--max-thermal-lvl", type=int, default=DEFAULT_MAX_THERMAL_LVL)
    ap.add_argument("--min-batt-mv", type=int, default=DEFAULT_MIN_BATT_MV)
    ap.add_argument("--skip-post-reboot", action="store_true", help="Skip default 1x clean lan-rescue.py reboot after Android return")
    ap.add_argument("--force-post-reboot", action="store_true", help="Force 1x clean lan-rescue.py reboot even under esp-boot mode")
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true", help="Zero-device silent image preflight only")

    # UAT-36 (vrr60) knobs
    ap.add_argument("--brightness-bands", default="0.15,0.35,0.65,0.90", help="Comma-separated brightness bands in [0.05, 1.0]")
    ap.add_argument("--rounds-per-band", type=int, default=DEFAULT_VRR_ROUNDS_PER_BAND)
    ap.add_argument("--round-s", type=float, default=DEFAULT_VRR_ROUND_S)
    ap.add_argument("--active-swipes", type=int, default=DEFAULT_VRR_ACTIVE_SWIPES)
    ap.add_argument("--idle-dwell-s", type=float, default=DEFAULT_VRR_IDLE_DWELL_S)

    # UAT-51 (standby120) knobs
    ap.add_argument("--windows", type=int, default=DEFAULT_STANDBY_WINDOWS)
    ap.add_argument("--window-sleep-s", type=float, default=DEFAULT_STANDBY_WINDOW_SLEEP_S)
    ap.add_argument("--battery-capacity-mah", type=float, default=DEFAULT_BATTERY_CAPACITY_MAH)
    ap.add_argument("--max-standby-mw", type=float, default=DEFAULT_MAX_STANDBY_MW)
    ap.add_argument("--max-sleep-trans-s", type=float, default=DEFAULT_MAX_SLEEP_TRANS_S)
    ap.add_argument(
        "--allow-no-kernel-wake-timer",
        action="store_true",
        help="Expert override: allow live standby120 even when zizhan_sleep_wake_s=0 (only if device implements /api/power)",
    )
    return ap


def run_wave_main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    discover_fn: Callable[[float], str] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> int:
    src = Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    args = build_parser(src).parse_args(argv)

    default_img = src / f"out/unattended-v71-{args.mode}-silent/pong-xnu-initial.img"
    default_out = src / f"work/wave-{args.mode}"
    img = Path(args.image) if args.image else default_img
    out_dir = Path(args.out) if args.out else default_out
    stock_boot = Path(args.stock_boot)

    try:
        bands = parse_brightness_bands(args.brightness_bands)
    except ValueError as exc:
        print(f"PREFLIGHT REFUSED: {exc}", file=sys.stderr)
        return 2

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    env["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = str(MAX_LONGSOAK_AUTORESET_S)
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(args.boot_via, args.return_via, env=env)
    pf_cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
        "--mode",
        "smoke",
        "--require-silent-bootargs",
        "--image",
        str(img),
        "--dry-run",
    ]
    if args.boot_via == "esp-boot":
        pf_cmd.extend(["--boot-via", "esp-boot"])

    ok_silent, why_silent, img_meta = verify_wave_image(
        img,
        mode=args.mode,
        min_autoreset=args.min_autoreset,
    )

    eff_return_margin_s = (
        max(MIN_STANDBY_RETURN_MARGIN_S, float(args.return_margin_s))
        if args.mode == "standby120"
        else float(args.return_margin_s)
    )
    sleep_plan: dict[str, Any] | None = None
    if ok_silent and args.mode == "standby120":
        sleep_plan = resolve_standby_sleep_plan(
            autoreset_s=int(img_meta.get("autoreset_s") or 3600),
            return_margin_s=eff_return_margin_s,
            windows=int(args.windows),
            requested_window_sleep_s=float(args.window_sleep_s),
            kernel_sleep_wake_s=int(img_meta.get("sleep_wake_s") or 0),
            autosleep_s=int(img_meta.get("autosleep_s") or DEFAULT_KERNEL_AUTOSLEEP_S),
            boot_grace_s=int(img_meta.get("boot_grace_s") or DEFAULT_KERNEL_BOOT_GRACE_S),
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
        plan_note = ""
        if sleep_plan is not None:
            plan_note = (
                f" wake_plan={sleep_plan['wake_mechanism']} eff_windows={sleep_plan['effective_windows']}"
                f" eff_window_s={sleep_plan['effective_window_sleep_s']} return_margin_s={sleep_plan['effective_return_margin_s']}"
            )
            if not sleep_plan["safe_for_unattended_live"]:
                plan_note += f" [LIVE_BLOCKED: {sleep_plan['block_reason']}]"
        print(
            f"DRY_RUN OK: wave-{args.mode} image={img.name} boot_via={args.boot_via} check={why_silent}"
            f"{plan_note} out={out_dir}"
        )
        return 0

    if not ok_silent:
        print(f"PREFLIGHT REFUSED: {why_silent}", file=sys.stderr)
        return 2

    if (
        args.mode == "standby120"
        and sleep_plan is not None
        and not sleep_plan["safe_for_unattended_live"]
        and not args.allow_no_kernel_wake_timer
    ):
        print(f"PREFLIGHT REFUSED: {sleep_plan['block_reason']}", file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": f"zizhan-wave-{args.mode}-v1",
        "mode": args.mode,
        "started_at": now_cst(),
        "img": str(img),
        "img_meta": img_meta,
        "out": str(out_dir),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "effective_return_margin_s": eff_return_margin_s,
        "boot_no_retry": True,
        "status": "INIT",
    }
    if sleep_plan is not None:
        summary["sleep_plan"] = sleep_plan

    host: str | None = None
    booted_ios = False
    autoreset_s = int(img_meta.get("autoreset_s") or 3600)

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
        batt_temp_c = _normalize_temp_c(st_obj.get("batt_temp_dc"))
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
        budget_deadline = boot_started + max(60.0, float(autoreset_s) - eff_return_margin_s)

        if not host:
            host = active_discover(130.0)
        summary["debugd_host_ready"] = bool(host)
        if args.settle_scale > 0.0:
            sleep_fn(4.0 * args.settle_scale)

        token = _load_dbg_token(src)
        client = LongSoakClient(host, debugd_port=int(args.debugd_port), token=token, timeout=15.0)
        sc_init, st_init = client.debugd_status(timeout=8.0)
        if sc_init == 200 and isinstance(st_init.get("autoreset_rem_s"), (int, float)):
            k_rem = float(st_init["autoreset_rem_s"])
            if k_rem > 0.0:
                budget_deadline = min(budget_deadline, clock_fn() + max(0.0, k_rem - eff_return_margin_s))

        if args.mode == "vrr60":
            session_rep = run_vrr60_session(
                client=client,
                out_dir=out_dir,
                brightness_bands=bands,
                rounds_per_band=int(args.rounds_per_band),
                round_s=float(args.round_s),
                active_swipes=int(args.active_swipes),
                idle_dwell_s=float(args.idle_dwell_s),
                max_thermal_lvl=int(args.max_thermal_lvl),
                runtime_max_batt_temp_c=float(args.runtime_max_batt_temp_c),
                min_batt_mv=int(args.min_batt_mv),
                settle_scale=float(args.settle_scale),
                budget_deadline=budget_deadline,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
        else:
            k_wake_s = int(img_meta.get("sleep_wake_s") or 0)
            eff_windows = (
                int(sleep_plan["effective_windows"])
                if (sleep_plan is not None and int(sleep_plan.get("effective_windows") or 0) > 0)
                else int(args.windows)
            )
            eff_window_sleep_s = (
                float(sleep_plan["effective_window_sleep_s"])
                if (sleep_plan is not None and (k_wake_s > 0 or not args.allow_no_kernel_wake_timer))
                else float(args.window_sleep_s)
            )
            session_rep = run_standby120_session(
                client=client,
                out_dir=out_dir,
                windows=eff_windows,
                window_sleep_s=eff_window_sleep_s,
                kernel_sleep_wake_s=k_wake_s,
                autosleep_s=int(img_meta.get("autosleep_s") or DEFAULT_KERNEL_AUTOSLEEP_S),
                boot_grace_s=int(img_meta.get("boot_grace_s") or DEFAULT_KERNEL_BOOT_GRACE_S),
                battery_capacity_mah=float(args.battery_capacity_mah),
                max_standby_mw=float(args.max_standby_mw),
                max_sleep_trans_s=float(args.max_sleep_trans_s),
                max_thermal_lvl=int(args.max_thermal_lvl),
                runtime_max_batt_temp_c=float(args.runtime_max_batt_temp_c),
                min_batt_mv=int(args.min_batt_mv),
                settle_scale=float(args.settle_scale),
                budget_deadline=budget_deadline,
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
                        klog_backup_path=None if has_klog else (out_dir / f"klog-{args.mode}.txt"),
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
                want_post_reboot = (
                    bool(args.force_post_reboot)
                    if args.boot_via == "esp-boot"
                    else (not args.skip_post_reboot)
                )
                if ret.get("return_android_ok") and want_post_reboot:
                    rb = run_cmd_fn(
                        [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"],
                        env=env,
                        timeout=30.0,
                    )
                    summary["post_clean_reboot"] = {
                        "rc": int(getattr(rb, "returncode", 1)),
                        "out": ((getattr(rb, "stdout", "") or "") + (getattr(rb, "stderr", "") or "")).strip()[:240],
                    }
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
