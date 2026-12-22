#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-10: Safe host-to-device incremental sync for /data/hackios/esp.img (Pinned Extent Invariant).

Synchronizes a verified 4K-aligned FAT32 esp.img (or staged EFI/UniXNU tree) to the phone's
`/data/hackios/esp.img` over wired/wireless ADB without touching the GPT table, boot_a, boot_b,
recovery_b, or dual rootfs images (`root.img` / `root-64g.img`).

Key safety invariants:
  1. Default `--mode dry-run` performs full local FAT32/manifest/unattended-silence validation
     and optional read-only probing with ZERO device writes.
  2. Refuses any image containing `attended=true`, `zizhan_audio_attended=1`, `pong_autoreset=0`,
     or missing silent dry flags unless BOTH `--allow-attended` AND `ZIZHAN_USER_PRESENT=yes`.
  3. Pinned Extent Invariant: when `/data/hackios/esp.img` already exists with matching size,
     NEVER executes `rm`, `mv`, `unlink`, or truncation. Computes 1 MiB chunk SHA-256 digests
     and overwrites ONLY changed chunks in-place via `dd ... seek=<idx> conv=notrunc,fsync`,
     verifying the inode stays unchanged before and after sync.
  4. End-to-end whole-file SHA-256 readback verification on device; on mismatch, performs
     in-place rollback of changed chunks (when backup image or pre-write chunk snapshot exists)
     and fails hard.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
from typing import Any, Sequence
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

MIB = 1 << 20  # 1 MiB (1048576 bytes)
GIB = 1 << 30  # 1 GiB (1073741824 bytes)
DEFAULT_REMOTE_ESP_PATH = "/data/hackios/esp.img"
DEFAULT_ESP_SPACER_PATH = "/data/hackios/.esp-spacer.tmp"
DEFAULT_REMOTE_STAGE_PATH = "/data/local/tmp/zizhan-esp-chunk.bin"
DEFAULT_PINALLOC_BIN = "/data/local/tmp/pinalloc"
DEFAULT_PINALLOC_STAGE_PATH = "/data/local/tmp/zizhan-pinalloc.stage"
DEFAULT_USERDATA_DEV = "/dev/block/by-name/userdata"
DEFAULT_CHUNK_BYTES = MIB  # 1 MiB
DEFAULT_SPACER_LADDER_GIB: tuple[int, ...] = (1, 4, 16)
DEFAULT_SPACER_MIN_HEADROOM_BYTES = 4 * GIB
PINALLOC_REQUIRED_CAPS: tuple[str, ...] = ("f2fs-nocow-pin", "allow-fragmented")
PINALLOC_SOURCE_PATH = ROOT / "tools/zizhan/phone/pinalloc.c"
ALIGNMENT_BYTES = 4096
DEFAULT_LAN_RESCUE_PORT = 8090
DEFAULT_IPADOS_DEBUG_PORT = 8089
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SAFE_REMOTE_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
PINALLOC_HEADER_RE = re.compile(r"^pin=(\d+)\s+size=(\d+)\s*$")
# Matches PINALLOC_BAD_EXTENT_FLAGS in tools/zizhan/phone/pinalloc.c:
# UNKNOWN(0x2) | DELALLOC(0x4) | ENCODED(0x8) | NOT_ALIGNED(0x100) | DATA_INLINE(0x200) | DATA_TAIL(0x400)
PINALLOC_BAD_EXTENT_FLAGS = 0x0000070E

# Active raw userdata byte range [phys0, phys0 + total_size); nothing outside BOUNDS is ever read/written.
BOUNDS: tuple[int, int] | None = None

FORBIDDEN_REMOTE_BASENAMES = frozenset({
    "root.img",
    "root-64g.img",
    "boot_a",
    "boot_b",
    "boot_a.img",
    "boot_b.img",
    "recovery_a",
    "recovery_b",
    "recovery_a.img",
    "recovery_b.img",
    "userdata",
    "gpt",
})
FORBIDDEN_RAW_BLOCK_BASENAMES = frozenset({
    "boot_a",
    "boot_b",
    "recovery_a",
    "recovery_b",
    "root.img",
    "root-64g.img",
})
FORBIDDEN_REMOTE_PREFIXES = (
    "/dev/",
    "/sys/",
    "/proc/",
    "/system/",
    "/vendor/",
    "/boot/",
)

_ESP_STAGE_MOD = None


def _load_esp_stage():
    global _ESP_STAGE_MOD
    if _ESP_STAGE_MOD is None:
        p = Path(__file__).resolve().parent / "zizhan-esp-stage.py"
        spec = importlib.util.spec_from_file_location("zizhan_esp_stage_helper", p)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load sibling helper: {p.name}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ESP_STAGE_MOD = mod
    return _ESP_STAGE_MOD


def validate_remote_target_path(remote_path: str, *, allow_non_hackios_dir: bool = False) -> str:
    """Enforce zero-partition-write and dual-root protection on the remote target path."""
    if not isinstance(remote_path, str) or not remote_path:
        raise ValueError("remote target path must be non-empty")
    if not SAFE_REMOTE_PATH_RE.fullmatch(remote_path):
        raise ValueError(f"unsafe characters in remote target path: {remote_path!r}")
    parts = [p for p in remote_path.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"path traversal forbidden in remote target path: {remote_path!r}")
    for pref in FORBIDDEN_REMOTE_PREFIXES:
        if remote_path.startswith(pref):
            raise ValueError(f"refusing block/system device path {remote_path!r} (zero partition write)")
    base = parts[-1] if parts else ""
    if base.lower() in FORBIDDEN_REMOTE_BASENAMES:
        raise ValueError(f"refusing protected partition or dual-root target {remote_path!r}")
    if not allow_non_hackios_dir and not remote_path.startswith("/data/hackios/"):
        raise ValueError(
            f"remote target {remote_path!r} outside /data/hackios/ "
            "(pass allow_non_hackios_dir=True only for isolated test paths)"
        )
    if not base.endswith(".img"):
        raise ValueError(f"remote ESP image path must end with .img: {remote_path!r}")
    return remote_path


def _validate_safe_android_path(path: str, label: str) -> str:
    if not isinstance(path, str) or not path or not SAFE_REMOTE_PATH_RE.fullmatch(path):
        raise ValueError(f"unsafe path for {label}: {path!r}")
    parts = [p for p in path.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"path traversal forbidden for {label}: {path!r}")
    return path


def validate_userdata_block_device(userdata_dev: str) -> str:
    """Validate raw userdata block device path while hard-blocking boot/recovery/root targets."""
    _validate_safe_android_path(userdata_dev, "userdata_dev")
    base = Path(userdata_dev).name.lower()
    if base in FORBIDDEN_RAW_BLOCK_BASENAMES or base.startswith(("boot_", "recovery_")):
        raise ValueError(f"refusing forbidden raw block target {userdata_dev!r}")
    return userdata_dev


def validate_pinned_raw_target(remote_path: str, *, allow_non_hackios_dir: bool = False) -> str:
    """Restrict pinned-raw pinalloc create/map strictly to /data/hackios/esp.img (never root*.img/partitions)."""
    validate_remote_target_path(remote_path, allow_non_hackios_dir=allow_non_hackios_dir)
    base = Path(remote_path).name
    if base != "esp.img":
        raise ValueError(
            f"PINNED_RAW_FORBIDDEN_TARGET: pinned-raw only permits esp.img, refusing {remote_path!r}"
        )
    if not allow_non_hackios_dir and remote_path != DEFAULT_REMOTE_ESP_PATH:
        raise ValueError(
            f"PINNED_RAW_FORBIDDEN_TARGET: pinned-raw requires {DEFAULT_REMOTE_ESP_PATH}, got {remote_path!r}"
        )
    return remote_path


def validate_esp_spacer_path(spacer_path: str, *, allow_non_hackios_dir: bool = False) -> str:
    """Hard-lock temporary F2FS spacer path strictly to /data/hackios/.esp-spacer.tmp."""
    _validate_safe_android_path(spacer_path, "spacer_path")
    for pref in FORBIDDEN_REMOTE_PREFIXES:
        if spacer_path.startswith(pref):
            raise ValueError(f"PINNED_RAW_FORBIDDEN_SPACER: refusing system/block path {spacer_path!r}")
    base = Path(spacer_path).name
    if base.lower() in FORBIDDEN_REMOTE_BASENAMES or base != ".esp-spacer.tmp":
        raise ValueError(
            f"PINNED_RAW_FORBIDDEN_SPACER: temporary spacer must be named '.esp-spacer.tmp', refusing {spacer_path!r}"
        )
    if not allow_non_hackios_dir and spacer_path != DEFAULT_ESP_SPACER_PATH:
        raise ValueError(
            f"PINNED_RAW_FORBIDDEN_SPACER: temporary spacer must be {DEFAULT_ESP_SPACER_PATH}, got {spacer_path!r}"
        )
    return spacer_path


def validate_pinalloc_binary_path(pinalloc_bin: str) -> str:
    """Validate remote pinalloc executable path and block system/partition/image targets."""
    _validate_safe_android_path(pinalloc_bin, "pinalloc_bin")
    for pref in FORBIDDEN_REMOTE_PREFIXES:
        if pinalloc_bin.startswith(pref):
            raise ValueError(f"refusing forbidden pinalloc binary path {pinalloc_bin!r}")
    base = Path(pinalloc_bin).name.lower()
    if base in FORBIDDEN_REMOTE_BASENAMES or base == "esp.img":
        raise ValueError(f"refusing protected image/partition path as pinalloc_bin: {pinalloc_bin!r}")
    return pinalloc_bin


