#ifndef ZATEYA_BOARD_H
#define ZATEYA_BOARD_H

#include "screen_ui.h"
#include "voice_wifi_profiles.h"
#ifdef ESP_PLATFORM
#include "esp_err.h"
#endif

void board_ui_init(void);
#ifdef VOICE_BOARD_CORES3_LITE
bool board_ui_realtime_tap(void);
bool board_ui_realtime_stop_tap(void);
bool board_ui_audio_test_tap(void);
void board_ui_realtime_status(int status, bool available, bool automatic);
bool board_ui_realtime_touched(void);
bool board_ui_realtime_eligible(void);
#endif
void board_ui_tick(bool can_open_settings, uint32_t now_ms);
bool board_ui_menu_open(void);
bool board_ui_voice_key_allowed(void);
bool board_ui_voice_touch_down(void);
#ifdef ESP_PLATFORM
esp_err_t board_brightness_save(uint8_t level);
#endif
uint8_t board_brightness_saved(void);

void board_power_tick(bool busy, bool foreground_active, uint32_t now_ms, uint32_t timeout_ms);

typedef struct {
  int rssi;
  unsigned channel, disconnects, last_reason, connect_ms, attempts, last_disconnect_ms;
} board_wifi_stats_t;
board_wifi_stats_t board_wifi_stats(void);

bool board_wifi_start(const voice_wifi_profile_t profiles[VOICE_WIFI_PROFILE_COUNT]);
bool board_wifi_start_ap(void);
bool board_ip_ready(void);
bool board_network_ready(void);
bool board_usb_powered(void);
bool board_local_self_test(void);
void board_log_memory(void);
void board_display_set_device_id(const char *device_id);
void board_display_update(state_t state, uint32_t now_ms,
                                 screen_processing_phase_t phase,
                                 screen_recording_timer_t recording_timer);

#endif
