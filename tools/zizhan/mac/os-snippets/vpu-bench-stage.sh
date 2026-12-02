#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# os-trial-edit.py snippet (runs as root with $M = mounted OS trial image):
# Cross-compiles userland/vpu_bench18.c for arm64 iOS 18 (4K ad-hoc codesigned)
# into /pong/vpu-bench18, and optionally wires an opt-in LaunchDaemon entry when
# SNIPPET_VPU_AUTORUN=1 is passed (clean SKIP no-op whenever zizhan_vpu_service=0
# disables ZizhanVpuService or when vt-bench18 owns VideoToolbox paravirt).
#
# Usage on Mac host (when phone is in Android over rear USB-A and no cycle is active):
#   python3 tools/zizhan/mac/os-snippets/vpu-bench-stage.sh ... # via os-trial-edit.py:
#   python3 tools/zizhan/mac/os-trial-edit.py <NEW_TRIAL> tools/zizhan/mac/os-snippets/vpu-bench-stage.sh
#   # Optional one-shot boot autorun daemon (yields when zizhan_vpu_vt=1 default is active):
#   SNIPPET_VPU_AUTORUN=1 python3 tools/zizhan/mac/os-trial-edit.py <NEW_TRIAL> tools/zizhan/mac/os-snippets/vpu-bench-stage.sh
set -euo pipefail

if [[ -z "${M:-}" || ! -d "$M/pong" ]]; then
  echo "vpu-bench-stage: invalid OS mount M='${M:-}' (missing /pong)" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../../.." && pwd)"
SRC="$REPO_ROOT/userland/vpu_bench18.c"
if [[ ! -f "$SRC" ]]; then
  echo "vpu-bench-stage: missing source $SRC" >&2
  exit 1
fi

if [[ "${SNIPPET_SKIP_COMPILE:-0}" != "1" ]]; then
  DEV_DIR="$(xcode-select -p)"
  SDK="$(DEVELOPER_DIR="$DEV_DIR" xcrun --sdk iphoneos --show-sdk-path)"
  TMP_BIN="$(mktemp "${TMPDIR:-/tmp}/vpu-bench18.XXXXXX")"
  TMP_ENT="$(mktemp "${TMPDIR:-/tmp}/vpu-bench18-ent.XXXXXX")"
  trap 'rm -f "$TMP_BIN" "$TMP_ENT"' EXIT

  cat >"$TMP_ENT" <<'XML'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.private.memorystatus</key><true/>
</dict></plist>
XML

  DEVELOPER_DIR="$DEV_DIR" xcrun --sdk iphoneos clang \
    -target arm64-apple-ios18.0 \
    -isysroot "$SDK" \
    -std=c11 -O2 -Wall -Wextra -Werror \
    -Wl,-no_fixup_chains \
    -I"$REPO_ROOT/userland" \
    -I"$REPO_ROOT/drivers/PongPower" \
    -framework CoreFoundation \
    -framework IOKit \
    "$SRC" -o "$TMP_BIN"

  codesign --force --sign - --pagesize 4096 --entitlements "$TMP_ENT" "$TMP_BIN"
  codesign --verify --strict "$TMP_BIN"

  cp "$TMP_BIN" "$M/pong/vpu-bench18"
  chown 0:0 "$M/pong/vpu-bench18"
  chmod 755 "$M/pong/vpu-bench18"
fi

if [[ "${SNIPPET_VPU_AUTORUN:-0}" == "1" ]]; then
  python3 - "$M" <<'PY'
import os, pathlib, plistlib, stat, sys

mount = pathlib.Path(sys.argv[1])
label = "org.unixnu.zizhan.vpu-bench18"
rel_plist = f"/System/Library/LaunchDaemons/{label}.plist"
job = {
    "Label": label,
    "ProgramArguments": ["/pong/vpu-bench18", "--boot-selftest"],
    "UserName": "root",
    "RunAtLoad": True,
    "LaunchOnlyOnce": True,
    "POSIXSpawnType": "Interactive",
    "JetsamProperties": {
        "JetsamMemoryLimit": 65536,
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

# Register 64 MB override in all com.apple.jetsamproperties.*.plist (J171/J172/etc.)
# so runningboardd does not clamp vpu-bench18 to Version4.Daemon.Override.Global (6 MB).
jetsam_override = {
    "ActiveSoftMemoryLimit": 64,
    "InactiveHardMemoryLimit": 64,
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
    chown 0:0 "$M/System/Library/LaunchDaemons/org.unixnu.zizhan.vpu-bench18.plist"
  fi
  chmod 644 "$M/System/Library/LaunchDaemons/org.unixnu.zizhan.vpu-bench18.plist"
else
  python3 - "$M" <<'PY'
import os, pathlib, plistlib, stat, sys

mount = pathlib.Path(sys.argv[1])
label = "org.unixnu.zizhan.vpu-bench18"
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

if [[ -f "$M/pong/vpu-bench18" ]]; then
  shasum -a 256 "$M/pong/vpu-bench18" || sha256sum "$M/pong/vpu-bench18"
  ls -la "$M/pong/vpu-bench18"
fi
