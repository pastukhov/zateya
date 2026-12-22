#include <unity.h>
#include "voice_playout.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) {}
void tearDown(void) {}

static void test_prefill_and_dma_pacing(void) {
  voice_playout_t playout = {0};
  for (unsigned i = 1; i < VOICE_PLAYOUT_PREFILL_FRAMES; ++i)
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, i, true, i * 20));
  // The caller can prime DMA and then block on its next write without a timer.
  for (unsigned i = VOICE_PLAYOUT_PREFILL_FRAMES; i > 0; --i)
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, i, true, 320));
}

static void test_short_answer_drains_on_listening(void) {
  voice_playout_t playout = {0};
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 2, true, 10));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 2, false, 20));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 1, false, 20));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, false, 60));
}

static void test_timeout_and_dma_tail(void) {
  voice_playout_t playout = {0};
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 1, true, 0));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 1, true, 599));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 1, true, 600));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, true, 601));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, true, 680));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, false, 681));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_PREFILL_FRAMES, playout.prefill_frames);
}

static void test_dma_tail_recovers_without_rebuffer(void) {
  voice_playout_t playout = {0};
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 16, true, 0));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, true, 240));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 1, true, 319));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, true, 320));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, true, 399));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_REBUFFER, voice_playout_step(&playout, 1, 0, true, 400));
  TEST_ASSERT_EQUAL(20, playout.prefill_frames);
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, true, 401));
}

static void test_adaptive_prefill_and_clear(void) {
  voice_playout_t playout = {0};
  uint32_t now = 0;
  for (unsigned target = 16; target <= 28; target += 4) {
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, target - 1, true, now));
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, target, true, now + 20));
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, true, now + 500));
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_REBUFFER, voice_playout_step(&playout, 1, 0, true, now + 580));
    now += 600;
  }
  TEST_ASSERT_EQUAL(28, playout.prefill_frames);
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 27, true, now));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 28, true, now + 20));
  // Clear cancels current playback but retains the learned prefill size.
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 2, 1, true, now + 40));
  TEST_ASSERT_EQUAL(28, playout.prefill_frames);
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 2, 1, false, now + 60));
}

static void test_clock_wrap(void) {
  voice_playout_t playout = {0};
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 1, true, UINT32_MAX - 299));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 1, true, 299));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 1, true, 300));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 2, 1, true, UINT32_MAX - 99));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 2, 16, true, UINT32_MAX - 50));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 2, 0, true, UINT32_MAX - 39));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 2, 0, true, 39));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_REBUFFER, voice_playout_step(&playout, 2, 0, true, 40));
}

static void test_clean_long_answer_reduces_prefill(void) {
  voice_playout_t playout = { .prefill_frames = 28 };
  uint32_t now = 0;
  for (unsigned target = 28; target >= 16; target -= 4) {
    for (unsigned i = 0; i < VOICE_PLAYOUT_CLEAN_FRAMES; ++i) {
      TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME,
          voice_playout_step(&playout, 1, target, true, now));
      now += VOICE_PLAYOUT_FRAME_MS;
    }
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, false, now));
    TEST_ASSERT_EQUAL(target > 16 ? target - 4 : 16, playout.prefill_frames);
  }

  playout.prefill_frames = 20;
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 1, false, now));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, false, now + 20));
  TEST_ASSERT_EQUAL(20, playout.prefill_frames);
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_prefill_and_dma_pacing);
  RUN_TEST(test_short_answer_drains_on_listening);
  RUN_TEST(test_timeout_and_dma_tail);
  RUN_TEST(test_dma_tail_recovers_without_rebuffer);
  RUN_TEST(test_adaptive_prefill_and_clear);
  RUN_TEST(test_clock_wrap);
  RUN_TEST(test_clean_long_answer_reduces_prefill);
  return UNITY_END();
}
