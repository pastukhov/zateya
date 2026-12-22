#pragma once
#include <stddef.h>
#include <stdint.h>

#define VOICE_VOLUME_DEFAULT 100u

/* Runtime volume is shared between the UI and the speaker task. */
void voice_volume_set(uint8_t percent);
uint8_t voice_volume_get(void);

/* PCM16, aligned destination, potentially unaligned source.
 * The caller owns a separate output buffer. */
void voice_volume_apply(const void *source, int16_t *destination,
                        size_t samples, uint8_t percent);
