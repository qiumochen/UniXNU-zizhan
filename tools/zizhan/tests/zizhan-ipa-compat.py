#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic host unit tests for tools/zizhan/mac/zizhan-ipa-compat.py."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import plistlib
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import zipfile
import zlib

REPO = Path(__file__).resolve().parents[3]
COMPAT = REPO / "tools/zizhan/mac/zizhan-ipa-compat.py"


def build_test_png(width: int = 32, height: int = 32, black: bool = False) -> bytes:
    """Synthesize a valid CRC-checked RGB8 PNG (either multi-colour gradient or solid black)."""
    def chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return struct.pack(">I4s", len(payload), ctype) + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter 0 (None)
        for x in range(width):
            if black:
                raw.extend((0, 0, 0))
            else:
                raw.extend(((x * 7 + 20) & 0xFF, (y * 7 + 30) & 0xFF, ((x + y) * 5 + 40) & 0xFF))
    idat = zlib.compress(bytes(raw))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def build_macho_arm64(
    *,
    cryptid: int = 0,
    signed_page_shift: int | None = 14,
    tight_header: bool = False,
    armv7_32bit: bool = False,
    dylibs: list[str] | None = None,
    entitlements: dict[str, object] | None = None,
    cd_ident: str | None = None,
    sdk_version: tuple[int, int, int] | None = None,
    platform: int = 2,
    with_linkedit: bool = False,
) -> bytes:
    """Synthesize a minimal Mach-O binary for IPA static & runtime compatibility testing."""
    if armv7_32bit:
        buf32 = bytearray(0x400)
        struct.pack_into("<IIIIIII", buf32, 0, 0xFEEDFACE, 12, 9, 2, 0, 0, 0)
        return bytes(buf32)

    cmds = bytearray()
    ncmds = 0

    # 1. LC_SEGMENT_64 (__TEXT + 1 __text section = 152 B)
    seg = bytearray(152)
    struct.pack_into("<II", seg, 0, 0x19, 152)
    seg[8:14] = b"__TEXT"
    struct.pack_into("<QQQQII", seg, 24, 0x100000000, 0x4000, 0, 0x2000, 5, 5)
    struct.pack_into("<II", seg, 64, 1, 0)
    seg[72:78] = b"__text"
    seg[88:94] = b"__TEXT"
    # Placeholder sect_fileoff filled once sizeofcmds is known
    cmds.extend(seg)
    ncmds += 1

    # 1b. Optional LC_SEGMENT_64 (__LINKEDIT) for 4K ad-hoc re-signing tests (UAT-54)
    if with_linkedit:
        le = bytearray(72)
        struct.pack_into("<II", le, 0, 0x19, 72)
        le[8:18] = b"__LINKEDIT"
        struct.pack_into("<QQQQII", le, 24, 0x100004000, 0x4000, 0x1000, 0x1000, 1, 1)
        cmds.extend(le)
        ncmds += 1

    # 2. Optional LC_ENCRYPTION_INFO_64 (0x2c, 24 B)
    if cryptid != 0:
        cmds.extend(struct.pack("<IIIIII", 0x2C, 24, 0x800, 0x800, cryptid, 0))
        ncmds += 1

    # 2b. Optional LC_BUILD_VERSION (0x32, 24 B) for SDK version & platform checks (DU-293 / DU-562)
    if sdk_version is not None or platform != 2:
        sv = sdk_version or (18, 0, 0)
        sdk_u32 = ((sv[0] & 0xFFFF) << 16) | ((sv[1] & 0xFF) << 8) | (sv[2] & 0xFF)
        minos_u32 = (16 << 16)
        cmds.extend(struct.pack("<IIIIII", 0x32, 24, platform, minos_u32, sdk_u32, 0))
        ncmds += 1

    # 3. LC_LOAD_DYLIB entries
    for dp in dylibs or []:
        raw_p = dp.encode("utf-8") + b"\x00"
        cmd_len = (24 + len(raw_p) + 7) & ~7
        dl_cmd = bytearray(cmd_len)
        struct.pack_into("<IIIIII", dl_cmd, 0, 0x0C, cmd_len, 24, 2, 0x10000, 0x10000)
        dl_cmd[24 : 24 + len(raw_p)] = raw_p
        cmds.extend(dl_cmd)
        ncmds += 1

    # 4. Optional LC_CODE_SIGNATURE (0x1d, 16 B) + SuperBlob at 0x1800
    cs_blob = b""
    cs_off = 0x1800
    if signed_page_shift is not None:
        ident_b = (cd_ident.encode("utf-8") + b"\x00") if cd_ident else b""
        cd = bytearray(44 + len(ident_b))
        struct.pack_into(">II", cd, 0, 0xFADE0C02, len(cd))
        if ident_b:
            struct.pack_into(">I", cd, 20, 44)
            cd[44 : 44 + len(ident_b)] = ident_b
        cd[36] = signed_page_shift
        cd[39] = signed_page_shift
        blobs: list[tuple[int, bytes]] = [(0, bytes(cd))]
        if entitlements:
            ent_xml = plistlib.dumps(entitlements, fmt=plistlib.FMT_XML)
            ent_b = struct.pack(">II", 0xFADE7171, 8 + len(ent_xml)) + ent_xml
            blobs.append((5, ent_b))
        idx_area_len = 12 + 8 * len(blobs)
        cur_off = idx_area_len
        sb_hdr = bytearray(struct.pack(">III", 0xFADE0CC0, 0, len(blobs)))
        sb_body = bytearray()
        for b_type, b_bytes in blobs:
            sb_hdr.extend(struct.pack(">II", b_type, cur_off))
            sb_body.extend(b_bytes)
            cur_off += len(b_bytes)
        cs_blob = bytes(sb_hdr) + bytes(sb_body)
        cs_blob = cs_blob[:4] + struct.pack(">I", len(cs_blob)) + cs_blob[8:]
        cmds.extend(struct.pack("<IIII", 0x1D, 16, cs_off, len(cs_blob)))
        ncmds += 1

    hdr_end = 32 + len(cmds)
    sect_fileoff = (hdr_end + 4) if tight_header else 0x800
    struct.pack_into("<QQIIIIIIII", cmds, 104, 0x100000000 + sect_fileoff, 0x100, sect_fileoff, 2, 0, 0, 0x80000400, 0, 0, 0)

    total_size = max(0x2000, cs_off + len(cs_blob))
    out = bytearray(total_size)
    struct.pack_into("<IIIIIIII", out, 0, 0xFEEDFACF, 0x0100000C, 0, 2, ncmds, len(cmds), 0x85, 0)
    out[32:hdr_end] = cmds
    if cs_blob:
        out[cs_off : cs_off + len(cs_blob)] = cs_blob
    return bytes(out)


def write_synthetic_ipa(
    path: Path,
    *,
    app_name: str = "SynthApp",
    bundle_id: str = "com.example.synthapp",
    min_os: str = "16.0",
    version: str = "1.2.0",
    main_bin: bytes | None = None,
    extra_entries: list[tuple[str, bytes, int | None]] | None = None,
) -> Path:
    info = {
        "CFBundleIdentifier": bundle_id,
        "CFBundleExecutable": app_name,
        "CFBundleShortVersionString": version,
        "CFBundleVersion": "42",
        "MinimumOSVersion": min_os,
        "UIDeviceFamily": [1, 2],
    }
    if main_bin is None:
        main_bin = build_macho_arm64(
            dylibs=[
                "/System/Library/Frameworks/UIKit.framework/UIKit",
                "/System/Library/Frameworks/Metal.framework/Metal",
                "/System/Library/Frameworks/VideoToolbox.framework/VideoToolbox",
            ],
            entitlements={"application-identifier": f"TEAMID.{bundle_id}"},
        )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"Payload/{app_name}.app/Info.plist", plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
        zf.writestr(f"Payload/{app_name}.app/{app_name}", main_bin)
        for name, data, ext_attr in extra_entries or []:
            zi = zipfile.ZipInfo(name)
            if ext_attr is not None:
                zi.external_attr = ext_attr
            zf.writestr(zi, data)
    return path


class _MockPhoneRig:
    """Loopback mock of `:8088` (`ZizhanInstaller`) + `:8089` (`zizhand`)."""

    def __init__(self, token: str):
        self.token = token
        self.scenario = "pass"  # "pass" | "vt_crash" | "black_screen" | "dyld_crash" | "jetsam"
        self.uploaded_bytes = 0
        self.sampled_procs: list[str] = []
        self._klog = bytearray(b"Darwin Kernel Version 24.6.0: boot\n")
        self._lock = threading.Lock()

    def append_klog(self, line: str) -> None:
        with self._lock:
            self._klog.extend((line + "\n").encode("utf-8"))

    def klog_slice(self, since: int, max_b: int) -> tuple[bytes, int]:
        with self._lock:
            tot = len(self._klog)
            return bytes(self._klog[since : since + max_b]), tot


