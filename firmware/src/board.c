#include "voice_wake_ui.h"
#include "hardware.h"
#include "board.h"
#include "board_profile.h"
#include "audio_capture.h"
#include "audio_playback.h"
#include "screen_ui.h"
#include "screen_renderer.h"
#include "recorder_lvgl.h"
#include "screen_brightness.h"
#include "screen_font.h"
#include "voice_config_httpd.h"
#include "voice_wifi_setup.h"
#include "voice_tls.h"
#include "voice_gateway_health.h"
#include "connectivity_policy.h"
#include "voice_diag_delivery_esp.h"
#include "voice_diagnostics.h"
#include "voice_ota.h"

#include <stdio.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "esp_flash.h"
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"

static const char *TAG = BOARD_NAME;
#if BOARD_HAS_DISPLAY
static bool s_audio_ready;
#endif
#if BOARD_TOUCH_INPUT
#include "board_cores3_lite.h"
#include "voice_volume.h"
static bool s_core_sleep_busy = true;
static StaticSemaphore_t s_wifi_manager_lock_storage;
static SemaphoreHandle_t s_wifi_manager_lock;
static bool s_wifi_stopping;
#endif
static bool s_wifi_initialized;
static bool s_wifi_handlers_registered;
static _Atomic bool s_wifi_connected;
static voice_wifi_profile_t s_wifi_profiles[VOICE_WIFI_PROFILE_COUNT];
static voice_wifi_selector_t s_wifi_selector;
static _Atomic bool s_manual_setup;
static uint32_t s_wifi_started_ms;
static voice_wifi_setup_t s_wifi_setup;
static char s_setup_ssid[33];
static TaskHandle_t s_wifi_manager_task;
static esp_netif_t *s_wifi_sta_netif;
static esp_netif_t *s_wifi_ap_netif;
#ifdef VOICE_BOARD_CORES3_LITE
static portMUX_TYPE s_wifi_stats_lock = portMUX_INITIALIZER_UNLOCKED;
static board_wifi_stats_t s_wifi_stats = {.rssi = -127};
static bool s_wifi_associated;
static uint32_t s_wifi_associated_ms, s_wifi_attempt_ms;

static bool wifi_link_snapshot(uint32_t *associated_ms) {
  portENTER_CRITICAL(&s_wifi_stats_lock);
  const bool associated = s_wifi_associated;
  *associated_ms = s_wifi_associated_ms;
  portEXIT_CRITICAL(&s_wifi_stats_lock);
  return associated;
}

board_wifi_stats_t board_wifi_stats(void) {
  portENTER_CRITICAL(&s_wifi_stats_lock);
  board_wifi_stats_t stats = s_wifi_stats;
  const bool associated = s_wifi_associated;
  portEXIT_CRITICAL(&s_wifi_stats_lock);
  wifi_ap_record_t ap;
  if (associated && esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
    stats.rssi = ap.rssi;
    stats.channel = ap.primary;
  }
  return stats;
}
#else
board_wifi_stats_t board_wifi_stats(void) {
  return (board_wifi_stats_t){.rssi = -127};
}
#endif
#if BOARD_HAS_DISPLAY
static bool s_frame_valid;
static char s_screen_device_id[16];
static recorder_ui_t s_recorder_ui;
static bool s_user_active;
static bool s_voice_visible;
static bool s_setup_visible;
static bool s_shade_actions_allowed;
static bool s_voice_tap;
static bool s_brightness_save_failed;
static bool s_wake_save_failed;
static voice_wifi_portal_t s_portal;
static _Atomic unsigned s_saved_brightness = SCREEN_BRIGHTNESS_LEVEL_COUNT;
static StaticSemaphore_t s_settings_lock_storage;
static SemaphoreHandle_t s_settings_lock;
#endif
static bool wifi_init_once(bool need_sta, bool need_ap);

static void wifi_event_handler(void *arg, esp_event_base_t base,
                               int32_t event_id, void *event_data) {
  (void)arg;
  if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
    ESP_LOGI(TAG, "Wi-Fi STA started");
  } else if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_CONNECTED) {
    /* Connection is usable only after DHCP reports an IP. */
#ifdef VOICE_BOARD_CORES3_LITE
    const uint32_t now = (uint32_t)(esp_timer_get_time() / 1000ULL);
    portENTER_CRITICAL(&s_wifi_stats_lock);
    s_wifi_associated = true;
    s_wifi_associated_ms = now;
    portEXIT_CRITICAL(&s_wifi_stats_lock);
#endif
  } else if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
    s_wifi_connected = false;
