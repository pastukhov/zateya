#pragma once
#include "voice_settings.h"
#include "voice_mic_control.h"
#include "voice_test_link.h"

#define VOICE_REALTIME_SAMPLES 480
#define VOICE_REALTIME_STANDBY_SAMPLES 320

typedef enum {
  VOICE_REALTIME_IDLE,
  VOICE_REALTIME_CONNECTING,
  VOICE_REALTIME_LISTENING,
  VOICE_REALTIME_SPEAKING,
  VOICE_REALTIME_ERROR,
  VOICE_REALTIME_DONE,
  VOICE_REALTIME_STANDBY = 6
} voice_realtime_state_t;

bool voice_realtime_start(const voice_settings_t *settings, bool automatic);
bool voice_realtime_test_start(const voice_settings_t *settings);
/* Send end after every accepted test PCM frame has been written. */
void voice_realtime_test_end(void);
voice_test_link_stats_t voice_realtime_test_stats(void);
bool voice_realtime_running(void);
typedef struct {
  const char *reason;
  uint32_t at_ms, duration_ms, received, played, rebuffers;
} voice_stop_t;

typedef struct {
  voice_stop_t session, dialog;
  uint32_t usb_glitches;
} voice_stop_history_t;

voice_stop_history_t voice_realtime_stops(void);
void voice_realtime_usb_glitch(void);
/* Reason must be a static literal. */
void voice_realtime_stop(const char *reason);
voice_realtime_state_t voice_realtime_state(void);
/* Nonblocking 20 ms frames, PCM16 mono at 16 kHz in standby or 24 kHz in dialogue. */
bool voice_realtime_send(const int16_t *pcm, size_t samples);
bool voice_realtime_receive(int16_t *pcm);
uint32_t voice_realtime_clear_generation(void);
void voice_realtime_played(uint32_t generation);

typedef enum {
  VOICE_REALTIME_ERR_NONE,
  VOICE_REALTIME_ERR_TLS_CLOCK,
  VOICE_REALTIME_ERR_SETTINGS,
  VOICE_REALTIME_ERR_QUEUE_ALLOC,
  VOICE_REALTIME_ERR_TASK_CREATE,
  VOICE_REALTIME_ERR_TRANSPORT_ALLOC,
  VOICE_REALTIME_ERR_TRANSPORT_CONFIG,
  VOICE_REALTIME_ERR_CONNECT,
  VOICE_REALTIME_ERR_UPGRADE,
  VOICE_REALTIME_ERR_READY_TIMEOUT,
  VOICE_REALTIME_ERR_TX_QUEUE,
  VOICE_REALTIME_ERR_TX_WRITE,
  VOICE_REALTIME_ERR_POLL,
  VOICE_REALTIME_ERR_RX_READ,
  VOICE_REALTIME_ERR_RX_PARTIAL,
  VOICE_REALTIME_ERR_RX_FORMAT,
  VOICE_REALTIME_ERR_RX_QUEUE,
  VOICE_REALTIME_ERR_PEER_CLOSE,
  VOICE_REALTIME_ERR_SERVER,
  VOICE_REALTIME_ERR_PONG,
  VOICE_REALTIME_ERR_PLAYED_REPORT,
  VOICE_REALTIME_ERR_AUDIO_START,
  VOICE_REALTIME_ERR_AUDIO_SEND,
  VOICE_REALTIME_ERR_AUDIO_WRITE
} voice_realtime_error_t;

/* Session-local counters retained until the next start. No user content. */
typedef struct {
  voice_realtime_error_t error;
  int detail;
  int upgrade_status;
  uint32_t tx_queued;
  uint32_t tx_frames;
  uint32_t tx_dropped;
  voice_mic_timing_t capture, sent;
  uint32_t queue_peak, queue_wait_ms, read_ms, write_ms, blocked_ms, write_retries;
  uint32_t socket_waits, tls_wants;
  bool wifi_awake, tcp_nodelay;
  /* Last dialogue retained through standby until the next dialogue is ready. */
  uint32_t overlap_frames;
  uint32_t overlap_signal_frames;
  uint32_t rx_frames;
  uint32_t rx_rebuffers;
  uint32_t clears;
  uint32_t played_frames;
  uint32_t ready_ms;
  uint32_t resumes, resume_pcm_ms;
  uint32_t elapsed_ms;
  bool ready;
} voice_realtime_diagnostics_t;

voice_realtime_diagnostics_t voice_realtime_last_failure(void);
void voice_realtime_note_error(voice_realtime_error_t error, int detail);
voice_realtime_diagnostics_t voice_realtime_diagnostics(void);
const char *voice_realtime_error_name(voice_realtime_error_t error);
