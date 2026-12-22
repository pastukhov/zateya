#include "voice_ws_tx.h"
#include <string.h>

bool voice_ws_tx_pending(const voice_ws_tx_t *tx) {
  return tx->offset < tx->length;
}

bool voice_ws_tx_begin(voice_ws_tx_t *tx, uint8_t opcode,
                       const void *payload, size_t length, const uint8_t mask[4]) {
  if (voice_ws_tx_pending(tx) || length > VOICE_WS_MAX_PAYLOAD ||
      (length && !payload) || (opcode & 0x80) ||
      ((opcode & 0x08) && length > 125)) return false;
  size_t header = 2;
  tx->bytes[0] = 0x80 | opcode;
  if (length <= 125) {
    tx->bytes[1] = 0x80 | (uint8_t)length;
  } else {
    tx->bytes[1] = 0x80 | 126;
    tx->bytes[2] = (uint8_t)(length >> 8);
    tx->bytes[3] = (uint8_t)length;
    header += 2;
  }
  memcpy(tx->bytes + header, mask, 4);
  header += 4;
  const uint8_t *source = payload;
  for (size_t i = 0; i < length; ++i) {
    tx->bytes[header + i] = source[i] ^ mask[i % 4];
  }
  tx->length = header + length;
  tx->offset = 0;
  return true;
}

voice_ws_tx_result_t voice_ws_tx_advance(voice_ws_tx_t *tx, int written) {
  if (!voice_ws_tx_pending(tx) || written < 0 ||
      (size_t)written > tx->length - tx->offset) return VOICE_WS_TX_ERROR;
  if (written == 0) return VOICE_WS_TX_WAIT;
  tx->offset += written;
  return voice_ws_tx_pending(tx) ? VOICE_WS_TX_PROGRESS : VOICE_WS_TX_COMPLETE;
}
