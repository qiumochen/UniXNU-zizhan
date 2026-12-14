#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 67 pure-host ASan/UBSan & offline Python/Shell regressions:
- Remaining PongPower drivers (Audio/VPU/SLPI/GNSS)
- Replug/wait/diagnostics/smoke & userland build/policy scripts (ZERO device contact)
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[3]
DRIVERS = ROOT / "drivers/PongPower"
MAC_TOOLS = ROOT / "tools/zizhan/mac"
USERLAND = ROOT / "userland"
CPP_SRC = Path(__file__).resolve().with_suffix(".cpp")


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"failed to load {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cpp_drivers_asan() -> None:
    with tempfile.TemporaryDirectory(prefix="phase67-cpp-") as td:
        tdp = Path(td)
        common = [
            "-O2", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-I", str(DRIVERS),
        ]
        objs = []
        for cname in ("ShengGpr.c", "ShengAudioReach.c", "ZizhanAudioBatch.c"):
            obj = tdp / (cname + ".o")
            subprocess.run(
                [os.environ.get("CC", "cc"), "-std=c11", *common, "-c", str(DRIVERS / cname), "-o", str(obj)],
                check=True, timeout=60,
            )
            objs.append(str(obj))
        exe = tdp / "phase67-audit"
        subprocess.run(
            [os.environ.get("CXX", "c++"), "-std=c++17", *common, str(CPP_SRC), *objs, "-o", str(exe)],
            check=True, timeout=60,
        )
        out = subprocess.check_output([str(exe)], text=True, timeout=30)
        assert "PASS phase67-audit C++17 ASan/UBSan" in out, out
        print(out.strip())


def test_driver_source_invariants() -> None:
    pa = (DRIVERS / "PongAudio.cpp").read_text(encoding="utf-8")
    assert "void close()" in pa
    assert "lease[0]>0x100000000ull-BufferBytes" in pa
    assert "closeGraphs()" in pa
    assert "if(!__atomic_load_n(&serving,__ATOMIC_ACQUIRE))" in pa

    pas = (DRIVERS / "PongAudioService.cpp").read_text(encoding="utf-8")
    assert "uint32_t startedOutput = 0;" in pas
    assert "__atomic_exchange_n(&startedOutput, 0u, __ATOMIC_ACQ_REL)" in pas

    nal = (DRIVERS / "ZizhanVpuNalConvert.h").read_text(encoding="utf-8")
    assert "TOCTOU double-fetch guard" in nal


