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
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

MAC_DIR = Path(__file__).resolve().parent
REPO = MAC_DIR.parents[2]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
SCHEMA = "zizhan-pre-attended-smoke-v1"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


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


class SmokeHttpClient:
    """Thin HTTP client over `zizhan_debugd` (:8089) that returns errors instead of exiting."""

    def __init__(self, host: str, port: int, token: str, timeout: float = 10.0):
        if ":" in host and not host.startswith("["):
            h_part, p_part = host.rsplit(":", 1)
            if p_part.isdigit():
                host = h_part
                port = int(p_part)
        self.host = host
        self.port = port
        self.base = f"http://{host}:{port}"
        self.token = token
        self.timeout = timeout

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
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, raw

    def get_status(self, timeout: float | None = None) -> dict[str, Any]:
        _, _, raw = self.request("GET", "/api/status", timeout=timeout)
        return json.loads(raw.decode("utf-8"))

    def keepalive(self, seconds: int = 360) -> None:
        self.request("POST", "/api/keepalive", {"seconds": seconds})

    def send_input(self, **params: object) -> dict[str, Any]:
        _, _, raw = self.request("POST", "/api/input", params)
        return json.loads(raw.decode("utf-8"))

    def open_url(self, url: str) -> dict[str, Any]:
        _, _, raw = self.request("POST", "/api/open", {"url": url})
        return json.loads(raw.decode("utf-8"))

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
        for _ in range(128):
            _, hdrs, raw = self.request(
                "GET",
                "/api/klog",
                {"since": since, "zone": zone, "max": 65536},
                timeout=max(self.timeout, 12.0),
            )
            if raw:
                chunks.append(raw)
                total_read += len(raw)
            next_seq = int(hdrs.get("x-zizhan-next-seq", str(since + len(raw))))
            total_seq = int(hdrs.get("x-zizhan-total-seq", str(next_seq)))
            if next_seq <= since or next_seq >= total_seq or total_read >= max_bytes:
                break
            since = next_seq
        return b"".join(chunks)

    def reboot(self, target: str) -> None:
        self.request("POST", "/api/reboot", {"target": target})


