#if defined(ESP_PLATFORM) && defined(VOICE_BOARD_CAPSULE)
#include "audio_capture.h"
#include "board.h"
#include "board_capsule.h"
#include "capsule_recorder.h"
#include "capsule_light.h"
#include "voice_config_httpd.h"
#include "voice_gateway_health.h"
#include "voice_offline.h"
#include "voice_ota.h"
#include "voice_settings.h"

#include "esp_log.h"
#include "esp_mac.h"
#include "esp_ota_ops.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#define SAMPLE_RATE 16000U
#define MAX_PCM_BYTES (SAMPLE_RATE * 2U * (CAPSULE_RECORD_MAX_MS / 1000U))
#define INITIAL_CARD_WAIT_MS 3000U
#define CHUNK_BYTES 1024U
#define AUDIO_STALL_MS 1000U

static const char *TAG = "capsule";
static voice_settings_t settings;
static uint8_t pcm[CHUNK_BYTES];
static size_t recorded_bytes;
static uint32_t last_audio_ms;
static bool audio_ready;
static bool capture_gate_owned;

static uint32_t clock_ms(void) {
  return (uint32_t)(esp_timer_get_time() / 1000ULL);
}

static capsule_light_event_t light;
static uint32_t light_since;

static void indicate(capsule_light_event_t event) {
  light = event;
  light_since = clock_ms();
  capsule_light_rgb_t color = capsule_light_color(event, 0);
  board_capsule_rgb(color.r, color.g, color.b);
}

static bool connected(void) {
  return board_network_ready() && voice_gateway_health_status() == 200;
}

static void refresh_light(void) {
  static voice_offline_view_t previous;
  uint32_t now = clock_ms();
  voice_offline_view_t queue = voice_offline_view(now);
  if (queue.confirmations != previous.confirmations)
    indicate(CAPSULE_LIGHT_CONFIRMED);
  else if (queue.blocked_count > previous.blocked_count)
    indicate(CAPSULE_LIGHT_ERROR);
  else if (queue.uploads != previous.uploads)
    indicate(CAPSULE_LIGHT_SENDING);
  else if (light == CAPSULE_LIGHT_SENDING &&
           (!connected() || !queue.card_ready || now - light_since > 120000U))
    indicate(queue.card_ready ? CAPSULE_LIGHT_OFFLINE : CAPSULE_LIGHT_ERROR);
  else {
    capsule_light_rgb_t color = capsule_light_color(light, now - light_since);
    board_capsule_rgb(color.r, color.g, color.b);
  }
  previous = queue;
}

static void failure(void) {
  indicate(CAPSULE_LIGHT_ERROR);
  board_capsule_beep(450, 180);
}

static void network_task(void *unused) {
  (void)unused;
  if (board_wifi_start(settings.wifi)) {
    (void)voice_gateway_health_start(settings.gateway_url);
    voice_config_httpd_start(&settings);
  }
  vTaskDelete(NULL);
}

static bool start_capture(void) {
  if (!voice_ota_voice_begin()) return false;
  capture_gate_owned = true;
  voice_offline_set_foreground_busy(true);
  recorded_bytes = 0;
  if (!audio_ready || !voice_offline_available() || !voice_offline_begin())
    return false;

  /* Acknowledge the writable queue before starting the microphone, so the
   * readiness tone is not included in the saved recording. */
  board_capsule_beep(1400, 60);
  if (audio_capture_start() != ESP_OK)
    return false;
  indicate(CAPSULE_LIGHT_RECORDING);
  last_audio_ms = clock_ms();
  return true;
}

static bool capture_chunk(void) {
  size_t remaining = MAX_PCM_BYTES - recorded_bytes;
  size_t capacity = remaining < sizeof(pcm) ? remaining : sizeof(pcm);
  if (!capacity) return true;
  size_t length = audio_capture_read(pcm, capacity, 20);
  if (audio_capture_get_state() != AUDIO_CAPTURE_STATE_STARTED ||
      length > capacity || length % 2 != 0)
    return false;
  if (!length)
    return clock_ms() - last_audio_ms < AUDIO_STALL_MS;
  if (!voice_offline_append(pcm, length))
    return false;
  recorded_bytes += length;
  last_audio_ms = clock_ms();
  return true;
}

static void cancel_capture(void) {
  if (capture_gate_owned) {
    (void)audio_capture_stop();
    voice_offline_abort();
    voice_offline_set_foreground_busy(false);
  }
  ESP_LOGW(TAG, "Recording not saved");
  failure();
  if (capture_gate_owned) {
    voice_ota_voice_end();
    capture_gate_owned = false;
  }
}

