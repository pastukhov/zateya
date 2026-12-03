#ifndef VOICE_CONFIG_HTTPD_H
#define VOICE_CONFIG_HTTPD_H

#include "voice_settings.h"

bool voice_config_public_status(const voice_settings_t *settings, bool wake_enabled, char *out, size_t capacity);

bool voice_config_parse_form(char *body, voice_settings_t *next, bool *wake_given);

void voice_config_httpd_start(const voice_settings_t *settings);
void voice_config_httpd_setup_ap_started(void);
bool voice_config_httpd_wifi_scanning(void);

#endif
