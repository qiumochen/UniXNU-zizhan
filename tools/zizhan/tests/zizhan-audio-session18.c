// SPDX-License-Identifier: BSD-2-Clause-Patent
// zizhan F-03b / F-06 host regression (userland/zizhan-audio-session18.h), ASan/UBSan, no phone.
// Replays the 12-02 attended sequences against the pure decisions behind the AVAudioSession hooks:
//   - WebKit GPU process, audible bilibili video: Playback + LongFormAudio -> the session must get Default
//     (the policy of every session that reached StartIO) while WebKit reads back LongFormAudio, so its
//     needSessionUpdate comparison stays false and the active session is not reconfigured each update;
//   - compatibility suite, cold first earpiece tap: setMode:VoiceChat -> kernel receiver armed before the
//     start, AVAudioSession given Default, the app reads VoiceChat back; overrideOutputAudioPort:None keeps
//     the receiver, Speaker wins; the speaker tap returns to stereo;
//   - opt-outs zizhan_longform_route=1 / zizhan_voicechat_native=1 restore the stock values and remove their
//     hooks (zizhan_audio_hook_plan);
//   - Gate A: a refused setter undoes its receiver change; an unrelated app's Default never drops another
//     app's earpiece back to the speaker (the kernel route is one global setting).
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "zizhan-audio-session18.h"
#include "zizhan-cam-proto.h"

/* A model of one AVAudioSession plus the hook state in ui_compat18.c. */
typedef struct {
    unsigned long actual_policy;   /* what AVAudioSession holds */
    const char *actual_mode;
    uintptr_t route_memory;        /* gAudioRouteMemory for this session */
    int voice_mapped;              /* gAudioVoiceMapped for this session */
    int receiver_active;           /* gVoiceChatModeActive (per process) */
    unsigned set_calls;            /* calls that reached the real setter */
} Session;

/* The kernel speaker/receiver route: one global value shared by every process (0 = never written). */
static int g_kernel_cmd;

static void kernel_write(int cmd)
{
    if (cmd) {
        g_kernel_cmd = cmd;
    }
}

/* ui_compat18.c zizhan_avas_prepare_mode: returns the receiver state before the call. */
static int prepare(Session *s, const char *mode)
{
    const int was = s->receiver_active;
    s->receiver_active = zizhan_audio_mode_is_voice_chat(mode);
    kernel_write(zizhan_audio_receiver_transition(was != 0, s->receiver_active != 0));
    return was;
}

/* ui_compat18.c zizhan_avas_undo_mode after the real setter returned NO. */
static void undo(Session *s, const char *mode, int was)
{
    const int now = zizhan_audio_mode_is_voice_chat(mode);
    if (s->receiver_active == now) {
        s->receiver_active = was;
        kernel_write(zizhan_audio_receiver_rollback(was != 0, now != 0));
    }
}

static void set_category_mode_policy(Session *s, const char *mode, unsigned long policy, int native_long_form,
                                     int voice_hooks, int native_voice)
{
    const unsigned long effective = zizhan_audio_effective_route_policy(policy, native_long_form != 0);
    const char *effective_mode = mode;
    int mapped = 0;
    if (voice_hooks) {
        mapped = zizhan_audio_map_voice_chat(mode, native_voice != 0);
        (void)prepare(s, mode);
        effective_mode = mapped ? ZIZHAN_AUDIO_MODE_DEFAULT : mode;
    }
    s->actual_policy = effective;
    s->actual_mode = effective_mode;
    s->route_memory = zizhan_audio_route_memory(policy, effective);
    s->voice_mapped = mapped;
    s->set_calls++;
}

/* setter_ok = what the real AVAudioSession setter returned. */
static void set_mode_result(Session *s, const char *mode, int native_voice, int setter_ok)
{
    const int mapped = zizhan_audio_map_voice_chat(mode, native_voice != 0);
    const int was = prepare(s, mode);
    if (!setter_ok) {
        undo(s, mode, was);
        return;
    }
    s->actual_mode = mapped ? ZIZHAN_AUDIO_MODE_DEFAULT : mode;
    s->voice_mapped = mapped;
    s->set_calls++;
}

static void set_mode(Session *s, const char *mode, int native_voice)
{
    set_mode_result(s, mode, native_voice, 1);
}

/* AVFAudio forwarding a convenience setter (setCategory:error:) to the full setter with the mode its
 * getter reports: the nested call maps VoiceChat to Default and leaves the decision state alone. */
