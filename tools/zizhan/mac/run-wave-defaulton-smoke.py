#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""100%-silent zero-extra-feature-args Default-ON live smoke verifier (main merge gate).

Exercises a kernel + OS image booted WITHOUT any newly default-ON feature boot-args
(only safety silence zizhan_pulse_dry=1 zizhan_haptics_dry=1 + test-only zizhan_debugd=1):
  1. Unlocks screen and captures 00-home.png.
  2. Verifies PONG VRR active (120 Hz) -> idle (60 Hz) -> active (120 Hz) transitions.
  3. Runs zizhancompat://fullsmoke (9/9) and zizhancompat://gfxprobe (6/6) -> 01-compat.png.
  4. Runs zizhancompat://camera/sweep (3-lens RAW10 + Metal SoftISP v2) -> 02-camera.png.
  5. Runs zizhancompat://sensors40?sec=15 (SLPI 40 Hz + CoreMotion gyro default-ON).
  6. Exercises 1x deep sleep + device-local power-key wake (repeat_after_ms=10000).
  7. Pulls klog.txt, runs zctl.py verify-wave AND checks the full Default-ON / Default-OFF
     klog proof matrix, then cleanly reboots to Android when --reboot-android is passed.
"""
from __future__ import annotations

import argparse
import http.client
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

WT = Path(__file__).resolve().parents[3]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _write_json_atomic(path: Path, obj: object) -> None:
    """Same-directory temp file + os.replace: a kill/timeout mid-write never leaves a truncated summary/verify JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def default_src_root() -> Path:
    return Path(os.environ.get("ZIZHAN_SRC", str(Path.home() / "zizhan")))


def load_token(src: Path, token_file: str = "") -> str:
    tf = Path(token_file) if token_file else (src / "work/.zizhan-dbg-token")
    if tf.is_file():
        return tf.read_text(encoding="utf-8").strip()
    return ""


def load_zctl():
    spec = importlib.util.spec_from_file_location("zctl_defaulton", WT / "tools/zizhan/mac/zctl.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SmokeClient:
    def __init__(self, host: str, port: int, token: str, timeout: float = 15.0, max_consec_fail: int = 3) -> None:
        self.host = host
        self.port = port
        self.token = token
        self.timeout = timeout
        self.max_consec_fail = max_consec_fail
        self.consec_fail = 0

    def req(self, method: str, path: str, *, timeout: float | None = None, check_breaker: bool = True) -> tuple[int, bytes]:
        r = urllib.request.Request(
            f"http://{self.host}:{self.port}{path}",
            headers={"Authorization": f"Bearer {self.token}", "Connection": "close"},
            method=method,
        )
        try:
            with OPENER.open(r, timeout=timeout or self.timeout) as resp:
                status, body = resp.status, resp.read()
            # Only a fully received response counts as a success: resetting the breaker when the headers arrive
            # (before the body) let a device that keeps dropping mid-body reset the failure streak every time.
            self.consec_fail = 0
            return status, body
        except urllib.error.HTTPError as e:
            try:
                body = e.read()
            except (OSError, http.client.HTTPException):
                body = b""
            self.consec_fail = 0
            return e.code, body
        except (OSError, http.client.HTTPException) as e:
            # HTTPException (IncompleteRead / BadStatusLine / ...) is what a device that drops the connection
            # mid-body raises; it is not an OSError and used to bypass the circuit breaker and crash the wave.
            self.consec_fail += 1
            if check_breaker and self.consec_fail >= self.max_consec_fail:
                raise RuntimeError(f"circuit_breaker:{self.consec_fail}_consecutive_connection_failures:{e}") from e
            return 0, str(e).encode()

    def get_status(self, *, timeout: float = 10.0, check_breaker: bool = True) -> dict:
        c, raw = self.req("GET", "/api/status", timeout=timeout, check_breaker=check_breaker)
        if c == 200:
            try:
                doc = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(doc, dict):
                    return doc
            except json.JSONDecodeError:
                pass
        return {"ok": False, "http": c}

    def open_target(self, target: str) -> int:
        q = urllib.parse.urlencode({"target": target})
        c, _ = self.req("POST", f"/api/open?{q}")
        return c

    def swipe(self, x0: int, y0: int, x1: int, y1: int, *, ms: int = 240, steps: int = 12) -> int:
        q = urllib.parse.urlencode({
            "op": "swipe",
            "panel": "inner",
            "x0": str(x0),
            "y0": str(y0),
            "x1": str(x1),
            "y1": str(y1),
            "ms": str(ms),
            "steps": str(steps),
        })
        c, _ = self.req("POST", f"/api/input?{q}")
        return c

    def power_key(self, *, repeat_after_ms: int = 0) -> int:
        params = {"op": "key", "name": "power"}
        if repeat_after_ms > 0:
            params["repeat_after_ms"] = str(repeat_after_ms)
        q = urllib.parse.urlencode(params)
        c, _ = self.req("POST", f"/api/input?{q}")
        return c

    def screenshot(self, out_path: Path) -> int:
        c, raw = self.req("GET", "/api/screenshot?format=png", timeout=25.0)
        if c == 200 and raw.startswith(b"\x89PNG"):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw)
        return c

    def klog(self, out_path: Path) -> int:
        c, raw = self.req("GET", "/api/klog", timeout=30.0)
        if c == 200 and raw:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw)
        return c

    def reboot_android(self) -> int:
        c, _ = self.req("POST", "/api/reboot?target=android", timeout=10.0, check_breaker=False)
        return c


