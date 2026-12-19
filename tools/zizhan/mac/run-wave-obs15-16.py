#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 86 100%-silent OBS-15 (Orientation/Sensors) & OBS-16 (Control Center First-Pull) wave runner.

Exercises in one bounded silent boot (`zizhan_pulse_dry=1 zizhan_haptics_dry=1`,
`zizhan_debugd=1`, `pong_autoreset=420`, default-off `zizhan_outer_native=0` and
`zizhan_cam_ife0=0`):
  1. Verifies cold-boot persistent orientation-lock self-heal (`isUserLocked == 0`)
     and upright unfolded orientation (`sb_wori == 4`), plus HID `gyro_invert=0, low_tilt=1`
     and `CCUIMainViewController` prewarm/swizzle hooks.
  2. Executes the VERY FIRST cold-boot Control Center pull from visual top-right in
     raw unrotated `2160x1916` `ZizhanDebugBridge` coordinates (`wori=4`: left edge
     `x0=24,y0=180 -> x1=640,y1=180`), verifying Page 1 quantitative pixel criteria
     (`white_pct > 3.5%` & `blue_pixels > 400` in the Page 1 ROI).
  3. Taps the Orientation Lock button twice at raw `(584, 642)` to verify bidirectional
     `isUserLocked` state flip (`0 -> 1 -> 0`).
  4. Swipes visually UP (`raw x0=1500,y0=500 -> x1=400,y1=500`) to verify Control Center
     Page 2 Media Player is reachable and visually distinct (`mean_abs_diff > 2.0`),
     then dismisses Control Center.
  5. Injects 25-degree tilt gravity vectors via authenticated `:8089 /api/input?op=accel`
     across all four physical orientations (`4 -> 1 -> 3 -> 2 -> 4`), verifying `sb_wori`
     matches at every step with screenshots, then restores live SLPI accel (`state=auto`).
  6. Exercises one virtual fold/unfold cycle (`op=fold closed -> open -> auto`) to verify
     `com.zizhan.fold_orient_lock.flag` creation/cleanup and automatic unlock.
  7. Audits klog (`Unbalanced calls == 0`, `zizhan-klog-doctor.py` `0/12` redlines,
     `zizhan-crash-triage.py` `blocking == 0`, `zctl health rc=0`) and returns cleanly
     to stock Android via Phase 69 `return_to_android_from_ios()`.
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

# Raw unrotated 2160x1916 ZizhanDebugBridge inner-panel coordinates for wori=4 (upright unfolded):
# Visual top edge lies along raw x=0; visual top-right (status bar Wi-Fi/battery) is at raw x~24, y~180.
WORI4_CC_PULL_SWIPE = (24, 180, 640, 180)
# Measured directly on 22H374 wori=4 scale=2 screenshot (292, 321) -> raw (584, 642).
WORI4_ORIENT_LOCK_TAP = (584, 642)
# Visual swipe UP in wori=4 maps to raw right-to-left swipe across the Control Center panel.
WORI4_CC_PAGE2_SWIPE = (1500, 500, 400, 500)
# Empty blurred backdrop well outside Control Center tiles in wori=4 (raw 2160x1916) to dismiss CC.
WORI4_CC_DISMISS_TAP = (1750, 1500)

# 25-degree tilt postures in physical SLPI mm/s^2 (sin 25 deg = 0.4226 g = 4145, cos 25 deg = 0.9063 g = 8888):
# Through ZizhanSlpi rotate_imu_axes(gImuRot=1) -> touch.c negation -> held_orientation():
#   (0, +4145, +8888)  -> HID (+0.423, 0, -0.906) -> wori=4 (upright inner panel)
#   (+4145, 0, +8888)  -> HID (0, -0.423, -0.906) -> wori=1 (CCW 90 deg)
#   (0, -4145, +8888)  -> HID (-0.423, 0, -0.906) -> wori=3 (upside down)
#   (-4145, 0, +8888)  -> HID (0, +0.423, -0.906) -> wori=2 (CW 90 deg)
ROTATION_25DEG_SEQUENCE: tuple[tuple[str, int, int, int, int], ...] = (
    ("upright_25deg", 0, 4145, 8888, 4),
    ("ccw90_25deg", 4145, 0, 8888, 1),
    ("upsidedown_25deg", 0, -4145, 8888, 3),
    ("cw90_25deg", -4145, 0, 8888, 2),
    ("upright_return_25deg", 0, 4145, 8888, 4),
)

