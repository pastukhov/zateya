#include <unity.h>

#include "recorder_ui.h"
#include "voice_powered_dialog.h"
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
  touch(&ui, 1, 228, 209, 500, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 525, core));
  TEST_ASSERT_TRUE(ui.shade);

  touch(&ui, 1, 90, 209, 700, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_WIFI_SETUP, touch(&ui, 0, 0, 0, 725, core));
  TEST_ASSERT_FALSE(ui.shade);
}

static void realtime_requires_explicit_tap_and_stops_on_tap(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  recorder_touch_context_t context = core;
  context.realtime_available = true;
  ui.shade = true;
  touch(&ui, 1, 228, 209, 100, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_REALTIME, touch(&ui, 0, 0, 0, 180, context));
  TEST_ASSERT_FALSE(ui.shade);
  context.realtime_active = true;
  touch(&ui, 1, 160, 195, 300, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_REALTIME_STOP, touch(&ui, 0, 0, 0, 380, context));
}

static void realtime_stop_contact_cannot_reopen_closed_session(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  recorder_touch_context_t context = core;
  context.realtime_active = true;
  touch(&ui, 1, 160, 195, 100, context);
  context.realtime_active = false;
  context.realtime_available = true;
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 180, context));
}

static void realtime_stop_requires_complete_tap_inside_button(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  recorder_touch_context_t context = core;
  context.realtime_active = true;

  touch(&ui, 1, 160, 112, 100, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 150, context));

  touch(&ui, 1, 160, 195, 200, context);
  touch(&ui, 1, 160, 220, 220, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 250, context));

  touch(&ui, 1, 160, 195, 300, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 800, context));

  touch(&ui, 1, 160, 195, 900, context);
  touch(&ui, 2, 160, 195, 925, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 950, context));

  touch(&ui, 1, 160, 12, 1000, context);
  touch(&ui, 1, 160, 65, 1050, context);
  TEST_ASSERT_FALSE(ui.shade);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 1100, context));

  touch(&ui, 1, 160, 195, 1200, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_REALTIME_STOP, touch(&ui, 0, 0, 0, 1270, context));
}

static void powered_standby_keeps_listening_and_shade_actions_are_explicit(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  recorder_touch_context_t context = core;
  context.realtime_active = true;
  context.realtime_standby = true;
  context.realtime_available = true;
  context.audio_test_available = true;
  context.settings_allowed = false;

  touch(&ui, 1, RECORDER_CORE_ICON_X, RECORDER_CORE_ICON_Y, 100, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 150, context));
  touch(&ui, 1, 160, 12, 200, context);
  touch(&ui, 1, 160, 65, 250, context);
  TEST_ASSERT_TRUE(ui.shade);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 300, context));

  touch(&ui, 1, 60, 209, 400, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 450, context));
  TEST_ASSERT_TRUE(ui.shade);

  touch(&ui, 1, 50, 180, 500, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_WAKE_TOGGLE, touch(&ui, 0, 0, 0, 550, context));
  TEST_ASSERT_TRUE(ui.shade);

  touch(&ui, 1, 160, 209, 600, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_AUDIO_TEST, touch(&ui, 0, 0, 0, 650, context));
  TEST_ASSERT_FALSE(ui.shade);

  ui.shade = true;
  touch(&ui, 1, 260, 209, 700, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_REALTIME, touch(&ui, 0, 0, 0, 750, context));
  TEST_ASSERT_FALSE(ui.shade);
}

static void audio_test_is_available_without_network(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  recorder_touch_context_t context = core;
  context.audio_test_available = true;
  context.realtime_available = false;
  ui.shade = true;
  touch(&ui, 1, 260, 209, 100, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 150, context));
  TEST_ASSERT_TRUE(ui.shade);
  touch(&ui, 1, 160, 209, 200, context);
  TEST_ASSERT_EQUAL(RECORDER_UI_AUDIO_TEST, touch(&ui, 0, 0, 0, 250, context));
  TEST_ASSERT_FALSE(ui.shade);
}

static void powered_dialog_touch_latches_until_power_changes(void) {
  voice_powered_dialog_t policy = {0};
  voice_powered_dialog_update(&policy, false, false, true, 10);
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, true, 10));
  voice_powered_dialog_update(&policy, true, false, true, 20);
  TEST_ASSERT_TRUE(voice_powered_dialog_allowed(&policy, true, 20));
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, false, 20));
  voice_powered_dialog_update(&policy, true, true, true, 30);
  voice_powered_dialog_update(&policy, true, false, true, 40);
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, true, 40));
  voice_powered_dialog_update(&policy, true, false, false, 41);
  voice_powered_dialog_update(&policy, true, false, true, 42);
  TEST_ASSERT_TRUE(voice_powered_dialog_allowed(&policy, true, 42));
  voice_powered_dialog_update(&policy, true, true, true, 43);
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, true, 43));
  voice_powered_dialog_update(&policy, false, false, true, 50);
  voice_powered_dialog_update(&policy, true, false, true, 60);
  TEST_ASSERT_TRUE(voice_powered_dialog_allowed(&policy, true, 60));
}

static void powered_dialog_completion_and_failure_release_service_window(void) {
  voice_powered_dialog_t policy = {0};
  voice_powered_dialog_update(&policy, true, false, true, 10);
  voice_powered_dialog_finished(&policy, false, 0, 20);
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, true, 1119));
  TEST_ASSERT_TRUE(voice_powered_dialog_allowed(&policy, true, 1120));
  voice_powered_dialog_finished(&policy, true, 500, 3000);
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, true, 4099));
  TEST_ASSERT_TRUE(voice_powered_dialog_allowed(&policy, true, 4100));
  voice_powered_dialog_finished(&policy, true, 499, 4000);
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, true, 33999));
  TEST_ASSERT_TRUE(voice_powered_dialog_allowed(&policy, true, 34000));
  voice_powered_dialog_finished(&policy, false, 0, UINT32_MAX - 1000);
  TEST_ASSERT_FALSE(voice_powered_dialog_allowed(&policy, true, UINT32_MAX - 1));
  TEST_ASSERT_TRUE(voice_powered_dialog_allowed(&policy, true, 99));
}

