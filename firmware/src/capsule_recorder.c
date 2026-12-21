#include "capsule_recorder.h"

void capsule_recorder_init(capsule_recorder_t *recorder, bool pressed, uint32_t now_ms) {
  *recorder = (capsule_recorder_t){
      .raw_pressed = pressed,
      .changed_at_ms = now_ms,
  };
}

void capsule_recorder_set_toggle(capsule_recorder_t *recorder, bool toggle) {
  recorder->toggle = toggle;
}

capsule_action_t capsule_recorder_tick(capsule_recorder_t *recorder,
                                      bool pressed, bool failed, uint32_t now_ms) {
  if (pressed != recorder->raw_pressed) {
    recorder->raw_pressed = pressed;
    recorder->changed_at_ms = now_ms;
  }
  bool changed = recorder->raw_pressed != recorder->stable_pressed &&
                 now_ms - recorder->changed_at_ms >= CAPSULE_DEBOUNCE_MS;
  if (changed) recorder->stable_pressed = recorder->raw_pressed;

  if (recorder->recording) {
    if (failed) {
      recorder->recording = false;
      return CAPSULE_ABORT;
    }
    bool finish = recorder->recording_toggle
        ? changed && recorder->stable_pressed
        : !recorder->stable_pressed;
    if (finish ||
        now_ms - recorder->started_at_ms >= CAPSULE_RECORD_MAX_MS) {
      recorder->recording = false;
      return CAPSULE_FINISH;
    }
  } else if (changed && recorder->stable_pressed) {
    recorder->recording = true;
    recorder->recording_toggle = recorder->toggle;
    recorder->started_at_ms = now_ms;
    return CAPSULE_START;
  }
  return CAPSULE_NONE;
}
