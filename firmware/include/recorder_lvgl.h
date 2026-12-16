#ifndef RECORDER_LVGL_H
#define RECORDER_LVGL_H

#include "screen_renderer.h"

bool recorder_lvgl_render(const screen_render_model_t *model, int width, int height);
void recorder_lvgl_view(const screen_render_model_t *model, int width, int height);

#endif
