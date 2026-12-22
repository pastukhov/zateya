#include <unity.h>
#include "voice_test_link.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) {}
void tearDown(void) {}

static void test_ordered_echo_tracks_distinct_maxima(void) {
  voice_test_link_t link = {0};
  voice_test_link_tx(&link, 100);
  voice_test_link_rx(&link, 110);
  voice_test_link_tx(&link, 120);
  voice_test_link_tx(&link, 180);
  voice_test_link_rx(&link, 190);
  voice_test_link_rx(&link, 200);
  TEST_ASSERT_EQUAL_UINT(60, link.stats.tx_gap_ms);
  TEST_ASSERT_EQUAL_UINT(3, link.stats.tx_gap_frame);
  TEST_ASSERT_EQUAL_UINT(80, link.stats.rx_gap_ms);
  TEST_ASSERT_EQUAL_UINT(2, link.stats.rx_gap_frame);
  TEST_ASSERT_EQUAL_UINT(70, link.stats.echo_ms);
  TEST_ASSERT_EQUAL_UINT(2, link.stats.echo_frame);
}

static void test_first_frame_and_wrap(void) {
  voice_test_link_t link = {0};
  voice_test_link_tx(&link, UINT32_MAX - 10);
  voice_test_link_rx(&link, UINT32_MAX - 5);
  TEST_ASSERT_EQUAL_UINT(0, link.stats.tx_gap_frame);
  TEST_ASSERT_EQUAL_UINT(0, link.stats.rx_gap_frame);
  TEST_ASSERT_EQUAL_UINT(5, link.stats.echo_ms);
  TEST_ASSERT_EQUAL_UINT(1, link.stats.echo_frame);
  voice_test_link_tx(&link, 9);
  voice_test_link_rx(&link, 19);
  TEST_ASSERT_EQUAL_UINT(20, link.stats.tx_gap_ms);
  TEST_ASSERT_EQUAL_UINT(25, link.stats.rx_gap_ms);
  TEST_ASSERT_EQUAL_UINT(10, link.stats.echo_ms);
  TEST_ASSERT_EQUAL_UINT(2, link.stats.echo_frame);
}

static void test_capacity_and_reset(void) {
  voice_test_link_t link = {0};
  for (unsigned i = 0; i < VOICE_TEST_LINK_MAX_FRAMES; ++i) {
    voice_test_link_tx(&link, i * 20);
    voice_test_link_rx(&link, i * 20 + i);
  }
  TEST_ASSERT_EQUAL_UINT(499, link.stats.echo_ms);
  TEST_ASSERT_EQUAL_UINT(500, link.stats.echo_frame);
  voice_test_link_tx(&link, 999999);
  voice_test_link_rx(&link, 1000000);
  TEST_ASSERT_EQUAL_UINT(500, link.tx_count);
  TEST_ASSERT_EQUAL_UINT(500, link.rx_count);
  TEST_ASSERT_EQUAL_UINT(499, link.stats.echo_ms);
  voice_test_link_reset(&link);
  TEST_ASSERT_EQUAL_UINT(0, link.stats.echo_frame);
  TEST_ASSERT_EQUAL_UINT(0, link.tx_count);
  voice_test_link_rx(&link, 10); /* unmatched echo is not an RTT sample */
  TEST_ASSERT_EQUAL_UINT(0, link.stats.echo_frame);
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_ordered_echo_tracks_distinct_maxima);
  RUN_TEST(test_first_frame_and_wrap);
  RUN_TEST(test_capacity_and_reset);
  return UNITY_END();
}
