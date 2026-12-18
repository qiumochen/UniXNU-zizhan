#!/usr/bin/env python3
"""Host regression tests for OBS-11 bright-scene camera grader."""
from __future__ import annotations

import importlib.util
import json
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
GRADER_PATH = ROOT / "tools/zizhan/mac/obs11-camera-grader.py"

spec = importlib.util.spec_from_file_location("obs11_camera_grader", GRADER_PATH)
assert spec and spec.loader
grader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grader)

BASE_LOCK = """
ZIZHAN_CAM_STREAM: raw10_mode=2
ZIZHAN_CAM_CAP: SMMU PASS slot=108 bank=69 smr=0x84600800 s2cr=0x45 actlr=0x1 iova=0x9f500000+0x800000
ZIZHAN_CAM_STREAM: IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 prof=0 settle=0x15 lanes=0x210 vc=0 rx_irq=0x400d77 bd=0x4000 bus0=0x0 wm24=0x9f540000 fifo=0x1
ZIZHAN_CAM_AF: LOCKED dac=520 sharpness=1840 min_sharpness=410 discarded=10
ZIZHAN_CAM_STREAM: OPEN PASS req_pos=1 hw_pos=1 res=2048x1536->960x720 csiphy=0 cphy=1 addr=0x1a af_dac=520
"""

BASE_CLOSE = """
ZIZHAN_CAM_CAP: SMMU teardown slot=108 bank=69 disabled=1 retain_tables=0
ZIZHAN_CAM_STREAM: CLOSED want_pos=1 hw_pos=1 frames=63 loops=64 rails_off=1
"""

HEALTH_OK = "Health verdict=PASS\nCrashes: 0\n"
HEALTH_CRASH = "Health verdict=FAIL\nCrashes: 2\n"


def test_bright_scene_pass() -> None:
    klog = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4120 raw_rgb=210/390/240 mean10=285 luma8=118 exp=480 gain_q8=320 awb=475/415 dgain_q8=256
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3850 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3910 raw_rgb=218/405/250 mean10=296 luma8=126 exp=460 gain_q8=300 awb=478/418 dgain_q8=256
""" + BASE_CLOSE
    ulog = (
        "Zizhan avcap18: METAL_ISP frame#15 metal_us=6200 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#45 metal_us=5800 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
    )
    shot = {
        "luma_mean": 122.4,
        "lap_var": 245.8,
        "grad_l1": 19.2,
        "green_over_r": 1.04,
        "green_over_b": 1.07,
        "clipped_white_ratio": 0.02,
    }
    parsed = grader.parse_camera_klog(klog, ulog, HEALTH_OK)
    res = grader.grade_obs11(parsed, shot_metrics=shot)
    assert res["verdict"] == "BRIGHT_PASS", res
    assert res["obs11_ready"] is True, res
    assert res["scene_class"] == "bright", res
    assert res["metrics"]["isp_us_median"] == 3880.0, res
    assert res["metrics"]["metal_us_median"] == 6000.0, res


def test_dark_scene_hardware_only_distinguished() -> None:
    klog = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3120 raw_rgb=64/64/64 mean10=64 luma8=0 exp=4600 gain_q8=3840 awb=500/440 dgain_q8=208080
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3280 raw_rgb=64/64/64 mean10=64 luma8=0 exp=4600 gain_q8=3840 awb=500/440 dgain_q8=208080
""" + BASE_CLOSE
    parsed = grader.parse_camera_klog(klog, "", HEALTH_OK)
    res = grader.grade_obs11(parsed, shot_metrics={"luma_mean": 4.5, "lap_var": 2.1, "grad_l1": 0.5})
    assert res["verdict"] == "DARK_HARDWARE_ONLY", res
    assert res["obs11_ready"] is False, res
    assert res["scene_class"] == "dark", res
    assert not res["hard_failures"], res


def test_cpu_softisp_slow_fails_hard() -> None:
    # Real wave-phase53-v42-cam regression shape: raw10=0 and isp_us=333830
    klog = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=0 isp_us=333830 raw_rgb=64/64/64 mean10=64 luma8=0 exp=4600 gain_q8=927 awb=500/440 dgain_q8=208080
