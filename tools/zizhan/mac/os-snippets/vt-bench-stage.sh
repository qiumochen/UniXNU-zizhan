#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# os-trial-edit.py snippet (runs as root with $M = mounted OS trial image):
# Cross-compiles userland/vt_bench18.c for arm64 iOS 18 (4K ad-hoc codesigned
# with com.apple.videotoolbox.decode-in-process entitlement) into /pong/vt-bench18,
# and optionally wires an opt-in LaunchDaemon entry when SNIPPET_VT_AUTORUN=1 is
# passed (declaring POSIXSpawnType=Interactive and JetsamMemoryLimit=262144 KiB (256 MiB) so
# 22H374's default 6 MB InactiveHard Jetsam cap never kills dual-session 1080p vt-bench18; clean
# SKIP no-op whenever zizhan_vpu_vt=0 or zizhan_vpu_service=0 disables the driver).
#
# Usage on Mac host (when phone is in Android over rear USB-A and no cycle is active):
#   python3 tools/zizhan/mac/os-trial-edit.py <NEW_TRIAL> tools/zizhan/mac/os-snippets/vt-bench-stage.sh
#   # Optional one-shot boot autorun daemon (default-ON kernel; zizhan_vpu_vt=0 skips cleanly):
#   SNIPPET_VT_AUTORUN=1 python3 tools/zizhan/mac/os-trial-edit.py <NEW_TRIAL> tools/zizhan/mac/os-snippets/vt-bench-stage.sh
set -euo pipefail

if [[ -z "${M:-}" || ! -d "$M/pong" ]]; then
  echo "vt-bench-stage: invalid OS mount M='${M:-}' (missing /pong)" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../../.." && pwd)"
SRC="$REPO_ROOT/userland/vt_bench18.c"
if [[ ! -f "$SRC" ]]; then
  echo "vt-bench-stage: missing source $SRC" >&2
  exit 1
fi

if [[ "${SNIPPET_SKIP_COMPILE:-0}" != "1" ]]; then
  DEV_DIR="$(xcode-select -p)"
  SDK="$(DEVELOPER_DIR="$DEV_DIR" xcrun --sdk iphoneos --show-sdk-path)"
  TMP_BIN="$(mktemp "${TMPDIR:-/tmp}/vt-bench18.XXXXXX")"
  TMP_ENT="$(mktemp "${TMPDIR:-/tmp}/vt-bench18-ent.XXXXXX.plist")"
  trap 'rm -f "$TMP_BIN" "$TMP_ENT"' EXIT

  cat >"$TMP_ENT" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>platform-application</key>
    <true/>
    <key>com.apple.private.memorystatus</key>
    <true/>
    <key>com.apple.videotoolbox.decode-in-process</key>
    <true/>
</dict>
</plist>
PLIST

  DEVELOPER_DIR="$DEV_DIR" xcrun --sdk iphoneos clang \
    -target arm64-apple-ios18.0 \
    -isysroot "$SDK" \
    -std=c11 -O2 -Wall -Wextra -Werror \
    -Wl,-no_fixup_chains \
    -I"$REPO_ROOT/userland" \
    -I"$REPO_ROOT/drivers/PongPower" \
    -framework CoreFoundation \
    -framework IOKit \
    -framework CoreMedia \
    -framework CoreVideo \
    -framework IOSurface \
    -framework VideoToolbox \
    "$SRC" -o "$TMP_BIN"

  codesign --force --sign - --pagesize 4096 --entitlements "$TMP_ENT" "$TMP_BIN"
  codesign --verify --strict "$TMP_BIN"

  cp "$TMP_BIN" "$M/pong/vt-bench18"
  chown 0:0 "$M/pong/vt-bench18"
  chmod 755 "$M/pong/vt-bench18"
fi

if [[ "${SNIPPET_VT_AUTORUN:-0}" == "1" ]]; then
  python3 - "$M" <<'PY'
import os, pathlib, plistlib, stat, sys

mount = pathlib.Path(sys.argv[1])
label = "org.unixnu.zizhan.vt-bench18"
rel_plist = f"/System/Library/LaunchDaemons/{label}.plist"
job = {
    "Label": label,
    "ProgramArguments": ["/pong/vt-bench18", "--boot-selftest"],
    "UserName": "root",
    "RunAtLoad": True,
    "LaunchOnlyOnce": True,
    "POSIXSpawnType": "Interactive",
    "JetsamProperties": {
        "JetsamMemoryLimit": 262144,
        "JetsamPriority": 18,
    },
    "StandardOutPath": "/dev/console",
    "StandardErrorPath": "/dev/console",
}
plist_file = mount / rel_plist.lstrip("/")
plist_file.parent.mkdir(parents=True, exist_ok=True)
plist_file.write_bytes(plistlib.dumps(job, fmt=plistlib.FMT_BINARY))

