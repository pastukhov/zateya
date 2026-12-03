#ifndef SCREEN_BRIGHTNESS_H
#define SCREEN_BRIGHTNESS_H
#include <stdbool.h>
#include <stdint.h>
#define SCREEN_BRIGHTNESS_LEVEL_COUNT 6U
typedef struct {
  bool initialized, raw, down, armed;
  uint32_t changed_ms, pressed_ms;
  unsigned level;
} screen_brightness_t;
void screen_brightness_restore(screen_brightness_t *state, unsigned level);
bool screen_brightness_tick(screen_brightness_t *state, bool down, uint32_t now_ms);
unsigned screen_brightness_percent(const screen_brightness_t *state);
bool screen_brightness_parse_level(char value, uint8_t *level);
uint8_t screen_brightness_core_voltage_code(unsigned level);
bool screen_brightness_needs_update(bool powered, bool desired_power,
                                    unsigned applied_level, unsigned desired_level);
#endif
