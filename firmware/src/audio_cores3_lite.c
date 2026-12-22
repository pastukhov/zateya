/* CoreS3 Lite 16-bit mono PCM path for ES7210 and AW88298. */
#include "audio_capture.h"
#include "audio_realtime.h"
#include "audio_playback.h"
#include "board_cores3_lite.h"
#include "voice_settings.h"
#include "voice_volume.h"
#include "aw88298_dac.h"
#include "es7210_adc.h"

#include "driver/i2c_master.h"
#include "driver/i2s_std.h"
#include "esp_codec_dev.h"
#include "esp_codec_dev_defaults.h"
#include "esp_log.h"
#include "esp_timer.h"

#include <limits.h>
#include <stdlib.h>

typedef struct {
    const audio_codec_ctrl_if_t *mic_ctrl;
    const audio_codec_ctrl_if_t *speaker_ctrl;
    const audio_codec_if_t *mic;
    const audio_codec_if_t *speaker;
} board_audio_codecs_t;

static bool make_codecs(i2c_master_bus_handle_t bus, board_audio_codecs_t *codecs) {
    audio_codec_i2c_cfg_t i2c = {
        .port = I2C_NUM_1, .addr = ES7210_CODEC_DEFAULT_ADDR, .bus_handle = bus,
    };
    codecs->mic_ctrl = audio_codec_new_i2c_ctrl(&i2c);
    i2c.addr = AW88298_CODEC_DEFAULT_ADDR;
    codecs->speaker_ctrl = audio_codec_new_i2c_ctrl(&i2c);
    if (!codecs->mic_ctrl || !codecs->speaker_ctrl) return false;

    /* Only the first microphone feeds the mono capture protocol. */
    es7210_codec_cfg_t mic = {
        .ctrl_if = codecs->mic_ctrl, .mic_selected = ES7210_SEL_MIC1,
        .mclk_src = ES7210_MCLK_FROM_PAD,
    };
    aw88298_codec_cfg_t speaker = {
        .ctrl_if = codecs->speaker_ctrl, .reset_pin = -1,
        .hw_gain.pa_gain = 15,
    };
    codecs->mic = es7210_codec_new(&mic);
    codecs->speaker = aw88298_codec_new(&speaker);
    return codecs->mic && codecs->speaker;
}

static const char *TAG = "audio_cores3_lite";
static const int SPEAKER_CODEC_VOLUME = 100;
static int16_t playback_scratch[512];
static int16_t realtime_scratch[480];
#define AUDIO_DMA_SAMPLES 160
#define AUDIO_DMA_DESCRIPTORS 12
static board_audio_codecs_t s_codecs;
static const audio_codec_data_if_t *s_data;
static i2s_chan_handle_t s_tx;
static i2s_chan_handle_t s_rx;
static esp_codec_dev_handle_t s_mic;
static esp_codec_dev_handle_t s_spk;
static audio_capture_state_t s_capture_state = AUDIO_CAPTURE_STATE_STOPPED;
static audio_playback_state_t s_playback_state = AUDIO_PLAYBACK_STATE_STOPPED;
static int s_play_rate = 24000;
static bool s_duplex;
static int64_t s_play_until_us;

static esp_codec_dev_sample_info_t mic_format(void) {
    return (esp_codec_dev_sample_info_t){
        .sample_rate = s_duplex ? 24000 : 16000, .channel = 1, .bits_per_sample = 16
    };
}

static esp_codec_dev_sample_info_t speaker_format(void) {
    return (esp_codec_dev_sample_info_t){
        .sample_rate = s_play_rate, .channel = 1, .bits_per_sample = 16
    };
}

