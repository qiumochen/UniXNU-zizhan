#!/bin/bash
# Mac: Pong's full 22H374 package (prelink + UFS root windows + userland boot args) on the zizhan UEFI.
# The root image lives in a pinned file on Android /data (install_pinned.py prints the 4K block).
# usage: [CPUS=8] [PROFILE=zizhan_ipados18_gpu] [DAILY=1] [ZIZHAN_MEM_PROFILE=tier1|baseline|tier2] ci_boot_ufs.sh NAME SHNGROOT_4K [extra kernel args...]
# NOTE: CPUS sets XNU ADT --cpus (must stay 8 on SM8475 4+3+1; use ZIZHAN_BUILD_JOBS or JOBS in ci_kernel.sh for compiler concurrency).
set -euo pipefail
SRC=${ZIZHAN_SRC:-$HOME/zizhan}
export PATH=$SRC/venv/bin:/opt/homebrew/bin:$PATH
source $SRC/ci-env.sh
export PONG_BOOT_TEMPLATE=$SRC/out/zizhan-uefi.img
cd "${PONG_REPO:-$SRC/UniXNU-zizhan}"
NAME=${1:?name}; BLK=${2:?shngroot 4k block}; shift 2
python3 scripts/zizhan_boot_guards.py check-name "$NAME"
CPU_GUARD_ARGS=(check-cpus "${CPUS:-8}")
if [ "${ZIZHAN_ALLOW_NON8_CPUS:-0}" = 1 ]; then
  CPU_GUARD_ARGS+=(--allow-non8)
fi
python3 scripts/zizhan_boot_guards.py "${CPU_GUARD_ARGS[@]}"
PROF=${PROFILE:-zizhan_ipados18_gpu}
# The device default includes GPU + Wi-Fi. Reduced CI builds remain explicit.
if [ -n "${ART_DIR:-}" ]; then
  A="$ART_DIR"
else
  A=$(PROFILE=$PROF python3 -c "import json,os,pathlib;f=[p for p in pathlib.Path('out').rglob('PONG_FORMAT2_RESULT.json') if p.parent.name==os.environ['PROFILE']];assert len(f)==1,f;print(pathlib.Path(json.loads(f[0].read_text())['output'])/'kernel')")
fi
OUT=$SRC/out/$NAME; rm -rf "$OUT" "$OUT.chosen-bootargs.txt"
# GPU/Wi-Fi startup follows the compiled kernel report. WIFI=0 is an explicit
# radio-off diagnostic override. Touch, audio, BT, SLPI and ADSP follow the
# verified daily profile when their local firmware inputs are present.
# Scaled machine timeouts as UniXNU-sheng's board.toml: the DEVELOPMENT kernel panics when interrupts stay masked over 500 us
# or a lock spins too long; under Gunyah on this SoC that trips on ordinary stalls (g93: 658 us in mk_timer_expire). x40 keeps
# the checks for real hangs. The interrupt-masked check still panicked at about 1.7 ms with its scale given (g96), so it only
# records (interrupt-masked-debug-mode=1, SCHED_HYGIENE_MODE_TRACE) instead of panicking.
# pong_klog_4k (klog.py setup): the kernel copies the ramoops zones to a pinned file before resetting; KLOG=0 leaves it out.
KLOGARG=$( [ "${KLOG:-1}" != 1 ] || [ ! -f "$SRC/klog.py" ] || python3 "$SRC/klog.py" arg )
# The kernel is built with E/P clusters (patches/xnu-ipados18/0008) and hangs early without cluster-type in the ADT (g97).
export PONG_ADT_CLUSTERS=${PONG_ADT_CLUSTERS:-1}
python3 - "$SRC" "$A" "$OUT" "$BLK" "$PROF" "$KLOGARG" "$@" > "$OUT.log" 2>&1 <<'PY' || { tail -20 "$OUT.log"; exit 1; }
import os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path("scripts").resolve()))
from zizhan_boot_guards import resolve_max_unattended_autoreset, validate_unattended_args
from zizhan_memory_profile import normalize_memory_profile

src, art, out, blk, prof, klog = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6]
raw_extra = sys.argv[7:]
mem_profile_raw = os.environ.get("ZIZHAN_MEM_PROFILE", "zizhan-tier1")
cli_extra = []
idx = 0
while idx < len(raw_extra):
    arg = raw_extra[idx]
    if arg == "--memory-profile":
        if idx + 1 >= len(raw_extra):
            raise SystemExit("--memory-profile requires a value (baseline, tier1 or tier2)")
        mem_profile_raw = raw_extra[idx + 1]
        idx += 2
        continue
    if arg.startswith("--memory-profile="):
        mem_profile_raw = arg.split("=", 1)[1]
        idx += 1
        continue
    cli_extra.extend(x for x in arg.split() if x)
    idx += 1
