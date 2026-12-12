# SPDX-License-Identifier: BSD-2-Clause-Patent
"""zizhan Jetsam overrides for the 22H374 board memory policy (com.apple.jetsamproperties.J171/J172).

F-01 / F-03a evidence (12-02 attended klog, next-defaulton-attended-1202):
  * "process SBRendererServic [555] crossed memory high watermark (16 MB)" then
    JETSAM_REASON_MEMORY_PERPROCESSLIMIT while Control Center (brightness) closed: the stock
    XPCService InactiveHardMemoryLimit is 16 MB, sized for a 3 GB iPad whose renderer purges
    its GPU memory when inactive; here its GPU allocations stay resident (up to its 384 MiB
    window, ZizhanGpuWindows.h), so the stock limit can never be met.
  * "process com.apple.WebKit [398/599] crossed memory high watermark (300 MB)" during Safari
    video; the GPU process is both an XPCService (com.apple.WebKit.GPU) and a BrowserEngineKit
    extension (com.apple.web-browser-engine.gpu, GPUExtension.appex).
  * "process MediaRemoteUI [580/633] crossed memory high watermark (6 MB)" and
    "process InputUI [404] crossed memory high watermark (6 MB)", both killed. Their stock
    limits are Angel overrides (150 / 120 MB), but this port loads launch angels from
    /System/Library/LaunchDaemons (userland/build-ipados18.py jobs()), so launchd classifies
    them as daemons and applies the Daemon Global 6 MB fatal limit and 32-thread cap. Each
    angel's own Angel policy (Angel Global merged with its label) is mirrored into the Daemon
    section under the same label; an explicit Daemon entry is never replaced.

Limits only grow (an existing larger value or -1 = unlimited is kept). The machine has
9,983.94 MiB of managed RAM (U-04 Tier 1) instead of the J171's 3 GB.
"""
from __future__ import annotations

import plistlib
from pathlib import Path
from typing import Iterable

LIMIT_KEYS = (
    'ActiveSoftMemoryLimit', 'ActiveHardMemoryLimit',
    'InactiveSoftMemoryLimit', 'InactiveHardMemoryLimit',
)
# Angel Global keys that keep their meaning in the Daemon section.
ANGEL_POLICY_KEYS = LIMIT_KEYS + ('ThreadLimit', 'EnablePressuredExit', 'LogicalWritesLimit', 'JetsamPriority')

# (category, label) -> override. Values in MB, as the stock file.
# DU-52: sized for 10 GB managed RAM (U-04 Tier 1/2) + 5 heavy Safari tabs + Photos/Camera.
RENDER_OVERRIDES = {
    ('XPCService', 'com.apple.springboard.SBRendererService'): {
        'ActiveSoftMemoryLimit': 768, 'InactiveHardMemoryLimit': 512,
    },
    ('XPCService', 'com.apple.WebKit.GPU'): {
        'ActiveSoftMemoryLimit': 1536, 'InactiveHardMemoryLimit': 1536, 'ActiveHardMemoryLimit': -1,
        'JetsamPriority': 90,
    },
    ('XPCService', 'com.apple.WebKit.Networking'): {
        'ActiveSoftMemoryLimit': 384, 'InactiveHardMemoryLimit': 256,
    },
    ('Extension', 'com.apple.web-browser-engine.gpu'): {
        'ActiveSoftMemoryLimit': 1536, 'InactiveHardMemoryLimit': 1536, 'ActiveHardMemoryLimit': -1,
        'JetsamPriority': 90,
    },
    ('Extension', 'com.apple.web-browser-engine.networking'): {
        'ActiveSoftMemoryLimit': 384, 'InactiveHardMemoryLimit': 256,
    },
    ('XPCService', 'com.apple.photos.ImageConversionService'): {
        'ActiveSoftMemoryLimit': 512, 'InactiveHardMemoryLimit': 384,
    },
    ('Angel', 'com.apple.MediaRemoteUI'): {
        'ActiveSoftMemoryLimit': 300, 'InactiveSoftMemoryLimit': 300,
    },
    # DU-779 (DU-752): Stock Daemon Global 6 MB kills pkreporter during heavy multi-app scans;
    # 32/24 MB keeps extension telemetry noise-free with negligible RAM impact on 10 GB devices.
    ('Daemon', 'com.apple.pluginkit.pkreporter'): {
        'ActiveSoftMemoryLimit': 32, 'InactiveHardMemoryLimit': 24,
    },
}


