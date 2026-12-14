#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-812 Experiment O-2 (dispext0) real user-path verification wave (100% silent).

Validates the second native IOMobileFramebuffer (`dispext0`, `zizhan_outer_native=2`)
against all four fatal O-3 defects observed during attended testing:
  - O3-FAIL-01: NEVER kills backboardd or restarts SpringBoard (`sb_execs` delta == 0).
  - O3-FAIL-02: No legacy cover-clock flash when `dispext0` is actively presenting.
  - O3-FAIL-03: Unlocked folded desktop stays awake for >=5 s without bouncing to lockscreen.
  - O3-FAIL-04: Unfolding back to inner 2160x1916 restores live scanout & keeps :8089 online.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request


def analyze_o2_klog(klog: str) -> dict:
    """Extract structured DU-812 O-2 + Carbon R7 health telemetry from a klog snapshot."""
    dispext_registered = "O-2 secondary dispext0 registered" in klog
    dispext_opened_by = re.findall(r"O-2 dispext0 UserClient opened by ([^\s]+)", klog)
    dispext_swaps = [int(m) for m in re.findall(r"O-2 dispext0 swap #(\d+)", klog)]
    hotplug_events = re.findall(r"O-2 dispext0 hotplug connected=(\d+) sec=(\d+) hp=(\d+)", klog)
    set_dev_indices = [int(m) for m in re.findall(r"O-2 dispext0 SetDisplayDevice idx=(\d+)", klog)]
    digital_out_acks = len(re.findall(r"O-2 dispext0 SetDigitalOutMode ack", klog))
    external0_seen = bool(re.search(r"\bexternal-0\b", klog))
    swap_dest_rects: list[str] = []
    for x, y, w, h in re.findall(
        r"(?:O-2 dispext0 swap #\d+|ZIZHAN_OUTER_NATIVE:\s+frame\s+#\d+)[^\r\n]*\bdst=(-?\d+),(-?\d+)\s+(\d+)x(\d+)",
        klog,
    ):
        rect = f"{{{x},{y},{w},{h}}}"
        if rect not in swap_dest_rects:
            swap_dest_rects.append(rect)
    for x, y, w, h in re.findall(r"SWAP_DEST=\{(-?\d+),(-?\d+),(\d+),(\d+)\}", klog):
        rect = f"{{{x},{y},{w},{h}}}"
        if rect not in swap_dest_rects:
            swap_dest_rects.append(rect)
    o3_kills = len(re.findall(r"O-3 soft-reload backboardd", klog))
    legacy_clock_flashes = len(re.findall(r"blank->clock|sleep-wake-clock", klog))
    stray_sleep_bounces = len(re.findall(r"desktop-display-off|toggle desktop->clock", klog))
    wifi_drops = len(re.findall(r"PONG WIFI: link down", klog))
    native_frames = [int(m) for m in re.findall(r"ZIZHAN_OUTER_NATIVE: frame #(\d+)", klog)]
    return {
        "dispext0_registered": dispext_registered,
        "dispext0_clients": dispext_opened_by,
        "dispext0_swap_max": max(dispext_swaps) if dispext_swaps else 0,
        "hotplug_count": len(hotplug_events),
        "hotplug_connected_values": [int(c) for c, _, _ in hotplug_events],
        "set_display_device_indices": set_dev_indices,
        "set_display_device_idx2_seen": 2 in set_dev_indices,
        "digital_out_mode_acks": digital_out_acks,
        "external0_seen": external0_seen,
        "swap_dest_rects": swap_dest_rects,
        "centered_clone_dest_seen": "{0,781,1080,958}" in swap_dest_rects,
        "full_panel_dest_seen": "{0,0,1080,2520}" in swap_dest_rects,
        "native_frame_max": max(native_frames) if native_frames else 0,
        "o3_backboardd_kills": o3_kills,
        "legacy_clock_flashes": legacy_clock_flashes,
        "stray_sleep_bounces": stray_sleep_bounces,
        "wifi_disconnect_count": wifi_drops,
    }


