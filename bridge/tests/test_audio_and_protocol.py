import array
import math
import pytest

from stackchan_bridge.audio import (
    compute_pcm16_rms,
    pcm_16k_to_24k,
    pcm_24k_to_16k,
)
from stackchan_bridge.protocol import (
    BinaryFrameType,
    clamp_head_angles,
    clamp_led_rgb,
    decode_binary_frame,
    encode_binary_frame,
)


def _sine_pcm16(freq_hz: float, sample_rate: int, duration_s: float) -> bytes:
    n = int(sample_rate * duration_s)
    samples = array.array(
        "h",
        [int(16000 * math.sin(2.0 * math.pi * freq_hz * i / sample_rate)) for i in range(n)],
    )
    return samples.tobytes()


def test_pcm_24k_to_16k_and_back_preserves_length_ratio():
    pcm24 = _sine_pcm16(440.0, 24000, 0.1)  # 2400 samples = 4800 bytes
    pcm16 = pcm_24k_to_16k(pcm24)
    assert len(pcm16) == 3200  # 1600 samples * 2 bytes

    roundtrip = pcm_16k_to_24k(pcm16)
    assert len(roundtrip) == 4800
    assert compute_pcm16_rms(roundtrip) > 0.25


def test_binary_frame_roundtrip():
    payload = b"\x01\x02\x03\x04"
    encoded = encode_binary_frame(BinaryFrameType.CAMERA_JPEG, payload)
    assert encoded[0] == 0x02
    frame_type, decoded = decode_binary_frame(encoded)
    assert frame_type == BinaryFrameType.CAMERA_JPEG
    assert decoded == payload

    with pytest.raises(ValueError):
        decode_binary_frame(b"")


def test_hardware_clamps():
    assert clamp_head_angles(250, -30, 50) == (128, 0, 100)
    assert clamp_head_angles(-200, 120, 9999) == (-128, 90, 1000)
    assert clamp_head_angles(None, 30, 200) == (None, 30, 200)
    assert clamp_led_rgb(-5, 100, 255) == (0, 100, 168)
