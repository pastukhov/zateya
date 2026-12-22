#ifndef VOICE_POWERED_DIALOG_H
#define VOICE_POWERED_DIALOG_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
  bool powered;
  bool suppressed;
  bool enabled;
  uint32_t retry_at;
} voice_powered_dialog_t;

static inline void voice_powered_dialog_update(voice_powered_dialog_t *policy,
    bool powered, bool touched, bool enabled, uint32_t now) {
  if (powered != policy->powered) {
    policy->powered = powered;
    policy->suppressed = false;
    policy->retry_at = now;
  }
  if (powered && touched) policy->suppressed = true;
  if (enabled && !policy->enabled) {
    policy->suppressed = false;
    policy->retry_at = now;
  }
  policy->enabled = enabled;
}

static inline bool voice_powered_dialog_allowed(const voice_powered_dialog_t *policy,
    bool enabled, uint32_t now) {
  return enabled && policy->powered && !policy->suppressed &&
         (int32_t)(now - policy->retry_at) >= 0;
}

static inline void voice_powered_dialog_finished(voice_powered_dialog_t *policy,
    bool failed, uint32_t now) {
  /* Normal completion allows OTA and background maintenance. Failures back off. */
  policy->retry_at = now + (failed ? 30000U : 3000U);
}

#endif
