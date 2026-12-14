#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 66 pure-host ASan/UBSan & Python regressions (bus/display/audio drivers + 8 packaging scripts + wave runners)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
DRIVERS = ROOT / "drivers/PongPower"
MAC_TOOLS = ROOT / "tools/zizhan/mac"
CPP_SRC = Path(__file__).resolve().with_suffix(".cpp")


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"failed to load {path}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cpp_drivers_asan() -> None:
    with tempfile.TemporaryDirectory(prefix="phase66-cpp-") as td:
        tdp = Path(td)
        common = [
            "-O2", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
            "-I", str(DRIVERS),
        ]
        objs = []
        for cname in ("GeniI2c.c", "QcomQmp.c", "ShengGpr.c", "ShengAudioReach.c", "ZizhanCs35l41.c"):
            obj = tdp / (cname + ".o")
            subprocess.run(
                [os.environ.get("CC", "cc"), "-std=c11", *common, "-c", str(DRIVERS / cname), "-o", str(obj)],
                check=True, timeout=60,
            )
            objs.append(str(obj))
        exe = tdp / "phase66-audit"
        subprocess.run(
            [os.environ.get("CXX", "c++"), "-std=c++17", *common, str(CPP_SRC), *objs, "-o", str(exe)],
            check=True, timeout=60,
        )
        out = subprocess.check_output([str(exe)], text=True, timeout=30)
        assert "PASS phase66-audit C++17 ASan/UBSan" in out, out
        print(out.strip())


def test_source_invariants() -> None:
    # PongBacklight cover_muted/powerOffPending + atomic publish ordering + busDeadline reset
    bl = (DRIVERS / "PongBacklight.cpp").read_text(encoding="utf-8")
    assert "pong_backlight_set_muted" in bl
    assert "gBacklightCoverMuted" in bl
    assert "powerOffPending" in bl
    assert "isPowerTargetSettled" in bl
    idx_pub = bl.index("__atomic_store_n(&published, true, __ATOMIC_RELEASE)")
    idx_glob = bl.index("__atomic_store_n(&gPublishedBacklight, this, __ATOMIC_RELEASE)")
    assert idx_pub < idx_glob, "published must be released BEFORE gPublishedBacklight"
    # ZizhanDisplayPowerService wires pong_backlight_set_muted
    dps = (ROOT / "drivers/ArmDTPlatform/ZizhanDisplayPowerService.h").read_text(encoding="utf-8")
    assert "pong_backlight_set_muted(1)" in dps and "pong_backlight_set_muted(0)" in dps
    # ZizhanMicCodec voteRails skips bobc1 when smpb10 fails
    mc = (DRIVERS / "ZizhanMicCodec.cpp").read_text(encoding="utf-8")
    assert "if (!s10_ok)" in mc and "gMic.bobc1_voted = false;" in mc
    # ZizhanIpcc does not poison owner_state=3 on conflict/full during NotReady retry window
    ipcc = (DRIVERS / "ZizhanIpcc.cpp").read_text(encoding="utf-8")
    assert "__atomic_store_n(&owner_state, 0u, __ATOMIC_RELEASE);" in ipcc
    assert "kIOReturnNoResources" in ipcc
    # ZizhanCs35l41 dry-mode defense-in-depth in pulse_write
    cs = (DRIVERS / "ZizhanCs35l41.c").read_text(encoding="utf-8")
    assert "!dry&&reg==0x2018" in cs and "!dry&&reg==0x6000" in cs


