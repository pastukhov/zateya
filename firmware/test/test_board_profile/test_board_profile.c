#include <unity.h>
#include "../test_main/fakes/hw_fakes.c"

#include "board_profile.h"
_Static_assert(BOARD_AUTO_SETUP_AP == 1, "StickS3 setup fallback");
_Static_assert(BOARD_HAS_SD == 0, "StickS3 has no SD");
_Static_assert(BOARD_HAS_DISPLAY == 1, "StickS3 has a display");
_Static_assert(BOARD_HAS_SPEAKER == 1, "StickS3 has a speaker");
_Static_assert(BOARD_HAS_PSRAM == 1, "StickS3 has PSRAM");
_Static_assert(BOARD_TOUCH_INPUT == 0, "StickS3 has buttons");
static void test_sticks3(void) {
  TEST_ASSERT_EQUAL_STRING("sticks3", BOARD_NAME);
  TEST_ASSERT_EQUAL_STRING("StickS3", BOARD_MODEL);
}

#undef ZATEYA_BOARD_PROFILE_H
#undef BOARD_NAME
#undef BOARD_MODEL
#undef BOARD_HAS_SD
#undef BOARD_AUTO_SETUP_AP
#undef BOARD_HAS_DISPLAY
#undef BOARD_HAS_SPEAKER
#undef BOARD_HAS_PSRAM
#undef BOARD_TOUCH_INPUT
#undef SCREEN_W
#undef SCREEN_H
#define VOICE_BOARD_CORES3_LITE
#include "board_profile.h"
_Static_assert(BOARD_AUTO_SETUP_AP == 1, "Core setup fallback");
_Static_assert(BOARD_HAS_SD == 1, "CoreS3 Lite has SD");
_Static_assert(BOARD_HAS_DISPLAY == 1, "CoreS3 Lite has a display");
_Static_assert(BOARD_HAS_SPEAKER == 1, "CoreS3 Lite has a speaker");
_Static_assert(BOARD_HAS_PSRAM == 1, "CoreS3 Lite has PSRAM");
_Static_assert(BOARD_TOUCH_INPUT == 1, "CoreS3 Lite has a touchscreen");
static void test_cores3_lite(void) {
  TEST_ASSERT_EQUAL_STRING("cores3-lite", BOARD_NAME);
  TEST_ASSERT_EQUAL_STRING("CoreS3 Lite", BOARD_MODEL);
}

#undef VOICE_BOARD_CORES3_LITE
#undef ZATEYA_BOARD_PROFILE_H
#undef BOARD_NAME
#undef BOARD_MODEL
#undef BOARD_HAS_SD
#undef BOARD_AUTO_SETUP_AP
#undef BOARD_HAS_DISPLAY
#undef BOARD_HAS_SPEAKER
#undef BOARD_HAS_PSRAM
#undef BOARD_TOUCH_INPUT
#undef SCREEN_W
#undef SCREEN_H
#define VOICE_BOARD_CAPSULE
#include "board_profile.h"
_Static_assert(BOARD_AUTO_SETUP_AP == 0, "Capsule requires manual setup");
_Static_assert(BOARD_HAS_SD == 1, "Capsule has SD");
_Static_assert(BOARD_HAS_DISPLAY == 0, "Capsule has no display");
_Static_assert(BOARD_HAS_SPEAKER == 0, "Capsule has buzzer only");
_Static_assert(BOARD_HAS_PSRAM == 0, "Capsule has no PSRAM");
_Static_assert(BOARD_TOUCH_INPUT == 0, "Capsule has WAKE button");
static void test_capsule(void) {
  TEST_ASSERT_EQUAL_STRING("capsule", BOARD_NAME);
  TEST_ASSERT_EQUAL_STRING("Capsule", BOARD_MODEL);
}

void setUp(void) {}
void tearDown(void) {}
int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_sticks3);
  RUN_TEST(test_cores3_lite);
  RUN_TEST(test_capsule);
  return UNITY_END();
}