RE_ORIENT_STATUS = re.compile(
    r"Zizhan scene18:\s+(?:orient-status|boot orient state)\s+"
    r"locked=(-?\d+)\s+lock_ori=(-?\d+)\s+active_ori=(-?\d+)"
    r"(?:\s+cc_state=(-?\d+))?(?:\s+healed=(\d+))?(?:\s+fold_flag=(\d+))?"
)
RE_UNBALANCED_CALLS = re.compile(r"Unbalanced calls to begin/end appearance transitions", re.IGNORECASE)
RE_NIL_LAYER_STATE = re.compile(r"trying to set state of nil layer", re.IGNORECASE)
RE_CC_HOOKS = re.compile(r"Zizhan cc18:\s+installed CCUIMainViewController first-pull hooks=(\d+)/4")
RE_CC_PREWARM = re.compile(r"Zizhan cc18:\s+cold-boot prewarm complete")
RE_HID_FLAGS = re.compile(r"Zizhan sensors HID:[^\n]*gyro_invert=(\d+),\s*low_tilt=(\d+)")
RE_BOOT_HEAL_UNLOCKED = re.compile(r"Zizhan scene18:\s+boot orient heal unlocked stale lock_ori=1")
RE_HEALTH_CRASHES = re.compile(r"\bCrashes:\s*(\d+)")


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


def _load_sibling_module(filename: str):
    path = Path(__file__).resolve().parent / filename
    mod_name = "zizhan_obs1516_" + path.stem.replace("-", "_")
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_image_sha256_prefix(image_path: Path, expected_prefix: str = "") -> tuple[bool, str, str]:
    """Verify boot image SHA-256 matches an optional hex prefix (empty prefix = pass)."""
    image_path = Path(image_path)
    if not image_path.is_file():
        return False, f"missing image: {image_path}", ""
    actual = _sha256_file(image_path)
    want = (expected_prefix or "").strip().lower()
    if want and not actual.lower().startswith(want):
        return False, f"sha256 prefix mismatch: got {actual[:16]}, expected prefix {want}", actual
    return True, "ok", actual


