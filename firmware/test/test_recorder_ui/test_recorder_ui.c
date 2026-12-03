#include <unity.h>

#include "recorder_ui.h"
#include "power_policy.h"
#include "voice_wake_policy.h"
#include "../test_main/fakes/hw_fakes.c"

void setUp(void) {}
void tearDown(void) {}

static const recorder_touch_context_t core = {
  .interactive = true, .voice_visible = true, .settings_allowed = true,
};

static recorder_ui_command_kind_t touch(recorder_ui_t *ui, unsigned points, int x, int y,
                                        uint32_t now, recorder_touch_context_t context) {
  return recorder_ui_touch(ui, points, x, y, now, context).kind;
}

static void core_first_tap_survives_cue_and_second_tap_finishes_recording(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  button_driver_t button;
  button_init(&button, 0, 60);
  voice_wake_t wake;
  voice_wake_capture_init(&wake, 3000, 60000, true, VOICE_BUTTON_TOGGLE);
  wake.manual_finish_only = true;

  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 1, 160, 112, 0, core));
  bool pulse = touch(&ui, 0, 0, 0, 80, core) == RECORDER_UI_VOICE_TAP;
  TEST_ASSERT_EQUAL(BUTTON_EVENT_PRESSED, button_poll(&button, pulse, 80));
  TEST_ASSERT_TRUE(voice_wake_activate(&wake, true, 80));
  pulse = touch(&ui, 0, 0, 0, 90, core) == RECORDER_UI_VOICE_TAP;
  button_event_t release = button_poll(&button, pulse, 90);
  TEST_ASSERT_EQUAL(BUTTON_EVENT_RELEASED, release);
  TEST_ASSERT_FALSE(voice_wake_button_finish(&wake, false, release == BUTTON_EVENT_RELEASED));
  TEST_ASSERT_EQUAL(WAKE_NONE, voice_wake_tick(&wake, true, 90, false, false));

  voice_wake_cue_done(&wake, 300, true);
  TEST_ASSERT_EQUAL(WAKE_START_RECORD, voice_wake_tick(&wake, true, 450, true, false));
  TEST_ASSERT_EQUAL(WAKE_NONE, voice_wake_tick(&wake, true, 4000, false, false));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 1, 160, 112, 4100, core));
  pulse = touch(&ui, 0, 0, 0, 4180, core) == RECORDER_UI_VOICE_TAP;
  button_event_t second = button_poll(&button, pulse, 4180);
  TEST_ASSERT_EQUAL(BUTTON_EVENT_PRESSED, second);
  bool finish = voice_wake_button_finish(&wake, second == BUTTON_EVENT_PRESSED, false);
  TEST_ASSERT_EQUAL(WAKE_FINISH, voice_wake_tick(&wake, true, 4180, false, finish));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 4190, core));
  TEST_ASSERT_EQUAL(BUTTON_EVENT_RELEASED, button_poll(&button, false, 4190));
}

static void core_hold_drag_multitouch_and_wake_are_not_taps(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 1, 160, 112, 0, core));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 500, core));

  touch(&ui, 1, 160, 112, 600, core);
  touch(&ui, 1, 191, 112, 650, core);
  touch(&ui, 1, 160, 112, 700, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 710, core));

  touch(&ui, 1, 160, 112, 800, core);
  touch(&ui, 2, 160, 112, 820, core);
  touch(&ui, 1, 160, 112, 850, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 870, core));

  recorder_touch_context_t dim = core;
  dim.interactive = false;
  touch(&ui, 1, 160, 112, 900, dim);
  touch(&ui, 1, 160, 112, 950, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 980, core));
}

static void core_shade_swallows_contact_and_wifi_requires_explicit_tap(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  recorder_touch_context_t busy = core;
  busy.settings_allowed = false;
  touch(&ui, 1, 160, 12, 0, busy);
  touch(&ui, 1, 160, 45, 50, busy);
  TEST_ASSERT_FALSE(ui.shade);
  touch(&ui, 1, 160, 65, 75, busy);
  TEST_ASSERT_TRUE(ui.shade);
  touch(&ui, 1, 160, 112, 100, busy);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 125, busy));

  touch(&ui, 1, 228, 209, 200, busy);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 225, busy));
  TEST_ASSERT_TRUE(ui.shade);
  touch(&ui, 1, 160, 112, 300, busy);
  touch(&ui, 1, 160, 60, 350, busy);
  TEST_ASSERT_FALSE(ui.shade);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 375, busy));

  touch(&ui, 1, 160, 12, 400, core);
  touch(&ui, 1, 160, 63, 450, core);
  touch(&ui, 0, 0, 0, 475, core);
  touch(&ui, 1, 60, 209, 500, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 525, core));
  TEST_ASSERT_TRUE(ui.shade);

  touch(&ui, 1, 228, 209, 700, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_WIFI_SETUP, touch(&ui, 0, 0, 0, 725, core));
  TEST_ASSERT_FALSE(ui.shade);
}

