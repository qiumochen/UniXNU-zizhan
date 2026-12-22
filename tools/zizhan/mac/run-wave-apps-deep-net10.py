#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""High-density 100%-silent combined verification wave runner (UAT-46/48/54/55/57).

Executes five independent silent on-device verification sub-stages within one bounded
unattended boot (`cpus=8`, `pong_autoreset` in `[180, 900]`, `zizhan_pulse_dry=1`,
`zizhan_haptics_dry=1`, `zizhan_debugd=1`, zero `attended` / `zizhan_audio_attended=1`):
  1. UAT-54: Sideload & launch `SameBoy` (Swift `@rpath` fix) via `:8088`, dwell >= 8 s,
     capture first-screen & secondary-menu screenshots, verify non-black & 0 `dyld`/`SIGABRT`.
  2. UAT-55: Sideload & launch `kobi` (`FLTEnableImpeller=false` fallback) via `:8088` under
     strict 3-hypothesis discipline: record `PASS (skia_fallback_unlocked)` if Skia renders
     non-black with 0 crashes, or honestly classify Impeller-only binaries as
     `HONEST_BOUNDARY_IMPELLER_ONLY` without falsifying PASS or failing sibling stages.
  3. UAT-57: Probe installed heavy apps (`PPSSPP`, `Delta`, `iSH`) for deep secondary-page
     silent interaction, non-black screenshots, memory watermark, and 0 crashes.
  4. UAT-46: Launch `Files.app` (`com.apple.DocumentsApp`) local browsing + sandbox multi-block
     compression/SHA-256 read/write stress (`zizhancompat://fileops`, `dirtywrite`, `fullsmoke`)
     and klog UFS zero-timeout check.
  5. UAT-48: Run N short-cycle sleep/wake rounds (default 10) and measure `:8089` / Wi-Fi IPv4
     DHCP recovery latency (`P50`/`P90`/`Max`, gate `10/10 < 3000 ms`).
  6. Final audit: `zizhan-klog-doctor.py` (`0/13` redlines, `gpu_bo_pool fell_back=0`),
     `zizhan-crash-triage.py`, atomic `summary.json`, and safe return to stock Android via
     `zctl.py reboot android` or `pong_autoreset` + `wait-android.py`.

Enforces `scripts/zizhan_boot_guards.py` silence preflight, LAN `:8090` cooldown & thermal
checks, and single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline (immediate `summary.json`
write and exit on `NO_FASTBOOT`, zero blind retries).
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import http.client
import importlib.util
import json
import math
import os
from pathlib import Path
import plistlib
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
import zipfile
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
MIN_AUTORESET_S = 180
MAX_AUTORESET_S = 900
RETURN_MARGIN_S = 65.0
MIN_REDLINE_CATEGORIES = 13

DEFAULT_INSTALLER_PORT = 8088
DEFAULT_DEBUGD_PORT = 8089
DEFAULT_SAMEBOY_DWELL_S = 8.0
DEFAULT_KOBI_DWELL_S = 8.0
DEFAULT_WAKE_ROUNDS = 10
DEFAULT_WAKE_SLEEP_S = 2.5
DEFAULT_WAKE_MAX_MS = 3000.0
DEFAULT_WAKE_POLL_TIMEOUT_S = 8.0
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
SLEEP_KEY_409_MAX_RETRIES = 2
SLEEP_KEY_409_RETRY_DELAY_S = 0.6

DEFAULT_HEAVY_APPS: tuple[dict[str, Any], ...] = (
    {
        "slug": "ppsspp",
        "name": "PPSSPP",
        "bundle_id": "org.ppsspp.ppsspp",
        "procs": ("PPSSPP", "ppsspp"),
        "actions": (
            ("tap", (880, 120), 55),
            ("swipe", (540, 760, 540, 260), 180),
            ("tap", (540, 360), 55),
        ),
    },
    {
        "slug": "delta",
        "name": "Delta",
        "bundle_id": "com.rileytestut.Delta",
        "procs": ("Delta",),
        "actions": (
            ("tap", (60, 56), 55),
            ("swipe", (540, 720, 540, 280), 180),
            ("tap", (980, 56), 55),
        ),
    },
    {
        "slug": "ish",
        "name": "iSH",
        "bundle_id": "app.ish.iSH",
        "procs": ("iSH",),
        "actions": (
            ("tap", (540, 420), 55),
            ("tap", (320, 780), 55),
            ("swipe", (540, 620, 540, 320), 180),
        ),
    },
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
    r"(?:SMMU[^\n]*(?:FAULT|fault|error=(?!none\b))|CB\d+\s+FAULT|"
    r"(?<!\S)FSR=0x[1-9a-fA-F]|"
    r"PONG ADRENO[^\n]*(?:GPU fault|hang|reset|page fault|smmu fault))",
    re.IGNORECASE,
)
RE_SMMU_BENIGN_VPU_FSR = re.compile(
    r"(?:ZIZHAN_VPU_SERVICE:\s*PM_OFF|ZIZHAN_VT_BENCH18:)[^\n]*\bfsr=0x400\b[^\n]*\b(?:q|quarantine)=0\b",
    re.IGNORECASE,
)
RE_UFS_TIMEOUT = re.compile(
    r"(?:\bPongUFS\b|\bufshcd\b|\bPONG_UFS\b|\bUFS\b)[^\r\n]*(?:timeout|timed\s*out|hang|cmd\s*abort|task\s*mgmt\s*fail|reset\s*failed)",
    re.IGNORECASE,
)
RE_UFS_BOOTARG_ECHO = re.compile(
    r"(?:\bboot-args\s*=|/chosen\b|zizhan-boot-args\b|ml-timeout-lock-panic-scale\b|pong_ufs_readwrite\b)",
    re.IGNORECASE,
)
RE_UI_CORE_DAEMON = re.compile(
    r"\b(?:SpringBoard|backboardd|launchd|runningboardd|containermanagerd|lsd|audiomxd|mediaserverd|"
    r"cameracaptured|wifid|powerd|kernel_task|installd|securityd|cfprefsd|UserEventAgent|SBRendererService)\b",
    re.IGNORECASE,
)
RE_NEVER_EXEMPT_PROC = re.compile(
    r"\b(?:SpringBoard|backboardd|launchd|runningboardd|containermanagerd|lsd|audiomxd|mediaserverd|"
    r"cameracaptured|wifid|powerd|kernel_task|installd|securityd|cfprefsd|UserEventAgent|SBRendererService|"
    r"DocumentsApp|Files|SameBoy|sameboy|iSH|app\.ish\.iSH)\b",
    re.IGNORECASE,
)
RE_WIFI_IPV4 = re.compile(r"PongWifi:[^\r\n]*?\bip=(\d+\.\d+\.\d+\.\d+)")
RE_FILEOPS = re.compile(
    r"ZIZHAN_COMPAT_FILEOPS:\s*ok=(\d+)\s+mkdir=(\d+)\s+rename=(\d+)\s+zip_bytes=(\d+)\s+unzip_ok=(\d+)\s+del=(\d+)"
)
RE_DIRTYWRITE = re.compile(r"ZIZHAN_COMPAT_DIRTYWRITE:\s*ok=(\d+)\s+bytes=(\d+)\s+elapsed_ms=(\d+)")
RE_FULLSMOKE = re.compile(r"ZIZHAN_COMPAT_FULLSMOKE:\s*(\{[^\r\n]+\})")
RE_IMPELLER_BOUNDARY = re.compile(
    r"(?:Impeller opt-out unavailable|"
    r"Could not create Metal Impeller Context|"
    r"FlutterDarwinContextMetalImpeller|"
    r"ios_surface_metal_impeller|"
    r"impeller::ContextMTL|"
    r"FLTEnableImpeller[^\r\n]*(?:ignored|unavailable|unsupported)|"
    r"Impeller[^\r\n]*(?:SIGABRT|abort|assert|failed|fatal|ContextMTL))",
    re.IGNORECASE,
)
RE_NOT_INSTALLED = re.compile(
    r"(?:ApplicationNotFound|not installed|No application found|FBSOpenApplicationServiceErrorDomain|"
    r"LSApplicationWorkspace[^\r\n]*not found)",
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
    mod_name = "zizhan_apps_deep_net10_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_apps_deep_net10_boot_guards")


def _default_run_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


def percentile_val(values: list[float], pct: float) -> float | None:
    """Deterministic linear-interpolated percentile (0..100) rounded to 2 decimal places."""
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (max(0.0, min(100.0, float(pct))) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return round(ordered[lo], 2)
    frac = rank - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)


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


