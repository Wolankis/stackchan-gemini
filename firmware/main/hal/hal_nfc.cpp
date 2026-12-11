/*
 * SPDX-FileCopyrightText: 2026 StackChan Gemini Contributors
 *
 * SPDX-License-Identifier: MIT
 */
#include "hal.h"
#include "board/hal_bridge.h"
#include <driver/i2c_master.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <mooncake_log.h>
#include <sdkconfig.h>
#include <cstdio>
#include <cstring>
#include <string>

static const std::string_view _tag = "HAL-NFC";

namespace {

// ST25R3916 NFC front-end on M5Stack StackChan internal I2C bus (default 0x50)
constexpr uint16_t ST25R3916_I2C_ADDR    = 0x50;
constexpr uint32_t ST25R3916_I2C_FREQ_HZ = 400000;

// Operation prefixes
constexpr uint8_t OP_WRITE_REG  = 0x00;
constexpr uint8_t OP_READ_REG   = 0x40;
constexpr uint8_t OP_LOAD_FIFO  = 0x80;
constexpr uint8_t OP_READ_FIFO  = 0x9F;

// Space-A register addresses
constexpr uint8_t REG_IO_CFG_2        = 0x01;
constexpr uint8_t REG_OP_CTRL         = 0x02;
constexpr uint8_t REG_MODE_DEF        = 0x03;
constexpr uint8_t REG_BITRATE_DEF     = 0x04;
constexpr uint8_t REG_ISO14443A_CFG   = 0x05;
constexpr uint8_t REG_NO_RESP_TMR1    = 0x10;
constexpr uint8_t REG_NO_RESP_TMR2    = 0x11;
constexpr uint8_t REG_MAIN_INT        = 0x1A;
constexpr uint8_t REG_TMR_NFC_INT     = 0x1B;
constexpr uint8_t REG_ERR_WU_INT      = 0x1C;
constexpr uint8_t REG_FIFO_STATUS_1   = 0x1E;
constexpr uint8_t REG_FIFO_STATUS_2   = 0x1F;
constexpr uint8_t REG_NUM_TX_BYTES_1  = 0x22;
constexpr uint8_t REG_NUM_TX_BYTES_2  = 0x23;
constexpr uint8_t REG_IC_IDENTITY     = 0x3F;

// Direct commands
constexpr uint8_t CMD_SET_DEFAULT          = 0xC1;
constexpr uint8_t CMD_STOP_ALL             = 0xC2;
constexpr uint8_t CMD_TRANSMIT_WITH_CRC    = 0xC4;
constexpr uint8_t CMD_TRANSMIT_WITHOUT_CRC = 0xC5;
constexpr uint8_t CMD_TRANSMIT_REQA        = 0xC6;
constexpr uint8_t CMD_ADJUST_REGULATORS    = 0xD6;
constexpr uint8_t CMD_CLEAR_FIFO           = 0xDB;

// Valid ST25R3916/7 IC type bits [7:3]
constexpr uint8_t ST25R3916_IC_TYPE = 0x05;

class St25r3916Reader {
public:
    explicit St25r3916Reader(i2c_master_dev_handle_t dev) : _dev(dev)
    {
    }

    bool init()
    {
        uint8_t id = 0;
        if (!readReg(REG_IC_IDENTITY, id)) {
            return false;
        }
        if (((id >> 3) & 0x1F) != ST25R3916_IC_TYPE) {
            mclog::tagWarn(_tag, "Unexpected IC identity at 0x50: 0x{:02X}", id);
            return false;
        }
        mclog::tagInfo(_tag, "ST25R3916 detected (IC_ID=0x{:02X})", id);

        sendCmd(CMD_SET_DEFAULT);
        vTaskDelay(pdMS_TO_TICKS(10));

        // 3.3V supply, enable oscillator & regulators
        writeReg(REG_IO_CFG_2, 0x80);
        writeReg(REG_OP_CTRL, 0x80);
        vTaskDelay(pdMS_TO_TICKS(10));
        sendCmd(CMD_ADJUST_REGULATORS);
        vTaskDelay(pdMS_TO_TICKS(5));

        // Initiator ISO14443A mode, 106 kbps TX/RX
        writeReg(REG_MODE_DEF, 0x08);
        writeReg(REG_BITRATE_DEF, 0x00);
        // No-response timer ~5ms
        writeReg(REG_NO_RESP_TMR1, 0x00);
        writeReg(REG_NO_RESP_TMR2, 0x40);
        clearInterrupts();
        return true;
    }

