#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unified crash harvester, adaptive 22H374 symbolizer, and root-cause card generator for zizhan.

Pure Python 3 standard library, host-only, read-only, zero kernel or userland modifications.

Supported crash inputs (5 formats normalized into `CrashRecord` IR):
  1. iOS 18 `.ips` JSON v2 (`bug_type` 309 crash, 298 Jetsam, 210 kernel panic) & text `.crash`
  2. XNU `Pong UI crash: <proc>[<pid>] exception=...` (`0001` / `0024` / `0029`) + register text
  3. XNU `Pong UI crash: <proc>[<pid>] abort ns=...` (`0033` `abort_with_payload`)
  4. Userland `Zizhan App18 <proc> image=...` + `Zizhan App18 fatal signal=...` + `dyld` / `Jetsam`
  5. Darwin 24 XNU kernel `panic(cpu ...)` + `Kernel slide:` + `lr: ... fp: ...` backtraces

Adaptive symbolication across 3 address spaces:
  - Space 1 (`22H374` `dyld_shared_cache`, `unslid >= 0x180000000` or `source == "P"`):
    `DSC_DIR` (`.dscsym-index.json`) -> `$ZIZHAN_DSC` (`ipsw dyld a2s`) -> `<Image> + 0x<offset>`
  - Space 2 (App / nested `.dylib` / `libpong-ui18.dylib`, `0x100000000 <= addr < 0x180000000`):
    UUID-verified local Mach-O via `llvm-symbolizer` -> `atos` -> pure-Python `LC_SYMTAB` -> offset
  - Space 3 (XNU kernel `>= 0xfffffe0000000000`):
    `--kernel` Mach-O via `llvm-symbolizer` -> `atos` -> pure-Python `LC_SYMTAB` -> offset
"""
from __future__ import annotations

import argparse
import bisect
import getpass
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from typing import Any, Sequence


def _write_text_atomic(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=dest.name + ".", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

REPO = Path(__file__).resolve().parents[3]
SCHEMA = "zizhan-crash-triage-v1"

MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
CPU_TYPE_ARM64 = 0x0100000C
LC_SYMTAB = 0x02
LC_SEGMENT_64 = 0x19
LC_UUID = 0x1B

DSC_BASE_VA = 0x180000000
APP_DEFAULT_BASE_VA = 0x100000000
KERNEL_MIN_VA = 0xFFFFFE0000000000

MACH_EXC_NAMES = {
    1: "EXC_BAD_ACCESS",
    2: "EXC_BAD_INSTRUCTION",
    3: "EXC_ARITHMETIC",
    5: "EXC_SOFTWARE",
    6: "EXC_BREAKPOINT",
    10: "EXC_CRASH",
    11: "EXC_RESOURCE",
    12: "EXC_GUARD",
}

SIGNAL_NAMES = {
    4: "SIGILL",
    5: "SIGTRAP",
    6: "SIGABRT",
    9: "SIGKILL",
    10: "SIGBUS",
    11: "SIGSEGV",
}

ABORT_NS_NAMES = {
    1: "JETSAM",
    6: "DYLD",
    7: "LIBXPC",
    9: "SANDBOX",
    10: "SPRINGBOARD",
    15: "RUNNINGBOARD",
    18: "CODESIGNING",
    22: "WATCHDOG",
}

PRIVATE_IPV4_RE = re.compile(
    r"(?<![\d.])(?:10(?:\.\d{1,3}){3}"
    r"|192" + r"\.168(?:\.\d{1,3}){2}"
    r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])"
)
HOST_HOME_PATH_RE = re.compile(
    chr(47) + r"(?:Users|home)" + chr(47) + r"[^/\s\"':]+"
)
BUILDER_TAG_RE = re.compile(r";\s*[A-Za-z0-9._-]+:ios-obj/")


def scrub_text(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Redact tokens, host user paths, builder tags, and RFC1918 LAN IPs."""
    out = text
    env_tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    secrets = [s for s in (*extra_secrets, env_tok) if s and len(s) >= 4]
    for sec in secrets:
        out = out.replace(sec, "<REDACTED_TOKEN>")

    repo_s = str(REPO)
    if repo_s:
        out = out.replace(repo_s, "$REPO")
    src_env = os.environ.get("ZIZHAN_SRC", "").strip()
    if src_env:
        out = out.replace(src_env, "$ZIZHAN_SRC")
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