""" + BASE_CLOSE
    parsed = grader.parse_camera_klog(klog, "", HEALTH_OK)
    res = grader.grade_obs11(parsed)
    assert res["verdict"] == "FAIL", res
    assert any("raw10_not_active" in f for f in res["hard_failures"]), res
    assert any("isp_us_median" in f for f in res["hard_failures"]), res


def test_bright_awb_green_cast_and_saturation_rejected() -> None:
    klog = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3500 raw_rgb=990/1010/980 mean10=995 luma8=248 exp=300 gain_q8=256 awb=256/256 dgain_q8=256
""" + BASE_CLOSE
    parsed = grader.parse_camera_klog(klog, "", HEALTH_OK)
    res = grader.grade_obs11(parsed)
    assert res["verdict"] == "FAIL", res
    assert res["obs11_ready"] is False, res
    assert any("raw_green_saturated" in f for f in res["bright_failures"]), res
    assert any("awb_green_cast_collapse" in f for f in res["bright_failures"]), res
    assert any("luma8_overexposed" in f for f in res["bright_failures"]), res


def test_bright_blurry_or_green_shot_rejected() -> None:
    klog = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4000 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
""" + BASE_CLOSE
    parsed = grader.parse_camera_klog(klog, "", HEALTH_OK)
    shot = {
        "luma_mean": 120.0,
        "lap_var": 12.5,
        "grad_l1": 2.3,
        "green_over_r": 1.48,
        "green_over_b": 1.10,
        "clipped_white_ratio": 0.42,
    }
    res = grader.grade_obs11(parsed, shot_metrics=shot)
    assert res["verdict"] == "FAIL", res
    assert any("shot_blurry_lap_var" in f for f in res["bright_failures"]), res
    assert any("shot_green_cast_g_over_r" in f for f in res["bright_failures"]), res
    assert any("shot_clipped_white" in f for f in res["bright_failures"]), res


def test_crash_and_cli_exit_codes() -> None:
    klog_dark = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3400 raw_rgb=64/64/64 mean10=64 luma8=0 exp=4600 gain_q8=3840 awb=500/440 dgain_q8=208080
""" + BASE_CLOSE
    parsed = grader.parse_camera_klog(klog_dark, "", HEALTH_CRASH)
    res = grader.grade_obs11(parsed)
    assert res["verdict"] == "FAIL", res
    assert any("crashes=2" in f for f in res["hard_failures"]), res

    with tempfile.TemporaryDirectory(prefix="obs11-grader-test-") as td:
        p = Path(td)
        kfile = p / "klog.txt"
        hfile = p / "health.txt"
        out_json = p / "verdict.json"
        kfile.write_text(klog_dark)
        hfile.write_text(HEALTH_OK)
        # Without --require-bright, dark hardware pass returns 0 with obs11_ready=false
        cp0 = subprocess.run(
            [sys.executable, str(GRADER_PATH), "--klog", str(kfile), "--health", str(hfile), "--json-out", str(out_json)],
            capture_output=True, text=True, check=False,
        )
        assert cp0.returncode == 0, cp0.stdout + cp0.stderr
        j = json.loads(out_json.read_text())
        assert j["verdict"] == "DARK_HARDWARE_ONLY" and j["obs11_ready"] is False
        # With --require-bright, dark hardware pass returns 2
        cp2 = subprocess.run(
            [sys.executable, str(GRADER_PATH), "--klog", str(kfile), "--health", str(hfile), "--require-bright"],
            capture_output=True, text=True, check=False,
        )
        assert cp2.returncode == 2, cp2.stdout + cp2.stderr


def test_phase57_metal_buf2_exif_and_audio_telemetry() -> None:
    klog = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3900 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
