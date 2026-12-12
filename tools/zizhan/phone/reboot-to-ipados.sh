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
set -eu

MODE="recovery"
CHECK_ONLY=0
DRY_RUN=0
FORCE_SDAM=0
SDAM_OFFSET=84
SDAM_MAGIC_HEX="a5"
SDAM_NVMEM="${SDAM_NVMEM_PATH:-}"
REBOOT_BIN="${REBOOT_BIN:-reboot}"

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
  od -An -tx1 -N 1 -j "$off" "$nv" | tr -d ' \n\r\t'
}

if [ "$CHECK_ONLY" = "1" ] || [ "$MODE" = "sdam" ]; then
  if ! NV_PATH="$(find_sdam_nvmem)"; then
    echo "ERR: PMIC sdam@7100 nvmem node not found" >&2
    exit 3
  fi
  if [ ! -r "$NV_PATH" ]; then
    echo "ERR: cannot read $NV_PATH (need root?)" >&2
    exit 4
  fi
  BEFORE="$(read_byte_hex "$NV_PATH" "$SDAM_OFFSET")"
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
  if [ ! -w "$NV_PATH" ]; then
    echo "ERR: cannot write $NV_PATH" >&2
    exit 4
  fi
  printf '\245' | dd of="$NV_PATH" bs=1 seek="$SDAM_OFFSET" count=1 conv=notrunc 2>/dev/null
  AFTER="$(read_byte_hex "$NV_PATH" "$SDAM_OFFSET")"
  if [ "$AFTER" != "$SDAM_MAGIC_HEX" ]; then
    echo "ERR: SDAM[0x54] readback mismatch: expected 0x$SDAM_MAGIC_HEX got 0x$AFTER" >&2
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
echo "RECOVERY_TRIGGER: rebooting into isolated recovery_b UEFI shell"
exec "$REBOOT_BIN" recovery
