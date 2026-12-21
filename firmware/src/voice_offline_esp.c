#ifdef ESP_PLATFORM
#include "voice_offline.h"
#include "board_profile.h"

#if BOARD_HAS_SD
#include "board.h"
#include "voice_gateway_health.h"
#include "voice_offline_io.h"
#include "voice_offline_queue.h"
#include "voice_tls.h"

#include "cJSON.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

#define SD_PATH "/sdcard"
#define QUEUE_PATH SD_PATH "/ZATEYA"
#define REQUEST_TIMEOUT_MS 5000
#define CARD_RETRY_MS 5000
#define DELIVERY_RETRY_MS 15000
#define DELIVERY_POLL_MS 2000

static const char *TAG = "offline_notes";
static StaticSemaphore_t s_lock_storage;
static SemaphoreHandle_t s_lock;
static voice_offline_queue_t s_queue;
static bool s_mounted;
static bool s_writing;
static bool s_delivery_active;
static atomic_bool s_sleep_locked;
static unsigned s_readers;
static char s_recording_id[VOICE_OFFLINE_QUEUE_ID_SIZE];
static char s_foreground_id[VOICE_OFFLINE_QUEUE_ID_SIZE];
static _Atomic bool s_ready;
static _Atomic bool s_foreground_busy;
static _Atomic bool s_storage_error;
static _Atomic bool s_delivery_blocked;
static _Atomic unsigned s_pending;
static _Atomic uint32_t s_saved_at;
static _Atomic bool s_saved;
static _Atomic unsigned s_blocked_count;
static _Atomic unsigned s_confirmations;
static _Atomic unsigned s_uploads;
static char s_blocked[VOICE_OFFLINE_QUEUE_MAX_ENTRIES][VOICE_OFFLINE_QUEUE_ID_SIZE];

static bool s_configured;
static char s_gateway[sizeof(((voice_settings_t *)0)->gateway_url)];
static char s_device[sizeof(((voice_settings_t *)0)->device_id)];
static char s_auth[sizeof(((voice_settings_t *)0)->device_token) + sizeof("Bearer ")];

static uint32_t clock_ms(void) {
  return (uint32_t)(esp_timer_get_time() / 1000ULL);
}

static bool wait_lock(TickType_t timeout) {
  if (s_sleep_locked || !s_lock || xSemaphoreTake(s_lock, timeout) != pdTRUE)
    return false;
  if (!s_sleep_locked) return true;
  xSemaphoreGive(s_lock);
  return false;
}

bool voice_offline_sleep_lock(void) {
  if (!wait_lock(0)) return false;
  bool locked = voice_offline_io_pause(&s_sleep_locked, s_writing, s_readers,
                                       s_foreground_id[0] != '\0' || s_delivery_active);
  /* Leave the mutex available. Workers must reject new operations without
   * blocking while Wi-Fi and the remaining peripherals shut down. */
  xSemaphoreGive(s_lock);
  return locked;
}

void voice_offline_sleep_unlock(void) {
  s_sleep_locked = false;
}

static void refresh_count(void) {
  s_pending = voice_offline_queue_count(&s_queue);
}

static void set_delivery_blocked(const char *id, bool blocked) {
  unsigned i = 0;
  while (i < s_blocked_count && strcmp(s_blocked[i], id) != 0) ++i;
  if (blocked && i == s_blocked_count && i < VOICE_OFFLINE_QUEUE_MAX_ENTRIES) {
    memcpy(s_blocked[i], id, sizeof(s_blocked[i]));
    ++s_blocked_count;
  } else if (!blocked && i < s_blocked_count) {
    --s_blocked_count;
    if (i != s_blocked_count) memcpy(s_blocked[i], s_blocked[s_blocked_count], sizeof(s_blocked[i]));
  }
  s_delivery_blocked = s_blocked_count > 0;
}

