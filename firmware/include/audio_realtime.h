#ifndef AUDIO_REALTIME_H
#define AUDIO_REALTIME_H
#include "audio_capture.h"
esp_err_t audio_realtime_start(void);
void audio_realtime_stop(void);
esp_err_t audio_realtime_write(const int16_t *pcm, size_t count);
void audio_realtime_clear(void);
#endif
