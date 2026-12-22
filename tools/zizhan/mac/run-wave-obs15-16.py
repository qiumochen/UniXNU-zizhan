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

# Raw unrotated 2160x1916 ZizhanDebugBridge inner-panel coordinates (1 pt = 2 px):
# Phase 101C Gate #7 calibrates all 4 Control Center pull starts to 20 pt (40 px) from each
# orientation's visual top edge: strictly INSIDE the iPadOS 18 24 pt (48 px) status-bar edge
# hotzone (avoids triggering Spotlight at 32 pt), yet strictly ABOVE the legacy 18.88 pt
# touch.c EDGE_TOP regression threshold (18.88 pt < 20 pt < 24 pt).
#
# Verified against live 22H374 4-orientation captures (battery 99% = visual top-right corner,
# within ~100 pt of the visual right edge; 180 pt falls outside the CC status-bar hotzone):
#   Let (W, H) = (2160, 1916), visual top-right status bar offset = (u_from_right, d_from_top = 40):
#   - wori=1 (0 deg,   fb top=y=0,   right=x=2159): (fb_x, fb_y) = (W - 160, 40) -> (2000, 40) -> (2000, 640), quad="tr" (80 pt from right)
#   - wori=4 (90 CCW,  fb top=x=0,   right=y=0):    (fb_x, fb_y) = (40, 180)     -> (40, 180)  -> (640, 180),  quad="tl" (90 pt from right)
#   - wori=3 (90 CW,   fb top=x=2159,right=y=1915): (fb_x, fb_y) = (W-1-40,H-180)-> (2119,1736)-> (1519,1736), quad="br" (90 pt from right)
#   - wori=2 (180 deg, fb top=y=1915,right=x=0):    (fb_x, fb_y) = (160, H-1-40) -> (160, 1875)-> (160, 1275), quad="bl" (80 pt from right)
WORI4_CC_PULL_SWIPE = (40, 180, 640, 180)
# Measured directly on 22H374 wori=4 scale=2 screenshot (292, 321) -> raw (584, 642).
WORI4_ORIENT_LOCK_TAP = (584, 642)
# Visual swipe UP in wori=4 maps to raw right-to-left swipe across the Control Center panel.
WORI4_CC_PAGE2_SWIPE = (1500, 500, 400, 500)
# Empty blurred backdrop well outside Control Center tiles in wori=4 (raw 2160x1916) to dismiss CC.
WORI4_CC_DISMISS_TAP = (1750, 1500)

# Phase 101E Gate #7 4-orientation Control Center 20 pt (40 px) pull/dismiss spec in raw 2160x1916 px:
CC_4WAY_PULL_SPEC: dict[int, dict[str, Any]] = {
    4: {"pull": (40, 180, 640, 180), "dismiss": (1750, 1500), "quadrant": "tl"},
    1: {"pull": (2000, 40, 2000, 640), "dismiss": (400, 1500), "quadrant": "tr"},
    3: {"pull": (2119, 1736, 1519, 1736), "dismiss": (400, 400), "quadrant": "br"},
    2: {"pull": (160, 1875, 160, 1275), "dismiss": (1750, 400), "quadrant": "bl"},
}
REQUIRED_CC_4WAY_ORIS: tuple[int, ...] = (4, 1, 3, 2)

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
    r"(?:\s+home_ori=(-?\d+))?(?:\s+sb_ori=(-?\d+))?(?:\s+cc_ori=(-?\d+))?"
)
RE_UNBALANCED_CALLS = re.compile(r"Unbalanced calls to begin/end appearance transitions", re.IGNORECASE)
RE_NIL_LAYER_STATE = re.compile(r"trying to set state of nil layer", re.IGNORECASE)
RE_CC_HOOKS = re.compile(r"Zizhan cc18:\s+installed CCUIMainViewController first-pull hooks=(\d+)/4")
RE_CC_PREWARM = re.compile(r"Zizhan cc18:\s+cold-boot prewarm complete")
RE_HID_FLAGS = re.compile(r"Zizhan sensors HID:[^\n]*gyro_invert=(\d+),\s*low_tilt=(\d+)")
RE_BOOT_HEAL_UNLOCKED = re.compile(r"Zizhan scene18:\s+boot orient heal unlocked stale lock_ori=1")
RE_HEALTH_CRASHES = re.compile(r"\bCrashes:\s*(\d+)")
RE_SLPI_ACCEL_OVERRIDE_ON = re.compile(r"ZIZHAN_SLPI:\s+accel override ON\b")
RE_SLPI_ACCEL_OVERRIDE_OFF = re.compile(r"ZIZHAN_SLPI:\s+accel override OFF\b")
RE_SLPI_ACCEL_LIVE = re.compile(
    r"ZIZHAN_SLPI:\s+accel\s+#(\d+)\s+x=(-?\d+)\s+y=(-?\d+)\s+z=(-?\d+)\s+"
    r"rot\((\d+)\)=\((-?\d+),(-?\d+),(-?\d+)\)\s+mm/s2\s+accuracy=(-?\d+)"
)
SLPI_GRAVITY_MM_S2 = 9806.65
SLPI_NORM_G_MIN = 0.85
SLPI_NORM_G_MAX = 1.15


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
            subprocess.run(
                ["sips", "-s", "format", "png", str(img_path), "--out", str(tmp_png)],
                check=True,
                capture_output=True,
                timeout=60,   # a wedged converter must not hang the wave (TimeoutExpired -> the wave's FAIL path)
            )
            return load_rgb_image(tmp_png)
        finally:
            try:
                tmp_png.unlink()
            except OSError:
                pass


