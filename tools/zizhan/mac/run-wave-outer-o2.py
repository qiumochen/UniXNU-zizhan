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
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
AUTO_LOCK_WAKE_INTERVAL_S = 25.0
ATTENDED_PATH_RE = re.compile(r"(?:^|[-_/.])attended(?:$|[-_/.])", re.IGNORECASE)
RE_BOOT_ARGS_ECHO = re.compile(
    r"^\s*(?:boot-args\s*=|DARWINBOOT24:|kern\.(?:zizhan_)?bootargs\b|ZIZHAN_BOOT_ARGS:)",
    re.IGNORECASE,
)


def _filter_non_bootargs_klog(klog: str) -> str:
    return "\n".join(ln for ln in (klog or "").splitlines() if not RE_BOOT_ARGS_ECHO.search(ln))


def analyze_o2_klog(klog: str) -> dict:
    """Extract structured DU-812 O-2 + Carbon R7 health telemetry from a klog snapshot."""
    clean_klog = _filter_non_bootargs_klog(klog)
    dispext_registered = "O-2 secondary dispext0 registered" in clean_klog
    dispext_opened_by = re.findall(r"O-2 dispext0 UserClient opened by ([^\s]+)", clean_klog)
    dispext_swaps = [int(m) for m in re.findall(r"O-2 dispext0 swap #(\d+)", clean_klog)]
    hotplug_events = re.findall(r"O-2 dispext0 hotplug connected=(\d+) sec=(\d+) hp=(\d+)", clean_klog)
    set_dev_indices = [int(m) for m in re.findall(r"O-2 dispext0 SetDisplayDevice idx=(\d+)", clean_klog)]
    digital_out_acks = len(re.findall(r"O-2 dispext0 SetDigitalOutMode ack", clean_klog))
    external0_seen = bool(re.search(r"\bexternal-0\b", clean_klog))
    swap_dest_rects: list[str] = []
    for x, y, w, h in re.findall(
        r"(?:O-2 dispext0 swap #\d+|ZIZHAN_OUTER_NATIVE:\s+frame\s+#\d+)[^\r\n]*\bdst=(-?\d+),(-?\d+)\s+(\d+)x(\d+)",
        clean_klog,
    ):
        rect = f"{{{x},{y},{w},{h}}}"
        if rect not in swap_dest_rects:
            swap_dest_rects.append(rect)
    for x, y, w, h in re.findall(r"SWAP_DEST=\{(-?\d+),(-?\d+),(\d+),(\d+)\}", clean_klog):
        rect = f"{{{x},{y},{w},{h}}}"
        if rect not in swap_dest_rects:
            swap_dest_rects.append(rect)
    o3_kills = len(re.findall(r"O-3 soft-reload backboardd", clean_klog))
    legacy_clock_flashes = len(re.findall(r"blank->clock|sleep-wake-clock", clean_klog))
    stray_sleep_bounces = len(re.findall(r"desktop-display-off|toggle desktop->clock", clean_klog))
    wifi_drops = len(re.findall(r"PONG WIFI: link down", clean_klog))
    native_frames = [int(m) for m in re.findall(r"ZIZHAN_OUTER_NATIVE: frame #(\d+)", clean_klog)]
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

    def keepalive(self, seconds: int = 480) -> dict:
        _, _, data = self._req("POST", "/api/keepalive?" + urllib.parse.urlencode({"seconds": int(seconds)}))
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


def _safe_keepalive(cli: Any, seconds: int = 480) -> None:
    fn = getattr(cli, "keepalive", None)
    if callable(fn):
        try:
            fn(int(seconds))
        except Exception:
            pass


def _safe_open_action(cli: Any, target: str) -> None:
    fn = getattr(cli, "open_action", None)
    if callable(fn):
        try:
            fn(target)
        except Exception:
            pass


