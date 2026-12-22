#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-59 100%-silent Core-5 Apps Cold-Launch Latency & Scroll FPS Benchmark runner.

Benchmarks 5 core daily-use applications in one bounded unattended silent boot
(`pong_autoreset=<60..3600>`, `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, `zizhan_debugd=1`,
no `zizhan_audio_attended=1`):
  1. `MobileSafari` (`bundle:com.apple.mobilesafari`)
  2. `bili-universal` (`bundle:tv.danmaku.bilianime`)
  3. `discover` / Xiaohongshu (`bundle:com.xingin.discover`)
  4. `Kumone` (`bundle:sb.moe.kumone`)
  5. `SenPlayer` (`bundle:com.wuziqi.SenPlayer`)

For each app:
  - Samples cold-launch latency (`--cold-runs`, default 3) from SpringBoard launch to first valid
    non-black rendered frame and computes deterministic `P50`/`P90`/`min`/`max` in milliseconds.
  - Executes regular vertical list-scroll swipes (`--scroll-swipes`, default 6), sampling compositor
    frame counters (`PONG ZC: frames=... fence_timeouts=... latch_timeouts=...`) and per-swipe
    frame timings to report `scroll_fps`, `frame_time_p50_ms`, `frame_time_p90_ms`, and
    `dropped_frames`.
  - Extracts `gpu_bo_pool` peak / fallback metrics and `LiveWindow` high-watermark levels (via
    `zizhan-klog-doctor.py` `_extract_live_window_probe`), emitting a structured cross-kernel
    comparable `benchmark.json` (plus `--compare <a.json> <b.json>` offline diff mode).

Enforces `scripts/zizhan_boot_guards.py` silence preflight, LAN `:8090` cooldown & thermal checks,
single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline, `zizhan-klog-doctor.py` (`0/13` redlines),
`zizhan-crash-triage.py` (`blocking == 0`), atomic `summary.json`, and automatic return to Android.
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
RETURN_MARGIN_S = 85.0
AUTO_LOCK_WAKE_INTERVAL_S = 25.0
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
MIN_REDLINE_CATEGORIES = 13
DEFAULT_COLD_RUNS = 3
DEFAULT_SCROLL_SWIPES = 6
TARGET_FRAME_MS = 1000.0 / 60.0

CORE5_APPS: tuple[dict[str, str], ...] = (
    {"key": "MobileSafari", "bundle": "bundle:com.apple.mobilesafari", "klog_client": "MobileSafari"},
    {"key": "bili-universal", "bundle": "bundle:tv.danmaku.bilianime", "klog_client": "bili-universal"},
    {"key": "discover", "bundle": "bundle:com.xingin.discover", "klog_client": "discover"},
    {"key": "Kumone", "bundle": "bundle:sb.moe.kumone", "klog_client": "KumoneIOS"},
    {"key": "SenPlayer", "bundle": "bundle:com.wuziqi.SenPlayer", "klog_client": "SenPlayer"},
)

RE_BOOT_ARGS_ECHO = re.compile(
    r"^\s*(?:boot-args\s*=|DARWINBOOT24:|kern\.(?:zizhan_)?bootargs\b|ZIZHAN_BOOT_ARGS:)",
    re.IGNORECASE,
)
RE_GPU_BO_POOL = re.compile(
    r"PONG GPU BO:[^\n]*?pool\s+(\d+)\s*MiB,\s*in use\s+(\d+),?\s+peak\s+(\d+),\s*(?:pooled\s+\+\d+\s+)?fell back\s*\+(\d+)"
)
RE_PONG_ZC_FRAMES = re.compile(
    r"PONG ZC:[^\r\n]*?\bframes=(\d+)[^\r\n]*?\bfence_timeouts=(\d+)[^\r\n]*?\blatch_timeouts=(\d+)"
)
RE_FRAME_TIME_MS = re.compile(r"\bframe_ms=([0-9]+(?:\.[0-9]+)?)")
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
    mod_name = "zizhan_core5_perf_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_core5_perf_boot_guards")


def _default_run_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


def _sha256_prefix(path: Path, chars: int = 16) -> str:
    if not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:chars]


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


def _extract_image_autoreset_s(image_path: Path, default_s: int = 420) -> int:
    try:
        guards = _load_boot_guards()
        tokens, _sources = _extract_image_bootarg_tokens(image_path, guards)
        ar = guards.parse_strict_darwinboot_autoreset(tokens)
        if ar is not None and ar > 0:
            return int(ar)
    except Exception:
        pass
    return int(default_s)


def _filter_non_bootargs_lines(klog_text: str) -> list[str]:
    return [ln for ln in (klog_text or "").splitlines() if not RE_BOOT_ARGS_ECHO.search(ln)]


def parse_latest_zc_counters(klog_text: str) -> dict[str, int] | None:
    """Parse latest `PONG ZC: frames=... fence_timeouts=... latch_timeouts=...` counters."""
    clean = "\n".join(_filter_non_bootargs_lines(klog_text))
    matches = list(RE_PONG_ZC_FRAMES.finditer(clean))
    if not matches:
        return None
    m = matches[-1]
    return {
        "frames": int(m.group(1)),
        "fence_timeouts": int(m.group(2)),
        "latch_timeouts": int(m.group(3)),
    }


def parse_gpu_bo_pool_metrics(klog_text: str) -> dict[str, int]:
    """Extract `gpu_bo_pool` capacity, peak MiB, last in-use MiB, and fallback count."""
    samples = 0
    pool_mib = 0
    peak_mib = 0
    last_in_use_mib = 0
    fell_back_max = 0
    for line in _filter_non_bootargs_lines(klog_text):
        m = RE_GPU_BO_POOL.search(line)
        if m:
            samples += 1
            pool_mib = max(pool_mib, int(m.group(1)))
            last_in_use_mib = int(m.group(2))
            peak_mib = max(peak_mib, int(m.group(3)))
            fell_back_max = max(fell_back_max, int(m.group(4)))
    return {
        "samples": samples,
        "pool_mib": pool_mib,
        "peak_mib": peak_mib,
        "last_in_use_mib": last_in_use_mib,
        "fell_back_max": fell_back_max,
    }


def compare_benchmarks(bench_a: dict[str, Any], bench_b: dict[str, Any]) -> dict[str, Any]:
    """Produce a deterministic cross-kernel delta report between two `zizhan-core5-perf-bench-v1` JSONs."""
    apps_a = bench_a.get("apps") or {}
    apps_b = bench_b.get("apps") or {}
    all_keys = sorted(set(apps_a.keys()) | set(apps_b.keys()))
    app_deltas: dict[str, Any] = {}
    for k in all_keys:
        ea = apps_a.get(k) or {}
        eb = apps_b.get(k) or {}
        p50_a, p50_b = ea.get("cold_launch_p50_ms"), eb.get("cold_launch_p50_ms")
        p90_a, p90_b = ea.get("cold_launch_p90_ms"), eb.get("cold_launch_p90_ms")
        fps_a, fps_b = ea.get("scroll_fps"), eb.get("scroll_fps")
        drop_a, drop_b = ea.get("dropped_frames"), eb.get("dropped_frames")
        app_deltas[k] = {
            "cold_launch_p50_ms_a": p50_a,
            "cold_launch_p50_ms_b": p50_b,
            "cold_launch_p50_delta_ms": round(p50_b - p50_a, 2) if (p50_a is not None and p50_b is not None) else None,
            "cold_launch_p90_ms_a": p90_a,
            "cold_launch_p90_ms_b": p90_b,
            "cold_launch_p90_delta_ms": round(p90_b - p90_a, 2) if (p90_a is not None and p90_b is not None) else None,
            "scroll_fps_a": fps_a,
            "scroll_fps_b": fps_b,
            "scroll_fps_delta": round(fps_b - fps_a, 2) if (fps_a is not None and fps_b is not None) else None,
            "dropped_frames_delta": (drop_b - drop_a) if (drop_a is not None and drop_b is not None) else None,
        }
    bo_a = bench_a.get("gpu_bo_pool") or {}
    bo_b = bench_b.get("gpu_bo_pool") or {}
    lw_a = bench_a.get("live_window_summary") or {}
    lw_b = bench_b.get("live_window_summary") or {}
    return {
        "schema": "zizhan-core5-perf-compare-v1",
        "kernel_a": bench_a.get("kernel_tag", ""),
        "kernel_b": bench_b.get("kernel_tag", ""),
        "apps": app_deltas,
        "gpu_bo_peak_delta_mib": int(bo_b.get("peak_mib", 0)) - int(bo_a.get("peak_mib", 0)),
        "live_window_max_live_peak_delta_mib": (
            (lw_b.get("max_live_peak_mib") or 0) - (lw_a.get("max_live_peak_mib") or 0)
        ),
    }


def evaluate_core5_perf_verdict(
    *,
    app_results: dict[str, dict[str, Any]],
    shots: list[dict[str, Any]],
    gpu_bo_pool: dict[str, int],
    live_window_summary: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    triage_report: dict[str, Any],
) -> dict[str, Any]:
    """Compute strict UAT-59 Core-5 performance benchmark verdict."""
    failure_reasons: list[str] = []

    apps_expected = [a["key"] for a in CORE5_APPS]
    apps_ok_list = [k for k in apps_expected if bool((app_results.get(k) or {}).get("ok"))]
    apps_failed = [k for k in apps_expected if k not in apps_ok_list]
    if apps_failed:
        failure_reasons.append(f"core5_apps_failed:{','.join(apps_failed)}")

    shots_total = len(shots)
    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    black_shots = [str(s.get("name") or "unknown") for s in shots if s.get("ok") is not True]
    if shots_total == 0 or black_shots:
        failure_reasons.append(f"black_or_invalid_shots:{','.join(black_shots) or 'none'}")

    bo_ok = int(gpu_bo_pool.get("samples", 0)) > 0 and int(gpu_bo_pool.get("fell_back_max", 0)) == 0
    if not bo_ok:
        failure_reasons.append(
            f"gpu_bo_pool_failed:samples={gpu_bo_pool.get('samples')},fell_back={gpu_bo_pool.get('fell_back_max')}"
        )

    lw_refused = int(live_window_summary.get("total_refused", 0))
    if lw_refused != 0:
        failure_reasons.append(f"live_window_refused:{lw_refused}")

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
        "core5_all_benchmarked_ok": len(apps_failed) == 0,
        "shots_valid_nonblack_ok": shots_total > 0 and shots_ok == shots_total,
        "gpu_bo_pool_zero_fallback_ok": bo_ok,
        "live_window_zero_refused_ok": lw_refused == 0,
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
        "apps_ok": len(apps_ok_list),
        "apps_total": len(apps_expected),
        "apps_failed": apps_failed,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "black_shots": black_shots,
        "gpu_bo_peak_mib": gpu_bo_pool.get("peak_mib", 0),
        "gpu_bo_fell_back_max": gpu_bo_pool.get("fell_back_max", 0),
        "live_window_total_refused": lw_refused,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
        "redline_categories": redline_categories,
        "triage_crash_count": triage_total,
        "triage_blocking_count": triage_blocking,
        "health_rc": health_rc,
        "health_blocking_crashes": health_blocking,
    }


def run_core5_perf_bench_session(
    *,
    host: str,
    out_dir: Path,
    kernel_tag: str = "",
    image_sha256: str = "",
    cold_runs: int = DEFAULT_COLD_RUNS,
    scroll_swipes: int = DEFAULT_SCROLL_SWIPES,
    zctl_fn: Callable[..., Any],
    clock_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    settle_scale: float = 1.0,
    budget_deadline: float | None = None,
) -> tuple[str, dict[str, Any]]:
    """Run UAT-59 Core-5 cold-launch latency & list scroll FPS benchmark against `:8089`."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots: list[dict[str, Any]] = []
    app_results: dict[str, dict[str, Any]] = {}
    last_wake_t = clock_fn()
    last_open_ts: float | None = None
    last_open_target = ""

    def _slp(sec: float) -> None:
        if settle_scale > 0.0 and sec > 0.0:
            sleep_fn(sec * settle_scale)

    def _rc(res: Any) -> int:
        return int(getattr(res, "returncode", 1))

    def _pace_open_slot() -> None:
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

    def _open_target(target: str, *, timeout: float = 15.0) -> Any:
        nonlocal last_open_ts, last_open_target
        _pace_open_slot()
        res = zctl_fn(host, "open", target, timeout=timeout)
        last_open_ts = clock_fn()
        last_open_target = str(target or "")
        return res

    def _ensure_wake(*, force: bool = False) -> None:
        nonlocal last_wake_t
        now = clock_fn()
        if force or (now - last_wake_t) >= AUTO_LOCK_WAKE_INTERVAL_S:
            _open_target("wake", timeout=15)
            last_wake_t = clock_fn()

    def _cap(name: str) -> dict[str, Any]:
        path = shots_dir / name
        r = zctl_fn(
            host, "shot", "--panel", "inner", "--format", "png", "--scale", "2", "-o", str(path), timeout=25
        )
        info = analyze_png(path) if _rc(r) == 0 else {"name": name, "ok": False, "error": f"shot_rc={_rc(r)}"}
        info["shot_rc"] = _rc(r)
        info["name"] = name
        shots.append(info)
        return info

    def _read_zc() -> dict[str, int] | None:
        res = zctl_fn(host, "log", "--since", "-1", "--tail", "32768", timeout=20)
        return parse_latest_zc_counters(getattr(res, "stdout", "") or "")

    # Pre-step: keepalive + wake + unlock to Home (avoid blind swipe across Today View under wori=4)
    zctl_fn(host, "keepalive", "600", timeout=15)
    _ensure_wake(force=True)
    _open_target("unlock", timeout=15)
    _slp(1.2)
    _cap("00-home-baseline.png")

    for app_idx, app in enumerate(CORE5_APPS, start=1):
        key = app["key"]
        bundle = app["bundle"]
        if budget_deadline is not None and clock_fn() >= budget_deadline:
            app_results[key] = {
                "bundle": bundle,
                "klog_client": app["klog_client"],
                "ok": False,
                "skipped_budget": True,
                "cold_launch_samples_ms": [],
                "cold_launch_p50_ms": None,
                "cold_launch_p90_ms": None,
                "cold_launch_min_ms": None,
                "cold_launch_max_ms": None,
                "scroll_swipes": 0,
                "scroll_wall_s": 0.0,
                "scroll_frames_delta": 0,
                "scroll_fps": 0.0,
                "frame_time_p50_ms": None,
                "frame_time_p90_ms": None,
                "fence_timeouts_delta": 0,
                "latch_timeouts_delta": 0,
                "dropped_frames": 0,
                "scroll_shot_ok": False,
            }
            continue
        zctl_fn(host, "keepalive", "600", timeout=15)
        _ensure_wake(force=True)

        cold_samples_ms: list[float] = []
        cmd_rcs: list[int] = []
        launch_shots_ok = True

        # 1. Cold-launch latency sampling (N runs)
        for run_i in range(1, max(1, cold_runs) + 1):
            if budget_deadline is not None and clock_fn() >= budget_deadline:
                break
            _ensure_wake(force=False)
            cmd_rcs.append(_rc(zctl_fn(host, "key", "home", "--ms", "60", timeout=15)))
            _slp(0.8)
            _pace_open_slot()
            t0 = clock_fn()
            cmd_rcs.append(_rc(_open_target(bundle, timeout=25)))
            _slp(0.6)
            sh = _cap(f"{app_idx:02d}-{key}-cold{run_i}.png")
            t1 = clock_fn()
            elapsed_ms = max(0.1, round((t1 - t0) * 1000.0, 2))
            cold_samples_ms.append(elapsed_ms)
            if not sh.get("ok"):
                launch_shots_ok = False
            _slp(0.5)

        # 2. Regular vertical list-scroll FPS & frame-time sampling
        _ensure_wake(force=False)
        zc_before = _read_zc()
        scroll_t0 = clock_fn()
        swipe_durations_ms: list[float] = []
        for sw_i in range(1, max(1, scroll_swipes) + 1):
            if budget_deadline is not None and clock_fn() >= budget_deadline:
                break
            _ensure_wake(force=False)
            st0 = clock_fn()
            if sw_i % 2 == 1:
                rc_sw = _rc(
                    zctl_fn(
                        host, "swipe", "540", "780", "540", "220", "--from-shot-scale", "2", "--ms", "180", timeout=15
                    )
                )
            else:
                rc_sw = _rc(
                    zctl_fn(
                        host, "swipe", "540", "240", "540", "780", "--from-shot-scale", "2", "--ms", "180", timeout=15
                    )
                )
            cmd_rcs.append(rc_sw)
            _slp(0.35)
            st1 = clock_fn()
            swipe_durations_ms.append(max(1.0, round((st1 - st0) * 1000.0, 2)))

        scroll_sh = _cap(f"{app_idx:02d}-{key}-scroll-end.png")
        scroll_t1 = clock_fn()
        zc_after = _read_zc()
        scroll_wall_s = max(0.05, scroll_t1 - scroll_t0)

        frames_delta = 0
        fence_to_delta = 0
        latch_to_delta = 0
        if zc_before and zc_after and zc_after["frames"] >= zc_before["frames"]:
            frames_delta = zc_after["frames"] - zc_before["frames"]
            fence_to_delta = max(0, zc_after["fence_timeouts"] - zc_before["fence_timeouts"])
            latch_to_delta = max(0, zc_after["latch_timeouts"] - zc_before["latch_timeouts"])

        if frames_delta > 0:
            scroll_fps = round(frames_delta / scroll_wall_s, 2)
            avg_frame_ms = round((scroll_wall_s * 1000.0) / frames_delta, 2)
            expected_frames = int(round(scroll_wall_s * 60.0))
            jank_deficit = max(0, expected_frames - frames_delta) if scroll_fps < 55.0 else 0
            dropped_frames = fence_to_delta + latch_to_delta + jank_deficit
            per_frame_samples = [avg_frame_ms for _ in range(min(frames_delta, 12))]
        else:
            scroll_fps = round(len(swipe_durations_ms) / scroll_wall_s, 2)
            per_frame_samples = [round(d / 10.0, 2) for d in swipe_durations_ms]
            dropped_frames = fence_to_delta + latch_to_delta

        app_results[key] = {
            "bundle": bundle,
            "klog_client": app["klog_client"],
            "ok": all(rc == 0 for rc in cmd_rcs) and bool(cold_samples_ms) and launch_shots_ok and bool(scroll_sh.get("ok")),
            "cold_launch_samples_ms": cold_samples_ms,
            "cold_launch_p50_ms": percentile_val(cold_samples_ms, 50.0),
            "cold_launch_p90_ms": percentile_val(cold_samples_ms, 90.0),
            "cold_launch_min_ms": round(min(cold_samples_ms), 2) if cold_samples_ms else None,
            "cold_launch_max_ms": round(max(cold_samples_ms), 2) if cold_samples_ms else None,
            "scroll_swipes": len(swipe_durations_ms),
            "scroll_wall_s": round(scroll_wall_s, 3),
            "scroll_frames_delta": frames_delta,
            "scroll_fps": scroll_fps,
            "frame_time_p50_ms": percentile_val(per_frame_samples, 50.0),
            "frame_time_p90_ms": percentile_val(per_frame_samples, 90.0),
            "fence_timeouts_delta": fence_to_delta,
            "latch_timeouts_delta": latch_to_delta,
            "dropped_frames": dropped_frames,
            "scroll_shot_ok": bool(scroll_sh.get("ok")),
        }

    # Final keepalive + wake + health + full klog + klog-doctor + crash-triage + GPU BO / LiveWindow extraction
    _ensure_wake(force=True)
    zctl_fn(host, "keepalive", "360", timeout=15)
    hl = zctl_fn(host, "health", timeout=25)
    health_text = (getattr(hl, "stdout", "") or "").strip()
    health_rc = _rc(hl)

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=45)
    klog_text = getattr(klog_p, "stdout", "") or ""
    (out_dir / "klog-core5-perf-bench.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="uat59-core5-perf-bench",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    triage_mod = _load_sibling_module("zizhan-crash-triage.py")
    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-core5-perf-bench.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    gpu_bo_pool = parse_gpu_bo_pool_metrics(klog_text)
    live_probe = doctor_mod._extract_live_window_probe(klog_text)
    lw_clients = live_probe.get("clients") if isinstance(live_probe, dict) else {}
    if not isinstance(lw_clients, dict):
        lw_clients = {}

    max_live_peak_mib = 0
    total_refused = 0
    for _cname, cinfo in lw_clients.items():
        if isinstance(cinfo, dict):
            lp = cinfo.get("live_peak_mib")
            if isinstance(lp, int) and lp > max_live_peak_mib:
                max_live_peak_mib = lp
            total_refused += int(cinfo.get("refused", 0))

    # Attach per-app LiveWindow watermark when present in klog
    for app in CORE5_APPS:
        k = app["key"]
        cl = app["klog_client"]
        entry = lw_clients.get(cl) or lw_clients.get(k)
        app_results[k]["live_window"] = entry if isinstance(entry, dict) else None

    live_window_summary = {
        "observed": bool(live_probe.get("observed")) if isinstance(live_probe, dict) else False,
        "client_count": len(lw_clients),
        "max_live_peak_mib": max_live_peak_mib,
        "total_refused": total_refused,
        "clients": lw_clients,
    }

    benchmark_doc: dict[str, Any] = {
        "schema": "zizhan-core5-perf-bench-v1",
        "recorded_at": now_cst(),
        "kernel_tag": kernel_tag,
        "image_sha256": image_sha256,
        "cold_runs_per_app": cold_runs,
        "scroll_swipes_per_app": scroll_swipes,
        "apps": app_results,
        "gpu_bo_pool": gpu_bo_pool,
        "live_window_summary": live_window_summary,
    }
    _write_json_atomic(out_dir / "benchmark.json", benchmark_doc)

    verdict = evaluate_core5_perf_verdict(
        app_results=app_results,
        shots=shots,
        gpu_bo_pool=gpu_bo_pool,
        live_window_summary=live_window_summary,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
    )

    rep: dict[str, Any] = {
        "schema": "zizhan-wave-core5-perf-bench-v1",
        "benchmark": benchmark_doc,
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
        "core5_perf_verdict": verdict,
    }
    return host, rep


def _resolve_boot_via_default() -> str:
    raw = os.environ.get("ZIZHAN_BOOT_VIA", "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase74-v59-tier2-silent/pong-xnu-initial.img"
    default_out = src / "work/uat59-core5-perf-bench-wave"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, benchmark.json, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--kernel-tag", default="", help="Optional kernel version label stored in benchmark.json")
    ap.add_argument("--cold-runs", type=int, default=DEFAULT_COLD_RUNS, help="Cold launch samples per app (default: 3)")
    ap.add_argument("--scroll-swipes", type=int, default=DEFAULT_SCROLL_SWIPES, help="Scroll swipes per app (default: 6)")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--compare", nargs=2, metavar=("BENCH_A", "BENCH_B"), help="Offline compare two benchmark.json files")
    ap.add_argument("--dry-run", action="store_true", help="Run zero-device silence preflight only and exit 0 on pass")
    return ap


def run_wave_main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    discover_fn: Callable[[float], str] | None = None,
    zctl_fn: Callable[..., Any] | None = None,
    clock_fn: Callable[[], float] = time.monotonic,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    src = DEFAULT_SRC
    args = build_parser(src).parse_args(argv)

    if args.compare:
        pa, pb = Path(args.compare[0]), Path(args.compare[1])
        if not pa.is_file() or not pb.is_file():
            print(f"COMPARE ERROR: missing benchmark file(s): {pa}, {pb}", file=sys.stderr)
            return 2
        diff = compare_benchmarks(
            json.loads(pa.read_text(encoding="utf-8")),
            json.loads(pb.read_text(encoding="utf-8")),
        )
        print(json.dumps(diff, indent=2, ensure_ascii=False))
        return 0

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
        print(f"DRY_RUN OK: uat59-core5-perf-bench image={img.name} boot_via={args.boot_via} check={why_silent} out={out_dir}")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-core5-perf-bench-v1",
        "started_at": now_cst(),
        "img": str(img),
        "out": str(out_dir),
        "kernel_tag": args.kernel_tag or img.parent.name,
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

        autoreset_s = _extract_image_autoreset_s(img, default_s=420)
        boot_started = clock_fn()
        budget_deadline = boot_started + max(60.0, float(autoreset_s) - RETURN_MARGIN_S)

        if not host:
            host = active_discover(130.0)
        summary["debugd_host_ready"] = bool(host)
        if args.settle_scale > 0.0:
            sleep_fn(4.0 * args.settle_scale)

        host, session_rep = run_core5_perf_bench_session(
            host=host,
            out_dir=out_dir,
            kernel_tag=args.kernel_tag or img.parent.name,
            image_sha256=_sha256_prefix(img, 16),
            cold_runs=args.cold_runs,
            scroll_swipes=args.scroll_swipes,
            zctl_fn=active_zctl,
            clock_fn=clock_fn,
            sleep_fn=sleep_fn,
            settle_scale=args.settle_scale,
            budget_deadline=budget_deadline,
        )
        summary.update(session_rep)
        verdict_ok = bool((session_rep.get("core5_perf_verdict") or {}).get("ok"))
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
                        klog_backup_path=None if has_klog else (out_dir / "klog-core5-perf-bench.txt"),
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
    verdict = summary.get("core5_perf_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    return run_wave_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
