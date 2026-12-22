#include "screen_renderer.h"
#include "recorder_ui.h"
#include "screen_brightness.h"
#include "vendor/qrcodegen.h"
#include "lvgl.h"

#if LV_TXT_ENC != LV_TXT_ENC_UTF8
#error "The recorder UI requires CONFIG_LV_TXT_ENC_UTF8=y for Cyrillic labels."
#endif

#include <stdio.h>
#include <string.h>

LV_FONT_DECLARE(recorder_font);

enum {
  BACKGROUND = 0x101419,
  SURFACE = 0x222c36,
  RULE = 0x323d49,
  TEXT = 0xf0f4f8,
  MUTED = 0xa6b5c3,
  READY = 0x81dca7,
  CAUTION = 0xffc475,
  ERROR = 0xff8a91,
  QR_MODULES = 37,
  QR_SIZE = QR_MODULES * 3,
};

typedef struct {
  lv_obj_t *obj;
  int x, y, w, h;
  uint32_t color;
} view_item_t;

static struct {
  lv_obj_t *root;
  view_item_t labels[17];
  view_item_t boxes[14];
  unsigned labels_used, boxes_used;
  lv_obj_t *qr;
  lv_obj_t *idle_icon;
  lv_obj_t *battery_icon;
  char qr_ssid[33];
  int battery_percent;
  bool qr_used, idle_icon_used, battery_icon_used, battery_charging;
} s_view;

static uint8_t s_qr_modules[qrcodegen_BUFFER_LEN_FOR_VERSION(3)];

static void visibility(lv_obj_t *obj, bool visible) {
  if (!obj || visible == !lv_obj_has_flag(obj, LV_OBJ_FLAG_HIDDEN)) return;
  if (visible) lv_obj_remove_flag(obj, LV_OBJ_FLAG_HIDDEN);
  else lv_obj_add_flag(obj, LV_OBJ_FLAG_HIDDEN);
}

static void place(view_item_t *item, int x, int y, int w, int h) {
  if (item->x != x || item->y != y) {
    lv_obj_set_pos(item->obj, x, y);
    item->x = x;
    item->y = y;
  }
  if (item->w != w || item->h != h) {
    lv_obj_set_size(item->obj, w, h);
    item->w = w;
    item->h = h;
  }
}

static void label(int x, int y, int w, uint32_t color, const char *text, bool center) {
  if (!text || !*text || s_view.labels_used == sizeof(s_view.labels) / sizeof(s_view.labels[0]))
    return;
  view_item_t *item = &s_view.labels[s_view.labels_used++];
  if (!item->obj) {
    item->obj = lv_label_create(s_view.root);
    if (!item->obj) return;
    lv_obj_set_style_text_font(item->obj, &recorder_font, 0);
    lv_obj_set_style_text_line_space(item->obj, 2, 0);
  }
  place(item, x, y, w, LV_SIZE_CONTENT);
  if (item->color != color) {
    lv_obj_set_style_text_color(item->obj, lv_color_hex(color), 0);
    item->color = color;
  }
  const lv_text_align_t align = center ? LV_TEXT_ALIGN_CENTER : LV_TEXT_ALIGN_LEFT;
  if (lv_obj_get_style_text_align(item->obj, 0) != align)
    lv_obj_set_style_text_align(item->obj, align, 0);
  if (strcmp(lv_label_get_text(item->obj), text)) lv_label_set_text(item->obj, text);
  visibility(item->obj, true);
}

