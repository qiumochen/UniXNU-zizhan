#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Local decrypted-IPA static preflight, live sandbox runner, and compatibility matrix tracker.

Pure Python 3 standard library, host-only, zero kernel or userland modifications.

Strict compliance & safety invariants:
  1. Reads `.ipa` inputs strictly from `--ipa` / `--ipa-dir` / `ZIZHAN_IPA_DIR` /
     `$ZIZHAN_SRC/work/ipa-compat/ipas/`.
  2. Enforces a hard Repo-Write Guard: refuses to write any work dir, report, or compatibility
     matrix inside the Git repository tree (`REPO`).
  3. Streams ZIP inspection in memory; rejects path traversal (`..`, leading `/`, `\\`) and
     ZIP symlinks (`S_IFLNK`) before touching member payloads.
  4. Never equates HTTP upload 200 or absence of crash logs with `PASS`: requires `INSTALL ok=1`,
     full survival window, valid non-black/non-flat PNG screenshot entropy, and zero redlines.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Sequence
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

REPO = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
MAC_DIR = Path(__file__).resolve().parent

MATRIX_SCHEMA = "zizhan-ipa-compat-matrix-v1"
PREFLIGHT_SCHEMA = "zizhan-ipa-preflight-v1"
RUN_SCHEMA = "zizhan-ipa-run-v1"

TARGET_MAX_OS = (18, 7, 10)

MH_MAGIC = 0xFEEDFACE
MH_CIGAM = 0xCEFAEDFE
MH_MAGIC_64 = 0xFEEDFACF
MH_CIGAM_64 = 0xCFFAEDFE
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
CPU_TYPE_ARM64 = 0x0100000C
CPU_TYPE_X86_64 = 0x01000007

MAX_PLIST_READ_BYTES = 8 * 1024 * 1024
MAX_MACHO_READ_BYTES = 512 * 1024 * 1024
MAX_PNG_DIMENSION = 16384
MAX_PNG_DECOMPRESSED_BYTES = 256 * 1024 * 1024
MACHO_MAGICS_4B = frozenset(
    {
        struct.pack("<I", MH_MAGIC),
        struct.pack("<I", MH_CIGAM),
        struct.pack("<I", MH_MAGIC_64),
        struct.pack("<I", MH_CIGAM_64),
        struct.pack(">I", FAT_MAGIC),
        struct.pack(">I", FAT_MAGIC_64),
    }
)

LC_SEGMENT_64 = 0x19
LC_CODE_SIGNATURE = 0x1D
LC_ENCRYPTION_INFO = 0x21
LC_VERSION_MIN_IPHONEOS = 0x25
LC_ENCRYPTION_INFO_64 = 0x2C
LC_BUILD_VERSION = 0x32
LC_LOAD_DYLIB = 0x0C
LC_LOAD_WEAK_DYLIB = 0x80000018
LC_RPATH = 0x8000001C
LC_REEXPORT_DYLIB = 0x8000001F
LC_LAZY_LOAD_DYLIB = 0x20

CSMAGIC_SUPERBLOB = 0xFADE0CC0
CSMAGIC_CODEDIRECTORY = 0xFADE0C02
CSMAGIC_EMBEDDED_ENTITLEMENTS = 0xFADE7171
CSMAGIC_EMBEDDED_DER_ENTITLEMENTS = 0xFADE7172

PNG_SIG = b"\x89PNG\r\n\x1a\n"

VERDICT_CODES = (
    "PASS_ALIVE_RENDERED",
    "WARN_BLACK_OR_FROZEN",
    "FAIL_ENCRYPTED_IPA",
    "FAIL_ARCH_OR_MIN_OS",
    "FAIL_CODESIGN_PADDING",
    "FAIL_ENTITLEMENT_SANDBOX",
    "FAIL_JETSAM_OOM",
    "FAIL_DYLD_PRIVATE_SYMBOL",
    "FAIL_METAL_GPU",
    "FAIL_MEDIA_CAMERA_SENSOR",
)

PRIVATE_IPV4_RE = re.compile(
    r"(?<![\d.])(?:10(?:\.\d{1,3}){3}"
    r"|192" + r"\.168(?:\.\d{1,3}){2}"
    r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])"
)
HOST_HOME_PATH_RE = re.compile(
    chr(47) + r"(?:Users|home)" + chr(47) + r"[^/\s\"':]+"
)
BUILDER_TAG_RE = re.compile(r";\s*[A-Za-z0-9._-]+:ios-obj/")


def assert_outside_repo(path: Path | str | None, role: str = "output") -> Path | None:
    """Hard Repo-Write Guard: reject any output/work path inside the Git repository."""
    if path is None or str(path) == "":
        return None
    p = Path(path)
    resolved = p.resolve()
    repo_resolved = REPO.resolve()
    if resolved == repo_resolved or repo_resolved in resolved.parents:
        raise SystemExit(
            f"SECURITY_ERROR: IPA compatibility {role} path must stay outside the git repository"
        )
    return p


def _load_sibling_module(module_name: str, filename: str) -> Any:
    mod_path = MAC_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, mod_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def scrub_text(text: str, src: Path, extra_secrets: Sequence[str] = ()) -> str:
    out = text
    env_tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    for sec in (*extra_secrets, env_tok):
        if sec and len(sec) >= 4:
            out = out.replace(sec, "<REDACTED_TOKEN>")
    repo_s = str(REPO)
    src_s = str(src)
    if repo_s:
        out = out.replace(repo_s, "$REPO")
    if src_s:
        out = out.replace(src_s, "$ZIZHAN_SRC")
    home_s = str(Path.home())
    if home_s and home_s != "/":
        out = out.replace(home_s, "$HOME")

    out = HOST_HOME_PATH_RE.sub("$HOME", out)
    out = BUILDER_TAG_RE.sub("; <BUILDER>:ios-obj/", out)
    try:
        cur_user = getpass.getuser().strip()
    except Exception:
        cur_user = ""
    if cur_user and len(cur_user) >= 2 and cur_user not in ("root", "runner", "ubuntu"):
        out = re.sub(rf"\b{re.escape(cur_user)}\b", "<USER>", out)

    out = PRIVATE_IPV4_RE.sub("<LAN_IP>", out)
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(262144)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sanitize_slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-")
    return s or "app"


def _parse_os_version(ver_s: str) -> tuple[int, int, int]:
    nums = [int(x) for x in re.findall(r"\d+", ver_s or "")[:3]]
    while len(nums) < 3:
        nums.append(0)
    return nums[0], nums[1], nums[2]


class _ZipMemberTooLargeError(ValueError):
    """Raised when a ZIP entry exceeds its bounded decompression limit (zip-bomb / OOM guard)."""


def _read_zip_member_bounded(zf: zipfile.ZipFile, member: str, max_bytes: int) -> bytes:
    """Stream-read a ZIP member with a hard decompressed byte cap to guard against zip-bombs and OOM."""
    zi = zf.getinfo(member)
    if zi.file_size > max_bytes:
        raise _ZipMemberTooLargeError(f"{member} declared {zi.file_size}B > {max_bytes}B")
    chunks: list[bytes] = []
    total = 0
    with zf.open(zi, "r") as fh:
        while True:
            buf = fh.read(262144)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise _ZipMemberTooLargeError(f"{member} stream > {max_bytes}B")
            chunks.append(buf)
    return b"".join(chunks)


def _peek_zip_magic(zf: zipfile.ZipFile, member: str) -> bytes:
    """Read only the first 4 bytes of a ZIP entry to detect Mach-O magic without loading large assets."""
    try:
        with zf.open(member, "r") as fh:
            return fh.read(4)
    except (KeyError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError):
        return b""


def _check_zip_safety(zf: zipfile.ZipFile) -> tuple[bool, str]:
    """Validate every ZIP entry against path traversal, symlinks, and special device nodes before reading."""
    for zi in zf.infolist():
        fn = zi.filename
        if not fn or fn.startswith("/") or "\\" in fn or re.match(r"^[A-Za-z]:", fn):
            return False, f"ZIP_PATH_TRAVERSAL:{fn[:80]}"
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in fn):
            return False, "ZIP_CONTROL_CHAR_IN_NAME"
        parts = fn.split("/")
        if any(seg == ".." for seg in parts):
            return False, f"ZIP_PATH_TRAVERSAL:{fn[:80]}"
        unix_type = (zi.external_attr >> 16) & 0o170000
        if unix_type == 0o120000:
            return False, f"ZIP_SYMLINK_FORBIDDEN:{fn[:80]}"
        if unix_type in (0o010000, 0o020000, 0o060000, 0o140000):
            return False, f"ZIP_SPECIAL_NODE_FORBIDDEN:{fn[:80]}"
    return True, "ok"


