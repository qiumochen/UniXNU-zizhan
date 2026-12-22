#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-40 + UAT-42 100%-silent 30-Round Audio Session Preemption & Safari 12-Tab Stress runner.

Executes two sequential stress phases in one bounded unattended silent boot
(`pong_autoreset=<60..3600>`, `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`, `zizhan_debugd=1`,
no `zizhan_audio_attended=1`):
  - Phase A (UAT-40): 30 rounds of cross-app audio session preemption across Safari, Bilibili,
    Kumone, SenPlayer, and Photos with periodic short deep-sleep wake cycles. Validates via
    `zizhan-audio-timeline.py` that `diagnosis.startio_healthy == True`, `fsiz=1024` has zero
    drift/jumps across HAL `hdev`/`cfsz` records, and `0x -66681` (`err_66681_count == 0`).
  - Phase B (UAT-42): Opens 12 concurrent tabs in `MobileSafari` with forward/back navigation
    and vertical scroll stress. Validates zero `MobileSafari` / `WebKit.GP` crashes,
    `OutOfMemory == 0`, `zizhan-klog-doctor.py` (`0/13` redlines), `zizhan-crash-triage.py`
    (`blocking == 0`), and `zctl health` (`rc == 0`, `blocking == 0`).

Enforces `scripts/zizhan_boot_guards.py` silence preflight, LAN `:8090` cooldown & thermal checks,
single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline, explicit timeouts, atomic `summary.json`,
and automatic return to stock Android.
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
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
MIN_REDLINE_CATEGORIES = 13
DEFAULT_AUDIO_ROUNDS = 30
DEFAULT_SAFARI_TABS = 12
EXPECTED_HAL_FSIZ = 1024

AUDIO_PREEMPT_APPS: tuple[dict[str, str], ...] = (
    {"key": "safari", "bundle": "bundle:com.apple.mobilesafari"},
    {"key": "bilibili", "bundle": "bundle:tv.danmaku.bilianime"},
    {"key": "kumone", "bundle": "bundle:sb.moe.kumone"},
    {"key": "senplayer", "bundle": "bundle:com.wuziqi.SenPlayer"},
    {"key": "photos", "bundle": "bundle:com.apple.mobileslideshow"},
)

SAFARI_TAB_URLS: tuple[str, ...] = tuple(
    f"https://example.com/?zizhan_uat42_tab={i}" for i in range(1, 13)
)

# Safari navigation button fallbacks in `--scale 2` (1080x958) inner display coordinates
SAFARI_BACK_BTN_XY = (56, 46)
SAFARI_FWD_BTN_XY = (112, 46)

RE_HAL_HDEV_FSIZ = re.compile(r"ZizhanAudio HAL:\s+hdev\b[^\r\n]*?\bfsiz=(\d+)")
RE_HAL_HDEV_LINE = re.compile(r"ZizhanAudio HAL:\s+hdev\b([^\r\n]*)")
RE_HAL_UID = re.compile(r"\buid=(.+?)\s+livn=")
RE_HAL_FSIZ_VAL = re.compile(r"\bfsiz=(\d+)")
RE_HAL_CFSZ_REPLY = re.compile(r"ZizhanAudio HAL:\s+cfsz query\s+req=(\d+)\s+reply=(\d+)\s+pid=(-?\d+)")
RE_AUDIO_ERR_66681 = re.compile(r"(?:rc=-66681\b|0xfffefb87\b|-66681\b)")
RE_METAL_OOM = re.compile(
    r"Metal2Vulkan Out of memory|OutOfMemory\(Device\)|VectorKit received null buffer from Metal",
    re.IGNORECASE,
)
RE_LEGACY_FATAL_OOM = re.compile(r"Metal2Vulkan Out of memory", re.IGNORECASE)
RE_NON_SAFARI_PROC_PREFIX = re.compile(
    r"\b(?:SBRendererService|Photos|Maps|SpringBoard|backboardd|Widget\w*|Poster\w*)\[",
    re.IGNORECASE,
)
RE_GPU_BO_POOL = re.compile(
    r"PONG GPU BO:[^\n]*?pool\s+(\d+)\s*MiB,\s*in use\s+(\d+),?\s+peak\s+(\d+),\s*(?:pooled\s+\+\d+\s+)?fell back\s*\+(\d+)"
)
RE_ADRENO_SAFARI_REFUSED = re.compile(
    r"PONG ADRENO:\s+client\s+(?:MobileSafari|com\.apple\.WebKit\S*)\b[^\r\n]*?\brefused\s+([1-9]\d*)"
)
RE_SAFARI_WEBKIT_CRASH_PROC = re.compile(
    r"(?:MobileSafari|WebKit\.GP|com\.apple\.WebKit(?:\.GPU|\.WebContent)?|WebKit\[)",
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
    mod_name = "zizhan_audio30_safari12_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_audio30_safari12_boot_guards")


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


