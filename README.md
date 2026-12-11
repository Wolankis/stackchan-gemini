# StackChan × Gemini Live

Integración multimodal en tiempo real de **Google Gemini Live API** sobre el firmware oficial de **[M5Stack StackChan](https://github.com/m5stack/StackChan)** (ESP32-S3 / CoreS3, ESP-IDF v6.1).

Conserva todas las aplicaciones de fábrica del StackChan (`AI.AGENT`, `AVATAR`, `DANCE`, `SETUP`, etc.) y añade una nueva app **`GEMINI`** en el launcher `Mooncake`, conectada a un servidor puente ligero en Python/Docker.

## Capacidades incluidas

1. **Voz en tiempo real (Gemini Live API):** Streaming bidireccional de audio PCM 24 kHz (nativo del CoreS3 y de la salida de Gemini) con interrupción natural (*barge-in*), subtítulos en vivo y *lip-sync* automático de la boca del avatar.
2. **Visión con la cámara GC0308:** Gemini puede pedir fotos en cualquier momento (`capture_photo`), activar visión continua (`set_camera_stream`), o puedes tocar la pantalla del StackChan para enviarle una foto al instante.
3. **Control físico vía Function Calling:**
   - Servos de cabeza (`set_head_angles`, `get_head_angles`) y gestos expresivos (`nod`, `shake_head`, `look_around`, `happy_wiggle`, `sleepy_droop`, `center`).
   - Emociones del avatar LVGL (`neutral`, `happy`, `angry`, `sad`, `doubt`, `sleepy`).
   - 12 LEDs RGB laterales (`set_led_color` con efectos `solid`, `breath`, `rainbow`, `off`).
4. **Reacción a sensores físicos:**
   - **Caricias en la cabeza:** panel táctil superior de 3 zonas (`Si12T`).
   - **Movimiento:** IMU de 9 ejes (`BMI270` — agitar / levantar).
   - **NFC nativo:** lector `ST25R3916` por I2C interno (`0x50`) con perfiles personalizables en YAML (p. ej. acercar una tarjeta para cambiar de personalidad/idioma/modo).
5. **Herramientas extra:**
   - **Google Search** nativo de Gemini Live.
   - **Recordatorios hablados y visuales** (`ReminderView` + sonido de notificación + aviso de voz de Gemini).
   - **Domótica y automatizaciones:** integración lista con **Home Assistant** (REST API) y webhooks personalizados (n8n, Node-RED, Make, IFTTT).
6. **Simulador Web incluido:** prueba audio, webcam, emociones, sensores y Function Calling directamente en el navegador (`http://localhost:8765`) incluso antes de flashear el ESP32.

---

## Arquitectura

```mermaid
flowchart LR
    subgraph Robot["M5Stack StackChan (ESP32-S3 / ESP-IDF v6.1)"]
        APP["AppGemini (Mooncake + Avatar LVGL)"]
        AUD["Mic + Altavoz 24 kHz"]
        CAM["Cámara GC0308 (JPEG)"]
        ACT["Servos Yaw/Pitch + 12 LEDs RGB"]
        SEN["Sensores: Touch Si12T + IMU BMI270 + NFC ST25R3916"]
    end

    subgraph Bridge["bridge/ (Python FastAPI + Docker)"]
        WS["WebSocket /ws/stackchan (Binario + JSON)"]
        TOOLS["ToolExecutor + Recordatorios + Perfiles NFC"]
        SIM["Simulador Web & Panel (/)"]
    end

    subgraph Cloud["Servicios externos"]
        GEM["Google Gemini Live API (Voz + Visión + Google Search)"]
        HA["Home Assistant / Webhooks (opcional)"]
    end

    APP <--> WS
    AUD <--> WS
    CAM --> WS
    SEN --> WS
    WS --> ACT
    WS <--> GEM
    TOOLS <--> GEM
    TOOLS <--> HA
    SIM <--> WS
```

---

## Estructura del repositorio

```text
stackchan-gemini/
├── bridge/                         # Servidor puente Gemini Live + Simulador Web
│   ├── src/stackchan_bridge/       # FastAPI, GeminiLiveSession, audio, tools, NFC, HA
│   ├── static/index.html           # Simulador Web de StackChan y consola en vivo
│   ├── config/nfc_profiles.example.yaml
│   ├── tests/                      # Tests unitarios y de protocolo WebSocket
│   ├── Dockerfile
│   ├── docker-compose.yml
│   └── .env.example
└── firmware/                       # Firmware oficial M5Stack StackChan (ESP-IDF v6.1) + AppGemini
    └── main/
        ├── apps/app_gemini/        # Nueva app GEMINI en el launcher Mooncake
        ├── hal/hal_gemini.cpp      # Cliente WebSocket, audio 24kHz, cámara y sensores
        ├── hal/hal_nfc.cpp         # Driver I2C nativo ST25R3916 (ISO14443A)
        ├── Kconfig.projbuild       # Menú "Gemini Live Bridge Configuration"
        └── main.cpp                # Registro de AppGemini conservando apps oficiales
```

---

## 1. Arrancar el servidor puente (`bridge/`)

### Opción A: Con Docker (recomendado)

```bash
cd bridge
cp .env.example .env
cp config/nfc_profiles.example.yaml config/nfc_profiles.yaml
# Edita bridge/.env y añade tu GEMINI_API_KEY
docker compose up --build
```

### Opción B: Python local (Python 3.11+)

```bash
cd bridge
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
cp config/nfc_profiles.example.yaml config/nfc_profiles.yaml
# Edita bridge/.env y añade tu GEMINI_API_KEY
PYTHONPATH=src uvicorn stackchan_bridge.server:app --host 0.0.0.0 --port 8765
```

Abre **`http://localhost:8765`** en tu navegador para probar el **Simulador Web** (micrófono, webcam, emociones y sensores simulados) con tu API key de Gemini.

### Ejecutar los tests del puente

```bash
cd bridge
PYTHONPATH=src pytest -v
```

---

## 2. Compilar y flashear el firmware (`firmware/`)

Requisitos: **[ESP-IDF v6.1](https://docs.espressif.com/projects/esp-idf/en/v6.1/esp32s3/index.html)** instalado y activado (`export.sh` / `export.ps1`).

1. **Descargar las dependencias externas del firmware oficial** (`mooncake`, `xiaozhi-esp32`, `ArduinoJson`, etc.):
   ```bash
   cd firmware
   python3 ./fetch_repos.py
   ```
2. **Configurar la URL de tu servidor puente** con `menuconfig`:
   ```bash
   idf.py set-target esp32s3
   idf.py menuconfig
   ```
   Entra en **`Configuracion de Gemini Live Bridge`** y configura:
   - `URL WebSocket del servidor Gemini Bridge`: `ws://<IP-DE-TU-PC-O-SERVIDOR>:8765/ws/stackchan`
   - `Token de autenticacion del Bridge (opcional)`: si definiste `BRIDGE_AUTH_TOKEN` en `bridge/.env`
   - `Activar lectura de etiquetas NFC (ST25R3916)`: activado por defecto
   - `Abrir la app GEMINI automaticamente al encender`: opcional, para abrir `GEMINI` directo al encender
3. **Compilar y flashear** conectado por USB-C:
   ```bash
   idf.py build flash monitor
   ```
4. **Uso en el StackChan:**
   - Conecta el Wi-Fi desde **`AJUSTES`** (en castellano, con `CONFIG_LANGUAGE_ES_ES=y` activado por defecto).
   - Selecciona **`GEMINI`** en el carrusel del launcher.
   - ¡Habla con él! Toca la pantalla para enviarle una foto manual, acaríciale la cabeza, agítalo o acércale una etiqueta NFC.

> **Modelos Gemini soportados (`bridge/.env`):** por defecto usa **`gemini-4-live`** (con soporte de `GEMINI_THINKING_LEVEL=MINIMAL|LOW|MEDIUM|HIGH`). También puedes cambiar `GEMINI_MODEL` a `gemini-3.8-live`, `gemini-2.5-flash-native-audio-preview-12-2025` o `gemini-4-live-translate` (modo traductor simultáneo).

---

## 3. Personalizar tarjetas NFC y domótica

- **Perfiles NFC:** Al acercar una tarjeta/llavero NFC al StackChan, el puente mostrará su `UID` en el log y en el panel web. Añádelo a `bridge/config/nfc_profiles.yaml` con su emoción, color de LEDs, gesto e instrucción de personalidad.
- **Home Assistant:** Define `HA_URL` (p. ej. `http://192.168.1.50:8123`) y `HA_TOKEN` (Long-Lived Access Token) en `bridge/.env`. Gemini tendrá acceso automático a `control_smart_home` y `get_smart_home_state`.

---

## Protocolo WebSocket (`/ws/stackchan`)

| Tipo | Dirección | Formato | Descripción |
| :--- | :--- | :--- | :--- |
| Binario `0x01` | Bidireccional | `[0x01][PCM16 24kHz mono]` | Audio micrófono → Bridge / Voz Gemini → Altavoz |
| Binario `0x02` | Robot → Bridge | `[0x02][JPEG bytes]` | Frame de la cámara GC0308 |
| JSON `hello` | Robot → Bridge | `{"type":"hello","device_id":...}` | Identificación y capacidades |
| JSON `sensor` | Robot → Bridge | `{"type":"sensor","sensor":"head_touch\|imu\|nfc",...}` | Eventos de sensores físicos |
| JSON `set_head_angles` | Bridge → Robot | `{"type":"set_head_angles","yaw":15,"pitch":10,"speed":180}` | Control de servos |
| JSON `play_gesture` | Bridge → Robot | `{"type":"play_gesture","gesture":"nod"}` | Secuencia de gesto físico |
| JSON `set_emotion` | Bridge → Robot | `{"type":"set_emotion","emotion":"happy","duration_ms":3000}` | Expresión facial del avatar |
| JSON `set_led_color` | Bridge → Robot | `{"type":"set_led_color","r":0,"g":120,"b":168,"effect":"breath"}` | Control de los 12 LEDs RGB |
| JSON `capture_photo` | Bridge → Robot | `{"type":"capture_photo"}` | Disparo de foto bajo demanda |
| JSON `reminder_alert` | Bridge → Robot | `{"type":"reminder_alert","message":"..."}` | Aviso visual y sonoro de recordatorio |
| JSON `audio_clear` | Bridge → Robot | `{"type":"audio_clear"}` | Limpieza inmediata de buffer en interrupciones |

## Licencia

MIT — Basado en [m5stack/StackChan](https://github.com/m5stack/StackChan) (Copyright © 2026 M5Stack Technology CO LTD).
