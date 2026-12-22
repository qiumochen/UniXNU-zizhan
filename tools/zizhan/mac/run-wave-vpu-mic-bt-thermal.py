#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""High-density 100%-silent combined verification wave runner (UAT-30/41/50/52).

Executes four low-level hardware & subsystem verification stages within one bounded
unattended silent boot (`cpus=8`, `pong_autoreset` in `[180, 3600]`, `zizhan_pulse_dry=1`,
`zizhan_haptics_dry=1`, `zizhan_debugd=1`, zero `attended` flags):

  1. UAT-30 (`--skip-uat30`): Exercise VPU decode boundaries via on-device `vt_bench18` /
     `ZizhanCompatSuite` (dynamic resolution switch, rapid seek/re-open, foreground/background
     suspend & resume, malformed NAL handling), auditing `ZIZHAN_VPU` / `ZIZHAN_VT_BENCH18`
     `quarantine=0` and `smmu_fault=0`.
  2. UAT-41 (`--skip-uat41`): Verify `zizhan_pulse_dry=1` speaker-silence invariant remains
     unbroken, then exercise the `ZizhanAudioCapture` (`96k -> 48k` decimation) microphone
     capture ring and short recording path, verifying 48 kHz frame growth and zero `seqlock`
     timeouts/tears.
  3. UAT-50 (`--skip-uat50`): Run periodic Bluetooth toggle / BLE scan status probes, auditing
     `ZIZHAN_BT_PROBE` `fail=0`, zero H4 sync errors, and zero `bluetoothd` crashes.
  4. UAT-52 (`--skip-uat52`): Run controlled graphics/compute load while sampling `:8089
     /api/status` and `ZIZHAN_THERMAL` dual-bank TSENS / EPSS curves, validating `invalid=0`,
     peak CPU/GPU temperature within ceiling, and post-load thermal recovery.

Enforces `scripts/zizhan_boot_guards.py` silence preflight, LAN `:8090` cooldown & thermal
checks, explicit timeouts, single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline, and safe
early return to stock Android before `pong_autoreset` expiry.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
MIN_AUTORESET_S = 180
MAX_AUTORESET_S = 3600
RETURN_MARGIN_S = 85.0
AUTO_LOCK_WAKE_INTERVAL_S = 25.0
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
HID_KEEPALIVE_TAP_XY = (8, 480)
MIN_REDLINE_CATEGORIES = 13

DEFAULT_DEBUGD_PORT = 8089
DEFAULT_VPU_CYCLES = 2
DEFAULT_MIC_DURATION_S = 8.0
DEFAULT_BT_CYCLES = 5
DEFAULT_THERMAL_LOAD_S = 30.0
DEFAULT_THERMAL_COOLDOWN_S = 15.0
DEFAULT_THERMAL_MAX_CPU_C = 88.0
DEFAULT_THERMAL_MAX_GPU_C = 85.0

RE_BOOT_ARGS_ECHO = re.compile(
    r"^\s*(?:boot-args\s*=|DARWINBOOT24:|kern\.(?:zizhan_)?bootargs\b|ZIZHAN_BOOT_ARGS:)",
    re.IGNORECASE,
)
RE_VT_PASS = re.compile(r"ZIZHAN_VT_BENCH18:\s+PASS\b[^\r\n]*")
RE_VT_DYNRES = re.compile(r"ZIZHAN_VT_BENCH18:\s+DYNRES_DONE\b[^\r\n]*")
RE_VT_FAIL = re.compile(r"ZIZHAN_VT_BENCH18:\s+FAIL\b[^\r\n]*")
RE_VPU_QUARANTINE = re.compile(r"(?:ZIZHAN_VPU[^\r\n]*|ZIZHAN_VT_BENCH18:[^\r\n]*)\b(?:q|quarantine)=(\d+)")
RE_VPU_PM_OFF = re.compile(r"ZIZHAN_VPU_SERVICE:\s+PM_OFF\b[^\r\n]*\b(?:q|quarantine)=(\d+)")

RE_AUDIO_OUTPUT_BREACH = re.compile(
    r"(?:\baudio_output=1\b|\bzizhan_audio_attended=1\b|ZIZHAN_AUDIO_PRM:[^\r\n]*\bspeaker_amp=1\b)",
    re.IGNORECASE,
)
RE_AUDIO_CAP_SELFTEST = re.compile(
    r"ZIZHAN_AUDIO_CAP_SELFTEST:\s+(PASS|FAIL)\s+periods=(\d+)\s+copied_frames=(\d+)\s+"
    r"cap_written=(\d+)\s+requests=(\d+)\s+overflows=(\d+)\s+underruns=(\d+)"
)
RE_AUDIO_CAP_RING = re.compile(
    r"ZIZHAN_AUDIO_CAPTURE:[^\r\n]*\b(?:frames|cap_written)=(\d+)[^\r\n]*\brate=(\d+)"
)
RE_AUDIO_CAP_FRAMES48K = re.compile(
    r"ZIZHAN_AUDIO_CAPTURE:[^\r\n]*\bframes_48k=(\d+)"
)
RE_SEQLOCK_ERR = re.compile(
    r"(?:seqlock[^\r\n]*(?:timeout|torn|fail|abort)|cap_seq[^\r\n]*(?:timeout|stuck|fail))",
    re.IGNORECASE,
)

RE_BT_RUNNING = re.compile(r"ZIZHAN_BT_PROBE:\s+RUNNING\s+mode=(\d+)")
RE_BT_BRIDGE = re.compile(
    r"ZIZHAN_BT_PROBE:\s+bridge\s+rx=(\d+)\s+tx=(\d+)[^\r\n]*?\bibs\s+wake_ind=(\d+)\s+"
    r"wake_ack=(\d+)\s+sleep_ind=(\d+)\s+wakes=(\d+)\s+fail=(\d+)"
)
RE_BT_FAIL = re.compile(r"ZIZHAN_BT_PROBE:\s+FAIL\b[^\r\n]*")
RE_BT_H4_SYNC_ERR = re.compile(
    r"(?:ZIZHAN_BT[^\r\n]*(?:h4\s*(?:sync|framing)\s*(?:err|fail|lost)|out[- ]of[- ]sync)|"
    r"bluetoothd[^\r\n]*(?:H4\s*sync\s*error|transport\s*reset\s*fail))",
    re.IGNORECASE,
)
RE_BLEPROBE = re.compile(r"ZIZHAN_COMPAT_BLEPROBE:\s+ok=(\d+)\s+fw_loaded=(\d+)\s+cls=(\d+)\s+auth=(-?\d+)")

RE_THERMAL_SAMPLE = re.compile(
    r"ZIZHAN_THERMAL:\s+sample\s+t_us=(\d+)\s+mode=(\d+)\s+cpu=(\d+)\s+gpu=(\d+)\s+"
    r"max_cpu=(-?\d+)\s+max_gpu=(-?\d+)\s+valid=([0-9a-fA-F]+)/([0-9a-fA-F]+)\s+stale=(\d+)\s+reason=(\S+)"
)
RE_THERMAL_SUMMARY = re.compile(
    r"ZIZHAN_THERMAL:\s+summary\s+max_cpu=(-?\d+)\s+max_gpu=(-?\d+)\s+cap=(\d+)/(\d+)\s+"
    r"mode=(\d+)\s+samples=(\d+)\s+stale=(\d+)\s+invalid=(\d+)\s+apply=(\d+)"
)

RE_GPU_BO_POOL = re.compile(
    r"PONG GPU BO:[^\n]*?pool\s+(\d+)\s*MiB,\s*in use\s+(\d+),?\s+peak\s+(\d+),\s*(?:pooled\s+\+\d+\s+)?fell back\s*\+(\d+)"
)
RE_GPU_SLOT_REJECT = re.compile(
    r"(?:slot_none_free\s*=\s*[1-9]\d*|no free (?:gpu )?(?:slot|window)|"
    r"gpu window.*(?:reject|refus|full|exhaust)|ZizhanGpuWindows.*(?:reject|full|denied))",
    re.IGNORECASE,
)
RE_SMMU_FAULT = re.compile(
    r"(?:SMMU[^\n]*(?:\bfaults?\b(?!\s*=\s*(?:0x)?0+\b)|\bsmmu_fault=(?!0+\b|0x0+\b)|\berror=(?!none\b|0+\b))|CB\d+\s+FAULT|"
    r"(?<!\S)FSR=0x[1-9a-fA-F]|"
    r"PONG ADRENO[^\n]*(?:GPU fault|hang|reset|page fault|smmu fault))",
    re.IGNORECASE,
)
RE_SMMU_BENIGN_VPU_FSR = re.compile(
    r"(?:ZIZHAN_VPU_SERVICE:\s*PM_OFF|ZIZHAN_VT_BENCH18:)[^\n]*\bfsr=0x400\b[^\n]*\b(?:q|quarantine)=0\b",
    re.IGNORECASE,
)
RE_HEALTH_CRASHES = re.compile(r"\bCrashes:\s*(\d+)")
RE_HEALTH_DAEMON_SPLIT = re.compile(r"\bDaemon split:\s*ui_core=(\d+)\s+telemetry_bg=(\d+)")


def now_cst() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S CST")


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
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


