#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic host unit tests for tools/zizhan/mac/zizhan-klog-doctor.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
DOCTOR = REPO / "tools/zizhan/mac/zizhan-klog-doctor.py"


def build_synthetic_klog(
    *,
    include_banner: bool = True,
    boot_args: str = "serial=3 pong_autoreset=270 zizhan_vpu_service=1 zizhan_vpu_vt=1 epoch=1700000001",
    fence_avg_us: int = 81,
    fence_max_us: int = 7906,
    fence_timeouts: int = 0,
    live_submitted: int = 798,
    live_retired: int = 798,
    snap_completed: int = 798,
    asleep_ms: int = 233894,
    cpu_off_fail: int = 0,
    h264_fps: float = 183.5,
    hevc_fps: float = 191.2,
    zc_frames: int = 80,
    extra_lines: list[str] | None = None,
) -> bytes:
    console_lines: list[str] = []
    if include_banner:
        builder = "builder" + ":ios-obj/DEVELOPMENT_ARM64_PONG"
        console_lines.extend(
            [
                f"Darwin Kernel Version 24.6.0: Mon Dec 01 12:00:00 CST 2026; root:xnu-11215/{builder}",
                f"boot-args = {boot_args}",
                "Pong RAM: 4 owned banks, 9728 MiB managed before kernel reservations, 4 KiB pages",
                "ArmCpu: start boot CPU",
                "ArmCpu: boot CPU running with GICv3/CNTV, now=0x19f1a9d4 freq=0x124f800",
                *(f"ArmCpu: CPU {i} first boot completed" for i in range(1, 8)),
                "PONG DBUF: panel pool 0x90000000 (128 MiB): 8 buffers, 4/4 canvas slots",
                "Pong init: writable Data ready, created=4 seed-errors=0",
                "Pong init: exec original /sbin/launchd.ios",
                "launchd[1]: setting launch watchdog timeout to 0 secs from overlay",
                "Pong iPadOS18 adapter: backboardd (22H374)",
                "Pong iPadOS18 adapter: SpringBoard (22H374)",
                "PONG_AUTORESET: SpringBoard up at 16s; resetting 270s later",
            ]
        )
    console_lines.extend(
        [
            "MiniIOMobileFramebuffer: 598 frames in 5002 ms",
            "MiniIOMobileFramebuffer: 600 frames in 5000 ms",
            "PONG GPU DCVS: busy 18%, level 11 (305 MHz), % of 10 s at levels 3/6/9/11/13: 0/0/10/70/20, 12 changes, 0 failed, boosts touch 2 wake 1",
            "PONG GPU DCVS: busy 22%, level 9 (400 MHz), % of 10 s at levels 3/6/9/11/13: 0/5/25/55/15, 18 changes, 0 failed, boosts touch 3 wake 1",
            "Pong CPU: load 30s busy% 8 7 6 5 12 10 9 4 clock 1056/1651/2016 MHz",
            "PongWifi: runtime state=4 scans=1 BSS=6 frames=420 MSI=512 receiver=1 dma-mib=8",
            "PongWifi: MHI dev_state 2 pm 0x4 M0 14 M2 9 M3 2 dev_wake 0 pending 0 wake_set 1",
            "wifi: keys installed unicast+group (tx acked 180, not acked 0, dropped 0)",
            "wifi-net: in arp 4 ip4 310 dhcp 2",
            "Pong WiFi18: HTTPS test PASS status=200 bytes=1256 error=0",
            "PongBattery: 78% 4100mV -420mA temp 2850 flags 0x10 usb 0 in 0mV 0mA",
            "ZIZHAN_DISPLAY_POWER: PASS target=off",
            "PongBattery: 78% 4095mV -260mA temp 2840 flags 0x10 usb 0 in 0mV 0mA",
            "PongBattery: 78% 4094mV -62mA temp 2820 flags 0x10 usb 0 in 0mV 0mA",
            "PongBattery: 78% 4094mV -60mA temp 2810 flags 0x10 usb 0 in 0mV 0mA",
            "PongBattery: 78% 4094mV -58mA temp 2800 flags 0x10 usb 0 in 0mV 0mA",
            "ZIZHAN_SLEEP_BATT: window=1 deep_sleep_ma=34 deep_sleep_mw=139",
            "ZIZHAN_THERMAL: summary max_cpu=44200 max_gpu=41800 cap=0/0",
            f"ZIZHAN_SLEEP: WOKE source=RTC intid=212 asleep_ms={asleep_ms} entries=6 ticks=12 wdt_pings=8 spurious=0 masked=0 cpu_off_fail={cpu_off_fail}",
            "ZIZHAN_CPU_OFFLINE: display off -> exit cpus 1:0 2:0 3:0 4:0 5:0 6:0 7:0 offline_mask=0xfe in 19 ms",
            "ZIZHAN_CPU_OFFLINE: display on -> start cpus 1:0 2:0 3:0 4:0 5:0 6:0 7:0 offline_mask=0x0 in 14 ms",
            "ZIZHAN_VPU_SERVICE: PM_OFF ons=3 offs=3 auto=2 sleep=0 pas_x0=0 fsr=0x0 q=0",
            f"ZIZHAN_VT_BENCH18: H264_1080P_DONE frames=40 p50_us=5120 p90_us=6200 fps={h264_fps}",
            f"ZIZHAN_VT_BENCH18: HEVC_1080P_DONE frames=40 p50_us=4980 p90_us=5890 fps={hevc_fps}",
            f"ZIZHAN_VT_BENCH18: PASS zc_frames={zc_frames} bounce_frames=0 ons=3 offs=3 auto_offs=2 pas_x0=0 quarantine=0",
            "memorystatus: process Demo[210] exceeded mem limit: ActiveSoft 12 MB (non-fatal)",
        ]
    )
    if extra_lines:
        console_lines.extend(extra_lines)

    diag_lines = [
        f"PONG ZC deadline: frames {live_submitted} in-place {live_submitted}, fence wait avg {fence_avg_us} max {fence_max_us} us (timeouts {fence_timeouts}, mode 1 saved {live_submitted}), latch wait avg 12 max 450 us (timeouts 0)",
        f"PONG FENCE at the deadline: waits 2100 timeouts 1873, wait snapshot submitted {live_submitted} completed {snap_completed}",
        "PONG FENCE timeouts by requested wait at the deadline: none 1873, <=1 ms 0, <=20 ms 0, longer 0",
        f"PONG FENCE live at the deadline: observed=1 submitted={live_submitted} retired={live_retired}",
    ]
    console_blob = ("\n".join(console_lines) + "\n").encode("utf-8")
    diag_blob = ("\n".join(diag_lines) + "\n").encode("utf-8")

    return (
        b"XNULOG v1 (zizhan klog: reason 1, flush 2)\n"
        + f"===== CONSOLE @85200000 sig=5a4c4f47 start=0 size={len(console_blob):x} =====\n".encode("ascii")
        + console_blob
        + f"===== DIAG @85400000 sig=5a4c4f47 start=0 size={len(diag_blob):x} =====\n".encode("ascii")
        + diag_blob
    )


