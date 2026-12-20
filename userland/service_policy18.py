"""Explicit zizhan 22H374 service selection and opt-in telemetry throttle policy, separate from runtime readiness."""
import hashlib
import json
from pathlib import Path
import re

FORMAT = "zizhan-22h374-service-policy-v1"
REQUIRED_KEYS = frozenset({"format", "name", "build", "excluded_jobs"})
OPTIONAL_KEYS = frozenset({"throttled_jobs"})
MIN_THROTTLE_INTERVAL = 10
MAX_THROTTLE_INTERVAL = 86400

# Core UI, app-launch, storage, network, and audio daemons required by the 18 stock apps and 100 third-party apps.
# Throttling or disabling these daemons via `throttled_jobs` is unconditionally rejected.
PROTECTED_CORE_LABELS = frozenset({
    "com.apple.SpringBoard",
    "com.apple.backboardd",
    "com.apple.runningboardd",
    "com.apple.lsd",
    "com.apple.installd",
    "com.apple.containermanagerd",
    "com.apple.containermanagerd.system",
    "com.apple.mobile.usermanagerd",
    "com.apple.mobilegestalt.xpc",
    "com.apple.notifyd",
    "com.apple.cfprefsd.xpc.daemon",
    "com.apple.cfprefsd.xpc.daemon.system",
    "com.apple.distnoted.xpc.daemon",
    "com.apple.logd",
    "com.apple.powerd",
    "com.apple.configd",
    "com.apple.wifid",
    "com.apple.audiomxd",
    "com.apple.pluginkit.pkd",
    "com.apple.iconservices.iconservicesagent",
    "com.apple.securityd",
    "com.apple.trustd",
    "com.apple.nsurlsessiond",
})

# UAT-43: Empirical opt-in throttle profile derived from gate9/gate10/wave-* klog triage.
# Preserves MachServices registrations (never deletes the job) while raising ThrottleInterval to 300s
# to suppress repeated 10s SIGSEGV respawn churn without impacting any foreground or third-party app.
TELEMETRY_BG_THROTTLE_PROFILE = {
    "com.apple.analyticsd": {
        "throttle_interval": 300,
        "reason": "non-blocking Apple telemetry daemon hits SIGSEGV after Wi-Fi/NTP/commcenter lookup; throttle respawn while preserving MachServices",
    },
    "com.apple.audioanalyticsd": {
        "throttle_interval": 300,
        "reason": "non-blocking Apple audio telemetry daemon; throttle respawn while preserving MachServices",
    },
    "com.apple.osanalyticshelper": {
        "throttle_interval": 300,
        "reason": "non-blocking OS analytics log helper; throttle respawn while preserving MachServices",
    },
}

# One-shot hardware-calibration jobs that exit(1) cleanly once at boot when Apple-only factory partitions
# (e.g. FDR) are absent; they do not crash-loop and do not require exclusion or throttling.
HARMLESS_ONESHOT_LABELS = frozenset({
    "com.apple.iomfb_fdr_loader",
})

_LABEL_RE = re.compile(r"[A-Za-z0-9_.-]+")


def _valid_label(label):
    return isinstance(label, str) and bool(_LABEL_RE.fullmatch(label))


def _validate_throttled_jobs(throttled):
    if not isinstance(throttled, dict):
        raise ValueError("throttled_jobs must be a mapping")
    for label, cfg in throttled.items():
        if not _valid_label(label):
            raise ValueError(f"Invalid throttled job label: {label!r}")
        if label in PROTECTED_CORE_LABELS:
            raise ValueError(f"Refusing to throttle protected core daemon: {label}")
        if not isinstance(cfg, dict) or set(cfg) != {"throttle_interval", "reason"}:
            raise ValueError(f"Throttled job {label} needs throttle_interval and reason")
        interval = cfg["throttle_interval"]
        reason = cfg["reason"]
        if (isinstance(interval, bool) or not isinstance(interval, int) or
                interval < MIN_THROTTLE_INTERVAL or interval > MAX_THROTTLE_INTERVAL):
            raise ValueError(
                f"throttle_interval for {label} must be int in [{MIN_THROTTLE_INTERVAL}, {MAX_THROTTLE_INTERVAL}]"
            )
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Throttled job {label} needs a nonempty reason")