def check_disk_free_for_ipa(dst_dir: Path, ipa_bytes: int) -> tuple[bool, int, int]:
    """Check free space on dst_dir against 2.5x archive size + 128 MiB headroom (UAT-58)."""
    headroom = 128 * 1024 * 1024
    required = (ipa_bytes * 2) + (ipa_bytes // 2) + headroom
    probe = dst_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    st = os.statvfs(str(probe))
    avail = int(st.f_bavail) * int(st.f_frsize)
    return (avail >= required), avail, required


def _scan_macho64_cryptid(slice_data: bytes) -> int:
    """Lightweight scan of a Thin 64-bit Mach-O slice for non-zero FairPlay cryptid."""
    if len(slice_data) < 32:
        return 0
    magic, _, _, _, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IIIIIIII", slice_data, 0)
    if magic != MH_MAGIC_64 or 32 + sizeofcmds > len(slice_data):
        return 0
    off = 32
    end = 32 + sizeofcmds
    max_cryptid = 0
    for _ in range(ncmds):
        if off + 8 > end:
            break
        cmd, cmdsize = struct.unpack_from("<II", slice_data, off)
        if cmdsize < 8 or off + cmdsize > end:
            break
        if cmd in (LC_ENCRYPTION_INFO_64, LC_ENCRYPTION_INFO) and cmdsize >= 20:
            _, _, cryptid = struct.unpack_from("<III", slice_data, off + 8)
            if cryptid != 0:
                max_cryptid = max(max_cryptid, int(cryptid))
        off += cmdsize
    return max_cryptid


def inspect_macho_bytes(data: bytes, relpath: str) -> dict[str, Any]:
    """Inspect a Thin or Fat Mach-O buffer for arm64, `cryptid==0`, code signature, and dylibs."""
    res: dict[str, Any] = {
        "path": relpath,
        "is_macho": False,
        "is_fat": False,
        "has_arm64": False,
        "is_arm64e": False,
        "cryptid": 0,
        "signed": False,
        "code_sig_page_bytes": None,
        "cd_ident": None,
        "can_adhoc_sign_4k": False,
        "header_pad_bytes": 0,
        "entitlement_keys": [],
        "linked_dylibs": [],
        "rpaths": [],
        "sdk_version": None,
        "platform": None,
        "non_ios_platform": None,
        "error": None,
    }
    if len(data) < 32:
        return res

    be_magic = struct.unpack_from(">I", data, 0)[0]
    le_magic = struct.unpack_from("<I", data, 0)[0]

    arm64_slice: bytes | None = None
    extra_arm64_slices: list[bytes] = []
    if le_magic == MH_MAGIC_64:
        res["is_macho"] = True
        cputype, cpusubtype = struct.unpack_from("<II", data, 4)
        if cputype == CPU_TYPE_ARM64:
            res["has_arm64"] = True
            res["is_arm64e"] = (cpusubtype & 0xFF) == 2
            arm64_slice = data
        else:
            res["error"] = f"NO_ARM64_SLICE:cputype=0x{cputype:x}"
            return res
    elif le_magic in (MH_MAGIC, MH_CIGAM, MH_CIGAM_64):
        res["is_macho"] = True
        res["error"] = "NO_ARM64_SLICE:32bit_or_swapped"
        return res
    elif be_magic in (FAT_MAGIC, FAT_MAGIC_64):
        res["is_macho"] = True
        res["is_fat"] = True
        nfat = struct.unpack_from(">I", data, 4)[0]
        entry_size = 20 if be_magic == FAT_MAGIC else 32
        if nfat == 0 or nfat > 64:
            res["error"] = f"CORRUPT_FAT_HEADER:nfat={nfat}"
            return res
        fat_hdr_end = 8 + nfat * entry_size
        if fat_hdr_end > len(data):
            res["error"] = "TRUNCATED_FAT_HEADER"
            return res
        pos = 8
        valid_arm64_cands: list[tuple[int, bytes]] = []
        corrupt_arm64_slice = False
        for _ in range(nfat):
            if be_magic == FAT_MAGIC:
                cputype, cpusubtype, offset, size, _ = struct.unpack_from(">IIIII", data, pos)
            else:
                cputype, cpusubtype, offset, size, _, _ = struct.unpack_from(">IIQQII", data, pos)
            pos += entry_size
            if cputype == CPU_TYPE_ARM64:
                if offset < fat_hdr_end or size < 32 or offset + size > len(data):
                    corrupt_arm64_slice = True
                    continue
                valid_arm64_cands.append((cpusubtype & 0xFF, data[offset : offset + size]))
        if not valid_arm64_cands:
            res["error"] = "CORRUPT_FAT_SLICE_BOUNDS" if corrupt_arm64_slice else "NO_ARM64_SLICE:fat_missing_arm64"
            return res
        # Prefer standard arm64 (subtype 0) over arm64e (subtype 2) when both slices exist
        # so universal arm64+arm64e binaries do not false-warn WARN_ARM64E_ABI; still scan all
        # arm64* slices for FairPlay cryptid != 0.
        chosen_idx = next((i for i, (sub, _) in enumerate(valid_arm64_cands) if sub == 0), 0)
        chosen_sub, arm64_slice = valid_arm64_cands[chosen_idx]
        extra_arm64_slices = [sl for i, (_, sl) in enumerate(valid_arm64_cands) if i != chosen_idx]
        res["has_arm64"] = True
        res["is_arm64e"] = chosen_sub == 2
    else:
        return res

    if len(arm64_slice) < 32:
        res["error"] = "TRUNCATED_MACHO_SLICE"
        return res

    magic, slice_cputype, _, _, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IIIIIIII", arm64_slice, 0)
    if magic != MH_MAGIC_64 or slice_cputype != CPU_TYPE_ARM64 or 32 + sizeofcmds > len(arm64_slice):
        res["error"] = "CORRUPT_MACHO_COMMANDS"
        return res

    off = 32
    min_sect_off: int | None = None
    cs_range: tuple[int, int] | None = None
    dylibs: list[tuple[str, bool]] = []
    rpaths: list[str] = []

    for _ in range(ncmds):
        if off + 8 > 32 + sizeofcmds:
            res["error"] = "CORRUPT_LOAD_COMMAND"
            return res
        cmd, cmdsize = struct.unpack_from("<II", arm64_slice, off)
        if cmdsize < 8 or off + cmdsize > 32 + sizeofcmds:
            res["error"] = "CORRUPT_LOAD_COMMAND"
            return res
        if cmd == LC_SEGMENT_64 and cmdsize >= 72:
            nsects = struct.unpack_from("<I", arm64_slice, off + 64)[0]
            if nsects > (cmdsize - 72) // 80:
                res["error"] = "CORRUPT_LOAD_COMMAND"
                return res
            for s_idx in range(nsects):
                s_pos = off + 72 + s_idx * 80
                sect_fileoff = struct.unpack_from("<I", arm64_slice, s_pos + 48)[0]
                sect_size = struct.unpack_from("<Q", arm64_slice, s_pos + 40)[0]
                if sect_fileoff > 0 and sect_size > 0:
                    min_sect_off = sect_fileoff if min_sect_off is None else min(min_sect_off, sect_fileoff)
        elif cmd in (LC_ENCRYPTION_INFO_64, LC_ENCRYPTION_INFO) and cmdsize >= 20:
            _, _, cryptid = struct.unpack_from("<III", arm64_slice, off + 8)
            if cryptid != 0:
                res["cryptid"] = int(cryptid)
        elif cmd == LC_CODE_SIGNATURE and cmdsize >= 16:
            cs_off, cs_size = struct.unpack_from("<II", arm64_slice, off + 8)
            cs_range = (cs_off, cs_size)
        elif cmd == LC_BUILD_VERSION and cmdsize >= 24:
            plat_raw, _minos_raw, sdk_raw = struct.unpack_from("<III", arm64_slice, off + 8)
            if plat_raw != 0:
                res["platform"] = int(plat_raw)
                # PLATFORM_IOS == 2; reject simulator/macOS/tvOS/watchOS/visionOS arm64 slices (DU-562)
                if plat_raw != 2:
                    res["non_ios_platform"] = int(plat_raw)
            if sdk_raw != 0:
                res["sdk_version"] = f"{(sdk_raw >> 16) & 0xFFFF}.{(sdk_raw >> 8) & 0xFF}.{sdk_raw & 0xFF}"
        elif cmd == LC_VERSION_MIN_IPHONEOS and cmdsize >= 16:
            sdk_raw = struct.unpack_from("<I", arm64_slice, off + 12)[0]
            if sdk_raw != 0 and res["sdk_version"] is None:
                res["sdk_version"] = f"{(sdk_raw >> 16) & 0xFFFF}.{(sdk_raw >> 8) & 0xFF}.{sdk_raw & 0xFF}"
        elif cmd == LC_RPATH and cmdsize >= 12:
            str_off = struct.unpack_from("<I", arm64_slice, off + 8)[0]
            if 12 <= str_off < cmdsize:
                raw_rp = arm64_slice[off + str_off : off + cmdsize].split(b"\x00", 1)[0]
                rpaths.append(raw_rp.decode("utf-8", errors="replace"))
        elif cmd in (LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_LAZY_LOAD_DYLIB) and cmdsize >= 24:
            str_off = struct.unpack_from("<I", arm64_slice, off + 8)[0]
            if 8 <= str_off < cmdsize:
                raw_p = arm64_slice[off + str_off : off + cmdsize].split(b"\x00", 1)[0]
                is_weak = cmd == LC_LOAD_WEAK_DYLIB
                dylibs.append((raw_p.decode("utf-8", errors="replace"), is_weak))
        off += cmdsize

    for extra_sl in extra_arm64_slices:
        extra_cid = _scan_macho64_cryptid(extra_sl)
        if extra_cid != 0:
            res["cryptid"] = max(int(res["cryptid"]), extra_cid)

    hdr_end = 32 + sizeofcmds
    if min_sect_off is not None and min_sect_off >= hdr_end:
        res["header_pad_bytes"] = min_sect_off - hdr_end
    else:
        res["header_pad_bytes"] = max(0, len(arm64_slice) - hdr_end)

    if cs_range is not None:
        res["signed"] = True
        res["can_adhoc_sign_4k"] = True
        cs_off, cs_size = cs_range
        if cs_off + cs_size <= len(arm64_slice) and cs_size >= 12:
            sb = arm64_slice[cs_off : cs_off + cs_size]
            sb_magic, _, sb_count = struct.unpack_from(">III", sb, 0)
            if sb_magic == CSMAGIC_SUPERBLOB:
                for idx in range(min(sb_count, 32)):
                    idx_pos = 12 + idx * 8
                    if idx_pos + 8 > len(sb):
                        break
                    _, b_off = struct.unpack_from(">II", sb, idx_pos)
                    if b_off + 8 > len(sb):
                        continue
                    b_magic, b_len = struct.unpack_from(">II", sb, b_off)
                    if b_magic == CSMAGIC_CODEDIRECTORY and b_off + 40 <= len(sb):
                        page_shift = sb[b_off + 39] if sb[b_off + 39] > 0 else sb[b_off + 36]
                        res["code_sig_page_bytes"] = (1 << page_shift) if 0 < page_shift <= 20 else 0
                        ident_off = struct.unpack_from(">I", sb, b_off + 20)[0]
                        if 40 <= ident_off < b_len and b_off + ident_off < len(sb):
                            raw_id = sb[b_off + ident_off : min(b_off + b_len, len(sb))].split(b"\x00", 1)[0]
                            if raw_id:
                                res["cd_ident"] = raw_id.decode("utf-8", errors="replace")
                    elif b_magic == CSMAGIC_CODEDIRECTORY and b_off + 37 <= len(sb):
                        page_shift = sb[b_off + 36]
                        res["code_sig_page_bytes"] = (1 << page_shift) if 0 < page_shift <= 20 else 0
                    elif b_magic == CSMAGIC_EMBEDDED_ENTITLEMENTS and b_off + b_len <= len(sb) and b_len > 8:
                        ent_xml = sb[b_off + 8 : b_off + b_len]
                        try:
                            ent_obj = plistlib.loads(ent_xml)
                            if isinstance(ent_obj, dict):
                                res["entitlement_keys"] = sorted(str(k) for k in ent_obj.keys())
                        except Exception:
                            pass
    else:
        res["signed"] = False
        # ZizhanInstaller can synthesize LC_CODE_SIGNATURE in-place only on Thin arm64 with >= 16 B pad
        res["can_adhoc_sign_4k"] = (not res["is_fat"]) and (res["header_pad_bytes"] >= 16)

    res["linked_dylibs"] = [{"path": p, "weak": w} for p, w in dylibs]
    res["rpaths"] = rpaths
    return res


def _find_arm64_slice_span(data: bytes) -> tuple[int, int] | None:
    """Return (offset, size) of the 64-bit arm64 slice in a Thin or Universal FAT Mach-O."""
    if len(data) < 32:
        return None
    le_magic = struct.unpack_from("<I", data, 0)[0]
    be_magic = struct.unpack_from(">I", data, 0)[0]
    if le_magic == MH_MAGIC_64:
        cputype = struct.unpack_from("<I", data, 4)[0]
        return (0, len(data)) if cputype == CPU_TYPE_ARM64 else None
    if be_magic in (FAT_MAGIC, FAT_MAGIC_64):
        nfat = struct.unpack_from(">I", data, 4)[0]
        entry_size = 20 if be_magic == FAT_MAGIC else 32
        if nfat == 0 or nfat > 64 or 8 + nfat * entry_size > len(data):
            return None
        hdr_end = 8 + nfat * entry_size
        pos = 8
        for _ in range(nfat):
            if be_magic == FAT_MAGIC:
                cputype, _sub, offset, size, _ = struct.unpack_from(">IIIII", data, pos)
            else:
                cputype, _sub, offset, size, _, _ = struct.unpack_from(">IIQQII", data, pos)
            pos += entry_size
            if cputype == CPU_TYPE_ARM64:
                if offset < hdr_end or size < 32 or offset + size > len(data):
                    return None
                if struct.unpack_from("<I", data, offset)[0] != MH_MAGIC_64:
                    return None
                return (offset, size)
    return None


def inject_macho_rpath_bytes(data: bytes, rpath: str = "/usr/lib/swift") -> tuple[bytes, bool, str]:
    """Inject an 8-byte-aligned LC_RPATH into a 64-bit arm64 Mach-O header padding in-place (UAT-54).

    Returns (new_bytes, injected, status_code) where status_code is one of:
    INJECTED, ALREADY_PRESENT, NO_HEADER_SPACE, NOT_ARM64_MACHO, CORRUPT_MACHO.
    On any error or insufficient padding, returns original `data` completely unmodified.
    """
    if not rpath or len(rpath.encode("utf-8")) > 256:
        return data, False, "INVALID_RPATH"
    span = _find_arm64_slice_span(data)
    if span is None:
        return data, False, "NOT_ARM64_MACHO"
    slice_off, slice_len = span
    sl = data[slice_off : slice_off + slice_len]
    magic, cputype, _, _, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IIIIIIII", sl, 0)
    if magic != MH_MAGIC_64 or cputype != CPU_TYPE_ARM64 or ncmds > 4096 or 32 + sizeofcmds > slice_len:
        return data, False, "CORRUPT_MACHO"

    rpath_bytes = rpath.encode("utf-8")
    off = 32
    end = 32 + sizeofcmds
    min_data_off = slice_len
    for _ in range(ncmds):
        if off + 8 > end:
            return data, False, "CORRUPT_MACHO"
        cmd, cmdsize = struct.unpack_from("<II", sl, off)
        if cmdsize < 8 or off + cmdsize > end:
            return data, False, "CORRUPT_MACHO"
        if cmd == LC_RPATH and cmdsize >= 12:
            str_off = struct.unpack_from("<I", sl, off + 8)[0]
            if 12 <= str_off < cmdsize:
                existing = sl[off + str_off : off + cmdsize].split(b"\x00", 1)[0]
                if existing == rpath_bytes:
                    return data, False, "ALREADY_PRESENT"
        elif cmd == LC_SEGMENT_64 and cmdsize >= 72:
            seg_fileoff, seg_filesize = struct.unpack_from("<QQ", sl, off + 40)
            if seg_fileoff > 0 and seg_filesize > 0:
                min_data_off = min(min_data_off, seg_fileoff)
            nsects = struct.unpack_from("<I", sl, off + 64)[0]
            if nsects > (cmdsize - 72) // 80:
                return data, False, "CORRUPT_MACHO"
            for s_idx in range(nsects):
                s_pos = off + 72 + s_idx * 80
                sect_size = struct.unpack_from("<Q", sl, s_pos + 40)[0]
                sect_off = struct.unpack_from("<I", sl, s_pos + 48)[0]
                if sect_off > 0 and sect_size > 0:
                    min_data_off = min(min_data_off, sect_off)
        off += cmdsize

    new_cmdsize = ((12 + len(rpath_bytes) + 1) + 7) & ~7
    if end + new_cmdsize > min_data_off or end + new_cmdsize > slice_len:
        return data, False, "NO_HEADER_SPACE"

    mut = bytearray(data)
    cmd_payload = struct.pack("<III", LC_RPATH, new_cmdsize, 12) + rpath_bytes
    cmd_payload += b"\x00" * (new_cmdsize - len(cmd_payload))
    mut[slice_off + end : slice_off + end + new_cmdsize] = cmd_payload
    struct.pack_into("<II", mut, slice_off + 16, ncmds + 1, sizeofcmds + new_cmdsize)
    return bytes(mut), True, "INJECTED"


def resign_macho_adhoc_4k_bytes(data: bytes, ident: str) -> bytes:
    """Re-sign a Thin 64-bit arm64 Mach-O with a valid 4 KiB SHA-256 Ad-hoc CodeSignature (UAT-54).

    Preserves embedded XML (0xfade7171) and DER (0xfade7172) entitlements when present.
    """
    if len(data) < 64:
        raise ValueError("Mach-O too small to sign")
    magic, cputype, _, filetype, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IIIIIIII", data, 0)
    if magic != MH_MAGIC_64 or cputype != CPU_TYPE_ARM64 or ncmds > 4096 or 32 + sizeofcmds > len(data):
        raise ValueError("Not a valid thin arm64 Mach-O")

    off = 32
    end = 32 + sizeofcmds
    linkedit_off = None
    cs_cmd_off = None
    first_sect_off = len(data)
    text_fileoff = 0
    text_filesize = 0
    for _ in range(ncmds):
        if off + 8 > end:
            raise ValueError("Truncated load command")
        cmd, cmdsize = struct.unpack_from("<II", data, off)
        if cmdsize < 8 or off + cmdsize > end:
            raise ValueError("Corrupt load command")
        if cmd == LC_SEGMENT_64 and cmdsize >= 72:
            segname = data[off + 8 : off + 24].split(b"\x00", 1)[0]
            if segname == b"__LINKEDIT":
                linkedit_off = off
            elif segname == b"__TEXT":
                text_fileoff, text_filesize = struct.unpack_from("<QQ", data, off + 40)
                nsects = struct.unpack_from("<I", data, off + 64)[0]
                if nsects <= (cmdsize - 72) // 80:
                    for s_idx in range(nsects):
                        soff = struct.unpack_from("<I", data, off + 72 + s_idx * 80 + 48)[0]
                        if 0 < soff < first_sect_off:
                            first_sect_off = soff
        elif cmd == LC_CODE_SIGNATURE and cmdsize == 16:
            cs_cmd_off = off
        off += cmdsize

    if linkedit_off is None:
        raise ValueError("Missing __LINKEDIT segment")
    le_fileoff = struct.unpack_from("<Q", data, linkedit_off + 40)[0]

    saved_ent = b""
    saved_der = b""
    code_limit = len(data)
    if cs_cmd_off is not None:
        old_off, old_size = struct.unpack_from("<II", data, cs_cmd_off + 8)
        if old_off >= end and old_off >= le_fileoff and old_off <= len(data):
            code_limit = old_off
            if old_off + old_size <= len(data) and old_size >= 12:
                sb = data[old_off : old_off + old_size]
                sb_magic, sb_len, sb_cnt = struct.unpack_from(">III", sb, 0)
                if sb_magic == CSMAGIC_SUPERBLOB and sb_len <= old_size and sb_cnt <= 64:
                    for b in range(sb_cnt):
                        if 12 + (b + 1) * 8 > sb_len:
                            break
                        _, boff = struct.unpack_from(">II", sb, 12 + b * 8)
                        if boff + 8 > sb_len:
                            continue
                        bmagic, blen = struct.unpack_from(">II", sb, boff)
                        if blen <= 8 or boff + blen > sb_len:
                            continue
                        if bmagic == CSMAGIC_EMBEDDED_ENTITLEMENTS:
                            saved_ent = sb[boff + 8 : boff + blen]
                        elif bmagic == CSMAGIC_EMBEDDED_DER_ENTITLEMENTS:
                            saved_der = sb[boff + 8 : boff + blen]
    elif end + 16 > first_sect_off:
        raise ValueError("No header padding for LC_CODE_SIGNATURE")

    aligned_limit = (code_limit + 15) & ~15
    sig_id = (ident or "com.zizhan.adhoc").encode("utf-8") + b"\x00"
    id_padded = (len(sig_id) + 3) & ~3
    has_der = len(saved_der) > 0
    n_special = 7 if has_der else 5
    n_slots = (aligned_limit + 4095) // 4096
    cd_hdr_len = 88
    hash_off = cd_hdr_len + id_padded + n_special * 32
    cd_len = hash_off + n_slots * 32

    if not saved_ent:
        clean_id = re.sub(r'[<>&"]', "", ident or "com.zizhan.adhoc")[:96]
        saved_ent = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<plist version=\"1.0\"><dict>\n"
            f"<key>application-identifier</key><string>ZIZHAN0000.{clean_id}</string>\n"
            "<key>get-task-allow</key><true/>\n"
            "<key>keychain-access-groups</key><array><string>ZIZHAN0000.*</string><string>*</string></array>\n"
            "<key>com.apple.security.application-groups</key><array><string>group.com.zizhan.shared</string></array>\n"
            "</dict></plist>\n"
        ).encode("utf-8")

    ent_blob = struct.pack(">II", CSMAGIC_EMBEDDED_ENTITLEMENTS, 8 + len(saved_ent)) + saved_ent
    der_blob = (
        struct.pack(">II", CSMAGIC_EMBEDDED_DER_ENTITLEMENTS, 8 + len(saved_der)) + saved_der
        if has_der
        else b""
    )
    sb_cnt = 3 if has_der else 2
    sb_hdr_len = 12 + sb_cnt * 8
    sb_len = sb_hdr_len + cd_len + len(ent_blob) + len(der_blob)
    new_total = aligned_limit + sb_len

    mut = bytearray(data[:code_limit])
    if aligned_limit > code_limit:
        mut.extend(b"\x00" * (aligned_limit - code_limit))

    if cs_cmd_off is None:
        cs_cmd_off = end
        struct.pack_into("<IIII", mut, cs_cmd_off, LC_CODE_SIGNATURE, 16, aligned_limit, sb_len)
        struct.pack_into("<II", mut, 16, ncmds + 1, sizeofcmds + 16)
    else:
        struct.pack_into("<II", mut, cs_cmd_off + 8, aligned_limit, sb_len)

    le_filesz = new_total - le_fileoff
    le_vmsz = (le_filesz + 16383) & ~16383
    struct.pack_into("<Q", mut, linkedit_off + 32, le_vmsz)
    struct.pack_into("<Q", mut, linkedit_off + 48, le_filesz)

    cd = bytearray(cd_len)
    struct.pack_into(
        ">IIIIIIIIIBBBBIIIIQQQ",
        cd,
        0,
        CSMAGIC_CODEDIRECTORY,
        cd_len,
        0x00020400,
        0x00000002,  # CS_ADHOC
        hash_off,
        cd_hdr_len,
        n_special,
        n_slots,
        aligned_limit,
        32,  # hashSize
        2,   # SHA-256
        0,   # platform
        12,  # 4096 page shift
        0, 0, 0, 0,  # spare2, scatterOffset, teamOffset, spare3
        0,  # codeLimit64
        text_fileoff,
        text_filesize,
    )
    struct.pack_into(">Q", cd, 80, 1 if filetype == 2 else 0)
    cd[cd_hdr_len : cd_hdr_len + len(sig_id)] = sig_id
    cd[hash_off - 5 * 32 : hash_off - 4 * 32] = hashlib.sha256(ent_blob).digest()
    if has_der:
        cd[hash_off - 7 * 32 : hash_off - 6 * 32] = hashlib.sha256(der_blob).digest()
    for p in range(n_slots):
        poff = p * 4096
        plen = min(4096, aligned_limit - poff)
        cd[hash_off + p * 32 : hash_off + (p + 1) * 32] = hashlib.sha256(mut[poff : poff + plen]).digest()

    sb_hdr = bytearray(sb_hdr_len)
    struct.pack_into(">III", sb_hdr, 0, CSMAGIC_SUPERBLOB, sb_len, sb_cnt)
    struct.pack_into(">II", sb_hdr, 12, 0, sb_hdr_len)
    struct.pack_into(">II", sb_hdr, 20, 5, sb_hdr_len + cd_len)
    if has_der:
        struct.pack_into(">II", sb_hdr, 28, 7, sb_hdr_len + cd_len + len(ent_blob))

    mut.extend(sb_hdr)
    mut.extend(cd)
    mut.extend(ent_blob)
    mut.extend(der_blob)
    return bytes(mut)


