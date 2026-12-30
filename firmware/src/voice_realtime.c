#include "voice_realtime.h"
#if defined(ESP_PLATFORM) && defined(VOICE_BOARD_CORES3_LITE)
#include "voice_tls.h"
#include "voice_ota.h"
#include "voice_ws_tx.h"
#include "voice_playout.h"
#include "voice_mic_control.h"
#include "esp_random.h"
#include "esp_tls_errors.h"
#include <fcntl.h>
#include "esp_transport_ssl.h"
#include "esp_transport_ws.h"
#include "esp_log.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "lwip/sockets.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FRAME_BYTES (VOICE_REALTIME_SAMPLES * sizeof(int16_t))
#define RX_FRAMES 48
#define TX_FRAMES VOICE_WS_MIC_FRAMES
#define WORKER_STACK_BYTES 8192



static QueueHandle_t tx, rx;
static StaticQueue_t tx_control, rx_control;
static uint8_t *queue_storage;
/* Shared only by the single TLS worker. Keep the 8 KiB stack free for TLS. */
static voice_ws_tx_t *out;
static voice_test_link_t *test_link;
_Static_assert(FRAME_BYTES == VOICE_WS_MAX_PAYLOAD, "PCM frame size mismatch");
static StaticTask_t worker_control;
static StackType_t worker_stack[WORKER_STACK_BYTES / sizeof(StackType_t)];
static TaskHandle_t worker_task;
static atomic_int state;
static atomic_bool running, cancelled;
static bool automatic_session;
static atomic_bool test_session, test_end_requested;
static atomic_uint generation, last_tx_ms;
typedef struct {
  uint32_t samples, captured_ms;
  voice_mic_frame_t mic;
  int16_t pcm[VOICE_REALTIME_SAMPLES];
} tx_frame_t;
static tx_frame_t *queued_frame, *discarded_frame, *worker_frame;
static portMUX_TYPE playback_lock = portMUX_INITIALIZER_UNLOCKED;
static unsigned played_ms;
static bool report_playback;
/* Worker-owned dirty bit; the first clear after PCM resets the hardware.
 * A duplicate clear still gets a protocol acknowledgement. */
static bool playback_dirty;
static voice_playout_t playout;
static char host[192], headers[384];
static int port;
static portMUX_TYPE diag_lock = portMUX_INITIALIZER_UNLOCKED;
static voice_realtime_diagnostics_t diag, last_failure;
static voice_test_link_stats_t test_link_snapshot;
static int64_t diag_start_us;
static bool diag_finished;

const char *voice_realtime_error_name(voice_realtime_error_t error) {
  switch (error) {
    case VOICE_REALTIME_ERR_NONE: return "none";
    case VOICE_REALTIME_ERR_TLS_CLOCK: return "tls_clock";
    case VOICE_REALTIME_ERR_SETTINGS: return "settings";
    case VOICE_REALTIME_ERR_QUEUE_ALLOC: return "queue_alloc";
    case VOICE_REALTIME_ERR_TASK_CREATE: return "task_create";
    case VOICE_REALTIME_ERR_TRANSPORT_ALLOC: return "transport_alloc";
    case VOICE_REALTIME_ERR_TRANSPORT_CONFIG: return "transport_config";
    case VOICE_REALTIME_ERR_CONNECT: return "connect";
    case VOICE_REALTIME_ERR_UPGRADE: return "upgrade";
    case VOICE_REALTIME_ERR_READY_TIMEOUT: return "ready_timeout";
    case VOICE_REALTIME_ERR_TX_QUEUE: return "tx_queue";
    case VOICE_REALTIME_ERR_TX_WRITE: return "tx_write";
    case VOICE_REALTIME_ERR_POLL: return "poll";
    case VOICE_REALTIME_ERR_RX_READ: return "rx_read";
    case VOICE_REALTIME_ERR_RX_PARTIAL: return "rx_partial";
    case VOICE_REALTIME_ERR_RX_FORMAT: return "rx_format";
    case VOICE_REALTIME_ERR_RX_QUEUE: return "rx_queue";
    case VOICE_REALTIME_ERR_PEER_CLOSE: return "peer_close";
    case VOICE_REALTIME_ERR_SERVER: return "server";
    case VOICE_REALTIME_ERR_PONG: return "pong";
    case VOICE_REALTIME_ERR_PLAYED_REPORT: return "played_report";
    case VOICE_REALTIME_ERR_AUDIO_START: return "audio_start";
    case VOICE_REALTIME_ERR_AUDIO_SEND: return "audio_send";
    case VOICE_REALTIME_ERR_AUDIO_WRITE: return "audio_write";
  }
  return "unknown";
}

static voice_stop_history_t stops;
static voice_stop_t baseline;
static int64_t dialog_start_us;
static bool session_ended;