def analyze_cc_page1_pixels(img_path: Path, ori: int = 4) -> dict[str, Any]:
    """Quantify white% and blue pixel count inside the Control Center Page 1 ROI for `ori` (1..4).

    In raw unrotated 2160x1916 (or scale=2 1080x958) frames, visual top-right Control Center
    maps to:
      - wori=4: top-left quadrant     [0..w/2, 0..h/2]
      - wori=1: top-right quadrant    [w/2..w, 0..h/2]
      - wori=3: bottom-right quadrant [w/2..w, h/2..h]
      - wori=2: bottom-left quadrant  [0..w/2, h/2..h]
    """
    w, h, data = load_rgb_image(img_path)
    hw, hh = max(1, w // 2), max(1, h // 2)
    if ori == 1:
        x0, y0, x1, y1, quad = hw, 0, w, hh, "tr"
    elif ori == 3:
        x0, y0, x1, y1, quad = hw, hh, w, h, "br"
    elif ori == 2:
        x0, y0, x1, y1, quad = 0, hh, hw, h, "bl"
    else:
        x0, y0, x1, y1, quad = 0, 0, hw, hh, "tl"
    rw, rh = max(1, x1 - x0), max(1, y1 - y0)
    row_stride = w * 3
    total_roi = rw * rh
    white_roi = 0
    blue_roi = 0
    nonblack_roi = 0
    for y in range(y0, y1):
        base = y * row_stride + x0 * 3
        end = y * row_stride + x1 * 3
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
        "ori": ori,
        "quadrant": quad,
        "roi_width": rw,
        "roi_height": rh,
        "white_pixels": white_roi,
        "white_pct": round(white_pct, 3),
        "blue_pixels": blue_roi,
        "nonblack_pct": round(nonblack_pct, 3),
        "page1_visible": white_pct > 3.5 and blue_roi > 400,
    }


def capture_cc_4way_steady(
    *,
    capture_fn: Callable[[], Path],
    analyze_fn: Callable[[Path], dict[str, Any]],
    cc_state: int | None,
    sleep_fn: Callable[[float], None] = time.sleep,
    settle_s: float = 0.4,
) -> tuple[Path, dict[str, Any], bool]:
    """Capture a Control Center 4-way frame with at most one 0.4s steady-frame recapture.

    Strictly preserves `white_pct > 3.5%` and `blue_pixels > 400` thresholds; only recaptures
    once when `cc_state == 2` is already confirmed live but the first snapshot caught a mid-scan
    compositor band. Never recaptures when `cc_state != 2`.
    """
    p = capture_fn()
    px = analyze_fn(p)
    if cc_state == 2 and not px.get("page1_visible"):
        if settle_s > 0.0:
            sleep_fn(settle_s)
        p2 = capture_fn()
        px2 = analyze_fn(p2)
        return p2, px2, True
    return p, px, False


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
    rec: dict[str, int] = {
        "locked": int(m.group(1)),
        "lock_ori": int(m.group(2)),
        "active_ori": int(m.group(3)),
        "cc_state": int(m.group(4)) if m.group(4) is not None else -1,
        "healed": int(m.group(5)) if m.group(5) is not None else 0,
        "fold_flag": int(m.group(6)) if m.group(6) is not None else -1,
    }
    if m.group(7) is not None:
        rec["home_ori"] = int(m.group(7))
    if m.group(8) is not None:
        rec["sb_ori"] = int(m.group(8))
    if m.group(9) is not None:
        rec["cc_ori"] = int(m.group(9))
    return rec


