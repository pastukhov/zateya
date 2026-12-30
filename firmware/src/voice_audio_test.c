#if defined(ESP_PLATFORM) && defined(VOICE_BOARD_CORES3_LITE)
#include "voice_audio_test.h"
#include "board.h"
#include "voice_realtime.h"
#include "voice_speaker.h"
#include "audio_realtime.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <stdatomic.h>
#include <string.h>

extern const uint8_t reference[] asm("_binary_reference_pcm_start");
extern const uint8_t reference_end[] asm("_binary_reference_pcm_end");

#define FRAME_BYTES (VOICE_REALTIME_SAMPLES * sizeof(int16_t))
#define FRAME_MS 20u
#define DMA_TAIL_MS 80u
#define SENDER_STACK_BYTES 3072u

static int16_t speaker_pcm[VOICE_REALTIME_SAMPLES], sender_pcm[VOICE_REALTIME_SAMPLES];
static audio_test_stats_t stats;
static portMUX_TYPE stats_lock = portMUX_INITIALIZER_UNLOCKED;
static bool audio_open, network_started; /* Main-loop only. */
static atomic_bool network_active, sender_active, sender_cancelled, sent_end;
static TaskHandle_t sender_handle;
static StaticTask_t sender_control;
static StackType_t *sender_stack;
static uint32_t phase_start, initial_disconnects;
static const char *speaker_error;

typedef struct {
  uint32_t last_write;
  uint32_t estimated_tail;
  bool written;
} write_timing_t;

static write_timing_t local_timing, network_timing;

static uint32_t clock_ms(void) {
  return (uint32_t)(esp_timer_get_time() / 1000);
}

audio_test_stats_t audio_test_stats(void) {
  portENTER_CRITICAL(&stats_lock);
  audio_test_stats_t snapshot = stats;
  portEXIT_CRITICAL(&stats_lock);
  return snapshot;
}

static audio_test_phase_t set_phase(audio_test_phase_t phase, const char *result) {
  portENTER_CRITICAL(&stats_lock);
  stats.phase = phase;
  stats.result = result;
  portEXIT_CRITICAL(&stats_lock);
  return phase;
}

static void record_speaker_error(const char *error) {
  portENTER_CRITICAL(&stats_lock);
  if (!speaker_error) speaker_error = error;
  portEXIT_CRITICAL(&stats_lock);
}

/* Estimate silence from the time at which queued PCM would have run out.
 * Completion intervals are reported separately; the DMA estimate is bounded
 * by its 80-ms capacity and excludes time between phases. */
static void record_write(write_timing_t *timing, uint32_t begin, uint32_t end,
                         unsigned *max_gap, unsigned *gap_ms, unsigned *gaps) {
  if (timing->written) {
    uint32_t interval = end - timing->last_write;
    if (interval > *max_gap) *max_gap = interval;
    if ((int32_t)(begin - timing->estimated_tail) > 0) {
      *gap_ms += begin - timing->estimated_tail;
      ++*gaps;
    }
  }
  if (!timing->written || (int32_t)(end - timing->estimated_tail) > 0)
    timing->estimated_tail = end;
  timing->estimated_tail += FRAME_MS;
  if ((int32_t)(timing->estimated_tail - end) > (int32_t)DMA_TAIL_MS)
    timing->estimated_tail = end + DMA_TAIL_MS;
  timing->last_write = end;
  timing->written = true;
}

/* Called only by the high-priority speaker task. */
bool audio_test_speaker_tick(uint32_t now) {
  (void)now;
  portENTER_CRITICAL(&stats_lock);
  bool failed = speaker_error != NULL;
  audio_test_stats_t snapshot = stats;
  portEXIT_CRITICAL(&stats_lock);
  if (failed) return false;
  if (snapshot.phase == AUDIO_TEST_LOCAL) {
    if (snapshot.local >= snapshot.frames) return false;
    memcpy(speaker_pcm, reference + snapshot.local * FRAME_BYTES, FRAME_BYTES);
    uint32_t begin = clock_ms();
    if (audio_realtime_write(speaker_pcm, VOICE_REALTIME_SAMPLES) != ESP_OK) {
      record_speaker_error("local_write");
      return false;
    }
    uint32_t end = clock_ms();
    portENTER_CRITICAL(&stats_lock);
    if (local_timing.written && end - local_timing.last_write > stats.local_max_gap_ms)
      stats.local_gap_frame = stats.local + 1;
    record_write(&local_timing, begin, end, &stats.local_max_gap_ms,
                 &stats.local_gap_ms, &stats.local_gaps);
    ++stats.local;
    portEXIT_CRITICAL(&stats_lock);
    return true;
  }
  if (snapshot.phase != AUDIO_TEST_NETWORK || !atomic_load(&network_active))
    return false;
  if (!voice_realtime_receive(speaker_pcm)) return false;
  if (snapshot.returned >= snapshot.frames) {
    record_speaker_error("extra_frame");
    return false;
  }
  bool mismatch = memcmp(speaker_pcm, reference + snapshot.returned * FRAME_BYTES,
                         FRAME_BYTES) != 0;
  uint32_t begin = clock_ms();
  if (audio_realtime_write(speaker_pcm, VOICE_REALTIME_SAMPLES) != ESP_OK) {
    record_speaker_error("network_write");
    return false;
  }
  uint32_t end = clock_ms();
  voice_realtime_played(voice_realtime_clear_generation());
  portENTER_CRITICAL(&stats_lock);
  if (network_timing.written && end - network_timing.last_write > stats.max_gap_ms)
    stats.dma_gap_frame = stats.returned + 1;
  record_write(&network_timing, begin, end, &stats.max_gap_ms,
               &stats.network_gap_ms, &stats.network_gaps);
  if (mismatch) ++stats.mismatches;
  ++stats.returned;
  portEXIT_CRITICAL(&stats_lock);
  return true;
}

