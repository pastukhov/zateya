#include "board_cores3_lite.h"
#include "board_core_wake_filter.h"
#include "board.h"
#include "board_profile.h"
#include "hardware.h"
#include "power_policy.h"
#include "screen_brightness.h"
#include "screen_renderer.h"
#include <stdatomic.h>
#include "voice_settings.h"
#include "voice_config_httpd.h"
#include "voice_offline.h"
#include "voice_ota.h"

#include "driver/gpio.h"
#include "driver/rtc_io.h"
#include "driver/spi_master.h"
#include "driver/sdspi_host.h"
#include "esp_vfs_fat.h"
#include "sdmmc_cmd.h"
#include "esp_check.h"
#include "esp_sleep.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"

#define LCD_CS GPIO_NUM_3
#define LCD_DC GPIO_NUM_35
#define LCD_SCLK GPIO_NUM_36
#define LCD_MOSI GPIO_NUM_37
#define SD_CS GPIO_NUM_4
#define TOUCH_WAKE_GPIO GPIO_NUM_21
#define TOUCH_WAKE_MASK (1ULL << TOUCH_WAKE_GPIO)
#define SD_ENABLE (1u << 4) /* AW9523 P0.4 */
#define AXP_SD_LDO (1u << 3) /* ALDO4 */
#define LCD_RESET (1u << 1)  /* AW9523 P1.1 */
#define TOUCH_RESET (1u << 0) /* AW9523 P0.0 */
#define AMP_RESET (1u << 2)   /* AW9523 P0.2 */
#define TOUCH_INT (1u << 2)   /* AW9523 P1.2 */
#define IO_INPUT1 0x01
#define IO_P0 0x02
#define IO_P1 0x03
#define IO_CFG0 0x04
#define IO_CFG1 0x05
#define IO_INT0 0x06
#define IO_INT1 0x07
#define TOUCH_STATUS 0x02
#define TOUCH_INT_MODE 0xa4
#define TOUCH_INT_TRIGGER 0x01
#define AXP_LDO_ENABLE 0x90
#define AXP_AUDIO_LDOS 0x03 /* ALDO1 (AW88298) and ALDO2 (ES7210) */
#define AXP_BACKLIGHT (1u << 7)
#define AXP_VBUS_GOOD (1u << 5)
#define AXP_BATTERY_PRESENT (1u << 3)

static const char *TAG = BOARD_NAME;
static i2c_master_bus_handle_t s_bus;
static i2c_master_dev_handle_t s_axp;
static StaticSemaphore_t s_axp_lock_storage;
static SemaphoreHandle_t s_axp_lock;
static i2c_master_dev_handle_t s_expander;
static i2c_master_dev_handle_t s_touch;
static spi_device_handle_t s_lcd;
static bool s_board_ready;
static _Atomic bool s_panel_ready;
static sdmmc_card_t *s_sd;
static _Atomic bool s_usb_powered;
static int s_battery_percent = -1;
static bool s_battery_charging;
static _Atomic bool s_backlight_on;
static _Atomic unsigned s_sleeps;
static _Atomic unsigned s_wakes;

core_display_status_t board_core_display_status(void) {
  return (core_display_status_t){
    .backlight_on = s_backlight_on, .usb_powered = s_usb_powered,
    .sleeps = s_sleeps, .wakes = s_wakes,
  };
}

static _Atomic unsigned s_requested_brightness = SCREEN_BRIGHTNESS_LEVEL_COUNT;
static unsigned s_applied_brightness;
static board_core_wake_filter_t s_wake_touch;

bool board_core_consume_wake_touch(unsigned points) {
  return board_core_wake_filter_consume(&s_wake_touch, points, hw_clock_ms());
}

static esp_err_t read_reg(i2c_master_dev_handle_t dev, uint8_t reg,
                          uint8_t *value, size_t size) {
  return i2c_master_transmit_receive(dev, &reg, 1, value, size, 15);
}

static esp_err_t write_reg(i2c_master_dev_handle_t dev, uint8_t reg, uint8_t value) {
  const uint8_t bytes[] = {reg, value};
  return i2c_master_transmit(dev, bytes, sizeof(bytes), 15);
}

