#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Zero-dependency klog audio stage timeline & C2/StartIO diagnostic tool.

Reads a single klog file or a wave directory (automatically stitching and
deduplicating `klog-boot-early.txt` + full klog files in chronological order)
and extracts structured audio lifecycle evidence:

  - `hal_mount`: Darwin24 board HAL view (`bindfs_ok`), `routing mode=...`,
    `audio_hal_loaded`, `mute set` / `volume set` transitions, observed
    application audio routes, and unimplemented property selectors.
  - `daemon_sessions`: All `ZIZHAN_AUDIO_DAEMON` `start`/`PASS` + HAL
    `StartIO`/`StopIO` records (`session`, `nonzero`, `max_lr`, `starved`,
    `has_out`, classified into `playback`, `boot_or_system_sound`, `silent`,
    or `active_unclosed`).
  - `av_session_events`: Per-process & aggregate `setActive` (including
    unreleased `opts=0x20000000`, R12 stripped `opts=0x20000000->0x0`, and
    `skipped_prewarm=1` counts), `category` (`Ambient` vs `Playback`),
    and `bg_deactivate` (including `err=560030580` / `'!act'` IsBusy count).
  - `start_probes`: R12 `ZIZHAN_AUDIO_START_PROBE` (`AudioQueueStart` /
    `AudioOutputUnitStart`) return-code, `dt_ms`, and `-66681`
    (`kAudioQueueErr_CannotStart`) counts.
  - `play_problems`: `PlayProblem` block durations, `decode clock` audio
    callback stall signature (~0.278 s advance per ~3 s wall block), and
    `SystemSounds` counts.
  - `diagnosis`: Automatic verdict (`hal_not_mounted`, `cold_startio_blocked`,
    `startio_healthy`, `startio_degraded`, `no_playback_exercised`, or
    `insufficient_log`) plus `--compare <pathA> <pathB>` diff summary.

Read-only input; Python standard library only.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
from typing import Any

# AVAudioSessionErrorCodeIsBusy ('!act' == 0x21616374 == 560030580)
AVAS_ERR_IS_BUSY = 560030580
# kAudioQueueErr_CannotStart (0xfffefb87 == -66681)
AUDIO_QUEUE_ERR_CANNOT_START = -66681
# Private iOS 18 prewarm bit passed by mediaplaybackd
AVAS_OPT_PREWARM = 0x20000000

RE_BINDFS = re.compile(
    r"Pong init:\s+Darwin24 board HAL view\s+result=(-?\d+)\s+errno=(\d+)"
)
RE_HAL_FACTORY = re.compile(
    r"ZizhanAudio HAL:\s+AudioServerPlugIn factory accepted\b"
)
RE_HAL_INIT = re.compile(
    r"ZizhanAudio HAL:\s+AudioServerPlugIn initialized\s+connected=(\d+)"
)
RE_HAL_ROUTING = re.compile(
    r"ZizhanAudio HAL:\s+routing mode=([A-Za-z0-9_.-]+)"
)
RE_HAL_MUTE = re.compile(
    r"ZizhanAudio HAL:\s+mute set\s+object=(\d+)\s+muted=(\d+)(?:\s+pid=(-?\d+))?"
)
RE_HAL_VOLUME = re.compile(
    r"ZizhanAudio HAL:\s+volume set\s+scalar=([0-9.]+)\s+db=([+-]?[0-9.]+)"
)
RE_HAL_STARTIO = re.compile(
    r"ZizhanAudio HAL:\s+StartIO\s+result=(-?\d+)\s+client=(\d+)\s+users=(\d+)"
)
RE_HAL_STOPIO = re.compile(
    r"ZizhanAudio HAL:\s+StopIO\s+users=(\d+)\s+out_active=(\d+)\s+in_active=(\d+)"
    r"\s+write_mix=(\d+)\s+read_in=(\d+)"
)
RE_HAL_PROP_ERR = re.compile(
    r"ZizhanAudio HAL:\s+property\s+object=(\d+)\s+selector=([A-Za-z0-9_ ]{4})\s+"
    r"scope=([0-9a-fA-F]+)\s+error=(-?\d+)"
)
# Phase 98D: HAL `kZizhanAudioPropCalculateBufferFrameSize` ('cfsz') negotiation, emitted once per distinct
# (req, reply) pair per process (syslog "ZizhanAudio HAL: cfsz query req=%u reply=%u pid=%d").
RE_HAL_CFSZ = re.compile(
    r"ZizhanAudio HAL:\s+cfsz query\s+req=(\d+)\s+reply=(\d+)\s+pid=(-?\d+)"
)
RE_AUDIOMXD = re.compile(r"\baudiomxd\[|com\.apple\.audiomxd\b")

RE_DAEMON_START = re.compile(
    r"ZIZHAN_AUDIO_DAEMON:\s+session=(\d+)\s+start\b"
    r"(?:[^\n]*?\banchor=(\d+))?"
    r"(?:[^\n]*?\bcapture=(\d+))?"
    r"(?:[^\n]*?\baudio_output=(\d+))?"
)
RE_DAEMON_PASS = re.compile(
    r"ZIZHAN_AUDIO_DAEMON:\s+session=(\d+)\s+PASS\s+has_out=(\d+)"
    r"(?:[^\n]*?\bframes=(\d+))?"
    r"[^\n]*?\bnonzero=(\d+)"
    r"(?:[^\n]*?\bmax_abs=(\d+))?"
    r"(?:[^\n]*?\bmax_lr=(\d+)/(\d+))?"
    r"[^\n]*?\bstarved=(\d+)"
)

RE_AV_SESSION_CAT = re.compile(
    r"(?:ZIZHAN_AUDIO_SESSION|ZIZHAN_AVAS):\s+([^\s]+)\s+category=([^\s]+)"
    r"(?:\s+mode=([^\s]+))?"
    r"(?:\s+route_policy=([^\s]+))?"
    r"(?:\s+ok=(\d+))?"
)
RE_AV_SESSION_ACTIVE = re.compile(
    r"(?:ZIZHAN_AUDIO_SESSION|ZIZHAN_AVAS):\s+([^\s]+)\s+setActive=(\d+)"
    r"(?:\s+opts=(0x[0-9a-fA-F]+|\d+)(?:->(0x[0-9a-fA-F]+|\d+))?)?"
    r"\s+ok=(\d+)"
    r"(?:\s+err=(-?\d+))?"
    r"(?:\s+prewarm_stripped=(0x[0-9a-fA-F]+|\d+)->(0x[0-9a-fA-F]+|\d+))?"
)
RE_AV_SESSION_SKIP_PREWARM = re.compile(
    r"(?:ZIZHAN_AUDIO_SESSION|ZIZHAN_AVAS):\s+([^\s]+)\s+setActive=(\d+)"
    r"(?:\s+opts=(0x[0-9a-fA-F]+|\d+))?"
    r"(?:\s+ok=(\d+))?"
    r"(?:\s+err=(-?\d+))?"
    r"\s+skipped_prewarm=(\d+)"
    r"(?:\s+raw_opts=(0x[0-9a-fA-F]+|\d+))?"
    r"(?:\s+mode=(-?\d+))?"
)
RE_AV_SESSION_BG = re.compile(
    r"(?:ZIZHAN_AUDIO_SESSION|ZIZHAN_AVAS):\s+([^\s]+)\s+bg_deactivate\s+ok=(\d+)(?:\s+err=(-?\d+))?"
)
RE_AUDIO_START_PROBE = re.compile(
    r"ZIZHAN_AUDIO_START_PROBE:\s+([^\s]+)\s+fn=(AudioQueueStart|AudioOutputUnitStart)"
    r"\s+rc=(-?\d+)(?:\s+\((0x[0-9a-fA-F]+)\))?"
    r"\s+dt_ms=(\d+)"
    r"(?:\s+avas_active=(-?\d+))?"
)
RE_BILI_AUDIO = re.compile(
    r"ZIZHAN_BILI_AUDIO:\s+setActive=(\d+)(?:[^\n]*?\bopts=(0x[0-9a-fA-F]+|\d+))?"
    r"[^\n]*?\bok=(\d+)(?:[^\n]*?\berr=(-?\d+))?"
)

