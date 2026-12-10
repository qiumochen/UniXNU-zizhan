#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DAILY-02 (D2-01): Host packaging, sealed-anchor, boot-arg bound, and pre-round safety guards.

Pure-Python read-only validators shared by scripts/build-ipados18-prelinked-boot.py,
scripts/make-pong-adt-ipados18.py, tools/zizhan/mac/cycle.sh, cycle-resume.sh and
os-trial-edit.py. Never invokes adb/fastboot or modifies any disk image.

Gate B merge 2-line hook points for parallel-locked files:
1. tools/zizhan/mac/ci_boot_ufs.sh (before `OUT=$SRC/out/$NAME; rm -rf "$OUT"` and before `subprocess.run(cmd)`):
   python3 "$SRC/UniXNU-zizhan/scripts/zizhan_boot_guards.py" check-name "$NAME"
   validate_unattended_args(args + moved, attended=attended)  # or ensure_unattended_autoreset(args, attended=attended)
2. scripts/build-ipados18-bootimg-local.py (after building `boot_args`):
   from zizhan_boot_guards import validate_output_dir, validate_boot_args_bounds
   validate_output_dir(out); validate_boot_args_bounds(boot_args, args.chosen_blob)
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import sys

VALID_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
VALID_TRIAL_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# Sealed out/ directories and baseline boot artifacts that must never be overwritten or rm -rf'd.
PROTECTED_OUT_NAMES = frozenset({
    "video-8",
    "next-vpu04-isphysmem-attended-1201",
    "gateb5-combined-1201",
    "u04-tier1-1130",
    "zizhan-uefi.img",
    "ramoops-dump.img",
})

# Sealed work/ directories, repositories, and baseline OS roots that must never be overwritten.
PROTECTED_DIR_COMPONENTS = frozenset({
    "m1-firstsound",
    "build-play206",
    "m3-standalone-1129",
    "m3-hardened-build-1201",
    "UniXNU-zizhan",
    "uefi-zizhan",
    "pong-work",
    "xnu-src",
})

PROTECTED_TRIAL_NAMES = frozenset({
    "prepared",
    "decrypted",
    "restore",
    "template",
    "display-final-g370",
    "g387-native-hold",
    "vpu04-v35-64g",
    "vpu03b2-v34-64g",
    "next-cand-v28-64g",
    "sens-hal-v27-64g",
    "sens-hal-v26-64g",
})

# Known-good stock Android boot_b return image SHA-256 (DAILY-01 anchor #8).
DEFAULT_ANDROID_RETURN_SHA256 = "754e6bd04ab9f7a24cd26b4b9aa5c974ff6333156c98aa30317d61a2c1f1a7c3"

MAX_CMDLINE_UTF8_BYTES = 1023
MAX_PRELINK_CMDLINE_UTF8_BYTES = 1020
MAX_CHOSEN_BOOT_ARGS_BYTES = 1020
MAX_COMBINED_BOOT_ARGS_BYTES = 2047
DEFAULT_MAX_BATTERY_TEMP_TENTHS_C = 430


def canonical_bootarg_key(token: str) -> str:
    key = token.split("=", 1)[0]
    if key.startswith("-") and key != "-v" and not key.startswith("-apfs"):
        return key[1:]
    return key


def parse_u32_bootarg(token: str) -> int:
    if "=" not in token:
        return 1
    raw = token.split("=", 1)[1].strip()
    if not raw:
        raise ValueError(f"empty integer boot-arg value in {token!r}")
    neg = raw.startswith("-")
    body = raw[1:] if raw[:1] in "+-" else raw
    try:
        if body.startswith(("0x", "0X")):
            val = int(body, 16)
        elif body.startswith("0") and len(body) > 1 and body.isdigit():
            val = int(body, 8)
        else:
            val = int(body, 10)
    except ValueError as exc:
        raise ValueError(f"invalid integer boot-arg {token!r}: {exc}") from None
    if neg:
        val = -val
    return val & 0xFFFFFFFF


