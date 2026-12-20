#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Controlled-concurrency host regression runner (UAT-63).

Caps worker concurrency at MAX_JOBS = 3 (total processes <= 4 including the
parent runner on Mac Studio), preserves deterministic registration-order output,
and clearly reports suite name, return code, timeout, stdout, and stderr.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import io
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Mapping, Sequence

DEFAULT_JOBS = 2
MAX_JOBS = 3
ENV_JOBS_VAR = "ZIZHAN_HOST_CHECK_JOBS"


@dataclass(frozen=True)
class SuiteSpec:
    name: str
    cmd: tuple[str, ...]
    timeout: float | None = None


@dataclass(frozen=True)
class SuiteResult:
    name: str
    cmd: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    elapsed_s: float
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return (not self.timed_out) and self.returncode == 0


@dataclass(frozen=True)
class RunSummary:
    jobs: int
    results: tuple[SuiteResult, ...]

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results)

    @property
    def failed_names(self) -> tuple[str, ...]:
        return tuple(r.name for r in self.results if not r.ok)


def clamp_jobs(requested: int | None = None, env: Mapping[str, str] | None = None) -> int:
    """Resolve and hard-clamp concurrency to [1, MAX_JOBS]."""
    val: int
    if requested is not None:
        val = int(requested)
    else:
        src = os.environ if env is None else env
        raw = src.get(ENV_JOBS_VAR, "").strip()
        if not raw:
            val = DEFAULT_JOBS
        else:
            try:
                val = int(raw)
            except ValueError:
                val = DEFAULT_JOBS
    if val < 1:
        return 1
    if val > MAX_JOBS:
        return MAX_JOBS
    return val


def parse_jobs_arg(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-j", "--jobs", type=int, default=None)
    ns, _ = parser.parse_known_args(list(argv) if argv is not None else sys.argv[1:])
    return clamp_jobs(ns.jobs, env=env)


def _normalize_suite(item: SuiteSpec | tuple | Sequence[str], default_timeout: float) -> SuiteSpec:
    if isinstance(item, SuiteSpec):
        timeout = default_timeout if item.timeout is None else item.timeout
        return SuiteSpec(name=item.name, cmd=tuple(str(x) for x in item.cmd), timeout=timeout)
    if isinstance(item, tuple) and len(item) in (2, 3) and isinstance(item[0], str) and not isinstance(item[1], str):
        name = item[0]
        cmd = tuple(str(x) for x in item[1])
        timeout = default_timeout if len(item) == 2 or item[2] is None else float(item[2])
        return SuiteSpec(name=name, cmd=cmd, timeout=timeout)
    cmd = tuple(str(x) for x in item)
    if not cmd:
        raise ValueError("empty command specification")
    name = Path(cmd[-1]).name if len(cmd) > 1 and cmd[-1].endswith(".py") else cmd[0]
    return SuiteSpec(name=name, cmd=cmd, timeout=default_timeout)


def _exec_one(
    spec: SuiteSpec,
    *,
    cwd: str | Path | None,
    env: Mapping[str, str] | None,
) -> SuiteResult:
    t0 = time.monotonic()
    try:
        cp = subprocess.run(
            list(spec.cmd),
            capture_output=True,
            text=True,
            timeout=spec.timeout,
            cwd=str(cwd) if cwd is not None else None,
            env=dict(env) if env is not None else None,
        )
        return SuiteResult(
            name=spec.name,
            cmd=spec.cmd,
            returncode=cp.returncode,
            stdout=cp.stdout or "",
            stderr=cp.stderr or "",
            elapsed_s=time.monotonic() - t0,
            timed_out=False,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout.decode("utf-8", "replace") if exc.stdout else "")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr.decode("utf-8", "replace") if exc.stderr else "")
        return SuiteResult(
            name=spec.name,
            cmd=spec.cmd,
            returncode=124,
            stdout=out,
            stderr=err,
            elapsed_s=time.monotonic() - t0,
            timed_out=True,
        )