RE_ROUTE_UPDATED = re.compile(
    r"Audio Route Updated:\s*([^,\r\n]*),\s*Volume:\s*([0-9.]+),\s*Latency:\s*([0-9.eE+-]+)"
)
RE_PLAY_PROBLEM = re.compile(
    r"SDL_MonitorGetErrorInternal\[PlayProblem\]\s+block\s+(\d+)\s*ms"
)
RE_DECODE_CLOCK = re.compile(
    r"\[(\d+)\]decode clock\s+([0-9.]+)\s+serial\s+(\d+)\s+audio\s+size\s+(\d+)"
)
RE_SYSTEM_SOUNDS_EXPLICIT = re.compile(
    r"\bSystemSounds\b|\bSoundEffects\b|\bsystem_sound\b", re.IGNORECASE
)
RE_LOCK_OR_FOLD_TRIGGER = re.compile(
    r"Pong keys HID:\s+key=0\s+down=[01]\b"
    r"|ZIZHAN_OUTER_FOLD:\s+closed\b"
    r"|ZIZHAN_DISPLAY_POWER:\s+PASS\s+target=off\b"
)

KNOWN_PLAYBACK_CLIENTS = {
    "bili-universal",
    "mediaplaybackd",
    "KumoneIOS",
    "SenPlayer",
    "discover",
}


def _read_text_lines(path: Path) -> list[str]:
    """Read a klog file safely even if kernel console ring dumps contain NUL bytes."""
    raw = path.read_bytes()
    if b"\x00" in raw:
        raw = raw.replace(b"\x00", b"")
    text = raw.decode("utf-8", errors="replace")
    return text.splitlines()


def _klog_sort_key(path: Path) -> tuple[int, int, str]:
    name_l = path.name.lower()
    if "early" in name_l:
        tier = 0
    elif "full" in name_l or "delivery-gate" in name_l or "bisect" in name_l:
        tier = 1
    else:
        tier = 2
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    return (tier, mtime_ns, path.name)


def discover_klog_files(input_path: Path) -> list[Path]:
    """Return chronologically ordered klog file(s) from a single file or wave directory."""
    if input_path.is_file():
        return [input_path]
    if not input_path.is_dir():
        raise FileNotFoundError(f"klog path does not exist: {input_path.name}")

    candidates = [
        p
        for p in input_path.iterdir()
        if p.is_file()
        and p.suffix.lower() in (".txt", ".log")
        and ("klog" in p.name.lower())
    ]
    if not candidates:
        raise FileNotFoundError(
            f"no klog*.txt/.log files found in directory: {input_path.name}"
        )
    return sorted(candidates, key=_klog_sort_key)


def stitch_klog_lines(
    file_line_lists: list[tuple[str, list[str]]],
) -> tuple[list[str], int]:
    """Stitch chronologically ordered klog line lists while deduplicating overlap.

    Handles both:
    - Superset full logs (`klog-delivery-gate.txt` / `klog-bisect.txt` containing
      the exact prefix of `klog-boot-early.txt`), and
    - Ring-wrapped full logs whose head overlaps the tail of `klog-boot-early.txt`
      or starts disjointly after it.
    """
    merged: list[str] = []
    dedup_dropped = 0

    for _name, lines in file_line_lists:
        if not lines:
            continue
        if not merged:
            merged = list(lines)
            continue

        # Case 1: New file shares the exact beginning prefix of merged (common when
        # IncrementalKlogCollector writes klog-boot-early.txt and later writes the
        # complete un-wrapped log starting from line 1).
        probe_n = min(len(merged), len(lines), 64)
        if probe_n >= 4 and merged[:probe_n] == lines[:probe_n]:
            # Find exact shared prefix length.
            prefix_match = 0
            limit = min(len(merged), len(lines))
            while prefix_match < limit and merged[prefix_match] == lines[prefix_match]:
                prefix_match += 1
            if prefix_match == len(merged):
                # New file is a strict superset of merged.
                dedup_dropped += len(merged)
                merged = list(lines)
                continue
            if prefix_match == len(lines):
                # New file is already fully contained in merged.
                dedup_dropped += len(lines)
                continue
            if prefix_match >= max(16, int(0.8 * min(len(merged), len(lines)))):
                # Essentially same boot stream; prefer the longer one.
                if len(lines) >= len(merged):
                    dedup_dropped += len(merged)
                    merged = list(lines)
                else:
                    dedup_dropped += len(lines)
                continue

        # Case 2: Suffix of merged overlaps prefix of lines.
        overlap = 0
        # Anchor using up to 6 non-empty lines from the head of `lines`.
        anchor_len = min(6, len(lines), len(merged))
        if anchor_len >= 1:
            head_anchor = lines[:anchor_len]
            # Search from the back of merged (bounded to last 20000 lines for speed).
            search_start = max(0, len(merged) - 20000)
            first_line = head_anchor[0]
            for idx in range(len(merged) - anchor_len, search_start - 1, -1):
                if merged[idx] != first_line:
                    continue
                if merged[idx : idx + anchor_len] == head_anchor:
                    cand_overlap = len(merged) - idx
                    if cand_overlap <= len(lines) and merged[idx:] == lines[:cand_overlap]:
                        overlap = cand_overlap
                        break

        if overlap > 0:
            dedup_dropped += overlap
            merged.extend(lines[overlap:])
        else:
            merged.extend(lines)

    return merged, dedup_dropped


def _normalize_category_bucket(cat: str) -> str:
    low = cat.lower()
    if "ambient" in low:
        return "Ambient"
    if "playback" in low or "playandrecord" in low:
        return "Playback"
    return "Other"


def _parse_int_opt(val: str | None) -> int | None:
    if val is None:
        return None
    try:
        return int(val, 0)
    except ValueError:
        return None


