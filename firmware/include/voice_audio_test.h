#pragma once
#include "voice_settings.h"

typedef enum {
  AUDIO_TEST_IDLE = 0, AUDIO_TEST_LOCAL = 7, AUDIO_TEST_NETWORK,
  AUDIO_TEST_COMPLETE, AUDIO_TEST_ERROR
} audio_test_phase_t;

typedef struct {
  unsigned phase, frames, local, sent, returned, mismatches, rebuffers, max_gap_ms;
  unsigned local_max_gap_ms, local_gap_ms, network_gap_ms, local_gaps, network_gaps;
  unsigned enqueue_gap_ms, enqueue_gap_frame, local_gap_frame, dma_gap_frame;
  unsigned enqueue_retries, wait_ms, wifi_drops, wifi_reason;
  int start_rssi, end_rssi;
  unsigned start_channel, end_channel;
  const char *result, *link_error;
  bool link_started;
} audio_test_stats_t;

audio_test_stats_t audio_test_stats(void);
void audio_test_begin(void);
bool audio_test_speaker_tick(uint32_t now);
audio_test_phase_t audio_test_tick(const voice_settings_t *settings, uint32_t now,
                                   bool stop, bool online);
