#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unit tests for tools/zizhan/mac/host_check_runner.py (UAT-63).

Uses lightweight ~10ms synthetic python3 -c child scripts only (never nests heavy suites).
"""
from __future__ import annotations

import io
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools/zizhan/mac"))

import host_check_runner as runner  # noqa: E402


class HostCheckRunnerTests(unittest.TestCase):
    def test_clamp_jobs_bounds_and_env(self) -> None:
        self.assertEqual(runner.MAX_JOBS, 3)
        self.assertEqual(runner.clamp_jobs(None, env={}), runner.DEFAULT_JOBS)
        self.assertEqual(runner.clamp_jobs(None, env={runner.ENV_JOBS_VAR: "1"}), 1)
        self.assertEqual(runner.clamp_jobs(None, env={runner.ENV_JOBS_VAR: "3"}), 3)
        self.assertEqual(runner.clamp_jobs(None, env={runner.ENV_JOBS_VAR: "8"}), 3)
        self.assertEqual(runner.clamp_jobs(None, env={runner.ENV_JOBS_VAR: "0"}), 1)
        self.assertEqual(runner.clamp_jobs(None, env={runner.ENV_JOBS_VAR: "bogus"}), runner.DEFAULT_JOBS)
        self.assertEqual(runner.clamp_jobs(8, env={}), 3)
        self.assertEqual(runner.clamp_jobs(-5, env={}), 1)
        self.assertEqual(runner.clamp_jobs(2, env={runner.ENV_JOBS_VAR: "1"}), 2)

    def test_deterministic_order_across_jobs_1_2_3(self) -> None:
        # Deliberately staggered delays so later suites finish before earlier ones under concurrency.
        specs = [
            runner.SuiteSpec("suite-0", (sys.executable, "-c", "import time; time.sleep(0.06); print('out-0')")),
            runner.SuiteSpec("suite-1", (sys.executable, "-c", "import time; time.sleep(0.01); print('out-1')")),
            runner.SuiteSpec("suite-2", (sys.executable, "-c", "import time; time.sleep(0.04); print('out-2')")),
            runner.SuiteSpec("suite-3", (sys.executable, "-c", "import time; time.sleep(0.005); print('out-3')")),
        ]
        outputs: dict[int, str] = {}
        for j in (1, 2, 3):
            out = io.StringIO()
            err = io.StringIO()
            summary = runner.run_suites(specs, jobs=j, default_timeout=10.0, stream=out, err_stream=err, show_timing=False)
            self.assertTrue(summary.ok)
            self.assertEqual(summary.jobs, j)
            self.assertEqual([r.name for r in summary.results], ["suite-0", "suite-1", "suite-2", "suite-3"])
            self.assertEqual(err.getvalue(), "")
            # Strip trailing `jobs=N` so we compare identical suite ordering and output body.
            lines = out.getvalue().splitlines()
            outputs[j] = "\n".join(lines[:-1])
            self.assertEqual(lines[-1], f"host-check-runner: total=4 passed=4 failed=0 jobs={j}")

        self.assertEqual(outputs[1], outputs[2])
        self.assertEqual(outputs[2], outputs[3])

    def test_jobs_8_hard_clamped_to_3_in_runtime(self) -> None:
        # Verify requested jobs=8 clamps both summary.jobs and active concurrent workers to <= 3.
        with tempfile.TemporaryDirectory(prefix="zizhan-runner-clamp-") as td:
            active_dir = Path(td)
            code = (
                "import os, pathlib, time\n"
                "d = pathlib.Path(os.environ['Z_ACT_DIR'])\n"
                "me = d / f'p-{os.getpid()}'\n"
                "me.write_text('1')\n"
                "time.sleep(0.05)\n"
                "n = len(list(d.glob('p-*')))\n"
                "me.unlink()\n"
                "print(n)\n"
            )
            specs = [
                runner.SuiteSpec(f"s-{i}", (sys.executable, "-c", code))
                for i in range(4)
            ]
            out = io.StringIO()
            err = io.StringIO()
            env = dict(**__import__("os").environ, Z_ACT_DIR=str(active_dir))
            summary = runner.run_suites(specs, jobs=8, default_timeout=10.0, env=env, stream=out, err_stream=err)
            self.assertTrue(summary.ok)
            self.assertEqual(summary.jobs, 3)
            peaks = [int(r.stdout.strip()) for r in summary.results]
            self.assertTrue(all(p <= 3 for p in peaks), f"observed concurrency > 3: {peaks}")

    def test_failure_reporting(self) -> None:
        specs = [
            runner.SuiteSpec("ok-suite", (sys.executable, "-c", "print('good')")),
            runner.SuiteSpec(
                "broken-suite",
                (sys.executable, "-c", "import sys; print('diag-out'); print('diag-err', file=sys.stderr); sys.exit(7)"),
            ),
        ]
        out = io.StringIO()
        err = io.StringIO()
        summary = runner.run_suites(specs, jobs=2, default_timeout=10.0, stream=out, err_stream=err)
        self.assertFalse(summary.ok)
        self.assertEqual(summary.failed_names, ("broken-suite",))
        self.assertIn("[PASS] ok-suite", out.getvalue())
        self.assertIn("[FAIL(rc=7)] broken-suite", out.getvalue())
        self.assertIn("SUITE FAILED: broken-suite", err.getvalue())
        self.assertIn("diag-out", err.getvalue())
        self.assertIn("diag-err", err.getvalue())

    def test_timeout_reporting_does_not_hang(self) -> None:
        specs = [
            runner.SuiteSpec("fast-suite", (sys.executable, "-c", "print('fast')"), timeout=5.0),
            runner.SuiteSpec("hung-suite", (sys.executable, "-c", "import time; time.sleep(5)"), timeout=0.2),
        ]
        out = io.StringIO()
        err = io.StringIO()
        summary = runner.run_suites(specs, jobs=2, default_timeout=5.0, stream=out, err_stream=err)
        self.assertFalse(summary.ok)
        self.assertEqual(summary.failed_names, ("hung-suite",))
        self.assertTrue(summary.results[1].timed_out)
        self.assertIn("[TIMEOUT] hung-suite", out.getvalue())
        self.assertIn("SUITE FAILED: hung-suite status=TIMEOUT", err.getvalue())


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(HostCheckRunnerTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print(f"host-check-runner: PASS ({result.testsRun} tests)")
