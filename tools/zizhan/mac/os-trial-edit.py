#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Mac: derive a new OS trial from the installed one by editing files in its system image, install it, verify it.

usage: os-trial-edit.py NEW [SNIPPET] [--ui] [--init] [--from TRIAL] [--full] [--activate]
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
--init rebuilds the boot helper (/sbin/launchd and /pong/init = userland/init.c) with prepared/compile-command.json, the active
Xcode/SDK and build-ipados18.py's current PONG_UI_EXTRA_PROCESSES, and replaces both copies in the image (owner and mode kept).
--reinstall TRIAL writes an existing trial back (rollback). The phone must be in Android with adb; no round may be running.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

os.environ["PATH"] = "/opt/homebrew/bin:" + os.environ.get("PATH", "")   # adb, fastboot, uhubctl
ROOT = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan")).resolve()
SCRIPT_REPO = Path(__file__).resolve().parents[3]
REPO = ROOT / "UniXNU-zizhan" if (ROOT / "UniXNU-zizhan/scripts").is_dir() else SCRIPT_REPO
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


def chunk_hashes(path, size):
    out = []
    with open(path, "rb") as f:
        for off in range(0, size, install.CHUNK):
            out.append(hashlib.sha256(f.read(min(install.CHUNK, size - off))).hexdigest())
    return out


def run(cmd, **kw):
    log("$ " + " ".join(str(c) for c in cmd))
    subprocess.run(cmd, check=True, **kw)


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


def build_init(out):
    cmd = json.loads((TRIALS / "prepared/compile-command.json").read_text())
    dev = subprocess.check_output(["xcode-select", "-p"], text=True).strip()
    sdks = sorted(Path(dev, "Platforms/iPhoneOS.platform/Developer/SDKs").glob("iPhoneOS[0-9]*.sdk"))
    extra = re.search(r"-DPONG_UI_EXTRA_PROCESSES=\" ([^\"]*)\"", (SCRIPT_REPO / "userland/build-ipados18.py").read_text())
    if not extra:
        sys.exit("build-ipados18.py has no PONG_UI_EXTRA_PROCESSES")
    fixed = rewrite_init_compile_cmd(
        cmd,
        script_repo=SCRIPT_REPO,
        dev=dev,
        sdks=sdks,
        extra_procs=extra.group(1),
        out=out,
    )
    run(fixed, env=dict(os.environ, DEVELOPER_DIR=dev))
    ent = SCRIPT_REPO / "userland/init-entitlements.plist"
    if not ent.is_file():
        sys.exit(f"missing {ent}")
    run(["codesign", "--force", "--sign", "-", "--pagesize", "4096", "--entitlements", str(ent), str(out)])


ACTIVE_DEVICE_WRITERS = (
    "cycle.sh ",
    "cycle-resume.sh ",
    "when-back.sh ",
    "fastboot-boot.sh ",
    "install_pinned.py --",
    "app01-cycle-v2.py",
)


def check_guard_state(ps_text, battery_tenths=None, allow_hot=False):
    if any(m in ps_text for m in ACTIVE_DEVICE_WRITERS):
        raise ValueError("a device round or writer is running")
    if not allow_hot:
        verify_battery_temp_tenths(battery_tenths)


def guard():
    if subprocess.run(["bash", str(REPO / "tools/zizhan/mac/adb-visible.sh")], env=dict(os.environ, ZIZHAN_SRC=str(ROOT))).returncode:
        sys.exit("Android adb device required")
    ps = subprocess.check_output(["ps", "-axo", "command"], text=True)
    adb_bin = os.environ.get("ADB_BIN", "adb")
    batt = subprocess.run([adb_bin, "shell", "dumpsys", "battery"], capture_output=True, text=True, check=False)
    m = re.search(r"(?m)^\s*temperature:\s*(-?[0-9]+)", batt.stdout or "")
    temp_str = m.group(1) if m else None
    try:
        check_guard_state(ps, temp_str, allow_hot=(os.environ.get("ZIZHAN_ALLOW_HOT_START") == "1"))
    except ValueError as exc:
        sys.exit(str(exc))