def analyze_audio_fsiz_and_safari_klog(klog_text: str) -> dict[str, Any]:
    """Check active HAL `fsiz=1024` zero-jump invariant, `-66681` errors, and Safari/WebKit OOM.

    - Ignores `fsiz=0` static placeholder rows on `Null_Device` or unactivated subordinate
      `Codec` entries in `hdev` device-table dumps, while strictly checking all active streams
      (`VirtualAudioDevice_Default`, `VAD [vdef] AggDev`, `ZizhanSpeaker`, any non-zero `Codec`
      `fsiz`, and every `cfsz query reply=...`).
    - Scopes the UAT-42 `OutOfMemory` failure gate to `MobileSafari` / `WebKit` OOM hits and
      global `PONG GPU BO` pool fallback (`fell_back > 0`), while preserving non-Safari client
      refusals (such as `SBRendererService` slot-2 import refusals) in
      `non_safari_gpu_refused_count` for full transparency.
    """
    text = klog_text or ""
    fsiz_values: list[int] = []
    ignored_placeholder_hdev = 0
    for m in RE_HAL_HDEV_LINE.finditer(text):
        body = m.group(1)
        m_fs = RE_HAL_FSIZ_VAL.search(body)
        if not m_fs:
            continue
        fsiz = int(m_fs.group(1))
        m_uid = RE_HAL_UID.search(body)
        uid = m_uid.group(1).strip() if m_uid else ""
        # CoreAudio static table entries `Null_Device` and unactivated subordinate `Codec` report
        # `fsiz=0` placeholders while the active virtual/aggregate devices carry `fsiz=1024`.
        if uid == "Null_Device" or (fsiz == 0 and uid == "Codec"):
            ignored_placeholder_hdev += 1
            continue
        fsiz_values.append(fsiz)

    cfsz_replies: list[int] = [int(m.group(2)) for m in RE_HAL_CFSZ_REPLY.finditer(text)]
    all_sizes = fsiz_values + cfsz_replies
    non_1024 = sorted({v for v in all_sizes if v != EXPECTED_HAL_FSIZ})
    fsiz_1024_ok = bool(all_sizes) and len(non_1024) == 0

    err_66681_raw = len(RE_AUDIO_ERR_66681.findall(text))

    bo_samples = 0
    bo_pool_mib = 0
    bo_peak_mib = 0
    bo_fell_back_max = 0
    safari_oom_lines: list[str] = []
    non_safari_gpu_refused_lines: list[str] = []

    for ln in text.splitlines():
        m_bo = RE_GPU_BO_POOL.search(ln)
        if m_bo:
            bo_samples += 1
            bo_pool_mib = max(bo_pool_mib, int(m_bo.group(1)))
            bo_peak_mib = max(bo_peak_mib, int(m_bo.group(3)))
            bo_fell_back_max = max(bo_fell_back_max, int(m_bo.group(4)))

        if RE_ADRENO_SAFARI_REFUSED.search(ln):
            safari_oom_lines.append(ln.strip())
            continue

        if RE_METAL_OOM.search(ln):
            if RE_SAFARI_WEBKIT_CRASH_PROC.search(ln) or (
                RE_LEGACY_FATAL_OOM.search(ln) and not RE_NON_SAFARI_PROC_PREFIX.search(ln)
            ):
                safari_oom_lines.append(ln.strip())
            else:
                non_safari_gpu_refused_lines.append(ln.strip())

    return {
        "hdev_fsiz_samples": len(fsiz_values),
        "ignored_placeholder_hdev_fsiz_samples": ignored_placeholder_hdev,
        "cfsz_reply_samples": len(cfsz_replies),
        "distinct_fsiz": sorted(set(all_sizes)),
        "non_1024_fsiz": non_1024,
        "fsiz_1024_zero_jump_ok": fsiz_1024_ok,
        "raw_err_66681_hits": err_66681_raw,
        "out_of_memory_count": len(safari_oom_lines),
        "safari_webkit_oom_count": len(safari_oom_lines),
        "safari_webkit_oom_samples": safari_oom_lines[:5],
        "non_safari_gpu_refused_count": len(non_safari_gpu_refused_lines),
        "non_safari_gpu_refused_samples": non_safari_gpu_refused_lines[:5],
        "total_metal_oom_lines": len(safari_oom_lines) + len(non_safari_gpu_refused_lines),
        "bo_samples": bo_samples,
        "bo_pool_mib": bo_pool_mib,
        "bo_peak_mib": bo_peak_mib,
        "bo_fell_back_max": bo_fell_back_max,
    }


