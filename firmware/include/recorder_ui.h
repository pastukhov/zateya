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
#define RECORDER_CORE_SLIDER_X 28
#define RECORDER_CORE_SLIDER_W 264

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
} recorder_ui_command_kind_t;

typedef struct {
  recorder_ui_command_kind_t kind;
  uint8_t level;
} recorder_ui_command_t;

typedef enum {
  RECORDER_TOUCH_NONE,
  RECORDER_TOUCH_OTHER,
  RECORDER_TOUCH_VOICE,
  RECORDER_TOUCH_SETTINGS,
  RECORDER_TOUCH_SLIDER,
  RECORDER_TOUCH_WIFI,
  RECORDER_TOUCH_BACK,
} recorder_touch_area_t;

typedef struct {
  bool settings;
  recorder_ui_focus_t focus;
  recorder_touch_area_t touch;
  bool touch_armed;
  uint8_t slider_level;
  button_driver_t key1, key2;
  bool keys_sampled;
  bool key2_consumed;
  bool key1_select_armed;
} recorder_ui_t;

void recorder_ui_init(recorder_ui_t *ui);
recorder_ui_command_t recorder_ui_touch(recorder_ui_t *ui, bool down, int x, int y,
                                        bool can_open, bool voice_visible, bool settings_visible);
recorder_ui_command_t recorder_ui_keys(recorder_ui_t *ui, bool key1, bool key2,
                                       uint32_t now_ms, bool can_open, uint8_t brightness);
bool recorder_ui_voice_touch(const recorder_ui_t *ui);
bool recorder_ui_voice_key_allowed(const recorder_ui_t *ui);

#endif
