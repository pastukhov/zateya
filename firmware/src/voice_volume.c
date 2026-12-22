#include "voice_volume.h"
#include <stdatomic.h>
#include <string.h>

static atomic_uint volume = VOICE_VOLUME_DEFAULT;

/* Q15 gain at +9.52 dB before limiting. Codec output stays fixed at 100.
 * 25% approximates firmware 46, and 50% reproduces firmware 47 at 100%. */
#define MAX_GAIN_Q15 98058u
#define GAIN_Q15_ONE 32768u
#define LIMIT_KNEE 28672u
#define LIMIT_MAX 32767u

/* Include the absolute magnitude of INT16_MIN and rounding in the bound. */
_Static_assert(MAX_GAIN_Q15 <= (UINT32_MAX - GAIN_Q15_ONE / 2) / 32768u,
               "PCM gain product must fit in uint32_t");
_Static_assert(MAX_GAIN_Q15 - LIMIT_KNEE <= UINT32_MAX / (LIMIT_MAX - LIMIT_KNEE),
               "Limiter product must fit in uint32_t");

void voice_volume_set(uint8_t percent) {
  atomic_store(&volume, percent > 100 ? 100 : percent);
}

uint8_t voice_volume_get(void) {
  return atomic_load(&volume);
}

void voice_volume_apply(const void *source, int16_t *destination,
                        size_t samples, uint8_t percent) {
  if (percent > 100) percent = 100;
  if (!percent) {
    memset(destination, 0, samples * sizeof(int16_t));
    return;
  }
  const uint32_t gain = (MAX_GAIN_Q15 * percent + 50u) / 100u;
  const uint8_t *input = source;
  const uint32_t headroom = LIMIT_MAX - LIMIT_KNEE;
  for (size_t i = 0; i < samples; ++i) {
    int16_t sample;
    memcpy(&sample, input + i * sizeof(sample), sizeof(sample));
    int32_t signed_sample = sample;
    uint32_t magnitude = signed_sample < 0 ? -signed_sample : signed_sample;
    uint32_t scaled = (magnitude * gain + GAIN_Q15_ONE / 2) / GAIN_Q15_ONE;
    if (scaled > LIMIT_KNEE) {
      /* Continuous soft knee, unit slope at the knee, approaching full scale
       * asymptotically. Division occurs only for peaks. */
      uint32_t excess = scaled - LIMIT_KNEE;
      scaled = LIMIT_KNEE + excess * headroom / (excess + headroom);
    }
    destination[i] = signed_sample < 0 ? -(int32_t)scaled : (int32_t)scaled;
  }
}
