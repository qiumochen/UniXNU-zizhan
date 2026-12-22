#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host packer for the compact RAM-only M4 Stage-1 [[block_slice]] UEFI shell.

Compiles tools/zizhan/efi/ZizhanSliceChain.c to AArch64 PE32+ EFI_APPLICATION,
builds a lightweight Stage-1 PongFat volume (ZERO XNU kernels or ADTs) that
publishes [[block_slice]] on userdata and chainloads Stage-2 UniXNU from the
slice volume, wraps it in a CRC32-checked PONGFAT1 envelope, and splices it
into an Android Boot v2/v4 UEFI template image for `fastboot boot` RAM testing.

Strictly host-only & zero-flash: NEVER calls adb/fastboot or touches partitions.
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
from typing import Any, Sequence
import zlib

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

BOOT_MAGIC = b"ANDROID!"
BOOT_V4_HEADER_SIZE = 1584
PAGE_SIZE = 4096
PONGFAT_MAGIC = b"PONGFAT1"
PONGFAT_HEADER_BYTES = 4096
PONGFAT_MAX_INITRD_BYTES = 128 * 1024 * 1024
DEFAULT_SLICE_PARTITION = "userdata"
DEFAULT_SLICE_NAME = "zizhan-esp"
DEFAULT_TIMEOUT_S = 1
DEFAULT_FAT_SIZE_MIB = 4
DEFAULT_VOLUME_LABEL = "ZIZHANM4"
FAT16_SECTOR_SIZE = 512
FAT16_RESERVED_SECTORS = 8
FAT16_NUM_FATS = 2
FAT16_ROOT_ENT_CNT = 512
FAT16_MIN_CLUSTERS = 4085
FAT16_MAX_CLUSTERS = 65524
FAT16_EOC = 0xFFFF
FAT16_VOLUME_ID_FIXED = 0x5A495A31  # 'ZIZ1'
CHAINLOADER_SRC_REL = Path("tools/zizhan/efi/ZizhanSliceChain.c")
FORBIDDEN_STAGE1_FILENAMES = frozenset({
    "kernel.macho",
    "kernel-good.macho",
    "kernel.macho.adt",
    "kernel-good.macho.adt",
})

_ESP_STAGE_MOD = None


def _load_esp_stage():
    global _ESP_STAGE_MOD
    if _ESP_STAGE_MOD is None:
        p = Path(__file__).resolve().parent / "zizhan-esp-stage.py"
        spec = importlib.util.spec_from_file_location("zizhan_esp_stage_shell_helper", p)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load sibling helper: {p.name}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ESP_STAGE_MOD = mod
    return _ESP_STAGE_MOD