static void finish_capture(void) {
  bool intact = audio_capture_stop() == ESP_OK;
  char id[VOICE_TURN_REQUEST_ID_CAPACITY];
  if (!intact || !capsule_pcm_long_enough(recorded_bytes) || !voice_offline_commit(false, id)) {
    cancel_capture();
    return;
  }
  /* Commit includes the durable queue write. Delivery can continue separately. */
  voice_offline_set_foreground_busy(false);
  ESP_LOGI(TAG, "Recording saved: %u PCM bytes", (unsigned)recorded_bytes);
  indicate(connected() ? CAPSULE_LIGHT_SENDING : CAPSULE_LIGHT_OFFLINE);
  board_capsule_beep(2100, 120);
  voice_ota_voice_end();
  capture_gate_owned = false;
}

void app_main(void) {
  /* K129's WAKE pulse powers the board. Assert HOLD before other startup I/O. */
  if (!board_capsule_init()) {
    ESP_LOGE(TAG, "Capsule board initialization failed");
    esp_ota_img_states_t state;
    const esp_partition_t *running = esp_ota_get_running_partition();
    if (running && esp_ota_get_state_partition(running, &state) == ESP_OK &&
        state == ESP_OTA_IMG_PENDING_VERIFY)
      esp_restart(); /* The bootloader will restore the previous slot. */
    return;
  }
  bool wake_pressed = board_capsule_pressed();
  if (voice_settings_load(&settings) != ESP_OK)
    ESP_LOGW(TAG, "Unable to load settings; recording locally");
  uint8_t mac[6];
  if (esp_read_mac(mac, ESP_MAC_WIFI_STA) == ESP_OK)
    voice_settings_set_device_id_from_mac(&settings, mac);

  const audio_capture_config_t config = {
      .sample_rate = SAMPLE_RATE,
      .bits_per_sample = 16,
      .channel_count = 1,
      .buffer_frame_size = 512,
      .queue_size = 8,
  };
  audio_ready = audio_capture_init(&config) == ESP_OK;
  if (!audio_ready)
    ESP_LOGE(TAG, "Microphone initialization failed");

  voice_offline_start(&settings);
  voice_offline_set_foreground_busy(false);

  /* Confirm a pending image locally before unlocking the voice/OTA gate.
   * The removable microSD and Wi-Fi may legitimately be absent at boot. */
  voice_ota_set_application_ready(audio_ready);
  (void)voice_ota_start(settings.gateway_url, settings.device_id, settings.device_token);
  do {
    voice_ota_confirm_boot();
    if (voice_ota_boot_pending()) vTaskDelay(pdMS_TO_TICKS(20));
  } while (voice_ota_boot_pending());
  voice_ota_voice_end();
  /* A held WAKE press can start the very first recording once the card has
   * mounted. Limit this startup grace period when the card is absent. */
  uint32_t card_wait_started = clock_ms();
  while (board_capsule_pressed() && !voice_offline_available() &&
         clock_ms() - card_wait_started < INITIAL_CARD_WAIT_MS) {
    wake_pressed = true;
    vTaskDelay(pdMS_TO_TICKS(20));
  }
  if (wake_pressed && !board_capsule_pressed()) failure();

  // No card at boot: require a second, deliberate press after the prompt.
  if (wake_pressed && board_capsule_pressed() && !voice_offline_available()) {
    failure();
    uint32_t prompt = clock_ms();
    while (board_capsule_pressed() && clock_ms() - prompt < 3000U)
      vTaskDelay(pdMS_TO_TICKS(20));
    if (!board_capsule_pressed()) {
      vTaskDelay(pdMS_TO_TICKS(100));
      while (!board_capsule_pressed() && clock_ms() - prompt < 3000U)
        vTaskDelay(pdMS_TO_TICKS(20));
      if (board_capsule_pressed() && !voice_offline_available() && board_wifi_start_ap()) {
        board_capsule_beep(1800, 250);
        voice_config_httpd_start(&settings);
        vTaskDelay(pdMS_TO_TICKS(300000));
        esp_restart();
      }
    }
  }
  if (xTaskCreate(network_task, "capsule_network", 6144, NULL, 3, NULL) != pdPASS)
    ESP_LOGW(TAG, "Network startup unavailable; recording locally");

  capsule_recorder_t recorder;
  capsule_recorder_init(&recorder, board_capsule_pressed(), clock_ms());
  bool failed = false;
  for (;;) {
    if (!recorder.recording) {
      refresh_light();
      capsule_recorder_set_toggle(&recorder, voice_settings_capsule_toggle());
    }
    const capsule_action_t action = capsule_recorder_tick(
        &recorder, board_capsule_pressed(), failed, clock_ms());
    failed = false;
    switch (action) {
      case CAPSULE_START:
        failed = !start_capture();
        break;
      case CAPSULE_FINISH:
        finish_capture();
        break;
      case CAPSULE_ABORT:
        cancel_capture();
        break;
      case CAPSULE_NONE:
        if (recorder.recording)
          failed = !capture_chunk();
        break;
    }
    /* I2S reads block briefly while streaming; yield between idle ticks. */
    if (!recorder.recording)
      vTaskDelay(pdMS_TO_TICKS(10));
    else
      taskYIELD();
  }
}
#endif
