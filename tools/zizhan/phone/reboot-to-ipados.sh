#!/usr/bin/env sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# DU-805: Android-side one-click switch helper for Zizhan M4 Dualboot.
#
# Modes:
#   --mode recovery (default, Route 1): native Qualcomm ABL `reboot recovery`
#       entering isolated `recovery_b` UEFI shell (zero SDAM/partition writes).
#   --mode sdam (Route 2 fallback): write one-shot magic 0xA5 to PMIC
#       sdam@7100 offset 0x54 with pre-read (expect 0x00) and post-readback
#       verification before `reboot`.
#   --check-only: read-only audit of SDAM offset 0x54 (never writes or reboots).
#   --dry-run:    print actions without modifying nvmem or calling reboot.
#
# Exit codes:
#   0 = success
#   2 = invalid argument, unsafe target path, or invalid REBOOT_BIN
#   3 = SDAM nvmem node not found
#   4 = permission / root / unreadable / invalid byte error
#   5 = non-zero SDAM[0x54] guard triggered
#   6 = SDAM write failed or readback verification mismatch
#   7 = required command missing or not executable
set -eu

MODE="recovery"
CHECK_ONLY=0
DRY_RUN=0
FORCE_SDAM=0
SDAM_OFFSET=84
SDAM_MAGIC_HEX="a5"
SDAM_NVMEM="${SDAM_NVMEM_PATH:-}"
REBOOT_BIN="${REBOOT_BIN:-reboot}"
EFFECTIVE_UID_OVERRIDE="${ZIZHAN_EFFECTIVE_UID:-}"
REQUIRE_ROOT_ENV="${ZIZHAN_REQUIRE_ROOT:-0}"

usage() {
  cat <<'EOF'
Usage: reboot-to-ipados.sh [--mode recovery|sdam] [--check-only] [--dry-run] [--force-sdam]
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --mode)
      shift
      [ "$#" -gt 0 ] || { echo "ERR: --mode requires an argument" >&2; exit 2; }
      MODE="$1"
      ;;
    --check-only)
      CHECK_ONLY=1
      ;;
    --dry-run)
      DRY_RUN=1
      ;;
    --force-sdam)
      FORCE_SDAM=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERR: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

case "$MODE" in
  recovery|sdam) ;;
  *)
    echo "ERR: unsupported mode '$MODE' (expected recovery or sdam)" >&2
    exit 2
    ;;
esac

NL='
'
CR="$(printf '\r')"

validate_reboot_bin_syntax() {
  rb="$1"
  case "$rb" in
    ""|*"$NL"*|*"$CR"*|*[[:space:]]*|*';'*|*'|'*|*'&'*|*'$'*|*'`'*|*'<'*|*'>'*|*'('*|*')'*)
      echo "ERR: invalid REBOOT_BIN value: '$rb'" >&2
      exit 2
      ;;
  esac
}

require_cmd() {
  cmd="$1"
  case "$cmd" in
    */*)
      if [ ! -f "$cmd" ] || [ ! -x "$cmd" ]; then
        echo "ERR: required command not found or not executable: $cmd" >&2
        exit 7
      fi
      ;;
    *)
      if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERR: required command not found in PATH: $cmd" >&2
        exit 7
      fi
      ;;
  esac
}

is_system_reboot_bin() {
  case "$1" in
    reboot|/system/bin/reboot|/sbin/reboot|/usr/sbin/reboot|/vendor/bin/reboot|/bin/reboot)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

get_effective_uid() {
  if [ -n "$EFFECTIVE_UID_OVERRIDE" ]; then
    case "$EFFECTIVE_UID_OVERRIDE" in
      *[!0-9]*)
        echo "ERR: invalid ZIZHAN_EFFECTIVE_UID '$EFFECTIVE_UID_OVERRIDE'" >&2
        exit 2
        ;;
    esac
    printf '%s\n' "$EFFECTIVE_UID_OVERRIDE"
    return 0
  fi
  if command -v id >/dev/null 2>&1; then
    id -u
    return 0
  fi
  printf '0\n'
}

enforce_root_if_needed() {
  target_path="${1:-}"
  if [ "$DRY_RUN" = "1" ]; then
    return 0
  fi
  need_root=0
  if [ -n "$EFFECTIVE_UID_OVERRIDE" ] || [ "$REQUIRE_ROOT_ENV" = "1" ]; then
    need_root=1
  elif is_system_reboot_bin "$REBOOT_BIN"; then
    need_root=1
  elif [ -n "$target_path" ]; then
    case "$target_path" in
      /sys/*) need_root=1 ;;
    esac
  fi
  if [ "$need_root" = "1" ]; then
    uid_now="$(get_effective_uid)"
    if [ "$uid_now" != "0" ]; then
      echo "ERR: root privileges required (uid=$uid_now); re-run via: su -c \"sh $0 --mode $MODE\"" >&2
      exit 4
    fi
  fi
}

validate_sdam_path() {
  p="$1"
  case "$p" in
    ""|*"$NL"*|*"$CR"*)
      echo "ERR: invalid SDAM nvmem path" >&2
      exit 2
      ;;
    ..|../*|*/..|*/../*)
      echo "ERR: refusing path traversal in SDAM nvmem path: $p" >&2
      exit 2
      ;;
    /dev|/dev/*)
      echo "ERR: refusing to access device node under /dev: $p" >&2
      exit 2
      ;;
  esac
  # Reject protected Android/UFS partition names or by-name links to prevent accidental boot_a/boot_b corruption.
  p_lc="$(printf '%s' "$p" | tr 'A-Z' 'a-z')"
  base_lc="${p_lc##*/}"
  case "$p_lc" in
    */by-name/*|*/block/*)
      echo "ERR: refusing to touch protected block/partition path: $p" >&2
      exit 2
      ;;
  esac
  case "$base_lc" in
    boot|boot_a|boot_b|boot*.img|vendor_boot|vendor_boot_*|init_boot|init_boot_*|recovery|recovery_a|recovery_b|abl|abl_*|xbl|xbl_*|super|userdata|persist|metadata|misc|frp|modem|modem_*|fsc|fsg)
      echo "ERR: refusing to touch protected partition target: $p" >&2
      exit 2
      ;;
  esac
  if [ -L "$p" ]; then
    echo "ERR: refusing symlink nvmem target: $p" >&2
    exit 2
  fi
  if [ ! -e "$p" ]; then
    echo "ERR: SDAM nvmem node does not exist: $p" >&2
    exit 3
  fi
  if [ -b "$p" ] || [ -c "$p" ]; then
    echo "ERR: refusing to access block/char device as SDAM nvmem: $p" >&2
    exit 2
  fi
  if [ -d "$p" ] || [ -p "$p" ] || [ ! -f "$p" ]; then
    echo "ERR: SDAM nvmem target must be a regular sysfs/nvmem file: $p" >&2
    exit 2
  fi
}

find_sdam_nvmem() {
  if [ -n "$SDAM_NVMEM" ]; then
    printf '%s\n' "$SDAM_NVMEM"
    return 0
  fi
  for p in /sys/bus/nvmem/devices/*sdam*7100*/nvmem /sys/bus/nvmem/devices/*7100*sdam*/nvmem; do
    if [ -e "$p" ]; then
      printf '%s\n' "$p"
      return 0
    fi
  done
  return 1
}

