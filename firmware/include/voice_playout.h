#pragma once
#include <stdbool.h>
#include <stdint.h>

#define VOICE_PLAYOUT_PREFILL_FRAMES 16u
#define VOICE_PLAYOUT_MAX_PREFILL_FRAMES 28u
#define VOICE_PLAYOUT_DMA_PRIME_FRAMES 4u
#define VOICE_PLAYOUT_PREFILL_TIMEOUT_MS 600u
#define VOICE_PLAYOUT_FRAME_MS 20u
#define VOICE_PLAYOUT_DMA_TAIL_MS (VOICE_PLAYOUT_DMA_PRIME_FRAMES * VOICE_PLAYOUT_FRAME_MS)
#define VOICE_PLAYOUT_CLEAN_FRAMES 100u

typedef struct {
  bool playing;
  bool waiting;
  bool empty;
  bool rebuffered;
  unsigned prefill_frames;
  unsigned frames_played;
  uint32_t generation;
  uint32_t wait_started_ms;
  uint32_t empty_started_ms;
} voice_playout_t;

typedef enum {
  VOICE_PLAYOUT_WAIT,
  VOICE_PLAYOUT_FRAME,
  VOICE_PLAYOUT_REBUFFER
} voice_playout_result_t;

/* Consumer-side prefill policy. FRAME must be followed by a blocking DMA
 * write; the hardware, rather than a software timer, paces consumption. */
voice_playout_result_t voice_playout_step(voice_playout_t *playout,
                                         uint32_t generation, unsigned queued,
                                         bool speaking, uint32_t now_ms);
