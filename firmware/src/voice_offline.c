#include "voice_offline.h"
#include <string.h>

voice_offline_action_t voice_offline_status_action(int http_status, bool complete,
                                                  const char *status, bool processed,
                                                  bool note_saved) {
  if (!complete) return VOICE_OFFLINE_WAIT;
  if (http_status == 404) return VOICE_OFFLINE_UPLOAD;
  if (http_status == 401 || http_status == 403) return VOICE_OFFLINE_RETAIN;
  if (http_status != 200 || !status) return VOICE_OFFLINE_WAIT;

  if (strcmp(status, "ready") == 0)
    return (processed || note_saved) ? VOICE_OFFLINE_REMOVE : VOICE_OFFLINE_RETAIN;
  if (strcmp(status, "upload_failed") == 0) return VOICE_OFFLINE_UPLOAD;
  if (strcmp(status, "failed") == 0 || strcmp(status, "interrupted") == 0 ||
      strcmp(status, "cancelled") == 0) return VOICE_OFFLINE_RETAIN;
  return VOICE_OFFLINE_WAIT;
}