def scrub_json_obj(obj: Any, extra_secrets: Sequence[str] = ()) -> Any:
    """Recursively scrub string leaf values and sanitize non-finite floats without mutating JSON syntax."""
    if isinstance(obj, str):
        return scrub_text(obj, extra_secrets=extra_secrets)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, list):
        return [scrub_json_obj(item, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, tuple):
        return [scrub_json_obj(item, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, dict):
        return {k: scrub_json_obj(v, extra_secrets=extra_secrets) for k, v in obj.items()}
    return obj


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_list(val: Any) -> list[Any]:
    return val if isinstance(val, list) else []


def _as_str(val: Any, default: str = "") -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if isinstance(val, float) and not math.isfinite(val):
            return default
        return str(val)
    return default


def _norm_uuid(u: Any) -> str:
    if not isinstance(u, str) or not u:
        return ""
    return u.replace("-", "").strip().lower()


def _parse_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else default
    if not isinstance(val, str):
        return default
    s = val.strip()
    if not s or s == "(null)":
        return default
    try:
        return int(s, 16) if s.startswith(("0x", "0X")) else int(s, 0)
    except ValueError:
        try:
            return int(s, 16)
        except ValueError:
            return default


class MachOImageInfo:
    """Lightweight pure-Python Mach-O 64 reader (`__TEXT`, `LC_UUID`, `LC_SYMTAB`)."""

    def __init__(self, path: Path):
        self.path = path
        self.name = path.name
        self.uuid: str = ""
        self.text_vmaddr: int = 0
        self.text_vmsize: int = 0
        self.code_ranges: list[tuple[int, int]] = []
        self.valid: bool = False
        self._sym_addrs: list[int] = []
        self._sym_names: list[str] = []
        self._load()

    def _select_arm64_slice(self, data: bytes) -> bytes | None:
        if len(data) < 32:
            return None
        be_magic = struct.unpack_from(">I", data, 0)[0]
        le_magic = struct.unpack_from("<I", data, 0)[0]
        if le_magic == MH_MAGIC_64:
            return data
        if be_magic == FAT_MAGIC and len(data) >= 8:
            nfat = struct.unpack_from(">I", data, 4)[0]
            pos = 8
            for _ in range(min(nfat, 16)):
                if pos + 20 > len(data):
                    break
                cputype, _, offset, size, _ = struct.unpack_from(">IIIII", data, pos)
                if cputype == CPU_TYPE_ARM64 and offset + size <= len(data):
                    return data[offset : offset + size]
                pos += 20
        elif be_magic == FAT_MAGIC_64 and len(data) >= 8:
            nfat = struct.unpack_from(">I", data, 4)[0]
            pos = 8
            for _ in range(min(nfat, 16)):
                if pos + 32 > len(data):
                    break
                cputype, _, offset, size, _, _ = struct.unpack_from(">IIQQII", data, pos)
                if cputype == CPU_TYPE_ARM64 and offset + size <= len(data):
                    return data[offset : offset + size]
                pos += 32
        return None

    def _load(self) -> None:
        try:
            if not self.path.is_file():
                return
            with self.path.open("rb") as fh:
                head = fh.read(4)
                if len(head) < 4:
                    return
                le_m = struct.unpack_from("<I", head, 0)[0]
                be_m = struct.unpack_from(">I", head, 0)[0]
                if le_m != MH_MAGIC_64 and be_m not in (FAT_MAGIC, FAT_MAGIC_64):
                    return
                raw = head + fh.read()
        except OSError:
            return
        sl = self._select_arm64_slice(raw)
        if sl is None or len(sl) < 32:
            return
        magic, _, _, _, ncmds, sizeofcmds, _, _ = struct.unpack_from("<IIIIIIII", sl, 0)
        if magic != MH_MAGIC_64 or 32 + sizeofcmds > len(sl):
            return

        off = 32
        symtab_params: tuple[int, int, int, int] | None = None
        code_segs = (b"__TEXT", b"__TEXT_EXEC", b"__KLD", b"__PLK_TEXT_EXEC", b"__PRELINK_TEXT")
        for _ in range(ncmds):
            if off + 8 > 32 + sizeofcmds:
                break
            cmd, cmdsize = struct.unpack_from("<II", sl, off)
            if cmdsize < 8 or off + cmdsize > 32 + sizeofcmds:
                break
            if cmd == LC_SEGMENT_64 and cmdsize >= 72:
                seg = sl[off + 8 : off + 24].split(b"\x00", 1)[0]
                vmaddr, vmsize = struct.unpack_from("<QQ", sl, off + 24)
                _, initprot = struct.unpack_from("<II", sl, off + 56)
                if seg == b"__TEXT":
                    self.text_vmaddr = vmaddr
                    self.text_vmsize = vmsize
                if vmsize > 0 and (seg in code_segs or (initprot & 0x4) != 0):
                    self.code_ranges.append((vmaddr, vmaddr + vmsize))
            elif cmd == LC_UUID and cmdsize >= 24:
                self.uuid = sl[off + 8 : off + 24].hex().lower()
            elif cmd == LC_SYMTAB and cmdsize >= 24:
                symtab_params = struct.unpack_from("<IIII", sl, off + 8)
            off += cmdsize

        if self.text_vmsize == 0 and not self.code_ranges:
            return
        if self.text_vmsize > 0 and not self.code_ranges:
            self.code_ranges.append((self.text_vmaddr, self.text_vmaddr + self.text_vmsize))
        self.valid = True

        if symtab_params is not None:
            symoff, nsyms, stroff, strsize = symtab_params
            if symoff + nsyms * 16 <= len(sl) and stroff + strsize <= len(sl):
                strtab = sl[stroff : stroff + strsize]
                pairs: list[tuple[int, str]] = []
                for idx in range(nsyms):
                    n_strx, n_type, _, _, n_value = struct.unpack_from("<IBBHQ", sl, symoff + idx * 16)
                    # Keep non-STAB section symbols (N_SECT = 0x0e) with non-zero virtual address
                    if (n_type & 0xE0) != 0 or (n_type & 0x0E) != 0x0E or n_value == 0:
                        continue
                    if n_strx >= len(strtab):
                        continue
                    end = strtab.find(b"\x00", n_strx)
                    raw_sym = strtab[n_strx : (end if end >= 0 else min(len(strtab), n_strx + 256))]
                    sym_s = raw_sym.decode("utf-8", errors="replace").strip()
                    if not sym_s or sym_s == "<redacted>":
                        continue
                    if sym_s.startswith("_") and not sym_s.startswith("__Z"):
                        sym_s = sym_s[1:]
                    pairs.append((n_value, sym_s))
                pairs.sort(key=lambda x: x[0])
                self._sym_addrs = [p[0] for p in pairs]
                self._sym_names = [p[1] for p in pairs]

    def lookup_symtab(self, target_va: int) -> str | None:
        if not self._sym_addrs:
            return None
        in_code = any(lo <= target_va < max(hi, lo + 0x1000) for lo, hi in self.code_ranges)
        if not in_code:
            return None
        pos = bisect.bisect_right(self._sym_addrs, target_va) - 1
        if pos < 0:
            return None
        sym_va = self._sym_addrs[pos]
        delta = target_va - sym_va
        if delta > 0x200000:
            return None
        name = self._sym_names[pos]
        return f"{name} + 0x{delta:x}" if delta else name


class AdaptiveSymbolizer:
    """Dual/triple address-space symbolizer with graceful no-DSC fallback."""

    def __init__(
        self,
        dsc_dir: Path | None = None,
        dsc_file: Path | None = None,
        app_dirs: Sequence[Path] = (),
        binaries: Sequence[Path] = (),
        kernel_path: Path | None = None,
    ):
        self.dsc_dir = dsc_dir if (dsc_dir and dsc_dir.is_dir()) else None
        self.dsc_file = dsc_file if (dsc_file and dsc_file.is_file()) else None
        self.dsc_rows: list[list[Any]] = []
        self._macho_cache: dict[Path, MachOImageInfo] = {}
        self.app_by_uuid: dict[str, MachOImageInfo] = {}
        self.app_by_name: dict[str, MachOImageInfo] = {}
        self.kernel_info: MachOImageInfo | None = None
        self.warnings: list[str] = []
        self.tiers_used: set[str] = set()
        self._ipsw_cache: dict[int, tuple[str, str] | None] = {}

        self._llvm_sym = shutil.which("llvm-symbolizer")
        self._atos = shutil.which("atos") if sys.platform == "darwin" else None
        self._ipsw = shutil.which("ipsw")

        if self.dsc_dir is not None:
            self.dsc_rows = self._load_or_build_dsc_index(self.dsc_dir)

        for b in binaries:
            self._register_app_binary(b)
        for d in app_dirs:
            if d.is_file():
                self._register_app_binary(d)
            elif d.is_dir():
                for root, dirs, files in os.walk(d):
                    dirs.sort()
                    for fn in sorted(files):
                        if fn.endswith((".plist", ".png", ".car", ".nib", ".strings", ".json")):
                            continue
                        self._register_app_binary(Path(root) / fn)

        if kernel_path and kernel_path.is_file():
            ki = self._get_macho(kernel_path)
            if ki.valid:
                self.kernel_info = ki

    def _get_macho(self, path: Path) -> MachOImageInfo:
        resolved = path.resolve()
        info = self._macho_cache.get(resolved)
        if info is None:
            info = MachOImageInfo(resolved)
            self._macho_cache[resolved] = info
        return info

    def _register_app_binary(self, path: Path) -> None:
        info = self._get_macho(path)
        if not info.valid:
            return
        if info.uuid:
            self.app_by_uuid[info.uuid] = info
        self.app_by_name[info.name] = info

    def _load_or_build_dsc_index(self, dsc_dir: Path) -> list[list[Any]]:
        idx_path = dsc_dir / ".dscsym-index.json"
        if idx_path.is_file():
            try:
                loaded = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    valid_rows: list[list[Any]] = []
                    ok_all = True
                    for row in loaded:
                        if (
                            isinstance(row, list)
                            and len(row) == 3
                            and isinstance(row[0], int)
                            and not isinstance(row[0], bool)
                            and isinstance(row[1], int)
                            and not isinstance(row[1], bool)
                            and isinstance(row[2], str)
                            and row[2]
                            and row[0] < row[1]
                        ):
                            valid_rows.append(row)
                        else:
                            ok_all = False
                            break
                    if ok_all:
                        valid_rows.sort(key=lambda r: r[0])
                        return valid_rows
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass
        rows: list[list[Any]] = []
        for root, dirs, files in os.walk(dsc_dir):
            dirs.sort()
            for fn in sorted(files):
                if fn.startswith("."):
                    continue
                p = Path(root) / fn
                info = self._get_macho(p)
                if info.valid and info.text_vmaddr >= DSC_BASE_VA:
                    rel = os.path.relpath(p, dsc_dir)
                    rows.append([info.text_vmaddr, info.text_vmaddr + info.text_vmsize, rel])
        rows.sort(key=lambda r: r[0])
        try:
            _write_text_atomic(idx_path, json.dumps(rows))
        except OSError:
            pass
        return rows

    def _find_dsc_row(self, unslid_va: int) -> list[Any] | None:
        lo, hi = 0, len(self.dsc_rows)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.dsc_rows[mid][0] <= unslid_va:
                lo = mid + 1
            else:
                hi = mid
        if lo > 0 and self.dsc_rows[lo - 1][0] <= unslid_va < self.dsc_rows[lo - 1][1]:
            return self.dsc_rows[lo - 1]
        return None

    def _external_or_symtab(self, info: MachOImageInfo, target_va: int) -> tuple[str | None, str | None]:
        # 1. Try pure-Python LC_SYMTAB first if available? Wait: llvm-symbolizer gives file:line when DWARF is embedded;
        #    let's try llvm-symbolizer -> pure-Python LC_SYMTAB -> atos so fast deterministic local symbols always resolve!
        if self._llvm_sym:
            try:
                res = subprocess.run(
                    [self._llvm_sym, "--demangle", "--functions=linkage", f"--obj={info.path}", hex(target_va)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=4,
                )
                lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()] if res.returncode == 0 else []
                if lines and not lines[0].startswith("??"):
                    fn_name = lines[0]
                    if fn_name.startswith("_") and not fn_name.startswith("__Z"):
                        fn_name = fn_name[1:]
                    loc = lines[1] if len(lines) > 1 and not lines[1].startswith("??:") else ""
                    self.tiers_used.add("llvm_symbolizer")
                    return (f"{fn_name} ({Path(loc).name})" if loc else fn_name), "llvm_symbolizer"
            except (OSError, subprocess.SubprocessError):
                pass

        sym_py = info.lookup_symtab(target_va)
        if sym_py:
            self.tiers_used.add("python_lc_symtab")
            return sym_py, "python_lc_symtab"

        if self._atos:
            try:
                res = subprocess.run(
                    [self._atos, "-o", str(info.path), "-l", hex(info.text_vmaddr), hex(target_va)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                )
                out = res.stdout.strip().splitlines() if res.returncode == 0 else []
                if out:
                    cand = out[0].strip()
                    if cand and not re.fullmatch(r"0x[0-9a-fA-F]+", cand):
                        self.tiers_used.add("atos")
                        return cand, "atos"
            except (OSError, subprocess.SubprocessError):
                pass

        return None, None

    def symbolize_frame(
        self,
        addr: int,
        cache_slide: int = 0,
        kernel_slide: int = 0,
        app_slide: int | None = None,
        proc_name: str = "",
        proc_image_path: str = "",
        used_images: Sequence[dict[str, Any]] = (),
    ) -> dict[str, Any]:
        """Symbolize one virtual address across kernel, DSC (`22H374`), or App/dylib space."""
        # 1. Kernel address space
        if addr >= KERNEL_MIN_VA:
            unslid = addr - kernel_slide if kernel_slide else addr
            if self.kernel_info is not None:
                sym, tier = self._external_or_symtab(self.kernel_info, unslid)
                if sym:
                    return {
                        "addr": f"0x{addr:x}",
                        "unslid": f"0x{unslid:x}",
                        "space": "kernel",
                        "image": self.kernel_info.name,
                        "symbol": f"{self.kernel_info.name}: {sym}",
                        "tier": tier,
                    }
            self.tiers_used.add("unsymbolicated_offset")
            return {
                "addr": f"0x{addr:x}",
                "unslid": f"0x{unslid:x}",
                "space": "kernel",
                "image": "kernel",
                "symbol": f"kernel + 0x{unslid:x}",
                "tier": "unsymbolicated_offset",
            }

        # Check `.ips` usedImages table if available
        matched_img: dict[str, Any] | None = None
        for im in used_images:
            base = _parse_int(im.get("base"), 0)
            size = _parse_int(im.get("size"), 0)
            if base > 0 and size > 0 and base <= addr < base + size:
                matched_img = im
                break
        if matched_img is None and used_images:
            # Find closest preceding base within 64 MiB when size == 0
            preceding = [
                im
                for im in used_images
                if isinstance(im, dict)
                and _parse_int(im.get("size"), 0) == 0
                and 0 < _parse_int(im.get("base"), 0) <= addr
            ]
            if preceding:
                best = max(preceding, key=lambda x: _parse_int(x.get("base"), 0))
                if addr - _parse_int(best.get("base"), 0) < 0x4000000:
                    matched_img = best

        img_source = str((matched_img or {}).get("source") or "")
        img_uuid = _norm_uuid((matched_img or {}).get("uuid"))
        raw_img_name = (matched_img or {}).get("name")
        raw_img_path = (matched_img or {}).get("path")
        img_name = (
            raw_img_name
            if isinstance(raw_img_name, str) and raw_img_name
            else (Path(raw_img_path).name if isinstance(raw_img_path, str) and raw_img_path else "")
        )
        img_base = _parse_int((matched_img or {}).get("base"), 0)

        eff_cache_slide = cache_slide if cache_slide > 0 else 0
        unslid_dsc = addr - eff_cache_slide if addr >= DSC_BASE_VA + eff_cache_slide else addr
        is_dsc = (img_source == "P") or (
            matched_img is None and addr >= DSC_BASE_VA + eff_cache_slide and unslid_dsc >= DSC_BASE_VA
        )

        # 2. App / nested dylib / libpong-ui18 space
        if not is_dsc:
            cand_info: MachOImageInfo | None = None
            if img_uuid and img_uuid in self.app_by_uuid:
                cand_info = self.app_by_uuid[img_uuid]
            else:
                lookup_names = [n for n in (img_name, Path(proc_image_path).name if proc_image_path else "", proc_name) if n]
                for nm in lookup_names:
                    if nm in self.app_by_name:
                        cand_info = self.app_by_name[nm]
                        break
                if cand_info is not None and img_uuid and cand_info.uuid and img_uuid != cand_info.uuid:
                    warn = (
                        f"UUID_MISMATCH_WARNING: {cand_info.name} crash uuid={img_uuid[:12]}… "
                        f"!= local uuid={cand_info.uuid[:12]}…"
                    )
                    if warn not in self.warnings:
                        self.warnings.append(warn)

            if img_base > 0:
                load_base = img_base
            elif app_slide is not None:
                base_va = cand_info.text_vmaddr if cand_info else APP_DEFAULT_BASE_VA
                load_base = base_va + app_slide
            else:
                load_base = cand_info.text_vmaddr if cand_info else APP_DEFAULT_BASE_VA

            if matched_img is None and addr < load_base:
                self.tiers_used.add("unsymbolicated_offset")
                return {
                    "addr": f"0x{addr:x}",
                    "unslid": f"0x{addr:x}",
                    "space": "invalid",
                    "image": "unmapped",
                    "symbol": f"unmapped (0x{addr:x})",
                    "tier": "unsymbolicated_offset",
                }

            offset = addr - load_base if addr >= load_base else addr
            if cand_info is not None and addr >= load_base:
                target_va = cand_info.text_vmaddr + offset
                sym, tier = self._external_or_symtab(cand_info, target_va)
                if sym:
                    return {
                        "addr": f"0x{addr:x}",
                        "unslid": f"0x{target_va:x}",
                        "space": "app",
                        "image": cand_info.name,
                        "symbol": f"{cand_info.name}: {sym}",
                        "tier": tier,
                    }

            pre_sym = (matched_img or {}).get("_frame_pre_symbol")
            disp_img = img_name or (cand_info.name if cand_info else None) or (Path(proc_image_path).name if proc_image_path else "") or proc_name or "app_image"
            self.tiers_used.add("ips_embedded" if pre_sym else "unsymbolicated_offset")
            return {
                "addr": f"0x{addr:x}",
                "unslid": f"0x{APP_DEFAULT_BASE_VA + offset:x}" if offset >= 0 else f"0x{addr:x}",
                "space": "app",
                "image": disp_img,
                "symbol": f"{disp_img}: {pre_sym}" if pre_sym else f"{disp_img} + 0x{max(0, offset):x}",
                "tier": "ips_embedded" if pre_sym else "unsymbolicated_offset",
            }

        # 3. 22H374 dyld_shared_cache space
        if self.dsc_dir is not None and self.dsc_rows:
            row = self._find_dsc_row(unslid_dsc)
            if row is not None:
                lib_rel = str(row[2])
                lib_path = (self.dsc_dir / lib_rel).resolve()
                dsc_root_resolved = self.dsc_dir.resolve()
                if lib_path.is_relative_to(dsc_root_resolved):
                    info = self._get_macho(lib_path)
                    if info.valid:
                        if img_uuid and info.uuid and img_uuid != info.uuid:
                            warn = (
                                f"UUID_MISMATCH_WARNING: DSC {info.name} crash uuid={img_uuid[:12]}… "
                                f"!= local DSC_DIR uuid={info.uuid[:12]}…"
                            )
                            if warn not in self.warnings:
                                self.warnings.append(warn)
                        sym, tier = self._external_or_symtab(info, unslid_dsc)
                        if sym:
                            return {
                                "addr": f"0x{addr:x}",
                                "unslid": f"0x{unslid_dsc:x}",
                                "space": "dsc",
                                "image": info.name,
                                "symbol": f"{info.name}: {sym}",
                                "tier": f"dsc_dir_{tier}",
                            }
                lib_base_name = Path(lib_rel).name
                off_in_lib = unslid_dsc - int(row[0])
                self.tiers_used.add("unsymbolicated_offset")
                return {
                    "addr": f"0x{addr:x}",
                    "unslid": f"0x{unslid_dsc:x}",
                    "space": "dsc",
                    "image": lib_base_name,
                    "symbol": f"{lib_base_name} + 0x{off_in_lib:x}",
                    "tier": "unsymbolicated_offset",
                }

        if self.dsc_file is not None and self._ipsw:
            cached = self._ipsw_cache.get(unslid_dsc, False)
            if cached is False:
                cached = None
                try:
                    res = subprocess.run(
                        [self._ipsw, "dyld", "a2s", "--image", str(self.dsc_file), hex(unslid_dsc)],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=8,
                    )
                    out_s = res.stdout.strip()
                    if res.returncode == 0 and out_s:
                        img_m = re.search(r"^\s*>\s*(\S+)", out_s, re.M)
                        resolved_img = Path(img_m.group(1)).name if img_m else (img_name or "dyld_shared_cache")
                        last_line = [ln.strip() for ln in out_s.splitlines() if ln.strip()][-1]
                        sym_m = re.match(r"^0x[0-9a-fA-F]+:\s*(.+)$", last_line)
                        sym_body = sym_m.group(1).strip() if sym_m else last_line
                        cached = (resolved_img, f"{resolved_img}: {sym_body}")
                except (OSError, subprocess.SubprocessError):
                    cached = None
                self._ipsw_cache[unslid_dsc] = cached
            if cached is not None:
                self.tiers_used.add("ipsw_dsc")
                return {
                    "addr": f"0x{addr:x}",
                    "unslid": f"0x{unslid_dsc:x}",
                    "space": "dsc",
                    "image": cached[0],
                    "symbol": cached[1],
                    "tier": "ipsw_dsc",
                }

        disp_dsc_img = img_name or "dyld_shared_cache"
        pre_sym = (matched_img or {}).get("_frame_pre_symbol")
        if pre_sym:
            self.tiers_used.add("ips_embedded")
            return {
                "addr": f"0x{addr:x}",
                "unslid": f"0x{unslid_dsc:x}",
                "space": "dsc",
                "image": disp_dsc_img,
                "symbol": f"{disp_dsc_img}: {pre_sym}",
                "tier": "ips_embedded",
            }
        off_dsc = (addr - img_base) if img_base > 0 and addr >= img_base else (unslid_dsc - DSC_BASE_VA)
        self.tiers_used.add("unsymbolicated_offset")
        return {
            "addr": f"0x{addr:x}",
            "unslid": f"0x{unslid_dsc:x}",
            "space": "dsc",
            "image": disp_dsc_img,
            "symbol": f"{disp_dsc_img} + 0x{max(0, off_dsc):x}",
            "tier": "unsymbolicated_offset",
        }


def _salvage_truncated_ips(
    hdr: dict[str, Any],
    raw_tail: str,
    source_name: str,
    err_detail: str,
) -> list[dict[str, Any]]:
    """Recover a deterministic CrashRecord when an `.ips` file has a valid header but a truncated/corrupt body."""
    snippet = raw_tail[:65536]
    bug_type = _as_str(hdr.get("bug_type"), "") or "309"
    ts = _as_str(hdr.get("timestamp"), "")
    os_ver = _as_str(hdr.get("os_version"), "")

    def _salvage_str(key: str) -> str:
        m = re.search(rf'"{re.escape(key)}"\s*:\s*"([^"\r\n]{{1,240}})"', snippet)
        return m.group(1).strip() if m else ""

    proc_name = (
        _salvage_str("procName")
        or _as_str(hdr.get("app_name"), "")
        or _as_str(hdr.get("name"), "")
        or ("kernel_task" if bug_type == "210" else "unknown")
    )
    pid_m = re.search(r'"pid"\s*:\s*(\d+)', snippet)
    pid = int(pid_m.group(1)) if pid_m else 0
    bundle_id = _salvage_str("CFBundleIdentifier") or _salvage_str("coalitionName") or _as_str(hdr.get("bundleID"), "")
    exc_type = _salvage_str("type") or ("KERNEL_PANIC" if bug_type == "210" else ("EXC_RESOURCE" if bug_type == "298" else "EXC_CRASH"))
    sig = _salvage_str("signal") or ("PANIC" if bug_type == "210" else ("SIGKILL" if bug_type == "298" else ""))
    panic_s = _salvage_str("panicString")
    reason_extra = panic_s or _salvage_str("subtype") or _salvage_str("indicator")
    abort_reason = f"truncated .ips payload ({err_detail})"
    if reason_extra:
        abort_reason += f" | {reason_extra[:180]}"

    return [
        {
            "source_kind": "ips_truncated",
            "source_file": source_name,
            "bug_type": bug_type,
            "os_version": os_ver,
            "timestamp": ts,
            "process": proc_name,
            "bundle_id": bundle_id,
            "pid": pid,
            "exception_type": exc_type,
            "signal": sig,
            "mach_codes": [],
            "fault_addr": None,
            "abort_ns": 1 if bug_type == "298" else 0,
            "abort_ns_name": "JETSAM" if bug_type == "298" else ("KERNEL" if bug_type == "210" else "IPS_TRUNCATED"),
            "abort_code": 0,
            "abort_reason": abort_reason,
            "footprint_mib": None,
            "jetsam_reason": "truncated_jetsam_ips" if bug_type == "298" else None,
            "cache_slide": 0,
            "kernel_slide": 0,
            "app_slide": None,
            "proc_image_path": "",
            "used_images": [],
            "raw_frames": [],
            "register_texts": [],
            "asi": [abort_reason],
        }
    ]


def parse_ips_file(text: str, source_name: str = "crash.ips") -> list[dict[str, Any]]:
    """Parse iOS 18 `.ips` JSON v2 (header line + payload JSON) into raw CrashRecord dicts."""
    stripped = text.replace("\x00", "").lstrip("\ufeff").lstrip()
    if not stripped.startswith("{"):
        return []

    decoder = json.JSONDecoder()
    try:
        hdr, end_idx = decoder.raw_decode(stripped)
    except json.JSONDecodeError:
        return []
    if not isinstance(hdr, dict):
        return []

    rest = stripped[end_idx:].lstrip()
    has_ips_header_keys = any(k in hdr for k in ("bug_type", "app_name"))
    has_ips_body_keys = any(k in hdr for k in ("procName", "threads", "panicString", "memoryStatus"))

    if rest.startswith("{"):
        try:
            body, _ = decoder.raw_decode(rest)
        except json.JSONDecodeError as exc:
            if has_ips_header_keys:
                return _salvage_truncated_ips(hdr, rest, source_name, exc.msg)
            return []
        if not isinstance(body, dict):
            if has_ips_header_keys:
                return _salvage_truncated_ips(hdr, rest, source_name, "non-object payload")
            return []
    elif not rest:
        if has_ips_body_keys:
            body = hdr
        elif has_ips_header_keys and _as_str(hdr.get("bug_type"), "") in ("210", "298", "309"):
            return _salvage_truncated_ips(hdr, "", source_name, "missing payload body")
        else:
            return []
    else:
        if has_ips_header_keys:
            return _salvage_truncated_ips(hdr, rest, source_name, "corrupt payload prefix")
        return []

    bug_type = _as_str(hdr.get("bug_type"), "") or _as_str(body.get("bug_type"), "")
    ts = _as_str(hdr.get("timestamp"), "") or _as_str(body.get("captureTime"), "")
    os_ver = _as_str(hdr.get("os_version"), "")

    # 1. JetsamEvent (`bug_type == "298"`)
    if bug_type == "298" or ("memoryStatus" in body and "processes" in body and "threads" not in body):
        mem_status = _as_dict(body.get("memoryStatus"))
        page_size = _parse_int(mem_status.get("pageSize"), 16384) or 16384
        if page_size <= 0 or page_size > 1048576:
            page_size = 16384
        killed = [p for p in _as_list(body.get("processes")) if isinstance(p, dict) and p.get("reason")]
        target = killed[0] if killed else {}
        proc_name = (
            _as_str(target.get("name"), "")
            or _as_str(body.get("largestProcess"), "")
            or _as_str(hdr.get("app_name"), "")
            or "unknown"
        )
        rpages = _parse_int(target.get("rpages"), 0)
        footprint_mib = round((rpages * page_size) / (1024.0 * 1024.0), 2) if 0 < rpages < 10**12 else None
        reason = _as_str(target.get("reason"), "jetsam") or "jetsam"
        return [
            {
                "source_kind": "ips_jetsam_298",
                "source_file": source_name,
                "bug_type": "298",
                "os_version": os_ver,
                "timestamp": ts,
                "process": proc_name,
                "bundle_id": _as_str(target.get("coalitionName"), ""),
                "pid": _parse_int(target.get("pid"), 0),
                "exception_type": "EXC_RESOURCE",
                "signal": "SIGKILL",
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": 1,
                "abort_ns_name": "JETSAM",
                "abort_code": 0,
                "abort_reason": f"Jetsam kill reason={reason} footprint={footprint_mib} MiB",
                "footprint_mib": footprint_mib,
                "jetsam_reason": reason,
                "cache_slide": 0,
                "kernel_slide": 0,
                "app_slide": None,
                "proc_image_path": "",
                "used_images": [],
                "raw_frames": [],
                "register_texts": [],
                "asi": [],
            }
        ]

    # 2. Kernel Panic `.ips` (`bug_type == "210"`)
    if bug_type == "210" or "panicString" in body:
        pstr = str(body.get("panicString", "") or "")
        recs = parse_log_crashes(pstr, source_name=source_name)
        if recs:
            for r in recs:
                r["source_kind"] = "ips_panic_210"
                r["timestamp"] = ts
            return recs
        first_line_p = next((ln.strip() for ln in pstr.splitlines() if ln.strip()), "")
        return [
            {
                "source_kind": "ips_panic_210",
                "source_file": source_name,
                "bug_type": "210",
                "os_version": os_ver,
                "timestamp": ts,
                "process": "kernel_task",
                "bundle_id": "com.apple.kernel",
                "pid": 0,
                "exception_type": "KERNEL_PANIC",
                "signal": "PANIC",
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": 0,
                "abort_ns_name": "KERNEL",
                "abort_code": 0,
                "abort_reason": first_line_p[:240] or "kernel panic",
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": 0,
                "kernel_slide": 0,
                "app_slide": None,
                "proc_image_path": "",
                "used_images": [],
                "raw_frames": [],
                "register_texts": [],
                "asi": [first_line_p[:240]] if first_line_p else [],
            }
        ]

    # 3. Process Crash `.ips` (`bug_type == "309"` or standard JSON crash)
    proc_name = _as_str(body.get("procName"), "") or _as_str(hdr.get("app_name"), "") or "unknown"
    bundle_info = _as_dict(body.get("bundleInfo"))
    bundle_id = _as_str(bundle_info.get("CFBundleIdentifier"), "") or _as_str(body.get("coalitionName"), "")
    pid = _parse_int(body.get("pid"), 0)
    exc = _as_dict(body.get("exception"))
    term = _as_dict(body.get("termination"))
    sc = _as_dict(body.get("sharedCache"))
    sc_base = _parse_int(sc.get("base"), 0)
    sc_slide = _parse_int(sc.get("slide"), -1)
    if sc_slide < 0:
        sc_slide = (sc_base - DSC_BASE_VA) if sc_base >= DSC_BASE_VA else 0

    raw_used_images = _as_list(body.get("usedImages"))
    used_images_indexed: list[dict[str, Any] | None] = [
        im if isinstance(im, dict) else None for im in raw_used_images
    ]
    used_images = [im for im in used_images_indexed if im is not None]
    fault_idx = _parse_int(body.get("faultingThread"), 0)
    threads = _as_list(body.get("threads"))
    raw_t_obj = threads[fault_idx] if 0 <= fault_idx < len(threads) else (threads[0] if threads else {})
    t_obj = _as_dict(raw_t_obj)

    raw_frames: list[dict[str, Any]] = []
    for idx, fr in enumerate(_as_list(t_obj.get("frames"))[:24]):
        if not isinstance(fr, dict):
            continue
        im_idx = fr.get("imageIndex")
        im_off = max(0, _parse_int(fr.get("imageOffset"), 0))
        addr = im_off
        im_dict = (
            used_images_indexed[im_idx]
            if isinstance(im_idx, int) and not isinstance(im_idx, bool) and 0 <= im_idx < len(used_images_indexed)
            else None
        )
        if im_dict is not None:
            addr = max(0, _parse_int(im_dict.get("base"), 0) + im_off)
        pre_sym = None
        sym_raw = _as_str(fr.get("symbol"), "")
        if sym_raw:
            sym_loc_s = _as_str(fr.get("symbolLocation"), "")
            pre_sym = f"{sym_raw} + {sym_loc_s}" if sym_loc_s else sym_raw
        raw_frames.append({"label": f"#{idx}", "addr": addr, "pre_symbol": pre_sym, "image": im_dict})

    codes_str = _as_str(exc.get("codes"), "")
    hex_codes = [_parse_int(x, 0) for x in re.findall(r"0x[0-9a-fA-F]+", codes_str)]
    exc_type_s = _as_str(exc.get("type"), "")
    sig_s = _as_str(exc.get("signal"), "")
    fault_addr = (
        hex_codes[1]
        if len(hex_codes) >= 2 and ("EXC_BAD_ACCESS" in exc_type_s or sig_s in ("SIGSEGV", "SIGBUS"))
        else None
    )

    asi_list: list[str] = []
    asi_raw = body.get("asi")
    if isinstance(asi_raw, dict):
        for k, vals in asi_raw.items():
            if isinstance(vals, list):
                asi_list.extend(f"{k}: {v}" for v in vals)
            else:
                asi_list.append(f"{k}: {vals}")
    elif isinstance(asi_raw, list):
        asi_list.extend(str(x) for x in asi_raw)

    term_ns_raw = term.get("namespace")
    ns_num = (
        _parse_int(term_ns_raw, 0)
        if (isinstance(term_ns_raw, int) and not isinstance(term_ns_raw, bool))
        or (isinstance(term_ns_raw, str) and term_ns_raw.isdigit())
        else 0
    )
    ns_name = ABORT_NS_NAMES.get(ns_num, _as_str(term_ns_raw, ""))
    raw_reasons = term.get("reasons")
    if isinstance(raw_reasons, list):
        reasons_s = "; ".join(str(x) for x in raw_reasons if x is not None)
    elif isinstance(raw_reasons, str):
        reasons_s = raw_reasons
    else:
        reasons_s = ""
    abort_reason = " — ".join(
        x for x in (_as_str(term.get("indicator"), ""), reasons_s, _as_str(exc.get("subtype"), "")) if x
    )

    return [
        {
            "source_kind": "ips_v2",
            "source_file": source_name,
            "bug_type": bug_type or "309",
            "os_version": os_ver,
            "timestamp": ts,
            "process": proc_name,
            "bundle_id": bundle_id,
            "pid": pid,
            "exception_type": exc_type_s,
            "signal": sig_s,
            "mach_codes": hex_codes,
            "fault_addr": fault_addr,
            "abort_ns": ns_num,
            "abort_ns_name": ns_name,
            "abort_code": _parse_int(term.get("code"), 0),
            "abort_reason": abort_reason,
            "footprint_mib": None,
            "jetsam_reason": None,
            "cache_slide": sc_slide,
            "kernel_slide": 0,
            "app_slide": None,
            "proc_image_path": _as_str(body.get("procPath"), ""),
            "used_images": used_images,
            "raw_frames": raw_frames,
            "register_texts": [],
            "asi": asi_list,
        }
    ]


def parse_log_crashes(text: str, source_name: str = "klog") -> list[dict[str, Any]]:
    """Extract crashes across Pong UI exception/abort, Zizhan App18 fatal, dyld/Jetsam, and kernel panic."""
    records: list[dict[str, Any]] = []
    seen_sigs: set[tuple[Any, ...]] = set()

    # Pre-index `Zizhan App18 <proc> image=<path> slide=<hex> cache=<ptr> bytes=<hex>` metadata
    app18_meta: list[tuple[int, str, str, int, int]] = []
    for m in re.finditer(
        r"Zizhan App18\s+(\S+)\s+image=(\S+)\s+slide=(?:0x)?([0-9a-fA-F]+)\s+cache=(\S+)",
        text,
    ):
        proc = m.group(1)
        img_path = m.group(2)
        slide = int(m.group(3), 16)
        cache_raw = _parse_int(m.group(4), 0)
        c_slide = (cache_raw - DSC_BASE_VA) if cache_raw >= DSC_BASE_VA else cache_raw
        app18_meta.append((m.start(), proc, img_path, slide, c_slide))

    # 1. XNU `Pong UI crash: <proc>[<pid>] exception=...`
    exc_re = re.compile(
        r"Pong UI crash:\s+(\S+)\[(\d+)\]\s+exception=(\d+)\s+code=(\S+)\s+"
        r"pc=0x([0-9a-fA-F]+)\s+lr=0x([0-9a-fA-F]+)\s+sp=0x([0-9a-fA-F]+)\s+cache_slide=0x([0-9a-fA-F]+)"
    )
    for m in exc_re.finditer(text):
        proc, pid_s, exc_s, code_s, pc_s, lr_s, _, slide_s = m.groups()
        pid = int(pid_s)
        exc_num = int(exc_s)
        pc, lr, c_slide = int(pc_s, 16), int(lr_s, 16), int(slide_s, 16)
        sig_key = ("pong_exc", proc, exc_num, pc, lr)
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)

        code_parts = [_parse_int(x, 0) for x in code_s.split("/")]
        fault_addr = code_parts[1] if len(code_parts) >= 2 and exc_num == 1 else None

        # Slice window up to next `Pong UI crash: <proc>[<pid>] (?:exception=|abort ns=)` header
        tail = text[m.end() : m.end() + 4096]
        nxt = re.search(r"Pong UI crash:\s+\S+\[\d+\]\s+(?:exception=|abort\s+ns=)", tail)
        win = tail[: nxt.start()] if nxt else tail

        reg_texts = [
            f"x{rm.group(1)}: {rm.group(2).strip()}"
            for rm in re.finditer(r"Pong UI crash:\s+x(\d+)\s+text=([^\r\n]+)", win)
        ]
        raw_frames = [{"label": "pc", "addr": pc}, {"label": "lr", "addr": lr}]
        for fm in re.finditer(r"Pong UI crash:\s+frame(\d+)\s+lr=0x([0-9a-fA-F]+)", win):
            raw_frames.append({"label": f"#{fm.group(1)}", "addr": int(fm.group(2), 16)})

        app_sl, img_p = _match_app18_meta(app18_meta, m.start(), proc, pc)
        exc_sig_map = {
            1: "SIGSEGV",
            2: "SIGILL",
            3: "SIGFPE",
            5: "SIGABRT",
            6: "SIGTRAP",
            10: "SIGABRT",
            11: "SIGKILL",
            12: "SIGKILL",
        }
        records.append(
            {
                "source_kind": "pong_ui_exception",
                "source_file": source_name,
                "bug_type": "309",
                "os_version": "22H374",
                "timestamp": "",
                "process": proc,
                "bundle_id": "",
                "pid": pid,
                "exception_type": MACH_EXC_NAMES.get(exc_num, f"EXC_{exc_num}"),
                "signal": exc_sig_map.get(exc_num, "SIGABRT"),
                "mach_codes": code_parts,
                "fault_addr": fault_addr,
                "abort_ns": 0,
                "abort_ns_name": "",
                "abort_code": 0,
                "abort_reason": reg_texts[0] if reg_texts else "",
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": c_slide,
                "kernel_slide": 0,
                "app_slide": app_sl,
                "proc_image_path": img_p,
                "used_images": [],
                "raw_frames": raw_frames,
                "register_texts": reg_texts,
                "asi": [],
            }
        )

    # 2. XNU `Pong UI crash: <proc>[<pid>] abort ns=...` (`0033`)
    abt_re = re.compile(
        r"Pong UI crash:\s+(\S+)\[(\d+)\]\s+abort\s+ns=(\d+)\s+code=0x([0-9a-fA-F]+)\s+"
        r"pc=0x([0-9a-fA-F]+)\s+lr=0x([0-9a-fA-F]+)\s+sp=0x([0-9a-fA-F]+)\s+cache_slide=0x([0-9a-fA-F]+)"
        r"(?:\s+why=([^\r\n]*))?"
    )
    aborted_pids: set[int] = set()
    for m in abt_re.finditer(text):
        proc, pid_s, ns_s, code_s, pc_s, lr_s, _, slide_s, why_s = m.groups()
        pid, ns_num, abt_code = int(pid_s), int(ns_s), int(code_s, 16)
        pc, lr, c_slide = int(pc_s, 16), int(lr_s, 16), int(slide_s, 16)
        aborted_pids.add(pid)
        sig_key = ("pong_abort", proc, ns_num, abt_code, pc)
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)

        tail = text[m.end() : m.end() + 4096]
        nxt = re.search(r"Pong UI crash:\s+\S+\[\d+\]\s+(?:exception|abort)", tail)
        win = tail[: nxt.start()] if nxt else tail
        raw_frames = [{"label": "pc", "addr": pc}, {"label": "lr", "addr": lr}]
        for fm in re.finditer(r"Pong UI crash:\s+frame(\d+)\s+lr=0x([0-9a-fA-F]+)", win):
            raw_frames.append({"label": f"#{fm.group(1)}", "addr": int(fm.group(2), 16)})

        app_sl, img_p = _match_app18_meta(app18_meta, m.start(), proc, pc)
        records.append(
            {
                "source_kind": "pong_ui_abort",
                "source_file": source_name,
                "bug_type": "309",
                "os_version": "22H374",
                "timestamp": "",
                "process": proc,
                "bundle_id": "",
                "pid": pid,
                "exception_type": "EXC_CRASH",
                "signal": "SIGABRT",
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": ns_num,
                "abort_ns_name": ABORT_NS_NAMES.get(ns_num, f"NS_{ns_num}"),
                "abort_code": abt_code,
                "abort_reason": (why_s or "").strip(),
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": c_slide,
                "kernel_slide": 0,
                "app_slide": app_sl,
                "proc_image_path": img_p,
                "used_images": [],
                "raw_frames": raw_frames,
                "register_texts": [],
                "asi": [why_s.strip()] if why_s and why_s.strip() else [],
            }
        )

    # 3. Userland `Zizhan App18 fatal signal=<sig> pc=<hex> lr=<hex> sp=<hex> ...`
    fat_re = re.compile(
        r"Zizhan App18 fatal signal=(\d+)\s+pc=(?:0x)?([0-9a-fA-F]+)\s+"
        r"lr=(?:0x)?([0-9a-fA-F]+)\s+sp=(?:0x)?([0-9a-fA-F]+)"
        r"(?:\s+x0=(?:0x)?([0-9a-fA-F]+))?"
    )
    for m in fat_re.finditer(text):
        sig_num = int(m.group(1))
        pc = int(m.group(2), 16)
        lr = int(m.group(3), 16)
        x0 = int(m.group(5), 16) if m.group(5) else None

        # Match preceding `Zizhan App18 <proc> image=...`
        proc = "App18"
        img_p = ""
        app_sl: int | None = None
        c_slide = 0
        preceding = [row for row in app18_meta if row[0] <= m.start()]
        if preceding:
            # Prefer a record whose [0x100000000 + slide, +256MiB) covers pc
            addr_hit = [
                row for row in reversed(preceding)
                if APP_DEFAULT_BASE_VA + row[3] <= pc < APP_DEFAULT_BASE_VA + row[3] + 0x10000000
            ]
            chosen = addr_hit[0] if addr_hit else preceding[-1]
            _, proc, img_p, app_sl, c_slide = chosen

        sig_key = ("app18_fatal", proc, sig_num, pc, lr)
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)

        sig_name = SIGNAL_NAMES.get(sig_num, f"SIG{sig_num}")
        exc_name = "EXC_BAD_ACCESS" if sig_num in (10, 11) else ("EXC_BREAKPOINT" if sig_num == 5 else "EXC_CRASH")
        records.append(
            {
                "source_kind": "zizhan_app18_fatal",
                "source_file": source_name,
                "bug_type": "309",
                "os_version": "22H374",
                "timestamp": "",
                "process": proc,
                "bundle_id": "",
                "pid": 0,
                "exception_type": exc_name,
                "signal": sig_name,
                "mach_codes": [],
                "fault_addr": x0 if sig_num in (10, 11) and x0 is not None and x0 < 0x10000 else None,
                "abort_ns": 0,
                "abort_ns_name": "",
                "abort_code": 0,
                "abort_reason": "",
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": c_slide,
                "kernel_slide": 0,
                "app_slide": app_sl,
                "proc_image_path": img_p,
                "used_images": [],
                "raw_frames": [{"label": "pc", "addr": pc}, {"label": "lr", "addr": lr}],
                "register_texts": [],
                "asi": [],
            }
        )

    # 4. Standalone `dyld[<pid>]: Symbol not found: ...` / `Library not loaded: ...`
    dyld_re = re.compile(
        r"(?:(?P<proc>[A-Za-z0-9._-]+)\[(?P<pid1>\d+)\][^\r\n]*?)?"
        r"dyld(?:\[(?P<pid2>\d+)\])?:\s+(?P<kind>Symbol not found|Library not loaded):\s+(?P<target>[^\r\n]+)"
    )
    for m in dyld_re.finditer(text):
        pid = int(m.group("pid2") or m.group("pid1") or 0)
        if pid and pid in aborted_pids:
            continue
        proc = m.group("proc") or "dyld_target"
        kind_s = m.group("kind")
        target_s = m.group("target").strip()
        tail_lines = text[m.end() : m.end() + 512].splitlines()[:3]
        ref_from = ""
        for ln in tail_lines:
            rm = re.search(r"Referenced from:\s*(?:<[0-9A-Fa-f-]+>\s*)?(\S+)", ln)
            if rm:
                ref_from = rm.group(1)
                if proc == "dyld_target":
                    proc = Path(ref_from).name
                break
        sig_key = ("dyld_log", proc, kind_s, target_s)
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)
        records.append(
            {
                "source_kind": "dyld_error_log",
                "source_file": source_name,
                "bug_type": "309",
                "os_version": "22H374",
                "timestamp": "",
                "process": proc,
                "bundle_id": "",
                "pid": pid,
                "exception_type": "EXC_CRASH",
                "signal": "SIGABRT",
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": 6,
                "abort_ns_name": "DYLD",
                "abort_code": 4 if "Symbol" in kind_s else 1,
                "abort_reason": f"{kind_s}: {target_s}" + (f" (from {ref_from})" if ref_from else ""),
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": 0,
                "kernel_slide": 0,
                "app_slide": None,
                "proc_image_path": ref_from,
                "used_images": [],
                "raw_frames": [],
                "register_texts": [],
                "asi": [f"{kind_s}: {target_s}"],
            }
        )

    def _short_launchd_proc(raw_svc: str) -> str:
        s = raw_svc.split("/")[-1]
        if s.startswith("UIKitApplication:"):
            s = s[len("UIKitApplication:") :]
            s = re.sub(r"\[.*$", "", s)
        if s.startswith("com.apple."):
            tail = s[len("com.apple.") :]
            # e.g. pluginkit.pkreporter -> pkreporter, backboardd -> backboardd
            s = tail.split(".")[-1]
        return s or raw_svc

    # 5. Standalone `JETSAM_REASON_*` or `memorystatus` fatal kills in klog
    jet_re = re.compile(
        r"(?:memorystatus:\s+killing_specific_process\s+pid\s+(?P<pid1>\d+)\s+\[(?P<proc1>[^\]]+)\](?P<tail1>[^\r\n]*))|"
        r"(?:killed process (?P<proc2>\S+)\s*\[(?P<pid2>\d+)\][^\r\n]*?(?P<reason2>JETSAM_REASON_\w+|\[jetsam\]))|"
        r"(?:(?P<proc3>[^\s\(\)]+?)\s+\[(?P<pid3>\d+)\][^\r\n]*?(?P<reason3>JETSAM_REASON_\w+))|"
        r"(?:(?P<proc4>[A-Za-z0-9._:-]+)\s*\[(?P<pid4>\d+)\][^\r\n]*?(?P<reason4>JETSAM_REASON_\w+))"
    )
    for m in jet_re.finditer(text):
        proc_raw = m.group("proc1") or m.group("proc2") or m.group("proc3") or m.group("proc4") or "unknown"
        proc = _short_launchd_proc(proc_raw) if ("/" in proc_raw or proc_raw.startswith(("UIKitApplication:", "com.apple."))) else proc_raw
        pid = int(m.group("pid1") or m.group("pid2") or m.group("pid3") or m.group("pid4") or 0)
        if m.group("tail1") is not None:
            jr_m = re.search(r"JETSAM_REASON_\w+", m.group("tail1"))
            if jr_m:
                reason = jr_m.group(0)
            else:
                toks = m.group("tail1").strip().split()
                reason = toks[0] if toks else "JETSAM"
        else:
            reason = m.group("reason2") or m.group("reason3") or m.group("reason4") or "JETSAM"
        sig_key = ("klog_jetsam", proc, pid, reason)
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)
        records.append(
            {
                "source_kind": "klog_jetsam",
                "source_file": source_name,
                "bug_type": "298",
                "os_version": "22H374",
                "timestamp": "",
                "process": proc,
                "bundle_id": proc_raw.split("/")[-1] if ("/" in proc_raw or proc_raw.startswith("UIKitApplication:")) else "",
                "pid": pid,
                "exception_type": "EXC_RESOURCE",
                "signal": "SIGKILL",
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": 1,
                "abort_ns_name": "JETSAM",
                "abort_code": 0,
                "abort_reason": reason,
                "footprint_mib": None,
                "jetsam_reason": reason,
                "cache_slide": 0,
                "kernel_slide": 0,
                "app_slide": None,
                "proc_image_path": "",
                "used_images": [],
                "raw_frames": [],
                "register_texts": [],
                "asi": [],
            }
        )

    # 6. XNU Kernel `panic(cpu <N> caller 0x...): <msg>`
    panic_re = re.compile(r"panic\(cpu (\d+) caller 0x([0-9a-fA-F]+)\):\s*([^\r\n]+)")
    pmrd_forensic_re = re.compile(r"PMRD_HANG_(?:SUSPEND|SVC|RD|BLOCKED(?:\[\d+/\d+\])?):[^\r\n]+")
    for m in panic_re.finditer(text):
        caller = int(m.group(2), 16)
        msg = m.group(3).strip()
        sig_key = ("kernel_panic", caller, msg[:80])
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)

        tail_after = text[m.end() : m.end() + 4096]
        nxt_panic = re.search(r"panic\(cpu \d+ caller 0x[0-9a-fA-F]+\):", tail_after)
        win = text[m.start() : m.end()] + (tail_after[: nxt_panic.start()] if nxt_panic else tail_after)
        pre_win = text[max(0, m.start() - 4096) : m.start()]
        pmrd_lines = pmrd_forensic_re.findall(pre_win) + pmrd_forensic_re.findall(win)
        seen_pmrd: list[str] = []
        for pln in pmrd_lines:
            pln_s = pln.strip()
            if pln_s and pln_s not in seen_pmrd:
                seen_pmrd.append(pln_s)
        ks_m = re.search(r"Kernel slide:\s+0x([0-9a-fA-F]+)", win)
        k_slide = int(ks_m.group(1), 16) if ks_m else 0
        raw_frames = [{"label": "caller", "addr": caller}]
        for idx, fm in enumerate(re.finditer(r"lr:\s+0x([0-9a-fA-F]+)\s+fp:\s+0x([0-9a-fA-F]+)", win)):
            raw_frames.append({"label": f"#{idx}", "addr": int(fm.group(1), 16)})

        records.append(
            {
                "source_kind": "kernel_panic",
                "source_file": source_name,
                "bug_type": "210",
                "os_version": "22H374",
                "timestamp": "",
                "process": "kernel_task",
                "bundle_id": "com.apple.kernel",
                "pid": 0,
                "exception_type": "KERNEL_PANIC",
                "signal": "PANIC",
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": 0,
                "abort_ns_name": "KERNEL",
                "abort_code": 0,
                "abort_reason": msg,
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": 0,
                "kernel_slide": k_slide,
                "app_slide": None,
                "proc_image_path": "",
                "used_images": [],
                "raw_frames": raw_frames,
                "register_texts": [],
                "asi": [msg, *seen_pmrd[:8]],
            }
        )

    # Infer boot-wide shared-cache slide when available (used by ObjC First throw call stacks)
    inferred_cache_slide = 0
    for rec in records:
        if int(rec.get("cache_slide") or 0) > 0:
            inferred_cache_slide = int(rec["cache_slide"])
            break
    if inferred_cache_slide == 0 and app18_meta:
        for row in app18_meta:
            if row[4] > 0:
                inferred_cache_slide = row[4]
                break

    # 7. ObjC/Foundation uncaught exception + First throw call stack
    # 22H374 dyld_shared_cache unslid anchors for automatic 16K-aligned slide inference
    # when no prior Pong UI crash reported cache_slide=0x... in the same boot log:
    #   CoreFoundation:__exceptionPreprocess = 0x1829a1be8 (frame #0)
    #   libobjc.A.dylib:_objc_exception_throw = 0x180129d44 (frame #1)
    _CF_EXC_PREPROCESS_22H374 = 0x1829A1BE8
    _OBJC_EXC_THROW_22H374 = 0x180129D44

    def _infer_objc_exception_slide(frames: list[dict[str, Any]]) -> int:
        if len(frames) < 2:
            return 0
        a0 = int(frames[0].get("addr") or 0)
        a1 = int(frames[1].get("addr") or 0)
        if a0 <= _CF_EXC_PREPROCESS_22H374 or a1 <= _OBJC_EXC_THROW_22H374:
            return 0
        s0 = (a0 - _CF_EXC_PREPROCESS_22H374) & ~0x3FFF
        s1 = (a1 - _OBJC_EXC_THROW_22H374) & ~0x3FFF
        off0 = (a0 - s0) - _CF_EXC_PREPROCESS_22H374
        off1 = (a1 - s1) - _OBJC_EXC_THROW_22H374
        if s0 == s1 and 0 < s0 < 0x100000000 and 0 <= off0 < 0x200 and 0 <= off1 < 0x200:
            return s0
        return 0

    objc_re = re.compile(
        r"\*\*\*\s+Terminating app due to uncaught exception '(?P<exc>[^']+)',\s*reason:\s*'(?P<reason>[^\r\n]+)'"
    )
    launchd_sig_re = re.compile(
        r"com\.apple\.xpc\.launchd\|(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+"
        r"\((?P<svc>[^\s\)]+?)\s+\[(?P<pid>\d+)\]\)\s+<Notice>:\s+"
        r"exited due to (?P<sig>SIG(?:ABRT|SEGV|BUS|ILL|TRAP|SYS|FPE))\b(?:\s*\|\s*(?P<detail>[^\r\n]+))?"
    )
    for m in objc_re.finditer(text):
        exc_name = m.group("exc").strip()
        exc_reason = m.group("reason").strip()
        win_stack = text[m.end() : m.end() + 2048]
        raw_frames: list[dict[str, Any]] = []
        st_m = re.search(r"\*\*\*\s+First throw call stack:\s*\r?\n?\s*\(([^)]+)\)", win_stack)
        if st_m:
            for idx, addr_s in enumerate(re.findall(r"0x[0-9a-fA-F]+", st_m.group(1))[:24]):
                raw_frames.append({"label": f"#{idx}", "addr": int(addr_s, 16)})

        # Associate with the immediately following launchd SIGABRT exit when present
        proc = "unknown"
        pid = 0
        ts = ""
        bundle_id = ""
        raw_exit_win = text[m.end() : m.end() + 8192]
        nxt_objc = objc_re.search(raw_exit_win)
        win_exit = raw_exit_win[: nxt_objc.start()] if nxt_objc else raw_exit_win
        for lm in launchd_sig_re.finditer(win_exit):
            if lm.group("sig") == "SIGABRT":
                svc = lm.group("svc")
                proc = _short_launchd_proc(svc)
                bundle_id = svc.split("/")[-1]
                pid = int(lm.group("pid"))
                ts = lm.group("ts")
                break

        sig_key = ("objc_uncaught", proc, pid, exc_name, exc_reason[:80])
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)
        rec_slide = _infer_objc_exception_slide(raw_frames) or inferred_cache_slide
        records.append(
            {
                "source_kind": "objc_uncaught_exception",
                "source_file": source_name,
                "bug_type": "309",
                "os_version": "22H374",
                "timestamp": ts,
                "process": proc,
                "bundle_id": bundle_id,
                "pid": pid,
                "exception_type": exc_name,
                "signal": "SIGABRT",
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": 0,
                "abort_ns_name": "OBJC_EXCEPTION",
                "abort_code": 0,
                "abort_reason": f"{exc_name}: {exc_reason}",
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": rec_slide,
                "kernel_slide": 0,
                "app_slide": None,
                "proc_image_path": "",
                "used_images": [],
                "raw_frames": raw_frames,
                "register_texts": [],
                "asi": [f"{exc_name}: {exc_reason}"],
            }
        )

    # 8. launchd fatal signal exits for system/core daemons (not already covered by richer records)
    covered_proc_pids = {
        (str(r.get("process") or ""), int(r.get("pid") or 0))
        for r in records
        if int(r.get("pid") or 0) > 0
    }
    noisy_launchd_substrings = (
        "MessagesBlastDoorService",
        "extensionkitservice",
        "SBRendererService",
    )
    throttle_re = re.compile(
        r"com\.apple\.xpc\.launchd\|[^\r\n]*\((?P<svc>[^\s\)]+)\)\s+<Notice>:\s+"
        r"Service only ran for \d+ seconds\.\s+Pushing respawn out by (?P<sec>\d+) seconds"
    )
    for lm in launchd_sig_re.finditer(text):
        svc = lm.group("svc")
        if any(ns in svc for ns in noisy_launchd_substrings):
            continue
        proc = _short_launchd_proc(svc)
        pid = int(lm.group("pid"))
        sig_s = lm.group("sig")
        if (proc, pid) in covered_proc_pids:
            continue
        sig_key = ("launchd_sig", proc, pid, sig_s)
        if sig_key in seen_sigs:
            continue
        seen_sigs.add(sig_key)

        # Check if launchd immediately throttled respawn for this exact service
        throttle_s: int | None = None
        tail_win = text[lm.end() : lm.end() + 4096]
        for tm in throttle_re.finditer(tail_win):
            if tm.group("svc") == svc:
                throttle_s = int(tm.group("sec"))
                break

        exc_type = "EXC_BAD_ACCESS" if sig_s in ("SIGSEGV", "SIGBUS") else (
            "EXC_BREAKPOINT" if sig_s == "SIGTRAP" else "EXC_CRASH"
        )
        detail_raw = (lm.group("detail") or "").strip()
        detail_useful = ""
        if detail_raw and not re.match(r"^(?:sent by |ran for )", detail_raw):
            detail_useful = detail_raw
        reason_s = f"launchd recorded {proc}[{pid}] exited due to {sig_s}"
        if detail_useful:
            reason_s += f" | {detail_useful}"
        if throttle_s is not None:
            reason_s += f" (respawn throttled +{throttle_s}s)"
        records.append(
            {
                "source_kind": "launchd_daemon_crash",
                "source_file": source_name,
                "bug_type": "309",
                "os_version": "22H374",
                "timestamp": lm.group("ts"),
                "process": proc,
                "bundle_id": svc.split("/")[-1],
                "pid": pid,
                "exception_type": exc_type,
                "signal": sig_s,
                "mach_codes": [],
                "fault_addr": None,
                "abort_ns": 0,
                "abort_ns_name": "LAUNCHD",
                "abort_code": 0,
                "abort_reason": reason_s,
                "footprint_mib": None,
                "jetsam_reason": None,
                "cache_slide": inferred_cache_slide,
                "kernel_slide": 0,
                "app_slide": None,
                "proc_image_path": "",
                "used_images": [],
                "raw_frames": [],
                "register_texts": [],
                "asi": [reason_s] + ([detail_useful] if detail_useful else []),
            }
        )

    return records