def parse_slpi_live_accel_health(klog_text: str) -> dict[str, Any]:
    """Audit live physical SLPI accelerometer samples outside `accel override ON..OFF` spans.

    Requires at least one live sample with `accuracy == 3` and gravity vector norm in
    `[0.85 g, 1.15 g]` (`SLPI_GRAVITY_MM_S2 = 9806.65 mm/s^2`).
    """
    override_active = False
    live_total = 0
    valid_samples = 0
    max_accuracy = -1
    norms_g: list[float] = []
    last_sample: dict[str, Any] | None = None
    for line in (klog_text or "").splitlines():
        if RE_SLPI_ACCEL_OVERRIDE_ON.search(line):
            override_active = True
            continue
        if RE_SLPI_ACCEL_OVERRIDE_OFF.search(line):
            override_active = False
            continue
        if override_active:
            continue
        m = RE_SLPI_ACCEL_LIVE.search(line)
        if not m:
            continue
        live_total += 1
        rx, ry, rz = int(m.group(2)), int(m.group(3)), int(m.group(4))
        acc = int(m.group(9))
        if acc > max_accuracy:
            max_accuracy = acc
        norm_g = math.sqrt(rx * rx + ry * ry + rz * rz) / SLPI_GRAVITY_MM_S2
        norms_g.append(norm_g)
        last_sample = {
            "seq": int(m.group(1)),
            "raw": [rx, ry, rz],
            "rot": int(m.group(5)),
            "rotated": [int(m.group(6)), int(m.group(7)), int(m.group(8))],
            "accuracy": acc,
            "norm_g": round(norm_g, 4),
        }
        if acc == 3 and SLPI_NORM_G_MIN <= norm_g <= SLPI_NORM_G_MAX:
            valid_samples += 1
    return {
        "ok": valid_samples >= 1,
        "live_samples": live_total,
        "valid_samples": valid_samples,
        "max_accuracy": max_accuracy,
        "min_norm_g": round(min(norms_g), 4) if norms_g else None,
        "max_norm_g": round(max(norms_g), 4) if norms_g else None,
        "last_sample": last_sample,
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
    slpi_live = parse_slpi_live_accel_health(klog_text or "")
    return {
        "unbalanced_calls_count": unbalanced_count,
        "nil_layer_state_count": nil_layer_count,
        "cc_hooks_installed": cc_hooks,
        "cc_prewarm_complete": cc_prewarm_ok,
        "hid_gyro_invert": gyro_invert,
        "hid_low_tilt": low_tilt,
        "boot_heal_unlocked_stale_lock1": boot_heal_unlocked,
        "slpi_live_accel": slpi_live,
    }


def _check_window_tree_consistency(
    status: dict[str, int] | None, expected_ori: int, *, require_cc_ori: bool = False
) -> list[str]:
    """Return mismatch tags if reported home_ori/sb_ori/cc_ori disagrees with expected_ori."""
    if not isinstance(status, dict):
        return []
    errs: list[str] = []
    for key in ("home_ori", "sb_ori"):
        val = status.get(key)
        if val is not None and int(val) > 0 and int(val) != expected_ori:
            errs.append(f"{key}={val}!=expected_{expected_ori}")
    if require_cc_ori:
        cc_val = status.get("cc_ori")
        if cc_val is not None and int(cc_val) > 0 and int(cc_val) != expected_ori:
            errs.append(f"cc_ori={cc_val}!=expected_{expected_ori}")
    return errs


def evaluate_obs15_16_verdict(
    *,
    boot_status: dict[str, int] | None,
    upright_status: dict[str, int] | None,
    cc_p1_pixels: dict[str, Any],
    cc_p1_status: dict[str, int] | None,
    cc_after_dismiss_status: dict[str, int] | None = None,
    orient_lock_on_status: dict[str, int] | None,
    orient_lock_off_status: dict[str, int] | None,
    cc_p2_diff: dict[str, Any],
    rotation_steps: list[dict[str, Any]],
    cc_4way_checks: list[dict[str, Any]] | None = None,
    fold_closed_status: dict[str, int] | None,
    fold_open_status: dict[str, int] | None,
    klog_stats: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    crash_blocking_count: int = 0,
) -> dict[str, Any]:
    """Compute strict anti-false-green quantitative PASS/FAIL verdict for OBS-15 & OBS-16 (Gate #7)."""
    reasons: list[str] = []

    # Gate #7 Redline 1: Cold boot BEFORE any op=accel must natively unlock & land upright wori=4.
    if not boot_status or boot_status.get("locked") != 0:
        reasons.append(f"boot_not_unlocked:{boot_status}")
    if not boot_status or boot_status.get("active_ori") != 4:
        reasons.append(f"boot_native_wori_not_4:{boot_status}")
    for mismatch in _check_window_tree_consistency(boot_status, 4):
        reasons.append(f"boot_window_tree_mismatch:{mismatch}")
    if not upright_status or upright_status.get("active_ori") != 4:
        reasons.append(f"upright_wori_not_4:{upright_status}")

    # Gate #7 Redline 2: CC first-pull pixels + strict cc_state==2 (NO -1 bypass!) + dismiss cc_state==0.
    if not cc_p1_pixels.get("page1_visible"):
        reasons.append(
            f"cc_page1_blank:white_pct={cc_p1_pixels.get('white_pct')},blue={cc_p1_pixels.get('blue_pixels')}"
        )
    if not cc_p1_status or cc_p1_status.get("cc_state") != 2:
        reasons.append(f"cc_state_not_presented:{cc_p1_status.get('cc_state') if cc_p1_status else None}")
    for mismatch in _check_window_tree_consistency(cc_p1_status, 4, require_cc_ori=True):
        reasons.append(f"cc_p1_window_tree_mismatch:{mismatch}")
    if not cc_after_dismiss_status or cc_after_dismiss_status.get("cc_state") != 0:
        reasons.append(
            f"cc_dismiss_state_not_0:{cc_after_dismiss_status.get('cc_state') if cc_after_dismiss_status else None}"
        )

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
    for step in rotation_steps:
        exp_o = int(step.get("expected_ori") or 0)
        if exp_o in (1, 2, 3, 4):
            for mismatch in _check_window_tree_consistency(step, exp_o):
                reasons.append(f"rot_wori{exp_o}_window_tree_mismatch:{mismatch}")

    # Gate #7 Redline 3: 4-way [4, 1, 3, 2] 32-pt edge Control Center pull + dismiss verification.
    seen_4way: dict[int, dict[str, Any]] = {}
    for item in cc_4way_checks or []:
        if isinstance(item, dict) and item.get("ori") in REQUIRED_CC_4WAY_ORIS:
            seen_4way[int(item["ori"])] = item
    for req_ori in REQUIRED_CC_4WAY_ORIS:
        entry = seen_4way.get(req_ori)
        if entry is None:
            reasons.append(f"cc_4way_missing_ori:{req_ori}")
            continue
        px = entry.get("pixels") if isinstance(entry.get("pixels"), dict) else {}
        pull_st = entry.get("pull_status") if isinstance(entry.get("pull_status"), dict) else {}
        dis_st = entry.get("dismiss_status") if isinstance(entry.get("dismiss_status"), dict) else {}
        if not px.get("page1_visible"):
            reasons.append(f"cc_4way_wori{req_ori}_page1_blank:{px.get('white_pct')}/{px.get('blue_pixels')}")
        if pull_st.get("active_ori") != req_ori or pull_st.get("cc_state") != 2:
            reasons.append(
                f"cc_4way_wori{req_ori}_pull_state_failed:active={pull_st.get('active_ori')},cc={pull_st.get('cc_state')}"
            )
        for mismatch in _check_window_tree_consistency(pull_st, req_ori, require_cc_ori=True):
            reasons.append(f"cc_4way_wori{req_ori}_window_tree_mismatch:{mismatch}")
        if dis_st.get("cc_state") != 0:
            reasons.append(f"cc_4way_wori{req_ori}_dismiss_state_not_0:{dis_st.get('cc_state')}")

    if not fold_closed_status or fold_closed_status.get("locked") != 1 or fold_closed_status.get("fold_flag") != 1:
        reasons.append(f"fold_closed_flag_failed:{fold_closed_status}")
    if not fold_open_status or fold_open_status.get("locked") != 0 or fold_open_status.get("fold_flag") != 0:
        reasons.append(f"fold_open_unlock_failed:{fold_open_status}")

    # Gate #7 Redline 2 & 5: strict hooks==4, prewarm==True, live SLPI norm in [0.85g, 1.15g] & accuracy==3.
    if int(klog_stats.get("unbalanced_calls_count") or 0) != 0:
        reasons.append(f"unbalanced_calls={klog_stats.get('unbalanced_calls_count')}")
    if int(klog_stats.get("cc_hooks_installed") or 0) != 4:
        reasons.append(f"cc_hooks_incomplete={klog_stats.get('cc_hooks_installed')}")
    if not bool(klog_stats.get("cc_prewarm_complete")):
        reasons.append("cc_prewarm_not_complete")
    if int(klog_stats.get("hid_gyro_invert", -1)) != 0 or int(klog_stats.get("hid_low_tilt", -1)) != 1:
        reasons.append(
            f"hid_flags_unexpected:gyro_invert={klog_stats.get('hid_gyro_invert')},low_tilt={klog_stats.get('hid_low_tilt')}"
        )
    slpi_live = klog_stats.get("slpi_live_accel")
    if not isinstance(slpi_live, dict) or not slpi_live.get("ok"):
        reasons.append(f"slpi_live_accel_unhealthy:{slpi_live}")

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
        "cc_4way_passed_oris": [o for o in REQUIRED_CC_4WAY_ORIS if o in seen_4way and not any(f"cc_4way_wori{o}_" in r for r in reasons)],
    }


