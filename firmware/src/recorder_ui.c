#include "recorder_ui.h"
#include "screen_brightness.h"

#include <stdlib.h>

#define MENU_HOLD_MS 1000U

void recorder_ui_init(recorder_ui_t *ui) {
  *ui = (recorder_ui_t){0};
  button_init(&ui->key1, BUTTON_DEBOUNCE_MS_DEFAULT, 0);
  button_init(&ui->key2, BUTTON_DEBOUNCE_MS_DEFAULT, 0);
}

#define TAP_MAX_MS 450U
#define TAP_SLOP 14
#define SHADE_SWIPE_DISTANCE 40

static bool in_span(int value, int start, int width) {
  return value >= start && value < start + width;
}

static recorder_touch_area_t touch_area(const recorder_ui_t *ui, int x, int y,
                                       recorder_touch_context_t context) {
  if (context.realtime_active && (!context.realtime_standby || !ui->shade)) {
    if (context.realtime_standby && y < RECORDER_CORE_EDGE_H)
      return RECORDER_TOUCH_SHADE_GESTURE;
    if (in_span(x, RECORDER_CORE_STOP_X, RECORDER_CORE_STOP_W) &&
        in_span(y, RECORDER_CORE_STOP_Y, RECORDER_CORE_STOP_H))
      return RECORDER_TOUCH_REALTIME_STOP;
    return RECORDER_TOUCH_OTHER;
  }
  if (ui->shade) {
    if (in_span(y, RECORDER_CORE_SLIDER_Y - 9, 24)) {
      if (in_span(x, 16, 144)) return RECORDER_TOUCH_SLIDER;
      if (in_span(x, 160, 144)) return RECORDER_TOUCH_VOLUME;
    }
    if ((context.settings_allowed || context.realtime_standby) &&
        in_span(x, RECORDER_CORE_SHADE_WAKE_X, RECORDER_CORE_SHADE_WAKE_W) &&
        in_span(y, RECORDER_CORE_SHADE_WAKE_Y, RECORDER_CORE_SHADE_WAKE_H))
      return RECORDER_TOUCH_WAKE;
    if (context.settings_allowed &&
        in_span(y, RECORDER_CORE_SHADE_BUTTON_Y, RECORDER_CORE_SHADE_BUTTON_H) &&
        in_span(x, RECORDER_CORE_SHADE_WIFI_X, RECORDER_CORE_SHADE_WIFI_W))
      return RECORDER_TOUCH_WIFI;
    if (context.audio_test_available &&
        in_span(y, RECORDER_CORE_SHADE_BUTTON_Y, RECORDER_CORE_SHADE_BUTTON_H) &&
        in_span(x, RECORDER_CORE_SHADE_AUDIO_X, RECORDER_CORE_SHADE_AUDIO_W))
      return RECORDER_TOUCH_AUDIO_TEST;
    if (context.realtime_available &&
        in_span(y, RECORDER_CORE_SHADE_BUTTON_Y, RECORDER_CORE_SHADE_BUTTON_H) &&
        in_span(x, RECORDER_CORE_SHADE_REALTIME_X, RECORDER_CORE_SHADE_REALTIME_W))
      return RECORDER_TOUCH_REALTIME;
    return RECORDER_TOUCH_SHADE_GESTURE;
  }
  if (y < RECORDER_CORE_EDGE_H) return RECORDER_TOUCH_SHADE_GESTURE;
  if (!context.voice_visible) return RECORDER_TOUCH_OTHER;
  const int radius = context.setup ? RECORDER_CORE_AP_ICON_RADIUS : RECORDER_CORE_ICON_RADIUS;
  const int dx = x - (context.setup ? RECORDER_CORE_AP_ICON_X : RECORDER_CORE_ICON_X);
  const int dy = y - (context.setup ? RECORDER_CORE_AP_ICON_Y : RECORDER_CORE_ICON_Y);
  return dx * dx + dy * dy <= radius * radius ? RECORDER_TOUCH_VOICE : RECORDER_TOUCH_OTHER;
}

static unsigned slider_position(int x, int start, int width) {
  int position = x - start;
  if (position < 0) return 0;
  if (position > width) return (unsigned)width;
  return (unsigned)position;
}

static uint8_t slider_level(int x) {
  unsigned position = slider_position(x, RECORDER_CORE_SLIDER_X, RECORDER_CORE_SLIDER_W);
  unsigned steps = SCREEN_BRIGHTNESS_LEVEL_COUNT - 1;
  return (uint8_t)(steps - (steps * (unsigned)position + RECORDER_CORE_SLIDER_W / 2) /
                   RECORDER_CORE_SLIDER_W);
}

static uint8_t volume_percent(int x) {
  unsigned position = slider_position(x, RECORDER_CORE_VOLUME_X, RECORDER_CORE_VOLUME_W);
  return (uint8_t)((100 * position + RECORDER_CORE_VOLUME_W / 2) / RECORDER_CORE_VOLUME_W);
}

