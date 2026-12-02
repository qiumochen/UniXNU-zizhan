// SPDX-License-Identifier: BSD-2-Clause-Patent
// zizhan F-03b / F-06 host regression (userland/zizhan-audio-session18.h), ASan/UBSan, no phone.
// Replays the 12-02 attended sequences against the pure decisions behind the AVAudioSession hooks:
//   - WebKit GPU process, audible bilibili video: Playback + LongFormAudio -> the session must get Default
//     (the policy of every session that reached StartIO) while WebKit reads back LongFormAudio, so its
//     needSessionUpdate comparison stays false and the active session is not reconfigured each update;
//   - compatibility suite, cold first earpiece tap: setMode:VoiceChat -> kernel receiver armed before the
//     start, AVAudioSession given Default, the app reads VoiceChat back; overrideOutputAudioPort:None keeps
//     the receiver, Speaker wins; the speaker tap returns to stereo;
//   - opt-outs zizhan_longform_route=1 / zizhan_voicechat_native=1 restore the stock values.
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
    int receiver_active;           /* gVoiceChatModeActive */
    int kernel_cmd;                /* last kernel speaker/receiver command */
    unsigned set_calls;            /* calls that reached the real setter */
} Session;

static void set_category_mode_policy(Session *s, const char *mode, unsigned long policy, int native_long_form,
                                     int voice_hooks, int native_voice)
{
    const unsigned long effective = zizhan_audio_effective_route_policy(policy, native_long_form != 0);
    const char *effective_mode = mode;
    int mapped = 0;
    if (voice_hooks) {
        mapped = zizhan_audio_map_voice_chat(mode, native_voice != 0);
        s->receiver_active = zizhan_audio_mode_is_voice_chat(mode);
        s->kernel_cmd = zizhan_audio_receiver_cmd_for_mode(mode);
        effective_mode = mapped ? ZIZHAN_AUDIO_MODE_DEFAULT : mode;
    }
    s->actual_policy = effective;
    s->actual_mode = effective_mode;
    s->route_memory = zizhan_audio_route_memory(policy, effective);
    s->voice_mapped = mapped;
    s->set_calls++;
}

static void set_mode(Session *s, const char *mode, int native_voice)
{
    const int mapped = zizhan_audio_map_voice_chat(mode, native_voice != 0);
    s->receiver_active = zizhan_audio_mode_is_voice_chat(mode);
    s->kernel_cmd = zizhan_audio_receiver_cmd_for_mode(mode);
    s->actual_mode = mapped ? ZIZHAN_AUDIO_MODE_DEFAULT : mode;
    s->voice_mapped = mapped;
    s->set_calls++;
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
    s->kernel_cmd = zizhan_audio_receiver_cmd_for_port(s->receiver_active != 0, port);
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
    for (int update = 0; update < 6; ++update) {
        webkit_update(&s, ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO, 0);
        assert(s.actual_policy == ZIZHAN_ROUTE_SHARING_DEFAULT);       /* startable route */
        assert(reported_policy(&s) == ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO);
    }
    assert(s.set_calls == 1u);                                            /* no reconfiguration churn */
    assert(s.kernel_cmd == 0);                                            /* GPU process never arms the receiver */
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
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);              /* armed before the queue starts */
    assert(strcmp(s.actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0);       /* the startable session mode */
    assert(strcmp(reported_mode(&s), ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0);
    override_port(&s, 0ul);                                              /* AVAudioSessionPortOverrideNone */
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    override_port(&s, ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER);              /* Speaker wins even in VoiceChat */
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);
    override_port(&s, 0ul);
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);

    /* The app re-sets its category (setCategory:error:) mid-call: the forwarded full-setter call carries
     * the reported VoiceChat; the session stays at Default and the receiver stays armed. */
    override_port(&s, 0ul);
    nested_forward(&s, reported_mode(&s), 0);
    assert(strcmp(s.actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0 && s.voice_mapped && s.receiver_active);
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
    assert(strcmp(reported_mode(&s), ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0);

    /* 22:52:02 speaker tap: Default mode + Speaker override -> stereo, nothing mapped. */
    set_mode(&s, ZIZHAN_AUDIO_MODE_DEFAULT, 0);
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER && !s.voice_mapped && !s.receiver_active);
    assert(strcmp(reported_mode(&s), ZIZHAN_AUDIO_MODE_DEFAULT) == 0);
    override_port(&s, 0ul);
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_SPEAKER);

    /* 22:52:05 earpiece again: same result as the cold tap (no dependence on a running session). */
    set_mode(&s, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 0);
    assert(s.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && s.voice_mapped);
    assert(strcmp(s.actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0);

    /* setCategory:mode:routeSharingPolicy:options:error: from an app takes both decisions. */
    Session app;
    memset(&app, 0, sizeof app);
    set_category_mode_policy(&app, ZIZHAN_AUDIO_MODE_VOICE_CHAT, ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO, 0, 1, 0);
    assert(app.actual_policy == ZIZHAN_ROUTE_SHARING_DEFAULT && reported_policy(&app) == ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO);
    assert(app.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER && strcmp(reported_mode(&app), ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0);

    /* Opt-out: VoiceChat reaches AVAudioSession; the kernel receiver is still armed. */
    Session native;
    memset(&native, 0, sizeof native);
    set_mode(&native, ZIZHAN_AUDIO_MODE_VOICE_CHAT, 1);
    assert(strcmp(native.actual_mode, ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0 && !native.voice_mapped);
    assert(native.kernel_cmd == ZIZHAN_CAM_CMD_AUDIO_RECEIVER);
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

int main(void)
{
    check_constants();
    check_route_policy();
    check_webkit_sequence();
    check_earpiece_sequence();
    check_names();
    puts("PASS zizhan-audio-session18: long-form -> Default without WebKit churn, VoiceChat -> Default with receiver armed first, opt-outs");
    return 0;
}
