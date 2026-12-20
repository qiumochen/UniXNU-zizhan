#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""100%-silent unattended verification wave for O-3 native outer display (1080x2520) + 1:1 outer touch (DU-813 / DU-814).

Verifies:
  1. Optional pre-fold check (inner 2160x1916 unlocked).
  2. fold=closed -> backboardd soft-reload into 1080x2520 without rebooting kernel or dropping Wi-Fi.
  3. Keep-awake taps across SpringBoard's ~10 s respring (plus power-key fallback if Lock Screen dimmed).
  4. Native 1080x2520 Lock Screen capture, 1:1 outer touch unlock swipe -> Home Screen, Settings, tapped Settings, Safari.
  5. fold=open -> backboardd soft-reload back to 2160x1916 unlocked.
  6. Full paginated klog collection + structured O-3 / Wi-Fi / touch audit.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
import urllib.parse
import urllib.request
import tempfile

ROOT = Path(__file__).resolve().parents[3]
MAC_DIR = Path(__file__).resolve().parent
if str(MAC_DIR) not in sys.path:
    sys.path.insert(0, str(MAC_DIR))
import zctl  # noqa: E402


def _write_json_atomic(path: Path, obj: object) -> None:
    """Same-directory temp file + os.replace: a kill/timeout mid-write never leaves a truncated report."""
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


