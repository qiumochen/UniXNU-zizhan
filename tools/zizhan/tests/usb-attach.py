#!/usr/bin/env python3
"""Exercise USB identity filtering and stable fastboot readiness."""
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools/zizhan/mac/usb-attach.py"


def run_case(product, fastboot_output, expected):
    with tempfile.TemporaryDirectory(prefix="zizhan-usb-attach-") as directory:
        root = Path(directory)
        ioreg = root / "ioreg"
        fastboot = root / "fastboot"
        ioreg.write_text('#!/bin/sh\ncat "$USB_PLIST"\n')
        fastboot.write_text("#!/bin/sh\nif [ \"$1\" = devices ]; then printf '%s\\n' \"$FASTBOOT_OUTPUT\"; else printf 'product: zizhan\\n'; fi\n")
        ioreg.chmod(0o700)
        fastboot.chmod(0o700)
        plist = root / "usb.plist"
        plist.write_bytes(plistlib.dumps([{"idVendor": 0x18d1, "idProduct": product,
                                          "IORegistryEntryID": 7}]))
        env = dict(os.environ, IOREG_BIN=str(ioreg), FASTBOOT_BIN=str(fastboot),
                   USB_PLIST=str(plist), FASTBOOT_OUTPUT=fastboot_output,
                   ZIZHAN_SRC=str(root))
        result = subprocess.run(["python3", str(SCRIPT), "--timeout", "10", "--settle", "1"],
                                env=env, capture_output=True, text=True, timeout=20)
        assert result.returncode == expected, result.stdout + result.stderr


def run_enter_second_kick():
    with tempfile.TemporaryDirectory(prefix="zizhan-usb-enter-2kick-") as directory:
        root = Path(directory)
        script_dir = root / "mac"
        script_dir.mkdir()
        local_script = script_dir / "usb-attach.py"
        local_script.write_text(SCRIPT.read_text())
        local_script.chmod(0o700)

        plist = root / "usb.plist"
        plist.write_bytes(plistlib.dumps([{"idVendor": 0x18d1, "idProduct": 0x4ee7,
                                           "IORegistryEntryID": 3}]))
        kicks_file = root / "kicks.txt"
        usbkick = script_dir / "usbkick.sh"
        usbkick.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = remember ]; then exit 0; fi\n"
            "n=$(cat \"$KICKS_FILE\" 2>/dev/null || echo 0)\n"
            "n=$((n + 1))\n"
            "printf '%s\\n' \"$n\" > \"$KICKS_FILE\"\n"
            "if [ \"$FAIL_FIRST_KICK\" = 1 ]; then exit 1; fi\n"
            "if [ \"$n\" -ge 2 ]; then cp \"$READY_PLIST\" \"$USB_PLIST\"; fi\n"
            "exit 0\n"
        )
        usbkick.chmod(0o700)

        ready_plist = root / "ready.plist"
        ready_plist.write_bytes(plistlib.dumps([{"idVendor": 0x18d1, "idProduct": 0xd00d,
                                                 "IORegistryEntryID": 9,
                                                 "USB Serial Number": "test-dev"}]))

        adb = root / "adb"
        adb.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = devices ]; then printf 'List of devices attached\\ntest-dev\\tdevice\\n'; exit 0; fi\n"
            "cp \"$EMPTY_PLIST\" \"$USB_PLIST\"\n"
            "exit 0\n"
        )
        adb.chmod(0o700)
        empty_plist = root / "empty.plist"
        empty_plist.write_bytes(plistlib.dumps([]))

        ioreg = root / "ioreg"
        ioreg.write_text('#!/bin/sh\ncat "$USB_PLIST"\n')
        ioreg.chmod(0o700)

        fastboot = root / "fastboot"
        fastboot.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = devices ]; then printf 'test-dev\\tfastboot\\n'; else printf 'product: zizhan\\n'; fi\n"
        )
        fastboot.chmod(0o700)

        env = dict(os.environ, IOREG_BIN=str(ioreg), FASTBOOT_BIN=str(fastboot),
                   ADB_BIN=str(adb), USB_PLIST=str(plist), READY_PLIST=str(ready_plist),
                   EMPTY_PLIST=str(empty_plist), KICKS_FILE=str(kicks_file),
                   ZIZHAN_SRC=str(root), ANDROID_SERIAL="test-dev")

        result = subprocess.run(
            ["python3", str(local_script), "--enter", "--initial-wait", "1",
             "--timeout", "15", "--settle", "1", "--max-kicks", "2", "--kick-interval", "1"],
            env=env, capture_output=True, text=True, timeout=25,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert int(kicks_file.read_text().strip()) == 2
        logs = list((root / "logs").glob("usb-attach-*.json"))
        assert len(logs) == 1
        import json
        evidence = json.loads(logs[0].read_text())
        assert evidence["status"] == "PASS" and evidence["reason"] == "READY"
        attempts = [e["attempt"] for e in evidence["events"] if e["phase"] == "recovery_begin"]
        assert attempts == [1, 2], attempts

        # Port recovery failure must fail closed immediately without a second kick.
        kicks_file.unlink()
        plist.write_bytes(plistlib.dumps([{"idVendor": 0x18d1, "idProduct": 0x4ee7,
                                           "IORegistryEntryID": 3}]))
        for old in (root / "logs").glob("usb-attach-*.json"):
            old.unlink()
        fail_res = subprocess.run(
            ["python3", str(local_script), "--enter", "--initial-wait", "1",
             "--timeout", "15", "--settle", "1", "--max-kicks", "2", "--kick-interval", "1"],
            env=dict(env, FAIL_FIRST_KICK="1"), capture_output=True, text=True, timeout=25,
        )
        assert fail_res.returncode == 2, fail_res.stdout + fail_res.stderr
        assert int(kicks_file.read_text().strip()) == 1
        fail_ev = json.loads(next((root / "logs").glob("usb-attach-*.json")).read_text())
        assert fail_ev["reason"] == "PORT_RECOVERY_FAILED"

        # DU-168: Exhausted kicks with 0 fastboot objects emits diagnostic_hint
        import importlib.util
        spec = importlib.util.spec_from_file_location("usb_attach_mod", SCRIPT)
        ua = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ua)
        hint = ua.classify_no_fastboot_hint(
            [{"phase": "recovery_begin", "attempt": 1}, {"phase": "usb", "fastboot_objects": 0}],
            "NO_FASTBOOT",
            True,
        )
        assert "0 fastboot USB objects" in hint and "replug" in hint, hint
        assert ua.classify_no_fastboot_hint([], "READY", True) == ""