voice_stop_history_t voice_realtime_stops(void) {
  portENTER_CRITICAL(&diag_lock);
  voice_stop_history_t snapshot = stops;
  portEXIT_CRITICAL(&diag_lock);
  return snapshot;
}

void voice_realtime_usb_glitch(void) {
  portENTER_CRITICAL(&diag_lock);
  ++stops.usb_glitches;
  portEXIT_CRITICAL(&diag_lock);
}

/* Caller holds diag_lock. Preserve the first cause through task teardown.
 * Standby reconnects must not replace the last actual conversation. */
static void record_stop(const char *reason, bool end_session) {
  if (session_ended) return;
  int64_t now = esp_timer_get_time();
  voice_stop_t stop = {reason, (uint32_t)(now / 1000),
      (uint32_t)((now - diag_start_us) / 1000), diag.rx_frames, diag.played_frames, diag.rx_rebuffers};
  if (end_session) {
    stops.session = stop;
    session_ended = true;
  }
  if (dialog_start_us) {
    stop.duration_ms = (now - dialog_start_us) / 1000;
    stop.received -= baseline.received;
    stop.played -= baseline.played;
    stop.rebuffers -= baseline.rebuffers;
    stops.dialog = stop;
    dialog_start_us = 0;
  }
}

void voice_realtime_note_error(voice_realtime_error_t error, int detail) {
  portENTER_CRITICAL(&diag_lock);
  if (diag.error == VOICE_REALTIME_ERR_NONE) {
    diag.error = error;
    diag.detail = detail;
    record_stop(voice_realtime_error_name(error), true);
    // Keep an active conversation failure through failed reconnect attempts.
    if (diag.ready || !last_failure.ready) {
      last_failure = diag;
      last_failure.elapsed_ms = (esp_timer_get_time() - diag_start_us) / 1000;
    }
  }
  portEXIT_CRITICAL(&diag_lock);
}

voice_realtime_diagnostics_t voice_realtime_last_failure(void) {
  portENTER_CRITICAL(&diag_lock);
  voice_realtime_diagnostics_t result = last_failure;
  portEXIT_CRITICAL(&diag_lock);
  return result;
}

static bool failed(voice_realtime_error_t error, int detail) {
  voice_realtime_note_error(error, detail);
  return false;
}

static void diag_finish(void) {
  portENTER_CRITICAL(&diag_lock);
  if (diag_start_us && !diag_finished)
    diag.elapsed_ms = (esp_timer_get_time() - diag_start_us) / 1000;
  diag_finished = true;
  portEXIT_CRITICAL(&diag_lock);
}

voice_realtime_diagnostics_t voice_realtime_diagnostics(void) {
  portENTER_CRITICAL(&diag_lock);
  voice_realtime_diagnostics_t result = diag;
  if (diag_start_us && !diag_finished)
    result.elapsed_ms = (esp_timer_get_time() - diag_start_us) / 1000;
  portEXIT_CRITICAL(&diag_lock);
  return result;
}

voice_test_link_stats_t voice_realtime_test_stats(void) {
  portENTER_CRITICAL(&diag_lock);
  voice_test_link_stats_t snapshot = test_link_snapshot;
  portEXIT_CRITICAL(&diag_lock);
  return snapshot;
}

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
  portENTER_CRITICAL(&diag_lock);
  diag.played_frames++;
  portEXIT_CRITICAL(&diag_lock);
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

bool voice_realtime_running(void) {
  return atomic_load(&running);
}

static size_t input_samples(void) {
  voice_realtime_state_t current = voice_realtime_state();
  if (current == VOICE_REALTIME_STANDBY) return VOICE_REALTIME_STANDBY_SAMPLES;
  if (current == VOICE_REALTIME_LISTENING || current == VOICE_REALTIME_SPEAKING)
    return VOICE_REALTIME_SAMPLES;
  return 0;
}

static uint32_t tx_stall_ms(void) {
  portENTER_CRITICAL(&diag_lock);
  uint32_t sent = diag.tx_frames;
  portEXIT_CRITICAL(&diag_lock);
  return voice_ws_stall_ms(voice_realtime_state() == VOICE_REALTIME_STANDBY, sent);
}

