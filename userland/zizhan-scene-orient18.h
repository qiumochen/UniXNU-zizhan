/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef ZIZHAN_SCENE_ORIENT18_H
#define ZIZHAN_SCENE_ORIENT18_H

/* Pure-C cold-launch initial orientation policy for SBDeviceApplicationSceneHandle.
 *
 * In 22H374 SpringBoard, -[SBDeviceApplicationSceneHandle _modifyApplicationSceneSettings:fromRequestContext:entity:]
 * looks up its TRAParticipant via SBTraitsSceneParticipantManager; on initial cold scene creation ([self sceneIfExists] == nil),
 * the switcher has not registered the participant yet, so the fallback path leaves settings.interfaceOrientation at 1
 * (UIInterfaceOrientationPortrait, 1080x958 sideways on Mix Fold 2's scanout) for Frame 0 before diffing 1 -> 4.
 *
 * Seed initial settings ONLY when scene_exists == 0, honoring SBOrientationLockManager first (when user_locked),
 * then SpringBoard's activeInterfaceOrientation, and strictly respecting _mainSceneSupportsInterfaceOrientation:. */
#include <string.h>

/* Map an Info.plist UISupportedInterfaceOrientations string to its UIInterfaceOrientationMask bit. */
static inline unsigned long zizhan_orient_mask_from_name(const char *name)
{
    if (!name) {
        return 0;
    }
    if (!strcmp(name, "UIInterfaceOrientationPortrait")) {
        return 1UL << 1;
    }
    if (!strcmp(name, "UIInterfaceOrientationPortraitUpsideDown")) {
        return 1UL << 2;
    }
    if (!strcmp(name, "UIInterfaceOrientationLandscapeRight")) {
        return 1UL << 3;
    }
    if (!strcmp(name, "UIInterfaceOrientationLandscapeLeft")) {
        return 1UL << 4;
    }
    return 0;
}

/* Compute effective cold-launch supported orientation mask on iPad identity before the app's
 * first uiClientSettings arrives:
 * - Classic apps or non-Pad idioms keep orig_mask unchanged.
 * - If Info.plist has UISupportedInterfaceOrientations~ipad (ipad_plist_mask != 0), union it in
 *   while client_mask == 0 (fixes FBSApplicationInfo returning 0x2 from ~iphone before launch).
 * - If a modern scene-manifest iPad app omits both ~ipad and base keys (orig_mask == 0 && !has_any_plist_key),
 *   default to 0x1e (all 4 orientations) until uiClientSettings arrives. */
static inline unsigned long zizhan_effective_pad_orient_mask(int is_pad_idiom, int is_classic,
                                                             int has_client_settings,
                                                             unsigned long orig_mask,
                                                             unsigned long ipad_plist_mask,
                                                             int has_any_plist_key)
{
    if (!is_pad_idiom || is_classic || has_client_settings) {
        return orig_mask;
    }
    if (ipad_plist_mask != 0) {
        return orig_mask | ipad_plist_mask;
    }
    if (orig_mask == 0 && !has_any_plist_key) {
        return 0x1eUL;
    }
    return orig_mask;
}

static inline long zizhan_scene_orient_candidate(int enabled, int scene_exists,
                                                 int user_locked, long lock_orient,
                                                 long active_orient)
{
    if (!enabled || scene_exists) {
        return 0;
    }
    if (user_locked && lock_orient >= 1 && lock_orient <= 4) {
        return lock_orient;
    }
    if (active_orient >= 1 && active_orient <= 4) {
        return active_orient;
    }
    return 0;
}

static inline long zizhan_scene_orient_apply(long candidate, long current_orient,
                                             int scene_supports_candidate)
{
    if (candidate < 1 || candidate > 4 || !scene_supports_candidate || candidate == current_orient) {
        return 0;
    }
    return candidate;
}

/* Override SBDeviceApplicationSceneHandle defaultInterfaceOrientation / _launchingInterfaceOrientationForOrientation:
 * on cold launch (current_live_orient == 0) so SpringBoard's zoom-in placeholder container and SBHomeGrabberView
 * ("小白条") start directly at the locked/active upright orientation instead of flashing 1 (left edge / sideways). */
static inline long zizhan_scene_launch_orient_override(int enabled, long current_live_orient,
                                                       long orig_orient, int user_locked,
                                                       long lock_orient, long active_orient,
                                                       int scene_supports_candidate)
{
    if (!enabled || current_live_orient != 0) {
        return orig_orient;
    }
    long cand = zizhan_scene_orient_candidate(1, 0, user_locked, lock_orient, active_orient);
    if (cand >= 1 && cand <= 4 && scene_supports_candidate) {
        return cand;
    }
    return orig_orient;
}