""" + BASE_CLOSE
    ulog = (
        "Zizhan avcap18: METAL_ISP READY dev=PongAdrenoGPU out=960x720 post=1 mode=buf2 warmup_us=41200\n"
        "Zizhan avcap18: METAL_ISP frame#1 metal_us=6800 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#15 metal_us=5100 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#30 metal_us=4900 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: PHOTO_EXIF ori=6 pos=1 lid=0 win_ori=1 bytes=248912\n"
        "ZIZHAN_AUDIO_SESSION: WebKit.GPU retry_activate opts=0x0 err=-50 -> ok=1 err2=0\n"
    )
    parsed = grader.parse_camera_klog(klog, ulog, HEALTH_OK)
    res = grader.grade_obs11(parsed)
    assert res["verdict"] == "BRIGHT_PASS", res
    m = res["metrics"]
    assert m["metal_buf2_seen"] is True, m
    assert m["metal_modes"] == ["buf2"], m
    assert m["metal_warmup_us_max"] == 41200, m
    assert m["metal_frame1_us"] == 6800, m
    assert m["metal_us_p90"] == 6800, m
    assert m["photo_exif_hits"] == 1 and m["photo_exif_orientations"] == [6], m
    assert m["audio_retry_hits"] == 1 and m["audio_retry_ok"] == 1, m
    assert not any("jit_stall" in n for n in res["notes"]), res

    # Verify >=500 ms frame#1 JIT stall is surfaced as a diagnostic note
    ulog_stall = (
        "Zizhan avcap18: METAL_ISP READY dev=PongAdrenoGPU out=960x720 post=1 mode=buf2 warmup_us=0\n"
        "Zizhan avcap18: METAL_ISP frame#1 metal_us=612000 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#15 metal_us=5200 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
    )
    res_stall = grader.grade_obs11(grader.parse_camera_klog(klog, ulog_stall, HEALTH_OK))
    assert any("metal_frame1_jit_stall" in n for n in res_stall["notes"]), res_stall


def _make_rgb_png(width: int, height: int, px_fn) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            r, g, b = px_fn(x, y)
            row.extend([r & 0xFF, g & 0xFF, b & 0xFF])
        rows.append(bytes(row))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + chunk(b"IEND", b"")
    )


def test_v63_cam_daytime_signoff_and_guards() -> None:
    klog = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4200 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4100 raw_rgb=218/405/250 mean10=296 luma8=126 exp=460 gain_q8=300 awb=478/418 dgain_q8=256
""" + BASE_CLOSE
    ulog_ok = (
        "Zizhan avcap18: METAL_ISP READY dev=Turnip mode=buf2 out=960x720 post=1 warmup_us=18000\n"
        "Zizhan avcap18: METAL_ISP frame#1 metal_us=14200 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#15 metal_us=6100 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#30 metal_us=5900 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63\n"
        "Zizhan avcap18: PHOTO_EXIF ori=8 pos=1 lid=0 win_ori=1 bytes=248912\n"
        "ZIZHAN_STOCK_CAM: PHOTO_EXIF ori=8 lid=0 win_ori=-1\n"
    )
    shot_ok = {
        "luma_mean": 124.0,
        "lap_var": 280.0,
        "grad_l1": 21.5,
        "green_over_r": 1.02,
        "green_over_b": 1.05,
        "clipped_white_ratio": 0.01,
    }
    parsed = grader.parse_camera_klog(klog, ulog_ok, HEALTH_OK)
    res = grader.grade_obs11(parsed, shot_metrics=shot_ok, require_v63_cam=True)
    assert res["verdict"] == "BRIGHT_PASS" and res["obs11_ready"] is True, res
    m = res["metrics"]
    assert m["imx766_wm24_nonzero"] is True, m
    assert m["ov13b10_fallback_count"] == 0, m
    assert m["metal_buf2_seen"] is True, m
    assert m["photo_exif_hits"] == 2 and m["photo_exif_ori8_seen"] is True, m

    # wm24=0x0 MUST fail hard
    klog_wm0 = klog.replace("wm24=0x9f540000", "wm24=0x0")
    res_wm0 = grader.grade_obs11(grader.parse_camera_klog(klog_wm0, ulog_ok, HEALTH_OK), shot_metrics=shot_ok)
    assert res_wm0["verdict"] == "FAIL" and "imx766_ife0_wm24_zero" in res_wm0["hard_failures"], res_wm0

    # METAL_ISP CPU fallback MUST fail hard
    ulog_cpu_fb = ulog_ok + "Zizhan avcap18: METAL_ISP cb status=5 -> CPU fallback\n"
    res_fb = grader.grade_obs11(grader.parse_camera_klog(klog, ulog_cpu_fb, HEALTH_OK), shot_metrics=shot_ok)
    assert res_fb["verdict"] == "FAIL" and any("metal_isp_cpu_fallback" in f for f in res_fb["hard_failures"]), res_fb

    # Settled Metal ISP p90 >= 20000 us MUST fail hard even when median < 20000 us
    ulog_tail = (
        "Zizhan avcap18: METAL_ISP READY dev=PongAdrenoGPU out=960x720 post=1 mode=buf2 warmup_us=12000\n"
        "Zizhan avcap18: METAL_ISP frame#15 metal_us=5100 post=1 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#30 metal_us=5200 post=1 awb=1.87/1.63\n"
        "Zizhan avcap18: METAL_ISP frame#45 metal_us=25400 post=1 awb=1.87/1.63\n"
        "Zizhan avcap18: PHOTO_EXIF ori=8 pos=1 lid=0 win_ori=1 bytes=248912\n"
    )
    res_tail = grader.grade_obs11(grader.parse_camera_klog(klog, ulog_tail, HEALTH_OK), shot_metrics=shot_ok)
    assert res_tail["verdict"] == "FAIL" and any("metal_us_settled_p90" in f for f in res_tail["hard_failures"]), res_tail

    # Zero-byte or invalid EXIF orientation MUST fail hard
    ulog_zero = ulog_ok.replace("bytes=248912", "bytes=0")
    res_zero = grader.grade_obs11(grader.parse_camera_klog(klog, ulog_zero, HEALTH_OK), shot_metrics=shot_ok)
    assert res_zero["verdict"] == "FAIL" and "photo_exif_zero_bytes" in res_zero["hard_failures"], res_zero

    ulog_ori9 = ulog_ok.replace("ori=8", "ori=9")
    res_ori9 = grader.grade_obs11(grader.parse_camera_klog(klog, ulog_ori9, HEALTH_OK), shot_metrics=shot_ok)
    assert res_ori9["verdict"] == "FAIL" and any("photo_exif_invalid_ori=9" in f for f in res_ori9["hard_failures"]), res_ori9

    # require_v63_cam rejects missing ori=8, missing buf2, missing raw10_mode=2, or missing shot
    ulog_ori6 = ulog_ok.replace("ori=8", "ori=6")
    res_no_ori8 = grader.grade_obs11(grader.parse_camera_klog(klog, ulog_ori6, HEALTH_OK), shot_metrics=shot_ok, require_v63_cam=True)
    assert res_no_ori8["verdict"] == "FAIL" and any("v63_cam_missing_photo_exif_ori8" in f for f in res_no_ori8["hard_failures"]), res_no_ori8

    res_no_shot = grader.grade_obs11(parsed, shot_metrics=None, require_v63_cam=True)
    assert res_no_shot["verdict"] == "FAIL" and "missing_camera_screenshot" in res_no_shot["bright_failures"], res_no_shot


