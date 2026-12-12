#!/usr/bin/env python3
"""Host unit tests for tools/zizhan/mac/zizhan-isp-ab-compare.py (DU-123)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools/zizhan/mac/zizhan-isp-ab-compare.py"


def load_mod():
    spec = importlib.util.spec_from_file_location("zizhan_isp_ab_compare", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_rgb_png(w: int, h: int, r: int, g: int, b: int) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    row = b"\x00" + bytes([r, g, b]) * w
    idat = zlib.compress(row * h)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


CPU_SAMPLE = """
ZIZHAN_CAM_ISP: req=1 hw=4 raw10=0 isp_us=320000 raw_rgb=74/84/76 mean10=65 luma8=14
ZIZHAN_CAM_ISP: req=1 hw=4 raw10=0 isp_us=338000 raw_rgb=76/83/72 mean10=67 luma8=21
ZIZHAN_CAM_ISP: req=1 hw=4 raw10=0 isp_us=350000 raw_rgb=104/121/94 mean10=89 luma8=70
"""

METAL_V2_GOOD = """
Zizhan avcap18: METAL_ISP READY dev=Turnip Adreno (TM) 725 out=960x720 post=1
ZIZHAN_CAM_ISP: req=1 hw=4 raw10=1 isp_us=3050 raw_rgb=85/88/74 mean10=71 luma8=1
ZIZHAN_CAM_ISP: req=1 hw=4 raw10=1 isp_us=4070 raw_rgb=97/102/79 mean10=82 luma8=4
Zizhan avcap18: METAL_ISP frame#1 metal_us=31500 post=1 cb=0.55 sharp=0.19 dgain=12.79 awb=1.88/1.64
Zizhan avcap18: METAL_ISP frame#60 metal_us=22300 post=1 cb=0.94 sharp=0.00 dgain=10.77 awb=1.13/2.52
"""

METAL_FALLBACK_BAD = """
Zizhan avcap18: METAL_ISP newLibraryWithSource failed -> CPU fallback
ZIZHAN_CAM_ISP: req=1 hw=4 raw10=1 isp_us=5000 raw_rgb=65/66/65 mean10=65 luma8=0
"""


class TestIspAbCompare(unittest.TestCase):
    def test_ready_verdict_and_speedup(self) -> None:
        m = load_mod()
        cpu = m.parse_isp_klog(CPU_SAMPLE)
        met = m.parse_isp_klog(METAL_V2_GOOD)
        png = m.analyze_png_center_roi(make_rgb_png(16, 16, 12, 12, 12))
        self.assertEqual(png["chroma_bias"], 0.0)
        doc = m.compare_isp_runs(cpu, met, metal_png=png)
        self.assertEqual(doc["verdict"], "READY_FOR_ATTENDED_DEFAULT_EVAL")
        self.assertGreater(doc["comparison"]["kernel_speedup_x"], 50.0)
        self.assertGreater(doc["comparison"]["e2e_speedup_x"], 8.0)

    def test_fallback_or_high_chroma_holds_opt_in(self) -> None:
        m = load_mod()
        cpu = m.parse_isp_klog(CPU_SAMPLE)
        bad = m.parse_isp_klog(METAL_FALLBACK_BAD)
        doc_bad = m.compare_isp_runs(cpu, bad)
        self.assertEqual(doc_bad["verdict"], "HOLD_OPT_IN")
        self.assertTrue(any("post1" in r for r in doc_bad["hold_reasons"]))
        self.assertTrue(any("errors_or_fallbacks" in r for r in doc_bad["hold_reasons"]))

        met = m.parse_isp_klog(METAL_V2_GOOD)
        tinted = m.analyze_png_center_roi(make_rgb_png(16, 16, 30, 10, 10))
        doc_tint = m.compare_isp_runs(cpu, met, metal_png=tinted)
        self.assertEqual(doc_tint["verdict"], "HOLD_OPT_IN")
        self.assertTrue(any("chroma_bias" in r for r in doc_tint["hold_reasons"]))

    def test_cli_json_and_md_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-isp-ab-") as td:
            tdp = Path(td)
            ck = tdp / "cpu.txt"
            mk = tdp / "metal.txt"
            mp = tdp / "dark.png"
            jo = tdp / "out.json"
            mo = tdp / "out.md"
            ck.write_text(CPU_SAMPLE, encoding="utf-8")
            mk.write_text(METAL_V2_GOOD, encoding="utf-8")
            mp.write_bytes(make_rgb_png(16, 16, 10, 10, 10))
            r = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--cpu-klog", str(ck),
                    "--metal-klog", str(mk),
                    "--metal-png", str(mp),
                    "--json", str(jo),
                    "--md", str(mo),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(jo.read_text(encoding="utf-8"))
            self.assertEqual(doc["verdict"], "READY_FOR_ATTENDED_DEFAULT_EVAL")
            self.assertIn("READY_FOR_ATTENDED_DEFAULT_EVAL", mo.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
