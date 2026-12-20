/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdio.h>
#include "zizhan-scene-orient18.h"
#include "zizhan-cc-fix18.h"

int main(void)
{
    /* 1. Rotation-locked to upright (wori=4): cold launch seeds 4 when initial settings had 1. */
    long cand = zizhan_scene_orient_candidate(1, 0, 1, 4, 1);
    assert(cand == 4);
    assert(zizhan_scene_orient_apply(cand, 1, 1) == 4);

    /* 2. Already existing live scene (scene_exists == 1): never override live scene transitions. */
    assert(zizhan_scene_orient_candidate(1, 1, 1, 4, 4) == 0);

    /* 3. Disabled via zizhan_scene_orient=0: leaves native behavior untouched. */
    assert(zizhan_scene_orient_candidate(0, 0, 1, 4, 4) == 0);

    /* 4. Unlocked, SpringBoard activeInterfaceOrientation is 4 (upright) or 3 (upside-down): seeds active. */
    assert(zizhan_scene_orient_candidate(1, 0, 0, 0, 4) == 4);
    assert(zizhan_scene_orient_apply(4, 1, 1) == 4);
    assert(zizhan_scene_orient_candidate(1, 0, 0, 0, 3) == 3);
    assert(zizhan_scene_orient_apply(3, 1, 1) == 3);

    /* 5. App does not support candidate orientation (e.g. portrait-only app): respected, returns 0. */
    assert(zizhan_scene_orient_apply(4, 1, 0) == 0);

    /* 6. Initial settings already match candidate: returns 0 (no redundant mutation). */
    assert(zizhan_scene_orient_apply(4, 4, 1) == 0);

    /* 7. Out-of-range lock falls back to valid active orientation; out-of-range active returns 0. */
    assert(zizhan_scene_orient_candidate(1, 0, 1, 0, 2) == 2);
    assert(zizhan_scene_orient_candidate(1, 0, 0, 0, 0) == 0);
    assert(zizhan_scene_orient_candidate(1, 0, 1, 9, 5) == 0);

    /* 8. UISupportedInterfaceOrientations~ipad mask resolution before uiClientSettings arrives. */
    unsigned long pad4 = zizhan_orient_mask_from_name("UIInterfaceOrientationPortrait") |
                         zizhan_orient_mask_from_name("UIInterfaceOrientationPortraitUpsideDown") |
                         zizhan_orient_mask_from_name("UIInterfaceOrientationLandscapeLeft") |
                         zizhan_orient_mask_from_name("UIInterfaceOrientationLandscapeRight");
    assert(pad4 == 0x1eUL);
    assert(zizhan_orient_mask_from_name("Unknown") == 0);
    /* Preferences before Frame 0: orig_mask=0x2 (~iphone), ipad_plist_mask=0x1e -> 0x1e. */
    assert(zizhan_effective_pad_orient_mask(1, 0, 0, 0x2UL, pad4, 1) == 0x1eUL);
    /* Portrait-only iPad app: ipad_plist_mask=0x2 -> stays 0x2 (never forced landscape). */
    assert(zizhan_effective_pad_orient_mask(1, 0, 0, 0x2UL, 0x2UL, 1) == 0x2UL);
    /* Classic iPhone app on iPad: keeps orig_mask=0x2 even if ipad_plist_mask were set. */
    assert(zizhan_effective_pad_orient_mask(1, 1, 0, 0x2UL, 0x1eUL, 1) == 0x2UL);
    /* Once uiClientSettings arrives, defer 100% to live scene client settings (orig_mask). */
    assert(zizhan_effective_pad_orient_mask(1, 0, 1, 0x2UL, 0x1eUL, 1) == 0x2UL);
    /* Scene-manifest iPad app with no Info.plist orientation keys: 0 -> 0x1e before client settings. */
    assert(zizhan_effective_pad_orient_mask(1, 0, 0, 0UL, 0UL, 0) == 0x1eUL);

    /* 9. Cold-launch placeholder & SBHomeGrabberView container orientation override (Preferences / FaceTime). */
    assert(zizhan_scene_launch_orient_override(1, 0, 1, 1, 4, 4, 1) == 4);
    assert(zizhan_scene_launch_orient_override(1, 0, 1, 0, 0, 4, 1) == 4);
    /* Live scene (current_live_orient != 0) or unsupported candidate keeps orig_orient untouched. */
    assert(zizhan_scene_launch_orient_override(1, 4, 1, 1, 4, 4, 1) == 1);
    assert(zizhan_scene_launch_orient_override(1, 0, 1, 1, 4, 4, 0) == 1);
    assert(zizhan_scene_launch_orient_override(0, 0, 1, 1, 4, 4, 1) == 1);

    /* 10. OUTER-04 folded outer-cover portrait lock & unfold restore state machine. */
    int was_closed = 0, saved_state = 0;
    /* Unfolded unlocked -> fold closed: locks to Portrait (1), records saved_state=1 */
    assert(zizhan_cover_orient_lock_step(1, 1, &was_closed, &saved_state, 0, 0) == 1);
    assert(was_closed == 1 && saved_state == 1);
    /* Staying folded while locked to 1: no redundant lock call */
    assert(zizhan_cover_orient_lock_step(1, 1, &was_closed, &saved_state, 1, 1) == 0);
    /* If lock drifted while folded, re-enforce Portrait (1) */
    assert(zizhan_cover_orient_lock_step(1, 1, &was_closed, &saved_state, 0, 0) == 1);
    /* Unfold: restores free IMU orientation (-1 = unlock) and clears saved_state */
    assert(zizhan_cover_orient_lock_step(1, 0, &was_closed, &saved_state, 1, 1) == -1);
    assert(was_closed == 0 && saved_state == 0);

    /* User manually locked to LandscapeRight (4) before folding -> fold locks to 1, unfold restores 14 (lock:4) */
    assert(zizhan_cover_orient_lock_step(1, 1, &was_closed, &saved_state, 1, 4) == 1);
    assert(saved_state == 14);
    assert(zizhan_cover_orient_lock_step(1, 0, &was_closed, &saved_state, 1, 1) == 14);
    assert(saved_state == 0);
    /* Subsequent unfolded polls remain idempotent (0) while user lock 4 stays active */
    assert(zizhan_cover_orient_lock_step(1, 0, &was_closed, &saved_state, 1, 4) == 0);

    /* Cold boot with phone already folded (was_closed=0, closed=1, SpringBoard initially unlocked):
     * immediately locks Portrait (1), and later unfolding restores free IMU rotation (-1). */
    was_closed = 0;
    saved_state = 0;
    assert(zizhan_cover_orient_lock_step(1, 1, &was_closed, &saved_state, 0, 0) == 1);
    assert(was_closed == 1 && saved_state == 1);
    assert(zizhan_cover_orient_lock_step(1, 0, &was_closed, &saved_state, 1, 1) == -1);
    assert(was_closed == 0 && saved_state == 0);

    /* 11. OBS-15 (15-A): Persistent fold lock_ori=1 boot self-heal & one-shot migration. */
    /* Stale fold_orient_lock.flag present on unfolded boot with lock_ori=1 -> unlock (-1) */
    assert(zizhan_cover_orient_boot_heal_action(1, 0, 1, 1, 1, 1) == -1);
    /* Legacy root-64g.img lock_ori=1 before cleaned flag exists -> one-shot migration unlock (-1) */
    assert(zizhan_cover_orient_boot_heal_action(1, 0, 1, 1, 0, 0) == -1);
    /* After cleaned flag exists & no fold flag, user's deliberate manual lock_ori=1 is preserved (0) */
    assert(zizhan_cover_orient_boot_heal_action(1, 0, 1, 1, 0, 1) == 0);
    /* User manually locked to wori=4 with stale fold flag -> clear flag only (2), never unlock user */
    assert(zizhan_cover_orient_boot_heal_action(1, 0, 1, 4, 1, 0) == 2);
    /* Clean unlocked boot before cleaned flag exists -> drop cleaned marker (1) */
    assert(zizhan_cover_orient_boot_heal_action(1, 0, 0, 0, 0, 0) == 1);
    /* Clean unlocked boot after cleaned flag exists -> no-op (0) */
    assert(zizhan_cover_orient_boot_heal_action(1, 0, 0, 0, 0, 1) == 0);
    /* Folded boot or rollback switch zizhan_unlock_fold_ori=0 -> no-op (0) */
    assert(zizhan_cover_orient_boot_heal_action(1, 1, 1, 1, 1, 0) == 0);
    assert(zizhan_cover_orient_boot_heal_action(0, 0, 1, 1, 1, 0) == 0);

    /* 12. OBS-16: Control Center first-pull prewarm, continuation guard & container repair machine. */
    assert(zizhan_cc_should_prewarm(1, 0, 0) == 1);
    assert(zizhan_cc_should_prewarm(1, 1, 0) == 0);
    assert(zizhan_cc_should_prewarm(1, 2, 0) == 0);
    assert(zizhan_cc_should_prewarm(1, 0, 1) == 0);
    assert(zizhan_cc_should_prewarm(0, 0, 0) == 0);

    ZizhanCcFirstPullState ccs = {0, 0, 0, 0, 0, 0};
    /* First pull begins -> returns 1 (scrollToDefaultPage), suppresses premature paging spillover */
    assert(zizhan_cc_on_begin_presentation(&ccs, 1) == 1);
    assert(zizhan_cc_should_suppress_continuation(&ccs, 1) == 1);
    assert(ccs.suppress_continuation_count == 1u);
    /* If first pull is cancelled back to state=0, first_presentation_completed stays 0 */
    zizhan_cc_on_end_presentation(&ccs, 0);
    assert(ccs.first_presentation_active == 0 && ccs.first_presentation_completed == 0);
    /* Next pull completes to state=2 -> releases guard so user can swipe freely to Page 2 media */
    assert(zizhan_cc_on_begin_presentation(&ccs, 1) == 1);
    assert(zizhan_cc_should_suppress_continuation(&ccs, 1) == 1);
    zizhan_cc_on_end_presentation(&ccs, 2);
    assert(ccs.first_presentation_active == 0 && ccs.first_presentation_completed == 1);
    assert(zizhan_cc_should_suppress_continuation(&ccs, 1) == 0);
    assert(zizhan_cc_on_begin_presentation(&ccs, 1) == 0);

    /* Module container repair triggers when snapped >= 1.0 or state==2 and expandedModuleCount==0 */
    assert(zizhan_cc_should_repair_modules(1, 1.0, 1, 0) == 1);
    assert(zizhan_cc_should_repair_modules(1, 0.5, 2, 0) == 1);
    assert(zizhan_cc_should_repair_modules(1, 0.5, 1, 0) == 0);
    assert(zizhan_cc_should_repair_modules(1, 1.0, 2, 1) == 0);
    assert(zizhan_cc_should_repair_modules(0, 1.0, 2, 0) == 0);

    assert(zizhan_cc_needs_container_repair(0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 1);
    assert(zizhan_cc_needs_container_repair(0.98, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 1);
    assert(zizhan_cc_needs_container_repair(1.0, 0.5, 0.0, 0.0, 0.5, 0.0, 0.0) == 1);
    assert(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, 1.0, 0.0, -40.0) == 1);
    assert(zizhan_cc_needs_container_repair(1.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0) == 0);

    /* 13. Phase 101A (OBS-15): SpringBoard cold-boot upright seed & device/home vs active split-brain sync. */
    /* Cold boot unfolded unlocked: active=1, dev=0/5/4 -> seed target 4 */
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 0, 1, 1, 1, 0) == 4);
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 5, 1, 1, 1, 0) == 4);
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 4, 1, 1, 1, 0) == 4);
    /* Once boot_seed_done=1 and user tilted device to 1, do not force back to 4 */
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 1, 1, 1, 1, 1) == 0);
    /* Split-brain (SBHomeScreenWindow=4 while activeInterfaceOrientation=1): sync active -> 4 */
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 4, 1, 4, 1, 1) == 4);
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 5, 1, 4, 1, 1) == 4);
    /* Device=3 while home=1 and active=1 (home visible): sync active -> 3 */
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 3, 1, 1, 1, 1) == 3);
    /* Foreground app active (home_win_visible=0) after boot seed: never hijack app orientation */
    assert(zizhan_sb_orient_sync_target(1, 0, 0, 4, 1, 4, 0, 1) == 0);
    /* Folded outer screen, user orientation lock, or rollback switch disabled -> strictly 0 */
    assert(zizhan_sb_orient_sync_target(1, 1, 0, 4, 1, 4, 1, 0) == 0);
    assert(zizhan_sb_orient_sync_target(1, 0, 1, 4, 1, 4, 1, 0) == 0);
    assert(zizhan_sb_orient_sync_target(0, 0, 0, 4, 1, 4, 1, 0) == 0);

    /* 14. Phase 101A (OBS-14 alignment): Bilibili wide inner screen orientation mask. */
    assert(zizhan_bili_effective_orient_mask(0x2UL, 1, 0) == 0x1eUL);
    assert(zizhan_bili_effective_orient_mask(0x18UL, 1, 0) == 0x1eUL);
    assert(zizhan_bili_effective_orient_mask(0x2UL, 1, 1) == 0x2UL);
    assert(zizhan_bili_effective_orient_mask(0x18UL, 1, 1) == 0x2UL);
    assert(zizhan_bili_effective_orient_mask(0x2UL, 0, 0) == 0x2UL);

    /* Phase 101F: bili-universal landscape-only geometry request suppression truth table */
    assert(zizhan_bili_should_suppress_geom_mask(0x18UL, 1) == 1);
    assert(zizhan_bili_should_suppress_geom_mask(0x08UL, 1) == 1);
    assert(zizhan_bili_should_suppress_geom_mask(0x10UL, 1) == 1);
    assert(zizhan_bili_should_suppress_geom_mask(0x02UL, 1) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x04UL, 1) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x06UL, 1) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x1aUL, 1) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x1cUL, 1) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x1eUL, 1) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x00UL, 1) == 0);
    /* Folded outer screen (on_wide_inner == 0): never suppress */
    assert(zizhan_bili_should_suppress_geom_mask(0x18UL, 0) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x08UL, 0) == 0);
    assert(zizhan_bili_should_suppress_geom_mask(0x10UL, 0) == 0);

    /* 15. Phase 102 (OBS-16): Prewarm orient readiness, window+view layout sync, gesture presync, & CAAnimation strip. */
    /* Unfolded cold boot at wori=1 waits until wori=4 (or boot_seed_done / max_attempts) before prewarming */
    assert(zizhan_cc_prewarm_ready_for_orient(1, 0, 0, 1, 0, 0, 10) == 0);
    assert(zizhan_cc_prewarm_ready_for_orient(1, 0, 0, 4, 0, 0, 10) == 1);
    assert(zizhan_cc_prewarm_ready_for_orient(1, 0, 0, 1, 1, 2, 10) == 1);
    assert(zizhan_cc_prewarm_ready_for_orient(1, 0, 0, 1, 0, 9, 10) == 1);
    assert(zizhan_cc_prewarm_ready_for_orient(1, 0, 1, 1, 0, 0, 10) == 1); /* folded outer cover wori=1 is native */
    assert(zizhan_cc_prewarm_ready_for_orient(0, 0, 0, 4, 1, 0, 10) == 0);

    /* Layout sync catches both window ori mismatch AND vc.view bounds / laid-out ori mismatch (1080x958 vs 958x1080) */
    assert(zizhan_cc_layout_needs_sync(1, 4, 4, 958.0, 1080.0, 1, 958.0, 1080.0) == 1);
    assert(zizhan_cc_layout_needs_sync(4, 4, 1, 958.0, 1080.0, 1, 1080.0, 958.0) == 1);
    assert(zizhan_cc_layout_needs_sync(4, 4, 4, 958.0, 1080.0, 1, 1080.0, 958.0) == 1);
    assert(zizhan_cc_layout_needs_sync(4, 4, 4, 958.0, 1080.0, 1, 958.0, 1080.0) == 0);
    assert(zizhan_cc_layout_needs_sync(4, 4, -1, 958.0, 1080.0, 0, 958.0, 1080.0) == 0);

    /* Gesture presync runs before locationInView:/translationInView: when CC is dismissed or pan just began */
    assert(zizhan_cc_should_presync_gesture(1, 0, 2) == 1);
    assert(zizhan_cc_should_presync_gesture(1, 1, 1) == 1);
    assert(zizhan_cc_should_presync_gesture(1, 1, 2) == 0);
    assert(zizhan_cc_should_presync_gesture(0, 0, 1) == 0);

    /* Strip lingering CAAnimations when presented (state==2) or snapped to 1.0 (state==1), never when expanded */
    assert(zizhan_cc_should_strip_animations(1, 0.2, 2, 0) == 1);
    assert(zizhan_cc_should_strip_animations(1, 1.0, 1, 0) == 1);
    assert(zizhan_cc_should_strip_animations(1, 0.6, 1, 0) == 0);
    assert(zizhan_cc_should_strip_animations(1, 1.0, 3, 0) == 0);
    assert(zizhan_cc_should_strip_animations(1, 1.0, 2, 1) == 0);

    /* 16. Phase 102 (OBS-15): Dropped-transition & window-tree split-brain reassert truth table. */
    /* Live bug klog-1603: hid_last_tilted=4 (followed by FaceUp=5), SpringBoard deferred 1->4 and stuck at active=1 */
    assert(zizhan_sb_reassert_target_orient(1, 0, 0, 0, 1, 1, 1, 1, 4, 1) == 4);
    /* Window-tree split-brain: active=4 but SBHomeScreenWindow=1 or SBStatusBarWindow=1 -> reassert 4 */
    assert(zizhan_sb_reassert_target_orient(1, 0, 0, 0, 4, 1, 1, 4, 4, 1) == 4);
    assert(zizhan_sb_reassert_target_orient(1, 0, 0, 0, 4, 4, 1, 1, 4, 1) == 4);
    /* Clean match across active=home=sb=hid_tilted -> 0 */
    assert(zizhan_sb_reassert_target_orient(1, 0, 0, 0, 2, 2, 1, 2, 2, 1) == 0);
    /* Foreground portrait-only app covering Home Screen (home_vis=0, boot_seed_done=1, active=sb=1, hid_tilted=4) -> 0 */
    assert(zizhan_sb_reassert_target_orient(1, 0, 0, 0, 1, 4, 0, 1, 4, 1) == 0);
    /* Never fire while folded, user-locked, or Control Center presenting/presented (cc_state > 0) */
    assert(zizhan_sb_reassert_target_orient(1, 1, 0, 0, 1, 1, 1, 1, 4, 1) == 0);
    assert(zizhan_sb_reassert_target_orient(1, 0, 1, 0, 1, 1, 1, 1, 4, 1) == 0);
    assert(zizhan_sb_reassert_target_orient(1, 0, 0, 2, 1, 1, 1, 1, 4, 1) == 0);

    printf("PASS scene-orient18\n");
    return 0;
}