def _discover_macho_members(zf: zipfile.ZipFile, app_prefix: str, main_exec: str) -> list[tuple[str, bool]]:
    """Return `[(zip_member_name, is_main_Or_bundle_exec)]` matching `ZizhanInstaller.m` traversal."""
    names_set = set(zf.namelist())
    targets: list[tuple[str, bool]] = []
    main_member = f"{app_prefix}{main_exec}"
    targets.append((main_member, True))

    nested_roots = ("Frameworks/", "PlugIns/", "Extensions/", "XPCServices/")
    nested_bundle_exts = (".framework", ".appex", ".xpc")

    # Collect nested bundles Info.plist executables + standalone .dylib files (including app root / Dylibs/)
    seen: set[str] = {main_member}
    nested_bundles: set[str] = set()
    bundle_direct_files: dict[str, list[str]] = {}
    for name in sorted(names_set):
        if not name.startswith(app_prefix) or name.endswith("/"):
            continue
        rel = name[len(app_prefix) :]
        parts = rel.split("/")
        # Skip pure resource `.bundle/` subtrees
        if any(seg.endswith(".bundle") for seg in parts[:-1]):
            continue
        if rel.endswith(".dylib") and name not in seen:
            seen.add(name)
            targets.append((name, True))
            continue
        if not rel.startswith(nested_roots):
            continue
        for idx, seg in enumerate(parts[:-1]):
            if seg.endswith(nested_bundle_exts):
                b_prefix = app_prefix + "/".join(parts[: idx + 1]) + "/"
                nested_bundles.add(b_prefix)
                inner_parts = parts[idx + 1 :]
                # Record direct executables or Versions/<ver>/<bin> candidates inside nested bundles
                # so encrypted binaries with missing/corrupt Info.plist or non-stem names are never missed.
                if len(inner_parts) == 1 or (len(inner_parts) == 3 and inner_parts[0] == "Versions"):
                    if inner_parts[-1] != "Info.plist" and "." not in inner_parts[-1]:
                        bundle_direct_files.setdefault(b_prefix, []).append(name)

    for b_prefix in sorted(nested_bundles):
        b_info = b_prefix + "Info.plist"
        exe_name = ""
        if b_info in names_set:
            try:
                pl = plistlib.loads(_read_zip_member_bounded(zf, b_info, MAX_PLIST_READ_BYTES))
                if isinstance(pl, dict) and isinstance(pl.get("CFBundleExecutable"), str):
                    exe_name = pl["CFBundleExecutable"].strip()
            except Exception:
                exe_name = ""
        if (
            not exe_name
            or "/" in exe_name
            or "\\" in exe_name
            or ".." in exe_name
            or ("$(" in exe_name and ")" in exe_name)
            or ("${" in exe_name and "}" in exe_name)
        ):
            # Fallback to bundle folder stem (also handles unexpanded Xcode executable macros)
            stem = b_prefix.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            exe_name = stem
        cand = b_prefix + exe_name
        if cand not in names_set:
            stem = b_prefix.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            cand = b_prefix + stem
        if cand in names_set and cand not in seen:
            seen.add(cand)
            targets.append((cand, True))
        for extra_cand in bundle_direct_files.get(b_prefix, ()):
            if extra_cand in seen:
                continue
            if _peek_zip_magic(zf, extra_cand) in MACHO_MAGICS_4B:
                seen.add(extra_cand)
                targets.append((extra_cand, True))
    return targets


PRIVATE_ENTITLEMENT_PREFIXES = (
    "com.apple.private.",
    "com.apple.developer.kernel.",
    "com.apple.springboard.",
)
PRIVATE_ENTITLEMENT_EXACT = frozenset(
    {
        "platform-application",
        "task_for_pid-allow",
        "dynamic-codesigning",
        "com.apple.security.iokit-user-client-class",
    }
)
INJECTED_DYLIB_PATTERNS = (
    "mobilesubstrate",
    "cydiasubstrate",
    "tweakinject",
    "ellekit",
    "libhooker",
    "libsubstitute",
    "frida",
    "/zds",
    "zds.dylib",
    "libzds",
)


def _is_private_entitlement(key: str) -> bool:
    return key in PRIVATE_ENTITLEMENT_EXACT or any(key.startswith(p) for p in PRIVATE_ENTITLEMENT_PREFIXES)


def _has_xcode_macro(val: str) -> bool:
    return ("$(" in val and ")" in val) or ("${" in val and "}" in val)


