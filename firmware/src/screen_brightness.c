#include "screen_brightness.h"
void screen_brightness_restore(screen_brightness_t *state, unsigned level) {
  state->level = level < SCREEN_BRIGHTNESS_LEVEL_COUNT ? level : 0;
}
unsigned screen_brightness_percent(const screen_brightness_t *state) {
  static const unsigned levels[] = {100, 60, 30, 10, 5, 2};
  return levels[state->level % SCREEN_BRIGHTNESS_LEVEL_COUNT];
}
bool screen_brightness_tick(screen_brightness_t *s, bool down, uint32_t now) {
  if (!s->initialized) {
    s->initialized = true;
    s->raw = s->down = down;
    s->changed_ms = now;
    return false; // Releasing a wake-up button is not a brightness click.
  }
  if (s->raw != down) { s->raw = down; s->changed_ms = now; }
  if (s->down == down || (uint32_t)(now - s->changed_ms) < 30) return false;
  s->down = down;
  if (down) {
    s->pressed_ms = s->changed_ms;
    s->armed = true;
  } else {
    bool short_press = s->armed && (uint32_t)(s->changed_ms - s->pressed_ms) < 3000;
    s->armed = false;
    if (short_press) { s->level = (s->level + 1) % SCREEN_BRIGHTNESS_LEVEL_COUNT; return true; }
  }
  return false;
}

bool screen_brightness_parse_level(char value, uint8_t *level) {
  if (!level || value < '0' || (unsigned)(value - '0') >= SCREEN_BRIGHTNESS_LEVEL_COUNT)
    return false;
  *level = (uint8_t)(value - '0');
  return true;
}

uint8_t screen_brightness_core_voltage_code(unsigned level) {
  /* DLDO1 steps by 100 mV. Keep distinct presets within the BSP's 2.5–3.3 V range. */
  static const uint8_t codes[] = {28, 25, 23, 22, 21, 20};
  return codes[level < SCREEN_BRIGHTNESS_LEVEL_COUNT ? level : 0];
}

bool screen_brightness_needs_update(bool powered, bool desired_power,
                                    unsigned applied_level, unsigned desired_level) {
  return powered != desired_power || (desired_power && applied_level != desired_level);
}