static bool refresh_mount(void) {
  if (!wait_lock(portMAX_DELAY)) return false;
  if (s_readers || s_writing || s_foreground_id[0]) {
    xSemaphoreGive(s_lock);
    return s_ready;
  }
  if (s_mounted && !board_sd_present()) {
    s_ready = false;
    s_storage_error = s_pending > 0;
    if (!board_sd_unmount(SD_PATH)) {
      xSemaphoreGive(s_lock);
      return false;
    }
    s_mounted = false;
  }
  bool mounted_now = !s_mounted && board_sd_mount(SD_PATH);
  s_mounted |= mounted_now;
  if (s_mounted && !s_ready) {
    if (voice_offline_queue_init(&s_queue, QUEUE_PATH)) {
      s_blocked_count = 0;
      s_delivery_blocked = false;
      refresh_count();
      s_storage_error = false;
      s_ready = true;
      ESP_LOGI(TAG, "recovered %u queued notes", (unsigned)s_pending);
    } else {
      s_storage_error = true;
    }
  }
  xSemaphoreGive(s_lock);
  return s_ready;
}

static esp_http_client_handle_t make_request(const char *url, bool upload) {
  const esp_http_client_config_t config = {
    .url = url, .timeout_ms = REQUEST_TIMEOUT_MS,
    .method = upload ? HTTP_METHOD_POST : HTTP_METHOD_GET,
    .disable_auto_redirect = true,
  };
  esp_http_client_handle_t client = voice_tls_client_init(&config);
  if (!client) return NULL;
  if (esp_http_client_set_header(client, "Accept", "application/json") != ESP_OK ||
      esp_http_client_set_header(client, "X-Device-Id", s_device) != ESP_OK ||
      esp_http_client_set_header(client, "Authorization", s_auth) != ESP_OK) {
    esp_http_client_cleanup(client);
    return NULL;
  }
  return client;
}

static voice_offline_action_t lookup(const char *id) {
  char url[sizeof(s_gateway) + 72];
  const char *sep = s_gateway[strlen(s_gateway) - 1] == '/' ? "" : "/";
  int length = snprintf(url, sizeof(url), "%s%sapi/voice/requests/%s?receipt=1", s_gateway, sep, id);
  if (length <= 0 || (size_t)length >= sizeof(url)) return VOICE_OFFLINE_WAIT;
  esp_http_client_handle_t client = make_request(url, false);
  if (!client) return VOICE_OFFLINE_WAIT;
  voice_offline_action_t result = VOICE_OFFLINE_WAIT;
  if (esp_http_client_open(client, 0) == ESP_OK && esp_http_client_fetch_headers(client) >= 0) {
    int status_code = esp_http_client_get_status_code(client);
    if (status_code != 200) {
      result = voice_offline_status_action(status_code, true, NULL, false, false);
    } else {
      char buffer[384];
      int got = esp_http_client_read_response(client, buffer, sizeof(buffer) - 1);
      if (got > 0 && got < (int)sizeof(buffer) - 1 && esp_http_client_is_complete_data_received(client)) {
        buffer[got] = '\0';
        cJSON *body = cJSON_ParseWithOpts(buffer, NULL, true);
        const cJSON *status = cJSON_GetObjectItemCaseSensitive(body, "status");
        const cJSON *processed = cJSON_GetObjectItemCaseSensitive(body, "processed");
        const cJSON *saved = cJSON_GetObjectItemCaseSensitive(body, "note_saved");
        if (cJSON_IsString(status))
          result = voice_offline_status_action(status_code, true, status->valuestring,
                                               cJSON_IsTrue(processed), cJSON_IsTrue(saved));
        cJSON_Delete(body);
      }
    }
  }
  esp_http_client_cleanup(client);
  return result;
}

typedef struct {
  bool foreground;
  volatile bool *cancel;
} upload_control_t;

static bool upload_cancelled(void *context) {
  const upload_control_t *control = context;
  return s_sleep_locked ||
      (control->foreground ? control->cancel && *control->cancel : s_foreground_busy);
}

