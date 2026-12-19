#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 70 DU-812 O-2 dispext0 comprehensive durability soak wave (100% silent).

Exercises the five key daily-use / pre-attended checks in a single unattended boot
(`pong_autoreset=420`, `zizhan_pulse_dry=1 zizhan_haptics_dry=1`, `zizhan_outer_native=2`):
  1. 5x continuous fold/unfold cycles (dispext0 re-presents on each fold, disp0 zc_tag
     advances monotonically on each unfold, 0 backboardd kills, 0 SpringBoard restarts).
  2. Folded touch interaction inside the active `{0, 781, 1080, 958}` viewport plus a
     letterbox-outside negative control (verifies coordinate mapping, UI response,
     0 ghost touches, 0 lockscreen bounces, and kernel `ZIZHAN_OUTER_TOUCH_LIVE posted>0`).
  3. Folded App launch & home return round-trip (Notes + Settings + return to Home,
     with valid non-black outer PNG screenshots verified distinct from Home).
  4. 2x folded deep-sleep + power-key wake cycles (device-local `--repeat-after-ms`,
     verifies outer display resumes presenting, 0 legacy_clock_flashes, 0 stray_sleep_bounces,
     0 Wi-Fi drops).
  5. `zctl health`, `zizhan-klog-doctor.py` 0/12 redline check, and hardened
     `return_to_android_from_ios()` clean return to stock Android.

Zero blind retries on NO_FASTBOOT; enforces 41-minute cooldown (`uptime_s >= 2460`) and
thermal ceiling (`batt_temp <= 36.0 C`) via read-only LAN `:8090` before touching USB/ADB.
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

# Active centered-clone outer viewport on 1080x2520 outer panel: {0, 781, 1080, 958}
OUTER_W = 1080
OUTER_H = 2520
VIEWPORT_RECT = (0, 781, 1080, 958)
VIEWPORT_NORM = (
    VIEWPORT_RECT[0] / OUTER_W,
    VIEWPORT_RECT[1] / OUTER_H,
    (VIEWPORT_RECT[0] + VIEWPORT_RECT[2]) / OUTER_W,
    (VIEWPORT_RECT[1] + VIEWPORT_RECT[3]) / OUTER_H,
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
    mod_name = "zizhan_o2_soak_" + script_name.replace("-", "_").replace(".py", "")
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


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
    """Verify PNG validity, geometry, SHA-256, and non-black pixel ratio in optional ROI."""
    if not path.is_file():
        return {"path": str(path), "ok": False, "bytes": 0, "error": "missing"}
    raw = path.read_bytes()
    size = len(raw)
    sha = hashlib.sha256(raw).hexdigest()
    if size < 64 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"path": str(path), "ok": False, "bytes": size, "sha256": sha, "error": "invalid_png_header"}
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception as exc:
        return {"path": str(path), "ok": False, "bytes": size, "sha256": sha, "error": f"decode_error:{exc}"}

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
    is_nonblack = ratio >= 0.015 and mean_luma >= 4.0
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
    diff_thresh: int = 12,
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
    abs_sum = 0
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


def _parse_kv_int(txt: str, key: str, default: int = 0) -> int:
    m = re.search(rf"{re.escape(key)}[=:]\s*(-?\d+)", txt or "")
    return int(m.group(1)) if m else default


def parse_status_text(txt: str) -> dict[str, Any]:
    """Parse `zctl status` human output or JSON string into normalized integer fields."""
    raw = (txt or "").strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return {
                    "lid_closed": int(obj.get("lid_closed", -1)),
                    "outer_active_view": int(obj.get("outer_active_view", -1)),
                    "inner_display_pwr": int(obj.get("inner_display_pwr", -1)),
                    "zc_tag": int(obj.get("zc_flipped_tag", obj.get("zc_tag", 0))),
                    "sb_execs": int(obj.get("hot_ui_sb_execs", obj.get("sb_execs", 0))),
                    "uptime_s": int(obj.get("uptime_ms", 0)) // 1000,
                }
        except ValueError:
            pass
    lid_m = re.search(r"\blid=(open|closed)\b", raw)
    lid_closed = 1 if (lid_m and lid_m.group(1) == "closed") else (0 if lid_m else _parse_kv_int(raw, "lid_closed", -1))
    outer_m = re.search(r"\bouter=(off|clock|desktop-2:1|desktop-1:1|\d+)\b", raw)
    outer_map = {"off": 0, "clock": 1, "desktop-2:1": 2, "desktop-1:1": 3}
    if outer_m:
        ov_s = outer_m.group(1)
        outer_view = outer_map[ov_s] if ov_s in outer_map else int(ov_s)
    else:
        outer_view = _parse_kv_int(raw, "outer_active_view", -1)
    inner_pwr = _parse_kv_int(raw, "inner_display_pwr", -1)
    if inner_pwr < 0:
        inner_pwr = _parse_kv_int(raw, "inner_pwr", -1)
    zc_tag = _parse_kv_int(raw, "zc_flipped_tag", -1)
    if zc_tag < 0:
        zc_tag = _parse_kv_int(raw, "zc_tag", 0)
    sb_execs = _parse_kv_int(raw, "hot_ui_sb_execs", -1)
    if sb_execs < 0:
        sb_execs = _parse_kv_int(raw, "sb_execs", 0)
    up_m = re.search(r"Uptime:\s*(\d+)s", raw)
    uptime_s = int(up_m.group(1)) if up_m else 0
    return {
        "lid_closed": lid_closed,
        "outer_active_view": outer_view,
        "inner_display_pwr": inner_pwr,
        "zc_tag": zc_tag,
        "sb_execs": sb_execs,
        "uptime_s": uptime_s,
    }


