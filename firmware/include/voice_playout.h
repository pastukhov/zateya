#pragma once
#include <stdbool.h>
#include <stdint.h>

#define VOICE_PLAYOUT_PREFILL_FRAMES 6u
#define VOICE_PLAYOUT_DMA_PRIME_FRAMES 3u
#define VOICE_PLAYOUT_PREFILL_TIMEOUT_MS 200u
#define VOICE_PLAYOUT_FRAME_MS 20u

typedef struct {
  bool playing;
  bool waiting;
  unsigned prime_remaining;
  uint32_t generation;
  uint32_t wait_started_ms;
  uint32_t next_frame_ms;
} voice_playout_t;

typedef enum {
  VOICE_PLAYOUT_WAIT,
  VOICE_PLAYOUT_FRAME,
  VOICE_PLAYOUT_REBUFFER
} voice_playout_result_t;

/* Consumer-side pacing and prefill policy. Calls are nonblocking. */
voice_playout_result_t voice_playout_step(voice_playout_t *playout,
                                         uint32_t generation, unsigned queued,
                                         bool speaking, uint32_t now_ms);
