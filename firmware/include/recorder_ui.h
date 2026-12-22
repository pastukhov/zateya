#ifndef RECORDER_UI_H
#define RECORDER_UI_H

#include <stdbool.h>
#include <stdint.h>
#include "button_driver.h"

#define RECORDER_CORE_ACTION_X 16
#define RECORDER_CORE_ACTION_W 175
#define RECORDER_CORE_SETTINGS_X 200
#define RECORDER_CORE_SETTINGS_W 104
#define RECORDER_CORE_ACTION_Y 174
#define RECORDER_CORE_ACTION_H 44
#define RECORDER_CORE_EDGE_H 24
#define RECORDER_CORE_ICON_X 160
#define RECORDER_CORE_ICON_Y 112
#define RECORDER_CORE_ICON_RADIUS 45
#define RECORDER_CORE_AP_ICON_X 231
#define RECORDER_CORE_AP_ICON_Y 193
#define RECORDER_CORE_AP_ICON_RADIUS 32
#define RECORDER_CORE_SHADE_BUTTON_Y 193
#define RECORDER_CORE_SHADE_BUTTON_H 39
#define RECORDER_CORE_SHADE_WIFI_X 16
#define RECORDER_CORE_SHADE_WIFI_W 88
#define RECORDER_CORE_SHADE_AUDIO_X 116
#define RECORDER_CORE_SHADE_AUDIO_W 88
#define RECORDER_CORE_SHADE_REALTIME_X 216
#define RECORDER_CORE_SHADE_REALTIME_W 88
#define RECORDER_CORE_STOP_X 16
#define RECORDER_CORE_STOP_Y 174
#define RECORDER_CORE_STOP_W 288
#define RECORDER_CORE_STOP_H 44
#define RECORDER_CORE_SLIDER_Y 153
#define RECORDER_CORE_SHADE_WAKE_X 16
#define RECORDER_CORE_SHADE_WAKE_Y 169
#define RECORDER_CORE_SHADE_WAKE_W 288
#define RECORDER_CORE_SHADE_WAKE_H 22
#define RECORDER_CORE_SLIDER_X 28
#define RECORDER_CORE_SLIDER_W 120
#define RECORDER_CORE_VOLUME_X 172
#define RECORDER_CORE_VOLUME_W 120

typedef enum {
  RECORDER_UI_FOCUS_BRIGHTNESS,
  RECORDER_UI_FOCUS_WIFI,
  RECORDER_UI_FOCUS_BACK,
  RECORDER_UI_FOCUS_COUNT,
} recorder_ui_focus_t;

typedef enum {
  RECORDER_UI_NONE,
  RECORDER_UI_BRIGHTNESS_PREVIEW,
  RECORDER_UI_BRIGHTNESS_SAVE,
  RECORDER_UI_WIFI_SETUP,
  RECORDER_UI_WAKE_TOGGLE,
  RECORDER_UI_VOICE_TAP,
  RECORDER_UI_REALTIME,
  RECORDER_UI_REALTIME_STOP,
  RECORDER_UI_AUDIO_TEST,
  RECORDER_UI_BRIGHTNESS_REVERT,
  RECORDER_UI_VOLUME_PREVIEW,
  RECORDER_UI_VOLUME_SAVE,
  RECORDER_UI_VOLUME_REVERT,
} recorder_ui_command_kind_t;

typedef struct {
  recorder_ui_command_kind_t kind;
  uint8_t level;
} recorder_ui_command_t;

typedef enum {
  RECORDER_TOUCH_NONE,
  RECORDER_TOUCH_OTHER,
  RECORDER_TOUCH_VOICE,
  RECORDER_TOUCH_SHADE_GESTURE,
  RECORDER_TOUCH_BLOCKED,
  RECORDER_TOUCH_SLIDER,
  RECORDER_TOUCH_VOLUME,
  RECORDER_TOUCH_WIFI,
  RECORDER_TOUCH_WAKE,
  RECORDER_TOUCH_REALTIME,
  RECORDER_TOUCH_AUDIO_TEST,
  RECORDER_TOUCH_REALTIME_STOP,
} recorder_touch_area_t;

typedef struct {
  bool settings;
  recorder_ui_focus_t focus;
  recorder_touch_area_t touch;
  bool shade;
  bool tap_moved;
  int touch_x, touch_y;
  uint32_t touch_ms;
  uint8_t slider_level;
  uint8_t volume_percent;
  button_driver_t key1, key2;
  bool keys_sampled;
  bool key2_consumed;
  bool key1_select_armed;
} recorder_ui_t;

void recorder_ui_init(recorder_ui_t *ui);
typedef struct {
  bool interactive, voice_visible, setup, settings_allowed;
  bool realtime_available, realtime_active, realtime_standby, audio_test_available;
} recorder_touch_context_t;

recorder_ui_command_t recorder_ui_touch(recorder_ui_t *ui, unsigned points, int x, int y,
                                        uint32_t now_ms, recorder_touch_context_t context);
recorder_ui_command_t recorder_ui_keys(recorder_ui_t *ui, bool key1, bool key2,
                                       uint32_t now_ms, bool can_open, uint8_t brightness);
bool recorder_ui_voice_key_allowed(const recorder_ui_t *ui);

#endif