RE_AUDIO_HAL_BINDFS_FAIL = re.compile(
    r"Pong init:\s+Darwin24 board HAL view\s+"
    r"(?:result=(?:-[1-9]\d*|[1-9]\d*)\b|result=0\s+errno=[1-9]\d*\b)"
)
RE_AUDIO_HAL_BINDFS_LINE = re.compile(
    r"Pong init:\s+Darwin24 board HAL view\s+result=(-?\d+)\s+errno=(\d+)"
)


def run_audio_timeline_telemetry(
    *,
    out_dir: Path,
    klog_path: Path | None = None,
    load_module_fn: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Optional read-only zizhan-audio-timeline.py telemetry emitter (fault-isolated)."""
    loader = load_module_fn or _load_sibling_module
    try:
        tl_mod = loader("zizhan-audio-timeline.py")
        target: Path | None = None
        if klog_path is not None and klog_path.is_file() and klog_path.parent != out_dir:
            target = klog_path
        elif out_dir.is_dir():
            try:
                tl_mod.discover_klog_files(out_dir)
                target = out_dir
            except FileNotFoundError:
                target = klog_path if (klog_path is not None and klog_path.is_file()) else None
        elif klog_path is not None and klog_path.is_file():
            target = klog_path

        if target is None:
            raise FileNotFoundError(f"no klog input available for audio timeline in {out_dir.name}")

        report = tl_mod.analyze_path(target)
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(out_dir / "audio-timeline.json", report)

        hm = report.get("hal_mount") or {}
        ds = report.get("daemon_summary") or {}
        pp = report.get("play_problems") or {}
        dg = report.get("diagnosis") or {}
        return {
            "ok": True,
            "artifact": "audio-timeline.json",
            "verdict": dg.get("verdict"),
            "bindfs_ok": bool(hm.get("bindfs_ok")),
            "hal_loaded": bool(hm.get("audio_hal_loaded")),
            "routing_mode": hm.get("routing_mode"),
            "playback_startio_pass": int(ds.get("playback_pass_count") or 0),
            "playback_stereo_pass": int(ds.get("playback_stereo_pass_count") or 0),
            "max_playback_nonzero_pcm": int(ds.get("max_playback_nonzero") or 0),
            "decode_clock_stall_pairs": int(pp.get("decode_clock_stall_pairs") or 0),
            "severe_block_count": int(pp.get("severe_block_count") or 0),
            "reasons": list(dg.get("reasons") or []),
        }
    except Exception as exc:
        print(f"[audio-timeline-warn] {exc}", flush=True)
        return {
            "ok": False,
            "artifact": "audio-timeline.json",
            "warning": str(exc),
            "verdict": "error",
            "bindfs_ok": False,
            "hal_loaded": False,
            "routing_mode": None,
            "playback_startio_pass": 0,
            "playback_stereo_pass": 0,
            "max_playback_nonzero_pcm": 0,
            "decode_clock_stall_pairs": 0,
            "severe_block_count": 0,
            "reasons": [f"audio_timeline_error:{exc}"],
        }


def analyze_o2_soak_klog(klog: str) -> dict[str, Any]:
    """Extend DU-812 O-2 klog telemetry with multi-fold, touch, deep-sleep, and audio HAL bindfs metrics."""
    o2_mod = _load_sibling_module("run-wave-outer-o2.py")
    base = o2_mod.analyze_o2_klog(klog)
    hp_vals = base.get("hotplug_connected_values") or []
    dev_idxs = base.get("set_display_device_indices") or []

    o2_desktop_active = len(re.findall(r"ZIZHAN_OUTER_DESKTOP:\s+ACTIVE[^\r\n]*mode=O-2\b", klog))
    pwr_fold_close_pass = len(re.findall(r"ZIZHAN_OUTER_POWER:\s+PASS\s+target=on\s+reason=fold-close\b", klog))
    pwr_fold_open_pass = len(re.findall(r"ZIZHAN_OUTER_POWER:\s+PASS\s+target=off\s+reason=fold-open\b", klog))
    touch_down_matches = re.findall(
        r"ZIZHAN_OUTER_TOUCH_LIVE:\s+DOWN\s+events=(\d+)\s+posted=(\d+)[^\r\n]*?restored=(\d+)",
        klog,
    )
    touch_sessions = [
        {"events": int(e), "posted": int(p), "restored": int(r)}
        for e, p, r in touch_down_matches
    ]
    touch_events_total = sum(s["events"] for s in touch_sessions)
    touch_posted_total = sum(s["posted"] for s in touch_sessions)

    folded_sleep_off = len(
        re.findall(r"ZIZHAN_OUTER_FOLD:\s+cover->blank\s+reason=power-key-off[^\r\n]*\bslept=1\b", klog)
    )
    folded_wake_desktop = len(
        re.findall(
            r"ZIZHAN_OUTER_FOLD:\s+(?:toggle\s+clock->desktop[^\r\n]*\bwoke=1\b|sleep-wake->desktop\b)",
            klog,
        )
    )
    bindfs_fail_hits = len(RE_AUDIO_HAL_BINDFS_FAIL.findall(klog))
    bindfs_lines = list(RE_AUDIO_HAL_BINDFS_LINE.finditer(klog))
    bindfs_result = int(bindfs_lines[-1].group(1)) if bindfs_lines else None
    bindfs_errno = int(bindfs_lines[-1].group(2)) if bindfs_lines else None
    return {
        **base,
        "hotplug_connected_1_count": hp_vals.count(1),
        "hotplug_connected_0_count": hp_vals.count(0),
        "set_display_device_idx2_count": dev_idxs.count(2),
        "set_display_device_idx1_count": dev_idxs.count(1),
        "outer_desktop_o2_active_count": o2_desktop_active,
        "outer_power_fold_close_pass": pwr_fold_close_pass,
        "outer_power_fold_open_pass": pwr_fold_open_pass,
        "outer_touch_down_sessions": touch_sessions,
        "outer_touch_events_total": touch_events_total,
        "outer_touch_posted_total": touch_posted_total,
        "folded_sleep_off_count": folded_sleep_off,
        "folded_wake_desktop_count": folded_wake_desktop,
        "audio_hal_bindfs_failed": bindfs_fail_hits > 0,
        "audio_hal_bindfs_failed_count": bindfs_fail_hits,
        "audio_hal_bindfs_result": bindfs_result,
        "audio_hal_bindfs_errno": bindfs_errno,
    }


def evaluate_o2_soak_verdict(
    *,
    klog_stats: dict[str, Any],
    fold_cycles: list[dict[str, Any]],
    expected_fold_cycles: int,
    touch_report: dict[str, Any],
    apps_report: dict[str, Any],
    sleep_cycles: list[dict[str, Any]],
    expected_sleep_cycles: int,
    sb_execs_before: int,
    sb_execs_after: int,
    final_unfold_ok: bool,
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate all 5 Phase 70 O-2 soak acceptance pillars strictly."""
    fold_per_cycle_ok = (
        len(fold_cycles) == expected_fold_cycles
        and expected_fold_cycles > 0
        and all(bool(c.get("ok")) for c in fold_cycles)
    )
    fold_klog_ok = (
        bool(klog_stats.get("dispext0_registered"))
        and len(klog_stats.get("dispext0_clients") or []) > 0
        and int(klog_stats.get("dispext0_swap_max", 0)) >= 1
        and int(klog_stats.get("native_frame_max", 0)) >= 1
        and bool(klog_stats.get("centered_clone_dest_seen"))
        and int(klog_stats.get("hotplug_connected_1_count", 0)) >= expected_fold_cycles
        and int(klog_stats.get("hotplug_connected_0_count", 0)) >= expected_fold_cycles
        and int(klog_stats.get("set_display_device_idx2_count", 0)) >= expected_fold_cycles
        and int(klog_stats.get("set_display_device_idx1_count", 0)) >= expected_fold_cycles
        and int(klog_stats.get("digital_out_mode_acks", 0)) >= 1
    )
    fold_cycles_all_ok = fold_per_cycle_ok and fold_klog_ok

    touch_posted_ok = int(klog_stats.get("outer_touch_posted_total", 0)) > 0
    touch_interaction_ok = (
        bool(touch_report.get("commands_ok"))
        and bool(touch_report.get("letterbox_no_bounce_ok"))
        and bool(touch_report.get("post_touch_hold_ok"))
        and bool(touch_report.get("shots_ok"))
        and bool(touch_report.get("ui_changed_on_swipe"))
        and touch_posted_ok
        and int(klog_stats.get("stray_sleep_bounces", 0)) == 0
    )

    apps_ok = (
        bool(apps_report.get("notes_shot_ok"))
        and bool(apps_report.get("home_after_notes_ok"))
        and bool(apps_report.get("settings_shot_ok"))
        and bool(apps_report.get("home_after_settings_ok"))
        and bool(apps_report.get("notes_distinct_from_home"))
        and bool(apps_report.get("settings_distinct_from_home"))
    )

    sleep_per_cycle_ok = (
        len(sleep_cycles) == expected_sleep_cycles
        and expected_sleep_cycles > 0
        and all(bool(c.get("ok")) for c in sleep_cycles)
    )
    folded_sleep_wake_ok = (
        sleep_per_cycle_ok
        and int(klog_stats.get("folded_sleep_off_count", 0)) >= expected_sleep_cycles
        and int(klog_stats.get("folded_wake_desktop_count", 0)) >= expected_sleep_cycles
        and int(klog_stats.get("legacy_clock_flashes", 0)) == 0
        and int(klog_stats.get("stray_sleep_bounces", 0)) == 0
        and int(klog_stats.get("wifi_disconnect_count", 0)) == 0
    )

    health_fail = (health_rc != 0) or bool(re.search(r"verdict\s*[:=]\s*FAIL\b", health_text or "", re.IGNORECASE))
    doc_verdict = str((doctor_report or {}).get("overall_verdict") or (doctor_report or {}).get("verdict") or "UNKNOWN")
    doc_rl = (doctor_report or {}).get("redlines") or {}
    doc_redlines = int(doc_rl.get("total_redline_hits", -1))
    doc_cats = doc_rl.get("categories") or {}
    failed_redlines = [
        name
        for name, info in doc_cats.items()
        if isinstance(info, dict) and int(info.get("count") or 0) > 0
    ]
    doc_bindfs_cnt = int(((doc_cats.get("audio_hal_bindfs_failed") or {}).get("count") or 0))
    doc_bindfs_flag = bool(((doctor_report or {}).get("audio_hal") or {}).get("bindfs_failed"))
    klog_bindfs_cnt = int(klog_stats.get("audio_hal_bindfs_failed_count", 0))
    audio_hal_bindfs_failed_count = max(klog_bindfs_cnt, doc_bindfs_cnt, 1 if doc_bindfs_flag else 0)
    audio_hal_bindfs_failed = audio_hal_bindfs_failed_count > 0
    if audio_hal_bindfs_failed and "audio_hal_bindfs_failed" not in failed_redlines:
        failed_redlines.append("audio_hal_bindfs_failed")
    klog_doctor_ok = (doc_verdict == "PASS") and (doc_redlines == 0) and (not audio_hal_bindfs_failed)

    # Phase 98G compositor stall hard gate: only an explicit `detected is True` blocks PASS;
    # legacy doctor reports without the key (or malformed values) degrade safely to None/False.
    comp_stall = (doctor_report or {}).get("compositor_stall")
    gpu_window_slots = (doctor_report or {}).get("gpu_window_slots")
    comp_stall_detected = isinstance(comp_stall, dict) and comp_stall.get("detected") is True
    reasons: list[str] = []
    if comp_stall_detected:
        reasons.append(f"compositor_stall_detected:{comp_stall.get('max_streak_frames')}")

    zero_regression_ok = (
        int(klog_stats.get("o3_backboardd_kills", 0)) == 0
        and sb_execs_after == sb_execs_before
        and final_unfold_ok
        and (not health_fail)
        and (not audio_hal_bindfs_failed)
        and klog_doctor_ok
        and (not comp_stall_detected)
    )

    checks = {
        "fold_5x_cycles_ok": fold_cycles_all_ok,
        "folded_touch_viewport_ok": touch_interaction_ok,
        "folded_apps_roundtrip_ok": apps_ok,
        "folded_deep_sleep_wake_ok": folded_sleep_wake_ok,
        "zero_regression_and_klog_doctor_ok": zero_regression_ok,
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "reasons": reasons,
        "details": {
            "fold_per_cycle_ok": fold_per_cycle_ok,
            "fold_klog_ok": fold_klog_ok,
            "touch_posted_total": int(klog_stats.get("outer_touch_posted_total", 0)),
            "touch_events_total": int(klog_stats.get("outer_touch_events_total", 0)),
            "folded_sleep_off_count": int(klog_stats.get("folded_sleep_off_count", 0)),
            "folded_wake_desktop_count": int(klog_stats.get("folded_wake_desktop_count", 0)),
            "klog_doctor_verdict": doc_verdict,
            "klog_doctor_redline_hits": doc_redlines,
            "audio_hal_bindfs_failed": audio_hal_bindfs_failed,
            "audio_hal_bindfs_failed_count": audio_hal_bindfs_failed_count,
            "failed_redlines": failed_redlines,
            "compositor_stall": comp_stall,
            "compositor_stall_detected": comp_stall_detected,
            "gpu_window_slots": gpu_window_slots,
            "sb_execs_delta": sb_execs_after - sb_execs_before,
        },
    }


def _default_run_cmd(cmd: list[str], env: dict[str, str], timeout: float = 60.0):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, check=False)