def lookup_uint_bootarg(tokens: list[str] | tuple[str, ...], name: str, default: int | None = None) -> int | None:
    found = default
    for tok in tokens:
        if canonical_bootarg_key(tok) == name:
            found = parse_u32_bootarg(tok)
    return found


def validate_output_name(name: str) -> str:
    if not name or name in (".", "..") or not VALID_NAME_RE.fullmatch(name):
        raise ValueError(f"invalid output name {name!r}: must match ^[A-Za-z0-9._-]+$ without path traversal")
    if name in PROTECTED_OUT_NAMES:
        raise ValueError(f"refusing to touch sealed anchor output {name!r}")
    if name in PROTECTED_DIR_COMPONENTS:
        raise ValueError(f"refusing to touch protected anchor component {name!r}")
    return name


def validate_trial_name(name: str, *, allow_reinstall: bool = False) -> str:
    if not name or not VALID_TRIAL_RE.fullmatch(name):
        raise ValueError(f"invalid OS trial name {name!r}: must match ^[A-Za-z0-9_-]+$")
    if name in ("prepared", "decrypted", "restore", "template"):
        raise ValueError(f"refusing to modify read-only base OS directory {name!r}")
    if not allow_reinstall and name in PROTECTED_TRIAL_NAMES:
        raise ValueError(f"refusing to overwrite sealed OS trial {name!r}; choose a new trial name")
    return name


def validate_output_dir(output_dir: Path | str) -> Path:
    raw = Path(output_dir)
    if any(part == ".." for part in raw.parts):
        raise ValueError(f"refusing relative parent traversal in output directory {output_dir!r}")
    resolved = raw.resolve()
    name = resolved.name
    if not name or name in ("/", "."):
        raise ValueError(f"refusing root/empty output directory {output_dir!r}")
    if name in PROTECTED_OUT_NAMES:
        raise ValueError(f"refusing to overwrite sealed output anchor {str(resolved)!r}")
    for part in resolved.parts:
        if part in ("m1-firstsound", "build-play206", "m3-standalone-1129", "m3-hardened-build-1201"):
            raise ValueError(f"refusing output path inside sealed anchor {part!r}: {resolved}")
    return resolved


def validate_chosen_boot_args_bytes(data: bytes) -> int:
    if not data:
        raise ValueError("/chosen/zizhan-boot-args blob must not be empty")
    body = data[:-1] if data.endswith(b"\x00") else data
    if b"\x00" in body:
        raise ValueError("/chosen/zizhan-boot-args contains embedded NUL byte")
    if len(body) > MAX_CHOSEN_BOOT_ARGS_BYTES or len(data) > MAX_CHOSEN_BOOT_ARGS_BYTES + 1:
        raise ValueError(
            f"/chosen/zizhan-boot-args exceeds {MAX_CHOSEN_BOOT_ARGS_BYTES}-byte XNU sysctl bound ({len(body)} bytes)"
        )
    return len(body)


def validate_boot_args_bounds(
    boot_args: str,
    chosen_blobs: list[str] | tuple[str, ...] = (),
    *,
    max_cmdline: int = MAX_CMDLINE_UTF8_BYTES,
) -> dict[str, int]:
    cmd_bytes = len(boot_args.encode("utf-8"))
    if cmd_bytes > max_cmdline:
        raise ValueError(
            f"DarwinBoot24 command line exceeds {max_cmdline}-byte UTF-8 bound ({cmd_bytes} bytes)"
        )
    chosen_len = 0
    for spec in chosen_blobs:
        name, sep, path_str = spec.partition("=")
        if not sep or not path_str:
            raise ValueError(f"malformed --chosen-blob specification {spec!r}; expected NAME=PATH")
        if name == "zizhan-boot-args":
            blob_bytes = Path(path_str).read_bytes()
            chosen_len = validate_chosen_boot_args_bytes(blob_bytes)
    combined = cmd_bytes + (1 + chosen_len if chosen_len > 0 else 0)
    if combined > MAX_COMBINED_BOOT_ARGS_BYTES:
        raise ValueError(
            f"combined cmdline + /chosen/zizhan-boot-args ({combined} bytes) exceeds 2048-byte zizhan_boot_args_all buffer"
        )
    return {"cmdline_bytes": cmd_bytes, "chosen_boot_args_bytes": chosen_len, "combined_bytes": combined}


