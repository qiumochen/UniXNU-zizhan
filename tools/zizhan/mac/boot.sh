#!/bin/bash
# Mac: put the phone in fastboot (adb reboot bootloader if it is in Android) and RAM-boot an image.
# usage: boot.sh IMG ["ask text for the photo page"]
set -uo pipefail
export PATH=/opt/homebrew/bin:$PATH
IMG=${1:-}
[ -f "$IMG" ] || { echo "NO_IMAGE"; exit 2; }
ASK=${ZIZHAN_ASK_FILE:-}   # optional: file a phone-side photo page shows as the current request
S=${ZIZHAN_SRC:-$HOME/zizhan}
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ATTACH="$SCRIPT_DIR/usb-attach.py"
[ -f "$ATTACH" ] || ATTACH="$S/UniXNU-zizhan/tools/zizhan/mac/usb-attach.py"
RESCUE="$SCRIPT_DIR/lan-rescue.py"
[ -f "$RESCUE" ] || RESCUE="$S/UniXNU-zizhan/tools/zizhan/mac/lan-rescue.py"
# DU-383: Best-effort read-only USB cooldown soft advisory before entering ABL (non-blocking).
if [ -f "$RESCUE" ] && [ "${ZIZHAN_SKIP_COOLDOWN_HINT:-0}" != "1" ]; then
  python3 - "$RESCUE" <<'PY' >&2 || true
import json, subprocess, sys
try:
    out = subprocess.check_output([sys.executable, sys.argv[1], "preflight-host"], text=True, timeout=6, stderr=subprocess.DEVNULL)
    cd = (json.loads(out).get("usb_cooldown") or {})
    if cd and not cd.get("safe_for_fastboot_without_replug", True):
        reasons_raw = cd.get("reasons")
        if isinstance(reasons_raw, list) and reasons_raw:
            reason_txt = ", ".join(str(x) for x in reasons_raw if x)
        else:
            reason_txt = str(cd.get("reason") or cd.get("recommended_action") or "cooldown_active")
        print(
            f"[boot.sh advisory] USB cooldown warning: {reason_txt} "
            f"(action={cd.get('recommended_action')}, "
            f"recommended_wait_s={cd.get('recommended_wait_s')}, "
            f"last_heavy_adb_age_s={cd.get('last_heavy_adb_age_s')}, "
            f"last_usb_attach={cd.get('last_usb_attach_status')})",
            file=sys.stderr,
        )
except Exception:
    pass
PY
fi
ATTACH_ARGS=(--enter)
if [ -f "$RESCUE" ] && [ "${ZIZHAN_PRE_USB_RESET:-1}" != "0" ]; then
  ATTACH_ARGS+=(--pre-reset-dwc3)
fi
if [ "${ZIZHAN_REQUIRE_USB_ADB:-0}" = "1" ]; then
  ATTACH_ARGS+=(--require-usb-adb)
fi
WAIT_ANDROID="$SCRIPT_DIR/wait-android.py"
[ -f "$WAIT_ANDROID" ] || WAIT_ANDROID="$S/UniXNU-zizhan/tools/zizhan/mac/wait-android.py"
ATTACH_OUT=""
if ! ATTACH_OUT=$(python3 "$ATTACH" "${ATTACH_ARGS[@]}" 2>&1); then
  [ -z "$ATTACH_OUT" ] || printf '%s\n' "$ATTACH_OUT"
  case "$ATTACH_OUT" in
    *"WRONG_PRODUCT"*|*"AMBIGUOUS_FASTBOOT"*|*"USB_HOST_LINK_DOWN"*)
      echo "NO_FASTBOOT (non-retryable attach error; skipping LAN reboot retry)"
      exit 2
      ;;
  esac
  if [ "${ZIZHAN_BOOT_NO_RETRY:-0}" = "1" ]; then
    echo "NO_FASTBOOT (ZIZHAN_BOOT_NO_RETRY=1; skipping LAN reboot retry)"
    exit 2
  fi
  # Tiered bounded recovery: if Android LAN rescue (:8090) is reachable, perform AT MOST ONE
  # clean Android reboot + single retry (with dwc3 LAN pre-reset) before failing closed.
  if [ -f "$RESCUE" ] && python3 "$RESCUE" status >/dev/null 2>&1; then
    if python3 "$RESCUE" reboot >/dev/null 2>&1; then
      # UAT-14: wait-android.py automatically adds +15 s default menu grace for boot_b's 10 s dual-boot countdown;
      # fallback sleep is likewise bumped from 25 s to 40 s (overridable via ZIZHAN_BOOT_FALLBACK_SLEEP).
      if [ -f "$WAIT_ANDROID" ]; then
        python3 "$WAIT_ANDROID" --timeout 90 --max-uptime 60 >/dev/null 2>&1 || sleep "${ZIZHAN_BOOT_FALLBACK_SLEEP:-40}"
      else
        sleep "${ZIZHAN_BOOT_FALLBACK_SLEEP:-40}"
      fi
      python3 "$ATTACH" "${ATTACH_ARGS[@]}" || { echo "NO_FASTBOOT (physical front USB-C replug required)"; exit 2; }
    else
      echo "NO_FASTBOOT (LAN reboot failed; physical front USB-C replug required)"
      exit 2
    fi
  else
    echo "NO_FASTBOOT (physical front USB-C replug required)"
    exit 2
  fi
else
  [ -z "$ATTACH_OUT" ] || printf '%s\n' "$ATTACH_OUT"
fi
if [ $# -ge 2 ] && [ -n "$ASK" ]; then
  printf '%s\n' "$2" > "$ASK" || true
fi
FASTBOOT_BOOT_SH="$SCRIPT_DIR/fastboot-boot.sh"
[ -f "$FASTBOOT_BOOT_SH" ] || FASTBOOT_BOOT_SH="$S/fastboot-boot.sh"
bash "$FASTBOOT_BOOT_SH" "$IMG" || exit 3
date '+booted %H:%M:%S'