def _make_installer_handler(rig: _MockPhoneRig):
    class InstHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def do_PUT(self) -> None:
            clen = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(clen)
            rig.uploaded_bytes = len(body)
            rig.append_klog(
                "ZIZHAN_IPA_INSTALLER: INSTALL ipa=synth.ipa bundle=com.example.synthapp page_bytes=4096 ok=1 err=none"
            )
            resp = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    return InstHandler


def _make_debugd_handler(rig: _MockPhoneRig):
    class DbgHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, object]) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/status":
                _, tot = rig.klog_slice(0, 0)
                self._send_json(200, {"uptime_ms": 50000, "autoreset_rem_s": 300, "klog_total_bytes": tot, "pmsg_bytes": 0, "batt_soc_pct": 85})
                return
            if parsed.path == "/api/klog":
                since = max(0, int((qs.get("since") or ["0"])[0]))
                max_b = max(1, int((qs.get("max") or ["65536"])[0]))
                chunk, tot = rig.klog_slice(since, max_b)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("X-Zizhan-Total-Seq", str(tot))
                self.send_header("X-Zizhan-Start-Seq", str(since))
                self.send_header("X-Zizhan-Next-Seq", str(since + len(chunk)))
                self.send_header("X-Zizhan-Dropped", "0")
                self.end_headers()
                self.wfile.write(chunk)
                return
            if parsed.path == "/api/screenshot":
                png = build_test_png(32, 32, black=(rig.scenario == "black_screen"))
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png)))
                self.end_headers()
                self.wfile.write(png)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/api/open":
                tgt = (qs.get("target") or [""])[0]
                if tgt.startswith("bundle:com.example."):
                    rig.append_klog(f"Pong UI18: open-bundle {tgt[7:]} returned=1")
                    if rig.scenario == "vt_crash":
                        rig.append_klog(
                            "Pong UI crash: SynthApp[610] abort ns=7 code=0x1 pc=0x198000100 lr=0x198000100 sp=0x16fdff000 cache_slide=0x0 why=VideoToolbox decode session fatal"
                        )
                    elif rig.scenario == "dyld_crash":
                        rig.append_klog("SynthApp[611]: dyld[611]: Symbol not found: _PrivateIOSOnlySymbol")
                    elif rig.scenario == "jetsam":
                        rig.append_klog("memorystatus: killing_specific_process pid 612 [SynthApp] JETSAM_REASON_MEMORY_PERPROCESSLIMIT")
                self._send_json(200, {"dispatched": 1})
                return
            if parsed.path == "/api/sample":
                proc = (qs.get("proc") or [""])[0]
                rig.sampled_procs.append(proc)
                self._send_json(200, {"op_result": 3})
                return
            if parsed.path in ("/api/keepalive", "/api/input"):
                self._send_json(200, {"ok": 1, "autoreset_rem_s": 600})
                return
            self.send_response(404)
            self.end_headers()

    return DbgHandler