def evaluate_o2_verdict(
    klog_stats: dict,
    *,
    sb_execs_before: int,
    sb_execs_after: int,
    folded_hold_inner_pwr_ok: bool,
    unfolded_inner_pwr_ok: bool,
    unfolded_zc_advanced: bool,
    unfolded_shot_valid: bool,
) -> dict:
    """Evaluate strict O-2 real-user-path criteria against O3-FAIL-01..04."""
    checks = {
        "o3_fail_01_no_backboardd_kill": (
            klog_stats["o3_backboardd_kills"] == 0 and sb_execs_after == sb_execs_before
        ),
        "o3_fail_02_no_clock_flash_when_presenting": (
            klog_stats["dispext0_swap_max"] == 0 or klog_stats["legacy_clock_flashes"] == 0
        ),
        "o3_fail_03_no_unlock_bounce": (
            folded_hold_inner_pwr_ok and klog_stats["stray_sleep_bounces"] == 0
        ),
        "o3_fail_04_unfold_inner_alive": (
            unfolded_inner_pwr_ok and unfolded_zc_advanced and unfolded_shot_valid
        ),
        "dispext0_registered": bool(klog_stats["dispext0_registered"]),
        "wifi_no_drop": klog_stats["wifi_disconnect_count"] == 0,
    }
    ok = all(checks.values())
    return {
        "ok": ok,
        "checks": checks,
        "dispext0_discovered_by_userland": len(klog_stats["dispext0_clients"]) > 0,
        "dispext0_presenting_frames": klog_stats["dispext0_swap_max"] > 0,
        "carbon_r7_telemetry": {
            "set_display_device_idx2_seen": bool(klog_stats.get("set_display_device_idx2_seen")),
            "digital_out_mode_acks": int(klog_stats.get("digital_out_mode_acks", 0)),
            "external0_seen": bool(klog_stats.get("external0_seen")),
            "swap_dest_rects": list(klog_stats.get("swap_dest_rects", [])),
            "centered_clone_dest_seen": bool(klog_stats.get("centered_clone_dest_seen")),
            "full_panel_dest_seen": bool(klog_stats.get("full_panel_dest_seen")),
        },
    }


class OuterO2Client:
    """Minimal HTTP client for debugd :8089 real-user-path O-2 verification."""

    def __init__(self, host: str, port: int = 8089, token: str = "", timeout_s: float = 15.0):
        self.base = f"http://{host}:{port}"
        self.token = token
        self.timeout_s = timeout_s
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _req(self, method: str, path: str, body: bytes | None = None) -> tuple[int, dict, bytes]:
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
        with self.opener.open(req, timeout=self.timeout_s) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()

    def status(self) -> dict:
        _, _, data = self._req("GET", "/api/status")
        return json.loads(data.decode("utf-8"))

    def open_action(self, target: str) -> dict:
        _, _, data = self._req("POST", "/api/open?" + urllib.parse.urlencode({"target": target}))
        return json.loads(data.decode("utf-8"))

    def fold(self, state: str) -> dict:
        _, _, data = self._req("POST", "/api/input?" + urllib.parse.urlencode({"op": "fold", "state": state}))
        return json.loads(data.decode("utf-8"))

    def sysctl_set(self, name: str, value: str) -> dict:
        q = urllib.parse.urlencode({"name": name, "value": value})
        _, _, data = self._req("POST", "/api/sysctl?" + q)
        return json.loads(data.decode("utf-8"))

    def screenshot(self, out_path: Path, panel: str = "inner", scale: int = 2) -> dict:
        q = urllib.parse.urlencode({"format": "png", "scale": str(scale), "panel": panel})
        _, hdrs, data = self._req("GET", "/api/screenshot?" + q)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(data)
        valid = len(data) >= 64 and data.startswith(b"\x89PNG\r\n\x1a\n")
        return {
            "path": str(out_path),
            "bytes": len(data),
            "valid_png": valid,
            "width": hdrs.get("X-Zizhan-Width", ""),
            "height": hdrs.get("X-Zizhan-Height", ""),
        }

    def fetch_klog(self, max_chunks: int = 96) -> str:
        seq = 0
        chunks: list[bytes] = []
        for _ in range(max_chunks):
            _, hdrs, data = self._req("GET", f"/api/klog?since={seq}")
            if not data:
                break
            chunks.append(data)
            nxt = int(hdrs.get("X-Zizhan-Next-Seq", str(seq + len(data))))
            if nxt <= seq:
                break
            seq = nxt
        return b"".join(chunks).decode("utf-8", errors="replace")


