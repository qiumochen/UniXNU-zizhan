#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Structured klog health doctor and single-variable A/B comparator for MIX Fold 2 (zizhan).

Pure Python 3 standard library, host-only, read-only, zero kernel or userland modifications.

Features:
  1. Single-log 8-dimension health check (`boot_milestones`, `gpu_fence`, `dcvs`, `wifi`,
     `battery_thermal`, `sleep`, `vpu`, and 8 zero-tolerance `redlines`).
  2. Automatic `XNULOG v1` (`CONSOLE` + `DIAG`) splitting, multi-boot tail boundary detection,
     and explicit `ring_wrapped` reporting when the 2 MiB console ring overwrote early boot.
  3. `--baseline <klogA> --candidate <klogB>` single-variable A/B diff report with `boot-args`
     control-hygiene verification and directional regression grading.
"""
from __future__ import annotations

import argparse
import collections
from datetime import datetime
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import sys
import tempfile
from typing import Any, Sequence

REPO = Path(__file__).resolve().parents[3]
SCHEMA = "zizhan-klog-doctor-v1"

PRIVATE_IPV4_RE = re.compile(
    r"(?<![\d.])(?:10(?:\.\d{1,3}){3}"
    r"|192" + r"\.168(?:\.\d{1,3}){2}"
    r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?![\d.])"
)
HOST_HOME_PATH_RE = re.compile(
    chr(47) + r"(?:Users|home)" + chr(47) + r"[^/\s\"':]+"
)
BUILDER_TAG_RE = re.compile(r";\s*[A-Za-z0-9._-]+:ios-obj/")


def scrub_text(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Redact tokens, host user paths, builder tags, and RFC1918 LAN IPs."""
    out = text
    env_tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    secrets = [s for s in (*extra_secrets, env_tok) if s and len(s) >= 4]
    for sec in secrets:
        out = out.replace(sec, "<REDACTED_TOKEN>")

    repo_s = str(REPO)
    if repo_s:
        out = out.replace(repo_s, "$REPO")
    src_env = os.environ.get("ZIZHAN_SRC", "").strip()
    if src_env:
        out = out.replace(src_env, "$ZIZHAN_SRC")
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


