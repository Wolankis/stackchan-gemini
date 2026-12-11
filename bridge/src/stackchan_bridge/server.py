from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .audio import compute_pcm16_rms
from .config import BridgeSettings
from .gemini_session import GeminiLiveSession
from .home_assistant import HomeAssistantClient
from .nfc_profiles import NfcProfileStore
from .protocol import (
    BinaryFrameType,
    SensorEventMessage,
    decode_binary_frame,
    encode_binary_frame,
)
from .reminders import Reminder, ReminderManager
from .tools import ToolExecutor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("stackchan.server")


class ConnectedDevice:
    """State and runtime services bound to one connected StackChan (real or simulated)."""

    def __init__(
        self,
        device_id: str,
        websocket: WebSocket,
        settings: BridgeSettings,
        nfc_store: NfcProfileStore,
        ha_client: HomeAssistantClient,
        broadcast_monitor: Any,
    ) -> None:
        self.device_id = device_id
        self.websocket = websocket
        self.settings = settings
        self.nfc_store = nfc_store
        self.ha_client = ha_client
        self._broadcast_monitor = broadcast_monitor

        self.fw_version = "unknown"
        self.capabilities: list[str] = []
        self.connected_at = time.time()
        self.last_head_state = {"yaw": 0, "pitch": 0}
        self.last_emotion = "neutral"
        self.last_led = {"r": 0, "g": 120, "b": 168, "effect": "solid"}
        self.last_state = "connecting"
        self.last_jpeg_b64: str | None = None

        self._ws_send_lock = asyncio.Lock()
        self._pending_replies: dict[str, asyncio.Future] = {}

        self.reminders = ReminderManager(on_trigger=self._on_reminder_triggered)
        self.tool_executor = ToolExecutor(
            send_robot_command=self.send_robot_command,
            reminders=self.reminders,
            ha_client=self.ha_client,
        )
        self.gemini = GeminiLiveSession(
            settings=settings,
            tool_executor=self.tool_executor,
            on_audio_out=self.send_audio_pcm24k,
            on_json_out=self.send_json,
            on_event_log=self._log_event,
        )

    async def start(self) -> None:
        await self.gemini.start()

    async def stop(self) -> None:
        self.reminders.cancel_all()
        for fut in self._pending_replies.values():
            if not fut.done():
                fut.cancel()
        self._pending_replies.clear()
        await self.gemini.stop()

    async def _log_event(self, event_type: str, data: dict[str, Any]) -> None:
        await self._broadcast_monitor(
            {
                "type": "event",
                "device_id": self.device_id,
                "event": event_type,
                "data": data,
                "ts": time.time(),
            }
        )

    async def send_json(self, payload: dict[str, Any]) -> None:
        msg_type = payload.get("type")
        if msg_type == "state":
            self.last_state = str(payload.get("state", self.last_state))
        elif msg_type == "set_emotion":
            self.last_emotion = str(payload.get("emotion", self.last_emotion))
        elif msg_type == "set_led_color":
            self.last_led = {
                "r": payload.get("r", 0),
                "g": payload.get("g", 0),
                "b": payload.get("b", 0),
                "effect": payload.get("effect", "solid"),
            }
        elif msg_type == "set_head_angles":
            if "yaw" in payload:
                self.last_head_state["yaw"] = payload["yaw"]
            if "pitch" in payload:
                self.last_head_state["pitch"] = payload["pitch"]

        async with self._ws_send_lock:
            await self.websocket.send_text(json.dumps(payload, ensure_ascii=False))

        await self._broadcast_monitor(
            {
                "type": "robot_tx",
                "device_id": self.device_id,
                "payload": payload,
                "ts": time.time(),
            }
        )

    async def send_audio_pcm24k(self, pcm24k_bytes: bytes) -> None:
        frame = encode_binary_frame(BinaryFrameType.AUDIO_PCM_24K, pcm24k_bytes)
        async with self._ws_send_lock:
            await self.websocket.send_bytes(frame)

    async def send_robot_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        expect_reply = bool(cmd.pop("_expect_reply", False))
        call_id = str(cmd.get("call_id", ""))

        fut: asyncio.Future | None = None
        if expect_reply and call_id:
            fut = asyncio.get_running_loop().create_future()
            self._pending_replies[call_id] = fut

        await self.send_json(cmd)

        if fut is not None:
            try:
                return await asyncio.wait_for(fut, timeout=2.5)
            except asyncio.TimeoutError:
                self._pending_replies.pop(call_id, None)
                return {
                    "ok": True,
                    "yaw": self.last_head_state["yaw"],
                    "pitch": self.last_head_state["pitch"],
                    "cached": True,
                }

        return {"ok": True}

    async def _on_reminder_triggered(self, reminder: Reminder) -> None:
        logger.info("Reminder triggered [%s]: %s", reminder.id, reminder.message)
        await self.send_json(
            {
                "type": "reminder_alert",
                "id": reminder.id,
                "message": reminder.message,
            }
        )
        await self.send_json(
            {"type": "set_emotion", "emotion": "happy", "duration_ms": 5000}
        )
        await self.send_json(
            {"type": "set_led_color", "r": 168, "g": 120, "b": 0, "effect": "breath"}
        )
        await self.gemini.send_text_event(
            f"[RECORDATORIO PROGRAMADO] Acaba de sonar el recordatorio '{reminder.message}'. "
            "Avísale al usuario por voz ahora mismo de forma amable."
        )

    async def handle_sensor_event(self, evt: SensorEventMessage) -> None:
        await self._log_event("sensor", evt.model_dump())

        if evt.sensor == "head_touch":
            gesture = evt.gesture or "press"
            if gesture == "release":
                return
            if gesture in ("swipe_forward", "swipe_backward"):
                await self.send_json(
                    {"type": "set_emotion", "emotion": "happy", "duration_ms": 3500}
                )
                await self.send_json(
                    {"type": "set_led_color", "r": 168, "g": 90, "b": 140, "effect": "breath"}
                )
                await self.gemini.send_text_event(
                    f"[SENSOR FÍSICO] El usuario acaba de acariciarte la cabeza ({gesture}). "
                    "Reacciona con ternura y brevedad."
                )
            elif gesture == "press":
                await self.send_json(
                    {"type": "set_emotion", "emotion": "happy", "duration_ms": 2000}
                )
                await self.gemini.send_text_event(
                    "[SENSOR FÍSICO] El usuario te acaba de dar un toque cariñoso en la cabeza. "
                    "Haz una reacción breve y simpática."
                )

        elif evt.sensor == "imu":
            imu_evt = evt.event or "shake"
            if imu_evt == "shake":
                await self.send_json(
                    {"type": "set_emotion", "emotion": "doubt", "duration_ms": 3000}
                )
                await self.send_json(
                    {"type": "set_led_color", "r": 168, "g": 40, "b": 0, "effect": "breath"}
                )
                await self.gemini.send_text_event(
                    "[SENSOR IMU] ¡El usuario te acaba de agitar! Reacciona sorprendido o mareado de forma graciosa."
                )
            elif imu_evt == "pickup":
                await self.send_json(
                    {"type": "set_emotion", "emotion": "happy", "duration_ms": 3000}
                )
                await self.gemini.send_text_event(
                    "[SENSOR IMU] El usuario acaba de levantarte en el aire. Coméntalo con emoción."
                )

        elif evt.sensor == "nfc":
            uid = NfcProfileStore.normalize_uid(evt.uid or "UNKNOWN")
            profile = self.nfc_store.lookup(uid)
            if profile:
                logger.info("NFC matched profile '%s' (%s)", profile.name, uid)
                if profile.led_color:
                    r, g, b = profile.led_color
                    await self.send_json(
                        {"type": "set_led_color", "r": r, "g": g, "b": b, "effect": "solid"}
                    )
                if profile.emotion:
                    await self.send_json(
                        {"type": "set_emotion", "emotion": profile.emotion, "duration_ms": 0}
                    )
                if profile.gesture:
                    await self.send_json(
                        {"type": "play_gesture", "gesture": profile.gesture}
                    )
                await self.gemini.send_text_event(
                    f"[TARJETA NFC RECONOCIDA: {profile.name} (UID {uid})] {profile.instruction}"
                )
            else:
                logger.info("Unknown NFC tag scanned: %s", uid)
                await self.send_json(
                    {"type": "set_led_color", "r": 0, "g": 140, "b": 168, "effect": "breath"}
                )
                await self.gemini.send_text_event(
                    f"[TARJETA NFC NUEVA] El usuario acercó una etiqueta NFC desconocida (UID: {uid}). "
                    "Menciona que la has detectado y que puede asignarle un modo en nfc_profiles.yaml."
                )

    async def handle_json_message(self, data: dict[str, Any]) -> None:
        msg_type = data.get("type")

        if msg_type == "hello":
            self.fw_version = str(data.get("fw_version", "unknown"))
            self.capabilities = list(data.get("capabilities", []))
            await self._log_event("hello", data)

        elif msg_type == "ping":
            await self.send_json({"type": "pong", "ts": time.time()})

        elif msg_type == "sensor":
            evt = SensorEventMessage.model_validate(data)
            await self.handle_sensor_event(evt)

        elif msg_type == "head_state":
            self.last_head_state = {
                "yaw": int(data.get("yaw", 0)),
                "pitch": int(data.get("pitch", 0)),
            }
            call_id = str(data.get("call_id", ""))
            fut = self._pending_replies.pop(call_id, None)
            if fut and not fut.done():
                fut.set_result({"ok": True, **self.last_head_state})

        elif msg_type == "tool_result":
            call_id = str(data.get("call_id", ""))
            fut = self._pending_replies.pop(call_id, None)
            if fut and not fut.done():
                fut.set_result(data)

        elif msg_type == "text_prompt":
            # Convenience message for Web Simulator or touch-triggered text input
            text = str(data.get("text", "")).strip()
            if text:
                await self._log_event("user_text", {"text": text})
                await self.gemini.send_text_event(text)

    async def handle_binary_message(self, raw: bytes) -> None:
        frame_type, payload = decode_binary_frame(raw)
        if frame_type == BinaryFrameType.AUDIO_PCM_24K:
            await self.gemini.send_audio_pcm24k(payload)
            rms = compute_pcm16_rms(payload)
            if rms > 0.02:
                await self._broadcast_monitor(
                    {
                        "type": "mic_level",
                        "device_id": self.device_id,
                        "rms": round(rms, 3),
                    }
                )
        elif frame_type == BinaryFrameType.CAMERA_JPEG:
            await self.gemini.send_camera_jpeg(payload)
            self.last_jpeg_b64 = base64.b64encode(payload).decode("ascii")
            await self._broadcast_monitor(
                {
                    "type": "camera_frame",
                    "device_id": self.device_id,
                    "jpeg_b64": self.last_jpeg_b64,
                    "size": len(payload),
                }
            )

    def summary(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "fw_version": self.fw_version,
            "capabilities": self.capabilities,
            "gemini_connected": self.gemini.is_connected,
            "state": self.last_state,
            "emotion": self.last_emotion,
            "head": self.last_head_state,
            "led": self.last_led,
            "reminders": self.reminders.list_active(),
            "connected_at": self.connected_at,
        }