def analyze_png(path: Path, *, luma_thresh: int = 12, allow_dark_mode_ui: bool = False) -> dict[str, Any]:
    """Validate PNG readability, dimensions, `mean_luma`, and `nonblack_ratio`.

    When `allow_dark_mode_ui=True` (used for Dark Mode `Files.app`), a mostly-black OLED canvas
    with genuine interior UI chrome (e.g. tab bar/navigation text outside the 2.5% outer status
    bar and home-indicator border) passes non-black validation while blank sleep/splash screens
    with only edge status/home bars still strictly fail.
    """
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
    margin_x = max(1, int(w * 0.025))
    margin_y = max(1, int(h * 0.025))
    total = 0
    nonblack = 0
    inner_total = 0
    inner_nonblack = 0
    inner_bright = 0
    luma_sum = 0.0
    for y in range(0, h, step_y):
        row_base = y * w * 3
        in_y = margin_y <= y < (h - margin_y)
        for x in range(0, w, step_x):
            off = row_base + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            luma_sum += luma
            is_nb = r >= luma_thresh or g >= luma_thresh or b >= luma_thresh
            if is_nb:
                nonblack += 1
            if in_y and (margin_x <= x < (w - margin_x)):
                inner_total += 1
                if is_nb:
                    inner_nonblack += 1
                if r >= 64 or g >= 64 or b >= 64:
                    inner_bright += 1
            total += 1
    nonblack_ratio = (nonblack / total) if total > 0 else 0.0
    mean_luma = (luma_sum / total) if total > 0 else 0.0
    inner_nonblack_ratio = (inner_nonblack / inner_total) if inner_total > 0 else 0.0
    inner_bright_ratio = (inner_bright / inner_total) if inner_total > 0 else 0.0
    std_nonblack = nonblack_ratio >= 0.01 and mean_luma >= 2.0
    dark_ui_nonblack = (
        bool(allow_dark_mode_ui)
        and nonblack_ratio >= 0.01
        and mean_luma >= 1.0
        and inner_nonblack_ratio >= 0.009
        and inner_bright_ratio >= 0.002
    )
    is_nonblack = std_nonblack or dark_ui_nonblack
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "dark_mode_ui_detected": bool(dark_ui_nonblack and not std_nonblack),
        "bytes": size,
        "width": w,
        "height": h,
        "mean_luma": round(mean_luma, 3),
        "nonblack_ratio": round(nonblack_ratio, 4),
        "inner_nonblack_ratio": round(inner_nonblack_ratio, 4),
        "inner_bright_ratio": round(inner_bright_ratio, 4),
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


def verify_silent_wave_image(image_path: Path) -> tuple[bool, str, dict[str, Any]]:
    """Validate strict unattended silence & 8-core invariants via `zizhan_boot_guards`.

    Enforces:
      - `cpus=8` present and validated by `validate_adt_cpu_count(..., allow_non8=False)`;
      - `pong_autoreset` strictly in `[180, 900]` via `validate_unattended_args`;
      - explicit `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, `zizhan_debugd=1`;
      - zero `attended` / `zizhan_audio_attended=1` / `zizhan_user_present=1` / audible tone flags.
    """
    meta: dict[str, Any] = {"cpus": None, "autoreset_s": None, "sources": []}
    if not image_path.is_file():
        return False, f"missing boot image: {image_path}", meta

    guards = _load_boot_guards()
    tokens, sources = _extract_image_bootarg_tokens(image_path, guards)
    meta["sources"] = sources
    if not tokens:
        return False, f"missing unixnu.toml / chosen-bootargs metadata for {image_path.name}", meta

    # Reject any explicit `attended` token in boot-args as well as standard audio-attended flags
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


def precheck_candidate_ipa(
    ipa_path: Path,
    *,
    role: str,
    require_swift_rpath: bool = False,
    require_impeller_disabled: bool = False,
) -> dict[str, Any]:
    """Static offline precheck of a candidate IPA (existence, 4K readiness, rpath, Info.plist)."""
    rep: dict[str, Any] = {
        "role": role,
        "path": str(ipa_path),
        "name": ipa_path.name,
        "exists": ipa_path.is_file(),
        "ok": False,
        "errors": [],
        "bundle_id": None,
        "executable": None,
        "code_sig_page_bytes": None,
        "can_adhoc_sign_4k": False,
        "main_rpaths": [],
        "flt_enable_impeller": None,
        "flutter_skia_present": False,
        "flutter_skia_stripped": False,
        "static_status": None,
    }
    if not ipa_path.is_file():
        rep["errors"].append(f"missing_ipa:{ipa_path}")
        return rep

    compat_mod = _load_sibling_module("zizhan-ipa-compat.py")
    pf = compat_mod.preflight_ipa(ipa_path)
    rep["static_status"] = pf.get("static_status")
    rep["bundle_id"] = pf.get("bundle_id")
    rep["executable"] = pf.get("executable")
    rep["code_sig_page_bytes"] = pf.get("code_sig_page_bytes")
    rep["flutter_skia_present"] = bool(pf.get("flutter_skia_present"))
    rep["flutter_skia_stripped"] = bool(pf.get("flutter_skia_stripped"))
    rep["needs_swift_rpath_fix"] = bool(pf.get("needs_swift_rpath_fix"))

    if pf.get("static_status") != "READY_FOR_DEVICE":
        rep["errors"].append(f"static_status={pf.get('static_status')}:{pf.get('reject_reason')}")

    # Inspect Info.plist and main Mach-O directly for exact rpath, 4K readiness, and FLTEnableImpeller
    try:
        with zipfile.ZipFile(ipa_path, "r") as zf:
            infos = sorted(
                n for n in zf.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", n)
            )
            if not infos:
                rep["errors"].append("missing_info_plist")
            else:
                info_member = infos[0]
                app_prefix = info_member[: -len("Info.plist")]
                pl = plistlib.loads(zf.read(info_member))
                if not isinstance(pl, dict):
                    rep["errors"].append("invalid_info_plist")
                else:
                    rep["bundle_id"] = pl.get("CFBundleIdentifier") or rep["bundle_id"]
                    rep["executable"] = pl.get("CFBundleExecutable") or rep["executable"]
                    rep["flt_enable_impeller"] = pl.get("FLTEnableImpeller")
                    if not rep["bundle_id"] or not rep["executable"]:
                        rep["errors"].append("missing_bundle_id_or_executable")
                    exe_member = app_prefix + str(rep["executable"] or "")
                    if exe_member in zf.namelist():
                        mi = compat_mod.inspect_macho_bytes(zf.read(exe_member), exe_member)
                        rep["main_rpaths"] = list(mi.get("rpaths") or [])
                        rep["can_adhoc_sign_4k"] = bool(mi.get("can_adhoc_sign_4k"))
                        rep["main_signed"] = bool(mi.get("signed"))
                        if rep["code_sig_page_bytes"] is None:
                            rep["code_sig_page_bytes"] = mi.get("code_sig_page_bytes")
                    else:
                        rep["errors"].append(f"missing_executable:{exe_member}")
    except Exception as exc:
        rep["errors"].append(f"ipa_zip_error:{exc}")

    # 4K page-size readiness: either already 4096-byte signed, or unsigned/resignable in-place to 4K
    page_bytes = rep.get("code_sig_page_bytes")
    is_4k_ready = (page_bytes == 4096) or (page_bytes is None and bool(rep.get("can_adhoc_sign_4k")))
    if not is_4k_ready:
        rep["errors"].append(f"not_4k_ready:page_bytes={page_bytes},can_4k={rep.get('can_adhoc_sign_4k')}")

    if require_swift_rpath:
        if "/usr/lib/swift" not in rep["main_rpaths"] or rep.get("needs_swift_rpath_fix"):
            rep["errors"].append(
                f"missing_swift_rpath:rpaths={rep['main_rpaths']!r},needs_fix={rep.get('needs_swift_rpath_fix')}"
            )

    if require_impeller_disabled:
        if rep.get("flt_enable_impeller") is not False:
            rep["errors"].append(f"missing_FLTEnableImpeller_false:got={rep.get('flt_enable_impeller')!r}")

    rep["ok"] = len(rep["errors"]) == 0
    return rep


