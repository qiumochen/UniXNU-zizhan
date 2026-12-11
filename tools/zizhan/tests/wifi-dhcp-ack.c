/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include "PongWifiLease.h"
int main(void) {
  unsigned char mac[6]={2,3,4,5,6,7};
  unsigned char b[280]={2,1,6};
  unsigned char options[]={0,53,1,5,1,4,255,255,255,0,3,4,192,0,2,1,6,8,192,0,2,2,192,0,2,3,51,4,0,0,0,30,255};
  memcpy(b+16,(unsigned char[]){192,0,2,9},4);
  memcpy(b+28,mac,6); memcpy(b+236,"\x63\x82\x53\x63",4); memcpy(b+240,options,sizeof options);
  struct pong_wifi_lease lease={0};
  assert(pong_wifi_dhcp_fields(b,240+sizeof options,mac,&lease)==5 && lease.version==PONG_WIFI_LEASE_VERSION && lease.dns_count==2 && lease.router[3]==1);
  struct pong_wifi_lease_tracker t={0};
  unsigned char req[8]={1,0,0,0,11,0,0,0};
  pong_wifi_lease_link(&t,true);
  pong_wifi_lease_packet(&t,true,3,req,&lease,10);
  b[4]=12;
  pong_wifi_lease_packet(&t,false,5,b,&lease,11);
  assert(!pong_wifi_lease_snapshot(&t,11).version);
  b[4]=11;
  pong_wifi_lease_packet(&t,false,5,b,&lease,11);
  assert(pong_wifi_lease_snapshot(&t,40).sequence==1);
  assert(!pong_wifi_lease_snapshot(&t,41).version);
  req[4]=b[4]=13;
  struct pong_wifi_lease replacement=lease;
  replacement.router[3]=254;
  replacement.dns[0][3]=53;
  pong_wifi_lease_packet(&t,true,3,req,&lease,35);
  pong_wifi_lease_packet(&t,false,5,b,&replacement,36);
  struct pong_wifi_lease renewed=pong_wifi_lease_snapshot(&t,41);
  assert(renewed.sequence==2 && renewed.router[3]==254 && renewed.dns[0][3]==53);
  struct pong_wifi_lease empty={0};
  req[4]=b[4]=14;
  pong_wifi_lease_packet(&t,true,3,req,&empty,42);
  pong_wifi_lease_packet(&t,false,6,b,&empty,43);
  assert(!pong_wifi_lease_snapshot(&t,43).version);
  pong_wifi_lease_link(&t,false);
  pong_wifi_lease_link(&t,true);
  assert(pong_wifi_lease_snapshot(&t,44).link==3 && !pong_wifi_lease_snapshot(&t,44).version);
  pong_wifi_lease_packet(&t,false,5,b,&lease,45);
  assert(!pong_wifi_lease_snapshot(&t,45).version);
  req[4]=b[4]=15;
  pong_wifi_lease_packet(&t,true,3,req,&lease,46);
  pong_wifi_lease_packet(&t,false,5,b,&lease,47);
  assert(pong_wifi_lease_snapshot(&t,47).link==3 && pong_wifi_lease_snapshot(&t,47).sequence==4);
  pong_wifi_lease_packet(&t,true,7,req,&empty,48);
  assert(!pong_wifi_lease_snapshot(&t,48).version);
  lease.version=0; b[28]^=1;
  assert(!pong_wifi_dhcp_fields(b,sizeof b,mac,&lease) && !lease.version);
  b[28]^=1;
  assert(!pong_wifi_dhcp_fields(b,250,mac,&lease) && !lease.version);
  b[240]=121; b[241]=0; memcpy(b+242,options+1,sizeof(options)-1);
  assert(pong_wifi_dhcp_fields(b,241+sizeof options,mac,&lease)==5 && !lease.version);

  /* F-02: DHCP timeline from link-on to the first ACK of that link. */
  struct pong_wifi_dhcp_timeline tl={0};
  pong_wifi_dhcp_timeline_packet(&tl,true,1,5);            /* before link-on: ignored */
  assert(!tl.out_total);
  pong_wifi_dhcp_timeline_link(&tl,true,1000);
  assert(tl.links==1 && pong_wifi_dhcp_timeline_class(&tl)==PONG_WIFI_DHCP_PENDING);
  pong_wifi_dhcp_timeline_packet(&tl,true,1,1010);
  pong_wifi_dhcp_timeline_packet(&tl,false,2,1020);
  pong_wifi_dhcp_timeline_packet(&tl,true,3,1030);
  pong_wifi_dhcp_timeline_packet(&tl,false,5,1250);
  assert(tl.acked && tl.ack_ms==250 && pong_wifi_dhcp_timeline_class(&tl)==PONG_WIFI_DHCP_DIRECT);
  pong_wifi_dhcp_timeline_packet(&tl,true,3,9000);           /* renewals do not move it */
  assert(tl.out_total==2 && tl.ack_ms==250);
  /* The attended pattern, out 6 / in 2, case A: four DISCOVERs lost before the OFFER. */
  pong_wifi_dhcp_timeline_link(&tl,false,20000);
  pong_wifi_dhcp_timeline_link(&tl,true,30000);
  assert(tl.links==2 && !tl.acked && !tl.out_total);
  for(unsigned i=0;i<5;++i) { pong_wifi_dhcp_timeline_packet(&tl,true,1,30000+i*1000); }
  pong_wifi_dhcp_timeline_packet(&tl,false,2,34100);
  pong_wifi_dhcp_timeline_packet(&tl,true,3,34110);
  pong_wifi_dhcp_timeline_packet(&tl,false,5,34200);
  assert(tl.out_total==6 && tl.out_discover==5 && tl.in_offer==1 && tl.ack_ms==4200);
  assert(pong_wifi_dhcp_timeline_class(&tl)==PONG_WIFI_DHCP_LOST_DISCOVER);
  /* Case B: INIT-REBOOT of a lease from another network, ignored by the server, then INIT. */
  pong_wifi_dhcp_timeline_link(&tl,false,40000);
  pong_wifi_dhcp_timeline_link(&tl,true,50000);
  for(unsigned i=0;i<4;++i) { pong_wifi_dhcp_timeline_packet(&tl,true,3,50000+i*1000); }
  pong_wifi_dhcp_timeline_packet(&tl,true,1,58000);
  pong_wifi_dhcp_timeline_packet(&tl,false,2,58050);
  pong_wifi_dhcp_timeline_packet(&tl,true,3,58060);
  pong_wifi_dhcp_timeline_packet(&tl,false,5,58100);
  assert(tl.first_out_type==3 && tl.out_request==5 && tl.out_discover==1 && tl.ack_ms==8100);
  assert(pong_wifi_dhcp_timeline_class(&tl)==PONG_WIFI_DHCP_STALE_REBOOT);
  assert(!strcmp(pong_wifi_dhcp_delay_name(PONG_WIFI_DHCP_STALE_REBOOT),"stale-init-reboot"));
  /* A NAKed INIT-REBOOT is the same class. */
  pong_wifi_dhcp_timeline_link(&tl,false,60000);
  pong_wifi_dhcp_timeline_link(&tl,true,61000);
  pong_wifi_dhcp_timeline_packet(&tl,true,3,61010);
  pong_wifi_dhcp_timeline_packet(&tl,false,6,61020);
  pong_wifi_dhcp_timeline_packet(&tl,true,1,61030);
  pong_wifi_dhcp_timeline_packet(&tl,false,2,61040);
  pong_wifi_dhcp_timeline_packet(&tl,true,3,61050);
  pong_wifi_dhcp_timeline_packet(&tl,false,5,61060);
  assert(tl.in_nak==1 && pong_wifi_dhcp_timeline_class(&tl)==PONG_WIFI_DHCP_STALE_REBOOT);
  assert(tl.links==4);

  /* F-02 (lost-discover): inhibit 802.11 PS during bounded initial DHCP window until ACK. */
  pong_wifi_dhcp_timeline_link(&tl,false,70000);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,70000)==0);
  pong_wifi_dhcp_timeline_link(&tl,true,80000);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,80000)==1);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,80000+PONG_WIFI_DHCP_PS_HOLD_MS-1)==1);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,80000+PONG_WIFI_DHCP_PS_HOLD_MS)==0);
  pong_wifi_dhcp_timeline_packet(&tl,false,5,81500);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,81501)==0);

  /* DU-193: DHCP T1/T2 renewal, AP disconnect/reconnect burst (10 cycles) & truncated-option fuzz */
  struct pong_wifi_lease_tracker rt={0};
  for(unsigned cyc=0;cyc<10;++cyc){
    pong_wifi_lease_link(&rt,true);
    unsigned char rq[8]={1,0,0,0,(unsigned char)(20+cyc),0,0,0};
    unsigned char ackp[280];
    memcpy(ackp,b,sizeof ackp);
    memcpy(ackp+240,options,sizeof options);
    ackp[4]=rq[4];
    struct pong_wifi_lease l_init={0};
    assert(pong_wifi_dhcp_fields(ackp,240+sizeof options,mac,&l_init)==5);
    pong_wifi_lease_packet(&rt,true,3,rq,&l_init,100+cyc*100);
    pong_wifi_lease_packet(&rt,false,5,ackp,&l_init,101+cyc*100);
    /* T1 renewal (halfway through 30 s lease) updates lease sequence seamlessly */
    rq[4]=ackp[4]=(unsigned char)(40+cyc);
    struct pong_wifi_lease l_t1=l_init;
    l_t1.dns[0][3]=(unsigned char)(10+cyc);
    pong_wifi_lease_packet(&rt,true,3,rq,&l_init,116+cyc*100);
    pong_wifi_lease_packet(&rt,false,5,ackp,&l_t1,117+cyc*100);
    struct pong_wifi_lease snap_t1=pong_wifi_lease_snapshot(&rt,140+cyc*100);
    assert(snap_t1.version==PONG_WIFI_LEASE_VERSION && snap_t1.dns[0][3]==(unsigned char)(10+cyc));
    /* T2 expiry clears stale lease cleanly */
    assert(!pong_wifi_lease_snapshot(&rt,148+cyc*100).version);
    /* AP disconnect invalidates active lease immediately */
    pong_wifi_lease_link(&rt,false);
    assert(!pong_wifi_lease_snapshot(&rt,120+cyc*100).version);
  }
  /* Truncated / malformed DHCP packet lengths must never OOB read */
  for(size_t tlen=0;tlen<248;++tlen){
    struct pong_wifi_lease tmp={0};
    (void)pong_wifi_dhcp_fields(b,tlen,mac,&tmp);
  }

  /* DU-245: 10s+ slow DHCP ACK (Wave A 10861ms backoff) & roaming BSSID link-bounce boundary */
  pong_wifi_dhcp_timeline_link(&tl,false,200000);
  pong_wifi_dhcp_timeline_link(&tl,true,201000);
  pong_wifi_dhcp_timeline_packet(&tl,true,1,201050);
  pong_wifi_dhcp_timeline_packet(&tl,true,1,203050);
  pong_wifi_dhcp_timeline_packet(&tl,true,1,207050);
  pong_wifi_dhcp_timeline_packet(&tl,true,1,211800);
  pong_wifi_dhcp_timeline_packet(&tl,false,2,211830);
  pong_wifi_dhcp_timeline_packet(&tl,true,3,211840);
  pong_wifi_dhcp_timeline_packet(&tl,false,5,211861);
  assert(tl.out_discover==4 && tl.ack_ms==10861);
  assert(pong_wifi_dhcp_timeline_class(&tl)==PONG_WIFI_DHCP_LOST_DISCOVER);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,211862)==0);
  /* Rapid roaming link bounce resets counters cleanly and re-arms bounded PS hold */
  pong_wifi_dhcp_timeline_link(&tl,false,220000);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,220001)==0);
  pong_wifi_dhcp_timeline_link(&tl,true,220500);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,220500)==1);
  assert(pong_wifi_dhcp_ps_inhibit(&tl,220500+PONG_WIFI_DHCP_PS_HOLD_MS)==0);

  /* DU-278: 50 consecutive multi-AP BSSID roaming re-associations & DHCP renewals + malformed zero-len guard */
  struct pong_wifi_lease_tracker roam={0};
  for(unsigned r=0;r<50;++r){
    const uint64_t t_ms=500000ULL+(uint64_t)r*20000ULL;
    const uint64_t t_sec=10000ULL+(uint64_t)r*100ULL;
    pong_wifi_dhcp_timeline_link(&tl,false,t_ms);
    pong_wifi_lease_link(&roam,false);
    pong_wifi_dhcp_timeline_link(&tl,true,t_ms+200ULL);
    pong_wifi_lease_link(&roam,true);
    assert(pong_wifi_dhcp_ps_inhibit(&tl,t_ms+200ULL)==1);
    unsigned char rq[8]={1,0,0,0,(unsigned char)(100+(r&0x7f)),0,0,0};
    unsigned char ackp[280];
    memcpy(ackp,b,sizeof ackp);
    memcpy(ackp+240,options,sizeof options);
    ackp[4]=rq[4];
    struct pong_wifi_lease lr={0};
    assert(pong_wifi_dhcp_fields(ackp,240+sizeof options,mac,&lr)==5);
    lr.dns[0][3]=(unsigned char)(10+(r%200));
    pong_wifi_lease_packet(&roam,true,3,rq,&lr,t_sec);
    pong_wifi_lease_packet(&roam,false,5,ackp,&lr,t_sec+1ULL);
    pong_wifi_dhcp_timeline_packet(&tl,true,1,t_ms+250ULL);
    pong_wifi_dhcp_timeline_packet(&tl,false,5,t_ms+400ULL);
    assert(pong_wifi_dhcp_ps_inhibit(&tl,t_ms+401ULL)==0);
    struct pong_wifi_lease snap_r=pong_wifi_lease_snapshot(&roam,t_sec+5ULL);
    assert(snap_r.version==PONG_WIFI_LEASE_VERSION && snap_r.dns[0][3]==(unsigned char)(10+(r%200)));
  }
  /* Malformed all-zero / short frames must never mutate tracker or OOB read */
  unsigned char zero_pkt[32];
  memset(zero_pkt,0,sizeof zero_pkt);
  struct pong_wifi_lease z_out={0};
  assert(pong_wifi_dhcp_fields(zero_pkt,0,mac,&z_out)==0);
  assert(pong_wifi_dhcp_fields(zero_pkt,sizeof zero_pkt,mac,&z_out)==0);
}