read_byte_hex() {
  nv="$1"
  off="$2"
  od -An -tx1 -N 1 -j "$off" "$nv" | tr 'A-F' 'a-f' | tr -d ' \n\r\t'
}

is_hex_byte() {
  case "$1" in
    [0-9a-f][0-9a-f]) return 0 ;;
    *) return 1 ;;
  esac
}

validate_reboot_bin_syntax "$REBOOT_BIN"

if [ "$CHECK_ONLY" = "1" ] || [ "$MODE" = "sdam" ]; then
  require_cmd od
  require_cmd tr
  if ! NV_PATH="$(find_sdam_nvmem)"; then
    echo "ERR: PMIC sdam@7100 nvmem node not found" >&2
    exit 3
  fi
  validate_sdam_path "$NV_PATH"
  if [ ! -r "$NV_PATH" ]; then
    echo "ERR: cannot read $NV_PATH (need root?)" >&2
    exit 4
  fi
  BEFORE="$(read_byte_hex "$NV_PATH" "$SDAM_OFFSET")"
  if ! is_hex_byte "$BEFORE"; then
    echo "ERR: failed to read valid byte at $NV_PATH offset 0x54 (file too short or unreadable?)" >&2
    exit 4
  fi
  echo "SDAM_AUDIT: path=$NV_PATH offset=0x54 before=0x$BEFORE"
  if [ "$CHECK_ONLY" = "1" ]; then
    if [ "$BEFORE" = "00" ]; then
      echo "SDAM_AUDIT: PASS (clean 0x00)"
      exit 0
    fi
    echo "SDAM_AUDIT: NONZERO (expected 0x00, got 0x$BEFORE)" >&2
    exit 5
  fi
  if [ "$BEFORE" != "00" ] && [ "$FORCE_SDAM" != "1" ]; then
    echo "ERR: refusing to overwrite non-zero SDAM[0x54]=0x$BEFORE (use --force-sdam to override)" >&2
    exit 5
  fi
  if [ "$DRY_RUN" = "1" ]; then
    echo "DRY_RUN: would write 0x$SDAM_MAGIC_HEX to $NV_PATH offset 0x54 and run: $REBOOT_BIN"
    exit 0
  fi
  # Enforce root, command availability, and write permission BEFORE modifying SDAM[0x54].
  enforce_root_if_needed "$NV_PATH"
  require_cmd dd
  require_cmd "$REBOOT_BIN"
  if [ ! -w "$NV_PATH" ]; then
    echo "ERR: cannot write $NV_PATH (need root?)" >&2
    exit 4
  fi
  if ! printf '\245' | dd of="$NV_PATH" bs=1 seek="$SDAM_OFFSET" count=1 conv=notrunc 2>/dev/null; then
    echo "ERR: failed to write 0x$SDAM_MAGIC_HEX to $NV_PATH offset 0x54 (no reboot issued; run --check-only to verify state, or fall back to --mode recovery)" >&2
    exit 6
  fi
  AFTER="$(read_byte_hex "$NV_PATH" "$SDAM_OFFSET")"
  if [ "$AFTER" != "$SDAM_MAGIC_HEX" ]; then
    echo "ERR: SDAM[0x54] readback mismatch: expected 0x$SDAM_MAGIC_HEX got 0x$AFTER (no reboot issued; run --check-only to verify state, or fall back to --mode recovery)" >&2
    exit 6
  fi
  echo "SDAM_TRIGGER: VERIFIED offset=0x54 value=0x$AFTER; rebooting into BootShim -> iPadOS"
  exec "$REBOOT_BIN"
fi

# Route 1: native recovery_b isolated boot
if [ "$DRY_RUN" = "1" ]; then
  echo "DRY_RUN: would run: $REBOOT_BIN recovery"
  exit 0
fi
enforce_root_if_needed ""
require_cmd "$REBOOT_BIN"
echo "RECOVERY_TRIGGER: rebooting into isolated recovery_b UEFI shell"
exec "$REBOOT_BIN" recovery
