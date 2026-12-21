#include <unity.h>
#include "../test_main/fakes/hw_fakes.c"
#include "capsule_light.h"

void setUp(void) {}
void tearDown(void) {}

static void expect(capsule_light_event_t event, uint32_t ms, unsigned r, unsigned g, unsigned b) {
  capsule_light_rgb_t color = capsule_light_color(event, ms);
  TEST_ASSERT_EQUAL_UINT8(r, color.r);
  TEST_ASSERT_EQUAL_UINT8(g, color.g);
  TEST_ASSERT_EQUAL_UINT8(b, color.b);
}

static void indication_patterns(void) {
  expect(CAPSULE_LIGHT_IDLE, 0, 0, 0, 0);
  expect(CAPSULE_LIGHT_RECORDING, 100000, 32, 0, 0);
  expect(CAPSULE_LIGHT_SENDING, 0, 4, 4, 0);
  expect(CAPSULE_LIGHT_SENDING, 500, 32, 32, 0);
  expect(CAPSULE_LIGHT_SENDING, 1000, 4, 4, 0);
  expect(CAPSULE_LIGHT_CONFIRMED, 0, 0, 32, 0);
  expect(CAPSULE_LIGHT_CONFIRMED, 1000, 0, 0, 0);
  expect(CAPSULE_LIGHT_OFFLINE, 0, 32, 10, 0);
  expect(CAPSULE_LIGHT_OFFLINE, 200, 0, 0, 0);
  expect(CAPSULE_LIGHT_OFFLINE, 400, 32, 10, 0);
  expect(CAPSULE_LIGHT_OFFLINE, 600, 0, 0, 0);
  expect(CAPSULE_LIGHT_OFFLINE, 800, 0, 0, 0);
  expect(CAPSULE_LIGHT_ERROR, 0, 32, 0, 0);
  expect(CAPSULE_LIGHT_ERROR, 200, 0, 0, 0);
  expect(CAPSULE_LIGHT_ERROR, 400, 32, 0, 0);
  expect(CAPSULE_LIGHT_ERROR, 800, 32, 0, 0);
  expect(CAPSULE_LIGHT_ERROR, 1000, 0, 0, 0);
  expect(CAPSULE_LIGHT_ERROR, 1200, 0, 0, 0);
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(indication_patterns);
  return UNITY_END();
}
