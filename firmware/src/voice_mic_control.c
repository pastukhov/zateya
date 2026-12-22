#include "voice_mic_control.h"
#include <string.h>

bool voice_mic_control_muted(bool duplex, bool speaking, unsigned queued,
                             bool has_dma_write, uint32_t last_dma_ms, uint32_t now_ms) {
  return duplex && (speaking || queued ||
      (has_dma_write && (uint32_t)(now_ms - last_dma_ms) < VOICE_MIC_TAIL_MS));
}

bool voice_mic_control_frame(int16_t *pcm, size_t samples, bool duplex,
                             bool captured_muted, bool muted_now) {
  if (!duplex || (!captured_muted && !muted_now)) return false;
  memset(pcm, 0, samples * sizeof(*pcm));
  return true;
}
