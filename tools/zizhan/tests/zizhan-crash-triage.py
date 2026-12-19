#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic host unit tests for tools/zizhan/mac/zizhan-crash-triage.py."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
TRIAGE = REPO / "tools/zizhan/mac/zizhan-crash-triage.py"


def build_synthetic_macho64(
    text_vmaddr: int,
    uuid_hex: str,
    symbols: list[tuple[int, str]],
    text_vmsize: int = 0x10000,
) -> bytes:
    """Synthesize a valid little-endian arm64 MH_MAGIC_64 binary with __TEXT, LC_UUID, and LC_SYMTAB."""
    # Build string table + nlist_64 array
    strtab = bytearray(b"\x00")
    symtab = bytearray()
    for rel_off, sym_name in symbols:
        strx = len(strtab)
        raw_name = sym_name.encode("utf-8") + b"\x00"
        strtab.extend(raw_name)
        # nlist_64: n_strx(I), n_type(B=0x0f N_SECT|N_EXT), n_sect(B=1), n_desc(H=0), n_value(Q)
        symtab.extend(struct.pack("<IBBHQ", strx, 0x0F, 1, 0, text_vmaddr + rel_off))
    while len(strtab) % 8:
        strtab.append(0)

    # Commands: LC_SEGMENT_64 (__TEXT, 1 section, 152 B) + LC_UUID (24 B) + LC_SYMTAB (24 B) = 200 B
    code_off = 0x400
    symoff = 0x800
    stroff = symoff + len(symtab)
    total_len = max(0x1000, stroff + len(strtab))

    seg_cmd = bytearray(152)
    struct.pack_into("<II", seg_cmd, 0, 0x19, 152)
    seg_cmd[8:14] = b"__TEXT"
    struct.pack_into("<QQQQII", seg_cmd, 24, text_vmaddr, text_vmsize, 0, total_len, 5, 5)
    struct.pack_into("<II", seg_cmd, 64, 1, 0)
    # section_64 at offset 72
    seg_cmd[72:78] = b"__text"
    seg_cmd[88:94] = b"__TEXT"
    struct.pack_into("<QQIIIIIIII", seg_cmd, 104, text_vmaddr + code_off, 0x400, code_off, 2, 0, 0, 0x80000400, 0, 0, 0)

    uuid_bytes = bytes.fromhex(uuid_hex.replace("-", ""))
    uuid_cmd = struct.pack("<II16s", 0x1B, 24, uuid_bytes)
    sym_cmd = struct.pack("<IIIIII", 0x02, 24, symoff, len(symbols), stroff, len(strtab))

    cmds = bytes(seg_cmd) + uuid_cmd + sym_cmd
    hdr = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 3, len(cmds), 0x85, 0)

    buf = bytearray(total_len)
    buf[0:32] = hdr
    buf[32 : 32 + len(cmds)] = cmds
    buf[symoff : symoff + len(symtab)] = symtab
    buf[stroff : stroff + len(strtab)] = strtab
    return bytes(buf)


