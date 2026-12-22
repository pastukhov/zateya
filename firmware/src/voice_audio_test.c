#if defined(ESP_PLATFORM) && defined(VOICE_BOARD_CORES3_LITE)
#include "voice_audio_test.h"
#include "voice_realtime.h"
#include "audio_realtime.h"
#include "freertos/FreeRTOS.h"
#include <string.h>

extern const uint8_t reference[] asm("_binary_reference_pcm_start");
extern const uint8_t reference_end[] asm("_binary_reference_pcm_end");

#define FRAME_BYTES (VOICE_REALTIME_SAMPLES * sizeof(int16_t))
static int16_t pcm[VOICE_REALTIME_SAMPLES];
static audio_test_stats_t stats, published;
static portMUX_TYPE stats_lock = portMUX_INITIALIZER_UNLOCKED;
static bool audio_open, network_started, sent_end;
static uint32_t phase_start, next_send, drain_at, previous_write;

static audio_test_phase_t publish(void) {
  portENTER_CRITICAL(&stats_lock);
  published = stats;
  portEXIT_CRITICAL(&stats_lock);
  return stats.phase;
}

audio_test_stats_t audio_test_stats(void) {
  portENTER_CRITICAL(&stats_lock);
  audio_test_stats_t snapshot = published;
  portEXIT_CRITICAL(&stats_lock);
  return snapshot;
}

static audio_test_phase_t finish(const char *result, audio_test_phase_t phase, uint32_t now) {
  if (network_started) {
    stats.rebuffers = voice_realtime_diagnostics().rx_rebuffers;
    voice_realtime_stop();
    network_started = false;
  }
  if (audio_open) audio_realtime_stop();
  audio_open = false;
  stats.phase = phase;
  stats.result = result;
  phase_start = now;
  return publish();
}

void audio_test_begin(void) {
  size_t size = (uintptr_t)reference_end - (uintptr_t)reference;
  stats = (audio_test_stats_t){.frames = size / FRAME_BYTES, .phase = AUDIO_TEST_LOCAL,
                               .result = "local"};
  sent_end = false;
  previous_write = drain_at = 0;
  publish();
}

/* Main-loop only. The test owns the same OTA gate and audio path as dialogue.
 * The uplink is always sourced from flash, never from the microphone. */
audio_test_phase_t audio_test_tick(const voice_settings_t *settings, uint32_t now,
                                   bool stop, bool online) {
  if (stats.phase == AUDIO_TEST_COMPLETE || stats.phase == AUDIO_TEST_ERROR) {
    if (stop || now - phase_start >= 15000) stats.phase = AUDIO_TEST_IDLE;
    return publish();
  }
  if (stop) return finish("stopped", AUDIO_TEST_IDLE, now);
  if (!audio_open) {
    if (!stats.frames || stats.frames > 500 || audio_realtime_start() != ESP_OK)
      return finish("audio_start", AUDIO_TEST_ERROR, now);
    audio_open = true;
    phase_start = now;
  }
  if (stats.phase == AUDIO_TEST_LOCAL) {
    if (stats.local < stats.frames) {
      memcpy(pcm, reference + stats.local * FRAME_BYTES, FRAME_BYTES);
      if (audio_realtime_write(pcm, VOICE_REALTIME_SAMPLES) != ESP_OK)
        return finish("local_write", AUDIO_TEST_ERROR, now);
      if (++stats.local == stats.frames) drain_at = now;
    } else if (now - drain_at >= 850) {
      stats.phase = AUDIO_TEST_NETWORK;
      stats.result = "connecting";
      phase_start = now;
    }
    return publish();
  }
  if (now - phase_start >= 32000) return finish("timeout", AUDIO_TEST_ERROR, now);
  if (!network_started) {
    if (voice_realtime_running()) return publish();
    if (!online || !voice_realtime_test_start(settings))
      return finish("unavailable", AUDIO_TEST_ERROR, now);
    network_started = true;
    next_send = now;
    return publish();
  }
  voice_realtime_state_t state = voice_realtime_state();
  if (state == VOICE_REALTIME_CONNECTING) return publish();
  if (state != VOICE_REALTIME_SPEAKING && state != VOICE_REALTIME_LISTENING)
    return finish("connection", AUDIO_TEST_ERROR, now);
  stats.result = "websocket";
  if (stats.sent < stats.frames && (int32_t)(now - next_send) >= 0) {
    memcpy(pcm, reference + stats.sent * FRAME_BYTES, FRAME_BYTES);
    if (voice_realtime_send(pcm, VOICE_REALTIME_SAMPLES, false)) {
      stats.sent++;
      next_send = (now - next_send >= 20 ? now : next_send) + 20;
    }
  }
  if (!sent_end && stats.sent == stats.frames) {
    voice_realtime_test_end();
    sent_end = true;
  }
  if (voice_realtime_receive(pcm)) {
    if (stats.returned >= stats.frames)
      return finish("extra_frame", AUDIO_TEST_ERROR, now);
    if (memcmp(pcm, reference + stats.returned * FRAME_BYTES, FRAME_BYTES) != 0)
      stats.mismatches++;
    if (audio_realtime_write(pcm, VOICE_REALTIME_SAMPLES) != ESP_OK)
      return finish("network_write", AUDIO_TEST_ERROR, now);
    voice_realtime_played(voice_realtime_clear_generation());
    if (stats.returned && now - previous_write > stats.max_gap_ms)
      stats.max_gap_ms = now - previous_write;
    previous_write = now;
    stats.returned++;
  }
  if (sent_end && state == VOICE_REALTIME_LISTENING &&
      stats.returned == stats.frames && now - previous_write >= 200) {
    if (stats.mismatches) return finish("mismatch", AUDIO_TEST_ERROR, now);
    return finish("identical", AUDIO_TEST_COMPLETE, now);
  }
  return publish();
}
#endif