def _match_app18_meta(
    app18_meta: Sequence[tuple[int, str, str, int, int]],
    pos: int,
    proc: str,
    pc: int,
) -> tuple[int | None, str]:
    cands = [r for r in app18_meta if r[0] <= pos and r[1] == proc]
    if not cands:
        return None, ""
    return cands[-1][3], cands[-1][2]


TELEMETRY_BG_PROCS: frozenset[str] = frozenset(
    {
        "analyticsd",
        "audioanalyticsd",
        "awdd",
        "osanalyticshelper",
        "symptomsd",
        "diagnosticd",
        "reportcrash",
        "powerloghelperd",
    }
)

AUDIO_CORE_PROCS: frozenset[str] = frozenset(
    {
        "audiomxd",
        "mediaplaybackd",
        "mediaserverd",
        "bluetoothd",
    }
)

_GPU_SLOT_EXHAUST_TOKENS: tuple[str, ...] = (
    "kIOReturnNoSpace",
    "0xe00002d5",
    "no free slot",
    "no free gpu slot",
    "GPU connection refused",
    "MTLCreateSystemDefaultDevice",
    "No Metal device",
    "Metal device is nil",
)

_GPU_PEAK_WINDOW_RE = re.compile(r"\bpeak\s+(\d+)\s+of\s+(\d+)\s+MiB\b")