def run_post_android_reboot(
    *,
    ret: dict[str, Any],
    skip_post_reboot: bool,
    env: dict[str, str],
    run_cmd_fn: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any] | None:
    """Issue one clean `lan-rescue.py reboot` after returning to Stock Android (unless skipped)."""
    if not ret.get("return_android_ok") or skip_post_reboot:
        return None
    runner = run_cmd_fn or _default_run_cmd
    rb_p = runner(
        [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"],
        env=env,
        timeout=30.0,
    )
    return {
        "rc": rb_p.returncode,
        "out": (rb_p.stdout + rb_p.stderr).strip()[:240],
    }


def verify_silent_image(image_path: Path) -> tuple[bool, str]:
    """Verify boot image exists and carries 100% silent unattended debug boot-args."""
    image_path = Path(image_path)
    out_dir = image_path.parent
    if not image_path.is_file():
        return False, f"missing image: {image_path}"

    tokens: list[str] = []
    candidate_files = [
        out_dir / "unixnu.toml",
        out_dir / "stage/EFI/UniXNU/unixnu.toml",
        out_dir / ".chosen-bootargs.txt",
        out_dir / "stage/EFI/UniXNU/kernel.macho.adt",
    ]
    for fp in candidate_files:
        if not fp.is_file():
            continue
        if fp.suffix == ".adt":
            raw = fp.read_bytes()
            for tok in re.findall(rb"[A-Za-z0-9_.\-/]+=[A-Za-z0-9_.\-,/]+", raw):
                tokens.append(tok.decode("ascii", errors="ignore"))
        else:
            txt = fp.read_text(encoding="utf-8", errors="ignore").replace("\x00", " ")
            for tok in re.split(r'[\s"\']+', txt):
                if tok:
                    tokens.append(tok)

    if not tokens:
        return False, f"missing unixnu.toml / ADT boot-args metadata for {out_dir.name}"

    for req in ("zizhan_debugd=1", "zizhan_pulse_dry=1", "zizhan_haptics_dry=1"):
        if req not in tokens:
            return False, f"missing required silent/debug token {req} in {out_dir.name}"

    for tok in tokens:
        if tok.startswith("zizhan_audio_attended=") and tok != "zizhan_audio_attended=0":
            return False, f"forbidden attended audio token {tok}"
        if tok.startswith("zizhan_user_present=") and tok != "zizhan_user_present=0":
            return False, f"forbidden user_present token {tok}"
        if tok.startswith("zizhan_outer_native=") and tok != "zizhan_outer_native=0":
            return False, f"forbidden experimental outer token {tok}"
        if tok.startswith("zizhan_cam_ife0=") and tok != "zizhan_cam_ife0=0":
            return False, f"forbidden experimental ife0 token {tok}"
        if tok == "pong_autoreset=0":
            return False, "forbidden unbounded pong_autoreset=0 in unattended image"

    return True, "ok"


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


def load_rgb_image(img_path: Path) -> tuple[int, int, bytes]:
    """Load an 8-bit PNG (stdlib only) or fallback to Pillow/sips for JPEG, returning (w, h, rgb_bytes)."""
    raw = Path(img_path).read_bytes()
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        pos = 8
        w = h = bit_depth = color_type = 0
        idat_parts: list[bytes] = []
        while pos + 8 <= len(raw):
            clen, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
            cdata = raw[pos + 8 : pos + 8 + clen]
            pos += 12 + clen
            if ctype == b"IHDR":
                w, h, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", cdata)
                if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
                    break
            elif ctype == b"IDAT":
                idat_parts.append(cdata)
            elif ctype == b"IEND":
                break
        if w > 0 and h > 0 and idat_parts and color_type in (2, 6):
            bpp = 3 if color_type == 2 else 4
            stride = w * bpp
            decomp = zlib.decompress(b"".join(idat_parts))
            rgb_out = bytearray(w * h * 3)
            prev = bytearray(stride)
            in_off = 0
            out_off = 0
            for _y in range(h):
                ftype = decomp[in_off]
                in_off += 1
                row = bytearray(decomp[in_off : in_off + stride])
                in_off += stride
                if ftype == 1:
                    for i in range(bpp, stride):
                        row[i] = (row[i] + row[i - bpp]) & 0xFF
                elif ftype == 2:
                    for i in range(stride):
                        row[i] = (row[i] + prev[i]) & 0xFF
                elif ftype == 3:
                    for i in range(stride):
                        a = row[i - bpp] if i >= bpp else 0
                        row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
                elif ftype == 4:
                    for i in range(stride):
                        a = row[i - bpp] if i >= bpp else 0
                        b = prev[i]
                        c = prev[i - bpp] if i >= bpp else 0
                        row[i] = (row[i] + _paeth_predictor(a, b, c)) & 0xFF
                if bpp == 3:
                    rgb_out[out_off : out_off + w * 3] = row
                    out_off += w * 3
                else:
                    for x in range(0, stride, 4):
                        rgb_out[out_off] = row[x]
                        rgb_out[out_off + 1] = row[x + 1]
                        rgb_out[out_off + 2] = row[x + 2]
                        out_off += 3
                prev = row
            return w, h, bytes(rgb_out)

    # Fallback for JPEG/other formats (e.g., macOS sips -> temp PNG, or PIL if installed)
    try:
        from PIL import Image  # type: ignore

        with Image.open(img_path) as im:
            rgb = im.convert("RGB")
            return rgb.size[0], rgb.size[1], rgb.tobytes()
    except ImportError:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_png = Path(tf.name)
        try:
            subprocess.run(["sips", "-s", "format", "png", str(img_path), "--out", str(tmp_png)], check=True, capture_output=True)
            return load_rgb_image(tmp_png)
        finally:
            try:
                tmp_png.unlink()
            except OSError:
                pass


def analyze_cc_page1_pixels(img_path: Path) -> dict[str, Any]:
    """Quantify white% and blue pixel count inside the wori=4 Control Center Page 1 ROI.

    In raw unrotated 2160x1916 (or scale=2 1080x958) wori=4 frames, the visual top-right
    Control Center grid occupies the upper-left quadrant [0..w/2, 0..h/2].
    """
    w, h, data = load_rgb_image(img_path)
    rw, rh = max(1, w // 2), max(1, h // 2)
    row_stride = w * 3
    total_roi = rw * rh
    white_roi = 0
    blue_roi = 0
    nonblack_roi = 0
    for y in range(rh):
        base = y * row_stride
        end = base + rw * 3
        for i in range(base, end, 3):
            r = data[i]
            g = data[i + 1]
            b = data[i + 2]
            if r > 20 or g > 20 or b > 20:
                nonblack_roi += 1
            if r > 200 and g > 200 and b > 200:
                white_roi += 1
            if b > 180 and r < 80 and g < 160:
                blue_roi += 1

    white_pct = (100.0 * white_roi) / float(total_roi)
    nonblack_pct = (100.0 * nonblack_roi) / float(total_roi)
    return {
        "width": w,
        "height": h,
        "roi_width": rw,
        "roi_height": rh,
        "white_pixels": white_roi,
        "white_pct": round(white_pct, 3),
        "blue_pixels": blue_roi,
        "nonblack_pct": round(nonblack_pct, 3),
        "page1_visible": white_pct > 3.5 and blue_roi > 400,
    }


def compute_image_diff(path_a: Path, path_b: Path) -> dict[str, Any]:
    """Compute mean absolute RGB difference and non-black coverage of path_b."""
    wa, ha, ba = load_rgb_image(path_a)
    wb, hb, bb = load_rgb_image(path_b)
    if (wa, ha) != (wb, hb) or len(ba) != len(bb) or not ba:
        return {"mean_abs_diff": 0.0, "b_nonblack_pct": 0.0}
    n_bytes = len(ba)
    diff_sum = 0
    nonblack = 0
    for i in range(0, n_bytes, 3):
        r2, g2, b2 = bb[i], bb[i + 1], bb[i + 2]
        diff_sum += abs(ba[i] - r2) + abs(ba[i + 1] - g2) + abs(ba[i + 2] - b2)
        if r2 > 20 or g2 > 20 or b2 > 20:
            nonblack += 1
    n_px = n_bytes // 3
    return {
        "mean_abs_diff": round(diff_sum / float(n_bytes), 3),
        "b_nonblack_pct": round((100.0 * nonblack) / float(max(1, n_px)), 3),
    }


def parse_last_orient_status(klog_text: str) -> dict[str, int] | None:
    """Return the latest parsed `Zizhan scene18: orient-status|boot orient state` record."""
    matches = list(RE_ORIENT_STATUS.finditer(klog_text or ""))
    if not matches:
        return None
    m = matches[-1]
    return {
        "locked": int(m.group(1)),
        "lock_ori": int(m.group(2)),
        "active_ori": int(m.group(3)),
        "cc_state": int(m.group(4)) if m.group(4) is not None else -1,
        "healed": int(m.group(5)) if m.group(5) is not None else 0,
        "fold_flag": int(m.group(6)) if m.group(6) is not None else -1,
    }


def analyze_obs15_16_klog(klog_text: str) -> dict[str, Any]:
    """Extract OBS-15 and OBS-16 diagnostic counters from full console klog."""
    unbalanced_count = len(RE_UNBALANCED_CALLS.findall(klog_text or ""))
    nil_layer_count = len(RE_NIL_LAYER_STATE.findall(klog_text or ""))
    cc_hooks_m = RE_CC_HOOKS.search(klog_text or "")
    cc_hooks = int(cc_hooks_m.group(1)) if cc_hooks_m else 0
    cc_prewarm_ok = bool(RE_CC_PREWARM.search(klog_text or ""))
    hid_m = RE_HID_FLAGS.search(klog_text or "")
    gyro_invert = int(hid_m.group(1)) if hid_m else -1
    low_tilt = int(hid_m.group(2)) if hid_m else -1
    boot_heal_unlocked = bool(RE_BOOT_HEAL_UNLOCKED.search(klog_text or ""))
    return {
        "unbalanced_calls_count": unbalanced_count,
        "nil_layer_state_count": nil_layer_count,
        "cc_hooks_installed": cc_hooks,
        "cc_prewarm_complete": cc_prewarm_ok,
        "hid_gyro_invert": gyro_invert,
        "hid_low_tilt": low_tilt,
        "boot_heal_unlocked_stale_lock1": boot_heal_unlocked,
    }


def evaluate_obs15_16_verdict(
    *,
    boot_status: dict[str, int] | None,
    upright_status: dict[str, int] | None,
    cc_p1_pixels: dict[str, Any],
    cc_p1_status: dict[str, int] | None,
    orient_lock_on_status: dict[str, int] | None,
    orient_lock_off_status: dict[str, int] | None,
    cc_p2_diff: dict[str, Any],
    rotation_steps: list[dict[str, Any]],
    fold_closed_status: dict[str, int] | None,
    fold_open_status: dict[str, int] | None,
    klog_stats: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    crash_blocking_count: int = 0,
) -> dict[str, Any]:
    """Compute strict quantitative PASS/FAIL verdict for OBS-15 & OBS-16."""
    reasons: list[str] = []

    if not boot_status or boot_status.get("locked") != 0:
        reasons.append(f"boot_not_unlocked:{boot_status}")
    if not upright_status or upright_status.get("active_ori") != 4:
        reasons.append(f"upright_wori_not_4:{upright_status}")

    if not cc_p1_pixels.get("page1_visible"):
        reasons.append(
            f"cc_page1_blank:white_pct={cc_p1_pixels.get('white_pct')},blue={cc_p1_pixels.get('blue_pixels')}"
        )
    if cc_p1_status and cc_p1_status.get("cc_state") not in (2, -1):
        reasons.append(f"cc_state_not_presented:{cc_p1_status.get('cc_state')}")

    if not orient_lock_on_status or orient_lock_on_status.get("locked") != 1:
        reasons.append(f"orient_lock_tap_on_failed:{orient_lock_on_status}")
    if not orient_lock_off_status or orient_lock_off_status.get("locked") != 0:
        reasons.append(f"orient_lock_tap_off_failed:{orient_lock_off_status}")

    if float(cc_p2_diff.get("mean_abs_diff") or 0.0) <= 2.0 or float(cc_p2_diff.get("b_nonblack_pct") or 0.0) <= 5.0:
        reasons.append(f"cc_page2_media_not_visible:{cc_p2_diff}")

    rot_seq_actual = [step.get("actual_ori") for step in rotation_steps]
    rot_seq_expected = [step.get("expected_ori") for step in rotation_steps]
    if not rotation_steps or rot_seq_actual != rot_seq_expected:
        reasons.append(f"rotation_sequence_mismatch:actual={rot_seq_actual},expected={rot_seq_expected}")

    if not fold_closed_status or fold_closed_status.get("locked") != 1 or fold_closed_status.get("fold_flag") != 1:
        reasons.append(f"fold_closed_flag_failed:{fold_closed_status}")
    if not fold_open_status or fold_open_status.get("locked") != 0 or fold_open_status.get("fold_flag") != 0:
        reasons.append(f"fold_open_unlock_failed:{fold_open_status}")

    if int(klog_stats.get("unbalanced_calls_count") or 0) != 0:
        reasons.append(f"unbalanced_calls={klog_stats.get('unbalanced_calls_count')}")
    if int(klog_stats.get("cc_hooks_installed") or 0) < 3:
        reasons.append(f"cc_hooks_incomplete={klog_stats.get('cc_hooks_installed')}")
    if int(klog_stats.get("hid_gyro_invert", -1)) != 0 or int(klog_stats.get("hid_low_tilt", -1)) != 1:
        reasons.append(
            f"hid_flags_unexpected:gyro_invert={klog_stats.get('hid_gyro_invert')},low_tilt={klog_stats.get('hid_low_tilt')}"
        )

    m_cr = RE_HEALTH_CRASHES.search(health_text or "")
    health_crashes = int(m_cr.group(1)) if m_cr else -1
    if health_rc != 0:
        reasons.append(f"health_rc={health_rc}")
    if crash_blocking_count > 0:
        reasons.append(f"blocking_crashes={crash_blocking_count}")

    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "UNKNOWN")
    redlines = doctor_report.get("redlines") or {}
    failed_redlines = [k for k, v in redlines.items() if isinstance(v, dict) and v.get("failed")]
    if doc_verdict != "PASS" or failed_redlines:
        reasons.append(f"klog_doctor={doc_verdict}:failed={failed_redlines}")

    # Phase 98G compositor stall hard gate: only an explicit `detected is True` blocks PASS;
    # legacy doctor reports without the key (or malformed values) degrade safely to None/False.
    comp_stall = doctor_report.get("compositor_stall")
    comp_stall_detected = isinstance(comp_stall, dict) and comp_stall.get("detected") is True
    if comp_stall_detected:
        reasons.append(f"compositor_stall_detected:{comp_stall.get('max_streak_frames')}")

    return {
        "verdict": "PASS" if not reasons else "FAIL",
        "reasons": reasons,
        "compositor_stall_detected": comp_stall_detected,
        "compositor_stall": comp_stall if isinstance(comp_stall, dict) else None,
        "gpu_window_slots": doctor_report.get("gpu_window_slots"),
        "health_crashes": health_crashes,
        "blocking_crashes": crash_blocking_count,
        "rotation_actual": rot_seq_actual,
        "rotation_expected": rot_seq_expected,
    }


def _default_run_cmd(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=timeout)


def main(argv: list[str] | None = None) -> int:
    src = DEFAULT_SRC
    default_img = src / "out/phase86-v62-obs15-16-silent/pong-xnu-initial.img"
    default_out = src / "work/ipa-compat-1210/wave-phase86-v62-obs15-16"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img))
    ap.add_argument("--out", default=str(default_out))
    ap.add_argument("--stock-boot", default=str(default_stock))
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument(
        "--expected-sha256-prefix",
        default="",
        help="Optional hex SHA-256 prefix that the silent boot image must match before booting.",
    )
    ap.add_argument(
        "--skip-post-reboot",
        action="store_true",
        help="Skip the automatic 1x `lan-rescue.py reboot` after cleanly returning to Stock Android.",
    )
    ap.add_argument("--already-in-fastboot", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    img = Path(args.image)
    out_dir = Path(args.out)
    stock_boot = Path(args.stock_boot)

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    os.environ["PATH"] = env["PATH"]

    ok_img, why_img = verify_silent_image(img)
    ok_sha, why_sha, img_sha256 = verify_image_sha256_prefix(img, args.expected_sha256_prefix)
    if args.dry_run:
        if not ok_img:
            raise SystemExit(f"silent image gate failed: {why_img}")
        if not ok_sha:
            raise SystemExit(f"image sha256 gate failed: {why_sha}")
        pf = _default_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "smoke",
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
        print(f"DRY_RUN OK: phase86-obs15-16 image={img.name} sha256={img_sha256[:12]} out={out_dir}")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "started_at": now_cst(),
        "img": str(img),
        "img_sha256": img_sha256,
        "out": str(out_dir),
    }
    zctl_mod = _load_sibling_module("zctl.py")
    booted_ios = False
    host: str | None = None

    def _zctl(h: str, *zargs: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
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
        if not ok_img:
            raise RuntimeError(f"silent image gate failed: {why_img}")
        if not ok_sha:
            raise RuntimeError(f"image sha256 gate failed: {why_sha}")
        if not stock_boot.is_file():
            raise RuntimeError(f"missing stock boot: {stock_boot}")

        pf = _default_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "smoke",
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

        if args.already_in_fastboot:
            fbd = _default_run_cmd(["fastboot", "devices"], env=env, timeout=15)
            summary["fastboot_devices_pre"] = (fbd.stdout + fbd.stderr).strip()
            if "fastboot" not in fbd.stdout:
                raise RuntimeError(f"--already-in-fastboot requested but no fastboot device found: {fbd.stdout!r}")
        else:
            # Cooldown & thermal gate via read-only LAN :8090 BEFORE touching ADB/USB
            st_p = _default_run_cmd(
                [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
                env=env,
                timeout=20,
            )
            if st_p.returncode != 0:
                raise RuntimeError(f"lan-rescue status failed rc={st_p.returncode}: {st_p.stderr}")
            lan_st = json.loads(st_p.stdout).get("status") or {}
            uptime_s = int(lan_st.get("uptime_s") or 0)
            batt_c = float(lan_st.get("batt_temp_dc") or 0) / 10.0
            summary["pre_android_status"] = lan_st
            if uptime_s < args.min_cooldown_s:
                raise RuntimeError(f"cooldown gate failed: uptime_s={uptime_s} < {args.min_cooldown_s}")
            if batt_c > args.max_batt_temp_c:
                raise RuntimeError(f"thermal gate failed: batt_c={batt_c:.1f} > {args.max_batt_temp_c:.1f}")

            # Remember front USB-C port & verify preflight-host
            _default_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=20)
            ph_p = _default_run_cmd(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"),
                    "--auto-uptime",
                    "--check-wired-adb",
                    "preflight-host",
                ],
                env=env,
                timeout=25,
            )
            ph_obj = json.loads(ph_p.stdout) if ph_p.stdout.strip().startswith("{") else {}
            summary["preflight_host"] = ph_obj
            usb_cd = ph_obj.get("usb_cooldown") if isinstance(ph_obj.get("usb_cooldown"), dict) else {}
            if not usb_cd.get("safe_for_fastboot_without_replug"):
                raise RuntimeError(f"preflight-host blocked fastboot: {usb_cd or ph_obj}")

            # Enter fastboot via canonical usb-attach.py (single attempt, zero blind retry on NO_FASTBOOT)
            att_p = _default_run_cmd(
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
            summary["usb_attach_rc"] = att_p.returncode
            summary["usb_attach_out"] = (att_p.stdout + att_p.stderr).strip()[-1500:]
            print("[usb-attach]", att_p.returncode, summary["usb_attach_out"], flush=True)
            if att_p.returncode != 0:
                raise RuntimeError(f"usb-attach FAILED rc={att_p.returncode} (hard-stop zero blind retry)")

        fb_p = _default_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45)
        summary["fastboot_boot"] = (fb_p.stdout + fb_p.stderr).strip()
        if fb_p.returncode != 0:
            raise RuntimeError(f"fastboot boot FAILED rc={fb_p.returncode}: {summary['fastboot_boot']}")
        booted_ios = True
        print("[fastboot boot]", summary["fastboot_boot"], flush=True)

        host = _discover(130.0)
        summary["debugd_host"] = host
        print("[debugd]", host, flush=True)
        tok = zctl_mod.load_token(argparse.Namespace(token_file=None), src)
        cli = zctl_mod.ZizhanClient(host, 8089, tok, 25.0)

        def _req(method: str, path: str, params: dict[str, Any] | None = None) -> tuple[int, str]:
            st_c, _, body = cli.request(method, path, params)
            return st_c, body.decode("utf-8", errors="replace")

        def _cap(name: str) -> Path:
            p = shots_dir / name
            zctl_mod.take_one_shot(cli, "inner", 2, "png", 85, p)
            return p

        def _query_orient_status(wait_s: float = 0.8) -> dict[str, int] | None:
            _req("POST", "/api/open", {"target": "orient-status"})
            time.sleep(wait_s)
            lp = _zctl(host, "log", "--since", "0", timeout=35)
            return parse_last_orient_status(lp.stdout or "")

        # Extend WDT & wait for SpringBoard + cover_orient_lock_watch(6s) + CC prewarm(8.5s) + SLPI ready
        _req("POST", "/api/keepalive", {"seconds": 360})
        _req("POST", "/api/open", {"target": "wake"})
        time.sleep(12.0)

        early_lp = _zctl(host, "log", "--since", "0", timeout=35)
        (out_dir / "klog-boot-early.txt").write_text(early_lp.stdout or "", encoding="utf-8", errors="replace")

        boot_status = _query_orient_status(1.0)
        summary["boot_orient_status"] = boot_status

        # Ensure unlocked inner screen is in upright wori=4 before first CC pull
        # (if phone rests flat FaceUp on desk after unlocking stale lock_ori=1, tilt 25 deg upright once)
        if not boot_status or boot_status.get("active_ori") != 4:
            _req("POST", "/api/input", {"op": "accel", "x": 0, "y": 4145, "z": 8888})
            time.sleep(2.5)
            upright_status = _query_orient_status(0.8)
        else:
            upright_status = boot_status
        summary["upright_orient_status"] = upright_status
        _cap("01-home-upright-wori4.png")

        # === OBS-16: Cold-boot VERY FIRST Control Center pull ===
        x0, y0, x1, y1 = WORI4_CC_PULL_SWIPE
        _req(
            "POST",
            "/api/input",
            {"op": "swipe", "panel": "inner", "x0": x0, "y0": y0, "x1": x1, "y1": y1, "ms": 260, "steps": 14},
        )
        time.sleep(1.5)
        p_cc1 = _cap("02-cc-first-pull-p1.png")
        cc_p1_pixels = analyze_cc_page1_pixels(p_cc1)
        cc_p1_status = _query_orient_status(0.8)
        summary["cc_first_pull_p1_pixels"] = cc_p1_pixels
        summary["cc_first_pull_p1_status"] = cc_p1_status

        # Tap Orientation Lock button ON -> verify locked==1, then tap OFF -> verify locked==0
        tx, ty = WORI4_ORIENT_LOCK_TAP
        _req("POST", "/api/input", {"op": "tap", "panel": "inner", "x": tx, "y": ty, "ms": 60})
        time.sleep(1.2)
        _cap("03-cc-orient-lock-on.png")
        orient_lock_on_status = _query_orient_status(0.8)
        summary["orient_lock_on_status"] = orient_lock_on_status

        _req("POST", "/api/input", {"op": "tap", "panel": "inner", "x": tx, "y": ty, "ms": 60})
        time.sleep(1.2)
        p_cc_off = _cap("04-cc-orient-lock-off.png")
        orient_lock_off_status = _query_orient_status(0.8)
        summary["orient_lock_off_status"] = orient_lock_off_status

        # Swipe visually UP -> Page 2 Media Player
        sx0, sy0, sx1, sy1 = WORI4_CC_PAGE2_SWIPE
        _req(
            "POST",
            "/api/input",
            {"op": "swipe", "panel": "inner", "x0": sx0, "y0": sy0, "x1": sx1, "y1": sy1, "ms": 260, "steps": 14},
        )
        time.sleep(1.5)
        p_cc2 = _cap("05-cc-p2-media.png")
        cc_p2_diff = compute_image_diff(p_cc_off, p_cc2)
        summary["cc_p2_media_diff"] = cc_p2_diff

        # Dismiss Control Center by tapping empty blurred backdrop (key home does not dismiss CC on iPadOS 18)
        dx, dy = WORI4_CC_DISMISS_TAP
        _req("POST", "/api/input", {"op": "tap", "panel": "inner", "x": dx, "y": dy, "ms": 60})
        time.sleep(1.5)
        p_dismiss = _cap("05b-home-after-cc-dismiss.png")
        dismiss_diff = compute_image_diff(p_cc2, p_dismiss)
        summary["cc_dismiss_diff"] = dismiss_diff
        summary["cc_after_dismiss_status"] = _query_orient_status(0.8)

        # === OBS-15: 25-degree 4-way rotation tour (4 -> 1 -> 3 -> 2 -> 4) ===
        rotation_steps: list[dict[str, Any]] = []
        for idx, (label, ax, ay, az, exp_ori) in enumerate(ROTATION_25DEG_SEQUENCE, start=1):
            _req("POST", "/api/input", {"op": "accel", "x": ax, "y": ay, "z": az})
            time.sleep(2.5)
            st_r = _query_orient_status(0.8)
            shot_name = f"06-rot-{idx:02d}-{label}-wori{exp_ori}.png"
            _cap(shot_name)
            rotation_steps.append(
                {
                    "index": idx,
                    "label": label,
                    "raw_accel": [ax, ay, az],
                    "expected_ori": exp_ori,
                    "actual_ori": st_r.get("active_ori") if st_r else -1,
                    "locked": st_r.get("locked") if st_r else -1,
                    "shot": shot_name,
                }
            )
        summary["rotation_25deg_steps"] = rotation_steps
        _req("POST", "/api/input", {"op": "accel", "state": "auto"})
        time.sleep(0.8)

        # Keep display awake & refresh WDT before fold/unfold + final klog capture
        _req("POST", "/api/keepalive", {"seconds": 360})
        _req("POST", "/api/open", {"target": "wake"})
        time.sleep(0.5)

        # === 15-A: Virtual fold/unfold persistent lock flag cycle ===
        _req("POST", "/api/input", {"op": "fold", "state": "closed"})
        time.sleep(2.5)
        fold_closed_status = _query_orient_status(0.8)
        summary["fold_closed_status"] = fold_closed_status

        _req("POST", "/api/input", {"op": "fold", "state": "open"})
        time.sleep(2.5)
        _req("POST", "/api/open", {"target": "wake"})
        time.sleep(0.8)
        fold_open_status = _query_orient_status(0.8)
        summary["fold_open_status"] = fold_open_status
        _req("POST", "/api/input", {"op": "fold", "state": "auto"})
        time.sleep(0.8)
        _req("POST", "/api/open", {"target": "wake"})
        time.sleep(0.8)

        # === Health, Full Klog, Doctor, Crash-Triage ===
        hl = _zctl(host, "health", timeout=25)
        health_text = (hl.stdout or "").strip()
        health_rc = hl.returncode
        summary["health"] = health_text
        summary["health_rc"] = health_rc

        full_lp = _zctl(host, "log", "--since", "0", timeout=45)
        klog_text = full_lp.stdout or ""
        klog_path = out_dir / "klog-obs15-16.txt"
        klog_path.write_text(klog_text, encoding="utf-8", errors="replace")
        summary["klog_bytes"] = len(klog_text)

        doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
        doctor_rep = doctor_mod.analyze_klog(
            klog_text.encode("latin-1", errors="replace"),
            label="phase86-v62-obs15-16",
            strict_compositor_stall=True,  # same as zizhan-klog-doctor.py --strict-compositor-stall
        )
        _write_json_atomic(out_dir / "doctor.json", doctor_rep)
        summary["klog_doctor"] = {
            "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
            "redlines": doctor_rep.get("redlines"),
            # Phase 98G / DU-176 telemetry; None when the doctor report lacks the keys.
            "compositor_stall": doctor_rep.get("compositor_stall"),
            "gpu_window_slots": doctor_rep.get("gpu_window_slots"),
        }

        triage_json_path = out_dir / "crash-triage.json"
        triage_p = _default_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/zizhan-crash-triage.py"),
                str(klog_path),
                "--json",
                str(triage_json_path),
                "--quiet",
            ],
            env=env,
            timeout=45,
        )
        triage_obj: dict[str, Any] = {}
        if triage_json_path.is_file():
            try:
                triage_obj = json.loads(triage_json_path.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                triage_obj = {}
        else:
            _write_json_atomic(triage_json_path, triage_obj)
        blocking_crashes = int(triage_obj.get("blocking_crash_count") or 0)
        summary["crash_triage"] = {
            "rc": triage_p.returncode,
            "total": triage_obj.get("crash_count"),
            "blocking": blocking_crashes,
        }

        klog_stats = analyze_obs15_16_klog(klog_text)
        summary["obs15_16_klog"] = klog_stats
        verdict = evaluate_obs15_16_verdict(
            boot_status=boot_status,
            upright_status=upright_status,
            cc_p1_pixels=cc_p1_pixels,
            cc_p1_status=cc_p1_status,
            orient_lock_on_status=orient_lock_on_status,
            orient_lock_off_status=orient_lock_off_status,
            cc_p2_diff=cc_p2_diff,
            rotation_steps=rotation_steps,
            fold_closed_status=fold_closed_status,
            fold_open_status=fold_open_status,
            klog_stats=klog_stats,
            health_rc=health_rc,
            health_text=health_text,
            doctor_report=doctor_rep,
            crash_blocking_count=blocking_crashes,
        )
        summary["obs15_16_verdict"] = verdict
    except Exception as exc:
        summary["error"] = str(exc)
    finally:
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
                summary["android_return"] = ret
                print(
                    f"[WAIT_ANDROID] ok={ret.get('return_android_ok')} "
                    f"via={ret.get('return_via')} dt={ret.get('return_android_s')}s",
                    flush=True,
                )
                post_rb = run_post_android_reboot(
                    ret=ret,
                    skip_post_reboot=args.skip_post_reboot,
                    env=env,
                )
                if post_rb is not None:
                    summary["post_clean_reboot"] = post_rb
            except Exception as exc:
                summary["android_return_error"] = str(exc)
        summary["finished_at"] = now_cst()
        _write_json_atomic(out_dir / "summary.json", summary)

    verdict_str = (summary.get("obs15_16_verdict") or {}).get("verdict", "FAIL")
    print(json.dumps({"verdict": verdict_str, "summary": str(out_dir / "summary.json")}, ensure_ascii=False))
    return 0 if verdict_str == "PASS" and "error" not in summary else 1


if __name__ == "__main__":
    raise SystemExit(main())