def evaluate_audio30_safari12_verdict(
    *,
    audio_rounds: list[dict[str, Any]],
    expected_audio_rounds: int,
    safari_tabs: list[dict[str, Any]],
    expected_safari_tabs: int,
    shots: list[dict[str, Any]],
    audio_timeline: dict[str, Any],
    klog_checks: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    triage_report: dict[str, Any],
) -> dict[str, Any]:
    """Compute strict UAT-40 + UAT-42 verdict."""
    failure_reasons: list[str] = []

    audio_ok_cnt = sum(1 for r in audio_rounds if r.get("ok") is True)
    audio_rounds_ok = len(audio_rounds) == expected_audio_rounds and audio_ok_cnt == expected_audio_rounds
    if not audio_rounds_ok:
        failure_reasons.append(f"audio_preempt_rounds_failed:{audio_ok_cnt}/{expected_audio_rounds}")

    tabs_ok_cnt = sum(1 for t in safari_tabs if t.get("ok") is True)
    safari_tabs_ok = len(safari_tabs) == expected_safari_tabs and tabs_ok_cnt == expected_safari_tabs
    if not safari_tabs_ok:
        failure_reasons.append(f"safari_tabs_failed:{tabs_ok_cnt}/{expected_safari_tabs}")

    diag = audio_timeline.get("diagnosis") or {}
    startio_healthy = bool(diag.get("startio_healthy") is True or diag.get("verdict") == "startio_healthy")
    if not startio_healthy:
        failure_reasons.append(f"audio_timeline_not_startio_healthy:{diag.get('verdict')}")

    sp = audio_timeline.get("start_probes") or {}
    err_66681_cnt = max(int(sp.get("err_66681_count", 0)), int(klog_checks.get("raw_err_66681_hits", 0)))
    if err_66681_cnt != 0:
        failure_reasons.append(f"audio_err_66681_nonzero:{err_66681_cnt}")

    fsiz_ok = bool(klog_checks.get("fsiz_1024_zero_jump_ok"))
    if not fsiz_ok:
        failure_reasons.append(f"hal_fsiz_1024_drift:{klog_checks.get('distinct_fsiz')}")

    oom_cnt = int(klog_checks.get("safari_webkit_oom_count", klog_checks.get("out_of_memory_count", 0)))
    bo_fell_back_max = int(klog_checks.get("bo_fell_back_max", 0))
    non_safari_gpu_refused = int(klog_checks.get("non_safari_gpu_refused_count", 0))
    if oom_cnt != 0:
        failure_reasons.append(f"out_of_memory_nonzero:{oom_cnt}")
    if bo_fell_back_max != 0:
        failure_reasons.append(f"gpu_bo_pool_fell_back:{bo_fell_back_max}")

    # Inspect crash-triage records specifically for MobileSafari / WebKit.GP crashes
    safari_webkit_crashes: list[str] = []
    for rec in triage_report.get("crashes") or []:
        if not isinstance(rec, dict):
            continue
        proc = str(rec.get("process") or rec.get("proc") or "")
        if RE_SAFARI_WEBKIT_CRASH_PROC.search(proc):
            safari_webkit_crashes.append(proc)
    if safari_webkit_crashes:
        failure_reasons.append(f"safari_or_webkit_crashes:{','.join(safari_webkit_crashes[:6])}")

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
        "audio_30_rounds_ok": audio_rounds_ok,
        "safari_12_tabs_ok": safari_tabs_ok,
        "audio_startio_healthy_ok": startio_healthy,
        "audio_zero_err_66681_ok": err_66681_cnt == 0,
        "hal_fsiz_1024_zero_jump_ok": fsiz_ok,
        "zero_safari_webkit_crashes_ok": len(safari_webkit_crashes) == 0,
        "zero_out_of_memory_ok": oom_cnt == 0 and bo_fell_back_max == 0,
        "shots_valid_nonblack_ok": shots_total > 0 and shots_ok == shots_total,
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
        "audio_rounds_passed": audio_ok_cnt,
        "audio_rounds_total": expected_audio_rounds,
        "safari_tabs_passed": tabs_ok_cnt,
        "safari_tabs_total": expected_safari_tabs,
        "audio_verdict": diag.get("verdict"),
        "err_66681_count": err_66681_cnt,
        "distinct_fsiz": klog_checks.get("distinct_fsiz", []),
        "out_of_memory_count": oom_cnt,
        "non_safari_gpu_refused_count": non_safari_gpu_refused,
        "bo_fell_back_max": bo_fell_back_max,
        "safari_webkit_crashes": safari_webkit_crashes,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "black_shots": black_shots,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
        "redline_categories": redline_categories,
        "triage_crash_count": triage_total,
        "triage_blocking_count": triage_blocking,
        "health_rc": health_rc,
        "health_blocking_crashes": health_blocking,
    }


