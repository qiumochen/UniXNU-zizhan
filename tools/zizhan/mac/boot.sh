#!/bin/bash
# Mac: put the phone in fastboot (adb reboot bootloader if it is in Android) and RAM-boot an image.
# usage: boot.sh IMG ["ask text for the photo page"]
set -uo pipefail
export PATH=/opt/homebrew/bin:$PATH
IMG=$1
[ -f "$IMG" ] || { echo "NO_IMAGE"; exit 2; }
ASK=${ZIZHAN_ASK_FILE:-}   # optional: file a phone-side photo page shows as the current request
S=${ZIZHAN_SRC:-$HOME/zizhan}
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ATTACH="$SCRIPT_DIR/usb-attach.py"
[ -f "$ATTACH" ] || ATTACH="$S/UniXNU-zizhan/tools/zizhan/mac/usb-attach.py"
RESCUE="$SCRIPT_DIR/lan-rescue.py"
ATTACH_ARGS=(--enter)
if [ -f "$RESCUE" ] && [ "${ZIZHAN_PRE_USB_RESET:-1}" != "0" ]; then
  ATTACH_ARGS+=(--pre-reset-dwc3)
fi
if ! python3 "$ATTACH" "${ATTACH_ARGS[@]}"; then
  # Tiered bounded recovery: if Android LAN rescue (:8090) is reachable, perform AT MOST ONE
  # clean Android reboot + single retry (with dwc3 LAN pre-reset) before failing closed.
  if [ -f "$RESCUE" ] && python3 "$RESCUE" status >/dev/null 2>&1; then
    if python3 "$RESCUE" reboot >/dev/null 2>&1; then
      sleep 25
      python3 "$ATTACH" "${ATTACH_ARGS[@]}" || { echo "NO_FASTBOOT (physical rear USB-A replug required)"; exit 2; }
    else
      echo "NO_FASTBOOT (LAN reboot failed; physical rear USB-A replug required)"
      exit 2
    fi
  else
    echo "NO_FASTBOOT (physical rear USB-A replug required)"
    exit 2
  fi
fi
[ $# -ge 2 ] && [ -n "$ASK" ] && printf '%s\n' "$2" > "$ASK"
bash "$S/fastboot-boot.sh" "$IMG" || exit 3
date '+booted %H:%M:%S'
