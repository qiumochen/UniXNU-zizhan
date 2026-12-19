#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unattended Pre-Attended Interactive Smoke & Unified Gate for MIX Fold 2 (zizhan).

Runs BEFORE calling the user for attended verification so regressions like
post-wake CoreBrightness/CoreMotion crashes, launchd 8s respawn throttling,
compositor freezes, or Wi-Fi DHCP lost-discover stalls are caught unattended.

Two operating modes:
  1. Live interactive soak (`--host <ip>` or auto-discovered `zizhan_debugd=1` phone):
     boot-ready -> baseline screenshot -> deep-sleep/display-off -> wake ->
     unlock swipe -> Control Center brightness commit -> optional app open ->
     post-wake liveness & screenshot check -> full klog harvest ->
     unified `zizhan-klog-doctor.py` + `zizhan-crash-triage.py` gate.
  2. Offline unified gate (`--klog-only <klog>`):
     runs `zizhan-klog-doctor.py` + `zizhan-crash-triage.py` together and emits
     a single GO / BLOCK Markdown + JSON gate card (also invoked by `cycle.sh`).
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any
import zlib

MAC_DIR = Path(__file__).resolve().parent
REPO = MAC_DIR.parents[2]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
SCHEMA = "zizhan-pre-attended-smoke-v1"
DELIVERY_AUDIT_SCHEMA = "zizhan-delivery-gate-audit-v1"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

# v63 Adreno GPU window layout (ZizhanGpuWindows.h, Phase 89):
# 36 isolated slots (up from legacy v61 26 slots), WidgetRenderer promoted to 128 MiB,
# background daemons confined to 14x 32 MiB KindDaemon slots (22..35).
V63_GPU_SLOT_COUNT = 36
LEGACY_V61_GPU_SLOT_COUNT = 26
V63_WIDGET_RENDERER_MIN_MIB = 128
V63_KIND_DAEMON_MIN_SLOT = 22
V63_KIND_DAEMON_MAX_SLOT = 35
V63_KIND_DAEMON_MIB = 32

_INVALID_SIGNOFF_TOKENS = frozenset(
    {
        "",
        "none",
        "null",
        "n/a",
        "na",
        "todo",
        "tbd",
        "pending",
        "skip",
        "skipped",
        "bypass",
        "waive",
        "waived",
        "false",
        "0",
        "no",
        "unverified",
        "machine_only",
        "machine-only",
        "auto",
        "fail",
        "failed",
        "blocked",
        "rejected",
    }
)
_NEGATIVE_SIGNOFF_ID_RE = re.compile(
    r"(?:^|[\s:._/-])(?:fail|failed|block|blocked|pending|todo|tbd|skip|skipped|bypass|waive|waived|reject|rejected|unverified|machine[_-]?only)(?:$|[\s:._/-])",
    re.I,
)
_POSITIVE_SIGNOFF_FILE_RE = re.compile(
    r"(?:DELIVERY_GATE_PASS|CARBON_VISUAL_PASS|CARBON_SIGNOFF(?:_PASS)?|visual_signoff|逐帧|目视签收|Carbon[^\r\n]{0,40}PASS)",
    re.I,
)
_NEGATIVE_SIGNOFF_FILE_RE = re.compile(
    r"(?:DELIVERY_GATE_FAIL|MACHINE_FAIL|BLOCKED_BY_CARBON_DELIVERY_GATE|\bPENDING\b|\bTODO\b|\bREJECTED\b)",
    re.I,
)
_STRONG_PASS_SIGNOFF_FILE_RE = re.compile(
    r"(?:DELIVERY_GATE_PASS|CARBON_VISUAL_PASS|CARBON_SIGNOFF_PASS)",
    re.I,
)
_RE_GPU_CLIENT_OPEN = re.compile(
    r"PONG ADRENO:\s+client\s+(\S+)\s+(?:assigned\s+)?slot\s+(\d+)\s+window\s+(\d+)\s+MiB"
)
_RE_GPU_CLIENT_CLOSED = re.compile(
    r"PONG ADRENO:\s+client\s+(\S+)\s+closed\s+slot\s+(\d+)\s+peak\s+(\d+)\s+of\s+(\d+)\s+MiB"
)
_RE_GPU_NOSPACE = re.compile(
    r"(?:PONG ADRENO:[^\r\n]*(?:kIOReturnNoSpace|0xe00002d5|no free slot)|(?:kIOReturnNoSpace|0xe00002d5)[^\r\n]*(?:PONG ADRENO|GPU|Metal|slot))",
    re.I,
)


def _sanitize_label(label: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(label or "")).strip(".-")
    return cleaned or "pre-attended-smoke"


def _safe_int(val: Any, default: int = 0, *, allow_bool: bool = False) -> int:
    if val is None:
        return default
    if isinstance(val, bool):
        return int(val) if allow_bool else default
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else default
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return int(s)
        except ValueError:
            return default
    return default


def _is_non_blocking_telemetry_crash(card: dict[str, Any]) -> bool:
    if not isinstance(card, dict):
        return False
    if card.get("category") == "TELEMETRY_BG_CRASH":
        return True
    if card.get("source_kind") == "launchd_daemon_crash":
        ident = " ".join(str(card.get(k) or "") for k in ("bundle_id", "process"))
        if DOCTOR.TELEMETRY_DAEMON_RE.search(ident):
            return True
    return False


