#!/usr/bin/env python3
"""One-command LAN evidence collector for `video-8` (`OUTER-04`/`05` + `CAM-04` + `DBG-01`).

Sequentially runs `tools/zizhan/mac/zctl.py` to capture:
  1. `status --json` (`status.json`)
  2. `shot --panel inner` (`shot-inner.<ext>`)
  3. `shot --panel outer` (`shot-outer.<ext>`)
  4. `log --since -1 --tail <N>` (`klog.txt`)

Archives outputs with timestamps and SHA-256 digests into `--out-dir` (or
`$ZIZHAN_SRC/logs/video8-collect/<timestamp>-<label>`) and writes a concise
`summary.md` aligned with `docs/progress/HUMAN_CHECKLIST.md` for ledger updates.
Single-step failures or timeouts never abort remaining steps; timeouts and empty
or corrupt screenshots/logs are strictly marked `FAIL`, never `PASS`.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time
import zlib

REPO = Path(__file__).resolve().parents[3]
DEFAULT_SRC = Path(os.environ.get("ZIZHAN_SRC", str(REPO.parent)))
DEFAULT_ZCTL = Path(__file__).resolve().with_name("zctl.py")

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_BPP = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def sanitize_label(label: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", label.strip()).strip("-")
    return cleaned or "video-8"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_known_secrets(token_file: str | None, src: Path) -> list[str]:
    secrets: list[str] = []
    env_tok = os.environ.get("ZIZHAN_DBG_TOKEN", "").strip()
    if env_tok:
        secrets.append(env_tok)
    cand = Path(token_file) if token_file else (src / "work/.zizhan-dbg-token")
    try:
        if cand.is_file():
            tok = cand.read_text(errors="ignore").strip()
            if tok:
                secrets.append(tok)
    except OSError:
        pass
    return [s for s in secrets if len(s) >= 4]


def scrub_text(text: str, src: Path, secrets: list[str]) -> str:
    out = text
    for sec in secrets:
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
    return out


def format_cmd_display(cmd: list[str], src: Path, secrets: list[str]) -> str:
    parts: list[str] = []
    redact_next = False
    for idx, arg in enumerate(cmd):
        if idx == 0:
            parts.append("python3")
            continue
        if redact_next:
            parts.append("<TOKEN_FILE>")
            redact_next = False
            continue
        if arg == "--token-file":
            parts.append(arg)
            redact_next = True
            continue
        parts.append(scrub_text(arg, src, secrets))
    return " ".join(parts)


def verify_png_bytes(data: bytes) -> tuple[bool, str, int, int]:
    if len(data) < 33 or data[:8] != PNG_SIG:
        return False, f"invalid PNG signature ({len(data)} B)", 0, 0
    pos = 8
    width = height = 0
    color_type = -1
    bit_depth = 0
    saw_ihdr = False
    saw_iend = False
    idat = bytearray()
    while pos + 12 <= len(data):
        length, ctype = struct.unpack_from(">I4s", data, pos)
        end_payload = pos + 8 + length
        if end_payload + 4 > len(data):
            return False, f"truncated PNG chunk {ctype!r}", 0, 0
        payload = data[pos + 8 : end_payload]
        crc_got = struct.unpack_from(">I", data, end_payload)[0]
        crc_exp = zlib.crc32(data[pos + 4 : end_payload]) & 0xFFFFFFFF
        if crc_got != crc_exp:
            return False, f"PNG CRC mismatch in {ctype!r}", 0, 0
        if ctype == b"IHDR":
            if length != 13:
                return False, f"invalid IHDR length {length}", 0, 0
            width, height, bit_depth, color_type = struct.unpack_from(">IIBB", payload, 0)
            saw_ihdr = True
        elif ctype == b"IDAT":
            idat.extend(payload)
        elif ctype == b"IEND":
            saw_iend = True
            break
        pos = end_payload + 4
    if not (saw_ihdr and saw_iend):
        return False, "incomplete PNG (missing IHDR or IEND)", 0, 0
    if width <= 0 or height <= 0:
        return False, f"zero PNG dimensions {width}x{height}", 0, 0
    if not idat:
        return False, "empty PNG IDAT payload", 0, 0
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error as exc:
        return False, f"corrupt PNG zlib stream: {exc}", 0, 0
    if bit_depth == 8 and color_type in PNG_BPP:
        expected = height * (1 + width * PNG_BPP[color_type])
        if len(raw) != expected:
            return False, f"PNG scanline byte mismatch ({len(raw)} != {expected})", 0, 0
    elif len(raw) == 0:
        return False, "decompressed PNG image is empty", 0, 0
    return True, "valid PNG", width, height


def verify_jpeg_bytes(data: bytes) -> tuple[bool, str, int, int]:
    if len(data) < 64 or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
        return False, f"invalid or truncated JPEG ({len(data)} B)", 0, 0
    pos = 2
    width = height = 0
    while pos + 4 <= len(data) - 2:
        if data[pos] != 0xFF:
            pos += 1
            continue
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0xDA:
            break
        if pos + 2 > len(data):
            return False, "truncated JPEG segment length", 0, 0
        seg_len = struct.unpack_from(">H", data, pos)[0]
        if seg_len < 2 or pos + seg_len > len(data):
            return False, "corrupt JPEG segment bounds", 0, 0
        if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 7:
            height, width = struct.unpack_from(">HH", data, pos + 3)
        pos += seg_len
    if width <= 0 or height <= 0:
        return False, "JPEG missing valid SOF dimensions", 0, 0
    return True, "valid JPEG", width, height


def verify_image_file(path: Path, requested_fmt: str) -> tuple[bool, str, int, int, str]:
    if not path.is_file():
        return False, "screenshot file not created", 0, 0, ""
    data = path.read_bytes()
    if len(data) == 0:
        return False, "empty screenshot file (0 B)", 0, 0, ""
    digest = sha256_bytes(data)
    if data[:8] == PNG_SIG or requested_fmt == "png":
        if data[:8] != PNG_SIG:
            return False, f"expected PNG, got non-PNG payload ({len(data)} B)", 0, 0, digest
        ok, msg, w, h = verify_png_bytes(data)
        return ok, msg, w, h, digest
    ok, msg, w, h = verify_jpeg_bytes(data)
    return ok, msg, w, h, digest


def build_common_zctl_cmd(args: argparse.Namespace, zctl_path: Path) -> list[str]:
    cmd = [sys.executable, str(zctl_path)]
    if args.host:
        cmd.extend(["--host", args.host])
    cmd.extend(["--port", str(args.port)])
    if args.token_file:
        cmd.extend(["--token-file", args.token_file])
    cmd.extend(["--timeout", f"{args.timeout:g}"])
    if args.no_keepalive:
        cmd.append("--no-keepalive")
    return cmd


def run_zctl_capture(
    cmd: list[str],
    step_timeout: float,
    env: dict[str, str],
) -> tuple[str, int | None, bytes, str, float]:
    """Run one zctl subprocess and classify process outcome: ok | timeout | error."""
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            env=env,
            timeout=step_timeout,
            check=False,
        )
        dt_ms = (time.monotonic() - t0) * 1000.0
        stderr_s = proc.stderr.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            lower_err = stderr_s.lower()
            if "timed out" in lower_err or "timeout" in lower_err:
                return "timeout", proc.returncode, proc.stdout, stderr_s or "socket timeout", dt_ms
            return "error", proc.returncode, proc.stdout, stderr_s or f"exit code {proc.returncode}", dt_ms
        return "ok", 0, proc.stdout, stderr_s, dt_ms
    except subprocess.TimeoutExpired as exc:
        dt_ms = (time.monotonic() - t0) * 1000.0
        partial_err = ""
        if exc.stderr:
            raw_err = exc.stderr if isinstance(exc.stderr, bytes) else exc.stderr.encode("utf-8", errors="replace")
            partial_err = raw_err.decode("utf-8", errors="replace").strip()
        msg = f"subprocess timed out after {step_timeout:.2f}s"
        if partial_err:
            msg = f"{msg} ({partial_err})"
        return "timeout", None, b"", msg, dt_ms
    except OSError as exc:
        dt_ms = (time.monotonic() - t0) * 1000.0
        return "error", None, b"", f"OS error launching zctl: {exc}", dt_ms


def summarize_klog(text: str) -> dict[str, object]:
    lines = text.splitlines()
    markers: list[str] = []
    patterns = (
        ("outer_power", "ZIZHAN_OUTER_POWER:"),
        ("sleep_batt", "ZIZHAN_SLEEP_BATT:"),
        ("haptics", "ZIZHAN_HAPTICS:"),
        ("receiver", "ZIZHAN_RECEIVER_MODE:"),
        ("cam", "ZIZHAN_CAM"),
    )
    for tag, needle in patterns:
        hits = [ln.strip() for ln in lines if needle in ln]
        if hits:
            markers.append(f"{tag}={len(hits)} (last: {hits[-1][:100]})")
    panic_hits = sum(1 for ln in lines if "panic(" in ln.lower())
    return {
        "lines": len(lines),
        "panic_mentions": panic_hits,
        "markers": markers,
    }


def render_summary_md(manifest: dict[str, object]) -> str:
    steps = manifest["steps"]
    assert isinstance(steps, list)
    st_step = next((s for s in steps if s["id"] == "status"), {})
    in_step = next((s for s in steps if s["id"] == "shot_inner"), {})
    out_step = next((s for s in steps if s["id"] == "shot_outer"), {})
    log_step = next((s for s in steps if s["id"] == "klog"), {})

    parsed_st = st_step.get("parsed") if isinstance(st_step.get("parsed"), dict) else {}
    lid_map = {0: "open(0)", 1: "closed(1)"}
    view_map = {0: "off(0)", 1: "clock(1)", 2: "desktop-2:1(2)", 3: "desktop-1:1(3)"}
    lid_desc = lid_map.get(parsed_st.get("lid_closed"), "unknown") if parsed_st else "n/a"
    view_desc = view_map.get(parsed_st.get("outer_active_view"), "unknown") if parsed_st else "n/a"
    inner_pwr = parsed_st.get("inner_display_pwr", "n/a") if parsed_st else "n/a"
    user_pres = parsed_st.get("user_present", "n/a") if parsed_st else "n/a"
    batt_desc = (
        f"{parsed_st.get('batt_soc_pct')}% / {parsed_st.get('batt_mv')} mV / {parsed_st.get('batt_ma')} mA"
        if parsed_st
        else "n/a"
    )

    klog_meta = log_step.get("klog_summary") if isinstance(log_step.get("klog_summary"), dict) else {}
    marker_list = klog_meta.get("markers") if isinstance(klog_meta.get("markers"), list) else []
    marker_str = "; ".join(str(m) for m in marker_list) if marker_list else "无特定关键字命中（或未采集）"

    lines = [
        f"# `video-8` 局域网采证归档摘要（`{manifest['label']}`）",
        "",
        f"- **总体采证状态**：**`{manifest['overall_status']}`**（模式：`{manifest['mode']}`）",
        f"- **开始时间**：`{manifest['started_at']}`",
        f"- **完成时间**：`{manifest['finished_at']}`",
        f"- **目标端点**：`{manifest['endpoint']}`",
        "",
        "> 说明：下表「状态」仅代表局域网采证产物完整性（非超时、非空 JSON/PNG/JPEG/日志）；真机视觉/触感/听觉验收结论须由人工核对后勾选并回填 `docs/progress/STATUS.md` 与 `porting.toml`。",
        "",
        "## 1. 自动采证子项结果",
        "",
        "| 子项 | 状态 | 耗时 (ms) | 归档文件 | 大小 (B) | 校验与摘要 |",
        "| --- | --- | ---: | --- | ---: | --- |",
    ]
    for s in steps:
        art = f"`{s['artifact']}`" if s.get("artifact") else "-"
        detail = str(s.get("detail", "")).replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{s['id']}` | **`{s['status']}`** | {s['duration_ms']:.1f} | {art} | {s['bytes']} | {detail} |"
        )

    lines.extend(
        [
            "",
            "## 2. 对照 `docs/progress/HUMAN_CHECKLIST.md` 人工验收回填单",
            "",
            "| 验收项 | `HUMAN_CHECKLIST.md` 必查要点 | 本次自动采证参考数据 | 人工结论（待勾选） |",
            "| --- | --- | --- | --- |",
            (
                "| **`OUTER-04`** 合盖锁屏时钟、`1:1` 默认与竖屏锁 | "
                "物理合盖先进 `12 s` 大字时钟且横竖转不乱转；单指上滑/双击进 `1:1` (`1080x1916`) 满高正竖屏桌面；底部五胶囊 `ZOOM` 可切换 `1:1 <-> 2:1` 或回时钟 | "
                f"`lid={lid_desc}`, `outer_view={view_desc}`, 外屏截图=`{out_step.get('status', 'SKIP')}` (`{out_step.get('artifact') or '-'}`) | "
                "`[ ] PASS` `[ ] FAIL` 备注： |"
            ),
            (
                "| **`OUTER-05`** 外屏物理电源键亮灭屏与深睡联动 | "
                "合盖短按电源键外屏立即熄灭断电（内屏保持不亮）；再短按电源键重新点亮回锁屏时钟；展开恢复内屏 120 Hz 与四向自动旋转；3s 长按复位保留 | "
                f"`inner_pwr={inner_pwr}`, 日志摘要：`{marker_str}` | "
                "`[ ] PASS` `[ ] FAIL` 备注： |"
            ),
            (
                "| **`CAM-04`** 三摄正方向、降噪色彩与二维码扫码 | "
                "打开「兼容套件验证」或「扫码相机验证」，切 `1x`/`0.6x`/`前置` 确认内外屏各握姿正立不颠倒、自拍水平镜像自然、噪点偏色改善、二维码识别与 `拍照 JPEG` 正常 | "
                f"内屏截图=`{in_step.get('status', 'SKIP')}` (`{in_step.get('artifact') or '-'}`), 外屏截图=`{out_step.get('status', 'SKIP')}` | "
                "`[ ] PASS` `[ ] FAIL` 备注： |"
            ),
            (
                "| **`M1` / `POWER-08`** 音频/线性马达与 `<1 W` 深睡复核 | "
                "点击 `X轴清脆震动`、`顶部听筒试音`、`双扬外放试音` 确认触感与声音路由正常，熄屏深睡电流保持 `<1 W` | "
                f"`user_present={user_pres}`, 电池=`{batt_desc}`, `klog`=`{log_step.get('status', 'SKIP')}` | "
                "`[ ] PASS` `[ ] FAIL` 备注： |"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Collect status, inner/outer screenshots and klog via zctl.py for video-8 verification."
    )
    p.add_argument("--host", default=None, help="Phone LAN IP or IP:PORT (default: ZIZHAN_HOST or zctl auto-discover)")
    p.add_argument("--port", type=int, default=8089, help="HTTP port when --host has no :PORT (default: 8089)")
    p.add_argument("--token-file", default=None, help="Bearer token file path (or ZIZHAN_DBG_TOKEN / $ZIZHAN_SRC/work/.zizhan-dbg-token)")
    p.add_argument("--out-dir", default=None, help="Archive output directory (default: $ZIZHAN_SRC/logs/video8-collect/<ts>-<label>)")
    p.add_argument("--label", default="video-8", help="Collection label recorded in summary.md and manifest.json")
    p.add_argument("--timeout", type=float, default=10.0, help="Per-request timeout seconds passed to zctl.py (default: 10)")
    p.add_argument("--scale", type=int, choices=(1, 2, 4), default=2, help="Screenshot scale factor (default: 2)")
    p.add_argument("--format", choices=("png", "jpeg"), default="png", help="Screenshot format (default: png)")
    p.add_argument("--tail", type=int, default=65536, help="Tail bytes of ramoops console log to collect (default: 65536)")
    p.add_argument("--no-keepalive", action="store_true", help="Do not extend autoreset watchdog lease during collection")
    p.add_argument("--skip-inner", action="store_true", help="Explicitly skip inner-panel screenshot (marked SKIP)")
    p.add_argument("--skip-outer", action="store_true", help="Explicitly skip outer-panel screenshot (marked SKIP)")
    p.add_argument("--skip-log", action="store_true", help="Explicitly skip klog collection (marked SKIP)")
    p.add_argument("--zctl", default=None, help="Override path to zctl.py")
    p.add_argument("--dry-run", action="store_true", help="Offline rehearsal mode: make no network calls and emit SKIP template")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.tail <= 0:
        parser.error("--tail must be positive")

    src = Path(os.environ.get("ZIZHAN_SRC", str(DEFAULT_SRC)))
    zctl_path = Path(args.zctl).resolve() if args.zctl else DEFAULT_ZCTL
    if not zctl_path.is_file():
        raise SystemExit(f"zctl.py not found at {zctl_path}")

    started_dt = datetime.now(timezone.utc).astimezone()
    safe_label = sanitize_label(args.label)
    if args.out_dir:
        out_dir = Path(args.out_dir)
    else:
        ts_slug = started_dt.strftime("%Y%m%d-%H%M%S")
        out_dir = src / "logs/video8-collect" / f"{ts_slug}-{safe_label}"
    out_dir.mkdir(parents=True, exist_ok=True)

    secrets = load_known_secrets(args.token_file, src)
    common_cmd = build_common_zctl_cmd(args, zctl_path)
    step_timeout = max(args.timeout * 2.0, args.timeout + 1.0)
    child_env = dict(os.environ, ZIZHAN_SRC=str(src))

    ext = "png" if args.format == "png" else "jpg"
    plan = [
        {
            "id": "status",
            "skip": False,
            "artifact": "status.json",
            "subargs": ["status", "--json"],
        },
        {
            "id": "shot_inner",
            "skip": bool(args.skip_inner),
            "artifact": f"shot-inner.{ext}",
            "subargs": [
                "shot",
                "--panel",
                "inner",
                "--scale",
                str(args.scale),
                "--format",
                args.format,
                "-o",
                str(out_dir / f"shot-inner.{ext}"),
            ],
        },
        {
            "id": "shot_outer",
            "skip": bool(args.skip_outer),
            "artifact": f"shot-outer.{ext}",
            "subargs": [
                "shot",
                "--panel",
                "outer",
                "--scale",
                str(args.scale),
                "--format",
                args.format,
                "-o",
                str(out_dir / f"shot-outer.{ext}"),
            ],
        },
        {
            "id": "klog",
            "skip": bool(args.skip_log),
            "artifact": "klog.txt",
            "subargs": ["log", "--since", "-1", "--tail", str(args.tail)],
        },
    ]

    results: list[dict[str, object]] = []
    for idx, item in enumerate(plan):
        step_id = str(item["id"])
        art_name = str(item["artifact"])
        art_path = out_dir / art_name
        subargs = list(item["subargs"])  # type: ignore[arg-type]
        # Avoid redundant keepalive POSTs after the first step in a single batch.
        cmd_prefix = list(common_cmd)
        if idx > 0 and "--no-keepalive" not in cmd_prefix:
            cmd_prefix.append("--no-keepalive")
        full_cmd = cmd_prefix + subargs
        cmd_disp = format_cmd_display(full_cmd, src, secrets)

        if args.dry_run:
            results.append(
                {
                    "id": step_id,
                    "status": "SKIP",
                    "duration_ms": 0.0,
                    "artifact": None,
                    "bytes": 0,
                    "sha256": None,
                    "command": cmd_disp,
                    "detail": f"dry-run: planned `{cmd_disp}`",
                }
            )
            continue

        if item["skip"]:
            results.append(
                {
                    "id": step_id,
                    "status": "SKIP",
                    "duration_ms": 0.0,
                    "artifact": None,
                    "bytes": 0,
                    "sha256": None,
                    "command": cmd_disp,
                    "detail": "skipped by CLI flag",
                }
            )
            continue

        if art_path.exists():
            try:
                art_path.unlink()
            except OSError:
                pass

        outcome, rc, stdout_b, stderr_s, dt_ms = run_zctl_capture(full_cmd, step_timeout, child_env)
        clean_err = scrub_text(stderr_s, src, secrets)
        if outcome == "timeout":
            if art_path.exists():
                try:
                    art_path.unlink()
                except OSError:
                    pass
            results.append(
                {
                    "id": step_id,
                    "status": "FAIL",
                    "duration_ms": round(dt_ms, 2),
                    "artifact": None,
                    "bytes": 0,
                    "sha256": None,
                    "command": cmd_disp,
                    "returncode": rc,
                    "detail": f"timeout: {clean_err}",
                }
            )
            continue

        if outcome != "ok":
            if art_path.exists():
                try:
                    art_path.unlink()
                except OSError:
                    pass
            results.append(
                {
                    "id": step_id,
                    "status": "FAIL",
                    "duration_ms": round(dt_ms, 2),
                    "artifact": None,
                    "bytes": 0,
                    "sha256": None,
                    "command": cmd_disp,
                    "returncode": rc,
                    "detail": f"zctl error: {clean_err}",
                }
            )
            continue

        if step_id == "status":
            if not stdout_b.strip():
                results.append(
                    {
                        "id": step_id,
                        "status": "FAIL",
                        "duration_ms": round(dt_ms, 2),
                        "artifact": None,
                        "bytes": 0,
                        "sha256": None,
                        "command": cmd_disp,
                        "returncode": rc,
                        "detail": "empty status JSON output",
                    }
                )
                continue
            try:
                parsed = json.loads(stdout_b.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                results.append(
                    {
                        "id": step_id,
                        "status": "FAIL",
                        "duration_ms": round(dt_ms, 2),
                        "artifact": None,
                        "bytes": 0,
                        "sha256": None,
                        "command": cmd_disp,
                        "returncode": rc,
                        "detail": f"invalid status JSON: {exc}",
                    }
                )
                continue
            if not isinstance(parsed, dict) or ("uptime_ms" not in parsed and "inner_w" not in parsed):
                results.append(
                    {
                        "id": step_id,
                        "status": "FAIL",
                        "duration_ms": round(dt_ms, 2),
                        "artifact": None,
                        "bytes": 0,
                        "sha256": None,
                        "command": cmd_disp,
                        "returncode": rc,
                        "detail": "status JSON missing expected telemetry keys",
                    }
                )
                continue
            formatted_bytes = (json.dumps(parsed, indent=2, sort_keys=True) + "\n").encode("utf-8")
            art_path.write_bytes(formatted_bytes)
            up_s = int(parsed.get("uptime_ms", 0)) // 1000
            results.append(
                {
                    "id": step_id,
                    "status": "PASS",
                    "duration_ms": round(dt_ms, 2),
                    "artifact": art_name,
                    "bytes": len(formatted_bytes),
                    "sha256": sha256_bytes(formatted_bytes),
                    "command": cmd_disp,
                    "returncode": 0,
                    "parsed": parsed,
                    "detail": (
                        f"up={up_s}s lid={parsed.get('lid_closed')} "
                        f"outer_view={parsed.get('outer_active_view')} "
                        f"batt={parsed.get('batt_soc_pct')}% rem={parsed.get('autoreset_rem_s')}s"
                    ),
                }
            )
        elif step_id in ("shot_inner", "shot_outer"):
            ok_img, img_msg, w, h, digest = verify_image_file(art_path, args.format)
            size_b = art_path.stat().st_size if art_path.is_file() else 0
            if not ok_img:
                results.append(
                    {
                        "id": step_id,
                        "status": "FAIL",
                        "duration_ms": round(dt_ms, 2),
                        "artifact": art_name if size_b > 0 else None,
                        "bytes": size_b,
                        "sha256": digest or None,
                        "command": cmd_disp,
                        "returncode": rc,
                        "detail": f"invalid screenshot: {img_msg}",
                    }
                )
                continue
            results.append(
                {
                    "id": step_id,
                    "status": "PASS",
                    "duration_ms": round(dt_ms, 2),
                    "artifact": art_name,
                    "bytes": size_b,
                    "sha256": digest,
                    "width": w,
                    "height": h,
                    "command": cmd_disp,
                    "returncode": 0,
                    "detail": f"{w}x{h} {args.format.upper()} sha256={digest[:12]}",
                }
            )
        elif step_id == "klog":
            if len(stdout_b) == 0 or not stdout_b.strip():
                results.append(
                    {
                        "id": step_id,
                        "status": "FAIL",
                        "duration_ms": round(dt_ms, 2),
                        "artifact": None,
                        "bytes": 0,
                        "sha256": None,
                        "command": cmd_disp,
                        "returncode": rc,
                        "detail": "empty klog output (0 non-whitespace bytes)",
                    }
                )
                continue
            clean_log = scrub_text(stdout_b.decode("utf-8", errors="replace"), src, secrets).encode("utf-8")
            art_path.write_bytes(clean_log)
            digest = sha256_bytes(clean_log)
            kmeta = summarize_klog(clean_log.decode("utf-8", errors="replace"))
            results.append(
                {
                    "id": step_id,
                    "status": "PASS",
                    "duration_ms": round(dt_ms, 2),
                    "artifact": art_name,
                    "bytes": len(clean_log),
                    "sha256": digest,
                    "command": cmd_disp,
                    "returncode": 0,
                    "klog_summary": kmeta,
                    "detail": f"{kmeta['lines']} lines, panic_mentions={kmeta['panic_mentions']}, sha256={digest[:12]}",
                }
            )

    statuses = [str(r["status"]) for r in results]
    if args.dry_run:
        overall = "SKIP"
    elif "FAIL" in statuses:
        overall = "FAIL"
    elif all(st == "PASS" for st in statuses):
        overall = "PASS"
    else:
        overall = "SKIP"

    finished_dt = datetime.now(timezone.utc).astimezone()
    if args.host:
        endpoint = args.host if ":" in args.host else f"{args.host}:{args.port}"
    else:
        env_h = os.environ.get("ZIZHAN_HOST", "").strip()
        endpoint = (env_h if ":" in env_h else f"{env_h}:{args.port}") if env_h else f"<auto-discover>:{args.port}"

    manifest: dict[str, object] = {
        "schema": "zizhan-video8-collect-v1",
        "label": args.label,
        "mode": "dry-run" if args.dry_run else "live",
        "overall_status": overall,
        "started_at": started_dt.isoformat(timespec="seconds"),
        "finished_at": finished_dt.isoformat(timespec="seconds"),
        "endpoint": scrub_text(endpoint, src, secrets),
        "steps": results,
    }

    manifest_path = out_dir / "manifest.json"
    summary_path = out_dir / "summary.md"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary_path.write_text(render_summary_md(manifest), encoding="utf-8")

    counts = {k: statuses.count(k) for k in ("PASS", "FAIL", "SKIP")}
    print(
        f"VIDEO8_COLLECT: {overall} label={args.label} "
        f"(pass={counts['PASS']} fail={counts['FAIL']} skip={counts['SKIP']}) -> {out_dir}"
    )
    return 1 if overall == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
