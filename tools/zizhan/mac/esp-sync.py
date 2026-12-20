#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-10: Safe host-to-device incremental sync for /data/hackios/esp.img (Pinned Extent Invariant).

Synchronizes a verified 4K-aligned FAT32 esp.img (or staged EFI/UniXNU tree) to the phone's
`/data/hackios/esp.img` over wired/wireless ADB without touching the GPT table, boot_a, boot_b,
recovery_b, or dual rootfs images (`root.img` / `root-64g.img`).

Key safety invariants:
  1. Default `--mode dry-run` performs full local FAT32/manifest/unattended-silence validation
     and optional read-only probing with ZERO device writes.
  2. Refuses any image containing `attended=true`, `zizhan_audio_attended=1`, `pong_autoreset=0`,
     or missing silent dry flags unless BOTH `--allow-attended` AND `ZIZHAN_USER_PRESENT=yes`.
  3. Pinned Extent Invariant: when `/data/hackios/esp.img` already exists with matching size,
     NEVER executes `rm`, `mv`, `unlink`, or truncation. Computes 1 MiB chunk SHA-256 digests
     and overwrites ONLY changed chunks in-place via `dd ... seek=<idx> conv=notrunc,fsync`,
     verifying the inode stays unchanged before and after sync.
  4. End-to-end whole-file SHA-256 readback verification on device; on mismatch, performs
     in-place rollback of changed chunks (when backup image or pre-write chunk snapshot exists)
     and fails hard.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Any, Sequence
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import zizhan_boot_guards as guards  # noqa: E402

DEFAULT_REMOTE_ESP_PATH = "/data/hackios/esp.img"
DEFAULT_REMOTE_STAGE_PATH = "/data/local/tmp/zizhan-esp-chunk.bin"
DEFAULT_CHUNK_BYTES = 1024 * 1024  # 1 MiB
ALIGNMENT_BYTES = 4096
DEFAULT_LAN_RESCUE_PORT = 8090
DEFAULT_IPADOS_DEBUG_PORT = 8089
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
SAFE_REMOTE_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")

FORBIDDEN_REMOTE_BASENAMES = frozenset({
    "root.img",
    "root-64g.img",
    "boot_a",
    "boot_b",
    "boot_a.img",
    "boot_b.img",
    "recovery_a",
    "recovery_b",
    "recovery_b.img",
    "userdata",
    "gpt",
})
FORBIDDEN_REMOTE_PREFIXES = (
    "/dev/",
    "/sys/",
    "/proc/",
    "/system/",
    "/vendor/",
    "/boot/",
)

_ESP_STAGE_MOD = None


def _load_esp_stage():
    global _ESP_STAGE_MOD
    if _ESP_STAGE_MOD is None:
        p = Path(__file__).resolve().parent / "zizhan-esp-stage.py"
        spec = importlib.util.spec_from_file_location("zizhan_esp_stage_helper", p)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load sibling helper: {p.name}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ESP_STAGE_MOD = mod
    return _ESP_STAGE_MOD


def validate_remote_target_path(remote_path: str, *, allow_non_hackios_dir: bool = False) -> str:
    """Enforce zero-partition-write and dual-root protection on the remote target path."""
    if not isinstance(remote_path, str) or not remote_path:
        raise ValueError("remote target path must be non-empty")
    if not SAFE_REMOTE_PATH_RE.fullmatch(remote_path):
        raise ValueError(f"unsafe characters in remote target path: {remote_path!r}")
    parts = [p for p in remote_path.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"path traversal forbidden in remote target path: {remote_path!r}")
    for pref in FORBIDDEN_REMOTE_PREFIXES:
        if remote_path.startswith(pref):
            raise ValueError(f"refusing block/system device path {remote_path!r} (zero partition write)")
    base = parts[-1] if parts else ""
    if base.lower() in FORBIDDEN_REMOTE_BASENAMES:
        raise ValueError(f"refusing protected partition or dual-root target {remote_path!r}")
    if not allow_non_hackios_dir and not remote_path.startswith("/data/hackios/"):
        raise ValueError(
            f"remote target {remote_path!r} outside /data/hackios/ "
            "(pass allow_non_hackios_dir=True only for isolated test paths)"
        )
    if not base.endswith(".img"):
        raise ValueError(f"remote ESP image path must end with .img: {remote_path!r}")
    return remote_path


