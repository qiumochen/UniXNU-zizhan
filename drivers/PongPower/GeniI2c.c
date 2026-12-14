/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "GeniI2c.h"

static uint32_t rd(GeniI2c *g, uint32_t reg) {return g->io.read(g->io.ctx, reg);}
static void wr(GeniI2c *g, uint32_t reg, uint32_t value) {g->io.write(g->io.ctx, reg, value);}

static int prepare(GeniI2c *g, const GeniIo *io, uint8_t address, uint32_t *config, int poll)
{
    for (unsigned i = 0; i < sizeof *g; ++i) ((uint8_t *)g)[i] = 0;
    g->io = *io;
    g->address = address;
    const uint32_t proto = (rd(g, GENI_FW_REVISION) >> 8) & 0xffu, clock = rd(g, GENI_CLK_CFG);
    if (config) *config = (proto << 24) | (clock & 0xffffffu);
    if (proto != GENI_PROTO_I2C || (rd(g, GENI_IF_DISABLE) & 1u) || !(clock & 1u) || !rd(g, GENI_SCL_COUNTERS)) return -1;
    wr(g, GENI_DMA_MODE, 0);
    /* 8-bit words, 4 per FIFO word, least significant byte first on the wire. */
    wr(g, GENI_TX_PACK0, 0x7f8fe); wr(g, GENI_TX_PACK1, 0xffefe);
    wr(g, GENI_RX_PACK0, 0x7f8fe); wr(g, GENI_RX_PACK1, 0xffefe);
    wr(g, GENI_BYTE_GRAN, 0);
    wr(g, GENI_TX_WATERMARK, 0);
    wr(g, GENI_M_IRQ_CLEAR, 0xffffffffu);
    /* Exactly the bits this core handles: one the boot loader left enabled (RX watermark, RX last) would hold the level line up. */
    wr(g, GENI_M_IRQ_EN, GENI_M_IRQ_WANTED);
    const uint32_t routes = rd(g, GENI_SE_IRQ_EN);
    wr(g, GENI_SE_IRQ_EN, poll ? routes & ~15u : routes | GENI_SE_M_IRQ_EN);
    return 0;
}
int geni_i2c_prepare(GeniI2c *g, const GeniIo *io, uint8_t address, uint32_t *config)
{ return prepare(g, io, address, config, 0); }
int geni_i2c_prepare_poll(GeniI2c *g, const GeniIo *io, uint8_t address, uint32_t *config)
{ return prepare(g, io, address, config, 1); }

/* Starts one write command of length bytes (at most 52); the data goes in when the engine asks for it (TX watermark). */
static void write_command(GeniI2c *g, const uint8_t *bytes, uint32_t length, int hold)
{
    const uint32_t stale = rd(g, GENI_M_IRQ_STATUS) & GENI_M_IRQ_WANTED;
    if (stale) { wr(g, GENI_M_IRQ_CLEAR, stale); }
    for (unsigned w = 0; w < 13; ++w) { g->tx[w] = 0; }
    for (uint32_t i = 0; i < length; ++i) { g->tx[i / 4] |= (uint32_t)bytes[i] << (8 * (i % 4)); }
    g->tx_words = (uint8_t)((length + 3) / 4);
    g->length = length;
    g->hold = (uint8_t)hold;
    wr(g, GENI_TX_LEN, length);
    wr(g, GENI_M_CMD0, (GENI_OP_WRITE << 27) | ((uint32_t)g->address << 9) | (hold ? GENI_STOP_STRETCH : 0));
    wr(g, GENI_TX_WATERMARK, 1);
    g->phase = GeniTxWait;
}

int geni_i2c_start_write(GeniI2c *g, uint8_t reg, uint8_t value)
{
    if (g->phase != GeniIdle) return -1;
    g->reading = 0; g->reg = reg; g->value = value; g->error = GeniOk;
    const uint8_t bytes[2] = {reg, value};
    write_command(g, bytes, 2, 0);
    return 0;
}

int geni_i2c_start_read(GeniI2c *g, uint8_t reg)
{
    if (g->phase != GeniIdle) return -1;
    g->reading = 1; g->rx_length = 1; g->reg = reg; g->error = GeniOk;
    write_command(g, &reg, 1, 1);
    return 0;
}

int geni_i2c_start_write_bytes(GeniI2c *g, const uint8_t *bytes, uint32_t length)
{
    if (g->phase != GeniIdle || !bytes || !length || length > 8) { return -1; }
    g->reading = 0; g->error = GeniOk;
    write_command(g, bytes, length, 0);
    return 0;
}

