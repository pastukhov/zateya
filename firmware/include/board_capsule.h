#ifndef BOARD_CAPSULE_H
#define BOARD_CAPSULE_H

#include <stdbool.h>
#include <stdint.h>

/* M5Stack Capsule K129: vendor schematic Sch_M5Capsule.pdf, sheets 1-2. */
#define CAPSULE_HOLD_GPIO 46
#define CAPSULE_HOLD_LEVEL 1
#define CAPSULE_WAKE_GPIO 42
#define CAPSULE_WAKE_PRESSED_LEVEL 0
#define CAPSULE_BUZZER_GPIO 2
#define CAPSULE_RGB_GPIO 21
#define CAPSULE_PDM_CLK_GPIO 40
#define CAPSULE_PDM_DATA_GPIO 41
#define CAPSULE_PDM_SELECT_LEVEL 0
#define CAPSULE_SD_CS_GPIO 11
#define CAPSULE_SD_MOSI_GPIO 12
#define CAPSULE_SD_CLK_GPIO 14
#define CAPSULE_SD_MISO_GPIO 39

#ifdef __cplusplus
extern "C" {
#endif

bool board_capsule_init(void);
bool board_capsule_pressed(void);
void board_capsule_beep(unsigned hz, unsigned ms);
/* Call from one indication task. */
void board_capsule_rgb(uint8_t r, uint8_t g, uint8_t b);

#ifdef __cplusplus
}
#endif

#endif
