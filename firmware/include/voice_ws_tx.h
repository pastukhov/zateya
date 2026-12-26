#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "voice_stream_policy.h"

#define VOICE_WS_MAX_PAYLOAD 960
/* 24 x 20 ms, in PSRAM. Cover a short Wi-Fi stall without unbounded lag. */
#define VOICE_WS_MIC_FRAMES 24

/* Each wake needs a new pause acknowledgement before accepting ready. */
static inline bool voice_ws_resume(bool automatic, bool active, bool *paused_sent) {
  if (!automatic || !active || !*paused_sent) return false;
  *paused_sent = false;
  return true;
}

static inline int voice_ws_poll_ms(unsigned queued, bool partial, bool control) {
  /* Still check inbound packets on every iteration. Avoid spinning on TLS backpressure. */
  if (partial) return 2;
  if (queued > 1) return 0;
  return queued || control ? 2 : 10;
}

typedef struct {
  uint8_t bytes[VOICE_WS_MAX_PAYLOAD + 8];
  size_t length;
  size_t offset;
} voice_ws_tx_t;

typedef enum {
  VOICE_WS_TX_ERROR,
  VOICE_WS_TX_WAIT,
  VOICE_WS_TX_PROGRESS,
  VOICE_WS_TX_COMPLETE
} voice_ws_tx_result_t;

bool voice_ws_tx_pending(const voice_ws_tx_t *tx);
/* Start only when the previous frame is fully written. Client masking is mandatory. */
bool voice_ws_tx_begin(voice_ws_tx_t *tx, uint8_t opcode,
                       const void *payload, size_t length, const uint8_t mask[4]);
/* Positive TLS writes advance the cursor. Zero means no bytes were accepted. */
voice_ws_tx_result_t voice_ws_tx_advance(voice_ws_tx_t *tx, int written);
