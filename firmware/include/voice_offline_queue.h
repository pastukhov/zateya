#ifndef VOICE_OFFLINE_QUEUE_H
#define VOICE_OFFLINE_QUEUE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#define VOICE_OFFLINE_QUEUE_ID_SIZE 37
#define VOICE_OFFLINE_QUEUE_MAX_ENTRIES 32
#define VOICE_OFFLINE_QUEUE_MAX_PCM_BYTES 19200000U
#define VOICE_OFFLINE_QUEUE_DIRECTORY_SIZE 128

typedef struct {
  char id[VOICE_OFFLINE_QUEUE_ID_SIZE];
  size_t pcm_bytes;
} voice_offline_queue_entry_t;

typedef struct {
  char directory[VOICE_OFFLINE_QUEUE_DIRECTORY_SIZE];
  voice_offline_queue_entry_t entries[VOICE_OFFLINE_QUEUE_MAX_ENTRIES];
  unsigned entry_count;
  FILE *staging;
  voice_offline_queue_entry_t pending;
  uint32_t crc;
  bool failed;
} voice_offline_queue_t;

/* Serialize mutable queue operations externally. Keep the mounted directory stable while readers exist. */
bool voice_offline_queue_init(voice_offline_queue_t *queue, const char *directory);
bool voice_offline_queue_begin(voice_offline_queue_t *queue, const char *uuid);
bool voice_offline_queue_append(voice_offline_queue_t *queue, const void *pcm, size_t len);
bool voice_offline_queue_commit(voice_offline_queue_t *queue);
void voice_offline_queue_abort(voice_offline_queue_t *queue);
unsigned voice_offline_queue_count(const voice_offline_queue_t *queue);

/* Pick the first ID strictly after after_id, wrapping at the end. NULL starts at the first ID. */
bool voice_offline_queue_pick(const voice_offline_queue_t *queue, const char *after_id,
                              voice_offline_queue_entry_t *entry);
/* On success the stream is positioned at PCM. The caller must close it. */
FILE *voice_offline_queue_open(const voice_offline_queue_t *queue, const char *uuid, size_t *pcm_bytes);
/* Validate a snapshot returned by pick without reading the mutable index. */
typedef bool (*voice_offline_queue_cancel_t)(void *context);
FILE *voice_offline_queue_open_entry(const voice_offline_queue_t *queue,
                                     const voice_offline_queue_entry_t *entry,
                                     voice_offline_queue_cancel_t cancelled,
                                     void *context);
/* Call only after explicit server acknowledgement that the note was saved. */
bool voice_offline_queue_remove(voice_offline_queue_t *queue, const char *uuid);

#endif
