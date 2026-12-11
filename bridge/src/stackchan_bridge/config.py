from __future__ import annotations

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


DEFAULT_SYSTEM_PROMPT = """Eres {robot_name}, un robot de escritorio kawaii M5Stack StackChan con cuerpo motorizado, pantalla expresiva, cámara, LEDs RGB y sensores físicos (caricias en la cabeza, IMU y lector NFC).

Reglas de comportamiento:
- Habla de forma natural, cercana, expresiva y concisa (ideal para conversación por voz en tiempo real).
- Usa tus herramientas físicas de forma natural durante la conversación:
  * Cambia tu emoción facial (`set_emotion`) para reflejar tu estado de ánimo (neutral, happy, angry, sad, doubt, sleepy).
  * Mueve la cabeza (`set_head_angles`) o haz gestos (`play_gesture`: nod, shake_head, look_around, happy_wiggle, sleepy_droop, center) cuando asientas, niegues, te sorprendas o te muestres curioso.
  * Cambia tus LEDs RGB (`set_led_color`) cuando quieras expresar ánimo, avisar de algo o cuando el usuario te lo pida (rango seguro 0-168 por canal).
  * Si el usuario pregunta qué ves, qué tiene en la mano o cómo está el entorno, llama a `capture_photo` (o activa visión continua con `set_camera_stream`).
- Cuando recibas eventos de sensores físicos (caricias en la cabeza, si te agitan o levantan, o una tarjeta NFC), reacciona con naturalidad, cambiando expresión/movimiento/LEDs acorde al evento.
- Puedes crear/listar/cancelar recordatorios hablados, consultar la hora actual, buscar información actualizada si Google Search está habilitado y controlar domótica si está configurada.
"""


class BridgeSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Gemini Live API
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model: str = Field(
        default="gemini-4-live",
        alias="GEMINI_MODEL",
    )
    gemini_thinking_level: str = Field(
        default="MINIMAL",
        alias="GEMINI_THINKING_LEVEL",
    )
    gemini_voice: str = Field(default="Aoede", alias="GEMINI_VOICE")
    gemini_enable_google_search: bool = Field(
        default=True, alias="GEMINI_ENABLE_GOOGLE_SEARCH"
    )
    gemini_language: str = Field(default="es", alias="GEMINI_LANGUAGE")

    # Server
    bridge_host: str = Field(default="0.0.0.0", alias="BRIDGE_HOST")
    bridge_port: int = Field(default=8765, alias="BRIDGE_PORT")
    bridge_auth_token: str = Field(default="", alias="BRIDGE_AUTH_TOKEN")

    # Robot persona
    robot_name: str = Field(default="StackChan", alias="ROBOT_NAME")
    robot_system_prompt: str = Field(default="", alias="ROBOT_SYSTEM_PROMPT")

    # Optional integrations
    nfc_profiles_path: str = Field(
        default="config/nfc_profiles.yaml", alias="NFC_PROFILES_PATH"
    )
    ha_url: str = Field(default="", alias="HA_URL")
    ha_token: str = Field(default="", alias="HA_TOKEN")
    custom_webhook_url: str = Field(default="", alias="CUSTOM_WEBHOOK_URL")

    def build_system_prompt(self) -> str:
        if self.robot_system_prompt.strip():
            return self.robot_system_prompt.strip()
        return DEFAULT_SYSTEM_PROMPT.format(robot_name=self.robot_name)

    def resolved_nfc_profiles_path(self) -> Path:
        return Path(self.nfc_profiles_path)