def _load_module_from_path(path: Path, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_sibling_module(script_name: str):
    path = Path(__file__).resolve().parent / script_name
    mod_name = "zizhan_vpu_mic_bt_therm_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_vpu_mic_bt_therm_boot_guards")


def _default_run_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgb(path: Path) -> tuple[int, int, bytes]:
    data = path.read_bytes()
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file")
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(data):
        chunk_len, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        pos += 8
        if pos + chunk_len + 4 > len(data):
            raise ValueError("truncated PNG chunk")
        chunk = data[pos : pos + chunk_len]
        pos += chunk_len + 4
        if ctype == b"IHDR":
            if chunk_len < 13:
                raise ValueError("bad IHDR")
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk[:13])
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break
    if width <= 0 or height <= 0 or bit_depth != 8 or interlace != 0:
        raise ValueError(f"unsupported PNG format: {width}x{height} depth={bit_depth} interlace={interlace}")
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}.get(color_type, 0)
    if bpp == 0:
        raise ValueError(f"unsupported PNG color_type={color_type}")
    raw = zlib.decompress(b"".join(idat_parts))
    stride = width * bpp
    expected = height * (stride + 1)
    if len(raw) < expected:
        raise ValueError(f"short PNG IDAT: got {len(raw)} < {expected}")

    out = bytearray(width * height * 3)
    prev = bytearray(stride)
    cur = bytearray(stride)
    in_off = 0
    out_off = 0
    for _y in range(height):
        ftype = raw[in_off]
        in_off += 1
        row_in = raw[in_off : in_off + stride]
        in_off += stride
        if ftype == 0:
            cur[:] = row_in
        elif ftype == 1:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + left) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                cur[i] = (row_in[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                cur[i] = (row_in[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise ValueError(f"unknown PNG filter={ftype}")

        if bpp == 3:
            out[out_off : out_off + stride] = cur
            out_off += stride
        elif bpp == 4:
            for i in range(0, stride, 4):
                out[out_off] = cur[i]
                out[out_off + 1] = cur[i + 1]
                out[out_off + 2] = cur[i + 2]
                out_off += 3
        elif bpp == 1:
            for i in range(stride):
                g = cur[i]
                out[out_off] = g
                out[out_off + 1] = g
                out[out_off + 2] = g
                out_off += 3
        elif bpp == 2:
            for i in range(0, stride, 2):
                g = cur[i]
                out[out_off] = g
                out[out_off + 1] = g
                out[out_off + 2] = g
                out_off += 3
        prev, cur = cur, prev
    return width, height, bytes(out)


def analyze_png(path: Path, *, luma_thresh: int = 12) -> dict[str, Any]:
    if not path.is_file():
        return {"path": str(path), "name": path.name, "ok": False, "valid_png": False, "bytes": 0, "error": "missing"}
    raw = path.read_bytes()
    size = len(raw)
    sha = hashlib.sha256(raw).hexdigest()
    if size < 64 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return {
            "path": str(path),
            "name": path.name,
            "ok": False,
            "valid_png": False,
            "bytes": size,
            "sha256": sha[:16],
            "error": "invalid_png_header",
        }
    try:
        w, h, rgb = decode_png_rgb(path)
    except Exception as exc:
        return {
            "path": str(path),
            "name": path.name,
            "ok": False,
            "valid_png": False,
            "bytes": size,
            "sha256": sha[:16],
            "error": f"decode_error:{exc}",
        }

    step_x = max(1, w // 180)
    step_y = max(1, h // 180)
    total = 0
    nonblack = 0
    luma_sum = 0.0
    for y in range(0, h, step_y):
        row_base = y * w * 3
        for x in range(0, w, step_x):
            off = row_base + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            luma_sum += 0.299 * r + 0.587 * g + 0.114 * b
            if r >= luma_thresh or g >= luma_thresh or b >= luma_thresh:
                nonblack += 1
            total += 1
    nonblack_ratio = (nonblack / total) if total > 0 else 0.0
    mean_luma = (luma_sum / total) if total > 0 else 0.0
    is_nonblack = nonblack_ratio >= 0.01 and mean_luma >= 2.0
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "bytes": size,
        "width": w,
        "height": h,
        "mean_luma": round(mean_luma, 3),
        "nonblack_ratio": round(nonblack_ratio, 4),
        "sha256": sha[:16],
    }


def _extract_image_bootarg_tokens(image_path: Path, guards_mod: Any) -> tuple[list[str], list[str]]:
    out_dir = image_path.parent if image_path.is_file() else image_path
    toml_p = out_dir / "stage/EFI/UniXNU/unixnu.toml"
    chosen_p = out_dir.parent / f"{out_dir.name}.chosen-bootargs.txt"
    sources: list[str] = []
    tokens: list[str] = []

    if toml_p.is_file():
        sources.append("unixnu.toml")
        txt = toml_p.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'\bargs\s*=\s*"([^"\r\n]*)"', txt):
            for tok in m.group(1).split():
                if tok:
                    tokens.append(tok)

    if chosen_p.is_file():
        sources.append("chosen-bootargs.txt")
        txt = chosen_p.read_text(encoding="utf-8", errors="ignore").replace("\x00", " ")
        for tok in txt.split():
            if tok:
                tokens.append(tok)

    if image_path.is_file():
        try:
            embedded = guards_mod.extract_boot_image_args(image_path)
        except Exception:
            embedded = []
        if embedded:
            sources.append("embedded-image-args")
            for line in embedded:
                for tok in line.split():
                    if tok:
                        tokens.append(tok)

    return tokens, sources


def verify_silent_wave_image(image_path: Path) -> tuple[bool, str, dict[str, Any]]:
    meta: dict[str, Any] = {"cpus": None, "autoreset_s": None, "sources": []}
    if not image_path.is_file():
        return False, f"missing boot image: {image_path}", meta

    guards = _load_boot_guards()
    tokens, sources = _extract_image_bootarg_tokens(image_path, guards)
    meta["sources"] = sources
    if not tokens:
        return False, f"missing unixnu.toml / chosen-bootargs metadata for {image_path.name}", meta

    for tok in tokens:
        ckey = guards.canonical_bootarg_key(tok).lower()
        if ckey == "attended" or (ckey.endswith("_attended") and guards.parse_u32_bootarg(tok) != 0):
            return False, f"forbidden attended boot-arg token {tok!r} in {image_path.name}", meta

    try:
        autoreset_s = guards.validate_unattended_args(
            tokens,
            attended=False,
            min_autoreset=MIN_AUTORESET_S,
            max_autoreset=MAX_AUTORESET_S,
        )
    except ValueError as exc:
        return False, f"zizhan_boot_guards refused {image_path.name}: {exc}", meta
    meta["autoreset_s"] = autoreset_s

    cpu_matches = guards.lookup_all_uint_bootargs(tokens, "cpus")
    if not cpu_matches:
        return False, f"missing required cpus=8 boot-arg in {image_path.name}", meta
    for _tok, val in cpu_matches:
        try:
            guards.validate_adt_cpu_count(val, allow_non8=False)
        except ValueError as exc:
            return False, f"non-8 cpus boot-arg refused in {image_path.name}: {exc}", meta
    meta["cpus"] = 8

    for req_key in ("zizhan_pulse_dry", "zizhan_haptics_dry", "zizhan_debugd"):
        matches = guards.lookup_all_uint_bootargs(tokens, req_key)
        if not matches:
            return False, f"missing required silent/debug token {req_key}=1 in {image_path.name}", meta
        if any(val != 1 for _tok, val in matches):
            return False, f"forbidden non-1 value for {req_key} in {image_path.name}: {matches!r}", meta

    return True, f"ok (cpus=8, autoreset={autoreset_s}s, {', '.join(sources)})", meta


def parse_vpu_klog(klog_text: str) -> dict[str, Any]:
    vt_pass = len(RE_VT_PASS.findall(klog_text))
    vt_dynres = len(RE_VT_DYNRES.findall(klog_text))
    vt_fails = [m.group(0).strip() for m in RE_VT_FAIL.finditer(klog_text)]
    q_vals = [int(m.group(1)) for m in RE_VPU_QUARANTINE.finditer(klog_text)]
    pm_off_q = [int(m.group(1)) for m in RE_VPU_PM_OFF.finditer(klog_text)]
    smmu_faults = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln)
        and RE_SMMU_FAULT.search(ln)
        and not RE_SMMU_BENIGN_VPU_FSR.search(ln)
    ]
    max_quarantine = max(q_vals + pm_off_q) if (q_vals or pm_off_q) else 0
    return {
        "vt_pass_count": vt_pass,
        "vt_dynres_count": vt_dynres,
        "vt_fail_count": len(vt_fails),
        "vt_fail_lines": vt_fails[:5],
        "max_quarantine": max_quarantine,
        "smmu_fault_count": len(smmu_faults),
    }


def parse_mic_capture_klog(klog_text: str) -> dict[str, Any]:
    silence_breaches = [ln.strip() for ln in klog_text.splitlines() if RE_AUDIO_OUTPUT_BREACH.search(ln)]
    seqlock_errors = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln) and RE_SEQLOCK_ERR.search(ln)
    ]
    cap_selftests: list[dict[str, Any]] = []
    for m in RE_AUDIO_CAP_SELFTEST.finditer(klog_text):
        cap_selftests.append(
            {
                "result": m.group(1),
                "periods": int(m.group(2)),
                "copied_frames": int(m.group(3)),
                "cap_written": int(m.group(4)),
                "requests": int(m.group(5)),
                "overflows": int(m.group(6)),
                "underruns": int(m.group(7)),
            }
        )
    ring_samples = [
        {"frames": int(m.group(1)), "rate": int(m.group(2))}
        for m in RE_AUDIO_CAP_RING.finditer(klog_text)
    ]
    for m48 in RE_AUDIO_CAP_FRAMES48K.finditer(klog_text):
        ring_samples.append({"frames": int(m48.group(1)), "rate": 48000})
    frames_48k_grew = False
    if any(st["result"] == "PASS" and st["copied_frames"] > 0 and st["cap_written"] > 0 for st in cap_selftests):
        frames_48k_grew = True
    elif len(ring_samples) >= 2:
        r48 = [s["frames"] for s in ring_samples if s["rate"] == 48000]
        if len(r48) >= 2 and r48[-1] > r48[0]:
            frames_48k_grew = True
        elif any(v > 0 for v in r48):
            frames_48k_grew = True
    elif len(ring_samples) == 1 and ring_samples[0]["rate"] == 48000 and ring_samples[0]["frames"] > 0:
        frames_48k_grew = True

    overflow_total = sum(int(st["overflows"]) for st in cap_selftests)
    return {
        "speaker_silence_intact": len(silence_breaches) == 0,
        "silence_breaches": silence_breaches[:5],
        "frames_48k_grew": frames_48k_grew,
        "cap_selftests": cap_selftests,
        "ring_samples": ring_samples,
        "overflow_total": overflow_total,
        "seqlock_error_count": len(seqlock_errors),
    }