/* OUTER-04: Pure-C state machine for folded outer-cover portrait lock in SpringBoard.
 * The 6.56" outer AMOLED scans out natively upright portrait (UIInterfaceOrientationPortrait = 1),
 * whereas the 8.02" inner OLED uses UIInterfaceOrientationLandscapeLeft (4) when held upright.
 *
 * Returns:
 *   1       = lock to UIInterfaceOrientationPortrait (1) while folded
 *  -1       = unlock (restore free 4-way IMU auto-rotation on unfold)
 *   11..14  = restore pre-existing manual user orientation lock (action - 10) on unfold
 *   0       = no action needed */
static inline int zizhan_cover_orient_lock_step(int enabled, int lid_closed,
                                                int *was_closed_io, int *saved_state_io,
                                                int currently_user_locked, long current_lock_orient)
{
    if (!enabled || !was_closed_io || !saved_state_io) {
        return 0;
    }
    const int prev = *was_closed_io;
    *was_closed_io = lid_closed ? 1 : 0;
    if (lid_closed) {
        if (!prev) {
            if (currently_user_locked && current_lock_orient >= 1 && current_lock_orient <= 4) {
                *saved_state_io = (int)(10 + current_lock_orient);
            } else {
                *saved_state_io = 1;
            }
            return (currently_user_locked && current_lock_orient == 1) ? 0 : 1;
        }
        if (*saved_state_io != 0 && (!currently_user_locked || current_lock_orient != 1)) {
            return 1;
        }
        return 0;
    }
    if (prev && *saved_state_io != 0) {
        const int saved = *saved_state_io;
        *saved_state_io = 0;
        if (saved >= 11 && saved <= 14) {
            return (currently_user_locked && current_lock_orient == (saved - 10)) ? 0 : saved;
        }
        return currently_user_locked ? -1 : 0;
    }
    return 0;
}

/* OBS-15 (15-A): Persistent fold-lock marker & one-shot boot self-heal paths.
 * When cover_orient_lock_watch() locks orientation 1 (Portrait) for the folded cover screen,
 * SpringBoard persists that lock in preferences. If the device later cold-boots unfolded,
 * memory state (was_closed=0, saved_state=0) would never unlock it, stranding the unfolded
 * inner display sideways at wori=1 (1080x958). */
#define ZIZHAN_FOLD_ORIENT_LOCK_FLAG "/private/var/mobile/Library/Preferences/com.zizhan.fold_orient_lock.flag"
#define ZIZHAN_FOLD_LOCK1_CLEANED_FLAG "/private/var/mobile/Library/Preferences/.zizhan_fold_lock1_cleaned"
#ifndef ZIZHAN_HID_LAST_TILTED_NOTIFY
#define ZIZHAN_HID_LAST_TILTED_NOTIFY "dev.unixnu.zizhan.hid_last_tilted_ori"
#endif
#ifndef ZIZHAN_SB_REASSERT_ORIENT_NOTIFY
#define ZIZHAN_SB_REASSERT_ORIENT_NOTIFY "dev.unixnu.zizhan.sb_reassert_orient"
#endif

/* Decide boot-time self-heal action on the first unfolded poll (lid_closed == 0):
 *  -1 = call [SBOrientationLockManager unlock], unlink fold flag, and create cleaned marker
 *   2 = unlink stale fold flag & ensure cleaned marker (do not disturb user's manual lock)
 *   1 = create cleaned marker only (one-shot migration complete, no unlock needed)
 *   0 = no action (disabled, folded, or already clean) */
static inline int zizhan_cover_orient_boot_heal_action(int enabled, int lid_closed,
                                                       int currently_user_locked,
                                                       long current_lock_orient,
                                                       int has_fold_flag,
                                                       int has_cleaned_flag)
{
    if (!enabled || lid_closed) {
        return 0;
    }
    if (currently_user_locked && current_lock_orient == 1L) {
        if (has_fold_flag || !has_cleaned_flag) {
            return -1;
        }
        return 0;
    }
    if (has_fold_flag) {
        return 2;
    }
    if (!has_cleaned_flag) {
        return 1;
    }
    return 0;
}

/* Phase 101A (OBS-15): Decide whether SpringBoard's activeInterfaceOrientation should be
 * synchronized to eliminate cold-boot wori=1 sideways lock-in or device/home vs active
 * 90-deg split-brain (e.g. SBHomeScreenWindow=4 while activeInterfaceOrientation=1).
 *
 * Returns target orientation 1..4 to pass to SpringBoard noteInterfaceOrientationChanged:,
 * or 0 if no sync is needed. Never overrides folded outer screen or user orientation lock. */