def test_imx766_vs_ov13b10_source_metadata_and_3lens_sweep() -> None:
    # Legitimate 3-lens sweep (1x IMX766 + 0.6x OV13B10 + front IMX596) MUST PASS
    klog_3lens = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4000 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
ZIZHAN_CAM_STREAM: OPEN PASS req_pos=4 hw_pos=4 res=1364x768->960x720 csiphy=1 cphy=0 addr=0x36 af_dac=0
ZIZHAN_CAM_ISP: req=4 hw=4 raw10=1 isp_us=2800 raw_rgb=200/380/230 mean10=280 luma8=118 exp=400 gain_q8=280 awb=480/420 dgain_q8=256
ZIZHAN_CAM_STREAM: OPEN PASS req_pos=2 hw_pos=2 res=1600x1200->960x720 csiphy=3 cphy=0 addr=0x10 af_dac=0
ZIZHAN_CAM_ISP: req=2 hw=2 raw10=1 isp_us=3100 raw_rgb=205/385/235 mean10=285 luma8=120 exp=410 gain_q8=290 awb=485/415 dgain_q8=256
""" + BASE_CLOSE
    res_3 = grader.grade_obs11(grader.parse_camera_klog(klog_3lens, "", HEALTH_OK))
    assert res_3["verdict"] == "BRIGHT_PASS", res_3

    # Silent fallback req_pos=1 -> hw_pos=4 (without fallback text) MUST FAIL hard
    klog_silent_fb = BASE_LOCK + """
