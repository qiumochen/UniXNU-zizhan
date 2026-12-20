#!/usr/bin/env python3
"""Compile and run zizhan DBG-01 C unit tests + live loopback HTTP + zctl.py E2E under ASan/UBSan."""
from pathlib import Path
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

REPO = Path(__file__).resolve().parents[3]
SRC_C = Path(__file__).with_suffix(".c")
ZCTL = REPO / "tools/zizhan/mac/zctl.py"


def find_cc() -> list[str]:
    for cand in ("clang", "gcc", "cc"):
        if shutil.which(cand):
            return [cand]
    raise RuntimeError("No C compiler found")


def verify_png_bytes(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "invalid PNG signature"
    pos = 8
    w = h = 0
    idat = bytearray()
    saw_iend = False
    while pos < len(data):
        length, ctype = struct.unpack_from(">I4s", data, pos)
        payload = data[pos + 8 : pos + 8 + length]
        crc_got = struct.unpack_from(">I", data, pos + 8 + length)[0]
        crc_exp = zlib.crc32(data[pos + 4 : pos + 8 + length]) & 0xFFFFFFFF
        assert crc_got == crc_exp, f"CRC mismatch on {ctype!r}"
        if ctype == b"IHDR":
            w, h = struct.unpack_from(">II", payload, 0)
        elif ctype == b"IDAT":
            idat.extend(payload)
        elif ctype == b"IEND":
            saw_iend = True
            break
        pos += 12 + length
    assert saw_iend and w > 0 and h > 0
    raw = zlib.decompress(bytes(idat))
    assert len(raw) == h * (1 + w * 4)
    return w, h


def main() -> None:
    cc = find_cc()
    with tempfile.TemporaryDirectory(prefix="zizhan-debugd-test-") as td:
        td_path = Path(td)
        bin_path = td_path / "zizhan-debugd-test"
        cmd = [
            *cc,
            "-std=c11",
            "-O1",
            "-g",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fsanitize=address,undefined",
            "-fno-omit-frame-pointer",
            str(SRC_C),
            "-lpthread",
            "-o",
            str(bin_path),
        ]
        subprocess.run(cmd, check=True, timeout=45)
        env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")

        # 1. Pure-C unit tests
        subprocess.run([str(bin_path), "--unit"], check=True, env=env, timeout=15)

        # 2. Emit valid 4K-signed MH_DYLIB for hot-UI reload test
        dylib_path = td_path / "candidate-ui.dylib"
        subprocess.run([str(bin_path), "--emit-dylib", str(dylib_path), "-"], check=True, env=env, timeout=15)

        # 3. Boot real C HTTP server on loopback and test auth + all zctl.py commands
        token = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
        tok_file = td_path / "dbg.token"
        tok_file.write_text(token + "\n")
        hot_dir = td_path / "hot-ui"

        srv = subprocess.Popen(
            [str(bin_path), "--serve", token, str(hot_dir)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            assert srv.stdout is not None
            port_line = srv.stdout.readline().strip()
            assert port_line.startswith("PORT="), f"Unexpected server output: {port_line!r}"
            port = int(port_line.split("=", 1)[1])

            # 3a. Unauthenticated and wrong-token /api/* requests MUST return 401
            for hdrs in ({}, {"Authorization": "Bearer wrongtoken0123456789abcdef"}):
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status", headers=hdrs)
                try:
                    urllib.request.urlopen(req, timeout=3)
                    raise AssertionError("Expected HTTP 401 for unauthenticated request")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 401, exc.code

            # 3a-web: Zero-body GET / (and /index.html, /favicon.ico) MUST succeed without token so
            # `zctl.py web` (#token= fragment) and browser page reloads work cleanly.
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3) as root_resp:
                assert root_resp.status == 200
                assert b"Zizhan Live Debug Console" in root_resp.read()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=3) as idx_resp:
                assert idx_resp.status == 200
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico", timeout=3) as fav_resp:
                assert fav_resp.status == 204

            def raw_http_status(payload: bytes, *, shutdown_wr: bool = False) -> int:
                with socket.create_connection(("127.0.0.1", port), timeout=3) as s:
                    s.sendall(payload)
                    if shutdown_wr:
                        s.shutdown(socket.SHUT_WR)
                    resp = s.recv(1024)
                first = resp.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
                return int(first.split()[1])

            # 3a-adv0: Unauthenticated GET / with non-zero 4 MiB Content-Length MUST be rejected (zero heap alloc)
            assert raw_http_status(
                b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 4194304\r\n\r\n"
            ) == 401
            assert raw_http_status(
                b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            ) == 401
            # 3a-adv1: Unauthenticated 4 MiB Content-Length MUST return 401 immediately without waiting for body
            assert raw_http_status(
                b"POST /api/reload-ui HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 4194304\r\n\r\n"
            ) == 401
            # 3a-adv2: Embedded NUL byte inside HTTP headers MUST be rejected with 400
            assert raw_http_status(
                b"GET /api/status HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Evil: a\x00Authorization: Bearer "
                + token.encode("ascii")
                + b"\r\n\r\n"
            ) == 400
            # 3a-adv3: Oversize URI (>1024 B) MUST return 414 instead of silently truncating query params
            assert raw_http_status(
                b"GET /api/status?pad=" + (b"A" * 1100) + b"&token=" + token.encode("ascii") + b" HTTP/1.1\r\n\r\n"
            ) == 414
            # Task51-2: malformed first line without CRLF (half-closed) MUST return 400 bad_http_header cleanly.
            assert raw_http_status(
                b"GET /api/status HTTP/1.1\nHost: x\n\n",
                shutdown_wr=True,
            ) == 400
            # 3a-adv4: Negative ms parameter MUST clamp safely and return 200
            neg_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/input?op=tap&x=10&y=20&ms=-5",
                data=b"",
                headers={"Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urllib.request.urlopen(neg_req, timeout=3) as neg_resp:
                assert neg_resp.status == 200

            zctl_env = dict(os.environ, ZIZHAN_SRC=str(td_path))

            def run_zctl(*zargs: str) -> str:
                res = subprocess.run(
                    [
                        sys.executable,
                        str(ZCTL),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--token-file",
                        str(tok_file),
                        *zargs,
                    ],
                    check=True,
                    text=True,
                    capture_output=True,
                    env=zctl_env,
                    timeout=10,
                )
                return res.stdout

            # 3b. Status, keepalive, fold, touch, key, open, sample, log, pmsg
            st = json.loads(run_zctl("status", "--json"))
            assert st["batt_soc_pct"] == 84 and st["inner_w"] == 2160

            ka_out = run_zctl("keepalive", "600")
            assert "600s remaining" in ka_out

            shot_inner = td_path / "inner.png"
            run_zctl("shot", "--panel", "inner", "--scale", "2", "--format", "png", "-o", str(shot_inner))
            assert verify_png_bytes(shot_inner.read_bytes()) == (40, 30)

            # UAT-39: Verify screenshot timing telemetry headers, `shot --json`, and host-side fast PNG encoding
            shot_json_path = td_path / "inner-json.png"
            shot_tel = json.loads(
                run_zctl("shot", "--panel", "inner", "--scale", "2", "--format", "png", "--json", "-o", str(shot_json_path))
            )
            assert shot_tel["ok"] is True and shot_tel["host_encoded"] is False, shot_tel
            assert shot_tel["width"] == 40 and shot_tel["height"] == 30, shot_tel
            assert shot_tel["png_bytes"] == shot_json_path.stat().st_size > 0, shot_tel
            assert shot_tel["capture_ms"] >= 0.0 and shot_tel["read_ms"] >= 0.0 and shot_tel["encode_ms"] >= 0.0, shot_tel
            assert shot_tel["device_capture_ms"] is not None and shot_tel["device_capture_ms"] >= 0.0, shot_tel
            assert shot_tel["throughput_mb_s"] >= 0.0, shot_tel

            shot_host_path = td_path / "inner-host.png"
            host_tel = json.loads(
                run_zctl(
                    "shot",
                    "--panel",
                    "inner",
                    "--scale",
                    "2",
                    "--format",
                    "png",
                    "--host-encode",
                    "--json",
                    "-o",
                    str(shot_host_path),
                )
            )
            assert host_tel["ok"] is True and host_tel["host_encoded"] is True, host_tel
            assert host_tel["png_bytes"] == shot_host_path.stat().st_size > 0, host_tel
            assert host_tel["encode_ms"] >= 0.0 and host_tel["read_ms"] >= 0.0, host_tel
            assert verify_png_bytes(shot_host_path.read_bytes()) == (40, 30)
            # Pixel-exact round-trip parity between C stored-PNG and host zlib-PNG
            def _decode_png_raw(blob: bytes) -> bytes:
                pos = 8
                idat = bytearray()
                while pos < len(blob):
                    ln, ct = struct.unpack_from(">I4s", blob, pos)
                    if ct == b"IDAT":
                        idat.extend(blob[pos + 8 : pos + 8 + ln])
                    elif ct == b"IEND":
                        break
                    pos += 12 + ln
                return zlib.decompress(bytes(idat))

            assert _decode_png_raw(shot_host_path.read_bytes()) == _decode_png_raw(shot_json_path.read_bytes())

            run_zctl("fold", "closed")
            shot_outer = td_path / "outer.png"
            run_zctl("shot", "--panel", "auto", "--scale", "2", "--format", "png", "-o", str(shot_outer))
            assert verify_png_bytes(shot_outer.read_bytes()) == (32, 48)

            run_zctl("tap", "200", "300")
            run_zctl("tap", "32768", "60000", "--panel", "norm")
            run_zctl("swipe", "540", "2100", "540", "1500", "--panel", "outer")
            run_zctl("key", "home")
            run_zctl("open", "bundle:com.zizhan.installer")
            run_zctl("sample", "SpringBoard", "2")

            klog_txt = run_zctl("log")
            assert "BOOT_CONSOLE_LINE_1" in klog_txt
            assert "MOCK_TOUCH_OK" in klog_txt
            assert "MOCK_TOUCH_OK p=3 x0=32768 y0=60000 x1=32768 y1=60000" in klog_txt, klog_txt
            assert "MOCK_OPEN:bundle:com.zizhan.installer" in klog_txt
            assert "ZIZHAN_SAMPLE proc=SpringBoard" in klog_txt

            # Phase 60: /api/sysctl supports 1500B+ kern.zizhan_bootargs without ENOMEM or 512B truncation
            long_ba = run_zctl("sysctl", "kern.zizhan_bootargs")
            assert "B" * 1500 in long_ba, f"expected 1500B kern.zizhan_bootargs, got len={len(long_ba)}"

            pmsg_txt = run_zctl("log", "--pmsg")
            assert "PONG DIAGNOSTIC v92" in pmsg_txt

            # 3c. Sysctl diagnostic read/write allowed, unattended speaker/haptics writes refused (HTTP 403)
            assert "kern.zizhan_cam_ctrl: 2" in run_zctl("sysctl", "kern.zizhan_cam_ctrl", "2")
            for blocked_args in (
                ("sysctl", "kern.zizhan_audio_attended", "1"),
                ("sysctl", "kern.zizhan_cam_ctrl", "0x101"),
                ("sysctl", "kern.zizhan_cam_ctrl", "0x200"),
            ):
                bad_sysctl = subprocess.run(
                    [
                        sys.executable,
                        str(ZCTL),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--token-file",
                        str(tok_file),
                        *blocked_args,
                    ],
                    text=True,
                    capture_output=True,
                    env=zctl_env,
                    timeout=10,
                )
                assert bad_sysctl.returncode != 0 and "HTTP 403" in bad_sysctl.stderr, bad_sysctl.stderr
            assert not (td_path / "work/.zizhan-dbg-host").exists(), "loopback must not pollute .zizhan-dbg-host"

            # 3d. Hot-UI invalid upload rejected (400), valid 4K dylib staged -> 120ms watchdog reverts unconfirmed trial!
            bad_file = td_path / "garbage.dylib"
            bad_file.write_bytes(b"not-a-mach-o" * 20)
            bad_rl = subprocess.run(
                [
                    sys.executable,
                    str(ZCTL),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--token-file",
                    str(tok_file),
                    "reload-ui",
                    str(bad_file),
                    "--no-wait",
                ],
                text=True,
                capture_output=True,
                env=zctl_env,
                timeout=10,
            )
            assert bad_rl.returncode != 0 and "HTTP 400" in bad_rl.stderr

            rl_out = run_zctl("reload-ui", str(dylib_path), "--no-wait")
            assert "state=trial" in rl_out
            assert (hot_dir / "libpong-ui18.dylib").is_file()
            time.sleep(0.22)  # let 120ms host-mode watchdog auto-revert unconfirmed trial
            st_after = json.loads(run_zctl("status", "--json"))
            assert st_after["hot_ui_state"] == 0, st_after

            # 3e. Web console HTML served with valid token
            _, _, html = urllib.request.urlopen(
                urllib.request.Request(
                    f"http://127.0.0.1:{port}/?token={token}",
                ),
                timeout=5,
            ).getcode(), {}, b""
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/?token={token}", timeout=5) as wresp:
                assert b"Zizhan Live Debug Console" in wresp.read()

            # 3e-2. DU-399: Abrupt peer RST mid-response (SO_NOSIGPIPE), oversized header, unknown path
            for _ in range(3):
                rsock = socket.create_connection(("127.0.0.1", port), timeout=3)
                rsock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                rsock.sendall(f"GET /api/screenshot?panel=inner&scale=1 HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {token}\r\n\r\n".encode())
                rsock.close()
            # Oversized header & invalid path must not crash debugd
            with socket.create_connection(("127.0.0.1", port), timeout=3) as s_big:
                s_big.sendall(f"GET /api/nonexistent_du399 HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {token}\r\nX-Pad: {'A' * 2048}\r\n\r\n".encode())
                resp_big = s_big.recv(512)
                assert b"HTTP/1.1 404" in resp_big or b"HTTP/1.1 400" in resp_big, resp_big
            # Server must still be alive and responsive after abrupt disconnects
            st_alive = json.loads(run_zctl("status", "--json"))
            assert st_alive["batt_soc_pct"] == 84

            # DU-451: /api/screenshot accepts legacy stride= alias for scale=
            req_st = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/screenshot?panel=inner&stride=4&format=png",
                headers={"Authorization": f"Bearer {token}"},
            )
            with urllib.request.urlopen(req_st, timeout=5) as sresp:
                assert verify_png_bytes(sresp.read()) == (20, 15)

            # DU-474: /api/open strips optional "url:" prefix before URI scheme
            req_op = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/open?target=url%3Azizhancompat%3A%2F%2Fgfxprobe",
                data=b"",
                headers={"Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urllib.request.urlopen(req_op, timeout=5) as oresp:
                oj = json.loads(oresp.read().decode("utf-8"))
                assert oj["ok"] is True and oj["dispatched"] == "zizhancompat://gfxprobe", oj

            # DU-500: /api/open rejects control characters / CRLF injection with HTTP 400
            req_bad = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/open?target=zizhancompat%3A%2F%2Fbad%0d%0ax",
                data=b"",
                headers={"Authorization": f"Bearer {token}"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req_bad, timeout=5)
                raise AssertionError("Expected HTTP 400 for CRLF /api/open target")
            except urllib.error.HTTPError as e:
                assert e.code == 400, e.code
                bj = json.loads(e.read().decode("utf-8"))
                assert bj.get("error") == "invalid_target", bj

            # Phase 82: Duplicate Content-Length MUST be rejected with HTTP 400
            assert raw_http_status(
                b"POST /api/status HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer "
                + token.encode("ascii")
                + b"\r\nContent-Length: 0\r\nContent-Length: 0\r\n\r\n"
            ) == 400
            # Phase 82: /api/keepalive?exact=4294967296 (2^32) MUST NOT truncate to 0
            ka_exact = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/keepalive?seconds=60&exact=4294967296",
                data=b"",
                headers={"Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urllib.request.urlopen(ka_exact, timeout=5) as kresp:
                kj = json.loads(kresp.read().decode("utf-8"))
                assert kj["ok"] is True and kj["autoreset_rem_s"] == 60, kj

            # Phase 86: /api/input?op=accel valid 25-deg tilt, auto reset, and out-of-range 400
            acc_on = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/input?op=accel&x=0&y=4145&z=8888",
                data=b"",
                headers={"Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urllib.request.urlopen(acc_on, timeout=5) as aresp:
                aj = json.loads(aresp.read().decode("utf-8"))
                assert aj["ok"] is True and aj["op_result"] == 1, aj
            acc_off = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/input?op=accel&state=auto",
                data=b"",
                headers={"Authorization": f"Bearer {token}"},
                method="POST",
            )
            with urllib.request.urlopen(acc_off, timeout=5) as aresp:
                aj = json.loads(aresp.read().decode("utf-8"))
                assert aj["ok"] is True and aj["op_result"] == 0, aj
            acc_bad = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/input?op=accel&x=99999&y=0&z=0",
                data=b"",
                headers={"Authorization": f"Bearer {token}"},
                method="POST",
            )
            try:
                urllib.request.urlopen(acc_bad, timeout=5)
                raise AssertionError("Expected HTTP 400 for out-of-range /api/input?op=accel")
            except urllib.error.HTTPError as e:
                assert e.code == 400, e.code
                bj = json.loads(e.read().decode("utf-8"))
                assert bj.get("error") == "invalid_accel_range", bj

            # 3f. Clean remote reboot shuts down server cleanly
            rb_out = run_zctl("reboot", "android")
            assert "android" in rb_out

            rc = srv.wait(timeout=5)
            assert rc == 0, f"Server exited with {rc}: {srv.stderr.read() if srv.stderr else ''}"
        finally:
            if srv.poll() is None:
                srv.kill()
                srv.wait(timeout=3)
    print("zizhan-debugd host E2E suite: PASS")


if __name__ == "__main__":
    main()
