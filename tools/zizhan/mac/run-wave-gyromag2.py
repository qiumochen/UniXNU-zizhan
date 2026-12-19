#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-543 / DU-599 / DU-734: 100%-silent CoreMotion 40 Hz typed-compass (`zizhan_hid_gyro_mag=2`) runner.

Exercises `zizhancompat://sensors40?sec=20` (with an optional mid-run deep sleep/wake cycle)
on `out/phase45-v24-gyromag2-silent`, captures unlocked screenshots and full `klog.txt`,
and summarizes `sensors40_health` (`acc_max`, `gyr_max`, `mag_max`, `dm_max`, `post_resumed`)
via `zctl.py verify-wave`.

Safety invariants:
  - 100% silent unattended only (zero audio/haptics triggers).
  - Unconditionally unlocks SpringBoard (`open unlock` + upward swipe) before UI actions.
  - Circuit-breaks after 3 consecutive connection failures.
  - Zero hardcoded user paths or LAN IPs.
"""
from __future__ import annotations

import argparse
import importlib.util
import inspect
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

WT = Path(__file__).resolve().parents[3]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def default_src_root() -> Path:
    return Path(os.environ.get("ZIZHAN_SRC", str(Path.home() / "zizhan")))


def load_token(src: Path, token_file: str = "") -> str:
    tf = Path(token_file) if token_file else (src / "work/.zizhan-dbg-token")
    if tf.is_file():
        return tf.read_text(encoding="utf-8").strip()
    return ""


def load_zctl():
    spec = importlib.util.spec_from_file_location("zctl_gm2", WT / "tools/zizhan/mac/zctl.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GyroMagClient:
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
                self.consec_fail = 0
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            self.consec_fail = 0
            return e.code, e.read()
        except OSError as e:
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
        if c == 200 and len(data) > 512:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        return c

    def power_sleep_wake(self, sleep_s: int) -> int:
        ms = max(1000, min(15000, int(sleep_s) * 1000))
        q = urllib.parse.urlencode({"op": "key", "name": "power", "ms": "80", "repeat_after_ms": str(ms)})
        c, _ = self.req("POST", f"/api/input?{q}")
        return c

    def pull_klog(self, dest: Path, *, max_bytes: int = 4 * 1024 * 1024) -> int:
        since = 0
        chunks: list[bytes] = []
        total = 0
        while total < max_bytes:
            url = f"http://{self.host}:{self.port}/api/klog?since={since}&zone=0&max=65536"
            req = urllib.request.Request(url, method="GET")
            if self.token:
                req.add_header("Authorization", f"Bearer {self.token}")
            try:
                with OPENER.open(req, timeout=15.0) as resp:
                    raw = resp.read()
                    next_seq_hdr = resp.headers.get("X-Zizhan-Next-Seq")
            except Exception:
                break
            if not raw:
                break
            chunks.append(raw)
            total += len(raw)
            if next_seq_hdr and next_seq_hdr.isdigit():
                nxt = int(next_seq_hdr)
                if nxt <= since:
                    break
                since = nxt
            else:
                since += len(raw)
            if len(raw) < 65536:
                break
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"".join(chunks))
        return total

    def reboot_android(self) -> int:
        c, _ = self.req("POST", "/api/reboot?target=android", timeout=10.0, check_breaker=False)
        return c


def wait_debugd_ready(client: GyroMagClient, initial_wait_s: float = 30.0, rediscover=None) -> dict:
    deadline = time.monotonic() + max(0.0, initial_wait_s)
    last_st: dict = {"ok": False}
    misses = 0
    while True:
        if client.host:
            st = client.get_status(timeout=3.0, check_breaker=False)
            if st.get("ok"):
                client.consec_fail = 0
                return st
            last_st = st
        misses += 1
        if rediscover is not None and (not client.host or misses % 4 == 0):
            new_host = rediscover()
            if new_host:
                client.host = new_host
                st = client.get_status(timeout=3.0, check_breaker=False)
                if st.get("ok"):
                    client.consec_fail = 0
                    return st
                last_st = st
        if time.monotonic() >= deadline:
            break
        time.sleep(1.0)
    return last_st


def ensure_unlocked(client: GyroMagClient) -> None:
    st = client.get_status()
    if st.get("inner_display_pwr", st.get("display_power", 1)) == 0:
        client.open_target("wake")
        time.sleep(1.0)
    client.open_target("unlock")
    time.sleep(0.8)
    client.swipe(1080, 1850, 1080, 400, ms=220, steps=12)
    time.sleep(1.0)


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


def run_wave_gyromag2(
    client: GyroMagClient,
    out_dir: Path,
    *,
    sample_sec: int = 20,
    sleep_s: int = 8,
    initial_wait_s: float = 30.0,
    reboot_android: bool = False,
    rediscover=None,
    strict_compositor_stall: bool = True,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    shots = out_dir / "shots"
    shots.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()

    st0 = wait_debugd_ready(client, initial_wait_s=initial_wait_s, rediscover=rediscover)
    if not st0.get("ok"):
        raise RuntimeError(f"debugd_not_ready_after_{initial_wait_s}s:{st0}")
    ensure_unlocked(client)
    client.shot(shots / "01-unlocked.png")

    # Kick off 40 Hz CoreMotion (accel/gyro/mag/deviceMotion) subscription
    client.open_target(f"zizhancompat://sensors40?sec={sample_sec}")
    time.sleep(min(6.0, max(2.0, sample_sec / 3.0)))
    client.shot(shots / "02-sensors40-active.png")

    # Mid-run brief deep sleep/wake to test post_resumed recovery
    sleep_ok = False
    if sleep_s > 0:
        client.power_sleep_wake(sleep_s)
        time.sleep(sleep_s + 2.5)
        for _ in range(12):
            st = client.get_status(timeout=5.0, check_breaker=False)
            if st.get("ok"):
                client.consec_fail = 0
                sleep_ok = True
                break
            time.sleep(1.5)
        ensure_unlocked(client)

    rem = max(3.0, float(sample_sec) - (time.monotonic() - t0) + 6.0)
    time.sleep(min(rem, float(sample_sec) + 4.0))
    client.shot(shots / "03-sensors40-done.png")

    klog_bytes = client.pull_klog(out_dir / "klog.txt")
    zctl = load_zctl()
    verify = call_verify_wave_dir(zctl, out_dir, strict_compositor_stall=strict_compositor_stall)
    stall_failed, stall_reason, guard_telemetry = compositor_stall_gate(verify, strict_compositor_stall)
    verify_verdict = str((verify or {}).get("verdict") or "UNKNOWN")
    failure_reasons = [stall_reason] if stall_failed else []
    if verify_verdict not in ("PASS", "PASS_WITH_WARNINGS"):
        failure_reasons.insert(0, f"verify_verdict:{verify_verdict}")

    summary = {
        "schema": "zizhan-wave-gyromag2-v1",
        "elapsed_s": round(time.monotonic() - t0, 2),
        "sample_sec": sample_sec,
        "sleep_s": sleep_s,
        "sleep_reconnected": sleep_ok,
        "klog_bytes": klog_bytes,
        "verify": verify,
        "strict_compositor_stall": bool(strict_compositor_stall),
        **guard_telemetry,
        "verdict": "FAIL" if stall_failed else verify_verdict,
        "failure_reasons": failure_reasons,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if reboot_android:
        client.reboot_android()
    return summary


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="100%-silent CoreMotion 40 Hz typed-compass wave runner (DU-543/599/734)")
    p.add_argument("--host", default="", help="iPadOS debugd IP (auto-discovered via zctl if omitted)")
    p.add_argument("--port", type=int, default=8089)
    p.add_argument("--token-file", default="")
    p.add_argument("--out-dir", default="")
    p.add_argument("--sample-sec", type=int, default=20)
    p.add_argument("--sleep-s", type=int, default=8)
    p.add_argument("--initial-wait-s", type=float, default=30.0)
    p.add_argument("--reboot-android", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    add_strict_stall_arg(p)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    src = default_src_root()
    out_dir = Path(args.out_dir) if args.out_dir else (src / "work/ipa-compat-1210/wave-gyromag2-v24")
    if args.dry_run:
        print(json.dumps({
            "ok": True,
            "schema": "zizhan-wave-gyromag2-v1",
            "dry_run": True,
            "sample_sec": args.sample_sec,
            "sleep_s": args.sleep_s,
            "strict_compositor_stall": args.strict_compositor_stall,
            "out_dir": str(out_dir),
        }, ensure_ascii=False))
        return 0
    token = load_token(src, args.token_file)
    if not token:
        raise SystemExit("missing debugd token")
    zctl = load_zctl()
    pinned_host = args.host.strip()
    host = pinned_host or zctl.discover_host(src, port=args.port, require_live=False)
    rediscover = None if pinned_host else (lambda: zctl.discover_host(src, port=args.port, require_live=True))
    client = GyroMagClient(host, args.port, token)
    summary = run_wave_gyromag2(
        client,
        out_dir,
        sample_sec=args.sample_sec,
        sleep_s=args.sleep_s,
        initial_wait_s=args.initial_wait_s,
        reboot_android=args.reboot_android,
        rediscover=rediscover,
        strict_compositor_stall=args.strict_compositor_stall,
    )
    verdict = str(summary.get("verdict") or "UNKNOWN")
    s40 = (summary.get("verify") or {}).get("sensors40_health") or {}
    print(f"wave-gyromag2 DONE: verdict={verdict} klog={summary['klog_bytes']}B sensors40={s40}")
    return 0 if verdict in ("PASS", "PASS_WITH_WARNINGS") else 1


if __name__ == "__main__":
    raise SystemExit(main())