static FILE *open_payload(const char *id, size_t *size, upload_control_t *control) {
  if (!wait_lock(portMAX_DELAY)) return NULL;
  voice_offline_queue_entry_t entry = {0};
  if (s_ready) {
    for (unsigned i = 0; i < s_queue.entry_count; ++i) {
      if (strcmp(s_queue.entries[i].id, id) == 0) {
        entry = s_queue.entries[i];
        ++s_readers;
        break;
      }
    }
  }
  xSemaphoreGive(s_lock);
  if (!entry.id[0]) return NULL;
  /* Integrity checking may read the entire note. Keep the queue lock free so
   * the recorder can open a different staging file without waiting for it. */
  FILE *file = voice_offline_queue_open_entry(&s_queue, &entry, upload_cancelled, control);
  if (file) *size = entry.pcm_bytes;
  if (!file) {
    xSemaphoreTake(s_lock, portMAX_DELAY);
    --s_readers;
    xSemaphoreGive(s_lock);
  }
  return file;
}

static void close_payload(FILE *file) {
  fclose(file);
  xSemaphoreTake(s_lock, portMAX_DELAY);
  --s_readers;
  xSemaphoreGive(s_lock);
}

static int upload(const char *id, bool foreground, volatile bool *cancel) {
  upload_control_t control = {.foreground = foreground, .cancel = cancel};
  if (upload_cancelled(&control)) return 0;
  size_t size = 0;
  FILE *file = open_payload(id, &size, &control);
  if (!file) {
    if (!upload_cancelled(&control)) s_storage_error = true;
    return 0;
  }
  char url[sizeof(s_gateway) + 24];
  int status = 0;
  if (!upload_cancelled(&control) &&
      voice_turn_build_upload_url(s_gateway, url, sizeof(url))) {
    esp_http_client_handle_t client = make_request(url, true);
    if (client) {
      bool started = esp_http_client_set_header(client, "X-Request-Id", id) == ESP_OK &&
          esp_http_client_set_header(client, "Content-Type", "audio/L16") == ESP_OK &&
          esp_http_client_set_header(client, "X-Sample-Rate", "16000") == ESP_OK &&
          esp_http_client_set_header(client, "X-Channels", "1") == ESP_OK &&
          esp_http_client_set_header(client, "X-Sample-Format", "s16le") == ESP_OK &&
          esp_http_client_open(client, (int)size) == ESP_OK;
      uint8_t bytes[2048];
      size_t remaining = size;
      while (started && remaining && !upload_cancelled(&control)) {
        size_t wanted = remaining < sizeof(bytes) ? remaining : sizeof(bytes);
        size_t got = fread(bytes, 1, wanted, file);
        if (got != wanted) {
          s_storage_error = true;
          break;
        }
        size_t sent = 0;
        while (sent < got && !upload_cancelled(&control)) {
          int n = esp_http_client_write(client, (const char *)bytes + sent, got - sent);
          if (n <= 0) break;
          sent += (size_t)n;
        }
        if (sent != got) break;
        remaining -= sent;
        taskYIELD();
      }
      if (started && remaining == 0 && esp_http_client_fetch_headers(client) >= 0)
        status = esp_http_client_get_status_code(client);
      esp_http_client_cleanup(client);
    }
  }
  close_payload(file);
  return status;
}

static bool take_candidate(const char *after_id, voice_offline_queue_entry_t *entry) {
  if (!wait_lock(portMAX_DELAY)) return false;
  bool selected = s_ready && !s_writing && voice_offline_queue_pick(&s_queue, after_id, entry) &&
                  strcmp(s_foreground_id, entry->id) != 0;
#ifdef VOICE_BOARD_CAPSULE
  /* Continue past failed receipts so a fresh recording need not wait for
   * another full retry cycle. Recheck failures when no fresh work remains. */
  if (selected && s_blocked_count < s_queue.entry_count) {
    for (unsigned n = 0; n < s_blocked_count; ++n) {
      unsigned i = 0;
      while (i < s_blocked_count && strcmp(s_blocked[i], entry->id)) ++i;
      if (i == s_blocked_count) break;
      voice_offline_queue_pick(&s_queue, entry->id, entry);
    }
  }
#endif
  if (selected) s_delivery_active = true;
  xSemaphoreGive(s_lock);
  return selected;
}