def edit_image(image, snippet, ui=None, init=None):
    mount = Path(subprocess.check_output(["mktemp", "-d", str(image.parent / "os-mount.XXXXXX")], text=True).strip())
    out = subprocess.check_output(["sudo", "-n", "hdiutil", "attach", "-readwrite", "-nobrowse", "-noverify", "-owners", "on",
                                   "-mountpoint", str(mount), str(image)], text=True, stderr=subprocess.DEVNULL)
    dev = next((line.split()[0] for line in out.splitlines() if str(mount) in line), None)
    try:
        if not dev or not (mount / "System/Library").is_dir():
            sys.exit("mount failed")
        if ui:
            target = mount / "pong/libpong-ui18.dylib"
            if not target.is_file():
                sys.exit("image has no /pong/libpong-ui18.dylib")
            run(["sudo", "-n", "cp", str(ui), str(target)])
            run(["sudo", "-n", "chown", "0:0", str(target)])
            run(["sudo", "-n", "chmod", "755", str(target)])
        if init:
            for rel in ("sbin/launchd", "pong/init"):
                target = mount / rel
                if not target.is_file():
                    sys.exit(f"image has no /{rel}")
                run(["sudo", "-n", "cp", str(init), str(target)])   # cp onto the existing file keeps its owner and mode
        if snippet:
            run(["sudo", "-n", "env", f"M={mount}", *[f"{k}={v}" for k, v in os.environ.items() if k.startswith("BT_") or k.startswith("SNIPPET_")],
                 "bash", str(snippet)])
    finally:
        if dev:
            subprocess.run(["sudo", "-n", "hdiutil", "detach", dev], check=False, stdout=subprocess.DEVNULL)
        mount.rmdir()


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
    if isinstance(layout_obj, dict):
        lba = layout_obj.get("pong_shngroot_4k") or layout_obj.get("root_lba_4k")
        if lba is not None and int(lba) == PROTECTED_ROLLBACK_LBA4K:
            raise ValueError(f"refused writing protected rollback root LBA4K={lba}")
    return norm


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
    (trial / "resume-install.json").write_text(json.dumps(state, indent=1))
    out = TRIALS / f"{trial.name}.preflight.json"
    if out.exists():
        out.unlink()
    env = dict(os.environ, ZIZHAN_SRC=str(ROOT))
    run([sys.executable, str(REPO / "tools/zizhan/mac/app-preflight.py"), "--trial", trial.name,
         "--backup", str(ROOT.parent / "backup/2026-10-28-V14.0.15.0"), "--expected-ui", ui_sha, "--expected-helper", helper_sha,
         "--out", str(out)], env=env, cwd=ROOT)
    plan.update(installed=True)
    (trial / "prepared-only.json").write_text(json.dumps(plan, indent=2) + "\n")
    log(f"PASS: {trial.name} installed and read back")


def activate(name):
    text, env = template_env()
    ui = sha_file(TRIALS / name / "libpong-ui.dylib")
    text = re.sub(r"^export NIGHT_OS_TRIAL=\S+", f"export NIGHT_OS_TRIAL={name}", text, flags=re.M)
    text = re.sub(r"^export APP01_EXPECTED_UI_SHA256=\S+", f"export APP01_EXPECTED_UI_SHA256={ui}", text, flags=re.M)
    RUN_TEMPLATE.write_text(text)
    log(f"run-daily-10.sh: NIGHT_OS_TRIAL={name} (was {env.get('NIGHT_OS_TRIAL')}), UI {ui[:12]}")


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


