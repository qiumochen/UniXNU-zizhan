#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-175 / DU-723: 100%-silent 10-minute dynamic VRR (pong_vrr=1) live verification runner.

Exercises alternating active UI scrolling/app-switching (120 Hz) and idle dwell (60 Hz)
across ~10 minutes (default 10 x 60s rounds) plus periodic deep sleep/wake, then pulls
klog.txt and verifies PONG VRR health via zctl.py verify-wave (vrr_health: enabled=true,
to60_max>0, to120_max>0, skips_max==0, errors==0).

Safety invariants:
  - 100% silent unattended only (zero audio/haptics triggers).
  - Circuit-breaks after 3 consecutive connection failures.
  - Zero hardcoded user paths or LAN IPs.
"""
from __future__ import annotations

import argparse
import http.client
import importlib.util
import inspect
import json
import os
from pathlib import Path
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

WT = Path(__file__).resolve().parents[3]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _write_json_atomic(path: Path, obj: object) -> None:
    """Same-directory temp file + os.replace: a kill/timeout mid-write never leaves a truncated summary."""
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

VRR_APPS: tuple[str, ...] = (
    "bundle:com.apple.mobilesafari",
    "bundle:com.apple.mobilenotes",
    "bundle:com.apple.Preferences",
    "bundle:tv.danmaku.bilianime",
    "bundle:com.apple.mobileslideshow",
)


def default_src_root() -> Path:
    return Path(os.environ.get("ZIZHAN_SRC", str(Path.home() / "zizhan")))


def load_token(src: Path, token_file: str = "") -> str:
    tf = Path(token_file) if token_file else (src / "work/.zizhan-dbg-token")
    if tf.is_file():
        return tf.read_text(encoding="utf-8").strip()
    return ""


def load_zctl():
    spec = importlib.util.spec_from_file_location("zctl_vrr10", WT / "tools/zizhan/mac/zctl.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class VrrClient:
    """Bounded HTTP client to zizhan-debugd :8089 with 3-failure circuit breaker."""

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
            # A response only counts as a success after the full body arrives: resetting the
            # breaker when the headers arrive would hide a device that always drops mid-body.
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
            # IncompleteRead / BadStatusLine / ... are not OSError, but still mean the
            # connection failed and must feed the circuit breaker instead of crashing the wave.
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

    def shot(self, dest: Path, *, scale: int = 2) -> int:
        q = urllib.parse.urlencode({"panel": "inner", "scale": str(scale), "format": "png"})
        c, data = self.req("GET", f"/api/screenshot?{q}", timeout=20.0)
        if c == 200 and data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 64:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return len(data)
        return 0

    def pull_klog(self, dest: Path) -> int:
        chunks: list[bytes] = []
        seq = 0
        for _ in range(256):
            r = urllib.request.Request(
                f"http://{self.host}:{self.port}/api/klog?since={seq}&max=65536",
                headers={"Authorization": f"Bearer {self.token}", "Connection": "close"},
                method="GET",
            )
            try:
                with OPENER.open(r, timeout=15.0) as resp:
                    data = resp.read()
                    ns = resp.headers.get("X-Zizhan-Next-Seq")
                    if data:
                        chunks.append(data)
                    if not data or not ns or int(ns) <= seq:
                        break
                    seq = int(ns)
            except (OSError, http.client.HTTPException):
                break
        blob = b"".join(chunks)
        dest.write_bytes(blob)
        return len(blob)


def wait_debugd_ready(cli: VrrClient, initial_wait_s: float = 30.0, rediscover=None) -> dict:
    """Poll /api/status up to initial_wait_s after boot before arming the 3x circuit breaker."""
    dl = time.monotonic() + max(0.0, initial_wait_s)
    st: dict = {"ok": False}
    misses = 0
    while True:
        if cli.host:
            st = cli.get_status(timeout=3.0, check_breaker=False)
            if st.get("uptime_ms") is not None:
                cli.consec_fail = 0
                return st
        misses += 1
        if rediscover is not None and (not cli.host or misses % 4 == 0):
            new_host = rediscover()
            if new_host:
                cli.host = new_host
                st = cli.get_status(timeout=3.0, check_breaker=False)
                if st.get("uptime_ms") is not None:
                    cli.consec_fail = 0
                    return st
        if time.monotonic() >= dl:
            return st
        time.sleep(min(1.0, max(0.05, dl - time.monotonic())))


def ensure_unlocked(cli: VrrClient, settle_s: float = 1.5) -> dict:
    """Wake display if off and always dismiss SpringBoard lock screen via unlock + swipe."""
    st = cli.get_status()
    if st.get("inner_display_pwr", st.get("display_power", 1)) == 0:
        cli.open_target("wake")
        if settle_s > 0:
            time.sleep(min(1.5, settle_s))
    cli.open_target("unlock")
    if settle_s > 0:
        time.sleep(min(1.0, settle_s))
    cli.swipe(1080, 1850, 1080, 400, ms=220, steps=12)
    if settle_s > 0:
        time.sleep(min(1.0, settle_s))
    return cli.get_status()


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


def run_wave_vrr10(
    cli: VrrClient,
    out_dir: Path,
    *,
    rounds: int = 10,
    idle_dwell_s: float = 3.0,
    active_swipes: int = 4,
    sleep_every: int = 5,
    sleep_s: float = 10.0,
    reboot_android: bool = False,
    strict_compositor_stall: bool = True,
) -> dict:
    """Run the wave; an unexpected runner error still leaves an explicit FAIL `summary.json`."""
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    series: list[dict[str, object]] = []
    abort_reason = ""
    klog_bytes = 0
    try:
        return _run_wave_vrr10_steps(
            cli,
            out_dir,
            shots_dir,
            series,
            t0=t0,
            rounds=rounds,
            idle_dwell_s=idle_dwell_s,
            active_swipes=active_swipes,
            sleep_every=sleep_every,
            sleep_s=sleep_s,
            reboot_android=reboot_android,
            strict_compositor_stall=strict_compositor_stall,
        )
    except Exception as exc:  # noqa: BLE001 - fail closed with a written verdict
        rep = {
            "schema": "zizhan-wave-vrr10-v1",
            "wave": out_dir.name,
            "rounds_completed": len(series),
            "rounds_target": rounds,
            "klog_bytes": klog_bytes,
            "vrr_health": None,
            "strict_compositor_stall": bool(strict_compositor_stall),
            "compositor_stall": None,
            "gpu_window_slots": None,
            "safari_sync_guard": None,
            "failure_reasons": [f"runner_error:{type(exc).__name__}"],
            "abort_reason": f"runner_error:{type(exc).__name__}",
            "error": repr(exc),
            "elapsed_s": round(time.monotonic() - t0, 2),
            "series": series,
            "ok": False,
        }
        _write_json_atomic(out_dir / "summary.json", rep)
        return rep


def _run_wave_vrr10_steps(
    cli: VrrClient,
    out_dir: Path,
    shots_dir: Path,
    series: list[dict[str, object]],
    *,
    t0: float,
    rounds: int,
    idle_dwell_s: float,
    active_swipes: int,
    sleep_every: int,
    sleep_s: float,
    reboot_android: bool,
    strict_compositor_stall: bool,
) -> dict:
    cli.req("POST", "/api/keepalive?seconds=1800")
    ensure_unlocked(cli, settle_s=min(1.5, idle_dwell_s))
    abort_reason = ""

    for r in range(1, rounds + 1):
        app = VRR_APPS[(r - 1) % len(VRR_APPS)]
        cli.open_target(app)
        # Active scroll burst -> triggers 60 -> 120 Hz promotion
        for s in range(active_swipes):
            if s % 2 == 0:
                cli.swipe(1080, 1400, 1080, 500)
            else:
                cli.swipe(1080, 500, 1080, 1400)
            if idle_dwell_s > 0:
                time.sleep(min(0.6, idle_dwell_s * 0.25))
        # Idle dwell (>600 ms) -> triggers 120 -> 60 Hz drop
        if idle_dwell_s > 0:
            time.sleep(idle_dwell_s)
        st = cli.get_status()
        if st.get("uptime_ms") is None:
            abort_reason = f"disconnect_round_{r}"
            break
        if r in (1, rounds // 2, rounds):
            cli.shot(shots_dir / f"vrr-r{r:02d}.png")
        reconn_s = 0.0
        if sleep_every > 0 and (r % sleep_every == 0):
            repeat_ms = max(1000, min(15000, int(round(max(1.0, sleep_s) * 1000.0))))
            cli.req("POST", f"/api/input?op=key&name=power&ms=80&repeat_after_ms={repeat_ms}")
            if sleep_s > 0:
                time.sleep(sleep_s + 1.5)
            wt0 = time.monotonic()
            reconn_s = -1.0
            dl = time.monotonic() + max(5.0, sleep_s + 15.0)
            while time.monotonic() < dl:
                sw = cli.get_status(timeout=5.0, check_breaker=False)
                if sw.get("uptime_ms") is not None:
                    reconn_s = round(time.monotonic() - wt0, 3)
                    break
                time.sleep(min(1.0, max(0.05, idle_dwell_s * 0.1)))
            if reconn_s < 0:
                abort_reason = f"sleep_reconnect_lost_round_{r}"
                break
            cli.consec_fail = 0
            ensure_unlocked(cli, settle_s=min(1.0, idle_dwell_s))
        series.append({
            "round": r,
            "app": app,
            "batt_mv": st.get("batt_mv"),
            "cpu_thermal_lvl": st.get("cpu_thermal_lvl"),
            "reconn_s": reconn_s,
        })

    klog_bytes = 0
    if not abort_reason:
        klog_bytes = cli.pull_klog(out_dir / "klog.txt")
        if reboot_android:
            cli.req("POST", "/api/reboot?target=android", check_breaker=False)

    zctl = load_zctl()
    verify = (
        call_verify_wave_dir(zctl, out_dir, strict_compositor_stall=strict_compositor_stall) if klog_bytes > 0 else None
    )
    stall_failed, stall_reason, guard_telemetry = compositor_stall_gate(verify, strict_compositor_stall)
    vrr_h = (verify or {}).get("vrr_health") if isinstance(verify, dict) else None
    rep = {
        "schema": "zizhan-wave-vrr10-v1",
        "wave": out_dir.name,
        "rounds_completed": len(series),
        "rounds_target": rounds,
        "klog_bytes": klog_bytes,
        "vrr_health": vrr_h,
        "strict_compositor_stall": bool(strict_compositor_stall),
        **guard_telemetry,
        "failure_reasons": [stall_reason] if stall_failed else [],
        "abort_reason": abort_reason,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "series": series,
        "ok": (
            not abort_reason
            and len(series) == rounds
            and klog_bytes > 0
            and isinstance(vrr_h, dict)
            and bool(vrr_h.get("enabled"))
            and int(vrr_h.get("to60_max") or 0) > 0
            and int(vrr_h.get("to120_max") or 0) > 0
            and int(vrr_h.get("skips_max") or 0) == 0
            and int(vrr_h.get("errors") or 0) == 0
            and not stall_failed
        ),
    }
    _write_json_atomic(out_dir / "summary.json", rep)
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DU-175 / DU-723 10-minute silent VRR (pong_vrr=1) verifier")
    ap.add_argument("--host", default="")
    ap.add_argument("--port", type=int, default=8089)
    ap.add_argument("--token-file", default="")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--idle-dwell-s", type=float, default=3.0)
    ap.add_argument("--active-swipes", type=int, default=4)
    ap.add_argument("--sleep-every", type=int, default=5)
    ap.add_argument("--sleep-s", type=float, default=10.0)
    ap.add_argument("--initial-wait-s", type=float, default=30.0)
    ap.add_argument("--reboot-android", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    add_strict_stall_arg(ap)
    args = ap.parse_args(argv)

    src = default_src_root()
    out_dir = Path(args.out_dir) if args.out_dir else (src / "work/ipa-compat-1210/wave-vrr10-v24")
    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "schema": "zizhan-wave-vrr10-v1",
            "dry_run": True,
            "rounds": args.rounds,
            "strict_compositor_stall": args.strict_compositor_stall,
            "out_dir": str(out_dir),
        }))
        return 0

    zctl = load_zctl()
    pinned_host = args.host.strip()
    host = pinned_host or zctl.discover_host(src, port=args.port, require_live=False)
    rediscover = None if pinned_host else (lambda: zctl.discover_host(src, port=args.port, require_live=True))
    token = load_token(src, args.token_file)
    cli = VrrClient(host, args.port, token)
    if args.initial_wait_s > 0:
        wait_debugd_ready(cli, initial_wait_s=args.initial_wait_s, rediscover=rediscover)
    out_dir.mkdir(parents=True, exist_ok=True)
    rep = run_wave_vrr10(
        cli,
        out_dir,
        rounds=args.rounds,
        idle_dwell_s=args.idle_dwell_s,
        active_swipes=args.active_swipes,
        sleep_every=args.sleep_every,
        sleep_s=args.sleep_s,
        reboot_android=bool(args.reboot_android),
        strict_compositor_stall=args.strict_compositor_stall,
    )
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0 if rep.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