static inline long zizhan_sb_orient_sync_target(int enabled,
                                                int lid_closed,
                                                int is_user_locked,
                                                long dev_ori,
                                                long active_ori,
                                                long home_win_ori,
                                                int home_win_visible,
                                                int boot_seed_done)
{
    if (!enabled || lid_closed != 0 || is_user_locked != 0) {
        return 0;
    }
    if (home_win_visible && home_win_ori >= 1 && home_win_ori <= 4 &&
        active_ori >= 1 && active_ori <= 4 && home_win_ori != active_ori) {
        return home_win_ori;
    }
    if (home_win_visible && dev_ori >= 1 && dev_ori <= 4 &&
        active_ori >= 1 && active_ori <= 4 && dev_ori != active_ori) {
        return dev_ori;
    }
    if (!boot_seed_done && active_ori == 1L &&
        (dev_ori == 0L || dev_ori == 4L || dev_ori == 5L || dev_ori == -1L)) {
        return 4L;
    }
    return 0;
}

/* Phase 102 (OBS-15): Reconcile dropped 22H374 SBTraitsEmbeddedDisplayPipelineManager orientation
 * transitions (e.g. when active touch / Spotlight / CC deferred a 1..4 tilt transition right before
 * touchd entered FaceUp=5, stranding SpringBoard sideways at wori=1/2) and window-tree split-brain
 * against touchd's last tilted gravity orientation (1..4).
 *
 * Returns target orientation 1..4 for touchd to re-assert via 5 -> 60ms -> target, or 0 when clean.
 * Never fires while folded, user-locked, presenting Control Center, or when a foreground app covers
 * the Home Screen (respecting portrait-only / app-specific orientation masks). */
static inline long zizhan_sb_reassert_target_orient(int enabled,
                                                    int lid_closed,
                                                    int is_user_locked,
                                                    long cc_state,
                                                    long active_ori,
                                                    long home_win_ori,
                                                    int home_win_visible,
                                                    long sb_win_ori,
                                                    long hid_last_tilted_ori,
                                                    int boot_seed_done)
{
    if (!enabled || lid_closed != 0 || is_user_locked != 0 || cc_state > 0L) {
        return 0L;
    }
    if (!home_win_visible && boot_seed_done) {
        if (active_ori >= 1L && active_ori <= 4L &&
            sb_win_ori >= 1L && sb_win_ori <= 4L &&
            sb_win_ori != active_ori) {
            return active_ori;
        }
        return 0L;
    }
    long want_ori = 0L;
    if (hid_last_tilted_ori >= 1L && hid_last_tilted_ori <= 4L) {
        want_ori = hid_last_tilted_ori;
    } else if (!boot_seed_done) {
        want_ori = 4L;
    } else if (home_win_visible && home_win_ori >= 1L && home_win_ori <= 4L) {
        want_ori = home_win_ori;
    } else {
        want_ori = active_ori;
    }
    if (want_ori < 1L || want_ori > 4L) {
        return 0L;
    }
    if (active_ori != want_ori) {
        return want_ori;
    }
    if (home_win_visible && home_win_ori >= 1L && home_win_ori <= 4L && home_win_ori != want_ori) {
        return want_ori;
    }
    if (sb_win_ori >= 1L && sb_win_ori <= 4L && sb_win_ori != want_ori) {
        return want_ori;
    }
    return 0L;
}

/* Phase 101A (OBS-14 alignment): Effective supported interface orientation mask for
 * bili-universal on unfolded wide inner screen. Unfolded upright is wori=4 (0x10UL) and
 * free 4-way rotation is 0x1eUL; only explicit zizhan_bili_legacy_wori1=1 forces 0x2UL. */
static inline unsigned long zizhan_bili_effective_orient_mask(unsigned long orig_mask,
                                                              int wide_inner,
                                                              int legacy_wori1)
{
    if (!wide_inner) {
        return orig_mask;
    }
    if (legacy_wori1) {
        return 0x2UL;
    }
    return (orig_mask != 0UL ? orig_mask : 0x1eUL) | 0x1eUL;
}

/* Phase 101F (OBS-14): Suppress bili-universal landscape-only (0x18UL) geometry update
 * requests that exclude Portrait/UpsideDown (0x06UL) on the wide unfolded inner panel.
 * Prevents 90-degree sideways twist from wori=1/2 to wori=3 while keeping wori=4 upright
 * and free 4-way 0x1eUL gravity rotation intact. */
static inline int zizhan_bili_should_suppress_geom_mask(unsigned long mask, int on_wide_inner)
{
    return (on_wide_inner != 0 && (mask & 0x06UL) == 0UL && (mask & 0x18UL) != 0UL) ? 1 : 0;
}

#endif
