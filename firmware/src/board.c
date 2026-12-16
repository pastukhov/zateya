#include "voice_wake_ui.h"
#include "hardware.h"
#include "board.h"
#include "board_profile.h"
#include "audio_capture.h"
#include "audio_playback.h"
#include "screen_ui.h"
#include "screen_renderer.h"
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
#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "nvs_flash.h"
#include "esp_flash.h"
#include "esp_heap_caps.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = BOARD_NAME;
static bool s_audio_ready;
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
static uint16_t *s_screen;
static state_t s_screen_state = (state_t)-1;
#ifndef VOICE_BOARD_CORES3_LITE
static int s_screen_phase = -1;
#endif
static screen_processing_phase_t s_screen_processing_phase = SCREEN_PROCESSING_THINKING;
static bool s_screen_wifi;
static bool s_screen_setup;
static bool s_screen_diag_busy;
static bool s_screen_ota_busy;
static bool s_screen_ota_pending;
static unsigned s_screen_ota_percent;
static int s_screen_backend = -1;
static bool s_screen_timing_reported;
static char s_screen_device_id[16];
static bool wifi_init_once(bool need_sta, bool need_ap);

static void wifi_event_handler(void *arg, esp_event_base_t base,
                               int32_t event_id, void *event_data) {
  (void)arg;
  if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
    ESP_LOGI(TAG, "Wi-Fi STA started");
  } else if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_CONNECTED) {
    /* Connection is usable only after DHCP reports an IP. */
  } else if (base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
    s_wifi_connected = false;
    ESP_LOGW(TAG, "Wi-Fi disconnected");
  } else if (base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
    const ip_event_got_ip_t *event = (const ip_event_got_ip_t *)event_data;
    s_wifi_connected = true;
    voice_diag_mark_ready(VOICE_DIAG_WIFI_READY, (uint32_t)(esp_timer_get_time() / 1000));
    ESP_LOGI(TAG, "Wi-Fi got IP: " IPSTR, IP2STR(&event->ip_info.ip));
  }
}

static void wifi_manager(void *arg) {
  (void)arg;

  for (;;) {
    uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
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
               voice_wifi_setup_should_start_ap(&s_wifi_setup, now_ms)) {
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
      int profile = voice_wifi_selector_tick(&s_wifi_selector, s_wifi_profiles,
                                             s_wifi_connected, now_ms);
      if (profile >= 0) {
        (void)esp_wifi_disconnect();
        wifi_config_t sta = {0};
        memcpy(sta.sta.ssid, s_wifi_profiles[profile].ssid, strlen(s_wifi_profiles[profile].ssid));
        memcpy(sta.sta.password, s_wifi_profiles[profile].password, strlen(s_wifi_profiles[profile].password));
        sta.sta.threshold.authmode = s_wifi_profiles[profile].password[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
        esp_err_t err = esp_wifi_set_config(WIFI_IF_STA, &sta);
        if (err == ESP_OK) err = esp_wifi_connect();
        ESP_LOGI(TAG, "Wi-Fi profile %d: connection attempt (%s)", profile + 1, esp_err_to_name(err));
      }
    } else {
      s_wifi_selector.started_ms = now_ms;
    }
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
  ap.ap.authmode = WIFI_AUTH_OPEN;
  ap.ap.max_connection = 4;
  /* Configure both interfaces before start; switch to STA-only before
   * broadcasting when saved credentials exist. */
  if (esp_wifi_set_config(WIFI_IF_AP, &ap) != ESP_OK) return false;
  if (configured && esp_wifi_set_mode(WIFI_MODE_STA) != ESP_OK) return false;
  s_wifi_started_ms = (uint32_t)(esp_timer_get_time() / 1000ULL);
  voice_wifi_setup_init(&s_wifi_setup, configured, s_wifi_started_ms);
  voice_wifi_setup_set_ap_active(&s_wifi_setup, !configured);
  s_wifi_connected = false;
  esp_err_t err = esp_wifi_start();
  if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) return false;
  if (!s_wifi_manager_task &&
        xTaskCreate(wifi_manager, "wifi_manager", 4096, NULL, 4,
                    &s_wifi_manager_task) != pdPASS) return false;
  if (configured) {
    ESP_LOGI(TAG, "Wi-Fi STA started; setup AP will start after 60s if needed");
  } else {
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
    s_wifi_handlers_registered = true;
  }
  return true;
}

void board_power_tick(bool busy, bool foreground_active, uint32_t now_ms, uint32_t timeout_ms) {
  static voice_wifi_portal_t portal;
  bool setup_pressed = board_setup_pressed();
  if (BOARD_TOUCH_INPUT) {
    static bool setup_contact_blocked;
    setup_contact_blocked = setup_pressed && (busy || setup_contact_blocked);
    setup_pressed &= !setup_contact_blocked;
  }
  s_manual_setup = voice_wifi_portal_tick(&portal, setup_pressed, busy, now_ms);
  if (BOARD_TOUCH_INPUT) {
    board_power_idle_tick(foreground_active || s_manual_setup || voice_ota_busy(),
                          setup_pressed, now_ms, timeout_ms);
    return;
  }
  busy |= s_manual_setup || voice_wifi_search_grace(s_wifi_connected, s_wifi_started_ms, now_ms);
  busy |= connectivity_sleep_hold(s_wifi_started_ms, now_ms, s_wifi_setup.configured,
      s_wifi_connected && voice_tls_ready() && voice_gateway_health_status() == 200,
      s_wifi_setup.ap_active);
  busy |= voice_diag_delivery_busy() || voice_ota_busy();
  board_power_idle_tick(busy, setup_pressed, now_ms, timeout_ms);
}