esp_err_t audio_capture_init(const audio_capture_config_t *config) {
    if (s_mic) return ESP_OK;
    if (config && (config->sample_rate != 16000 ||
                   config->bits_per_sample != 16 || config->channel_count != 1)) {
        return ESP_ERR_NOT_SUPPORTED;
    }

    /* Board owns the bus shared with the PMIC for the entire boot. */
    i2c_master_bus_handle_t bus = board_cores3_lite_audio_bus();
    esp_err_t err = bus ? ESP_OK : ESP_ERR_INVALID_STATE;
    if (err != ESP_OK) goto fail;

    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(BOARD_I2S_PORT, I2S_ROLE_MASTER);
    chan_cfg.dma_desc_num = AUDIO_DMA_DESCRIPTORS;
    chan_cfg.dma_frame_num = AUDIO_DMA_SAMPLES;
    chan_cfg.auto_clear_after_cb = true;
    err = i2s_new_channel(&chan_cfg, &s_tx, &s_rx);
    if (err != ESP_OK) goto fail;
    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(16000),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT,
                                                      I2S_SLOT_MODE_MONO),
        .gpio_cfg = {
            .mclk = BOARD_I2S_MCLK_GPIO,
            .bclk = BOARD_I2S_BCLK_GPIO,
            .ws = BOARD_I2S_LRCK_GPIO,
            .dout = BOARD_I2S_DOUT_GPIO,
            .din = BOARD_I2S_DIN_GPIO,
        },
    };
    err = i2s_channel_init_std_mode(s_tx, &std_cfg);
    if (err != ESP_OK) goto fail;
    err = i2s_channel_init_std_mode(s_rx, &std_cfg);
    if (err != ESP_OK) goto fail;
    err = i2s_channel_enable(s_rx);
    if (err != ESP_OK) goto fail;
    err = i2s_channel_enable(s_tx);
    if (err != ESP_OK) goto fail;

    audio_codec_i2s_cfg_t i2s_cfg = {
        .port = BOARD_I2S_PORT, .rx_handle = s_rx, .tx_handle = s_tx
    };
    s_data = audio_codec_new_i2s_data(&i2s_cfg);
    if (!s_data || !make_codecs(bus, &s_codecs)) {
        err = ESP_FAIL;
        goto fail;
    }
    s_mic = esp_codec_dev_new(&(esp_codec_dev_cfg_t){
        .dev_type = ESP_CODEC_DEV_TYPE_IN, .codec_if = s_codecs.mic, .data_if = s_data
    });
    s_spk = esp_codec_dev_new(&(esp_codec_dev_cfg_t){
        .dev_type = ESP_CODEC_DEV_TYPE_OUT, .codec_if = s_codecs.speaker, .data_if = s_data
    });
    if (!s_mic || !s_spk) { err = ESP_FAIL; goto fail; }
    esp_codec_dev_sample_info_t fs = mic_format();
    if (esp_codec_dev_open(s_mic, &fs) != ESP_CODEC_DEV_OK) {
        err = ESP_FAIL; goto fail;
    }
    esp_codec_dev_set_in_gain(s_mic, 30.0f);
    voice_volume_set(voice_settings_load_volume());
    ESP_LOGI(TAG, "I2S capture ready at 16 kHz");
    return ESP_OK;

fail:
    ESP_LOGE(TAG, "audio initialization failed: %s", esp_err_to_name(err));
    audio_capture_deinit();
    return err;
}

esp_err_t audio_capture_start(void) {
    if (!s_mic || s_playback_state == AUDIO_PLAYBACK_STATE_STARTED) return ESP_ERR_INVALID_STATE;
    s_capture_state = AUDIO_CAPTURE_STATE_STARTED;
    return ESP_OK;
}

esp_err_t audio_capture_stop(void) {
    s_capture_state = AUDIO_CAPTURE_STATE_STOPPED;
    return ESP_OK;
}

size_t audio_capture_read(uint8_t *data, size_t size, uint32_t timeout_ms) {
    if (s_capture_state != AUDIO_CAPTURE_STATE_STARTED || !data || !size) return 0;
    size_t got = 0;
    esp_err_t err = i2s_channel_read(s_rx, data, size, &got, timeout_ms);
    if (err != ESP_OK && err != ESP_ERR_TIMEOUT) {
        ESP_LOGW(TAG, "microphone read: %s", esp_err_to_name(err));
    }
    return got;
}

audio_capture_state_t audio_capture_get_state(void) { return s_capture_state; }