ZIZHAN_CAM_STREAM: OPEN PASS req_pos=1 hw_pos=4 res=1364x768->960x720 csiphy=1 cphy=0 addr=0x36 af_dac=0
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4000 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
ZIZHAN_CAM_ISP: req=1 hw=4 raw10=1 isp_us=2800 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
""" + BASE_CLOSE
    res_sfb = grader.grade_obs11(grader.parse_camera_klog(klog_silent_fb, "", HEALTH_OK))
    assert res_sfb["verdict"] == "FAIL", res_sfb
    assert any("imx766_req1_routed_to_other_hw" in f for f in res_sfb["hard_failures"]), res_sfb
    assert any("imx766_isp_req1_routed_to_other_hw" in f for f in res_sfb["hard_failures"]), res_sfb


def test_dark_vs_bright_boundaries_and_af_degradation() -> None:
    klog_dark = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3200 raw_rgb=64/64/64 mean10=64 luma8=0 exp=4600 gain_q8=3840 awb=500/440 dgain_q8=208080
""" + BASE_CLOSE
    # Corrupted NaN or negative shot metrics on a dark scene MUST FAIL (never silently DARK_HARDWARE_ONLY)
    for bad_dark_shot in (
        {"luma_mean": float("nan"), "lap_var": 10.0, "grad_l1": 1.0},
        {"luma_mean": -5.0, "lap_var": 10.0, "grad_l1": 1.0},
        {"luma_mean": 5.0, "lap_var": float("inf"), "grad_l1": 1.0},
        {"luma_mean": 5.0, "clipped_white_ratio": 1.5},
    ):
        res_bd = grader.grade_obs11(grader.parse_camera_klog(klog_dark, "", HEALTH_OK), shot_metrics=bad_dark_shot)
        assert res_bd["verdict"] == "FAIL" and any("invalid_shot_metric" in f for f in res_bd["hard_failures"]), (bad_dark_shot, res_bd)

    # Exact bright threshold boundary: luma8=35, mean10=96 passes bright check
    klog_edge_bright = BASE_LOCK + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4000 raw_rgb=120/200/130 mean10=96 luma8=35 exp=900 gain_q8=512 awb=480/416 dgain_q8=256
""" + BASE_CLOSE
    res_eb = grader.grade_obs11(grader.parse_camera_klog(klog_edge_bright, "", HEALTH_OK))
    assert res_eb["verdict"] == "BRIGHT_PASS" and res_eb["scene_class"] == "bright", res_eb

    # AF sharpness=0 on bright scene MUST FAIL; on dark scene remains DARK_HARDWARE_ONLY
    klog_af0_bright = BASE_LOCK.replace("sharpness=1840 min_sharpness=410", "sharpness=0 min_sharpness=0") + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4000 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256
""" + BASE_CLOSE
    res_af0 = grader.grade_obs11(grader.parse_camera_klog(klog_af0_bright, "", HEALTH_OK))
    assert res_af0["verdict"] == "FAIL" and "af_sharpness_collapsed=0" in res_af0["bright_failures"], res_af0

    klog_af0_dark = BASE_LOCK.replace("sharpness=1840 min_sharpness=410", "sharpness=0 min_sharpness=0") + """
ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3200 raw_rgb=64/64/64 mean10=64 luma8=0 exp=4600 gain_q8=3840 awb=500/440 dgain_q8=208080
""" + BASE_CLOSE
    res_af0_d = grader.grade_obs11(grader.parse_camera_klog(klog_af0_dark, "", HEALTH_OK))
    assert res_af0_d["verdict"] == "DARK_HARDWARE_ONLY", res_af0_d


