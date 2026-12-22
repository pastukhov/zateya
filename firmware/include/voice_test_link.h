#pragma once
#include <stdint.h>

#define VOICE_TEST_LINK_MAX_FRAMES 500u

typedef struct {
  unsigned tx_gap_ms, tx_gap_frame;
  unsigned rx_gap_ms, rx_gap_frame;
  unsigned echo_ms, echo_frame;
  unsigned read_ms, read_frame;
} voice_test_link_stats_t;

typedef struct {
  voice_test_link_stats_t stats;
  uint32_t tx_at[VOICE_TEST_LINK_MAX_FRAMES];
  unsigned tx_count, rx_count;
  uint32_t last_rx_ms;
} voice_test_link_t;

/* A single worker owns the tracker. Frame numbers are 1-based, and each
 * timestamp is sampled on the same monotonic clock. Echo measures the
 * WSS/TCP path from completion of device send to receipt of device echo. */
void voice_test_link_reset(voice_test_link_t *link);
void voice_test_link_tx(voice_test_link_t *link, uint32_t now_ms);
void voice_test_link_rx(voice_test_link_t *link, uint32_t now_ms);
