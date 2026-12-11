from __future__ import annotations

import datetime
from typing import Any, Awaitable, Callable

from .home_assistant import HomeAssistantClient
from .protocol import (
    VALID_EMOTIONS,
    VALID_GESTURES,
    VALID_LED_EFFECTS,
    clamp_head_angles,
    clamp_led_rgb,
)
from .reminders import ReminderManager


def build_function_declarations(
    include_home_assistant: bool = True,
) -> list[dict[str, Any]]:
    """Return Gemini Live API function declarations for StackChan hardware & extra tools."""
    declarations: list[dict[str, Any]] = [
        {
            "name": "set_head_angles",
            "description": (
                "Move StackChan's motorized head to specific yaw/pitch angles in degrees. "
                "For natural conversation stay within yaw [-45, 45] and pitch [0, 45]. "
                "Full range: yaw -128 (left) to 128 (right), pitch 0 (forward) to 90 (up), "
                "speed 100-1000 (180 is natural)."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "yaw": {
                        "type": "INTEGER",
                        "description": "Horizontal angle (-128 left to 128 right). Omit to keep current.",
                    },
                    "pitch": {
                        "type": "INTEGER",
                        "description": "Vertical angle (0 forward to 90 up). Omit to keep current.",
                    },
                    "speed": {
                        "type": "INTEGER",
                        "description": "Servo speed 100-1000 (default 180).",
                    },
                },
            },
        },
        {
            "name": "get_head_angles",
            "description": "Read StackChan's current head yaw and pitch angles in degrees.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "play_gesture",
            "description": "Perform an expressive physical head gesture animation.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "gesture": {
                        "type": "STRING",
                        "enum": list(VALID_GESTURES),
                        "description": "Gesture animation to perform.",
                    }
                },
                "required": ["gesture"],
            },
        },
        {
            "name": "set_emotion",
            "description": "Change StackChan's facial expression on the 2-inch avatar screen.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "emotion": {
                        "type": "STRING",
                        "enum": list(VALID_EMOTIONS),
                        "description": "Avatar facial emotion.",
                    },
                    "duration_ms": {
                        "type": "INTEGER",
                        "description": "Optional auto-reset duration in ms (0 = keep until changed).",
                    },
                },
                "required": ["emotion"],
            },
        },
        {
            "name": "set_led_color",
            "description": (
                "Control StackChan's 12 internal RGB LEDs (safe range 0-168 per channel). "
                "This is for the robot's own body LEDs, NOT room lights."
            ),
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "red": {"type": "INTEGER", "description": "Red intensity 0-168."},
                    "green": {"type": "INTEGER", "description": "Green intensity 0-168."},
                    "blue": {"type": "INTEGER", "description": "Blue intensity 0-168."},
                    "effect": {
                        "type": "STRING",
                        "enum": list(VALID_LED_EFFECTS),
                        "description": "LED lighting effect (default solid).",
                    },
                },
                "required": ["red", "green", "blue"],
            },
        },
        {
            "name": "capture_photo",
            "description": (
                "Capture a fresh image from StackChan's onboard camera so you can see what is "
                "in front of the robot right now."
            ),
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "set_camera_stream",
            "description": "Enable or disable periodic live camera frames from StackChan's camera.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "enabled": {
                        "type": "BOOLEAN",
                        "description": "True to start continuous vision frames, False to stop.",
                    },
                    "interval_ms": {
                        "type": "INTEGER",
                        "description": "Frame interval in ms (1000-5000, default 1500).",
                    },
                },
                "required": ["enabled"],
            },
        },
        {
            "name": "create_reminder",
            "description": "Schedule a spoken & visual reminder on StackChan after duration_seconds.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "duration_seconds": {
                        "type": "INTEGER",
                        "description": "Delay in seconds (1 to 86400).",
                    },
                    "message": {
                        "type": "STRING",
                        "description": "Reminder message to display and announce.",
                    },
                    "repeat": {
                        "type": "BOOLEAN",
                        "description": "Repeat reminder periodically (default false).",
                    },
                },
                "required": ["duration_seconds", "message"],
            },
        },
        {
            "name": "list_reminders",
            "description": "List all active scheduled reminders.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "cancel_reminder",
            "description": "Cancel an active reminder by its ID.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "reminder_id": {
                        "type": "STRING",
                        "description": "Reminder ID returned by create_reminder or list_reminders.",
                    }
                },
                "required": ["reminder_id"],
            },
        },
        {
            "name": "get_current_time",
            "description": "Get the current local date and time on the bridge server.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
    ]

    if include_home_assistant:
        declarations.extend(
            [
                {
                    "name": "control_smart_home",
                    "description": (
                        "Call a Home Assistant service to control lights, switches, scenes, climate, etc."
                    ),
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "domain": {
                                "type": "STRING",
                                "description": "Home Assistant domain, e.g. light, switch, scene, climate.",
                            },
                            "service": {
                                "type": "STRING",
                                "description": "Service name, e.g. turn_on, turn_off, toggle.",
                            },
                            "entity_id": {
                                "type": "STRING",
                                "description": "Target entity ID, e.g. light.living_room.",
                            },
                        },
                        "required": ["domain", "service"],
                    },
                },
                {
                    "name": "get_smart_home_state",
                    "description": "Query the current state of a Home Assistant entity (sensor, light, thermostat).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "entity_id": {
                                "type": "STRING",
                                "description": "Entity ID, e.g. sensor.living_room_temperature.",
                            }
                        },
                        "required": ["entity_id"],
                    },
                },
                {
                    "name": "trigger_automation_webhook",
                    "description": "Trigger a custom automation webhook (IFTTT, n8n, Node-RED, Make).",
                    "parameters": {
                        "type": "OBJECT",
                        "properties": {
                            "event_name": {
                                "type": "STRING",
                                "description": "Event identifier to send.",
                            },
                            "note": {
                                "type": "STRING",
                                "description": "Optional note or parameter.",
                            },
                        },
                        "required": ["event_name"],
                    },
                },
            ]
        )

    return declarations


