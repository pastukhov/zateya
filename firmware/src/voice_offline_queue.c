#include "voice_offline_queue.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define ID_LENGTH (VOICE_OFFLINE_QUEUE_ID_SIZE - 1)
#define FILE_PATH_SIZE (VOICE_OFFLINE_QUEUE_DIRECTORY_SIZE + ID_LENGTH + 6)

static const uint8_t format_magic[] = {'Z', 'T', 'N', 'P', 'C', 'M', 1, 0};

enum {
  ID_OFFSET = sizeof(format_magic),
  LENGTH_OFFSET = ID_OFFSET + ID_LENGTH,
  CRC_OFFSET = LENGTH_OFFSET + 4,
  HEADER_SIZE = CRC_OFFSET + 4,
};

static bool valid_id(const char *id) {
  if (!id || strlen(id) != ID_LENGTH) {
    return false;
  }
  for (size_t i = 0; i < ID_LENGTH; ++i) {
    char c = id[i];
    if (i == 8 || i == 13 || i == 18 || i == 23) {
      if (c != '-') {
        return false;
      }
    } else if ((c < '0' || c > '9') && (c < 'a' || c > 'f')) {
      return false;
    }
  }
  return true;
}

static void file_path(const voice_offline_queue_t *queue, const char *id,
                      const char *suffix, char path[FILE_PATH_SIZE]) {
  snprintf(path, FILE_PATH_SIZE, "%s/%s.%s", queue->directory, id, suffix);
}

static int path_stat(const char *path, struct stat *info) {
#ifdef ESP_PLATFORM
  /* The FAT VFS has no symlinks and does not implement lstat. */
  return stat(path, info);
#else
  return lstat(path, info);
#endif
}

static bool path_missing(const char *path) {
  struct stat info;
  return path_stat(path, &info) != 0 && errno == ENOENT;
}

static bool publish(const char *staging, const char *final) {
#ifdef ESP_PLATFORM
  /* FatFs f_rename fails when the destination already exists. */
  return rename(staging, final) == 0;
#else
  /* POSIX rename can overwrite an unrelated file. Publish with an exclusive link. */
  if (link(staging, final) != 0) {
    return false;
  }
  (void)unlink(staging);
  return true;
#endif
}

static bool sync_directory(const char *path) {
#ifdef ESP_PLATFORM
  /* FatFs syncs the directory and device as part of f_rename and f_unlink. */
  (void)path;
  return true;
#else
  int fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW);
  if (fd < 0) {
    return false;
  }
  bool synced = fsync(fd) == 0;
  return close(fd) == 0 && synced;
#endif
}

static void put32(uint8_t *bytes, uint32_t value) {
  for (unsigned i = 0; i < 4; ++i) {
    bytes[i] = (uint8_t)(value >> (8 * i));
  }
}

static uint32_t read32(const uint8_t *bytes) {
  uint32_t value = 0;
  for (unsigned i = 0; i < 4; ++i) {
    value |= (uint32_t)bytes[i] << (8 * i);
  }
  return value;
}

static uint32_t update_crc(uint32_t crc, const uint8_t *pcm, size_t length) {
  /* Reflected IEEE CRC-32, processing four bits at a time. */
  static const uint32_t table[] = {
    0x00000000, 0x1db71064, 0x3b6e20c8, 0x26d930ac,
    0x76dc4190, 0x6b6b51f4, 0x4db26158, 0x5005713c,
    0xedb88320, 0xf00f9344, 0xd6d6a3e8, 0xcb61b38c,
    0x9b64c2b0, 0x86d3d2d4, 0xa00ae278, 0xbdbdf21c,
  };
  while (length--) {
    crc ^= *pcm++;
    crc = (crc >> 4) ^ table[crc & 0x0f];
    crc = (crc >> 4) ^ table[crc & 0x0f];
  }
  return crc;
}

static bool write_header(const voice_offline_queue_t *queue) {
  uint8_t header[HEADER_SIZE];
  memcpy(header, format_magic, sizeof(format_magic));
  memcpy(header + ID_OFFSET, queue->pending.id, ID_LENGTH);
  put32(header + LENGTH_OFFSET, (uint32_t)queue->pending.pcm_bytes);
  put32(header + CRC_OFFSET, queue->crc ^ UINT32_MAX);
  return fwrite(header, 1, sizeof(header), queue->staging) == sizeof(header);
}