def test_adt_and_contract() -> None:
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    adt_mod = _load_mod("p66_make_adt", SCRIPTS / "make-pong-adt-ipados18.py")
    contract = _load_mod("p66_adt_contract", SCRIPTS / "pong_adt_contract.py")

    # CPU_CLUSTER_TYPES initialized at module top-level (no NameError when PONG_ADT_CLUSTERS=1 without DTB)
    assert isinstance(adt_mod.CPU_CLUSTER_TYPES, dict)

    # node() rejects 32-byte key, NUL key, duplicate key
    for bad_props in (
        [("a" * 32, b"\x00\x00\x00\x00")],
        [("ab\x00c", b"\x00\x00\x00\x00")],
        [("dup", b"1"), ("dup", b"2")],
    ):
        try:
            adt_mod.node("test", bad_props)
            raise AssertionError(f"expected ValueError for {bad_props}")
        except ValueError:
            pass

    # CLI rejects multicast MAC & empty zizhan-bt- suffix & PONG_ADT_CLUSTERS=1 without DTB succeeds
    with tempfile.TemporaryDirectory(prefix="p66-adt-") as td:
        out_adt = Path(td) / "out.adt"
        env = dict(os.environ, PONG_ADT_CLUSTERS="1")
        env.pop("PONG_HARDWARE_DTB", None)
        p_ok = subprocess.run(
            [sys.executable, str(SCRIPTS / "make-pong-adt-ipados18.py"),
             "--dram-size", "0x300000000", "--output", str(out_adt)],
            env=env, capture_output=True, text=True, check=False,
        )
        assert p_ok.returncode == 0, p_ok.stderr

        p_mc = subprocess.run(
            [sys.executable, str(SCRIPTS / "make-pong-adt-ipados18.py"),
             "--dram-size", "0x300000000", "--bt-node", "03:5a:69:7a:68:01",
             "--output", str(Path(td) / "mc.adt")],
            capture_output=True, text=True, check=False,
        )
        assert p_mc.returncode == 2, p_mc.stderr

        blob = Path(td) / "b.bin"
        blob.write_bytes(b"abc")
        p_bt = subprocess.run(
            [sys.executable, str(SCRIPTS / "make-pong-adt-ipados18.py"),
             "--dram-size", "0x300000000", "--chosen-blob", f"zizhan-bt-={blob}",
             "--output", str(Path(td) / "bt.adt")],
            capture_output=True, text=True, check=False,
        )
        assert p_bt.returncode == 2, p_bt.stderr

        # parse_adt rejects unterminated 32-byte key & embedded NUL key & missing 4B padding & empty node name
        raw_unterm = struct.pack("<II", 2, 0) + struct.pack("<32sI", b"name", 5) + b"root\x00\x00\x00\x00" + struct.pack("<32sI", b"k" * 32, 4) + b"\x00" * 4
        raw_embnul = struct.pack("<II", 2, 0) + struct.pack("<32sI", b"name", 5) + b"root\x00\x00\x00\x00" + struct.pack("<32sI", b"a\x00b" + b"\x00" * 29, 4) + b"\x00" * 4
        raw_shortpad = struct.pack("<II", 1, 0) + struct.pack("<32sI", b"name", 5) + b"root\x00"  # missing 3B pad
        for bad in (raw_unterm, raw_embnul, raw_shortpad):
            try:
                contract.parse_adt(bad)
                raise AssertionError("parse_adt should reject malformed ADT")
            except ValueError:
                pass

        # audit_adt rejects cs_enforcement_disable=1 in /chosen/zizhan-boot-args when debug-enabled=0
        zba = Path(td) / "zba.txt"
        zba.write_bytes(b"cs_enforcement_disable=1\x00")
        p_zba = subprocess.run(
            [sys.executable, str(SCRIPTS / "make-pong-adt-ipados18.py"),
             "--dram-size", "0x300000000", "--chosen-blob", f"zizhan-boot-args={zba}",
             "--output", str(Path(td) / "zba.adt")],
            capture_output=True, text=True, check=False,
        )
        assert p_zba.returncode != 0, "debug-enabled=0 with cs_enforcement_disable=1 in zizhan-boot-args must fail"


def test_prelinked_boot_unattended_chosen_blob_guard() -> None:
    with tempfile.TemporaryDirectory(prefix="p66-prelink-") as td:
        tdp = Path(td)
        art = tdp / "art"
        art.mkdir()
        fake_kern = b"\xcf\xfa\xed\xfe" + b"\x00" * 64
        (art / "mach.development.pong").write_bytes(fake_kern)
        (art / "PONG_BUILD_RESULT.json").write_text(json.dumps({
            "build_complete": True,
            "profile": "Pong-iPadOS18-22H374-Darwin24",
            "settings": {"XNU_PONG_ADRENO_PLATFORM": "1", "XNU_PONG_WIFI": "1", "XNU_PONG_BACKLIGHT": "1"},
            "kernel": {"bytes": len(fake_kern), "sha256": hashlib.sha256(fake_kern).hexdigest()},
        }))
        zba = tdp / "zba.txt"
        zba.write_bytes(b"zizhan_audio_attended=1\x00")
        out_dir = tdp / "out"
        env = dict(os.environ, ZIZHAN_REQUIRE_AUTORESET="1")
        env.pop("ZIZHAN_USER_PRESENT", None)
        env.pop("ATTENDED", None)
        p = subprocess.run(
            [sys.executable, str(SCRIPTS / "build-ipados18-prelinked-boot.py"),
             "--artifact-dir", str(art), "--output-dir", str(out_dir),
             "--kernel-arg", "pong_autoreset=300",
             "--chosen-blob", f"zizhan-boot-args={zba}"],
            env=env, capture_output=True, text=True, check=False,
        )
        assert p.returncode != 0, "unattended guard must catch zizhan_audio_attended=1 inside zizhan-boot-args"
        assert not (out_dir / "pong-xnu-initial.img").exists()