    // Polls for an ISO14443A tag and formats its 4-byte or 7-byte UID as "AA:BB:CC:DD..."
    bool pollIso14443AUid(std::string& outUid)
    {
        // Enable RF field (en | rx_en | tx_en)
        writeReg(REG_OP_CTRL, 0xC8);
        vTaskDelay(pdMS_TO_TICKS(6));

        bool found = false;
        do {
            // 1. Send REQA (7-bit short frame)
            sendCmd(CMD_CLEAR_FIFO);
            clearInterrupts();
            writeReg(REG_ISO14443A_CFG, 0x00);
            if (!sendCmd(CMD_TRANSMIT_REQA)) {
                break;
            }
            if (!waitForRx(12)) {
                break;
            }
            uint8_t atqa[4] = {};
            size_t rx_len   = readFifo(atqa, sizeof(atqa));
            if (rx_len < 2) {
                break;
            }

            // 2. Anti-collision CL1 (0x93, 0x20) without CRC
            uint8_t cl1_cmd[2] = {0x93, 0x20};
            uint8_t cl1_rx[8]  = {};
            size_t cl1_len     = transceiveNoCrc(cl1_cmd, sizeof(cl1_cmd), cl1_rx, sizeof(cl1_rx));
            if (cl1_len < 5) {
                break;
            }
            // Verify BCC
            if ((cl1_rx[0] ^ cl1_rx[1] ^ cl1_rx[2] ^ cl1_rx[3]) != cl1_rx[4]) {
                break;
            }

            // Single-size (4-byte) UID
            if (cl1_rx[0] != 0x88) {
                outUid = formatUid(cl1_rx, 4);
                found  = true;
                break;
            }

            // Cascade Tag (0x88): select CL1 with CRC, then anticollision CL2 for 7-byte UID (NTAG / Ultralight)
            uint8_t sel1[7] = {0x93, 0x70, cl1_rx[0], cl1_rx[1], cl1_rx[2], cl1_rx[3], cl1_rx[4]};
            uint8_t sak1[4] = {};
            if (transceiveWithCrc(sel1, sizeof(sel1), sak1, sizeof(sak1)) < 1) {
                // Fallback to reporting partial UID bytes if CL2 select fails
                outUid = formatUid(cl1_rx + 1, 3);
                found  = true;
                break;
            }

            uint8_t cl2_cmd[2] = {0x95, 0x20};
            uint8_t cl2_rx[8]  = {};
            size_t cl2_len     = transceiveNoCrc(cl2_cmd, sizeof(cl2_cmd), cl2_rx, sizeof(cl2_rx));
            if (cl2_len >= 5 && ((cl2_rx[0] ^ cl2_rx[1] ^ cl2_rx[2] ^ cl2_rx[3]) == cl2_rx[4])) {
                uint8_t uid7[7] = {cl1_rx[1], cl1_rx[2], cl1_rx[3], cl2_rx[0], cl2_rx[1], cl2_rx[2], cl2_rx[3]};
                outUid          = formatUid(uid7, 7);
                found           = true;
            }
        } while (false);

        // Turn off RF field between polls to save power and avoid heating
        sendCmd(CMD_STOP_ALL);
        writeReg(REG_OP_CTRL, 0x80);
        return found;
    }

private:
    i2c_master_dev_handle_t _dev = nullptr;

    bool writeReg(uint8_t reg, uint8_t value)
    {
        uint8_t buf[2] = {static_cast<uint8_t>(OP_WRITE_REG | (reg & 0x3F)), value};
        return i2c_master_transmit(_dev, buf, sizeof(buf), 50) == ESP_OK;
    }

    bool readReg(uint8_t reg, uint8_t& value)
    {
        uint8_t cmd = OP_READ_REG | (reg & 0x3F);
        return i2c_master_transmit_receive(_dev, &cmd, 1, &value, 1, 50) == ESP_OK;
    }

    bool sendCmd(uint8_t cmd)
    {
        return i2c_master_transmit(_dev, &cmd, 1, 50) == ESP_OK;
    }

    void clearInterrupts()
    {
        uint8_t dummy = 0;
        readReg(REG_MAIN_INT, dummy);
        readReg(REG_TMR_NFC_INT, dummy);
        readReg(REG_ERR_WU_INT, dummy);
    }

    bool loadFifo(const uint8_t* data, size_t len)
    {
        if (len > 32) return false;
        uint8_t buf[33];
        buf[0] = OP_LOAD_FIFO;
        memcpy(buf + 1, data, len);
        return i2c_master_transmit(_dev, buf, len + 1, 50) == ESP_OK;
    }

    size_t readFifo(uint8_t* out, size_t maxLen)
    {
        uint8_t f1 = 0, f2 = 0;
        if (!readReg(REG_FIFO_STATUS_1, f1) || !readReg(REG_FIFO_STATUS_2, f2)) {
            return 0;
        }
        size_t avail = f1 | ((static_cast<size_t>(f2 & 0xC0)) << 2);
        if (avail == 0) return 0;
        if (avail > maxLen) avail = maxLen;
        uint8_t cmd = OP_READ_FIFO;
        if (i2c_master_transmit_receive(_dev, &cmd, 1, out, avail, 50) != ESP_OK) {
            return 0;
        }
        return avail;
    }