static bool header_matches(const uint8_t *header, const char *id) {
  return memcmp(header, format_magic, sizeof(format_magic)) == 0 &&
         memcmp(header + ID_OFFSET, id, ID_LENGTH) == 0;
}

static FILE *open_regular(const char *path) {
  struct stat info;
  if (path_stat(path, &info) != 0 || !S_ISREG(info.st_mode)) {
    return NULL;
  }
  int flags = O_RDONLY;
#ifndef ESP_PLATFORM
  flags |= O_NOFOLLOW | O_NONBLOCK;
#endif
  int fd = open(path, flags);
  if (fd < 0) {
    return NULL;
  }
  FILE *file = NULL;
  if (fstat(fd, &info) == 0 && S_ISREG(info.st_mode)) {
    file = fdopen(fd, "rb");
  }
  if (!file) {
    close(fd);
  }
  return file;
}

static bool read_header(FILE *file, const char *id, size_t *pcm_bytes, uint32_t *crc) {
  struct stat info;
  uint8_t header[HEADER_SIZE];
  if (fread(header, 1, sizeof(header), file) != sizeof(header) ||
      !header_matches(header, id) || fstat(fileno(file), &info) != 0) {
    return false;
  }
  uint32_t length = read32(header + LENGTH_OFFSET);
  if (!length || length % 2 || length > VOICE_OFFLINE_QUEUE_MAX_PCM_BYTES ||
      info.st_size != (off_t)(HEADER_SIZE + length)) {
    return false;
  }
  *pcm_bytes = length;
  *crc = read32(header + CRC_OFFSET);
  return true;
}

static FILE *open_record(const char *path, const char *id, size_t *pcm_bytes,
                         voice_offline_queue_cancel_t cancelled, void *context) {
  FILE *file = open_regular(path);
  if (!file) {
    return NULL;
  }
  size_t length;
  uint32_t expected_crc;
  if (!read_header(file, id, &length, &expected_crc)) {
    fclose(file);
    return NULL;
  }
  uint8_t chunk[1024];
  uint32_t crc = UINT32_MAX;
  for (size_t remaining = length; remaining; ) {
    size_t read_size = remaining < sizeof(chunk) ? remaining : sizeof(chunk);
    if ((cancelled && cancelled(context)) || fread(chunk, 1, read_size, file) != read_size) {
      fclose(file);
      return NULL;
    }
    crc = update_crc(crc, chunk, read_size);
    remaining -= read_size;
  }
  if ((crc ^ UINT32_MAX) != expected_crc ||
      fseek(file, HEADER_SIZE, SEEK_SET) != 0) {
    fclose(file);
    return NULL;
  }
  *pcm_bytes = length;
  return file;
}

static void discard_owned_staging(const char *path, const char *id) {
  FILE *file = open_regular(path);
  if (!file) {
    return;
  }
  uint8_t header[HEADER_SIZE];
  /* A finalized .part may share clusters with a .ztn after an interrupted
     FAT rename, even if the .ztn was later acknowledged and removed. */
  bool unfinished = fread(header, 1, sizeof(header), file) == sizeof(header) &&
                    header_matches(header, id) &&
                    read32(header + LENGTH_OFFSET) == 0 && read32(header + CRC_OFFSET) == 0;
  if (fclose(file) == 0 && unfinished) {
    (void)unlink(path);
  }
}