def _sleep_with_wake_guard(
    cli: Any,
    duration_s: float,
    *,
    wake_interval_s: float = AUTO_LOCK_WAKE_INTERVAL_S,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    rem = max(0.0, float(duration_s))
    interval = max(1.0, float(wake_interval_s))
    while rem > 0.0:
        chunk = min(rem, interval)
        sleep_fn(chunk)
        rem -= chunk
        if rem > 0.0:
            _safe_open_action(cli, "wake")
            _safe_keepalive(cli, 480)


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
    sleep_fn: Callable[[float], None] = time.sleep,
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
    folded_closed = False

    try:
        _safe_keepalive(cli, 480)
        st0 = cli.status()
        sb_before = int(st0.get("hot_ui_sb_execs", st0.get("sb_execs", 0)))
        report["status_initial"] = st0

        cli.open_action("wake")
        cli.open_action("unlock")
        if settle_s > 0:
            _sleep_with_wake_guard(cli, settle_s, sleep_fn=sleep_fn)
        report["shot_initial"] = cli.screenshot(shots_dir / "01-o2-initial-inner.png", panel="inner")

        # Exercise dispext0 hotplug disconnect -> reconnect without killing backboardd
        report["hotplug_off"] = cli.sysctl_set("kern.zizhan_outer_mode", "1")
        if settle_s > 0:
            _sleep_with_wake_guard(cli, settle_s, sleep_fn=sleep_fn)
        report["hotplug_on"] = cli.sysctl_set("kern.zizhan_outer_mode", "2")
        if settle_s > 0:
            _sleep_with_wake_guard(cli, settle_s, sleep_fn=sleep_fn)

        # Real-user fold -> unlock -> idle hold (O3-FAIL-03 guard; chunks >25s with open wake)
        folded_closed = True
        report["fold_closed"] = cli.fold("closed")
        if settle_s > 0:
            _sleep_with_wake_guard(cli, settle_s, sleep_fn=sleep_fn)
        cli.open_action("wake")
        cli.open_action("unlock")
        if fold_hold_s > 0:
            _sleep_with_wake_guard(cli, fold_hold_s, sleep_fn=sleep_fn)
        st_folded = cli.status()
        report["status_folded_after_hold"] = st_folded
        report["shot_folded_outer"] = cli.screenshot(shots_dir / "02-o2-folded-outer.png", panel="outer")

        # Real-user unfold -> verify inner display alive & :8089 responsive (O3-FAIL-04 guard)
        zc_before_unfold = int(st_folded.get("zc_flipped_tag", st_folded.get("zc_tag", 0)))
        report["fold_open"] = cli.fold("open")
        folded_closed = False
        cli.open_action("wake")
        if settle_s > 0:
            _sleep_with_wake_guard(cli, settle_s, sleep_fn=sleep_fn)
        st_unfolded_1 = cli.status()
        if settle_s > 0:
            _sleep_with_wake_guard(cli, min(settle_s, 1.5), sleep_fn=sleep_fn)
        st_unfolded_2 = cli.status()
        report["status_unfolded"] = st_unfolded_2
        shot_unfolded = cli.screenshot(shots_dir / "03-o2-unfolded-inner.png", panel="inner")
        report["shot_unfolded_inner"] = shot_unfolded
    except Exception as exc:
        report["error"] = str(exc)
    finally:
        # Restore unfolded Hall state + auto and keep inner display awake so :8089 stays online for return
        if folded_closed:
            try:
                cli.fold("open")
            except Exception:
                pass
        try:
            cli.fold("auto")
        except Exception:
            pass
        _safe_open_action(cli, "wake")
        if folded_closed:
            _safe_open_action(cli, "unlock")
        _safe_keepalive(cli, 360)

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


def _load_sibling_module(filename: str):
    path = Path(__file__).resolve().parent / filename
    mod_name = "zizhan_outer_o2_" + path.stem.replace("-", "_")
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sibling module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _default_run_cmd(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, text=True, capture_output=True, timeout=timeout)


def _resolve_boot_via_default(env: dict[str, str] | None = None) -> str:
    environ = os.environ if env is None else env
    raw = str(environ.get("ZIZHAN_BOOT_VIA") or "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def verify_outer_o2_silent_image(
    image_path: Path,
    *,
    allow_outer_o2: bool = True,
) -> tuple[bool, str]:
    """Verify O-2 silent boot image metadata (permits zizhan_outer_native=2 when allow_outer_o2=True)."""
    image_path = Path(image_path)
    if not image_path.is_file():
        return False, f"missing image: {image_path}"
    if ATTENDED_PATH_RE.search(str(image_path)) or "-attended" in str(image_path).lower():
        return False, f"refusing attended image path: {image_path.name}"

    out_dir = image_path.parent
    tokens: list[str] = []
    candidate_files = [
        out_dir / "unixnu.toml",
        out_dir / "stage/EFI/UniXNU/unixnu.toml",
        out_dir / ".chosen-bootargs.txt",
        out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt",
        out_dir / "stage/EFI/UniXNU/kernel.macho.adt",
    ]
    for fp in candidate_files:
        if not fp.is_file():
            continue
        if fp.suffix == ".adt":
            raw = fp.read_bytes()
            for tok in re.findall(rb"[A-Za-z0-9_.\-/]+=[A-Za-z0-9_.\-,/]+", raw):
                tokens.append(tok.decode("ascii", errors="ignore"))
        else:
            txt = fp.read_text(encoding="utf-8", errors="ignore").replace("\x00", " ")
            for tok in re.split(r'[\s"\']+', txt):
                if tok:
                    tokens.append(tok)

    if not tokens:
        return False, f"missing unixnu.toml / ADT boot-args metadata for {out_dir.name}"

    for req in ("cpus=8", "zizhan_debugd=1", "zizhan_pulse_dry=1", "zizhan_haptics_dry=1"):
        if req not in tokens:
            return False, f"missing required silent/debug token {req} in {out_dir.name}"

    has_bounded_autoreset = False
    for tok in tokens:
        low = tok.lower()
        if "attended" in low and not low.endswith("=0"):
            return False, f"forbidden attended token {tok}"
        if tok == "zizhan_pulse_dry=0":
            return False, "forbidden zizhan_pulse_dry=0 token"
        if tok == "zizhan_haptics_dry=0":
            return False, "forbidden zizhan_haptics_dry=0 token"
        if tok.startswith("zizhan_user_present=") and tok != "zizhan_user_present=0":
            return False, f"forbidden user_present token {tok}"
        if tok.startswith("zizhan_tone_x=") and tok != "zizhan_tone_x=0":
            return False, f"forbidden tone token {tok}"
        if tok.startswith("zizhan_outer_native="):
            try:
                omode = int(tok.split("=", 1)[1], 0)
            except ValueError:
                return False, f"malformed outer token {tok}"
            if omode == 0:
                continue
            if omode == 2 and allow_outer_o2:
                continue
            return False, f"forbidden outer_native mode {tok} (allow_outer_o2={allow_outer_o2})"
        if tok.startswith("pong_autoreset="):
            try:
                ar_s = int(tok.split("=", 1)[1], 0)
            except ValueError:
                return False, f"malformed pong_autoreset token {tok}"
            if ar_s <= 0:
                return False, f"forbidden unbounded {tok} in unattended image"
            has_bounded_autoreset = True

    if not has_bounded_autoreset:
        return False, "missing bounded pong_autoreset=<sec> token"
    return True, "ok"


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


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"
    ap = argparse.ArgumentParser(description="DU-812 O-2 dispext0 real-user-path verification (100% silent)")
    ap.add_argument("--dry-run", action="store_true", help="Validate invariants without contacting a device")
    ap.add_argument("--image", default="", help="Optional silent O-2 pong-xnu-initial.img for full boot->test->return wave")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b image for fastboot return")
    ap.add_argument(
        "--boot-via",
        choices=("usb-attach", "boot-sh", "esp-boot"),
        default=_resolve_boot_via_default(),
        help="Boot transport: usb-attach (default), boot-sh, or esp-boot (zero-ABL, also via ZIZHAN_BOOT_VIA=esp-boot)",
    )
    ap.add_argument(
        "--return-via",
        choices=("fastboot", "reboot-android"),
        default=None,
        help="Android return transport (defaults to reboot-android under esp-boot or ZIZHAN_RETURN_VIA)",
    )
    ap.add_argument(
        "--allow-outer-o2",
        action="store_true",
        default=True,
        help="Permit zizhan_outer_native=2 silent images and forward to esp-boot / daily-use-regression (default enabled)",
    )
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--expected-phys-offset", type=int, default=None)
    ap.add_argument("--already-in-fastboot", action="store_true")
    ap.add_argument("--skip-post-reboot", action="store_true")
    ap.add_argument("--host", default="", help="Phone debugd :8089 LAN IP (optional when --image is given)")
    ap.add_argument("--port", type=int, default=8089)
    ap.add_argument("--token", default="")
    ap.add_argument("--out", default="/tmp/zizhan-outer-o2")
    ap.add_argument("--fold-hold-s", type=float, default=5.0)
    ap.add_argument("--settle-s", type=float, default=2.5)
    return ap


def main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] | None = None,
    discover_fn: Callable[[float], str] | None = None,
    client_factory: Callable[[str, int, str], Any] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    src = Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    args = build_parser(src).parse_args(argv)
    out_dir = Path(args.out)

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

    active_run_cmd = run_cmd_fn or _default_run_cmd
    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(args.boot_via, args.return_via, env=env)
    daily_boot_via = "esp-boot" if args.boot_via == "esp-boot" else "boot-sh"

    if args.dry_run:
        if args.image:
            img = Path(args.image)
            ok_img, why_img = verify_outer_o2_silent_image(img, allow_outer_o2=bool(args.allow_outer_o2))
            if not ok_img:
                print(f"DRY_RUN REFUSED: {why_img}", file=sys.stderr)
                return 2
            pf_cmd = [
                sys.executable,
                str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
                "--mode",
                "smoke",
                "--require-silent-bootargs",
                "--boot-via",
                daily_boot_via,
                "--return-via",
                effective_return_via,
                "--image",
                str(img),
                "--dry-run",
            ]
            if args.allow_outer_o2:
                pf_cmd.append("--allow-outer-o2")
            pf = active_run_cmd(pf_cmd, env=env, timeout=30.0)
            if int(getattr(pf, "returncode", 1)) != 0:
                print(
                    f"DRY_RUN REFUSED: daily-use-regression preflight rc={getattr(pf, 'returncode', 1)}: "
                    f"{(getattr(pf, 'stdout', '') + getattr(pf, 'stderr', '')).strip()}",
                    file=sys.stderr,
                )
                return 2
            if args.boot_via == "esp-boot":
                ep_cmd = [
                    sys.executable,
                    str(REPO_ROOT / "tools/zizhan/mac/esp-boot.py"),
                    "preflight",
                    "--image",
                    str(img),
                ]
                if args.allow_outer_o2:
                    ep_cmd.append("--allow-outer-o2")
                ep = active_run_cmd(ep_cmd, env=env, timeout=30.0)
                if int(getattr(ep, "returncode", 1)) != 0:
                    print(
                        f"DRY_RUN REFUSED: esp-boot preflight rc={getattr(ep, 'returncode', 1)}: "
                        f"{(getattr(ep, 'stdout', '') + getattr(ep, 'stderr', '')).strip()}",
                        file=sys.stderr,
                    )
                    return 2
            print(
                f"DRY_RUN OK: DU-812 O-2 dispext0 real-user-path wave (100% silent, zero backboardd kill) "
                f"boot_via={args.boot_via} return_via={effective_return_via} image={img.name} out={out_dir}"
            )
            return 0
        print(
            f"DRY_RUN OK: DU-812 O-2 dispext0 real-user-path wave (100% silent, zero backboardd kill) "
            f"boot_via={args.boot_via} return_via={effective_return_via}"
        )
        return 0

    if not args.image:
        if not args.host:
            raise SystemExit("--host or --image is required unless --dry-run is set")
        token = args.token or _load_default_token()
        cli = (client_factory or OuterO2Client)(args.host, args.port, token)
        rep = run_wave_outer_o2(cli, out_dir, fold_hold_s=args.fold_hold_s, settle_s=args.settle_s)
        print(json.dumps(rep["verdict"], indent=2, ensure_ascii=False))
        return 0 if rep["ok"] else 1

    img = Path(args.image)
    stock_boot = Path(args.stock_boot)
    out_dir.mkdir(parents=True, exist_ok=True)
    ok_img, why_img = verify_outer_o2_silent_image(img, allow_outer_o2=bool(args.allow_outer_o2))
    if not ok_img:
        raise SystemExit(f"silent O-2 image gate failed: {why_img}")
    if effective_return_via != "reboot-android" and args.boot_via != "esp-boot" and not stock_boot.is_file():
        raise SystemExit(f"missing stock boot: {stock_boot}")

    pf_cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
        "--mode",
        "smoke",
        "--require-silent-bootargs",
        "--boot-via",
        daily_boot_via,
        "--return-via",
        effective_return_via,
        "--image",
        str(img),
        "--dry-run",
    ]
    if args.allow_outer_o2:
        pf_cmd.append("--allow-outer-o2")
    pf = active_run_cmd(pf_cmd, env=env, timeout=30.0)
    if int(getattr(pf, "returncode", 1)) != 0:
        raise SystemExit(
            f"preflight FAILED rc={getattr(pf, 'returncode', 1)}: "
            f"{(getattr(pf, 'stdout', '') + getattr(pf, 'stderr', ''))[-400:]}"
        )

    boot_meta: dict[str, Any] = {
        "img": str(img),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "allow_outer_o2": bool(args.allow_outer_o2),
    }
    booted_ios = False
    host = args.host or ""
    rep: dict[str, Any] = {"mode": "O-2", "out_dir": str(out_dir), "ok": False}

    def _default_discover(deadline_s: float = 130.0) -> str:
        zctl_mod = _load_sibling_module("zctl.py")
        t0 = time.monotonic()
        while time.monotonic() - t0 < deadline_s:
            try:
                found = zctl_mod.discover_host(src, args.port, require_live=True)
                if found:
                    return found
            except Exception:
                pass
            sleep_fn(2.0)
        raise RuntimeError(f"Timed out waiting for debugd :{args.port}")

    active_discover = discover_fn or _default_discover

    try:
        if args.already_in_fastboot and args.boot_via != "esp-boot":
            fbd = active_run_cmd(["fastboot", "devices"], env=env, timeout=15.0)
            boot_meta["fastboot_devices_pre"] = (
                (getattr(fbd, "stdout", "") or "") + (getattr(fbd, "stderr", "") or "")
            ).strip()
            if "fastboot" not in (getattr(fbd, "stdout", "") or ""):
                raise RuntimeError(
                    f"--already-in-fastboot requested but no fastboot device found: {getattr(fbd, 'stdout', '')!r}"
                )
        else:
            st_p = active_run_cmd(
                [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
                env=env,
                timeout=20.0,
            )
            if int(getattr(st_p, "returncode", 1)) != 0:
                raise RuntimeError(
                    f"lan-rescue status failed rc={getattr(st_p, 'returncode', 1)}: {getattr(st_p, 'stderr', '')}"
                )
            lan_st = json.loads(getattr(st_p, "stdout", "{}") or "{}").get("status") or {}
            uptime_s = int(lan_st.get("uptime_s") or 0)
            batt_c = float(lan_st.get("batt_temp_dc") or 0) / 10.0
            boot_meta["pre_android_status"] = lan_st
            if args.boot_via == "esp-boot":
                boot_meta["cooldown_skipped_for_esp_boot"] = True
            elif uptime_s < args.min_cooldown_s:
                raise RuntimeError(f"cooldown gate failed: uptime_s={uptime_s} < {args.min_cooldown_s}")
            if batt_c > args.max_batt_temp_c:
                raise RuntimeError(f"thermal gate failed: batt_c={batt_c:.1f} > {args.max_batt_temp_c:.1f}")

            if args.boot_via != "esp-boot":
                active_run_cmd(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=20.0)
                ph_p = active_run_cmd(
                    [
                        sys.executable,
                        str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"),
                        "--auto-uptime",
                        "--check-wired-adb",
                        "preflight-host",
                    ],
                    env=env,
                    timeout=25.0,
                )
                ph_out = getattr(ph_p, "stdout", "") or ""
                ph_obj = json.loads(ph_out) if ph_out.strip().startswith("{") else {}
                boot_meta["preflight_host"] = ph_obj
                usb_cd = ph_obj.get("usb_cooldown") if isinstance(ph_obj.get("usb_cooldown"), dict) else {}
                if not usb_cd.get("safe_for_fastboot_without_replug"):
                    raise RuntimeError(f"preflight-host blocked fastboot: {usb_cd or ph_obj}")

        if args.boot_via == "esp-boot":
            eb = daily_mod.boot_via_esp_boot(
                img,
                out_dir,
                env=env,
                run_cmd_fn=active_run_cmd,
                timeout_s=420.0,
                expected_phys_offset=args.expected_phys_offset,
                allow_outer_o2=bool(args.allow_outer_o2),
            )
            boot_meta["esp_boot_rc"] = eb["rc"]
            boot_meta["esp_boot_dir"] = eb["esp_boot_dir"]
            boot_meta["esp_boot_out"] = eb["out"]
            if not eb["ok"]:
                raise RuntimeError(f"esp-boot.py boot failed rc={eb['rc']}: {eb['out'][-300:]}")
            booted_ios = True
            if not host and eb.get("debugd_host"):
                host = str(eb["debugd_host"])
        elif args.boot_via == "boot-sh":
            b_res = active_run_cmd(
                ["bash", str(REPO_ROOT / "tools/zizhan/mac/boot.sh"), str(img)],
                env=env,
                timeout=240.0,
            )
            boot_meta["boot_sh_rc"] = int(getattr(b_res, "returncode", 1))
            boot_meta["boot_sh_out"] = (
                (getattr(b_res, "stdout", "") or "") + (getattr(b_res, "stderr", "") or "")
            ).strip()[-800:]
            if boot_meta["boot_sh_rc"] != 0:
                raise RuntimeError(f"boot.sh FAILED rc={boot_meta['boot_sh_rc']}: {boot_meta['boot_sh_out']}")
            booted_ios = True
        else:
            if not args.already_in_fastboot:
                att_p = active_run_cmd(
                    [
                        sys.executable,
                        str(REPO_ROOT / "tools/zizhan/mac/usb-attach.py"),
                        "--enter",
                        "--pre-reset-dwc3",
                        "--require-usb-adb",
                    ],
                    env=env,
                    timeout=240.0,
                )
                boot_meta["usb_attach_rc"] = int(getattr(att_p, "returncode", 1))
                boot_meta["usb_attach_out"] = (
                    (getattr(att_p, "stdout", "") or "") + (getattr(att_p, "stderr", "") or "")
                ).strip()[-1500:]
                if boot_meta["usb_attach_rc"] != 0:
                    raise RuntimeError(f"usb-attach FAILED rc={boot_meta['usb_attach_rc']} (hard-stop zero blind retry)")
            fb_p = active_run_cmd(["fastboot", "boot", str(img)], env=env, timeout=45.0)
            boot_meta["fastboot_boot"] = (
                (getattr(fb_p, "stdout", "") or "") + (getattr(fb_p, "stderr", "") or "")
            ).strip()
            if int(getattr(fb_p, "returncode", 1)) != 0:
                raise RuntimeError(f"fastboot boot FAILED rc={getattr(fb_p, 'returncode', 1)}: {boot_meta['fastboot_boot']}")
            booted_ios = True

        if not host:
            host = active_discover(130.0)
        boot_meta["debugd_host"] = host
        token = args.token or _load_default_token()
        cli = (client_factory or OuterO2Client)(host, args.port, token)
        rep = run_wave_outer_o2(cli, out_dir, fold_hold_s=args.fold_hold_s, settle_s=args.settle_s)
    except Exception as exc:
        boot_meta["boot_error"] = str(exc)
        rep.setdefault("error", str(exc))
        rep["ok"] = False
    finally:
        if booted_ios:
            klog_path = out_dir / "klog-o2.txt"
            health_path = out_dir / "health-pre-return.txt"
            try:
                if return_android_fn is not None:
                    ret = return_android_fn(src_root=src, stock_boot=stock_boot, host=host or None, env=env)
                elif args.boot_via == "esp-boot" or effective_return_via == "reboot-android":
                    ret = daily_mod.return_to_android_via_esp_boot(
                        out_dir,
                        host=host or None,
                        env=env,
                        run_cmd_fn=active_run_cmd,
                        klog_backup_path=klog_path,
                        health_backup_path=health_path,
                    )
                else:
                    if not klog_path.is_file() or klog_path.stat().st_size == 0:
                        boot_meta["pre_return_klog"] = daily_mod.save_debugd_klog_snapshot(
                            host or None, klog_path, env=env, run_cmd_fn=active_run_cmd
                        )
                    if not health_path.is_file() or health_path.stat().st_size == 0:
                        boot_meta["pre_return_health"] = daily_mod.save_debugd_health_snapshot(
                            host or None, health_path, env=env, run_cmd_fn=active_run_cmd
                        )
                    orch_mod = _load_sibling_module("post-replug-orchestrator.py")
                    ret = orch_mod.return_to_android_from_ios(
                        src_root=src,
                        stock_boot=stock_boot,
                        host=host or None,
                        env=env,
                    )
                    if ret.get("return_android_ok") and not args.skip_post_reboot:
                        rb_p = active_run_cmd(
                            [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "reboot"],
                            env=env,
                            timeout=30.0,
                        )
                        boot_meta["post_clean_reboot"] = {
                            "rc": int(getattr(rb_p, "returncode", 1)),
                            "out": (
                                (getattr(rb_p, "stdout", "") or "") + (getattr(rb_p, "stderr", "") or "")
                            ).strip()[:240],
                        }
                boot_meta["android_return"] = ret
            except Exception as exc:
                boot_meta["android_return_error"] = str(exc)
        rep.update(boot_meta)
        _write_json_atomic(out_dir / "o2-report.json", rep)

    print(json.dumps(rep.get("verdict") or {"ok": bool(rep.get("ok")), "error": rep.get("error")}, indent=2, ensure_ascii=False))
    return 0 if rep.get("ok") and "boot_error" not in boot_meta else 1


if __name__ == "__main__":
    raise SystemExit(main())
