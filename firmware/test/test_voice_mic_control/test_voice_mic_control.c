#include <unity.h>
#include "voice_mic_control.h"
#include "voice_ws_tx.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) {}
void tearDown(void) {}

static void test_interruption_survives_queue_and_tls_retry(void) {
  int16_t input[480] = {0}, queued[480];
  input[479] = -1234;
  TEST_ASSERT_EQUAL(VOICE_MIC_OVERLAP_SIGNAL, voice_mic_copy(queued, input, 480, true));
  TEST_ASSERT_EQUAL_MEMORY(input, queued, sizeof(input));
  voice_ws_tx_t tx = {0};
  uint8_t mask[] = {7, 9, 2, 1};
  TEST_ASSERT_TRUE(voice_ws_tx_begin(&tx, 2, queued, sizeof(queued), mask));
  TEST_ASSERT_EQUAL(VOICE_WS_TX_WAIT, voice_ws_tx_advance(&tx, 0));
  TEST_ASSERT_EQUAL(VOICE_WS_TX_PROGRESS, voice_ws_tx_advance(&tx, 30));
  for (size_t i = 0; i < sizeof(input); ++i)
    TEST_ASSERT_EQUAL_UINT8(((uint8_t *)input)[i], tx.bytes[8+i] ^ mask[i%4]);
}

static void test_silence_listening_and_standby(void) {
  int16_t input[480] = {0}, queued[480] = {0};
  TEST_ASSERT_EQUAL(VOICE_MIC_OVERLAP_SILENT, voice_mic_copy(queued, input, 480, true));
  input[0] = 1234;
  TEST_ASSERT_EQUAL(VOICE_MIC_NORMAL, voice_mic_copy(queued, input, 480, false));
  TEST_ASSERT_EQUAL_MEMORY(input, queued, sizeof(input));
  queued[320] = 4321;
  TEST_ASSERT_EQUAL(VOICE_MIC_NORMAL, voice_mic_copy(queued, input, 320, false));
  TEST_ASSERT_EQUAL_MEMORY(input, queued, 320 * sizeof(*input));
  TEST_ASSERT_EQUAL_INT16(4321, queued[320]);
}

static void test_partial_dma_and_stop_before_rate_change(void) {
  voice_mic_reader_t reader = {.samples = 320};
  TEST_ASSERT_EQUAL(640, voice_mic_remaining(&reader));
  TEST_ASSERT_FALSE(voice_mic_advance(&reader, 319));
  TEST_ASSERT_FALSE(voice_mic_advance(&reader, 0));
  TEST_ASSERT_EQUAL(321, voice_mic_remaining(&reader));
  TEST_ASSERT_TRUE(voice_mic_advance(&reader, 321));
  TEST_ASSERT_EQUAL(640, voice_mic_remaining(&reader));
  TEST_ASSERT_FALSE(voice_mic_advance(&reader, 160));
  reader = (voice_mic_reader_t){.samples = 480};
  TEST_ASSERT_EQUAL(960, voice_mic_remaining(&reader));
  TEST_ASSERT_TRUE(voice_mic_advance(&reader, 960));
}

static void test_transport_gaps_and_phase_boundary(void) {
  voice_mic_timing_t timing = {0};
  voice_mic_mark(&timing, 100, 320);
  voice_mic_mark(&timing, 120, 320);
  voice_mic_mark(&timing, 900, 480);
  TEST_ASSERT_EQUAL(20, timing.max_gap_ms);
  voice_mic_mark(&timing, 1200, 480);
  TEST_ASSERT_EQUAL(300, timing.max_gap_ms);
  TEST_ASSERT_EQUAL(1, timing.late);
  timing = (voice_mic_timing_t){0};
  voice_mic_mark(&timing, UINT32_MAX-9, 480);
  voice_mic_mark(&timing, 10, 480);
  TEST_ASSERT_EQUAL(20, timing.max_gap_ms);
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_partial_dma_and_stop_before_rate_change);
  RUN_TEST(test_transport_gaps_and_phase_boundary);
  RUN_TEST(test_interruption_survives_queue_and_tls_retry);
  RUN_TEST(test_silence_listening_and_standby);
  return UNITY_END();
}
