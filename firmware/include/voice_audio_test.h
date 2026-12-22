#pragma once
#include "voice_settings.h"

typedef enum {
  AUDIO_TEST_IDLE = 0, AUDIO_TEST_LOCAL = 7, AUDIO_TEST_NETWORK,
  AUDIO_TEST_COMPLETE, AUDIO_TEST_ERROR
} audio_test_phase_t;

typedef struct {
  unsigned phase, frames, local, sent, returned, mismatches, rebuffers, max_gap_ms;
  const char *result;
} audio_test_stats_t;

audio_test_stats_t audio_test_stats(void);
void audio_test_begin(void);
audio_test_phase_t audio_test_tick(const voice_settings_t *settings, uint32_t now,
                                   bool stop, bool online);
