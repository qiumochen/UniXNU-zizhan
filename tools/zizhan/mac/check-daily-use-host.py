#!/usr/bin/env python3
"""Run zizhan thermal inventory and candidate-policy regressions without a phone."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_check_runner


def main(argv=None):
    jobs = host_check_runner.parse_jobs_arg(argv)
    suites = []
    for name in ("keyboard-scenario.py", "kmem-range-diagnostics.py", "load-command-padding.py", "adt-cpu-clusters.py", "hall-state.py", "hall-contract.py", "hall-probe.py", "slpi-preflight.py", "slpi-shared-resources.py", "slpi-transport.py", "slpi-transport-platform.py", "slpi-power.py", "slpi-cmd-db.py", "slpi-rpmh-batch.py", "rpmh-receipt.py", "statusbar-panel.py", "cs35l41-identity.py", "cs35l41-se15.py", "cs35l41-setup.py", "cs35l41-timing.py", "cs35l41-inputs.py", "cs35l41-load-plan.py", "cs35l41-ram-transfer.py", "cs35l41-ram.py", "cs35l41-coefficients.py", "cs35l41-run.py", "cs35l41-prm.py", "cs35l41-prm-platform.py", "cs35l41-tdm.py", "cs35l41-pcm.py", "cs35l41-graph.py", "cs35l41-tone48.py", "cs35l41-stream.py", "cs35l41-audio-abi.py", "cs35l41-service.py", "cs35l41-service-gate.py", "cs35l41-flow.py", "zizhan-audio-plugin.py", "thermal-policy.py", "display-power.py", "cs35l41-dma.py", "cs35l41-dma-map.py", "cs35l41-dma-platform.py", "cs35l41-memory.py", "cs35l41-write.py", "cs35l41-batch.py", "cs35l41-ring.py", "cs35l41-zero.py", "cs35l41-zero-platform.py", "cs35l41-tone.py", "cs35l41-tone-platform.py", "cs35l41-pulse.py", "cs35l41-data-pin.py", "cs35l41-wire-platform.py", "cs35l41-output.py", "cs35l41-tdm-inputs.py", "cs35l41-ram-adt.py", "cs35l41-init-plan.py", "ipcc-router.py", "ipcc-review.py", "thermal-inventory.py", "tsens-probe.py", "xnu-patch-format.py",
                 "power-inject.py", "volume-inject.py", "outer-touch.py", "display-power-s23.py", "wait-android.py", "usb-attach.py", "lan-rescue.py",
                 "bringup-policy.py",
                 "power-transaction.py",
                 "power-query.py", "power-inventory.py", "adsp-event-wait.py", "slpi-std.py", "slpi-sensors.py", "cs35l41-capture.py", "zizhan-mic-codec.py", "bt-hci-shim.py",
                 "scene-orient18.py", "battery-ui18.py", "qmi-loc.py", "cllocation18.py", "cam-isp.py", "cam-safety.py", "ufs-recovery.py", "zizhan-sleep.py", "ipa-install18.py", "avcapture18.py", "zizhan-cam-color.py", "cam-metal-isp.py",
                 "sheng-battmgr.py", "zizhan-haptics.py", "m3-standalone-preflight.py", "zizhan-debugd.py", "zctl-health.py", "video8-collect.py",
                 "p0-upstream-gpu.py", "assistant-prefs18.py", "zizhan-vpu-plan.py", "zizhan-vpu-decode.py", "zizhan-vpu-encode.py", "zizhan-vpu-service.py", "zizhan-vt-pv.py",
                 "panel-program.py", "panel-pool.py", "zc-fence-target.py", "adreno-span-collect.py", "display-owner.py", "dsi-command.py", "dsi-domain.py", "userland-policy-audit.py",
                 "service-policy.py", "fat.py", "zizhan-memory-map.py", "zizhan-memory-isphysmem.py"):
        suites.append(host_check_runner.SuiteSpec(name=name, cmd=(sys.executable, str(ROOT / "tools/zizhan/tests" / name)), timeout=120.0))
    for daily02_name in (
        "boot-packaging-guards.py",
        "jetsam-stage-policy.py",
        "bt-virt-open.py",
        "tz-wake-sync.py",
        "photos-proc-match.py",
        "zizhan-battery-policy.py",
        # Daily fix pack A (F-01 / F-03a / F-03b / F-06, 12-02 attended).
        "zizhan-gpu-windows.py",
        "zizhan-jetsam-render.py",
        "zizhan-audio-session18.py",
        # Gate A: zizhan_webkit_gpu_inject=0 runtime switch for the WebKit GPU injection.
        "zizhan-inject18.py",
        # 2026-12-06 attended wake/unlock crash guards (CoreBrightness telemetry & CoreMotion null device).
        "zizhan-cb-cm-guard18.py",
        # Phase 4/5/6/7 unified regression orchestrator, OS-trial idempotency, repo hygiene, ISP A/B, stock-cam rec, gyro/mag HID & klog-doctor gates.
        "daily-use-regression.py",
        "os-trial-idempotency.py",
        # Host Task #44: bounded adb/guard calls, atomic klog/dscsym state, hygiene rule.
        "os-trial-guard-timeouts.py",
        "klog-state.py",
        "dscsym-index.py",
        # Host Task #47: ASan/UBSan boundary regression of the five SpringBoard/backboardd userland headers.
        "userland-headers-asan.py",
        # Host Task #54: ASan/UBSan boundary regression of the five PongPower QCOM IPC/DSP/firmware headers.
        "pongpower-core-headers-asan.py",
        # Host Task #55: ASan/UBSan boundary regression of the seven NativeUfs/NativeRamBlock storage headers.
        "native-storage-headers-asan.py",
        # Host Task #56 (UAT-02): ASan/UBSan boundary regression of the pure-host PongWifi headers.
        "pongwifi-headers-asan.py",
        # Host Task #57 (UAT-03): ASan/UBSan boundary regression of the pure-host PongPower audio & amp headers.
        "pongpower-audio-amp-asan.py",
        "init-entitlement-gate.py",
        "repo-hygiene.py",
        "zizhan-isp-ab-compare.py",
        "stock-camera18.py",
        "sw-avmux18.py",
        "hid-gyro-mag.py",
        "static-audit-shorten.py",
        "mac-tooling-resilience.py",
        "usbkick-companion.py",
        "compat-suite-routes.py",
        "zizhan-keychain18.py",
        "userland-c-runtime-audit.py",
        "userland-audio-debugd-audit.py",
        "userland-bt-settings-audit.py",
        "userland-init-snapshot-audio-audit.py",
        "run-soak60.py",
        "sysctl-no-eagain.py",
        "zizhan-apns-proto.py",
        "zizhan-notify-relay.py",
        "run-wave-phase43.py",
        "run-wave-vrr10.py",
        "run-wave-gyromag2.py",
        "run-wave-defaulton-smoke.py",
        "daily-profile-defaults.py",
        "zizhan-bootshim-policy.py",
        "zizhan-esp-stage.py",
        "esp-sync.py",
        "fastbootd-rescue.py",
        "reboot-to-ipados.py",
        "build-m4-dualboot.py",
        "build-m4-slice-shell.py",
        "run-wave-outer-o2.py",
        "run-wave-outer-o3.py",
        "run-wave-o2-soak.py",
        "run-wave-cam-burst-photos.py",
        "run-wave-tier2-apps15.py",
        "run-wave-obs15-16.py",
        "run-wave-delivery-gate.py",
        "zizhan-audio-timeline.py",
        "zizhan-delivery-gate-audit.py",
        "obs11-camera-grader.py",
        "post-replug-orchestrator.py",
        "glink-rx-done-retry.py",
        "phase61-audit.py",
        "phase62-audit.py",
        "phase63-audit.py",
        "phase64-audit.py",
        "phase65-audit.py",
        "phase66-audit.py",
        "phase67-audit.py",
        "xnu-patch-safety-audit.py",
        "armdt-platform-headers-asan.py",
        "host-check-runner.py",
        "work-cleanup-audit.py",
        "unixnu-board-recipe-compat.py",
        "zizhan-cam-softisp-v3.py",
        "zizhan-cam-cci-pm8008-faults.py",
        "run-wave-photos-edit.py",
        "service-policy18.py",
        "pongwifi-batch-plan.py",
        "run-wave-cc30-stress.py",
        "run-wave-audio30-safari12.py",
        "run-wave-core5-perf-bench.py",
        "run-wave-apps-deep-net10.py",
        "run-wave-m4-slice-rehearsal.py",
        "run-wave-cam-orient4-avmux3m.py",
        "run-wave-ipad-multitask-pip-kb-fold25.py",
        "run-wave-vpu-mic-bt-thermal.py",
        "run-wave-ipa-batch-sideload.py",
        "run-wave-typec-cc-probe.py",
        "run-wave-vrr60-standby120.py",
        "no-fastboot-self-heal.py",
        "esp-boot.py",
        "build-m4-esp-aprime.py",
        "m4-bootb-rollout.py",
        # PR #102: cross-platform zero-private-input tests & zero-cooldown queue orchestrator.
        "camcc.py",
        "cci.py",
        "lid-policy.py",
        "pm8008.py",
        "perf02a-p0-wins.py",
        "perf02b-boot-power.py",
        "pong-metal-alloc-account-frontend.py",
        "run-zero-cooldown-queue.py",
    ):
        suites.append(host_check_runner.SuiteSpec(name=daily02_name, cmd=(sys.executable, str(ROOT / "tools/zizhan/tests" / daily02_name)), timeout=120.0))
    suites.append(host_check_runner.SuiteSpec(name="check-infra-app-host.py", cmd=(sys.executable, str(ROOT / "tools/zizhan/mac/check-infra-app-host.py")), timeout=180.0))
    host_check_runner.run_suites_or_exit(suites, jobs=jobs, default_timeout=120.0)


if __name__ == "__main__":
    main()
