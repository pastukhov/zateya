#include "capsule_light.h"

capsule_light_rgb_t capsule_light_color(capsule_light_event_t event, uint32_t elapsed_ms) {
  switch (event) {
    case CAPSULE_LIGHT_RECORDING:
      return (capsule_light_rgb_t){32, 0, 0};
    case CAPSULE_LIGHT_SENDING: {
      uint32_t phase = elapsed_ms % 1000;
      uint32_t rise = phase <= 500 ? phase : 1000 - phase;
      uint8_t brightness = 4 + rise * 28 / 500;
      return (capsule_light_rgb_t){brightness, brightness, 0};
    }
    case CAPSULE_LIGHT_CONFIRMED:
      if (elapsed_ms < 1000) return (capsule_light_rgb_t){0, 32, 0};
      break;
    case CAPSULE_LIGHT_OFFLINE:
      if (elapsed_ms < 800 && elapsed_ms % 400 < 200)
        return (capsule_light_rgb_t){32, 10, 0};
      break;
    case CAPSULE_LIGHT_ERROR:
      if (elapsed_ms < 1200 && elapsed_ms % 400 < 200)
        return (capsule_light_rgb_t){32, 0, 0};
      break;
    case CAPSULE_LIGHT_IDLE:
      break;
  }
  return (capsule_light_rgb_t){0, 0, 0};
}
