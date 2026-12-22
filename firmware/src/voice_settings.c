#include "voice_settings.h"
#include "screen_brightness.h"
#include "voice_turn_client.h"

#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

static atomic_bool runtime_wake_enabled = true;
#ifdef VOICE_BOARD_CORES3_LITE
#define WAKE_NVS_KEY "server_wake"
#else
#define WAKE_NVS_KEY "wake_enabled"
#endif
static atomic_bool runtime_capsule_toggle = false;
#define VOLUME_DEFAULT_PERCENT 100u
#define VOLUME_NVS_KEY "speaker_volume"

bool voice_settings_capsule_toggle(void) { return atomic_load(&runtime_capsule_toggle); }

bool voice_settings_wake_enabled(void) { return atomic_load(&runtime_wake_enabled); }

#ifdef ESP_PLATFORM
#include "nvs.h"
#include "nvs_flash.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
static SemaphoreHandle_t settings_mutex;
static bool reset_pending;
#endif

#ifndef VOICE_WIFI_SSID
#define VOICE_WIFI_SSID ""
#endif
#ifndef VOICE_WIFI_PASSWORD
#define VOICE_WIFI_PASSWORD ""
#endif
#ifndef VOICE_GATEWAY_URL
#define VOICE_GATEWAY_URL "https://zateya.atitlan.keenetic.link"
#endif
#ifndef VOICE_DEVICE_TOKEN
#define VOICE_DEVICE_TOKEN ""
#endif

static void copy_field(char *dst, size_t cap, const char *src) {
  if (!dst || cap == 0) return;
  if (!src) src = "";
  strncpy(dst, src, cap - 1);
  dst[cap - 1] = '\0';
}

static void defaults(voice_settings_t *s) {
  memset(s, 0, sizeof(*s));
  copy_field(s->wifi[0].ssid, sizeof(s->wifi[0].ssid), VOICE_WIFI_SSID);
  copy_field(s->wifi[0].password, sizeof(s->wifi[0].password), VOICE_WIFI_PASSWORD);
  copy_field(s->gateway_url, sizeof(s->gateway_url), VOICE_GATEWAY_URL);
  copy_field(s->device_token, sizeof(s->device_token), VOICE_DEVICE_TOKEN);
  s->sleep_timeout_seconds = VOICE_SLEEP_DEFAULT_SECONDS;
  s->wake_enabled = true;
  s->wake_pause_ms = 3000;
  s->button_mode = VOICE_BUTTON_TOGGLE;
}

void voice_settings_factory_defaults(voice_settings_t *s) {
  if (!s) return;
  defaults(s);
  // Persist explicit empty values so compiled provisioning credentials stay cleared.
  memset(s->wifi, 0, sizeof(s->wifi));
  memset(s->gateway_url, 0, sizeof(s->gateway_url));
  memset(s->device_token, 0, sizeof(s->device_token));
}

voice_button_mode_t voice_settings_button_mode_from_stored(uint8_t value) {
  return value == VOICE_BUTTON_HOLD ? VOICE_BUTTON_HOLD : VOICE_BUTTON_TOGGLE;
}

bool voice_settings_parse_sleep_timeout(const char *value, uint32_t *seconds) {
  if (!value || !value[0] || !seconds) return false;
  uint32_t n = 0;
  for (const char *p = value; *p; ++p) {
    if (*p < '0' || *p > '9') return false;
    n = n * 10 + (uint32_t)(*p - '0');
    if (n > VOICE_SLEEP_MAX_SECONDS) return false;
  }
  if (n < VOICE_SLEEP_MIN_SECONDS) return false;
  *seconds = n;
  return true;
}

bool voice_settings_valid(const voice_settings_t *s) {
  if (!s || !voice_wifi_profiles_valid(s->wifi) || !s->device_id[0]) return false;
  const char *url = s->gateway_url;
  const char *host = NULL;
  if (strncmp(url, "https://", 8) == 0) host = url + 8;
  if (!host || !host[0]) return false;
  {
    if (!s->device_token[0]) return false;
    char upload_url[256];
    if (!voice_turn_build_upload_url(url, upload_url, sizeof(upload_url))) return false;
  }
  return true;
}

