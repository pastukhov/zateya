file(GLOB_RECURSE app_sources "*.c" "*.cpp")
list(FILTER app_sources EXCLUDE REGEX "/(audio_sticks3|audio_cores3_lite|board_sticks3|board_cores3_lite|board_orientation|bmi270|bmi2)\\.c$")
if(VOICE_BOARD_CORES3_LITE)
  list(APPEND app_sources board_cores3_lite.c audio_cores3_lite.c)
else()
  list(APPEND app_sources board_sticks3.c audio_sticks3.c board_orientation.c
       vendor/bmi270/bmi270.c vendor/bmi270/bmi2.c)
endif()

idf_component_register(SRCS ${app_sources} REQUIRES lvgl__lvgl espressif__esp_audio_codec joltwallet__littlefs espressif__mdns esp_codec_dev fatfs esp_driver_sdspi app_update json mbedtls espressif__esp-tflite-micro esphome__esp-micro-speech-features webrtc_vad)

if(VOICE_BOARD_CORES3_LITE)
  target_compile_definitions(${COMPONENT_LIB} PRIVATE VOICE_BOARD_CORES3_LITE)
endif()
