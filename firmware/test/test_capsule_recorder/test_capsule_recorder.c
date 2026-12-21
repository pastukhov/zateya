#include <unity.h>
#include "../test_main/fakes/hw_fakes.c"
#include "capsule_recorder.h"

void setUp(void) {}
void tearDown(void) {}

static void test_wake_held_and_release_debounced(void) {
  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, true, 0);
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 29));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 30));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 100));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 110));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 120));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, false, false, 150));
}

static void test_limit_and_rearm(void) {
  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, false, 100);
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 110));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 140));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 120139));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, true, false, 120140));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 120200));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 120210));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 120240));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 120250));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 120280));
}

static void test_error_requires_release_and_repress(void) {
  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, true, 0);
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 30));
  TEST_ASSERT_EQUAL(CAPSULE_ABORT, capsule_recorder_tick(&recorder, true, true, 50));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 500));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 510));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 540));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 550));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 580));
}

static void test_bounce_and_clock_wraparound(void) {
  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, false, UINT32_MAX - 100);
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, UINT32_MAX - 90));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, UINT32_MAX - 80));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, UINT32_MAX - 10));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 19));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, true, false, 120019));
}

static void test_toggle_press_release_then_second_press(void) {
  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, true, 0);
  capsule_recorder_set_toggle(&recorder, true);
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 30));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 60));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 100));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 130));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 150));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 160));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 170));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, true, false, 200));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 230));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 240));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 270));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 280));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 310));
}

static void test_mode_change_only_applies_to_next_recording(void) {
  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, true, 0);
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 30));
  capsule_recorder_set_toggle(&recorder, true);
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 40));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, false, false, 70));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 80));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 110));
  capsule_recorder_set_toggle(&recorder, false);
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 120));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 150));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 160));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, true, false, 190));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 200));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 230));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 240));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 270));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 280));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, false, false, 310));
}

static void test_toggle_limit_and_failure(void) {
  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, true, 0);
  capsule_recorder_set_toggle(&recorder, true);
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 30));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 40));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 70));
  TEST_ASSERT_EQUAL(CAPSULE_FINISH, capsule_recorder_tick(&recorder, false, false, 120030));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 120040));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 120070));
  TEST_ASSERT_EQUAL(CAPSULE_ABORT, capsule_recorder_tick(&recorder, true, true, 120080));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 120100));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 120110));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, false, false, 120140));
  TEST_ASSERT_EQUAL(CAPSULE_NONE, capsule_recorder_tick(&recorder, true, false, 120150));
  TEST_ASSERT_EQUAL(CAPSULE_START, capsule_recorder_tick(&recorder, true, false, 120180));
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_wake_held_and_release_debounced);
  RUN_TEST(test_limit_and_rearm);
  RUN_TEST(test_error_requires_release_and_repress);
  RUN_TEST(test_bounce_and_clock_wraparound);
  RUN_TEST(test_toggle_press_release_then_second_press);
  RUN_TEST(test_mode_change_only_applies_to_next_recording);
  RUN_TEST(test_toggle_limit_and_failure);
  return UNITY_END();
}
