#include "board_capsule.h"
#include "board_profile.h"
#include "audio_capture.h"

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "driver/rmt_tx.h"
#include "driver/rmt_encoder.h"
#include "driver/sdspi_host.h"
#include "driver/spi_common.h"
#include "driver/usb_serial_jtag.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_vfs_fat.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdmmc_cmd.h"

#include <stdlib.h>
#include <string.h>

static const char *TAG = "board_capsule";
static sdmmc_card_t *s_card;
static char *s_mount_path;
static bool s_bus_ready;
static bool s_buzzer_ready;

static rmt_channel_handle_t s_rgb_channel;
static rmt_encoder_handle_t s_rgb_encoder;
static bool s_rgb_ready;
static bool s_rgb_cached;
static uint32_t s_rgb_color;

void board_capsule_rgb(uint8_t r, uint8_t g, uint8_t b) {
  if (!s_rgb_ready) return;
  uint32_t color = ((uint32_t)g << 16) | ((uint32_t)r << 8) | b;
  if (s_rgb_cached && s_rgb_color == color) return;

  /* StampS3's addressable LED consumes GRB, MSB first. At 10 MHz,
   * one RMT tick is 100 ns; the final 80 us low pulse latches the color. */
  rmt_symbol_word_t symbols[25];
  for (unsigned i = 0; i < 24; ++i) {
    bool bit = (color >> (23 - i)) & 1;
    symbols[i] = (rmt_symbol_word_t){
      .level0 = 1, .duration0 = bit ? 8 : 3,
      .level1 = 0, .duration1 = bit ? 4 : 9,
    };
  }
  symbols[24] = (rmt_symbol_word_t){
    .level0 = 0, .duration0 = 400, .level1 = 0, .duration1 = 400,
  };
  const rmt_transmit_config_t config = {.loop_count = 0};
  if (rmt_transmit(s_rgb_channel, s_rgb_encoder, symbols, sizeof(symbols), &config) != ESP_OK)
    return;
  /* The encoder reads the stack buffer asynchronously; wait before returning. */
  if (rmt_tx_wait_all_done(s_rgb_channel, -1) == ESP_OK) {
    s_rgb_cached = true;
    s_rgb_color = color;
  }
}

static void rgb_init(void) {
  const rmt_tx_channel_config_t channel = {
    .gpio_num = CAPSULE_RGB_GPIO,
    .clk_src = RMT_CLK_SRC_DEFAULT,
    .resolution_hz = 10000000,
    .mem_block_symbols = 64,
    .trans_queue_depth = 1,
  };
  const rmt_copy_encoder_config_t encoder = {0};
  if (rmt_new_tx_channel(&channel, &s_rgb_channel) == ESP_OK &&
      rmt_new_copy_encoder(&encoder, &s_rgb_encoder) == ESP_OK &&
      rmt_enable(s_rgb_channel) == ESP_OK) {
    s_rgb_ready = true;
    board_capsule_rgb(0, 0, 0);
    return;
  }
  if (s_rgb_encoder) rmt_del_encoder(s_rgb_encoder);
  if (s_rgb_channel) rmt_del_channel(s_rgb_channel);
  s_rgb_encoder = NULL;
  s_rgb_channel = NULL;
  ESP_LOGW(TAG, "RGB initialization failed");
}

bool board_capsule_init(void) {
  /* Preload the output latch before enabling the output to avoid a low pulse. */
  if (gpio_set_level(CAPSULE_HOLD_GPIO, CAPSULE_HOLD_LEVEL) != ESP_OK ||
      gpio_set_direction(CAPSULE_HOLD_GPIO, GPIO_MODE_OUTPUT) != ESP_OK) return false;

  /* S1 grounds WAKE; D15 and R6 couple it to GPIO42, pulled high at rest. */
  const gpio_config_t wake = {
    .pin_bit_mask = 1ULL << CAPSULE_WAKE_GPIO,
    .mode = GPIO_MODE_INPUT,
    .pull_up_en = GPIO_PULLUP_ENABLE,
    .pull_down_en = GPIO_PULLDOWN_DISABLE,
    .intr_type = GPIO_INTR_DISABLE,
  };
  if (gpio_config(&wake) != ESP_OK) return false;

  const ledc_timer_config_t timer = {
    .speed_mode = LEDC_LOW_SPEED_MODE,
    .duty_resolution = LEDC_TIMER_10_BIT,
    .timer_num = LEDC_TIMER_0,
    .freq_hz = 2000,
    .clk_cfg = LEDC_AUTO_CLK,
  };
  const ledc_channel_config_t channel = {
    .gpio_num = CAPSULE_BUZZER_GPIO,
    .speed_mode = LEDC_LOW_SPEED_MODE,
    .channel = LEDC_CHANNEL_0,
    .intr_type = LEDC_INTR_DISABLE,
    .timer_sel = LEDC_TIMER_0,
    .duty = 0,
    .hpoint = 0,
  };
  s_buzzer_ready = ledc_timer_config(&timer) == ESP_OK &&
                   ledc_channel_config(&channel) == ESP_OK;
  rgb_init();
  return s_buzzer_ready;
}

