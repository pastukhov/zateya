#ifndef BOARD_CORE_WAKE_FILTER_H
#define BOARD_CORE_WAKE_FILTER_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
  bool suppress;
  bool release_seen;
  uint32_t release_ms;
} board_core_wake_filter_t;

/* A startup report of zero contacts may precede the actual held contact. */
static inline bool board_core_wake_filter_consume(board_core_wake_filter_t *filter,
                                                  unsigned points, uint32_t now_ms) {
  if (!filter->suppress) return false;
  if (points) {
    filter->release_seen = false;
  } else if (!filter->release_seen) {
    filter->release_seen = true;
    filter->release_ms = now_ms;
  } else if (now_ms - filter->release_ms >= 120) {
    filter->suppress = false;
  }
  return true;
}

#endif