def parse_bt_klog(klog_text: str) -> dict[str, Any]:
    modes = [int(m.group(1)) for m in RE_BT_RUNNING.finditer(klog_text)]
    bridges: list[dict[str, int]] = []
    for m in RE_BT_BRIDGE.finditer(klog_text):
        bridges.append(
            {
                "rx": int(m.group(1)),
                "tx": int(m.group(2)),
                "wake_ind": int(m.group(3)),
                "wake_ack": int(m.group(4)),
                "sleep_ind": int(m.group(5)),
                "wakes": int(m.group(6)),
                "fail": int(m.group(7)),
            }
        )
    bt_fails = [m.group(0).strip() for m in RE_BT_FAIL.finditer(klog_text)]
    h4_sync_errs = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln) and RE_BT_H4_SYNC_ERR.search(ln)
    ]
    bleprobes = [
        {"ok": int(m.group(1)), "fw_loaded": int(m.group(2)), "cls": int(m.group(3)), "auth": int(m.group(4))}
        for m in RE_BLEPROBE.finditer(klog_text)
    ]
    bridge_fail_max = max((b["fail"] for b in bridges), default=0)
    return {
        "running_modes": modes,
        "mode4_active": 4 in modes,
        "bridge_samples": len(bridges),
        "bridge_fail_max": bridge_fail_max,
        "bt_probe_fail_count": len(bt_fails),
        "h4_sync_error_count": len(h4_sync_errs),
        "bleprobe_count": len(bleprobes),
        "bleprobe_ok_count": sum(1 for b in bleprobes if b["ok"] == 1),
    }


def _to_celsius(raw_temp: int) -> float:
    """Convert TSENS millidegrees (> 200) or whole degrees C to float Celsius."""
    if raw_temp > 200:
        return round(raw_temp / 1000.0, 2)
    return float(raw_temp)


def parse_thermal_klog(
    klog_text: str,
    *,
    max_cpu_c: float = DEFAULT_THERMAL_MAX_CPU_C,
    max_gpu_c: float = DEFAULT_THERMAL_MAX_GPU_C,
) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    for m in RE_THERMAL_SAMPLE.finditer(klog_text):
        c_raw = int(m.group(5))
        g_raw = int(m.group(6))
        samples.append(
            {
                "t_us": int(m.group(1)),
                "mode": int(m.group(2)),
                "cpu_lvl": int(m.group(3)),
                "gpu_lvl": int(m.group(4)),
                "max_cpu_c": _to_celsius(c_raw) if c_raw >= 0 else None,
                "max_gpu_c": _to_celsius(g_raw) if g_raw >= 0 else None,
                "valid_bank0": m.group(7),
                "valid_bank1": m.group(8),
                "stale": int(m.group(9)),
                "reason": m.group(10),
            }
        )
    summaries: list[dict[str, Any]] = []
    for m in RE_THERMAL_SUMMARY.finditer(klog_text):
        c_raw = int(m.group(1))
        g_raw = int(m.group(2))
        summaries.append(
            {
                "max_cpu_c": _to_celsius(c_raw) if c_raw >= 0 else None,
                "max_gpu_c": _to_celsius(g_raw) if g_raw >= 0 else None,
                "cap_cpu": int(m.group(3)),
                "cap_gpu": int(m.group(4)),
                "mode": int(m.group(5)),
                "samples": int(m.group(6)),
                "stale": int(m.group(7)),
                "invalid": int(m.group(8)),
                "apply": int(m.group(9)),
            }
        )

    cpu_vals = [float(s["max_cpu_c"]) for s in samples if s["max_cpu_c"] is not None]
    gpu_vals = [float(s["max_gpu_c"]) for s in samples if s["max_gpu_c"] is not None]
    for sm in summaries:
        if sm["max_cpu_c"] is not None:
            cpu_vals.append(float(sm["max_cpu_c"]))
        if sm["max_gpu_c"] is not None:
            gpu_vals.append(float(sm["max_gpu_c"]))

    peak_cpu_c = max(cpu_vals) if cpu_vals else None
    peak_gpu_c = max(gpu_vals) if gpu_vals else None
    invalid_total = sum(int(sm["invalid"]) for sm in summaries)
    dual_bank_valid = any(
        int(s["valid_bank0"], 16) > 0 and int(s["valid_bank1"], 16) > 0 for s in samples
    ) if samples else bool(summaries)

    recovered = True
    if len(samples) >= 2:
        last_cpu = samples[-1]["max_cpu_c"]
        if peak_cpu_c is not None and last_cpu is not None:
            recovered = float(last_cpu) <= float(peak_cpu_c) + 0.5
        if int(samples[-1]["cpu_lvl"]) > max(int(s["cpu_lvl"]) for s in samples):
            recovered = False

    ceiling_ok = (
        peak_cpu_c is not None
        and peak_gpu_c is not None
        and peak_cpu_c <= float(max_cpu_c)
        and peak_gpu_c <= float(max_gpu_c)
    )
    return {
        "sample_count": len(samples),
        "summary_count": len(summaries),
        "invalid_total": invalid_total,
        "dual_bank_valid": dual_bank_valid,
        "peak_cpu_c": peak_cpu_c,
        "peak_gpu_c": peak_gpu_c,
        "max_cpu_ceiling_c": float(max_cpu_c),
        "max_gpu_ceiling_c": float(max_gpu_c),
        "ceiling_ok": ceiling_ok,
        "recovered": recovered,
        "ok": (
            (len(samples) > 0 or len(summaries) > 0)
            and invalid_total == 0
            and dual_bank_valid
            and ceiling_ok
            and recovered
        ),
    }


def analyze_wave_klog_metrics(klog_text: str) -> dict[str, Any]:
    bo_samples = 0
    bo_pool_mib = 0
    bo_peak_mib = 0
    bo_last_in_use_mib = 0
    bo_fell_back_max = 0
    for line in klog_text.splitlines():
        m = RE_GPU_BO_POOL.search(line)
        if m:
            bo_samples += 1
            bo_pool_mib = max(bo_pool_mib, int(m.group(1)))
            bo_last_in_use_mib = int(m.group(2))
            bo_peak_mib = max(bo_peak_mib, int(m.group(3)))
            bo_fell_back_max = max(bo_fell_back_max, int(m.group(4)))

    slot_reject_lines = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln) and RE_GPU_SLOT_REJECT.search(ln)
    ]
    smmu_fault_lines = [
        ln.strip()
        for ln in klog_text.splitlines()
        if not RE_BOOT_ARGS_ECHO.search(ln)
        and RE_SMMU_FAULT.search(ln)
        and not RE_SMMU_BENIGN_VPU_FSR.search(ln)
    ]
    return {
        "bo_samples": bo_samples,
        "bo_pool_mib": bo_pool_mib,
        "bo_peak_mib": bo_peak_mib,
        "bo_last_in_use_mib": bo_last_in_use_mib,
        "bo_fell_back_max": bo_fell_back_max,
        "slot_reject_count": len(slot_reject_lines),
        "smmu_fault_count": len(smmu_fault_lines),
    }


