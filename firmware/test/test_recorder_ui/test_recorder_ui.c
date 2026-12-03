#include <unity.h>

#include "recorder_ui.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) {}
void tearDown(void) {}

static recorder_ui_command_t touch(recorder_ui_t *ui, bool down, int x, int y,
                                  bool available) {
  return recorder_ui_touch(ui, down, x, y, available, true, true);
}

static void core_opens_without_wifi_and_saves_only_on_release(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, true, 250, 190, true).kind);
  TEST_ASSERT_FALSE(ui.settings);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, false, 0, 0, true).kind);
  TEST_ASSERT_TRUE(ui.settings);
  TEST_ASSERT_FALSE(recorder_ui_voice_touch(&ui));

  recorder_ui_command_t move = touch(&ui, true, 28, 110, true);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_PREVIEW, move.kind);
  TEST_ASSERT_EQUAL(5, move.level);
  move = touch(&ui, true, 292, 110, true);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_PREVIEW, move.kind);
  TEST_ASSERT_EQUAL(0, move.level);
  move = touch(&ui, false, 0, 0, true);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_SAVE, move.kind);
  TEST_ASSERT_EQUAL(0, move.level);
  TEST_ASSERT_FALSE(recorder_ui_voice_touch(&ui));

  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, true, 80, 190, true).kind);
  TEST_ASSERT_FALSE(recorder_ui_voice_touch(&ui));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, false, 0, 0, true).kind);
  TEST_ASSERT_FALSE(ui.settings);
  TEST_ASSERT_FALSE(recorder_ui_voice_touch(&ui));

  touch(&ui, true, 250, 190, true);
  touch(&ui, false, 0, 0, true);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, true, 228, 190, true).kind);
  TEST_ASSERT_EQUAL(RECORDER_UI_WIFI_SETUP, touch(&ui, false, 0, 0, true).kind);
  TEST_ASSERT_FALSE(ui.settings);
  TEST_ASSERT_FALSE(recorder_ui_voice_touch(&ui));
}

static void core_busy_and_drag_do_not_activate_another_control(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  touch(&ui, true, 250, 190, false);
  touch(&ui, true, 80, 190, true);
  TEST_ASSERT_FALSE(recorder_ui_voice_touch(&ui));
  touch(&ui, false, 0, 0, true);
  TEST_ASSERT_FALSE(ui.settings);

  touch(&ui, true, 80, 190, true);
  TEST_ASSERT_TRUE(recorder_ui_voice_touch(&ui));
  touch(&ui, true, 250, 190, true);
  TEST_ASSERT_TRUE(recorder_ui_voice_touch(&ui));
  touch(&ui, false, 0, 0, true);
  TEST_ASSERT_FALSE(ui.settings);
}

static recorder_ui_command_t key(recorder_ui_t *ui, bool key1, bool key2, uint32_t now) {
  return recorder_ui_keys(ui, key1, key2, now, true, 2);
}

static void stick_settings_gestures_keep_voice_edges_out_of_menu(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  key(&ui, false, false, 0);
  key(&ui, false, true, 100);
  key(&ui, false, true, 135);
  key(&ui, false, false, 180);
  recorder_ui_command_t cmd = key(&ui, false, false, 215);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_SAVE, cmd.kind);
  TEST_ASSERT_EQUAL(3, cmd.level);

  key(&ui, false, true, 300);
  key(&ui, false, true, 335);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, key(&ui, false, true, 1340).kind);
  TEST_ASSERT_TRUE(ui.settings);
  TEST_ASSERT_FALSE(recorder_ui_voice_key_allowed(&ui));
  key(&ui, false, false, 1400);
  key(&ui, false, false, 1435);
  TEST_ASSERT_EQUAL(RECORDER_UI_FOCUS_BRIGHTNESS, ui.focus);

  key(&ui, false, true, 1500);
  key(&ui, false, true, 1535);
  key(&ui, false, false, 1600);
  key(&ui, false, false, 1635);
  TEST_ASSERT_EQUAL(RECORDER_UI_FOCUS_WIFI, ui.focus);

  key(&ui, true, false, 1700);
  key(&ui, true, false, 1735);
  key(&ui, false, false, 1800);
  TEST_ASSERT_EQUAL(RECORDER_UI_WIFI_SETUP, key(&ui, false, false, 1835).kind);
  TEST_ASSERT_FALSE(ui.settings);
  TEST_ASSERT_TRUE(recorder_ui_voice_key_allowed(&ui));
}

static void stick_waking_key2_release_does_not_change_brightness(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  key(&ui, false, true, 0);
  key(&ui, false, true, 35);
  key(&ui, false, false, 110);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, key(&ui, false, false, 145).kind);
  TEST_ASSERT_FALSE(ui.settings);
}

static void stick_waking_key2_released_before_debounce_keeps_next_shortcut(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  key(&ui, false, true, 0);
  key(&ui, false, false, 10);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, key(&ui, false, false, 45).kind);
  key(&ui, false, true, 100);
  key(&ui, false, true, 135);
  key(&ui, false, false, 180);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_SAVE, key(&ui, false, false, 215).kind);
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(core_opens_without_wifi_and_saves_only_on_release);
  RUN_TEST(core_busy_and_drag_do_not_activate_another_control);
  RUN_TEST(stick_settings_gestures_keep_voice_edges_out_of_menu);
  RUN_TEST(stick_waking_key2_release_does_not_change_brightness);
  RUN_TEST(stick_waking_key2_released_before_debounce_keeps_next_shortcut);
  return UNITY_END();
}
