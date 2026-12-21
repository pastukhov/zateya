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

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_wake_held_and_release_debounced);
  RUN_TEST(test_limit_and_rearm);
  RUN_TEST(test_error_requires_release_and_repress);
  RUN_TEST(test_bounce_and_clock_wraparound);
  return UNITY_END();
}
