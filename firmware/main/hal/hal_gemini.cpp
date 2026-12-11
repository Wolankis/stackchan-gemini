/*
 * SPDX-FileCopyrightText: 2026 StackChan Gemini Contributors
 *
 * SPDX-License-Identifier: MIT
 */
#include "hal.h"
#include "board/config.h"
#include "board/hal_bridge.h"
#include "utils/local_network/avatar_socket.h"
#include <ArduinoJson.hpp>
#include <audio/audio_codec.h>
#include <board.h>
#include <esp_heap_caps.h>
#include <esp_log.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>
#include <jpg/image_to_jpeg.h>
#include <mooncake_log.h>
#include <sdkconfig.h>
#include <settings.h>
#include <stackchan/stackchan.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstring>
#include <memory>
#include <mutex>
#include <queue>
#include <string>
#include <vector>

static const std::string_view _tag = "HAL-Gemini";

namespace {

constexpr const char* kGeminiSettingsNs   = "gemini";
constexpr const char* kGeminiUrlKey       = "bridge_url";
constexpr const char* kGeminiTokenKey     = "auth_token";
constexpr const char* kGeminiAutoBootKey  = "start_on_boot";

constexpr uint8_t kFrameAudioPcm24k = 0x01;
constexpr uint8_t kFrameCameraJpeg  = 0x02;

// 20 ms at 24 kHz = 480 mono int16 samples (960 bytes)
constexpr size_t kCaptureChunkFrames = 480;
constexpr size_t kMaxPlaybackQueue   = 96;

#ifndef CONFIG_GEMINI_BRIDGE_URL
#define CONFIG_GEMINI_BRIDGE_URL "ws://192.168.1.100:8765/ws/stackchan"
#endif

#ifndef CONFIG_GEMINI_BRIDGE_TOKEN
#define CONFIG_GEMINI_BRIDGE_TOKEN ""
#endif

#ifndef CONFIG_GEMINI_START_ON_BOOT
#define CONFIG_GEMINI_START_ON_BOOT 0
#endif

class GeminiBridgeClient {
public:
    GeminiBridgeClient() = default;

    ~GeminiBridgeClient()
    {
        stop();
    }

    void start(const GeminiConfig_t& cfg)
    {
        _config   = cfg;
        _stopping = false;

        // Subscribe to physical robot sensors and forward them to Gemini Bridge
        _head_pet_conn = GetHAL().onHeadPetGesture.connect([this](HeadPetGesture gesture) {
            const char* name = nullptr;
            switch (gesture) {
                case HeadPetGesture::Press:         name = "press"; break;
                case HeadPetGesture::Release:       name = "release"; break;
                case HeadPetGesture::SwipeForward:  name = "swipe_forward"; break;
                case HeadPetGesture::SwipeBackward: name = "swipe_backward"; break;
                default: break;
            }
            if (name) {
                ArduinoJson::JsonDocument doc;
                doc["type"]    = "sensor";
                doc["sensor"]  = "head_touch";
                doc["gesture"] = name;
                sendJson(doc);
            }
        });

        _imu_conn = GetHAL().onImuMotionEvent.connect([this](ImuMotionEvent evt) {
            const char* name = nullptr;
            switch (evt) {
                case ImuMotionEvent::Shake:  name = "shake"; break;
                case ImuMotionEvent::PickUp: name = "pickup"; break;
                default: break;
            }
            if (name) {
                ArduinoJson::JsonDocument doc;
                doc["type"]   = "sensor";
                doc["sensor"] = "imu";
                doc["event"]  = name;
                sendJson(doc);
            }
        });

        _nfc_conn = GetHAL().onNfcTagDetected.connect([this](const NfcTagEvent& evt) {
            ArduinoJson::JsonDocument doc;
            doc["type"]     = "sensor";
            doc["sensor"]   = "nfc";
            doc["uid"]      = evt.uid;
            doc["tag_type"] = evt.tagType;
            sendJson(doc);
        });

        _conn_stopped = xSemaphoreCreateBinary();
        _mic_stopped  = xSemaphoreCreateBinary();
        _spk_stopped  = xSemaphoreCreateBinary();

        xTaskCreatePinnedToCoreWithCaps(_connTaskEntry, "gemini_ws", 8192, this, 3, &_conn_task, 0, MALLOC_CAP_SPIRAM);
        xTaskCreatePinnedToCoreWithCaps(_micTaskEntry, "gemini_mic", 6144, this, 4, &_mic_task, 1, MALLOC_CAP_SPIRAM);
        xTaskCreatePinnedToCoreWithCaps(_spkTaskEntry, "gemini_spk", 6144, this, 4, &_spk_task, 1, MALLOC_CAP_SPIRAM);
    }