RobotCommandSender = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class ToolExecutor:
    """Dispatches Gemini Function Calling invocations to StackChan hardware or server services."""

    def __init__(
        self,
        send_robot_command: RobotCommandSender,
        reminders: ReminderManager,
        ha_client: HomeAssistantClient,
    ) -> None:
        self._send_robot_command = send_robot_command
        self._reminders = reminders
        self._ha = ha_client

    async def execute(
        self, name: str, args: dict[str, Any] | None, call_id: str = ""
    ) -> dict[str, Any]:
        params = args or {}

        if name == "set_head_angles":
            yaw, pitch, speed = clamp_head_angles(
                params.get("yaw"), params.get("pitch"), params.get("speed", 180)
            )
            cmd: dict[str, Any] = {
                "type": "set_head_angles",
                "speed": speed,
                "call_id": call_id,
            }
            if yaw is not None:
                cmd["yaw"] = yaw
            if pitch is not None:
                cmd["pitch"] = pitch
            await self._send_robot_command(cmd)
            return {"ok": True, "yaw": yaw, "pitch": pitch, "speed": speed}

        if name == "get_head_angles":
            return await self._send_robot_command(
                {"type": "get_head_angles", "call_id": call_id, "_expect_reply": True}
            )

        if name == "play_gesture":
            gesture = str(params.get("gesture", "nod"))
            if gesture not in VALID_GESTURES:
                return {"ok": False, "error": f"Invalid gesture: {gesture}"}
            await self._send_robot_command(
                {"type": "play_gesture", "gesture": gesture, "call_id": call_id}
            )
            return {"ok": True, "gesture": gesture}

        if name == "set_emotion":
            emotion = str(params.get("emotion", "neutral")).lower()
            if emotion not in VALID_EMOTIONS:
                return {"ok": False, "error": f"Invalid emotion: {emotion}"}
            duration_ms = max(0, int(params.get("duration_ms", 0)))
            await self._send_robot_command(
                {
                    "type": "set_emotion",
                    "emotion": emotion,
                    "duration_ms": duration_ms,
                    "call_id": call_id,
                }
            )
            return {"ok": True, "emotion": emotion, "duration_ms": duration_ms}

        if name == "set_led_color":
            r, g, b = clamp_led_rgb(
                params.get("red", 0),
                params.get("green", 0),
                params.get("blue", 0),
            )
            effect = str(params.get("effect", "solid")).lower()
            if effect not in VALID_LED_EFFECTS:
                effect = "solid"
            await self._send_robot_command(
                {
                    "type": "set_led_color",
                    "r": r,
                    "g": g,
                    "b": b,
                    "effect": effect,
                    "call_id": call_id,
                }
            )
            return {"ok": True, "r": r, "g": g, "b": b, "effect": effect}

        if name == "capture_photo":
            await self._send_robot_command(
                {"type": "capture_photo", "call_id": call_id}
            )
            return {
                "ok": True,
                "status": "Photo capture triggered; JPEG frame will arrive in the live video stream shortly.",
            }

        if name == "set_camera_stream":
            enabled = bool(params.get("enabled", False))
            interval_ms = max(800, min(10000, int(params.get("interval_ms", 1500))))
            await self._send_robot_command(
                {
                    "type": "set_camera_stream",
                    "enabled": enabled,
                    "interval_ms": interval_ms,
                }
            )
            return {"ok": True, "enabled": enabled, "interval_ms": interval_ms}

        if name == "create_reminder":
            reminder = self._reminders.create(
                duration_seconds=int(params.get("duration_seconds", 60)),
                message=str(params.get("message", "¡Recordatorio!")),
                repeat=bool(params.get("repeat", False)),
            )
            return {"ok": True, "reminder": reminder.to_dict()}

        if name == "list_reminders":
            return {"ok": True, "reminders": self._reminders.list_active()}

        if name == "cancel_reminder":
            rid = str(params.get("reminder_id", ""))
            removed = self._reminders.cancel(rid)
            return {"ok": removed, "reminder_id": rid}

        if name == "get_current_time":
            now = datetime.datetime.now().astimezone()
            return {
                "ok": True,
                "iso": now.isoformat(),
                "human": now.strftime("%A %d/%m/%Y %H:%M:%S %Z"),
            }

        if name == "control_smart_home":
            return await self._ha.call_service(
                domain=str(params.get("domain", "")),
                service=str(params.get("service", "")),
                entity_id=params.get("entity_id"),
            )

        if name == "get_smart_home_state":
            return await self._ha.get_entity_state(str(params.get("entity_id", "")))

        if name == "trigger_automation_webhook":
            return await self._ha.trigger_webhook(
                event_name=str(params.get("event_name", "stackchan_event")),
                payload={"note": params.get("note", "")},
            )

        return {"ok": False, "error": f"Unknown tool: {name}"}
