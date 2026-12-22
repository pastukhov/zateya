#include <unity.h>
#include "voice_mic_control.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) {}
void tearDown(void) {}

static void test_speaking_and_buffer_keep_duplex_muted(void) {
  TEST_ASSERT_TRUE(voice_mic_control_muted(true, true, 0, false, 0, 1000));
  TEST_ASSERT_TRUE(voice_mic_control_muted(true, false, 1, false, 0, 1000));
  TEST_ASSERT_FALSE(voice_mic_control_muted(true, false, 0, false, 0, 1000));
}

static void test_tail_after_dma_write(void) {
  TEST_ASSERT_TRUE(voice_mic_control_muted(true, false, 0, true, 500, 500));
  TEST_ASSERT_TRUE(voice_mic_control_muted(true, false, 0, true, 500, 799));
  TEST_ASSERT_FALSE(voice_mic_control_muted(true, false, 0, true, 500, 800));
}

static void test_standby_is_never_muted(void) {
  TEST_ASSERT_FALSE(voice_mic_control_muted(false, true, 6, true, 500, 501));
}

static void test_tail_across_clock_wrap(void) {
  TEST_ASSERT_TRUE(voice_mic_control_muted(true, false, 0, true, UINT32_MAX - 100, 198));
  TEST_ASSERT_FALSE(voice_mic_control_muted(true, false, 0, true, UINT32_MAX - 100, 199));
}

static void test_latched_capture_is_silence_even_after_gate_reopens(void) {
  int16_t pcm[480];
  for (size_t i = 0; i < 480; ++i) pcm[i] = -1234;
  TEST_ASSERT_TRUE(voice_mic_control_frame(pcm, 480, true, true, false));
  for (size_t i = 0; i < 480; ++i) TEST_ASSERT_EQUAL_INT16(0, pcm[i]);
  pcm[0] = 1234;
  TEST_ASSERT_FALSE(voice_mic_control_frame(pcm, 320, false, true, true));
  TEST_ASSERT_EQUAL_INT16(1234, pcm[0]);
  TEST_ASSERT_FALSE(voice_mic_control_frame(pcm, 480, true, false, false));
  TEST_ASSERT_EQUAL_INT16(1234, pcm[0]);
  TEST_ASSERT_TRUE(voice_mic_control_frame(pcm, 480, true, false, true));
  TEST_ASSERT_EQUAL_INT16(0, pcm[0]);
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_speaking_and_buffer_keep_duplex_muted);
  RUN_TEST(test_tail_after_dma_write);
  RUN_TEST(test_standby_is_never_muted);
  RUN_TEST(test_tail_across_clock_wrap);
  RUN_TEST(test_latched_capture_is_silence_even_after_gate_reopens);
  return UNITY_END();
}
