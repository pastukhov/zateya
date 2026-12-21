#ifndef CAPSULE_RECORDER_H
#define CAPSULE_RECORDER_H

#include <stdbool.h>
#include <stdint.h>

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
  uint32_t changed_at_ms;
  uint32_t started_at_ms;
} capsule_recorder_t;

/* A press already held during power-on is a normal candidate press. */
void capsule_recorder_init(capsule_recorder_t *recorder, bool pressed, uint32_t now_ms);

/* Report hardware/storage failures while recording via failed. A limit or
 * failure consumes the current press until a debounced release. */
capsule_action_t capsule_recorder_tick(capsule_recorder_t *recorder,
                                      bool pressed, bool failed, uint32_t now_ms);

#endif