static void core_slider_previews_then_saves_one_level(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  ui.shade = true;
  recorder_ui_command_t command = recorder_ui_touch(&ui, 1, 28, 161, 0, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_PREVIEW, command.kind);
  TEST_ASSERT_EQUAL(5, command.level);
  command = recorder_ui_touch(&ui, 1, 187, 161, 50, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_PREVIEW, command.kind);
  TEST_ASSERT_EQUAL(2, command.level);
  command = recorder_ui_touch(&ui, 0, 0, 0, 100, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_SAVE, command.kind);
  TEST_ASSERT_EQUAL(2, command.level);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 110, core));

  touch(&ui, 1, 28, 161, 200, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_REVERT, touch(&ui, 2, 28, 161, 220, core));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 250, core));
  TEST_ASSERT_TRUE(ui.shade);
}

static void core_upward_swipe_from_slider_closes_without_saving(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  ui.shade = true;
  const int slider_y = RECORDER_CORE_SLIDER_Y;
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_PREVIEW, touch(&ui, 1, 150, slider_y, 0, core));
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_REVERT, touch(&ui, 1, 160, slider_y - 48, 50, core));
  TEST_ASSERT_FALSE(ui.shade);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 1, RECORDER_CORE_ICON_X,
                                           RECORDER_CORE_ICON_Y, 60, core));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 80, core));
}

static void core_setup_exposes_only_the_sd_icon(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  recorder_touch_context_t setup = core;
  setup.setup = true;
  touch(&ui, 1, 160, 112, 0, setup);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 100, setup));
  touch(&ui, 1, 231, 193, 200, setup);
  TEST_ASSERT_EQUAL(RECORDER_UI_VOICE_TAP, touch(&ui, 0, 0, 0, 300, setup));
  setup.voice_visible = false;
  touch(&ui, 1, 231, 193, 400, setup);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 500, setup));
}

static void core_wake_row_taps_are_isolated_from_slider_and_swipe(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  ui.shade = true;
  const int y = RECORDER_CORE_SHADE_WAKE_Y + 5;
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 1, 295, y, 0, core));
  TEST_ASSERT_EQUAL(RECORDER_UI_WAKE_TOGGLE, touch(&ui, 0, 0, 0, 80, core));
  TEST_ASSERT_TRUE(ui.shade);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 90, core));

  touch(&ui, 1, 25, y, 100, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_WAKE_TOGGLE, touch(&ui, 0, 0, 0, 180, core));
  TEST_ASSERT_TRUE(ui.shade);

  touch(&ui, 1, 90, y, 200, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 700, core));
  touch(&ui, 1, 90, y, 800, core);
  touch(&ui, 2, 90, y, 820, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 870, core));
  TEST_ASSERT_TRUE(ui.shade);

  recorder_touch_context_t busy = core;
  busy.settings_allowed = false;
  touch(&ui, 1, 90, y, 900, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 950, busy));
  TEST_ASSERT_TRUE(ui.shade);

  touch(&ui, 1, 90, y, 1000, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 1, 90, 120, 1060, core));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 1070, core));
  TEST_ASSERT_FALSE(ui.shade);
}