static esp_err_t update_reg(i2c_master_dev_handle_t dev, uint8_t reg,
                            uint8_t mask, uint8_t value) {
  uint8_t old;
  esp_err_t err = read_reg(dev, reg, &old, 1);
  if (err != ESP_OK) return err;
  uint8_t updated = (old & ~mask) | (value & mask);
  return updated == old ? ESP_OK : write_reg(dev, reg, updated);
}

static esp_err_t add_device(uint8_t address, uint32_t clock_hz, i2c_master_dev_handle_t *dev) {
  if (*dev) return ESP_OK;
  const i2c_device_config_t cfg = {
    .dev_addr_length = I2C_ADDR_BIT_LEN_7, .device_address = address, .scl_speed_hz = clock_hz,
  };
  return i2c_master_bus_add_device(s_bus, &cfg, dev);
}

static esp_err_t core_init(void) {
  if (s_board_ready) return ESP_OK;
  if (!s_bus) {
    const i2c_master_bus_config_t bus = {
      .i2c_port = I2C_NUM_1, .sda_io_num = GPIO_NUM_12, .scl_io_num = GPIO_NUM_11,
      .clk_source = I2C_CLK_SRC_DEFAULT, .glitch_ignore_cnt = 7,
      .flags.enable_internal_pullup = true,
    };
    ESP_RETURN_ON_ERROR(i2c_new_master_bus(&bus, &s_bus), TAG, "internal I2C");
  }
  ESP_RETURN_ON_ERROR(add_device(0x34, 400000, &s_axp), TAG, "AXP2101");
  if (!s_axp_lock) s_axp_lock = xSemaphoreCreateMutexStatic(&s_axp_lock_storage);
  ESP_RETURN_ON_ERROR(add_device(0x58, 400000, &s_expander), TAG, "AW9523");
  ESP_RETURN_ON_ERROR(add_device(0x38, 100000, &s_touch), TAG, "FT6336");
  s_wake_touch.suppress = esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_EXT1 &&
      (esp_sleep_get_ext1_wakeup_status() & TOUCH_WAKE_MASK) != 0;
  if (s_wake_touch.suppress)
    ESP_RETURN_ON_ERROR(rtc_gpio_deinit(TOUCH_WAKE_GPIO), TAG, "release touch wake GPIO");
  ESP_RETURN_ON_ERROR(write_reg(s_expander, IO_INT0, 0xff), TAG, "mask AW9523 P0 interrupts");
  ESP_RETURN_ON_ERROR(write_reg(s_expander, IO_INT1, 0xff), TAG, "mask AW9523 P1 interrupts");

  /* Keep the same charger voltage and TS-pin mode as the CoreS3 vendor BSP.
   * TS reads VBUS on this board rather than a cell thermistor. */
  ESP_RETURN_ON_ERROR(write_reg(s_axp, 0x64, 3), TAG, "4.2 V charger target");
  ESP_RETURN_ON_ERROR(update_reg(s_axp, 0x50, 0x10, 0x10), TAG, "charger TS input");
  ESP_RETURN_ON_ERROR(update_reg(s_expander, 0x11, 0x10, 0x10), TAG, "expander push-pull");
  /* The touch controller stays powered in deep sleep. Preserve the contact it
   * used to wake us if its reset pin is still high. */
  uint8_t reset_mask = s_wake_touch.suppress ? AMP_RESET : TOUCH_RESET | AMP_RESET;
  ESP_RETURN_ON_ERROR(update_reg(s_expander, IO_P0, reset_mask, 0),
                      TAG, "assert touch/amp reset");
  ESP_RETURN_ON_ERROR(update_reg(s_expander, IO_P1, LCD_RESET, 0), TAG, "assert LCD reset");
  ESP_RETURN_ON_ERROR(update_reg(s_expander, IO_CFG0, TOUCH_RESET | AMP_RESET, 0),
                      TAG, "touch/amp reset outputs");
  ESP_RETURN_ON_ERROR(update_reg(s_expander, IO_CFG1, LCD_RESET, 0), TAG, "LCD reset output");
  ESP_RETURN_ON_ERROR(write_reg(s_axp, 0x92, 13), TAG, "AW88298 1.8 V");
  ESP_RETURN_ON_ERROR(write_reg(s_axp, 0x93, 28), TAG, "ES7210 3.3 V");
  ESP_RETURN_ON_ERROR(update_reg(s_axp, AXP_LDO_ENABLE, AXP_AUDIO_LDOS, AXP_AUDIO_LDOS),
                      TAG, "enable codec rails");
  vTaskDelay(pdMS_TO_TICKS(20));
  ESP_RETURN_ON_ERROR(update_reg(s_expander, IO_P0, TOUCH_RESET | AMP_RESET,
                                  TOUCH_RESET | AMP_RESET), TAG, "release touch/amp reset");
  ESP_RETURN_ON_ERROR(update_reg(s_expander, IO_P1, LCD_RESET, LCD_RESET), TAG, "release LCD reset");
  vTaskDelay(pdMS_TO_TICKS(300));
  s_board_ready = true;
  return ESP_OK;
}