    void stop()
    {
        if (_stopping.exchange(true)) {
            return;
        }

        if (_head_pet_conn >= 0) {
            GetHAL().onHeadPetGesture.disconnect(_head_pet_conn);
            _head_pet_conn = -1;
        }
        if (_imu_conn >= 0) {
            GetHAL().onImuMotionEvent.disconnect(_imu_conn);
            _imu_conn = -1;
        }
        if (_nfc_conn >= 0) {
            GetHAL().onNfcTagDetected.disconnect(_nfc_conn);
            _nfc_conn = -1;
        }

        if (_conn_task && _conn_stopped) {
            xSemaphoreTake(_conn_stopped, pdMS_TO_TICKS(3000));
            vSemaphoreDelete(_conn_stopped);
            _conn_stopped = nullptr;
            _conn_task    = nullptr;
        }
        if (_mic_task && _mic_stopped) {
            xSemaphoreTake(_mic_stopped, pdMS_TO_TICKS(3000));
            vSemaphoreDelete(_mic_stopped);
            _mic_stopped = nullptr;
            _mic_task    = nullptr;
        }
        if (_spk_task && _spk_stopped) {
            xSemaphoreTake(_spk_stopped, pdMS_TO_TICKS(3000));
            vSemaphoreDelete(_spk_stopped);
            _spk_stopped = nullptr;
            _spk_task    = nullptr;
        }

        {
            std::lock_guard<std::mutex> lock(_socket_mutex);
            _socket.reset();
        }
        clearPlaybackQueue();
    }

    void triggerManualPhoto()
    {
        _capture_photo_requested = true;
    }

    void setMicMuted(bool muted)
    {
        _mic_muted = muted;
    }

    bool isConnected() const
    {
        return _connected.load();
    }

private:
    GeminiConfig_t _config;
    std::shared_ptr<local_network::AvatarSocket> _socket;
    std::mutex _socket_mutex;
    std::mutex _send_mutex;

    std::atomic_bool _stopping{false};
    std::atomic_bool _connected{false};
    std::atomic_bool _mic_muted{false};
    std::atomic_bool _is_speaking{false};
    std::atomic_bool _camera_stream_enabled{false};
    std::atomic_uint32_t _camera_interval_ms{1500};
    std::atomic_bool _capture_photo_requested{false};

    TaskHandle_t _conn_task         = nullptr;
    TaskHandle_t _mic_task          = nullptr;
    TaskHandle_t _spk_task          = nullptr;
    SemaphoreHandle_t _conn_stopped = nullptr;
    SemaphoreHandle_t _mic_stopped  = nullptr;
    SemaphoreHandle_t _spk_stopped  = nullptr;

    int _head_pet_conn = -1;
    int _imu_conn      = -1;
    int _nfc_conn      = -1;

    std::mutex _playback_mutex;
    std::queue<std::vector<int16_t>> _playback_queue;

    std::shared_ptr<local_network::AvatarSocket> getSocket()
    {
        std::lock_guard<std::mutex> lock(_socket_mutex);
        return _socket;
    }