int geni_i2c_start_read_bytes(GeniI2c *g, const uint8_t *bytes, uint32_t length, uint32_t read_length)
{
    if (g->phase != GeniIdle || !bytes || !length || length > 4 || !read_length || read_length > 4) { return -1; }
    g->reading = 1; g->rx_length = (uint8_t)read_length; g->error = GeniOk;
    write_command(g, bytes, length, 1);
    return 0;
}
int geni_i2c_start_read_block(GeniI2c *g,const uint8_t *bytes,uint32_t length,uint32_t read_length)
{
    if(g->phase!=GeniIdle||!bytes||length!=4||(read_length!=12&&read_length!=20))return -1;
    for(unsigned i=0;i<12;++i){g->rx_block[i]=0;}
    g->reading=1;g->rx_length=(uint8_t)read_length;g->error=GeniOk;
    write_command(g,bytes,length,1);return 0;
}
static int valid_burst_payload(uint32_t payload)
{
    return payload==12||payload==20||payload==24||payload==36||payload==40||payload==48;
}
int geni_i2c_start_write_burst(GeniI2c *g,const uint8_t *bytes,uint32_t length)
{
    if(g->phase!=GeniIdle||!bytes||length<16||!valid_burst_payload(length-4))return -1;
    g->reading=0;g->error=GeniOk;
    write_command(g,bytes,length,0);return 0;
}
int geni_i2c_start_read_burst(GeniI2c *g,const uint8_t *bytes,uint32_t length,uint32_t read_length)
{
    if(g->phase!=GeniIdle||!bytes||length!=4||!valid_burst_payload(read_length))return -1;
    for(unsigned i=0;i<12;++i){g->rx_block[i]=0;}
    g->reading=1;g->rx_length=(uint8_t)read_length;g->error=GeniOk;
    write_command(g,bytes,length,1);return 0;
}

static int finish(GeniI2c *g, int error, uint32_t status)
{
    g->phase = GeniIdle;
    wr(g, GENI_TX_WATERMARK, 0);
    if (!error) { g->done++; return GeniDone; }
    uint32_t rxw = rd(g, GENI_RX_FIFO_STATUS) & 0x1ffffffu;
    if (rxw > 16u) { rxw = 16u; }
    for (uint32_t i = 0; i < rxw; ++i) { (void)rd(g, GENI_RX_FIFO); }
    const uint32_t stale = rd(g, GENI_M_IRQ_STATUS) & GENI_M_IRQ_WANTED;
    if (stale) { wr(g, GENI_M_IRQ_CLEAR, stale); }
    g->error = (uint8_t)error;
    g->error_status = status;
    g->failed++;
    return GeniFailed;
}

int geni_i2c_event(GeniI2c *g, uint32_t status)
{
    if (!status) { return GeniPending; }
    switch (g->phase) {
    case GeniIdle:
        g->stray++;
        return GeniPending;
    case GeniCancelling:
        if (status & (GENI_M_CMD_CANCEL | GENI_M_CMD_DONE)) { return finish(g, GeniErrTimeout, g->error_status); }
        return GeniPending;
    case GeniAborting:
        if (status & (GENI_M_CMD_ABORT | GENI_M_CMD_DONE)) { return finish(g, GeniErrTimeout, g->error_status); }
        return GeniPending;
    default:
        break;
    }
    /* A failed command also ends with CMD_DONE; the error bits decide. */
    if (status & GENI_M_ERRORS) return finish(g, GeniErrBus, status);
    if (g->phase == GeniTxWait) {
        if (status & GENI_M_TX_WATERMARK) {
            for (unsigned i = 0; i < g->tx_words; ++i) wr(g, GENI_TX_FIFO, g->tx[i]);
            wr(g, GENI_TX_WATERMARK, 0);
            g->phase = GeniWriteDone;
        }
        if (!(status & GENI_M_CMD_DONE)) return GeniPending;
        if (g->phase == GeniTxWait) return finish(g, GeniErrState, status);  /* done before the data went in */
    }
    if (!(status & GENI_M_CMD_DONE)) return GeniPending;
    if (g->phase == GeniWriteDone) {
        if (!g->reading) return finish(g, GeniOk, 0);
        wr(g, GENI_RX_LEN, g->rx_length);
        wr(g, GENI_M_CMD0, (GENI_OP_READ << 27) | ((uint32_t)g->address << 9));
        g->phase = GeniReadDone;
        return GeniPending;
    }
    /* GeniReadDone */
    const unsigned words=(g->rx_length+3)/4;
    if (!words||words>12||(rd(g, GENI_RX_FIFO_STATUS)&0x1ffffffu)<words) return finish(g, GeniErrNoData, status);
    for(unsigned i=0;i<words;++i)g->rx_block[i]=rd(g,GENI_RX_FIFO);
    g->rx = g->rx_block[0];
    g->data = (uint8_t)g->rx;
    return finish(g, GeniOk, 0);
}

int geni_i2c_poll(GeniI2c *g)
{
    const uint32_t status = rd(g, GENI_M_IRQ_STATUS);
    if (status) wr(g, GENI_M_IRQ_CLEAR, status);
    return g->phase == GeniIdle ? GeniPending : geni_i2c_event(g, status);
}

int geni_i2c_timeout(GeniI2c *g)
{
    switch (g->phase) {
    case GeniIdle:
        return GeniPending;
    case GeniCancelling:
        wr(g, GENI_M_CMD_CTRL, GENI_CMD_CTRL_ABORT);
        g->phase = GeniAborting;
        return GeniPending;
    case GeniAborting:
        return finish(g, GeniErrTimeout, g->error_status);
    default:
        g->timeouts++;
        g->error_status = rd(g, GENI_M_IRQ_STATUS);
        wr(g, GENI_TX_WATERMARK, 0);
        wr(g, GENI_M_CMD_CTRL, GENI_CMD_CTRL_CANCEL);
        g->phase = GeniCancelling;
        return GeniPending;
    }
}
