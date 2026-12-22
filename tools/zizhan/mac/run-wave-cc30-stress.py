#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-32 100%-silent Control Center & 4-way rotation 30-round extreme pull stress runner.

Exercises Control Center presentation/dismissal across 30 consecutive stress rounds in one bounded
unattended silent boot (`pong_autoreset=<60..3600>`, `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`,
`zizhan_debugd=1`, no `zizhan_audio_attended=1`):
  - Fast vs slow Control Center top-right edge pulls;
  - 4-way orientation tilt switches (`wori=4, 1, 3, 2` via `:8089 /api/input?op=accel`) followed
    immediately by edge-calibrated 20 pt Control Center pulls;
  - Lock/wake-unlock transitions followed by Control Center pull;
  - Alternating Notification Center pull/dismiss and Control Center pull.

Every round verifies:
  - `open cc-status` reports >=12 modules with `pop >= 0.99` and `anims == 0`, and presented state;
  - After dismiss, `cc_state == 0` (via `open orient-status` / `open cc-status`);
  - Periodic screenshots pass stdlib PNG non-black verification.

Final audit enforces `zizhan-klog-doctor.py` (`0/13` redlines), `zizhan-crash-triage.py`
(`blocking == 0`), `zctl health` (`rc == 0`, `blocking == 0`), zero `Unbalanced calls`, atomic
`summary.json` persistence, and automatic return to stock Android.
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
MIN_REDLINE_CATEGORIES = 13
DEFAULT_ROUNDS = 30
REQUIRED_CC_MODULES = 12
MIN_CC_POP = 0.99

# Raw unrotated 2160x1916 ZizhanDebugBridge inner-panel coordinates calibrated to 20 pt (40 px)
# from each orientation's visual top edge (aligned with run-wave-obs15-16.py Gate #7).
CC_4WAY_PULL_SPEC: dict[int, dict[str, Any]] = {
    4: {
        "pull": (40, 180, 640, 180),
        "notif_pull": (40, 960, 680, 960),
        "notif_dismiss": (1750, 960, 260, 960),
        "dismiss": (1750, 1500),
        "accel": (0, 4145, 8888),
    },
    1: {
        "pull": (2000, 40, 2000, 640),
        "notif_pull": (1080, 40, 1080, 680),
        "notif_dismiss": (1080, 1650, 1080, 260),
        "dismiss": (400, 1500),
        "accel": (4145, 0, 8888),
    },
    3: {
        "pull": (2119, 1736, 1519, 1736),
        "notif_pull": (2119, 960, 1480, 960),
        "notif_dismiss": (400, 960, 1900, 960),
        "dismiss": (400, 400),
        "accel": (0, -4145, 8888),
    },
    2: {
        "pull": (160, 1875, 160, 1275),
        "notif_pull": (1080, 1875, 1080, 1235),
        "notif_dismiss": (1080, 260, 1080, 1650),
        "dismiss": (1750, 400),
        "accel": (-4145, 0, 8888),
    },
}

ROUND_SCENARIOS: tuple[str, ...] = (
    "fast_pull",
    "slow_pull",
    "rotate_pull",
    "lock_wake_pull",
    "notif_alt_pull",
)
ROTATION_CYCLE: tuple[int, ...] = (4, 1, 3, 2)

RE_CC_STATUS_HDR = re.compile(
    r"Zizhan cc18:\s+cc-status\s+wori=(-?\d+)\s+active=(-?\d+)\s+laid=(-?\d+)\s+whid=(-?\d+)"
    r"[^\r\n]*?\bpstate=(-?\d+)"
)
RE_CC_MOD = re.compile(
    r"Zizhan cc18:\s+mod\[(\d+)\][^\r\n]*?\bhid=(-?\d+)\s+ma=(-?[0-9.]+)\s+ca=(-?[0-9.]+)"
    r"\s+pop=(-?[0-9.]+)\s+anims=(-?\d+)\s+c2=(-?[0-9.]+)"
)
RE_ORIENT_STATUS = re.compile(
    r"Zizhan scene18:\s+(?:orient-status|boot orient state)\s+"
    r"locked=(-?\d+)\s+lock_ori=(-?\d+)\s+active_ori=(-?\d+)"
    r"(?:\s+cc_state=(-?\d+))?"
)
RE_UNBALANCED_CALLS = re.compile(r"Unbalanced calls to begin/end appearance transitions", re.IGNORECASE)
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
    mod_name = "zizhan_cc30_stress_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_cc30_stress_boot_guards")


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
    """Validate PNG readability, dimensions, `mean_luma`, and `nonblack_ratio`."""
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
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            luma_sum += luma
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


