#include "screen_partial_rotation.h"

screen_partial_rect_t screen_partial_panel_rect(screen_partial_rect_t a,
                                                screen_rotation_t rotation) {
  const int width = screen_orientation_width(SCREEN_ROTATION_0);
  const int height = screen_orientation_height(SCREEN_ROTATION_0);
  switch (rotation) {
    case SCREEN_ROTATION_90:
      return (screen_partial_rect_t){width - 1 - a.y2, a.x1, width - 1 - a.y1, a.x2};
    case SCREEN_ROTATION_180:
      return (screen_partial_rect_t){width - 1 - a.x2, height - 1 - a.y2,
                                     width - 1 - a.x1, height - 1 - a.y1};
    case SCREEN_ROTATION_270:
      return (screen_partial_rect_t){a.y1, height - 1 - a.x2, a.y2, height - 1 - a.x1};
    default:
      return a;
  }
}

void screen_partial_panel_row(uint8_t *row, const uint16_t *pixels,
                              int logical_width, int logical_height,
                              int panel_row, screen_rotation_t rotation) {
  int start = panel_row * logical_width;
  int step = 1;
  int count = logical_width;
  switch (rotation) {
    case SCREEN_ROTATION_90:
      start = (logical_height - 1) * logical_width + panel_row;
      step = -logical_width;
      count = logical_height;
      break;
    case SCREEN_ROTATION_180:
      start = (logical_height - panel_row) * logical_width - 1;
      step = -1;
      break;
    case SCREEN_ROTATION_270:
      start = logical_width - 1 - panel_row;
      step = logical_width;
      count = logical_height;
      break;
    default:
      break;
  }
  for (int x = 0, index = start; x < count; ++x, index += step) {
    const uint16_t pixel = pixels[index];
    row[2 * x] = pixel >> 8;
    row[2 * x + 1] = pixel;
  }
}