class WaveDeviceClient:
    """Direct no-proxy HTTP client for `:8089` (`zizhand`) with explicit timeouts."""

    def __init__(
        self,
        host: str,
        *,
        debugd_port: int = DEFAULT_DEBUGD_PORT,
        token: str = "",
        timeout: float = 15.0,
        settle_scale: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host = host
        self.debugd_port = int(debugd_port)
        self.token = token
        self.timeout = float(timeout)
        self._open_settle_scale = float(settle_scale)
        self._open_sleep_fn = sleep_fn
        self._open_clock_fn = clock_fn
        self._last_open_ts: float | None = None
        self._last_open_target: str = ""
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def configure_open_pacing(
        self,
        *,
        settle_scale: float,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        """Configure pacing clock/sleep for single-slot `/api/open` anti-overwrite protection."""
        self._open_settle_scale = float(settle_scale)
        self._open_sleep_fn = sleep_fn
        self._open_clock_fn = clock_fn
        self._last_open_ts = None
        self._last_open_target = ""

    def debugd_request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"http://{self.host}:{self.debugd_port}{path}"
        if params:
            q = {k: str(v) for k, v in params.items() if v is not None}
            if q:
                url += "?" + urllib.parse.urlencode(q)
        headers = {"Connection": "close"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        body = b"" if method.upper() == "POST" else None
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        eff_to = float(self.timeout if timeout is None else timeout)
        try:
            with self._opener.open(req, timeout=eff_to) as resp:
                return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read()
            except Exception:
                err_body = b""
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            return int(exc.code), {}, err_body
        except Exception as exc:
            return 0, {}, repr(exc).encode("utf-8", errors="replace")

    def debugd_status(self, *, timeout: float = 5.0) -> tuple[int, dict[str, Any]]:
        code, _hdrs, raw = self.debugd_request("GET", "/api/status", timeout=timeout)
        if code == 404:
            code, _hdrs, raw = self.debugd_request("GET", "/health", timeout=timeout)
        if code != 200 or not raw:
            return code, {}
        try:
            doc = json.loads(raw.decode("utf-8", errors="replace"))
            return code, doc if isinstance(doc, dict) else {}
        except ValueError:
            return code, {}

    def keepalive(self, seconds: int = 480, *, timeout: float = 10.0) -> int:
        code, _, _ = self.debugd_request("POST", "/api/keepalive", {"seconds": int(seconds)}, timeout=timeout)
        return code

    def open_target(self, target: str, *, timeout: float = 15.0) -> int:
        if self._open_settle_scale > 0.0 and self._last_open_ts is not None:
            min_gap = (
                OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S
                if self._last_open_target.startswith("bundle:")
                else OPEN_TARGET_MIN_GAP_S
            )
            req_gap = min_gap * self._open_settle_scale
            elapsed = self._open_clock_fn() - self._last_open_ts
            if 0.0 <= elapsed < req_gap:
                self._open_sleep_fn(req_gap - elapsed)
        code, _, _ = self.debugd_request("POST", "/api/open", {"target": target}, timeout=timeout)
        self._last_open_ts = self._open_clock_fn()
        self._last_open_target = str(target or "")
        return code

    def tap(self, x: int, y: int, *, scale: int = 2, ms: int = 55, panel: str = "inner", timeout: float = 12.0) -> int:
        code, _, _ = self.debugd_request(
            "POST",
            "/api/input",
            {"op": "tap", "panel": panel, "x": int(x) * scale, "y": int(y) * scale, "ms": int(ms)},
            timeout=timeout,
        )
        return code

    def swipe(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        *,
        scale: int = 2,
        ms: int = 180,
        steps: int = 12,
        panel: str = "inner",
        timeout: float = 12.0,
    ) -> int:
        code, _, _ = self.debugd_request(
            "POST",
            "/api/input",
            {
                "op": "swipe",
                "panel": panel,
                "x0": int(x0) * scale,
                "y0": int(y0) * scale,
                "x1": int(x1) * scale,
                "y1": int(y1) * scale,
                "ms": int(ms),
                "steps": int(steps),
            },
            timeout=timeout,
        )
        return code

    def press_key(self, name: str, *, ms: int = 75, timeout: float = 12.0) -> int:
        code, _, _ = self.debugd_request("POST", "/api/input", {"op": "key", "name": name, "ms": int(ms)}, timeout=timeout)
        return code

    def capture_shot(
        self,
        out_path: Path,
        *,
        panel: str = "inner",
        scale: int = 2,
        timeout: float = 25.0,
    ) -> dict[str, Any]:
        code, _hdrs, raw = self.debugd_request(
            "GET",
            "/api/screenshot",
            {"panel": panel, "scale": int(scale), "format": "png", "quality": 85},
            timeout=timeout,
        )
        if code != 200 or not raw:
            return {"name": out_path.name, "path": str(out_path), "ok": False, "shot_http": code, "error": f"http_{code}"}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        info = analyze_png(out_path)
        info["shot_http"] = code
        return info

    def fetch_klog(self, since: int = 0, *, max_bytes: int = 4 * 1024 * 1024, timeout: float = 30.0) -> tuple[str, int]:
        cursor = max(0, int(since))
        buf = bytearray()
        snapshot_end: int | None = None
        for _ in range(256):
            code, hdrs, raw = self.debugd_request(
                "GET",
                "/api/klog",
                {"since": cursor, "zone": 0, "max": 65536},
                timeout=timeout,
            )
            if code != 200:
                break
            if raw:
                buf.extend(raw)
            next_seq = int(hdrs.get("x-zizhan-next-seq", str(cursor + len(raw))) or (cursor + len(raw)))
            total_seq = int(hdrs.get("x-zizhan-total-seq", str(next_seq)) or next_seq)
            progressed = next_seq > cursor
            cursor = next_seq
            if snapshot_end is None:
                snapshot_end = total_seq
            if not progressed or cursor >= snapshot_end or len(buf) >= max_bytes:
                break
        return buf.decode("latin-1", errors="replace"), cursor


def _sleep_with_wake_guard(
    client: WaveDeviceClient,
    duration_s: float,
    *,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
    budget_deadline: float | None = None,
    wake_interval_s: float = AUTO_LOCK_WAKE_INTERVAL_S,
    keepalive_s: int = 480,
) -> None:
    """Sleep in <=25s slices, pulsing `open wake` + `keepalive` to defeat iPadOS 18 2-min auto-lock."""
    if settle_scale <= 0.0 or duration_s <= 0.0:
        return
    rem = float(duration_s) * float(settle_scale)
    interval = max(1.0, float(wake_interval_s))
    while rem > 0.0:
        if budget_deadline is not None:
            left = budget_deadline - clock_fn()
            if left <= 0.0:
                break
            rem = min(rem, left)
        chunk = min(rem, interval)
        if chunk <= 0.0:
            break
        sleep_fn(chunk)
        rem -= chunk
        if rem > 0.0:
            client.open_target("wake", timeout=12.0)
            client.tap(HID_KEEPALIVE_TAP_XY[0], HID_KEEPALIVE_TAP_XY[1], scale=2, ms=20, timeout=12.0)
            client.keepalive(keepalive_s, timeout=10.0)


def _run_uat30_vpu_boundary(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    vpu_cycles: int,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float] = time.monotonic,
    budget_deadline: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-30: VPU boundary decode (dynres, seek, bg/fg suspend-resume, quarantine=0, smmu_fault=0)."""
    shots: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        _sleep_with_wake_guard(
            client,
            sec,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )

    http_rcs: list[int] = []
    cycles_done = 0
    for _ in range(max(1, int(vpu_cycles))):
        if budget_deadline is not None and clock_fn() >= budget_deadline:
            break
        client.keepalive(480, timeout=10.0)
        client.open_target("wake", timeout=12.0)
        http_rcs.append(client.open_target("zizhancompat://media", timeout=15.0))
        _slp(1.5)
        http_rcs.append(client.open_target("zizhancompat://record", timeout=20.0))
        _slp(2.0)
        # Foreground/background suspend & resume cycle
        http_rcs.append(client.open_target("bundle:com.apple.Preferences", timeout=15.0))
        _slp(1.0)
        http_rcs.append(client.open_target("bundle:com.zizhan.compatsuite", timeout=15.0))
        _slp(1.5)
        cycles_done += 1

    sh_vpu = client.capture_shot(shots_dir / "uat30-vpu-boundary.png", timeout=25.0)
    shots.append(sh_vpu)

    full_klog, _ = client.fetch_klog(0, max_bytes=3 * 1024 * 1024, timeout=30.0)
    vpu = parse_vpu_klog(full_klog)
    ok = (
        cycles_done >= 1
        and all(rc == 200 for rc in http_rcs)
        and bool(sh_vpu.get("ok"))
        and vpu["vt_fail_count"] == 0
        and vpu["max_quarantine"] == 0
        and vpu["smmu_fault_count"] == 0
        and (vpu["vt_pass_count"] > 0 or vpu["vt_dynres_count"] > 0)
    )
    return (
        {
            "uat": "UAT-30",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "cycles": cycles_done,
            "vpu_metrics": vpu,
            "shot_ok": bool(sh_vpu.get("ok")),
        },
        shots,
    )


def _run_uat41_silent_mic_capture(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    mic_duration_s: float,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float] = time.monotonic,
    budget_deadline: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-41: Silent microphone capture ring (`96k -> 48k` decimation, zero seqlock timeouts)."""
    shots: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        _sleep_with_wake_guard(
            client,
            sec,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )

    eff_mic_s = max(2.0, float(mic_duration_s))
    if budget_deadline is not None:
        rem = max(2.0, budget_deadline - clock_fn() - 15.0)
        eff_mic_s = min(eff_mic_s, rem)

    client.keepalive(480, timeout=10.0)
    client.open_target("wake", timeout=12.0)
    af_http = client.open_target("zizhancompat://audiofocus", timeout=15.0)
    _slp(1.2)
    rec_http = client.open_target("bundle:com.apple.VoiceMemos", timeout=15.0)
    _slp(min(2.0, max(0.5, eff_mic_s * 0.25)))
    tap_http = client.tap(540, 820, scale=2, ms=60, timeout=12.0)
    _slp(max(1.0, eff_mic_s * 0.5))
    client.open_target("wake", timeout=12.0)
    sh_mic = client.capture_shot(shots_dir / "uat41-silent-mic-capture.png", timeout=25.0)
    shots.append(sh_mic)
    stop_http = client.tap(540, 820, scale=2, ms=60, timeout=12.0)
    _slp(1.0)

    full_klog, _ = client.fetch_klog(0, max_bytes=3 * 1024 * 1024, timeout=30.0)
    mic = parse_mic_capture_klog(full_klog)
    ok = (
        af_http == 200
        and rec_http == 200
        and tap_http == 200
        and stop_http == 200
        and bool(sh_mic.get("ok"))
        and bool(mic["speaker_silence_intact"])
        and bool(mic["frames_48k_grew"])
        and int(mic["overflow_total"]) == 0
        and int(mic["seqlock_error_count"]) == 0
    )
    return (
        {
            "uat": "UAT-41",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "mic_duration_s": float(eff_mic_s),
            "mic_metrics": mic,
            "shot_ok": bool(sh_mic.get("ok")),
        },
        shots,
    )


def _run_uat50_bt_h4_ibs(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    bt_cycles: int,
    triage_mod: Any,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float] = time.monotonic,
    budget_deadline: float | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-50: Periodic Bluetooth / BLE scan probes, `ZIZHAN_BT_PROBE` fail=0, H4 sync=0, 0 bluetoothd crashes."""
    shots: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        _sleep_with_wake_guard(
            client,
            sec,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )

    cycles = max(1, int(bt_cycles))
    http_rcs: list[int] = []
    last_wake_t = clock_fn()
    hid_keepalive_taps = 0
    completed_cycles = 0
    for idx in range(cycles):
        if budget_deadline is not None and clock_fn() >= budget_deadline:
            break
        now = clock_fn()
        if idx == 0 or (idx % 3 == 0) or (now - last_wake_t) >= AUTO_LOCK_WAKE_INTERVAL_S:
            client.keepalive(480, timeout=10.0)
            client.open_target("wake", timeout=12.0)
            client.tap(HID_KEEPALIVE_TAP_XY[0], HID_KEEPALIVE_TAP_XY[1], scale=2, ms=20, timeout=12.0)
            hid_keepalive_taps += 1
            last_wake_t = clock_fn()
        http_rcs.append(client.open_target("zizhancompat://bleprobe", timeout=15.0))
        _slp(1.0)
        http_rcs.append(client.open_target("pane:Bluetooth", timeout=15.0))
        _slp(1.0)
        completed_cycles += 1
        if idx == 0 or idx == cycles - 1:
            sh = client.capture_shot(shots_dir / f"uat50-bt-cycle{idx + 1}.png", timeout=25.0)
            shots.append(sh)
    if completed_cycles > 0 and len(shots) < 2 and cycles > 1:
        sh_last = client.capture_shot(shots_dir / f"uat50-bt-cycle{completed_cycles}.png", timeout=25.0)
        shots.append(sh_last)

    full_klog, _ = client.fetch_klog(0, max_bytes=3 * 1024 * 1024, timeout=30.0)
    bt = parse_bt_klog(full_klog)
    raw_crashes = triage_mod.parse_log_crashes(full_klog, source_name="uat50-bt")
    bt_crashes = [c for c in raw_crashes if "bluetooth" in str(c.get("process", "")).lower()]
    shots_ok = len(shots) > 0 and all(bool(s.get("ok")) for s in shots)
    ok = (
        completed_cycles >= 1
        and all(rc == 200 for rc in http_rcs)
        and shots_ok
        and bool(bt["mode4_active"])
        and int(bt["bridge_fail_max"]) == 0
        and int(bt["bt_probe_fail_count"]) == 0
        and int(bt["h4_sync_error_count"]) == 0
        and int(bt["bleprobe_ok_count"]) >= 1
        and len(bt_crashes) == 0
    )
    return (
        {
            "uat": "UAT-50",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "cycles": completed_cycles,
            "hid_keepalive_taps": hid_keepalive_taps,
            "bt_metrics": bt,
            "bluetoothd_crash_count": len(bt_crashes),
            "shots_ok": shots_ok,
        },
        shots,
    )


def _run_uat52_thermal_dual_cluster(
    *,
    client: WaveDeviceClient,
    shots_dir: Path,
    load_s: float,
    cooldown_s: float,
    max_cpu_c: float,
    max_gpu_c: float,
    settle_scale: float,
    sleep_fn: Callable[[float], None],
    clock_fn: Callable[[], float],
    budget_deadline: float | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """UAT-52: Controlled load + dual-bank TSENS / EPSS curve + post-load thermal recovery."""
    shots: list[dict[str, Any]] = []
    status_curve: list[dict[str, Any]] = []

    def _slp(sec: float) -> None:
        _sleep_with_wake_guard(
            client,
            sec,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )

    eff_load_s = max(5.0, float(load_s))
    eff_cool_s = max(3.0, float(cooldown_s))
    if budget_deadline is not None:
        rem = budget_deadline - clock_fn() - 25.0
        avail = max(6.0, rem)
        total_req = eff_load_s + eff_cool_s
        if total_req > avail:
            load_frac = eff_load_s / max(1.0, total_req)
            eff_load_s = round(max(4.0, avail * load_frac), 2)
            eff_cool_s = round(max(2.0, avail - eff_load_s), 2)

    t0 = clock_fn()
    last_wake_t = t0
    wake_count = 0
    hid_keepalive_taps = 0

    def _pulse_wake(*, force: bool = False) -> None:
        nonlocal last_wake_t, wake_count, hid_keepalive_taps
        now = clock_fn()
        if force or (now - last_wake_t) >= AUTO_LOCK_WAKE_INTERVAL_S:
            client.open_target("wake", timeout=12.0)
            client.tap(HID_KEEPALIVE_TAP_XY[0], HID_KEEPALIVE_TAP_XY[1], scale=2, ms=20, timeout=12.0)
            client.keepalive(480, timeout=10.0)
            last_wake_t = clock_fn()
            wake_count += 1
            hid_keepalive_taps += 1

    # Baseline wake + status sample
    _pulse_wake(force=True)
    code0, st0 = client.debugd_status(timeout=5.0)
    if code0 == 200:
        status_curve.append(
            {
                "phase": "baseline",
                "t_s": 0.0,
                "cpu_thermal_lvl": int(st0.get("cpu_thermal_lvl", 0) or 0),
                "gpu_thermal_lvl": int(st0.get("gpu_thermal_lvl", 0) or 0),
            }
        )

    # Controlled graphics/compute load phase (every <=25s / every 5 ticks sends `open wake` + `keepalive`)
    load_targets = ("zizhancompat://gfxprobe", "zizhancompat://mempressure?mb=256", "zizhancompat://netstress")
    iters = max(2, int(round(eff_load_s / 5.0)))
    step_load_s = min(5.0, eff_load_s / max(1, iters))
    for i in range(iters):
        if budget_deadline is not None and clock_fn() >= budget_deadline - eff_cool_s - 10.0:
            break
        if i > 0 and i % 5 == 0:
            _pulse_wake(force=True)
        else:
            _pulse_wake(force=False)
        client.open_target(load_targets[i % len(load_targets)], timeout=20.0)
        _slp(step_load_s)
        code_i, st_i = client.debugd_status(timeout=5.0)
        if code_i == 200:
            status_curve.append(
                {
                    "phase": "load",
                    "t_s": round(clock_fn() - t0, 2),
                    "cpu_thermal_lvl": int(st_i.get("cpu_thermal_lvl", 0) or 0),
                    "gpu_thermal_lvl": int(st_i.get("gpu_thermal_lvl", 0) or 0),
                }
            )

    _pulse_wake(force=True)
    sh_load = client.capture_shot(shots_dir / "uat52-thermal-load.png", timeout=25.0)
    shots.append(sh_load)

    # Unload and monitor thermal recovery (with periodic `open wake` to prevent 2-min auto-lock)
    client.press_key("home", ms=70, timeout=12.0)
    cool_steps = max(2, int(round(eff_cool_s / 5.0)))
    step_cool_s = min(5.0, eff_cool_s / max(1, cool_steps))
    for j in range(cool_steps):
        if budget_deadline is not None and clock_fn() >= budget_deadline - 10.0:
            break
        if j > 0 and j % 5 == 0:
            _pulse_wake(force=True)
        else:
            _pulse_wake(force=False)
        _slp(step_cool_s)
        code_c, st_c = client.debugd_status(timeout=5.0)
        if code_c == 200:
            status_curve.append(
                {
                    "phase": "cooldown",
                    "t_s": round(clock_fn() - t0, 2),
                    "cpu_thermal_lvl": int(st_c.get("cpu_thermal_lvl", 0) or 0),
                    "gpu_thermal_lvl": int(st_c.get("gpu_thermal_lvl", 0) or 0),
                }
            )

    full_klog, _ = client.fetch_klog(0, max_bytes=4 * 1024 * 1024, timeout=30.0)
    therm = parse_thermal_klog(full_klog, max_cpu_c=max_cpu_c, max_gpu_c=max_gpu_c)
    ok = bool(therm["ok"]) and bool(sh_load.get("ok")) and len(status_curve) >= 2
    return (
        {
            "uat": "UAT-52",
            "status": "PASS" if ok else "FAIL",
            "ok": ok,
            "effective_load_s": eff_load_s,
            "effective_cooldown_s": eff_cool_s,
            "wake_pulses": wake_count,
            "hid_keepalive_taps": hid_keepalive_taps,
            "status_curve_points": len(status_curve),
            "status_curve": status_curve,
            "thermal_metrics": therm,
            "shot_ok": bool(sh_load.get("ok")),
        },
        shots,
    )


def evaluate_wave_verdict(
    *,
    stages: dict[str, dict[str, Any]],
    shots: list[dict[str, Any]],
    klog_stats: dict[str, Any],
    health_rc: int,
    health_text: str,
    doctor_report: dict[str, Any],
    triage_report: dict[str, Any],
) -> dict[str, Any]:
    failure_reasons: list[str] = []

    shots_total = len(shots)
    shots_ok = sum(1 for s in shots if s.get("ok") is True)
    black_shots = [str(s.get("name") or "unknown") for s in shots if s.get("ok") is not True]
    if shots_total > 0 and black_shots:
        failure_reasons.append(f"black_or_invalid_shots:{','.join(black_shots)}")

    doc_verdict = str(doctor_report.get("overall_verdict") or doctor_report.get("verdict") or "")
    doc_redlines = doctor_report.get("redlines") or {}
    if isinstance(doc_redlines, dict):
        cats = doc_redlines.get("categories") if isinstance(doc_redlines.get("categories"), dict) else doc_redlines
        redline_categories = len(cats)
        redline_hits = sum(int(v.get("count", 0)) for v in cats.values() if isinstance(v, dict))
    else:
        redline_categories = 0
        redline_hits = 0 if doc_verdict == "PASS" else 1
    if doc_verdict != "PASS" or redline_hits != 0 or redline_categories < MIN_REDLINE_CATEGORIES:
        failure_reasons.append(
            f"klog_doctor_failed:verdict={doc_verdict},hits={redline_hits},cats={redline_categories}"
        )

    bo_samples = int(klog_stats.get("bo_samples", 0))
    bo_fell_back_max = int(klog_stats.get("bo_fell_back_max", 0))
    gpu_bo_ok = bo_samples > 0 and bo_fell_back_max == 0
    if not gpu_bo_ok:
        failure_reasons.append(f"gpu_bo_pool_failed:samples={bo_samples},fell_back={bo_fell_back_max}")

    slot_reject = int(klog_stats.get("slot_reject_count", 0))
    smmu_fault = int(klog_stats.get("smmu_fault_count", 0))
    if slot_reject != 0 or smmu_fault != 0:
        failure_reasons.append(f"gpu_faults:slot_reject={slot_reject},smmu_fault={smmu_fault}")

    triage_blocking = int(triage_report.get("blocking_crash_count", 0))
    triage_total = int(triage_report.get("crash_count", 0))
    if triage_blocking != 0:
        failure_reasons.append(f"crash_triage_blocking:{triage_blocking}")

    m_cr = RE_HEALTH_CRASHES.search(health_text or "")
    health_crashes = int(m_cr.group(1)) if m_cr else (-1 if health_rc != 0 else 0)
    m_split = RE_HEALTH_DAEMON_SPLIT.search(health_text or "")
    if m_split is not None:
        ui_core = int(m_split.group(1))
        telemetry_bg = int(m_split.group(2))
        unclassified = max(0, health_crashes - ui_core - telemetry_bg) if health_crashes >= 0 else 0
        health_blocking = ui_core + unclassified
    else:
        health_blocking = health_crashes
    if health_rc != 0 or health_blocking != 0:
        failure_reasons.append(f"health_failed:rc={health_rc},blocking={health_blocking}")

    stages_ok = True
    for key, st in stages.items():
        if st.get("status") == "SKIPPED":
            continue
        if st.get("ok") is not True:
            stages_ok = False
            failure_reasons.append(f"stage_failed:{key}:{st.get('status')}")

    checks = {
        "stages_ok": stages_ok,
        "shots_valid_nonblack_ok": shots_total == 0 or shots_ok == shots_total,
        "klog_doctor_0_of_13_ok": (
            doc_verdict == "PASS" and redline_hits == 0 and redline_categories >= MIN_REDLINE_CATEGORIES
        ),
        "gpu_bo_pool_zero_fallback_ok": gpu_bo_ok,
        "zero_slot_reject_and_smmu_fault_ok": slot_reject == 0 and smmu_fault == 0,
        "crash_triage_zero_blocking_ok": triage_blocking == 0,
        "health_zero_blocking_ok": health_rc == 0 and health_blocking == 0,
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "failure_reasons": failure_reasons,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "black_shots": black_shots,
        "doctor_verdict": doc_verdict,
        "redline_hits": redline_hits,
        "redline_categories": redline_categories,
        "bo_fell_back_max": bo_fell_back_max,
        "triage_crash_count": triage_total,
        "triage_blocking_count": triage_blocking,
        "health_rc": health_rc,
        "health_blocking_crashes": health_blocking,
    }


def run_wave_session(
    *,
    client: WaveDeviceClient,
    out_dir: Path,
    vpu_cycles: int = DEFAULT_VPU_CYCLES,
    mic_duration_s: float = DEFAULT_MIC_DURATION_S,
    bt_cycles: int = DEFAULT_BT_CYCLES,
    thermal_load_s: float = DEFAULT_THERMAL_LOAD_S,
    thermal_cooldown_s: float = DEFAULT_THERMAL_COOLDOWN_S,
    thermal_max_cpu_c: float = DEFAULT_THERMAL_MAX_CPU_C,
    thermal_max_gpu_c: float = DEFAULT_THERMAL_MAX_GPU_C,
    skip_uat30: bool = False,
    skip_uat41: bool = False,
    skip_uat50: bool = False,
    skip_uat52: bool = False,
    settle_scale: float = 1.0,
    budget_deadline: float | None = None,
    zctl_health_fn: Callable[[str], Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)

    doctor_mod = _load_sibling_module("zizhan-klog-doctor.py")
    triage_mod = _load_sibling_module("zizhan-crash-triage.py")

    stages: dict[str, dict[str, Any]] = {}
    all_shots: list[dict[str, Any]] = []

    def _within_budget() -> bool:
        return budget_deadline is None or clock_fn() < budget_deadline

    if hasattr(client, "configure_open_pacing"):
        client.configure_open_pacing(settle_scale=settle_scale, sleep_fn=sleep_fn, clock_fn=clock_fn)

    client.keepalive(480, timeout=10.0)
    client.open_target("wake", timeout=15.0)
    client.open_target("unlock", timeout=15.0)
    _sleep_with_wake_guard(
        client,
        1.2,
        settle_scale=settle_scale,
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
        budget_deadline=budget_deadline,
    )

    if skip_uat30:
        stages["uat30_vpu_boundary"] = {"uat": "UAT-30", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat30_vpu_boundary"] = {"uat": "UAT-30", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        st30, sh30 = _run_uat30_vpu_boundary(
            client=client,
            shots_dir=shots_dir,
            vpu_cycles=vpu_cycles,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )
        stages["uat30_vpu_boundary"] = st30
        all_shots.extend(sh30)

    if skip_uat41:
        stages["uat41_silent_mic"] = {"uat": "UAT-41", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat41_silent_mic"] = {"uat": "UAT-41", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.keepalive(480, timeout=10.0)
        client.open_target("wake", timeout=12.0)
        st41, sh41 = _run_uat41_silent_mic_capture(
            client=client,
            shots_dir=shots_dir,
            mic_duration_s=mic_duration_s,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )
        stages["uat41_silent_mic"] = st41
        all_shots.extend(sh41)

    if skip_uat50:
        stages["uat50_bt_h4_ibs"] = {"uat": "UAT-50", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat50_bt_h4_ibs"] = {"uat": "UAT-50", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.keepalive(480, timeout=10.0)
        client.open_target("wake", timeout=12.0)
        st50, sh50 = _run_uat50_bt_h4_ibs(
            client=client,
            shots_dir=shots_dir,
            bt_cycles=bt_cycles,
            triage_mod=triage_mod,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )
        stages["uat50_bt_h4_ibs"] = st50
        all_shots.extend(sh50)

    if skip_uat52:
        stages["uat52_thermal_dual_cluster"] = {"uat": "UAT-52", "status": "SKIPPED", "ok": True}
    elif not _within_budget():
        stages["uat52_thermal_dual_cluster"] = {"uat": "UAT-52", "status": "SKIPPED_BUDGET", "ok": False}
    else:
        client.keepalive(480, timeout=10.0)
        client.open_target("wake", timeout=12.0)
        st52, sh52 = _run_uat52_thermal_dual_cluster(
            client=client,
            shots_dir=shots_dir,
            load_s=thermal_load_s,
            cooldown_s=thermal_cooldown_s,
            max_cpu_c=thermal_max_cpu_c,
            max_gpu_c=thermal_max_gpu_c,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            budget_deadline=budget_deadline,
        )
        stages["uat52_thermal_dual_cluster"] = st52
        all_shots.extend(sh52)

    client.open_target("wake", timeout=12.0)
    client.keepalive(360, timeout=10.0)
    klog_text, _ = client.fetch_klog(0, max_bytes=4 * 1024 * 1024, timeout=45.0)
    (out_dir / "klog-vpu-mic-bt-thermal.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="wave-vpu-mic-bt-thermal",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-vpu-mic-bt-thermal.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    if zctl_health_fn is not None:
        hl = zctl_health_fn(client.host)
        health_rc = int(getattr(hl, "returncode", 1))
        health_text = (getattr(hl, "stdout", "") or "").strip()
    else:
        st_code, _ = client.debugd_status(timeout=6.0)
        health_rc = 0 if st_code == 200 else 1
        ui_core = int(triage_rep.get("blocking_crash_count", 0))
        tel_bg = int(triage_rep.get("telemetry_bg_crash_count", 0))
        tot_cr = int(triage_rep.get("crash_count", 0))
        health_text = f"Crashes: {tot_cr}\nDaemon split: ui_core={ui_core} telemetry_bg={tel_bg}"

    klog_stats = analyze_wave_klog_metrics(klog_text)
    verdict = evaluate_wave_verdict(
        stages=stages,
        shots=all_shots,
        klog_stats=klog_stats,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
    )
    return {
        "schema": "zizhan-wave-vpu-mic-bt-thermal-v1",
        "stages": stages,
        "shots": all_shots,
        "health": health_text,
        "health_rc": health_rc,
        "klog_bytes": len(klog_text),
        "klog_stats": klog_stats,
        "klog_doctor": {
            "verdict": doctor_rep.get("overall_verdict") or doctor_rep.get("verdict"),
            "redlines": doctor_rep.get("redlines"),
        },
        "crash_triage": {
            "crash_count": triage_rep.get("crash_count", 0),
            "blocking_crash_count": triage_rep.get("blocking_crash_count", 0),
            "telemetry_bg_crash_count": triage_rep.get("telemetry_bg_crash_count", 0),
            "categories_summary": triage_rep.get("categories_summary", {}),
        },
        "wave_verdict": verdict,
    }


def _default_return_to_android(
    *,
    src_root: Path,
    stock_boot: Path,
    host: str | None,
    debugd_port: int,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any],
) -> dict[str, Any]:
    reboot_rc = -1
    if host:
        zctl_cmd = [
            sys.executable,
            str(REPO_ROOT / "tools/zizhan/mac/zctl.py"),
            "--host",
            host,
            "--port",
            str(int(debugd_port)),
            "reboot",
            "android",
        ]
        try:
            r = run_cmd_fn(zctl_cmd, env=env, timeout=25.0)
            reboot_rc = int(getattr(r, "returncode", 1))
        except Exception:
            reboot_rc = -1

    wa_cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/wait-android.py"),
        "--timeout",
        "120",
        "--interval",
        "3",
    ]
    wa_rc = -1
    wa_out = ""
    try:
        wr = run_cmd_fn(wa_cmd, env=env, timeout=160.0)
        wa_rc = int(getattr(wr, "returncode", 1))
        wa_out = (getattr(wr, "stdout", "") or "")[-300:]
    except Exception as exc:
        wa_out = repr(exc)

    if wa_rc == 0:
        return {
            "return_android_ok": True,
            "return_via": "zctl-reboot-android+wait-android" if reboot_rc == 0 else "pong-autoreset+wait-android",
            "zctl_reboot_rc": reboot_rc,
            "wait_android_rc": wa_rc,
        }

    if stock_boot.is_file():
        orch_mod = _load_sibling_module("post-replug-orchestrator.py")
        ret = orch_mod.return_to_android_from_ios(
            src_root=src_root,
            stock_boot=stock_boot,
            host=host,
            env=env,
        )
        ret.setdefault("zctl_reboot_rc", reboot_rc)
        ret.setdefault("wait_android_rc", wa_rc)
        return ret

    return {
        "return_android_ok": False,
        "return_via": "failed",
        "zctl_reboot_rc": reboot_rc,
        "wait_android_rc": wa_rc,
        "wait_android_out": wa_out,
    }


def _load_dbg_token(src: Path) -> str:
    tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if tok:
        return tok
    tf = src / "work/.zizhan-dbg-token"
    if tf.is_file():
        return tf.read_text(encoding="utf-8", errors="ignore").strip()
    return ""


def _resolve_boot_via_default() -> str:
    raw = os.environ.get("ZIZHAN_BOOT_VIA", "usb-attach").strip().lower()
    return raw if raw in ("usb-attach", "boot-sh", "esp-boot") else "usb-attach"


def build_parser(src: Path | None = None) -> argparse.ArgumentParser:
    src = src or DEFAULT_SRC
    default_img = src / "out/unattended-v70-tier1-silent/pong-xnu-initial.img"
    default_out = src / "work/wave-vpu-mic-bt-thermal"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended 8-core pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, and summary.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--boot-sh", default=str(REPO_ROOT / "tools/zizhan/mac/boot.sh"))
    ap.add_argument("--host", default="", help="Optional explicit debugd host")
    ap.add_argument("--debugd-port", type=int, default=DEFAULT_DEBUGD_PORT)
    ap.add_argument("--vpu-cycles", type=int, default=DEFAULT_VPU_CYCLES)
    ap.add_argument("--mic-duration-s", type=float, default=DEFAULT_MIC_DURATION_S)
    ap.add_argument("--bt-cycles", type=int, default=DEFAULT_BT_CYCLES)
    ap.add_argument("--thermal-load-s", type=float, default=DEFAULT_THERMAL_LOAD_S)
    ap.add_argument("--thermal-cooldown-s", type=float, default=DEFAULT_THERMAL_COOLDOWN_S)
    ap.add_argument("--thermal-max-cpu-c", type=float, default=DEFAULT_THERMAL_MAX_CPU_C)
    ap.add_argument("--thermal-max-gpu-c", type=float, default=DEFAULT_THERMAL_MAX_GPU_C)
    ap.add_argument("--skip-uat30", action="store_true", help="Skip UAT-30 VPU boundary decode stage")
    ap.add_argument("--skip-uat41", action="store_true", help="Skip UAT-41 silent microphone capture stage")
    ap.add_argument("--skip-uat50", action="store_true", help="Skip UAT-50 Bluetooth H4/IBS stage")
    ap.add_argument("--skip-uat52", action="store_true", help="Skip UAT-52 dual-cluster thermal stage")
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true", help="Zero-device silent image preflight only")
    return ap


def run_wave_main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    discover_fn: Callable[[float], str] | None = None,
    zctl_health_fn: Callable[[str], Any] | None = None,
    return_android_fn: Callable[..., dict[str, Any]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> int:
    src = Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    args = build_parser(src).parse_args(argv)

    img = Path(args.image)
    out_dir = Path(args.out)
    stock_boot = Path(args.stock_boot)

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src)
    env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    env["PATH"] = f"{src}/venv/bin:{os.path.expanduser('~/.local/bin')}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

    daily_mod = _load_sibling_module("daily-use-regression.py")
    effective_return_via = daily_mod.resolve_default_return_via(args.boot_via, args.return_via, env=env)
    pf_cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/zizhan/mac/daily-use-regression.py"),
        "--mode",
        "daily",
        "--require-silent-bootargs",
        "--image",
        str(img),
        "--dry-run",
    ]
    if args.boot_via == "esp-boot":
        pf_cmd.extend(["--boot-via", "esp-boot"])

    ok_silent, why_silent, img_meta = verify_silent_wave_image(img)

    if args.dry_run:
        if not ok_silent:
            print(f"DRY_RUN REFUSED: {why_silent}", file=sys.stderr)
            return 2
        pf = run_cmd_fn(pf_cmd, env=env, timeout=30.0)
        if int(getattr(pf, "returncode", 1)) != 0:
            print(
                f"DRY_RUN REFUSED: daily-use-regression preflight rc={getattr(pf, 'returncode', 1)}: "
                f"{getattr(pf, 'stderr', '') or getattr(pf, 'stdout', '')}",
                file=sys.stderr,
            )
            return 2
        print(
            f"DRY_RUN OK: wave-vpu-mic-bt-thermal image={img.name} boot_via={args.boot_via} check={why_silent} "
            f"thermal_load={args.thermal_load_s}s out={out_dir}"
        )
        return 0

    if not ok_silent:
        print(f"PREFLIGHT REFUSED: {why_silent}", file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-vpu-mic-bt-thermal-v1",
        "started_at": now_cst(),
        "img": str(img),
        "img_meta": img_meta,
        "out": str(out_dir),
        "boot_via": args.boot_via,
        "return_via": effective_return_via,
        "boot_no_retry": True,
        "status": "INIT",
    }

    host: str | None = None
    booted_ios = False
    autoreset_s = int(img_meta.get("autoreset_s") or 420)

    def _default_discover(deadline_s: float = 130.0) -> str:
        if args.host:
            return str(args.host)
        zctl_mod = _load_sibling_module("zctl.py")
        t0 = clock_fn()
        while clock_fn() - t0 < deadline_s:
            try:
                found = zctl_mod.discover_host(src, int(args.debugd_port), require_live=True)
                if found:
                    return found
            except Exception:
                pass
            sleep_fn(2.0)
        raise RuntimeError(f"Timed out waiting for debugd :{args.debugd_port}")

    active_discover = discover_fn or _default_discover

    try:
        pf = run_cmd_fn(pf_cmd, env=env, timeout=30.0)
        summary["preflight_rc"] = int(getattr(pf, "returncode", 1))
        if summary["preflight_rc"] != 0:
            summary["status"] = "PREFLIGHT_REFUSED"
            raise RuntimeError(f"daily-use-regression preflight failed rc={summary['preflight_rc']}")

        st = run_cmd_fn(
            [sys.executable, str(REPO_ROOT / "tools/zizhan/mac/lan-rescue.py"), "status"],
            env=env,
            timeout=15.0,
        )
        summary["pre_android_status_rc"] = int(getattr(st, "returncode", 1))
        st_stdout = (getattr(st, "stdout", "") or "").strip()
        if summary["pre_android_status_rc"] != 0 or not st_stdout:
            summary["status"] = "PRE_ANDROID_UNAVAILABLE"
            raise RuntimeError(f"lan-rescue status failed rc={summary['pre_android_status_rc']}")
        st_j = json.loads(st_stdout)
        st_obj = st_j.get("status") or {}
        uptime_s = int(st_obj.get("uptime_s", 0))
        batt_temp_c = float(st_obj["batt_temp_dc"]) / 10.0 if st_obj.get("batt_temp_dc") is not None else None
        summary["pre_android_uptime_s"] = uptime_s
        summary["pre_android_batt_temp_c"] = batt_temp_c
        if args.boot_via == "esp-boot":
            summary["cooldown_skipped_for_esp_boot"] = True
        elif uptime_s < args.min_cooldown_s:
            summary["status"] = "COOLDOWN_BLOCKED"
            raise RuntimeError(f"Cooldown violation: uptime_s={uptime_s} < {args.min_cooldown_s}s")
        if batt_temp_c is not None and batt_temp_c > args.max_batt_temp_c:
            summary["status"] = "THERMAL_BLOCKED"
            raise RuntimeError(f"Battery temp violation: {batt_temp_c:.1f}C > {args.max_batt_temp_c:.1f}C")

        if args.boot_via == "esp-boot":
            eb = daily_mod.boot_via_esp_boot(img, out_dir, env=env, run_cmd_fn=run_cmd_fn, timeout_s=420.0)
            summary["esp_boot_rc"] = eb["rc"]
            summary["esp_boot_dir"] = eb["esp_boot_dir"]
            summary["esp_boot_out"] = eb["out"]
            if not eb["ok"]:
                summary["status"] = "ESP_BOOT_FAILED"
                summary["no_retry_aborted"] = True
                return 1
            booted_ios = True
            if discover_fn is None and eb.get("debugd_host"):
                host = str(eb["debugd_host"])
        elif args.boot_via == "boot-sh":
            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15.0)
            b_res = run_cmd_fn(["bash", str(args.boot_sh), str(img)], env=env, timeout=240.0)
            b_rc = int(getattr(b_res, "returncode", 1))
            b_out = (getattr(b_res, "stdout", "") + getattr(b_res, "stderr", "")).strip()
            summary["boot_sh_rc"] = b_rc
            summary["boot_sh_out"] = b_out[-800:]
            if b_rc != 0:
                summary["status"] = "NO_FASTBOOT" if "NO_FASTBOOT" in b_out else "BOOT_FAILED"
                summary["no_retry_aborted"] = True
                return 1
            booted_ios = True
        else:
            run_cmd_fn(["bash", str(REPO_ROOT / "tools/zizhan/mac/usbkick.sh"), "remember"], env=env, timeout=15.0)
            ua = run_cmd_fn(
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
            ua_rc = int(getattr(ua, "returncode", 1))
            ua_out = (getattr(ua, "stdout", "") + getattr(ua, "stderr", "")).strip()
            summary["usb_attach_rc"] = ua_rc
            summary["usb_attach_out"] = ua_out[-800:]
            if ua_rc != 0:
                summary["status"] = "NO_FASTBOOT"
                summary["no_retry_aborted"] = True
                return 1

            fb = run_cmd_fn(["fastboot", "boot", str(img)], env=env, timeout=45.0)
            fb_rc = int(getattr(fb, "returncode", 1))
            fb_out = (getattr(fb, "stdout", "") + getattr(fb, "stderr", "")).strip()
            summary["fastboot_boot_rc"] = fb_rc
            summary["fastboot_boot"] = fb_out[-400:]
            if fb_rc != 0:
                summary["status"] = "FASTBOOT_BOOT_FAILED"
                summary["no_retry_aborted"] = True
                return 1
            booted_ios = True

        boot_started = clock_fn()
        budget_deadline = boot_started + max(60.0, float(autoreset_s) - RETURN_MARGIN_S)

        if not host:
            host = active_discover(130.0)
        summary["debugd_host_ready"] = bool(host)
        if args.settle_scale > 0.0:
            sleep_fn(4.0 * args.settle_scale)

        token = _load_dbg_token(src)
        client = WaveDeviceClient(host, debugd_port=int(args.debugd_port), token=token, timeout=15.0)
        st0_code, st0_doc = client.debugd_status(timeout=5.0)
        if st0_code == 200:
            rem_s = st0_doc.get("autoreset_rem_s")
            if isinstance(rem_s, (int, float)) and rem_s > 0:
                budget_deadline = min(budget_deadline, clock_fn() + max(30.0, float(rem_s) - RETURN_MARGIN_S))

        def _default_zctl_health(h: str):
            return run_cmd_fn(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools/zizhan/mac/zctl.py"),
                    "--host",
                    h,
                    "--port",
                    str(int(args.debugd_port)),
                    "health",
                ],
                env=env,
                timeout=30.0,
            )

        session_rep = run_wave_session(
            client=client,
            out_dir=out_dir,
            vpu_cycles=int(args.vpu_cycles),
            mic_duration_s=float(args.mic_duration_s),
            bt_cycles=int(args.bt_cycles),
            thermal_load_s=float(args.thermal_load_s),
            thermal_cooldown_s=float(args.thermal_cooldown_s),
            thermal_max_cpu_c=float(args.thermal_max_cpu_c),
            thermal_max_gpu_c=float(args.thermal_max_gpu_c),
            skip_uat30=bool(args.skip_uat30),
            skip_uat41=bool(args.skip_uat41),
            skip_uat50=bool(args.skip_uat50),
            skip_uat52=bool(args.skip_uat52),
            settle_scale=float(args.settle_scale),
            budget_deadline=budget_deadline,
            zctl_health_fn=zctl_health_fn or _default_zctl_health,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
        )
        summary.update(session_rep)
        verdict_ok = bool((session_rep.get("wave_verdict") or {}).get("ok"))
        summary["status"] = "PASS" if verdict_ok else "FAIL"
    except Exception as exc:
        summary["error"] = repr(exc)
        if summary.get("status") == "INIT":
            summary["status"] = "ERROR"
    finally:
        if booted_ios:
            try:
                if return_android_fn is not None:
                    ret = return_android_fn(src_root=src, stock_boot=stock_boot, host=host, env=env)
                elif args.boot_via == "esp-boot" or effective_return_via == "reboot-android":
                    has_klog = any(p.is_file() and p.stat().st_size > 0 for p in out_dir.glob("klog*.txt"))
                    ret = daily_mod.return_to_android_via_esp_boot(
                        out_dir,
                        host=host,
                        env=env,
                        run_cmd_fn=run_cmd_fn,
                        klog_backup_path=None if has_klog else (out_dir / "klog-vpu-mic-bt-thermal.txt"),
                        health_backup_path=None if summary.get("health") else (out_dir / "health-pre-return.txt"),
                    )
                else:
                    ret = _default_return_to_android(
                        src_root=src,
                        stock_boot=stock_boot,
                        host=host,
                        debugd_port=int(args.debugd_port),
                        env=env,
                        run_cmd_fn=run_cmd_fn,
                    )
                summary.update(ret)
            except Exception as exc:
                summary["return_android_ok"] = False
                summary["return_error"] = repr(exc)
        summary["finished_at"] = now_cst()
        _write_json_atomic(out_dir / "summary.json", summary)

    if summary.get("error") or summary.get("no_retry_aborted"):
        return 1
    if booted_ios and summary.get("return_android_ok") is not True:
        return 1
    verdict = summary.get("wave_verdict") or {}
    return 0 if verdict.get("ok") is True else 1


def main(argv: list[str] | None = None) -> int:
    return run_wave_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
