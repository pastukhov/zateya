#include <unity.h>
#include "voice_wake_policy.h"
#include "button_driver.h"

static void test_cue_and_echo_are_not_recorded(void) {
  voice_wake_t w; voice_wake_init(&w,3000,600000);
  TEST_ASSERT_FALSE(voice_wake_activate(&w,false,0));
  TEST_ASSERT_TRUE(voice_wake_activate(&w,true,0));
  TEST_ASSERT_FALSE(voice_wake_activate(&w,true,0));
  TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,500,true,false));
  voice_wake_cue_done(&w,1000,true);
  TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,1149,true,false));
  TEST_ASSERT_EQUAL(WAKE_START_RECORD,voice_wake_tick(&w,true,1150,true,false));
}
static void test_silence_and_manual_endpoint(void) {
  voice_wake_t w; voice_wake_init(&w,3000,600000);
  voice_wake_activate(&w,true,0); voice_wake_cue_done(&w,10,true);
  TEST_ASSERT_EQUAL(WAKE_START_RECORD,voice_wake_tick(&w,true,160,true,false));
  TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,2000,true,false));
  TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,4999,false,false));
  TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,5000,false,false));
  TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,5001,false,false));
  voice_wake_init(&w,3000,600000);voice_wake_activate(&w,true,0);
  voice_wake_cue_done(&w,0,true);voice_wake_tick(&w,true,150,true,false);
  TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,151,true,true));
}
static void test_no_speech_and_power_loss(void) {
  voice_wake_t w;voice_wake_init(&w,3000,600000);
  voice_wake_activate(&w,true,0);voice_wake_cue_done(&w,0,true);
  TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,10149,false,false));
  TEST_ASSERT_EQUAL(WAKE_CANCEL,voice_wake_tick(&w,true,10150,false,false));
  voice_wake_init(&w,3000,600000);voice_wake_activate(&w,true,0);
  TEST_ASSERT_EQUAL(WAKE_CANCEL,voice_wake_tick(&w,false,100,false,false));
  voice_wake_init(&w,3000,600000);voice_wake_activate(&w,true,0);
  voice_wake_cue_done(&w,0,true);voice_wake_tick(&w,true,150,true,false);
  TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,false,500,true,false));
  TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,false,3500,false,false));
}
static void test_wrap_limit_and_failed_cue(void) {
  voice_wake_t w;uint32_t t=UINT32_MAX-200;
  voice_wake_init(&w,3000,1000);voice_wake_activate(&w,true,t);
  voice_wake_cue_done(&w,t,true);
  TEST_ASSERT_EQUAL(WAKE_START_RECORD,voice_wake_tick(&w,true,t+150,true,false));
  TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,t+1150,true,false));
  voice_wake_init(&w,3000,600000);voice_wake_activate(&w,true,0);
  voice_wake_cue_done(&w,10,false);
  TEST_ASSERT_EQUAL(WAKE_CANCEL,voice_wake_tick(&w,true,11,true,false));
}
static void test_next_press_cancels_even_during_cue(void) {
 voice_wake_t w; voice_wake_init(&w,3000,600000);voice_wake_activate(&w,true,0);
 TEST_ASSERT_EQUAL(WAKE_CANCEL,voice_wake_tick(&w,true,1,false,true));
}
static void test_toggle_button_release_held_and_double_tap(void) {
 button_driver_t b;button_init(&b,30,600);voice_wake_t w;
 voice_wake_init(&w,3000,600000);
 TEST_ASSERT_EQUAL(BUTTON_EVENT_NONE,button_poll(&b,true,0));
 TEST_ASSERT_EQUAL(BUTTON_EVENT_PRESSED,button_poll(&b,true,30));
 TEST_ASSERT_TRUE(voice_wake_activate(&w,true,30));
 /* Holding the initial press creates no second edge. */
 TEST_ASSERT_EQUAL(BUTTON_EVENT_NONE,button_poll(&b,true,1000));
 voice_wake_cue_done(&w,1000,true);
 TEST_ASSERT_EQUAL(WAKE_START_RECORD,voice_wake_tick(&w,true,1150,true,false));
 TEST_ASSERT_EQUAL(BUTTON_EVENT_NONE,button_poll(&b,false,1200));
 button_event_t released=button_poll(&b,false,1230);
 TEST_ASSERT_EQUAL(BUTTON_EVENT_RELEASED,released);
 TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,1230,true,released==BUTTON_EVENT_PRESSED));
 button_poll(&b,true,1300);
 button_event_t second=button_poll(&b,true,1330);
 TEST_ASSERT_EQUAL(BUTTON_EVENT_PRESSED,second);
 TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,1330,true,second==BUTTON_EVENT_PRESSED));
 /* A next press during the cue cancels, never starts an overlapping upload. */
 voice_wake_init(&w,3000,600000);voice_wake_activate(&w,true,1500);
 TEST_ASSERT_EQUAL(WAKE_CANCEL,voice_wake_tick(&w,true,1550,false,true));
}
static void test_manual_hold_ignores_silence_finishes_release_and_keeps_limit(void){
 voice_wake_t w;voice_wake_capture_init(&w,3000,20000,true,VOICE_BUTTON_HOLD);
 voice_wake_activate(&w,true,0);voice_wake_cue_done(&w,0,true);
 TEST_ASSERT_EQUAL(WAKE_START_RECORD,voice_wake_tick(&w,true,150,true,false));
 TEST_ASSERT_FALSE(voice_wake_button_finish(&w,true,false));
 TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,10000,false,false));
 TEST_ASSERT_TRUE(voice_wake_button_finish(&w,false,true));
 TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,10001,false,voice_wake_button_finish(&w,false,true)));
 voice_wake_capture_init(&w,3000,20000,true,VOICE_BUTTON_HOLD);
 voice_wake_activate(&w,true,0);voice_wake_cue_done(&w,0,true);voice_wake_tick(&w,true,150,true,false);
 TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,20150,false,false));
}
static void test_hold_release_before_speech_cancels_and_wake_ignores_manual_setting(void){
 voice_wake_t w;
 for(unsigned phase=0;phase<3;phase++){
  voice_wake_capture_init(&w,3000,600000,true,VOICE_BUTTON_HOLD);voice_wake_activate(&w,true,0);
  if(phase>0)voice_wake_cue_done(&w,10,true);
  if(phase>1)voice_wake_tick(&w,true,160,false,false);
  TEST_ASSERT_EQUAL(WAKE_CANCEL,voice_wake_tick(&w,true,200,false,voice_wake_button_finish(&w,false,true)));
 }
 /* Wake and automatic answers do not inherit manual hold. */
 voice_wake_capture_init(&w,5000,600000,false,VOICE_BUTTON_HOLD);
 voice_wake_activate(&w,true,0);voice_wake_cue_done(&w,0,true);
 TEST_ASSERT_FALSE(voice_wake_button_finish(&w,false,true));
 TEST_ASSERT_EQUAL(WAKE_START_RECORD,voice_wake_tick(&w,true,150,true,false));
 TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,5149,false,false));
 TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,5150,false,false));
}
static void test_toggle_mode_is_snapshotted_and_uses_configured_pause(void){
 voice_button_mode_t setting=VOICE_BUTTON_TOGGLE;voice_wake_t w;
 voice_wake_capture_init(&w,5000,600000,true,setting);setting=VOICE_BUTTON_HOLD;
 TEST_ASSERT_FALSE(voice_wake_button_finish(&w,false,true));
 TEST_ASSERT_TRUE(voice_wake_button_finish(&w,true,false));
 voice_wake_activate(&w,true,0);voice_wake_cue_done(&w,0,true);voice_wake_tick(&w,true,150,true,false);
 TEST_ASSERT_EQUAL(WAKE_NONE,voice_wake_tick(&w,true,4000,false,false));
 TEST_ASSERT_EQUAL(WAKE_FINISH,voice_wake_tick(&w,true,5150,false,false));
 (void)setting;
}
static void test_core_touch_requires_two_contacts_and_keeps_recording_after_silence(void) {
  button_driver_t button;
  voice_wake_t wake;
  button_init(&button, 0, MAX_RECORD_SECONDS_DEFAULT);
  voice_wake_capture_init(&wake, 3000, 100000, true, VOICE_BUTTON_TOGGLE);
  wake.manual_finish_only = true;

  TEST_ASSERT_EQUAL(BUTTON_EVENT_PRESSED, button_poll(&button, true, 10));
  TEST_ASSERT_TRUE(voice_wake_activate(&wake, true, 10));
  TEST_ASSERT_EQUAL(BUTTON_EVENT_NONE, button_poll(&button, true, 200));
  voice_wake_cue_done(&wake, 300, true);
  TEST_ASSERT_EQUAL(WAKE_START_RECORD, voice_wake_tick(&wake, true, 450, true, false));

  button_event_t release = button_poll(&button, false, 500);
  TEST_ASSERT_EQUAL(BUTTON_EVENT_RELEASED, release);
  TEST_ASSERT_FALSE(voice_wake_button_finish(&wake, false, true));
  TEST_ASSERT_EQUAL(WAKE_NONE, voice_wake_tick(&wake, true, 4000, false, false));

  button_event_t second = button_poll(&button, true, 4100);
  TEST_ASSERT_TRUE(voice_wake_button_finish(&wake, second == BUTTON_EVENT_PRESSED, false));
  TEST_ASSERT_EQUAL(WAKE_FINISH, voice_wake_tick(&wake, true, 4100, false, true));
  TEST_ASSERT_EQUAL(BUTTON_EVENT_NONE, button_poll(&button, true, 4200));
  TEST_ASSERT_EQUAL(WAKE_NONE, voice_wake_tick(&wake, true, 4200, false, false));
}

int main(void){UNITY_BEGIN();RUN_TEST(test_core_touch_requires_two_contacts_and_keeps_recording_after_silence);RUN_TEST(test_manual_hold_ignores_silence_finishes_release_and_keeps_limit);RUN_TEST(test_hold_release_before_speech_cancels_and_wake_ignores_manual_setting);RUN_TEST(test_toggle_mode_is_snapshotted_and_uses_configured_pause);RUN_TEST(test_toggle_button_release_held_and_double_tap);RUN_TEST(test_next_press_cancels_even_during_cue);RUN_TEST(test_cue_and_echo_are_not_recorded);
RUN_TEST(test_silence_and_manual_endpoint);RUN_TEST(test_no_speech_and_power_loss);
RUN_TEST(test_wrap_limit_and_failed_cue);return UNITY_END();}