/* The sender runs on its own schedule even while I2S blocks the speaker task.
 * A late wake skips the missed deadline rather than sending a burst. */
static void sender_task(void *arg) {
  (void)arg;
  const TickType_t period = pdMS_TO_TICKS(FRAME_MS);
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    uint32_t last_enqueue = 0;
    TickType_t next = xTaskGetTickCount();
    while (!atomic_load(&sender_cancelled)) {
      audio_test_stats_t snapshot = audio_test_stats();
      voice_realtime_state_t state = voice_realtime_state();
      if (state == VOICE_REALTIME_SPEAKING || state == VOICE_REALTIME_LISTENING) {
        if (snapshot.sent >= snapshot.frames) {
          voice_realtime_test_end();
          atomic_store(&sent_end, true);
          break;
        }
        memcpy(sender_pcm, reference + snapshot.sent * FRAME_BYTES, FRAME_BYTES);
        if (voice_realtime_send(sender_pcm, VOICE_REALTIME_SAMPLES)) {
          uint32_t now = clock_ms();
          portENTER_CRITICAL(&stats_lock);
          if (stats.sent && now - last_enqueue > stats.enqueue_gap_ms) {
            stats.enqueue_gap_ms = now - last_enqueue;
            stats.enqueue_gap_frame = stats.sent + 1;
          }
          last_enqueue = now;
          ++stats.sent;
          portEXIT_CRITICAL(&stats_lock);
        } else {
          portENTER_CRITICAL(&stats_lock);
          ++stats.enqueue_retries;
          portEXIT_CRITICAL(&stats_lock);
        }
      } else if (state != VOICE_REALTIME_CONNECTING) {
        break;
      }
      TickType_t current = xTaskGetTickCount();
      if (current - next >= period) next = current;
      vTaskDelayUntil(&next, period);
    }
    atomic_store(&sender_active, false);
  }
}

static bool start_sender(void) {
  if (!sender_handle) {
    if (!sender_stack)
      sender_stack = heap_caps_malloc(SENDER_STACK_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!sender_stack) return false;
    sender_handle = xTaskCreateStatic(sender_task, "audio_test_tx", SENDER_STACK_BYTES,
                                      NULL, 5, sender_stack, &sender_control);
    if (!sender_handle) return false;
  }
  atomic_store(&sender_cancelled, false);
  atomic_store(&sender_active, true);
  xTaskNotifyGive(sender_handle);
  return true;
}

static void stop_sender(void) {
  atomic_store(&sender_cancelled, true);
  while (atomic_load(&sender_active)) vTaskDelay(1);
}

static audio_test_phase_t finish(const char *result, audio_test_phase_t phase, uint32_t now) {
  stop_sender();
  atomic_store(&network_active, false);
  if (audio_open) voice_speaker_stop();
  board_wifi_stats_t wifi = board_wifi_stats();
  portENTER_CRITICAL(&stats_lock);
  stats.end_rssi = wifi.rssi;
  stats.end_channel = wifi.channel;
  stats.wifi_drops = wifi.disconnects - initial_disconnects;
  if (stats.wifi_drops) stats.wifi_reason = wifi.last_reason;
  portEXIT_CRITICAL(&stats_lock);
  if (network_started) {
    voice_realtime_diagnostics_t diag = voice_realtime_diagnostics();
    portENTER_CRITICAL(&stats_lock);
    stats.rebuffers = diag.rx_rebuffers;
    stats.link_error = voice_realtime_error_name(diag.error);
    portEXIT_CRITICAL(&stats_lock);
    voice_realtime_stop("test_end");
    network_started = false;
  }
  if (audio_open) audio_realtime_stop();
  audio_open = false;
  phase_start = now;
  return set_phase(phase, result);
}

