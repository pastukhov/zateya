#include <dirent.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <unity.h>

#include "voice_offline_queue.h"
#include "../test_main/fakes/hw_fakes.c"

static voice_offline_queue_t queue;
static char root[64];
static const char first[] = "10000000-0000-4000-8000-000000000001";
static const char second[] = "10000000-0000-4000-8000-000000000002";
static const uint8_t samples[] = {0, 0xff, 1, 0x7f, 4, 8};

void setUp(void) {
  strcpy(root, "/tmp/zateya-offline-XXXXXX");
  TEST_ASSERT_NOT_NULL(mkdtemp(root));
  TEST_ASSERT_TRUE(voice_offline_queue_init(&queue, root));
}

void tearDown(void) {
  voice_offline_queue_abort(&queue);
  DIR *directory = opendir(root);
  struct dirent *entry;
  while ((entry = readdir(directory)) != NULL) {
    if (!strcmp(entry->d_name, ".") || !strcmp(entry->d_name, "..")) {
      continue;
    }
    char path[512];
    snprintf(path, sizeof(path), "%s/%s", root, entry->d_name);
    if (unlink(path) != 0) {
      rmdir(path);
    }
  }
  closedir(directory);
  rmdir(root);
}

static void file_path(char path[128], const char *id, const char *suffix) {
  snprintf(path, 128, "%s/%s.%s", root, id, suffix);
}

static void write_entry(const char *id) {
  TEST_ASSERT_TRUE(voice_offline_queue_begin(&queue, id));
  TEST_ASSERT_TRUE(voice_offline_queue_append(&queue, samples, 2));
  TEST_ASSERT_TRUE(voice_offline_queue_append(&queue, samples + 2, sizeof(samples) - 2));
  TEST_ASSERT_TRUE(voice_offline_queue_commit(&queue));
}

static bool cancel_read(void *context) {
  return *(const bool *)context;
}

static void test_recover_open_rotate_and_ack(void) {
  write_entry(second);
  write_entry(first);
  TEST_ASSERT_TRUE(voice_offline_queue_init(&queue, root));
  TEST_ASSERT_EQUAL_UINT(2, voice_offline_queue_count(&queue));
  voice_offline_queue_entry_t entry;
  TEST_ASSERT_TRUE(voice_offline_queue_pick(&queue, NULL, &entry));
  TEST_ASSERT_EQUAL_STRING(first, entry.id);
  TEST_ASSERT_EQUAL_UINT(sizeof(samples), entry.pcm_bytes);
  TEST_ASSERT_TRUE(voice_offline_queue_pick(&queue, first, &entry));
  TEST_ASSERT_EQUAL_STRING(second, entry.id);
  voice_offline_queue_entry_t snapshot = entry;
  TEST_ASSERT_TRUE(voice_offline_queue_pick(&queue, second, &entry));
  TEST_ASSERT_EQUAL_STRING(first, entry.id);

  size_t length;
  FILE *file = voice_offline_queue_open(&queue, second, &length);
  TEST_ASSERT_NOT_NULL(file);
  TEST_ASSERT_EQUAL_UINT(sizeof(samples), length);
  uint8_t pcm[sizeof(samples)];
  TEST_ASSERT_EQUAL_UINT(sizeof(pcm), fread(pcm, 1, sizeof(pcm), file));
  TEST_ASSERT_EQUAL_MEMORY(samples, pcm, sizeof(samples));
  TEST_ASSERT_EQUAL_INT(EOF, fgetc(file));
  TEST_ASSERT_EQUAL_INT(0, fclose(file));

  TEST_ASSERT_TRUE(voice_offline_queue_remove(&queue, first));
  TEST_ASSERT_FALSE(voice_offline_queue_remove(&queue, first));
  const bool cancelled = true;
  TEST_ASSERT_NULL(voice_offline_queue_open_entry(&queue, &snapshot, cancel_read,
                                                (void *)&cancelled));
  file = voice_offline_queue_open_entry(&queue, &snapshot, NULL, NULL);
  TEST_ASSERT_NOT_NULL(file);
  TEST_ASSERT_EQUAL_INT(0, fclose(file));
  TEST_ASSERT_TRUE(voice_offline_queue_init(&queue, root));
  TEST_ASSERT_EQUAL_UINT(1, voice_offline_queue_count(&queue));
  TEST_ASSERT_TRUE(voice_offline_queue_pick(&queue, first, &entry));
  TEST_ASSERT_EQUAL_STRING(second, entry.id);
}

static void test_power_loss_does_not_publish_staging_even_with_complete_data(void) {
  write_entry(first);
  write_entry(second);
  char published[128];
  char staging[128];
  file_path(published, second, "ztn");
  file_path(staging, second, "part");
  TEST_ASSERT_EQUAL_INT(0, rename(published, staging));

  TEST_ASSERT_TRUE(voice_offline_queue_init(&queue, root));
  TEST_ASSERT_EQUAL_UINT(1, voice_offline_queue_count(&queue));
  TEST_ASSERT_EQUAL_INT(0, access(staging, F_OK));
  TEST_ASSERT_NULL(voice_offline_queue_open(&queue, second, NULL));
  TEST_ASSERT_FALSE(voice_offline_queue_remove(&queue, second));
}

