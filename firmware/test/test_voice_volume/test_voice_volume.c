#include <unity.h>
#include <limits.h>
#include <string.h>
#include "voice_volume.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) { voice_volume_set(VOICE_VOLUME_DEFAULT); }
void tearDown(void) {}

static void test_runtime_scale_and_clamp(void) {
  TEST_ASSERT_EQUAL_UINT8(100, voice_volume_get());
  voice_volume_set(0);
  TEST_ASSERT_EQUAL_UINT8(0, voice_volume_get());
  voice_volume_set(50);
  TEST_ASSERT_EQUAL_UINT8(50, voice_volume_get());
  voice_volume_set(255);
  TEST_ASSERT_EQUAL_UINT8(100, voice_volume_get());
}

static void test_linear_gain_and_mute(void) {
  const int16_t input[] = {-5000, 0, 5000};
  int16_t output[3];
  voice_volume_apply(input, output, 3, 0);
  for (size_t i = 0; i < 3; ++i) TEST_ASSERT_EQUAL_INT16(0, output[i]);
  voice_volume_apply(input, output, 3, 25);
  TEST_ASSERT_INT16_WITHIN(1, 3741, output[2]);
  TEST_ASSERT_EQUAL_INT16(-output[2], output[0]);
  voice_volume_apply(input, output, 3, 50);
  TEST_ASSERT_INT16_WITHIN(1, 7481, output[2]);
  TEST_ASSERT_EQUAL_INT16(-output[2], output[0]);
  voice_volume_apply(input, output, 3, 100);
  TEST_ASSERT_INT16_WITHIN(2, 14962, output[2]);
  TEST_ASSERT_EQUAL_INT16(-output[2], output[0]);
}

static void test_unaligned_source_preserved(void) {
  const int16_t samples[] = {INT16_MIN, -1234, 0, 1234, INT16_MAX};
  uint8_t unaligned[sizeof(samples) + 2];
  memset(unaligned, 0xa5, sizeof(unaligned));
  memcpy(unaligned + 1, samples, sizeof(samples));
  uint8_t copy[sizeof(unaligned)];
  memcpy(copy, unaligned, sizeof(copy));
  int16_t output[5];
  voice_volume_apply(unaligned + 1, output, 5, 100);
  TEST_ASSERT_EQUAL_MEMORY(copy, unaligned, sizeof(copy));
  TEST_ASSERT_TRUE(output[0] > INT16_MIN);
  TEST_ASSERT_TRUE(output[4] < INT16_MAX);
  TEST_ASSERT_EQUAL_INT16(-output[3], output[1]);
  TEST_ASSERT_EQUAL_INT16(0, output[2]);
}

static void test_soft_knee_is_monotone(void) {
  int16_t previous = INT16_MIN;
  for (int32_t sample = INT16_MIN; sample <= INT16_MAX; ++sample) {
    int16_t input = sample, output;
    voice_volume_apply(&input, &output, 1, 100);
    TEST_ASSERT_TRUE(output >= previous);
    TEST_ASSERT_TRUE(output > INT16_MIN);
    TEST_ASSERT_TRUE(output < INT16_MAX);
    previous = output;
  }
  TEST_ASSERT_TRUE(previous > 30000);
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_runtime_scale_and_clamp);
  RUN_TEST(test_linear_gain_and_mute);
  RUN_TEST(test_unaligned_source_preserved);
  RUN_TEST(test_soft_knee_is_monotone);
  return UNITY_END();
}
