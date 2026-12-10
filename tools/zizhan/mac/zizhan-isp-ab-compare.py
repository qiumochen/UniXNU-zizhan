#!/usr/bin/env python3
"""DU-123: Quantitative A/B comparison & default-promotion gate for CPU SoftISP v2 vs Metal Compute SoftISP v2.

Pure stdlib (zero third-party dependencies). Parses real device klogs for:
  - ZIZHAN_CAM_ISP lines (raw10=0/1, isp_us, hw sensor id, mean10/luma8)
  - Zizhan avcap18 METAL_ISP lines (READY, metal_us, post=0/1, cb, sharp, frame#, fallbacks/errors)
  - Optional paired PNG darkroom/scene screenshots (pure-stdlib RGB ROI luma/chroma/noise stats)

Outputs a deterministic JSON and/or Markdown report plus a promotion readiness verdict:
  - READY_FOR_ATTENDED_DEFAULT_EVAL: >=5x end-to-end speedup, post=1 dual-pass active, 0 Metal errors/fallbacks,
    and (when darkroom PNG provided) chroma bias C <= 0.25.
  - HOLD_OPT_IN: missing dual-pass post=1, Metal errors/fallbacks > 0, insufficient speedup, or chroma bias > 0.25.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import statistics
import struct
import sys
from typing import Any
import zlib


CAM_ISP_RE = re.compile(
    r"ZIZHAN_CAM_ISP:\s+req=(\d+)\s+hw=(\d+)\s+raw10=(\d+)\s+isp_us=(\d+)"
    r"(?:\s+raw_rgb=(\d+)/(\d+)/(\d+))?(?:\s+mean10=(\d+))?(?:\s+luma8=(\d+))?"
)
METAL_READY_RE = re.compile(
    r"METAL_ISP\s+READY\s+dev=([^\r\n]+?)\s+out=(\d+x\d+)\s+post=(\d+)"
)
METAL_FRAME_RE = re.compile(
    r"METAL_ISP\s+frame#(\d+)\s+metal_us=(\d+)\s+post=(\d+)\s+cb=([0-9.]+)\s+sharp=([0-9.]+)"
)
METAL_ERR_RE = re.compile(
    r"METAL_ISP[^\r\n]*(?:failed|fallback|error|timeout|NULL)", re.IGNORECASE
)


def _pct(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * q))))
    return round(float(s[idx]), 2)


def _mean(vals: list[float]) -> float | None:
    return round(float(statistics.fmean(vals)), 2) if vals else None


def parse_isp_klog(text: str) -> dict[str, Any]:
    """Parse ZIZHAN_CAM_ISP and METAL_ISP telemetry from a klog string."""
    cpu_isp_ms: list[float] = []
    raw10_isp_ms: list[float] = []
    metal_gpu_ms: list[float] = []
    metal_post_frames = 0
    metal_no_post_frames = 0
    metal_max_frame_idx = 0
    metal_cb_vals: list[float] = []
    metal_sharp_vals: list[float] = []
    sensors_seen: set[int] = set()

    for m in CAM_ISP_RE.finditer(text):
        hw = int(m.group(2))
        raw10 = int(m.group(3))
        isp_ms = int(m.group(4)) / 1000.0
        sensors_seen.add(hw)
        if raw10 == 0:
            cpu_isp_ms.append(isp_ms)
        else:
            raw10_isp_ms.append(isp_ms)

    ready_devices: list[str] = []
    ready_post = False
    for m in METAL_READY_RE.finditer(text):
        ready_devices.append(m.group(1).strip())
        if int(m.group(3)) == 1:
            ready_post = True

    for m in METAL_FRAME_RE.finditer(text):
        fidx = int(m.group(1))
        if fidx > metal_max_frame_idx:
            metal_max_frame_idx = fidx
        metal_gpu_ms.append(int(m.group(2)) / 1000.0)
        if int(m.group(3)) == 1:
            metal_post_frames += 1
        else:
            metal_no_post_frames += 1
        metal_cb_vals.append(float(m.group(4)))
        metal_sharp_vals.append(float(m.group(5)))

    err_matches = METAL_ERR_RE.findall(text)

    return {
        "sensors_seen": sorted(sensors_seen),
        "cpu_samples": len(cpu_isp_ms),
        "cpu_isp_ms_p50": _pct(cpu_isp_ms, 0.50),
        "cpu_isp_ms_p90": _pct(cpu_isp_ms, 0.90),
        "cpu_isp_ms_mean": _mean(cpu_isp_ms),
        "raw10_samples": len(raw10_isp_ms),
        "raw10_kernel_ms_p50": _pct(raw10_isp_ms, 0.50),
        "raw10_kernel_ms_p90": _pct(raw10_isp_ms, 0.90),
        "raw10_kernel_ms_mean": _mean(raw10_isp_ms),
        "metal_ready_count": len(ready_devices),
        "metal_ready_device": ready_devices[0] if ready_devices else None,
        "metal_ready_post": ready_post,
        "metal_logged_samples": len(metal_gpu_ms),
        "metal_max_frame_idx": metal_max_frame_idx,
        "metal_gpu_ms_p50": _pct(metal_gpu_ms, 0.50),
        "metal_gpu_ms_p90": _pct(metal_gpu_ms, 0.90),
        "metal_gpu_ms_mean": _mean(metal_gpu_ms),
        "metal_post_frames": metal_post_frames,
        "metal_no_post_frames": metal_no_post_frames,
        "metal_cb_mean": _mean(metal_cb_vals),
        "metal_sharp_mean": _mean(metal_sharp_vals),
        "metal_errors_or_fallbacks": len(err_matches),
    }


def analyze_png_center_roi(png_bytes: bytes) -> dict[str, Any]:
    """Pure-stdlib 8-bit RGB/RGBA PNG center-50% ROI luma, chroma bias C, and luma stddev."""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG image")
    pos = 8
    w = h = bit_depth = color_type = 0
    idat = bytearray()
    while pos + 8 <= len(png_bytes):
        ln, ctype = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        data = png_bytes[pos + 8 : pos + 8 + ln]
        pos += 12 + ln
        if ctype == b"IHDR":
            w, h, bit_depth, color_type = struct.unpack(">IIBB", data[:10])
        elif ctype == b"IDAT":
            idat.extend(data)
        elif ctype == b"IEND":
            break
    if bit_depth != 8 or color_type not in (2, 6) or w == 0 or h == 0:
        raise ValueError(f"unsupported PNG format: {w}x{h} bd={bit_depth} ct={color_type}")
    bpp = 3 if color_type == 2 else 4
    stride = w * bpp
    raw = zlib.decompress(bytes(idat))
    if len(raw) < h * (stride + 1):
        raise ValueError("truncated PNG IDAT")

    prev = bytearray(stride)
    rows: list[bytes] = []
    idx = 0
    for _ in range(h):
        ftype = raw[idx]
        idx += 1
        cur = bytearray(raw[idx : idx + stride])
        idx += stride
        if ftype == 1:
            for i in range(bpp, stride):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (cur[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (cur[i] + pr) & 0xFF
        elif ftype != 0:
            raise ValueError(f"unsupported PNG filter {ftype}")
        rows.append(bytes(cur))
        prev = cur

    x0, x1 = w // 4, max(w // 4 + 1, (3 * w) // 4)
    y0, y1 = h // 4, max(h // 4 + 1, (3 * h) // 4)
    r_sum = g_sum = b_sum = 0.0
    luma_vals: list[float] = []
    step = max(1, min(x1 - x0, y1 - y0) // 64)
    n = 0
    for y in range(y0, y1, step):
        row = rows[y]
        for x in range(x0, x1, step):
            o = x * bpp
            r, g, b = row[o], row[o + 1], row[o + 2]
            r_sum += r
            g_sum += g
            b_sum += b
            luma_vals.append(0.299 * r + 0.587 * g + 0.114 * b)
            n += 1
    mr, mg, mb = r_sum / n, g_sum / n, b_sum / n
    luma_mean = sum(luma_vals) / n
    chroma_bias = math.hypot(mr - mg, mg - mb)
    luma_std = statistics.pstdev(luma_vals) if len(luma_vals) > 1 else 0.0
    return {
        "width": w,
        "height": h,
        "samples": n,
        "rgb_mean": [round(mr, 2), round(mg, 2), round(mb, 2)],
        "luma_mean": round(luma_mean, 2),
        "chroma_bias": round(chroma_bias, 3),
        "luma_stddev": round(luma_std, 2),
    }


def compare_isp_runs(
    cpu_doc: dict[str, Any],
    metal_doc: dict[str, Any],
    *,
    cpu_png: dict[str, Any] | None = None,
    metal_png: dict[str, Any] | None = None,
    darkroom_chroma_override: float | None = None,
) -> dict[str, Any]:
    """Produce A/B metrics and default-promotion readiness verdict."""
    cpu_total_ms = cpu_doc.get("cpu_isp_ms_p50")
    metal_kern_ms = metal_doc.get("raw10_kernel_ms_p50")
    metal_gpu_ms = metal_doc.get("metal_gpu_ms_p50")
    metal_total_ms = (
        round(metal_kern_ms + metal_gpu_ms, 2)
        if (metal_kern_ms is not None and metal_gpu_ms is not None)
        else None
    )
    kernel_speedup = (
        round(cpu_total_ms / metal_kern_ms, 1)
        if (cpu_total_ms and metal_kern_ms and metal_kern_ms > 0)
        else None
    )
    e2e_speedup = (
        round(cpu_total_ms / metal_total_ms, 1)
        if (cpu_total_ms and metal_total_ms and metal_total_ms > 0)
        else None
    )

    chroma_val = darkroom_chroma_override
    if chroma_val is None and metal_png is not None:
        chroma_val = float(metal_png["chroma_bias"])

    reasons: list[str] = []
    if not metal_doc.get("metal_ready_post") or metal_doc.get("metal_post_frames", 0) == 0:
        reasons.append("metal_dual_pass_post1_missing")
    if metal_doc.get("metal_errors_or_fallbacks", 0) > 0:
        reasons.append(f"metal_errors_or_fallbacks={metal_doc['metal_errors_or_fallbacks']}")
    if e2e_speedup is None or e2e_speedup < 5.0:
        reasons.append(f"e2e_speedup_below_5x ({e2e_speedup})")
    if chroma_val is not None and chroma_val > 0.25:
        reasons.append(f"darkroom_chroma_bias_high ({chroma_val:.3f} > 0.25)")

    verdict = "READY_FOR_ATTENDED_DEFAULT_EVAL" if not reasons else "HOLD_OPT_IN"
    return {
        "schema": "zizhan-isp-ab-v1",
        "verdict": verdict,
        "hold_reasons": reasons,
        "cpu": cpu_doc,
        "metal": metal_doc,
        "comparison": {
            "cpu_total_p50_ms": cpu_total_ms,
            "metal_kernel_p50_ms": metal_kern_ms,
            "metal_gpu_p50_ms": metal_gpu_ms,
            "metal_e2e_p50_ms": metal_total_ms,
            "kernel_speedup_x": kernel_speedup,
            "e2e_speedup_x": e2e_speedup,
            "darkroom_chroma_bias": chroma_val,
        },
        "cpu_png": cpu_png,
        "metal_png": metal_png,
    }


def render_markdown(doc: dict[str, Any]) -> str:
    cmp = doc["comparison"]
    cpu = doc["cpu"]
    met = doc["metal"]
    lines = [
        "# DU-123：Metal Compute SoftISP v2 vs CPU SoftISP v2 同景 A/B 定量报告",
        "",
        f"- **默认化技术判定**：`{doc['verdict']}`" + (f"（原因：`{', '.join(doc['hold_reasons'])}`）" if doc["hold_reasons"] else "（满足全部无人定量门禁，待用户在场白天实景主观确认后评估转正）"),
        "",
        "| 维度 | CPU SoftISP v2 (`raw10=0`) | Metal Compute SoftISP v2 (`raw10=1, post=1`) | 变化 / 加速比 |",
        "| --- | --- | --- | --- |",
        f"| 内核侧 ISP P50 耗时 | `{cmp['cpu_total_p50_ms']} ms`（n={cpu['cpu_samples']}） | `{cmp['metal_kernel_p50_ms']} ms`（n={met['raw10_samples']}） | **`{cmp['kernel_speedup_x']}x`** 降低 |",
        f"| GPU 双 Pass 计算 P50 耗时 | N/A（全 CPU） | `{cmp['metal_gpu_p50_ms']} ms`（max frame#{met['metal_max_frame_idx']}） | Adreno 730 Turnip Metal |",
        f"| 端到端单帧 P50 耗时 | `{cmp['cpu_total_p50_ms']} ms` | `{cmp['metal_e2e_p50_ms']} ms` | **`{cmp['e2e_speedup_x']}x`** 提速 |",
        f"| 双 Pass 色度降噪+锐化 (`post=1`) | 内核软件实现 | `post_frames={met['metal_post_frames']}` / `no_post={met['metal_no_post_frames']}` | `cb_mean={met['metal_cb_mean']}`, `sharp_mean={met['metal_sharp_mean']}` |",
        f"| Metal 错误 / 回退计数 | N/A | `{met['metal_errors_or_fallbacks']}` | 目标 `0` |",
    ]
    if cmp["darkroom_chroma_bias"] is not None:
        lines.append(f"| 暗室色偏 `C = hypot(R-G, G-B)` | `<= 0.10` | **`{cmp['darkroom_chroma_bias']}`** | 门禁 `<= 0.25` |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cpu-klog", required=True, type=Path)
    ap.add_argument("--metal-klog", required=True, type=Path)
    ap.add_argument("--cpu-png", type=Path, default=None)
    ap.add_argument("--metal-png", type=Path, default=None)
    ap.add_argument("--darkroom-chroma", type=float, default=None)
    ap.add_argument("--json", dest="json_out", type=Path, default=None)
    ap.add_argument("--md", dest="md_out", type=Path, default=None)
    args = ap.parse_args(argv)

    cpu_text = args.cpu_klog.read_bytes().decode("utf-8", errors="replace")
    metal_text = args.metal_klog.read_bytes().decode("utf-8", errors="replace")
    cpu_doc = parse_isp_klog(cpu_text)
    metal_doc = parse_isp_klog(metal_text)
    cpu_png = analyze_png_center_roi(args.cpu_png.read_bytes()) if args.cpu_png else None
    metal_png = analyze_png_center_roi(args.metal_png.read_bytes()) if args.metal_png else None
    doc = compare_isp_runs(
        cpu_doc,
        metal_doc,
        cpu_png=cpu_png,
        metal_png=metal_png,
        darkroom_chroma_override=args.darkroom_chroma,
    )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_text = render_markdown(doc)
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md_text, encoding="utf-8")
    else:
        sys.stdout.write(md_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