bool board_capsule_pressed(void) {
  return gpio_get_level(CAPSULE_WAKE_GPIO) == CAPSULE_WAKE_PRESSED_LEVEL;
}

bool board_usb_powered(void) {
  /* USB Serial/JTAG reports a live USB host. A charge-only cable cannot
   * establish this signal and therefore never qualifies for OTA. */
  return usb_serial_jtag_is_connected();
}

bool board_local_self_test(void) {
  if (!s_buzzer_ready || heap_caps_get_free_size(MALLOC_CAP_8BIT) < 32768 ||
      audio_capture_start() != ESP_OK) return false;
  uint8_t samples[256];
  size_t captured = 0;
  for (unsigned attempt = 0; attempt < 5 && !captured; ++attempt)
    captured = audio_capture_read(samples, sizeof(samples), 50);
  bool stopped = audio_capture_stop() == ESP_OK;
  return captured > 0 && stopped;
}

void board_capsule_beep(unsigned hz, unsigned ms) {
  if (!s_buzzer_ready || !hz || !ms) return;
  if (ledc_set_freq(LEDC_LOW_SPEED_MODE, LEDC_TIMER_0, hz) != ESP_OK) return;
  if (ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, 512) != ESP_OK ||
      ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0) != ESP_OK) return;
  TickType_t duration = pdMS_TO_TICKS(ms);
  vTaskDelay(duration ? duration : 1);
  ledc_stop(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, 0);
}

static void release_bus(void) {
  if (s_bus_ready && spi_bus_free(SPI2_HOST) == ESP_OK) s_bus_ready = false;
}

bool board_sd_mount(const char *mount_path) {
  if (!mount_path || !mount_path[0]) return false;
  if (s_card) return strcmp(s_mount_path, mount_path) == 0;
  char *path = strdup(mount_path);
  if (!path) return false;

  sdmmc_host_t host = SDSPI_HOST_DEFAULT();
  host.slot = SPI2_HOST;
  const spi_bus_config_t bus = {
    .mosi_io_num = CAPSULE_SD_MOSI_GPIO,
    .miso_io_num = CAPSULE_SD_MISO_GPIO,
    .sclk_io_num = CAPSULE_SD_CLK_GPIO,
    .quadwp_io_num = -1,
    .quadhd_io_num = -1,
    .max_transfer_sz = 4096,
  };
  if (!s_bus_ready) {
    if (spi_bus_initialize(SPI2_HOST, &bus, SPI_DMA_CH_AUTO) != ESP_OK) {
      free(path);
      return false;
    }
    s_bus_ready = true;
  }
  sdspi_device_config_t dev = SDSPI_DEVICE_CONFIG_DEFAULT();
  dev.host_id = SPI2_HOST;
  dev.gpio_cs = CAPSULE_SD_CS_GPIO;
  const esp_vfs_fat_mount_config_t config = {
    .format_if_mount_failed = false,
    .max_files = 4,
    .disk_status_check_enable = true,
  };
  esp_err_t err = esp_vfs_fat_sdspi_mount(mount_path, &host, &dev, &config, &s_card);
  if (err != ESP_OK) {
    s_card = NULL;
    free(path);
    release_bus();
    ESP_LOGW(TAG, "microSD mount: %s", esp_err_to_name(err));
    return false;
  }
  s_mount_path = path;
  return true;
}

bool board_sd_present(void) {
  return s_card && sdmmc_get_status(s_card) == ESP_OK;
}

bool board_sd_unmount(const char *mount_path) {
  if (!s_card) {
    release_bus();
    return !s_bus_ready;
  }
  if (!mount_path || strcmp(s_mount_path, mount_path) != 0) return false;
  /* IDF may release the card before reporting a VFS unregister error. */
  esp_err_t err = esp_vfs_fat_sdcard_unmount(mount_path, s_card);
  s_card = NULL;
  free(s_mount_path);
  s_mount_path = NULL;
  release_bus();
  return err == ESP_OK && !s_bus_ready;
}