def validate_unattended_args(
    tokens: list[str] | tuple[str, ...],
    *,
    attended: bool = False,
    min_autoreset: int = 60,
    max_autoreset: int = 3600,
) -> int | None:
    if attended:
        return lookup_uint_bootarg(tokens, "pong_autoreset", None)
    if (
        lookup_uint_bootarg(tokens, "zizhan_audio_attended", 0) != 0
        or lookup_uint_bootarg(tokens, "zizhan_user_present", 0) != 0
        or lookup_uint_bootarg(tokens, "zizhan_pulse_dry", 1) == 0
        or lookup_uint_bootarg(tokens, "zizhan_haptics_dry", 1) == 0
        or any(
            canonical_bootarg_key(t) in ("zizhan_tone_x", "zizhan_pulse_hold", "zizhan_tone_repeat")
            for t in tokens
        )
    ):
        raise ValueError(
            "refusing audible speaker or live haptics flags without ZIZHAN_USER_PRESENT=yes or ATTENDED=1"
        )
    autoreset = lookup_uint_bootarg(tokens, "pong_autoreset", None)
    if autoreset is None or not (min_autoreset <= autoreset <= max_autoreset):
        raise ValueError(
            f"unattended boot arguments require pong_autoreset in [{min_autoreset}, {max_autoreset}] (got {autoreset!r})"
        )
    return autoreset


def ensure_unattended_autoreset(
    tokens: list[str],
    *,
    attended: bool = False,
    default_sec: int = 300,
    min_autoreset: int = 60,
    max_autoreset: int = 3600,
) -> list[str]:
    out = list(tokens)
    if not attended and lookup_uint_bootarg(out, "pong_autoreset", None) is None:
        out.append(f"pong_autoreset={default_sec}")
    validate_unattended_args(out, attended=attended, min_autoreset=min_autoreset, max_autoreset=max_autoreset)
    return out


_TOML_ARGS_RE = re.compile(rb'\bargs\s*=\s*"([^"\r\n]{1,1200})"')
_JSON_ARGS_RE = re.compile(rb'"boot_args"\s*:\s*"([^"\r\n]{1,1200})"')


def extract_boot_image_args(image_path: Path | str) -> list[str]:
    path = Path(image_path)
    if not path.is_file():
        raise ValueError(f"boot image not found: {path}")
    found: list[str] = []
    overlap = b""
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(4 << 20)
            if not chunk:
                break
            window = overlap + chunk
            for regex in (_TOML_ARGS_RE, _JSON_ARGS_RE):
                for m in regex.finditer(window):
                    text = m.group(1).decode("utf-8", errors="replace")
                    if "keepsyms=" in text or "pong_" in text or "cpus=" in text:
                        if text not in found:
                            found.append(text)
            overlap = window[-2048:] if len(window) > 2048 else window
    return found


def verify_boot_image_autoreset(
    image_path: Path | str,
    *,
    min_sec: int = 1,
    max_sec: int = 3600,
) -> int:
    candidates = extract_boot_image_args(image_path)
    if not candidates:
        raise ValueError(f"boot image {image_path} contains no recognizable UniXNU unixnu.toml or manifest boot_args")
    for line in candidates:
        tokens = [tok for tok in line.split() if tok]
        autoreset = lookup_uint_bootarg(tokens, "pong_autoreset", None)
        if autoreset is not None and min_sec <= autoreset <= max_sec:
            return autoreset
    raise ValueError(
        f"refusing fastboot boot of {image_path}: missing valid pong_autoreset=<{min_sec}..{max_sec}> in packaged args"
    )


