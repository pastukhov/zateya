#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

#define VOICE_MIC_TAIL_MS 300u

/* Standby stays live. Duplex is muted while the speaker has work or while
 * previously submitted speaker PCM can still be audible. */
bool voice_mic_control_muted(bool duplex, bool speaking, unsigned queued,
                             bool has_dma_write, uint32_t last_dma_ms, uint32_t now_ms);

/* Preserve frame duration while discarding its captured audio. */
bool voice_mic_control_frame(int16_t *pcm, size_t samples, bool duplex,
                             bool captured_muted, bool muted_now);
