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
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

WT = Path(__file__).resolve().parents[3]
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
MAX_TITLE_CHARS = 120
MAX_BODY_CHARS = 512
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


def build_notify_url(title: str, body: str, notif_id: str = "") -> str:
    """Build a safe zizhancompat://notify URL with UTF-8 percent-encoded query parameters."""
    t = sanitize_text(title, MAX_TITLE_CHARS)
    b = sanitize_text(body, MAX_BODY_CHARS)
    if not t and not b:
        raise ValueError("title and body cannot both be empty")
    params: dict[str, str] = {}
    if t:
        params["title"] = t
    if b:
        params["body"] = b
    if notif_id:
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", notif_id)[:64]
        if safe_id:
            params["id"] = safe_id
    return "zizhancompat://notify?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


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


def make_relay_server(
    bind_host: str,
    bind_port: int,
    *,
    relay_token: str,
    device_host: str,
    device_port: int,
    device_token: str,
) -> ThreadingHTTPServer:
    """Create a lightweight Bearer-authenticated HTTP relay server forwarding POST /notify to zizhan."""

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
            try:
                res = send_notification(
                    device_host,
                    device_port,
                    device_token,
                    str(payload.get("title", "")),
                    str(payload.get("body", "")),
                    notif_id=str(payload.get("id", "")),
                )
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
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

    p_serve = sub.add_parser("serve", help="Run loopback/LAN HTTP webhook relay forwarding POST /notify to zizhan")
    p_serve.add_argument("--bind", default="127.0.0.1")
    p_serve.add_argument("--listen-port", type=int, default=8095)
    p_serve.add_argument("--host", default="")
    p_serve.add_argument("--port", type=int, default=8089)
    p_serve.add_argument("--token-file", default="")

    args = ap.parse_args(argv)
    src = default_src_root()
    token = load_token(src, args.token_file)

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