def _default_run_cmd(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=timeout)


class IncrementalKlogCollector:
    """Lossless incremental klog stitcher using debugd `X-Zizhan-Next-Seq` cursors with bounded retries.

    Eliminates repeated full `log --since 0` re-transfers (>1.2 MiB per query) while preserving
    a complete, un-wrapped `klog-obs15-16.txt` for `klog-doctor`, `crash-triage`, and Gate #7 audit.
    """

    def __init__(
        self,
        fetch_chunk_fn: Callable[[int, int], tuple[bytes, int, int, int]],
        *,
        max_chunk_bytes: int = 65536,
        max_retries: int = 3,
        retry_sleep_s: float = 0.4,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._fetch_chunk = fetch_chunk_fn
        self._max_chunk_bytes = max_chunk_bytes
        self._max_retries = max(0, int(max_retries))
        self._retry_sleep_s = max(0.0, float(retry_sleep_s))
        self._sleep = sleep_fn
        self.next_seq: int = 0
        self.total_seq: int = 0
        self.dropped_total: int = 0
        self.pulls: int = 0
        self.retries_total: int = 0
        self._buf = bytearray()

    def _fetch_with_retry(self, since: int) -> tuple[bytes, int, int, int]:
        attempt = 0
        while True:
            try:
                return self._fetch_chunk(since, self._max_chunk_bytes)
            except Exception:
                if attempt >= self._max_retries:
                    raise
                attempt += 1
                self.retries_total += 1
                if self._retry_sleep_s > 0.0:
                    self._sleep(self._retry_sleep_s)

    def pull(self, *, max_chunks: int = 128) -> int:
        """Pull all unread console bytes starting from `self.next_seq`."""
        self.pulls += 1
        added = 0
        for _ in range(max_chunks):
            raw, nseq, tseq, dropped = self._fetch_with_retry(self.next_seq)
            if dropped > 0:
                self.dropped_total += dropped
            if raw:
                self._buf.extend(raw)
                added += len(raw)
            self.total_seq = max(self.total_seq, tseq)
            if nseq <= self.next_seq:
                break
            self.next_seq = nseq
            if nseq >= tseq:
                break
        return added

    def full_bytes(self) -> bytes:
        return bytes(self._buf)

    def full_text(self) -> str:
        return bytes(self._buf).decode("latin-1", errors="replace")

    def stats(self) -> dict[str, Any]:
        return {
            "total_bytes": len(self._buf),
            "next_seq": self.next_seq,
            "total_seq": self.total_seq,
            "pulls": self.pulls,
            "dropped_total": self.dropped_total,
            "retries_total": self.retries_total,
        }


def poll_cc_state_settled(
    query_fn: Callable[[], dict[str, int] | None],
    *,
    max_attempts: int = 6,
    poll_wait_s: float = 0.6,
    sleep_fn: Callable[[float], Any] = time.sleep,
) -> tuple[dict[str, int] | None, int]:
    """Bounded poll while Control Center is in transient cc_state==1 (Presenting).

    Stops immediately on cc_state==2 (Presented), cc_state==0 (Dismissed), or any non-1 state.
    Never relaxes the strict verdict requirement that cc_state must settle to 2.
    Returns `(latest_status, settle_polls)` where `settle_polls` counts extra polls after the first.
    """
    attempts = max(1, int(max_attempts))
    st = query_fn()
    settle_polls = 0
    while (
        settle_polls < (attempts - 1)
        and isinstance(st, dict)
        and st.get("cc_state") == 1
    ):
        sleep_fn(poll_wait_s)
        st = query_fn()
        settle_polls += 1
    return st, settle_polls


def _resolve_boot_via_default(env: dict[str, str] | None = None) -> str:
    environ = os.environ if env is None else env
    raw = str(environ.get("ZIZHAN_BOOT_VIA") or "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/phase86-v62-obs15-16-silent/pong-xnu-initial.img"
    default_out = src / "work/ipa-compat-1210/wave-phase86-v62-obs15-16"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img))
    ap.add_argument("--out", default=str(default_out))
    ap.add_argument("--stock-boot", default=str(default_stock))
    ap.add_argument(
        "--boot-via",
        choices=("usb-attach", "boot-sh", "esp-boot"),
        default=_resolve_boot_via_default(),
        help="Boot transport: usb-attach (default), boot-sh, or esp-boot (zero-ABL, also via ZIZHAN_BOOT_VIA=esp-boot)",
    )
    ap.add_argument(
        "--return-via",
        choices=("fastboot", "reboot-android"),
        default=None,
        help="Android return transport (defaults to reboot-android under esp-boot or ZIZHAN_RETURN_VIA)",
    )
    ap.add_argument("--expected-phys-offset", type=int, default=None)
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
    return ap