def _is_attended_authorized(allow_attended: bool, env: dict[str, str] | None = None) -> bool:
    environ = env if env is not None else os.environ
    return bool(allow_attended) and environ.get("ZIZHAN_USER_PRESENT") == "yes"


def preflight_local_esp_image(
    img_path: Path,
    *,
    strict_macho: bool = True,
    allow_attended: bool = False,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate local FAT32 esp.img integrity, 4K alignment, and unattended silence gate."""
    stage = _load_esp_stage()
    if img_path.is_symlink() or not img_path.is_file():
        raise ValueError(f"local ESP image not found or symlink: {img_path}")
    size_bytes = img_path.stat().st_size
    if size_bytes <= 0 or (size_bytes % ALIGNMENT_BYTES) != 0:
        raise ValueError(f"local ESP image size {size_bytes} must be positive and 4096-byte aligned")

    attended_ok = _is_attended_authorized(allow_attended, env=env)
    if allow_attended and not attended_ok:
        # Caller requested --allow-attended without ZIZHAN_USER_PRESENT=yes; still enforce unattended gate!
        pass

    vfat = stage.verify_fat32_esp_image(
        img_path,
        strict_macho=strict_macho,
        check_unattended=True,
        require_explicit_dry_flags=False,
        allow_attended=attended_ok,
    )
    if not attended_ok:
        # Extra defense-in-depth: inspect embedded unixnu.toml args explicitly for forbidden flags.
        _, _, small_blobs = stage.inspect_fat32_esp_image(img_path)
        toml_text = small_blobs["EFI/UniXNU/unixnu.toml"].decode("utf-8")
        doc = stage.parse_unixnu_toml_entries(toml_text)
        for idx, ent in enumerate(doc.get("entry", [])):
            if not isinstance(ent, dict) or ent.get("type") != "xnu":
                continue
            args_str = str(ent.get("args") or "")
            tokens = [t for t in args_str.split() if t]
            guards.validate_unattended_args(tokens, attended=False)
            autoreset = guards.parse_strict_darwinboot_autoreset(tokens)
            if autoreset is None or autoreset == 0:
                raise ValueError(f"refusing slot[{idx}] with pong_autoreset={autoreset!r}")
    return {
        "ok": True,
        "attended_authorized": attended_ok,
        "size_bytes": size_bytes,
        "sha256": vfat["sha256"],
        "dual_slot": vfat["dual_slot"],
        "verified_files": vfat["verified_files"],
        "geometry": vfat["geometry"],
    }


def compute_local_chunk_hashes(img_path: Path, chunk_size: int = DEFAULT_CHUNK_BYTES) -> tuple[str, list[str], int]:
    """Return (whole_file_sha256, per_chunk_sha256_list, total_bytes)."""
    if chunk_size <= 0 or (chunk_size % ALIGNMENT_BYTES) != 0:
        raise ValueError(f"chunk_size {chunk_size} must be positive and 4096-byte aligned")
    whole = hashlib.sha256()
    chunks: list[str] = []
    total = 0
    with img_path.open("rb") as fh:
        while True:
            buf = fh.read(chunk_size)
            if not buf:
                break
            whole.update(buf)
            chunks.append(hashlib.sha256(buf).hexdigest())
            total += len(buf)
    return whole.hexdigest(), chunks, total


def _http_get_json_readonly(host: str, port: int, path: str, token: str = "", timeout: float = 1.5) -> dict[str, Any]:
    """Read-only HTTP GET helper for optional :8090 / :8089 status probing."""
    url = f"http://{host}:{port}{path}"
    headers = {"Connection": "close"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw) if raw.strip().startswith("{") else {"raw": raw[:200]}
            return {"reachable": True, "status": int(resp.status), "body": body}
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except OSError:
            pass
        return {"reachable": True, "status": int(exc.code), "error": f"http_{exc.code}"}
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return {"reachable": False, "status": 0, "error": str(exc)}


def probe_lan_status(
    host: str,
    *,
    lan_rescue_port: int = DEFAULT_LAN_RESCUE_PORT,
    ipados_debug_port: int = DEFAULT_IPADOS_DEBUG_PORT,
    token: str = "",
    timeout: float = 1.5,
) -> dict[str, Any]:
    """Read-only probe of Android :8090 LAN rescue and iPadOS :8089 debugd endpoints."""
    android = _http_get_json_readonly(host, lan_rescue_port, "/status", token=token, timeout=timeout)
    ipados = _http_get_json_readonly(host, ipados_debug_port, "/health", token=token, timeout=timeout)
    if android["reachable"] and android["status"] in (200, 401):
        detected = "android"
    elif ipados["reachable"] and ipados["status"] in (200, 401, 404):
        detected = "ipados"
    else:
        detected = "unreachable"
    return {
        "host": host,
        "detected_os": detected,
        "android_8090": android,
        "ipados_8089": ipados,
    }


def parse_filefrag_output(raw: str) -> list[dict[str, int]]:
    """Parse `filefrag -v` extent table into structured logical/physical block ranges."""
    extents: list[dict[str, int]] = []
    # Typical line: "   0:        0..   65535:   123456..  188991:  65536: last,eof"
    line_re = re.compile(
        r"^\s*\d+:\s*(\d+)\.\.\s*(\d+):\s*(\d+)\.\.\s*(\d+):\s*(\d+):"
    )
    for line in raw.splitlines():
        m = line_re.match(line)
        if not m:
            continue
        extents.append({
            "logical_start": int(m.group(1)),
            "logical_end": int(m.group(2)),
            "physical_start": int(m.group(3)),
            "physical_end": int(m.group(4)),
            "length_blocks": int(m.group(5)),
        })
    return extents


class AdbTransport:
    """Controlled ADB wrapper that enforces Pinned Extent Invariant (no rm/mv on target)."""

    def __init__(
        self,
        *,
        adb_bin: str = "adb",
        serial: str | None = None,
        use_su: bool = True,
        remote_stage_path: str = DEFAULT_REMOTE_STAGE_PATH,
        timeout_s: float = 120.0,
    ) -> None:
        self.adb_bin = adb_bin
        self.serial = serial
        self.use_su = use_su
        self.remote_stage_path = remote_stage_path
        self.timeout_s = timeout_s

    def _base_cmd(self) -> list[str]:
        cmd = [self.adb_bin]
        if self.serial:
            cmd.extend(["-s", self.serial])
        return cmd

    def _run(self, args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = self._base_cmd() + args
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=False,
        )
        if check and res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"adb command failed (rc={res.returncode}): {detail}")
        return res

    def _shell(self, script: str, *, privileged: bool = True, check: bool = True) -> subprocess.CompletedProcess[str]:
        if privileged and self.use_su:
            wrapped = f"su -c {shlex.quote(script)}"
        else:
            wrapped = script
        return self._run(["shell", wrapped], check=check)

    def _assert_no_destructive_target_op(self, script: str, target_path: str) -> None:
        # Defense-in-depth invariant: never rm, mv, or unlink the pinned target file.
        for verb in ("rm ", "mv ", "unlink "):
            if verb in script and target_path in script:
                raise RuntimeError(f"PINNED_EXTENT_VIOLATION: refusing {verb.strip()} on {target_path}")

    def stat_remote(self, remote_path: str) -> dict[str, Any]:
        q = shlex.quote(remote_path)
        script = f"if [ -f {q} ]; then stat -c '%i %s' {q}; else echo MISSING; fi"
        res = self._shell(script, privileged=True, check=True)
        out = res.stdout.strip().splitlines()
        line = out[-1].strip() if out else ""
        if line == "MISSING" or not line:
            return {"exists": False, "inode": None, "size_bytes": 0}
        parts = line.split()
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            raise RuntimeError(f"unexpected stat output for {remote_path}: {line!r}")
        return {"exists": True, "inode": int(parts[0]), "size_bytes": int(parts[1])}

    def query_extents(self, remote_path: str) -> dict[str, Any]:
        q = shlex.quote(remote_path)
        script = f"if command -v filefrag >/dev/null 2>&1; then filefrag -v {q}; else echo NO_FILEFRAG; fi"
        res = self._shell(script, privileged=True, check=False)
        if res.returncode != 0 or "NO_FILEFRAG" in res.stdout:
            return {"available": False, "extents": []}
        extents = parse_filefrag_output(res.stdout)
        return {"available": True, "extent_count": len(extents), "extents": extents}

    def preallocate_remote(self, remote_path: str, total_size: int) -> dict[str, Any]:
        if total_size <= 0 or (total_size % ALIGNMENT_BYTES) != 0:
            raise ValueError(f"preallocate size {total_size} must be positive and 4096-aligned")
        parent = str(Path(remote_path).parent)
        q_parent = shlex.quote(parent)
        q_target = shlex.quote(remote_path)
        blocks_4k = total_size // ALIGNMENT_BYTES
        script = (
            f"mkdir -p {q_parent} && "
            f"if [ -e {q_target} ]; then echo ALREADY_EXISTS >&2; exit 2; fi && "
            f"(fallocate -l {total_size} {q_target} 2>/dev/null || "
            f"dd if=/dev/zero of={q_target} bs={ALIGNMENT_BYTES} count={blocks_4k} conv=fsync 2>/dev/null) && "
            f"chmod 0644 {q_target} && sync"
        )
        self._assert_no_destructive_target_op(script, remote_path)
        self._shell(script, privileged=True, check=True)
        st = self.stat_remote(remote_path)
        if not st["exists"] or st["size_bytes"] != total_size:
            raise RuntimeError(
                f"preallocate verification failed on {remote_path}: got size={st['size_bytes']} != {total_size}"
            )
        return st

    def remote_chunk_hashes(self, remote_path: str, total_size: int, chunk_size: int = DEFAULT_CHUNK_BYTES) -> list[str]:
        num_chunks = (total_size + chunk_size - 1) // chunk_size
        q_target = shlex.quote(remote_path)
        script = (
            f"i=0; while [ $i -lt {num_chunks} ]; do "
            f"h=$(dd if={q_target} bs={chunk_size} skip=$i count=1 2>/dev/null | sha256sum | cut -d' ' -f1); "
            f"echo \"$i $h\"; i=$((i + 1)); done"
        )
        self._assert_no_destructive_target_op(script, remote_path)
        res = self._shell(script, privileged=True, check=True)
        hashes: dict[int, str] = {}
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) == 2 and parts[0].isdigit() and SHA256_HEX_RE.fullmatch(parts[1].lower()):
                hashes[int(parts[0])] = parts[1].lower()
        if len(hashes) != num_chunks:
            raise RuntimeError(
                f"remote chunk hash scan incomplete: got {len(hashes)} / {num_chunks} chunks"
            )
        return [hashes[i] for i in range(num_chunks)]

    def remote_file_sha256(self, remote_path: str) -> str:
        q_target = shlex.quote(remote_path)
        res = self._shell(f"sha256sum {q_target}", privileged=True, check=True)
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if parts and SHA256_HEX_RE.fullmatch(parts[0].lower()):
                return parts[0].lower()
        raise RuntimeError(f"failed to parse remote sha256sum output: {res.stdout!r}")

    def pull_chunk(
        self,
        remote_path: str,
        chunk_idx: int,
        chunk_bytes: int,
        local_dst: Path,
        chunk_size: int = DEFAULT_CHUNK_BYTES,
    ) -> None:
        q_target = shlex.quote(remote_path)
        q_stage = shlex.quote(self.remote_stage_path)
        if chunk_bytes == chunk_size:
            script = f"dd if={q_target} of={q_stage} bs={chunk_size} skip={chunk_idx} count=1 2>/dev/null"
        else:
            skip_4k = chunk_idx * (chunk_size // ALIGNMENT_BYTES)
            cnt_4k = chunk_bytes // ALIGNMENT_BYTES
            script = f"dd if={q_target} of={q_stage} bs={ALIGNMENT_BYTES} skip={skip_4k} count={cnt_4k} 2>/dev/null"
        self._assert_no_destructive_target_op(script, remote_path)
        self._shell(script, privileged=True, check=True)
        self._run(["pull", self.remote_stage_path, str(local_dst)], check=True)
        if local_dst.stat().st_size != chunk_bytes:
            raise RuntimeError(
                f"pulled backup chunk {chunk_idx} size {local_dst.stat().st_size} != expected {chunk_bytes}"
            )

    def write_chunk_in_place(
        self,
        local_chunk_path: Path,
        remote_path: str,
        chunk_idx: int,
        chunk_bytes: int,
        chunk_size: int = DEFAULT_CHUNK_BYTES,
    ) -> None:
        self._run(["push", str(local_chunk_path), self.remote_stage_path], check=True)
        q_stage = shlex.quote(self.remote_stage_path)
        q_target = shlex.quote(remote_path)
        if chunk_bytes == chunk_size:
            script = (
                f"dd if={q_stage} of={q_target} bs={chunk_size} seek={chunk_idx} count=1 "
                "conv=notrunc,fsync 2>/dev/null"
            )
        else:
            if (chunk_bytes % ALIGNMENT_BYTES) != 0:
                raise ValueError(f"tail chunk size {chunk_bytes} is not 4096-byte aligned")
            seek_4k = chunk_idx * (chunk_size // ALIGNMENT_BYTES)
            cnt_4k = chunk_bytes // ALIGNMENT_BYTES
            script = (
                f"dd if={q_stage} of={q_target} bs={ALIGNMENT_BYTES} seek={seek_4k} count={cnt_4k} "
                "conv=notrunc,fsync 2>/dev/null"
            )
        self._assert_no_destructive_target_op(script, remote_path)
        self._shell(script, privileged=True, check=True)

    def cleanup_stage_file(self) -> None:
        q_stage = shlex.quote(self.remote_stage_path)
        self._shell(f"rm -f {q_stage}", privileged=True, check=False)


def _extract_chunk_to_file(img_path: Path, offset: int, length: int, dst: Path) -> None:
    with img_path.open("rb") as src, dst.open("wb") as out:
        src.seek(offset)
        data = src.read(length)
        if len(data) != length:
            raise ValueError(f"short read on {img_path.name} at offset {offset} (got {len(data)} != {length})")
        out.write(data)


def sync_esp_image(
    *,
    img_path: Path | None = None,
    esp_dir: Path | None = None,
    fat_size_mib: int = 256,
    mode: str = "dry-run",
    remote_path: str = DEFAULT_REMOTE_ESP_PATH,
    allow_non_hackios_dir: bool = False,
    transport: AdbTransport | None = None,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    strict_macho: bool = True,
    allow_attended: bool = False,
    init_if_missing: bool = True,
    probe_remote_in_dry_run: bool = False,
    probe_host: str | None = None,
    lan_rescue_port: int = DEFAULT_LAN_RESCUE_PORT,
    ipados_debug_port: int = DEFAULT_IPADOS_DEBUG_PORT,
    lan_token: str = "",
    backup_img: Path | None = None,
    snapshot_changed_chunks: bool = True,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Validate and optionally sync esp.img in-place with Pinned Extent protection."""
    if mode not in ("dry-run", "sync"):
        raise ValueError(f"invalid mode {mode!r}; expected 'dry-run' or 'sync'")
    if (img_path is None) == (esp_dir is None):
        raise ValueError("specify exactly one of --img or --esp-dir")
    validate_remote_target_path(remote_path, allow_non_hackios_dir=allow_non_hackios_dir)

    with tempfile.TemporaryDirectory(prefix="zizhan-esp-sync-") as td:
        tmp_dir = Path(td)
        if esp_dir is not None:
            stage = _load_esp_stage()
            effective_img = tmp_dir / "esp.img"
            stage.pack_fat32_esp_image(
                esp_dir,
                effective_img,
                fat_size_mib=fat_size_mib,
                strict_macho=strict_macho,
                verify_after_pack=True,
            )
        else:
            assert img_path is not None
            effective_img = img_path

        preflight = preflight_local_esp_image(
            effective_img,
            strict_macho=strict_macho,
            allow_attended=allow_attended,
            env=env,
        )
        local_sha256, local_chunk_hashes, total_size = compute_local_chunk_hashes(
            effective_img, chunk_size=chunk_size
        )
        num_chunks = len(local_chunk_hashes)

        lan_status = None
        if probe_host:
            lan_status = probe_lan_status(
                probe_host,
                lan_rescue_port=lan_rescue_port,
                ipados_debug_port=ipados_debug_port,
                token=lan_token,
            )

        if mode == "dry-run":
            result: dict[str, Any] = {
                "ok": True,
                "mode": "dry-run",
                "writes_performed": False,
                "remote_path": remote_path,
                "local_size_bytes": total_size,
                "local_sha256": local_sha256,
                "total_chunks": num_chunks,
                "chunk_size_bytes": chunk_size,
                "preflight": preflight,
            }
            if lan_status is not None:
                result["lan_status"] = lan_status
            if probe_remote_in_dry_run and transport is not None:
                st = transport.stat_remote(remote_path)
                result["remote_stat"] = st
                if st["exists"]:
                    result["extents"] = transport.query_extents(remote_path)
                    if st["size_bytes"] == total_size:
                        rem_hashes = transport.remote_chunk_hashes(remote_path, total_size, chunk_size=chunk_size)
                        changed = [i for i in range(num_chunks) if rem_hashes[i] != local_chunk_hashes[i]]
                        result["planned_changed_chunks"] = changed
                        result["planned_changed_count"] = len(changed)
                    else:
                        result["size_mismatch_warning"] = (
                            f"remote size {st['size_bytes']} != local size {total_size}"
                        )
                else:
                    zero_sha = hashlib.sha256(b"\x00" * chunk_size).hexdigest()
                    nonzero = []
                    for i in range(num_chunks):
                        clen = min(chunk_size, total_size - i * chunk_size)
                        zsha = zero_sha if clen == chunk_size else hashlib.sha256(b"\x00" * clen).hexdigest()
                        if local_chunk_hashes[i] != zsha:
                            nonzero.append(i)
                    result["planned_changed_chunks"] = nonzero
                    result["planned_changed_count"] = len(nonzero)
            return result

        # mode == "sync"
        if transport is None:
            transport = AdbTransport()

        if backup_img is not None:
            if backup_img.is_symlink() or not backup_img.is_file():
                raise ValueError(f"backup image not found or symlink: {backup_img}")
            if backup_img.stat().st_size != total_size:
                raise ValueError(
                    f"backup image size {backup_img.stat().st_size} != local image size {total_size}"
                )

        st_before = transport.stat_remote(remote_path)
        created = False
        if not st_before["exists"]:
            if not init_if_missing:
                raise ValueError(
                    f"remote {remote_path} does not exist and --no-init-if-missing was specified"
                )
            st_before = transport.preallocate_remote(remote_path, total_size)
            created = True
            # Freshly preallocated zero-filled file: compare against zero chunk hashes.
            zero_full = hashlib.sha256(b"\x00" * chunk_size).hexdigest()
            remote_hashes = [
                zero_full
                if min(chunk_size, total_size - i * chunk_size) == chunk_size
                else hashlib.sha256(b"\x00" * min(chunk_size, total_size - i * chunk_size)).hexdigest()
                for i in range(num_chunks)
            ]
        else:
            if st_before["size_bytes"] != total_size:
                raise ValueError(
                    f"PINNED_EXTENT_SIZE_MISMATCH: remote {remote_path} size {st_before['size_bytes']} "
                    f"!= local {total_size}; refusing destructive recreate to protect UEFI [[block_slice]]"
                )
            remote_hashes = transport.remote_chunk_hashes(remote_path, total_size, chunk_size=chunk_size)

        inode_before = st_before["inode"]
        extents_before = transport.query_extents(remote_path)
        changed_indices = [i for i in range(num_chunks) if remote_hashes[i] != local_chunk_hashes[i]]

        chunk_backups: dict[int, Path] = {}
        chunk_file = tmp_dir / "chunk.bin"
        transferred_bytes = 0
        try:
            if not created and changed_indices and backup_img is None and snapshot_changed_chunks:
                for idx in changed_indices:
                    clen = min(chunk_size, total_size - idx * chunk_size)
                    bk_path = tmp_dir / f"backup-chunk-{idx}.bin"
                    transport.pull_chunk(remote_path, idx, clen, bk_path, chunk_size=chunk_size)
                    chunk_backups[idx] = bk_path

            for idx in changed_indices:
                offset = idx * chunk_size
                clen = min(chunk_size, total_size - offset)
                _extract_chunk_to_file(effective_img, offset, clen, chunk_file)
                transport.write_chunk_in_place(chunk_file, remote_path, idx, clen, chunk_size=chunk_size)
                transferred_bytes += clen

            st_after = transport.stat_remote(remote_path)
            inode_after = st_after["inode"]
            if not st_after["exists"] or st_after["size_bytes"] != total_size:
                raise RuntimeError(
                    f"PINNED_EXTENT_SIZE_DRIFT: remote size after sync {st_after['size_bytes']} != {total_size}"
                )
            if inode_after != inode_before:
                raise RuntimeError(
                    f"PINNED_EXTENT_INODE_DRIFT: inode changed {inode_before} -> {inode_after} on {remote_path}"
                )

            remote_sha256 = transport.remote_file_sha256(remote_path)
            if remote_sha256 != local_sha256:
                rolled_back = False
                if changed_indices and (backup_img is not None or chunk_backups):
                    for idx in changed_indices:
                        offset = idx * chunk_size
                        clen = min(chunk_size, total_size - offset)
                        if backup_img is not None:
                            _extract_chunk_to_file(backup_img, offset, clen, chunk_file)
                            rb_src = chunk_file
                        else:
                            rb_src = chunk_backups[idx]
                        transport.write_chunk_in_place(rb_src, remote_path, idx, clen, chunk_size=chunk_size)
                    rolled_back = True
                raise ValueError(
                    f"REMOTE_SHA256_MISMATCH on {remote_path}: remote={remote_sha256} != local={local_sha256} "
                    f"(rolled_back={rolled_back})"
                )

            extents_after = transport.query_extents(remote_path)
        finally:
            transport.cleanup_stage_file()

        out: dict[str, Any] = {
            "ok": True,
            "mode": "sync",
            "writes_performed": bool(changed_indices or created),
            "created": created,
            "remote_path": remote_path,
            "local_size_bytes": total_size,
            "local_sha256": local_sha256,
            "remote_sha256": remote_sha256,
            "inode_before": inode_before,
            "inode_after": inode_after,
            "inode_preserved": inode_before == inode_after,
            "total_chunks": num_chunks,
            "changed_chunks": changed_indices,
            "changed_chunk_count": len(changed_indices),
            "skipped_chunk_count": num_chunks - len(changed_indices),
            "transferred_bytes": transferred_bytes,
            "extents_before": extents_before,
            "extents_after": extents_after,
            "preflight": preflight,
        }
        if lan_status is not None:
            out["lan_status"] = lan_status
        return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    src_group = ap.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--img", type=Path, help="Path to pre-packed 4K-aligned FAT32 esp.img")
    src_group.add_argument("--esp-dir", type=Path, help="Path to staged EFI/UniXNU directory (auto-packed to FAT32)")

    ap.add_argument("--mode", choices=("dry-run", "sync"), default="dry-run")
    ap.add_argument("--transport", choices=("adb",), default="adb")
    ap.add_argument("-s", "--serial", default=None, help="ADB device serial or wireless host:5555")
    ap.add_argument("--adb-bin", default="adb")
    ap.add_argument("--no-su", action="store_true", help="Run adb shell commands without su -c wrapper")
    ap.add_argument("--remote-path", default=DEFAULT_REMOTE_ESP_PATH)
    ap.add_argument("--fat-size-mib", type=int, default=256)
    ap.add_argument("--chunk-bytes", type=int, default=DEFAULT_CHUNK_BYTES)
    ap.add_argument("--no-strict-macho", action="store_true")
    ap.add_argument("--allow-attended", action="store_true", help="Requires ZIZHAN_USER_PRESENT=yes")
    ap.add_argument("--no-init-if-missing", action="store_true")
    ap.add_argument("--probe-remote", action="store_true", help="In dry-run, inspect remote stat/extents/chunk diff")
    ap.add_argument("--probe-host", default=None, help="Optional host IP/name for read-only :8090 / :8089 status probe")
    ap.add_argument("--lan-rescue-port", type=int, default=DEFAULT_LAN_RESCUE_PORT)
    ap.add_argument("--ipados-debug-port", type=int, default=DEFAULT_IPADOS_DEBUG_PORT)
    ap.add_argument("--backup-img", type=Path, default=None, help="Optional local backup esp.img for in-place rollback")
    ap.add_argument("--no-snapshot-changed-chunks", action="store_true")

    args = ap.parse_args(argv)
    try:
        transport = AdbTransport(
            adb_bin=args.adb_bin,
            serial=args.serial,
            use_su=not args.no_su,
        )
        res = sync_esp_image(
            img_path=args.img,
            esp_dir=args.esp_dir,
            fat_size_mib=args.fat_size_mib,
            mode=args.mode,
            remote_path=args.remote_path,
            transport=transport,
            chunk_size=args.chunk_bytes,
            strict_macho=not args.no_strict_macho,
            allow_attended=args.allow_attended,
            init_if_missing=not args.no_init_if_missing,
            probe_remote_in_dry_run=args.probe_remote,
            probe_host=args.probe_host,
            lan_rescue_port=args.lan_rescue_port,
            ipados_debug_port=args.ipados_debug_port,
            backup_img=args.backup_img,
            snapshot_changed_chunks=not args.no_snapshot_changed_chunks,
        )
        print(json.dumps(res, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
