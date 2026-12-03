#include <unity.h>
#include "../test_main/fakes/hw_fakes.c"

#include "state_machine.h"
#include "voice_offline.h"

void setUp(void) {}
void tearDown(void) {}

static void test_only_saved_ready_status_can_unlink(void) {
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_REMOVE, voice_offline_status_action(200, true, "ready", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "ready", false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, false, "ready", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(202, true, "ready", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(503, true, "ready", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(401, true, "ready", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(403, true, "ready", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "failed", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "interrupted", true));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_RETAIN, voice_offline_status_action(200, true, "cancelled", true));
}

static void test_retry_only_absent_or_unaccepted_upload(void) {
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_UPLOAD, voice_offline_status_action(404, true, NULL, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(404, false, NULL, false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_UPLOAD, voice_offline_status_action(200, true, "upload_failed", false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, "uploading", false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, "queued", false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, "synthesizing", false));
  TEST_ASSERT_EQUAL(VOICE_OFFLINE_WAIT, voice_offline_status_action(200, true, NULL, true));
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

int main(void) {
  UNITY_BEGIN();
  RUN_TEST(test_only_saved_ready_status_can_unlink);
  RUN_TEST(test_retry_only_absent_or_unaccepted_upload);
  RUN_TEST(test_offline_finish_returns_directly_to_idle);
  return UNITY_END();
}