def run_audio30_safari12_session(
    *,
    host: str,
    out_dir: Path,
    audio_rounds: int = DEFAULT_AUDIO_ROUNDS,
    safari_tabs: int = DEFAULT_SAFARI_TABS,
    zctl_fn: Callable[..., Any],
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
    settle_scale: float = 1.0,
) -> tuple[str, dict[str, Any]]:
    """Run UAT-40 30-round audio preemption + UAT-42 Safari 12-tab stress against `:8089`."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shots: list[dict[str, Any]] = []
    audio_records: list[dict[str, Any]] = []
    safari_records: list[dict[str, Any]] = []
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

    # Unlock & extend watchdog lease; keep display awake against iPadOS 2-min auto-lock
    zctl_fn(host, "keepalive", "600", timeout=15)
    _open_target("wake", timeout=15)
    _open_target("unlock", timeout=15)
    _slp(1.2)
    zctl_fn(host, "swipe", "1080", "1800", "1080", "440", "--ms", "200", timeout=15)
    _slp(1.0)
    _cap("00-home-start.png")

    # Phase A (UAT-40): 30-round multi-app silent audio preemption + periodic short deep sleep wake
    for r_idx in range(1, audio_rounds + 1):
        if r_idx % 10 == 1:
            zctl_fn(host, "keepalive", "600", timeout=15)
        if r_idx == 1 or (r_idx % 4 == 0 and r_idx % 6 != 0):
            _open_target("wake", timeout=15)
        app = AUDIO_PREEMPT_APPS[(r_idx - 1) % len(AUDIO_PREEMPT_APPS)]
        rcs: list[int] = []
        rcs.append(_rc(_open_target(app["bundle"], timeout=25)))
        _slp(1.0)
        # Tap media area to nudge playback/AVAudioSession activation (silent dry=1)
        rcs.append(_rc(zctl_fn(host, "tap", "540", "460", "--from-shot-scale", "2", "--ms", "55", timeout=15)))
        _slp(0.6)

        did_sleep_wake = False
        if r_idx % 6 == 0:
            did_sleep_wake = True
            rcs.append(_rc(zctl_fn(host, "key", "power", "--ms", "70", "--repeat-after-ms", "2500", timeout=20)))
            _slp(3.2)
            rcs.append(_rc(_open_target("wake", timeout=15)))
            _slp(0.6)
            rcs.append(_rc(_open_target("unlock", timeout=15)))
            _slp(0.8)

        shot_ok: bool | None = None
        if r_idx in (1, audio_rounds) or did_sleep_wake:
            sh = _cap(f"a{r_idx:02d}-{app['key']}{'-wake' if did_sleep_wake else ''}.png")
            shot_ok = bool(sh.get("ok"))

        audio_records.append(
            {
                "round": r_idx,
                "app": app["key"],
                "bundle": app["bundle"],
                "did_sleep_wake": did_sleep_wake,
                "shot_ok": shot_ok,
                "ok": all(rc == 0 for rc in rcs) and (shot_ok is not False),
            }
        )

    # Phase B (UAT-42): MobileSafari 12 concurrent tabs open + scroll + back/forward navigation
    zctl_fn(host, "keepalive", "600", timeout=15)
    _open_target("wake", timeout=15)
    _open_target("bundle:com.apple.mobilesafari", timeout=25)
    _slp(1.5)

    for t_idx in range(1, safari_tabs + 1):
        if t_idx > 1 and t_idx % 4 == 0:
            _open_target("wake", timeout=15)
        url = SAFARI_TAB_URLS[(t_idx - 1) % len(SAFARI_TAB_URLS)] if t_idx <= len(SAFARI_TAB_URLS) else f"https://example.com/?zizhan_uat42_tab={t_idx}"
        t_rcs: list[int] = []
        t_rcs.append(_rc(_open_target(url, timeout=25)))
        _slp(0.9)
        # Scroll down & up in tab
        t_rcs.append(
            _rc(zctl_fn(host, "swipe", "540", "760", "540", "240", "--from-shot-scale", "2", "--ms", "170", timeout=15))
        )
        _slp(0.4)
        t_rcs.append(
            _rc(zctl_fn(host, "swipe", "540", "260", "540", "760", "--from-shot-scale", "2", "--ms", "170", timeout=15))
        )
        _slp(0.4)
        # Exercise back / forward navigation on every even tab
        nav_tested = False
        if t_idx % 2 == 0:
            nav_tested = True
            t_rcs.append(
                _rc(
                    zctl_fn(
                        host,
                        "tap",
                        str(SAFARI_BACK_BTN_XY[0]),
                        str(SAFARI_BACK_BTN_XY[1]),
                        "--from-shot-scale",
                        "2",
                        "--ms",
                        "55",
                        timeout=15,
                    )
                )
            )
            _slp(0.4)
            t_rcs.append(
                _rc(
                    zctl_fn(
                        host,
                        "tap",
                        str(SAFARI_FWD_BTN_XY[0]),
                        str(SAFARI_FWD_BTN_XY[1]),
                        "--from-shot-scale",
                        "2",
                        "--ms",
                        "55",
                        timeout=15,
                    )
                )
            )
            _slp(0.4)

        shot_ok = None
        if t_idx in (1, safari_tabs) or t_idx % 4 == 0:
            sh = _cap(f"s{t_idx:02d}-safari-tab.png")
            shot_ok = bool(sh.get("ok"))

        safari_records.append(
            {
                "tab": t_idx,
                "url": url,
                "nav_tested": nav_tested,
                "shot_ok": shot_ok,
                "ok": all(rc == 0 for rc in t_rcs) and (shot_ok is not False),
            }
        )

    # Final health + klog + audio-timeline + klog-doctor + crash-triage
    hl = zctl_fn(host, "health", timeout=25)
    health_text = (getattr(hl, "stdout", "") or "").strip()
    health_rc = _rc(hl)

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=45)
    klog_text = getattr(klog_p, "stdout", "") or ""
    (out_dir / "klog-audio30-safari12.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    tl_mod = _load_sibling_module("zizhan-audio-timeline.py")
    audio_tl = tl_mod.analyze_klog_lines(
        klog_text.splitlines(),
        input_name="klog-audio30-safari12.txt",
        source_files=["klog-audio30-safari12.txt"],
    )
    _write_json_atomic(out_dir / "audio-timeline.json", audio_tl)

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="uat40-42-audio30-safari12",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    triage_mod = _load_sibling_module("zizhan-crash-triage.py")
    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-audio30-safari12.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    klog_checks = analyze_audio_fsiz_and_safari_klog(klog_text)
    verdict = evaluate_audio30_safari12_verdict(
        audio_rounds=audio_records,
        expected_audio_rounds=audio_rounds,
        safari_tabs=safari_records,
        expected_safari_tabs=safari_tabs,
        shots=shots,
        audio_timeline=audio_tl,
        klog_checks=klog_checks,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
    )

    rep: dict[str, Any] = {
        "schema": "zizhan-wave-audio30-safari12-v1",
        "audio_rounds": audio_records,
        "safari_tabs": safari_records,
        "shots": shots,
        "klog_checks": klog_checks,
        "audio_timeline_diagnosis": audio_tl.get("diagnosis"),
        "audio_start_probes": {
            "total_count": (audio_tl.get("start_probes") or {}).get("total_count", 0),
            "err_66681_count": (audio_tl.get("start_probes") or {}).get("err_66681_count", 0),
        },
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
        "audio30_safari12_verdict": verdict,
    }
    return host, rep


def _resolve_boot_via_default() -> str:
    raw = os.environ.get("ZIZHAN_BOOT_VIA", "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase74-v59-tier2-silent/pong-xnu-initial.img"
    default_out = src / "work/uat40-42-audio30-safari12-wave"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--audio-rounds", type=int, default=DEFAULT_AUDIO_ROUNDS, help="Cross-app audio preemption rounds (default: 30)")
    ap.add_argument("--safari-tabs", type=int, default=DEFAULT_SAFARI_TABS, help="Concurrent Safari tabs (default: 12)")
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
        print(
            f"DRY_RUN OK: uat40-42-audio30-safari12 image={img.name} audio_rounds={args.audio_rounds} "
            f"safari_tabs={args.safari_tabs} boot_via={args.boot_via} check={why_silent} out={out_dir}"
        )
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-audio30-safari12-v1",
        "started_at": now_cst(),
        "img": str(img),
        "out": str(out_dir),
        "audio_rounds_requested": args.audio_rounds,
        "safari_tabs_requested": args.safari_tabs,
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

        if not host:
            host = active_discover(130.0)
        summary["debugd_host_ready"] = bool(host)
        if args.settle_scale > 0.0:
            sleep_fn(4.0 * args.settle_scale)

        host, session_rep = run_audio30_safari12_session(
            host=host,
            out_dir=out_dir,
            audio_rounds=args.audio_rounds,
            safari_tabs=args.safari_tabs,
            zctl_fn=active_zctl,
            sleep_fn=sleep_fn,
            settle_scale=args.settle_scale,
        )
        summary.update(session_rep)
        verdict_ok = bool((session_rep.get("audio30_safari12_verdict") or {}).get("ok"))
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
                        klog_backup_path=None if has_klog else (out_dir / "klog-audio30-safari12.txt"),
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
    verdict = summary.get("audio30_safari12_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    return run_wave_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
