#ifndef CAPSULE_RECORDER_H
#define CAPSULE_RECORDER_H

#include <stdbool.h>
#include <stdint.h>

/* Filter accidental taps shorter than 160 ms of mono PCM16 at 16 kHz. */
static inline bool capsule_pcm_long_enough(uint32_t bytes) { return bytes >= 5120U; }

#define CAPSULE_DEBOUNCE_MS 30U
#define CAPSULE_RECORD_MAX_MS 120000U

typedef enum {
  CAPSULE_NONE,
  CAPSULE_START,
  CAPSULE_FINISH,
  CAPSULE_ABORT,
} capsule_action_t;

typedef struct {
  bool raw_pressed;
  bool stable_pressed;
  bool recording;
  bool toggle;
  bool recording_toggle;
  uint32_t changed_at_ms;
  uint32_t started_at_ms;
} capsule_recorder_t;

/* A press already held during power-on is a normal candidate press. */
void capsule_recorder_init(capsule_recorder_t *recorder, bool pressed, uint32_t now_ms);

/* The requested mode applies at the next recording start. */
void capsule_recorder_set_toggle(capsule_recorder_t *recorder, bool toggle);

/* Report hardware/storage failures while recording via failed. A limit or
 * failure consumes the current press until a debounced release. */
capsule_action_t capsule_recorder_tick(capsule_recorder_t *recorder,
                                      bool pressed, bool failed, uint32_t now_ms);

#endif