def _section(v4: dict, category: str) -> dict:
    cat = v4.get(category)
    if not isinstance(cat, dict):
        cat = {}
        v4[category] = cat
    override = cat.get('Override')
    if not isinstance(override, dict):
        override = {}
        cat['Override'] = override
    return override


def _grow(old, new):
    """The larger limit; -1 (unlimited) always wins."""
    if not isinstance(old, int) or isinstance(old, bool):
        return new
    if old == -1 or new == -1:
        return -1
    return max(old, new)


def _merge_limits(entry: dict, spec: dict) -> dict:
    out = dict(entry)
    for key, value in spec.items():
        out[key] = _grow(out.get(key), value) if key in LIMIT_KEYS else out.get(key, value)
    return out


def angel_daemon_policy(angel_override: dict, label: str) -> dict:
    """The Angel policy of label (Angel Global + label entry) as a Daemon override entry.

    The Daemon Global InactiveHardMemoryLimit (6 MB, fatal) would otherwise still apply: the
    entry carries its own InactiveHardMemoryLimit, the larger of the angel's soft limits."""
    glob = angel_override.get('Global') if isinstance(angel_override.get('Global'), dict) else {}
    own = angel_override.get(label) if isinstance(angel_override.get(label), dict) else {}
    policy = {k: v for k, v in glob.items() if k in ANGEL_POLICY_KEYS}
    policy.update({k: v for k, v in own.items() if k in ANGEL_POLICY_KEYS})
    if 'InactiveHardMemoryLimit' not in policy:
        soft = [v for v in (policy.get('InactiveSoftMemoryLimit'), policy.get('ActiveSoftMemoryLimit'))
                if isinstance(v, int) and not isinstance(v, bool)]
        if soft:
            policy['InactiveHardMemoryLimit'] = -1 if -1 in soft else max(soft)
    return policy


def angel_labels(root: Path) -> set[str]:
    """Labels of the stock launch angels under root (System/Library/LaunchAngels).

    Both build paths (userland/build-ipados18.py jobs() and the jobs-refresh
    sync_refreshed_launchdaemons()) take their angel set from here, so a refreshed OS
    gets exactly the Daemon mirror a fresh build produces."""
    labels: set[str] = set()
    for f in sorted((Path(root) / 'System/Library/LaunchAngels').glob('*.plist')):
        try:
            angel = plistlib.loads(f.read_bytes().lstrip())
        except Exception:
            continue
        if isinstance(angel, dict):
            label = angel.get('Label', f.stem)
            labels.add(label if isinstance(label, str) and label else f.stem)
    return labels


def apply(jp: dict, angel_labels: Iterable[str] = ()) -> dict:
    """Apply the zizhan overrides to one parsed jetsamproperties plist in place; returns a report."""
    report = {'render': [], 'angels': []}
    if not isinstance(jp, dict):
        return report
    v4 = jp.get('Version4')
    if not isinstance(v4, dict):
        v4 = {}
        jp['Version4'] = v4
    for (category, label), spec in sorted(RENDER_OVERRIDES.items()):
        override = _section(v4, category)
        current = override.get(label) if isinstance(override.get(label), dict) else {}
        override[label] = _merge_limits(current, spec)
        report['render'].append(f'{category}/{label}')
    angel_override = _section(v4, 'Angel')
    daemon_override = _section(v4, 'Daemon')
    labels = {k for k in angel_override if k != 'Global'} | {str(x) for x in angel_labels if x}
    for label in sorted(labels):
        if label in daemon_override:
            continue
        policy = angel_daemon_policy(angel_override, label)
        if policy:
            daemon_override[label] = policy
            report['angels'].append(label)
    return report