i2c_master_bus_handle_t board_cores3_lite_audio_bus(void) {
  return core_init() == ESP_OK ? s_bus : NULL;
}

static esp_err_t lcd_transfer(bool data, const void *bytes, size_t size) {
  gpio_set_level(LCD_DC, data);
  spi_transaction_t t = {.length = size * 8, .tx_buffer = bytes};
  return spi_device_polling_transmit(s_lcd, &t);
}

static void lcd_select(bool selected) {
  /* GPIO35 doubles as SD-card MISO, so it only drives D/C while LCD CS is low. */
  if (selected) {
    gpio_set_level(LCD_CS, 0);
    gpio_set_direction(LCD_DC, GPIO_MODE_OUTPUT);
  } else {
    gpio_set_direction(LCD_DC, GPIO_MODE_INPUT);
    gpio_set_level(LCD_CS, 1);
  }
}

static esp_err_t lcd_command(uint8_t op, const uint8_t *args, size_t size) {
  /* CS is driven manually because the LCD D/C pin is also the card's MISO.
   * Keep SD transactions outside the entire D/C output interval. */
  esp_err_t acquired = spi_device_acquire_bus(s_lcd, portMAX_DELAY);
  if (acquired != ESP_OK) return acquired;
  lcd_select(true);
  esp_err_t err = lcd_transfer(false, &op, 1);
  if (err == ESP_OK && size) err = lcd_transfer(true, args, size);
  lcd_select(false);
  spi_device_release_bus(s_lcd);
  return err;
}

typedef struct {
  uint8_t op;
  uint8_t size;
  uint8_t args[15];
} lcd_command_t;

/* Panel vendor register values from the ILI9342C and ILI9342E M5GFX profiles. */
static const lcd_command_t init_ili9342c[] = {
  {0xc8, 3, {0xff, 0x93, 0x42}}, {0xc0, 2, {0x12, 0x12}},
  {0xc1, 1, {0x03}}, {0xc5, 1, {0xf2}}, {0xb0, 1, {0xe0}},
  {0xf6, 3, {0x01, 0x00, 0x00}}, {0xb6, 4, {0x08, 0x82, 0x1d, 0x04}},
  {0xe0, 15, {0x00, 0x0c, 0x11, 0x04, 0x11, 0x08, 0x37, 0x89, 0x4c, 0x06, 0x0c, 0x0a, 0x2e, 0x34, 0x0f}},
  {0xe1, 15, {0x00, 0x0b, 0x11, 0x05, 0x13, 0x09, 0x33, 0x67, 0x48, 0x07, 0x0e, 0x0b, 0x2e, 0x33, 0x0f}},
};

static const lcd_command_t init_ili9342e[] = {
  {0xdd, 1, {0x01}}, {0xd5, 1, {0x00}}, {0xb1, 1, {0x22}},
  {0xc8, 1, {0x38}}, {0xcb, 1, {0x1c}}, {0xc9, 1, {0x1a}},
  {0xca, 1, {0x1a}}, {0xb7, 4, {0x5a, 0x41, 0x11, 0x19}},
  {0xe4, 15, {0x04, 0x08, 0x11, 0x06, 0x12, 0x07, 0x3a, 0x76, 0x47, 0x07, 0x0f, 0x0a, 0x11, 0x19, 0x05}},
  {0xe5, 15, {0x02, 0x03, 0x07, 0x06, 0x12, 0x07, 0x36, 0x5f, 0x48, 0x06, 0x10, 0x0c, 0x16, 0x14, 0x09}},
};

void board_panel_request_brightness(uint8_t level) {
  s_requested_brightness = level;
}

