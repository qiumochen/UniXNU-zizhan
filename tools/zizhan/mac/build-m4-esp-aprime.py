#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host offline packer for M4 Dynamic-ESP Dualboot `aprime` candidate images (192 MiB).

Assembles a 201,326,592-byte Android Boot v4 + AVB dual-boot image supporting two
boot architectures:
  - `m3-handoff-menu` (default): reuses the field-proven M3 `bootshim.bin` +
    hardened `SILICIUM_UEFI.fd` + `AndroidHandoff.efi` pongfat-first layout,
    embedding a compact (< 8 MiB, default 4 MiB) kernel-less Stage-1 `PONGFAT1`
    with `writable = true` `[[block_slice]]`, `ZizhanSliceChain.efi` (clear-before-jump
    `ZIZ1SHOT` at esp.img offset +4096 + 10s Android fallback menu), and
    `EFI/UniXNU/AndroidHandoff.efi`.
  - `inverted-sdam`: Inverted BootShim (`tools/zizhan/uefi/BootShimInverted.S` +
    `BootShimInvertedC.c`) with 0 ms stock Android default and PMIC `sdam@7100`
    offset `0x54` / high-RAM `0x880000000` one-shot trigger (plus optional
    `--force-uefi-rehearsal`).
  - Compact (< 8 MiB, default 4 MiB) kernel-less Stage-1 `PONGFAT1` containing ONLY
    `EFI/BOOT/BOOTAA64.EFI` (UniXNU.efi), `EFI/UniXNU/ZizhanSliceChain.efi`, and
    `EFI/UniXNU/unixnu.toml` (`[[block_slice]]` -> `userdata` `[slice_offset, slice_offset+length)`).
    Enforces ZERO `kernel.macho` / `kernel.macho.adt` inside Stage-1.
  - Hardened `SILICIUM_UEFI.fd` (3 MiB) + `zizhan.dtb`.
  - Byte-exact stock Android kernel, stock ramdisk, v4 signature, vbmeta, and AVB footer.

Strictly host-only & zero-partition-write: contains ZERO device-touch or flashing logic.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
from typing import Any, Sequence
import zlib

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

SCHEMA_VERSION = "zizhan-m4-esp-aprime-v1"
PARTITION_BYTES = 201_326_592  # 192 MiB exact boot_b partition size
PAGE_SIZE = 4096
ANDROID_ALIGN = 2 * 1024 * 1024
BOOT_MAGIC = b"ANDROID!"
BOOT_V4_HEADER_SIZE = 1584
VBMETA_BYTES = 0x380
AVB_FOOTER_MAGIC = b"AVBf"
AVB_FOOTER_BYTES = 64
UEFI_FD_SIZE = 0x300000
FD_BASE_ADDR = 0xA7100000
MAX_KERNEL_FIELD_BYTES = 199_364_608
MAX_STAGE1_PONGFAT_BYTES = 8 * 1024 * 1024
PONGFAT_MAGIC = b"PONGFAT1"
PONGFAT_HEADER_BYTES = 4096
MAGIC_HIGH_ADDR = 0x880000000
M3_HANDOFF_FD_DESC = b"M3 Handoff".ljust(32, b"\x00") + struct.pack("<QQ", MAGIC_HIGH_ADDR, PAGE_SIZE)

SHIM_SENTINEL = struct.pack(
    "<4Q",
    0x1111111111111111,
    0x2222222222222222,
    0x3333333333333333,
    0x4444444444444444,
)

BOOTSHIM_DIR = ROOT / "tools/zizhan/uefi"
BOOTSHIM_S = BOOTSHIM_DIR / "BootShimInverted.S"
BOOTSHIM_C = BOOTSHIM_DIR / "BootShimInvertedC.c"
BOOTSHIM_LD = BOOTSHIM_DIR / "BootShimInverted.ld"
BOOT_RESET_INC = ROOT / "drivers/ArmDTPlatform"

DEFAULT_SLICE_PARTITION = "userdata"
DEFAULT_SLICE_NAME = "zizhan-esp"
DEFAULT_SLICE_LENGTH = 256 * 1024 * 1024
DEFAULT_TIMEOUT_S = 1
DEFAULT_FAT_SIZE_MIB = 4
BOOT_ARCHITECTURES = ("m3-handoff-menu", "inverted-sdam")
DEFAULT_BOOT_ARCHITECTURE = "m3-handoff-menu"
ANDROID_HANDOFF_REL = "EFI/UniXNU/AndroidHandoff.efi"

_ESP_STAGE_MOD = None
_SLICE_SHELL_MOD = None


def _load_sibling(script_name: str, mod_key: str):
    path = Path(__file__).resolve().parent / script_name
    if mod_key in sys.modules:
        return sys.modules[mod_key]
    spec = importlib.util.spec_from_file_location(mod_key, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sibling helper: {path.name}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_key] = mod
    spec.loader.exec_module(mod)
    return mod


def _esp_stage():
    global _ESP_STAGE_MOD
    if _ESP_STAGE_MOD is None:
        _ESP_STAGE_MOD = _load_sibling("zizhan-esp-stage.py", "zizhan_m4_aprime_esp_stage")
    return _ESP_STAGE_MOD


def _slice_shell():
    global _SLICE_SHELL_MOD
    if _SLICE_SHELL_MOD is None:
        _SLICE_SHELL_MOD = _load_sibling("build-m4-slice-shell.py", "zizhan_m4_aprime_slice_shell")
    return _SLICE_SHELL_MOD


