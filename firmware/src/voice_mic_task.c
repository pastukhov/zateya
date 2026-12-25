#if defined(ESP_PLATFORM) && defined(VOICE_BOARD_CORES3_LITE)
#include "voice_mic_control.h"
#include "voice_realtime.h"
#include "audio_capture.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include <stdatomic.h>

/* The UI owns codec lifetime. Only this worker reads I2S during voice sessions. */
static StaticTask_t control;
static StackType_t stack[4096 / sizeof(StackType_t)];
static StaticSemaphore_t stopped_control;
static SemaphoreHandle_t stopped;
static TaskHandle_t task;
static bool running;
static atomic_bool stopping, failed;
static atomic_uint frame_samples;
static int16_t pcm[VOICE_REALTIME_SAMPLES];

static void capture(void *arg) {
  (void)arg;
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    voice_mic_reader_t reader = {.samples = atomic_load(&frame_samples)};
    while (!atomic_load(&stopping)) {
      size_t got = audio_capture_read((uint8_t *)pcm + reader.used,
                                      voice_mic_remaining(&reader), 20);
      if (atomic_load(&stopping)) break;
      if (!got) {
        vTaskDelay(1);
        continue;
      }
      if (voice_mic_advance(&reader, got) && !voice_realtime_send(pcm, reader.samples)) {
        voice_realtime_note_error(VOICE_REALTIME_ERR_AUDIO_SEND, 0);
        atomic_store(&failed, true);
        break;
      }
    }
    xSemaphoreGive(stopped);
  }
}

bool voice_mic_start(bool standby) {
  if (running) return false;
  if (!task) {
    stopped = xSemaphoreCreateBinaryStatic(&stopped_control);
    if (!stopped) return false;
    /* Wi-Fi runs on CPU0. Block on DMA on CPU1, below speaker priority. */
    task = xTaskCreateStaticPinnedToCore(capture, "voice_mic", sizeof(stack), NULL,
                                         6, stack, &control, 1);
    if (!task) return false;
  }
  atomic_store(&frame_samples, standby ? VOICE_REALTIME_STANDBY_SAMPLES : VOICE_REALTIME_SAMPLES);
  atomic_store(&failed, false);
  atomic_store(&stopping, false);
  running = true;
  xTaskNotifyGive(task);
  return true;
}

void voice_mic_stop(void) {
  if (!running) return;
  atomic_store(&stopping, true);
  xSemaphoreTake(stopped, portMAX_DELAY);
  running = false;
}

bool voice_mic_failed(void) {
  return atomic_load(&failed);
}
#endif