static recorder_ui_command_kind_t slider_revert(recorder_touch_area_t area) {
  if (area == RECORDER_TOUCH_SLIDER) return RECORDER_UI_BRIGHTNESS_REVERT;
  if (area == RECORDER_TOUCH_VOLUME) return RECORDER_UI_VOLUME_REVERT;
  return RECORDER_UI_NONE;
}

recorder_ui_command_t recorder_ui_touch(recorder_ui_t *ui, unsigned points, int x, int y,
                                        uint32_t now_ms, recorder_touch_context_t context) {
  if (points > 1 || (points && !context.interactive)) {
    const recorder_ui_command_kind_t revert = slider_revert(ui->touch);
    ui->touch = RECORDER_TOUCH_BLOCKED;
    return (recorder_ui_command_t){.kind = revert};
  }
  if (points) {
    if (ui->touch == RECORDER_TOUCH_BLOCKED) return (recorder_ui_command_t){0};
    const recorder_touch_area_t area = touch_area(ui, x, y, context);
    const bool began = ui->touch == RECORDER_TOUCH_NONE;
    if (began) {
      ui->touch = area;
      ui->touch_x = x;
      ui->touch_y = y;
      ui->touch_ms = now_ms;
      ui->tap_moved = false;
    }
    const int dx = abs(x - ui->touch_x), dy = y - ui->touch_y;
    if (dx > TAP_SLOP || abs(dy) > TAP_SLOP || area != ui->touch) ui->tap_moved = true;
    const int travel = ui->shade ? -dy : dy;
    if ((ui->shade || ui->touch == RECORDER_TOUCH_SHADE_GESTURE) &&
        travel >= SHADE_SWIPE_DISTANCE && travel > dx) {
      const recorder_ui_command_kind_t revert = slider_revert(ui->touch);
      ui->shade = !ui->shade;
      ui->touch = RECORDER_TOUCH_BLOCKED;
      return (recorder_ui_command_t){.kind = revert};
    }
    if (ui->touch == RECORDER_TOUCH_SLIDER) {
      const uint8_t level = slider_level(x);
      if (began || ui->slider_level != level) {
        ui->slider_level = level;
        return (recorder_ui_command_t){RECORDER_UI_BRIGHTNESS_PREVIEW, level};
      }
    } else if (ui->touch == RECORDER_TOUCH_VOLUME) {
      if (!ui->shade) {
        ui->touch = RECORDER_TOUCH_BLOCKED;
        return (recorder_ui_command_t){.kind = RECORDER_UI_VOLUME_REVERT};
      }
      const uint8_t percent = volume_percent(x);
      if (began || ui->volume_percent != percent) {
        ui->volume_percent = percent;
        return (recorder_ui_command_t){RECORDER_UI_VOLUME_PREVIEW, percent};
      }
    }
    return (recorder_ui_command_t){0};
  }

  const recorder_touch_area_t released = ui->touch;
  ui->touch = RECORDER_TOUCH_NONE;
  if (released == RECORDER_TOUCH_SLIDER)
    return (recorder_ui_command_t){context.interactive ? RECORDER_UI_BRIGHTNESS_SAVE :
                                  RECORDER_UI_BRIGHTNESS_REVERT, ui->slider_level};
  if (released == RECORDER_TOUCH_VOLUME)
    return (recorder_ui_command_t){context.interactive && ui->shade ? RECORDER_UI_VOLUME_SAVE :
                                  RECORDER_UI_VOLUME_REVERT, ui->volume_percent};
  if (!context.interactive || ui->tap_moved || now_ms - ui->touch_ms > TAP_MAX_MS)
    return (recorder_ui_command_t){0};
  if (touch_area(ui, ui->touch_x, ui->touch_y, context) == released) {
    if (released == RECORDER_TOUCH_REALTIME_STOP) {
      return (recorder_ui_command_t){.kind = RECORDER_UI_REALTIME_STOP};
    }
    if (released == RECORDER_TOUCH_REALTIME || released == RECORDER_TOUCH_AUDIO_TEST) {
      ui->shade = false;
      return (recorder_ui_command_t){.kind = released == RECORDER_TOUCH_REALTIME ?
          RECORDER_UI_REALTIME : RECORDER_UI_AUDIO_TEST};
    }
  }
  if (released == RECORDER_TOUCH_VOICE &&
      touch_area(ui, ui->touch_x, ui->touch_y, context) == RECORDER_TOUCH_VOICE)
    return (recorder_ui_command_t){.kind = RECORDER_UI_VOICE_TAP};
  if (released == RECORDER_TOUCH_WAKE && (context.settings_allowed || context.realtime_standby))
    return (recorder_ui_command_t){.kind = RECORDER_UI_WAKE_TOGGLE};
  if (released == RECORDER_TOUCH_WIFI && context.settings_allowed) {
    ui->shade = false;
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

bool recorder_ui_voice_key_allowed(const recorder_ui_t *ui) {
  return !ui->settings;
}