def verify_silent_wave_image(image_path: Path) -> tuple[bool, str]:
    """Validate unattended silence invariants via `zizhan_boot_guards` before touching hardware."""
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


def parse_latest_cc_status(klog_text: str) -> dict[str, Any]:
    """Parse the latest `Zizhan cc18: cc-status` block and its `mod[0..N]` module rows."""
    lines = (klog_text or "").splitlines()
    last_hdr_idx: int | None = None
    last_hdr_match: re.Match[str] | None = None
    for idx, ln in enumerate(lines):
        m = RE_CC_STATUS_HDR.search(ln)
        if m:
            last_hdr_idx = idx
            last_hdr_match = m
    if last_hdr_idx is None or last_hdr_match is None:
        return {
            "found": False,
            "wori": -1,
            "active_ori": -1,
            "laid_ori": -1,
            "pstate": -1,
            "module_count": 0,
            "modules_ok": False,
            "min_pop": None,
            "max_anims": None,
            "bad_modules": [],
        }

    mods: dict[int, dict[str, Any]] = {}
    for ln in lines[last_hdr_idx + 1 :]:
        if RE_CC_STATUS_HDR.search(ln):
            break
        mm = RE_CC_MOD.search(ln)
        if mm:
            mod_idx = int(mm.group(1))
            mods[mod_idx] = {
                "idx": mod_idx,
                "hid": int(mm.group(2)),
                "ma": float(mm.group(3)),
                "ca": float(mm.group(4)),
                "pop": float(mm.group(5)),
                "anims": int(mm.group(6)),
                "c2": float(mm.group(7)),
            }

    mod_list = [mods[k] for k in sorted(mods)]
    bad_modules = [
        m["idx"]
        for m in mod_list
        if m["pop"] < MIN_CC_POP or m["anims"] != 0 or m["hid"] != 0
    ]
    min_pop = min((m["pop"] for m in mod_list), default=None)
    max_anims = max((m["anims"] for m in mod_list), default=None)
    pstate = int(last_hdr_match.group(5))
    modules_ok = len(mod_list) >= REQUIRED_CC_MODULES and len(bad_modules) == 0

    return {
        "found": True,
        "wori": int(last_hdr_match.group(1)),
        "active_ori": int(last_hdr_match.group(2)),
        "laid_ori": int(last_hdr_match.group(3)),
        "whid": int(last_hdr_match.group(4)),
        "pstate": pstate,
        "module_count": len(mod_list),
        "modules_ok": modules_ok,
        "min_pop": round(min_pop, 3) if min_pop is not None else None,
        "max_anims": max_anims,
        "bad_modules": bad_modules,
    }


def parse_latest_orient_cc_state(klog_text: str) -> dict[str, int] | None:
    """Parse latest `Zizhan scene18: orient-status` (falling back to `cc-status pstate`)."""
    matches = list(RE_ORIENT_STATUS.finditer(klog_text or ""))
    if matches:
        m = matches[-1]
        return {
            "locked": int(m.group(1)),
            "lock_ori": int(m.group(2)),
            "active_ori": int(m.group(3)),
            "cc_state": int(m.group(4)) if m.group(4) is not None else -1,
        }
    cc = parse_latest_cc_status(klog_text)
    if cc["found"]:
        return {
            "locked": 0,
            "lock_ori": -1,
            "active_ori": cc["active_ori"],
            "cc_state": cc["pstate"],
        }
    return None


def poll_orient_settled(
    query_fn: Callable[[], dict[str, int] | None],
    target_ori: int,
    *,
    max_attempts: int = 5,
    poll_wait_s: float = 0.4,
    sleep_fn: Callable[[float], Any] = time.sleep,
) -> tuple[dict[str, int] | None, int]:
    """Bounded poll `open orient-status` after accel injection until `active_ori == target_ori`."""
    attempts = max(1, int(max_attempts))
    st = query_fn()
    polls = 0
    while polls < (attempts - 1) and (not isinstance(st, dict) or st.get("active_ori") != target_ori):
        if poll_wait_s > 0.0:
            sleep_fn(poll_wait_s)
        st = query_fn()
        polls += 1
    return st, polls