def create_app(settings: BridgeSettings | None = None) -> FastAPI:
    cfg = settings or BridgeSettings()
    nfc_store = NfcProfileStore(cfg.resolved_nfc_profiles_path())
    ha_client = HomeAssistantClient(
        ha_url=cfg.ha_url,
        ha_token=cfg.ha_token,
        webhook_url=cfg.custom_webhook_url,
    )

    app = FastAPI(
        title="StackChan Gemini Live Bridge",
        version="0.1.0",
    )

    devices: dict[str, ConnectedDevice] = {}
    monitors: set[WebSocket] = set()

    async def broadcast_monitor(message: dict[str, Any]) -> None:
        if not monitors:
            return
        encoded = json.dumps(message, ensure_ascii=False)
        stale: list[WebSocket] = []
        for ws in list(monitors):
            try:
                await ws.send_text(encoded)
            except Exception:
                stale.append(ws)
        for ws in stale:
            monitors.discard(ws)

    def _check_auth(token: str | None, auth_header: str | None) -> bool:
        expected = cfg.bridge_auth_token.strip()
        if not expected:
            return True
        if token == expected:
            return True
        if auth_header:
            cleaned = auth_header.replace("Bearer ", "").strip()
            if cleaned == expected:
                return True
        return False

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "robot_name": cfg.robot_name,
            "model": cfg.gemini_model,
            "voice": cfg.gemini_voice,
            "gemini_api_key_configured": bool(cfg.gemini_api_key.strip()),
            "google_search_enabled": cfg.gemini_enable_google_search,
            "home_assistant_configured": ha_client.is_ha_configured,
            "connected_devices": len(devices),
        }

    @app.get("/api/devices")
    async def list_devices() -> dict[str, Any]:
        return {"devices": [d.summary() for d in devices.values()]}

    @app.get("/api/nfc/profiles")
    async def list_nfc_profiles() -> dict[str, Any]:
        return {"profiles": nfc_store.all_profiles()}

    @app.post("/api/devices/{device_id}/command")
    async def send_device_command(
        device_id: str, body: dict[str, Any]
    ) -> JSONResponse:
        dev = devices.get(device_id)
        if not dev:
            raise HTTPException(status_code=404, detail="Device not connected")
        tool_name = body.get("tool")
        if tool_name:
            res = await dev.tool_executor.execute(
                str(tool_name), body.get("args", {}), call_id="dashboard"
            )
            return JSONResponse(res)
        await dev.send_json(body)
        return JSONResponse({"ok": True})

    @app.post("/api/devices/{device_id}/sensor")
    async def inject_sensor_event(
        device_id: str, evt: SensorEventMessage
    ) -> dict[str, Any]:
        dev = devices.get(device_id)
        if not dev:
            raise HTTPException(status_code=404, detail="Device not connected")
        await dev.handle_sensor_event(evt)
        return {"ok": True}

    @app.websocket("/ws/stackchan")
    async def stackchan_ws(
        websocket: WebSocket,
        device_id: str = Query(default="stackchan-1"),
        token: str | None = Query(default=None),
    ) -> None:
        if not _check_auth(token, websocket.headers.get("authorization")):
            await websocket.close(code=4401, reason="Unauthorized")
            return

        await websocket.accept()
        logger.info("StackChan connected: %s", device_id)

        old = devices.get(device_id)
        if old is not None:
            await old.stop()

        device = ConnectedDevice(
            device_id=device_id,
            websocket=websocket,
            settings=cfg,
            nfc_store=nfc_store,
            ha_client=ha_client,
            broadcast_monitor=broadcast_monitor,
        )
        devices[device_id] = device
        await broadcast_monitor(
            {"type": "device_connected", "device": device.summary()}
        )

        try:
            await device.start()
            while True:
                msg = await websocket.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    await device.handle_binary_message(msg["bytes"])
                elif msg.get("text") is not None:
                    try:
                        parsed = json.loads(msg["text"])
                    except json.JSONDecodeError:
                        logger.warning("Ignoring invalid JSON from %s", device_id)
                        continue
                    await device.handle_json_message(parsed)
        except WebSocketDisconnect:
            logger.info("StackChan disconnected: %s", device_id)
        except Exception as exc:
            logger.exception("Error in StackChan WS (%s): %s", device_id, exc)
        finally:
            await device.stop()
            if devices.get(device_id) is device:
                del devices[device_id]
            await broadcast_monitor(
                {"type": "device_disconnected", "device_id": device_id}
            )

    @app.websocket("/ws/monitor")
    async def monitor_ws(websocket: WebSocket) -> None:
        await websocket.accept()
        monitors.add(websocket)
        try:
            await websocket.send_text(
                json.dumps(
                    {
                        "type": "snapshot",
                        "devices": [d.summary() for d in devices.values()],
                    }
                )
            )
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            monitors.discard(websocket)

    static_dir = Path(__file__).resolve().parents[2] / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/")
        async def root() -> FileResponse:
            return FileResponse(static_dir / "index.html")

    return app


app = create_app()


def main() -> None:
    import uvicorn

    cfg = BridgeSettings()
    uvicorn.run(
        "stackchan_bridge.server:app",
        host=cfg.bridge_host,
        port=cfg.bridge_port,
        reload=False,
    )


if __name__ == "__main__":
    main()