void voice_settings_set_device_id_from_mac(voice_settings_t *s,
                                           const uint8_t mac[6]) {
  if (!s || !mac) return;
  snprintf(s->device_id, sizeof(s->device_id), "%02x%02x%02x%02x%02x%02x",
           mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}

#ifdef ESP_PLATFORM
typedef struct { const char *key; char *value; size_t cap; } field_t;

esp_err_t voice_settings_load(voice_settings_t *s) {
  if (!s) return ESP_ERR_INVALID_ARG;
  if (!settings_mutex) settings_mutex = xSemaphoreCreateMutex();
  if (!settings_mutex) return ESP_ERR_NO_MEM;
  defaults(s);
  esp_err_t flash_err = nvs_flash_init();
  if (flash_err == ESP_ERR_NVS_NO_FREE_PAGES ||
      flash_err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    if (nvs_flash_erase() != ESP_OK) return flash_err;
    flash_err = nvs_flash_init();
  }
  if (flash_err != ESP_OK) return flash_err;
  nvs_handle_t h;
  esp_err_t err = nvs_open("hermes", NVS_READONLY, &h);
  if (err == ESP_ERR_NVS_NOT_FOUND) return ESP_OK;
  if (err != ESP_OK) return err;
  field_t fields[] = {
    {"wifi_ssid", s->wifi[0].ssid, sizeof(s->wifi[0].ssid)},
    {"wifi_password", s->wifi[0].password, sizeof(s->wifi[0].password)},
    {"wifi1_ssid", s->wifi[1].ssid, sizeof(s->wifi[1].ssid)},
    {"wifi1_password", s->wifi[1].password, sizeof(s->wifi[1].password)},
    {"wifi2_ssid", s->wifi[2].ssid, sizeof(s->wifi[2].ssid)},
    {"wifi2_password", s->wifi[2].password, sizeof(s->wifi[2].password)},
    {"wifi3_ssid", s->wifi[3].ssid, sizeof(s->wifi[3].ssid)},
    {"wifi3_password", s->wifi[3].password, sizeof(s->wifi[3].password)},
    {"wifi4_ssid", s->wifi[4].ssid, sizeof(s->wifi[4].ssid)},
    {"wifi4_password", s->wifi[4].password, sizeof(s->wifi[4].password)},
    {"gateway_url", s->gateway_url, sizeof(s->gateway_url)},
    {"device_id", s->device_id, sizeof(s->device_id)},
    {"device_token", s->device_token, sizeof(s->device_token)},
    {"request_id", s->request_id, sizeof(s->request_id)},
    {"turn_id", s->turn_id, sizeof(s->turn_id)},
  };
  for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); ++i) {
    size_t len = fields[i].cap;
    (void)nvs_get_str(h, fields[i].key, fields[i].value, &len);
  }
  uint8_t capsule_toggle = 0;
  (void)nvs_get_u8(h, "capsule_toggle", &capsule_toggle);
  atomic_store(&runtime_capsule_toggle, capsule_toggle == 1);
  uint8_t button_mode = VOICE_BUTTON_TOGGLE;
  (void)nvs_get_u8(h, "button_mode", &button_mode);
  s->button_mode = voice_settings_button_mode_from_stored(button_mode);
  uint8_t wake_enabled = 1;
  (void)nvs_get_u8(h, WAKE_NVS_KEY, &wake_enabled);
  s->wake_enabled = wake_enabled != 0;
  atomic_store(&runtime_wake_enabled, s->wake_enabled);
  uint32_t pause;
  if(nvs_get_u32(h,"wake_pause_ms",&pause)==ESP_OK && pause>=1000 && pause<=10000)
    s->wake_pause_ms=pause;
  uint32_t sleep_seconds;
  if (nvs_get_u32(h, "sleep_seconds", &sleep_seconds) == ESP_OK &&
      sleep_seconds >= VOICE_SLEEP_MIN_SECONDS && sleep_seconds <= VOICE_SLEEP_MAX_SECONDS)
    s->sleep_timeout_seconds = sleep_seconds;
  nvs_close(h);
  return ESP_OK;
}

