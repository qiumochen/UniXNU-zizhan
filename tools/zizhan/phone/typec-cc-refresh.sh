#!/usr/bin/env sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# UAT-12: Android-side Type-C CC soft-toggle and dwc3 UDC rebind helper.
#
# Modes:
#   --check-only      Read-only KEY=VALUE snapshot of Type-C / UDC / USB PSY nodes.
#   --dry-run         Validate paths and print planned actions (no root, no writes).
#   --soft-cc-toggle  Root-only: unbind UDC, toggle Type-C port_type (and optional
#                     power_role via --try-power-role), then restore UDC and port_type
#                     with an EXIT/INT/TERM trap guarantee.
#
# Exit codes:
#   0 = success
#   2 = invalid argument, invalid env override, or unsafe path (/dev, block, by-name, ..)
#   3 = ZIZHAN_TYPEC_PORT_DIR directory not found
#   4 = root privileges required for --soft-cc-toggle
#   5 = UDC restore write failed
set -eu

TYPEC_PORT_DIR="${ZIZHAN_TYPEC_PORT_DIR:-/sys/class/typec/port0}"
USB_PSY_DIR="${ZIZHAN_USB_PSY_DIR:-/sys/class/power_supply/usb}"
GADGET_UDC_FILE="${ZIZHAN_GADGET_UDC_FILE:-/config/usb_gadget/g1/UDC}"
UDC_STATE_FILE="${ZIZHAN_UDC_STATE_FILE:-/sys/class/udc/a600000.dwc3/state}"
UDC_NAME="${ZIZHAN_UDC_NAME:-a600000.dwc3}"
EFFECTIVE_UID_OVERRIDE="${ZIZHAN_EFFECTIVE_UID:-}"
SLEEP_S="${ZIZHAN_SLEEP_S:-1.5}"

CHECK_ONLY=0
DRY_RUN=0
SOFT_CC_TOGGLE=0
TRY_POWER_ROLE=0

usage() {
  cat <<'EOF'
Usage: typec-cc-refresh.sh [--check-only | --dry-run | --soft-cc-toggle] [--try-power-role]
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --check-only)
      CHECK_ONLY=1
      ;;
    --dry-run)
      DRY_RUN=1
      ;;
    --soft-cc-toggle)
      SOFT_CC_TOGGLE=1
      ;;
    --try-power-role)
      TRY_POWER_ROLE=1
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

if [ "$CHECK_ONLY" = "1" ] && [ "$SOFT_CC_TOGGLE" = "1" ]; then
  echo "ERR: --check-only and --soft-cc-toggle are mutually exclusive" >&2
  exit 2
fi

if [ "$CHECK_ONLY" = "0" ] && [ "$DRY_RUN" = "0" ] && [ "$SOFT_CC_TOGGLE" = "0" ]; then
  CHECK_ONLY=1
fi

NL='
'
CR="$(printf '\r')"
TAB="$(printf '\t')"

validate_sleep_s() {
  s="$1"
  case "$s" in
    ""|*"$NL"*|*"$CR"*|*[!0-9.]*|*.*.*|.)
      echo "ERR: invalid ZIZHAN_SLEEP_S value: '$s'" >&2
      exit 2
      ;;
  esac
}