void board_prepare_deep_sleep(void) {
  if (s_audio_ready) {
    audio_capture_deinit();
    s_audio_ready = false;
  }
}

void board_stop_wifi_for_sleep(void) {
  if (s_wifi_manager_task) vTaskSuspend(s_wifi_manager_task);
  if (s_wifi_initialized) (void)esp_wifi_stop();
}

void board_display_set_device_id(const char *device_id) {
  snprintf(s_screen_device_id, sizeof(s_screen_device_id), "ID %s",
           device_id ? device_id : "");
  s_screen_state = (state_t)-1;
}

void board_display_update(state_t state, uint32_t now_ms,
                                 screen_processing_phase_t processing_phase,
                                 screen_recording_timer_t recording_timer) {
  if (!board_panel_init()) return;
  screen_rotation_t rotation = board_panel_rotation();
  static screen_rotation_t previous_rotation;
  int phase = (int)(now_ms / 180U);
  int backend_status = voice_gateway_health_status();
  bool diag_busy = voice_diag_delivery_busy();
  bool ota_busy = voice_ota_busy();
  bool ota_pending = voice_ota_boot_pending();
  unsigned wake_status=app_wake_status();
  static unsigned previous_wake_status;
  static voice_diag_code_t previous_error;
  voice_diag_code_t error = state == STATE_ERROR ? voice_diag_last_error() : 0;
  unsigned ota_percent = voice_ota_percent();
  wifi_mode_t mode = WIFI_MODE_NULL;
  bool setup = esp_wifi_get_mode(&mode) == ESP_OK &&
               (mode == WIFI_MODE_AP || mode == WIFI_MODE_APSTA);
  bool unchanged = rotation == previous_rotation && state == s_screen_state &&
      processing_phase == s_screen_processing_phase &&
      s_wifi_connected == s_screen_wifi &&
      backend_status == s_screen_backend &&
      diag_busy == s_screen_diag_busy &&
      ota_busy == s_screen_ota_busy &&
      ota_pending == s_screen_ota_pending &&
      ota_percent == s_screen_ota_percent &&
      setup == s_screen_setup && wake_status == previous_wake_status &&
      error == previous_error;
#ifndef VOICE_BOARD_CORES3_LITE
  if (unchanged && phase == s_screen_phase) return;
#endif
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
  screen_render_model_t model={.view=view,.state=state,.phase=phase,
    .backend_status=backend_status,.battery_percent=board_battery_percent(),
    .wifi=s_wifi_connected,.usb=board_usb_powered(),.charging=board_battery_charging(),
    .setup=setup && (state==STATE_IDLE || state==STATE_BOOT) && wake_status < 2,
    .hold_mode=app_button_hold_mode(),.wake_status=wake_status,
    .ssid=s_setup_ssid,.device_id=s_screen_device_id,.timer=recording_timer,.rotation=rotation};
  model.touch_input = BOARD_TOUCH_INPUT;
  model.offline = offline;
  model.touch_ready = (offline.card_ready || (backend_status != 0 && s_wifi_connected)) &&
      !diag_busy && !ota_busy && !ota_pending;
#ifdef VOICE_BOARD_CORES3_LITE
  static screen_render_model_t previous_model;
  if (unchanged && !screen_core_live_content_changed(&previous_model, &model)) return;
#endif
  if (!s_screen) s_screen = heap_caps_malloc(SCREEN_W * SCREEN_H * sizeof(*s_screen), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
  if (!s_screen) s_screen = heap_caps_malloc(SCREEN_W * SCREEN_H * sizeof(*s_screen), MALLOC_CAP_8BIT);
  if (!s_screen) return;
  int width = BOARD_TOUCH_INPUT ? SCREEN_W : screen_orientation_width(rotation);
  int height = BOARD_TOUCH_INPUT ? SCREEN_H : screen_orientation_height(rotation);
  bool rendered = screen_render(s_screen, width, height, &model);
  int64_t render_start_us = esp_timer_get_time();
  if (!board_panel_draw(s_screen, rotation)) {
    s_screen_state = (state_t)-1;
    return;
  }
#ifdef VOICE_BOARD_CORES3_LITE
  board_panel_controls(rendered && screen_ui_core_action(&model),
                       rendered && screen_ui_core_settings(&model));
  if (!rendered) ESP_LOGW(TAG, "CoreS3 Lite screen text did not fit");
#else
  (void)rendered;
#endif
  previous_rotation = rotation;
  if (!s_screen_timing_reported) {
    ESP_LOGI(TAG, "status screen full-frame time: %lld ms",
             (long long)((esp_timer_get_time() - render_start_us) / 1000));
    s_screen_timing_reported = true;
  }
  s_screen_state = state;
  previous_wake_status = wake_status;
  previous_error = error;
#ifdef VOICE_BOARD_CORES3_LITE
  /* The cached live fields own no text. In particular ota_hint is local. */
  model.view.title = NULL;
  model.view.hint = NULL;
  model.ssid = NULL;
  model.device_id = NULL;
  previous_model = model;
#else
  s_screen_phase = phase;
#endif
  s_screen_processing_phase = processing_phase;
  s_screen_wifi = s_wifi_connected;
  s_screen_diag_busy = diag_busy;
  s_screen_ota_busy = ota_busy;
  s_screen_ota_pending = ota_pending;
  s_screen_ota_percent = ota_percent;
  s_screen_backend = backend_status;
  s_screen_setup = setup;
}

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


bool board_ip_ready(void) { return s_wifi_connected; }

bool board_network_ready(void) {
  return s_wifi_connected && voice_tls_ready();
}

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