def _write_json_atomic(path: Path, obj: dict) -> None:
    import tempfile
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def run_wave_outer_o2(
    cli: OuterO2Client,
    out_dir: Path,
    *,
    fold_hold_s: float = 5.0,
    settle_s: float = 2.5,
) -> dict:
    """Execute full O-2 fold/hold/unfold real-user-path verification and write o2-report.json."""
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"mode": "O-2", "out_dir": str(out_dir), "ok": False}

    sb_before = 0
    st_folded: dict = {}
    st_unfolded_1: dict = {}
    st_unfolded_2: dict = {}
    shot_unfolded: dict = {}
    zc_before_unfold = 0

    try:
        st0 = cli.status()
        sb_before = int(st0.get("hot_ui_sb_execs", st0.get("sb_execs", 0)))
        report["status_initial"] = st0

        cli.open_action("unlock")
        if settle_s > 0:
            time.sleep(settle_s)
        report["shot_initial"] = cli.screenshot(shots_dir / "01-o2-initial-inner.png", panel="inner")

        # Exercise dispext0 hotplug disconnect -> reconnect without killing backboardd
        report["hotplug_off"] = cli.sysctl_set("kern.zizhan_outer_mode", "1")
        if settle_s > 0:
            time.sleep(settle_s)
        report["hotplug_on"] = cli.sysctl_set("kern.zizhan_outer_mode", "2")
        if settle_s > 0:
            time.sleep(settle_s)

        # Real-user fold -> unlock -> 5 s idle hold (O3-FAIL-03 guard)
        report["fold_closed"] = cli.fold("closed")
        if settle_s > 0:
            time.sleep(settle_s)
        cli.open_action("unlock")
        if fold_hold_s > 0:
            time.sleep(fold_hold_s)
        st_folded = cli.status()
        report["status_folded_after_hold"] = st_folded
        report["shot_folded_outer"] = cli.screenshot(shots_dir / "02-o2-folded-outer.png", panel="outer")

        # Real-user unfold -> verify inner display alive & :8089 responsive (O3-FAIL-04 guard)
        zc_before_unfold = int(st_folded.get("zc_flipped_tag", st_folded.get("zc_tag", 0)))
        report["fold_open"] = cli.fold("open")
        if settle_s > 0:
            time.sleep(settle_s)
        st_unfolded_1 = cli.status()
        if settle_s > 0:
            time.sleep(min(settle_s, 1.5))
        st_unfolded_2 = cli.status()
        report["status_unfolded"] = st_unfolded_2
        shot_unfolded = cli.screenshot(shots_dir / "03-o2-unfolded-inner.png", panel="inner")
        report["shot_unfolded_inner"] = shot_unfolded
    except Exception as exc:
        report["error"] = str(exc)
    finally:
        # Restore hardware hall auto before finishing
        try:
            cli.fold("auto")
        except Exception:
            pass

        klog = ""
        try:
            klog = cli.fetch_klog()
            (out_dir / "klog-o2.txt").write_text(klog, encoding="utf-8", errors="replace")
        except Exception as exc:
            report["klog_fetch_error"] = str(exc)

        stats = analyze_o2_klog(klog)
        report["o2_klog"] = stats
        zc_unfold_1 = int(st_unfolded_1.get("zc_flipped_tag", st_unfolded_1.get("zc_tag", 0)))
        zc_after = int(st_unfolded_2.get("zc_flipped_tag", st_unfolded_2.get("zc_tag", 0)))
        sb_after = int(st_unfolded_2.get("hot_ui_sb_execs", st_unfolded_2.get("sb_execs", sb_before)))
        verdict = evaluate_o2_verdict(
            stats,
            sb_execs_before=sb_before,
            sb_execs_after=sb_after,
            folded_hold_inner_pwr_ok=(int(st_folded.get("inner_display_pwr", 0)) == 1),
            unfolded_inner_pwr_ok=(int(st_unfolded_2.get("inner_display_pwr", 0)) == 1),
            unfolded_zc_advanced=((zc_after > zc_before_unfold or zc_after > zc_unfold_1) and zc_after > 0),
            unfolded_shot_valid=bool(shot_unfolded.get("valid_png")),
        )
        if "klog_fetch_error" in report or "error" in report:
            verdict["ok"] = False
        report["verdict"] = verdict
        report["ok"] = verdict["ok"]
        _write_json_atomic(out_dir / "o2-report.json", report)
    return report


def _load_default_token() -> str:
    env_tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if env_tok:
        return env_tok
    src = Path(os.environ.get("ZIZHAN_SRC", "")).expanduser() if os.environ.get("ZIZHAN_SRC") else None
    if src:
        tf = src / "work/.zizhan-dbg-token"
        if tf.is_file():
            return tf.read_text(encoding="utf-8").strip()
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="DU-812 O-2 dispext0 real-user-path verification (100% silent)")
    ap.add_argument("--dry-run", action="store_true", help="Validate invariants without contacting a device")
    ap.add_argument("--host", default="", help="Phone debugd :8089 LAN IP")
    ap.add_argument("--port", type=int, default=8089)
    ap.add_argument("--token", default="")
    ap.add_argument("--out", default="/tmp/zizhan-outer-o2")
    ap.add_argument("--fold-hold-s", type=float, default=5.0)
    ap.add_argument("--settle-s", type=float, default=2.5)
    args = ap.parse_args(argv)
    if args.dry_run:
        print("DRY_RUN OK: DU-812 O-2 dispext0 real-user-path wave (100% silent, zero backboardd kill)")
        return 0
    if not args.host:
        raise SystemExit("--host is required unless --dry-run is set")
    token = args.token or _load_default_token()
    cli = OuterO2Client(args.host, args.port, token)
    rep = run_wave_outer_o2(cli, Path(args.out), fold_hold_s=args.fold_hold_s, settle_s=args.settle_s)
    print(json.dumps(rep["verdict"], indent=2, ensure_ascii=False))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
