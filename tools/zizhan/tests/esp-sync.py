#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-10: Offline unit tests for tools/zizhan/mac/esp-sync.py (Pinned Extent sync + rollback)."""
from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[3]


def _load_mod(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FAKE_ADB_SCRIPT = r'''#!/usr/bin/env python3
"""Offline fake adb binary mapping /data/... into FAKE_ADB_ROOT with command audit logging."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

root = Path(os.environ["FAKE_ADB_ROOT"])
log_path = Path(os.environ["FAKE_ADB_LOG"])
corrupt_once_flag = os.environ.get("FAKE_ADB_CORRUPT_SHA_ONCE", "")
corrupt_marker = root / ".corrupted_once"

args = sys.argv[1:]
serial = None
if len(args) >= 2 and args[0] == "-s":
    serial = args[1]
    args = args[2:]

with log_path.open("a", encoding="utf-8") as lf:
    lf.write(json.dumps({"serial": serial, "args": args}) + "\n")

def map_remote(p: str) -> Path:
    rel = p.lstrip("/")
    return root / rel

if not args:
    sys.exit(1)

cmd = args[0]
if cmd == "push":
    src, dst = Path(args[1]), map_remote(args[2])
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    sys.exit(0)

if cmd == "pull":
    src, dst = map_remote(args[1]), Path(args[2])
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    sys.exit(0)

if cmd == "shell":
    script = " ".join(args[1:])
    if script.startswith("su -c "):
        script = shlex.split(script[len("su -c "):])[0]

    # stat -c '%i %s'
    m = re.search(r"stat -c '%i %s' (\S+);", script)
    if m:
        p = map_remote(shlex.split(m.group(1))[0])
        if p.is_file():
            st = p.stat()
            print(f"{st.st_ino} {st.st_size}")
        else:
            print("MISSING")
        sys.exit(0)

    # filefrag -v
    m = re.search(r"filefrag -v (\S+);", script)
    if m:
        p = map_remote(shlex.split(m.group(1))[0])
        if p.is_file():
            blocks = p.stat().st_size // 4096
            print(f"Filesystem type is: f2f52010")
            print(f"File size of {m.group(1)} is {p.stat().st_size} ({blocks} blocks of 4096 bytes)")
            print(" ext:     logical_offset:        physical_offset: length:   expected: flags:")
            print(f"   0:        0..   {blocks - 1}:   524288..  {524288 + blocks - 1}:  {blocks}:             last,eof")
            print(f"{m.group(1)}: 1 extent found")
        sys.exit(0)

    # fallocate preallocate
    m = re.search(r"fallocate -l (\d+) (\S+)", script)
    if m:
        size = int(m.group(1))
        p = map_remote(shlex.split(m.group(2))[0])
        if p.exists():
            print("ALREADY_EXISTS", file=sys.stderr)
            sys.exit(2)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("wb") as fh:
            fh.truncate(size)
        sys.exit(0)

    # chunk hash loop
    m = re.search(r"while \[ \$i -lt (\d+) \]; do h=\$\(dd if=(\S+) bs=(\d+) skip=\$i count=1", script)
    if m:
        n = int(m.group(1))
        p = map_remote(shlex.split(m.group(2))[0])
        bs = int(m.group(3))
        with p.open("rb") as fh:
            for i in range(n):
                data = fh.read(bs)
                print(f"{i} {hashlib.sha256(data).hexdigest()}")
        sys.exit(0)

    # pull chunk dd if=target of=stage bs=... skip=... count=...
    m = re.search(r"^dd if=(\S+) of=(\S+) bs=(\d+) skip=(\d+) count=(\d+)", script)
    if m:
        src = map_remote(shlex.split(m.group(1))[0])
        dst = map_remote(shlex.split(m.group(2))[0])
        bs, skip, cnt = int(m.group(3)), int(m.group(4)), int(m.group(5))
        dst.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as sf, dst.open("wb") as df:
            sf.seek(bs * skip)
            df.write(sf.read(bs * cnt))
        sys.exit(0)

    # in-place write dd if=stage of=target bs=... seek=... count=... conv=notrunc,fsync
    m = re.search(r"^dd if=(\S+) of=(\S+) bs=(\d+) seek=(\d+) count=(\d+) conv=notrunc,fsync", script)
    if m:
        src = map_remote(shlex.split(m.group(1))[0])
        dst = map_remote(shlex.split(m.group(2))[0])
        bs, seek, cnt = int(m.group(3)), int(m.group(4)), int(m.group(5))
        data = src.read_bytes()[: bs * cnt]
        with dst.open("r+b") as df:
            df.seek(bs * seek)
            df.write(data)
            df.flush()
        sys.exit(0)

    # whole-file sha256sum
    m = re.search(r"^sha256sum (\S+)$", script)
    if m:
        p = map_remote(shlex.split(m.group(1))[0])
        if corrupt_once_flag == "1" and not corrupt_marker.exists():
            corrupt_marker.write_text("1", encoding="utf-8")
            print(f"{'0' * 64}  {m.group(1)}")
            sys.exit(0)
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        print(f"{h.hexdigest()}  {m.group(1)}")
        sys.exit(0)

    # cleanup stage file
    m = re.search(r"^rm -f (\S+)$", script)
    if m:
        p = map_remote(shlex.split(m.group(1))[0])
        if p.exists():
            p.unlink()
        sys.exit(0)

    print(f"UNHANDLED_FAKE_ADB_SHELL: {script}", file=sys.stderr)
    sys.exit(1)

print(f"UNHANDLED_FAKE_ADB_CMD: {args}", file=sys.stderr)
sys.exit(1)
'''


class EspSyncTests(unittest.TestCase):
    def _make_fake_adb(self, base: Path) -> tuple[Path, Path, Path]:
        dev_root = base / "device-root"
        dev_root.mkdir(parents=True, exist_ok=True)
        log_file = base / "adb-audit.jsonl"
        fake_adb = base / "fake-adb.py"
        fake_adb.write_text(FAKE_ADB_SCRIPT, encoding="utf-8")
        fake_adb.chmod(fake_adb.stat().st_mode | stat.S_IXUSR)
        return fake_adb, dev_root, log_file

    def _build_esp_image(
        self,
        stage_mod,
        base: Path,
        tag: str,
        *,
        cand_fill: bytes = b"\x11",
        good_fill: bytes = b"\x22",
        attended: bool = False,
        boot_args: str | None = None,
        fat_size_mib: int = 36,
    ) -> tuple[Path, Path]:
        d = base / f"staged-{tag}"
        ck = base / f"ck-{tag}.macho"
        ca = base / f"ca-{tag}.adt"
        gk = base / f"gk-{tag}.macho"
        ga = base / f"ga-{tag}.adt"
        ck.write_bytes(b"\xcf\xfa\xed\xfe" + cand_fill * 16384)
        ca.write_bytes(b"\xaa" * 642312)
        gk.write_bytes(b"\xcf\xfa\xed\xfe" + good_fill * 16384)
        ga.write_bytes(b"\xbb" * 642312)
        args = boot_args or "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=300"
        good_args = "-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=240"
        if attended:
            good_args = "-v keepsyms=1 cpus=8 zizhan_audio_attended=1 pong_autoreset=0"
        stage_mod.stage_esp_tree(
            output_dir=d,
            kernel_path=ck,
            adt_path=ca,
            boot_args=args,
            attended=attended,
            known_good_kernel=gk,
            known_good_adt=ga,
            known_good_args=good_args,
        )
        img = base / f"esp-{tag}.img"
        stage_mod.pack_fat32_esp_image(d, img, fat_size_mib=fat_size_mib, strict_macho=True)
        return d, img

    def test_first_create_incremental_sync_pinned_inode_and_no_rm_mv(self):
        stage_mod = _load_mod("zizhan_esp_stage_t", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_t", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-sync-test-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", cand_fill=b"\x11")
            _, img_v2 = self._build_esp_image(stage_mod, base, "v2", cand_fill=b"\x99")

            old_env = {k: os.environ.get(k) for k in ("FAKE_ADB_ROOT", "FAKE_ADB_LOG", "FAKE_ADB_CORRUPT_SHA_ONCE")}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ.pop("FAKE_ADB_CORRUPT_SHA_ONCE", None)

                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), serial="127.0.0.1:5555", use_su=True)

                # 1. Dry-run with remote probe: zero writes, file still absent
                dry = sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="dry-run",
                    transport=transport,
                    probe_remote_in_dry_run=True,
                )
                self.assertTrue(dry["ok"])
                self.assertFalse(dry["writes_performed"])
                self.assertFalse((dev_root / "data/hackios/esp.img").exists())
                self.assertLess(dry["planned_changed_count"], dry["total_chunks"])

                # 2. First sync: creates preallocated esp.img and writes ONLY non-zero chunks
                r1 = sync_mod.sync_esp_image(img_path=img_v1, mode="sync", transport=transport)
                self.assertTrue(r1["ok"])
                self.assertTrue(r1["created"])
                self.assertTrue(r1["inode_preserved"])
                self.assertEqual(r1["local_sha256"], r1["remote_sha256"])
                self.assertLess(r1["changed_chunk_count"], r1["total_chunks"])
                self.assertGreater(r1["skipped_chunk_count"], 20)
                self.assertTrue(r1["extents_after"]["available"])
                self.assertEqual(r1["extents_after"]["extent_count"], 1)

                remote_file = dev_root / "data/hackios/esp.img"
                self.assertEqual(stage_mod.sha256_file(remote_file), r1["local_sha256"])
                inode_v1 = remote_file.stat().st_ino

                # 3. Incremental update v1 -> v2: ONLY changed 1 MiB chunks sent, inode preserved, zero rm/mv
                log_file.write_text("", encoding="utf-8")
                r2 = sync_mod.sync_esp_image(img_path=img_v2, mode="sync", transport=transport)
                self.assertTrue(r2["ok"])
                self.assertFalse(r2["created"])
                self.assertTrue(r2["inode_preserved"])
                self.assertEqual(r2["inode_before"], inode_v1)
                self.assertEqual(r2["inode_after"], inode_v1)
                self.assertEqual(remote_file.stat().st_ino, inode_v1)
                self.assertEqual(r2["local_sha256"], r2["remote_sha256"])
                self.assertEqual(stage_mod.sha256_file(remote_file), r2["local_sha256"])
                self.assertGreaterEqual(r2["changed_chunk_count"], 1)
                self.assertLessEqual(r2["changed_chunk_count"], 4)

                # Audit log must contain zero rm/mv on /data/hackios/esp.img and use conv=notrunc,fsync
                records = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertTrue(all(rec["serial"] == "127.0.0.1:5555" for rec in records))
                shell_cmds = [" ".join(rec["args"][1:]) for rec in records if rec["args"][0] == "shell"]
                self.assertTrue(any("conv=notrunc,fsync" in c for c in shell_cmds))
                for c in shell_cmds:
                    if "/data/hackios/esp.img" in c:
                        self.assertNotIn("rm ", c)
                        self.assertNotIn("mv ", c)
                        self.assertNotIn("unlink ", c)

                # 4. Idempotent no-op sync when unchanged
                r3 = sync_mod.sync_esp_image(img_path=img_v2, mode="sync", transport=transport)
                self.assertTrue(r3["ok"])
                self.assertEqual(r3["changed_chunk_count"], 0)
                self.assertEqual(r3["transferred_bytes"], 0)
                self.assertEqual(remote_file.stat().st_ino, inode_v1)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_sha256_mismatch_triggers_hard_error_and_in_place_rollback(self):
        stage_mod = _load_mod("zizhan_esp_stage_rb", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_rb", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-sync-rb-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", cand_fill=b"\x11")
            _, img_v2 = self._build_esp_image(stage_mod, base, "v2", cand_fill=b"\x77")
            v1_sha = stage_mod.sha256_file(img_v1)

            old_env = {k: os.environ.get(k) for k in ("FAKE_ADB_ROOT", "FAKE_ADB_LOG", "FAKE_ADB_CORRUPT_SHA_ONCE")}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ.pop("FAKE_ADB_CORRUPT_SHA_ONCE", None)

                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)
                sync_mod.sync_esp_image(img_path=img_v1, mode="sync", transport=transport)
                remote_file = dev_root / "data/hackios/esp.img"
                inode_v1 = remote_file.stat().st_ino

                # Inject remote SHA-256 readback mismatch on v2 update -> hard error + in-place rollback to v1!
                os.environ["FAKE_ADB_CORRUPT_SHA_ONCE"] = "1"
                with self.assertRaisesRegex(ValueError, r"REMOTE_SHA256_MISMATCH.*rolled_back=True"):
                    sync_mod.sync_esp_image(img_path=img_v2, mode="sync", transport=transport)

                self.assertEqual(remote_file.stat().st_ino, inode_v1)
                self.assertEqual(stage_mod.sha256_file(remote_file), v1_sha)

                # Also verify explicit --backup-img rollback path
                (dev_root / ".corrupted_once").unlink(missing_ok=True)
                with self.assertRaisesRegex(ValueError, r"REMOTE_SHA256_MISMATCH.*rolled_back=True"):
                    sync_mod.sync_esp_image(
                        img_path=img_v2,
                        mode="sync",
                        transport=transport,
                        backup_img=img_v1,
                        snapshot_changed_chunks=False,
                    )
                self.assertEqual(remote_file.stat().st_ino, inode_v1)
                self.assertEqual(stage_mod.sha256_file(remote_file), v1_sha)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_guards_block_attended_images_size_mismatch_and_protected_targets(self):
        stage_mod = _load_mod("zizhan_esp_stage_g", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_g", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-sync-guard-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            _, img_attended = self._build_esp_image(
                stage_mod,
                base,
                "att",
                attended=True,
                boot_args="-v keepsyms=1 cpus=8 zizhan_audio_attended=1 pong_autoreset=0",
            )
            _, img_36 = self._build_esp_image(stage_mod, base, "s36", fat_size_mib=36)
            _, img_40 = self._build_esp_image(stage_mod, base, "s40", fat_size_mib=40)

            old_env = {k: os.environ.get(k) for k in ("FAKE_ADB_ROOT", "FAKE_ADB_LOG")}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)

                # 1. Attended image refused without flags AND refused with --allow-attended alone
                with self.assertRaisesRegex(ValueError, "refusing attended ESP image"):
                    sync_mod.sync_esp_image(img_path=img_attended, mode="sync", transport=transport, env={})
                with self.assertRaisesRegex(ValueError, "refusing attended ESP image"):
                    sync_mod.sync_esp_image(
                        img_path=img_attended,
                        mode="sync",
                        transport=transport,
                        allow_attended=True,
                        env={"ZIZHAN_USER_PRESENT": "no"},
                    )
                self.assertFalse(log_file.exists())

                # Explicitly authorized with BOTH --allow-attended + ZIZHAN_USER_PRESENT=yes -> allowed
                ok_att = sync_mod.sync_esp_image(
                    img_path=img_attended,
                    mode="dry-run",
                    allow_attended=True,
                    env={"ZIZHAN_USER_PRESENT": "yes"},
                )
                self.assertTrue(ok_att["ok"])
                self.assertTrue(ok_att["preflight"]["attended_authorized"])

                # 2. Protected partitions & dual rootfs targets strictly rejected
                for bad_target in (
                    "/dev/block/by-name/boot_b",
                    "/data/hackios/root.img",
                    "/data/hackios/root-64g.img",
                    "/data/hackios/recovery_b.img",
                    "/data/hackios/../boot_b.img",
                    "/data/hackios/esp.img;rm -rf /",
                ):
                    with self.assertRaises(ValueError):
                        sync_mod.validate_remote_target_path(bad_target)

                # 3. Size mismatch on existing pinned esp.img rejected before any write
                sync_mod.sync_esp_image(img_path=img_36, mode="sync", transport=transport)
                with self.assertRaisesRegex(ValueError, "PINNED_EXTENT_SIZE_MISMATCH"):
                    sync_mod.sync_esp_image(img_path=img_40, mode="sync", transport=transport)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_loopback_readonly_lan_probe_and_cli_esp_dir_mode(self):
        stage_mod = _load_mod("zizhan_esp_stage_lan", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_lan", "tools/zizhan/mac/esp-sync.py")

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"ok": True, "device": "zizhan", "os": "android"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        srv = HTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory(prefix="zizhan-sync-cli-") as td:
                base = Path(td)
                esp_dir, _ = self._build_esp_image(stage_mod, base, "cli")
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = sync_mod.main([
                        "--esp-dir", str(esp_dir),
                        "--fat-size-mib", "36",
                        "--mode", "dry-run",
                        "--probe-host", "127.0.0.1",
                        "--lan-rescue-port", str(port),
                        "--ipados-debug-port", "1",
                    ])
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertTrue(out["ok"])
                self.assertFalse(out["writes_performed"])
                self.assertEqual(out["lan_status"]["detected_os"], "android")
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
