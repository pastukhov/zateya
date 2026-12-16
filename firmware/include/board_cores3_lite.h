#ifndef VOICE_BOARD_CORES3_LITE_H
#define VOICE_BOARD_CORES3_LITE_H

#include "driver/i2c_master.h"
#include <stdbool.h>

#define BOARD_I2S_MCLK_GPIO 0
#define BOARD_I2S_BCLK_GPIO 34
#define BOARD_I2S_LRCK_GPIO 33
#define BOARD_I2S_DOUT_GPIO 13
#define BOARD_I2S_DIN_GPIO 14
#define BOARD_I2S_PORT 0

/* The panel, power controller and both codecs share the internal bus. */
i2c_master_bus_handle_t board_cores3_lite_audio_bus(void);


typedef struct {
  bool backlight_on;
  bool usb_powered;
  unsigned sleeps;
  unsigned wakes;
} core_display_status_t;

core_display_status_t board_core_display_status(void);

bool board_core_sleep_allowed(void);
/* Call only for a valid touch sample before processing gestures. */
bool board_core_consume_wake_touch(unsigned points);

bool board_cores3_lite_sd_mount(const char *mount_path);
bool board_cores3_lite_sd_present(void);
bool board_cores3_lite_sd_unmount(const char *mount_path);

#endif