static void box(int x, int y, int w, int h, uint32_t color) {
  if (w <= 0 || h <= 0 || s_view.boxes_used == sizeof(s_view.boxes) / sizeof(s_view.boxes[0]))
    return;
  view_item_t *item = &s_view.boxes[s_view.boxes_used++];
  if (!item->obj) {
    item->obj = lv_obj_create(s_view.root);
    if (!item->obj) return;
    lv_obj_remove_style_all(item->obj);
    lv_obj_remove_flag(item->obj, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_opa(item->obj, LV_OPA_COVER, 0);
  }
  place(item, x, y, w, h);
  if (item->color != color) {
    lv_obj_set_style_bg_color(item->obj, lv_color_hex(color), 0);
    item->color = color;
  }
  const int index = (int)s_view.boxes_used - 1;
  if (lv_obj_get_index(item->obj) != index) lv_obj_move_to_index(item->obj, index);
  visibility(item->obj, true);
}

static void control(int x, int y, int w, int h, uint32_t bg, uint32_t fg, const char *title) {
  box(x, y, w, h, bg);
  label(x + 2, y + (h - recorder_font.line_height) / 2, w - 4, fg, title, true);
}

static uint32_t accent(const screen_render_model_t *m) {
  if (m->state == STATE_ERROR || m->state == STATE_RECORDING) return ERROR;
  if (m->state == STATE_PLAYING) return 0x93caff;
  if (m->state == STATE_PROCESSING || m->backend_status != 200) return CAUTION;
  return READY;
}

enum { BATTERY_WIDTH = 19, BATTERY_HEIGHT = 11 };

static uint16_t s_battery_pixels[BATTERY_WIDTH * BATTERY_HEIGHT];
static const lv_image_dsc_t s_battery_image = {
  .header = {
    .magic = LV_IMAGE_HEADER_MAGIC,
    .cf = LV_COLOR_FORMAT_RGB565,
    .w = BATTERY_WIDTH,
    .h = BATTERY_HEIGHT,
    .stride = BATTERY_WIDTH * sizeof(uint16_t),
  },
  .data_size = sizeof(s_battery_pixels),
  .data = (const uint8_t *)s_battery_pixels,
};

static uint16_t rgb565(uint32_t color) {
  return ((color & 0xf80000) >> 8) | ((color & 0x00fc00) >> 5) | ((color & 0x0000f8) >> 3);
}

static void update_battery_icon(int percent, bool charging) {
  static const uint8_t bolt[] = {0x06, 0x0c, 0x18, 0x1e, 0x06, 0x0c, 0x08};
  const int fill_width = (percent * 12 + 50) / 100;
  for (int y = 0; y < BATTERY_HEIGHT; ++y) {
    for (int x = 0; x < BATTERY_WIDTH; ++x) {
      const bool outline = ((x == 0 || x == 15) && y > 0 && y < BATTERY_HEIGHT - 1) ||
                           ((y == 0 || y == BATTERY_HEIGHT - 1) && x > 0 && x < 15);
      const bool terminal = x >= 16 && x <= 17 && y >= 3 && y <= 7;
      const bool filled = x >= 2 && x < 2 + fill_width && y >= 2 && y <= 8;
      const bool lit = charging && y >= 2 && y <= 8 && x >= 5 && x <= 9 &&
                       (bolt[y - 2] & (1u << (9 - x)));
      uint32_t color = outline || terminal ? MUTED : BACKGROUND;
      if (filled) color = charging ? RULE : MUTED;
      if (lit) color = READY;
      s_battery_pixels[y * BATTERY_WIDTH + x] = rgb565(color);
    }
  }
}

static void draw_battery(lv_event_t *event) {
  lv_area_t bounds;
  lv_obj_get_coords(lv_event_get_target(event), &bounds);
  lv_draw_image_dsc_t image;
  lv_draw_image_dsc_init(&image);
  image.src = &s_battery_image;
  lv_draw_image(lv_event_get_layer(event), &image, &bounds);
}

static void battery_label(const screen_render_model_t *m, int x, int y, int w) {
  if (m->battery_percent < 0 || m->battery_percent > 100) {
    label(x, y, w, MUTED, m->usb ? "USB" : "-", true);
    return;
  }
  char power[8];
  snprintf(power, sizeof(power), "%u%%", (unsigned)m->battery_percent);
  const bool first = !s_view.battery_icon;
  if (first) {
    s_view.battery_icon = lv_obj_create(s_view.root);
    if (s_view.battery_icon) {
      lv_obj_remove_style_all(s_view.battery_icon);
      lv_obj_remove_flag(s_view.battery_icon, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
      lv_obj_set_size(s_view.battery_icon, BATTERY_WIDTH, BATTERY_HEIGHT);
      lv_obj_add_event_cb(s_view.battery_icon, draw_battery, LV_EVENT_DRAW_MAIN, NULL);
    }
  }
  label(x, y, w - BATTERY_WIDTH - 4, MUTED, power, true);
  if (!s_view.battery_icon) return;
  lv_obj_set_pos(s_view.battery_icon, x + w - BATTERY_WIDTH, y + 4);
  if (first || s_view.battery_charging != m->charging ||
      s_view.battery_percent != m->battery_percent) {
    update_battery_icon(m->battery_percent, m->charging);
    s_view.battery_charging = m->charging;
    s_view.battery_percent = m->battery_percent;
    lv_obj_invalidate(s_view.battery_icon);
  }
  visibility(s_view.battery_icon, true);
  s_view.battery_icon_used = true;
}

static void icon_circle(lv_layer_t *layer, int x, int y, int radius, uint32_t color) {
  lv_draw_rect_dsc_t circle;
  lv_draw_rect_dsc_init(&circle);
  circle.radius = LV_RADIUS_CIRCLE;
  circle.bg_color = lv_color_hex(color);
  circle.bg_opa = LV_OPA_COVER;
  lv_area_t bounds = {x - radius, y - radius, x + radius, y + radius};
  lv_draw_rect(layer, &circle, &bounds);
}

static void draw_idle_icon(lv_event_t *event) {
  lv_area_t area;
  lv_obj_get_coords(lv_event_get_target(event), &area);
  const int radius = lv_area_get_width(&area) / 2;
  const int x = area.x1 + radius, y = area.y1 + radius;
  lv_layer_t *layer = lv_event_get_layer(event);
  /* Keep the proportions and RGB565 colors of SCREEN_ICON_IDLE. */
  const uint32_t blue = 0x7396ff, panel = 0x081829, white = 0xeff3ff;
  icon_circle(layer, x, y, radius, blue);
  icon_circle(layer, x, y, 32 * radius / 37, panel);
  icon_circle(layer, x, y, 17 * radius / 37, blue);
  icon_circle(layer, x, y, 12 * radius / 37, panel);
  icon_circle(layer, x, y, 6 * radius / 37, blue);
  icon_circle(layer, x - 23 * radius / 37, y, 3 * radius / 37, white);
  icon_circle(layer, x + 23 * radius / 37, y, 3 * radius / 37, white);
}

static void place_idle_icon(int x, int y, int radius) {
  if (!s_view.idle_icon) {
    s_view.idle_icon = lv_obj_create(s_view.root);
    if (!s_view.idle_icon) return;
    lv_obj_remove_style_all(s_view.idle_icon);
    lv_obj_remove_flag(s_view.idle_icon, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(s_view.idle_icon, draw_idle_icon, LV_EVENT_DRAW_MAIN, NULL);
  }
  lv_obj_set_size(s_view.idle_icon, radius * 2 + 1, radius * 2 + 1);
  lv_obj_set_pos(s_view.idle_icon, x, y);
  visibility(s_view.idle_icon, true);
  s_view.idle_icon_used = true;
}

static void stick_idle_content(const screen_render_model_t *m, int x, int y,
                               int w, int h, int radius) {
  const int center_y = y + h / 2;
  const int icon_top = center_y - radius;
  const int icon_end = center_y + radius + 1;
  const int title_top = icon_end + (y + h - icon_end - recorder_font.line_height) / 2;
  place_idle_icon(x + w / 2 - radius, icon_top, radius);
  label(x, title_top, w, accent(m), m->view.title, true);
  if (m->wake_status == 1) {
    const int hint_top = y + (icon_top - y - recorder_font.line_height) / 2;
    label(x, hint_top, w, MUTED, "Скажите Затея", true);
  }
}

static bool show_idle_icon(const screen_render_model_t *m) {
  return m->state == STATE_IDLE && m->view.icon == SCREEN_ICON_IDLE;
}

static void state_content(const screen_render_model_t *m, int x, int y, int w) {
  label(x, y, w, accent(m), m->view.title, true);
  if (m->state == STATE_RECORDING) {
    const uint32_t warning = m->timer.warning == SCREEN_RECORDING_FIVE_SECONDS ? ERROR :
                             m->timer.warning == SCREEN_RECORDING_TEN_SECONDS ? CAUTION : TEXT;
    label(x, y + 34, w, warning, m->timer.text, true);
    label(x, y + 62, w, MUTED, "До конца", true);
    if (!m->touch_input)
      label(x, y + 87, w, MUTED, m->hold_mode ? "Отпустите" : "Нажмите", true);
  } else {
    const char *hint = m->view.hint;
    if (m->touch_input && m->state == STATE_PLAYING) hint = "";
    label(x, y + 32, w, MUTED, hint, true);
  }
}

static void shade_handle(void) {
  box(139, 8, 42, 4, MUTED);
}

static void core_status(const screen_render_model_t *m, int height) {
  if (m->realtime_state) {
    const int status = m->realtime_state;
    const bool audio_test = status >= 7;
    const char *title = audio_test ? "Проверка звука" : "Живой диалог";
    const char *caption = status == 1 ? "Подключение" :
          status == 2 ? "Микрофон включён" :
          status == 3 ? "Ответ. Микрофон на паузе" :
          status == 6 ? "Жду слово Затея" :
          status == 7 ? "1/2 Память" :
          status == 8 ? "2/2 WebSocket" :
          status == 9 ? "Завершено" :
          status == 11 ? "2/2 Жду Wi-Fi" :
          status == 12 ? "2/2 Жду синхронизацию" :
          status == 13 ? "Нет Wi-Fi" :
          status == 14 ? "Время не синхронизировано" :
          status == 15 ? "Нет связи со шлюзом" :
          status == 16 ? "Завершено с паузами" :
          status == 10 ? "Сбой проверки" : "Завершение";
    const bool waiting = status == 11 || status == 12;
    const bool failed = status == 10 || (status >= 13 && status <= 15);
    if (status == 6) shade_handle();
    label(16, 44, 288, failed ? ERROR : status == 16 ? CAUTION : READY, title, true);
    label(16, 100, 288, TEXT, caption, true);
    control(RECORDER_CORE_STOP_X, RECORDER_CORE_STOP_Y,
            RECORDER_CORE_STOP_W, RECORDER_CORE_STOP_H, SURFACE,
            status == 9 ? TEXT : ERROR, status >= 9 && !waiting ? "Закрыть" : "Остановить");
    return;
  }
  shade_handle();
  if (m->state != STATE_IDLE || m->wake_status >= 2 || !m->touch_ready)
    label(16, 33, 288, accent(m), m->view.title, true);
  place_idle_icon(RECORDER_CORE_ICON_X - RECORDER_CORE_ICON_RADIUS,
                  RECORDER_CORE_ICON_Y - RECORDER_CORE_ICON_RADIUS, RECORDER_CORE_ICON_RADIUS);

  const char *hint = m->view.hint;
  const bool actionable = screen_ui_core_action(m) != NULL;
  switch (m->state) {
    case STATE_RECORDING: {
      const uint32_t color = m->timer.warning == SCREEN_RECORDING_FIVE_SECONDS ? ERROR :
                             m->timer.warning == SCREEN_RECORDING_TEN_SECONDS ? CAUTION : TEXT;
      label(16, 168, 288, color, m->timer.text, true);
      label(16, 197, 288, MUTED, "Коснитесь для отправки", true);
      return;
    }
    case STATE_IDLE:
      if (m->wake_status >= 2) {
        label(16, 196, 288, MUTED, "Коснитесь для отмены", true);
      } else if (actionable) {
        const char *caption = m->wake_status == 1 ?
                              "Коснитесь или скажите Затея" : "Коснитесь для записи";
        label(16, height - recorder_font.line_height - 8, 288,
              m->offline.just_saved ? READY : MUTED,
              m->offline.just_saved ? "Сохранено на SD" : caption, true);
        return;
      }
      break;
    case STATE_PROCESSING:
    case STATE_PLAYING:
      label(16, 196, 288, MUTED, "Коснитесь для остановки", true);
      if (m->state == STATE_PLAYING) hint = NULL;
      break;
    case STATE_ERROR:
      label(16, 196, 288, MUTED, "Коснитесь для сброса", true);
      break;
    default:
      break;
  }
  label(16, 168, 288, MUTED, hint, true);
  if (m->offline.just_saved && m->state == STATE_IDLE && m->wake_status < 2)
    label(16, 210, 288, READY, "Сохранено на SD", true);
}

static void stick_status(const screen_render_model_t *m, int width, int height) {
  const bool online = m->wifi && m->backend_status == 200;
  if (width > height) {
    bool left = m->rotation == SCREEN_ROTATION_270;
    int side = left ? 5 : 163;
    int content = left ? 84 : 7;
    box(left ? 79 : 157, 8, 1, 119, RULE);
    if (online) {
      battery_label(m, side, 45, 71);
      label(side, 72, 71, MUTED, "В сети", true);
    } else {
      battery_label(m, side, 25, 71);
      label(side, 52, 71, m->wifi ? MUTED : CAUTION, "Wi-Fi", true);
      label(side, 76, 71, m->backend_status == 200 ? MUTED : CAUTION, "Сервер", true);
    }
    if (show_idle_icon(m)) stick_idle_content(m, content, 8, 149, height - 16, 28);
    else state_content(m, content, 16, 149);
    return;
  }
  label(4, 10, 53, TEXT, "Затея", false);
  battery_label(m, 61, 10, 70);
  if (show_idle_icon(m)) stick_idle_content(m, 6, 36, 123, 155, 34);
  else state_content(m, 6, 60, 123);
  box(8, 191, 119, 1, RULE);
  if (online) {
    label(4, 201, 127, MUTED, "В сети", true);
  } else {
    label(4, 201, 60, m->wifi ? MUTED : CAUTION, "Wi-Fi", true);
    label(65, 201, 65, m->backend_status == 200 ? MUTED : CAUTION, "Сервер", true);
  }
}

static void core_shade(const screen_render_model_t *m) {
  shade_handle();
  label(16, 20, 112, TEXT, "Состояние", false);
  battery_label(m, 218, 20, 86);
  if (m->state == STATE_RECORDING)
    label(127, 20, 85, accent(m), m->timer.text, true);
  else if (m->realtime_state == 6)
    label(127, 20, 85, READY, "Ожидание", true);
  else if (!m->shade_actions_allowed)
    label(127, 20, 85, accent(m), m->state == STATE_PLAYING ? "Ответ" : "Занято", true);
  box(16, 46, 288, 1, RULE);
  label(16, 54, 140, m->wifi ? READY : CAUTION, m->wifi ? "Wi-Fi подключён" : "Wi-Fi отключён", false);
  label(163, 54, 141, m->backend_status == 200 ? READY : CAUTION,
        m->backend_status == 200 ? "Сервер готов" : "Сервер не готов", false);
  label(16, 78, 288, MUTED, m->device_id, false);
  const char *sd = m->offline.storage_error ? "Ошибка SD" :
                   m->offline.just_saved ? "Сохранено на SD" :
                   m->offline.delivery_blocked ? "Нет подтверждения" :
                   m->offline.card_ready ? "SD подключена" : "SD недоступна";
  const uint32_t sd_color = m->offline.storage_error ? ERROR :
                            m->offline.delivery_blocked ? CAUTION : MUTED;
  label(16, 102, 171, sd_color, sd, false);
  char pending[28];
  snprintf(pending, sizeof(pending), "В очереди %u", m->offline.pending);
  label(190, 102, 114, MUTED, pending, true);

  screen_brightness_t brightness = {0};
  screen_brightness_restore(&brightness, m->brightness_level);
  char percent[8];
  snprintf(percent, sizeof(percent), "%u%%", screen_brightness_percent(&brightness));
  label(16, 126, 91, m->brightness_save_failed ? ERROR : TEXT,
        m->brightness_save_failed ? "Сбой ярк." : "Яркость", false);
  label(107, 126, 47, m->brightness_save_failed ? ERROR : READY, percent, true);
  int marker = RECORDER_CORE_SLIDER_X + (SCREEN_BRIGHTNESS_LEVEL_COUNT - 1 - brightness.level) *
              RECORDER_CORE_SLIDER_W / (SCREEN_BRIGHTNESS_LEVEL_COUNT - 1);
  box(RECORDER_CORE_SLIDER_X, RECORDER_CORE_SLIDER_Y, RECORDER_CORE_SLIDER_W + 1, 6, RULE);
  if (marker > RECORDER_CORE_SLIDER_X)
    box(RECORDER_CORE_SLIDER_X, RECORDER_CORE_SLIDER_Y + 1, marker - RECORDER_CORE_SLIDER_X, 4, READY);
  box(marker - 5, RECORDER_CORE_SLIDER_Y - 6, 11, 18, READY);

  snprintf(percent, sizeof(percent), "%u%%", m->volume_percent);
  label(164, 126, 94, m->volume_save_failed ? ERROR : TEXT,
        m->volume_save_failed ? "Сбой звука" : "Громкость", false);
  label(258, 126, 46, m->volume_save_failed ? ERROR : READY, percent, true);
  marker = RECORDER_CORE_VOLUME_X + RECORDER_CORE_VOLUME_W * m->volume_percent / 100;
  box(RECORDER_CORE_VOLUME_X, RECORDER_CORE_SLIDER_Y, RECORDER_CORE_VOLUME_W + 1, 6, RULE);
  if (marker > RECORDER_CORE_VOLUME_X)
    box(RECORDER_CORE_VOLUME_X, RECORDER_CORE_SLIDER_Y + 1, marker - RECORDER_CORE_VOLUME_X, 4, READY);
  box(marker - 5, RECORDER_CORE_SLIDER_Y - 6, 11, 18, READY);
  const int wake_x = RECORDER_CORE_SHADE_WAKE_X;
  const int wake_y = RECORDER_CORE_SHADE_WAKE_Y + 2;
  const bool wake_allowed = m->shade_actions_allowed || m->realtime_state == 6;
  const uint32_t wake_color = wake_allowed ? TEXT : MUTED;
  box(wake_x, wake_y + 2, 16, 16, wake_allowed ? MUTED : RULE);
  box(wake_x + 2, wake_y + 4, 12, 12, BACKGROUND);
  if (m->wake_enabled)
    box(wake_x + 4, wake_y + 6, 8, 8, wake_allowed ? READY : MUTED);
  label(wake_x + 24, wake_y, 167, wake_color, "Диалог по слову", false);
  label(wake_x + 192, wake_y, 96, m->wake_save_failed ? ERROR : MUTED,
        m->wake_save_failed ? "Не сохран." : "При USB", true);

  control(RECORDER_CORE_SHADE_WIFI_X, RECORDER_CORE_SHADE_BUTTON_Y,
          RECORDER_CORE_SHADE_WIFI_W, RECORDER_CORE_SHADE_BUTTON_H, SURFACE,
          m->shade_actions_allowed ? TEXT : MUTED, "Wi-Fi");
  control(RECORDER_CORE_SHADE_AUDIO_X, RECORDER_CORE_SHADE_BUTTON_Y,
          RECORDER_CORE_SHADE_AUDIO_W, RECORDER_CORE_SHADE_BUTTON_H, SURFACE,
          m->audio_test_available ? TEXT : MUTED, "Звук");
  control(RECORDER_CORE_SHADE_REALTIME_X, RECORDER_CORE_SHADE_BUTTON_Y,
          RECORDER_CORE_SHADE_REALTIME_W, RECORDER_CORE_SHADE_BUTTON_H, SURFACE,
          m->realtime_available ? TEXT : MUTED, "Диалог");
}

static void stick_settings(const screen_render_model_t *m, int width, int height, const char *percent) {
  const bool wide = width > height;
  const int row_y = wide ? 28 : 43;
  const int row_h = wide ? 26 : 40;
  const int gap = wide ? 2 : 7;
  const char *options[] = {"Яркость", "Настройка Wi-Fi", "Назад"};
  label(6, wide ? 4 : 12, width - 12, TEXT, "Настройки", true);
  for (int i = 0; i < RECORDER_UI_FOCUS_COUNT; ++i) {
    const bool focused = m->focus == (recorder_ui_focus_t)i;
    const int y = row_y + i * (row_h + gap);
    box(5, y, width - 10, row_h, focused ? READY : SURFACE);
    const uint32_t color = focused ? BACKGROUND : TEXT;
    if (i == RECORDER_UI_FOCUS_BRIGHTNESS) {
      label(10, y + (row_h - recorder_font.line_height) / 2, width - 65, color, options[i], false);
      label(width - 54, y + (row_h - recorder_font.line_height) / 2, 47, color, percent, true);
    } else {
      label(8, y + (row_h - recorder_font.line_height) / 2, width - 16, color,
            wide ? options[i] : i == RECORDER_UI_FOCUS_WIFI ? "Wi-Fi" : options[i], true);
    }
  }
  if (m->brightness_save_failed)
    label(4, wide ? 114 : 191, width - 8, ERROR,
          wide ? "Яркость не сохранена" : "Яркость не\nсохранена", true);
  else
    label(4, wide ? 114 : 191, width - 8, MUTED,
          wide ? "KEY1 выбор   KEY2 далее" : "KEY1 выбрать\nKEY2 дальше", true);
}

static void draw_qr(lv_event_t *event) {
  lv_area_t bounds;
  lv_obj_get_coords(lv_event_get_target(event), &bounds);
  lv_layer_t *layer = lv_event_get_layer(event);
  const lv_area_t clip = {
    LV_MAX(bounds.x1, layer->_clip_area.x1), LV_MAX(bounds.y1, layer->_clip_area.y1),
    LV_MIN(bounds.x2, layer->_clip_area.x2), LV_MIN(bounds.y2, layer->_clip_area.y2),
  };
  if (clip.x1 > clip.x2 || clip.y1 > clip.y2) return;

  lv_draw_rect_dsc_t fill;
  lv_draw_rect_dsc_init(&fill);
  fill.bg_opa = LV_OPA_COVER;
  fill.bg_color = lv_color_white();
  lv_draw_rect(layer, &fill, &clip);

  fill.bg_color = lv_color_black();
  const int origin_x = bounds.x1 + 12;
  const int origin_y = bounds.y1 + 12;
  const int modules = qrcodegen_getSize(s_qr_modules);
  for (int row = 0; row < modules; ++row) {
    const int top = origin_y + 3 * row;
    if (top + 2 < clip.y1 || top > clip.y2) continue;
    int col = 0;
    while (col < modules) {
      if (!qrcodegen_getModule(s_qr_modules, col, row)) {
        ++col;
        continue;
      }
      const int start = col++;
      while (col < modules && qrcodegen_getModule(s_qr_modules, col, row)) ++col;
      const lv_area_t run = {origin_x + 3 * start, top, origin_x + 3 * col - 1, top + 2};
      if (run.x1 <= clip.x2 && run.x2 >= clip.x1)
        lv_draw_rect(layer, &fill, &run);
    }
  }
}

static void setup_qr(const char *ssid, int x, int y) {
  if (!ssid || !*ssid || strlen(ssid) > 32 || strpbrk(ssid, "\\;,:\"")) return;
  if (strcmp(s_view.qr_ssid, ssid)) {
    uint8_t scratch[qrcodegen_BUFFER_LEN_FOR_VERSION(3)];
    char payload[64];
    snprintf(payload, sizeof(payload), "WIFI:T:nopass;S:%s;;", ssid);
    if (!qrcodegen_encodeText(payload, scratch, s_qr_modules, qrcodegen_Ecc_MEDIUM, 3, 3,
                              qrcodegen_Mask_AUTO, true)) {
      s_view.qr_ssid[0] = 0;
      return;
    }
    strcpy(s_view.qr_ssid, ssid);
    if (s_view.qr) lv_obj_invalidate(s_view.qr);
  }
  if (!s_view.qr) {
    s_view.qr = lv_obj_create(s_view.root);
    if (!s_view.qr) return;
    lv_obj_remove_style_all(s_view.qr);
    lv_obj_remove_flag(s_view.qr, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_size(s_view.qr, QR_SIZE, QR_SIZE);
    lv_obj_add_event_cb(s_view.qr, draw_qr, LV_EVENT_DRAW_MAIN, NULL);
  }
  lv_obj_set_pos(s_view.qr, x, y);
  visibility(s_view.qr, true);
  s_view.qr_used = true;
}

static void access_point(const screen_render_model_t *m, int width, int height) {
  const char *ssid = m->ssid;
  if (m->touch_input) {
    shade_handle();
    label(16, 20, 288, TEXT, "Настройка Wi-Fi", false);
    box(16, 45, 288, 1, RULE);
    setup_qr(ssid, 16, 50);
    label(142, 52, 162, MUTED, "Подключитесь к Wi-Fi", false);
    label(142, 97, 162, TEXT, ssid, false);
    label(142, 121, 162, READY, "192.168.4.1", false);
    label(142, 142, 162, MUTED, m->device_id, false);
    if (screen_ui_core_action(m)) {
      place_idle_icon(RECORDER_CORE_AP_ICON_X - RECORDER_CORE_AP_ICON_RADIUS,
                      RECORDER_CORE_AP_ICON_Y - RECORDER_CORE_AP_ICON_RADIUS,
                      RECORDER_CORE_AP_ICON_RADIUS);
      label(16, 180, 176, MUTED, "Коснитесь иконки для записи на SD", false);
    }
  } else if (width > height) {
    bool left = m->rotation == SCREEN_ROTATION_270;
    int text_x = left ? 5 : 122;
    setup_qr(ssid, left ? 124 : 4, 12);
    label(text_x, 5, 114, TEXT, "Настройка Wi-Fi", true);
    label(text_x, 46, 114, MUTED, ssid, true);
    label(text_x, 88, 114, READY, "192.168.4.1", true);
    label(text_x, 111, 114, MUTED, "Удерж. KEY2", true);
  } else {
    label(4, 8, 127, TEXT, "Настройка", true);
    setup_qr(ssid, (width - QR_SIZE) / 2, 33);
    label(5, 151, 125, MUTED, ssid, true);
    label(5, 190, 125, READY, "192.168.4.1", true);
    label(5, 215, 125, MUTED, "Удерж. KEY2", true);
  }
}

static void root_deleted(lv_event_t *event) {
  if (lv_event_get_target(event) == s_view.root) memset(&s_view, 0, sizeof(s_view));
}

void recorder_lvgl_view(const screen_render_model_t *m, int width, int height) {
  lv_obj_t *root = lv_screen_active();
  if (!root || !m) return;
  if (s_view.root != root) {
    memset(&s_view, 0, sizeof(s_view));
    s_view.root = root;
    lv_obj_add_event_cb(root, root_deleted, LV_EVENT_DELETE, NULL);
    lv_obj_remove_flag(root, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_bg_opa(root, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(root, lv_color_hex(BACKGROUND), 0);
  }
  s_view.labels_used = s_view.boxes_used = 0;
  s_view.qr_used = s_view.idle_icon_used = s_view.battery_icon_used = false;

  if (m->touch_input && m->realtime_state && !(m->realtime_state == 6 && m->shade)) {
    core_status(m, height);
  } else if (m->touch_input && m->shade) {
    core_shade(m);
  } else if (m->settings_menu) {
    screen_brightness_t brightness = {0};
    screen_brightness_restore(&brightness, m->brightness_level);
    char percent[8];
    snprintf(percent, sizeof(percent), "%u%%", screen_brightness_percent(&brightness));
    stick_settings(m, width, height, percent);
  } else if (m->setup) {
    access_point(m, width, height);
  } else if (m->touch_input) {
    core_status(m, height);
  } else {
    stick_status(m, width, height);
  }

  for (unsigned i = s_view.labels_used; i < sizeof(s_view.labels) / sizeof(s_view.labels[0]); ++i)
    visibility(s_view.labels[i].obj, false);
  for (unsigned i = s_view.boxes_used; i < sizeof(s_view.boxes) / sizeof(s_view.boxes[0]); ++i)
    visibility(s_view.boxes[i].obj, false);
  visibility(s_view.qr, s_view.qr_used);
  visibility(s_view.idle_icon, s_view.idle_icon_used);
  visibility(s_view.battery_icon, s_view.battery_icon_used);
}