def run_o2_soak_session(
    *,
    host: str,
    out_dir: Path,
    zctl_fn: Callable[..., Any],
    discover_fn: Callable[[float], str],
    sleep_fn: Callable[[float], None] = time.sleep,
    fold_cycles: int = 5,
    sleep_cycles: int = 2,
    sleep_ms: int = 6000,
    settle_fold_s: float = 2.2,
    settle_unfold_s: float = 2.6,
    touch_hold_s: float = 4.0,
    app_wait_s: float = 6.0,
) -> tuple[str, dict[str, Any]]:
    """Run the complete in-iOS O-2 durability soak sequence and return (latest_host, report)."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    rep: dict[str, Any] = {
        "fold_cycles_target": fold_cycles,
        "sleep_cycles_target": sleep_cycles,
        "sleep_ms": sleep_ms,
        "fold_cycles": [],
        "sleep_cycles": [],
        "shots": [],
    }

    def _cap(name: str, panel: str = "outer") -> dict[str, Any]:
        p = shots_dir / name
        res = zctl_fn(host, "shot", "--panel", panel, "--format", "png", "--scale", "2", "-o", str(p), timeout=25)
        roi = VIEWPORT_NORM if panel == "outer" else None
        info = analyze_png(p, roi_norm=roi)
        info["panel"] = panel
        info["cmd_rc"] = int(getattr(res, "returncode", 1))
        rep["shots"].append(info)
        return info

    def _status_parsed() -> tuple[str, dict[str, Any]]:
        st_p = zctl_fn(host, "status", timeout=15)
        raw = (getattr(st_p, "stdout", "") + getattr(st_p, "stderr", "")).strip()
        return raw, parse_status_text(raw)

    # 0. Initial unlock & baseline inner shot
    zctl_fn(host, "keepalive", "360", timeout=15)
    raw0, st0 = _status_parsed()
    rep["status_initial"] = raw0
    sb_before = int(st0["sb_execs"])
    zctl_fn(host, "open", "unlock", timeout=15)
    if settle_fold_s > 0:
        sleep_fn(min(settle_fold_s, 2.5))
    rep["shot_initial_inner"] = _cap("01-initial-inner.png", panel="inner")
    _, st_base = _status_parsed()
    prev_zc = int(st_base["zc_tag"])

    # 1. 5x continuous fold / unfold cycles
    for cyc in range(1, fold_cycles + 1):
        zctl_fn(host, "keepalive", "360", timeout=15)
        f_close = zctl_fn(host, "fold", "closed", timeout=15)
        if settle_fold_s > 0:
            sleep_fn(settle_fold_s)
        zctl_fn(host, "open", "unlock", timeout=15)
        if settle_fold_s > 0:
            sleep_fn(min(settle_fold_s, 2.0))
        _, st_fold = _status_parsed()
        sh_outer = _cap(f"02-fold-cyc{cyc}-outer.png", panel="outer")

        f_open = zctl_fn(host, "fold", "open", timeout=15)
        if settle_unfold_s > 0:
            sleep_fn(settle_unfold_s)
        _, st_unfold = _status_parsed()
        sh_inner = _cap(f"02-fold-cyc{cyc}-inner.png", panel="inner")

        zc_now = int(st_unfold["zc_tag"])
        zc_adv = (zc_now > prev_zc) and (zc_now > 0)
        prev_zc = max(prev_zc, zc_now)
        cyc_ok = (
            int(getattr(f_close, "returncode", 1)) == 0
            and int(getattr(f_open, "returncode", 1)) == 0
            and st_fold["lid_closed"] == 1
            and st_fold["outer_active_view"] >= 2
            and st_fold["inner_display_pwr"] == 1
            and bool(sh_outer.get("ok"))
            and st_unfold["lid_closed"] == 0
            and st_unfold["inner_display_pwr"] == 1
            and zc_adv
            and bool(sh_inner.get("ok"))
            and int(st_unfold["sb_execs"]) == sb_before
        )
        rep["fold_cycles"].append(
            {
                "cycle": cyc,
                "ok": cyc_ok,
                "folded_lid": st_fold["lid_closed"],
                "folded_view": st_fold["outer_active_view"],
                "folded_inner_pwr": st_fold["inner_display_pwr"],
                "unfolded_lid": st_unfold["lid_closed"],
                "unfolded_inner_pwr": st_unfold["inner_display_pwr"],
                "unfolded_zc_tag": zc_now,
                "unfolded_zc_advanced": zc_adv,
                "outer_shot_ok": bool(sh_outer.get("ok")),
                "inner_shot_ok": bool(sh_inner.get("ok")),
            }
        )

    # Enter folded O-2 mode for sections 2 (touch), 3 (apps), and 4 (deep sleep)
    zctl_fn(host, "keepalive", "360", timeout=15)
    zctl_fn(host, "fold", "closed", timeout=15)
    if settle_fold_s > 0:
        sleep_fn(settle_fold_s)
    zctl_fn(host, "open", "unlock", timeout=15)
    if settle_fold_s > 0:
        sleep_fn(min(settle_fold_s, 2.0))

    # 2. Folded touch interaction inside {0, 781, 1080, 958} + letterbox negative control
    sh_t_before = _cap("03-touch-before.png", panel="outer")
    # 2a. Negative control tap in black letterbox (y=300 < 781) — ignored by viewport filter
    p_lb = zctl_fn(host, "tap", "540", "300", "--panel", "outer", "--ms", "60", timeout=15)
    if settle_fold_s > 0:
        sleep_fn(1.0)
    _, st_after_lb = _status_parsed()
    letterbox_no_bounce_ok = (
        int(getattr(p_lb, "returncode", 1)) == 0
        and st_after_lb["lid_closed"] == 1
        and st_after_lb["outer_active_view"] >= 2
        and st_after_lb["inner_display_pwr"] == 1
    )

    # 2b. Swipe left across active viewport {0,781,1080,958} at y=1520 (clear home-screen strip above page dots)
    p_sw_l = zctl_fn(
        host, "swipe", "960", "1520", "120", "1520",
        "--panel", "outer", "--ms", "260", "--steps", "16", timeout=15,
    )
    if settle_fold_s > 0:
        sleep_fn(1.6)
    sh_t_sw_l = _cap("03-touch-after-swipe-left.png", panel="outer")
    diff_swipe_l = compare_png_roi(
        shots_dir / "03-touch-before.png",
        shots_dir / "03-touch-after-swipe-left.png",
        roi_norm=VIEWPORT_NORM,
    )

    # 2c. Swipe right back to home page 1
    p_sw_r = zctl_fn(
        host, "swipe", "120", "1520", "960", "1520",
        "--panel", "outer", "--ms", "260", "--steps", "16", timeout=15,
    )
    if settle_fold_s > 0:
        sleep_fn(1.6)
    sh_t_sw_r = _cap("03-touch-after-swipe-right.png", panel="outer")

    # 2d. Tap inside active viewport (neutral home strip y=1520) + 4s idle hold (no lock bounce)
    p_tap = zctl_fn(host, "tap", "540", "1520", "--panel", "outer", "--ms", "65", timeout=15)
    if touch_hold_s > 0:
        sleep_fn(touch_hold_s)
    _, st_after_touch = _status_parsed()
    sh_t_after = _cap("03-touch-after-tap.png", panel="outer")

    touch_report = {
        "commands_ok": all(int(getattr(p, "returncode", 1)) == 0 for p in (p_lb, p_sw_l, p_sw_r, p_tap)),
        "letterbox_no_bounce_ok": letterbox_no_bounce_ok,
        "post_touch_hold_ok": (
            st_after_touch["lid_closed"] == 1
            and st_after_touch["outer_active_view"] >= 2
            and st_after_touch["inner_display_pwr"] == 1
        ),
        "shots_ok": all(bool(s.get("ok")) for s in (sh_t_before, sh_t_sw_l, sh_t_sw_r, sh_t_after)),
        "swipe_left_diff": diff_swipe_l,
        "ui_changed_on_swipe": bool(diff_swipe_l.get("ok")) and float(diff_swipe_l.get("mean_abs_diff", 0.0)) >= 2.0,
    }
    rep["touch"] = touch_report

    # 3. Folded App launch & return to Home (Notes + Settings)
    zctl_fn(host, "keepalive", "360", timeout=15)
    zctl_fn(host, "open", "bundle:com.apple.mobilenotes", timeout=20)
    if app_wait_s > 0:
        sleep_fn(app_wait_s)
    sh_notes = _cap("04-app-notes-outer.png", panel="outer")
    zctl_fn(host, "tap", "540", "1260", "--panel", "outer", "--ms", "60", timeout=15)
    if settle_fold_s > 0:
        sleep_fn(1.0)
    zctl_fn(host, "key", "home", timeout=15)
    if settle_fold_s > 0:
        sleep_fn(2.2)
    sh_home_1 = _cap("04-app-home-after-notes-outer.png", panel="outer")

    zctl_fn(host, "open", "bundle:com.apple.Preferences", timeout=20)
    if app_wait_s > 0:
        sleep_fn(app_wait_s)
    sh_settings = _cap("04-app-settings-outer.png", panel="outer")
    zctl_fn(host, "key", "home", timeout=15)
    if settle_fold_s > 0:
        sleep_fn(2.2)
    sh_home_2 = _cap("04-app-home-after-settings-outer.png", panel="outer")

    diff_notes = compare_png_roi(
        shots_dir / "04-app-notes-outer.png",
        shots_dir / "04-app-home-after-notes-outer.png",
        roi_norm=VIEWPORT_NORM,
    )
    diff_settings = compare_png_roi(
        shots_dir / "04-app-settings-outer.png",
        shots_dir / "04-app-home-after-settings-outer.png",
        roi_norm=VIEWPORT_NORM,
    )
    apps_report = {
        "notes_shot_ok": bool(sh_notes.get("ok")),
        "home_after_notes_ok": bool(sh_home_1.get("ok")),
        "settings_shot_ok": bool(sh_settings.get("ok")),
        "home_after_settings_ok": bool(sh_home_2.get("ok")),
        "notes_vs_home_diff": diff_notes,
        "settings_vs_home_diff": diff_settings,
        "notes_distinct_from_home": bool(diff_notes.get("ok")) and float(diff_notes.get("mean_abs_diff", 0.0)) >= 3.0,
        "settings_distinct_from_home": bool(diff_settings.get("ok")) and float(diff_settings.get("mean_abs_diff", 0.0)) >= 3.0,
    }
    rep["apps"] = apps_report

    # 4. 2x Folded deep-sleep + power-key wake cycles
    for sc in range(1, sleep_cycles + 1):
        zctl_fn(host, "keepalive", "360", timeout=15)
        pk = zctl_fn(host, "key", "power", "--repeat-after-ms", str(sleep_ms), timeout=15)
        wait_wake = (sleep_ms / 1000.0) + 3.0
        if settle_fold_s > 0:
            sleep_fn(wait_wake)
        host = discover_fn(45.0)
        zctl_fn(host, "open", "unlock", timeout=15)
        if settle_fold_s > 0:
            sleep_fn(2.2)
        _, st_wake = _status_parsed()
        sh_wake = _cap(f"05-sleep-wake-{sc}-outer.png", panel="outer")
        sc_ok = (
            int(getattr(pk, "returncode", 1)) == 0
            and st_wake["lid_closed"] == 1
            and st_wake["outer_active_view"] >= 2
            and st_wake["inner_display_pwr"] == 1
            and bool(sh_wake.get("ok"))
            and int(st_wake["sb_execs"]) == sb_before
        )
        rep["sleep_cycles"].append(
            {
                "cycle": sc,
                "ok": sc_ok,
                "host_after_wake": host,
                "lid_closed": st_wake["lid_closed"],
                "outer_active_view": st_wake["outer_active_view"],
                "inner_display_pwr": st_wake["inner_display_pwr"],
                "shot_ok": bool(sh_wake.get("ok")),
            }
        )

    # 5. Final unfold back to inner panel -> restore auto -> health + full klog + klog-doctor
    zctl_fn(host, "fold", "open", timeout=15)
    if settle_unfold_s > 0:
        sleep_fn(settle_unfold_s)
    raw_final, st_final = _status_parsed()
    rep["status_final_unfolded"] = raw_final
    sh_final = _cap("06-final-unfolded-inner.png", panel="inner")
    zctl_fn(host, "fold", "auto", timeout=15)

    final_zc = int(st_final["zc_tag"])
    final_unfold_ok = (
        st_final["lid_closed"] == 0
        and st_final["inner_display_pwr"] == 1
        and final_zc > prev_zc
        and bool(sh_final.get("ok"))
    )
    rep["final_unfold_ok"] = final_unfold_ok
    rep["final_zc_tag"] = final_zc

    hl = zctl_fn(host, "health", timeout=25)
    health_text = (getattr(hl, "stdout", "") or "").strip()
    health_rc = int(getattr(hl, "returncode", 1))
    rep["health"] = health_text
    rep["health_rc"] = health_rc

    klog_p = zctl_fn(host, "log", "--since", "0", timeout=40)
    klog_text = getattr(klog_p, "stdout", "") or ""
    klog_path = out_dir / "klog-o2-soak.txt"
    klog_path.write_text(klog_text, encoding="utf-8", errors="replace")
    rep["klog_bytes"] = len(klog_text)

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="phase70-v58-o2-soak",
        strict_compositor_stall=True,  # same as zizhan-klog-doctor.py --strict-compositor-stall
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)
    rep["klog_doctor"] = {
        "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
        "redlines": doctor_rep.get("redlines"),
        "audio_hal": doctor_rep.get("audio_hal"),
        # Phase 98G / DU-176 telemetry; None when the doctor report lacks the keys.
        "compositor_stall": doctor_rep.get("compositor_stall"),
        "gpu_window_slots": doctor_rep.get("gpu_window_slots"),
    }
    rep["audio_timeline"] = run_audio_timeline_telemetry(out_dir=out_dir, klog_path=klog_path)

    klog_stats = analyze_o2_soak_klog(klog_text)
    rep["o2_soak_klog"] = klog_stats
    rep["o2_soak_verdict"] = evaluate_o2_soak_verdict(
        klog_stats=klog_stats,
        fold_cycles=rep["fold_cycles"],
        expected_fold_cycles=fold_cycles,
        touch_report=touch_report,
        apps_report=apps_report,
        sleep_cycles=rep["sleep_cycles"],
        expected_sleep_cycles=sleep_cycles,
        sb_execs_before=sb_before,
        sb_execs_after=int(st_final["sb_execs"]),
        final_unfold_ok=final_unfold_ok,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
    )
    return host, rep


def main(argv: list[str] | None = None) -> int:
    src = DEFAULT_SRC
    default_img = src / "out/phase69-v58-o2-silent/pong-xnu-initial.img"
    default_out = src / "work/ipa-compat-1210/wave-phase70-v58-o2-soak"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img))
    ap.add_argument("--out", default=str(default_out))
    ap.add_argument("--stock-boot", default=str(default_stock))
    ap.add_argument("--fold-cycles", type=int, default=5)
    ap.add_argument("--sleep-cycles", type=int, default=2)
    ap.add_argument("--sleep-ms", type=int, default=6000)
    ap.add_argument("--app-wait-s", type=float, default=6.0)
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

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
            f"DRY_RUN OK: phase70-o2-soak (fold={args.fold_cycles}x, sleep={args.sleep_cycles}x/{args.sleep_ms}ms) "
            f"image={img.name} out={out_dir}"
        )
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "started_at": now_cst(),
        "img": str(img),
        "out": str(out_dir),
    }
    zctl_mod = _load_sibling_module("zctl.py")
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

        # Cooldown & thermal gate via read-only LAN :8090 BEFORE touching ADB/USB
        st = _default_run_cmd([sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"], env=env, timeout=15)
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
        print("[usb-attach]", ua.returncode, summary["usb_attach_out"])
        if ua.returncode != 0:
            # Hard-stop with zero blind retries on NO_FASTBOOT
            return 1

        fb = _default_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45)
        summary["fastboot_boot"] = (fb.stdout + fb.stderr).strip()
        if fb.returncode != 0:
            raise RuntimeError(f"fastboot boot failed rc={fb.returncode}: {summary['fastboot_boot']}")
        booted_ios = True
        print("[fastboot boot]", summary["fastboot_boot"])

        host = _discover(130.0)
        summary["debugd_host"] = host
        print("[debugd]", host)
        time.sleep(4.0)

        host, session_rep = run_o2_soak_session(
            host=host,
            out_dir=out_dir,
            zctl_fn=_zctl,
            discover_fn=_discover,
            fold_cycles=args.fold_cycles,
            sleep_cycles=args.sleep_cycles,
            sleep_ms=args.sleep_ms,
            app_wait_s=args.app_wait_s,
        )
        summary.update(session_rep)
        print("[o2_soak_verdict]", json.dumps(summary.get("o2_soak_verdict"), ensure_ascii=False))
    except Exception as exc:
        summary["error"] = repr(exc)
        print("[error]", summary["error"])
    finally:
        if booted_ios:
            print("[return] Returning to fastboot -> stock Android (pure-RAM boot_b.stock.img)...")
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
                    f"via={ret.get('return_via')} dt={ret.get('return_android_s')}s"
                )
            except Exception as exc:
                summary["return_android_ok"] = False
                summary["return_error"] = repr(exc)
                print("[warn] return recovery error:", exc)
        summary["finished_at"] = now_cst()
        _write_json_atomic(out_dir / "summary.json", summary)
        print(f"[done] summary saved to {out_dir / 'summary.json'}")

    if summary.get("error"):
        return 1
    if booted_ios and summary.get("return_android_ok") is not True:
        return 1
    return 0 if (summary.get("o2_soak_verdict") or {}).get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
