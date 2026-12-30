#include "voice_playout.h"

voice_playout_result_t voice_playout_step(voice_playout_t *playout,
                                         uint32_t generation, unsigned queued,
                                         bool speaking, uint32_t now_ms) {
  if (playout->generation != generation) {
    unsigned prefill = playout->prefill_frames;
    *playout = (voice_playout_t){ .generation = generation, .prefill_frames = prefill };
  }
  if (!playout->prefill_frames)
    playout->prefill_frames = VOICE_PLAYOUT_PREFILL_FRAMES;

  if (!queued && !speaking) {
    if (!playout->rebuffered && playout->frames_played >= VOICE_PLAYOUT_CLEAN_FRAMES &&
        playout->prefill_frames > VOICE_PLAYOUT_PREFILL_FRAMES)
      playout->prefill_frames -= VOICE_PLAYOUT_DMA_PRIME_FRAMES;
    playout->playing = false;
    playout->waiting = false;
    playout->empty = false;
    playout->rebuffered = false;
    playout->frames_played = 0;
    return VOICE_PLAYOUT_WAIT;
  }

  if (playout->playing) {
    if (queued) {
      playout->empty = false;
      ++playout->frames_played;
      return VOICE_PLAYOUT_FRAME;
    }
    /* An empty software queue can still have four frames in DMA.
     * Wait for that tail or the listening marker before rebuffering. */
    if (!playout->empty) {
      playout->empty = true;
      playout->empty_started_ms = now_ms;
    }
    if (now_ms - playout->empty_started_ms < VOICE_PLAYOUT_DMA_TAIL_MS)
      return VOICE_PLAYOUT_WAIT;
    // Recover faster than we decay after a clean answer.
    playout->prefill_frames += 2 * VOICE_PLAYOUT_DMA_PRIME_FRAMES;
    if (playout->prefill_frames > VOICE_PLAYOUT_MAX_PREFILL_FRAMES)
      playout->prefill_frames = VOICE_PLAYOUT_MAX_PREFILL_FRAMES;
    playout->playing = false;
    playout->waiting = false;
    playout->empty = false;
    playout->rebuffered = true;
    return VOICE_PLAYOUT_REBUFFER;
  }

  if (!queued) {
    playout->waiting = false;
    return VOICE_PLAYOUT_WAIT;
  }
  if (!playout->waiting) {
    playout->waiting = true;
    playout->wait_started_ms = now_ms;
  }
  unsigned timeout = playout->prefill_frames * VOICE_PLAYOUT_FRAME_MS;
  if (timeout < VOICE_PLAYOUT_PREFILL_TIMEOUT_MS) timeout = VOICE_PLAYOUT_PREFILL_TIMEOUT_MS;
  if (speaking && queued < playout->prefill_frames &&
      now_ms - playout->wait_started_ms < timeout)
    return VOICE_PLAYOUT_WAIT;

  playout->playing = true;
  playout->waiting = false;
  ++playout->frames_played;
  return VOICE_PLAYOUT_FRAME;
}