def classify_crash(rec: dict[str, Any], sym_frames: Sequence[dict[str, Any]]) -> tuple[str, str, str]:
    """Return `(category, summary_detail, remediation_hint)` across the 7 canonical categories."""
    ns = int(rec.get("abort_ns") or 0)
    ns_name = str(rec.get("abort_ns_name") or "").upper()
    exc = str(rec.get("exception_type") or "").upper()
    sig = str(rec.get("signal") or "").upper()
    reason = str(rec.get("abort_reason") or "")
    asi_joined = " | ".join(rec.get("asi") or [])
    reg_joined = " | ".join(rec.get("register_texts") or [])
    codes = rec.get("mach_codes") or []
    blob = " ".join([reason, asi_joined, reg_joined])

    # 1. DYLD_MISSING_SYMBOL
    if (
        ns == 6
        or ns_name == "DYLD"
        or "Symbol not found:" in blob
        or "Library not loaded:" in blob
    ):
        sym_m = re.search(r"(?:Symbol not found|Library not loaded):\s*([^\s|;]+)", blob)
        missing = sym_m.group(1) if sym_m else (reason or "dyld link failure")
        return (
            "DYLD_MISSING_SYMBOL",
            f"动态链接缺失符号或框架：`{missing}`",
            "核查 `22H374` iPadOS 共享缓存是否缺少 iOS 专有私有框架/符号，或在 `libpong-ui18.dylib` 按需补齐弱桩。",
        )

    # 2. JETSAM_OOM
    if (
        str(rec.get("bug_type")) == "298"
        or ns == 1
        or ns_name == "JETSAM"
        or rec.get("jetsam_reason")
        or "JETSAM_REASON_" in blob
    ):
        fp = rec.get("footprint_mib")
        fp_s = f"（峰值 `{fp}` MiB）" if fp is not None else ""
        jr = rec.get("jetsam_reason") or reason or "memorystatus kill"
        return (
            "JETSAM_OOM",
            f"Jetsam 内存强杀：`{jr}`{fp_s}",
            "对比 `9728 MiB` / Tier 1 `9984 MiB` 受管物理内存与进程 `MemoryLimit`（守护进程检查 `Version4.Daemon.Override`）。",
        )

    # 3. SANDBOX_OR_CODESIGN
    is_cs_err = (exc == "EXC_BAD_ACCESS" and codes and codes[0] in (0x32, 50))
    if (
        is_cs_err
        or exc == "EXC_GUARD"
        or ns in (9, 18)
        or ns_name in ("SANDBOX", "CODESIGNING")
        or any(k in blob for k in ("KERN_CODESIGN_ERROR", "CS_INVALID", "cryptid", "code signature invalid", "Sandbox:"))
    ):
        return (
            "SANDBOX_OR_CODESIGN",
            f"代码签名/未脱壳页面或沙盒权限拦截（`{exc or ns_name}` `{reason[:96]}`）",
            "确认 IPA 所有主二进制与嵌套 `.dylib`/`.appex` 均已脱壳 (`cryptid==0`) 且完成 4K/16K Ad-hoc 重签及受限 Entitlement 裁剪。",
        )

    top_syms = " ".join(
        f"{fr.get('image', '')} {fr.get('symbol', '')}" for fr in sym_frames[:6]
    )

    # 4. METAL_GPU (stack symbols or explicit Metal OOM / VectorKit / GPU slot exhaustion / pipeline errors)
    has_vectorkit_metal = "VectorKit" in blob and any(
        tok in blob for tok in ("Metal", "OutOfMemory", "null buffer", "MTL", "SIGABRT", "256 MiB", "384 MiB")
    )
    has_gpu_slot_exhaust = any(tok in blob for tok in _GPU_SLOT_EXHAUST_TOKENS)
    has_gpu_window_peak = bool(_GPU_PEAK_WINDOW_RE.search(blob))
    if (
        any(
            tok in top_syms
            for tok in (
                "PongMetal",
                "metal2vulkan",
                "vulkan_freedreno",
                "AGXMetal",
                "CAMetalLayer",
                "MTLRender",
                "tu_device",
                "VectorKit",
                "NativeBridgeMetal",
                "MTLCreateSystemDefaultDevice",
            )
        )
        or any(
            tok in blob
            for tok in (
                "OutOfMemory(Device)",
                "VectorKit received null buffer from Metal",
                "null buffer from Metal",
                "Metal failed to build render pipeline",
                "surface import refused",
                "native-metal:",
            )
        )
        or has_vectorkit_metal
        or has_gpu_slot_exhaust
        or has_gpu_window_peak
    ):
        top0 = sym_frames[0]["symbol"] if sym_frames else (reason[:120] or "Metal stack")
        return (
            "METAL_GPU",
            f"Metal/Turnip 图形栈崩溃：`{top0}`",
            "排查 `ZizhanGpuWindows.h` `v63` 36 槽位布局（`KindHeavy` 双 `256 MiB` `slots 3-4`、`WidgetRenderer-Default` `128 MiB` `slots 5-7`、`KindDaemon` `32 MiB` `slots 22-35`）与 `v64` `DU-176` `Maps 384 MiB`（`slot 3`）、`metal2vulkan` 格式映射或 `PongAdreno` BO/fence 状态。",
        )

    # 5. VIDEOTOOLBOX_MEDIA
    if any(
        tok in top_syms
        for tok in (
            "VideoToolbox",
            "VideoToolboxParavirtualizationSupport",
            "CoreMedia",
            "AVFoundation",
            "ZizhanVtParavirt",
            "avcap18",
            "FigCapture",
        )
    ):
        top0 = sym_frames[0]["symbol"] if sym_frames else "Media stack"
        return (
            "VIDEOTOOLBOX_MEDIA",
            f"音视频/相机管线异常：`{top0}`",
            "核对 `ZIZHAN_VPU_SERVICE` 1080p 硬解会话边界、`>1080p`/10-bit 软解回退或 `avcap18` 虚拟相机桥状态。",
        )

    # 5b. DU-265: EXC_RESOURCE (CPU/Memory/Wakeups resource limit exception)
    if exc == "EXC_RESOURCE" or any(
        k in blob for k in ("EXC_RESOURCE", "RESOURCE_TYPE_MEMORY", "RESOURCE_TYPE_CPU", "wakeups_resource")
    ):
        return (
            "EXC_RESOURCE",
            f"命中系统资源阈值异常 (`EXC_RESOURCE`)：`{reason[:120] or asi_joined[:120] or exc}`",
            "检查 `jetsamproperties` 内存/CPU 配额或高频定时器唤醒源（如 `ZizhanSleep` / 传感器采样率），避免后台进程触发资源保护。",
        )

    # 5c. DU-265 / Phase 84: Non-interactive Apple background telemetry daemon crash (aligned with klog-doctor telemetry_bg_hits).
    # Core audio/UI daemons (audiomxd, mediaplaybackd, MediaRemoteUI, WidgetRenderer-Default, SpringBoard, backboardd) MUST stay blocking.
    proc_lower = str(rec.get("process") or "").lower()
    if exc != "KERNEL_PANIC" and proc_lower in TELEMETRY_BG_PROCS:
        return (
            "TELEMETRY_BG_CRASH",
            f"Apple 后台遥测守护进程 `{rec.get('process')}` 非交互崩溃（不阻断 UI 与内核主链路）",
            "与 `zizhan-klog-doctor.py` `daemon_crash_breakdown.telemetry_bg_hits` 对齐：属无害后台遥测进程（如 `analyticsd` 在 NTP 校时后退出），无需作为主界面故障处理。",
        )

    # 6. SIGSEGV_BAD_ACCESS
    if exc == "EXC_BAD_ACCESS" or sig in ("SIGSEGV", "SIGBUS"):
        far = rec.get("fault_addr")
        if far is not None and far < 0x10000:
            kind = f"空指针解引用 (`far=0x{far:x}`)"
        elif "objc_msgSend" in top_syms:
            kind = f"`objc_msgSend` 野指针/已释放对象 (`far={hex(far) if far is not None else 'unknown'}`)"
        elif rec.get("source_kind") == "launchd_daemon_crash" and reason:
            kind = f"非法内存访问（{reason[:140]}）"
        else:
            kind = f"非法内存访问 (`far={hex(far) if far is not None else 'unknown'}`)"
        return (
            "SIGSEGV_BAD_ACCESS",
            kind,
            "对照首帧符号与寄存器 `x0..x3` 检查 nil 返回值（如未实现的硬件服务句柄）或内存越界。",
        )

    # 7. ABORT_OR_WATCHDOG
    abt_code = int(rec.get("abort_code") or 0)
    if abt_code == 0x8BADF00D or "8badf00d" in blob.lower() or ns == 22 or ns_name == "WATCHDOG":
        detail = f"主线程同步看门狗超时 (`0x8badf00d`)：`{reason[:120]}`"
        hint = "使用 `zctl.py sample <proc> 3` 抓取主线程内核等待栈，排查死锁或同步 IPC 阻塞。"
    elif exc == "KERNEL_PANIC":
        detail = f"XNU 内核 Panic：`{reason[:140]}`"
        hint = "结合 `--kernel` 还原调用栈并核查 `zizhan-klog-doctor.py` 的 SMMU/SError/Data Abort 上下文。"
    else:
        snippet = reason or reg_joined or asi_joined or f"{exc}/{sig}"
        detail = f"断言中止或未捕获异常：`{snippet[:140]}`"
        hint = "检查 `NSException` / Swift `EXC_BREAKPOINT` 触发条件及对应系统守护进程 XPC 服务返回。"
    return ("ABORT_OR_WATCHDOG", detail, hint)