def validate_local_pinalloc_elf(path: Path) -> str:
    """Verify a local pinalloc binary is an ELF64 little-endian AArch64 executable and return SHA-256."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"local pinalloc binary not found or symlink: {path}")
    data = path.read_bytes()
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError(f"local pinalloc binary is not a valid 64-bit little-endian ELF: {path}")
    e_machine = struct.unpack_from("<H", data, 18)[0]
    if e_machine != 183:  # EM_AARCH64
        raise ValueError(f"local pinalloc binary is not AArch64 ELF (e_machine={e_machine}): {path}")
    return hashlib.sha256(data).hexdigest()


def find_aarch64_clang(explicit_clang: str | None = None, *, env: dict[str, str] | None = None) -> str | None:
    """Locate a clang binary with lld available for freestanding aarch64-linux-gnu compilation."""
    environ = env if env is not None else os.environ
    candidates: list[str] = []
    if explicit_clang:
        candidates.append(explicit_clang)
    env_cc = environ.get("ZIZHAN_PINALLOC_CLANG")
    if env_cc:
        candidates.append(env_cc)
    candidates.extend([
        "/opt/homebrew/opt/llvm/bin/clang",
        "/usr/local/opt/llvm/bin/clang",
    ])
    which_cc = shutil.which("clang")
    if which_cc:
        candidates.append(which_cc)
    if Path("/usr/bin/clang").is_file():
        candidates.append("/usr/bin/clang")

    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        cc_path = Path(cand)
        if not cc_path.is_file():
            continue
        has_lld = (
            (cc_path.parent / "ld.lld").is_file()
            or (cc_path.parent / "lld").is_file()
            or shutil.which("ld.lld") is not None
            or shutil.which("lld") is not None
        )
        if has_lld:
            return str(cc_path)
    return None


def build_local_pinalloc(
    out_path: Path,
    *,
    pinalloc_src: Path = PINALLOC_SOURCE_PATH,
    clang_bin: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[Path, str] | None:
    """Cross-compile freestanding aarch64-linux-gnu static pinalloc from source when clang+lld exist."""
    if not pinalloc_src.is_file():
        return None
    cc = find_aarch64_clang(clang_bin, env=env)
    if cc is None:
        if clang_bin:
            raise RuntimeError(f"requested clang {clang_bin!r} lacks lld for aarch64-linux-gnu build")
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        cc,
        "--target=aarch64-linux-gnu",
        "-static",
        "-nostdlib",
        "-ffreestanding",
        "-fno-stack-protector",
        "-O2",
        "-fuse-ld=lld",
        "-o",
        str(out_path),
        str(pinalloc_src),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if res.returncode != 0:
        if clang_bin:
            detail = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"failed to compile pinalloc with {cc}: {detail}")
        return None
    sha256 = validate_local_pinalloc_elf(out_path)
    return out_path, sha256


def resolve_or_build_local_pinalloc(
    tmp_dir: Path,
    *,
    local_pinalloc_bin: Path | None = None,
    pinalloc_src: Path = PINALLOC_SOURCE_PATH,
    clang_bin: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[Path, str, str] | None:
    """Resolve an explicit/prebuilt pinalloc binary or compile the latest one from pinalloc.c."""
    environ = env if env is not None else os.environ
    explicit = local_pinalloc_bin
    if explicit is None:
        env_bin = environ.get("ZIZHAN_PINALLOC_BIN", "").strip()
        if env_bin:
            explicit = Path(env_bin)
    if explicit is not None:
        sha256 = validate_local_pinalloc_elf(explicit)
        return explicit, sha256, "explicit"

    built = build_local_pinalloc(
        tmp_dir / "pinalloc",
        pinalloc_src=pinalloc_src,
        clang_bin=clang_bin,
        env=environ,
    )
    if built is not None:
        return built[0], built[1], "compiled"

    zizhan_src = environ.get("ZIZHAN_SRC", "").strip()
    if zizhan_src:
        fallback = Path(zizhan_src) / "work" / "uat11-m4-slice-rehearsal" / "pinalloc"
        if fallback.is_file() and not fallback.is_symlink():
            try:
                sha256 = validate_local_pinalloc_elf(fallback)
                return fallback, sha256, "prebuilt-work"
            except ValueError:
                pass
    return None


def parse_df_pk_available_bytes(raw: str) -> int:
    """Parse `df -Pk /data` output and return Available space in bytes."""
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("Filesystem"):
            continue
        parts = s.split()
        if len(parts) >= 6 and parts[1].isdigit() and parts[2].isdigit() and parts[3].isdigit():
            return int(parts[3]) * 1024
    raise RuntimeError(f"failed to parse df -Pk output: {raw!r}")


def _is_fragmented_alloc_error(exc: BaseException) -> bool:
    msg = str(exc)
    return "ERR fragmented" in msg or "PINNED_RAW_FRAGMENTED" in msg


def parse_pinalloc_output(raw: str) -> dict[str, Any]:
    """Parse `pinalloc map` or `pinalloc create` stdout into structured pin/size/extents."""
    pin_val: int | None = None
    size_val: int | None = None
    extents: list[dict[str, int]] = []
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("ERR "):
            raise ValueError(f"pinalloc failed: {line}")
        mh = PINALLOC_HEADER_RE.match(line)
        if mh:
            pin_val = int(mh.group(1))
            size_val = int(mh.group(2))
            continue
        if line.startswith("EXT "):
            parts = line.split()
            if len(parts) != 5 or not all(p.isdigit() for p in parts[1:]):
                raise ValueError(f"malformed pinalloc EXT line: {line!r}")
            extents.append({
                "logical": int(parts[1]),
                "physical": int(parts[2]),
                "length": int(parts[3]),
                "flags": int(parts[4]),
            })
    if pin_val is None or size_val is None:
        raise ValueError(f"missing pin=N size=S header in pinalloc output: {raw!r}")
    return {"pin": pin_val, "size": size_val, "extents": extents}


def validate_pinned_contiguous_extents(pin_info: dict[str, Any], total_size: int) -> tuple[int, int]:
    """Verify pin >= 1, exact single contiguous physical span [phys0, phys0 + total_size), 1 MiB alignment."""
    if isinstance(total_size, bool) or not isinstance(total_size, int) or total_size <= 0 or (total_size % MIB) != 0:
        raise ValueError(f"PINNED_RAW_ALIGNMENT: total_size {total_size} must be positive and 1 MiB aligned")
    pin_val = pin_info.get("pin")
    if not isinstance(pin_val, int) or isinstance(pin_val, bool) or pin_val < 1:
        raise ValueError(f"PINNED_RAW_UNPINNED: target file is not F2FS-pinned (pin={pin_val!r})")
    size_val = pin_info.get("size")
    if not isinstance(size_val, int) or isinstance(size_val, bool) or size_val != total_size:
        raise ValueError(
            f"PINNED_RAW_SIZE_MISMATCH: remote pinned file size {size_val!r} != expected {total_size}"
        )
    extents = pin_info.get("extents")
    if not isinstance(extents, list) or not extents:
        raise ValueError("PINNED_RAW_NO_EXTENTS: pinalloc reported zero extents")
    if len(extents) != 1:
        # Check whether this is multi-extent fragmented or split; require one single contiguous extent.
        raise ValueError(
            f"PINNED_RAW_FRAGMENTED: expected 1 contiguous extent, got {len(extents)} extents"
        )
    ext = extents[0]
    logical = ext["logical"]
    phys0 = ext["physical"]
    length = ext["length"]
    flags = ext["flags"]
    if (flags & PINALLOC_BAD_EXTENT_FLAGS) != 0:
        raise ValueError(f"PINNED_RAW_BAD_EXTENT_FLAGS: flags=0x{flags:x}")
    if logical != 0 or length != total_size:
        raise ValueError(
            f"PINNED_RAW_EXTENT_COVERAGE: extent logical={logical} length={length} != [0, {total_size})"
        )
    if phys0 < MIB or (phys0 % MIB) != 0:
        raise ValueError(
            f"PINNED_RAW_ALIGNMENT: physical offset {phys0} (0x{phys0:x}) must be >= {MIB} and 1 MiB aligned"
        )
    return phys0, phys0 + total_size


def assert_raw_bounds(
    phys: int,
    length: int,
    bounds: tuple[int, int] | None,
    *,
    label: str = "raw",
) -> None:
    """Hard-enforce that every raw userdata read/write stays inside BOUNDS=[phys0, phys0 + total_size)."""
    if (
        bounds is None
        or len(bounds) != 2
        or bounds[0] < MIB
        or bounds[1] <= bounds[0]
        or (bounds[0] % MIB) != 0
        or (bounds[1] % MIB) != 0
    ):
        raise ValueError(f"PINNED_RAW_BOUNDS_VIOLATION ({label}): invalid bounds {bounds!r}")
    if (
        isinstance(phys, bool)
        or not isinstance(phys, int)
        or isinstance(length, bool)
        or not isinstance(length, int)
        or length <= 0
        or (phys % MIB) != 0
        or (length % MIB) != 0
    ):
        raise ValueError(
            f"PINNED_RAW_BOUNDS_VIOLATION ({label}): unaligned or invalid range phys={phys!r} len={length!r}"
        )
    if phys < bounds[0] or phys + length > bounds[1]:
        raise ValueError(
            f"PINNED_RAW_BOUNDS_VIOLATION ({label}): [{phys:#x}, {phys + length:#x}) "
            f"outside allowed bounds [{bounds[0]:#x}, {bounds[1]:#x})"
        )
    if BOUNDS is not None and (phys < BOUNDS[0] or phys + length > BOUNDS[1]):
        raise ValueError(
            f"PINNED_RAW_BOUNDS_VIOLATION ({label}): [{phys:#x}, {phys + length:#x}) "
            f"outside active BOUNDS [{BOUNDS[0]:#x}, {BOUNDS[1]:#x})"
        )


def _is_attended_authorized(allow_attended: bool, env: dict[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    return bool(allow_attended) and environ.get("ZIZHAN_USER_PRESENT") == "yes"


def preflight_local_esp_image(
    img_path: Path,
    *,
    strict_macho: bool = True,
    allow_attended: bool = False,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate local FAT32 esp.img integrity, 4K alignment, and unattended silence gate."""
    stage = _load_esp_stage()
    if img_path.is_symlink() or not img_path.is_file():
        raise ValueError(f"local ESP image not found or symlink: {img_path}")
    size_bytes = img_path.stat().st_size
    if size_bytes <= 0 or (size_bytes % ALIGNMENT_BYTES) != 0:
        raise ValueError(f"local ESP image size {size_bytes} must be positive and 4096-byte aligned")

    attended_ok = _is_attended_authorized(allow_attended, env=env)
    if allow_attended and not attended_ok:
        # Caller requested --allow-attended without ZIZHAN_USER_PRESENT=yes; still enforce unattended gate!
        pass

    vfat = stage.verify_fat32_esp_image(
        img_path,
        strict_macho=strict_macho,
        check_unattended=True,
        require_explicit_dry_flags=False,
        allow_attended=attended_ok,
        env=env,
    )
    if not attended_ok:
        # Extra defense-in-depth: inspect embedded unixnu.toml args explicitly for forbidden flags.
        _, _, small_blobs = stage.inspect_fat32_esp_image(img_path)
        toml_text = small_blobs["EFI/UniXNU/unixnu.toml"].decode("utf-8")
        doc = stage.parse_unixnu_toml_entries(toml_text)
        for idx, ent in enumerate(doc.get("entry", [])):
            if not isinstance(ent, dict) or ent.get("type") != "xnu":
                continue
            args_str = str(ent.get("args") or "")
            tokens = [t for t in args_str.split() if t]
            guards.validate_unattended_args(
                tokens,
                attended=False,
                max_autoreset=guards.resolve_max_unattended_autoreset(env=env),
            )
            autoreset = guards.parse_strict_darwinboot_autoreset(tokens)
            if autoreset is None or autoreset == 0:
                raise ValueError(f"refusing slot[{idx}] with pong_autoreset={autoreset!r}")
    return {
        "ok": True,
        "attended_authorized": attended_ok,
        "size_bytes": size_bytes,
        "sha256": vfat["sha256"],
        "dual_slot": vfat["dual_slot"],
        "verified_files": vfat["verified_files"],
        "geometry": vfat["geometry"],
    }


