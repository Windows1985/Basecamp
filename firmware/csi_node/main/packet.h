/*
 * The datagram a node sends for every CSI frame. server/csi_ingest.py reads it.
 *
 * Little-endian, no padding. tests/test_csi_node.py compiles this file on the PC and feeds
 * the result to the Python parser, so the two cannot drift apart unnoticed.
 */
#pragma once

#include <stdint.h>
#include <string.h>

#define CSI_PACKET_VERSION 1
#define CSI_SUBCARRIERS 64   /* legacy training field of a 20 MHz frame */
#define CSI_PACKET_BYTES (sizeof(csi_packet_t))

typedef struct __attribute__((packed)) {
    char magic[4];           /* "BCSI" */
    uint8_t version;
    uint8_t node_id;
    int8_t rssi;             /* dBm */
    uint8_t agc_gain;        /* receiver gain for this frame, in the PHY's own units */
    int8_t fft_gain;
    uint8_t reserved[3];
    uint32_t sequence;       /* counts every frame, sent or not, so the Pi can see losses */
    int8_t csi[2 * CSI_SUBCARRIERS];   /* imaginary, real; subcarriers 0..31, -32..-1 */
} csi_packet_t;

static inline void csi_packet_fill(csi_packet_t *packet, uint8_t node_id, uint32_t sequence,
                                   int8_t rssi, uint8_t agc_gain, int8_t fft_gain,
                                   const int8_t *csi)
{
    memset(packet, 0, sizeof(*packet));
    memcpy(packet->magic, "BCSI", 4);
    packet->version = CSI_PACKET_VERSION;
    packet->node_id = node_id;
    packet->rssi = rssi;
    packet->agc_gain = agc_gain;
    packet->fft_gain = fft_gain;
    packet->sequence = sequence;
    memcpy(packet->csi, csi, sizeof(packet->csi));
}