_SAFARI_SYNC_UAF_CLASSES = ("WBSSafariBookmarksSyncAgentConnection", "WBTabGroupSyncAgentProxy")
_SAFARI_SYNC_UAF_TRAITS = (
    "remoteObjectProxy",
    "_connectionDidInvalidate",
    "_setUpConnection",
    "_connection",
    "com.apple.SafariBookmarksSyncAgent",
)


def _match_safari_sync_agent_uaf(
    proc_lower: str,
    bundle_id: str,
    blob: str,
    sym_frames: Sequence[dict[str, Any]],
) -> str:
    """Phase 99A: return a remediation hint when the crash matches the MobileSafari SyncAgent `_connection` UAF family, else `""`.

    Matches only when a guarded class (`WBSSafariBookmarksSyncAgentConnection` / `WBTabGroupSyncAgentProxy`) AND a
    `remoteObjectProxy` / `_connection` trait appear in the metadata or ANY symbolicated frame (not just the top 8).
    """
    frames_text = " ".join(f"{fr.get('image', '')} {fr.get('symbol', '')}" for fr in sym_frames)
    text = f"{blob} {frames_text}"
    if not any(c in text for c in _SAFARI_SYNC_UAF_CLASSES):
        return ""
    if not any(t in text for t in _SAFARI_SYNC_UAF_TRAITS):
        return ""
    is_safari = proc_lower == "mobilesafari" or "mobilesafari" in bundle_id.lower()
    scope = (
        ""
        if is_safari
        else f"（注意：崩溃进程为 `{proc_lower or 'unknown'}` 而非 `MobileSafari`，Phase 99A 守卫仅作用于 `MobileSafari`，该进程不在防护范围内）"
    )
    return (
        "命中 `MobileSafari` SyncAgent XPC `_connection` UAF 崩溃族"
        "（`WBSSafariBookmarksSyncAgentConnection` / `WBTabGroupSyncAgentProxy` 的 `remoteObjectProxy` 在 "
        "`SafariBookmarksSyncAgent` `error=3` 退出后无锁读取已释放的 `_connection`，`SIGSEGV`/`SIGABRT`）："
        "该族已由 Phase 99A `userland/zizhan-safari-sync-uaf18.h`（加锁 + `objc_retain`）防护；"
        "若仍复现，先核查 klog 是否含 `Pong UI18: MobileSafari SyncAgent UAF guard installed`，"
        "是否误传回滚开关 `zizhan_safari_sync_lock=0`（日志为 `UAF guard disabled`），"
        "或 22H374 系统框架符号漂移（`WebBookmarks` / `SafariCore` 类、ivar 或 `remoteObjectProxy` ABI 变化致守卫安装被跳过）。"
        + scope
    )


