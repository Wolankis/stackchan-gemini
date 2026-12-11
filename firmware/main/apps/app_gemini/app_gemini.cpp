/*
 * SPDX-FileCopyrightText: 2026 StackChan Gemini Contributors
 *
 * SPDX-License-Identifier: MIT
 */
#include "app_gemini.h"
#include <apps/common/common.h>
#include <assets/assets.h>
#include <hal/board/hal_bridge.h>
#include <hal/hal.h>
#include <mooncake_log.h>
#include <smooth_lvgl.hpp>
#include <stackchan/stackchan.h>
#include <algorithm>
#include <cmath>

using namespace mooncake;
using namespace smooth_ui_toolkit::lvgl_cpp;
using namespace stackchan;

namespace {

avatar::Emotion parse_emotion(std::string_view emo)
{
    if (emo == "happy") return avatar::Emotion::Happy;
    if (emo == "angry") return avatar::Emotion::Angry;
    if (emo == "sad") return avatar::Emotion::Sad;
    if (emo == "doubt") return avatar::Emotion::Doubt;
    if (emo == "sleepy") return avatar::Emotion::Sleepy;
    return avatar::Emotion::Neutral;
}

}  // namespace

AppGemini::AppGemini()
{
    setAppInfo().name = "GEMINI";
    // Reuse the official AI Agent icon binary so no extra asset packing is needed
    static auto icon  = assets::get_image("icon_ai_agent.bin");
    setAppInfo().icon = (void*)&icon;
    // Gemini accent blue
    static uint32_t theme_color = 0x4285F4;
    setAppInfo().userData       = (void*)&theme_color;
}

void AppGemini::onCreate()
{
    mclog::tagInfo(getAppInfo().name, "on create");
}

