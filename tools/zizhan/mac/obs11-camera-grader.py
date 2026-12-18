#!/usr/bin/env python3
"""OBS-11 bright-scene camera clarity, color, and latency verdict grader.

Separates 'dark-scene hardware stream PASS' from 'bright-scene daily-usable PASS'
so the next daytime IMX766 RAW10_XL Metal SoftISP wave outputs an objective verdict.

Checks:
  1. Hardware & stream integrity: IMX766 C-PHY LOCKED (ife0=1, bus0=0x0), OPEN PASS
     on req_pos=1 hw_pos=1 with zero fallback to OV13B10, clean SMMU/rails teardown,
     and 0 crashes.
  2. RAW10_XL & latency: raw10_mode=2 (when present), ZIZHAN_CAM_ISP raw10=1 on hw=1,
     settled isp_us < 20000 us (and userland METAL_ISP metal_us < 20000 us if logged).
  3. Bright-scene illumination & AE stability: settled luma8 in [35, 225], mean10 in
     [96, 920], raw green channel < 960 (no ADC saturation collapse).
  4. AWB green-cast immunity: settled awb R/B gains (Q8) inside realistic CMOS
     Planckian bounds (r_q8 >= 280, b_q8 >= 260, both in [244, 832], hyperbola
     product ratio in [0.58, 1.55] of IMX766 D50 prior 500x440/256).
  5. Rendered image clarity & color balance (from summary sharpness dict or PNG via
     ffmpeg/ffprobe): luma_mean in [35, 230], lap_var >= 60.0, grad_l1 >= 6.0,
     and no severe rendered green cast or clipped-white blowout.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any


def _parse_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


# Objective OBS-11 bright-scene thresholds
MAX_ISP_US = 20_000
MAX_METAL_US = 20_000
MIN_BRIGHT_LUMA8 = 35
MAX_BRIGHT_LUMA8 = 225
MIN_BRIGHT_MEAN10 = 96
MAX_BRIGHT_MEAN10 = 920
MAX_RAW_GREEN_UNSAT = 960

AWB_MIN_R_Q8 = 280
AWB_MIN_B_Q8 = 260
AWB_LOCUS_LO_Q8 = 244
AWB_LOCUS_HI_Q8 = 832
IMX766_PRIOR_PROD_Q8 = (500 * 440) / 256.0  # 859.375
AWB_PROD_RATIO_MIN = 0.58
AWB_PROD_RATIO_MAX = 1.55

MIN_SHOT_LUMA = 35.0
MAX_SHOT_LUMA = 230.0
MIN_SHOT_LAP_VAR = 60.0
MIN_SHOT_GRAD_L1 = 6.0
MAX_SHOT_GREEN_OVER_R = 1.32
MAX_SHOT_GREEN_OVER_B = 1.45
MAX_SHOT_CLIPPED_WHITE = 0.35

RE_IMX766_LOCK = re.compile(
    r"IMX766 C-PHY LOCKED\s+ife0=(\d+)\s+ci=(\d+)\s+res=(\d+)x(\d+).*?bd=(0x[0-9a-fA-F]+)\s+bus0=(0x[0-9a-fA-F]+)(?:\s+wm24=(0x[0-9a-fA-F]+))?"
)
RE_OPEN_PASS = re.compile(
    r"ZIZHAN_CAM_STREAM:\s+OPEN PASS\s+req_pos=(\d+)\s+hw_pos=(\d+)\s+res=(\d+)x(\d+)->(\d+)x(\d+)"
)
RE_CLOSED = re.compile(
    r"ZIZHAN_CAM_STREAM:\s+CLOSED\s+want_pos=(\d+)\s+hw_pos=(\d+)\s+frames=(\d+)\s+loops=(\d+)\s+rails_off=(\d+)"
)
RE_AF_LOCKED = re.compile(
    r"ZIZHAN_CAM_AF:\s+LOCKED\s+dac=(\d+)\s+sharpness=(\d+)\s+min_sharpness=(\d+)\s+discarded=(\d+)"
)
RE_RAW10_MODE = re.compile(r"ZIZHAN_CAM_STREAM:\s+raw10_mode=(\d+)")
RE_CAM_ISP = re.compile(
    r"ZIZHAN_CAM_ISP:\s+req=(\d+)\s+hw=(\d+)\s+raw10=(\d+)\s+isp_us=(\d+)\s+"
    r"raw_rgb=(\d+)/(\d+)/(\d+)\s+mean10=(\d+)\s+luma8=(\d+)\s+"
    r"exp=(\d+)\s+gain_q8=(\d+)\s+awb=(\d+)/(\d+)\s+dgain_q8=(\d+)"
)
RE_METAL_ISP_READY_LINE = re.compile(r"METAL_ISP\s+READY\s+([^\r\n]+)")
RE_METAL_ISP = re.compile(
    r"METAL_ISP\s+frame#(\d+)\s+metal_us=(\d+)\s+post=(\d+).*?awb=(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)"
)
RE_METAL_CPU_FALLBACK = re.compile(r"METAL_ISP[^\r\n]*CPU fallback")
RE_PHOTO_EXIF = re.compile(
    r"PHOTO_EXIF\s+ori=(\d+)(?:\s+pos=(\d+))?\s+lid=(\d+)\s+win_ori=(-?\d+)(?:\s+bytes=(\d+))?"
)
RE_AUDIO_RETRY = re.compile(
    r"ZIZHAN_AUDIO_SESSION:\s+(\S+)\s+retry_activate2?\b[^\r\n]*->\s*ok=(\d+)"
)
RE_SMMU_TEARDOWN = re.compile(r"ZIZHAN_CAM_CAP:\s+SMMU teardown.*?disabled=(\d+)")
RE_CRASH_COUNT = re.compile(r"\b(?:Crashes|crashes)\s*[:=]\s*(\d+)")
RE_IMX766_FALLBACK = re.compile(r"IMX766 CSIPHY0[^\r\n]*fallback to OV13B10")
RE_HEALTH_PASS = re.compile(r"(?:^|[\s(])(?:verdict\s*=\s*PASS|Verdict:\s*PASS)(?=$|[\s),;])")
RE_HEALTH_FAIL = re.compile(r"(?:^|[\s(])(?:verdict\s*=\s*FAIL|Verdict:\s*FAIL)(?=$|[\s),;])")

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MIN_IMAGE_DIM = 16


def parse_camera_klog(klog_text: str, userland_log: str = "", health_text: str = "") -> dict[str, Any]:
    """Parse kernel and optional userland/health logs into structured camera telemetry."""
    locks = []
    for m in RE_IMX766_LOCK.finditer(klog_text):
        locks.append({
            "ife0": int(m.group(1)),
            "ci": int(m.group(2)),
            "w": int(m.group(3)),
            "h": int(m.group(4)),
            "bd": int(m.group(5), 16),
            "bus0": int(m.group(6), 16),
            "wm24": int(m.group(7), 16) if m.group(7) else None,
        })

    opens = []
    for m in RE_OPEN_PASS.finditer(klog_text):
        opens.append({
            "req_pos": int(m.group(1)),
            "hw_pos": int(m.group(2)),
            "raw_w": int(m.group(3)),
            "raw_h": int(m.group(4)),
            "out_w": int(m.group(5)),
            "out_h": int(m.group(6)),
        })

    closes = []
    for m in RE_CLOSED.finditer(klog_text):
        closes.append({
            "want_pos": int(m.group(1)),
            "hw_pos": int(m.group(2)),
            "frames": int(m.group(3)),
            "loops": int(m.group(4)),
            "rails_off": int(m.group(5)),
        })

    af_locks = []
    for m in RE_AF_LOCKED.finditer(klog_text):
        af_locks.append({
            "dac": int(m.group(1)),
            "sharpness": int(m.group(2)),
            "min_sharpness": int(m.group(3)),
            "discarded": int(m.group(4)),
        })

    raw10_modes = [int(m.group(1)) for m in RE_RAW10_MODE.finditer(klog_text)]

    isp_samples = []
    for m in RE_CAM_ISP.finditer(klog_text):
        isp_samples.append({
            "req": int(m.group(1)),
            "hw": int(m.group(2)),
            "raw10": int(m.group(3)),
            "isp_us": int(m.group(4)),
            "raw_r": int(m.group(5)),
            "raw_g": int(m.group(6)),
            "raw_b": int(m.group(7)),
            "mean10": int(m.group(8)),
            "luma8": int(m.group(9)),
            "exp": int(m.group(10)),
            "gain_q8": int(m.group(11)),
            "awb_r_q8": int(m.group(12)),
            "awb_b_q8": int(m.group(13)),
            "dgain_q8": int(m.group(14)),
        })

    combined_ul = userland_log + "\n" + klog_text
    metal_ready = []
    for m in RE_METAL_ISP_READY_LINE.finditer(combined_ul):
        rest = m.group(1)
        m_out = re.search(r"\bout=(\d+)x(\d+)\b", rest)
        m_post = re.search(r"\bpost=(\d+)\b", rest)
        if not (m_out and m_post):
            continue
        m_dev = re.search(r"\bdev=(.+?)(?=\s+(?:out|post|mode|warmup_us)=|$)", rest)
        m_mode = re.search(r"\bmode=([a-z0-9_]+)\b", rest)
        m_warm = re.search(r"\bwarmup_us=(\d+)\b", rest)
        metal_ready.append({
            "dev": m_dev.group(1).strip() if m_dev else "?",
            "out_w": int(m_out.group(1)),
            "out_h": int(m_out.group(2)),
            "post": int(m_post.group(1)),
            "mode": m_mode.group(1) if m_mode else "legacy",
            "warmup_us": int(m_warm.group(1)) if m_warm else None,
        })

    metal_samples = []
    for m in RE_METAL_ISP.finditer(combined_ul):
        metal_samples.append({
            "frame": int(m.group(1)),
            "metal_us": int(m.group(2)),
            "post": int(m.group(3)),
            "awb_r": float(m.group(4)),
            "awb_b": float(m.group(5)),
        })
    metal_cpu_fallback_hits = len(RE_METAL_CPU_FALLBACK.findall(combined_ul))

    photo_exif_events = []
    for m in RE_PHOTO_EXIF.finditer(combined_ul):
        photo_exif_events.append({
            "ori": int(m.group(1)),
            "pos": int(m.group(2)) if m.group(2) is not None else None,
            "lid": int(m.group(3)),
            "win_ori": int(m.group(4)),
            "bytes": int(m.group(5)) if m.group(5) is not None else None,
        })

    audio_retry_events = []
    for m in RE_AUDIO_RETRY.finditer(combined_ul):
        audio_retry_events.append({
            "proc": m.group(1),
            "ok": int(m.group(2)),
        })

    smmu_teardowns = [int(m.group(1)) for m in RE_SMMU_TEARDOWN.finditer(klog_text)]
    imx766_fallback_hits = RE_IMX766_FALLBACK.findall(klog_text)
    imx766_fallback = bool(imx766_fallback_hits)

    crashes = None
    if health_text:
        crash_matches = [int(m.group(1)) for m in RE_CRASH_COUNT.finditer(health_text)]
        if crash_matches:
            crashes = max(crash_matches)
    health_pass = (
        bool(RE_HEALTH_PASS.search(health_text)) and not bool(RE_HEALTH_FAIL.search(health_text))
        if health_text else None
    )

    return {
        "imx766_locks": locks,
        "imx766_fallback_to_ov13b10": imx766_fallback,
        "imx766_fallback_count": len(imx766_fallback_hits),
        "opens": opens,
        "closes": closes,
        "af_locks": af_locks,
        "raw10_modes": raw10_modes,
        "isp_samples": isp_samples,
        "metal_ready": metal_ready,
        "metal_samples": metal_samples,
        "metal_cpu_fallback_hits": metal_cpu_fallback_hits,
        "photo_exif_events": photo_exif_events,
        "audio_retry_events": audio_retry_events,
        "smmu_teardown_disabled": smmu_teardowns,
        "crashes": crashes,
        "health_pass": health_pass,
    }


def _find_media_tool(name: str) -> str | None:
    import shutil
    found = shutil.which(name)
    if found:
        return found
    for prefix in ("/opt/homebrew/bin", "/usr/local/bin"):
        cand = Path(prefix) / name
        if cand.is_file():
            return str(cand)
    return None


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


def _decode_png_crop_rgb24_stdlib(raw: bytes) -> tuple[int, int, int, int, bytes]:
    """Pure-stdlib 8-bit non-interlaced PNG decoder returning (w, h, cw, ch, crop_rgb24)."""
    if not raw.startswith(PNG_MAGIC):
        raise ValueError("not a PNG")
    pos = 8
    size = len(raw)
    w = h = bit_depth = color_type = interlace = -1
    idat_parts: list[bytes] = []
    while pos + 12 <= size:
        clen, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        cdata_start = pos + 8
        cdata_end = cdata_start + clen
        pos = cdata_end + 4
        if ctype == b"IHDR":
            w, h, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", raw[cdata_start:cdata_end]
            )
        elif ctype == b"IDAT":
            idat_parts.append(raw[cdata_start:cdata_end])
        elif ctype == b"IEND":
            break
    if w < MIN_IMAGE_DIM or h < MIN_IMAGE_DIM:
        raise ValueError(f"image_too_small:{w}x{h}")
    if bit_depth != 8 or interlace != 0:
        raise ValueError(f"unsupported_png_format:bit_depth={bit_depth},interlace={interlace}")
    bpp_map = {0: 1, 2: 3, 4: 2, 6: 4}
    if color_type not in bpp_map:
        raise ValueError(f"unsupported_png_color_type:{color_type}")
    bpp = bpp_map[color_type]
    stride = w * bpp
    inflated = zlib.decompress(b"".join(idat_parts))
    expected_len = (1 + stride) * h
    if len(inflated) != expected_len:
        raise ValueError(f"short_png_idat:{len(inflated)}!={expected_len}")

    cw, ch, cx, cy = int(w * 0.6), int(h * 0.6), int(w * 0.2), int(h * 0.18)
    if cw < 4 or ch < 4:
        raise ValueError(f"image_crop_too_small:{cw}x{ch}")

    out = bytearray(cw * ch * 3)
    prev = bytearray(stride)
    out_idx = 0
    for y in range(h):
        row_off = y * (1 + stride)
        ftype = inflated[row_off]
        src = inflated[row_off + 1 : row_off + 1 + stride]
        cur = bytearray(stride)
        if ftype == 0:
            cur[:] = src
        elif ftype == 1:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + a) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (src[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + _paeth_predictor(a, b, c)) & 0xFF
        else:
            raise ValueError(f"invalid_png_filter:{ftype}")
        if cy <= y < cy + ch:
            if color_type == 2:
                s0 = cx * 3
                s1 = (cx + cw) * 3
                out[out_idx : out_idx + cw * 3] = cur[s0:s1]
                out_idx += cw * 3
            elif color_type == 6:
                for x in range(cx, cx + cw):
                    p = x * 4
                    out[out_idx] = cur[p]
                    out[out_idx + 1] = cur[p + 1]
                    out[out_idx + 2] = cur[p + 2]
                    out_idx += 3
            elif color_type == 0:
                for x in range(cx, cx + cw):
                    v = cur[x]
                    out[out_idx] = v
                    out[out_idx + 1] = v
                    out[out_idx + 2] = v
                    out_idx += 3
            else:  # color_type == 4
                for x in range(cx, cx + cw):
                    v = cur[x * 2]
                    out[out_idx] = v
                    out[out_idx + 1] = v
                    out[out_idx + 2] = v
                    out_idx += 3
        prev = cur
    return w, h, cw, ch, bytes(out)


def _validate_image_integrity(image_path: Path) -> str | None:
    """Fast pure-stdlib structural check rejecting empty, truncated, CRC-corrupt, or non-image files."""
    if not image_path.is_file():
        return f"missing image: {image_path}"
    try:
        raw = image_path.read_bytes()
    except OSError as exc:
        return f"unreadable image: {exc}"
    if not raw:
        return f"empty image: {image_path.name}"

    if raw.startswith(PNG_MAGIC):
        size = len(raw)
        if size < 33:
            return f"truncated_png:size={size}"
        pos = 8
        saw_ihdr = False
        saw_idat = False
        saw_iend = False
        while pos < size:
            if pos + 12 > size:
                return f"truncated_png_chunk_header:offset={pos}"
            clen, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
            cdata_start = pos + 8
            cdata_end = cdata_start + clen
            crc_end = cdata_end + 4
            if crc_end > size:
                return f"truncated_png_chunk_body:{ctype.decode('latin-1', 'replace')}"
            expected_crc = struct.unpack(">I", raw[cdata_end:crc_end])[0]
            actual_crc = zlib.crc32(raw[pos + 4 : cdata_end]) & 0xFFFFFFFF
            if actual_crc != expected_crc:
                return f"corrupt_png_crc:{ctype.decode('latin-1', 'replace')}"
            if ctype == b"IHDR":
                if clen != 13:
                    return f"invalid_png_ihdr_len:{clen}"
                iw, ih = struct.unpack(">II", raw[cdata_start : cdata_start + 8])
                if iw < MIN_IMAGE_DIM or ih < MIN_IMAGE_DIM:
                    return f"image_too_small:{iw}x{ih}"
                saw_ihdr = True
            elif ctype == b"IDAT":
                saw_idat = True
            elif ctype == b"IEND":
                saw_iend = True
                break
            pos = crc_end
        if not saw_ihdr:
            return "corrupt_png_missing_ihdr"
        if not saw_idat:
            return "corrupt_png_missing_idat"
        if not saw_iend:
            return "truncated_png_missing_iend"
        return None

    if raw.startswith(b"\xff\xd8"):
        if len(raw) < 64:
            return f"truncated_jpeg:size={len(raw)}"
        if not raw.rstrip(b"\x00\r\n ").endswith(b"\xff\xd9"):
            return "truncated_jpeg_missing_eoi"
        return None

    return f"unsupported_or_corrupt_image_header:{image_path.name}"


def analyze_png_metrics(image_path: Path) -> dict[str, Any]:
    """Compute central-crop luminance, Laplacian variance, gradient, RGB cast, and clipped-white fraction."""
    integrity_err = _validate_image_integrity(image_path)
    if integrity_err is not None:
        return {"error": integrity_err}
    try:
        ffprobe_bin = _find_media_tool("ffprobe")
        ffmpeg_bin = _find_media_tool("ffmpeg")
        if ffprobe_bin and ffmpeg_bin:
            pr = subprocess.run(
                [
                    ffprobe_bin, "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=width,height", "-of", "csv=p=0", str(image_path),
                ],
                capture_output=True, text=True, check=True, timeout=15,
            )
            first_line = next((ln.strip() for ln in pr.stdout.splitlines() if ln.strip()), "")
            parts = [p for p in first_line.rstrip(",").split(",") if p]
            if len(parts) != 2:
                return {"error": f"invalid ffprobe dimensions: {first_line!r}"}
            w, h = int(parts[0]), int(parts[1])
            if w < MIN_IMAGE_DIM or h < MIN_IMAGE_DIM:
                return {"error": f"image_too_small:{w}x{h}"}
            cw, ch, cx, cy = int(w * 0.6), int(h * 0.6), int(w * 0.2), int(h * 0.18)
            if cw < 4 or ch < 4:
                return {"error": f"image_crop_too_small:{cw}x{ch}"}
            raw_rgb = subprocess.run(
                [
                    ffmpeg_bin, "-v", "error", "-err_detect", "explode", "-i", str(image_path),
                    "-vf", f"crop={cw}:{ch}:{cx}:{cy},format=rgb24",
                    "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
                ],
                capture_output=True, check=True, timeout=20,
            ).stdout
        else:
            raw_bytes = image_path.read_bytes()
            if not raw_bytes.startswith(PNG_MAGIC):
                return {"error": "missing ffprobe/ffmpeg for non-PNG image"}
            w, h, cw, ch, raw_rgb = _decode_png_crop_rgb24_stdlib(raw_bytes)
        if len(raw_rgb) < cw * ch * 3:
            return {"error": f"short rgb buffer ({len(raw_rgb)} < {cw * ch * 3})"}

        # Compute grayscale plane + RGB means + clipped-white fraction
        gray = bytearray(cw * ch)
        sum_r = sum_g = sum_b = clipped = 0
        mv = memoryview(raw_rgb)
        for i in range(cw * ch):
            r = mv[i * 3]
            g = mv[i * 3 + 1]
            b = mv[i * 3 + 2]
            sum_r += r
            sum_g += g
            sum_b += b
            y = (77 * r + 150 * g + 29 * b) >> 8
            gray[i] = y
            if y >= 250:
                clipped += 1

        s1 = s2 = g1 = m1 = cnt = 0
        for y in range(1, ch - 1, 2):
            row = y * cw
            up = (y - 1) * cw
            dn = (y + 1) * cw
            for x in range(1, cw - 1, 2):
                c = gray[row + x]
                lap = -4 * c + gray[up + x] + gray[dn + x] + gray[row + x - 1] + gray[row + x + 1]
                gx = abs(gray[row + x + 1] - gray[row + x - 1])
                gy = abs(gray[dn + x] - gray[up + x])
                m1 += c
                s1 += lap
                s2 += lap * lap
                g1 += gx + gy
                cnt += 1
        mean_l = s1 / cnt if cnt else 0.0
        lap_var = (s2 / cnt) - mean_l * mean_l if cnt else 0.0
        n_pix = float(cw * ch)
        mean_r = sum_r / n_pix
        mean_g = sum_g / n_pix
        mean_b = sum_b / n_pix
        return {
            "path": str(image_path),
            "size": [w, h],
            "luma_mean": round(m1 / cnt, 2) if cnt else 0.0,
            "lap_var": round(lap_var, 2),
            "grad_l1": round(g1 / cnt, 2) if cnt else 0.0,
            "mean_rgb": [round(mean_r, 2), round(mean_g, 2), round(mean_b, 2)],
            "green_over_r": round(mean_g / max(mean_r, 1.0), 3),
            "green_over_b": round(mean_g / max(mean_b, 1.0), 3),
            "clipped_white_ratio": round(clipped / n_pix, 4),
        }
    except Exception as exc:
        return {"error": str(exc)[:240]}


def grade_obs11(
    parsed: dict[str, Any],
    shot_metrics: dict[str, Any] | None = None,
    *,
    crashes_override: int | None = None,
    require_imx766: bool = True,
    require_shot: bool = False,
    require_v63_cam: bool = False,
) -> dict[str, Any]:
    """Produce structured OBS-11 verdict distinguishing dark hardware pass vs bright-scene pass."""
    hard_failures: list[str] = []
    bright_failures: list[str] = []
    notes: list[str] = []

    if require_v63_cam:
        require_imx766 = True
        require_shot = True

    crashes = crashes_override if crashes_override is not None else parsed.get("crashes")
    if crashes is not None and crashes > 0:
        hard_failures.append(f"crashes={crashes} (expected 0)")
    if parsed.get("health_pass") is False:
        hard_failures.append("health_verdict_not_pass")

    # 1. Hardware lock & stream continuity (IMX766 vs OV13B10 source verification)
    imx_locks = parsed.get("imx766_locks", [])
    opens = parsed.get("opens", [])
    main_opens = [o for o in opens if o["req_pos"] == 1 and o["hw_pos"] == 1]
    req1_other_opens = [o for o in opens if o["req_pos"] == 1 and o["hw_pos"] != 1]
    main_closes = [c for c in parsed.get("closes", []) if c["hw_pos"] == 1]
    wm24_vals = [lk["wm24"] for lk in imx_locks if lk.get("wm24") is not None]
    wm24_nonzero = any(
        lk["ife0"] == 1 and lk["bd"] != 0 and lk["bus0"] == 0 and (lk.get("wm24") or 0) != 0
        for lk in imx_locks
    )

    if require_imx766:
        if parsed.get("imx766_fallback_to_ov13b10"):
            hard_failures.append("imx766_fell_back_to_ov13b10")
        if req1_other_opens:
            other_hw = sorted({o["hw_pos"] for o in req1_other_opens})
            hard_failures.append(f"imx766_req1_routed_to_other_hw={other_hw}")
        if not imx_locks:
            hard_failures.append("imx766_cphy_not_locked")
        else:
            good_lock = any(
                lk["ife0"] == 1
                and lk["bd"] != 0
                and lk["bus0"] == 0
                and (lk.get("wm24") is None or lk["wm24"] != 0)
                for lk in imx_locks
            )
            if not good_lock:
                if any(lk["ife0"] == 1 and lk.get("wm24") == 0 for lk in imx_locks):
                    hard_failures.append("imx766_ife0_wm24_zero")
                else:
                    hard_failures.append("imx766_lock_missing_clean_ife0_bd_bus0")
        if require_v63_cam and not wm24_nonzero:
            hard_failures.append("v63_cam_missing_nonzero_ife0_wm24")
        if not main_opens:
            hard_failures.append("imx766_open_pass_missing")

    if main_closes:
        max_frames = max(c["frames"] for c in main_closes)
        if max_frames < 15:
            hard_failures.append(f"short_stream_frames={max_frames} (<15)")
        if not all(c["rails_off"] == 1 for c in main_closes):
            hard_failures.append("rails_off_not_1_on_close")
    else:
        notes.append("no_main_close_line_seen")

    smmu_dis = parsed.get("smmu_teardown_disabled", [])
    if smmu_dis and not all(d == 1 for d in smmu_dis):
        hard_failures.append("smmu_teardown_disabled_not_1")

    # 2. RAW10_XL & ISP latency
    isp_all = parsed.get("isp_samples", [])
    if require_imx766:
        req1_other_isp = [s for s in isp_all if s["req"] == 1 and s["hw"] != 1]
        if req1_other_isp:
            other_isp_hw = sorted({s["hw"] for s in req1_other_isp})
            hard_failures.append(f"imx766_isp_req1_routed_to_other_hw={other_isp_hw}")
    isp_main = [s for s in isp_all if s["hw"] == 1] if require_imx766 else isp_all
    if not isp_main:
        hard_failures.append("no_isp_samples")
        settled = []
    else:
        # Use latter half (or all if <= 2) as AE/AWB-settled samples
        settled = isp_main[len(isp_main) // 2 :] if len(isp_main) > 2 else isp_main

    raw10_modes = parsed.get("raw10_modes", [])
    if require_v63_cam and 2 not in raw10_modes:
        hard_failures.append("v63_cam_missing_raw10_xl_mode2")

    raw10_ok = False
    isp_us_median = None
    isp_us_p90 = None
    if settled:
        raw10_all_on = all(s["raw10"] == 1 for s in settled)
        raw10_ok = raw10_all_on
        if not raw10_all_on:
            hard_failures.append("raw10_not_active_cpu_softisp_fallback")
        isp_vals = sorted(s["isp_us"] for s in settled)
        isp_us_median = round(statistics.median(isp_vals), 1)
        p90_idx = min(len(isp_vals) - 1, int(round(0.9 * (len(isp_vals) - 1))))
        isp_us_p90 = isp_vals[p90_idx]
        if isp_us_median >= MAX_ISP_US:
            hard_failures.append(f"isp_us_median={isp_us_median} >= {MAX_ISP_US}")
        if isp_us_p90 >= MAX_ISP_US:
            hard_failures.append(f"isp_us_p90={isp_us_p90} >= {MAX_ISP_US}")

    metal_ready = parsed.get("metal_ready", [])
    metal_modes = [r["mode"] for r in metal_ready]
    metal_warmup_vals = [r["warmup_us"] for r in metal_ready if r.get("warmup_us") is not None]
    metal_samples = parsed.get("metal_samples", [])
    metal_cpu_fallback_hits = int(parsed.get("metal_cpu_fallback_hits", 0) or 0)
    if metal_cpu_fallback_hits > 0:
        hard_failures.append(f"metal_isp_cpu_fallback={metal_cpu_fallback_hits}")
    metal_us_median = None
    metal_us_p90 = None
    metal_frame1_us = None
    if metal_samples:
        mvals = sorted(s["metal_us"] for s in metal_samples)
        metal_us_median = round(statistics.median(mvals), 1)
        mp90_idx = min(len(mvals) - 1, int(round(0.9 * (len(mvals) - 1))))
        metal_us_p90 = mvals[mp90_idx]
        f1 = [s["metal_us"] for s in metal_samples if s["frame"] == 1]
        if f1:
            metal_frame1_us = f1[0]
            if metal_frame1_us >= 500_000:
                notes.append(f"metal_frame1_jit_stall_us={metal_frame1_us} (>=500000)")
        if metal_us_median >= MAX_METAL_US:
            hard_failures.append(f"metal_us_median={metal_us_median} >= {MAX_METAL_US}")
        settled_metal = [s for s in metal_samples if s["frame"] > 1]
        if len(settled_metal) >= 2:
            smvals = sorted(s["metal_us"] for s in settled_metal)
            smp90 = smvals[min(len(smvals) - 1, int(round(0.9 * (len(smvals) - 1))))]
            if smp90 >= MAX_METAL_US:
                hard_failures.append(f"metal_us_settled_p90={smp90} >= {MAX_METAL_US}")
    if require_v63_cam and ("buf2" not in metal_modes or not metal_samples):
        hard_failures.append("v63_cam_missing_metal_buf2_telemetry")

    photo_exif_events = parsed.get("photo_exif_events", [])
    photo_exif_orientations = sorted({e["ori"] for e in photo_exif_events})
    for ev in photo_exif_events:
        if not (1 <= ev["ori"] <= 8):
            hard_failures.append(f"photo_exif_invalid_ori={ev['ori']}")
        if ev.get("bytes") is not None and ev["bytes"] <= 0:
            hard_failures.append("photo_exif_zero_bytes")
    if require_v63_cam and 8 not in photo_exif_orientations:
        hard_failures.append(f"v63_cam_missing_photo_exif_ori8:seen={photo_exif_orientations}")
    audio_retry_events = parsed.get("audio_retry_events", [])

    # 3. Illumination detection (dark scene vs bright scene) & shot metric domain sanity
    max_luma8 = max((s["luma8"] for s in settled), default=0)
    max_mean10 = max((s["mean10"] for s in settled), default=0)
    if shot_metrics is not None and "error" in shot_metrics:
        hard_failures.append(f"shot_analysis_error={shot_metrics['error']}")
    elif shot_metrics is not None:
        if "luma_mean" in shot_metrics:
            sl_chk = _parse_finite_float(shot_metrics.get("luma_mean"))
            if sl_chk is None or sl_chk < 0.0 or sl_chk > 255.0:
                hard_failures.append(f"invalid_shot_metric:luma_mean={shot_metrics.get('luma_mean')}")
        for nonneg_key in ("lap_var", "grad_l1", "green_over_r", "green_over_b"):
            if nonneg_key in shot_metrics:
                v_chk = _parse_finite_float(shot_metrics.get(nonneg_key))
                if v_chk is None or v_chk < 0.0:
                    hard_failures.append(f"invalid_shot_metric:{nonneg_key}={shot_metrics.get(nonneg_key)}")
        if "clipped_white_ratio" in shot_metrics:
            cwr_chk = _parse_finite_float(shot_metrics.get("clipped_white_ratio"))
            if cwr_chk is None or cwr_chk < 0.0 or cwr_chk > 1.0:
                hard_failures.append(
                    f"invalid_shot_metric:clipped_white_ratio={shot_metrics.get('clipped_white_ratio')}"
                )
    shot_luma = (
        _parse_finite_float(shot_metrics.get("luma_mean"))
        if shot_metrics and "error" not in shot_metrics else None
    )

    is_dark_scene = (
        bool(settled)
        and max_luma8 < MIN_BRIGHT_LUMA8
        and max_mean10 < MIN_BRIGHT_MEAN10
        and (shot_luma is None or shot_luma < MIN_SHOT_LUMA)
    )

    # 4. Bright-scene AE / saturation / AWB green-cast & AF contrast checks
    af_locks = parsed.get("af_locks", [])
    af_best_sharpness = max((a["sharpness"] for a in af_locks), default=None)
    if af_locks and not is_dark_scene:
        if af_best_sharpness == 0:
            bright_failures.append("af_sharpness_collapsed=0")
        elif all(a["sharpness"] <= a["min_sharpness"] for a in af_locks):
            notes.append("af_flat_contrast_curve")

    if settled and not is_dark_scene:
        med_luma8 = statistics.median(s["luma8"] for s in settled)
        med_mean10 = statistics.median(s["mean10"] for s in settled)
        max_raw_g = max(s["raw_g"] for s in settled)
        if med_luma8 < MIN_BRIGHT_LUMA8:
            bright_failures.append(f"luma8_too_dark={med_luma8:.1f} < {MIN_BRIGHT_LUMA8}")
        if med_luma8 > MAX_BRIGHT_LUMA8:
            bright_failures.append(f"luma8_overexposed={med_luma8:.1f} > {MAX_BRIGHT_LUMA8}")
        if med_mean10 < MIN_BRIGHT_MEAN10:
            bright_failures.append(f"mean10_too_low={med_mean10:.1f} < {MIN_BRIGHT_MEAN10}")
        if med_mean10 > MAX_BRIGHT_MEAN10:
            bright_failures.append(f"mean10_overexposed={med_mean10:.1f} > {MAX_BRIGHT_MEAN10}")
        if max_raw_g >= MAX_RAW_GREEN_UNSAT:
            bright_failures.append(f"raw_green_saturated={max_raw_g} >= {MAX_RAW_GREEN_UNSAT}")

        last_s = settled[-1]
        r_q8, b_q8 = last_s["awb_r_q8"], last_s["awb_b_q8"]
        prod_q8 = (r_q8 * b_q8) / 256.0
        prod_ratio = prod_q8 / IMX766_PRIOR_PROD_Q8
        if r_q8 < AWB_MIN_R_Q8 or b_q8 < AWB_MIN_B_Q8:
            bright_failures.append(
                f"awb_green_cast_collapse r_q8={r_q8} b_q8={b_q8} (min {AWB_MIN_R_Q8}/{AWB_MIN_B_Q8})"
            )
        if not (AWB_LOCUS_LO_Q8 <= r_q8 <= AWB_LOCUS_HI_Q8 and AWB_LOCUS_LO_Q8 <= b_q8 <= AWB_LOCUS_HI_Q8):
            bright_failures.append(
                f"awb_out_of_locus r_q8={r_q8} b_q8={b_q8} (bounds {AWB_LOCUS_LO_Q8}..{AWB_LOCUS_HI_Q8})"
            )
        if not (AWB_PROD_RATIO_MIN <= prod_ratio <= AWB_PROD_RATIO_MAX):
            bright_failures.append(
                f"awb_planckian_ratio_out_of_range={prod_ratio:.2f} "
                f"(bounds {AWB_PROD_RATIO_MIN:.2f}..{AWB_PROD_RATIO_MAX:.2f})"
            )

    # 5. Rendered screenshot sharpness & color balance checks (bright scene)
    if require_shot and not is_dark_scene and shot_metrics is None:
        bright_failures.append("missing_camera_screenshot")
    if shot_metrics and "error" not in shot_metrics and not is_dark_scene:
        sl = _parse_finite_float(shot_metrics.get("luma_mean", 0.0))
        lv = _parse_finite_float(shot_metrics.get("lap_var", 0.0))
        gl = _parse_finite_float(shot_metrics.get("grad_l1", 0.0))
        if sl is None or sl < MIN_SHOT_LUMA or sl > MAX_SHOT_LUMA:
            bright_failures.append(f"shot_luma_out_of_range={shot_metrics.get('luma_mean')} (bounds {MIN_SHOT_LUMA}..{MAX_SHOT_LUMA})")
        if lv is None or lv < MIN_SHOT_LAP_VAR:
            bright_failures.append(f"shot_blurry_lap_var={shot_metrics.get('lap_var')} < {MIN_SHOT_LAP_VAR}")
        if gl is None or gl < MIN_SHOT_GRAD_L1:
            bright_failures.append(f"shot_low_edge_grad_l1={shot_metrics.get('grad_l1')} < {MIN_SHOT_GRAD_L1}")
        if "green_over_r" in shot_metrics:
            gor = _parse_finite_float(shot_metrics["green_over_r"])
            if gor is None or gor < 0.0 or gor > MAX_SHOT_GREEN_OVER_R:
                bright_failures.append(
                    f"shot_green_cast_g_over_r={shot_metrics['green_over_r']} (bounds 0..{MAX_SHOT_GREEN_OVER_R})"
                )
        if "green_over_b" in shot_metrics:
            gob = _parse_finite_float(shot_metrics["green_over_b"])
            if gob is None or gob < 0.0 or gob > MAX_SHOT_GREEN_OVER_B:
                bright_failures.append(
                    f"shot_green_cast_g_over_b={shot_metrics['green_over_b']} (bounds 0..{MAX_SHOT_GREEN_OVER_B})"
                )
        if "clipped_white_ratio" in shot_metrics:
            cwr = _parse_finite_float(shot_metrics["clipped_white_ratio"])
            if cwr is None or cwr < 0.0 or cwr > 1.0 or cwr > MAX_SHOT_CLIPPED_WHITE:
                bright_failures.append(
                    f"shot_clipped_white={shot_metrics['clipped_white_ratio']} (bounds 0..{MAX_SHOT_CLIPPED_WHITE})"
                )

    # Final verdict classification
    if hard_failures:
        verdict = "FAIL"
        obs11_ready = False
    elif is_dark_scene:
        verdict = "DARK_HARDWARE_ONLY"
        obs11_ready = False
        notes.append(
            "Scene is dark (luma8/mean10 below bright threshold); hardware RAW10_XL path is verified, "
            "but daytime/illuminated capture is still required before marking OBS-11 DONE."
        )
    elif bright_failures:
        verdict = "FAIL"
        obs11_ready = False
    else:
        verdict = "BRIGHT_PASS"
        obs11_ready = True

    return {
        "verdict": verdict,
        "obs11_ready": obs11_ready,
        "scene_class": "dark" if is_dark_scene else "bright",
        "metrics": {
            "imx766_wm24_values": [hex(v) for v in wm24_vals],
            "imx766_wm24_nonzero": wm24_nonzero,
            "ov13b10_fallback_count": int(parsed.get("imx766_fallback_count", 0) or 0),
            "req1_non_imx766_opens": len(req1_other_opens),
            "raw10_modes": raw10_modes,
            "raw10_all_on": raw10_ok,
            "isp_samples_count": len(isp_main),
            "isp_us_median": isp_us_median,
            "isp_us_p90": isp_us_p90,
            "metal_modes": metal_modes,
            "metal_buf2_seen": "buf2" in metal_modes,
            "metal_cpu_fallback_hits": metal_cpu_fallback_hits,
            "metal_warmup_us_max": max(metal_warmup_vals) if metal_warmup_vals else None,
            "metal_us_median": metal_us_median,
            "metal_us_p90": metal_us_p90,
            "metal_frame1_us": metal_frame1_us,
            "photo_exif_hits": len(photo_exif_events),
            "photo_exif_orientations": photo_exif_orientations,
            "photo_exif_ori8_seen": 8 in photo_exif_orientations,
            "audio_retry_hits": len(audio_retry_events),
            "audio_retry_ok": sum(1 for e in audio_retry_events if e["ok"] == 1),
            "max_luma8": max_luma8,
            "max_mean10": max_mean10,
            "last_awb_q8": (
                [settled[-1]["awb_r_q8"], settled[-1]["awb_b_q8"]] if settled else None
            ),
            "af_locks_count": len(af_locks),
            "af_best_sharpness": af_best_sharpness,
            "crashes": crashes,
            "shot_metrics": shot_metrics,
        },
        "hard_failures": hard_failures,
        "bright_failures": bright_failures,
        "notes": notes,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--klog", type=Path, required=True, help="Path to kernel log file")
    ap.add_argument("--userland-log", type=Path, default=None, help="Optional userland METAL_ISP log file")
    ap.add_argument("--health", type=Path, default=None, help="Optional health output file")
    ap.add_argument("--summary", type=Path, default=None, help="Optional wave summary.json (extracts health/sharpness)")
    ap.add_argument("--shot", type=Path, default=None, help="Optional bright-scene Camera.app PNG screenshot")
    ap.add_argument("--require-bright", action="store_true", help="Exit non-zero unless verdict == BRIGHT_PASS")
    ap.add_argument("--require-shot", action="store_true", help="Require rendered screenshot metrics on bright scenes")
    ap.add_argument(
        "--require-v63-cam",
        action="store_true",
        help="Strict v63-cam daytime signoff (IMX766 IFE_0 WM24 != 0 + RAW10_XL mode=2 + Metal buf2 <20ms + ov13b10_fallback=0 + PHOTO_EXIF ori=8 + shot)",
    )
    ap.add_argument("--json-out", type=Path, default=None, help="Write JSON verdict to this path")
    args = ap.parse_args(argv)

    try:
        if not args.klog.is_file():
            raise ValueError(f"missing --klog file: {args.klog}")
        klog_text = args.klog.read_text(encoding="utf-8", errors="replace")

        userland_text = ""
        if args.userland_log is not None:
            if not args.userland_log.is_file():
                raise ValueError(f"missing --userland-log file: {args.userland_log}")
            userland_text = args.userland_log.read_text(encoding="utf-8", errors="replace")

        health_text = ""
        if args.health is not None:
            if not args.health.is_file():
                raise ValueError(f"missing --health file: {args.health}")
            health_text = args.health.read_text(encoding="utf-8", errors="replace")

        shot_metrics: dict[str, Any] | None = None
        if args.summary is not None:
            if not args.summary.is_file():
                raise ValueError(f"missing --summary file: {args.summary}")
            summ = json.loads(args.summary.read_text(encoding="utf-8", errors="replace"))
            if not isinstance(summ, dict):
                raise ValueError(f"--summary JSON must be an object: {args.summary}")
            if not health_text and isinstance(summ.get("health"), str):
                health_text = summ["health"]
            if not userland_text and isinstance(summ.get("metal_isp_userland_log"), str):
                userland_text = summ["metal_isp_userland_log"]
            for key in ("sharp_1x_af", "sharp_1x", "sharp_1x_reopen"):
                val = summ.get(key)
                if isinstance(val, dict) and "lap_var" in val:
                    shot_metrics = val
                    break
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.shot:
        shot_metrics = analyze_png_metrics(args.shot)

    parsed = parse_camera_klog(klog_text, userland_text, health_text)
    result = grade_obs11(
        parsed,
        shot_metrics=shot_metrics,
        require_shot=args.require_shot,
        require_v63_cam=args.require_v63_cam,
    )

    out_text = json.dumps(result, indent=2, ensure_ascii=False)
    print(out_text)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(out_text + "\n")

    if result["verdict"] == "BRIGHT_PASS":
        return 0
    if result["verdict"] == "DARK_HARDWARE_ONLY":
        return 2 if args.require_bright else 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
