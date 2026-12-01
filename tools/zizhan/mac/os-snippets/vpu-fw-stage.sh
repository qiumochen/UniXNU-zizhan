#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# os-trial-edit.py snippet (runs as root with $M = mounted OS trial image):
# Stages local Xiaomi MIX Fold 2 Iris2 firmware (vpu20_4v.mbn) into
# /pong/firmware/vpu20_4v.mbn (+ compatibility symlink /pong/vpu20_4v.mbn)
# for opt-in zizhan_vpu_probe=2 hardware handshake trials.
#
# Usage on Mac host (when phone is in Android over rear USB-A and no cycle is active):
#   # Optional if only split .mdt/.b00..b19 were pulled:
#   #   python3 tools/zizhan/mdt2mbn.py "$ZIZHAN_SRC/work/firmware/iris2/vpu20_4v.mdt" \
#   #     "$ZIZHAN_SRC/work/firmware/iris2/vpu20_4v.mbn"
#   SNIPPET_VPU_MBN="$ZIZHAN_SRC/work/firmware/iris2/vpu20_4v.mbn" \
#     python3 tools/zizhan/mac/os-trial-edit.py <NEW_TRIAL> tools/zizhan/mac/os-snippets/vpu-fw-stage.sh
#
# NEVER commit vpu20_4v.mbn or any .mdt/.bNN firmware binary into Git.
set -euo pipefail

if [[ -z "${M:-}" || ! -d "$M/pong" ]]; then
  echo "vpu-fw-stage: invalid OS mount M='${M:-}' (missing /pong)" >&2
  exit 1
fi
if [[ -z "${SNIPPET_VPU_MBN:-}" || ! -f "$SNIPPET_VPU_MBN" ]]; then
  echo "vpu-fw-stage: SNIPPET_VPU_MBN missing or not a file" >&2
  exit 1
fi

python3 - "$SNIPPET_VPU_MBN" <<'PY'
import struct, sys

path = sys.argv[1]
with open(path, "rb") as fh:
    hdr = fh.read(64)
    fh.seek(0, 2)
    size = fh.tell()

if size < 52 or size > 16 * 1024 * 1024:
    raise SystemExit(f"vpu-fw-stage: unexpected firmware file size {size}")
if hdr[:4] != b"\x7fELF" or hdr[5] != 1 or hdr[4] not in (1, 2):
    raise SystemExit("vpu-fw-stage: input is not a little-endian ELF32/ELF64 .mbn")
(e_machine,) = struct.unpack_from("<H", hdr, 18)
if e_machine != 94:
    raise SystemExit(f"vpu-fw-stage: expected EM_XTENSA (94), got {e_machine}")
PY

mkdir -p "$M/pong/firmware"
chown 0:0 "$M/pong/firmware"
chmod 755 "$M/pong/firmware"

cp "$SNIPPET_VPU_MBN" "$M/pong/firmware/vpu20_4v.mbn"
chown 0:0 "$M/pong/firmware/vpu20_4v.mbn"
chmod 644 "$M/pong/firmware/vpu20_4v.mbn"

ln -snf "firmware/vpu20_4v.mbn" "$M/pong/vpu20_4v.mbn"
chown -h 0:0 "$M/pong/vpu20_4v.mbn"

shasum -a 256 "$M/pong/firmware/vpu20_4v.mbn"
ls -la "$M/pong/vpu20_4v.mbn" "$M/pong/firmware/vpu20_4v.mbn"