static void nested_forward(Session *s, const char *getter_mode, int native_voice)
{
    s->actual_mode = zizhan_audio_map_voice_chat(getter_mode, native_voice != 0) ? ZIZHAN_AUDIO_MODE_DEFAULT : getter_mode;
    s->set_calls++;
}

static void override_port(Session *s, unsigned long port)
{
    kernel_write(zizhan_audio_receiver_cmd_for_port(s->receiver_active != 0, port));
}

static unsigned long reported_policy(const Session *s)
{
    return zizhan_audio_reported_route_policy(s->actual_policy, s->route_memory);
}

static const char *reported_mode(const Session *s)
{
    return zizhan_audio_report_voice_chat(s->actual_mode, s->voice_mapped != 0) ? ZIZHAN_AUDIO_MODE_VOICE_CHAT : s->actual_mode;
}

/* WebKit AudioSessionIOS::setCategory: reconfigure only when the read-back differs from the request. */
static void webkit_update(Session *s, unsigned long policy, int native_long_form)
{
    const int need = reported_policy(s) != policy || strcmp(reported_mode(s), ZIZHAN_AUDIO_MODE_DEFAULT) != 0;
    if (need) {
        set_category_mode_policy(s, ZIZHAN_AUDIO_MODE_DEFAULT, policy, native_long_form, 0, 0);
    }
}