bool voice_realtime_send(const int16_t *pcm, size_t samples) {
  if (!pcm || (samples != VOICE_REALTIME_STANDBY_SAMPLES && samples != VOICE_REALTIME_SAMPLES))
    return false;
  /* A capture tick can race the wake/ready boundary. Its sample count remains
   * authoritative, and the worker also checks this tag before transmission. */
  bool testing = atomic_load(&test_session);
  if (testing && (samples != VOICE_REALTIME_SAMPLES || atomic_load(&test_end_requested)))
    return false;
  if (samples != input_samples()) return !testing;
  queued_frame->samples = samples;
  queued_frame->captured_ms = (uint32_t)(esp_timer_get_time() / 1000);
  queued_frame->mic = voice_mic_copy(queued_frame->pcm, pcm, samples,
      !testing && samples == VOICE_REALTIME_SAMPLES && voice_realtime_state() == VOICE_REALTIME_SPEAKING);
  if (xQueueSend(tx, queued_frame, 0) != pdTRUE) {
    if (testing) return false;
    uint32_t now = (uint32_t)(esp_timer_get_time() / 1000);
    if ((uint32_t)(now - atomic_load(&last_tx_ms)) >= tx_stall_ms())
      return failed(VOICE_REALTIME_ERR_TX_QUEUE, uxQueueMessagesWaiting(tx));
    if (xQueueReceive(tx, discarded_frame, 0) == pdTRUE) {
      portENTER_CRITICAL(&diag_lock);
      diag.tx_dropped++;
      portEXIT_CRITICAL(&diag_lock);
    }
    if (xQueueSend(tx, queued_frame, 0) != pdTRUE)
      return failed(VOICE_REALTIME_ERR_TX_QUEUE, uxQueueMessagesWaiting(tx));
  }
  unsigned depth = uxQueueMessagesWaiting(tx);
  portENTER_CRITICAL(&diag_lock);
  voice_mic_mark(&diag.capture, queued_frame->captured_ms, samples);
  if (depth > diag.queue_peak) diag.queue_peak = depth;
  diag.tx_queued++;
  portEXIT_CRITICAL(&diag_lock);
  return true;
}

bool voice_realtime_receive(int16_t *pcm) {
  if (!active()) return false;
  uint32_t current_generation = voice_realtime_clear_generation();
  voice_playout_result_t step = voice_playout_step(&playout, current_generation,
      uxQueueMessagesWaiting(rx), voice_realtime_state() == VOICE_REALTIME_SPEAKING,
      (uint32_t)(esp_timer_get_time() / 1000));
  if (step == VOICE_PLAYOUT_REBUFFER) {
    portENTER_CRITICAL(&diag_lock);
    diag.rx_rebuffers++;
    portEXIT_CRITICAL(&diag_lock);
  }
  if (step != VOICE_PLAYOUT_FRAME) return false;
  return xQueueReceive(rx, pcm, 0) == pdTRUE &&
         current_generation == voice_realtime_clear_generation();
}

static void clear_audio(void) {
  reset_playback(false);
  if (rx) xQueueReset(rx);
  atomic_fetch_add(&generation, 1);
}

static bool command(char *message, size_t length, int64_t ready_start_us) {
  message[length] = 0;
  if (!strcmp(message, "ready")) {
    xQueueReset(tx);
    portENTER_CRITICAL(&diag_lock);
    if (!atomic_load(&test_session)) diag.overlap_frames = diag.overlap_signal_frames = 0;
    if (!diag.ready) {
      if (!atomic_load(&test_session) && !session_ended) {
        dialog_start_us = esp_timer_get_time();
        baseline = (voice_stop_t){.received = diag.rx_frames, .played = diag.played_frames,
                                  .rebuffers = diag.rx_rebuffers};
      }
      diag.ready = true;
      diag.ready_ms = (esp_timer_get_time() - ready_start_us) / 1000;
    }
    portEXIT_CRITICAL(&diag_lock);
    atomic_store(&last_tx_ms, (uint32_t)(esp_timer_get_time() / 1000));
    atomic_store(&state, VOICE_REALTIME_LISTENING);
  } else if (!strcmp(message, "listening")) {
    if (!active()) return failed(VOICE_REALTIME_ERR_RX_FORMAT, 0);
    atomic_store(&state, VOICE_REALTIME_LISTENING);
  } else if (!strcmp(message, "speaking")) {
    if (!active()) return failed(VOICE_REALTIME_ERR_RX_FORMAT, 0);
    reset_playback(true);
    atomic_store(&state, VOICE_REALTIME_SPEAKING);
  } else if (!strcmp(message, "clear")) {
    if (playback_dirty) {
      clear_audio();
      playback_dirty = false;
    } else {
      reset_playback(false);
    }
    portENTER_CRITICAL(&diag_lock);
    diag.clears++;
    portEXIT_CRITICAL(&diag_lock);
  } else if (!strcmp(message, "done")) {
    portENTER_CRITICAL(&diag_lock);
    record_stop("server_done", true);
    portEXIT_CRITICAL(&diag_lock);
    atomic_store(&state, VOICE_REALTIME_DONE);
  } else if (!strcmp(message, "error")) {
    return failed(VOICE_REALTIME_ERR_SERVER, 0);
  }
  return true;
}

