#include "voice_test_link.h"
#include <string.h>

void voice_test_link_reset(voice_test_link_t *link) {
  memset(link, 0, sizeof(*link));
}

static void record_max(unsigned *maximum, unsigned *frame, uint32_t elapsed, unsigned number) {
  if (!*frame || elapsed > *maximum) {
    *maximum = elapsed;
    *frame = number;
  }
}

void voice_test_link_tx(voice_test_link_t *link, uint32_t now_ms) {
  if (link->tx_count >= VOICE_TEST_LINK_MAX_FRAMES) return;
  unsigned number = ++link->tx_count;
  if (number > 1)
    record_max(&link->stats.tx_gap_ms, &link->stats.tx_gap_frame,
               now_ms - link->tx_at[number - 2], number);
  link->tx_at[number - 1] = now_ms;
}

void voice_test_link_rx(voice_test_link_t *link, uint32_t now_ms) {
  if (link->rx_count >= VOICE_TEST_LINK_MAX_FRAMES) return;
  unsigned number = ++link->rx_count;
  if (number > 1)
    record_max(&link->stats.rx_gap_ms, &link->stats.rx_gap_frame,
               now_ms - link->last_rx_ms, number);
  link->last_rx_ms = now_ms;
  if (number <= link->tx_count)
    record_max(&link->stats.echo_ms, &link->stats.echo_frame,
               now_ms - link->tx_at[number - 1], number);
}