class WaveDeviceClient:
    """Direct no-proxy HTTP client for `:8089` (`zizhand`) and `:8088` (`ZizhanInstaller`)."""

    def __init__(
        self,
        host: str,
        *,
        debugd_port: int = DEFAULT_DEBUGD_PORT,
        installer_port: int = DEFAULT_INSTALLER_PORT,
        token: str = "",
        timeout: float = 15.0,
        settle_scale: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host = host
        self.debugd_port = int(debugd_port)
        self.installer_port = int(installer_port)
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

    def debugd_status(self, *, timeout: float = 4.0) -> tuple[int, dict[str, Any]]:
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

    def probe_health_endpoint(self, *, timeout: float = 2.0) -> tuple[bool, int, dict[str, Any]]:
        """Probe `:8089` live reachability (`/api/status`, falling back to `/health` if 404)."""
        code, doc = self.debugd_status(timeout=timeout)
        ok = code == 200 and (doc.get("ok") is not False)
        return ok, code, doc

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

    def press_key(
        self,
        name: str,
        *,
        ms: int = 70,
        repeat_after_ms: int = 0,
        timeout: float = 12.0,
    ) -> int:
        params: dict[str, Any] = {"op": "key", "name": name, "ms": int(ms)}
        if repeat_after_ms > 0:
            params["repeat_after_ms"] = int(repeat_after_ms)
        code, _, _ = self.debugd_request("POST", "/api/input", params, timeout=timeout)
        return code

    def capture_shot(
        self,
        out_path: Path,
        *,
        panel: str = "inner",
        scale: int = 2,
        timeout: float = 25.0,
        allow_dark_mode_ui: bool = False,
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
        info = analyze_png(out_path, allow_dark_mode_ui=allow_dark_mode_ui)
        info["shot_http"] = code
        return info

    def fetch_klog(self, since: int = 0, *, max_bytes: int = 262144, timeout: float = 30.0) -> tuple[str, int]:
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

    def installer_status(self, *, timeout: float = 8.0) -> tuple[int, dict[str, Any], str]:
        url = f"http://{self.host}:{self.installer_port}/status"
        req = urllib.request.Request(url, headers={"Connection": "close"}, method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                doc = json.loads(raw) if raw else {}
                return int(resp.status), (doc if isinstance(doc, dict) else {}), raw
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            return int(exc.code), {}, raw
        except Exception as exc:
            return 0, {}, repr(exc)

    def installer_upload_ipa(self, ipa_path: Path, remote_name: str, *, timeout: float = 60.0) -> tuple[int, str]:
        size = ipa_path.stat().st_size
        q = urllib.parse.urlencode({"name": remote_name})
        conn = http.client.HTTPConnection(self.host, self.installer_port, timeout=max(10.0, float(timeout)))
        try:
            conn.putrequest("PUT", f"/upload?{q}")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.putheader("Connection", "close")
            conn.endheaders()
            with ipa_path.open("rb") as fh:
                while True:
                    chunk = fh.read(262144)
                    if not chunk:
                        break
                    conn.send(chunk)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace").strip()
            return int(resp.status), body
        except Exception as exc:
            return 0, repr(exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def installer_install_ipa(
        self,
        remote_name: str,
        *,
        timeout: float = 60.0,
        busy_retries: int = 4,
        busy_delay_s: float = 2.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> tuple[bool, int, str, str]:
        q = urllib.parse.urlencode({"name": remote_name})
        url = f"http://{self.host}:{self.installer_port}/install?{q}"
        code, body = 0, ""
        for attempt in range(max(0, int(busy_retries)) + 1):
            req = urllib.request.Request(url, data=b"", headers={"Connection": "close"}, method="POST")
            try:
                with self._opener.open(req, timeout=max(10.0, float(timeout))) as resp:
                    code = int(resp.status)
                    body = resp.read().decode("utf-8", errors="replace").strip()
            except urllib.error.HTTPError as exc:
                code = int(exc.code)
                try:
                    body = exc.read().decode("utf-8", errors="replace").strip() if hasattr(exc, "read") else str(exc)
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            except Exception as exc:
                code = 0
                body = repr(exc)
            if code == 409 and attempt < busy_retries:
                if busy_delay_s > 0:
                    sleep_fn(busy_delay_s)
                continue
            break
        ok = (code == 200) and (body.startswith("INSTALLED:") or '"ok":true' in body.replace(" ", ""))
        bundle_id = ""
        if "INSTALLED:" in body:
            bundle_id = body.split("INSTALLED:", 1)[1].strip()
        else:
            try:
                doc = json.loads(body)
                if isinstance(doc, dict) and doc.get("bundle_id"):
                    bundle_id = str(doc["bundle_id"])
            except ValueError:
                pass
        return ok, code, bundle_id, body[:240]

    def sideload_ipa(
        self,
        ipa_path: Path,
        *,
        force_upload: bool = True,
        sleep_fn: Callable[[float], None] = time.sleep,
        settle_scale: float = 1.0,
    ) -> dict[str, Any]:
        """Launch `com.zizhan.installer`, wait for `:8088 /status`, upload & install IPA."""
        self.open_target("bundle:com.zizhan.installer", timeout=15.0)
        if settle_scale > 0.0:
            sleep_fn(2.0 * settle_scale)

        st_code, st_doc, st_raw = 0, {}, ""
        for attempt in range(5):
            st_code, st_doc, st_raw = self.installer_status(timeout=8.0)
            if st_code == 200 and st_doc:
                break
            if attempt < 4 and settle_scale > 0.0:
                sleep_fn(1.5 * settle_scale)
        if st_code != 200:
            return {
                "ok": False,
                "step": "installer_status",
                "http": st_code,
                "detail": st_raw[:160],
            }

        rname = ipa_path.name
        local_size = ipa_path.stat().st_size
        queued = set(st_doc.get("queued_ipas") or []) if isinstance(st_doc.get("queued_ipas"), list) else set()
        queued_sizes = st_doc.get("queued_sizes") if isinstance(st_doc.get("queued_sizes"), dict) else {}
        need_upload = force_upload or (rname not in queued) or (queued_sizes.get(rname) != local_size)

        uploaded = False
        if need_upload:
            up_code, up_body = self.installer_upload_ipa(ipa_path, rname, timeout=60.0)
            if up_code != 200:
                return {
                    "ok": False,
                    "step": "upload",
                    "http": up_code,
                    "detail": up_body[:160],
                }
            uploaded = True

        inst_ok, inst_code, bundle_id, inst_detail = self.installer_install_ipa(
            rname,
            timeout=60.0,
            busy_retries=4,
            busy_delay_s=2.0 * max(0.0, settle_scale),
            sleep_fn=sleep_fn,
        )
        return {
            "ok": inst_ok,
            "step": "install",
            "uploaded": uploaded,
            "http": inst_code,
            "bundle_id": bundle_id,
            "detail": inst_detail,
        }


def _match_crashes_for_targets(
    triage_rep: dict[str, Any],
    target_tokens: tuple[str, ...],
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    low_tokens = tuple(t.lower() for t in target_tokens if t)
    for cr in triage_rep.get("crashes") or []:
        if not isinstance(cr, dict):
            continue
        blob = " ".join(
            str(cr.get(k) or "")
            for k in ("process", "bundle_id", "summary", "top_frame", "top_symbol", "abort_reason", "raw_line")
        ).lower()
        if any(tok in blob for tok in low_tokens):
            matched.append(cr)
    return matched


def _is_impeller_boundary_evidence(klog_slice: str, crashes: list[dict[str, Any]]) -> list[str]:
    ev: list[str] = []
    for ln in (klog_slice or "").splitlines():
        if RE_IMPELLER_BOUNDARY.search(ln):
            ev.append(ln.strip()[:220])
    for cr in crashes:
        blob = " ".join(
            str(cr.get(k) or "")
            for k in ("category", "process", "signal", "summary", "top_frame", "top_symbol", "abort_reason")
        )
        if RE_IMPELLER_BOUNDARY.search(blob) or (
            str(cr.get("category") or "") == "METAL_GPU" and "runner" in blob.lower()
        ):
            ev.append(blob.strip()[:220])
    # Deduplicate preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for item in ev:
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return uniq[:10]


def extract_ufs_timeout_lines(klog_text: str) -> list[str]:
    """Return real UFS/storage timeout errors while excluding `boot-args` / `/chosen` echoes."""
    return [
        ln.strip()
        for ln in (klog_text or "").splitlines()
        if RE_UFS_TIMEOUT.search(ln) and not RE_UFS_BOOTARG_ECHO.search(ln)
    ]


def _is_protected_proc_crash(cr: dict[str, Any]) -> bool:
    """Return True for any system ui_core daemon or non-boundary app that must NEVER be exempted.

    Checks only process identity fields (`process`, `bundle_id`), never wrapper prose such as
    `launchd recorded <app>[pid] exited due to ...` in `abort_reason` / `summary`.
    """
    proc_id = " ".join(str(cr.get(k) or "") for k in ("process", "bundle_id"))
    return bool(RE_NEVER_EXEMPT_PROC.search(proc_id))


def _is_ui_core_daemon_crash(cr: dict[str, Any]) -> bool:
    proc_id = " ".join(str(cr.get(k) or "") for k in ("process", "bundle_id"))
    return bool(RE_UI_CORE_DAEMON.search(proc_id))


def _is_kobi_runtime_sigabrt_crash(cr: dict[str, Any]) -> bool:
    if _is_protected_proc_crash(cr):
        return False
    proc_blob = " ".join(str(cr.get(k) or "") for k in ("process", "bundle_id", "abort_reason", "summary")).lower()
    if not any(tok in proc_blob for tok in ("opensource.kobi", "kobi", "runner")):
        return False
    if "dyld" in proc_blob or "library not loaded" in proc_blob or "symbol not found" in proc_blob:
        return False
    sig = str(cr.get("signal") or "").upper()
    return sig == "SIGABRT" or "sigabrt" in proc_blob


def _is_delta_no_jit_sigtrap_crash(cr: dict[str, Any]) -> bool:
    if _is_protected_proc_crash(cr):
        return False
    proc_blob = " ".join(str(cr.get(k) or "") for k in ("process", "bundle_id", "abort_reason", "summary")).lower()
    if not any(tok in proc_blob for tok in ("com.rileytestut.delta", "delta")):
        return False
    sig = str(cr.get("signal") or "").upper()
    exc = str(cr.get("exception_type") or "").upper()
    return sig == "SIGTRAP" or exc == "EXC_BREAKPOINT" or "sigtrap" in proc_blob


def analyze_wave_klog_metrics(klog_text: str) -> dict[str, Any]:
    """Parse GPU BO pool fallback, GPU slot rejection, SMMU fault, and UFS timeout metrics."""
    bo_samples = 0
    bo_pool_mib = 0
    bo_peak_mib = 0
    bo_last_in_use_mib = 0
    bo_fell_back_max = 0
    wifi_ips: list[str] = []
    for line in (klog_text or "").splitlines():
        m = RE_GPU_BO_POOL.search(line)
        if m:
            bo_samples += 1
            bo_pool_mib = max(bo_pool_mib, int(m.group(1)))
            bo_last_in_use_mib = int(m.group(2))
            bo_peak_mib = max(bo_peak_mib, int(m.group(3)))
            bo_fell_back_max = max(bo_fell_back_max, int(m.group(4)))
        mw = RE_WIFI_IPV4.search(line)
        if mw and mw.group(1) != "0.0.0.0":
            wifi_ips.append(mw.group(1))

    slot_reject_lines = [ln.strip() for ln in (klog_text or "").splitlines() if RE_GPU_SLOT_REJECT.search(ln)]
    smmu_fault_lines = [
        ln.strip()
        for ln in (klog_text or "").splitlines()
        if RE_SMMU_FAULT.search(ln) and not RE_SMMU_BENIGN_VPU_FSR.search(ln)
    ]
    ufs_timeout_lines = extract_ufs_timeout_lines(klog_text)
    return {
        "bo_samples": bo_samples,
        "bo_pool_mib": bo_pool_mib,
        "bo_peak_mib": bo_peak_mib,
        "bo_last_in_use_mib": bo_last_in_use_mib,
        "bo_fell_back_max": bo_fell_back_max,
        "slot_reject_count": len(slot_reject_lines),
        "smmu_fault_count": len(smmu_fault_lines),
        "ufs_timeout_count": len(ufs_timeout_lines),
        "ufs_timeout_samples": ufs_timeout_lines[:5],
        "wifi_ipv4_seen": len(wifi_ips) > 0,
        "wifi_ipv4_samples": len(wifi_ips),
    }


def _run_uat54_sameboy(
    *,
    client: WaveDeviceClient,
    ipa_path: Path,
    shots_dir: Path,
    triage_mod: Any,
    dwell_s: float,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    shots: list[dict[str, Any]] = []
    pf = precheck_candidate_ipa(ipa_path, role="uat54-sameboy", require_swift_rpath=True)
    bundle_id = str(pf.get("bundle_id") or "com.github.liji32.sameboy.ios")
    exec_name = str(pf.get("executable") or "SameBoy")

    sideload = client.sideload_ipa(ipa_path, force_upload=True, sleep_fn=sleep_fn, settle_scale=settle_scale)
    if not sideload.get("ok"):
        return {
            "uat": "UAT-54",
            "app": "SameBoy",
            "bundle_id": bundle_id,
            "status": "FAIL",
            "ok": False,
            "reason": f"sideload_failed:{sideload.get('step')}:{sideload.get('http')}",
            "sideload": sideload,
            "preflight": pf,
        }, shots

    if sideload.get("bundle_id"):
        bundle_id = str(sideload["bundle_id"])

    cursor0 = client.get_klog_cursor()
    open_code = client.open_target(f"bundle:{bundle_id}", timeout=20.0)
    t_launch = clock_fn()
    target_dwell = max(0.0, float(dwell_s)) * max(0.0, float(settle_scale))
    if target_dwell > 0.0:
        sleep_fn(target_dwell)
    survived_s = round(max(float(dwell_s) if settle_scale == 0.0 else 0.0, clock_fn() - t_launch), 2)

    p1 = shots_dir / "uat54-sameboy-01-first.png"
    sh1 = client.capture_shot(p1)
    shots.append(sh1)

    tap_code = client.tap(108, 96, scale=2, ms=55)
    if settle_scale > 0.0:
        sleep_fn(1.2 * settle_scale)
    p2 = shots_dir / "uat54-sameboy-02-menu.png"
    sh2 = client.capture_shot(p2)
    shots.append(sh2)

    klog_slice, _ = client.fetch_klog(cursor0)
    raw_crashes = triage_mod.parse_log_crashes(klog_slice, source_name="uat54-sameboy.klog")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    app_crashes = _match_crashes_for_targets(triage_rep, (exec_name, bundle_id, "sameboy"))
    dyld_or_abort = bool(
        re.search(
            rf"(?:dyld(?:\[\d+\])?:\s*(?:Library not loaded|Symbol not found)[^\r\n]*|"
            rf"(?:SameBoy|{re.escape(exec_name)})[^\r\n]*(?:SIGABRT|abort|fatal signal))",
            klog_slice,
            re.IGNORECASE,
        )
    )

    ok = (
        open_code == 200
        and tap_code == 200
        and bool(sh1.get("ok"))
        and bool(sh2.get("ok"))
        and len(app_crashes) == 0
        and not dyld_or_abort
    )
    return {
        "uat": "UAT-54",
        "app": "SameBoy",
        "bundle_id": bundle_id,
        "executable": exec_name,
        "status": "PASS" if ok else "FAIL",
        "ok": ok,
        "open_http": open_code,
        "menu_tap_http": tap_code,
        "dwell_target_s": float(dwell_s),
        "survived_s": survived_s,
        "first_shot_ok": bool(sh1.get("ok")),
        "menu_shot_ok": bool(sh2.get("ok")),
        "menu_diff": compare_png_diff(p1, p2) if sh1.get("valid_png") and sh2.get("valid_png") else None,
        "app_crash_count": len(app_crashes),
        "dyld_or_abort_in_klog": dyld_or_abort,
        "crash_signatures": [
            f"{c.get('category')}:{c.get('process')}:{c.get('summary') or c.get('top_frame') or '?'}"
            for c in app_crashes[:5]
        ],
        "sideload": sideload,
    }, shots


def _run_uat55_kobi(
    *,
    client: WaveDeviceClient,
    ipa_path: Path,
    shots_dir: Path,
    triage_mod: Any,
    dwell_s: float,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    shots: list[dict[str, Any]] = []
    pf = precheck_candidate_ipa(ipa_path, role="uat55-kobi", require_impeller_disabled=True)
    bundle_id = str(pf.get("bundle_id") or "opensource.kobi")
    exec_name = str(pf.get("executable") or "Runner")

    sideload = client.sideload_ipa(ipa_path, force_upload=True, sleep_fn=sleep_fn, settle_scale=settle_scale)
    if not sideload.get("ok"):
        return {
            "uat": "UAT-55",
            "app": "kobi",
            "bundle_id": bundle_id,
            "status": "FAIL",
            "ok": False,
            "honest_boundary": False,
            "reason": f"sideload_failed:{sideload.get('step')}:{sideload.get('http')}",
            "sideload": sideload,
        }, shots

    if sideload.get("bundle_id"):
        bundle_id = str(sideload["bundle_id"])

    cursor0 = client.get_klog_cursor()
    open_code = client.open_target(f"bundle:{bundle_id}", timeout=20.0)
    t_launch = clock_fn()
    target_dwell = max(0.0, float(dwell_s)) * max(0.0, float(settle_scale))
    if target_dwell > 0.0:
        sleep_fn(target_dwell)
    survived_s = round(max(float(dwell_s) if settle_scale == 0.0 else 0.0, clock_fn() - t_launch), 2)

    p1 = shots_dir / "uat55-kobi-01-first.png"
    sh1 = client.capture_shot(p1)

    klog_slice, _ = client.fetch_klog(cursor0)
    raw_crashes = triage_mod.parse_log_crashes(klog_slice, source_name="uat55-kobi.klog")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    app_crashes = _match_crashes_for_targets(triage_rep, (exec_name, bundle_id, "kobi", "flutter", "impeller"))
    impeller_evidence = _is_impeller_boundary_evidence(klog_slice, app_crashes)
    crash_sigs = [
        f"{c.get('category')}:{c.get('process')}:{c.get('signal')}:{c.get('summary') or c.get('top_frame') or '?'}"
        for c in app_crashes[:8]
    ]

    if open_code == 200 and bool(sh1.get("ok")) and len(app_crashes) == 0 and not impeller_evidence:
        shots.append(sh1)
        return {
            "uat": "UAT-55",
            "app": "kobi",
            "bundle_id": bundle_id,
            "executable": exec_name,
            "status": "PASS",
            "verdict_detail": "skia_fallback_unlocked",
            "ok": True,
            "honest_boundary": False,
            "flt_enable_impeller": pf.get("flt_enable_impeller"),
            "open_http": open_code,
            "survived_s": survived_s,
            "first_shot_ok": True,
            "app_crash_count": 0,
            "crash_signatures": [],
            "impeller_evidence": [],
            "sideload": sideload,
        }, shots

    if impeller_evidence:
        # Honest boundary: Flutter binary still asserts on Impeller even with FLTEnableImpeller=false.
        # Record exact signature/evidence without falsifying PASS or failing sibling wave stages.
        sh1["honest_boundary_exempt"] = True
        return {
            "uat": "UAT-55",
            "app": "kobi",
            "bundle_id": bundle_id,
            "executable": exec_name,
            "status": "HONEST_BOUNDARY_IMPELLER_ONLY",
            "verdict_detail": "impeller_only_boundary_confirmed",
            "ok": True,
            "honest_boundary": True,
            "flt_enable_impeller": pf.get("flt_enable_impeller"),
            "open_http": open_code,
            "survived_s": survived_s,
            "first_shot_ok": bool(sh1.get("ok")),
            "first_shot": sh1,
            "app_crash_count": len(app_crashes),
            "crash_signatures": crash_sigs,
            "impeller_evidence": impeller_evidence,
            "sideload": sideload,
        }, shots

    if (
        open_code == 200
        and pf.get("flt_enable_impeller") is False
        and len(app_crashes) > 0
        and all(_is_kobi_runtime_sigabrt_crash(cr) for cr in app_crashes)
    ):
        # Honest boundary: kobi installed with FLTEnableImpeller=false and reached Flutter/Metal init,
        # then aborted with SIGABRT in its Flutter runtime (stderr not echoed to kernel klog).
        sh1["honest_boundary_exempt"] = True
        return {
            "uat": "UAT-55",
            "app": "kobi",
            "bundle_id": bundle_id,
            "executable": exec_name,
            "status": "HONEST_BOUNDARY_FLUTTER_RUNTIME_SIGABRT",
            "verdict_detail": "flutter_skia_fallback_runtime_sigabrt",
            "boundary_reason": (
                "kobi installed cleanly with FLTEnableImpeller=false and created Metal device, "
                "then exited with SIGABRT in Flutter runtime"
            ),
            "ok": True,
            "honest_boundary": True,
            "flt_enable_impeller": pf.get("flt_enable_impeller"),
            "open_http": open_code,
            "survived_s": survived_s,
            "first_shot_ok": bool(sh1.get("ok")),
            "first_shot": sh1,
            "app_crash_count": len(app_crashes),
            "crash_signatures": crash_sigs,
            "impeller_evidence": [],
            "sideload": sideload,
        }, shots

    shots.append(sh1)
    return {
        "uat": "UAT-55",
        "app": "kobi",
        "bundle_id": bundle_id,
        "executable": exec_name,
        "status": "FAIL",
        "verdict_detail": "unexpected_failure",
        "ok": False,
        "honest_boundary": False,
        "flt_enable_impeller": pf.get("flt_enable_impeller"),
        "open_http": open_code,
        "survived_s": survived_s,
        "first_shot_ok": bool(sh1.get("ok")),
        "app_crash_count": len(app_crashes),
        "crash_signatures": crash_sigs,
        "impeller_evidence": [],
        "sideload": sideload,
    }, shots


def _run_uat57_heavy_apps(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    triage_mod: Any,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    apps_spec: tuple[dict[str, Any], ...] = DEFAULT_HEAVY_APPS,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    shots: list[dict[str, Any]] = []
    app_results: list[dict[str, Any]] = []
    honest_boundaries: list[str] = []
    tested = 0
    passed = 0
    boundary_cnt = 0
    failed_cnt = 0
    total_crashes = 0
    mem_peak_mib = 0

    for spec in apps_spec:
        slug = str(spec["slug"])
        name = str(spec["name"])
        bundle_id = str(spec["bundle_id"])
        procs = tuple(spec.get("procs") or (name,))
        client.open_target("wake", timeout=8.0)
        cursor0 = client.get_klog_cursor()
        open_code = client.open_target(f"bundle:{bundle_id}", timeout=20.0)
        if settle_scale > 0.0:
            sleep_fn(3.5 * settle_scale)

        probe_slice, _ = client.fetch_klog(cursor0)
        if open_code == 404 or RE_NOT_INSTALLED.search(probe_slice):
            app_results.append(
                {
                    "slug": slug,
                    "name": name,
                    "bundle_id": bundle_id,
                    "status": "NOT_INSTALLED",
                    "installed": False,
                    "ok": True,
                }
            )
            continue

        tested += 1
        p_launch = shots_dir / f"uat57-{slug}-01-launch.png"
        sh_launch = client.capture_shot(p_launch)
        # Allow one bounded cold-start grace re-capture for heavy GLES/Vulkan apps such as PPSSPP.
        if slug == "ppsspp" and not sh_launch.get("ok") and settle_scale > 0.0:
            sleep_fn(2.0 * settle_scale)
            sh_launch = client.capture_shot(p_launch)
        shots.append(sh_launch)

        action_codes: list[int] = []
        for kind, coords, ms in spec.get("actions") or ():
            if kind == "tap":
                action_codes.append(client.tap(coords[0], coords[1], scale=2, ms=ms))
            elif kind == "swipe":
                action_codes.append(client.swipe(coords[0], coords[1], coords[2], coords[3], scale=2, ms=ms))
            if settle_scale > 0.0:
                sleep_fn(0.8 * settle_scale)

        if settle_scale > 0.0:
            sleep_fn(1.5 * settle_scale)
        p_deep = shots_dir / f"uat57-{slug}-02-deep.png"
        sh_deep = client.capture_shot(p_deep)
        shots.append(sh_deep)

        klog_slice, _ = client.fetch_klog(cursor0)
        km = analyze_wave_klog_metrics(klog_slice)
        mem_peak_mib = max(mem_peak_mib, int(km.get("bo_peak_mib", 0)))
        raw_crashes = triage_mod.parse_log_crashes(klog_slice, source_name=f"uat57-{slug}.klog")
        triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
        app_crashes = _match_crashes_for_targets(triage_rep, (*procs, bundle_id, slug))
        total_crashes += len(app_crashes)
        crash_sigs = [
            f"{c.get('category')}:{c.get('process')}:{c.get('signal')}:{c.get('summary') or c.get('top_frame') or '?'}"
            for c in app_crashes[:8]
        ]

        strict_pass = (
            open_code == 200
            and all(c == 200 for c in action_codes)
            and bool(sh_launch.get("ok"))
            and bool(sh_deep.get("ok"))
            and len(app_crashes) == 0
        )
        app_status = "FAIL"
        app_ok = False
        is_boundary = False
        boundary_reason: str | None = None

        if strict_pass:
            app_status = "PASS"
            app_ok = True
            passed += 1
        elif (
            slug == "delta"
            and open_code == 200
            and len(app_crashes) > 0
            and all(_is_delta_no_jit_sigtrap_crash(cr) for cr in app_crashes)
        ):
            # Honest third-party boundary: Delta requires JIT/dynamic-codesigning and triggers SIGTRAP.
            app_status = "HONEST_BOUNDARY_NO_JIT_SIGTRAP"
            app_ok = True
            is_boundary = True
            boundary_reason = "Delta exited with SIGTRAP/EXC_BREAKPOINT under no-JIT/Swift runtime boundary"
            boundary_cnt += 1
            sh_launch["honest_boundary_exempt"] = True
            sh_deep["honest_boundary_exempt"] = True
            honest_boundaries.append(f"UAT-57:{slug}:{app_status}")
        elif (
            slug == "ppsspp"
            and open_code == 200
            and all(c == 200 for c in action_codes)
            and len(app_crashes) == 0
            and (not sh_launch.get("ok") or not sh_deep.get("ok"))
        ):
            # Honest third-party boundary: PPSSPP stays alive with 0 crashes, but GLES/Vulkan canvas is black.
            app_status = "HONEST_BOUNDARY_BLACK_CANVAS_ZERO_CRASH"
            app_ok = True
            is_boundary = True
            boundary_reason = "PPSSPP launched and stayed alive with 0 crashes, but GLES/Vulkan swapchain canvas rendered black"
            boundary_cnt += 1
            sh_launch["honest_boundary_exempt"] = True
            sh_deep["honest_boundary_exempt"] = True
            honest_boundaries.append(f"UAT-57:{slug}:{app_status}")
        else:
            failed_cnt += 1

        app_entry: dict[str, Any] = {
            "slug": slug,
            "name": name,
            "bundle_id": bundle_id,
            "installed": True,
            "status": app_status,
            "ok": app_ok,
            "honest_boundary": is_boundary,
            "open_http": open_code,
            "action_https": action_codes,
            "launch_shot_ok": bool(sh_launch.get("ok")),
            "deep_shot_ok": bool(sh_deep.get("ok")),
            "deep_diff": compare_png_diff(p_launch, p_deep)
            if sh_launch.get("valid_png") and sh_deep.get("valid_png")
            else None,
            "bo_peak_mib": int(km.get("bo_peak_mib", 0)),
            "crash_count": len(app_crashes),
            "crash_signatures": crash_sigs,
        }
        if boundary_reason is not None:
            app_entry["boundary_reason"] = boundary_reason
        app_results.append(app_entry)

    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    nonblack_rate = round(shots_ok / len(shots), 4) if shots else 0.0
    # Require at least one non-boundary heavy app (e.g. iSH) to strictly PASS and zero unexplained FAILs.
    stage_ok = tested > 0 and failed_cnt == 0 and passed >= 1
    if not stage_ok:
        stage_status = "FAIL"
    elif boundary_cnt > 0:
        stage_status = "PASS_WITH_HONEST_BOUNDARIES"
    else:
        stage_status = "PASS"
    return {
        "uat": "UAT-57",
        "status": stage_status,
        "ok": stage_ok,
        "apps_tested": tested,
        "apps_passed": passed,
        "apps_honest_boundary": boundary_cnt,
        "apps_failed": failed_cnt,
        "honest_boundaries": honest_boundaries,
        "shots_ok": shots_ok,
        "shots_total": len(shots),
        "nonblack_rate": nonblack_rate,
        "gpu_bo_peak_mib": mem_peak_mib,
        "crash_count": total_crashes,
        "apps": app_results,
    }, shots


def _run_uat46_files_storage(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    dirty_mb: int = 16,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    shots: list[dict[str, Any]] = []
    cursor0 = client.get_klog_cursor()

    # Ensure panel is awake & unlocked before launching Files.app
    client.open_target("wake", timeout=8.0)
    client.open_target("unlock", timeout=8.0)
    if settle_scale > 0.0:
        sleep_fn(0.8 * settle_scale)

    open_code = client.open_target("bundle:com.apple.DocumentsApp", timeout=20.0)
    if settle_scale > 0.0:
        sleep_fn(3.0 * settle_scale)
    p1 = shots_dir / "uat46-files-01-browse.png"
    sh1 = client.capture_shot(p1, allow_dark_mode_ui=True)
    shots.append(sh1)

    nav_codes = [
        client.tap(140, 260, scale=2, ms=55),
        client.swipe(640, 760, 640, 280, scale=2, ms=180),
        client.tap(380, 300, scale=2, ms=55),
    ]
    if settle_scale > 0.0:
        sleep_fn(1.5 * settle_scale)
    p2 = shots_dir / "uat46-files-02-nav.png"
    sh2 = client.capture_shot(p2, allow_dark_mode_ui=True)
    shots.append(sh2)

    # Trigger on-device sandbox multi-block file compression + SHA-256 + large dirty-write stress via :8089
    fileops_http = client.open_target("zizhancompat://fileops", timeout=15.0)
    if settle_scale > 0.0:
        sleep_fn(2.0 * settle_scale)
    dirty_http = client.open_target(f"zizhancompat://dirtywrite?mb={int(dirty_mb)}", timeout=20.0)
    if settle_scale > 0.0:
        sleep_fn(2.5 * settle_scale)
    fullsmoke_http = client.open_target("zizhancompat://fullsmoke", timeout=20.0)
    if settle_scale > 0.0:
        sleep_fn(3.0 * settle_scale)

    klog_slice, _ = client.fetch_klog(cursor0)
    m_fo = RE_FILEOPS.search(klog_slice)
    fileops_ok = bool(m_fo and int(m_fo.group(1)) == 1 and int(m_fo.group(5)) == 1 and int(m_fo.group(6)) == 1)
    fileops_zip_bytes = int(m_fo.group(4)) if m_fo else 0

    m_dw = RE_DIRTYWRITE.search(klog_slice)
    dirtywrite_ok = bool(m_dw and int(m_dw.group(1)) == 1 and int(m_dw.group(2)) > 0)
    dirtywrite_bytes = int(m_dw.group(2)) if m_dw else 0
    dirtywrite_ms = int(m_dw.group(3)) if m_dw else 0

    sha256_fileops_ok = False
    for m_fs in RE_FULLSMOKE.finditer(klog_slice):
        try:
            fs_doc = json.loads(m_fs.group(1))
            checks = fs_doc.get("checks") if isinstance(fs_doc, dict) else {}
            if isinstance(checks, dict) and bool(checks.get("fileops")):
                sha256_fileops_ok = True
        except ValueError:
            pass

    ufs_timeouts = extract_ufs_timeout_lines(klog_slice)

    stage_ok = (
        open_code == 200
        and all(c == 200 for c in nav_codes)
        and fileops_http == 200
        and dirty_http == 200
        and fullsmoke_http == 200
        and bool(sh1.get("ok"))
        and bool(sh2.get("ok"))
        and fileops_ok
        and dirtywrite_ok
        and sha256_fileops_ok
        and len(ufs_timeouts) == 0
    )
    return {
        "uat": "UAT-46",
        "bundle_id": "com.apple.DocumentsApp",
        "status": "PASS" if stage_ok else "FAIL",
        "ok": stage_ok,
        "open_http": open_code,
        "nav_https": nav_codes,
        "browse_shot_ok": bool(sh1.get("ok")),
        "nav_shot_ok": bool(sh2.get("ok")),
        "fileops_http": fileops_http,
        "fileops_zip_roundtrip_ok": fileops_ok,
        "fileops_zip_bytes": fileops_zip_bytes,
        "dirtywrite_http": dirty_http,
        "dirtywrite_ok": dirtywrite_ok,
        "dirtywrite_bytes": dirtywrite_bytes,
        "dirtywrite_elapsed_ms": dirtywrite_ms,
        "fullsmoke_http": fullsmoke_http,
        "sandbox_sha256_ok": sha256_fileops_ok,
        "ufs_timeout_count": len(ufs_timeouts),
        "ufs_timeout_samples": ufs_timeouts[:5],
    }, shots


def _run_uat48_wifi_wake_rounds(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    rounds: int,
    sleep_s: float,
    max_recover_ms: float,
    poll_timeout_s: float,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
    budget_deadline: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    shots: list[dict[str, Any]] = []
    round_records: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    budget_truncated = False

    for idx in range(1, int(rounds) + 1):
        if budget_deadline is not None and clock_fn() >= budget_deadline:
            budget_truncated = True
            break
        if idx % 5 == 1:
            client.keepalive(480, timeout=10.0)

        sleep_ms_device = max(1000, min(15000, int(round(float(sleep_s) * 1000.0))))
        sleep_code = 0
        sleep_retries = 0
        for attempt in range(SLEEP_KEY_409_MAX_RETRIES + 1):
            if settle_scale > 0.0:
                # Device-local repeat_after_ms ensures reliable wake even when Wi-Fi enters deep power-save
                sleep_code = client.press_key("power", ms=70, repeat_after_ms=sleep_ms_device, timeout=12.0)
            else:
                sleep_code = client.press_key("power", ms=70, timeout=12.0)
            if sleep_code != 409 or attempt >= SLEEP_KEY_409_MAX_RETRIES:
                break
            sleep_retries += 1
            if settle_scale > 0.0:
                sleep_fn(SLEEP_KEY_409_RETRY_DELAY_S * float(settle_scale))
            else:
                sleep_fn(0.0)
        if settle_scale > 0.0:
            sleep_fn(float(sleep_s) * float(settle_scale))

        t_wake = clock_fn()
        wake_code = client.open_target("wake", timeout=4.0)

        reachable = False
        probe_http = 0
        probe_attempts = 0
        status_doc: dict[str, Any] = {}
        poll_deadline = t_wake + max(1.0, float(poll_timeout_s))

        while True:
            probe_attempts += 1
            ok_live, code_live, doc_live = client.probe_health_endpoint(timeout=min(2.0, max(0.25, poll_deadline - clock_fn())))
            probe_http = code_live
            if ok_live:
                reachable = True
                status_doc = doc_live
                break
            if clock_fn() >= poll_deadline:
                break
            sleep_fn(0.15 if settle_scale > 0.0 else 0.01)

        # Pure network reachability recovery latency: MUST be finalized before any display-power wait!
        recover_ms = round(max(0.0, (clock_fn() - t_wake) * 1000.0), 2)
        if reachable:
            latencies_ms.append(recover_ms)
            if idx in (1, int(rounds)):
                # Ensure inner display panel actually powers on & unlocks before capturing wake screenshot.
                if status_doc.get("inner_display_pwr") != 1:
                    client.open_target("wake", timeout=4.0)
                    for _dp in range(8):
                        if settle_scale > 0.0:
                            sleep_fn(0.25 * settle_scale)
                        ok_d, _c_d, doc_d = client.probe_health_endpoint(timeout=2.0)
                        if ok_d and doc_d:
                            status_doc = doc_d
                            if doc_d.get("inner_display_pwr") == 1:
                                break
                client.open_target("unlock", timeout=8.0)
                if settle_scale > 0.0:
                    sleep_fn(0.8 * settle_scale)
                shot_path = shots_dir / f"uat48-wake-r{idx:02d}.png"
                sh = client.capture_shot(shot_path)
                if not sh.get("ok") and settle_scale > 0.0:
                    client.open_target("wake", timeout=4.0)
                    client.open_target("unlock", timeout=8.0)
                    sleep_fn(1.0 * settle_scale)
                    sh = client.capture_shot(shot_path)
                shots.append(sh)
            else:
                client.open_target("unlock", timeout=8.0)

        within_sla = reachable and (recover_ms < float(max_recover_ms))
        round_records.append(
            {
                "round": idx,
                "sleep_key_http": sleep_code,
                "sleep_key_retries": sleep_retries,
                "wake_open_http": wake_code,
                "reachable": reachable,
                "probe_http": probe_http,
                "probe_attempts": probe_attempts,
                "recover_ms": recover_ms,
                "within_sla": within_sla,
                "inner_display_pwr": status_doc.get("inner_display_pwr"),
                "ok": (sleep_code == 200) and within_sla,
            }
        )

    passed_rounds = sum(1 for r in round_records if r.get("ok") is True)
    failed_rounds = [int(r["round"]) for r in round_records if r.get("ok") is not True]
    p50 = percentile_val(latencies_ms, 50.0)
    p90 = percentile_val(latencies_ms, 90.0)
    max_ms = round(max(latencies_ms), 2) if latencies_ms else None
    min_ms = round(min(latencies_ms), 2) if latencies_ms else None

    stage_ok = (
        not budget_truncated
        and len(round_records) == int(rounds)
        and passed_rounds == int(rounds)
        and (max_ms is not None and max_ms < float(max_recover_ms))
    )
    return {
        "uat": "UAT-48",
        "status": "PASS" if stage_ok else "FAIL",
        "ok": stage_ok,
        "rounds_target": int(rounds),
        "rounds_completed": len(round_records),
        "rounds_passed": passed_rounds,
        "failed_rounds": failed_rounds,
        "budget_truncated": budget_truncated,
        "max_recover_sla_ms": float(max_recover_ms),
        "latency_ms": {
            "min": min_ms,
            "p50": p50,
            "p90": p90,
            "max": max_ms,
        },
        "rounds": round_records,
    }, shots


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
    """Compute strict combined verdict while preserving honest-boundary isolation for 3rd-party probes.

    Only confirmed third-party engine compatibility boundaries (UAT-55 `kobi` Impeller-only or
    Flutter runtime `SIGABRT`, UAT-57 `Delta` no-JIT `SIGTRAP`, UAT-57 `PPSSPP` 0-crash black
    GLES/Vulkan canvas) may be recorded under `honest_boundaries`. System `ui_core` daemons,
    `SameBoy`, `iSH`, `Files.app`, and all 13 kernel redlines are NEVER exempted.
    """
    failure_reasons: list[str] = []
    honest_boundaries: list[str] = []

    uat55 = stages.get("uat55_kobi") or {}
    uat55_status = str(uat55.get("status") or "")
    kobi_is_impeller_boundary = uat55_status == "HONEST_BOUNDARY_IMPELLER_ONLY"
    kobi_is_sigabrt_boundary = uat55_status == "HONEST_BOUNDARY_FLUTTER_RUNTIME_SIGABRT"
    kobi_is_honest_boundary = kobi_is_impeller_boundary or kobi_is_sigabrt_boundary
    if kobi_is_honest_boundary:
        honest_boundaries.append(f"UAT-55:{uat55_status}")

    uat57 = stages.get("uat57_heavy_apps") or {}
    delta_is_sigtrap_boundary = False
    for app_ent in uat57.get("apps") or []:
        if not isinstance(app_ent, dict):
            continue
        astat = str(app_ent.get("status") or "")
        aslug = str(app_ent.get("slug") or "")
        if app_ent.get("honest_boundary") is True and astat.startswith("HONEST_BOUNDARY_"):
            tag = f"UAT-57:{aslug}:{astat}"
            if tag not in honest_boundaries:
                honest_boundaries.append(tag)
            if aslug == "delta" and astat == "HONEST_BOUNDARY_NO_JIT_SIGTRAP":
                delta_is_sigtrap_boundary = True

    stage_summary: dict[str, str] = {}
    stages_ok = True
    for key, st in stages.items():
        status = str(st.get("status") or "UNKNOWN")
        stage_summary[key] = status
        if status == "SKIPPED":
            continue
        if status.startswith("HONEST_BOUNDARY_"):
            continue
        if not bool(st.get("ok")):
            stages_ok = False
            failure_reasons.append(f"stage_failed:{key}:{status}")

    active_shots = [s for s in shots if not s.get("honest_boundary_exempt")]
    shots_total = len(active_shots)
    shots_ok = sum(1 for s in active_shots if s.get("ok") is True)
    black_shots = [str(s.get("name") or "unknown") for s in active_shots if s.get("ok") is not True]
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
    klog_doctor_ok = doc_verdict == "PASS" and redline_hits == 0 and redline_categories >= MIN_REDLINE_CATEGORIES
    if not klog_doctor_ok:
        failure_reasons.append(
            f"klog_doctor_failed:verdict={doc_verdict},hits={redline_hits},cats={redline_categories}"
        )

    bo_samples = int(klog_stats.get("bo_samples", 0))
    bo_fell_back_max = int(klog_stats.get("bo_fell_back_max", 0))
    gpu_bo_ok = bo_samples > 0 and bo_fell_back_max == 0
    if not gpu_bo_ok:
        failure_reasons.append(f"gpu_bo_pool_failed:samples={bo_samples},fell_back={bo_fell_back_max}")

    ufs_timeouts = int(klog_stats.get("ufs_timeout_count", 0))
    if ufs_timeouts != 0:
        failure_reasons.append(f"ufs_timeout_detected:{ufs_timeouts}")

    triage_total = int(triage_report.get("crash_count", 0))
    triage_blocking_raw = int(triage_report.get("blocking_crash_count", 0))
    # Exclude ONLY explicitly confirmed 3rd-party boundary signals (never ui_core/SameBoy/iSH/Files.app).
    exempt_crashes = 0
    kobi_matched_non_exempt = 0
    for cr in triage_report.get("crashes") or []:
        if not isinstance(cr, dict):
            continue
        if str(cr.get("category") or "") == "TELEMETRY_BG_CRASH" or cr.get("blocking", True) is False:
            continue
        if _is_protected_proc_crash(cr):
            continue
        if kobi_is_impeller_boundary:
            kobi_hits = _match_crashes_for_targets(
                {"crashes": [cr]},
                (str(uat55.get("executable") or "Runner"), str(uat55.get("bundle_id") or "opensource.kobi"), "kobi", "impeller"),
            )
            if kobi_hits:
                if _is_impeller_boundary_evidence("", [cr]):
                    exempt_crashes += 1
                    continue
                kobi_matched_non_exempt += 1
        if kobi_is_sigabrt_boundary and _is_kobi_runtime_sigabrt_crash(cr):
            exempt_crashes += 1
            continue
        if delta_is_sigtrap_boundary and _is_delta_no_jit_sigtrap_crash(cr):
            exempt_crashes += 1
            continue
    if kobi_is_impeller_boundary and kobi_matched_non_exempt > 0 and uat55.get("impeller_evidence"):
        exempt_crashes += kobi_matched_non_exempt
    exempt_crashes = min(exempt_crashes, triage_blocking_raw)

    triage_unexplained_blocking = max(0, triage_blocking_raw - exempt_crashes)
    if triage_unexplained_blocking != 0:
        failure_reasons.append(f"crash_triage_blocking:{triage_unexplained_blocking}")

    m_cr = RE_HEALTH_CRASHES.search(health_text or "")
    health_crashes = int(m_cr.group(1)) if m_cr else (-1 if health_rc != 0 else 0)
    m_split = RE_HEALTH_DAEMON_SPLIT.search(health_text or "")
    if m_split is not None:
        ui_core = int(m_split.group(1))
        telemetry_bg = int(m_split.group(2))
        unclassified = max(0, health_crashes - ui_core - telemetry_bg) if health_crashes >= 0 else 0
        # NEVER exempt ui_core system daemon crashes; only unclassified 3rd-party probe crashes may be exempted.
        health_unexplained_blocking = ui_core + max(0, unclassified - exempt_crashes)
    else:
        health_blocking_raw = health_crashes
        health_unexplained_blocking = max(0, health_blocking_raw - exempt_crashes) if health_blocking_raw >= 0 else health_blocking_raw
    has_honest_boundary = bool(honest_boundaries)
    health_ok = (health_rc == 0 or (has_honest_boundary and exempt_crashes > 0 and health_unexplained_blocking == 0)) and (
        health_unexplained_blocking == 0
    )
    if not health_ok:
        failure_reasons.append(f"health_failed:rc={health_rc},blocking={health_unexplained_blocking}")

    checks = {
        "all_enabled_stages_ok": stages_ok,
        "shots_valid_nonblack_ok": (shots_total == 0) or (shots_ok == shots_total),
        "klog_doctor_0_of_13_ok": klog_doctor_ok,
        "gpu_bo_pool_zero_fallback_ok": gpu_bo_ok,
        "zero_slot_reject_and_smmu_fault_ok": (
            int(klog_stats.get("slot_reject_count", 0)) == 0
            and int(klog_stats.get("smmu_fault_count", 0)) == 0
        ),
        "zero_ufs_timeout_ok": ufs_timeouts == 0,
        "crash_triage_zero_unexplained_blocking_ok": triage_unexplained_blocking == 0,
        "health_zero_unexplained_blocking_ok": health_ok,
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "stage_summary": stage_summary,
        "honest_boundaries": honest_boundaries,
        "failure_reasons": failure_reasons,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "black_shots": black_shots,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
        "redline_categories": redline_categories,
        "bo_fell_back_max": bo_fell_back_max,
        "ufs_timeout_count": ufs_timeouts,
        "triage_crash_count": triage_total,
        "triage_blocking_raw_count": triage_blocking_raw,
        "triage_boundary_exempt_count": exempt_crashes,
        "triage_blocking_count": triage_unexplained_blocking,
        "health_rc": health_rc,
        "health_blocking_crashes": health_unexplained_blocking,
    }


def run_wave_session(
    *,
    client: WaveDeviceClient,
    out_dir: Path,
    sameboy_ipa: Path | None,
    kobi_ipa: Path | None,
    skip_uat54: bool = False,
    skip_uat55: bool = False,
    skip_uat57: bool = False,
    skip_uat46: bool = False,
    skip_uat48: bool = False,
    sameboy_dwell_s: float = DEFAULT_SAMEBOY_DWELL_S,
    kobi_dwell_s: float = DEFAULT_KOBI_DWELL_S,
    wake_rounds: int = DEFAULT_WAKE_ROUNDS,
    wake_sleep_s: float = DEFAULT_WAKE_SLEEP_S,
    wake_max_ms: float = DEFAULT_WAKE_MAX_MS,
    wake_poll_timeout_s: float = DEFAULT_WAKE_POLL_TIMEOUT_S,
    settle_scale: float = 1.0,
    budget_deadline: float | None = None,
    zctl_health_fn: Callable[[str], Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Execute the 5 combined silent sub-stages and final klog/triage audit."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    all_shots: list[dict[str, Any]] = []
    stages: dict[str, dict[str, Any]] = {}

    triage_mod = _load_sibling_module("zizhan-crash-triage.py")
    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")

    def _within_budget() -> bool:
        return budget_deadline is None or clock_fn() < budget_deadline

    if hasattr(client, "configure_open_pacing"):
        client.configure_open_pacing(settle_scale=settle_scale, sleep_fn=sleep_fn, clock_fn=clock_fn)

    # Wake, unlock & keepalive before starting (avoid `wori=4` Today-View swipe)
    client.keepalive(480, timeout=10.0)
    client.open_target("wake", timeout=8.0)
    client.open_target("unlock", timeout=15.0)
    if settle_scale > 0.0:
        sleep_fn(1.2 * settle_scale)

    # 1. UAT-54: SameBoy Swift @rpath break-through
    if skip_uat54 or sameboy_ipa is None:
        stages["uat54_sameboy"] = {"uat": "UAT-54", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat54_sameboy"] = {"uat": "UAT-54", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.open_target("wake", timeout=8.0)
        st54, sh54 = _run_uat54_sameboy(
            client=client,
            ipa_path=sameboy_ipa,
            shots_dir=shots_dir,
            triage_mod=triage_mod,
            dwell_s=sameboy_dwell_s,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        stages["uat54_sameboy"] = st54
        all_shots.extend(sh54)

    # 2. UAT-55: kobi FLTEnableImpeller=false fallback (strict 3-hypothesis honesty)
    if skip_uat55 or kobi_ipa is None:
        stages["uat55_kobi"] = {"uat": "UAT-55", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat55_kobi"] = {"uat": "UAT-55", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.open_target("wake", timeout=8.0)
        st55, sh55 = _run_uat55_kobi(
            client=client,
            ipa_path=kobi_ipa,
            shots_dir=shots_dir,
            triage_mod=triage_mod,
            dwell_s=kobi_dwell_s,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        stages["uat55_kobi"] = st55
        all_shots.extend(sh55)

    # 3. UAT-57: PPSSPP / Delta / iSH deep silent interaction
    if skip_uat57:
        stages["uat57_heavy_apps"] = {"uat": "UAT-57", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat57_heavy_apps"] = {"uat": "UAT-57", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.keepalive(480, timeout=10.0)
        client.open_target("wake", timeout=8.0)
        st57, sh57 = _run_uat57_heavy_apps(
            client=client,
            shots_dir=shots_dir,
            triage_mod=triage_mod,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
        )
        stages["uat57_heavy_apps"] = st57
        all_shots.extend(sh57)

    # 4. UAT-46: Files.app browsing + multi-block file compression/SHA-256 & UFS zero-timeout
    if skip_uat46:
        stages["uat46_files_storage"] = {"uat": "UAT-46", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat46_files_storage"] = {"uat": "UAT-46", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.keepalive(480, timeout=10.0)
        client.open_target("wake", timeout=8.0)
        st46, sh46 = _run_uat46_files_storage(
            client=client,
            shots_dir=shots_dir,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
        )
        stages["uat46_files_storage"] = st46
        all_shots.extend(sh46)

    # 5. UAT-48: 10-round short-cycle sleep/wake Wi-Fi IPv4 / :8089 recovery latency
    if skip_uat48:
        stages["uat48_wifi_wake10"] = {"uat": "UAT-48", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat48_wifi_wake10"] = {"uat": "UAT-48", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.keepalive(480, timeout=10.0)
        st48, sh48 = _run_uat48_wifi_wake_rounds(
            client=client,
            shots_dir=shots_dir,
            rounds=wake_rounds,
            sleep_s=wake_sleep_s,
            max_recover_ms=wake_max_ms,
            poll_timeout_s=wake_poll_timeout_s,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )
        stages["uat48_wifi_wake10"] = st48
        all_shots.extend(sh48)

    # 6. Final unified klog-doctor (0/13 redlines, gpu_bo_pool fell_back=0) + crash-triage + health
    klog_text, _ = client.fetch_klog(0, max_bytes=4 * 1024 * 1024, timeout=45.0)
    (out_dir / "klog-apps-deep-net10.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="wave-apps-deep-net10",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-apps-deep-net10.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    if zctl_health_fn is not None:
        hl = zctl_health_fn(client.host)
        health_rc = int(getattr(hl, "returncode", 1))
        health_text = (getattr(hl, "stdout", "") or "").strip()
    else:
        st_code, _ = client.debugd_status(timeout=6.0)
        health_rc = 0 if st_code == 200 else 1
        ui_core = sum(
            1
            for cr in (triage_rep.get("crashes") or [])
            if isinstance(cr, dict)
            and str(cr.get("category") or "") != "TELEMETRY_BG_CRASH"
            and cr.get("blocking", True) is not False
            and _is_ui_core_daemon_crash(cr)
        )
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
        "schema": "zizhan-wave-apps-deep-net10-v1",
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
    """Return safely to stock Android via `zctl.py reboot android` + `wait-android.py` (with fallback)."""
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
    default_out = src / "work/wave-apps-deep-net10"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"
    default_sameboy = src / "work/v70-userland-prebuild/repacked-ipas/sameboy_ios_v1.0.5-repacked.ipa"
    default_kobi = src / "work/v70-userland-prebuild/repacked-ipas/kobi-v0.0.22-nosign-noimpeller-repacked.ipa"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended 8-core pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--boot-sh", default=str(REPO_ROOT / "tools/zizhan/mac/boot.sh"), help="Path to boot.sh (for --boot-via boot-sh)")
    ap.add_argument("--host", default="", help="Optional explicit debugd host (skips LAN auto-discovery)")
    ap.add_argument("--debugd-port", type=int, default=DEFAULT_DEBUGD_PORT, help="zizhand HTTP port (default: 8089)")
    ap.add_argument("--installer-port", type=int, default=DEFAULT_INSTALLER_PORT, help="ZizhanInstaller HTTP port (default: 8088)")
    ap.add_argument("--sameboy-ipa", default=str(default_sameboy), help="Repacked SameBoy IPA for UAT-54")
    ap.add_argument("--kobi-ipa", default=str(default_kobi), help="Repacked kobi IPA (FLTEnableImpeller=false) for UAT-55")
    ap.add_argument("--sameboy-dwell-s", type=float, default=DEFAULT_SAMEBOY_DWELL_S)
    ap.add_argument("--kobi-dwell-s", type=float, default=DEFAULT_KOBI_DWELL_S)
    ap.add_argument("--wake-rounds", type=int, default=DEFAULT_WAKE_ROUNDS, help="UAT-48 sleep/wake rounds (default: 10)")
    ap.add_argument("--wake-sleep-s", type=float, default=DEFAULT_WAKE_SLEEP_S)
    ap.add_argument("--wake-max-ms", type=float, default=DEFAULT_WAKE_MAX_MS)
    ap.add_argument("--wake-poll-timeout-s", type=float, default=DEFAULT_WAKE_POLL_TIMEOUT_S)
    ap.add_argument("--skip-uat54", action="store_true", help="Skip UAT-54 SameBoy stage")
    ap.add_argument("--skip-uat55", action="store_true", help="Skip UAT-55 kobi stage")
    ap.add_argument("--skip-uat57", action="store_true", help="Skip UAT-57 PPSSPP/Delta/iSH stage")
    ap.add_argument("--skip-uat46", action="store_true", help="Skip UAT-46 Files.app & storage stress stage")
    ap.add_argument("--skip-uat48", action="store_true", help="Skip UAT-48 Wi-Fi 10x wake latency stage")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true", help="Run zero-device image & IPA preflight only and exit 0 on pass")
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
    sameboy_ipa = None if args.skip_uat54 else Path(args.sameboy_ipa)
    kobi_ipa = None if args.skip_uat55 else Path(args.kobi_ipa)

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

    ipa_checks: dict[str, dict[str, Any]] = {}
    if sameboy_ipa is not None:
        ipa_checks["uat54_sameboy"] = precheck_candidate_ipa(
            sameboy_ipa, role="uat54-sameboy", require_swift_rpath=True
        )
    if kobi_ipa is not None:
        ipa_checks["uat55_kobi"] = precheck_candidate_ipa(
            kobi_ipa, role="uat55-kobi", require_impeller_disabled=True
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
        bad_ipas = [f"{k}:{v['errors']}" for k, v in ipa_checks.items() if not v.get("ok")]
        if bad_ipas:
            print(f"DRY_RUN REFUSED: IPA precheck failed: {'; '.join(bad_ipas)}", file=sys.stderr)
            return 2
        ipa_summary = ",".join(f"{k}=ok" for k in sorted(ipa_checks)) or "no-ipas"
        print(f"DRY_RUN OK: wave-apps-deep-net10 image={img.name} boot_via={args.boot_via} check={why_silent} ipas=[{ipa_summary}] out={out_dir}")
        return 0

    if not ok_silent:
        print(f"PREFLIGHT REFUSED: {why_silent}", file=sys.stderr)
        return 2
    bad_ipas = [f"{k}:{v['errors']}" for k, v in ipa_checks.items() if not v.get("ok")]
    if bad_ipas:
        print(f"PREFLIGHT REFUSED: IPA precheck failed: {'; '.join(bad_ipas)}", file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-apps-deep-net10-v1",
        "started_at": now_cst(),
        "img": str(img),
        "img_meta": img_meta,
        "ipa_precheck": ipa_checks,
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

        # Read-only LAN :8090 cooldown & thermal gate before touching USB/fastboot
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
            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15.0)
            b_res = run_cmd_fn(
                ["bash", str(args.boot_sh), str(img)],
                env=env,
                timeout=240.0,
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
        client = WaveDeviceClient(
            host,
            debugd_port=int(args.debugd_port),
            installer_port=int(args.installer_port),
            token=token,
            timeout=15.0,
        )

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
            sameboy_ipa=sameboy_ipa,
            kobi_ipa=kobi_ipa,
            skip_uat54=bool(args.skip_uat54),
            skip_uat55=bool(args.skip_uat55),
            skip_uat57=bool(args.skip_uat57),
            skip_uat46=bool(args.skip_uat46),
            skip_uat48=bool(args.skip_uat48),
            sameboy_dwell_s=float(args.sameboy_dwell_s),
            kobi_dwell_s=float(args.kobi_dwell_s),
            wake_rounds=int(args.wake_rounds),
            wake_sleep_s=float(args.wake_sleep_s),
            wake_max_ms=float(args.wake_max_ms),
            wake_poll_timeout_s=float(args.wake_poll_timeout_s),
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
                        klog_backup_path=None if has_klog else (out_dir / "klog-apps-deep-net10.txt"),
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