static esp_err_t set_backlight(bool on, unsigned level) {
  xSemaphoreTake(s_axp_lock, portMAX_DELAY);
  esp_err_t err = ESP_OK;
  if (on)
    err = write_reg(s_axp, 0x99, screen_brightness_core_voltage_code(level));
  if (err == ESP_OK)
    err = update_reg(s_axp, AXP_LDO_ENABLE, AXP_BACKLIGHT, on ? AXP_BACKLIGHT : 0);
  xSemaphoreGive(s_axp_lock);

  if (err == ESP_OK) {
    if (s_panel_ready && on != s_backlight_on) {
      if (on) ++s_wakes;
      else ++s_sleeps;
    }
    s_backlight_on = on;
    if (on) {
      s_applied_brightness = level;
      ESP_LOGI(TAG, "Backlight voltage preset %u applied", level);
    }
  }
  return err;
}

/* Use the BSP's 100 kHz probe and allow time for touch firmware startup. */
static uint8_t touch_firmware_version(void) {
  const uint8_t mode[] = {0, 0};
  const uint8_t firmware_reg = 0xa6;
  uint8_t version = 0;
  for (int attempt = 0; attempt < 5; ++attempt) {
    if (i2c_master_transmit(s_touch, mode, sizeof(mode), 100) == ESP_OK &&
        i2c_master_transmit_receive(s_touch, &firmware_reg, 1, &version, 1, 100) == ESP_OK &&
        (version == 0x10 || version == 0x12))
      return version;
    vTaskDelay(pdMS_TO_TICKS(20));
  }
  ESP_LOGW(TAG, "Unrecognized touch firmware 0x%02x, using ILI9342C", version);
  return 0;
}

static esp_err_t panel_init(void) {
  ESP_RETURN_ON_ERROR(core_init(), TAG, "board power");
  if (!s_lcd) {
    gpio_set_direction(LCD_CS, GPIO_MODE_OUTPUT);
    lcd_select(false);
    gpio_set_level(SD_CS, 1);
    gpio_set_direction(SD_CS, GPIO_MODE_OUTPUT);
    const spi_bus_config_t bus = {
      .mosi_io_num = LCD_MOSI, .miso_io_num = LCD_DC, .sclk_io_num = LCD_SCLK,
      .quadwp_io_num = -1, .quadhd_io_num = -1, .max_transfer_sz = 4096,
    };
    ESP_RETURN_ON_ERROR(spi_bus_initialize(SPI3_HOST, &bus, SPI_DMA_CH_AUTO), TAG, "LCD SPI bus");
    const spi_device_interface_config_t dev = {
      .clock_speed_hz = 40000000, .mode = 0, .spics_io_num = -1, .queue_size = 1,
    };
    esp_err_t err = spi_bus_add_device(SPI3_HOST, &dev, &s_lcd);
    if (err != ESP_OK) {
      spi_bus_free(SPI3_HOST);
      return err;
    }
  }

  uint8_t touch_firmware = touch_firmware_version();
  bool panel_e = touch_firmware == 0x12;
  const lcd_command_t *commands = panel_e ? init_ili9342e : init_ili9342c;
  size_t count = panel_e ? sizeof(init_ili9342e) / sizeof(*commands) :
                           sizeof(init_ili9342c) / sizeof(*commands);
  ESP_RETURN_ON_ERROR(lcd_command(0x01, NULL, 0), TAG, "LCD software reset");
  vTaskDelay(pdMS_TO_TICKS(120));
  for (size_t i = 0; i < count; ++i)
    ESP_RETURN_ON_ERROR(lcd_command(commands[i].op, commands[i].args, commands[i].size),
                        TAG, "LCD init register");
  ESP_RETURN_ON_ERROR(lcd_command(0x3a, (uint8_t[]){0x55}, 1), TAG, "LCD RGB565");
  ESP_RETURN_ON_ERROR(lcd_command(0x36, (uint8_t[]){0x08}, 1), TAG, "LCD landscape BGR");
  ESP_RETURN_ON_ERROR(lcd_command(0x21, NULL, 0), TAG, "LCD inversion");
  ESP_RETURN_ON_ERROR(lcd_command(0x11, NULL, 0), TAG, "LCD sleep exit");
  vTaskDelay(pdMS_TO_TICKS(120));
  ESP_RETURN_ON_ERROR(lcd_command(0x29, NULL, 0), TAG, "LCD on");
  if (s_requested_brightness == SCREEN_BRIGHTNESS_LEVEL_COUNT) {
    unsigned expected = SCREEN_BRIGHTNESS_LEVEL_COUNT;
    unsigned saved = board_brightness_saved();
    (void)atomic_compare_exchange_strong(&s_requested_brightness, &expected, saved);
  }
  ESP_LOGI(TAG, "LCD ILI9342%c, touch firmware 0x%02x", panel_e ? 'E' : 'C', touch_firmware);
  return set_backlight(true, s_requested_brightness);
}