#ifdef VOICE_BOARD_CORES3_LITE
    const wifi_event_sta_disconnected_t *event = event_data;
    const uint32_t now = (uint32_t)(esp_timer_get_time() / 1000ULL);
    portENTER_CRITICAL(&s_wifi_stats_lock);
    s_wifi_associated = false;
    s_wifi_stats.disconnects++;
    s_wifi_stats.last_reason = event ? event->reason : 0;
    s_wifi_stats.last_disconnect_ms = now;
    portEXIT_CRITICAL(&s_wifi_stats_lock);
#endif
    ESP_LOGW(TAG, "Wi-Fi disconnected");
  } else if (base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
    const ip_event_got_ip_t *event = (const ip_event_got_ip_t *)event_data;
#ifdef VOICE_BOARD_CORES3_LITE
    const uint32_t now = (uint32_t)(esp_timer_get_time() / 1000ULL);
    portENTER_CRITICAL(&s_wifi_stats_lock);
    if (!s_wifi_connected && s_wifi_stats.attempts)
      s_wifi_stats.connect_ms = now - s_wifi_attempt_ms;
    portEXIT_CRITICAL(&s_wifi_stats_lock);
#endif
    s_wifi_connected = true;
    voice_diag_mark_ready(VOICE_DIAG_WIFI_READY, (uint32_t)(esp_timer_get_time() / 1000));
    ESP_LOGI(TAG, "Wi-Fi got IP: " IPSTR, IP2STR(&event->ip_info.ip));
#ifdef VOICE_BOARD_CORES3_LITE
  } else if (base == IP_EVENT && event_id == IP_EVENT_STA_LOST_IP) {
    s_wifi_connected = false;
    const uint32_t now = (uint32_t)(esp_timer_get_time() / 1000ULL);
    portENTER_CRITICAL(&s_wifi_stats_lock);
    if (s_wifi_associated) {
      s_wifi_associated_ms = now;
      s_wifi_attempt_ms = now;
    }
    portEXIT_CRITICAL(&s_wifi_stats_lock);
#endif
  }
}