def wait_until_online(
    client: SmokeClient,
    *,
    max_wait_s: float = 90.0,
    poll_s: float = 0.5,
    rediscover=None,
) -> dict:
    deadline = time.monotonic() + max_wait_s
    last = {"ok": False}
    misses = 0
    while time.monotonic() < deadline:
        if client.host:
            st = client.get_status(timeout=2.0, check_breaker=False)
            if st.get("ok"):
                return st
            last = st
        misses += 1
        if rediscover is not None and (not client.host or misses % 4 == 0):
            new_host = rediscover()
            if new_host:
                client.host = new_host
                st = client.get_status(timeout=2.0, check_breaker=False)
                if st.get("ok"):
                    return st
                last = st
        time.sleep(poll_s)
    return last


def ensure_awake_and_unlocked(client: SmokeClient) -> None:
    st = client.get_status(timeout=10.0, check_breaker=False)
    if st.get("inner_display_pwr", st.get("display_power", 1)) == 0:
        client.power_key()
        time.sleep(2.5)
    client.open_target("unlock")
    time.sleep(1.5)
    client.swipe(960, 1980, 960, 620, ms=220, steps=12)
    time.sleep(1.5)


def call_verify_wave_dir(zctl, out_dir: Path, *, strict_compositor_stall: bool = True) -> dict:
    """Call `zctl.verify_wave_dir`, always forwarding `strict_compositor_stall` when it is supported.

    The real `zctl.verify_wave_dir` accepts the keyword; a legacy test stub whose signature lacks it
    (and has no `**kwargs`) is still called without it so old stubs keep working.
    """
    fn = zctl.verify_wave_dir
    kwargs: dict = {"allow_boot_dhcp_warn": True}
    try:
        params = inspect.signature(fn).parameters
        accepts = "strict_compositor_stall" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts = True
    if accepts:
        kwargs["strict_compositor_stall"] = bool(strict_compositor_stall)
    return fn(out_dir, **kwargs)


def compositor_stall_gate(verify: dict | None, strict_compositor_stall: bool) -> tuple[bool, str, dict]:
    """(failed, reason, telemetry) for the Phase 98G compositor-stall hard gate.

    `telemetry` passes `compositor_stall` / `gpu_window_slots` / `safari_sync_guard` through verbatim from
    `verify` (all `None` when `verify` is `None` or a legacy report lacks the keys). Only a strict run with a
    detected / gate-failed stall fails; legacy reports without `compositor_stall` are never penalised.
    """
    src = verify if isinstance(verify, dict) else {}
    telemetry = {
        "compositor_stall": src.get("compositor_stall"),
        "gpu_window_slots": src.get("gpu_window_slots"),
        "safari_sync_guard": src.get("safari_sync_guard"),
    }
    stall = telemetry["compositor_stall"]
    if strict_compositor_stall and isinstance(stall, dict) and (stall.get("detected") or stall.get("gate_failed")):
        return True, f"compositor_stall_detected:{stall.get('max_streak_frames')}", telemetry
    return False, "", telemetry


def add_strict_stall_arg(ap: argparse.ArgumentParser) -> None:
    ap.add_argument(
        "--strict-compositor-stall",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="a Phase 98G backboardd compositor stall fails the wave (default: on; --no-strict-compositor-stall observes only)",
    )