class CrashTriageHostTests(unittest.TestCase):
    def _run_triage(self, args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("ZIZHAN_DSC_DIR", None)
        env.pop("ZIZHAN_DSC", None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(TRIAGE), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )

    def test_ips_v2_dual_space_and_uuid_warning(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-tri-ips-") as td:
            td_p = Path(td)
            dsc_dir = td_p / "dsc"
            (dsc_dir / "System/Library/PrivateFrameworks").mkdir(parents=True)
            uikit_p = dsc_dir / "System/Library/PrivateFrameworks/UIKitCore"
            uikit_uuid = "11111111222233334444555566667777"
            uikit_p.write_bytes(
                build_synthetic_macho64(0x190000000, uikit_uuid, [(0x1000, "_UIApplicationMainLoop")])
            )

            app_p = td_p / "ReaderApp"
            app_uuid = "aaaaaaaabbbbccccddddeeeeffffffff"
            app_p.write_bytes(
                build_synthetic_macho64(0x100000000, app_uuid, [(0x800, "_reader_parse_chapter")])
            )

            cache_slide = 0x11D20000
            app_slide = 0x4A8000
            ips_hdr = {"app_name": "ReaderApp", "timestamp": "2026-12-02 02:00:00", "os_version": "iPhone OS 18.7.10 (22H374)", "bug_type": "309"}
            ips_body = {
                "procName": "ReaderApp",
                "pid": 432,
                "bundleInfo": {"CFBundleIdentifier": "com.example.reader"},
                "sharedCache": {"base": 0x180000000 + cache_slide, "size": 0x40000000},
                "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV", "codes": "0x0000000000000001, 0x0000000000000010"},
                "faultingThread": 0,
                "usedImages": [
                    {"base": 0x100000000 + app_slide, "size": 0x10000, "name": "ReaderApp", "uuid": app_uuid, "source": "A"},
                    {"base": 0x190000000 + cache_slide, "size": 0x10000, "name": "UIKitCore", "uuid": uikit_uuid, "source": "P"},
                ],
                "threads": [
                    {
                        "frames": [
                            {"imageIndex": 0, "imageOffset": 0x818},
                            {"imageIndex": 1, "imageOffset": 0x1024},
                        ]
                    }
                ],
            }
            ips_p = td_p / "ReaderApp-2026.ips"
            ips_p.write_text(json.dumps(ips_hdr) + "\n" + json.dumps(ips_body) + "\n", encoding="utf-8")
            out_j = td_p / "out.json"

            res = self._run_triage([str(ips_p), "--dsc-dir", str(dsc_dir), "--binary", str(app_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["crash_count"], 1)
            c0 = doc["crashes"][0]
            self.assertEqual(c0["category"], "SIGSEGV_BAD_ACCESS")
            self.assertEqual(c0["fault_addr"], "0x10")
            self.assertIn("ReaderApp: reader_parse_chapter + 0x18", c0["frames"][0]["symbol"])
            self.assertIn("UIKitCore: UIApplicationMainLoop + 0x24", c0["frames"][1]["symbol"])
            self.assertEqual(doc["warnings"], [])

            # Trigger UUID mismatch warning
            ips_body["usedImages"][0]["uuid"] = "99999999999999999999999999999999"
            ips_p.write_text(json.dumps(ips_hdr) + "\n" + json.dumps(ips_body) + "\n", encoding="utf-8")
            self._run_triage([str(ips_p), "--dsc-dir", str(dsc_dir), "--binary", str(app_p), "--json", str(out_j), "--quiet"])
            doc_warn = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertTrue(any("UUID_MISMATCH_WARNING" in w for w in doc_warn["warnings"]))

    def test_pong_ui_exception_abort_and_app18_fatal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-tri-klog-") as td:
            td_p = Path(td)
            dsc_dir = td_p / "dsc"
            dsc_dir.mkdir()
            (dsc_dir / "CoreFoundation").write_bytes(
                build_synthetic_macho64(0x185000000, "22222222333344445555666677778888", [(0x900, "___exceptionPreprocess")])
            )
            app_p = td_p / "MyReader"
            app_p.write_bytes(
                build_synthetic_macho64(0x100000000, "33333333444455556666777788889999", [(0x500, "_my_reader_open_book")])
            )

            slide = 0x10000000
            klog_text = "\n".join(
                [
                    f"Pong UI crash: kbd[122] exception=6 code=0x1/0x0 pc=0x{0x185000910 + slide:x} lr=0x{0x185000904 + slide:x} sp=0x16fdff100 cache_slide=0x{slide:x}",
                    "Pong UI crash: x0 text=NSInvalidArgumentException: nil dictionary key",
                    f"Pong UI crash: frame0 lr=0x{0x185000920 + slide:x}",
                    f"Pong UI crash: DemoCam[301] abort ns=6 code=0x4 pc=0x{0x185000900 + slide:x} lr=0x{0x185000900 + slide:x} sp=0x16fdfe000 cache_slide=0x{slide:x} why=Symbol not found: _FigCaptureSourceCopySources",
                    f"Zizhan App18 MyReader image=/var/containers/Bundle/Application/UUID/MyReader.app/MyReader slide=4a8000 cache=0x{0x180000000 + slide:x} bytes=40000",
                    f"Zizhan App18 fatal signal=11 pc={0x100000514 + 0x4a8000:x} lr={0x185000908 + slide:x} sp=16fdf0000 x0=4",
                ]
            )
            log_p = td_p / "klog.txt"
            log_p.write_text(klog_text + "\n", encoding="utf-8")
            out_j = td_p / "triage.json"

            res = self._run_triage([str(log_p), "--dsc-dir", str(dsc_dir), "--binary", str(app_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["crash_count"], 3)
            by_proc = {c["process"]: c for c in doc["crashes"]}

            self.assertEqual(by_proc["kbd"]["category"], "ABORT_OR_WATCHDOG")
            self.assertIn("NSInvalidArgumentException", by_proc["kbd"]["register_texts"][0])
            self.assertIn("CoreFoundation: __exceptionPreprocess + 0x10", by_proc["kbd"]["frames"][0]["symbol"])

            self.assertEqual(by_proc["DemoCam"]["category"], "DYLD_MISSING_SYMBOL")
            self.assertIn("_FigCaptureSourceCopySources", by_proc["DemoCam"]["summary"])

            self.assertEqual(by_proc["MyReader"]["category"], "SIGSEGV_BAD_ACCESS")
            self.assertIn("MyReader: my_reader_open_book + 0x14", by_proc["MyReader"]["frames"][0]["symbol"])

    def test_jetsam_codesign_metal_vt_kernel_and_no_dsc_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-tri-cats-") as td:
            td_p = Path(td)

            # 1. Jetsam 298 .ips
            jet_p = td_p / "JetsamEvent.ips"
            jet_p.write_text(
                json.dumps({"bug_type": "298", "timestamp": "2026-12-02"})
                + "\n"
                + json.dumps(
                    {
                        "memoryStatus": {"pageSize": 16384},
                        "processes": [{"name": "HeavyGame", "pid": 701, "rpages": 65536, "reason": "per-process-limit"}],
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            # 2. Metal, VideoToolbox, Codesign, and Kernel Panic in log
            kern_bin = td_p / "mach.development"
            kern_bin.write_bytes(
                build_synthetic_macho64(0xFFFFFE0007000000, "44444444555566667777888899990000", [(0x1200, "_zizhan_smmu_panic")])
            )
            dsc_dir = td_p / "dsc"
            dsc_dir.mkdir()
            (dsc_dir / "libvulkan_freedreno.dylib").write_bytes(
                build_synthetic_macho64(0x195000000, "55555555666677778888999900001111", [(0x600, "_tu_CreateGraphicsPipelines")])
            )
            (dsc_dir / "VideoToolboxParavirtualizationSupport").write_bytes(
                build_synthetic_macho64(0x198000000, "66666666777788889999000011112222", [(0x700, "_vtpv_decode_frame")])
            )

            log_p = td_p / "mixed.log"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: UnsignedApp[401] exception=1 code=0x32/0x100004000 pc=0x100004000 lr=0x100004000 sp=0x16fdff000 cache_slide=0x0",
                        "Pong UI crash: Game3D[402] exception=1 code=0x1/0x20 pc=0x195000608 lr=0x195000600 sp=0x16fdff000 cache_slide=0x0",
                        "Pong UI crash: PlayerApp[403] exception=1 code=0x1/0x30 pc=0x198000710 lr=0x198000700 sp=0x16fdff000 cache_slide=0x0",
                        f"panic(cpu 1 caller 0x{0xFFFFFE0007001208 + 0x100000:x}): SMMU unhandled context fault",
                        "Kernel slide: 0x0000000000100000",
                        f"lr: 0x{0xFFFFFE0007001204 + 0x100000:x} fp: 0xfffffe8000111000",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            out_j = td_p / "cats.json"
            res = self._run_triage(
                [str(jet_p), str(log_p), "--dsc-dir", str(dsc_dir), "--kernel", str(kern_bin), "--json", str(out_j), "--quiet"]
            )
            self.assertEqual(res.returncode, 0)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            by_proc = {c["process"]: c for c in doc["crashes"]}
            self.assertEqual(by_proc["HeavyGame"]["category"], "JETSAM_OOM")
            self.assertAlmostEqual(by_proc["HeavyGame"]["footprint_mib"], 1024.0)
            self.assertEqual(by_proc["UnsignedApp"]["category"], "SANDBOX_OR_CODESIGN")
            self.assertEqual(by_proc["Game3D"]["category"], "METAL_GPU")
            self.assertEqual(by_proc["PlayerApp"]["category"], "VIDEOTOOLBOX_MEDIA")
            self.assertEqual(by_proc["kernel_task"]["category"], "ABORT_OR_WATCHDOG")
            self.assertIn("zizhan_smmu_panic + 0x8", by_proc["kernel_task"]["frames"][0]["symbol"])

            # Graceful degradation when NO DSC is configured at all
            no_dsc_j = td_p / "no-dsc.json"
            res_nodsc = self._run_triage([str(log_p), "--json", str(no_dsc_j), "--quiet"])
            self.assertEqual(res_nodsc.returncode, 0)
            doc_nodsc = json.loads(no_dsc_j.read_text(encoding="utf-8"))
            self.assertEqual(doc_nodsc["symbolication_tier"], "unsymbolicated_offset")
            self.assertFalse(doc_nodsc["dsc_configured"])

    def test_objc_uncaught_launchd_daemon_throttle_and_jetsam(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-tri-objc-") as td:
            td_p = Path(td)
            dsc_dir = td_p / "dsc"
            dsc_dir.mkdir()
            (dsc_dir / "CoreBrightness").write_bytes(
                build_synthetic_macho64(
                    0x1B6E60000,
                    "7777777788889999aaaabbbbccccdddd",
                    [(0x669C, "_CBSliderCommitTelemetry_fillEntry")],
                )
            )
            (dsc_dir / "CoreMotion").write_bytes(
                build_synthetic_macho64(
                    0x18F640000,
                    "888888889999aaaabbbbccccddddeeee",
                    [(0x38C0, "_CMMotionCrashTarget")],
                )
            )

            slide = 0xD170000
            log_p = td_p / "attended.txt"
            log_p.write_text(
                "\n".join(
                    [
                        "com.apple.xpc.launchd|2026-12-03 03:32:17.859067 (pid/236/com.apple.MessagesBlastDoorService.4B6E [255]) <Notice>: exited due to SIGTRAP | sent by exc handler[255]",
                        "*** Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: '-[__NSCFNumber objectForKey:]: unrecognized selector sent to instance 0x1015fb580'",
                        "*** First throw call stack:",
                        f"(0x{0x1B6E667F4 + slide:x})",
                        "libc++abi: terminating due to uncaught exception of type NSException",
                        "com.apple.xpc.launchd|2026-12-03 03:32:39.755922 (user/501/com.apple.backboardd [43]) <Notice>: exited due to SIGABRT | sent by backboardd[43], ran for 39926ms",
                        f"Pong UI crash: SpringBoard[364] exception=1 code=0x1/0x0 pc=0x{0x18F6439AC + slide:x} lr=0x{0x18F64399C + slide:x} sp=0x16fe24270 cache_slide=0x{slide:x}",
                        "com.apple.xpc.launchd|2026-12-06 18:48:45.234445 (user/501/com.apple.SpringBoard [364]) <Notice>: exited due to SIGSEGV | sent by exc handler[364], ran for 2489ms",
                        "com.apple.xpc.launchd|2026-12-06 18:48:45.332579 (user/501/com.apple.backboardd [357]) <Notice>: exited due to SIGSEGV | sent by exc handler[357], ran for 2769ms",
                        "com.apple.xpc.launchd|2026-12-06 18:48:45.332919 (user/501/com.apple.backboardd) <Notice>: Service only ran for 2 seconds. Pushing respawn out by 8 seconds.",
                        "com.apple.xpc.launchd|2026-12-06 18:48:47.972432 (user/501/com.apple.pluginkit.pkreporter [361]) <Notice>: exited with exit reason (namespace: 1 code: 0x7) - JETSAM_REASON_MEMORY_PERPROCESSLIMIT, ran for 5473ms",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "out.json"
            res = self._run_triage(
                [str(log_p), "--dsc-dir", str(dsc_dir), "--json", str(out_j), "--fail-on-crash", "--quiet"]
            )
            self.assertEqual(res.returncode, 1)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            # Exactly 4 deduplicated cards: backboardd[43] (objc), SpringBoard[364] (pong_ui), backboardd[357] (launchd), pkreporter[361] (jetsam)
            self.assertEqual(doc["crash_count"], 4)
            by_key = {(c["process"], c["pid"]): c for c in doc["crashes"]}
            self.assertIn(("backboardd", 43), by_key)
            self.assertEqual(by_key[("backboardd", 43)]["source_kind"], "objc_uncaught_exception")
            self.assertIn("CoreBrightness: CBSliderCommitTelemetry_fillEntry", by_key[("backboardd", 43)]["frames"][0]["symbol"])

            self.assertIn(("SpringBoard", 364), by_key)
            self.assertEqual(by_key[("SpringBoard", 364)]["source_kind"], "pong_ui_exception")
            self.assertIn("CoreMotion: CMMotionCrashTarget", by_key[("SpringBoard", 364)]["frames"][0]["symbol"])

            self.assertIn(("backboardd", 357), by_key)
            self.assertEqual(by_key[("backboardd", 357)]["source_kind"], "launchd_daemon_crash")
            self.assertIn("respawn throttled +8s", by_key[("backboardd", 357)]["abort_reason"])

            self.assertIn(("pkreporter", 361), by_key)
            self.assertEqual(by_key[("pkreporter", 361)]["category"], "JETSAM_OOM")

    def test_objc_exception_dual_anchor_slide_inference(self) -> None:
        """Infer 22H374 DSC slide from __exceptionPreprocess + _objc_exception_throw when no cache_slide log exists."""
        with tempfile.TemporaryDirectory(prefix="zizhan-tri-slide-") as td:
            td_p = Path(td)
            dsc_dir = td_p / "dsc"
            (dsc_dir / "System/Library/PrivateFrameworks").mkdir(parents=True)
            px_p = dsc_dir / "System/Library/PrivateFrameworks/PhotosUICore"
            px_p.write_bytes(
                build_synthetic_macho64(
                    0x1A8334000,
                    "7777777788889999aaaabbbbccccdddd",
                    [(0x8C4, "_PXGTextureManager_block_invoke_2")],
                )
            )
            slide = 0x1B928000
            f0 = 0x1829A1BE8 + 0xA0 + slide
            f1 = 0x180129D44 + 0x48 + slide
            f3 = 0x1A83348C4 + 0x58 + slide
            log_p = td_p / "photos_exc.txt"
            log_p.write_text(
                "\n".join(
                    [
                        "*** Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: '*** -[__NSSetM addObject:]: object cannot be nil'",
                        "*** First throw call stack:",
                        f"(0x{f0:x} 0x{f1:x} 0x{0x1828C9814 + slide:x} 0x{f3:x})",
                        "libc++abi: terminating due to uncaught exception of type NSException",
                        "com.apple.xpc.launchd|2026-12-10 16:07:05.812923 (user/501/UIKitApplication:com.apple.mobileslideshow[fc16][rb-legacy] [473]) <Notice>: exited due to SIGABRT | sent by Photos[473], ran for 6987ms",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "out.json"
            res = self._run_triage([str(log_p), "--dsc-dir", str(dsc_dir), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["crash_count"], 1)
            c = doc["crashes"][0]
            self.assertEqual(c["cache_slide"], f"0x{slide:x}")
            self.assertIn("PhotosUICore: PXGTextureManager_block_invoke_2", c["frames"][3]["symbol"])

    def test_du199_six_category_classification_and_remediation(self) -> None:
        """DU-199: Verify 6-family classification (Swift/ObjC/Metal/VisionKit/EXC_GUARD/SError) + remediation mapping."""
        with tempfile.TemporaryDirectory(prefix="zizhan-tri-du199-") as td:
            td_p = Path(td)
            log_p = td_p / "six_families.log"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: SwiftApp[101] exception=6 code=0x1/0x0 pc=0x181000010 lr=0x181000000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=Swift runtime failure: Fatal error: Unexpectedly found nil",
                        "Pong UI crash: ObjCApp[102] exception=6 code=0x1/0x0 pc=0x182000010 lr=0x182000000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=CKException: containerIdentifier can not be nil",
                        "Pong UI crash: FlutterApp[103] exception=6 code=0x1/0x0 pc=0x183000010 lr=0x183000000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=Impeller MTLDevice supportsFamily: failed",
                        "Pong UI crash: Photos[104] exception=6 code=0x1/0x0 pc=0x184000010 lr=0x184000000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=MPSCNNPoolingMax Failed to get MPSDevice",
                        "Pong UI crash: WeChat[105] exception=12 code=0x20000002/0x3a03 pc=0x185000010 lr=0x185000000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=kGUARD_EXC_MOD_REFS 0x20000002",
                        "panic(cpu 0 caller 0xfffffe0007001000): Asynchronous External Abort SError ESR 0xbf000000 SID 0x2184",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "six.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            by_proc = {c["process"]: c for c in doc["crashes"]}
            self.assertEqual(by_proc["SwiftApp"]["triage_family"], "Swift")
            self.assertEqual(by_proc["ObjCApp"]["triage_family"], "ObjC")
            self.assertIn("Slot 5+7", by_proc["ObjCApp"]["remediation_hint"])
            self.assertEqual(by_proc["FlutterApp"]["triage_family"], "Metal")
            self.assertIn("Impeller", by_proc["FlutterApp"]["remediation_hint"])
            self.assertEqual(by_proc["Photos"]["triage_family"], "VisionKit")
            self.assertIn("zizhan-photos-mtl-limits18.h", by_proc["Photos"]["remediation_hint"])
            self.assertEqual(by_proc["WeChat"]["triage_family"], "EXC_GUARD")
            self.assertIn("0055", by_proc["WeChat"]["remediation_hint"])
            self.assertEqual(by_proc["kernel_task"]["triage_family"], "SError")
            self.assertIn("0x2184", by_proc["kernel_task"]["remediation_hint"])
            self.assertEqual(doc["families_summary"]["Swift"], 1)
            self.assertEqual(doc["families_summary"]["ObjC"], 1)
            self.assertEqual(doc["families_summary"]["Metal"], 1)
            self.assertEqual(doc["families_summary"]["VisionKit"], 1)
            self.assertEqual(doc["families_summary"]["EXC_GUARD"], 1)
            self.assertEqual(doc["families_summary"]["SError"], 1)

    def test_du265_telemetry_bg_and_exc_resource(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-tri-du265-") as td:
            td_p = Path(td)
            log_p = td_p / "du265.klog"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: analyticsd[215] exception=1 code=0x1/0x10 pc=0x181234000 lr=0x181234004 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: HeavyApp[310] exception=11 code=0x1/0x2 pc=0x182000010 lr=0x182000000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=EXC_RESOURCE RESOURCE_TYPE_MEMORY high watermark exceeded",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "du265.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            by_proc = {c["process"]: c for c in doc["crashes"]}
            self.assertEqual(by_proc["analyticsd"]["category"], "TELEMETRY_BG_CRASH")
            self.assertEqual(by_proc["analyticsd"]["triage_family"], "TelemetryBG")
            self.assertIn("后台遥测", by_proc["analyticsd"]["remediation_hint"])
            self.assertEqual(by_proc["HeavyApp"]["category"], "EXC_RESOURCE")
            self.assertEqual(by_proc["HeavyApp"]["triage_family"], "EXC_RESOURCE")
            self.assertIn("jetsamproperties", by_proc["HeavyApp"]["remediation_hint"])
            self.assertEqual(doc["families_summary"]["TelemetryBG"], 1)
            self.assertEqual(doc["families_summary"]["EXC_RESOURCE"], 1)

    def test_du403_metal_oom_minisurf_and_arch_nil_triage(self) -> None:
        """DU-403: Map GPU window OOM, MiniIOSurface 1D fail, and nil MTLArchitecture to specific guidance."""
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-du403-") as td:
            td_p = Path(td)
            log_p = td_p / "du403.txt"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: Photos[300] exception=6 code=0x0/0x0 pc=0x181234000 lr=0x181234004 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=native-metal: texture refused: OutOfMemory(Device)",
                        "Pong UI crash: Spotlight[285] exception=6 code=0x0/0x0 pc=0x181234100 lr=0x181234104 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=MiniIOSurface: create failed 0xe00002c2: 21504x1 format 0x4c303038",
                        "Pong UI crash: MTLAssetUpgraderD[350] exception=6 code=0x0/0x0 pc=0x181234200 lr=0x181234204 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=+[MTLLoader sliceIDForDevice:] failed assertion Target device architecture is nil",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "du403.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            by_proc = {c["process"]: c for c in doc["crashes"]}
            self.assertIn("KindHeavy", by_proc["Photos"]["remediation_hint"])
            self.assertIn("0057", by_proc["Spotlight"]["remediation_hint"])
            self.assertIn("applegpu_g9p", by_proc["MTLAssetUpgraderD"]["remediation_hint"])

    def test_du583_mps_kernel_assert_guidance(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-du583-") as td:
            td_p = Path(td)
            log_p = td_p / "du583.txt"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: Photos[742] exception=6 code=0x0/0x0 pc=0x181234000 lr=0x181234004 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=MPSKernel.mm:60: failed assertion `[MPSCNNPoolingMax initWithDevice:] Failed to get MPSDevice.'",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "du583.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["crash_count"], 1)
            c = doc["crashes"][0]
            self.assertEqual(c["triage_family"], "VisionKit")
            self.assertIn("DU-565", c["remediation_hint"])
            self.assertIn("zizhan_mps_guard", c["remediation_hint"])

    @staticmethod
    def _safari_ips_text(proc: str, bundle: str, pid: int, frame_symbols: list[str]) -> str:
        """Build a minimal 22H374-style `.ips` (bug_type 309) with embedded frame symbols for a MobileSafari-like crash."""
        hdr = {"app_name": proc, "timestamp": "2026-12-19 10:00:00", "os_version": "iPhone OS 18.7.10 (22H374)", "bug_type": "309"}
        body = {
            "procName": proc,
            "pid": pid,
            "bundleInfo": {"CFBundleIdentifier": bundle},
            "sharedCache": {"base": 0x180000000, "size": 0x40000000},
            "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV", "codes": "0x0000000000000001, 0x0000000000000010"},
            "faultingThread": 0,
            "usedImages": [
                {"base": 0x190000000, "size": 0x10000, "name": "SafariCore", "uuid": "586BA864-492B-38D5-A7B9-6D96E1B92DCF", "source": "P"},
            ],
            "threads": [
                {
                    "frames": [
                        {"imageIndex": 0, "imageOffset": 0x100 + 4 * i, "symbol": sym, "symbolLocation": 20 + i}
                        for i, sym in enumerate(frame_symbols)
                    ]
                }
            ],
        }
        return json.dumps(hdr) + "\n" + json.dumps(body) + "\n"

    def test_phase99a_safari_sync_agent_uaf_family_hit_and_negative(self) -> None:
        """Phase 99A: MobileSafari SyncAgent `_connection` UAF family hits precisely; ordinary MobileSafari crashes do not."""
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-p99a-") as td:
            td_p = Path(td)
            scan = td_p / "scan"
            scan.mkdir()
            # (a) hit: SIGSEGV with 9+ frames; the WBS* frame sits BEYOND the top 8 to prove full-stack matching
            hit_syms = [
                "objc_msgSend",
                "-[NSXPCConnection remoteObjectProxy]",
                "-[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy]",
            ]
            (scan / "a_hit_connection.ips").write_text(self._safari_ips_text("MobileSafari", "com.apple.mobilesafari", 600, hit_syms), encoding="utf-8")
            deep_syms = ["objc_release"] + [f"-[SomeFrame{i} run]" for i in range(9)] + ["-[WBTabGroupSyncAgentProxy _remoteObjectProxy]"]
            (scan / "b_hit_deep_tabgroup.ips").write_text(self._safari_ips_text("MobileSafari", "com.apple.mobilesafari", 601, deep_syms), encoding="utf-8")
            # (b) negative: ordinary MobileSafari SIGSEGV with WebKit frames only
            neg_syms = ["WebCore::Node::removedFromAncestor", "-[WKWebView _didCommitLoad]", "-[BrowserController _connectionStatusChanged]"]
            (scan / "c_neg_plain_safari.ips").write_text(self._safari_ips_text("MobileSafari", "com.apple.mobilesafari", 602, neg_syms), encoding="utf-8")
            # (c) negative: guarded class mentioned alone without any `_connection` / remoteObjectProxy trait
            cls_only = ["-[WBSSafariBookmarksSyncAgentConnection dealloc]"]
            (scan / "d_neg_class_only.ips").write_text(self._safari_ips_text("MobileSafari", "com.apple.mobilesafari", 603, cls_only), encoding="utf-8")
            # (d) klog-sourced hit via register text
            log_p = scan / "e_hit_klog.log"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: MobileSafari[604] exception=1 code=0x1/0x10 pc=0x181234000 lr=0x181234004 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=-[WBSSafariBookmarksSyncAgentConnection remoteObjectProxy] _connection use-after-free",
                        "Pong UI crash: Photos[605] exception=1 code=0x1/0x10 pc=0x181234100 lr=0x181234104 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=null deref in PhotosUICore",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "p99a.json"
            res = self._run_triage([str(scan), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            by_pid = {c["pid"]: c for c in doc["crashes"]}

            for pid in (600, 601, 604):
                c = by_pid[pid]
                self.assertEqual(c["process"], "MobileSafari")
                self.assertEqual(c["triage_family"], "safari_sync_agent_uaf", c)
                self.assertIn("zizhan-safari-sync-uaf18.h", c["remediation_hint"])
                self.assertIn("zizhan_safari_sync_lock=0", c["remediation_hint"])
                self.assertIn("符号漂移", c["remediation_hint"])
                self.assertNotIn("非 `MobileSafari`", c["remediation_hint"])
            for pid in (602, 603, 605):
                self.assertNotEqual(by_pid[pid]["triage_family"], "safari_sync_agent_uaf", by_pid[pid])
            self.assertEqual(by_pid[602]["triage_family"], "Other")
            self.assertEqual(by_pid[605]["triage_family"], "Other")
            self.assertEqual(doc["families_summary"].get("safari_sync_agent_uaf"), 3, doc["families_summary"])
            # schema backward compatibility: existing top-level keys and card keys stay unchanged
            self.assertEqual(doc["schema"], "zizhan-crash-triage-v1")
            for key in ("crash_count", "blocking_crash_count", "telemetry_bg_crash_count", "categories_summary", "families_summary", "crashes"):
                self.assertIn(key, doc)
            for key in ("category", "triage_family", "summary", "remediation_hint", "frames"):
                self.assertIn(key, by_pid[600])

    def test_phase99a_safari_sync_agent_uaf_non_safari_process_scope_note(self) -> None:
        """A non-MobileSafari host of the guarded class is still grouped but flagged as outside the Phase 99A guard scope."""
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-p99a-ns-") as td:
            td_p = Path(td)
            ips_p = td_p / "SafariViewService.ips"
            ips_p.write_text(
                self._safari_ips_text("SafariViewService", "com.apple.SafariViewService", 700, ["-[WBTabGroupSyncAgentProxy _remoteObjectProxy]"]),
                encoding="utf-8",
            )
            out_j = td_p / "ns.json"
            res = self._run_triage([str(ips_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            c = json.loads(out_j.read_text(encoding="utf-8"))["crashes"][0]
            self.assertEqual(c["triage_family"], "safari_sync_agent_uaf")
            self.assertIn("非 `MobileSafari`", c["remediation_hint"])

    def test_du618_sleep_wake_hang_guidance(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-du618-") as td:
            td_p = Path(td)
            log_p = td_p / "du618.txt"
            log_p.write_text(
                "panic(cpu 6 caller 0xfffffff009552b40): Sleep/Wake hang detected @IOPMrootDomain.cpp:12948\n",
                encoding="utf-8",
            )
            out_j = td_p / "du618.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["crash_count"], 1)
            c = doc["crashes"][0]
            self.assertEqual(c["triage_family"], "SleepWake")
            self.assertIn("DU-616", c["remediation_hint"])
            self.assertIn("sleep-sync-boost", c["remediation_hint"])

    def test_du625_pmrd_hang_forensics_guidance(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-du625-") as td:
            td_p = Path(td)
            log_p = td_p / "du625.txt"
            log_p.write_text(
                "panic(cpu 5 caller 0xfffffff009554e48): Sleep/Wake hang detected @IOPMrootDomain.cpp:12948 "
                "PMRD_HANG_SUSPEND: active=1 count=42 pid=320 name=ZizhanCompatSuite elapsed_ms=34990 "
                "PMRD_HANG_RD: phase=0x14 traceData=0x0 powerState=9 diskSync=0 diskSyncMs=0 willNotifyStage=2 willNotifyMs=35001\n",
                encoding="utf-8",
            )
            out_j = td_p / "du625.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["crash_count"], 1)
            c = doc["crashes"][0]
            self.assertEqual(c["triage_family"], "SleepWake")
            self.assertIn("0058-zizhan-pmrd-hang-forensics.patch", c["remediation_hint"])
            self.assertIn("ZizhanCompatSuite", c["remediation_hint"])
            self.assertIn("willNotifyStage=2", c["remediation_hint"])

    def test_du730_scanout_vrr_and_audio_bt_families(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-du730-") as td:
            td_p = Path(td)
            log_p = td_p / "du730.txt"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: backboardd[110] exception=6 code=0x0/0x0 pc=0x181234000 lr=0x181234004 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=PongAdrenoScanout PONG VRR: target=60 timeout",
                        "Pong UI crash: bluetoothd[215] exception=6 code=0x0/0x0 pc=0x181234100 lr=0x181234104 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=bt_compat18 IBS wake ack timeout",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "du730.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            by_proc = {c["process"]: c for c in doc["crashes"]}
            self.assertEqual(by_proc["backboardd"]["triage_family"], "ScanoutVRR")
            self.assertIn("PongAdrenoScanout.cpp", by_proc["backboardd"]["remediation_hint"])
            self.assertEqual(by_proc["bluetoothd"]["triage_family"], "AudioBT")
            self.assertIn("bt.dylib", by_proc["bluetoothd"]["remediation_hint"])

    def test_du758_defaulton_and_silent_audio_families(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-du758-") as td:
            td_p = Path(td)
            log_p = td_p / "du758.txt"
            log_p.write_text(
                "\n".join(
                    [
                        "Pong UI crash: AudioCheck[301] exception=6 code=0x0/0x0 pc=0x181234200 lr=0x181234204 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=ZIZHAN_AUDIO_DAEMON: READY audio_output=1",
                        "Pong UI crash: ProfileCheck[302] exception=6 code=0x0/0x0 pc=0x181234300 lr=0x181234304 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=ZIZHAN_DAILY: profile=0 unexpected fallback",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "du758.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--quiet"])
            self.assertEqual(res.returncode, 0, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            by_proc = {c["process"]: c for c in doc["crashes"]}
            self.assertEqual(by_proc["AudioCheck"]["triage_family"], "AudioDaemonSilent")
            self.assertIn("zizhan_pulse_dry=1", by_proc["AudioCheck"]["remediation_hint"])
            self.assertEqual(by_proc["ProfileCheck"]["triage_family"], "DefaultOnRegression")
            self.assertIn("defaulton_profile_audit", by_proc["ProfileCheck"]["remediation_hint"])

    def test_phase84_verdict_accuracy_malformed_ips_and_v61_metal_triage(self) -> None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("zizhan_triage_p84", TRIAGE)
        assert spec is not None and spec.loader is not None
        tmod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tmod)

        with tempfile.TemporaryDirectory(prefix="zizhan-triage-p84-") as td:
            td_p = Path(td)
            # 1. Multi-line 0058 PMRD_HANG_* before panic + Maps VectorKit Metal + UIKitApplication Jetsam + audioanalyticsd
            log_p = td_p / "p84.klog"
            log_p.write_text(
                "\n".join(
                    [
                        "PMRD_HANG_RD: phase=0x4 traceData=0x1 powerState=0 diskSync=1 diskSyncMs=1200 willNotifyStage=3",
                        "PMRD_HANG_SUSPEND: active=1 count=1 pid=321 name=MobileSafari elapsed_ms=34000",
                        "panic(cpu 0 caller 0xfffffff00729c008): Sleep/Wake hang detected @IOPMrootDomain.cpp:12948",
                        "com.apple.xpc.launchd|2026-12-15 23:45:12.123456 (user/501/UIKitApplication:com.apple.Maps[fc16][rb-legacy] [374]) <Notice>: exited due to SIGABRT | VectorKit received null buffer from Metal",
                        "com.apple.xpc.launchd|2026-12-15 23:45:13 (system/com.apple.audioanalyticsd [306]) <Notice>: exited due to SIGSEGV | ran for 1846ms",
                        "com.apple.xpc.launchd|2026-12-15 23:45:14 (user/501/UIKitApplication:com.apple.Maps[fc16][rb-legacy] [375]) <Notice>: exited with exit reason - JETSAM_REASON_MEMORY_PERPROCESSLIMIT",
                        "Pong UI crash: Photos[500] exception=1 code=0x1/0x10 pc=0x180002184 lr=0x180002188 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=LEVEL2 texture cache miss",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "p84.json"
            # Directory scan must pick up .klog files too
            res = self._run_triage([str(td_p), "--json", str(out_j), "--fail-on-crash", "--quiet"])
            self.assertEqual(res.returncode, 1, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["telemetry_bg_crash_count"], 1, doc)
            self.assertEqual(doc["blocking_crash_count"], doc["crash_count"] - 1, doc)
            by_key = {(c["process"], c["pid"], c["source_kind"]): c for c in doc["crashes"]}
            panic_c = by_key[("kernel_task", 0, "kernel_panic")]
            self.assertEqual(panic_c["triage_family"], "SleepWake")
            self.assertIn("willNotifyStage=3", panic_c["remediation_hint"])
            self.assertIn("MobileSafari", panic_c["remediation_hint"])
            maps_metal = by_key[("Maps", 374, "launchd_daemon_crash")]
            self.assertEqual(maps_metal["category"], "METAL_GPU")
            self.assertEqual(maps_metal["triage_family"], "Metal")
            self.assertIn("slots 3-4", maps_metal["remediation_hint"])
            self.assertIn(("Maps", 375, "klog_jetsam"), by_key)
            aa_c = by_key[("audioanalyticsd", 306, "launchd_daemon_crash")]
            self.assertEqual(aa_c["category"], "TELEMETRY_BG_CRASH")
            self.assertEqual(aa_c["triage_family"], "TelemetryBG")
            # Photos +0x2184 / LEVEL2 must NOT be misclassified as SError
            photos_c = by_key[("Photos", 500, "pong_ui_exception")]
            self.assertNotEqual(photos_c["triage_family"], "SError", photos_c)

            # 2. Telemetry-only crash with --fail-on-crash returns 0
            tel_only = td_p / "tel_only.txt"
            tel_only.write_text(
                "com.apple.xpc.launchd|2026-12-15 23:45:13 (system/com.apple.audioanalyticsd [306]) <Notice>: exited due to SIGSEGV | ran for 1846ms\n",
                encoding="utf-8",
            )
            r_tel = self._run_triage([str(tel_only), "--fail-on-crash", "--quiet"])
            self.assertEqual(r_tel.returncode, 0, r_tel.stderr)

            # 3. Malformed .ips JSON (nulls, NaN, bool, non-standard bug_type=210) must not crash
            for name, content in (
                ("bad298.ips", '{"bug_type":"298"}\n{"memoryStatus":null,"processes":[null,42]}\n'),
                ("bad309.ips", '\ufeff{"bug_type":"309"}\n{"pid":NaN,"faultingThread":NaN,"exception":"SIGSEGV","termination":null,"sharedCache":{"slide":false},"usedImages":[{"uuid":123,"path":999}],"threads":[null,{"frames":[{"imageIndex":true,"imageOffset":"bad"}]}]}\n'),
                ("bad210.ips", '{"bug_type":"210"}\n{"panicString":"Debugger called: <custom>"}\n'),
            ):
                p_ips = td_p / name
                p_ips.write_text(content, encoding="utf-8")
                recs = tmod.parse_ips_file(content, source_name=name)
                self.assertEqual(len(recs), 1, (name, recs))

            # 4. symbolize_frame null PC -> invalid/unmapped; below slid DSC base -> not DSC
            sym = tmod.AdaptiveSymbolizer()
            fr_null = sym.symbolize_frame(0x0, cache_slide=0x100000, proc_name="ReaderApp")
            self.assertEqual(fr_null["space"], "invalid", fr_null)
            fr_below_dsc = sym.symbolize_frame(0x182000000, cache_slide=0x1B928000, proc_name="ReaderApp")
            self.assertNotEqual(fr_below_dsc["space"], "dsc", fr_below_dsc)

            # 5. XNU ARM64 __TEXT_EXEC segment pure-Python LC_SYMTAB lookup
            # Build minimal Mach-O with __TEXT at 0xfffffff007004000 and __TEXT_EXEC at 0xfffffff00729c000
            sym_name = b"\x00_zizhan_test_kernel_fn\x00"
            n_cmds = 3
            seg_text = struct.pack("<II16sQQQQIIII", 0x19, 72, b"__TEXT\x00" + b"\x00" * 9, 0xFFFFFFF007004000, 0x4000, 0, 0, 5, 5, 0, 0)
            seg_exec = struct.pack("<II16sQQQQIIII", 0x19, 72, b"__TEXT_EXEC\x00" + b"\x00" * 4, 0xFFFFFFF00729C000, 0x4000, 0, 0, 5, 5, 0, 0)
            hdr_and_cmds_sz = 32 + 72 + 72 + 24
            symoff = hdr_and_cmds_sz
            stroff = symoff + 16
            symtab_cmd = struct.pack("<IIIIII", 0x02, 24, symoff, 1, stroff, len(sym_name))
            hdr = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, n_cmds, 72 + 72 + 24, 0, 0)
            nlist = struct.pack("<IBBHQ", 1, 0x0F, 1, 0, 0xFFFFFFF00729C000)
            kern_bin = td_p / "fake-mach-kernel"
            kern_bin.write_bytes(hdr + seg_text + seg_exec + symtab_cmd + nlist + sym_name)
            ki = tmod.MachOImageInfo(kern_bin)
            self.assertTrue(ki.valid)
            self.assertEqual(ki.lookup_symtab(0xFFFFFFF00729C008), "zizhan_test_kernel_fn + 0x8")

            # 6. Invalid --proc regex exits 2
            r_re = self._run_triage([str(tel_only), "--proc", "[bad", "--quiet"])
            self.assertEqual(r_re.returncode, 2)
            self.assertIn("Invalid regex", r_re.stderr)

    def test_v63_v64_mediaremoteui_widgetrenderer_maps_and_audio_blocking(self) -> None:
        """Verify v63 (36-slot) & v64 (Maps 384 MiB) attribution and blocking guarantees for UI/audio daemons."""
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-v63-") as td:
            td_p = Path(td)
            log_p = td_p / "v63_mix.klog"
            log_p.write_text(
                "\n".join(
                    [
                        # 1. MediaRemoteUI MPSImageGaussianBlur SIGABRT -> VisionKit (blocking)
                        "Pong UI crash: MediaRemoteUI[445] exception=6 code=0x0/0x0 pc=0x181200010 lr=0x181200000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=MPSKernel.mm:60: failed assertion '[MPSImageGaussianBlur initWithDevice:] Failed to get MPSDevice.'",
                        # 2. MediaRemoteUI GPU slot exhaustion SIGTRAP -> METAL_GPU / Metal (distinct from MPS!)
                        "Pong UI crash: MediaRemoteUI[446] exception=6 code=0x1/0x0 pc=0x181200110 lr=0x181200100 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=MTLCreateSystemDefaultDevice nil: kIOReturnNoSpace 0xe00002d5 no free gpu slot",
                        # 3. WidgetRenderer-Default 64 MiB window exhaustion -> METAL_GPU / Metal (128 MiB v63 guidance)
                        "com.apple.xpc.launchd|2026-12-17 12:00:01 (user/501/com.apple.chronod.WidgetRenderer-Default [234]) <Notice>: exited due to SIGSEGV | PONG ADRENO: client WidgetRenderer-Default closed slot 9 peak 64 of 64 MiB",
                        # 4. Maps VectorKit Metal OOM -> METAL_GPU / Metal (v63 slots 3-4 + v64 Maps 384 MiB guidance)
                        "com.apple.xpc.launchd|2026-12-17 12:00:02 (user/501/UIKitApplication:com.apple.Maps[fc16][rb-legacy] [373]) <Notice>: exited due to SIGABRT | VectorKit received null buffer from Metal (peak 255 of 256 MiB)",
                        # 5. Core audio daemons audiomxd & mediaplaybackd -> AudioBT + MUST be blocking
                        "Pong UI crash: audiomxd[88] exception=1 code=0x1/0x18 pc=0x181300010 lr=0x181300000 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: mediaplaybackd[210] exception=6 code=0x0/0x0 pc=0x181300110 lr=0x181300100 sp=0x16f000000 cache_slide=0x0",
                        "Pong UI crash: x0 text=ZIZHAN_AUDIO_START_PROBE: mediaplaybackd fn=AudioQueueStart rc=-66681",
                        # 6. Non-blocking Apple telemetry daemons remain TELEMETRY_BG_CRASH
                        "com.apple.xpc.launchd|2026-12-17 12:00:03 (system/com.apple.analyticsd [112]) <Notice>: exited due to SIGSEGV | ran for 1200ms",
                        "com.apple.xpc.launchd|2026-12-17 12:00:04 (system/com.apple.audioanalyticsd [113]) <Notice>: exited due to SIGSEGV | ran for 1400ms",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            out_j = td_p / "v63.json"
            res = self._run_triage([str(log_p), "--json", str(out_j), "--fail-on-crash", "--quiet"])
            self.assertEqual(res.returncode, 1, res.stderr)
            doc = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(doc["crash_count"], 8, doc)
            self.assertEqual(doc["telemetry_bg_crash_count"], 2, doc)
            self.assertEqual(doc["blocking_crash_count"], 6, doc)

            by_proc_pid = {(c["process"], c["pid"]): c for c in doc["crashes"]}

            mr_mps = by_proc_pid[("MediaRemoteUI", 445)]
            self.assertEqual(mr_mps["triage_family"], "VisionKit")
            self.assertNotEqual(mr_mps["category"], "TELEMETRY_BG_CRASH")
            self.assertIn("MPSImageGaussianBlur", mr_mps["remediation_hint"])
            self.assertIn("zizhan-ui-proc-policy18.h", mr_mps["remediation_hint"])

            mr_slot = by_proc_pid[("MediaRemoteUI", 446)]
            self.assertEqual(mr_slot["category"], "METAL_GPU")
            self.assertEqual(mr_slot["triage_family"], "Metal")
            self.assertIn("36", mr_slot["remediation_hint"])
            self.assertIn("KindDaemon", mr_slot["remediation_hint"])

            wr = by_proc_pid[("WidgetRenderer-Default", 234)]
            self.assertEqual(wr["category"], "METAL_GPU")
            self.assertEqual(wr["triage_family"], "Metal")
            self.assertIn("128 MiB", wr["remediation_hint"])
            self.assertIn("slots 5-7", wr["remediation_hint"])

            maps_c = by_proc_pid[("Maps", 373)]
            self.assertEqual(maps_c["category"], "METAL_GPU")
            self.assertEqual(maps_c["triage_family"], "Metal")
            self.assertIn("slots 3-4", maps_c["remediation_hint"])
            self.assertIn("384 MiB", maps_c["remediation_hint"])

            amx = by_proc_pid[("audiomxd", 88)]
            self.assertEqual(amx["triage_family"], "AudioBT")
            self.assertNotEqual(amx["category"], "TELEMETRY_BG_CRASH")
            self.assertIn("Darwin24 board HAL view", amx["remediation_hint"])

            mpd = by_proc_pid[("mediaplaybackd", 210)]
            self.assertEqual(mpd["triage_family"], "AudioBT")
            self.assertNotEqual(mpd["category"], "TELEMETRY_BG_CRASH")
            self.assertIn("-66681", mpd["remediation_hint"])

            self.assertEqual(by_proc_pid[("analyticsd", 112)]["category"], "TELEMETRY_BG_CRASH")
            self.assertEqual(by_proc_pid[("audioanalyticsd", 113)]["category"], "TELEMETRY_BG_CRASH")

            # Standalone audiomxd / mediaplaybackd .ips crash MUST still fail --fail-on-crash (rc=1)
            for core_proc in ("audiomxd", "mediaplaybackd"):
                ips_p = td_p / f"{core_proc}.ips"
                ips_p.write_text(
                    json.dumps({"app_name": core_proc, "bug_type": "309", "timestamp": "2026-12-18 10:00:00"})
                    + "\n"
                    + json.dumps({
                        "procName": core_proc,
                        "pid": 901,
                        "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV"},
                        "threads": [{"frames": []}],
                    })
                    + "\n",
                    encoding="utf-8",
                )
                r_core = self._run_triage([str(ips_p), "--fail-on-crash", "--quiet"])
                self.assertEqual(r_core.returncode, 1, (core_proc, r_core.stderr))

    def test_truncated_malformed_ips_and_deterministic_ordering(self) -> None:
        """Truncated/corrupt .ips files never crash or silently vanish; equal-mtime directories sort deterministically."""
        with tempfile.TemporaryDirectory(prefix="zizhan-triage-ips-edge-") as td:
            td_p = Path(td)
            scan_dir = td_p / "scan"
            scan_dir.mkdir()

            # 1. Truncated .ips v2 body mid-write (valid header + partial body with procName/pid/signal)
            trunc_p = scan_dir / "a_trunc_mediaremote.ips"
            trunc_p.write_text(
                '{"app_name":"MediaRemoteUI","bug_type":"309","timestamp":"2026-12-18 10:01:00"}\n'
                '{"procName":"MediaRemoteUI","pid":512,"exception":{"type":"EXC_CRASH","signal":"SIGABRT","subtype":"MPSImageGaussianBlur',
                encoding="utf-8",
            )

            # 2. Header-only .ips for audiomxd
            hdr_only_p = scan_dir / "b_hdr_only_audiomxd.ips"
            hdr_only_p.write_text(
                '{"app_name":"audiomxd","bug_type":"309","timestamp":"2026-12-18 10:02:00"}\n',
                encoding="utf-8",
            )

            # 3. Valid Jetsam 298 .ips with overflow rpages + non-string name + NUL bytes
            overflow_p = scan_dir / "c_overflow_jetsam.ips"
            overflow_p.write_text(
                '\x00{"app_name":"Maps","bug_type":"298","timestamp":"2026-12-18 10:03:00"}\n'
                '{"memoryStatus":{"pageSize":16384},"processes":[{"name":{"bad":1},"pid":777,"rpages":'
                + ("9" * 400)
                + ',"reason":"per-process-limit"}]}\x00\n',
                encoding="utf-8",
            )

            # 4. Completely corrupt .ips (broken header JSON) -> must warn without crashing
            corrupt_p = scan_dir / "d_corrupt.ips"
            corrupt_p.write_text('{"app_name": "Broken', encoding="utf-8")

            # Force identical mtime_ns on all 4 files to test deterministic path tie-breaker
            same_ns = 1_766_000_000_000_000_000
            for fp in (trunc_p, hdr_only_p, overflow_p, corrupt_p):
                os.utime(fp, ns=(same_ns, same_ns))

            out1 = td_p / "out1.json"
            out2 = td_p / "out2.json"
            r1 = self._run_triage([str(scan_dir), "--json", str(out1), "--fail-on-crash", "--quiet"])
            r2 = self._run_triage([str(scan_dir), "--json", str(out2), "--fail-on-crash", "--quiet"])
            self.assertEqual(r1.returncode, 1, r1.stderr)
            self.assertEqual(r2.returncode, 1, r2.stderr)

            raw1 = out1.read_text(encoding="utf-8")
            raw2 = out2.read_text(encoding="utf-8")
            self.assertEqual(raw1, raw2)

            doc = json.loads(raw1)
            self.assertEqual(doc["crash_count"], 3, doc)
            self.assertEqual(doc["blocking_crash_count"], 3, doc)
            self.assertEqual(
                [c["source_file"] for c in doc["crashes"]],
                ["a_trunc_mediaremote.ips", "b_hdr_only_audiomxd.ips", "c_overflow_jetsam.ips"],
            )
            self.assertEqual(doc["crashes"][0]["source_kind"], "ips_truncated")
            self.assertEqual(doc["crashes"][0]["process"], "MediaRemoteUI")
            self.assertEqual(doc["crashes"][0]["pid"], 512)
            self.assertEqual(doc["crashes"][1]["source_kind"], "ips_truncated")
            self.assertEqual(doc["crashes"][1]["process"], "audiomxd")
            self.assertEqual(doc["crashes"][1]["triage_family"], "AudioBT")
            self.assertEqual(doc["crashes"][2]["category"], "JETSAM_OOM")
            self.assertIsNone(doc["crashes"][2]["footprint_mib"])
            self.assertEqual(list(doc["categories_summary"].keys()), sorted(doc["categories_summary"].keys()))
            self.assertEqual(list(doc["families_summary"].keys()), sorted(doc["families_summary"].keys()))
            self.assertTrue(any("MALFORMED_IPS_WARNING" in w and "d_corrupt.ips" in w for w in doc["warnings"]), doc["warnings"])


if __name__ == "__main__":
    unittest.main()