def _align_up(value: int, unit: int) -> int:
    return ((value + unit - 1) // unit) * unit


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_int_arg(raw: str) -> int:
    try:
        return int(raw, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer: {raw!r}") from exc


def find_efi_clang(explicit_clang: str | None = None) -> str:
    """Locate a clang binary capable of targeting aarch64-unknown-windows + lld-link."""
    candidates: list[str] = []
    if explicit_clang:
        candidates.append(explicit_clang)
    env_cc = os.environ.get("ZIZHAN_EFI_CLANG")
    if env_cc:
        candidates.append(env_cc)
    for well_known in (
        "/opt/homebrew/opt/llvm/bin/clang",
        "/usr/local/opt/llvm/bin/clang",
    ):
        if Path(well_known).is_file():
            candidates.append(well_known)
    which_cc = shutil.which("clang")
    if which_cc:
        candidates.append(which_cc)

    seen: set[str] = set()
    for cc in candidates:
        if cc in seen:
            continue
        seen.add(cc)
        if not (Path(cc).is_file() or shutil.which(cc)):
            continue
        # Prefer LLVM clang with aarch64-unknown-windows + lld-link available.
        cc_path = Path(shutil.which(cc) or cc)
        has_lld_link = (cc_path.parent / "lld-link").is_file() or (shutil.which("lld-link") is not None)
        if not has_lld_link:
            continue
        try:
            ver = subprocess.run([cc, "--version"], capture_output=True, text=True, timeout=10, check=False)
            if ver.returncode == 0 and "Apple clang" not in ver.stdout:
                return str(cc_path)
        except OSError:
            continue
    raise RuntimeError(
        "no LLVM clang with aarch64-unknown-windows/lld-link support found "
        "(install llvm/lld or set ZIZHAN_EFI_CLANG, or pass --prebuilt-chainloader-efi)"
    )


def has_efi_pe_toolchain(explicit_clang: str | None = None) -> bool:
    """Return True when an AArch64 PE/COFF clang + lld-link toolchain is available."""
    try:
        find_efi_clang(explicit_clang)
        return True
    except RuntimeError:
        return False


def compile_slice_chainloader(
    out_efi: Path,
    *,
    src_path: Path | None = None,
    clang_bin: str | None = None,
) -> dict[str, Any]:
    """Compile ZizhanSliceChain.c to a standalone AArch64 PE32+ EFI_APPLICATION."""
    stage = _load_esp_stage()
    src = src_path if src_path is not None else (ROOT / CHAINLOADER_SRC_REL)
    if src.is_symlink() or not src.is_file():
        raise ValueError(f"chainloader source not found or symlink: {src}")
    cc = find_efi_clang(clang_bin)
    out_efi.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(prefix=f".{out_efi.name}.", suffix=".efi", dir=out_efi.parent)
    os.close(fd)
    tmp_efi = Path(tmp_str)
    try:
        cmd = [
            cc,
            "--target=aarch64-unknown-windows",
            "-ffreestanding",
            "-fno-builtin",
            "-fno-stack-protector",
            "-fshort-wchar",
            "-mno-red-zone",
            "-O2",
            "-nostdlib",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fuse-ld=lld-link",
            "-Wl,-entry:efi_main",
            "-Wl,-subsystem:efi_application",
            str(src),
            "-o",
            str(tmp_efi),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"failed to compile {src.name} (rc={res.returncode}): {detail}")
        pe_info = stage.inspect_pe32plus_arm64(
            tmp_efi,
            label=out_efi.name,
            allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
        )
        os.chmod(tmp_efi, 0o644)
        os.replace(tmp_efi, out_efi)
    except Exception:
        try:
            tmp_efi.unlink()
        except OSError:
            pass
        raise
    return {
        "compiler": Path(cc).name,
        "source": src.name,
        **pe_info,
    }


def render_stage1_unixnu_toml(
    *,
    slice_offset: int,
    slice_length: int,
    slice_partition: str = DEFAULT_SLICE_PARTITION,
    slice_name: str = DEFAULT_SLICE_NAME,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    writable_slice: bool = False,
) -> str:
    """Render Stage-1 unixnu.toml publishing [[block_slice]] and chainloading ZizhanSliceChain.efi."""
    stage = _load_esp_stage()
    part_s = stage._validate_toml_basic_string(slice_partition, "slice_partition")
    name_s = stage._validate_toml_basic_string(slice_name, "slice_name")
    if not isinstance(writable_slice, bool):
        raise ValueError(f"writable_slice must be bool, got {writable_slice!r}")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s < 0 or timeout_s > 60:
        raise ValueError(f"timeout_s out of range [0, 60]: {timeout_s!r}")
    if (
        isinstance(slice_offset, bool)
        or not isinstance(slice_offset, int)
        or slice_offset <= 0
        or (slice_offset % PAGE_SIZE) != 0
    ):
        raise ValueError(f"slice_offset must be > 0 and 4096-aligned, got {slice_offset!r}")
    if (
        isinstance(slice_length, bool)
        or not isinstance(slice_length, int)
        or slice_length <= 0
        or (slice_length % PAGE_SIZE) != 0
    ):
        raise ValueError(f"slice_length must be > 0 and 4096-aligned, got {slice_length!r}")

    writable_str = "true" if writable_slice else "false"
    lines = [
        "version = 1",
        "",
        "[boot]",
        f"timeout = {timeout_s}",
        'default = "zizhan-slice-chain"',
        "",
        "[kits]",
        "autoload = false",
        "",
        "[[block_slice]]",
        f'partition = "{part_s}"',
        f'name = "{name_s}"',
        f"offset = {slice_offset}",
        f"length = {slice_length}",
        f"writable = {writable_str}",
        "enabled = true",
        "",
        "[[entry]]",
        'id = "zizhan-slice-chain"',
        'title = "Zizhan UFS ESP Chainloader"',
        'type = "efi"',
        'path = "ZizhanSliceChain.efi"',
    ]
    return "\n".join(lines) + "\n"


def _compute_fat16_geometry(total_bytes: int) -> dict[str, int]:
    """Compute standards-compliant 4K-aligned FAT16 geometry (4085 <= clusters <= 65524)."""
    if isinstance(total_bytes, bool) or not isinstance(total_bytes, int) or total_bytes <= 0:
        raise ValueError(f"invalid FAT16 size: {total_bytes!r}")
    if (total_bytes % PAGE_SIZE) != 0:
        raise ValueError(f"FAT16 size {total_bytes} must be 4096-byte aligned")
    total_sectors = total_bytes // FAT16_SECTOR_SIZE
    root_dir_sectors = (FAT16_ROOT_ENT_CNT * 32) // FAT16_SECTOR_SIZE
    for spc in (1, 2, 4, 8, 16, 32):
        fat_sectors = 0
        for _ in range(16):
            data_sectors = (
                total_sectors - FAT16_RESERVED_SECTORS - FAT16_NUM_FATS * fat_sectors - root_dir_sectors
            )
            if data_sectors <= 0:
                break
            clusters = data_sectors // spc
            needed = ((clusters + 2) * 2 + FAT16_SECTOR_SIZE - 1) // FAT16_SECTOR_SIZE
            needed_4k = ((needed + 7) // 8) * 8
            if needed_4k == fat_sectors:
                break
            fat_sectors = needed_4k
        data_sectors = (
            total_sectors - FAT16_RESERVED_SECTORS - FAT16_NUM_FATS * fat_sectors - root_dir_sectors
        )
        clusters = data_sectors // spc if data_sectors > 0 else 0
        if (
            FAT16_MIN_CLUSTERS <= clusters <= FAT16_MAX_CLUSTERS
            and fat_sectors * FAT16_SECTOR_SIZE >= (clusters + 2) * 2
        ):
            root_start_sec = FAT16_RESERVED_SECTORS + FAT16_NUM_FATS * fat_sectors
            data_start_sec = root_start_sec + root_dir_sectors
            return {
                "fat_type": 16,
                "total_bytes": total_bytes,
                "bytes_per_sector": FAT16_SECTOR_SIZE,
                "sectors_per_cluster": spc,
                "cluster_bytes": spc * FAT16_SECTOR_SIZE,
                "reserved_sectors": FAT16_RESERVED_SECTORS,
                "num_fats": FAT16_NUM_FATS,
                "root_ent_cnt": FAT16_ROOT_ENT_CNT,
                "root_dir_sectors": root_dir_sectors,
                "root_start_bytes": root_start_sec * FAT16_SECTOR_SIZE,
                "total_sectors": total_sectors,
                "fat_sectors": fat_sectors,
                "data_start_sector": data_start_sec,
                "data_start_bytes": data_start_sec * FAT16_SECTOR_SIZE,
                "total_clusters": clusters,
            }
    raise ValueError(f"cannot compute valid FAT16 geometry for size {total_bytes} bytes")


def _pack_stage1_fat16(
    files: dict[str, bytes],
    total_bytes: int,
    *,
    volume_label: str = DEFAULT_VOLUME_LABEL,
) -> tuple[bytes, dict[str, int]]:
    """Deterministically pack files into a 4K-aligned pure-Python FAT16 volume."""
    stage = _load_esp_stage()
    vol_label11 = stage._validate_volume_label(volume_label)
    geom = _compute_fat16_geometry(total_bytes)

    tree: dict[str, Any] = {"dirs": {}, "files": {}}
    for rel in sorted(files.keys()):
        parts = Path(rel).parts
        if not parts or parts[0] in ("/", "\\") or ".." in parts:
            raise ValueError(f"unsafe relative FAT path: {rel!r}")
        node = tree
        for d in parts[:-1]:
            node = node["dirs"].setdefault(d, {"dirs": {}, "files": {}})
        node["files"][parts[-1]] = files[rel]

    cluster_bytes = geom["cluster_bytes"]
    total_clusters = geom["total_clusters"]
    fat: list[int] = [0xFFF8, FAT16_EOC]
    cluster_writes: list[tuple[int, bytes]] = []

    def alloc_chain(n_clusters: int) -> list[int]:
        if n_clusters <= 0:
            return []
        start = len(fat)
        if start + n_clusters - 2 > total_clusters:
            raise ValueError(f"FAT16 image ({total_bytes} bytes) out of space")
        chain: list[int] = []
        for i in range(n_clusters):
            c = start + i
            fat.append((c + 1) if (i + 1 < n_clusters) else FAT16_EOC)
            chain.append(c)
        return chain

    def _estimate_dir_bytes(node: dict[str, Any], is_root: bool) -> int:
        used: set[bytes] = set()
        size = 32 if is_root else 64
        for name in sorted(node["dirs"].keys()):
            sfn, need_lfn = stage._make_short_name(name, used)
            size += (len(stage._encode_lfn_entries(name, sfn)) if need_lfn else 0) + 32
        for name in sorted(node["files"].keys()):
            sfn, need_lfn = stage._make_short_name(name, used)
            size += (len(stage._encode_lfn_entries(name, sfn)) if need_lfn else 0) + 32
        return max(32, size + 32)

    def _populate_subdir(node: dict[str, Any], parent_cluster: int) -> int:
        est = _estimate_dir_bytes(node, is_root=False)
        n_clus = (est + cluster_bytes - 1) // cluster_bytes
        chain = alloc_chain(n_clus)
        my_clus = chain[0]
        used: set[bytes] = set()
        buf = bytearray()
        buf.extend(stage._encode_sfn_entry(b".          ", 0x10, my_clus, 0))
        buf.extend(stage._encode_sfn_entry(b"..         ", 0x10, parent_cluster, 0))
        for dname in sorted(node["dirs"].keys()):
            sfn, need_lfn = stage._make_short_name(dname, used)
            child_clus = _populate_subdir(node["dirs"][dname], my_clus)
            if need_lfn:
                buf.extend(stage._encode_lfn_entries(dname, sfn))
            buf.extend(stage._encode_sfn_entry(sfn, 0x10, child_clus, 0))
        for fname in sorted(node["files"].keys()):
            payload = node["files"][fname]
            sfn, need_lfn = stage._make_short_name(fname, used)
            if payload:
                fchain = alloc_chain((len(payload) + cluster_bytes - 1) // cluster_bytes)
                f_first = fchain[0]
                cluster_writes.append((f_first, payload))
            else:
                f_first = 0
            if need_lfn:
                buf.extend(stage._encode_lfn_entries(fname, sfn))
            buf.extend(stage._encode_sfn_entry(sfn, 0x20, f_first, len(payload)))
        buf.extend(bytes(n_clus * cluster_bytes - len(buf)))
        cluster_writes.append((my_clus, bytes(buf)))
        return my_clus

    # Build root directory (fixed area in FAT16, parent_cluster=0 for child '..')
    root_used: set[bytes] = set()
    root_buf = bytearray()
    root_buf.extend(stage._encode_sfn_entry(vol_label11, 0x08, 0, 0))
    for dname in sorted(tree["dirs"].keys()):
        sfn, need_lfn = stage._make_short_name(dname, root_used)
        child_clus = _populate_subdir(tree["dirs"][dname], 0)
        if need_lfn:
            root_buf.extend(stage._encode_lfn_entries(dname, sfn))
        root_buf.extend(stage._encode_sfn_entry(sfn, 0x10, child_clus, 0))
    for fname in sorted(tree["files"].keys()):
        payload = tree["files"][fname]
        sfn, need_lfn = stage._make_short_name(fname, root_used)
        if payload:
            fchain = alloc_chain((len(payload) + cluster_bytes - 1) // cluster_bytes)
            f_first = fchain[0]
            cluster_writes.append((f_first, payload))
        else:
            f_first = 0
        if need_lfn:
            root_buf.extend(stage._encode_lfn_entries(fname, sfn))
        root_buf.extend(stage._encode_sfn_entry(sfn, 0x20, f_first, len(payload)))
    root_dir_bytes = geom["root_dir_sectors"] * FAT16_SECTOR_SIZE
    if len(root_buf) > root_dir_bytes:
        raise ValueError("FAT16 root directory overflow")
    root_buf.extend(bytes(root_dir_bytes - len(root_buf)))

    # Assemble BPB
    bpb = bytearray(FAT16_SECTOR_SIZE)
    bpb[0:3] = b"\xeb\x3c\x90"
    bpb[3:11] = b"MSWIN4.1"
    struct.pack_into("<H", bpb, 11, geom["bytes_per_sector"])
    bpb[13] = geom["sectors_per_cluster"]
    struct.pack_into("<H", bpb, 14, geom["reserved_sectors"])
    bpb[16] = geom["num_fats"]
    struct.pack_into("<H", bpb, 17, geom["root_ent_cnt"])
    if geom["total_sectors"] < 65536:
        struct.pack_into("<H", bpb, 19, geom["total_sectors"])
        struct.pack_into("<I", bpb, 32, 0)
    else:
        struct.pack_into("<H", bpb, 19, 0)
        struct.pack_into("<I", bpb, 32, geom["total_sectors"])
    bpb[21] = 0xF8
    struct.pack_into("<H", bpb, 22, geom["fat_sectors"])
    struct.pack_into("<H", bpb, 24, 63)
    struct.pack_into("<H", bpb, 26, 255)
    struct.pack_into("<I", bpb, 28, 0)
    bpb[36] = 0x80
    bpb[38] = 0x29
    struct.pack_into("<I", bpb, 39, FAT16_VOLUME_ID_FIXED)
    bpb[43:54] = vol_label11
    bpb[54:62] = b"FAT16   "
    bpb[510:512] = b"\x55\xaa"

    fat_bytes_len = geom["fat_sectors"] * FAT16_SECTOR_SIZE
    fat_buf = bytearray(fat_bytes_len)
    for idx, val in enumerate(fat):
        struct.pack_into("<H", fat_buf, idx * 2, val)

    img = bytearray(total_bytes)
    img[0:FAT16_SECTOR_SIZE] = bpb
    fat1_off = geom["reserved_sectors"] * FAT16_SECTOR_SIZE
    img[fat1_off : fat1_off + fat_bytes_len] = fat_buf
    fat2_off = fat1_off + fat_bytes_len
    img[fat2_off : fat2_off + fat_bytes_len] = fat_buf
    root_off = geom["root_start_bytes"]
    img[root_off : root_off + root_dir_bytes] = root_buf
    data_base = geom["data_start_bytes"]
    for start_clus, payload in cluster_writes:
        off = data_base + (start_clus - 2) * cluster_bytes
        img[off : off + len(payload)] = payload
    return bytes(img), geom


def _pack_stage1_fat32(
    files: dict[str, bytes],
    total_bytes: int,
    *,
    volume_label: str = DEFAULT_VOLUME_LABEL,
) -> tuple[bytes, dict[str, int]]:
    """Deterministically pack files into a 4K-aligned pure-Python FAT32 volume."""
    stage = _load_esp_stage()
    vol_label11 = stage._validate_volume_label(volume_label)
    geom = stage._compute_fat32_geometry(total_bytes)
    tree: dict[str, Any] = {"dirs": {}, "files": {}}
    for rel in sorted(files.keys()):
        parts = Path(rel).parts
        if not parts or parts[0] in ("/", "\\") or ".." in parts:
            raise ValueError(f"unsafe relative FAT path: {rel!r}")
        node = tree
        for d in parts[:-1]:
            node = node["dirs"].setdefault(d, {"dirs": {}, "files": {}})
        node["files"][parts[-1]] = files[rel]

    cluster_bytes = geom["cluster_bytes"]
    total_clusters = geom["total_clusters"]
    fat: list[int] = [0x0FFFFFF8, stage.FAT32_EOC]
    writes: list[tuple[int, bytes]] = []

    def alloc_chain(n_clusters: int) -> list[int]:
        if n_clusters <= 0:
            return []
        start = len(fat)
        if start + n_clusters - 2 > total_clusters:
            raise ValueError(f"FAT32 image ({total_bytes} bytes) out of space")
        chain: list[int] = []
        for i in range(n_clusters):
            c = start + i
            fat.append((c + 1) if (i + 1 < n_clusters) else stage.FAT32_EOC)
            chain.append(c)
        return chain

    def _populate(node: dict[str, Any], parent_clus: int, is_root: bool) -> int:
        used: set[bytes] = set()
        est = 32 if is_root else 64
        for name in sorted(node["dirs"].keys()):
            sfn, nl = stage._make_short_name(name, used)
            est += (len(stage._encode_lfn_entries(name, sfn)) if nl else 0) + 32
        for name in sorted(node["files"].keys()):
            sfn, nl = stage._make_short_name(name, used)
            est += (len(stage._encode_lfn_entries(name, sfn)) if nl else 0) + 32
        n_clus = (max(32, est + 32) + cluster_bytes - 1) // cluster_bytes
        my_clus = alloc_chain(n_clus)[0]
        used.clear()
        buf = bytearray()
        if is_root:
            buf.extend(stage._encode_sfn_entry(vol_label11, 0x08, 0, 0))
        else:
            buf.extend(stage._encode_sfn_entry(b".          ", 0x10, my_clus, 0))
            buf.extend(stage._encode_sfn_entry(b"..         ", 0x10, 0 if parent_clus == 2 else parent_clus, 0))
        for dname in sorted(node["dirs"].keys()):
            sfn, nl = stage._make_short_name(dname, used)
            child = _populate(node["dirs"][dname], my_clus, False)
            if nl:
                buf.extend(stage._encode_lfn_entries(dname, sfn))
            buf.extend(stage._encode_sfn_entry(sfn, 0x10, child, 0))
        for fname in sorted(node["files"].keys()):
            payload = node["files"][fname]
            sfn, nl = stage._make_short_name(fname, used)
            if payload:
                f_first = alloc_chain((len(payload) + cluster_bytes - 1) // cluster_bytes)[0]
                writes.append((f_first, payload))
            else:
                f_first = 0
            if nl:
                buf.extend(stage._encode_lfn_entries(fname, sfn))
            buf.extend(stage._encode_sfn_entry(sfn, 0x20, f_first, len(payload)))
        buf.extend(bytes(n_clus * cluster_bytes - len(buf)))
        writes.append((my_clus, bytes(buf)))
        return my_clus

    _populate(tree, 0, True)
    used_clus = len(fat) - 2
    free_clus = max(0, total_clusters - used_clus)
    next_free = len(fat) if free_clus > 0 else 0xFFFFFFFF
    bpb, fsinfo = stage._build_fat32_boot_and_fsinfo(geom, vol_label11, free_clus, next_free)
    fat_bytes_len = geom["fat_sectors"] * stage.FAT32_SECTOR_SIZE
    fat_buf = bytearray(fat_bytes_len)
    for i, val in enumerate(fat):
        struct.pack_into("<I", fat_buf, i * 4, val)

    img = bytearray(total_bytes)
    img[0:512] = bpb
    img[512:1024] = fsinfo
    img[6 * 512 : 7 * 512] = bpb
    img[7 * 512 : 8 * 512] = fsinfo
    fat1_off = geom["reserved_sectors"] * 512
    img[fat1_off : fat1_off + fat_bytes_len] = fat_buf
    img[fat1_off + fat_bytes_len : fat1_off + 2 * fat_bytes_len] = fat_buf
    data_base = geom["data_start_bytes"]
    for start_clus, payload in writes:
        off = data_base + (start_clus - 2) * cluster_bytes
        img[off : off + len(payload)] = payload
    geom["fat_type"] = 32
    return bytes(img), geom


def inspect_fat_image_bytes(fat_raw: bytes) -> dict[str, bytes]:
    """Read-only FAT16/FAT32 parser returning {rel_posix_path: file_bytes}."""
    stage = _load_esp_stage()
    if len(fat_raw) < 512 * 16 or fat_raw[510:512] != b"\x55\xaa":
        raise ValueError("FAT image missing 0x55AA boot signature")
    bps = struct.unpack_from("<H", fat_raw, 11)[0]
    spc = fat_raw[13]
    rsvd = struct.unpack_from("<H", fat_raw, 14)[0]
    num_fats = fat_raw[16]
    root_ent = struct.unpack_from("<H", fat_raw, 17)[0]
    tot_sec16 = struct.unpack_from("<H", fat_raw, 19)[0]
    fat16_sz = struct.unpack_from("<H", fat_raw, 22)[0]
    tot_sec32 = struct.unpack_from("<I", fat_raw, 32)[0]
    if bps != 512 or spc == 0 or (spc & (spc - 1)) != 0 or num_fats < 1:
        raise ValueError("invalid FAT BPB geometry")
    tot_sec = tot_sec16 if tot_sec16 != 0 else tot_sec32
    if tot_sec * bps != len(fat_raw):
        raise ValueError(f"FAT BPB sectors {tot_sec * bps} != image size {len(fat_raw)}")
    cbytes = bps * spc

    is_fat32 = fat16_sz == 0
    if is_fat32:
        fat_sz = struct.unpack_from("<I", fat_raw, 36)[0]
        root_clus = struct.unpack_from("<I", fat_raw, 44)[0]
        root_dir_secs = 0
    else:
        fat_sz = fat16_sz
        root_clus = 0
        root_dir_secs = ((root_ent * 32) + bps - 1) // bps

    fat1_off = rsvd * bps
    fat_bytes = fat_sz * bps
    fat1 = fat_raw[fat1_off : fat1_off + fat_bytes]
    if num_fats >= 2:
        fat2 = fat_raw[fat1_off + fat_bytes : fat1_off + 2 * fat_bytes]
        if fat2 != fat1:
            raise ValueError("FAT1 and FAT2 tables do not match")

    root_off = fat1_off + num_fats * fat_bytes
    data_base = root_off + root_dir_secs * bps
    total_clusters = (len(fat_raw) - data_base) // cbytes

    def follow_chain(start_c: int) -> list[int]:
        if start_c == 0:
            return []
        chain: list[int] = []
        seen: set[int] = set()
        cur = start_c
        while True:
            if cur < 2 or cur >= total_clusters + 2 or cur in seen:
                raise ValueError(f"invalid FAT cluster link {cur}")
            seen.add(cur)
            chain.append(cur)
            if is_fat32:
                nxt = struct.unpack_from("<I", fat1, cur * 4)[0] & 0x0FFFFFFF
                if nxt >= 0x0FFFFFF8:
                    break
            else:
                nxt = struct.unpack_from("<H", fat1, cur * 2)[0]
                if nxt >= 0xFFF8:
                    break
            cur = nxt
        return chain

    def read_chain(chain: list[int], limit: int | None = None) -> bytes:
        out = bytearray()
        rem = limit
        for c in chain:
            start = data_base + (c - 2) * cbytes
            take = cbytes if rem is None else min(cbytes, rem)
            if take <= 0:
                break
            out.extend(fat_raw[start : start + take])
            if rem is not None:
                rem -= take
                if rem <= 0:
                    break
        return bytes(out)

    extracted: dict[str, bytes] = {}

    def walk_raw_dir(raw_dir: bytes, prefix: str, depth: int) -> None:
        if depth > 16:
            raise ValueError("FAT directory nesting depth exceeded")
        lfn_buf: list[bytes] = []
        for off in range(0, len(raw_dir), 32):
            ent = raw_dir[off : off + 32]
            if len(ent) < 32 or ent[0] == 0x00:
                break
            if ent[0] == 0xE5:
                lfn_buf.clear()
                continue
            attr = ent[11]
            if attr == 0x0F:
                lfn_buf.append(ent)
                continue
            if attr & 0x08:
                lfn_buf.clear()
                continue
            short11 = ent[0:11]
            name = stage._decode_lfn_parts(lfn_buf, short11) or stage._decode_sfn(short11)
            lfn_buf.clear()
            if name in (".", ".."):
                continue
            hi = struct.unpack_from("<H", ent, 20)[0] if is_fat32 else 0
            lo = struct.unpack_from("<H", ent, 26)[0]
            fclus = (hi << 16) | lo
            fsize = struct.unpack_from("<I", ent, 28)[0]
            rel = f"{prefix}/{name}" if prefix else name
            if attr & 0x10:
                walk_raw_dir(read_chain(follow_chain(fclus)), rel, depth + 1)
            else:
                extracted[rel] = read_chain(follow_chain(fclus), limit=fsize)

    if is_fat32:
        walk_raw_dir(read_chain(follow_chain(root_clus)), "", 0)
    else:
        walk_raw_dir(fat_raw[root_off : root_off + root_dir_secs * bps], "", 0)
    return extracted


def _extract_pongfat_from_ramdisk(ramdisk: bytes) -> bytes | None:
    """If ramdisk contains a valid PONGFAT1 envelope, return its inner FAT bytes."""
    if len(ramdisk) < PONGFAT_HEADER_BYTES + 512:
        return None
    idx = ramdisk.find(PONGFAT_MAGIC)
    if idx < 0 or idx + PONGFAT_HEADER_BYTES + 512 > len(ramdisk):
        return None
    ver, hdr_bytes = struct.unpack_from("<2I", ramdisk, idx + 8)
    fat_size = struct.unpack_from("<Q", ramdisk, idx + 16)[0]
    crc_want = struct.unpack_from("<I", ramdisk, idx + 24)[0]
    if ver != 1 or hdr_bytes != PONGFAT_HEADER_BYTES:
        return None
    fat_start = idx + PONGFAT_HEADER_BYTES
    if fat_start + fat_size > len(ramdisk):
        return None
    fat_raw = ramdisk[fat_start : fat_start + fat_size]
    if (zlib.crc32(fat_raw) & 0xFFFFFFFF) != crc_want:
        return None
    return fat_raw


def _parse_android_boot_template(template: bytes) -> dict[str, Any]:
    """Parse Android Boot v2 or v4 image template read-only."""
    if len(template) < PAGE_SIZE or template[:8] != BOOT_MAGIC:
        raise ValueError("boot template missing ANDROID! magic")
    header_version = struct.unpack_from("<I", template, 40)[0]
    if header_version == 4:
        kernel_size, old_ramdisk_size, os_version, header_size = struct.unpack_from("<4I", template, 8)
        signature_size = struct.unpack_from("<I", template, 1580)[0]
        if kernel_size == 0 or header_size != BOOT_V4_HEADER_SIZE or signature_size not in (0, 4096):
            raise ValueError(
                f"invalid Android boot v4 template: kernel_size={kernel_size}, "
                f"header_size={header_size}, signature_size={signature_size}"
            )
        ramdisk_at = PAGE_SIZE + _align_up(kernel_size, PAGE_SIZE)
        after_ramdisk = ramdisk_at + _align_up(old_ramdisk_size, PAGE_SIZE)
        if signature_size == 4096:
            if len(template) != after_ramdisk + 4096:
                raise ValueError(
                    f"boot v4 template size {len(template)} != expected {after_ramdisk + 4096}"
                )
            sig_tail = template[after_ramdisk:]
        else:
            if len(template) not in (after_ramdisk, after_ramdisk + 4096):
                raise ValueError(
                    f"boot v4 template size {len(template)} unexpected for signature_size=0"
                )
            sig_tail = template[after_ramdisk:]
        return {
            "header_version": 4,
            "page_size": PAGE_SIZE,
            "kernel_size": kernel_size,
            "old_ramdisk_size": old_ramdisk_size,
            "old_ramdisk": template[ramdisk_at : ramdisk_at + old_ramdisk_size],
            "ramdisk_at": ramdisk_at,
            "sig_tail": sig_tail,
            "signature_size": signature_size,
            "os_version": os_version,
        }
    if header_version == 2:
        kernel_size, _k_addr, old_ramdisk_size, _r_addr, second_size, _s_addr, _tags, page_size = (
            struct.unpack_from("<8I", template, 8)
        )
        if kernel_size == 0 or page_size not in (2048, 4096, 8192, 16384):
            raise ValueError(
                f"invalid Android boot v2 template: kernel_size={kernel_size}, page_size={page_size}"
            )
        rec_dtbo_size = struct.unpack_from("<I", template, 1632)[0]
        dtb_size = struct.unpack_from("<I", template, 1648)[0]
        ramdisk_at = page_size + _align_up(kernel_size, page_size)
        after_ramdisk = ramdisk_at + _align_up(old_ramdisk_size, page_size)
        min_tail = _align_up(second_size, page_size) + _align_up(rec_dtbo_size, page_size) + _align_up(dtb_size, page_size)
        if len(template) < after_ramdisk + min_tail:
            raise ValueError(
                f"truncated Android boot v2 template: size={len(template)} < {after_ramdisk + min_tail}"
            )
        return {
            "header_version": 2,
            "page_size": page_size,
            "kernel_size": kernel_size,
            "old_ramdisk_size": old_ramdisk_size,
            "old_ramdisk": template[ramdisk_at : ramdisk_at + old_ramdisk_size],
            "ramdisk_at": ramdisk_at,
            "second_size": second_size,
            "rec_dtbo_size": rec_dtbo_size,
            "dtb_size": dtb_size,
            "tail": template[after_ramdisk:],
        }
    raise ValueError(f"unsupported Android boot header_version={header_version} (expected 2 or 4)")


def wrap_pongfat1(fat_bytes: bytes) -> tuple[bytes, int]:
    """Wrap raw FAT image bytes into a 4096-byte PONGFAT1 header + payload."""
    if len(fat_bytes) < 512 or (len(fat_bytes) % 512) != 0:
        raise ValueError(f"FAT payload size {len(fat_bytes)} must be >= 512 and 512-byte aligned")
    crc32 = zlib.crc32(fat_bytes) & 0xFFFFFFFF
    header = bytearray(PONGFAT_HEADER_BYTES)
    struct.pack_into("<8sIIQII", header, 0, PONGFAT_MAGIC, 1, PONGFAT_HEADER_BYTES, len(fat_bytes), crc32, 0)
    ramdisk = bytes(header) + fat_bytes
    if len(ramdisk) > PONGFAT_MAX_INITRD_BYTES:
        raise ValueError(
            f"PONGFAT1 ramdisk {len(ramdisk)} bytes exceeds PongBootMemoryDxe {PONGFAT_MAX_INITRD_BYTES} B limit"
        )
    return ramdisk, crc32


def splice_ramdisk_into_template(template: bytes, parsed: dict[str, Any], ramdisk: bytes) -> bytes:
    """Splice PONGFAT1 ramdisk into Android Boot v2 or v4 template without altering kernel bytes."""
    page_size = parsed["page_size"]
    ramdisk_at = parsed["ramdisk_at"]
    image = bytearray(template[:ramdisk_at])
    pad_len = _align_up(len(ramdisk), page_size) - len(ramdisk)
    if parsed["header_version"] == 4:
        struct.pack_into("<I", image, 12, len(ramdisk))
        image.extend(ramdisk)
        image.extend(bytes(pad_len))
        image.extend(parsed["sig_tail"])
        # Verify invariants
        out_k, out_r = struct.unpack_from("<2I", image, 8)
        if out_k != parsed["kernel_size"] or out_r != len(ramdisk):
            raise ValueError("boot v4 spliced header mismatch")
        if image[page_size:ramdisk_at] != template[page_size:ramdisk_at]:
            raise ValueError("boot v4 kernel slot changed during splice")
    else:
        struct.pack_into("<I", image, 16, len(ramdisk))
        if parsed["rec_dtbo_size"] > 0:
            new_rec_off = ramdisk_at + len(ramdisk) + pad_len + _align_up(parsed["second_size"], page_size)
            struct.pack_into("<Q", image, 1636, new_rec_off)
        image.extend(ramdisk)
        image.extend(bytes(pad_len))
        image.extend(parsed["tail"])
        out_k = struct.unpack_from("<I", image, 8)[0]
        out_r = struct.unpack_from("<I", image, 16)[0]
        if out_k != parsed["kernel_size"] or out_r != len(ramdisk):
            raise ValueError("boot v2 spliced header mismatch")
        if image[page_size:ramdisk_at] != template[page_size:ramdisk_at]:
            raise ValueError("boot v2 kernel slot changed during splice")
    if image[ramdisk_at : ramdisk_at + 8] != PONGFAT_MAGIC:
        raise ValueError("spliced ramdisk missing PONGFAT1 magic")
    return bytes(image)


def build_m4_slice_shell(
    *,
    boot_template: Path,
    slice_offset: int,
    slice_length: int,
    out_dir: Path,
    slice_partition: str = DEFAULT_SLICE_PARTITION,
    slice_name: str = DEFAULT_SLICE_NAME,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    fat_size_mib: int = DEFAULT_FAT_SIZE_MIB,
    writable_slice: bool = False,
    stage1_boot_efi: Path | None = None,
    android_handoff_efi: Path | None = None,
    prebuilt_chainloader_efi: Path | None = None,
    auto_discover_boot_efi: bool = True,
    clang_bin: str | None = None,
    chainloader_src: Path | None = None,
) -> dict[str, Any]:
    """Build compact RAM-only M4 Stage-1 slice shell image and manifest."""
    stage = _load_esp_stage()
    guards.validate_output_dir(out_dir)

    if boot_template.is_symlink() or not boot_template.is_file():
        raise ValueError(f"boot template not found or symlink: {boot_template}")
    if isinstance(fat_size_mib, bool) or not isinstance(fat_size_mib, int) or fat_size_mib < 4 or fat_size_mib > 112:
        raise ValueError(f"--fat-size-mib must be in [4, 112], got {fat_size_mib!r}")
    if fat_size_mib >= 33 and fat_size_mib < stage.MIN_FAT32_SIZE_MIB:
        raise ValueError(
            f"--fat-size-mib={fat_size_mib} falls in FAT16/FAT32 boundary gap; use 4..32 (FAT16) or 34..112 (FAT32)"
        )

    # Validate TOML & slice geometry BEFORE writing any output files.
    stage1_toml = render_stage1_unixnu_toml(
        slice_offset=slice_offset,
        slice_length=slice_length,
        slice_partition=slice_partition,
        slice_name=slice_name,
        timeout_s=timeout_s,
        writable_slice=writable_slice,
    )
    handoff_bytes: bytes | None = None
    handoff_info: dict[str, Any] | None = None
    if android_handoff_efi is not None:
        handoff_info = stage.inspect_pe32plus_arm64(
            android_handoff_efi,
            label="android-handoff-efi",
            allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
        )
        handoff_bytes = android_handoff_efi.read_bytes()
    template_bytes = boot_template.read_bytes()
    parsed_tpl = _parse_android_boot_template(template_bytes)

    # Resolve optional Stage-1 EFI/BOOT/BOOTAA64.EFI (explicit arg > template PongFat > env UniXNU.efi).
    boot_efi_bytes: bytes | None = None
    boot_efi_source: str | None = None
    if stage1_boot_efi is not None:
        stage.inspect_pe32plus_arm64(
            stage1_boot_efi,
            label="stage1-boot-efi",
            allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
        )
        boot_efi_bytes = stage1_boot_efi.read_bytes()
        boot_efi_source = stage1_boot_efi.name
    else:
        tpl_fat = _extract_pongfat_from_ramdisk(parsed_tpl["old_ramdisk"])
        if tpl_fat is not None:
            tpl_files = inspect_fat_image_bytes(tpl_fat)
            for k, v in tpl_files.items():
                if k.upper() == "EFI/BOOT/BOOTAA64.EFI":
                    stage.validate_pe32plus_arm64_bytes(
                        v[:4096],
                        "template:EFI/BOOT/BOOTAA64.EFI",
                        allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
                    )
                    boot_efi_bytes = v
                    boot_efi_source = "template-ramdisk"
                    break
        if boot_efi_bytes is None and auto_discover_boot_efi:
            zsrc = os.environ.get("ZIZHAN_SRC")
            if zsrc:
                cand = Path(zsrc) / "uefi-zizhan/Build/zizhanPkg/RELEASE_CLANGPDB/AARCH64/UniXNU.efi"
                if cand.is_file() and not cand.is_symlink():
                    stage.inspect_pe32plus_arm64(
                        cand,
                        label="UniXNU.efi",
                        allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
                    )
                    boot_efi_bytes = cand.read_bytes()
                    boot_efi_source = "uefi-zizhan-build"

    if prebuilt_chainloader_efi is not None:
        pre_info = stage.inspect_pe32plus_arm64(
            prebuilt_chainloader_efi,
            label="prebuilt-chainloader-efi",
            allowed_subsystems=(stage.PE_SUBSYS_EFI_APP,),
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        chain_efi_path = out_dir / "ZizhanSliceChain.efi"
        chain_bytes = prebuilt_chainloader_efi.read_bytes()
        _atomic_write_bytes(chain_efi_path, chain_bytes)
        chain_info = {
            "compiler": "prebuilt",
            "source": prebuilt_chainloader_efi.name,
            **pre_info,
        }
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
        chain_efi_path = out_dir / "ZizhanSliceChain.efi"
        chain_info = compile_slice_chainloader(
            chain_efi_path,
            src_path=chainloader_src,
            clang_bin=clang_bin,
        )
        chain_bytes = chain_efi_path.read_bytes()

    stage1_files: dict[str, bytes] = {
        "EFI/UniXNU/ZizhanSliceChain.efi": chain_bytes,
        "EFI/UniXNU/unixnu.toml": stage1_toml.encode("utf-8"),
    }
    if boot_efi_bytes is not None:
        stage1_files["EFI/BOOT/BOOTAA64.EFI"] = boot_efi_bytes
    if handoff_bytes is not None:
        stage1_files["EFI/UniXNU/AndroidHandoff.efi"] = handoff_bytes

    total_fat_bytes = fat_size_mib * 1024 * 1024
    if fat_size_mib >= stage.MIN_FAT32_SIZE_MIB:
        fat_bytes, fat_geom = _pack_stage1_fat32(stage1_files, total_fat_bytes)
    else:
        fat_bytes, fat_geom = _pack_stage1_fat16(stage1_files, total_fat_bytes)

    # Read-only round-trip verification of the generated FAT volume & zero-kernel invariant.
    verified_files = inspect_fat_image_bytes(fat_bytes)
    for rel, expected_blob in stage1_files.items():
        if rel not in verified_files:
            raise RuntimeError(f"Stage-1 FAT missing {rel}")
        if verified_files[rel] != expected_blob:
            raise RuntimeError(f"Stage-1 FAT content mismatch on {rel}")
    for rel in verified_files:
        if Path(rel).name.lower() in FORBIDDEN_STAGE1_FILENAMES or rel.lower().endswith((".macho", ".adt")):
            raise RuntimeError(f"Stage-1 FAT unexpectedly contains kernel/ADT payload: {rel}")

    ramdisk, pongfat_crc = wrap_pongfat1(fat_bytes)
    shell_img_bytes = splice_ramdisk_into_template(template_bytes, parsed_tpl, ramdisk)

    fat_out_path = out_dir / "stage1-fat.img"
    img_out_path = out_dir / "pong-m4-slice-shell.img"
    manifest_out_path = out_dir / "m4-slice-shell-manifest.json"
    _atomic_write_bytes(fat_out_path, fat_bytes)
    _atomic_write_bytes(img_out_path, shell_img_bytes)

    files_summary = {
        rel: {
            "bytes": len(blob),
            "sha256": _sha256_bytes(blob),
        }
        for rel, blob in sorted(stage1_files.items())
    }
    manifest: dict[str, Any] = {
        "schema": "zizhan-m4-slice-shell-v1",
        "contains_xnu": False,
        "zero_partition_write_enforced": True,
        "header_version": parsed_tpl["header_version"],
        "template_name": boot_template.name,
        "template_sha256": _sha256_bytes(template_bytes),
        "slice": {
            "partition": slice_partition,
            "name": slice_name,
            "offset": slice_offset,
            "length": slice_length,
            "writable": bool(writable_slice),
            "enabled": True,
        },
        "timeout_s": timeout_s,
        "chainloader": chain_info,
        "stage1_boot_efi_included": boot_efi_bytes is not None,
        "stage1_boot_efi_source": boot_efi_source,
        "android_handoff_included": handoff_bytes is not None,
        "android_handoff": handoff_info,
        "stage1_fat": {
            "file": fat_out_path.name,
            "fat_type": fat_geom["fat_type"],
            "size_bytes": len(fat_bytes),
            "sha256": _sha256_bytes(fat_bytes),
            "pongfat_crc32": f"0x{pongfat_crc:08x}",
            "files": files_summary,
        },
        "stage1_unixnu_toml": stage1_toml,
        "output_image": img_out_path.name,
        "image_bytes": len(shell_img_bytes),
        "image_sha256": _sha256_bytes(shell_img_bytes),
        "ram_rehearsal_cmd": f"fastboot boot {img_out_path.name}",
    }
    _atomic_write_text(manifest_out_path, json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--boot-template", required=True, type=Path, help="Android Boot v2/v4 UEFI template image")
    ap.add_argument("--slice-offset", required=True, type=_parse_int_arg, help="4096-aligned userdata byte offset (> 0)")
    ap.add_argument("--slice-length", required=True, type=_parse_int_arg, help="4096-aligned slice byte length (> 0)")
    ap.add_argument("--out", required=True, type=Path, help="Output directory")
    ap.add_argument("--slice-partition", default=DEFAULT_SLICE_PARTITION)
    ap.add_argument("--slice-name", default=DEFAULT_SLICE_NAME)
    ap.add_argument("--timeout-s", type=int, default=DEFAULT_TIMEOUT_S)
    ap.add_argument("--fat-size-mib", type=int, default=DEFAULT_FAT_SIZE_MIB)
    ap.add_argument("--writable-slice", action="store_true", help="Set writable = true on Stage-1 [[block_slice]]")
    ap.add_argument("--stage1-boot-efi", type=Path, default=None, help="Optional Stage-1 UniXNU.efi -> EFI/BOOT/BOOTAA64.EFI")
    ap.add_argument("--android-handoff-efi", type=Path, default=None, help="Optional AndroidHandoff.efi -> EFI/UniXNU/AndroidHandoff.efi")
    ap.add_argument("--prebuilt-chainloader-efi", type=Path, default=None, help="Optional prebuilt ZizhanSliceChain.efi when lld-link is unavailable")
    ap.add_argument("--no-auto-boot-efi", action="store_true", help="Do not auto-discover UniXNU.efi from ZIZHAN_SRC")
    ap.add_argument("--clang-bin", default=None, help="Override LLVM clang path for AArch64 PE/COFF compilation")

    args = ap.parse_args(argv)
    try:
        manifest = build_m4_slice_shell(
            boot_template=args.boot_template,
            slice_offset=args.slice_offset,
            slice_length=args.slice_length,
            out_dir=args.out,
            slice_partition=args.slice_partition,
            slice_name=args.slice_name,
            timeout_s=args.timeout_s,
            fat_size_mib=args.fat_size_mib,
            writable_slice=args.writable_slice,
            stage1_boot_efi=args.stage1_boot_efi,
            android_handoff_efi=args.android_handoff_efi,
            prebuilt_chainloader_efi=args.prebuilt_chainloader_efi,
            auto_discover_boot_efi=not args.no_auto_boot_efi,
            clang_bin=args.clang_bin,
        )
        print(json.dumps({
            "ok": True,
            "output_image": manifest["output_image"],
            "image_bytes": manifest["image_bytes"],
            "image_sha256": manifest["image_sha256"],
            "contains_xnu": manifest["contains_xnu"],
            "stage1_boot_efi_included": manifest["stage1_boot_efi_included"],
            "android_handoff_included": manifest["android_handoff_included"],
            "slice": manifest["slice"],
        }, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