def scrub_json_obj(obj: Any, extra_secrets: Sequence[str] = ()) -> Any:
    """Recursively scrub string leaf values without mutating JSON keys or syntax."""
    if isinstance(obj, str):
        return scrub_text(obj, extra_secrets=extra_secrets)
    if isinstance(obj, list):
        return [scrub_json_obj(item, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, tuple):
        return [scrub_json_obj(item, extra_secrets=extra_secrets) for item in obj]
    if isinstance(obj, dict):
        return {k: scrub_json_obj(v, extra_secrets=extra_secrets) for k, v in obj.items()}
    return obj


def _median(vals: Sequence[float | int]) -> float | None:
    return round(float(statistics.median(vals)), 2) if vals else None


def _p90(vals: Sequence[float | int]) -> float | None:
    if not vals:
        return None
    ordered = sorted(float(v) for v in vals)
    idx = min(len(ordered) - 1, int(len(ordered) * 0.9))
    return round(ordered[idx], 2)


def _normalize_klog_text(raw_text: str) -> str:
    """Strip embedded NUL bytes and normalize CRLF / multi-CR-LF / bare CR line breaks."""
    cleaned = raw_text.replace("\x00", "")
    cleaned = re.sub(r"\r+\n", "\n", cleaned)
    return cleaned.replace("\r", "\n")


def split_xnulog_zones(raw_text: str) -> dict[str, Any]:
    """Split `klog.py` `XNULOG v1` text into header metadata, `CONSOLE`, and `DIAG`."""
    raw_text = _normalize_klog_text(raw_text)
    hdr_m = re.match(r"^XNULOG v1 \(zizhan klog: reason (\d+), flush (\d+)\)", raw_text)
    reason_map = {1: "deadline", 2: "panic", 3: "flip-mark", 4: "power-key", 5: "periodic"}
    header = None
    if hdr_m:
        r_code = int(hdr_m.group(1))
        header = {
            "reason_code": r_code,
            "reason_name": reason_map.get(r_code, f"reason-{r_code}"),
            "flushes": int(hdr_m.group(2)),
        }

    zone_re = re.compile(
        r"^===== (CONSOLE|DIAG) @([0-9a-fA-F]+) sig=([0-9a-fA-F]+) "
        r"start=([0-9a-fA-F]+) size=([0-9a-fA-F]+) =====$",
        re.M,
    )
    matches = list(zone_re.finditer(raw_text))
    if not matches:
        return {"header": header, "console": raw_text, "diag": "", "zones_present": []}

    zones: dict[str, str] = {}
    meta: list[dict[str, Any]] = []
    for idx, m in enumerate(matches):
        name = m.group(1)
        body_start = m.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
        zones[name] = raw_text[body_start:body_end].lstrip("\r\n")
        meta.append(
            {
                "name": name,
                "phys_hex": f"0x{m.group(2).lower()}",
                "sig_hex": f"0x{m.group(3).lower()}",
                "start_hex": f"0x{m.group(4).lower()}",
                "size_bytes": int(m.group(5), 16),
            }
        )
    return {
        "header": header,
        "console": zones.get("CONSOLE", ""),
        "diag": zones.get("DIAG", ""),
        "zones_present": meta,
    }


def _parse_boot_args_dict(boot_args_str: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for tok in boot_args_str.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            if k == "epoch":
                continue
            out[k] = v
        else:
            out[tok] = "1"
    return out


def _extract_boot_milestones(lines: list[str], ring_wrapped: bool) -> dict[str, Any]:
    joined = "\n".join(lines)
    ram_m = re.search(r"(?i)\bpong ram:\s*(\d+)\s+owned banks,\s*(\d+)\s+MiB managed", joined)
    boot_args_m = re.search(r"boot-args\s*=\s*([^\r\n]+)", joined)
    boot_args_raw = scrub_text(boot_args_m.group(1).strip()) if boot_args_m else ""

    cpus_booted = {
        int(m.group(1))
        for m in re.finditer(r"ArmCpu:\s+CPU\s+(\d+)\s+first boot completed", joined)
    }
    if re.search(r"ArmCpu:\s+start boot CPU", joined):
        cpus_booted.add(0)

    cntv_s: float | None = None
    cntv_m = re.search(
        r"ArmCpu:\s+boot CPU running with GICv3/CNTV\b[^\r\n]*?\bnow=(0x[0-9a-fA-F]+)\s+freq=(0x[0-9a-fA-F]+)",
        joined,
    )
    if cntv_m:
        now_ticks = int(cntv_m.group(1), 16)
        freq_hz = int(cntv_m.group(2), 16)
        if freq_hz > 0:
            cntv_s = round(now_ticks / freq_hz, 3)

    sb_up_m = re.search(r"PONG_AUTORESET:\s+SpringBoard up at (\d+)s", joined)
    sb_up_s = int(sb_up_m.group(1)) if sb_up_m else None

    data_m = re.search(r"Pong init:\s+writable Data ready,\s+created=(\d+)\s+seed-errors=(\d+)", joined)
    pool_m = re.search(
        r"PONG DBUF:\s+panel pool (0x[0-9a-fA-F]+) \((\d+) MiB[^\)]*\):\s*(\d+) buffers,\s*(\d+)/(\d+) canvas slots",
        joined,
    )

    stage_defs = (
        ("xnu_banner", r"Darwin Kernel Version \S+"),
        ("armcpu_boot", r"ArmCpu:\s+start boot CPU"),
        ("armcpu_8cores", r"ArmCpu:\s+CPU 7 first boot completed"),
        ("init_data_ready", r"Pong init:\s+writable Data ready"),
        ("launchd_exec", r"Pong init:\s+exec original /sbin/launchd\.ios"),
        ("backboardd_adapter", r"Pong iPadOS18 adapter:\s+backboardd \(22H374\)"),
        ("springboard_adapter", r"Pong iPadOS18 adapter:\s+SpringBoard \(22H374\)"),
        ("first_frame_window", r"MiniIOMobileFramebuffer:\s+\d+ frames in 5\d\d\d ms"),
    )
    stages: dict[str, Any] = {}
    for name, pat in stage_defs:
        rx = re.compile(pat)
        hit_line = next((idx + 1 for idx, ln in enumerate(lines) if rx.search(ln)), None)
        if hit_line is not None:
            stages[name] = {"status": "OBSERVED", "line": hit_line}
        elif ring_wrapped and name != "first_frame_window":
            stages[name] = {"status": "UNKNOWN_RING_WRAPPED", "line": None}
        else:
            stages[name] = {"status": "MISSING", "line": None}

    return {
        "ring_wrapped": ring_wrapped,
        "boot_args": boot_args_raw,
        "boot_args_map": _parse_boot_args_dict(boot_args_raw),
        "owned_banks": int(ram_m.group(1)) if ram_m else None,
        "managed_ram_mib": int(ram_m.group(2)) if ram_m else None,
        "cpus_online_observed": len(cpus_booted) if cpus_booted else (None if ring_wrapped else 0),
        "armcpu_cntv_since_pon_s": cntv_s,
        "springboard_up_s": sb_up_s,
        "data_seed_errors": int(data_m.group(2)) if data_m else None,
        "panel_pool_mib": int(pool_m.group(2)) if pool_m else None,
        "canvas_slots_total": int(pool_m.group(5)) if pool_m else None,
        "stages": stages,
    }


def _extract_gpu_fence(full_text: str) -> dict[str, Any]:
    zc_re = re.compile(
        r"PONG ZC (\S+):\s+frames (\d+) in-place (\d+),\s+"
        r"fence wait avg (\d+) max (\d+) us \(timeouts (\d+), mode (\d+) saved (\d+)\),\s+"
        r"latch wait avg (\d+) max (\d+) us \(timeouts (\d+)\)"
    )
    zc_hits = list(zc_re.finditer(full_text))
    zc_last = None
    if zc_hits:
        # Prefer 'deadline' tag if present, else last emitted summary
        chosen = next((m for m in reversed(zc_hits) if m.group(1) == "deadline"), zc_hits[-1])
        frames = int(chosen.group(2))
        in_place = int(chosen.group(3))
        zc_last = {
            "tag": chosen.group(1),
            "frames": frames,
            "in_place": in_place,
            "in_place_pct": round(100.0 * in_place / frames, 1) if frames > 0 else 0.0,
            "fence_wait_avg_us": int(chosen.group(4)),
            "fence_wait_max_us": int(chosen.group(5)),
            "fence_timeouts": int(chosen.group(6)),
            "fence_mode": int(chosen.group(7)),
            "fence_saved": int(chosen.group(8)),
            "latch_wait_avg_us": int(chosen.group(9)),
            "latch_wait_max_us": int(chosen.group(10)),
            "latch_timeouts": int(chosen.group(11)),
        }

    live_hits = list(
        re.finditer(
            r"PONG FENCE live ([^:\r\n]+):\s+observed=(\d+)\s+submitted=(\d+)\s+retired=(\d+)",
            full_text,
        )
    )
    live_cp = None
    if live_hits:
        lm = live_hits[-1]
        sub, ret = int(lm.group(3)), int(lm.group(4))
        live_cp = {
            "when": lm.group(1).strip(),
            "observed": int(lm.group(2)),
            "submitted": sub,
            "retired": ret,
            "all_retired": (int(lm.group(2)) == 1 and sub == ret),
        }

    snap_hits = list(
        re.finditer(
            r"PONG FENCE (?!live\b|timeouts\b|age\b)([^:\r\n]+):\s+waits (\d+) timeouts (\d+),"
            r"[^\r\n]*?wait snapshot submitted (\d+) completed (\d+)",
            full_text,
        )
    )
    wait_snapshot = None
    if snap_hits:
        sm = snap_hits[-1]
        wait_snapshot = {
            "when": sm.group(1).strip(),
            "waits": int(sm.group(2)),
            "raw_timeouts": int(sm.group(3)),
            "snapshot_submitted": int(sm.group(4)),
            "snapshot_completed": int(sm.group(5)),
        }

    kind_hits = list(
        re.finditer(
            r"PONG FENCE timeouts by requested wait ([^:\r\n]+):\s+"
            r"none (\d+), <=1 ms (\d+), <=20 ms (\d+), longer (\d+)",
            full_text,
        )
    )
    real_wait_timeouts = None
    zero_wait_polls = None
    if kind_hits:
        km = kind_hits[-1]
        zero_wait_polls = int(km.group(2))
        real_wait_timeouts = int(km.group(3)) + int(km.group(4)) + int(km.group(5))

    frames_5s = [
        int(x) for x in re.findall(r"MiniIOMobileFramebuffer:\s+(\d+) frames in 5\d\d\d ms", full_text)
    ]
    return {
        "zc": zc_last,
        "live_cp": live_cp,
        "wait_snapshot": wait_snapshot,
        "zero_wait_poll_timeouts": zero_wait_polls,
        "real_wait_timeouts": real_wait_timeouts,
        "slot_none_free": full_text.count("canvas slot NONE FREE"),
        "frames_5s_windows": len(frames_5s),
        "frames_5s_median": _median(frames_5s),
        "frames_5s_p90": _p90(frames_5s),
    }


def _extract_dcvs(console_text: str) -> dict[str, Any]:
    dcvs_re = re.compile(
        r"PONG GPU DCVS:\s+busy (\d+)%, level (\d+) \((\d+) MHz\), "
        r"% of 10 s at levels 3/6/9/11/13: (\d+)/(\d+)/(\d+)/(\d+)/(\d+), "
        r"(\d+) changes, (\d+) failed, boosts touch (\d+) wake (\d+)"
    )
    rows = [tuple(int(g) for g in m.groups()) for m in dcvs_re.finditer(console_text)]
    gpu_summary: dict[str, Any] | None = None
    if rows:
        n = len(rows)
        gpu_summary = {
            "samples": n,
            "busy_median_pct": _median([r[0] for r in rows]),
            "busy_p90_pct": _p90([r[0] for r in rows]),
            "mhz_median": _median([r[2] for r in rows]),
            "mhz_max": max(r[2] for r in rows),
            "residency_mean_pct": {
                "L3": round(sum(r[3] for r in rows) / n, 1),
                "L6": round(sum(r[4] for r in rows) / n, 1),
                "L9": round(sum(r[5] for r in rows) / n, 1),
                "L11": round(sum(r[6] for r in rows) / n, 1),
                "L13": round(sum(r[7] for r in rows) / n, 1),
            },
            "total_changes": rows[-1][8],
            "failed_transitions": max(r[9] for r in rows),
            "touch_boosts": rows[-1][10],
            "wake_boosts": rows[-1][11],
        }

    cpu_rows = re.findall(
        r"Pong CPU:\s+load 30s busy% ([\d ]+) clock (\d+)/(\d+)/(\d+) MHz",
        console_text,
    )
    cpu_summary = None
    if cpu_rows:
        mean_busies = []
        for busy_s, _, _, _ in cpu_rows:
            vals = [int(v) for v in busy_s.split()]
            if vals:
                mean_busies.append(sum(vals) / len(vals))
        cpu_summary = {
            "windows_30s": len(cpu_rows),
            "avg_core_busy_median_pct": _median(mean_busies),
            "cluster_mhz_median": [
                _median([int(r[1]) for r in cpu_rows]),
                _median([int(r[2]) for r in cpu_rows]),
                _median([int(r[3]) for r in cpu_rows]),
            ],
        }
    return {"gpu": gpu_summary, "cpu": cpu_summary}


def _extract_wifi(console_text: str) -> dict[str, Any]:
    rt_re = re.compile(
        r"PongWifi:\s+runtime state=(\d+) scans=(\d+) BSS=(\d+) frames=(\d+)"
        r"(?: MSI=(\d+))?(?: receiver=([0-9a-fA-F]+))?(?: dma-mib=(\d+))?"
    )
    rt_hits = list(rt_re.finditer(console_text))
    mhi_re = re.compile(
        r"PongWifi:\s+MHI dev_state (-?\d+) pm (0x[0-9a-fA-F]+) M0 (\d+) M2 (\d+) M3 (\d+) "
        r"dev_wake (-?\d+) pending (\d+) wake_set (\d+)"
    )
    mhi_hits = list(mhi_re.finditer(console_text))
    keys_hits = list(
        re.finditer(
            r"wifi:\s+keys installed [^\r\n]*?\(tx acked (\d+), not acked (\d+), dropped (\d+)",
            console_text,
        )
    )
    https_hits = list(
        re.finditer(r"Pong WiFi18:\s+HTTPS test PASS status=(2\d\d) bytes=(\d+) error=0", console_text)
    )
    dhcp_hits = re.findall(r"wifi-net:\s+in arp (\d+) ip4 (\d+) dhcp (\d+)", console_text)
    dhcp_link_re = re.compile(
        r"wifi-net:\s+dhcp\s+link#(\d+)\s+(\S+)\s+first-out\s+(\d+)\s+out\s+(\d+)\s+"
        r"\(discover\s+(\d+)\s+request\s+(\d+)\)\s+in\s+offer\s+(\d+)\s+nak\s+(\d+)\s+"
        r"ack-after\s+(\d+)\s+ms"
    )
    dhcp_links: dict[int, dict[str, Any]] = {}
    lost_discover_link_ids: set[int] = set()
    seen_dhcp_sigs: set[tuple[int, str, int, int]] = set()
    dhcp_summary_repeat_lines = 0
    for dm in dhcp_link_re.finditer(console_text):
        lid = int(dm.group(1))
        status = dm.group(2)
        if lid == 0 and status == "pending" and int(dm.group(4)) == 0:
            continue
        disc = int(dm.group(5))
        req = int(dm.group(6))
        ack_ms = int(dm.group(9))
        sig = (lid, status, disc, ack_ms)
        if sig in seen_dhcp_sigs:
            dhcp_summary_repeat_lines += 1
        else:
            seen_dhcp_sigs.add(sig)
        if status == "lost-discover":
            lost_discover_link_ids.add(lid)
        dhcp_links[lid] = {
            "link": lid,
            "status": status,
            "discover_tx": disc,
            "request_tx": req,
            "offer_rx": int(dm.group(7)),
            "nak_rx": int(dm.group(8)),
            "ack_after_ms": ack_ms,
        }

    err_lines = len(
        re.findall(
            r"PongWifi\[[34]\]:|PongWifi:\s+(?:ath11k start failed=|owned SMMU fault=|association test FAIL)",
            console_text,
        )
    )

    ack_ms_max = max((v["ack_after_ms"] for v in dhcp_links.values() if v["ack_after_ms"] > 0), default=None)
    if ack_ms_max is None:
        dhcp_tier = None
    elif ack_ms_max <= 4000:
        dhcp_tier = "direct_fast"
    elif ack_ms_max <= 15000:
        dhcp_tier = "backoff_ok"
    else:
        dhcp_tier = "slow_recovery"

    runtime_lost_links = sum(1 for lid in lost_discover_link_ids if lid > 1)
    out: dict[str, Any] = {
        "observed": bool(rt_hits or mhi_hits or https_hits or dhcp_hits or dhcp_links),
        "error_lines": err_lines,
        "https_2xx_count": len(https_hits),
        "https_rx_bytes": sum(int(m.group(2)) for m in https_hits),
        "dhcp_lost_discover_links": len(lost_discover_link_ids),
        "dhcp_boot_only_lost_discover": bool(lost_discover_link_ids and runtime_lost_links == 0 and lost_discover_link_ids == {1}),
        "dhcp_runtime_lost_discover_links": runtime_lost_links,
        "dhcp_summary_repeat_lines": dhcp_summary_repeat_lines,
        "dhcp_discover_tx_max": max((v["discover_tx"] for v in dhcp_links.values()), default=None),
        "dhcp_ack_after_ms": ack_ms_max,
        "dhcp_tier": dhcp_tier,
        "dhcp_status": dhcp_links[max(dhcp_links)]["status"] if dhcp_links else None,
    }
    if rt_hits:
        last = rt_hits[-1]
        out.update(
            {
                "last_state": int(last.group(1)),
                "scans": int(last.group(2)),
                "bss": int(last.group(3)),
                "rx_frames": int(last.group(4)),
                "msi_count": int(last.group(5)) if last.group(5) is not None else None,
                "dma_mib": int(last.group(7)) if last.group(7) is not None else None,
            }
        )
    if mhi_hits:
        lm = mhi_hits[-1]
        out["mhi"] = {
            "dev_state": int(lm.group(1)),
            "m0": int(lm.group(3)),
            "m2": int(lm.group(4)),
            "m3": int(lm.group(5)),
        }
    if keys_hits:
        tx_ack = sum(int(m.group(1)) for m in keys_hits)
        tx_nack = sum(int(m.group(2)) for m in keys_hits)
        tx_drop = sum(int(m.group(3)) for m in keys_hits)
        out["tx_key_stats"] = {"acked": tx_ack, "not_acked": tx_nack, "dropped": tx_drop}
    if dhcp_hits:
        out["dhcp_in"] = int(dhcp_hits[-1][2])
        out["ip4_in"] = int(dhcp_hits[-1][1])
    return out


def _extract_battery_and_thermal(console_text: str) -> dict[str, Any]:
    ev_re = re.compile(
        r"ZIZHAN_DISPLAY_POWER:\s+(?P<res>PASS|FAIL)\s+target=(?P<tgt>on|off)"
        r"|PongBattery:\s+(?P<pct>\d+)%\s+(?P<mv>\d+)mV\s+(?P<ma>-?\d+)mA\s+"
        r"temp\s+(?P<temp>-?\d+)\s+flags\s+0x\w+\s+usb\s+(?P<usb>-?\d+)"
        r"(?:[^\r\n]*?\bin\s+(?P<vin>-?\d+)mV\s+(?P<iin>-?\d+)mA)?"
    )
    disp_state = "on"
    since_trans = 0
    cur_buckets: dict[str, list[int]] = collections.defaultdict(list)
    mw_buckets: dict[str, list[int]] = collections.defaultdict(list)
    socs: list[int] = []
    batt_temps_raw: list[int] = []

    for m in ev_re.finditer(console_text):
        if m.group("res"):
            if m.group("res") == "PASS":
                disp_state = m.group("tgt")
                since_trans = 0
            continue
        pct = int(m.group("pct"))
        mv = int(m.group("mv"))
        ma = int(m.group("ma"))
        temp_raw = int(m.group("temp"))
        usb = int(m.group("usb"))
        socs.append(pct)
        batt_temps_raw.append(temp_raw)
        since_trans += 1
        key = f"display_{disp_state}_usb_{usb}"
        # Drop the very first immediate post-transition reading when multiple samples exist in window
        cur_buckets[key].append(ma)
        if m.group("vin") is not None:
            vin = int(m.group("vin"))
            iin = int(m.group("iin"))
            mw = (mv * (-ma)) // 1000 + ((vin * iin) // 1000 if vin > 0 and iin > 0 else 0)
            mw_buckets[key].append(mw)

    steady: dict[str, Any] = {}
    for key in sorted(cur_buckets):
        c_list = cur_buckets[key]
        trimmed_c = c_list[1:] if len(c_list) >= 4 else c_list
        entry: dict[str, Any] = {
            "samples": len(c_list),
            "steady_ma_median": _median(trimmed_c),
            "steady_ma_p90": _p90(trimmed_c),
        }
        if key in mw_buckets:
            p_list = mw_buckets[key]
            trimmed_p = p_list[1:] if len(p_list) >= 4 else p_list
            entry["steady_mw_median"] = _median(trimmed_p)
            entry["steady_mw_p90"] = _p90(trimmed_p)
        steady[key] = entry

    sleep_batt = [
        (int(ma), int(mw))
        for ma, mw in re.findall(
            r"ZIZHAN_SLEEP_BATT:[^\r\n]*?\bdeep_sleep_ma=(\d+)\s+deep_sleep_mw=(\d+)",
            console_text,
        )
    ]
    therm_summaries = [
        (int(c), int(g), int(cc), int(gc))
        for c, g, cc, gc in re.findall(
            r"ZIZHAN_THERMAL:\s+summary\s+max_cpu=(\d+)\s+max_gpu=(\d+)\s+cap=(\d+)/(\d+)",
            console_text,
        )
    ]
    therm_samples = [
        (int(c), int(g))
        for c, g in re.findall(
            r"ZIZHAN_THERMAL:\s+sample\b[^\r\n]*?\bmax_cpu=(\d+)\s+max_gpu=(\d+)[^\r\n]*?\breason=NONE",
            console_text,
        )
    ]

    max_cpu_c: float | None = None
    max_gpu_c: float | None = None
    capped_windows = 0
    cpu_mc_vals: list[int] = []
    gpu_mc_vals: list[int] = []
    if therm_summaries:
        cpu_mc_vals.extend(r[0] for r in therm_summaries)
        gpu_mc_vals.extend(r[1] for r in therm_summaries)
        capped_windows = sum(1 for r in therm_summaries if r[2] > 0 or r[3] > 0)
    if therm_samples:
        cpu_mc_vals.extend(r[0] for r in therm_samples)
        gpu_mc_vals.extend(r[1] for r in therm_samples)
    if cpu_mc_vals:
        max_cpu_c = round(max(cpu_mc_vals) / 1000.0, 1)
    if gpu_mc_vals:
        max_gpu_c = round(max(gpu_mc_vals) / 1000.0, 1)

    batt_temp_c_max: float | None = None
    if batt_temps_raw:
        raw_hi = max(batt_temps_raw)
        # PongBattery reports 0.01 C (e.g. 2870 = 28.70 C) on Xiaomi FG, or 0.1 C if < 1000
        batt_temp_c_max = round(raw_hi / 100.0 if raw_hi >= 1000 else raw_hi / 10.0, 2)

    return {
        "soc_start_pct": socs[0] if socs else None,
        "soc_end_pct": socs[-1] if socs else None,
        "batt_temp_max_c": batt_temp_c_max,
        "steady_buckets": steady,
        "deep_sleep_mw_median": _median([x[1] for x in sleep_batt]),
        "deep_sleep_ma_median": _median([x[0] for x in sleep_batt]),
        "tsens_max_cpu_c": max_cpu_c,
        "tsens_max_gpu_c": max_gpu_c,
        "thermal_capped_windows": capped_windows,
        "thermal_total_windows": len(therm_summaries),
    }


def _extract_sleep(console_text: str) -> dict[str, Any]:
    woke_re = re.compile(
        r"ZIZHAN_SLEEP:\s+WOKE\s+source=(\S+)\s+intid=(\d+)\s+asleep_ms=(\d+)\s+"
        r"entries=(\d+)\s+ticks=(\d+)\s+wdt_pings=(\d+)\s+spurious=(\d+)\s+"
        r"masked=(\d+)\s+cpu_off_fail=(\d+)"
    )
    wokes = list(woke_re.finditer(console_text))
    asleep_list = [int(m.group(3)) for m in wokes]
    cpu_off_fails = sum(int(m.group(9)) for m in wokes)
    spurious_tot = sum(int(m.group(7)) for m in wokes)
    masked_tot = sum(int(m.group(8)) for m in wokes)
    wdt_pings_tot = sum(int(m.group(6)) for m in wokes)

    offline_rows = re.findall(
        r"ZIZHAN_CPU_OFFLINE:\s+display (off|on) -> (exit|start) cpus([^\r\n]*?) offline_mask=(\w+) in (\d+) ms",
        console_text,
    )
    offline_failed = sum(1 for r in offline_rows if re.search(r"\d+:(?!0\b)-?\d+", r[2]))
    exit_ms = [int(r[4]) for r in offline_rows if r[1] == "exit"]
    start_ms = [int(r[4]) for r in offline_rows if r[1] == "start"]

    will_sleeps = len(re.findall(r"ZIZHAN_SLEEP:\s+WILL_SLEEP\b", console_text))
    sync_boosts = len(re.findall(r"ZIZHAN_STANDBY_BW:\s+sleep-sync-boost\b", console_text))

    trans_re = re.compile(
        r"(?:\[System Event\]\s+\[(\d+)\]\s+\[INFO\]\s+\[Subsystem:\s+iopmrd\]\s+"
        r"\[Event:\s+(Start|Finish) Power State Trans\.\]\s+\(ON_STATE->SLEEP_STATE,[^\r\n]*?\bgen\s+(\d+),)"
        r"|(ZIZHAN_SLEEP:\s+(?:ABORTED|WILL_NOT_SLEEP)\b|PMRD:\s+platform sleep cancelled)"
    )
    pending_start: dict[int, int] = {}
    trans_durations_s: list[float] = []
    aborted_count = 0
    for m in trans_re.finditer(console_text):
        if m.group(4):
            aborted_count += 1
            if pending_start:
                latest_gen = max(pending_start)
                pending_start.pop(latest_gen, None)
            continue
        tick = int(m.group(1))
        kind = m.group(2)
        gen = int(m.group(3))
        if kind == "Start":
            pending_start[gen] = tick
        elif kind == "Finish" and gen in pending_start:
            dt = tick - pending_start.pop(gen)
            if dt >= 0:
                trans_durations_s.append(round(dt / 19_200_000.0, 3))

    pmrd_hang: dict[str, Any] = {}
    rd_m = re.search(
        r"PMRD_HANG_RD:\s+phase=(0x[0-9a-fA-F]+)\s+traceData=(0x[0-9a-fA-F]+)\s+powerState=(\d+)\s+"
        r"diskSync=(\d+)\s+diskSyncMs=(\d+)\s+willNotifyStage=(\d+)\s+willNotifyMs=(\d+)",
        console_text,
    )
    if rd_m:
        pmrd_hang["rd"] = {
            "phase": rd_m.group(1),
            "trace_data": rd_m.group(2),
            "power_state": int(rd_m.group(3)),
            "disk_sync": int(rd_m.group(4)),
            "disk_sync_ms": int(rd_m.group(5)),
            "will_notify_stage": int(rd_m.group(6)),
            "will_notify_ms": int(rd_m.group(7)),
        }
    svc_m = re.search(
        r"PMRD_HANG_SVC:\s+me=(\S+)\s+state=(\d+)\s+drvCall=(0x[0-9a-fA-F]+)\s+drvBusy=(\d+)\s+"
        r"pendingAcks=(\d+)\s+calloutSvc=(\S+)\s+calloutDrv=(\S+)\s+calloutReason=(0x[0-9a-fA-F]+)\s+calloutMs=(\d+)",
        console_text,
    )
    if svc_m:
        pmrd_hang["svc"] = {
            "me": svc_m.group(1),
            "state": int(svc_m.group(2)),
            "drv_call": svc_m.group(3),
            "drv_busy": int(svc_m.group(4)),
            "pending_acks": int(svc_m.group(5)),
            "callout_svc": svc_m.group(6),
            "callout_drv": svc_m.group(7),
            "callout_reason": svc_m.group(8),
            "callout_ms": int(svc_m.group(9)),
        }
    susp_m = re.search(
        r"PMRD_HANG_SUSPEND:\s+active=(\d+)\s+count=(\d+)\s+pid=(-?\d+)\s+name=(\S+)\s+elapsed_ms=(\d+)",
        console_text,
    )
    if susp_m:
        pmrd_hang["suspend"] = {
            "active": int(susp_m.group(1)),
            "count": int(susp_m.group(2)),
            "pid": int(susp_m.group(3)),
            "name": susp_m.group(4),
            "elapsed_ms": int(susp_m.group(5)),
        }
    blocked_list = []
    for bm in re.finditer(
        r"PMRD_HANG_BLOCKED\[\d+/\d+\]:\s+name=(\S+)\s+state=(\d+)\s+drvCall=(0x[0-9a-fA-F]+)\s+"
        r"drvBusy=(\d+)\s+pendingAcks=(\d+)",
        console_text,
    ):
        blocked_list.append({
            "name": bm.group(1),
            "state": int(bm.group(2)),
            "drv_call": bm.group(3),
            "drv_busy": int(bm.group(4)),
            "pending_acks": int(bm.group(5)),
        })
    if blocked_list:
        pmrd_hang["blocked"] = blocked_list

    slow_events = [
        m.group(1).strip()
        for m in re.finditer(r"ZIZHAN_PMRD_SLOW:\s+([^\r\n]+)", console_text)
    ]

    return {
        "wake_count": len(wokes),
        "will_sleep_count": will_sleeps,
        "sleep_aborted_count": aborted_count,
        "sleep_sync_boost_count": sync_boosts,
        "sleep_trans_count": len(trans_durations_s),
        "sleep_trans_unfinished": len(pending_start),
        "sleep_trans_max_s": max(trans_durations_s) if trans_durations_s else 0.0,
        "sleep_trans_over_5s": sum(1 for d in trans_durations_s if d >= 5.0),
        "pmrd_hang": pmrd_hang or None,
        "pmrd_slow_events": slow_events,
        "asleep_ms_total": sum(asleep_list),
        "asleep_ms_max": max(asleep_list) if asleep_list else 0,
        "wdt_pings_total": wdt_pings_tot,
        "spurious_total": spurious_tot,
        "masked_total": masked_tot,
        "cpu_off_fail": cpu_off_fails,
        "cpu_offline_transitions": len(offline_rows),
        "cpu_offline_failed": offline_failed,
        "cpu_exit_median_ms": _median(exit_ms),
        "cpu_start_median_ms": _median(start_ms),
    }


def _extract_compat_guards(console_text: str) -> dict[str, Any]:
    """Extract Carbon R1/R2, DU-121 & DU-122 daily-use compatibility guard telemetry."""
    photos_slots = len(re.findall(r"Photos MTLDevice limits guard installed on ", console_text))
    photos_patched = len(re.findall(r"MTLDevice limits patched maxTex2D=16384x16384", console_text))
    photos_zero_ctx = len(re.findall(r"Photos PXCreateContext size=0\.000x0\.000", console_text))
    photos_vk_guards = len(re.findall(r"Photos VisionKit/MPS guard installed on ", console_text))
    ipc_nonfatal = len(re.findall(r"Pong UI guard:[^\r\n]*\bfatal=0\b", console_text))
    ipc_fatal = len(re.findall(r"Pong UI guard:[^\r\n]*\bfatal=1\b", console_text))

    video_matches = list(
        re.finditer(
            r"ZIZHAN_COMPAT_VIDEO:\s+ok=(\d+)\s+codec=(\S+)\s+frames=(\d+)\s+bytes=(\d+)\s+"
            r"tracks=(\d+)\s+dur=([0-9.]+)\s+photos_ok=(\d+)",
            console_text,
        )
    )
    sw_video_ok = 0
    sw_video_codec: str | None = None
    sw_video_photos_ok = 0
    if video_matches:
        last_v = video_matches[-1]
        sw_video_ok = int(last_v.group(1))
        sw_video_codec = last_v.group(2)
        sw_video_photos_ok = int(last_v.group(7))

    probe5_status = "ABSENT"
    if re.search(r"ZIZHAN_VPU_PROBE5:\s+PASS\b", console_text):
        probe5_status = "PASS"
    elif re.search(r"ZIZHAN_VPU_PROBE5:\s+FAIL\b", console_text):
        probe5_status = "FAIL"
    else:
        steps = re.findall(r"ZIZHAN_VPU_PROBE5:\s+STEP\s+(\S+)", console_text)
        if steps:
            probe5_status = f"STEP:{steps[-1]}"

    return {
        "photos_mtl_guard_slots": photos_slots,
        "photos_mtl_limits_patched": photos_patched,
        "photos_zero_ctx_hits": photos_zero_ctx,
        "photos_vk_mps_guards": photos_vk_guards,
        "ipc_3p_guard_nonfatal": ipc_nonfatal,
        "ipc_3p_guard_fatal": ipc_fatal,
        "sw_video_record_ok": sw_video_ok,
        "sw_video_record_codec": sw_video_codec,
        "sw_video_record_photos_ok": sw_video_photos_ok,
        "vpu_probe5_status": probe5_status,
    }


def _extract_vpu(console_text: str) -> dict[str, Any]:
    pm_off_hits = list(
        re.finditer(
            r"ZIZHAN_VPU_SERVICE:\s+PM_OFF\s+ons=(\d+)\s+offs=(\d+)\s+auto=(\d+)\s+"
            r"sleep=(\d+)\s+pas_x0=(-?\d+)\s+fsr=(0x[0-9a-fA-F]+)\s+q=(-?\d+)",
            console_text,
        )
    )
    h1080_hits = list(
        re.finditer(
            r"ZIZHAN_VT_BENCH18:\s+H264_1080P_DONE\b[^\r\n]*?\bp50_us=(\d+)\s+p90_us=(\d+)\s+fps=([\d.]+)",
            console_text,
        )
    )
    e1080_hits = list(
        re.finditer(
            r"ZIZHAN_VT_BENCH18:\s+HEVC_1080P_DONE\b[^\r\n]*?\bp50_us=(\d+)\s+p90_us=(\d+)\s+fps=([\d.]+)",
            console_text,
        )
    )
    vt_pass_hits = list(
        re.finditer(
            r"ZIZHAN_VT_BENCH18:\s+PASS\b[^\r\n]*?\bzc_frames=(\d+)\s+bounce_frames=(\d+)"
            r"[^\r\n]*?\bons=(\d+)\s+offs=(\d+)\s+auto_offs=(\d+)\s+pas_x0=(-?\d+)"
            r"[^\r\n]*?\bquarantine=(\d+)",
            console_text,
        )
    )
    vt_fail = bool(re.search(r"ZIZHAN_VT_BENCH18:\s+FAIL\b", console_text))
    vt_skip = bool(re.search(r"ZIZHAN_VT_BENCH18:\s+SKIP\b", console_text))
    enc_hits = list(
        re.finditer(
            r"ZIZHAN_VT_ENC_BENCH18:\s+(?:H264_1080P_DONE|PASS)\b[^\r\n]*?\bfps=([\d.]+)",
            console_text,
        )
    )

    quarantine_vals = [int(m.group(7)) for m in pm_off_hits] + [int(m.group(7)) for m in vt_pass_hits]
    for qm in re.finditer(r"ZIZHAN_(?:VPU|VT)[A-Z0-9_]*:[^\r\n]*?\bquarantine=(\d+)", console_text):
        quarantine_vals.append(int(qm.group(1)))

    verdict = "ABSENT"
    if vt_fail:
        verdict = "FAIL"
    elif vt_pass_hits:
        verdict = "PASS"
    elif vt_skip:
        verdict = "SKIP"
    elif pm_off_hits:
        verdict = "SERVICE_ONLY"

    out: dict[str, Any] = {
        "vt_verdict": verdict,
        "quarantine_max": max(quarantine_vals) if quarantine_vals else 0,
        "pm_offs": int(pm_off_hits[-1].group(2)) if pm_off_hits else 0,
        "auto_offs": int(pm_off_hits[-1].group(3)) if pm_off_hits else 0,
        "pas_x0_failures": sum(1 for m in pm_off_hits if int(m.group(5)) != 0),
        "zc_frames": int(vt_pass_hits[-1].group(1)) if vt_pass_hits else None,
        "bounce_frames": int(vt_pass_hits[-1].group(2)) if vt_pass_hits else None,
        "h264_1080p_fps": float(h1080_hits[-1].group(3)) if h1080_hits else None,
        "h264_1080p_p50_us": int(h1080_hits[-1].group(1)) if h1080_hits else None,
        "h264_1080p_p90_us": int(h1080_hits[-1].group(2)) if h1080_hits else None,
        "hevc_1080p_fps": float(e1080_hits[-1].group(3)) if e1080_hits else None,
        "hevc_1080p_p50_us": int(e1080_hits[-1].group(1)) if e1080_hits else None,
        "hevc_1080p_p90_us": int(e1080_hits[-1].group(2)) if e1080_hits else None,
        "enc_1080p_fps": float(enc_hits[-1].group(1)) if enc_hits else None,
    }
    return out


CORE_DAEMON_GROUP = (
    r"(?:com\.apple\.(?:backboardd|SpringBoard|locationd|analyticsd|runningboardd|"
    r"mediaserverd|audiomxd|WindowServer|powerd|thermalmonitord|wifid|bluetoothd|"
    r"timed|configd|UserEventAgent|installd|containermanagerd|lsd|tccd|securityd|"
    r"mediaremoted)|UIKitApplication:com\.apple\.Spotlight)"
)
CORE_THROTTLE_GROUP = (
    r"com\.apple\.(?:backboardd|SpringBoard|locationd|analyticsd|runningboardd|"
    r"mediaserverd|audiomxd|WindowServer|wifid|bluetoothd|timed|configd|UserEventAgent)"
)
DHCP_LINK_STALL_RE = re.compile(
    r"wifi-net:\s+dhcp\s+link#(?P<link>[1-9]\d*)\s+(?P<status>\S+)\s+first-out\s+\d+\s+out\s+\d+\s+"
    r"\(discover\s+(?P<disc>\d+)\s+request\s+\d+\)\s+in\s+offer\s+\d+\s+nak\s+\d+\s+"
    r"ack-after\s+(?P<ack>\d+)\s+ms"
)


TELEMETRY_DAEMON_RE = re.compile(
    r"com\.apple\.(?:analyticsd|audioanalyticsd|awdd|osanalyticshelper)\b"
)


def _extract_redlines(
    lines: list[str],
    allow_jetsam_proc: str | None = None,
    allow_daemon_crash: str | None = None,
) -> dict[str, Any]:
    allow_rx = re.compile(allow_jetsam_proc) if allow_jetsam_proc else None
    allow_daemon_rx = re.compile(allow_daemon_crash) if allow_daemon_crash else None
    rules: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("panic", re.compile(r"panic\(cpu \d+|Debugger called:|Invalid kernel stack pointer")),
        ("serror", re.compile(r"\bSError\b|Asynchronous SError|Unhandled implementation")),
        (
            "data_abort",
            re.compile(r"Kernel data abort|\bData Abort\b|synchronous exception[^\r\n]*\bESR\b"),
        ),
        ("vmfault", re.compile(r"\bVMFAULT\b|pong_panel_map_error")),
        (
            "smmu_fault",
            re.compile(
                r"SMMU FAULT|owned SMMU fault=|SMMU quarantine|"
                r"ZIZHAN_[A-Z0-9_]+:[^\r\n]*\b(?:quarantine=[1-9]\d*|q=[1-9]\d*)\b"
            ),
        ),
        (
            "irq_storm",
            re.compile(r"IRQ storm|empty-IRQ storm persisted|\bA2HWD\b|watchdog_fired=[1-9]"),
        ),
        (
            "jetsam",
            re.compile(
                r"JETSAM_REASON_\w+|memorystatus_kill_top_process|"
                r"memorystatus:\s+killing_specific_process|"
                r"killed process \S+[^\r\n]*\[jetsam\]|"
                r"exceeded mem limit:[^\r\n]*\((?:fatal|InactiveHard|ActiveHard)\)"
            ),
        ),
        (
            "watchdog",
            re.compile(
                r"(?:kernel|userspace|WDT|Gunyah|hardware)\s+watchdog timeout|"
                r"watchdogd[^\r\n]*watchdog timeout|\b0x8badf00d\b|"
                r"Spinlock timeout|TLB invalidation IPI timeout|\bNMIPI\b|"
                r"firmware initialization exceeded deadline|"
                r"ZIZHAN_DEBUGD:\s+SpringBoard trial timed out"
            ),
        ),
        (
            "core_daemon_crash",
            re.compile(
                rf"com\.apple\.xpc\.launchd\|[^\r\n]*\b{CORE_DAEMON_GROUP}\b[^\r\n]*"
                r"\bexited due to SIG(?:ABRT|SEGV|BUS|ILL|TRAP|SYS|FPE)\b"
            ),
        ),
        (
            "launchd_throttle",
            re.compile(
                rf"com\.apple\.xpc\.launchd\|[^\r\n]*\b{CORE_THROTTLE_GROUP}\b[^\r\n]*"
                r"Pushing respawn out by \d+ seconds"
            ),
        ),
        (
            "objc_uncaught_exc",
            re.compile(
                r"\*\*\*\s+Terminating app due to uncaught exception\b|"
                r"libc\+\+abi:\s+terminating due to uncaught exception\b"
            ),
        ),
        ("wifi_dhcp_stall", DHCP_LINK_STALL_RE),
        (
            "audio_hal_bindfs_failed",
            re.compile(
                r"Pong init:\s+Darwin24 board HAL view\s+"
                r"(?:result=(?:-[1-9]\d*|[1-9]\d*)\b|result=0\s+errno=[1-9]\d*\b)"
            ),
        ),
    )

    categories: dict[str, Any] = {}
    total_hits = 0
    ui_core_crash_hits = 0
    telemetry_bg_crash_hits = 0
    telemetry_bg_throttle_hits = 0
    telemetry_bg_samples: list[dict[str, Any]] = []
    for cat, rx in rules:
        cat_hits: list[dict[str, Any]] = []
        last_objc_term_line = -100
        seen_dhcp_stalls: set[tuple[int, str, int, int]] = set()
        for idx, raw_line in enumerate(lines, 1):
            m = rx.search(raw_line)
            if not m:
                continue
            if cat == "jetsam" and allow_rx and allow_rx.search(raw_line):
                continue
            if cat in ("core_daemon_crash", "launchd_throttle") and allow_daemon_rx and allow_daemon_rx.search(raw_line):
                continue
            if cat == "objc_uncaught_exc":
                if "Terminating app due to uncaught exception" in raw_line:
                    last_objc_term_line = idx
                elif idx - last_objc_term_line <= 8:
                    # Pair `libc++abi: terminating` directly following `*** Terminating app` as one crash
                    continue
            if cat == "wifi_dhcp_stall":
                lid = int(m.group("link"))
                status = m.group("status")
                disc = int(m.group("disc"))
                ack = int(m.group("ack"))
                # Severe stall redline: ack > 10s or >=5 lost DHCP discovers; milder lost-discover surfaces as warning
                if not (ack > 10000 or (status == "lost-discover" and disc >= 5)):
                    continue
                sig = (lid, status, disc, ack)
                if sig in seen_dhcp_stalls:
                    continue
                seen_dhcp_stalls.add(sig)
            if cat == "core_daemon_crash":
                if TELEMETRY_DAEMON_RE.search(raw_line):
                    telemetry_bg_crash_hits += 1
                    if len(telemetry_bg_samples) < 5:
                        telemetry_bg_samples.append({"line": idx, "kind": cat, "text": scrub_text(raw_line.strip())[:220]})
                    continue
                ui_core_crash_hits += 1
            elif cat == "launchd_throttle":
                if TELEMETRY_DAEMON_RE.search(raw_line):
                    telemetry_bg_throttle_hits += 1
                    if len(telemetry_bg_samples) < 5:
                        telemetry_bg_samples.append({"line": idx, "kind": cat, "text": scrub_text(raw_line.strip())[:220]})
                    continue
            cat_hits.append({"line": idx, "text": scrub_text(raw_line.strip())[:220]})
        total_hits += len(cat_hits)
        categories[cat] = {
            "count": len(cat_hits),
            "first_line": cat_hits[0]["line"] if cat_hits else None,
            "samples": cat_hits[:5],
        }

    soft_watermarks = sum(
        1 for ln in lines if "exceeded mem limit:" in ln and "(non-fatal)" in ln
    )
    return {
        "verdict": "PASS" if total_hits == 0 else "FAIL",
        "total_redline_hits": total_hits,
        "non_fatal_soft_watermarks": soft_watermarks,
        "daemon_crash_breakdown": {
            "ui_core_hits": ui_core_crash_hits,
            "telemetry_bg_hits": telemetry_bg_crash_hits,
            "telemetry_bg_throttle_hits": telemetry_bg_throttle_hits,
            "telemetry_bg_non_blocking": True,
            "telemetry_bg_samples": telemetry_bg_samples,
        },
        "categories": categories,
    }


def _extract_top_emitters(lines: Sequence[str], top_n: int = 8) -> list[dict[str, Any]]:
    """DU-75: Rank top klog emitters by byte share to surface ramoops spam sources."""
    line_cnt: dict[str, int] = {}
    byte_cnt: dict[str, int] = {}
    total_bytes = 0
    launchd_re = re.compile(r"com\.apple\.xpc\.launchd\|[^\r\n]*?\(([^)\[]+)")
    nslog_re = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+\s+([^\s\[:]+)\[")
    for ln in lines:
        sz = len(ln) + 1
        total_bytes += sz
        if "com.apple.lskdd" in ln:
            key = "launchd:com.apple.lskdd"
        elif "com.apple.wifip2pd" in ln:
            key = "launchd:com.apple.wifip2pd"
        elif "com.apple.spaceattributiond" in ln:
            key = "launchd:com.apple.spaceattributiond"
        elif "MessagesBlastDoorService" in ln:
            key = "launchd:MessagesBlastDoorService"
        elif "WiFiUsageApplicationSession" in ln:
            key = "wifid:WiFiUsageApplicationSession"
        elif "native-metal: no device answer" in ln:
            key = "Turnip:native-metal"
        elif "PongWifi" in ln:
            key = "kernel:PongWifi"
        elif "ZIZHAN_SLPI:" in ln:
            key = "kernel:ZIZHAN_SLPI"
        elif "PONG GPU DCVS:" in ln:
            key = "kernel:PONG_GPU_DCVS"
        elif "PONG GPU BO:" in ln:
            key = "kernel:PONG_GPU_BO"
        elif "com.apple.xpc.launchd|" in ln:
            m = launchd_re.search(ln)
            key = "launchd:" + (m.group(1).strip() if m else "other")
        else:
            nm = nslog_re.match(ln)
            if nm:
                key = "nslog:" + nm.group(1)
            else:
                key = ln.split(":", 1)[0].strip()[:36] or "blank"
        line_cnt[key] = line_cnt.get(key, 0) + 1
        byte_cnt[key] = byte_cnt.get(key, 0) + sz
    ranked = sorted(byte_cnt.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
    return [
        {
            "source": k,
            "bytes": b,
            "lines": line_cnt[k],
            "pct": round(100.0 * b / total_bytes, 1) if total_bytes > 0 else 0.0,
        }
        for k, b in ranked
    ]


def _detect_clock_jump_s(lines: list[str]) -> int | None:
    """Detect the largest wall-clock step observed in launchd timestamps (seconds)."""
    ts_re = re.compile(r"com\.apple\.xpc\.launchd\|(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\.\d+")
    prev_ts: float | None = None
    max_jump = 0.0
    for ln in lines:
        m = ts_re.search(ln)
        if not m:
            continue
        try:
            cur = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            continue
        if prev_ts is not None:
            delta = abs(cur - prev_ts)
            if delta > max_jump:
                max_jump = delta
        prev_ts = cur
    return int(round(max_jump)) if max_jump >= 60.0 else None


def _extract_gpu_surface_anomalies(console_text: str) -> dict[str, Any]:
    """DU-401 / Phase 84: Detect Metal GPU window OOM (incl. 64/128/256 MiB windows), MiniIOSurface failures, and nil MTLArchitecture."""
    oom_re = re.compile(r"\b([A-Za-z0-9_.-]+)\[\d+:\d+\]\s+native-metal:[^\r\n]*?OutOfMemory\(Device\)")
    oom_procs: list[str] = []
    prefixed_oom_count = 0
    for m in oom_re.finditer(console_text):
        prefixed_oom_count += 1
        p = m.group(1)
        if p not in oom_procs:
            oom_procs.append(p)
    # Count all native-metal OutOfMemory(Device) occurrences (both prefixed and unprefixed)
    total_oom_count = len(re.findall(r"native-metal:[^\r\n]*?OutOfMemory\(Device\)", console_text))
    oom_count = max(prefixed_oom_count, total_oom_count)

    near_oom_re = re.compile(
        r"PONG ADRENO:\s+client\s+(\S+)\s+closed\s+slot\s+(\d+)\s+peak\s+(\d+)\s+of\s+(\d+)\s+MiB"
    )
    window_64m_near_oom: list[dict[str, Any]] = []
    window_near_oom: list[dict[str, Any]] = []
    for m in near_oom_re.finditer(console_text):
        peak = int(m.group(3))
        cap = int(m.group(4))
        if cap > 0:
            margin = max(8, cap // 16)
            if peak >= cap - margin:
                entry = {
                    "client": m.group(1),
                    "slot": int(m.group(2)),
                    "peak_mib": peak,
                    "window_mib": cap,
                }
                window_near_oom.append(entry)
                if cap <= 64 and peak >= cap - 8:
                    window_64m_near_oom.append(entry)

    ms_re = re.compile(
        r"MiniIOSurface:\s+create failed\s+(0x[0-9a-fA-F]+):\s+(\d+)x(\d+)\s+format\s+(0x[0-9a-fA-F]+)"
    )
    minisurf_failures: list[dict[str, Any]] = []
    minisurf_zero_dim_rejected = 0
    for m in ms_re.finditer(console_text):
        w_val = int(m.group(2))
        h_val = int(m.group(3))
        if w_val == 0 and h_val == 0:
            # DU-513: Legitimate kernel rejection of 0x0 surface requests is not an XNU 0057 1D bug.
            minisurf_zero_dim_rejected += 1
            continue
        minisurf_failures.append({
            "ret": m.group(1),
            "width": w_val,
            "height": h_val,
            "format": m.group(4),
        })

    mtl_arch_nil_count = len(re.findall(r"Target device architecture is nil", console_text))
    mps_guard_installed = len(re.findall(r"MPSKernel initWithDevice:\s+guard installed", console_text))
    mps_init_blocked = len(
        re.findall(r"MPSKernel initWithDevice:\s+blocked unsupported Metal device", console_text)
    )
    mps_assert_re = re.compile(r"MPSKernel\.mm:\d+:\s+failed assertion|Failed to get MPSDevice\.")
    mps_assert_abort_count = sum(1 for ln in console_text.splitlines() if mps_assert_re.search(ln))
    return {
        "metal_oom_count": oom_count,
        "metal_oom_procs": oom_procs,
        "window_64m_near_oom": window_64m_near_oom,
        "window_near_oom": window_near_oom,
        "minisurf_create_failed": minisurf_failures,
        "minisurf_zero_dim_rejected": minisurf_zero_dim_rejected,
        "mtl_arch_nil_count": mtl_arch_nil_count,
        "mps_guard_installed": mps_guard_installed,
        "mps_init_blocked": mps_init_blocked,
        "mps_assert_abort_count": mps_assert_abort_count,
    }


def _extract_slpi_vrr(console_text: str) -> dict[str, Any]:
    """Extract SLPI 7-sensor streaming status, VirtualHID gyro/compass telemetry, and PONG VRR switch counts (DU-321/DU-547/DU-718)."""
    slpi_lines = re.findall(r"ZIZHAN_SLPI:\s+([^\r\n]+)", console_text)
    slpi_ready = any("RUNNING" in s or "READY" in s or "sensors=" in s for s in slpi_lines)
    slpi_benign_re = re.compile(r"\b(?:err|error|errors)=(?:0|none)\b|\bno_err\b", re.I)
    slpi_err_re = re.compile(r"\b(?:FAIL|FAILED|ERR|ERROR|TIMEOUT)\b", re.I)
    slpi_errors = sum(1 for s in slpi_lines if slpi_err_re.search(slpi_benign_re.sub("", s)))
    vrr_enabled = bool(re.search(r"PONG VRR:\s+(?:opt-in\s+)?enabled\b", console_text))
    vrr_target_re = re.compile(
        r"PONG VRR:\s+target=(\d+)\s+res=(\d+)\s+cur=(\d+)\s+to60=(\d+)\s+to120=(\d+)\s+skips=(\d+)\s+q=(\d+)"
    )
    vrr_target_hits = list(vrr_target_re.finditer(console_text))
    vrr_to60_max = max((int(m.group(4)) for m in vrr_target_hits), default=0)
    vrr_to120_max = max((int(m.group(5)) for m in vrr_target_hits), default=0)
    vrr_skips_max = max((int(m.group(6)) for m in vrr_target_hits), default=0)
    vrr_res_errors = sum(1 for m in vrr_target_hits if int(m.group(2)) != 0)
    vrr_quarantines = sum(1 for m in vrr_target_hits if int(m.group(7)) != 0)
    vrr_legacy_switches = re.findall(r"PONG VRR:[^\r\n]*?(?:switch|rate|hz|->)[^\r\n]*", console_text, re.I)
    vrr_legacy_errors = sum(
        1 for ln in vrr_legacy_switches if re.search(r"\bres=[1-9]|\bskips=[1-9]|fail|err", ln, re.I)
    )
    vrr_events = len(vrr_target_hits) + len(vrr_legacy_switches)
    vrr_errors = vrr_res_errors + vrr_quarantines + (1 if vrr_skips_max > 0 else 0) + vrr_legacy_errors
    hid_gyro_opened = bool(re.search(r"Zizhan sensors HID:[^\r\n]*\bgyro opened\b", console_text))
    hid_compass_opened = bool(re.search(r"Zizhan sensors HID:[^\r\n]*\bcompass opened\b", console_text))
    hid_gyro_samples = len(re.findall(r"Zizhan sensors HID:\s+gyro\s+-?\d", console_text))
    hid_compass_samples = len(re.findall(r"Zizhan sensors HID:\s+compass\s+-?\d", console_text))
    hid_compass_typed_mode = bool(
        re.search(r"zizhan_hid_gyro_mag=2\b|Zizhan sensors HID:[^\r\n]*(?:compass_type=2|CreateCompassEventWithType|typed compass)", console_text)
    )
    cm_acc_counts = [int(m) for m in re.findall(r"ZIZHAN_COMPAT_SENSORS(?:40_P1)?:[^\r\n]*\bacc=(\d+)\b", console_text)]
    cm_gyr_counts = [int(m) for m in re.findall(r"ZIZHAN_COMPAT_SENSORS(?:40_P1)?:[^\r\n]*\bgyr=(\d+)\b", console_text)]
    cm_mag_counts = [int(m) for m in re.findall(r"ZIZHAN_COMPAT_SENSORS(?:40_P1)?:[^\r\n]*\bmag=(\d+)\b", console_text)]
    cm_dm_counts = [int(m) for m in re.findall(r"ZIZHAN_COMPAT_SENSORS(?:40_P1)?:[^\r\n]*\bdm=(\d+)\b", console_text)]
    cm_post_resumed = False
    for m_s40 in re.finditer(
        r"ZIZHAN_COMPAT_SENSORS40:\s+ok=(\d+)\s+sec=\d+\s+p1=\d+/\d+/\d+/\d+\s+tot=(\d+)/(\d+)/(\d+)/(\d+)\s+post_resumed=(\d+)",
        console_text,
    ):
        cm_acc_counts.append(int(m_s40.group(2)))
        cm_gyr_counts.append(int(m_s40.group(3)))
        cm_mag_counts.append(int(m_s40.group(4)))
        cm_dm_counts.append(int(m_s40.group(5)))
        if int(m_s40.group(6)) != 0:
            cm_post_resumed = True
    return {
        "slpi_lines": len(slpi_lines),
        "slpi_ready": slpi_ready,
        "slpi_errors": slpi_errors,
        "vrr_enabled": vrr_enabled,
        "vrr_target_events": len(vrr_target_hits),
        "vrr_to60_max": vrr_to60_max,
        "vrr_to120_max": vrr_to120_max,
        "vrr_skips_max": vrr_skips_max,
        "vrr_res_errors": vrr_res_errors,
        "vrr_quarantines": vrr_quarantines,
        "vrr_events": vrr_events,
        "vrr_errors": vrr_errors,
        "hid_gyro_opened": hid_gyro_opened,
        "hid_compass_opened": hid_compass_opened,
        "hid_gyro_samples": hid_gyro_samples,
        "hid_compass_samples": hid_compass_samples,
        "hid_compass_typed_mode": hid_compass_typed_mode,
        "coremotion_acc_max": max(cm_acc_counts) if cm_acc_counts else 0,
        "coremotion_gyr_max": max(cm_gyr_counts) if cm_gyr_counts else 0,
        "coremotion_mag_max": max(cm_mag_counts) if cm_mag_counts else 0,
        "coremotion_dm_max": max(cm_dm_counts) if cm_dm_counts else 0,
        "coremotion_post_resumed": cm_post_resumed,
    }


def _extract_camera_imx766(console_text: str) -> dict[str, Any]:
    """Extract IMX766 CSID_0 RDI0 / IFE_0 WM24 diagnostics (incl. Carbon R4 IFE0_DIAG3) and OV13B10 fallback telemetry."""
    diag_lines = re.findall(r"ZIZHAN_CAM_STREAM:\s+IMX766\s+DIAG[^\r\n]*", console_text)
    ife_lines = re.findall(r"ZIZHAN_CAM_STREAM:\s+IMX766\s+IFE0_DIAG[23]?[^\r\n]*", console_text)
    diag3_lines = re.findall(r"ZIZHAN_CAM_STREAM:\s+IMX766\s+IFE0_DIAG3[^\r\n]*", console_text)
    rup_done_seen = False
    err_pix_count_seen = False
    for ln in diag_lines:
        m = re.search(r"\brdi0=0x([0-9a-fA-F]+)\b", ln)
        if m:
            rv = int(m.group(1), 16)
            if rv & 0x800000:
                rup_done_seen = True
            if rv & 0x2000:
                err_pix_count_seen = True
    fifo_pop_seen = False
    cur_addr_nonzero = False
    buf_done_seen = False
    dram_words_nonzero = False
    for ln in ife_lines:
        mf = re.search(r"\bfifo=0x([0-9a-fA-F]+)\b", ln)
        if mf and int(mf.group(1), 16) in (0, 1):
            fifo_pop_seen = True
        mc = re.search(r"\bcur_addr=0x([0-9a-fA-F]+)", ln)
        if mc and int(mc.group(1), 16) != 0:
            cur_addr_nonzero = True
        mbd = re.search(r"\b(?:bd|buf_done)=0x([0-9a-fA-F]+)\b", ln)
        if mbd and int(mbd.group(1), 16) != 0:
            buf_done_seen = True
        ms0 = re.search(r"\bs0=(?:0x)?([0-9a-fA-F]+)/(?:0x)?([0-9a-fA-F]+)/(?:0x)?([0-9a-fA-F]+)\b", ln)
        if ms0 and any(int(g, 16) != 0 for g in ms0.groups()):
            dram_words_nonzero = True
    locked_ife0 = bool(re.search(r"IMX766 C-PHY LOCKED[^\r\n]*\bife0=1\b", console_text))
    if locked_ife0:
        buf_done_seen = True
    fallback_count = len(re.findall(r"IMX766 CSIPHY0[^\r\n]*fallback to OV13B10", console_text))
    raw10_modes = [int(x) for x in re.findall(r"ZIZHAN_CAM_STREAM:\s+raw10_mode=(\d+)", console_text)]
    isp_hw1 = re.findall(r"ZIZHAN_CAM_ISP:\s+req=\d+\s+hw=1\s+raw10=(\d+)\s+isp_us=(\d+)", console_text)
    isp_hw1_raw10_frames = sum(1 for r10, _ in isp_hw1 if int(r10) != 0)
    isp_hw1_us = sorted(int(us) for _, us in isp_hw1)
    isp_hw1_us_p50 = isp_hw1_us[len(isp_hw1_us) // 2] if isp_hw1_us else 0
    af_locks = re.findall(r"ZIZHAN_CAM_AF:\s+LOCKED\s+dac=(\d+)[^\r\n]*discarded=(\d+)", console_text)
    closed_hw1 = re.findall(r"ZIZHAN_CAM_STREAM:\s+CLOSED\s+want_pos=\d+\s+hw_pos=1\s+frames=(\d+)\s+loops=(\d+)", console_text)
    metal_ready = re.findall(
        r"METAL_ISP\s+READY\s+dev=([^\r\n]+?)\s+out=(\d+)x(\d+)\s+post=(\d+)(?:\s+mode=([a-z0-9_]+))?(?:\s+warmup_us=(\d+))?",
        console_text,
    )
    metal_modes = [m[4] for m in metal_ready if m[4]]
    metal_warmup_us = [int(m[5]) for m in metal_ready if m[5]]
    metal_frames = re.findall(r"METAL_ISP\s+frame#(\d+)\s+metal_us=(\d+)", console_text)
    metal_us_vals = sorted(int(us) for _, us in metal_frames)
    metal_us_p50 = metal_us_vals[len(metal_us_vals) // 2] if metal_us_vals else 0
    metal_us_p90 = _p90(metal_us_vals) if metal_us_vals else 0
    photo_exif_hits = [int(x) for x in re.findall(r"PHOTO_EXIF\s+ori=(\d+)", console_text)]
    audio_retry_matches = re.findall(
        r"ZIZHAN_AUDIO_SESSION:\s+(\S+)\s+retry_activate2?\b[^\r\n]*->\s*ok=(\d+)",
        console_text,
    )
    audio_retry_total = len(audio_retry_matches)
    audio_retry_ok = sum(1 for _, ok in audio_retry_matches if int(ok) == 1)
    audio_retry_procs = sorted({proc for proc, _ in audio_retry_matches})
    return {
        "imx766_diag_count": len(diag_lines),
        "imx766_ife0_diag_count": len(ife_lines),
        "imx766_diag3_count": len(diag3_lines),
        "imx766_rup_done_seen": rup_done_seen,
        "imx766_err_pix_count_seen": err_pix_count_seen,
        "imx766_fifo_pop_seen": fifo_pop_seen,
        "imx766_cur_addr_nonzero": cur_addr_nonzero,
        "imx766_buf_done_seen": buf_done_seen,
        "imx766_dram_words_nonzero": dram_words_nonzero,
        "imx766_locked_ife0": locked_ife0,
        "ov13b10_fallback_count": fallback_count,
        "imx766_raw10_mode_max": max(raw10_modes) if raw10_modes else 0,
        "imx766_isp_samples": len(isp_hw1),
        "imx766_raw10_frames": isp_hw1_raw10_frames,
        "imx766_isp_us_p50": isp_hw1_us_p50,
        "imx766_af_locked_count": len(af_locks),
        "imx766_af_discarded_max": max((int(d) for _, d in af_locks), default=0),
        "imx766_closed_frames_max": max((int(f) for f, _ in closed_hw1), default=0),
        "metal_isp_modes": metal_modes,
        "metal_isp_buf2_seen": "buf2" in metal_modes,
        "metal_isp_warmup_us_max": max(metal_warmup_us) if metal_warmup_us else 0,
        "metal_isp_frames_logged": len(metal_frames),
        "metal_isp_us_p50": metal_us_p50,
        "metal_isp_us_p90": metal_us_p90,
        "phase57_photo_exif_hits": len(photo_exif_hits),
        "phase57_photo_exif_orientations": sorted(set(photo_exif_hits)),
        "phase57_audio_retry_hits": audio_retry_total,
        "phase57_audio_retry_ok": audio_retry_ok,
        "phase57_audio_retry_procs": audio_retry_procs,
    }


def _extract_outer_native(console_text: str) -> dict[str, Any]:
    """Extract O-1/O-2/O-3 native 1080x2520 outer display & 1:1 outer touch telemetry."""
    reg_m = re.search(r"ZIZHAN_OUTER_NATIVE:\s+REGISTERED[^\r\n]*zizhan_outer_native=(\d+)", console_text)
    mode_registered = int(reg_m.group(1)) if reg_m else 0
    timing_pub = len(re.findall(r"O-3 single TimingElement published", console_text))
    soft_reload = len(re.findall(r"O-3 soft-reload backboardd", console_text))
    o2_registered = "O-2 secondary dispext0 registered" in console_text
    o2_swaps = [int(x) for x in re.findall(r"O-2 dispext0 swap #(\d+)", console_text)]
    o2_hotplug = len(re.findall(r"O-2 dispext0 hotplug\b", console_text))
    o2_set_dev = [int(x) for x in re.findall(r"O-2 dispext0 SetDisplayDevice idx=(\d+)", console_text)]
    o2_digital_ack = len(re.findall(r"O-2 dispext0 SetDigitalOutMode ack", console_text))
    o2_external0_seen = bool(re.search(r'\bexternal-0\b', console_text))
    o2_dest_rects: list[str] = []
    for x, y, w, h in re.findall(
        r"(?:O-2 dispext0 swap #\d+|ZIZHAN_OUTER_NATIVE:\s+frame\s+#\d+)[^\r\n]*\bdst=(-?\d+),(-?\d+)\s+(\d+)x(\d+)",
        console_text,
    ):
        rect = f"{{{x},{y},{w},{h}}}"
        if rect not in o2_dest_rects:
            o2_dest_rects.append(rect)
    for x, y, w, h in re.findall(r"SWAP_DEST=\{(-?\d+),(-?\d+),(\d+),(\d+)\}", console_text):
        rect = f"{{{x},{y},{w},{h}}}"
        if rect not in o2_dest_rects:
            o2_dest_rects.append(rect)
    frame_nums = [int(x) for x in re.findall(r"ZIZHAN_OUTER_NATIVE:\s+frame\s+#(\d+)", console_text)]
    touch_down_hits = re.findall(r"ZIZHAN_OUTER_TOUCH_LIVE:\s+DOWN\s+events=(\d+)\s+posted=(\d+)", console_text)
    touch_events = sum(int(e) for e, _ in touch_down_hits)
    touch_posted = sum(int(p) for _, p in touch_down_hits)
    return {
        "mode_registered": mode_registered,
        "o2_dispext0_registered": o2_registered,
        "o2_dispext0_swap_max": max(o2_swaps) if o2_swaps else 0,
        "o2_hotplug_count": o2_hotplug,
        "o2_set_display_device_indices": o2_set_dev,
        "o2_set_display_device_idx2_seen": 2 in o2_set_dev,
        "o2_digital_out_mode_acks": o2_digital_ack,
        "o2_external0_seen": o2_external0_seen,
        "o2_swap_dest_rects": o2_dest_rects,
        "o2_centered_clone_dest_seen": "{0,781,1080,958}" in o2_dest_rects,
        "o2_full_panel_dest_seen": "{0,0,1080,2520}" in o2_dest_rects,
        "o3_timing_published_count": timing_pub,
        "o3_soft_reload_count": soft_reload,
        "native_frame_max": max(frame_nums) if frame_nums else 0,
        "native_frame_log_lines": len(frame_nums),
        "outer_touch_down_events": touch_events,
        "outer_touch_down_posted": touch_posted,
    }


def _extract_audio_hal(console_text: str, ring_wrapped: bool) -> dict[str, Any]:
    """Phase 93 / 97C: Audit Darwin24 board HAL bindfs mount, ZizhanAudio HAL routing, prewarm, and start probe telemetry."""
    bindfs_re = re.compile(
        r"Pong init:\s+Darwin24 board HAL view\s+result=(-?\d+)\s+errno=(\d+)"
    )
    bindfs_hits = list(bindfs_re.finditer(console_text))
    bindfs_observed = len(bindfs_hits) > 0
    bindfs_result = int(bindfs_hits[-1].group(1)) if bindfs_hits else None
    bindfs_errno = int(bindfs_hits[-1].group(2)) if bindfs_hits else None
    bindfs_failed = any(
        int(m.group(1)) != 0 or int(m.group(2)) != 0 for m in bindfs_hits
    )
    factory_count = len(
        re.findall(r"ZizhanAudio HAL:\s+AudioServerPlugIn factory accepted\b", console_text)
    )
    factory_accepted = factory_count > 0
    audiomxd_observed = bool(re.search(r"\baudiomxd\[|com\.apple\.audiomxd\b", console_text))
    has_early_boot = bool((not ring_wrapped) or bindfs_observed)
    audio_hal_not_loaded = bool(
        has_early_boot
        and (not bindfs_failed)
        and (not factory_accepted)
        and (bindfs_observed or audiomxd_observed)
    )
    routing_hits = re.findall(
        r"ZizhanAudio HAL:\s+routing mode=([A-Za-z0-9_.-]+)",
        console_text,
    )
    routing_mode = routing_hits[-1] if routing_hits else None

    prewarm_stripped_re = re.compile(
        r"ZIZHAN_AUDIO_SESSION:[^\r\n]*\b(?:"
        r"prewarm_stripped=0x[0-9a-fA-F]+->0x[0-9a-fA-F]+"
        r"|opts=0x20000000->0x[0-9a-fA-F]+"
        r")\b",
        re.I,
    )
    prewarm_stripped_count = len(prewarm_stripped_re.findall(console_text))
    prewarm_skipped_count = len(
        re.findall(r"ZIZHAN_AUDIO_SESSION:[^\r\n]*\bskipped_prewarm=1\b", console_text)
    )

    start_probe_re = re.compile(
        r"ZIZHAN_AUDIO_START_PROBE:\s+(?P<proc>\S+)\s+fn=(?P<fn>\S+)\s+"
        r"rc=(?P<rc>-?\d+)(?:\s+\(0x[0-9a-fA-F]+\))?\s+dt_ms=(?P<dt_ms>\d+)"
        r"(?:\s+avas_active=(?P<avas>\d+))?"
    )
    start_probe_hits = list(start_probe_re.finditer(console_text))
    start_probe_total = len(start_probe_hits)
    start_probe_err_66681_count = sum(
        1 for m in start_probe_hits if int(m.group("rc")) == -66681
    )
    start_probe_max_dt_ms = (
        max(int(m.group("dt_ms")) for m in start_probe_hits)
        if start_probe_hits
        else None
    )

    if bindfs_failed:
        status = "BINDFS_FAILED"
    elif factory_accepted:
        status = "OK"
    elif audio_hal_not_loaded:
        status = "NOT_LOADED"
    elif ring_wrapped:
        status = "UNKNOWN_RING_WRAPPED"
    else:
        status = "ABSENT"
    return {
        "status": status,
        "bindfs_observed": bindfs_observed,
        "bindfs_result": bindfs_result,
        "bindfs_errno": bindfs_errno,
        "bindfs_failed": bindfs_failed,
        "factory_accepted_count": factory_count,
        "factory_accepted": factory_accepted,
        "has_early_boot": has_early_boot,
        "audiomxd_observed": audiomxd_observed,
        "audio_hal_not_loaded": audio_hal_not_loaded,
        "routing_mode": routing_mode,
        "prewarm_stripped_count": prewarm_stripped_count,
        "prewarm_skipped_count": prewarm_skipped_count,
        "start_probe_total": start_probe_total,
        "start_probe_err_66681_count": start_probe_err_66681_count,
        "start_probe_max_dt_ms": start_probe_max_dt_ms,
    }


def analyze_klog(
    raw_bytes: bytes,
    label: str = "klog",
    allow_jetsam_proc: str | None = None,
    allow_daemon_crash: str | None = None,
    require_audio_hal: bool = False,
    strict_compositor_stall: bool = False,
) -> dict[str, Any]:
    """Parse one `klog` byte buffer into the canonical 8-dimension doctor report."""
    digest = hashlib.sha256(raw_bytes).hexdigest()
    raw_text = _normalize_klog_text(raw_bytes.decode("latin-1", errors="replace"))
    if not raw_bytes or not raw_text.strip():
        return {
            "schema": SCHEMA,
            "label": label,
            "bytes": len(raw_bytes),
            "sha256": digest,
            "overall_verdict": "FAIL",
            "error": "empty_or_whitespace_klog",
            "warnings": [],
            "redlines": {"verdict": "FAIL", "total_redline_hits": 0, "categories": {}},
        }

    split = split_xnulog_zones(raw_text)
    console_all = split["console"]
    diag_text = split["diag"]
    if not console_all.strip():
        return {
            "schema": SCHEMA,
            "label": label,
            "bytes": len(raw_bytes),
            "sha256": digest,
            "overall_verdict": "FAIL",
            "error": "empty_console_zone",
            "warnings": [],
            "redlines": {"verdict": "FAIL", "total_redline_hits": 0, "categories": {}},
        }
    all_lines = console_all.splitlines()

    # Slice to the last cold-boot boundary if multiple boots exist in console.
    # Anchor at line start so a panic dump's "Kernel version: Darwin Kernel Version ..." line
    # never falsely slices away the pre-panic boot log.
    boot_starts = [i for i, ln in enumerate(all_lines) if ln.lstrip().startswith("Darwin Kernel Version")]
    prior_panics = 0
    if boot_starts:
        start_idx = boot_starts[-1]
        prev_boot = boot_starts[-2] if len(boot_starts) >= 2 else -1
        lookback = max(prev_boot + 1, start_idx - 32)
        for pre_i in range(lookback, start_idx):
            if "pong ram:" in all_lines[pre_i].lower() or "darwinboot" in all_lines[pre_i].lower():
                start_idx = pre_i
                break
        if start_idx > 0:
            prior_panics = sum(1 for ln in all_lines[:start_idx] if "panic(cpu " in ln)
        cur_lines = all_lines[start_idx:]
        ring_wrapped = False
    else:
        cur_lines = all_lines
        ring_wrapped = True

    cur_console = "\n".join(cur_lines)
    combined_for_gpu = cur_console + ("\n" + diag_text if diag_text else "")

    boot = _extract_boot_milestones(cur_lines, ring_wrapped)
    boot["clock_jump_max_s"] = _detect_clock_jump_s(cur_lines)
    gpu_fence = _extract_gpu_fence(combined_for_gpu)
    dcvs = _extract_dcvs(cur_console)
    wifi = _extract_wifi(cur_console)
    batt = _extract_battery_and_thermal(cur_console)
    sleep = _extract_sleep(cur_console)
    vpu = _extract_vpu(cur_console)
    redlines = _extract_redlines(
        cur_lines,
        allow_jetsam_proc=allow_jetsam_proc,
        allow_daemon_crash=allow_daemon_crash,
    )

    warnings: list[str] = []
    if wifi.get("dhcp_lost_discover_links", 0) > 0:
        if wifi.get("dhcp_boot_only_lost_discover"):
            warnings.append(
                f"Wi-Fi DHCP 仅开机 link#1 单次 lost-discover（运行期二次断连=0, "
                f"周期摘要重复={wifi.get('dhcp_summary_repeat_lines', 0)}, "
                f"discover_max={wifi.get('dhcp_discover_tx_max')}, ack_after={wifi.get('dhcp_ack_after_ms')} ms）"
            )
        else:
            warnings.append(
                f"Wi-Fi DHCP 发生 lost-discover（links={wifi['dhcp_lost_discover_links']}, "
                f"runtime_links={wifi.get('dhcp_runtime_lost_discover_links', 0)}, "
                f"discover_max={wifi.get('dhcp_discover_tx_max')}, ack_after={wifi.get('dhcp_ack_after_ms')} ms）"
            )
    elif (wifi.get("dhcp_ack_after_ms") or 0) > 5000:
        warnings.append(f"Wi-Fi DHCP 确认偏慢（ack_after={wifi.get('dhcp_ack_after_ms')} ms > 5000 ms）")
    if (boot.get("clock_jump_max_s") or 0) >= 3600:
        warnings.append(
            f"检测到大幅墙钟跳变（{boot['clock_jump_max_s']} s，常见于构建时钟到 NTP 同步），注意核查传感器/CoreMotion 稳定性"
        )
    if (sleep.get("will_sleep_count") or 0) >= 30:
        warnings.append(
            f"检测到高频自动睡眠震荡（will_sleep_count={sleep['will_sleep_count']} >= 30），"
            "请确认长稳轮次保持亮屏或已启用 ZizhanAutosleepGuard（DU-155）防 IOPMrootDomain 竞态"
        )
    if (sleep.get("sleep_trans_max_s") or 0.0) >= 5.0 or (sleep.get("sleep_trans_unfinished") or 0) > 0:
        warnings.append(
            f"检测到 ON_STATE->SLEEP_STATE 落盘延迟偏高/未完成（max_s={sleep.get('sleep_trans_max_s')}, "
            f"over_5s={sleep.get('sleep_trans_over_5s')}, unfinished={sleep.get('sleep_trans_unfinished')}, "
            f"sync_boost={sleep.get('sleep_sync_boost_count')}），请核查 DU-616 RPMh 深睡降频后移（gpu-v22+）"
        )

    gpu_anomalies = _extract_gpu_surface_anomalies(cur_console)
    if (
        gpu_anomalies["metal_oom_count"] > 0
        or gpu_anomalies["window_64m_near_oom"]
        or gpu_anomalies.get("window_near_oom")
    ):
        warnings.append(
            f"检测到 Metal GPU 窗口显存耗尽/逼近上限（oom={gpu_anomalies['metal_oom_count']}, "
            f"procs={gpu_anomalies['metal_oom_procs']}, near_64m={len(gpu_anomalies['window_64m_near_oom'])}, "
            f"near_any={len(gpu_anomalies.get('window_near_oom') or [])}），"
            "请核查 ZizhanGpuWindows KindHeavy 双 256 MiB 槽位分配（slots 3-4）"
        )
    if gpu_anomalies["minisurf_create_failed"]:
        first_ms = gpu_anomalies["minisurf_create_failed"][0]
        warnings.append(
            f"检测到 MiniIOSurface 创建失败（count={len(gpu_anomalies['minisurf_create_failed'])}, "
            f"first={first_ms['width']}x{first_ms['height']} {first_ms['format']} {first_ms['ret']}），"
            "若为 height==1 线性缓冲请核查 XNU 0057 1D 宽度补丁"
        )
    if gpu_anomalies["mtl_arch_nil_count"] > 0:
        warnings.append(
            f"检测到 MTLLoader `Target device architecture is nil` 断言（count={gpu_anomalies['mtl_arch_nil_count']}），"
            "请核查 NativeBridgeMetalFrontend NBDevice -architecture 修复"
        )
    if gpu_anomalies.get("mps_assert_abort_count", 0) > 0:
        warnings.append(
            f"检测到 MetalPerformanceShaders `Failed to get MPSDevice` 断言（count={gpu_anomalies['mps_assert_abort_count']}），"
            "请核查 DU-565 全局 MPSKernel initWithDevice: 守卫（zizhan_mps_guard!=0）"
        )
    bd = redlines.get("daemon_crash_breakdown") if isinstance(redlines, dict) else {}
    if isinstance(bd, dict):
        tb_crashes = int(bd.get("telemetry_bg_hits") or 0)
        tb_throttles = int(bd.get("telemetry_bg_throttle_hits") or 0)
        if tb_crashes > 0 or tb_throttles > 0:
            warnings.append(
                f"检测到 Apple 后台遥测守护进程非交互异常（telemetry_bg crash={tb_crashes}, "
                f"throttle={tb_throttles}，如 analyticsd；已单独记录，不计入主链路阻断红线）"
            )

    audio_hal = _extract_audio_hal(cur_console, ring_wrapped)
    if audio_hal["bindfs_failed"]:
        warnings.append(
            f"audio_hal_bindfs_failed: Pong init Darwin24 board HAL view 挂载失败"
            f"（result={audio_hal['bindfs_result']}, errno={audio_hal['bindfs_errno']}）；"
            "请核查 /pong/init 是否缺失 com.apple.private.bindfs-allow 权限，切勿将无声误归因为 C2"
        )
    elif audio_hal["audio_hal_not_loaded"] or (
        require_audio_hal and audio_hal["has_early_boot"] and not audio_hal["factory_accepted"]
    ):
        warnings.append(
            "audio_hal_not_loaded: 无环绕/含早启日志中未命中 `ZizhanAudio HAL: AudioServerPlugIn factory accepted`，"
            "ZizhanAudio.driver 未加载；请先核查 /pong/init 权限与 /pong/audio-hal18"
        )
    if audio_hal["start_probe_err_66681_count"] > 0:
        warnings.append(
            f"OBS-17/C2 诊断提示: 检测到 ZIZHAN_AUDIO_START_PROBE 出现 "
            f"kAudioQueueErr_CannotStart (-66681) 失败"
            f"（count={audio_hal['start_probe_err_66681_count']}/{audio_hal['start_probe_total']}, "
            f"max_dt_ms={audio_hal['start_probe_max_dt_ms']}, "
            f"routing_mode={audio_hal['routing_mode']}, "
            f"prewarm_stripped={audio_hal['prewarm_stripped_count']}, "
            f"prewarm_skipped={audio_hal['prewarm_skipped_count']}）；"
            "非阻断观测（不计入 13 项内核红线），排查指引：核查 mediaplaybackd prewarm 占线、"
            "AVAudioSession 激活态、AudioQueueStart 3s 超时与 ZizhanAudio HAL StartIO 链路"
        )

    compositor_stall = _extract_compositor_stall(combined_for_gpu)
    gpu_window_slots = _extract_gpu_window_slots(cur_console)
    compositor_stall["gate_failed"] = bool(strict_compositor_stall and compositor_stall["detected"])
    if compositor_stall["detected"]:
        warnings.append(
            f"compositor_stall: 检测到 backboardd 合成器停摆（Phase 98G 形态）——连续 "
            f"{compositor_stall['max_streak_frames']} 帧全部走 `mode 2 saved`、零新合成提交"
            f"（frames {compositor_stall['start_frame']}→{compositor_stall['end_frame']}）；"
            "屏幕将卡在最后一帧，请核查 backboardd/QuartzCore 是否死锁，"
            + ("本次已按 --strict-compositor-stall 判 FAIL" if strict_compositor_stall else "默认仅告警（加 --strict-compositor-stall 可升级为门禁）")
        )
    if gpu_window_slots["maps_status"] in ("LEGACY_256", "UNDERSIZED"):
        warnings.append(
            f"DU-176: Maps GPU 窗口仅 {gpu_window_slots['maps_window_mib']} MiB（期望 384 MiB），"
            "请核查 ZizhanGpuWindows 槽位表是否仍为旧 256 MiB 配置"
        )

    audio_hal_gate_failed = False
    if require_audio_hal:
        if audio_hal["bindfs_failed"]:
            audio_hal_gate_failed = True
            audio_hal["gate_failed"] = True
            audio_hal["gate_reason"] = "audio_hal_bindfs_failed"
        elif audio_hal["has_early_boot"] and not audio_hal["factory_accepted"]:
            audio_hal_gate_failed = True
            audio_hal["audio_hal_not_loaded"] = True
            audio_hal["status"] = "NOT_LOADED"
            audio_hal["gate_failed"] = True
            audio_hal["gate_reason"] = "audio_hal_not_loaded"
        else:
            audio_hal["gate_failed"] = False
            audio_hal["gate_reason"] = None

    if (
        sleep["cpu_off_fail"] > 0 or audio_hal_gate_failed or compositor_stall["gate_failed"]
    ) and redlines["verdict"] == "PASS":
        overall = "FAIL"
    else:
        overall = "PASS" if redlines["verdict"] == "PASS" else "FAIL"

    return {
        "schema": SCHEMA,
        "label": label,
        "bytes": len(raw_bytes),
        "lines": len(cur_lines),
        "sha256": digest,
        "xnulog_header": split["header"],
        "zones": split["zones_present"],
        "prior_boot_panics": prior_panics,
        "overall_verdict": overall,
        "warnings": warnings,
        "boot_milestones": boot,
        "audio_hal": audio_hal,
        "gpu_fence": gpu_fence,
        "compositor_stall": compositor_stall,
        "gpu_window_slots": gpu_window_slots,
        "gpu_bo_pool": _extract_gpu_bo_pool(combined_for_gpu),
        "dcvs": dcvs,
        "wifi": wifi,
        "battery_thermal": batt,
        "sleep": sleep,
        "vpu": vpu,
        "slpi_vrr": _extract_slpi_vrr(cur_console),
        "camera_imx766": _extract_camera_imx766(cur_console),
        "outer_native": _extract_outer_native(cur_console),
        "gpu_surface_anomalies": gpu_anomalies,
        "compat_guards": _extract_compat_guards(cur_console),
        "cloud_daemons": _extract_cloud_daemons(cur_console),
        "defaulton_profile_audit": _extract_defaulton_profile_audit(cur_console),
        "redlines": redlines,
        "top_emitters": _extract_top_emitters(cur_lines),
    }


def _extract_defaulton_profile_audit(console_text: str) -> dict[str, Any]:
    """DU-748: Audit Default-ON subsystem activation and Default-OFF safety guards from klog."""
    default_on = {
        "daily_profile_1": bool(re.search(r"ZIZHAN_DAILY:\s+profile=1\b", console_text)),
        "sleep_hook": bool(re.search(r"ArmCpu:\s+platform sleep hook installed", console_text)),
        "chg_ma_1500": bool(re.search(r"chg_ma=1500\b|fcc=(?:1500000|1450000)\b|PongBattery:[^\r\n]*\b1450mA\b", console_text)),
        "slpi_running": bool(re.search(r"ZIZHAN_SLPI:\s+RUNNING\b", console_text)),
        "hid_gyro_opened": bool(re.search(r"Zizhan sensors HID:[^\r\n]*\bgyro opened\b", console_text)),
        "bt_probe_mode4": bool(re.search(r"ZIZHAN_BT_PROBE:\s+RUNNING\s+mode=4\b", console_text)),
        "audio_service_capture": bool(re.search(r"ZIZHAN_AUDIO_SERVICE:\s+published[^\r\n]*capture=[1-9]\d*", console_text)),
        "audio_prm_daemon_silent": (
            bool(re.search(r"ZIZHAN_AUDIO_PRM:\s+RUNNING\b", console_text))
            and not bool(re.search(r"audio_output=1\b", console_text))
        ),
        "cam_stream_raw10": bool(re.search(r"ZIZHAN_CAM_STREAM:\s+registered[^\r\n]*raw10=1\b", console_text)),
        "panel_120hz_steady": bool(
            re.search(r"PONG PANEL:\s+timing switch to 120 Hz\b", console_text)
            and not re.search(r"PONG VRR:\s+(?:opt-in\s+)?enabled\b", console_text)
        ),
    }
    default_off_clean = {
        "no_ife0_locked": not bool(re.search(r"IMX766 C-PHY LOCKED ife0=1", console_text)),
        "no_gnss_running": not bool(re.search(r"ZIZHAN_GNSS:\s+RUNNING\b", console_text)),
        "no_mpss_running": not bool(re.search(r"ZIZHAN_MPSS:\s+RUNNING\b", console_text)),
        "no_audio_output_1": not bool(re.search(r"audio_output=1\b", console_text)),
        "no_typed_compass_2": not bool(re.search(r"zizhan_hid_gyro_mag=2\b|compass_type=2\b", console_text)),
        "no_vrr_default_on": not bool(re.search(r"PONG VRR:\s+(?:opt-in\s+)?enabled\b", console_text)),
        "no_als_autobright_spam": not bool(re.search(r"ZIZHAN_SLPI:\s+als-autobright\b", console_text)),
        "no_outer_native_default_on": not bool(re.search(r"ZIZHAN_OUTER_NATIVE:\s+REGISTERED\b", console_text)),
    }
    return {
        "default_on": default_on,
        "default_on_count": sum(1 for v in default_on.values() if v),
        "default_on_total": len(default_on),
        "default_off_clean": default_off_clean,
        "default_off_all_clean": all(default_off_clean.values()),
    }


CLOUD_DAEMONS_E1 = (
    "apsd",
    "akd",
    "cloudd",
    "accountsd",
    "amsaccountsd",
    "mobileactivationd",
    "identityservicesd",
    "fairplaydeviceidentityd",
)


COMPOSITOR_STALL_MIN_FRAMES = 1000


def _extract_compositor_stall(full_text: str) -> dict[str, Any]:
    """Phase 98G: detect backboardd compositor stall from cumulative `PONG ZC` summaries.

    Every `PONG ZC <tag>: frames F ... (timeouts T, mode 2 saved S)` line carries cumulative
    counters. An interval between two consecutive samples (same tag, counters monotonic) is
    "stalled" when `delta_saved == delta_frames > 0`: every scanned-out frame was re-shown via
    `mode 2 saved` and zero new composited commits arrived. Consecutive stalled intervals form a
    streak; a streak spanning >= COMPOSITOR_STALL_MIN_FRAMES frames is reported as a stall
    (Phase 98G 22:45 real fault: 6,848/6,848). Only mode 2 samples are considered, so the
    `mode 1 saved == frames` deadline summary of healthy runs never trips it.
    """
    zc_re = re.compile(
        r"PONG ZC (\S+):\s+frames (\d+) in-place \d+,\s+"
        r"fence wait avg \d+ max \d+ us \(timeouts \d+, mode (\d+) saved (\d+)\)"
    )
    series: dict[str, list[tuple[int, int]]] = {}
    samples = 0
    for m in zc_re.finditer(full_text):
        if int(m.group(3)) != 2:
            continue
        series.setdefault(m.group(1), []).append((int(m.group(2)), int(m.group(4))))
        samples += 1

    best = {"frames": 0, "start": None, "end": None, "saved": 0}
    streaks_over_threshold = 0
    max_saved_pct: float | None = None
    for hits in series.values():
        cur_frames = 0
        cur_saved = 0
        cur_start: int | None = None
        cur_end: int | None = None

        def _close() -> None:
            nonlocal streaks_over_threshold
            if cur_frames >= COMPOSITOR_STALL_MIN_FRAMES:
                streaks_over_threshold += 1
            if cur_frames > best["frames"]:
                best.update(frames=cur_frames, start=cur_start, end=cur_end, saved=cur_saved)

        prev: tuple[int, int] | None = None
        for fr, sv in hits:
            if prev is not None:
                d_f, d_s = fr - prev[0], sv - prev[1]
                if d_f > 0 and d_s == d_f:
                    if cur_frames == 0:
                        cur_start = prev[0]
                    cur_frames += d_f
                    cur_saved += d_s
                    cur_end = fr
                else:
                    _close()
                    cur_frames, cur_saved, cur_start, cur_end = 0, 0, None, None
            prev = (fr, sv)
        _close()
        if hits and hits[-1][0] > 0:
            pct = round(100.0 * hits[-1][1] / hits[-1][0], 1)
            max_saved_pct = pct if max_saved_pct is None else max(max_saved_pct, pct)

    detected = best["frames"] >= COMPOSITOR_STALL_MIN_FRAMES
    return {
        "detected": detected,
        "threshold_frames": COMPOSITOR_STALL_MIN_FRAMES,
        "samples": samples,
        "max_streak_frames": best["frames"],
        "max_streak_saved": best["saved"],
        "start_frame": best["start"] if best["frames"] > 0 else None,
        "end_frame": best["end"] if best["frames"] > 0 else None,
        "streaks_over_threshold": streaks_over_threshold,
        "cumulative_saved_pct_last": max_saved_pct,
    }


_DU176_CLIENT_KEYS = ("Maps", "backboardd", "Photos", "SBRendererService")


_LIVE_WM_RE = re.compile(
    r"PONG ADRENO:\s+client\s+(\S+)\s+slot\s+(\d+)\s+watermark\s+(\d+)%\s+"
    r"peak\s+(\d+)/(\d+)\s+MiB\s+live\s+(\d+)\s+MiB\s+live_peak\s+(\d+)\s+MiB\s+"
    r"objs\s+(\d+)/(\d+)\s+refused\s+(\d+)\s+last_req\s+(\d+)"
)
_LIVE_CLOSED_RE = re.compile(
    r"PONG ADRENO:\s+client\s+(\S+)\s+closed\s+slot\s+(\d+)\s+peak\s+(\d+)\s+of\s+(\d+)\s+MiB"
    r"\s+\(live_peak\s+(\d+)\s+MiB\s+objs_peak\s+(\d+)\s+refused\s+(\d+)\s+overflow\s+(\d+)\)"
)


def classify_live_window(window_mib: int | None, peak_mib: int | None, live_peak_mib: int | None) -> str:
    """Host Task #31: v65 `live_peak` vs address-range `peak` against the window size -> root-cause class."""
    if live_peak_mib is None:
        return "UNOBSERVED"
    if not window_mib or window_mib <= 0:
        return "UNOBSERVED"
    live_ratio = live_peak_mib / window_mib
    peak_ratio = (peak_mib or 0) / window_mib
    if live_ratio >= 0.80:
        return "TRUE_LIVE_DEMAND"
    if peak_ratio >= 0.80 and live_ratio <= 0.60:
        return "FRAGMENTATION_OR_DEFERRED_REAP"
    if peak_ratio >= 0.80:
        return "MIXED_PRESSURE"
    return "LOW_PRESSURE"


def _extract_live_window_probe(console_text: str) -> dict[str, Any]:
    """Host Task #31: parse v65 `watermark` lines and the extended `closed slot ... (live_peak ...)` tail.

    Legacy v63/v64 logs (no live data) yield `observed=False, clients={}, maps_diagnosis="UNOBSERVED"`.
    Per client the max of each metric over all samples/instances is kept (a client may open/close repeatedly).
    """
    raw: dict[str, dict[str, Any]] = {}

    def _ent(name: str, slot: int) -> dict[str, Any]:
        key = "Maps" if name.startswith("Maps") else name
        ent = raw.setdefault(key, {
            "slot": slot, "window_mib": 0, "peak_mib": 0, "live_peak_mib": None, "objs_peak": 0,
            "refused": 0, "overflow": 0, "watermarks": set(), "last_req_kib": None,
        })
        return ent

    def _bump(ent: dict[str, Any], slot: int, win: int, peak: int, live_peak: int, objs_peak: int, refused: int) -> None:
        if win >= ent["window_mib"]:
            ent["window_mib"] = win
            ent["slot"] = slot
        ent["peak_mib"] = max(ent["peak_mib"], peak)
        ent["live_peak_mib"] = live_peak if ent["live_peak_mib"] is None else max(ent["live_peak_mib"], live_peak)
        ent["objs_peak"] = max(ent["objs_peak"], objs_peak)
        ent["refused"] = max(ent["refused"], refused)

    for m in _LIVE_WM_RE.finditer(console_text):
        slot = int(m.group(2))
        ent = _ent(m.group(1), slot)
        _bump(ent, slot, int(m.group(5)), int(m.group(4)), int(m.group(7)), int(m.group(9)), int(m.group(10)))
        ent["watermarks"].add(int(m.group(3)))
        ent["last_req_kib"] = int(m.group(11))
    for m in _LIVE_CLOSED_RE.finditer(console_text):
        slot = int(m.group(2))
        ent = _ent(m.group(1), slot)
        _bump(ent, slot, int(m.group(4)), int(m.group(3)), int(m.group(5)), int(m.group(6)), int(m.group(7)))
        ent["overflow"] = max(ent["overflow"], int(m.group(8)))

    clients: dict[str, dict[str, Any]] = {}
    for key, ent in raw.items():
        clients[key] = {
            "slot": ent["slot"],
            "window_mib": ent["window_mib"],
            "peak_mib": ent["peak_mib"],
            "live_peak_mib": ent["live_peak_mib"],
            "objs_peak": ent["objs_peak"],
            "refused": ent["refused"],
            "overflow": ent["overflow"],
            "watermarks_seen": sorted(ent["watermarks"]),
            "last_req_kib": ent["last_req_kib"],
            "diagnosis": classify_live_window(ent["window_mib"], ent["peak_mib"], ent["live_peak_mib"]),
        }
    return {
        "observed": bool(clients),
        "clients": clients,
        "maps_diagnosis": (clients.get("Maps") or {}).get("diagnosis", "UNOBSERVED"),
    }


def _extract_gpu_window_slots(console_text: str) -> dict[str, Any]:
    """DU-176: per-client GPU window slot telemetry from `PONG ADRENO: client X slot N window M MiB`."""
    win_re = re.compile(r"PONG ADRENO:\s+client\s+(\S+)\s+slot\s+(\d+)\s+window\s+(\d+)\s+MiB")
    clients: dict[str, dict[str, Any]] = {}
    for m in win_re.finditer(console_text):
        name = m.group(1)
        key = next((k for k in _DU176_CLIENT_KEYS if name == k or (k == "Maps" and name.startswith("Maps"))), None)
        if key is None:
            continue
        slot, win = int(m.group(2)), int(m.group(3))
        ent = clients.setdefault(key, {"samples": 0, "max_window_mib": 0, "slot": slot})
        ent["samples"] += 1
        if win >= ent["max_window_mib"]:
            ent["max_window_mib"] = win
            ent["slot"] = slot
    live_probe = _extract_live_window_probe(console_text)
    maps_ent = clients.get("Maps") or {}
    maps_mib = maps_ent.get("max_window_mib")
    maps_slot = maps_ent.get("slot")
    if maps_mib is None:
        maps_status = "ABSENT"
    elif maps_mib >= 384:
        maps_status = "OK_384"
    elif maps_mib >= 256:
        maps_status = "LEGACY_256"
    else:
        maps_status = "UNDERSIZED"
    return {
        "clients": {k: clients[k] for k in _DU176_CLIENT_KEYS if k in clients},
        "maps_window_mib": maps_mib,
        "maps_status": maps_status,
        "maps_512m_ok": bool(maps_mib is not None and maps_mib >= 512 and maps_slot == 3),
        "live_window_probe": live_probe,
    }


def _extract_gpu_bo_pool(full_text: str) -> dict[str, Any]:
    """DU-682 / DU-793: Parse PONG GPU BO lines, cameracaptured KindLight window & Metal OOMs."""
    pat = re.compile(
        r"PONG GPU BO:[^\r\n]*?pool\s+(\d+)\s+MiB,\s+in use\s+(\d+)\s+peak\s+(\d+),\s+"
        r"pooled\s+\+(\d+)\s+fell back\s+\+(\d+),\s+scattered\s+\+(\d+)\s+\((\d+)\s+spans\)"
    )
    camcap_m = re.findall(r"PONG ADRENO:\s+client\s+cameracaptured\s+slot\s+\d+\s+window\s+(\d+)\s+MiB", full_text)
    camcap_mib = int(camcap_m[-1]) if camcap_m else None
    metal_oom_count = len(re.findall(r"native-metal:[^\r\n]*OutOfMemory\(Device\)", full_text))
    dhcp_sleep_defer = len(re.findall(r"ZIZHAN_SLEEP:\s+deferring auto-sleep while Wi-Fi DHCP", full_text))
    matches = list(pat.finditer(full_text))
    if not matches:
        return {
            "samples": 0,
            "pool_mib": None,
            "in_use_last_mib": None,
            "peak_mib": None,
            "pooled_total": 0,
            "fell_back_total": 0,
            "scattered_total": 0,
            "scattered_spans_total": 0,
            "cameracaptured_window_mib": camcap_mib,
            "metal_oom_count": metal_oom_count,
            "dhcp_sleep_defer_count": dhcp_sleep_defer,
        }
    return {
        "samples": len(matches),
        "pool_mib": int(matches[-1].group(1)),
        "in_use_last_mib": int(matches[-1].group(2)),
        "peak_mib": max(int(m.group(3)) for m in matches),
        "pooled_total": sum(int(m.group(4)) for m in matches),
        "fell_back_total": sum(int(m.group(5)) for m in matches),
        "scattered_total": sum(int(m.group(6)) for m in matches),
        "scattered_spans_total": sum(int(m.group(7)) for m in matches),
        "cameracaptured_window_mib": camcap_mib,
        "metal_oom_count": metal_oom_count,
        "dhcp_sleep_defer_count": dhcp_sleep_defer,
    }


def _extract_cloud_daemons(console_text: str) -> dict[str, Any]:
    """DU-656 (Experiment E1): Read-only lifecycle & MiniAppleKeyStore audit of Apple cloud/push daemons."""
    daemons: dict[str, dict[str, Any]] = {}
    for name in CLOUD_DAEMONS_E1:
        spawns = len(re.findall(rf"com\.apple\.{re.escape(name)} \[\d+\]\).*xpcproxy spawned", console_text))
        running = len(re.findall(rf"com\.apple\.{re.escape(name)} \[\d+\]\).*service state: running", console_text))
        exits = re.findall(
            rf"com\.apple\.{re.escape(name)} \[\d+\]\).*(?:exited|SIG[A-Z0-9]+|jetsam|guard|crash)[^\r\n]*",
            console_text,
        )
        aks_sels = sorted(
            set(
                re.findall(
                    rf"MiniAppleKeyStore:\s+{re.escape(name)}\[\d+\]\s+selector\s+(0x[0-9a-fA-F]+)\s+unsupported",
                    console_text,
                )
            )
        )
        crashes = len(
            re.findall(rf"(?:Pong UI crash|Pong UI guard|EXC_GUARD)[^\r\n]*\b{re.escape(name)}\b", console_text)
        )
        daemons[name] = {
            "spawns": spawns,
            "running": running,
            "exit_count": len(exits),
            "crash_count": crashes,
            "unsupported_aks_selectors": aks_sels,
        }
    return {
        "daemons": daemons,
        "running_count": sum(1 for v in daemons.values() if v["running"] > 0),
        "total_tracked": len(CLOUD_DAEMONS_E1),
    }


def _dig(doc: dict[str, Any], path: Sequence[str]) -> float | int | None:
    cur: Any = doc
    for p in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur if isinstance(cur, (int, float)) and not isinstance(cur, bool) else None


def compare_klogs(base_doc: dict[str, Any], cand_doc: dict[str, Any]) -> dict[str, Any]:
    """Compare baseline A and candidate B across control hygiene, metrics, and redlines."""
    base_args = base_doc.get("boot_milestones", {}).get("boot_args_map", {})
    cand_args = cand_doc.get("boot_milestones", {}).get("boot_args_map", {})
    all_keys = sorted(set(base_args) | set(cand_args))
    changed_args = {
        k: {"baseline": base_args.get(k), "candidate": cand_args.get(k)}
        for k in all_keys
        if base_args.get(k) != cand_args.get(k)
    }
    if len(changed_args) == 0:
        hygiene = "IDENTICAL_ARGS"
    elif len(changed_args) == 1:
        hygiene = "SINGLE_VARIABLE"
    else:
        hygiene = "MULTI_VARIABLE_WARNING"

    warnings: list[str] = []
    if hygiene == "MULTI_VARIABLE_WARNING":
        warnings.append(
            f"检测到 {len(changed_args)} 项启动参数同时变化（非严格单变量对照）：{', '.join(changed_args)}"
        )
    if base_doc.get("boot_milestones", {}).get("ring_wrapped") or cand_doc.get("boot_milestones", {}).get("ring_wrapped"):
        warnings.append("至少一轮日志发生了 2 MiB 控制台环形缓冲区回绕（早期启动指标不可直接对比）")

    # (metric_id, label, path, direction: "lower"|"higher", rel_pct_thresh, abs_noise_floor)
    specs: tuple[tuple[str, str, tuple[str, ...], str, float, float], ...] = (
        ("springboard_up_s", "SpringBoard 启动耗时 (s)", ("boot_milestones", "springboard_up_s"), "lower", 10.0, 2.0),
        ("managed_ram_mib", "受管物理内存 (MiB)", ("boot_milestones", "managed_ram_mib"), "higher", 1.0, 16.0),
        ("fence_wait_avg_us", "GPU Fence 平均等待 (us)", ("gpu_fence", "zc", "fence_wait_avg_us"), "lower", 15.0, 15.0),
        ("fence_wait_max_us", "GPU Fence 峰值等待 (us)", ("gpu_fence", "zc", "fence_wait_max_us"), "lower", 20.0, 500.0),
        ("fence_timeouts", "ZC Fence 超时次数", ("gpu_fence", "zc", "fence_timeouts"), "lower", 1.0, 0.5),
        ("gpu_dcvs_changes", "GPU DCVS 变频次数", ("dcvs", "gpu", "total_changes"), "lower", 15.0, 5.0),
        ("wifi_rx_frames", "Wi-Fi 接收帧数", ("wifi", "rx_frames"), "higher", 15.0, 20.0),
        ("wifi_dhcp_ack_ms", "Wi-Fi DHCP 确认耗时 (ms)", ("wifi", "dhcp_ack_after_ms"), "lower", 25.0, 500.0),
        ("steady_off_usb0_mw", "熄屏纯电池稳态功耗 (mW)", ("battery_thermal", "steady_buckets", "display_off_usb_0", "steady_mw_median"), "lower", 10.0, 50.0),
        ("tsens_max_cpu_c", "TSENS CPU 峰值温度 (°C)", ("battery_thermal", "tsens_max_cpu_c"), "lower", 8.0, 3.0),
        ("asleep_ms_total", "平台深睡累计时长 (ms)", ("sleep", "asleep_ms_total"), "higher", 10.0, 5000.0),
        ("vpu_h264_1080p_fps", "VPU 1080p H.264 硬解 (fps)", ("vpu", "h264_1080p_fps"), "higher", 10.0, 5.0),
        ("vpu_hevc_1080p_fps", "VPU 1080p HEVC 硬解 (fps)", ("vpu", "hevc_1080p_fps"), "higher", 10.0, 5.0),
        ("vpu_zc_frames", "VPU 零拷贝帧数 (zc_frames)", ("vpu", "zc_frames"), "higher", 5.0, 2.0),
    )

    metrics_diff: list[dict[str, Any]] = []
    regressed_metrics: list[str] = []
    for mid, title, path, direction, pct_th, abs_floor in specs:
        va = _dig(base_doc, path)
        vb = _dig(cand_doc, path)
        if va is None or vb is None:
            metrics_diff.append(
                {
                    "id": mid,
                    "title": title,
                    "baseline": va,
                    "candidate": vb,
                    "delta": None,
                    "delta_pct": None,
                    "status": "INCOMPARABLE",
                }
            )
            continue
        delta = round(float(vb) - float(va), 3)
        delta_pct = round(100.0 * delta / abs(float(va)), 2) if va != 0 else (0.0 if delta == 0 else None)
        status = "NEUTRAL"
        if abs(delta) > abs_floor:
            if direction == "lower":
                if delta_pct is not None and delta_pct >= pct_th:
                    status = "REGRESSED"
                elif delta_pct is not None and delta_pct <= -10.0:
                    status = "IMPROVED"
                elif va == 0 and delta > abs_floor:
                    status = "REGRESSED"
            else:
                if delta_pct is not None and delta_pct <= -pct_th:
                    status = "REGRESSED"
                elif delta_pct is not None and delta_pct >= 10.0:
                    status = "IMPROVED"
        if status == "REGRESSED":
            regressed_metrics.append(mid)
        metrics_diff.append(
            {
                "id": mid,
                "title": title,
                "baseline": va,
                "candidate": vb,
                "delta": delta,
                "delta_pct": delta_pct,
                "status": status,
            }
        )

    base_rl = base_doc.get("redlines", {}).get("categories", {})
    cand_rl = cand_doc.get("redlines", {}).get("categories", {})
    redline_diff: dict[str, Any] = {}
    blocker_regressions: list[str] = []
    for cat in sorted(set(base_rl) | set(cand_rl)):
        ca = int(base_rl.get(cat, {}).get("count", 0))
        cb = int(cand_rl.get(cat, {}).get("count", 0))
        if cb > 0 and cb > ca:
            st_s = "BLOCKER_REGRESSION"
            blocker_regressions.append(cat)
        elif cb > 0:
            st_s = "PERSISTENT_REDLINE"
            blocker_regressions.append(cat)
        elif ca > 0 and cb == 0:
            st_s = "FIXED"
        else:
            st_s = "CLEAN"
        redline_diff[cat] = {"baseline": ca, "candidate": cb, "status": st_s}

    overall = "FAIL" if blocker_regressions or cand_doc.get("overall_verdict") == "FAIL" else "PASS"
    return {
        "schema": f"{SCHEMA}-ab",
        "overall_verdict": overall,
        "control_hygiene": hygiene,
        "changed_boot_args": changed_args,
        "warnings": warnings,
        "baseline": {"label": base_doc.get("label"), "sha256": base_doc.get("sha256"), "bytes": base_doc.get("bytes")},
        "candidate": {"label": cand_doc.get("label"), "sha256": cand_doc.get("sha256"), "bytes": cand_doc.get("bytes")},
        "metrics_diff": metrics_diff,
        "regressed_metrics": regressed_metrics,
        "redline_diff": redline_diff,
        "blocker_regressions": blocker_regressions,
    }


def render_single_markdown(doc: dict[str, Any]) -> str:
    if doc.get("error"):
        return f"# `klog` 体检报告（`{doc['label']}`）\n\n- **结论**：**`FAIL`**（`{doc['error']}`）\n"
    bm = doc["boot_milestones"]
    gf = doc["gpu_fence"]
    zc = gf.get("zc") or {}
    lcp = gf.get("live_cp") or {}
    dc = (doc["dcvs"].get("gpu") or {})
    wf = doc["wifi"]
    bt = doc["battery_thermal"]
    sl = doc["sleep"]
    vp = doc["vpu"]
    rl = doc["redlines"]

    lines = [
        f"# `klog` 结构化体检报告（`{doc['label']}`）",
        "",
        f"- **综合结论**：**`{doc['overall_verdict']}`**（红线门禁：`{rl['verdict']}`，命中 `{rl['total_redline_hits']}` 条）",
        f"- **日志摘要**：`{doc['bytes']}` B，`{doc['lines']}` 行，`SHA-256={doc['sha256'][:16]}…`，控制台回绕=`{bm['ring_wrapped']}`",
        "",
        "## 1. 八维核心指标总览",
        "",
        "| 维度 | 核心观测值 |",
        "| --- | --- |",
        (
            f"| **冷启动里程碑** | 受管内存 `{bm['managed_ram_mib']}` MiB (`{bm['owned_banks']}` banks), "
            f"在线核 `{bm['cpus_online_observed']}`, CNTV `{bm['armcpu_cntv_since_pon_s']}` s, "
            f"`SpringBoard` 就绪 `{bm['springboard_up_s']}` s, Data 错误 `{bm['data_seed_errors']}` |"
        ),
        (
            f"| **GPU Fence 与帧** | ZC `{zc.get('frames')}` 帧 (in-place `{zc.get('in_place_pct')}`%), "
            f"fence avg=`{zc.get('fence_wait_avg_us')}` / max=`{zc.get('fence_wait_max_us')}` us (timeouts=`{zc.get('fence_timeouts')}`), "
            f"live CP `{lcp.get('retired')}/{lcp.get('submitted')}`, 真实超时 `{gf.get('real_wait_timeouts')}`, 缺槽 `{gf.get('slot_none_free')}` |"
        ),
        (
            f"| **DCVS 调频驻留** | GPU 样本 `{dc.get('samples')}`, busy med=`{dc.get('busy_median_pct')}`%, "
            f"MHz med=`{dc.get('mhz_median')}`, 变频 `{dc.get('total_changes')}` 次 (失败 `{dc.get('failed_transitions')}`) |"
        ),
        (
            f"| **Wi-Fi 状态** | state=`{wf.get('last_state')}`, RX 帧=`{wf.get('rx_frames')}`, "
            f"DHCP ack=`{wf.get('dhcp_ack_after_ms')}` ms (lost-discover=`{wf.get('dhcp_lost_discover_links')}`), "
            f"HTTPS 2xx=`{wf.get('https_2xx_count')}`, 错误行=`{wf.get('error_lines')}` |"
        ),
        (
            f"| **电池与温控** | 电量 `{bt.get('soc_start_pct')}% -> {bt.get('soc_end_pct')}%`, "
            f"深睡功耗 med=`{bt.get('deep_sleep_mw_median')}` mW, "
            f"TSENS 峰值 CPU=`{bt.get('tsens_max_cpu_c')}` °C / GPU=`{bt.get('tsens_max_gpu_c')}` °C (限频窗 `{bt.get('thermal_capped_windows')}`) |"
        ),
        (
            f"| **深睡与核离线** | 唤醒 `{sl['wake_count']}` 次, `asleep_ms` 累计=`{sl['asleep_ms_total']}` ms, "
            f"`cpu_off_fail`=`{sl['cpu_off_fail']}`, 离线切换 `{sl['cpu_offline_transitions']}` 次 (失败 `{sl['cpu_offline_failed']}`) |"
        ),
        (
            f"| **VPU 硬解/硬编** | 状态=`{vp['vt_verdict']}`, `zc_frames`=`{vp['zc_frames']}`, "
            f"1080p H.264=`{vp['h264_1080p_fps']}` fps (`p50={vp['h264_1080p_p50_us']}` us), "
            f"1080p HEVC=`{vp['hevc_1080p_fps']}` fps (`p50={vp['hevc_1080p_p50_us']}` us), "
            f"`auto_offs`=`{vp['auto_offs']}`, `quarantine`=`{vp['quarantine_max']}` |"
        ),
    ]
    ah = doc.get("audio_hal") or {}
    lines.append(
        f"| **音频 HAL 挂载** | 状态=`{ah.get('status')}`, bindfs `result={ah.get('bindfs_result')}` "
        f"`errno={ah.get('bindfs_errno')}`, `factory_accepted`=`{ah.get('factory_accepted_count')}`, "
        f"`routing_mode`=`{ah.get('routing_mode')}`, "
        f"prewarm strip/skip=`{ah.get('prewarm_stripped_count')}/{ah.get('prewarm_skipped_count')}`, "
        f"start_probe=`{ah.get('start_probe_total')}` "
        f"(`-66681`=`{ah.get('start_probe_err_66681_count')}`, `max_dt_ms`=`{ah.get('start_probe_max_dt_ms')}`) |"
    )
    cs = doc.get("compositor_stall") or {}
    gw = doc.get("gpu_window_slots") or {}
    lwp = gw.get("live_window_probe") or {}
    gw_clients = ", ".join(
        f"{k}={v['max_window_mib']} MiB@slot{v['slot']}" for k, v in (gw.get("clients") or {}).items()
    ) or "-"
    lines.append(
        f"| **合成器停摆 / DU-176 窗口槽位** | stall=`{cs.get('detected')}` "
        f"(`max_streak_frames`=`{cs.get('max_streak_frames')}`, "
        f"`{cs.get('start_frame')}`→`{cs.get('end_frame')}`), "
        f"Maps=`{gw.get('maps_status')}` ({gw_clients})"
        + (
            f", Maps live_probe=`{lwp.get('maps_diagnosis')}`"
            if lwp.get("observed")
            else ""
        )
        + " |"
    )
    if doc.get("warnings"):
        lines.extend(["", "> [!WARNING]"])
        for w in doc["warnings"]:
            lines.append(f"> - {w}")
    lines.extend(
        [
            "",
            f"## 2. 零容忍红线门禁（{len(rl['categories'])} 项）",
            "",
            "| 红线类别 | 命中次数 | 首次出现行 | 样本摘要 |",
            "| --- | ---: | ---: | --- |",
        ]
    )
    for cat, info in rl["categories"].items():
        sample_s = info["samples"][0]["text"].replace("|", "\\|") if info["samples"] else "-"
        fl = str(info["first_line"]) if info["first_line"] is not None else "-"
        lines.append(f"| `{cat}` | **{info['count']}** | {fl} | {sample_s} |")
    lines.append("")
    return "\n".join(lines)


def render_ab_markdown(ab: dict[str, Any]) -> str:
    lines = [
        f"# `klog` 单变量 A/B 对比报告（`{ab['baseline']['label']}` vs `{ab['candidate']['label']}`）",
        "",
        f"- **综合门禁**：**`{ab['overall_verdict']}`**",
        f"- **控制变量审计**：`{ab['control_hygiene']}`",
        f"- **基线 A**：`{ab['baseline']['label']}` (`{ab['baseline']['bytes']}` B, `{str(ab['baseline']['sha256'])[:12]}…`)",
        f"- **候选 B**：`{ab['candidate']['label']}` (`{ab['candidate']['bytes']}` B, `{str(ab['candidate']['sha256'])[:12]}…`)",
    ]
    if ab["warnings"]:
        lines.append("")
        lines.append("> [!WARNING]")
        for w in ab["warnings"]:
            lines.append(f"> - {w}")
    if ab["changed_boot_args"]:
        lines.extend(["", "## 1. 启动参数差异（除 `epoch=` 外）", "", "| 参数 | 基线 A | 候选 B |", "| --- | --- | --- |"])
        for k, pair in ab["changed_boot_args"].items():
            lines.append(f"| `{k}` | `{pair['baseline']}` | `{pair['candidate']}` |")

    lines.extend(
        [
            "",
            "## 2. 核心指标 A/B 对比",
            "",
            "| 指标 | 基线 A | 候选 B | 绝对差 (B-A) | 相对变化 | 判定 |",
            "| --- | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for row in ab["metrics_diff"]:
        pct_s = f"{row['delta_pct']:+.1f}%" if row["delta_pct"] is not None else "-"
        d_s = f"{row['delta']:+g}" if row["delta"] is not None else "-"
        lines.append(
            f"| {row['title']} | `{row['baseline']}` | `{row['candidate']}` | `{d_s}` | `{pct_s}` | **`{row['status']}`** |"
        )

    lines.extend(
        [
            "",
            "## 3. 零容忍红线对比",
            "",
            "| 红线类别 | 基线 A | 候选 B | 状态 |",
            "| --- | ---: | ---: | --- |",
        ]
    )
    for cat, info in ab["redline_diff"].items():
        lines.append(f"| `{cat}` | {info['baseline']} | {info['candidate']} | **`{info['status']}`** |")
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Structured klog doctor and single-variable A/B comparator.")
    p.add_argument("klog", nargs="?", help="Path to single klog file (omit when using --baseline/--candidate)")
    p.add_argument("--baseline", help="Baseline klog A path for A/B comparison")
    p.add_argument("--candidate", help="Candidate klog B path for A/B comparison")
    p.add_argument("--label", help="Custom label in single-log mode")
    p.add_argument("--allow-jetsam-proc", default=None, help="Regex of controlled test processes exempted from Jetsam redline")
    p.add_argument("--allow-daemon-crash", default=None, help="Regex of controlled test daemons exempted from core_daemon_crash/launchd_throttle")
    p.add_argument("--json", dest="json_out", help="Write structured JSON report to path")
    p.add_argument("--md", dest="md_out", help="Write Markdown summary report to path")
    p.add_argument("--strict", action="store_true", help="Exit 1 on metric regressions in A/B mode as well as redlines")
    p.add_argument(
        "--require-audio-hal",
        action="store_true",
        help="Fail when un-wrapped/early-boot klog lacks `ZizhanAudio HAL: AudioServerPlugIn factory accepted`",
    )
    p.add_argument(
        "--strict-compositor-stall",
        action="store_true",
        help="Fail (exit 1) when a backboardd compositor stall (>=1000 consecutive `mode 2 saved` frames, Phase 98G) is detected",
    )
    p.add_argument("--quiet", action="store_true", help="Suppress Markdown stdout printing")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    for flag_name, pattern in (
        ("--allow-jetsam-proc", args.allow_jetsam_proc),
        ("--allow-daemon-crash", args.allow_daemon_crash),
    ):
        if pattern:
            try:
                re.compile(pattern)
            except re.error as exc:
                parser.error(f"Invalid regex for {flag_name}: {exc}")

    ab_mode = bool(args.baseline or args.candidate)
    if ab_mode:
        if not (args.baseline and args.candidate) or args.klog:
            parser.error("Use either <klog> OR both --baseline <A> --candidate <B>")
        pa, pb = Path(args.baseline), Path(args.candidate)
        if not pa.is_file() or not pb.is_file():
            parser.error("Both --baseline and --candidate must be existing files")
        doc_a = analyze_klog(
            pa.read_bytes(),
            label=pa.stem,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            require_audio_hal=args.require_audio_hal,
            strict_compositor_stall=args.strict_compositor_stall,
        )
        doc_b = analyze_klog(
            pb.read_bytes(),
            label=pb.stem,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            require_audio_hal=args.require_audio_hal,
            strict_compositor_stall=args.strict_compositor_stall,
        )
        payload = compare_klogs(doc_a, doc_b)
        md_text = render_ab_markdown(payload)
        rc = 0 if payload["overall_verdict"] == "PASS" else 1
        if args.strict and payload["regressed_metrics"]:
            rc = 1
    else:
        if not args.klog:
            parser.error("Pass <klog> or --baseline <A> --candidate <B>")
        pk = Path(args.klog)
        if not pk.is_file():
            parser.error(f"klog file not found: {pk}")
        doc = analyze_klog(
            pk.read_bytes(),
            label=args.label or pk.stem,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            require_audio_hal=args.require_audio_hal,
            strict_compositor_stall=args.strict_compositor_stall,
        )
        payload = doc
        md_text = render_single_markdown(doc)
        rc = 0 if doc["overall_verdict"] == "PASS" else 1

    clean_json = json.dumps(scrub_json_obj(payload), indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    clean_md = scrub_text(md_text)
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

    if args.json_out:
        _write_text_atomic(Path(args.json_out), clean_json)
    if args.md_out:
        _write_text_atomic(Path(args.md_out), clean_md)
    if not args.quiet:
        sys.stdout.write(clean_md)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
