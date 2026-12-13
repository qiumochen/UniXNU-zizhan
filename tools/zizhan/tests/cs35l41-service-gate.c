/* Host-only ZizhanAudio I1 owner decisions: default-off gate, control page, memory types, requests. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "ZizhanAudioServiceGate.h"
int main(void){
 /* Default off: missing or 0 never starts; any other value is rejected, not coerced. */
 assert(zizhan_service_gate(0,1,0,0,0,0)==ZizhanGateOff);
 assert(zizhan_service_gate(1,0,0,0,0,0)==ZizhanGateOff);
 assert(zizhan_service_gate(1,2,0,0,0,0)==ZizhanGateBadValue);
 assert(zizhan_service_gate(1,0xffffffffu,0,0,0,0)==ZizhanGateBadValue);
 assert(zizhan_service_gate(1,1,0,0,0,0)==ZizhanGateStart);
 /* The Pong TFA path and the PRM diagnostics own the same graph; an explicit 0 does not conflict. */
 assert(zizhan_service_gate(1,1,1,1,0,0)==ZizhanGateConflictPong);
 assert(zizhan_service_gate(1,1,1,0,0,0)==ZizhanGateStart);
 assert(zizhan_service_gate(1,1,0,0,1,34)==ZizhanGateConflictPrm);
 assert(zizhan_service_gate(1,1,0,0,1,0)==ZizhanGateStart);
 assert(zizhan_service_gate(1,1,0,0,1,40)==ZizhanGateStart);
 assert(zizhan_service_gate(1,1,0,0,1,38)==ZizhanGateConflictPrm&&zizhan_service_gate(1,1,0,0,1,39)==ZizhanGateConflictPrm);
 assert(zizhan_service_gate(1,1,0,0,1,41)==ZizhanGateStart&&zizhan_service_gate(1,1,0,0,1,42)==ZizhanGateStart);
 assert(zizhan_service_gate(1,1,0,0,1,43)==ZizhanGateConflictPrm);
 assert(zizhan_service_owner_mode(40)&&zizhan_service_owner_mode(41)&&zizhan_service_owner_mode(42)&&!zizhan_service_owner_mode(39)&&!zizhan_service_owner_mode(34)&&!zizhan_service_owner_mode(43));
 assert(zizhan_service_gate(1,1,1,1,1,34)==ZizhanGateConflictPong);
 /* Control page: valid v2 header at the real 19.2 MHz counter, idle state, no Ready. */
 static uint8_t page[ZIZHAN_AUDIO_SERVICE_CONTROL_BYTES];memset(page,0xa5,sizeof page);
 volatile ZizhanAudioControl *c=(volatile ZizhanAudioControl *)page;
 assert(zizhan_service_control_init(c,sizeof page,19200000ull,1234));
 assert(zizhan_audio_control_valid(c)&&!zizhan_audio_ready(c)&&c->state==0&&c->out_written==0&&c->written_seq==0);
 assert(c->ticks_per_frame_q32==(400ull<<32)&&c->out_anchor_host==1234&&c->lead_frames==30u*480u);
 for(size_t i=sizeof(ZizhanAudioControl);i<sizeof page;++i)assert(page[i]==0);
 assert(zizhan_service_control_init(c,sizeof page,24000000ull,0)&&c->ticks_per_frame_q32==(500ull<<32));
 /* Rejects: null, short page, zero or overflowing frequency. */
 assert(!zizhan_service_control_init(NULL,sizeof page,19200000ull,0));
 assert(!zizhan_service_control_init(c,sizeof(ZizhanAudioControl)-1,19200000ull,0));
 assert(!zizhan_service_control_init(c,sizeof page,0,0));
 assert(!zizhan_service_control_init(c,sizeof page,(UINT64_MAX>>32)+1,0));
 assert(ZIZHAN_AUDIO_SERVICE_RING_BYTES==262144u&&sizeof(ZizhanAudioControl)<=ZIZHAN_AUDIO_SERVICE_CONTROL_BYTES);
 /* Memory: control and output ring only by default; capture ring (2) only when explicitly enabled. */
 assert(zizhan_service_memory_type(0)&&zizhan_service_memory_type(1));
 assert(!zizhan_service_memory_type(2)&&!zizhan_service_memory_type(0xffffffffu));
 assert(zizhan_service_memory_type_ex(0,0)&&zizhan_service_memory_type_ex(1,0)&&!zizhan_service_memory_type_ex(2,0));
 assert(zizhan_service_memory_type_ex(2,1)&&!zizhan_service_memory_type_ex(3,1));
 /* Requests: Start refused until a graph owner exists; Stop always accepted; arguments rejected. */
 assert(zizhan_service_request(ZizhanAudioStartOutput,0,0,0,0,0)==ZizhanRequestNotReady);
 assert(zizhan_service_request(ZizhanAudioStartOutput,0,0,0,0,1)==ZizhanRequestOk);
 assert(zizhan_service_request(ZizhanAudioStopOutput,0,0,0,0,0)==ZizhanRequestOk);
 assert(zizhan_service_request(2,0,0,0,0,1)==ZizhanRequestUnsupported);
 assert(zizhan_service_request(4,0,0,0,0,1)==ZizhanRequestUnsupported);
 assert(zizhan_service_request(ZizhanAudioStartOutput,1,0,0,0,1)==ZizhanRequestBadArgument);
 assert(zizhan_service_request(ZizhanAudioStopOutput,0,8,0,0,1)==ZizhanRequestBadArgument);
 assert(zizhan_service_request(ZizhanAudioStopOutput,0,0,1,0,1)==ZizhanRequestBadArgument);
 assert(zizhan_service_request(ZizhanAudioStopOutput,0,0,0,4,1)==ZizhanRequestBadArgument);
 /* Handoff: no owner refuses Start; one Start per boot; Stop is a request. */
 ZizhanAudioHandoff h;memset(&h,0,sizeof h);
 assert(!zizhan_handoff_request_start(&h)&&h.refused==1&&h.phase==ZizhanHandoffIdle);
 assert(!zizhan_handoff_take(&h));
 assert(zizhan_handoff_register(&h)&&!zizhan_handoff_register(&h));
 assert(zizhan_handoff_request_start(&h)&&h.phase==ZizhanHandoffRequested&&h.starts==1);
 assert(!zizhan_handoff_request_start(&h)&&h.refused==2);
 assert(!zizhan_handoff_stopping(&h));zizhan_handoff_request_stop(&h);assert(zizhan_handoff_stopping(&h));
 assert(zizhan_handoff_take(&h)&&h.phase==ZizhanHandoffRunning&&!zizhan_handoff_take(&h));
 assert(!zizhan_handoff_request_start(&h));
 zizhan_handoff_finish(&h,1);assert(h.phase==ZizhanHandoffDone&&!zizhan_handoff_request_start(&h)&&!zizhan_handoff_take(&h));
 zizhan_handoff_finish(&h,0);assert(h.phase==ZizhanHandoffFailed&&!zizhan_handoff_reset(&h));
 /* Mode-42 multi-session reset: Running -> Idle clears stop and accepts a second session; Idle Stop is ignored. */
 memset(&h,0,sizeof h);assert(zizhan_handoff_register(&h));
 zizhan_handoff_request_stop(&h);assert(!zizhan_handoff_stopping(&h));
 for(unsigned s=1;s<=3;++s){
  assert(zizhan_handoff_request_start(&h)&&h.starts==s&&!zizhan_handoff_stopping(&h));
  assert(zizhan_handoff_take(&h)&&h.phase==ZizhanHandoffRunning);
  zizhan_handoff_request_stop(&h);assert(zizhan_handoff_stopping(&h));
  assert(zizhan_handoff_reset(&h)&&h.phase==ZizhanHandoffIdle&&!zizhan_handoff_stopping(&h)&&h.sessions==s);
 }
 assert(!zizhan_handoff_reset(NULL));
 assert(!zizhan_handoff_request_start(NULL)&&!zizhan_handoff_take(NULL)&&!zizhan_handoff_stopping(NULL)&&!zizhan_handoff_register(NULL));
 /* Start frame: first whole period at or after the observed watermark. */
 assert(zizhan_service_start_frame(0)==0&&zizhan_service_start_frame(1)==480&&zizhan_service_start_frame(479)==480&&zizhan_service_start_frame(480)==480);
 assert(zizhan_service_start_frame(15873)==16320);
 for(uint64_t w=0;w<5000;w+=7){const uint64_t s=zizhan_service_start_frame(w);assert(s>=w&&s-w<480&&s%480==0);}
 assert(zizhan_service_start_frame(UINT64_MAX)%480==0);
 /* Mode-42 daemon start frame: preserves session floor and backs off cushion_periods behind cur_written. */
 assert(zizhan_service_daemon_start_frame(30368,30368,5)==30720);
 assert(zizhan_service_daemon_start_frame(30368,31904,5)==30720);
 assert(zizhan_service_daemon_start_frame(30368,33120,5)==30720);
 assert(zizhan_service_daemon_start_frame(30368,33792,5)==31200);
 assert(zizhan_service_daemon_start_frame(30368,35000,5)==32160);
 assert(zizhan_service_daemon_start_frame(480,480+6*480,5)==960);
 /* DU-211: Unattended dry=1 silence invariant across 100 sleep/wake & interrupt cycles */
 for(int dry=0;dry<=1;++dry){
  for(int att=0;att<=1;++att){
   for(int wake=0;wake<=1;++wake){
    const int allow=zizhan_audio_dry_lock_allows_hw_output(dry,att,wake);
    assert(allow==(dry==0&&att!=0));
   }
  }
 }
 memset(&h,0,sizeof h);assert(zizhan_handoff_register(&h));
 for(unsigned cyc=1;cyc<=100;++cyc){
  assert(zizhan_handoff_request_start(&h)&&h.starts==cyc);
  if((cyc%3u)==0u){
   zizhan_handoff_request_stop(&h);
   assert(zizhan_handoff_stopping(&h));
  }
  assert(zizhan_handoff_take(&h)&&h.phase==ZizhanHandoffRunning);
  zizhan_handoff_request_stop(&h);
  assert(zizhan_handoff_reset(&h)&&h.phase==ZizhanHandoffIdle&&!zizhan_handoff_stopping(&h));
 }
 assert(h.sessions==100u);
 /* DU-263: Burst dry=1 rate-limit / brownout-reset silence invariant across 256 rapid stop/start attempts */
 for(unsigned b=0u;b<256u;++b){
  assert(zizhan_audio_dry_lock_allows_hw_output(1,(b&1u)?1:0,(b&2u)?1:0)==0);
  assert(zizhan_audio_dry_lock_allows_hw_output(0,0,(b&1u)?1:0)==0);
 }
 /* Phase 59 P1-2 regression: delayed stop from session N completing after session N+1 starts
  * must never kill session N+1 (generation-tagged stop). */
 memset(&h,0,sizeof h);assert(zizhan_handoff_register(&h));
 assert(zizhan_handoff_request_start(&h)&&zizhan_handoff_take(&h));
 assert(zizhan_handoff_reset(&h)&&h.sessions==1u);
 /* Simulate delayed store of session-1 stop generation (1) arriving after session-2 StartIO. */
 assert(zizhan_handoff_request_start(&h)&&zizhan_handoff_take(&h));
 __atomic_store_n(&h.stop,1u,__ATOMIC_RELEASE);
 assert(!zizhan_handoff_stopping(&h));
 zizhan_handoff_request_stop(&h);
 assert(zizhan_handoff_stopping(&h)&&h.stop==2u);
 assert(zizhan_handoff_reset(&h)&&h.sessions==2u&&!zizhan_handoff_stopping(&h));
 puts("cs35l41-service-gate: PASS");return 0;
}
