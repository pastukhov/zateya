#include <unity.h>
#include "../test_main/fakes/hw_fakes.c"

#include "board_core_wake_filter.h"

void setUp(void) {}
void tearDown(void) {}

static void cold_boot_delivers_the_first_touch(void) {
  board_core_wake_filter_t filter = {0};
  TEST_ASSERT_FALSE(board_core_wake_filter_consume(&filter, 1, 0));
}

static void wake_ignores_startup_zero_and_held_touch(void) {
  board_core_wake_filter_t filter = {.suppress = true};
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 0, 100));
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 1, 120));
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 2, 1000));
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 0, 1100));
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 0, 1219));
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 0, 1220));
  TEST_ASSERT_FALSE(board_core_wake_filter_consume(&filter, 1, 1230));
}

static void release_timer_wraps(void) {
  board_core_wake_filter_t filter = {.suppress = true};
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 0, UINT32_MAX - 60));
  TEST_ASSERT_TRUE(board_core_wake_filter_consume(&filter, 0, 59));
  TEST_ASSERT_FALSE(board_core_wake_filter_consume(&filter, 1, 60));
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(cold_boot_delivers_the_first_touch);
  RUN_TEST(wake_ignores_startup_zero_and_held_touch);
  RUN_TEST(release_timer_wraps);
  return UNITY_END();
}
