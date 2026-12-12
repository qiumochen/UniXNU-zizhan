#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-658 (Experiment E3): Zero-account-risk local notification relay (host -> zizhan native banner).

Dispatches arbitrary UTF-8 title/body notifications from the host (or local webhook callers)
to zizhan's native iPadOS 18 UNUserNotificationCenter banner via ZizhanCompatSuite's
`zizhancompat://notify?title=...&body=...&id=...` URL route over the authenticated :8089 bridge.

Zero Apple IDs, zero activation certificates, and 100% silent (`content.sound = nil`).
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

WT = Path(__file__).resolve().parents[3]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
MAX_TITLE_CHARS = 120
MAX_BODY_CHARS = 512
# Matches `char target[224]` in userland/zizhan-debugd18.h `/api/open?target=...`.
MAX_DEBUGD_TARGET_BYTES = 223
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def default_src_root() -> Path:
    return Path(os.environ.get("ZIZHAN_SRC", str(Path.home() / "zizhan")))


def load_token(src: Path, token_file: str = "") -> str:
    tf = Path(token_file) if token_file else (src / "work/.zizhan-dbg-token")
    if tf.is_file():
        return tf.read_text(encoding="utf-8").strip()
    return ""


def sanitize_text(text: str, limit: int) -> str:
    cleaned = _CTRL_RE.sub("", str(text)).replace("\r", " ").replace("\n", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def _truncate_encoded_utf8(text: str, max_encoded_bytes: int) -> str:
    """Truncate text on whole Unicode codepoint boundaries so percent-encoded length <= max_encoded_bytes."""
    if max_encoded_bytes <= 0 or not text:
        return ""
    out: list[str] = []
    used = 0
    for ch in text:
        enc = urllib.parse.quote(ch, safe="")
        if used + len(enc) > max_encoded_bytes:
            break
        out.append(ch)
        used += len(enc)
    return "".join(out)


def build_notify_url(
    title: str,
    body: str,
    notif_id: str = "",
    *,
    max_target_bytes: int = MAX_DEBUGD_TARGET_BYTES,
) -> str:
    """Build a safe zizhancompat://notify URL guaranteed <= max_target_bytes (no mid-percent truncation)."""
    t = sanitize_text(title, MAX_TITLE_CHARS)
    b = sanitize_text(body, MAX_BODY_CHARS)
    if not t and not b:
        raise ValueError("title and body cannot both be empty")
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", notif_id)[:32] if notif_id else ""

    def _render(tv: str, bv: str, iv: str) -> str:
        params: dict[str, str] = {}
        if tv:
            params["title"] = tv
        if bv:
            params["body"] = bv
        if iv:
            params["id"] = iv
        return "zizhancompat://notify?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)

    url = _render(t, b, safe_id)
    if len(url) <= max_target_bytes:
        return url

    # Reserve overhead for prefix + keys + id, then split remaining encoded budget between title & body.
    id_part = f"&id={safe_id}" if safe_id else ""
    overhead = len("zizhancompat://notify?") + len(id_part)
    if t and b:
        overhead += len("title=&body=")
        avail = max(0, max_target_bytes - overhead)
        t_budget = min(len(urllib.parse.quote(t, safe="")), max(18, avail // 3))
        t = _truncate_encoded_utf8(t, t_budget)
        b_budget = max(0, avail - len(urllib.parse.quote(t, safe="")))
        b = _truncate_encoded_utf8(b, b_budget)
    elif t:
        overhead += len("title=")
        t = _truncate_encoded_utf8(t, max(0, max_target_bytes - overhead))
    else:
        overhead += len("body=")
        b = _truncate_encoded_utf8(b, max(0, max_target_bytes - overhead))
    return _render(t, b, safe_id)


def send_notification(
    host: str,
    port: int,
    token: str,
    title: str,
    body: str,
    notif_id: str = "",
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Forward a notification to zizhan :8089 /api/open?target=zizhancompat://notify?..."""
    target_url = build_notify_url(title, body, notif_id=notif_id)
    api_path = "/api/open?" + urllib.parse.urlencode({"target": target_url})
    req = urllib.request.Request(
        f"http://{host}:{port}{api_path}",
        headers={"Authorization": f"Bearer {token}", "Connection": "close"},
        method="POST",
    )
    try:
        with OPENER.open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return {"ok": resp.status == 200, "http": resp.status, "target_url": target_url, "response": raw}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return {"ok": False, "http": exc.code, "target_url": target_url, "response": raw}
    except OSError as exc:
        return {"ok": False, "http": 0, "target_url": target_url, "error": str(exc)}


class NotificationDeduplicator:
    """Thread-safe bounded time-window deduplicator preventing local notification storms."""

    def __init__(self, window_s: float = 0.0, max_entries: int = 256) -> None:
        self._window_s = max(0.0, float(window_s))
        self._max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}

    def allow(self, key: str, now: float | None = None) -> bool:
        if self._window_s <= 0.0:
            return True
        ts = time.monotonic() if now is None else float(now)
        with self._lock:
            expired = [k for k, t in self._seen.items() if ts - t >= self._window_s]
            for k in expired:
                del self._seen[k]
            prev = self._seen.get(key)
            if prev is not None and (ts - prev) < self._window_s:
                return False
            if len(self._seen) >= self._max_entries:
                oldest = min(self._seen, key=self._seen.get)
                del self._seen[oldest]
            self._seen[key] = ts
            return True


def check_device_ready(host: str, port: int, token: str, timeout_s: float = 5.0) -> dict[str, Any]:
    """Read-only check of zizhan :8089 /api/status without triggering any banner."""
    req = urllib.request.Request(
        f"http://{host}:{port}/api/status",
        headers={"Authorization": f"Bearer {token}", "Connection": "close"},
        method="GET",
    )
    try:
        with OPENER.open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            obj = json.loads(raw) if raw.strip().startswith("{") else {}
            return {
                "ok": resp.status == 200 and obj.get("uptime_ms") is not None,
                "http": resp.status,
                "uptime_ms": obj.get("uptime_ms"),
                "batt_soc_pct": obj.get("batt_soc_pct"),
            }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "http": exc.code, "error": f"http_{exc.code}"}
    except OSError as exc:
        return {"ok": False, "http": 0, "error": str(exc)}


def make_relay_server(
    bind_host: str,
    bind_port: int,
    *,
    relay_token: str,
    device_host: str,
    device_port: int,
    device_token: str,
    dedupe_s: float = 0.0,
) -> ThreadingHTTPServer:
    """Create a lightweight Bearer-authenticated HTTP relay server forwarding POST /notify to zizhan."""
    deduper = NotificationDeduplicator(window_s=dedupe_s)

    class RelayHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            blob = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

        def _authorized(self) -> bool:
            if not relay_token:
                return False
            return self.headers.get("Authorization") == f"Bearer {relay_token}"

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"ok": True, "schema": "zizhan-notify-relay-v1", "silent": True})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:
            if not self._authorized():
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            if self.path != "/notify":
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            try:
                clen = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"ok": False, "error": "bad_content_length"})
                return
            if clen <= 0 or clen > 8192:
                self._send_json(400, {"ok": False, "error": "invalid_payload_size"})
                return
            try:
                payload = json.loads(self.rfile.read(clen).decode("utf-8"))
            except Exception:
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            if not isinstance(payload, dict):
                self._send_json(400, {"ok": False, "error": "json_object_required"})
                return
            title_s = str(payload.get("title", ""))
            body_s = str(payload.get("body", ""))
            id_s = str(payload.get("id", ""))
            try:
                target_url = build_notify_url(title_s, body_s, notif_id=id_s)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            if not deduper.allow(target_url):
                self._send_json(200, {"ok": True, "deduplicated": True, "target_url": target_url})
                return
            res = send_notification(device_host, device_port, device_token, title_s, body_s, notif_id=id_s)
            self._send_json(200 if res["ok"] else 502, res)

    return ThreadingHTTPServer((bind_host, bind_port), RelayHandler)