bool board_panel_init(void) {
  static uint32_t retry_at;
  if (s_panel_ready) return true;
  uint32_t now = hw_clock_ms();
  if (retry_at && (int32_t)(now - retry_at) < 0) return false;
  esp_err_t err = panel_init();
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "LCD init: %s", esp_err_to_name(err));
    retry_at = hw_clock_ms() + 1000;
    return false;
  }
  s_panel_ready = true;
  return true;
}

void board_panel_flush(screen_partial_rect_t area, uint16_t *pixels, screen_rotation_t rotation) {
  (void)rotation;
  const uint8_t columns[] = {area.x1 >> 8, area.x1, area.x2 >> 8, area.x2};
  const uint8_t rows[] = {area.y1 >> 8, area.y1, area.y2 >> 8, area.y2};
  const uint8_t set_columns = 0x2a, set_rows = 0x2b, write = 0x2c;
  size_t pixel_count = (area.x2 - area.x1 + 1) * (area.y2 - area.y1 + 1);
  for (size_t i = 0; i < pixel_count; ++i)
    pixels[i] = __builtin_bswap16(pixels[i]);

  /* Hold the shared SPI bus for the entire D/C output interval. SD can run
   * between LVGL rectangles with GPIO35 restored to MISO input. */
  if (spi_device_acquire_bus(s_lcd, portMAX_DELAY) != ESP_OK) return;
  lcd_select(true);
  esp_err_t err = lcd_transfer(false, &set_columns, 1);
  if (err == ESP_OK) err = lcd_transfer(true, columns, sizeof(columns));
  if (err == ESP_OK) err = lcd_transfer(false, &set_rows, 1);
  if (err == ESP_OK) err = lcd_transfer(true, rows, sizeof(rows));
  if (err == ESP_OK) err = lcd_transfer(false, &write, 1);
  if (err == ESP_OK) err = lcd_transfer(true, pixels, pixel_count * sizeof(*pixels));
  lcd_select(false);
  spi_device_release_bus(s_lcd);
  if (err != ESP_OK) ESP_LOGW(TAG, "LCD partial transfer: %s", esp_err_to_name(err));
}

bool board_touch_read(unsigned *points, int *x, int *y) {
  if (!s_board_ready) return false;
  uint8_t sample[5];
  if (read_reg(s_touch, 0x02, sample, sizeof(sample)) != ESP_OK) return false;
  *points = sample[0] & 0x0f;
  *x = ((sample[1] & 0x0f) << 8) | sample[2];
  *y = ((sample[3] & 0x0f) << 8) | sample[4];
  return true;
}

bool hw_button_raw(void) { return board_ui_voice_touch_down(); }

static void sd_release_cs(void) {
  gpio_set_level(SD_CS, 1);
  gpio_set_direction(SD_CS, GPIO_MODE_OUTPUT);
}