def validate_png_screenshot(raw: bytes) -> dict[str, Any]:
    """Check that a captured PNG is non-empty, structurally valid, and not degenerate."""
    valid_magic = raw.startswith(PNG_MAGIC)
    size = len(raw)
    digest = hashlib.sha256(raw).hexdigest() if raw else ""
    ok = valid_magic and size >= 64
    return {
        "ok": ok,
        "bytes": size,
        "valid_png_magic": valid_magic,
        "sha256": digest[:16],
    }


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
) -> dict[str, Any]:
    """Run unified klog-doctor + crash-triage gate on a klog byte buffer."""
    doctor_doc = DOCTOR.analyze_klog(
        klog_bytes,
        label=label,
        allow_jetsam_proc=allow_jetsam_proc,
        allow_daemon_crash=allow_daemon_crash,
    )
    klog_text = klog_bytes.decode("utf-8", errors="replace")
    raw_crashes = TRIAGE.parse_log_crashes(klog_text, source_name=label)
    sym = TRIAGE.AdaptiveSymbolizer(
        dsc_dir=dsc_dir,
        dsc_file=dsc_file,
        kernel_path=kernel_path,
    )
    triage_doc = TRIAGE.triage_records(raw_crashes, sym)

    blockers: list[str] = []
    if doctor_doc.get("overall_verdict") != "PASS":
        cats = doctor_doc.get("redlines", {}).get("categories", {})
        hit_cats = [f"{k}={v['count']}" for k, v in cats.items() if v.get("count", 0) > 0]
        if hit_cats:
            blockers.append("klog-doctor 红线命中：" + ", ".join(hit_cats))
        else:
            blockers.append(f"klog-doctor 判定 FAIL（{doctor_doc.get('error', 'sleep/redline')}）")

    if triage_doc.get("crash_count", 0) > 0:
        procs = sorted({f"{c['process']}[{c['pid']}]" for c in triage_doc.get("crashes", [])})
        blockers.append(
            f"crash-triage 捕获 {triage_doc['crash_count']} 条崩溃：{', '.join(procs[:6])}"
        )

    wifi_warnings = [w for w in (doctor_doc.get("warnings") or []) if "Wi-Fi DHCP" in w]
    if fail_on_wifi_warn and wifi_warnings:
        blockers.append("严格 Wi-Fi 门禁拦截：" + "; ".join(wifi_warnings))

    return {
        "gate_verdict": "GO" if not blockers else "BLOCK",
        "blockers": blockers,
        "warnings": list(doctor_doc.get("warnings") or []),
        "doctor": doctor_doc,
        "triage": triage_doc,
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
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_exc = exc
        if time.monotonic() >= deadline:
            if last_exc is not None:
                raise last_exc
            return None
        time.sleep(interval_s)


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
    allow_attended: bool = False,
    reboot_target: str = "none",
    dsc_dir: Path | None = None,
    dsc_file: Path | None = None,
    kernel_path: Path | None = None,
    allow_jetsam_proc: str | None = None,
    allow_daemon_crash: str | None = None,
    fail_on_wifi_warn: bool = False,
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

    # 1. Boot readiness + silence invariant + baseline snapshot
    try:
        st0 = _poll_until(lambda: client.get_status(timeout=5.0), boot_timeout_s, poll_interval_s)
    except Exception as exc:
        rec_step("boot_ready", False, f"debugd 不可达：{exc}")
        return _assemble_report(label, "live", steps, blockers, None, None)

    if st0 is None:
        rec_step("boot_ready", False, f"{boot_timeout_s:.0f}s 内未获取到 /api/status")
        return _assemble_report(label, "live", steps, blockers, None, None)

    try:
        client.keepalive(360)
    except Exception:
        pass

    user_present = int(st0.get("user_present", 0) or 0)
    if user_present != 0 and not allow_attended:
        rec_step(
            "silence_invariant",
            False,
            f"检测到 user_present={user_present}，无人准入轮必须保持静音（或显式传 --allow-attended）",
        )
    else:
        rec_step("silence_invariant", True, f"user_present={user_present}")

    sb_execs_start = int(st0.get("hot_ui_sb_execs", 0) or 0)
    zc_start = int(st0.get("zc_flipped_tag", 0) or 0)
    rec_step(
        "boot_ready",
        True,
        f"uptime={int(st0.get('uptime_ms', 0)) // 1000}s inner_pwr={st0.get('inner_display_pwr')} zc={zc_start} sb_execs={sb_execs_start}",
        uptime_ms=st0.get("uptime_ms"),
        zc_flipped_tag=zc_start,
        hot_ui_sb_execs=sb_execs_start,
    )

    try:
        _, raw_shot0 = client.screenshot("inner", scale=2)
        sh0 = validate_png_screenshot(raw_shot0)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{label}-baseline.png").write_bytes(raw_shot0)
        rec_step(
            "baseline_screenshot",
            sh0["ok"],
            f"{sh0['bytes']} B png={sh0['valid_png_magic']}",
            bytes=sh0["bytes"],
            valid_png_magic=sh0["valid_png_magic"],
            sha256=sh0["sha256"],
        )
    except Exception as exc:
        rec_step("baseline_screenshot", False, f"基线截屏失败：{exc}")

    # 2. Deep-sleep / display-off -> wake cycle(s)
    for cyc in range(1, max(1, sleep_cycles) + 1):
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
        if int(st_woke.get("inner_display_pwr", 0)) == 0:
            try:
                client.send_input(op="key", name="power", ms=80)
                time.sleep(min(settle_s, 1.0))
                st_woke = client.get_status(timeout=5.0)
            except Exception as exc:
                rec_step(step_prefix, False, f"唤醒后亮屏失败：{exc}")
                break

        woke_pwr = int(st_woke.get("inner_display_pwr", 0))
        rec_step(
            step_prefix,
            disp_off_seen and woke_pwr == 1,
            f"mode={sleep_mode} disp_off={disp_off_seen} woke_inner_pwr={woke_pwr} zc={st_woke.get('zc_flipped_tag')}",
            zc_flipped_tag=st_woke.get("zc_flipped_tag"),
        )

    # 3. Post-wake interactive sequence: unlock swipe -> Control Center -> brightness slider commit -> dismiss
    st_pre_interact: dict[str, Any] = {}
    try:
        st_pre_interact = client.get_status(timeout=5.0)
    except Exception:
        pass
    zc_pre_interact = int(st_pre_interact.get("zc_flipped_tag", zc_start) or 0)

    interact_ops: list[tuple[str, dict[str, object]]] = [
        ("unlock_swipe", {"op": "swipe", "panel": "inner", "x0": 1080, "y0": 1820, "x1": 1080, "y1": 720, "ms": 240, "steps": 14}),
        ("cc_open", {"op": "swipe", "panel": "inner", "x0": 1980, "y0": 30, "x1": 1980, "y1": 620, "ms": 240, "steps": 12}),
        ("brightness_up", {"op": "swipe", "panel": "inner", "x0": 1760, "y0": 520, "x1": 1760, "y1": 380, "ms": 220, "steps": 10}),
        ("brightness_down", {"op": "swipe", "panel": "inner", "x0": 1760, "y0": 380, "x1": 1760, "y1": 500, "ms": 220, "steps": 10}),
        ("cc_dismiss", {"op": "tap", "panel": "inner", "x": 400, "y": 960, "ms": 60}),
    ]
    interact_ok = True
    interact_err = ""
    for op_name, op_params in interact_ops:
        try:
            client.send_input(**op_params)
            if settle_s > 0:
                time.sleep(min(settle_s, 0.8))
        except Exception as exc:
            interact_ok = False
            interact_err = f"{op_name} 失败：{exc}"
            break

    if interact_ok and open_url:
        try:
            client.open_url(open_url)
            if settle_s > 0:
                time.sleep(settle_s)
        except Exception as exc:
            interact_ok = False
            interact_err = f"open_url({open_url}) 失败：{exc}"

    rec_step(
        "unlock_and_brightness",
        interact_ok,
        "已执行上滑解锁 + 控制中心亮度滑块提交与恢复" if interact_ok else interact_err,
    )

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
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{label}-post-wake.png").write_bytes(raw_shot1)
        rec_step(
            "post_wake_screenshot",
            sh1["ok"],
            f"{sh1['bytes']} B png={sh1['valid_png_magic']}",
            bytes=sh1["bytes"],
            valid_png_magic=sh1["valid_png_magic"],
            sha256=sh1["sha256"],
        )
    except Exception as exc:
        rec_step("post_wake_liveness", False, f"交互后探活失败（疑似 backboardd 崩溃或 8s 节流冻屏）：{exc}")

    # 5. Drain klog and run unified klog-doctor + crash-triage gate
    klog_bytes = b""
    try:
        klog_bytes = client.drain_klog(zone=0)
        if out_dir is not None and klog_bytes:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{label}.klog.txt").write_bytes(klog_bytes)
        rec_step("klog_harvest", len(klog_bytes) > 0, f"拉取 {len(klog_bytes)} B 实时日志")
    except Exception as exc:
        rec_step("klog_harvest", False, f"拉取实时 klog 失败：{exc}")

    gate_res: dict[str, Any] | None = None
    if klog_bytes:
        gate_res = evaluate_klog_gate(
            klog_bytes,
            label=label,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=allow_jetsam_proc,
            allow_daemon_crash=allow_daemon_crash,
            fail_on_wifi_warn=fail_on_wifi_warn,
        )
        blockers.extend(gate_res["blockers"])

    if reboot_target in ("android", "fastboot"):
        try:
            client.reboot(reboot_target)
            rec_step("clean_reboot", True, f"已下发 reboot target={reboot_target}")
        except Exception as exc:
            rec_step("clean_reboot", False, f"下发 reboot({reboot_target}) 失败：{exc}")

    return _assemble_report(label, "live", steps, blockers, gate_res, st_end if "st_end" in locals() else None)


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
) -> dict[str, Any]:
    verdict = "GO" if not blockers else "BLOCK"
    doctor_doc = (gate_res or {}).get("doctor")
    triage_doc = (gate_res or {}).get("triage")
    warnings = list((gate_res or {}).get("warnings") or [])
    return {
        "schema": SCHEMA,
        "label": label,
        "mode": mode,
        "verdict": verdict,
        "attended_ready": verdict == "GO",
        "blockers": blockers,
        "warnings": warnings,
        "steps": steps,
        "final_status": final_status,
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


def render_gate_markdown(doc: dict[str, Any]) -> str:
    badge = "GO FOR ATTENDED" if doc["verdict"] == "GO" else "BLOCK ATTENDED"
    lines = [
        f"# 人工验收前无人准入闸门报告（`{doc['label']}`）",
        "",
        f"- **准入结论**：**`{badge}`**（模式：`{doc['mode']}`）",
    ]
    ds = doc.get("doctor_summary")
    ts = doc.get("triage_summary")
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

    if ts and ts.get("crashes"):
        lines.extend(
            [
                "",
                "## 2. 捕获崩溃摘要",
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
    p.add_argument("--allow-attended", action="store_true", help="Allow user_present=1 instead of enforcing silent unattended mode")
    p.add_argument("--reboot-target", choices=("none", "android", "fastboot"), default="none", help="Optional clean reboot after gate")
    p.add_argument("--dsc-dir", default=os.environ.get("ZIZHAN_DSC_DIR", ""), help="Optional extracted 22H374 DSC directory")
    p.add_argument("--dsc-file", default=os.environ.get("ZIZHAN_DSC", ""), help="Optional 22H374 dyld_shared_cache file")
    p.add_argument("--kernel", default="", help="Optional XNU kernel Mach-O for panic symbolication")
    p.add_argument("--allow-jetsam-proc", default=None, help="Regex exempted from Jetsam redline")
    p.add_argument("--allow-daemon-crash", default=None, help="Regex exempted from core_daemon_crash/launchd_throttle")
    p.add_argument("--fail-on-wifi-warn", action="store_true", help="Also BLOCK on mild Wi-Fi DHCP lost-discover warnings")
    p.add_argument("--json", dest="json_out", help="Write scrubbed JSON gate report")
    p.add_argument("--md", dest="md_out", help="Write scrubbed Markdown gate report")
    p.add_argument("--quiet", action="store_true", help="Suppress Markdown stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    dsc_dir = Path(args.dsc_dir) if args.dsc_dir else None
    dsc_file = Path(args.dsc_file) if args.dsc_file else None
    kernel_path = Path(args.kernel) if args.kernel else None
    token = ""

    if args.klog_only:
        kp = Path(args.klog_only)
        if not kp.is_file():
            parser.error(f"klog file not found: {kp}")
        label = args.label or kp.stem
        gate_res = evaluate_klog_gate(
            kp.read_bytes(),
            label=label,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            fail_on_wifi_warn=args.fail_on_wifi_warn,
        )
        doc = _assemble_report(label, "klog-only", [], list(gate_res["blockers"]), gate_res, None)
    else:
        host = args.host.strip() if args.host else ZCTL.discover_host(DEFAULT_SRC)
        token = ZCTL.load_token(args, DEFAULT_SRC)
        client = SmokeHttpClient(host=host, port=args.port, token=token)
        label = args.label or "pre-attended-smoke"
        out_dir = Path(args.out_dir) if args.out_dir else None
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
            allow_attended=args.allow_attended,
            reboot_target=args.reboot_target,
            dsc_dir=dsc_dir,
            dsc_file=dsc_file,
            kernel_path=kernel_path,
            allow_jetsam_proc=args.allow_jetsam_proc,
            allow_daemon_crash=args.allow_daemon_crash,
            fail_on_wifi_warn=args.fail_on_wifi_warn,
        )

    extra_secrets = (token,) if token else ()
    clean_json = DOCTOR.scrub_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", extra_secrets=extra_secrets)
    clean_md = DOCTOR.scrub_text(render_gate_markdown(doc), extra_secrets=extra_secrets)

    if args.json_out:
        pj = Path(args.json_out)
        pj.parent.mkdir(parents=True, exist_ok=True)
        pj.write_text(clean_json, encoding="utf-8")
    if args.md_out:
        pm = Path(args.md_out)
        pm.parent.mkdir(parents=True, exist_ok=True)
        pm.write_text(clean_md, encoding="utf-8")
    if not args.quiet:
        sys.stdout.write(clean_md)
    return 0 if doc["verdict"] == "GO" else 1


if __name__ == "__main__":
    raise SystemExit(main())