static bool begin_frame(voice_ws_tx_t *out, uint8_t opcode, const void *payload, size_t length) {
  uint8_t mask[4];
  esp_fill_random(mask, sizeof(mask));
  return voice_ws_tx_begin(out, opcode, payload, length, mask);
}

/* Avoid blocking inside mbedTLS after its initial poll, while preserving the
 * blocking socket semantics expected by ESP-IDF's websocket read parser. */
typedef enum { RETRY_OTHER, RETRY_SOCKET, RETRY_TLS } retry_reason_t;

static int write_pending(esp_transport_handle_t tls, const voice_ws_tx_t *out,
                         retry_reason_t *reason) {
  int writable = esp_transport_poll_write(tls, 0);
  if (!writable && reason) *reason = RETRY_SOCKET;
  if (writable <= 0) return writable;
  int sock = esp_transport_get_socket(tls);
  int flags = fcntl(sock, F_GETFL, 0);
  if (flags < 0 || fcntl(sock, F_SETFL, flags | O_NONBLOCK) < 0) return -1;
  int written = esp_transport_write(tls, (const char *)out->bytes + out->offset,
                                    out->length - out->offset, 0);
  if (fcntl(sock, F_SETFL, flags) < 0) return -1;
  if (written == ESP_TLS_ERR_SSL_WANT_WRITE || written == ESP_TLS_ERR_SSL_WANT_READ) {
    if (reason) *reason = RETRY_TLS;
    return 0;
  }
  return written;
}