def classify_triage_family(rec: dict[str, Any], sym_frames: Sequence[dict[str, Any]], category: str) -> tuple[str, str]:
    """DU-199: Map each crash into the canonical zizhan families (Swift/ObjC/Metal/VisionKit/EXC_GUARD/SError/AudioBT/...)
    plus an actionable zizhan-specific remediation guide."""
    proc = str(rec.get("process") or "")
    proc_lower = proc.lower()
    bundle_id = str(rec.get("bundle_id") or "")
    exc = str(rec.get("exception_type") or "").upper()
    reason = str(rec.get("abort_reason") or "")
    asi_joined = " | ".join(rec.get("asi") or [])
    reg_joined = " | ".join(rec.get("register_texts") or [])
    top_syms = " ".join(f"{fr.get('image', '')} {fr.get('symbol', '')}" for fr in sym_frames[:8])
    meta_blob = " ".join([exc, reason, asi_joined, reg_joined])
    blob = " ".join([meta_blob, top_syms])

    # 1. SError / EL2 Hardware Abort & IOPMrootDomain Sleep/Wake Hang (DU-618 / DU-625)
    if any(k in blob for k in ("Sleep/Wake hang detected", "IOPMrootDomain.cpp:12948", "ON_STATE->SLEEP_STATE", "PMRD_HANG_RD:", "PMRD_HANG_SVC:", "PMRD_HANG_SUSPEND:")):
        details: list[str] = []
        susp_m = re.search(r"PMRD_HANG_SUSPEND:\s+active=(\d+)\s+count=(\d+)\s+pid=(-?\d+)\s+name=(\S+)\s+elapsed_ms=(\d+)", blob)
        if susp_m and int(susp_m.group(1)) != 0:
            details.append(f"tasks_system_suspend 卡在 pid={susp_m.group(3)} ({susp_m.group(4)}) elapsed={susp_m.group(5)}ms")
        svc_m = re.search(r"PMRD_HANG_SVC:\s+me=(\S+)\s+state=(\d+)\s+drvCall=(0x[0-9a-fA-F]+)\s+drvBusy=(\d+)\s+pendingAcks=(\d+)\s+calloutSvc=(\S+)\s+calloutDrv=(\S+)", blob)
        if svc_m:
            details.append(f"svc={svc_m.group(1)} state={svc_m.group(2)} acks={svc_m.group(5)} callout={svc_m.group(6)}/{svc_m.group(7)}")
        rd_m = re.search(r"PMRD_HANG_RD:\s+phase=(0x[0-9a-fA-F]+)\s+traceData=(0x[0-9a-fA-F]+)\s+powerState=(\d+)\s+diskSync=(\d+)\s+diskSyncMs=(\d+)\s+willNotifyStage=(\d+)", blob)
        if rd_m:
            details.append(f"phase={rd_m.group(1)} diskSync={rd_m.group(4)}({rd_m.group(5)}ms) willNotifyStage={rd_m.group(6)}")
        suffix = f" [0058 取证: {'; '.join(details)}]" if details else ""
        return (
            "SleepWake",
            "命中 IOPMrootDomain 35 s Sleep/Wake hang 看门狗（`WATCHDOG_SLEEP_TIMEOUT`）："
            "确认已含 DU-616（`sleep-sync-boost` + `ArmDTPlatform::sleepKernel()` 延迟降频）与 `0058-zizhan-pmrd-hang-forensics.patch`，"
            "并结合 `PMRD_HANG_RD` / `PMRD_HANG_SVC` / `PMRD_HANG_BLOCKED` / `PMRD_HANG_SUSPEND` 与 `klog-doctor` `sleep_health.pmrd_hang` 定位阻塞阶段/驱动/进程。" + suffix,
        )
    has_serror_core = any(k in meta_blob for k in ("SError", "0xbf000000", "Asynchronous External Abort", "SMMU"))
    has_serror_sid = (exc == "KERNEL_PANIC" or "SID" in meta_blob or "SMR" in meta_blob) and any(
        k in meta_blob for k in ("0x2184", "0x2182")
    )
    has_serror_el2 = (exc == "KERNEL_PANIC" or has_serror_core) and bool(re.search(r"\bEL2\b", meta_blob))
    if has_serror_core or has_serror_sid or has_serror_el2:
        return (
            "SError",
            "命中 SM8475 EL2/SMMU 硬件异步异常（SError）：严禁向 TZ 保护的 SMR 槽位（如 0x2184/0x2182）写入 NS 上下文，核查 `zizhan_vpu_enc_extra_sids=0` 与 SMMU 映射边界。",
        )
    # 1b. Non-blocking Apple background telemetry daemon crashes stay in TelemetryBG (never hijacked by downstream families)
    if category == "TELEMETRY_BG_CRASH":
        return (
            "TelemetryBG",
            "Apple 后台遥测守护进程（如 `analyticsd`）非交互异常，不影响用户交互与内核稳定。",
        )
    # 1c. Phase 99A: MobileSafari SyncAgent XPC `_connection` UAF family (WebBookmarks / SafariCore).
    # Signature must name one of the two guarded classes AND a `_connection` / remoteObjectProxy trait;
    # ordinary MobileSafari crashes (WebKit / Metal / ...) never match on process name alone.
    safari_sync_hint = _match_safari_sync_agent_uaf(proc_lower, bundle_id, blob, sym_frames)
    if safari_sync_hint:
        return ("safari_sync_agent_uaf", safari_sync_hint)
    # 2. EXC_GUARD / 3P IPC Guard Policy
    if exc == "EXC_GUARD" or any(k in blob for k in ("EXC_GUARD", "kGUARD_EXC_MOD_REFS", "0x20000002", "0x20000006", "OS_REASON_GUARD")):
        return (
            "EXC_GUARD",
            "命中 Mach/IPC Guard 拦截：确认启用 XNU 补丁 `0055`（`zizhan_3p_ipc_policy=1`）恢复第三方容器 3P `PINNED_SOFT`，并确保启动参数含 `thid_should_crash=0`。",
        )
    # 3. VisionKit / MPS Guard (DU-121 / DU-565 / DU-583 / Phase 89 MediaRemoteUI MPSImageGaussianBlur)
    if any(
        k in blob
        for k in (
            "MPSKernel.mm",
            "MPSKernel",
            "MPSCNNPoolingMax",
            "MPSCNNNeuronLinear",
            "MPSImageGaussianBlur",
            "Failed to get MPSDevice",
            "VKCImageAnalyzer",
            "VKCRemoveBackground",
            "PUOneUpVisualImageAnalyzingController",
            "VisionKit",
        )
    ):
        if proc_lower == "mediaremoteui" or "MPSImageGaussianBlur" in blob:
            return (
                "VisionKit",
                "命中 `MediaRemoteUI` 锁屏封面 `MPSImageGaussianBlur` / `MPSKernel` 设备缺失中止（`SIGABRT`，区别于 GPU 槽位耗尽 `SIGTRAP`）："
                "确认 OS 窗口包含 `userland/zizhan-photos-mtl-limits18.h` DU-565 全局 `MPSKernel` 守卫（`zizhan_mps_guard!=0`）、"
                "`userland/zizhan-ui-proc-policy18.h`（`zizhan_ui18_is_media_analysis_process` 含 `MediaRemoteUI`）与 `PONG_UI_EXTRA_PROCESSES` 注入。",
            )
        return (
            "VisionKit",
            "命中 Photos VisionKit/MPS 设备缺失异常（如 `MPSKernel.mm:60 Failed to get MPSDevice`）：确认 OS 窗口包含 `userland/zizhan-photos-mtl-limits18.h` 的 DU-565 全局 `MPSKernel` 守卫（`zizhan_mps_guard!=0`）及 VisionKit 能力守卫，并核查 `klog-doctor` `mps_guard_installed`。",
        )
    # 4. Metal / Turnip / Impeller / MiniIOSurface / MTLArchitecture (DU-403 / v63 36-slot / v64 Maps 384 MiB)
    if any(k in blob for k in ("Target device architecture is nil", "sliceIDForDevice:")):
        return (
            "Metal",
            "命中 MTLLoader `Target device architecture is nil` 断言：升级含 `NativeBridgeMetalFrontend.mm` `NBDevice -architecture`（`applegpu_g9p`）修复的 Metal 插件。",
        )
    if any(k in blob for k in ("MiniIOSurface: create failed", "0x4c303038", "0xe00002c2")):
        return (
            "Metal",
            "命中 MiniIOSurface 创建失败（如 Spotlight `21504x1 L008` `0xe00002c2`）：核查是否已包含 XNU `0057-zizhan-minisurf-1d-width.patch` 放宽 1D 线性缓冲宽度上限。",
        )
    if any(k in blob for k in _GPU_SLOT_EXHAUST_TOKENS):
        return (
            "Metal",
            "命中 Adreno GPU 客户端槽位耗尽或设备句柄创建失败（`kIOReturnNoSpace` / `0xe00002d5` / `SIGTRAP`）："
            "确认已运行 `v63` 36 槽位 `ZizhanGpuWindows.h`（`kSlots=36`，`KindDaemon` `32 MiB slots 22-35` 覆盖 `MediaRemoteUI`/`mediaplaybackd`/后台小组件）并排查高并发客户端残留连接。",
        )
    if (
        any(
            k in blob
            for k in (
                "OutOfMemory(Device)",
                "VectorKit received null buffer from Metal",
                "null buffer from Metal",
                "surface import refused",
            )
        )
        or bool(_GPU_PEAK_WINDOW_RE.search(blob))
        or ("VectorKit" in blob and any(k in blob for k in ("Metal", "OutOfMemory", "MTL", "SIGABRT", "256 MiB", "384 MiB")))
    ):
        if proc_lower in ("widgetrenderer-default", "widgetrenderer_default") or "WidgetRenderer" in blob:
            return (
                "Metal",
                "命中 `WidgetRenderer-Default` GPU IOVA 窗口耗尽（历史 `64 MiB` 触顶 `SIGSEGV`）："
                "核查 `ZizhanGpuWindows.h` `v63` 36 槽位是否将 `WidgetRenderer-Default` 保持在 `KindOther` `128 MiB`（`slots 5-7`）且未被后台进程抢占。",
            )
        if proc_lower == "maps" or "VectorKit" in blob:
            return (
                "Metal",
                "命中 `Maps` `VectorKit` Metal/Adreno GPU 窗口显存耗尽（`OutOfMemory(Device)` / `VectorKit`）："
                "核查 `ZizhanGpuWindows.h` `v63` 36 槽位 `KindHeavy` 双 `256 MiB` 槽位（`slots 3-4`）以及后续 `v64` `DU-176` 方案 A（`KindMaps` 独占 `slot 3` `384 MiB`、`Photos` 保留 `slot 4` `256 MiB`）是否生效。",
            )
        return (
            "Metal",
            "命中 Metal/Adreno GPU 窗口显存耗尽（`OutOfMemory(Device)` / `VectorKit`）：核查 `ZizhanGpuWindows.h` `v63` 36 槽位 `KindHeavy` 双 `256 MiB` 槽位（`Photos`/`MobileSlideShow`/`Maps` 优先分配 `slots 3-4`）、`KindOther` `128 MiB`（`slots 5-7`）、`KindLight` `48 MiB`（`slots 14-21`）及 `KindDaemon` `32 MiB`（`slots 22-35`），重型地图可核验 `v64` `Maps 384 MiB`。",
        )
    if category == "METAL_GPU" or any(k in blob for k in ("MTLDevice", "supportsFamily:", "Impeller", "PXGMetalTextureConverter", "0.000x0.000", "Turnip", "PongMetal", "vulkan_freedreno", "Metal failed to build render pipeline", "native-metal:")):
        return (
            "Metal",
            "命中 Metal/Turnip 图形栈异常：若为 `0.000x0.000` 请核验 `_MTLDevice -limits` 守卫（16384x16384）；若为 Flutter 3.29+ `Impeller` `supportsFamily:` 则属 Turnip 已知边界，建议选用纯原生应用。",
        )
    # 5. Swift Runtime Trap
    if any(k in blob for k in ("libswiftCore", "swift_unexpectedError", "_swift_stdlib_reportFatalError", "Swift runtime failure", "Fatal error:")):
        return (
            "Swift",
            "命中 Swift 运行时断言/强解包陷阱（`EXC_BREAKPOINT` / `SIGTRAP`）：结合 `register_texts` 与 `libswiftCore` 上层帧定位缺失的系统服务返回或未初始化的框架对象。",
        )
    # 6. ObjC Uncaught Exception
    if rec.get("source_kind") == "objc_uncaught_exception" or any(
        k in blob for k in ("NSInvalidArgumentException", "CKException", "NSInternalInconsistencyException", "objc_exception_throw", "__exceptionPreprocess")
    ):
        return (
            "ObjC",
            "命中 Objective-C 未捕获异常：若为 `CKException` 请确认 `ZizhanInstaller` v2 保留 Slot 5+7 XML/DER entitlements；若为 `unrecognized selector`/`nil` 请检查 `libpong-ui18.dylib` 对应框架钩子。",
        )
    # 7. DU-730 / DU-758: Scanout / VRR, Silent-Lock Guard, and Audio / Bluetooth subsystem families
    if any(k in blob for k in ("PongAdrenoScanout", "PONG VRR:", "ZIZHAN_OUTER_POWER", "DPU_INTF", "MDP_VSYNC")):
        return (
            "ScanoutVRR",
            "命中显示扫描输出/VRR/外屏切换异常：检查 `PongAdrenoScanout.cpp` VRR 切频窗口、`pong_vrr=0/1` 启动开关及 `zizhan-klog-doctor.py` 的 `vrr_health` 与 `ZIZHAN_OUTER_POWER` 诊断。",
        )
    if "audio_output=1" in blob and any(k in blob for k in ("ZIZHAN_AUDIO_DAEMON", "ZIZHAN_AUDIO_FLOW", "ZIZHAN_AUDIO_PRM", "zizhan_pulse_dry=1")):
        return (
            "AudioDaemonSilent",
            "命中静音安全红线告警（检测到 `audio_output=1`）：核查是否误传 `zizhan_audio_attended=1` 或引导了 `*-attended` 镜像，确认无人值守严格保持 `zizhan_pulse_dry=1 zizhan_haptics_dry=1`。",
        )
    if (
        proc_lower in AUDIO_CORE_PROCS
        or any(tok in bundle_id.lower() for tok in ("audiomxd", "mediaplaybackd"))
        or any(
            k in blob
            for k in (
                "ZizhanAudioPlugIn",
                "PongAudioPlugIn",
                "ZizhanAudio HAL",
                "AudioServerPlugIn",
                "ZIZHAN_AUDIO_START_PROBE",
                "-66681",
                "kAudioQueueErr_CannotStart",
                "Darwin24 board HAL view",
                "audiomxd",
                "mediaplaybackd",
                "bluetoothd",
                "bt_compat18",
                "CS35L41",
                "QCA6490",
            )
        )
    ):
        return (
            "AudioBT",
            "命中核心音频/蓝牙守护进程异常（`audiomxd` / `mediaplaybackd` / `bluetoothd`，属阻断级故障）："
            "核查 `Darwin24 board HAL view`（`bindfs` 权限）、`ZizhanAudio HAL` `routing mode=builtin-codec`、"
            "`ZIZHAN_AUDIO_START_PROBE`（`rc=-66681`）、无人值守静音保护（`zizhan_pulse_dry=1`）、`ZizhanAudioWakeSync.h` 唤醒同步及 `bt.dylib` IBS 3 Mbps 退避状态。",
        )
    if any(k in blob for k in ("ZIZHAN_DAILY: profile=0", "IMX766 C-PHY LOCKED ife0=1", "ZIZHAN_GNSS: RUNNING", "ZIZHAN_MPSS: RUNNING")):
        return (
            "DefaultOnRegression",
            "命中默认配置回归/默认关闭守卫意外激活：核查 `ZizhanDailyProfile.h` 开关、`boot-args` 与 `zizhan-klog-doctor.py` `defaulton_profile_audit` 审计结果。",
        )
    # 8. DU-265: EXC_RESOURCE
    if category == "EXC_RESOURCE" or exc == "EXC_RESOURCE":
        return (
            "EXC_RESOURCE",
            "命中资源限额异常（`EXC_RESOURCE`）：核查 `jetsamproperties` 10 GB 配额或后台高频唤醒定时器。",
        )
    return ("Other", "")