def analyze_klog_lines(
    lines: list[str],
    *,
    input_name: str = "<memory>",
    source_files: list[str] | None = None,
    dedup_dropped: int = 0,
) -> dict[str, Any]:
    """Parse stitched klog lines into structured audio stage timeline & diagnosis."""
    # --- 1. HAL mount & config state ---
    bindfs_hits: list[dict[str, int]] = []
    factory_accepted_count = 0
    initialized_connected: int | None = None
    routing_mode: str | None = None
    mute_transitions: list[dict[str, Any]] = []
    volume_changes: list[dict[str, Any]] = []
    audio_routes: list[dict[str, Any]] = []
    unimpl_props: Counter[tuple[str, int, str]] = Counter()
    audiomxd_observed = False
    cfsz_queries: list[dict[str, int]] = []

    # --- 2. HAL StartIO/StopIO + Daemon sessions ---
    hal_startio_events: list[dict[str, Any]] = []
    hal_stopio_events: list[dict[str, Any]] = []
    sessions_by_id: dict[int, dict[str, Any]] = {}
    session_order: list[int] = []

    # --- 3. AVAudioSession events & R12 start probes ---
    av_timeline: list[dict[str, Any]] = []
    by_proc: dict[str, dict[str, Any]] = {}
    first_av_session_line: int | None = None
    start_probe_events: list[dict[str, Any]] = []

    # --- 4. PlayProblem, decode clock, SystemSounds & lock/fold triggers ---
    play_problem_events: list[dict[str, Any]] = []
    decode_clock_events: list[dict[str, Any]] = []
    system_sounds_explicit_lines: list[int] = []
    lock_or_fold_lines: list[int] = []

    def _get_proc(proc: str) -> dict[str, Any]:
        rec = by_proc.get(proc)
        if rec is None:
            rec = {
                "categories": [],
                "category_counts": {"Ambient": 0, "Playback": 0, "Other": 0},
                "set_active_1_count": 0,
                "set_active_0_count": 0,
                "set_active_ok_count": 0,
                "set_active_fail_count": 0,
                "opts_0x20000000_active_count": 0,
                "opts_0x20000000_deactivated_count": 0,
                "opts_0x20000000_unreleased_count": 0,
                "prewarm_stripped_count": 0,
                "prewarm_skipped_count": 0,
                "bg_deactivate_count": 0,
                "bg_deactivate_ok_count": 0,
                "bg_deactivate_err_busy_count": 0,
                "bg_deactivate_other_err_count": 0,
                "first_line": None,
                "last_line": None,
            }
            by_proc[proc] = rec
        return rec

    def _touch_proc(rec: dict[str, Any], lineno: int) -> None:
        if rec["first_line"] is None:
            rec["first_line"] = lineno
        rec["last_line"] = lineno

    def _get_session(sid: int) -> dict[str, Any]:
        rec = sessions_by_id.get(sid)
        if rec is None:
            rec = {
                "session": sid,
                "start_line": None,
                "pass_line": None,
                "hal_startio_line": None,
                "hal_startio_result": None,
                "hal_stopio_line": None,
                "write_mix": None,
                "status": "STARTED_ONLY",
                "has_out": None,
                "frames": None,
                "nonzero": None,
                "max_abs": None,
                "max_lr": None,
                "starved": None,
                "is_stereo_nonzero": False,
                "kind": "active_unclosed",
            }
            sessions_by_id[sid] = rec
            session_order.append(sid)
        return rec

    for idx, line in enumerate(lines, start=1):
        if RE_AUDIOMXD.search(line):
            audiomxd_observed = True

        m = RE_BINDFS.search(line)
        if m:
            bindfs_hits.append(
                {"line": idx, "result": int(m.group(1)), "errno": int(m.group(2))}
            )

        if RE_HAL_FACTORY.search(line):
            factory_accepted_count += 1

        m = RE_HAL_INIT.search(line)
        if m:
            initialized_connected = int(m.group(1))

        m = RE_HAL_ROUTING.search(line)
        if m:
            routing_mode = m.group(1)

        m = RE_HAL_MUTE.search(line)
        if m:
            mute_transitions.append(
                {
                    "line": idx,
                    "object": int(m.group(1)),
                    "muted": int(m.group(2)),
                    "pid": int(m.group(3)) if m.group(3) is not None else None,
                }
            )

        m = RE_HAL_VOLUME.search(line)
        if m:
            volume_changes.append(
                {
                    "line": idx,
                    "scalar": float(m.group(1)),
                    "db": float(m.group(2)),
                }
            )

        m = RE_HAL_CFSZ.search(line)
        if m:
            cfsz_queries.append(
                {
                    "line": idx,
                    "req": int(m.group(1)),
                    "reply": int(m.group(2)),
                    "pid": int(m.group(3)),
                }
            )

        m = RE_HAL_PROP_ERR.search(line)
        if m:
            unimpl_props[(m.group(2).strip(), int(m.group(1)), m.group(3))] += 1

        m = RE_HAL_STARTIO.search(line)
        if m:
            hal_startio_events.append(
                {
                    "line": idx,
                    "result": int(m.group(1)),
                    "client": int(m.group(2)),
                    "users": int(m.group(3)),
                }
            )

        m = RE_HAL_STOPIO.search(line)
        if m:
            hal_stopio_events.append(
                {
                    "line": idx,
                    "users": int(m.group(1)),
                    "out_active": int(m.group(2)),
                    "in_active": int(m.group(3)),
                    "write_mix": int(m.group(4)),
                    "read_in": int(m.group(5)),
                }
            )

        m = RE_DAEMON_START.search(line)
        if m:
            sid = int(m.group(1))
            rec = _get_session(sid)
            if rec["start_line"] is None:
                rec["start_line"] = idx

        m = RE_DAEMON_PASS.search(line)
        if m:
            sid = int(m.group(1))
            rec = _get_session(sid)
            has_out = int(m.group(2))
            frames = int(m.group(3)) if m.group(3) is not None else None
            nonzero = int(m.group(4))
            max_abs = int(m.group(5)) if m.group(5) is not None else None
            if m.group(6) is not None and m.group(7) is not None:
                max_lr = [int(m.group(6)), int(m.group(7))]
            elif max_abs is not None:
                max_lr = [max_abs, max_abs]
            else:
                max_lr = [0, 0]
            starved = int(m.group(8))
            rec["pass_line"] = idx
            rec["status"] = "PASS"
            rec["has_out"] = has_out
            rec["frames"] = frames
            rec["nonzero"] = nonzero
            rec["max_abs"] = max_abs if max_abs is not None else max(max_lr)
            rec["max_lr"] = max_lr
            rec["starved"] = starved
            rec["is_stereo_nonzero"] = bool(
                has_out == 1 and nonzero > 0 and max_lr[0] > 0 and max_lr[1] > 0
            )

        m = RE_AV_SESSION_CAT.search(line)
        if m:
            proc = m.group(1)
            cat = m.group(2)
            ok = int(m.group(5)) if m.group(5) is not None else 1
            if first_av_session_line is None:
                first_av_session_line = idx
            rec = _get_proc(proc)
            _touch_proc(rec, idx)
            if cat not in rec["categories"]:
                rec["categories"].append(cat)
            bucket = _normalize_category_bucket(cat)
            rec["category_counts"][bucket] += 1
            av_timeline.append(
                {
                    "line": idx,
                    "process": proc,
                    "event": "category",
                    "category": cat,
                    "bucket": bucket,
                    "ok": ok,
                }
            )

        m = RE_AV_SESSION_SKIP_PREWARM.search(line)
        if m:
            proc = m.group(1)
            active = int(m.group(2))
            opts_raw = m.group(3)
            ok = int(m.group(4)) if m.group(4) is not None else 1
            err = int(m.group(5)) if m.group(5) is not None else 0
            skipped_flag = int(m.group(6))
            raw_opts = m.group(7)
            mode = int(m.group(8)) if m.group(8) is not None else None
            if first_av_session_line is None:
                first_av_session_line = idx
            rec = _get_proc(proc)
            _touch_proc(rec, idx)
            if skipped_flag != 0:
                rec["prewarm_skipped_count"] += 1
            av_timeline.append(
                {
                    "line": idx,
                    "process": proc,
                    "event": "skip_prewarm",
                    "active": active,
                    "opts": raw_opts or opts_raw,
                    "raw_opts": raw_opts or opts_raw,
                    "ok": ok,
                    "err": err,
                    "skipped_prewarm": skipped_flag,
                    "mode": mode,
                }
            )
        else:
            m = RE_AV_SESSION_ACTIVE.search(line)
            if m:
                proc = m.group(1)
                active = int(m.group(2))
                opts_first_raw = m.group(3)
                opts_arrow_raw = m.group(4)
                ok = int(m.group(5))
                err = int(m.group(6)) if m.group(6) is not None else 0
                strip_orig_raw = m.group(7)
                strip_eff_raw = m.group(8)
                if strip_orig_raw is not None and strip_eff_raw is not None:
                    opts_orig_raw = strip_orig_raw
                    opts_eff_raw = strip_eff_raw
                else:
                    opts_orig_raw = opts_first_raw
                    opts_eff_raw = opts_arrow_raw if opts_arrow_raw is not None else opts_first_raw
                opts_orig_int = _parse_int_opt(opts_orig_raw)
                opts_eff_int = _parse_int_opt(opts_eff_raw)
                opts_display = (
                    f"{opts_orig_raw}->{opts_eff_raw}"
                    if (
                        (strip_orig_raw is not None and strip_eff_raw is not None)
                        or (opts_first_raw is not None and opts_arrow_raw is not None)
                    )
                    else opts_orig_raw
                )
                if first_av_session_line is None:
                    first_av_session_line = idx
                rec = _get_proc(proc)
                _touch_proc(rec, idx)
                prewarm_stripped = False
                if active == 1:
                    rec["set_active_1_count"] += 1
                    orig_has_prewarm = bool(opts_orig_int is not None and (opts_orig_int & AVAS_OPT_PREWARM))
                    eff_has_prewarm = bool(opts_eff_int is not None and (opts_eff_int & AVAS_OPT_PREWARM))
                    if orig_has_prewarm and not eff_has_prewarm:
                        prewarm_stripped = True
                        rec["prewarm_stripped_count"] += 1
                    elif eff_has_prewarm:
                        rec["opts_0x20000000_active_count"] += 1
                else:
                    rec["set_active_0_count"] += 1
                    if rec["opts_0x20000000_active_count"] > rec["opts_0x20000000_deactivated_count"]:
                        rec["opts_0x20000000_deactivated_count"] += 1
                if ok == 1:
                    rec["set_active_ok_count"] += 1
                else:
                    rec["set_active_fail_count"] += 1
                av_timeline.append(
                    {
                        "line": idx,
                        "process": proc,
                        "event": "setActive",
                        "active": active,
                        "opts": opts_display,
                        "opts_orig": opts_orig_raw,
                        "opts_eff": opts_eff_raw,
                        "prewarm_stripped": prewarm_stripped,
                        "ok": ok,
                        "err": err,
                    }
                )

        m = RE_AUDIO_START_PROBE.search(line)
        if m:
            proc = m.group(1)
            fn_name = m.group(2)
            rc = int(m.group(3))
            rc_hex = m.group(4)
            dt_ms = int(m.group(5))
            avas_active = int(m.group(6)) if m.group(6) is not None else None
            start_probe_events.append(
                {
                    "line": idx,
                    "process": proc,
                    "fn": fn_name,
                    "rc": rc,
                    "rc_hex": rc_hex,
                    "dt_ms": dt_ms,
                    "avas_active": avas_active,
                    "is_err_66681": bool(rc == AUDIO_QUEUE_ERR_CANNOT_START),
                }
            )

        m = RE_BILI_AUDIO.search(line)
        if m:
            proc = "bili-universal"
            active = int(m.group(1))
            opts_raw = m.group(2)
            ok = int(m.group(3))
            err = int(m.group(4)) if m.group(4) is not None else 0
            if first_av_session_line is None:
                first_av_session_line = idx
            rec = _get_proc(proc)
            _touch_proc(rec, idx)
            if active == 1:
                rec["set_active_1_count"] += 1
            else:
                rec["set_active_0_count"] += 1
            if ok == 1:
                rec["set_active_ok_count"] += 1
            else:
                rec["set_active_fail_count"] += 1
            av_timeline.append(
                {
                    "line": idx,
                    "process": proc,
                    "event": "setActive",
                    "active": active,
                    "opts": opts_raw,
                    "ok": ok,
                    "err": err,
                }
            )

        m = RE_AV_SESSION_BG.search(line)
        if m:
            proc = m.group(1)
            ok = int(m.group(2))
            err = int(m.group(3)) if m.group(3) is not None else 0
            if first_av_session_line is None:
                first_av_session_line = idx
            rec = _get_proc(proc)
            _touch_proc(rec, idx)
            rec["bg_deactivate_count"] += 1
            if ok == 1 and err == 0:
                rec["bg_deactivate_ok_count"] += 1
                if rec["opts_0x20000000_active_count"] > rec["opts_0x20000000_deactivated_count"]:
                    rec["opts_0x20000000_deactivated_count"] += 1
            elif err == AVAS_ERR_IS_BUSY:
                rec["bg_deactivate_err_busy_count"] += 1
            else:
                rec["bg_deactivate_other_err_count"] += 1
            av_timeline.append(
                {
                    "line": idx,
                    "process": proc,
                    "event": "bg_deactivate",
                    "ok": ok,
                    "err": err,
                    "is_busy": bool(err == AVAS_ERR_IS_BUSY),
                }
            )

        m = RE_ROUTE_UPDATED.search(line)
        if m:
            audio_routes.append(
                {
                    "line": idx,
                    "route": m.group(1).strip(),
                    "volume": float(m.group(2)),
                    "latency": float(m.group(3)),
                }
            )

        m = RE_PLAY_PROBLEM.search(line)
        if m:
            play_problem_events.append({"line": idx, "block_ms": int(m.group(1))})

        m = RE_DECODE_CLOCK.search(line)
        if m:
            decode_clock_events.append(
                {
                    "line": idx,
                    "wall_ms": int(m.group(1)),
                    "clock_s": float(m.group(2)),
                    "serial": int(m.group(3)),
                    "audio_size": int(m.group(4)),
                }
            )

        if RE_SYSTEM_SOUNDS_EXPLICIT.search(line):
            system_sounds_explicit_lines.append(idx)

        if RE_LOCK_OR_FOLD_TRIGGER.search(line):
            lock_or_fold_lines.append(idx)

    # Correlate HAL StartIO / StopIO events to daemon_sessions by proximity.
    sessions = [sessions_by_id[sid] for sid in session_order]
    used_start_idx: set[int] = set()
    used_stop_idx: set[int] = set()
    for rec in sessions:
        s_line = rec["start_line"]
        if s_line is not None:
            best_i = None
            best_dist = 30
            for i, ev in enumerate(hal_startio_events):
                if i in used_start_idx:
                    continue
                dist = abs(ev["line"] - s_line)
                if dist <= best_dist:
                    best_dist = dist
                    best_i = i
            if best_i is not None:
                used_start_idx.add(best_i)
                rec["hal_startio_line"] = hal_startio_events[best_i]["line"]
                rec["hal_startio_result"] = hal_startio_events[best_i]["result"]

        p_line = rec["pass_line"]
        if p_line is not None:
            best_i = None
            best_dist = 30
            for i, ev in enumerate(hal_stopio_events):
                if i in used_stop_idx:
                    continue
                dist = abs(ev["line"] - p_line)
                if dist <= best_dist:
                    best_dist = dist
                    best_i = i
            if best_i is not None:
                used_stop_idx.add(best_i)
                rec["hal_stopio_line"] = hal_stopio_events[best_i]["line"]
                rec["write_mix"] = hal_stopio_events[best_i]["write_mix"]

    # Classify each daemon session kind.
    system_sounds_session_count = 0
    system_sounds_lock_click_count = 0
    playback_pass_count = 0
    playback_stereo_pass_count = 0
    silent_pass_count = 0
    started_only_count = 0
    pass_count = 0
    nonzero_pass_count = 0
    max_nonzero = 0
    max_playback_nonzero = 0
    max_lr_peak = [0, 0]
    starved_total = 0

    for rec in sessions:
        if rec["status"] != "PASS":
            rec["kind"] = "active_unclosed"
            started_only_count += 1
            continue

        pass_count += 1
        nz = rec["nonzero"] or 0
        frames = rec["frames"]
        write_mix = rec["write_mix"]
        starved = rec["starved"] or 0
        starved_total += starved
        if nz > max_nonzero:
            max_nonzero = nz
        if rec["max_lr"]:
            max_lr_peak = [
                max(max_lr_peak[0], rec["max_lr"][0]),
                max(max_lr_peak[1], rec["max_lr"][1]),
            ]

        if nz == 0:
            rec["kind"] = "silent"
            silent_pass_count += 1
            continue

        nonzero_pass_count += 1
        s_line = rec["start_line"] or rec["pass_line"] or 0
        is_before_any_av = (
            first_av_session_line is not None and s_line < first_av_session_line
        ) or (first_av_session_line is None and rec["session"] == 1 and (frames or 0) <= 240000)

        near_lock_or_fold = any(
            abs(s_line - trg) <= 30 for trg in lock_or_fold_lines
        )
        is_short_click = (
            (frames is not None and frames <= 24000)
            or (write_mix is not None and write_mix <= 30)
        )

        if is_before_any_av:
            rec["kind"] = "boot_or_system_sound"
            system_sounds_session_count += 1
        elif near_lock_or_fold and is_short_click:
            rec["kind"] = "boot_or_system_sound"
            system_sounds_session_count += 1
            system_sounds_lock_click_count += 1
        else:
            rec["kind"] = "playback"
            playback_pass_count += 1
            if nz > max_playback_nonzero:
                max_playback_nonzero = nz
            if rec["is_stereo_nonzero"]:
                playback_stereo_pass_count += 1

    # Finalize per-process AV session unreleased opts=0x20000000 counts & totals.
    cat_ambient_total = 0
    cat_playback_total = 0
    set_active_1_total = 0
    set_active_0_total = 0
    opts_20000000_total = 0
    opts_20000000_unreleased_total = 0
    prewarm_stripped_total = 0
    prewarm_skipped_total = 0
    bg_total = 0
    bg_ok_total = 0
    bg_busy_total = 0
    playback_client_activations = 0

    for proc, rec in by_proc.items():
        unrel = max(
            0,
            rec["opts_0x20000000_active_count"]
            - rec["opts_0x20000000_deactivated_count"],
        )
        rec["opts_0x20000000_unreleased_count"] = unrel
        cat_ambient_total += rec["category_counts"]["Ambient"]
        cat_playback_total += rec["category_counts"]["Playback"]
        set_active_1_total += rec["set_active_1_count"]
        set_active_0_total += rec["set_active_0_count"]
        opts_20000000_total += rec["opts_0x20000000_active_count"]
        opts_20000000_unreleased_total += unrel
        prewarm_stripped_total += rec["prewarm_stripped_count"]
        prewarm_skipped_total += rec["prewarm_skipped_count"]
        bg_total += rec["bg_deactivate_count"]
        bg_ok_total += rec["bg_deactivate_ok_count"]
        bg_busy_total += rec["bg_deactivate_err_busy_count"]
        is_playback_proc = (
            proc in KNOWN_PLAYBACK_CLIENTS
            or rec["category_counts"]["Playback"] > 0
        )
        if is_playback_proc and rec["set_active_1_count"] > 0:
            playback_client_activations += rec["set_active_1_count"]

    # Summarize R12 ZIZHAN_AUDIO_START_PROBE (AudioQueueStart / AudioOutputUnitStart).
    sp_ok_count = 0
    sp_error_count = 0
    sp_err_66681_count = 0
    sp_slow_count = 0
    sp_timeout_3s_count = 0
    sp_fast_ok_count = 0
    sp_max_dt_ms = 0
    sp_by_fn: dict[str, dict[str, int]] = {}
    sp_by_proc: dict[str, dict[str, int]] = {}
    for ev in start_probe_events:
        rc = ev["rc"]
        dt_ms = ev["dt_ms"]
        fn = ev["fn"]
        proc = ev["process"]
        if dt_ms > sp_max_dt_ms:
            sp_max_dt_ms = dt_ms
        if rc == 0:
            sp_ok_count += 1
            if dt_ms < 50:
                sp_fast_ok_count += 1
        else:
            sp_error_count += 1
        if rc == AUDIO_QUEUE_ERR_CANNOT_START:
            sp_err_66681_count += 1
        if dt_ms >= 500:
            sp_slow_count += 1
        if dt_ms >= 2500:
            sp_timeout_3s_count += 1

        for bucket_map, key in ((sp_by_fn, fn), (sp_by_proc, proc)):
            b = bucket_map.get(key)
            if b is None:
                b = {
                    "count": 0,
                    "ok_count": 0,
                    "error_count": 0,
                    "err_66681_count": 0,
                    "fast_ok_count": 0,
                    "max_dt_ms": 0,
                }
                bucket_map[key] = b
            b["count"] += 1
            if rc == 0:
                b["ok_count"] += 1
                if dt_ms < 50:
                    b["fast_ok_count"] += 1
            else:
                b["error_count"] += 1
            if rc == AUDIO_QUEUE_ERR_CANNOT_START:
                b["err_66681_count"] += 1
            if dt_ms > b["max_dt_ms"]:
                b["max_dt_ms"] = dt_ms

    start_probes = {
        "total_count": len(start_probe_events),
        "ok_count": sp_ok_count,
        "error_count": sp_error_count,
        "err_66681_count": sp_err_66681_count,
        "slow_count": sp_slow_count,
        "timeout_3s_count": sp_timeout_3s_count,
        "fast_ok_count": sp_fast_ok_count,
        "max_dt_ms": sp_max_dt_ms,
        "by_fn": sp_by_fn,
        "by_process": sp_by_proc,
        "events": start_probe_events,
    }

    # Analyze PlayProblem & decode clock stall signature.
    blocks_ms = [e["block_ms"] for e in play_problem_events]
    severe_blocks = [b for b in blocks_ms if b >= 2500]
    decode_clock_stall_pairs = 0
    for a, b in zip(decode_clock_events, decode_clock_events[1:]):
        if a["serial"] != b["serial"]:
            continue
        dt_ms = b["wall_ms"] - a["wall_ms"]
        d_clk = b["clock_s"] - a["clock_s"]
        # Classic AudioUnit render callback stall: ~3000 ms wall block yields
        # only ~0.278 s (~1x 4096-sample buffer) of decode clock progress.
        if dt_ms >= 2000 and 0.0 < d_clk <= 0.40:
            decode_clock_stall_pairs += 1
    decode_clock_stalled = bool(
        decode_clock_stall_pairs >= 2
        or (len(severe_blocks) >= 3 and playback_pass_count == 0)
    )

    # HAL mount summary.
    bindfs_observed = len(bindfs_hits) > 0
    bindfs_result = bindfs_hits[-1]["result"] if bindfs_hits else None
    bindfs_errno = bindfs_hits[-1]["errno"] if bindfs_hits else None
    bindfs_failed = any(
        h["result"] != 0 or h["errno"] != 0 for h in bindfs_hits
    )
    bindfs_ok = bool(bindfs_observed and not bindfs_failed)
    audio_hal_loaded = factory_accepted_count > 0

    hal_mount = {
        "bindfs_observed": bindfs_observed,
        "bindfs_result": bindfs_result,
        "bindfs_errno": bindfs_errno,
        "bindfs_ok": bindfs_ok,
        "bindfs_failed": bindfs_failed,
        "audio_hal_loaded": audio_hal_loaded,
        "factory_accepted_count": factory_accepted_count,
        "initialized_connected": initialized_connected,
        "routing_mode": routing_mode,
        "mute_transitions": mute_transitions,
        "volume_changes": volume_changes,
        "audio_routes": audio_routes,
        "unimplemented_selectors": [
            {"selector": sel, "object": obj, "scope": scope, "count": cnt}
            for (sel, obj, scope), cnt in sorted(unimpl_props.items())
        ],
    }

    daemon_summary = {
        "total_sessions": len(sessions),
        "hal_startio_count": len(hal_startio_events),
        "hal_stopio_count": len(hal_stopio_events),
        "pass_count": pass_count,
        "nonzero_pass_count": nonzero_pass_count,
        "playback_pass_count": playback_pass_count,
        "playback_stereo_pass_count": playback_stereo_pass_count,
        "system_sound_pass_count": system_sounds_session_count,
        "silent_pass_count": silent_pass_count,
        "started_only_count": started_only_count,
        "max_nonzero": max_nonzero,
        "max_playback_nonzero": max_playback_nonzero,
        "max_lr_peak": max_lr_peak,
        "starved_total": starved_total,
    }

    av_session_events = {
        "by_process": by_proc,
        "totals": {
            "total_events": len(av_timeline),
            "category_ambient_count": cat_ambient_total,
            "category_playback_count": cat_playback_total,
            "set_active_1_total": set_active_1_total,
            "set_active_0_total": set_active_0_total,
            "opts_0x20000000_total": opts_20000000_total,
            "opts_0x20000000_unreleased_total": opts_20000000_unreleased_total,
            "prewarm_stripped_total": prewarm_stripped_total,
            "prewarm_skipped_total": prewarm_skipped_total,
            "bg_deactivate_total": bg_total,
            "bg_deactivate_ok_total": bg_ok_total,
            "bg_deactivate_err_busy_total": bg_busy_total,
            "playback_client_activations": playback_client_activations,
        },
        "timeline": av_timeline,
    }

    play_problems = {
        "play_problem_count": len(play_problem_events),
        "severe_block_count": len(severe_blocks),
        "max_block_ms": max(blocks_ms) if blocks_ms else 0,
        "blocks_ms": blocks_ms,
        "decode_clock_count": len(decode_clock_events),
        "decode_clock_stall_pairs": decode_clock_stall_pairs,
        "decode_clock_stalled": decode_clock_stalled,
        "system_sounds_count": max(
            len(system_sounds_explicit_lines), system_sounds_session_count
        ),
        "system_sounds_explicit_count": len(system_sounds_explicit_lines),
        "system_sounds_session_count": system_sounds_session_count,
        "system_sounds_lock_click_count": system_sounds_lock_click_count,
    }

    # --- 5. Automatic Diagnosis ---
    reasons: list[str] = []
    if bindfs_failed:
        verdict = "hal_not_mounted"
        reasons.append(
            f"bindfs_failed(result={bindfs_result},errno={bindfs_errno})"
        )
        if not audio_hal_loaded:
            reasons.append("audio_hal_factory_never_accepted")
    elif (bindfs_observed or audiomxd_observed) and not audio_hal_loaded:
        verdict = "hal_not_mounted"
        reasons.append("audio_hal_factory_never_accepted")
    elif not audio_hal_loaded and len(sessions) == 0 and len(av_timeline) == 0 and len(start_probe_events) == 0:
        verdict = "insufficient_log"
        reasons.append("no_audio_or_hal_markers_observed")
    elif playback_pass_count == 0 and (playback_client_activations > 0 or sp_err_66681_count > 0):
        verdict = "cold_startio_blocked"
        if playback_client_activations > 0:
            reasons.append(
                f"playback_clients_activated({playback_client_activations})_but_zero_playback_startio_pass"
            )
        if sp_err_66681_count > 0:
            reasons.append(
                f"audio_start_probe_err_66681={sp_err_66681_count}(max_dt_ms={sp_max_dt_ms})"
            )
        if decode_clock_stalled:
            reasons.append(
                f"decode_clock_stalled(pairs={decode_clock_stall_pairs},severe_blocks={len(severe_blocks)})"
            )
        if system_sounds_lock_click_count > 0:
            reasons.append(
                f"system_sounds_still_reaches_startio(lock_clicks={system_sounds_lock_click_count})"
            )
        if bg_busy_total > 0:
            reasons.append(f"bg_deactivate_err_is_busy_560030580={bg_busy_total}")
    elif playback_pass_count > 0:
        if playback_stereo_pass_count > 0 and starved_total == 0 and sp_err_66681_count == 0:
            verdict = "startio_healthy"
            reasons.append(
                f"playback_startio_pass={playback_pass_count}(stereo={playback_stereo_pass_count},max_nonzero={max_playback_nonzero},starved=0)"
            )
        else:
            verdict = "startio_degraded"
            if sp_err_66681_count > 0:
                reasons.append(
                    f"audio_start_probe_err_66681={sp_err_66681_count}(max_dt_ms={sp_max_dt_ms})"
                )
            if starved_total > 0:
                reasons.append(f"starved_total={starved_total}")
            if playback_stereo_pass_count == 0:
                reasons.append("no_stereo_nonzero_playback_session")
    else:
        verdict = "no_playback_exercised"
        reasons.append("hal_loaded_but_no_playback_client_activations")

    diagnosis = {
        "verdict": verdict,
        "reasons": reasons,
        "hal_ok": bool(audio_hal_loaded and not bindfs_failed),
        "cold_startio_blocked": bool(verdict == "cold_startio_blocked"),
        "startio_healthy": bool(verdict == "startio_healthy"),
        "hal_not_mounted": bool(verdict == "hal_not_mounted"),
    }

    return {
        "input_name": input_name,
        "source_files": source_files or [],
        "total_lines": len(lines),
        "dedup_dropped_lines": dedup_dropped,
        "hal_mount": hal_mount,
        "daemon_summary": daemon_summary,
        "daemon_sessions": sessions,
        "av_session_events": av_session_events,
        "start_probes": start_probes,
        "play_problems": play_problems,
        "diagnosis": diagnosis,
        # Pure observation (Host Task #37): never influences `verdict`.
        "cfsz_queries": cfsz_queries,
        "cfsz_query_count": len(cfsz_queries),
        "cfsz_distinct_replies": sorted({q["reply"] for q in cfsz_queries}),
    }