static void wifi_manager(void *arg) {
  (void)arg;

  for (;;) {
#if BOARD_TOUCH_INPUT
    xSemaphoreTake(s_wifi_manager_lock, portMAX_DELAY);
    if (s_wifi_stopping) {
      xSemaphoreGive(s_wifi_manager_lock);
      vTaskDelete(NULL);
      return;
    }
#endif
    uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
#ifdef VOICE_BOARD_CORES3_LITE
    uint32_t associated_ms;
    bool associated = wifi_link_snapshot(&associated_ms);
    const bool waiting_dhcp = !s_wifi_connected &&
        voice_wifi_waiting_for_dhcp(associated, associated_ms, now_ms);
#else
    const bool waiting_dhcp = false;
#endif
    voice_wifi_setup_set_connected(&s_wifi_setup, s_wifi_connected, now_ms);
    if (!s_manual_setup && voice_wifi_setup_should_stop_ap(&s_wifi_setup)) {
      esp_err_t err = esp_wifi_set_mode(WIFI_MODE_STA);
      if (err == ESP_OK) {
        voice_wifi_setup_set_ap_active(&s_wifi_setup, false);
        ESP_LOGI(TAG, "Home Wi-Fi connected; setup AP stopped");
      } else {
        ESP_LOGE(TAG, "Failed to stop setup AP: %s", esp_err_to_name(err));
      }
    } else if ((s_manual_setup && !s_wifi_setup.ap_active) ||
               (BOARD_AUTO_SETUP_AP && !waiting_dhcp && voice_wifi_setup_should_start_ap(&s_wifi_setup, now_ms))) {
      esp_err_t err = esp_wifi_set_mode(WIFI_MODE_APSTA);
      if (err == ESP_OK) {
        voice_wifi_setup_set_ap_active(&s_wifi_setup, true);
        ESP_LOGI(TAG, "Setup AP started after Wi-Fi timeout: SSID=%s", s_setup_ssid);
        voice_config_httpd_setup_ap_started();
      } else {
        ESP_LOGE(TAG, "Failed to start setup AP: %s", esp_err_to_name(err));
      }
    }
    /* A scan owns the radio briefly; do not interrupt it with connect(). */
    if (!voice_config_httpd_wifi_scanning()) {
#ifdef VOICE_BOARD_CORES3_LITE
      const bool had_attempt = s_wifi_selector.current >= 0;
      associated = wifi_link_snapshot(&associated_ms);
      now_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
      int profile = voice_wifi_selector_tick_link(&s_wifi_selector, s_wifi_profiles,
          s_wifi_connected, associated, associated_ms, now_ms);
#else
      int profile = voice_wifi_selector_tick(&s_wifi_selector, s_wifi_profiles,
                                             s_wifi_connected, now_ms);
#endif
      if (profile >= 0) {
#ifdef VOICE_BOARD_CORES3_LITE
        if (had_attempt) (void)esp_wifi_disconnect();
        portENTER_CRITICAL(&s_wifi_stats_lock);
        s_wifi_associated = false;
        s_wifi_stats.attempts++;
        s_wifi_attempt_ms = now_ms;
        portEXIT_CRITICAL(&s_wifi_stats_lock);
#else
        (void)esp_wifi_disconnect();
#endif
        wifi_config_t sta = {0};
        memcpy(sta.sta.ssid, s_wifi_profiles[profile].ssid, strlen(s_wifi_profiles[profile].ssid));
        memcpy(sta.sta.password, s_wifi_profiles[profile].password, strlen(s_wifi_profiles[profile].password));
        sta.sta.threshold.authmode = s_wifi_profiles[profile].password[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
#ifdef VOICE_BOARD_CORES3_LITE
        sta.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;
        sta.sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;
#endif
        esp_err_t err = esp_wifi_set_config(WIFI_IF_STA, &sta);
        if (err == ESP_OK) err = esp_wifi_connect();
        ESP_LOGI(TAG, "Wi-Fi profile %d: connection attempt (%s)", profile + 1, esp_err_to_name(err));
      }
    } else {
      s_wifi_selector.started_ms = now_ms;
    }
#if BOARD_TOUCH_INPUT
    xSemaphoreGive(s_wifi_manager_lock);
#endif
    vTaskDelay(pdMS_TO_TICKS(500));
  }
}

static bool wifi_start_with_setup(const voice_wifi_profile_t *profiles) {
  bool configured = profiles && voice_wifi_first_profile(profiles) >= 0;
  memset(s_wifi_profiles, 0, sizeof(s_wifi_profiles));
  if (profiles) memcpy(s_wifi_profiles, profiles, sizeof(s_wifi_profiles));
  voice_wifi_selector_init(&s_wifi_selector);
  if (!wifi_init_once(true, true)) return false;
  /* The application owns credentials in NVS; switching profiles must not
   * rewrite the Wi-Fi driver's flash storage on every attempt. */
  if (esp_wifi_set_storage(WIFI_STORAGE_RAM) != ESP_OK) return false;
  if (esp_wifi_set_mode(WIFI_MODE_APSTA) != ESP_OK) return false;
  uint8_t mac[6];
  if (esp_wifi_get_mac(WIFI_IF_STA, mac) != ESP_OK ||
      !voice_wifi_setup_ssid(s_setup_ssid, sizeof(s_setup_ssid), mac)) return false;
  wifi_config_t ap = {0};
  strncpy((char *)ap.ap.ssid, s_setup_ssid, sizeof(ap.ap.ssid) - 1);
  ap.ap.ssid_len = (uint8_t)strlen(s_setup_ssid);
#ifdef VOICE_BOARD_CAPSULE
  // Only the physically selected setup session advertises this short-lived AP.
  ap.ap.authmode = WIFI_AUTH_WPA2_PSK;
  ap.ap.max_connection = 1;
  snprintf((char *)ap.ap.password, sizeof(ap.ap.password), "%08lx%08lx%08lx",
           (unsigned long)esp_random(), (unsigned long)esp_random(), (unsigned long)esp_random());
#else
  ap.ap.authmode = WIFI_AUTH_OPEN;
  ap.ap.max_connection = 4;
#endif
  /* Configure both interfaces before start; switch to STA-only before
   * broadcasting when saved credentials exist. */
  if (esp_wifi_set_config(WIFI_IF_AP, &ap) != ESP_OK) return false;
  if (configured && esp_wifi_set_mode(WIFI_MODE_STA) != ESP_OK) return false;
#ifdef VOICE_BOARD_CORES3_LITE
  if (esp_wifi_set_bandwidth(WIFI_IF_STA, WIFI_BW_HT20) != ESP_OK)
    ESP_LOGW(TAG, "Cannot limit station bandwidth to 20 MHz");
#endif
  s_wifi_started_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
  voice_wifi_setup_init(&s_wifi_setup, configured, s_wifi_started_ms);
  voice_wifi_setup_set_ap_active(&s_wifi_setup, !configured);
  s_wifi_connected = false;
  esp_err_t err = esp_wifi_start();
  if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return false;
#if BOARD_TOUCH_INPUT
  if (!s_wifi_manager_lock)
    s_wifi_manager_lock = xSemaphoreCreateMutexStatic(&s_wifi_manager_lock_storage);
  if (!s_wifi_manager_lock) return false;
#endif
  if (!s_wifi_manager_task &&
        xTaskCreate(wifi_manager, "wifi_manager", 4096, NULL, 4,
                    &s_wifi_manager_task) != pdPASS) return false;
  if (configured) {
    ESP_LOGI(TAG, "Wi-Fi STA started");
  } else {
#ifdef VOICE_BOARD_CAPSULE
    printf("Capsule setup (5 min) %s WPA2: %s\n", s_setup_ssid, (char *)ap.ap.password);
#endif
    ESP_LOGI(TAG, "Setup AP started: SSID=%s, IP=192.168.4.1", s_setup_ssid);
  }
  return true;
}

static bool wifi_init_once(bool need_sta, bool need_ap) {
  esp_err_t err = nvs_flash_init();
  if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    if (nvs_flash_erase() != ESP_OK) return false;
    err = nvs_flash_init();
  }
  if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
    ESP_LOGE(TAG, "NVS init failed: %s", esp_err_to_name(err));
    return false;
  }
  err = esp_netif_init();
  if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return false;
  err = esp_event_loop_create_default();
  if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return false;
  if (need_sta && !s_wifi_sta_netif) {
    s_wifi_sta_netif = esp_netif_create_default_wifi_sta();
    if (!s_wifi_sta_netif) return false;
  }
  if (need_ap && !s_wifi_ap_netif) {
    s_wifi_ap_netif = esp_netif_create_default_wifi_ap();
    if (!s_wifi_ap_netif) return false;
  }
  if (!s_wifi_initialized) {
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    if (esp_wifi_init(&init) != ESP_OK) return false;
    s_wifi_initialized = true;
  }
  if (!s_wifi_handlers_registered) {
    if (esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                   &wifi_event_handler, NULL) != ESP_OK ||
        esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP,
                                   &wifi_event_handler, NULL) != ESP_OK) {
      return false;
    }