def compute_local_chunk_hashes(img_path: Path, chunk_size: int = DEFAULT_CHUNK_BYTES) -> tuple[str, list[str], int]:
    """Return (whole_file_sha256, per_chunk_sha256_list, total_bytes)."""
    if chunk_size <= 0 or (chunk_size % ALIGNMENT_BYTES) != 0:
        raise ValueError(f"chunk_size {chunk_size} must be positive and 4096-byte aligned")
    whole = hashlib.sha256()
    chunks: list[str] = []
    total = 0
    with img_path.open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            whole.update(buf)
            chunks.append(hashlib.sha256(buf).hexdigest())
            total += len(buf)
    return whole.hexdigest(), chunks, total


def _http_get_json_readonly(host: str, port: int, path: str, token: str = "", timeout: float = 1.5) -> dict[str, Any]:
    """Read-only HTTP GET helper for optional :8090 / :8089 status probing."""
    url = f"http://{host}:{port}{path}"
    headers = {"Connection": "close"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw) if raw.strip().startswith("{") else {"raw": raw[:200]}
            return {"reachable": True, "status": int(resp.status), "body": body}
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except OSError:
            pass
        return {"reachable": True, "status": int(exc.code), "error": f"http_{exc.code}"}
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return {"reachable": False, "status": 0, "error": str(exc)}