void AppGemini::onOpen()
{
    mclog::tagInfo(getAppInfo().name, "on open");

    std::unique_ptr<view::LoadingPage> loading_page;
    {
        LvglLockGuard lock;
        loading_page = std::make_unique<view::LoadingPage>(0x4285F4, 0x102347);
        loading_page->setMessage("Starting Gemini Live...");
    }

    GetHAL().startGeminiLiveService([&](std::string_view msg) {
        LvglLockGuard lock;
        loading_page->setMessage(msg);
    });

    LvglLockGuard lock;
    loading_page.reset();

    // Attach official StackChan expressive avatar
    auto avatar = std::make_unique<avatar::DefaultAvatar>();
    avatar->init(lv_screen_active());
    avatar->getPanel()->onClick().connect([this]() { _screen_clicked = true; });
    GetStackChan().attachAvatar(std::move(avatar));

    // Natural blinking & subtle breathing
    GetStackChan().addModifier(std::make_unique<BlinkModifier>());
    GetStackChan().addModifier(std::make_unique<BreathModifier>());

    // Enable smooth servo feedback sync
    auto& motion = GetStackChan().motion();
    motion.setAutoAngleSyncEnabled(true);
    motion.setAutoTorqueReleaseEnabled(true);

    // Bridge state updates
    GetHAL().onGeminiState.connect([this](std::string_view state, std::string_view msg) {
        LvglLockGuard lvgl_lock;
        if (!msg.empty()) {
            GetStackChan().addModifier(std::make_unique<TimedSpeechModifier>(std::string(msg), 3500));
        }
        std::lock_guard<std::mutex> guard(_mutex);
        if (state == "listening") {
            _led_r      = 0;
            _led_g      = 120;
            _led_b      = 168;
            _led_effect = LedEffect::Breath;
        } else if (state == "speaking") {
            _led_r      = 80;
            _led_g      = 168;
            _led_b      = 120;
            _led_effect = LedEffect::Solid;
        } else if (state == "thinking") {
            _led_r      = 120;
            _led_g      = 60;
            _led_b      = 168;
            _led_effect = LedEffect::Rainbow;
        } else if (state == "error") {
            _led_r      = 168;
            _led_g      = 20;
            _led_b      = 20;
            _led_effect = LedEffect::Breath;
        }
    });

    // Live speech subtitles
    GetHAL().onGeminiSpeechText.connect([](std::string_view role, std::string_view text) {
        if (text.empty()) return;
        LvglLockGuard lvgl_lock;
        std::string prefix = (role == "user") ? "You: " : "";
        GetStackChan().addModifier(
            std::make_unique<TimedSpeechModifier>(prefix + std::string(text), 4500));
    });

    // Real-time lip-sync driven by Gemini PCM output energy
    GetHAL().onGeminiMouthLevel.connect([this](int level) {
        std::lock_guard<std::mutex> guard(_mutex);
        _mouth_level = std::clamp(level, 0, 100);
        _mouth_dirty = true;
    });

    // Facial emotion control from Gemini Function Calling
    GetHAL().onGeminiEmotion.connect([](std::string_view emo, uint32_t duration_ms) {
        LvglLockGuard lvgl_lock;
        auto parsed = parse_emotion(emo);
        if (duration_ms > 0) {
            GetStackChan().addModifier(std::make_unique<TimedEmotionModifier>(parsed, duration_ms));
        } else {
            GetStackChan().avatar().setEmotion(parsed);
        }
    });

    // Servo head angle control from Gemini Function Calling
    GetHAL().onGeminiHeadAngles.connect([](int yaw, int pitch, int speed) {
        LvglLockGuard lvgl_lock;
        auto& m = GetStackChan().motion();
        if (pitch != -9999) {
            m.pitchServo().moveWithSpeed(std::clamp(pitch, 0, 90) * 10, speed);
        }
        if (yaw != -9999) {
            m.yawServo().moveWithSpeed(std::clamp(yaw, -128, 128) * 10, speed);
        }
    });

    // Expressive head gesture sequences
    GetHAL().onGeminiGesture.connect([this](std::string_view gesture) {
        std::lock_guard<std::mutex> guard(_mutex);
        startGesture(std::string(gesture));
    });

    // 12 RGB LEDs control
    GetHAL().onGeminiLed.connect([this](uint8_t r, uint8_t g, uint8_t b, std::string_view effect) {
        std::lock_guard<std::mutex> guard(_mutex);
        _led_r = r;
        _led_g = g;
        _led_b = b;
        if (effect == "breath") {
            _led_effect = LedEffect::Breath;
        } else if (effect == "rainbow") {
            _led_effect = LedEffect::Rainbow;
        } else if (effect == "off") {
            _led_effect = LedEffect::Off;
        } else {
            _led_effect = LedEffect::Solid;
        }
    });

    // Scheduled reminders triggered from Gemini Bridge
    GetHAL().onGeminiReminder.connect([](std::string_view msg) {
        {
            LvglLockGuard lvgl_lock;
            auto& av = GetStackChan().avatar();
            av.addDecorator(std::make_unique<view::ReminderView>(lv_screen_active(), msg));
        }
        hal_bridge::app_play_sound(OGG_NEW_NOTIFICATION);
    });

    view::create_home_indicator([this]() { close(); }, 0x8AB4F8, 0x102347);
    view::create_status_bar(0x8AB4F8, 0x102347);
}

void AppGemini::startGesture(const std::string& name)
{
    _gesture.name       = name;
    _gesture.step       = 0;
    _gesture.nextTickMs = GetHAL().millis();
    _gesture.active     = true;
}

