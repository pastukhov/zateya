#include "voice_realtime.h"
#if defined(ESP_PLATFORM) && defined(VOICE_BOARD_CORES3_LITE)
#include "voice_tls.h"
#include "esp_transport_ssl.h"
#include "esp_transport_ws.h"
#include "esp_log.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FRAME_BYTES (VOICE_REALTIME_SAMPLES * sizeof(int16_t))
#define RX_FRAMES 48
#define TX_FRAMES 8

static QueueHandle_t tx, rx;
static StaticQueue_t rx_control;
static atomic_int state;
static atomic_bool running, cancelled;
static atomic_uint generation;
static portMUX_TYPE playback_lock = portMUX_INITIALIZER_UNLOCKED;
static unsigned played_ms;
static bool report_playback;
static char host[192], headers[320];
static int port;

voice_realtime_state_t voice_realtime_state(void) {
  if (atomic_load(&cancelled)) return VOICE_REALTIME_IDLE;
  return atomic_load(&state);
}

uint32_t voice_realtime_clear_generation(void) {
  return atomic_load(&generation);
}

void voice_realtime_played(uint32_t frame_generation) {
  portENTER_CRITICAL(&playback_lock);
  if (report_playback && frame_generation == atomic_load(&generation))
    played_ms += 20;
  portEXIT_CRITICAL(&playback_lock);
}

static void reset_playback(bool report) {
  portENTER_CRITICAL(&playback_lock);
  played_ms = 0;
  report_playback = report;
  portEXIT_CRITICAL(&playback_lock);
}

static unsigned played_position(void) {
  portENTER_CRITICAL(&playback_lock);
  unsigned position = report_playback ? played_ms : 0;
  portEXIT_CRITICAL(&playback_lock);
  return position;
}

static bool active(void) {
  voice_realtime_state_t s = voice_realtime_state();
  return s == VOICE_REALTIME_LISTENING || s == VOICE_REALTIME_SPEAKING;
}

bool voice_realtime_send(const int16_t *pcm) {
  return active() && xQueueSend(tx, pcm, 0) == pdTRUE;
}

bool voice_realtime_receive(int16_t *pcm) {
  return active() && xQueueReceive(rx, pcm, 0) == pdTRUE;
}

static void clear_audio(void) {
  reset_playback(false);
  if (rx) xQueueReset(rx);
  atomic_fetch_add(&generation, 1);
}

static bool command(char *message, size_t length) {
  message[length] = 0;
  if (!strcmp(message, "ready") || !strcmp(message, "listening")) {
    atomic_store(&state, VOICE_REALTIME_LISTENING);
  } else if (!strcmp(message, "speaking")) {
    reset_playback(true);
    atomic_store(&state, VOICE_REALTIME_SPEAKING);
  } else if (!strcmp(message, "clear")) {
    clear_audio();
  } else if (!strcmp(message, "done")) {
    atomic_store(&state, VOICE_REALTIME_DONE);
  } else if (!strcmp(message, "error")) {
    return false;
  }
  return true;
}

static bool dialogue(esp_transport_handle_t ws) {
  char frame[FRAME_BYTES + 1];
  size_t offset = 0;
  unsigned last_report = 0;
  int64_t next_report = 0;
  int64_t ready_deadline = esp_timer_get_time() + 15000000;
  while (!atomic_load(&cancelled)) {
    if (voice_realtime_state() == VOICE_REALTIME_DONE) return true;
    if (!active() && esp_timer_get_time() > ready_deadline) return false;

    for (unsigned sent = 0; sent < TX_FRAMES && active() &&
         xQueueReceive(tx, frame, 0) == pdTRUE; ++sent) {
      if (esp_transport_ws_send_raw(ws, WS_TRANSPORT_OPCODES_FIN | WS_TRANSPORT_OPCODES_BINARY,
                                   frame, FRAME_BYTES, 1000) != FRAME_BYTES) return false;
    }

    /* Poll briefly for incoming data, then allow time for a split TLS record. */
    int available = esp_transport_poll_read(ws, 10);
    if (available < 0) return false;
    if (available == 0) {
      unsigned position = played_position();
      if (active() && position != last_report && position > 0 && esp_timer_get_time() >= next_report) {
        char report[32];
        int size = snprintf(report, sizeof(report), "played:%u", position);
        if (esp_transport_ws_send_raw(ws, WS_TRANSPORT_OPCODES_FIN | WS_TRANSPORT_OPCODES_TEXT,
                                      report, size, 1000) != size) return false;
        last_report = position;
        next_report = esp_timer_get_time() + 200000;
      }
      continue;
    }
    offset = 0;
    int count = esp_transport_read(ws, frame, FRAME_BYTES, 1000);
    if (count < 0) return false;
    int opcode = esp_transport_ws_get_read_opcode(ws);
    if (opcode == WS_TRANSPORT_OPCODES_CLOSE) return false;
    if (!count) {
      if (opcode == WS_TRANSPORT_OPCODES_PING &&
          esp_transport_ws_send_raw(ws, WS_TRANSPORT_OPCODES_FIN | WS_TRANSPORT_OPCODES_PONG,
                                    NULL, 0, 1000) < 0) return false;
      continue;
    }
    int length = esp_transport_ws_get_read_payload_len(ws);
    if (length <= 0 || length > FRAME_BYTES || !esp_transport_ws_get_fin_flag(ws))
      return false;
    offset = count;
    while (offset < (size_t)length) {
      count = esp_transport_read(ws, frame + offset, length - offset, 1000);
      if (count <= 0) return false;
      offset += count;
    }
    if (atomic_load(&cancelled)) return true;
    if (opcode == WS_TRANSPORT_OPCODES_TEXT) {
      if (offset == 5 && !memcmp(frame, "clear", 5)) {
        char report[32];
        int size = snprintf(report, sizeof(report), "played:%u", played_position());
        if (esp_transport_ws_send_raw(ws, WS_TRANSPORT_OPCODES_FIN | WS_TRANSPORT_OPCODES_TEXT,
                                      report, size, 1000) != size) return false;
      }
      if (!command(frame, offset)) return false;
      if (!strcmp(frame, "speaking") || !strcmp(frame, "clear")) {
        last_report = 0;
        next_report = 0;
      }
    } else if (opcode == WS_TRANSPORT_OPCODES_BINARY) {
      if (!active() || offset != FRAME_BYTES || xQueueSend(rx, frame, 0) != pdTRUE)
        return false;
    } else if (opcode == WS_TRANSPORT_OPCODES_PING) {
      if (esp_transport_ws_send_raw(ws, WS_TRANSPORT_OPCODES_FIN | WS_TRANSPORT_OPCODES_PONG,
                                    frame, length, 1000) != length) return false;
    }
  }
  return true;
}