def test_os_delta_and_systemos_validators() -> None:
    # 1. prepare-ipados18-os-delta.py finish rejects missing os-storage.json
    with tempfile.TemporaryDirectory(prefix="p66-delta-") as td:
        tdp = Path(td)
        prep = tdp / "prep"
        out = tdp / "out"
        prep.mkdir()
        out.mkdir()
        (out / "before.json").write_text(json.dumps({"image": "/nope", "band_bytes": 1 << 20, "logical_bytes": 4096}))
        p = subprocess.run(
            [sys.executable, str(SCRIPTS / "prepare-ipados18-os-delta.py"), "finish",
             "--prepared", str(prep), "--out", str(out)],
            capture_output=True, text=True, check=False,
        )
        assert p.returncode != 0 and "missing os-storage.json" in p.stderr, p.stderr

    # 2. replace-ipados18-systemos.py pure validators (zero ADB contact)
    rep = _load_mod("p66_replace_sysos", SCRIPTS / "replace-ipados18-systemos.py")
    mib = 1 << 20

    def mk_hdr(entries):
        buf = bytearray(4096)
        buf[:8] = b"SHNGROOT"
        struct.pack_into("<I", buf, 12, len(entries))
        for i, (nm, off, sz) in enumerate(entries):
            struct.pack_into("<32sQQ", buf, 24 + i * 128, nm.encode("ascii"), off, sz)
        return bytes(buf)

    old = {
        "build": "22H374",
        "partition_first_4k": 0,
        "partition_last_4k": 512 * 256 - 1,  # 512 MiB
        "windows": [
            {"name": "OS", "offset": 1 * mib, "size": 64 * mib, "volume_uuid": "u-os", "image": "/a"},
            {"name": "SystemOS", "offset": 65 * mib, "size": 64 * mib, "volume_uuid": "u-sys1", "image": "/b"},
            {"name": "Data", "offset": 129 * mib, "size": 64 * mib, "volume_uuid": "u-data", "image": "/c"},
        ],
    }
    good_new = {
        "build": "22H374",
        "partition_first_4k": 0,
        "partition_last_4k": 512 * 256 - 1,
        "windows": [
            {"name": "OS", "offset": 1 * mib, "size": 64 * mib, "volume_uuid": "u-os", "image": "/a"},
            {"name": "SystemOS", "offset": 65 * mib, "size": 128 * mib, "volume_uuid": "u-sys2", "image": "/b2"},
            {"name": "Data", "offset": 193 * mib, "size": 64 * mib, "volume_uuid": "u-data", "image": "/c"},
        ],
    }
    good_hdr = mk_hdr([("OS", 1 * mib, 64 * mib), ("SystemOS", 65 * mib, 128 * mib), ("Data", 193 * mib, 64 * mib)])
    rep.validate_replacement_layouts(old, good_new, good_hdr)

    # Overlapping SystemOS into OS must fail
    bad_overlap = json.loads(json.dumps(good_new))
    bad_overlap["windows"][1]["offset"] = 32 * mib
    try:
        rep.validate_replacement_layouts(old, bad_overlap)
        raise AssertionError("expected overlap failure")
    except ValueError:
        pass

    # Non-MiB Data size must fail
    bad_align = json.loads(json.dumps(old))
    bad_align["windows"][2]["size"] = 64 * mib + 4096
    bad_align_new = json.loads(json.dumps(good_new))
    bad_align_new["windows"][2]["size"] = 64 * mib + 4096
    try:
        rep.validate_replacement_layouts(bad_align, bad_align_new)
        raise AssertionError("expected non-MiB alignment failure")
    except ValueError:
        pass

    # Mismatched SHNGROOT header & corrupt count=100 must fail
    bad_hdr = mk_hdr([("OS", 1 * mib, 64 * mib)])
    try:
        rep.validate_replacement_layouts(old, good_new, bad_hdr)
        raise AssertionError("expected SHNGROOT mismatch failure")
    except ValueError:
        pass
    corrupt_hdr = bytearray(4096)
    corrupt_hdr[:8] = b"SHNGROOT"
    struct.pack_into("<I", corrupt_hdr, 12, 100)
    try:
        rep.parse_shngroot(bytes(corrupt_hdr))
        raise AssertionError("expected count>31 failure")
    except ValueError:
        pass