def validate(policy):
    if (not isinstance(policy, dict) or
            not REQUIRED_KEYS.issubset(policy.keys()) or
            not set(policy.keys()).issubset(REQUIRED_KEYS | OPTIONAL_KEYS) or
            policy["format"] != FORMAT or policy["build"] != "22H374" or
            not isinstance(policy["name"], str) or not policy["name"] or
            not isinstance(policy["excluded_jobs"], dict)):
        raise ValueError("Invalid zizhan 22H374 service policy")
    for label, reason in policy["excluded_jobs"].items():
        if (not _valid_label(label) or
                not isinstance(reason, str) or not reason):
            raise ValueError("Service exclusions need a label and a nonempty reason")
    if "throttled_jobs" in policy:
        _validate_throttled_jobs(policy["throttled_jobs"])
    return policy


def resolve(path, defaults, previous=None):
    if path is not None:
        return validate(json.loads(Path(path).read_text()))
    if previous is not None:
        return validate(previous)
    return validate(dict(format=FORMAT, name="legacy-default-exclusions",
                         build="22H374", excluded_jobs=dict(defaults)))


def with_telemetry_throttles(policy, overrides=None, *, name=None):
    """Return a validated copy of `policy` with opt-in non-blocking telemetry daemon throttling enabled."""
    base = validate(policy)
    merged = {k: dict(v) for k, v in base.get("throttled_jobs", {}).items()}
    for label, cfg in TELEMETRY_BG_THROTTLE_PROFILE.items():
        merged.setdefault(label, dict(cfg))
    if overrides:
        for label, cfg in overrides.items():
            merged[label] = dict(cfg)
    out = dict(base)
    if name:
        out["name"] = name
    out["throttled_jobs"] = merged
    return validate(out)


def apply_throttle_policy(job, policy):
    """Raise `job['ThrottleInterval']` per `policy['throttled_jobs']` without removing the job or MachServices."""
    if not isinstance(job, dict) or not isinstance(policy, dict):
        return None
    throttled = policy.get("throttled_jobs")
    if not isinstance(throttled, dict):
        return None
    label = job.get("Label")
    cfg = throttled.get(label)
    if not isinstance(cfg, dict):
        return None
    desired = int(cfg["throttle_interval"])
    existing = job.get("ThrottleInterval")
    if isinstance(existing, int) and not isinstance(existing, bool) and existing >= desired:
        return None
    job["ThrottleInterval"] = desired
    return {
        "key": "ThrottleInterval",
        "value": desired,
        "previous": existing,
        "reason": cfg["reason"],
    }


def evaluate_daemon_exits(events):
    """Classify observed launchd daemon exits into throttle candidates, harmless one-shots, or protected core."""
    counts = {}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        label = str(ev.get("label") or "").strip()
        reason = str(ev.get("reason") or "unknown").strip()
        if not label:
            continue
        slot = counts.setdefault(label, {"total": 0, "reasons": {}})
        slot["total"] += 1
        slot["reasons"][reason] = slot["reasons"].get(reason, 0) + 1

    evaluated = {}
    for label, info in sorted(counts.items()):
        if label in PROTECTED_CORE_LABELS:
            action = "protected_core_do_not_throttle"
            recommended_interval = None
        elif label in TELEMETRY_BG_THROTTLE_PROFILE:
            action = "throttle_keep_service"
            recommended_interval = TELEMETRY_BG_THROTTLE_PROFILE[label]["throttle_interval"]
        elif label in HARMLESS_ONESHOT_LABELS:
            action = "ignore_harmless_oneshot"
            recommended_interval = None
        else:
            action = "investigate_before_policy_change"
            recommended_interval = None
        evaluated[label] = {
            "total": info["total"],
            "reasons": info["reasons"],
            "action": action,
            "recommended_throttle_interval": recommended_interval,
        }
    return evaluated


def identity(policy):
    return hashlib.sha256(json.dumps(validate(policy), sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()
