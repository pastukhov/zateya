#include "axp2101_pek.h"

/* AXP2101 IRQ status register and PEK bits used by M5Unified getPekPress(). */
enum { PEK_STATUS = 0x49, PEK_SHORT = 1u << 3, PEK_LONG = 1u << 2 };

bool axp2101_pek_poll(axp2101_pek_t *key,
                      bool (*read)(uint8_t reg, uint8_t *status),
                      bool (*write)(uint8_t reg, uint8_t mask)) {
  uint8_t status;
  if (!read(PEK_STATUS, &status)) return false;
  const uint8_t key_flags = status & (PEK_SHORT | PEK_LONG);
  if (key_flags && !write(PEK_STATUS, key_flags)) return false;

  /* Acknowledge the first valid sample without treating the power-on press
   * as user input. When both bits are set, a long press takes precedence. */
  const bool pressed = key->initialized && key_flags == PEK_SHORT;
  key->initialized = true;
  return pressed;
}
