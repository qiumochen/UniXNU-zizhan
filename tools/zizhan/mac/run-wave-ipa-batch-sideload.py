#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-56 100%-silent batch IPA sideload, cold-launch, secondary-page & matrix-export wave runner.

Given `--ipa-dir` or `--manifest` (`BATCH21_CANDIDATES_MANIFEST.json`), executes a full
unattended silent batch sideload & rendering verification wave within one bounded boot
(`cpus=8`, `pong_autoreset` in `[180, 3600]`, `zizhan_pulse_dry=1`, `zizhan_haptics_dry=1`,
`zizhan_debugd=1`, zero `attended` flags):

  1. Offline preflight: validates silent boot image via `zizhan_boot_guards` and verifies every
     candidate IPA via `zizhan-ipa-compat.py` (arm64, decrypted, 4K-ready, valid Info.plist).
  2. Phase 1 (continuous foreground batch install): keeps `ZizhanInstaller` (`:8088`) in the
     foreground while installing all candidates back-to-back (`GET /status` readiness probe +
     auto-reopen guard, optional already-installed fast-skip unless `--force-reinstall`,
     `PUT /upload` + `POST /install` + klog `INSTALL ... ok=1` confirmation, `<=20s` wake/HID
     keepalive).
  3. Phase 2 (sequential cold launch & rendering): iterates installed apps in order for
     `open bundle:<bundle_id>`, dwell, first-screen PNG capture, secondary-page interaction
     tap/swipe, secondary-screen PNG capture, non-black + dark-UI render statistics, and
     per-app `crash-triage` zero-crash check.
  4. Final audit: `zizhan-klog-doctor.py` (`0/13` redlines, `gpu_bo_pool fell_back=0`),
     `zizhan-crash-triage.py` (`blocking=0`), `zctl health`, atomic `summary.json`, and
     structured `matrix_export.json` ready for direct transcription into
     `docs/APP-COMPAT-MATRIX.zh.md`.

Enforces `scripts/zizhan_boot_guards.py` silence preflight, LAN `:8090` cooldown & thermal
checks, explicit timeouts, single-shot `ZIZHAN_BOOT_NO_RETRY=1` boot discipline, and safe
early return to stock Android before `pong_autoreset` expiry.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import plistlib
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
import zipfile
import zlib

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO_ROOT.parent)))
MIN_COOLDOWN_S = 2460
MAX_BATT_TEMP_C = 36.0
MIN_AUTORESET_S = 180
MAX_AUTORESET_S = 3600
RETURN_MARGIN_S = 85.0
AUTO_LOCK_WAKE_INTERVAL_S = 20.0
OPEN_TARGET_MIN_GAP_S = 0.65
OPEN_TARGET_AFTER_BUNDLE_MIN_GAP_S = 1.5
HID_KEEPALIVE_TAP_XY = (8, 480)
MIN_REDLINE_CATEGORIES = 13

DEFAULT_INSTALLER_PORT = 8088
DEFAULT_DEBUGD_PORT = 8089
DEFAULT_DWELL_S = 6.0
DEFAULT_BATCH_LABEL = "第 21 批（UAT-56）"
INSTALLER_BUNDLE_TARGET = "bundle:com.zizhan.installer"
INSTALLER_PROBE_TIMEOUT_S = 3.0
INSTALLER_READY_WAIT_S = 15.0
INSTALLER_READY_POLL_S = 1.0
INSTALLER_BUSY_RETRIES = 4
INSTALLER_BUSY_DELAY_S = 2.0