#ifdef VOICE_BOARD_CORES3_LITE
    if (esp_event_handler_register(IP_EVENT, IP_EVENT_STA_LOST_IP,
                                   &wifi_event_handler, NULL) != ESP_OK) return false;
#endif
    s_wifi_handlers_registered = true;
  }
  return true;
}

#if BOARD_HAS_DISPLAY
void board_ui_init(void) {
  recorder_ui_init(&s_recorder_ui);
  s_settings_lock = xSemaphoreCreateMutexStatic(&s_settings_lock_storage);
}

uint8_t board_brightness_saved(void) {
  if (s_saved_brightness == SCREEN_BRIGHTNESS_LEVEL_COUNT) {
    unsigned expected = SCREEN_BRIGHTNESS_LEVEL_COUNT;
    unsigned level = voice_settings_load_brightness();
    (void)atomic_compare_exchange_strong(&s_saved_brightness, &expected, level);
  }
  return (uint8_t)s_saved_brightness;
}

esp_err_t board_brightness_save(uint8_t level) {
  if (!s_settings_lock) return ESP_ERR_INVALID_STATE;
  xSemaphoreTake(s_settings_lock, portMAX_DELAY);
  esp_err_t result = voice_settings_save_brightness(level);
  if (result == ESP_OK) {
    s_saved_brightness = level;
    board_panel_request_brightness(level);
  }
  xSemaphoreGive(s_settings_lock);
  return result;
}