def test_shell_scripts_offline() -> None:
    # 1. boot.sh syntax + no-arg exit 2 (NO_IMAGE, not unbound variable) + symlink fallback preserves --pre-reset-dwc3
    subprocess.run(["bash", "-n", str(MAC_TOOLS / "boot.sh")], check=True, timeout=10)
    subprocess.run(["bash", "-n", str(MAC_TOOLS / "usbkick.sh")], check=True, timeout=10)
    subprocess.run(["bash", "-n", str(MAC_TOOLS / "cycle.sh")], check=True, timeout=10)

    r_noarg = subprocess.run(["bash", str(MAC_TOOLS / "boot.sh")], capture_output=True, text=True, check=False)
    assert r_noarg.returncode == 2 and "NO_IMAGE" in r_noarg.stdout, (r_noarg.returncode, r_noarg.stdout, r_noarg.stderr)

    with tempfile.TemporaryDirectory(prefix="p67-boot-") as td:
        tdp = Path(td)
        fake_repo_mac = tdp / "UniXNU-zizhan/tools/zizhan/mac"
        fake_repo_mac.mkdir(parents=True)
        captured = tdp / "attach-args.txt"
        (fake_repo_mac / "usb-attach.py").write_text(
            f"import sys, pathlib; pathlib.Path({str(captured)!r}).write_text(' '.join(sys.argv[1:])); sys.exit(0)\n",
            encoding="utf-8",
        )
        (fake_repo_mac / "lan-rescue.py").write_text("import sys; print('{}')\n", encoding="utf-8")
        (fake_repo_mac / "wait-android.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
        (tdp / "fastboot-boot.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        img = tdp / "dummy.img"
        img.write_bytes(b"ANDROID!")
        boot_link = tdp / "boot.sh"
        os.symlink(MAC_TOOLS / "boot.sh", boot_link)
        env = dict(os.environ, ZIZHAN_SRC=str(tdp), ZIZHAN_SKIP_COOLDOWN_HINT="1")
        r_boot = subprocess.run(["bash", str(boot_link), str(img)], env=env, capture_output=True, text=True, check=False)
        assert r_boot.returncode == 0, (r_boot.returncode, r_boot.stdout, r_boot.stderr)
        assert "--pre-reset-dwc3" in captured.read_text(encoding="utf-8"), captured.read_text(encoding="utf-8")

    # 2. usbkick.sh remember creates missing logs/ dir atomically
    with tempfile.TemporaryDirectory(prefix="p67-usbkick-") as td:
        tdp = Path(td)
        fake_uhub = tdp / "fake-uhubctl.sh"
        fake_uhub.write_text(
            "#!/bin/bash\n"
            "echo 'Current status for hub 8-3 [05ac:8009 Apple Inc. USB2.0 Hub 7423J07, USB 2.00, 4 ports, ppps]'\n"
            "echo '  Port 1: 0103 power enable connect [18d1:4ee7 Xiaomi]'\n",
            encoding="utf-8",
        )
        fake_uhub.chmod(0o755)
        env = dict(os.environ, ZIZHAN_SRC=str(tdp), UHUBCTL_BIN=str(fake_uhub))
        r_rem = subprocess.run(["bash", str(MAC_TOOLS / "usbkick.sh"), "remember"], env=env, capture_output=True, text=True, check=False)
        assert r_rem.returncode == 0, (r_rem.returncode, r_rem.stdout, r_rem.stderr)
        assert (tdp / "logs/phone-port.txt").read_text(encoding="utf-8").strip() == "8-3 1"

    # 3. cycle.sh rejects non-numeric WAIT cleanly with exit 2 and contains EXIT usb-restore trap
    r_wait = subprocess.run(
        ["bash", str(MAC_TOOLS / "cycle.sh"), "/nonexistent", "testrun", "notanumber"],
        capture_output=True, text=True, check=False,
    )
    assert r_wait.returncode == 2 and "non-negative integer" in r_wait.stderr, (r_wait.returncode, r_wait.stderr)
    cycle_src = (MAC_TOOLS / "cycle.sh").read_text(encoding="utf-8")
    assert "trap restore_usb_on_exit EXIT" in cycle_src
    assert 'REPO_ROOT/tools/zizhan/mac/decode-shots.sh' in cycle_src
    assert 'REPO_ROOT/tools/zizhan/mac/wait-android.py' in cycle_src


def test_klog_doctor_and_crash_triage() -> None:
    doc_mod = _load_mod("p67_klog_doctor", MAC_TOOLS / "zizhan-klog-doctor.py")
    # Empty CONSOLE zone inside XNULOG v1 must FAIL (not false-positive PASS)
    empty_console = (
        "XNULOG v1 (zizhan klog: reason 1, flush 1)\n"
        "===== CONSOLE @a7d00000 sig=43474244 start=0 size=0 =====\n"
        "===== DIAG @a7f00000 sig=43474244 start=0 size=a =====\n"
        "diag only\n"
    ).encode("utf-8")
    res = doc_mod.analyze_klog(empty_console, label="empty-console")
    assert res["overall_verdict"] == "FAIL", res
    assert res["error"] == "empty_console_zone", res

    tri_mod = _load_mod("p67_crash_triage", MAC_TOOLS / "zizhan-crash-triage.py")
    # Exception record followed immediately by `abort ns=` must NOT absorb abort's frames
    klog_two = (
        "Pong UI crash: AppA[101] exception=1 code=0x1/0x10 pc=0x100001000 lr=0x100001010 sp=0x16f000000 cache_slide=0x100000\n"
        "Pong UI crash: frame0 lr=0x100001020\n"
        "Pong UI crash: AppB[202] abort ns=2 code=0x3 reason=0x0\n"
        "Pong UI crash: frame0 lr=0x100002020\n"
    )
    recs = tri_mod.parse_log_crashes(klog_two, source_name="two")
    exc_recs = [r for r in recs if r["source_kind"] == "pong_ui_exception"]
    assert len(exc_recs) == 1
    addrs = [f["addr"] for f in exc_recs[0]["raw_frames"]]
    assert 0x100001020 in addrs and 0x100002020 not in addrs, addrs

    # DSC frame without local DSC must preserve `.ips` embedded `_frame_pre_symbol`
    sym = tri_mod.AdaptiveSymbolizer(dsc_dir=None, dsc_file=None)
    img = {"name": "CoreFoundation", "base": 0x190000000, "size": 0x100000, "source": "P", "_frame_pre_symbol": "CFRunLoopRunSpecific + 0x1c"}
    sf = sym.symbolize_frame(0x190001000, cache_slide=0, used_images=[img])
    assert sf["tier"] == "ips_embedded" and "CFRunLoopRunSpecific" in sf["symbol"], sf


def test_telemetry_snap_and_pre_attended_smoke() -> None:
    snap_mod = _load_mod("p67_snap", MAC_TOOLS / "zizhan-telemetry-snap.py")
    cli = snap_mod.DebugdHttpClient("127.0.0.1", 8089, "tok", 2.0)
    assert not any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in cli._opener.handlers)

    smoke_mod = _load_mod("p67_smoke", MAC_TOOLS / "zizhan-pre-attended-smoke.py")
    scli = smoke_mod.SmokeHttpClient("127.0.0.1", 8089, "tok", 2.0)
    assert not any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in scli._opener.handlers)

    # 1. Real kernel VRR / ZC format parsing
    real_vrr = (
        "PONG VRR: enabled (pong_vrr=1, idle=600ms, 120<->60Hz)\n"
        "PONG VRR: target=60 res=0 cur=60 to60=3 to120=3 skips=0 q=0\n"
        "PONG ZC disp0: frames 100 (timeouts 0, wait 1ms) latch (timeouts 0)\n"
    )
    vr_ok = smoke_mod.evaluate_vrr_klog(real_vrr)
    assert vr_ok["ok"] and vr_ok["enabled"] and vr_ok["switches"] == 6 and vr_ok["zc_timeouts"] == 0, vr_ok

    real_vrr_bad = (
        "PONG VRR: enabled (pong_vrr=1, idle=600ms)\n"
        "PONG VRR: target=60 res=1 cur=120 to60=0 to120=0 skips=2 q=0\n"
        "PONG ZC disp0: frames 100 (timeouts 1, wait 1ms) latch (timeouts 2)\n"
    )
    vr_bad = smoke_mod.evaluate_vrr_klog(real_vrr_bad)
    assert (not vr_bad["ok"]) and vr_bad["vrr_errors"] >= 3 and vr_bad["zc_timeouts"] == 3, vr_bad

    # 2. Corrupt PNG (>= 64 bytes, valid magic, broken IDAT) must fail validate_png_screenshot()
    corrupt_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128
    vp = smoke_mod.validate_png_screenshot(corrupt_png)
    assert vp["ok"] is False, vp

    # 3. _sanitize_label blocks path traversal
    assert "/" not in smoke_mod._sanitize_label("../../etc/passwd")
    assert ".." not in smoke_mod._sanitize_label("../../etc/passwd")

    # 4. _poll_until retries across http.client.RemoteDisconnected
    calls = {"n": 0}
    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise http.client.RemoteDisconnected("closed")
        return "ok"
    assert smoke_mod._poll_until(flaky, timeout_s=1.0, interval_s=0.01) == "ok" and calls["n"] == 2

    # 5. Multi-boot current-boot slicing & allow_jetsam_proc exemption in evaluate_klog_gate()
    prior_and_cur = (
        "Darwin Kernel Version 24.6.0: old boot\n"
        "Pong UI crash: OldApp[11] exception=1 code=0x1/0x0 pc=0x100001000 lr=0x100001010 sp=0x16f000000 cache_slide=0x0\n"
        "Darwin Kernel Version 24.6.0: new boot\n"
        "memorystatus: killing_highwater_process pid 99 [ExemptProc] (highwater 10)\n"
        "Pong UI18: SpringBoard ready\n"
    ).encode("utf-8")
    gate = smoke_mod.evaluate_klog_gate(prior_and_cur, label="multiboot", allow_jetsam_proc="ExemptProc")
    assert gate["triage"]["crash_count"] == 0, gate["triage"]

    # 6. resolve_app_smoke_targets rejects encrypted IPA using real zizhan-ipa-compat schema
    orig_pf = smoke_mod.IPA_COMPAT.preflight_ipa
    try:
        with tempfile.TemporaryDirectory(prefix="p67-ipa-") as td:
            (Path(td) / "enc.ipa").write_bytes(b"PK\x03\x04")
            smoke_mod.IPA_COMPAT.preflight_ipa = lambda p, dsc_dir=None: {
                "bundle_id": "com.example.enc",
                "executable": "EncApp",
                "cryptid": 1,
                "encrypted_binaries": ["EncApp"],
                "static_status": "REJECTED",
                "verdict_code": "REJECTED_FAIRPLAY_ENCRYPTED",
                "reject_reason": "cryptid=1",
            }
            targets, pf = smoke_mod.resolve_app_smoke_targets(preset="core", ipa_dir=Path(td))
            assert all(t["bundle_id"] != "com.example.enc" for t in targets), targets
            assert pf[0]["encrypted"] is True and pf[0]["verdict"] == "REJECTED_FAIRPLAY_ENCRYPTED", pf
    finally:
        smoke_mod.IPA_COMPAT.preflight_ipa = orig_pf

    # 7. silence_invariant failure MUST hard-block safari_video_soak & compat_audio_soak
    class FakeNonSilentClient:
        host = "127.0.0.1"
        port = 8089
        token = "t"
        def __init__(self):
            self.opened = []
            # Valid 4x4 non-black PNG
            rows = b"".join(b"\x00" + b"\x80\x40\x20" * 4 for _ in range(4))
            def chunk(tag, data):
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
            self.png = (
                b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows))
                + chunk(b"IEND", b"")
            )
        def get_status(self, timeout=None):
            return {"uptime_ms": 10000, "inner_display_pwr": 1, "zc_flipped_tag": 10, "hot_ui_sb_execs": 1, "user_present": 0}
        def sysctl_get(self, name):
            return {"value": "zizhan_audio_attended=1 zizhan_pulse_dry=0"}
        def keepalive(self, seconds=360): pass
        def send_input(self, **kw): return {"ok": True}
        def open_url(self, url):
            self.opened.append(url)
            return {"ok": True}
        def screenshot(self, panel="inner", scale=2):
            return {}, self.png
        def drain_klog(self, zone=0):
            return b"Darwin Kernel Version 24.6.0: test\n"

    fc = FakeNonSilentClient()
    rep = smoke_mod.run_live_smoke(
        fc, label="silence-block", sleep_cycles=0, cc_stress_cycles=0, settle_s=0.0,
        safari_video_soak_s=5.0, compat_audio_soak=True, allow_attended=False,
    )
    assert rep["verdict"] == "BLOCK", rep
    step_map = {s["step"]: s for s in rep["steps"]}
    assert step_map["silence_invariant"]["status"] == "FAIL", step_map
    assert "blocked by silence_invariant" in step_map["safari_video_soak"]["detail"], step_map
    assert "blocked by silence_invariant" in step_map["compat_audio_soak"]["detail"], step_map
    assert not any("zizhancompat://audio" in u for u in fc.opened), fc.opened