static void worker(void *arg) {
  (void)arg;
  bool success = false;
  esp_transport_handle_t tls = esp_transport_ssl_init();
  esp_transport_handle_t ws = tls ? esp_transport_ws_init(tls) : NULL;
  if (ws) {
    esp_transport_ssl_crt_bundle_attach(tls, esp_crt_bundle_attach);
    /* ESP-IDF's upgrade error log can include request headers. */
    esp_log_level_set("transport_ws", ESP_LOG_NONE);
    esp_transport_ws_config_t config = {
      .ws_path = "/api/voice/realtime",
      .headers = headers,
      .propagate_control_frames = true,
    };
    if (esp_transport_ws_set_config(ws, &config) == ESP_OK &&
        !atomic_load(&cancelled) && esp_transport_connect(ws, host, port, 5000) == 0 &&
        esp_transport_ws_get_upgrade_request_status(ws) == 101) {
      success = dialogue(ws);
      if (!success) atomic_store(&state, VOICE_REALTIME_ERROR);
      esp_transport_ws_send_raw(ws, WS_TRANSPORT_OPCODES_FIN | WS_TRANSPORT_OPCODES_CLOSE,
                                NULL, 0, 100);
    }
    esp_transport_close(ws);
    esp_transport_destroy(ws);
  }
  if (tls) esp_transport_destroy(tls);
  memset(headers, 0, sizeof(headers));
  if (atomic_load(&cancelled)) atomic_store(&state, VOICE_REALTIME_IDLE);
  else if (!success) atomic_store(&state, VOICE_REALTIME_ERROR);
  clear_audio();
  xQueueReset(tx);
  atomic_store(&running, false);
  vTaskDelete(NULL);
}

bool voice_realtime_start(const voice_settings_t *settings) {
  if (atomic_load(&running) || !voice_tls_ready() || !voice_settings_valid(settings) ||
      strpbrk(settings->device_token, "\r\n") || strpbrk(settings->device_id, "\r\n"))
    return false;
  const char *authority = settings->gateway_url + 8;
  size_t length = strcspn(authority, "/");
  memcpy(host, authority, length);
  host[length] = 0;
  port = 443;
  char *separator = host[0] == '[' ? strchr(host, ']') : strchr(host, ':');
  if (host[0] == '[') {
    if (!separator) return false;
    *separator = 0;
    memmove(host, host + 1, separator - host);
    separator++;
    if (*separator && *separator != ':') return false;
  }
  if (separator && *separator == ':') {
    char *end = NULL;
    long parsed = strtol(separator + 1, &end, 10);
    if (parsed < 1 || parsed > 65535 || *end) return false;
    port = parsed;
    *separator = 0;
  }
  if (!tx) tx = xQueueCreate(TX_FRAMES, FRAME_BYTES);
  if (!rx) {
    uint8_t *storage = heap_caps_malloc(RX_FRAMES * FRAME_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (storage) rx = xQueueCreateStatic(RX_FRAMES, FRAME_BYTES, storage, &rx_control);
  }
  if (!tx || !rx) return false;
  xQueueReset(tx);
  clear_audio();
  snprintf(headers, sizeof(headers), "Authorization: Bearer %s\r\nX-Device-Id: %s\r\n",
           settings->device_token, settings->device_id);
  atomic_store(&cancelled, false);
  atomic_store(&state, VOICE_REALTIME_CONNECTING);
  atomic_store(&running, true);
  reset_playback(false);
  if (xTaskCreate(worker, "voice_realtime", 8192, NULL, 5, NULL) != pdPASS) {
    memset(headers, 0, sizeof(headers));
    atomic_store(&running, false);
    atomic_store(&state, VOICE_REALTIME_ERROR);
    return false;
  }
  return true;
}

void voice_realtime_stop(void) {
  atomic_store(&cancelled, true);
  atomic_store(&state, VOICE_REALTIME_IDLE);
  clear_audio();
}
#endif