#ifdef VOICE_BOARD_CORES3_LITE
static bool s_realtime_tap, s_realtime_available, s_realtime_automatic;
static bool s_realtime_stop_tap, s_audio_test_tap, s_audio_test_available;
static int s_realtime_state;
static bool s_volume_save_failed;
static uint8_t s_saved_volume = 101;
static uint8_t board_volume_saved(void) {
  if (s_saved_volume > 100) s_saved_volume = voice_settings_load_volume();
  return s_saved_volume;
}
bool board_ui_realtime_tap(void) { return s_realtime_tap; }
bool board_ui_realtime_stop_tap(void) { return s_realtime_stop_tap; }
bool board_ui_audio_test_tap(void) { return s_audio_test_tap; }
bool board_ui_realtime_touched(void) { return s_user_active; }
bool board_ui_realtime_eligible(void) {
  return !s_user_active && !s_recorder_ui.shade && !s_manual_setup;
}
void board_ui_realtime_status(int status, bool available, bool automatic) {
  if (status != 0 && status != 6) s_recorder_ui.shade = false;
  s_realtime_state = status;
  s_realtime_automatic = automatic;
  s_realtime_available = available;
}
#endif
bool board_ui_menu_open(void) { return s_recorder_ui.settings; }
bool board_ui_voice_key_allowed(void) { return recorder_ui_voice_key_allowed(&s_recorder_ui); }
bool board_ui_voice_touch_down(void) { return s_voice_tap; }

void board_ui_tick(bool can_open_settings, uint32_t now_ms) {
  recorder_ui_command_t command;
#ifdef VOICE_BOARD_CORES3_LITE
  s_voice_tap = false;
  s_realtime_tap = false;
  s_realtime_stop_tap = false;
  s_audio_test_tap = false;
  s_shade_actions_allowed = can_open_settings && s_realtime_state == 0;
  s_audio_test_available = can_open_settings && (s_realtime_state == 0 || s_realtime_state == 6);
  unsigned points;
  int x, y;
  if (!board_touch_read(&points, &x, &y)) return;
  s_user_active = points != 0;
  if (board_core_consume_wake_touch(points)) return;
  const recorder_touch_context_t context = {
    .interactive = board_panel_is_lit(),
    .voice_visible = s_voice_visible,
    .setup = s_setup_visible,
    .settings_allowed = s_shade_actions_allowed,
    .realtime_available = s_realtime_available || s_realtime_state == 6,
    .audio_test_available = s_audio_test_available,
    .realtime_active = s_realtime_state != 0,
    .realtime_standby = s_realtime_state == 6,
  };
  command = recorder_ui_touch(&s_recorder_ui, points, x, y, now_ms, context);
  /* The zero-debounce Core button driver sees one press edge for a completed
   * tap and a release on the next loop. Toggle dictation consumes the edges. */
  s_realtime_tap = command.kind == RECORDER_UI_REALTIME;
  s_realtime_stop_tap = command.kind == RECORDER_UI_REALTIME_STOP;
  s_audio_test_tap = command.kind == RECORDER_UI_AUDIO_TEST;
  s_voice_tap = command.kind == RECORDER_UI_VOICE_TAP;
#else
  bool key1 = hw_button_raw();
  bool key2 = board_setup_pressed();
  s_user_active = key1 || key2;
  command = recorder_ui_keys(&s_recorder_ui, key1, key2, now_ms, can_open_settings,
                             board_brightness_saved());
#endif
#ifdef VOICE_BOARD_CORES3_LITE
  if (command.kind == RECORDER_UI_VOLUME_PREVIEW) {
    s_volume_save_failed = false;
  } else if (command.kind == RECORDER_UI_VOLUME_SAVE) {
    const uint8_t saved = board_volume_saved();
    const esp_err_t result = command.level == saved ? ESP_OK :
        voice_settings_save_volume(command.level);
    s_volume_save_failed = result != ESP_OK;
    if (result == ESP_OK) {
      s_saved_volume = command.level;
      voice_volume_set(command.level);
    } else {
      ESP_LOGW(TAG, "Cannot save volume: %s", esp_err_to_name(result));
    }
  }
#endif
  if (command.kind == RECORDER_UI_WIFI_SETUP) {
    s_portal.active = true;
    s_portal.opened_ms = now_ms;
    s_manual_setup = true;
  } else if (command.kind == RECORDER_UI_WAKE_TOGGLE) {
    const esp_err_t result = voice_settings_toggle_wake();
    s_wake_save_failed = result != ESP_OK;
    if (s_wake_save_failed) ESP_LOGW(TAG, "Cannot save voice activation: %s", esp_err_to_name(result));
  } else if (command.kind == RECORDER_UI_BRIGHTNESS_REVERT) {
    board_panel_request_brightness(board_brightness_saved());
  } else if (command.kind == RECORDER_UI_BRIGHTNESS_PREVIEW) {
    s_brightness_save_failed = false;
    board_panel_request_brightness(command.level);
  } else if (command.kind == RECORDER_UI_BRIGHTNESS_SAVE) {
    const uint8_t saved_level = board_brightness_saved();
    esp_err_t result = command.level == saved_level ? ESP_OK : board_brightness_save(command.level);
    s_brightness_save_failed = result != ESP_OK;
    if (s_brightness_save_failed || command.level == saved_level)
      board_panel_request_brightness(board_brightness_saved());
    if (s_brightness_save_failed) ESP_LOGW(TAG, "Cannot save brightness: %s", esp_err_to_name(result));
  }
}