esp_err_t audio_capture_deinit(void) {
    s_capture_state = AUDIO_CAPTURE_STATE_STOPPED;
    if (s_mic) { esp_codec_dev_close(s_mic); esp_codec_dev_delete(s_mic); s_mic = NULL; }
    if (s_spk) { esp_codec_dev_close(s_spk); esp_codec_dev_delete(s_spk); s_spk = NULL; }
    if (s_codecs.speaker && s_codecs.speaker != s_codecs.mic)
        audio_codec_delete_codec_if(s_codecs.speaker);
    if (s_codecs.mic) audio_codec_delete_codec_if(s_codecs.mic);
    if (s_codecs.speaker_ctrl && s_codecs.speaker_ctrl != s_codecs.mic_ctrl)
        audio_codec_delete_ctrl_if(s_codecs.speaker_ctrl);
    if (s_codecs.mic_ctrl) audio_codec_delete_ctrl_if(s_codecs.mic_ctrl);
    s_codecs = (board_audio_codecs_t){0};
    if (s_data) {
        audio_codec_delete_data_if(s_data);
        s_data = NULL;
    }
    if (s_rx) { i2s_channel_disable(s_rx); i2s_del_channel(s_rx); s_rx = NULL; }
    if (s_tx) { i2s_channel_disable(s_tx); i2s_del_channel(s_tx); s_tx = NULL; }
    return ESP_OK;
}

esp_err_t audio_playback_init(const audio_playback_config_t *config) {
    if (!s_mic || !s_spk) return ESP_ERR_INVALID_STATE;
    if (config) {
        if (config->sample_rate != 24000 || config->bits_per_sample != 16 ||
            config->channel_count != 1) return ESP_ERR_NOT_SUPPORTED;
        s_play_rate = config->sample_rate;
    }
    return ESP_OK;
}

esp_err_t audio_playback_start(void) {
    if (!s_mic || !s_spk) return ESP_ERR_INVALID_STATE;
    if (s_playback_state == AUDIO_PLAYBACK_STATE_STARTED) return ESP_OK;
    s_capture_state = AUDIO_CAPTURE_STATE_STOPPED;
    esp_codec_dev_close(s_mic);
    esp_codec_dev_sample_info_t fs = speaker_format();
    int ret = esp_codec_dev_open(s_spk, &fs);
    if (ret != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "speaker open at %d Hz failed: %d", s_play_rate, ret);
        fs = mic_format();
        esp_codec_dev_open(s_mic, &fs);
        return ESP_FAIL;
    }
    ret = esp_codec_dev_set_out_vol(s_spk, SPEAKER_CODEC_VOLUME);
    if (ret != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "speaker volume failed: %d", ret);
        esp_codec_dev_close(s_spk);
        fs = mic_format();
        esp_codec_dev_open(s_mic, &fs);
        return ESP_FAIL;
    }
    s_play_until_us = esp_timer_get_time();
    s_playback_state = AUDIO_PLAYBACK_STATE_STARTED;
    ESP_LOGI(TAG, "speaker ready: %d Hz, volume %d", s_play_rate, SPEAKER_CODEC_VOLUME);
    return ESP_OK;
}

esp_err_t audio_playback_write(const uint8_t *data, size_t size, uint32_t timeout_ms) {
    (void)timeout_ms; /* codec driver uses a bounded 1000 ms DMA wait */
    if (s_playback_state != AUDIO_PLAYBACK_STATE_STARTED) return ESP_ERR_INVALID_STATE;
    if (!data || !size || (size & 1) || size > INT_MAX) return ESP_ERR_INVALID_ARG;
    int16_t *scaled = size <= sizeof(playback_scratch) ? playback_scratch : malloc(size);
    if (!scaled) return ESP_ERR_NO_MEM;
    voice_volume_apply(data, scaled, size / sizeof(int16_t), voice_volume_get());
    int64_t before = esp_timer_get_time();
    int ret = esp_codec_dev_write(s_spk, scaled, (int)size);
    if (scaled != playback_scratch) free(scaled);
    if (ret != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "speaker write failed: %d", ret);
        return ESP_FAIL;
    }
    if (s_play_until_us < before) s_play_until_us = before;
    s_play_until_us += (int64_t)(size / sizeof(int16_t)) * 1000000 / s_play_rate;
    return ESP_OK;
}

