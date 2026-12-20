#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Zero-dependency Carbon Full-Feature Delivery Gate machine evidence auditor.

Aggregates and cross-checks read-only artifacts across all delivery-gate waves:

  - Wave 1 (`--wave-obs15-16`): OBS-15/OBS-16 verdict, 4-way 25-deg rotation
    `[4, 1, 3, 2, 4]`, cold-boot Control Center Page 1 pixels (`white_pct`,
    `blue_pixels`), orientation lock toggle (`0->1->0`), Page 2 media diff,
    `doctor.json` `0/12` redlines, `crash-triage.json` `blocking == 0`, and
    required non-empty PNGs.
  - Wave 2 (`--wave-delivery`): `delivery_gate_verdict == PASS`, `18/18` apps,
    Safari & native Bilibili motion + stage-sliced non-zero stereo PCM,
    `Camera -> Photos` (`OBS-12`), outer cover & display-power/sleep wake
    (`OBS-01`), `doctor.json` `0/12` redlines, `crash-triage.json`
    `blocking == 0`, silence dry-run invariant (`PRM 42` + `dry=1`), live
    `zizhan-audio-timeline.py` check (`bindfs_ok=True` &
    `verdict == startio_healthy`), and required non-empty PNGs.
  - Wave 3 (`--wave-cam`, optional): `IMX766 IFE_0 WM24` lock,
    `ov13b10_fallback == 0`, `0/12` redlines, `blocking == 0`,
    `Camera -> Photos`, required camera PNGs, and klog `bindfs` audio-HAL audit.
  - Output dir (`--out-dir`, optional): verifies zero unauthorized post-freeze
    `*-attended` packages exist.

Permanent anti-bypass guard:
  Always emits `carbon_visual_signoff_required: true` and
  `final_delivery_gate_ready: false` along with `visual_review_pngs` so this
  tool can NEVER bypass independent Carbon frame-by-frame visual signoff.

Read-only input; Python standard library only.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any, Callable

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
EXPECTED_ROTATION_SEQ = [4, 1, 3, 2, 4]

WAVE1_REQUIRED_PNGS: tuple[str, ...] = (
    "01-home-upright-wori4.png",
    "02-cc-first-pull-p1.png",
    "03-cc-orient-lock-on.png",
    "04-cc-orient-lock-off.png",
    "05-cc-p2-media.png",
    "05b-home-after-cc-dismiss.png",
    "06-rot-01-upright_25deg-wori4.png",
    "06-rot-02-ccw90_25deg-wori1.png",
    "06-rot-03-upsidedown_25deg-wori3.png",
    "06-rot-04-cw90_25deg-wori2.png",
    "06-rot-05-upright_return_25deg-wori4.png",
)

WAVE2_APP14_PNGS: tuple[str, ...] = (
    "01-app-01-settings.png",
    "01-app-02-notes.png",
    "01-app-03-calendar.png",
    "01-app-04-reminders.png",
    "01-app-05-contacts.png",
    "01-app-06-clock.png",
    "01-app-07-files.png",
    "01-app-08-calculator.png",
    "01-app-09-installer.png",
    "01-app-10-compatsuite.png",
    "01-app-11-xhs.png",
    "01-app-12-kumone.png",
    "01-app-13-senplayer.png",
    "01-app-14-wechat.png",
)

WAVE2_REQUIRED_CORE_PNGS: tuple[str, ...] = (
    "00-home-unlocked.png",
    *WAVE2_APP14_PNGS,
    "02-safari-01-loaded.png",
    "02-safari-02-play-t1.png",
    "02-safari-03-play-t2.png",
    "02-safari-04-play-t3.png",
    "03-bili-01-feed.png",
    "03-bili-03-play-t1.png",
    "03-bili-04-play-t2.png",
    "03-bili-05-play-t3.png",
    "04-cam-01-viewfinder.png",
    "04-cam-02-after-shutter.png",
    "04-cam-03-photos-via-thumb.png",
    "05-fold-1-outer.png",
    "05-fold-1-inner.png",
    "05-sleep-post-wake.png",
)

WAVE3_REQUIRED_PNGS: tuple[str, ...] = (
    "04-cam-01-viewfinder.png",
    "04-cam-02-after-shutter.png",
    "04-cam-03-photos-via-thumb.png",
)

RE_IMX766_IFE0_LOCK = re.compile(
    r"IMX766\s+C-PHY\s+LOCKED\b[^\n]*\bife0=1\b(?:[^\n]*\bwm24=(0x[0-9a-fA-F]+))?"
)
# `.` also ends the token so a packed `<name>-attended.img` is recognised (only directories and `.img`
# files are inspected, so sidecar `*-attended.log` / `.txt` files stay ignored).
RE_ATTENDED_NAME = re.compile(r"(?:^|[-_])attended(?:$|[-_.])", re.IGNORECASE)
RE_POST_FREEZE_TAG = re.compile(
    r"(?:^|[-_])(v6[0-9]|v[7-9][0-9]|phase(?:8[5-9]|9\d|\d{3}))(?:$|[-_])",
    re.IGNORECASE,
)


