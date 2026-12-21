#ifndef VOICE_OFFLINE_H
#define VOICE_OFFLINE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "voice_turn_client.h"

typedef enum {
  VOICE_OFFLINE_WAIT,
  VOICE_OFFLINE_UPLOAD,
  VOICE_OFFLINE_RETAIN,
  VOICE_OFFLINE_REMOVE,
} voice_offline_action_t;

typedef struct {
  bool card_ready;
  bool just_saved;
  bool storage_error;
  bool delivery_blocked;
  unsigned pending;
  unsigned blocked_count;
  unsigned confirmations;
  unsigned uploads;
} voice_offline_view_t;

/* A receipt is trusted only on a complete, authenticated status GET. */
voice_offline_action_t voice_offline_status_action(int http_status, bool complete,
                                                  const char *status, bool processed,
                                                  bool note_saved);

#ifdef ESP_PLATFORM
#include "voice_settings.h"

/* Nonblocking. A successful lock excludes queue I/O until unlock or sleep. */
bool voice_offline_sleep_lock(void);
void voice_offline_sleep_unlock(void);
void voice_offline_start(const voice_settings_t *settings);
bool voice_offline_available(void);
voice_offline_view_t voice_offline_view(uint32_t now_ms);
void voice_offline_set_foreground_busy(bool busy);
bool voice_offline_begin(void);
bool voice_offline_append(const void *pcm, size_t size);
bool voice_offline_commit(bool foreground, char request_id[VOICE_TURN_REQUEST_ID_CAPACITY]);
void voice_offline_abort(void);
bool voice_offline_submit_foreground(const char *request_id, volatile bool *cancel);
void voice_offline_release_foreground(void);
#endif
#endif
