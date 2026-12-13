#!/usr/bin/env python3
"""Host regression tests for OBS-11 bright-scene camera grader."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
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


def main() -> int:
    test_bright_scene_pass()
    test_dark_scene_hardware_only_distinguished()
    test_cpu_softisp_slow_fails_hard()
    test_bright_awb_green_cast_and_saturation_rejected()
    test_bright_blurry_or_green_shot_rejected()
    test_crash_and_cli_exit_codes()
    test_phase57_metal_buf2_exif_and_audio_telemetry()
    print("PASS: obs11-camera-grader (7/7 tests: bright PASS, dark hardware distinction, latency/AWB/sharpness/crash/Phase57 buf2+EXIF+audio gates)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
