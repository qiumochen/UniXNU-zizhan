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
from collections.abc import Mapping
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
REQUIRED_ADT_CPUS = 8
MIN_UNATTENDED_AUTORESET = 60
DEFAULT_MAX_UNATTENDED_AUTORESET = 3600
HARD_CAP_UNATTENDED_AUTORESET = 8100


def resolve_max_unattended_autoreset(
    default: int = DEFAULT_MAX_UNATTENDED_AUTORESET,
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Resolve optional ZIZHAN_MAX_UNATTENDED_AUTORESET override within [60, 8100].

    Defaults to 3600 s when unset/empty so all existing unattended packaging and
    unit tests keep identical behavior. Raises ValueError for non-decimal values
    or values outside [60, HARD_CAP_UNATTENDED_AUTORESET].
    """
    environ = env if env is not None else os.environ
    raw = environ.get("ZIZHAN_MAX_UNATTENDED_AUTORESET")
    if raw is None or raw == "":
        return int(default)
    stripped = raw.strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)", stripped):
        raise ValueError(
            f"invalid ZIZHAN_MAX_UNATTENDED_AUTORESET={raw!r}: expected base-10 integer in "
            f"[{MIN_UNATTENDED_AUTORESET}, {HARD_CAP_UNATTENDED_AUTORESET}]"
        )
    val = int(stripped, 10)
    if not (MIN_UNATTENDED_AUTORESET <= val <= HARD_CAP_UNATTENDED_AUTORESET):
        raise ValueError(
            f"ZIZHAN_MAX_UNATTENDED_AUTORESET={val} out of allowed range "
            f"[{MIN_UNATTENDED_AUTORESET}, {HARD_CAP_UNATTENDED_AUTORESET}]"
        )
    return val


def validate_adt_cpu_count(cpus: int | str, allow_non8: bool = False) -> int:
    """Validate XNU ADT --cpus count for SM8475 (4+3+1).

    CPUS in ci_boot_ufs.sh maps directly to ADT cpu_count (NOT compiler -j jobs).
    Passing CPUS=4 hides all big/prime cores and hangs boot on the console log page.
    """
    if isinstance(cpus, bool):
        raise ValueError(
            f"invalid CPUS={cpus!r}: expected integer 8 for XNU ADT --cpus "
            "(use ZIZHAN_BUILD_JOBS or JOBS for compiler concurrency)"
        )
    if isinstance(cpus, str):
        raw = cpus.strip()
        if not re.fullmatch(r"[0-9]+", raw):
            raise ValueError(
                f"invalid CPUS={cpus!r}: expected integer 8 for XNU ADT --cpus "
                "(keep CPUS=8 for packaging; use ZIZHAN_BUILD_JOBS or JOBS for compiler concurrency)"
            )
        val = int(raw, 10)
    elif isinstance(cpus, int):
        val = cpus
    else:
        raise ValueError(
            f"invalid CPUS={cpus!r}: expected integer 8 for XNU ADT --cpus "
            "(use ZIZHAN_BUILD_JOBS or JOBS for compiler concurrency)"
        )
    if val < 1 or val > REQUIRED_ADT_CPUS:
        raise ValueError(
            f"CPUS={val} out of SM8475 range [1, {REQUIRED_ADT_CPUS}]: keep CPUS=8 for ADT packaging "
            "and use ZIZHAN_BUILD_JOBS or JOBS for compiler concurrency"
        )
    if val != REQUIRED_ADT_CPUS and not allow_non8:
        raise ValueError(
            f"CPUS={val} rejected: CPUS sets XNU ADT --cpus (not compiler -j jobs). "
            f"SM8475 (4+3+1) requires CPUS={REQUIRED_ADT_CPUS}; non-8 hides big/prime cores and hangs boot. "
            "Keep CPUS=8 for packaging and use ZIZHAN_BUILD_JOBS or JOBS for compiler concurrency "
            "(set ZIZHAN_ALLOW_NON8_CPUS=1 only for intentional bring-up diagnostics)"
        )
    return val


def canonical_bootarg_key(token: str) -> str:
    key = token.split("=", 1)[0]
    if key.startswith("-") and key != "-v" and not key.startswith("-apfs"):
        return key[1:]
    return key


def dedupe_boot_args(tokens: list[str] | tuple[str, ...]) -> list[str]:
    """Deduplicate boot-arg tokens by canonical_bootarg_key (last explicit override wins)."""
    out: list[str] = []
    for raw in tokens:
        for item in str(raw).split():
            key = canonical_bootarg_key(item)
            out = [old for old in out if canonical_bootarg_key(old) != key]
            out.append(item)
    return out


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


def lookup_all_uint_bootargs(tokens: list[str] | tuple[str, ...], name: str) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for tok in tokens:
        if canonical_bootarg_key(tok) == name:
            out.append((tok, parse_u32_bootarg(tok)))
    return out


def lookup_uint_bootarg(tokens: list[str] | tuple[str, ...], name: str, default: int | None = None) -> int | None:
    """First-wins lookup matching XNU PE_parse_boot_argn and DarwinBoot24 AsciiStrStr."""
    for tok in tokens:
        if canonical_bootarg_key(tok) == name:
            return parse_u32_bootarg(tok)
    return default


def parse_strict_darwinboot_autoreset(tokens: list[str] | tuple[str, ...]) -> int | None:
    """Parse `pong_autoreset=<decimal>` matching DarwinBoot24 PongAutoResetWanted() exactly.

    Rejects bare flags (`pong_autoreset`), non-decimal bases (`0x...`, leading-zero octal),
    negative values, or conflicting duplicate `pong_autoreset` tokens.
    """
    matches = [tok for tok in tokens if canonical_bootarg_key(tok) == "pong_autoreset"]
    if not matches:
        return None
    parsed: list[int] = []
    for tok in matches:
        if not tok.startswith("pong_autoreset="):
            raise ValueError(
                f"invalid pong_autoreset syntax {tok!r}: DarwinBoot24 requires literal 'pong_autoreset=<decimal>'"
            )
        raw = tok.split("=", 1)[1]
        if not re.fullmatch(r"(?:0|[1-9][0-9]*)", raw):
            raise ValueError(
                f"non-decimal pong_autoreset value {tok!r}: DarwinBoot24 AsciiStrDecimalToUintn requires base-10 digits"
            )
        parsed.append(int(raw, 10))
    if len(set(parsed)) > 1:
        raise ValueError(f"conflicting duplicate pong_autoreset tokens: {matches!r}")
    return parsed[0]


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


def validate_boot_args_ascii_toml_safe(boot_args: str) -> None:
    """Reject non-ASCII, control chars, double quotes, and backslashes (DarwinBoot.c >0x7f / unixnu.toml safety)."""
    for idx, ch in enumerate(boot_args):
        code = ord(ch)
        if code < 0x20 or code > 0x7E:
            raise ValueError(
                f"DarwinBoot24 command line contains non-printable or non-ASCII byte U+{code:04X} at offset {idx}"
            )
        if ch in ('"', "\\"):
            raise ValueError(
                f"DarwinBoot24 command line contains unescaped TOML delimiter {ch!r} at offset {idx}"
            )


def validate_boot_args_bounds(
    boot_args: str,
    chosen_blobs: list[str] | tuple[str, ...] = (),
    *,
    max_cmdline: int = MAX_CMDLINE_UTF8_BYTES,
) -> dict[str, int]:
    validate_boot_args_ascii_toml_safe(boot_args)
    cmd_bytes = len(boot_args.encode("utf-8"))
    if cmd_bytes > max_cmdline:
        raise ValueError(
            f"DarwinBoot24 command line exceeds {max_cmdline}-byte UTF-8 bound ({cmd_bytes} bytes)"
        )
    chosen_len = 0
    seen_blob_names: set[str] = set()
    for spec in chosen_blobs:
        name, sep, path_str = spec.partition("=")
        if not sep or not path_str:
            raise ValueError(f"malformed --chosen-blob specification {spec!r}; expected NAME=PATH")
        if name in seen_blob_names:
            raise ValueError(f"duplicate --chosen-blob name {name!r} (ambiguous ADT SecureDTGetProperty resolution)")
        seen_blob_names.add(name)
        if name == "zizhan-boot-args":
            blob_bytes = Path(path_str).read_bytes()
            chosen_len = validate_chosen_boot_args_bytes(blob_bytes)
    # Match XNU patch 0035: when /chosen/zizhan-boot-args is present, base is space-padded to 1024B
    # (BOOT_LINE_LENGTH) before appending extra into zizhan_boot_args_all[2048].
    combined = (max(cmd_bytes + 1, 1024) + chosen_len) if chosen_len > 0 else cmd_bytes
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
    # Any occurrence (not only last-wins) of an audible/haptic-enabling token must be refused,
    # because XNU PE_parse_boot_argn uses first-wins semantics on duplicate keys.
    if (
        any(val != 0 for _tok, val in lookup_all_uint_bootargs(tokens, "zizhan_audio_attended"))
        or any(val != 0 for _tok, val in lookup_all_uint_bootargs(tokens, "zizhan_user_present"))
        or any(val == 0 for _tok, val in lookup_all_uint_bootargs(tokens, "zizhan_pulse_dry"))
        or any(val == 0 for _tok, val in lookup_all_uint_bootargs(tokens, "zizhan_haptics_dry"))
        or any(
            canonical_bootarg_key(t) in ("zizhan_tone_x", "zizhan_pulse_hold", "zizhan_tone_repeat")
            for t in tokens
        )
    ):
        raise ValueError(
            "refusing audible speaker or live haptics flags without ZIZHAN_USER_PRESENT=yes or ATTENDED=1"
        )
    if max_autoreset > HARD_CAP_UNATTENDED_AUTORESET:
        raise ValueError(
            f"max_autoreset={max_autoreset} exceeds hard cap {HARD_CAP_UNATTENDED_AUTORESET}s"
        )
    autoreset = parse_strict_darwinboot_autoreset(tokens)
    if autoreset is None or not (min_autoreset <= autoreset <= max_autoreset):
        raise ValueError(
            f"unattended boot arguments require pong_autoreset in [{min_autoreset}, {max_autoreset}] (got {autoreset!r})"
        )
    if autoreset > DEFAULT_MAX_UNATTENDED_AUTORESET:
        for req_key in ("zizhan_pulse_dry", "zizhan_haptics_dry"):
            req_vals = lookup_all_uint_bootargs(tokens, req_key)
            if not req_vals or any(val != 1 for _tok, val in req_vals):
                raise ValueError(
                    f"extended unattended pong_autoreset={autoreset} (> {DEFAULT_MAX_UNATTENDED_AUTORESET}s) "
                    f"requires explicit {req_key}=1"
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
    verified: list[int] = []
    for line in candidates:
        tokens = [tok for tok in line.split() if tok]
        autoreset = parse_strict_darwinboot_autoreset(tokens)
        if autoreset is None or not (min_sec <= autoreset <= max_sec):
            raise ValueError(
                f"refusing fastboot boot of {image_path}: missing valid pong_autoreset=<{min_sec}..{max_sec}> in packaged args"
            )
        verified.append(autoreset)
    if len(set(verified)) > 1:
        raise ValueError(
            f"refusing fastboot boot of {image_path}: conflicting pong_autoreset values across packaged configs: {verified!r}"
        )
    return verified[0]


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

    p_cpus = sub.add_parser("check-cpus")
    p_cpus.add_argument("cpus")
    p_cpus.add_argument("--allow-non8", action="store_true")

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
        elif ns.cmd == "check-cpus":
            validate_adt_cpu_count(ns.cpus, allow_non8=ns.allow_non8)
        elif ns.cmd == "preflight-cycle":
            validate_output_name(ns.run)
            if not ns.allow_attended_no_autoreset:
                verify_boot_image_autoreset(ns.image, max_sec=resolve_max_unattended_autoreset())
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