def triage_records(
    raw_records: Sequence[dict[str, Any]],
    symbolizer: AdaptiveSymbolizer,
    proc_filter: str | None = None,
) -> dict[str, Any]:
    """Symbolize and classify a list of raw crash dicts into the `zizhan-crash-triage-v1` document."""
    proc_rx = re.compile(proc_filter) if proc_filter else None
    cards: list[dict[str, Any]] = []
    by_category: dict[str, int] = {}
    by_family: dict[str, int] = {}

    for rec in raw_records:
        proc = str(rec.get("process") or "unknown")
        if proc_rx and not (proc_rx.search(proc) or proc_rx.search(str(rec.get("bundle_id") or ""))):
            continue

        used_imgs = rec.get("used_images") or []
        sym_frames: list[dict[str, Any]] = []
        for rf in rec.get("raw_frames") or []:
            addr = int(rf["addr"])
            frame_imgs = used_imgs
            if rf.get("image") is not None:
                im_copy = dict(rf["image"])
                if rf.get("pre_symbol"):
                    im_copy["_frame_pre_symbol"] = rf["pre_symbol"]
                frame_imgs = [im_copy]
            sf = symbolizer.symbolize_frame(
                addr=addr,
                cache_slide=int(rec.get("cache_slide") or 0),
                kernel_slide=int(rec.get("kernel_slide") or 0),
                app_slide=rec.get("app_slide"),
                proc_name=proc,
                proc_image_path=str(rec.get("proc_image_path") or ""),
                used_images=frame_imgs,
            )
            sf["label"] = rf.get("label", "#")
            sym_frames.append(sf)

        cat, summary, hint = classify_crash(rec, sym_frames)
        family, family_hint = classify_triage_family(rec, sym_frames, cat)
        if family_hint:
            hint = family_hint
        by_category[cat] = by_category.get(cat, 0) + 1
        by_family[family] = by_family.get(family, 0) + 1
        top_symbol = sym_frames[0]["symbol"] if sym_frames else None
        card_tiers = sorted({sf["tier"] for sf in sym_frames}) if sym_frames else ["no_frames"]
        primary_tier = (
            card_tiers[0]
            if len(card_tiers) == 1
            else ("mixed_" + "+".join(card_tiers))
        )

        cards.append(
            {
                "process": proc,
                "bundle_id": rec.get("bundle_id") or None,
                "pid": rec.get("pid") or 0,
                "source_kind": rec.get("source_kind"),
                "source_file": scrub_text(str(rec.get("source_file") or "")),
                "timestamp": rec.get("timestamp") or None,
                "category": cat,
                "triage_family": family,
                "summary": scrub_text(summary),
                "remediation_hint": hint,
                "exception_type": rec.get("exception_type") or None,
                "signal": rec.get("signal") or None,
                "fault_addr": f"0x{rec['fault_addr']:x}" if rec.get("fault_addr") is not None else None,
                "abort_namespace": rec.get("abort_ns_name") or None,
                "abort_reason": scrub_text(str(rec.get("abort_reason") or "")) or None,
                "footprint_mib": rec.get("footprint_mib"),
                "cache_slide": f"0x{int(rec.get('cache_slide') or 0):x}",
                "app_slide": f"0x{rec['app_slide']:x}" if rec.get("app_slide") is not None else None,
                "symbolication_tier": (
                    "unsymbolicated_offset"
                    if card_tiers == ["unsymbolicated_offset"]
                    else primary_tier
                ),
                "top_symbol": top_symbol,
                "register_texts": [scrub_text(x) for x in (rec.get("register_texts") or [])],
                "frames": sym_frames,
            }
        )

    tiers_all = sorted(symbolizer.tiers_used) if symbolizer.tiers_used else ["none"]
    overall_tier = (
        "unsymbolicated_offset"
        if tiers_all == ["unsymbolicated_offset"]
        else ("+".join(tiers_all))
    )
    telemetry_bg_crash_count = sum(1 for c in cards if c.get("category") == "TELEMETRY_BG_CRASH")
    blocking_crash_count = len(cards) - telemetry_bg_crash_count
    return {
        "schema": SCHEMA,
        "crash_count": len(cards),
        "blocking_crash_count": blocking_crash_count,
        "telemetry_bg_crash_count": telemetry_bg_crash_count,
        "symbolication_tier": overall_tier,
        "dsc_configured": bool(symbolizer.dsc_dir or symbolizer.dsc_file),
        "warnings": [scrub_text(w) for w in symbolizer.warnings],
        "categories_summary": {k: by_category[k] for k in sorted(by_category)},
        "families_summary": {k: by_family[k] for k in sorted(by_family)},
        "crashes": cards,
    }


