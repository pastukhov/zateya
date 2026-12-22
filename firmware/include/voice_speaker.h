#ifndef VOICE_SPEAKER_H
#define VOICE_SPEAKER_H

#include <stdbool.h>

/* Main task owns the I2S lifecycle. Start after opening the codecs,
 * stop synchronously before closing them. */
bool voice_speaker_start(bool test);
void voice_speaker_stop(void);
bool voice_speaker_failed(void);

#endif