def summarize_os_trial_delta(old_os, new_os, old_ui, new_ui, new_init=""):
    """DU-721: Format a concise SHA-256 delta summary for OS, libpong-ui18.dylib, and optional init."""
    parts = [
        f"OS {str(old_os)[:12]}->{str(new_os)[:12]}",
        f"UI {str(old_ui)[:12]}->{str(new_ui)[:12]}" + (" (unchanged)" if old_ui == new_ui else ""),
    ]
    if new_init:
        parts.append(f"init {str(new_init)[:12]}")
    return ", ".join(parts)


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
    res = subprocess.run([sys.executable, str(script), "reboot"], check=False)
    rc = int(res.returncode)
    if rc == 0 and wait_fresh:
        wait_script = Path(wait_android_script) if wait_android_script else (here / "wait-android.py")
        if wait_script.is_file():
            log("waiting for fresh post-reboot Android session (--max-uptime 60)")
            wres = subprocess.run(
                [sys.executable, str(wait_script), "--timeout", "120", "--max-uptime", "60"],
                check=False,
            )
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
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--activate", action="store_true")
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
    try:
        if a.reinstall:
            validate_trial_name(a.reinstall, allow_reinstall=True)
        elif a.new:
            validate_trial_name(a.new, allow_reinstall=False)
    except ValueError as exc:
        sys.exit(str(exc))
    _, env = template_env()
    guard()
    if a.reinstall:
        trial = TRIALS / a.reinstall
        layout = json.loads((trial / "ufs-layout.json").read_text())
        state = json.loads((trial / "resume-install.json").read_text())
        if a.full:
            state["done"] = {k: v for k, v in state["done"].items() if not k.startswith("OS:")}
        (trial / "resume-install.json").write_text(json.dumps(state, indent=1))
        plan = json.loads((trial / "prepared-only.json").read_text())
        install_and_verify(trial, plan, sha_file(trial / "libpong-ui.dylib"), sha_file(trial / "wifi-service18"))
        if a.activate:
            activate(trial.name)
        if a.reboot_android_after:
            reboot_android_for_clean_usb_cooldown(wait_fresh=a.wait_fresh_android)
        return
    if not a.new or not re.fullmatch(r"[A-Za-z0-9_-]+", a.new) or (a.snippet and not a.snippet.is_file()) or not (a.snippet or a.ui or a.init):
        ap.error("NEW (letters, digits, _ -) and an existing SNIPPET and/or --ui/--init are required")
    anchors = check_sealed_anchors(ROOT)
    if not anchors["ok"]:
        sys.exit(f"sealed anchor check failed; missing: {anchors['missing']}")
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
    if a.ui:
        build_ui(trial / "libpong-ui.dylib")
    init_sha = ""
    if a.init:
        build_init(trial / "init")
        init_sha = sha_file(trial / "init")
    image = trial / "pong-ipados18-system.cdr"
    run(["cp", "-c", str(old_image), str(image)])
    edit_image(image, a.snippet, trial / "libpong-ui.dylib" if a.ui else None, trial / "init" if a.init else None)
    log("comparing chunks")
    before, after = chunk_hashes(old_image, window["size"]), chunk_hashes(image, window["size"])
    changed = [i * install.CHUNK for i, (x, y) in enumerate(zip(before, after)) if x != y]
    new_sha = sha_file(image)
    new_ui_sha = sha_file(trial / "libpong-ui.dylib")
    log(f"OS delta: {summarize_os_trial_delta(old_sha, new_sha, old_ui_sha, new_ui_sha, init_sha)}, changed chunks {len(changed)} of {len(after)}")
    window.update(image=str(image), sha256=new_sha)
    (trial / "ufs-layout.json").write_text(json.dumps(layout, indent=2) + "\n")
    done = {k: v for k, v in state["done"].items() if not k.startswith("OS:")}
    if not a.full:
        done.update({f"OS:{i * install.CHUNK}": h for i, h in enumerate(after) if i * install.CHUNK not in changed})
    state.update(done=done, manifest=False)
    (trial / "resume-install.json").write_text(json.dumps(state, indent=1))
    plan = {"from_trial": src.name, "snippet": str(a.snippet), "old_os_sha256": old_sha,
            "new_os_sha256": new_sha, "old_ui_sha256": old_ui_sha, "ui_sha256": new_ui_sha,
            "init_sha256": init_sha,
            "helper_sha256": env["APP01_EXPECTED_HELPER_SHA256"], "changed_chunks": changed, "full_write": a.full,
            "installed": False, "Data_modified_offline": False}
    (trial / "prepared-only.json").write_text(json.dumps(plan, indent=2) + "\n")
    install_and_verify(trial, plan, plan["ui_sha256"], plan["helper_sha256"])
    if a.activate:
        activate(trial.name)
    if a.reboot_android_after:
        reboot_android_for_clean_usb_cooldown(wait_fresh=a.wait_fresh_android)


if __name__ == "__main__":
    main()
