#if defined(ESP_PLATFORM) && defined(VOICE_BOARD_CORES3_LITE)
#include "voice_speaker.h"

#include "audio_realtime.h"
#include "voice_audio_test.h"
#include "voice_realtime.h"

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include <stdatomic.h>

#define SPEAKER_STACK_BYTES 4096
#define SPEAKER_PRIORITY 7

/* The task persists between sessions; its static stack cannot be reused
 * while a previous task is still being deleted. All lifecycle operations
 * are performed by the main task. */
static StaticTask_t task_control;
static StackType_t task_stack[SPEAKER_STACK_BYTES / sizeof(StackType_t)];
static StaticSemaphore_t stopped_control;
static SemaphoreHandle_t stopped;
static TaskHandle_t task;
static bool running;
static atomic_bool test_mode, stop_requested, failed;

static bool dialogue_tick(uint32_t *generation) {
  const uint32_t current = voice_realtime_clear_generation();
  if (current != *generation) {
    *generation = current;
    audio_realtime_clear();
  }

  int16_t pcm[VOICE_REALTIME_SAMPLES];
  if (!voice_realtime_receive(pcm)) return false;
  if (atomic_load(&stop_requested) ||
      *generation != voice_realtime_clear_generation()) return false;
  esp_err_t written = audio_realtime_write(pcm, VOICE_REALTIME_SAMPLES);
  if (written != ESP_OK) {
    voice_realtime_note_error(VOICE_REALTIME_ERR_AUDIO_WRITE, written);
    atomic_store(&failed, true);
    return false;
  }
  /* A clear can arrive while the DMA write is blocked. The next iteration
   * flushes that generation; transport rejects stale accounting. */
  voice_realtime_played(*generation);
  return true;
}

static void speaker_task(void *arg) {
  (void)arg;
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    const bool test = atomic_load(&test_mode);
    uint32_t generation = voice_realtime_clear_generation();
    while (!atomic_load(&stop_requested) && !atomic_load(&failed)) {
      bool progress = test ?
          audio_test_speaker_tick((uint32_t)(esp_timer_get_time() / 1000)) :
          dialogue_tick(&generation);
      if (!progress) vTaskDelay(1);
    }
    /* No further DMA or test state access until the next start. */
    xSemaphoreGive(stopped);
  }
}

bool voice_speaker_start(bool test) {
  if (running) return false;
  if (!task) {
    stopped = xSemaphoreCreateBinaryStatic(&stopped_control);
    if (!stopped) return false;
    task = xTaskCreateStatic(speaker_task, "voice_speaker", sizeof(task_stack),
                            NULL, SPEAKER_PRIORITY, task_stack, &task_control);
    if (!task) return false;
  }
  atomic_store(&failed, false);
  atomic_store(&stop_requested, false);
  atomic_store(&test_mode, test);
  running = true;
  xTaskNotifyGive(task);
  return true;
}

void voice_speaker_stop(void) {
  if (!running) return;
  atomic_store(&stop_requested, true);
  /* A blocking DMA write must be allowed to finish before I2S changes.
   * The write has a bounded timeout; the worker acknowledges after it exits. */
  xSemaphoreTake(stopped, portMAX_DELAY);
  running = false;
}

bool voice_speaker_failed(void) {
  return atomic_load(&failed);
}
#endif
