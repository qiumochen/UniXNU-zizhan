#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# os-trial-edit.py snippet (runs as root with $M = mounted OS trial image):
# Cross-compiles userland/vpu_bench18.c for arm64 iOS 18 (4K ad-hoc codesigned)
# into /pong/vpu-bench18, and optionally wires an opt-in LaunchDaemon entry when
# SNIPPET_VPU_AUTORUN=1 is passed (even then, vpu-bench18 is a clean SKIP no-op
# whenever kernel boot-arg zizhan_vpu_service=1 is not enabled; default OFF).
#
# Usage on Mac host (when phone is in Android over rear USB-A and no cycle is active):
#   python3 tools/zizhan/mac/os-trial-edit.py <NEW_TRIAL> tools/zizhan/mac/os-snippets/vpu-bench-stage.sh
#   # Optional one-shot boot autorun daemon (still gated on zizhan_vpu_service=1):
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

DEV_DIR="$(xcode-select -p)"
SDK="$(DEVELOPER_DIR="$DEV_DIR" xcrun --sdk iphoneos --show-sdk-path)"
TMP_BIN="$(mktemp "${TMPDIR:-/tmp}/vpu-bench18.XXXXXX")"
trap 'rm -f "$TMP_BIN"' EXIT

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

codesign --force --sign - --pagesize 4096 "$TMP_BIN"
codesign --verify --strict "$TMP_BIN"

cp "$TMP_BIN" "$M/pong/vpu-bench18"
chown 0:0 "$M/pong/vpu-bench18"
chmod 755 "$M/pong/vpu-bench18"

if [[ "${SNIPPET_VPU_AUTORUN:-0}" == "1" ]]; then
  python3 - "$M" <<'PY'
import pathlib, plistlib, sys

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
plist_file.write_bytes(plistlib.dumps(job, fmt=plistlib.FMT_BINARY))

cache_file = mount / "System/Library/xpc/launchd.plist"
if cache_file.is_file():
    cache = plistlib.loads(cache_file.read_bytes())
    if isinstance(cache.get("LaunchDaemons"), dict):
        cache["LaunchDaemons"][rel_plist] = job
        cache_file.write_bytes(plistlib.dumps(cache, fmt=plistlib.FMT_BINARY))
PY
  chown 0:0 "$M/System/Library/LaunchDaemons/org.unixnu.zizhan.vpu-bench18.plist"
  chmod 644 "$M/System/Library/LaunchDaemons/org.unixnu.zizhan.vpu-bench18.plist"
fi

shasum -a 256 "$M/pong/vpu-bench18"
ls -la "$M/pong/vpu-bench18"
