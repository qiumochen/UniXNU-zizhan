#!/usr/bin/env python3
"""Check USB readiness, or enter fastboot once with bounded port recovery."""
import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import plistlib
import re
import secrets
import subprocess
import sys
import tempfile
import time


FRONT_USBC_PORT_NAMES = ("Port-USB-C@5", "Port-USB-C@6")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return val if math.isfinite(val) and val >= 0.0 else default


def _post_reboot_events(events):
    last_reb_idx = -1
    for idx, ev in enumerate(events):
        if ev.get("phase") == "reboot_dispatched":
            last_reb_idx = idx
    return events[last_reb_idx + 1:] if last_reb_idx >= 0 else events


class Attach:
    def __init__(self, root, timeout=150, settle=3, max_kicks=2, kick_interval=50,
                 initial_wait=45, clock=time.monotonic, pause=time.sleep,
                 pre_reset_dwc3=False, zero_fb_max_kicks=0, require_usb_adb=False):
        self.root = Path(root)
        self.clock, self.pause = clock, pause
        self.started = clock()
        self.deadline = self.started + timeout
        self.settle = settle
        self.max_kicks = max_kicks
        self.kick_interval = kick_interval
        self.initial_wait = initial_wait
        self.pre_reset_dwc3 = bool(pre_reset_dwc3)
        self.zero_fb_max_kicks = None if zero_fb_max_kicks is None else int(zero_fb_max_kicks)
        self.require_usb_adb = bool(require_usb_adb)
        self.serial = os.environ.get("ANDROID_SERIAL")
        self.events = []
        self.previous = None
        self.since = self.started
        self.reason = "NO_FASTBOOT"

    def event(self, phase, **fields):
        self.events.append(dict(seconds=round(self.clock() - self.started, 3),
                                phase=phase, **fields))

    def command(self, arguments, timeout=6):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            return None
        try:
            result = subprocess.run(arguments, capture_output=True,
                                    timeout=min(timeout, remaining))
            self.event("command", tool=Path(arguments[0]).name, arguments=arguments[1:],
                       returncode=result.returncode,
                       stdout=result.stdout.decode(errors="replace")[-16384:],
                       stderr=result.stderr.decode(errors="replace")[-16384:])
            return result
        except (OSError, subprocess.TimeoutExpired) as error:
            self.event("command", tool=Path(arguments[0]).name,
                       error=type(error).__name__)
            return None

    def usb(self):
        result = self.command([os.environ.get("IOREG_BIN", "/usr/sbin/ioreg"),
                               "-r", "-c", "IOUSBHostDevice", "-a"])
        if result is None or result.returncode:
            return None
        try:
            nodes = plistlib.loads(result.stdout)
        except (ValueError, plistlib.InvalidFileException):
            return None
        devices = []

        def visit(node):
            if isinstance(node, list):
                for child in node:
                    visit(child)
            elif isinstance(node, dict):
                if node.get("idVendor") == 0x18d1 and node.get("idProduct") == 0xd00d:
                    devices.append(node)
                visit(node.get("IORegistryEntryChildren", []))

        visit(nodes)
        if self.serial:
            devices = [node for node in devices
                       if node.get("USB Serial Number") == self.serial]
        self.event("usb", fastboot_objects=len(devices))
        if len(devices) != 1:
            return None
        node = devices[0]
        identity = (node.get("IORegistryEntryID"), node.get("locationID"),
                    node.get("USB Serial Number"))
        return identity if identity[0] is not None else None

    def ready(self):
        identity = self.usb()
        if identity is None or identity != self.previous:
            self.previous, self.since = identity, self.clock()
            return False
        if self.clock() - self.since < self.settle:
            return False
        fastboot = [os.environ.get("FASTBOOT_BIN", "fastboot")]
        result = self.command(fastboot + ["devices"])
        if result is None or result.returncode:
            return False
        devices = [parts[0] for line in result.stdout.decode(errors="replace").splitlines()
                   if len(parts := line.split()) == 2 and parts[1] == "fastboot"]
        if self.serial:
            devices = [serial for serial in devices if serial == self.serial]
        if len(devices) == 0:
            self.reason = "NO_FASTBOOT"
            return False
        if len(devices) > 1:
            self.reason = "AMBIGUOUS_FASTBOOT"
            return False
        result = self.command(fastboot + ["-s", devices[0], "getvar", "product"])
        if result is None or result.returncode:
            return False
        text = (result.stdout + result.stderr).decode(errors="replace")
        if not re.search(r"(?:^|\n)(?:\(bootloader\)\s*)?product:\s*zizhan\s*(?:\n|$)", text):
            self.reason = "WRONG_PRODUCT"
            return False
        self.serial = devices[0]
        self.reason = "READY"
        return True

    def wait_ready(self, seconds):
        deadline = min(self.deadline, self.clock() + seconds)
        while self.clock() < deadline:
            if self.ready():
                self.event("ready")
                return True
            self.pause(max(0, min(1, deadline - self.clock())))
        return False

    def lan_rescue_cmd(self):
        if os.environ.get("ZIZHAN_DISABLE_LAN_RESCUE") == "1":
            return None
        override = os.environ.get("LAN_RESCUE_BIN", "").strip()
        if override:
            return [override]
        script = self.root / "lan-rescue.py"
        if script.is_file():
            return ["python3", str(script)]
        return None

    def list_android_devices(self, adb):
        result = self.command(adb + ["devices"])
        if result is None or result.returncode:
            return None
        devices = [
            parts[0]
            for line in result.stdout.decode(errors="replace").splitlines()
            if len(parts := line.split()) == 2
            and parts[1] == "device"
            and ":" not in parts[0]
            and not parts[0].startswith("emulator-")
        ]
        if self.serial:
            devices = [serial for serial in devices if serial == self.serial]
        return devices

    def enter(self):
        if self.wait_ready(self.settle + 2):
            return True
        if self.reason in ("AMBIGUOUS_FASTBOOT", "WRONG_PRODUCT"):
            return False
        adb = [os.environ.get("ADB_BIN", "adb")]
        devices = self.list_android_devices(adb)
        used_lan_reboot = False
        port_recorded = False

        if devices is None or len(devices) != 1:
            # Tiered LAN auto-recovery when USB ADB is absent:
            # 1) probe :8090 -> soft dwc3 usb-reset + bounded wait for USB ADB;
            # 2) if USB ADB still absent, directly trigger LAN reboot-bootloader.
            rescue = self.lan_rescue_cmd()
            if rescue is not None:
                st = self.command(rescue + ["status"], 8)
                if st is not None and st.returncode == 0:
                    self.event("lan_rescue_online")
                    ur = self.command(rescue + ["usb-reset"], 10)
                    self.event("lan_usb_reset", ok=ur is not None and ur.returncode == 0)
                    wait_s = _env_float("ZIZHAN_LAN_USBRESET_WAIT_S", 12.0)
                    usb_deadline = min(self.deadline, self.clock() + wait_s)
                    while self.clock() < usb_deadline:
                        devices = self.list_android_devices(adb)
                        if devices is not None and len(devices) == 1:
                            break
                        self.pause(max(0, min(1.5, usb_deadline - self.clock())))
                    if devices is None or len(devices) != 1:
                        if self.require_usb_adb:
                            # DU-536 (h4lxcnu3 forensics): host USB link is already down even after
                            # LAN dwc3 reset; refuse blind LAN reboot-bootloader so Android stays usable
                            # instead of entering a 17-20 min unreachable ABL blackout.
                            self.event("usb_host_link_down", reason="usb_adb_unrecovered_after_dwc3_reset")
                            self.reason = "USB_HOST_LINK_DOWN"
                            return False
                        rb = self.command(rescue + ["reboot-bootloader"], 15)
                        if rb is not None and rb.returncode == 0:
                            used_lan_reboot = True
                            self.event("lan_reboot_bootloader", reason="usb_adb_missing")
            if not used_lan_reboot and (devices is None or len(devices) != 1):
                self.reason = "NO_ANDROID" if devices is None else "NO_UNIQUE_ANDROID"
                return False

        if not used_lan_reboot:
            self.serial = devices[0]
            result = self.command(["bash", str(self.root / "usbkick.sh"), "remember"], 10)
            port_recorded = result is not None and result.returncode == 0
            self.event("recovery_port", recorded=port_recorded)
            if self.pre_reset_dwc3:
                rescue = self.lan_rescue_cmd()
                if rescue is not None:
                    ur = self.command(rescue + ["usb-reset"], 10)
                    ur_ok = ur is not None and ur.returncode == 0
                    self.event("lan_pre_reset_dwc3", ok=ur_ok)
                    if ur_ok:
                        # A/B evidence (usb-attach-2t141glz PASS vs 6x3i9xh4 FAIL):
                        # Wait briefly (~2 s) for clean USB disconnect, then reboot directly over LAN
                        # BEFORE Android re-binds dwc3/ADB — avoiding mid-packet USB ADB teardown!
                        settle_s = _env_float("ZIZHAN_PRE_RESET_SETTLE_S", 2.0)
                        self.pause(max(0.0, min(settle_s, max(0.0, self.deadline - self.clock()))))
                        rb = self.command(rescue + ["reboot-bootloader"], 15)
                        if rb is not None and rb.returncode == 0:
                            used_lan_reboot = True
                            self.event("lan_reboot_bootloader", reason="pre_reset_dwc3_direct")
            if not used_lan_reboot:
                result = self.command(adb + ["-s", self.serial, "reboot", "bootloader"], 30)
                if result is None or result.returncode:
                    rescue = self.lan_rescue_cmd()
                    if rescue is not None:
                        rb = self.command(rescue + ["reboot-bootloader"], 15)
                        if rb is not None and rb.returncode == 0:
                            used_lan_reboot = True
                            self.event("lan_reboot_bootloader", reason="adb_reboot_failed")
                    if not used_lan_reboot:
                        self.reason = "ADB_REBOOT_FAILED"
                        return False
        else:
            # Check if a recovery port was already recorded earlier; remember is best-effort.
            src_root = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
            phone_port = src_root / "logs" / "phone-port.txt"
            work_port = src_root / "work" / "usb-port"
            try:
                port_recorded = (
                    (phone_port.is_file() and phone_port.stat().st_size > 0)
                    or (work_port.is_file() and work_port.stat().st_size > 0)
                )
            except OSError:
                port_recorded = False

        self.previous = None
        self.event("reboot_dispatched", via="lan" if used_lan_reboot else "adb")
        if self.wait_ready(self.initial_wait):
            return True
        if self.reason in ("AMBIGUOUS_FASTBOOT", "WRONG_PRODUCT"):
            return False
        post_events = _post_reboot_events(self.events)
        seen_any_fb = any((e.get("fastboot_objects") or 0) > 0 for e in post_events if e.get("phase") == "usb")
        eff_kicks = self.max_kicks
        if not seen_any_fb and self.zero_fb_max_kicks is not None:
            eff_kicks = min(eff_kicks, self.zero_fb_max_kicks)
        if eff_kicks <= 0:
            return False
        if not port_recorded:
            self.reason = "NO_RECORDED_RECOVERY_PORT"
            return False
        for attempt in range(1, eff_kicks + 1):
            if self.clock() >= self.deadline:
                break
            self.event("recovery_begin", attempt=attempt)
            result = self.command(["bash", str(self.root / "usbkick.sh"), "kick"], 15)
            if result is None or result.returncode:
                self.reason = "PORT_RECOVERY_FAILED"
                return False
            self.previous = None
            window = (max(0, self.deadline - self.clock())
                      if attempt == eff_kicks
                      else min(self.kick_interval, max(0, self.deadline - self.clock())))
            if self.wait_ready(window):
                return True
            if self.reason in ("AMBIGUOUS_FASTBOOT", "WRONG_PRODUCT"):
                return False
        return False


