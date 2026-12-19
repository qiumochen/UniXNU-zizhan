#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline host unit tests for tools/zizhan/mac/zizhan-audio-timeline.py."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
TOOL_PATH = REPO / "tools/zizhan/mac/zizhan-audio-timeline.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("zizhan_audio_timeline", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HAL_MOUNT_OK_LINES = [
    "Pong RAM: 5 owned banks, 9983 MiB managed before kernel reservations",
    "Pong init: Darwin24 board HAL view result=0 errno=0",
    "Dec 18 03:48:18  audiomxd[88] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted",
    "Dec 18 03:48:18  audiomxd[88] <Notice>: ZizhanAudio HAL: routing mode=builtin-codec",
    "Dec 18 03:48:18  audiomxd[88] <Notice>: ZizhanAudio HAL: AudioServerPlugIn initialized connected=1",
    "Dec 18 03:48:20  audiomxd[88] <Notice>: ZizhanAudio HAL: property object=2 selector=aerU scope=676c6f62 error=2003332927",
    "Dec 18 03:48:20  audiomxd[88] <Notice>: ZizhanAudio HAL: mute set object=7 muted=1 pid=0",
    "Dec 18 03:48:20  audiomxd[88] <Notice>: ZizhanAudio HAL: volume set scalar=1.0000 db=0.00",
    "Dec 18 03:48:20  audiomxd[88] <Notice>: ZizhanAudio HAL: mute set object=7 muted=0 pid=0",
    "ZIZHAN_AUDIO_DAEMON: session=1 start anchor=1556683876 capture=1 audio_output=0",
    "Dec 18 03:48:31  audiomxd[88] <Notice>: ZizhanAudio HAL: StartIO result=0 client=76 users=1",
    "ZIZHAN_AUDIO_DAEMON: session=1 PASS has_out=1 in_active=1 submitted=384 completed=384 frames=184320 nonzero=42009 max_abs=1369 max_lr=1369/1369 starved=0",
    "Dec 18 03:48:35  audiomxd[88] <Notice>: ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=184 read_in=0",
]

COLD_BLOCKED_TAIL_LINES = [
    "2026-12-18 03:49:15.881 E VIDEO-MediaControl_Debug [audioroute] # Audio Route Updated: Speaker, Volume: 0.5, Latency: 0.304",
    "ZIZHAN_AUDIO_SESSION: KumoneIOS category=AVAudioSessionCategoryPlayback mode=AVAudioSessionModeDefault route_policy=1->0 ok=1",
    "ZIZHAN_AUDIO_SESSION: KumoneIOS setActive=1 opts=0x0 ok=1 err=0",
    "ZIZHAN_AUDIO_SESSION: KumoneIOS bg_deactivate ok=1 err=0",
    "ZIZHAN_AUDIO_SESSION: com.apple.WebKit.GPU category=AVAudioSessionCategoryAmbient mode=AVAudioSessionModeDefault route_policy=0->0 ok=1",
    "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x20000000 ok=1 err=0",
    "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x20000000 ok=1 err=0",
    "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0",
    "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 ok=1 err=0",
    "SDL_MonitorGetErrorInternal[PlayProblem] block 6116 ms",
    "[265548]decode clock 0.093 serial 1 audio size 4096",
    "SDL_MonitorGetErrorInternal[PlayProblem] block 3114 ms",
    "[268669]decode clock 0.372 serial 1 audio size 4096",
    "SDL_MonitorGetErrorInternal[PlayProblem] block 3070 ms",
    "[271749]decode clock 0.650 serial 1 audio size 4096",
    "ZIZHAN_AUDIO_SESSION: bili-universal bg_deactivate ok=0 err=560030580",
    "ZIZHAN_OUTER_FOLD: closed clock 12-18 03:52 batt=100 chg=0",
    "Pong keys HID: key=0 down=1 sent=1",
    "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=6329700714 capture=1 audio_output=0",
    "Dec 18 03:52:19  audiomxd[88] <Notice>: ZizhanAudio HAL: StartIO result=0 client=76 users=1",
    "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 in_active=1 submitted=11 completed=11 frames=5280 nonzero=4642 max_abs=1066 max_lr=1066/1066 starved=0",
    "Dec 18 03:52:19  audiomxd[88] <Notice>: ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=10 read_in=0",
]

