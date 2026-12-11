/*
 * SPDX-FileCopyrightText: 2026 StackChan Gemini Contributors
 *
 * SPDX-License-Identifier: MIT
 */
#pragma once
#include <mooncake.h>
#include <cstdint>
#include <mutex>
#include <string>

class AppGemini : public mooncake::AppAbility {
public:
    AppGemini();

    void onCreate() override;
    void onOpen() override;
    void onRunning() override;
    void onClose() override;

private:
    enum class LedEffect { Solid, Breath, Rainbow, Off };

    struct PendingGesture {
        std::string name;
        int step             = 0;
        uint32_t nextTickMs  = 0;
        bool active          = false;
    };

    void startGesture(const std::string& name);
    void updateGesture();
    void updateLedEffect();

    std::mutex _mutex;
    int _mouth_level          = 0;
    bool _mouth_dirty         = false;
    bool _screen_clicked      = false;
    uint8_t _led_r            = 0;
    uint8_t _led_g            = 120;
    uint8_t _led_b            = 168;
    LedEffect _led_effect     = LedEffect::Breath;
    uint32_t _last_led_tick   = 0;
    PendingGesture _gesture;
};