def test_pack_and_verify_firmware() -> None:
    # 1. pack-pong-firmware.py: symlink, duplicate, hidden file exclusion, atomic write + sha256 manifest
    with tempfile.TemporaryDirectory(prefix="p66-fwpack-") as td:
        tdp = Path(td)
        wifi, audio, adreno, adsp = tdp / "wifi", tdp / "audio", tdp / "adreno", tdp / "adsp"
        for d in (wifi, audio, adreno, adsp):
            d.mkdir()
        for f in ("amss.bin", "amss20.bin", "m3.bin", "regdb.bin", "bdwlan.elf"):
            (wifi / f).write_bytes(b"WIFI:" + f.encode())
        (wifi / ".env").write_bytes(b"SECRET=1")
        (audio / "tfa98xx.cnt").write_bytes(b"AUDIO")
        for f in ("gmu_gen70000.bin", "a730_sqe.fw", "a730_zap.mdt", "a730_zap.b01", "a730_zap.b02"):
            (adreno / f).write_bytes(b"GPU:" + f.encode())
        (adsp / "adsp.mbn").write_bytes(b"ADSP")
        out_zip = tdp / "out.zip"
        p = subprocess.run(
            [sys.executable, str(SCRIPTS / "pack-pong-firmware.py"),
             "--wifi", str(wifi), "--audio", str(audio),
             "--adreno730", str(adreno), "--adsp", str(adsp), "--output", str(out_zip)],
            capture_output=True, text=True, check=False,
        )
        assert p.returncode == 0, p.stderr
        with zipfile.ZipFile(out_zip) as zf:
            names = set(zf.namelist())
            assert "wifi/.env" not in names
            manifest = json.loads(zf.read("manifest.json"))
            assert all("sha256" in entry and len(entry["sha256"]) == 64 for entry in manifest["files"])

        # Duplicate in subdir must be refused
        (adsp / "old").mkdir()
        (adsp / "old/adsp.mbn").write_bytes(b"OLD")
        p_dup = subprocess.run(
            [sys.executable, str(SCRIPTS / "pack-pong-firmware.py"),
             "--wifi", str(wifi), "--audio", str(audio),
             "--adreno730", str(adreno), "--adsp", str(adsp), "--output", str(out_zip)],
            capture_output=True, text=True, check=False,
        )
        assert p_dup.returncode != 0, "duplicate archive entry must be refused"

        # Symlink must be refused
        (adsp / "old/adsp.mbn").unlink()
        secret = tdp / "secret.txt"
        secret.write_bytes(b"PRIVATE")
        (wifi / "bdwlan.link").symlink_to(secret)
        p_sym = subprocess.run(
            [sys.executable, str(SCRIPTS / "pack-pong-firmware.py"),
             "--wifi", str(wifi), "--audio", str(audio),
             "--adreno730", str(adreno), "--adsp", str(adsp), "--output", str(out_zip)],
            capture_output=True, text=True, check=False,
        )
        assert p_sym.returncode != 0, "symlink must be refused"

    # 2. verify-firmware.py under python3 -O rejects HeaderLength=0 and size=0 FFS without hanging
    with tempfile.TemporaryDirectory(prefix="p66-fv-") as td:
        tdp = Path(td)
        (tdp / "FV").mkdir()
        (tdp / "AARCH64").mkdir()
        bad_fv = bytearray(128)
        bad_fv[40:44] = b"_FVH"
        struct.pack_into("<Q", bad_fv, 32, 128)
        struct.pack_into("<H", bad_fv, 48, 0)  # HeaderLength = 0 bypass attempt!
        (tdp / "FV/FVMAIN.Fv").write_bytes(bytes(bad_fv))
        p_opt = subprocess.run(
            [sys.executable, "-O", str(SCRIPTS / "verify-firmware.py"),
             "--build-root", str(tdp), "--output-dir", str(tdp / "nested/out")],
            capture_output=True, text=True, timeout=15, check=False,
        )
        assert p_opt.returncode != 0, "verify-firmware.py under -O must reject HeaderLength=0"


