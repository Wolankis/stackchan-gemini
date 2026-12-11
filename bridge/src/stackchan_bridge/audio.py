from __future__ import annotations

import array
import math
import sys

# M5Stack StackChan CoreS3 runs I2S codec at 24 kHz for both input and output.
# Gemini Live API accepts 16 kHz PCM16 mono input and produces 24 kHz PCM16 mono output.
ROBOT_SAMPLE_RATE = 24000
GEMINI_INPUT_SAMPLE_RATE = 16000
GEMINI_OUTPUT_SAMPLE_RATE = 24000


def _bytes_to_int16(pcm_bytes: bytes) -> array.array:
    usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable_len])
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _int16_to_bytes(samples: array.array) -> bytes:
    if sys.byteorder != "little":
        samples = array.array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def resample_pcm16_mono(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Linear-interpolation PCM16 little-endian mono resampler (zero external C deps)."""
    if not pcm_bytes or src_rate == dst_rate:
        return pcm_bytes

    src = _bytes_to_int16(pcm_bytes)
    n_src = len(src)
    if n_src == 0:
        return b""

    n_dst = max(1, int(round(n_src * dst_rate / src_rate)))
    dst = array.array("h", [0]) * n_dst
    ratio = src_rate / dst_rate

    for i in range(n_dst):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        if idx + 1 < n_src:
            val = src[idx] * (1.0 - frac) + src[idx + 1] * frac
        else:
            val = float(src[n_src - 1])
        clamped = max(-32768, min(32767, int(round(val))))
        dst[i] = clamped

    return _int16_to_bytes(dst)


def pcm_24k_to_16k(pcm_bytes: bytes) -> bytes:
    """Downsample StackChan 24 kHz PCM16 mono to Gemini Live 16 kHz PCM16 mono."""
    return resample_pcm16_mono(pcm_bytes, ROBOT_SAMPLE_RATE, GEMINI_INPUT_SAMPLE_RATE)


def pcm_16k_to_24k(pcm_bytes: bytes) -> bytes:
    """Upsample 16 kHz PCM16 mono to StackChan 24 kHz PCM16 mono."""
    return resample_pcm16_mono(pcm_bytes, GEMINI_INPUT_SAMPLE_RATE, ROBOT_SAMPLE_RATE)


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    """Return normalized RMS amplitude in [0.0, 1.0] for VU meter / lip-sync telemetry."""
    samples = _bytes_to_int16(pcm_bytes)
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return min(1.0, math.sqrt(mean_sq) / 32768.0)
