#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Zero-daemon portable telemetry snapshotter for MIX Fold 2 (zizhan) over `:8089`.

Pure Python 3 standard library, host-only, zero kernel or userland modifications.

Combines existing read-only `:8089` endpoints (`GET /api/status`, whitelisted `GET /api/sysctl`,
and `GET /api/klog` for `zone=0` console + `zone=1` diag/pmsg) with in-memory `zizhan-klog-doctor`
and `zizhan-crash-triage` analysis into a scrubbed `snapshot.json` + `snapshot.md` bundle.
Supports `--dry-run` (zero network rehearsal) and `--mock-dir` (offline directory replay).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import http.client
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import time
from typing import Any, Sequence
import urllib.error
import urllib.parse
import urllib.request


def _write_text_atomic(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=dest.name + ".", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

REPO = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
MAC_DIR = Path(__file__).resolve().parent
SCHEMA = "zizhan-telemetry-snap-v1"
ZIZHAN_GPU_SLOT_CAPACITY = 36
AUDIO_QUEUE_ERR_CANNOT_START = -66681

TELEMETRY_SYSCTL_OIDS: tuple[str, ...] = (
    "hw.memsize",
    "hw.ncpu",
    "hw.product",
    "hw.pagesize",
    "kern.osversion",
    "kern.boottime",
    "kern.bootargs",
    "kern.zizhan_inject_apps",
    "kern.zizhan_cam_ctrl",
    "vm.pages",
    "vm.page_free_count",
    "vm.page_speculative_count",
    "vm.page_pageable_internal_count",
    "vm.compressor_bytes_used",
    "vm.memory_pressure",
)

PRIVATE_IPV4_RE = re.compile(
    r"(?<![\d.])(?:10(?:\.\d{1,3}){3}"
    r"|192" + r"\.168(?:\.\d{1,3}){2}"
    r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])"
)
HOST_HOME_PATH_RE = re.compile(
    chr(47) + r"(?:Users|home)" + chr(47) + r"[^/\s\"':]+"
)
BUILDER_TAG_RE = re.compile(r";\s*[A-Za-z0-9._-]+:ios-obj/")


def _load_sibling_module(module_name: str, filename: str) -> Any:
    mod_path = MAC_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, mod_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sanitize_label(label: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", label.strip()).strip("-")
    return cleaned or "snap"


def load_secrets(token_file: str | None, src: Path) -> tuple[str, list[str]]:
    secrets: list[str] = []
    env_tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if env_tok:
        secrets.append(env_tok)
    file_tok = ""
    cand = Path(token_file) if token_file else (src / "work/.zizhan-dbg-token")
    try:
        if cand.is_file():
            file_tok = cand.read_text(encoding="utf-8", errors="ignore").strip()
            if file_tok:
                secrets.append(file_tok)
    except OSError:
        pass
    active_token = env_tok or file_tok
    dedup = [s for s in dict.fromkeys(secrets) if len(s) >= 4]
    return active_token, dedup


def scrub_text(text: str, src: Path, secrets: Sequence[str] = ()) -> str:
    out = text
    for sec in secrets:
        if sec and len(sec) >= 4:
            out = out.replace(sec, "<REDACTED_TOKEN>")
    repo_s = str(REPO)
    src_s = str(src)
    if repo_s:
        out = out.replace(repo_s, "$REPO")
    if src_s:
        out = out.replace(src_s, "$ZIZHAN_SRC")
    home_s = str(Path.home())
    if home_s and home_s != "/":
        out = out.replace(home_s, "$HOME")

    out = HOST_HOME_PATH_RE.sub("$HOME", out)
    out = BUILDER_TAG_RE.sub("; <BUILDER>:ios-obj/", out)
    try:
        cur_user = getpass.getuser().strip()
    except Exception:
        cur_user = ""
    if cur_user and len(cur_user) >= 2 and cur_user not in ("root", "runner", "ubuntu"):
        out = re.sub(rf"\b{re.escape(cur_user)}\b", "<USER>", out)

    out = PRIVATE_IPV4_RE.sub("<LAN_IP>", out)
    return out


def _scrub_json_obj(obj: Any, src: Path, secrets: Sequence[str] = ()) -> Any:
    """Recursively scrub string leaves and replace non-finite floats with None for strict RFC 8259 JSON."""
    if isinstance(obj, str):
        return scrub_text(obj, src, secrets)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, list):
        return [_scrub_json_obj(item, src, secrets) for item in obj]
    if isinstance(obj, tuple):
        return [_scrub_json_obj(item, src, secrets) for item in obj]
    if isinstance(obj, dict):
        return {str(k): _scrub_json_obj(v, src, secrets) for k, v in obj.items()}
    return obj


def _safe_int(val: Any, default: int | None = None) -> int | None:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else default
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return int(s, 0)
        except ValueError:
            return default
    return default