validate_udc_name() {
  u="$1"
  case "$u" in
    ""|*"$NL"*|*"$CR"*|*[[:space:]]*|*/*|*..*|*';'*|*'|'*|*'&'*|*'$'*|*'`'*)
      echo "ERR: invalid ZIZHAN_UDC_NAME value: '$u'" >&2
      exit 2
      ;;
  esac
}

check_unsafe_resolved_path() {
  orig="$1"
  target="$2"
  target_lc="$(printf '%s' "$target" | tr 'A-Z' 'a-z')"
  base_lc="${target_lc##*/}"
  case "$target_lc" in
    /dev|/dev/*|*/dev|*/dev/*|*/by-name|*/by-name/*|*/block|*/block/*)
      echo "ERR: refusing unsafe symlink/target path: $orig -> $target" >&2
      exit 2
      ;;
  esac
  case "$base_lc" in
    boot|boot_a|boot_b|boot*.img|vendor_boot|vendor_boot_*|init_boot|init_boot_*|recovery|recovery_a|recovery_b|abl|abl_*|xbl|xbl_*|super|userdata|persist|metadata|misc|frp|modem|modem_*|fsc|fsg)
      echo "ERR: refusing protected partition target: $orig -> $target" >&2
      exit 2
      ;;
  esac
}

validate_safe_path() {
  p="$1"
  case "$p" in
    ""|*"$NL"*|*"$CR"*)
      echo "ERR: invalid empty or multiline path" >&2
      exit 2
      ;;
    *..*)
      echo "ERR: refusing path containing '..': $p" >&2
      exit 2
      ;;
    /dev|/dev/*)
      echo "ERR: refusing access under /dev: $p" >&2
      exit 2
      ;;
  esac
  p_lc="$(printf '%s' "$p" | tr 'A-Z' 'a-z')"
  base_lc="${p_lc##*/}"
  case "$p_lc" in
    */by-name|*/by-name/*|*/block|*/block/*)
      echo "ERR: refusing protected block/by-name path: $p" >&2
      exit 2
      ;;
  esac
  case "$base_lc" in
    boot|boot_a|boot_b|boot*.img|vendor_boot|vendor_boot_*|init_boot|init_boot_*|recovery|recovery_a|recovery_b|abl|abl_*|xbl|xbl_*|super|userdata|persist|metadata|misc|frp|modem|modem_*|fsc|fsg)
      echo "ERR: refusing protected partition target: $p" >&2
      exit 2
      ;;
  esac
  if [ -b "$p" ] || [ -c "$p" ]; then
    echo "ERR: refusing block or character device node: $p" >&2
    exit 2
  fi
  if [ -L "$p" ]; then
    if command -v readlink >/dev/null 2>&1; then
      raw_target="$(readlink "$p" 2>/dev/null || true)"
      if [ -n "$raw_target" ]; then
        check_unsafe_resolved_path "$p" "$raw_target"
      fi
      resolved_f="$(readlink -f "$p" 2>/dev/null || true)"
      if [ -n "$resolved_f" ]; then
        check_unsafe_resolved_path "$p" "$resolved_f"
      fi
    fi
    if [ -d "$p" ]; then
      resolved_d="$(cd -P -- "$p" 2>/dev/null && pwd -P || true)"
      if [ -n "$resolved_d" ]; then
        check_unsafe_resolved_path "$p" "$resolved_d"
      fi
    fi
  fi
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

read_sysfs() {
  file="$1"
  empty_val="${2:-unavailable}"
  validate_safe_path "$file"
  if [ ! -e "$file" ] || [ ! -r "$file" ] || [ -d "$file" ]; then
    printf '%s\n' "unavailable"
    return 0
  fi
  raw="$(tr '\r\n' '  ' <"$file" 2>/dev/null || true)"
  # Trim leading and trailing spaces/tabs cleanly in POSIX sh.
  while :; do
    case "$raw" in
      ' '*|"$TAB"*) raw="${raw#?}" ;;
      *) break ;;
    esac
  done
  while :; do
    case "$raw" in
      *' '|*"$TAB") raw="${raw%?}" ;;
      *) break ;;
    esac
  done
  if [ -z "$raw" ]; then
    printf '%s\n' "$empty_val"
  else
    printf '%s\n' "$raw"
  fi
}

write_sysfs_line() {
  file="$1"
  val="$2"
  validate_safe_path "$file"
  if [ ! -e "$file" ] || [ -d "$file" ]; then
    return 1
  fi
  sh -c 'printf "%s\n" "$1" >"$2"' _ "$val" "$file" 2>/dev/null
}

extract_active_choice() {
  raw="$1"
  fallback="$2"
  old_opts="$-"
  set -f
  for tok in $raw; do
    case "$tok" in
      \[*\])
        tok="${tok#\[}"
        tok="${tok%\]}"
        if [ -n "$tok" ]; then
          case "$old_opts" in *f*) ;; *) set +f ;; esac
          printf '%s\n' "$tok"
          return 0
        fi
        ;;
    esac
  done
  for tok in $raw; do
    if [ -n "$tok" ] && [ "$tok" != "unavailable" ] && [ "$tok" != "none" ]; then
      case "$old_opts" in *f*) ;; *) set +f ;; esac
      printf '%s\n' "$tok"
      return 0
    fi
  done
  case "$old_opts" in *f*) ;; *) set +f ;; esac
  printf '%s\n' "$fallback"
}

emit_snapshot() {
  prefix="${1:-}"
  printf '%sport_type=%s\n' "$prefix" "$(read_sysfs "$TYPEC_PORT_DIR/port_type")"
  printf '%sdata_role=%s\n' "$prefix" "$(read_sysfs "$TYPEC_PORT_DIR/data_role")"
  printf '%spower_role=%s\n' "$prefix" "$(read_sysfs "$TYPEC_PORT_DIR/power_role")"
  printf '%svconn_source=%s\n' "$prefix" "$(read_sysfs "$TYPEC_PORT_DIR/vconn_source")"
  printf '%sudc_binding=%s\n' "$prefix" "$(read_sysfs "$GADGET_UDC_FILE" "none")"
  printf '%sudc_state=%s\n' "$prefix" "$(read_sysfs "$UDC_STATE_FILE")"
  printf '%stypec_mode=%s\n' "$prefix" "$(read_sysfs "$USB_PSY_DIR/typec_mode")"
  printf '%stypec_cc_orientation=%s\n' "$prefix" "$(read_sysfs "$USB_PSY_DIR/typec_cc_orientation")"
  printf '%susb_online=%s\n' "$prefix" "$(read_sysfs "$USB_PSY_DIR/online")"
}

# Validate all configured paths and env overrides up front (even in --check-only / --dry-run).
validate_sleep_s "$SLEEP_S"
validate_udc_name "$UDC_NAME"
validate_safe_path "$TYPEC_PORT_DIR"
validate_safe_path "$USB_PSY_DIR"
validate_safe_path "$GADGET_UDC_FILE"
validate_safe_path "$UDC_STATE_FILE"

PORT_TYPE_FILE="$TYPEC_PORT_DIR/port_type"
POWER_ROLE_FILE="$TYPEC_PORT_DIR/power_role"
validate_safe_path "$PORT_TYPE_FILE"
validate_safe_path "$POWER_ROLE_FILE"

if [ "$DRY_RUN" = "1" ]; then
  echo "DRY_RUN: mode=soft-cc-toggle typec_port_dir=$TYPEC_PORT_DIR usb_psy_dir=$USB_PSY_DIR gadget_udc=$GADGET_UDC_FILE udc_state=$UDC_STATE_FILE udc_name=$UDC_NAME sleep_s=$SLEEP_S try_power_role=$TRY_POWER_ROLE"
  echo "DRY_RUN: step 1: read BEFORE_* Type-C/UDC/PSY snapshot"
  echo "DRY_RUN: step 2: unbind $GADGET_UDC_FILE (write empty line) if writable"
  echo "DRY_RUN: step 3: soft-toggle $PORT_TYPE_FILE (dual->sink->dual or sink->dual->sink->dual) with sleep $SLEEP_S"
  if [ "$TRY_POWER_ROLE" = "1" ]; then
    echo "DRY_RUN: step 3b: optionally write sink to $POWER_ROLE_FILE if writable"
  fi
  echo "DRY_RUN: step 4: sleep $SLEEP_S and rebind $GADGET_UDC_FILE to orig_udc or $UDC_NAME (protected by EXIT/INT/TERM trap)"
  echo "DRY_RUN: step 5: read AFTER_* snapshot and print TYPEC_REFRESH_RESULT=OK"
  exit 0
fi

if [ ! -d "$TYPEC_PORT_DIR" ]; then
  echo "ERR: Type-C port directory not found: $TYPEC_PORT_DIR" >&2
  exit 3
fi

if [ "$CHECK_ONLY" = "1" ]; then
  emit_snapshot ""
  exit 0
fi

# --soft-cc-toggle requires root privileges.
UID_NOW="$(get_effective_uid)"
if [ "$UID_NOW" != "0" ]; then
  echo "ERR: root privileges required for --soft-cc-toggle (uid=$UID_NOW)" >&2
  exit 4
fi

ORIG_PORT_TYPE_RAW="$(read_sysfs "$PORT_TYPE_FILE")"
ORIG_PORT_TYPE="$(extract_active_choice "$ORIG_PORT_TYPE_RAW" "dual")"
ORIG_POWER_ROLE_RAW="$(read_sysfs "$POWER_ROLE_FILE")"
ORIG_POWER_ROLE="$(extract_active_choice "$ORIG_POWER_ROLE_RAW" "sink")"
ORIG_UDC_RAW="$(read_sysfs "$GADGET_UDC_FILE" "none")"
if [ -z "$ORIG_UDC_RAW" ] || [ "$ORIG_UDC_RAW" = "none" ] || [ "$ORIG_UDC_RAW" = "unavailable" ]; then
  RESTORE_UDC="$UDC_NAME"
else
  RESTORE_UDC="$ORIG_UDC_RAW"
fi

NEED_RESTORE=0
RESTORED_OK=0
SLEEP_PID=""

wait_sleep() {
  sleep "$1" &
  SLEEP_PID=$!
  wait "$SLEEP_PID"
  w_rc=$?
  SLEEP_PID=""
  return "$w_rc"
}

cleanup() {
  rc="${1:-$?}"
  trap - EXIT INT TERM
  if [ -n "$SLEEP_PID" ]; then
    kill "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
  fi
  if [ "$NEED_RESTORE" = "1" ] && [ "$RESTORED_OK" != "1" ]; then
    if [ -e "$PORT_TYPE_FILE" ]; then
      write_sysfs_line "$PORT_TYPE_FILE" "$ORIG_PORT_TYPE" || true
    fi
    if [ "$TRY_POWER_ROLE" = "1" ] && [ -e "$POWER_ROLE_FILE" ]; then
      write_sysfs_line "$POWER_ROLE_FILE" "$ORIG_POWER_ROLE" || true
    fi
    if [ -e "$GADGET_UDC_FILE" ]; then
      write_sysfs_line "$GADGET_UDC_FILE" "$RESTORE_UDC" || true
    fi
    echo "TYPEC_REFRESH_CLEANUP_RESTORED=1"
  fi
  exit "$rc"
}

trap 'cleanup $?' EXIT
trap 'cleanup 130' INT
trap 'cleanup 143' TERM

# Step 1: emit BEFORE_* snapshot
emit_snapshot "BEFORE_"
echo "ORIG_PORT_TYPE=$ORIG_PORT_TYPE"
echo "RESTORE_UDC=$RESTORE_UDC"

NEED_RESTORE=1

# Step 2: unbind gadget UDC if writable
UDC_UNBIND_RC=0
if [ -e "$GADGET_UDC_FILE" ] && [ -w "$GADGET_UDC_FILE" ]; then
  if ! write_sysfs_line "$GADGET_UDC_FILE" ""; then
    UDC_UNBIND_RC=$?
  fi
fi
echo "udc_unbind_rc=$UDC_UNBIND_RC"

# Step 3: soft-toggle Type-C port_type (non-zero write recorded without aborting recovery chain)
PORT_TYPE_TOGGLE_RC=0
toggle_write_port_type() {
  target_mode="$1"
  if write_sysfs_line "$PORT_TYPE_FILE" "$target_mode"; then
    return 0
  else
    wrc=$?
    if [ "$PORT_TYPE_TOGGLE_RC" = "0" ]; then
      PORT_TYPE_TOGGLE_RC="$wrc"
    fi
    return 0
  fi
}

if [ "$ORIG_PORT_TYPE" = "dual" ]; then
  toggle_write_port_type "sink"
  wait_sleep "$SLEEP_S"
  toggle_write_port_type "dual"
elif [ "$ORIG_PORT_TYPE" = "sink" ]; then
  toggle_write_port_type "dual"
  wait_sleep "$SLEEP_S"
  toggle_write_port_type "sink"
  wait_sleep "$SLEEP_S"
  toggle_write_port_type "dual"
else
  toggle_write_port_type "sink"
  wait_sleep "$SLEEP_S"
  toggle_write_port_type "$ORIG_PORT_TYPE"
fi
echo "port_type_toggle_rc=$PORT_TYPE_TOGGLE_RC"

if [ "$TRY_POWER_ROLE" = "1" ]; then
  POWER_ROLE_TOGGLE_RC=0
  if [ -e "$POWER_ROLE_FILE" ] && [ -w "$POWER_ROLE_FILE" ]; then
    if ! write_sysfs_line "$POWER_ROLE_FILE" "sink"; then
      POWER_ROLE_TOGGLE_RC=$?
    fi
  else
    POWER_ROLE_TOGGLE_RC=1
  fi
  echo "power_role_toggle_rc=$POWER_ROLE_TOGGLE_RC"
fi

# Step 4: settle then rebind UDC
wait_sleep "$SLEEP_S"
UDC_RESTORE_RC=0
if [ -e "$GADGET_UDC_FILE" ]; then
  if ! write_sysfs_line "$GADGET_UDC_FILE" "$RESTORE_UDC"; then
    UDC_RESTORE_RC=$?
  fi
fi
echo "udc_restore_rc=$UDC_RESTORE_RC"

if [ "$UDC_RESTORE_RC" != "0" ]; then
  echo "TYPEC_REFRESH_RESULT=UDC_RESTORE_FAILED"
  exit 5
fi

RESTORED_OK=1

# Step 5: emit AFTER_* snapshot and completion marker
emit_snapshot "AFTER_"
echo "TYPEC_REFRESH_RESULT=OK"
exit 0