def classify_no_fastboot_hint(events, reason, entered):
    """Return an actionable diagnostic hint when fastboot never enumerated across bounded kicks (DU-168)."""
    if reason != "NO_FASTBOOT" or not entered:
        return ""
    post_events = _post_reboot_events(events)
    kicks = [e for e in events if e.get("phase") == "recovery_begin"]
    has_reboot = any(e.get("phase") == "reboot_dispatched" for e in events)
    seen_fb = any((e.get("fastboot_objects") or 0) > 0 for e in post_events if e.get("phase") == "usb")
    if (kicks or has_reboot) and not seen_fb:
        return (
            f"0 fastboot USB objects observed across {len(kicks)} bounded port cycle(s); "
            "stop USB retries (ABL auto-returns to Android in ~17-20 min) and physically replug front USB-C if recurring"
        )
    return ""


def build_recovery_summary(events, reason, entered, passed):
    """Build structured recovery metadata & cooldown recommendation (DU-238 / DU-252)."""
    post_events = _post_reboot_events(events)
    kicks = sum(1 for e in events if e.get("phase") == "recovery_begin")
    has_reboot = any(e.get("phase") == "reboot_dispatched" for e in events)
    seen_fb = any((e.get("fastboot_objects") or 0) > 0 for e in post_events if e.get("phase") == "usb")
    t_reb = None
    for ev in events:
        if ev.get("phase") == "reboot_dispatched":
            t_reb = ev.get("seconds")
    t_fb1 = next(
        (e.get("seconds") for e in post_events if e.get("phase") == "usb" and (e.get("fastboot_objects") or 0) > 0),
        None,
    )
    dt_fb = round(float(t_fb1) - float(t_reb), 3) if (t_reb is not None and t_fb1 is not None and t_fb1 >= t_reb) else None
    t_pre_reset = next(
        (e.get("seconds") for e in events if e.get("phase") == "lan_pre_reset_dwc3" and e.get("ok") is True),
        None,
    )
    t_lan_reb = next(
        (e.get("seconds") for e in events if e.get("phase") == "lan_reboot_bootloader"),
        None,
    )
    pre_reset_to_reboot_s = (
        round(float(t_lan_reb) - float(t_pre_reset), 3)
        if (t_pre_reset is not None and t_lan_reb is not None and t_lan_reb >= t_pre_reset)
        else None
    )
    t_last_kick_done = None
    for ev in post_events:
        if ev.get("phase") == "command" and ev.get("tool") == "bash":
            cargs = ev.get("arguments") or []
            if (
                any("usbkick" in str(a) for a in cargs)
                and "kick" in [str(a) for a in cargs]
                and ev.get("returncode") in (0, None)
            ):
                t_last_kick_done = ev.get("seconds")
    dt_post_last_kick_s = (
        round(float(t_fb1) - float(t_last_kick_done), 3)
        if (t_last_kick_done is not None and t_fb1 is not None and t_fb1 >= t_last_kick_done)
        else None
    )
    lan_phases = [
        e.get("phase")
        for e in events
        if str(e.get("phase", "")).startswith("lan_")
    ]
    wedged = (not passed) and entered and reason == "NO_FASTBOOT" and (kicks > 0 or has_reboot) and not seen_fb
    return {
        "kicks": kicks,
        "seen_fastboot_objects": seen_fb,
        "dt_to_fastboot_s": dt_fb,
        "pre_reset_to_reboot_s": pre_reset_to_reboot_s,
        "dt_post_last_kick_s": dt_post_last_kick_s,
        "lan_actions": lan_phases,
        "needs_physical_replug": wedged,
        "recommended_cooldown_s": 1080 if wedged else 15,
    }