static void core_slider_previews_then_saves_one_level(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  ui.shade = true;
  recorder_ui_command_t command = recorder_ui_touch(&ui, 1, 28, 161, 0, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_BRIGHTNESS_PREVIEW, command.kind);
  TEST_ASSERT_EQUAL(5, command.level);
  command = recorder_ui_touch(&ui, 1, 100, 161, 50, core);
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

static void core_volume_previews_and_saves_exact_percent(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  ui.shade = true;
  const int y = RECORDER_CORE_SLIDER_Y;
  recorder_ui_command_t command = recorder_ui_touch(&ui, 1, RECORDER_CORE_VOLUME_X, y, 0, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_PREVIEW, command.kind);
  TEST_ASSERT_EQUAL(0, command.level);

  command = recorder_ui_touch(&ui, 1, RECORDER_CORE_VOLUME_X + RECORDER_CORE_VOLUME_W / 2, y, 50, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_PREVIEW, command.kind);
  TEST_ASSERT_EQUAL(50, command.level);
  command = recorder_ui_touch(&ui, 1, RECORDER_CORE_VOLUME_X + RECORDER_CORE_VOLUME_W, y, 100, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_PREVIEW, command.kind);
  TEST_ASSERT_EQUAL(100, command.level);
  command = recorder_ui_touch(&ui, 0, 0, 0, 500, core);
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_SAVE, command.kind);
  TEST_ASSERT_EQUAL(100, command.level);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 510, core));
}

static void core_volume_standby_and_cancelled_contacts(void) {
  recorder_ui_t ui;
  recorder_ui_init(&ui);
  ui.shade = true;
  recorder_touch_context_t context = core;
  context.realtime_active = true;
  context.realtime_standby = true;
  context.settings_allowed = false;
  const int y = RECORDER_CORE_SLIDER_Y;
  const int x = RECORDER_CORE_VOLUME_X + RECORDER_CORE_VOLUME_W / 2;
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_PREVIEW, touch(&ui, 1, x, y, 0, context));
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_REVERT, touch(&ui, 2, x, y, 50, context));
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 100, context));
  TEST_ASSERT_TRUE(ui.shade);

  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_PREVIEW, touch(&ui, 1, x, y, 200, context));
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_REVERT, touch(&ui, 1, x, y - 45, 250, context));
  TEST_ASSERT_FALSE(ui.shade);
  TEST_ASSERT_EQUAL(RECORDER_UI_NONE, touch(&ui, 0, 0, 0, 300, context));

  ui.shade = true;
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_PREVIEW, touch(&ui, 1, x, y, 400, context));
  ui.shade = false;
  context.realtime_standby = false; /* Wake transitioned to dialogue. */
  TEST_ASSERT_EQUAL(RECORDER_UI_VOLUME_REVERT, touch(&ui, 0, 0, 0, 450, context));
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

static void automatic_live_filters_brief_usb_loss(void) {
  voice_powered_dialog_t p = {0};
  TEST_ASSERT_TRUE(voice_dialog_power(&p, true, true, 0));
  TEST_ASSERT_TRUE(voice_dialog_power(&p, false, true, 60000));
  TEST_ASSERT_TRUE(voice_dialog_power(&p, true, true, 61000));
  TEST_ASSERT_EQUAL(1, p.usb_glitches);
  TEST_ASSERT_TRUE(voice_dialog_power(&p, false, true, UINT32_MAX-999));
  TEST_ASSERT_TRUE(voice_dialog_power(&p, false, true, 499));
  TEST_ASSERT_FALSE(voice_dialog_power(&p, false, true, 500));
  TEST_ASSERT_FALSE(voice_dialog_power(&p, false, false, 501));
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(core_first_tap_survives_cue_and_second_tap_finishes_recording);
  RUN_TEST(core_hold_drag_multitouch_and_wake_are_not_taps);
  RUN_TEST(core_shade_swallows_contact_and_wifi_requires_explicit_tap);
  RUN_TEST(realtime_requires_explicit_tap_and_stops_on_tap);
  RUN_TEST(realtime_stop_contact_cannot_reopen_closed_session);
  RUN_TEST(realtime_stop_requires_complete_tap_inside_button);
  RUN_TEST(powered_standby_keeps_listening_and_shade_actions_are_explicit);
  RUN_TEST(audio_test_is_available_without_network);
  RUN_TEST(automatic_live_filters_brief_usb_loss);
  RUN_TEST(powered_dialog_touch_latches_until_power_changes);
  RUN_TEST(powered_dialog_completion_and_failure_release_service_window);
  RUN_TEST(core_slider_previews_then_saves_one_level);
  RUN_TEST(core_volume_previews_and_saves_exact_percent);
  RUN_TEST(core_volume_standby_and_cancelled_contacts);
  RUN_TEST(core_upward_swipe_from_slider_closes_without_saving);
  RUN_TEST(core_setup_exposes_only_the_sd_icon);
  RUN_TEST(core_wake_row_taps_are_isolated_from_slider_and_swipe);
  RUN_TEST(stick_settings_gestures_keep_voice_edges_out_of_menu);
  RUN_TEST(stick_waking_key2_release_does_not_change_brightness);
  RUN_TEST(stick_waking_key2_released_before_debounce_keeps_next_shortcut);
  return UNITY_END();
}