def _format_report(
    summary: RunSummary,
    *,
    stream: io.TextIOBase,
    err_stream: io.TextIOBase,
    show_timing: bool = True,
) -> None:
    passed = 0
    failed = 0
    for res in summary.results:
        status = "PASS" if res.ok else ("TIMEOUT" if res.timed_out else f"FAIL(rc={res.returncode})")
        if res.ok:
            passed += 1
        else:
            failed += 1
        suffix = f" ({res.elapsed_s:.3f}s)" if show_timing else ""
        stream.write(f"[{status}] {res.name}{suffix}\n")
        if res.stdout:
            for line in res.stdout.splitlines():
                stream.write(f"  | {line}\n")
        if not res.ok:
            err_stream.write(f"SUITE FAILED: {res.name} status={status}\n")
            if res.stdout:
                err_stream.write(f"--- {res.name} stdout ---\n{res.stdout}")
                if not res.stdout.endswith("\n"):
                    err_stream.write("\n")
            if res.stderr:
                err_stream.write(f"--- {res.name} stderr ---\n{res.stderr}")
                if not res.stderr.endswith("\n"):
                    err_stream.write("\n")
    stream.write(
        f"host-check-runner: total={len(summary.results)} passed={passed} failed={failed} jobs={summary.jobs}\n"
    )


def run_suites(
    commands: Sequence[SuiteSpec | tuple | Sequence[str]],
    *,
    jobs: int | None = None,
    default_timeout: float = 60.0,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    stream: io.TextIOBase | None = None,
    err_stream: io.TextIOBase | None = None,
    show_timing: bool = True,
) -> RunSummary:
    """Execute suites with bounded concurrency and deterministic registration-order output."""
    specs = [_normalize_suite(item, default_timeout) for item in commands]
    worker_count = clamp_jobs(jobs, env=env)
    out_s = sys.stdout if stream is None else stream
    err_s = sys.stderr if err_stream is None else err_stream

    if not specs:
        summary = RunSummary(jobs=worker_count, results=())
        _format_report(summary, stream=out_s, err_stream=err_s, show_timing=show_timing)
        return summary

    if worker_count == 1 or len(specs) == 1:
        results = [_exec_one(spec, cwd=cwd, env=env) for spec in specs]
    else:
        ordered: list[SuiteResult | None] = [None] * len(specs)
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [(idx, pool.submit(_exec_one, spec, cwd=cwd, env=env)) for idx, spec in enumerate(specs)]
            for idx, fut in futures:
                ordered[idx] = fut.result()
        results = [r for r in ordered if r is not None]

    summary = RunSummary(jobs=worker_count, results=tuple(results))
    _format_report(summary, stream=out_s, err_stream=err_s, show_timing=show_timing)
    return summary


def run_suites_or_exit(
    commands: Sequence[SuiteSpec | tuple | Sequence[str]],
    *,
    jobs: int | None = None,
    default_timeout: float = 60.0,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    summary = run_suites(
        commands,
        jobs=jobs,
        default_timeout=default_timeout,
        cwd=cwd,
        env=env,
    )
    if not summary.ok:
        raise SystemExit(1)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run host regression scripts with controlled concurrency (max 3 workers)."
    )
    parser.add_argument("-j", "--jobs", type=int, default=None, help="Worker count (clamped to 1..3; default 2)")
    parser.add_argument("--timeout", type=float, default=60.0, help="Default per-suite timeout in seconds")
    parser.add_argument("scripts", nargs="+", help="Python test scripts to run")
    args = parser.parse_args(argv)
    specs = [SuiteSpec(name=Path(s).name, cmd=(sys.executable, s), timeout=args.timeout) for s in args.scripts]
    summary = run_suites(specs, jobs=args.jobs, default_timeout=args.timeout)
    return 0 if summary.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
