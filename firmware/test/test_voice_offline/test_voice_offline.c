#include <unity.h>
#include "../test_main/fakes/hw_fakes.c"

#include "state_machine.h"
#include "voice_offline.h"
#include "capsule_recorder.h"
#include "voice_offline_io.h"

static void test_capsule_accidental_taps(void) {
  TEST_ASSERT_FALSE(capsule_pcm_long_enough(1024));
  TEST_ASSERT_FALSE(capsule_pcm_long_enough(2048));
  TEST_ASSERT_FALSE(capsule_pcm_long_enough(5118));
  TEST_ASSERT_TRUE(capsule_pcm_long_enough(5120));
}

void setUp(void) {}
void tearDown(void) {}

static void test_only_confirmed_ready_status_can_unlink(void) {
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_REMOVE, voice_offline_status_action(200, true, "ready", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_REMOVE, voice_offline_status_action(200, true, "ready", true, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, false, "ready", true, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(202, true, "ready", true, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "failed", true, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, NULL, true, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "ready", false, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, false, "ready", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(202, true, "ready", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(503, true, "ready", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(401, true, "ready", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(403, true, "ready", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "failed", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "interrupted", false, true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "cancelled", false, true));
}

static void test_retry_only_absent_or_unaccepted_upload(void) {
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_UPLOAD, voice_offline_status_action(404, true, NULL, false, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(404, false, NULL, false, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_UPLOAD, voice_offline_status_action(200, true, "upload_failed", false, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, "uploading", false, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, "queued", false, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, "synthesizing", false, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, NULL, false, true));
}

static void test_offline_finish_returns_directly_to_idle(void) {
  state_machine_t state;
  state_machine_init(&state);
  TEST_ASSERT_TRUE(state_machine_step(&state, STATE_IDLE));
  TEST_ASSERT_TRUE(state_machine_step(&state, STATE_RECORDING));
  TEST_ASSERT_TRUE(state_machine_step(&state, STATE_IDLE));
  TEST_ASSERT_TRUE(state_machine_step(&state, STATE_RECORDING));
  TEST_ASSERT_TRUE(state_machine_step(&state, STATE_PROCESSING));
  TEST_ASSERT_TRUE(state_machine_step(&state, STATE_IDLE));
}

static void test_sleep_pause_requires_idle_queue_io(void) {
  atomic_bool paused = false;
  TEST_ASSERT_FALSE(voice_offline_io_pause(&paused, true, 0, false));
  TEST_ASSERT_FALSE(voice_offline_io_pause(&paused, false, 1, false));
  TEST_ASSERT_FALSE(voice_offline_io_pause(&paused, false, 0, true));
  TEST_ASSERT_FALSE(atomic_load(&paused));
  TEST_ASSERT_TRUE(voice_offline_io_pause(&paused, false, 0, false));
  TEST_ASSERT_TRUE(atomic_load(&paused));
  TEST_ASSERT_FALSE(voice_offline_io_pause(&paused, false, 0, false));
  atomic_store(&paused, false);
  TEST_ASSERT_TRUE(voice_offline_io_pause(&paused, false, 0, false));
}

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_capsule_accidental_taps);
  RUN_TEST(test_only_confirmed_ready_status_can_unlink);
  RUN_TEST(test_retry_only_absent_or_unaccepted_upload);
  RUN_TEST(test_offline_finish_returns_directly_to_idle);
  RUN_TEST(test_sleep_pause_requires_idle_queue_io);
  return UNITY_END();
}