static bool dialogue(esp_transport_handle_t ws, esp_transport_handle_t tls,
                     bool *safe_close) {
  char frame[FRAME_BYTES + 1];
  memset(out, 0, sizeof(*out));
  playback_dirty = false;
  uint8_t pong[125];
  size_t pong_length = 0;
  bool pong_pending = false, clear_pending = false;
  bool standby_seen = false;
  int64_t resume_us = 0, ready_start_us = diag_start_us;
  bool testing = atomic_load(&test_session), test_end_sent = false;
  bool paused_pending = false, paused_sent = false, sending_paused = false;
  unsigned clear_position = 0, last_report = 0;
  int64_t next_report = 0, last_progress = 0, write_start = 0;
  uint8_t outgoing_opcode = 0;
  int64_t ready_deadline = esp_timer_get_time() + 15000000;
  *safe_close = true;
  while (!atomic_load(&cancelled)) {
    if (voice_realtime_state() == VOICE_REALTIME_DONE) return true;
    if (voice_realtime_state() == VOICE_REALTIME_STANDBY && voice_ota_waiting()) {
      portENTER_CRITICAL(&diag_lock);
      record_stop("ota", true);
      portEXIT_CRITICAL(&diag_lock);
      atomic_store(&state, VOICE_REALTIME_DONE);
      return true;
    }
    if (voice_realtime_state() == VOICE_REALTIME_CONNECTING && esp_timer_get_time() > ready_deadline)
      return failed(VOICE_REALTIME_ERR_READY_TIMEOUT, 0);

    /* Consume incoming data first, even when a write is stalled. */
    bool control = paused_pending || clear_pending || pong_pending ||
                      (testing && atomic_load(&test_end_requested) && !test_end_sent);
    int poll_ms = voice_ws_poll_ms(uxQueueMessagesWaiting(tx), voice_ws_tx_pending(out), control);
    int available = esp_transport_poll_read(ws, poll_ms);
    if (available < 0) return failed(VOICE_REALTIME_ERR_POLL, available);
    if (available > 0) {
      const int64_t read_start = esp_timer_get_time();
      int count = esp_transport_read(ws, frame, FRAME_BYTES, 1000);
      if (count < 0) return failed(VOICE_REALTIME_ERR_RX_READ, count);
      int opcode = esp_transport_ws_get_read_opcode(ws);
      if (opcode == WS_TRANSPORT_OPCODES_CLOSE)
        return failed(VOICE_REALTIME_ERR_PEER_CLOSE, 0);
      size_t offset = count;
      if (count > 0) {
        int length = esp_transport_ws_get_read_payload_len(ws);
        if (length <= 0 || length > FRAME_BYTES || !esp_transport_ws_get_fin_flag(ws))
          return failed(VOICE_REALTIME_ERR_RX_FORMAT, length);
        while (offset < (size_t)length) {
          count = esp_transport_read(ws, frame + offset, length - offset, 1000);
          if (count <= 0) return failed(VOICE_REALTIME_ERR_RX_PARTIAL, count);
          offset += count;
        }
      }
      unsigned elapsed = (unsigned)((esp_timer_get_time() - read_start) / 1000);
      portENTER_CRITICAL(&diag_lock);
      if (elapsed > diag.read_ms) diag.read_ms = elapsed;
      portEXIT_CRITICAL(&diag_lock);
      if (atomic_load(&cancelled)) return true;
      if (opcode == WS_TRANSPORT_OPCODES_TEXT && offset) {
        frame[offset] = 0;
        if (!strcmp(frame, "standby")) {
          if (!automatic_session || standby_seen || voice_realtime_state() != VOICE_REALTIME_CONNECTING)
            return failed(VOICE_REALTIME_ERR_RX_FORMAT, 0);
          standby_seen = true;
          atomic_store(&last_tx_ms, (uint32_t)(esp_timer_get_time() / 1000));
          atomic_store(&state, VOICE_REALTIME_STANDBY);
        } else if (!strcmp(frame, "resume")) {
          if (!voice_ws_resume(automatic_session, active(), &paused_sent))
            return failed(VOICE_REALTIME_ERR_RX_FORMAT, 0);
          /* Complete any in-flight TLS frame unchanged. The server drains
           * 24 kHz packets up to the first 16 kHz microphone frame. */
          resume_us = esp_timer_get_time();
          atomic_store(&state, VOICE_REALTIME_STANDBY);
          xQueueReset(tx);
          clear_audio();
          clear_pending = false;
          last_report = 0;
          next_report = 0;
          atomic_store(&last_tx_ms, (uint32_t)(resume_us / 1000));
          portENTER_CRITICAL(&diag_lock);
          record_stop("server_resume", false);
          diag.ready = false;
          diag.ready_ms = 0;
          diag.resumes++;
          diag.resume_pcm_ms = 0;
          portEXIT_CRITICAL(&diag_lock);
        } else if (!strcmp(frame, "wake")) {
          if (voice_realtime_state() != VOICE_REALTIME_STANDBY)
            return failed(VOICE_REALTIME_ERR_RX_FORMAT, 0);
          atomic_store(&state, VOICE_REALTIME_CONNECTING);
          xQueueReset(tx);
          ready_start_us = esp_timer_get_time();
          paused_pending = true;
          ready_deadline = esp_timer_get_time() + 15000000;
        } else if (!strcmp(frame, "ready") &&
                   (voice_realtime_state() != VOICE_REALTIME_CONNECTING ||
                    (automatic_session && !paused_sent))) {
          return failed(VOICE_REALTIME_ERR_RX_FORMAT, 0);
        }
        if (offset == 5 && !memcmp(frame, "clear", 5)) {
          if (!active()) return failed(VOICE_REALTIME_ERR_RX_FORMAT, 0);
          clear_pending = true;
          clear_position = played_position();
        }
        if (!command(frame, offset, ready_start_us)) return false;
        if (!strcmp(frame, "speaking") || !strcmp(frame, "clear")) {
          last_report = 0;
          next_report = 0;
        }
      } else if (opcode == WS_TRANSPORT_OPCODES_BINARY) {
        if (!active() || offset != FRAME_BYTES)
          return failed(VOICE_REALTIME_ERR_RX_FORMAT, (int)offset);
        if (testing) {
          const int64_t received = esp_timer_get_time();
          voice_test_link_rx(test_link, (uint32_t)(received / 1000));
          // The same worker sends and receives. A partial WebSocket frame can
          // stall both directions even when the playback task is on time.
          unsigned read_ms = (unsigned)((received - read_start) / 1000);
          if (read_ms > test_link->stats.read_ms) {
            test_link->stats.read_ms = read_ms;
            test_link->stats.read_frame = test_link->rx_count;
          }
          portENTER_CRITICAL(&diag_lock);
          test_link_snapshot = test_link->stats;
          portEXIT_CRITICAL(&diag_lock);
        }
        if (xQueueSend(rx, frame, 0) != pdTRUE)
          return failed(VOICE_REALTIME_ERR_RX_QUEUE, uxQueueMessagesWaiting(rx));
        playback_dirty = true;
        portENTER_CRITICAL(&diag_lock);
        diag.rx_frames++;
        portEXIT_CRITICAL(&diag_lock);
      } else if (opcode == WS_TRANSPORT_OPCODES_PING) {
        if (offset > sizeof(pong)) return failed(VOICE_REALTIME_ERR_RX_FORMAT, offset);
        memcpy(pong, frame, offset);
        pong_length = offset;
        pong_pending = true;
      }
    }

    if (atomic_load(&cancelled) || voice_realtime_state() == VOICE_REALTIME_DONE)
      return true;

    /* Once started, even a zero-byte TLS write may have pending ciphertext.
     * Retain the same frame and arguments until the entire frame completes. */
    if (!voice_ws_tx_pending(out)) {
      unsigned position = played_position();
      bool prepared = false;
      sending_paused = false;
      if (paused_pending) {
        outgoing_opcode = WS_TRANSPORT_OPCODES_TEXT;
        prepared = begin_frame(out, outgoing_opcode, "paused", 6);
        paused_pending = false;
        sending_paused = true;
      } else if (clear_pending) {
        int size = snprintf(frame, sizeof(frame), "played:%u", clear_position);
        outgoing_opcode = WS_TRANSPORT_OPCODES_TEXT;
        prepared = begin_frame(out, outgoing_opcode, frame, size);
        clear_pending = false;
      } else if (pong_pending) {
        outgoing_opcode = WS_TRANSPORT_OPCODES_PONG;
        prepared = begin_frame(out, outgoing_opcode, pong, pong_length);
        pong_pending = false;
      } else if (!testing && active() && position != last_report && position > 0 &&
                 esp_timer_get_time() >= next_report) {
        int size = snprintf(frame, sizeof(frame), "played:%u", position);
        outgoing_opcode = WS_TRANSPORT_OPCODES_TEXT;
        prepared = begin_frame(out, outgoing_opcode, frame, size);
        last_report = position;
        next_report = esp_timer_get_time() + 200000;
      } else if (input_samples() && xQueueReceive(tx, worker_frame, 0) == pdTRUE) {
        /* A tardy producer can enqueue a pre-wake frame after either reset. */
        if (worker_frame->samples != input_samples()) continue;
        outgoing_opcode = WS_TRANSPORT_OPCODES_BINARY;
        prepared = begin_frame(out, outgoing_opcode, worker_frame->pcm,
                               worker_frame->samples * sizeof(int16_t));
      } else if (testing && active() && atomic_load(&test_end_requested) && !test_end_sent &&
                 uxQueueMessagesWaiting(tx) == 0) {
        outgoing_opcode = WS_TRANSPORT_OPCODES_TEXT;
        prepared = begin_frame(out, outgoing_opcode, "end", 3);
        test_end_sent = prepared;
      }
      if (!prepared) continue;
      last_progress = write_start = esp_timer_get_time();
      if (outgoing_opcode == WS_TRANSPORT_OPCODES_BINARY) {
        uint32_t delay = (uint32_t)(write_start / 1000) - worker_frame->captured_ms;
        portENTER_CRITICAL(&diag_lock);
        if (delay > diag.queue_wait_ms) diag.queue_wait_ms = delay;
        portEXIT_CRITICAL(&diag_lock);
      }
      *safe_close = false;
    }

    int64_t attempt = esp_timer_get_time();
    retry_reason_t reason = RETRY_OTHER;
    int written = write_pending(tls, out, &reason);
    int64_t finished = esp_timer_get_time();
    uint32_t duration = (uint32_t)((finished - attempt) / 1000);
    uint32_t pending = (uint32_t)((finished - write_start) / 1000);
    portENTER_CRITICAL(&diag_lock);
    if (!written) {
      diag.write_retries++;
      if (reason == RETRY_SOCKET) diag.socket_waits++;
      if (reason == RETRY_TLS) diag.tls_wants++;
    }
    if (duration > diag.write_ms) diag.write_ms = duration;
    if (pending > diag.blocked_ms) diag.blocked_ms = pending;
    portEXIT_CRITICAL(&diag_lock);
    voice_ws_tx_result_t result = voice_ws_tx_advance(out, written);
    if (result == VOICE_WS_TX_ERROR ||
        (result == VOICE_WS_TX_WAIT && esp_timer_get_time() - last_progress >= tx_stall_ms() * 1000LL)) {
      voice_realtime_error_t error = outgoing_opcode == WS_TRANSPORT_OPCODES_PONG
          ? VOICE_REALTIME_ERR_PONG : (outgoing_opcode == WS_TRANSPORT_OPCODES_TEXT
          ? VOICE_REALTIME_ERR_PLAYED_REPORT : VOICE_REALTIME_ERR_TX_WRITE);
      return failed(error, written);
    }
    if (written > 0) last_progress = esp_timer_get_time();
    if (result == VOICE_WS_TX_COMPLETE) {
      *safe_close = true;
      if (sending_paused) {
        paused_sent = true;
        sending_paused = false;
        ready_deadline = esp_timer_get_time() + 15000000;
      }
      if (outgoing_opcode == WS_TRANSPORT_OPCODES_BINARY) {
        uint32_t completed_ms = (uint32_t)(esp_timer_get_time() / 1000);
        atomic_store(&last_tx_ms, completed_ms);
        if (testing) voice_test_link_tx(test_link, completed_ms);
        portENTER_CRITICAL(&diag_lock);
        if (testing) test_link_snapshot = test_link->stats;
        voice_mic_mark(&diag.sent, completed_ms, worker_frame->samples);
        diag.tx_frames++;
        if (resume_us && worker_frame->samples == VOICE_REALTIME_STANDBY_SAMPLES) {
          diag.resume_pcm_ms = (esp_timer_get_time() - resume_us) / 1000;
          resume_us = 0;
        }
        if (worker_frame->mic != VOICE_MIC_NORMAL) diag.overlap_frames++;
        if (worker_frame->mic == VOICE_MIC_OVERLAP_SIGNAL) diag.overlap_signal_frames++;
        portEXIT_CRITICAL(&diag_lock);
      }
    }
  }
  return true;
}