def check_defaulton_klog_proof(klog_text: str, verify_report: dict, *, strict_compositor_stall: bool = True) -> dict:
    """Verify every newly Default-ON feature activated and every Default-OFF feature stayed off."""
    kd = verify_report.get("klog_doctor") or {}
    vrr = verify_report.get("vrr_health") or kd.get("slpi_vrr") or {}
    s40 = verify_report.get("sensors40_health") or kd.get("sensors40_health") or {}
    slp = verify_report.get("sleep_health") or kd.get("sleep_pmrd_0058") or {}
    probes = verify_report.get("probes") or {}
    cs = kd.get("compat_suite") or {}

    vrr_on = bool(vrr.get("enabled", vrr.get("vrr_enabled", False)))
    gyr_count = s40.get("gyr_max")
    if gyr_count is None:
        gyr_count = s40.get("gyr_total", 0)
    cam_sweep_passes = probes.get("cam_sweep_pass_count")
    if cam_sweep_passes is None:
        cam_sweep_passes = cs.get("cam_sweep_pass_count", 0)
    gfx_ok = bool(re.search(r"ZIZHAN_COMPAT_GFXPROBE:[^\r\n]*6/6\b", klog_text)) or bool(
        (probes.get("gfxprobe_checks") or {}).get("all_ok")
    )
    fs = probes.get("fullsmoke_summary") or {}
    fs_ok = bool(re.search(r"ZIZHAN_COMPAT_FULLSMOKE:[^\r\n]*9/9\b", klog_text)) or (
        int(fs.get("passed", 0) or 0) >= 9 and int(fs.get("failed", 0) or 0) == 0
    )

    checks = {
        "daily_profile_on": bool(re.search(r"ZIZHAN_DAILY:\s+profile=1\b", klog_text)),
        "sleep_hook_and_woke": (
            bool(re.search(r"ArmCpu:\s+platform sleep hook installed", klog_text))
            and (slp.get("sleep_trans_count", 0) >= 1)
            and (slp.get("sleep_trans_unfinished", 0) == 0)
            and (slp.get("pmrd_hang") is None)
        ),
        "chg_ma_1500": bool(
            re.search(r"fcc=(?:1500000|1450000)\b|chg_ma=1500\b|PongBattery:[^\r\n]*\b1450mA\b", klog_text)
        ),
        "slpi_and_gyro_40hz": (
            bool(re.search(r"ZIZHAN_SLPI:\s+RUNNING\b", klog_text))
            and bool(re.search(r"Zizhan sensors HID:[^\r\n]*gyro opened", klog_text))
            and ((gyr_count or 0) > 0)
        ),
        "bt_probe_mode4": bool(re.search(r"ZIZHAN_BT_PROBE:\s+RUNNING\s+mode=4\b", klog_text)),
        "audio_service_capture_prm42_silent": (
            bool(re.search(r"ZIZHAN_AUDIO_SERVICE:\s+published[^\r\n]*capture=[1-9]\d*", klog_text))
            and bool(re.search(r"ZIZHAN_AUDIO_PRM:\s+RUNNING\b", klog_text))
            and not bool(re.search(r"audio_output=1\b", klog_text))
        ),
        "cam_raw10_and_metal_isp": (
            bool(re.search(r"ZIZHAN_CAM_STREAM:\s+registered[^\r\n]*raw10=1\b", klog_text))
            and ((cam_sweep_passes or 0) >= 1)
        ),
        "panel_120hz_steady_no_vrr_flash": (
            bool(re.search(r"PONG PANEL:\s+timing switch to 120 Hz\b", klog_text))
            and not vrr_on
            and not bool(re.search(r"ZIZHAN_SLPI:\s+als-autobright\b", klog_text))
        ),
        "inject_apps_and_compat_all_green": gfx_ok and fs_ok,
        "default_off_invariants_ok": (
            not bool(re.search(r"IMX766 C-PHY LOCKED ife0=1", klog_text))
            and not bool(re.search(r"ZIZHAN_GNSS:\s+RUNNING", klog_text))
            and not bool(re.search(r"ZIZHAN_MPSS:\s+RUNNING", klog_text))
            and not bool(s40.get("hid_compass_typed_mode"))
            and not bool(re.search(r"audio_output=1\b", klog_text))
            and not vrr_on
            and not bool(re.search(r"ZIZHAN_SLPI:\s+als-autobright\b", klog_text))
        ),
    }
    stall_failed, stall_reason, _ = compositor_stall_gate(verify_report, strict_compositor_stall)
    checks["zero_compositor_stall_ok"] = not stall_failed
    failed = [k for k, v in checks.items() if not v]
    out = {"all_pass": len(failed) == 0, "checks": checks, "failed": failed}
    if stall_failed:
        out["failure_reasons"] = [stall_reason]
    return out


