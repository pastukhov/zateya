#ifndef VOICE_POWERED_DIALOG_H
#define VOICE_POWERED_DIALOG_H

#include <stdbool.h>
#include <stdint.h>
#include "voice_stream_policy.h"

typedef struct {
  bool powered;
  bool suppressed;
  bool enabled;
  uint32_t retry_at;
  bool losing_usb;
  uint32_t lost_at, usb_glitches;
} voice_powered_dialog_t;

/* The PMIC is polled once a second. Only an ongoing automatic session
 * can bridge a single missing VBUS sample. Never start on battery. */
static inline bool voice_dialog_power(voice_powered_dialog_t *p, bool usb,
                                      bool automatic_active, uint32_t now) {
  if (usb || !automatic_active) {
    if (usb && p->losing_usb && automatic_active) ++p->usb_glitches;
    p->losing_usb = false;
    return usb;
  }
  if (!p->losing_usb) {
    p->lost_at = now;
    p->losing_usb = true;
  }
  return (uint32_t)(now - p->lost_at) < 1500U;
}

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
    bool failed, uint32_t sent, uint32_t now) {
  /* Leave a full one-second OTA poll window. Back off after early failures. */
  policy->retry_at = now + (failed && !voice_stream_established(sent) ? 30000U : 1100U);
}

#endif