def probe_lan_status(
    host: str,
    *,
    lan_rescue_port: int = DEFAULT_LAN_RESCUE_PORT,
    ipados_debug_port: int = DEFAULT_IPADOS_DEBUG_PORT,
    token: str = "",
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Read-only probe of Android :8090 LAN rescue and iPadOS :8089 debugd endpoints."""
    android = _http_get_json_readonly(host, lan_rescue_port, "/status", token=token, timeout=timeout)
    ipados = _http_get_json_readonly(host, ipados_debug_port, "/health", token=token, timeout=timeout)
    if android["reachable"] and android["status"] in (200, 401):
        detected = "android"
    elif ipados["reachable"] and ipados["status"] in (200, 401, 404):
        detected = "ipados"
    else:
        detected = "unreachable"
    return {
        "host": host,
        "detected_os": detected,
        "android_8090": android,
        "ipados_8089": ipados,
    }


def parse_filefrag_output(raw: str) -> list[dict[str, int]]:
    """Parse `filefrag -v` extent table into structured logical/physical block ranges."""
    extents: list[dict[str, int]] = []
    # Typical line: "   0:        0..   65535:   123456..  188991:  65536: last,eof"
    line_re = re.compile(
        r"^\s*\d+:\s*(\d+)\.\.\s*(\d+):\s*(\d+)\.\.\s*(\d+):\s*(\d+):"
    )
    for line in raw.splitlines():
        m = line_re.match(line)
        if not m:
            continue
        extents.append({
            "logical_start": int(m.group(1)),
            "logical_end": int(m.group(2)),
            "physical_start": int(m.group(3)),
            "physical_end": int(m.group(4)),
            "length_blocks": int(m.group(5)),
        })
    return extents


class AdbTransport:
    """Controlled ADB wrapper that enforces Pinned Extent Invariant (no rm/mv on target)."""

    def __init__(
        self,
        *,
        adb_bin: str = "adb",
        serial: str | None = None,
        use_su: bool = True,
        remote_stage_path: str = DEFAULT_REMOTE_STAGE_PATH,
        timeout_s: float = 120.0,
    ) -> None:
        self.adb_bin = adb_bin
        self.serial = serial
        self.use_su = use_su
        self.remote_stage_path = remote_stage_path
        self.timeout_s = timeout_s

    def _base_cmd(self) -> list[str]:
        cmd = [self.adb_bin]
        if self.serial:
            cmd.extend(["-s", self.serial])
        return cmd

    def _run(self, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = self._base_cmd() + args
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=False,
        )
        if check and res.returncode != 0:
            err_parts = [p for p in ((res.stderr or "").strip(), (res.stdout or "").strip()) if p]
            detail = " | ".join(err_parts)
            raise RuntimeError(f"adb command failed (rc={res.returncode}): {detail}")
        return res

    def _shell(self, script: str, *, privileged: bool = True, check: bool = True) -> subprocess.CompletedProcess[str]:
        if privileged and self.use_su:
            wrapped = f"su -c {shlex.quote(script)}"
        else:
            wrapped = script
        return self._run(["shell", wrapped], check=check)

    def _run_bytes(
        self,
        args: list[str],
        *,
        data: bytes | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        cmd = self._base_cmd() + args
        res = subprocess.run(
            cmd,
            input=data,
            capture_output=True,
            timeout=self.timeout_s,
            check=False,
        )
        if check and res.returncode != 0:
            detail = (res.stderr or res.stdout or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"adb command failed (rc={res.returncode}): {detail}")
        return res

    def _shell_bytes(
        self,
        script: str,
        *,
        data: bytes | None = None,
        privileged: bool = True,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        if privileged and self.use_su:
            wrapped = f"su -c {shlex.quote(script)}"
        else:
            wrapped = script
        return self._run_bytes(["shell", "-T", wrapped], data=data, check=check)

    def _assert_no_destructive_target_op(self, script: str, target_path: str) -> None:
        # Defense-in-depth invariant: never rm, mv, or unlink the pinned target file.
        for verb in ("rm ", "mv ", "unlink "):
            if verb in script and target_path in script:
                raise RuntimeError(f"PINNED_EXTENT_VIOLATION: refusing {verb.strip()} on {target_path}")

    def stat_remote(self, remote_path: str) -> dict[str, Any]:
        q = shlex.quote(remote_path)
        script = f"if [ -f {q} ]; then stat -c '%i %s' {q}; else echo MISSING; fi"
        res = self._shell(script, privileged=True, check=True)
        out = res.stdout.strip().splitlines()
        line = out[-1].strip() if out else ""
        if line == "MISSING" or not line:
            return {"exists": False, "inode": None, "size_bytes": 0}
        parts = line.split()
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            raise RuntimeError(f"unexpected stat output for {remote_path}: {line!r}")
        return {"exists": True, "inode": int(parts[0]), "size_bytes": int(parts[1])}

    def query_extents(self, remote_path: str) -> dict[str, Any]:
        q = shlex.quote(remote_path)
        script = f"if command -v filefrag >/dev/null 2>&1; then filefrag -v {q}; else echo NO_FILEFRAG; fi"
        res = self._shell(script, privileged=True, check=False)
        if res.returncode != 0 or "NO_FILEFRAG" in res.stdout:
            return {"available": False, "extents": []}
        extents = parse_filefrag_output(res.stdout)
        return {"available": True, "extent_count": len(extents), "extents": extents}

    def preallocate_remote(self, remote_path: str, total_size: int) -> dict[str, Any]:
        if total_size <= 0 or (total_size % ALIGNMENT_BYTES) != 0:
            raise ValueError(f"preallocate size {total_size} must be positive and 4096-aligned")
        parent = str(Path(remote_path).parent)
        q_parent = shlex.quote(parent)
        q_target = shlex.quote(remote_path)
        blocks_4k = total_size // ALIGNMENT_BYTES
        script = (
            f"mkdir -p {q_parent} && "
            f"if [ -e {q_target} ]; then echo ALREADY_EXISTS >&2; exit 2; fi && "
            f"(fallocate -l {total_size} {q_target} 2>/dev/null || "
            f"dd if=/dev/zero of={q_target} bs={ALIGNMENT_BYTES} count={blocks_4k} conv=fsync 2>/dev/null) && "
            f"chmod 0644 {q_target} && sync"
        )
        self._assert_no_destructive_target_op(script, remote_path)
        self._shell(script, privileged=True, check=True)
        st = self.stat_remote(remote_path)
        if not st["exists"] or st["size_bytes"] != total_size:
            raise RuntimeError(
                f"preallocate verification failed on {remote_path}: got size={st['size_bytes']} != {total_size}"
            )
        return st

    def remote_chunk_hashes(self, remote_path: str, total_size: int, chunk_size: int = DEFAULT_CHUNK_BYTES) -> list[str]:
        num_chunks = (total_size + chunk_size - 1) // chunk_size
        q_target = shlex.quote(remote_path)
        script = (
            f"i=0; while [ $i -lt {num_chunks} ]; do "
            f"h=$(dd if={q_target} bs={chunk_size} skip=$i count=1 2>/dev/null | sha256sum | cut -d' ' -f1); "
            f"echo \"$i $h\"; i=$((i + 1)); done"
        )
        self._assert_no_destructive_target_op(script, remote_path)
        res = self._shell(script, privileged=True, check=True)
        hashes: dict[int, str] = {}
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[0].isdigit() and SHA256_HEX_RE.fullmatch(parts[1].lower()):
                hashes[int(parts[0])] = parts[1].lower()
        if len(hashes) != num_chunks:
            raise RuntimeError(
                f"remote chunk hash scan incomplete: got {len(hashes)} / {num_chunks} chunks"
            )
        return [hashes[i] for i in range(num_chunks)]

    def remote_file_sha256(self, remote_path: str) -> str:
        q_target = shlex.quote(remote_path)
        res = self._shell(f"sha256sum {q_target}", privileged=True, check=True)
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if parts and SHA256_HEX_RE.fullmatch(parts[0].lower()):
                return parts[0].lower()
        raise RuntimeError(f"failed to parse remote sha256sum output: {res.stdout!r}")

    def pull_chunk(
        self,
        remote_path: str,
        chunk_idx: int,
        chunk_bytes: int,
        local_dst: Path,
        chunk_size: int = DEFAULT_CHUNK_BYTES,
    ) -> None:
        q_target = shlex.quote(remote_path)
        q_stage = shlex.quote(self.remote_stage_path)
        if chunk_bytes == chunk_size:
            script = f"dd if={q_target} of={q_stage} bs={chunk_size} skip={chunk_idx} count=1 2>/dev/null"
        else:
            skip_4k = chunk_idx * (chunk_size // ALIGNMENT_BYTES)
            cnt_4k = chunk_bytes // ALIGNMENT_BYTES
            script = f"dd if={q_target} of={q_stage} bs={ALIGNMENT_BYTES} skip={skip_4k} count={cnt_4k} 2>/dev/null"
        self._assert_no_destructive_target_op(script, remote_path)
        self._shell(script, privileged=True, check=True)
        self._run(["pull", self.remote_stage_path, str(local_dst)], check=True)
        if local_dst.stat().st_size != chunk_bytes:
            raise RuntimeError(
                f"pulled backup chunk {chunk_idx} size {local_dst.stat().st_size} != expected {chunk_bytes}"
            )

    def write_chunk_in_place(
        self,
        local_chunk_path: Path,
        remote_path: str,
        chunk_idx: int,
        chunk_bytes: int,
        chunk_size: int = DEFAULT_CHUNK_BYTES,
    ) -> None:
        self._run(["push", str(local_chunk_path), self.remote_stage_path], check=True)
        q_stage = shlex.quote(self.remote_stage_path)
        q_target = shlex.quote(remote_path)
        if chunk_bytes == chunk_size:
            script = (
                f"dd if={q_stage} of={q_target} bs={chunk_size} seek={chunk_idx} count=1 "
                "conv=notrunc,fsync 2>/dev/null"
            )
        else:
            if (chunk_bytes % ALIGNMENT_BYTES) != 0:
                raise ValueError(f"tail chunk size {chunk_bytes} is not 4096-byte aligned")
            seek_4k = chunk_idx * (chunk_size // ALIGNMENT_BYTES)
            cnt_4k = chunk_bytes // ALIGNMENT_BYTES
            script = (
                f"dd if={q_stage} of={q_target} bs={ALIGNMENT_BYTES} seek={seek_4k} count={cnt_4k} "
                "conv=notrunc,fsync 2>/dev/null"
            )
        self._assert_no_destructive_target_op(script, remote_path)
        self._shell(script, privileged=True, check=True)

    def cleanup_stage_file(self) -> None:
        q_stage = shlex.quote(self.remote_stage_path)
        self._shell(f"rm -f {q_stage}", privileged=True, check=False)

    def query_data_free_bytes(self, df_path: str = "/data") -> int:
        _validate_safe_android_path(df_path, "df_path")
        q_df = shlex.quote(df_path)
        res = self._shell(f"df -Pk {q_df}", privileged=True, check=True)
        return parse_df_pk_available_bytes(res.stdout)

    def probe_remote_pinalloc(
        self,
        pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
    ) -> dict[str, Any]:
        validate_pinalloc_binary_path(pinalloc_bin)
        q_pin = shlex.quote(pinalloc_bin)
        script = (
            f"if [ -x {q_pin} ]; then "
            f"h=$(sha256sum {q_pin} 2>/dev/null | cut -d' ' -f1); "
            f"v=$({q_pin} --version 2>&1 || true); "
            f"printf 'EXISTS %s %s\\n' \"$h\" \"$v\"; "
            f"else echo MISSING; fi"
        )
        res = self._shell(script, privileged=True, check=True)
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        line = lines[-1] if lines else ""
        if line == "MISSING" or not line:
            return {
                "exists": False,
                "sha256": None,
                "version_output": "",
                "up_to_date_caps": False,
            }
        if not line.startswith("EXISTS "):
            raise RuntimeError(f"unexpected pinalloc probe output for {pinalloc_bin}: {res.stdout!r}")
        rest = line[len("EXISTS "):].strip()
        parts = rest.split(None, 1)
        sha = parts[0].lower() if parts and SHA256_HEX_RE.fullmatch(parts[0].lower()) else None
        ver_out = parts[1].strip() if len(parts) > 1 else ("" if sha else rest)
        up_to_date_caps = all(cap in ver_out for cap in PINALLOC_REQUIRED_CAPS)
        return {
            "exists": True,
            "sha256": sha,
            "version_output": ver_out,
            "up_to_date_caps": up_to_date_caps,
        }

    def ensure_remote_pinalloc(
        self,
        pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
        *,
        local_bin: Path | None = None,
        local_sha256: str | None = None,
        local_source: str | None = None,
    ) -> dict[str, Any]:
        validate_pinalloc_binary_path(pinalloc_bin)
        before = self.probe_remote_pinalloc(pinalloc_bin)
        need_deploy = False
        reason = "already_current"
        if not before["exists"]:
            need_deploy = True
            reason = "missing"
        elif not before["up_to_date_caps"]:
            need_deploy = True
            reason = "outdated_caps"
        elif local_sha256 and before["sha256"] != local_sha256:
            need_deploy = True
            reason = "sha256_mismatch"

        if not need_deploy:
            return {
                "upgraded": False,
                "reason": reason,
                "source": local_source,
                "sha256": before["sha256"],
                "version_output": before["version_output"],
            }

        if local_bin is None:
            if not before["exists"]:
                raise RuntimeError(
                    f"PINALLOC_MISSING: {pinalloc_bin} missing on device and no local pinalloc binary available"
                )
            if not before["up_to_date_caps"]:
                raise RuntimeError(
                    f"PINALLOC_OUTDATED: {pinalloc_bin} lacks {'/'.join(PINALLOC_REQUIRED_CAPS)} "
                    f"(got {before['version_output']!r}); pass --local-pinalloc or install clang+lld"
                )
            return {
                "upgraded": False,
                "reason": "kept_remote_capable",
                "source": None,
                "sha256": before["sha256"],
                "version_output": before["version_output"],
            }

        want_sha = local_sha256 or validate_local_pinalloc_elf(local_bin)
        stage_path = DEFAULT_PINALLOC_STAGE_PATH
        tmp_install = f"{pinalloc_bin}.tmp"
        q_stage = shlex.quote(stage_path)
        q_tmp = shlex.quote(tmp_install)
        q_pin = shlex.quote(pinalloc_bin)
        q_parent = shlex.quote(str(Path(pinalloc_bin).parent))
        self._shell(f"rm -f {q_stage}", privileged=True, check=False)
        self._run(["push", str(local_bin), stage_path], check=True)
        install_script = (
            f"mkdir -p {q_parent} && "
            f"cp {q_stage} {q_tmp} && "
            f"chmod 755 {q_tmp} && "
            f"mv -f {q_tmp} {q_pin} && "
            f"rm -f {q_stage}"
        )
        try:
            self._shell(install_script, privileged=True, check=True)
        finally:
            self._shell(f"rm -f {q_stage} {q_tmp}", privileged=True, check=False)

        after = self.probe_remote_pinalloc(pinalloc_bin)
        if not after["exists"] or after["sha256"] != want_sha or not after["up_to_date_caps"]:
            raise RuntimeError(
                f"PINALLOC_DEPLOY_VERIFY_FAILED: after pushing {local_bin} to {pinalloc_bin}, "
                f"got sha={after['sha256']!r} (want {want_sha!r}) ver={after['version_output']!r}"
            )
        return {
            "upgraded": True,
            "reason": reason,
            "source": local_source,
            "sha256_before": before["sha256"],
            "sha256": after["sha256"],
            "version_output": after["version_output"],
        }

    def pinalloc_create_spacer(
        self,
        spacer_path: str,
        spacer_bytes: int,
        *,
        pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
        allow_non_hackios_dir: bool = False,
    ) -> dict[str, Any]:
        validate_esp_spacer_path(spacer_path, allow_non_hackios_dir=allow_non_hackios_dir)
        validate_pinalloc_binary_path(pinalloc_bin)
        if isinstance(spacer_bytes, bool) or not isinstance(spacer_bytes, int) or spacer_bytes <= 0 or (spacer_bytes % MIB) != 0:
            raise ValueError(f"spacer size {spacer_bytes} must be positive and 1 MiB aligned")
        parent = str(Path(spacer_path).parent)
        q_parent = shlex.quote(parent)
        q_spacer = shlex.quote(spacer_path)
        q_pin = shlex.quote(pinalloc_bin)
        script = (
            f"mkdir -p {q_parent} && chmod 700 {q_parent} && "
            f"rm -f {q_spacer} && {q_pin} create --allow-fragmented {q_spacer} {spacer_bytes}"
        )
        res = self._shell(script, privileged=True, check=True)
        parsed = parse_pinalloc_output(res.stdout)
        return {"exists": True, **parsed}

    def remove_esp_spacer(
        self,
        spacer_path: str,
        *,
        allow_non_hackios_dir: bool = False,
    ) -> None:
        validate_esp_spacer_path(spacer_path, allow_non_hackios_dir=allow_non_hackios_dir)
        q_spacer = shlex.quote(spacer_path)
        self._shell(f"rm -f {q_spacer} && sync", privileged=True, check=False)

    def pinalloc_map(
        self,
        remote_path: str,
        *,
        pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
    ) -> dict[str, Any]:
        _validate_safe_android_path(remote_path, "remote_path")
        _validate_safe_android_path(pinalloc_bin, "pinalloc_bin")
        q_target = shlex.quote(remote_path)
        q_pin = shlex.quote(pinalloc_bin)
        script = f"if [ -e {q_target} ]; then {q_pin} map {q_target}; else echo MISSING; fi"
        self._assert_no_destructive_target_op(script, remote_path)
        res = self._shell(script, privileged=True, check=True)
        out = res.stdout.strip()
        if out == "MISSING" or not out:
            return {"exists": False, "pin": 0, "size": 0, "extents": []}
        parsed = parse_pinalloc_output(out)
        return {"exists": True, **parsed}

    def pinalloc_create(
        self,
        remote_path: str,
        total_size: int,
        *,
        recreate_unpinned: bool = False,
        pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
        allow_non_hackios_dir: bool = False,
    ) -> dict[str, Any]:
        validate_pinned_raw_target(remote_path, allow_non_hackios_dir=allow_non_hackios_dir)
        _validate_safe_android_path(pinalloc_bin, "pinalloc_bin")
        if isinstance(total_size, bool) or not isinstance(total_size, int) or total_size <= 0 or (total_size % MIB) != 0:
            raise ValueError(f"pinalloc create size {total_size} must be positive and 1 MiB aligned")
        parent = str(Path(remote_path).parent)
        q_parent = shlex.quote(parent)
        q_target = shlex.quote(remote_path)
        q_pin = shlex.quote(pinalloc_bin)
        if recreate_unpinned:
            # Strictly guarded: only allowed on verified esp.img path when existing file is unpinned/fragmented.
            if Path(remote_path).name != "esp.img":
                raise RuntimeError(f"PINNED_RAW_FORBIDDEN_RECREATE: refusing recreate on {remote_path}")
            script = (
                f"mkdir -p {q_parent} && chmod 700 {q_parent} && "
                f"rm -f {q_target} && {q_pin} create {q_target} {total_size}"
            )
        else:
            script = (
                f"mkdir -p {q_parent} && chmod 700 {q_parent} && "
                f"{q_pin} create {q_target} {total_size}"
            )
            self._assert_no_destructive_target_op(script, remote_path)
        res = self._shell(script, privileged=True, check=True)
        parsed = parse_pinalloc_output(res.stdout)
        return {"exists": True, **parsed}

    def raw_chunk_hashes(
        self,
        userdata_dev: str,
        phys0: int,
        total_size: int,
        *,
        bounds: tuple[int, int],
        chunk_size: int = DEFAULT_CHUNK_BYTES,
    ) -> list[str]:
        validate_userdata_block_device(userdata_dev)
        assert_raw_bounds(phys0, total_size, bounds, label="raw_chunk_hashes")
        if chunk_size <= 0 or (chunk_size % MIB) != 0 or (total_size % chunk_size) != 0:
            raise ValueError(
                f"PINNED_RAW_ALIGNMENT: chunk_size={chunk_size} must be 1 MiB aligned and divide total_size={total_size}"
            )
        num_chunks = total_size // chunk_size
        base_mib = phys0 // MIB
        chunk_mib = chunk_size // MIB
        q_dev = shlex.quote(userdata_dev)
        script = (
            f"i=0; while [ $i -lt {num_chunks} ]; do "
            f"skip=$(( {base_mib} + i * {chunk_mib} )); "
            f"h=$(dd if={q_dev} bs={MIB} skip=$skip count={chunk_mib} 2>/dev/null | sha256sum | cut -d' ' -f1); "
            f"echo \"$i $h\"; i=$((i + 1)); done"
        )
        res = self._shell(script, privileged=True, check=True)
        hashes: dict[int, str] = {}
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[0].isdigit() and SHA256_HEX_RE.fullmatch(parts[1].lower()):
                hashes[int(parts[0])] = parts[1].lower()
        if len(hashes) != num_chunks:
            raise RuntimeError(
                f"raw userdata chunk hash scan incomplete: got {len(hashes)} / {num_chunks} chunks"
            )
        return [hashes[i] for i in range(num_chunks)]

    def raw_read_chunk(
        self,
        userdata_dev: str,
        phys: int,
        chunk_bytes: int,
        local_dst: Path,
        *,
        bounds: tuple[int, int],
    ) -> None:
        validate_userdata_block_device(userdata_dev)
        assert_raw_bounds(phys, chunk_bytes, bounds, label="raw_read_chunk")
        skip_mib = phys // MIB
        cnt_mib = chunk_bytes // MIB
        q_dev = shlex.quote(userdata_dev)
        script = f"dd if={q_dev} bs={MIB} skip={skip_mib} count={cnt_mib} 2>/dev/null | gzip -1"
        res = self._shell_bytes(script, data=None, privileged=True, check=True)
        raw = gzip.decompress(res.stdout)
        if len(raw) != chunk_bytes:
            raise RuntimeError(
                f"raw backup chunk at {phys:#x} size {len(raw)} != expected {chunk_bytes}"
            )
        local_dst.write_bytes(raw)

    def raw_write_chunk(
        self,
        userdata_dev: str,
        phys: int,
        data: bytes,
        *,
        bounds: tuple[int, int],
        label: str = "raw_chunk",
        verify_readback: bool = True,
    ) -> str:
        validate_userdata_block_device(userdata_dev)
        assert_raw_bounds(phys, len(data), bounds, label=label)
        seek_mib = phys // MIB
        cnt_mib = len(data) // MIB
        q_dev = shlex.quote(userdata_dev)
        want = hashlib.sha256(data).hexdigest()
        payload = gzip.compress(data, compresslevel=1)
        write_script = (
            f"gzip -dc | dd of={q_dev} bs={MIB} seek={seek_mib} count={cnt_mib} conv=fsync 2>/dev/null"
        )
        self._shell_bytes(write_script, data=payload, privileged=True, check=True)
        if not verify_readback:
            return want
        rb_res = self._shell(
            f"dd if={q_dev} bs={MIB} skip={seek_mib} count={cnt_mib} 2>/dev/null | sha256sum",
            privileged=True,
            check=True,
        )
        got = ""
        for line in rb_res.stdout.splitlines():
            parts = line.strip().split()
            if parts and SHA256_HEX_RE.fullmatch(parts[0].lower()):
                got = parts[0].lower()
                break
        if not got:
            raise RuntimeError(f"{label}: malformed raw chunk readback sha256 at {phys:#x}: {rb_res.stdout!r}")
        if got != want:
            raise ValueError(
                f"RAW_CHUNK_READBACK_MISMATCH ({label}): phys={phys:#x} got={got} != want={want}"
            )
        return got

    def raw_region_sha256(
        self,
        userdata_dev: str,
        phys0: int,
        total_size: int,
        *,
        bounds: tuple[int, int],
    ) -> str:
        validate_userdata_block_device(userdata_dev)
        assert_raw_bounds(phys0, total_size, bounds, label="raw_region_sha256")
        skip_mib = phys0 // MIB
        cnt_mib = total_size // MIB
        q_dev = shlex.quote(userdata_dev)
        res = self._shell(
            f"sync; dd if={q_dev} bs={MIB} skip={skip_mib} count={cnt_mib} 2>/dev/null | sha256sum",
            privileged=True,
            check=True,
        )
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if parts and SHA256_HEX_RE.fullmatch(parts[0].lower()):
                return parts[0].lower()
        raise RuntimeError(f"failed to parse raw userdata sha256sum output: {res.stdout!r}")


def _extract_chunk_to_file(img_path: Path, offset: int, length: int, dst: Path) -> None:
    with img_path.open("rb") as src, dst.open("wb") as out:
        src.seek(offset)
        data = src.read(length)
        if len(data) != length:
            raise ValueError(f"short read on {img_path.name} at offset {offset} (got {len(data)} != {length})")
        out.write(data)


def _read_chunk_bytes(img_path: Path, offset: int, length: int) -> bytes:
    with img_path.open("rb") as src:
        src.seek(offset)
        data = src.read(length)
        if len(data) != length:
            raise ValueError(f"short read on {img_path.name} at offset {offset} (got {len(data)} != {length})")
        return data


def _allocate_contiguous_esp_with_spacer(
    *,
    transport: AdbTransport,
    remote_path: str,
    total_size: int,
    recreate_existing: bool,
    allow_spacer_retry: bool,
    pinalloc_bin: str,
    allow_non_hackios_dir: bool,
    spacer_ladder_gib: Sequence[int] = DEFAULT_SPACER_LADDER_GIB,
    spacer_min_headroom_bytes: int = DEFAULT_SPACER_MIN_HEADROOM_BYTES,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Allocate a contiguous pinned esp.img, escalating through temporary .esp-spacer.tmp on fragmentation."""
    validate_pinned_raw_target(remote_path, allow_non_hackios_dir=allow_non_hackios_dir)
    spacer_attempts: list[dict[str, Any]] = []
    try:
        cand = transport.pinalloc_create(
            remote_path,
            total_size,
            recreate_unpinned=recreate_existing,
            pinalloc_bin=pinalloc_bin,
            allow_non_hackios_dir=allow_non_hackios_dir,
        )
        validate_pinned_contiguous_extents(cand, total_size)
        return cand, spacer_attempts
    except (RuntimeError, ValueError) as exc:
        if not (allow_spacer_retry and _is_fragmented_alloc_error(exc) and Path(remote_path).name == "esp.img"):
            raise

    ladder = [int(g) for g in spacer_ladder_gib]
    if not ladder or any(g <= 0 for g in ladder):
        raise ValueError(f"invalid spacer_ladder_gib: {spacer_ladder_gib!r}")
    spacer_path = (
        DEFAULT_ESP_SPACER_PATH
        if not allow_non_hackios_dir
        else str(Path(remote_path).parent / ".esp-spacer.tmp")
    )
    validate_esp_spacer_path(spacer_path, allow_non_hackios_dir=allow_non_hackios_dir)

    try:
        for spacer_gib in ladder:
            spacer_bytes = spacer_gib * GIB
            # Reclaim any spacer from an earlier rung before measuring /data free headroom.
            transport.remove_esp_spacer(spacer_path, allow_non_hackios_dir=allow_non_hackios_dir)
            avail_bytes = transport.query_data_free_bytes("/data")
            required_free = spacer_bytes + spacer_min_headroom_bytes
            if avail_bytes < required_free:
                raise ValueError(
                    f"PINNED_RAW_SPACER_INSUFFICIENT_SPACE: /data free {avail_bytes} bytes "
                    f"< required {required_free} bytes (spacer={spacer_gib} GiB + "
                    f"{spacer_min_headroom_bytes // GIB} GiB headroom)"
                )
            sp_info = transport.pinalloc_create_spacer(
                spacer_path,
                spacer_bytes,
                pinalloc_bin=pinalloc_bin,
                allow_non_hackios_dir=allow_non_hackios_dir,
            )
            attempt: dict[str, Any] = {
                "spacer_path": spacer_path,
                "spacer_gib": spacer_gib,
                "spacer_bytes": spacer_bytes,
                "data_free_bytes_before": avail_bytes,
                "spacer_extents": len(sp_info.get("extents") or []),
                "succeeded": False,
            }
            spacer_attempts.append(attempt)
            try:
                cand = transport.pinalloc_create(
                    remote_path,
                    total_size,
                    recreate_unpinned=True,
                    pinalloc_bin=pinalloc_bin,
                    allow_non_hackios_dir=allow_non_hackios_dir,
                )
                validate_pinned_contiguous_extents(cand, total_size)
            except (RuntimeError, ValueError) as exc:
                if _is_fragmented_alloc_error(exc):
                    attempt["error"] = str(exc)
                    continue
                raise
            attempt["succeeded"] = True
            return cand, spacer_attempts
        raise ValueError(
            f"PINNED_RAW_FRAGMENTED_AFTER_SPACER: could not allocate contiguous {remote_path} "
            f"after spacer ladder {ladder} GiB"
        )
    finally:
        transport.remove_esp_spacer(spacer_path, allow_non_hackios_dir=allow_non_hackios_dir)


def _sync_esp_pinned_raw(
    *,
    effective_img: Path,
    tmp_dir: Path,
    mode: str,
    remote_path: str,
    allow_non_hackios_dir: bool,
    transport: AdbTransport | None,
    chunk_size: int,
    local_sha256: str,
    local_chunk_hashes: list[str],
    total_size: int,
    preflight: dict[str, Any],
    lan_status: dict[str, Any] | None,
    init_if_missing: bool,
    recreate_unpinned: bool,
    probe_remote_in_dry_run: bool,
    backup_img: Path | None,
    snapshot_changed_chunks: bool,
    pinalloc_bin: str,
    userdata_dev: str,
    local_pinalloc_bin: Path | None = None,
    auto_deploy_pinalloc: bool = True,
    pinalloc_clang: str | None = None,
    spacer_ladder_gib: Sequence[int] = DEFAULT_SPACER_LADDER_GIB,
    spacer_min_headroom_bytes: int = DEFAULT_SPACER_MIN_HEADROOM_BYTES,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Raw userdata backend bypassing Android dm-default-key using F2FS pinned contiguous extents."""
    global BOUNDS
    validate_pinned_raw_target(remote_path, allow_non_hackios_dir=allow_non_hackios_dir)
    validate_userdata_block_device(userdata_dev)
    validate_pinalloc_binary_path(pinalloc_bin)
    if total_size <= 0 or (total_size % MIB) != 0:
        raise ValueError(f"PINNED_RAW_ALIGNMENT: total_size {total_size} must be positive and 1 MiB aligned")
    if chunk_size < MIB or (chunk_size % MIB) != 0 or (total_size % chunk_size) != 0:
        raise ValueError(
            f"PINNED_RAW_ALIGNMENT: chunk_size {chunk_size} must be >= 1 MiB, 1 MiB aligned, "
            f"and evenly divide total_size {total_size}"
        )

    num_chunks = len(local_chunk_hashes)

    if mode == "dry-run":
        result: dict[str, Any] = {
            "ok": True,
            "mode": "dry-run",
            "storage_backend": "pinned-raw",
            "writes_performed": False,
            "remote_path": remote_path,
            "userdata_dev": userdata_dev,
            "local_size_bytes": total_size,
            "local_sha256": local_sha256,
            "total_chunks": num_chunks,
            "chunk_size_bytes": chunk_size,
            "preflight": preflight,
        }
        if lan_status is not None:
            result["lan_status"] = lan_status
        if probe_remote_in_dry_run and transport is not None:
            pin_info = transport.pinalloc_map(remote_path, pinalloc_bin=pinalloc_bin)
            result["pinalloc"] = pin_info
            if pin_info["exists"]:
                try:
                    phys0, phys_end = validate_pinned_contiguous_extents(pin_info, total_size)
                except ValueError as exc:
                    result["pinned"] = False
                    result["pinned_warning"] = str(exc)
                else:
                    BOUNDS = (phys0, phys_end)
                    try:
                        rem_hashes = transport.raw_chunk_hashes(
                            userdata_dev,
                            phys0,
                            total_size,
                            bounds=(phys0, phys_end),
                            chunk_size=chunk_size,
                        )
                    finally:
                        BOUNDS = None
                    changed = [i for i in range(num_chunks) if rem_hashes[i] != local_chunk_hashes[i]]
                    result["userdata_phys_offset_bytes"] = phys0
                    result["userdata_length_bytes"] = total_size
                    result["pinned"] = True
                    result["planned_changed_chunks"] = changed
                    result["planned_changed_count"] = len(changed)
            else:
                result["pinned"] = False
                result["planned_changed_chunks"] = list(range(num_chunks))
                result["planned_changed_count"] = num_chunks
        return result

    # mode == "sync"
    if transport is None:
        transport = AdbTransport()

    if backup_img is not None:
        if backup_img.is_symlink() or not backup_img.is_file():
            raise ValueError(f"backup image not found or symlink: {backup_img}")
        if backup_img.stat().st_size != total_size:
            raise ValueError(
                f"backup image size {backup_img.stat().st_size} != local image size {total_size}"
            )

    pinalloc_deploy: dict[str, Any] | None = None
    if auto_deploy_pinalloc:
        local_resolved = resolve_or_build_local_pinalloc(
            tmp_dir,
            local_pinalloc_bin=local_pinalloc_bin,
            clang_bin=pinalloc_clang,
            env=env,
        )
        if local_resolved is not None:
            loc_path, loc_sha, loc_src = local_resolved
            pinalloc_deploy = transport.ensure_remote_pinalloc(
                pinalloc_bin,
                local_bin=loc_path,
                local_sha256=loc_sha,
                local_source=loc_src,
            )
        else:
            pinalloc_deploy = transport.ensure_remote_pinalloc(pinalloc_bin)

    pin_before = transport.pinalloc_map(remote_path, pinalloc_bin=pinalloc_bin)
    created = False
    spacer_attempts: list[dict[str, Any]] = []
    if not pin_before["exists"]:
        if not init_if_missing:
            raise ValueError(
                f"remote {remote_path} does not exist and --no-init-if-missing was specified"
            )
        pin_before, spacer_attempts = _allocate_contiguous_esp_with_spacer(
            transport=transport,
            remote_path=remote_path,
            total_size=total_size,
            recreate_existing=False,
            allow_spacer_retry=recreate_unpinned,
            pinalloc_bin=pinalloc_bin,
            allow_non_hackios_dir=allow_non_hackios_dir,
            spacer_ladder_gib=spacer_ladder_gib,
            spacer_min_headroom_bytes=spacer_min_headroom_bytes,
        )
        created = True
    else:
        try:
            validate_pinned_contiguous_extents(pin_before, total_size)
        except ValueError:
            if not recreate_unpinned:
                raise
            pin_before, spacer_attempts = _allocate_contiguous_esp_with_spacer(
                transport=transport,
                remote_path=remote_path,
                total_size=total_size,
                recreate_existing=True,
                allow_spacer_retry=True,
                pinalloc_bin=pinalloc_bin,
                allow_non_hackios_dir=allow_non_hackios_dir,
                spacer_ladder_gib=spacer_ladder_gib,
                spacer_min_headroom_bytes=spacer_min_headroom_bytes,
            )
            created = True

    phys0, phys_end = validate_pinned_contiguous_extents(pin_before, total_size)
    bounds = (phys0, phys_end)
    BOUNDS = bounds
    chunk_backups: dict[int, Path] = {}
    written_indices: list[int] = []
    transferred_bytes = 0
    try:
        # Always scan raw userdata chunks (even right after pinalloc create, because fallocated raw
        # flash blocks may retain non-zero stale data below dm-default-key).
        remote_hashes = transport.raw_chunk_hashes(
            userdata_dev,
            phys0,
            total_size,
            bounds=bounds,
            chunk_size=chunk_size,
        )
        changed_indices = [i for i in range(num_chunks) if remote_hashes[i] != local_chunk_hashes[i]]

        if not created and changed_indices and backup_img is None and snapshot_changed_chunks:
            for idx in changed_indices:
                bk_path = tmp_dir / f"raw-backup-chunk-{idx}.bin"
                transport.raw_read_chunk(
                    userdata_dev,
                    phys0 + idx * chunk_size,
                    chunk_size,
                    bk_path,
                    bounds=bounds,
                )
                chunk_backups[idx] = bk_path

        def _rollback_raw(indices: Sequence[int]) -> bool:
            if not indices or (backup_img is None and not chunk_backups):
                return False
            for r_idx in indices:
                if backup_img is not None:
                    rb_bytes = _read_chunk_bytes(backup_img, r_idx * chunk_size, chunk_size)
                elif r_idx in chunk_backups:
                    rb_bytes = chunk_backups[r_idx].read_bytes()
                else:
                    continue
                transport.raw_write_chunk(
                    userdata_dev,
                    phys0 + r_idx * chunk_size,
                    rb_bytes,
                    bounds=bounds,
                    label=f"rollback-chunk[{r_idx}]",
                    verify_readback=False,
                )
            return True

        try:
            for idx in changed_indices:
                chunk_bytes_data = _read_chunk_bytes(effective_img, idx * chunk_size, chunk_size)
                transport.raw_write_chunk(
                    userdata_dev,
                    phys0 + idx * chunk_size,
                    chunk_bytes_data,
                    bounds=bounds,
                    label=f"chunk[{idx}]",
                    verify_readback=True,
                )
                written_indices.append(idx)
                transferred_bytes += chunk_size
        except ValueError as exc:
            if "RAW_CHUNK_READBACK_MISMATCH" in str(exc):
                rb_targets = list(written_indices)
                if idx not in rb_targets:
                    rb_targets.append(idx)
                rolled_back = _rollback_raw(rb_targets)
                raise ValueError(f"{exc} (rolled_back={rolled_back})") from None
            raise

        pin_after = transport.pinalloc_map(remote_path, pinalloc_bin=pinalloc_bin)
        if not pin_after["exists"]:
            raise RuntimeError(f"PINNED_RAW_MISSING_AFTER_SYNC: {remote_path} disappeared")
        phys0_after, phys_end_after = validate_pinned_contiguous_extents(pin_after, total_size)
        if (phys0_after, phys_end_after) != bounds:
            raise RuntimeError(
                f"PINNED_RAW_EXTENT_DRIFT: extent moved [{phys0:#x},{phys_end:#x}) -> "
                f"[{phys0_after:#x},{phys_end_after:#x})"
            )

        remote_sha256 = transport.raw_region_sha256(userdata_dev, phys0, total_size, bounds=bounds)
        if remote_sha256 != local_sha256:
            rolled_back = _rollback_raw(changed_indices)
            raise ValueError(
                f"REMOTE_SHA256_MISMATCH on {remote_path} ({userdata_dev}@{phys0:#x}): "
                f"remote={remote_sha256} != local={local_sha256} (rolled_back={rolled_back})"
            )
    finally:
        BOUNDS = None

    out: dict[str, Any] = {
        "ok": True,
        "mode": "sync",
        "storage_backend": "pinned-raw",
        "writes_performed": bool(changed_indices or created),
        "created": created,
        "remote_path": remote_path,
        "userdata_dev": userdata_dev,
        "userdata_phys_offset_bytes": phys0,
        "userdata_length_bytes": total_size,
        "pinned": True,
        "local_size_bytes": total_size,
        "local_sha256": local_sha256,
        "remote_sha256": remote_sha256,
        "total_chunks": num_chunks,
        "changed_chunks": changed_indices,
        "changed_chunk_count": len(changed_indices),
        "skipped_chunk_count": num_chunks - len(changed_indices),
        "transferred_bytes": transferred_bytes,
        "pinalloc_before": pin_before,
        "pinalloc_after": pin_after,
        "pinalloc_deploy": pinalloc_deploy,
        "spacer_used": bool(spacer_attempts),
        "spacer_attempts": spacer_attempts,
        "preflight": preflight,
    }
    if lan_status is not None:
        out["lan_status"] = lan_status
    return out


def sync_esp_image(
    *,
    img_path: Path | None = None,
    esp_dir: Path | None = None,
    fat_size_mib: int = 256,
    mode: str = "dry-run",
    storage_backend: str = "vfs",
    remote_path: str = DEFAULT_REMOTE_ESP_PATH,
    allow_non_hackios_dir: bool = False,
    transport: AdbTransport | None = None,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    strict_macho: bool = True,
    allow_attended: bool = False,
    init_if_missing: bool = True,
    recreate_unpinned: bool = False,
    pinalloc_bin: str = DEFAULT_PINALLOC_BIN,
    local_pinalloc_bin: Path | None = None,
    auto_deploy_pinalloc: bool = True,
    pinalloc_clang: str | None = None,
    spacer_ladder_gib: Sequence[int] = DEFAULT_SPACER_LADDER_GIB,
    spacer_min_headroom_bytes: int = DEFAULT_SPACER_MIN_HEADROOM_BYTES,
    userdata_dev: str = DEFAULT_USERDATA_DEV,
    probe_remote_in_dry_run: bool = False,
    probe_host: str | None = None,
    lan_rescue_port: int = DEFAULT_LAN_RESCUE_PORT,
    ipados_debug_port: int = DEFAULT_IPADOS_DEBUG_PORT,
    lan_token: str = "",
    backup_img: Path | None = None,
    snapshot_changed_chunks: bool = True,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate and optionally sync esp.img in-place with Pinned Extent protection."""
    if mode not in ("dry-run", "sync"):
        raise ValueError(f"invalid mode {mode!r}; expected 'dry-run' or 'sync'")
    if storage_backend not in ("vfs", "pinned-raw"):
        raise ValueError(f"invalid storage_backend {storage_backend!r}; expected 'vfs' or 'pinned-raw'")
    if (img_path is None) == (esp_dir is None):
        raise ValueError("specify exactly one of --img or --esp-dir")
    validate_remote_target_path(remote_path, allow_non_hackios_dir=allow_non_hackios_dir)
    if storage_backend == "pinned-raw":
        validate_pinned_raw_target(remote_path, allow_non_hackios_dir=allow_non_hackios_dir)

    with tempfile.TemporaryDirectory(prefix="zizhan-esp-sync-") as td:
        tmp_dir = Path(td)
        if esp_dir is not None:
            stage = _load_esp_stage()
            effective_img = tmp_dir / "esp.img"
            stage.pack_fat32_esp_image(
                esp_dir,
                effective_img,
                fat_size_mib=fat_size_mib,
                strict_macho=strict_macho,
                verify_after_pack=True,
            )
        else:
            assert img_path is not None
            effective_img = img_path

        preflight = preflight_local_esp_image(
            effective_img,
            strict_macho=strict_macho,
            allow_attended=allow_attended,
            env=env,
        )
        local_sha256, local_chunk_hashes, total_size = compute_local_chunk_hashes(
            effective_img, chunk_size=chunk_size
        )
        num_chunks = len(local_chunk_hashes)

        lan_status = None
        if probe_host:
            lan_status = probe_lan_status(
                probe_host,
                lan_rescue_port=lan_rescue_port,
                ipados_debug_port=ipados_debug_port,
                token=lan_token,
            )

        if storage_backend == "pinned-raw":
            return _sync_esp_pinned_raw(
                effective_img=effective_img,
                tmp_dir=tmp_dir,
                mode=mode,
                remote_path=remote_path,
                allow_non_hackios_dir=allow_non_hackios_dir,
                transport=transport,
                chunk_size=chunk_size,
                local_sha256=local_sha256,
                local_chunk_hashes=local_chunk_hashes,
                total_size=total_size,
                preflight=preflight,
                lan_status=lan_status,
                init_if_missing=init_if_missing,
                recreate_unpinned=recreate_unpinned,
                probe_remote_in_dry_run=probe_remote_in_dry_run,
                backup_img=backup_img,
                snapshot_changed_chunks=snapshot_changed_chunks,
                pinalloc_bin=pinalloc_bin,
                userdata_dev=userdata_dev,
                local_pinalloc_bin=local_pinalloc_bin,
                auto_deploy_pinalloc=auto_deploy_pinalloc,
                pinalloc_clang=pinalloc_clang,
                spacer_ladder_gib=spacer_ladder_gib,
                spacer_min_headroom_bytes=spacer_min_headroom_bytes,
                env=env,
            )

        if mode == "dry-run":
            result: dict[str, Any] = {
                "ok": True,
                "mode": "dry-run",
                "writes_performed": False,
                "remote_path": remote_path,
                "local_size_bytes": total_size,
                "local_sha256": local_sha256,
                "total_chunks": num_chunks,
                "chunk_size_bytes": chunk_size,
                "preflight": preflight,
            }
            if lan_status is not None:
                result["lan_status"] = lan_status
            if probe_remote_in_dry_run and transport is not None:
                st = transport.stat_remote(remote_path)
                result["remote_stat"] = st
                if st["exists"]:
                    result["extents"] = transport.query_extents(remote_path)
                    if st["size_bytes"] == total_size:
                        rem_hashes = transport.remote_chunk_hashes(remote_path, total_size, chunk_size=chunk_size)
                        changed = [i for i in range(num_chunks) if rem_hashes[i] != local_chunk_hashes[i]]
                        result["planned_changed_chunks"] = changed
                        result["planned_changed_count"] = len(changed)
                    else:
                        result["size_mismatch_warning"] = (
                            f"remote size {st['size_bytes']} != local size {total_size}"
                        )
                else:
                    zero_sha = hashlib.sha256(b"\x00" * chunk_size).hexdigest()
                    nonzero = []
                    for i in range(num_chunks):
                        clen = min(chunk_size, total_size - i * chunk_size)
                        zsha = zero_sha if clen == chunk_size else hashlib.sha256(b"\x00" * clen).hexdigest()
                        if local_chunk_hashes[i] != zsha:
                            nonzero.append(i)
                    result["planned_changed_chunks"] = nonzero
                    result["planned_changed_count"] = len(nonzero)
            return result

        # mode == "sync"
        if transport is None:
            transport = AdbTransport()

        if backup_img is not None:
            if backup_img.is_symlink() or not backup_img.is_file():
                raise ValueError(f"backup image not found or symlink: {backup_img}")
            if backup_img.stat().st_size != total_size:
                raise ValueError(
                    f"backup image size {backup_img.stat().st_size} != local image size {total_size}"
                )

        st_before = transport.stat_remote(remote_path)
        created = False
        if not st_before["exists"]:
            if not init_if_missing:
                raise ValueError(
                    f"remote {remote_path} does not exist and --no-init-if-missing was specified"
                )
            st_before = transport.preallocate_remote(remote_path, total_size)
            created = True
            # Freshly preallocated zero-filled file: compare against zero chunk hashes.
            zero_full = hashlib.sha256(b"\x00" * chunk_size).hexdigest()
            remote_hashes = [
                zero_full
                if min(chunk_size, total_size - i * chunk_size) == chunk_size
                else hashlib.sha256(b"\x00" * min(chunk_size, total_size - i * chunk_size)).hexdigest()
                for i in range(num_chunks)
            ]
        else:
            if st_before["size_bytes"] != total_size:
                raise ValueError(
                    f"PINNED_EXTENT_SIZE_MISMATCH: remote {remote_path} size {st_before['size_bytes']} "
                    f"!= local {total_size}; refusing destructive recreate to protect UEFI [[block_slice]]"
                )
            remote_hashes = transport.remote_chunk_hashes(remote_path, total_size, chunk_size=chunk_size)

        inode_before = st_before["inode"]
        extents_before = transport.query_extents(remote_path)
        changed_indices = [i for i in range(num_chunks) if remote_hashes[i] != local_chunk_hashes[i]]

        chunk_backups: dict[int, Path] = {}
        chunk_file = tmp_dir / "chunk.bin"
        transferred_bytes = 0
        try:
            if not created and changed_indices and backup_img is None and snapshot_changed_chunks:
                for idx in changed_indices:
                    clen = min(chunk_size, total_size - idx * chunk_size)
                    bk_path = tmp_dir / f"backup-chunk-{idx}.bin"
                    transport.pull_chunk(remote_path, idx, clen, bk_path, chunk_size=chunk_size)
                    chunk_backups[idx] = bk_path

            for idx in changed_indices:
                offset = idx * chunk_size
                clen = min(chunk_size, total_size - offset)
                _extract_chunk_to_file(effective_img, offset, clen, chunk_file)
                transport.write_chunk_in_place(chunk_file, remote_path, idx, clen, chunk_size=chunk_size)
                transferred_bytes += clen

            st_after = transport.stat_remote(remote_path)
            inode_after = st_after["inode"]
            if not st_after["exists"] or st_after["size_bytes"] != total_size:
                raise RuntimeError(
                    f"PINNED_EXTENT_SIZE_DRIFT: remote size after sync {st_after['size_bytes']} != {total_size}"
                )
            if inode_after != inode_before:
                raise RuntimeError(
                    f"PINNED_EXTENT_INODE_DRIFT: inode changed {inode_before} -> {inode_after} on {remote_path}"
                )

            remote_sha256 = transport.remote_file_sha256(remote_path)
            if remote_sha256 != local_sha256:
                rolled_back = False
                if changed_indices and (backup_img is not None or chunk_backups):
                    for idx in changed_indices:
                        offset = idx * chunk_size
                        clen = min(chunk_size, total_size - offset)
                        if backup_img is not None:
                            _extract_chunk_to_file(backup_img, offset, clen, chunk_file)
                            rb_src = chunk_file
                        else:
                            rb_src = chunk_backups[idx]
                        transport.write_chunk_in_place(rb_src, remote_path, idx, clen, chunk_size=chunk_size)
                    rolled_back = True
                raise ValueError(
                    f"REMOTE_SHA256_MISMATCH on {remote_path}: remote={remote_sha256} != local={local_sha256} "
                    f"(rolled_back={rolled_back})"
                )

            extents_after = transport.query_extents(remote_path)
        finally:
            transport.cleanup_stage_file()

        out: dict[str, Any] = {
            "ok": True,
            "mode": "sync",
            "writes_performed": bool(changed_indices or created),
            "created": created,
            "remote_path": remote_path,
            "local_size_bytes": total_size,
            "local_sha256": local_sha256,
            "remote_sha256": remote_sha256,
            "inode_before": inode_before,
            "inode_after": inode_after,
            "inode_preserved": inode_before == inode_after,
            "total_chunks": num_chunks,
            "changed_chunks": changed_indices,
            "changed_chunk_count": len(changed_indices),
            "skipped_chunk_count": num_chunks - len(changed_indices),
            "transferred_bytes": transferred_bytes,
            "extents_before": extents_before,
            "extents_after": extents_after,
            "preflight": preflight,
        }
        if lan_status is not None:
            out["lan_status"] = lan_status
        return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    src_group = ap.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--img", type=Path, help="Path to pre-packed 4K-aligned FAT32 esp.img")
    src_group.add_argument("--esp-dir", type=Path, help="Path to staged EFI/UniXNU directory (auto-packed to FAT32)")

    ap.add_argument("--mode", choices=("dry-run", "sync"), default="dry-run")
    ap.add_argument("--storage-backend", choices=("vfs", "pinned-raw"), default="vfs")
    ap.add_argument("--recreate-unpinned", action="store_true",
                    help="Under pinned-raw, recreate /data/hackios/esp.img if existing file is unpinned or fragmented")
    ap.add_argument("--pinalloc-bin", default=DEFAULT_PINALLOC_BIN)
    ap.add_argument("--local-pinalloc", type=Path, default=None,
                    help="Optional local prebuilt aarch64 pinalloc binary to push to --pinalloc-bin")
    ap.add_argument("--no-auto-deploy-pinalloc", action="store_true",
                    help="Do not auto-build/push updated pinalloc binary before pinned-raw sync")
    ap.add_argument("--pinalloc-clang", default=None,
                    help="Optional clang path for auto-building freestanding aarch64 pinalloc")
    ap.add_argument("--spacer-ladder-gib", default="1,4,16",
                    help="Comma-separated temporary spacer ladder in GiB (default: 1,4,16)")
    ap.add_argument("--userdata-dev", default=DEFAULT_USERDATA_DEV)
    ap.add_argument("--transport", choices=("adb",), default="adb")
    ap.add_argument("-s", "--serial", default=None, help="ADB device serial or wireless host:5555")
    ap.add_argument("--adb-bin", default="adb")
    ap.add_argument("--no-su", action="store_true", help="Run adb shell commands without su -c wrapper")
    ap.add_argument("--remote-path", default=DEFAULT_REMOTE_ESP_PATH)
    ap.add_argument("--fat-size-mib", type=int, default=256)
    ap.add_argument("--chunk-bytes", "--chunk-size", dest="chunk_bytes", type=int, default=DEFAULT_CHUNK_BYTES)
    ap.add_argument("--no-strict-macho", action="store_true")
    ap.add_argument("--allow-attended", action="store_true", help="Requires ZIZHAN_USER_PRESENT=yes")
    ap.add_argument("--no-init-if-missing", action="store_true")
    ap.add_argument("--probe-remote", action="store_true", help="In dry-run, inspect remote stat/extents/chunk diff")
    ap.add_argument("--probe-host", default=None, help="Optional host IP/name for read-only :8090 / :8089 status probe")
    ap.add_argument("--lan-rescue-port", type=int, default=DEFAULT_LAN_RESCUE_PORT)
    ap.add_argument("--ipados-debug-port", type=int, default=DEFAULT_IPADOS_DEBUG_PORT)
    ap.add_argument("--backup-img", type=Path, default=None, help="Optional local backup esp.img for in-place rollback")
    ap.add_argument("--no-snapshot-changed-chunks", action="store_true")

    args = ap.parse_args(argv)
    try:
        ladder_gib = tuple(int(x.strip()) for x in str(args.spacer_ladder_gib).split(",") if x.strip())
        transport = AdbTransport(
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=not args.no_su,
        )
        res = sync_esp_image(
            img_path=args.img,
            esp_dir=args.esp_dir,
            fat_size_mib=args.fat_size_mib,
            mode=args.mode,
            storage_backend=args.storage_backend,
            remote_path=args.remote_path,
            transport=transport,
            chunk_size=args.chunk_bytes,
            strict_macho=not args.no_strict_macho,
            allow_attended=args.allow_attended,
            init_if_missing=not args.no_init_if_missing,
            recreate_unpinned=args.recreate_unpinned,
            pinalloc_bin=args.pinalloc_bin,
            local_pinalloc_bin=args.local_pinalloc,
            auto_deploy_pinalloc=not args.no_auto_deploy_pinalloc,
            pinalloc_clang=args.pinalloc_clang,
            spacer_ladder_gib=ladder_gib,
            userdata_dev=args.userdata_dev,
            probe_remote_in_dry_run=args.probe_remote,
            probe_host=args.probe_host,
            lan_rescue_port=args.lan_rescue_port,
            ipados_debug_port=args.ipados_debug_port,
            backup_img=args.backup_img,
            snapshot_changed_chunks=not args.no_snapshot_changed_chunks,
        )
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
