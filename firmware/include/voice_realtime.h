#pragma once
#include "voice_settings.h"

#define VOICE_REALTIME_SAMPLES 480

typedef enum {
  VOICE_REALTIME_IDLE,
  VOICE_REALTIME_CONNECTING,
  VOICE_REALTIME_LISTENING,
  VOICE_REALTIME_SPEAKING,
  VOICE_REALTIME_ERROR,
  VOICE_REALTIME_DONE
} voice_realtime_state_t;

bool voice_realtime_start(const voice_settings_t *settings);
void voice_realtime_stop(void);
voice_realtime_state_t voice_realtime_state(void);
/* Nonblocking 20 ms frames, PCM16 mono at 24 kHz. */
bool voice_realtime_send(const int16_t *pcm);
bool voice_realtime_receive(int16_t *pcm);
uint32_t voice_realtime_clear_generation(void);
void voice_realtime_played(uint32_t generation);