static bool delivery_available(void) {
  return s_configured && board_network_ready() && voice_gateway_health_status() == 200;
}

static uint32_t deliver(const char *id) {
  voice_offline_action_t action = lookup(id);
  if (s_foreground_busy) return DELIVERY_POLL_MS;
  int posted = 0;
  if (action == VOICE_OFFLINE_UPLOAD) {
    ++s_uploads;
    posted = upload(id, false, NULL);
  }
  if (!wait_lock(portMAX_DELAY)) return DELIVERY_RETRY_MS;
  if (action == VOICE_OFFLINE_REMOVE) {
    if (voice_offline_queue_remove(&s_queue, id)) {
      set_delivery_blocked(id, false);
      refresh_count();
      ++s_confirmations;
      ESP_LOGI(TAG, "server confirmed processing, %u queued", (unsigned)s_pending);
    } else {
      s_storage_error = true;
    }
  } else if (action == VOICE_OFFLINE_RETAIN || posted == 400 || posted == 401 ||
             posted == 403 || posted == 409 || posted == 413 || posted == 422) {
    set_delivery_blocked(id, true);
  }
  xSemaphoreGive(s_lock);
  if (action == VOICE_OFFLINE_RETAIN || (action == VOICE_OFFLINE_UPLOAD && posted != 202))
    return DELIVERY_RETRY_MS;
  return DELIVERY_POLL_MS;
}

static void delivery_worker(void *arg) {
  (void)arg;
  char cursor[VOICE_OFFLINE_QUEUE_ID_SIZE] = "";
  uint32_t next_mount = 0;
  uint32_t next_delivery = 0;
#ifdef VOICE_BOARD_CAPSULE
  unsigned previous_pending = 0;
#endif
  for (;;) {
    uint32_t now = clock_ms();
    if ((!s_foreground_busy || !s_ready) && (int32_t)(now - next_mount) >= 0) {
      (void)refresh_mount();
      next_mount = clock_ms() + CARD_RETRY_MS;
    }
    if (!s_foreground_busy && !s_sleep_locked) {
      voice_offline_queue_entry_t entry;
#ifdef VOICE_BOARD_CAPSULE
      if (s_pending > previous_pending) next_delivery = now;
      previous_pending = s_pending;
#endif
      if ((int32_t)(now - next_delivery) >= 0 && s_pending && delivery_available() &&
          take_candidate(cursor, &entry)) {
        memcpy(cursor, entry.id, sizeof(cursor));
        uint32_t delay = deliver(entry.id);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_delivery_active = false;
        xSemaphoreGive(s_lock);
#ifdef VOICE_BOARD_CAPSULE
        if (s_pending && s_pending == s_blocked_count) delay = 300000U;
        else if (delay == DELIVERY_RETRY_MS && s_blocked_count) delay = DELIVERY_POLL_MS;
#endif
        next_delivery = clock_ms() + delay;
      }
    }
    vTaskDelay(pdMS_TO_TICKS(200));
  }
}

void voice_offline_start(const voice_settings_t *settings) {
  s_foreground_busy = true;
  s_lock = xSemaphoreCreateMutexStatic(&s_lock_storage);
  if (!s_lock) return;
  if (voice_settings_valid(settings)) {
    strlcpy(s_gateway, settings->gateway_url, sizeof(s_gateway));
    strlcpy(s_device, settings->device_id, sizeof(s_device));
    snprintf(s_auth, sizeof(s_auth), "Bearer %s", settings->device_token);
    s_configured = true;
  }
  if (xTaskCreate(delivery_worker, "offline_notes", 8192, NULL, tskIDLE_PRIORITY + 1, NULL) != pdPASS)
    ESP_LOGE(TAG, "could not start offline queue worker");
}

