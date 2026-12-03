#include "recorder_ui.h"
#include "screen_brightness.h"

#define MENU_HOLD_MS 1000U

void recorder_ui_init(recorder_ui_t *ui) {
  *ui = (recorder_ui_t){0};
  button_init(&ui->key1, BUTTON_DEBOUNCE_MS_DEFAULT, 0);
  button_init(&ui->key2, BUTTON_DEBOUNCE_MS_DEFAULT, 0);
}

static recorder_touch_area_t touch_area(const recorder_ui_t *ui, int x, int y,
                                       bool voice_visible, bool settings_visible) {
  if (ui->settings && x >= 16 && x < 304 && y >= 76 && y < 145)
    return RECORDER_TOUCH_SLIDER;
  if (y < RECORDER_CORE_ACTION_Y || y >= RECORDER_CORE_ACTION_Y + RECORDER_CORE_ACTION_H)
    return RECORDER_TOUCH_OTHER;
  if (ui->settings) {
    if (x >= 16 && x < 124) return RECORDER_TOUCH_BACK;
    if (x >= 134 && x < 304) return RECORDER_TOUCH_WIFI;
  } else {
    if (voice_visible && x >= RECORDER_CORE_ACTION_X &&
        x < RECORDER_CORE_ACTION_X + RECORDER_CORE_ACTION_W)
      return RECORDER_TOUCH_VOICE;
    if (settings_visible && x >= RECORDER_CORE_SETTINGS_X &&
        x < RECORDER_CORE_SETTINGS_X + RECORDER_CORE_SETTINGS_W)
      return RECORDER_TOUCH_SETTINGS;
  }
  return RECORDER_TOUCH_OTHER;
}

static uint8_t slider_level(int x) {
  int position = x - RECORDER_CORE_SLIDER_X;
  if (position < 0) position = 0;
  if (position > RECORDER_CORE_SLIDER_W) position = RECORDER_CORE_SLIDER_W;
  unsigned steps = SCREEN_BRIGHTNESS_LEVEL_COUNT - 1;
  return (uint8_t)(steps - (steps * (unsigned)position + RECORDER_CORE_SLIDER_W / 2) /
                   RECORDER_CORE_SLIDER_W);
}

recorder_ui_command_t recorder_ui_touch(recorder_ui_t *ui, bool down, int x, int y,
                                        bool can_open, bool voice_visible, bool settings_visible) {
  if (down) {
    recorder_touch_area_t area = touch_area(ui, x, y, voice_visible, can_open && settings_visible);
    bool began = ui->touch == RECORDER_TOUCH_NONE;
    if (began) {
      ui->touch = area;
      ui->touch_armed = true;
    } else if (area != ui->touch) {
      ui->touch_armed = false;
    }

    if (ui->touch == RECORDER_TOUCH_SLIDER) {
      uint8_t level = slider_level(x);
      if (began || ui->slider_level != level) {
        ui->slider_level = level;
        return (recorder_ui_command_t){RECORDER_UI_BRIGHTNESS_PREVIEW, level};
      }
    }
    return (recorder_ui_command_t){0};
  }

  recorder_touch_area_t released = ui->touch;
  ui->touch = RECORDER_TOUCH_NONE;
  if (released == RECORDER_TOUCH_SLIDER)
    return (recorder_ui_command_t){RECORDER_UI_BRIGHTNESS_SAVE, ui->slider_level};
  if (!ui->touch_armed) return (recorder_ui_command_t){0};
  if (released == RECORDER_TOUCH_SETTINGS && can_open) {
    ui->settings = true;
    ui->focus = RECORDER_UI_FOCUS_BRIGHTNESS;
  } else if (released == RECORDER_TOUCH_BACK || released == RECORDER_TOUCH_WIFI) {
    ui->settings = false;
    if (released == RECORDER_TOUCH_WIFI)
      return (recorder_ui_command_t){.kind = RECORDER_UI_WIFI_SETUP};
  }
  return (recorder_ui_command_t){0};
}

recorder_ui_command_t recorder_ui_keys(recorder_ui_t *ui, bool key1, bool key2,
                                       uint32_t now_ms, bool can_open, uint8_t brightness) {
  if (!ui->keys_sampled) {
    ui->keys_sampled = true;
    ui->key2_consumed = key2; /* The hand that woke the board is still on the key. */
  }
  button_event_t key1_event = button_poll(&ui->key1, key1, now_ms);
  button_event_t key2_event = button_poll(&ui->key2, key2, now_ms);
  if (!ui->settings && can_open && key2 && button_is_pressed(&ui->key2) &&
      !ui->key2_consumed && now_ms - ui->key2.press_ms >= MENU_HOLD_MS) {
    ui->settings = true;
    ui->focus = RECORDER_UI_FOCUS_BRIGHTNESS;
    ui->key2_consumed = true;
  }
  if (key2_event == BUTTON_EVENT_RELEASED) {
    if (ui->key2_consumed) {
      ui->key2_consumed = false;
    } else if (ui->settings) {
      ui->focus = (ui->focus + 1) % RECORDER_UI_FOCUS_COUNT;
    } else if (now_ms - ui->key2.press_ms < MENU_HOLD_MS) {
      return (recorder_ui_command_t){RECORDER_UI_BRIGHTNESS_SAVE,
                                     (brightness + 1) % SCREEN_BRIGHTNESS_LEVEL_COUNT};
    }
  }

  if (ui->key2_consumed && !key2 && !button_is_pressed(&ui->key2) &&
      now_ms - ui->key2.raw_since_ms >= ui->key2.debounce_ms)
    ui->key2_consumed = false;

  if (key1_event == BUTTON_EVENT_PRESSED) ui->key1_select_armed = ui->settings;
  if (key1_event == BUTTON_EVENT_RELEASED && ui->key1_select_armed) {
    ui->key1_select_armed = false;
    if (ui->settings) {
      switch (ui->focus) {
        case RECORDER_UI_FOCUS_BRIGHTNESS:
          return (recorder_ui_command_t){RECORDER_UI_BRIGHTNESS_SAVE,
                                         (brightness + 1) % SCREEN_BRIGHTNESS_LEVEL_COUNT};
        case RECORDER_UI_FOCUS_WIFI:
          ui->settings = false;
          return (recorder_ui_command_t){.kind = RECORDER_UI_WIFI_SETUP};
        case RECORDER_UI_FOCUS_BACK:
          ui->settings = false;
          break;
        case RECORDER_UI_FOCUS_COUNT:
          break;
      }
    }
  }
  return (recorder_ui_command_t){0};
}

bool recorder_ui_voice_touch(const recorder_ui_t *ui) {
  return ui->touch == RECORDER_TOUCH_VOICE;
}

bool recorder_ui_voice_key_allowed(const recorder_ui_t *ui) {
  return !ui->settings;
}