void AppGemini::updateGesture()
{
    if (!_gesture.active) return;
    uint32_t now = GetHAL().millis();
    if (now < _gesture.nextTickMs) return;

    auto& m = GetStackChan().motion();
    if (_gesture.name == "nod") {
        if (_gesture.step == 0) {
            m.pitchServo().moveWithSpeed(220, 260);
            _gesture.nextTickMs = now + 350;
        } else if (_gesture.step == 1) {
            m.pitchServo().moveWithSpeed(40, 260);
            _gesture.nextTickMs = now + 350;
        } else {
            m.pitchServo().moveWithSpeed(100, 220);
            _gesture.active = false;
        }
    } else if (_gesture.name == "shake_head") {
        if (_gesture.step == 0) {
            m.yawServo().moveWithSpeed(-260, 280);
            _gesture.nextTickMs = now + 380;
        } else if (_gesture.step == 1) {
            m.yawServo().moveWithSpeed(260, 280);
            _gesture.nextTickMs = now + 380;
        } else {
            m.yawServo().moveWithSpeed(0, 220);
            _gesture.active = false;
        }
    } else if (_gesture.name == "look_around") {
        if (_gesture.step == 0) {
            m.yawServo().moveWithSpeed(-380, 180);
            m.pitchServo().moveWithSpeed(180, 180);
            _gesture.nextTickMs = now + 700;
        } else if (_gesture.step == 1) {
            m.yawServo().moveWithSpeed(380, 180);
            m.pitchServo().moveWithSpeed(150, 180);
            _gesture.nextTickMs = now + 700;
        } else {
            m.yawServo().moveWithSpeed(0, 180);
            m.pitchServo().moveWithSpeed(100, 180);
            _gesture.active = false;
        }
    } else if (_gesture.name == "happy_wiggle") {
        if (_gesture.step == 0) {
            m.yawServo().moveWithSpeed(-180, 320);
            m.pitchServo().moveWithSpeed(240, 320);
            _gesture.nextTickMs = now + 300;
        } else if (_gesture.step == 1) {
            m.yawServo().moveWithSpeed(180, 320);
            m.pitchServo().moveWithSpeed(140, 320);
            _gesture.nextTickMs = now + 300;
        } else {
            m.yawServo().moveWithSpeed(0, 240);
            m.pitchServo().moveWithSpeed(120, 240);
            _gesture.active = false;
        }
    } else if (_gesture.name == "sleepy_droop") {
        m.yawServo().moveWithSpeed(0, 120);
        m.pitchServo().moveWithSpeed(0, 120);
        _gesture.active = false;
    } else {
        // "center" or fallback
        m.yawServo().moveWithSpeed(0, 180);
        m.pitchServo().moveWithSpeed(100, 180);
        _gesture.active = false;
    }
    _gesture.step++;
}

void AppGemini::updateLedEffect()
{
    uint32_t now = GetHAL().millis();
    if (now - _last_led_tick < 60) return;
    _last_led_tick = now;

    uint8_t r = _led_r, g = _led_g, b = _led_b;
    if (_led_effect == LedEffect::Off) {
        r = g = b = 0;
    } else if (_led_effect == LedEffect::Breath) {
        float phase = 0.5f + 0.5f * std::sin(static_cast<float>(now) * 0.003f);
        float scale = 0.25f + 0.75f * phase;
        r           = static_cast<uint8_t>(_led_r * scale);
        g           = static_cast<uint8_t>(_led_g * scale);
        b           = static_cast<uint8_t>(_led_b * scale);
    } else if (_led_effect == LedEffect::Rainbow) {
        float t = static_cast<float>(now) * 0.004f;
        r       = static_cast<uint8_t>(84.0f * (1.0f + std::sin(t)));
        g       = static_cast<uint8_t>(84.0f * (1.0f + std::sin(t + 2.094f)));
        b       = static_cast<uint8_t>(84.0f * (1.0f + std::sin(t + 4.188f)));
    }

    GetStackChan().leftNeonLight().setColor(r, g, b);
    GetStackChan().rightNeonLight().setColor(r, g, b);
}

void AppGemini::onRunning()
{
    LvglLockGuard lvgl_lock;

    {
        std::lock_guard<std::mutex> guard(_mutex);
        if (_mouth_dirty && GetStackChan().hasAvatar()) {
            GetStackChan().avatar().mouth().setWeight(_mouth_level);
            _mouth_dirty = false;
        }
        updateGesture();
        updateLedEffect();
    }

    // Tapping the screen triggers an instant camera snapshot for Gemini Vision
    if (_screen_clicked) {
        _screen_clicked = false;
        GetHAL().triggerGeminiPhotoCapture();
        view::pop_a_toast("Foto enviada a Gemini", view::ToastType::Info, 1400);
    }

    GetStackChan().update();
    view::update_home_indicator();
    view::update_status_bar();
}

void AppGemini::onClose()
{
    mclog::tagInfo(getAppInfo().name, "on close");

    GetHAL().stopGeminiLiveService();

    {
        LvglLockGuard lock;
        GetStackChan().clearModifiers();
        GetStackChan().resetAvatar();

        GetHAL().onGeminiState.clear();
        GetHAL().onGeminiSpeechText.clear();
        GetHAL().onGeminiMouthLevel.clear();
        GetHAL().onGeminiEmotion.clear();
        GetHAL().onGeminiHeadAngles.clear();
        GetHAL().onGeminiGesture.clear();
        GetHAL().onGeminiLed.clear();
        GetHAL().onGeminiReminder.clear();

        view::destroy_home_indicator();
        view::destroy_status_bar();
    }

    GetHAL().requestWarmReboot(7);
}
