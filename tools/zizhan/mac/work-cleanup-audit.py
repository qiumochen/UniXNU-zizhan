#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""READ-ONLY AUDIT ONLY (ZERO DELETIONS) — local ZIZHAN_SRC disk inventory (UAT-64).

Inspects a local ZIZHAN_SRC tree strictly read-only, protecting canonical OS
inputs, rollback chains, firmware/backups, source worktrees, small evidence
files, and active references parsed from work/CURRENT_HANDOFF.md and
work/userland-22H374/*.preflight.json. Emits a review-only candidate report for
human approval; performs zero filesystem mutations.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

PERMANENT_PROTECTED_REL = (
    "backup",
    "readback",
    "apple.noindex",
    "work/firmware",
    "work/pong-inputs",
    "work/CURRENT_HANDOFF.md",
    "work/UNATTENDED_CARBON_NEON_MASTER_PLAN.md",
    "work/userland-22H374/prepared",
    "work/userland-22H374/ufs-metal",
    "work/userland-22H374/install-pinned.json",
    "work/userland-22H374/display-final-g370",
    "work/userland-22H374/g387-native-hold",
    "work/userland-22H374/prepared-pre-display-final-g370",
    "work/userland-22H374/prepared-pre-wifi-native-g342",
    "work/userland-22H374/decrypted",
    "work/userland-22H374/restore",
    "work/userland-22H374/template",
)

SOURCE_TOP_PREFIXES = ("UniXNU", "wt-", "uefi-")
SOURCE_TOP_EXACT = frozenset({"sheng", "venv"})

EVIDENCE_EXACT_NAMES = frozenset({"ufs-layout.json", "DELIVERY_MANIFEST.json"})
EVIDENCE_SUFFIXES = frozenset({".json", ".md", ".log", ".txt", ".sha256"})

LARGE_IMAGE_SUFFIXES = frozenset({".img", ".cdr", ".dmg", ".raw", ".sparseimage", ".ipsw"})

BUILD_CACHE_DIR_PATTERNS = (
    re.compile(r"^build-[A-Za-z0-9._-]+$"),
    re.compile(r"^wt-fix-(?:out|tree)(?:-[A-Za-z0-9._-]+)?$"),
    re.compile(r"^[A-Za-z0-9._-]+-(?:prebuild|build)$"),
)

HANDOFF_TOKEN_PATTERNS = (
    re.compile(r"\b(build-[A-Za-z0-9._-]+)\b"),
    re.compile(r"\b(out/[A-Za-z0-9._/-]+)\b"),
    re.compile(r"\b(work/userland-22H374/[A-Za-z0-9._/-]+)\b"),
    re.compile(r"\b((?:delivery|phase102|shift2|m3-v\d+|sens-hal)-[A-Za-z0-9._-]+)\b"),
    re.compile(r"\b([A-Za-z0-9._-]+\.(?:cdr|img|dmg))\b"),
)


def is_evidence_file(path: Path) -> bool:
    name = path.name
    if name in EVIDENCE_EXACT_NAMES:
        return True
    return path.suffix.lower() in EVIDENCE_SUFFIXES


def is_source_tree_top(top_name: str) -> bool:
    if top_name in SOURCE_TOP_EXACT:
        return True
    if top_name.startswith("wt-fix-out") or top_name.startswith("wt-fix-tree"):
        return False
    return any(top_name.startswith(prefix) for prefix in SOURCE_TOP_PREFIXES)


def is_build_cache_dirname(name: str) -> bool:
    return any(pat.match(name) for pat in BUILD_CACHE_DIR_PATTERNS)


def _walk_json_strings(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            found.extend(_walk_json_strings(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_walk_json_strings(item))
    return found


def extract_dynamic_refs(root: Path) -> set[str]:
    """Extract referenced relative paths and artifact names from handoff & preflight JSONs."""
    refs: set[str] = set()
    handoff = root / "work/CURRENT_HANDOFF.md"
    if handoff.is_file():
        text = handoff.read_text(encoding="utf-8", errors="replace")
        for pat in HANDOFF_TOKEN_PATTERNS:
            for match in pat.findall(text):
                cleaned = match.rstrip(".,;:)`'\"")
                if cleaned:
                    refs.add(cleaned)
                    refs.add(Path(cleaned).name)
                    parts = Path(cleaned).parts
                    if len(parts) >= 2 and parts[0] == "out":
                        refs.add(f"out/{parts[1]}")
                    if len(parts) >= 3 and parts[0] == "work" and parts[1] == "userland-22H374":
                        refs.add(f"work/userland-22H374/{parts[2]}")

    userland_dir = root / "work/userland-22H374"
    if userland_dir.is_dir():
        for pf in sorted(userland_dir.glob("*.preflight.json")):
            try:
                data = json.loads(pf.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            for raw in _walk_json_strings(data):
                if "/" not in raw and not raw.endswith((".img", ".cdr", ".dmg")):
                    continue
                p = Path(raw)
                refs.add(p.name)
                try:
                    rel = p.resolve().relative_to(root.resolve())
                    refs.add(rel.as_posix())
                except (OSError, ValueError):
                    pass
                for marker in ("work/userland-22H374/", "out/", "build-"):
                    idx = raw.find(marker)
                    if idx >= 0:
                        tail = raw[idx:].strip()
                        if tail:
                            refs.add(tail)
                            tparts = Path(tail).parts
                            if marker == "work/userland-22H374/" and len(tparts) >= 3:
                                refs.add(f"work/userland-22H374/{tparts[2]}")
                            elif marker == "out/" and len(tparts) >= 2:
                                refs.add(f"out/{tparts[1]}")
    return refs


def _safe_lstat_size(path: Path) -> int:
    try:
        st = path.lstat()
        return st.st_size if not path.is_symlink() else 0
    except OSError:
        return 0


def _dir_size_and_evidence(path: Path) -> tuple[int, int]:
    total = 0
    evidence_count = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        dp = Path(dirpath)
        for fn in filenames:
            fp = dp / fn
            total += _safe_lstat_size(fp)
            if is_evidence_file(fp):
                evidence_count += 1
    return total, evidence_count


def _is_under_any(rel_posix: str, prefixes: set[str]) -> bool:
    for pref in prefixes:
        if rel_posix == pref or rel_posix.startswith(pref + "/"):
            return True
    return False


def _matches_dynamic_ref(rel_posix: str, name: str, dynamic_refs: set[str]) -> bool:
    if rel_posix in dynamic_refs or name in dynamic_refs:
        return True
    parts = Path(rel_posix).parts
    for i in range(1, len(parts) + 1):
        prefix = "/".join(parts[:i])
        if prefix in dynamic_refs:
            return True
    for part in parts:
        if part in dynamic_refs and (
            part.startswith(("build-", "delivery-", "phase102-", "shift2-", "m3-v", "sens-hal-"))
            or part.endswith((".img", ".cdr", ".dmg"))
        ):
            return True
    return False


def audit_zizhan_src(
    root: Path,
    *,
    min_image_bytes: int = 64 * 1024 * 1024,
) -> dict[str, Any]:
    """Perform a 100% read-only audit of root and return a structured report."""
    root = root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"zizhan_src directory does not exist: {root}")

    dynamic_refs = extract_dynamic_refs(root)
    permanent_set = set(PERMANENT_PROTECTED_REL)

    protected_anchors: list[dict[str, Any]] = []
    protected_prefixes: set[str] = set()

    for rel in PERMANENT_PROTECTED_REL:
        target = root / rel
        if not target.exists() and not target.is_symlink():
            continue
        protected_prefixes.add(rel)
        if target.is_dir() and not target.is_symlink():
            size, _ = _dir_size_and_evidence(target)
        else:
            size = _safe_lstat_size(target)
        protected_anchors.append({"path": rel, "reason": "permanent-anchor", "bytes": size})

    candidates: list[dict[str, Any]] = []
    build_candidate_prefixes: set[str] = set()

    # Check top-level entries for source trees and unreferenced build caches.
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        rel = entry.name
        if entry.is_symlink():
            continue
        if is_source_tree_top(rel):
            protected_prefixes.add(rel)
            size, _ = _dir_size_and_evidence(entry) if entry.is_dir() else (_safe_lstat_size(entry), 0)
            protected_anchors.append({"path": rel, "reason": "source-worktree", "bytes": size})
            continue
        if entry.is_dir() and is_build_cache_dirname(rel):
            if _matches_dynamic_ref(rel, entry.name, dynamic_refs):
                size, _ = _dir_size_and_evidence(entry)
                protected_prefixes.add(rel)
                protected_anchors.append({"path": rel, "reason": "active-handoff-build", "bytes": size})
            else:
                size, ev_count = _dir_size_and_evidence(entry)
                build_candidate_prefixes.add(rel)
                candidates.append(
                    {
                        "path": rel,
                        "kind": "build-cache-dir",
                        "bytes": size,
                        "evidence_files_to_preserve": ev_count,
                        "note": "Review before manual cleanup; keep small logs/manifests if still referenced.",
                    }
                )

    # Check work/ subdirectories for old build/prebuild trees not referenced by handoff.
    work_dir = root / "work"
    if work_dir.is_dir():
        for entry in sorted(work_dir.iterdir(), key=lambda p: p.name):
            rel = f"work/{entry.name}"
            if entry.is_symlink() or _is_under_any(rel, permanent_set):
                continue
            if entry.is_dir() and is_build_cache_dirname(entry.name):
                if _matches_dynamic_ref(rel, entry.name, dynamic_refs):
                    size, _ = _dir_size_and_evidence(entry)
                    protected_prefixes.add(rel)
                    protected_anchors.append({"path": rel, "reason": "active-handoff-build", "bytes": size})
                else:
                    size, ev_count = _dir_size_and_evidence(entry)
                    build_candidate_prefixes.add(rel)
                    candidates.append(
                        {
                            "path": rel,
                            "kind": "build-cache-dir",
                            "bytes": size,
                            "evidence_files_to_preserve": ev_count,
                            "note": "Old build/prebuild tree; verify no active build uses it and retain small evidence files.",
                        }
                    )

    # Walk remaining tree to tally total bytes, protected bytes, and large superseded binary images.
    total_bytes = 0
    evidence_file_count = 0
    evidence_bytes = 0
    candidate_file_bytes = 0
    parent_evidence_cache: dict[Path, list[str]] = {}

    def sibling_evidence(parent: Path) -> list[str]:
        if parent not in parent_evidence_cache:
            items: list[str] = []
            try:
                for ch in sorted(parent.iterdir(), key=lambda p: p.name):
                    if ch.is_file() and not ch.is_symlink() and is_evidence_file(ch):
                        items.append(ch.name)
            except OSError:
                pass
            parent_evidence_cache[parent] = items
        return parent_evidence_cache[parent]

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        rel_dir = "" if dp == root else dp.relative_to(root).as_posix()
        # Skip descending into nested .git object stores? No, walk accurately but ignore symlinks.
        dirnames[:] = sorted(d for d in dirnames if not (dp / d).is_symlink())
        for fn in sorted(filenames):
            fp = dp / fn
            if fp.is_symlink():
                continue
            sz = _safe_lstat_size(fp)
            total_bytes += sz
            rel = f"{rel_dir}/{fn}" if rel_dir else fn

            if is_evidence_file(fp):
                evidence_file_count += 1
                evidence_bytes += sz
                continue

            if _is_under_any(rel, protected_prefixes) or _is_under_any(rel, build_candidate_prefixes):
                continue

            if _matches_dynamic_ref(rel, fn, dynamic_refs):
                protected_anchors.append({"path": rel, "reason": "active-handoff-ref", "bytes": sz})
                continue

            if fp.suffix.lower() in LARGE_IMAGE_SUFFIXES and sz >= min_image_bytes:
                sib_ev = sibling_evidence(dp)
                candidate_file_bytes += sz
                candidates.append(
                    {
                        "path": rel,
                        "kind": "large-binary-image",
                        "bytes": sz,
                        "evidence_files_to_preserve": len(sib_ev),
                        "sibling_evidence_sample": sib_ev[:5],
                        "note": "Large unreferenced binary image; keep sibling JSON/log/layout evidence files if pruned.",
                    }
                )

    candidates.sort(key=lambda item: (-item["bytes"], item["path"]))
    protected_anchors.sort(key=lambda item: (-item["bytes"], item["path"]))

    candidate_total_bytes = sum(c["bytes"] for c in candidates)
    protected_bytes = max(0, total_bytes - candidate_total_bytes)

    return {
        "mode": "READ_ONLY_AUDIT_ZERO_DELETIONS",
        "zizhan_src": str(root),
        "total_bytes": total_bytes,
        "protected_bytes": protected_bytes,
        "candidate_bytes": candidate_total_bytes,
        "evidence_file_count": evidence_file_count,
        "evidence_bytes": evidence_bytes,
        "dynamic_refs_count": len(dynamic_refs),
        "dynamic_refs": sorted(dynamic_refs),
        "protected_anchors": protected_anchors,
        "candidates": candidates,
    }


def _fmt_size(num_bytes: int) -> str:
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    val = float(num_bytes)
    for unit in units:
        if val < 1024.0 or unit == units[-1]:
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num_bytes} B"


def format_human_report(report: dict[str, Any], *, max_candidates: int = 50) -> str:
    lines = [
        "=== ZIZHAN_SRC Disk Inventory — READ-ONLY AUDIT ONLY (ZERO DELETIONS) ===",
        f"Root:            {report['zizhan_src']}",
        f"Total scanned:   {_fmt_size(report['total_bytes'])} ({report['total_bytes']} bytes)",
        f"Protected:       {_fmt_size(report['protected_bytes'])}",
        f"Reviewable:      {_fmt_size(report['candidate_bytes'])} ({len(report['candidates'])} candidate(s))",
        f"Small evidence:  {report['evidence_file_count']} files ({_fmt_size(report['evidence_bytes'])}) — ALWAYS PRESERVED",
        f"Dynamic refs:    {report['dynamic_refs_count']} extracted from CURRENT_HANDOFF.md & *.preflight.json",
        "",
        "Protected anchors (top 20 by size):",
    ]
    for item in report["protected_anchors"][:20]:
        lines.append(f"  [PROTECTED:{item['reason']}] {_fmt_size(item['bytes']):>11s}  {item['path']}")
    lines.append("")
    lines.append(f"Manual-review candidates (top {max_candidates} by size; zero files modified or removed):")
    if not report["candidates"]:
        lines.append("  (none)")
    else:
        for item in report["candidates"][:max_candidates]:
            ev = item["evidence_files_to_preserve"]
            lines.append(
                f"  [CANDIDATE:{item['kind']}] {_fmt_size(item['bytes']):>11s}  {item['path']}  (preserve {ev} evidence file(s))"
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="READ-ONLY AUDIT ONLY (ZERO DELETIONS): inspect ZIZHAN_SRC disk usage and protected anchors."
    )
    parser.add_argument(
        "--zizhan-src",
        default=os.environ.get("ZIZHAN_SRC", ""),
        help="Path to ZIZHAN_SRC work root (defaults to $ZIZHAN_SRC)",
    )
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report")
    parser.add_argument(
        "--min-mib",
        type=float,
        default=64.0,
        help="Minimum size in MiB for standalone binary image candidates (default: 64)",
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=50,
        help="Maximum candidate entries shown in human-readable summary (default: 50)",
    )
    args = parser.parse_args(argv)
    if not args.zizhan_src:
        print("ERROR: --zizhan-src or $ZIZHAN_SRC is required", file=sys.stderr)
        return 2
    min_bytes = max(0, int(args.min_mib * 1024 * 1024))
    report = audit_zizhan_src(Path(args.zizhan_src), min_image_bytes=min_bytes)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_human_report(report, max_candidates=args.max_candidates), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
