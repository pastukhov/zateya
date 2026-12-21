# ESP-IDF project CMakeLists.txt (spec-required top-level file).
#
# PlatformIO's espidf framework auto-discovers src/ and include/ as the main
# component and does not require this file to build via `pio run`. It is
# kept for spec compliance (structure listed in ТЗ) and for anyone building
# this tree directly with `idf.py` instead of PlatformIO.

cmake_minimum_required(VERSION 3.16)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(zateya)

if(VOICE_BOARD_CORES3_LITE AND NOT CONFIG_SPIRAM_MODE_QUAD)
  message(FATAL_ERROR
    "CoreS3 Lite requires quad SPI PSRAM. Remove the generated sdkconfig.cores3-lite and rebuild.")
endif()


if(VOICE_BOARD_CORES3_LITE AND NOT CONFIG_FATFS_LFN_HEAP)
  message(FATAL_ERROR
    "CoreS3 Lite needs FAT long filenames. Remove the generated sdkconfig.cores3-lite and rebuild.")
endif()

if(VOICE_BOARD_CAPSULE AND (CONFIG_SPIRAM OR NOT CONFIG_FATFS_LFN_HEAP))
  message(FATAL_ERROR "Capsule requires internal RAM and FAT long filenames. Regenerate sdkconfig.capsule.")
endif()
