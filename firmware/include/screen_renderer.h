#ifndef SCREEN_RENDERER_H
#define SCREEN_RENDERER_H
#include "screen_ui.h"
#include "screen_orientation.h"
#include "voice_offline.h"
#include "recorder_ui.h"
typedef struct {
 screen_ui_view_t view; state_t state; int phase, backend_status, battery_percent;
 bool wifi, usb, charging, setup, hold_mode; unsigned wake_status;
 bool touch_input, touch_ready, settings_menu, shade, shade_actions_allowed, brightness_save_failed;
 int realtime_state;
 bool realtime_available, realtime_automatic, audio_test_available;
 bool wake_enabled, wake_save_failed;
 recorder_ui_focus_t focus;
 uint8_t brightness_level, volume_percent;
 bool volume_save_failed;
 voice_offline_view_t offline;
 const char *ssid, *device_id;
 screen_recording_timer_t timer;
 screen_rotation_t rotation; /* Zero keeps the legacy column order. */
} screen_render_model_t;
typedef enum {
  SCREEN_TOUCH_NONE, SCREEN_TOUCH_OTHER, SCREEN_TOUCH_ACTION, SCREEN_TOUCH_SETUP
} screen_touch_area_t;

/* A contact stays in its initial area until every finger lifts. */
screen_touch_area_t screen_ui_touch_area(screen_touch_area_t previous, bool down,
                                         unsigned x, unsigned y);
const char *screen_ui_core_action(const screen_render_model_t *model);
bool screen_ui_core_settings(const screen_render_model_t *model);
bool screen_render(uint16_t *pixels, int width, int height, const screen_render_model_t *model);
#endif
