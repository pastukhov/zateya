#ifndef CAPSULE_LIGHT_H
#define CAPSULE_LIGHT_H

#include <stdint.h>

typedef enum {
  CAPSULE_LIGHT_IDLE,
  CAPSULE_LIGHT_RECORDING,
  CAPSULE_LIGHT_SENDING,
  CAPSULE_LIGHT_CONFIRMED,
  CAPSULE_LIGHT_OFFLINE,
  CAPSULE_LIGHT_ERROR,
} capsule_light_event_t;

typedef struct {
  uint8_t r, g, b;
} capsule_light_rgb_t;

/* elapsed_ms since the current event began; terminal events return to black. */
capsule_light_rgb_t capsule_light_color(capsule_light_event_t event, uint32_t elapsed_ms);

#endif