static esp_err_t save_unlocked(const voice_settings_t *s, bool update_wake) {
  if (!s) return ESP_ERR_INVALID_ARG;
  nvs_handle_t h;
  esp_err_t err = nvs_open("hermes", NVS_READWRITE, &h);
  if (err != ESP_OK) return err;
  const struct { const char *key; const char *value; } fields[] = {
    {"wifi_ssid", s->wifi[0].ssid}, {"wifi_password", s->wifi[0].password},
    {"wifi1_ssid", s->wifi[1].ssid},
    {"wifi1_password", s->wifi[1].password},
    {"wifi2_ssid", s->wifi[2].ssid},
    {"wifi2_password", s->wifi[2].password},
    {"wifi3_ssid", s->wifi[3].ssid},
    {"wifi3_password", s->wifi[3].password},
    {"wifi4_ssid", s->wifi[4].ssid},
    {"wifi4_password", s->wifi[4].password},
    {"gateway_url", s->gateway_url}, {"device_id", s->device_id},
    {"device_token", s->device_token},
  };
  for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); ++i) {
    err = nvs_set_str(h, fields[i].key, fields[i].value);
    if (err != ESP_OK) break;
  }
  if (err == ESP_OK) err = nvs_set_u32(h, "sleep_seconds", s->sleep_timeout_seconds);
  if (err == ESP_OK) err = nvs_set_u32(h,"wake_pause_ms",s->wake_pause_ms);
  if (err == ESP_OK) err = nvs_set_u8(h,"button_mode",voice_settings_button_mode_from_stored((uint8_t)s->button_mode));
  if (err == ESP_OK && update_wake) err = nvs_set_u8(h, WAKE_NVS_KEY, s->wake_enabled);
  if (err == ESP_OK) err = nvs_commit(h);
  nvs_close(h);
  return err;
}
esp_err_t voice_settings_save(const voice_settings_t *s, bool update_wake) {
  if (!s) return ESP_ERR_INVALID_ARG;
  if (!settings_mutex) return ESP_ERR_INVALID_STATE;
  xSemaphoreTake(settings_mutex, portMAX_DELAY);
  esp_err_t err = reset_pending ? ESP_ERR_INVALID_STATE : save_unlocked(s, update_wake);
  if (err == ESP_OK && update_wake) atomic_store(&runtime_wake_enabled, s->wake_enabled);
  xSemaphoreGive(settings_mutex);
  return err;
}

static esp_err_t save_turn_ids_unlocked(const char *request_id, const char *turn_id) {
  nvs_handle_t h;
  esp_err_t err = nvs_open("hermes", NVS_READWRITE, &h);
  if (err != ESP_OK) return err;
  err = nvs_set_str(h, "request_id", request_id);
  if (err == ESP_OK) err = nvs_set_str(h, "turn_id", turn_id);
  if (err == ESP_OK) err = nvs_commit(h);
  nvs_close(h);
  return err;
}

esp_err_t voice_settings_save_turn_ids(const char *request_id, const char *turn_id) {
  if (!request_id || !turn_id) return ESP_ERR_INVALID_ARG;
  if (!settings_mutex) return ESP_ERR_INVALID_STATE;
  xSemaphoreTake(settings_mutex, portMAX_DELAY);
  esp_err_t err = reset_pending ? ESP_ERR_INVALID_STATE : save_turn_ids_unlocked(request_id, turn_id);
  xSemaphoreGive(settings_mutex);
  return err;
}

// Independent key: voice-worker snapshots must not overwrite a button change.
uint8_t voice_settings_load_brightness(void) {
  uint8_t level = 0;
  nvs_handle_t h;
  if (nvs_open("hermes", NVS_READONLY, &h) == ESP_OK) {
    (void)nvs_get_u8(h, "lcd_brightness", &level);
    nvs_close(h);
  }
  return level < SCREEN_BRIGHTNESS_LEVEL_COUNT ? level : 0;
}

// Keep volume independent of voice-worker configuration snapshots.
uint8_t voice_settings_load_volume(void) {
  uint8_t percent = VOLUME_DEFAULT_PERCENT;
  nvs_handle_t h;
  if (nvs_open("hermes", NVS_READONLY, &h) == ESP_OK) {
    if (nvs_get_u8(h, VOLUME_NVS_KEY, &percent) != ESP_OK)
      percent = VOLUME_DEFAULT_PERCENT;
    nvs_close(h);
  }
  return percent <= VOLUME_DEFAULT_PERCENT ? percent : VOLUME_DEFAULT_PERCENT;
}

static esp_err_t save_byte_unlocked(const char *key, uint8_t value) {
  nvs_handle_t h;
  esp_err_t err = nvs_open("hermes", NVS_READWRITE, &h);
  if (err != ESP_OK) return err;
  err = nvs_set_u8(h, key, value);
  if (err == ESP_OK) err = nvs_commit(h);
  nvs_close(h);
  return err;
}

esp_err_t voice_settings_save_capsule_toggle(bool toggle) {
  if (!settings_mutex) return ESP_ERR_INVALID_STATE;
  xSemaphoreTake(settings_mutex, portMAX_DELAY);
  esp_err_t err = reset_pending ? ESP_ERR_INVALID_STATE : save_byte_unlocked("capsule_toggle", toggle);
  if (err == ESP_OK) atomic_store(&runtime_capsule_toggle, toggle);
  xSemaphoreGive(settings_mutex);
  return err;
}

