#!/bin/bash
# Mac: compile the default zizhan GPU + Wi-Fi kernel; CI selects its reduced defconfig explicitly.
# Compiler concurrency: JOBS=<N> (or ZIZHAN_BUILD_JOBS=<N>, default 6). Keep CPUS=8 in ci_boot_ufs.sh (XNU ADT --cpus).
set -euo pipefail
SRC=${ZIZHAN_SRC:-$HOME/zizhan}
export PATH=$SRC/venv/bin:/opt/homebrew/bin:$PATH
source $SRC/ci-env.sh
cd $SRC/UniXNU-zizhan
BUILD_JOBS=${JOBS:-${ZIZHAN_BUILD_JOBS:-6}}
python3 scripts/build-pong-format2.py --unixnu $SRC/UniXNU-pin --out $SRC/UniXNU-zizhan/out --jobs "$BUILD_JOBS" --defconfig ${DEFCONFIG:-zizhan_ipados18_gpu_defconfig}
echo KERNEL_DONE