    bool sendJson(const ArduinoJson::JsonDocument& doc)
    {
        if (!_connected) return false;
        auto sock = getSocket();
        if (!sock) return false;

        std::string text;
        ArduinoJson::serializeJson(doc, text);
        std::lock_guard<std::mutex> lock(_send_mutex);
        if (!sock->Send(text)) {
            _connected = false;
            return false;
        }
        return true;
    }

    bool sendBinaryFrame(uint8_t frameType, const uint8_t* payload, size_t len)
    {
        if (!_connected) return false;
        auto sock = getSocket();
        if (!sock) return false;

        std::vector<uint8_t> packet(1 + len);
        packet[0] = frameType;
        if (len > 0 && payload != nullptr) {
            memcpy(packet.data() + 1, payload, len);
        }
        std::lock_guard<std::mutex> lock(_send_mutex);
        if (!sock->SendBinary(packet.data(), packet.size())) {
            _connected = false;
            return false;
        }
        return true;
    }

    void clearPlaybackQueue()
    {
        std::lock_guard<std::mutex> lock(_playback_mutex);
        while (!_playback_queue.empty()) {
            _playback_queue.pop();
        }
        _is_speaking = false;
    }

    void enqueuePlaybackPcm(const uint8_t* data, size_t len)
    {
        size_t sample_count = len / sizeof(int16_t);
        if (sample_count == 0) return;

        std::vector<int16_t> samples(sample_count);
        memcpy(samples.data(), data, sample_count * sizeof(int16_t));

        std::lock_guard<std::mutex> lock(_playback_mutex);
        while (_playback_queue.size() >= kMaxPlaybackQueue) {
            _playback_queue.pop();
        }
        _playback_queue.push(std::move(samples));
    }

    void connectOnce()
    {
        auto* net = Board::GetInstance().GetNetwork();
        if (!net) return;

        std::string device_id = GetHAL().getFactoryMacString();
        std::string uri       = _config.bridgeUrl;
        char sep              = uri.find('?') == std::string::npos ? '?' : '&';
        uri += fmt::format("{}device_id={}", sep, device_id);
        if (!_config.authToken.empty()) {
            uri += fmt::format("&token={}", _config.authToken);
        }

        auto sock = std::make_shared<local_network::AvatarSocket>(
            *net, 2, local_network::AvatarSocket::RemoteSendTimeoutMs);

        if (!_config.authToken.empty()) {
            std::string bearer = "Bearer " + _config.authToken;
            sock->SetHeader("Authorization", bearer.c_str());
        }

        sock->OnConnected([this, device_id]() {
            _connected = true;
            mclog::tagInfo(_tag, "Connected to Gemini Bridge");
            GetHAL().onGeminiState.emit("listening", "Conectado a Gemini");

            ArduinoJson::JsonDocument hello;
            hello["type"]       = "hello";
            hello["device_id"]  = device_id;
            hello["fw_version"] = FIRMWARE_VERSION;
            auto caps           = hello["capabilities"].to<ArduinoJson::JsonArray>();
            caps.add("audio_pcm24k");
            caps.add("camera_jpeg");
            caps.add("servos");
            caps.add("avatar");
            caps.add("leds");
            caps.add("head_touch");
            caps.add("imu");
            caps.add("nfc");
            sendJson(hello);
        });

        sock->OnDisconnected([this]() {
            _connected = false;
            clearPlaybackQueue();
            mclog::tagWarn(_tag, "Disconnected from Gemini Bridge");
            GetHAL().onGeminiState.emit("connecting", "Reconectando...");
        });

        sock->OnData([this](const char* data, size_t len, bool binary) {
            if (_stopping || len == 0) return;
            if (binary) {
                auto frame_type = static_cast<uint8_t>(data[0]);
                if (frame_type == kFrameAudioPcm24k && len > 1) {
                    enqueuePlaybackPcm(reinterpret_cast<const uint8_t*>(data + 1), len - 1);
                }
            } else {
                handleJsonCommand(std::string_view(data, len));
            }
        });

        {
            std::lock_guard<std::mutex> lock(_socket_mutex);
            _socket = sock;
        }

        mclog::tagInfo(_tag, "Connecting to {}", _config.bridgeUrl);
        if (!sock->Connect(uri.c_str())) {
            _connected = false;
            mclog::tagWarn(_tag, "Connect failed, will retry in 5s");
            GetHAL().onGeminiState.emit("error", "Sin conexión al Bridge");
        }
    }

