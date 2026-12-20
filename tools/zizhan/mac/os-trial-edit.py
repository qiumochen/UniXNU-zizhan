#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Mac: derive a new OS trial from the installed one by editing files in its system image, install it, verify it.

usage: os-trial-edit.py NEW [SNIPPET] [--ui | --ui-prebuilt PATH] [--audio-hal PATH] [--bt-dylib PATH] [--init | --init-prebuilt PATH] [--wifi-service PATH] [--sleepserver PATH] [--from TRIAL] [--full] [--activate] [--dry-run]
       os-trial-edit.py --reinstall TRIAL [--full] [--activate]

A trial is work/userland-22H374/<name>/ (ufs-layout.json, resume-install.json, libpong-ui.dylib, wifi-service18), the unit the
round preflight (app-preflight.py, NIGHT_OS_TRIAL in work/m1-firstsound/run-daily-10.sh) verifies against the phone.
  1. clone the FROM trial's OS image (default: the active NIGHT_OS_TRIAL) into the NEW trial directory (APFS clone)
  2. mount it read-write and run SNIPPET as root with $M = the mount point (it must only touch files under $M)
  3. compare it with FROM's image in install_pinned CHUNK units; the new resume state keeps every unchanged OS chunk as done,
     so only changed chunks are written (--full writes the whole OS window, for a phone that does not hold FROM's image)
  4. install_pinned.py --only OS --resume, then app-preflight.py reads the whole installed OS back and checks its hash
  5. --activate points run-daily-10.sh's NIGHT_OS_TRIAL at NEW (later rounds verify against it)
--ui rebuilds the UI adapter (/pong/libpong-ui18.dylib) from userland/ with prepared/ui-compile-command.json (a removed Xcode or SDK
in that command is replaced by the active one), puts it in the image and the trial, and --activate also updates
APP01_EXPECTED_UI_SHA256.
--ui-prebuilt PATH stages a prebuilt arm64 4K-signed /pong/libpong-ui18.dylib (mutually exclusive with --ui).
--audio-hal PATH stages a prebuilt arm64 4K-signed ZizhanAudio.driver bundle at /pong/audio-hal18/ZizhanAudio.driver.
--bt-dylib PATH stages a prebuilt arm64 4K-signed /pong/bt.dylib.
--init-prebuilt PATH stages a prebuilt arm64 4K-signed static /sbin/launchd and /pong/init (mutually exclusive with --init).
--wifi-service PATH stages a prebuilt arm64 4K-signed /pong/wifi-service18 (and updates APP01_EXPECTED_HELPER_SHA256 on --activate).
--sleepserver PATH optionally stages a prebuilt arm64 4K-signed /pong/sleepserver (22H374 active OS uses stock SleepDaemon.framework/sleepd unless explicitly switched).
--dry-run validates arguments, sealed anchors, and all staged userland binaries offline without touching adb or any image.
--init rebuilds the boot helper (/sbin/launchd and /pong/init = userland/init.c) with prepared/compile-command.json, the active
Xcode/SDK and build-ipados18.py's current PONG_UI_EXTRA_PROCESSES, and replaces both copies in the image (owner and mode kept).
--reinstall TRIAL writes an existing trial back (rollback). The phone must be in Android with adb; no round may be running.
"""
import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["PATH"] = "/opt/homebrew/bin:" + os.environ.get("PATH", "")   # adb, fastboot, uhubctl
ROOT = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan")).resolve()
SCRIPT_REPO = Path(__file__).resolve().parents[3]
REPO = SCRIPT_REPO if (SCRIPT_REPO / "tools/zizhan/mac").is_dir() else (
    ROOT / "UniXNU-zizhan" if (ROOT / "UniXNU-zizhan/scripts").is_dir() else SCRIPT_REPO
)
TRIALS = ROOT / "work/userland-22H374"
RUN_TEMPLATE = ROOT / "work/m1-firstsound/run-daily-10.sh"
sys.path.insert(0, str(SCRIPT_REPO / "scripts"))
sys.path.insert(0, str(REPO / "tools/zizhan/mac"))
from zizhan_boot_guards import validate_trial_name, verify_battery_temp_tenths  # noqa: E402
import install_pinned as install  # noqa: E402  (CHUNK, manifest, ADB)


def log(msg):
    print(msg, flush=True)


def template_env():
    text = RUN_TEMPLATE.read_text()
    env = dict(re.findall(r"^export (NIGHT_OS_TRIAL|APP01_EXPECTED_UI_SHA256|APP01_EXPECTED_HELPER_SHA256)=(\S+)", text, re.M))
    return text, env


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _atomic_write_text(path, text, *, preserve_mode=False):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    mode = None
    if preserve_mode and p.exists():
        mode = p.stat().st_mode & 0o7777
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def chunk_hashes(path, size):
    out = []
    with open(path, "rb") as f:
        for off in range(0, size, install.CHUNK):
            expected_len = min(install.CHUNK, size - off)
            data = f.read(expected_len)
            if len(data) != expected_len:
                raise ValueError(
                    f"truncated image {path} at offset {off}: got {len(data)} bytes != expected {expected_len}"
                )
            out.append(hashlib.sha256(data).hexdigest())
    return out


def run(cmd, **kw):
    log("$ " + " ".join(str(c) for c in cmd))
    subprocess.run(cmd, check=True, **kw)


MACHO64_MAGIC = 0xFEEDFACF
CPU_TYPE_ARM64 = 0x0100000C
MH_EXECUTE = 2
MH_DYLIB = 6
MH_BUNDLE = 8
LC_LOAD_DYLIB = 0xC
LC_ID_DYLIB = 0xD
LC_LOAD_WEAK_DYLIB = 0x80000018
LC_REEXPORT_DYLIB = 0x8000001F
LC_LAZY_LOAD_DYLIB = 0x20
LC_CODE_SIGNATURE = 0x1D
CSMAGIC_EMBEDDED_SIGNATURE = 0xFADE0CC0
CSMAGIC_CODEDIRECTORY = 0xFADE0C02
CSMAGIC_EMBEDDED_ENTITLEMENTS = 0xFADE7171
CSMAGIC_EMBEDDED_DER_ENTITLEMENTS = 0xFADE7172
CSSLOT_CODEDIRECTORY = 0
CSSLOT_ENTITLEMENTS = 5
CSSLOT_DER_ENTITLEMENTS = 7
ALLOWED_SYSTEM_DEP_PREFIXES = ("/System/Library/", "/usr/lib/")
INIT_REQUIRED_ENTITLEMENTS = {
    "com.apple.private.bindfs-allow": True,
}


def _parse_der_entitlement_booleans(der_bytes):
    """Best-effort pure-Python ASN.1 DER scan for UTF8String key -> BOOLEAN pairs."""
    out = {}
    if not der_bytes:
        return out
    i = 0
    n = len(der_bytes)
    while i + 2 < n:
        if der_bytes[i] == 0x0C:
            klen = der_bytes[i + 1]
            if klen < 0x80 and i + 2 + klen + 3 <= n:
                key_raw = der_bytes[i + 2 : i + 2 + klen]
                val_off = i + 2 + klen
                if der_bytes[val_off] == 0x01 and der_bytes[val_off + 1] == 0x01:
                    try:
                        key = key_raw.decode("utf-8")
                    except UnicodeDecodeError:
                        key = ""
                    if key:
                        out[key] = der_bytes[val_off + 2] != 0x00
                        i = val_off + 3
                        continue
        i += 1
    return out


def inspect_macho64_metadata(path):
    """Pure-Python inspection of arm64 Mach-O filetype, install_name, dylib deps, 4K CodeDirectory, and embedded entitlements."""
    p = Path(path)
    data = p.read_bytes()
    if len(data) < 32:
        raise ValueError(f"truncated Mach-O header ({len(data)} bytes)")
    magic, cputype, _cpusub, filetype, ncmds, sizeofcmds, _flags, _res = struct.unpack_from("<IIIIIIII", data, 0)
    if magic != MACHO64_MAGIC:
        raise ValueError(f"not 64-bit little-endian Mach-O (magic=0x{magic:08x})")
    if 32 + sizeofcmds > len(data):
        raise ValueError("Mach-O load commands exceed file size")
    off = 32
    end = 32 + sizeofcmds
    install_name = None
    deps = []
    cs_off = cs_size = None
    for _ in range(ncmds):
        if off + 8 > end:
            raise ValueError("truncated Mach-O load command")
        cmd, cmdsize = struct.unpack_from("<II", data, off)
        if cmdsize < 8 or off + cmdsize > end:
            raise ValueError(f"invalid Mach-O load command size {cmdsize}")
        if cmd in (LC_ID_DYLIB, LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_LAZY_LOAD_DYLIB):
            if cmdsize < 24:
                raise ValueError("truncated dylib load command")
            str_off = struct.unpack_from("<I", data, off + 8)[0]
            if str_off >= cmdsize:
                raise ValueError("dylib name offset out of range")
            raw_name = data[off + str_off : off + cmdsize].split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            if cmd == LC_ID_DYLIB:
                install_name = raw_name
            else:
                deps.append(raw_name)
        elif cmd == LC_CODE_SIGNATURE:
            if cmdsize < 16:
                raise ValueError("truncated LC_CODE_SIGNATURE")
            cs_off, cs_size = struct.unpack_from("<II", data, off + 8)
        off += cmdsize

    page_size = None
    cd_flags = None
    has_entitlements_blob = False
    has_der_entitlements_blob = False
    entitlements = {}
    entitlements_parse_error = None
    if cs_off is not None and cs_size is not None and cs_off + 12 <= len(data):
        sb_magic, _sb_len, sb_count = struct.unpack_from(">III", data, cs_off)
        if sb_magic == CSMAGIC_EMBEDDED_SIGNATURE and cs_off + 12 + sb_count * 8 <= len(data):
            der_entitlements = {}
            for i in range(sb_count):
                slot_type, blob_off = struct.unpack_from(">II", data, cs_off + 12 + i * 8)
                bo = cs_off + blob_off
                if slot_type == CSSLOT_CODEDIRECTORY and page_size is None:
                    if bo + 40 <= len(data):
                        cd_magic, _cd_len, _cd_ver, cd_flags, *_rest, page_log2 = struct.unpack_from(
                            ">IIIIIIIIIBBBB", data, bo
                        )
                        if cd_magic == CSMAGIC_CODEDIRECTORY:
                            page_size = 1 << page_log2
                elif slot_type == CSSLOT_ENTITLEMENTS:
                    if bo + 8 <= len(data):
                        ent_magic, ent_len = struct.unpack_from(">II", data, bo)
                        if ent_magic == CSMAGIC_EMBEDDED_ENTITLEMENTS and ent_len >= 8 and bo + ent_len <= len(data):
                            has_entitlements_blob = True
                            raw_xml = data[bo + 8 : bo + ent_len]
                            try:
                                parsed = plistlib.loads(raw_xml)
                                if isinstance(parsed, dict):
                                    entitlements = parsed
                                else:
                                    entitlements_parse_error = "entitlements_plist_not_dict"
                            except Exception as exc:
                                entitlements_parse_error = f"entitlements_plist_invalid:{exc}"
                elif slot_type == CSSLOT_DER_ENTITLEMENTS:
                    if bo + 8 <= len(data):
                        der_magic, der_len = struct.unpack_from(">II", data, bo)
                        if der_magic == CSMAGIC_EMBEDDED_DER_ENTITLEMENTS and der_len >= 8 and bo + der_len <= len(data):
                            has_der_entitlements_blob = True
                            der_entitlements = _parse_der_entitlement_booleans(data[bo + 8 : bo + der_len])
            if not has_entitlements_blob and der_entitlements:
                entitlements = der_entitlements

    return {
        "cputype": cputype,
        "arch": "arm64" if cputype == CPU_TYPE_ARM64 else f"0x{cputype:x}",
        "filetype": filetype,
        "install_name": install_name,
        "deps": deps,
        "has_code_signature": cs_off is not None,
        "page_size": page_size,
        "cd_flags": cd_flags,
        "has_entitlements_blob": has_entitlements_blob,
        "has_der_entitlements_blob": has_der_entitlements_blob,
        "entitlements": entitlements,
        "entitlements_parse_error": entitlements_parse_error,
    }


def parse_otool_deps(otool_stdout):
    """Extract dylib paths from `otool -L` output (skipping the header line)."""
    deps = []
    lines = otool_stdout.splitlines()
    for ln in lines[1:]:
        s = ln.strip()
        if not s:
            continue
        dep = s.split(" (", 1)[0].strip()
        if dep:
            deps.append(dep)
    return deps


def find_disallowed_deps(deps, *, self_install_name=None):
    bad = []
    for dep in deps:
        if self_install_name and dep == self_install_name:
            continue
        if any(dep.startswith(pfx) for pfx in ALLOWED_SYSTEM_DEP_PREFIXES):
            continue
        bad.append(dep)
    return bad


def _validate_macho_binary(path, *, expected_filetype, expected_install_name=None, allow_static=False):
    p = Path(path)
    errors = []
    info = {
        "ok": False,
        "path": str(p),
        "errors": errors,
    }
    if not p.is_file():
        errors.append("missing_file")
        return info
    info["bytes"] = p.stat().st_size
    info["sha256"] = sha_file(p)
    try:
        meta = inspect_macho64_metadata(p)
    except (OSError, ValueError) as exc:
        errors.append(f"invalid_macho:{exc}")
        return info
    info.update(meta)
    if meta["cputype"] != CPU_TYPE_ARM64:
        errors.append(f"unexpected_arch:{meta['arch']}")
    if meta["filetype"] != expected_filetype:
        errors.append(f"unexpected_filetype:{meta['filetype']}!=expected:{expected_filetype}")
    if expected_install_name is not None and meta["install_name"] != expected_install_name:
        errors.append(f"unexpected_install_name:{meta['install_name']}!=expected:{expected_install_name}")
    if not meta["has_code_signature"]:
        errors.append("missing_code_signature")
    elif meta["page_size"] != 4096:
        errors.append(f"codesign_pagesize_not_4096:{meta['page_size']}")

    all_deps = list(meta["deps"])
    if shutil.which("otool"):
        ot = subprocess.run(["otool", "-L", str(p)], capture_output=True, text=True, timeout=15, check=False)
        info["otool_ok"] = ot.returncode == 0
        if ot.returncode != 0:
            errors.append(f"otool_failed:{ot.stderr.strip()[:120]}")
        else:
            ot_deps = parse_otool_deps(ot.stdout)
            info["otool_deps"] = ot_deps
            for d in ot_deps:
                if d not in all_deps:
                    all_deps.append(d)
    bad_deps = find_disallowed_deps(all_deps, self_install_name=expected_install_name)
    if bad_deps:
        errors.append("disallowed_deps:" + ",".join(bad_deps))
    if not allow_static and expected_filetype == MH_EXECUTE and len(all_deps) == 0:
        errors.append("unexpected_static_executable_zero_deps")

    if shutil.which("codesign"):
        cs = subprocess.run(["codesign", "-vv", str(p)], capture_output=True, text=True, timeout=15, check=False)
        info["codesign_ok"] = cs.returncode == 0
        if cs.returncode != 0:
            errors.append(f"codesign_invalid:{cs.stderr.strip()[:120]}")

    info["ok"] = len(errors) == 0
    return info


def validate_ui_dylib(path):
    return _validate_macho_binary(
        path,
        expected_filetype=MH_DYLIB,
        expected_install_name="/pong/libpong-ui18.dylib",
    )


def validate_bt_dylib(path):
    return _validate_macho_binary(
        path,
        expected_filetype=MH_DYLIB,
        expected_install_name="/pong/bt.dylib",
    )


def _read_codesign_entitlements(path):
    """Query macOS `codesign -d --entitlements - --xml` (fallback `:-`) for embedded entitlements dict."""
    if not shutil.which("codesign"):
        return {"available": False, "ok": True, "entitlements": None, "error": None}
    cs = subprocess.run(
        ["codesign", "-d", "--entitlements", "-", "--xml", str(path)],
        capture_output=True,
        timeout=15,
        check=False,
    )
    raw = cs.stdout or b""
    if cs.returncode != 0 and b"unrecognized" in (cs.stderr or b"").lower():
        cs = subprocess.run(
            ["codesign", "-d", "--entitlements", ":-", str(path)],
            capture_output=True,
            timeout=15,
            check=False,
        )
        raw = cs.stdout or b""
    if cs.returncode != 0:
        err = (cs.stderr or b"").decode("utf-8", errors="replace").strip()[:120]
        return {"available": True, "ok": False, "entitlements": None, "error": f"codesign_entitlements_failed:{err}"}
    # Strip optional 8-byte embedded entitlement blob header (0xFADE7171 + len) if returned by legacy `:-`
    if len(raw) >= 8 and struct.unpack_from(">I", raw, 0)[0] == CSMAGIC_EMBEDDED_ENTITLEMENTS:
        raw = raw[8:]
    if not raw.strip():
        return {"available": True, "ok": True, "entitlements": {}, "error": None}
    try:
        parsed = plistlib.loads(raw)
    except Exception as exc:
        return {"available": True, "ok": False, "entitlements": None, "error": f"codesign_entitlements_parse_failed:{exc}"}
    if not isinstance(parsed, dict):
        return {"available": True, "ok": False, "entitlements": None, "error": "codesign_entitlements_not_dict"}
    return {"available": True, "ok": True, "entitlements": parsed, "error": None}


def validate_init_binary(path):
    info = _validate_macho_binary(
        path,
        expected_filetype=MH_EXECUTE,
        expected_install_name=None,
        allow_static=True,
    )
    errors = info["errors"]
    if info.get("deps") or info.get("otool_deps"):
        errors.append("init_must_be_static_freestanding")

    # Phase 93 hard gate: `/pong/init` MUST carry `com.apple.private.bindfs-allow = true`
    # (without it, `mount("bindfs", "/System/Library/Audio/Plug-Ins/HAL", ...)` fails with
    # `result=-1 errno=1 (EPERM)` and `ZizhanAudio.driver` never loads).
    if Path(path).is_file() and not any(e.startswith("invalid_macho:") for e in errors):
        embedded_ent = info.get("entitlements") if isinstance(info.get("entitlements"), dict) else {}
        if info.get("entitlements_parse_error"):
            errors.append(str(info["entitlements_parse_error"]))
        cs_ent = _read_codesign_entitlements(path)
        info["codesign_entitlements_checked"] = cs_ent["available"]
        if cs_ent["available"] and not cs_ent["ok"] and cs_ent["error"]:
            errors.append(cs_ent["error"])
        cs_dict = cs_ent["entitlements"] if isinstance(cs_ent["entitlements"], dict) else None
        if cs_dict is not None:
            info["codesign_entitlements"] = cs_dict

        for key, want_val in INIT_REQUIRED_ENTITLEMENTS.items():
            emb_val = embedded_ent.get(key)
            emb_ok = emb_val is want_val
            cs_ok = (cs_dict is None) or (cs_dict.get(key) is want_val)
            if not emb_ok:
                if key not in embedded_ent:
                    errors.append(f"missing_required_entitlement:{key}")
                else:
                    errors.append(f"invalid_required_entitlement:{key}={emb_val!r}")
            elif not cs_ok:
                errors.append(f"codesign_missing_required_entitlement:{key}")
        info["bindfs_allow"] = (
            embedded_ent.get("com.apple.private.bindfs-allow") is True
            and (cs_dict is None or cs_dict.get("com.apple.private.bindfs-allow") is True)
        )
    else:
        info["bindfs_allow"] = False

    info["ok"] = len(errors) == 0
    return info


def validate_wifi_service_binary(path):
    return _validate_macho_binary(
        path,
        expected_filetype=MH_EXECUTE,
        expected_install_name=None,
        allow_static=False,
    )


def validate_sleepserver_binary(path):
    return _validate_macho_binary(
        path,
        expected_filetype=MH_EXECUTE,
        expected_install_name=None,
        allow_static=False,
    )


def validate_audio_hal_bundle(path):
    bundle = Path(path)
    errors = []
    info = {
        "ok": False,
        "path": str(bundle),
        "errors": errors,
    }
    if not bundle.is_dir():
        errors.append("missing_bundle_dir")
        return info
    plist_path = bundle / "Info.plist"
    if not plist_path.is_file():
        errors.append("missing_info_plist")
        return info
    if shutil.which("plutil"):
        pl = subprocess.run(["plutil", "-lint", str(plist_path)], capture_output=True, text=True, timeout=15, check=False)
        info["plutil_ok"] = pl.returncode == 0
        if pl.returncode != 0:
            errors.append(f"plutil_lint_failed:{(pl.stdout + pl.stderr).strip()[:120]}")
    try:
        plist = plistlib.loads(plist_path.read_bytes())
    except Exception as exc:
        errors.append(f"plist_parse_failed:{exc}")
        return info
    if not isinstance(plist, dict):
        errors.append("plist_not_dict")
        return info

    exe_name = str(plist.get("CFBundleExecutable") or "")
    bundle_id = str(plist.get("CFBundleIdentifier") or "")
    pkg_type = str(plist.get("CFBundlePackageType") or "")
    user_clients = plist.get("AudioServerPlugIn_IOKitUserClients")
    info["bundle_id"] = bundle_id
    info["executable"] = exe_name
    info["package_type"] = pkg_type
    if exe_name != "ZizhanAudio":
        errors.append(f"unexpected_CFBundleExecutable:{exe_name}")
    if bundle_id != "org.unixnu.zizhan.audio":
        errors.append(f"unexpected_CFBundleIdentifier:{bundle_id}")
    if pkg_type != "BNDL":
        errors.append(f"unexpected_CFBundlePackageType:{pkg_type}")
    if not isinstance(user_clients, list) or "ZizhanAudioUserClient" not in user_clients:
        errors.append("missing_AudioServerPlugIn_IOKitUserClients:ZizhanAudioUserClient")

    exe_path = bundle / (exe_name or "ZizhanAudio")
    exe_check = _validate_macho_binary(exe_path, expected_filetype=MH_BUNDLE, expected_install_name=None)
    info["executable_check"] = exe_check
    if "sha256" in exe_check:
        info["sha256"] = exe_check["sha256"]
    if "bytes" in exe_check:
        info["bytes"] = exe_check["bytes"]
    if "page_size" in exe_check:
        info["page_size"] = exe_check["page_size"]
    if not exe_check["ok"]:
        errors.extend(f"exe:{e}" for e in exe_check["errors"])

    if shutil.which("codesign"):
        cs = subprocess.run(["codesign", "-vv", str(bundle)], capture_output=True, text=True, timeout=15, check=False)
        info["bundle_codesign_ok"] = cs.returncode == 0
        if cs.returncode != 0:
            errors.append(f"bundle_codesign_invalid:{cs.stderr.strip()[:120]}")

    info["ok"] = len(errors) == 0
    return info


def build_ui(out):
    cmd = json.loads((TRIALS / "prepared/ui-compile-command.json").read_text())
    dev = subprocess.check_output(["xcode-select", "-p"], text=True).strip()
    sdks = sorted(Path(dev, "Platforms/iPhoneOS.platform/Developer/SDKs").glob("iPhoneOS[0-9]*.sdk"))
    src_userland = str(SCRIPT_REPO / "userland") + "/"
    fixed = []
    for x in cmd:
        x = re.sub(r"/Applications/Xcode[^/]*\.app/Contents/Developer", dev, x)
        if x.endswith(".sdk") and not Path(x).exists() and sdks:
            x = str(sdks[-1])
        m = re.search(r"/userland/([^/]+\.c)$", x)
        if m and (SCRIPT_REPO / "userland" / m.group(1)).is_file():
            x = src_userland + m.group(1)
        fixed.append(x)
    fixed[fixed.index("-o") + 1] = str(out)
    run(fixed, env=dict(os.environ, DEVELOPER_DIR=dev))
    run(["codesign", "--force", "--sign", "-", "--pagesize", "4096", str(out)])
    chk = validate_ui_dylib(out)
    if not chk["ok"]:
        sys.exit(f"rebuilt libpong-ui18.dylib failed validation: {chk['errors']}")


def rewrite_init_compile_cmd(cmd, *, script_repo, dev, sdks, extra_procs, out):
    """Rewrite prepared/compile-command.json so --init builds from SCRIPT_REPO with current PONG_UI_EXTRA_PROCESSES."""
    src_userland = str(Path(script_repo) / "userland") + "/"
    fixed = []
    for x in cmd:
        x = re.sub(r"/Applications/Xcode[^/]*\.app/Contents/Developer", dev, x)
        if x.endswith(".sdk") and not Path(x).exists() and sdks:
            x = str(sdks[-1])
        if x.startswith("-DPONG_UI_EXTRA_PROCESSES="):
            x = f'-DPONG_UI_EXTRA_PROCESSES=" {extra_procs}"'
        elif x.startswith("-I") and "/userland/" in x:
            rel = x.split("/userland/", 1)[1]
            cand = Path(script_repo) / "userland" / rel
            if cand.exists():
                x = "-I" + str(cand)
        elif "/userland/" in x and not x.startswith("-"):
            rel = x.split("/userland/", 1)[1]
            cand = Path(script_repo) / "userland" / rel
            if cand.is_file():
                x = src_userland + rel
        fixed.append(x)
    fixed[fixed.index("-o") + 1] = str(out)
    return fixed


def _verify_init_entitlements_plist(ent_path):
    """Verify userland/init-entitlements.plist exists and grants every INIT_REQUIRED_ENTITLEMENTS entry."""
    p = Path(ent_path)
    if not p.is_file():
        raise ValueError(f"missing {p}")
    try:
        parsed = plistlib.loads(p.read_bytes())
    except Exception as exc:
        raise ValueError(f"invalid entitlements plist {p}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"entitlements plist {p} root must be a dict")
    for key, want_val in INIT_REQUIRED_ENTITLEMENTS.items():
        if parsed.get(key) is not want_val:
            raise ValueError(f"entitlements plist {p} missing required {key}={want_val!r}")
    return parsed


def build_init(out):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = json.loads((TRIALS / "prepared/compile-command.json").read_text())
    dev = subprocess.check_output(["xcode-select", "-p"], text=True).strip()
    sdks = sorted(Path(dev, "Platforms/iPhoneOS.platform/Developer/SDKs").glob("iPhoneOS[0-9]*.sdk"))
    extra = re.search(r"-DPONG_UI_EXTRA_PROCESSES=\" ([^\"]*)\"", (SCRIPT_REPO / "userland/build-ipados18.py").read_text())
    if not extra:
        sys.exit("build-ipados18.py has no PONG_UI_EXTRA_PROCESSES")
    ent = SCRIPT_REPO / "userland/init-entitlements.plist"
    try:
        _verify_init_entitlements_plist(ent)
    except ValueError as exc:
        sys.exit(str(exc))
    fixed = rewrite_init_compile_cmd(
        cmd,
        script_repo=SCRIPT_REPO,
        dev=dev,
        sdks=sdks,
        extra_procs=extra.group(1),
        out=out,
    )
    run(fixed, env=dict(os.environ, DEVELOPER_DIR=dev))
    run(["codesign", "--force", "--sign", "-", "--pagesize", "4096", "--entitlements", str(ent), str(out)])
    os.chmod(out, 0o755)
    chk = validate_init_binary(out)
    if not chk["ok"]:
        sys.exit(f"rebuilt init failed validation: {chk['errors']}")
    return chk


ACTIVE_DEVICE_WRITERS = (
    "cycle.sh ",
    "cycle-resume.sh ",
    "when-back.sh ",
    "fastboot-boot.sh ",
    "install_pinned.py --",
    "app01-cycle-v2.py",
    "post-replug-orchestrator.py",
    "run-wave-",
    "run-soak60.py",
    "usb-attach.py",
)


def check_guard_state(ps_text, battery_tenths=None, allow_hot=False):
    if any(m in ps_text for m in ACTIVE_DEVICE_WRITERS):
        raise ValueError("a device round or writer is running")
    if not allow_hot:
        verify_battery_temp_tenths(battery_tenths)


# Host Task #44: the pre-flight guard talks to adb before any write; a wedged adb daemon or an offline device
# must stop the unattended round with a message, not hang it forever.
GUARD_ADB_TIMEOUT_S = 90.0
GUARD_LOCAL_TIMEOUT_S = 30.0
REBOOT_SCRIPT_TIMEOUT_S = 300.0
WAIT_ANDROID_OUTER_TIMEOUT_S = 240.0   # wait-android.py itself is told --timeout 120


def guard():
    try:
        visible = subprocess.run(
            ["bash", str(REPO / "tools/zizhan/mac/adb-visible.sh")],
            env=dict(os.environ, ZIZHAN_SRC=str(ROOT)),
            timeout=GUARD_ADB_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        sys.exit(f"adb-visible.sh timed out after {GUARD_ADB_TIMEOUT_S:g}s; adb is wedged")
    if visible.returncode:
        sys.exit("Android adb device required")
    try:
        ps = subprocess.check_output(["ps", "-axo", "command"], text=True, timeout=GUARD_LOCAL_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"cannot list processes for the device-writer guard ({type(exc).__name__})")
    adb_bin = os.environ.get("ADB_BIN", "adb")
    try:
        batt = subprocess.run(
            [adb_bin, "shell", "dumpsys", "battery"], capture_output=True, text=True, check=False, timeout=GUARD_ADB_TIMEOUT_S
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"battery query failed ({type(exc).__name__}); adb must answer before an OS trial write")
    m = re.search(r"(?m)^\s*temperature:\s*(-?[0-9]+)", batt.stdout or "")
    temp_str = m.group(1) if m else None
    try:
        check_guard_state(ps, temp_str, allow_hot=(os.environ.get("ZIZHAN_ALLOW_HOT_START") == "1"))
    except ValueError as exc:
        sys.exit(str(exc))


def edit_image(image, snippet, ui=None, init=None, audio_hal=None, bt_dylib=None, wifi_service=None, sleepserver=None):
    mount = Path(subprocess.check_output(["mktemp", "-d", str(image.parent / "os-mount.XXXXXX")], text=True).strip())
    dev = None
    try:
        out = subprocess.check_output(["sudo", "-n", "hdiutil", "attach", "-readwrite", "-nobrowse", "-noverify", "-owners", "on",
                                       "-mountpoint", str(mount), str(image)], text=True, stderr=subprocess.DEVNULL)
        dev = next((line.split()[0] for line in out.splitlines() if str(mount) in line), None)
        if not dev or not (mount / "System/Library").is_dir():
            sys.exit("mount failed")
        if ui:
            target = mount / "pong/libpong-ui18.dylib"
            if not target.is_file():
                sys.exit("image has no /pong/libpong-ui18.dylib")
            run(["sudo", "-n", "cp", str(ui), str(target)])
            run(["sudo", "-n", "chown", "0:0", str(target)])
            run(["sudo", "-n", "chmod", "755", str(target)])
        if audio_hal:
            hal_dir = mount / "pong/audio-hal18"
            if not hal_dir.is_dir():
                sys.exit("image has no /pong/audio-hal18")
            dst = hal_dir / "ZizhanAudio.driver"
            run(["sudo", "-n", "rm", "-rf", str(dst)])
            run(["sudo", "-n", "cp", "-R", str(audio_hal), str(dst)])
            run(["sudo", "-n", "chown", "-R", "0:0", str(dst)])
            run(["sudo", "-n", "chmod", "755", str(dst), str(dst / "ZizhanAudio")])
            run(["sudo", "-n", "chmod", "644", str(dst / "Info.plist")])
            cs_dir = dst / "_CodeSignature"
            if cs_dir.is_dir():
                run(["sudo", "-n", "chmod", "755", str(cs_dir)])
                cs_res = cs_dir / "CodeResources"
                if cs_res.is_file():
                    run(["sudo", "-n", "chmod", "644", str(cs_res)])
        if bt_dylib:
            pong_dir = mount / "pong"
            if not pong_dir.is_dir():
                sys.exit("image has no /pong")
            target = pong_dir / "bt.dylib"
            run(["sudo", "-n", "cp", str(bt_dylib), str(target)])
            run(["sudo", "-n", "chown", "0:0", str(target)])
            run(["sudo", "-n", "chmod", "755", str(target)])
        if wifi_service:
            target = mount / "pong/wifi-service18"
            if not target.is_file():
                sys.exit("image has no /pong/wifi-service18")
            run(["sudo", "-n", "cp", str(wifi_service), str(target)])
            run(["sudo", "-n", "chown", "0:0", str(target)])
            run(["sudo", "-n", "chmod", "755", str(target)])
        if sleepserver:
            pong_dir = mount / "pong"
            if not pong_dir.is_dir():
                sys.exit("image has no /pong")
            target = pong_dir / "sleepserver"
            run(["sudo", "-n", "cp", str(sleepserver), str(target)])
            run(["sudo", "-n", "chown", "0:0", str(target)])
            run(["sudo", "-n", "chmod", "755", str(target)])
        if init:
            chk_init = validate_init_binary(init)
            if not chk_init["ok"]:
                sys.exit(f"refusing to stage invalid init into OS image: {chk_init['errors']}")
            for rel in ("sbin/launchd", "pong/init"):
                target = mount / rel
                if not target.is_file():
                    sys.exit(f"image has no /{rel}")
                run(["sudo", "-n", "cp", str(init), str(target)])   # cp onto the existing file keeps its owner and mode
                run(["sudo", "-n", "chown", "0:0", str(target)])
                run(["sudo", "-n", "chmod", "755", str(target)])
        if snippet:
            run(["sudo", "-n", "env", f"M={mount}", *[f"{k}={v}" for k, v in os.environ.items() if k.startswith("BT_") or k.startswith("SNIPPET_")],
                 "bash", str(snippet)])
    finally:
        if dev:
            det = subprocess.run(["sudo", "-n", "hdiutil", "detach", dev], check=False, stdout=subprocess.DEVNULL)
            if det.returncode != 0:
                subprocess.run(["sudo", "-n", "hdiutil", "detach", "-force", dev], check=False, stdout=subprocess.DEVNULL)
        try:
            if mount.is_dir():
                mount.rmdir()
        except OSError:
            pass


PROTECTED_ROLLBACK_ROOTS = ("/data/hackios/root.img",)
PROTECTED_ROLLBACK_LBA4K = 113987584


def validate_target_root_file(state_obj, layout_obj=None):
    """DU-757: Refuse writing into the sealed 19.4 GiB rollback root (/data/hackios/root.img) or mismatched LBA."""
    if not isinstance(state_obj, dict):
        raise ValueError("resume-install.json must be a JSON object")
    target = str(state_obj.get("file") or "").strip()
    if not target:
        raise ValueError("resume-install.json missing explicit 'file' target (refusing implicit fallback to root.img)")
    norm = os.path.normpath(target)
    if norm in PROTECTED_ROLLBACK_ROOTS or norm.endswith("/root.img"):
        raise ValueError(f"refused writing protected rollback root image: {target}")
    base_bytes = state_obj.get("base")
    if isinstance(base_bytes, int) and not isinstance(base_bytes, bool):
        if base_bytes == PROTECTED_ROLLBACK_LBA4K * 4096:
            raise ValueError(f"refused writing protected rollback root base={base_bytes} (LBA4K={PROTECTED_ROLLBACK_LBA4K})")
    if isinstance(layout_obj, dict):
        lba = layout_obj.get("pong_shngroot_4k") or layout_obj.get("root_lba_4k")
        if lba is not None and int(lba) == PROTECTED_ROLLBACK_LBA4K:
            raise ValueError(f"refused writing protected rollback root LBA4K={lba}")
    return norm


def prepare_reinstall_state(
    target_state,
    target_os_hashes,
    *,
    active_trial,
    target_trial,
    active_os_hashes=None,
    force_full=False,
):
    """Prepare resume-install.json for --reinstall so rolling back to an older trial never skips modified OS chunks."""
    if not isinstance(target_state, dict) or not isinstance(target_state.get("done"), dict):
        raise ValueError("resume-install.json missing 'done' mapping")
    next_state = dict(target_state)
    base_done = {k: v for k, v in target_state["done"].items() if not k.startswith("OS:")}
    if force_full:
        next_done = base_done
    elif active_trial and active_trial != target_trial:
        next_done = dict(base_done)
        if active_os_hashes is not None and len(active_os_hashes) == len(target_os_hashes):
            for i, (cur_h, want_h) in enumerate(zip(active_os_hashes, target_os_hashes)):
                if cur_h == want_h:
                    next_done[f"OS:{i * install.CHUNK}"] = want_h
    else:
        next_done = dict(target_state["done"])
    next_state["done"] = next_done
    next_state["manifest"] = False
    return next_state


def install_and_verify(trial, plan, ui_sha, helper_sha):
    layout = trial / "ufs-layout.json"
    layout_obj = json.loads(layout.read_text()) if layout.is_file() else None
    state_before = json.loads((trial / "resume-install.json").read_text())
    target_file = validate_target_root_file(state_before, layout_obj)
    file_args = ["--file", target_file]
    run([sys.executable, str(REPO / "tools/zizhan/mac/install_pinned.py"), "--layout", str(layout),
         "--state", str(trial / "resume-install.json"), *file_args, "--resume", "--only", "OS"], cwd=ROOT)
    state = json.loads((trial / "resume-install.json").read_text())
    state["manifest"] = True
    _atomic_write_text(trial / "resume-install.json", json.dumps(state, indent=1))
    out = TRIALS / f"{trial.name}.preflight.json"
    if out.exists():
        out.unlink()
    env = dict(os.environ, ZIZHAN_SRC=str(ROOT))
    run([sys.executable, str(REPO / "tools/zizhan/mac/app-preflight.py"), "--trial", trial.name,
         "--backup", str(ROOT.parent / "backup/2026-10-28-V14.0.15.0"), "--expected-ui", ui_sha, "--expected-helper", helper_sha,
         "--out", str(out)], env=env, cwd=ROOT)
    plan.update(installed=True)
    _atomic_write_text(trial / "prepared-only.json", json.dumps(plan, indent=2) + "\n")
    log(f"PASS: {trial.name} installed and read back")


def activate(name):
    text, env = template_env()
    ui = sha_file(TRIALS / name / "libpong-ui.dylib")
    helper = sha_file(TRIALS / name / "wifi-service18")
    text, n_trial = re.subn(r"^export NIGHT_OS_TRIAL=\S+", f"export NIGHT_OS_TRIAL={name}", text, flags=re.M)
    text, n_ui = re.subn(r"^export APP01_EXPECTED_UI_SHA256=\S+", f"export APP01_EXPECTED_UI_SHA256={ui}", text, flags=re.M)
    text, n_helper = re.subn(r"^export APP01_EXPECTED_HELPER_SHA256=\S+", f"export APP01_EXPECTED_HELPER_SHA256={helper}", text, flags=re.M)
    if n_trial != 1 or n_ui != 1 or n_helper != 1:
        raise ValueError(
            f"run-daily-10.sh missing expected export lines (trial={n_trial}, ui={n_ui}, helper={n_helper})"
        )
    _atomic_write_text(RUN_TEMPLATE, text, preserve_mode=True)
    log(f"run-daily-10.sh: NIGHT_OS_TRIAL={name} (was {env.get('NIGHT_OS_TRIAL')}), UI {ui[:12]}, helper {helper[:12]}")


SEALED_ANCHOR_RELS = (
    "UniXNU-zizhan",
    "uefi-zizhan",
    "out/video-8",
    "work/m3-standalone-1129",
    "work/userland-22H374/prepared",
)


def check_sealed_anchors(src_root):
    """DU-721: Verify all local sealed anchor directories remain intact before/after an OS trial edit."""
    root = Path(src_root)
    missing = [rel for rel in SEALED_ANCHOR_RELS if not (root / rel).exists()]
    return {
        "ok": len(missing) == 0,
        "checked": len(SEALED_ANCHOR_RELS),
        "missing": missing,
    }


def summarize_os_trial_delta(
    old_os, new_os, old_ui, new_ui, new_init="", audio_hal_sha="", bt_dylib_sha="",
    wifi_service_sha="", sleepserver_sha="",
):
    """DU-721/Phase 62: Format a concise SHA-256 delta summary for OS, UI, init, audio HAL, bt.dylib, wifi-service18, sleepserver."""
    parts = [
        f"OS {str(old_os)[:12]}->{str(new_os)[:12]}",
        f"UI {str(old_ui)[:12]}->{str(new_ui)[:12]}" + (" (unchanged)" if old_ui == new_ui else ""),
    ]
    if new_init:
        parts.append(f"init {str(new_init)[:12]}")
    if audio_hal_sha:
        parts.append(f"audio_hal {str(audio_hal_sha)[:12]}")
    if bt_dylib_sha:
        parts.append(f"bt_dylib {str(bt_dylib_sha)[:12]}")
    if wifi_service_sha:
        parts.append(f"wifi_service {str(wifi_service_sha)[:12]}")
    if sleepserver_sha:
        parts.append(f"sleepserver {str(sleepserver_sha)[:12]}")
    return ", ".join(parts)


def validate_staged_userland_inputs(
    *, ui_prebuilt=None, audio_hal=None, bt_dylib=None, init_prebuilt=None, wifi_service=None, sleepserver=None,
):
    """Validate any prebuilt userland artifacts offline before touching any image or device."""
    checks = {}
    errors = []
    if ui_prebuilt is not None:
        chk = validate_ui_dylib(ui_prebuilt)
        checks["ui_prebuilt"] = chk
        if not chk["ok"]:
            errors.extend(f"ui_prebuilt:{e}" for e in chk["errors"])
    if audio_hal is not None:
        chk = validate_audio_hal_bundle(audio_hal)
        checks["audio_hal"] = chk
        if not chk["ok"]:
            errors.extend(f"audio_hal:{e}" for e in chk["errors"])
    if bt_dylib is not None:
        chk = validate_bt_dylib(bt_dylib)
        checks["bt_dylib"] = chk
        if not chk["ok"]:
            errors.extend(f"bt_dylib:{e}" for e in chk["errors"])
    if init_prebuilt is not None:
        chk = validate_init_binary(init_prebuilt)
        checks["init_prebuilt"] = chk
        if not chk["ok"]:
            errors.extend(f"init_prebuilt:{e}" for e in chk["errors"])
    if wifi_service is not None:
        chk = validate_wifi_service_binary(wifi_service)
        checks["wifi_service"] = chk
        if not chk["ok"]:
            errors.extend(f"wifi_service:{e}" for e in chk["errors"])
    if sleepserver is not None:
        chk = validate_sleepserver_binary(sleepserver)
        checks["sleepserver"] = chk
        if not chk["ok"]:
            errors.extend(f"sleepserver:{e}" for e in chk["errors"])
    return {"ok": len(errors) == 0, "errors": errors, "checks": checks}


def reboot_android_for_clean_usb_cooldown(lan_rescue_script=None, wait_android_script=None, wait_fresh=False):
    """DU-438/DU-537: Trigger a clean Android reboot via lan-rescue.py after heavy ADB OS-trial writes
    so the next >=40m quiet cooldown runs in a zero-heavy-ADB Android session (writes
    work/.zizhan-last-android-reboot marker). When wait_fresh=True, also wait via wait-android.py
    --max-uptime 60 so callers never falsely match the pre-reboot Android session."""
    here = Path(__file__).resolve().parent
    script = Path(lan_rescue_script) if lan_rescue_script else (here / "lan-rescue.py")
    if not script.is_file():
        log(f"WARN: lan-rescue script missing ({script}); skipping post-install Android reboot")
        return 1
    log("triggering clean Android reboot via lan-rescue.py to clear same-boot heavy-ADB USB latch")
    try:
        res = subprocess.run([sys.executable, str(script), "reboot"], check=False, timeout=REBOOT_SCRIPT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        log(f"WARN: lan-rescue reboot did not finish within {REBOOT_SCRIPT_TIMEOUT_S:g}s")
        return 124
    rc = int(res.returncode)
    if rc == 0 and wait_fresh:
        wait_script = Path(wait_android_script) if wait_android_script else (here / "wait-android.py")
        if wait_script.is_file():
            log("waiting for fresh post-reboot Android session (--max-uptime 60)")
            try:
                wres = subprocess.run(
                    [sys.executable, str(wait_script), "--timeout", "120", "--max-uptime", "60"],
                    check=False,
                    timeout=WAIT_ANDROID_OUTER_TIMEOUT_S,
                )
            except subprocess.TimeoutExpired:
                log(f"WARN: wait-android did not finish within {WAIT_ANDROID_OUTER_TIMEOUT_S:g}s")
                return 124
            return int(wres.returncode)
    return rc


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("new", nargs="?")
    ap.add_argument("snippet", nargs="?", type=Path)
    ap.add_argument("--from", dest="source")
    ap.add_argument("--reinstall")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--ui", action="store_true")
    ap.add_argument("--ui-prebuilt", type=Path, default=None,
                    help="Stage prebuilt 4K-signed arm64 libpong-ui18.dylib into /pong/libpong-ui18.dylib")
    ap.add_argument("--audio-hal", type=Path, default=None,
                    help="Stage prebuilt 4K-signed arm64 ZizhanAudio.driver bundle into /pong/audio-hal18/ZizhanAudio.driver")
    ap.add_argument("--bt-dylib", type=Path, default=None,
                    help="Stage prebuilt 4K-signed arm64 bt.dylib into /pong/bt.dylib")
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--init-prebuilt", type=Path, default=None,
                    help="Stage prebuilt 4K-signed static arm64 init into /sbin/launchd and /pong/init")
    ap.add_argument("--wifi-service", type=Path, default=None,
                    help="Stage prebuilt 4K-signed arm64 wifi-service18 into /pong/wifi-service18")
    ap.add_argument("--sleepserver", type=Path, default=None,
                    help="Optionally stage prebuilt 4K-signed arm64 sleepserver into /pong/sleepserver")
    ap.add_argument("--activate", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="Offline preflight only: validate trial name, anchors, and staged userland binaries without touching adb or disk images")
    ap.add_argument(
        "--reboot-android-after",
        action="store_true",
        help="After whole-OS readback PASS, cleanly reboot Android via lan-rescue.py to reset same-boot heavy-ADB USB state",
    )
    ap.add_argument(
        "--wait-fresh-android",
        action="store_true",
        help="With --reboot-android-after, wait via wait-android.py --max-uptime 60 for the fresh post-reboot Android session",
    )
    a = ap.parse_args()
    if a.ui and a.ui_prebuilt:
        ap.error("--ui and --ui-prebuilt are mutually exclusive")
    if a.init and a.init_prebuilt:
        ap.error("--init and --init-prebuilt are mutually exclusive")
    try:
        if a.reinstall:
            validate_trial_name(a.reinstall, allow_reinstall=True)
        elif a.new:
            validate_trial_name(a.new, allow_reinstall=False)
    except ValueError as exc:
        sys.exit(str(exc))

    if not a.reinstall:
        has_payload = bool(
            a.snippet or a.ui or a.ui_prebuilt or a.init or a.init_prebuilt
            or a.audio_hal or a.bt_dylib or a.wifi_service or a.sleepserver
        )
        if not a.new or not re.fullmatch(r"[A-Za-z0-9_-]+", a.new) or (a.snippet and not a.snippet.is_file()) or not has_payload:
            ap.error("NEW (letters, digits, _ -) and an existing SNIPPET and/or --ui/--ui-prebuilt/--audio-hal/--bt-dylib/--init/--init-prebuilt/--wifi-service/--sleepserver are required")

    staged = validate_staged_userland_inputs(
        ui_prebuilt=a.ui_prebuilt,
        audio_hal=a.audio_hal,
        bt_dylib=a.bt_dylib,
        init_prebuilt=a.init_prebuilt,
        wifi_service=a.wifi_service,
        sleepserver=a.sleepserver,
    )

    if a.dry_run:
        anchors = check_sealed_anchors(ROOT)
        errors = list(staged["errors"])
        if not anchors["ok"]:
            errors.append(f"missing_sealed_anchors:{','.join(anchors['missing'])}")
        from_trial = a.source
        if not from_trial and RUN_TEMPLATE.is_file():
            _, env_map = template_env()
            from_trial = env_map.get("NIGHT_OS_TRIAL")
        target_trial_dir = TRIALS / (a.reinstall or a.new)
        if not a.reinstall and target_trial_dir.exists():
            errors.append(f"trial_already_exists:{target_trial_dir}")
        elif a.reinstall:
            if not target_trial_dir.is_dir():
                errors.append(f"reinstall_trial_missing:{target_trial_dir}")
            else:
                lay_p = target_trial_dir / "ufs-layout.json"
                st_p = target_trial_dir / "resume-install.json"
                if not lay_p.is_file() or not st_p.is_file():
                    errors.append(f"reinstall_trial_incomplete:{target_trial_dir}")
                else:
                    try:
                        validate_target_root_file(json.loads(st_p.read_text()), json.loads(lay_p.read_text()))
                    except (ValueError, OSError, json.JSONDecodeError) as exc:
                        errors.append(f"reinstall_target_invalid:{exc}")
        injections = []
        if a.ui:
            injections.append({"component": "libpong-ui18.dylib", "mode": "rebuild", "dest": "/pong/libpong-ui18.dylib"})
        elif a.ui_prebuilt:
            injections.append({"component": "libpong-ui18.dylib", "mode": "prebuilt", "src": str(a.ui_prebuilt), "dest": "/pong/libpong-ui18.dylib"})
        if a.audio_hal:
            injections.append({"component": "ZizhanAudio.driver", "mode": "prebuilt", "src": str(a.audio_hal), "dest": "/pong/audio-hal18/ZizhanAudio.driver"})
        if a.bt_dylib:
            injections.append({"component": "bt.dylib", "mode": "prebuilt", "src": str(a.bt_dylib), "dest": "/pong/bt.dylib"})
        if a.init:
            try:
                _verify_init_entitlements_plist(SCRIPT_REPO / "userland/init-entitlements.plist")
            except ValueError as exc:
                errors.append(f"init_entitlements_plist_invalid:{exc}")
            injections.append({
                "component": "init",
                "mode": "rebuild",
                "entitlements": str(SCRIPT_REPO / "userland/init-entitlements.plist"),
                "dest": "/sbin/launchd,/pong/init",
            })
        elif a.init_prebuilt:
            injections.append({"component": "init", "mode": "prebuilt", "src": str(a.init_prebuilt), "dest": "/sbin/launchd,/pong/init"})
        if a.wifi_service:
            injections.append({"component": "wifi-service18", "mode": "prebuilt", "src": str(a.wifi_service), "dest": "/pong/wifi-service18"})
        if a.sleepserver:
            injections.append({"component": "sleepserver", "mode": "prebuilt", "src": str(a.sleepserver), "dest": "/pong/sleepserver"})
        if a.snippet:
            injections.append({"component": "snippet", "mode": "script", "src": str(a.snippet)})
        report = {
            "dry_run": True,
            "ok": len(errors) == 0,
            "trial": a.reinstall or a.new,
            "from_trial": from_trial,
            "sealed_anchors": anchors,
            "injections": injections,
            "checks": staged["checks"],
            "errors": errors,
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        sys.exit(0 if report["ok"] else 1)

    if not staged["ok"]:
        sys.exit(f"staged userland validation failed: {staged['errors']}")

    _, env = template_env()
    guard()
    anchors = check_sealed_anchors(ROOT)
    if not anchors["ok"]:
        sys.exit(f"sealed anchor check failed; missing: {anchors['missing']}")
    if a.reinstall:
        trial = TRIALS / a.reinstall
        if not trial.is_dir():
            sys.exit(f"reinstall trial does not exist: {trial}")
        layout = json.loads((trial / "ufs-layout.json").read_text())
        state = json.loads((trial / "resume-install.json").read_text())
        window = next(w for w in layout["windows"] if w["name"] == "OS")
        target_hashes = chunk_hashes(Path(window["image"]), window["size"])
        active_trial_name = env.get("NIGHT_OS_TRIAL")
        active_hashes = None
        if not a.full and active_trial_name and active_trial_name != a.reinstall:
            active_lay_p = TRIALS / active_trial_name / "ufs-layout.json"
            if active_lay_p.is_file():
                try:
                    active_lay = json.loads(active_lay_p.read_text())
                    active_win = next(w for w in active_lay["windows"] if w["name"] == "OS")
                    active_img = Path(active_win["image"])
                    if active_img.is_file() and active_win["size"] == window["size"]:
                        active_hashes = chunk_hashes(active_img, active_win["size"])
                except (OSError, ValueError, StopIteration, KeyError, json.JSONDecodeError):
                    active_hashes = None
        state = prepare_reinstall_state(
            state,
            target_hashes,
            active_trial=active_trial_name,
            target_trial=a.reinstall,
            active_os_hashes=active_hashes,
            force_full=a.full,
        )
        _atomic_write_text(trial / "resume-install.json", json.dumps(state, indent=1))
        plan = json.loads((trial / "prepared-only.json").read_text())
        install_and_verify(trial, plan, sha_file(trial / "libpong-ui.dylib"), sha_file(trial / "wifi-service18"))
        if a.activate:
            activate(trial.name)
        if a.reboot_android_after:
            reboot_android_for_clean_usb_cooldown(wait_fresh=a.wait_fresh_android)
        return
    src = TRIALS / (a.source or env["NIGHT_OS_TRIAL"])
    trial = TRIALS / a.new
    if trial.exists():
        sys.exit(f"{trial} exists")
    layout = json.loads((src / "ufs-layout.json").read_text())
    state = json.loads((src / "resume-install.json").read_text())
    window = next(w for w in layout["windows"] if w["name"] == "OS")
    old_image, old_sha = Path(window["image"]), window["sha256"]
    old_ui_sha = sha_file(src / "libpong-ui.dylib")
    if old_ui_sha != env["APP01_EXPECTED_UI_SHA256"] and not a.source:
        sys.exit("the active trial's UI library does not match run-daily-10.sh")
    trial.mkdir()
    for name in ("libpong-ui.dylib", "wifi-service18"):
        shutil.copy2(src / name, trial / name)
    ui_stage_path = None
    if a.ui:
        build_ui(trial / "libpong-ui.dylib")
        ui_stage_path = trial / "libpong-ui.dylib"
    elif a.ui_prebuilt:
        shutil.copy2(a.ui_prebuilt, trial / "libpong-ui.dylib")
        ui_stage_path = trial / "libpong-ui.dylib"
    init_stage_path = None
    init_sha = ""
    if a.init:
        build_init(trial / "init")
        init_stage_path = trial / "init"
        init_sha = sha_file(init_stage_path)
    elif a.init_prebuilt:
        shutil.copy2(a.init_prebuilt, trial / "init")
        init_stage_path = trial / "init"
        init_sha = sha_file(init_stage_path)
    old_helper_sha = sha_file(trial / "wifi-service18")
    wifi_stage_path = None
    wifi_service_sha = ""
    if a.wifi_service:
        shutil.copy2(a.wifi_service, trial / "wifi-service18")
        wifi_stage_path = trial / "wifi-service18"
        wifi_service_sha = sha_file(wifi_stage_path)
    new_helper_sha = sha_file(trial / "wifi-service18")
    sleepserver_sha = staged["checks"]["sleepserver"]["sha256"] if a.sleepserver else ""
    audio_hal_sha = staged["checks"]["audio_hal"]["sha256"] if a.audio_hal else ""
    bt_dylib_sha = staged["checks"]["bt_dylib"]["sha256"] if a.bt_dylib else ""
    image = trial / "pong-ipados18-system.cdr"
    run(["cp", "-c", str(old_image), str(image)])
    edit_image(
        image,
        a.snippet,
        ui=ui_stage_path,
        init=init_stage_path,
        audio_hal=a.audio_hal,
        bt_dylib=a.bt_dylib,
        wifi_service=wifi_stage_path,
        sleepserver=a.sleepserver,
    )
    log("comparing chunks")
    before, after = chunk_hashes(old_image, window["size"]), chunk_hashes(image, window["size"])
    changed = [i * install.CHUNK for i, (x, y) in enumerate(zip(before, after)) if x != y]
    new_sha = sha_file(image)
    new_ui_sha = sha_file(trial / "libpong-ui.dylib")
    log(
        f"OS delta: {summarize_os_trial_delta(old_sha, new_sha, old_ui_sha, new_ui_sha, init_sha, audio_hal_sha, bt_dylib_sha, wifi_service_sha, sleepserver_sha)}, "
        f"changed chunks {len(changed)} of {len(after)}"
    )
    window.update(image=str(image), sha256=new_sha)
    _atomic_write_text(trial / "ufs-layout.json", json.dumps(layout, indent=2) + "\n")
    done = {k: v for k, v in state["done"].items() if not k.startswith("OS:")}
    if not a.full:
        done.update({f"OS:{i * install.CHUNK}": h for i, h in enumerate(after) if i * install.CHUNK not in changed})
    state.update(done=done, manifest=False)
    _atomic_write_text(trial / "resume-install.json", json.dumps(state, indent=1))
    plan = {"from_trial": src.name, "snippet": str(a.snippet), "old_os_sha256": old_sha,
            "new_os_sha256": new_sha, "old_ui_sha256": old_ui_sha, "ui_sha256": new_ui_sha,
            "old_helper_sha256": old_helper_sha, "helper_sha256": new_helper_sha,
            "init_sha256": init_sha,
            "wifi_service_sha256": wifi_service_sha,
            "sleepserver_sha256": sleepserver_sha,
            "audio_hal_sha256": audio_hal_sha,
            "bt_dylib_sha256": bt_dylib_sha,
            "ui_prebuilt_source": str(a.ui_prebuilt) if a.ui_prebuilt else "",
            "audio_hal_source": str(a.audio_hal) if a.audio_hal else "",
            "bt_dylib_source": str(a.bt_dylib) if a.bt_dylib else "",
            "init_prebuilt_source": str(a.init_prebuilt) if a.init_prebuilt else "",
            "wifi_service_source": str(a.wifi_service) if a.wifi_service else "",
            "sleepserver_source": str(a.sleepserver) if a.sleepserver else "",
            "changed_chunks": changed, "full_write": a.full,
            "installed": False, "Data_modified_offline": False}
    _atomic_write_text(trial / "prepared-only.json", json.dumps(plan, indent=2) + "\n")
    install_and_verify(trial, plan, plan["ui_sha256"], plan["helper_sha256"])
    if a.activate:
        activate(trial.name)
    if a.reboot_android_after:
        reboot_android_for_clean_usb_cooldown(wait_fresh=a.wait_fresh_android)


if __name__ == "__main__":
    main()