def analyze_path(path: Path) -> dict[str, Any]:
    """Load and analyze a single klog file or wave directory."""
    files = discover_klog_files(path)
    loaded = [(f.name, _read_text_lines(f)) for f in files]
    merged, dropped = stitch_klog_lines(loaded)
    return analyze_klog_lines(
        merged,
        input_name=path.name,
        source_files=[f.name for f in files],
        dedup_dropped=dropped,
    )


def _compact_metrics(rep: dict[str, Any]) -> dict[str, Any]:
    hm = rep["hal_mount"]
    ds = rep["daemon_summary"]
    av = rep["av_session_events"]["totals"]
    sp = rep.get("start_probes") or {}
    pp = rep["play_problems"]
    dg = rep["diagnosis"]
    routes = [r["route"] or "<empty>" for r in hm["audio_routes"]]
    return {
        "input_name": rep["input_name"],
        "verdict": dg["verdict"],
        "bindfs_ok": hm["bindfs_ok"],
        "audio_hal_loaded": hm["audio_hal_loaded"],
        "routing_mode": hm["routing_mode"],
        "routes": routes,
        "hal_startio_count": ds["hal_startio_count"],
        "hal_stopio_count": ds["hal_stopio_count"],
        "playback_pass_count": ds["playback_pass_count"],
        "playback_stereo_pass_count": ds["playback_stereo_pass_count"],
        "max_playback_nonzero": ds["max_playback_nonzero"],
        "max_nonzero": ds["max_nonzero"],
        "starved_total": ds["starved_total"],
        "playback_client_activations": av["playback_client_activations"],
        "category_ambient_count": av["category_ambient_count"],
        "category_playback_count": av["category_playback_count"],
        "opts_0x20000000_unreleased": av["opts_0x20000000_unreleased_total"],
        "prewarm_stripped_total": av.get("prewarm_stripped_total", 0),
        "prewarm_skipped_total": av.get("prewarm_skipped_total", 0),
        "bg_deactivate_err_busy": av["bg_deactivate_err_busy_total"],
        "start_probe_total": int(sp.get("total_count") or 0),
        "start_probe_ok": int(sp.get("ok_count") or 0),
        "start_probe_fast_ok": int(sp.get("fast_ok_count") or 0),
        "start_probe_err_66681": int(sp.get("err_66681_count") or 0),
        "start_probe_max_dt_ms": int(sp.get("max_dt_ms") or 0),
        "play_problem_count": pp["play_problem_count"],
        "severe_block_count": pp["severe_block_count"],
        "max_block_ms": pp["max_block_ms"],
        "decode_clock_stall_pairs": pp["decode_clock_stall_pairs"],
        "decode_clock_stalled": pp["decode_clock_stalled"],
        "system_sounds_count": pp["system_sounds_count"],
        "system_sounds_lock_click_count": pp["system_sounds_lock_click_count"],
    }