void board_power_tick(bool busy, bool foreground_active, uint32_t now_ms, uint32_t timeout_ms) {
  s_manual_setup = voice_wifi_portal_tick(&s_portal, false, busy, now_ms);
#if BOARD_TOUCH_INPUT
  s_core_sleep_busy = busy;
  board_power_idle_tick(foreground_active || s_manual_setup || s_recorder_ui.settings || voice_ota_busy(),
                        s_user_active, now_ms, timeout_ms);
  return;
#else
  (void)foreground_active;
  busy |= s_manual_setup || voice_wifi_search_grace(s_wifi_connected, s_wifi_started_ms, now_ms);
  busy |= connectivity_sleep_hold(s_wifi_started_ms, now_ms, s_wifi_setup.configured,
      s_wifi_connected && voice_tls_ready() && voice_gateway_health_status() == 200,
      s_wifi_setup.ap_active);
  busy |= voice_diag_delivery_busy() || voice_ota_busy();
  board_power_idle_tick(busy, s_user_active, now_ms, timeout_ms);
#endif
}

#if BOARD_TOUCH_INPUT
bool board_core_sleep_allowed(void) {
  return !s_core_sleep_busy && !s_manual_setup &&
      !voice_config_httpd_wifi_scanning() && !voice_diag_delivery_busy() &&
      !voice_ota_busy() && !voice_ota_boot_pending();
}
#endif

void board_prepare_deep_sleep(void) {
  if (s_audio_ready) {
    audio_capture_deinit();
    s_audio_ready = false;
  }
}

void board_stop_wifi_for_sleep(void) {
#if BOARD_TOUCH_INPUT
  /* Stop at an iteration boundary so the manager can't be suspended while
   * holding a Wi-Fi driver lock needed by esp_wifi_stop(). */
  if (s_wifi_manager_task) {
    xSemaphoreTake(s_wifi_manager_lock, portMAX_DELAY);
    s_wifi_stopping = true;
    xSemaphoreGive(s_wifi_manager_lock);
  }
#else
  if (s_wifi_manager_task) vTaskSuspend(s_wifi_manager_task);
#endif
  if (s_wifi_initialized) (void)esp_wifi_stop();
}

void board_display_set_device_id(const char *device_id) {
  snprintf(s_screen_device_id, sizeof(s_screen_device_id), "ID %s",
           device_id ? device_id : "");
  s_frame_valid = false;
}

