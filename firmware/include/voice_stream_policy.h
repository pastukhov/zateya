#pragma once
#include <stdbool.h>
#include <stdint.h>

/* Ten seconds of 20 ms frames distinguish a working link from a startup loop. */
static inline bool voice_stream_established(uint32_t sent) {
  return sent >= 500U;
}

static inline uint32_t voice_ws_stall_ms(bool standby, uint32_t sent) {
  return standby && voice_stream_established(sent) ? 2200U : 4000U;
}
