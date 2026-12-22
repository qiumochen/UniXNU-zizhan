#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Zero-cooldown sequential 100%-silent verification wave queue orchestrator.

Executes pre-authored unattended silent wave scripts back-to-back over M4 dynamic-ESP
(`--boot-via esp-boot --return-via reboot-android`, `ZIZHAN_BOOT_NO_RETRY=1`) with:
  - Strict offline `--dry-run` preflight across every selected step (validating every
    packaged boot image through `scripts/zizhan_boot_guards.py`, rejecting any `*-attended`
    path or audible/haptic token, and invoking each wave script's own `--dry-run` without
    touching the phone, LAN, or `.device-wave.lock`).
  - Live-mode exclusive ownership of `$ZIZHAN_SRC/work/.device-wave.lock`.
  - Pre-step Android `:8090` health, battery (`>= 35%`), and thermal (`<= 36.0 C`, with
    bounded passive cooldown wait, never entering ABL) checks.
  - Post-step summary & `:8090` audit with immediate zero-retry circuit-breaker halt on
    `return_android_ok is False`, Android `:8090` unreachable, or kernel `redline_hits > 0`,
    atomically persisting `.device-wave.lock` and `queue-summary.json`.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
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

REPO_ROOT = Path(__file__).resolve().parents[3]
MAC_DIR = Path(__file__).resolve().parent

DEFAULT_MIN_BATT_PCT = 35
DEFAULT_MAX_BATT_TEMP_C = 36.0
DEFAULT_COOLDOWN_WAIT_MAX_S = 900.0
DEFAULT_COOLDOWN_POLL_S = 30.0
DEFAULT_INTER_STEP_SETTLE_S = 5.0
DEFAULT_POST_RETURN_LAN_WAIT_S = 45.0
DEFAULT_POST_RETURN_LAN_POLL_S = 3.0
DEFAULT_DRY_RUN_TIMEOUT_S = 60.0
DEFAULT_LOCK_REL = Path("work/.device-wave.lock")

ATTENDED_PATH_RE = re.compile(r"(?:^|[-_/.])attended(?:$|[-_/.])", re.IGNORECASE)

PROFILE_CHOICES: tuple[str, ...] = (
    "calibrated-reruns",
    "batch-c-extended",
    "gate12-v104",
    "all",
)


@dataclass(frozen=True)
class WaveStepSpec:
    step_id: str
    profile: str
    script: str
    image_rel: str
    extra_args: tuple[str, ...] = ()
    extra_env: tuple[tuple[str, str], ...] = ()
    max_autoreset_s: int = 3600
    step_timeout_s: float = 1800.0
    uses_ipa_dir: bool = False
    is_delivery_gate: bool = False
    summary_filenames: tuple[str, ...] = ("summary.json",)


CALIBRATED_RERUNS_STEPS: tuple[WaveStepSpec, ...] = (
    WaveStepSpec(
        step_id="uat29-photos-edit",
        profile="calibrated-reruns",
        script="run-wave-photos-edit.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
    ),
    WaveStepSpec(
        step_id="uat32-cc30",
        profile="calibrated-reruns",
        script="run-wave-cc30-stress.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
    ),
    WaveStepSpec(
        step_id="uat40-42-audio30-safari12",
        profile="calibrated-reruns",
        script="run-wave-audio30-safari12.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
    ),
    WaveStepSpec(
        step_id="uat46-48-54-55-57-deep-net10",
        profile="calibrated-reruns",
        script="run-wave-apps-deep-net10.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
    ),
    WaveStepSpec(
        step_id="uat26-27-cam-orient4-avmux3m",
        profile="calibrated-reruns",
        script="run-wave-cam-orient4-avmux3m.py",
        image_rel="out/unattended-v71-soak60-silent/pong-xnu-initial.img",
        step_timeout_s=4500.0,
    ),
)

BATCH_C_EXTENDED_STEPS: tuple[WaveStepSpec, ...] = (
    WaveStepSpec(
        step_id="uat33-34-35-38-ipad-multitask-fold25",
        profile="batch-c-extended",
        script="run-wave-ipad-multitask-pip-kb-fold25.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
    ),
    WaveStepSpec(
        step_id="uat30-41-50-52-vpu-mic-bt-thermal",
        profile="batch-c-extended",
        script="run-wave-vpu-mic-bt-thermal.py",
        image_rel="out/unattended-v71-soak60-silent/pong-xnu-initial.img",
        step_timeout_s=4500.0,
    ),
    WaveStepSpec(
        step_id="uat59-core5-perf-bench",
        profile="batch-c-extended",
        script="run-wave-core5-perf-bench.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
    ),
    WaveStepSpec(
        step_id="uat56-ipa-batch-sideload",
        profile="batch-c-extended",
        script="run-wave-ipa-batch-sideload.py",
        image_rel="out/unattended-v71-soak60-silent/pong-xnu-initial.img",
        step_timeout_s=4500.0,
        uses_ipa_dir=True,
    ),
    WaveStepSpec(
        step_id="uat37-outer-o2",
        profile="batch-c-extended",
        script="run-wave-outer-o2.py",
        image_rel="out/unattended-v71-outer-o2-silent/pong-xnu-initial.img",
        extra_args=("--allow-outer-o2",),
        summary_filenames=("o2-report.json", "summary.json"),
    ),
    WaveStepSpec(
        step_id="uat36-vrr60",
        profile="batch-c-extended",
        script="run-wave-vrr60-standby120.py",
        image_rel="out/unattended-v71-vrr60-silent/pong-xnu-initial.img",
        extra_args=("--mode", "vrr60"),
        step_timeout_s=4800.0,
    ),
    WaveStepSpec(
        step_id="uat51-standby120",
        profile="batch-c-extended",
        script="run-wave-vrr60-standby120.py",
        image_rel="out/unattended-v71-standby120-silent/pong-xnu-initial.img",
        extra_args=("--mode", "standby120"),
        extra_env=(("ZIZHAN_MAX_UNATTENDED_AUTORESET", "8100"),),
        max_autoreset_s=8100,
        step_timeout_s=9600.0,
    ),
)