void board_display_update(state_t state, uint32_t now_ms,
                                 screen_processing_phase_t processing_phase,
                                 screen_recording_timer_t recording_timer) {
  if (!board_panel_init()) return;
  screen_rotation_t rotation = board_panel_rotation();
  int backend_status = voice_gateway_health_status();
  bool diag_busy = voice_diag_delivery_busy();
  bool ota_busy = voice_ota_busy();
  bool ota_pending = voice_ota_boot_pending();
  unsigned wake_status = app_wake_status();
  unsigned ota_percent = voice_ota_percent();
  voice_diag_code_t error = state == STATE_ERROR ? voice_diag_last_error() : 0;
  wifi_mode_t mode = WIFI_MODE_NULL;
  bool setup = esp_wifi_get_mode(&mode) == ESP_OK &&
               (mode == WIFI_MODE_AP || mode == WIFI_MODE_APSTA);
  screen_ui_view_t view = screen_ui_view_with_network(state, processing_phase,
      s_wifi_connected, backend_status);
  if(state==STATE_IDLE && wake_status==1)
    view.hint="СКАЖИТЕ ЗАТЕЯ\nИЛИ КНОПКА";
  if(state==STATE_IDLE && wake_status>=2)
    view=(screen_ui_view_t){"СЛУШАЮ",wake_status==2 ? "ДОЖДИТЕСЬ РЕПЛИКИ" : "ГОВОРИТЕ",0x07E0,SCREEN_ICON_THINKING};
  if (state == STATE_IDLE && diag_busy)
    view = (screen_ui_view_t){"ОТЧЁТ", "ОТПРАВЛЯЮ\nДИАГНОСТИКУ", 0xF5A8,
                              SCREEN_ICON_THINKING};
  char ota_hint[48];
  if (state == STATE_IDLE && ota_busy) {
    snprintf(ota_hint, sizeof(ota_hint), "ПРОШИВКА %u%%\nНЕ ВЫКЛЮЧАЙТЕ", ota_percent);
    view = (screen_ui_view_t){"ОБНОВЛЯЮ", ota_hint, 0x07E0,
                              SCREEN_ICON_THINKING};
  }
  if (state == STATE_IDLE && ota_pending)
    view = (screen_ui_view_t){"ПРОВЕРЯЮ", "ПОСЛЕ ОБНОВЛЕНИЯ", 0xF5A8,
                              SCREEN_ICON_THINKING};
  if (state == STATE_ERROR)
    view.hint = voice_diag_error_hint(error);
  voice_offline_view_t offline = voice_offline_view(now_ms);
  if (offline.storage_error && state == STATE_ERROR) {
    view = (screen_ui_view_t){"ОШИБКА SD", "ЗАМЕТКА НЕ СОХРАНЕНА", 0xF50A, SCREEN_ICON_ERROR};
  }
  extern bool app_button_hold_mode(void);
  screen_render_model_t model={.view=view,.state=state,
    .backend_status=backend_status,.battery_percent=board_battery_percent(),
    .wifi=s_wifi_connected,.usb=board_usb_powered(),.charging=board_battery_charging(),
    .setup=setup && (state==STATE_IDLE || state==STATE_BOOT) && wake_status < 2,
    .hold_mode=app_button_hold_mode(),.wake_status=wake_status,
    .ssid=s_setup_ssid,.device_id=s_screen_device_id,.timer=recording_timer,.rotation=rotation};
  model.touch_input = BOARD_TOUCH_INPUT;
#ifdef VOICE_BOARD_CORES3_LITE
  model.realtime_state = s_realtime_state;
  model.realtime_automatic = s_realtime_automatic;
  model.realtime_available = s_realtime_available || s_realtime_state == 6;
  model.audio_test_available = s_audio_test_available;
  model.volume_percent = s_recorder_ui.touch == RECORDER_TOUCH_VOLUME ?
                         s_recorder_ui.volume_percent : board_volume_saved();
  model.volume_save_failed = s_volume_save_failed;
#endif
  model.offline = offline;
  model.touch_ready = (offline.card_ready || (backend_status != 0 && s_wifi_connected)) &&
      !diag_busy && !ota_busy && !ota_pending;
  model.settings_menu = s_recorder_ui.settings;
  model.shade = s_recorder_ui.shade;
  model.shade_actions_allowed = s_shade_actions_allowed;
  model.wake_enabled = BOARD_TOUCH_INPUT && voice_settings_wake_enabled();
  model.wake_save_failed = s_wake_save_failed;
  model.focus = s_recorder_ui.focus;
  model.brightness_level = s_recorder_ui.touch == RECORDER_TOUCH_SLIDER ?
                           s_recorder_ui.slider_level : board_brightness_saved();
  model.brightness_save_failed = s_brightness_save_failed;
  s_voice_visible = BOARD_TOUCH_INPUT && screen_ui_core_action(&model);
  s_setup_visible = model.setup;

  if (!board_panel_is_lit()) {
    s_frame_valid = false;
    return;
  }
  const int width = BOARD_TOUCH_INPUT ? SCREEN_W : screen_orientation_width(rotation);
  const int height = BOARD_TOUCH_INPUT ? SCREEN_H : screen_orientation_height(rotation);
  const int32_t key[] = {
    rotation, state, processing_phase, error, model.wifi, model.backend_status,
    model.battery_percent, model.usb, model.charging, model.setup, model.hold_mode,
    diag_busy, ota_busy, ota_pending, ota_percent, wake_status, model.touch_ready,
    model.settings_menu, model.shade, model.shade_actions_allowed, model.focus, model.brightness_level, model.brightness_save_failed,
    model.volume_percent, model.volume_save_failed,
    model.wake_enabled, model.wake_save_failed, model.realtime_state, model.realtime_available, model.realtime_automatic, model.audio_test_available,
    offline.card_ready, offline.just_saved, offline.storage_error, offline.delivery_blocked,
    offline.pending, recording_timer.warning,
  };
  static int32_t last_key[sizeof(key) / sizeof(*key)];
  static char last_timer[sizeof(recording_timer.text)];
  if (s_frame_valid && memcmp(key, last_key, sizeof(key)) == 0 &&
      memcmp(recording_timer.text, last_timer, sizeof(last_timer)) == 0) return;
  if (recorder_lvgl_render(&model, width, height)) {
    memcpy(last_key, key, sizeof(key));
    memcpy(last_timer, recording_timer.text, sizeof(last_timer));
    s_frame_valid = true;
  }
}