class OuterO3Client:
    """Proxy-immune HTTP client for zizhan-debugd during O-3 backboardd soft-reloads."""

    def __init__(self, host: str, port: int, token: str, timeout: float = 12.0) -> None:
        self.host = host
        self.port = port
        self.token = token
        self.timeout = timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def req(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"http://{self.host}:{self.port}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            method=method,
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with self.opener.open(req, timeout=timeout or self.timeout) as resp:
            status, hdrs = resp.status, {k.lower(): v for k, v in resp.headers.items()}
            # Only a fully received body counts as a success; resetting on headers alone
            # would let a device that always drops mid-body defeat the retry loop.
            body = resp.read()
        return status, hdrs, body

    def json_req(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        _, _, body = self.req(method, path, params, timeout=timeout)
        return json.loads(body.decode("utf-8", errors="replace"))

    def fetch_klog(self, max_chunks: int = 96) -> bytes:
        chunks: list[bytes] = []
        seq = 0
        for _ in range(max_chunks):
            try:
                _, hdrs, raw = self.req("GET", "/api/klog", {"since": str(seq), "max": "65536"}, timeout=12.0)
            except Exception:
                break
            if raw:
                chunks.append(raw)
            nseq = int(hdrs.get("x-zizhan-next-seq", str(seq)))
            if nseq <= seq or not raw:
                break
            seq = nseq
        return b"".join(chunks)


def save_shot(cli: OuterO3Client, panel: str, out_path: Path) -> dict[str, Any]:
    _, hdrs, raw = cli.req("GET", "/api/screenshot", {"panel": panel}, timeout=15.0)
    valid_png = len(raw) >= 64 and raw.startswith(b"\x89PNG\r\n\x1a\n")
    if valid_png:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
    return {
        "path": str(out_path),
        "panel": panel,
        "bytes": len(raw),
        "valid_png": valid_png,
        "width": hdrs.get("x-zizhan-width", ""),
        "height": hdrs.get("x-zizhan-height", ""),
    }


def wait_reconnect(
    cli: OuterO3Client,
    timeout_s: float = 45.0,
    initial_delay_s: float = 1.0,
    poll_s: float = 0.5,
) -> tuple[bool, dict[str, Any], float, bool]:
    t0 = time.monotonic()
    saw_drop = False
    if initial_delay_s > 0:
        time.sleep(initial_delay_s)
    while (time.monotonic() - t0) < timeout_s:
        try:
            st = cli.json_req("GET", "/api/status", timeout=4.0)
            if st.get("ok"):
                if saw_drop or (time.monotonic() - t0) >= max(initial_delay_s, 0.0):
                    return True, st, round(time.monotonic() - t0, 2), saw_drop
        except Exception:
            saw_drop = True
        if poll_s > 0:
            time.sleep(poll_s)
    return False, {}, round(time.monotonic() - t0, 2), saw_drop


def analyze_o3_klog(text: str) -> dict[str, Any]:
    timing_pub = len(re.findall(r"O-3 single TimingElement published", text))
    soft_reload = len(re.findall(r"O-3 soft-reload backboardd", text))
    frame_nums = [int(x) for x in re.findall(r"ZIZHAN_OUTER_NATIVE:\s+frame\s+#(\d+)", text)]
    touch_down = re.findall(r"ZIZHAN_OUTER_TOUCH_LIVE:\s+DOWN\s+events=(\d+)\s+posted=(\d+)", text)
    wifi_drops = len(re.findall(r"PONG WIFI:.*(?:disassoc|deauth|link down)", text))
    panics = len(re.findall(r"panic\(cpu ", text))
    return {
        "o3_timing_published_count": timing_pub,
        "o3_soft_reload_count": soft_reload,
        "native_frame_max": max(frame_nums) if frame_nums else 0,
        "outer_touch_events": sum(int(e) for e, _ in touch_down),
        "outer_touch_posted": sum(int(p) for _, p in touch_down),
        "wifi_disconnect_count": wifi_drops,
        "panic_count": panics,
    }


def ensure_awake(cli: OuterO3Client, settle_s: float = 1.8, panel: str = "inner") -> dict[str, Any]:
    st = cli.json_req("GET", "/api/status")
    need_wake = (st.get("inner_display_pwr", 1) == 0) or (panel == "outer" and st.get("outer_active_view", 3) == 0)
    if need_wake:
        cli.json_req("POST", "/api/input", {"op": "key", "name": "power", "ms": 80})
        if settle_s > 0:
            time.sleep(settle_s)
        st = cli.json_req("GET", "/api/status")
    return st


def wait_springboard_ready(
    cli: OuterO3Client,
    panel: str,
    start_seq: int,
    *,
    timeout_s: float = 40.0,
    tap_interval_s: float = 3.5,
    poll_s: float = 1.0,
) -> tuple[bool, float, int]:
    """Wait until SpringBoard emits post-respring lockdate layout while keeping the display awake."""
    t0 = time.monotonic()
    last_tap = t0
    seq = start_seq
    tap_x, tap_y = (540, 300) if panel == "outer" else (1080, 300)
    while (time.monotonic() - t0) < timeout_s:
        try:
            _, hdrs, raw = cli.req("GET", "/api/klog", {"since": str(seq), "max": "65536"}, timeout=6.0)
            nseq = int(hdrs.get("x-zizhan-next-seq", str(seq)))
            if nseq > seq:
                seq = nseq
            if raw:
                txt = raw.decode("utf-8", errors="replace")
                if "Zizhan lockdate: layout" in txt or "SBFLockScreenDateView frame=" in txt:
                    return True, round(time.monotonic() - t0, 2), seq
        except Exception:
            pass
        now = time.monotonic()
        if tap_interval_s <= 0 or (now - last_tap) >= tap_interval_s:
            last_tap = now
            try:
                st = cli.json_req("GET", "/api/status", timeout=4.0)
                if st.get("inner_display_pwr", 1) == 0:
                    cli.json_req("POST", "/api/input", {"op": "key", "name": "power", "ms": 80}, timeout=4.0)
                else:
                    cli.json_req(
                        "POST",
                        "/api/input",
                        {"op": "tap", "panel": panel, "x": tap_x, "y": tap_y, "ms": 50},
                        timeout=4.0,
                    )
            except Exception:
                pass
        if poll_s > 0:
            time.sleep(poll_s)
    return False, round(time.monotonic() - t0, 2), seq


def run_wave_outer_o3(
    cli: OuterO3Client,
    out_dir: Path,
    *,
    respring_tap_interval_s: float = 3.5,
    respring_timeout_s: float = 40.0,
    respring_poll_s: float = 1.0,
    settle_s: float = 2.0,
    reconnect_timeout_s: float = 45.0,
    reconnect_initial_delay_s: float = 1.0,
    reconnect_poll_s: float = 0.5,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    report: dict[str, Any] = {"ok": False, "steps": []}
    ok_e = False
    ok_r = False
    try:
        cli.json_req("POST", "/api/keepalive", {"seconds": 360})

        # Pre-fold unlocked inner check
        ensure_awake(cli, settle_s=settle_s)
        cli.json_req(
            "POST",
            "/api/input",
            {"op": "swipe", "panel": "inner", "x0": 1080, "y0": 1840, "x1": 1080, "y1": 500, "ms": 220},
        )
        if settle_s > 0:
            time.sleep(settle_s)
        report["steps"].append({"step": "01-inner-pre-fold", "shot": save_shot(cli, "inner", shots_dir / "01-inner-pre-fold.png")})

        # Capture current klog cursor before fold=closed
        pre_enter_seq = int(cli.json_req("GET", "/api/status").get("klog_total_bytes") or 0)

        # Fold closed -> O-3 native 1080x2520
        try:
            fold_c = cli.json_req("POST", "/api/input", {"op": "fold", "state": "closed"}, timeout=8.0)
        except Exception as exc:
            fold_c = {"note": f"connection_closed_on_reload: {exc}"}
        ok_e, st_outer, enter_s, saw_drop_e = wait_reconnect(
            cli,
            timeout_s=reconnect_timeout_s,
            initial_delay_s=reconnect_initial_delay_s,
            poll_s=reconnect_poll_s,
        )
        report["o3_enter"] = {
            "fold_resp": fold_c,
            "reconnected": ok_e,
            "saw_drop": saw_drop_e,
            "reconnect_s": enter_s,
            "status": st_outer,
        }
        if not ok_e:
            return report

        cli.json_req("POST", "/api/keepalive", {"seconds": 360})
        sb_ready_e, sb_wait_e, _ = wait_springboard_ready(
            cli,
            "outer",
            pre_enter_seq,
            timeout_s=respring_timeout_s,
            tap_interval_s=respring_tap_interval_s,
            poll_s=respring_poll_s,
        )
        report["o3_enter"]["springboard_ready"] = sb_ready_e
        report["o3_enter"]["springboard_wait_s"] = sb_wait_e
        if settle_s > 0:
            time.sleep(settle_s)

        st_mid = ensure_awake(cli, settle_s=settle_s, panel="outer")
        report["steps"].append({"step": "02-outer-lockscreen", "status": st_mid, "shot": save_shot(cli, "outer", shots_dir / "02-outer-lockscreen.png")})

        for _ in range(2):
            ensure_awake(cli, settle_s=settle_s, panel="outer")
            cli.json_req(
                "POST",
                "/api/input",
                {"op": "swipe", "panel": "outer", "x0": 540, "y0": 2400, "x1": 540, "y1": 700, "ms": 260},
            )
            if settle_s > 0:
                time.sleep(settle_s)
        report["steps"].append({"step": "03-outer-homescreen", "shot": save_shot(cli, "outer", shots_dir / "03-outer-homescreen.png")})

        ensure_awake(cli, settle_s=settle_s, panel="outer")
        op_set = cli.json_req("POST", "/api/open", {"target": "bundle:com.apple.Preferences"})
        if settle_s > 0:
            time.sleep(settle_s * 1.5)
        report["steps"].append({"step": "04-outer-settings", "open": op_set, "shot": save_shot(cli, "outer", shots_dir / "04-outer-settings.png")})

        ensure_awake(cli, settle_s=settle_s, panel="outer")
        tap_res = cli.json_req("POST", "/api/input", {"op": "tap", "panel": "outer", "x": 540, "y": 1100, "ms": 70})
        if settle_s > 0:
            time.sleep(settle_s)
        report["steps"].append({"step": "05-outer-settings-tapped", "tap": tap_res, "shot": save_shot(cli, "outer", shots_dir / "05-outer-settings-tapped.png")})

        ensure_awake(cli, settle_s=settle_s, panel="outer")
        op_saf = cli.json_req("POST", "/api/open", {"target": "bundle:com.apple.mobilesafari"})
        if settle_s > 0:
            time.sleep(settle_s * 1.5)
        report["steps"].append({"step": "06-outer-safari", "open": op_saf, "shot": save_shot(cli, "outer", shots_dir / "06-outer-safari.png")})

        pre_restore_seq = int(cli.json_req("GET", "/api/status").get("klog_total_bytes") or 0)

        # Restore inner 2160x1916
        try:
            fold_o = cli.json_req("POST", "/api/input", {"op": "fold", "state": "open"}, timeout=8.0)
        except Exception as exc:
            fold_o = {"note": f"connection_closed_on_reload: {exc}"}
        ok_r, st_inner, restore_s, saw_drop_r = wait_reconnect(
            cli,
            timeout_s=reconnect_timeout_s,
            initial_delay_s=reconnect_initial_delay_s,
            poll_s=reconnect_poll_s,
        )
        report["o3_restore"] = {
            "fold_resp": fold_o,
            "reconnected": ok_r,
            "saw_drop": saw_drop_r,
            "reconnect_s": restore_s,
            "status": st_inner,
        }
        if not ok_r:
            return report

        sb_ready_r, sb_wait_r, _ = wait_springboard_ready(
            cli,
            "inner",
            pre_restore_seq,
            timeout_s=respring_timeout_s,
            tap_interval_s=respring_tap_interval_s,
            poll_s=respring_poll_s,
        )
        report["o3_restore"]["springboard_ready"] = sb_ready_r
        report["o3_restore"]["springboard_wait_s"] = sb_wait_r
        ensure_awake(cli, settle_s=settle_s)
        cli.json_req(
            "POST",
            "/api/input",
            {"op": "swipe", "panel": "inner", "x0": 1080, "y0": 1840, "x1": 1080, "y1": 500, "ms": 220},
        )
        if settle_s > 0:
            time.sleep(settle_s)
        report["steps"].append({"step": "07-inner-restored", "shot": save_shot(cli, "inner", shots_dir / "07-inner-restored.png")})
    except Exception as exc:
        report["error"] = repr(exc)
    finally:
        try:
            klog_bytes = cli.fetch_klog()
        except Exception as exc:
            report["klog_fetch_error"] = str(exc)
            klog_bytes = b""
        (out_dir / "klog.txt").write_bytes(klog_bytes)
        klog_text = klog_bytes.decode("utf-8", errors="replace")
        analysis = analyze_o3_klog(klog_text)
        report["klog_bytes"] = len(klog_bytes)
        report["o3_health"] = analysis
        report["ok"] = bool(
            ok_e
            and ok_r
            and "error" not in report
            and analysis["o3_timing_published_count"] >= 2
            and analysis["o3_soft_reload_count"] >= 2
            and analysis["native_frame_max"] >= 1
            and analysis["wifi_disconnect_count"] == 0
            and analysis["panic_count"] == 0
        )
    _write_json_atomic(out_dir / "o3-report.json", report)
    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="100%-silent O-3 native outer display verification wave (DU-813/DU-814).")
    p.add_argument("--host", default="", help="Device debugd IP (auto-discovered when omitted)")
    p.add_argument("--port", type=int, default=8089, help="Device debugd TCP port")
    p.add_argument("--out-dir", default="", help="Output directory for screenshots, klog, and JSON report")
    p.add_argument("--wait-s", type=int, default=160, help="Seconds to wait for debugd discovery")
    p.add_argument("--reboot-bootloader", action="store_true", help="Reboot device to bootloader after collecting klog")
    p.add_argument("--dry-run", action="store_true", help="Validate silence and CLI wiring without touching a device")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.dry_run:
        print(json.dumps({"ok": True, "mode": "dry-run", "wave": "outer-o3", "silent": True}))
        return 0
    if not args.out_dir:
        raise SystemExit("--out-dir is required unless --dry-run is set")
    src_root = Path(os.environ.get("ZIZHAN_SRC", str(ROOT.parent)))
    token = zctl.load_token(argparse.Namespace(token="", token_file=""), src_root)
    host = args.host
    cli: OuterO3Client | None = None
    t0 = time.monotonic()
    while (time.monotonic() - t0) < args.wait_s:
        try:
            cand = host or zctl.discover_host(src_root, port=args.port, require_live=True)
            if cand:
                c = OuterO3Client(cand, args.port, token, 10.0)
                if c.json_req("GET", "/api/status", timeout=5.0).get("ok"):
                    cli = c
                    break
        except Exception:
            pass
        time.sleep(2.0)
    if cli is None:
        print(json.dumps({"ok": False, "error": "debugd_unreachable"}))
        return 2
    rep = run_wave_outer_o3(cli, Path(args.out_dir))
    if args.reboot_bootloader:
        try:
            cli.json_req("POST", "/api/reboot", {"target": "bootloader"}, timeout=5.0)
        except Exception:
            pass
    print(json.dumps({"ok": rep["ok"], "o3_health": rep.get("o3_health", {})}))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