def poll_cc_open_settled(
    query_fn: Callable[[], dict[str, Any]],
    *,
    max_attempts: int = 5,
    poll_wait_s: float = 0.35,
    sleep_fn: Callable[[float], Any] = time.sleep,
) -> tuple[dict[str, Any], int]:
    """Bounded poll `open cc-status` while Control Center is in transient `pstate == 1` (Presenting).

    Stops immediately on `pstate == 2` (Presented), `pstate == 0` (Dismissed), `pstate == 3`
    (Dismissing), or missing block; never masks a `pstate == 2` module regression by re-polling.
    """
    attempts = max(1, int(max_attempts))
    cc = query_fn()
    polls = 0
    while polls < (attempts - 1) and isinstance(cc, dict) and cc.get("found") and cc.get("pstate") == 1:
        if poll_wait_s > 0.0:
            sleep_fn(poll_wait_s)
        cc = query_fn()
        polls += 1
    return cc, polls


def poll_cc_dismiss_settled(
    query_fn: Callable[[], dict[str, int] | None],
    *,
    max_attempts: int = 5,
    poll_wait_s: float = 0.35,
    sleep_fn: Callable[[float], Any] = time.sleep,
) -> tuple[dict[str, int] | None, int]:
    """Bounded poll `open orient-status` while Control Center is in transient `cc_state == 3` (Dismissing).

    Stops immediately on `cc_state == 0` (Dismissed), `cc_state == 2` (stuck Presented), or
    any non-3 state. Never relaxes the strict requirement that dismiss must settle to `cc_state == 0`.
    """
    attempts = max(1, int(max_attempts))
    st = query_fn()
    polls = 0
    while polls < (attempts - 1) and isinstance(st, dict) and st.get("cc_state") == 3:
        if poll_wait_s > 0.0:
            sleep_fn(poll_wait_s)
        st = query_fn()
        polls += 1
    return st, polls


def _default_accel_post(host: str, src: Path, params: dict[str, str], timeout: float = 10.0) -> tuple[int, str]:
    """Post `/api/input?op=accel&...` to debugd :8089 with explicit timeout and no proxy."""
    tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if not tok:
        tf = src / "work/.zizhan-dbg-token"
        if tf.is_file():
            tok = tf.read_text(encoding="utf-8", errors="ignore").strip()
    qs = urllib.parse.urlencode(params)
    url = f"http://{host}:8089/api/input?{qs}"
    headers = {"Connection": "close"}
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(url, data=b"", headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), str(exc)
    except Exception as exc:
        return 0, repr(exc)


def evaluate_cc30_verdict(
    *,
    rounds: list[dict[str, Any]],
    expected_rounds: int,
    shots: list[dict[str, Any]],
    unbalanced_calls: int,
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    triage_report: dict[str, Any],
) -> dict[str, Any]:
    """Compute strict UAT-32 30-round Control Center & rotation stress verdict."""
    failure_reasons: list[str] = []

    rounds_passed = sum(1 for r in rounds if r.get("ok") is True)
    failed_rounds = [int(r.get("round", 0)) for r in rounds if r.get("ok") is not True]
    rounds_ok = len(rounds) == expected_rounds and rounds_passed == expected_rounds
    if not rounds_ok:
        failure_reasons.append(f"cc30_rounds_failed:{rounds_passed}/{expected_rounds},failed={failed_rounds[:10]}")

    shots_total = len(shots)
    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    black_shots = [str(s.get("name") or "unknown") for s in shots if s.get("ok") is not True]
    if shots_total == 0 or black_shots:
        failure_reasons.append(f"black_or_invalid_shots:{','.join(black_shots) or 'none'}")

    if unbalanced_calls != 0:
        failure_reasons.append(f"unbalanced_appearance_calls:{unbalanced_calls}")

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

    checks = {
        "all_rounds_cc_modules_and_dismiss_ok": rounds_ok,
        "shots_valid_nonblack_ok": shots_total > 0 and shots_ok == shots_total,
        "zero_unbalanced_calls_ok": unbalanced_calls == 0,
        "klog_doctor_0_of_13_ok": (
            doc_verdict == "PASS" and redline_hits == 0 and redline_categories >= MIN_REDLINE_CATEGORIES
        ),
        "crash_triage_zero_blocking_ok": triage_blocking == 0,
        "health_zero_blocking_ok": health_rc == 0 and health_blocking == 0,
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "failure_reasons": failure_reasons,
        "rounds_passed": rounds_passed,
        "rounds_total": expected_rounds,
        "failed_rounds": failed_rounds,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "black_shots": black_shots,
        "unbalanced_calls": unbalanced_calls,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
        "redline_categories": redline_categories,
        "triage_crash_count": triage_total,
        "triage_blocking_count": triage_blocking,
        "health_rc": health_rc,
        "health_blocking_crashes": health_blocking,
    }


