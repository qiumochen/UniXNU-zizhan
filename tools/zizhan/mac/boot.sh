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
        print(
            f"[boot.sh advisory] USB cooldown warning: {cd.get('reason')} "
            f"(recommended_wait_s={cd.get('recommended_wait_s')}, "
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
if ! python3 "$ATTACH" "${ATTACH_ARGS[@]}"; then
  if [ "${ZIZHAN_BOOT_NO_RETRY:-0}" = "1" ]; then
    echo "NO_FASTBOOT (ZIZHAN_BOOT_NO_RETRY=1; skipping LAN reboot retry)"
    exit 2
  fi
  # Tiered bounded recovery: if Android LAN rescue (:8090) is reachable, perform AT MOST ONE
  # clean Android reboot + single retry (with dwc3 LAN pre-reset) before failing closed.
  if [ -f "$RESCUE" ] && python3 "$RESCUE" status >/dev/null 2>&1; then
    if python3 "$RESCUE" reboot >/dev/null 2>&1; then
      if [ -f "$WAIT_ANDROID" ]; then
        python3 "$WAIT_ANDROID" --timeout 90 --max-uptime 60 >/dev/null 2>&1 || sleep 25
      else
        sleep 25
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
fi
[ $# -ge 2 ] && [ -n "$ASK" ] && printf '%s\n' "$2" > "$ASK"
bash "$S/fastboot-boot.sh" "$IMG" || exit 3
date '+booted %H:%M:%S'