bool board_sd_mount(const char *mount_path) {
  if (!s_panel_ready || s_sd) return s_sd != NULL;
  /* Set the card's 3.3 V rail and enable its socket using the vendor BSP map.
   * LCD backlight uses a different bit in the same PMIC register. */
  xSemaphoreTake(s_axp_lock, portMAX_DELAY);
  esp_err_t rail = write_reg(s_axp, 0x95, 28);
  if (rail == ESP_OK) rail = update_reg(s_axp, AXP_LDO_ENABLE, AXP_SD_LDO, AXP_SD_LDO);
  xSemaphoreGive(s_axp_lock);
  if (rail != ESP_OK ||
      update_reg(s_expander, IO_P0, SD_ENABLE, SD_ENABLE) != ESP_OK ||
      update_reg(s_expander, IO_CFG0, SD_ENABLE, 0) != ESP_OK) return false;
  sdmmc_host_t host = SDSPI_HOST_DEFAULT();
  host.slot = SPI3_HOST;
  sdspi_device_config_t dev = SDSPI_DEVICE_CONFIG_DEFAULT();
  dev.host_id = SPI3_HOST;
  dev.gpio_cs = SD_CS;
  const esp_vfs_fat_mount_config_t config = {
    .format_if_mount_failed = false,
    .max_files = 4,
    .disk_status_check_enable = true,
  };
  esp_err_t err = esp_vfs_fat_sdspi_mount(mount_path, &host, &dev, &config, &s_sd);
  if (err == ESP_OK) ESP_LOGI(TAG, "microSD mounted without formatting");
  else {
    s_sd = NULL;
    sd_release_cs();
  }
  return err == ESP_OK;
}

bool board_sd_present(void) {
  return s_sd && sdmmc_get_status(s_sd) == ESP_OK;
}

bool board_sd_unmount(const char *mount_path) {
  if (!s_sd) return true;
  if (esp_vfs_fat_sdcard_unmount(mount_path, s_sd) != ESP_OK) return false;
  s_sd = NULL;
  sd_release_cs();
  return true;
}

bool board_panel_is_ready(void) { return s_panel_ready; }
bool board_panel_is_lit(void) { return s_backlight_on; }
bool board_usb_powered(void) { return s_usb_powered; }
int board_battery_percent(void) { return s_battery_percent; }
bool board_battery_charging(void) { return s_battery_charging; }
screen_rotation_t board_panel_rotation(void) { return SCREEN_ROTATION_0; }

static esp_err_t arm_touch_wakeup(void) {
  const gpio_config_t wake_pin = {
    .pin_bit_mask = TOUCH_WAKE_MASK,
    .mode = GPIO_MODE_INPUT,
    .pull_up_en = GPIO_PULLUP_ENABLE,
  };
  uint8_t input;
  ESP_RETURN_ON_ERROR(gpio_config(&wake_pin), TAG, "touch wake GPIO");
  ESP_RETURN_ON_ERROR(rtc_gpio_pullup_en(TOUCH_WAKE_GPIO), TAG, "touch wake pull-up");
  ESP_RETURN_ON_ERROR(rtc_gpio_pulldown_dis(TOUCH_WAKE_GPIO), TAG, "touch wake pull-down");
  ESP_RETURN_ON_ERROR(update_reg(s_expander, IO_CFG1, TOUCH_INT, TOUCH_INT),
                      TAG, "touch interrupt input");
  ESP_RETURN_ON_ERROR(write_reg(s_touch, TOUCH_INT_MODE, TOUCH_INT_TRIGGER),
                      TAG, "FT6336 trigger mode");
  ESP_RETURN_ON_ERROR(write_reg(s_expander, IO_INT1, (uint8_t)~TOUCH_INT),
                      TAG, "unmask only touch interrupt");
  /* The input read acknowledges any stale AW9523 interrupt. A subsequent
   * edge remains latched for the RTC wake detector. */
  ESP_RETURN_ON_ERROR(read_reg(s_expander, IO_INPUT1, &input, 1),
                      TAG, "clear stale AW9523 interrupt");
  if (!(input & TOUCH_INT) || !gpio_get_level(TOUCH_WAKE_GPIO))
    return ESP_ERR_INVALID_STATE;
  return esp_sleep_enable_ext1_wakeup(TOUCH_WAKE_MASK, ESP_EXT1_WAKEUP_ANY_LOW);
}

static bool core_sleep_inputs_idle(void) {
  uint8_t power, points;
  return read_reg(s_axp, 0x00, &power, 1) == ESP_OK &&
      (power & (AXP_VBUS_GOOD | AXP_BATTERY_PRESENT)) == AXP_BATTERY_PRESENT &&
      read_reg(s_touch, TOUCH_STATUS, &points, 1) == ESP_OK &&
      !(points & 0x0f) && gpio_get_level(TOUCH_WAKE_GPIO);
}

