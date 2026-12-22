file(GLOB_RECURSE app_sources "*.c" "*.cpp")
list(FILTER app_sources EXCLUDE REGEX "/(capsule_main|capsule_recorder|capsule_light|board_capsule|audio_capsule|audio_sticks3|audio_cores3_lite|board_sticks3|board_cores3_lite|board_orientation|voice_realtime|bmi270|bmi2)\\.c$")
if(VOICE_BOARD_CAPSULE AND VOICE_BOARD_CORES3_LITE)
  message(FATAL_ERROR "Select a single Zateya board")
endif()
if(VOICE_BOARD_CAPSULE)
  # No panel, playback, speech model or PSRAM-backed capture ring.
  set(app_sources board.c board_capsule.c audio_capsule.c capsule_main.c capsule_recorder.c capsule_light.c
      connectivity_policy.c screen_brightness.c voice_activity_gate.c voice_captive_dns.c voice_config_form.c
      voice_config_httpd.c voice_config_public.c voice_diagnostics.c voice_diagnostics_esp.c
      voice_gateway_health.c voice_mdns.c voice_offline.c voice_offline_esp.c
      voice_offline_queue.c voice_ota_esp.c voice_ota_policy.c voice_settings.c voice_setup_access.c voice_tls.c
      voice_transport.c voice_turn_client.c voice_wifi_profiles.c voice_wifi_setup.c)
elseif(VOICE_BOARD_CORES3_LITE)
  list(APPEND app_sources board_cores3_lite.c audio_cores3_lite.c voice_realtime.c reference.S)
else()
  list(APPEND app_sources board_sticks3.c audio_sticks3.c board_orientation.c
       vendor/bmi270/bmi270.c vendor/bmi270/bmi2.c)
endif()

idf_component_register(SRCS ${app_sources} REQUIRES lvgl__lvgl espressif__esp_audio_codec joltwallet__littlefs espressif__mdns esp_codec_dev fatfs esp_driver_sdspi esp_driver_rmt esp_driver_usb_serial_jtag app_update json mbedtls tcp_transport espressif__esp-tflite-micro esphome__esp-micro-speech-features webrtc_vad)

if(VOICE_BOARD_CAPSULE)
  target_compile_definitions(${COMPONENT_LIB} PRIVATE VOICE_BOARD_CAPSULE)
elseif(VOICE_BOARD_CORES3_LITE)
  target_compile_definitions(${COMPONENT_LIB} PRIVATE VOICE_BOARD_CORES3_LITE)
endif()
