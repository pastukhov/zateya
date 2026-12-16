#ifndef ZATEYA_BOARD_H
#define ZATEYA_BOARD_H

#include "screen_ui.h"
#include "voice_wifi_profiles.h"

void board_power_tick(bool busy, bool foreground_active, uint32_t now_ms, uint32_t timeout_ms);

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