GATE12_V104_STEPS: tuple[WaveStepSpec, ...] = (
    WaveStepSpec(
        step_id="gate12-wave1-obs15-16",
        profile="gate12-v104",
        script="run-wave-obs15-16.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
    ),
    WaveStepSpec(
        step_id="gate12-wave2-delivery-tier1",
        profile="gate12-v104",
        script="run-wave-delivery-gate.py",
        image_rel="out/unattended-v71-tier1-silent/pong-xnu-initial.img",
        is_delivery_gate=True,
    ),
    WaveStepSpec(
        step_id="gate12-wave3-delivery-cam",
        profile="gate12-v104",
        script="run-wave-delivery-gate.py",
        image_rel="out/unattended-v71-cam-silent/pong-xnu-initial.img",
        extra_args=("--require-cam-ife0-lock",),
        is_delivery_gate=True,
    ),
)

ALL_STEPS: tuple[WaveStepSpec, ...] = (
    CALIBRATED_RERUNS_STEPS + BATCH_C_EXTENDED_STEPS + GATE12_V104_STEPS
)

PROFILE_MAP: dict[str, tuple[WaveStepSpec, ...]] = {
    "calibrated-reruns": CALIBRATED_RERUNS_STEPS,
    "batch-c-extended": BATCH_C_EXTENDED_STEPS,
    "gate12-v104": GATE12_V104_STEPS,
    "all": ALL_STEPS,
}


def now_cst() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S CST")


def resolve_src_root() -> Path:
    raw = os.environ.get("ZIZHAN_SRC", "").strip()
    if raw:
        return Path(raw).expanduser()
    return REPO_ROOT.parent


def _load_boot_guards():
    mod_name = "zizhan_zero_cooldown_boot_guards"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    path = REPO_ROOT / "scripts/zizhan_boot_guards.py"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load boot guards: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = text.encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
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


