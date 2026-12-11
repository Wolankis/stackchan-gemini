from __future__ import annotations

from enum import IntEnum
from typing import Any, Literal
from pydantic import BaseModel, Field


class BinaryFrameType(IntEnum):
    """1-byte header prefix for binary WebSocket frames between StackChan and Bridge."""

    AUDIO_PCM_24K = 0x01
    CAMERA_JPEG = 0x02


def encode_binary_frame(frame_type: BinaryFrameType, payload: bytes) -> bytes:
    """Pack a binary WebSocket frame: [1-byte type][raw payload]."""
    return bytes([int(frame_type)]) + payload


def decode_binary_frame(data: bytes) -> tuple[BinaryFrameType, bytes]:
    """Unpack a binary WebSocket frame."""
    if not data:
        raise ValueError("Empty binary frame")
    frame_type = BinaryFrameType(data[0])
    return frame_type, data[1:]


VALID_EMOTIONS = ("neutral", "happy", "angry", "sad", "doubt", "sleepy")
VALID_GESTURES = (
    "nod",
    "shake_head",
    "look_around",
    "happy_wiggle",
    "sleepy_droop",
    "center",
)
VALID_LED_EFFECTS = ("solid", "breath", "rainbow", "off")


class HelloMessage(BaseModel):
    type: Literal["hello"] = "hello"
    device_id: str = "stackchan-unknown"
    fw_version: str = "0.0.0"
    capabilities: list[str] = Field(default_factory=list)


class SensorEventMessage(BaseModel):
    type: Literal["sensor"] = "sensor"
    sensor: Literal["head_touch", "imu", "nfc"]
    gesture: str | None = None
    event: str | None = None
    uid: str | None = None
    tag_type: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class HeadStateMessage(BaseModel):
    type: Literal["head_state"] = "head_state"
    yaw: int = 0
    pitch: int = 0
    call_id: str | None = None


class ToolResultMessage(BaseModel):
    type: Literal["tool_result"] = "tool_result"
    call_id: str
    ok: bool = True
    result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


def clamp_head_angles(
    yaw: int | None, pitch: int | None, speed: int = 180
) -> tuple[int | None, int | None, int]:
    """Clamp head angles and speed to safe StackChan servo mechanical limits."""
    clamped_yaw = None if yaw is None else max(-128, min(128, int(yaw)))
    clamped_pitch = None if pitch is None else max(0, min(90, int(pitch)))
    clamped_speed = max(100, min(1000, int(speed)))
    return clamped_yaw, clamped_pitch, clamped_speed


def clamp_led_rgb(r: int, g: int, b: int) -> tuple[int, int, int]:
    """Clamp RGB LED intensities to StackChan hardware safe range (0-168)."""
    return (
        max(0, min(168, int(r))),
        max(0, min(168, int(g))),
        max(0, min(168, int(b))),
    )