cache_file = mount / "System/Library/xpc/launchd.plist"
if cache_file.is_file():
    cache = plistlib.loads(cache_file.read_bytes())
    if isinstance(cache.get("LaunchDaemons"), dict):
        cache["LaunchDaemons"][rel_plist] = job
        cache_file.write_bytes(plistlib.dumps(cache, fmt=plistlib.FMT_BINARY))

# Register 256 MB override in all com.apple.jetsamproperties.*.plist (J171/J172/etc.)
# so runningboardd does not clamp dual-1080p vt-bench18 to Version4.Daemon.Override.Global (6 MB).
jetsam_override = {
    "ActiveSoftMemoryLimit": 256,
    "InactiveHardMemoryLimit": 256,
    "JetsamPriority": 140,
}
for jp_file in sorted(mount.glob("System/Library/LaunchDaemons/com.apple.jetsamproperties.*.plist")):
    if not jp_file.is_file():
        continue
    st = jp_file.stat()
    jp = plistlib.loads(jp_file.read_bytes())
    if not isinstance(jp, dict):
        continue
    v4 = jp.get("Version4")
    if not isinstance(v4, dict):
        v4 = {}
        jp["Version4"] = v4
    daemon = v4.get("Daemon")
    if not isinstance(daemon, dict):
        daemon = {}
        v4["Daemon"] = daemon
    override = daemon.get("Override")
    if not isinstance(override, dict):
        override = {}
        daemon["Override"] = override
    override[label] = dict(jetsam_override)
    jp_file.write_bytes(plistlib.dumps(jp, fmt=plistlib.FMT_BINARY))
    os.chmod(jp_file, stat.S_IMODE(st.st_mode))
    if os.geteuid() == 0:
        os.chown(jp_file, st.st_uid, st.st_gid)
PY
  if [[ "$(id -u)" == "0" ]]; then
    chown 0:0 "$M/System/Library/LaunchDaemons/org.unixnu.zizhan.vt-bench18.plist"
  fi
  chmod 644 "$M/System/Library/LaunchDaemons/org.unixnu.zizhan.vt-bench18.plist"
else
  python3 - "$M" <<'PY'
import os, pathlib, plistlib, stat, sys

mount = pathlib.Path(sys.argv[1])
label = "org.unixnu.zizhan.vt-bench18"
rel_plist = f"/System/Library/LaunchDaemons/{label}.plist"
plist_file = mount / rel_plist.lstrip("/")
plist_file.unlink(missing_ok=True)

cache_file = mount / "System/Library/xpc/launchd.plist"
if cache_file.is_file():
    st = cache_file.stat()
    cache = plistlib.loads(cache_file.read_bytes())
    daemons = cache.get("LaunchDaemons")
    if isinstance(daemons, dict) and rel_plist in daemons:
        del daemons[rel_plist]
        cache_file.write_bytes(plistlib.dumps(cache, fmt=plistlib.FMT_BINARY))
        os.chmod(cache_file, stat.S_IMODE(st.st_mode))
        if os.geteuid() == 0:
            os.chown(cache_file, st.st_uid, st.st_gid)

for jp_file in sorted(mount.glob("System/Library/LaunchDaemons/com.apple.jetsamproperties.*.plist")):
    if not jp_file.is_file():
        continue
    st = jp_file.stat()
    jp = plistlib.loads(jp_file.read_bytes())
    ov = (((jp.get("Version4") or {}).get("Daemon") or {}).get("Override")) if isinstance(jp, dict) else None
    if isinstance(ov, dict) and label in ov:
        del ov[label]
        jp_file.write_bytes(plistlib.dumps(jp, fmt=plistlib.FMT_BINARY))
        os.chmod(jp_file, stat.S_IMODE(st.st_mode))
        if os.geteuid() == 0:
            os.chown(jp_file, st.st_uid, st.st_gid)
PY
fi

if [[ -f "$M/pong/vt-bench18" ]]; then
  shasum -a 256 "$M/pong/vt-bench18" || sha256sum "$M/pong/vt-bench18"
  ls -la "$M/pong/vt-bench18"
fi