bool voice_offline_available(void) { return s_ready; }
voice_offline_view_t voice_offline_view(uint32_t now_ms) {
  return (voice_offline_view_t){
    .card_ready = s_ready, .just_saved = s_saved && now_ms - s_saved_at < 3200,
    .storage_error = s_storage_error, .delivery_blocked = s_delivery_blocked,
    .pending = s_pending, .blocked_count = s_blocked_count,
    .confirmations = s_confirmations, .uploads = s_uploads,
  };
}
void voice_offline_set_foreground_busy(bool busy) { s_foreground_busy = busy; }

bool voice_offline_begin(void) {
  uint8_t random[16];
  esp_fill_random(random, sizeof(random));
  if (!wait_lock(pdMS_TO_TICKS(100))) {
    s_storage_error = true;
    return false;
  }
  s_saved = false;
  bool started = s_ready && !s_writing &&
      voice_turn_format_uuid(random, s_recording_id, sizeof(s_recording_id)) &&
      voice_offline_queue_begin(&s_queue, s_recording_id);
  s_storage_error = !started;
  s_writing = started;
  xSemaphoreGive(s_lock);
  return started;
}

bool voice_offline_append(const void *pcm, size_t size) {
  if (!wait_lock(pdMS_TO_TICKS(100))) {
    s_storage_error = true;
    return false;
  }
  bool ok = s_writing && voice_offline_queue_append(&s_queue, pcm, size);
  if (!ok) s_storage_error = true;
  xSemaphoreGive(s_lock);
  return ok;
}

bool voice_offline_commit(bool foreground, char request_id[VOICE_TURN_REQUEST_ID_CAPACITY]) {
  if (!wait_lock(pdMS_TO_TICKS(100))) {
    s_storage_error = true;
    return false;
  }
  bool ok = s_writing && voice_offline_queue_commit(&s_queue);
  if (ok) {
    memcpy(request_id, s_recording_id, sizeof(s_recording_id));
    if (foreground) memcpy(s_foreground_id, request_id, sizeof(s_foreground_id));
    refresh_count();
    s_saved_at = clock_ms();
    s_saved = true;
    ESP_LOGI(TAG, "note synchronized to SD, %u queued", (unsigned)s_pending);
  } else {
    voice_offline_queue_abort(&s_queue);
    s_storage_error = true;
  }
  s_recording_id[0] = '\0';
  s_writing = false;
  xSemaphoreGive(s_lock);
  return ok;
}

void voice_offline_abort(void) {
  if (!wait_lock(portMAX_DELAY)) return;
  if (s_writing) {
    voice_offline_queue_abort(&s_queue);
    s_writing = false;
    s_recording_id[0] = '\0';
  }
  xSemaphoreGive(s_lock);
}

bool voice_offline_submit_foreground(const char *request_id, volatile bool *cancel) {
  return delivery_available() && upload(request_id, true, cancel) == 202;
}

void voice_offline_release_foreground(void) {
  if (!wait_lock(portMAX_DELAY)) return;
  s_foreground_id[0] = '\0';
  xSemaphoreGive(s_lock);
}
#else
bool voice_offline_sleep_lock(void) { return true; }
void voice_offline_sleep_unlock(void) {}
void voice_offline_start(const voice_settings_t *settings) { (void)settings; }
bool voice_offline_available(void) { return false; }
voice_offline_view_t voice_offline_view(uint32_t now_ms) { (void)now_ms; return (voice_offline_view_t){0}; }
void voice_offline_set_foreground_busy(bool busy) { (void)busy; }
bool voice_offline_begin(void) { return false; }
bool voice_offline_append(const void *pcm, size_t size) { (void)pcm; (void)size; return false; }
bool voice_offline_commit(bool foreground, char request_id[VOICE_TURN_REQUEST_ID_CAPACITY]) {
  (void)foreground; (void)request_id; return false;
}
void voice_offline_abort(void) {}
bool voice_offline_submit_foreground(const char *request_id, volatile bool *cancel) {
  (void)request_id; (void)cancel; return false;
}
void voice_offline_release_foreground(void) {}
#endif
#endif
