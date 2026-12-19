#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-80 / DU-645: 60-minute unattended 100%-silent endurance soak runner with thermal guard & fast-fail.

Runs 12 x 5-minute rounds (~60 min) on a silent iPadOS boot (zizhan_pulse_dry=1 zizhan_haptics_dry=1):
  - Uses zctl.py hardened discover_host() (skips Surge TUN 198.18.x.x & stale cache)
  - Cycles verified daily-use apps (Safari, Notes, Files, Bilibili, SenPlayer, WeChat, Settings)
  - Runs periodic Wi-Fi netstress, silent Metal SoftISP camera sweep (opt-out --no-camera-sweep),
    virtual fold/unfold, and 15s deep sleep
  - Enforces thermal & low-battery safety guard (pauses active load if cpu_thermal_lvl>=max_thermal
    or aborts cleanly if batt_mv<min_mv)
  - Fast-fails immediately on post-sleep disconnect (avoids 2+ min dead-host timeout loops so callers
    can recover ramoops-dump.img promptly)
  - Captures periodic screenshots, zctl.py health report (when alive), verify-wave.json, and emits
    JSON + Markdown time-series daily report
"""
from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

WT = Path(__file__).resolve().parents[3]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
RE_AUDIO_HAL_BINDFS_FAIL = re.compile(
    r"Pong init:\s+Darwin24 board HAL view\s+"
    r"(?:result=(?:-[1-9]\d*|[1-9]\d*)\b|result=0\s+errno=[1-9]\d*\b)"
)


def _write_json_atomic(path: Path, obj: dict) -> None:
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


def default_src_root() -> Path:
    return Path(os.environ.get("ZIZHAN_SRC", str(Path.home() / "zizhan")))


def default_stock_boot(src: Path) -> Path:
    return src.parent / "backup/2026-11-21-m3/boot_b.stock.img"


def load_token(src: Path, token_file: str = "") -> str:
    tf = Path(token_file) if token_file else (src / "work/.zizhan-dbg-token")
    if tf.is_file():
        return tf.read_text(encoding="utf-8").strip()
    return ""


def load_zctl():
    spec = importlib.util.spec_from_file_location("zctl_soak60", WT / "tools/zizhan/mac/zctl.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_orchestrator():
    spec = importlib.util.spec_from_file_location(
        "post_replug_orch_soak60", WT / "tools/zizhan/mac/post-replug-orchestrator.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_audio_timeline():
    spec = importlib.util.spec_from_file_location(
        "zizhan_audio_timeline_soak60", WT / "tools/zizhan/mac/zizhan-audio-timeline.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def extract_klog_doctor_summary(doc: dict[str, Any] | None, klog_text: str = "") -> dict[str, Any]:
    """Extract klog-doctor verdict, redlines, telemetry_bg, and audio_hal_bindfs_failed defense-in-depth."""
    klog_doctor_verdict: str | None = None
    klog_doctor_redline_hits: int | None = None
    telemetry_bg_hits: int | None = None
    failed_redlines: list[str] = []
    doc_bindfs_cnt = 0
    doc_bindfs_flag = False
    compositor_stall: Any = None
    gpu_window_slots: Any = None

    if isinstance(doc, dict):
        # Phase 98G / DU-176 telemetry; stays None when an older doctor JSON lacks the keys.
        compositor_stall = doc.get("compositor_stall")
        gpu_window_slots = doc.get("gpu_window_slots")
        klog_doctor_verdict = doc.get("overall_verdict") or doc.get("verdict")
        rl = doc.get("redlines") or {}
        if isinstance(rl, dict):
            if "total_redline_hits" in rl:
                klog_doctor_redline_hits = int(rl["total_redline_hits"])
            cats = rl.get("categories") or {}
            if isinstance(cats, dict):
                for name, info in cats.items():
                    if isinstance(info, dict) and int(info.get("count") or 0) > 0:
                        failed_redlines.append(str(name))
                doc_bindfs_cnt = int(((cats.get("audio_hal_bindfs_failed") or {}).get("count") or 0))
            bd = doc.get("daemon_crash_breakdown") or rl.get("daemon_crash_breakdown") or {}
        else:
            bd = doc.get("daemon_crash_breakdown") or {}
        if isinstance(bd, dict) and "telemetry_bg_hits" in bd:
            telemetry_bg_hits = int(bd["telemetry_bg_hits"])
        audio_hal = doc.get("audio_hal") or {}
        if isinstance(audio_hal, dict):
            doc_bindfs_flag = bool(audio_hal.get("bindfs_failed"))

    raw_bindfs_cnt = len(RE_AUDIO_HAL_BINDFS_FAIL.findall(klog_text or ""))
    audio_hal_bindfs_failed_count = max(raw_bindfs_cnt, doc_bindfs_cnt, 1 if doc_bindfs_flag else 0)
    audio_hal_bindfs_failed = audio_hal_bindfs_failed_count > 0
    if audio_hal_bindfs_failed and "audio_hal_bindfs_failed" not in failed_redlines:
        failed_redlines.append("audio_hal_bindfs_failed")

    return {
        "klog_doctor_verdict": klog_doctor_verdict,
        "klog_doctor_redline_hits": klog_doctor_redline_hits,
        "telemetry_bg_hits": telemetry_bg_hits,
        "klog_doctor_failed_redlines": failed_redlines,
        "audio_hal_bindfs_failed": audio_hal_bindfs_failed,
        "audio_hal_bindfs_failed_count": audio_hal_bindfs_failed_count,
        "compositor_stall": compositor_stall,
        "gpu_window_slots": gpu_window_slots,
        "compositor_stall_detected": compositor_stall_detected(compositor_stall),
    }


def compositor_stall_detected(compositor_stall: Any) -> bool:
    """True only when the doctor explicitly reports `detected is True` (legacy/malformed -> False)."""
    return isinstance(compositor_stall, dict) and compositor_stall.get("detected") is True


def compositor_stall_reason(compositor_stall: Any) -> str | None:
    """Failure reason `compositor_stall_detected:<max_streak_frames>` or None when not detected."""
    if not compositor_stall_detected(compositor_stall):
        return None
    return f"compositor_stall_detected:{compositor_stall.get('max_streak_frames')}"


def run_audio_timeline_telemetry(
    *,
    out_dir: Path,
    klog_path: Path | None = None,
    load_module_fn: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Optional read-only zizhan-audio-timeline.py telemetry emitter (fault-isolated)."""
    loader = load_module_fn or load_audio_timeline
    try:
        tl_mod = loader()
        target: Path | None = None
        if klog_path is not None and klog_path.is_file() and klog_path.parent != out_dir:
            target = klog_path
        elif out_dir.is_dir():
            try:
                tl_mod.discover_klog_files(out_dir)
                target = out_dir
            except FileNotFoundError:
                target = klog_path if (klog_path is not None and klog_path.is_file()) else None
        elif klog_path is not None and klog_path.is_file():
            target = klog_path

        if target is None:
            raise FileNotFoundError(f"no klog input available for audio timeline in {out_dir.name}")

        report = tl_mod.analyze_path(target)
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(out_dir / "audio-timeline.json", report)

        hm = report.get("hal_mount") or {}
        ds = report.get("daemon_summary") or {}
        pp = report.get("play_problems") or {}
        dg = report.get("diagnosis") or {}
        return {
            "ok": True,
            "artifact": "audio-timeline.json",
            "verdict": dg.get("verdict"),
            "bindfs_ok": bool(hm.get("bindfs_ok")),
            "hal_loaded": bool(hm.get("audio_hal_loaded")),
            "routing_mode": hm.get("routing_mode"),
            "playback_startio_pass": int(ds.get("playback_pass_count") or 0),
            "playback_stereo_pass": int(ds.get("playback_stereo_pass_count") or 0),
            "max_playback_nonzero_pcm": int(ds.get("max_playback_nonzero") or 0),
            "decode_clock_stall_pairs": int(pp.get("decode_clock_stall_pairs") or 0),
            "severe_block_count": int(pp.get("severe_block_count") or 0),
            "reasons": list(dg.get("reasons") or []),
        }
    except Exception as exc:
        print(f"[SOAK60] audio-timeline warning: {exc}", flush=True)
        return {
            "ok": False,
            "artifact": "audio-timeline.json",
            "warning": str(exc),
            "verdict": "error",
            "bindfs_ok": False,
            "hal_loaded": False,
            "routing_mode": None,
            "playback_startio_pass": 0,
            "playback_stereo_pass": 0,
            "max_playback_nonzero_pcm": 0,
            "decode_clock_stall_pairs": 0,
            "severe_block_count": 0,
            "reasons": [f"audio_timeline_error:{exc}"],
        }