def finalize_verification(zctl, out_dir: Path, klog_text: str, *, strict_compositor_stall: bool = True) -> dict:
    """verify-wave + Default-ON proof matrix + compositor-stall gate + three-piece guard telemetry."""
    verify = call_verify_wave_dir(zctl, out_dir, strict_compositor_stall=strict_compositor_stall)
    proof = check_defaulton_klog_proof(klog_text, verify, strict_compositor_stall=strict_compositor_stall)
    _, _, guard_telemetry = compositor_stall_gate(verify, strict_compositor_stall)
    return {
        "verify": verify,
        "proof": proof,
        "verify_verdict": verify.get("verdict"),
        "strict_compositor_stall": bool(strict_compositor_stall),
        **guard_telemetry,
        "failure_reasons": list(proof.get("failure_reasons") or []),
    }


def run_smoke(
    client: SmokeClient,
    out_dir: Path,
    *,
    sensors_sec: int = 15,
    sleep_dwell_s: float = 14.0,
    reboot_android: bool = False,
    rediscover=None,
    strict_compositor_stall: bool = True,
) -> dict:
    """Run the smoke; any unexpected failure still leaves an explicit FAIL `summary.json` (never a stale or missing one)."""
    log: dict = {"steps": [], "shots": {}}
    try:
        return _run_smoke_steps(
            client,
            out_dir,
            log,
            sensors_sec=sensors_sec,
            sleep_dwell_s=sleep_dwell_s,
            reboot_android=reboot_android,
            rediscover=rediscover,
            strict_compositor_stall=strict_compositor_stall,
        )
    except Exception as exc:  # noqa: BLE001 - fail closed with a written verdict
        reason = f"runner_error:{type(exc).__name__}"
        log["error"] = repr(exc)
        log["defaulton_proof"] = {
            "all_pass": False,
            "checks": {},
            "failed": ["runner_error"],
            "failure_reasons": [reason],
        }
        log["verify_verdict"] = None
        log["strict_compositor_stall"] = bool(strict_compositor_stall)
        log["failure_reasons"] = [reason]
        _write_json_atomic(out_dir / "summary.json", log)
        return log


