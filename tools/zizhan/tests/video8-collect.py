#!/usr/bin/env python3
"""Host self-tests for `tools/zizhan/mac/video8-collect.py` (no phone required).

Exercises via real `zctl.py` + local loopback mock HTTP server and `--dry-run`:
  1. `--dry-run` offline rehearsal (all steps `SKIP`, `HUMAN_CHECKLIST.md` sections rendered, 0 network calls).
  2. Happy path (`status` + `shot --panel inner` + `shot --panel outer` + `log` all `PASS`, token redacted).
  3. Partial failure + 0-byte/corrupt screenshot rejection (`shot_inner` 0 B -> `FAIL`, `shot_outer` HTTP 503 -> `FAIL`,
     while `status` and `klog` still run to completion as `PASS`, overall `FAIL` rc=1).
  4. Timeout + empty klog rejection (`shot_inner` hangs past `--timeout`, `klog` returns 0 B -> both `FAIL`,
     while `status` and `shot_outer` complete as `PASS`, overall `FAIL` rc=1).
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zlib

REPO = Path(__file__).resolve().parents[3]
COLLECT = REPO / "tools/zizhan/mac/video8-collect.py"


def make_png(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    def chunk(ctype: bytes, payload: bytes) -> bytes:
        body = ctype + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\x00" + bytes(rgba) * width
    raw = row * height
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class MockDebugServer:
    def __init__(self, token: str) -> None:
        self.token = token
        self.mode = "happy"
        self.requests: list[str] = []
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _check_auth(self) -> bool:
                got = self.headers.get("Authorization", "")
                if got != f"Bearer {parent.token}":
                    self.send_response(401)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"unauthorized")
                    return False
                return True

            def _record(self) -> tuple[str, dict[str, str]]:
                parsed = urllib.parse.urlsplit(self.path)
                with parent._lock:
                    parent.requests.append(f"{self.command} {self.path}")
                qs = dict(urllib.parse.parse_qsl(parsed.query))
                return parsed.path, qs

            def do_POST(self) -> None:
                if not self._check_auth():
                    return
                path, _ = self._record()
                length = int(self.headers.get("Content-Length", "0"))
                if length > 0:
                    _ = self.rfile.read(length)
                if path == "/api/keepalive":
                    body = json.dumps({"autoreset_rem_s": 540, "autoreset_pings": 2}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:
                if not self._check_auth():
                    return
                path, qs = self._record()
                mode = parent.mode

                if path == "/api/status":
                    st = {
                        "uptime_ms": 92000,
                        "klog_total_bytes": 256,
                        "pmsg_bytes": 64,
                        "autoreset_rem_s": 540,
                        "autoreset_pings": 2,
                        "batt_soc_pct": 81,
                        "batt_mv": 4320,
                        "batt_ma": -219,
                        "batt_charging": 0,
                        "lid_closed": 1,
                        "hall_override": -1,
                        "outer_active_view": 1,
                        "outer_w": 1080,
                        "outer_h": 2520,
                        "inner_display_pwr": 0,
                        "zc_flipped_tag": 412,
                        "inner_w": 2160,
                        "inner_h": 1916,
                        "cpu_thermal_lvl": 0,
                        "gpu_thermal_lvl": 0,
                        "user_present": 1,
                        "hot_ui_state": 0,
                        "hot_ui_sb_execs": 1,
                        "hot_ui_rollbacks": 0,
                    }
                    body = json.dumps(st).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/api/screenshot":
                    panel = qs.get("panel", "auto")
                    if mode == "partial_fail":
                        if panel == "inner":
                            # 200 OK but empty 0-byte screenshot -> collector MUST mark FAIL!
                            self.send_response(200)
                            self.send_header("Content-Type", "image/png")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        if panel == "outer":
                            self.send_response(503)
                            self.send_header("Content-Type", "text/plain")
                            self.end_headers()
                            self.wfile.write(b"outer framebuffer busy")
                            return
                    if mode == "timeout_and_empty_log" and panel == "inner":
                        time.sleep(1.1)
                        return

                    if panel == "outer":
                        png = make_png(24, 48, (20, 40, 90, 255))
                        p_id, w, h, sw, sh = "2", "24", "48", "1080", "2520"
                    else:
                        png = make_png(40, 30, (30, 120, 60, 255))
                        p_id, w, h, sw, sh = "1", "40", "30", "2160", "1916"
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(png)))
                    self.send_header("X-Zizhan-Panel", p_id)
                    self.send_header("X-Zizhan-Width", w)
                    self.send_header("X-Zizhan-Height", h)
                    self.send_header("X-Zizhan-Src-Width", sw)
                    self.send_header("X-Zizhan-Src-Height", sh)
                    self.send_header("X-Zizhan-Seq", "17")
                    self.end_headers()
                    self.wfile.write(png)
                    return

                if path == "/api/klog":
                    if mode == "timeout_and_empty_log":
                        self.send_response(200)
                        self.send_header("Content-Type", "text/plain")
                        self.send_header("X-Zizhan-Next-Seq", "0")
                        self.send_header("X-Zizhan-Total-Seq", "0")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    log_bytes = (
                        b"ZIZHAN_OUTER_POWER: PASS target=on reason=fold-close rc=0 dbv=0x133\n"
                        b"ZIZHAN_SLEEP_BATT: cycle=1/1 deep_sleep_ma=219 deep_sleep_mw=952\n"
                        b"ZIZHAN_HAPTICS: PASS n=1\n"
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("X-Zizhan-Next-Seq", "256")
                    self.send_header("X-Zizhan-Total-Seq", "256")
                    self.send_header("Content-Length", str(len(log_bytes)))
                    self.end_headers()
                    self.wfile.write(log_bytes)
                    return

                self.send_response(404)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "MockDebugServer":
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)


def run_collect(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(COLLECT), *args],
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
        check=False,
    )


def main() -> None:
    token = "deadbeefcafe0123456789abcdef0123456789abcdef0123456789abcdef0123"
    with tempfile.TemporaryDirectory(prefix="video8-collect-test-") as td:
        td_path = Path(td)
        src_dir = td_path / "src"
        src_dir.mkdir()
        tok_file = td_path / "dbg.token"
        tok_file.write_text(token + "\n", encoding="utf-8")
        base_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("ZIZHAN_HOST", "ZIZHAN_DBG_TOKEN")
        }
        base_env["ZIZHAN_SRC"] = str(src_dir)

        # 1. --dry-run offline rehearsal
        dry_dir = td_path / "out-dry"
        res_dry = run_collect(["--dry-run", "--out-dir", str(dry_dir), "--label", "dry-rehearsal"], base_env)
        assert res_dry.returncode == 0, res_dry.stderr
        assert "VIDEO8_COLLECT: SKIP" in res_dry.stdout, res_dry.stdout
        dry_manifest = json.loads((dry_dir / "manifest.json").read_text(encoding="utf-8"))
        assert dry_manifest["overall_status"] == "SKIP"
        assert [s["status"] for s in dry_manifest["steps"]] == ["SKIP", "SKIP", "SKIP", "SKIP"]
        dry_summary = (dry_dir / "summary.md").read_text(encoding="utf-8")
        for needle in ("OUTER-04", "OUTER-05", "CAM-04", "HUMAN_CHECKLIST.md"):
            assert needle in dry_summary, f"missing {needle} in dry summary"

        with MockDebugServer(token) as srv:
            # 2. Normal happy path
            ok_dir = td_path / "out-ok"
            res_ok = run_collect(
                [
                    "--host",
                    f"127.0.0.1:{srv.port}",
                    "--token-file",
                    str(tok_file),
                    "--out-dir",
                    str(ok_dir),
                    "--label",
                    "round-ok",
                ],
                base_env,
            )
            assert res_ok.returncode == 0, f"stdout={res_ok.stdout}\nstderr={res_ok.stderr}"
            assert "VIDEO8_COLLECT: PASS" in res_ok.stdout
            ok_manifest = json.loads((ok_dir / "manifest.json").read_text(encoding="utf-8"))
            assert ok_manifest["overall_status"] == "PASS"
            assert [s["status"] for s in ok_manifest["steps"]] == ["PASS", "PASS", "PASS", "PASS"]
            assert (ok_dir / "status.json").is_file()
            assert (ok_dir / "shot-inner.png").stat().st_size > 60
            assert (ok_dir / "shot-outer.png").stat().st_size > 60
            assert "deep_sleep_mw=952" in (ok_dir / "klog.txt").read_text(encoding="utf-8")
            ok_summary = (ok_dir / "summary.md").read_text(encoding="utf-8")
            assert token not in ok_summary and token not in json.dumps(ok_manifest)
            assert "closed(1)" in ok_summary and "clock(1)" in ok_summary

            # 3. Partial failure + 0-byte screenshot rejection (must continue to klog!)
            srv.mode = "partial_fail"
            pf_dir = td_path / "out-partial"
            res_pf = run_collect(
                [
                    "--host",
                    f"127.0.0.1:{srv.port}",
                    "--token-file",
                    str(tok_file),
                    "--out-dir",
                    str(pf_dir),
                    "--label",
                    "round-partial",
                ],
                base_env,
            )
            assert res_pf.returncode == 1, res_pf.stdout
            assert "VIDEO8_COLLECT: FAIL" in res_pf.stdout
            pf_manifest = json.loads((pf_dir / "manifest.json").read_text(encoding="utf-8"))
            pf_by_id = {s["id"]: s for s in pf_manifest["steps"]}
            assert pf_manifest["overall_status"] == "FAIL"
            assert pf_by_id["status"]["status"] == "PASS"
            assert pf_by_id["shot_inner"]["status"] == "FAIL"
            assert "empty screenshot" in pf_by_id["shot_inner"]["detail"]
            assert pf_by_id["shot_outer"]["status"] == "FAIL"
            assert "503" in pf_by_id["shot_outer"]["detail"]
            assert pf_by_id["klog"]["status"] == "PASS", "klog must still execute after screenshot failures"

            # 4. Timeout on inner screenshot + 0-byte klog rejection (must not mark PASS or hang)
            srv.mode = "timeout_and_empty_log"
            to_dir = td_path / "out-timeout"
            t0 = time.monotonic()
            res_to = run_collect(
                [
                    "--host",
                    f"127.0.0.1:{srv.port}",
                    "--token-file",
                    str(tok_file),
                    "--timeout",
                    "0.35",
                    "--out-dir",
                    str(to_dir),
                    "--label",
                    "round-timeout",
                ],
                base_env,
            )
            elapsed = time.monotonic() - t0
            assert elapsed < 8.0, f"timeout path hung too long: {elapsed:.2f}s"
            assert res_to.returncode == 1, res_to.stdout
            to_manifest = json.loads((to_dir / "manifest.json").read_text(encoding="utf-8"))
            to_by_id = {s["id"]: s for s in to_manifest["steps"]}
            assert to_manifest["overall_status"] == "FAIL"
            assert to_by_id["status"]["status"] == "PASS"
            assert to_by_id["shot_inner"]["status"] == "FAIL"
            assert "timeout" in to_by_id["shot_inner"]["detail"].lower()
            assert to_by_id["shot_outer"]["status"] == "PASS"
            assert to_by_id["klog"]["status"] == "FAIL"
            assert "empty klog" in to_by_id["klog"]["detail"]

    print("video8-collect host test suite: PASS")


if __name__ == "__main__":
    main()