class KlogDoctorHostTests(unittest.TestCase):
    def _run_doctor(self, args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(DOCTOR), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )

    def test_healthy_gateb5_klog(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-test-") as td:
            td_p = Path(td)
            klog_p = td_p / "healthy.txt"
            json_p = td_p / "healthy.json"
            md_p = td_p / "healthy.md"
            klog_p.write_bytes(build_synthetic_klog())

            res = self._run_doctor([str(klog_p), "--json", str(json_p), "--md", str(md_p), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(json_p.read_text(encoding="utf-8"))
            self.assertEqual(doc["overall_verdict"], "PASS")
            self.assertEqual(doc["redlines"]["verdict"], "PASS")
            self.assertEqual(doc["redlines"]["total_redline_hits"], 0)
            self.assertEqual(doc["redlines"]["non_fatal_soft_watermarks"], 1)
            self.assertEqual(doc["boot_milestones"]["managed_ram_mib"], 9728)
            self.assertEqual(doc["boot_milestones"]["cpus_online_observed"], 8)
            self.assertEqual(doc["boot_milestones"]["springboard_up_s"], 16)
            self.assertFalse(doc["boot_milestones"]["ring_wrapped"])
            self.assertEqual(doc["gpu_fence"]["zc"]["fence_wait_avg_us"], 81)
            self.assertEqual(doc["gpu_fence"]["zero_wait_poll_timeouts"], 1873)
            self.assertEqual(doc["gpu_fence"]["real_wait_timeouts"], 0)
            self.assertTrue(doc["gpu_fence"]["live_cp"]["all_retired"])
            self.assertEqual(doc["sleep"]["asleep_ms_total"], 233894)
            self.assertEqual(doc["vpu"]["vt_verdict"], "PASS")
            self.assertEqual(doc["vpu"]["zc_frames"], 80)
            self.assertAlmostEqual(doc["vpu"]["h264_1080p_fps"], 183.5)
            self.assertIn("`PASS`", md_p.read_text(encoding="utf-8"))

    def test_ring_wrapped_klog(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-wrap-") as td:
            td_p = Path(td)
            klog_p = td_p / "wrapped.txt"
            json_p = td_p / "wrapped.json"
            klog_p.write_bytes(build_synthetic_klog(include_banner=False))
            res = self._run_doctor([str(klog_p), "--json", str(json_p), "--quiet"])
            self.assertEqual(res.returncode, 0)
            doc = json.loads(json_p.read_text(encoding="utf-8"))
            self.assertTrue(doc["boot_milestones"]["ring_wrapped"])
            self.assertEqual(
                doc["boot_milestones"]["stages"]["xnu_banner"]["status"],
                "UNKNOWN_RING_WRAPPED",
            )
            self.assertEqual(
                doc["boot_milestones"]["stages"]["first_frame_window"]["status"],
                "OBSERVED",
            )

    def test_stale_wait_snapshot_vs_live_cp(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-cp-") as td:
            td_p = Path(td)
            klog_p = td_p / "stale-snap.txt"
            json_p = td_p / "stale-snap.json"
            klog_p.write_bytes(build_synthetic_klog(live_submitted=763, live_retired=763, snap_completed=762))
            res = self._run_doctor([str(klog_p), "--json", str(json_p), "--quiet"])
            self.assertEqual(res.returncode, 0)
            doc = json.loads(json_p.read_text(encoding="utf-8"))
            self.assertEqual(doc["gpu_fence"]["wait_snapshot"]["snapshot_completed"], 762)
            self.assertTrue(doc["gpu_fence"]["live_cp"]["all_retired"])
            self.assertEqual(doc["overall_verdict"], "PASS")

    def test_all_8_redlines_and_allow_jetsam_proc(self) -> None:
        injections = {
            "panic": "panic(cpu 2 caller 0xfffffe0012345678): Kernel trap",
            "serror": "Asynchronous SError interrupt on CPU0",
            "data_abort": "Kernel data abort: synchronous exception ESR=0x96000004",
            "vmfault": "PongAdreno: VMFAULT iova=0x100400000",
            "smmu_fault": "ZIZHAN_VPU_SERVICE: PM_OFF ons=1 offs=1 auto=0 sleep=0 pas_x0=0 fsr=0x402 q=1",
            "irq_storm": "PCIe0 SPI140 empty-IRQ storm persisted",
            "jetsam": "memorystatus: killing_specific_process pid 412 [BadApp] JETSAM_REASON_MEMORY_PERPROCESSLIMIT",
            "watchdog": "Spinlock timeout after 10000000 ticks",
        }
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-rl-") as td:
            td_p = Path(td)
            for cat, line in injections.items():
                kp = td_p / f"rl-{cat}.txt"
                jp = td_p / f"rl-{cat}.json"
                kp.write_bytes(build_synthetic_klog(extra_lines=[line]))
                res = self._run_doctor([str(kp), "--json", str(jp), "--quiet"])
                self.assertEqual(res.returncode, 1, f"expected rc=1 for redline {cat}")
                doc = json.loads(jp.read_text(encoding="utf-8"))
                self.assertEqual(doc["overall_verdict"], "FAIL")
                self.assertGreaterEqual(doc["redlines"]["categories"][cat]["count"], 1)

            # Controlled negative-test process exempted with --allow-jetsam-proc
            neg_p = td_p / "neg-jetsam.txt"
            neg_j = td_p / "neg-jetsam.json"
            neg_p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "memorystatus: killing_specific_process pid 555 [vt_stress_neg] JETSAM_REASON_MEMORY_PERPROCESSLIMIT"
                    ]
                )
            )
            res_ok = self._run_doctor(
                [str(neg_p), "--allow-jetsam-proc", "vt_stress_neg", "--json", str(neg_j), "--quiet"]
            )
            self.assertEqual(res_ok.returncode, 0)

    def test_ab_single_variable_and_multi_variable_regression(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-ab-") as td:
            td_p = Path(td)
            base_p = td_p / "base.txt"
            cand_good = td_p / "cand-good.txt"
            cand_bad = td_p / "cand-bad.txt"
            ab_good_j = td_p / "ab-good.json"
            ab_bad_j = td_p / "ab-bad.json"

            base_p.write_bytes(
                build_synthetic_klog(
                    boot_args="serial=3 pong_autoreset=270 zizhan_vpu_vt=0 epoch=100",
                    fence_avg_us=185,
                    h264_fps=36.1,
                )
            )
            cand_good.write_bytes(
                build_synthetic_klog(
                    boot_args="serial=3 pong_autoreset=270 zizhan_vpu_vt=1 epoch=200",
                    fence_avg_us=68,
                    h264_fps=183.5,
                )
            )
            r_good = self._run_doctor(
                ["--baseline", str(base_p), "--candidate", str(cand_good), "--json", str(ab_good_j), "--strict", "--quiet"]
            )
            self.assertEqual(r_good.returncode, 0)
            ab_good = json.loads(ab_good_j.read_text(encoding="utf-8"))
            self.assertEqual(ab_good["control_hygiene"], "SINGLE_VARIABLE")
            by_id = {m["id"]: m["status"] for m in ab_good["metrics_diff"]}
            self.assertEqual(by_id["fence_wait_avg_us"], "IMPROVED")
            self.assertEqual(by_id["vpu_h264_1080p_fps"], "IMPROVED")

            cand_bad.write_bytes(
                build_synthetic_klog(
                    boot_args="serial=3 pong_autoreset=270 zizhan_vpu_vt=1 a=1 b=2 epoch=300",
                    asleep_ms=120000,
                    extra_lines=["PongWifi: owned SMMU fault=0x40000002"],
                )
            )
            r_bad = self._run_doctor(
                ["--baseline", str(base_p), "--candidate", str(cand_bad), "--json", str(ab_bad_j), "--strict", "--quiet"]
            )
            self.assertEqual(r_bad.returncode, 1)
            ab_bad = json.loads(ab_bad_j.read_text(encoding="utf-8"))
            self.assertEqual(ab_bad["control_hygiene"], "MULTI_VARIABLE_WARNING")
            self.assertIn("asleep_ms_total", ab_bad["regressed_metrics"])
            self.assertIn("smmu_fault", ab_bad["blocker_regressions"])

    def test_empty_log_and_privacy_scrubbing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-priv-") as td:
            td_p = Path(td)
            empty_p = td_p / "empty.txt"
            empty_p.write_bytes(b"")
            r_empty = self._run_doctor([str(empty_p), "--quiet"])
            self.assertEqual(r_empty.returncode, 1)

            fake_ip = ".".join(("192", "168", "31", "88"))
            fake_home = chr(47) + "Users" + chr(47) + "alice"
            fake_tok = "tok_secret_987654321"
            dirty_p = td_p / "dirty.txt"
            dirty_j = td_p / "dirty.json"
            dirty_p.write_bytes(
                build_synthetic_klog(
                    boot_args=f"serial=3 host_path={fake_home}/work ip={fake_ip} tok={fake_tok}"
                )
            )
            r_dirty = self._run_doctor(
                [str(dirty_p), "--json", str(dirty_j), "--quiet"],
                env_extra={"ZIZHAN_DBG_TOKEN": fake_tok},
            )
            self.assertEqual(r_dirty.returncode, 0)
            out_txt = dirty_j.read_text(encoding="utf-8")
            self.assertNotIn(fake_ip, out_txt)
            self.assertNotIn(fake_home, out_txt)
            self.assertNotIn(fake_tok, out_txt)
            self.assertIn("<LAN_IP>", out_txt)
            self.assertIn("<REDACTED_TOKEN>", out_txt)

    def test_userland_daemon_redlines_wifi_dhcp_and_clock_jump(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-ul-") as td:
            td_p = Path(td)

            # 1. Known benign launchd noise + mild lost-discover (<=5s, <5 discovers) stays PASS with warning
            benign_p = td_p / "benign.txt"
            benign_j = td_p / "benign.json"
            benign_p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "com.apple.xpc.launchd|2026-12-03 03:32:16.126465 (pid/230/com.apple.MessagesBlastDoorService.4B6E [255]) <Notice>: exited due to SIGTRAP | sent by exc handler[255]",
                        "com.apple.xpc.launchd|2026-12-03 03:32:16.128318 (user/501/com.apple.wifip2pd) <Notice>: Service only ran for 0 seconds. Pushing respawn out by 10 seconds.",
                        "com.apple.xpc.launchd|2026-12-03 03:32:17.000000 (user/501/com.apple.spaceattributiond) <Notice>: Service only ran for 0 seconds. Pushing respawn out by 10 seconds.",
                        "PongWifi[6]: wifi-net: dhcp link#1 lost-discover first-out 1 out 3 (discover 2 request 1) in offer 2 nak 0 ack-after 2695 ms",
                    ]
                )
            )
            r_ben = self._run_doctor([str(benign_p), "--json", str(benign_j), "--quiet"])
            self.assertEqual(r_ben.returncode, 0, r_ben.stderr)
            doc_ben = json.loads(benign_j.read_text(encoding="utf-8"))
            self.assertEqual(doc_ben["overall_verdict"], "PASS")
            self.assertEqual(doc_ben["redlines"]["categories"]["core_daemon_crash"]["count"], 0)
            self.assertEqual(doc_ben["redlines"]["categories"]["launchd_throttle"]["count"], 0)
            self.assertEqual(doc_ben["redlines"]["categories"]["wifi_dhcp_stall"]["count"], 0)
            self.assertEqual(doc_ben["wifi"]["dhcp_lost_discover_links"], 1)
            self.assertEqual(doc_ben["wifi"]["dhcp_ack_after_ms"], 2695)
            self.assertTrue(any("lost-discover" in w for w in doc_ben["warnings"]))

            # 2. Core daemon crash, launchd throttle, ObjC uncaught exc, severe DHCP stall, and NTP clock jump
            ul_injections = {
                "core_daemon_crash": "com.apple.xpc.launchd|2026-12-03 03:32:39.755922 (user/501/com.apple.backboardd [43]) <Notice>: exited due to SIGABRT | sent by backboardd[43], ran for 39926ms",
                "launchd_throttle": "com.apple.xpc.launchd|2026-12-06 18:48:45.332919 (user/501/com.apple.backboardd) <Notice>: Service only ran for 2 seconds. Pushing respawn out by 8 seconds.",
                "objc_uncaught_exc": "*** Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: '-[__NSCFNumber objectForKey:]: unrecognized selector'",
                "wifi_dhcp_stall": "PongWifi[6]: wifi-net: dhcp link#1 lost-discover first-out 1 out 8 (discover 7 request 1) in offer 2 nak 0 ack-after 23968 ms",
            }
            for cat, line in ul_injections.items():
                kp = td_p / f"ul-{cat}.txt"
                jp = td_p / f"ul-{cat}.json"
                kp.write_bytes(build_synthetic_klog(extra_lines=[line]))
                res = self._run_doctor([str(kp), "--json", str(jp), "--quiet"])
                self.assertEqual(res.returncode, 1, f"expected rc=1 for {cat}")
                doc = json.loads(jp.read_text(encoding="utf-8"))
                self.assertEqual(doc["overall_verdict"], "FAIL")
                self.assertEqual(doc["redlines"]["categories"][cat]["count"], 1)

            # 3. Paired `*** Terminating app` + `libc++abi: terminating` counts as 1 hit (not 2)
            pair_p = td_p / "objc-pair.txt"
            pair_j = td_p / "objc-pair.json"
            pair_p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "*** Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: 'bad'",
                        "*** First throw call stack:",
                        "(0x18fb11c88 0x18d299d8c)",
                        "libc++abi: terminating due to uncaught exception of type NSException",
                    ]
                )
            )
            r_pair = self._run_doctor([str(pair_p), "--json", str(pair_j), "--quiet"])
            self.assertEqual(r_pair.returncode, 1)
            doc_pair = json.loads(pair_j.read_text(encoding="utf-8"))
            self.assertEqual(doc_pair["redlines"]["categories"]["objc_uncaught_exc"]["count"], 1)

            # 4. --allow-daemon-crash exempts controlled chaos daemon restart
            chaos_p = td_p / "chaos.txt"
            chaos_j = td_p / "chaos.json"
            chaos_p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "com.apple.xpc.launchd|2026-12-03 03:32:39.000000 (user/501/com.apple.backboardd [43]) <Notice>: exited due to SIGABRT | sent by backboardd[43]",
                        "com.apple.xpc.launchd|2026-12-06 18:48:42.000000 (user/501/com.apple.timed [46]) <Notice>: service state: running",
                    ]
                )
            )
            r_ch = self._run_doctor(
                [str(chaos_p), "--allow-daemon-crash", "com\\.apple\\.backboardd", "--json", str(chaos_j), "--quiet"]
            )
            self.assertEqual(r_ch.returncode, 0, r_ch.stderr)
            doc_ch = json.loads(chaos_j.read_text(encoding="utf-8"))
            self.assertGreaterEqual(doc_ch["boot_milestones"]["clock_jump_max_s"], 300000)
            self.assertTrue(any("墙钟跳变" in w for w in doc_ch["warnings"]))

    def test_panic_kernel_version_line_does_not_truncate_boot_slice(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-panic-slice-") as td:
            td_p = Path(td)
            p = td_p / "panic.txt"
            j = td_p / "panic.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "panic(cpu 5 caller 0xfffffff009548b3c): Sleep/Wake hang detected @IOPMrootDomain.cpp:12939",
                        "Kernel version: Darwin Kernel Version 24.6.0: Thu Nov 26 20:53:37 CST 2026; root:ios-obj/DEVELOPMENT_ARM64_PONG",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 1)
            doc = json.loads(j.read_text(encoding="utf-8"))
            self.assertEqual(doc["overall_verdict"], "FAIL")
            self.assertEqual(doc["redlines"]["categories"]["panic"]["count"], 1)
            # Pre-panic boot metrics must remain intact (not sliced down to the panic tail).
            self.assertIsNotNone(doc["boot_milestones"]["managed_ram_mib"])
            self.assertEqual(doc["boot_milestones"]["cpus_online_observed"], 8)

    def test_top_emitters_ranks_spam_sources(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-emitters-") as td:
            td_p = Path(td)
            p = td_p / "spam.txt"
            j = td_p / "spam.json"
            spam_lines = [
                "com.apple.xpc.launchd|2026-12-10 12:00:00.000000 (system/com.apple.lskdd [99]) <Notice>: exited due to exit(92)",
            ] * 15 + [
                "2026-12-10 12:00:01.000 bili-universal[401:9001] [info] noisy app log line",
            ] * 6
            p.write_bytes(build_synthetic_klog(extra_lines=spam_lines))
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            emitters = doc["top_emitters"]
            self.assertGreaterEqual(len(emitters), 2)
            self.assertEqual(emitters[0]["source"], "launchd:com.apple.lskdd")
            self.assertEqual(emitters[0]["lines"], 15)
            sources = [e["source"] for e in emitters]
            self.assertIn("nslog:bili-universal", sources)

    def test_compat_guards_extracts_photos_3p_ipc_and_vpu_probe5(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-compat-") as td:
            td_p = Path(td)
            p = td_p / "compat.txt"
            j = td_p / "compat.json"
            lines = [
                "Pong UI18: Photos MTLDevice limits guard installed on _MTLDevice (slot=0)",
                "Pong UI18: Photos MTLDevice limits guard installed on MTLToolsDevice (slot=1)",
                "Pong UI18: MTLDevice limits patched maxTex2D=16384x16384 maxTex3D=2048 cube=16384",
                "Pong UI18: Photos VisionKit/MPS guard installed on +[VKCImageAnalyzer deviceSupportsImageAnalysis]",
                "Pong UI18: Photos VisionKit/MPS guard installed on +[PUOneUpVisualImageAnalyzingController canPerformAnalysisWithEnabled:browsingViewModel:assetViewModel:]",
                "Pong UI guard: WeChat[449] reason=0x200000 code=0x2020000000003603 fatal=0",
                "ZIZHAN_COMPAT_VIDEO: ok=1 codec=sw-mjpeg-passthrough frames=30 bytes=1553545 tracks=1 dur=2.00 photos_ok=1 err=none",
                "ZIZHAN_SLEEP: WILL_SLEEP lid=open power_key_ready=1 wake_after=15s tick_ms=250",
                "ZIZHAN_VPU_PROBE5: STEP E4_start_raw_ack val=0x5",
                "ZIZHAN_VPU_PROBE5: STEP E5_queue_raw_ring val=0x28088000",
            ]
            p.write_bytes(build_synthetic_klog(extra_lines=lines))
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            cg = doc["compat_guards"]
            self.assertEqual(cg["photos_mtl_guard_slots"], 2)
            self.assertEqual(cg["photos_mtl_limits_patched"], 1)
            self.assertEqual(cg["photos_zero_ctx_hits"], 0)
            self.assertEqual(cg["photos_vk_mps_guards"], 2)
            self.assertEqual(cg["ipc_3p_guard_nonfatal"], 1)
            self.assertEqual(cg["ipc_3p_guard_fatal"], 0)
            self.assertEqual(cg["sw_video_record_ok"], 1)
            self.assertEqual(cg["sw_video_record_codec"], "sw-mjpeg-passthrough")
            self.assertEqual(cg["sw_video_record_photos_ok"], 1)
            self.assertEqual(cg["vpu_probe5_status"], "STEP:E5_queue_raw_ring")
            self.assertEqual(doc["sleep"]["will_sleep_count"], 1)
            self.assertFalse(any("高频自动睡眠震荡" in w for w in doc.get("warnings", [])))

            # DU-165: >=30 WILL_SLEEP events emit a high-churn warning without breaking PASS redlines
            p_churn = td_p / "churn.txt"
            j_churn = td_p / "churn.json"
            churn_lines = [
                f"ZIZHAN_SLEEP: WILL_SLEEP lid=open power_key_ready=1 wake_after=15s tick_ms=250 #{i}"
                for i in range(32)
            ]
            p_churn.write_bytes(build_synthetic_klog(extra_lines=churn_lines))
            r2 = self._run_doctor([str(p_churn), "--json", str(j_churn), "--quiet"])
            self.assertEqual(r2.returncode, 0, r2.stderr)
            doc2 = json.loads(j_churn.read_text(encoding="utf-8"))
            self.assertEqual(doc2["sleep"]["will_sleep_count"], 32)
            self.assertTrue(any("高频自动睡眠震荡" in w for w in doc2.get("warnings", [])))

    def test_du240_daemon_crash_breakdown_and_dhcp_tier(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-du240-") as td:
            td_p = Path(td)
            p = td_p / "tele.txt"
            j = td_p / "tele.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "wifi-net: dhcp link#1 direct first-out 1 out 2 (discover 1 request 1) in offer 1 nak 0 ack-after 2711 ms",
                        "com.apple.xpc.launchd|2026-12-11 08:46:21 (system/com.apple.analyticsd [305]) <Notice>: exited due to SIGSEGV | ran for 1846ms",
                        "com.apple.xpc.launchd|2026-12-11 08:46:24 (system/com.apple.SpringBoard [55]) <Notice>: exited due to SIGABRT | ran for 5000ms",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 1)
            doc = json.loads(j.read_text(encoding="utf-8"))
            self.assertEqual(doc["wifi"]["dhcp_tier"], "direct_fast")
            bd = doc["redlines"]["daemon_crash_breakdown"]
            self.assertEqual(bd["telemetry_bg_hits"], 1)
            self.assertEqual(bd["ui_core_hits"], 1)

            # Backoff tier (10861 ms) and slow_recovery tier (24643 ms)
            for tag, ack_ms, expected in [("backoff", 10861, "backoff_ok"), ("slow", 24643, "slow_recovery")]:
                p2 = td_p / f"{tag}.txt"
                j2 = td_p / f"{tag}.json"
                p2.write_bytes(
                    build_synthetic_klog(
                        extra_lines=[
                            f"wifi-net: dhcp link#1 lost-discover first-out 1 out 5 (discover 4 request 1) in offer 1 nak 0 ack-after {ack_ms} ms"
                        ]
                    )
                )
                self._run_doctor([str(p2), "--json", str(j2), "--quiet"])
                d2 = json.loads(j2.read_text(encoding="utf-8"))
                self.assertEqual(d2["wifi"]["dhcp_tier"], expected)

    def test_du303_compat_suite_markers_and_md_export(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-du303-") as td:
            td_p = Path(td)
            p = td_p / "compat_ok.txt"
            j = td_p / "compat_ok.json"
            m = td_p / "compat_ok.md"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        'ZIZHAN_COMPAT_FULLSMOKE: {"ok":true,"passed":9,"total":9}',
                        'ZIZHAN_COMPAT_SYSDIAG: {"ok":1,"free_mib":32000,"ram_mib":9728,"cpus":8}',
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--md", str(m), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            self.assertEqual(doc["overall_verdict"], "PASS")
            md = m.read_text(encoding="utf-8")
            self.assertIn("PASS", md)
            self.assertGreater(len(md), 200)

    def test_du321_slpi_and_vrr_metrics(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-du321-") as td:
            td_p = Path(td)
            p = td_p / "slpi_vrr.txt"
            j = td_p / "slpi_vrr.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "ZIZHAN_SLPI: RUNNING mode=4 sensors=7 hz=40",
                        "PONG VRR: switch 120->60 Hz res=0 skips=0",
                        "PONG VRR: switch 60->120 Hz res=0 skips=0",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            sv = doc["slpi_vrr"]
            self.assertEqual(sv["slpi_lines"], 1)
            self.assertTrue(sv["slpi_ready"])
            self.assertEqual(sv["slpi_errors"], 0)
            self.assertEqual(sv["vrr_events"], 2)
            self.assertEqual(sv["vrr_errors"], 0)

    def test_gpu_surface_anomalies_detection(self) -> None:
        """DU-401: Detect Metal GPU OOM, 64 MiB near-OOM, MiniIOSurface 1D failure, and nil MTLArchitecture."""
        with tempfile.TemporaryDirectory(prefix="zizhan-klog-doc-du401-") as td:
            td_p = Path(td)
            p = td_p / "anomalies.txt"
            j = td_p / "anomalies.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "2026-12-11 12:24:38.275 Photos[300:3408] native-metal: texture refused: OutOfMemory(Device)",
                        "PONG ADRENO: client Photos closed slot 21 peak 63 of 64 MiB",
                        "MiniIOSurface: create failed 0xe00002c2: 21504x1 format 0x4c303038 alloc 0",
                        "+[MTLLoader sliceIDForDevice:legacyDriverVersion:airntDriverVersion:]:685: failed assertion `Target device architecture is nil'",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            ga = doc["gpu_surface_anomalies"]
            self.assertEqual(ga["metal_oom_count"], 1)
            self.assertEqual(ga["metal_oom_procs"], ["Photos"])
            self.assertEqual(len(ga["window_64m_near_oom"]), 1)
            self.assertEqual(ga["window_64m_near_oom"][0]["peak_mib"], 63)
            self.assertEqual(len(ga["minisurf_create_failed"]), 1)
            self.assertEqual(ga["minisurf_create_failed"][0]["width"], 21504)
            self.assertEqual(ga["mtl_arch_nil_count"], 1)
            self.assertTrue(any("KindHeavy" in w for w in doc["warnings"]))
            self.assertTrue(any("0057" in w for w in doc["warnings"]))
            self.assertTrue(any("NBDevice -architecture" in w for w in doc["warnings"]))

    def test_du513_zero_dim_minisurface_does_not_false_warn(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-klog-doc-du513-") as td:
            td_p = Path(td)
            p = td_p / "zero_dim.txt"
            j = td_p / "zero_dim.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "MiniIOSurface: create failed 0xe00002c2: 0x0 format 0x0 alloc 0",
                        "MiniIOSurface: create failed 0xe00002c2: 0x0 format 0x0 alloc 0",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            ga = doc["gpu_surface_anomalies"]
            self.assertEqual(ga["minisurf_create_failed"], [])
            self.assertEqual(ga["minisurf_zero_dim_rejected"], 2)
            self.assertFalse(any("0057" in w for w in doc["warnings"]))

    def test_du547_hid_gyro_compass_telemetry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-klog-doc-du547-") as td:
            td_p = Path(td)
            p = td_p / "gyromag.txt"
            j = td_p / "gyromag.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "Zizhan sensors HID: accelerometer opened, orientation opened, ambient light opened, gyro opened, compass opened (typed2,1)",
                        "Zizhan sensors HID: gyro -0.17 -0.46 0.06 dps",
                        "Zizhan sensors HID: compass 77.73 29.89 -208.39 uT",
                        "Zizhan sensors HID: gyro 0.11 -0.22 0.03 dps",
                        "ZIZHAN_COMPAT_SENSORS: avail=1/1/1/1 acc=467 gyr=467 mag=0 dm=0",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            sv = doc["slpi_vrr"]
            self.assertTrue(sv["hid_gyro_opened"])
            self.assertTrue(sv["hid_compass_opened"])
            self.assertEqual(sv["hid_gyro_samples"], 2)
            self.assertEqual(sv["hid_compass_samples"], 1)
            self.assertEqual(sv["coremotion_gyr_max"], 467)

    def test_du569_mps_kernel_guard_and_assert_telemetry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-klog-doc-du569-") as td:
            td_p = Path(td)
            p = td_p / "mps.txt"
            j = td_p / "mps.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "Pong UI18: MPSKernel initWithDevice: guard installed (init=1 coder=1)",
                        "Pong UI18: MPSKernel initWithDevice: blocked unsupported Metal device (NativeBridgeMetalDevice) on MPSCNNPoolingMax -> nil",
                        "/Library/Caches/com.apple.xbs/Sources/MetalPerformanceShaders/MPSCore/Filters/MPSKernel.mm:60: failed assertion `[MPSCNNPoolingMax initWithDevice:] Failed to get MPSDevice.'",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            ga = doc["gpu_surface_anomalies"]
            self.assertEqual(ga["mps_guard_installed"], 1)
            self.assertEqual(ga["mps_init_blocked"], 1)
            self.assertEqual(ga["mps_assert_abort_count"], 1)
            self.assertTrue(any("MPSKernel" in w and "DU-565" in w for w in doc["warnings"]))

    def test_du592_imx766_ife0_diag_and_fallback_telemetry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-klog-doc-du592-") as td:
            td_p = Path(td)
            p = td_p / "cam.txt"
            j = td_p / "cam.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "ZIZHAN_CAM_STREAM: IMX766 DIAG try=0 prof=1 settle=0x15 class=rdi-overflow rdi0=0x893f90 bytes=0/0",
                        "ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG mode=0 ver=0x30000000 bus_ver=0x20020000 viol=0x0 ovf=0x0 szv=0x0",
                        "ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG2 mode=0 wm_cfg=0x1 wm_img=0x9f920000 fifo=0x1 cur_addr=0x9f540040 dbg1=0x0 halt_st=0x0",
                        "ZIZHAN_CAM_STREAM: IMX766 CSIPHY0 ife0=1 rx_irq=0x400577 buf_done=0x0 -> fallback to OV13B10",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            cam = doc["camera_imx766"]
            self.assertEqual(cam["imx766_diag_count"], 1)
            self.assertEqual(cam["imx766_ife0_diag_count"], 2)
            self.assertTrue(cam["imx766_rup_done_seen"])
            self.assertTrue(cam["imx766_fifo_pop_seen"])
            self.assertTrue(cam["imx766_cur_addr_nonzero"])
            self.assertFalse(cam["imx766_locked_ife0"])
            self.assertEqual(cam["ov13b10_fallback_count"], 1)

    def test_du617_sleep_transition_latency_and_sync_boost(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-klog-doc-du617-") as td:
            td_p = Path(td)
            p = td_p / "sleep_slow.txt"
            j = td_p / "sleep_slow.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "ZIZHAN_STANDBY_BW: sleep-sync-boost -> MM0=6247d09f:1 SN2=613c44f0:1 SN7=63af8ebe:1 MC0=6003c03e:1 SH0=6000800b:1",
                        "[System Event] [4293956745] [INFO] [Subsystem: iopmrd] [Event: Start Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 29, msg 5, tag 510067",
                        "ZIZHAN_SLEEP: ABORTED reason=display-on disp=1 entries=9",
                        "[System Event] [5182153218] [INFO] [Subsystem: iopmrd] [Event: Start Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 38, msg 5, tag 640067",
                        "[System Event] [5495888265] [INFO] [Subsystem: iopmrd] [Event: Finish Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 38, msg 5, tag 640067",
                        "[System Event] [5780219553] [INFO] [Subsystem: iopmrd] [Event: Start Power State Trans.] (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 41, msg 5, tag 6b0067",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            sl = doc["sleep"]
            self.assertEqual(sl["sleep_sync_boost_count"], 1)
            self.assertEqual(sl["sleep_aborted_count"], 1)
            self.assertEqual(sl["sleep_trans_count"], 1)
            self.assertEqual(sl["sleep_trans_unfinished"], 1)
            self.assertGreater(sl["sleep_trans_max_s"], 16.0)
            self.assertEqual(sl["sleep_trans_over_5s"], 1)
            self.assertTrue(any("DU-616" in w for w in doc["warnings"]))

    def test_du624_pmrd_hang_forensics_and_slow_events(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "klog.txt"
            j = Path(td) / "out.json"
            p.write_text(
                "\n".join(
                    [
                        "ZIZHAN_PMRD_SLOW: task_suspend pid=320 name=ZizhanCompatSuite ms=1420",
                        "PMRD_HANG_SVC: me=IOPMrootDomain state=10 drvCall=0x3 drvBusy=1 pendingAcks=0 calloutSvc=IOPMrootDomain calloutDrv=- calloutReason=0x3 calloutMs=35012",
                        "PMRD_HANG_BLOCKED[0/1]: name=AppleAPFSContainer state=4 drvCall=0x1 drvBusy=0 pendingAcks=1",
                        "PMRD_HANG_SUSPEND: active=1 count=42 pid=320 name=ZizhanCompatSuite elapsed_ms=34990",
                        "PMRD_HANG_RD: phase=0x14 traceData=0x0 powerState=9 diskSync=0 diskSyncMs=0 willNotifyStage=2 willNotifyMs=35001",
                        "panic(cpu 5 caller 0xfffffff009554e48): Sleep/Wake hang detected @IOPMrootDomain.cpp:12948",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 1, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            sl = doc["sleep"]
            hang = sl["pmrd_hang"]
            self.assertIsNotNone(hang)
            self.assertEqual(hang["rd"]["phase"], "0x14")
            self.assertEqual(hang["rd"]["will_notify_stage"], 2)
            self.assertEqual(hang["svc"]["me"], "IOPMrootDomain")
            self.assertEqual(hang["svc"]["callout_ms"], 35012)
            self.assertEqual(hang["suspend"]["pid"], 320)
            self.assertEqual(hang["suspend"]["name"], "ZizhanCompatSuite")
            self.assertEqual(len(hang["blocked"]), 1)
            self.assertEqual(hang["blocked"][0]["name"], "AppleAPFSContainer")
            self.assertEqual(len(sl["pmrd_slow_events"]), 1)
            self.assertIn("ZizhanCompatSuite", sl["pmrd_slow_events"][0])

    def test_du656_cloud_daemons_e1_baseline_extractor(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "klog.txt"
            j = Path(td) / "out.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "com.apple.xpc.launchd|2026-12-11 (user/501/com.apple.apsd [94]) <Notice>: xpcproxy spawned with pid 94",
                        "com.apple.xpc.launchd|2026-12-11 (user/501/com.apple.apsd [94]) <Notice>: service state: running",
                        "com.apple.xpc.launchd|2026-12-11 (user/501/com.apple.mobileactivationd [92]) <Notice>: xpcproxy spawned with pid 92",
                        "com.apple.xpc.launchd|2026-12-11 (user/501/com.apple.mobileactivationd [92]) <Notice>: service state: running",
                        "MiniAppleKeyStore: mobileactivationd[92] selector 0x2b unsupported",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            cd = doc["cloud_daemons"]
            self.assertEqual(cd["running_count"], 2)
            self.assertEqual(cd["daemons"]["apsd"]["running"], 1)
            self.assertEqual(cd["daemons"]["apsd"]["exit_count"], 0)
            self.assertEqual(cd["daemons"]["mobileactivationd"]["unsupported_aks_selectors"], ["0x2b"])

    def test_du682_gpu_bo_pool_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "klog.txt"
            j = Path(td) / "out.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "PONG GPU BO: m2 264 x 172 us (max 9308) m3 298 x 99 us (max 2447); pool 1024 MiB, in use 299 peak 682, pooled +264 fell back +0, scattered +0 (0 spans)",
                        "PONG GPU BO: m2 95 x 242 us (max 7577) m3 102 x 145 us (max 2599); pool 1024 MiB, in use 333 peak 687, pooled +95 fell back +0, scattered +0 (0 spans)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            bp = json.loads(j.read_text(encoding="utf-8"))["gpu_bo_pool"]
            self.assertEqual(bp["samples"], 2)
            self.assertEqual(bp["pool_mib"], 1024)
            self.assertEqual(bp["in_use_last_mib"], 333)
            self.assertEqual(bp["peak_mib"], 687)
            self.assertEqual(bp["pooled_total"], 359)
            self.assertEqual(bp["fell_back_total"], 0)
            self.assertEqual(bp["scattered_total"], 0)

    def test_du690_dhcp_boot_only_vs_runtime_lost_discover(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "boot_only.txt"
            j = Path(td) / "boot_only.json"
            line = "PongWifi[6]: wifi-net: dhcp link#1 lost-discover first-out 1 out 6 (discover 5 request 1) in offer 1 nak 0 ack-after 17666 ms"
            p.write_text("\n".join(["Darwin Kernel Version 24.6.0", line, line, line]) + "\n", encoding="utf-8")
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertIn(r.returncode, (0, 1))
            doc = json.loads(j.read_text(encoding="utf-8"))
            wf = doc["wifi"]
            self.assertEqual(wf["dhcp_lost_discover_links"], 1)
            self.assertTrue(wf["dhcp_boot_only_lost_discover"])
            self.assertEqual(wf["dhcp_runtime_lost_discover_links"], 0)
            self.assertEqual(wf["dhcp_summary_repeat_lines"], 2)
            self.assertTrue(any("仅开机 link#1" in w and "周期摘要重复=2" in w for w in doc["warnings"]))

            p2 = Path(td) / "runtime.txt"
            j2 = Path(td) / "runtime.json"
            line2 = "PongWifi[6]: wifi-net: dhcp link#2 lost-discover first-out 1 out 6 (discover 5 request 1) in offer 1 nak 0 ack-after 12000 ms"
            p2.write_text("\n".join(["Darwin Kernel Version 24.6.0", line, line2]) + "\n", encoding="utf-8")
            self._run_doctor([str(p2), "--json", str(j2), "--quiet"])
            doc2 = json.loads(j2.read_text(encoding="utf-8"))
            wf2 = doc2["wifi"]
            self.assertEqual(wf2["dhcp_lost_discover_links"], 2)
            self.assertFalse(wf2["dhcp_boot_only_lost_discover"])
            self.assertEqual(wf2["dhcp_runtime_lost_discover_links"], 1)
            self.assertTrue(any("runtime_links=1" in w for w in doc2["warnings"]))

    def test_du718_pong_vrr_real_scanout_format(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "vrr.txt"
            j = Path(td) / "vrr.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "PONG VRR: opt-in enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)",
                        "PONG VRR: target=60 res=0 cur=60 to60=1 to120=0 skips=0 q=0",
                        "PONG VRR: target=120 res=0 cur=120 to60=1 to120=1 skips=0 q=0",
                        "PONG VRR: target=60 res=0 cur=60 to60=4 to120=3 skips=0 q=0",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            sv = json.loads(j.read_text(encoding="utf-8"))["slpi_vrr"]
            self.assertTrue(sv["vrr_enabled"])
            self.assertEqual(sv["vrr_target_events"], 3)
            self.assertEqual(sv["vrr_to60_max"], 4)
            self.assertEqual(sv["vrr_to120_max"], 3)
            self.assertEqual(sv["vrr_skips_max"], 0)
            self.assertEqual(sv["vrr_res_errors"], 0)
            self.assertEqual(sv["vrr_quarantines"], 0)
            self.assertEqual(sv["vrr_errors"], 0)

            # Default-ON VRR log wording ("PONG VRR: enabled ...") also recognized
            p2 = Path(td) / "vrr-defaulton.txt"
            j2 = Path(td) / "vrr-defaulton.json"
            p2.write_text(
                "Darwin Kernel Version 24.6.0\n"
                "PONG VRR: enabled (pong_vrr=1, idle=600ms, 120<->60 Hz)\n"
                "PONG VRR: target=60 res=0 cur=60 to60=1 to120=0 skips=0 q=0\n",
                encoding="utf-8",
            )
            r2 = self._run_doctor([str(p2), "--json", str(j2), "--quiet"])
            self.assertEqual(r2.returncode, 0, r2.stderr)
            sv2 = json.loads(j2.read_text(encoding="utf-8"))["slpi_vrr"]
            self.assertTrue(sv2["vrr_enabled"])
            self.assertEqual(sv2["vrr_to60_max"], 1)

    def test_du734_sensors40_and_typed_compass_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "gm2.txt"
            j = Path(td) / "gm2.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "Zizhan sensors HID: gyro opened compass opened compass_type=2",
                        "ZIZHAN_COMPAT_SENSORS40_P1: acc=140 gyr=138 mag=120 dm=110 avail=1/1/1/1",
                        "ZIZHAN_COMPAT_SENSORS40: ok=1 sec=20 p1=140/138/120/110 tot=680/675/590/540 post_resumed=1",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            sv = json.loads(j.read_text(encoding="utf-8"))["slpi_vrr"]
            self.assertTrue(sv["hid_gyro_opened"])
            self.assertTrue(sv["hid_compass_opened"])
            self.assertTrue(sv["hid_compass_typed_mode"])
            self.assertEqual(sv["coremotion_acc_max"], 680)
            self.assertEqual(sv["coremotion_gyr_max"], 675)
            self.assertEqual(sv["coremotion_mag_max"], 590)
            self.assertEqual(sv["coremotion_dm_max"], 540)
            self.assertTrue(sv["coremotion_post_resumed"])

    def test_du748_defaulton_profile_audit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "defon.txt"
            j = Path(td) / "defon.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "ZIZHAN_DAILY: profile=1 (chg_ma=1500)",
                        "ArmCpu: platform sleep hook installed (wake_after=0s)",
                        "PongBattery: 100% 4429mV in 4756mV 1450mA",
                        "ZIZHAN_SLPI: RUNNING pas=12",
                        "Zizhan sensors HID: accelerometer opened, gyro opened, compass opened (legacy)",
                        "ZIZHAN_BT_PROBE: RUNNING mode=4 readonly=0",
                        "ZIZHAN_AUDIO_SERVICE: published class=ZizhanAudio capture=131072",
                        "ZIZHAN_AUDIO_PRM: RUNNING bounded90s no-codec-output=1",
                        "ZIZHAN_CAM_STREAM: registered (idle=0mW raw10=1)",
                        "PONG PANEL: timing switch to 120 Hz: 9 packets sent, rc 0, 5000 us",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            au = json.loads(j.read_text(encoding="utf-8"))["defaulton_profile_audit"]
            self.assertEqual(au["default_on_count"], 10)
            self.assertEqual(au["default_on_total"], 10)
            self.assertTrue(au["default_off_all_clean"])

    def test_du793_camcap_kindlight_oom_and_dhcp_defer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "du793.txt"
            j = Path(td) / "du793.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "PONG ADRENO: client cameracaptured slot 8 window 64 MiB",
                        "ZIZHAN_SLEEP: deferring auto-sleep while Wi-Fi DHCP handshake completes (cap 45s)",
                        "PONG GPU BO: m2 40 x 110 us (max 900) m3 42 x 90 us (max 800); pool 1536 MiB, in use 210 peak 420, pooled +40 fell back +0, scattered +0 (0 spans)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            bp = json.loads(j.read_text(encoding="utf-8"))["gpu_bo_pool"]
            self.assertEqual(bp["pool_mib"], 1536)
            self.assertEqual(bp["cameracaptured_window_mib"], 64)
            self.assertEqual(bp["metal_oom_count"], 0)
            self.assertEqual(bp["dhcp_sleep_defer_count"], 1)

    def test_phase51_outer_native_o3_and_ife0_diag3(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "p51.txt"
            j = Path(td) / "p51.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "ZIZHAN_OUTER_NATIVE: REGISTERED 1:1 1080x2520 present hook (opt-in zizhan_outer_native=3)",
                        "MiniIOMobileFramebuffer: O-3 single TimingElement published (1080x2520 ID=1)",
                        "MiniIOMobileFramebuffer: O-3 soft-reload backboardd signaled (target=1080x2520)",
                        "ZIZHAN_OUTER_NATIVE: frame #1 1080x2520 stride=4352 rows=2520 dst=0xb8fc9900",
                        "ZIZHAN_OUTER_NATIVE: frame #326 1080x2520 stride=4352 rows=2520 dst=0xb8fc9900",
                        "ZIZHAN_OUTER_TOUCH_LIVE: DOWN events=14 posted=14 hud_taps=0 toggles=0 zooms=0 swipes=0/0 blocks=0 bar=0 vol=0 home=0 restored=1 irq_end=1",
                        "ZIZHAN_CAM_STREAM: IMX766 DIAG rdi0=0x811f90 top=0x100",
                        "ZIZHAN_CAM_STREAM: IMX766 IFE0_DIAG3 rup_clr=1 cfg1=0x81f5 fmc0=0x0 hc=0xffff0000 vc=0x3fff0000 dbg0=0x0 iso=0x0 fsr=0x400 gfsr=0x0 far=0x0 s0=0x10101010/0x30100f10/0x0",
                        "ZIZHAN_CAM_STREAM: IMX766 C-PHY LOCKED ife0=1 mode=0 bd=0x4000",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            on = doc["outer_native"]
            self.assertEqual(on["mode_registered"], 3)
            self.assertEqual(on["o3_timing_published_count"], 1)
            self.assertEqual(on["o3_soft_reload_count"], 1)
            self.assertEqual(on["native_frame_max"], 326)
            self.assertEqual(on["outer_touch_down_events"], 14)
            self.assertEqual(on["outer_touch_down_posted"], 14)
            cam = doc["camera_imx766"]
            self.assertEqual(cam["imx766_diag3_count"], 1)
            self.assertTrue(cam["imx766_rup_done_seen"])
            self.assertFalse(cam["imx766_err_pix_count_seen"])
            self.assertTrue(cam["imx766_buf_done_seen"])
            self.assertTrue(cam["imx766_dram_words_nonzero"])
            self.assertTrue(cam["imx766_locked_ife0"])
            self.assertFalse(doc["defaulton_profile_audit"]["default_off_clean"]["no_outer_native_default_on"])

    def test_phase53_imx766_raw10xl_af_and_o2_dispext0(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "p53.txt"
            j = Path(td) / "p53.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "ZIZHAN_CAM_STREAM: raw10_mode=2",
                        "ZIZHAN_CAM_STREAM: IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 bd=0x4000 bus0=0x0 wm24=0x9f540000 fifo=0x1",
                        "ZIZHAN_CAM_AF: LOCKED dac=860 sharpness=420 min_sharpness=120 discarded=10",
                        "ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=4120 raw_rgb=320/320/320 mean10=320 luma8=128",
                        "ZIZHAN_CAM_ISP: req=1 hw=1 raw10=1 isp_us=3890 raw_rgb=320/320/320 mean10=320 luma8=128",
                        "ZIZHAN_CAM_STREAM: CLOSED want_pos=1 hw_pos=1 frames=63 loops=64 rails_off=1",
                        "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)",
                        "MiniIOMobileFramebuffer: O-2 dispext0 swap #12 1080x2520 stride=4352 outerFn=1",
                        "MiniIOMobileFramebuffer: O-2 dispext0 hotplug connected=1 sec=1 hp=1 (no backboardd kill)",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            cam = doc["camera_imx766"]
            self.assertEqual(cam["imx766_raw10_mode_max"], 2)
            self.assertEqual(cam["imx766_isp_samples"], 2)
            self.assertEqual(cam["imx766_raw10_frames"], 2)
            self.assertEqual(cam["imx766_isp_us_p50"], 4120)
            self.assertEqual(cam["imx766_af_locked_count"], 1)
            self.assertEqual(cam["imx766_af_discarded_max"], 10)
            self.assertEqual(cam["imx766_closed_frames_max"], 63)
            on = doc["outer_native"]
            self.assertTrue(on["o2_dispext0_registered"])
            self.assertEqual(on["o2_dispext0_swap_max"], 12)
            self.assertEqual(on["o2_hotplug_count"], 1)
            self.assertEqual(on["o3_soft_reload_count"], 0)

    def test_phase57_phase58_carbon_r7_and_metal_exif_audio_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "p58.txt"
            j = Path(td) / "p58.json"
            p.write_text(
                "\n".join(
                    [
                        "Darwin Kernel Version 24.6.0",
                        "MiniIOMobileFramebuffer: O-2 secondary dispext0 registered (1080x2520 @ 120 Hz, id=2)",
                        "MiniIOMobileFramebuffer: O-2 dispext0 UserClient opened by backboardd[72] external-0",
                        "MiniIOMobileFramebuffer: O-2 dispext0 SetDisplayDevice idx=2",
                        "MiniIOMobileFramebuffer: O-2 dispext0 SetDigitalOutMode ack color=1 timing=2",
                        "MiniIOMobileFramebuffer: O-2 dispext0 swap #1 1080x2520 stride=4352 outerFn=1 SWAP_DEST={0,781,1080,958}",
                        "MiniIOMobileFramebuffer: O-2 dispext0 swap #18 1080x2520 stride=4352 outerFn=1 SWAP_DEST={0,0,1080,2520}",
                        "Zizhan avcap18: METAL_ISP READY dev=PongAdrenoGPU out=960x720 post=1 mode=buf2 warmup_us=38500",
                        "Zizhan avcap18: METAL_ISP frame#1 metal_us=6400 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63",
                        "Zizhan avcap18: METAL_ISP frame#15 metal_us=5100 post=1 cb=1.00 sharp=1.00 dgain=1.00 awb=1.87/1.63",
                        "Zizhan avcap18: PHOTO_EXIF ori=6 pos=1 lid=0 win_ori=1 bytes=215040",
                        "Zizhan avcap18: PHOTO_EXIF ori=5 pos=2 lid=0 win_ori=1 bytes=198200",
                        "ZIZHAN_AUDIO_SESSION: WebKit.GPU retry_activate opts=0x0 err=-50 -> ok=1 err2=0",
                        "ZIZHAN_AUDIO_SESSION: Bilibili retry_activate2 err=-50 -> ok=0 err2=-50",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            on = doc["outer_native"]
            self.assertEqual(on["o2_set_display_device_indices"], [2])
            self.assertTrue(on["o2_set_display_device_idx2_seen"])
            self.assertEqual(on["o2_digital_out_mode_acks"], 1)
            self.assertTrue(on["o2_external0_seen"])
            self.assertTrue(on["o2_centered_clone_dest_seen"])
            self.assertTrue(on["o2_full_panel_dest_seen"])
            cam = doc["camera_imx766"]
            self.assertEqual(cam["metal_isp_modes"], ["buf2"])
            self.assertTrue(cam["metal_isp_buf2_seen"])
            self.assertEqual(cam["metal_isp_warmup_us_max"], 38500)
            self.assertEqual(cam["metal_isp_frames_logged"], 2)
            self.assertEqual(cam["metal_isp_us_p90"], 6400)
            self.assertEqual(cam["phase57_photo_exif_hits"], 2)
            self.assertEqual(cam["phase57_photo_exif_orientations"], [5, 6])
            self.assertEqual(cam["phase57_audio_retry_hits"], 2)
            self.assertEqual(cam["phase57_audio_retry_ok"], 1)
            self.assertEqual(cam["phase57_audio_retry_procs"], ["Bilibili", "WebKit.GPU"])

    def test_phase68_telemetry_bg_non_blocking_but_core_daemon_still_fails(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-p68-") as td:
            td_p = Path(td)
            # 1. Pure Apple background telemetry crash + launchd throttle (Wave 1 analyticsd 3x SIGSEGV) -> PASS with visible warning
            p_ok = td_p / "analyticsd_only.txt"
            j_ok = td_p / "analyticsd_only.json"
            p_ok.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "com.apple.xpc.launchd|2026-12-14 19:26:17.712908 (system/com.apple.analyticsd [77]) <Notice>: exited due to SIGSEGV | sent by exc handler[77], ran for 14832ms",
                        "com.apple.xpc.launchd|2026-12-14 19:26:22.673524 (system/com.apple.analyticsd [248]) <Notice>: exited due to SIGSEGV | sent by exc handler[248], ran for 4955ms",
                        "com.apple.xpc.launchd|2026-12-14 19:26:29.526409 (system/com.apple.analyticsd [272]) <Notice>: exited due to SIGSEGV | sent by exc handler[272], ran for 6813ms",
                        "com.apple.xpc.launchd|2026-12-14 19:26:29.526710 (system/com.apple.analyticsd) <Notice>: Service only ran for 6 seconds. Pushing respawn out by 4 seconds.",
                    ]
                )
            )
            r_ok = self._run_doctor([str(p_ok), "--json", str(j_ok), "--quiet"])
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            d_ok = json.loads(j_ok.read_text(encoding="utf-8"))
            self.assertEqual(d_ok["overall_verdict"], "PASS")
            self.assertEqual(d_ok["redlines"]["total_redline_hits"], 0)
            self.assertEqual(d_ok["redlines"]["categories"]["core_daemon_crash"]["count"], 0)
            self.assertEqual(d_ok["redlines"]["categories"]["launchd_throttle"]["count"], 0)
            bd_ok = d_ok["redlines"]["daemon_crash_breakdown"]
            self.assertEqual(bd_ok["ui_core_hits"], 0)
            self.assertEqual(bd_ok["telemetry_bg_hits"], 3)
            self.assertEqual(bd_ok["telemetry_bg_throttle_hits"], 1)
            self.assertTrue(bd_ok["telemetry_bg_non_blocking"])
            self.assertEqual(len(bd_ok["telemetry_bg_samples"]), 4)
            self.assertTrue(any("telemetry_bg crash=3, throttle=1" in w for w in d_ok.get("warnings", [])))

            # 2. Real core daemon crash or throttle alongside analyticsd MUST STILL FAIL
            for proc_line, expected_cat in [
                (
                    "com.apple.xpc.launchd|2026-12-14 19:26:30.000000 (system/com.apple.backboardd [43]) <Notice>: exited due to SIGSEGV | ran for 5000ms",
                    "core_daemon_crash",
                ),
                (
                    "com.apple.xpc.launchd|2026-12-14 19:26:31.000000 (user/501/com.apple.audiomxd) <Notice>: Service only ran for 2 seconds. Pushing respawn out by 8 seconds.",
                    "launchd_throttle",
                ),
            ]:
                p_bad = td_p / f"bad_{expected_cat}.txt"
                j_bad = td_p / f"bad_{expected_cat}.json"
                p_bad.write_bytes(
                    build_synthetic_klog(
                        extra_lines=[
                            "com.apple.xpc.launchd|2026-12-14 19:26:17.712908 (system/com.apple.analyticsd [77]) <Notice>: exited due to SIGSEGV | ran for 14832ms",
                            proc_line,
                        ]
                    )
                )
                r_bad = self._run_doctor([str(p_bad), "--json", str(j_bad), "--quiet"])
                self.assertEqual(r_bad.returncode, 1)
                d_bad = json.loads(j_bad.read_text(encoding="utf-8"))
                self.assertEqual(d_bad["overall_verdict"], "FAIL")
                self.assertEqual(d_bad["redlines"]["categories"][expected_cat]["count"], 1)

    def test_phase84_near_oom_128_256m_slpi_benign_gyr_scope_thermal_and_bad_regex(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-p84-") as td:
            td_p = Path(td)
            p = td_p / "p84.txt"
            j = td_p / "p84.json"
            p.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "PONG ADRENO: client Maps closed slot 6 peak 127 of 128 MiB",
                        "PONG ADRENO: client Photos closed slot 3 peak 250 of 256 MiB",
                        "Camera[347:9001] native-metal: texture refused: OutOfMemory(Device)",
                        "native-metal: buffer refused: OutOfMemory(Device)",
                        "ZIZHAN_SLPI: RUNNING sensors=7 error=none err=0",
                        "ZIZHAN_SLPI: stats gyr=9999 acc=10",
                        "ZIZHAN_COMPAT_SENSORS40_P1: acc=40 gyr=40 mag=40 dm=40",
                        "ZIZHAN_THERMAL: summary max_cpu=51000 max_gpu=49000 cap=0/0",
                        "ZIZHAN_THERMAL: sample max_cpu=59200 max_gpu=56400 reason=NONE",
                    ]
                )
            )
            r = self._run_doctor([str(p), "--json", str(j), "--quiet"])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(j.read_text(encoding="utf-8"))
            ga = doc["gpu_surface_anomalies"]
            self.assertEqual(ga["metal_oom_count"], 2, ga)
            self.assertEqual(ga["metal_oom_procs"], ["Camera"], ga)
            self.assertEqual(len(ga["window_near_oom"]), 2, ga)
            self.assertEqual([w["window_mib"] for w in ga["window_near_oom"]], [128, 256])
            self.assertEqual(ga["window_64m_near_oom"], [])
            self.assertTrue(any("slots 3-4" in w for w in doc["warnings"]), doc["warnings"])
            sv = doc["slpi_vrr"]
            self.assertEqual(sv["slpi_errors"], 0, sv)
            self.assertEqual(sv["coremotion_gyr_max"], 40, sv)
            bt = doc["battery_thermal"]
            self.assertAlmostEqual(bt["tsens_max_cpu_c"], 59.2)
            self.assertAlmostEqual(bt["tsens_max_gpu_c"], 56.4)

            # Invalid CLI regex must fail cleanly with exit 2 (no unhandled re.error traceback)
            r_bad_re = self._run_doctor([str(p), "--allow-jetsam-proc", "[unclosed", "--quiet"])
            self.assertEqual(r_bad_re.returncode, 2)
            self.assertIn("Invalid regex", r_bad_re.stderr)

    def test_phase93_audio_hal_bindfs_and_factory_accepted_gate(self) -> None:
        """Phase 93: Wave A-2 (result=0 + factory accepted -> PASS) vs Phase 91 Step 1 (result=-1 errno=1 -> FAIL audio_hal_bindfs_failed) vs missing HAL."""
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-p93-") as td:
            td_p = Path(td)

            # 1) Wave A-2 real log signature: bindfs result=0 errno=0 + ZizhanAudio HAL factory accepted -> PASS
            p_wave_a2 = td_p / "wave-a2.txt"
            j_wave_a2 = td_p / "wave-a2.json"
            p_wave_a2.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "Pong init: Darwin24 board HAL view result=0 errno=0",
                        "Dec 17 13:20:18  audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted",
                    ]
                )
            )
            r_ok = self._run_doctor([str(p_wave_a2), "--strict", "--require-audio-hal", "--json", str(j_wave_a2), "--quiet"])
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
            d_ok = json.loads(j_wave_a2.read_text(encoding="utf-8"))
            self.assertEqual(d_ok["overall_verdict"], "PASS", d_ok)
            self.assertEqual(d_ok["redlines"]["categories"]["audio_hal_bindfs_failed"]["count"], 0)
            ah_ok = d_ok["audio_hal"]
            self.assertEqual(ah_ok["status"], "OK", ah_ok)
            self.assertTrue(ah_ok["bindfs_observed"])
            self.assertEqual(ah_ok["bindfs_result"], 0)
            self.assertEqual(ah_ok["bindfs_errno"], 0)
            self.assertFalse(ah_ok["bindfs_failed"])
            self.assertTrue(ah_ok["factory_accepted"])
            self.assertEqual(ah_ok["factory_accepted_count"], 1)
            self.assertFalse(ah_ok["audio_hal_not_loaded"])

            # 2) Phase 91 Step 1 real log signature: bindfs result=-1 errno=1 + 0 HAL lines -> HARD FAIL audio_hal_bindfs_failed (even without --require-audio-hal)
            p_p91 = td_p / "phase91-step1.txt"
            j_p91 = td_p / "phase91-step1.json"
            p_p91.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "Pong init: Darwin24 board HAL view result=-1 errno=1",
                    ]
                )
            )
            r_p91 = self._run_doctor([str(p_p91), "--strict", "--json", str(j_p91), "--quiet"])
            self.assertEqual(r_p91.returncode, 1)
            d_p91 = json.loads(j_p91.read_text(encoding="utf-8"))
            self.assertEqual(d_p91["overall_verdict"], "FAIL", d_p91)
            self.assertEqual(d_p91["redlines"]["verdict"], "FAIL")
            self.assertEqual(d_p91["redlines"]["categories"]["audio_hal_bindfs_failed"]["count"], 1)
            ah_p91 = d_p91["audio_hal"]
            self.assertEqual(ah_p91["status"], "BINDFS_FAILED", ah_p91)
            self.assertTrue(ah_p91["bindfs_failed"])
            self.assertEqual(ah_p91["bindfs_result"], -1)
            self.assertEqual(ah_p91["bindfs_errno"], 1)
            self.assertFalse(ah_p91["factory_accepted"])
            self.assertTrue(any("audio_hal_bindfs_failed" in w for w in d_p91["warnings"]), d_p91["warnings"])

            # 3) bindfs result=0 errno=0 but 0 ZizhanAudio HAL factory accepted -> audio_hal_not_loaded warning & --require-audio-hal FAIL
            p_nohal = td_p / "no-hal.txt"
            j_nohal = td_p / "no-hal.json"
            p_nohal.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "Pong init: Darwin24 board HAL view result=0 errno=0",
                        "Dec 17 21:01:00  audiomxd[86] <Notice>: started without ZizhanAudio",
                    ]
                )
            )
            r_nohal_req = self._run_doctor([str(p_nohal), "--strict", "--require-audio-hal", "--json", str(j_nohal), "--quiet"])
            self.assertEqual(r_nohal_req.returncode, 1)
            d_nohal = json.loads(j_nohal.read_text(encoding="utf-8"))
            self.assertEqual(d_nohal["overall_verdict"], "FAIL", d_nohal)
            self.assertEqual(d_nohal["audio_hal"]["status"], "NOT_LOADED", d_nohal["audio_hal"])
            self.assertTrue(d_nohal["audio_hal"]["audio_hal_not_loaded"])
            self.assertEqual(d_nohal["audio_hal"]["gate_reason"], "audio_hal_not_loaded")
            self.assertTrue(any("audio_hal_not_loaded" in w for w in d_nohal["warnings"]), d_nohal["warnings"])

            # 4) Ring-wrapped log without early boot must NOT false-positive audio_hal_not_loaded
            p_wrap = td_p / "wrapped.txt"
            j_wrap = td_p / "wrapped.json"
            p_wrap.write_bytes(build_synthetic_klog(include_banner=False))
            r_wrap = self._run_doctor([str(p_wrap), "--strict", "--require-audio-hal", "--json", str(j_wrap), "--quiet"])
            self.assertEqual(r_wrap.returncode, 0, r_wrap.stderr)
            d_wrap = json.loads(j_wrap.read_text(encoding="utf-8"))
            self.assertEqual(d_wrap["overall_verdict"], "PASS", d_wrap)
            self.assertFalse(d_wrap["audio_hal"]["audio_hal_not_loaded"])

    def test_phase97c_r12_audio_hal_telemetry_and_nonblocking_66681_warning(self) -> None:
        """Phase 97C R12: routing_mode, prewarm strip/skip, start_probe metrics, and non-blocking OBS-17/C2 -66681 warning."""
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-p97c-") as td:
            td_p = Path(td)

            # 1) Phase 97C Wave 1 real log format: builtin-codec + prewarm_stripped + -66681 start_probe
            p_w1 = td_p / "wave1-p97c.txt"
            j_w1 = td_p / "wave1-p97c.json"
            m_w1 = td_p / "wave1-p97c.md"
            p_w1.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "Pong init: Darwin24 board HAL view result=0 errno=0",
                        "Dec 17 13:20:18  audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted",
                        "Dec 17 13:20:18  audiomxd[86] <Notice>: ZizhanAudio HAL: routing mode=builtin-codec",
                        "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0",
                        "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0",
                        "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3047 avas_active=1",
                        "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3086 avas_active=1",
                        "ZIZHAN_AUDIO_START_PROBE: com.apple.WebKit.GPU fn=AudioOutputUnitStart rc=0 (0x0) dt_ms=14 avas_active=1",
                    ]
                )
            )
            r_w1 = self._run_doctor(
                [str(p_w1), "--strict", "--require-audio-hal", "--json", str(j_w1), "--md", str(m_w1), "--quiet"]
            )
            self.assertEqual(r_w1.returncode, 0, r_w1.stderr)
            d_w1 = json.loads(j_w1.read_text(encoding="utf-8"))
            self.assertEqual(d_w1["overall_verdict"], "PASS", d_w1)
            self.assertEqual(len(d_w1["redlines"]["categories"]), 13)
            self.assertEqual(d_w1["redlines"]["total_redline_hits"], 0)
            ah = d_w1["audio_hal"]
            self.assertEqual(ah["status"], "OK")
            self.assertEqual(ah["routing_mode"], "builtin-codec")
            self.assertEqual(ah["prewarm_stripped_count"], 2)
            self.assertEqual(ah["prewarm_skipped_count"], 0)
            self.assertEqual(ah["start_probe_total"], 3)
            self.assertEqual(ah["start_probe_err_66681_count"], 2)
            self.assertEqual(ah["start_probe_max_dt_ms"], 3086)
            self.assertTrue(
                any("OBS-17/C2" in w and "-66681" in w and "kAudioQueueErr_CannotStart" in w for w in d_w1["warnings"]),
                d_w1["warnings"],
            )
            md_w1 = m_w1.read_text(encoding="utf-8")
            self.assertIn("`routing_mode`=`builtin-codec`", md_w1)
            self.assertIn("prewarm strip/skip=`2/0`", md_w1)
            self.assertIn("start_probe=`3` (`-66681`=`2`, `max_dt_ms`=`3086`)", md_w1)
            self.assertIn("OBS-17/C2", md_w1)

            # 2) Legacy-thun + opts=0x20000000->0x0 compat + skipped_prewarm=1 + clean rc=0 probe -> zero false warning
            p_leg = td_p / "legacy-clean.txt"
            j_leg = td_p / "legacy-clean.json"
            p_leg.write_bytes(
                build_synthetic_klog(
                    extra_lines=[
                        "Pong init: Darwin24 board HAL view result=0 errno=0",
                        "Dec 17 13:20:18  audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted",
                        "Dec 17 13:20:18  audiomxd[86] <Notice>: ZizhanAudio HAL: routing mode=legacy-thun",
                        "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x20000000->0x0 ok=1 err=0",
                        "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 skipped_prewarm=1 raw_opts=0x20000000 mode=2",
                        "ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 skipped_prewarm=1 raw_opts=0x20000000 mode=2",
                        "ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioOutputUnitStart rc=0 (0x0) dt_ms=12 avas_active=1",
                    ]
                )
            )
            r_leg = self._run_doctor([str(p_leg), "--strict", "--require-audio-hal", "--json", str(j_leg), "--quiet"])
            self.assertEqual(r_leg.returncode, 0, r_leg.stderr)
            d_leg = json.loads(j_leg.read_text(encoding="utf-8"))
            self.assertEqual(d_leg["overall_verdict"], "PASS")
            ah_leg = d_leg["audio_hal"]
            self.assertEqual(ah_leg["routing_mode"], "legacy-thun")
            self.assertEqual(ah_leg["prewarm_stripped_count"], 1)
            self.assertEqual(ah_leg["prewarm_skipped_count"], 2)
            self.assertEqual(ah_leg["start_probe_total"], 1)
            self.assertEqual(ah_leg["start_probe_err_66681_count"], 0)
            self.assertEqual(ah_leg["start_probe_max_dt_ms"], 12)
            self.assertFalse(any("OBS-17/C2" in w or "-66681" in w for w in d_leg["warnings"]))

            # 3) Absent audio probe/prewarm stays clean with None/0 defaults
            p_abs = td_p / "absent-audio.txt"
            j_abs = td_p / "absent-audio.json"
            p_abs.write_bytes(build_synthetic_klog())
            r_abs = self._run_doctor([str(p_abs), "--strict", "--json", str(j_abs), "--quiet"])
            self.assertEqual(r_abs.returncode, 0, r_abs.stderr)
            d_abs = json.loads(j_abs.read_text(encoding="utf-8"))
            ah_abs = d_abs["audio_hal"]
            self.assertIsNone(ah_abs["routing_mode"])
            self.assertEqual(ah_abs["prewarm_stripped_count"], 0)
            self.assertEqual(ah_abs["prewarm_skipped_count"], 0)
            self.assertEqual(ah_abs["start_probe_total"], 0)
            self.assertEqual(ah_abs["start_probe_err_66681_count"], 0)
            self.assertIsNone(ah_abs["start_probe_max_dt_ms"])
            self.assertFalse(any("OBS-17/C2" in w for w in d_abs["warnings"]))

    def test_klog_nul_bytes_and_bare_cr_normalization(self) -> None:
        """Embedded NUL bytes, NUL-only buffers, multi-CR-LF, and bare CR separators must parse cleanly."""
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-nulcr-") as td:
            td_p = Path(td)

            # 1) NUL-only ramoops buffer must be treated as empty_or_whitespace_klog (rc=1)
            p_nul = td_p / "nul-only.txt"
            j_nul = td_p / "nul-only.json"
            p_nul.write_bytes(b"\x00" * 512 + b"\r\r\n")
            r_nul = self._run_doctor([str(p_nul), "--json", str(j_nul), "--quiet"])
            self.assertEqual(r_nul.returncode, 1)
            d_nul = json.loads(j_nul.read_text(encoding="utf-8"))
            self.assertEqual(d_nul["overall_verdict"], "FAIL")
            self.assertEqual(d_nul["error"], "empty_or_whitespace_klog")

            # 2) Leading NUL before Darwin banner + bare CR splitting lines + embedded NUL in payload
            console_raw = (
                b"\x00\x00Darwin Kernel Version 24.6.0: Fri Dec 18 11:00:00 CST 2026; root:xnu-11215/b\r\r\n"
                b"Pong init: Darwin24 board HAL view result=0 errno=0\r"
                b"Dec 18 11:00:01  audiomxd[86] <Notice>: ZizhanAudio HAL: AudioServerPlugIn factory accepted\r"
                b"Dec 18 11:00:01  audiomxd[86] <Notice>: ZizhanAudio HAL: routing mode=builtin-codec\r\r\n"
                b"NSCocoaErrorDomain \"file b\x00\x1cfoo.plistb\x00\x1d\"\r\n"
                b"ZIZHAN_AUDIO_SESSION: mediaplaybackd setActive=1 opts=0x0 ok=1 err=0 prewarm_stripped=0x20000000->0x0\r"
                b"ZIZHAN_AUDIO_START_PROBE: bili-universal fn=AudioQueueStart rc=-66681 (0xfffefb87) dt_ms=3055 avas_active=1\r\n"
            )
            diag_raw = (
                b"PONG ZC deadline: frames 10 in-place 10, fence wait avg 50 max 200 us "
                b"(timeouts 0, mode 1 saved 10), latch wait avg 10 max 50 us (timeouts 0)\r\n"
            )
            blob = (
                b"XNULOG v1 (zizhan klog: reason 1, flush 2)\r\n"
                + f"\x00===== CONSOLE @85200000 sig=5a4c4f47 start=0 size={len(console_raw):x} =====\r\r\n".encode("ascii")
                + console_raw
                + f"===== DIAG @85400000 sig=5a4c4f47 start=0 size={len(diag_raw):x} =====\r\n".encode("ascii")
                + diag_raw
            )
            p_mix = td_p / "mixed-nul-cr.txt"
            j_mix = td_p / "mixed-nul-cr.json"
            m_mix = td_p / "mixed-nul-cr.md"
            p_mix.write_bytes(blob)
            r_mix = self._run_doctor(
                [str(p_mix), "--strict", "--require-audio-hal", "--json", str(j_mix), "--md", str(m_mix), "--quiet"]
            )
            self.assertEqual(r_mix.returncode, 0, r_mix.stderr)
            j_txt = j_mix.read_text(encoding="utf-8")
            m_txt = m_mix.read_text(encoding="utf-8")
            self.assertNotIn("\x00", j_txt)
            self.assertNotIn("\\u0000", j_txt)
            self.assertNotIn("\x00", m_txt)
            d_mix = json.loads(j_txt)
            self.assertEqual(d_mix["overall_verdict"], "PASS")
            self.assertFalse(d_mix["boot_milestones"]["ring_wrapped"])
            self.assertEqual([z["name"] for z in d_mix["zones"]], ["CONSOLE", "DIAG"])
            self.assertEqual(d_mix["gpu_fence"]["zc"]["frames"], 10)
            ah_mix = d_mix["audio_hal"]
            self.assertEqual(ah_mix["status"], "OK")
            self.assertEqual(ah_mix["routing_mode"], "builtin-codec")
            self.assertEqual(ah_mix["prewarm_stripped_count"], 1)
            self.assertEqual(ah_mix["start_probe_total"], 1)
            self.assertEqual(ah_mix["start_probe_err_66681_count"], 1)
            self.assertEqual(ah_mix["start_probe_max_dt_ms"], 3055)

    @staticmethod
    def _zc_line(frames: int, saved: int, tag: str = "64") -> str:
        return (
            f"PONG ZC {tag}: frames {frames} in-place 85, fence wait avg 600 max 9000 us "
            f"(timeouts 0, mode 2 saved {saved}), latch wait avg 1000 max 8000 us (timeouts 0)"
        )

    def _doctor_json(self, extra_lines: list[str], flags: list[str] | None = None) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory(prefix="zizhan-doc-task19-") as td:
            p = Path(td) / "k.txt"
            j = Path(td) / "k.json"
            p.write_bytes(build_synthetic_klog(extra_lines=extra_lines))
            r = self._run_doctor([str(p), "--json", str(j), "--quiet", *(flags or [])])
            return r.returncode, json.loads(j.read_text(encoding="utf-8"))

    def test_task19_compositor_stall_normal_mode2_ratio_not_flagged(self) -> None:
        # Phase 98G-adjacent healthy pattern: saved grows much slower than frames.
        seq = [(64, 33), (128, 69), (192, 115), (512, 263), (1152, 354), (4032, 633), (9024, 988)]
        rc, doc = self._doctor_json([self._zc_line(f, sv) for f, sv in seq], ["--strict-compositor-stall"])
        cs = doc["compositor_stall"]
        self.assertEqual(rc, 0)
        self.assertFalse(cs["detected"])
        self.assertEqual(cs["max_streak_frames"], 0)
        self.assertIsNone(cs["start_frame"])
        self.assertEqual(cs["samples"], len(seq))
        self.assertFalse(any("compositor_stall" in w for w in doc["warnings"]))
        # mode 1 `saved == frames` deadline summary in the healthy fixture must not trip the detector.
        self.assertEqual(doc["overall_verdict"], "PASS")

    def test_task19_compositor_stall_phase98g_100pct_streak_detected(self) -> None:
        seq = [
            (5696, 971), (6272, 1217), (6848, 1432),
            (7424, 1633), (7616, 1825), (7744, 1953), (8064, 2273), (14272, 8481),
        ]
        lines = [self._zc_line(f, sv) for f, sv in seq]
        rc, doc = self._doctor_json(lines)
        cs = doc["compositor_stall"]
        self.assertEqual(rc, 0, "default mode is warning-only, historical replays stay compatible")
        self.assertTrue(cs["detected"])
        self.assertEqual(cs["max_streak_frames"], 6848)
        self.assertEqual(cs["max_streak_saved"], 6848)
        self.assertEqual((cs["start_frame"], cs["end_frame"]), (7424, 14272))
        self.assertTrue(any("compositor_stall" in w for w in doc["warnings"]))
        self.assertEqual(doc["overall_verdict"], "PASS")
        self.assertFalse(cs["gate_failed"])
        rc_s, doc_s = self._doctor_json(lines, ["--strict-compositor-stall"])
        self.assertEqual(rc_s, 1)
        self.assertEqual(doc_s["overall_verdict"], "FAIL")
        self.assertTrue(doc_s["compositor_stall"]["gate_failed"])

    def test_task19_compositor_stall_below_1000_frames_and_counter_reset(self) -> None:
        # 960-frame 100% streak: strictly under threshold -> no false positive.
        rc, doc = self._doctor_json(
            [self._zc_line(f, sv) for f, sv in [(64, 11), (128, 38), (192, 80), (1152, 1040), (1344, 1080)]]
        )
        self.assertEqual(rc, 0)
        self.assertFalse(doc["compositor_stall"]["detected"])
        self.assertEqual(doc["compositor_stall"]["max_streak_frames"], 960)
        # A non-stalled interval breaks the streak; two 600-frame halves never add up.
        _, doc2 = self._doctor_json(
            [self._zc_line(f, sv) for f, sv in [(100, 10), (700, 610), (800, 640), (1400, 1240)]]
        )
        self.assertFalse(doc2["compositor_stall"]["detected"])
        self.assertEqual(doc2["compositor_stall"]["max_streak_frames"], 600)
        # Exactly 1000 frames qualifies.
        _, doc3 = self._doctor_json([self._zc_line(100, 10), self._zc_line(1100, 1010)])
        self.assertTrue(doc3["compositor_stall"]["detected"])
        self.assertEqual(doc3["compositor_stall"]["max_streak_frames"], 1000)

    def test_task19_du176_gpu_window_slot_telemetry_maps_384(self) -> None:
        rc, doc = self._doctor_json(
            [
                "PONG ADRENO: client backboardd slot 0 window 640 MiB",
                "PONG ADRENO: client SBRendererService slot 2 window 320 MiB",
                "PONG ADRENO: client Photos slot 3 window 256 MiB",
                "PONG ADRENO: client PhotosPosterProvide slot 23 window 32 MiB",
                "PONG ADRENO: client Maps slot 4 window 384 MiB",
                "PONG ADRENO: client Maps closed slot 4 peak 120 of 384 MiB",
            ]
        )
        self.assertEqual(rc, 0)
        gw = doc["gpu_window_slots"]
        self.assertEqual(gw["maps_window_mib"], 384)
        self.assertEqual(gw["maps_status"], "OK_384")
        self.assertEqual(gw["clients"]["Maps"], {"samples": 1, "max_window_mib": 384, "slot": 4})
        self.assertEqual(gw["clients"]["backboardd"]["max_window_mib"], 640)
        self.assertEqual(gw["clients"]["SBRendererService"]["max_window_mib"], 320)
        self.assertEqual(gw["clients"]["Photos"]["max_window_mib"], 256)
        self.assertFalse(any("DU-176" in w for w in doc["warnings"]))
        # Legacy 256 MiB Maps slot is flagged; absent Maps is neutral.
        _, legacy = self._doctor_json(["PONG ADRENO: client Maps slot 4 window 256 MiB"])
        self.assertEqual(legacy["gpu_window_slots"]["maps_status"], "LEGACY_256")
        self.assertTrue(any("DU-176" in w for w in legacy["warnings"]))
        _, absent = self._doctor_json([])
        self.assertEqual(absent["gpu_window_slots"]["maps_status"], "ABSENT")
        self.assertIsNone(absent["gpu_window_slots"]["maps_window_mib"])
        self.assertFalse(absent["gpu_window_slots"]["maps_512m_ok"])
        # v71 512 MiB Maps slot 3 stays compatible with OK_384 and marks maps_512m_ok=True.
        rc512, doc512 = self._doctor_json(
            [
                "PONG ADRENO: client Maps slot 3 window 512 MiB",
                "PONG ADRENO: client Maps closed slot 3 peak 408 of 512 MiB",
            ]
        )
        self.assertEqual(rc512, 0)
        self.assertEqual(doc512["gpu_window_slots"]["maps_status"], "OK_384")
        self.assertEqual(doc512["gpu_window_slots"]["maps_window_mib"], 512)
        self.assertTrue(doc512["gpu_window_slots"]["maps_512m_ok"])
        self.assertFalse(any("DU-176" in w for w in doc512["warnings"]))


    @staticmethod
    def _wm(client: str, slot: int, pct: int, peak: int, win: int, live: int, live_peak: int, objs: str, ref: int, req: int) -> str:
        return (
            f"PONG ADRENO: client {client} slot {slot} watermark {pct}% peak {peak}/{win} MiB "
            f"live {live} MiB live_peak {live_peak} MiB objs {objs} refused {ref} last_req {req}"
        )

    @staticmethod
    def _closed_v65(client: str, slot: int, peak: int, win: int, live_peak: int, objs_peak: int, ref: int, ovf: int) -> str:
        return (
            f"PONG ADRENO: client {client} closed slot {slot} peak {peak} of {win} MiB "
            f"(live_peak {live_peak} MiB objs_peak {objs_peak} refused {ref} overflow {ovf})"
        )

    def test_live_window_probe_true_live_demand(self) -> None:
        w = self._wm
        rc, doc = self._doctor_json([
            "PONG ADRENO: client Maps slot 3 window 384 MiB",
            w("Maps", 3, 50, 200, 384, 190, 195, "40/45", 0, 4096),
            w("Maps", 3, 75, 290, 384, 280, 285, "60/66", 0, 8192),
            w("Maps", 3, 90, 350, 384, 340, 345, "80/85", 0, 16384),
            w("Maps", 3, 100, 383, 384, 360, 360, "90/95", 1, 32768),
            self._closed_v65("Maps", 3, 383, 384, 360, 95, 1, 0),
        ])
        self.assertEqual(rc, 0)
        lp = doc["gpu_window_slots"]["live_window_probe"]
        self.assertTrue(lp["observed"])
        self.assertEqual(lp["maps_diagnosis"], "TRUE_LIVE_DEMAND")
        m = lp["clients"]["Maps"]
        self.assertEqual(m["diagnosis"], "TRUE_LIVE_DEMAND")
        self.assertEqual((m["slot"], m["window_mib"], m["peak_mib"], m["live_peak_mib"]), (3, 384, 383, 360))
        self.assertEqual((m["objs_peak"], m["refused"], m["overflow"], m["last_req_kib"]), (95, 1, 0, 32768))
        self.assertEqual(m["watermarks_seen"], [50, 75, 90, 100])
        # Legacy fields untouched.
        self.assertEqual(doc["gpu_window_slots"]["clients"]["Maps"], {"samples": 1, "max_window_mib": 384, "slot": 3})
        self.assertEqual(doc["gpu_window_slots"]["maps_status"], "OK_384")

    def test_live_window_probe_fragmentation_or_deferred_reap(self) -> None:
        rc, doc = self._doctor_json([
            "PONG ADRENO: client Maps slot 3 window 384 MiB",
            self._wm("Maps", 3, 100, 383, 384, 100, 140, "20/30", 1, 65536),
            self._closed_v65("Maps", 3, 383, 384, 140, 30, 1, 0),
        ])
        self.assertEqual(rc, 0)
        lp = doc["gpu_window_slots"]["live_window_probe"]
        self.assertEqual(lp["maps_diagnosis"], "FRAGMENTATION_OR_DEFERRED_REAP")
        self.assertEqual(lp["clients"]["Maps"]["live_peak_mib"], 140)
        self.assertEqual(lp["clients"]["Maps"]["refused"], 1)

    def test_live_window_probe_mixed_low_and_other_clients(self) -> None:
        # live 0.70, peak 0.90 -> MIXED_PRESSURE; Photos peak 20/256 -> LOW_PRESSURE.
        rc, doc = self._doctor_json([
            self._closed_v65("Maps", 3, 346, 384, 269, 50, 0, 0),
            self._closed_v65("Photos", 5, 20, 256, 10, 4, 0, 0),
            self._closed_v65("SomeHeavy", 6, 120, 128, 110, 4, 0, 0),
        ])
        self.assertEqual(rc, 0)
        lp = doc["gpu_window_slots"]["live_window_probe"]
        self.assertEqual(lp["maps_diagnosis"], "MIXED_PRESSURE")
        self.assertEqual(lp["clients"]["Photos"]["diagnosis"], "LOW_PRESSURE")
        self.assertEqual(lp["clients"]["SomeHeavy"]["diagnosis"], "TRUE_LIVE_DEMAND")

    def test_live_window_probe_legacy_logs_unobserved(self) -> None:
        # v63/v64 closed line without the v65 tail and no watermark lines.
        rc, doc = self._doctor_json([
            "PONG ADRENO: client Maps slot 4 window 384 MiB",
            "PONG ADRENO: client Maps closed slot 4 peak 383 of 384 MiB",
        ])
        self.assertEqual(rc, 0)
        gw = doc["gpu_window_slots"]
        self.assertEqual(gw["live_window_probe"], {"observed": False, "clients": {}, "maps_diagnosis": "UNOBSERVED"})
        self.assertEqual(gw["maps_status"], "OK_384")
        _, absent = self._doctor_json([])
        self.assertFalse(absent["gpu_window_slots"]["live_window_probe"]["observed"])

    def test_live_window_probe_classifier_boundaries(self) -> None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("zizhan_klog_doctor_t31", DOCTOR)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        c = mod.classify_live_window
        self.assertEqual(c(100, 90, 80), "TRUE_LIVE_DEMAND")
        self.assertEqual(c(100, 90, 60), "FRAGMENTATION_OR_DEFERRED_REAP")
        self.assertEqual(c(100, 90, 61), "MIXED_PRESSURE")
        self.assertEqual(c(100, 79, 50), "LOW_PRESSURE")
        self.assertEqual(c(100, 90, None), "UNOBSERVED")
        self.assertEqual(c(0, 90, 50), "UNOBSERVED")


if __name__ == "__main__":
    unittest.main()