static void run_session(void) {
  /* Avoid batching 20 ms frames behind the access point's DTIM interval. */
  wifi_ps_type_t saved_ps = WIFI_PS_NONE;
  bool restore_ps = esp_wifi_get_ps(&saved_ps) == ESP_OK &&
                    saved_ps != WIFI_PS_NONE && esp_wifi_set_ps(WIFI_PS_NONE) == ESP_OK;
  bool success = false;
  esp_transport_handle_t tls = esp_transport_ssl_init();
  esp_transport_handle_t ws = tls ? esp_transport_ws_init(tls) : NULL;
  if (ws) {
    esp_transport_ssl_crt_bundle_attach(tls, esp_crt_bundle_attach);
    /* ESP-IDF's upgrade error log can include request headers. */
    esp_log_level_set("transport_ws", ESP_LOG_NONE);
    esp_transport_ws_config_t config = {
      .ws_path = atomic_load(&test_session) ? "/api/voice/audio-test" : "/api/voice/realtime",
      .headers = headers,
      .propagate_control_frames = true,
    };
    esp_err_t configured = esp_transport_ws_set_config(ws, &config);
    if (configured != ESP_OK) {
      voice_realtime_note_error(VOICE_REALTIME_ERR_TRANSPORT_CONFIG, configured);
    } else if (!atomic_load(&cancelled)) {
      int connected = esp_transport_connect(ws, host, port, 5000);
      int status = esp_transport_ws_get_upgrade_request_status(ws);
      portENTER_CRITICAL(&diag_lock);
      diag.upgrade_status = status;
      portEXIT_CRITICAL(&diag_lock);
      if (connected != 0) {
        voice_realtime_note_error(VOICE_REALTIME_ERR_CONNECT, connected);
      } else if (status != 101) {
        voice_realtime_note_error(VOICE_REALTIME_ERR_UPGRADE, status);
      } else {
        int fd = esp_transport_get_socket(tls);
        int on = 1;
        bool nodelay = fd >= 0 && setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof(on)) == 0;
        wifi_ps_type_t ps;
        bool awake = esp_wifi_get_ps(&ps) == ESP_OK && ps == WIFI_PS_NONE;
        portENTER_CRITICAL(&diag_lock);
        diag.wifi_awake = awake;
        diag.tcp_nodelay = nodelay;
        portEXIT_CRITICAL(&diag_lock);
        if (!nodelay) ESP_LOGW("voice_realtime", "TCP_NODELAY unavailable");
        bool safe_close;
        success = dialogue(ws, tls, &safe_close);
        if (!success) atomic_store(&state, VOICE_REALTIME_ERROR);
        if (safe_close) {
          memset(out, 0, sizeof(*out));
          if (begin_frame(out, WS_TRANSPORT_OPCODES_CLOSE, NULL, 0))
            (void)write_pending(tls, out, NULL);
        }
      }
    }
    esp_transport_close(ws);
    esp_transport_destroy(ws);
  } else {
    voice_realtime_note_error(VOICE_REALTIME_ERR_TRANSPORT_ALLOC, 0);
  }
  if (tls) esp_transport_destroy(tls);
  if (restore_ps && esp_wifi_set_ps(saved_ps) != ESP_OK)
    ESP_LOGW("voice_realtime", "Wi-Fi power save restore failed");
  memset(headers, 0, sizeof(headers));
  if (atomic_load(&cancelled)) atomic_store(&state, VOICE_REALTIME_IDLE);
  else if (!success) atomic_store(&state, VOICE_REALTIME_ERROR);
  clear_audio();
  xQueueReset(tx);
  diag_finish();
  atomic_store(&test_end_requested, false);
  atomic_store(&test_session, false);
  atomic_store(&running, false);
}

