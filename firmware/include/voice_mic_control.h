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