def main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] | None = None,
    discover_fn: Callable[[float], str] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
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
    os.environ["PATH"] = env["PATH"]

    active_run_cmd = run_cmd_fn or _default_run_cmd
    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(args.boot_via, args.return_via, env=env)
    daily_boot_via = "esp-boot" if args.boot_via == "esp-boot" else "boot-sh"

    ok_img, why_img = verify_silent_image(img)
    ok_sha, why_sha, img_sha256 = verify_image_sha256_prefix(img, args.expected_sha256_prefix)
    if args.dry_run:
        if not ok_img:
            raise SystemExit(f"silent image gate failed: {why_img}")
        if not ok_sha:
            raise SystemExit(f"image sha256 gate failed: {why_sha}")
        pf = active_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "smoke",
                "--require-silent-bootargs",
                "--boot-via",
                daily_boot_via,
                "--return-via",
                effective_return_via,
                "--image",
                str(img),
                "--dry-run",
            ],
            env=env,
            timeout=30,
        )
        if int(getattr(pf, "returncode", 1)) != 0:
            raise SystemExit(
                f"preflight failed rc={getattr(pf, 'returncode', 1)}: "
                f"{getattr(pf, 'stdout', '')}\n{getattr(pf, 'stderr', '')}"
            )
        if args.boot_via == "esp-boot":
            ep = active_run_cmd(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools/zizhan/mac/esp-boot.py"),
                    "preflight",
                    "--image",
                    str(img),
                ],
                env=env,
                timeout=30,
            )
            if int(getattr(ep, "returncode", 1)) != 0:
                raise SystemExit(
                    f"esp-boot preflight failed rc={getattr(ep, 'returncode', 1)}: "
                    f"{getattr(ep, 'stdout', '')}\n{getattr(ep, 'stderr', '')}"
                )
        print(
            f"DRY_RUN OK: phase86-obs15-16 boot_via={args.boot_via} return_via={effective_return_via} "
            f"image={img.name} sha256={img_sha256[:12]} out={out_dir}"
        )
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "started_at": now_cst(),
        "img": str(img),
        "img_sha256": img_sha256,
        "out": str(out_dir),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
    }
    zctl_mod = _load_sibling_module("zctl.py")
    booted_ios = False
    host: str | None = None

    def _zctl(h: str, *zargs: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/zctl.py")]
        if h:
            cmd += ["--host", h]
        cmd += list(zargs)
        return active_run_cmd(cmd, env=env, timeout=timeout)

    def _default_discover(deadline_s: float = 130.0) -> str:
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
        if not ok_img:
            raise RuntimeError(f"silent image gate failed: {why_img}")
        if not ok_sha:
            raise RuntimeError(f"image sha256 gate failed: {why_sha}")
        if effective_return_via != "reboot-android" and args.boot_via != "esp-boot" and not stock_boot.is_file():
            raise RuntimeError(f"missing stock boot: {stock_boot}")

        pf = active_run_cmd(
            [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "smoke",
                "--require-silent-bootargs",
                "--boot-via",
                daily_boot_via,
                "--return-via",
                effective_return_via,
                "--image",
                str(img),
                "--dry-run",
            ],
            env=env,
            timeout=30,
        )
        summary["preflight_rc"] = int(getattr(pf, "returncode", 1))
        if summary["preflight_rc"] != 0:
            raise RuntimeError(
                f"preflight FAILED rc={summary['preflight_rc']}: "
                f"{((getattr(pf, 'stdout', '') or '') + (getattr(pf, 'stderr', '') or ''))[-400:]}"
            )

        if args.already_in_fastboot and args.boot_via != "esp-boot":
            fbd = active_run_cmd(["fastboot", "devices"], env=env, timeout=15)
            summary["fastboot_devices_pre"] = (
                (getattr(fbd, "stdout", "") or "") + (getattr(fbd, "stderr", "") or "")
            ).strip()
            if "fastboot" not in (getattr(fbd, "stdout", "") or ""):
                raise RuntimeError(
                    f"--already-in-fastboot requested but no fastboot device found: {getattr(fbd, 'stdout', '')!r}"
                )
        else:
            # Cooldown & thermal gate via read-only LAN :8090 BEFORE touching ADB/USB
            st_p = active_run_cmd(
                [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
                env=env,
                timeout=20,
            )
            if int(getattr(st_p, "returncode", 1)) != 0:
                raise RuntimeError(
                    f"lan-rescue status failed rc={getattr(st_p, 'returncode', 1)}: {getattr(st_p, 'stderr', '')}"
                )
            lan_st = json.loads(getattr(st_p, "stdout", "{}") or "{}").get("status") or {}
            uptime_s = int(lan_st.get("uptime_s") or 0)
            batt_c = float(lan_st.get("batt_temp_dc") or 0) / 10.0
            summary["pre_android_status"] = lan_st
            if args.boot_via == "esp-boot":
                summary["cooldown_skipped_for_esp_boot"] = True
            elif uptime_s < args.min_cooldown_s:
                raise RuntimeError(f"cooldown gate failed: uptime_s={uptime_s} < {args.min_cooldown_s}")
            if batt_c > args.max_batt_temp_c:
                raise RuntimeError(f"thermal gate failed: batt_c={batt_c:.1f} > {args.max_batt_temp_c:.1f}")

            if args.boot_via != "esp-boot":
                # Remember front USB-C port & verify preflight-host
                active_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=20)
                ph_p = active_run_cmd(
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
                ph_out = getattr(ph_p, "stdout", "") or ""
                ph_obj = json.loads(ph_out) if ph_out.strip().startswith("{") else {}
                summary["preflight_host"] = ph_obj
                usb_cd = ph_obj.get("usb_cooldown") if isinstance(ph_obj.get("usb_cooldown"), dict) else {}
                if not usb_cd.get("safe_for_fastboot_without_replug"):
                    raise RuntimeError(f"preflight-host blocked fastboot: {usb_cd or ph_obj}")

        if args.boot_via == "esp-boot":
            eb = daily_mod.boot_via_esp_boot(
                img,
                out_dir,
                env=env,
                run_cmd_fn=active_run_cmd,
                timeout_s=420.0,
                expected_phys_offset=args.expected_phys_offset,
            )
            summary["esp_boot_rc"] = eb["rc"]
            summary["esp_boot_dir"] = eb["esp_boot_dir"]
            summary["esp_boot_out"] = eb["out"]
            if not eb["ok"]:
                raise RuntimeError(f"esp-boot.py boot FAILED rc={eb['rc']}: {eb['out'][-300:]}")
            booted_ios = True
            if eb.get("debugd_host"):
                host = str(eb["debugd_host"])
            print("[esp-boot]", eb["rc"], eb["esp_boot_dir"], flush=True)
        elif args.boot_via == "boot-sh":
            b_res = active_run_cmd(
                ["bash", str(REPO_ROOT / "tools/zizhan/mac/boot.sh"), str(img)],
                env=env,
                timeout=240,
            )
            summary["boot_sh_rc"] = int(getattr(b_res, "returncode", 1))
            summary["boot_sh_out"] = (
                (getattr(b_res, "stdout", "") or "") + (getattr(b_res, "stderr", "") or "")
            ).strip()[-800:]
            if summary["boot_sh_rc"] != 0:
                raise RuntimeError(f"boot.sh FAILED rc={summary['boot_sh_rc']}: {summary['boot_sh_out']}")
            booted_ios = True
        else:
            if not args.already_in_fastboot:
                # Enter fastboot via canonical usb-attach.py (single attempt, zero blind retry on NO_FASTBOOT)
                att_p = active_run_cmd(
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
                summary["usb_attach_rc"] = int(getattr(att_p, "returncode", 1))
                summary["usb_attach_out"] = (
                    (getattr(att_p, "stdout", "") or "") + (getattr(att_p, "stderr", "") or "")
                ).strip()[-1500:]
                print("[usb-attach]", summary["usb_attach_rc"], summary["usb_attach_out"], flush=True)
                if summary["usb_attach_rc"] != 0:
                    raise RuntimeError(f"usb-attach FAILED rc={summary['usb_attach_rc']} (hard-stop zero blind retry)")

            fb_p = active_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45)
            summary["fastboot_boot"] = (
                (getattr(fb_p, "stdout", "") or "") + (getattr(fb_p, "stderr", "") or "")
            ).strip()
            if int(getattr(fb_p, "returncode", 1)) != 0:
                raise RuntimeError(
                    f"fastboot boot FAILED rc={getattr(fb_p, 'returncode', 1)}: {summary['fastboot_boot']}"
                )
            booted_ios = True
            print("[fastboot boot]", summary["fastboot_boot"], flush=True)

        if not host:
            host = active_discover(130.0)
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

        def _fetch_klog_chunk(since: int, max_bytes: int) -> tuple[bytes, int, int, int]:
            _, hdrs, raw = cli.request("GET", "/api/klog", {"since": since, "zone": 0, "max": max_bytes})
            low_hdrs = {str(k).lower(): v for k, v in (hdrs or {}).items()}
            try:
                nseq = int(low_hdrs.get("x-zizhan-next-seq", since))
            except (TypeError, ValueError):
                nseq = since + len(raw)
            try:
                tseq = int(low_hdrs.get("x-zizhan-total-seq", nseq))
            except (TypeError, ValueError):
                tseq = nseq
            dropped = 1 if str(low_hdrs.get("x-zizhan-dropped", "0")) == "1" else 0
            return raw, nseq, tseq, dropped

        klog_collector = IncrementalKlogCollector(
            _fetch_klog_chunk,
            max_chunk_bytes=65536,
            max_retries=3,
            retry_sleep_s=0.4,
        )

        def _query_orient_status(wait_s: float = 0.8) -> dict[str, int] | None:
            _req("POST", "/api/open", {"target": "orient-status"})
            time.sleep(wait_s)
            klog_collector.pull()
            return parse_last_orient_status(klog_collector.full_text())

        # Extend WDT & wait for SpringBoard + cover_orient_lock_watch(6s) + CC prewarm(8.5s) + SLPI ready
        _req("POST", "/api/keepalive", {"seconds": 360})
        _req("POST", "/api/open", {"target": "wake"})
        time.sleep(12.0)

        klog_collector.pull()
        (out_dir / "klog-boot-early.txt").write_bytes(klog_collector.full_bytes())

        boot_status = _query_orient_status(1.0)
        summary["boot_orient_status"] = boot_status

        # Gate #7 anti-false-green: NEVER paper over a sideways cold boot (active_ori != 4)
        # by injecting op=accel before the first Control Center pull! Record the native state verbatim.
        upright_status = boot_status
        summary["upright_orient_status"] = upright_status
        _cap("01-home-upright-wori4.png")

        # === OBS-16: Cold-boot VERY FIRST Control Center pull (20 pt = 40 px status-bar edge start) ===
        x0, y0, x1, y1 = WORI4_CC_PULL_SWIPE
        _req(
            "POST",
            "/api/input",
            {"op": "swipe", "panel": "inner", "x0": x0, "y0": y0, "x1": x1, "y1": y1, "ms": 260, "steps": 14},
        )
        time.sleep(1.5)
        cc_p1_status, cc_p1_settle_polls = poll_cc_state_settled(
            lambda: _query_orient_status(0.8),
            max_attempts=6,
            poll_wait_s=0.6,
        )
        p_cc1 = _cap("02-cc-first-pull-p1.png")
        cc_p1_pixels = analyze_cc_page1_pixels(p_cc1, ori=4)
        summary["cc_first_pull_p1_pixels"] = cc_p1_pixels
        summary["cc_first_pull_p1_status"] = cc_p1_status
        summary["cc_first_pull_settle_polls"] = cc_p1_settle_polls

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
        cc_after_dismiss_status = _query_orient_status(0.8)
        summary["cc_after_dismiss_status"] = cc_after_dismiss_status

        # === OBS-15 & OBS-16 Gate #7: 25-deg 4-way rotation tour (4 -> 1 -> 3 -> 2 -> 4)
        #     + 32 pt (64 px) edge Control Center pull & dismiss verification in all 4 orientations ===
        rotation_steps: list[dict[str, Any]] = []
        cc_4way_checks: list[dict[str, Any]] = []
        cc_4way_done: set[int] = set()
        for idx, (label, ax, ay, az, exp_ori) in enumerate(ROTATION_25DEG_SEQUENCE, start=1):
            _req("POST", "/api/input", {"op": "accel", "x": ax, "y": ay, "z": az})
            time.sleep(2.5)
            st_r = _query_orient_status(0.8)
            shot_name = f"06-rot-{idx:02d}-{label}-wori{exp_ori}.png"
            _cap(shot_name)
            step_rec: dict[str, Any] = {
                "index": idx,
                "label": label,
                "raw_accel": [ax, ay, az],
                "expected_ori": exp_ori,
                "actual_ori": st_r.get("active_ori") if st_r else -1,
                "locked": st_r.get("locked") if st_r else -1,
                "shot": shot_name,
            }
            if st_r:
                for wk in ("home_ori", "sb_ori", "cc_ori"):
                    if wk in st_r:
                        step_rec[wk] = st_r[wk]
            rotation_steps.append(step_rec)

            # Once per distinct orientation (4, 1, 3, 2), verify 20 pt (40 px) edge CC pull + dismiss
            if exp_ori in CC_4WAY_PULL_SPEC and exp_ori not in cc_4way_done:
                cc_4way_done.add(exp_ori)
                spec_4 = CC_4WAY_PULL_SPEC[exp_ori]
                px0, py0, px1, py1 = spec_4["pull"]
                _req(
                    "POST",
                    "/api/input",
                    {"op": "swipe", "panel": "inner", "x0": px0, "y0": py0, "x1": px1, "y1": py1, "ms": 260, "steps": 14},
                )
                time.sleep(1.5)
                cc_shot_name = f"06-rot-{idx:02d}-cc-pull-wori{exp_ori}.png"
                st_pull4, pull4_settle_polls = poll_cc_state_settled(
                    lambda: _query_orient_status(0.8),
                    max_attempts=6,
                    poll_wait_s=0.6,
                )
                _, px_4, recapture_used = capture_cc_4way_steady(
                    capture_fn=lambda nm=cc_shot_name: _cap(nm),
                    analyze_fn=lambda p, o=exp_ori: analyze_cc_page1_pixels(p, ori=o),
                    cc_state=st_pull4.get("cc_state") if st_pull4 else None,
                    sleep_fn=time.sleep,
                    settle_s=0.4,
                )
                dx4, dy4 = spec_4["dismiss"]
                _req("POST", "/api/input", {"op": "tap", "panel": "inner", "x": dx4, "y": dy4, "ms": 60})
                time.sleep(1.5)
                st_dis4 = _query_orient_status(0.8)
                cc_4way_checks.append(
                    {
                        "ori": exp_ori,
                        "quadrant": spec_4["quadrant"],
                        "pull_swipe_px": list(spec_4["pull"]),
                        "dismiss_tap_px": list(spec_4["dismiss"]),
                        "shot": cc_shot_name,
                        "settle_polls": pull4_settle_polls,
                        "recapture_used": recapture_used,
                        "pixels": px_4,
                        "pull_status": st_pull4,
                        "dismiss_status": st_dis4,
                    }
                )
        summary["rotation_25deg_steps"] = rotation_steps
        summary["cc_4way_checks"] = cc_4way_checks
        _req("POST", "/api/input", {"op": "accel", "state": "auto"})
        time.sleep(2.0)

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

        klog_collector.pull()
        klog_bytes = klog_collector.full_bytes()
        klog_text = klog_collector.full_text()
        klog_path = out_dir / "klog-obs15-16.txt"
        klog_path.write_bytes(klog_bytes)
        summary["klog_bytes"] = len(klog_bytes)
        summary["klog_collector"] = klog_collector.stats()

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
        triage_p = active_run_cmd(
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
            cc_after_dismiss_status=cc_after_dismiss_status,
            orient_lock_on_status=orient_lock_on_status,
            orient_lock_off_status=orient_lock_off_status,
            cc_p2_diff=cc_p2_diff,
            rotation_steps=rotation_steps,
            cc_4way_checks=cc_4way_checks,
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
        if "klog_collector" in locals() and not (out_dir / "klog-obs15-16.txt").is_file():
            try:
                partial_bytes = klog_collector.full_bytes()
                if partial_bytes:
                    (out_dir / "klog-obs15-16.txt").write_bytes(partial_bytes)
                    summary.setdefault("klog_bytes", len(partial_bytes))
                    summary.setdefault("klog_collector", klog_collector.stats())
            except Exception:
                pass
        if booted_ios:
            klog_file = out_dir / "klog-obs15-16.txt"
            health_file = out_dir / "health-pre-return.txt"
            try:
                if return_android_fn is not None:
                    ret = return_android_fn(src_root=src, stock_boot=stock_boot, host=host, env=env)
                elif args.boot_via == "esp-boot" or effective_return_via == "reboot-android":
                    print("[return] Returning to stock Android via esp-boot return-android (zero-ABL)...", flush=True)
                    ret = daily_mod.return_to_android_via_esp_boot(
                        out_dir,
                        host=host,
                        env=env,
                        run_cmd_fn=active_run_cmd,
                        klog_backup_path=klog_file,
                        health_backup_path=None if summary.get("health") else health_file,
                    )
                else:
                    if not klog_file.is_file() or klog_file.stat().st_size == 0:
                        summary["pre_return_klog"] = daily_mod.save_debugd_klog_snapshot(
                            host, klog_file, env=env, run_cmd_fn=active_run_cmd
                        )
                    if not summary.get("health") and (not health_file.is_file() or health_file.stat().st_size == 0):
                        summary["pre_return_health"] = daily_mod.save_debugd_health_snapshot(
                            host, health_file, env=env, run_cmd_fn=active_run_cmd
                        )
                    print("[return] Returning to fastboot -> stock Android (pure-RAM boot_b.stock.img)...", flush=True)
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
                if args.boot_via != "esp-boot" and effective_return_via != "reboot-android":
                    post_rb = run_post_android_reboot(
                        ret=ret,
                        skip_post_reboot=args.skip_post_reboot,
                        env=env,
                        run_cmd_fn=active_run_cmd,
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
