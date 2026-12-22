#include <unity.h>
#include "voice_playout.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) {}
void tearDown(void) {}

static void test_prefill_and_pacing(void) {
  voice_playout_t playout = {0};
  for (unsigned i = 1; i < 6; ++i)
    TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, i, true, i * 20));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 6, true, 120));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 5, true, 120));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 4, true, 120));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 3, true, 121));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 3, true, 139));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 3, true, 140));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 2, true, 140));
}

static void test_short_answer_drains_on_listening(void) {
  voice_playout_t playout = {0};
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 2, true, 10));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 2, false, 20));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 1, false, 20));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 0, false, 60));
}

static void test_timeout_rebuffer_and_clear_reset(void) {
  voice_playout_t playout = {0};
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 1, true, 0));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 1, true, 199));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 1, true, 200));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_REBUFFER, voice_playout_step(&playout, 1, 0, true, 220));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 1, true, 221));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 2, 1, true, 421));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 2, 6, true, 422));
}

static void test_clock_wrap(void) {
  voice_playout_t playout = {0};
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 6, true, UINT32_MAX - 9));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 5, true, UINT32_MAX - 9));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 4, true, UINT32_MAX - 9));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_WAIT, voice_playout_step(&playout, 1, 3, true, 0));
  TEST_ASSERT_EQUAL(VOICE_PLAYOUT_FRAME, voice_playout_step(&playout, 1, 3, true, 10));
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_prefill_and_pacing);
  RUN_TEST(test_short_answer_drains_on_listening);
  RUN_TEST(test_timeout_rebuffer_and_clear_reset);
  RUN_TEST(test_clock_wrap);
  return UNITY_END();
}