def test_corrupt_truncated_tiny_and_valid_image_defense() -> None:
    with tempfile.TemporaryDirectory(prefix="obs11-img-guard-") as td:
        p = Path(td)
        valid_png = _make_rgb_png(
            64,
            64,
            lambda x, y: (210, 205, 200) if ((x // 2 + y // 2) % 2 == 0) else (45, 45, 50),
        )
        good_file = p / "good.png"
        good_file.write_bytes(valid_png)

        empty_file = p / "empty.png"
        empty_file.write_bytes(b"")

        trunc_png = p / "trunc.png"
        trunc_png.write_bytes(valid_png[:-16])

        crc_bad_png = bytearray(valid_png)
        crc_bad_png[-1] ^= 0xFF
        crc_file = p / "badcrc.png"
        crc_file.write_bytes(bytes(crc_bad_png))

        tiny_file = p / "tiny.png"
        tiny_file.write_bytes(_make_rgb_png(4, 4, lambda x, y: (120, 120, 120)))

        trunc_jpg = p / "trunc.jpg"
        trunc_jpg.write_bytes(b"\xff\xd8\xff\xe0" + b"\x11" * 120)

        garbage_file = p / "garbage.png"
        garbage_file.write_text("<html>500 error</html>", encoding="utf-8")

        for bad_path, expected_substr in (
            (empty_file, "empty image"),
            (trunc_png, "truncated_png"),
            (crc_file, "corrupt_png_crc"),
            (tiny_file, "image_too_small"),
            (trunc_jpg, "truncated_jpeg_missing_eoi"),
            (garbage_file, "unsupported_or_corrupt_image_header"),
        ):
            m_err = grader.analyze_png_metrics(bad_path)
            assert "error" in m_err and expected_substr in m_err["error"], (bad_path.name, m_err)

        # Valid 64x64 crisp PNG passes analyze_png_metrics + CLI --require-v63-cam --require-bright
        m_good = grader.analyze_png_metrics(good_file)
        assert "error" not in m_good, m_good
        assert 35.0 <= m_good["luma_mean"] <= 230.0, m_good
        assert m_good["lap_var"] >= 60.0 and m_good["grad_l1"] >= 6.0, m_good

        # Pure-stdlib PNG fallback (simulating Linux CI without ffprobe/ffmpeg) matches exactly
        orig_find = grader._find_media_tool
        try:
            grader._find_media_tool = lambda _name: None
            m_stdlib = grader.analyze_png_metrics(good_file)
        finally:
            grader._find_media_tool = orig_find
        assert m_stdlib == m_good, (m_stdlib, m_good)

        kfile = p / "v63-bright.klog"
        kfile.write_text(
            BASE_LOCK
            + "ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4100 raw_rgb=215/402/248 mean10=294 luma8=124 exp=460 gain_q8=300 awb=480/416 dgain_q8=256\n"
            + BASE_CLOSE,
            encoding="utf-8",
        )
        ufile = p / "v63-user.log"
        ufile.write_text(
            "Zizhan avcap18: METAL_ISP READY dev=PongAdrenoGPU out=960x720 post=1 mode=buf2 warmup_us=15000\n"
            "Zizhan avcap18: METAL_ISP frame#15 metal_us=5200 post=1 awb=1.87/1.63\n"
            "Zizhan avcap18: METAL_ISP frame#30 metal_us=5400 post=1 awb=1.87/1.63\n"
            "Zizhan avcap18: PHOTO_EXIF ori=8 pos=1 lid=0 win_ori=1 bytes=248912\n",
            encoding="utf-8",
        )
        hfile = p / "health.txt"
        hfile.write_text(HEALTH_OK, encoding="utf-8")

        cp_ok = subprocess.run(
            [
                sys.executable, str(GRADER_PATH),
                "--klog", str(kfile),
                "--userland-log", str(ufile),
                "--health", str(hfile),
                "--shot", str(good_file),
                "--require-v63-cam",
                "--require-bright",
            ],
            capture_output=True, text=True, check=False,
        )
        assert cp_ok.returncode == 0, cp_ok.stdout + cp_ok.stderr
        assert json.loads(cp_ok.stdout)["verdict"] == "BRIGHT_PASS"

        # Truncated PNG via CLI MUST exit 1 (FAIL)
        cp_bad = subprocess.run(
            [
                sys.executable, str(GRADER_PATH),
                "--klog", str(kfile),
                "--userland-log", str(ufile),
                "--health", str(hfile),
                "--shot", str(trunc_png),
                "--require-v63-cam",
                "--require-bright",
            ],
            capture_output=True, text=True, check=False,
        )
        assert cp_bad.returncode == 1, cp_bad.stdout + cp_bad.stderr
        assert json.loads(cp_bad.stdout)["verdict"] == "FAIL"


def main() -> int:
    test_bright_scene_pass()
    test_dark_scene_hardware_only_distinguished()
    test_cpu_softisp_slow_fails_hard()
    test_bright_awb_green_cast_and_saturation_rejected()
    test_bright_blurry_or_green_shot_rejected()
    test_crash_and_cli_exit_codes()
    test_phase57_metal_buf2_exif_and_audio_telemetry()
    test_v63_cam_daytime_signoff_and_guards()
    test_imx766_vs_ov13b10_source_metadata_and_3lens_sweep()
    test_dark_vs_bright_boundaries_and_af_degradation()
    test_corrupt_truncated_tiny_and_valid_image_defense()
    print("PASS: obs11-camera-grader (11/11 tests: bright PASS, dark hardware distinction, latency/AWB/sharpness/crash/Phase57+v63-cam/IMX766-vs-OV13B10/AF/corrupt-image gates)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