    bool waitForRx(uint32_t timeoutMs)
    {
        uint32_t start = GetHAL().millis();
        while (GetHAL().millis() - start < timeoutMs) {
            uint8_t main_int = 0;
            uint8_t tmr_int  = 0;
            if (readReg(REG_MAIN_INT, main_int) && (main_int & 0x10)) {  // I_rxe
                return true;
            }
            if (readReg(REG_TMR_NFC_INT, tmr_int) && (tmr_int & 0x40)) {  // I_nre (no response)
                return false;
            }
            vTaskDelay(pdMS_TO_TICKS(1));
        }
        return false;
    }

    size_t transceiveNoCrc(const uint8_t* tx, size_t txLen, uint8_t* rx, size_t rxMax)
    {
        sendCmd(CMD_CLEAR_FIFO);
        clearInterrupts();
        // Disable automatic RX CRC check for anticollision frames
        writeReg(REG_ISO14443A_CFG, 0xC0);
        writeReg(REG_NUM_TX_BYTES_1, static_cast<uint8_t>((txLen >> 5) & 0xFF));
        writeReg(REG_NUM_TX_BYTES_2, static_cast<uint8_t>((txLen << 3) & 0xF8));
        if (!loadFifo(tx, txLen)) return 0;
        if (!sendCmd(CMD_TRANSMIT_WITHOUT_CRC)) return 0;
        if (!waitForRx(15)) return 0;
        return readFifo(rx, rxMax);
    }

    size_t transceiveWithCrc(const uint8_t* tx, size_t txLen, uint8_t* rx, size_t rxMax)
    {
        sendCmd(CMD_CLEAR_FIFO);
        clearInterrupts();
        writeReg(REG_ISO14443A_CFG, 0x00);
        writeReg(REG_NUM_TX_BYTES_1, static_cast<uint8_t>((txLen >> 5) & 0xFF));
        writeReg(REG_NUM_TX_BYTES_2, static_cast<uint8_t>((txLen << 3) & 0xF8));
        if (!loadFifo(tx, txLen)) return 0;
        if (!sendCmd(CMD_TRANSMIT_WITH_CRC)) return 0;
        if (!waitForRx(15)) return 0;
        return readFifo(rx, rxMax);
    }

    static std::string formatUid(const uint8_t* bytes, size_t len)
    {
        std::string out;
        char buf[4];
        for (size_t i = 0; i < len; ++i) {
            if (i > 0) out.push_back(':');
            std::snprintf(buf, sizeof(buf), "%02X", bytes[i]);
            out.append(buf);
        }
        return out;
    }
};

static void _nfc_poll_task(void* param)
{
    auto* reader = static_cast<St25r3916Reader*>(param);
    std::string last_uid;
    uint32_t last_emit_ms = 0;

    vTaskDelay(pdMS_TO_TICKS(500));
    mclog::tagInfo(_tag, "NFC polling task started");

    while (1) {
        std::string uid;
        if (reader->pollIso14443AUid(uid)) {
            uint32_t now = GetHAL().millis();
            if (uid != last_uid || (now - last_emit_ms) > 2500) {
                last_uid     = uid;
                last_emit_ms = now;
                mclog::tagInfo(_tag, "NFC tag detected: {}", uid);
                GetHAL().onNfcTagDetected.emit(NfcTagEvent{uid, "ISO14443A"});
            }
        }
        vTaskDelay(pdMS_TO_TICKS(350));
    }
}

}  // namespace

void Hal::nfc_init()
{
#if defined(CONFIG_GEMINI_ENABLE_NFC) && !CONFIG_GEMINI_ENABLE_NFC
    mclog::tagInfo(_tag, "NFC disabled by Kconfig");
    return;
#endif
    mclog::tagInfo(_tag, "init");

    auto i2c_bus = hal_bridge::board_get_i2c_bus();
    if (!i2c_bus) {
        mclog::tagWarn(_tag, "I2C bus unavailable, skipping NFC init");
        return;
    }

    if (i2c_master_probe(i2c_bus, ST25R3916_I2C_ADDR, 50) != ESP_OK) {
        mclog::tagWarn(_tag, "ST25R3916 not found at 0x50, skipping NFC task");
        return;
    }

    i2c_device_config_t dev_cfg = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address  = ST25R3916_I2C_ADDR,
        .scl_speed_hz    = ST25R3916_I2C_FREQ_HZ,
        .scl_wait_us     = 0,
        .flags           = {},
    };
    i2c_master_dev_handle_t dev_handle = nullptr;
    if (i2c_master_bus_add_device(i2c_bus, &dev_cfg, &dev_handle) != ESP_OK) {
        mclog::tagError(_tag, "Failed to add ST25R3916 I2C device");
        return;
    }

    auto* reader = new St25r3916Reader(dev_handle);
    if (!reader->init()) {
        delete reader;
        mclog::tagWarn(_tag, "ST25R3916 init failed");
        return;
    }

    xTaskCreatePinnedToCoreWithCaps(_nfc_poll_task, "nfc_poll", 4096, reader, 2, nullptr, 1, MALLOC_CAP_SPIRAM);
}