    void handleJsonCommand(std::string_view jsonText)
    {
        ArduinoJson::JsonDocument doc;
        auto err = ArduinoJson::deserializeJson(doc, jsonText.data(), jsonText.size());
        if (err) {
            mclog::tagWarn(_tag, "JSON parse error: {}", err.c_str());
            return;
        }

        std::string_view type = doc["type"] | "";

        if (type == "state") {
            std::string_view state = doc["state"] | "";
            std::string_view msg   = doc["message"] | "";
            GetHAL().onGeminiState.emit(state, msg);
        } else if (type == "speech_text") {
            std::string_view role = doc["role"] | "assistant";
            std::string_view text = doc["text"] | "";
            GetHAL().onGeminiSpeechText.emit(role, text);
        } else if (type == "audio_clear") {
            clearPlaybackQueue();
            GetHAL().onGeminiMouthLevel.emit(0);
        } else if (type == "set_emotion") {
            std::string_view emo = doc["emotion"] | "neutral";
            uint32_t duration_ms = doc["duration_ms"] | 0u;
            GetHAL().onGeminiEmotion.emit(emo, duration_ms);
        } else if (type == "set_head_angles") {
            int yaw   = doc["yaw"].is<int>() ? doc["yaw"].as<int>() : -9999;
            int pitch = doc["pitch"].is<int>() ? doc["pitch"].as<int>() : -9999;
            int speed = doc["speed"] | 180;
            GetHAL().onGeminiHeadAngles.emit(yaw, pitch, speed);
        } else if (type == "get_head_angles") {
            int current_yaw   = 0;
            int current_pitch = 0;
            {
                LvglLockGuard lock;
                auto& motion  = GetStackChan().motion();
                current_yaw   = motion.yawServo().getCurrentAngle() / 10;
                current_pitch = motion.pitchServo().getCurrentAngle() / 10;
            }
            ArduinoJson::JsonDocument reply;
            reply["type"]    = "head_state";
            reply["yaw"]     = current_yaw;
            reply["pitch"]   = current_pitch;
            reply["call_id"] = doc["call_id"] | "";
            sendJson(reply);
        } else if (type == "play_gesture") {
            std::string_view gesture = doc["gesture"] | "nod";
            GetHAL().onGeminiGesture.emit(gesture);
        } else if (type == "set_led_color") {
            uint8_t r               = static_cast<uint8_t>(std::clamp(doc["r"] | 0, 0, 168));
            uint8_t g               = static_cast<uint8_t>(std::clamp(doc["g"] | 0, 0, 168));
            uint8_t b               = static_cast<uint8_t>(std::clamp(doc["b"] | 0, 0, 168));
            std::string_view effect = doc["effect"] | "solid";
            GetHAL().onGeminiLed.emit(r, g, b, effect);
        } else if (type == "capture_photo") {
            _capture_photo_requested = true;
        } else if (type == "set_camera_stream") {
            _camera_stream_enabled = doc["enabled"] | false;
            _camera_interval_ms    = std::clamp<uint32_t>(doc["interval_ms"] | 1500u, 800u, 10000u);
        } else if (type == "reminder_alert") {
            std::string_view msg = doc["message"] | "¡Recordatorio!";
            GetHAL().onGeminiReminder.emit(msg);
        }
    }