def test_runners_and_orchestrator_offline() -> None:
    # 1. zctl.py key --repeat-after-ms parser validation
    zctl_mod = _load_mod("p66_zctl", MAC_TOOLS / "zctl.py")
    parser = zctl_mod.build_parser()
    ns = parser.parse_args(["key", "power", "--repeat-after-ms", "10000"])
    assert ns.repeat_after_ms == 10000

    # 2. daily-use-regression.py --mode daily --require-silent-bootargs
    with tempfile.TemporaryDirectory(prefix="p66-daily-") as td:
        tdp = Path(td)
        img_dir = tdp / "trial-silent"
        img_dir.mkdir()
        img = img_dir / "pong-xnu-initial.img"
        img.write_bytes(b"ANDROID!" + b"\x00" * 64)
        # Missing metadata must FAIL with --require-silent-bootargs
        p_nometa = subprocess.run(
            [sys.executable, str(MAC_TOOLS / "daily-use-regression.py"),
             "--mode", "daily", "--require-silent-bootargs", "--image", str(img), "--dry-run"],
            capture_output=True, text=True, check=False,
        )
        assert p_nometa.returncode == 2, p_nometa.stderr
        # Missing zizhan_pulse_dry=1 must FAIL
        (tdp / "trial-silent.chosen-bootargs.txt").write_text("zizhan_debugd=1 zizhan_haptics_dry=1\n")
        p_nopulse = subprocess.run(
            [sys.executable, str(MAC_TOOLS / "daily-use-regression.py"),
             "--mode", "daily", "--require-silent-bootargs", "--image", str(img), "--dry-run"],
            capture_output=True, text=True, check=False,
        )
        assert p_nopulse.returncode == 2, p_nopulse.stderr
        # Complete 3 silent tokens must PASS
        (tdp / "trial-silent.chosen-bootargs.txt").write_text("zizhan_debugd=1 zizhan_pulse_dry=1 zizhan_haptics_dry=1\n")
        p_ok = subprocess.run(
            [sys.executable, str(MAC_TOOLS / "daily-use-regression.py"),
             "--mode", "daily", "--require-silent-bootargs", "--image", str(img), "--dry-run"],
            capture_output=True, text=True, check=False,
        )
        assert p_ok.returncode == 0, p_ok.stdout + p_ok.stderr

    # 3. obs11-camera-grader.py require_shot=True blocks bright-scene false positive when shot_metrics=None
    og = _load_mod("p66_obs11", MAC_TOOLS / "obs11-camera-grader.py")
    bright_klog = "\n".join([
        "IMX766 C-PHY LOCKED ife0=1 ci=0 res=2048x1536 mode=5 prof=0 settle=0x15 bd=0x4000 bus0=0x0",
        "OPEN PASS req_pos=1 hw_pos=1 res=2048x1536->960x720",
        "ZIZHAN_CAM_STREAM: frame#10 raw10=1 raw10_mode=2 isp_us=9200 luma8=110 mean10=420",
        "ZIZHAN_CAM_STREAM: frame#20 raw10=1 raw10_mode=2 isp_us=9400 luma8=115 mean10=440",
        "ZIZHAN_CAM_AF: LOCKED dac=860 discarded=10",
        "SMMU teardown disabled=1 rails_off=1",
        "METAL_ISP READY dev=Turnip mode=buf2 out=960x720 post=1",
        "METAL_ISP frame#10 metal_us=12000 awb=(1.30,1.00,1.40)",
        "METAL_ISP frame#20 metal_us=12500 awb=(1.32,1.00,1.42)",
    ])
    parsed = og.parse_camera_klog(bright_klog, "", "Health verdict=PASS\nCrashes: 0\n")
    res_noshot = og.grade_obs11(parsed, shot_metrics=None, require_shot=True)
    assert res_noshot["verdict"] == "FAIL" and "missing_camera_screenshot" in res_noshot["bright_failures"], res_noshot

    # 4. post-replug-orchestrator.py versioned wave2/wave3 --out + business verdict abort
    orch = _load_mod("p66_orch", MAC_TOOLS / "post-replug-orchestrator.py")
    with tempfile.TemporaryDirectory(prefix="p66-orch-") as td:
        plan = orch.build_wave_plan(Path(td), version="phase66-v56")
        assert "--out" in plan["waves"][1]["cmd"] and "wave-phase66-v56-cam" in plan["waves"][1]["summary_path"]
        assert "--out" in plan["waves"][2]["cmd"] and "wave-phase66-v56-daily-combo" in plan["waves"][2]["summary_path"]
    for bad_summary in (
        {"usb_attach_rc": 0, "o2_verdict": {"ok": False}},
        {"usb_attach_rc": 0, "obs11_verdict": {"verdict": "FAIL"}},
        {"usb_attach_rc": 0, "daily_combo_verdict": {"ok": False}},
        {"usb_attach_rc": 0, "return_android_ok": False},
        {"error": "missing_summary_json"},
    ):
        ab, _ = orch.should_abort_sequence(0, bad_summary)
        assert ab is True, f"expected abort for {bad_summary}"

    # 5. run-wave-defaulton-smoke.py ?target=android + real verify_wave_dir schema + inner_display_pwr
    ds_src = (MAC_TOOLS / "run-wave-defaulton-smoke.py").read_text(encoding="utf-8")
    assert "/api/reboot?target=android" in ds_src
    assert 'st.get("inner_display_pwr"' in ds_src
    ds_mod = _load_mod("p66_defaulton", MAC_TOOLS / "run-wave-defaulton-smoke.py")
    real_verify = {
        "sleep_health": {"sleep_trans_count": 1, "sleep_trans_unfinished": 0, "pmrd_hang": None},
        "vrr_health": {"enabled": False},
        "sensors40_health": {"gyr_max": 450, "hid_compass_typed_mode": False},
        "probes": {"cam_sweep_pass_count": 1, "gfxprobe_checks": {"all_ok": True}, "fullsmoke_summary": {"passed": 9, "failed": 0}},
    }
    sample_klog = "\n".join([
        "ZIZHAN_DAILY: profile=1",
        "ArmCpu: platform sleep hook installed",
        "ShengBattmgr: fcc=1500000",
        "ZIZHAN_SLPI: RUNNING",
        "Zizhan sensors HID: gyro opened",
        "ZIZHAN_BT_PROBE: RUNNING mode=4",
        "ZIZHAN_AUDIO_SERVICE: published capture=32768",
        "ZIZHAN_AUDIO_PRM: RUNNING",
        "ZIZHAN_CAM_STREAM: registered raw10=1",
        "PONG PANEL: timing switch to 120 Hz",
    ])
    proof_ok = ds_mod.check_defaulton_klog_proof(sample_klog, real_verify)
    assert proof_ok["all_pass"], proof_ok
    bad_vrr = json.loads(json.dumps(real_verify))
    bad_vrr["vrr_health"]["enabled"] = True
    proof_bad = ds_mod.check_defaulton_klog_proof(sample_klog, bad_vrr)
    assert not proof_bad["all_pass"] and "default_off_invariants_ok" in proof_bad["failed"], proof_bad

    # 6. run-wave-outer-o2.py strict zc advancement + error recovery + inner_display_pwr in sibling runners
    for fname in ("run-wave-gyromag2.py", "run-wave-phase43.py", "run-wave-vrr10.py"):
        txt = (MAC_TOOLS / fname).read_text(encoding="utf-8")
        assert 'inner_display_pwr' in txt, f"{fname} missing inner_display_pwr"
    gm_txt = (MAC_TOOLS / "run-wave-gyromag2.py").read_text(encoding="utf-8")
    assert "X-Zizhan-Next-Seq" in gm_txt


def main() -> int:
    test_cpp_drivers_asan()
    test_source_invariants()
    test_adt_and_contract()
    test_prelinked_boot_unattended_chosen_blob_guard()
    test_os_delta_and_systemos_validators()
    test_pack_and_verify_firmware()
    test_runners_and_orchestrator_offline()
    print("PASS phase66-audit: all 7 pure-host suites (9 ASan/UBSan drivers + 8 packaging scripts + wave runners/orchestrator)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
