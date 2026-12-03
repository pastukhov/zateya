#include "recorder_lvgl.h"

#include "board_profile.h"
#include "lvgl.h"

#include "esp_attr.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#define DRAW_BUFFER_LINES 6
#define MAX_SCREEN_WIDTH (BOARD_TOUCH_INPUT ? SCREEN_W : SCREEN_H)

static DMA_ATTR uint16_t s_pixels[MAX_SCREEN_WIDTH * DRAW_BUFFER_LINES];
static lv_display_t *s_display;
static screen_rotation_t s_rotation;

static uint32_t clock_ms(void) {
  return (uint32_t)(esp_timer_get_time() / 1000ULL);
}

static void flush(lv_display_t *display, const lv_area_t *area, uint8_t *pixels) {
  screen_partial_rect_t window = {area->x1, area->y1, area->x2, area->y2};
  board_panel_flush(window, (uint16_t *)pixels, s_rotation);
  lv_display_flush_ready(display);
}

bool recorder_lvgl_render(const screen_render_model_t *model, int width, int height) {
  const bool rotation_changed = s_rotation != model->rotation;
  s_rotation = model->rotation;
  bool first = !s_display;
  if (first) {
    lv_init();
    lv_tick_set_cb(clock_ms);
    s_display = lv_display_create(width, height);
    if (!s_display) return false;
    lv_display_set_color_format(s_display, LV_COLOR_FORMAT_RGB565);
    lv_display_set_buffers(s_display, s_pixels, NULL, sizeof(s_pixels),
                           LV_DISPLAY_RENDER_MODE_PARTIAL);
    lv_display_set_flush_cb(s_display, flush);
  } else if (width != lv_display_get_horizontal_resolution(s_display) ||
             height != lv_display_get_vertical_resolution(s_display)) {
    lv_display_set_resolution(s_display, width, height);
  }

  int64_t start = esp_timer_get_time();
  recorder_lvgl_view(model, width, height);
  if (rotation_changed) lv_obj_invalidate(lv_screen_active());
  lv_refr_now(s_display);
  if (first) {
    ESP_LOGI("recorder_ui", "first frame=%lld us, internal free=%u, largest DMA=%u, main stack unused=%u",
             (long long)(esp_timer_get_time() - start),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
             (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA),
             (unsigned)uxTaskGetStackHighWaterMark(NULL));
  }
  return true;
}