RE_BOOT_ARGS_ECHO = re.compile(
    r"^\s*(?:boot-args\s*=|DARWINBOOT24:|kern\.(?:zizhan_)?bootargs\b|ZIZHAN_BOOT_ARGS:)",
    re.IGNORECASE,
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
    mod_name = "zizhan_ipa_batch_sideload_" + script_name.replace("-", "_").replace(".py", "")
    return _load_module_from_path(path, mod_name)


def _load_boot_guards():
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    return _load_module_from_path(path, "zizhan_ipa_batch_sideload_boot_guards")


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


def analyze_png(path: Path, *, luma_thresh: int = 12, min_luma: float = 2.0) -> dict[str, Any]:
    """Validate PNG readability, dimensions, `mean_luma`, `nonblack_ratio`, and dark-UI glyphs."""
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
    bright_80 = 0
    max_luma = 0.0
    luma_sum = 0.0
    for y in range(0, h, step_y):
        row_base = y * w * 3
        for x in range(0, w, step_x):
            off = row_base + x * 3
            r, g, b = rgb[off], rgb[off + 1], rgb[off + 2]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            luma_sum += luma
            if luma > max_luma:
                max_luma = luma
            if luma >= 80.0:
                bright_80 += 1
            if r >= luma_thresh or g >= luma_thresh or b >= luma_thresh:
                nonblack += 1
            total += 1
    nonblack_ratio = (nonblack / total) if total > 0 else 0.0
    mean_luma = (luma_sum / total) if total > 0 else 0.0
    bright_80_ratio = (bright_80 / total) if total > 0 else 0.0
    bright_80_est_px = bright_80 * step_x * step_y
    min_bright_px = min(400, max(16, int(round(w * h * 0.002))))
    dark_ui_nonblack = (
        max_luma >= 180.0
        and bright_80_ratio >= 0.0008
        and bright_80_est_px >= min_bright_px
    )
    is_nonblack = (nonblack_ratio >= 0.01 and mean_luma >= min_luma) or dark_ui_nonblack
    return {
        "path": str(path),
        "name": path.name,
        "ok": is_nonblack,
        "valid_png": True,
        "nonblack": is_nonblack,
        "dark_ui_nonblack": bool(dark_ui_nonblack),
        "bytes": size,
        "width": w,
        "height": h,
        "mean_luma": round(mean_luma, 3),
        "max_luma": round(max_luma, 1),
        "nonblack_ratio": round(nonblack_ratio, 4),
        "bright_80_ratio": round(bright_80_ratio, 5),
        "bright_80_est_px": int(bright_80_est_px),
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


def load_batch_candidates(
    *,
    ipa_dir: Path | None = None,
    manifest_path: Path | None = None,
    max_apps: int = 0,
) -> list[dict[str, Any]]:
    """Resolve candidate IPA list from `--manifest` or `--ipa-dir`."""
    raw_entries: list[dict[str, Any]] = []
    if manifest_path is not None:
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Manifest not found: {manifest_path}")
        doc = json.loads(manifest_path.read_text(encoding="utf-8"))
        cands = doc.get("candidates") if isinstance(doc, dict) else None
        if not isinstance(cands, list):
            raise ValueError(f"Manifest missing list key 'candidates': {manifest_path}")
        base_dir = manifest_path.parent
        for item in cands:
            if not isinstance(item, dict):
                continue
            p_raw = item.get("repacked_ipa") or item.get("ipa_path") or item.get("path")
            if not p_raw:
                continue
            p = Path(str(p_raw))
            if not p.is_absolute():
                p = (base_dir / p).resolve()
            raw_entries.append(
                {
                    "path": p,
                    "name": str(item.get("name") or p.stem),
                    "bundle_id": str(item.get("bundle_id") or ""),
                    "version": str(item.get("version") or ""),
                    "category": str(item.get("category") or "第三方工具"),
                    "tech_stack": str(item.get("tech_stack") or "原生 UIKit/Swift"),
                    "reason": str(item.get("reason") or "batch21-candidate"),
                }
            )
    elif ipa_dir is not None:
        if not ipa_dir.is_dir():
            raise FileNotFoundError(f"IPA directory not found: {ipa_dir}")
        for p in sorted(ipa_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in (".ipa", ".tipa"):
                raw_entries.append(
                    {
                        "path": p,
                        "name": p.stem,
                        "bundle_id": "",
                        "version": "",
                        "category": "第三方工具",
                        "tech_stack": "原生 UIKit/Swift",
                        "reason": "dir-scan",
                    }
                )
    else:
        raise ValueError("Must provide either --manifest or --ipa-dir")

    if max_apps > 0:
        raw_entries = raw_entries[: int(max_apps)]
    return raw_entries


def precheck_batch_candidates(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run offline static preflight on each candidate IPA via `zizhan-ipa-compat.py`."""
    compat_mod = _load_sibling_module("zizhan-ipa-compat.py")
    out: list[dict[str, Any]] = []
    for item in entries:
        p = Path(item["path"])
        rec = dict(item)
        rec["path"] = str(p)
        rec["filename"] = p.name
        rec["errors"] = []
        if not p.is_file():
            rec["errors"].append(f"missing_ipa:{p}")
            rec["ok"] = False
            out.append(rec)
            continue

        pf = compat_mod.preflight_ipa(p)
        rec["static_status"] = pf.get("static_status")
        rec["bundle_id"] = pf.get("bundle_id") or rec.get("bundle_id") or ""
        rec["executable"] = pf.get("executable") or ""
        rec["code_sig_page_bytes"] = pf.get("code_sig_page_bytes")
        rec["needs_swift_rpath_fix"] = bool(pf.get("needs_swift_rpath_fix"))

        if pf.get("static_status") != "READY_FOR_DEVICE":
            rec["errors"].append(f"static_status={pf.get('static_status')}:{pf.get('reject_reason')}")

        try:
            with zipfile.ZipFile(p, "r") as zf:
                infos = sorted(n for n in zf.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", n))
                if infos:
                    pl = plistlib.loads(zf.read(infos[0]))
                    if isinstance(pl, dict):
                        rec["bundle_id"] = str(pl.get("CFBundleIdentifier") or rec["bundle_id"])
                        rec["name"] = str(
                            rec.get("name")
                            or pl.get("CFBundleDisplayName")
                            or pl.get("CFBundleName")
                            or p.stem
                        )
                        rec["version"] = str(
                            rec.get("version") or pl.get("CFBundleShortVersionString") or pl.get("CFBundleVersion") or ""
                        )
                        rec["executable"] = str(pl.get("CFBundleExecutable") or rec["executable"])
        except Exception as exc:
            rec["errors"].append(f"plist_error:{exc}")

        if not rec["bundle_id"]:
            rec["errors"].append("missing_bundle_id")
        page_bytes = rec.get("code_sig_page_bytes")
        if page_bytes is not None and page_bytes != 4096:
            rec["errors"].append(f"non_4k_page_bytes:{page_bytes}")

        rec["ok"] = len(rec["errors"]) == 0
        out.append(rec)
    return out


def extract_installed_bundles(status_doc: dict[str, Any] | None) -> set[str]:
    """Extract optional installed bundle IDs from `:8088 /status` JSON when present."""
    if not isinstance(status_doc, dict):
        return set()
    bundles: set[str] = set()
    for key in ("installed_bundles", "installed_apps", "installed", "apps"):
        val = status_doc.get(key)
        if not isinstance(val, list):
            continue
        for item in val:
            if isinstance(item, str) and item.strip():
                bundles.add(item.strip())
            elif isinstance(item, dict):
                for bkey in ("bundle_id", "bundleID", "bundleId", "id"):
                    bval = item.get(bkey)
                    if isinstance(bval, str) and bval.strip():
                        bundles.add(bval.strip())
                        break
    return bundles


class WaveDeviceClient:
    """Direct no-proxy HTTP client for `:8089` (`zizhand`) and `:8088` (`ZizhanInstaller`)."""

    def __init__(
        self,
        host: str,
        *,
        debugd_port: int = DEFAULT_DEBUGD_PORT,
        installer_port: int = DEFAULT_INSTALLER_PORT,
        token: str = "",
        timeout: float = 15.0,
        settle_scale: float = 1.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.host = host
        self.debugd_port = int(debugd_port)
        self.installer_port = int(installer_port)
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

    def get_klog_cursor(self, *, timeout: float = 6.0) -> int:
        code, st = self.debugd_status(timeout=timeout)
        if code == 200:
            try:
                return int(st.get("klog_total_bytes", 0) or 0)
            except (TypeError, ValueError):
                return 0
        return 0

    def installer_status(self, *, timeout: float = INSTALLER_PROBE_TIMEOUT_S) -> tuple[int, dict[str, Any], str]:
        """Probe `:8088 /status` (real `ZizhanInstaller.m` JSON endpoint)."""
        url = f"http://{self.host}:{self.installer_port}/status"
        req = urllib.request.Request(url, headers={"Connection": "close"}, method="GET")
        try:
            with self._opener.open(req, timeout=float(timeout)) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                doc: dict[str, Any] = {}
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            doc = parsed
                    except ValueError:
                        pass
                return int(resp.status), doc, raw
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", errors="replace").strip()
            except Exception:
                raw = ""
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            return int(exc.code), {}, raw
        except Exception as exc:
            return 0, {}, repr(exc)

    def ensure_installer_ready(
        self,
        *,
        probe_timeout_s: float = INSTALLER_PROBE_TIMEOUT_S,
        wait_timeout_s: float = INSTALLER_READY_WAIT_S,
        poll_interval_s: float = INSTALLER_READY_POLL_S,
        force_reopen: bool = False,
        settle_scale: float | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        clock_fn: Callable[[], float] | None = None,
        wake_fn: Callable[[], None] | None = None,
    ) -> tuple[bool, int, dict[str, Any], bool]:
        """Verify `:8088` is reachable via `GET /status`; reopen `com.zizhan.installer` if needed.

        Returns `(ready, http_code, status_doc, reopened)`.
        """
        eff_scale = self._open_settle_scale if settle_scale is None else float(settle_scale)
        slp = self._open_sleep_fn if sleep_fn is None else sleep_fn
        clk = self._open_clock_fn if clock_fn is None else clock_fn

        if not force_reopen:
            code, doc, _raw = self.installer_status(timeout=probe_timeout_s)
            if code == 200:
                return True, code, doc, False

        if wake_fn is not None:
            wake_fn()
        self.open_target(INSTALLER_BUNDLE_TARGET, timeout=15.0)
        if eff_scale > 0.0:
            slp(min(1.5, max(0.2, float(poll_interval_s))) * eff_scale)

        deadline = clk() + max(0.0, float(wait_timeout_s))
        max_polls = max(3, int(float(wait_timeout_s) / max(0.25, float(poll_interval_s))) + 2)
        last_code = 0
        last_doc: dict[str, Any] = {}
        reissued = False
        for attempt in range(max_polls):
            code, doc, _raw = self.installer_status(timeout=probe_timeout_s)
            last_code, last_doc = code, doc
            if code == 200:
                return True, code, doc, True
            now = clk()
            if now >= deadline or attempt + 1 >= max_polls:
                break
            if not reissued and attempt >= max(2, max_polls // 2):
                reissued = True
                if wake_fn is not None:
                    wake_fn()
                self.open_target(INSTALLER_BUNDLE_TARGET, timeout=15.0)
            if eff_scale > 0.0 and poll_interval_s > 0.0:
                step = min(float(poll_interval_s) * eff_scale, max(0.0, deadline - clk()))
                if step > 0.0:
                    slp(step)
        return False, last_code, last_doc, True

    def upload_ipa(
        self,
        ipa_path: Path,
        *,
        timeout: float = 120.0,
        progress_cb: Callable[[], None] | None = None,
    ) -> tuple[int, str]:
        name_q = urllib.parse.quote(ipa_path.name, safe=".-_")
        size = ipa_path.stat().st_size
        conn = http.client.HTTPConnection(self.host, self.installer_port, timeout=timeout)
        try:
            conn.putrequest("PUT", f"/upload?name={name_q}")
            conn.putheader("Content-Length", str(size))
            conn.putheader("Content-Type", "application/octet-stream")
            conn.putheader("Connection", "close")
            conn.endheaders()
            with ipa_path.open("rb") as fh:
                while True:
                    chunk = fh.read(262144)
                    if not chunk:
                        break
                    conn.send(chunk)
                    if progress_cb is not None:
                        progress_cb()
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace").strip()
            return int(resp.status), body
        except Exception as exc:
            return 0, repr(exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def install_ipa(
        self,
        ipa_name: str,
        *,
        timeout: float = 90.0,
        busy_retries: int = INSTALLER_BUSY_RETRIES,
        busy_delay_s: float = INSTALLER_BUSY_DELAY_S,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> tuple[int, str]:
        name_q = urllib.parse.quote(ipa_name, safe=".-_")
        url = f"http://{self.host}:{self.installer_port}/install?name={name_q}"
        code, body = 0, ""
        retries = max(0, int(busy_retries))
        for attempt in range(retries + 1):
            req = urllib.request.Request(url, data=b"", headers={"Connection": "close"}, method="POST")
            try:
                with self._opener.open(req, timeout=timeout) as resp:
                    code = int(resp.status)
                    body = resp.read().decode("utf-8", errors="replace").strip()
            except urllib.error.HTTPError as exc:
                code = int(exc.code)
                try:
                    body = exc.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    body = ""
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            except Exception as exc:
                code = 0
                body = repr(exc)
            if code == 409 and attempt < retries:
                if busy_delay_s > 0.0:
                    sleep_fn(float(busy_delay_s))
                continue
            break
        return code, body


def analyze_wave_klog_metrics(klog_text: str) -> dict[str, Any]:
    bo_samples = 0
    bo_pool_mib = 0
    bo_peak_mib = 0
    bo_last_in_use_mib = 0
    bo_fell_back_max = 0
    for line in klog_text.splitlines():
        if RE_BOOT_ARGS_ECHO.search(line):
            continue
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


def build_matrix_export_report(
    app_results: list[dict[str, Any]],
    *,
    batch_label: str = DEFAULT_BATCH_LABEL,
) -> dict[str, Any]:
    """Generate structured JSON ready for direct transcription into `docs/APP-COMPAT-MATRIX.zh.md`."""
    rows: list[dict[str, Any]] = []
    for r in app_results:
        name = str(r.get("name") or "unknown")
        bid = str(r.get("bundle_id") or "")
        ver = str(r.get("version") or "")
        status = str(r.get("recommended_status") or "FAIL_UNKNOWN")
        note = str(r.get("note") or "")
        disp_ver = f" (`{bid}`, `{ver}`)" if (bid and ver) else (f" (`{bid}`)" if bid else "")
        md_row = (
            f"| - | **{name}**{disp_ver} | {r.get('category', '第三方工具')} | "
            f"{r.get('tech_stack', '原生 UIKit/Swift')} | {batch_label} | `{status}` | {note} |"
        )
        rows.append(
            {
                "name": name,
                "bundle_id": bid,
                "version": ver,
                "category": r.get("category", "第三方工具"),
                "tech_stack": r.get("tech_stack", "原生 UIKit/Swift"),
                "batch": batch_label,
                "recommended_status": status,
                "install_ok": bool(r.get("install_ok")),
                "first_shot_ok": bool(r.get("first_shot_ok")),
                "secondary_shot_ok": bool(r.get("secondary_shot_ok")),
                "nonblack_rate": r.get("nonblack_rate", 0.0),
                "blocking_crashes": int(r.get("blocking_crashes", 0)),
                "note": note,
                "markdown_row": md_row,
            }
        )
    total = len(rows)
    installed = sum(1 for r in rows if r["install_ok"])
    rendered = sum(1 for r in rows if r["recommended_status"] == "DEVICE_RENDER_PASS")
    return {
        "schema": "zizhan-app-compat-matrix-export-v1",
        "generated_at": now_cst(),
        "batch_label": batch_label,
        "total_apps": total,
        "installed_ok": installed,
        "render_pass": rendered,
        "nonblack_render_rate": round(rendered / max(1, total), 4) if total > 0 else 0.0,
        "matrix_rows": rows,
    }


def evaluate_wave_verdict(
    *,
    app_results: list[dict[str, Any]],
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

    apps_total = len(app_results)
    apps_ok = sum(1 for r in app_results if r.get("ok") is True)
    if apps_total == 0 or apps_ok != apps_total:
        bad = [str(r.get("name")) for r in app_results if r.get("ok") is not True]
        failure_reasons.append(f"apps_failed:{','.join(bad) or 'none'}")

    checks = {
        "batch_apps_all_ok": apps_total > 0 and apps_ok == apps_total,
        "shots_valid_nonblack_ok": shots_total > 0 and shots_ok == shots_total,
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
        "apps_ok": apps_ok,
        "apps_total": apps_total,
        "shots_ok": shots_ok,
        "shots_total": shots_total,
        "nonblack_render_rate": round(shots_ok / max(1, shots_total), 4) if shots_total > 0 else 0.0,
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
    candidates: list[dict[str, Any]],
    dwell_s: float = DEFAULT_DWELL_S,
    batch_label: str = DEFAULT_BATCH_LABEL,
    force_reinstall: bool = False,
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
    if hasattr(client, "configure_open_pacing"):
        client.configure_open_pacing(settle_scale=settle_scale, sleep_fn=sleep_fn, clock_fn=clock_fn)

    hid_keepalive_taps = 0
    installer_reopens = 0
    installed_bundles: set[str] = set()

    def _budget_exceeded() -> bool:
        return budget_deadline is not None and clock_fn() >= budget_deadline

    def _slp(sec: float) -> None:
        nonlocal hid_keepalive_taps
        if settle_scale <= 0.0 or sec <= 0.0:
            return
        rem = float(sec) * float(settle_scale)
        while rem > 0.0:
            if budget_deadline is not None:
                left = budget_deadline - clock_fn()
                if left <= 0.0:
                    break
                rem = min(rem, left)
            chunk = min(rem, AUTO_LOCK_WAKE_INTERVAL_S)
            if chunk <= 0.0:
                break
            sleep_fn(chunk)
            rem -= chunk
            if rem > 0.0:
                client.open_target("wake", timeout=12.0)
                client.tap(HID_KEEPALIVE_TAP_XY[0], HID_KEEPALIVE_TAP_XY[1], scale=2, ms=20, timeout=12.0)
                hid_keepalive_taps += 1
                client.keepalive(480, timeout=10.0)

    def _wake_and_keepalive(seconds: int = 480) -> None:
        nonlocal hid_keepalive_taps
        client.keepalive(seconds, timeout=10.0)
        client.open_target("wake", timeout=12.0)
        client.tap(HID_KEEPALIVE_TAP_XY[0], HID_KEEPALIVE_TAP_XY[1], scale=2, ms=20, timeout=12.0)
        hid_keepalive_taps += 1

    def _ensure_installer(*, force_reopen: bool = False, wake_before_reopen: bool = True) -> tuple[bool, int, dict[str, Any], bool]:
        nonlocal installer_reopens
        eff_wait_s = INSTALLER_READY_WAIT_S
        if budget_deadline is not None:
            eff_wait_s = min(eff_wait_s, max(0.0, budget_deadline - clock_fn()))
        ready, st_http, st_doc, reopened = client.ensure_installer_ready(
            probe_timeout_s=INSTALLER_PROBE_TIMEOUT_S,
            wait_timeout_s=eff_wait_s,
            poll_interval_s=INSTALLER_READY_POLL_S,
            force_reopen=force_reopen,
            settle_scale=settle_scale,
            sleep_fn=sleep_fn,
            clock_fn=clock_fn,
            wake_fn=(lambda: _wake_and_keepalive(480)) if wake_before_reopen else None,
        )
        if reopened:
            installer_reopens += 1
        installed_bundles.update(extract_installed_bundles(st_doc))
        return ready, st_http, st_doc, reopened

    _wake_and_keepalive(480)
    client.open_target("unlock", timeout=15.0)
    _slp(1.2)

    # Phase 1: Bring ZizhanInstaller to foreground and install ALL candidates continuously
    # before switching to any third-party app (prevents RunningBoard from suspending :8088).
    _ensure_installer(force_reopen=True, wake_before_reopen=False)

    phase1_records: list[dict[str, Any]] = []
    phase1_installed_ok = 0
    phase1_skipped_already_installed = 0

    for idx, cand in enumerate(candidates, start=1):
        ipa_path = Path(str(cand["path"]))
        bid = str(cand.get("bundle_id") or "")
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(cand.get("name") or ipa_path.stem)).strip("-") or f"app-{idx}"

        if _budget_exceeded():
            phase1_records.append(
                {
                    "idx": idx,
                    "cand": cand,
                    "ipa_path": ipa_path,
                    "bid": bid,
                    "slug": slug,
                    "k0_install": 0,
                    "up_http": 0,
                    "inst_http": 0,
                    "install_ok": False,
                    "already_installed": False,
                    "installer_reopened": False,
                    "skipped_budget": True,
                }
            )
            continue

        # Probe :8088 readiness before each candidate; reopen ZizhanInstaller if suspended.
        ready, _st_http, _st_doc, reopened = _ensure_installer(force_reopen=False, wake_before_reopen=True)

        # Optional already-installed fast-skip when :8088 /status reports the bundle as installed.
        if not force_reinstall and bid and bid in installed_bundles:
            _wake_and_keepalive(480)
            phase1_installed_ok += 1
            phase1_skipped_already_installed += 1
            phase1_records.append(
                {
                    "idx": idx,
                    "cand": cand,
                    "ipa_path": ipa_path,
                    "bid": bid,
                    "slug": slug,
                    "k0_install": 0,
                    "up_http": 0,
                    "inst_http": 0,
                    "install_ok": True,
                    "already_installed": True,
                    "installer_reopened": reopened,
                    "skipped_budget": False,
                }
            )
            continue

        # Anti-auto-lock guard immediately BEFORE :8088 upload/install (<= 20s idle protection).
        _wake_and_keepalive(480)
        k0 = client.get_klog_cursor()
        upload_wake_t = [clock_fn()]

        def _upload_progress_wake() -> None:
            now = clock_fn()
            if (now - upload_wake_t[0]) >= AUTO_LOCK_WAKE_INTERVAL_S:
                _wake_and_keepalive(480)
                upload_wake_t[0] = clock_fn()

        up_http, up_body = (0, "installer_not_ready")
        if ready:
            up_http, up_body = client.upload_ipa(ipa_path, timeout=120.0, progress_cb=_upload_progress_wake)
        if up_http == 0 and (ready or not reopened) and not _budget_exceeded():
            ready_retry, _st2_http, _st2_doc, reopened_retry = _ensure_installer(
                force_reopen=True,
                wake_before_reopen=True,
            )
            reopened = reopened or reopened_retry
            if ready_retry:
                _wake_and_keepalive(480)
                up_http, up_body = client.upload_ipa(ipa_path, timeout=120.0, progress_cb=_upload_progress_wake)

        inst_http, inst_body = (0, "")
        if up_http == 200:
            _wake_and_keepalive(480)
            busy_delay = INSTALLER_BUSY_DELAY_S * max(0.0, float(settle_scale))
            inst_http, inst_body = client.install_ipa(
                ipa_path.name,
                timeout=90.0,
                busy_retries=INSTALLER_BUSY_RETRIES,
                busy_delay_s=busy_delay,
                sleep_fn=sleep_fn,
            )
            if inst_http == 0 and not _budget_exceeded():
                ready_inst, _st3_http, _st3_doc, reopened_inst = _ensure_installer(
                    force_reopen=True,
                    wake_before_reopen=True,
                )
                reopened = reopened or reopened_inst
                if ready_inst:
                    _wake_and_keepalive(480)
                    inst_http, inst_body = client.install_ipa(
                        ipa_path.name,
                        timeout=90.0,
                        busy_retries=INSTALLER_BUSY_RETRIES,
                        busy_delay_s=busy_delay,
                        sleep_fn=sleep_fn,
                    )
            _slp(1.0)
        # Anti-auto-lock guard AFTER :8088 install so :8088 / :8089 stay online.
        _wake_and_keepalive(480)

        k_inst, _ = client.fetch_klog(k0, max_bytes=512 * 1024, timeout=20.0)
        install_ok = (
            up_http == 200
            and inst_http == 200
            and (f"INSTALL bundle={bid} ok=1" in k_inst or "ok=1" in k_inst or f"INSTALLED:{bid}" in inst_body)
        )
        if install_ok:
            phase1_installed_ok += 1
            if bid:
                installed_bundles.add(bid)

        phase1_records.append(
            {
                "idx": idx,
                "cand": cand,
                "ipa_path": ipa_path,
                "bid": bid,
                "slug": slug,
                "k0_install": k0,
                "up_http": up_http,
                "inst_http": inst_http,
                "install_ok": install_ok,
                "already_installed": False,
                "installer_reopened": reopened,
                "skipped_budget": False,
            }
        )

    # Phase 2: Sequentially cold-launch all installed apps, capture first & secondary shots,
    # and run per-app crash attribution.
    app_results: list[dict[str, Any]] = []
    all_shots: list[dict[str, Any]] = []

    for rec in phase1_records:
        idx = int(rec["idx"])
        cand = rec["cand"]
        ipa_path = rec["ipa_path"]
        bid = str(rec["bid"])
        slug = str(rec["slug"])
        up_http = int(rec["up_http"])
        inst_http = int(rec["inst_http"])
        install_ok = bool(rec["install_ok"])
        already_installed = bool(rec["already_installed"])
        reopened = bool(rec["installer_reopened"])

        if rec["skipped_budget"]:
            app_results.append(
                {
                    "name": cand.get("name"),
                    "bundle_id": bid,
                    "version": cand.get("version"),
                    "category": cand.get("category"),
                    "tech_stack": cand.get("tech_stack"),
                    "ipa_filename": ipa_path.name,
                    "upload_http": 0,
                    "install_http": 0,
                    "open_http": 0,
                    "install_ok": False,
                    "already_installed": False,
                    "installer_reopened": False,
                    "first_shot_ok": False,
                    "secondary_shot_ok": False,
                    "nonblack_rate": 0.0,
                    "blocking_crashes": 0,
                    "recommended_status": "SKIPPED_BUDGET",
                    "note": "预算耗尽提前安全回程",
                    "ok": False,
                }
            )
            continue

        if not install_ok or not bid:
            k_fail, _ = client.fetch_klog(int(rec["k0_install"]), max_bytes=512 * 1024, timeout=20.0)
            raw_fail_crashes = triage_mod.parse_log_crashes(k_fail, source_name=f"app-{slug}")
            triage_fail = triage_mod.triage_records(raw_fail_crashes, triage_mod.AdaptiveSymbolizer())
            blocking = int(triage_fail.get("blocking_crash_count", 0))
            app_results.append(
                {
                    "name": cand.get("name"),
                    "bundle_id": bid,
                    "version": cand.get("version"),
                    "category": cand.get("category"),
                    "tech_stack": cand.get("tech_stack"),
                    "ipa_filename": ipa_path.name,
                    "upload_http": up_http,
                    "install_http": inst_http,
                    "open_http": 0,
                    "install_ok": False,
                    "already_installed": False,
                    "installer_reopened": reopened,
                    "first_shot_ok": False,
                    "secondary_shot_ok": False,
                    "nonblack_rate": 0.0,
                    "blocking_crashes": blocking,
                    "recommended_status": "FAIL_INSTALL",
                    "note": f":8088 安装失败 (upload={up_http}, install={inst_http})",
                    "ok": False,
                }
            )
            continue

        if _budget_exceeded():
            app_results.append(
                {
                    "name": cand.get("name"),
                    "bundle_id": bid,
                    "version": cand.get("version"),
                    "category": cand.get("category"),
                    "tech_stack": cand.get("tech_stack"),
                    "ipa_filename": ipa_path.name,
                    "upload_http": up_http,
                    "install_http": inst_http,
                    "open_http": 0,
                    "install_ok": True,
                    "already_installed": already_installed,
                    "installer_reopened": reopened,
                    "first_shot_ok": False,
                    "secondary_shot_ok": False,
                    "nonblack_rate": 0.0,
                    "blocking_crashes": 0,
                    "recommended_status": "SKIPPED_BUDGET",
                    "note": "阶段一安装完成，但阶段二冷启前预算耗尽提前安全回程",
                    "ok": False,
                }
            )
            continue

        _wake_and_keepalive(480)
        k_launch0 = client.get_klog_cursor()
        open_http = client.open_target(f"bundle:{bid}", timeout=15.0)
        _slp(max(1.5, float(dwell_s)))
        sh_first = client.capture_shot(shots_dir / f"{idx:02d}-{slug}-first.png", timeout=25.0)
        all_shots.append(sh_first)

        # Secondary page interaction: tap middle-bottom / swipe to exercise secondary view rendering
        client.tap(540, 860, scale=2, ms=55, timeout=12.0)
        _slp(1.2)
        client.swipe(540, 720, 540, 280, scale=2, ms=180, timeout=12.0)
        _slp(1.2)
        sh_second = client.capture_shot(shots_dir / f"{idx:02d}-{slug}-secondary.png", timeout=25.0)
        all_shots.append(sh_second)

        k_app, _ = client.fetch_klog(k_launch0, max_bytes=1024 * 1024, timeout=20.0)
        raw_crashes = triage_mod.parse_log_crashes(k_app, source_name=f"app-{slug}")
        triage_app = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
        blocking = int(triage_app.get("blocking_crash_count", 0))

        first_ok = bool(sh_first.get("ok"))
        second_ok = bool(sh_second.get("ok"))
        nonblack_rate = round(((1 if first_ok else 0) + (1 if second_ok else 0)) / 2.0, 2)

        if blocking > 0:
            rec_status = "FAIL_CRASH"
            note = f"冷启/二级页触发 {blocking} 次崩溃"
            app_ok = False
        elif first_ok and second_ok:
            rec_status = "DEVICE_RENDER_PASS"
            if already_installed:
                note = "已安装快跳，冷启首屏与二级页面非黑渲染 PASS (0 崩溃)"
            else:
                note = ":8088 直装 ok=1，冷启首屏与二级页面非黑渲染 PASS (0 崩溃)"
            app_ok = True
        else:
            rec_status = "WARN_BLACK_OR_FROZEN"
            prefix = "已安装快跳" if already_installed else "直装 ok=1"
            note = f"{prefix} 但存在黑屏截图 (first={int(first_ok)}, secondary={int(second_ok)})"
            app_ok = False

        app_results.append(
            {
                "name": cand.get("name"),
                "bundle_id": bid,
                "version": cand.get("version"),
                "category": cand.get("category"),
                "tech_stack": cand.get("tech_stack"),
                "ipa_filename": ipa_path.name,
                "upload_http": up_http,
                "install_http": inst_http,
                "open_http": open_http,
                "install_ok": install_ok,
                "already_installed": already_installed,
                "installer_reopened": reopened,
                "first_shot_ok": first_ok,
                "secondary_shot_ok": second_ok,
                "nonblack_rate": nonblack_rate,
                "blocking_crashes": blocking,
                "recommended_status": rec_status,
                "note": note,
                "ok": app_ok,
            }
        )

    _wake_and_keepalive(360)
    klog_text, _ = client.fetch_klog(0, max_bytes=4 * 1024 * 1024, timeout=45.0)
    (out_dir / "klog-ipa-batch-sideload.txt").write_text(klog_text, encoding="utf-8", errors="replace")

    doctor_rep = doctor_mod.analyze_klog(
        klog_text.encode("latin-1", errors="replace"),
        label="wave-ipa-batch-sideload",
    )
    _write_json_atomic(out_dir / "doctor.json", doctor_rep)

    raw_crashes = triage_mod.parse_log_crashes(klog_text, source_name="klog-ipa-batch-sideload.txt")
    triage_rep = triage_mod.triage_records(raw_crashes, triage_mod.AdaptiveSymbolizer())
    _write_json_atomic(out_dir / "crash-triage.json", triage_rep)

    matrix_export = build_matrix_export_report(app_results, batch_label=batch_label)
    _write_json_atomic(out_dir / "matrix_export.json", matrix_export)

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
        app_results=app_results,
        shots=all_shots,
        klog_stats=klog_stats,
        health_rc=health_rc,
        health_text=health_text,
        doctor_report=doctor_rep,
        triage_report=triage_rep,
    )
    return {
        "schema": "zizhan-wave-ipa-batch-sideload-v1",
        "apps": app_results,
        "hid_keepalive_taps": hid_keepalive_taps,
        "installer_reopens": installer_reopens,
        "phase1_installed_ok": phase1_installed_ok,
        "phase1_skipped_already_installed": phase1_skipped_already_installed,
        "matrix_export": matrix_export,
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
    default_out = src / "work/wave-ipa-batch-sideload"
    default_stock = src.parent / "backup/2026-11-21-m3/boot_b.stock.img"
    default_manifest = src / "work/v70-userland-prebuild/batch21-candidates/BATCH21_CANDIDATES_MANIFEST.json"

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=str(default_img), help="Silent unattended 8-core pong-xnu-initial.img")
    ap.add_argument("--out", default=str(default_out), help="Output directory for shots, klog, summary.json, matrix_export.json")
    ap.add_argument("--stock-boot", default=str(default_stock), help="Stock Android boot_b return image")
    ap.add_argument("--manifest", default="", help=f"Candidate manifest JSON (default: {default_manifest})")
    ap.add_argument("--ipa-dir", default="", help="Directory of candidate .ipa/.tipa files (alternative to --manifest)")
    ap.add_argument("--max-apps", type=int, default=0, help="Optional cap on number of apps to process (0 = all)")
    ap.add_argument("--dwell-s", type=float, default=DEFAULT_DWELL_S, help="Cold launch dwell seconds per app")
    ap.add_argument("--batch-label", default=DEFAULT_BATCH_LABEL, help="Batch label for matrix_export.json")
    ap.add_argument(
        "--force-reinstall",
        action="store_true",
        help="Force re-upload and re-install even if :8088 /status reports the bundle as installed",
    )
    ap.add_argument("--boot-via", choices=("usb-attach", "boot-sh", "esp-boot"), default=_resolve_boot_via_default())
    ap.add_argument("--return-via", choices=("fastboot", "reboot-android"), default=None)
    ap.add_argument("--boot-sh", default=str(REPO_ROOT / "tools/zizhan/mac/boot.sh"))
    ap.add_argument("--host", default="", help="Optional explicit debugd host")
    ap.add_argument("--debugd-port", type=int, default=DEFAULT_DEBUGD_PORT)
    ap.add_argument("--installer-port", type=int, default=DEFAULT_INSTALLER_PORT)
    ap.add_argument("--min-cooldown-s", type=int, default=MIN_COOLDOWN_S)
    ap.add_argument("--max-batt-temp-c", type=float, default=MAX_BATT_TEMP_C)
    ap.add_argument("--settle-scale", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true", help="Zero-device image & candidate IPA preflight only")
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

    manifest_path = Path(args.manifest) if args.manifest else None
    ipa_dir = Path(args.ipa_dir) if args.ipa_dir else None
    if manifest_path is None and ipa_dir is None:
        manifest_path = src / "work/v70-userland-prebuild/batch21-candidates/BATCH21_CANDIDATES_MANIFEST.json"

    try:
        entries = load_batch_candidates(ipa_dir=ipa_dir, manifest_path=manifest_path, max_apps=int(args.max_apps))
        checked = precheck_batch_candidates(entries)
    except Exception as exc:
        print(f"{'DRY_RUN' if args.dry_run else 'PREFLIGHT'} REFUSED: candidate load error: {exc}", file=sys.stderr)
        return 2

    bad_cands = [f"{c['filename']}:{c['errors']}" for c in checked if not c.get("ok")]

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
        if not checked:
            print("DRY_RUN REFUSED: zero candidate IPAs found", file=sys.stderr)
            return 2
        if bad_cands:
            print(f"DRY_RUN REFUSED: candidate IPA precheck failed: {'; '.join(bad_cands)}", file=sys.stderr)
            return 2
        print(
            f"DRY_RUN OK: wave-ipa-batch-sideload image={img.name} boot_via={args.boot_via} check={why_silent} "
            f"candidates={len(checked)} out={out_dir}"
        )
        return 0

    if not ok_silent:
        print(f"PREFLIGHT REFUSED: {why_silent}", file=sys.stderr)
        return 2
    if not checked or bad_cands:
        print(f"PREFLIGHT REFUSED: candidates={len(checked)} errors={bad_cands}", file=sys.stderr)
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "schema": "zizhan-wave-ipa-batch-sideload-v1",
        "started_at": now_cst(),
        "img": str(img),
        "img_meta": img_meta,
        "candidates_precheck": checked,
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
        client = WaveDeviceClient(
            host,
            debugd_port=int(args.debugd_port),
            installer_port=int(args.installer_port),
            token=token,
            timeout=15.0,
        )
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
            candidates=checked,
            dwell_s=float(args.dwell_s),
            batch_label=str(args.batch_label),
            force_reinstall=bool(args.force_reinstall),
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
                        klog_backup_path=None if has_klog else (out_dir / "klog-ipa-batch-sideload.txt"),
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