def _write_json_atomic(path: Path, obj: dict[str, Any]) -> None:
    _write_text_atomic(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def _default_run_cmd(cmd: list[str], *, env: dict[str, str], timeout: float = 60.0):
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


def _split_csv_items(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for raw in values or []:
        for tok in str(raw).split(","):
            item = tok.strip()
            if item:
                out.append(item)
    return out


def expand_steps(
    profile: str,
    *,
    only: list[str] | None = None,
    skip: list[str] | None = None,
) -> list[WaveStepSpec]:
    if profile not in PROFILE_MAP:
        raise ValueError(f"unknown profile {profile!r}; expected one of {PROFILE_CHOICES}")
    base = list(PROFILE_MAP[profile])
    known_all = {s.step_id for s in ALL_STEPS}

    only_ids = _split_csv_items(only)
    skip_ids = _split_csv_items(skip)
    unknown_only = [sid for sid in only_ids if sid not in known_all]
    unknown_skip = [sid for sid in skip_ids if sid not in known_all]
    if unknown_only:
        raise ValueError(f"unknown --only step_id(s): {', '.join(unknown_only)}")
    if unknown_skip:
        raise ValueError(f"unknown --skip step_id(s): {', '.join(unknown_skip)}")

    if only_ids:
        only_set = set(only_ids)
        selected = [s for s in base if s.step_id in only_set]
        if not selected and profile != "all":
            # Allow --only to reference steps explicitly even when profile defaults differently.
            selected = [s for s in ALL_STEPS if s.step_id in only_set]
    else:
        selected = base

    if skip_ids:
        skip_set = set(skip_ids)
        selected = [s for s in selected if s.step_id not in skip_set]
    return selected


def resolve_uat56_ipa_dir(src_root: Path, explicit_ipa_dir: str | Path | None = None) -> Path:
    """Resolve --ipa-dir for uat56: explicit wins; else batch21-26-new30; fallback batch21-candidates."""
    if explicit_ipa_dir:
        return Path(explicit_ipa_dir).expanduser()
    primary = src_root / "work/ipa-compat-1210/batch21-26-new30"
    fallback = src_root / "work/v70-userland-prebuild/batch21-candidates"
    if primary.is_dir():
        try:
            has_ipas = any(
                p.is_file() and p.suffix.lower() in (".ipa", ".tipa") for p in primary.iterdir()
            )
            if has_ipas:
                return primary
        except OSError:
            pass
    return fallback


def parse_image_overrides(raw_overrides: list[str] | None) -> dict[str, Path]:
    known_all = {s.step_id for s in ALL_STEPS}
    out: dict[str, Path] = {}
    for spec in raw_overrides or []:
        step_id, sep, raw_path = str(spec).partition("=")
        step_id = step_id.strip()
        raw_path = raw_path.strip()
        if not sep or not step_id or not raw_path:
            raise ValueError(f"invalid --image-override {spec!r}; expected STEP_ID=PATH")
        if step_id not in known_all:
            raise ValueError(f"unknown step_id in --image-override: {step_id!r}")
        out[step_id] = Path(raw_path).expanduser()
    return out


def _read_chosen_bootargs_sidecar(image_path: Path) -> tuple[str, Path | None]:
    candidates = [
        image_path.parent / "chosen-bootargs.txt",
        image_path.parent.parent / f"{image_path.parent.name}.chosen-bootargs.txt",
    ]
    for cand in candidates:
        if cand.is_file():
            try:
                return cand.read_text(encoding="utf-8", errors="replace").strip(), cand
            except OSError:
                continue
    return "", None


def verify_step_silent_image(
    image_path: Path,
    *,
    max_autoreset_s: int = 3600,
) -> tuple[bool, str, dict[str, Any]]:
    """Enforce strict unattended silence & autoreset invariants via scripts/zizhan_boot_guards.py."""
    meta: dict[str, Any] = {
        "image": str(image_path),
        "max_autoreset_s": int(max_autoreset_s),
    }
    if ATTENDED_PATH_RE.search(str(image_path)):
        return False, f"REFUSED_ATTENDED_IMAGE: path matches forbidden attended marker ({image_path.name})", meta
    if not image_path.is_file():
        return False, f"missing boot image: {image_path}", meta

    guards = _load_boot_guards()
    try:
        embedded_lines = guards.extract_boot_image_args(image_path)
    except ValueError as exc:
        return False, f"zizhan_boot_guards extract failed: {exc}", meta
    if not embedded_lines:
        return False, f"no recognizable unixnu.toml/manifest boot_args in {image_path}", meta

    sidecar_txt, sidecar_path = _read_chosen_bootargs_sidecar(image_path)
    sources = ["embedded"]
    if sidecar_path is not None:
        sources.append(sidecar_path.name)
    meta["sources"] = sources

    try:
        autoreset_s = guards.verify_boot_image_autoreset(
            image_path, min_sec=60, max_sec=int(max_autoreset_s)
        )
    except ValueError as exc:
        return False, f"zizhan_boot_guards autoreset check failed: {exc}", meta
    meta["autoreset_s"] = autoreset_s

    all_tokens: list[str] = []
    for line in embedded_lines:
        all_tokens.extend(tok for tok in line.split() if tok)
    if sidecar_txt:
        all_tokens.extend(tok for tok in sidecar_txt.split() if tok)

    for tok in all_tokens:
        ckey = guards.canonical_bootarg_key(tok).lower()
        if ckey == "attended" or (ckey.endswith("_attended") and guards.parse_u32_bootarg(tok) != 0):
            return False, f"REFUSED_ATTENDED_IMAGE: forbidden boot-arg token {tok!r}", meta

    try:
        guards.validate_unattended_args(
            all_tokens,
            attended=False,
            min_autoreset=60,
            max_autoreset=int(max_autoreset_s),
        )
    except ValueError as exc:
        return False, f"zizhan_boot_guards silence refusal: {exc}", meta

    for req_key in ("zizhan_pulse_dry", "zizhan_haptics_dry"):
        vals = guards.lookup_all_uint_bootargs(all_tokens, req_key)
        if not vals or any(v != 1 for _t, v in vals):
            return False, f"missing or non-1 required silent flag {req_key}=1 in {image_path.name}", meta

    return True, f"ok (autoreset={autoreset_s}s, sources={','.join(sources)})", meta


def build_step_command(
    step: WaveStepSpec,
    *,
    src_root: Path,
    out_root: Path,
    image_path: Path,
    ipa_dir: Path | None = None,
    dry_run: bool = False,
    skip_handoff_check: bool = False,
) -> tuple[list[str], dict[str, str], Path]:
    step_out = out_root / step.step_id
    cmd: list[str] = [
        sys.executable,
        str(MAC_DIR / step.script),
        "--image",
        str(image_path),
        "--out",
        str(step_out),
        "--boot-via",
        "esp-boot",
        "--return-via",
        "reboot-android",
    ]
    if step.extra_args:
        cmd.extend(step.extra_args)
    if step.uses_ipa_dir and ipa_dir is not None:
        cmd.extend(["--ipa-dir", str(ipa_dir)])
    if step.is_delivery_gate and skip_handoff_check:
        cmd.append("--skip-handoff-check")
    if dry_run:
        cmd.append("--dry-run")

    env = dict(os.environ)
    env["ZIZHAN_SRC"] = str(src_root)
    env["ZIZHAN_BOOT_NO_RETRY"] = "1"
    env["ZIZHAN_BOOT_VIA"] = "esp-boot"
    env["ZIZHAN_RETURN_VIA"] = "reboot-android"
    for k, v in step.extra_env:
        env[k] = v
    return cmd, env, step_out


def parse_android_status_payload(raw_stdout: str) -> dict[str, Any]:
    """Parse `lan-rescue.py status` JSON into normalized fields."""
    doc = json.loads(raw_stdout)
    if not isinstance(doc, dict):
        raise ValueError("lan-rescue status did not return a JSON object")
    st = doc.get("status") if isinstance(doc.get("status"), dict) else doc
    if not isinstance(st, dict):
        raise ValueError("lan-rescue status missing status dict")

    ok = bool(st.get("ok"))
    raw_os = st.get("os")
    if isinstance(raw_os, str) and raw_os.strip():
        os_name = raw_os.strip().lower()
    elif ok and str(st.get("device") or "").strip().lower() == "zizhan":
        os_name = "android"
    else:
        os_name = "unknown"

    raw_batt_pct = st.get("batt_pct")
    if raw_batt_pct is None:
        raw_batt_pct = st.get("batt_soc_pct")
    batt_pct: int | None = None
    if raw_batt_pct is not None and not isinstance(raw_batt_pct, bool):
        batt_pct = int(round(float(raw_batt_pct)))

    batt_temp_c: float | None = None
    if st.get("batt_temp_c") is not None and not isinstance(st.get("batt_temp_c"), bool):
        batt_temp_c = float(st["batt_temp_c"])
    elif st.get("batt_temp_dc") is not None and not isinstance(st.get("batt_temp_dc"), bool):
        batt_temp_c = float(st["batt_temp_dc"]) / 10.0

    uptime_s = int(st.get("uptime_s") or 0)
    return {
        "ok": ok,
        "host": str(doc.get("host") or ""),
        "os": os_name,
        "batt_pct": batt_pct,
        "batt_temp_c": round(batt_temp_c, 2) if batt_temp_c is not None else None,
        "uptime_s": uptime_s,
        "raw": st,
    }


def query_android_status(
    *,
    env: dict[str, str],
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    timeout_s: float = 20.0,
) -> tuple[bool, dict[str, Any], str]:
    try:
        res = run_cmd_fn(
            [sys.executable, str(MAC_DIR / "lan-rescue.py"), "status"],
            env=env,
            timeout=timeout_s,
        )
    except Exception as exc:
        return False, {}, f"lan_rescue_exec_error:{exc}"
    rc = int(getattr(res, "returncode", 1))
    stdout = (getattr(res, "stdout", "") or "").strip()
    stderr = (getattr(res, "stderr", "") or "").strip()
    if rc != 0 or not stdout:
        return False, {}, f"lan_rescue_rc={rc}:{stderr[-240:] or stdout[-240:]}"
    try:
        parsed = parse_android_status_payload(stdout)
    except Exception as exc:
        return False, {}, f"lan_rescue_json_error:{exc}"
    if not parsed.get("ok"):
        return False, parsed, "lan_rescue_status_not_ok"
    return True, parsed, "ok"


def wait_for_android_thermal_and_battery_gate(
    *,
    env: dict[str, str],
    min_batt_pct: int = DEFAULT_MIN_BATT_PCT,
    max_batt_temp_c: float = DEFAULT_MAX_BATT_TEMP_C,
    cooldown_wait_max_s: float = DEFAULT_COOLDOWN_WAIT_MAX_S,
    cooldown_poll_s: float = DEFAULT_COOLDOWN_POLL_S,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, str, dict[str, Any]]:
    """Verify Android :8090 is live, os=='android', batt_pct>=min, batt_temp_c<=max (bounded passive wait)."""
    t0 = clock_fn()
    polls = 0
    while True:
        polls += 1
        ok, status, err = query_android_status(env=env, run_cmd_fn=run_cmd_fn)
        if not ok:
            return False, f"ANDROID_UNREACHABLE:{err}", {"polls": polls, "status": status}
        if status.get("os") != "android":
            return (
                False,
                f"NOT_ANDROID_OS:os={status.get('os')!r}",
                {"polls": polls, "status": status},
            )
        batt_pct = status.get("batt_pct")
        if batt_pct is None or batt_pct < int(min_batt_pct):
            return (
                False,
                f"LOW_BATTERY:batt_pct={batt_pct}<{min_batt_pct}",
                {"polls": polls, "status": status},
            )
        temp_c = status.get("batt_temp_c")
        if temp_c is None or temp_c <= float(max_batt_temp_c):
            return (
                True,
                "ok",
                {
                    "polls": polls,
                    "waited_s": round(max(0.0, clock_fn() - t0), 2),
                    "status": status,
                },
            )
        elapsed = max(0.0, clock_fn() - t0)
        if elapsed >= float(cooldown_wait_max_s):
            return (
                False,
                f"THERMAL_TIMEOUT:batt_temp_c={temp_c:.1f}>{max_batt_temp_c:.1f}_after_{elapsed:.0f}s",
                {"polls": polls, "waited_s": round(elapsed, 2), "status": status},
            )
        wait_step = min(float(cooldown_poll_s), max(0.0, float(cooldown_wait_max_s) - elapsed))
        if wait_step <= 0.0:
            return (
                False,
                f"THERMAL_TIMEOUT:batt_temp_c={temp_c:.1f}>{max_batt_temp_c:.1f}",
                {"polls": polls, "waited_s": round(elapsed, 2), "status": status},
            )
        sleep_fn(wait_step)


def _count_redline_hits_obj(obj: Any) -> int:
    """Count total kernel redline hits from any known doctor.json / summary.json redlines schema."""
    if obj is None:
        return 0
    if isinstance(obj, bool):
        return 1 if obj else 0
    if isinstance(obj, int):
        return max(0, obj)
    if isinstance(obj, list):
        return len(obj)
    if isinstance(obj, dict):
        if "total_hits" in obj and isinstance(obj["total_hits"], int) and not isinstance(obj["total_hits"], bool):
            return max(0, obj["total_hits"])
        if "hits" in obj and isinstance(obj["hits"], int) and not isinstance(obj["hits"], bool):
            return max(0, obj["hits"])
        if "categories" in obj and isinstance(obj["categories"], dict):
            return _count_redline_hits_obj(obj["categories"])
        total = 0
        for key, val in obj.items():
            if key in ("category_count", "categories_checked", "checked", "total_categories"):
                continue
            if isinstance(val, dict):
                if "count" in val and isinstance(val["count"], int) and not isinstance(val["count"], bool):
                    total += max(0, val["count"])
                elif "hits" in val and isinstance(val["hits"], int) and not isinstance(val["hits"], bool):
                    total += max(0, val["hits"])
                elif "matches" in val and isinstance(val["matches"], list):
                    total += len(val["matches"])
                else:
                    total += _count_redline_hits_obj(val)
            elif isinstance(val, int) and not isinstance(val, bool):
                total += max(0, val)
            elif isinstance(val, list):
                total += len(val)
        return total
    return 0


def inspect_step_summary(step: WaveStepSpec, step_out: Path) -> dict[str, Any]:
    """Load child wave summary.json / o2-report.json and extract return_android_ok & redline_hits."""
    summary_path: Path | None = None
    for fname in step.summary_filenames:
        cand = step_out / fname
        if cand.is_file():
            summary_path = cand
            break

    summary_doc: dict[str, Any] = {}
    parse_error = ""
    if summary_path is not None:
        try:
            loaded = json.loads(summary_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                summary_doc = loaded
            else:
                parse_error = "summary_not_json_object"
        except Exception as exc:
            parse_error = f"summary_parse_error:{exc}"

    return_android_ok: bool | None = None
    if "return_android_ok" in summary_doc and isinstance(summary_doc["return_android_ok"], bool):
        return_android_ok = summary_doc["return_android_ok"]
    elif isinstance(summary_doc.get("android_return"), dict):
        ar = summary_doc["android_return"]
        if isinstance(ar.get("return_android_ok"), bool):
            return_android_ok = ar["return_android_ok"]

    redline_hits = 0
    if isinstance(summary_doc.get("redline_hits"), int) and not isinstance(summary_doc["redline_hits"], bool):
        redline_hits = max(redline_hits, int(summary_doc["redline_hits"]))
    kdoc = summary_doc.get("klog_doctor")
    if isinstance(kdoc, dict):
        redline_hits = max(redline_hits, _count_redline_hits_obj(kdoc.get("redlines")))
        if isinstance(kdoc.get("redline_hits"), int) and not isinstance(kdoc["redline_hits"], bool):
            redline_hits = max(redline_hits, int(kdoc["redline_hits"]))

    doctor_path = step_out / "doctor.json"
    if doctor_path.is_file():
        try:
            ddoc = json.loads(doctor_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(ddoc, dict):
                redline_hits = max(redline_hits, _count_redline_hits_obj(ddoc.get("redlines")))
                if isinstance(ddoc.get("redline_hits"), int) and not isinstance(ddoc["redline_hits"], bool):
                    redline_hits = max(redline_hits, int(ddoc["redline_hits"]))
        except Exception:
            pass

    return {
        "summary_path": str(summary_path) if summary_path is not None else "",
        "summary_present": summary_path is not None and not parse_error,
        "parse_error": parse_error,
        "status": str(summary_doc.get("status") or ""),
        "return_android_ok": return_android_ok,
        "redline_hits": redline_hits,
    }


def _lock_path(src_root: Path) -> Path:
    return src_root / DEFAULT_LOCK_REL


def _format_lock_line(state: str, *, profile: str, step_id: str, pid: int, note: str = "") -> str:
    parts = [
        state,
        f"queue=run-zero-cooldown-queue",
        f"profile={profile}",
        f"step={step_id}",
        f"pid={pid}",
        f"epoch={int(time.time())}",
    ]
    if note:
        clean_note = re.sub(r"\s+", "_", note.strip())[:160]
        parts.append(f"note={clean_note}")
    return " ".join(parts) + "\n"


def _acquire_device_lock(lock_file: Path, *, profile: str, first_step: str, pid: int) -> tuple[bool, str]:
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    if lock_file.exists():
        try:
            existing = lock_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            existing = "<unreadable>"
        if existing:
            return False, f"existing_device_wave_lock:{existing[:200]}"
    _write_text_atomic(
        lock_file,
        _format_lock_line("RUNNING_ZERO_COOLDOWN_QUEUE", profile=profile, step_id=first_step, pid=pid),
    )
    return True, "acquired"


def _release_device_lock_if_owned(lock_file: Path, *, pid: int) -> None:
    if not lock_file.is_file():
        return
    try:
        txt = lock_file.read_text(encoding="utf-8", errors="replace")
        if f"pid={pid}" in txt and txt.startswith("RUNNING_ZERO_COOLDOWN_QUEUE"):
            lock_file.unlink(missing_ok=True)
    except OSError:
        pass


def build_parser(src_root: Path | None = None) -> argparse.ArgumentParser:
    src = src_root or resolve_src_root()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--profile",
        choices=PROFILE_CHOICES,
        default="all",
        help="Wave queue profile to execute (default: all = 15 waves)",
    )
    ap.add_argument(
        "--only",
        action="append",
        default=[],
        help="Comma-separated (or repeatable) step_id whitelist",
    )
    ap.add_argument(
        "--skip",
        action="append",
        default=[],
        help="Comma-separated (or repeatable) step_id blacklist",
    )
    ap.add_argument(
        "--ipa-dir",
        default="",
        help="Override --ipa-dir forwarded to uat56-ipa-batch-sideload",
    )
    ap.add_argument(
        "--out-root",
        default=str(src / "work/zero-cooldown-queue"),
        help="Root output directory for per-step artifacts and queue-summary.json",
    )
    ap.add_argument(
        "--image-override",
        action="append",
        default=[],
        help="Override image for a step via STEP_ID=PATH (repeatable)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Offline preflight: verify silence guards and run each step script with --dry-run",
    )
    ap.add_argument(
        "--report-json",
        default="",
        help="Optional explicit JSON path to write the dry-run or live queue summary report",
    )
    ap.add_argument(
        "--min-batt-pct",
        type=int,
        default=DEFAULT_MIN_BATT_PCT,
        help=f"Minimum Android battery percentage before each wave (default: {DEFAULT_MIN_BATT_PCT})",
    )
    ap.add_argument(
        "--max-batt-temp-c",
        type=float,
        default=DEFAULT_MAX_BATT_TEMP_C,
        help=f"Maximum Android battery temperature in C before each wave (default: {DEFAULT_MAX_BATT_TEMP_C})",
    )
    ap.add_argument(
        "--cooldown-wait-max-s",
        type=float,
        default=DEFAULT_COOLDOWN_WAIT_MAX_S,
        help=f"Maximum bounded passive wait in seconds if temp > max (default: {DEFAULT_COOLDOWN_WAIT_MAX_S})",
    )
    ap.add_argument(
        "--cooldown-poll-s",
        type=float,
        default=DEFAULT_COOLDOWN_POLL_S,
        help=f"Polling interval in seconds during bounded thermal cooldown (default: {DEFAULT_COOLDOWN_POLL_S})",
    )
    ap.add_argument(
        "--inter-step-settle-s",
        type=float,
        default=DEFAULT_INTER_STEP_SETTLE_S,
        help=f"Short settle delay between steps after Android is verified (default: {DEFAULT_INTER_STEP_SETTLE_S})",
    )
    ap.add_argument(
        "--post-return-lan-wait-s",
        type=float,
        default=DEFAULT_POST_RETURN_LAN_WAIT_S,
        help=(
            "Bounded wait in seconds for Android Wi-Fi :8090 rescue daemon after USB ADB "
            f"boot_completed=1 returns (default: {DEFAULT_POST_RETURN_LAN_WAIT_S})"
        ),
    )
    ap.add_argument(
        "--post-return-lan-poll-s",
        type=float,
        default=DEFAULT_POST_RETURN_LAN_POLL_S,
        help=f"Polling interval in seconds for post-return Android :8090 check (default: {DEFAULT_POST_RETURN_LAN_POLL_S})",
    )
    ap.add_argument(
        "--stop-on-step-fail",
        action="store_true",
        help="Also halt queue on functional non-zero wave rc even when Android returned cleanly with 0 redlines",
    )
    ap.add_argument(
        "--skip-handoff-check",
        action="store_true",
        help="Forward --skip-handoff-check to run-wave-delivery-gate.py",
    )
    return ap


def run_queue_main(
    argv: list[str] | None = None,
    *,
    run_cmd_fn: Callable[..., Any] = _default_run_cmd,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> int:
    src_root = resolve_src_root()
    args = build_parser(src_root).parse_args(argv)
    out_root = Path(args.out_root).expanduser()

    try:
        steps = expand_steps(args.profile, only=args.only, skip=args.skip)
        img_overrides = parse_image_overrides(args.image_override)
    except ValueError as exc:
        print(f"ZERO_COOLDOWN_QUEUE_ERROR: {exc}", file=sys.stderr)
        return 2

    if not steps:
        print("ZERO_COOLDOWN_QUEUE_ERROR: zero steps selected after filtering", file=sys.stderr)
        return 2

    resolved_ipa_dir = resolve_uat56_ipa_dir(src_root, args.ipa_dir or None)

    if args.dry_run:
        results: list[dict[str, Any]] = []
        passed = 0
        refused = 0
        for step in steps:
            img_path = img_overrides.get(step.step_id, src_root / step.image_rel)
            ok_silent, why_silent, img_meta = verify_step_silent_image(
                img_path, max_autoreset_s=step.max_autoreset_s
            )
            cmd, env, step_out = build_step_command(
                step,
                src_root=src_root,
                out_root=out_root,
                image_path=img_path,
                ipa_dir=resolved_ipa_dir if step.uses_ipa_dir else None,
                dry_run=True,
                skip_handoff_check=bool(args.skip_handoff_check),
            )
            rec: dict[str, Any] = {
                "step_id": step.step_id,
                "profile": step.profile,
                "script": step.script,
                "image": str(img_path),
                "out": str(step_out),
                "boot_via": "esp-boot",
                "return_via": "reboot-android",
                "boot_no_retry": env.get("ZIZHAN_BOOT_NO_RETRY") == "1",
                "max_autoreset_s": step.max_autoreset_s,
                "silence_guard_ok": ok_silent,
                "silence_guard_detail": why_silent,
                "img_meta": img_meta,
                "cmd": cmd,
            }
            if step.uses_ipa_dir:
                rec["ipa_dir"] = str(resolved_ipa_dir)
            if not ok_silent:
                rec["status"] = "DRY_RUN_REFUSED"
                rec["rc"] = 2
                refused += 1
                results.append(rec)
                continue

            try:
                proc = run_cmd_fn(cmd, env=env, timeout=DEFAULT_DRY_RUN_TIMEOUT_S)
                rc = int(getattr(proc, "returncode", 1))
                out_txt = (getattr(proc, "stdout", "") or "").strip()
                err_txt = (getattr(proc, "stderr", "") or "").strip()
            except Exception as exc:
                rc = 1
                out_txt = ""
                err_txt = repr(exc)
            rec["rc"] = rc
            rec["stdout_tail"] = out_txt[-400:]
            rec["stderr_tail"] = err_txt[-400:]
            if rc == 0:
                rec["status"] = "DRY_RUN_OK"
                passed += 1
            else:
                rec["status"] = "DRY_RUN_FAILED"
                refused += 1
            results.append(rec)

        report = {
            "schema": "zizhan-zero-cooldown-queue-dry-run-v1",
            "mode": "dry-run",
            "checked_at": now_cst(),
            "profile": args.profile,
            "total": len(results),
            "passed": passed,
            "failed": refused,
            "ok": refused == 0 and passed == len(results),
            "uat56_ipa_dir": str(resolved_ipa_dir),
            "steps": results,
        }
        if args.report_json:
            _write_json_atomic(Path(args.report_json).expanduser(), report)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["ok"] else 2

    # --- Live Zero-Cooldown Execution Mode ---
    out_root.mkdir(parents=True, exist_ok=True)
    summary_path = Path(args.report_json).expanduser() if args.report_json else (out_root / "queue-summary.json")
    lock_file = _lock_path(src_root)
    pid = os.getpid()

    queue_summary: dict[str, Any] = {
        "schema": "zizhan-zero-cooldown-queue-v1",
        "mode": "live",
        "started_at": now_cst(),
        "profile": args.profile,
        "out_root": str(out_root),
        "boot_via": "esp-boot",
        "return_via": "reboot-android",
        "boot_no_retry": True,
        "min_batt_pct": int(args.min_batt_pct),
        "max_batt_temp_c": float(args.max_batt_temp_c),
        "total_planned": len(steps),
        "completed": 0,
        "passed": 0,
        "failed": 0,
        "halted": False,
        "halt_reason": "",
        "status": "INIT",
        "steps": [],
    }

    # Pre-validate ALL selected images offline BEFORE acquiring lock or touching phone!
    resolved_images: dict[str, Path] = {}
    for step in steps:
        img_path = img_overrides.get(step.step_id, src_root / step.image_rel)
        ok_silent, why_silent, _meta = verify_step_silent_image(
            img_path, max_autoreset_s=step.max_autoreset_s
        )
        if not ok_silent:
            queue_summary["status"] = "PREFLIGHT_REFUSED"
            queue_summary["halted"] = True
            queue_summary["halt_reason"] = f"{step.step_id}:{why_silent}"
            queue_summary["finished_at"] = now_cst()
            _write_json_atomic(summary_path, queue_summary)
            print(f"PREFLIGHT REFUSED ({step.step_id}): {why_silent}", file=sys.stderr)
            return 2
        resolved_images[step.step_id] = img_path

    lock_ok, lock_msg = _acquire_device_lock(
        lock_file, profile=args.profile, first_step=steps[0].step_id, pid=pid
    )
    if not lock_ok:
        queue_summary["status"] = "LOCK_CONFLICT"
        queue_summary["halted"] = True
        queue_summary["halt_reason"] = lock_msg
        queue_summary["finished_at"] = now_cst()
        _write_json_atomic(summary_path, queue_summary)
        print(f"LOCK REFUSED: {lock_msg}", file=sys.stderr)
        return 2

    circuit_broken = False
    base_env = dict(os.environ)
    base_env["ZIZHAN_SRC"] = str(src_root)
    base_env["ZIZHAN_BOOT_NO_RETRY"] = "1"

    try:
        for idx, step in enumerate(steps):
            _write_text_atomic(
                lock_file,
                _format_lock_line(
                    "RUNNING_ZERO_COOLDOWN_QUEUE",
                    profile=args.profile,
                    step_id=step.step_id,
                    pid=pid,
                    note=f"step_{idx + 1}_of_{len(steps)}",
                ),
            )
            step_rec: dict[str, Any] = {
                "index": idx + 1,
                "step_id": step.step_id,
                "profile": step.profile,
                "script": step.script,
                "image": str(resolved_images[step.step_id]),
                "started_at": now_cst(),
            }

            # 1. Pre-step Android :8090 + battery + bounded thermal gate
            pre_ok, pre_reason, pre_info = wait_for_android_thermal_and_battery_gate(
                env=base_env,
                min_batt_pct=int(args.min_batt_pct),
                max_batt_temp_c=float(args.max_batt_temp_c),
                cooldown_wait_max_s=float(args.cooldown_wait_max_s),
                cooldown_poll_s=float(args.cooldown_poll_s),
                run_cmd_fn=run_cmd_fn,
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
            step_rec["pre_android_gate"] = {"ok": pre_ok, "reason": pre_reason, **pre_info}
            if not pre_ok:
                step_rec["status"] = "BLOCKED_PRE_GATE"
                step_rec["finished_at"] = now_cst()
                queue_summary["steps"].append(step_rec)
                queue_summary["halted"] = True
                queue_summary["halt_reason"] = f"PRE_GATE:{step.step_id}:{pre_reason}"
                queue_summary["status"] = "CIRCUIT_BROKEN"
                circuit_broken = True
                _write_text_atomic(
                    lock_file,
                    _format_lock_line(
                        "BLOCKED_ZERO_COOLDOWN_PRE_GATE",
                        profile=args.profile,
                        step_id=step.step_id,
                        pid=pid,
                        note=pre_reason,
                    ),
                )
                break

            # 2. Execute single wave step (zero blind retries)
            cmd, step_env, step_out = build_step_command(
                step,
                src_root=src_root,
                out_root=out_root,
                image_path=resolved_images[step.step_id],
                ipa_dir=resolved_ipa_dir if step.uses_ipa_dir else None,
                dry_run=False,
                skip_handoff_check=bool(args.skip_handoff_check),
            )
            step_rec["out"] = str(step_out)
            step_rec["cmd"] = cmd

            t_step = clock_fn()
            try:
                proc = run_cmd_fn(cmd, env=step_env, timeout=step.step_timeout_s)
                rc = int(getattr(proc, "returncode", 1))
                out_txt = (getattr(proc, "stdout", "") or "").strip()
                err_txt = (getattr(proc, "stderr", "") or "").strip()
            except Exception as exc:
                rc = 1
                out_txt = ""
                err_txt = repr(exc)
            step_rec["elapsed_s"] = round(max(0.0, clock_fn() - t_step), 2)
            step_rec["rc"] = rc
            step_rec["stdout_tail"] = out_txt[-500:]
            step_rec["stderr_tail"] = err_txt[-500:]

            # 3. Post-step summary & Android :8090 verification (hard circuit-breaker!)
            child_audit = inspect_step_summary(step, step_out)
            step_rec["child_audit"] = child_audit

            post_ok, post_status, post_err = query_android_status(env=base_env, run_cmd_fn=run_cmd_fn)
            post_is_android = bool(post_ok and post_status.get("os") == "android")
            post_poll_attempts = 1
            lan_wait_max_s = max(0.0, float(args.post_return_lan_wait_s))
            lan_poll_s = max(0.5, float(args.post_return_lan_poll_s))
            if (not post_is_android) and (child_audit["return_android_ok"] is not False) and lan_wait_max_s > 0.0:
                lan_deadline = clock_fn() + lan_wait_max_s
                max_extra_polls = max(1, int(lan_wait_max_s / lan_poll_s) + 1)
                extra = 0
                while (not post_is_android) and extra < max_extra_polls and clock_fn() < lan_deadline:
                    sleep_fn(lan_poll_s)
                    extra += 1
                    post_poll_attempts += 1
                    post_ok, post_status, post_err = query_android_status(env=base_env, run_cmd_fn=run_cmd_fn)
                    post_is_android = bool(post_ok and post_status.get("os") == "android")
            step_rec["post_android_status"] = {
                "ok": post_is_android,
                "poll_attempts": post_poll_attempts,
                "error": "" if post_is_android else (post_err if not post_ok else f"os={post_status.get('os')!r}"),
                "status": post_status,
            }

            breaker_reasons: list[str] = []
            if child_audit["return_android_ok"] is False:
                breaker_reasons.append("return_android_ok_false")
            if not post_is_android:
                breaker_reasons.append(f"post_android_unreachable:{step_rec['post_android_status']['error']}")
            if int(child_audit["redline_hits"]) > 0:
                breaker_reasons.append(f"kernel_redline_hits={child_audit['redline_hits']}")

            step_rec["breaker_reasons"] = breaker_reasons
            step_rec["finished_at"] = now_cst()
            queue_summary["completed"] += 1

            if breaker_reasons:
                step_rec["status"] = "CIRCUIT_BROKEN"
                queue_summary["failed"] += 1
                queue_summary["steps"].append(step_rec)
                queue_summary["halted"] = True
                reason_str = ";".join(breaker_reasons)
                queue_summary["halt_reason"] = f"CIRCUIT_BREAK:{step.step_id}:{reason_str}"
                queue_summary["status"] = "CIRCUIT_BROKEN"
                circuit_broken = True
                _write_text_atomic(
                    lock_file,
                    _format_lock_line(
                        "BLOCKED_ZERO_COOLDOWN_CIRCUIT_BREAK",
                        profile=args.profile,
                        step_id=step.step_id,
                        pid=pid,
                        note=reason_str,
                    ),
                )
                break

            if rc == 0:
                step_rec["status"] = "PASS"
                queue_summary["passed"] += 1
            else:
                step_rec["status"] = "FAIL"
                queue_summary["failed"] += 1
            queue_summary["steps"].append(step_rec)
            _write_json_atomic(summary_path, queue_summary)

            if rc != 0 and args.stop_on_step_fail:
                queue_summary["halted"] = True
                queue_summary["halt_reason"] = f"STEP_FAIL:{step.step_id}:rc={rc}"
                queue_summary["status"] = "STOPPED_ON_STEP_FAIL"
                break

            if idx + 1 < len(steps) and float(args.inter_step_settle_s) > 0.0:
                sleep_fn(float(args.inter_step_settle_s))

        if not queue_summary["halted"]:
            queue_summary["status"] = "PASS" if queue_summary["failed"] == 0 else "COMPLETED_WITH_FAILS"
    finally:
        queue_summary["finished_at"] = now_cst()
        _write_json_atomic(summary_path, queue_summary)
        if not circuit_broken:
            _release_device_lock_if_owned(lock_file, pid=pid)

    print(json.dumps(queue_summary, indent=2, ensure_ascii=False))
    return 0 if queue_summary["status"] == "PASS" else 1


def main(argv: list[str] | None = None) -> int:
    return run_queue_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