    void captureAndSendJpeg()
    {
        if (!_connected) return;
        auto* camera = hal_bridge::board_get_camera();
        if (!camera) return;

        auto frame_lock = camera->TryLockFrame();
        if (!frame_lock.owns_lock()) return;

        if (!camera->StreamCaptures()) return;

        uint8_t* jpeg_data = nullptr;
        size_t jpeg_len    = 0;
        bool encoded       = image_to_jpeg(
            const_cast<uint8_t*>(camera->GetFrameData()),
            camera->GetFrameSize(),
            camera->GetFrameWidth(),
            camera->GetFrameHeight(),
            static_cast<v4l2_pix_fmt_t>(camera->GetFrameFormat()),
            22,
            &jpeg_data,
            &jpeg_len);
        if (encoded && jpeg_data && jpeg_len > 0) {
            sendBinaryFrame(kFrameCameraJpeg, jpeg_data, jpeg_len);
        }
        if (jpeg_data) {
            free(jpeg_data);
        }
    }

    static void _connTaskEntry(void* arg)
    {
        auto* self             = static_cast<GeminiBridgeClient*>(arg);
        uint32_t last_attempt  = 0;
        uint32_t last_ping     = 0;
        uint32_t last_cam_snap = 0;
        bool first_attempt     = true;

        while (!self->_stopping) {
            uint32_t now = GetHAL().millis();

            if (!self->_connected && (first_attempt || now - last_attempt >= 5000)) {
                first_attempt = false;
                last_attempt  = now;
                self->connectOnce();
            }

            if (self->_connected) {
                if (now - last_ping >= 10000) {
                    last_ping = now;
                    ArduinoJson::JsonDocument ping;
                    ping["type"] = "ping";
                    self->sendJson(ping);
                }

                if (self->_capture_photo_requested.exchange(false)) {
                    self->captureAndSendJpeg();
                    last_cam_snap = now;
                } else if (self->_camera_stream_enabled && now - last_cam_snap >= self->_camera_interval_ms) {
                    self->captureAndSendJpeg();
                    last_cam_snap = now;
                }
            }

            vTaskDelay(pdMS_TO_TICKS(50));
        }

        if (self->_conn_stopped) xSemaphoreGive(self->_conn_stopped);
        vTaskDelete(nullptr);
    }

    static void _micTaskEntry(void* arg)
    {
        auto* self  = static_cast<GeminiBridgeClient*>(arg);
        auto* codec = Board::GetInstance().GetAudioCodec();
        if (!codec) {
            mclog::tagError(_tag, "Audio codec unavailable for mic task");
            if (self->_mic_stopped) xSemaphoreGive(self->_mic_stopped);
            vTaskDelete(nullptr);
            return;
        }

        const size_t input_channels = std::max(codec->input_channels(), 1);
        std::vector<int16_t> raw_chunk(kCaptureChunkFrames * input_channels);
        std::vector<int16_t> mono_chunk(kCaptureChunkFrames);

        codec->EnableInput(true);

        while (!self->_stopping) {
            if (!self->_connected || self->_mic_muted) {
                vTaskDelay(pdMS_TO_TICKS(40));
                continue;
            }

            if (!codec->InputData(raw_chunk)) {
                vTaskDelay(pdMS_TO_TICKS(10));
                continue;
            }

            int64_t sum_sq = 0;
            for (size_t i = 0; i < kCaptureChunkFrames; ++i) {
                int16_t sample = raw_chunk[i * input_channels];
                mono_chunk[i]  = sample;
                sum_sq += static_cast<int64_t>(sample) * sample;
            }

            // Simple echo guard while speaker is playing unless user speaks loudly (barge-in)
            if (self->_is_speaking) {
                double rms = std::sqrt(static_cast<double>(sum_sq) / kCaptureChunkFrames);
                if (rms < 2400.0) {
                    continue;
                }
            }

            self->sendBinaryFrame(
                kFrameAudioPcm24k,
                reinterpret_cast<const uint8_t*>(mono_chunk.data()),
                mono_chunk.size() * sizeof(int16_t));
        }

        codec->EnableInput(false);
        if (self->_mic_stopped) xSemaphoreGive(self->_mic_stopped);
        vTaskDelete(nullptr);
    }