def verify_android_return_image(
    image_path: Path | str,
    *,
    expected_sha256: str | None = None,
) -> str:
    path = Path(image_path)
    if not path.is_file():
        raise ValueError(f"Android return image does not exist: {path}")
    want = (expected_sha256 or os.environ.get("ZIZHAN_EXPECTED_RETURN_SHA256") or DEFAULT_ANDROID_RETURN_SHA256).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise ValueError(f"invalid expected SHA-256 {want!r}")
    h = hashlib.sha256()
    magic = b""
    total = 0
    with path.open("rb") as fh:
        while True:
            block = fh.read(4 << 20)
            if not block:
                break
            if not magic:
                magic = block[:8]
            total += len(block)
            h.update(block)
    if total < 4096 or magic != b"ANDROID!":
        raise ValueError(f"Android return image {path} lacks ANDROID! boot header")
    got = h.hexdigest()
    if got != want:
        raise ValueError(f"Android return image SHA-256 mismatch on {path}: got {got} != expected {want}")
    return got


def verify_battery_temp_tenths(
    raw_temp: str | int | None,
    *,
    max_tenths: int = DEFAULT_MAX_BATTERY_TEMP_TENTHS_C,
) -> int | None:
    if raw_temp is None:
        return None
    text = str(raw_temp).strip()
    if not text or text == "?":
        return None
    if not re.fullmatch(r"-?[0-9]+", text):
        raise ValueError(f"malformed Android battery temperature {text!r}")
    tenths = int(text, 10)
    if tenths >= max_tenths:
        raise ValueError(
            f"pre-round battery temperature {tenths / 10.0:.1f} C ({tenths} tenths C) >= {max_tenths / 10.0:.1f} C safety gate; cool down first"
        )
    return tenths


def _cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_name = sub.add_parser("check-name")
    p_name.add_argument("name")

    p_out = sub.add_parser("check-output-dir")
    p_out.add_argument("output_dir")

    p_trial = sub.add_parser("check-trial-name")
    p_trial.add_argument("name")
    p_trial.add_argument("--allow-reinstall", action="store_true")

    p_cycle = sub.add_parser("preflight-cycle")
    p_cycle.add_argument("--image", required=True)
    p_cycle.add_argument("--run", required=True)
    p_cycle.add_argument("--battery-tenths", default="")
    p_cycle.add_argument("--max-battery-tenths", type=int, default=DEFAULT_MAX_BATTERY_TEMP_TENTHS_C)
    p_cycle.add_argument("--allow-hot-start", action="store_true")
    p_cycle.add_argument("--allow-attended-no-autoreset", action="store_true")
    p_cycle.add_argument("--android-return-img", default="")
    p_cycle.add_argument("--expected-return-sha256", default="")

    ns = ap.parse_args()
    try:
        if ns.cmd == "check-name":
            validate_output_name(ns.name)
        elif ns.cmd == "check-output-dir":
            validate_output_dir(ns.output_dir)
        elif ns.cmd == "check-trial-name":
            validate_trial_name(ns.name, allow_reinstall=ns.allow_reinstall)
        elif ns.cmd == "preflight-cycle":
            validate_output_name(ns.run)
            if not ns.allow_attended_no_autoreset:
                verify_boot_image_autoreset(ns.image)
            if not ns.allow_hot_start:
                verify_battery_temp_tenths(ns.battery_tenths, max_tenths=ns.max_battery_tenths)
            if ns.android_return_img:
                verify_android_return_image(
                    ns.android_return_img,
                    expected_sha256=ns.expected_return_sha256 or None,
                )
    except ValueError as exc:
        print(f"zizhan_boot_guards: REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
