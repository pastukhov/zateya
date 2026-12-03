#ifndef ZATEYA_AXP2101_PEK_H
#define ZATEYA_AXP2101_PEK_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
  bool initialized;
} axp2101_pek_t;

/* The caller holds the PMIC bus lock over this read/acknowledge pair. */
bool axp2101_pek_poll(axp2101_pek_t *key,
                      bool (*read)(uint8_t reg, uint8_t *status),
                      bool (*write)(uint8_t reg, uint8_t mask));

#endif