    static void _spkTaskEntry(void* arg)
    {
        auto* self  = static_cast<GeminiBridgeClient*>(arg);
        auto* codec = Board::GetInstance().GetAudioCodec();
        if (!codec) {
            mclog::tagError(_tag, "Audio codec unavailable for speaker task");
            if (self->_spk_stopped) xSemaphoreGive(self->_spk_stopped);
            vTaskDelete(nullptr);
            return;
        }

        codec->EnableOutput(true);
        uint32_t last_audio_ms = 0;

        while (!self->_stopping) {
            std::vector<int16_t> chunk;
            {
                std::lock_guard<std::mutex> lock(self->_playback_mutex);
                if (!self->_playback_queue.empty()) {
                    chunk = std::move(self->_playback_queue.front());
                    self->_playback_queue.pop();
                }
            }

            if (chunk.empty()) {
                if (self->_is_speaking && (GetHAL().millis() - last_audio_ms > 220)) {
                    self->_is_speaking = false;
                    GetHAL().onGeminiMouthLevel.emit(0);
                }
                vTaskDelay(pdMS_TO_TICKS(10));
                continue;
            }

            self->_is_speaking = true;
            last_audio_ms      = GetHAL().millis();

            // Compute chunk RMS for smooth real-time avatar lip-sync (0-100)
            int64_t sum_sq = 0;
            for (int16_t s : chunk) {
                sum_sq += static_cast<int64_t>(s) * s;
            }
            double rms = std::sqrt(static_cast<double>(sum_sq) / chunk.size());
            int mouth  = std::clamp(static_cast<int>((rms / 7500.0) * 100.0), 8, 100);
            GetHAL().onGeminiMouthLevel.emit(mouth);

            codec->OutputData(chunk);
        }

        codec->EnableOutput(false);
        GetHAL().onGeminiMouthLevel.emit(0);
        if (self->_spk_stopped) xSemaphoreGive(self->_spk_stopped);
        vTaskDelete(nullptr);
    }
};

std::unique_ptr<GeminiBridgeClient> _gemini_client;

}  // namespace

GeminiConfig_t Hal::getGeminiConfig()
{
    Settings settings(kGeminiSettingsNs, false);
    GeminiConfig_t cfg;
    cfg.bridgeUrl   = settings.GetString(kGeminiUrlKey, CONFIG_GEMINI_BRIDGE_URL);
    cfg.authToken   = settings.GetString(kGeminiTokenKey, CONFIG_GEMINI_BRIDGE_TOKEN);
    cfg.startOnBoot = settings.GetBool(kGeminiAutoBootKey, CONFIG_GEMINI_START_ON_BOOT != 0);
    return cfg;
}

void Hal::setGeminiConfig(const GeminiConfig_t& config)
{
    Settings settings(kGeminiSettingsNs, true);
    settings.SetString(kGeminiUrlKey, config.bridgeUrl);
    settings.SetString(kGeminiTokenKey, config.authToken);
    settings.SetBool(kGeminiAutoBootKey, config.startOnBoot);
}

void Hal::startGeminiLiveService(std::function<void(std::string_view)> onStartLog)
{
    mclog::tagInfo(_tag, "start gemini live service");

    startNetwork(onStartLog);
    startSntp();

    if (onStartLog) {
        onStartLog("Connecting to\nGemini Bridge...");
    }

    stopGeminiLiveService();
    _gemini_client = std::make_unique<GeminiBridgeClient>();
    _gemini_client->start(getGeminiConfig());
}

void Hal::stopGeminiLiveService()
{
    if (_gemini_client) {
        _gemini_client->stop();
        _gemini_client.reset();
    }
}

void Hal::triggerGeminiPhotoCapture()
{
    if (_gemini_client) {
        _gemini_client->triggerManualPhoto();
    }
}