try:
    mem_profile = normalize_memory_profile(mem_profile_raw)
except ValueError as exc:
    raise SystemExit(str(exc)) from None

def canonical_key(token):
    k = token.split("=", 1)[0]
    return k[1:] if k.startswith("-") and k != "-v" and not k.startswith("-apfs") else k

def set_kv(items, token):
    key = canonical_key(token)
    items[:] = [old for old in items if canonical_key(old) != key]
    items.append(token)

def parse_u32_token(token):
    if "=" not in token:
        return 1
    raw = token.split("=", 1)[1].strip()
    if not raw:
        raise SystemExit(f"Invalid empty integer boot-arg: {token}")
    neg = raw.startswith("-")
    body = raw[1:] if raw[:1] in "+-" else raw
    try:
        if body.startswith(("0x", "0X")):
            val = int(body, 16)
        elif body.startswith("0") and len(body) > 1 and body.isdigit():
            val = int(body, 8)
        else:
            val = int(body, 10)
    except ValueError as exc:
        raise SystemExit(f"Invalid integer boot-arg {token!r}: {exc}") from None
    if neg:
        val = -val
    return val & 0xFFFFFFFF

def xnu_uint_arg(items, name, default=None):
    found = default
    for tok in items:
        if canonical_key(tok) == name:
            found = parse_u32_token(tok)
    return found

args = []
if klog:
    for tok in klog.split():
        set_kv(args, tok)
for tok in (
    f"pong_shngroot_4k={blk}",
    f"pong_touch={os.environ.get('TOUCH', '1')}",
    "pong_audio=0",
    f"pong_adsp={os.environ.get('ADSP', '2')}",
    "vm_compression_limit=1048576",
    "ml-timeout-lock-panic-scale=40",
    "interrupt-masked-debug-mode=1",
    "thid_should_crash=0",
):
    set_kv(args, tok)

wifi_env = os.environ.get("WIFI", "")
if wifi_env:
    set_kv(args, f"pong_wifi={wifi_env}")
tz = os.environ.get("PONG_TZ", "Asia/Shanghai")
if tz and tz != "-":
    set_kv(args, f"pong_tz={tz}")

daily = (
    os.environ.get("DAILY", "1") != "0"
    and prof == "zizhan_ipados18_gpu"
    and xnu_uint_arg(cli_extra, "zizhan_daily", 1) != 0
)
attended = os.environ.get("ZIZHAN_USER_PRESENT") == "yes" or os.environ.get("ATTENDED") == "1"

amp_wmfw = Path(os.environ.get("ZIZHAN_AMP_WMFW", str(src / "work/hardware-20261115/amp-original-inputs-v1/cs35l41-dsp1-spk-prot.wmfw")))
amp_ready = (
    os.environ.get("AUDIO", "1") != "0"
    and amp_wmfw.is_file()
    and (amp_wmfw.parent / "T-cs35l41-dsp1-spk-prot.bin").is_file()
    and (amp_wmfw.parent / "B-cs35l41-dsp1-spk-prot.bin").is_file()
)
bt_dir = Path(os.environ.get("ZIZHAN_BT_FW_DIR", str(src / "work/bt-fw")))
bt_ready = (
    os.environ.get("BT", "1") != "0"
    and wifi_env != "0"
    and (bt_dir / "hpbtfw21.tlv").is_file()
    and (bt_dir / "hpnv21g.bin").is_file()
)
sfs = Path(os.environ.get("ZIZHAN_SENSORS_FS", str(src / "work/sensors-vendor/sensors-fs.bin")))
slpi_ready = os.environ.get("SLPI", "1") != "0" and sfs.is_file()