int audio_playback_get_buffer_level(void) {
    if (s_playback_state != AUDIO_PLAYBACK_STATE_STARTED) return 0;
    int64_t remaining_us = s_play_until_us - esp_timer_get_time();
    return remaining_us > 0 ? (int)((remaining_us * s_play_rate + 999999) / 1000000) : 0;
}

audio_playback_state_t audio_playback_get_state(void) { return s_playback_state; }

esp_err_t audio_playback_stop(void) {
    if (s_playback_state != AUDIO_PLAYBACK_STATE_STARTED) return ESP_OK;
    esp_codec_dev_close(s_spk);
    esp_codec_dev_sample_info_t fs = mic_format();
    int ret = esp_codec_dev_open(s_mic, &fs);
    s_playback_state = AUDIO_PLAYBACK_STATE_STOPPED;
    s_play_until_us = 0;
    if (ret != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "microphone reopen failed: %d", ret);
        return ESP_FAIL;
    }
    return ESP_OK;
}

esp_err_t audio_playback_deinit(void) { return audio_capture_deinit(); }

esp_err_t audio_realtime_start(void) {
    if (!s_mic || !s_spk || s_playback_state != AUDIO_PLAYBACK_STATE_STOPPED)
        return ESP_ERR_INVALID_STATE;
    audio_capture_stop();
    esp_codec_dev_close(s_mic);
    s_duplex = true;
    esp_codec_dev_sample_info_t fs = mic_format();
    int result = esp_codec_dev_open(s_mic, &fs);
    const char *stage = "microphone";
    if (result == ESP_CODEC_DEV_OK) {
        stage = "speaker";
        fs = mic_format();
        result = esp_codec_dev_open(s_spk, &fs);
    }
    if (result == ESP_CODEC_DEV_OK) {
        stage = "volume";
        result = esp_codec_dev_set_out_vol(s_spk, SPEAKER_CODEC_VOLUME);
    }
    if (result != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "duplex %s failed: %d", stage, result);
        audio_realtime_stop();
        return result;
    }
    s_capture_state = AUDIO_CAPTURE_STATE_STARTED;
    s_playback_state = AUDIO_PLAYBACK_STATE_STARTED;
    return ESP_OK;
}

void audio_realtime_stop(void) {
    if (!s_duplex) return;
    s_capture_state = AUDIO_CAPTURE_STATE_STOPPED;
    s_playback_state = AUDIO_PLAYBACK_STATE_STOPPED;
    esp_codec_dev_close(s_spk);
    esp_codec_dev_close(s_mic);
    s_duplex = false;
    s_play_until_us = 0;
    esp_codec_dev_sample_info_t fs = mic_format();
    esp_codec_dev_open(s_mic, &fs);
}

esp_err_t audio_realtime_write(const int16_t *pcm, size_t count) {
    size_t written = 0;
    if (!s_duplex) return ESP_ERR_INVALID_STATE;
    if (!pcm || !count || count > SIZE_MAX / sizeof(*pcm)) return ESP_ERR_INVALID_ARG;
    size_t size = count * sizeof(*pcm);
    int16_t *scaled = size <= sizeof(realtime_scratch) ? realtime_scratch : malloc(size);
    if (!scaled) return ESP_ERR_NO_MEM;
    voice_volume_apply(pcm, scaled, count, voice_volume_get());
    esp_err_t err = i2s_channel_write(s_tx, scaled, size, &written, 50);
    if (scaled != realtime_scratch) free(scaled);
    return err == ESP_OK && written == size ? ESP_OK : ESP_FAIL;
}

void audio_realtime_clear(void) {
    if (!s_duplex) return;
    /* Mute the queued DMA contents before restarting the transmitter. */
    if (i2s_channel_disable(s_tx) != ESP_OK) return;
    static const int16_t silence[AUDIO_DMA_SAMPLES] = {0};
    for (unsigned i = 0; i < AUDIO_DMA_DESCRIPTORS; ++i) {
        size_t loaded = 0;
        if (i2s_channel_preload_data(s_tx, silence, sizeof(silence), &loaded) != ESP_OK ||
            loaded != sizeof(silence)) break;
    }
    i2s_channel_enable(s_tx);
}
