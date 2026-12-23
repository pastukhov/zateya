#include "voice_mic_control.h"
#include <string.h>

voice_mic_frame_t voice_mic_copy(int16_t *dest, const int16_t *pcm, size_t samples,
                                 bool speaking) {
  memcpy(dest, pcm, samples * sizeof(*pcm));
  if (!speaking) return VOICE_MIC_NORMAL;
  for (size_t i = 0; i < samples; ++i)
    if (pcm[i] != 0) return VOICE_MIC_OVERLAP_SIGNAL;
  return VOICE_MIC_OVERLAP_SILENT;
}