def _iter_plist_dicts(obj):
    if isinstance(obj, list):
        for item in obj:
            yield from _iter_plist_dicts(item)
    elif isinstance(obj, dict):
        yield obj
        children = obj.get("IORegistryEntryChildren")
        if isinstance(children, list):
            for child in children:
                yield from _iter_plist_dicts(child)


def collect_front_usbc_snapshot(timeout: float = 4.0) -> dict | None:
    """Phase 84: Read-only, zero-device-touch IOAccessoryManager front USB-C snapshot (`ioreg -r -c IOPort -a`)."""
    override = os.environ.get("IOPORT_IOREG_BIN", "").strip()
    ioreg_override = os.environ.get("IOREG_BIN", "").strip()
    if override:
        ioreg_bin = override
    elif ioreg_override:
        ioreg_bin = ioreg_override
    elif sys.platform == "darwin":
        ioreg_bin = "/usr/sbin/ioreg" if Path("/usr/sbin/ioreg").is_file() else "ioreg"
    else:
        return None
    try:
        res = subprocess.run(
            [ioreg_bin, "-r", "-c", "IOPort", "-a"],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0 or not res.stdout or not res.stdout.strip():
        return None
    try:
        parsed = plistlib.loads(res.stdout)
    except (ValueError, plistlib.InvalidFileException):
        return None

    counts: dict[str, int] = {}
    active_ports: list[str] = []
    seen_ports: set[str] = set()
    for node in _iter_plist_dicts(parsed):
        desc = str(node.get("PortDescription") or node.get("Description") or node.get("IORegistryEntryName") or "")
        if desc not in FRONT_USBC_PORT_NAMES or desc in seen_ports:
            continue
        seen_ports.add(desc)
        cnt = node.get("ConnectionCount")
        if isinstance(cnt, int) and not isinstance(cnt, bool):
            counts[desc] = cnt
        if bool(node.get("ConnectionActive")):
            active_ports.append(desc)
    if not counts:
        return None
    active_ports.sort()
    return {
        "front_usbc_connected": len(active_ports) > 0,
        "front_usbc_active_ports": active_ports,
        "front_usbc_connection_counts": {k: counts[k] for k in sorted(counts)},
    }


def collect_cooldown_advisory(tools_dir: Path) -> dict | None:
    """DU-505 / Phase 76: Non-blocking snapshot of lan-rescue preflight-host USB cooldown & host port state."""
    if os.environ.get("ZIZHAN_DISABLE_LAN_RESCUE") == "1":
        return None
    override = os.environ.get("LAN_RESCUE_BIN", "").strip()
    lan_script = Path(override) if override else (tools_dir / "lan-rescue.py")
    if not lan_script.is_file():
        return None
    try:
        if lan_script.suffix == ".py":
            cmd = ["python3", str(lan_script), "--auto-uptime", "preflight-host"]
        else:
            cmd = [str(lan_script), "preflight-host"]
        res = subprocess.run(
            cmd,
            capture_output=True, text=True, timeout=6, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            cd = data.get("usb_cooldown") if isinstance(data, dict) else None
            if isinstance(cd, dict):
                out = dict(cd)
                auto_up = data.get("auto_uptime")
                if isinstance(auto_up, dict) and auto_up.get("uptime_s") is not None:
                    out["android_uptime_s"] = auto_up.get("uptime_s")
                ioacc = data.get("ioaccessory_usbc")
                if isinstance(ioacc, dict) and ioacc.get("available") is True:
                    out["front_usbc_connected"] = ioacc.get("front_usbc_connected")
                    out["front_usbc_active_ports"] = ioacc.get("front_usbc_active_ports")
                    front_ports = ioacc.get("front_usbc_ports") or []
                    counts = {
                        str(p.get("port")): p.get("connection_count")
                        for p in front_ports
                        if isinstance(p, dict) and p.get("port")
                    }
                    if counts:
                        out["front_usbc_connection_counts"] = counts
                return out
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enter", action="store_true", help="reboot Android; allow bounded recorded-port cycles")
    parser.add_argument("--timeout", type=float, default=150)
    parser.add_argument("--settle", type=float, default=3)
    parser.add_argument("--max-kicks", type=int, default=2)
    parser.add_argument("--kick-interval", type=float, default=50)
    parser.add_argument("--initial-wait", type=float, default=45)
    parser.add_argument("--pre-reset-dwc3", action="store_true",
                        default=os.environ.get("ZIZHAN_PRE_USB_RESET", "0") == "1",
                        help="opt-in: detach/rebind Android dwc3 over LAN before adb reboot bootloader (DU-252)")
    parser.add_argument("--zero-fb-max-kicks", type=int, default=None,
                        help="optional cap on kicks when 0 fastboot USB objects were seen (0 = skip kicks; omitted = use --max-kicks)")
    parser.add_argument("--require-usb-adb", action="store_true",
                        default=os.environ.get("ZIZHAN_REQUIRE_USB_ADB", "0") == "1",
                        help="DU-536: refuse blind LAN reboot-bootloader if wired USB ADB remains absent after LAN usb-reset")
    args = parser.parse_args()
    if (not 10 <= args.timeout <= 240 or not 1 <= args.settle <= 10
            or not 0 <= args.max_kicks <= 3 or not 1 <= args.kick_interval <= 90
            or not 1 <= args.initial_wait <= 60
            or (args.zero_fb_max_kicks is not None and not 0 <= args.zero_fb_max_kicks <= 3)):
        parser.error("timeout 10..240, settle 1..10, max-kicks 0..3, kick-interval 1..90, initial-wait 1..60, zero-fb-max-kicks 0..3")
    work = Path(os.environ.get("ZIZHAN_SRC", Path.home() / "zizhan"))
    logs = work / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    tools_dir = Path(__file__).resolve().parent
    # DU-551: Snapshot cooldown advisory BEFORE writing the new log; write atomically in finally so no 0-byte file leaks.
    cooldown_advisory = collect_cooldown_advisory(tools_dir)
    attach = Attach(tools_dir, args.timeout, args.settle,
                    args.max_kicks, args.kick_interval, args.initial_wait,
                    pre_reset_dwc3=args.pre_reset_dwc3,
                    zero_fb_max_kicks=args.zero_fb_max_kicks,
                    require_usb_adb=args.require_usb_adb)
    passed = False
    name = str(logs / f"usb-attach-{secrets.token_hex(4)}.json")
    try:
        passed = attach.enter() if args.enter else attach.wait_ready(args.timeout)
    finally:
        hint = "" if passed else classify_no_fastboot_hint(attach.events, attach.reason, args.enter)
        summary = build_recovery_summary(attach.events, attach.reason, args.enter, passed)
        post_usbc = collect_front_usbc_snapshot()
        payload = dict(status="PASS" if passed else "FAIL" if args.enter else "SKIP",
                       reason=attach.reason, entered=args.enter,
                       recorded_at=datetime.now().astimezone().isoformat(),
                       serial=attach.serial, recovery_summary=summary, events=attach.events)
        if post_usbc is not None:
            payload["post_front_usbc_connected"] = post_usbc["front_usbc_connected"]
            payload["post_front_usbc_active_ports"] = post_usbc["front_usbc_active_ports"]
            payload["post_front_usbc_connection_counts"] = post_usbc["front_usbc_connection_counts"]
        if cooldown_advisory is not None:
            payload["cooldown_advisory"] = cooldown_advisory
        if hint:
            payload["diagnostic_hint"] = hint
        fd, tmp_name = tempfile.mkstemp(prefix=".usb-attach-", suffix=".tmp", dir=logs)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, name)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    print(f"USB attach {'PASS' if passed else attach.reason}; evidence={name}")
    if hint:
        print(f"USB attach hint: {hint}")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