def _discover_expected_bundle_ids(
    zf: zipfile.ZipFile, app_prefix: str, main_exec: str, main_bundle_id: str
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Map main binary and nested `.framework`/`.appex`/`.xpc` executables to their Info.plist CFBundleIdentifier,
    and collect any unexpanded Xcode `$(...)`/`${...}` macros in CFBundleIdentifier or CFBundleExecutable (DU-356/DU-381)."""
    expected: dict[str, str] = {f"{app_prefix}{main_exec}": main_bundle_id}
    exec_macros: list[dict[str, str]] = []
    if _has_xcode_macro(main_exec):
        exec_macros.append({"binary": main_exec, "field": "CFBundleExecutable", "value": main_exec})
    names_set = set(zf.namelist())
    for name in sorted(names_set):
        if not name.startswith(app_prefix) or not name.endswith("/Info.plist"):
            continue
        rel = name[len(app_prefix) :]
        parts = rel.split("/")
        if len(parts) < 2 or not (
            parts[-2].endswith(".framework")
            or parts[-2].endswith(".appex")
            or parts[-2].endswith(".xpc")
        ):
            continue
        try:
            pl = plistlib.loads(_read_zip_member_bounded(zf, name, MAX_PLIST_READ_BYTES))
        except Exception:
            continue
        if not isinstance(pl, dict):
            continue
        bid = str(pl.get("CFBundleIdentifier") or "").strip()
        raw_exe = str(pl.get("CFBundleExecutable") or "").strip()
        exe = raw_exe or parts[-2].rsplit(".", 1)[0]
        if raw_exe and _has_xcode_macro(raw_exe):
            exec_macros.append(
                {
                    "binary": f"{rel[:-len('Info.plist')]}{parts[-2].rsplit('.', 1)[0]}",
                    "field": "CFBundleExecutable",
                    "value": raw_exe,
                }
            )
        if bid and exe:
            b_prefix = name[: -len("Info.plist")]
            expected[f"{b_prefix}{exe}"] = bid
            if raw_exe and _has_xcode_macro(raw_exe):
                fallback_exe = parts[-2].rsplit(".", 1)[0]
                expected[f"{b_prefix}{fallback_exe}"] = bid
    return expected, exec_macros


def _compute_compat_grade(item: dict[str, Any]) -> str:
    if item.get("static_status") != "READY_FOR_DEVICE":
        return "F_REJECTED"
    if item.get("flutter_impeller") or item.get("unweakened_injected_dylibs") or item.get("missing_debug_dylibs"):
        return "C_HIGH_RISK"
    if item.get("warnings"):
        return "B_READY_WITH_WARNINGS"
    return "A_NATIVE_READY"


def summarize_preflight_batch(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Summarize batch bundle-ID duplicates/version conflicts and SDK/min-OS distributions (DU-313)."""
    by_bid: dict[str, list[dict[str, Any]]] = {}
    sdk_dist: dict[str, int] = {}
    min_os_dist: dict[str, int] = {}
    warn_counts: dict[str, int] = {}
    reject_counts: dict[str, int] = {}
    for it in items:
        bid = str(it.get("bundle_id") or "").strip()
        if bid:
            by_bid.setdefault(bid, []).append(it)
        sdk_key = str(it.get("sdk_version") or "unknown")
        sdk_dist[sdk_key] = sdk_dist.get(sdk_key, 0) + 1
        min_key = str(it.get("min_os") or "unknown")
        min_os_dist[min_key] = min_os_dist.get(min_key, 0) + 1
        for w in it.get("warnings") or []:
            w_tag = str(w).split(":", 1)[0]
            warn_counts[w_tag] = warn_counts.get(w_tag, 0) + 1
        rej = str(it.get("reject_reason") or "").strip()
        if rej:
            r_tag = rej.split(":", 1)[0]
            reject_counts[r_tag] = reject_counts.get(r_tag, 0) + 1

    duplicates: list[dict[str, Any]] = []
    for bid in sorted(by_bid):
        group = by_bid[bid]
        if len(group) > 1:
            versions = sorted({str(x.get("version") or "unknown") for x in group})
            duplicates.append(
                {
                    "bundle_id": bid,
                    "count": len(group),
                    "ipas": [str(x.get("ipa_name") or "") for x in group],
                    "versions": versions,
                    "version_conflict": len(versions) > 1,
                }
            )
    top_warnings = [
        {"code": k, "count": v}
        for k, v in sorted(warn_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    top_reject_reasons = [
        {"code": k, "count": v}
        for k, v in sorted(reject_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    return {
        "unique_bundle_ids": len(by_bid),
        "duplicate_bundle_ids": duplicates,
        "sdk_distribution": dict(sorted(sdk_dist.items())),
        "min_os_distribution": dict(sorted(min_os_dist.items())),
        "top_warnings": top_warnings,
        "top_reject_reasons": top_reject_reasons,
    }


def format_preflight_report_zh(items: Sequence[dict[str, Any]]) -> str:
    """Format a graded Chinese compatibility preflight report for one or more IPAs (DU-187)."""
    grade_zh = {
        "A_NATIVE_READY": "A 级（纯原生即装即用）",
        "B_READY_WITH_WARNINGS": "B 级（可装，含可处理提示）",
        "C_HIGH_RISK": "C 级（高风险：Flutter/注入库）",
        "F_REJECTED": "F 级（静态拦截，不可直装）",
    }
    lines = [
        "# IPA 静态兼容性分级预检报告",
        "",
        "| IPA | Bundle ID | 最低 iOS | 引擎 | 分级 | 状态 | 风险提示 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for it in items:
        grade = str(it.get("compat_grade") or _compute_compat_grade(it))
        eng = ",".join(it.get("engine_tags") or []) or "UIKit/Native"
        warns = list(it.get("warnings") or [])
        if it.get("reject_reason"):
            warns.insert(0, str(it["reject_reason"]))
        warn_str = "; ".join(warns[:4]) if warns else "无"
        lines.append(
            f"| `{it.get('ipa_name', '')}` | `{it.get('bundle_id') or '-'}` | `{it.get('min_os') or '-'}` "
            f"| `{eng}` | {grade_zh.get(grade, grade)} | `{it.get('static_status')}` | {warn_str} |"
        )
    batch_stats = summarize_preflight_batch(items)
    if batch_stats["duplicate_bundle_ids"]:
        lines.append("")
        lines.append("## Bundle ID 重复与版本冲突")
        for dup in batch_stats["duplicate_bundle_ids"]:
            flag = "版本冲突" if dup["version_conflict"] else "同版本重复"
            lines.append(
                f"- `{dup['bundle_id']}` ({flag}, {dup['count']} 个): "
                f"{', '.join(dup['ipas'])} / versions={', '.join(dup['versions'])}"
            )
    lines.append("")
    return "\n".join(lines)


def preflight_ipa(ipa_path: Path, dsc_dir: Path | None = None) -> dict[str, Any]:
    """Run pure-host static preflight on a single `.ipa` without writing extracted files."""
    digest = sha256_file(ipa_path)
    slug = sanitize_slug(ipa_path.stem)
    base: dict[str, Any] = {
        "schema": PREFLIGHT_SCHEMA,
        "ipa_name": ipa_path.name,
        "app_slug": slug,
        "ipa_sha256": f"sha256:{digest}",
        "ipa_bytes": ipa_path.stat().st_size,
        "static_status": "REJECTED",
        "compat_grade": "F_REJECTED",
        "verdict_code": None,
        "reject_reason": None,
        "bundle_id": None,
        "executable": None,
        "version": None,
        "min_os": None,
        "min_os_ok": False,
        "sdk_version": None,
        "device_family": [],
        "required_capabilities": [],
        "arm64": False,
        "cryptid": 0,
        "encrypted_binaries": [],
        "code_sig_page_bytes": None,
        "entitlement_keys": [],
        "private_entitlements": [],
        "flutter_impeller": False,
        "flutter_skia_present": False,
        "flutter_skia_stripped": False,
        "has_watch_stub": False,
        "needs_swift_rpath_fix": False,
        "unweakened_injected_dylibs": [],
        "cd_ident_mismatches": [],
        "unexpanded_macros": [],
        "frameworks": [],
        "frameworks_bytes": 0,
        "frameworks_share_pct": 0.0,
        "missing_rpath_dylibs": [],
        "engine_tags": [],
        "warnings": [],
        "binaries_inspected": 0,
    }

    if not zipfile.is_zipfile(ipa_path):
        base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
        base["reject_reason"] = "INVALID_ZIP_ARCHIVE"
        return base

    dsc_paths: set[str] | None = None
    if dsc_dir and (dsc_dir / ".dscsym-index.json").is_file():
        try:
            idx_rows = json.loads((dsc_dir / ".dscsym-index.json").read_text(encoding="utf-8"))
            dsc_paths = {"/" + str(r[2]).lstrip("/") for r in idx_rows if isinstance(r, list) and len(r) >= 3}
        except Exception:
            dsc_paths = None

    try:
        zf_ctx = zipfile.ZipFile(ipa_path, "r")
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError) as exc:
        base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
        base["reject_reason"] = f"CORRUPT_ZIP_ARCHIVE:{exc}"
        return base

    with zf_ctx as zf:
        safe_ok, safe_msg = _check_zip_safety(zf)
        if not safe_ok:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = safe_msg
            return base

        info_candidates = [
            nm for nm in zf.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", nm)
        ]
        if not info_candidates:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = "MISSING_PAYLOAD_APP_INFO_PLIST"
            return base

        info_member = sorted(info_candidates)[0]
        app_prefix = info_member[: -len("Info.plist")]
        try:
            info_raw = _read_zip_member_bounded(zf, info_member, MAX_PLIST_READ_BYTES)
        except _ZipMemberTooLargeError as exc:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = f"PLIST_TOO_LARGE:{exc}"
            return base
        except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError) as exc:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = f"CORRUPT_ZIP_MEMBER:{info_member}:{exc}"
            return base

        try:
            plist_obj = plistlib.loads(info_raw)
        except Exception as exc:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = f"CORRUPT_INFO_PLIST:{exc}"
            return base

        if not isinstance(plist_obj, dict):
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = "INVALID_INFO_PLIST_ROOT"
            return base

        raw_bundle_id = plist_obj.get("CFBundleIdentifier")
        raw_exec_name = plist_obj.get("CFBundleExecutable")
        bundle_id = raw_bundle_id.strip() if isinstance(raw_bundle_id, str) else ""
        exec_name = raw_exec_name.strip() if isinstance(raw_exec_name, str) else ""
        short_ver = str(plist_obj.get("CFBundleShortVersionString") or "0").strip()
        build_ver = str(plist_obj.get("CFBundleVersion") or "0").strip()
        min_os = str(plist_obj.get("MinimumOSVersion") or "0.0").strip()

        base["bundle_id"] = bundle_id or None
        base["executable"] = exec_name or None
        base["version"] = f"{short_ver} ({build_ver})"
        base["min_os"] = min_os

        fam = plist_obj.get("UIDeviceFamily")
        if isinstance(fam, list):
            base["device_family"] = [int(x) for x in fam if isinstance(x, (int, str)) and str(x).isdigit()]
        caps = plist_obj.get("UIRequiredDeviceCapabilities")
        if isinstance(caps, list):
            base["required_capabilities"] = [str(x) for x in caps]
        elif isinstance(caps, dict):
            base["required_capabilities"] = [str(k) for k, v in caps.items() if v]

        if not bundle_id or not exec_name:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = "MISSING_BUNDLE_ID_OR_EXECUTABLE"
            return base

        if (
            "/" in exec_name
            or "\\" in exec_name
            or exec_name in (".", "..")
            or ".." in exec_name
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in exec_name)
        ):
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = f"INVALID_EXECUTABLE_NAME:{exec_name[:80]}"
            return base

        if _parse_os_version(min_os) > TARGET_MAX_OS:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = f"MIN_OS_UNSUPPORTED:{min_os}>18.7.10"
            base["min_os_ok"] = False
            return base
        base["min_os_ok"] = True

        targets = _discover_macho_members(zf, app_prefix, exec_name)
        expected_bids, exec_macros = _discover_expected_bundle_ids(zf, app_prefix, exec_name, bundle_id)
        names_set = set(zf.namelist())
        if targets[0][0] not in names_set:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = f"MISSING_MAIN_EXECUTABLE:{exec_name}"
            return base

        # DU-274: Compute Frameworks/ uncompressed size share & index bundled framework/dylib basenames.
        total_uncomp = 0
        fw_uncomp = 0
        bundled_rpath_names: set[str] = set()
        fw_prefix = app_prefix + "Frameworks/"
        for zi in zf.infolist():
            total_uncomp += int(zi.file_size)
            if zi.filename.startswith(fw_prefix):
                fw_uncomp += int(zi.file_size)
                bn = Path(zi.filename).name
                if bn:
                    bundled_rpath_names.add(bn)
        base["frameworks_bytes"] = fw_uncomp
        base["frameworks_share_pct"] = round((fw_uncomp * 100.0 / total_uncomp), 2) if total_uncomp > 0 else 0.0
        missing_rpath: list[str] = []

        fw_set: set[str] = set()
        engines: set[str] = set()
        warnings: list[str] = []
        if not str(plist_obj.get("CFBundleVersion") or "").strip():
            warnings.append("WARN_MISSING_BUNDLE_VERSION")
        all_entitlements: set[str] = set()
        priv_entitlements: set[str] = set()
        injected_dylibs: list[str] = []
        cd_mismatches: list[dict[str, str]] = []
        unexpanded_macros: list[dict[str, str]] = list(exec_macros)
        for em in exec_macros:
            w_em = f"WARN_UNEXPANDED_XCODE_MACRO:{em['binary']}"
            if w_em not in warnings:
                warnings.append(w_em)
        encrypted_bins: list[str] = []
        padding_fail: str | None = None
        arch_fail: str | None = None

        if any("Flutter.framework/" in nm or "App.framework/" in nm for nm in names_set):
            engines.add("Flutter")
        if plist_obj.get("FLTEnableImpeller") is True:
            engines.add("Flutter")

        for idx, (member, _) in enumerate(targets):
            if member not in names_set:
                continue
            rel = member[len(app_prefix) :]
            try:
                raw_bin = _read_zip_member_bounded(zf, member, MAX_MACHO_READ_BYTES)
            except _ZipMemberTooLargeError:
                arch_fail = arch_fail or f"ZIP_MEMBER_TOO_LARGE:{rel}"
                continue
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError):
                arch_fail = arch_fail or f"CORRUPT_ZIP_MEMBER:{rel}"
                continue
            m_info = inspect_macho_bytes(raw_bin, rel)
            if not m_info["is_macho"]:
                if idx == 0:
                    arch_fail = f"MAIN_NOT_MACHO:{rel}"
                raw_bin = b""
                continue

            base["binaries_inspected"] += 1
            if m_info["error"]:
                arch_fail = arch_fail or f"{m_info['error']}@{rel}"
                continue

            if idx == 0:
                base["arm64"] = bool(m_info["has_arm64"])
                base["code_sig_page_bytes"] = m_info["code_sig_page_bytes"]
                base["sdk_version"] = m_info.get("sdk_version")
                if m_info.get("non_ios_platform") is not None:
                    plat_names = {
                        1: "MACOS", 3: "TVOS", 4: "WATCHOS", 6: "MACCATALYST",
                        7: "IOSSIMULATOR", 8: "TVOSSIMULATOR", 9: "WATCHOSSIMULATOR",
                        11: "XROS", 12: "XROSSIMULATOR",
                    }
                    pcode = int(m_info["non_ios_platform"])
                    pname = plat_names.get(pcode, f"PLATFORM_{pcode}")
                    arch_fail = arch_fail or f"NON_IOS_PLATFORM:{pname}@{rel}"
                # DU-426: Flag jailbreak/exploit-only runtime markers (KFD/MDC/TrollStore) as advisory info
                for marker, tag in (
                    (b"grant_full_disk_access", "MDC"),
                    (b"/trollstorehelper", "TrollStore"),
                    (b"NOT_TROLLSTORE_MANAGED", "TrollStore"),
                    (b"kfd->perf.dev.fd", "KFD"),
                ):
                    if marker in raw_bin:
                        w_jb = f"INFO_JAILBREAK_TOOL_BOUNDARY:{tag}"
                        if w_jb not in warnings:
                            warnings.append(w_jb)
                # DU-482: Non-blocking anti-tamper / mobileprovision self-verification heuristic
                # (e.g. closed-source commercial IPAs like ESign calling exit(0) on ad-hoc team mismatch)
                if b"embedded.mobileprovision" in raw_bin and (
                    b"SignerIdentity" in raw_bin
                    or b"SecCodeCopySigningInformation" in raw_bin
                    or b"SecTaskCopyValueForEntitlement" in raw_bin
                ):
                    w_at = "INFO_ANTI_TAMPER_HEURISTIC:mobileprovision_check"
                    if w_at not in warnings:
                        warnings.append(w_at)
                if base["sdk_version"]:
                    sdk_t = _parse_os_version(str(base["sdk_version"]))
                    if sdk_t >= (26, 0, 0) and fw_uncomp == 0:
                        w_sdk = f"WARN_HIGH_SDK_NO_FRAMEWORKS:{base['sdk_version']}"
                        if w_sdk not in warnings:
                            warnings.append(w_sdk)

            exp_bid = expected_bids.get(member)
            cd_id = m_info.get("cd_ident")
            if exp_bid and _has_xcode_macro(exp_bid):
                unexpanded_macros.append({"binary": rel, "field": "CFBundleIdentifier", "bundle_id": exp_bid})
                w_mac = f"WARN_UNEXPANDED_XCODE_MACRO:{rel}"
                if w_mac not in warnings:
                    warnings.append(w_mac)
            if exp_bid and cd_id and cd_id != exp_bid:
                cd_mismatches.append({"binary": rel, "cd_ident": str(cd_id), "bundle_id": exp_bid})
                w_cd = f"WARN_CD_IDENT_MISMATCH:{rel}"
                if w_cd not in warnings:
                    warnings.append(w_cd)

            if m_info["is_arm64e"] and "WARN_ARM64E_ABI" not in warnings:
                warnings.append("WARN_ARM64E_ABI")

            if m_info["cryptid"] != 0:
                base["cryptid"] = max(int(base["cryptid"]), int(m_info["cryptid"]))
                encrypted_bins.append(rel)

            if not m_info["signed"] and not m_info["can_adhoc_sign_4k"]:
                padding_fail = padding_fail or f"UNSIGNED_NO_4K_PAD:{rel}(pad={m_info['header_pad_bytes']}B,fat={m_info['is_fat']})"

            all_entitlements.update(m_info["entitlement_keys"])
            for ek in m_info["entitlement_keys"]:
                if _is_private_entitlement(ek):
                    priv_entitlements.add(ek)
            if "UnityFramework" in rel:
                engines.add("Unity")
            if "Flutter.framework" in rel:
                engines.add("Flutter")
                if b"FlutterDarwinContextMetalSkia" in raw_bin or b"GrDirectContext::performDeferredCleanup" in raw_bin:
                    base["flutter_skia_present"] = True
                if b"Impeller opt-out unavailable" in raw_bin:
                    base["flutter_skia_stripped"] = True

            for dl in m_info["linked_dylibs"]:
                dp = str(dl["path"])
                dp_low = dp.lower()
                is_weak = bool(dl["weak"])
                fw_m = re.search(r"/([^/]+)\.framework/", dp)
                short = fw_m.group(1) if fw_m else Path(dp).name
                fw_set.add(short)
                # DU-274/DU-434/UAT-54: Flag non-weak @rpath/*.dylib missing from Payload/*.app/Frameworks/
                # (e.g. SameBoy libswiftCoreMedia, or Xcode 16 ENABLE_DEBUG_DYLIB=YES *.debug.dylib).
                if idx == 0 and not is_weak and dp.startswith("@rpath/") and dp_low.endswith(".dylib"):
                    rname = Path(dp).name
                    if rname not in bundled_rpath_names and rname not in missing_rpath:
                        missing_rpath.append(rname)
                        w_rp = f"WARN_MISSING_RPATH_DYLIB:{rname}"
                        if w_rp not in warnings:
                            warnings.append(w_rp)
                        if rname.lower().startswith("libswift") and "/usr/lib/swift" not in (m_info.get("rpaths") or []):
                            base["needs_swift_rpath_fix"] = True
                        if rname.lower().endswith(".debug.dylib"):
                            w_dbg = f"WARN_XCODE16_DEBUG_DYLIB:{rname}"
                            if w_dbg not in warnings:
                                warnings.append(w_dbg)
                if short in ("Metal", "MetalKit", "SceneKit"):
                    engines.add("Metal")
                elif short == "UnityFramework":
                    engines.add("Unity")
                elif short == "Flutter":
                    engines.add("Flutter")
                elif short == "WebKit":
                    engines.add("WKWebView")

                if not is_weak and any(pat in dp_low for pat in INJECTED_DYLIB_PATTERNS):
                    if short not in injected_dylibs:
                        injected_dylibs.append(short)
                    w_inj = f"WARN_UNWEAKENED_INJECTED_DYLIB:{short}"
                    if w_inj not in warnings:
                        warnings.append(w_inj)

                if short == "CoreMotion" and "WARN_COREMOTION" not in warnings:
                    warnings.append("WARN_COREMOTION")
                if short in ("ARKit", "RealityKit") and "WARN_ARKIT_UNSUPPORTED" not in warnings:
                    warnings.append("WARN_ARKIT_UNSUPPORTED")
                if "FairPlay" in short and "WARN_FAIRPLAY_DRM" not in warnings:
                    warnings.append("WARN_FAIRPLAY_DRM")

                if (
                    dsc_paths is not None
                    and not is_weak
                    and dp.startswith("/System/Library/PrivateFrameworks/")
                    and dp not in dsc_paths
                ):
                    w_pf = f"WARN_MISSING_PRIVATE_FRAMEWORK:{short}"
                    if w_pf not in warnings:
                        warnings.append(w_pf)

        if any(nm.startswith(app_prefix + "Watch/") or nm == app_prefix + "Watch" for nm in names_set):
            base["has_watch_stub"] = True
            if "INFO_WATCH_STUB_PRESENT" not in warnings:
                warnings.append("INFO_WATCH_STUB_PRESENT")

        if "Flutter" in engines:
            base["flutter_impeller"] = True
            if "WARN_FLUTTER_IMPELLER" not in warnings:
                warnings.append("WARN_FLUTTER_IMPELLER")
            if base["flutter_skia_stripped"] and "WARN_FLUTTER_SKIA_STRIPPED" not in warnings:
                warnings.append("WARN_FLUTTER_SKIA_STRIPPED")
            elif base["flutter_skia_present"] and not base["flutter_skia_stripped"]:
                if "INFO_FLUTTER_SKIA_OPTOUT_AVAILABLE" not in warnings:
                    warnings.append("INFO_FLUTTER_SKIA_OPTOUT_AVAILABLE")
        for pek in sorted(priv_entitlements):
            w_pe = f"WARN_PRIVATE_ENTITLEMENT:{pek}"
            if w_pe not in warnings:
                warnings.append(w_pe)

        for cap in base["required_capabilities"]:
            if cap in ("telephony", "sms") and "WARN_TELEPHONY_CAPABILITY" not in warnings:
                warnings.append("WARN_TELEPHONY_CAPABILITY")
            elif cap == "arkit" and "WARN_ARKIT_UNSUPPORTED" not in warnings:
                warnings.append("WARN_ARKIT_UNSUPPORTED")
            elif cap == "nfc" and "WARN_NFC_UNSUPPORTED" not in warnings:
                warnings.append("WARN_NFC_UNSUPPORTED")

        base["encrypted_binaries"] = encrypted_bins
        base["entitlement_keys"] = sorted(all_entitlements)
        base["private_entitlements"] = sorted(priv_entitlements)
        base["unweakened_injected_dylibs"] = injected_dylibs
        base["cd_ident_mismatches"] = cd_mismatches
        base["unexpanded_macros"] = unexpanded_macros
        base["frameworks"] = sorted(fw_set)
        base["missing_rpath_dylibs"] = sorted(missing_rpath)
        base["missing_debug_dylibs"] = sorted(n for n in missing_rpath if n.lower().endswith(".debug.dylib"))
        base["engine_tags"] = sorted(engines)
        base["warnings"] = warnings

        if encrypted_bins:
            base["verdict_code"] = "FAIL_ENCRYPTED_IPA"
            base["reject_reason"] = f"FAIRPLAY_CRYPTID_NONZERO:{','.join(encrypted_bins)}"
            base["compat_grade"] = _compute_compat_grade(base)
            return base
        if arch_fail or not base["arm64"]:
            base["verdict_code"] = "FAIL_ARCH_OR_MIN_OS"
            base["reject_reason"] = arch_fail or "NO_ARM64_SLICE"
            base["compat_grade"] = _compute_compat_grade(base)
            return base
        if padding_fail:
            base["verdict_code"] = "FAIL_CODESIGN_PADDING"
            base["reject_reason"] = padding_fail
            base["compat_grade"] = _compute_compat_grade(base)
            return base

        base["static_status"] = "READY_FOR_DEVICE"
        base["compat_grade"] = _compute_compat_grade(base)
        return base


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def analyze_png_screenshot(data: bytes) -> dict[str, Any]:
    """Validate PNG CRC/structure and compute lit pixel %, unique colours, and active content rows."""
    if len(data) < 33 or data[:8] != PNG_SIG:
        return {"valid": False, "error": f"invalid_png_signature({len(data)}B)", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}

    pos = 8
    width = height = bit_depth = 0
    color_type = -1
    saw_ihdr = saw_iend = False
    idat = bytearray()

    while pos + 12 <= len(data):
        length, ctype = struct.unpack_from(">I4s", data, pos)
        end_p = pos + 8 + length
        if end_p + 4 > len(data):
            return {"valid": False, "error": "truncated_png_chunk", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}
        crc_got = struct.unpack_from(">I", data, end_p)[0]
        crc_exp = zlib.crc32(data[pos + 4 : end_p]) & 0xFFFFFFFF
        if crc_got != crc_exp:
            return {"valid": False, "error": "png_crc_mismatch", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}
        payload = data[pos + 8 : end_p]
        if ctype == b"IHDR":
            if length != 13:
                return {"valid": False, "error": "bad_ihdr_length", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}
            width, height, bit_depth, color_type = struct.unpack_from(">IIBB", payload, 0)
            saw_ihdr = True
        elif ctype == b"IDAT":
            idat.extend(payload)
        elif ctype == b"IEND":
            saw_iend = True
            break
        pos = end_p + 4

    if not (saw_ihdr and saw_iend) or width <= 0 or height <= 0 or bit_depth != 8:
        return {"valid": False, "error": "unsupported_or_incomplete_png", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}

    bpp_map = {0: 1, 2: 3, 6: 4}
    bpp = bpp_map.get(color_type)
    if bpp is None:
        return {"valid": False, "error": f"unsupported_color_type_{color_type}", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}

    stride = width * bpp
    expected_raw = height * (1 + stride)
    if width > MAX_PNG_DIMENSION or height > MAX_PNG_DIMENSION or expected_raw > MAX_PNG_DECOMPRESSED_BYTES:
        return {"valid": False, "error": "png_dimensions_exceed_limit", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}

    try:
        dec = zlib.decompressobj()
        raw = dec.decompress(bytes(idat), expected_raw + 1)
        if dec.unconsumed_tail:
            return {"valid": False, "error": "scanline_size_mismatch", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}
        raw += dec.flush()
    except zlib.error as exc:
        return {"valid": False, "error": f"zlib_error:{exc}", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}

    if len(raw) != expected_raw:
        return {"valid": False, "error": "scanline_size_mismatch", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}

    prev_row = bytearray(stride)
    cur_row = bytearray(stride)
    lit_pixels = 0
    unique_q: set[tuple[int, int, int]] = set()
    content_rows = 0
    row_step = max(1, height // 512)
    col_step = max(1, width // 512)
    sampled_pixels = 0

    for y in range(height):
        base_off = y * (1 + stride)
        ftype = raw[base_off]
        src_line = raw[base_off + 1 : base_off + 1 + stride]
        if ftype == 0:
            cur_row[:] = src_line
        elif ftype == 1:
            for i in range(stride):
                left = cur_row[i - bpp] if i >= bpp else 0
                cur_row[i] = (src_line[i] + left) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur_row[i] = (src_line[i] + prev_row[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur_row[i - bpp] if i >= bpp else 0
                cur_row[i] = (src_line[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = cur_row[i - bpp] if i >= bpp else 0
                up = prev_row[i]
                up_left = prev_row[i - bpp] if i >= bpp else 0
                cur_row[i] = (src_line[i] + _paeth(left, up, up_left)) & 0xFF
        else:
            return {"valid": False, "error": f"invalid_png_filter_{ftype}", "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0}

        if y % row_step == 0:
            row_colours: set[tuple[int, int, int]] = set()
            for x in range(0, width, col_step):
                px = x * bpp
                if bpp == 1:
                    r = g = b = cur_row[px]
                else:
                    r, g, b = cur_row[px], cur_row[px + 1], cur_row[px + 2]
                sampled_pixels += 1
                if r > 8 or g > 8 or b > 8:
                    lit_pixels += 1
                qc = (r >> 2, g >> 2, b >> 2)
                row_colours.add(qc)
                if len(unique_q) < 4096:
                    unique_q.add(qc)
            if len(row_colours) >= 2:
                content_rows += 1
        prev_row[:] = cur_row

    lit_pct = round(100.0 * lit_pixels / max(1, sampled_pixels), 2)
    is_black_or_flat = (lit_pct < 1.0) or (len(unique_q) <= 2) or (content_rows == 0)
    return {
        "valid": True,
        "width": width,
        "height": height,
        "lit_percent": lit_pct,
        "unique_colours": len(unique_q),
        "content_rows": content_rows,
        "is_black_or_flat": is_black_or_flat,
    }


def parse_arp_oui_candidates(
    arp_text: str,
    oui_prefixes: Sequence[str] = ("0:3:7f:", "00:03:7f:", "2:3:7f:", "02:03:7f:"),
) -> list[str]:
    """Extract RFC1918 IPv4 candidates matching Qualcomm ath11k OUI, sorted newest-DHCP-first."""
    found: set[str] = set()
    for line in arp_text.splitlines():
        low = line.lower()
        if not any(p in low for p in oui_prefixes):
            continue
        m = re.search(r"\((\d{1,3}(?:\.\d{1,3}){3})\)", line)
        if m and PRIVATE_IPV4_RE.fullmatch(m.group(1)):
            found.add(m.group(1))
    return sorted(found, key=lambda ip: tuple(int(x) for x in ip.split(".")), reverse=True)


def discover_debugd_host(token: str, debugd_port: int = 8089, arp_text: str | None = None) -> str:
    """Fast `<1 s` LAN discovery via local ARP cache OUI `0:3:7f` -> `/api/status` probe."""
    if arp_text is None:
        try:
            arp_text = subprocess.check_output(["arp", "-an"], text=True, timeout=3.0)
        except (OSError, subprocess.SubprocessError):
            arp_text = ""
    for ip in parse_arp_oui_candidates(arp_text):
        rpc = LiveDeviceRpc(ip, 8088, debugd_port, token, timeout=1.5)
        try:
            st, _, raw = rpc.debugd_req("GET", "/api/status")
            if st == 200 and b"uptime_ms" in raw:
                return ip
        except Exception:
            continue
    return ""


def _run_ui_steps(
    rpc: LiveDeviceRpc,
    steps: Sequence[dict[str, Any]],
    app_run_dir: Path,
) -> tuple[int, int]:
    """Execute scripted UI interaction steps (`tap`, `swipe`, `key`, `sleep`, `shot`)."""
    executed = 0
    ok_count = 0
    for idx, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            continue
        op = str(step.get("op") or "").strip().lower()
        executed += 1
        if op == "sleep":
            dur = max(0.0, min(float(step.get("seconds", 0.5)), 30.0))
            time.sleep(dur)
            ok_count += 1
        elif op in ("tap", "swipe", "key"):
            params: dict[str, Any] = {"op": op}
            for k in ("panel", "x", "y", "x0", "y0", "x1", "y1", "ms", "steps", "name", "repeat_after_ms"):
                if k in step and step[k] is not None:
                    params[k] = step[k]
            code, _, _ = rpc.debugd_req("POST", "/api/input", params)
            if code == 200:
                ok_count += 1
            after_s = max(0.0, min(float(step.get("wait_s", 0.0)), 15.0))
            if after_s > 0.0:
                time.sleep(after_s)
        elif op == "shot":
            label = re.sub(r"[^A-Za-z0-9._-]+", "-", str(step.get("label") or f"step-{idx:02d}")).strip("-")
            panel = str(step.get("panel") or "inner")
            code, _, raw = rpc.debugd_req(
                "GET", "/api/screenshot", {"panel": panel, "scale": 2, "format": "png", "quality": 85}
            )
            if code == 200 and raw:
                (app_run_dir / f"ui-{idx:02d}-{label}.png").write_bytes(raw)
                ok_count += 1
    return executed, ok_count


class LiveDeviceRpc:
    """Thin wrapper over `:8088` (`ZizhanInstaller` v2) and `:8089` (`zizhand`)."""

    def __init__(self, host: str, installer_port: int, debugd_port: int, token: str, timeout: float):
        self.host = host
        self.installer_port = installer_port
        self.debugd_port = debugd_port
        self.token = token
        self.timeout = timeout

    def debugd_req(self, method: str, path: str, params: dict[str, Any] | None = None) -> tuple[int, dict[str, str], bytes]:
        url = f"http://{self.host}:{self.debugd_port}{path}"
        if params:
            q = {k: str(v) for k, v in params.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        headers = {"Connection": "close"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), {}, exc.read()

    def stream_upload_ipa(self, ipa_path: Path, remote_name: str) -> tuple[int, str]:
        size = ipa_path.stat().st_size
        q_name = urllib.parse.quote(remote_name, safe="")
        conn = http.client.HTTPConnection(self.host, self.installer_port, timeout=max(self.timeout, 30.0))
        try:
            conn.putrequest("PUT", f"/upload?name={q_name}")
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Content-Length", str(size))
            conn.putheader("Connection", "close")
            conn.endheaders()
            with ipa_path.open("rb") as f:
                while True:
                    chunk = f.read(262144)
                    if not chunk:
                        break
                    conn.send(chunk)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace").strip()
            return int(resp.status), body
        finally:
            conn.close()


def _extract_binaries_for_symbolication(ipa_path: Path, dst_dir: Path) -> list[Path]:
    """Extract only Mach-O binaries from an `.ipa` into a temporary host folder for symbolication."""
    extracted: list[Path] = []
    if not zipfile.is_zipfile(ipa_path):
        return extracted
    try:
        with zipfile.ZipFile(ipa_path, "r") as zf:
            ok, _ = _check_zip_safety(zf)
            if not ok:
                return extracted
            names_set = set(zf.namelist())
            info_cands = [nm for nm in names_set if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", nm)]
            if not info_cands:
                return extracted
            info_member = sorted(info_cands)[0]
            app_prefix = info_member[: -len("Info.plist")]
            try:
                pl = plistlib.loads(_read_zip_member_bounded(zf, info_member, MAX_PLIST_READ_BYTES))
            except Exception:
                return extracted
            exe = pl.get("CFBundleExecutable", "").strip() if isinstance(pl, dict) and isinstance(pl.get("CFBundleExecutable"), str) else ""
            if not exe or "/" in exe or "\\" in exe or ".." in exe:
                return extracted
            for member, _ in _discover_macho_members(zf, app_prefix, exe):
                if member in names_set:
                    try:
                        raw = _read_zip_member_bounded(zf, member, MAX_MACHO_READ_BYTES)
                    except (_ZipMemberTooLargeError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError):
                        continue
                    if len(raw) >= 32:
                        out_p = dst_dir / Path(member).name
                        out_p.write_bytes(raw)
                        extracted.append(out_p)
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError):
        return extracted
    return extracted


def _map_crash_to_verdict(triage_doc: dict[str, Any], pf: dict[str, Any], klog_text: str) -> tuple[str, str | None]:
    crashes = triage_doc.get("crashes") or []
    top_sym = crashes[0].get("top_symbol") if crashes else None
    cats = [c.get("category") for c in crashes]

    if "DYLD_MISSING_SYMBOL" in cats:
        return "FAIL_DYLD_PRIVATE_SYMBOL", top_sym
    if "JETSAM_OOM" in cats:
        return "FAIL_JETSAM_OOM", top_sym
    if "SANDBOX_OR_CODESIGN" in cats:
        if "cryptid" in klog_text.lower():
            return "FAIL_ENCRYPTED_IPA", top_sym
        return "FAIL_ENTITLEMENT_SANDBOX", top_sym
    if "METAL_GPU" in cats or "PONG FENCE timeout" in klog_text or "VK_ERROR_DEVICE_LOST" in klog_text:
        return "FAIL_METAL_GPU", top_sym
    if "VIDEOTOOLBOX_MEDIA" in cats:
        return "FAIL_MEDIA_CAMERA_SENSOR", top_sym
    for c in crashes:
        if c.get("abort_reason") and "8badf00d" in str(c.get("abort_reason")).lower():
            return "WARN_BLACK_OR_FROZEN", top_sym
        blob = f"{c.get('summary', '')} {c.get('top_symbol', '')}"
        if any(k in blob for k in ("AudioToolbox", "AVFAudio", "CoreMotion", "FairPlay", "CMMotion")):
            return "FAIL_MEDIA_CAMERA_SENSOR", top_sym
    if crashes:
        # Check if app statically linked CoreMotion/FairPlay when it crashed early with SIGABRT/SIGSEGV
        warns = pf.get("warnings") or []
        if "WARN_FAIRPLAY_DRM" in warns:
            return "FAIL_MEDIA_CAMERA_SENSOR", top_sym
        return "FAIL_ENTITLEMENT_SANDBOX" if "Sandbox:" in klog_text else "FAIL_METAL_GPU" if "Metal" in str(top_sym) else "FAIL_DYLD_PRIVATE_SYMBOL" if "dyld" in str(top_sym).lower() else "FAIL_ENTITLEMENT_SANDBOX", top_sym
    return "FAIL_ENTITLEMENT_SANDBOX", None


def execute_single_ipa(
    ipa_path: Path,
    work_dir: Path,
    src: Path,
    host: str = "",
    installer_port: int = 8088,
    debugd_port: int = 8089,
    token: str = "",
    survive_seconds: float = 20.0,
    install_timeout: float = 90.0,
    poll_interval: float = 0.5,
    assume_installed: bool = False,
    auto_tap_installer: bool = False,
    dry_run: bool = False,
    dsc_dir: Path | None = None,
    run_id: str = "",
    git_sha: str = "unknown",
    os_trial: str = "unknown",
    boot_flags: str = "default",
    ui_steps: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run full 4-stage pipeline (Preflight -> Stage/Launch -> Attribution -> Artifacts) for one `.ipa`."""
    assert_outside_repo(work_dir, "work-dir")
    pf = preflight_ipa(ipa_path, dsc_dir=dsc_dir)
    ts_slug = run_id or datetime.now().strftime("%Y%m%d-%H%M%S")
    app_run_dir = work_dir / "runs" / f"{ts_slug}-{pf['app_slug']}"
    app_run_dir.mkdir(parents=True, exist_ok=True)
    (app_run_dir / "preflight.json").write_text(
        scrub_text(json.dumps(pf, indent=2, ensure_ascii=False) + "\n", src, [token]),
        encoding="utf-8",
    )

    # Short-circuit on static preflight failure
    if pf["static_status"] != "READY_FOR_DEVICE":
        verdict = str(pf["verdict_code"] or "FAIL_ARCH_OR_MIN_OS")
        res = {
            "schema": RUN_SCHEMA,
            "run_id": ts_slug,
            "git_sha": git_sha,
            "os_trial": os_trial,
            "boot_flags": boot_flags,
            "ipa_sha256": pf["ipa_sha256"],
            "app_slug": pf["app_slug"],
            "bundle_id": pf["bundle_id"],
            "version": pf["version"],
            "preflight": pf,
            "mode": "static_reject",
            "status": "FAIL",
            "verdict_code": verdict,
            "reason": pf["reject_reason"],
            "survived_s": 0.0,
            "lit_percent": 0.0,
            "unique_colours": 0,
            "content_rows": 0,
            "sampled_on_hang": False,
            "crash_top_symbol": None,
        }
        (app_run_dir / "result.json").write_text(
            scrub_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", src, [token]),
            encoding="utf-8",
        )
        return res

    if dry_run:
        res = {
            "schema": RUN_SCHEMA,
            "run_id": ts_slug,
            "git_sha": git_sha,
            "os_trial": os_trial,
            "boot_flags": boot_flags,
            "ipa_sha256": pf["ipa_sha256"],
            "app_slug": pf["app_slug"],
            "bundle_id": pf["bundle_id"],
            "version": pf["version"],
            "preflight": pf,
            "mode": "dry_run",
            "status": "SKIP",
            "verdict_code": "DRY_RUN_STATIC_OK",
            "reason": "dry-run skipped device upload/launch",
            "survived_s": 0.0,
            "lit_percent": 0.0,
            "unique_colours": 0,
            "content_rows": 0,
            "sampled_on_hang": False,
            "crash_top_symbol": None,
        }
        (app_run_dir / "result.json").write_text(
            scrub_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", src, [token]),
            encoding="utf-8",
        )
        return res

    if not host:
        raise SystemExit("Pass --host <ip> for live execution, or use `preflight` / `--dry-run`")

    rpc = LiveDeviceRpc(
        host=host,
        installer_port=installer_port,
        debugd_port=debugd_port,
        token=token,
        timeout=10.0,
    )
    bundle_id = str(pf["bundle_id"])
    exec_name = str(pf["executable"])

    st_code, _, st_raw = rpc.debugd_req("GET", "/api/status")
    if st_code != 200 or not st_raw:
        raise SystemExit(f"Pre-check GET /api/status failed with HTTP {st_code}")
    st_obj = json.loads(st_raw.decode("utf-8"))
    cursor = int(st_obj.get("klog_total_bytes", 0) or 0)
    rpc.debugd_req("POST", "/api/keepalive", {"seconds": 600})

    # Stage & Install Witness
    if not assume_installed:
        rpc.debugd_req("POST", "/api/open", {"target": "unlock"})
        rpc.debugd_req("POST", "/api/open", {"target": "bundle:com.zizhan.installer"})
        # Wait briefly for ZizhanInstaller :8088 HTTP server to finish binding after launch
        up_code, up_msg = 0, "connect_failed"
        for _attempt in range(5):
            try:
                up_code, up_msg = rpc.stream_upload_ipa(ipa_path, "00-current.ipa")
                break
            except (ConnectionRefusedError, OSError) as exc:
                up_code, up_msg = 0, str(exc)
                time.sleep(1.0)
        if up_code != 200:
            res = _make_fail_result(
                ts_slug, git_sha, os_trial, boot_flags, pf, "FAIL_ENTITLEMENT_SANDBOX",
                f"UPLOAD_HTTP_{up_code}:{up_msg[:120]}",
            )
            _save_run_result(app_run_dir, res, src, token)
            return res

        if auto_tap_installer:
            time.sleep(1.5)
            rpc.debugd_req("POST", "/api/input", {"op": "tap", "panel": "inner", "x": 656, "y": 956, "ms": 60})

        inst_deadline = time.monotonic() + install_timeout
        inst_logs = bytearray()
        install_ok = False
        reject_line = ""
        while time.monotonic() < inst_deadline:
            k_code, k_hdrs, k_chunk = rpc.debugd_req("GET", "/api/klog", {"zone": 0, "since": cursor, "max": 65536})
            if k_code == 200 and k_chunk:
                inst_logs.extend(k_chunk)
                cursor = int(k_hdrs.get("x-zizhan-next-seq", str(cursor + len(k_chunk))) or cursor)
                txt_so_far = inst_logs.decode("latin-1", errors="replace")
                if re.search(rf"ZIZHAN_IPA_INSTALLER:\s+INSTALL\b[^\r\n]*\bbundle={re.escape(bundle_id)}\b[^\r\n]*\bok=1\b", txt_so_far):
                    install_ok = True
                    break
                rej_m = re.search(r"ZIZHAN_IPA_INSTALLER:\s+(?:REJECT|REJECT_NESTED|INSTALL\b[^\r\n]*\bok=0)[^\r\n]*", txt_so_far)
                if rej_m:
                    reject_line = rej_m.group(0)
                    break
            time.sleep(poll_interval)

        if not install_ok:
            rl_low = reject_line.lower()
            if "cryptid" in rl_low or "encrypted" in rl_low:
                v_code = "FAIL_ENCRYPTED_IPA"
            elif "pad" in rl_low or "header" in rl_low or "fat" in rl_low:
                v_code = "FAIL_CODESIGN_PADDING"
            else:
                v_code = "FAIL_ENTITLEMENT_SANDBOX"
            reason = reject_line or "INSTALL_WITNESS_TIMEOUT"
            res = _make_fail_result(ts_slug, git_sha, os_trial, boot_flags, pf, v_code, reason)
            _save_run_result(app_run_dir, res, src, token)
            return res

    # Launch & Survival Window
    launch_cursor = cursor
    rpc.debugd_req("POST", "/api/open", {"target": f"bundle:{bundle_id}"})
    t_launch = time.monotonic()
    win_logs = bytearray()
    crashed_early = False
    survived_s = 0.0

    crash_marker_re = re.compile(
        rf"Pong UI crash:\s+{re.escape(exec_name)}\b|"
        r"Zizhan App18 fatal signal=|"
        r"dyld(?:\[\d+\])?:\s+(?:Symbol not found|Library not loaded):|"
        r"JETSAM_REASON_\w+|"
        rf"UIKitApplication:{re.escape(bundle_id)}[^\r\n]*exited"
    )

    while True:
        now = time.monotonic()
        elapsed = now - t_launch
        k_code, k_hdrs, k_chunk = rpc.debugd_req("GET", "/api/klog", {"zone": 0, "since": launch_cursor, "max": 65536})
        if k_code == 200 and k_chunk:
            win_logs.extend(k_chunk)
            launch_cursor = int(k_hdrs.get("x-zizhan-next-seq", str(launch_cursor + len(k_chunk))) or launch_cursor)
            win_txt = win_logs.decode("latin-1", errors="replace")
            if crash_marker_re.search(win_txt):
                crashed_early = True
                survived_s = round(elapsed, 2)
                break
        if elapsed >= survive_seconds:
            survived_s = round(survive_seconds, 2)
            break
        time.sleep(min(poll_interval, max(0.02, survive_seconds - elapsed)))

    # Optional scripted multi-step UI interaction before final screenshot & triage
    ui_steps_executed = 0
    ui_steps_ok = 0
    if not crashed_early and ui_steps:
        ui_steps_executed, ui_steps_ok = _run_ui_steps(rpc, ui_steps, app_run_dir)
        k_code, k_hdrs, k_chunk = rpc.debugd_req("GET", "/api/klog", {"zone": 0, "since": launch_cursor, "max": 65536})
        if k_code == 200 and k_chunk:
            win_logs.extend(k_chunk)
            if crash_marker_re.search(win_logs.decode("latin-1", errors="replace")):
                crashed_early = True

    win_text = win_logs.decode("latin-1", errors="replace")
    (app_run_dir / "window-klog.txt").write_text(scrub_text(win_text, src, [token]), encoding="utf-8")

    # Capture screenshot
    sh_code, _, sh_bytes = rpc.debugd_req(
        "GET", "/api/screenshot", {"panel": "inner", "scale": 2, "format": "png", "quality": 85}
    )
    png_stats: dict[str, Any] = {"valid": False, "lit_percent": 0.0, "unique_colours": 0, "content_rows": 0, "is_black_or_flat": True}
    if sh_code == 200 and sh_bytes:
        (app_run_dir / "shot-end.png").write_bytes(sh_bytes)
        png_stats = analyze_png_screenshot(sh_bytes)

    doctor_mod = _load_sibling_module("zizhan_klog_doctor", "zizhan-klog-doctor.py")
    triage_mod = _load_sibling_module("zizhan_crash_triage", "zizhan-crash-triage.py")

    with tempfile.TemporaryDirectory(prefix="zizhan-ipa-sym-") as sym_td:
        bins = _extract_binaries_for_symbolication(ipa_path, Path(sym_td))
        symbolizer = triage_mod.AdaptiveSymbolizer(dsc_dir=dsc_dir, binaries=bins)
        raw_crashes = triage_mod.parse_log_crashes(win_text, source_name="window-klog.txt")
        triage_doc = triage_mod.triage_records(raw_crashes, symbolizer)

    (app_run_dir / "triage.json").write_text(
        scrub_text(json.dumps(triage_doc, indent=2, ensure_ascii=False) + "\n", src, [token]),
        encoding="utf-8",
    )

    doc_check = doctor_mod.analyze_klog(win_logs if win_logs else b"idle\n", label=pf["app_slug"])
    redline_hits = int((doc_check.get("redlines") or {}).get("total_redline_hits", 0))

    sampled_on_hang = False
    crash_top_symbol: str | None = None
    reason_s = "ok"

    if crashed_early or triage_doc["crash_count"] > 0:
        verdict_code, crash_top_symbol = _map_crash_to_verdict(triage_doc, pf, win_text)
        status_s = "FAIL"
        reason_s = f"crashed_at_{survived_s}s"
    elif not png_stats.get("valid") or png_stats.get("is_black_or_flat"):
        # Black/flat screen or corrupt capture -> trigger kernel thread stack sample & mark WARN_BLACK_OR_FROZEN
        rpc.debugd_req("POST", "/api/sample", {"proc": exec_name[:31], "seconds": 3})
        sampled_on_hang = True
        verdict_code = "WARN_BLACK_OR_FROZEN"
        status_s = "FAIL"
        reason_s = (
            f"black_or_flat_screen(valid={png_stats.get('valid')},"
            f"lit={png_stats.get('lit_percent')}%,colours={png_stats.get('unique_colours')},"
            f"rows={png_stats.get('content_rows')})"
        )
    elif redline_hits > 0:
        rl_cats = [k for k, v in (doc_check.get("redlines", {}).get("categories") or {}).items() if v.get("count", 0) > 0]
        verdict_code = "FAIL_JETSAM_OOM" if "jetsam" in rl_cats else "FAIL_METAL_GPU"
        status_s = "FAIL"
        reason_s = f"kernel_redline:{','.join(rl_cats)}"
    else:
        verdict_code = "PASS_ALIVE_RENDERED"
        status_s = "PASS"
        reason_s = "survived_and_rendered"

    # Cleanup: return to Home screen
    rpc.debugd_req("POST", "/api/input", {"op": "key", "name": "home", "ms": 80})

    res = {
        "schema": RUN_SCHEMA,
        "run_id": ts_slug,
        "git_sha": git_sha,
        "os_trial": os_trial,
        "boot_flags": boot_flags,
        "ipa_sha256": pf["ipa_sha256"],
        "app_slug": pf["app_slug"],
        "bundle_id": bundle_id,
        "version": pf["version"],
        "preflight": pf,
        "mode": "live_device",
        "status": status_s,
        "verdict_code": verdict_code,
        "reason": reason_s,
        "survived_s": survived_s,
        "lit_percent": png_stats.get("lit_percent", 0.0),
        "unique_colours": png_stats.get("unique_colours", 0),
        "content_rows": png_stats.get("content_rows", 0),
        "sampled_on_hang": sampled_on_hang,
        "crash_top_symbol": crash_top_symbol,
        "ui_steps_executed": ui_steps_executed,
        "ui_steps_ok": ui_steps_ok,
    }
    _save_run_result(app_run_dir, res, src, token)
    return res


def _make_fail_result(
    run_id: str,
    git_sha: str,
    os_trial: str,
    boot_flags: str,
    pf: dict[str, Any],
    verdict_code: str,
    reason: str,
) -> dict[str, Any]:
    return {
        "schema": RUN_SCHEMA,
        "run_id": run_id,
        "git_sha": git_sha,
        "os_trial": os_trial,
        "boot_flags": boot_flags,
        "ipa_sha256": pf["ipa_sha256"],
        "app_slug": pf["app_slug"],
        "bundle_id": pf["bundle_id"],
        "version": pf["version"],
        "preflight": pf,
        "mode": "live_device",
        "status": "FAIL",
        "verdict_code": verdict_code,
        "reason": reason,
        "survived_s": 0.0,
        "lit_percent": 0.0,
        "unique_colours": 0,
        "content_rows": 0,
        "sampled_on_hang": False,
        "crash_top_symbol": None,
    }


def _save_run_result(app_run_dir: Path, res: dict[str, Any], src: Path, token: str) -> None:
    (app_run_dir / "result.json").write_text(
        scrub_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", src, [token]),
        encoding="utf-8",
    )


def update_compat_matrix(matrix_path: Path, run_results: Sequence[dict[str, Any]], src: Path) -> dict[str, Any]:
    """Incrementally update `compat-matrix.json` and compute `FIXED` / `REGRESSED` / `NEW` / `UNCHANGED`."""
    assert_outside_repo(matrix_path, "matrix")
    matrix_path.parent.mkdir(parents=True, exist_ok=True)
    if matrix_path.is_file():
        try:
            mat = json.loads(matrix_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            mat = {}
    else:
        mat = {}

    apps: dict[str, Any] = mat.get("apps") if isinstance(mat.get("apps"), dict) else {}
    now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    for res in run_results:
        if res.get("mode") == "dry_run":
            continue
        sha_key = str(res["ipa_sha256"])
        pf = res.get("preflight") or {}
        entry = apps.get(sha_key)
        if not isinstance(entry, dict):
            entry = {
                "app_slug": res.get("app_slug"),
                "bundle_id": res.get("bundle_id"),
                "version": res.get("version"),
                "static_profile": {
                    "arm64": pf.get("arm64"),
                    "cryptid": pf.get("cryptid"),
                    "code_sig_page_bytes": pf.get("code_sig_page_bytes"),
                    "min_os": pf.get("min_os"),
                    "frameworks": pf.get("frameworks") or [],
                    "engine_tags": pf.get("engine_tags") or [],
                    "warnings": pf.get("warnings") or [],
                },
                "history": [],
            }
            apps[sha_key] = entry

        hist: list[dict[str, Any]] = entry.setdefault("history", [])
        prev_verdict = hist[-1].get("verdict_code") if hist else None
        cur_verdict = str(res["verdict_code"])

        if prev_verdict is None:
            delta = "NEW"
        elif prev_verdict != "PASS_ALIVE_RENDERED" and cur_verdict == "PASS_ALIVE_RENDERED":
            delta = "FIXED"
        elif prev_verdict == "PASS_ALIVE_RENDERED" and cur_verdict != "PASS_ALIVE_RENDERED":
            delta = "REGRESSED"
        elif prev_verdict == cur_verdict:
            delta = "UNCHANGED"
        else:
            delta = "CHANGED_FAIL"

        hist.append(
            {
                "run_id": res.get("run_id"),
                "git_sha": res.get("git_sha"),
                "os_trial": res.get("os_trial"),
                "boot_flags": res.get("boot_flags"),
                "verdict_code": cur_verdict,
                "survived_s": res.get("survived_s"),
                "lit_percent": res.get("lit_percent"),
                "crash_top_symbol": res.get("crash_top_symbol"),
            }
        )
        entry["latest_verdict"] = cur_verdict
        entry["delta_vs_prev"] = delta

    out_mat = {
        "schema": MATRIX_SCHEMA,
        "updated_at": now_iso,
        "apps": apps,
    }
    matrix_path.write_text(
        scrub_text(json.dumps(out_mat, indent=2, ensure_ascii=False) + "\n", src),
        encoding="utf-8",
    )
    md_path = matrix_path.with_suffix(".md")
    md_path.write_text(scrub_text(render_matrix_markdown(out_mat, anonymize=False), src), encoding="utf-8")
    return out_mat


def render_matrix_markdown(mat: dict[str, Any], anonymize: bool = False) -> str:
    apps = mat.get("apps") or {}
    lines = [
        "# 第三方脱壳 IPA 自动化兼容性矩阵" + ("（匿名脱敏版）" if anonymize else ""),
        "",
        f"- **更新时间**：`{mat.get('updated_at', '-')}`",
        f"- **应用总数**：`{len(apps)}`",
        "",
        "| 应用标识 | 版本 / 引擎 | 最新结论 (`verdict_code`) | 演进 (`delta`) | 存活 (s) | 点亮率 | 栈顶符号 / 原因 |",
        "| --- | --- | --- | :---: | ---: | ---: | --- |",
    ]
    for idx, (_, entry) in enumerate(sorted(apps.items()), 1):
        ident = f"`APP-{idx:03d}`" if anonymize else f"`{entry.get('app_slug')}` (`{entry.get('bundle_id') or '-'}`)"
        sp = entry.get("static_profile") or {}
        eng = ",".join(sp.get("engine_tags") or []) or "UIKit"
        ver_s = eng if anonymize else f"`{entry.get('version') or '-'}` ({eng})"
        hist = entry.get("history") or []
        last = hist[-1] if hist else {}
        sym_s = str(last.get("crash_top_symbol") or "-").replace("|", "\\|")
        lines.append(
            f"| {ident} | {ver_s} | **`{entry.get('latest_verdict')}`** | "
            f"`{entry.get('delta_vs_prev')}` | {last.get('survived_s', 0.0)} | "
            f"{last.get('lit_percent', 0.0)}% | {sym_s} |"
        )
    lines.append("")
    return "\n".join(lines)


def _resolve_ipa_inputs(ipa: str | None, ipa_dir: str | None, src: Path) -> list[Path]:
    if ipa:
        p = Path(ipa)
        if not p.is_file():
            raise SystemExit(f"IPA file does not exist: {p}")
        return [p]
    raw_dir = ipa_dir or os.environ.get("ZIZHAN_IPA_DIR", "")
    d = Path(raw_dir) if raw_dir else (src / "work/ipa-compat/ipas")
    if not d.is_dir():
        return []
    return sorted(
        p for p in d.iterdir() if p.is_file() and p.name.lower().endswith((".ipa", ".tipa"))
    )


def _is_watch_stub_member(member: str, app_prefix: str) -> bool:
    return (
        member == "Watch"
        or member.startswith("Watch/")
        or member == app_prefix + "Watch"
        or member.startswith(app_prefix + "Watch/")
    )


def repack_ipa_compat(
    src_ipa: Path,
    dst_ipa: Path,
    *,
    inject_swift_rpath: bool = True,
    inject_system_frameworks_rpath: bool = False,
    disable_impeller: bool = False,
    strip_watch: bool = True,
    resign_4k: bool = True,
    check_disk_space: bool = True,
) -> dict[str, Any]:
    """Stream-repack an IPA with UAT-54 LC_RPATH /usr/lib/swift injection, UAT-55 optional
    FLTEnableImpeller=false, and UAT-58 ZIP64 / disk-space / Watch-stub / nested-Mach-O hardening.
    """
    assert_outside_repo(dst_ipa, "repack-out")
    if not src_ipa.is_file():
        raise FileNotFoundError(f"Source IPA not found: {src_ipa}")
    ipa_bytes = src_ipa.stat().st_size
    if check_disk_space:
        ok_space, avail_b, req_b = check_disk_free_for_ipa(dst_ipa.parent, ipa_bytes)
        if not ok_space:
            raise OSError(
                f"INSUFFICIENT_DISK_SPACE: avail={avail_b // (1024 * 1024)}MiB req={req_b // (1024 * 1024)}MiB"
            )

    summary: dict[str, Any] = {
        "src_ipa": src_ipa.name,
        "dst_ipa": dst_ipa.name,
        "rpath_injected": [],
        "rpath_skipped": [],
        "resigned_4k": [],
        "impeller_disabled": False,
        "flutter_detected": False,
        "flutter_skia_present": False,
        "flutter_skia_stripped": False,
        "watch_entries_stripped": 0,
        "warnings": [],
    }

    with zipfile.ZipFile(src_ipa, "r") as zf:
        safe_ok, safe_msg = _check_zip_safety(zf)
        if not safe_ok:
            raise ValueError(f"UNSAFE_ZIP_ARCHIVE:{safe_msg}")

        names = zf.namelist()
        names_set = set(names)
        info_candidates = [nm for nm in names if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", nm)]
        if not info_candidates:
            raise ValueError("MISSING_PAYLOAD_APP_INFO_PLIST")
        info_member = sorted(info_candidates)[0]
        app_prefix = info_member[: -len("Info.plist")]
        info_raw = _read_zip_member_bounded(zf, info_member, MAX_PLIST_READ_BYTES)
        plist_obj = plistlib.loads(info_raw)
        if not isinstance(plist_obj, dict):
            raise ValueError("INVALID_INFO_PLIST_ROOT")
        bundle_id = str(plist_obj.get("CFBundleIdentifier") or "").strip()
        exec_name = str(plist_obj.get("CFBundleExecutable") or "").strip()
        if not bundle_id or not exec_name:
            raise ValueError("MISSING_BUNDLE_ID_OR_EXECUTABLE")

        fw_prefix = app_prefix + "Frameworks/"
        bundled_rpath_names = {
            Path(nm).name for nm in names if nm.startswith(fw_prefix) and not nm.endswith("/")
        }
        macho_targets = {m for m, _ in _discover_macho_members(zf, app_prefix, exec_name)}
        expected_bids, _ = _discover_expected_bundle_ids(zf, app_prefix, exec_name, bundle_id)

        has_flutter = any("Flutter.framework/" in nm for nm in names_set)
        summary["flutter_detected"] = has_flutter
        if has_flutter:
            fl_bins = [nm for nm in names if nm.endswith("Flutter.framework/Flutter")]
            if fl_bins:
                fl_raw = _read_zip_member_bounded(zf, fl_bins[0], MAX_MACHO_READ_BYTES)
                if b"FlutterDarwinContextMetalSkia" in fl_raw or b"GrDirectContext::performDeferredCleanup" in fl_raw:
                    summary["flutter_skia_present"] = True
                if b"Impeller opt-out unavailable" in fl_raw:
                    summary["flutter_skia_stripped"] = True

        modified_info: bytes | None = None
        if disable_impeller and has_flutter:
            plist_mut = dict(plist_obj)
            plist_mut["FLTEnableImpeller"] = False
            fmt = plistlib.FMT_BINARY if info_raw.startswith(b"bplist00") else plistlib.FMT_XML
            modified_info = plistlib.dumps(plist_mut, fmt=fmt)
            summary["impeller_disabled"] = True
            if summary["flutter_skia_stripped"]:
                summary["warnings"].append("WARN_FLUTTER_SKIA_STRIPPED_OPTOUT_INEFFECTIVE")

        dst_ipa.parent.mkdir(parents=True, exist_ok=True)
        tmp_out = dst_ipa.parent / f".{dst_ipa.name}.tmp.{os.getpid()}"
        try:
            with zipfile.ZipFile(tmp_out, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zout:
                for zi in zf.infolist():
                    nm = zi.filename
                    if strip_watch and _is_watch_stub_member(nm, app_prefix):
                        summary["watch_entries_stripped"] += 1
                        continue

                    out_zi = zipfile.ZipInfo(filename=nm, date_time=zi.date_time)
                    out_zi.compress_type = zi.compress_type
                    out_zi.external_attr = zi.external_attr
                    out_zi.create_system = zi.create_system

                    if nm == info_member and modified_info is not None:
                        zout.writestr(out_zi, modified_info)
                        continue

                    if inject_swift_rpath and nm in macho_targets and not nm.endswith("/"):
                        raw_bin = _read_zip_member_bounded(zf, nm, MAX_MACHO_READ_BYTES)
                        m_info = inspect_macho_bytes(raw_bin, nm[len(app_prefix) :])
                        missing_swift = [
                            Path(str(dl["path"])).name
                            for dl in m_info.get("linked_dylibs") or []
                            if str(dl["path"]).startswith("@rpath/libswift")
                            and Path(str(dl["path"])).name not in bundled_rpath_names
                        ]
                        cur_rpaths = list(m_info.get("rpaths") or [])
                        changed = False
                        if missing_swift:
                            want_rpaths = ["/usr/lib/swift"]
                            if inject_system_frameworks_rpath:
                                want_rpaths.append("/System/Library/Frameworks")
                            for rp in want_rpaths:
                                if rp in cur_rpaths:
                                    continue
                                patched, did_inj, st_code = inject_macho_rpath_bytes(raw_bin, rp)
                                if did_inj:
                                    raw_bin = patched
                                    changed = True
                                    summary["rpath_injected"].append({"binary": nm, "rpath": rp})
                                elif st_code != "ALREADY_PRESENT":
                                    summary["rpath_skipped"].append({"binary": nm, "rpath": rp, "reason": st_code})
                                    summary["warnings"].append(f"WARN_RPATH_INJECT_SKIPPED:{nm}:{st_code}")
                        if changed and resign_4k and not m_info.get("is_fat"):
                            sig_ident = expected_bids.get(nm) or m_info.get("cd_ident") or bundle_id
                            raw_bin = resign_macho_adhoc_4k_bytes(raw_bin, sig_ident)
                            summary["resigned_4k"].append(nm)
                        zout.writestr(out_zi, raw_bin)
                        continue

                    # Stream untouched members in 256 KiB chunks so >1 GiB IPAs stay constant-RAM.
                    if nm.endswith("/"):
                        zout.writestr(out_zi, b"")
                    else:
                        with zf.open(zi, "r") as src_fh, zout.open(out_zi, "w", force_zip64=(zi.file_size >= 0xFFFFFFFF)) as dst_fh:
                            while True:
                                chunk = src_fh.read(262144)
                                if not chunk:
                                    break
                                dst_fh.write(chunk)
            os.replace(tmp_out, dst_ipa)
        except Exception:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass
            raise
    return summary


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Decrypted IPA static preflight, live runner, and compatibility matrix.")
    sub = p.add_subparsers(dest="subcmd", required=True)

    # 1. preflight
    sp_pf = sub.add_parser("preflight", help="Pure-host static Mach-O / cryptid / Info.plist preflight")
    sp_pf.add_argument("--ipa", default="", help="Single .ipa file path")
    sp_pf.add_argument("--ipa-dir", default="", help="Directory of .ipa files (default: $ZIZHAN_IPA_DIR)")
    sp_pf.add_argument("--batch-dir", default="", help="Recursively scan directory of .ipa files for batch matrix export (DU-246)")
    sp_pf.add_argument("--work-dir", default="", help="External work dir (default: $ZIZHAN_SRC/work/ipa-compat)")
    sp_pf.add_argument("--dsc-dir", default=os.environ.get("ZIZHAN_DSC_DIR", ""), help="Optional extracted DSC_DIR")
    sp_pf.add_argument("--out", default="", help="Optional preflight JSON output path (must be outside repo)")
    sp_pf.add_argument("--export-md", default="", help="Optional Markdown compatibility table export path (must be outside repo)")
    sp_pf.add_argument("--report-zh", action="store_true", help="Print graded Chinese compatibility report")
    sp_pf.add_argument("--quiet", action="store_true")

    # 2. run
    sp_run = sub.add_parser("run", help="Run end-to-end static preflight + device sandbox + matrix update")
    sp_run.add_argument("--ipa", default="", help="Single .ipa file path")
    sp_run.add_argument("--ipa-dir", default="", help="Directory of .ipa files (default: $ZIZHAN_IPA_DIR)")
    sp_run.add_argument("--work-dir", default="", help="External work dir (default: $ZIZHAN_SRC/work/ipa-compat)")
    sp_run.add_argument("--host", default=os.environ.get("ZIZHAN_HOST", ""), help="Phone LAN IP")
    sp_run.add_argument("--installer-port", type=int, default=8088, help="ZizhanInstaller HTTP port (default: 8088)")
    sp_run.add_argument("--debugd-port", type=int, default=8089, help="zizhand HTTP port (default: 8089)")
    sp_run.add_argument("--token-file", default="", help="Bearer token file path")
    sp_run.add_argument("--survive-seconds", type=float, default=20.0, help="Post-launch survival window seconds")
    sp_run.add_argument("--install-timeout", type=float, default=90.0, help="Install log witness timeout seconds")
    sp_run.add_argument("--poll-interval", type=float, default=0.5, help="klog poll interval seconds")
    sp_run.add_argument("--assume-installed", action="store_true", help="Skip upload and launch bundle directly")
    sp_run.add_argument("--auto-tap-installer", action="store_true", help="Tap first ZizhanInstaller item automatically")
    sp_run.add_argument("--dry-run", action="store_true", help="Run static preflight only without touching phone")
    sp_run.add_argument("--dsc-dir", default=os.environ.get("ZIZHAN_DSC_DIR", ""), help="Optional extracted DSC_DIR")
    sp_run.add_argument("--run-id", default="", help="Explicit run identifier for matrix history")
    sp_run.add_argument("--git-sha", default="unknown", help="Kernel/repo Git SHA tag for matrix history")
    sp_run.add_argument("--os-trial", default="unknown", help="OS image tag for matrix history")
    sp_run.add_argument("--boot-flags", default="default", help="Boot arguments tag for matrix history")
    sp_run.add_argument("--ui-steps", default="", help="Optional JSON file of scripted UI steps (tap/swipe/key/sleep/shot)")
    sp_run.add_argument("--quiet", action="store_true")

    # 3. matrix
    sp_mat = sub.add_parser("matrix", help="Render or anonymize compat-matrix.json")
    sp_mat.add_argument("--work-dir", default="", help="External work dir containing compat-matrix.json")
    sp_mat.add_argument("--anonymize-export", default="", help="Export anonymized Markdown table outside repo")
    sp_mat.add_argument("--quiet", action="store_true")

    # 4. repack (UAT-54 / UAT-55 / UAT-58)
    sp_rp = sub.add_parser("repack", help="Stream-repack an IPA with LC_RPATH /usr/lib/swift, optional FLTEnableImpeller=false, and Watch stub stripping")
    sp_rp.add_argument("--ipa", required=True, help="Source .ipa file path")
    sp_rp.add_argument("--out", required=True, help="Output .ipa file path (must be outside repo)")
    sp_rp.add_argument("--no-swift-rpath", action="store_true", help="Disable automatic LC_RPATH /usr/lib/swift injection")
    sp_rp.add_argument("--add-system-frameworks-rpath", action="store_true", help="Also inject /System/Library/Frameworks LC_RPATH when needed")
    sp_rp.add_argument("--disable-impeller", action="store_true", help="Write FLTEnableImpeller=false into Info.plist for Flutter apps")
    sp_rp.add_argument("--keep-watch", action="store_true", help="Keep Watch/ companion stub directory")
    sp_rp.add_argument("--no-resign-4k", action="store_true", help="Skip 4K Ad-hoc re-signing after Mach-O LC_RPATH patch")
    sp_rp.add_argument("--quiet", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    src = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
    work_dir = Path(args.work_dir) if getattr(args, "work_dir", "") else (src / "work/ipa-compat")
    assert_outside_repo(work_dir, "work-dir")

    if args.subcmd == "preflight":
        out_p = assert_outside_repo(args.out, "out") if args.out else (work_dir / "preflight.json")
        md_p = assert_outside_repo(args.export_md, "export-md") if getattr(args, "export_md", "") else None
        if getattr(args, "batch_dir", ""):
            bdir = Path(args.batch_dir)
            ipas = (
                sorted(p for p in bdir.rglob("*") if p.is_file() and p.name.lower().endswith((".ipa", ".tipa")))
                if bdir.is_dir()
                else []
            )
        else:
            ipas = _resolve_ipa_inputs(args.ipa or None, args.ipa_dir or None, src)
        dsc_p = Path(args.dsc_dir) if args.dsc_dir else None
        items = [preflight_ipa(p, dsc_dir=dsc_p) for p in ipas]
        grade_counts: dict[str, int] = {
            "A_NATIVE_READY": 0,
            "B_READY_WITH_WARNINGS": 0,
            "C_HIGH_RISK": 0,
            "F_REJECTED": 0,
        }
        for it in items:
            g = str(it.get("compat_grade") or "F_REJECTED")
            grade_counts[g] = grade_counts.get(g, 0) + 1
        batch_summary = summarize_preflight_batch(items)
        payload = {
            "schema": PREFLIGHT_SCHEMA,
            "count": len(items),
            "grade_counts": grade_counts,
            "unique_bundle_ids": batch_summary["unique_bundle_ids"],
            "duplicate_bundle_ids": batch_summary["duplicate_bundle_ids"],
            "sdk_distribution": batch_summary["sdk_distribution"],
            "min_os_distribution": batch_summary["min_os_distribution"],
            "top_warnings": batch_summary["top_warnings"],
            "top_reject_reasons": batch_summary["top_reject_reasons"],
            "items": items,
        }
        if out_p is not None:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(scrub_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", src), encoding="utf-8")
        md_text = scrub_text(format_preflight_report_zh(items), src)
        if md_p is not None:
            md_p.parent.mkdir(parents=True, exist_ok=True)
            md_p.write_text(md_text, encoding="utf-8")
        if not args.quiet:
            if getattr(args, "report_zh", False):
                sys.stdout.write(md_text)
            else:
                sys.stdout.write(scrub_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", src))
        return 0 if all(it["static_status"] == "READY_FOR_DEVICE" for it in items) else 1

    if args.subcmd == "run":
        ipas = _resolve_ipa_inputs(args.ipa or None, args.ipa_dir or None, src)
        if not ipas:
            raise SystemExit("No .ipa files found in --ipa / --ipa-dir / ZIZHAN_IPA_DIR")
        tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
        if not tok:
            tf = Path(args.token_file) if args.token_file else (src / "work/.zizhan-dbg-token")
            if tf.is_file():
                tok = tf.read_text(encoding="utf-8", errors="ignore").strip()
        dsc_p = Path(args.dsc_dir) if args.dsc_dir else None
        ui_steps_list: list[dict[str, Any]] = []
        if args.ui_steps:
            loaded_steps = json.loads(Path(args.ui_steps).read_text(encoding="utf-8"))
            if not isinstance(loaded_steps, list):
                raise SystemExit("--ui-steps JSON must be a list of step objects")
            ui_steps_list = loaded_steps
        resolved_host = args.host.strip()
        if resolved_host.lower() == "auto" and not args.dry_run:
            resolved_host = discover_debugd_host(tok, debugd_port=args.debugd_port)
            if not resolved_host:
                raise SystemExit("Unable to auto-discover phone debugd host via ARP OUI 0:3:7f")
        results: list[dict[str, Any]] = []
        for p in ipas:
            r = execute_single_ipa(
                ipa_path=p,
                work_dir=work_dir,
                src=src,
                host=resolved_host,
                installer_port=args.installer_port,
                debugd_port=args.debugd_port,
                token=tok,
                survive_seconds=args.survive_seconds,
                install_timeout=args.install_timeout,
                poll_interval=args.poll_interval,
                assume_installed=args.assume_installed,
                auto_tap_installer=args.auto_tap_installer,
                dry_run=args.dry_run,
                dsc_dir=dsc_p,
                run_id=args.run_id,
                git_sha=args.git_sha,
                os_trial=args.os_trial,
                boot_flags=args.boot_flags,
                ui_steps=ui_steps_list,
            )
            results.append(r)

        mat_path = work_dir / "compat-matrix.json"
        mat = update_compat_matrix(mat_path, results, src)
        if not args.quiet:
            sys.stdout.write(scrub_text(render_matrix_markdown(mat, anonymize=False), src, [tok]))
        if args.dry_run:
            return 0 if all(r["status"] != "FAIL" for r in results) else 1
        return 0 if all(r["verdict_code"] == "PASS_ALIVE_RENDERED" for r in results) else 1

    if args.subcmd == "matrix":
        mat_path = work_dir / "compat-matrix.json"
        if not mat_path.is_file():
            raise SystemExit(f"Matrix file not found: {mat_path}")
        mat = json.loads(mat_path.read_text(encoding="utf-8"))
        if args.anonymize_export:
            anon_p = assert_outside_repo(args.anonymize_export, "anonymize-export")
            assert anon_p is not None
            anon_p.parent.mkdir(parents=True, exist_ok=True)
            anon_p.write_text(scrub_text(render_matrix_markdown(mat, anonymize=True), src), encoding="utf-8")
        if not args.quiet:
            sys.stdout.write(scrub_text(render_matrix_markdown(mat, anonymize=bool(args.anonymize_export)), src))
        return 0

    if args.subcmd == "repack":
        src_p = Path(args.ipa)
        out_p = assert_outside_repo(args.out, "repack-out")
        assert out_p is not None
        rep_summary = repack_ipa_compat(
            src_p,
            out_p,
            inject_swift_rpath=not args.no_swift_rpath,
            inject_system_frameworks_rpath=bool(args.add_system_frameworks_rpath),
            disable_impeller=bool(args.disable_impeller),
            strip_watch=not args.keep_watch,
            resign_4k=not args.no_resign_4k,
        )
        if not args.quiet:
            sys.stdout.write(scrub_text(json.dumps(rep_summary, indent=2, ensure_ascii=False) + "\n", src))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