def _write_bytes_atomic(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=dest.name + ".", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_text_atomic(dest: Path, text: str) -> None:
    _write_bytes_atomic(dest, text.encode("utf-8"))


def _extract_current_boot_console(klog_bytes: bytes) -> str:
    """Slice XNULOG v1 CONSOLE zone to the latest cold-boot boundary (matching klog-doctor)."""
    raw_text = klog_bytes.decode("latin-1", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    split = DOCTOR.split_xnulog_zones(raw_text)
    console_all = split["console"]
    all_lines = console_all.splitlines()
    boot_starts = [i for i, ln in enumerate(all_lines) if ln.lstrip().startswith("Darwin Kernel Version")]
    if boot_starts:
        start_idx = boot_starts[-1]
        prev_boot = boot_starts[-2] if len(boot_starts) >= 2 else -1
        lookback = max(prev_boot + 1, start_idx - 32)
        for pre_i in range(lookback, start_idx):
            if "pong ram:" in all_lines[pre_i].lower() or "darwinboot" in all_lines[pre_i].lower():
                start_idx = pre_i
                break
        return "\n".join(all_lines[start_idx:]) + ("\n" if all_lines[start_idx:] else "")
    return console_all


def _load_sibling_module(module_name: str, filename: str) -> Any:
    path = MAC_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DOCTOR = _load_sibling_module("zizhan_klog_doctor", "zizhan-klog-doctor.py")
TRIAGE = _load_sibling_module("zizhan_crash_triage", "zizhan-crash-triage.py")
ZCTL = _load_sibling_module("zizhan_zctl", "zctl.py")
IPA_COMPAT = _load_sibling_module("zizhan_ipa_compat", "zizhan-ipa-compat.py")
# Phase 99A `safari_sync_guard` extractor is reused verbatim from telemetry-snap (Task #22) so both tools share one definition.
TELEMETRY_SNAP = _load_sibling_module("zizhan_telemetry_snap", "zizhan-telemetry-snap.py")

# Verified iPadOS 18.7.10 (22H374) built-in & Zizhan common app smoke targets.
DEFAULT_COMMON_APPS: tuple[dict[str, Any], ...] = (
    {"slug": "settings", "bundle_id": "com.apple.Preferences", "name": "设置", "tier": "core", "procs": ("Preferences",)},
    {"slug": "safari", "bundle_id": "com.apple.mobilesafari", "name": "Safari", "tier": "core", "procs": ("MobileSafari", "com.apple.WebKit.WebContent", "com.apple.WebKit.GPU")},
    {"slug": "camera", "bundle_id": "com.apple.camera", "name": "原版相机", "tier": "core", "procs": ("Camera",), "dismiss_alert": True},
    {"slug": "photos", "bundle_id": "com.apple.mobileslideshow", "name": "照片", "tier": "core", "procs": ("MobileSlideShow", "Photos")},
    {"slug": "files", "bundle_id": "com.apple.DocumentsApp", "name": "文件", "tier": "core", "procs": ("Files", "DocumentsApp")},
    {"slug": "notes", "bundle_id": "com.apple.mobilenotes", "name": "备忘录", "tier": "core", "procs": ("MobileNotes",)},
    {"slug": "calendar", "bundle_id": "com.apple.mobilecal", "name": "日历", "tier": "core", "procs": ("MobileCal",)},
    {"slug": "clock", "bundle_id": "com.apple.mobiletimer", "name": "时钟", "tier": "core", "procs": ("MobileTimer",)},
    {"slug": "calculator", "bundle_id": "com.apple.calculator", "name": "计算器", "tier": "core", "procs": ("Calculator",)},
    {"slug": "reminders", "bundle_id": "com.apple.reminders", "name": "提醒事项", "tier": "core", "procs": ("Reminders",)},
    {"slug": "maps", "bundle_id": "com.apple.Maps", "name": "地图", "tier": "core", "procs": ("Maps",), "dismiss_alert": True},
    {"slug": "voicememos", "bundle_id": "com.apple.VoiceMemos", "name": "语音备忘录", "tier": "core", "procs": ("VoiceMemos",), "dismiss_alert": True},
    {"slug": "contacts", "bundle_id": "com.apple.MobileAddressBook", "name": "通讯录", "tier": "extra", "procs": ("MobileAddressBook", "Contacts")},
    {"slug": "shortcuts", "bundle_id": "com.apple.shortcuts", "name": "快捷指令", "tier": "extra", "procs": ("Shortcuts",)},
    {"slug": "freeform", "bundle_id": "com.apple.freeform", "name": "无边记", "tier": "extra", "procs": ("Freeform",)},
    {"slug": "appstore", "bundle_id": "com.apple.AppStore", "name": "App Store", "tier": "extra", "procs": ("AppStore",)},
    {"slug": "installer", "bundle_id": "com.zizhan.installer", "name": "IPA安装器", "tier": "extra", "procs": ("ZizhanInstaller",)},
    {"slug": "compatsuite", "bundle_id": "com.zizhan.compatsuite", "name": "兼容套件", "tier": "extra", "procs": ("ZizhanCompatSuite",)},
)


def resolve_app_smoke_targets(
    preset: str = "",
    explicit_list: str = "",
    ipa_dir: Path | None = None,
    dsc_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build ordered app smoke target list plus optional decrypted IPA preflight entries."""
    by_bid = {a["bundle_id"]: dict(a) for a in DEFAULT_COMMON_APPS}
    targets: list[dict[str, Any]] = []
    seen: set[str] = set()

    if explicit_list.strip():
        for raw in explicit_list.split(","):
            bid = raw.strip()
            if not bid or bid in seen:
                continue
            seen.add(bid)
            if bid in by_bid:
                targets.append(by_bid[bid])
            else:
                slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", bid.split(".")[-1]).strip("-").lower() or "app"
                targets.append({"slug": slug, "bundle_id": bid, "name": bid, "tier": "custom", "procs": (bid.split(".")[-1],)})
    elif preset in ("core", "all"):
        for a in DEFAULT_COMMON_APPS:
            if preset == "core" and a["tier"] != "core":
                continue
            targets.append(dict(a))
            seen.add(a["bundle_id"])

    ipa_preflight: list[dict[str, Any]] = []
    if ipa_dir is not None and ipa_dir.is_dir():
        for ipa_path in sorted(ipa_dir.glob("*.ipa")):
            pf = IPA_COMPAT.preflight_ipa(ipa_path, dsc_dir=dsc_dir)
            bid = str(pf.get("bundle_id") or "").strip()
            exec_name = str(pf.get("executable") or "").strip()
            cryptid = int(pf.get("cryptid", 0) or 0)
            enc_bins = pf.get("encrypted_binaries") or []
            enc = bool(pf.get("encrypted", False)) or cryptid != 0 or bool(enc_bins)
            static_status = str(pf.get("static_status") or "").strip().upper()
            verdict_raw = str(pf.get("verdict") or pf.get("verdict_code") or "").strip()
            if not verdict_raw:
                if enc:
                    verdict_raw = "UNSUPPORTED_ENCRYPTED"
                elif static_status == "REJECTED":
                    verdict_raw = "REJECTED"
                else:
                    verdict_raw = "READY"
            reason = str(pf.get("reason") or pf.get("reject_reason") or "").strip()
            ready_ok = (not enc) and (static_status != "REJECTED") and (verdict_raw.upper() not in ("REJECTED", "UNSUPPORTED_ENCRYPTED"))
            rec = {
                "file": ipa_path.name,
                "bundle_id": bid,
                "executable": exec_name,
                "encrypted": enc,
                "static_status": static_status or ("READY_FOR_DEVICE" if ready_ok else "REJECTED"),
                "verdict": verdict_raw,
                "reason": reason,
            }
            ipa_preflight.append(rec)
            if ready_ok and bid and bid not in seen and (preset or explicit_list.strip()):
                seen.add(bid)
                slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", ipa_path.stem).strip("-").lower() or "ipa"
                targets.append(
                    {
                        "slug": f"ipa-{slug}",
                        "bundle_id": bid,
                        "name": ipa_path.stem,
                        "tier": "ipa",
                        "procs": tuple(x for x in (exec_name, bid.split(".")[-1]) if x),
                    }
                )
    return targets, ipa_preflight


def evaluate_daily02_klog(klog_text: str) -> dict[str, Any]:
    """Verify DAILY-02 battery/thermal/jetsam/tz-wake assertions from real device klog."""
    # BAT-1/2: zizhan OEM table (errors=0, dual gauges) + non-truncated capacity (>100 mAh)
    board_err_vals = [int(x) for x in re.findall(r"(?:ZIZHAN_BATT_HEALTH_DATA|PongBattery):[^\r\n]*errors=(\d+)", klog_text)]
    board_errors = max(board_err_vals) if board_err_vals else None
    m_batt = re.search(r"PongBattery:\s+\d+%[^\r\n]*\bfull\s+(\d+)\s+design\s+(\d+)\s*mAh", klog_text)
    if m_batt:
        raw_mah: int | None = int(m_batt.group(1))
    else:
        m_batt2 = re.search(r"(?:raw=|Nominal=)(\d+)", klog_text)
        raw_mah = int(m_batt2.group(1)) if m_batt2 else None
    has_chg_vote = bool(
        re.search(
            r"(?:PongBattery|ZizhanBatteryPolicy|ZIZHAN_BATT):[^\r\n]*(?:zizhan_chg_ma|fcc=|chg_lim=|BATT_CHG_|soft.?limit)",
            klog_text,
            re.I,
        )
    )
    # T-1..5: TSENS retry / early thermal start / battery thermal hook
    has_thermal = bool(re.search(r"(?:ZIZHAN_THERMAL|ZizhanThermal|Pong CPU:\s+thermal):", klog_text))
    tsens_invalids = [int(x) for x in re.findall(r"(?:ZIZHAN_THERMAL|ZizhanThermal):[^\r\n]*\binvalid=(\d+)", klog_text)]
    max_tsens_invalid = max(tsens_invalids) if tsens_invalids else 0
    # D2-02: wifi-service18 & sleepserver not jetsam-killed
    wifi_jetsam = bool(re.search(r"memorystatus:[^\r\n]*killing[^\r\n]*(?:wifi-service18|sleepserver)", klog_text))
    # D2-04: wake timezone refresh log (when sleep/wake occurred)
    has_tz_wake = bool(re.search(r"Zizhan (?:TZ|tz|time.?zone)|resetSystemTimeZone", klog_text, re.I))
    # D2-05: Photos / MobileSlideShow process hook active when Photos launched
    has_photos_hook = bool(re.search(r"(?:Pong UI18|open-bundle)[^\r\n]*(?:MobileSlideShow|mobileslideshow|Photos)", klog_text))

    ok = (
        (board_errors is None or board_errors == 0)
        and (raw_mah is not None and raw_mah >= 100)
        and has_thermal
        and (max_tsens_invalid <= 2)
        and (not wifi_jetsam)
    )
    return {
        "ok": ok,
        "board_errors": board_errors,
        "raw_mah": raw_mah,
        "has_chg_vote": has_chg_vote,
        "has_thermal": has_thermal,
        "max_tsens_invalid": max_tsens_invalid,
        "wifi_or_sleep_jetsam": wifi_jetsam,
        "has_tz_wake": has_tz_wake,
        "has_photos_hook": has_photos_hook,
    }


def evaluate_vrr_klog(klog_text: str) -> dict[str, Any]:
    """Verify PERF-02B opt-in pong_vrr=1 60<->120 Hz panel switching telemetry."""
    enabled = bool(re.search(r"PONG VRR:\s+(?:opt-in\s+)?enabled\b", klog_text))
    switches = len(re.findall(r"PONG VRR:[^\r\n]*(?:(?<!<)->\s*(?:60|120)\s*Hz|\bswitch(?:ed|ing)?\b)", klog_text))
    for m_stats in re.finditer(r"PONG VRR:[^\r\n]*switches=(\d+)", klog_text):
        switches = max(switches, int(m_stats.group(1)))
    vrr_benign_re = re.compile(r"\b(?:fail|fails|error|errors|timeout|timeouts|abort|aborts)=(?:0|none)\b", re.I)
    vrr_errs = sum(
        1
        for m_ln in re.finditer(r"PONG VRR:[^\r\n]+", klog_text)
        if re.search(r"\b(?:fail|failed|error|errors|timeout|timeouts|abort|aborted)\b", vrr_benign_re.sub("", m_ln.group(0)), re.I)
    )
    max_skips = 0
    for m_tr in re.finditer(
        r"PONG VRR:\s+target=(\d+)\s+res=(\d+)\s+cur=(\d+)\s+to60=(\d+)\s+to120=(\d+)\s+skips=(\d+)\s+q=(\d+)",
        klog_text,
    ):
        res_v = int(m_tr.group(2))
        to60_v = int(m_tr.group(4))
        to120_v = int(m_tr.group(5))
        skips_v = int(m_tr.group(6))
        q_v = int(m_tr.group(7))
        switches = max(switches, to60_v + to120_v)
        max_skips = max(max_skips, skips_v)
        if res_v != 0 or q_v != 0:
            vrr_errs += 1
    if max_skips > 0:
        vrr_errs += max_skips
    zc_timeouts = 0
    for m_zc in re.finditer(r"PONG ZC(?:\s+\S+)?:([^\r\n]*)", klog_text):
        zc_timeouts += sum(int(x) for x in re.findall(r"\btimeouts[= ](\d+)", m_zc.group(1)))
    ok = enabled and (vrr_errs == 0) and (zc_timeouts == 0)
    return {
        "ok": ok,
        "enabled": enabled,
        "switches": switches,
        "vrr_errors": vrr_errs,
        "zc_timeouts": zc_timeouts,
    }


def evaluate_v63_window_obs_klog(klog_text: str) -> dict[str, Any]:
    """Summarize v63 36-slot Adreno GPU windows and OBS-15/16/17 markers (backward-compatible with v61 logs)."""
    max_slot: int | None = None
    slot_events = 0
    widget_windows_mib: list[int] = []
    kind_daemon_clients: set[str] = set()
    all_clients_mib: dict[str, int] = {}

    for m in _RE_GPU_CLIENT_OPEN.finditer(klog_text):
        cname = m.group(1)
        slot = int(m.group(2))
        win_mib = int(m.group(3))
        slot_events += 1
        max_slot = slot if max_slot is None else max(max_slot, slot)
        all_clients_mib[cname] = max(all_clients_mib.get(cname, 0), win_mib)
        if "WidgetRenderer" in cname:
            widget_windows_mib.append(win_mib)
        if V63_KIND_DAEMON_MIN_SLOT <= slot <= V63_KIND_DAEMON_MAX_SLOT and win_mib == V63_KIND_DAEMON_MIB:
            kind_daemon_clients.add(cname)

    for m in _RE_GPU_CLIENT_CLOSED.finditer(klog_text):
        cname = m.group(1)
        slot = int(m.group(2))
        win_mib = int(m.group(4))
        slot_events += 1
        max_slot = slot if max_slot is None else max(max_slot, slot)
        all_clients_mib[cname] = max(all_clients_mib.get(cname, 0), win_mib)
        if "WidgetRenderer" in cname:
            widget_windows_mib.append(win_mib)
        if V63_KIND_DAEMON_MIN_SLOT <= slot <= V63_KIND_DAEMON_MAX_SLOT and win_mib == V63_KIND_DAEMON_MIB:
            kind_daemon_clients.add(cname)

    gpu_nospace_hits = len(_RE_GPU_NOSPACE.findall(klog_text))

    widget_128m_ok: bool | None = None
    widget_legacy_64m = False
    if widget_windows_mib:
        widget_128m_ok = max(widget_windows_mib) >= V63_WIDGET_RENDERER_MIN_MIB
        widget_legacy_64m = not widget_128m_ok

    if slot_events == 0:
        layout_profile = "unobserved"
    elif (
        (max_slot is not None and max_slot >= LEGACY_V61_GPU_SLOT_COUNT)
        or bool(kind_daemon_clients)
        or bool(widget_128m_ok)
    ):
        layout_profile = "v63_36slot"
    else:
        layout_profile = "legacy_26slot"

    # Advisory OBS-15 (rotation/sensor), OBS-16 (Control Center/orientation lock/media), OBS-17 (audio StartIO/bindfs)
    obs15_hits = len(
        re.findall(r"(?:ZIZHAN_HID_ACCEL|ZizhanSensor|OBS-15|\bwin_ori=-?\d+)", klog_text)
    )
    obs16_hits = len(
        re.findall(r"(?:ControlCenter|MediaRemoteUI|orientation.?lock|OBS-16)", klog_text, re.I)
    )
    obs17_startio_ok = len(re.findall(r"StartIO\s+result=0\b", klog_text))
    obs17_startio_err = len(re.findall(r"StartIO\s+result=(?!0\b)-?\d+", klog_text))
    obs17_bindfs_ok = bool(re.search(r"bindfs[^\r\n]*(?:ok=1|mounted|result=0)", klog_text, re.I))
    obs17_bindfs_fail = bool(re.search(r"bindfs[^\r\n]*(?:fail|errno=[1-9]|result=(?!0\b)-?\d+)", klog_text, re.I))

    advisory_warnings: list[str] = []
    if gpu_nospace_hits > 0:
        advisory_warnings.append(
            f"GPU 槽位耗尽告警（v63 预期 {V63_GPU_SLOT_COUNT} 槽位 / 0 拒绝）：捕获 {gpu_nospace_hits} 次 kIOReturnNoSpace/0xe00002d5"
        )
    if widget_legacy_64m:
        advisory_warnings.append(
            f"检测到旧版 WidgetRenderer 窗口 {max(widget_windows_mib)} MiB（v63 预期 >= {V63_WIDGET_RENDERER_MIN_MIB} MiB，兼容旧日志仅告警）"
        )

    # DU-176 Maps window (slot 3 / 384 MiB), reusing klog-doctor's extractor so the verdict vocabulary never drifts.
    du176 = DOCTOR._extract_gpu_window_slots(klog_text)

    return {
        "target_slot_count": V63_GPU_SLOT_COUNT,
        "legacy_slot_count": LEGACY_V61_GPU_SLOT_COUNT,
        "maps_window_mib": du176.get("maps_window_mib"),
        "maps_status": du176.get("maps_status"),
        "layout_profile": layout_profile,
        "slot_events": slot_events,
        "max_slot_seen": max_slot,
        "widget_renderer_windows_mib": sorted(set(widget_windows_mib)),
        "widget_renderer_128m_ok": widget_128m_ok,
        "kind_daemon_32m_clients": sorted(kind_daemon_clients),
        "gpu_nospace_hits": gpu_nospace_hits,
        "obs_annotations": {
            "OBS-15_rotation_hits": obs15_hits,
            "OBS-16_control_center_hits": obs16_hits,
            "OBS-17_startio_ok": obs17_startio_ok,
            "OBS-17_startio_err": obs17_startio_err,
            "OBS-17_bindfs_ok": obs17_bindfs_ok,
            "OBS-17_bindfs_fail": obs17_bindfs_fail,
        },
        "warnings": advisory_warnings,
    }


def _looks_like_signoff_path(raw_note: str) -> bool:
    s = raw_note.strip()
    if not s:
        return False
    if s.startswith(("/", "./", "../", "~")) or "/" in s or "\\" in s:
        return True
    return Path(s).suffix.lower() in (".md", ".txt", ".json", ".log")


def _validate_carbon_signoff_note(raw_note: str | None) -> tuple[dict[str, Any], list[str]]:
    """Validate explicit Carbon independent frame-by-frame visual signoff evidence (file path or structured ID)."""
    note = (raw_note or "").strip()
    if not note:
        return {"kind": "missing", "ref": "", "valid": False}, ["missing_carbon_signoff_note"]
    if "\n" in note or "\r" in note:
        return {"kind": "id", "ref": note.splitlines()[0][:64], "valid": False}, ["carbon_signoff_note_multiline"]
    if note.lower() in _INVALID_SIGNOFF_TOKENS:
        return {"kind": "id", "ref": note, "valid": False}, [f"carbon_signoff_note_placeholder:{note}"]

    if _looks_like_signoff_path(note):
        p = Path(note).expanduser()
        ref = p.name or note
        if not p.is_file():
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_file_not_found:{ref}"]
        try:
            size = p.stat().st_size
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError as exc:
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_unreadable:{ref}:{exc}"]
        if size <= 0 or not text:
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_empty_file:{ref}"]
        if re.search(r"\b(?:TODO|TBD|PENDING|UNVERIFIED)\b", text, re.I):
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_pending_or_todo:{ref}"]
        verdict_tokens = [
            tok.upper()
            for tok in re.findall(
                r"\b(DELIVERY_GATE_PASS|DELIVERY_GATE_FAIL|CARBON_VISUAL_PASS|CARBON_VISUAL_FAIL|MACHINE_FAIL|BLOCKED_BY_CARBON_DELIVERY_GATE)\b",
                text,
                re.I,
            )
        ]
        if verdict_tokens and verdict_tokens[-1] in (
            "DELIVERY_GATE_FAIL",
            "CARBON_VISUAL_FAIL",
            "MACHINE_FAIL",
            "BLOCKED_BY_CARBON_DELIVERY_GATE",
        ):
            return {"kind": "file", "ref": ref, "valid": False}, [
                f"carbon_signoff_note_negative_verdict:{verdict_tokens[-1]}"
            ]
        if not _POSITIVE_SIGNOFF_FILE_RE.search(text):
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_missing_pass_marker:{ref}"]
        if _NEGATIVE_SIGNOFF_FILE_RE.search(text) and not _STRONG_PASS_SIGNOFF_FILE_RE.search(text):
            return {"kind": "file", "ref": ref, "valid": False}, [f"carbon_signoff_note_negative_content:{ref}"]
        return {"kind": "file", "ref": ref, "valid": True, "bytes": size}, []

    # Structured signoff ID / thread reference (e.g. CARBON-GATE4-2026-12-18-PASS or mcp:launch:...)
    if len(note) < 6 or not any(ch.isalnum() for ch in note):
        return {"kind": "id", "ref": note, "valid": False}, [f"carbon_signoff_id_too_short:{note}"]
    if _NEGATIVE_SIGNOFF_ID_RE.search(note):
        return {"kind": "id", "ref": note, "valid": False}, [f"carbon_signoff_id_rejected_keyword:{note}"]
    return {"kind": "id", "ref": note, "valid": True}, []


def evaluate_delivery_gate_unlock(
    audit_path: Path | None,
    carbon_signoff_note: str | None,
    *,
    smoke_verdict: str = "GO",
) -> dict[str, Any]:
    """Hard Carbon Delivery Gate #4 unlock check: requires MACHINE_PASS + 0 blocking failures + explicit Carbon visual signoff."""
    reasons: list[str] = []
    audit_summary: dict[str, Any] = {
        "present": False,
        "schema": None,
        "machine_verdict": None,
        "blocking_failure_count": None,
        "carbon_visual_signoff_required": None,
        "visual_review_png_count": None,
        "waves_checked": [],
        "out_dir_ok": None,
    }

    if audit_path is None:
        reasons.append("missing_delivery_gate_audit")
    else:
        ap = Path(audit_path).expanduser()
        if not ap.is_file():
            reasons.append(f"delivery_gate_audit_not_found:{ap.name}")
        else:
            audit_summary["present"] = True
            try:
                raw_obj = json.loads(ap.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError) as exc:
                raw_obj = None
                reasons.append(f"delivery_gate_audit_invalid_json:{exc}")
            if raw_obj is not None and not isinstance(raw_obj, dict):
                reasons.append("delivery_gate_audit_not_object")
                raw_obj = None
            if isinstance(raw_obj, dict):
                schema = raw_obj.get("schema")
                mv = raw_obj.get("machine_verdict")
                bfs = raw_obj.get("blocking_failures")
                bf_cnt = raw_obj.get("blocking_failure_count")
                cv_req = raw_obj.get("carbon_visual_signoff_required")
                png_cnt = raw_obj.get("visual_review_png_count")
                png_list = raw_obj.get("visual_review_pngs")

                audit_summary["schema"] = schema
                audit_summary["machine_verdict"] = mv
                audit_summary["carbon_visual_signoff_required"] = cv_req

                if schema != DELIVERY_AUDIT_SCHEMA:
                    reasons.append(f"delivery_gate_audit_bad_schema:{schema}")
                if mv != "MACHINE_PASS":
                    reasons.append(f"delivery_gate_machine_verdict_not_pass:{mv}")
                if not isinstance(bfs, list):
                    reasons.append("delivery_gate_blocking_failures_missing_or_invalid")
                else:
                    audit_summary["blocking_failure_count"] = len(bfs)
                    if len(bfs) > 0:
                        reasons.append(f"delivery_gate_blocking_failures_nonempty:{len(bfs)}")
                if bf_cnt is not None:
                    if isinstance(bf_cnt, bool) or not isinstance(bf_cnt, int) or bf_cnt != 0:
                        reasons.append(f"delivery_gate_blocking_failure_count_nonzero:{bf_cnt}")
                if cv_req is not True:
                    reasons.append(f"delivery_gate_tampered_carbon_signoff_policy:{cv_req}")

                eff_png_cnt: int | None = None
                if isinstance(png_cnt, int) and not isinstance(png_cnt, bool):
                    eff_png_cnt = png_cnt
                elif isinstance(png_list, list):
                    eff_png_cnt = len(png_list)
                audit_summary["visual_review_png_count"] = eff_png_cnt
                if eff_png_cnt is not None and eff_png_cnt <= 0:
                    reasons.append(f"delivery_gate_visual_review_pngs_empty:{eff_png_cnt}")
                if isinstance(png_list, list) and eff_png_cnt is not None and len(png_list) != eff_png_cnt:
                    reasons.append(f"delivery_gate_visual_review_png_count_mismatch:{len(png_list)}!={eff_png_cnt}")

                waves = raw_obj.get("waves")
                if not isinstance(waves, dict):
                    reasons.append("delivery_gate_waves_missing")
                else:
                    for req_wave in ("wave1_obs15_16", "wave2_delivery"):
                        wobj = waves.get(req_wave)
                        if not isinstance(wobj, dict):
                            reasons.append(f"delivery_gate_missing_wave:{req_wave}")
                        else:
                            audit_summary["waves_checked"].append(req_wave)
                            w_bfs = wobj.get("blocking_failures")
                            if wobj.get("ok") is not True or (isinstance(w_bfs, list) and len(w_bfs) > 0):
                                reasons.append(f"delivery_gate_wave_failed:{req_wave}")
                    w3 = waves.get("wave3_cam")
                    if w3 is not None:
                        if not isinstance(w3, dict):
                            reasons.append("delivery_gate_invalid_wave:wave3_cam")
                        else:
                            audit_summary["waves_checked"].append("wave3_cam")
                            w3_bfs = w3.get("blocking_failures")
                            if w3.get("ok") is not True or (isinstance(w3_bfs, list) and len(w3_bfs) > 0):
                                reasons.append("delivery_gate_wave_failed:wave3_cam")

                out_rep = raw_obj.get("out_dir_audit")
                if out_rep is not None:
                    if not isinstance(out_rep, dict):
                        reasons.append("delivery_gate_invalid_out_dir_audit")
                    else:
                        out_bfs = out_rep.get("blocking_failures")
                        out_ok = out_rep.get("ok") is True and (not isinstance(out_bfs, list) or len(out_bfs) == 0)
                        audit_summary["out_dir_ok"] = out_ok
                        if not out_ok:
                            reasons.append("delivery_gate_out_dir_audit_failed")

    signoff_info, signoff_reasons = _validate_carbon_signoff_note(carbon_signoff_note)
    reasons.extend(signoff_reasons)

    if smoke_verdict != "GO":
        reasons.append(f"smoke_gate_not_go:{smoke_verdict}")

    unlocked = len(reasons) == 0
    return {
        "enforced": True,
        "unlock_verdict": "ATTENDED_UNLOCK_READY" if unlocked else "BLOCKED_BY_CARBON_DELIVERY_GATE",
        "unlocked": unlocked,
        "reasons": reasons,
        "audit_summary": audit_summary,
        "carbon_signoff": signoff_info,
    }


class SmokeHttpClient:
    """Thin HTTP client over `zizhan_debugd` (:8089) that returns errors instead of exiting."""

    def __init__(self, host: str, port: int, token: str, timeout: float = 10.0):
        if host.count(":") == 1 and not host.startswith("["):
            h_part, p_part = host.rsplit(":", 1)
            if p_part.isdigit():
                host = h_part
                port = int(p_part)
        self.host = host
        self.port = port
        disp_host = f"[{host}]" if (":" in host and not host.startswith("[")) else host
        self.base = f"http://{disp_host}:{port}"
        self.token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def set_host(self, host: str) -> None:
        self.host = host
        disp_host = f"[{host}]" if (":" in host and not host.startswith("[")) else host
        self.base = f"http://{disp_host}:{self.port}"

    def _parse_json_dict(self, raw: bytes, endpoint: str) -> dict[str, Any]:
        obj = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(obj, dict):
            raise ValueError(f"{endpoint} returned non-object JSON ({type(obj).__name__})")
        return obj

    def request(
        self,
        method: str,
        path: str,
        params: dict[str, object] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self.base + path
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        headers: dict[str, str] = {"Connection": "close"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read()
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, hdrs, raw
        except urllib.error.HTTPError as exc:
            exc.close()
            raise

    def get_status(self, timeout: float | None = None) -> dict[str, Any]:
        _, _, raw = self.request("GET", "/api/status", timeout=timeout)
        return self._parse_json_dict(raw, "/api/status")

    def keepalive(self, seconds: int = 360) -> None:
        self.request("POST", "/api/keepalive", {"seconds": seconds})

    def send_input(self, **params: object) -> dict[str, Any]:
        last_err: Exception | None = None
        for attempt in range(4):
            try:
                _, _, raw = self.request("POST", "/api/input", params)
                return self._parse_json_dict(raw, "/api/input")
            except urllib.error.HTTPError as exc:
                last_err = exc
                if exc.code == 409 and attempt < 3:
                    time.sleep(0.5)
                    continue
                raise
        raise last_err  # pragma: no cover

    def open_url(self, url: str) -> dict[str, Any]:
        _, _, raw = self.request("POST", "/api/open", {"target": url})
        return self._parse_json_dict(raw, "/api/open")

    def fold(self, state: str) -> dict[str, Any]:
        return self.send_input(op="fold", state=state)

    def sysctl_get(self, name: str) -> dict[str, Any]:
        _, _, raw = self.request("GET", "/api/sysctl", {"name": name})
        return self._parse_json_dict(raw, "/api/sysctl")

    def screenshot(self, panel: str = "inner", scale: int = 2) -> tuple[dict[str, str], bytes]:
        _, hdrs, raw = self.request(
            "GET",
            "/api/screenshot",
            {"panel": panel, "scale": scale, "format": "png"},
            timeout=max(self.timeout, 15.0),
        )
        return hdrs, raw

    def drain_klog(self, zone: int = 0, max_bytes: int = 4 * 1024 * 1024) -> bytes:
        chunks: list[bytes] = []
        since = 0
        total_read = 0
        for attempt in range(128):
            _, hdrs, raw = self.request(
                "GET",
                "/api/klog",
                {"since": since, "zone": zone, "max": 65536},
                timeout=max(self.timeout, 12.0),
            )
            if raw:
                chunks.append(raw)
                total_read += len(raw)
            next_seq = _safe_int(hdrs.get("x-zizhan-next-seq"), since + len(raw))
            total_seq = _safe_int(hdrs.get("x-zizhan-total-seq"), next_seq)
            # Handle 2 MiB console ring wrap: if since=0 returns 0 B while total_seq > 0,
            # jump directly to the live tail window instead of stopping with 0 B.
            if attempt == 0 and not raw and since == 0 and total_seq > 0:
                since = max(0, total_seq - min(max_bytes, 1500000))
                continue
            if next_seq <= since or next_seq >= total_seq or total_read >= max_bytes:
                break
            since = next_seq
        return b"".join(chunks)

    def reboot(self, target: str) -> None:
        self.request("POST", "/api/reboot", {"target": target})


def _decode_png_rows(raw: bytes) -> tuple[int, int, int, list[bytearray]]:
    """Decode an 8-bit RGB/RGBA PNG into unfiltered scanlines (pure stdlib)."""
    if not raw.startswith(PNG_MAGIC) or len(raw) < 33:
        return 0, 0, 0, []
    size = len(raw)
    pos = 8
    idat_parts: list[bytes] = []
    width = height = 0
    color_type = 2
    bit_depth = 8
    while pos + 12 <= size:
        clen, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        cdata_start = pos + 8
        cdata_end = cdata_start + clen
        if cdata_end + 4 > size:
            break
        if ctype == b"IHDR" and clen >= 13:
            width, height, bit_depth, color_type = struct.unpack(">IIBB", raw[cdata_start : cdata_start + 10])
        elif ctype == b"IDAT":
            idat_parts.append(raw[cdata_start:cdata_end])
        elif ctype == b"IEND":
            break
        pos = cdata_end + 4
    if width <= 0 or height <= 0 or bit_depth != 8 or color_type not in (2, 6) or not idat_parts:
        return width, height, 0, []
    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    try:
        decomp = zlib.decompress(b"".join(idat_parts))
    except zlib.error:
        return width, height, 0, []
    if len(decomp) < height * (stride + 1):
        return width, height, 0, []
    rows: list[bytearray] = []
    prev_row = bytearray(stride)
    for y in range(height):
        r_off = y * (stride + 1)
        ftype = decomp[r_off]
        cur = bytearray(decomp[r_off + 1 : r_off + 1 + stride])
        if ftype == 1:
            for i in range(bpp, stride):
                cur[i] = (cur[i] + cur[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (cur[i] + prev_row[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (cur[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev_row[i]
                c = prev_row[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (cur[i] + pr) & 0xFF
        rows.append(cur)
        prev_row = cur
    return width, height, bpp, rows


def analyze_png_region(
    raw: bytes,
    roi: tuple[float, float, float, float] | None = None,
) -> dict[str, Any]:
    """Compute luma, RGB balance, chroma saturation, sharpness, and dark-band rows in a PNG ROI."""
    width, height, bpp, rows = _decode_png_rows(raw)
    if width <= 0 or height <= 0 or bpp == 0 or not rows:
        return {
            "ok": False,
            "width": width,
            "height": height,
            "mean_luma": 0.0,
            "mean_r": 0.0,
            "mean_g": 0.0,
            "mean_b": 0.0,
            "mean_chroma": 0.0,
            "sharpness": 0.0,
            "dark_band_rows": 0,
            "nonblack": False,
        }
    rx0, ry0, rx1, ry1 = roi if roi is not None else (0.0, 0.0, 1.0, 1.0)
    x0 = max(0, min(width - 1, int(width * rx0)))
    x1 = max(x0 + 1, min(width, int(width * rx1)))
    y0 = max(0, min(height - 1, int(height * ry0)))
    y1 = max(y0 + 1, min(height, int(height * ry1)))
    step_y = max(1, (y1 - y0) // 96)
    step_x = max(1, (x1 - x0) // 96)
    r_sum = g_sum = b_sum = l_sum = c_sum = non_zero = cnt = 0
    grad_sum = grad_cnt = 0
    dark_bands = 0
    for y in range(y0, y1, step_y):
        cur = rows[y]
        prev = rows[y - 1] if y > y0 else None
        row_l_sum = 0
        row_cnt = 0
        prev_l = -1
        for x in range(x0, x1, step_x):
            idx = x * bpp
            r, g, b = cur[idx], cur[idx + 1], cur[idx + 2]
            luma = (r * 3 + g * 6 + b) // 10
            chroma = max(r, g, b) - min(r, g, b)
            r_sum += r
            g_sum += g
            b_sum += b
            l_sum += luma
            c_sum += chroma
            row_l_sum += luma
            row_cnt += 1
            cnt += 1
            if luma >= 8:
                non_zero += 1
            if prev_l >= 0:
                grad_sum += abs(luma - prev_l)
                grad_cnt += 1
            if prev is not None:
                pr, pg, pb = prev[idx], prev[idx + 1], prev[idx + 2]
                pluma = (pr * 3 + pg * 6 + pb) // 10
                grad_sum += abs(luma - pluma)
                grad_cnt += 1
            prev_l = luma
        if row_cnt > 0 and (row_l_sum / row_cnt) < 3.5:
            dark_bands += 1
    if cnt == 0:
        return {
            "ok": False,
            "width": width,
            "height": height,
            "mean_luma": 0.0,
            "mean_r": 0.0,
            "mean_g": 0.0,
            "mean_b": 0.0,
            "mean_chroma": 0.0,
            "sharpness": 0.0,
            "dark_band_rows": 0,
            "nonblack": False,
        }
    mean_luma = round(l_sum / cnt, 1)
    nonblack = (non_zero >= max(1, cnt // 40)) and (mean_luma >= 2.0)
    return {
        "ok": True,
        "width": width,
        "height": height,
        "mean_luma": mean_luma,
        "mean_r": round(r_sum / cnt, 1),
        "mean_g": round(g_sum / cnt, 1),
        "mean_b": round(b_sum / cnt, 1),
        "mean_chroma": round(c_sum / cnt, 1),
        "sharpness": round(grad_sum / max(1, grad_cnt), 2),
        "dark_band_rows": dark_bands if nonblack else 0,
        "nonblack": nonblack,
    }


def validate_png_screenshot(raw: bytes) -> dict[str, Any]:
    """Check that a captured PNG is non-empty, structurally valid, and not pure black."""
    valid_magic = raw.startswith(PNG_MAGIC)
    size = len(raw)
    digest = hashlib.sha256(raw).hexdigest() if raw else ""
    info = analyze_png_region(raw) if (valid_magic and size >= 33) else {
        "ok": False,
        "width": 0,
        "height": 0,
        "nonblack": False,
        "mean_luma": 0.0,
        "mean_chroma": 0.0,
        "sharpness": 0.0,
        "dark_band_rows": 0,
    }
    ok = valid_magic and size >= 64 and bool(info.get("ok"))
    return {
        "ok": ok,
        "bytes": size,
        "valid_png_magic": valid_magic,
        "width": info["width"],
        "height": info["height"],
        "nonblack": info["nonblack"],
        "mean_luma": info["mean_luma"],
        "mean_chroma": info["mean_chroma"],
        "sharpness": info["sharpness"],
        "dark_band_rows": info["dark_band_rows"],
        "sha256": digest[:16],
    }


def _detect_local_ip_for(peer_host: str, peer_port: int) -> str:
    """Resolve the local IP used to reach peer_host without hardcoding LAN addresses."""
    if peer_host in ("127.0.0.1", "localhost", "::1"):
        return "127.0.0.1"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((peer_host, peer_port or 8089))
        return str(s.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class LocalVideoTestServer:
    """Ephemeral LAN HTTP server hosting a 1080p H.264+AAC + danmaku + Wi-Fi 4MiB bench page."""

    def __init__(self, bind_host: str, advertise_host: str, duration_s: int = 20) -> None:
        self.bind_host = bind_host
        self.advertise_host = advertise_host
        self.duration_s = max(8, min(duration_s, 120))
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._srv: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0
        self.mp4_bytes = b""
        self.bench_bytes = bytes((i * 37) & 0xFF for i in range(4096)) * 1024  # 4 MiB payload
        self.hits: dict[str, int] = {"html": 0, "mp4": 0, "bench": 0, "beacon": 0}
        self.wifi_bench: dict[str, float] = {}
        self.video_beacons: list[dict[str, Any]] = []

    def start(self) -> str:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="zizhan-safari-vid-")
        mp4_path = Path(self._tmpdir.name) / "test1080p.mp4"
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-f", "lavfi", "-i", f"testsrc2=size=1920x1080:rate=30:duration={self.duration_s}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={self.duration_s}",
                    "-c:v", "libx264", "-profile:v", "high", "-level", "4.0", "-pix_fmt", "yuv420p",
                    "-preset", "ultrafast", "-g", "30",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    str(mp4_path),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            self.mp4_bytes = mp4_path.read_bytes()
        else:
            # Minimal placeholder when ffmpeg is absent (host unit tests only).
            self.mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

        html_doc = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Zizhan Safari 1080p + Danmaku + Wi-Fi Bench</title>"
            "<style>body{margin:0;background:#102030;color:#eef;font-family:-apple-system,sans-serif;padding:16px}"
            ".stage{position:relative;width:100%;max-width:960px;overflow:hidden;border-radius:12px;background:#000}"
            "video{display:block;width:100%;background:#000}"
            ".danmaku{position:absolute;top:14%;left:0;right:0;pointer-events:none;font-size:28px;font-weight:700;"
            "color:#fff;text-shadow:0 2px 6px #000;white-space:nowrap;animation:dm 6s linear infinite}"
            "@keyframes dm{0%{transform:translateX(100%)}100%{transform:translateX(-100%)}}"
            "#stat{margin:10px 0;font-family:monospace;font-size:15px;color:#8ef}"
            ".card{margin:16px 0;padding:18px;border-radius:12px;background:linear-gradient(135deg,#1d4ed8,#0f766e);font-size:20px}</style>"
            "</head><body><h2>Zizhan Safari 1080p+AAC + Danmaku Soak</h2>"
            "<div id='stat'>bench=running</div>"
            "<div class='stage'><video id='v' autoplay muted playsinline controls loop preload='auto'>"
            "<source src='/test1080p.mp4' type='video/mp4'></video>"
            "<div class='danmaku'>弹幕合成测试 · MIX Fold 2 WebKit 1080p Overlay Check</div></div>"
            "<script>"
            "const v=document.getElementById('v'), st=document.getElementById('stat');"
            "function ping(q){fetch('/beacon?'+q,{cache:'no-store'}).catch(()=>{});}"
            "(async()=>{try{const t0=performance.now();const r=await fetch('/bench-4m.bin',{cache:'no-store'});"
            "const b=await r.arrayBuffer();const ms=Math.max(1,performance.now()-t0);"
            "const mbps=(b.byteLength*8)/(ms*1000);st.textContent='wifi='+mbps.toFixed(2)+'Mbps ('+ms.toFixed(0)+'ms)';"
            "ping('kind=wifi&bytes='+b.byteLength+'&ms='+ms.toFixed(1)+'&mbps='+mbps.toFixed(2));}catch(e){"
            "ping('kind=wifi&err='+encodeURIComponent(String(e)));}})();"
            "function reportVid(){const q=v.getVideoPlaybackQuality?v.getVideoPlaybackQuality():null;"
            "const dec=q?(q.totalVideoFrames||0):0;"
            "const err=v.error?('code_'+v.error.code):'';"
            "ping('kind=video&t='+v.currentTime.toFixed(2)+'&w='+(v.videoWidth||0)+'&h='+(v.videoHeight||0)"
            "+'&rs='+(v.readyState||0)+'&dec='+dec+'&paused='+(v.paused?1:0)+'&err='+encodeURIComponent(err));}"
            "setInterval(reportVid,1200);setTimeout(reportVid,600);"
            "document.addEventListener('touchstart',()=>{v.muted=false;v.play().catch(()=>{});});"
            "document.addEventListener('click',()=>{v.muted=false;v.play().catch(()=>{});});"
            "setTimeout(()=>{v.play().catch(()=>{});},250);"
            "</script>"
            + "".join(f"<div class='card'>Scroll soak card #{i} — GPU / WebKit / Audio liveness</div>" for i in range(1, 25))
            + "</body></html>"
        ).encode("utf-8")

        mp4_data = self.mp4_bytes
        bench_data = self.bench_bytes
        hits = self.hits
        wifi_bench = self.wifi_bench
        video_beacons = self.video_beacons

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                if path in ("/", "/video.html"):
                    hits["html"] += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_doc)))
                    self.end_headers()
                    self.wfile.write(html_doc)
                    return
                if path == "/bench-4m.bin":
                    hits["bench"] += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(bench_data)))
                    self.end_headers()
                    try:
                        self.wfile.write(bench_data)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return
                if path == "/beacon":
                    hits["beacon"] += 1
                    qs = urllib.parse.parse_qs(parsed.query)
                    kind = (qs.get("kind") or [""])[0]
                    if kind == "wifi":
                        try:
                            b_val = float((qs.get("bytes") or ["0"])[0])
                            ms_val = float((qs.get("ms") or ["0"])[0])
                            mbps_val = float((qs.get("mbps") or ["0"])[0])
                            if math.isfinite(b_val) and math.isfinite(ms_val) and math.isfinite(mbps_val):
                                wifi_bench["bytes"] = b_val
                                wifi_bench["ms"] = ms_val
                                wifi_bench["mbps"] = mbps_val
                        except ValueError:
                            pass
                    elif kind == "video":
                        try:
                            t_val = float((qs.get("t") or ["0"])[0])
                            if math.isfinite(t_val):
                                video_beacons.append(
                                    {
                                        "t": t_val,
                                        "w": int((qs.get("w") or ["0"])[0]),
                                        "h": int((qs.get("h") or ["0"])[0]),
                                        "rs": int((qs.get("rs") or ["0"])[0]),
                                        "dec": int((qs.get("dec") or ["0"])[0]),
                                        "paused": int((qs.get("paused") or ["0"])[0]),
                                        "err": (qs.get("err") or [""])[0],
                                    }
                                )
                        except ValueError:
                            pass
                    self.send_response(204)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                if path == "/test1080p.mp4":
                    hits["mp4"] += 1
                    total = len(mp4_data)
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes=") and total > 0:
                        spec = rng[6:].split(",", 1)[0].strip()
                        a_s, sep, b_s = spec.partition("-")
                        range_valid = False
                        start = 0
                        end = total - 1
                        if sep:
                            try:
                                if not a_s and b_s:
                                    suffix = int(b_s)
                                    if suffix > 0:
                                        start = max(0, total - suffix)
                                        end = total - 1
                                        range_valid = True
                                elif a_s:
                                    start = int(a_s)
                                    end = int(b_s) if b_s else (total - 1)
                                    end = min(end, total - 1)
                                    range_valid = (0 <= start <= end < total)
                            except ValueError:
                                range_valid = False
                        if not range_valid:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{total}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        chunk = mp4_data[start : end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", "video/mp4")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            pass
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(total))
                    self.end_headers()
                    try:
                        self.wfile.write(mp4_data)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return
                self.send_response(404)
                self.end_headers()

        self._srv = ThreadingHTTPServer((self.bind_host, 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()
        return f"http://{self.advertise_host}:{self.port}/video.html"

    def stop(self) -> None:
        if self._srv is not None:
            try:
                self._srv.shutdown()
                self._srv.server_close()
            except Exception:
                pass
            self._srv = None
        if self._tmpdir is not None:
            self._tmpdir.cleanup()
            self._tmpdir = None


def evaluate_klog_gate(
    klog_bytes: bytes,
    *,
    label: str = "klog",
    dsc_dir: Path | None = None,
    dsc_file: Path | None = None,
    kernel_path: Path | None = None,
    allow_jetsam_proc: str | None = None,
    allow_daemon_crash: str | None = None,
    fail_on_wifi_warn: bool = False,
    strict_compositor_stall: bool = False,
) -> dict[str, Any]:
    """Run unified klog-doctor + crash-triage gate on a klog byte buffer.

    `strict_compositor_stall=True` upgrades a Phase 98G backboardd compositor stall from a warning to a BLOCK blocker.
    """
    doctor_doc = DOCTOR.analyze_klog(
        klog_bytes,
        label=label,
        allow_jetsam_proc=allow_jetsam_proc,
        allow_daemon_crash=allow_daemon_crash,
        strict_compositor_stall=strict_compositor_stall,
    )
    klog_text = _extract_current_boot_console(klog_bytes)
    raw_crashes = TRIAGE.parse_log_crashes(klog_text, source_name=label)
    if allow_jetsam_proc or allow_daemon_crash:
        jetsam_re = re.compile(allow_jetsam_proc, re.I) if allow_jetsam_proc else None
        daemon_re = re.compile(allow_daemon_crash, re.I) if allow_daemon_crash else None
        filtered_crashes = []
        for rec in raw_crashes:
            sk = rec.get("source_kind")
            proc_name = str(rec.get("process") or "")
            bundle_id = str(rec.get("bundle_id") or "")
            if jetsam_re is not None and sk == "klog_jetsam" and (
                jetsam_re.search(proc_name) or (bundle_id and jetsam_re.search(bundle_id))
            ):
                continue
            if daemon_re is not None and sk == "launchd_daemon_crash" and (
                daemon_re.search(proc_name) or (bundle_id and daemon_re.search(bundle_id))
            ):
                continue
            filtered_crashes.append(rec)
        raw_crashes = filtered_crashes
    sym = TRIAGE.AdaptiveSymbolizer(
        dsc_dir=dsc_dir,
        dsc_file=dsc_file,
        kernel_path=kernel_path,
    )
    triage_doc = TRIAGE.triage_records(raw_crashes, sym)

    blockers: list[str] = []
    compositor_stall = dict(doctor_doc.get("compositor_stall") or {})
    stall_blocks = bool(strict_compositor_stall and compositor_stall.get("detected"))
    if doctor_doc.get("overall_verdict") != "PASS":
        cats = doctor_doc.get("redlines", {}).get("categories", {})
        hit_cats = [f"{k}={v['count']}" for k, v in cats.items() if v.get("count", 0) > 0]
        stall_is_only_reason = (
            stall_blocks
            and not hit_cats
            and (doctor_doc.get("sleep") or {}).get("cpu_off_fail", 0) == 0
            and not (doctor_doc.get("audio_hal") or {}).get("gate_failed")
            and not doctor_doc.get("error")
        )
        if hit_cats:
            blockers.append("klog-doctor 红线命中：" + ", ".join(hit_cats))
        elif not stall_is_only_reason:
            blockers.append(f"klog-doctor 判定 FAIL（{doctor_doc.get('error', 'sleep/redline')}）")
    if stall_blocks:
        blockers.append(
            f"合成器停摆严格门禁拦截（--strict-compositor-stall）：backboardd 连续 "
            f"{compositor_stall.get('max_streak_frames')} 帧全部走 `mode 2 saved`、零新合成提交"
            f"（frames {compositor_stall.get('start_frame')}..{compositor_stall.get('end_frame')}），屏幕将卡死在最后一帧"
        )

    all_crashes = triage_doc.get("crashes") or []
    blocking_crashes = [c for c in all_crashes if not _is_non_blocking_telemetry_crash(c)]
    telemetry_bg_crash_count = len(all_crashes) - len(blocking_crashes)
    triage_doc["blocking_crash_count"] = len(blocking_crashes)
    triage_doc["telemetry_bg_crash_count"] = telemetry_bg_crash_count
    if blocking_crashes:
        procs = sorted({f"{c['process']}[{c['pid']}]" for c in blocking_crashes})
        blockers.append(
            f"crash-triage 捕获 {len(blocking_crashes)} 条崩溃：{', '.join(procs[:6])}"
        )

    wifi_warnings = [w for w in (doctor_doc.get("warnings") or []) if "Wi-Fi DHCP" in w]
    if fail_on_wifi_warn and wifi_warnings:
        blockers.append("严格 Wi-Fi 门禁拦截：" + "; ".join(wifi_warnings))

    v63_summary = evaluate_v63_window_obs_klog(klog_text)
    all_warnings = list(doctor_doc.get("warnings") or [])
    for w in v63_summary.get("warnings") or []:
        if w not in all_warnings:
            all_warnings.append(w)

    safari_sync_guard = TELEMETRY_SNAP._derive_safari_sync_guard_summary(klog_text)

    return {
        "gate_verdict": "GO" if not blockers else "BLOCK",
        "blockers": blockers,
        "warnings": all_warnings,
        "doctor": doctor_doc,
        "triage": triage_doc,
        "v63_window_obs": v63_summary,
        "strict_compositor_stall": bool(strict_compositor_stall),
        "compositor_stall": compositor_stall,
        "gpu_window_slots": dict(doctor_doc.get("gpu_window_slots") or {}),
        "safari_sync_guard": safari_sync_guard,
    }


def _poll_until(
    fn: Any,
    timeout_s: float,
    interval_s: float,
) -> Any:
    deadline = time.monotonic() + max(0.0, timeout_s)
    last_exc: Exception | None = None
    while True:
        try:
            res = fn()
            if res is not None:
                return res
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            last_exc = exc
        if time.monotonic() >= deadline:
            if last_exc is not None:
                raise last_exc
            return None
        time.sleep(interval_s)


def _scan_lan_debugd(
    prefix: str,
    port: int,
    token: str,
    *,
    hint_octet: int | None = None,
    full_subnet: bool = True,
) -> str | None:
    """Scan LAN IPs for a live zizhan_debugd instance matching our bearer token."""
    import concurrent.futures

    def _probe(ip: str) -> str | None:
        try:
            with socket.create_connection((ip, port), timeout=1.2):
                pass
        except OSError:
            return None
        try:
            c = SmokeHttpClient(host=ip, port=port, token=token)
            st = c.get_status(timeout=2.0)
            if isinstance(st, dict) and "uptime_ms" in st:
                return ip
        except Exception:
            return None
        return None

    if hint_octet is not None and not full_subnet:
        lo = max(1, hint_octet - 8)
        hi = min(254, hint_octet + 24)
        ips = [f"{prefix}.{i}" for i in range(lo, hi + 1)]
    else:
        ips = [f"{prefix}.{i}" for i in range(1, 255)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        for res in ex.map(_probe, ips):
            if res:
                return res
    return None


def run_live_smoke(
    client: SmokeHttpClient,
    *,
    label: str = "pre-attended-smoke",
    out_dir: Path | None = None,
    boot_timeout_s: float = 90.0,
    sleep_mode: str = "auto-wake",
    sleep_seconds: float = 15.0,
    sleep_cycles: int = 1,
    wake_timeout_s: float = 45.0,
    poll_interval_s: float = 1.0,
    settle_s: float = 1.5,
    open_url: str = "",
    race_wake_cycles: int = 0,
    race_wait_s: float = 5.5,
    cc_stress_cycles: int = 1,
    safari_video_soak_s: float = 0.0,
    compat_audio_soak: bool = False,
    compat_camera_soak: bool = False,
    outer_fold_soak: bool = False,
    app_smoke: str = "",
    app_smoke_list: str = "",
    ipa_dir: Path | None = None,
    safari_cold_stress: int = 0,
    verify_daily02: bool = False,
    verify_vrr: bool = False,
    allow_attended: bool = False,
    reboot_target: str = "none",
    dsc_dir: Path | None = None,
    dsc_file: Path | None = None,
    kernel_path: Path | None = None,
    allow_jetsam_proc: str | None = None,
    allow_daemon_crash: str | None = None,
    fail_on_wifi_warn: bool = False,
    strict_compositor_stall: bool = False,
) -> dict[str, Any]:
    """Execute the full unattended pre-attended interactive soak against `zizhan_debugd`."""
    steps: list[dict[str, Any]] = []
    blockers: list[str] = []

    def rec_step(name: str, ok: bool, detail: str, **extra: Any) -> None:
        item = {"step": name, "status": "PASS" if ok else "FAIL", "detail": detail}
        item.update(extra)
        steps.append(item)
        if not ok:
            blockers.append(f"{name}: {detail}")

    safe_label = _sanitize_label(label)
    # 1. Boot readiness + silence invariant + baseline snapshot
    st0: dict[str, Any] | None = None
    last_boot_exc: Exception | None = None
    boot_deadline = time.monotonic() + max(0.0, boot_timeout_s)
    last_scan_t = 0.0
    scan_count = 0
    is_lan_v4 = bool(
        isinstance(getattr(client, "host", None), str)
        and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", client.host)
        and not client.host.startswith("127.")
    )
    lan_prefix = ".".join(client.host.split(".")[:3]) if is_lan_v4 else ""
    hint_octet = int(client.host.split(".")[3]) if is_lan_v4 else None
    while True:
        try:
            st0 = client.get_status(timeout=2.5 if is_lan_v4 else 3.5)
            if st0 is not None:
                break
        except Exception as exc:
            last_boot_exc = exc
        now = time.monotonic()
        if now >= boot_deadline:
            break
        if is_lan_v4 and (now - last_scan_t) >= 1.5:
            last_scan_t = now
            scan_count += 1
            found = _scan_lan_debugd(
                lan_prefix,
                client.port,
                client.token,
                hint_octet=hint_octet,
                full_subnet=(scan_count % 4 == 0),
            )
            if found:
                if hasattr(client, "set_host"):
                    client.set_host(found)
                else:
                    client.host = found
                hint_octet = int(found.split(".")[3])
                try:
                    cache_file = DEFAULT_SRC / "work/.zizhan-dbg-host"
                    if cache_file.parent.is_dir():
                        _write_text_atomic(cache_file, found + "\n")
                except OSError:
                    pass
                try:
                    st0 = client.get_status(timeout=3.5)
                    if st0 is not None:
                        break
                except Exception as exc:
                    last_boot_exc = exc
        if poll_interval_s > 0:
            time.sleep(min(poll_interval_s, max(0.0, boot_deadline - time.monotonic())))

    if st0 is None:
        detail = f"debugd 不可达：{last_boot_exc}" if last_boot_exc else f"{boot_timeout_s:.0f}s 内未获取到 /api/status"
        rec_step("boot_ready", False, detail)
        return _assemble_report(label, "live", steps, blockers, None, None)

    try:
        client.keepalive(360)
    except Exception:
        pass

    user_present = _safe_int(st0.get("user_present"), 0, allow_bool=True)
    non_silent_tokens: list[str] = []
    if not allow_attended and hasattr(client, "sysctl_get"):
        bootargs_val = ""
        for oid in ("kern.zizhan_bootargs", "kern.bootargs"):
            try:
                sc_obj = client.sysctl_get(oid)
                if isinstance(sc_obj, dict) and isinstance(sc_obj.get("value"), str) and sc_obj["value"].strip():
                    bootargs_val = sc_obj["value"]
                    break
            except Exception:
                continue
        if bootargs_val:
            for tok in bootargs_val.split():
                if "=" not in tok:
                    continue
                k_tok, v_tok = tok.split("=", 1)
                is_bad = (
                    (k_tok in ("zizhan_audio_attended", "zizhan_user_present", "zizhan_tone_x") and v_tok != "0")
                    or (k_tok in ("zizhan_pulse_dry", "zizhan_haptics_dry") and v_tok == "0")
                )
                if is_bad and tok not in non_silent_tokens:
                    non_silent_tokens.append(tok)
    silence_ok = allow_attended or (user_present == 0 and not non_silent_tokens)
    if not silence_ok:
        extra_msg = f" bootargs={','.join(non_silent_tokens)}" if non_silent_tokens else ""
        rec_step(
            "silence_invariant",
            False,
            f"检测到非静音配置 user_present={user_present}{extra_msg}，无人准入轮必须保持静音（或显式传 --allow-attended）",
        )
    else:
        rec_step("silence_invariant", True, f"user_present={user_present}")

    sb_execs_start = _safe_int(st0.get("hot_ui_sb_execs"), 0)
    zc_start = _safe_int(st0.get("zc_flipped_tag"), 0)
    rec_step(
        "boot_ready",
        True,
        f"uptime={_safe_int(st0.get('uptime_ms'), 0) // 1000}s inner_pwr={st0.get('inner_display_pwr')} zc={zc_start} sb_execs={sb_execs_start}",
        uptime_ms=st0.get("uptime_ms"),
        zc_flipped_tag=zc_start,
        hot_ui_sb_execs=sb_execs_start,
    )

    try:
        _, raw_shot0 = client.screenshot("inner", scale=2)
        sh0 = validate_png_screenshot(raw_shot0)
        if out_dir is not None:
            _write_bytes_atomic(out_dir / f"{safe_label}-baseline.png", raw_shot0)
        rec_step(
            "baseline_screenshot",
            sh0["ok"] and sh0["nonblack"],
            f"{sh0['bytes']} B png={sh0['valid_png_magic']} nonblack={sh0['nonblack']} luma={sh0['mean_luma']}",
            bytes=sh0["bytes"],
            valid_png_magic=sh0["valid_png_magic"],
            nonblack=sh0["nonblack"],
            sha256=sh0["sha256"],
        )
    except Exception as exc:
        rec_step("baseline_screenshot", False, f"基线截屏失败：{exc}")

    # 2. Deep-sleep / display-off -> wake cycle(s)
    for cyc in range(1, max(0, sleep_cycles) + 1):
        step_prefix = f"sleep_wake_{cyc}"
        try:
            client.send_input(op="key", name="power", ms=80)
        except Exception as exc:
            rec_step(step_prefix, False, f"发送电源键熄屏失败：{exc}")
            break

        # Wait briefly for inner_display_pwr == 0 (or connection drop if entering deep sleep)
        disp_off_seen = False
        off_deadline = time.monotonic() + 8.0
        while time.monotonic() < off_deadline:
            try:
                st_off = client.get_status(timeout=2.5)
                if int(st_off.get("inner_display_pwr", 1)) == 0:
                    disp_off_seen = True
                    break
            except Exception:
                disp_off_seen = True
                break
            time.sleep(min(poll_interval_s, 0.5))

        if sleep_seconds > 0:
            time.sleep(sleep_seconds)

        if sleep_mode == "display-toggle":
            try:
                client.send_input(op="key", name="power", ms=80)
            except Exception as exc:
                rec_step(step_prefix, False, f"发送电源键亮屏失败：{exc}")
                break

        # Wait for debugd to come back online after wake
        try:
            st_woke = _poll_until(lambda: client.get_status(timeout=4.0), wake_timeout_s, poll_interval_s)
        except Exception as exc:
            rec_step(step_prefix, False, f"唤醒后 {wake_timeout_s:.0f}s 内 debugd 未恢复：{exc}")
            break

        if st_woke is None:
            rec_step(step_prefix, False, f"唤醒后 {wake_timeout_s:.0f}s 内未恢复连接")
            break

        # In auto-wake mode the SoC may wake with display still dark; send short power key to light panel
        if _safe_int(st_woke.get("inner_display_pwr"), 0) == 0:
            try:
                client.send_input(op="key", name="power", ms=80)
                time.sleep(min(settle_s, 1.0))
                st_woke = client.get_status(timeout=5.0)
            except Exception as exc:
                rec_step(step_prefix, False, f"唤醒后亮屏失败：{exc}")
                break

        woke_pwr = _safe_int(st_woke.get("inner_display_pwr"), 0)
        rec_step(
            step_prefix,
            disp_off_seen and woke_pwr == 1,
            f"mode={sleep_mode} disp_off={disp_off_seen} woke_inner_pwr={woke_pwr} zc={st_woke.get('zc_flipped_tag')}",
            zc_flipped_tag=st_woke.get("zc_flipped_tag"),
        )

    # 2b. Lock/Wake PMRD race window soak (power off -> wait inside WILL_SLEEP -> power wake -> unlock)
    for rcyc in range(1, max(0, race_wake_cycles) + 1):
        rname = f"race_wake_{rcyc}"
        try:
            client.keepalive(600)
        except Exception:
            pass
        try:
            st_before = client.get_status(timeout=5.0)
            if int(st_before.get("inner_display_pwr", 0) or 0) == 0:
                client.send_input(op="key", name="power", ms=80)
                if settle_s > 0:
                    time.sleep(min(settle_s, 1.0))
                st_before = client.get_status(timeout=5.0)
            zc_before = int(st_before.get("zc_flipped_tag", 0) or 0)
            client.send_input(op="key", name="power", ms=80)
            # Wait for display off
            off_ok = False
            t0 = time.monotonic()
            while time.monotonic() - t0 < 5.0:
                try:
                    st_chk = client.get_status(timeout=2.0)
                    if int(st_chk.get("inner_display_pwr", 1)) == 0:
                        off_ok = True
                        break
                except Exception:
                    off_ok = True
                    break
                time.sleep(min(poll_interval_s, 0.35))
            wait_cur = race_wait_s
            if race_wait_s >= 1.0 and race_wake_cycles >= 2:
                wait_cur = max(0.5, race_wait_s + (rcyc - 2) * 0.25)
            if wait_cur > 0:
                time.sleep(wait_cur)
            fast_sleep = False
            try:
                client.send_input(op="key", name="power", ms=80)
            except Exception:
                # Fast deep-sleep entry may have paused Wi-Fi just before HTTP arrived;
                # let auto-wake resume the SoC cleanly.
                fast_sleep = True
            if settle_s > 0:
                time.sleep(min(settle_s, 1.0))
            st_after = _poll_until(lambda: client.get_status(timeout=4.0), wake_timeout_s, poll_interval_s)
            if st_after is None:
                rec_step(rname, False, f"竞态唤醒后 {wake_timeout_s:.0f}s 内未恢复")
                break
            if int(st_after.get("inner_display_pwr", 0)) == 0:
                client.send_input(op="key", name="power", ms=80)
                if settle_s > 0:
                    time.sleep(min(settle_s, 0.8))
                st_after = client.get_status(timeout=5.0)
            try:
                client.open_url("unlock")
            except Exception:
                pass
            client.send_input(op="swipe", panel="inner", x0=1080, y0=1900, x1=1080, y1=820, ms=240, steps=14)
            if settle_s > 0:
                time.sleep(max(settle_s, 1.8))
            st_live = client.get_status(timeout=5.0)
            zc_after = int(st_live.get("zc_flipped_tag", 0) or 0)
            pwr_after = int(st_live.get("inner_display_pwr", 0) or 0)
            sb_after = int(st_live.get("hot_ui_sb_execs", 0) or 0)
            _, rshot = client.screenshot("inner", scale=2)
            rsh = validate_png_screenshot(rshot)
            if settle_s > 0 and (not rsh["nonblack"]):
                time.sleep(1.5)
                st_live = client.get_status(timeout=5.0)
                zc_after = int(st_live.get("zc_flipped_tag", 0) or 0)
                pwr_after = int(st_live.get("inner_display_pwr", 0) or 0)
                sb_after = int(st_live.get("hot_ui_sb_execs", 0) or 0)
                _, rshot = client.screenshot("inner", scale=2)
                rsh = validate_png_screenshot(rshot)
            if out_dir is not None:
                _write_bytes_atomic(out_dir / f"{safe_label}-race-wake-{rcyc}.png", rshot)
            ok = off_ok and pwr_after == 1 and zc_after > zc_before and sb_after == sb_execs_start and rsh["ok"] and rsh["nonblack"]
            rec_step(
                rname,
                ok,
                f"wait={wait_cur:.2f}s fast_sleep={fast_sleep} off={off_ok} pwr={pwr_after} zc={zc_before}->{zc_after} sb={sb_after} nonblack={rsh['nonblack']} luma={rsh['mean_luma']}",
                zc_delta=zc_after - zc_before,
                nonblack=rsh["nonblack"],
            )
        except Exception as exc:
            rec_step(rname, False, f"锁屏唤醒竞态第 {rcyc} 轮异常：{exc}")
            break

    # 3. Post-wake interactive sequence: unlock -> Control Center -> brightness slider commit -> dismiss (x cc_stress_cycles)
    st_pre_interact: dict[str, Any] = {}
    try:
        st_pre_interact = client.get_status(timeout=5.0)
    except Exception:
        pass
    zc_pre_interact = _safe_int(st_pre_interact.get("zc_flipped_tag"), zc_start)

    interact_ok = True
    interact_err = ""
    try:
        client.open_url("unlock")
        if settle_s > 0:
            time.sleep(min(settle_s, 0.5))
        client.send_input(op="swipe", panel="inner", x0=1080, y0=1900, x1=1080, y1=820, ms=240, steps=14)
        if settle_s > 0:
            time.sleep(min(settle_s, 0.8))
    except Exception as exc:
        interact_ok = False
        interact_err = f"unlock_swipe 失败：{exc}"

    cc_loops = max(1, cc_stress_cycles)
    for cidx in range(1, cc_loops + 1):
        if not interact_ok:
            break
        cc_ops: list[tuple[str, dict[str, object]]] = [
            ("cc_open", {"op": "swipe", "panel": "inner", "x0": 1980, "y0": 30, "x1": 1980, "y1": 620, "ms": 240, "steps": 12}),
            ("brightness_up", {"op": "swipe", "panel": "inner", "x0": 1760, "y0": 520, "x1": 1760, "y1": 380, "ms": 220, "steps": 10}),
            ("brightness_down", {"op": "swipe", "panel": "inner", "x0": 1760, "y0": 380, "x1": 1760, "y1": 500, "ms": 220, "steps": 10}),
            ("cc_dismiss", {"op": "tap", "panel": "inner", "x": 400, "y": 960, "ms": 60}),
        ]
        for op_name, op_params in cc_ops:
            try:
                client.send_input(**op_params)
                if settle_s > 0:
                    time.sleep(min(settle_s, 0.45 if cc_loops > 1 else 0.8))
            except Exception as exc:
                interact_ok = False
                interact_err = f"{op_name} (第 {cidx}/{cc_loops} 轮) 失败：{exc}"
                break

    if interact_ok and open_url and not silence_ok:
        interact_ok = False
        interact_err = f"非静音状态下拒绝执行 open_url({open_url})"
    elif interact_ok and open_url:
        try:
            # Dismiss any transient SpringBoard modal alert (e.g. Maps Location Services "取消")
            # so foreground apps receive full active focus and clean screenshots.
            if settle_s > 0:
                try:
                    client.send_input(op="tap", panel="inner", x=1136, y=814, ms=60)
                    time.sleep(0.5)
                except Exception:
                    pass
            client.open_url(open_url)
            if settle_s > 0:
                time.sleep(max(settle_s, 3.0))
            if out_dir is not None:
                try:
                    _, ouraw = client.screenshot("inner", scale=2)
                    _write_bytes_atomic(out_dir / f"{safe_label}-open-url.png", ouraw)
                except Exception:
                    pass
        except Exception as exc:
            interact_ok = False
            interact_err = f"open_url({open_url}) 失败：{exc}"

    rec_step(
        "unlock_and_brightness",
        interact_ok,
        f"已执行上滑解锁 + 控制中心亮度滑块提交与恢复 ({cc_loops} 轮, OBS-16 交互基线)" if interact_ok else interact_err,
        cc_cycles=cc_loops,
    )

    # 3b. Optional Safari F-03a/F-03b 1080p H.264+AAC + danmaku + Wi-Fi 4MiB bench soak (silent dry=1 safe)
    safari_vid_server: LocalVideoTestServer | None = None
    if safari_video_soak_s > 0 and not silence_ok:
        rec_step("safari_video_soak", False, "blocked by silence_invariant: 拒绝在非静音配置下触发 Safari 有声视频压测")
    elif safari_video_soak_s > 0:
        try:
            client.keepalive(max(420, int(safari_video_soak_s) + 240))
            client.open_url("unlock")
            if settle_s > 0:
                time.sleep(min(settle_s, 0.5))
            adv_ip = _detect_local_ip_for(client.host, client.port)
            bind_ip = "127.0.0.1" if adv_ip == "127.0.0.1" else "0.0.0.0"
            safari_vid_server = LocalVideoTestServer(bind_ip, adv_ip, duration_s=max(12, int(safari_video_soak_s)))
            vid_url = safari_vid_server.start()
            # Dismiss any transient SpringBoard system alert BEFORE opening Safari so the
            # modal tap never collides with the active <video> playback surface.
            if settle_s > 0:
                try:
                    client.send_input(op="tap", panel="inner", x=1136, y=814, ms=60)
                    time.sleep(0.5)
                except Exception:
                    pass
            client.open_url(vid_url)
            # Wait for Safari to request the HTML page; retry open_url once if MobileSafari
            # hit a cold-launch/background-resume SIGSEGV on the first attempt.
            load_deadline = time.monotonic() + (18.0 if settle_s > 0 else 0.1)
            retried_open = False
            retry_at = time.monotonic() + (7.0 if settle_s > 0 else 0.05)
            while time.monotonic() < load_deadline and safari_vid_server.hits["html"] < 1:
                if (not retried_open) and time.monotonic() >= retry_at:
                    retried_open = True
                    try:
                        client.open_url(vid_url)
                    except Exception:
                        pass
                time.sleep(0.25 if settle_s > 0 else 0.01)
            if safari_vid_server.hits["html"] >= 1:
                # Tap safe top-left margin to grant user gesture audio policy without toggling <video> pause.
                if settle_s > 0:
                    time.sleep(1.5)
                client.send_input(op="tap", panel="inner", x=600, y=520, ms=60)
                if settle_s > 0:
                    time.sleep(3.0)
            # Capture dedicated video-at-top screenshot BEFORE scrolling away from <video>
            _, vraw0 = client.screenshot("inner", scale=2)
            vsh0 = validate_png_screenshot(vraw0)
            # Raw inner framebuffer is rotated 90 deg; upper-center video sits around x=0.14..0.46, y=0.05..0.90
            vroi = analyze_png_region(vraw0, roi=(0.14, 0.08, 0.48, 0.88))
            if out_dir is not None:
                _write_bytes_atomic(out_dir / f"{safe_label}-safari-video.png", vraw0)

            soak_end = time.monotonic() + max(0.0, safari_video_soak_s - (5.0 if settle_s > 0 else 0.0))
            scrolls = 0
            black_frames = 0 if (vsh0["ok"] and vsh0["nonblack"]) else 1
            shot_checks = 1
            while time.monotonic() < soak_end:
                rem = soak_end - time.monotonic()
                time.sleep(min(max(0.1, rem), 4.0 if settle_s > 0 else 0.05))
                if safari_vid_server.hits["html"] >= 1:
                    if scrolls % 2 == 0:
                        client.send_input(op="swipe", panel="inner", x0=1080, y0=1500, x1=1080, y1=850, ms=220, steps=10)
                    else:
                        client.send_input(op="swipe", panel="inner", x0=1080, y0=950, x1=1080, y1=1350, ms=220, steps=10)
                scrolls += 1
                if scrolls in (1, 3) or time.monotonic() >= soak_end:
                    _, sraw = client.screenshot("inner", scale=2)
                    ssh = validate_png_screenshot(sraw)
                    shot_checks += 1
                    if not ssh["ok"] or not ssh["nonblack"]:
                        black_frames += 1
                    if out_dir is not None:
                        _write_bytes_atomic(out_dir / f"{safe_label}-safari-{shot_checks}.png", sraw)

            # Task-switcher swipe-up check (reproduces Bilibili swipe-up glitch check)
            switcher_dark_bands = 0
            if settle_s > 0 and safari_vid_server.hits["html"] >= 1:
                client.send_input(op="swipe", panel="inner", x0=1080, y0=1890, x1=1080, y1=1100, ms=280, steps=14)
                time.sleep(1.2)
                _, swraw = client.screenshot("inner", scale=2)
                swsh = validate_png_screenshot(swraw)
                switcher_dark_bands = int(swsh.get("dark_band_rows", 0))
                if out_dir is not None:
                    _write_bytes_atomic(out_dir / f"{safe_label}-safari-switcher.png", swraw)
                # Tap back to Safari
                client.send_input(op="tap", panel="inner", x=1080, y=950, ms=60)
                time.sleep(0.8)

            st_saf = client.get_status(timeout=5.0)
            sb_saf = int(st_saf.get("hot_ui_sb_execs", 0) or 0)
            beacons = safari_vid_server.video_beacons
            vid_t_min = min((b["t"] for b in beacons), default=0.0)
            vid_t_max = max((b["t"] for b in beacons), default=0.0)
            vid_dt = round(vid_t_max - vid_t_min, 2)
            vid_w = max((b["w"] for b in beacons), default=0)
            vid_dec = max((b["dec"] for b in beacons), default=0)
            vid_err = next((b["err"] for b in beacons if b["err"]), "")
            wifi_mbps = round(float(safari_vid_server.wifi_bench.get("mbps", 0.0)), 2)
            wifi_ms = round(float(safari_vid_server.wifi_bench.get("ms", 0.0)), 1)

            live_vid_ok = True
            if settle_s > 0:
                live_vid_ok = (
                    (not vid_err)
                    and (vid_w >= 640)
                    and (vid_dt >= 1.0 or vid_t_max >= 1.5)
                    and (vroi["mean_luma"] >= 15.0)
                    and (vroi["mean_chroma"] >= 10.0)
                )
            saf_ok = (
                (black_frames == 0)
                and (sb_saf == sb_execs_start)
                and (safari_vid_server.hits["html"] >= 1)
                and live_vid_ok
            )
            rec_step(
                "safari_video_soak",
                saf_ok,
                f"dur={safari_video_soak_s:.0f}s html={safari_vid_server.hits['html']} mp4={safari_vid_server.hits['mp4']} "
                f"wifi={wifi_mbps}Mbps({wifi_ms}ms) vid={vid_w}px t={vid_t_min}->{vid_t_max}s(dt={vid_dt}s dec={vid_dec}) "
                f"roi_luma={vroi['mean_luma']} roi_chroma={vroi['mean_chroma']} sw_bands={switcher_dark_bands} "
                f"black={black_frames}/{shot_checks} sb={sb_saf}",
                html_hits=safari_vid_server.hits["html"],
                mp4_hits=safari_vid_server.hits["mp4"],
                wifi_mbps=wifi_mbps,
                video_dt_s=vid_dt,
                video_width=vid_w,
                video_roi_luma=vroi["mean_luma"],
                video_roi_chroma=vroi["mean_chroma"],
                black_frames=black_frames,
            )
        except Exception as exc:
            rec_step("safari_video_soak", False, f"Safari 1080p 视听压测异常：{exc}")
        finally:
            if safari_vid_server is not None:
                safari_vid_server.stop()

    # 3c. Optional F-06 CompatSuite earpiece <-> speaker rapid mid-session hot-switch + cold-start soak (silent dry=1 safe)
    if compat_audio_soak and not silence_ok:
        rec_step("compat_audio_soak", False, "blocked by silence_invariant: 拒绝在非静音配置下触发听筒/双扬压测")
    elif compat_audio_soak:
        try:
            client.keepalive(420)
            client.open_url("unlock")
            if settle_s > 0:
                time.sleep(min(settle_s, 0.5))
            # Cold-start earpiece -> rapid mid-session switch to speaker (1.5s, inside active StartIO!) -> back to earpiece -> cold-start speaker
            client.open_url("zizhancompat://audio/earpiece")
            time.sleep(1.5 if settle_s > 0 else 0.02)
            client.open_url("zizhancompat://audio/speaker")
            time.sleep(1.5 if settle_s > 0 else 0.02)
            client.open_url("zizhancompat://audio/earpiece")
            time.sleep(max(settle_s, 5.5) if settle_s > 0 else 0.03)
            client.open_url("zizhancompat://audio/speaker")
            time.sleep(max(settle_s, 3.0) if settle_s > 0 else 0.03)
            _, ashot = client.screenshot("inner", scale=2)
            ash = validate_png_screenshot(ashot)
            if out_dir is not None:
                _write_bytes_atomic(out_dir / f"{safe_label}-compat-audio.png", ashot)
            rec_step(
                "compat_audio_soak",
                ash["ok"] and ash["nonblack"],
                f"已触发 earpiece->speaker->earpiece(会中热切) + 冷启 speaker (nonblack={ash['nonblack']} luma={ash['mean_luma']})",
            )
        except Exception as exc:
            rec_step("compat_audio_soak", False, f"CompatSuite 听筒/双扬路由自动化失败：{exc}")

    # 3d. Optional F-05 / CAM-04 3-lens camera sweep + per-lens fridge visual quality soak
    cam_lens_metrics: dict[str, dict[str, Any]] = {}
    if compat_camera_soak:
        try:
            client.keepalive(420)
            client.open_url("unlock")
            if settle_s > 0:
                time.sleep(min(settle_s, 0.5))
            client.open_url("zizhancompat://camera/sweep")
            # Wait for any cold-start checks + 1x + 0.6x + front + captures + stop
            time.sleep(16.0 if settle_s > 0 else 0.05)
            _, cshot = client.screenshot("inner", scale=2)
            csh = validate_png_screenshot(cshot)
            if out_dir is not None:
                _write_bytes_atomic(out_dir / f"{safe_label}-compat-camera.png", cshot)
            if settle_s > 0:
                # Per-lens preview capture on live fridge scene for closed-loop visual evaluation
                cam_roi = (0.24, 0.04, 0.62, 0.51)
                for lname, ltag in (("1x", 1), ("06x", 4), ("front", 2)):
                    client.open_url(f"zizhancompat://camera/lens?tag={ltag}")
                    time.sleep(3.5)
                    _, lraw = client.screenshot("inner", scale=2)
                    lroi = analyze_png_region(lraw, roi=cam_roi)
                    cam_lens_metrics[lname] = lroi
                    if out_dir is not None:
                        _write_bytes_atomic(out_dir / f"{safe_label}-cam-{lname}.png", lraw)
                client.open_url("zizhancompat://camera/stop")
                time.sleep(1.0)
            lens_summary = " ".join(
                f"{k}(L={v['mean_luma']} C={v['mean_chroma']} S={v['sharpness']} RGB={v['mean_r']}/{v['mean_g']}/{v['mean_b']})"
                for k, v in cam_lens_metrics.items()
            )
            rec_step(
                "compat_camera_soak",
                csh["ok"] and csh["nonblack"],
                f"已触发 camera/sweep + 三摄实景采样 {lens_summary}".strip(),
                lens_metrics=cam_lens_metrics,
            )
        except Exception as exc:
            rec_step("compat_camera_soak", False, f"CompatSuite 三摄自动化失败：{exc}")

    # 3e. Optional Outer-Screen virtual fold soak (OUTER-04 / OUTER-05 / F-02)
    if outer_fold_soak:
        folded = False
        try:
            client.keepalive(420)
            client.fold("closed")
            folded = True
            time.sleep(max(settle_s, 2.5) if settle_s > 0 else 0.05)
            _, oshot = client.screenshot("outer", scale=2)
            osh = validate_png_screenshot(oshot)
            if out_dir is not None:
                _write_bytes_atomic(out_dir / f"{safe_label}-outer-folded.png", oshot)
            # Tap outer screen & test outer power blank/wake
            client.send_input(op="tap", panel="outer", x=540, y=1260, ms=60)
            time.sleep(min(settle_s, 0.8) if settle_s > 0 else 0.02)
            client.send_input(op="key", name="power", ms=80)
            time.sleep(min(settle_s, 1.0) if settle_s > 0 else 0.02)
            client.send_input(op="key", name="power", ms=80)
            time.sleep(max(settle_s, 1.5) if settle_s > 0 else 0.02)
            _, oshot2 = client.screenshot("outer", scale=2)
            osh2 = validate_png_screenshot(oshot2)
            if out_dir is not None:
                _write_bytes_atomic(out_dir / f"{safe_label}-outer-post-wake.png", oshot2)
            client.fold("open")
            time.sleep(max(settle_s, 2.0) if settle_s > 0 else 0.05)
            client.fold("auto")
            folded = False
            st_unfold = client.get_status(timeout=5.0)
            unfold_pwr = int(st_unfold.get("inner_display_pwr", 0) or 0)
            if unfold_pwr == 0:
                client.send_input(op="key", name="power", ms=80)
                time.sleep(min(settle_s, 1.0) if settle_s > 0 else 0.02)
                st_unfold = client.get_status(timeout=5.0)
                unfold_pwr = int(st_unfold.get("inner_display_pwr", 0) or 0)
            outer_ok = osh["ok"] and osh["nonblack"] and osh2["ok"] and unfold_pwr == 1
            rec_step(
                "outer_fold_soak",
                outer_ok,
                f"outer={osh['width']}x{osh['height']} nonblack={osh['nonblack']} luma={osh['mean_luma']} post_wake={osh2['nonblack']} unfold_inner_pwr={unfold_pwr}",
                outer_nonblack=osh["nonblack"],
                unfold_inner_pwr=unfold_pwr,
            )
        except Exception as exc:
            rec_step("outer_fold_soak", False, f"外屏虚拟合盖自动化失败：{exc}")
            if folded:
                try:
                    client.fold("auto")
                except Exception:
                    pass

    # 3f. Optional Common App Smoke Matrix (--app-smoke core|all / --app-smoke-list / --ipa-dir)
    app_targets, ipa_preflight = resolve_app_smoke_targets(
        preset=app_smoke,
        explicit_list=app_smoke_list,
        ipa_dir=ipa_dir,
        dsc_dir=dsc_dir,
    )
    app_results: list[dict[str, Any]] = []
    if app_targets and not silence_ok:
        rec_step("app_smoke_matrix", False, "非静音状态下拒绝执行 App 冒烟矩阵（防止拉起可能发声的应用）")
    elif app_targets:
        try:
            client.keepalive(600)
            client.open_url("unlock")
            if settle_s > 0:
                time.sleep(min(settle_s, 0.8))
                # Clear any lingering system alert (e.g. Maps Location prompt) before sweeping apps
                # On inner 2160x1916 rotated landscape, the modal "取消" button sits dead-center at (1136, 814).
                client.send_input(op="tap", panel="inner", x=1136, y=814, ms=60)
                time.sleep(0.4)
                client.send_input(op="key", name="home", ms=80)
                time.sleep(0.8)
            _, home_raw = client.screenshot("inner", scale=2)
            home_sha = validate_png_screenshot(home_raw).get("sha256", "")
            for idx, app in enumerate(app_targets, 1):
                bid = app["bundle_id"]
                slug = app["slug"]
                aname = app["name"]
                entry: dict[str, Any] = {
                    "slug": slug,
                    "bundle_id": bid,
                    "name": aname,
                    "tier": app.get("tier", "core"),
                    "procs": list(app.get("procs") or ()),
                    "open_ok": False,
                    "klog_returned_1": None,
                    "screen_changed": False,
                    "nonblack": False,
                    "mean_luma": 0.0,
                    "mean_chroma": 0.0,
                    "dark_bands": 0,
                    "zc_delta": 0,
                    "sb_respawn": False,
                    "crashes": [],
                    "status": "FAIL",
                    "note": "",
                }
                try:
                    if idx % 3 == 1:
                        client.keepalive(480)
                    st_a0 = client.get_status(timeout=5.0)
                    zc_a0 = int(st_a0.get("zc_flipped_tag", 0) or 0)
                    sb_a0 = int(st_a0.get("hot_ui_sb_execs", 0) or 0)
                    client.open_url(f"bundle:{bid}")
                    entry["open_ok"] = True
                    time.sleep(3.5 if settle_s > 0 else 0.03)
                    _, araw = client.screenshot("inner", scale=2)
                    ash = validate_png_screenshot(araw)
                    aroi = analyze_png_region(araw, roi=(0.05, 0.08, 0.95, 0.92))
                    if out_dir is not None:
                        _write_bytes_atomic(out_dir / f"{safe_label}-app-{slug}.png", araw)
                    entry["nonblack"] = bool(ash["ok"] and ash["nonblack"])
                    entry["mean_luma"] = float(aroi["mean_luma"])
                    entry["mean_chroma"] = float(aroi["mean_chroma"])
                    entry["dark_bands"] = int(ash.get("dark_band_rows", 0))
                    entry["screen_changed"] = bool(ash.get("sha256") and ash.get("sha256") != home_sha)
                    # Gentle scroll interaction to confirm UI responsiveness without freezing compositor
                    client.send_input(op="swipe", panel="inner", x0=1080, y0=1480, x1=1080, y1=920, ms=220, steps=10)
                    if settle_s > 0:
                        time.sleep(0.8)
                        if app.get("dismiss_alert"):
                            client.send_input(op="tap", panel="inner", x=1136, y=814, ms=60)
                            time.sleep(0.4)
                    st_a1 = client.get_status(timeout=5.0)
                    zc_a1 = int(st_a1.get("zc_flipped_tag", 0) or 0)
                    sb_a1 = int(st_a1.get("hot_ui_sb_execs", 0) or 0)
                    entry["zc_delta"] = zc_a1 - zc_a0
                    entry["sb_respawn"] = sb_a1 > sb_a0
                    # Return cleanly to Home before next app
                    client.send_input(op="key", name="home", ms=80)
                    if settle_s > 0:
                        time.sleep(0.8)
                    entry["status"] = (
                        "PASS"
                        if (entry["nonblack"] and entry["zc_delta"] > 0 and not entry["sb_respawn"])
                        else "FAIL"
                    )
                    if entry["status"] == "PASS" and not entry["screen_changed"]:
                        entry["note"] = "screen_unchanged_from_home"
                except Exception as exc:
                    entry["note"] = str(exc)
                    entry["status"] = "FAIL"
                app_results.append(entry)
        except Exception as exc:
            rec_step("app_smoke_matrix", False, f"App 冒烟矩阵执行异常：{exc}")

    # 3g. Optional MobileSafari cold-launch reliability stress (--safari-cold-stress N)
    if safari_cold_stress > 0 and not silence_ok:
        rec_step("safari_cold_stress", False, "非静音状态下拒绝执行 Safari 冷启压测")
    elif safari_cold_stress > 0:
        try:
            client.keepalive(480)
            saf_ok_cnt = 0
            for sc in range(1, safari_cold_stress + 1):
                client.send_input(op="key", name="home", ms=80)
                if settle_s > 0:
                    time.sleep(0.8)
                client.open_url("bundle:com.apple.mobilesafari")
                time.sleep(2.5 if settle_s > 0 else 0.03)
                _, sc_raw = client.screenshot("inner", scale=2)
                sc_sh = validate_png_screenshot(sc_raw)
                if out_dir is not None and sc in (1, safari_cold_stress):
                    _write_bytes_atomic(out_dir / f"{safe_label}-safari-cold-{sc}.png", sc_raw)
                if sc_sh["ok"] and sc_sh["nonblack"]:
                    saf_ok_cnt += 1
            client.send_input(op="key", name="home", ms=80)
            if settle_s > 0:
                time.sleep(0.6)
            rec_step(
                "safari_cold_stress",
                saf_ok_cnt == safari_cold_stress,
                f"Safari 冷启压测 {saf_ok_cnt}/{safari_cold_stress} 轮非黑屏存活",
                cycles=safari_cold_stress,
                passed=saf_ok_cnt,
            )
        except Exception as exc:
            rec_step("safari_cold_stress", False, f"Safari 冷启压测异常：{exc}")

    # Allow delayed telemetry / CoreBrightness commit callbacks to fire before checking liveness
    if settle_s > 0:
        time.sleep(settle_s)

    # 4. Post-interaction liveness check: compositor advancing + SpringBoard not respawned + screenshot valid
    try:
        st_end = client.get_status(timeout=6.0)
        zc_end = int(st_end.get("zc_flipped_tag", 0) or 0)
        sb_execs_end = int(st_end.get("hot_ui_sb_execs", 0) or 0)
        pwr_end = int(st_end.get("inner_display_pwr", 0) or 0)

        comp_ok = (pwr_end == 1) and (zc_end > zc_pre_interact)
        rec_step(
            "compositor_alive",
            comp_ok,
            f"inner_pwr={pwr_end}, zc_flipped_tag {zc_pre_interact} -> {zc_end} (delta={zc_end - zc_pre_interact})",
            zc_delta=zc_end - zc_pre_interact,
        )

        sb_ok = sb_execs_end == sb_execs_start
        rec_step(
            "no_springboard_respawn",
            sb_ok,
            f"hot_ui_sb_execs {sb_execs_start} -> {sb_execs_end}",
            sb_execs_delta=sb_execs_end - sb_execs_start,
        )

        _, raw_shot1 = client.screenshot("inner", scale=2)
        sh1 = validate_png_screenshot(raw_shot1)
        if out_dir is not None:
            _write_bytes_atomic(out_dir / f"{safe_label}-post-wake.png", raw_shot1)
        rec_step(
            "post_wake_screenshot",
            sh1["ok"] and sh1["nonblack"],
            f"{sh1['bytes']} B png={sh1['valid_png_magic']} nonblack={sh1['nonblack']} luma={sh1['mean_luma']}",
            bytes=sh1["bytes"],
            valid_png_magic=sh1["valid_png_magic"],
            nonblack=sh1["nonblack"],
            sha256=sh1["sha256"],
        )
    except Exception as exc:
        rec_step("post_wake_liveness", False, f"交互后探活失败（疑似 backboardd 崩溃或 8s 节流冻屏）：{exc}")

    # 5. Drain klog and run unified klog-doctor + crash-triage gate
    klog_bytes = b""
    try:
        klog_bytes = client.drain_klog(zone=0)
        if out_dir is not None and klog_bytes:
            _write_bytes_atomic(out_dir / f"{safe_label}.klog.txt", klog_bytes)
        rec_step("klog_harvest", len(klog_bytes) > 0, f"拉取 {len(klog_bytes)} B 实时日志")
    except Exception as exc:
        rec_step("klog_harvest", False, f"拉取实时 klog 失败：{exc}")

    gate_res: dict[str, Any] | None = None
    if klog_bytes:
        klog_txt = _extract_current_boot_console(klog_bytes)
        if safari_video_soak_s > 0:
            saf_scope_txt = klog_txt
            if app_results:
                first_bid = app_results[0]["bundle_id"]
                m_app_start = re.search(rf"open-bundle\s+{re.escape(first_bid)}\s+returned=", klog_txt)
                if m_app_start:
                    saf_scope_txt = klog_txt[: m_app_start.start()]
            has_wk_audio = bool(re.search(r"ZIZHAN_AUDIO_SESSION:.*WebKit\.GPU", saf_scope_txt))
            has_startio = bool(re.search(r"StartIO\s+result=0", saf_scope_txt))
            has_pool_fallback = bool(re.search(r"fell back \+[1-9]", saf_scope_txt))
            detach_hits = len(re.findall(r"MiniIOMobileFramebuffer:\s+swap\s+#\d+:\s+surfaces in layers\s+0x[2467]", klog_txt))
            rec_step(
                "safari_klog_evidence",
                (has_wk_audio or has_startio) and (not has_pool_fallback) and (detach_hits == 0),
                f"webkit_audio_hook={has_wk_audio} startio_ok={has_startio} pool_fallback={has_pool_fallback} detached_overlay_swaps={detach_hits}",
                detached_overlay_swaps=detach_hits,
            )
        if compat_audio_soak:
            has_ear = bool(re.search(r"ZIZHAN_COMPAT_AUTO:\s+audio=earpiece\s+status=.*aq_start=0", klog_txt))
            has_spk = bool(re.search(r"ZIZHAN_COMPAT_AUTO:\s+audio=speaker\s+status=.*aq_start=0", klog_txt))
            hot_switches = len(re.findall(r"ZIZHAN_CS35L41:\s+daemon_amp_poll\s+hot-switch", klog_txt))
            rec_step(
                "compat_audio_klog_evidence",
                has_ear and has_spk,
                f"earpiece_aq0={has_ear} speaker_aq0={has_spk} mid_session_hot_switches={hot_switches}",
                mid_session_hot_switches=hot_switches,
            )
        if compat_camera_soak:
            m_cam = re.search(r"ZIZHAN_COMPAT_AUTO:\s+camera_sweep\s+([^\r\n]+)", klog_txt)
            cam_pass = bool(m_cam and "pass=1" in m_cam.group(1))
            has_imx = "IMX766 DIAG" in klog_txt
            imx_native = bool(re.search(r"ZIZHAN_CAM_STREAM:\s+OPEN PASS\s+req_pos=1\s+hw_pos=1\b", klog_txt))
            rec_step(
                "compat_camera_klog_evidence",
                cam_pass,
                f"{m_cam.group(1) if m_cam else 'missing camera_sweep'} imx766_native={imx_native} imx766_diag={has_imx}",
                imx766_native=imx_native,
            )
        gate_res = evaluate_klog_gate(
            klog_bytes,
            label=label,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=allow_jetsam_proc,
            allow_daemon_crash=allow_daemon_crash,
            fail_on_wifi_warn=fail_on_wifi_warn,
            strict_compositor_stall=strict_compositor_stall,
        )
        blockers.extend(gate_res["blockers"])
        if app_results:
            triage_crashes = [
                c
                for c in ((gate_res.get("triage") or {}).get("crashes") or [])
                if not _is_non_blocking_telemetry_crash(c)
            ]
            for entry in app_results:
                bid = entry["bundle_id"]
                m_open = re.findall(rf"open-bundle\s+{re.escape(bid)}\s+returned=(\d+)", klog_txt)
                if m_open:
                    entry["klog_returned_1"] = any(v == "1" for v in m_open)
                    if not entry["klog_returned_1"]:
                        entry["status"] = "FAIL"
                        entry["note"] = (entry["note"] + " open-bundle returned=0").strip()
                proc_lowers = {p.lower() for p in entry.get("procs") or () if p}
                matched_crashes = []
                for cr in triage_crashes:
                    cp = str(cr.get("process") or "").lower().strip()
                    if not cp:
                        continue
                    if any(pl == cp or pl in cp or cp in pl for pl in proc_lowers):
                        matched_crashes.append(f"{cr.get('process')}[{cr.get('pid')}]:{cr.get('category')}")
                if matched_crashes:
                    entry["crashes"] = matched_crashes
                    entry["status"] = "FAIL"
            passed_apps = sum(1 for e in app_results if e["status"] == "PASS")
            failed_names = [e["slug"] for e in app_results if e["status"] != "PASS"]
            rec_step(
                "app_smoke_matrix",
                passed_apps == len(app_results),
                f"{passed_apps}/{len(app_results)} App 通过"
                + (f"（异常: {', '.join(failed_names)}）" if failed_names else "（全部非黑屏、合成器存活、零崩溃）"),
                passed=passed_apps,
                total=len(app_results),
            )
        if verify_daily02:
            d2 = evaluate_daily02_klog(klog_txt)
            rec_step(
                "daily02_klog_evidence",
                d2["ok"],
                f"board_err={d2['board_errors']} raw_mAh={d2['raw_mah']} chg_vote={d2['has_chg_vote']} "
                f"thermal={d2['has_thermal']}(max_inv={d2['max_tsens_invalid']}) "
                f"wifi_sleep_jetsam={d2['wifi_or_sleep_jetsam']} tz_wake={d2['has_tz_wake']} photos_hook={d2['has_photos_hook']}",
                **{k: v for k, v in d2.items() if k != "ok"},
            )
        if verify_vrr:
            vr = evaluate_vrr_klog(klog_txt)
            rec_step(
                "vrr_klog_evidence",
                vr["ok"],
                f"enabled={vr['enabled']} switches={vr['switches']} vrr_err={vr['vrr_errors']} zc_timeouts={vr['zc_timeouts']}",
                **{k: v for k, v in vr.items() if k != "ok"},
            )

    if reboot_target in ("android", "fastboot"):
        try:
            client.reboot(reboot_target)
            rec_step("clean_reboot", True, f"已下发 reboot target={reboot_target}")
        except Exception as exc:
            rec_step("clean_reboot", False, f"下发 reboot({reboot_target}) 失败：{exc}")

    return _assemble_report(
        label,
        "live",
        steps,
        blockers,
        gate_res,
        st_end if "st_end" in locals() else None,
        app_results=app_results,
        ipa_preflight=ipa_preflight,
    )


def _pick_culprit_symbol(card: dict[str, Any]) -> str | None:
    """Prefer the first non-runtime frame symbol (skipping ObjC throw/forwarding wrappers)."""
    runtime_imgs = ("CoreFoundation", "libobjc.A.dylib", "libc++abi.dylib", "libsystem_c.dylib", "libsystem_kernel.dylib")
    for fr in card.get("frames") or []:
        img = str(fr.get("image") or "")
        if img and img not in runtime_imgs:
            return str(fr.get("symbol") or "")
    return card.get("top_symbol")


def _assemble_report(
    label: str,
    mode: str,
    steps: list[dict[str, Any]],
    blockers: list[str],
    gate_res: dict[str, Any] | None,
    final_status: dict[str, Any] | None,
    app_results: list[dict[str, Any]] | None = None,
    ipa_preflight: list[dict[str, Any]] | None = None,
    delivery_gate_unlock: dict[str, Any] | None = None,
) -> dict[str, Any]:
    verdict = "GO" if not blockers else "BLOCK"
    doctor_doc = (gate_res or {}).get("doctor")
    triage_doc = (gate_res or {}).get("triage")
    v63_obs = (gate_res or {}).get("v63_window_obs")
    compositor_stall = (gate_res or {}).get("compositor_stall")
    gpu_window_slots = (gate_res or {}).get("gpu_window_slots")
    safari_sync_guard = (gate_res or {}).get("safari_sync_guard")
    warnings = list((gate_res or {}).get("warnings") or [])
    unlock_doc = delivery_gate_unlock or {
        "enforced": False,
        "unlock_verdict": "BLOCKED_BY_CARBON_DELIVERY_GATE",
        "unlocked": False,
        "reasons": ["delivery_gate_unlock_not_supplied"],
    }
    return {
        "schema": SCHEMA,
        "label": label,
        "mode": mode,
        "verdict": verdict,
        "attended_ready": verdict == "GO",
        "unlock_verdict": unlock_doc["unlock_verdict"],
        "delivery_gate_unlock": unlock_doc,
        "blockers": blockers,
        "warnings": warnings,
        "steps": steps,
        "app_results": list(app_results or []),
        "ipa_preflight": list(ipa_preflight or []),
        "final_status": final_status,
        "v63_window_obs_summary": v63_obs,
        "strict_compositor_stall": bool((gate_res or {}).get("strict_compositor_stall")),
        "compositor_stall": compositor_stall,
        "gpu_window_slots": gpu_window_slots,
        "safari_sync_guard": safari_sync_guard,
        "doctor_summary": (
            {
                "overall_verdict": doctor_doc.get("overall_verdict"),
                "redline_hits": doctor_doc.get("redlines", {}).get("total_redline_hits"),
                "wifi_dhcp_ack_ms": doctor_doc.get("wifi", {}).get("dhcp_ack_after_ms"),
                "wifi_lost_discover_links": doctor_doc.get("wifi", {}).get("dhcp_lost_discover_links"),
                "clock_jump_max_s": doctor_doc.get("boot_milestones", {}).get("clock_jump_max_s"),
                "redlines": {
                    k: v.get("count", 0)
                    for k, v in doctor_doc.get("redlines", {}).get("categories", {}).items()
                    if v.get("count", 0) > 0
                },
            }
            if doctor_doc
            else None
        ),
        "triage_summary": (
            {
                "crash_count": triage_doc.get("crash_count"),
                "blocking_crash_count": triage_doc.get("blocking_crash_count", triage_doc.get("crash_count")),
                "telemetry_bg_crash_count": triage_doc.get("telemetry_bg_crash_count", 0),
                "symbolication_tier": triage_doc.get("symbolication_tier"),
                "categories_summary": triage_doc.get("categories_summary"),
                "crashes": [
                    {
                        "process": c.get("process"),
                        "pid": c.get("pid"),
                        "source_kind": c.get("source_kind"),
                        "category": c.get("category"),
                        "summary": c.get("summary"),
                        "top_symbol": _pick_culprit_symbol(c),
                    }
                    for c in triage_doc.get("crashes", [])[:12]
                ],
            }
            if triage_doc
            else None
        ),
    }


def _apply_delivery_gate_unlock(
    doc: dict[str, Any],
    audit_path: Path | None,
    carbon_signoff_note: str | None,
    *,
    enforce: bool,
) -> dict[str, Any]:
    """Attach (and when enforced, hard-lock) the Carbon Delivery Gate #4 unlock verdict on a smoke report."""
    if not enforce:
        return doc
    unlock_res = evaluate_delivery_gate_unlock(
        audit_path,
        carbon_signoff_note,
        smoke_verdict=str(doc.get("verdict") or "BLOCK"),
    )
    doc["delivery_gate_unlock"] = unlock_res
    doc["unlock_verdict"] = unlock_res["unlock_verdict"]
    audit_sum = unlock_res.get("audit_summary") or {}
    signoff = unlock_res.get("carbon_signoff") or {}
    if unlock_res["unlocked"]:
        detail = (
            f"ATTENDED_UNLOCK_READY (machine_verdict={audit_sum.get('machine_verdict')}, "
            f"blocking=0, pngs={audit_sum.get('visual_review_png_count')}, "
            f"carbon_signoff={signoff.get('kind')}:{signoff.get('ref')})"
        )
        doc["steps"].append({"step": "delivery_gate_unlock", "status": "PASS", "detail": detail})
    else:
        reason_s = ", ".join(unlock_res["reasons"])
        detail = f"BLOCKED_BY_CARBON_DELIVERY_GATE ({reason_s})"
        doc["steps"].append({"step": "delivery_gate_unlock", "status": "FAIL", "detail": detail})
        doc["blockers"].append(f"delivery_gate_unlock: {detail}")
        doc["verdict"] = "BLOCK"
        doc["attended_ready"] = False
    return doc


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


def render_gate_markdown(doc: dict[str, Any]) -> str:
    badge = "GO FOR ATTENDED" if doc["verdict"] == "GO" else "BLOCK ATTENDED"
    lines = [
        f"# 人工验收前无人准入闸门报告（`{doc['label']}`）",
        "",
        f"- **准入结论**：**`{badge}`**（模式：`{doc['mode']}`）",
    ]
    unlock_doc = doc.get("delivery_gate_unlock")
    if isinstance(unlock_doc, dict) and unlock_doc.get("enforced"):
        uv = unlock_doc.get("unlock_verdict", "BLOCKED_BY_CARBON_DELIVERY_GATE")
        asum = unlock_doc.get("audit_summary") or {}
        csig = unlock_doc.get("carbon_signoff") or {}
        lines.append(
            f"- **Carbon 门禁 #4 解冻硬锁**：**`{uv}`**"
            f"（machine=`{asum.get('machine_verdict')}`，blocking=`{asum.get('blocking_failure_count')}`，"
            f"signoff=`{csig.get('kind')}:{csig.get('ref') or '-'}`）"
        )
    ds = doc.get("doctor_summary")
    ts = doc.get("triage_summary")
    v63 = doc.get("v63_window_obs_summary")
    if ds:
        lines.append(
            f"- **klog-doctor**：`{ds['overall_verdict']}`（红线命中 `{ds['redline_hits']}`，"
            f"Wi-Fi DHCP ack=`{ds['wifi_dhcp_ack_ms']}` ms / lost-discover=`{ds['wifi_lost_discover_links']}`，"
            f"墙钟最大跳变=`{ds['clock_jump_max_s']}` s）"
        )
    if ts:
        lines.append(
            f"- **crash-triage**：捕获崩溃 **`{ts['crash_count']}`** 条（符号化：`{ts['symbolication_tier']}`）"
        )
    if isinstance(v63, dict) and (v63.get("slot_events") or v63.get("gpu_nospace_hits")):
        obs = v63.get("obs_annotations") or {}
        lines.append(
            f"- **v63 GPU 窗口 & OBS-15/16/17**：layout=`{v63.get('layout_profile')}`"
            f"（max_slot=`{v63.get('max_slot_seen')}`/{v63.get('target_slot_count')}，"
            f"WidgetRenderer=`{v63.get('widget_renderer_windows_mib')}` MiB，"
            f"KindDaemon32M=`{len(v63.get('kind_daemon_32m_clients') or [])}`，"
            f"nospace=`{v63.get('gpu_nospace_hits')}`，"
            f"OBS-15=`{obs.get('OBS-15_rotation_hits', 0)}` / "
            f"OBS-16=`{obs.get('OBS-16_control_center_hits', 0)}` / "
            f"OBS-17 StartIO ok=`{obs.get('OBS-17_startio_ok', 0)}`）"
        )

    cst = doc.get("compositor_stall")
    if isinstance(cst, dict):
        strict_tag = "严格门禁" if doc.get("strict_compositor_stall") else "默认仅告警"
        if cst.get("detected"):
            lines.append(
                f"- **合成器停摆 (Phase 98G, {strict_tag})**：**`DETECTED`**，连续 `{cst.get('max_streak_frames')}` 帧 `mode 2 saved`，"
                f"frames `{cst.get('start_frame')}..{cst.get('end_frame')}`"
            )
        else:
            lines.append(
                f"- **合成器停摆 (Phase 98G, {strict_tag})**：`CLEAN`（最长连续 `{cst.get('max_streak_frames', 0)}` 帧，"
                f"样本 `{cst.get('samples', 0)}`）"
            )
    gws = doc.get("gpu_window_slots")
    if isinstance(gws, dict):
        gw_clients = ", ".join(
            f"{k}={(v or {}).get('max_window_mib')}MiB@slot{(v or {}).get('slot')}"
            for k, v in (gws.get("clients") or {}).items()
        ) or "-"
        lines.append(
            f"- **DU-176 gpu_window_slots**：Maps=**`{gws.get('maps_status')}`**（`{gws.get('maps_window_mib')}` MiB），clients=`{gw_clients}`"
            + (f"，`{_note}`" if (_note := _live_probe_note(gws)) else "")
        )
    ssg = doc.get("safari_sync_guard")
    if isinstance(ssg, dict):
        lines.append(
            f"- **MobileSafari SyncAgent UAF 守卫 (Phase 99A)**：status=**`{ssg.get('status')}`**，"
            f"`error=3` 存活=`{ssg.get('error3_count', 0)}` 次，slots=`{len(ssg.get('installed_slots') or [])}`"
        )

    if doc["blockers"]:
        lines.extend(["", "> [!CAUTION]", "> **拦截原因（修复并重跑全绿前不要进入人工验收）：**"])
        for b in doc["blockers"]:
            lines.append(f"> - {b}")
    if doc["warnings"]:
        lines.extend(["", "> [!WARNING]"])
        for w in doc["warnings"]:
            lines.append(f"> - {w}")

    if doc["steps"]:
        lines.extend(["", "## 1. 无人交互剧本步骤", "", "| 步骤 | 结果 | 观测摘要 |", "| --- | --- | --- |"])
        for st in doc["steps"]:
            detail_clean = str(st["detail"]).replace("|", "\\|")
            lines.append(f"| `{st['step']}` | **`{st['status']}`** | {detail_clean} |")

    if doc.get("app_results"):
        lines.extend(
            [
                "",
                "## 2. 常见 App 冒烟矩阵",
                "",
                "| App | Bundle ID | 结论 | 画面变化 | 亮度/色度 | ZC 增量 | 崩溃/备注 |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for ar in doc["app_results"]:
            note_parts = []
            if ar.get("crashes"):
                note_parts.append("; ".join(ar["crashes"]))
            if ar.get("note"):
                note_parts.append(str(ar["note"]))
            if ar.get("klog_returned_1") is False:
                note_parts.append("open-bundle=0")
            note_s = (" / ".join(note_parts) if note_parts else "—").replace("|", "\\|")
            lines.append(
                f"| {ar['name']} | `{ar['bundle_id']}` | **`{ar['status']}`** | "
                f"`{ar['screen_changed']}` | `{ar['mean_luma']}/{ar['mean_chroma']}` | "
                f"`+{ar['zc_delta']}` | {note_s} |"
            )

    if doc.get("ipa_preflight"):
        lines.extend(
            [
                "",
                "## 3. 第三方 IPA 离线预检",
                "",
                "| 文件 | Bundle ID | 加密 | 判定 | 说明 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for ip in doc["ipa_preflight"]:
            reason_s = str(ip.get("reason") or "—").replace("|", "\\|")
            lines.append(
                f"| `{ip['file']}` | `{ip.get('bundle_id') or '?'}` | `{ip.get('encrypted')}` | "
                f"**`{ip.get('verdict')}`** | {reason_s} |"
            )

    if ts and ts.get("crashes"):
        lines.extend(
            [
                "",
                "## 捕获崩溃摘要",
                "",
                "| 进程 | 来源 | 分类 | 摘要 / 首帧符号 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for c in ts["crashes"]:
            sym_s = f" (`{c['top_symbol']}`)" if c.get("top_symbol") else ""
            desc = (str(c.get("summary") or "") + sym_s).replace("|", "\\|")
            lines.append(f"| `{c['process']}[{c['pid']}]` | `{c['source_kind']}` | `{c['category']}` | {desc} |")

    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Unattended pre-attended interactive soak and unified klog-doctor + crash-triage gate."
    )
    p.add_argument("--klog-only", help="Run offline unified gate on an existing klog file without touching a phone")
    p.add_argument("--host", default="", help="Phone LAN IP running zizhan_debugd=1 (or auto-discover)")
    p.add_argument("--port", type=int, default=8089, help="debugd HTTP port (default 8089)")
    p.add_argument("--token-file", default="", help="Bearer token file (default $ZIZHAN_SRC/work/.zizhan-dbg-token)")
    p.add_argument("--label", default="", help="Report label")
    p.add_argument("--out-dir", default="", help="Directory to save screenshots and harvested klog")
    p.add_argument("--boot-timeout", type=float, default=90.0, help="Seconds to wait for debugd ready")
    p.add_argument(
        "--sleep-mode",
        choices=("auto-wake", "display-toggle"),
        default="auto-wake",
        help="auto-wake: real deep sleep woken by zizhan_sleep_wake_s; display-toggle: power key off/on",
    )
    p.add_argument("--sleep-seconds", type=float, default=15.0, help="Seconds to stay asleep/dark per cycle")
    p.add_argument("--sleep-cycles", type=int, default=1, help="Number of sleep-wake cycles (default 1)")
    p.add_argument("--wake-timeout", type=float, default=45.0, help="Seconds to wait for debugd after wake")
    p.add_argument("--poll-interval", type=float, default=1.0, help="Polling interval in seconds")
    p.add_argument("--settle-seconds", type=float, default=1.5, help="Settle wait after wake/interactions")
    p.add_argument("--open-url", default="", help="Optional URL scheme to open via /api/open after unlock")
    p.add_argument("--race-wake-cycles", type=int, default=0, help="Lock->wait(race-wait-s)->wake->unlock cycles")
    p.add_argument("--race-wait-s", type=float, default=3.6, help="Seconds to wait after screen-off before wake (default 3.6)")
    p.add_argument("--cc-stress-cycles", type=int, default=1, help="Control Center + brightness slider stress cycles (default 1)")
    p.add_argument("--safari-video-soak-s", type=float, default=0.0, help="Run Safari 1080p+AAC video + scroll soak for N seconds")
    p.add_argument("--compat-audio-soak", action="store_true", help="Run ZizhanCompatSuite earpiece->speaker route soak (silent dry=1 safe)")
    p.add_argument("--compat-camera-soak", action="store_true", help="Run ZizhanCompatSuite 3-lens camera capture sweep")
    p.add_argument("--outer-fold-soak", action="store_true", help="Run outer-screen virtual fold + screenshot + power wake soak")
    p.add_argument(
        "--app-smoke",
        choices=("", "core", "all"),
        default="",
        help="Run automated common iPadOS app smoke matrix (core=12 built-in apps, all=18 apps)",
    )
    p.add_argument("--app-smoke-list", default="", help="Comma-separated explicit bundle IDs to smoke-test")
    p.add_argument("--ipa-dir", default="", help="Optional directory of third-party .ipa files to preflight & append to app smoke")
    p.add_argument("--safari-cold-stress", type=int, default=0, help="Repeat MobileSafari cold launch N times to catch intermittent SIGSEGV")
    p.add_argument("--verify-daily02", action="store_true", help="Assert DAILY-02 battery/thermal/jetsam/tz-wake telemetry in klog")
    p.add_argument("--verify-vrr", action="store_true", help="Assert PERF-02B opt-in pong_vrr=1 60<->120 Hz telemetry in klog")
    p.add_argument("--full-soak", action="store_true", help="Enable full unattended soak (race=3, cc=10, safari=30s, audio, camera, outer)")
    p.add_argument("--allow-attended", action="store_true", help="Allow user_present=1 instead of enforcing silent unattended mode")
    p.add_argument("--reboot-target", choices=("none", "android", "fastboot"), default="none", help="Optional clean reboot after gate")
    p.add_argument("--dsc-dir", default=os.environ.get("ZIZHAN_DSC_DIR", ""), help="Optional extracted 22H374 DSC directory")
    p.add_argument("--dsc-file", default=os.environ.get("ZIZHAN_DSC", ""), help="Optional 22H374 dyld_shared_cache file")
    p.add_argument("--kernel", default="", help="Optional XNU kernel Mach-O for panic symbolication")
    p.add_argument("--allow-jetsam-proc", default=None, help="Regex exempted from Jetsam redline")
    p.add_argument("--allow-daemon-crash", default=None, help="Regex exempted from core_daemon_crash/launchd_throttle")
    p.add_argument("--fail-on-wifi-warn", action="store_true", help="Also BLOCK on mild Wi-Fi DHCP lost-discover warnings")
    p.add_argument(
        "--strict-compositor-stall",
        action="store_true",
        help="BLOCK when a Phase 98G backboardd compositor stall (>=1000 consecutive `mode 2 saved` frames) is detected (default: warning only)",
    )
    p.add_argument(
        "--delivery-gate-audit",
        default="",
        help="Path to zizhan-delivery-gate-audit.py JSON (enables Carbon Gate #4 hard unlock verification)",
    )
    p.add_argument(
        "--carbon-signoff-note",
        default="",
        help="Explicit Carbon frame-by-frame visual signoff evidence file path or structured signoff ID",
    )
    p.add_argument(
        "--require-delivery-unlock",
        action="store_true",
        help="Enforce Carbon Delivery Gate #4 unlock check (blocks with BLOCKED_BY_CARBON_DELIVERY_GATE unless audit+signoff pass)",
    )
    p.add_argument("--json", dest="json_out", help="Write scrubbed JSON gate report")
    p.add_argument("--md", dest="md_out", help="Write scrubbed Markdown gate report")
    p.add_argument("--quiet", action="store_true", help="Suppress Markdown stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535")
    for fname, fval in (
        ("--boot-timeout", args.boot_timeout),
        ("--sleep-seconds", args.sleep_seconds),
        ("--wake-timeout", args.wake_timeout),
        ("--poll-interval", args.poll_interval),
        ("--settle-seconds", args.settle_seconds),
        ("--race-wait-s", args.race_wait_s),
        ("--safari-video-soak-s", args.safari_video_soak_s),
    ):
        if not math.isfinite(fval) or fval < 0.0:
            parser.error(f"{fname} must be a finite non-negative number")
    for iname, ival in (
        ("--sleep-cycles", args.sleep_cycles),
        ("--race-wake-cycles", args.race_wake_cycles),
        ("--cc-stress-cycles", args.cc_stress_cycles),
        ("--safari-cold-stress", args.safari_cold_stress),
    ):
        if ival < 0:
            parser.error(f"{iname} must be a non-negative integer")
    for rname, rpat in (
        ("--allow-jetsam-proc", args.allow_jetsam_proc),
        ("--allow-daemon-crash", args.allow_daemon_crash),
    ):
        if rpat:
            try:
                re.compile(rpat)
            except re.error as exc:
                parser.error(f"Invalid regex for {rname}: {exc}")

    dsc_dir = Path(args.dsc_dir) if args.dsc_dir else None
    dsc_file = Path(args.dsc_file) if args.dsc_file else None
    kernel_path = Path(args.kernel) if args.kernel else None
    token = ""

    if args.klog_only:
        kp = Path(args.klog_only)
        if not kp.is_file():
            parser.error(f"klog file not found: {kp}")
        label = args.label or kp.stem
        kraw = kp.read_bytes()
        ktxt = _extract_current_boot_console(kraw)
        gate_res = evaluate_klog_gate(
            kraw,
            label=label,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            fail_on_wifi_warn=args.fail_on_wifi_warn,
            strict_compositor_stall=args.strict_compositor_stall,
        )
        extra_steps: list[dict[str, Any]] = []
        extra_blockers = list(gate_res["blockers"])
        if args.verify_daily02:
            d2 = evaluate_daily02_klog(ktxt)
            detail = (
                f"board_err={d2['board_errors']} raw_mAh={d2['raw_mah']} chg_vote={d2['has_chg_vote']} "
                f"thermal={d2['has_thermal']}(max_inv={d2['max_tsens_invalid']}) "
                f"wifi_sleep_jetsam={d2['wifi_or_sleep_jetsam']} tz_wake={d2['has_tz_wake']} photos_hook={d2['has_photos_hook']}"
            )
            extra_steps.append({"step": "daily02_klog_evidence", "status": "PASS" if d2["ok"] else "FAIL", "detail": detail})
            if not d2["ok"]:
                extra_blockers.append(f"daily02_klog_evidence: {detail}")
        if args.verify_vrr:
            vr = evaluate_vrr_klog(ktxt)
            detail = f"enabled={vr['enabled']} switches={vr['switches']} vrr_err={vr['vrr_errors']} zc_timeouts={vr['zc_timeouts']}"
            extra_steps.append({"step": "vrr_klog_evidence", "status": "PASS" if vr["ok"] else "FAIL", "detail": detail})
            if not vr["ok"]:
                extra_blockers.append(f"vrr_klog_evidence: {detail}")
        doc = _assemble_report(label, "klog-only", extra_steps, extra_blockers, gate_res, None)
    else:
        host = args.host.strip() if args.host else ZCTL.discover_host(DEFAULT_SRC, port=args.port)
        token = ZCTL.load_token(args, DEFAULT_SRC)
        client = SmokeHttpClient(host=host, port=args.port, token=token)
        label = args.label or "pre-attended-smoke"
        out_dir = Path(args.out_dir) if args.out_dir else None
        ipa_dir = Path(args.ipa_dir) if args.ipa_dir else None
        race_wake_cycles = args.race_wake_cycles
        cc_stress_cycles = args.cc_stress_cycles
        safari_video_soak_s = args.safari_video_soak_s
        compat_audio_soak = args.compat_audio_soak
        compat_camera_soak = args.compat_camera_soak
        outer_fold_soak = args.outer_fold_soak
        if args.full_soak:
            if race_wake_cycles == 0:
                race_wake_cycles = 3
            if cc_stress_cycles <= 1:
                cc_stress_cycles = 10
            if safari_video_soak_s <= 0:
                safari_video_soak_s = 30.0
            compat_audio_soak = True
            compat_camera_soak = True
            outer_fold_soak = True
        doc = run_live_smoke(
            client,
            label=label,
            out_dir=out_dir,
            boot_timeout_s=args.boot_timeout,
            sleep_mode=args.sleep_mode,
            sleep_seconds=args.sleep_seconds,
            sleep_cycles=args.sleep_cycles,
            wake_timeout_s=args.wake_timeout,
            poll_interval_s=args.poll_interval,
            settle_s=args.settle_seconds,
            open_url=args.open_url,
            race_wake_cycles=race_wake_cycles,
            race_wait_s=args.race_wait_s,
            cc_stress_cycles=cc_stress_cycles,
            safari_video_soak_s=safari_video_soak_s,
            compat_audio_soak=compat_audio_soak,
            compat_camera_soak=compat_camera_soak,
            outer_fold_soak=outer_fold_soak,
            app_smoke=args.app_smoke,
            app_smoke_list=args.app_smoke_list,
            ipa_dir=ipa_dir,
            safari_cold_stress=args.safari_cold_stress,
            verify_daily02=args.verify_daily02,
            verify_vrr=args.verify_vrr,
            allow_attended=args.allow_attended,
            reboot_target=args.reboot_target,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            fail_on_wifi_warn=args.fail_on_wifi_warn,
            strict_compositor_stall=args.strict_compositor_stall,
        )

    enforce_unlock = bool(
        args.require_delivery_unlock
        or args.delivery_gate_audit.strip()
        or args.carbon_signoff_note.strip()
    )
    audit_path = Path(args.delivery_gate_audit) if args.delivery_gate_audit.strip() else None
    doc = _apply_delivery_gate_unlock(
        doc,
        audit_path,
        args.carbon_signoff_note,
        enforce=enforce_unlock,
    )

    extra_secrets = (token,) if token else ()
    clean_json = (
        json.dumps(DOCTOR.scrub_json_obj(doc, extra_secrets=extra_secrets), indent=2, ensure_ascii=False, allow_nan=False)
        + "\n"
    )
    clean_md = DOCTOR.scrub_text(render_gate_markdown(doc), extra_secrets=extra_secrets)

    if args.json_out:
        _write_text_atomic(Path(args.json_out), clean_json)
    if args.md_out:
        _write_text_atomic(Path(args.md_out), clean_md)
    if not args.quiet:
        sys.stdout.write(clean_md)
    return 0 if doc["verdict"] == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