def compare_reports(rep_a: dict[str, Any], rep_b: dict[str, Any]) -> dict[str, Any]:
    """Compare two analyzed reports and compute structured deltas & highlights."""
    ma = _compact_metrics(rep_a)
    mb = _compact_metrics(rep_b)

    delta = {
        "verdict_transition": f"{ma['verdict']} -> {mb['verdict']}",
        "hal_startio_delta": mb["hal_startio_count"] - ma["hal_startio_count"],
        "playback_pass_delta": mb["playback_pass_count"] - ma["playback_pass_count"],
        "playback_stereo_pass_delta": (
            mb["playback_stereo_pass_count"] - ma["playback_stereo_pass_count"]
        ),
        "max_playback_nonzero_delta": (
            mb["max_playback_nonzero"] - ma["max_playback_nonzero"]
        ),
        "play_problem_delta": mb["play_problem_count"] - ma["play_problem_count"],
        "severe_block_delta": mb["severe_block_count"] - ma["severe_block_count"],
        "decode_clock_stall_pairs_delta": (
            mb["decode_clock_stall_pairs"] - ma["decode_clock_stall_pairs"]
        ),
        "opts_0x20000000_unreleased_delta": (
            mb["opts_0x20000000_unreleased"] - ma["opts_0x20000000_unreleased"]
        ),
        "prewarm_stripped_delta": (
            mb["prewarm_stripped_total"] - ma["prewarm_stripped_total"]
        ),
        "prewarm_skipped_delta": (
            mb["prewarm_skipped_total"] - ma["prewarm_skipped_total"]
        ),
        "start_probe_err_66681_delta": (
            mb["start_probe_err_66681"] - ma["start_probe_err_66681"]
        ),
        "bg_deactivate_err_busy_delta": (
            mb["bg_deactivate_err_busy"] - ma["bg_deactivate_err_busy"]
        ),
    }

    highlights: list[str] = [
        f"verdict: {ma['verdict']} -> {mb['verdict']}",
        f"playback_startio_pass: {ma['playback_pass_count']} -> {mb['playback_pass_count']} ({delta['playback_pass_delta']:+d})",
        f"hal_startio_total: {ma['hal_startio_count']} -> {mb['hal_startio_count']} ({delta['hal_startio_delta']:+d})",
        f"max_playback_nonzero_pcm: {ma['max_playback_nonzero']} -> {mb['max_playback_nonzero']} ({delta['max_playback_nonzero_delta']:+d})",
        f"severe_play_problems(>=2500ms): {ma['severe_block_count']} -> {mb['severe_block_count']} ({delta['severe_block_delta']:+d})",
        f"decode_clock_stall_pairs: {ma['decode_clock_stall_pairs']} -> {mb['decode_clock_stall_pairs']} ({delta['decode_clock_stall_pairs_delta']:+d})",
        f"bg_deactivate_err_is_busy('!act'): {ma['bg_deactivate_err_busy']} -> {mb['bg_deactivate_err_busy']} ({delta['bg_deactivate_err_busy_delta']:+d})",
    ]
    if ma["prewarm_stripped_total"] or mb["prewarm_stripped_total"] or ma["prewarm_skipped_total"] or mb["prewarm_skipped_total"]:
        highlights.append(
            f"r12_prewarm: unreleased {ma['opts_0x20000000_unreleased']}->{mb['opts_0x20000000_unreleased']}, "
            f"stripped {ma['prewarm_stripped_total']}->{mb['prewarm_stripped_total']}, "
            f"skipped {ma['prewarm_skipped_total']}->{mb['prewarm_skipped_total']}"
        )
    if ma["start_probe_total"] or mb["start_probe_total"]:
        highlights.append(
            f"start_probes: ok={ma['start_probe_ok']}/{ma['start_probe_total']}(err66681={ma['start_probe_err_66681']}) -> "
            f"ok={mb['start_probe_ok']}/{mb['start_probe_total']}(err66681={mb['start_probe_err_66681']})"
        )
    if ma["routing_mode"] != mb["routing_mode"]:
        highlights.append(
            f"routing_mode: {ma['routing_mode']} -> {mb['routing_mode']}"
        )
    if ma["bindfs_ok"] != mb["bindfs_ok"] or ma["audio_hal_loaded"] != mb["audio_hal_loaded"]:
        highlights.append(
            f"hal_loaded: {ma['audio_hal_loaded']} (bindfs_ok={ma['bindfs_ok']}) -> "
            f"{mb['audio_hal_loaded']} (bindfs_ok={mb['bindfs_ok']})"
        )

    return {
        "a": ma,
        "b": mb,
        "delta": delta,
        "highlights": highlights,
    }


