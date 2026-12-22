#include "voice_playout.h"

voice_playout_result_t voice_playout_step(voice_playout_t *playout,
                                         uint32_t generation, unsigned queued,
                                         bool speaking, uint32_t now_ms) {
  if (playout->generation != generation) {
    *playout = (voice_playout_t){ .generation = generation };
  }

  if (playout->playing) {
    if (playout->prime_remaining && queued) {
      --playout->prime_remaining;
      if (!playout->prime_remaining)
        playout->next_frame_ms = now_ms + VOICE_PLAYOUT_FRAME_MS;
      return VOICE_PLAYOUT_FRAME;
    }
    playout->prime_remaining = 0;
    if ((int32_t)(now_ms - playout->next_frame_ms) < 0)
      return VOICE_PLAYOUT_WAIT;
    if (queued) {
      playout->next_frame_ms += VOICE_PLAYOUT_FRAME_MS;
      /* A delayed display/audio tick can catch up but must not drain the
       * entire software buffer in an unbounded burst. */
      if ((int32_t)(now_ms - playout->next_frame_ms) >= (int32_t)VOICE_PLAYOUT_FRAME_MS)
        playout->next_frame_ms = now_ms;
      return VOICE_PLAYOUT_FRAME;
    }
    playout->playing = false;
    playout->waiting = false;
    return speaking ? VOICE_PLAYOUT_REBUFFER : VOICE_PLAYOUT_WAIT;
  }

  if (!queued) {
    playout->waiting = false;
    return VOICE_PLAYOUT_WAIT;
  }
  if (!playout->waiting) {
    playout->waiting = true;
    playout->wait_started_ms = now_ms;
  }
  if (speaking && queued < VOICE_PLAYOUT_PREFILL_FRAMES &&
      now_ms - playout->wait_started_ms < VOICE_PLAYOUT_PREFILL_TIMEOUT_MS)
    return VOICE_PLAYOUT_WAIT;

  playout->playing = true;
  playout->waiting = false;
  unsigned prime = queued < VOICE_PLAYOUT_DMA_PRIME_FRAMES
                     ? queued : VOICE_PLAYOUT_DMA_PRIME_FRAMES;
  playout->prime_remaining = prime - 1;
  playout->next_frame_ms = now_ms + VOICE_PLAYOUT_FRAME_MS;
  return VOICE_PLAYOUT_FRAME;
}
