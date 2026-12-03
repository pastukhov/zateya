#include <unity.h>

#include "axp2101_pek.h"

#include "../test_main/fakes/hw_fakes.c"

static axp2101_pek_t key;
static uint8_t status, acknowledged;
static bool read_ok, write_ok;

void setUp(void) {
  key = (axp2101_pek_t){0};
  status = acknowledged = 0;
  read_ok = write_ok = true;
}

void tearDown(void) {}

static bool read_status(uint8_t reg, uint8_t *value) {
  TEST_ASSERT_EQUAL_HEX8(0x49, reg);
  if (!read_ok) return false;
  *value = status;
  return true;
}

static bool acknowledge(uint8_t reg, uint8_t mask) {
  TEST_ASSERT_EQUAL_HEX8(0x49, reg);
  TEST_ASSERT_EQUAL_HEX8(0, mask & ~0x0c);
  if (!write_ok) return false;
  acknowledged |= mask;
  status &= ~mask;
  return true;
}

static bool poll(void) {
  return axp2101_pek_poll(&key, read_status, acknowledge);
}

static void test_boot_press_is_discarded_and_short_acknowledged_once(void) {
  status = 0x88;
  TEST_ASSERT_FALSE(poll());
  TEST_ASSERT_EQUAL_HEX8(0x08, acknowledged);
  TEST_ASSERT_EQUAL_HEX8(0x80, status);

  status |= 0x08;
  TEST_ASSERT_TRUE(poll());
  TEST_ASSERT_FALSE(poll());
  TEST_ASSERT_EQUAL_HEX8(0x80, status);
}

static void test_long_and_combined_flags_do_not_record(void) {
  TEST_ASSERT_FALSE(poll());
  status = 0x04;
  TEST_ASSERT_FALSE(poll());
  TEST_ASSERT_EQUAL_HEX8(0, status);
  status = 0x0c;
  TEST_ASSERT_FALSE(poll());
  TEST_ASSERT_EQUAL_HEX8(0x0c, acknowledged);
  TEST_ASSERT_EQUAL_HEX8(0, status);
}

static void test_bus_failures_do_not_emit_until_acknowledged(void) {
  status = 0x08;
  read_ok = false;
  TEST_ASSERT_FALSE(poll());
  read_ok = true;
  write_ok = false;
  TEST_ASSERT_FALSE(poll());
  TEST_ASSERT_FALSE(key.initialized);
  write_ok = true;
  TEST_ASSERT_FALSE(poll());

  status = 0x08;
  write_ok = false;
  TEST_ASSERT_FALSE(poll());
  TEST_ASSERT_EQUAL_HEX8(0x08, status);
  write_ok = true;
  TEST_ASSERT_TRUE(poll());
  TEST_ASSERT_FALSE(poll());
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_boot_press_is_discarded_and_short_acknowledged_once);
  RUN_TEST(test_long_and_combined_flags_do_not_record);
  RUN_TEST(test_bus_failures_do_not_emit_until_acknowledged);
  return UNITY_END();
}
