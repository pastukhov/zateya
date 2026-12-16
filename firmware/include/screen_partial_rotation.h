#ifndef SCREEN_PARTIAL_ROTATION_H
#define SCREEN_PARTIAL_ROTATION_H

#include <stdint.h>
#include "screen_orientation.h"

typedef struct {
  int x1, y1, x2, y2;
} screen_partial_rect_t;

/* Both rectangles have inclusive endpoints. The output uses panel axes at
 * rotation zero, before applying controller GRAM offsets. */
screen_partial_rect_t screen_partial_panel_rect(screen_partial_rect_t logical,
                                                screen_rotation_t rotation);

/* Copy one row at a zero-based offset within the physical rectangle.
 * Input rows are packed in logical order and output bytes are MSB first. */
void screen_partial_panel_row(uint8_t *row, const uint16_t *pixels,
                              int logical_width, int logical_height,
                              int panel_row, screen_rotation_t rotation);

#endif