def format_report_text(rep: dict[str, Any]) -> str:
    """Render compact human-readable audio timeline summary."""
    hm = rep["hal_mount"]
    ds = rep["daemon_summary"]
    av = rep["av_session_events"]
    avt = av["totals"]
    pp = rep["play_problems"]
    dg = rep["diagnosis"]

    mute_seq = (
        " -> ".join(f"obj{m['object']}:{m['muted']}" for m in hm["mute_transitions"])
        if hm["mute_transitions"]
        else "none"
    )
    route_seq = (
        ", ".join(r["route"] or "<empty>" for r in hm["audio_routes"])
        if hm["audio_routes"]
        else "none"
    )
    lines = [
        f"=== Zizhan Audio Timeline: {rep['input_name']} ===",
        f"Sources      : {', '.join(rep['source_files']) or '<memory>'} "
        f"(lines={rep['total_lines']}, dedup_dropped={rep['dedup_dropped_lines']})",
        f"Diagnosis    : {dg['verdict']} ({'; '.join(dg['reasons'])})",
        f"HAL Mount    : bindfs_ok={hm['bindfs_ok']} (result={hm['bindfs_result']}, errno={hm['bindfs_errno']}) | "
        f"loaded={hm['audio_hal_loaded']} (factory={hm['factory_accepted_count']}, conn={hm['initialized_connected']}) | "
        f"mode={hm['routing_mode'] or 'none'} | mute=[{mute_seq}] | routes=[{route_seq}]",
        f"Daemon IO    : hal_StartIO={ds['hal_startio_count']} hal_StopIO={ds['hal_stopio_count']} | "
        f"PASS={ds['pass_count']} (playback={ds['playback_pass_count']}, stereo={ds['playback_stereo_pass_count']}, "
        f"syssound={ds['system_sound_pass_count']}, silent={ds['silent_pass_count']}, open={ds['started_only_count']}) | "
        f"max_playback_nz={ds['max_playback_nonzero']} max_lr={ds['max_lr_peak'][0]}/{ds['max_lr_peak'][1]} starved={ds['starved_total']}",
    ]

    for s in rep["daemon_sessions"]:
        lr = f"{s['max_lr'][0]}/{s['max_lr'][1]}" if s["max_lr"] else "-"
        lines.append(
            f"  - session={s['session']} [{s['kind']}/{s['status']}] "
            f"L{s['start_line'] or '?'}..L{s['pass_line'] or '?'} "
            f"has_out={s['has_out']} nonzero={s['nonzero']} max_lr={lr} "
            f"starved={s['starved']} write_mix={s['write_mix']}"
        )

    lines.append(
        f"AVSession    : events={avt['total_events']} | "
        f"Ambient={avt['category_ambient_count']} Playback={avt['category_playback_count']} | "
        f"setActive(1/0)={avt['set_active_1_total']}/{avt['set_active_0_total']} "
        f"opts_0x20000000_unreleased={avt['opts_0x20000000_unreleased_total']} "
        f"prewarm_stripped={avt.get('prewarm_stripped_total', 0)} "
        f"prewarm_skipped={avt.get('prewarm_skipped_total', 0)} | "
        f"bg_deactivate={avt['bg_deactivate_total']} (ok={avt['bg_deactivate_ok_total']}, err_560030580='!act'={avt['bg_deactivate_err_busy_total']})"
    )
    for proc, rec in sorted(av["by_process"].items()):
        cats = ",".join(rec["categories"]) or "-"
        lines.append(
            f"  - {proc}: cats=[{cats}] setActive(1/0)={rec['set_active_1_count']}/{rec['set_active_0_count']} "
            f"opts20000000_unrel={rec['opts_0x20000000_unreleased_count']} "
            f"stripped={rec.get('prewarm_stripped_count', 0)} skipped={rec.get('prewarm_skipped_count', 0)} "
            f"bg_deact={rec['bg_deactivate_count']}(ok={rec['bg_deactivate_ok_count']},busy={rec['bg_deactivate_err_busy_count']})"
        )

    sp = rep.get("start_probes") or {}
    lines.append(
        f"StartProbes  : total={sp.get('total_count', 0)} ok={sp.get('ok_count', 0)} "
        f"(fast<50ms={sp.get('fast_ok_count', 0)}) err={sp.get('error_count', 0)} "
        f"err_66681={sp.get('err_66681_count', 0)} max_dt={sp.get('max_dt_ms', 0)}ms"
    )

    lines.append(
        f"PlayProblems : count={pp['play_problem_count']} severe(>=2500ms)={pp['severe_block_count']} "
        f"max_block={pp['max_block_ms']}ms | decode_clock={pp['decode_clock_count']} "
        f"stall_pairs={pp['decode_clock_stall_pairs']} stalled={pp['decode_clock_stalled']} | "
        f"SystemSounds={pp['system_sounds_count']} (sessions={pp['system_sounds_session_count']}, lock_clicks={pp['system_sounds_lock_click_count']})"
    )
    if rep.get("cfsz_query_count", 0) > 0:
        reqs = sorted({q["req"] for q in rep["cfsz_queries"]})
        lines.append(
            f"CfszQueries  : count={rep['cfsz_query_count']} req={reqs} "
            f"distinct_replies={rep['cfsz_distinct_replies']}"
        )
    return "\n".join(lines)