static esp_err_t set_codec_rails(bool on) {
  xSemaphoreTake(s_axp_lock, portMAX_DELAY);
  esp_err_t err = update_reg(s_axp, AXP_LDO_ENABLE, AXP_AUDIO_LDOS,
                             on ? AXP_AUDIO_LDOS : 0);
  xSemaphoreGive(s_axp_lock);
  return err;
}

static void core_try_deep_sleep(void) {
  if (s_wake_touch.suppress || !board_core_sleep_allowed() || !voice_ota_storage_begin()) return;
  if (!voice_offline_sleep_lock()) {
    voice_ota_storage_end();
    return;
  }
  if (!voice_config_httpd_sleep_lock()) {
    voice_offline_sleep_unlock();
    voice_ota_storage_end();
    return;
  }

  bool lcd_asleep = false;
  esp_err_t err = arm_touch_wakeup();
  if (err == ESP_OK && core_sleep_inputs_idle()) {
    err = set_backlight(false, s_requested_brightness);
    if (err == ESP_OK) {
      /* SLPIN cuts panel scanning while leaving touch and the expander live. */
      err = lcd_command(0x10, NULL, 0);
      lcd_asleep = true;
      vTaskDelay(pdMS_TO_TICKS(5) + 1);
    }
    if (err == ESP_OK && board_core_sleep_allowed() && core_sleep_inputs_idle()) {
      board_prepare_deep_sleep();
      err = set_codec_rails(false);
      if (err == ESP_OK && core_sleep_inputs_idle()) {
        board_stop_wifi_for_sleep();
        esp_deep_sleep_start();
      }
      if (set_codec_rails(true) != ESP_OK)
        ESP_LOGE(TAG, "Cannot restore codec rails after canceled sleep");
    }
  }

  if (lcd_asleep) {
    if (lcd_command(0x11, NULL, 0) == ESP_OK) {
      vTaskDelay(pdMS_TO_TICKS(120));
    } else {
      s_panel_ready = false;
    }
  }
  (void)esp_sleep_disable_ext1_wakeup_io(TOUCH_WAKE_MASK);
  (void)write_reg(s_expander, IO_INT1, 0xff);
  (void)write_reg(s_touch, TOUCH_INT_MODE, 0);
  voice_config_httpd_sleep_unlock();
  voice_offline_sleep_unlock();
  voice_ota_storage_end();
}

void board_power_idle_tick(bool busy, bool user_active, uint32_t now_ms, uint32_t timeout_ms) {
  static uint32_t last_sleep_attempt;
  static screen_power_policy_t policy;
  static uint32_t last_poll;
  static screen_power_source_t source;
  if (!s_panel_ready) return;
  if (now_ms - last_poll >= 1000) {
    last_poll = now_ms;
    uint8_t status;
    bool valid = read_reg(s_axp, 0x00, &status, 1) == ESP_OK;
    /* Preserve the last confirmed USB state across transient I2C failures. */
    if (valid) s_usb_powered = (status & AXP_VBUS_GOOD) != 0;
    bool battery_present = valid && (status & AXP_BATTERY_PRESENT);
    source = s_usb_powered ? SCREEN_POWER_USB :
        battery_present ? SCREEN_POWER_BATTERY : SCREEN_POWER_UNKNOWN;
    uint8_t level, charge;
    s_battery_percent = battery_present && read_reg(s_axp, 0xa4, &level, 1) == ESP_OK &&
                        level <= 100 ? level : -1;
    s_battery_charging = s_usb_powered && battery_present &&
        read_reg(s_axp, 0x01, &charge, 1) == ESP_OK && (charge & 0x60) == 0x20;
  }
  bool standby = screen_power_should_standby(&policy, now_ms, source,
      busy || user_active, timeout_ms);
  if (standby && !user_active && now_ms - last_sleep_attempt >= 1000) {
    last_sleep_attempt = now_ms;
    core_try_deep_sleep();
  }
  unsigned requested = s_requested_brightness;
  static uint32_t retry_at;
  if ((!retry_at || (int32_t)(now_ms - retry_at) >= 0) &&
      screen_brightness_needs_update(s_backlight_on, !standby, s_applied_brightness, requested)) {
    esp_err_t err = set_backlight(!standby, requested);
    retry_at = err == ESP_OK ? 0 : now_ms + 1000;
    if (err != ESP_OK) ESP_LOGW(TAG, "Backlight update: %s", esp_err_to_name(err));
  }
}