bool voice_offline_queue_init(voice_offline_queue_t *queue, const char *directory) {
  if (!queue || !directory || !*directory ||
      strlen(directory) >= sizeof(queue->directory) || directory[strlen(directory) - 1] == '/') {
    return false;
  }
  memset(queue, 0, sizeof(*queue));
  struct stat info;
  if (mkdir(directory, 0700) != 0 && errno != EEXIST) {
    return false;
  }
  if (path_stat(directory, &info) != 0 || !S_ISDIR(info.st_mode)) {
    return false;
  }
  DIR *dir = opendir(directory);
  if (!dir) {
    return false;
  }
  strcpy(queue->directory, directory);
  bool ok = true;
  while (ok) {
    errno = 0;
    struct dirent *entry = readdir(dir);
    if (!entry) {
      ok = errno == 0;
      break;
    }
    if (strlen(entry->d_name) <= ID_LENGTH) {
      continue;
    }
    char id[VOICE_OFFLINE_QUEUE_ID_SIZE];
    memcpy(id, entry->d_name, ID_LENGTH);
    id[ID_LENGTH] = '\0';
    if (!valid_id(id)) {
      continue;
    }
    const char *suffix = entry->d_name + ID_LENGTH;
    char path[FILE_PATH_SIZE];
    if (strcmp(suffix, ".part") == 0) {
      char final[FILE_PATH_SIZE];
      file_path(queue, id, "ztn", final);
      /* An interrupted FAT rename can leave both directory entries pointing
         at the same clusters. Unlinking the staging name would free them. */
      if (path_missing(final)) {
        file_path(queue, id, "part", path);
        discard_owned_staging(path, id);
      }
    } else if (strcmp(suffix, ".ztn") == 0) {
      file_path(queue, id, "ztn", path);
      size_t pcm_bytes;
      FILE *file = open_record(path, id, &pcm_bytes, NULL, NULL);
      if (file && fclose(file) == 0) {
        if (queue->entry_count == VOICE_OFFLINE_QUEUE_MAX_ENTRIES) {
          ok = false;
          break;
        }
        voice_offline_queue_entry_t *record = &queue->entries[queue->entry_count++];
        memcpy(record->id, id, sizeof(record->id));
        record->pcm_bytes = pcm_bytes;
      }
    }
  }
  if (closedir(dir) != 0) {
    ok = false;
  }
  if (!ok) {
    memset(queue, 0, sizeof(*queue));
  }
  return ok;
}

bool voice_offline_queue_begin(voice_offline_queue_t *queue, const char *uuid) {
  if (!queue || !queue->directory[0] || !valid_id(uuid) || queue->staging ||
      queue->entry_count >= VOICE_OFFLINE_QUEUE_MAX_ENTRIES) {
    return false;
  }
  char path[FILE_PATH_SIZE];
  file_path(queue, uuid, "ztn", path);
  if (!path_missing(path)) {
    return false;
  }
  file_path(queue, uuid, "part", path);
  int fd = open(path, O_WRONLY | O_CREAT | O_EXCL, 0600);
  if (fd < 0) {
    return false;
  }
  queue->staging = fdopen(fd, "wb");
  if (!queue->staging) {
    close(fd);
    (void)unlink(path);
    return false;
  }
  memcpy(queue->pending.id, uuid, sizeof(queue->pending.id));
  queue->pending.pcm_bytes = 0;
  queue->crc = UINT32_MAX;
  queue->failed = false;
  if (!write_header(queue)) {
    voice_offline_queue_abort(queue);
    return false;
  }
  return true;
}

bool voice_offline_queue_append(voice_offline_queue_t *queue, const void *pcm, size_t len) {
  if (!queue || !queue->staging || queue->failed) {
    return false;
  }
  if (!len) {
    return true;
  }
  if (!pcm || len > VOICE_OFFLINE_QUEUE_MAX_PCM_BYTES - queue->pending.pcm_bytes ||
      fwrite(pcm, 1, len, queue->staging) != len) {
    queue->failed = true;
    return false;
  }
  queue->pending.pcm_bytes += len;
  queue->crc = update_crc(queue->crc, pcm, len);
  return true;
}

