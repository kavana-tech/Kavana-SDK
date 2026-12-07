"""Decode the packet-loss test mode's counter and timestamp from the SDK's
ordinary sensor callbacks.

On Mudra Pro / Mudra Ultimate firmware whose test mode carries the sample
timestamp, a sensor in packet-loss test mode (``set_*_test_mode``) carries,
in place of real data:

- wire channel 0 -- a 16-bit sample counter (the stock test mode), and
- wire channel 1 -- the low bits of that sample's own device timestamp
  (1 MHz): 24 bits on 24-bit channels (EMG at 24-bit resolution, PPG_H,
  PPG_F), 16 bits on 16-bit ones (EMG at 16-bit resolution, IMU accel-y).

The SDK is unchanged, so both arrive as the scaled floats of a normal
``set_on_*_ready`` callback. This undoes the native scaling exactly (every
scale is a power of two, or the float32 constant the native library itself
multiplied by) and rebuilds each full timestamp from the callback's
``timestamp`` -- the section's 64-bit trailer, which is one sample's own
timestamp: the oldest one on Mudra Pro and on Mudra Ultimate 1.0.4+ (single-slot
line), the newest one on Ultimate up to 1.0.3 and on the 1.1.0 line.
That sample's channel-1 value must equal the trailer's low bits; a section
where neither end matches is not test-mode data (e.g. the first ones before
test mode was armed, or stock firmware) and is dropped. The rest are unwrapped
from that anchor sample to sample, so only an interval longer than the
channel's wrap (65.5 ms at 16 bits) is ambiguous -- never a whole section.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

# Native scales (mudra_sdk/core/Computation/Constants.h), rebuilt in float32
# exactly as the library computes them.
_EMG_24_PER_COUNT = 1.0 / 4194304.0  # 2^-22: exact
_EMG_16_PER_COUNT = float(np.float32(1.0) / np.float32(32767.0))
_PPG_UV_PER_COUNT = float((np.float32(1.2) / np.float32(2097152.0)) * np.float32(1.0e6))
_IMU_ACC_RANGES_G = (2, 4, 8, 16)

# (channels per sample, [(per-count scale, timestamp bits), ...]) per sensor;
# the candidates cover settings the callback can't tell us (EMG resolution,
# IMU accel range), and the trailer check picks the one in force.
_EMG_CANDIDATES = [(_EMG_24_PER_COUNT, 24), (_EMG_16_PER_COUNT, 16)]
_IMU_CANDIDATES = [(g / 32768.0, 16) for g in _IMU_ACC_RANGES_G]
_PPG_CANDIDATES = [(_PPG_UV_PER_COUNT, 24)]

COUNTER_BITS = 16

# (sensor, full timestamps us, counters) per accepted section
OnTestSection = Callable[[str, List[int], List[int]], None]


class TestModeDecoder:
    """Turns one sensor's ready-callback payloads into (timestamps, counters)."""

    def __init__(self, sensor: str, channels: int, on_section: OnTestSection):
        self.sensor = sensor
        self.channels = channels
        self._on_section = on_section
        scales = (
            _EMG_CANDIDATES
            if sensor == "EMG"
            else _IMU_CANDIDATES
            if sensor in ("IMU_H", "IMU_F")
            else _PPG_CANDIDATES
        )
        # Anchor: which sample the section trailer stamps -- the newest (-1,
        # Mudra Ultimate up to 1.0.3 and the 1.1.0 line) or the oldest (0,
        # Mudra Pro, Ultimate 1.0.4+). Both are tried; the trailer check picks.
        self._candidates = [(per_count, bits, anchor) for anchor in (-1, 0) for per_count, bits in scales]
        self._last_match: Optional[Tuple[float, int, int]] = None
        self.rejected_sections = 0

    def __call__(self, timestamp: int, data: Sequence[float], frequency: int, frequency_std: float) -> None:
        """Pass as the sensor's ``set_on_*_ready`` callback (SDK thread)."""
        n = len(data) // self.channels if self.channels else 0
        if n == 0:
            return
        # Channel-major: all of ch0's samples, then all of ch1's, ...
        ch0 = data[0:n]
        ch1 = data[n : 2 * n]

        decoded = self._decode(timestamp, ch0, ch1)
        if decoded is None:
            self.rejected_sections += 1
            return
        self._on_section(self.sensor, *decoded)

    def _decode(self, trailer: int, ch0: Sequence[float], ch1: Sequence[float]) -> Optional[Tuple[List[int], List[int]]]:
        candidates = self._candidates
        if self._last_match is not None:
            candidates = [self._last_match] + [c for c in candidates if c != self._last_match]
        n = len(ch1)
        for per_count, bits, anchor in candidates:
            mask = (1 << bits) - 1
            if int(round(ch1[anchor] / per_count)) & mask != trailer & mask:
                continue
            self._last_match = (per_count, bits, anchor)
            raw = [int(round(v / per_count)) & mask for v in ch1]
            a = anchor % n
            stamps = [0] * n
            stamps[a] = trailer
            for i in range(a + 1, n):
                stamps[i] = stamps[i - 1] + ((raw[i] - raw[i - 1]) & mask)
            for i in range(a - 1, -1, -1):
                stamps[i] = stamps[i + 1] - ((raw[i + 1] - raw[i]) & mask)
            counter_mask = (1 << COUNTER_BITS) - 1
            counters = [int(round(v / per_count)) & counter_mask for v in ch0]
            return stamps, counters
        return None