def collect_inputs(
    paths: Sequence[Path],
    malformed_warnings: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Harvest crash records from `.ips` files, `.crash` files, `klog` files, or directories."""
    def _safe_mtime_ns(p: Path) -> int:
        try:
            return p.stat().st_mtime_ns
        except OSError:
            return 0

    files: list[Path] = []
    for p in paths:
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            cands = [
                fp
                for fp in p.rglob("*")
                if fp.is_file()
                and (
                    fp.name.endswith((".ips", ".ips.ca.synced", ".crash", ".txt", ".log", ".klog"))
                )
            ]
            cands.sort(key=lambda fp: (-_safe_mtime_ns(fp), fp.relative_to(p).as_posix()))
            files.extend(cands)

    all_raw: list[dict[str, Any]] = []
    for fp in files:
        try:
            text = fp.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue
        is_ips_name = fp.name.endswith((".ips", ".ips.ca.synced"))
        lead = text.replace("\x00", "").lstrip("\ufeff").lstrip()
        if is_ips_name or lead.startswith("{"):
            ips_recs = parse_ips_file(text, source_name=fp.name)
            if ips_recs:
                all_raw.extend(ips_recs)
                continue
        log_recs = parse_log_crashes(text, source_name=fp.name)
        if log_recs:
            all_raw.extend(log_recs)
        elif is_ips_name and malformed_warnings is not None:
            warn = f"MALFORMED_IPS_WARNING: {fp.name} could not be parsed as valid .ips payload"
            if warn not in malformed_warnings:
                malformed_warnings.append(warn)
    return all_raw


def render_triage_markdown(doc: dict[str, Any]) -> str:
    lines = [
        "# 崩溃抓取与 `22H374` 符号化根因报告",
        "",
        f"- **捕获崩溃总数**：**`{doc['crash_count']}`**",
        f"- **符号化层级**：`{doc['symbolication_tier']}`（本地 `DSC` 已配置：`{doc['dsc_configured']}`）",
    ]
    if doc["categories_summary"]:
        cats_s = ", ".join(f"`{k}`={v}" for k, v in sorted(doc["categories_summary"].items()))
        lines.append(f"- **归因分布**：{cats_s}")
    if doc["warnings"]:
        lines.append("")
        lines.append("> [!WARNING]")
        for w in doc["warnings"]:
            lines.append(f"> - {w}")

    if not doc["crashes"]:
        lines.extend(["", "_未检测到崩溃、Jetsam 或 Panic 记录。_", ""])
        return "\n".join(lines)

    for idx, c in enumerate(doc["crashes"], 1):
        proc_hdr = f"`{c['process']}[{c['pid']}]`" + (f" (`{c['bundle_id']}`)" if c.get("bundle_id") else "")
        lines.extend(
            [
                "",
                f"## 卡片 {idx}：`{c['category']}` — {proc_hdr}",
                "",
                f"- **来源**：`{c['source_kind']}` (`{c['source_file']}`)",
                f"- **根因摘要**：{c['summary']}",
                f"- **异常/信号**：`{c.get('exception_type') or '-'}` / `{c.get('signal') or '-'}`"
                + (f" (`fault_addr={c['fault_addr']}`)" if c.get("fault_addr") else "")
                + f"，`cache_slide={c['cache_slide']}`"
                + (f"，`app_slide={c['app_slide']}`" if c.get("app_slide") else ""),
                f"- **排障建议**：{c['remediation_hint']}",
            ]
        )
        if c.get("register_texts"):
            lines.append("- **寄存器可读文本**：")
            for rt in c["register_texts"][:4]:
                lines.append(f"  - `{rt}`")
        if c.get("frames"):
            lines.extend(
                [
                    "",
                    "| 帧 | 虚拟地址 | 未滑移地址 | 空间 | 符号 / 模块偏移 |",
                    "| --- | --- | --- | --- | --- |",
                ]
            )
            for fr in c["frames"][:16]:
                sym_clean = str(fr["symbol"]).replace("|", "\\|")
                lines.append(
                    f"| `{fr['label']}` | `{fr['addr']}` | `{fr['unslid']}` | `{fr['space']}` | `{sym_clean}` |"
                )
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Unified crash parser and adaptive 22H374 symbolizer.")
    p.add_argument("inputs", nargs="*", help="Crash/klog files or directories (.ips, .txt, .log)")
    p.add_argument("--input", action="append", default=[], help="Additional input file or directory")
    p.add_argument("--proc", default=None, help="Regex filter on process name or bundle ID")
    p.add_argument(
        "--dsc-dir",
        default=os.environ.get("ZIZHAN_DSC_DIR", ""),
        help="Extracted 22H374 dyld_shared_cache directory (with or without .dscsym-index.json)",
    )
    p.add_argument(
        "--dsc-file",
        default=os.environ.get("ZIZHAN_DSC", ""),
        help="Unextracted dyld_shared_cache file for `ipsw dyld a2s` fallback",
    )
    p.add_argument("--app-dir", action="append", default=[], help="Directory of unpacked .app / .dSYM / .dylib binaries")
    p.add_argument("--binary", action="append", default=[], help="Explicit Mach-O binary path for symbolication")
    p.add_argument("--kernel", default="", help="Optional XNU kernel Mach-O path for kernel panic backtraces")
    p.add_argument("--json", dest="json_out", help="Write structured JSON triage report to path")
    p.add_argument("--md", dest="md_out", help="Write Markdown root-cause cards to path")
    p.add_argument("--fail-on-crash", action="store_true", help="Exit 1 when crash_count > 0")
    p.add_argument("--quiet", action="store_true", help="Suppress Markdown stdout output")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    raw_paths = [Path(x) for x in (*args.inputs, *args.input) if x]
    if not raw_paths:
        parser.error("Provide at least one input file or directory")
    missing = [str(p) for p in raw_paths if not p.exists()]
    if missing:
        parser.error(f"Input path does not exist: {missing[0]}")

    if args.proc:
        try:
            re.compile(args.proc)
        except re.error as exc:
            parser.error(f"Invalid regex for --proc: {exc}")

    sym = AdaptiveSymbolizer(
        dsc_dir=Path(args.dsc_dir) if args.dsc_dir else None,
        dsc_file=Path(args.dsc_file) if args.dsc_file else None,
        app_dirs=[Path(x) for x in args.app_dir if x],
        binaries=[Path(x) for x in args.binary if x],
        kernel_path=Path(args.kernel) if args.kernel else None,
    )
    raw_recs = collect_inputs(raw_paths, malformed_warnings=sym.warnings)
    doc = triage_records(raw_recs, sym, proc_filter=args.proc)
    md_text = render_triage_markdown(doc)

    clean_json = json.dumps(scrub_json_obj(doc), indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    clean_md = scrub_text(md_text)
    if args.json_out:
        _write_text_atomic(Path(args.json_out), clean_json)
    if args.md_out:
        _write_text_atomic(Path(args.md_out), clean_md)
    if not args.quiet:
        sys.stdout.write(clean_md)

    if args.fail_on_crash and doc["blocking_crash_count"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