def format_compare_text(cmp: dict[str, Any]) -> str:
    """Render compact human-readable comparison between two waves/klogs."""
    a = cmp["a"]
    b = cmp["b"]
    lines = [
        f"=== Zizhan Audio Timeline Compare: {a['input_name']}  VS  {b['input_name']} ===",
        f"A ({a['input_name']}): verdict={a['verdict']} | hal_loaded={a['audio_hal_loaded']} mode={a['routing_mode']} | "
        f"playback_pass={a['playback_pass_count']} (stereo={a['playback_stereo_pass_count']}) | "
        f"max_pb_nz={a['max_playback_nonzero']} | PlayProblem={a['play_problem_count']}(severe={a['severe_block_count']}) | "
        f"stall_pairs={a['decode_clock_stall_pairs']} | syssound={a['system_sounds_count']}",
        f"B ({b['input_name']}): verdict={b['verdict']} | hal_loaded={b['audio_hal_loaded']} mode={b['routing_mode']} | "
        f"playback_pass={b['playback_pass_count']} (stereo={b['playback_stereo_pass_count']}) | "
        f"max_pb_nz={b['max_playback_nonzero']} | PlayProblem={b['play_problem_count']}(severe={b['severe_block_count']}) | "
        f"stall_pairs={b['decode_clock_stall_pairs']} | syssound={b['system_sounds_count']}",
        "Highlights:",
    ]
    for h in cmp["highlights"]:
        lines.append(f"  * {h}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Read-only klog audio stage timeline & C2/StartIO diagnostic tool."
    )
    ap.add_argument(
        "target",
        nargs="?",
        type=Path,
        help="Single klog file or wave directory to analyze.",
    )
    ap.add_argument(
        "--compare",
        nargs=2,
        metavar=("PATH_A", "PATH_B"),
        type=Path,
        help="Compare two klog files or wave directories.",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_arg_parser()
    args = ap.parse_args(argv)

    if args.compare is not None:
        if args.target is not None:
            ap.error("cannot combine positional target with --compare")
        try:
            rep_a = analyze_path(args.compare[0])
            rep_b = analyze_path(args.compare[1])
        except FileNotFoundError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        cmp = compare_reports(rep_a, rep_b)
        if args.json:
            print(json.dumps(cmp, indent=2, ensure_ascii=False))
        else:
            print(format_compare_text(cmp))
        return 0

    if args.target is None:
        ap.error("provide either a target klog/directory or --compare PATH_A PATH_B")

    try:
        rep = analyze_path(args.target)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        print(format_report_text(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