def test_userland_policy_and_build_scripts() -> None:
    upa = _load_mod("p67_upa", MAC_TOOLS / "userland-policy-audit.py")
    with tempfile.TemporaryDirectory(prefix="p67-upa-") as td:
        rep_path = Path(td) / "jobs-report.json"
        rep_path.write_text(json.dumps({
            "jobs": [
                {"label": "com.apple.dual", "action": "excluded", "path": "a.plist"},
                {"label": "com.apple.dual", "action": "excluded", "path": "b.plist"},
                {"label": "com.apple.mixed", "action": "boot", "path": "c.plist"},
                {"label": "com.apple.mixed", "action": "boot", "path": "d.plist"},
            ]
        }), encoding="utf-8")
        grouped = upa.load_job_report(rep_path)
        assert grouped["com.apple.dual"]["action"] == "excluded", grouped
        assert grouped["com.apple.mixed"]["action"] == "multiple-variants", grouped
        checks = upa.compare_policy({"com.apple.dual": "reason"}, {}, grouped, {}, [])
        assert checks[0]["result"] == "PASS", checks

        # Overlay with multi-variants must be flagged
        ov = {"com.apple.one": {"path": "/System/Library/LaunchDaemons/one.plist", "job": {"Label": "com.apple.one"}, "variants": [{}, {}]}}
        img = {"com.apple.one": {"path": "/System/Library/LaunchDaemons/one.plist", "job": {"Label": "com.apple.one"}}}
        checks2 = upa.compare_policy({}, img, {"com.apple.one": {"action": "boot"}}, ov, ["com.apple.one"])
        assert checks2[0]["result"] == "FAIL" and any("overlay" in i for i in checks2[0]["issues"]), checks2

    # Syntax & key fixes in build-ipados18.py and build-systemos18.py
    bip_src = (USERLAND / "build-ipados18.py").read_text(encoding="utf-8")
    compile(bip_src, str(USERLAND / "build-ipados18.py"), "exec")
    assert "if not path.is_symlink() and path.is_dir():" in bip_src
    assert "subprocess.run(['hdiutil', 'detach', whole], check=False)" in bip_src
    assert "for part in parts[:-1]:" in bip_src

    bsos_src = (USERLAND / "build-systemos18.py").read_text(encoding="utf-8")
    compile(bsos_src, str(USERLAND / "build-systemos18.py"), "exec")
    assert "mountpoint=a.mountpoint.resolve()" in bsos_src
    assert "for ext in ('.cdr','.dmg'):" in bsos_src
    assert "finally:run(['hdiutil','detach',whole])" in bsos_src


def main() -> None:
    test_cpp_drivers_asan()
    test_driver_source_invariants()
    test_shell_scripts_offline()
    test_klog_doctor_and_crash_triage()
    test_telemetry_snap_and_pre_attended_smoke()
    test_userland_policy_and_build_scripts()
    print("PASS phase67-audit (all C++17 ASan/UBSan + offline script/tool checks)")


if __name__ == "__main__":
    main()