def req(host: str, port: int, token: str, method: str, path: str, timeout: float = 15.0) -> tuple[int, bytes]:
    r = urllib.request.Request(
        f"http://{host}:{port}{path}",
        headers={"Authorization": f"Bearer {token}", "Connection": "close"},
        method=method,
    )
    try:
        with OPENER.open(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        finally:
            e.close()
    except (OSError, http.client.HTTPException) as e:
        return 0, str(e).encode()


def get_status(host: str, port: int, token: str, timeout: float = 10.0) -> dict:
    c, raw = req(host, port, token, "GET", "/api/status", timeout=timeout)
    if c == 200:
        try:
            doc = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(doc, dict):
                return doc
        except json.JSONDecodeError:
            pass
    return {"ok": False, "http": c}


def pull_full_klog(host: str, port: int, token: str, dest: Path) -> int:
    """Pull full live ramoops klog via /api/klog in chunks."""
    chunks: list[bytes] = []
    seq = 0
    for _ in range(256):
        r = urllib.request.Request(
            f"http://{host}:{port}/api/klog?since={seq}&max=65536",
            headers={"Authorization": f"Bearer {token}", "Connection": "close"},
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
        except Exception:
            break
    blob = b"".join(chunks)
    if blob:
        dest.write_bytes(blob)
    return len(blob)


def wait_until_online_dynamic(
    host: str,
    port: int,
    token: str,
    *,
    src: Path,
    zctl,
    explicit_host: bool = False,
    max_s: float = 25.0,
    poll_s: float = 2.0,
) -> tuple[str, dict]:
    """Wait for :8089 status, dynamically rediscovering DHCP lease if host is empty or misses 4x (DU-759)."""
    cur_host = host
    dl = time.monotonic() + max_s
    misses = 0
    while True:
        if not cur_host and not explicit_host:
            found = zctl.discover_host(src, port=port, require_live=True)
            if found:
                cur_host = found
        if cur_host:
            st = get_status(cur_host, port, token)
            if st.get("uptime_ms") is not None:
                return cur_host, st
        misses += 1
        if not explicit_host and misses % 4 == 0:
            found = zctl.discover_host(src, port=port, require_live=True)
            if found and found != cur_host:
                cur_host = found
        rem = dl - time.monotonic()
        if rem <= 0:
            return cur_host, {"ok": False}
        time.sleep(min(poll_s, rem))


def wait_reconnect(host: str, port: int, token: str, max_s: float = 45.0, poll_s: float = 1.0) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < max_s:
        st = get_status(host, port, token, timeout=min(10.0, max(1.0, max_s)))
        if st.get("uptime_ms") is not None:
            return round(time.monotonic() - t0, 2)
        rem = max_s - (time.monotonic() - t0)
        if rem <= 0:
            break
        time.sleep(min(poll_s, rem))
    return -1.0


def ensure_awake_screen(host: str, port: int, token: str, settle_s: float = 2.5) -> bool:
    """Ensure inner display is awake and unlocked before issuing interactive/camera workload."""
    st = get_status(host, port, token)
    if st.get("uptime_ms") is None:
        return False
    if st.get("inner_display_pwr") == 0:
        req(host, port, token, "POST", "/api/input?op=key&name=power")
        if settle_s > 0:
            time.sleep(settle_s)
        req(host, port, token, "POST", "/api/input?op=swipe&x0=2000&y0=958&x1=900&y1=958&ms=280")
        if settle_s > 0:
            time.sleep(min(1.5, settle_s))
    return True


def format_report_markdown(report: dict) -> str:
    series = report.get("series") or []
    md = [
        "# DU-80 60 分钟超长稳压测日报",
        "",
        (
            f"- 完成轮次：`{report.get('rounds_completed', 0)}/{report.get('rounds_target', 12)}`，"
            f"总时长：`{report.get('total_duration_s', 0.0)} s`，"
            f"中断原因：`{report.get('abort_reason') or 'none'}`，"
            f"温控保护暂停：`{report.get('thermal_pauses', 0)}`，"
            f"心跳：`ok={report.get('hb_ok', 0)}, fail={report.get('hb_fail', 0)}`，"
            f"klog：`{report.get('klog_bytes', 0)} B`"
        ),
    ]
    if report.get("klog_doctor_verdict") is not None or report.get("audio_hal_bindfs_failed"):
        tl = report.get("audio_timeline") or {}
        md.append(
            f"- 体检与音频门禁：`klog-doctor={report.get('klog_doctor_verdict')}`"
            f"（红线 `{report.get('klog_doctor_redline_hits')}`，"
            f"`audio_hal_bindfs_failed={bool(report.get('audio_hal_bindfs_failed'))}`），"
            f"`audio-timeline={tl.get('verdict') or 'n/a'}`"
            f"（`bindfs_ok={tl.get('bindfs_ok')}`）"
        )
    cs = report.get("compositor_stall")
    if isinstance(cs, dict) or report.get("failure_reasons"):
        reasons = report.get("failure_reasons") or []
        md.append(
            f"- 合成器停摆：`detected={cs.get('detected') if isinstance(cs, dict) else None}`"
            f"（连续 `{cs.get('max_streak_frames') if isinstance(cs, dict) else None}` 帧），"
            f"失败原因：`{', '.join(reasons) if reasons else 'none'}`"
        )
    md.extend(
        [
            "",
            "| 轮次 | 累计(s) | 电压(mV) | 电流(mA) | 温控(CPU/GPU) | zc 帧增量 | 重连(s) |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for s in series:
        dzc = (
            (s["zc_post"] - s["zc_pre"])
            if isinstance(s.get("zc_post"), int) and isinstance(s.get("zc_pre"), int)
            else "?"
        )
        md.append(
            f"| {s.get('round')} | {s.get('elapsed_s')} | {s.get('batt_mv')} | {s.get('batt_ma')} | "
            f"{s.get('cpu_thermal_lvl')}/{s.get('gpu_thermal_lvl')} | +{dzc} | {s.get('reconnect_s')} |"
        )
    return "\n".join(md) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--round-s", type=float, default=300.0)
    ap.add_argument("--host", default="")
    ap.add_argument("--port", type=int, default=8089)
    ap.add_argument("--token-file", default="")
    ap.add_argument("--max-thermal", type=int, default=3)
    ap.add_argument("--min-mv", type=int, default=3600)
    ap.add_argument("--sleep-wait-s", type=float, default=22.0)
    ap.add_argument("--sleep-wake-ms", type=int, default=14000, help="Device-local power repeat_after_ms for Default-ON wake_s=0 images (0 disables)")
    ap.add_argument("--reconnect-timeout-s", type=float, default=45.0)
    ap.add_argument("--post-stop-s", type=float, default=6.0)
    ap.add_argument("--app-dwell-s", type=float, default=4.0)
    ap.add_argument("--thermal-cool-s", type=float, default=60.0)
    ap.add_argument("--hb-interval-s", type=float, default=10.0)
    ap.add_argument("--initial-wait-s", type=float, default=25.0)
    ap.add_argument("--no-camera-sweep", action="store_true")
    ap.add_argument("--reboot-android", action="store_true")
    ap.add_argument(
        "--return-android-hardened",
        action="store_true",
        help="Use Phase 69 return_to_android_from_ios() pure-RAM boot_b.stock.img return after soak",
    )
    ap.add_argument("--stock-boot", default="", help="Path to stock Android boot_b.stock.img for hardened return")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    src = default_src_root()
    stock_boot = Path(args.stock_boot) if args.stock_boot else default_stock_boot(src)
    out_dir = Path(args.out_dir) if args.out_dir else (src / "work/ipa-compat-1210/du80-soak60")
    out_dir.mkdir(parents=True, exist_ok=True)
    token = load_token(src, args.token_file)

    if args.dry_run:
        print(
            json.dumps(
                {
                    "ok": True,
                    "schema": "zizhan-du80-soak60-v1",
                    "dry_run": True,
                    "rounds": args.rounds,
                    "round_s": args.round_s,
                    "max_thermal": args.max_thermal,
                    "min_mv": args.min_mv,
                    "no_camera_sweep": bool(args.no_camera_sweep),
                    "return_android_hardened": bool(args.return_android_hardened),
                    "stock_boot": str(stock_boot),
                    "out": str(out_dir),
                }
            )
        )
        return 0

    if args.return_android_hardened and not stock_boot.is_file():
        print(f"[SOAK60] ERROR: --return-android-hardened requires existing stock boot image: {stock_boot}", file=sys.stderr)
        return 2

    zctl = load_zctl()
    explicit_host = bool(args.host)
    host = args.host or zctl.discover_host(src, port=args.port, require_live=True)
    if args.initial_wait_s > 0:
        host, _st0 = wait_until_online_dynamic(
            host,
            args.port,
            token,
            src=src,
            zctl=zctl,
            explicit_host=explicit_host,
            max_s=args.initial_wait_s,
            poll_s=min(2.0, max(0.05, args.hb_interval_s)),
        )
    t_start = time.monotonic()
    req(host, args.port, token, "POST", "/api/keepalive?seconds=3600")
    apps = [
        "bundle:com.apple.mobilesafari",
        "bundle:com.apple.mobilenotes",
        "bundle:com.apple.DocumentsApp",
        "bundle:tv.danmaku.bilianime",
        "bundle:com.wuziqi.SenPlayer",
        "bundle:com.tencent.xin",
        "bundle:com.apple.Preferences",
    ]
    series: list[dict] = []
    hb_ok = hb_fail = thermal_pauses = 0
    consec_fail = 0
    abort_reason = ""
    host_alive = True

    for r in range(1, args.rounds + 1):
        r_t0 = time.monotonic()
        req(host, args.port, token, "POST", "/api/keepalive?seconds=2400")
        st_pre = get_status(host, args.port, token)
        if st_pre.get("uptime_ms") is None:
            consec_fail += 1
            print(f"[GUARD] pre-round status failed ({consec_fail}/3) at round {r}", flush=True)
            if consec_fail >= 3:
                abort_reason = f"3_consecutive_disconnects_round_{r}"
                host_alive = False
                break
            time.sleep(min(5.0, max(0.05, args.hb_interval_s)))
            continue
        consec_fail = 0
        ensure_awake_screen(host, args.port, token, settle_s=min(2.5, args.app_dwell_s))
        cpu_t = int(st_pre.get("cpu_thermal_lvl") or 0)
        mv = int(st_pre.get("batt_mv") or 4000)
        if mv > 0 and mv < args.min_mv:
            abort_reason = f"low_battery_{mv}mV_round_{r}"
            print(f"[GUARD] Low battery {mv} mV < {args.min_mv} mV; ending soak cleanly at round {r}", flush=True)
            break
        if cpu_t >= args.max_thermal:
            thermal_pauses += 1
            print(f"[GUARD] Thermal lvl={cpu_t} >= {args.max_thermal}; cooling {args.thermal_cool_s}s", flush=True)
            if args.thermal_cool_s > 0:
                time.sleep(args.thermal_cool_s)
        else:
            round_apps = list(apps)
            if r % 2 == 0:
                round_apps.append("bundle:com.apple.mobileslideshow")
            for bid in round_apps:
                req(host, args.port, token, "POST", f"/api/open?{urllib.parse.urlencode({'target': bid})}")
                if args.app_dwell_s > 0:
                    time.sleep(args.app_dwell_s)
                if bid != "bundle:com.apple.mobileslideshow":
                    req(host, args.port, token, "POST", "/api/input?op=swipe&x0=1550&y0=958&x1=750&y1=958&ms=280")
                    if args.app_dwell_s > 0:
                        time.sleep(min(1.5, args.app_dwell_s))
            req(host, args.port, token, "POST", f"/api/open?{urllib.parse.urlencode({'target': 'zizhancompat://netstress'})}")
            if args.app_dwell_s > 0:
                time.sleep(min(6.0, args.app_dwell_s * 1.5))
            if r % 2 == 1 and not args.no_camera_sweep:
                req(host, args.port, token, "POST", f"/api/open?{urllib.parse.urlencode({'target': 'zizhancompat://camera/sweep'})}")
                if args.app_dwell_s > 0:
                    time.sleep(min(9.0, args.app_dwell_s * 2.25))
                req(host, args.port, token, "POST", f"/api/open?{urllib.parse.urlencode({'target': 'zizhancompat://camera/stop'})}")
                if args.post_stop_s > 0:
                    time.sleep(args.post_stop_s)
            else:
                req(host, args.port, token, "POST", "/api/input?op=fold&state=closed")
                if args.app_dwell_s > 0:
                    time.sleep(args.app_dwell_s)
                req(host, args.port, token, "POST", "/api/input?op=fold&state=open")
                if args.app_dwell_s > 0:
                    time.sleep(min(2.5, args.app_dwell_s))
                st_unfold = get_status(host, args.port, token)
                if st_unfold.get("lid_closed") == 1:
                    req(host, args.port, token, "POST", "/api/input?op=fold&state=open")
                    if args.app_dwell_s > 0:
                        time.sleep(min(2.0, args.app_dwell_s))
                req(host, args.port, token, "POST", "/api/input?op=fold&state=auto")
                if args.app_dwell_s > 0:
                    time.sleep(min(1.5, args.app_dwell_s))

        sleep_sent_ts = round(time.time(), 2)
        pwr_path = (
            f"/api/input?op=key&name=power&repeat_after_ms={int(args.sleep_wake_ms)}"
            if int(args.sleep_wake_ms) > 0
            else "/api/input?op=key&name=power"
        )
        req(host, args.port, token, "POST", pwr_path)
        if args.sleep_wait_s > 0:
            time.sleep(args.sleep_wait_s)
        reconn_s = wait_reconnect(
            host,
            args.port,
            token,
            max_s=args.reconnect_timeout_s,
            poll_s=min(1.0, max(0.05, args.reconnect_timeout_s / 10.0)),
        )
        if reconn_s < 0:
            # Fast-fail after one short confirmation check so panic/ramoops recovery starts immediately.
            time.sleep(min(3.0, max(0.05, args.reconnect_timeout_s / 5.0)))
            if get_status(host, args.port, token, timeout=5.0).get("uptime_ms") is None:
                abort_reason = f"sleep_reconnect_lost_round_{r}"
                host_alive = False
                print(f"[GUARD] post-sleep reconnect lost at round {r}; fast-failing for ramoops capture", flush=True)
                break
            reconn_s = round(args.reconnect_timeout_s, 2)

        wake_ok_ts = round(time.time(), 2)
        consec_fail = 0
        if get_status(host, args.port, token).get("inner_display_pwr") == 0:
            req(host, args.port, token, "POST", "/api/input?op=key&name=power")
            if args.app_dwell_s > 0:
                time.sleep(min(2.0, args.app_dwell_s))
        req(host, args.port, token, "POST", "/api/input?op=swipe&x0=2000&y0=958&x1=900&y1=958&ms=280")
        if args.app_dwell_s > 0:
            time.sleep(min(1.0, args.app_dwell_s))
        req(host, args.port, token, "POST", "/api/input?op=key&name=home")

        if r in (1, 4, 8, args.rounds):
            c, png = req(host, args.port, token, "GET", "/api/screenshot?panel=inner&scale=2", timeout=20.0)
            if c == 200 and len(png) > 500:
                shots_dir = out_dir / "shots"
                shots_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / f"soak60-r{r:02d}.png").write_bytes(png)
                (shots_dir / f"soak60-r{r:02d}.png").write_bytes(png)

        hb_consec = 0
        while time.monotonic() - r_t0 < args.round_s:
            st_hb = get_status(host, args.port, token)
            if st_hb.get("uptime_ms") is not None:
                hb_ok += 1
                hb_consec = 0
                if st_hb.get("inner_display_pwr") == 0:
                    ensure_awake_screen(host, args.port, token, settle_s=min(2.5, args.app_dwell_s))
                else:
                    req(host, args.port, token, "POST", "/api/input?op=tap&x=40&y=958")
            else:
                hb_fail += 1
                hb_consec += 1
                if hb_consec >= 3:
                    abort_reason = f"3_consecutive_hb_fail_round_{r}"
                    host_alive = False
                    break
            rem = args.round_s - (time.monotonic() - r_t0)
            if rem <= 0:
                break
            time.sleep(min(args.hb_interval_s, rem))

        if abort_reason:
            print(f"[GUARD] Aborting early: {abort_reason}", flush=True)
            break

        st_post = get_status(host, args.port, token)
        series.append(
            {
                "round": r,
                "elapsed_s": round(time.monotonic() - t_start, 1),
                "round_elapsed_s": round(time.monotonic() - r_t0, 1),
                "sleep_sent_ts": sleep_sent_ts,
                "wake_ok_ts": wake_ok_ts,
                "batt_soc_pct": st_post.get("batt_soc_pct"),
                "batt_mv": st_post.get("batt_mv"),
                "batt_ma": st_post.get("batt_ma"),
                "cpu_thermal_lvl": st_post.get("cpu_thermal_lvl"),
                "gpu_thermal_lvl": st_post.get("gpu_thermal_lvl"),
                "zc_pre": st_pre.get("zc_flipped_tag"),
                "zc_post": st_post.get("zc_flipped_tag"),
                "reconnect_s": reconn_s,
                "hb_ok": hb_ok,
                "hb_fail": hb_fail,
            }
        )
        print(
            f"=== DU-80 Round {r}/{args.rounds} DONE "
            f"(elapsed={series[-1]['elapsed_s']}s mv={series[-1]['batt_mv']} reconn={reconn_s}s) ===",
            flush=True,
        )
        _write_json_atomic(
            out_dir / "soak60-checkpoint.json",
            {"rounds_completed": len(series), "rounds_target": args.rounds, "series": series},
        )

    klog_path = out_dir / "klog.txt"
    klog_bytes = pull_full_klog(host, args.port, token, klog_path) if host_alive else 0
    print(f"[SOAK60] pulled klog.txt bytes={klog_bytes} host_alive={host_alive}", flush=True)
    klog_doctor_verdict: str | None = None
    klog_doctor_redline_hits: int | None = None
    telemetry_bg_hits: int | None = None
    klog_doctor_failed_redlines: list[str] = []
    audio_hal_bindfs_failed = False
    audio_hal_bindfs_failed_count = 0
    audio_timeline: dict[str, Any] | None = None
    compositor_stall: Any = None
    gpu_window_slots: Any = None
    failure_reasons: list[str] = []
    if klog_bytes > 0:
        subprocess.run(
            [
                sys.executable,
                str(WT / "tools/zizhan/mac/zizhan-klog-doctor.py"),
                "--strict-compositor-stall",
                str(klog_path),
                "--json",
                str(out_dir / "klog-doctor.json"),
                "--md",
                str(out_dir / "klog-doctor.md"),
            ],
            check=False,
        )
        doc_obj: dict[str, Any] | None = None
        doc_path = out_dir / "klog-doctor.json"
        if doc_path.is_file():
            try:
                parsed = json.loads(doc_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    doc_obj = parsed
            except Exception:
                pass
        klog_text = klog_path.read_text(encoding="utf-8", errors="replace") if klog_path.is_file() else ""
        doc_sum = extract_klog_doctor_summary(doc_obj, klog_text)
        klog_doctor_verdict = doc_sum["klog_doctor_verdict"]
        klog_doctor_redline_hits = doc_sum["klog_doctor_redline_hits"]
        telemetry_bg_hits = doc_sum["telemetry_bg_hits"]
        klog_doctor_failed_redlines = doc_sum["klog_doctor_failed_redlines"]
        audio_hal_bindfs_failed = bool(doc_sum["audio_hal_bindfs_failed"])
        audio_hal_bindfs_failed_count = int(doc_sum["audio_hal_bindfs_failed_count"])
        compositor_stall = doc_sum["compositor_stall"]
        gpu_window_slots = doc_sum["gpu_window_slots"]
        stall_reason = compositor_stall_reason(compositor_stall)
        if stall_reason:
            failure_reasons.append(stall_reason)
            print(f"[GUARD] klog-doctor {stall_reason}", flush=True)
        if audio_hal_bindfs_failed or (klog_doctor_redline_hits is not None and klog_doctor_redline_hits > 0):
            print(
                f"[GUARD] klog-doctor redline failure: verdict={klog_doctor_verdict} "
                f"hits={klog_doctor_redline_hits} bindfs_failed={audio_hal_bindfs_failed} "
                f"categories={klog_doctor_failed_redlines}",
                flush=True,
            )
        audio_timeline = run_audio_timeline_telemetry(out_dir=out_dir, klog_path=klog_path)
        vw = subprocess.run(
            [sys.executable, str(WT / "tools/zizhan/mac/zctl.py"), "verify-wave", str(out_dir), "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if vw.stdout.strip():
            (out_dir / "verify-wave.json").write_text(vw.stdout, encoding="utf-8")
    health_rc: int | None = None
    health_verdict: str | None = None
    health_telemetry_bg_crashes: int | None = None
    if host_alive:
        hp = subprocess.run(
            [
                sys.executable,
                str(WT / "tools/zizhan/mac/zctl.py"),
                "--host",
                host,
                "--port",
                str(args.port),
                "health",
                "--save-dir",
                str(out_dir / "health"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        health_rc = int(hp.returncode)
        if hp.stdout or hp.stderr:
            (out_dir / "health" / "health.txt").parent.mkdir(parents=True, exist_ok=True)
            (out_dir / "health" / "health.txt").write_text(hp.stdout + hp.stderr, encoding="utf-8")
            print(hp.stdout, end="", flush=True)
        hjson = out_dir / "health" / "health.json"
        if hjson.is_file():
            try:
                hdoc = json.loads(hjson.read_text(encoding="utf-8"))
                health_verdict = hdoc.get("verdict")
                if "telemetry_bg_crash_count" in hdoc:
                    health_telemetry_bg_crashes = int(hdoc["telemetry_bg_crash_count"])
            except Exception:
                pass
    report = {
        "schema": "zizhan-du80-soak60-v1",
        "rounds_completed": len(series),
        "rounds_target": args.rounds,
        "abort_reason": abort_reason,
        "total_duration_s": round(time.monotonic() - t_start, 1),
        "thermal_pauses": thermal_pauses,
        "hb_ok": hb_ok,
        "hb_fail": hb_fail,
        "klog_bytes": klog_bytes,
        "klog_doctor_verdict": klog_doctor_verdict,
        "klog_doctor_redline_hits": klog_doctor_redline_hits,
        "klog_doctor_failed_redlines": klog_doctor_failed_redlines,
        "audio_hal_bindfs_failed": audio_hal_bindfs_failed,
        "audio_hal_bindfs_failed_count": audio_hal_bindfs_failed_count,
        "compositor_stall": compositor_stall,
        "gpu_window_slots": gpu_window_slots,
        "failure_reasons": failure_reasons,
        "audio_timeline": audio_timeline,
        "telemetry_bg_hits": telemetry_bg_hits,
        "health_rc": health_rc,
        "health_verdict": health_verdict,
        "health_telemetry_bg_crashes": health_telemetry_bg_crashes,
        "series": series,
    }
    _write_json_atomic(out_dir / "soak60-report.json", report)
    (out_dir / "soak60-report.md").write_text(format_report_markdown(report), encoding="utf-8")

    return_android_ok: bool | None = None
    if args.return_android_hardened:
        print(f"[SOAK60] Phase 69 hardened return to stock Android ({stock_boot})...", flush=True)
        try:
            orch = load_orchestrator()
            ret = orch.return_to_android_from_ios(
                src_root=src,
                stock_boot=stock_boot,
                host=host if host_alive else None,
                env=dict(os.environ, ZIZHAN_SRC=str(src)),
            )
            report["return_android"] = ret
            return_android_ok = bool(ret.get("return_android_ok"))
            print(
                f"[SOAK60] hardened return ok={return_android_ok} via={ret.get('return_via')} "
                f"dt={ret.get('return_android_s')}s",
                flush=True,
            )
        except Exception as exc:
            report["return_android"] = {"return_android_ok": False, "return_error": repr(exc)}
            return_android_ok = False
            print(f"[SOAK60] hardened return error: {exc!r}", flush=True)
        _write_json_atomic(out_dir / "soak60-report.json", report)
    elif args.reboot_android and host_alive and not abort_reason:
        print("[SOAK60] requesting clean reboot to Android...", flush=True)
        req(host, args.port, token, "POST", "/api/reboot?target=android", timeout=10.0)

    ok = (not abort_reason) and (len(series) == args.rounds)
    if audio_hal_bindfs_failed:
        ok = False
    if klog_doctor_redline_hits is not None and klog_doctor_redline_hits > 0:
        ok = False
    if failure_reasons:
        ok = False
    if args.return_android_hardened and return_android_ok is not True:
        ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