static void core_power_pulse_respects_shade_and_merges_overlapping_touch(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  ui.shade = true;
  TEST_ASSERT_FALSE(recorder_ui_core_voice_input(&ui, true, true, false, RECORDER_UI_NONE, 20));
  TEST_ASSERT_EQUAL(RECORDER_UI_POWER_KEY,
      recorder_ui_core_voice_input(&ui, true, true, true, RECORDER_UI_NONE, 40));
  TEST_ASSERT_TRUE(ui.shade);
  ui.shade = false;
  TEST_ASSERT_FALSE(recorder_ui_core_voice_input(&ui, true, false, false, RECORDER_UI_NONE, 100));

  touch(&ui, 1, 160, 112, 200, core);
  TEST_ASSERT_TRUE(recorder_ui_core_voice_input(&ui, true, true, false, RECORDER_UI_NONE, 210));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 230, core));

  touch(&ui, 1, 160, 112, 500, core);
  recorder_ui_command_kind_t command = touch(&ui, 0, 0, 0, 575, core);
  TEST_ASSERT_TRUE(recorder_ui_core_voice_input(&ui, false, true, false, command, 575));
  TEST_ASSERT_FALSE(recorder_ui_core_voice_input(&ui, true, true, false, RECORDER_UI_NONE, 590));

  TEST_ASSERT_TRUE(recorder_ui_core_voice_input(&ui, true, true, false, RECORDER_UI_NONE, 900));
  touch(&ui, 1, 160, 112, 910, core);
  command = touch(&ui, 0, 0, 0, 1270, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_VOICE_TAP, command);
  TEST_ASSERT_FALSE(recorder_ui_core_voice_input(&ui, false, true, false, command, 1270));

  TEST_ASSERT_TRUE(recorder_ui_core_voice_input(&ui, true, true, false, RECORDER_UI_NONE, 1400));
  TEST_ASSERT_FALSE(recorder_ui_core_voice_input(&ui, false, true, false, RECORDER_UI_NONE, 1410));
  TEST_ASSERT_TRUE(recorder_ui_core_voice_input(&ui, true, true, false, RECORDER_UI_NONE, 1450));
}

static void core_power_key_uses_existing_record_and_send_edges(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  button_driver_t button;
  button_init(&button, 0, 60);
  voice_wake_t wake;
  voice_wake_capture_init(&wake, 3000, 60000, true, VOICE_BUTTON_TOGGLE);
  wake.manual_finish_only = true;

  power_policy_t power = {0};
  TEST_ASSERT_FALSE(power_policy_should_sleep(&power, 0, true, false, 50));
  TEST_ASSERT_TRUE(power_policy_should_sleep(&power, 60, true, false, 50));
  bool down = recorder_ui_core_voice_input(&ui, true, true, false, RECORDER_UI_NONE, 80) ==
              RECORDER_UI_POWER_KEY;
  TEST_ASSERT_TRUE(down);
  TEST_ASSERT_FALSE(power_policy_should_sleep(&power, 80, true, down, 50));
  TEST_ASSERT_EQUAL(BUTTON_EVENT_PRESSED, button_poll(&button, down, 80));
  TEST_ASSERT_TRUE(voice_wake_activate(&wake, true, 80));
  TEST_ASSERT_EQUAL(BUTTON_EVENT_RELEASED, button_poll(&button, false, 90));
  TEST_ASSERT_FALSE(voice_wake_button_finish(&wake, false, true));
  voice_wake_cue_done(&wake, 300, true);
  TEST_ASSERT_EQUAL(WAKE_START_RECORD, voice_wake_tick(&wake, true, 450, true, false));
  TEST_ASSERT_EQUAL(WAKE_NONE, voice_wake_tick(&wake, true, 4000, false, false));

  ui.shade = true;
  down = recorder_ui_core_voice_input(&ui, true, true, true, RECORDER_UI_NONE, 4180) ==
         RECORDER_UI_POWER_KEY;
  button_event_t second = button_poll(&button, down, 4180);
  TEST_ASSERT_EQUAL(BUTTON_EVENT_PRESSED, second);
  bool finish = voice_wake_button_finish(&wake, second == BUTTON_EVENT_PRESSED, false);
  TEST_ASSERT_EQUAL(WAKE_FINISH, voice_wake_tick(&wake, true, 4180, false, finish));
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
  RUN_TEST(core_first_tap_survives_cue_and_second_tap_finishes_recording);
  RUN_TEST(core_hold_drag_multitouch_and_wake_are_not_taps);
  RUN_TEST(core_shade_swallows_contact_and_wifi_requires_explicit_tap);
  RUN_TEST(core_slider_previews_then_saves_one_level);
  RUN_TEST(core_upward_swipe_from_slider_closes_without_saving);
  RUN_TEST(core_setup_exposes_only_the_sd_icon);
  RUN_TEST(core_power_pulse_respects_shade_and_merges_overlapping_touch);
  RUN_TEST(core_power_key_uses_existing_record_and_send_edges);
  RUN_TEST(core_wake_row_taps_are_isolated_from_slider_and_swipe);
  RUN_TEST(stick_settings_gestures_keep_voice_edges_out_of_menu);
  RUN_TEST(stick_waking_key2_release_does_not_change_brightness);
  RUN_TEST(stick_waking_key2_released_before_debounce_keeps_next_shortcut);
  return UNITY_END();
}