HEALTHY_TAIL_LINES = [
    "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0",
    "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=2244541060 capture=1 audio_output=0",
    "Dec 18 04:55:10  audiomxd[85] <Notice>: ZizhanAudio HAL: StartIO result=0 client=76 users=1",
    "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 in_active=1 submitted=2809 completed=2809 frames=1348320 nonzero=1011969 max_abs=12851 max_lr=12851/12851 starved=0",
    "Dec 18 04:55:40  audiomxd[85] <Notice>: ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=1320 read_in=0",
    "ZIZHAN_AUDIO_SESSION: bili-universal bg_deactivate ok=1 err=0",
    # Interleaved mid-line daemon start (seen in real console ring dumps)
    "Dec 18 04:57:37  audiomxd[85] <Notice>: ZizhanAudio HAL: host clock adjustment rZIZHAN_AUDIO_DAEMON: session=3 start anchor=5898621655 capture=1 audio_output=0",
    "Dec 18 04:57:37  audiomxd[85] <Notice>: ZizhanAudio HAL: StartIO result=0 client=76 users=1",
    "ZIZHAN_AUDIO_DAEMON: session=3 PASS has_out=1 in_active=1 submitted=8083 completed=8083 frames=3879840 nonzero=2176124 max_abs=13058 max_lr=13058/13058 starved=0",
    "Dec 18 04:58:58  audiomxd[85] <Notice>: ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=3793 read_in=0",
    "ZIZHAN_AUDIO_DAEMON: session=4 start anchor=7471512357 capture=1 audio_output=0",
    "Dec 18 04:58:59  audiomxd[85] <Notice>: ZizhanAudio HAL: StartIO result=0 client=76 users=1",
]


class AudioTimelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_tool()

    def test_hal_not_mounted_bindfs_failed(self) -> None:
        lines = [
            "Pong init: Darwin24 board HAL view result=-1 errno=1",
            "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 ok=1 err=0",
            "SDL_MonitorGetErrorInternal[PlayProblem] block 6143 ms",
        ]
        rep = self.mod.analyze_klog_lines(lines, input_name="synth-bindfs-fail")
        self.assertEqual(rep["diagnosis"]["verdict"], "hal_not_mounted")
        self.assertTrue(rep["diagnosis"]["hal_not_mounted"])
        self.assertFalse(rep["hal_mount"]["bindfs_ok"])
        self.assertTrue(rep["hal_mount"]["bindfs_failed"])
        self.assertEqual(rep["hal_mount"]["bindfs_result"], -1)
        self.assertEqual(rep["hal_mount"]["bindfs_errno"], 1)
        self.assertFalse(rep["hal_mount"]["audio_hal_loaded"])

    def test_hal_not_mounted_plugin_missing(self) -> None:
        lines = [
            "Pong init: Darwin24 board HAL view result=0 errno=0",
            "Dec 18 03:48:18  audiomxd[88] <Notice>: starting audio daemon",
        ]
        rep = self.mod.analyze_klog_lines(lines, input_name="synth-plugin-missing")
        self.assertEqual(rep["diagnosis"]["verdict"], "hal_not_mounted")
        self.assertTrue(rep["hal_mount"]["bindfs_ok"])
        self.assertFalse(rep["hal_mount"]["audio_hal_loaded"])

    def test_cold_startio_blocked_full_evidence(self) -> None:
        lines = HAL_MOUNT_OK_LINES + COLD_BLOCKED_TAIL_LINES
        rep = self.mod.analyze_klog_lines(lines, input_name="synth-cold-blocked")

        self.assertEqual(rep["diagnosis"]["verdict"], "cold_startio_blocked")
        self.assertTrue(rep["diagnosis"]["cold_startio_blocked"])
        self.assertTrue(rep["hal_mount"]["bindfs_ok"])
        self.assertTrue(rep["hal_mount"]["audio_hal_loaded"])
        self.assertEqual(rep["hal_mount"]["routing_mode"], "builtin-codec")
        self.assertEqual(len(rep["hal_mount"]["mute_transitions"]), 2)
        self.assertEqual(
            [m["muted"] for m in rep["hal_mount"]["mute_transitions"]], [1, 0]
        )
        self.assertEqual(rep["hal_mount"]["audio_routes"][0]["route"], "Speaker")
        self.assertEqual(rep["hal_mount"]["unimplemented_selectors"][0]["selector"], "aerU")

        ds = rep["daemon_summary"]
        self.assertEqual(ds["playback_pass_count"], 0)
        self.assertEqual(ds["system_sound_pass_count"], 2)
        self.assertEqual(ds["hal_startio_count"], 2)
        self.assertEqual(ds["hal_stopio_count"], 2)

        av = rep["av_session_events"]
        self.assertEqual(av["totals"]["category_ambient_count"], 1)
        self.assertEqual(av["totals"]["category_playback_count"], 1)
        self.assertEqual(av["totals"]["opts_0x20000000_unreleased_total"], 2)
        self.assertEqual(av["totals"]["bg_deactivate_err_busy_total"], 1)
        self.assertEqual(
            av["by_process"]["bili-universal"]["bg_deactivate_err_busy_count"], 1
        )
        self.assertEqual(
            av["by_process"]["mediaplaybackd"]["opts_0x20000000_unreleased_count"], 2
        )

        pp = rep["play_problems"]
        self.assertEqual(pp["play_problem_count"], 3)
        self.assertEqual(pp["severe_block_count"], 3)
        self.assertEqual(pp["max_block_ms"], 6116)
        self.assertEqual(pp["decode_clock_stall_pairs"], 2)
        self.assertTrue(pp["decode_clock_stalled"])
        self.assertEqual(pp["system_sounds_lock_click_count"], 1)

    def test_startio_healthy_interleaved_and_open_session(self) -> None:
        lines = HAL_MOUNT_OK_LINES + HEALTHY_TAIL_LINES
        rep = self.mod.analyze_klog_lines(lines, input_name="synth-healthy")

        self.assertEqual(rep["diagnosis"]["verdict"], "startio_healthy")
        self.assertTrue(rep["diagnosis"]["startio_healthy"])
        ds = rep["daemon_summary"]
        self.assertEqual(ds["playback_pass_count"], 2)
        self.assertEqual(ds["playback_stereo_pass_count"], 2)
        self.assertEqual(ds["system_sound_pass_count"], 1)
        self.assertEqual(ds["started_only_count"], 1)
        self.assertEqual(ds["max_playback_nonzero"], 2176124)
        self.assertEqual(ds["max_lr_peak"], [13058, 13058])
        self.assertEqual(ds["starved_total"], 0)
        # Verify interleaved line was parsed for session 3
        s3 = [s for s in rep["daemon_sessions"] if s["session"] == 3][0]
        self.assertIsNotNone(s3["start_line"])
        self.assertEqual(s3["kind"], "playback")
        self.assertEqual(s3["write_mix"], 3793)

    def test_startio_degraded_and_boundary_verdicts(self) -> None:
        starved_lines = HAL_MOUNT_OK_LINES + [
            "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 ok=1 err=0",
            "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=100 capture=1 audio_output=0",
            "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 frames=48000 nonzero=12000 max_lr=1000/1000 starved=4",
        ]
        rep_deg = self.mod.analyze_klog_lines(starved_lines, input_name="synth-starved")
        self.assertEqual(rep_deg["diagnosis"]["verdict"], "startio_degraded")

        rep_no_pb = self.mod.analyze_klog_lines(
            HAL_MOUNT_OK_LINES, input_name="synth-boot-only"
        )
        self.assertEqual(rep_no_pb["diagnosis"]["verdict"], "no_playback_exercised")

        rep_empty = self.mod.analyze_klog_lines(
            ["kernel boot line 1", "kernel boot line 2"], input_name="synth-empty"
        )
        self.assertEqual(rep_empty["diagnosis"]["verdict"], "insufficient_log")

    def test_directory_stitching_superset_overlap_and_disjoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1) Superset (full starts with exact copy of early) + NUL byte resilience
            d_sup = root / "wave-superset"
            d_sup.mkdir()
            (d_sup / "klog-boot-early.txt").write_bytes(
                ("\n".join(HAL_MOUNT_OK_LINES) + "\n").encode("utf-8") + b"\x00"
            )
            (d_sup / "klog-full.txt").write_bytes(
                ("\n".join(HAL_MOUNT_OK_LINES + HEALTHY_TAIL_LINES) + "\n").encode("utf-8")
                + b"\x00\x00"
            )
            rep_sup = self.mod.analyze_path(d_sup)
            self.assertEqual(
                rep_sup["source_files"], ["klog-boot-early.txt", "klog-full.txt"]
            )
            self.assertEqual(rep_sup["dedup_dropped_lines"], len(HAL_MOUNT_OK_LINES))
            self.assertEqual(rep_sup["daemon_summary"]["playback_pass_count"], 2)
            self.assertEqual(rep_sup["hal_mount"]["factory_accepted_count"], 1)

            # 2) Partial tail-head overlap (ring-wrapped full log)
            d_ov = root / "wave-overlap"
            d_ov.mkdir()
            overlap_slice = HAL_MOUNT_OK_LINES[-6:]
            (d_ov / "klog-boot-early.txt").write_text(
                "\n".join(HAL_MOUNT_OK_LINES) + "\n", encoding="utf-8"
            )
            (d_ov / "klog-full.txt").write_text(
                "\n".join(overlap_slice + COLD_BLOCKED_TAIL_LINES) + "\n",
                encoding="utf-8",
            )
            rep_ov = self.mod.analyze_path(d_ov)
            self.assertEqual(rep_ov["dedup_dropped_lines"], len(overlap_slice))
            self.assertEqual(rep_ov["diagnosis"]["verdict"], "cold_startio_blocked")
            self.assertEqual(rep_ov["hal_mount"]["factory_accepted_count"], 1)

            # 3) Disjoint early + full (preserves bindfs from early & StartIO from full)
            d_dis = root / "wave-disjoint"
            d_dis.mkdir()
            (d_dis / "klog-boot-early.txt").write_text(
                "\n".join(HAL_MOUNT_OK_LINES) + "\n", encoding="utf-8"
            )
            (d_dis / "klog-full.txt").write_text(
                "\n".join(HEALTHY_TAIL_LINES) + "\n", encoding="utf-8"
            )
            rep_dis = self.mod.analyze_path(d_dis)
            self.assertEqual(rep_dis["dedup_dropped_lines"], 0)
            self.assertEqual(rep_dis["diagnosis"]["verdict"], "startio_healthy")
            self.assertTrue(rep_dis["hal_mount"]["bindfs_ok"])

    def test_cli_single_compare_json_and_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dir_a = root / "wave-a-blocked"
            dir_b = root / "wave-b-healthy"
            dir_a.mkdir()
            dir_b.mkdir()
            (dir_a / "klog-delivery-gate.txt").write_text(
                "\n".join(HAL_MOUNT_OK_LINES + COLD_BLOCKED_TAIL_LINES) + "\n",
                encoding="utf-8",
            )
            (dir_b / "klog-bisect.txt").write_text(
                "\n".join(HAL_MOUNT_OK_LINES + HEALTHY_TAIL_LINES) + "\n",
                encoding="utf-8",
            )

            # Single JSON output
            proc_single = subprocess.run(
                [sys.executable, str(TOOL_PATH), str(dir_a), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            data_a = json.loads(proc_single.stdout)
            self.assertEqual(data_a["diagnosis"]["verdict"], "cold_startio_blocked")
            # Ensure sanitized schema does not leak parent temp directory path
            self.assertEqual(data_a["input_name"], "wave-a-blocked")
            self.assertNotIn(str(root), proc_single.stdout)

            # Compare JSON output
            proc_cmp = subprocess.run(
                [sys.executable, str(TOOL_PATH), "--compare", str(dir_a), str(dir_b), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            cmp_data = json.loads(proc_cmp.stdout)
            self.assertEqual(
                cmp_data["delta"]["verdict_transition"],
                "cold_startio_blocked -> startio_healthy",
            )
            self.assertEqual(cmp_data["delta"]["playback_pass_delta"], 2)
            self.assertEqual(cmp_data["delta"]["decode_clock_stall_pairs_delta"], -2)
            self.assertNotIn(str(root), proc_cmp.stdout)

            # Human-readable compare output
            proc_txt = subprocess.run(
                [sys.executable, str(TOOL_PATH), "--compare", str(dir_a), str(dir_b)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("cold_startio_blocked -> startio_healthy", proc_txt.stdout)
            self.assertIn("playback_startio_pass: 0 -> 2 (+2)", proc_txt.stdout)

            # Missing path returns exit code 2
            proc_missing = subprocess.run(
                [sys.executable, str(TOOL_PATH), str(root / "does-not-exist")],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_missing.returncode, 2)

    def test_r12_prewarm_stripped_skipped_and_start_probe_parsing(self) -> None:
        # Case 1: R12 mode=0 default fix (opts=0x20000000->0x0 stripped under both
        # ZIZHAN_AVAS and ZIZHAN_AUDIO_SESSION prefixes) + fast rc=0 start probe
        r12_mode0_lines = HAL_MOUNT_OK_LINES + [
            "ZIZHAN_AVAS: mediaplaybackd setActive=1 opts=0x20000000->0x0 ok=1 err=0",
            "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x20000001->0x1 ok=1 err=0",
            "ZIZHAN_AVAS: bili-universal setActive=1 opts=0x0->0x0 ok=1 err=0",
            "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=0 (0x0) dt_ms=14 avas_active=1",
            "ZIZHAN_AUDIO_START_PROBE: com.apple.WebKit.GPU fn=AudioOutputUnitStart rc=0 (0x0) dt_ms=8 avas_active=1",
            "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=2244541060 capture=1 audio_output=0",
            "Dec 18 10:15:10  audiomxd[85] <Notice>: ZizhanAudio HAL: StartIO result=0 client=76 users=1",
            "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 in_active=1 submitted=2809 completed=2809 frames=1348320 nonzero=1011969 max_abs=12851 max_lr=12851/12851 starved=0",
            "Dec 18 10:15:40  audiomxd[85] <Notice>: ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=1320 read_in=0",
        ]
        rep0 = self.mod.analyze_klog_lines(r12_mode0_lines, input_name="synth-r12-mode0")
        self.assertEqual(rep0["diagnosis"]["verdict"], "startio_healthy")
        av0 = rep0["av_session_events"]
        self.assertEqual(av0["totals"]["prewarm_stripped_total"], 2)
        self.assertEqual(av0["totals"]["prewarm_skipped_total"], 0)
        # Stripped 0x20000000->0x0 must NOT be counted as unreleased prewarm!
        self.assertEqual(av0["totals"]["opts_0x20000000_total"], 0)
        self.assertEqual(av0["totals"]["opts_0x20000000_unreleased_total"], 0)
        self.assertEqual(av0["by_process"]["mediaplaybackd"]["prewarm_stripped_count"], 2)
        self.assertEqual(av0["by_process"]["bili-universal"]["set_active_1_count"], 1)

        sp0 = rep0["start_probes"]
        self.assertEqual(sp0["total_count"], 2)
        self.assertEqual(sp0["ok_count"], 2)
        self.assertEqual(sp0["fast_ok_count"], 2)
        self.assertEqual(sp0["err_66681_count"], 0)
        self.assertEqual(sp0["max_dt_ms"], 14)
        self.assertEqual(sp0["by_fn"]["AudioQueueStart"]["ok_count"], 1)
        self.assertEqual(sp0["by_fn"]["AudioOutputUnitStart"]["ok_count"], 1)

        txt0 = self.mod.format_report_text(rep0)
        self.assertIn("prewarm_stripped=2 prewarm_skipped=0", txt0)
        self.assertIn("StartProbes  : total=2 ok=2 (fast<50ms=2) err=0 err_66681=0 max_dt=14ms", txt0)

        # Case 2: R12 mode=2 fallback (skipped_prewarm=1)
        r12_mode2_lines = HAL_MOUNT_OK_LINES + [
            "ZIZHAN_AVAS: mediaplaybackd setActive=1 opts=0x20000000 skipped_prewarm=1 mode=2",
            "ZIZHAN_AVAS: bili-universal setActive=1 opts=0x0->0x0 ok=1 err=0",
            "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=0 (0x0) dt_ms=11 avas_active=1",
            "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=2244541060 capture=1 audio_output=0",
            "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 frames=480000 nonzero=350000 max_lr=9000/9100 starved=0",
        ]
        rep2 = self.mod.analyze_klog_lines(r12_mode2_lines, input_name="synth-r12-mode2")
        self.assertEqual(rep2["diagnosis"]["verdict"], "startio_healthy")
        self.assertEqual(rep2["av_session_events"]["totals"]["prewarm_skipped_total"], 1)
        self.assertEqual(rep2["av_session_events"]["totals"]["opts_0x20000000_unreleased_total"], 0)
        self.assertEqual(rep2["av_session_events"]["by_process"]["mediaplaybackd"]["prewarm_skipped_count"], 1)

        # Case 3: R12 rollback mode=1 (opts=0x20000000->0x20000000 NOT stripped) + -66681 timeout
        r12_rollback_lines = HAL_MOUNT_OK_LINES + [
            "ZIZHAN_AVAS: mediaplaybackd setActive=1 opts=0x20000000->0x20000000 ok=1 err=0",
            "ZIZHAN_AVAS: bili-universal setActive=1 opts=0x0->0x0 ok=1 err=0",
            "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3005 avas_active=1",
            "SDL_MonitorGetErrorInternal[PlayProblem] block 3070 ms",
        ]
        rep_rb = self.mod.analyze_klog_lines(r12_rollback_lines, input_name="synth-r12-rollback")
        self.assertEqual(rep_rb["diagnosis"]["verdict"], "cold_startio_blocked")
        self.assertEqual(rep_rb["av_session_events"]["totals"]["prewarm_stripped_total"], 0)
        self.assertEqual(rep_rb["av_session_events"]["totals"]["opts_0x20000000_unreleased_total"], 1)
        self.assertEqual(rep_rb["start_probes"]["err_66681_count"], 1)
        self.assertEqual(rep_rb["start_probes"]["timeout_3s_count"], 1)
        self.assertTrue(
            any("audio_start_probe_err_66681=1" in r for r in rep_rb["diagnosis"]["reasons"])
        )

        # Case 4: Partial playback success (e.g. Safari passed) but Bilibili still hits -66681 -> startio_degraded
        r12_partial_lines = r12_mode0_lines + [
            "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3004 avas_active=1",
        ]
        rep_part = self.mod.analyze_klog_lines(r12_partial_lines, input_name="synth-r12-partial-66681")
        self.assertEqual(rep_part["diagnosis"]["verdict"], "startio_degraded")
        self.assertEqual(rep_part["start_probes"]["err_66681_count"], 1)

        # Compare R12 rollback vs R12 mode=0 fix
        cmp = self.mod.compare_reports(rep_rb, rep0)
        self.assertEqual(cmp["delta"]["opts_0x20000000_unreleased_delta"], -1)
        self.assertEqual(cmp["delta"]["prewarm_stripped_delta"], 2)
        self.assertEqual(cmp["delta"]["start_probe_err_66681_delta"], -1)

    def test_phase97c_live_ui_compat18_log_formats(self) -> None:
        # Exact Phase 97C ui_compat18.c mode=0 (prewarm_stripped=0x20000000->0x0)
        p97c_mode0 = HAL_MOUNT_OK_LINES + [
            "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0",
            "ZIZHAN_AUDIO_SESSION: bili-universal setActive=1 opts=0x0 ok=1 err=0",
            "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=0 (0x0) dt_ms=11 avas_active=1",
            "ZIZHAN_AUDIO_DAEMON: session=2 start anchor=2244541060 capture=1 audio_output=0",
            "Dec 18 10:20:10  audiomxd[85] <Notice>: ZizhanAudio HAL: StartIO result=0 client=76 users=1",
            "ZIZHAN_AUDIO_DAEMON: session=2 PASS has_out=1 in_active=1 submitted=2809 completed=2809 frames=1348320 nonzero=1011969 max_abs=12851 max_lr=12851/12851 starved=0",
            "Dec 18 10:20:40  audiomxd[85] <Notice>: ZizhanAudio HAL: StopIO users=0 out_active=1 in_active=0 write_mix=1320 read_in=0",
        ]
        rep0 = self.mod.analyze_klog_lines(p97c_mode0, input_name="synth-p97c-mode0")
        self.assertEqual(rep0["diagnosis"]["verdict"], "startio_healthy")
        av0 = rep0["av_session_events"]
        self.assertEqual(av0["totals"]["prewarm_stripped_total"], 1)
        self.assertEqual(av0["totals"]["prewarm_skipped_total"], 0)
        self.assertEqual(av0["totals"]["opts_0x20000000_total"], 0)
        self.assertEqual(av0["totals"]["opts_0x20000000_unreleased_total"], 0)
        self.assertEqual(av0["by_process"]["mediaplaybackd"]["prewarm_stripped_count"], 1)
        self.assertEqual(av0["by_process"]["mediaplaybackd"]["set_active_1_count"], 1)
        self.assertEqual(rep0["start_probes"]["ok_count"], 1)
        self.assertEqual(rep0["start_probes"]["fast_ok_count"], 1)

        # Exact Phase 97C ui_compat18.c mode=2 (skipped_prewarm=1 raw_opts=0x20000000 mode=2)
        # Verify it is NOT double-counted as a normal setActive=1 or playback_client_activations!
        p97c_mode2_only_skip = HAL_MOUNT_OK_LINES + [
            "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 skipped_prewarm=1 raw_opts=0x20000000 mode=2",
        ]
        rep2_only = self.mod.analyze_klog_lines(p97c_mode2_only_skip, input_name="synth-p97c-mode2-skip-only")
        self.assertEqual(rep2_only["diagnosis"]["verdict"], "no_playback_exercised")
        av2_only = rep2_only["av_session_events"]
        self.assertEqual(av2_only["totals"]["prewarm_skipped_total"], 1)
        self.assertEqual(av2_only["totals"]["set_active_1_total"], 0)
        self.assertEqual(av2_only["totals"]["playback_client_activations"], 0)
        self.assertEqual(av2_only["totals"]["opts_0x20000000_unreleased_total"], 0)
        self.assertEqual(av2_only["by_process"]["mediaplaybackd"]["prewarm_skipped_count"], 1)
        self.assertEqual(av2_only["by_process"]["mediaplaybackd"]["set_active_1_count"], 0)
        self.assertEqual(av2_only["timeline"][0]["event"], "skip_prewarm")
        self.assertEqual(av2_only["timeline"][0]["raw_opts"], "0x20000000")
        self.assertEqual(av2_only["timeline"][0]["mode"], 2)


    def test_cfsz_query_parse_and_legacy_compat(self) -> None:
        # Phase 98D 'cfsz' frame-size negotiation: observation only, never changes the verdict.
        base = self.mod.analyze_klog_lines(HAL_MOUNT_OK_LINES, input_name="legacy-no-cfsz")
        self.assertEqual(base["cfsz_queries"], [])
        self.assertEqual(base["cfsz_query_count"], 0)
        self.assertEqual(base["cfsz_distinct_replies"], [])
        self.assertNotIn("CfszQueries", self.mod.format_report_text(base))

        lines = HAL_MOUNT_OK_LINES + [
            "Dec 18 03:48:21  audiomxd[88] <Notice>: ZizhanAudio HAL: cfsz query req=4096 reply=1024 pid=88",
            "Dec 18 03:48:22  mediaplaybackd[91] <Notice>: ZizhanAudio HAL: cfsz query req=512 reply=512 pid=91",
            "Dec 18 03:48:23  mediaplaybackd[92] <Notice>: ZizhanAudio HAL: cfsz query req=4096 reply=1024 pid=92",
        ]
        rep = self.mod.analyze_klog_lines(lines, input_name="synth-cfsz")
        self.assertEqual(rep["cfsz_query_count"], 3)
        self.assertEqual(rep["cfsz_distinct_replies"], [512, 1024])
        first = rep["cfsz_queries"][0]
        self.assertEqual((first["req"], first["reply"], first["pid"]), (4096, 1024, 88))
        self.assertEqual(first["line"], len(HAL_MOUNT_OK_LINES) + 1)
        self.assertEqual(rep["diagnosis"]["verdict"], base["diagnosis"]["verdict"])
        self.assertIn("CfszQueries  : count=3", self.mod.format_report_text(rep))


if __name__ == "__main__":
    unittest.main()