#endif
void board_log_memory(void) {
  uint32_t flash = 0;
  if (esp_flash_get_size(NULL, &flash) == ESP_OK) {
    ESP_LOGI(TAG, "Flash detected: %u bytes", (unsigned)flash);
  }
  ESP_LOGI(TAG, "PSRAM total: %u bytes", (unsigned)heap_caps_get_total_size(MALLOC_CAP_SPIRAM));
}

bool board_wifi_start(const voice_wifi_profile_t profiles[VOICE_WIFI_PROFILE_COUNT]) {
  if (!profiles || voice_wifi_first_profile(profiles) < 0) return false;
  return wifi_start_with_setup(profiles);
}

bool board_wifi_start_ap(void) {
  return wifi_start_with_setup(NULL);
}

uint32_t hw_clock_ms(void) {
  return (uint32_t)(esp_timer_get_time() / 1000ULL);
}

bool hw_report_error(const char *what) {
  ESP_LOGE(TAG, "hardware error: %s", what ? what : "(null)");
  return false;
}

#if BOARD_HAS_DISPLAY
static void ensure_audio(void) {
  if (s_audio_ready || !board_panel_is_ready()) return;
  const audio_capture_config_t cap = {
    .sample_rate = 16000, .bits_per_sample = 16, .channel_count = 1,
    .buffer_frame_size = 512, .queue_size = 8
  };
  const audio_playback_config_t play = {
    .sample_rate = 24000, .bits_per_sample = 16, .channel_count = 1,
    .buffer_frame_size = 512, .queue_size = 8
  };
  if (audio_capture_init(&cap) != ESP_OK ||
      audio_playback_init(&play) != ESP_OK) {
    ESP_LOGE(TAG, "audio init failed");
    return;
  }
  s_audio_ready = true;
}

void hw_audio_capture_start(void) {
  ensure_audio();
  (void)audio_capture_start();
}
void hw_audio_capture_stop(void) { (void)audio_capture_stop(); }
size_t hw_audio_capture_read(uint8_t *buf, size_t max_len) {
  return audio_capture_read(buf, max_len, 0);
}
void hw_audio_playback_start(const void *data, size_t size) {
  (void)data; (void)size;
  ensure_audio();
  (void)audio_playback_start();
}
void hw_audio_playback_stop(void) { (void)audio_playback_stop(); }
size_t hw_audio_playback_write(const uint8_t *buf, size_t size) {
  return audio_playback_write(buf, size, 1000) == ESP_OK ? size : 0;
}
bool hw_audio_playback_drained(void) {
  return audio_playback_get_buffer_level() == 0;
}


#endif
bool board_ip_ready(void) { return s_wifi_connected; }

bool board_network_ready(void) {
  return s_wifi_connected && voice_tls_ready();
}

#if BOARD_HAS_DISPLAY
bool board_local_self_test(void) {
  if (!board_panel_is_ready()) return false;
  ensure_audio();
  if (!s_audio_ready ||
      heap_caps_get_free_size(MALLOC_CAP_8BIT) < 32768 ||
      audio_capture_start() != ESP_OK) return false;
  uint8_t samples[256];
  size_t captured = 0;
  for (unsigned attempt = 0; attempt < 5 && !captured; ++attempt)
    captured = audio_capture_read(samples, sizeof(samples), 50);
  bool stopped = audio_capture_stop() == ESP_OK;
  if (BOARD_TOUCH_INPUT && captured && stopped)
    ESP_LOGI(TAG, "Microphone self-test captured %u bytes of PCM", (unsigned)captured);
  return captured > 0 && stopped;
}
#endif