void audio_test_begin(void) {
  board_wifi_stats_t wifi = board_wifi_stats();
  initial_disconnects = wifi.disconnects;
  size_t size = (uintptr_t)reference_end - (uintptr_t)reference;
  portENTER_CRITICAL(&stats_lock);
  stats = (audio_test_stats_t){.frames = size / FRAME_BYTES, .phase = AUDIO_TEST_LOCAL,
                               .start_rssi = wifi.rssi, .start_channel = wifi.channel,
                               .result = "local"};
  speaker_error = NULL;
  local_timing = (write_timing_t){0};
  network_timing = (write_timing_t){0};
  portEXIT_CRITICAL(&stats_lock);
  atomic_store(&sent_end, false);
}

/* Main-loop only. The test owns the same OTA gate and audio path as dialogue.
 * The uplink is always sourced from flash, never from the microphone. */
audio_test_phase_t audio_test_tick(const voice_settings_t *settings, uint32_t now,
                                   bool stop, bool online) {
  audio_test_stats_t snapshot = audio_test_stats();
  if (snapshot.phase == AUDIO_TEST_COMPLETE || snapshot.phase == AUDIO_TEST_ERROR) {
    if (stop || now - phase_start >= 15000)
      return set_phase(AUDIO_TEST_IDLE, snapshot.result);
    return snapshot.phase;
  }
  if (stop) return finish("stopped", AUDIO_TEST_IDLE, now);
  if (!audio_open) {
    if (!snapshot.frames || snapshot.frames > 500 || audio_realtime_start() != ESP_OK)
      return finish("audio_start", AUDIO_TEST_ERROR, now);
    audio_open = true;
    if (!voice_speaker_start(true))
      return finish("speaker_task", AUDIO_TEST_ERROR, now);
    phase_start = now;
  }

  portENTER_CRITICAL(&stats_lock);
  const char *error = speaker_error;
  uint32_t last_local = local_timing.last_write;
  uint32_t last_network = network_timing.last_write;
  snapshot = stats;
  portEXIT_CRITICAL(&stats_lock);
  if (error || voice_speaker_failed())
    return finish(error ? error : "speaker_task", AUDIO_TEST_ERROR, now);

  if (snapshot.phase == AUDIO_TEST_LOCAL) {
    if (snapshot.local == snapshot.frames && (int32_t)(now - last_local) >= 850) {
      phase_start = now;
      return set_phase(AUDIO_TEST_NETWORK, "connecting");
    }
    return snapshot.phase;
  }
  if (now - phase_start >= 32000) return finish("timeout", AUDIO_TEST_ERROR, now);
  if (!network_started) {
    portENTER_CRITICAL(&stats_lock);
    stats.wait_ms = now - phase_start;
    portEXIT_CRITICAL(&stats_lock);
    if (!online) {
      bool has_ip = board_ip_ready();
      if (now - phase_start >= 20000)
        return finish(has_ip ? "tls_timeout" : "wifi_timeout", AUDIO_TEST_ERROR, now);
      return set_phase(AUDIO_TEST_NETWORK, has_ip ? "wait_tls" : "wait_wifi");
    }
    if (voice_realtime_running()) return snapshot.phase;
    if (!voice_realtime_test_start(settings)) {
      const char *error = voice_realtime_error_name(voice_realtime_diagnostics().error);
      portENTER_CRITICAL(&stats_lock);
      stats.link_error = error;
      portEXIT_CRITICAL(&stats_lock);
      return finish("unavailable", AUDIO_TEST_ERROR, now);
    }
    phase_start = now;
    portENTER_CRITICAL(&stats_lock);
    stats.link_started = true;
    stats.result = "connecting";
    portEXIT_CRITICAL(&stats_lock);
    network_started = true;
    atomic_store(&network_active, true);
    if (!start_sender()) return finish("sender_task", AUDIO_TEST_ERROR, now);
    return snapshot.phase;
  }
  voice_realtime_state_t state = voice_realtime_state();
  if (state == VOICE_REALTIME_CONNECTING) return snapshot.phase;
  if (state != VOICE_REALTIME_SPEAKING && state != VOICE_REALTIME_LISTENING)
    return finish("connection", AUDIO_TEST_ERROR, now);
  if (atomic_load(&sent_end) && state == VOICE_REALTIME_LISTENING &&
      snapshot.returned == snapshot.frames && (int32_t)(now - last_network) >= 200) {
    if (snapshot.mismatches) return finish("mismatch", AUDIO_TEST_ERROR, now);
    return finish("identical", AUDIO_TEST_COMPLETE, now);
  }
  return set_phase(AUDIO_TEST_NETWORK, "websocket");
}
#endif
