#ifndef VOICE_OFFLINE_IO_H
#define VOICE_OFFLINE_IO_H

#include <stdbool.h>
#include <stdatomic.h>

/* Hold the queue mutex while checking active I/O and pausing. */
static inline bool voice_offline_io_pause(atomic_bool *paused, bool writing,
                                          unsigned readers, bool foreground_reserved) {
  if (writing || readers || foreground_reserved) return false;
  return !atomic_exchange(paused, true);
}

#endif
