#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include "../../../drivers/PongPower/PongDsiLease.h"

static uint32_t state, active;
static unsigned transfers;
static void *client(void *argument)
{
    uint32_t owner = (uint32_t)(uintptr_t)argument;
    for (unsigned i = 0; i < 10000; i++) {
        while (!pong_dsi_lease_try(&state, owner)) sched_yield();
        assert(__atomic_fetch_add(&active, 1u, __ATOMIC_RELAXED) == 0);
        ++transfers;
        assert(__atomic_fetch_sub(&active, 1u, __ATOMIC_RELAXED) == 1);
        assert(pong_dsi_lease_release(&state, owner));
    }
    return NULL;
}
int main(void)
{
    assert(!pong_dsi_lease_try(&state, 0));
    assert(!pong_dsi_lease_try(&state, 4));
    assert(pong_dsi_lease_try(&state, PongDsiTiming));
    assert(!pong_dsi_lease_try(&state, PongDsiTiming));
    assert(!pong_dsi_lease_try(&state, PongDsiPower));
    assert(!pong_dsi_lease_release(&state, PongDsiBacklight));
    assert(state == PongDsiTiming);
    /* A still-active timed-out DMA keeps ownership; the other user waits. */
    assert(!pong_dsi_lease_try(&state, PongDsiBacklight));
    assert(pong_dsi_lease_release(&state, PongDsiTiming));
    assert(!pong_dsi_lease_release(&state, PongDsiTiming));
    pthread_t timing, backlight, power;
    assert(!pthread_create(&timing, NULL, client, (void *)(uintptr_t)PongDsiTiming));
    assert(!pthread_create(&backlight, NULL, client, (void *)(uintptr_t)PongDsiBacklight));
    assert(!pthread_create(&power, NULL, client, (void *)(uintptr_t)PongDsiPower));
    assert(!pthread_join(timing, NULL));
    assert(!pthread_join(backlight, NULL));
    assert(!pthread_join(power, NULL));
    assert(!state && !active && transfers == 30000);

    /* DU-296: 6-thread multi-client contention + wrong-owner release resistance */
    transfers = 0;
    pthread_t extra[6];
    const uint32_t owners[6] = {
        PongDsiTiming, PongDsiBacklight, PongDsiPower,
        PongDsiTiming, PongDsiBacklight, PongDsiPower,
    };
    for (unsigned i = 0; i < 6; ++i) {
        assert(!pthread_create(&extra[i], NULL, client, (void *)(uintptr_t)owners[i]));
    }
    for (unsigned i = 0; i < 6; ++i) {
        assert(!pthread_join(extra[i], NULL));
    }
    assert(!state && !active && transfers == 60000);
    /* Verify every valid owner blocks every other owner and rejects foreign release */
    for (uint32_t o = PongDsiTiming; o <= PongDsiPower; ++o) {
        assert(pong_dsi_lease_try(&state, o));
        for (uint32_t other = 0; other <= 5; ++other) {
            assert(!pong_dsi_lease_try(&state, other));
            if (other != o) {
                assert(!pong_dsi_lease_release(&state, other));
            }
        }
        assert(pong_dsi_lease_release(&state, o));
    }
    puts("PASS: DSI lease rejects wrong owners, retains busy ownership and serializes timing/backlight/power clients");
}