esp_err_t voice_settings_save_brightness(uint8_t level) {
  if (level >= SCREEN_BRIGHTNESS_LEVEL_COUNT) return ESP_ERR_INVALID_ARG;
  if (!settings_mutex) return ESP_ERR_INVALID_STATE;
  xSemaphoreTake(settings_mutex, portMAX_DELAY);
  esp_err_t err = reset_pending ? ESP_ERR_INVALID_STATE : save_byte_unlocked("lcd_brightness", level);
  xSemaphoreGive(settings_mutex);
  return err;
}

esp_err_t voice_settings_save_volume(uint8_t percent) {
  if (percent > VOLUME_DEFAULT_PERCENT) return ESP_ERR_INVALID_ARG;
  if (!settings_mutex) return ESP_ERR_INVALID_STATE;
  xSemaphoreTake(settings_mutex, portMAX_DELAY);
  esp_err_t err = reset_pending ? ESP_ERR_INVALID_STATE : save_byte_unlocked(VOLUME_NVS_KEY, percent);
  xSemaphoreGive(settings_mutex);
  return err;
}

esp_err_t voice_settings_toggle_wake(void) {
  if (!settings_mutex) return ESP_ERR_INVALID_STATE;
  xSemaphoreTake(settings_mutex, portMAX_DELAY);
  bool enabled = !voice_settings_wake_enabled();
  esp_err_t err = reset_pending ? ESP_ERR_INVALID_STATE : save_byte_unlocked(WAKE_NVS_KEY, enabled);
  if (err == ESP_OK) atomic_store(&runtime_wake_enabled, enabled);
  xSemaphoreGive(settings_mutex);
  return err;
}


esp_err_t voice_settings_reset(void) {
  if (!settings_mutex) return ESP_ERR_INVALID_STATE;
  voice_settings_t clean;
  voice_settings_factory_defaults(&clean);
  xSemaphoreTake(settings_mutex, portMAX_DELAY);
  esp_err_t err = save_unlocked(&clean, true);
  if (err == ESP_OK) {
    atomic_store(&runtime_wake_enabled, clean.wake_enabled);
    err = save_turn_ids_unlocked("", "");
  }
  if (err == ESP_OK) err = save_byte_unlocked("lcd_brightness", 0);
#ifdef VOICE_BOARD_CORES3_LITE
  if (err == ESP_OK) err = save_byte_unlocked(VOLUME_NVS_KEY, VOLUME_DEFAULT_PERCENT);
#endif
  if (err == ESP_OK) err = save_byte_unlocked("capsule_toggle", 0);
  if (err == ESP_OK) atomic_store(&runtime_capsule_toggle, false);
  // Block stale worker snapshots from restoring credentials before reboot.
  if (err == ESP_OK) reset_pending = true;
  xSemaphoreGive(settings_mutex);
  return err;
}
#else
static atomic_uchar runtime_volume = VOLUME_DEFAULT_PERCENT;
uint8_t voice_settings_load_brightness(void) { return 0; }
esp_err_t voice_settings_save_brightness(uint8_t level) { return level < SCREEN_BRIGHTNESS_LEVEL_COUNT ? ESP_OK : ESP_ERR_INVALID_ARG; }
uint8_t voice_settings_load_volume(void) { return atomic_load(&runtime_volume); }
esp_err_t voice_settings_save_volume(uint8_t percent) {
  if (percent > VOLUME_DEFAULT_PERCENT) return ESP_ERR_INVALID_ARG;
  atomic_store(&runtime_volume, percent);
  return ESP_OK;
}
esp_err_t voice_settings_save_capsule_toggle(bool toggle) { atomic_store(&runtime_capsule_toggle, toggle); return ESP_OK; }
esp_err_t voice_settings_reset(void) {
  atomic_store(&runtime_capsule_toggle, false);
  atomic_store(&runtime_volume, VOLUME_DEFAULT_PERCENT);
  return ESP_OK;
}
esp_err_t voice_settings_load(voice_settings_t *s) {
  if (!s) return ESP_ERR_INVALID_ARG;
  defaults(s);
  return ESP_OK;
}
esp_err_t voice_settings_save(const voice_settings_t *s, bool update_wake) {
  if (!s) return ESP_ERR_INVALID_ARG;
  if (update_wake) atomic_store(&runtime_wake_enabled, s->wake_enabled);
  return ESP_OK;
}
esp_err_t voice_settings_save_turn_ids(const char *request_id, const char *turn_id) {
  return request_id && turn_id ? ESP_OK : ESP_ERR_INVALID_ARG;
}
esp_err_t voice_settings_toggle_wake(void) {
  atomic_store(&runtime_wake_enabled, !voice_settings_wake_enabled());
  return ESP_OK;
}
#endif