class DebugdHttpClient:
    """Short-lived `Connection: close` HTTP client for `:8089`."""

    def __init__(self, host: str, port: int, token: str, timeout: float):
        if ":" in host and not host.startswith("["):
            h_part, p_part = host.rsplit(":", 1)
            if p_part.isdigit():
                host, port = h_part, int(p_part)
        self.host = host
        self.port = port
        self.base = f"http://{host}:{port}"
        self.token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self.base + path
        if params:
            q = {k: str(v) for k, v in params.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        headers = {"Connection": "close"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                body = resp.read()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return int(resp.status), hdrs, body
        except urllib.error.HTTPError as exc:
            err_body = exc.read()
            hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            exc.close()
            return int(exc.code), hdrs, err_body


def _fetch_klog_tail(
    client: DebugdHttpClient,
    zone: int,
    known_total: int | None,
    tail_bytes: int,
) -> tuple[bytes, int]:
    """Fetch up to `tail_bytes` from `/api/klog` in 64 KiB chunks."""
    if tail_bytes <= 0:
        return b"", 0
    if known_total is None:
        st_code, hdrs0, raw0 = client.request("GET", "/api/klog", {"zone": zone, "since": 0, "max": 1})
        if st_code != 200:
            raise RuntimeError(f"HTTP {st_code} probing klog zone={zone}")
        known_total = max(0, _safe_int(hdrs0.get("x-zizhan-total-seq"), 0) or 0)

    since = max(0, known_total - tail_bytes)
    buf = bytearray()
    dropped = 0
    loops = 0
    max_loops = max(4, (tail_bytes // 65536) + 4)
    while loops < max_loops:
        loops += 1
        code, hdrs, chunk = client.request(
            "GET", "/api/klog", {"zone": zone, "since": since, "max": 65536}
        )
        if code != 200:
            raise RuntimeError(f"HTTP {code} reading klog zone={zone} since={since}")
        if hdrs.get("x-zizhan-dropped") == "1":
            dropped += 1
        buf.extend(chunk)
        next_seq = _safe_int(hdrs.get("x-zizhan-next-seq"), since + len(chunk))
        if next_seq is None:
            next_seq = since + len(chunk)
        total_seq = _safe_int(hdrs.get("x-zizhan-total-seq"), next_seq)
        if total_seq is None:
            total_seq = next_seq
        if next_seq <= since or next_seq >= total_seq or len(buf) >= tail_bytes + 65536:
            break
        since = next_seq
    return bytes(buf), dropped


def _parse_numeric_sysctl(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    s = str(val).strip()
    m = re.match(r"^(-?\d+)", s)
    return int(m.group(1)) if m else None


def _derive_vm_summary(sysctls: dict[str, Any], klog_text: str) -> dict[str, Any]:
    page_size = _parse_numeric_sysctl(sysctls.get("hw.pagesize")) or 4096
    memsize = _parse_numeric_sysctl(sysctls.get("hw.memsize"))
    free_pages = _parse_numeric_sysctl(sysctls.get("vm.page_free_count"))
    spec_pages = _parse_numeric_sysctl(sysctls.get("vm.page_speculative_count")) or 0
    comp_bytes = _parse_numeric_sysctl(sysctls.get("vm.compressor_bytes_used"))
    pressure = _parse_numeric_sysctl(sysctls.get("vm.memory_pressure"))

    watermarks: list[str] = []
    for ln in klog_text.splitlines():
        if "exceeded mem limit:" in ln or "JETSAM_REASON_" in ln or "crossed memory high watermark" in ln:
            watermarks.append(ln.strip()[:200])

    return {
        "page_size_bytes": page_size,
        "hw_memsize_mib": round(memsize / (1024.0 * 1024.0), 1) if memsize else None,
        "free_plus_spec_mib": (
            round(((free_pages + spec_pages) * page_size) / (1024.0 * 1024.0), 1)
            if free_pages is not None
            else None
        ),
        "compressor_used_mib": round(comp_bytes / (1024.0 * 1024.0), 1) if comp_bytes is not None else None,
        "memory_pressure": pressure,
        "recent_watermark_events": watermarks[-8:],
    }


def _derive_audio_summary(klog_text: str) -> dict[str, Any]:
    """Read-only v92/v93 audio HAL mount (Darwin24 board HAL view + routing mode) & StartIO probe telemetry."""
    bindfs_hits = list(
        re.finditer(r"Pong init:\s+Darwin24 board HAL view\s+result=(-?\d+)\s+errno=(\d+)", klog_text)
    )
    bindfs_observed = len(bindfs_hits) > 0
    bindfs_result = int(bindfs_hits[-1].group(1)) if bindfs_hits else None
    bindfs_errno = int(bindfs_hits[-1].group(2)) if bindfs_hits else None
    bindfs_ok: bool | None = None
    if bindfs_observed:
        bindfs_ok = all(int(m.group(1)) == 0 and int(m.group(2)) == 0 for m in bindfs_hits)

    factory_count = len(re.findall(r"ZizhanAudio HAL:\s+AudioServerPlugIn factory accepted\b", klog_text))
    factory_accepted = factory_count > 0

    routing_modes: list[str] = []
    for m in re.finditer(r"ZizhanAudio HAL:\s+routing mode=([A-Za-z0-9_.-]+)", klog_text):
        mode_s = m.group(1)
        if mode_s not in routing_modes:
            routing_modes.append(mode_s)
    routing_mode = routing_modes[-1] if routing_modes else None

    hal_startio_hits = list(
        re.finditer(r"ZizhanAudio HAL:\s+StartIO\s+result=(-?\d+)\s+client=(\d+)\s+users=(\d+)", klog_text)
    )
    hal_startio_count = len(hal_startio_hits)
    hal_startio_ok_count = sum(1 for m in hal_startio_hits if int(m.group(1)) == 0)
    hal_startio_fail_count = hal_startio_count - hal_startio_ok_count

    probe_re = re.compile(
        r"ZIZHAN_AUDIO_START_PROBE:\s+(\S+)\s+fn=(\S+)\s+rc=(-?\d+)"
        r"(?:\s+\(0x[0-9a-fA-F]+\))?"
        r"(?:[^\r\n]*?\bdt_ms=(\d+))?"
        r"(?:[^\r\n]*?\bavas_active=(-?\d+))?"
    )
    probe_events: list[dict[str, Any]] = []
    probe_ok = 0
    probe_fail = 0
    probe_cannot_start = 0
    probe_failed_procs: list[str] = []
    for m in probe_re.finditer(klog_text):
        proc = m.group(1)
        fn_name = m.group(2)
        rc = int(m.group(3))
        dt_ms = int(m.group(4)) if m.group(4) is not None else None
        avas_active = int(m.group(5)) if m.group(5) is not None else None
        is_cannot_start = rc == AUDIO_QUEUE_ERR_CANNOT_START
        if rc == 0:
            probe_ok += 1
        else:
            probe_fail += 1
            if proc not in probe_failed_procs:
                probe_failed_procs.append(proc)
        if is_cannot_start:
            probe_cannot_start += 1
        probe_events.append(
            {
                "proc": proc,
                "fn": fn_name,
                "rc": rc,
                "dt_ms": dt_ms,
                "avas_active": avas_active,
                "is_cannot_start": is_cannot_start,
            }
        )

    if bindfs_ok is False:
        hal_status = "BINDFS_FAILED"
    elif probe_cannot_start > 0:
        hal_status = "START_PROBE_CANNOT_START"
    elif factory_accepted:
        hal_status = "OK"
    elif bindfs_ok is True:
        hal_status = "NOT_LOADED"
    else:
        hal_status = "ABSENT"

    return {
        "hal_status": hal_status,
        "bindfs_observed": bindfs_observed,
        "bindfs_result": bindfs_result,
        "bindfs_errno": bindfs_errno,
        "bindfs_ok": bindfs_ok,
        "factory_accepted": factory_accepted,
        "factory_accepted_count": factory_count,
        "routing_mode": routing_mode,
        "routing_modes": routing_modes,
        "hal_startio_count": hal_startio_count,
        "hal_startio_ok_count": hal_startio_ok_count,
        "hal_startio_fail_count": hal_startio_fail_count,
        "start_probe_total": len(probe_events),
        "start_probe_ok_count": probe_ok,
        "start_probe_fail_count": probe_fail,
        "start_probe_cannot_start_count": probe_cannot_start,
        "start_probe_failed_procs": probe_failed_procs,
        "start_probe_recent": probe_events[-8:],
    }


def _derive_gpu_summary(klog_text: str, doctor_mod: Any = None) -> dict[str, Any]:
    """Read-only v63/v64 36-slot GPU window & refusal telemetry extracted from klog.

    Also reuses `zizhan-klog-doctor.py` `_extract_compositor_stall` (Phase 98G) and `_extract_gpu_window_slots`
    (DU-176) verbatim so field names/thresholds never drift from the doctor.
    """
    open_re = re.compile(r"PONG ADRENO:\s+client\s+(\S+)\s+slot\s+(\d+)\s+window\s+(\d+)\s+MiB")
    close_re = re.compile(
        r"PONG ADRENO:\s+client\s+(\S+)\s+closed\s+slot\s+(\d+)\s+peak\s+(\d+)\s+of\s+(\d+)\s+MiB"
    )
    no_space_re = re.compile(
        r"kIOReturnNoSpace|0xe00002d5|no free(?: gpu)? slot|ZizhanGpuWindows:[^\r\n]*(?:no free|reject|full|denied)",
        re.IGNORECASE,
    )
    deny_re = re.compile(r"PONG ADRENO:\s+GPU connection refused[^\r\n]*pong_gpu_deny")
    oom_re = re.compile(r"OutOfMemory\(Device\)|VectorKit received null buffer from Metal")

    opens_observed = 0
    closes_observed = 0
    slots_seen: set[int] = set()
    v63_tier_window_seen = False
    maps_384m_observed = False
    maps_512m_observed = False
    near_oom_closes: list[dict[str, Any]] = []
    client_peaks: dict[str, dict[str, Any]] = {}

    for m in open_re.finditer(klog_text):
        client = m.group(1)
        slot = int(m.group(2))
        win_mib = int(m.group(3))
        opens_observed += 1
        slots_seen.add(slot)
        if win_mib in (32, 48):
            v63_tier_window_seen = True
        if client == "Maps" and win_mib >= 384:
            maps_384m_observed = True
        if client == "Maps" and win_mib >= 512:
            maps_512m_observed = True

    for m in close_re.finditer(klog_text):
        client = m.group(1)
        slot = int(m.group(2))
        peak = int(m.group(3))
        cap = int(m.group(4))
        closes_observed += 1
        slots_seen.add(slot)
        if cap in (32, 48):
            v63_tier_window_seen = True
        if client == "Maps" and cap >= 384:
            maps_384m_observed = True
        if client == "Maps" and cap >= 512:
            maps_512m_observed = True
        if cap > 0 and peak >= cap - max(8, cap // 16):
            near_oom_closes.append(
                {
                    "client": client,
                    "slot": slot,
                    "peak_mib": peak,
                    "window_mib": cap,
                }
            )
        prev = client_peaks.get(client)
        if prev is None or peak > prev["peak_mib"] or (peak == prev["peak_mib"] and cap > prev["window_mib"]):
            client_peaks[client] = {
                "client": client,
                "slot": slot,
                "peak_mib": peak,
                "window_mib": cap,
            }

    sorted_slots = sorted(slots_seen)
    max_slot_seen = sorted_slots[-1] if sorted_slots else None
    uses_36_slot_layout = bool((max_slot_seen is not None and max_slot_seen >= 26) or v63_tier_window_seen)
    no_space_refusals = sum(1 for ln in klog_text.splitlines() if no_space_re.search(ln))
    deny_refusals = sum(1 for ln in klog_text.splitlines() if deny_re.search(ln))
    metal_oom_count = sum(1 for ln in klog_text.splitlines() if oom_re.search(ln))
    high_watermark_clients = sorted(
        client_peaks.values(),
        key=lambda item: (-item["peak_mib"], item["client"]),
    )[:8]

    return {
        "slot_capacity": ZIZHAN_GPU_SLOT_CAPACITY,
        "opens_observed": opens_observed,
        "closes_observed": closes_observed,
        "max_slot_seen": max_slot_seen,
        "unique_slots_seen": sorted_slots,
        "uses_36_slot_layout": uses_36_slot_layout,
        "maps_384m_observed": maps_384m_observed,
        "maps_512m_observed": maps_512m_observed,
        "no_space_refusals": no_space_refusals,
        "deny_refusals": deny_refusals,
        "metal_oom_count": metal_oom_count,
        "near_oom_closes": near_oom_closes[-12:],
        "high_watermark_clients": high_watermark_clients,
        "compositor_stall": _derive_compositor_stall(klog_text, doctor_mod),
        "gpu_window_slots": _derive_gpu_window_slots(klog_text, doctor_mod),
    }


_ZC_STALL_SAMPLE_RE = re.compile(
    r"PONG ZC (\S+):\s+frames (\d+) in-place \d+,\s+"
    r"fence wait avg \d+ max \d+ us \(timeouts \d+, mode (\d+) saved (\d+)\)"
)


def _doctor_module(doctor_mod: Any = None) -> Any:
    return doctor_mod if doctor_mod is not None else _load_sibling_module("zizhan_klog_doctor", "zizhan-klog-doctor.py")


def _derive_compositor_stall(klog_text: str, doctor_mod: Any = None) -> dict[str, Any]:
    """Phase 98G backboardd compositor stall: doctor fields verbatim + `streak_start_tag` / `streak_end_tag` (the `PONG ZC <tag>` series)."""
    doc_mod = _doctor_module(doctor_mod)
    stall = dict(doc_mod._extract_compositor_stall(klog_text))
    start_frame = stall.get("start_frame")
    end_frame = stall.get("end_frame")
    streak_tag: str | None = None
    if stall.get("detected") and start_frame is not None and end_frame is not None:
        frames_by_tag: dict[str, set[int]] = {}
        for m in _ZC_STALL_SAMPLE_RE.finditer(klog_text):
            if int(m.group(3)) == 2:
                frames_by_tag.setdefault(m.group(1), set()).add(int(m.group(2)))
        for tag, frames in frames_by_tag.items():
            if start_frame in frames and end_frame in frames:
                streak_tag = tag
                break
    stall["streak_start_tag"] = streak_tag
    stall["streak_end_tag"] = streak_tag
    return stall


def _live_probe_note(gws: Any) -> str:
    """Host Task #32: `live_probe=<maps_diagnosis> (Maps live_peak=<N> MiB)` for observed v65 LiveWindow logs, else `""`."""
    lwp = gws.get("live_window_probe") if isinstance(gws, dict) else None
    if not isinstance(lwp, dict) or not lwp.get("observed"):
        return ""
    note = f"live_probe={lwp.get('maps_diagnosis') or 'UNOBSERVED'}"
    maps = (lwp.get("clients") or {}).get("Maps")
    live_peak = maps.get("live_peak_mib") if isinstance(maps, dict) else None
    if live_peak is not None:
        note += f" (Maps live_peak={live_peak} MiB)"
    return note


def _derive_gpu_window_slots(klog_text: str, doctor_mod: Any = None) -> dict[str, Any]:
    """DU-176 `PONG ADRENO` window slots: doctor fields verbatim (`maps_status` OK_384/LEGACY_256/UNDERSIZED/ABSENT) + `slots` alias of `clients`."""
    doc_mod = _doctor_module(doctor_mod)
    win = dict(doc_mod._extract_gpu_window_slots(klog_text))
    win["slots"] = win.get("clients") or {}
    return win


_SAFARI_GUARD_INSTALLED_RE = re.compile(
    r"Pong UI18:\s+MobileSafari SyncAgent UAF guard installed on -\[(\S+)\s+(\S+)\]"
)
_SAFARI_GUARD_DISABLED_RE = re.compile(
    r"Pong UI18:\s+MobileSafari SyncAgent UAF guard disabled\b"
)
_SAFARI_SYNC_ERROR3_RE = re.compile(
    r"failed lookup:\s*name\s*=\s*com\.apple\.SafariBookmarksSyncAgent,\s*"
    r"requestor\s*=\s*MobileSafari\[(\d+)\],\s*error\s*=\s*3\b"
)
_SAFARI_GUARD_EXPECTED_SLOTS = 2


def _clip_log_line(text: str) -> str:
    return text.replace("\r", "").strip()[:240]


def _derive_safari_sync_guard_summary(klog_text: str) -> dict[str, Any]:
    """Phase 99A `userland/zizhan-safari-sync-uaf18.h` guard state + SafariBookmarksSyncAgent `error = 3` lookup failures.

    `status`: `ARMED` (>=1 slot installed and not superseded by a later `disabled` line),
    `DISABLED` (`zizhan_safari_sync_lock=0` rollback line is the latest guard event), `ABSENT` (no guard line at all).
    """
    installed_slots: list[str] = []
    last_installed_pos = -1
    sample_lines: list[str] = []
    for m in _SAFARI_GUARD_INSTALLED_RE.finditer(klog_text):
        slot = f"{m.group(1)} {m.group(2)}"
        if slot not in installed_slots:
            installed_slots.append(slot)
        last_installed_pos = m.start()
        if len(sample_lines) < 2:
            ln_end = klog_text.find("\n", m.start())
            sample_lines.append(_clip_log_line(klog_text[m.start() : ln_end if ln_end >= 0 else len(klog_text)]))
    last_disabled_pos = -1
    for m in _SAFARI_GUARD_DISABLED_RE.finditer(klog_text):
        if last_disabled_pos < 0:
            ln_end = klog_text.find("\n", m.start())
            sample_lines.append(_clip_log_line(klog_text[m.start() : ln_end if ln_end >= 0 else len(klog_text)]))
        last_disabled_pos = m.start()

    err3_matches = list(_SAFARI_SYNC_ERROR3_RE.finditer(klog_text))
    err3_pids = sorted({int(m.group(1)) for m in err3_matches})
    for m in (err3_matches[:1] + err3_matches[-1:]) if len(err3_matches) > 1 else err3_matches:
        ls = klog_text.rfind("\n", 0, m.start()) + 1
        le = klog_text.find("\n", m.end())
        sample_lines.append(_clip_log_line(klog_text[ls : le if le >= 0 else len(klog_text)]))

    guard_disabled = last_disabled_pos >= 0
    guard_installed = bool(installed_slots)
    if guard_disabled and last_disabled_pos > last_installed_pos:
        status = "DISABLED"
    elif guard_installed:
        status = "ARMED"
    else:
        status = "ABSENT"
    return {
        "status": status,
        "guard_installed": guard_installed,
        "guard_disabled": guard_disabled,
        "installed_slots": installed_slots,
        "all_slots_installed": len(installed_slots) >= _SAFARI_GUARD_EXPECTED_SLOTS,
        "error3_count": len(err3_matches),
        "error3_pids": err3_pids,
        "sample_lines": sample_lines,
    }


def _combine_xnulog(console_bytes: bytes, pmsg_bytes: bytes) -> bytes:
    if console_bytes.startswith(b"XNULOG v1"):
        return console_bytes
    parts = [
        b"XNULOG v1 (zizhan klog: reason 5, flush 1)\n",
        f"===== CONSOLE @85200000 sig=5a4c4f47 start=0 size={len(console_bytes):x} =====\n".encode("ascii"),
        console_bytes,
    ]
    if pmsg_bytes:
        if not console_bytes.endswith(b"\n"):
            parts.append(b"\n")
        parts.append(
            f"===== DIAG @85400000 sig=5a4c4f47 start=0 size={len(pmsg_bytes):x} =====\n".encode("ascii")
        )
        parts.append(pmsg_bytes)
    return b"".join(parts)


def collect_snapshot(
    out_dir: Path,
    label: str,
    src: Path,
    host: str = "",
    port: int = 8089,
    token_file: str | None = None,
    timeout: float = 5.0,
    tail_console: int = 131072,
    tail_pmsg: int = 65536,
    keepalive: bool = False,
    dry_run: bool = False,
    mock_dir: Path | None = None,
    dsc_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute the 4-step telemetry collection and run doctor + crash-triage in memory."""
    out_resolved = out_dir.resolve()
    repo_resolved = REPO.resolve()
    if out_resolved == repo_resolved or repo_resolved in out_resolved.parents:
        raise SystemExit("SECURITY_ERROR: Telemetry outputs must stay outside the git repository")

    out_dir.mkdir(parents=True, exist_ok=True)
    token, secrets = load_secrets(token_file, src)
    t_start = time.monotonic()
    captured_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    steps: list[dict[str, Any]] = []
    status_obj: dict[str, Any] = {}
    sysctls_obj: dict[str, Any] = {}
    absent_oids: list[str] = []
    console_bytes = b""
    pmsg_bytes = b""

    if dry_run:
        for step_id, desc in (
            ("status", "GET /api/status"),
            ("sysctl", f"GET /api/sysctl ({len(TELEMETRY_SYSCTL_OIDS)} whitelisted OIDs)"),
            ("klog_console", f"GET /api/klog?zone=0 (tail={tail_console} B)"),
            ("klog_pmsg", f"GET /api/klog?zone=1 (tail={tail_pmsg} B)"),
        ):
            steps.append({"step": step_id, "status": "SKIP", "detail": f"dry-run: {desc}", "duration_ms": 0.0})
        doc = {
            "schema": SCHEMA,
            "label": label,
            "mode": "dry_run",
            "captured_at": captured_at,
            "overall_status": "SKIP",
            "elapsed_ms": round((time.monotonic() - t_start) * 1000.0, 1),
            "steps": steps,
            "device_status": None,
            "sysctls": {},
            "absent_sysctl_oids": [],
            "vm_summary": None,
            "audio_summary": None,
            "gpu_summary": None,
            "doctor_summary": None,
            "crash_triage": None,
        }
        _write_outputs(out_dir, doc, src, secrets)
        return doc

    if mock_dir is not None:
        # Offline deterministic replay from a local directory
        s0 = time.monotonic()
        st_path = mock_dir / "status.json"
        if st_path.is_file():
            try:
                raw_st = json.loads(st_path.read_text(encoding="utf-8"))
                if isinstance(raw_st, dict) and raw_st:
                    status_obj = raw_st
                    steps.append({"step": "status", "status": "PASS", "detail": "mock status.json", "duration_ms": round((time.monotonic() - s0) * 1000.0, 1)})
                elif isinstance(raw_st, dict):
                    steps.append({"step": "status", "status": "FAIL", "detail": "empty status.json", "duration_ms": 0.1})
                else:
                    steps.append({"step": "status", "status": "FAIL", "detail": "invalid status.json (expected object)", "duration_ms": 0.1})
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                steps.append({"step": "status", "status": "FAIL", "detail": f"corrupt status.json: {exc}", "duration_ms": 0.1})
        else:
            steps.append({"step": "status", "status": "FAIL", "detail": "missing status.json", "duration_ms": 0.1})

        sc_path = mock_dir / "sysctls.json"
        if sc_path.is_file():
            try:
                raw_sc = json.loads(sc_path.read_text(encoding="utf-8"))
                if isinstance(raw_sc, dict):
                    for oid in TELEMETRY_SYSCTL_OIDS:
                        if oid in raw_sc and raw_sc[oid] is not None:
                            sysctls_obj[oid] = raw_sc[oid]
                        else:
                            sysctls_obj[oid] = None
                            absent_oids.append(oid)
                    steps.append({"step": "sysctl", "status": "PASS", "detail": f"mock sysctls ({len(TELEMETRY_SYSCTL_OIDS) - len(absent_oids)} present)", "duration_ms": 0.1})
                else:
                    steps.append({"step": "sysctl", "status": "FAIL", "detail": "invalid sysctls.json", "duration_ms": 0.1})
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                steps.append({"step": "sysctl", "status": "FAIL", "detail": str(exc), "duration_ms": 0.1})
        else:
            steps.append({"step": "sysctl", "status": "SKIP", "detail": "no sysctls.json in mock_dir", "duration_ms": 0.0})

        kl_path = mock_dir / "klog.txt"
        if kl_path.is_file():
            try:
                console_bytes = kl_path.read_bytes()
                if len(console_bytes) > 0:
                    steps.append({"step": "klog_console", "status": "PASS", "detail": f"{len(console_bytes)} B", "duration_ms": 0.2})
                else:
                    steps.append({"step": "klog_console", "status": "FAIL", "detail": "0 B klog.txt", "duration_ms": 0.1})
            except OSError as exc:
                steps.append({"step": "klog_console", "status": "FAIL", "detail": str(exc), "duration_ms": 0.1})
        else:
            steps.append({"step": "klog_console", "status": "FAIL", "detail": "missing klog.txt", "duration_ms": 0.1})

        pm_path = mock_dir / "pmsg.txt"
        if pm_path.is_file():
            try:
                pmsg_bytes = pm_path.read_bytes()
                steps.append({"step": "klog_pmsg", "status": "PASS", "detail": f"{len(pmsg_bytes)} B", "duration_ms": 0.1})
            except OSError as exc:
                steps.append({"step": "klog_pmsg", "status": "FAIL", "detail": str(exc), "duration_ms": 0.1})
        else:
            steps.append({"step": "klog_pmsg", "status": "SKIP", "detail": "no pmsg.txt", "duration_ms": 0.0})
        mode_name = "mock_dir"
    else:
        if not host:
            raise SystemExit("Pass --host <ip>, set ZIZHAN_HOST=<ip>, or use --dry-run / --mock-dir")
        cli = DebugdHttpClient(host=host, port=port, token=token, timeout=timeout)
        mode_name = "live_http"

        if keepalive:
            try:
                cli.request("POST", "/api/keepalive", {"seconds": 360})
            except Exception:
                pass

        # Step 1: /api/status
        t0 = time.monotonic()
        try:
            code, _, raw = cli.request("GET", "/api/status")
            dt = round((time.monotonic() - t0) * 1000.0, 1)
            if code != 200 or not raw:
                steps.append({"step": "status", "status": "FAIL", "detail": f"HTTP {code} ({len(raw)} B)", "duration_ms": dt})
            else:
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict) or "uptime_ms" not in parsed:
                    steps.append({"step": "status", "status": "FAIL", "detail": "missing uptime_ms in /api/status", "duration_ms": dt})
                else:
                    status_obj = parsed
                    _write_text_atomic(
                        out_dir / "status.json",
                        json.dumps(_scrub_json_obj(status_obj, src, secrets), indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                    )
                    steps.append({"step": "status", "status": "PASS", "detail": f"uptime_ms={status_obj.get('uptime_ms')}", "duration_ms": dt})
        except (OSError, socket.timeout, urllib.error.URLError, http.client.HTTPException, UnicodeDecodeError, json.JSONDecodeError) as exc:
            steps.append({"step": "status", "status": "FAIL", "detail": scrub_text(str(exc), src, secrets), "duration_ms": round((time.monotonic() - t0) * 1000.0, 1)})

        # Step 2: whitelisted /api/sysctl reads
        t0 = time.monotonic()
        sc_errors: list[str] = []
        for oid in TELEMETRY_SYSCTL_OIDS:
            try:
                code, _, raw = cli.request("GET", "/api/sysctl", {"name": oid})
                if code == 200 and raw:
                    obj = json.loads(raw.decode("utf-8"))
                    if not isinstance(obj, dict):
                        sc_errors.append(f"{oid}:invalid_json_type")
                        continue
                    val = obj.get("value")
                    sysctls_obj[oid] = scrub_text(val, src, secrets) if isinstance(val, str) else val
                elif code == 404:
                    sysctls_obj[oid] = None
                    absent_oids.append(oid)
                else:
                    sc_errors.append(f"{oid}:HTTP_{code}")
            except (OSError, socket.timeout, urllib.error.URLError, http.client.HTTPException, UnicodeDecodeError, json.JSONDecodeError) as exc:
                sc_errors.append(f"{oid}:{exc}")
        dt = round((time.monotonic() - t0) * 1000.0, 1)
        if sc_errors:
            steps.append({"step": "sysctl", "status": "FAIL", "detail": scrub_text("; ".join(sc_errors[:3]), src, secrets), "duration_ms": dt})
        else:
            present_n = len(TELEMETRY_SYSCTL_OIDS) - len(absent_oids)
            steps.append({"step": "sysctl", "status": "PASS", "detail": f"{present_n}/{len(TELEMETRY_SYSCTL_OIDS)} OIDs read ({len(absent_oids)} absent 404)", "duration_ms": dt})

        # Step 3: /api/klog zone=0 (CONSOLE)
        t0 = time.monotonic()
        try:
            tot0 = _safe_int(status_obj.get("klog_total_bytes"), None)
            if tot0 is not None and tot0 < 0:
                tot0 = None
            console_bytes, dropped0 = _fetch_klog_tail(cli, zone=0, known_total=tot0, tail_bytes=tail_console)
            dt = round((time.monotonic() - t0) * 1000.0, 1)
            if len(console_bytes) == 0:
                steps.append({"step": "klog_console", "status": "FAIL", "detail": "0 B console klog", "duration_ms": dt})
            else:
                _write_text_atomic(
                    out_dir / "klog-console.txt",
                    scrub_text(console_bytes.decode("latin-1", errors="replace"), src, secrets),
                )
                steps.append(
                    {
                        "step": "klog_console",
                        "status": "PASS",
                        "detail": f"{len(console_bytes)} B (dropped={dropped0}, sha256={hashlib.sha256(console_bytes).hexdigest()[:12]})",
                        "duration_ms": dt,
                    }
                )
        except Exception as exc:
            steps.append({"step": "klog_console", "status": "FAIL", "detail": scrub_text(str(exc), src, secrets), "duration_ms": round((time.monotonic() - t0) * 1000.0, 1)})

        # Step 4: /api/klog zone=1 (DIAG / pmsg)
        t0 = time.monotonic()
        try:
            tot1 = _safe_int(status_obj.get("pmsg_bytes"), None)
            if tot1 is not None and tot1 < 0:
                tot1 = None
            if tot1 == 0:
                pmsg_bytes = b""
                steps.append({"step": "klog_pmsg", "status": "PASS", "detail": "0 B (pmsg_bytes=0)", "duration_ms": round((time.monotonic() - t0) * 1000.0, 1)})
            else:
                pmsg_bytes, dropped1 = _fetch_klog_tail(cli, zone=1, known_total=tot1, tail_bytes=tail_pmsg)
                dt = round((time.monotonic() - t0) * 1000.0, 1)
                if pmsg_bytes:
                    _write_text_atomic(
                        out_dir / "klog-pmsg.txt",
                        scrub_text(pmsg_bytes.decode("latin-1", errors="replace"), src, secrets),
                    )
                steps.append({"step": "klog_pmsg", "status": "PASS", "detail": f"{len(pmsg_bytes)} B (dropped={dropped1})", "duration_ms": dt})
        except Exception as exc:
            steps.append({"step": "klog_pmsg", "status": "FAIL", "detail": scrub_text(str(exc), src, secrets), "duration_ms": round((time.monotonic() - t0) * 1000.0, 1)})

    doctor_mod = _load_sibling_module("zizhan_klog_doctor", "zizhan-klog-doctor.py")
    triage_mod = _load_sibling_module("zizhan_crash_triage", "zizhan-crash-triage.py")

    doctor_doc: dict[str, Any] | None = None
    triage_doc: dict[str, Any] | None = None
    klog_text_combined = ""
    if console_bytes:
        combined_buf = _combine_xnulog(console_bytes, pmsg_bytes)
        doctor_doc = doctor_mod.analyze_klog(combined_buf, label=label)
        klog_text_combined = (
            (console_bytes + b"\n" + pmsg_bytes)
            .replace(b"\x00", b"")
            .decode("latin-1", errors="replace")
        )
        sym = triage_mod.AdaptiveSymbolizer(dsc_dir=dsc_dir)
        raw_crashes = triage_mod.parse_log_crashes(klog_text_combined, source_name="live_klog")
        triage_doc = triage_mod.triage_records(raw_crashes, sym)

    vm_summary = _derive_vm_summary(sysctls_obj, klog_text_combined)
    audio_summary = _derive_audio_summary(klog_text_combined)
    gpu_summary = _derive_gpu_summary(klog_text_combined, doctor_mod)
    safari_sync_guard = _derive_safari_sync_guard_summary(klog_text_combined)
    any_step_fail = any(s["status"] == "FAIL" for s in steps)
    redline_fail = bool(isinstance(doctor_doc, dict) and doctor_doc.get("overall_verdict") == "FAIL")
    overall_status = "FAIL" if (any_step_fail or not console_bytes or redline_fail) else "PASS"

    doc = {
        "schema": SCHEMA,
        "label": label,
        "mode": mode_name,
        "captured_at": captured_at,
        "overall_status": overall_status,
        "step_failures": [s["step"] for s in steps if s["status"] == "FAIL"],
        "elapsed_ms": round((time.monotonic() - t_start) * 1000.0, 1),
        "steps": steps,
        "device_status": status_obj or None,
        "sysctls": sysctls_obj,
        "absent_sysctl_oids": absent_oids,
        "vm_summary": vm_summary,
        "audio_summary": audio_summary,
        "gpu_summary": gpu_summary,
        "safari_sync_guard": safari_sync_guard,
        "doctor_summary": doctor_doc,
        "crash_triage": triage_doc,
    }
    _write_outputs(out_dir, doc, src, secrets)
    return doc


def _render_snapshot_markdown(doc: dict[str, Any]) -> str:
    lines = [
        f"# `zizhan` 便携实时遥测快照（`{doc['label']}`）",
        "",
        f"- **综合结论**：**`{doc['overall_status']}`**（模式：`{doc['mode']}`，耗时：`{doc['elapsed_ms']}` ms，时间：`{doc['captured_at']}`）",
        "",
        "## 1. 采证步骤状态",
        "",
        "| 步骤 | 状态 | 耗时 (ms) | 详情 |",
        "| --- | :---: | ---: | --- |",
    ]
    for st in doc["steps"]:
        det = str(st["detail"]).replace("|", "\\|")
        lines.append(f"| `{st['step']}` | **`{st['status']}`** | {st['duration_ms']} | {det} |")

    dev = doc.get("device_status")
    if isinstance(dev, dict) and dev:
        up_s = max(0, _safe_int(dev.get("uptime_ms"), 0) or 0) // 1000
        lines.extend(
            [
                "",
                "## 2. 实时设备状态与内存水位",
                "",
                f"- **运行与看门狗**：`uptime={up_s}s`，`autoreset_rem={dev.get('autoreset_rem_s')}s`",
                f"- **电池与温控档位**：`{dev.get('batt_soc_pct')}%` (`{dev.get('batt_mv')} mV`, `{dev.get('batt_ma')} mA`, charging=`{dev.get('batt_charging')}`)，thermal CPU=`{dev.get('cpu_thermal_lvl')}` / GPU=`{dev.get('gpu_thermal_lvl')}`",
                f"- **面板状态**：`lid_closed={dev.get('lid_closed')}`，`outer_view={dev.get('outer_active_view')}`，`inner_pwr={dev.get('inner_display_pwr')}`",
            ]
        )
    vm = doc.get("vm_summary") or {}
    if isinstance(vm, dict) and (vm.get("hw_memsize_mib") is not None or vm.get("free_plus_spec_mib") is not None):
        lines.append(
            f"- **VM 水位 (`sysctl`)**：`hw.memsize={vm.get('hw_memsize_mib')} MiB`，空闲+投机页=`{vm.get('free_plus_spec_mib')} MiB`，压缩池=`{vm.get('compressor_used_mib')} MiB`，压力等级=`{vm.get('memory_pressure')}`"
        )

    doc_sum = doc.get("doctor_summary") or {}
    if isinstance(doc_sum, dict) and doc_sum and not doc_sum.get("error"):
        rl = doc_sum.get("redlines") or {}
        vp = doc_sum.get("vpu") or {}
        sl = doc_sum.get("sleep") or {}
        lines.extend(
            [
                "",
                "## 3. `klog` 医生与崩溃快筛",
                "",
                f"- **8 类红线门禁**：**`{rl.get('verdict')}`**（命中 `{rl.get('total_redline_hits')}` 条）",
                f"- **深睡与 VPU**：`asleep_ms={sl.get('asleep_ms_total')}` ms (`cpu_off_fail={sl.get('cpu_off_fail')}`)，VPU=`{vp.get('vt_verdict')}` (`zc_frames={vp.get('zc_frames')}`)",
            ]
        )
    aud = doc.get("audio_summary")
    if isinstance(aud, dict) and (
        aud.get("bindfs_observed")
        or aud.get("factory_accepted")
        or aud.get("routing_mode")
        or aud.get("start_probe_total", 0) > 0
    ):
        lines.append(
            f"- **音频 HAL / StartIO 探针**：status=`{aud.get('hal_status')}`，"
            f"bindfs=`{aud.get('bindfs_result')}/{aud.get('bindfs_errno')}`，"
            f"routing=`{aud.get('routing_mode')}`，"
            f"HAL StartIO=`{aud.get('hal_startio_ok_count')}/{aud.get('hal_startio_count')}`，"
            f"START_PROBE=`{aud.get('start_probe_ok_count')}/{aud.get('start_probe_total')}` "
            f"(`rc=-66681`: `{aud.get('start_probe_cannot_start_count')}`)"
        )
    gpu = doc.get("gpu_summary")
    if isinstance(gpu, dict) and (
        gpu.get("opens_observed", 0) > 0
        or gpu.get("closes_observed", 0) > 0
        or gpu.get("no_space_refusals", 0) > 0
        or gpu.get("metal_oom_count", 0) > 0
    ):
        lines.append(
            f"- **GPU 36 槽位遥测**：opens=`{gpu.get('opens_observed')}` / closes=`{gpu.get('closes_observed')}`，"
            f"max_slot=`{gpu.get('max_slot_seen')}/{gpu.get('slot_capacity')}` (`36_slot={gpu.get('uses_36_slot_layout')}`, `maps_384m={gpu.get('maps_384m_observed')}`)，"
            f"no_space=`{gpu.get('no_space_refusals')}`，oom=`{gpu.get('metal_oom_count')}`，near_oom=`{len(gpu.get('near_oom_closes') or [])}`"
        )
    if isinstance(gpu, dict):
        cst = gpu.get("compositor_stall")
        if isinstance(cst, dict) and cst.get("samples", 0) > 0:
            lines.append(
                f"- **合成器停摆 (`compositor_stall`)**：detected=`{cst.get('detected')}`，"
                f"max_streak=`{cst.get('max_streak_frames')}` 帧"
                f" (`{cst.get('streak_start_tag')}` `{cst.get('start_frame')}`→`{cst.get('streak_end_tag')}` `{cst.get('end_frame')}`)"
            )
        gws = gpu.get("gpu_window_slots")
        if isinstance(gws, dict) and (gws.get("maps_status") not in (None, "ABSENT") or gws.get("slots")):
            lines.append(
                f"- **DU-176 Maps 窗口**：status=`{gws.get('maps_status')}`，`{gws.get('maps_window_mib')} MiB`，"
                f"clients=`{sorted((gws.get('slots') or {}).keys())}`"
                + (f"，`{_note}`" if (_note := _live_probe_note(gws)) else "")
            )
    ssg = doc.get("safari_sync_guard")
    if isinstance(ssg, dict) and (ssg.get("status") != "ABSENT" or ssg.get("error3_count", 0) > 0):
        lines.append(
            f"- **MobileSafari SyncAgent UAF 守卫 (Phase 99A)**：status=**`{ssg.get('status')}`**，"
            f"`error=3` 触发=`{ssg.get('error3_count')}` 次，slots=`{len(ssg.get('installed_slots') or [])}/{_SAFARI_GUARD_EXPECTED_SLOTS}`"
        )
    tri = doc.get("crash_triage") or {}
    if tri:
        lines.append(f"- **窗口崩溃捕获**：`{tri.get('crash_count', 0)}` 条（分布：`{tri.get('categories_summary') or {}}`）")

    lines.append("")
    return "\n".join(lines)


def _write_outputs(out_dir: Path, doc: dict[str, Any], src: Path, secrets: Sequence[str]) -> None:
    clean_doc = _scrub_json_obj(doc, src, secrets)
    clean_json = json.dumps(clean_doc, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    clean_md = scrub_text(_render_snapshot_markdown(clean_doc), src, secrets)
    _write_text_atomic(out_dir / "snapshot.json", clean_json)
    _write_text_atomic(out_dir / "snapshot.md", clean_md)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Zero-daemon portable telemetry snapshotter over :8089.")
    p.add_argument("--host", default=os.environ.get("ZIZHAN_HOST", ""), help="Phone LAN IP (or host:port)")
    p.add_argument("--port", type=int, default=8089, help="zizhand HTTP port (default: 8089)")
    p.add_argument("--token-file", default=None, help="Bearer token file (default: $ZIZHAN_SRC/work/.zizhan-dbg-token)")
    p.add_argument("--label", default="telemetry", help="Run label for output folder")
    p.add_argument("--out-dir", default="", help="Output directory (default: $ZIZHAN_SRC/logs/telemetry/<ts>-<label>)")
    p.add_argument("--timeout", type=float, default=5.0, help="Per-request HTTP timeout seconds")
    p.add_argument("--tail-console", type=int, default=131072, help="Max console klog tail bytes (default: 131072)")
    p.add_argument("--tail-pmsg", type=int, default=65536, help="Max diag/pmsg tail bytes (default: 65536)")
    p.add_argument("--keepalive", action="store_true", help="Extend pong_autoreset lease before snapshot (off by default)")
    p.add_argument("--dry-run", action="store_true", help="Offline rehearsal emitting SKIP steps without network I/O")
    p.add_argument("--mock-dir", default="", help="Offline directory containing status.json / sysctls.json / klog.txt")
    p.add_argument("--dsc-dir", default=os.environ.get("ZIZHAN_DSC_DIR", ""), help="Optional DSC_DIR for crash symbolication")
    p.add_argument("--quiet", action="store_true", help="Suppress Markdown stdout output")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    src = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
    lbl = sanitize_label(args.label)
    if args.out_dir:
        out_dir = Path(args.out_dir)
    else:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir = src / "logs/telemetry" / f"{ts}-{lbl}"

    doc = collect_snapshot(
        out_dir=out_dir,
        label=lbl,
        src=src,
        host=args.host.strip(),
        port=args.port,
        token_file=args.token_file,
        timeout=args.timeout,
        tail_console=args.tail_console,
        tail_pmsg=args.tail_pmsg,
        keepalive=args.keepalive,
        dry_run=args.dry_run,
        mock_dir=Path(args.mock_dir) if args.mock_dir else None,
        dsc_dir=Path(args.dsc_dir) if args.dsc_dir else None,
    )
    if not args.quiet:
        sys.stdout.write((out_dir / "snapshot.md").read_text(encoding="utf-8"))
    if doc["overall_status"] == "FAIL":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
