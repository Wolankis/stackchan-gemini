from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from .audio import GEMINI_INPUT_SAMPLE_RATE, pcm_24k_to_16k
from .config import BridgeSettings
from .tools import ToolExecutor, build_function_declarations

logger = logging.getLogger("stackchan.gemini")


class GeminiLiveSession:
    """Manages one bidirectional Gemini Live API session for a connected StackChan device."""

    def __init__(
        self,
        settings: BridgeSettings,
        tool_executor: ToolExecutor,
        on_audio_out: Callable[[bytes], Awaitable[None]],
        on_json_out: Callable[[dict[str, Any]], Awaitable[None]],
        on_event_log: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._settings = settings
        self._tool_executor = tool_executor
        self._on_audio_out = on_audio_out
        self._on_json_out = on_json_out
        self._on_event_log = on_event_log

        self._session: Any = None
        self._runner_task: asyncio.Task | None = None
        self._ready_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._connected = False
        self._send_lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._connected

    async def start(self) -> None:
        if not self._settings.gemini_api_key.strip():
            logger.warning(
                "GEMINI_API_KEY is not set; running in hardware-only demo mode."
            )
            await self._on_json_out(
                {
                    "type": "state",
                    "state": "error",
                    "message": "Configura GEMINI_API_KEY en bridge/.env para activar Gemini Live",
                }
            )
            return

        self._stop_event.clear()
        self._ready_event.clear()
        self._runner_task = asyncio.create_task(self._session_loop())
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=15.0)
        except asyncio.TimeoutError:
            logger.warning("Timed out waiting for Gemini Live session handshake.")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._runner_task and not self._runner_task.done():
            self._runner_task.cancel()
            try:
                await self._runner_task
            except asyncio.CancelledError:
                pass
        self._connected = False
        self._session = None

    def _build_live_config(self) -> dict[str, Any]:
        include_ha = bool(
            self._settings.ha_url or self._settings.custom_webhook_url
        )
        tools: list[dict[str, Any]] = [
            {
                "function_declarations": build_function_declarations(
                    include_home_assistant=include_ha
                )
            }
        ]
        if self._settings.gemini_enable_google_search:
            tools.append({"google_search": {}})

        config: dict[str, Any] = {
            "response_modalities": ["AUDIO"],
            "system_instruction": self._settings.build_system_prompt(),
            "speech_config": {
                "voice_config": {
                    "prebuilt_voice_config": {
                        "voice_name": self._settings.gemini_voice
                    }
                }
            },
            "input_audio_transcription": {},
            "output_audio_transcription": {},
            "tools": tools,
        }

        thinking_level = self._settings.gemini_thinking_level.strip().upper()
        if thinking_level in ("LOW", "MEDIUM", "HIGH"):
            config["thinking_config"] = {"thinking_level": thinking_level}

        return config

    async def _session_loop(self) -> None:
        try:
            from google import genai
        except ImportError as exc:
            logger.error("google-genai package is not installed: %s", exc)
            await self._on_json_out(
                {
                    "type": "state",
                    "state": "error",
                    "message": "Falta instalar google-genai",
                }
            )
            self._ready_event.set()
            return

        client = genai.Client(api_key=self._settings.gemini_api_key)
        config = self._build_live_config()

        while not self._stop_event.is_set():
            try:
                await self._on_json_out(
                    {
                        "type": "state",
                        "state": "connecting",
                        "message": "Conectando con Gemini Live...",
                    }
                )
                logger.info(
                    "Connecting to Gemini Live model=%s voice=%s",
                    self._settings.gemini_model,
                    self._settings.gemini_voice,
                )
                async with client.aio.live.connect(
                    model=self._settings.gemini_model,
                    config=config,
                ) as session:
                    self._session = session
                    self._connected = True
                    self._ready_event.set()
                    await self._on_json_out(
                        {
                            "type": "state",
                            "state": "listening",
                            "message": "Gemini Live listo",
                        }
                    )
                    if self._on_event_log:
                        await self._on_event_log(
                            "gemini_connected",
                            {"model": self._settings.gemini_model},
                        )

                    await self._receive_loop(session)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("Gemini Live session error: %s", exc)
                self._connected = False
                self._session = None
                self._ready_event.set()
                await self._on_json_out(
                    {
                        "type": "state",
                        "state": "error",
                        "message": f"Error Gemini: {str(exc)[:80]}",
                    }
                )
                if self._on_event_log:
                    await self._on_event_log("gemini_error", {"error": str(exc)})
                if not self._stop_event.is_set():
                    await asyncio.sleep(3.0)

        self._connected = False
        self._session = None

    async def _receive_loop(self, session: Any) -> None:
        from google.genai import types

        speaking = False
        while not self._stop_event.is_set():
            async for response in session.receive():
                if self._stop_event.is_set():
                    break

                # 1. Server content (audio chunks, transcripts, interruptions, turn_complete)
                server_content = getattr(response, "server_content", None)
                if server_content is not None:
                    if getattr(server_content, "interrupted", False):
                        speaking = False
                        await self._on_json_out({"type": "audio_clear"})
                        await self._on_json_out(
                            {"type": "state", "state": "listening", "message": ""}
                        )

                    in_tx = getattr(server_content, "input_transcription", None)
                    if in_tx and getattr(in_tx, "text", None):
                        await self._on_json_out(
                            {
                                "type": "speech_text",
                                "role": "user",
                                "text": in_tx.text,
                            }
                        )

                    out_tx = getattr(server_content, "output_transcription", None)
                    if out_tx and getattr(out_tx, "text", None):
                        await self._on_json_out(
                            {
                                "type": "speech_text",
                                "role": "assistant",
                                "text": out_tx.text,
                            }
                        )

                    model_turn = getattr(server_content, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        for part in model_turn.parts:
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None):
                                if not speaking:
                                    speaking = True
                                    await self._on_json_out(
                                        {
                                            "type": "state",
                                            "state": "speaking",
                                            "message": "",
                                        }
                                    )
                                await self._on_audio_out(inline.data)
                            elif getattr(part, "text", None):
                                await self._on_json_out(
                                    {
                                        "type": "speech_text",
                                        "role": "assistant",
                                        "text": part.text,
                                    }
                                )

                    if getattr(server_content, "turn_complete", False):
                        speaking = False
                        await self._on_json_out(
                            {"type": "state", "state": "listening", "message": ""}
                        )

                # 2. Tool / Function Calls
                tool_call = getattr(response, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    await self._on_json_out(
                        {
                            "type": "state",
                            "state": "thinking",
                            "message": "Ejecutando acción...",
                        }
                    )
                    function_responses = []
                    for fc in tool_call.function_calls:
                        fc_id = getattr(fc, "id", "") or ""
                        fc_name = getattr(fc, "name", "")
                        fc_args = dict(getattr(fc, "args", None) or {})
                        logger.info("Tool call: %s(%s)", fc_name, fc_args)
                        if self._on_event_log:
                            await self._on_event_log(
                                "tool_call",
                                {"id": fc_id, "name": fc_name, "args": fc_args},
                            )
                        result = await self._tool_executor.execute(
                            fc_name, fc_args, call_id=fc_id
                        )
                        if self._on_event_log:
                            await self._on_event_log(
                                "tool_result",
                                {"id": fc_id, "name": fc_name, "result": result},
                            )
                        function_responses.append(
                            types.FunctionResponse(
                                id=fc_id,
                                name=fc_name,
                                response=result,
                            )
                        )
                    async with self._send_lock:
                        await session.send_tool_response(
                            function_responses=function_responses
                        )

    async def send_audio_pcm24k(self, pcm24k_bytes: bytes) -> None:
        if not self._connected or self._session is None or not pcm24k_bytes:
            return
        from google.genai import types

        pcm16k = pcm_24k_to_16k(pcm24k_bytes)
        async with self._send_lock:
            await self._session.send_realtime_input(
                audio=types.Blob(
                    data=pcm16k,
                    mime_type=f"audio/pcm;rate={GEMINI_INPUT_SAMPLE_RATE}",
                )
            )

    async def send_camera_jpeg(self, jpeg_bytes: bytes) -> None:
        if not self._connected or self._session is None or not jpeg_bytes:
            return
        from google.genai import types

        async with self._send_lock:
            await self._session.send_realtime_input(
                video=types.Blob(data=jpeg_bytes, mime_type="image/jpeg")
            )

    async def send_text_event(self, text: str, end_of_turn: bool = True) -> None:
        if not self._connected or self._session is None or not text.strip():
            return
        from google.genai import types

        async with self._send_lock:
            await self._session.send_client_content(
                turns=types.Content(
                    role="user",
                    parts=[types.Part(text=text)],
                ),
                turn_complete=end_of_turn,
            )