def _discover_host(src: Path) -> str:
    spec = importlib.util.spec_from_file_location("zctl_notify", WT / "tools/zizhan/mac/zctl.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.discover_host(src, require_live=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="sub", required=True)

    p_send = sub.add_parser("send", help="Send a single silent banner notification to zizhan")
    p_send.add_argument("--host", default="")
    p_send.add_argument("--port", type=int, default=8089)
    p_send.add_argument("--token-file", default="")
    p_send.add_argument("--title", required=True)
    p_send.add_argument("--body", required=True)
    p_send.add_argument("--id", default="")
    p_send.add_argument("--dry-run", action="store_true")

    p_check = sub.add_parser("check-ready", help="Check zizhan :8089 status and auth without posting any banner")
    p_check.add_argument("--host", default="")
    p_check.add_argument("--port", type=int, default=8089)
    p_check.add_argument("--token-file", default="")

    p_serve = sub.add_parser("serve", help="Run loopback/LAN HTTP webhook relay forwarding POST /notify to zizhan")
    p_serve.add_argument("--bind", default="127.0.0.1")
    p_serve.add_argument("--listen-port", type=int, default=8095)
    p_serve.add_argument("--host", default="")
    p_serve.add_argument("--port", type=int, default=8089)
    p_serve.add_argument("--token-file", default="")
    p_serve.add_argument("--dedupe-s", type=float, default=5.0)

    args = ap.parse_args(argv)
    src = default_src_root()
    token = load_token(src, args.token_file)

    if args.sub == "check-ready":
        host = args.host or _discover_host(src)
        res = check_device_ready(host, args.port, token)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 1

    if args.sub == "send":
        url = build_notify_url(args.title, args.body, notif_id=args.id)
        if args.dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "target_url": url}, ensure_ascii=False))
            return 0
        host = args.host or _discover_host(src)
        res = send_notification(host, args.port, token, args.title, args.body, notif_id=args.id)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 1

    if not token:
        print("ERROR: missing bearer token for relay server", file=sys.stderr)
        return 2
    host = args.host or _discover_host(src)
    srv = make_relay_server(
        args.bind,
        args.listen_port,
        relay_token=token,
        device_host=host,
        device_port=args.port,
        device_token=token,
        dedupe_s=args.dedupe_s,
    )
    print(json.dumps({"ok": True, "listening": f"{args.bind}:{srv.server_address[1]}"}), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