static void test_recovery_removes_only_staging_with_an_unfinished_queue_header(void) {
  char owned[128];
  file_path(owned, first, "part");
  TEST_ASSERT_TRUE(voice_offline_queue_begin(&queue, first));
  TEST_ASSERT_TRUE(voice_offline_queue_append(&queue, samples, sizeof(samples)));
  /* The filesystem received data, but the queue never finalized the header. */
  TEST_ASSERT_EQUAL_INT(0, fclose(queue.staging));
  queue.staging = NULL;

  char unrelated[128];
  file_path(unrelated, second, "part");
  FILE *file = fopen(unrelated, "wb");
  TEST_ASSERT_NOT_NULL(file);
  TEST_ASSERT_EQUAL_INT(42, fputc(42, file));
  TEST_ASSERT_EQUAL_INT(0, fclose(file));

  TEST_ASSERT_TRUE(voice_offline_queue_init(&queue, root));
  TEST_ASSERT_EQUAL_UINT(0, voice_offline_queue_count(&queue));
  TEST_ASSERT_EQUAL_INT(-1, access(owned, F_OK));
  TEST_ASSERT_EQUAL_INT(0, access(unrelated, F_OK));
}

static void test_truncated_and_corrupt_files_are_preserved_but_excluded(void) {
  write_entry(first);
  write_entry(second);
  char file[128];
  file_path(file, first, "ztn");
  FILE *corrupt = fopen(file, "r+b");
  TEST_ASSERT_NOT_NULL(corrupt);
  TEST_ASSERT_EQUAL_INT(0, fseek(corrupt, -1, SEEK_END));
  TEST_ASSERT_EQUAL_INT(99, fputc(99, corrupt));
  TEST_ASSERT_EQUAL_INT(0, fclose(corrupt));
  TEST_ASSERT_NULL(voice_offline_queue_open(&queue, first, NULL));
  TEST_ASSERT_EQUAL_INT(0, access(file, F_OK));

  file_path(file, second, "ztn");
  struct stat info;
  TEST_ASSERT_EQUAL_INT(0, stat(file, &info));
  TEST_ASSERT_EQUAL_INT(0, truncate(file, info.st_size - 1));
  TEST_ASSERT_FALSE(voice_offline_queue_remove(&queue, second));
  TEST_ASSERT_TRUE(voice_offline_queue_init(&queue, root));
  TEST_ASSERT_EQUAL_UINT(0, voice_offline_queue_count(&queue));
  TEST_ASSERT_EQUAL_INT(0, access(file, F_OK));
}

static void test_rejects_noncanonical_ids_and_preserves_existing_paths(void) {
  TEST_ASSERT_FALSE(voice_offline_queue_begin(&queue, "../elsewhere"));
  TEST_ASSERT_FALSE(voice_offline_queue_begin(&queue, "A0000000-0000-4000-8000-000000000001"));

  char file[128];
  char staging[128];
  file_path(file, first, "ztn");
  file_path(staging, first, "part");
  TEST_ASSERT_EQUAL_INT(0, symlink("missing-file", file));
  TEST_ASSERT_FALSE(voice_offline_queue_begin(&queue, first));
  TEST_ASSERT_EQUAL_INT(0, unlink(file));
  TEST_ASSERT_EQUAL_INT(0, mkdir(staging, 0700));
  TEST_ASSERT_FALSE(voice_offline_queue_begin(&queue, first));
  TEST_ASSERT_EQUAL_INT(0, rmdir(staging));

  TEST_ASSERT_TRUE(voice_offline_queue_begin(&queue, first));
  TEST_ASSERT_TRUE(voice_offline_queue_append(&queue, samples, sizeof(samples)));
  FILE *unrelated = fopen(file, "wb");
  TEST_ASSERT_NOT_NULL(unrelated);
  TEST_ASSERT_EQUAL_INT(42, fputc(42, unrelated));
  TEST_ASSERT_EQUAL_INT(0, fclose(unrelated));
  TEST_ASSERT_FALSE(voice_offline_queue_commit(&queue));
  unrelated = fopen(file, "rb");
  TEST_ASSERT_NOT_NULL(unrelated);
  TEST_ASSERT_EQUAL_INT(42, fgetc(unrelated));
  TEST_ASSERT_EQUAL_INT(0, fclose(unrelated));
}

static void test_capacity_and_failed_capture_leave_committed_entries_intact(void) {
  TEST_ASSERT_TRUE(voice_offline_queue_begin(&queue, first));
  TEST_ASSERT_FALSE(voice_offline_queue_append(&queue, samples, VOICE_OFFLINE_QUEUE_MAX_PCM_BYTES + 2));
  TEST_ASSERT_FALSE(voice_offline_queue_commit(&queue));
  TEST_ASSERT_TRUE(voice_offline_queue_begin(&queue, first));
  TEST_ASSERT_TRUE(voice_offline_queue_append(&queue, samples, 1));
  TEST_ASSERT_FALSE(voice_offline_queue_commit(&queue));

  for (unsigned index = 0; index < VOICE_OFFLINE_QUEUE_MAX_ENTRIES; ++index) {
    char id[VOICE_OFFLINE_QUEUE_ID_SIZE];
    snprintf(id, sizeof(id), "20000000-0000-4000-8000-%012x", index);
    write_entry(id);
  }
  TEST_ASSERT_FALSE(voice_offline_queue_begin(&queue, first));
  TEST_ASSERT_TRUE(voice_offline_queue_init(&queue, root));
  TEST_ASSERT_EQUAL_UINT(VOICE_OFFLINE_QUEUE_MAX_ENTRIES, voice_offline_queue_count(&queue));
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_recover_open_rotate_and_ack);
  RUN_TEST(test_power_loss_does_not_publish_staging_even_with_complete_data);
  RUN_TEST(test_recovery_removes_only_staging_with_an_unfinished_queue_header);
  RUN_TEST(test_truncated_and_corrupt_files_are_preserved_but_excluded);
  RUN_TEST(test_rejects_noncanonical_ids_and_preserves_existing_paths);
  RUN_TEST(test_capacity_and_failed_capture_leave_committed_entries_intact);
  return UNITY_END();
}
