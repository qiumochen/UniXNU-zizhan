#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
r"""DU-790: Pure-host zero-flash UFS ESP staging & validation tool for UniXNU dynamic loading.

Stages an independent `\EFI\UniXNU\` payload tree (unixnu.toml + kernel.macho + kernel.macho.adt +
optional [[block_slice]] entries + manifest.json) that UniXNU's Config.c (UniXNUConfigLoad) can
load from an external UFS FAT/ESP volume without repacking or reflashing boot_b/recovery_b.

Strictly host-side & zero-flash: NEVER touches phone partitions or sealed anchors.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
from typing import Sequence

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

MIN_FULL_ADT_BYTES = 600_000


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            blk = fh.read(1 << 20)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


def parse_block_slice_spec(spec: str) -> dict:
    """Parse PARTITION:NAME:OFFSET:LENGTH[:rw|ro] into a validated [[block_slice]] dict."""
    parts = spec.split(":")
    if len(parts) not in (4, 5):
        raise ValueError(f"malformed --block-slice {spec!r}; expected PART:NAME:OFFSET:LENGTH[:rw|ro]")
    part, name, off_s, len_s = parts[:4]
    mode = parts[4].lower() if len(parts) == 5 else "ro"
    if not part.strip() or not name.strip():
        raise ValueError(f"empty partition or name in --block-slice {spec!r}")
    if mode not in ("ro", "rw"):
        raise ValueError(f"invalid access mode {mode!r} in --block-slice {spec!r}; expected ro or rw")
    offset = int(off_s, 0)
    length = int(len_s, 0)
    if offset < 0 or length <= 0 or (offset % 4096) != 0 or (length % 4096) != 0:
        raise ValueError(f"offset/length must be 4096-aligned and positive in --block-slice {spec!r}")
    return {
        "partition": part.strip(),
        "name": name.strip(),
        "offset": offset,
        "length": length,
        "writable": mode == "rw",
        "enabled": True,
    }


def render_unixnu_toml(
    *,
    title: str,
    boot_args: str,
    timeout_s: int = 3,
    kernel_rel: str = "kernel.macho",
    block_slices: Sequence[dict] = (),
) -> str:
    if '"' in title or "\n" in title or "\r" in title:
        raise ValueError("title must not contain quotes or newlines")
    if '"' in boot_args or "\n" in boot_args or "\r" in boot_args:
        raise ValueError("boot_args must not contain quotes or newlines")
    if timeout_s < 0 or timeout_s > 60:
        raise ValueError(f"timeout_s out of range [0, 60]: {timeout_s}")
    lines = [
        "version = 1",
        f"timeout = {timeout_s}",
        "",
        "[[entry]]",
        f'title = "{title}"',
        'type = "xnu"',
        f'path = "{kernel_rel}"',
        f'args = "{boot_args}"',
    ]
    for sl in block_slices:
        lines.extend(
            [
                "",
                "[[block_slice]]",
                f'partition = "{sl["partition"]}"',
                f'name = "{sl["name"]}"',
                f'offset = {sl["offset"]}',
                f'length = {sl["length"]}',
                f'writable = {"true" if sl["writable"] else "false"}',
                f'enabled = {"true" if sl.get("enabled", True) else "false"}',
            ]
        )
    return "\n".join(lines) + "\n"


def stage_esp_tree(
    *,
    output_dir: Path,
    kernel_path: Path,
    adt_path: Path,
    boot_args: str,
    title: str = "iPadOS 18 (zizhan ESP)",
    attended: bool = False,
    allow_small_adt: bool = False,
    block_slices: Sequence[dict] = (),
) -> dict:
    """Validate inputs and stage an isolated EFI/UniXNU tree with a SHA-256 manifest."""
    guards.validate_output_dir(output_dir)
    if not kernel_path.is_file():
        raise ValueError(f"kernel not found: {kernel_path}")
    if not adt_path.is_file():
        raise ValueError(f"ADT not found: {adt_path}")

    adt_size = adt_path.stat().st_size
    if not allow_small_adt and adt_size < MIN_FULL_ADT_BYTES:
        raise ValueError(
            f"refusing truncated ADT ({adt_size} bytes < {MIN_FULL_ADT_BYTES}); full 642 KB ADT required"
        )

    tokens = [tok for tok in boot_args.split() if tok]
    guards.validate_boot_args_bounds(boot_args, [], max_cmdline=1020)
    guards.validate_unattended_args(tokens, attended=attended)

    efi_dir = output_dir / "EFI" / "UniXNU"
    efi_dir.mkdir(parents=True, exist_ok=True)
    dst_kernel = efi_dir / "kernel.macho"
    dst_adt = efi_dir / "kernel.macho.adt"
    dst_toml = efi_dir / "unixnu.toml"

    shutil.copy2(kernel_path, dst_kernel)
    shutil.copy2(adt_path, dst_adt)
    toml_text = render_unixnu_toml(
        title=title,
        boot_args=boot_args,
        block_slices=block_slices,
    )
    dst_toml.write_text(toml_text, encoding="utf-8")

    manifest = {
        "schema_version": 1,
        "attended": attended,
        "cmdline_bytes": len(boot_args.encode("utf-8")),
        "files": {
            "EFI/UniXNU/kernel.macho": {
                "bytes": dst_kernel.stat().st_size,
                "sha256": sha256_file(dst_kernel),
            },
            "EFI/UniXNU/kernel.macho.adt": {
                "bytes": dst_adt.stat().st_size,
                "sha256": sha256_file(dst_adt),
            },
            "EFI/UniXNU/unixnu.toml": {
                "bytes": dst_toml.stat().st_size,
                "sha256": sha256_file(dst_toml),
            },
        },
        "block_slices": list(block_slices),
    }
    (output_dir / "esp-manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def verify_esp_tree(esp_dir: Path) -> dict:
    """Verify staged EFI/UniXNU files match esp-manifest.json SHA-256 digests."""
    mpath = esp_dir / "esp-manifest.json"
    if not mpath.is_file():
        raise ValueError(f"missing esp-manifest.json in {esp_dir}")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    for rel, meta in manifest.get("files", {}).items():
        fp = esp_dir / rel
        if not fp.is_file():
            raise ValueError(f"missing staged file {rel}")
        got_sha = sha256_file(fp)
        if got_sha != meta["sha256"]:
            raise ValueError(f"SHA-256 mismatch on {rel}: got {got_sha} != {meta['sha256']}")
        if fp.stat().st_size != meta["bytes"]:
            raise ValueError(f"size mismatch on {rel}")
    return manifest


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_stage = sub.add_parser("stage", help="Stage EFI/UniXNU tree + esp-manifest.json")
    p_stage.add_argument("--out", required=True, type=Path)
    p_stage.add_argument("--kernel", required=True, type=Path)
    p_stage.add_argument("--adt", required=True, type=Path)
    p_stage.add_argument("--boot-args", required=True)
    p_stage.add_argument("--title", default="iPadOS 18 (zizhan ESP)")
    p_stage.add_argument("--attended", action="store_true")
    p_stage.add_argument("--allow-small-adt", action="store_true")
    p_stage.add_argument("--block-slice", action="append", default=[])

    p_verify = sub.add_parser("verify", help="Verify staged ESP tree against esp-manifest.json")
    p_verify.add_argument("--dir", required=True, type=Path)

    args = ap.parse_args(argv)
    if args.cmd == "stage":
        slices = [parse_block_slice_spec(s) for s in args.block_slice]
        manifest = stage_esp_tree(
            output_dir=args.out,
            kernel_path=args.kernel,
            adt_path=args.adt,
            boot_args=args.boot_args,
            title=args.title,
            attended=args.attended,
            allow_small_adt=args.allow_small_adt,
            block_slices=slices,
        )
        print(json.dumps({"ok": True, "cmdline_bytes": manifest["cmdline_bytes"], "files": len(manifest["files"])}))
        return 0
    manifest = verify_esp_tree(args.dir)
    print(json.dumps({"ok": True, "verified_files": len(manifest["files"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
