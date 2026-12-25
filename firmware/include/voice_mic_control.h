#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
  VOICE_MIC_NORMAL,
  VOICE_MIC_OVERLAP_SILENT,
  VOICE_MIC_OVERLAP_SIGNAL
} voice_mic_frame_t;

/* Capture is always full duplex. The speaker flag only classifies diagnostics. */
voice_mic_frame_t voice_mic_copy(int16_t *dest, const int16_t *pcm, size_t samples,
                                 bool speaking);

typedef struct {
  size_t samples, used;
} voice_mic_reader_t;

static inline size_t voice_mic_remaining(const voice_mic_reader_t *reader) {
  return reader->samples * sizeof(int16_t) - reader->used;
}

/* The input driver is given exactly the remaining byte count. */
static inline bool voice_mic_advance(voice_mic_reader_t *reader, size_t got) {
  reader->used += got;
  if (voice_mic_remaining(reader)) return false;
  reader->used = 0;
  return true;
}

typedef struct {
  uint32_t previous_ms, samples, max_gap_ms, late;
} voice_mic_timing_t;

static inline void voice_mic_mark(voice_mic_timing_t *timing, uint32_t now, uint32_t samples) {
  /* A wake handshake separates 16 kHz standby from 24 kHz dialogue. */
  if (timing->samples == samples) {
    uint32_t gap = now - timing->previous_ms;
    if (gap > timing->max_gap_ms) timing->max_gap_ms = gap;
    if (gap > 40) timing->late++;
  }
  timing->previous_ms = now;
  timing->samples = samples;
}

bool voice_mic_start(bool standby);
void voice_mic_stop(void);
bool voice_mic_failed(void);
