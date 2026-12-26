#include <unity.h>
#include <string.h>
#include "voice_ws_tx.h"
#include "../test_main/fakes/hw_fakes.c"

static const uint8_t mask[] = {0x12, 0x34, 0x56, 0x78};

void setUp(void) {}
void tearDown(void) {}

static void test_pcm_frame_is_masked_in_one_buffer(void) {
  voice_ws_tx_t tx = {0};
  uint8_t pcm[960];
  memset(pcm, 0xab, sizeof(pcm));
  TEST_ASSERT_TRUE(voice_ws_tx_begin(&tx, 2, pcm, sizeof(pcm), mask));
  const uint8_t header[] = {0x82, 0xfe, 0x03, 0xc0, 0x12, 0x34, 0x56, 0x78};
  TEST_ASSERT_EQUAL_UINT(sizeof(pcm) + sizeof(header), tx.length);
  TEST_ASSERT_EQUAL_MEMORY(header, tx.bytes, sizeof(header));
  for (size_t i = 0; i < sizeof(pcm); ++i) {
    TEST_ASSERT_EQUAL_UINT8(pcm[i], tx.bytes[sizeof(header) + i] ^ mask[i % 4]);
  }
}

static void test_delayed_partial_write_cannot_interleave_pong(void) {
  voice_ws_tx_t tx = {0};
  const char payload[] = "played:123";
  TEST_ASSERT_TRUE(voice_ws_tx_begin(&tx, 1, payload, strlen(payload), mask));
  uint8_t expected[32];
  memcpy(expected, tx.bytes, tx.length);
  const size_t frame_length = tx.length;
  TEST_ASSERT_EQUAL(VOICE_WS_TX_WAIT, voice_ws_tx_advance(&tx, 0));
  TEST_ASSERT_EQUAL_UINT(0, tx.offset);
  TEST_ASSERT_EQUAL(VOICE_WS_TX_PROGRESS, voice_ws_tx_advance(&tx, 3));
  TEST_ASSERT_FALSE(voice_ws_tx_begin(&tx, 10, NULL, 0, mask));
  TEST_ASSERT_EQUAL(VOICE_WS_TX_WAIT, voice_ws_tx_advance(&tx, 0));
  TEST_ASSERT_EQUAL_UINT(3, tx.offset);
  TEST_ASSERT_EQUAL_MEMORY(expected, tx.bytes, frame_length);
  TEST_ASSERT_EQUAL(VOICE_WS_TX_COMPLETE, voice_ws_tx_advance(&tx, frame_length - 3));
  TEST_ASSERT_FALSE(voice_ws_tx_pending(&tx));
  TEST_ASSERT_TRUE(voice_ws_tx_begin(&tx, 10, NULL, 0, mask));
  const uint8_t pong[] = {0x8a, 0x80, 0x12, 0x34, 0x56, 0x78};
  TEST_ASSERT_EQUAL_MEMORY(pong, tx.bytes, sizeof(pong));
}

static void test_invalid_sizes_and_failed_writes_do_not_advance(void) {
  voice_ws_tx_t tx = {0};
  char payload[126] = {0};
  TEST_ASSERT_FALSE(voice_ws_tx_begin(&tx, 10, payload, sizeof(payload), mask));
  TEST_ASSERT_FALSE(voice_ws_tx_begin(&tx, 2, payload, 961, mask));
  TEST_ASSERT_TRUE(voice_ws_tx_begin(&tx, 1, payload, 1, mask));
  TEST_ASSERT_EQUAL(VOICE_WS_TX_ERROR, voice_ws_tx_advance(&tx, -1));
  TEST_ASSERT_EQUAL(VOICE_WS_TX_ERROR, voice_ws_tx_advance(&tx, tx.length + 1));
  TEST_ASSERT_EQUAL_UINT(0, tx.offset);
}

static void test_mic_backlog_drains_without_blocking_on_read(void) {
  TEST_ASSERT_GREATER_OR_EQUAL(400, VOICE_WS_MIC_FRAMES * 20);
  TEST_ASSERT_EQUAL(2200, voice_ws_stall_ms(true, 500));
  TEST_ASSERT_EQUAL(4000, voice_ws_stall_ms(true, 499));
  TEST_ASSERT_EQUAL(4000, voice_ws_stall_ms(false, 500));
  TEST_ASSERT_EQUAL(0, voice_ws_poll_ms(4, false, false));
  TEST_ASSERT_EQUAL(2, voice_ws_poll_ms(4, true, true));
  TEST_ASSERT_EQUAL(2, voice_ws_poll_ms(0, false, true));
  TEST_ASSERT_EQUAL(10, voice_ws_poll_ms(0, false, false));
}

static void test_resume_requires_an_automatic_live_turn(void) {
  bool paused_sent = true;
  TEST_ASSERT_FALSE(voice_ws_resume(false, true, &paused_sent));
  TEST_ASSERT_FALSE(voice_ws_resume(true, false, &paused_sent));
  TEST_ASSERT_TRUE(voice_ws_resume(true, true, &paused_sent));
  TEST_ASSERT_FALSE(paused_sent);
  TEST_ASSERT_FALSE(voice_ws_resume(true, true, &paused_sent));
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_resume_requires_an_automatic_live_turn);
  RUN_TEST(test_mic_backlog_drains_without_blocking_on_read);
  RUN_TEST(test_pcm_frame_is_masked_in_one_buffer);
  RUN_TEST(test_delayed_partial_write_cannot_interleave_pong);
  RUN_TEST(test_invalid_sizes_and_failed_writes_do_not_advance);
  return UNITY_END();
}