static void check_constants(void)
{
    assert(ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
    assert(ZIZHAN_AUDIO_RECEIVER_CMD_RECEIVER == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    assert(ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER == (((unsigned long)'s' << 24) | ((unsigned long)'p' << 16) |
                                                  ((unsigned long)'k' << 8) | (unsigned long)'r'));
    assert(ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER == 1936747378ul);
    assert(ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING ==
           (((long)'!' << 24) | ((long)'p' << 16) | ((long)'l' << 8) | (long)'a'));
    assert(ZIZHAN_AVAS_ERR_CANNOT_INTERRUPT_OTHERS ==
           (((long)'!' << 24) | ((long)'i' << 16) | ((long)'n' << 8) | (long)'t'));
    assert(ZIZHAN_AVAS_ERR_RESOURCE_NOT_AVAIL ==
           (((long)'!' << 24) | ((long)'r' << 16) | ((long)'e' << 8) | (long)'c'));
    assert(ZIZHAN_AVAS_ERR_MEDIA_SERVICES_FAILED ==
           (((long)'m' << 24) | ((long)'s' << 16) | ((long)'r' << 8) | (long)'v'));
    assert(ZIZHAN_AVAS_ERR_IS_BUSY ==
           (((long)'!' << 24) | ((long)'a' << 16) | ((long)'c' << 8) | (long)'t'));
    assert(ZIZHAN_AVAS_ERR_IS_BUSY == 560030580L);
}

static void check_route_policy(void)
{
    /* Long-form audio and video both become Default; Default/Independent/unknown pass through. */
    assert(zizhan_audio_effective_route_policy(ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, false) == ZIZHAN_ROUTE_SHARING_DEFAULT);
    assert(zizhan_audio_effective_route_policy(ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO, false) == ZIZHAN_ROUTE_SHARING_DEFAULT);
    assert(zizhan_audio_effective_route_policy(ZIZHAN_ROUTE_SHARING_DEFAULT, false) == ZIZHAN_ROUTE_SHARING_DEFAULT);
    assert(zizhan_audio_effective_route_policy(ZIZHAN_ROUTE_SHARING_INDEPENDENT, false) == ZIZHAN_ROUTE_SHARING_INDEPENDENT);
    assert(zizhan_audio_effective_route_policy(7ul, false) == 7ul);
    /* Opt-out keeps the stock value. */
    for (unsigned long p = 0; p < 8; ++p) {
        assert(zizhan_audio_effective_route_policy(p, true) == p);
    }
    /* Memory: only a downgrade is remembered; the getter reports it only while the session holds Default. */
    assert(zizhan_audio_route_memory(1ul, 0ul) == 2u && zizhan_audio_route_memory(3ul, 0ul) == 4u);
    assert(zizhan_audio_route_memory(0ul, 0ul) == 0u && zizhan_audio_route_memory(2ul, 2ul) == 0u);
    assert(zizhan_audio_reported_route_policy(0ul, 2u) == 1ul);
    assert(zizhan_audio_reported_route_policy(0ul, 4u) == 3ul);
    assert(zizhan_audio_reported_route_policy(0ul, 0u) == 0ul);
    assert(zizhan_audio_reported_route_policy(2ul, 2u) == 2ul);        /* someone else changed it */
    assert(zizhan_audio_reported_route_policy(0ul, 3u) == 0ul);        /* remembered Independent is never reported */
}

static void check_webkit_sequence(void)
{
    /* 12-02 22:47:53: WebKit's GPU process, audible video, 6 media state updates (play, volume x5). */
    Session s;
    memset(&s, 0, sizeof s);
    s.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    g_kernel_cmd = 0;
    for (int update = 0; update < 6; ++update) {
        webkit_update(&s, ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, 0);
        assert(s.actual_policy == ZIZHAN_ROUTE_SHARING_DEFAULT);       /* startable route */
        assert(reported_policy(&s) == ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO);
    }
    assert(s.set_calls == 1u);                                            /* no reconfiguration churn */
    assert(g_kernel_cmd == 0);                                            /* GPU process never arms the receiver */
    /* Playback stops: WebKit falls back to Ambient/Default policy. */
    webkit_update(&s, ZIZHAN_ROUTE_SHARING_DEFAULT, 0);
    assert(s.set_calls == 2u && s.actual_policy == ZIZHAN_ROUTE_SHARING_DEFAULT && reported_policy(&s) == 0ul);
    webkit_update(&s, ZIZHAN_ROUTE_SHARING_DEFAULT, 0);
    assert(s.set_calls == 2u);

    /* Opt-out: the stock long-form request reaches AVAudioSession unchanged, still without churn. */
    Session stock;
    memset(&stock, 0, sizeof stock);
    stock.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    for (int update = 0; update < 4; ++update) {
        webkit_update(&stock, ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, 1);
    }
    assert(stock.set_calls == 1u && stock.actual_policy == ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO);
}

static void check_earpiece_sequence(void)
{
    /* 12-02 22:52:00 cold first earpiece tap: PlayAndRecord, setMode:VoiceChat, override None, start. */
    Session s;
    memset(&s, 0, sizeof s);
    s.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    set_mode(&s, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);              /* armed before the queue starts */
    assert(strcmp(s.actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0);       /* the startable session mode */
    assert(strcmp(reported_mode(&s), ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0);
    override_port(&s, 0ul);                                              /* AVAudioSessionPortOverrideNone */
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    override_port(&s, ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER);              /* Speaker wins even in VoiceChat */
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
    override_port(&s, 0ul);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);

    /* The app re-sets its category (setCategory:error:) mid-call: the forwarded full-setter call carries
     * the reported VoiceChat; the session stays at Default and the receiver stays armed. */
    override_port(&s, 0ul);
    nested_forward(&s, reported_mode(&s), 0);
    assert(strcmp(s.actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0 && s.voice_mapped && s.receiver_active);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    assert(strcmp(reported_mode(&s), ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0);

    /* 22:52:02 speaker tap: Default mode + Speaker override -> stereo, nothing mapped. */
    set_mode(&s, ZIZHAN_AUDIO_MODE_DEFAULT, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER && !s.voice_mapped && !s.receiver_active);
    assert(strcmp(reported_mode(&s), ZIZHAN_AUDIO_MODE_DEFAULT) == 0);
    override_port(&s, 0ul);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);

    /* 22:52:05 earpiece again: same result as the cold tap (no dependence on a running session). */
    set_mode(&s, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && s.voice_mapped);
    assert(strcmp(s.actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0);

    /* setCategory:mode:routeSharingPolicy:options:error: from an app takes both decisions. */
    Session app;
    memset(&app, 0, sizeof app);
    set_category_mode_policy(&app, ZIZHAN_AUDIO_MODE_VOICE_CHAT, ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO, 0, 1, 0);
    assert(app.actual_policy == ZIZHAN_ROUTE_SHARING_DEFAULT && reported_policy(&app) == ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && strcmp(reported_mode(&app), ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0);

    /* Opt-out: VoiceChat reaches AVAudioSession; the kernel receiver is still armed. */
    Session native;
    memset(&native, 0, sizeof native);
    set_mode(&native, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 1);
    assert(strcmp(native.actual_mode, ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0 && !native.voice_mapped);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
}

static void check_gate_a_receiver(void)
{
    /* Transitions: entering VoiceChat arms, leaving it disarms, a non-owner writes nothing. */
    assert(zizhan_audio_receiver_transition(false, true) == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    assert(zizhan_audio_receiver_transition(true, true) == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    assert(zizhan_audio_receiver_transition(true, false) == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
    assert(zizhan_audio_receiver_transition(false, false) == 0);
    assert(zizhan_audio_receiver_rollback(false, true) == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
    assert(zizhan_audio_receiver_rollback(true, false) == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    assert(zizhan_audio_receiver_rollback(true, true) == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    assert(zizhan_audio_receiver_rollback(false, false) == 0);
    assert(zizhan_audio_receiver_cmd_for_port(false, ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER) == 0);
    assert(zizhan_audio_receiver_cmd_for_port(false, 0ul) == 0);

    /* A refused setMode:VoiceChat undoes the receiver it armed: the route returns to the speaker and the
     * process does not believe it owns the receiver (a later override None keeps the speaker). */
    Session app;
    memset(&app, 0, sizeof app);
    app.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    g_kernel_cmd = ZIZHAN_CAM_CMD_AUDIO_SPEAKER;
    set_mode_result(&app, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 0, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER && !app.receiver_active && app.set_calls == 0u);
    assert(strcmp(app.actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0);
    override_port(&app, 0ul);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);

    /* Inside a call, a refused switch to Default keeps the earpiece armed. */
    set_mode(&app, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && app.receiver_active);
    set_mode_result(&app, ZIZHAN_AUDIO_MODE_DEFAULT, 0, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && app.receiver_active);

    /* An unrelated app (music player, game) sets Default, overrides to the speaker and re-sets Default
     * while the first app is on the earpiece: the global route is left alone. */
    Session other;
    memset(&other, 0, sizeof other);
    other.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    set_mode(&other, ZIZHAN_AUDIO_MODE_DEFAULT, 0);
    override_port(&other, ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER);
    set_category_mode_policy(&other, ZIZHAN_AUDIO_MODE_DEFAULT, ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, 0, 1, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    /* The call ends: its owner returns the route to the speaker. */
    set_mode(&app, ZIZHAN_AUDIO_MODE_DEFAULT, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER && !app.receiver_active);
}

static void check_hook_plan(void)
{
    const unsigned all_app = ZIZHAN_AVAS_HOOK_RECEIVER | ZIZHAN_AVAS_HOOK_VOICE_MAP |
                             ZIZHAN_AVAS_HOOK_ROUTE_SETTER | ZIZHAN_AVAS_HOOK_ROUTE_GETTER;
    /* Defaults: app processes take everything, the WebKit GPU process only the route policy. */
    assert(zizhan_audio_hook_plan(true, false, false) == all_app);
    assert(zizhan_audio_hook_plan(false, false, false) == (ZIZHAN_AVAS_HOOK_ROUTE_SETTER | ZIZHAN_AVAS_HOOK_ROUTE_GETTER));
    /* zizhan_longform_route=1: the GPU process gets no hook at all; an app keeps the full setter only for
     * its VoiceChat mapping and never the route getter. */
    assert(zizhan_audio_hook_plan(false, false, true) == 0u);
    assert(zizhan_audio_hook_plan(false, true, true) == 0u);
    assert(zizhan_audio_hook_plan(true, false, true) ==
           (ZIZHAN_AVAS_HOOK_RECEIVER | ZIZHAN_AVAS_HOOK_VOICE_MAP | ZIZHAN_AVAS_HOOK_ROUTE_SETTER));
    /* zizhan_voicechat_native=1: none of the four mapping hooks; the route hooks are unaffected. */
    assert(zizhan_audio_hook_plan(true, true, false) ==
           (ZIZHAN_AVAS_HOOK_RECEIVER | ZIZHAN_AVAS_HOOK_ROUTE_SETTER | ZIZHAN_AVAS_HOOK_ROUTE_GETTER));
    assert(zizhan_audio_hook_plan(false, true, false) == (ZIZHAN_AVAS_HOOK_ROUTE_SETTER | ZIZHAN_AVAS_HOOK_ROUTE_GETTER));
    /* Both opt-outs: exactly the pre-pack-A setMode/overrideOutputAudioPort pair. */
    assert(zizhan_audio_hook_plan(true, true, true) == ZIZHAN_AVAS_HOOK_RECEIVER);
}

static void check_names(void)
{
    assert(zizhan_audio_mode_is_voice_chat("AVAudioSessionModeVoiceChat"));
    assert(!zizhan_audio_mode_is_voice_chat("AVAudioSessionModeVideoChat"));   /* WebKit capture mode untouched */
    assert(!zizhan_audio_mode_is_voice_chat("AVAudioSessionModeVoiceChatX"));
    assert(!zizhan_audio_mode_is_voice_chat(NULL));
    assert(!zizhan_audio_map_voice_chat(NULL, false));
    assert(zizhan_audio_receiver_cmd_for_mode(NULL) == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
    assert(!zizhan_audio_report_voice_chat(NULL, true));
    assert(!zizhan_audio_report_voice_chat("AVAudioSessionModeMeasurement", true));   /* app changed it */
    assert(zizhan_audio_is_webkit_gpu_process("com.apple.WebKit.GPU"));
    assert(!zizhan_audio_is_webkit_gpu_process("com.apple.WebKit.WebContent"));
    assert(!zizhan_audio_is_webkit_gpu_process("com.apple.WebKi"));
    assert(!zizhan_audio_is_webkit_gpu_process("MobileSafari"));
    assert(!zizhan_audio_is_webkit_gpu_process(NULL));
}

static void check_multi_app_silent_focus_and_interruption(void)
{
    /* DU-185: 5 concurrent third-party/system apps (WebKit.GPU, Bilibili, Kumone, SenPlayer, WeChat)
     * competing for AVAudioSession focus + OS interruption + recovery under dry=1. */
    Session webkit, bilibili, kumone, senplayer, wechat;
    memset(&webkit, 0, sizeof webkit);
    memset(&bilibili, 0, sizeof bilibili);
    memset(&kumone, 0, sizeof kumone);
    memset(&senplayer, 0, sizeof senplayer);
    memset(&wechat, 0, sizeof wechat);
    webkit.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    bilibili.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    kumone.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    senplayer.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    wechat.actual_mode = ZIZHAN_AUDIO_MODE_DEFAULT;
    g_kernel_cmd = ZIZHAN_CAM_CMD_AUDIO_SPEAKER;

    /* 1. Bilibili + WebKit start LongFormVideo / LongFormAudio playback -> downgraded to Default without churn. */
    set_category_mode_policy(&bilibili, ZIZHAN_AUDIO_MODE_DEFAULT, ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO, 0, 1, 0);
    webkit_update(&webkit, ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, 0);
    webkit_update(&webkit, ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, 0);
    assert(bilibili.actual_policy == ZIZHAN_ROUTE_SHARING_DEFAULT);
    assert(reported_policy(&bilibili) == ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO);
    assert(webkit.set_calls == 1u);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);

    /* 2. WeChat starts a VoiceChat call -> receiver armed; Kumone/SenPlayer background category switches must NOT clobber receiver. */
    set_category_mode_policy(&wechat, ZIZHAN_AUDIO_MODE_VOICE_CHAT, ZIZHAN_ROUTE_SHARING_DEFAULT, 0, 1, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && wechat.receiver_active);
    set_category_mode_policy(&kumone, ZIZHAN_AUDIO_MODE_DEFAULT, ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, 0, 1, 0);
    set_category_mode_policy(&senplayer, ZIZHAN_AUDIO_MODE_DEFAULT, ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO, 0, 1, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);

    /* 3. Transient interruption refuses WeChat mode exit -> receiver stays safely armed until accepted. */
    set_mode_result(&wechat, ZIZHAN_AUDIO_MODE_DEFAULT, 0, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && wechat.receiver_active);

    /* 4. Interruption ends, WeChat leaves VoiceChat -> speaker restored cleanly; SenPlayer & Kumone keep LongForm read-back. */
    set_mode(&wechat, ZIZHAN_AUDIO_MODE_DEFAULT, 0);
    assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER && !wechat.receiver_active);
    assert(reported_policy(&kumone) == ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO);
    assert(reported_policy(&senplayer) == ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO);

    /* DU-283: Rapid 20-cycle earpiece <-> speaker port override + foreground/background preemption */
    for (unsigned cyc = 0u; cyc < 20u; ++cyc) {
        set_mode(&wechat, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 0);
        assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
        override_port(&wechat, ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER);
        assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
        override_port(&wechat, 0ul);
        assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
        /* Background media app nested forward must preserve WeChat earpiece route */
        nested_forward(&bilibili, ZIZHAN_AUDIO_MODE_DEFAULT, 0);
        assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
        set_mode(&wechat, ZIZHAN_AUDIO_MODE_DEFAULT, 0);
        assert(g_kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
    }
}

static void check_wake_foreground_activate_retry(void)
{
    /* Phase 56: bounded 1-shot retry on transient wake/foreground AVAudioSession activation errors. */
    const long transient_errs[] = {
        ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING,
        ZIZHAN_AVAS_ERR_CANNOT_INTERRUPT_OTHERS,
        ZIZHAN_AVAS_ERR_RESOURCE_NOT_AVAIL,
        ZIZHAN_AVAS_ERR_MEDIA_SERVICES_FAILED,
        ZIZHAN_AVAS_ERR_IS_BUSY,
        ZIZHAN_AVAS_ERR_UNSPECIFIED,
    };
    for (size_t i = 0; i < sizeof(transient_errs) / sizeof(transient_errs[0]); ++i) {
        const long err = transient_errs[i];
        assert(zizhan_audio_is_transient_activate_error(err));
        assert(zizhan_audio_should_retry_activate(true, false, err, 0u, false));
        /* Strictly bounded to 1 attempt; never retry deactivation, success, or when opted out. */
        assert(!zizhan_audio_should_retry_activate(true, false, err, 1u, false));
        assert(!zizhan_audio_should_retry_activate(false, false, err, 0u, false));
        assert(!zizhan_audio_should_retry_activate(true, true, err, 0u, false));
        assert(!zizhan_audio_should_retry_activate(true, false, err, 0u, true));
    }
    /* Non-transient errors (incompatible category / zero) must never retry. */
    assert(!zizhan_audio_is_transient_activate_error(0L));
    assert(!zizhan_audio_is_transient_activate_error(-1L));
    assert(!zizhan_audio_is_transient_activate_error(560161140L)); /* '!cat' / incompatible category */
    assert(!zizhan_audio_should_retry_activate(true, false, 560161140L, 0u, false));
}

static void check_universal_activate_retry_and_reentrancy(void)
{
    /* Phase 57: Universal activate retry plan extends to all apps + Safari WebKit.GPU / mediaplaybackd */
    const unsigned app_default = zizhan_audio_hook_plan_ex(true, false, false, false);
    assert((app_default & ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) != 0u);
    assert((app_default & ~ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) == zizhan_audio_hook_plan(true, false, false));

    const unsigned gpu_default = zizhan_audio_hook_plan_ex(false, false, false, false);
    assert((gpu_default & ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) != 0u);
    assert((gpu_default & ZIZHAN_AVAS_HOOK_ROUTE_SETTER) != 0u);
    assert((gpu_default & ZIZHAN_AVAS_HOOK_RECEIVER) == 0u);

    /* Opt-out zizhan_no_audio_retry=1 removes ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY cleanly */
    assert((zizhan_audio_hook_plan_ex(true, false, false, true) & ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) == 0u);
    assert((zizhan_audio_hook_plan_ex(false, false, false, true) & ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) == 0u);

    /* Media route daemon with zizhan_longform_route=1 keeps plan==0 (zero hooks) */
    assert(zizhan_audio_hook_plan_ex(false, false, true, false) == 0u);
    /* App with native_long_form=1 still keeps activate retry unless zizhan_no_audio_retry=1 */
    assert((zizhan_audio_hook_plan_ex(true, true, true, false) & ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) != 0u);
    assert((zizhan_audio_hook_plan_ex(true, true, true, true) & ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY) == 0u);

    /* Reentrancy guard: outermost call (depth==0) retries once; nested call (depth>=1) NEVER retries */
    assert(zizhan_audio_should_retry_activate_nested(true, false, ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING, 0u, 0u, false));
    assert(!zizhan_audio_should_retry_activate_nested(true, false, ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING, 0u, 1u, false));
    assert(!zizhan_audio_should_retry_activate_nested(true, false, ZIZHAN_AVAS_ERR_RESOURCE_NOT_AVAIL, 0u, 2u, false));
    assert(!zizhan_audio_should_retry_activate_nested(true, false, ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING, 1u, 0u, false));
    assert(!zizhan_audio_should_retry_activate_nested(true, false, ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING, 0u, 0u, true));
    assert(!zizhan_audio_should_retry_activate_nested(false, false, ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING, 0u, 0u, false));
    assert(!zizhan_audio_should_retry_activate_nested(true, true, ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING, 0u, 0u, false));
}

static void check_phase89_c2_background_deactivate_policy(void)
{
    /* Phase 89 C2: App process holding an active AVAudioSession (e.g. KumoneIOS after idle launch)
     * must deactivate with NotifyOthersOnDeactivation (1) when entering background so subsequent
     * cold-launched Safari WebKit.GPU / mediaplaybackd / bili-universal reach ZizhanAudio HAL StartIO. */
    assert(ZIZHAN_AVAS_DEACTIVATE_NOTIFY_OTHERS == 1ul);
    assert(zizhan_audio_should_deactivate_on_background(true, true, false));
    /* Already deactivated (e.g. ZizhanCompatSuite / discover) -> clean no-op */
    assert(!zizhan_audio_should_deactivate_on_background(true, false, false));
    /* Media route daemons (WebKit.GPU / mediaplaybackd, app_process=false) -> never deactivated */
    assert(!zizhan_audio_should_deactivate_on_background(false, true, false));
    /* Opt-out boot-arg zizhan_audio_keep_bg=1 preserves stock background active session */
    assert(!zizhan_audio_should_deactivate_on_background(true, true, true));

    /* Activation log budget: outermost call (depth==0) logs up to max_logs; nested forwarding never logs */
    assert(zizhan_audio_should_log_activate(0u, 0u, 8u));
    assert(zizhan_audio_should_log_activate(0u, 7u, 8u));
    assert(!zizhan_audio_should_log_activate(0u, 8u, 8u));
    assert(!zizhan_audio_should_log_activate(1u, 0u, 8u));
}

static void check_phase97c_prewarm_latch_policy(void)
{
    /* Phase 97C (Carbon R12 C2 / OBS-17): mediaplaybackd 0x20000000 prewarm stripping & mode=0/1/2 matrix. */
    assert(ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM == 0x20000000ul);

    /* mode=0 (default): strip 0x20000000 on setActive:YES while preserving NotifyOthers and setActive:NO. */
    assert(zizhan_audio_effective_activate_options(true, 0x20000000ul, 0) == 0x0ul);
    assert(zizhan_audio_effective_activate_options(true, 0x20000001ul, 0) == 0x1ul);
    assert(zizhan_audio_effective_activate_options(false, 0x1ul, 0) == 0x1ul);
    assert(zizhan_audio_effective_activate_options(false, 0x20000000ul, 0) == 0x20000000ul);
    assert(!zizhan_audio_should_skip_prewarm_activate("mediaplaybackd", true, 0x20000000ul, 0));

    /* mode=1 (single-parameter rollback): stock pass-through. */
    assert(zizhan_audio_effective_activate_options(true, 0x20000000ul, 1) == 0x20000000ul);
    assert(zizhan_audio_effective_activate_options(true, 0x20000001ul, 1) == 0x20000001ul);
    assert(!zizhan_audio_should_skip_prewarm_activate("mediaplaybackd", true, 0x20000000ul, 1));

    /* mode=2 (R12-B fallback): skip mediaplaybackd pure 0x20000000 prewarm, strip 0x20000000 elsewhere. */
    assert(zizhan_audio_should_skip_prewarm_activate("mediaplaybackd", true, 0x20000000ul, 2));
    assert(!zizhan_audio_should_skip_prewarm_activate("mediaplaybackd", true, 0x0ul, 2));
    assert(!zizhan_audio_should_skip_prewarm_activate("mediaplaybackd", true, 0x20000001ul, 2));
    assert(!zizhan_audio_should_skip_prewarm_activate("mediaplaybackd", false, 0x20000000ul, 2));
    assert(!zizhan_audio_should_skip_prewarm_activate("bili-universal", true, 0x20000000ul, 2));
    assert(!zizhan_audio_should_skip_prewarm_activate(NULL, true, 0x20000000ul, 2));
    assert(zizhan_audio_effective_activate_options(true, 0x20000000ul, 2) == 0x0ul);
    assert(zizhan_audio_effective_activate_options(true, 0x20000001ul, 2) == 0x1ul);
}

static void check_phase98a_vdef_prewarm_guard_policy(void)
{
    /* Phase 98A (Carbon R13): default prewarm_mode restored to 1 (native); only explicit =0 or =2 overrides. */
    assert(ZIZHAN_AVAS_PREWARM_MODE_DEFAULT == 1);
    assert(zizhan_audio_prewarm_mode_from_flags(false, false) == 1);
    assert(zizhan_audio_prewarm_mode_from_flags(true, false) == 0);
    assert(zizhan_audio_prewarm_mode_from_flags(false, true) == 2);
    assert(strcmp(ZIZHAN_VDEF_NOTIFY_NAME, "com.zizhan.audio.drain_vdef") == 0);

    /* UIFeedbackGenerator -prepare blocked only when zizhan_haptics_dry=1 and not opted out. */
    assert(zizhan_audio_should_block_haptic_prepare(true, false));
    assert(!zizhan_audio_should_block_haptic_prepare(false, false));
    assert(!zizhan_audio_should_block_haptic_prepare(true, true));
    assert(!zizhan_audio_should_block_haptic_prepare(false, true));

    /* Pre-activate vdef drain: only top-level setActive:YES without 0x20000000 prewarm bit, unless guard=0. */
    assert(zizhan_audio_should_drain_vdef_before_activate(true, 0ul, 0u, false));
    assert(zizhan_audio_should_drain_vdef_before_activate(true, 1ul, 0u, false));
    assert(!zizhan_audio_should_drain_vdef_before_activate(true, ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM, 0u, false));
    assert(!zizhan_audio_should_drain_vdef_before_activate(true, ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM | 1ul, 0u, false));
    assert(!zizhan_audio_should_drain_vdef_before_activate(false, 0ul, 0u, false));
    assert(!zizhan_audio_should_drain_vdef_before_activate(true, 0ul, 1u, false));
    assert(!zizhan_audio_should_drain_vdef_before_activate(true, 0ul, 0u, true));

    /* AudioQueueStart bounded 1x retry only on -66681 when vdef_guard is enabled. */
    assert(ZIZHAN_AQ_ERR_CANNOT_START == -66681);
    assert(zizhan_audio_should_retry_aq_start(-66681, false));
    assert(!zizhan_audio_should_retry_aq_start(-66681, true));
    assert(!zizhan_audio_should_retry_aq_start(0, false));
    assert(!zizhan_audio_should_retry_aq_start(-50, false));

    /* Phase 98B: setCategory top-level logging budget (always log failures, skip nested forwards). */
    assert(zizhan_audio_should_log_category(0u, 0u, 24u, true));
    assert(zizhan_audio_should_log_category(0u, 23u, 24u, true));
    assert(!zizhan_audio_should_log_category(0u, 24u, 24u, true));
    assert(zizhan_audio_should_log_category(0u, 24u, 24u, false));
    assert(!zizhan_audio_should_log_category(1u, 0u, 24u, true));
    assert(!zizhan_audio_should_log_category(1u, 0u, 24u, false));
}

static void check_phase98d_io_buffer_reset_policy(void)
{
    /* Phase 98D (OBS-17 / C2): reset IOBufferDuration > 30 ms (e.g. 4096 frames = 85.33 ms)
     * back to 1024/48000 s (21.33 ms) before top-level non-prewarm setActive:YES. */
    assert(ZIZHAN_AUDIO_TARGET_IO_BUFFER_SEC > 0.021 && ZIZHAN_AUDIO_TARGET_IO_BUFFER_SEC < 0.022);
    assert(zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 0u, 4096.0 / 48000.0, false));
    assert(zizhan_audio_should_reset_io_buffer_before_activate(true, 1ul, 0u, 0.08533, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 0u, 1024.0 / 48000.0, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 0u, 0.030, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 0u, 0.0, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 0u, -0.1, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 0u, 0.0 / 0.0, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM, 0u, 0.08533, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 1u, 0.08533, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(false, 0ul, 0u, 0.08533, false));
    assert(!zizhan_audio_should_reset_io_buffer_before_activate(true, 0ul, 0u, 0.08533, true));
}

int main(void)
{
    check_constants();
    check_route_policy();
    check_webkit_sequence();
    check_earpiece_sequence();
    check_gate_a_receiver();
    check_hook_plan();
    check_names();
    check_multi_app_silent_focus_and_interruption();
    check_wake_foreground_activate_retry();
    check_universal_activate_retry_and_reentrancy();
    check_phase89_c2_background_deactivate_policy();
    check_phase97c_prewarm_latch_policy();
    check_phase98a_vdef_prewarm_guard_policy();
    check_phase98d_io_buffer_reset_policy();
    puts("PASS zizhan-audio-session18: long-form -> Default without WebKit churn, VoiceChat -> Default with receiver armed first, refused-setter undo, multi-app focus recovery, universal wake activate retry + reentrancy guard, Phase 89 C2 background deactivate handoff, Phase 97C/98A prewarm & vdef guard policy, Phase 98D IO buffer reset policy, opt-outs remove hooks");
    return 0;
}