if daily:
    if amp_ready:
        for tok in (
            f"zizhan_cal_t={os.environ.get('ZIZHAN_CAL_T', '9269')}",
            f"zizhan_cal_b={os.environ.get('ZIZHAN_CAL_B', '8771')}",
        ):
            set_kv(args, tok)
        if attended:
            for tok in ("zizhan_audio_attended=1", "zizhan_user_present=1", "zizhan_amp_lvl=1"):
                set_kv(args, tok)
        else:
            set_kv(args, "zizhan_pulse_dry=1")
    elif os.environ.get("AUDIO", "1") == "0":
        set_kv(args, "zizhan_audio_service=0")
        set_kv(args, "zizhan_audio_prm=0")
    if os.environ.get("HAPTICS", "1") == "0":
        set_kv(args, "zizhan_haptics=0")
    else:
        set_kv(args, "zizhan_haptics_dry=0" if attended else "zizhan_haptics_dry=1")
        if attended:
            set_kv(args, "zizhan_user_present=1")
    if bt_ready:
        set_kv(args, "pong_inj=/pong/bt.dylib:BlueTool,bluetoothd")
    elif os.environ.get("BT", "1") == "0":
        set_kv(args, "zizhan_bt_probe=0")
    if not slpi_ready and os.environ.get("SLPI", "1") == "0":
        set_kv(args, "zizhan_slpi=0")

if mem_profile == "zizhan-tier2":
    set_kv(args, "zizhan_mem_tier=2")

for tok in cli_extra:
    set_kv(args, tok)

if os.environ.get("DEBUGD", "0") == "1" and xnu_uint_arg(args, "zizhan_debugd", None) is None:
    set_kv(args, "zizhan_debugd=1")

if not attended and os.environ.get("ZIZHAN_ATTENDED_PACKAGE") != "1":
    if xnu_uint_arg(args, "pong_autoreset", None) is None:
        set_kv(args, "pong_autoreset=300")
    try:
        validate_unattended_args(args, attended=False, max_autoreset=resolve_max_unattended_autoreset())
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
else:
    # OBS-04: PongBootReset.h defaults to 300 s when pong_autoreset is omitted;
    # attended packages MUST explicitly write pong_autoreset=0 unless overridden.
    if xnu_uint_arg(args, "pong_autoreset", None) is None:
        set_kv(args, "pong_autoreset=0")

# Keep DarwinBoot's <1024-byte command line for loader/early-XNU/kern.bootargs keys; move board zizhan_* and pong_inj
# flags into /chosen zizhan-boot-args when XNU patch 0035 is present in the compiled kernel.
# Userland keys read directly from kern.bootargs (touch.c keyboard test + bt_compat18.c overrides) stay on cmdline.
CMDLINE_ONLY_ZIZHAN = {
    "zizhan_type_url", "zizhan_type_at", "zizhan_key_ms", "zizhan_key_focus",
    "zizhan_bt_vendor", "zizhan_bt_script", "zizhan_bt_transport", "zizhan_bt_oilog", "zizhan_bt_watch",
    "zizhan_mem_tier",
}
has_chosen_args = os.environ.get("ARGS_BLOB", "1") != "0" and b"zizhan-boot-args" in (art / "mach.development.pong").read_bytes()
moved = []
if has_chosen_args:
    for tok in list(args):
        key = canonical_key(tok)
        if not tok.startswith("-") and ((key.startswith("zizhan_") and key not in CMDLINE_ONLY_ZIZHAN) or key == "pong_inj"):
            moved.append(tok)
            args.remove(tok)

chosen_text = " ".join(moved)
if len(chosen_text.encode("utf-8")) > 1020:
    raise SystemExit(f"/chosen zizhan-boot-args exceeds 1020-byte XNU/sysctl buffer ({len(chosen_text.encode('utf-8'))} bytes)")

audio_svc = xnu_uint_arg(args + moved, "zizhan_audio_service", 1 if daily else 0)
audio_prm = xnu_uint_arg(args + moved, "zizhan_audio_prm", 42 if daily else 0)
bt_probe = xnu_uint_arg(args + moved, "zizhan_bt_probe", 4 if daily else 0)
slpi_mode = xnu_uint_arg(args + moved, "zizhan_slpi", 4 if daily else 0)