bool voice_offline_queue_commit(voice_offline_queue_t *queue) {
  if (!queue || !queue->staging) {
    return false;
  }
  char staging[FILE_PATH_SIZE];
  char final[FILE_PATH_SIZE];
  file_path(queue, queue->pending.id, "part", staging);
  file_path(queue, queue->pending.id, "ztn", final);
  bool valid = !queue->failed && queue->pending.pcm_bytes && !(queue->pending.pcm_bytes % 2) &&
               fseek(queue->staging, 0, SEEK_SET) == 0 && write_header(queue) &&
               fflush(queue->staging) == 0 && fsync(fileno(queue->staging)) == 0;
  if (fclose(queue->staging) != 0) {
    valid = false;
  }
  queue->staging = NULL;
  if (!valid) {
    (void)unlink(staging);
    return false;
  }
  if (!publish(staging, final)) {
    if (path_missing(final)) {
      (void)unlink(staging);
    }
    return false;
  }
  queue->entries[queue->entry_count++] = queue->pending;
  return sync_directory(queue->directory);
}

void voice_offline_queue_abort(voice_offline_queue_t *queue) {
  if (queue && queue->staging) {
    char path[FILE_PATH_SIZE];
    file_path(queue, queue->pending.id, "part", path);
    fclose(queue->staging);
    queue->staging = NULL;
    (void)unlink(path);
  }
}

unsigned voice_offline_queue_count(const voice_offline_queue_t *queue) {
  return queue ? queue->entry_count : 0;
}

bool voice_offline_queue_pick(const voice_offline_queue_t *queue, const char *after_id,
                              voice_offline_queue_entry_t *entry) {
  if (!queue || !entry || !queue->entry_count) {
    return false;
  }
  const voice_offline_queue_entry_t *first = NULL;
  const voice_offline_queue_entry_t *next = NULL;
  for (unsigned i = 0; i < queue->entry_count; ++i) {
    const voice_offline_queue_entry_t *candidate = &queue->entries[i];
    if (!first || strcmp(candidate->id, first->id) < 0) {
      first = candidate;
    }
    if (after_id && strcmp(candidate->id, after_id) > 0 &&
        (!next || strcmp(candidate->id, next->id) < 0)) {
      next = candidate;
    }
  }
  *entry = next ? *next : *first;
  return true;
}

static unsigned entry_index(const voice_offline_queue_t *queue, const char *id) {
  for (unsigned i = 0; i < queue->entry_count; ++i) {
    if (strcmp(queue->entries[i].id, id) == 0) {
      return i;
    }
  }
  return queue->entry_count;
}

FILE *voice_offline_queue_open(const voice_offline_queue_t *queue, const char *uuid, size_t *pcm_bytes) {
  if (!queue || !valid_id(uuid)) {
    return NULL;
  }
  unsigned index = entry_index(queue, uuid);
  if (index == queue->entry_count) {
    return NULL;
  }
  FILE *file = voice_offline_queue_open_entry(queue, &queue->entries[index], NULL, NULL);
  if (file && pcm_bytes) {
    *pcm_bytes = queue->entries[index].pcm_bytes;
  }
  return file;
}

FILE *voice_offline_queue_open_entry(const voice_offline_queue_t *queue,
                                     const voice_offline_queue_entry_t *entry,
                                     voice_offline_queue_cancel_t cancelled,
                                     void *context) {
  if (!queue || !queue->directory[0] || !entry || !valid_id(entry->id)) {
    return NULL;
  }
  char path[FILE_PATH_SIZE];
  file_path(queue, entry->id, "ztn", path);
  size_t size;
  FILE *file = open_record(path, entry->id, &size, cancelled, context);
  if (file && size != entry->pcm_bytes) {
    fclose(file);
    return NULL;
  }
  return file;
}

bool voice_offline_queue_remove(voice_offline_queue_t *queue, const char *uuid) {
  if (!queue || !valid_id(uuid)) {
    return false;
  }
  unsigned index = entry_index(queue, uuid);
  if (index == queue->entry_count) {
    return false;
  }
  char path[FILE_PATH_SIZE];
  file_path(queue, uuid, "ztn", path);
  FILE *file = open_regular(path);
  if (!file) {
    return false;
  }
  size_t size;
  uint32_t crc;
  bool valid = read_header(file, uuid, &size, &crc) && size == queue->entries[index].pcm_bytes;
  if (fclose(file) != 0 || !valid || unlink(path) != 0) {
    return false;
  }
  queue->entries[index] = queue->entries[--queue->entry_count];
  return sync_directory(queue->directory);
}