def _align_up(value: int, unit: int) -> int:
    return ((value + unit - 1) // unit) * unit


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_int_arg(raw: str) -> int:
    try:
        return int(raw, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {raw!r}") from exc


def _require_regular_file(path: Path, label: str) -> int:
    if path.is_symlink():
        raise ValueError(f"refusing symlink for {label}: {path.name}")
    if not path.is_file():
        raise ValueError(f"{label} not found: {path}")
    return path.stat().st_size


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def _find_llvm_tool(name: str, explicit: str | None = None) -> str | None:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    for base in (
        "/opt/homebrew/opt/llvm/bin",
        "/opt/homebrew/opt/lld/bin",
        "/opt/homebrew/bin",
        "/usr/local/opt/llvm/bin",
        "/usr/local/opt/lld/bin",
        "/usr/local/bin",
    ):
        cand = Path(base) / name
        if cand.is_file():
            candidates.append(str(cand))
    found = shutil.which(name)
    if found:
        candidates.append(found)
    for c in candidates:
        p = Path(c)
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def find_aarch64_bootshim_toolchain(clang_bin: str | None = None) -> dict[str, str]:
    """Locate clang, ld.lld, llvm-objcopy, and llvm-nm for freestanding aarch64-linux-gnu BootShim."""
    clang = _find_llvm_tool("clang", clang_bin or os.environ.get("ZIZHAN_EFI_CLANG"))
    lld = _find_llvm_tool("ld.lld")
    objcopy = _find_llvm_tool("llvm-objcopy")
    nm = _find_llvm_tool("llvm-nm")
    missing = [k for k, v in (("clang", clang), ("ld.lld", lld), ("llvm-objcopy", objcopy), ("llvm-nm", nm)) if not v]
    if missing:
        raise RuntimeError(
            f"missing AArch64 BootShim toolchain binaries: {', '.join(missing)} "
            "(install llvm + lld or pass --prebuilt-bootshim-bin)"
        )
    assert clang and lld and objcopy and nm
    return {"clang": clang, "ld_lld": lld, "llvm_objcopy": objcopy, "llvm_nm": nm}


def has_bootshim_toolchain(clang_bin: str | None = None) -> bool:
    try:
        find_aarch64_bootshim_toolchain(clang_bin)
        return True
    except RuntimeError:
        return False


def compile_inverted_bootshim(
    out_dir: Path,
    *,
    force_uefi_rehearsal: bool = False,
    enable_sdam_trigger: bool = True,
    clang_bin: str | None = None,
    shim_s: Path = BOOTSHIM_S,
    shim_c: Path = BOOTSHIM_C,
    shim_ld: Path = BOOTSHIM_LD,
    boot_reset_inc: Path = BOOT_RESET_INC,
) -> tuple[bytes, dict[str, int], dict[str, Any]]:
    """Compile BootShimInverted.S + BootShimInvertedC.c to 16-byte-aligned AArch64 binary."""
    tc = find_aarch64_bootshim_toolchain(clang_bin)
    for p, lbl in ((shim_s, "BootShimInverted.S"), (shim_c, "BootShimInvertedC.c"), (shim_ld, "BootShimInverted.ld")):
        _require_regular_file(p, lbl)
    if not (boot_reset_inc / "BootResetCore.h").is_file():
        raise ValueError(f"missing BootResetCore.h in {boot_reset_inc}")

    force_flag = 1 if force_uefi_rehearsal else 0
    sdam_flag = 0 if force_uefi_rehearsal else (1 if enable_sdam_trigger else 0)

    with tempfile.TemporaryDirectory(prefix="zizhan-m4-shim-") as td:
        tmp = Path(td)
        obj_s = tmp / "BootShimInverted.o"
        obj_c = tmp / "BootShimInvertedC.o"
        elf = tmp / "BootShimInverted.elf"
        bin_p = tmp / "BootShimInverted.bin"

        common_cc = [
            tc["clang"],
            "--target=aarch64-linux-gnu",
            "-ffreestanding",
            "-fno-builtin",
            "-fno-stack-protector",
            "-fno-exceptions",
            "-mstrict-align",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
        ]
        cmd_s = [
            *common_cc,
            f"-DREQUIRES_KERNEL_HEADER=1",
            f"-DFD_BASE=0x{FD_BASE_ADDR:X}",
            f"-DFD_SIZE=0x{UEFI_FD_SIZE:X}",
            f"-DZIZHAN_FORCE_UEFI={force_flag}",
            f"-DZIZHAN_SDAM_TRIGGER={sdam_flag}",
            "-c", str(shim_s),
            "-o", str(obj_s),
        ]
        res_s = subprocess.run(cmd_s, capture_output=True, text=True, timeout=30, check=False)
        if res_s.returncode != 0:
            raise RuntimeError(f"failed to assemble BootShimInverted.S: {(res_s.stderr or res_s.stdout).strip()}")

        cmd_c = [
            *common_cc,
            "-std=c11",
            "-I", str(boot_reset_inc),
            "-c", str(shim_c),
            "-o", str(obj_c),
        ]
        res_c = subprocess.run(cmd_c, capture_output=True, text=True, timeout=30, check=False)
        if res_c.returncode != 0:
            raise RuntimeError(f"failed to compile BootShimInvertedC.c: {(res_c.stderr or res_c.stdout).strip()}")

        cmd_ld = [tc["ld_lld"], "-T", str(shim_ld), "-o", str(elf), str(obj_s), str(obj_c)]
        res_ld = subprocess.run(cmd_ld, capture_output=True, text=True, timeout=30, check=False)
        if res_ld.returncode != 0:
            raise RuntimeError(f"failed to link BootShimInverted.elf: {(res_ld.stderr or res_ld.stdout).strip()}")

        cmd_oc = [tc["llvm_objcopy"], "-O", "binary", str(elf), str(bin_p)]
        res_oc = subprocess.run(cmd_oc, capture_output=True, text=True, timeout=30, check=False)
        if res_oc.returncode != 0:
            raise RuntimeError(f"failed to objcopy BootShimInverted.bin: {(res_oc.stderr or res_oc.stdout).strip()}")

        cmd_nm = [tc["llvm_nm"], "-n", str(elf)]
        res_nm = subprocess.run(cmd_nm, capture_output=True, text=True, timeout=30, check=False)
        if res_nm.returncode != 0:
            raise RuntimeError(f"failed to inspect symbols on BootShimInverted.elf: {(res_nm.stderr or res_nm.stdout).strip()}")

        symbols: dict[str, int] = {}
        for line in res_nm.stdout.splitlines():
            parts = line.split()
            if len(parts) == 3:
                try:
                    symbols[parts[2]] = int(parts[0], 16)
                except ValueError:
                    pass

        binary = bin_p.read_bytes()
        required_syms = (
            "_Head",
            "_StackSize",
            "_AndroidOffset",
            "_PongFatOffset",
            "_PongFatSize",
            "_FdOffset",
            "_AndroidSize",
            "_AndroidCrc",
            "_Payload",
        )
        for sym in required_syms:
            if sym not in symbols:
                raise RuntimeError(f"BootShimInverted missing required symbol: {sym}")
        if symbols["_Payload"] != len(binary):
            raise RuntimeError(f"BootShimInverted _Payload (0x{symbols['_Payload']:x}) != bin size (0x{len(binary):x})")
        if (symbols["_Payload"] & 0xF) != 0:
            raise RuntimeError(f"BootShimInverted _Payload (0x{symbols['_Payload']:x}) not 16-byte aligned")
        if len(binary) < 64 or binary[56:60] != b"ARMd":
            raise RuntimeError("BootShimInverted missing ARM64 kernel header magic 'ARMd'")
        if sdam_flag == 1 and "zizhan_sdam_check_and_clear" not in symbols:
            raise RuntimeError("BootShimInverted compiled with SDAM trigger missing zizhan_sdam_check_and_clear")

        out_dir.mkdir(parents=True, exist_ok=True)
        suffix = "rehearsal" if force_uefi_rehearsal else "candidate"
        _atomic_write_bytes(out_dir / f"bootshim-inverted-{suffix}.bin", binary)
        _atomic_write_bytes(out_dir / f"bootshim-inverted-{suffix}.elf", elf.read_bytes())

        selected_syms = {
            k: symbols[k]
            for k in (
                "_Head",
                "_StackSize",
                "_Start",
                "_EnterUefi",
                "_AndroidDefault",
                "_AndroidOffset",
                "_PongFatOffset",
                "_PongFatSize",
                "_FdOffset",
                "_AndroidSize",
                "_AndroidCrc",
                "_Payload",
                "zizhan_sdam_check_and_clear",
            )
            if k in symbols
        }
        meta = {
            "source": "compiled",
            "force_uefi_rehearsal": bool(force_uefi_rehearsal),
            "sdam_trigger_enabled": bool(sdam_flag),
            "bytes": len(binary),
            "sha256": _sha256_bytes(binary),
            "symbols": selected_syms,
        }
        return binary, symbols, meta


def load_prebuilt_bootshim(path: Path, *, force_uefi_rehearsal: bool = False) -> tuple[bytes, dict[str, int], dict[str, Any]]:
    """Validate and load a prebuilt BootShimInverted binary via its 64-bit patch sentinel table."""
    sz = _require_regular_file(path, "prebuilt BootShimInverted")
    if sz < 64 or sz > 64 * 1024:
        raise ValueError(f"prebuilt BootShimInverted size {sz} out of range [64, 65536]")
    raw = path.read_bytes()
    if raw[56:60] != b"ARMd":
        raise ValueError("prebuilt BootShimInverted missing ARM64 header magic 'ARMd'")
    sentinel_at = raw.find(SHIM_SENTINEL)
    if sentinel_at < 64 or sentinel_at + 48 > len(raw):
        raise ValueError("prebuilt BootShimInverted missing 64-bit patch sentinel table")
    if raw.find(SHIM_SENTINEL, sentinel_at + 1) >= 0:
        raise ValueError("prebuilt BootShimInverted has duplicate patch sentinel table")
    if (len(raw) & 0xF) != 0:
        raw = raw + bytes(_align_up(len(raw), 16) - len(raw))
    symbols = {
        "_Head": 0,
        "_StackSize": 16,
        "_AndroidOffset": sentinel_at,
        "_PongFatOffset": sentinel_at + 8,
        "_PongFatSize": sentinel_at + 16,
        "_FdOffset": sentinel_at + 24,
        "_AndroidSize": sentinel_at + 32,
        "_AndroidCrc": sentinel_at + 40,
        "_Payload": len(raw),
    }
    meta = {
        "source": f"prebuilt:{path.name}",
        "force_uefi_rehearsal": bool(force_uefi_rehearsal),
        "sdam_trigger_enabled": not force_uefi_rehearsal,
        "bytes": len(raw),
        "sha256": _sha256_bytes(raw),
        "symbols": symbols,
    }
    return raw, symbols, meta


def parse_stock_boot_v4(path: Path) -> dict[str, Any]:
    """Read-only parser and integrity validator for stock Android boot_b v4 image."""
    sz = _require_regular_file(path, "stock boot_b image")
    if sz < PAGE_SIZE * 4 or sz > PARTITION_BYTES:
        raise ValueError(f"stock boot_b size {sz} out of allowed range [16 KiB, {PARTITION_BYTES}]")
    data = path.read_bytes()
    if data[:8] != BOOT_MAGIC:
        raise ValueError(f"stock boot_b missing ANDROID! magic: {path.name}")
    kernel_size, ramdisk_size, os_version, header_size = struct.unpack_from("<4I", data, 8)
    header_version = struct.unpack_from("<I", data, 40)[0]
    signature_size = struct.unpack_from("<I", data, 1580)[0]
    if header_version != 4 or header_size != BOOT_V4_HEADER_SIZE:
        raise ValueError(
            f"stock boot_b must be Android boot v4 (hdr_size={BOOT_V4_HEADER_SIZE}), "
            f"got v{header_version} hdr_size={header_size}"
        )
    if kernel_size == 0 or ramdisk_size == 0:
        raise ValueError(f"stock boot_b requires non-empty kernel ({kernel_size}) and ramdisk ({ramdisk_size})")
    if signature_size != PAGE_SIZE:
        raise ValueError(f"stock boot_b signature_size={signature_size} != expected {PAGE_SIZE}")

    kernel_at = PAGE_SIZE
    ramdisk_at = PAGE_SIZE + _align_up(kernel_size, PAGE_SIZE)
    signature_at = ramdisk_at + _align_up(ramdisk_size, PAGE_SIZE)
    vbmeta_at = signature_at + PAGE_SIZE
    if vbmeta_at + VBMETA_BYTES > len(data):
        raise ValueError(f"stock boot_b truncated before signature/vbmeta end ({len(data)} < {vbmeta_at + VBMETA_BYTES})")

    kernel = data[kernel_at : kernel_at + kernel_size]
    if len(kernel) < 64 or kernel[:2] != b"MZ" or kernel[56:60] != b"ARMd":
        raise ValueError("stock Android kernel missing ARM64 Linux Image header (MZ + ARMd)")
    ramdisk = data[ramdisk_at : ramdisk_at + ramdisk_size]
    signature = data[signature_at : signature_at + PAGE_SIZE]
    vbmeta = data[vbmeta_at : vbmeta_at + VBMETA_BYTES]
    return {
        "name": path.name,
        "bytes": len(data),
        "sha256": _sha256_bytes(data),
        "header": data[:PAGE_SIZE],
        "os_version": os_version,
        "kernel_size": kernel_size,
        "kernel": kernel,
        "kernel_sha256": _sha256_bytes(kernel),
        "kernel_crc32": zlib.crc32(kernel) & 0xFFFFFFFF,
        "ramdisk_size": ramdisk_size,
        "ramdisk": ramdisk,
        "ramdisk_sha256": _sha256_bytes(ramdisk),
        "signature": signature,
        "signature_sha256": _sha256_bytes(signature),
        "vbmeta": vbmeta,
        "vbmeta_sha256": _sha256_bytes(vbmeta),
    }


def verify_uefi_fd(path: Path, *, allow_legacy_fd: bool = False) -> tuple[bytes, dict[str, Any]]:
    sz = _require_regular_file(path, "UEFI FD")
    if sz != UEFI_FD_SIZE:
        raise ValueError(f"UEFI FD size {sz} != expected {UEFI_FD_SIZE} (0x300000)")
    fd = path.read_bytes()
    if fd[0x28:0x2C] != b"_FVH":
        raise ValueError(f"UEFI FD missing _FVH firmware volume signature at 0x28: {fd[0x28:0x2C]!r}")
    has_m3_handoff = M3_HANDOFF_FD_DESC in fd
    if not allow_legacy_fd and not has_m3_handoff:
        raise ValueError(
            "UEFI FD lacks 'M3 Handoff' Sec MemoryMapLib descriptor (0x880000000, 4096); "
            "use hardened SILICIUM_UEFI.fd or pass --allow-legacy-fd"
        )
    return fd, {
        "name": path.name,
        "bytes": len(fd),
        "sha256": _sha256_bytes(fd),
        "has_m3_handoff_desc": has_m3_handoff,
    }


def verify_dtb(path: Path) -> tuple[bytes, dict[str, Any]]:
    sz = _require_regular_file(path, "DTB")
    if sz < 64 or sz > 4 * 1024 * 1024:
        raise ValueError(f"DTB size {sz} out of range [64, 4 MiB]")
    dtb = path.read_bytes()
    if dtb[:4] != b"\xd0\x0d\xfe\xed":
        raise ValueError(f"DTB missing FDT magic 0xd00dfeed: {path.name}")
    totalsize = struct.unpack_from(">I", dtb, 4)[0]
    if totalsize < 64 or totalsize > len(dtb):
        raise ValueError(f"corrupt/truncated DTB: fdt_totalsize={totalsize}, file={len(dtb)}")
    return dtb, {"name": path.name, "bytes": len(dtb), "sha256": _sha256_bytes(dtb)}


def verify_m4_esp_aprime_image(
    image_bytes: bytes,
    *,
    expected_stock_kernel_sha256: str,
    expected_stock_ramdisk_sha256: str,
    expected_signature_sha256: str,
    expected_vbmeta_sha256: str,
    expected_slice_offset: int,
    expected_slice_length: int,
    shim_symbols: dict[str, int],
    boot_architecture: str = "inverted-sdam",
    expected_writable_slice: bool | None = None,
    expected_android_handoff_sha256: str | None = None,
) -> dict[str, Any]:
    """Read-back audit of the final 192 MiB M4 ESP aprime image."""
    stage = _esp_stage()
    shell = _slice_shell()
    if boot_architecture not in BOOT_ARCHITECTURES:
        raise ValueError(f"unsupported boot_architecture: {boot_architecture!r}")
    want_writable = (
        expected_writable_slice
        if expected_writable_slice is not None
        else (boot_architecture == "m3-handoff-menu")
    )
    if len(image_bytes) != PARTITION_BYTES:
        raise ValueError(f"aprime image size {len(image_bytes)} != exact {PARTITION_BYTES} (192 MiB)")
    if image_bytes[:8] != BOOT_MAGIC:
        raise ValueError("aprime image missing ANDROID! magic")
    k_sz, r_sz, _osv, hdr_sz = struct.unpack_from("<4I", image_bytes, 8)
    hv = struct.unpack_from("<I", image_bytes, 40)[0]
    sig_sz = struct.unpack_from("<I", image_bytes, 1580)[0]
    if hv != 4 or hdr_sz != BOOT_V4_HEADER_SIZE or sig_sz != PAGE_SIZE:
        raise ValueError(f"aprime header mismatch: hv={hv}, hdr_sz={hdr_sz}, sig_sz={sig_sz}")

    field = image_bytes[PAGE_SIZE : PAGE_SIZE + k_sz]
    android_off = struct.unpack_from("<Q", field, shim_symbols["_AndroidOffset"])[0]
    pongfat_off = struct.unpack_from("<Q", field, shim_symbols["_PongFatOffset"])[0]
    pongfat_sz = struct.unpack_from("<Q", field, shim_symbols["_PongFatSize"])[0]
    fd_off = struct.unpack_from("<Q", field, shim_symbols["_FdOffset"])[0]
    android_sz = struct.unpack_from("<Q", field, shim_symbols["_AndroidSize"])[0]
    android_crc = struct.unpack_from("<Q", field, shim_symbols["_AndroidCrc"])[0]
    stack_sz = struct.unpack_from("<Q", field, shim_symbols["_StackSize"])[0]
    payload_at = shim_symbols["_Payload"]

    if stack_sz != len(field):
        raise ValueError(f"_StackSize ({stack_sz}) != kernel field size ({len(field)})")
    if pongfat_sz <= PONGFAT_HEADER_BYTES or pongfat_sz >= MAX_STAGE1_PONGFAT_BYTES:
        raise ValueError(
            f"Stage-1 PONGFAT1 size {pongfat_sz} must be in ({PONGFAT_HEADER_BYTES}, {MAX_STAGE1_PONGFAT_BYTES})"
        )

    pf_start = payload_at + pongfat_off
    pongfat = field[pf_start : pf_start + pongfat_sz]
    if pongfat[:8] != PONGFAT_MAGIC:
        raise ValueError("Stage-1 PONGFAT1 magic missing at _Payload + _PongFatOffset")
    ver, hdr_b = struct.unpack_from("<2I", pongfat, 8)
    fat_sz = struct.unpack_from("<Q", pongfat, 16)[0]
    crc_hdr = struct.unpack_from("<I", pongfat, 24)[0]
    if ver != 1 or hdr_b != PONGFAT_HEADER_BYTES or fat_sz != len(pongfat) - PONGFAT_HEADER_BYTES:
        raise ValueError("Stage-1 PONGFAT1 envelope header invalid")
    fat_raw = pongfat[PONGFAT_HEADER_BYTES:]
    if (zlib.crc32(fat_raw) & 0xFFFFFFFF) != crc_hdr:
        raise ValueError("Stage-1 PONGFAT1 CRC32 verification failed")

    fat_files = shell.inspect_fat_image_bytes(fat_raw)
    required_stage1 = {"EFI/BOOT/BOOTAA64.EFI", "EFI/UniXNU/ZizhanSliceChain.efi", "EFI/UniXNU/unixnu.toml"}
    if boot_architecture == "m3-handoff-menu":
        required_stage1.add(ANDROID_HANDOFF_REL)
    if not required_stage1.issubset(set(fat_files.keys())):
        raise ValueError(f"Stage-1 FAT missing required files: got {sorted(fat_files.keys())}")
    for rel in fat_files:
        low = rel.lower()
        if Path(rel).name.lower() in shell.FORBIDDEN_STAGE1_FILENAMES or low.endswith((".macho", ".adt")):
            raise ValueError(f"Stage-1 FAT violates zero-kernel invariant: contains {rel}")

    if boot_architecture == "m3-handoff-menu":
        handoff_raw = fat_files[ANDROID_HANDOFF_REL]
        stage.validate_pe32plus_arm64_bytes(
            handoff_raw[:4096],
            ANDROID_HANDOFF_REL,
            allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
        )
        if expected_android_handoff_sha256 is not None and _sha256_bytes(handoff_raw) != expected_android_handoff_sha256:
            raise ValueError("Stage-1 AndroidHandoff.efi SHA-256 mismatch")

    toml_doc = tomllib.loads(fat_files["EFI/UniXNU/unixnu.toml"].decode("utf-8"))
    slices = toml_doc.get("block_slice") or []
    if len(slices) != 1 or slices[0].get("offset") != expected_slice_offset or slices[0].get("length") != expected_slice_length:
        raise ValueError(f"Stage-1 unixnu.toml [[block_slice]] mismatch: {slices!r}")
    if bool(slices[0].get("writable")) is not bool(want_writable):
        raise ValueError(
            f"Stage-1 unixnu.toml [[block_slice]] writable={slices[0].get('writable')!r} != expected {want_writable!r}"
        )

    fd_start = payload_at + fd_off
    if field[fd_start + 0x28 : fd_start + 0x2C] != b"_FVH":
        raise ValueError("UEFI FD _FVH signature missing at _Payload + _FdOffset")

    emb_android = field[android_off : android_off + android_sz]
    if emb_android[:2] != b"MZ" or emb_android[56:60] != b"ARMd":
        raise ValueError("embedded stock Android kernel missing MZ/ARMd header")
    if _sha256_bytes(emb_android) != expected_stock_kernel_sha256:
        raise ValueError("embedded stock Android kernel SHA-256 mismatch")
    if (zlib.crc32(emb_android) & 0xFFFFFFFF) != android_crc:
        raise ValueError("embedded stock Android kernel CRC32 mismatch")

    ramdisk_at = PAGE_SIZE + _align_up(k_sz, PAGE_SIZE)
    emb_ramdisk = image_bytes[ramdisk_at : ramdisk_at + r_sz]
    if _sha256_bytes(emb_ramdisk) != expected_stock_ramdisk_sha256:
        raise ValueError("embedded stock Android ramdisk SHA-256 mismatch")

    sig_at = ramdisk_at + _align_up(r_sz, PAGE_SIZE)
    vbmeta_at = sig_at + PAGE_SIZE
    emb_sig = image_bytes[sig_at : sig_at + PAGE_SIZE]
    emb_vbmeta = image_bytes[vbmeta_at : vbmeta_at + VBMETA_BYTES]
    if _sha256_bytes(emb_sig) != expected_signature_sha256:
        raise ValueError("embedded v4 signature SHA-256 mismatch")
    if _sha256_bytes(emb_vbmeta) != expected_vbmeta_sha256:
        raise ValueError("embedded vbmeta SHA-256 mismatch")

    footer = image_bytes[PARTITION_BYTES - AVB_FOOTER_BYTES :]
    f_magic, f_maj, f_min, f_orig, f_vb_off, f_vb_sz, _f_pad = struct.unpack(">4sIIQQQ28s", footer)
    if f_magic != AVB_FOOTER_MAGIC or f_maj != 1 or f_min != 0:
        raise ValueError("AVBf footer magic/version mismatch")
    if f_orig != sig_at + PAGE_SIZE or f_vb_off != vbmeta_at or f_vb_sz != VBMETA_BYTES:
        raise ValueError("AVBf footer offsets mismatch")

    return {
        "ok": True,
        "boot_architecture": boot_architecture,
        "contains_xnu": False,
        "writable_slice": bool(want_writable),
        "has_android_handoff": ANDROID_HANDOFF_REL in fat_files,
        "stage1_pongfat_bytes": pongfat_sz,
        "stage1_files": sorted(fat_files.keys()),
        "android_offset": android_off,
        "ramdisk_offset": ramdisk_at,
        "signature_offset": sig_at,
        "vbmeta_offset": vbmeta_at,
    }


def build_m4_esp_aprime(
    *,
    uefi_fd: Path,
    dtb: Path,
    stock_boot: Path,
    stage1_boot_efi: Path,
    slice_offset: int,
    slice_length: int,
    out_dir: Path,
    boot_architecture: str = DEFAULT_BOOT_ARCHITECTURE,
    slice_partition: str = DEFAULT_SLICE_PARTITION,
    slice_name: str = DEFAULT_SLICE_NAME,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    fat_size_mib: int = DEFAULT_FAT_SIZE_MIB,
    force_uefi_rehearsal: bool = False,
    allow_legacy_fd: bool = False,
    android_handoff_efi: Path | None = None,
    prebuilt_bootshim_bin: Path | None = None,
    prebuilt_chainloader_efi: Path | None = None,
    clang_bin: str | None = None,
    output_name: str | None = None,
    manifest_name: str | None = None,
) -> dict[str, Any]:
    """Build and self-verify a 192 MiB M4 Dynamic-ESP Dualboot aprime image offline."""
    stage = _esp_stage()
    shell = _slice_shell()
    guards.validate_output_dir(out_dir)

    if boot_architecture not in BOOT_ARCHITECTURES:
        raise ValueError(f"unsupported --boot-architecture {boot_architecture!r}; expected one of {BOOT_ARCHITECTURES}")
    if isinstance(fat_size_mib, bool) or not isinstance(fat_size_mib, int) or fat_size_mib < 4 or fat_size_mib >= 8:
        raise ValueError(f"--fat-size-mib must be in [4, 7] so Stage-1 PONGFAT1 stays < 8 MiB, got {fat_size_mib!r}")

    writable_slice = boot_architecture == "m3-handoff-menu"

    # Validate all inputs BEFORE creating output directory.
    stage1_toml = shell.render_stage1_unixnu_toml(
        slice_offset=slice_offset,
        slice_length=slice_length,
        slice_partition=slice_partition,
        slice_name=slice_name,
        timeout_s=timeout_s,
        writable_slice=writable_slice,
    )
    fd_bytes, fd_meta = verify_uefi_fd(uefi_fd, allow_legacy_fd=allow_legacy_fd)
    dtb_bytes, dtb_meta = verify_dtb(dtb)
    stock = parse_stock_boot_v4(stock_boot)
    boot_efi_info = stage.inspect_pe32plus_arm64(
        stage1_boot_efi,
        label="stage1-boot-efi",
        allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
    )
    boot_efi_bytes = stage1_boot_efi.read_bytes()
    boot_efi_info["has_block_slice_marker"] = b"block_slice" in boot_efi_bytes

    handoff_bytes: bytes | None = None
    handoff_info: dict[str, Any] | None = None
    if boot_architecture == "m3-handoff-menu":
        if force_uefi_rehearsal:
            raise ValueError("--force-uefi-rehearsal is only valid with --boot-architecture inverted-sdam")
        if android_handoff_efi is None:
            raise ValueError("--boot-architecture m3-handoff-menu requires --android-handoff-efi")
        if prebuilt_bootshim_bin is None:
            raise ValueError(
                "--boot-architecture m3-handoff-menu requires --m3-bootshim-bin / --prebuilt-bootshim-bin"
            )
        handoff_info = stage.inspect_pe32plus_arm64(
            android_handoff_efi,
            label="android-handoff-efi",
            allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
        )
        handoff_bytes = android_handoff_efi.read_bytes()
        shim_raw, shim_syms, shim_meta = load_prebuilt_bootshim(
            prebuilt_bootshim_bin, force_uefi_rehearsal=False
        )
        shim_meta["sdam_trigger_enabled"] = False
        shim_meta["boot_architecture"] = boot_architecture
    else:
        shim_raw = b""
        shim_syms = {}
        shim_meta = {}

    # Compile or load Stage-1 ZizhanSliceChain.efi
    out_dir.mkdir(parents=True, exist_ok=True)
    chain_efi_path = out_dir / "ZizhanSliceChain.efi"
    if prebuilt_chainloader_efi is not None:
        pre_info = stage.inspect_pe32plus_arm64(
            prebuilt_chainloader_efi,
            label="prebuilt-chainloader-efi",
            allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
        )
        chain_bytes = prebuilt_chainloader_efi.read_bytes()
        _atomic_write_bytes(chain_efi_path, chain_bytes)
        chain_info = {"compiler": "prebuilt", "source": prebuilt_chainloader_efi.name, **pre_info}
    else:
        # Ensure Homebrew lld-link is visible on PATH when calling build-m4-slice-shell's compiler
        old_path = os.environ.get("PATH", "")
        extra_bins = [p for p in ("/opt/homebrew/opt/llvm/bin", "/opt/homebrew/opt/lld/bin") if Path(p).is_dir()]
        if extra_bins:
            os.environ["PATH"] = os.pathsep.join(extra_bins) + (os.pathsep + old_path if old_path else "")
        try:
            chain_info = shell.compile_slice_chainloader(chain_efi_path, clang_bin=clang_bin)
        finally:
            os.environ["PATH"] = old_path
        chain_bytes = chain_efi_path.read_bytes()

    # Build Stage-1 kernel-less FAT16 + PONGFAT1 (< 8 MiB)
    stage1_files: dict[str, bytes] = {
        "EFI/BOOT/BOOTAA64.EFI": boot_efi_bytes,
        "EFI/UniXNU/ZizhanSliceChain.efi": chain_bytes,
        "EFI/UniXNU/unixnu.toml": stage1_toml.encode("utf-8"),
    }
    if handoff_bytes is not None:
        stage1_files[ANDROID_HANDOFF_REL] = handoff_bytes
    fat_bytes, fat_geom = shell._pack_stage1_fat16(stage1_files, fat_size_mib * 1024 * 1024)
    pongfat_bytes, pongfat_crc = shell.wrap_pongfat1(fat_bytes)
    if len(pongfat_bytes) >= MAX_STAGE1_PONGFAT_BYTES:
        raise ValueError(f"Stage-1 PONGFAT1 {len(pongfat_bytes)} B >= 8 MiB hard limit")

    # Compile or load BootShim (m3-handoff-menu already loaded & verified prebuilt M3 bootshim above)
    if boot_architecture == "inverted-sdam":
        if prebuilt_bootshim_bin is not None:
            shim_raw, shim_syms, shim_meta = load_prebuilt_bootshim(
                prebuilt_bootshim_bin, force_uefi_rehearsal=force_uefi_rehearsal
            )
        else:
            shim_raw, shim_syms, shim_meta = compile_inverted_bootshim(
                out_dir,
                force_uefi_rehearsal=force_uefi_rehearsal,
                enable_sdam_trigger=not force_uefi_rehearsal,
                clang_bin=clang_bin,
            )

    # Assemble pongfat-first kernel field:
    #   BootShimInverted | 4K pad | Stage-1 PONGFAT1 | UEFI FD | DTB | 2 MiB align pad | stock Android kernel
    pad_to_4k = _align_up(len(shim_raw), PAGE_SIZE) - len(shim_raw)
    pongfat_offset = pad_to_4k
    fd_offset = pad_to_4k + len(pongfat_bytes)
    prefix = shim_raw + bytes(pad_to_4k) + pongfat_bytes + fd_bytes + dtb_bytes
    android_offset = _align_up(len(prefix), ANDROID_ALIGN)
    field = bytearray(prefix + bytes(android_offset - len(prefix)) + stock["kernel"])
    if len(field) > MAX_KERNEL_FIELD_BYTES:
        raise ValueError(f"kernel field {len(field)} B exceeds budget {MAX_KERNEL_FIELD_BYTES}")

    # Patch BootShim offset table & ARM64 image size
    for sym, val in (
        ("_AndroidOffset", android_offset),
        ("_PongFatOffset", pongfat_offset),
        ("_PongFatSize", len(pongfat_bytes)),
        ("_FdOffset", fd_offset),
        ("_AndroidSize", stock["kernel_size"]),
        ("_AndroidCrc", stock["kernel_crc32"]),
        ("_StackSize", len(field)),
    ):
        off = shim_syms[sym]
        if off + 8 > len(shim_raw):
            raise ValueError(f"BootShim symbol {sym} offset {off} out of bounds")
        struct.pack_into("<Q", field, off, val)

    # Assemble exact 192 MiB Android Boot v4 + AVB image
    header = bytearray(stock["header"])
    struct.pack_into("<I", header, 8, len(field))
    struct.pack_into("<I", header, 12, stock["ramdisk_size"])
    struct.pack_into("<I", header, 1580, PAGE_SIZE)

    ramdisk_at = PAGE_SIZE + _align_up(len(field), PAGE_SIZE)
    sig_at = ramdisk_at + _align_up(stock["ramdisk_size"], PAGE_SIZE)
    vbmeta_at = sig_at + PAGE_SIZE
    original_image_size = sig_at + PAGE_SIZE
    if vbmeta_at + VBMETA_BYTES > PARTITION_BYTES - AVB_FOOTER_BYTES:
        raise ValueError(f"assembled aprime image overflows 192 MiB partition ({vbmeta_at + VBMETA_BYTES})")

    image = bytearray(PARTITION_BYTES)
    image[0:PAGE_SIZE] = header
    image[PAGE_SIZE : PAGE_SIZE + len(field)] = field
    image[ramdisk_at : ramdisk_at + stock["ramdisk_size"]] = stock["ramdisk"]
    image[sig_at : sig_at + PAGE_SIZE] = stock["signature"]
    image[vbmeta_at : vbmeta_at + VBMETA_BYTES] = stock["vbmeta"]
    footer = struct.pack(">4sIIQQQ28s", AVB_FOOTER_MAGIC, 1, 0, original_image_size, vbmeta_at, VBMETA_BYTES, b"")
    image[PARTITION_BYTES - AVB_FOOTER_BYTES :] = footer
    final_bytes = bytes(image)

    # Full read-back self-audit BEFORE writing output image
    audit = verify_m4_esp_aprime_image(
        final_bytes,
        expected_stock_kernel_sha256=stock["kernel_sha256"],
        expected_stock_ramdisk_sha256=stock["ramdisk_sha256"],
        expected_signature_sha256=stock["signature_sha256"],
        expected_vbmeta_sha256=stock["vbmeta_sha256"],
        expected_slice_offset=slice_offset,
        expected_slice_length=slice_length,
        shim_symbols=shim_syms,
        boot_architecture=boot_architecture,
        expected_writable_slice=writable_slice,
        expected_android_handoff_sha256=(_sha256_bytes(handoff_bytes) if handoff_bytes is not None else None),
    )

    if output_name:
        eff_out_name = output_name
    elif boot_architecture == "m3-handoff-menu":
        eff_out_name = "m4-esp-aprime-handoff-candidate.img"
    elif force_uefi_rehearsal:
        eff_out_name = "m4-esp-aprime-rehearsal-force-uefi.img"
    else:
        eff_out_name = "m4-esp-aprime-candidate.img"
    eff_manifest_name = manifest_name or "manifest.json"
    out_img_path = out_dir / eff_out_name
    out_manifest_path = out_dir / eff_manifest_name
    _atomic_write_bytes(out_img_path, final_bytes)

    files_summary = {
        rel: {"bytes": len(blob), "sha256": _sha256_bytes(blob)}
        for rel, blob in sorted(stage1_files.items())
    }
    if boot_architecture == "m3-handoff-menu":
        default_behavior = "m3_handoff_menu_10s_default_android_with_esp_lba1_oneshot_clear_before_jump"
        trigger_doc: dict[str, Any] = {
            "mode": "esp-oneshot",
            "oneshot_offset_bytes": 4096,
            "oneshot_size_bytes": 4096,
            "magic": "ZIZ1SHOT",
            "clear_before_jump": True,
            "menu_timeout_s": 10,
            "fallback_efi": ANDROID_HANDOFF_REL,
            "high_ram_addr": "0x880000000",
            "gunyah_wdt_ms": 120000,
        }
    else:
        default_behavior = (
            "force_uefi_ram_rehearsal"
            if force_uefi_rehearsal
            else "0ms_stock_android_default_with_oneshot_sdam_0x54_or_highram_trigger"
        )
        trigger_doc = {
            "sdam_cell": "0x54",
            "sdam_magics": ["0xa5", "0x5a"],
            "spmi_core_base": "0x0c400000",
            "high_ram_addr": "0x880000000",
            "clear_before_jump": True,
            "gunyah_wdt_ms": 120000,
        }
    manifest: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "boot_architecture": boot_architecture,
        "zero_partition_write_enforced": True,
        "contains_xnu": False,
        "force_uefi_rehearsal": bool(force_uefi_rehearsal),
        "default_behavior": default_behavior,
        "trigger": trigger_doc,
        "slice": {
            "partition": slice_partition,
            "name": slice_name,
            "offset": slice_offset,
            "length": slice_length,
            "writable": bool(writable_slice),
            "enabled": True,
        },
        "inputs": {
            "uefi_fd": fd_meta,
            "dtb": dtb_meta,
            "stock_boot": {
                "name": stock["name"],
                "bytes": stock["bytes"],
                "sha256": stock["sha256"],
                "kernel_bytes": stock["kernel_size"],
                "kernel_sha256": stock["kernel_sha256"],
                "ramdisk_bytes": stock["ramdisk_size"],
                "ramdisk_sha256": stock["ramdisk_sha256"],
                "signature_sha256": stock["signature_sha256"],
                "vbmeta_sha256": stock["vbmeta_sha256"],
            },
            "stage1_boot_efi": boot_efi_info,
            **({"android_handoff_efi": handoff_info} if handoff_info is not None else {}),
        },
        "bootshim": shim_meta,
        "chainloader": chain_info,
        "stage1_pongfat": {
            "contains_xnu": False,
            "fat_type": fat_geom["fat_type"],
            "fat_bytes": len(fat_bytes),
            "pongfat_bytes": len(pongfat_bytes),
            "pongfat_crc32": f"0x{pongfat_crc:08x}",
            "sha256": _sha256_bytes(pongfat_bytes),
            "files": files_summary,
            "unixnu_toml": stage1_toml,
        },
        "layout": {
            "kind": "pongfat-first",
            "kernel_field_bytes": len(field),
            "pongfat_offset": pongfat_offset,
            "pongfat_bytes": len(pongfat_bytes),
            "fd_offset": fd_offset,
            "android_offset": android_offset,
            "android_size": stock["kernel_size"],
            "android_crc32": f"0x{stock['kernel_crc32']:08x}",
            "ramdisk_offset": ramdisk_at,
            "ramdisk_bytes": stock["ramdisk_size"],
            "signature_offset": sig_at,
            "vbmeta_offset": vbmeta_at,
            "original_image_size": original_image_size,
            "partition_bytes": PARTITION_BYTES,
        },
        "audit": audit,
        "output": {
            "file": out_img_path.name,
            "bytes": len(final_bytes),
            "sha256": _sha256_bytes(final_bytes),
        },
    }
    _atomic_write_text(out_manifest_path, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--uefi-fd", required=True, type=Path, help="Hardened 3 MiB SILICIUM_UEFI.fd")
    ap.add_argument("--dtb", required=True, type=Path, help="zizhan.dtb")
    ap.add_argument("--stock-boot", required=True, type=Path, help="Stock 192 MiB Android boot_b.img")
    ap.add_argument("--stage1-boot-efi", required=True, type=Path, help="Stage-1 UniXNU.efi (with [[block_slice]])")
    ap.add_argument("--boot-architecture", choices=BOOT_ARCHITECTURES, default=DEFAULT_BOOT_ARCHITECTURE,
                    help="BootShim & Stage-1 architecture (default: m3-handoff-menu)")
    ap.add_argument("--android-handoff-efi", type=Path, default=None,
                    help="AndroidHandoff.efi (required for --boot-architecture m3-handoff-menu)")
    ap.add_argument("--slice-offset", required=True, type=_parse_int_arg, help="4K-aligned userdata byte offset")
    ap.add_argument("--slice-length", type=_parse_int_arg, default=DEFAULT_SLICE_LENGTH, help="4K-aligned slice length")
    ap.add_argument("--slice-partition", default=DEFAULT_SLICE_PARTITION)
    ap.add_argument("--slice-name", default=DEFAULT_SLICE_NAME)
    ap.add_argument("--timeout-s", type=int, default=DEFAULT_TIMEOUT_S)
    ap.add_argument("--fat-size-mib", type=int, default=DEFAULT_FAT_SIZE_MIB)
    ap.add_argument("--force-uefi-rehearsal", action="store_true",
                    help="Build ZIZHAN_FORCE_UEFI=1 pure-RAM rehearsal variant (inverted-sdam only)")
    ap.add_argument("--allow-legacy-fd", action="store_true")
    ap.add_argument("--prebuilt-bootshim-bin", "--m3-bootshim-bin", dest="prebuilt_bootshim_bin",
                    type=Path, default=None, help="Prebuilt BootShim binary (e.g. validated M3 bootshim.bin)")
    ap.add_argument("--prebuilt-chainloader-efi", type=Path, default=None)
    ap.add_argument("--clang-bin", default=None)
    ap.add_argument("--out", required=True, type=Path, help="Output directory")
    ap.add_argument("--output-name", default=None, help="Override output image filename")
    ap.add_argument("--manifest-name", default=None, help="Override manifest JSON filename")

    args = ap.parse_args(argv)
    try:
        manifest = build_m4_esp_aprime(
            uefi_fd=args.uefi_fd,
            dtb=args.dtb,
            stock_boot=args.stock_boot,
            stage1_boot_efi=args.stage1_boot_efi,
            slice_offset=args.slice_offset,
            slice_length=args.slice_length,
            out_dir=args.out,
            boot_architecture=args.boot_architecture,
            slice_partition=args.slice_partition,
            slice_name=args.slice_name,
            timeout_s=args.timeout_s,
            fat_size_mib=args.fat_size_mib,
            force_uefi_rehearsal=args.force_uefi_rehearsal,
            allow_legacy_fd=args.allow_legacy_fd,
            android_handoff_efi=args.android_handoff_efi,
            prebuilt_bootshim_bin=args.prebuilt_bootshim_bin,
            prebuilt_chainloader_efi=args.prebuilt_chainloader_efi,
            clang_bin=args.clang_bin,
            output_name=args.output_name,
            manifest_name=args.manifest_name,
        )
        print(json.dumps({
            "ok": True,
            "schema": manifest["schema"],
            "boot_architecture": manifest["boot_architecture"],
            "output": manifest["output"],
            "contains_xnu": manifest["contains_xnu"],
            "force_uefi_rehearsal": manifest["force_uefi_rehearsal"],
            "stage1_pongfat_bytes": manifest["stage1_pongfat"]["pongfat_bytes"],
            "slice": manifest["slice"],
        }, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