static void worker(void *arg) {
  (void)arg;
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    if (atomic_load(&running)) run_session();
  }
}

static bool start_session(const voice_settings_t *settings, bool automatic, bool testing) {
  if (atomic_load(&running)) return false;
  portENTER_CRITICAL(&diag_lock);
  diag = (voice_realtime_diagnostics_t){
    .overlap_frames = diag.overlap_frames,
    .overlap_signal_frames = diag.overlap_signal_frames,
  };
  if (testing) test_link_snapshot = (voice_test_link_stats_t){0};
  session_ended = false;
  dialog_start_us = 0;
  diag_start_us = esp_timer_get_time();
  diag_finished = false;
  portEXIT_CRITICAL(&diag_lock);
  if (!voice_tls_ready()) {
    diag_finish();
    return failed(VOICE_REALTIME_ERR_TLS_CLOCK, 0);
  }
  if (!voice_settings_valid(settings) || strpbrk(settings->device_token, "\r\n") ||
      strpbrk(settings->device_id, "\r\n")) {
    diag_finish();
    return failed(VOICE_REALTIME_ERR_SETTINGS, 0);
  }
  const char *authority = settings->gateway_url + 8;
  size_t length = strcspn(authority, "/");
  memcpy(host, authority, length);
  host[length] = 0;
  port = 443;
  char *separator = host[0] == '[' ? strchr(host, ']') : strchr(host, ':');
  if (host[0] == '[') {
    if (!separator) { diag_finish(); return failed(VOICE_REALTIME_ERR_SETTINGS, 0); }
    *separator = 0;
    memmove(host, host + 1, separator - host);
    separator++;
    if (*separator && *separator != ':') { diag_finish(); return failed(VOICE_REALTIME_ERR_SETTINGS, 0); }
  }
  if (separator && *separator == ':') {
    char *end = NULL;
    long parsed = strtol(separator + 1, &end, 10);
    if (parsed < 1 || parsed > 65535 || *end) { diag_finish(); return failed(VOICE_REALTIME_ERR_SETTINGS, 0); }
    port = parsed;
    *separator = 0;
  }
  if (!queue_storage) {
    const size_t tx_bytes = (TX_FRAMES + 3) * sizeof(tx_frame_t);
    const size_t rx_bytes = RX_FRAMES * FRAME_BYTES;
    queue_storage = heap_caps_malloc(tx_bytes + rx_bytes + sizeof(*out) + sizeof(*test_link),
                                     MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!queue_storage) {
      diag_finish();
      return failed(VOICE_REALTIME_ERR_QUEUE_ALLOC, 0);
    }
    tx_frame_t *frames = (tx_frame_t *)queue_storage;
    tx = xQueueCreateStatic(TX_FRAMES, sizeof(tx_frame_t), queue_storage, &tx_control);
    rx = xQueueCreateStatic(RX_FRAMES, FRAME_BYTES, queue_storage + tx_bytes, &rx_control);
    queued_frame = frames + TX_FRAMES;
    discarded_frame = frames + TX_FRAMES + 1;
    worker_frame = frames + TX_FRAMES + 2;
    out = (voice_ws_tx_t *)(queue_storage + tx_bytes + rx_bytes);
    test_link = (voice_test_link_t *)((uint8_t *)out + sizeof(*out));
  }
  if (!tx || !rx) { diag_finish(); return failed(VOICE_REALTIME_ERR_QUEUE_ALLOC, 0); }
  if (!worker_task) {
    worker_task = xTaskCreateStatic(worker, "voice_realtime", sizeof(worker_stack),
                                    NULL, 5, worker_stack, &worker_control);
    if (!worker_task) {
      diag_finish();
      return failed(VOICE_REALTIME_ERR_TASK_CREATE, 0);
    }
  }
  xQueueReset(tx);
  clear_audio();
  automatic_session = automatic;
  if (testing) voice_test_link_reset(test_link);
  atomic_store(&test_session, testing);
  atomic_store(&test_end_requested, false);
  snprintf(headers, sizeof(headers), "Authorization: Bearer %s\r\nX-Device-Id: %s\r\n%s",
           settings->device_token, settings->device_id, automatic ? "X-Zateya-Wake: 1\r\nX-Zateya-Resume: 1\r\n" : "");
  atomic_store(&cancelled, false);
  atomic_store(&state, VOICE_REALTIME_CONNECTING);
  atomic_store(&running, true);
  reset_playback(false);
  xTaskNotifyGive(worker_task);
  return true;
}

bool voice_realtime_start(const voice_settings_t *settings, bool automatic) {
  return start_session(settings, automatic, false);
}

bool voice_realtime_test_start(const voice_settings_t *settings) {
  return start_session(settings, false, true);
}

void voice_realtime_test_end(void) {
  if (atomic_load(&test_session) && atomic_load(&running))
    atomic_store(&test_end_requested, true);
}

void voice_realtime_stop(const char *reason) {
  portENTER_CRITICAL(&diag_lock);
  record_stop(reason, true);
  portEXIT_CRITICAL(&diag_lock);
  atomic_store(&cancelled, true);
  atomic_store(&state, VOICE_REALTIME_IDLE);
  clear_audio();
}
#endif