def _load_audio_timeline_module() -> Any:
    path = Path(__file__).resolve().parent / "zizhan-audio-timeline.py"
    mod_name = "zizhan_delivery_gate_audit_audio_timeline"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sibling module: {path.name}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_json_file(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, f"missing_file:{path.name}"
    try:
        obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        return None, f"json_parse_error:{path.name}:{exc}"
    if not isinstance(obj, dict):
        return None, f"json_not_object:{path.name}"
    return obj, None


def _check_png(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"exists": False, "valid_png": False, "bytes": 0, "ok": False}
    try:
        st = path.stat()
        size = int(st.st_size)
        if size <= 0:
            return {"exists": True, "valid_png": False, "bytes": 0, "ok": False}
        with path.open("rb") as fh:
            head = fh.read(8)
        valid = head == PNG_MAGIC
        return {"exists": True, "valid_png": valid, "bytes": size, "ok": valid and size > 0}
    except OSError:
        return {"exists": False, "valid_png": False, "bytes": 0, "ok": False}


def _extract_redline_status(doctor_obj: dict[str, Any]) -> dict[str, Any]:
    verdict = str(doctor_obj.get("overall_verdict") or doctor_obj.get("verdict") or "UNKNOWN")
    redlines = doctor_obj.get("redlines")
    failed_cats: list[str] = []
    total_hits = 0
    total_categories = 0
    if isinstance(redlines, dict):
        cats = redlines.get("categories") if isinstance(redlines.get("categories"), dict) else redlines
        if isinstance(redlines.get("total_redline_hits"), int):
            total_hits = int(redlines["total_redline_hits"])
        if isinstance(cats, dict):
            for k, v in cats.items():
                if not isinstance(v, dict):
                    continue
                if "count" in v or "failed" in v:
                    total_categories += 1
                    cnt = int(v.get("count") or 0)
                    if bool(v.get("failed")) or cnt > 0:
                        failed_cats.append(f"{k}={cnt}" if cnt > 0 else k)
                        if total_hits == 0:
                            total_hits += max(1, cnt)
    ok = verdict == "PASS" and total_hits == 0 and len(failed_cats) == 0
    return {
        "ok": ok,
        "verdict": verdict,
        "total_redline_hits": total_hits,
        "total_categories": total_categories,
        "failed_categories": failed_cats,
    }


def _extract_compositor_telemetry(doctor_obj: dict[str, Any] | None) -> dict[str, Any]:
    """Phase 98G / DU-176: surface doctor.json `compositor_stall` + `gpu_window_slots` telemetry.

    Backward compatible: legacy archives lacking the keys report `telemetry_present=False`,
    `detected=None` and `ok=True` (never a false positive). Only an explicit
    `compositor_stall.detected == True` is blocking.
    """
    cs = doctor_obj.get("compositor_stall") if isinstance(doctor_obj, dict) else None
    gw = doctor_obj.get("gpu_window_slots") if isinstance(doctor_obj, dict) else None
    cs = cs if isinstance(cs, dict) else None
    gw = gw if isinstance(gw, dict) else None
    detected = cs.get("detected") if cs is not None else None
    stalled = detected is True
    return {
        "ok": not stalled,
        "telemetry_present": cs is not None or gw is not None,
        "detected": detected,
        "max_streak_frames": cs.get("max_streak_frames") if cs is not None else None,
        "start_frame": cs.get("start_frame") if cs is not None else None,
        "end_frame": cs.get("end_frame") if cs is not None else None,
        "maps_status": gw.get("maps_status") if gw is not None else None,
        "maps_window_mib": gw.get("maps_window_mib") if gw is not None else None,
        "compositor_stall": cs,
        "gpu_window_slots": gw,
    }


# Phase 98D: HAL `kZizhanAudioPropCalculateBufferFrameSize` ('cfsz') negotiation log, emitted once per
# distinct (req, reply) pair per process by userland/ZizhanAudioPlugIn.c:
#   syslog(LOG_NOTICE, "ZizhanAudio HAL: cfsz query req=%u reply=%u pid=%d", ...)
RE_CFSZ_QUERY = re.compile(r"ZizhanAudio HAL:\s+cfsz query\s+req=(\d+)\s+reply=(\d+)")


def _summarize_live_window_probe(doctor_obj: dict[str, Any] | None) -> dict[str, Any]:
    """Host Task #36: pure-observation summary of doctor.json v65 `gpu_window_slots.live_window_probe`.

    Legacy (pre-v65) archives without the field default to `observed=False, maps_diagnosis="UNOBSERVED"`.
    Never influences MACHINE_PASS / blocking_failures.
    """
    gw = doctor_obj.get("gpu_window_slots") if isinstance(doctor_obj, dict) else None
    lwp = gw.get("live_window_probe") if isinstance(gw, dict) else None
    if not isinstance(lwp, dict):
        return {"observed": False, "maps_diagnosis": "UNOBSERVED", "maps_live_peak_mib": None}
    clients = lwp.get("clients") if isinstance(lwp.get("clients"), dict) else {}
    maps = clients.get("Maps") if isinstance(clients.get("Maps"), dict) else {}
    live_peak = maps.get("live_peak_mib")
    return {
        "observed": bool(lwp.get("observed")),
        "maps_diagnosis": lwp.get("maps_diagnosis") or "UNOBSERVED",
        "maps_live_peak_mib": live_peak if isinstance(live_peak, int) and not isinstance(live_peak, bool) else None,
    }


def _scan_klog_cfsz(wave_dir: Path, audio_timeline_mod: Any = None) -> dict[str, Any]:
    """Host Task #36: read-only count of Phase 98D `'cfsz'` frame-size negotiation log lines in wave klog.

    Lines duplicated verbatim across overlapping klog files (early/full) are counted once (per-line max
    over files). No klog / unreadable klog -> `cfsz_negotiation_hits=0` (never blocking).
    """
    empty = {"klog_found": False, "cfsz_negotiation_hits": 0, "cfsz_distinct_replies": []}
    try:
        mod = audio_timeline_mod or _load_audio_timeline_module()
        files = mod.discover_klog_files(wave_dir)
    except Exception:
        return empty
    merged: dict[str, int] = {}
    replies: set[int] = set()
    for fp in files:
        try:
            lines = mod._read_text_lines(fp)
        except Exception:
            continue
        per_file: dict[str, int] = {}
        for line in lines:
            m = RE_CFSZ_QUERY.search(line)
            if m:
                per_file[line] = per_file.get(line, 0) + 1
                replies.add(int(m.group(2)))
        for k, v in per_file.items():
            merged[k] = max(merged.get(k, 0), v)
    return {
        "klog_found": True,
        "cfsz_negotiation_hits": sum(merged.values()),
        "cfsz_distinct_replies": sorted(replies),
    }


def _wave_observability(
    doctor_obj: dict[str, Any] | None, wave_dir: Path, audio_timeline_mod: Any = None
) -> dict[str, Any]:
    """Pure-observation per-wave fields merged into each wave result (never affects `ok`)."""
    cf = _scan_klog_cfsz(wave_dir, audio_timeline_mod=audio_timeline_mod)
    return {
        "live_window_probe": _summarize_live_window_probe(doctor_obj),
        "cfsz_negotiation_hits": cf["cfsz_negotiation_hits"],
        "cfsz_negotiation": cf,
    }


def _apply_compositor_check(
    wave: str, doctor: dict[str, Any] | None, checks: dict[str, Any], failures: list[str]
) -> None:
    comp = _extract_compositor_telemetry(doctor)
    checks["compositor_stall"] = comp
    if not comp["ok"]:
        failures.append(f"{wave}:compositor_stall_detected:{comp['max_streak_frames']}")


def _extract_crash_status(
    triage_obj: dict[str, Any] | None,
    summary_obj: dict[str, Any] | None,
) -> dict[str, Any]:
    blocking_triage = (
        int(triage_obj.get("blocking_crash_count"))
        if isinstance(triage_obj, dict) and triage_obj.get("blocking_crash_count") is not None
        else None
    )
    total_triage = (
        int(triage_obj.get("crash_count"))
        if isinstance(triage_obj, dict) and triage_obj.get("crash_count") is not None
        else None
    )
    sum_tri = (summary_obj or {}).get("crash_triage") if isinstance(summary_obj, dict) else None
    blocking_summary = (
        int(sum_tri.get("blocking"))
        if isinstance(sum_tri, dict) and sum_tri.get("blocking") is not None
        else None
    )
    blocking = blocking_triage if blocking_triage is not None else blocking_summary
    ok = (
        blocking_triage is not None
        and blocking_triage == 0
        and (blocking_summary is None or blocking_summary == 0)
    )
    return {
        "ok": ok,
        "blocking": blocking,
        "total": total_triage,
        "summary_blocking": blocking_summary,
    }


def _run_audio_timeline_readonly(wave_dir: Path, audio_timeline_mod: Any = None) -> dict[str, Any]:
    mod = audio_timeline_mod or _load_audio_timeline_module()
    try:
        rep = mod.analyze_path(wave_dir)
    except Exception as exc:
        return {
            "ok": False,
            "error": str(exc),
            "verdict": "error",
            "bindfs_observed": False,
            "bindfs_ok": False,
            "bindfs_failed": False,
            "bindfs_result": None,
            "bindfs_errno": None,
            "hal_loaded": False,
            "routing_mode": None,
            "playback_startio_pass": 0,
            "playback_stereo_pass": 0,
            "max_playback_nonzero_pcm": 0,
            "opts_0x20000000_unreleased": 0,
            "prewarm_stripped_total": 0,
            "prewarm_skipped_total": 0,
            "start_probe_total": 0,
            "start_probe_ok_count": 0,
            "start_probe_err_66681_count": 0,
            "start_probe_max_dt_ms": 0,
            "decode_clock_stall_pairs": 0,
            "severe_block_count": 0,
            "reasons": [f"audio_timeline_error:{exc}"],
        }
    hm = rep.get("hal_mount") or {}
    ds = rep.get("daemon_summary") or {}
    avt = (rep.get("av_session_events") or {}).get("totals") or {}
    sp = rep.get("start_probes") or {}
    pp = rep.get("play_problems") or {}
    dg = rep.get("diagnosis") or {}
    return {
        "ok": True,
        "verdict": dg.get("verdict"),
        "bindfs_observed": bool(hm.get("bindfs_observed")),
        "bindfs_ok": bool(hm.get("bindfs_ok")),
        "bindfs_failed": bool(hm.get("bindfs_failed")),
        "bindfs_result": hm.get("bindfs_result"),
        "bindfs_errno": hm.get("bindfs_errno"),
        "hal_loaded": bool(hm.get("audio_hal_loaded")),
        "routing_mode": hm.get("routing_mode"),
        "routes": [r.get("route") or "<empty>" for r in (hm.get("audio_routes") or [])],
        "playback_startio_pass": int(ds.get("playback_pass_count") or 0),
        "playback_stereo_pass": int(ds.get("playback_stereo_pass_count") or 0),
        "max_playback_nonzero_pcm": int(ds.get("max_playback_nonzero") or 0),
        "opts_0x20000000_unreleased": int(avt.get("opts_0x20000000_unreleased_total") or 0),
        "prewarm_stripped_total": int(avt.get("prewarm_stripped_total") or 0),
        "prewarm_skipped_total": int(avt.get("prewarm_skipped_total") or 0),
        "start_probe_total": int(sp.get("total_count") or 0),
        "start_probe_ok_count": int(sp.get("ok_count") or 0),
        "start_probe_err_66681_count": int(sp.get("err_66681_count") or 0),
        "start_probe_max_dt_ms": int(sp.get("max_dt_ms") or 0),
        "decode_clock_stall_pairs": int(pp.get("decode_clock_stall_pairs") or 0),
        "severe_block_count": int(pp.get("severe_block_count") or 0),
        "system_sounds_count": int(pp.get("system_sounds_count") or 0),
        "reasons": list(dg.get("reasons") or []),
    }


def _collect_visual_pngs(wave_tag: str, paths: list[Path]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for p in paths:
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        st = _check_png(p)
        if st["ok"]:
            items.append(
                {
                    "wave": wave_tag,
                    "name": p.name,
                    "path": str(p),
                    "bytes": st["bytes"],
                }
            )
    return items


def audit_wave_obs15_16(wave_dir: Path, *, audio_timeline_mod: Any = None) -> dict[str, Any]:
    """Audit Wave 1 (OBS-15 rotation & OBS-16 Control Center) artifacts."""
    wave_dir = Path(wave_dir)
    failures: list[str] = []
    checks: dict[str, dict[str, Any]] = {}
    visual_pngs: list[dict[str, Any]] = []

    if not wave_dir.is_dir():
        msg = f"wave1_obs15_16:missing_directory:{wave_dir.name}"
        return {
            "wave": "wave1_obs15_16",
            "dir_name": wave_dir.name,
            "ok": False,
            "checks": {},
            "blocking_failures": [msg],
            "visual_review_pngs": [],
        }

    summary, err_s = _load_json_file(wave_dir / "summary.json")
    doctor, err_d = _load_json_file(wave_dir / "doctor.json")
    triage, err_t = _load_json_file(wave_dir / "crash-triage.json")

    for label, err in (("summary.json", err_s), ("doctor.json", err_d), ("crash-triage.json", err_t)):
        if err:
            failures.append(f"wave1_obs15_16:{err}")
    if summary is None:
        summary = {}

    # 1. Verdict
    v_obj = summary.get("obs15_16_verdict") if isinstance(summary.get("obs15_16_verdict"), dict) else {}
    verdict_str = str(v_obj.get("verdict") or "MISSING")
    v_reasons = list(v_obj.get("reasons") or [])
    v_ok = verdict_str == "PASS" and not v_reasons
    checks["verdict"] = {"ok": v_ok, "verdict": verdict_str, "reasons": v_reasons}
    if not v_ok:
        failures.append(f"wave1_obs15_16:verdict_not_pass:{verdict_str}:{v_reasons}")

    # 2. 4-way rotation [4, 1, 3, 2, 4]
    rot_actual = v_obj.get("rotation_actual")
    if not isinstance(rot_actual, list):
        steps = summary.get("rotation_25deg_steps")
        if isinstance(steps, list):
            rot_actual = [st.get("actual_ori") for st in steps if isinstance(st, dict)]
        else:
            rot_actual = []
    rot_ok = rot_actual == EXPECTED_ROTATION_SEQ
    checks["rotation_4way"] = {
        "ok": rot_ok,
        "actual": rot_actual,
        "expected": EXPECTED_ROTATION_SEQ,
    }
    if not rot_ok:
        failures.append(f"wave1_obs15_16:rotation_mismatch:actual={rot_actual},expected={EXPECTED_ROTATION_SEQ}")

    # 3. CC first-pull Page 1 pixels (white_pct > 3.5 & blue_pixels > 400)
    cc_p1 = summary.get("cc_first_pull_p1_pixels") if isinstance(summary.get("cc_first_pull_p1_pixels"), dict) else {}
    white_pct = float(cc_p1.get("white_pct") or 0.0)
    blue_px = int(cc_p1.get("blue_pixels") or 0)
    page1_vis = bool(cc_p1.get("page1_visible"))
    cc_p1_ok = page1_vis and white_pct > 3.5 and blue_px > 400
    checks["cc_first_pull_p1"] = {
        "ok": cc_p1_ok,
        "page1_visible": page1_vis,
        "white_pct": white_pct,
        "blue_pixels": blue_px,
    }
    if not cc_p1_ok:
        failures.append(
            f"wave1_obs15_16:cc_first_pull_p1_failed:visible={page1_vis},white_pct={white_pct},blue={blue_px}"
        )

    # 4. Orientation lock toggle (0 -> 1 -> 0)
    lock_on = summary.get("orient_lock_on_status") if isinstance(summary.get("orient_lock_on_status"), dict) else {}
    lock_off = summary.get("orient_lock_off_status") if isinstance(summary.get("orient_lock_off_status"), dict) else {}
    lock_ok = lock_on.get("locked") == 1 and lock_off.get("locked") == 0
    checks["orient_lock_toggle"] = {
        "ok": lock_ok,
        "on_locked": lock_on.get("locked"),
        "off_locked": lock_off.get("locked"),
    }
    if not lock_ok:
        failures.append(
            f"wave1_obs15_16:orient_lock_toggle_failed:on={lock_on.get('locked')},off={lock_off.get('locked')}"
        )

    # 5. CC Page 2 Media diff
    cc_p2 = summary.get("cc_p2_media_diff") if isinstance(summary.get("cc_p2_media_diff"), dict) else {}
    p2_diff = float(cc_p2.get("mean_abs_diff") or 0.0)
    p2_nb = float(cc_p2.get("b_nonblack_pct") or 0.0)
    cc_p2_ok = p2_diff > 2.0 and p2_nb > 5.0
    checks["cc_p2_media_diff"] = {
        "ok": cc_p2_ok,
        "mean_abs_diff": p2_diff,
        "b_nonblack_pct": p2_nb,
    }
    if not cc_p2_ok:
        failures.append(f"wave1_obs15_16:cc_p2_media_diff_failed:diff={p2_diff},nonblack_pct={p2_nb}")

    # 5b. Phase 101A Gate #7 anti-false-green checks (when present in summary.json)
    boot_ori = summary.get("boot_orient_status")
    if isinstance(boot_ori, dict):
        boot_ok = boot_ori.get("locked") == 0 and boot_ori.get("active_ori") == 4
        for wk in ("home_ori", "sb_ori"):
            wv = boot_ori.get(wk)
            if wv is not None and int(wv) > 0 and int(wv) != 4:
                boot_ok = False
        checks["boot_orient_native_wori4"] = {"ok": boot_ok, "status": boot_ori}
        if not boot_ok:
            failures.append(f"wave1_obs15_16:boot_orient_not_upright_wori4:{boot_ori}")

    cc_p1_st = summary.get("cc_first_pull_p1_status")
    if isinstance(cc_p1_st, dict):
        cc_st_ok = cc_p1_st.get("cc_state") == 2
        checks["cc_first_pull_state"] = {"ok": cc_st_ok, "cc_state": cc_p1_st.get("cc_state")}
        if not cc_st_ok:
            failures.append(f"wave1_obs15_16:cc_first_pull_state_not_2:{cc_p1_st.get('cc_state')}")

    cc_dis_st = summary.get("cc_after_dismiss_status")
    if isinstance(cc_dis_st, dict):
        cc_dis_ok = cc_dis_st.get("cc_state") == 0
        checks["cc_after_dismiss_state"] = {"ok": cc_dis_ok, "cc_state": cc_dis_st.get("cc_state")}
        if not cc_dis_ok:
            failures.append(f"wave1_obs15_16:cc_after_dismiss_state_not_0:{cc_dis_st.get('cc_state')}")

    obs_klog = summary.get("obs15_16_klog")
    if isinstance(obs_klog, dict):
        hooks_ok = int(obs_klog.get("cc_hooks_installed") or 0) == 4
        prewarm_ok = bool(obs_klog.get("cc_prewarm_complete"))
        slpi_live = obs_klog.get("slpi_live_accel")
        slpi_ok = True if slpi_live is None else (isinstance(slpi_live, dict) and bool(slpi_live.get("ok")))
        klog_gate_ok = hooks_ok and prewarm_ok and slpi_ok
        checks["obs15_16_klog_gate7"] = {
            "ok": klog_gate_ok,
            "cc_hooks_installed": obs_klog.get("cc_hooks_installed"),
            "cc_prewarm_complete": prewarm_ok,
            "slpi_live_ok": slpi_ok,
        }
        if not hooks_ok:
            failures.append(f"wave1_obs15_16:cc_hooks_not_4:{obs_klog.get('cc_hooks_installed')}")
        if not prewarm_ok:
            failures.append("wave1_obs15_16:cc_prewarm_not_complete")
        if not slpi_ok:
            failures.append(f"wave1_obs15_16:slpi_live_accel_unhealthy:{slpi_live}")

    cc_4way = summary.get("cc_4way_checks")
    if isinstance(cc_4way, list):
        by_ori = {int(x["ori"]): x for x in cc_4way if isinstance(x, dict) and x.get("ori") in (1, 2, 3, 4)}
        bad_4way: list[str] = []
        for req_o in (4, 1, 3, 2):
            ent = by_ori.get(req_o)
            if ent is None:
                bad_4way.append(f"missing:{req_o}")
                continue
            px = ent.get("pixels") if isinstance(ent.get("pixels"), dict) else {}
            ps = ent.get("pull_status") if isinstance(ent.get("pull_status"), dict) else {}
            ds = ent.get("dismiss_status") if isinstance(ent.get("dismiss_status"), dict) else {}
            if not px.get("page1_visible") or ps.get("active_ori") != req_o or ps.get("cc_state") != 2 or ds.get("cc_state") != 0:
                bad_4way.append(f"ori{req_o}:vis={px.get('page1_visible')},act={ps.get('active_ori')},cc={ps.get('cc_state')},dis={ds.get('cc_state')}")
        checks["cc_4way_pull"] = {"ok": len(bad_4way) == 0, "bad": bad_4way}
        if bad_4way:
            failures.append(f"wave1_obs15_16:cc_4way_failed:{','.join(bad_4way)}")

    # 6. Doctor 0/12 redlines
    if doctor is not None:
        doc_st = _extract_redline_status(doctor)
    else:
        doc_st = {"ok": False, "verdict": "MISSING", "total_redline_hits": -1, "failed_categories": ["missing_doctor_json"]}
    checks["doctor_redlines"] = doc_st
    if not doc_st["ok"]:
        failures.append(
            f"wave1_obs15_16:doctor_redlines_failed:verdict={doc_st['verdict']},failed={doc_st['failed_categories']}"
        )

    _apply_compositor_check("wave1_obs15_16", doctor, checks, failures)

    # 7. Crash triage blocking == 0
    cr_st = _extract_crash_status(triage, summary)
    checks["crash_triage"] = cr_st
    if not cr_st["ok"]:
        failures.append(f"wave1_obs15_16:crash_triage_blocking:{cr_st['blocking']}")

    # 8. Required PNGs exist & non-empty
    shots_dir = wave_dir / "shots"
    missing_pngs: list[str] = []
    present_paths: list[Path] = []
    for nm in WAVE1_REQUIRED_PNGS:
        p = shots_dir / nm
        if _check_png(p)["ok"]:
            present_paths.append(p)
        else:
            missing_pngs.append(nm)
    png_ok = len(missing_pngs) == 0
    checks["required_pngs"] = {
        "ok": png_ok,
        "required_count": len(WAVE1_REQUIRED_PNGS),
        "present_count": len(present_paths),
        "missing": missing_pngs,
    }
    if not png_ok:
        failures.append(f"wave1_obs15_16:missing_or_empty_pngs:{','.join(missing_pngs)}")

    visual_pngs = _collect_visual_pngs("wave1_obs15_16", present_paths)

    return {
        "wave": "wave1_obs15_16",
        "dir_name": wave_dir.name,
        **_wave_observability(doctor, wave_dir, audio_timeline_mod),
        "ok": len(failures) == 0,
        "checks": checks,
        "blocking_failures": failures,
        "visual_review_pngs": visual_pngs,
    }


def _audit_camera_to_photos(summary: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    cam = summary.get("camera_photos") if isinstance(summary.get("camera_photos"), dict) else {}
    stage = cam.get("stage_klog") if isinstance(cam.get("stage_klog"), dict) else {}
    vf_ok = bool(cam.get("viewfinder_ok"))
    thumb_ok = bool(cam.get("thumb_updated"))
    photos_ok = bool(cam.get("photos_opened"))
    via = str(cam.get("opened_via") or "")
    open_pass = int(stage.get("open_pass_count") or 0)
    photo_exif = int(stage.get("photo_exif_count") or 0)
    reasons: list[str] = []
    if not vf_ok:
        reasons.append("viewfinder_blank_or_missing")
    if not thumb_ok:
        reasons.append("thumb_not_updated")
    if not photos_ok or via != "camera_thumb":
        reasons.append(f"photos_via_thumb_failed(opened={photos_ok},via={via})")
    if open_pass < 1:
        reasons.append("stage_open_pass_missing")
    if photo_exif < 1:
        reasons.append("stage_photo_exif_missing")
    return (
        {
            "ok": len(reasons) == 0,
            "viewfinder_ok": vf_ok,
            "thumb_updated": thumb_ok,
            "photos_opened": photos_ok,
            "opened_via": via,
            "stage_open_pass_count": open_pass,
            "stage_photo_exif_count": photo_exif,
            "reasons": reasons,
        },
        reasons,
    )


def audit_wave_delivery(
    wave_dir: Path,
    *,
    audio_timeline_mod: Any = None,
) -> dict[str, Any]:
    """Audit Wave 2 (full-feature delivery-gate) artifacts + zizhan-audio-timeline."""
    wave_dir = Path(wave_dir)
    failures: list[str] = []
    checks: dict[str, dict[str, Any]] = {}

    if not wave_dir.is_dir():
        msg = f"wave2_delivery:missing_directory:{wave_dir.name}"
        return {
            "wave": "wave2_delivery",
            "dir_name": wave_dir.name,
            "ok": False,
            "checks": {},
            "audio_timeline": {},
            "blocking_failures": [msg],
            "visual_review_pngs": [],
        }

    summary, err_s = _load_json_file(wave_dir / "summary.json")
    doctor, err_d = _load_json_file(wave_dir / "doctor.json")
    triage, err_t = _load_json_file(wave_dir / "crash-triage.json")

    for err in (err_s, err_d, err_t):
        if err:
            failures.append(f"wave2_delivery:{err}")
    if summary is None:
        summary = {}

    # 1. delivery_gate_verdict == PASS
    v_obj = summary.get("delivery_gate_verdict") if isinstance(summary.get("delivery_gate_verdict"), dict) else {}
    v_str = str(v_obj.get("verdict") or "MISSING")
    v_reasons = list(v_obj.get("reasons") or [])
    v_ok = v_str == "PASS" and not v_reasons
    checks["delivery_gate_verdict"] = {"ok": v_ok, "verdict": v_str, "reasons": v_reasons}
    if not v_ok:
        failures.append(f"wave2_delivery:delivery_gate_verdict={v_str}:reasons={v_reasons}")

    # 2. 18/18 Apps
    apps = summary.get("apps_18") if isinstance(summary.get("apps_18"), dict) else {}
    apps_total = int(apps.get("total") or 0)
    apps_nonblack = int(apps.get("nonblack_ok") or 0)
    missing_spawns = list(apps.get("missing_spawns") or [])
    trans_failed = list(apps.get("transition_failed") or [])
    apps_ok = apps_total >= 18 and apps_nonblack >= apps_total and not missing_spawns and not trans_failed
    checks["apps_18"] = {
        "ok": apps_ok,
        "nonblack_ok": apps_nonblack,
        "total": apps_total,
        "missing_spawns": missing_spawns,
        "transition_failed": trans_failed,
    }
    if not apps_ok:
        failures.append(
            f"wave2_delivery:apps_18_failed:{apps_nonblack}/{apps_total},missing_spawns={missing_spawns},transition_failed={trans_failed}"
        )

    # 3. Safari real motion + stage non-zero PCM
    saf = summary.get("safari_av") if isinstance(summary.get("safari_av"), dict) else {}
    saf_mot = saf.get("motion") if isinstance(saf.get("motion"), dict) else {}
    saf_st = saf.get("stage_klog") if isinstance(saf.get("stage_klog"), dict) else {}
    saf_pcm = saf_st.get("audio_pcm") if isinstance(saf_st.get("audio_pcm"), dict) else {}
    saf_motion_ok = bool(saf_mot.get("ok")) and int(saf_mot.get("moving_pairs") or 0) >= 2
    saf_webkit_ok = int(saf_st.get("webkit_media_hits") or 0) >= 1
    saf_pcm_ok = bool(saf_pcm.get("ok")) and int(saf_pcm.get("nonzero_sessions") or 0) >= 1
    checks["safari_av"] = {
        "ok": saf_motion_ok and saf_webkit_ok and saf_pcm_ok,
        "motion_ok": saf_motion_ok,
        "moving_pairs": int(saf_mot.get("moving_pairs") or 0),
        "webkit_media_hits": int(saf_st.get("webkit_media_hits") or 0),
        "stage_pcm_ok": saf_pcm_ok,
        "stage_pcm_nonzero_sessions": int(saf_pcm.get("nonzero_sessions") or 0),
    }
    if not saf_motion_ok:
        failures.append(f"wave2_delivery:safari_motion_failed:pairs={saf_mot.get('moving_pairs')}")
    if not saf_webkit_ok:
        failures.append("wave2_delivery:safari_webkit_media_hits_missing")
    if not saf_pcm_ok:
        failures.append(
            f"wave2_delivery:safari_stage_audio_pcm_missing(OBS-17/C2):nonzero_sessions={saf_pcm.get('nonzero_sessions')}"
        )

    # 4. Native Bilibili real motion + upright aspect + stage stereo non-zero PCM
    bili = summary.get("bilibili_av") if isinstance(summary.get("bilibili_av"), dict) else {}
    bili_mot = bili.get("motion") if isinstance(bili.get("motion"), dict) else {}
    bili_st = bili.get("stage_klog") if isinstance(bili.get("stage_klog"), dict) else {}
    bili_pcm = bili_st.get("audio_pcm") if isinstance(bili_st.get("audio_pcm"), dict) else {}
    bili_motion_ok = bool(bili_mot.get("ok")) and int(bili_mot.get("moving_pairs") or 0) >= 2
    bili_aspect_ok = bool(bili.get("upright_aspect_ok"))
    bili_stereo_ok = bool(bili_pcm.get("stereo_ok")) and int(bili_pcm.get("stereo_sessions") or 0) >= 1
    checks["bilibili_av"] = {
        "ok": bili_motion_ok and bili_aspect_ok and bili_stereo_ok,
        "motion_ok": bili_motion_ok,
        "moving_pairs": int(bili_mot.get("moving_pairs") or 0),
        "upright_aspect_ok": bili_aspect_ok,
        "stage_stereo_pcm_ok": bili_stereo_ok,
        "stage_stereo_sessions": int(bili_pcm.get("stereo_sessions") or 0),
    }
    if not bili_motion_ok:
        failures.append(f"wave2_delivery:bilibili_motion_failed:pairs={bili_mot.get('moving_pairs')}")
    if not bili_aspect_ok:
        failures.append("wave2_delivery:bilibili_aspect_ratio_invalid")
    if not bili_stereo_ok:
        failures.append(
            f"wave2_delivery:bilibili_stage_stereo_pcm_missing(OBS-17/C2):stereo_sessions={bili_pcm.get('stereo_sessions')}"
        )

    # 5. Camera -> Photos (OBS-12)
    cam_check, cam_reasons = _audit_camera_to_photos(summary)
    checks["camera_to_photos"] = cam_check
    if not cam_check["ok"]:
        failures.append(f"wave2_delivery:camera_to_photos_failed:{','.join(cam_reasons)}")

    # 6. Outer cover & sleep/wake (OBS-01)
    outer = summary.get("outer_sleep") if isinstance(summary.get("outer_sleep"), dict) else {}
    kinv = summary.get("klog_invariants") if isinstance(summary.get("klog_invariants"), dict) else {}
    obs01 = kinv.get("obs01_sleep") if isinstance(kinv.get("obs01_sleep"), dict) else {}
    outer_ok = bool(outer.get("outer_ok")) and bool(outer.get("sleep_wake_ok")) and bool(obs01.get("ok"))
    checks["outer_sleep_obs01"] = {
        "ok": outer_ok,
        "outer_ok": bool(outer.get("outer_ok")),
        "sleep_wake_ok": bool(outer.get("sleep_wake_ok")),
        "obs01_klog_ok": bool(obs01.get("ok")),
        "saved_max": int(obs01.get("saved_max") or 0),
    }
    if not outer_ok:
        failures.append(
            f"wave2_delivery:outer_sleep_obs01_failed:outer={outer.get('outer_ok')},wake={outer.get('sleep_wake_ok')},obs01={obs01.get('ok')}"
        )

    # 7. Doctor 0/12 redlines
    if doctor is not None:
        doc_st = _extract_redline_status(doctor)
    else:
        doc_st = {"ok": False, "verdict": "MISSING", "total_redline_hits": -1, "failed_categories": ["missing_doctor_json"]}
    checks["doctor_redlines"] = doc_st
    if not doc_st["ok"]:
        failures.append(
            f"wave2_delivery:doctor_redlines_failed:verdict={doc_st['verdict']},failed={doc_st['failed_categories']}"
        )

    _apply_compositor_check("wave2_delivery", doctor, checks, failures)

    # 8. Crash triage blocking == 0
    cr_st = _extract_crash_status(triage, summary)
    checks["crash_triage"] = cr_st
    if not cr_st["ok"]:
        failures.append(f"wave2_delivery:crash_triage_blocking:{cr_st['blocking']}")

    # 9. Silence dry-run invariant (PRM 42 + dry=1)
    sil = kinv.get("silence_invariant") if isinstance(kinv.get("silence_invariant"), dict) else {}
    sil_ok = (
        bool(sil.get("ok"))
        and bool(sil.get("prm42_seen"))
        and bool(sil.get("amp_dry1_seen"))
        and int(sil.get("live_audio_forbidden_hits") or 0) == 0
    )
    checks["silence_invariant"] = {
        "ok": sil_ok,
        "prm42_seen": bool(sil.get("prm42_seen")),
        "amp_dry1_seen": bool(sil.get("amp_dry1_seen")),
        "live_audio_forbidden_hits": int(sil.get("live_audio_forbidden_hits") or 0),
    }
    if not sil_ok:
        failures.append(
            f"wave2_delivery:silence_invariant_failed:prm42={sil.get('prm42_seen')},dry1={sil.get('amp_dry1_seen')},live_hits={sil.get('live_audio_forbidden_hits')}"
        )

    # 10. Wi-Fi / BT / GPU BO invariants
    wifi_ok = bool((kinv.get("wifi_dhcp") or {}).get("ok"))
    bt_ok = bool((kinv.get("bt_ibs") or {}).get("ok"))
    bo_ok = bool((kinv.get("gpu_bo_pool") or {}).get("ok"))
    checks["core_klog_invariants"] = {
        "ok": wifi_ok and bt_ok and bo_ok,
        "wifi_dhcp_ok": wifi_ok,
        "bt_ibs_ok": bt_ok,
        "gpu_bo_pool_ok": bo_ok,
    }
    if not (wifi_ok and bt_ok and bo_ok):
        failures.append(
            f"wave2_delivery:core_klog_invariants_failed:wifi={wifi_ok},bt={bt_ok},gpu_bo={bo_ok}"
        )

    # 11. Live read-only zizhan-audio-timeline verification (bindfs_ok=True & verdict == startio_healthy)
    tl = _run_audio_timeline_readonly(wave_dir, audio_timeline_mod=audio_timeline_mod)
    tl_bindfs_ok = bool(tl.get("bindfs_ok")) and bool(tl.get("hal_loaded"))
    tl_healthy = tl.get("verdict") == "startio_healthy"
    tl_ok = bool(tl.get("ok")) and tl_bindfs_ok and tl_healthy
    checks["audio_timeline"] = {
        "ok": tl_ok,
        "bindfs_ok": bool(tl.get("bindfs_ok")),
        "hal_loaded": bool(tl.get("hal_loaded")),
        "routing_mode": tl.get("routing_mode"),
        "verdict": tl.get("verdict"),
        "playback_startio_pass": int(tl.get("playback_startio_pass") or 0),
        "max_playback_nonzero_pcm": int(tl.get("max_playback_nonzero_pcm") or 0),
        "opts_0x20000000_unreleased": int(tl.get("opts_0x20000000_unreleased") or 0),
        "prewarm_stripped_total": int(tl.get("prewarm_stripped_total") or 0),
        "prewarm_skipped_total": int(tl.get("prewarm_skipped_total") or 0),
        "start_probe_total": int(tl.get("start_probe_total") or 0),
        "start_probe_ok_count": int(tl.get("start_probe_ok_count") or 0),
        "start_probe_err_66681_count": int(tl.get("start_probe_err_66681_count") or 0),
        "start_probe_max_dt_ms": int(tl.get("start_probe_max_dt_ms") or 0),
        "decode_clock_stall_pairs": int(tl.get("decode_clock_stall_pairs") or 0),
        "reasons": list(tl.get("reasons") or []),
    }
    if not tl.get("ok"):
        failures.append(f"wave2_delivery:audio_timeline_error:{tl.get('error')}")
    else:
        if not tl_bindfs_ok:
            failures.append(
                f"wave2_delivery:audio_hal_bindfs_or_load_failed:bindfs_ok={tl.get('bindfs_ok')},"
                f"result={tl.get('bindfs_result')},errno={tl.get('bindfs_errno')},hal_loaded={tl.get('hal_loaded')}"
            )
        if not tl_healthy:
            is_c2 = (
                tl.get("verdict") == "cold_startio_blocked"
                or int(tl.get("start_probe_err_66681_count") or 0) > 0
            )
            tag = "OBS-17/C2" if is_c2 else "audio_timeline"
            failures.append(
                f"wave2_delivery:audio_timeline_not_healthy({tag}):verdict={tl.get('verdict')},"
                f"playback_pass={tl.get('playback_startio_pass')},err_66681={tl.get('start_probe_err_66681_count')},"
                f"stall_pairs={tl.get('decode_clock_stall_pairs')}"
            )

    # 12. Required PNGs exist & non-empty + full visual_review_pngs inventory
    shots_dir = wave_dir / "shots"
    req_pngs = list(WAVE2_REQUIRED_CORE_PNGS)
    fold_cycles = int(outer.get("fold_cycles") or 1)
    if fold_cycles >= 2:
        req_pngs.extend(["05-fold-2-outer.png", "05-fold-2-inner.png"])
    missing_pngs: list[str] = []
    for nm in req_pngs:
        if not _check_png(shots_dir / nm)["ok"]:
            missing_pngs.append(nm)
    png_ok = len(missing_pngs) == 0
    all_png_paths = (
        sorted(p for p in shots_dir.iterdir() if p.is_file() and p.suffix.lower() == ".png")
        if shots_dir.is_dir()
        else []
    )
    visual_pngs = _collect_visual_pngs("wave2_delivery", all_png_paths)
    checks["required_pngs"] = {
        "ok": png_ok,
        "required_count": len(req_pngs),
        "total_valid_pngs": len(visual_pngs),
        "missing": missing_pngs,
    }
    if not png_ok:
        failures.append(f"wave2_delivery:missing_or_empty_pngs:{','.join(missing_pngs)}")

    return {
        "wave": "wave2_delivery",
        "dir_name": wave_dir.name,
        **_wave_observability(doctor, wave_dir, audio_timeline_mod),
        "ok": len(failures) == 0,
        "checks": checks,
        "audio_timeline": tl,
        "blocking_failures": failures,
        "visual_review_pngs": visual_pngs,
    }


def _scan_klog_imx766_wm24(wave_dir: Path, audio_timeline_mod: Any = None) -> dict[str, Any]:
    """Read-only scan of Wave 3 klog for IMX766 C-PHY LOCKED ife0=1 wm24=... lines."""
    mod = audio_timeline_mod or _load_audio_timeline_module()
    try:
        files = mod.discover_klog_files(wave_dir)
    except FileNotFoundError:
        return {"klog_found": False, "ife0_lock_hits": 0, "wm24_nonzero_hits": 0, "wm24_values": []}
    ife0_hits = 0
    wm24_vals: list[str] = []
    for fp in files:
        for line in mod._read_text_lines(fp):
            m = RE_IMX766_IFE0_LOCK.search(line)
            if m:
                ife0_hits += 1
                if m.group(1):
                    wm24_vals.append(m.group(1))
    nonzero_vals = [v for v in wm24_vals if int(v, 16) != 0]
    return {
        "klog_found": True,
        "ife0_lock_hits": ife0_hits,
        "wm24_nonzero_hits": len(nonzero_vals),
        "wm24_values": sorted(set(wm24_vals)),
    }


def audit_wave_cam(
    wave_dir: Path,
    *,
    audio_timeline_mod: Any = None,
) -> dict[str, Any]:
    """Audit optional Wave 3 (v63-cam IMX766 IFE_0 WM24 precheck) artifacts."""
    wave_dir = Path(wave_dir)
    failures: list[str] = []
    checks: dict[str, dict[str, Any]] = {}

    if not wave_dir.is_dir():
        msg = f"wave3_cam:missing_directory:{wave_dir.name}"
        return {
            "wave": "wave3_cam",
            "dir_name": wave_dir.name,
            "ok": False,
            "core_cam_checks_ok": False,
            "checks": {},
            "audio_timeline": {},
            "blocking_failures": [msg],
            "visual_review_pngs": [],
        }

    summary, err_s = _load_json_file(wave_dir / "summary.json")
    doctor, err_d = _load_json_file(wave_dir / "doctor.json")
    triage, err_t = _load_json_file(wave_dir / "crash-triage.json")

    for err in (err_s, err_d, err_t):
        if err:
            failures.append(f"wave3_cam:{err}")
    if summary is None:
        summary = {}

    # 1. IMX766 IFE_0 WM24 lock
    cam_doc = (doctor or {}).get("camera_imx766") if isinstance(doctor, dict) else None
    cam_doc = cam_doc if isinstance(cam_doc, dict) else {}
    doc_ife0_locked = bool(cam_doc.get("imx766_locked_ife0"))
    kinv_cam = (summary.get("klog_invariants") or {}).get("camera") if isinstance(summary.get("klog_invariants"), dict) else {}
    sum_lock_cnt = int((kinv_cam or {}).get("imx766_locked_count") or 0)
    klog_scan = _scan_klog_imx766_wm24(wave_dir, audio_timeline_mod=audio_timeline_mod)
    wm24_ok = (not klog_scan["klog_found"]) or (
        klog_scan["ife0_lock_hits"] >= 1
        and (not klog_scan["wm24_values"] or klog_scan["wm24_nonzero_hits"] >= 1)
    )
    imx_ok = (doc_ife0_locked or sum_lock_cnt >= 1) and wm24_ok
    checks["imx766_ife0_wm24_locked"] = {
        "ok": imx_ok,
        "doctor_imx766_locked_ife0": doc_ife0_locked,
        "summary_imx766_locked_count": sum_lock_cnt,
        "klog_ife0_lock_hits": klog_scan["ife0_lock_hits"],
        "wm24_values": klog_scan["wm24_values"],
    }
    if not imx_ok:
        failures.append(
            f"wave3_cam:imx766_ife0_wm24_lock_missing:doc_locked={doc_ife0_locked},cnt={sum_lock_cnt},wm24={klog_scan['wm24_values']}"
        )

    # 2. ov13b10_fallback == 0
    fb_val = cam_doc.get("ov13b10_fallback_count")
    fb_ok = fb_val is not None and int(fb_val) == 0
    checks["ov13b10_fallback_zero"] = {
        "ok": fb_ok,
        "ov13b10_fallback_count": fb_val,
    }
    if not fb_ok:
        failures.append(f"wave3_cam:ov13b10_fallback_nonzero_or_missing:{fb_val}")

    # 3. Doctor 0/12 redlines
    if doctor is not None:
        doc_st = _extract_redline_status(doctor)
    else:
        doc_st = {"ok": False, "verdict": "MISSING", "total_redline_hits": -1, "failed_categories": ["missing_doctor_json"]}
    checks["doctor_redlines"] = doc_st
    if not doc_st["ok"]:
        failures.append(
            f"wave3_cam:doctor_redlines_failed:verdict={doc_st['verdict']},failed={doc_st['failed_categories']}"
        )

    _apply_compositor_check("wave3_cam", doctor, checks, failures)

    # 4. Crash triage blocking == 0
    cr_st = _extract_crash_status(triage, summary)
    checks["crash_triage"] = cr_st
    if not cr_st["ok"]:
        failures.append(f"wave3_cam:crash_triage_blocking:{cr_st['blocking']}")

    # 5. Camera -> Photos (OBS-12)
    cam_check, cam_reasons = _audit_camera_to_photos(summary)
    checks["camera_to_photos"] = cam_check
    if not cam_check["ok"]:
        failures.append(f"wave3_cam:camera_to_photos_failed:{','.join(cam_reasons)}")

    # 6. Required camera PNGs
    shots_dir = wave_dir / "shots"
    missing_pngs: list[str] = []
    cam_png_paths: list[Path] = []
    for nm in WAVE3_REQUIRED_PNGS:
        p = shots_dir / nm
        if _check_png(p)["ok"]:
            cam_png_paths.append(p)
        else:
            missing_pngs.append(nm)
    if shots_dir.is_dir():
        for extra in sorted(shots_dir.glob("04-cam-*.png")):
            if extra not in cam_png_paths and _check_png(extra)["ok"]:
                cam_png_paths.append(extra)
    png_ok = len(missing_pngs) == 0
    checks["required_pngs"] = {
        "ok": png_ok,
        "required_count": len(WAVE3_REQUIRED_PNGS),
        "present_count": len(cam_png_paths),
        "missing": missing_pngs,
    }
    if not png_ok:
        failures.append(f"wave3_cam:missing_or_empty_pngs:{','.join(missing_pngs)}")

    core_cam_checks_ok = len(failures) == 0

    # 7. Audio HAL / bindfs cross-check on Wave 3 klog (surfaces historical v91 bindfs failure)
    tl: dict[str, Any] = {}
    if klog_scan["klog_found"]:
        tl = _run_audio_timeline_readonly(wave_dir, audio_timeline_mod=audio_timeline_mod)
        bindfs_clean = bool(tl.get("ok")) and (not bool(tl.get("bindfs_failed"))) and (
            bool(tl.get("bindfs_ok")) if tl.get("bindfs_observed") else True
        )
        checks["audio_hal_bindfs"] = {
            "ok": bindfs_clean,
            "bindfs_observed": bool(tl.get("bindfs_observed")),
            "bindfs_ok": bool(tl.get("bindfs_ok")),
            "bindfs_failed": bool(tl.get("bindfs_failed")),
            "bindfs_result": tl.get("bindfs_result"),
            "bindfs_errno": tl.get("bindfs_errno"),
            "hal_loaded": bool(tl.get("hal_loaded")),
            "verdict": tl.get("verdict"),
        }
        if not bindfs_clean:
            failures.append(
                f"wave3_cam:audio_hal_bindfs_failed:result={tl.get('bindfs_result')},"
                f"errno={tl.get('bindfs_errno')},hal_loaded={tl.get('hal_loaded')},verdict={tl.get('verdict')}"
            )
    else:
        checks["audio_hal_bindfs"] = {"ok": True, "skipped": True, "reason": "no_klog_in_wave3_dir"}

    visual_pngs = _collect_visual_pngs("wave3_cam", cam_png_paths)
    return {
        "wave": "wave3_cam",
        "dir_name": wave_dir.name,
        **_wave_observability(doctor, wave_dir, audio_timeline_mod),
        "ok": len(failures) == 0,
        "core_cam_checks_ok": core_cam_checks_ok,
        "checks": checks,
        "audio_timeline": tl,
        "blocking_failures": failures,
        "visual_review_pngs": visual_pngs,
    }


APPROVED_ATTENDED_MANIFESTS: tuple[str, ...] = (
    "DELIVERY_MANIFEST.json",
    "PONG_BUILD_RESULT.json",
    "build.json",
)


def _find_valid_attended_manifest(entry: Path) -> str | None:
    """Return the matched canonical manifest filename if `entry` is a real directory holding a valid manifest.

    Host Task #43 hardening: the package directory and the manifest must be real, non-symlink filesystem
    entries (a symlink could borrow a valid JSON from anywhere else to forge a gate signature), and a
    manifest that is undecodable, absurdly nested or not a non-empty JSON object is simply "no manifest"
    instead of an exception that aborts the whole audit.
    """
    try:
        if entry.is_symlink() or not entry.is_dir():
            return None
    except OSError:
        return None
    for rel in APPROVED_ATTENDED_MANIFESTS:
        mp = entry / rel
        try:
            if mp.is_symlink() or not mp.is_file():
                continue
            raw = mp.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            parsed = json.loads(raw)
        except (OSError, ValueError, RecursionError):
            # ValueError covers JSONDecodeError and UnicodeDecodeError.
            continue
        if isinstance(parsed, dict) and len(parsed) > 0:
            return rel
    return None


def audit_out_dir(
    out_dir: Path,
    *,
    freeze_since: str = "2026-12-16",
    allowed_attended: list[str] | set[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Check an output directory for unauthorized post-freeze `*-attended` packages."""
    out_dir = Path(out_dir)
    allow_set = {str(x).strip() for x in (allowed_attended or []) if str(x).strip()}
    if not out_dir.is_dir():
        return {
            "ok": False,
            "dir_name": out_dir.name,
            "freeze_since": freeze_since,
            "approved_historical_attended": [],
            "unauthorized_attended_packages": [],
            "legacy_pre_freeze_attended_count": 0,
            "blocking_failures": [f"out_dir:missing_directory:{out_dir.name}"],
        }

    cutoff_ts = datetime.strptime(freeze_since, "%Y-%m-%d").timestamp()
    approved_historical: list[dict[str, Any]] = []
    unauthorized: list[dict[str, Any]] = []
    legacy_count = 0

    for entry in sorted(out_dir.iterdir(), key=lambda p: p.name):
        name = entry.name
        # `unattended` never matches RE_ATTENDED_NAME (no separator before `attended`), so no blanket
        # substring skip is needed; a skip would let `x-unattended-y-attended` slip past the freeze.
        if not RE_ATTENDED_NAME.search(name):
            continue
        if not entry.is_dir() and entry.suffix.lower() != ".img":
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            mtime = cutoff_ts
        is_post_freeze_time = mtime >= cutoff_ts
        is_post_freeze_name = bool(RE_POST_FREEZE_TAG.search(name))
        if is_post_freeze_time or is_post_freeze_name:
            if name in allow_set:
                manifest_name = _find_valid_attended_manifest(entry)
                if manifest_name is not None:
                    approved_historical.append(
                        {
                            "name": name,
                            "mtime": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S"),
                            "manifest": manifest_name,
                        }
                    )
                    continue
                unauthorized.append(
                    {
                        "name": name,
                        "mtime": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S"),
                        "reason": "allowlisted_missing_valid_manifest",
                    }
                )
                continue
            unauthorized.append(
                {
                    "name": name,
                    "mtime": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "reason": (
                        "post_freeze_tag_and_mtime"
                        if (is_post_freeze_time and is_post_freeze_name)
                        else ("post_freeze_mtime" if is_post_freeze_time else "post_freeze_tag")
                    ),
                }
            )
        else:
            legacy_count += 1

    failures = [
        f"out_dir:unauthorized_attended_package:{item['name']}({item['reason']})"
        for item in unauthorized
    ]
    return {
        "ok": len(failures) == 0,
        "dir_name": out_dir.name,
        "freeze_since": freeze_since,
        "approved_historical_attended": approved_historical,
        "unauthorized_attended_packages": unauthorized,
        "legacy_pre_freeze_attended_count": legacy_count,
        "blocking_failures": failures,
    }


def _guarded_wave_audit(tag: str, wave_dir: Path, run: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one wave audit; an unexpected exception (e.g. a poisoned `crash_count: "x"` in a hand-edited or
    half-written artifact) becomes an explicit MACHINE_FAIL blocking failure instead of a Traceback that
    leaves the unattended caller with no verdict JSON at all. Always fails closed."""
    try:
        return run()
    except Exception as exc:  # noqa: BLE001 - fail closed with the exception type, never swallow silently
        detail = f"{type(exc).__name__}:{str(exc)[:120]}".replace("\n", " ")
        return {
            "ok": False,
            "dir_name": Path(wave_dir).name,
            "checks": {},
            "blocking_failures": [f"{tag}:audit_internal_error:{detail}"],
            "visual_review_pngs": [],
            # Host Task #36 observation fields keep their legacy-default shape so report/Markdown consumers
            # see the same schema for a wave whose audit could not run.
            "live_window_probe": _summarize_live_window_probe(None),
            "cfsz_negotiation_hits": 0,
            "cfsz_negotiation": {"klog_found": False, "cfsz_negotiation_hits": 0, "cfsz_distinct_replies": []},
        }


def audit_delivery_gate(
    *,
    wave_obs15_16: Path,
    wave_delivery: Path,
    wave_cam: Path | None = None,
    out_dir: Path | None = None,
    freeze_since: str = "2026-12-16",
    allowed_attended: list[str] | set[str] | tuple[str, ...] | None = None,
    audio_timeline_mod: Any = None,
) -> dict[str, Any]:
    """Run complete read-only Carbon delivery-gate machine audit across all supplied waves."""
    tl_mod = audio_timeline_mod or _load_audio_timeline_module()

    w1 = _guarded_wave_audit(
        "wave1_obs15_16",
        wave_obs15_16,
        lambda: audit_wave_obs15_16(wave_obs15_16, audio_timeline_mod=tl_mod),
    )
    w2 = _guarded_wave_audit(
        "wave2_delivery", wave_delivery, lambda: audit_wave_delivery(wave_delivery, audio_timeline_mod=tl_mod)
    )
    w3 = (
        _guarded_wave_audit("wave3_cam", wave_cam, lambda: audit_wave_cam(wave_cam, audio_timeline_mod=tl_mod))
        if wave_cam is not None
        else None
    )
    out_rep = (
        audit_out_dir(out_dir, freeze_since=freeze_since, allowed_attended=allowed_attended)
        if out_dir is not None
        else None
    )

    blocking_failures: list[str] = []
    blocking_failures.extend(w1["blocking_failures"])
    blocking_failures.extend(w2["blocking_failures"])
    if w3 is not None:
        blocking_failures.extend(w3["blocking_failures"])
    if out_rep is not None:
        blocking_failures.extend(out_rep["blocking_failures"])

    visual_review_pngs: list[dict[str, Any]] = []
    visual_review_pngs.extend(w1["visual_review_pngs"])
    visual_review_pngs.extend(w2["visual_review_pngs"])
    if w3 is not None:
        visual_review_pngs.extend(w3["visual_review_pngs"])

    machine_verdict = "MACHINE_PASS" if len(blocking_failures) == 0 else "MACHINE_FAIL"

    waves_out: dict[str, Any] = {
        "wave1_obs15_16": w1,
        "wave2_delivery": w2,
    }
    if w3 is not None:
        waves_out["wave3_cam"] = w3

    report: dict[str, Any] = {
        "schema": "zizhan-delivery-gate-audit-v1",
        "machine_verdict": machine_verdict,
        "blocking_failure_count": len(blocking_failures),
        "blocking_failures": blocking_failures,
        # Permanent anti-bypass flags: machine audit NEVER bypasses Carbon visual signoff.
        "carbon_visual_signoff_required": True,
        "final_delivery_gate_ready": False,
        "carbon_signoff_policy": (
            "Independent Carbon frame-by-frame visual review (read_file) of visual_review_pngs "
            "is permanently required before declaring DELIVERY_GATE_PASS."
        ),
        "waves": waves_out,
        "out_dir_audit": out_rep,
        "visual_review_png_count": len(visual_review_pngs),
        "visual_review_pngs": visual_review_pngs,
        # Host Task #36: pure-observation telemetry (never part of `machine_verdict`).
        "observability": {
            "cfsz_negotiation_hits_total": sum(int(w.get("cfsz_negotiation_hits") or 0) for w in waves_out.values()),
            "waves": {
                k: {
                    "live_window_probe": w.get("live_window_probe"),
                    "cfsz_negotiation_hits": int(w.get("cfsz_negotiation_hits") or 0),
                }
                for k, w in waves_out.items()
            },
        },
    }
    return report


def format_audit_text(report: dict[str, Any]) -> str:
    """Render concise structured checklist table for operators and Carbon review."""
    lines: list[str] = [
        "=== Zizhan Carbon Delivery Gate Machine Audit ===",
        f"Machine Verdict             : {report['machine_verdict']} "
        f"(blocking_failures={report['blocking_failure_count']})",
        f"Carbon Visual Signoff Req   : {report['carbon_visual_signoff_required']}",
        f"Final Delivery Gate Ready   : {report['final_delivery_gate_ready']} "
        "(requires Carbon frame-by-frame read_file signoff)",
        f"Visual Review PNG Inventory : {report['visual_review_png_count']} files",
    ]

    for wave_key, w in report["waves"].items():
        status = "PASS" if w["ok"] else "FAIL"
        extra = ""
        if wave_key == "wave3_cam":
            extra = f" | core_cam_checks_ok={w.get('core_cam_checks_ok')}"
        lines.append(f"\n[{wave_key}] {w['dir_name']} -> {status}{extra}")
        lwp = w.get("live_window_probe") or {}
        lines.append(
            f"  - {'v65_live_window_probe':<26} : OBS   (observed={lwp.get('observed', False)}, "
            f"maps_diagnosis={lwp.get('maps_diagnosis', 'UNOBSERVED')}, "
            f"maps_live_peak_mib={lwp.get('maps_live_peak_mib')}, "
            f"cfsz_negotiation_hits={int(w.get('cfsz_negotiation_hits') or 0)})"
        )
        for ck_name, ck in (w.get("checks") or {}).items():
            ck_ok = "PASS" if ck.get("ok") else "FAIL"
            detail_parts: list[str] = []
            for k, v in ck.items():
                if k in ("ok", "compositor_stall", "gpu_window_slots"):
                    continue  # raw telemetry dicts stay in --json only
                if isinstance(v, list) and len(v) > 5:
                    detail_parts.append(f"{k}=[{len(v)} items]")
                else:
                    detail_parts.append(f"{k}={v}")
            lines.append(f"  - {ck_name:<26} : {ck_ok:<4}  ({', '.join(detail_parts)})")

    out_rep = report.get("out_dir_audit")
    if isinstance(out_rep, dict):
        st = "PASS" if out_rep.get("ok") else "FAIL"
        lines.append(
            f"\n[out_dir_audit] {out_rep.get('dir_name')} -> {st} "
            f"(freeze_since={out_rep.get('freeze_since')}, "
            f"approved_historical={len(out_rep.get('approved_historical_attended') or [])}, "
            f"unauthorized={len(out_rep.get('unauthorized_attended_packages') or [])}, "
            f"legacy_pre_freeze={out_rep.get('legacy_pre_freeze_attended_count')})"
        )

    if report["blocking_failures"]:
        lines.append("\nBlocking Failures:")
        for bf in report["blocking_failures"]:
            lines.append(f"  * {bf}")
    else:
        lines.append("\nBlocking Failures: none (proceed to Carbon frame-by-frame visual review)")

    return "\n".join(lines)


def format_audit_markdown(report: dict[str, Any]) -> str:
    """Render the audit as Markdown (verdict + per-wave v65 live-window probe / Phase 98D 'cfsz' telemetry)."""
    obs = report.get("observability") or {}
    lines: list[str] = [
        "# Zizhan Carbon 交付总审（机器部分）",
        "",
        f"- **机器判定**：`{report['machine_verdict']}`（blocking=`{report['blocking_failure_count']}`）",
        f"- **Carbon 视觉签收必需**：`{report['carbon_visual_signoff_required']}`；"
        f"`final_delivery_gate_ready`=`{report['final_delivery_gate_ready']}`",
        f"- **视觉复核 PNG 数**：`{report['visual_review_png_count']}`",
        f"- **`'cfsz'` 帧长协商命中合计**（纯观测）：`{obs.get('cfsz_negotiation_hits_total', 0)}`",
        "",
        "## 波次汇总",
        "",
        "| 波次 | 目录 | 结果 | live_probe observed | Maps 诊断 | Maps live_peak (MiB) | cfsz 命中 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for wave_key, w in report["waves"].items():
        lwp = w.get("live_window_probe") or {}
        peak = lwp.get("maps_live_peak_mib")
        lines.append(
            f"| `{wave_key}` | `{w['dir_name']}` | {'PASS' if w['ok'] else 'FAIL'} "
            f"| `{lwp.get('observed', False)}` | `{lwp.get('maps_diagnosis', 'UNOBSERVED')}` "
            f"| {'-' if peak is None else peak} | {int(w.get('cfsz_negotiation_hits') or 0)} |"
        )
    lines.extend(["", "## 阻断项", ""])
    if report["blocking_failures"]:
        lines.extend(f"- {bf}" for bf in report["blocking_failures"])
    else:
        lines.append("无（仍须 Carbon 逐帧视觉复核后才可宣布 DELIVERY_GATE_PASS）")
    return "\n".join(lines) + "\n"


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Read-only Carbon full-feature delivery gate machine evidence auditor."
    )
    ap.add_argument(
        "--wave-obs15-16",
        required=True,
        type=Path,
        help="Wave 1 (OBS-15/OBS-16) artifact directory.",
    )
    ap.add_argument(
        "--wave-delivery",
        required=True,
        type=Path,
        help="Wave 2 (delivery-gate) artifact directory.",
    )
    ap.add_argument(
        "--wave-cam",
        type=Path,
        default=None,
        help="Optional Wave 3 (v63-cam IMX766 IFE_0 WM24) artifact directory.",
    )
    ap.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Optional out/ directory to verify zero unauthorized post-freeze *-attended packages.",
    )
    ap.add_argument(
        "--freeze-since",
        default="2026-12-16",
        help="YYYY-MM-DD cutoff date for attended package freeze check (default: 2026-12-16).",
    )
    ap.add_argument(
        "--allow-attended",
        action="append",
        default=[],
        metavar="NAME",
        help=(
            "Repeatable exact directory name of a previously gate-signed historical *-attended "
            "package to exempt in --out-dir (still requires a valid non-empty JSON manifest)."
        ),
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    ap.add_argument(
        "--markdown",
        action="store_true",
        help="Emit a Markdown report (ignored when --json is given).",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_arg_parser()
    args = ap.parse_args(argv)
    report = audit_delivery_gate(
        wave_obs15_16=args.wave_obs15_16,
        wave_delivery=args.wave_delivery,
        wave_cam=args.wave_cam,
        out_dir=args.out_dir,
        freeze_since=args.freeze_since,
        allowed_attended=args.allow_attended,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif args.markdown:
        print(format_audit_markdown(report), end="")
    else:
        print(format_audit_text(report))
    return 0 if report["machine_verdict"] == "MACHINE_PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