def run_cc30_stress_session(
    *,
    host: str,
    src_root: Path,
    out_dir: Path,
    rounds_count: int = DEFAULT_ROUNDS,
    zctl_fn: Callable[..., Any],
    accel_fn: Callable[[str, dict[str, str]], tuple[int, str]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    settle_scale: float = 1.0,
) -> tuple[str, dict[str, Any]]:
    """Execute 30-round Control Center & 4-way rotation extreme stress suite against `:8089`."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots: list[dict[str, Any]] = []
    round_records: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    def _rc(res: Any) -> int:
        return int(getattr(res, "returncode", 1))

    def _post_accel(params: dict[str, str]) -> int:
        if accel_fn is not None:
            code, _body = accel_fn(host, params)
            return int(code)
        code, _body = _default_accel_post(host, src_root, params, timeout=10.0)
        return int(code)

    def _cap(name: str, *, allow_steady_recapture: bool = False) -> tuple[dict[str, Any], bool]:
        path = shots_dir / name
        r = zctl_fn(
            host, "shot", "--panel", "inner", "--format", "png", "--scale", "2", "-o", str(path), timeout=25
        )
        info = analyze_png(path) if _rc(r) == 0 else {"name": name, "ok": False, "error": f"shot_rc={_rc(r)}"}
        info["shot_rc"] = _rc(r)
        info["name"] = name
        recaptured = False
        if allow_steady_recapture and not info.get("ok"):
            _slp(0.4)
            r2 = zctl_fn(
                host, "shot", "--panel", "inner", "--format", "png", "--scale", "2", "-o", str(path), timeout=25
            )
            info = analyze_png(path) if _rc(r2) == 0 else {"name": name, "ok": False, "error": f"shot_rc={_rc(r2)}"}
            info["shot_rc"] = _rc(r2)
            info["name"] = name
            info["recaptured"] = True
            recaptured = True
        shots.append(info)
        return info, recaptured

    def _pull_klog_tail() -> str:
        res = zctl_fn(host, "log", "--since", "-1", "--tail", "65536", timeout=25)
        return getattr(res, "stdout", "") or ""

    def _query_cc_status(cmd_rcs_out: list[int]) -> dict[str, Any]:
        cmd_rcs_out.append(_rc(zctl_fn(host, "open", "cc-status", timeout=15)))
        _slp(0.35)
        return parse_latest_cc_status(_pull_klog_tail())

    def _query_orient_status(cmd_rcs_out: list[int]) -> dict[str, int] | None:
        cmd_rcs_out.append(_rc(zctl_fn(host, "open", "orient-status", timeout=15)))
        _slp(0.35)
        return parse_latest_orient_cc_state(_pull_klog_tail())

    # Wake + unlock & keepalive before starting (no stray wori=4 swipe that opens Today View)
    zctl_fn(host, "keepalive", "600", timeout=15)
    zctl_fn(host, "open", "wake", timeout=15)
    _slp(0.6)
    zctl_fn(host, "open", "unlock", timeout=15)
    _slp(1.4)
    _cap("00-home-start.png")

    cur_ori = 4
    rot_idx = 0
    try:
        for idx in range(1, rounds_count + 1):
            if idx % 10 == 1:
                zctl_fn(host, "keepalive", "600", timeout=15)
            scenario = ROUND_SCENARIOS[(idx - 1) % len(ROUND_SCENARIOS)]
            cmd_rcs: list[int] = []
            accel_http = 200
            rotate_polls = 0
            rotate_active_ori: int | None = None

            if scenario == "rotate_pull":
                rot_idx = (rot_idx + 1) % len(ROTATION_CYCLE)
                cur_ori = ROTATION_CYCLE[rot_idx]
                ax, ay, az = CC_4WAY_PULL_SPEC[cur_ori]["accel"]
                accel_http = _post_accel({"op": "accel", "x": str(ax), "y": str(ay), "z": str(az)})
                _slp(1.4)
                rot_st, rotate_polls = poll_orient_settled(
                    lambda: _query_orient_status(cmd_rcs),
                    cur_ori,
                    max_attempts=5,
                    poll_wait_s=0.4 * settle_scale if settle_scale > 0.0 else 0.0,
                    sleep_fn=sleep_fn,
                )
                rotate_active_ori = rot_st.get("active_ori") if isinstance(rot_st, dict) else None
                # Allow SpringBoard rotation crossfade animation to finish before edge pull
                _slp(0.6)
            elif scenario == "lock_wake_pull":
                cmd_rcs.append(_rc(zctl_fn(host, "key", "power", "--ms", "70", timeout=15)))
                _slp(1.0)
                cmd_rcs.append(_rc(zctl_fn(host, "open", "wake", timeout=15)))
                _slp(0.6)
                cmd_rcs.append(_rc(zctl_fn(host, "open", "unlock", timeout=15)))
                _slp(1.0)
            elif scenario == "notif_alt_pull":
                ns = CC_4WAY_PULL_SPEC[cur_ori]["notif_pull"]
                nd = CC_4WAY_PULL_SPEC[cur_ori]["notif_dismiss"]
                cmd_rcs.append(
                    _rc(
                        zctl_fn(
                            host,
                            "swipe",
                            str(ns[0]),
                            str(ns[1]),
                            str(ns[2]),
                            str(ns[3]),
                            "--ms",
                            "180",
                            timeout=15,
                        )
                    )
                )
                _slp(0.6)
                cmd_rcs.append(
                    _rc(
                        zctl_fn(
                            host,
                            "swipe",
                            str(nd[0]),
                            str(nd[1]),
                            str(nd[2]),
                            str(nd[3]),
                            "--ms",
                            "160",
                            timeout=15,
                        )
                    )
                )
                _slp(0.5)

            spec = CC_4WAY_PULL_SPEC[cur_ori]
            px0, py0, px1, py1 = spec["pull"]
            pull_ms = "110" if scenario == "fast_pull" else ("320" if scenario == "slow_pull" else "180")
            cmd_rcs.append(
                _rc(
                    zctl_fn(
                        host,
                        "swipe",
                        str(px0),
                        str(py0),
                        str(px1),
                        str(py1),
                        "--ms",
                        pull_ms,
                        timeout=15,
                    )
                )
            )
            _slp(1.2)

            cc_open, open_polls = poll_cc_open_settled(
                lambda: _query_cc_status(cmd_rcs),
                max_attempts=5,
                poll_wait_s=0.35 * settle_scale if settle_scale > 0.0 else 0.0,
                sleep_fn=sleep_fn,
            )

            presented_ok = bool(
                cc_open["found"]
                and cc_open["modules_ok"]
                and (
                    cc_open["pstate"] == 2
                    or (cc_open["pstate"] == 1 and cc_open.get("whid", 0) == 0)
                )
            )

            shot_ok: bool | None = None
            shot_recaptured = False
            if idx in (1, rounds_count) or idx % 5 == 0 or scenario == "rotate_pull":
                sh, shot_recaptured = _cap(
                    f"r{idx:02d}-{scenario}-ori{cur_ori}.png",
                    allow_steady_recapture=presented_ok,
                )
                shot_ok = bool(sh.get("ok"))

            # Dismiss Control Center and bounded-poll while cc_state == 3 (Dismissing) until cc_state == 0
            dx, dy = spec["dismiss"]
            cmd_rcs.append(_rc(zctl_fn(host, "tap", str(dx), str(dy), "--ms", "55", timeout=15)))
            _slp(0.9)
            dismiss_st, dismiss_polls = poll_cc_dismiss_settled(
                lambda: _query_orient_status(cmd_rcs),
                max_attempts=5,
                poll_wait_s=0.35 * settle_scale if settle_scale > 0.0 else 0.0,
                sleep_fn=sleep_fn,
            )
            dismiss_cc_state = dismiss_st.get("cc_state") if dismiss_st else -1

            dismiss_ok = dismiss_cc_state == 0
            round_ok = (
                all(rc == 0 for rc in cmd_rcs)
                and (accel_http == 200)
                and presented_ok
                and dismiss_ok
                and (shot_ok is not False)
            )
            round_records.append(
                {
                    "round": idx,
                    "scenario": scenario,
                    "ori": cur_ori,
                    "pull_ms": int(pull_ms),
                    "accel_http": accel_http,
                    "rotate_polls": rotate_polls,
                    "rotate_active_ori": rotate_active_ori,
                    "cc_pstate": cc_open["pstate"],
                    "cc_open_polls": open_polls,
                    "module_count": cc_open["module_count"],
                    "min_pop": cc_open["min_pop"],
                    "max_anims": cc_open["max_anims"],
                    "bad_modules": cc_open["bad_modules"],
                    "dismiss_cc_state": dismiss_cc_state,
                    "dismiss_polls": dismiss_polls,
                    "shot_ok": shot_ok,
                    "shot_recaptured": shot_recaptured,
                    "ok": round_ok,
                }
            )
    finally:
        # Always restore live SLPI accel auto mode before leaving session
        _post_accel({"op": "accel", "state": "auto"})

    # Final health + klog-doctor + crash-triage audit
    hl = zctl_fn(host, "health", timeout=25)
    health_text = (getattr(hl, "stdout", "") or "").strip()
    health_rc = _rc(hl)

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=45)
    klog_text = getattr(klog_p, "stdout", "") or ""
    (out_dir / "klog-cc30-stress.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="uat32-cc30-stress",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    triage_mod = _load_sibling_module("zizhan-crash-triage.py")
    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-cc30-stress.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    unbalanced_calls = len(RE_UNBALANCED_CALLS.findall(klog_text))
    verdict = evaluate_cc30_verdict(
        rounds=round_records,
        expected_rounds=rounds_count,
        shots=shots,
        unbalanced_calls=unbalanced_calls,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
    )

    rep: dict[str, Any] = {
        "schema": "zizhan-wave-cc30-stress-v1",
        "rounds": round_records,
        "shots": shots,
        "health": health_text,
        "health_rc": health_rc,
        "klog_bytes": len(klog_text),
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
        "cc30_verdict": verdict,
    }
    return host, rep


def _resolve_boot_via_default() -> str:
    raw = os.environ.get("ZIZHAN_BOOT_VIA", "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase74-v59-tier2-silent/pong-xnu-initial.img"
    default_out = src / "work/uat32-cc30-stress-wave"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS, help="Control Center stress rounds (default: 30)")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true", help="Run zero-device silence preflight only and exit 0 on pass")
    return ap


def run_wave_main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    discover_fn: Callable[[float], str] | None = None,
    zctl_fn: Callable[..., Any] | None = None,
    accel_fn: Callable[[str, dict[str, str]], tuple[int, str]] | None = None,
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

    ok_silent, why_silent = verify_silent_wave_image(img)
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
        print(f"DRY_RUN OK: uat32-cc30-stress image={img.name} rounds={args.rounds} boot_via={args.boot_via} check={why_silent} out={out_dir}")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-cc30-stress-v1",
        "started_at": now_cst(),
        "img": str(img),
        "out": str(out_dir),
        "rounds_requested": args.rounds,
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "boot_no_retry": True,
        "status": "INIT",
    }

    host: str | None = None
    booted_ios = False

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

        host, session_rep = run_cc30_stress_session(
            host=host,
            src_root=src,
            out_dir=out_dir,
            rounds_count=args.rounds,
            zctl_fn=active_zctl,
            accel_fn=accel_fn,
            sleep_fn=sleep_fn,
            settle_scale=args.settle_scale,
        )
        summary.update(session_rep)
        verdict_ok = bool((session_rep.get("cc30_verdict") or {}).get("ok"))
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
                        klog_backup_path=None if has_klog else (out_dir / "klog-cc30-stress.txt"),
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
    verdict = summary.get("cc30_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    return run_wave_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
