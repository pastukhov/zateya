#include "audio_capture.h"
#include "board_capsule.h"

#include "driver/i2s_pdm.h"
#include "esp_log.h"
#include "esp_attr.h"

static const char *TAG = "audio_capsule";
static i2s_chan_handle_t s_rx;
static bool s_enabled;
static DRAM_ATTR volatile bool s_overflow;

static bool IRAM_ATTR receive_overflow(i2s_chan_handle_t channel, i2s_event_data_t *event,
                                       void *user_data) {
  (void)channel;
  (void)event;
  (void)user_data;
  s_overflow = true;
  return false;
}
static audio_capture_state_t s_state = AUDIO_CAPTURE_STATE_STOPPED;

esp_err_t audio_capture_init(const audio_capture_config_t *config) {
  if (config && (config->sample_rate != 16000 || config->bits_per_sample != 16 ||
                 config->channel_count != 1)) return ESP_ERR_NOT_SUPPORTED;
  if (s_rx) return ESP_OK;

  i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
  channel.dma_desc_num = config && config->queue_size > 8 ? config->queue_size : 8;
  channel.dma_frame_num = config && config->buffer_frame_size > 0 ? config->buffer_frame_size : 512;
  esp_err_t err = i2s_new_channel(&channel, NULL, &s_rx);
  if (err == ESP_OK) {
    i2s_pdm_rx_config_t pdm = {
      .clk_cfg = I2S_PDM_RX_CLK_DEFAULT_CONFIG(16000),
      .slot_cfg = I2S_PDM_RX_SLOT_PCM_FMT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT,
                                                        I2S_SLOT_MODE_MONO),
      .gpio_cfg = {
        .clk = CAPSULE_PDM_CLK_GPIO,
        .din = CAPSULE_PDM_DATA_GPIO,
      },
    };
    /* SELECT is grounded on U9; Knowles SPM1423 outputs Data_L, IDF names
     * this slot LEFT. 8S decimation gives 1.024 MHz (within 1-3.25 MHz). */
    pdm.slot_cfg.slot_mask = CAPSULE_PDM_SELECT_LEVEL == 0 ? I2S_PDM_SLOT_LEFT : I2S_PDM_SLOT_RIGHT;
    err = i2s_channel_init_pdm_rx_mode(s_rx, &pdm);
    if (err == ESP_OK) {
      const i2s_event_callbacks_t callbacks = {
        .on_recv_q_ovf = receive_overflow,
      };
      err = i2s_channel_register_event_callback(s_rx, &callbacks, NULL);
    }
  }
  if (err != ESP_OK) {
    if (s_rx) {
      i2s_del_channel(s_rx);
      s_rx = NULL;
    }
    s_state = AUDIO_CAPTURE_STATE_ERROR;
    return err;
  }
  s_state = AUDIO_CAPTURE_STATE_STOPPED;
  return ESP_OK;
}

esp_err_t audio_capture_start(void) {
  if (!s_rx) return ESP_ERR_INVALID_STATE;
  if (s_enabled) return s_state == AUDIO_CAPTURE_STATE_STARTED ? ESP_OK : ESP_ERR_INVALID_STATE;
  s_overflow = false;
  esp_err_t err = i2s_channel_enable(s_rx);
  s_enabled = err == ESP_OK;
  s_state = s_enabled ? AUDIO_CAPTURE_STATE_STARTED : AUDIO_CAPTURE_STATE_ERROR;
  return err;
}

esp_err_t audio_capture_stop(void) {
  if (s_enabled) {
    esp_err_t err = i2s_channel_disable(s_rx);
    if (err != ESP_OK) {
      s_state = AUDIO_CAPTURE_STATE_ERROR;
      return err;
    }
    s_enabled = false;
    if (s_overflow) {
      ESP_LOGW(TAG, "microphone receive queue overflow");
      s_state = AUDIO_CAPTURE_STATE_ERROR;
      return ESP_FAIL;
    }
  }
  s_state = AUDIO_CAPTURE_STATE_STOPPED;
  return ESP_OK;
}

size_t audio_capture_read(uint8_t *data, size_t size, uint32_t timeout_ms) {
  size &= ~(size_t)1;
  if (s_state != AUDIO_CAPTURE_STATE_STARTED || !data || !size) return 0;
  size_t got = 0;
  esp_err_t err = i2s_channel_read(s_rx, data, size, &got, timeout_ms);
  if (err != ESP_OK && err != ESP_ERR_TIMEOUT) {
    ESP_LOGW(TAG, "microphone read: %s", esp_err_to_name(err));
    s_state = AUDIO_CAPTURE_STATE_ERROR;
    return 0;
  }
  return got & ~(size_t)1;
}

audio_capture_state_t audio_capture_get_state(void) {
  return s_state;
}

esp_err_t audio_capture_deinit(void) {
  esp_err_t err = audio_capture_stop();
  if (s_enabled) return err;
  if (s_rx) {
    esp_err_t deleted = i2s_del_channel(s_rx);
    if (deleted == ESP_OK) s_rx = NULL;
    else {
      s_state = AUDIO_CAPTURE_STATE_ERROR;
      return deleted;
    }
  }
  return err;
}