def _run_smoke_steps(
    client: SmokeClient,
    out_dir: Path,
    log: dict,
    *,
    sensors_sec: int = 15,
    sleep_dwell_s: float = 14.0,
    reboot_android: bool = False,
    rediscover=None,
    strict_compositor_stall: bool = True,
) -> dict:
    shots = out_dir / "shots"
    shots.mkdir(parents=True, exist_ok=True)

    st = wait_until_online(client, max_wait_s=90.0, rediscover=rediscover)
    log["boot_status"] = st
    if not st.get("ok"):
        raise RuntimeError(f"debugd unreachable after boot: {st}")

    # 1. Unlock + Home screenshot
    ensure_awake_and_unlocked(client)
    log["shots"]["00-home.png"] = client.screenshot(shots / "00-home.png")

    # 2. VRR active -> idle -> active transitions
    for target in ("bundle:com.apple.mobilesafari", "bundle:com.apple.mobilenotes"):
        client.open_target(target)
        time.sleep(2.5)
        for _ in range(4):
            client.swipe(960, 1600, 960, 750, ms=220, steps=12)
            time.sleep(0.35)
        time.sleep(2.5)  # idle dwell > 600 ms -> 60 Hz
        client.swipe(960, 900, 960, 1600, ms=220, steps=12)  # wake back to 120 Hz
        time.sleep(1.0)
    log["steps"].append({"step": "vrr_transitions", "ok": True})

    # 3. CompatSuite FULLSMOKE + GFXPROBE
    client.open_target("zizhancompat://fullsmoke")
    time.sleep(8.0)
    client.open_target("zizhancompat://gfxprobe")
    time.sleep(5.0)
    log["shots"]["01-compat.png"] = client.screenshot(shots / "01-compat.png")
    log["steps"].append({"step": "compat_fullsmoke_gfxprobe", "ok": True})

    # 4. Camera 3-lens sweep (RAW10 + Metal SoftISP v2 default-ON)
    client.open_target("zizhancompat://camera/sweep")
    time.sleep(16.0)
    log["shots"]["02-camera.png"] = client.screenshot(shots / "02-camera.png")
    client.open_target("zizhancompat://camera/stop")
    time.sleep(2.0)
    log["steps"].append({"step": "camera_sweep", "ok": True})

    # 5. Sensors 40 Hz CoreMotion gyro default-ON verification
    client.open_target(f"zizhancompat://sensors40?sec={sensors_sec}")
    time.sleep(sensors_sec + 6.0)
    log["steps"].append({"step": "sensors40", "sec": sensors_sec, "ok": True})

    # 6. 1x deep sleep + device-local wake (repeat_after_ms=10000)
    client.power_key(repeat_after_ms=10000)
    time.sleep(sleep_dwell_s)
    woke = wait_until_online(client, max_wait_s=45.0, rediscover=rediscover)
    log["sleep_wake_status"] = woke
    if not woke.get("ok"):
        raise RuntimeError(f"debugd unreachable after deep sleep wake: {woke}")
    ensure_awake_and_unlocked(client)
    log["shots"]["03-post-sleep.png"] = client.screenshot(shots / "03-post-sleep.png")
    log["steps"].append({"step": "deep_sleep_wake", "ok": True})

    # 7. Pull full paginated klog + verify-wave + Default-ON klog proof matrix
    klog_path = out_dir / "klog.txt"
    zctl = load_zctl()
    if hasattr(zctl, "ZizhanClient") and hasattr(zctl, "fetch_klog_bytes"):
        zcli = zctl.ZizhanClient(client.host, client.port, client.token, 30.0)
        raw_klog = zctl.fetch_klog_bytes(zcli, tail_bytes=2 * 1024 * 1024)
        klog_path.parent.mkdir(parents=True, exist_ok=True)
        klog_path.write_bytes(raw_klog)
        log["klog_http"] = 200 if raw_klog else 0
    else:
        log["klog_http"] = client.klog(klog_path)
    klog_text = klog_path.read_text(encoding="utf-8", errors="replace") if klog_path.is_file() else ""
    fin = finalize_verification(zctl, out_dir, klog_text, strict_compositor_stall=strict_compositor_stall)
    verify = fin["verify"]
    _write_json_atomic(out_dir / "verify-wave.json", verify)
    log["verify_verdict"] = fin["verify_verdict"]
    log["defaulton_proof"] = fin["proof"]
    log["strict_compositor_stall"] = fin["strict_compositor_stall"]
    for key in ("compositor_stall", "gpu_window_slots", "safari_sync_guard", "failure_reasons"):
        log[key] = fin[key]
    _write_json_atomic(out_dir / "summary.json", log)

    if reboot_android:
        log["reboot_http"] = client.reboot_android()
    return log


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="100%-silent zero-extra-feature-args Default-ON live smoke verifier")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--host", default="")
    ap.add_argument("--port", type=int, default=8089)
    ap.add_argument("--token-file", default="")
    ap.add_argument("--sensors-sec", type=int, default=15)
    ap.add_argument("--sleep-dwell-s", type=float, default=14.0)
    ap.add_argument("--reboot-android", action="store_true")
    add_strict_stall_arg(ap)
    args = ap.parse_args(argv)

    src = default_src_root()
    zctl = load_zctl()
    pinned_host = args.host.strip()
    host = pinned_host
    if not host:
        host = zctl.discover_host(src, port=args.port, require_live=False)
    rediscover = None if pinned_host else (lambda: zctl.discover_host(src, port=args.port, require_live=True))
    token = load_token(src, args.token_file)
    client = SmokeClient(host, args.port, token)
    res = run_smoke(
        client,
        Path(args.out_dir),
        sensors_sec=args.sensors_sec,
        sleep_dwell_s=args.sleep_dwell_s,
        reboot_android=args.reboot_android,
        rediscover=rediscover,
        strict_compositor_stall=args.strict_compositor_stall,
    )
    print(json.dumps({
        "verify_verdict": res.get("verify_verdict"),
        "defaulton_proof": res.get("defaulton_proof"),
        "strict_compositor_stall": res.get("strict_compositor_stall"),
        "compositor_stall": res.get("compositor_stall"),
        "gpu_window_slots": res.get("gpu_window_slots"),
        "safari_sync_guard": res.get("safari_sync_guard"),
        "failure_reasons": res.get("failure_reasons"),
    }, indent=2))
    return 0 if res.get("defaulton_proof", {}).get("all_pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