def run_tiered_lan_recovery():
    """Verify tiered LAN recovery: missing USB ADB -> usb-reset -> LAN reboot-bootloader -> READY;
    and adb reboot failure -> LAN reboot-bootloader fallback -> READY."""
    import json
    with tempfile.TemporaryDirectory(prefix="zizhan-usb-lan-tier-") as directory:
        root = Path(directory)
        script_dir = root / "mac"
        script_dir.mkdir()
        local_script = script_dir / "usb-attach.py"
        local_script.write_text(SCRIPT.read_text())
        local_script.chmod(0o700)

        plist = root / "usb.plist"
        plist.write_bytes(plistlib.dumps([]))
        ready_plist = root / "ready.plist"
        ready_plist.write_bytes(plistlib.dumps([{"idVendor": 0x18d1, "idProduct": 0xd00d,
                                                 "IORegistryEntryID": 11,
                                                 "USB Serial Number": "test-dev"}]))
        usbkick = script_dir / "usbkick.sh"
        usbkick.write_text("#!/bin/sh\nexit 0\n")
        usbkick.chmod(0o700)

        adb = root / "adb"
        adb.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = devices ]; then\n"
            "  if [ \"$ADB_PRESENT\" = 1 ]; then printf 'List of devices attached\\ntest-dev\\tdevice\\n'; else printf 'List of devices attached\\n'; fi\n"
            "  exit 0\n"
            "fi\n"
            "exit 1\n"
        )
        adb.chmod(0o700)

        lan_log = root / "lan-actions.txt"
        lan_mock = root / "lan-rescue-mock"
        lan_mock.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$1\" >> \"$LAN_LOG\"\n"
            "if [ \"$1\" = reboot-bootloader ]; then cp \"$READY_PLIST\" \"$USB_PLIST\"; fi\n"
            "exit 0\n"
        )
        lan_mock.chmod(0o700)

        ioreg = root / "ioreg"
        ioreg.write_text('#!/bin/sh\ncat "$USB_PLIST"\n')
        ioreg.chmod(0o700)

        fastboot = root / "fastboot"
        fastboot.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = devices ]; then printf 'test-dev\\tfastboot\\n'; else printf 'product: zizhan\\n'; fi\n"
        )
        fastboot.chmod(0o700)

        base_env = dict(
            os.environ,
            IOREG_BIN=str(ioreg),
            FASTBOOT_BIN=str(fastboot),
            ADB_BIN=str(adb),
            LAN_RESCUE_BIN=str(lan_mock),
            LAN_LOG=str(lan_log),
            USB_PLIST=str(plist),
            READY_PLIST=str(ready_plist),
            ZIZHAN_SRC=str(root),
            ZIZHAN_LAN_USBRESET_WAIT_S="1",
            ANDROID_SERIAL="test-dev",
        )

        # Case 1: USB ADB absent -> status -> usb-reset -> reboot-bootloader -> READY
        res1 = subprocess.run(
            ["python3", str(local_script), "--enter", "--initial-wait", "2",
             "--timeout", "15", "--settle", "1", "--max-kicks", "1", "--kick-interval", "1"],
            env=dict(base_env, ADB_PRESENT="0"), capture_output=True, text=True, timeout=25,
        )
        assert res1.returncode == 0, res1.stdout + res1.stderr
        actions1 = [a for a in lan_log.read_text().splitlines() if a != "preflight-host"]
        assert actions1 == ["status", "usb-reset", "reboot-bootloader"], actions1

        # Case 2: USB ADB present but `adb reboot bootloader` fails -> LAN reboot-bootloader fallback -> READY
        lan_log.unlink()
        plist.write_bytes(plistlib.dumps([]))
        before_logs = set((root / "logs").glob("usb-attach-*.json"))
        res2 = subprocess.run(
            ["python3", str(local_script), "--enter", "--initial-wait", "2",
             "--timeout", "15", "--settle", "1", "--max-kicks", "1", "--kick-interval", "1"],
            env=dict(base_env, ADB_PRESENT="1"), capture_output=True, text=True, timeout=25,
        )
        assert res2.returncode == 0, res2.stdout + res2.stderr
        actions2 = [a for a in lan_log.read_text().splitlines() if a != "preflight-host"]
        assert actions2 == ["reboot-bootloader"], actions2
        new_logs = sorted(set((root / "logs").glob("usb-attach-*.json")) - before_logs)
        assert len(new_logs) == 1, new_logs
        ev = json.loads(new_logs[0].read_text())
        assert ev["reason"] == "READY"
        assert any(e.get("phase") == "lan_reboot_bootloader" and e.get("reason") == "adb_reboot_failed" for e in ev["events"])
        rs = ev.get("recovery_summary") or {}
        assert rs.get("needs_physical_replug") is False
        assert rs.get("recommended_cooldown_s") == 15
        assert "lan_reboot_bootloader" in (rs.get("lan_actions") or [])

        # DU-238: wedged NO_FASTBOOT summary recommends 18m ABL cooldown + physical replug
        import importlib.util
        spec = importlib.util.spec_from_file_location("usb_attach_mod", str(SCRIPT))
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        wedged = mod.build_recovery_summary(
            [{"phase": "recovery_begin"}, {"phase": "usb", "fastboot_objects": 0}, {"phase": "recovery_begin"}],
            "NO_FASTBOOT", True, False,
        )
        assert wedged["kicks"] == 2
        assert wedged["needs_physical_replug"] is True
        assert wedged["recommended_cooldown_s"] == 1080
        assert wedged["dt_to_fastboot_s"] is None

        # DU-252 / Phase 76: dt_to_fastboot_s, pre_reset_to_reboot_s, dt_post_last_kick_s calculation
        fast_ok = mod.build_recovery_summary(
            [
                {"seconds": 6.06, "phase": "lan_pre_reset_dwc3", "ok": True},
                {"seconds": 8.96, "phase": "lan_reboot_bootloader"},
                {"seconds": 8.96, "phase": "reboot_dispatched"},
                {"seconds": 61.10, "phase": "command", "tool": "bash", "arguments": ["usbkick.sh", "kick"]},
                {"seconds": 61.13, "phase": "usb", "fastboot_objects": 1},
            ],
            "READY", True, True,
        )
        assert fast_ok["dt_to_fastboot_s"] == 52.17, fast_ok
        assert fast_ok["pre_reset_to_reboot_s"] == 2.9, fast_ok
        assert fast_ok["dt_post_last_kick_s"] == 0.03, fast_ok

        lan_log.unlink()
        plist.write_bytes(plistlib.dumps([]))
        before_pre = set((root / "logs").glob("usb-attach-*.json"))
        res3 = subprocess.run(
            ["python3", str(local_script), "--enter", "--pre-reset-dwc3", "--initial-wait", "2",
             "--timeout", "15", "--settle", "1", "--max-kicks", "1", "--kick-interval", "1"],
            env=dict(base_env, ADB_PRESENT="1", ZIZHAN_PRE_RESET_SETTLE_S="0.2"),
            capture_output=True, text=True, timeout=25,
        )
        assert res3.returncode == 0, res3.stdout + res3.stderr
        actions3 = [a for a in lan_log.read_text().splitlines() if a != "preflight-host"]
        assert actions3 == ["usb-reset", "reboot-bootloader"], actions3
        ev3 = json.loads(sorted(set((root / "logs").glob("usb-attach-*.json")) - before_pre)[0].read_text())
        assert any(e.get("phase") == "lan_pre_reset_dwc3" and e.get("ok") is True for e in ev3["events"])
        assert any(e.get("phase") == "lan_reboot_bootloader" and e.get("reason") == "pre_reset_dwc3_direct" for e in ev3["events"])
        assert not any(
            e.get("phase") == "command" and e.get("tool") == "adb" and "reboot" in (e.get("arguments") or [])
            for e in ev3["events"]
        ), "pre-reset-dwc3 must dispatch reboot-bootloader over LAN directly without calling adb reboot"

        # Case 4: --zero-fb-max-kicks 0 strictly executes 0 kicks when 0 fastboot objects appear (is not None fix)
        lan_log.unlink()
        plist.write_bytes(plistlib.dumps([]))
        before_z0 = set((root / "logs").glob("usb-attach-*.json"))
        # Disable LAN reboot-bootloader fake plist injection so 0 fastboot objects stay 0
        lan_mock.write_text("#!/bin/sh\nprintf '%s\\n' \"$1\" >> \"$LAN_LOG\"\nexit 0\n")
        res4 = subprocess.run(
            ["python3", str(local_script), "--enter", "--initial-wait", "1",
             "--timeout", "10", "--settle", "1", "--max-kicks", "2",
             "--zero-fb-max-kicks", "0", "--kick-interval", "1"],
            env=dict(base_env, ADB_PRESENT="1"),
            capture_output=True, text=True, timeout=25,
        )
        assert res4.returncode == 2, res4.stdout + res4.stderr
        ev4 = json.loads(sorted(set((root / "logs").glob("usb-attach-*.json")) - before_z0)[0].read_text())
        assert ev4["reason"] == "NO_FASTBOOT"
        assert (ev4.get("recovery_summary") or {}).get("kicks") == 0, ev4.get("recovery_summary")

        # DU-505: cooldown_advisory snapshot recorded from lan-rescue preflight-host without blocking
        lan_mock.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == 'preflight-host':\n"
            "    print(json.dumps({'usb_cooldown': {'safe_for_fastboot_without_replug': True, 'reason': 'clean_post_reboot_cooldown'}}))\n"
            "    sys.exit(0)\n"
            "sys.exit(0)\n"
        )
        lan_mock.chmod(0o755)
        before_cd = set((root / "logs").glob("usb-attach-*.json"))
        plist.write_bytes(ready_plist.read_bytes())
        res5 = subprocess.run(
            ["python3", str(local_script), "--timeout", "10", "--settle", "1"],
            env=base_env,
            capture_output=True, text=True, timeout=15,
        )
        assert res5.returncode == 0, res5.stdout + res5.stderr
        ev5 = json.loads(sorted(set((root / "logs").glob("usb-attach-*.json")) - before_cd)[0].read_text())
        assert (ev5.get("cooldown_advisory") or {}).get("reason") == "clean_post_reboot_cooldown", ev5

        # Phase 76: collect_cooldown_advisory forwards --auto-uptime to .py lan-rescue and attaches uptime + IOAccessory summary
        lan_py_mock = root / "lan-rescue.py"
        lan_py_mock.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "assert '--auto-uptime' in sys.argv and 'preflight-host' in sys.argv, sys.argv\n"
            "print(json.dumps({\n"
            "  'usb_cooldown': {'safe_for_fastboot_without_replug': True, 'recommended_action': 'ready'},\n"
            "  'auto_uptime': {'requested': True, 'resolved': True, 'uptime_s': 3138.0},\n"
            "  'ioaccessory_usbc': {'available': True, 'front_usbc_connected': True, 'front_usbc_active_ports': ['Port-USB-C@6'], 'front_usbc_ports': [{'port': 'Port-USB-C@6', 'connection_count': 1167}]},\n"
            "}))\n"
        )
        lan_py_mock.chmod(0o755)
        old_override = os.environ.get("LAN_RESCUE_BIN")
        try:
            os.environ["LAN_RESCUE_BIN"] = str(lan_py_mock)
            adv = mod.collect_cooldown_advisory(root)
        finally:
            if old_override is None:
                os.environ.pop("LAN_RESCUE_BIN", None)
            else:
                os.environ["LAN_RESCUE_BIN"] = old_override
        assert adv is not None, adv
        assert adv.get("android_uptime_s") == 3138.0, adv
        assert adv.get("front_usbc_connected") is True, adv
        assert adv.get("front_usbc_active_ports") == ["Port-USB-C@6"], adv
        assert adv.get("front_usbc_connection_counts") == {"Port-USB-C@6": 1167}, adv

        # DU-536: --require-usb-adb refuses blind LAN reboot-bootloader if wired USB ADB stays absent after usb-reset
        lan_log.unlink(missing_ok=True)
        lan_mock.write_text("#!/bin/sh\nprintf '%s\\n' \"$1\" >> \"$LAN_LOG\"\nexit 0\n")
        lan_mock.chmod(0o755)
        plist.write_bytes(plistlib.dumps([]))
        before_req = set((root / "logs").glob("usb-attach-*.json"))
        res6 = subprocess.run(
            ["python3", str(local_script), "--enter", "--require-usb-adb",
             "--initial-wait", "1", "--timeout", "10", "--settle", "1", "--max-kicks", "1"],
            env=dict(base_env, ADB_PRESENT="0", ZIZHAN_LAN_USBRESET_WAIT_S="0.5"),
            capture_output=True, text=True, timeout=20,
        )
        assert res6.returncode == 2, res6.stdout + res6.stderr
        ev6 = json.loads(sorted(set((root / "logs").glob("usb-attach-*.json")) - before_req)[0].read_text())
        assert ev6["reason"] == "USB_HOST_LINK_DOWN", ev6["reason"]
        acts6 = [a for a in lan_log.read_text().splitlines() if a != "preflight-host"]
        assert "reboot-bootloader" not in acts6, acts6

    # DU-383: boot.sh soft cooldown advisory prints warning on stderr without blocking when preflight-host flags cooldown
    boot_sh = SCRIPT.with_name("boot.sh")
    with tempfile.TemporaryDirectory(prefix="zizhan-boot-cd-") as btd:
        broot = Path(btd)
        bdir = broot / "tools"
        bdir.mkdir()
        (bdir / "boot.sh").write_text(boot_sh.read_text())
        (bdir / "boot.sh").chmod(0o755)
        (bdir / "lan-rescue.py").write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == 'preflight-host':\n"
            "    print(json.dumps({'usb_cooldown': {'safe_for_fastboot_without_replug': False, 'reason': 'recent_heavy_adb', 'recommended_wait_s': 1800, 'last_heavy_adb_age_s': 60, 'last_usb_attach_status': 'NO_FASTBOOT'}}))\n"
            "    sys.exit(0)\n"
            "sys.exit(1)\n"
        )
        (bdir / "usb-attach.py").write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")
        (broot / "fastboot-boot.sh").write_text("#!/bin/sh\nexit 0\n")
        (broot / "fastboot-boot.sh").chmod(0o755)
        img = broot / "test.img"
        img.write_bytes(b"img")
        res_b = subprocess.run(
            ["bash", str(bdir / "boot.sh"), str(img)],
            env=dict(os.environ, ZIZHAN_SRC=str(broot)),
            capture_output=True, text=True, timeout=15,
        )
        assert res_b.returncode == 0, res_b.stdout + res_b.stderr
        assert "USB cooldown warning: recent_heavy_adb" in res_b.stderr, res_b.stderr

        # DU-537: ZIZHAN_REQUIRE_USB_ADB=1 forwards --require-usb-adb & ZIZHAN_BOOT_NO_RETRY=1 skips LAN reboot retry
        attach_args_log = broot / "attach-args.txt"
        (bdir / "usb-attach.py").write_text(
            f"#!/usr/bin/env python3\nimport sys\nopen({str(attach_args_log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\nsys.exit(2)\n"
        )
        res_nr = subprocess.run(
            ["bash", str(bdir / "boot.sh"), str(img)],
            env=dict(os.environ, ZIZHAN_SRC=str(broot), ZIZHAN_REQUIRE_USB_ADB="1", ZIZHAN_BOOT_NO_RETRY="1"),
            capture_output=True, text=True, timeout=15,
        )
        assert res_nr.returncode == 2, res_nr.stdout + res_nr.stderr
        assert "ZIZHAN_BOOT_NO_RETRY=1" in res_nr.stdout, res_nr.stdout
        recorded_args = attach_args_log.read_text().splitlines()
        assert len(recorded_args) == 1 and "--require-usb-adb" in recorded_args[0], recorded_args

        # DU-537: When retry IS enabled, boot.sh calls wait-android.py --timeout 90 --max-uptime 60 instead of blind sleep
        wait_log = broot / "wait-args.txt"
        (bdir / "lan-rescue.py").write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n")
        (bdir / "wait-android.py").write_text(
            f"#!/usr/bin/env python3\nimport sys\nopen({str(wait_log)!r}, 'w').write(' '.join(sys.argv[1:]))\nsys.exit(0)\n"
        )
        res_r = subprocess.run(
            ["bash", str(bdir / "boot.sh"), str(img)],
            env=dict(os.environ, ZIZHAN_SRC=str(broot), ZIZHAN_SKIP_COOLDOWN_HINT="1"),
            capture_output=True, text=True, timeout=15,
        )
        assert res_r.returncode == 2, res_r.stdout + res_r.stderr
        assert wait_log.read_text() == "--timeout 90 --max-uptime 60", wait_log.read_text()

        # Phase 84: boot.sh prints `reasons` list (not None) & skips LAN reboot retry on non-retryable errors
        (bdir / "lan-rescue.py").write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "if len(sys.argv) > 1 and sys.argv[1] == 'preflight-host':\n"
            "    print(json.dumps({'usb_cooldown': {'safe_for_fastboot_without_replug': False, 'recommended_action': 'physical_replug_required', 'reasons': ['consecutive_no_fastboot_needs_physical_replug(count=2)'], 'recommended_wait_s': 0.0, 'last_usb_attach_status': 'FAIL'}}))\n"
            "    sys.exit(0)\n"
            "sys.exit(0)\n"
        )
        lan_reboot_flag = broot / "lan-rebooted.txt"
        (bdir / "usb-attach.py").write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "print('USB attach WRONG_PRODUCT; evidence=/tmp/x.json')\n"
            "sys.exit(2)\n"
        )
        wait_log.unlink(missing_ok=True)
        res_wp = subprocess.run(
            ["bash", str(bdir / "boot.sh"), str(img)],
            env=dict(os.environ, ZIZHAN_SRC=str(broot)),
            capture_output=True, text=True, timeout=15,
        )
        assert res_wp.returncode == 2, res_wp.stdout + res_wp.stderr
        assert "consecutive_no_fastboot_needs_physical_replug" in res_wp.stderr, res_wp.stderr
        assert "USB cooldown warning: None" not in res_wp.stderr, res_wp.stderr
        assert "non-retryable attach error" in res_wp.stdout, res_wp.stdout
        assert not wait_log.exists(), "must not retry LAN reboot on WRONG_PRODUCT"

    # Phase 84: usb-attach.py records post_front_usbc_* snapshot, rejects non-finite _env_float,
    # respects ZIZHAN_DISABLE_LAN_RESCUE=1 in collect_cooldown_advisory, and cycle.sh rejects bad ZIZHAN_USB_OFF_AT
    import importlib.util
    import json
    spec = importlib.util.spec_from_file_location("usb_attach_p84", str(SCRIPT))
    ua_mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(ua_mod)
    old_inf = os.environ.get("ZIZHAN_TEST_FLOAT_P84")
    try:
        os.environ["ZIZHAN_TEST_FLOAT_P84"] = "inf"
        assert ua_mod._env_float("ZIZHAN_TEST_FLOAT_P84", 2.0) == 2.0
        os.environ["ZIZHAN_TEST_FLOAT_P84"] = "nan"
        assert ua_mod._env_float("ZIZHAN_TEST_FLOAT_P84", 2.0) == 2.0
    finally:
        if old_inf is None:
            os.environ.pop("ZIZHAN_TEST_FLOAT_P84", None)
        else:
            os.environ["ZIZHAN_TEST_FLOAT_P84"] = old_inf

    with tempfile.TemporaryDirectory(prefix="zizhan-usb-p84-") as p84d:
        p84 = Path(p84d)
        ioport_plist = p84 / "ioport.plist"
        ioport_plist.write_bytes(
            plistlib.dumps(
                [
                    {"PortDescription": "Port-USB-C@5", "ConnectionActive": False, "ConnectionCount": 346},
                    {"PortDescription": "Port-USB-C@6", "ConnectionActive": False, "ConnectionCount": 1210},
                ]
            )
        )
        ioport_mock = p84 / "ioreg-ioport"
        ioport_mock.write_text('#!/bin/sh\ncat "$IOPORT_PLIST"\n')
        ioport_mock.chmod(0o700)
        usb_plist = p84 / "usb.plist"
        usb_plist.write_bytes(plistlib.dumps([{"idVendor": 0x18d1, "idProduct": 0xd00d, "IORegistryEntryID": 9}]))
        ioreg_usb = p84 / "ioreg-usb"
        ioreg_usb.write_text('#!/bin/sh\ncat "$USB_PLIST"\n')
        ioreg_usb.chmod(0o700)
        fb_mock = p84 / "fastboot"
        fb_mock.write_text("#!/bin/sh\nif [ \"$1\" = devices ]; then printf 'dev1\\tfastboot\\n'; else printf 'product: zizhan\\n'; fi\n")
        fb_mock.chmod(0o700)
        r_p84 = subprocess.run(
            ["python3", str(SCRIPT), "--timeout", "10", "--settle", "1"],
            env=dict(
                os.environ,
                IOREG_BIN=str(ioreg_usb),
                IOPORT_IOREG_BIN=str(ioport_mock),
                IOPORT_PLIST=str(ioport_plist),
                USB_PLIST=str(usb_plist),
                FASTBOOT_BIN=str(fb_mock),
                ZIZHAN_DISABLE_LAN_RESCUE="1",
                ZIZHAN_SRC=str(p84),
            ),
            capture_output=True, text=True, timeout=20,
        )
        assert r_p84.returncode == 0, r_p84.stdout + r_p84.stderr
        ev_p84 = json.loads(next((p84 / "logs").glob("usb-attach-*.json")).read_text())
        assert ev_p84.get("post_front_usbc_connected") is False, ev_p84
        assert ev_p84.get("post_front_usbc_active_ports") == [], ev_p84
        assert ev_p84.get("post_front_usbc_connection_counts") == {"Port-USB-C@5": 346, "Port-USB-C@6": 1210}, ev_p84
        assert "cooldown_advisory" not in ev_p84, "ZIZHAN_DISABLE_LAN_RESCUE=1 must skip LAN cooldown_advisory"

        # cycle.sh rejects non-numeric ZIZHAN_USB_OFF_AT before touching any device
        cycle_sh = SCRIPT.with_name("cycle.sh")
        r_cyc = subprocess.run(
            ["bash", str(cycle_sh), str(usb_plist), "test_run", "30"],
            env=dict(os.environ, ZIZHAN_SRC=str(p84), ZIZHAN_USB_OFF_AT="abc"),
            capture_output=True, text=True, timeout=15,
        )
        assert r_cyc.returncode == 2 and "ZIZHAN_USB_OFF_AT" in r_cyc.stderr, r_cyc.stdout + r_cyc.stderr


def main():
    run_case(0x4ee7, "phone\tdevice", 2)
    run_case(0xd00d, "zizhan\tfastboot", 0)
    run_case(0xd00d, "first\tfastboot\nsecond\tfastboot", 2)
    run_enter_second_kick()
    run_tiered_lan_recovery()
    print("PASS: USB attach requires one stable bootloader object and recovers on second bounded kick + tiered LAN fallback")


if __name__ == "__main__":
    main()