cmd = [
    sys.executable,
    "scripts/build-ipados18-prelinked-boot.py",
    "--artifact-dir", str(art),
    "--output-dir", str(out),
    "--volume-layout", os.environ["PONG_VOLUME_LAYOUT"],
    "--cpus", os.environ.get("CPUS", "8"),
    "--identity", os.environ.get("IDENTITY", "ipad7-12"),
]
if mem_profile != "baseline":
    is_tier2 = mem_profile == "zizhan-tier2"
    loader_env_key = "ZIZHAN_TIER2_LOADER" if is_tier2 else "ZIZHAN_TIER1_LOADER"
    loader_env = os.environ.get(loader_env_key)
    if loader_env:
        opt_loader = Path(loader_env)
    else:
        loader_tag = "tier2" if is_tier2 else "tier1"
        opt_loader = Path(
            "mac-build/darwinboot24-tier2/DarwinBoot24.efi"
            if is_tier2
            else "mac-build/darwinboot24-tier1/DarwinBoot24.efi"
        )
        loader_sources = (
            Path("drivers/DarwinBoot24/DarwinBootPkg/Driver/DarwinBoot.c"),
            Path("drivers/DarwinBoot24/DarwinBootPkg/Driver/ZizhanMemoryReclaim.h"),
        )
        loader_blob = opt_loader.read_bytes() if opt_loader.is_file() else b""
        need_build = (
            not opt_loader.is_file()
            or b"zizhan-memory-tier1" not in loader_blob
            or (is_tier2 and b"zizhan_mem_tier=2" not in loader_blob)
            or any(s.stat().st_mtime > opt_loader.stat().st_mtime for s in loader_sources if s.is_file())
        )
        if need_build:
            subprocess.run([
                sys.executable,
                "scripts/build-darwinboot24-macos.py",
                "--edk2", str(src / "uefi-zizhan/Mu_Basecore"),
                "--package", str(src / "UniXNU-pin/package"),
                "--output-dir", str(src / f"work/Pong-DarwinBoot24-{loader_tag}"),
                "--artifact-dir", str(opt_loader.parent),
            ], check=True)
    cmd += ["--memory-profile", mem_profile, "--loader", str(opt_loader)]
else:
    cmd += ["--memory-profile", "baseline"]
for tok in args:
    cmd += ["--kernel-arg", tok]
if amp_ready and (audio_svc > 0 or audio_prm >= 29):
    cmd += ["--cs35l41-protection", str(amp_wmfw), "--cs35l41-coefficients", str(amp_wmfw.parent)]
chosen = []
if moved:
    blob = Path(str(out) + ".chosen-bootargs.txt")
    blob.write_text(chosen_text + "\0")
    chosen.append(f"zizhan-boot-args={blob}")
if bt_ready and bt_probe >= 3:
    chosen += [f"zizhan-bt-rampatch={bt_dir / 'hpbtfw21.tlv'}", f"zizhan-bt-nvm={bt_dir / 'hpnv21g.bin'}"]
    cmd += ["--bt-node", os.environ.get("BT_NODE", "02:5a:69:7a:68:01")]
if slpi_ready and slpi_mode >= 3:
    chosen.append(f"zizhan-sensors-fs={sfs}")
if xnu_uint_arg(args + moved, "zizhan_debugd", 0) != 0 and not any(c.startswith("zizhan-dbg-token=") for c in chosen):
    tok_file = Path(os.environ.get("ZIZHAN_DBG_TOKEN_FILE", str(src / "work/.zizhan-dbg-token")))
    if not tok_file.is_file() or len(tok_file.read_text().strip()) < 16:
        import secrets
        tok_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(tok_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as tf:
            tf.write(secrets.token_hex(32) + "\n")
    os.chmod(tok_file, 0o600)
    chosen.append(f"zizhan-dbg-token={tok_file}")
for spec in chosen:
    cmd += ["--chosen-blob", spec]

subprocess.run(cmd, check=True)
PY
tail -2 "$OUT.log"
grep '^args' "$OUT/stage/EFI/UniXNU/unixnu.toml"
# DarwinBoot24 takes at most 1024 bytes of command line (BootArgs.h); a longer one fails the boot and leaves the phone at the
# UniXNU menu with no watchdog armed (g98: 1033 bytes).
LEN=$(grep '^args' "$OUT/stage/EFI/UniXNU/unixnu.toml" | sed 's/^args = "//; s/"$//' | wc -c | tr -d ' ')
echo "command line $LEN bytes"
# ALLOW_LONG_CMDLINE=1 skips the check, to test DarwinBoot24's refused-boot path (retries, logfs:\BOOTFAIL.TXT, back to fastboot).
# (LEN counts the newline; DarwinBoot24 refuses a line over 1023 characters, see BootOnce.)
[ "$LEN" -le 1020 ] || [ "${ALLOW_LONG_CMDLINE:-0}" = 1 ] || { echo "COMMAND LINE TOO LONG ($LEN bytes, DarwinBoot24 takes 1023 characters)"; exit 1; }
ls -la "$OUT/pong-xnu-initial.img"