class IpaCompatHostTests(unittest.TestCase):
    def _run_compat(self, args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("ZIZHAN_IPA_DIR", None)
        env.pop("ZIZHAN_HOST", None)
        env.pop("ZIZHAN_DSC_DIR", None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, str(COMPAT), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )

    def test_static_preflight_all_8_synthetic_ipas(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-pf-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()

            # 1. Valid 16K signed arm64 + nested dylib + non-Mach-O resource .bundle
            write_synthetic_ipa(
                ipa_dir / "01_valid.ipa",
                extra_entries=[
                    ("Payload/SynthApp.app/Frameworks/Helper.dylib", build_macho_arm64(dylibs=["/System/Library/Frameworks/CoreMotion.framework/CoreMotion"]), None),
                    ("Payload/SynthApp.app/PlugIns/Theme.bundle/Theme", b"plain-resource-bytes-not-macho", None),
                ],
            )
            # 2. Main binary encrypted (cryptid=1)
            write_synthetic_ipa(ipa_dir / "02_enc_main.ipa", main_bin=build_macho_arm64(cryptid=1))
            # 3. Main decrypted, nested dylib encrypted (cryptid=1)
            write_synthetic_ipa(
                ipa_dir / "03_enc_nested.ipa",
                extra_entries=[("Payload/SynthApp.app/Frameworks/PaySDK.dylib", build_macho_arm64(cryptid=1), None)],
            )
            # 4. 32-bit armv7 only
            write_synthetic_ipa(ipa_dir / "04_armv7.ipa", main_bin=build_macho_arm64(armv7_32bit=True))
            # 5. MinimumOSVersion > 18.7.10
            write_synthetic_ipa(ipa_dir / "05_minos19.ipa", min_os="19.0")
            # 6. ZIP path traversal
            write_synthetic_ipa(
                ipa_dir / "06_traversal.ipa",
                extra_entries=[("Payload/../../evil.txt", b"bad", None)],
            )
            # 7. ZIP symlink (S_IFLNK = 0o120000)
            write_synthetic_ipa(
                ipa_dir / "07_symlink.ipa",
                extra_entries=[("Payload/SynthApp.app/link", b"/etc/hosts", 0o120777 << 16)],
            )
            # 8. Unsigned Mach-O with tight header (< 16 B pad)
            write_synthetic_ipa(
                ipa_dir / "08_tight_pad.ipa",
                main_bin=build_macho_arm64(signed_page_shift=None, tight_header=True),
            )

            pf_json = work_dir / "preflight.json"
            res = self._run_compat(
                ["preflight", "--work-dir", str(work_dir), "--out", str(pf_json), "--quiet"],
                env_extra={"ZIZHAN_IPA_DIR": str(ipa_dir)},
            )
            self.assertEqual(res.returncode, 1)  # Rejected items present -> non-zero exit
            doc = json.loads(pf_json.read_text(encoding="utf-8"))
            by_name = {it["ipa_name"]: it for it in doc["items"]}

            v1 = by_name["01_valid.ipa"]
            self.assertEqual(v1["static_status"], "READY_FOR_DEVICE")
            self.assertEqual(v1["code_sig_page_bytes"], 16384)
            self.assertIn("Metal", v1["engine_tags"])
            self.assertIn("WARN_COREMOTION", v1["warnings"])

            self.assertEqual(by_name["02_enc_main.ipa"]["verdict_code"], "FAIL_ENCRYPTED_IPA")
            self.assertEqual(by_name["03_enc_nested.ipa"]["verdict_code"], "FAIL_ENCRYPTED_IPA")
            self.assertIn("Frameworks/PaySDK.dylib", by_name["03_enc_nested.ipa"]["encrypted_binaries"])
            self.assertEqual(by_name["04_armv7.ipa"]["verdict_code"], "FAIL_ARCH_OR_MIN_OS")
            self.assertEqual(by_name["05_minos19.ipa"]["verdict_code"], "FAIL_ARCH_OR_MIN_OS")
            self.assertEqual(by_name["06_traversal.ipa"]["verdict_code"], "FAIL_ARCH_OR_MIN_OS")
            self.assertIn("ZIP_PATH_TRAVERSAL", by_name["06_traversal.ipa"]["reject_reason"])
            self.assertEqual(by_name["07_symlink.ipa"]["verdict_code"], "FAIL_ARCH_OR_MIN_OS")
            self.assertIn("ZIP_SYMLINK_FORBIDDEN", by_name["07_symlink.ipa"]["reject_reason"])
            self.assertEqual(by_name["08_tight_pad.ipa"]["verdict_code"], "FAIL_CODESIGN_PADDING")

    def test_live_sandbox_matrix_evolution_and_repo_guard(self) -> None:
        tok = "compat_mock_token_123456"
        rig = _MockPhoneRig(tok)
        inst_srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_installer_handler(rig))
        dbg_srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_debugd_handler(rig))
        inst_port = inst_srv.server_address[1]
        dbg_port = dbg_srv.server_address[1]
        threading.Thread(target=inst_srv.serve_forever, daemon=True).start()
        threading.Thread(target=dbg_srv.serve_forever, daemon=True).start()

        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-ipa-live-") as td:
                td_p = Path(td)
                work_dir = td_p / "work"
                ipa_p = write_synthetic_ipa(td_p / "SynthApp.ipa")
                tok_f = td_p / "tok"
                tok_f.write_text(tok, encoding="utf-8")

                # Add mock DSC VideoToolbox entry so VT crash maps to VIDEOTOOLBOX_MEDIA -> FAIL_MEDIA_CAMERA_SENSOR
                dsc_dir = td_p / "dsc"
                dsc_dir.mkdir()
                (dsc_dir / ".dscsym-index.json").write_text(
                    json.dumps([[0x198000000, 0x198010000, "System/Library/Frameworks/VideoToolbox.framework/VideoToolbox"]]),
                    encoding="utf-8",
                )

                common = [
                    "run",
                    "--ipa",
                    str(ipa_p),
                    "--work-dir",
                    str(work_dir),
                    "--host",
                    "127.0.0.1",
                    "--installer-port",
                    str(inst_port),
                    "--debugd-port",
                    str(dbg_port),
                    "--token-file",
                    str(tok_f),
                    "--survive-seconds",
                    "0.2",
                    "--install-timeout",
                    "2.0",
                    "--poll-interval",
                    "0.04",
                    "--dsc-dir",
                    str(dsc_dir),
                    "--quiet",
                ]

                # Run 1: VideoToolbox crash -> FAIL_MEDIA_CAMERA_SENSOR (NEW)
                rig.scenario = "vt_crash"
                r1 = self._run_compat([*common, "--run-id", "r1-base", "--git-sha", "sha1111"])
                self.assertEqual(r1.returncode, 1)
                self.assertEqual(rig.uploaded_bytes, ipa_p.stat().st_size)

                mat1 = json.loads((work_dir / "compat-matrix.json").read_text(encoding="utf-8"))
                app_entry = next(iter(mat1["apps"].values()))
                self.assertEqual(app_entry["latest_verdict"], "FAIL_MEDIA_CAMERA_SENSOR")
                self.assertEqual(app_entry["delta_vs_prev"], "NEW")

                # Run 2: Healthy survival + rendered gradient PNG + scripted multi-step UI -> PASS_ALIVE_RENDERED (FIXED!)
                rig.scenario = "pass"
                ui_steps_p = td_p / "ui-steps.json"
                ui_steps_p.write_text(
                    json.dumps(
                        [
                            {"op": "tap", "panel": "inner", "x": 540, "y": 480, "ms": 50},
                            {"op": "swipe", "panel": "inner", "x0": 540, "y0": 800, "x1": 540, "y1": 300, "ms": 120, "steps": 6},
                            {"op": "shot", "label": "after-scroll"},
                        ]
                    ),
                    encoding="utf-8",
                )
                r2 = self._run_compat([*common, "--run-id", "r2-vpu", "--git-sha", "sha2222", "--ui-steps", str(ui_steps_p)])
                self.assertEqual(r2.returncode, 0, r2.stderr)
                r2_dir = work_dir / "runs/r2-vpu-SynthApp"
                r2_res = json.loads((r2_dir / "result.json").read_text(encoding="utf-8"))
                self.assertEqual(r2_res["ui_steps_executed"], 3)
                self.assertEqual(r2_res["ui_steps_ok"], 3)
                self.assertTrue((r2_dir / "ui-03-after-scroll.png").is_file())
                mat2 = json.loads((work_dir / "compat-matrix.json").read_text(encoding="utf-8"))
                app_entry2 = next(iter(mat2["apps"].values()))
                self.assertEqual(app_entry2["latest_verdict"], "PASS_ALIVE_RENDERED")
                self.assertEqual(app_entry2["delta_vs_prev"], "FIXED")

                # Run 3: Solid black PNG -> triggers /api/sample + WARN_BLACK_OR_FROZEN (REGRESSED!)
                rig.scenario = "black_screen"
                r3 = self._run_compat([*common, "--run-id", "r3-black", "--git-sha", "sha3333"])
                self.assertEqual(r3.returncode, 1)
                self.assertIn("SynthApp", rig.sampled_procs)
                mat3 = json.loads((work_dir / "compat-matrix.json").read_text(encoding="utf-8"))
                app_entry3 = next(iter(mat3["apps"].values()))
                self.assertEqual(app_entry3["latest_verdict"], "WARN_BLACK_OR_FROZEN")
                self.assertEqual(app_entry3["delta_vs_prev"], "REGRESSED")

                # Run 4: dyld missing symbol & Jetsam OOM attribution
                rig.scenario = "dyld_crash"
                self._run_compat([*common, "--run-id", "r4-dyld", "--git-sha", "sha4444"])
                mat4 = json.loads((work_dir / "compat-matrix.json").read_text(encoding="utf-8"))
                self.assertEqual(next(iter(mat4["apps"].values()))["latest_verdict"], "FAIL_DYLD_PRIVATE_SYMBOL")

                rig.scenario = "jetsam"
                self._run_compat([*common, "--run-id", "r5-jet", "--git-sha", "sha5555"])
                mat5 = json.loads((work_dir / "compat-matrix.json").read_text(encoding="utf-8"))
                self.assertEqual(next(iter(mat5["apps"].values()))["latest_verdict"], "FAIL_JETSAM_OOM")

                # Anonymized matrix export
                anon_md = td_p / "anon.md"
                r_anon = self._run_compat(
                    ["matrix", "--work-dir", str(work_dir), "--anonymize-export", str(anon_md), "--quiet"]
                )
                self.assertEqual(r_anon.returncode, 0)
                anon_txt = anon_md.read_text(encoding="utf-8")
                self.assertIn("APP-001", anon_txt)
                self.assertNotIn("com.example.synthapp", anon_txt)

                # Repo-write guard enforcement
                bad_work = REPO / "out-bad-ipa-compat"
                r_guard = self._run_compat(["preflight", "--ipa", str(ipa_p), "--work-dir", str(bad_work), "--quiet"])
                self.assertNotEqual(r_guard.returncode, 0)
                self.assertIn("SECURITY_ERROR", r_guard.stderr)
                self.assertFalse(bad_work.exists())
        finally:
            inst_srv.shutdown()
            inst_srv.server_close()
            dbg_srv.shutdown()
            dbg_srv.server_close()

    def test_arp_oui_candidate_discovery(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("zizhan_ipa_compat", COMPAT)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sample_arp = "\n".join(
            [
                "? (10.0.0.1) at aa:bb:cc:dd:ee:ff on en0 ifscope [ethernet]",
                "? (10.0.0.21) at 0:3:7f:12:34:56 on en0 ifscope [ethernet]",
                "? (10.0.0.25) at 00:03:7f:12:34:56 on en0 ifscope [ethernet]",
                "? (10.0.0.29) at 2:3:7f:9a:bc:de on en0 ifscope [ethernet]",
                "? (10.0.0.31) at 02:03:7f:9a:bc:df on en0 ifscope [ethernet]",
                "? (8.8.8.8) at 0:3:7f:aa:bb:cc on en0 ifscope [ethernet]",
            ]
        )
        cands = mod.parse_arp_oui_candidates(sample_arp)
        self.assertEqual(cands, ["10.0.0.31", "10.0.0.29", "10.0.0.25", "10.0.0.21"])

    def test_du187_graded_preflight_flutter_priv_injected_cd_ident(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()

            # 1. Pure native A-grade IPA
            write_synthetic_ipa(ipa_dir / "01-native.ipa", app_name="NativeApp", bundle_id="com.example.native")

            # 2. High-risk C-grade IPA: Flutter.framework + unweakened libzds.dylib
            flut_bin = build_macho_arm64(
                dylibs=[
                    "@rpath/Flutter.framework/Flutter",
                    "@executable_path/Frameworks/libzds.dylib",
                ],
                cd_ident="com.example.flut",
            )
            write_synthetic_ipa(
                ipa_dir / "02-flutter.ipa",
                app_name="FlutApp",
                bundle_id="com.example.flut",
                main_bin=flut_bin,
                extra_entries=[("Payload/FlutApp.app/Frameworks/Flutter.framework/Info.plist", b"{}", None)],
            )

            # 3. Warning B-grade IPA: private entitlement + .appex cd_ident mismatch
            priv_main = build_macho_arm64(
                entitlements={"application-identifier": "TEAM.com.example.priv", "com.apple.private.tcc.allow": ["kTCCServiceCamera"]},
                cd_ident="com.example.priv",
            )
            ext_info = plistlib.dumps(
                {"CFBundleIdentifier": "com.example.priv.widget", "CFBundleExecutable": "WidgetExt"},
                fmt=plistlib.FMT_BINARY,
            )
            ext_bin = build_macho_arm64(cd_ident="wrong.stale.widget.id")
            write_synthetic_ipa(
                ipa_dir / "03-priv-ext.ipa",
                app_name="PrivApp",
                bundle_id="com.example.priv",
                main_bin=priv_main,
                extra_entries=[
                    ("Payload/PrivApp.app/PlugIns/WidgetExt.appex/Info.plist", ext_info, None),
                    ("Payload/PrivApp.app/PlugIns/WidgetExt.appex/WidgetExt", ext_bin, None),
                ],
            )

            out_json = work_dir / "pf.json"
            r = self._run_compat(["preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir), "--out", str(out_json), "--report-zh"])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("IPA 静态兼容性分级预检报告", r.stdout)
            self.assertIn("A 级", r.stdout)
            self.assertIn("B 级", r.stdout)
            self.assertIn("C 级", r.stdout)

            doc = json.loads(out_json.read_text(encoding="utf-8"))
            by_name = {it["ipa_name"]: it for it in doc["items"]}
            self.assertEqual(by_name["01-native.ipa"]["compat_grade"], "A_NATIVE_READY")
            self.assertFalse(by_name["01-native.ipa"]["flutter_impeller"])

            fl = by_name["02-flutter.ipa"]
            self.assertEqual(fl["compat_grade"], "C_HIGH_RISK")
            self.assertTrue(fl["flutter_impeller"])
            self.assertIn("WARN_FLUTTER_IMPELLER", fl["warnings"])
            self.assertIn("libzds.dylib", fl["unweakened_injected_dylibs"])
            self.assertIn("WARN_UNWEAKENED_INJECTED_DYLIB:libzds.dylib", fl["warnings"])

            pr = by_name["03-priv-ext.ipa"]
            self.assertEqual(pr["compat_grade"], "B_READY_WITH_WARNINGS")
            self.assertIn("com.apple.private.tcc.allow", pr["private_entitlements"])
            self.assertEqual(len(pr["cd_ident_mismatches"]), 1)
            self.assertEqual(pr["cd_ident_mismatches"][0]["cd_ident"], "wrong.stale.widget.id")
            self.assertEqual(pr["cd_ident_mismatches"][0]["bundle_id"], "com.example.priv.widget")

    def test_du246_batch_dir_recursive_markdown_and_grade_counts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du246-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            broot = td_p / "batches"
            (broot / "sub1").mkdir(parents=True)
            (broot / "sub2").mkdir(parents=True)
            write_synthetic_ipa(broot / "sub1/a1.ipa", app_name="AppOne", bundle_id="com.example.one")
            write_synthetic_ipa(broot / "sub2/a2.ipa", app_name="AppTwo", bundle_id="com.example.two")
            out_json = work_dir / "batch.json"
            out_md = work_dir / "batch.md"
            r = self._run_compat([
                "preflight", "--batch-dir", str(broot), "--work-dir", str(work_dir),
                "--out", str(out_json), "--export-md", str(out_md), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(doc["count"], 2)
            self.assertEqual(doc["grade_counts"]["A_NATIVE_READY"], 2)
            md = out_md.read_text(encoding="utf-8")
            self.assertIn("a1.ipa", md)
            self.assertIn("a2.ipa", md)
            self.assertIn("IPA 静态兼容性分级预检报告", md)

    def test_du274_tipa_support_frameworks_share_and_missing_rpath(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du274-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            bdir = td_p / "tipas"
            bdir.mkdir()
            # .tipa package linking a missing @rpath/libswiftCoreMedia.dylib (SameBoy signature) + bundled Frameworks payload
            mbin = build_macho_arm64(
                dylibs=[
                    "/System/Library/Frameworks/UIKit.framework/UIKit",
                    "@rpath/libswiftCoreMedia.dylib",
                ],
                entitlements={"application-identifier": "TEAM.com.example.tipa"},
            )
            write_synthetic_ipa(
                bdir / "Tool.tipa",
                app_name="Tool",
                bundle_id="com.example.tipa",
                main_bin=mbin,
                extra_entries=[
                    ("Payload/Tool.app/Frameworks/Helper.framework/Helper", b"\x00" * 4096, None),
                ],
            )
            out_json = work_dir / "tipa.json"
            r = self._run_compat([
                "preflight", "--batch-dir", str(bdir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(doc["count"], 1)
            it = doc["items"][0]
            self.assertEqual(it["ipa_name"], "Tool.tipa")
            self.assertEqual(it["frameworks_bytes"], 4096)
            self.assertGreater(it["frameworks_share_pct"], 0.0)
            self.assertIn("libswiftCoreMedia.dylib", it["missing_rpath_dylibs"])
            self.assertIn("WARN_MISSING_RPATH_DYLIB:libswiftCoreMedia.dylib", it["warnings"])

    def test_du293_high_sdk_empty_frameworks_warning(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du293-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()
            # 1. High SDK (27.1.0) with empty Frameworks/ -> emits WARN_HIGH_SDK_NO_FRAMEWORKS:27.1.0
            hi_bin = build_macho_arm64(sdk_version=(27, 1, 0), cd_ident="com.example.hisdk")
            write_synthetic_ipa(ipa_dir / "hisdk.ipa", app_name="HiSdk", bundle_id="com.example.hisdk", main_bin=hi_bin)
            # 2. High SDK (27.1.0) WITH bundled Frameworks/ -> no empty-frameworks warning
            write_synthetic_ipa(
                ipa_dir / "hisdk_fw.ipa",
                app_name="HiSdkFw",
                bundle_id="com.example.hisdkfw",
                main_bin=build_macho_arm64(sdk_version=(27, 1, 0), cd_ident="com.example.hisdkfw"),
                extra_entries=[("Payload/HiSdkFw.app/Frameworks/Compat.dylib", b"\x00" * 512, None)],
            )
            # 3. Normal iOS 18.2.0 SDK with empty Frameworks/ -> A-grade clean
            write_synthetic_ipa(
                ipa_dir / "ios18.ipa",
                app_name="Ios18",
                bundle_id="com.example.ios18",
                main_bin=build_macho_arm64(sdk_version=(18, 2, 0), cd_ident="com.example.ios18"),
            )
            out_json = work_dir / "sdk.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            by_name = {it["ipa_name"]: it for it in json.loads(out_json.read_text(encoding="utf-8"))["items"]}
            self.assertEqual(by_name["hisdk.ipa"]["sdk_version"], "27.1.0")
            self.assertIn("WARN_HIGH_SDK_NO_FRAMEWORKS:27.1.0", by_name["hisdk.ipa"]["warnings"])
            self.assertEqual(by_name["hisdk.ipa"]["compat_grade"], "B_READY_WITH_WARNINGS")
            self.assertEqual(by_name["hisdk_fw.ipa"]["sdk_version"], "27.1.0")
            self.assertNotIn("WARN_HIGH_SDK_NO_FRAMEWORKS:27.1.0", by_name["hisdk_fw.ipa"]["warnings"])
            self.assertEqual(by_name["ios18.ipa"]["sdk_version"], "18.2.0")
            self.assertEqual(by_name["ios18.ipa"]["compat_grade"], "A_NATIVE_READY")

    def test_du313_batch_dedup_and_sdk_distribution(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du313-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            bdir = td_p / "batch"
            bdir.mkdir()
            write_synthetic_ipa(
                bdir / "dup_v1.ipa",
                app_name="DupOne",
                bundle_id="com.example.dup",
                min_os="15.0",
                version="1.0.0",
                main_bin=build_macho_arm64(sdk_version=(17, 5, 0), cd_ident="com.example.dup"),
            )
            write_synthetic_ipa(
                bdir / "dup_v2.ipa",
                app_name="DupTwo",
                bundle_id="com.example.dup",
                min_os="16.0",
                version="2.0.0",
                main_bin=build_macho_arm64(sdk_version=(18, 2, 0), cd_ident="com.example.dup"),
            )
            write_synthetic_ipa(
                bdir / "uniq.ipa",
                app_name="Uniq",
                bundle_id="com.example.uniq",
                min_os="15.0",
                version="1.2.0",
                main_bin=build_macho_arm64(sdk_version=(18, 2, 0), cd_ident="com.example.uniq"),
            )
            out_json = work_dir / "batch.json"
            out_md = work_dir / "batch.md"
            r = self._run_compat([
                "preflight", "--batch-dir", str(bdir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--export-md", str(out_md), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            doc = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(doc["unique_bundle_ids"], 2)
            self.assertEqual(len(doc["duplicate_bundle_ids"]), 1)
            dup = doc["duplicate_bundle_ids"][0]
            self.assertEqual(dup["bundle_id"], "com.example.dup")
            self.assertTrue(dup["version_conflict"])
            self.assertEqual(dup["versions"], ["1.0.0 (42)", "2.0.0 (42)"])
            self.assertEqual(doc["sdk_distribution"], {"17.5.0": 1, "18.2.0": 2})
            self.assertEqual(doc["min_os_distribution"], {"15.0": 2, "16.0": 1})
            self.assertIn("Bundle ID 重复与版本冲突", out_md.read_text(encoding="utf-8"))

    def test_du356_nested_framework_cd_ident_and_unexpanded_macro(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du356-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()
            fw_plist = plistlib.dumps(
                {
                    "CFBundleIdentifier": "$(PRODUCT_BUNDLE_IDENTIFIER)",
                    "CFBundleExecutable": "SSZipArchive",
                }
            )
            fw_bin = build_macho_arm64(cd_ident="SSZipArchive.unsigned")
            fw2_plist = plistlib.dumps(
                {
                    "CFBundleIdentifier": "org.example.LibFoo",
                    "CFBundleExecutable": "LibFoo",
                }
            )
            fw2_bin = build_macho_arm64(cd_ident="arm64-apple")
            write_synthetic_ipa(
                ipa_dir / "nested_fw.ipa",
                app_name="NestedFw",
                bundle_id="com.example.nestedfw",
                main_bin=build_macho_arm64(cd_ident="com.example.nestedfw"),
                extra_entries=[
                    ("Payload/NestedFw.app/Frameworks/SSZipArchive.framework/Info.plist", fw_plist, None),
                    ("Payload/NestedFw.app/Frameworks/SSZipArchive.framework/SSZipArchive", fw_bin, None),
                    ("Payload/NestedFw.app/Frameworks/LibFoo.framework/Info.plist", fw2_plist, None),
                    ("Payload/NestedFw.app/Frameworks/LibFoo.framework/LibFoo", fw2_bin, None),
                ],
            )
            out_json = work_dir / "du356.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            item = json.loads(out_json.read_text(encoding="utf-8"))["items"][0]
            self.assertEqual(item["static_status"], "READY_FOR_DEVICE")
            self.assertEqual(item["compat_grade"], "B_READY_WITH_WARNINGS")
            self.assertIn("WARN_UNEXPANDED_XCODE_MACRO:Frameworks/SSZipArchive.framework/SSZipArchive", item["warnings"])
            self.assertIn("WARN_CD_IDENT_MISMATCH:Frameworks/LibFoo.framework/LibFoo", item["warnings"])
            self.assertEqual(len(item["unexpanded_macros"]), 1)
            self.assertGreaterEqual(len(item["cd_ident_mismatches"]), 2)

    def test_du381_brace_macro_and_executable_macro(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du381-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()
            fw_plist = plistlib.dumps(
                {
                    "CFBundleIdentifier": "${PRODUCT_BUNDLE_IDENTIFIER}",
                    "CFBundleExecutable": "$(EXECUTABLE_NAME)",
                }
            )
            fw_bin = build_macho_arm64(cd_ident="com.example.bracefw")
            write_synthetic_ipa(
                ipa_dir / "brace_macro.ipa",
                app_name="BraceApp",
                bundle_id="com.example.braceapp",
                main_bin=build_macho_arm64(cd_ident="com.example.braceapp"),
                extra_entries=[
                    ("Payload/BraceApp.app/Frameworks/BraceFw.framework/Info.plist", fw_plist, None),
                    ("Payload/BraceApp.app/Frameworks/BraceFw.framework/BraceFw", fw_bin, None),
                ],
            )
            out_json = work_dir / "du381.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            item = json.loads(out_json.read_text(encoding="utf-8"))["items"][0]
            self.assertIn("WARN_UNEXPANDED_XCODE_MACRO:Frameworks/BraceFw.framework/BraceFw", item["warnings"])
            fields = {m.get("field") for m in item["unexpanded_macros"]}
            self.assertEqual(fields, {"CFBundleExecutable", "CFBundleIdentifier"})

    def test_du426_jailbreak_tool_boundary_marker_detection(self) -> None:
        """DU-426: Flag KFD/MDC/TrollStore binary markers as advisory INFO without blocking install."""
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du426-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()
            jb_bin = build_macho_arm64(cd_ident="com.example.jbtool") + b"\x00grant_full_disk_access\x00/trollstorehelper\x00"
            write_synthetic_ipa(
                ipa_dir / "jb_tool.ipa",
                app_name="JbTool",
                bundle_id="com.example.jbtool",
                main_bin=jb_bin,
            )
            out_json = work_dir / "du426.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            item = json.loads(out_json.read_text(encoding="utf-8"))["items"][0]
            self.assertEqual(item["static_status"], "READY_FOR_DEVICE")
            self.assertIn("INFO_JAILBREAK_TOOL_BOUNDARY:MDC", item["warnings"])
            self.assertIn("INFO_JAILBREAK_TOOL_BOUNDARY:TrollStore", item["warnings"])

    def test_du434_xcode16_missing_debug_dylib_high_risk(self) -> None:
        """DU-434: Missing @rpath/<App>.debug.dylib (Xcode 16 ENABLE_DEBUG_DYLIB=YES) must grade C_HIGH_RISK."""
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du434-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()
            dbg_bin = build_macho_arm64(
                cd_ident="com.example.dbgapp",
                dylibs=["@rpath/DbgApp.debug.dylib"],
            )
            write_synthetic_ipa(
                ipa_dir / "dbg_app.ipa",
                app_name="DbgApp",
                bundle_id="com.example.dbgapp",
                main_bin=dbg_bin,
            )
            out_json = work_dir / "du434.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            item = json.loads(out_json.read_text(encoding="utf-8"))["items"][0]
            self.assertEqual(item["compat_grade"], "C_HIGH_RISK")
            self.assertIn("DbgApp.debug.dylib", item["missing_debug_dylibs"])
            self.assertIn("WARN_XCODE16_DEBUG_DYLIB:DbgApp.debug.dylib", item["warnings"])

    def test_du482_anti_tamper_mobileprovision_heuristic(self) -> None:
        """DU-482: Non-blocking INFO_ANTI_TAMPER_HEURISTIC for mobileprovision + signing check."""
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du482-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()
            at_bin = (
                build_macho_arm64(cd_ident="com.example.esignlike")
                + b"\x00embedded.mobileprovision\x00SignerIdentity\x00"
            )
            write_synthetic_ipa(
                ipa_dir / "at_app.ipa",
                app_name="AtApp",
                bundle_id="com.example.esignlike",
                main_bin=at_bin,
            )
            out_json = work_dir / "du482.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 0, r.stderr)
            item = json.loads(out_json.read_text(encoding="utf-8"))["items"][0]
            self.assertEqual(item["static_status"], "READY_FOR_DEVICE")
            self.assertIn("INFO_ANTI_TAMPER_HEURISTIC:mobileprovision_check", item["warnings"])

    def test_du562_non_ios_simulator_platform_and_missing_bundle_version(self) -> None:
        """DU-562: Reject arm64 IOSSIMULATOR Mach-O slices and warn when CFBundleVersion is missing."""
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-du562-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()
            # 1. arm64 iOS Simulator binary (platform=7) -> FAIL_ARCH_OR_MIN_OS
            sim_bin = build_macho_arm64(cd_ident="com.example.sim", platform=7)
            write_synthetic_ipa(
                ipa_dir / "sim_only.ipa",
                app_name="SimApp",
                bundle_id="com.example.sim",
                main_bin=sim_bin,
            )
            # 2. Native iOS IPA missing CFBundleVersion -> READY_FOR_DEVICE with WARN_MISSING_BUNDLE_VERSION
            nov_ipa = ipa_dir / "no_bver.ipa"
            with zipfile.ZipFile(nov_ipa, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(
                    "Payload/NoVer.app/Info.plist",
                    plistlib.dumps(
                        {
                            "CFBundleIdentifier": "com.example.nover",
                            "CFBundleExecutable": "NoVer",
                            "CFBundleShortVersionString": "1.0",
                            "MinimumOSVersion": "15.0",
                        },
                        fmt=plistlib.FMT_BINARY,
                    ),
                )
                zf.writestr("Payload/NoVer.app/NoVer", build_macho_arm64(cd_ident="com.example.nover"))

            out_json = work_dir / "du562.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            # preflight exits 1 when at least one IPA is REJECTED_STATIC (sim_only.ipa)
            self.assertEqual(r.returncode, 1, r.stderr)
            doc_du562 = json.loads(out_json.read_text(encoding="utf-8"))
            by_name = {it["ipa_name"]: it for it in doc_du562["items"]}
            sim = by_name["sim_only.ipa"]
            self.assertEqual(sim["static_status"], "REJECTED")
            self.assertEqual(sim["verdict_code"], "FAIL_ARCH_OR_MIN_OS")
            self.assertIn("NON_IOS_PLATFORM:IOSSIMULATOR", str(sim["reject_reason"]))

            nov = by_name["no_bver.ipa"]
            self.assertEqual(nov["static_status"], "READY_FOR_DEVICE")
            self.assertIn("WARN_MISSING_BUNDLE_VERSION", nov["warnings"])
            # DU-756: batch top_warnings and top_reject_reasons aggregation
            self.assertTrue(any(x["code"] == "WARN_MISSING_BUNDLE_VERSION" and x["count"] == 1 for x in doc_du562["top_warnings"]))
            self.assertTrue(any(x["code"] == "NON_IOS_PLATFORM" and x["count"] == 1 for x in doc_du562["top_reject_reasons"]))

    def _load_compat_mod(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("zizhan_ipa_compat_rq7", COMPAT)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    @staticmethod
    def _build_fat_macho(slices: list[tuple[int, int, bytes]], *, fat64: bool = False) -> bytes:
        """Build a valid Fat Mach-O from [(cputype, cpusubtype, slice_bytes), ...]."""
        nfat = len(slices)
        entry_sz = 32 if fat64 else 20
        hdr_end = 8 + nfat * entry_sz
        cur_off = (hdr_end + 0xFFF) & ~0xFFF
        header = bytearray(struct.pack(">II", 0xCAFEBABF if fat64 else 0xCAFEBABE, nfat))
        body = bytearray(cur_off - hdr_end)
        for cputype, cpusubtype, sl in slices:
            if fat64:
                header.extend(struct.pack(">IIQQII", cputype, cpusubtype, cur_off, len(sl), 12, 0))
            else:
                header.extend(struct.pack(">IIIII", cputype, cpusubtype, cur_off, len(sl), 12))
            body.extend(sl)
            cur_off += len(sl)
            pad = (-cur_off) & 0xFFF
            if pad:
                body.extend(b"\x00" * pad)
                cur_off += pad
        return bytes(header) + bytes(body)

    def test_rq7_corrupt_zip_bad_plist_and_path_traversal_guards(self) -> None:
        """RQ7: Corrupt/truncated ZIPs, missing/corrupt binary plists, and path traversal variants never crash batch preflight."""
        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-rq7-zip-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()

            # 1. Truncated / non-zip file
            (ipa_dir / "01_trunc.ipa").write_bytes(b"PK\x03\x04truncated-garbage")

            # 2. Valid ZIP container with corrupted deflate CRC/payload inside main binary
            bad_crc_ipa = ipa_dir / "02_bad_crc.ipa"
            write_synthetic_ipa(bad_crc_ipa, app_name="BadCrc", bundle_id="com.example.badcrc")
            raw_zip = bytearray(bad_crc_ipa.read_bytes())
            # Corrupt compressed data inside the archive (between local header and central dir)
            idx_cd = raw_zip.find(b"PK\x01\x02")
            self.assertGreater(idx_cd, 64)
            for pos in range(idx_cd - 24, idx_cd - 8):
                raw_zip[pos] ^= 0xFF
            bad_crc_ipa.write_bytes(bytes(raw_zip))

            # 3. Missing Payload/*.app/Info.plist
            with zipfile.ZipFile(ipa_dir / "03_no_plist.ipa", "w") as zf:
                zf.writestr("Payload/NoPlist.app/NoPlist", build_macho_arm64())

            # 4. Corrupt binary plist
            with zipfile.ZipFile(ipa_dir / "04_corrupt_bplist.ipa", "w") as zf:
                zf.writestr("Payload/BadPl.app/Info.plist", b"bplist00\xff\xff\x00broken")
                zf.writestr("Payload/BadPl.app/BadPl", build_macho_arm64())

            # 5. Non-string CFBundleExecutable (dict) & path-traversal CFBundleExecutable
            with zipfile.ZipFile(ipa_dir / "05_dict_exec.ipa", "w") as zf:
                zf.writestr(
                    "Payload/DictExec.app/Info.plist",
                    plistlib.dumps({"CFBundleIdentifier": "com.example.de", "CFBundleExecutable": {"bad": 1}}, fmt=plistlib.FMT_BINARY),
                )
            with zipfile.ZipFile(ipa_dir / "06_trav_exec.ipa", "w") as zf:
                zf.writestr(
                    "Payload/TravExec.app/Info.plist",
                    plistlib.dumps({"CFBundleIdentifier": "com.example.te", "CFBundleExecutable": "../../evil"}, fmt=plistlib.FMT_BINARY),
                )

            # 6. ZIP path traversal variants: backslash, drive letter, control char (DEL 0x7f)
            write_synthetic_ipa(ipa_dir / "07_backslash.ipa", extra_entries=[("Payload\\SynthApp.app\\x", b"x", None)])
            write_synthetic_ipa(ipa_dir / "08_drive.ipa", extra_entries=[("C:evil.txt", b"x", None)])
            write_synthetic_ipa(ipa_dir / "09_delchar.ipa", extra_entries=[("Payload/SynthApp.app/a\x7fb", b"x", None)])

            # 7. One valid IPA to ensure batch still completes cleanly alongside all broken ones
            write_synthetic_ipa(ipa_dir / "10_good.ipa", app_name="GoodApp", bundle_id="com.example.good")

            out_json = work_dir / "rq7_zip.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 1, r.stderr)
            doc = json.loads(out_json.read_text(encoding="utf-8"))
            by_name = {it["ipa_name"]: it for it in doc["items"]}
            self.assertEqual(len(by_name), 10)
            self.assertEqual(by_name["01_trunc.ipa"]["reject_reason"], "INVALID_ZIP_ARCHIVE")
            self.assertEqual(by_name["02_bad_crc.ipa"]["static_status"], "REJECTED")
            self.assertIn("CORRUPT_ZIP_MEMBER", str(by_name["02_bad_crc.ipa"]["reject_reason"]))
            self.assertEqual(by_name["03_no_plist.ipa"]["reject_reason"], "MISSING_PAYLOAD_APP_INFO_PLIST")
            self.assertIn("CORRUPT_INFO_PLIST", str(by_name["04_corrupt_bplist.ipa"]["reject_reason"]))
            self.assertEqual(by_name["05_dict_exec.ipa"]["reject_reason"], "MISSING_BUNDLE_ID_OR_EXECUTABLE")
            self.assertIn("INVALID_EXECUTABLE_NAME", str(by_name["06_trav_exec.ipa"]["reject_reason"]))
            self.assertIn("ZIP_PATH_TRAVERSAL", str(by_name["07_backslash.ipa"]["reject_reason"]))
            self.assertIn("ZIP_PATH_TRAVERSAL", str(by_name["08_drive.ipa"]["reject_reason"]))
            self.assertEqual(by_name["09_delchar.ipa"]["reject_reason"], "ZIP_CONTROL_CHAR_IN_NAME")
            self.assertEqual(by_name["10_good.ipa"]["static_status"], "READY_FOR_DEVICE")

    def test_rq7_fat_macho_bounds_multiarch_arm64e_x86_64_and_dos_guards(self) -> None:
        """RQ7: Fat Mach-O out-of-bounds slices, arm64/arm64e/x86_64 selection, dual-slice cryptid, and nsects DoS guard."""
        mod = self._load_compat_mod()

        # Synthetic Thin x86_64 Mach-O
        x86_64_slice = bytearray(0x200)
        struct.pack_into("<IIIIIIII", x86_64_slice, 0, 0xFEEDFACF, 0x01000007, 3, 2, 0, 0, 0, 0)
        arm64_plain = build_macho_arm64(cd_ident="com.example.fat")
        arm64e_plain = bytearray(build_macho_arm64(cd_ident="com.example.fat"))
        struct.pack_into("<I", arm64e_plain, 8, 2)  # cpusubtype = arm64e
        arm64e_enc = bytearray(build_macho_arm64(cryptid=1, cd_ident="com.example.fat"))
        struct.pack_into("<I", arm64e_enc, 8, 2)

        # 1. Fat containing only x86_64 -> NO_ARM64_SLICE:fat_missing_arm64
        fat_x86 = self._build_fat_macho([(0x01000007, 3, bytes(x86_64_slice))])
        r_x86 = mod.inspect_macho_bytes(fat_x86, "FatX86")
        self.assertEqual(r_x86["error"], "NO_ARM64_SLICE:fat_missing_arm64")

        # 2. Fat containing [x86_64, arm64e] only -> selects arm64e and sets is_arm64e=True
        fat_arm64e_only = self._build_fat_macho([(0x01000007, 3, bytes(x86_64_slice)), (0x0100000C, 2, bytes(arm64e_plain))])
        r_e = mod.inspect_macho_bytes(fat_arm64e_only, "FatArm64e")
        self.assertIsNone(r_e["error"])
        self.assertTrue(r_e["has_arm64"])
        self.assertTrue(r_e["is_arm64e"])

        # 3. Fat containing [x86_64, arm64e, arm64] -> prefers standard arm64 (no false WARN_ARM64E_ABI)
        fat_univ = self._build_fat_macho([
            (0x01000007, 3, bytes(x86_64_slice)),
            (0x0100000C, 2, bytes(arm64e_plain)),
            (0x0100000C, 0, arm64_plain),
        ])
        r_univ = mod.inspect_macho_bytes(fat_univ, "FatUniv")
        self.assertIsNone(r_univ["error"])
        self.assertTrue(r_univ["has_arm64"])
        self.assertFalse(r_univ["is_arm64e"])
        self.assertEqual(r_univ["cryptid"], 0)

        # 4. Fat containing [arm64 (cryptid=0), arm64e (cryptid=1)] -> MUST detect cryptid=1!
        fat_mixed_enc = self._build_fat_macho([
            (0x0100000C, 0, arm64_plain),
            (0x0100000C, 2, bytes(arm64e_enc)),
        ])
        r_menc = mod.inspect_macho_bytes(fat_mixed_enc, "FatMixedEnc")
        self.assertIsNone(r_menc["error"])
        self.assertEqual(r_menc["cryptid"], 1)

        # 5. Fat with out-of-bounds arm64 slice offset -> CORRUPT_FAT_SLICE_BOUNDS (not fat_missing_arm64)
        bad_fat = bytearray(struct.pack(">II", 0xCAFEBABE, 1))
        bad_fat.extend(struct.pack(">IIIII", 0x0100000C, 0, 0x10000, 0x2000, 12))
        bad_fat.extend(b"\x00" * 64)
        r_oob = mod.inspect_macho_bytes(bytes(bad_fat), "FatOob")
        self.assertEqual(r_oob["error"], "CORRUPT_FAT_SLICE_BOUNDS")

        # 6. Truncated Fat header (nfat=4, buffer=32B) -> TRUNCATED_FAT_HEADER
        trunc_fat = struct.pack(">II", 0xCAFEBABE, 4) + b"\x00" * 24
        r_tf = mod.inspect_macho_bytes(trunc_fat, "FatTrunc")
        self.assertEqual(r_tf["error"], "TRUNCATED_FAT_HEADER")

        # 7. Malformed LC_SEGMENT_64 with huge nsects=0x7FFFFFFF (DoS vector) -> instant CORRUPT_LOAD_COMMAND
        dos_bin = bytearray(0x200)
        struct.pack_into("<IIIIIIII", dos_bin, 0, 0xFEEDFACF, 0x0100000C, 0, 2, 1, 72, 0, 0)
        struct.pack_into("<II", dos_bin, 32, 0x19, 72)
        struct.pack_into("<I", dos_bin, 32 + 64, 0x7FFFFFFF)
        r_dos = mod.inspect_macho_bytes(bytes(dos_bin), "DosNsects")
        self.assertEqual(r_dos["error"], "CORRUPT_LOAD_COMMAND")

        # 8. Truncated ncmds (ncmds=3 but sizeofcmds=0) -> CORRUPT_LOAD_COMMAND
        trunc_cmds = bytearray(0x80)
        struct.pack_into("<IIIIIIII", trunc_cmds, 0, 0xFEEDFACF, 0x0100000C, 0, 2, 3, 0, 0, 0)
        r_tc = mod.inspect_macho_bytes(bytes(trunc_cmds), "TruncCmds")
        self.assertEqual(r_tc["error"], "CORRUPT_LOAD_COMMAND")

    def test_rq7_nested_cryptid_coverage_and_bounded_memory_guard(self) -> None:
        """RQ7: Detect cryptid=1 in app-root dylib and non-stem/missing-plist Framework/AppExtension, plus zip-bomb memory cap."""
        mod = self._load_compat_mod()
        enc_bin = build_macho_arm64(cryptid=1)

        with tempfile.TemporaryDirectory(prefix="zizhan-ipa-rq7-nest-") as td:
            td_p = Path(td)
            work_dir = td_p / "work"
            ipa_dir = td_p / "ipas"
            ipa_dir.mkdir()

            # 1. Encrypted dylib placed directly in app root (outside Frameworks/)
            write_synthetic_ipa(
                ipa_dir / "01_root_dylib_enc.ipa",
                extra_entries=[("Payload/SynthApp.app/libsecret.dylib", enc_bin, None)],
            )
            # 2. Encrypted AppExtension binary with missing Info.plist & non-stem binary name
            write_synthetic_ipa(
                ipa_dir / "02_appex_nostem_enc.ipa",
                extra_entries=[("Payload/SynthApp.app/PlugIns/Widget.appex/HiddenExtBin", enc_bin, None)],
            )
            # 3. Encrypted Framework binary with corrupt Info.plist & non-stem binary name
            write_synthetic_ipa(
                ipa_dir / "03_fw_corrupt_plist_enc.ipa",
                extra_entries=[
                    ("Payload/SynthApp.app/Frameworks/Vendor.framework/Info.plist", b"not-a-plist", None),
                    ("Payload/SynthApp.app/Frameworks/Vendor.framework/VendorCore", enc_bin, None),
                ],
            )

            out_json = work_dir / "nested_enc.json"
            r = self._run_compat([
                "preflight", "--ipa-dir", str(ipa_dir), "--work-dir", str(work_dir),
                "--out", str(out_json), "--quiet",
            ])
            self.assertEqual(r.returncode, 1, r.stderr)
            by_name = {it["ipa_name"]: it for it in json.loads(out_json.read_text(encoding="utf-8"))["items"]}
            self.assertEqual(by_name["01_root_dylib_enc.ipa"]["verdict_code"], "FAIL_ENCRYPTED_IPA")
            self.assertIn("libsecret.dylib", by_name["01_root_dylib_enc.ipa"]["encrypted_binaries"])
            self.assertEqual(by_name["02_appex_nostem_enc.ipa"]["verdict_code"], "FAIL_ENCRYPTED_IPA")
            self.assertIn("PlugIns/Widget.appex/HiddenExtBin", by_name["02_appex_nostem_enc.ipa"]["encrypted_binaries"])
            self.assertEqual(by_name["03_fw_corrupt_plist_enc.ipa"]["verdict_code"], "FAIL_ENCRYPTED_IPA")
            self.assertIn("Frameworks/Vendor.framework/VendorCore", by_name["03_fw_corrupt_plist_enc.ipa"]["encrypted_binaries"])

            # 4. Bounded ZIP reader rejects oversized members cleanly (OOM / zip-bomb guard)
            big_ipa = td_p / "big_member.ipa"
            write_synthetic_ipa(big_ipa, main_bin=build_macho_arm64() + b"\x00" * 65536)
            with zipfile.ZipFile(big_ipa, "r") as zf:
                with self.assertRaises(mod._ZipMemberTooLargeError):
                    mod._read_zip_member_bounded(zf, "Payload/SynthApp.app/SynthApp", 4096)
            orig_cap = mod.MAX_MACHO_READ_BYTES
            try:
                mod.MAX_MACHO_READ_BYTES = 4096
                pf = mod.preflight_ipa(big_ipa)
                self.assertEqual(pf["static_status"], "REJECTED")
                self.assertIn("ZIP_MEMBER_TOO_LARGE", str(pf["reject_reason"]))
            finally:
                mod.MAX_MACHO_READ_BYTES = orig_cap

            # 5. PNG decompression bomb / huge IHDR dimensions rejected before decompress
            def _png_chunk(ctype: bytes, payload: bytes) -> bytes:
                crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
                return struct.pack(">I4s", len(payload), ctype) + payload + struct.pack(">I", crc)

            huge_ihdr = struct.pack(">IIBBBBB", 40000, 40000, 8, 6, 0, 0, 0)
            huge_png = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", huge_ihdr) + _png_chunk(b"IDAT", zlib.compress(b"\x00")) + _png_chunk(b"IEND", b"")
            png_res = mod.analyze_png_screenshot(huge_png)
            self.assertFalse(png_res["valid"])
            self.assertEqual(png_res["error"], "png_dimensions_exceed_limit")

    def test_uat54_rpath_swift_inject_idempotent_tight_pad_and_repack(self) -> None:
        """UAT-54: Synthetic Mach-O 64-bit LC_RPATH /usr/lib/swift injection, idempotency, tight-pad refusal, and 4K resign."""
        mod = self._load_compat_mod()
        # 1. Synthetic Mach-O linking @rpath/libswiftCoreMedia.dylib with ample padding
        base_bin = build_macho_arm64(
            cd_ident="com.example.sameboy",
            dylibs=["@rpath/libswiftCoreMedia.dylib"],
            signed_page_shift=14,
            with_linkedit=True,
        )
        m0 = mod.inspect_macho_bytes(base_bin, "SameBoy")
        self.assertNotIn("/usr/lib/swift", m0["rpaths"])

        patched, did_inj, st = mod.inject_macho_rpath_bytes(base_bin, "/usr/lib/swift")
        self.assertTrue(did_inj)
        self.assertEqual(st, "INJECTED")
        m1 = mod.inspect_macho_bytes(patched, "SameBoy")
        self.assertIn("/usr/lib/swift", m1["rpaths"])

        # 2. Idempotency: second call returns ALREADY_PRESENT and identical bytes
        patched2, did_inj2, st2 = mod.inject_macho_rpath_bytes(patched, "/usr/lib/swift")
        self.assertFalse(did_inj2)
        self.assertEqual(st2, "ALREADY_PRESENT")
        self.assertEqual(patched2, patched)

        # 3. 4K Ad-hoc resigning produces valid 4096-byte page CodeDirectory
        resigned = mod.resign_macho_adhoc_4k_bytes(patched, "com.example.sameboy")
        m2 = mod.inspect_macho_bytes(resigned, "SameBoy")
        self.assertTrue(m2["signed"])
        self.assertEqual(m2["code_sig_page_bytes"], 4096)
        self.assertEqual(m2["cd_ident"], "com.example.sameboy")
        self.assertIn("/usr/lib/swift", m2["rpaths"])

        # 4. Tight header padding cleanly refuses without corrupting bytes
        tight = bytearray(base_bin)
        # Find __TEXT LC_SEGMENT_64 and push __text section fileoff right against load-command end
        sizeofcmds = struct.unpack_from("<I", tight, 20)[0]
        off = 32
        ncmds = struct.unpack_from("<I", tight, 16)[0]
        for _ in range(ncmds):
            cmd, cmdsize = struct.unpack_from("<II", tight, off)
            if cmd == 0x19 and tight[off + 8 : off + 14] == b"__TEXT":
                struct.pack_into("<Q", tight, off + 72 + 40, 16)
                struct.pack_into("<I", tight, off + 72 + 48, 32 + sizeofcmds + 8)
                break
            off += cmdsize
        tight_bytes = bytes(tight)
        refused, did_inj3, st3 = mod.inject_macho_rpath_bytes(tight_bytes, "/usr/lib/swift")
        self.assertFalse(did_inj3)
        self.assertEqual(st3, "NO_HEADER_SPACE")
        self.assertEqual(refused, tight_bytes)

        # 5. End-to-end repack CLI on synthetic SameBoy-like IPA + nested PlugIns + Watch stub
        with tempfile.TemporaryDirectory(prefix="zizhan-uat54-repack-") as td:
            td_p = Path(td)
            src_ipa = td_p / "sameboy_synth.ipa"
            dst_ipa = td_p / "sameboy_fixed.ipa"
            ext_plist = plistlib.dumps({"CFBundleIdentifier": "com.example.sameboy.ext", "CFBundleExecutable": "Ext"})
            ext_bin = build_macho_arm64(
                cd_ident="com.example.sameboy.ext",
                dylibs=["@rpath/libswiftCoreMedia.dylib"],
                with_linkedit=True,
            )
            write_synthetic_ipa(
                src_ipa,
                app_name="SameBoy",
                bundle_id="com.example.sameboy",
                main_bin=base_bin,
                extra_entries=[
                    ("Payload/SameBoy.app/PlugIns/Ext.appex/Info.plist", ext_plist, None),
                    ("Payload/SameBoy.app/PlugIns/Ext.appex/Ext", ext_bin, None),
                    ("Payload/SameBoy.app/Watch/Companion.app/Info.plist", b"watch-stub", None),
                ],
            )
            r = self._run_compat(["repack", "--ipa", str(src_ipa), "--out", str(dst_ipa)])
            self.assertEqual(r.returncode, 0, r.stderr)
            summary = json.loads(r.stdout)
            self.assertEqual(len(summary["rpath_injected"]), 2)
            self.assertEqual(len(summary["resigned_4k"]), 2)
            self.assertEqual(summary["watch_entries_stripped"], 1)
            with zipfile.ZipFile(dst_ipa, "r") as zf:
                names = set(zf.namelist())
                self.assertNotIn("Payload/SameBoy.app/Watch/Companion.app/Info.plist", names)
                m_out = mod.inspect_macho_bytes(zf.read("Payload/SameBoy.app/SameBoy"), "SameBoy")
                self.assertIn("/usr/lib/swift", m_out["rpaths"])
                self.assertEqual(m_out["code_sig_page_bytes"], 4096)

    def test_uat55_flutter_impeller_optout_and_skia_strip_detection(self) -> None:
        """UAT-55: Distinguish Skia-present vs Skia-stripped Flutter IPAs and write FLTEnableImpeller=false."""
        mod = self._load_compat_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-uat55-flutter-") as td:
            td_p = Path(td)
            # Case A: Pre-3.29 Flutter binary retaining Skia Metal backend (like kobi)
            fl_skia = build_macho_arm64(cd_ident="io.flutter.flutter") + b"\x00FlutterDarwinContextMetalSkia\x00"
            ipa_a = td_p / "flutter_skia.ipa"
            out_a = td_p / "flutter_skia_out.ipa"
            write_synthetic_ipa(
                ipa_a,
                app_name="Runner",
                bundle_id="com.example.kobi",
                main_bin=build_macho_arm64(cd_ident="com.example.kobi"),
                extra_entries=[
                    ("Payload/Runner.app/Frameworks/Flutter.framework/Info.plist",
                     plistlib.dumps({"CFBundleIdentifier": "io.flutter.flutter", "CFBundleExecutable": "Flutter"}), None),
                    ("Payload/Runner.app/Frameworks/Flutter.framework/Flutter", fl_skia, None),
                ],
            )
            pf_a = mod.preflight_ipa(ipa_a)
            self.assertTrue(pf_a["flutter_impeller"])
            self.assertTrue(pf_a["flutter_skia_present"])
            self.assertFalse(pf_a["flutter_skia_stripped"])
            self.assertIn("INFO_FLUTTER_SKIA_OPTOUT_AVAILABLE", pf_a["warnings"])

            rep_a = mod.repack_ipa_compat(ipa_a, out_a, disable_impeller=True)
            self.assertTrue(rep_a["impeller_disabled"])
            self.assertTrue(rep_a["flutter_skia_present"])
            self.assertFalse(rep_a["flutter_skia_stripped"])
            self.assertEqual(rep_a["warnings"], [])
            with zipfile.ZipFile(out_a, "r") as zf:
                pl = plistlib.loads(zf.read("Payload/Runner.app/Info.plist"))
                self.assertIs(pl.get("FLTEnableImpeller"), False)

            # Case B: Flutter 3.29+ binary with Skia stripped ("Impeller opt-out unavailable.")
            fl_stripped = build_macho_arm64(cd_ident="io.flutter.flutter") + b"\x00Impeller opt-out unavailable.\x00"
            ipa_b = td_p / "flutter_329.ipa"
            out_b = td_p / "flutter_329_out.ipa"
            write_synthetic_ipa(
                ipa_b,
                app_name="Runner",
                bundle_id="com.example.anx",
                main_bin=build_macho_arm64(cd_ident="com.example.anx"),
                extra_entries=[
                    ("Payload/Runner.app/Frameworks/Flutter.framework/Info.plist",
                     plistlib.dumps({"CFBundleIdentifier": "io.flutter.flutter", "CFBundleExecutable": "Flutter"}), None),
                    ("Payload/Runner.app/Frameworks/Flutter.framework/Flutter", fl_stripped, None),
                ],
            )
            pf_b = mod.preflight_ipa(ipa_b)
            self.assertTrue(pf_b["flutter_skia_stripped"])
            self.assertIn("WARN_FLUTTER_SKIA_STRIPPED", pf_b["warnings"])
            rep_b = mod.repack_ipa_compat(ipa_b, out_b, disable_impeller=True)
            self.assertTrue(rep_b["flutter_skia_stripped"])
            self.assertIn("WARN_FLUTTER_SKIA_STRIPPED_OPTOUT_INEFFECTIVE", rep_b["warnings"])

    def test_uat58_special_zip_node_and_disk_space_preflight(self) -> None:
        """UAT-58: Reject FIFO/device nodes in ZIP and enforce disk space preflight before repack."""
        mod = self._load_compat_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-uat58-guard-") as td:
            td_p = Path(td)
            fifo_ipa = td_p / "fifo.ipa"
            write_synthetic_ipa(
                fifo_ipa,
                extra_entries=[("Payload/SynthApp.app/evil_fifo", b"", 0o010644 << 16)],
            )
            pf = mod.preflight_ipa(fifo_ipa)
            self.assertEqual(pf["static_status"], "REJECTED")
            self.assertIn("ZIP_SPECIAL_NODE_FORBIDDEN", str(pf["reject_reason"]))
            with self.assertRaises(ValueError):
                mod.repack_ipa_compat(fifo_ipa, td_p / "out.ipa")

            # Disk space check refuses absurdly huge archive size cleanly
            ok_sp, _avail, req = mod.check_disk_free_for_ipa(td_p, 10**18)
            self.assertFalse(ok_sp)
            self.assertGreater(req, 10**18)


if __name__ == "__main__":
    unittest.main()
