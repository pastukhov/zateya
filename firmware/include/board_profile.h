#ifndef ZATEYA_BOARD_PROFILE_H
#define ZATEYA_BOARD_PROFILE_H

#include <stdbool.h>
#include <stdint.h>
#include "screen_orientation.h"
#include "screen_partial_rotation.h"

#ifdef VOICE_BOARD_CORES3_LITE
#define BOARD_NAME "cores3-lite"
#define BOARD_MODEL "CoreS3 Lite"
#define BOARD_TOUCH_INPUT 1
bool board_power_key_short_press(void);
bool board_touch_read(unsigned *points, int *x, int *y);
#define SCREEN_W 320
#else
#define BOARD_NAME "sticks3"
#define BOARD_MODEL "StickS3"
#define BOARD_TOUCH_INPUT 0
#define SCREEN_W 135
#endif
#define SCREEN_H 240

bool board_panel_init(void);
bool board_panel_is_ready(void);
screen_rotation_t board_panel_rotation(void);
bool board_panel_is_lit(void);
void board_panel_flush(screen_partial_rect_t area, uint16_t *pixels, screen_rotation_t rotation);
void board_panel_request_brightness(uint8_t level);
bool board_setup_pressed(void);
int board_battery_percent(void);
bool board_battery_charging(void);
void board_power_idle_tick(bool busy, bool user_active, uint32_t now_ms, uint32_t timeout_ms);
void board_prepare_deep_sleep(void);
void board_stop_wifi_for_sleep(void);

#endif
