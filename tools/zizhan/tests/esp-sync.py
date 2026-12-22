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
import struct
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
import gzip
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
corrupt_chunk_once_flag = os.environ.get("FAKE_ADB_CORRUPT_CHUNK_ONCE", "")
corrupt_marker = root / ".corrupted_once"
corrupt_chunk_marker = root / ".corrupted_chunk_once"
pin_state_path = root / ".pinalloc_state.json"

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

def load_pin_state() -> dict:
    if pin_state_path.is_file():
        return json.loads(pin_state_path.read_text(encoding="utf-8"))
    return {}

def save_pin_state(st: dict) -> None:
    pin_state_path.write_text(json.dumps(st), encoding="utf-8")

def print_pin_entry(entry: dict, *, force_pin_zero: bool = False) -> None:
    pin_out = 0 if force_pin_zero else entry["pin"]
    print(f"pin={pin_out} size={entry['size']}")
    for ext in entry["extents"]:
        print(f"EXT {ext['logical']} {ext['physical']} {ext['length']} {ext['flags']}")

def pinalloc_bin_status(bin_path: str) -> tuple[bool, str, bool]:
    p = map_remote(bin_path)
    if p.is_file():
        raw = p.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        is_new = b"f2fs-nocow-pin" in raw
        return True, sha, is_new
    if os.environ.get("FAKE_PINALLOC_MISSING") == "1":
        return False, "", False
    # Default virtual up-to-date pinalloc when test does not pre-seed a binary file
    return True, "a" * 64, True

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
    sh_args = args[1:]
    if sh_args and sh_args[0] == "-T":
        sh_args = sh_args[1:]
    script = " ".join(sh_args)
    if script.startswith("su -c "):
        script = shlex.split(script[len("su -c "):])[0]

    # probe remote pinalloc binary version + sha256
    m = re.search(r"if \[ -x (\S+) \]; then h=\$\(sha256sum (\S+)", script)
    if m:
        pin_bin = shlex.split(m.group(1))[0]
        exists, sha, is_new = pinalloc_bin_status(pin_bin)
        if not exists:
            print("MISSING")
        elif is_new:
            print(f"EXISTS {sha} pinalloc 2 (f2fs-nocow-pin,allow-fragmented)")
        else:
            print(f"EXISTS {sha} usage: pinalloc create PATH BYTES | pinalloc map PATH")
        sys.exit(0)

    # atomic pinalloc binary deploy: mkdir -p ... && cp STAGE TMP && chmod 755 TMP && mv -f TMP PIN && rm -f STAGE
    m = re.search(
        r"cp (\S+) (\S+) && chmod 755 (\S+) && mv -f (\S+) (\S+) && rm -f (\S+)$",
        script,
    )
    if m:
        src = map_remote(shlex.split(m.group(1))[0])
        tmp_dst = map_remote(shlex.split(m.group(2))[0])
        final_dst = map_remote(shlex.split(m.group(5))[0])
        final_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, tmp_dst)
        tmp_dst.chmod(0o755)
        tmp_dst.replace(final_dst)
        if src.exists():
            src.unlink()
        sys.exit(0)

    # df -Pk /data
    m = re.search(r"^df -Pk (\S+)$", script)
    if m:
        mount = shlex.split(m.group(1))[0]
        free_kib = int(os.environ.get("FAKE_ADB_DATA_FREE_KIB", str(64 * 1024 * 1024)))
        total_kib = max(free_kib + 10 * 1024 * 1024, 128 * 1024 * 1024)
        used_kib = total_kib - free_kib
        print("Filesystem     1024-blocks      Used Available Capacity Mounted on")
        print(f"/dev/block/dm-42 {total_kib} {used_kib} {free_kib} 20% {mount}")
        sys.exit(0)

    # pinalloc map: if [ -e TARGET ]; then PIN map TARGET; else echo MISSING; fi
    m = re.search(r"if \[ -e (\S+) \]; then (\S+) map (\S+); else echo MISSING; fi", script)
    if m:
        pin_bin = shlex.split(m.group(2))[0]
        target = shlex.split(m.group(3))[0]
        _, _, is_new = pinalloc_bin_status(pin_bin)
        p = map_remote(target)
        st = load_pin_state()
        if not p.exists() and target not in st:
            print("MISSING")
            sys.exit(0)
        if target in st:
            print_pin_entry(st[target], force_pin_zero=not is_new)
            sys.exit(0)
        sz = p.stat().st_size
        print(f"pin=0 size={sz}")
        print(f"EXT 0 4194304 {sz} 1")
        sys.exit(0)

    # pinalloc create [--allow-fragmented] TARGET BYTES (with optional rm -f)
    m = re.search(r"(\S+) create (?:(--allow-fragmented) )?(\S+) (\d+)$", script)
    if m:
        pin_bin = shlex.split(m.group(1))[0]
        allow_frag = bool(m.group(2))
        target = shlex.split(m.group(3))[0]
        size = int(m.group(4))
        _, _, is_new = pinalloc_bin_status(pin_bin)
        if allow_frag and not is_new:
            print("usage: pinalloc create PATH BYTES | pinalloc map PATH")
            sys.exit(2)
        p = map_remote(target)
        if "rm -f " in script and p.exists():
            p.unlink()
        elif p.exists():
            print("ERR open errno=17")
            sys.exit(1)
        st = load_pin_state()
        if allow_frag:
            # Spacer file: record logical size without allocating gigabytes on host disk.
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"SPACER")
            entry = {
                "pin": 1,
                "size": size,
                "extents": [
                    {"logical": 0, "physical": 4 * 1024 * 1024, "length": size // 2, "flags": 4096},
                    {"logical": size // 2, "physical": 8 * 1024 * 1024 + size, "length": size - (size // 2), "flags": 4097},
                ],
            }
            st[target] = entry
            save_pin_state(st)
            print_pin_entry(entry)
            sys.exit(0)

        always_frag = os.environ.get("FAKE_PINALLOC_ALWAYS_FRAG") == "1"
        frag_thresh_gib = int(os.environ.get("FAKE_PINALLOC_FRAG_UNTIL_SPACER_GIB", "0") or "0")
        spacer_entry = st.get("/data/hackios/.esp-spacer.tmp")
        spacer_size = int(spacer_entry["size"]) if isinstance(spacer_entry, dict) else 0
        if always_frag or (frag_thresh_gib > 0 and spacer_size < frag_thresh_gib * (1 << 30)):
            # Real pinalloc create unlinks the fragmented file and prints ERR fragmented errno=22.
            st.pop(target, None)
            save_pin_state(st)
            print("pin=1 size=" + str(size))
            print("ERR fragmented errno=22")
            sys.exit(1)

        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
        phys_alloc = int(os.environ.get("FAKE_PINALLOC_PHYS", str(4 * 1024 * 1024)))
        entry = {
            "pin": 1,
            "size": size,
            "extents": [{"logical": 0, "physical": phys_alloc, "length": size, "flags": 4097}],
        }
        st[target] = entry
        save_pin_state(st)
        print_pin_entry(entry)
        sys.exit(0)

    # raw userdata chunk hash loop
    m = re.search(
        r"while \[ \$i -lt (\d+) \]; do skip=\$\(\( (\d+) \+ i \* (\d+) \)\); "
        r"h=\$\(dd if=(\S+) bs=(\d+) skip=\$skip count=(\d+)",
        script,
    )
    if m:
        n = int(m.group(1))
        base_mib = int(m.group(2))
        chunk_mib = int(m.group(3))
        dev = map_remote(shlex.split(m.group(4))[0])
        bs = int(m.group(5))
        cnt = int(m.group(6))
        with dev.open("rb") as fh:
            for i in range(n):
                fh.seek((base_mib + i * chunk_mib) * bs)
                data = fh.read(cnt * bs)
                print(f"{i} {hashlib.sha256(data).hexdigest()}")
        sys.exit(0)

    # raw chunk readback to gzip stdout: dd if=DEV bs=... skip=... count=... 2>/dev/null | gzip -1
    m = re.search(r"^dd if=(\S+) bs=(\d+) skip=(\d+) count=(\d+) 2>/dev/null \| gzip -1$", script)
    if m:
        dev = map_remote(shlex.split(m.group(1))[0])
        bs, skip, cnt = int(m.group(2)), int(m.group(3)), int(m.group(4))
        with dev.open("rb") as fh:
            fh.seek(bs * skip)
            data = fh.read(bs * cnt)
        sys.stdout.buffer.write(gzip.compress(data, compresslevel=1))
        sys.stdout.buffer.flush()
        sys.exit(0)

    # raw gzip-streamed chunk write: gzip -dc | dd of=DEV bs=... seek=... count=... conv=fsync
    m = re.search(r"^gzip -dc \| dd of=(\S+) bs=(\d+) seek=(\d+) count=(\d+) conv=fsync", script)
    if m:
        dev = map_remote(shlex.split(m.group(1))[0])
        bs, seek, cnt = int(m.group(2)), int(m.group(3)), int(m.group(4))
        raw = gzip.decompress(sys.stdin.buffer.read())
        if len(raw) != bs * cnt:
            print(f"RAW_LEN_MISMATCH: {len(raw)} != {bs * cnt}", file=sys.stderr)
            sys.exit(1)
        with dev.open("r+b") as fh:
            fh.seek(bs * seek)
            fh.write(raw)
            fh.flush()
        sys.exit(0)

    # raw single-chunk or whole-region sha256sum
    m = re.search(r"^(?:sync; )?dd if=(\S+) bs=(\d+) skip=(\d+) count=(\d+) 2>/dev/null \| sha256sum$", script)
    if m:
        dev = map_remote(shlex.split(m.group(1))[0])
        bs, skip, cnt = int(m.group(2)), int(m.group(3)), int(m.group(4))
        is_whole = script.startswith("sync; ")
        if is_whole and corrupt_once_flag == "1" and not corrupt_marker.exists():
            corrupt_marker.write_text("1", encoding="utf-8")
            print(f"{'0' * 64}  -")
            sys.exit(0)
        if not is_whole and corrupt_chunk_once_flag == "1" and not corrupt_chunk_marker.exists():
            corrupt_chunk_marker.write_text("1", encoding="utf-8")
            print(f"{'f' * 64}  -")
            sys.exit(0)
        with dev.open("rb") as fh:
            fh.seek(bs * skip)
            data = fh.read(bs * cnt)
        print(f"{hashlib.sha256(data).hexdigest()}  -")
        sys.exit(0)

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

    # cleanup stage / spacer files: rm -f FILE [FILE2] [&& sync]
    m = re.search(r"^rm -f (.+?)(?: && sync)?$", script)
    if m:
        st = load_pin_state()
        changed_st = False
        for raw_tok in shlex.split(m.group(1)):
            p = map_remote(raw_tok)
            if p.exists():
                p.unlink()
            if raw_tok in st:
                st.pop(raw_tok, None)
                changed_st = True
        if changed_st:
            save_pin_state(st)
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

    def _init_fake_userdata(self, dev_root: Path, total_mib: int = 44) -> Path:
        dev = dev_root / "dev/block/by-name/userdata"
        dev.parent.mkdir(parents=True, exist_ok=True)
        # Fill with recognizable non-zero canary pattern so stale flash & out-of-bounds guards are tested!
        pattern = (b"\xDE\xAD\xBE\xEF" * (256 * 1024))  # 1 MiB
        with dev.open("wb") as fh:
            for _ in range(total_mib):
                fh.write(pattern)
        return dev

    def test_pinned_raw_create_incremental_dd_and_bounds_canaries(self):
        stage_mod = _load_mod("zizhan_esp_stage_pr1", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_pr1", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-pinned-raw-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            userdata_file = self._init_fake_userdata(dev_root, total_mib=44)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", cand_fill=b"\x11", fat_size_mib=36)
            _, img_v2 = self._build_esp_image(stage_mod, base, "v2", cand_fill=b"\x88", fat_size_mib=36)
            phys0 = 4 * 1024 * 1024  # 4 MiB
            total_size = 36 * 1024 * 1024

            with userdata_file.open("rb") as fh:
                canary_before = fh.read(phys0)
                fh.seek(phys0 + total_size)
                canary_after = fh.read()

            env_keys = (
                "FAKE_ADB_ROOT",
                "FAKE_ADB_LOG",
                "FAKE_PINALLOC_PHYS",
                "FAKE_ADB_CORRUPT_SHA_ONCE",
                "FAKE_ADB_CORRUPT_CHUNK_ONCE",
            )
            old_env = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ["FAKE_PINALLOC_PHYS"] = str(phys0)
                os.environ.pop("FAKE_ADB_CORRUPT_SHA_ONCE", None)
                os.environ.pop("FAKE_ADB_CORRUPT_CHUNK_ONCE", None)

                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)

                # 1. Dry-run probe when esp.img missing -> zero writes
                dry = sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="dry-run",
                    storage_backend="pinned-raw",
                    transport=transport,
                    probe_remote_in_dry_run=True,
                )
                self.assertTrue(dry["ok"])
                self.assertEqual(dry["storage_backend"], "pinned-raw")
                self.assertFalse(dry["writes_performed"])
                self.assertFalse(dry["pinned"])

                # 2. First sync -> calls pinalloc create, writes all differing chunks into raw userdata
                r1 = sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="sync",
                    storage_backend="pinned-raw",
                    transport=transport,
                )
                self.assertTrue(r1["ok"])
                self.assertTrue(r1["created"])
                self.assertTrue(r1["pinned"])
                self.assertEqual(r1["storage_backend"], "pinned-raw")
                self.assertEqual(r1["userdata_phys_offset_bytes"], phys0)
                self.assertEqual(r1["userdata_length_bytes"], total_size)
                self.assertEqual(r1["local_sha256"], r1["remote_sha256"])

                # Verify raw userdata bytes at [phys0, phys0+total_size) match v1 AND canaries untouched!
                with userdata_file.open("rb") as fh:
                    self.assertEqual(fh.read(phys0), canary_before)
                    slice_bytes = fh.read(total_size)
                    self.assertEqual(hashlib.sha256(slice_bytes).hexdigest(), r1["local_sha256"])
                    self.assertEqual(fh.read(), canary_after)

                # 3. Incremental update v1 -> v2: ONLY changed 1 MiB chunks written via gzip -dc | dd seek=...
                log_file.write_text("", encoding="utf-8")
                r2 = sync_mod.sync_esp_image(
                    img_path=img_v2,
                    mode="sync",
                    storage_backend="pinned-raw",
                    transport=transport,
                )
                self.assertTrue(r2["ok"])
                self.assertFalse(r2["created"])
                self.assertTrue(r2["pinned"])
                self.assertEqual(r2["userdata_phys_offset_bytes"], phys0)
                self.assertEqual(r2["local_sha256"], r2["remote_sha256"])
                self.assertGreaterEqual(r2["changed_chunk_count"], 1)
                self.assertLessEqual(r2["changed_chunk_count"], 4)

                # Confirm dd commands only sought inside [phys0/1M, (phys0+total_size)/1M)
                records = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                write_cmds = [
                    " ".join(rec["args"])
                    for rec in records
                    if rec["args"] and rec["args"][0] == "shell" and "gzip -dc | dd of=/dev/block/by-name/userdata" in " ".join(rec["args"])
                ]
                self.assertEqual(len(write_cmds), r2["changed_chunk_count"])
                for idx, cmd_s in zip(r2["changed_chunks"], write_cmds):
                    self.assertIn(f"seek={phys0 // (1 << 20) + idx}", cmd_s)
                    self.assertIn("count=1 conv=fsync", cmd_s)

                with userdata_file.open("rb") as fh:
                    self.assertEqual(fh.read(phys0), canary_before)
                    self.assertEqual(hashlib.sha256(fh.read(total_size)).hexdigest(), r2["local_sha256"])
                    self.assertEqual(fh.read(), canary_after)

                # 4. Idempotent no-op sync
                r3 = sync_mod.sync_esp_image(
                    img_path=img_v2,
                    mode="sync",
                    storage_backend="pinned-raw",
                    transport=transport,
                )
                self.assertEqual(r3["changed_chunk_count"], 0)
                self.assertEqual(r3["transferred_bytes"], 0)

                # 5. CLI dry-run with --storage-backend pinned-raw --probe-remote
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = sync_mod.main([
                        "--img", str(img_v2),
                        "--mode", "dry-run",
                        "--storage-backend", "pinned-raw",
                        "--adb-bin", str(fake_adb),
                        "--probe-remote",
                    ])
                self.assertEqual(rc, 0)
                cli_out = json.loads(buf.getvalue())
                self.assertTrue(cli_out["pinned"])
                self.assertEqual(cli_out["userdata_phys_offset_bytes"], phys0)
                self.assertEqual(cli_out["planned_changed_count"], 0)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_pinned_raw_blocks_bounds_fragmented_unpinned_and_forbidden_targets(self):
        stage_mod = _load_mod("zizhan_esp_stage_pr2", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_pr2", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-pinned-raw-guards-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            userdata_file = self._init_fake_userdata(dev_root, total_mib=44)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", fat_size_mib=36)
            phys0 = 4 * 1024 * 1024
            total_size = 36 * 1024 * 1024
            mib = 1 << 20

            env_keys = ("FAKE_ADB_ROOT", "FAKE_ADB_LOG", "FAKE_PINALLOC_PHYS")
            old_env = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ["FAKE_PINALLOC_PHYS"] = str(phys0)
                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)

                # 1. Hard BOUNDS enforcement on raw_write_chunk / raw_read_chunk / raw_region_sha256
                bounds = (phys0, phys0 + total_size)
                one_mib = b"\x55" * mib
                for bad_phys in (0, mib, phys0 - mib, phys0 + total_size, phys0 + 4096):
                    with self.assertRaisesRegex(ValueError, "PINNED_RAW_BOUNDS_VIOLATION"):
                        transport.raw_write_chunk(
                            "/dev/block/by-name/userdata",
                            bad_phys,
                            one_mib,
                            bounds=bounds,
                        )
                with self.assertRaisesRegex(ValueError, "PINNED_RAW_BOUNDS_VIOLATION"):
                    transport.raw_write_chunk(
                        "/dev/block/by-name/userdata",
                        phys0 + total_size - mib,
                        b"\x55" * (2 * mib),
                        bounds=bounds,
                    )
                with self.assertRaisesRegex(ValueError, "refusing forbidden raw block target"):
                    transport.raw_write_chunk(
                        "/dev/block/by-name/boot_b",
                        phys0,
                        one_mib,
                        bounds=bounds,
                    )

                # 2. Forbidden non-esp targets blocked before touching device
                for bad_remote in (
                    "/data/hackios/root.img",
                    "/data/hackios/root-64g.img",
                    "/data/hackios/other.img",
                    "/dev/block/by-name/recovery_b",
                ):
                    with self.assertRaises(ValueError):
                        sync_mod.sync_esp_image(
                            img_path=img_v1,
                            mode="sync",
                            storage_backend="pinned-raw",
                            remote_path=bad_remote,
                            transport=transport,
                        )

                # 3. Fragmented multi-extent file hard-blocked
                pin_state = dev_root / ".pinalloc_state.json"
                pin_state.write_text(
                    json.dumps({
                        "/data/hackios/esp.img": {
                            "pin": 1,
                            "size": total_size,
                            "extents": [
                                {"logical": 0, "physical": phys0, "length": 18 * mib, "flags": 0},
                                {"logical": 18 * mib, "physical": phys0 + 20 * mib, "length": 18 * mib, "flags": 1},
                            ],
                        }
                    }),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "PINNED_RAW_FRAGMENTED"):
                    sync_mod.sync_esp_image(
                        img_path=img_v1,
                        mode="sync",
                        storage_backend="pinned-raw",
                        transport=transport,
                    )

                # 4. Unpinned (pin=0) file hard-blocked by default, recreated cleanly with recreate_unpinned=True
                esp_stub = dev_root / "data/hackios/esp.img"
                esp_stub.parent.mkdir(parents=True, exist_ok=True)
                esp_stub.write_bytes(b"")
                pin_state.write_text(
                    json.dumps({
                        "/data/hackios/esp.img": {
                            "pin": 0,
                            "size": total_size,
                            "extents": [{"logical": 0, "physical": phys0, "length": total_size, "flags": 1}],
                        }
                    }),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "PINNED_RAW_UNPINNED"):
                    sync_mod.sync_esp_image(
                        img_path=img_v1,
                        mode="sync",
                        storage_backend="pinned-raw",
                        transport=transport,
                    )

                rec = sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="sync",
                    storage_backend="pinned-raw",
                    recreate_unpinned=True,
                    transport=transport,
                )
                self.assertTrue(rec["ok"])
                self.assertTrue(rec["created"])
                self.assertTrue(rec["pinned"])
                with userdata_file.open("rb") as fh:
                    fh.seek(phys0)
                    self.assertEqual(hashlib.sha256(fh.read(total_size)).hexdigest(), rec["local_sha256"])
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_pinned_raw_readback_mismatch_triggers_in_place_rollback(self):
        stage_mod = _load_mod("zizhan_esp_stage_pr3", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_pr3", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-pinned-raw-rb-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            userdata_file = self._init_fake_userdata(dev_root, total_mib=44)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", cand_fill=b"\x11", fat_size_mib=36)
            _, img_v2 = self._build_esp_image(stage_mod, base, "v2", cand_fill=b"\x77", fat_size_mib=36)
            v1_sha = stage_mod.sha256_file(img_v1)
            phys0 = 4 * 1024 * 1024
            total_size = 36 * 1024 * 1024

            env_keys = (
                "FAKE_ADB_ROOT",
                "FAKE_ADB_LOG",
                "FAKE_PINALLOC_PHYS",
                "FAKE_ADB_CORRUPT_SHA_ONCE",
                "FAKE_ADB_CORRUPT_CHUNK_ONCE",
            )
            old_env = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ["FAKE_PINALLOC_PHYS"] = str(phys0)
                os.environ.pop("FAKE_ADB_CORRUPT_SHA_ONCE", None)
                os.environ.pop("FAKE_ADB_CORRUPT_CHUNK_ONCE", None)

                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)
                sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="sync",
                    storage_backend="pinned-raw",
                    transport=transport,
                )

                # 1. Whole-region SHA-256 mismatch -> automatic rollback using pre-write raw snapshots
                os.environ["FAKE_ADB_CORRUPT_SHA_ONCE"] = "1"
                with self.assertRaisesRegex(ValueError, r"REMOTE_SHA256_MISMATCH.*rolled_back=True"):
                    sync_mod.sync_esp_image(
                        img_path=img_v2,
                        mode="sync",
                        storage_backend="pinned-raw",
                        transport=transport,
                    )
                with userdata_file.open("rb") as fh:
                    fh.seek(phys0)
                    self.assertEqual(hashlib.sha256(fh.read(total_size)).hexdigest(), v1_sha)

                # 2. Single-chunk readback mismatch -> automatic rollback to v1
                os.environ.pop("FAKE_ADB_CORRUPT_SHA_ONCE", None)
                os.environ["FAKE_ADB_CORRUPT_CHUNK_ONCE"] = "1"
                with self.assertRaisesRegex(ValueError, r"RAW_CHUNK_READBACK_MISMATCH.*rolled_back=True"):
                    sync_mod.sync_esp_image(
                        img_path=img_v2,
                        mode="sync",
                        storage_backend="pinned-raw",
                        transport=transport,
                    )
                with userdata_file.open("rb") as fh:
                    fh.seek(phys0)
                    self.assertEqual(hashlib.sha256(fh.read(total_size)).hexdigest(), v1_sha)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    @staticmethod
    def _make_fake_aarch64_elf(dst: Path, *, marker: bytes = b"pinalloc 2 (f2fs-nocow-pin,allow-fragmented)\n") -> Path:
        hdr = bytearray(64)
        hdr[0:4] = b"\x7fELF"
        hdr[4] = 2  # ELFCLASS64
        hdr[5] = 1  # ELFDATA2LSB
        hdr[6] = 1  # EV_CURRENT
        struct.pack_into("<H", hdr, 16, 2)    # ET_EXEC
        struct.pack_into("<H", hdr, 18, 183)  # EM_AARCH64
        dst.write_bytes(bytes(hdr) + marker)
        return dst

    def test_pinned_raw_upgrades_outdated_pinalloc_and_fixes_pin0(self):
        stage_mod = _load_mod("zizhan_esp_stage_pr4", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_pr4", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-pinned-pinalloc-upg-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            userdata_file = self._init_fake_userdata(dev_root, total_mib=44)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", cand_fill=b"\x33", fat_size_mib=36)
            phys0 = 4 * 1024 * 1024
            total_size = 36 * 1024 * 1024

            # Seed an old 2026-10-30 pinalloc binary (lacks f2fs-nocow-pin / allow-fragmented)
            remote_pin = dev_root / "data/local/tmp/pinalloc"
            remote_pin.parent.mkdir(parents=True, exist_ok=True)
            remote_pin.write_bytes(b"\x7fELF" + b"\x00" * 60 + b"usage: pinalloc create PATH BYTES | pinalloc map PATH\n")

            # Existing healthy contiguous pinned esp.img (old pinalloc misreports pin=0!)
            esp_stub = dev_root / "data/hackios/esp.img"
            esp_stub.parent.mkdir(parents=True, exist_ok=True)
            esp_stub.write_bytes(b"")
            (dev_root / ".pinalloc_state.json").write_text(
                json.dumps({
                    "/data/hackios/esp.img": {
                        "pin": 1,
                        "size": total_size,
                        "extents": [{"logical": 0, "physical": phys0, "length": total_size, "flags": 4097}],
                    }
                }),
                encoding="utf-8",
            )

            new_pin_bin = self._make_fake_aarch64_elf(base / "pinalloc-v2")
            new_pin_sha = hashlib.sha256(new_pin_bin.read_bytes()).hexdigest()

            env_keys = ("FAKE_ADB_ROOT", "FAKE_ADB_LOG", "FAKE_PINALLOC_PHYS", "FAKE_PINALLOC_MISSING")
            old_env = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ["FAKE_PINALLOC_PHYS"] = str(phys0)
                os.environ.pop("FAKE_PINALLOC_MISSING", None)

                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)

                # 1. Without upgrade, old pinalloc returns pin=0 -> fails with PINNED_RAW_UNPINNED
                with self.assertRaisesRegex(ValueError, "PINNED_RAW_UNPINNED"):
                    sync_mod.sync_esp_image(
                        img_path=img_v1,
                        mode="sync",
                        storage_backend="pinned-raw",
                        auto_deploy_pinalloc=False,
                        transport=transport,
                    )

                # 2. If remote pinalloc is outdated and no local binary exists -> fails with PINALLOC_OUTDATED
                with self.assertRaisesRegex(RuntimeError, "PINALLOC_OUTDATED"):
                    transport.ensure_remote_pinalloc(sync_mod.DEFAULT_PINALLOC_BIN, local_bin=None)

                # 3. With local_pinalloc_bin provided -> pushes + chmod 755 + verifies -> pin=1 without recreating esp.img
                res = sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="sync",
                    storage_backend="pinned-raw",
                    local_pinalloc_bin=new_pin_bin,
                    transport=transport,
                )
                self.assertTrue(res["ok"])
                self.assertFalse(res["created"])
                self.assertTrue(res["pinned"])
                self.assertTrue(res["pinalloc_deploy"]["upgraded"])
                self.assertEqual(res["pinalloc_deploy"]["reason"], "outdated_caps")
                self.assertEqual(res["pinalloc_deploy"]["sha256"], new_pin_sha)
                self.assertEqual(hashlib.sha256(remote_pin.read_bytes()).hexdigest(), new_pin_sha)
                self.assertEqual(remote_pin.stat().st_mode & 0o777, 0o755)
                with userdata_file.open("rb") as fh:
                    fh.seek(phys0)
                    self.assertEqual(hashlib.sha256(fh.read(total_size)).hexdigest(), res["local_sha256"])

                # 4. Subsequent sync sees matching sha256 + caps -> no redundant push
                res2 = sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="sync",
                    storage_backend="pinned-raw",
                    local_pinalloc_bin=new_pin_bin,
                    transport=transport,
                )
                self.assertTrue(res2["ok"])
                self.assertFalse(res2["pinalloc_deploy"]["upgraded"])
                self.assertEqual(res2["pinalloc_deploy"]["reason"], "already_current")

                # 5. If host has clang+lld (e.g. Mac Studio), verify real source build produces ELF64 AArch64 with caps
                if sync_mod.find_aarch64_clang() is not None:
                    built = sync_mod.build_local_pinalloc(base / "built-pinalloc")
                    self.assertIsNotNone(built)
                    assert built is not None
                    built_path, built_sha = built
                    self.assertEqual(built_sha, sync_mod.validate_local_pinalloc_elf(built_path))
                    self.assertIn(b"f2fs-nocow-pin", built_path.read_bytes())
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_pinned_raw_fragmented_triggers_spacer_ladder_and_cleans_up(self):
        stage_mod = _load_mod("zizhan_esp_stage_pr5", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_pr5", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-pinned-spacer-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            userdata_file = self._init_fake_userdata(dev_root, total_mib=48)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", cand_fill=b"\x44", fat_size_mib=36)
            phys0 = 8 * 1024 * 1024
            total_size = 36 * 1024 * 1024
            mib = 1 << 20

            with userdata_file.open("rb") as fh:
                canary_before = fh.read(phys0)
                fh.seek(phys0 + total_size)
                canary_after = fh.read()

            # Pre-populate fragmented 6-extent esp.img mirroring real MIX Fold 2 state
            esp_stub = dev_root / "data/hackios/esp.img"
            esp_stub.parent.mkdir(parents=True, exist_ok=True)
            esp_stub.write_bytes(b"")
            (dev_root / ".pinalloc_state.json").write_text(
                json.dumps({
                    "/data/hackios/esp.img": {
                        "pin": 1,
                        "size": total_size,
                        "extents": [
                            {"logical": i * 6 * mib, "physical": (4 + i * 8) * mib, "length": 6 * mib, "flags": 4097 if i == 5 else 4096}
                            for i in range(6)
                        ],
                    }
                }),
                encoding="utf-8",
            )
            new_pin_bin = self._make_fake_aarch64_elf(base / "pinalloc-v2")

            env_keys = (
                "FAKE_ADB_ROOT",
                "FAKE_ADB_LOG",
                "FAKE_PINALLOC_PHYS",
                "FAKE_PINALLOC_FRAG_UNTIL_SPACER_GIB",
                "FAKE_PINALLOC_ALWAYS_FRAG",
                "FAKE_ADB_DATA_FREE_KIB",
            )
            old_env = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ["FAKE_PINALLOC_PHYS"] = str(phys0)
                os.environ["FAKE_PINALLOC_FRAG_UNTIL_SPACER_GIB"] = "4"
                os.environ.pop("FAKE_PINALLOC_ALWAYS_FRAG", None)
                os.environ["FAKE_ADB_DATA_FREE_KIB"] = str(64 * 1024 * 1024)  # 64 GiB free

                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)
                res = sync_mod.sync_esp_image(
                    img_path=img_v1,
                    mode="sync",
                    storage_backend="pinned-raw",
                    recreate_unpinned=True,
                    local_pinalloc_bin=new_pin_bin,
                    transport=transport,
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["created"])
                self.assertTrue(res["pinned"])
                self.assertTrue(res["spacer_used"])
                self.assertEqual([a["spacer_gib"] for a in res["spacer_attempts"]], [1, 4])
                self.assertFalse(res["spacer_attempts"][0]["succeeded"])
                self.assertTrue(res["spacer_attempts"][1]["succeeded"])
                self.assertEqual(res["userdata_phys_offset_bytes"], phys0)

                # Temporary spacer MUST be removed in finally (zero space leak)
                spacer_file = dev_root / "data/hackios/.esp-spacer.tmp"
                self.assertFalse(spacer_file.exists())
                pin_state = json.loads((dev_root / ".pinalloc_state.json").read_text(encoding="utf-8"))
                self.assertNotIn("/data/hackios/.esp-spacer.tmp", pin_state)

                # Audit log confirms --allow-fragmented only targeted .esp-spacer.tmp and never root*.img
                records = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                shell_cmds = [" ".join(rec["args"][1:]) for rec in records if rec["args"] and rec["args"][0] == "shell"]
                allow_frag_cmds = [c for c in shell_cmds if "--allow-fragmented" in c]
                self.assertEqual(len(allow_frag_cmds), 2)
                for c in allow_frag_cmds:
                    self.assertIn("/data/hackios/.esp-spacer.tmp", c)
                    self.assertNotIn("root.img", c)
                    self.assertNotIn("root-64g.img", c)
                self.assertTrue(any("rm -f /data/hackios/.esp-spacer.tmp && sync" in c for c in shell_cmds))

                with userdata_file.open("rb") as fh:
                    self.assertEqual(fh.read(phys0), canary_before)
                    self.assertEqual(hashlib.sha256(fh.read(total_size)).hexdigest(), res["local_sha256"])
                    self.assertEqual(fh.read(), canary_after)

                # Also verify finally ALWAYS deletes .esp-spacer.tmp even when all spacer rungs fail
                esp_stub.unlink(missing_ok=True)
                (dev_root / ".pinalloc_state.json").write_text("{}", encoding="utf-8")
                os.environ["FAKE_PINALLOC_ALWAYS_FRAG"] = "1"
                with self.assertRaisesRegex(ValueError, "PINNED_RAW_FRAGMENTED_AFTER_SPACER"):
                    sync_mod.sync_esp_image(
                        img_path=img_v1,
                        mode="sync",
                        storage_backend="pinned-raw",
                        recreate_unpinned=True,
                        local_pinalloc_bin=new_pin_bin,
                        spacer_ladder_gib=(1, 4),
                        transport=transport,
                    )
                self.assertFalse(spacer_file.exists())
                pin_state_after = json.loads((dev_root / ".pinalloc_state.json").read_text(encoding="utf-8"))
                self.assertNotIn("/data/hackios/.esp-spacer.tmp", pin_state_after)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_pinned_raw_spacer_rejects_insufficient_disk_space_and_forbidden_paths(self):
        stage_mod = _load_mod("zizhan_esp_stage_pr6", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_pr6", "tools/zizhan/mac/esp-sync.py")

        # 1. df -Pk parser unit checks
        sample_df = (
            "Filesystem     1024-blocks      Used Available Capacity Mounted on\n"
            "/dev/block/dm-42 484792300 123456789 361335511      26% /data\n"
        )
        self.assertEqual(sync_mod.parse_df_pk_available_bytes(sample_df), 361335511 * 1024)
        with self.assertRaises(RuntimeError):
            sync_mod.parse_df_pk_available_bytes("Filesystem 1024-blocks Used Available\n")

        # 2. Spacer path hard-lock rejects root/boot/esp/other paths
        self.assertEqual(
            sync_mod.validate_esp_spacer_path("/data/hackios/.esp-spacer.tmp"),
            "/data/hackios/.esp-spacer.tmp",
        )
        for bad_spacer in (
            "/data/hackios/root.img",
            "/data/hackios/root-64g.img",
            "/data/hackios/esp.img",
            "/data/local/tmp/.esp-spacer.tmp",
            "/dev/block/by-name/boot_a",
            "/data/hackios/../.esp-spacer.tmp",
        ):
            with self.assertRaises(ValueError):
                sync_mod.validate_esp_spacer_path(bad_spacer)

        # 3. Insufficient /data free space (< spacer + 4 GiB) refuses spacer allocation before creating filler
        with tempfile.TemporaryDirectory(prefix="zizhan-pinned-nospace-") as td:
            base = Path(td)
            fake_adb, dev_root, log_file = self._make_fake_adb(base)
            self._init_fake_userdata(dev_root, total_mib=44)
            _, img_v1 = self._build_esp_image(stage_mod, base, "v1", fat_size_mib=36)
            new_pin_bin = self._make_fake_aarch64_elf(base / "pinalloc-v2")

            env_keys = (
                "FAKE_ADB_ROOT",
                "FAKE_ADB_LOG",
                "FAKE_PINALLOC_FRAG_UNTIL_SPACER_GIB",
                "FAKE_ADB_DATA_FREE_KIB",
            )
            old_env = {k: os.environ.get(k) for k in env_keys}
            try:
                os.environ["FAKE_ADB_ROOT"] = str(dev_root)
                os.environ["FAKE_ADB_LOG"] = str(log_file)
                os.environ["FAKE_PINALLOC_FRAG_UNTIL_SPACER_GIB"] = "1"
                # 4 GiB free < 1 GiB spacer + 4 GiB headroom (5 GiB required)
                os.environ["FAKE_ADB_DATA_FREE_KIB"] = str(4 * 1024 * 1024)

                transport = sync_mod.AdbTransport(adb_bin=str(fake_adb), use_su=True)
                with self.assertRaisesRegex(ValueError, "PINNED_RAW_SPACER_INSUFFICIENT_SPACE"):
                    sync_mod.sync_esp_image(
                        img_path=img_v1,
                        mode="sync",
                        storage_backend="pinned-raw",
                        recreate_unpinned=True,
                        local_pinalloc_bin=new_pin_bin,
                        transport=transport,
                    )

                self.assertFalse((dev_root / "data/hackios/.esp-spacer.tmp").exists())
                records = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
                shell_cmds = [" ".join(rec["args"][1:]) for rec in records if rec["args"] and rec["args"][0] == "shell"]
                self.assertFalse(any("--allow-fragmented" in c for c in shell_cmds))
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_preflight_extended_max_autoreset_passthrough_and_hard_cap(self):
        stage_mod = _load_mod("zizhan_esp_stage_ar", "tools/zizhan/mac/zizhan-esp-stage.py")
        sync_mod = _load_mod("zizhan_esp_sync_ar", "tools/zizhan/mac/esp-sync.py")
        with tempfile.TemporaryDirectory(prefix="zizhan-sync-ar7800-") as td:
            base = Path(td)
            prev_env = os.environ.get("ZIZHAN_MAX_UNATTENDED_AUTORESET")
            try:
                os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = "8100"
                stage_dir, img_7800 = self._build_esp_image(
                    stage_mod,
                    base,
                    "ar7800",
                    boot_args="-v keepsyms=1 cpus=8 zizhan_pulse_dry=1 zizhan_haptics_dry=1 pong_autoreset=7800",
                    fat_size_mib=36,
                )

                # Build a forged pong_autoreset=8200 FAT32 image with matching manifest hash
                stage_8200 = base / "staged-ar8200"
                import shutil
                shutil.copytree(stage_dir, stage_8200)
                toml_p = stage_8200 / "EFI/UniXNU/unixnu.toml"
                toml_p.write_text(
                    toml_p.read_text(encoding="utf-8").replace("pong_autoreset=7800", "pong_autoreset=8200"),
                    encoding="utf-8",
                )
                man_p = stage_8200 / "esp-manifest.json"
                man = json.loads(man_p.read_text(encoding="utf-8"))
                man["files"]["EFI/UniXNU/unixnu.toml"] = {
                    "bytes": toml_p.stat().st_size,
                    "sha256": stage_mod.sha256_file(toml_p),
                }
                man_p.write_text(json.dumps(man, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                img_8200 = base / "esp-ar8200.img"
                stage_mod.pack_fat32_esp_image(
                    stage_8200, img_8200, fat_size_mib=36, strict_macho=True, verify_after_pack=False
                )

                # 1. Unset env -> default 3600s cap refuses pong_autoreset=7800
                os.environ.pop("ZIZHAN_MAX_UNATTENDED_AUTORESET", None)
                with self.assertRaisesRegex(ValueError, r"\[60, 3600\].*7800"):
                    sync_mod.preflight_local_esp_image(img_7800, env={})

                # 2. ZIZHAN_MAX_UNATTENDED_AUTORESET=8100 -> preflight & dry-run pass for 7800
                ok_pre = sync_mod.preflight_local_esp_image(
                    img_7800,
                    env={"ZIZHAN_MAX_UNATTENDED_AUTORESET": "8100"},
                )
                self.assertTrue(ok_pre["ok"])
                ok_dry = sync_mod.sync_esp_image(
                    img_path=img_7800,
                    mode="dry-run",
                    env={"ZIZHAN_MAX_UNATTENDED_AUTORESET": "8100"},
                )
                self.assertTrue(ok_dry["ok"])
                self.assertFalse(ok_dry["writes_performed"])

                # 3. pong_autoreset=8200 or ZIZHAN_MAX_UNATTENDED_AUTORESET=8200 refused by hard cap 8100
                with self.assertRaisesRegex(ValueError, r"\[60, 8100\].*8200"):
                    sync_mod.preflight_local_esp_image(
                        img_8200,
                        env={"ZIZHAN_MAX_UNATTENDED_AUTORESET": "8100"},
                    )
                with self.assertRaisesRegex(ValueError, r"8200.*\[60, 8100\]"):
                    sync_mod.preflight_local_esp_image(
                        img_7800,
                        env={"ZIZHAN_MAX_UNATTENDED_AUTORESET": "8200"},
                    )
            finally:
                if prev_env is None:
                    os.environ.pop("ZIZHAN_MAX_UNATTENDED_AUTORESET", None)
                else:
                    os.environ["ZIZHAN_MAX_UNATTENDED_AUTORESET"] = prev_env


if __name__ == "__main__":
    unittest.main()
