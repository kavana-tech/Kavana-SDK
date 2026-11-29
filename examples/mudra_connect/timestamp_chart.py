"""Sample-timing charts, jump detection and CSV recorder for the Sensor
Test tab.

Fed per section with every sample's full device timestamp and its
packet-loss counter, decoded by testmode_ts.py from the test mode of Mudra
Pro / Mudra Ultimate firmware that carries the sample timestamp. This plots,
per sensor, the interval to the previous sample (``ts[n+1] - ts[n]``, in
microseconds) against that sample's own timestamp,
flags *jumps* -- intervals longer than the sensor's threshold, or lost
samples (a counter gap) -- and can write
every sample, and separately every jump, to CSV.

All five sensors share one device clock, so the panels share their X axis:
a gap that hits several sensors at once lines up vertically.

Two clocks are in play. The device timestamp is the firmware's 1 MHz counter.
The PC (host) time is when the notification carrying the sample reached the
SDK callback, so every sample of one section shares it and it includes BLE
latency. Their difference over time is the drift between the two clocks.
"""

from __future__ import annotations

import csv
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from typing import Deque, Dict, List, Optional, TextIO, Tuple

import tkinter as tk

import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

SENSORS = ("EMG", "IMU_H", "IMU_F", "PPG_H", "PPG_F")
_COLORS = {
    "EMG": "#56b4e9",
    "IMU_H": "#e69f00",
    "IMU_F": "#cc79a7",
    "PPG_H": "#009e73",
    "PPG_F": "#f0e442",
}
_JUMP_COLOR = "#e05555"
_THRESHOLD_COLOR = "#888888"

WINDOW_CHOICES_S = (1, 5, 10, 30, 60)
DEFAULT_WINDOW_S = 5
# Kept regardless of the visible window, so widening it shows history at once.
_HISTORY_US = max(WINDOW_CHOICES_S) * 1_000_000
# Redrawing five panels of up to ~2000 Hz x 60 s each is the expensive part;
# ingestion and CSV writing still run on every app refresh tick.
_REDRAW_INTERVAL_S = 0.25
# Above this many points a panel is drawn as a per-bin min/max envelope, so
# a single long interval is never lost between pixel columns.
_PLOT_BINS = 1500

# ---- Jump detection ---------------------------------------------------------
# An interval longer than its sensor's threshold is a jump. The defaults suit
# EMG at 2000 Hz (500 us), IMU at 1600 Hz (625 us) and PPG at 400 Hz
# (2500 us); at other rates, set the threshold in the tab. The interval that
# spans a sensor being switched off and on is never one (see restart()).
DEFAULT_JUMP_THRESHOLDS_US: Dict[str, int] = {
    "EMG": 600,
    "IMU_H": 800,
    "IMU_F": 800,
    "PPG_H": 2800,
    "PPG_F": 2800,
}
# The rates those defaults were set for. Start rescales a sensor's threshold
# to the ODR it actually runs at, keeping the same ratio to the sample period
# (EMG 600 us at 2000 Hz -> 1200 us at 1000 Hz).
_THRESHOLD_REF_ODR_HZ: Dict[str, int] = {"EMG": 2000, "IMU_H": 1600, "IMU_F": 1600, "PPG_H": 400, "PPG_F": 400}


def threshold_for_odr(sensor: str, odr_hz: int) -> int:
    return round(DEFAULT_JUMP_THRESHOLDS_US[sensor] * _THRESHOLD_REF_ODR_HZ[sensor] / odr_hz)
# Drift: each side's offset (host - device) is taken as the minimum over this
# much device time, which strips most of the BLE latency jitter from it.
_DRIFT_SPAN_US = 1_000_000
# Shown jump markers kept per sensor.
_JUMP_MARKERS = 5000

# Packet-loss test mode's sample counter (testmode_ts.py) wraps at 16 bits.
_COUNTER_MOD = 1 << 16

SAMPLE_CSV_HEADER = [
    "sensor",
    "timestamp_us",
    "delta_us",
    "host_time_us",
    "host_delta_us",
    "drift_us",
    "counter",
    "lost_before",
]
JUMP_CSV_HEADER = [
    "sensor",
    "timestamp_us",
    "host_time_us",
    "host_time",
    "jump_delta_us",
    "threshold_us",
    "lost_samples",
    "cause",
    "since_prev_jump_us",
]


@dataclass
class Jump:
    sensor: str
    ts_us: int
    host_us: int
    delta_us: int
    threshold_us: int
    # Samples the test-mode counter says went missing right before this one.
    lost: int
    # Device time since this sensor's previous jump; None for its first one
    # since the stream (re)started.
    since_prev_us: Optional[int]

    @property
    def cause(self) -> str:
        """``lost``: samples never arrived (counter gap) -- packet loss. ``timing``:
        none missing, the interval itself was long -- a real sampling gap."""
        return "lost" if self.lost else "timing"

    @property
    def host_time(self) -> str:
        return format_host_time(self.host_us)


def format_host_time(host_us: int) -> str:
    """Local wall-clock time, millisecond resolution."""
    return datetime.fromtimestamp(host_us / 1e6).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


class _Track:
    """Everything kept for one sensor."""

    def __init__(self) -> None:
        self.t: Deque[int] = deque()
        self.d: Deque[int] = deque()
        self.jump_t: Deque[int] = deque(maxlen=_JUMP_MARKERS)
        self.jump_d: Deque[int] = deque(maxlen=_JUMP_MARKERS)
        self.clear_stats()
        self.restart()

    def clear_stats(self) -> None:
        """Clear: history, all-time stats, jumps and the drift reference."""
        self.t.clear()
        self.d.clear()
        self.jump_t.clear()
        self.jump_d.clear()
        self.total = 0
        self.jumps = 0
        self.lost = 0
        self.min_d: Optional[int] = None
        self.max_d: Optional[int] = None
        # Extremes of the intervals that weren't jumps.
        self.normal_min_d: Optional[int] = None
        self.normal_max_d: Optional[int] = None
        self.reset_drift()

    def restart(self) -> None:
        """Sensor switched on/off: the next sample has no predecessor, so the
        off period is never counted as an interval (or a jump)."""
        self.last_ts: Optional[int] = None
        self.last_host: Optional[int] = None
        self.prev_jump_ts: Optional[int] = None
        self.prev_counter: Optional[int] = None
        self.reset_drift()

    def reset_drift(self) -> None:
        self.anchor: Optional[Tuple[int, int]] = None  # (device us, host us)
        self.first_offset: Optional[int] = None  # min(host - device) over the first span
        self.recent_offsets: Deque[Tuple[int, int]] = deque()  # (device us, host - device)


class TimestampCharts:
    """Per-sensor inter-sample interval (us) vs device time (s)."""

    def __init__(self, parent: tk.Widget):
        self._lock = Lock()
        # (sensor, timestamps, counters, host us); timestamps None = restart marker
        self._pending: List[Tuple[str, Optional[List[int]], List[int], int]] = []
        # Host clock: wall-clock µs, advanced by a monotonic counter so an NTP
        # step mid-run can't fake a drift.
        self._wall0_us = time.time_ns() // 1000
        self._perf0_ns = time.perf_counter_ns()

        self._tracks: Dict[str, _Track] = {s: _Track() for s in SENSORS}
        self._dirty = False
        self._last_draw = 0.0
        self.window_s = DEFAULT_WINDOW_S
        self.thresholds: Dict[str, int] = dict(DEFAULT_JUMP_THRESHOLDS_US)
        # Jumps found since the panel last took them (take_new_jumps).
        self._new_jumps: List[Jump] = []

        self._csv_file: Optional[TextIO] = None
        self._csv_writer = None
        self._jump_file: Optional[TextIO] = None
        self._jump_writer = None
        self.recording_path: Optional[str] = None
        self.jumps_path: Optional[str] = None
        self.recorded_rows = 0
        self.recorded_jumps = 0

        self.figure = Figure(figsize=(8.5, 7.5), dpi=90, facecolor="#101010")
        self.figure.subplots_adjust(left=0.08, right=0.98, top=0.97, bottom=0.07, hspace=0.35)
        self._axes = {}
        self._lines = {}
        self._jump_marks = {}
        self._threshold_lines = {}
        first_ax = None
        for i, sensor in enumerate(SENSORS):
            ax = self.figure.add_subplot(len(SENSORS), 1, i + 1, sharex=first_ax)
            first_ax = first_ax or ax
            ax.set_facecolor("#000000")
            ax.set_title(f"{sensor}  Δt (µs)", fontsize=8, color="#dddddd", pad=2, loc="left")
            ax.grid(True, color="#222222", linewidth=0.6)
            ax.tick_params(labelsize=7, colors="#888888")
            # Absolute values: an offset ("+2.5e3") would hide the interval itself.
            ax.ticklabel_format(axis="both", useOffset=False, style="plain")
            for spine in ax.spines.values():
                spine.set_color("#333333")
            (line,) = ax.plot([], [], lw=0.8, color=_COLORS[sensor])
            (marks,) = ax.plot(
                [], [], ls="none", marker="o", ms=5, mfc="none", mec=_JUMP_COLOR, mew=1.2
            )
            (threshold_line,) = ax.plot([], [], lw=0.7, ls="--", color=_THRESHOLD_COLOR)
            self._axes[sensor] = ax
            self._lines[sensor] = line
            self._jump_marks[sensor] = marks
            self._threshold_lines[sensor] = threshold_line
        self._axes[SENSORS[-1]].set_xlabel("device timestamp (s)", fontsize=8, color="#aaaaaa")

        self.canvas = FigureCanvasTkAgg(self.figure, master=parent)
        self._widget = self.canvas.get_tk_widget()
        self._widget.configure(bg="#101010", highlightthickness=0)
        self._widget.pack(fill=tk.BOTH, expand=True)
        self.canvas.draw()

    def host_now_us(self) -> int:
        return self._wall0_us + (time.perf_counter_ns() - self._perf0_ns) // 1000

    # ---- SDK thread ---------------------------------------------------------

    def enqueue(self, sensor: str, timestamps_us: List[int], counters: List[int]) -> None:
        """Thread-safe: one decoded test-mode section (testmode_ts.py) -- full
        per-sample timestamps plus their 16-bit counters. Stamps the arrival
        time, which becomes every sample's host time."""
        if sensor not in self._tracks:
            return
        host_us = self.host_now_us()
        with self._lock:
            self._pending.append((sensor, timestamps_us, counters, host_us))

    def mark_restart(self, sensor: str) -> None:
        """Thread-safe: the sensor is being switched on or off. Call BEFORE
        sending the command, so the marker is queued ahead of any sample the
        restarted stream produces."""
        if sensor not in self._tracks:
            return
        with self._lock:
            self._pending.append((sensor, None, [], 0))

    # ---- Tk thread ----------------------------------------------------------

    def set_window(self, seconds: int) -> None:
        self.window_s = seconds
        self._dirty = True

    def set_threshold_us(self, sensor: str, threshold_us: int) -> None:
        """Applies from the next interval on; earlier jumps stay as found."""
        self.thresholds[sensor] = threshold_us
        self._dirty = True

    def clear(self) -> None:
        """Forget the plotted history, the all-time stats, the jumps and the
        drift reference. A recording keeps running, and deltas stay continuous
        across the clear (the last timestamp is kept)."""
        for track in self._tracks.values():
            track.clear_stats()
        self._dirty = True

    def start_recording(self, path: str) -> None:
        """Every sample to ``path``; every jump to ``<path stem>_jumps.csv``."""
        self.stop_recording()
        stem, ext = os.path.splitext(path)
        jumps_path = f"{stem}_jumps{ext or '.csv'}"
        self._csv_file = open(path, "w", newline="", encoding="utf-8")
        try:
            self._jump_file = open(jumps_path, "w", newline="", encoding="utf-8")
        except OSError:
            self._csv_file.close()
            self._csv_file = None
            raise
        self._csv_writer = csv.writer(self._csv_file)
        self._csv_writer.writerow(SAMPLE_CSV_HEADER)
        self._jump_writer = csv.writer(self._jump_file)
        self._jump_writer.writerow(JUMP_CSV_HEADER)
        self.recording_path = path
        self.jumps_path = jumps_path
        self.recorded_rows = 0
        self.recorded_jumps = 0

    def stop_recording(self) -> Tuple[int, int]:
        """Close both CSVs, if open; returns (sample rows, jump rows) written."""
        for f in (self._csv_file, self._jump_file):
            if f is not None:
                f.close()
        self._csv_file = self._jump_file = None
        self._csv_writer = self._jump_writer = None
        return self.recorded_rows, self.recorded_jumps

    @property
    def is_recording(self) -> bool:
        return self._csv_file is not None

    def take_new_jumps(self) -> List[Jump]:
        jumps, self._new_jumps = self._new_jumps, []
        return jumps

    def drain_and_redraw(self) -> bool:
        """Call from the Tk-thread chart-refresh tick. Returns True when it
        redrew, i.e. when :meth:`stats` has something new to say."""
        with self._lock:
            pending = self._pending
            self._pending = []

        for sensor, stamps, counters, host_us in pending:
            if stamps is None:
                self._tracks[sensor].restart()
            else:
                self._ingest(sensor, stamps, host_us, counters)

        if not self._dirty or not self._widget.winfo_ismapped():
            return False
        now = time.monotonic()
        if now - self._last_draw < _REDRAW_INTERVAL_S:
            return False
        self._last_draw = now
        self._dirty = False
        self._redraw()
        return True

    def stats(self) -> Dict[str, str]:
        """Four lines per sensor: rate (visible window), samples, jumps and
        lost samples (test-mode counter);
        the all-time interval extremes (since Clear); the extremes seen inside
        the intervals that weren't jumps, and the threshold; the PC-vs-device
        clock drift."""
        out: Dict[str, str] = {}
        latest = self._latest_ts()
        for sensor in SENSORS:
            tr = self._tracks[sensor]
            if tr.min_d is None:
                out[sensor] = f"{sensor:6} —  n {tr.total}\n\n\n"
                continue
            t, _ = self._visible(sensor, latest)
            span_s = (t[-1] - t[0]) / 1e6 if t.size > 1 else 0.0
            rate = (t.size - 1) / span_s if span_s > 0 else 0.0
            seen = (
                f"{tr.normal_min_d}–{tr.normal_max_d}" if tr.normal_min_d is not None else "—"
            )
            out[sensor] = (
                f"{sensor:6} {rate:7.1f} Hz  n {tr.total}  jumps {tr.jumps}  {self._lost_text(tr)}\n"
                f"  Δ all-time {tr.min_d}–{tr.max_d} µs\n"
                f"  normal {seen} (jump > {self.thresholds[sensor]})\n"
                f"  {self._drift_text(tr)}"
            )
        return out

    # ---- internals ----------------------------------------------------------

    def _ingest(self, sensor: str, stamps: List[int], host_us: int, counters: List[int]) -> None:
        tr = self._tracks[sensor]
        writer = self._csv_writer
        for ts, counter in zip(stamps, counters):
            delta = None if tr.last_ts is None else ts - tr.last_ts
            host_delta = None if tr.last_host is None else host_us - tr.last_host
            drift = self._feed_drift(tr, ts, host_us)
            lost = 0
            if tr.prev_counter is not None:
                lost = (counter - tr.prev_counter - 1) % _COUNTER_MOD
                tr.lost += lost
            tr.prev_counter = counter

            if delta is not None:
                tr.t.append(ts)
                tr.d.append(delta)
                tr.min_d = delta if tr.min_d is None else min(tr.min_d, delta)
                tr.max_d = delta if tr.max_d is None else max(tr.max_d, delta)
                self._check_jump(sensor, tr, ts, host_us, delta, lost)

            if writer is not None:
                writer.writerow(
                    [
                        sensor,
                        ts,
                        "" if delta is None else delta,
                        host_us,
                        "" if host_delta is None else host_delta,
                        drift,
                        counter,
                        "" if delta is None else lost,
                    ]
                )
                self.recorded_rows += 1
            tr.last_ts = ts
            tr.last_host = host_us
        tr.total += len(stamps)

        if tr.t:
            cutoff = tr.t[-1] - _HISTORY_US
            while tr.t and tr.t[0] < cutoff:
                tr.t.popleft()
                tr.d.popleft()
        self._dirty = True

    def _check_jump(
        self, sensor: str, tr: _Track, ts: int, host_us: int, delta: int, lost: int
    ) -> None:
        """A jump is an interval over the threshold OR any lost samples -- a
        loss is always logged, even under a threshold set too high to see it."""
        threshold = self.thresholds[sensor]
        if delta <= threshold and not lost:
            tr.normal_min_d = delta if tr.normal_min_d is None else min(tr.normal_min_d, delta)
            tr.normal_max_d = delta if tr.normal_max_d is None else max(tr.normal_max_d, delta)
            return

        jump = Jump(
            sensor=sensor,
            ts_us=ts,
            host_us=host_us,
            delta_us=delta,
            threshold_us=threshold,
            lost=lost,
            since_prev_us=None if tr.prev_jump_ts is None else ts - tr.prev_jump_ts,
        )
        tr.prev_jump_ts = ts
        tr.jumps += 1
        tr.jump_t.append(ts)
        tr.jump_d.append(delta)
        self._new_jumps.append(jump)
        if self._jump_writer is not None:
            self._jump_writer.writerow(
                [
                    sensor,
                    ts,
                    host_us,
                    jump.host_time,
                    delta,
                    threshold,
                    lost,
                    jump.cause,
                    "" if jump.since_prev_us is None else jump.since_prev_us,
                ]
            )
            self.recorded_jumps += 1

    @staticmethod
    def _feed_drift(tr: _Track, ts: int, host_us: int) -> int:
        """Track the clock offset; returns the raw per-sample drift for the CSV:
        (host elapsed) - (device elapsed) since the stream's first sample, so
        it includes that sample's BLE latency jitter."""
        if tr.anchor is None:
            tr.anchor = (ts, host_us)
        offset = host_us - ts
        tr.recent_offsets.append((ts, offset))
        while tr.recent_offsets and tr.recent_offsets[0][0] < ts - _DRIFT_SPAN_US:
            tr.recent_offsets.popleft()
        if tr.first_offset is None and ts - tr.anchor[0] >= _DRIFT_SPAN_US:
            tr.first_offset = min(o for _, o in tr.recent_offsets)
        return (host_us - tr.anchor[1]) - (ts - tr.anchor[0])

    @staticmethod
    def _lost_text(tr: _Track) -> str:
        pct = 100.0 * tr.lost / (tr.total + tr.lost) if tr.total + tr.lost else 0.0
        return f"lost {tr.lost} ({pct:.3f}%)"

    @staticmethod
    def _drift_text(tr: _Track) -> str:
        if tr.first_offset is None or not tr.recent_offsets or tr.anchor is None:
            return "drift —"
        elapsed_us = tr.recent_offsets[-1][0] - tr.anchor[0]
        drift_us = min(o for _, o in tr.recent_offsets) - tr.first_offset
        ppm = drift_us / elapsed_us * 1e6 if elapsed_us > 0 else 0.0
        return f"drift {drift_us / 1000:+.2f} ms / {elapsed_us / 1e6:.0f} s ({ppm:+.1f} ppm)"

    def _latest_ts(self) -> Optional[int]:
        ends = [tr.t[-1] for tr in self._tracks.values() if tr.t]
        return max(ends) if ends else None

    def _visible(self, sensor: str, latest: Optional[int]) -> Tuple[np.ndarray, np.ndarray]:
        tr = self._tracks[sensor]
        t = np.fromiter(tr.t, dtype=np.int64, count=len(tr.t))
        d = np.fromiter(tr.d, dtype=np.int64, count=len(tr.d))
        if latest is None or t.size == 0:
            return t[:0], d[:0]
        start = int(np.searchsorted(t, latest - self.window_s * 1_000_000))
        return t[start:], d[start:]

    def _redraw(self) -> None:
        latest = self._latest_ts()
        left_us = None if latest is None else latest - self.window_s * 1_000_000
        for sensor in SENSORS:
            tr = self._tracks[sensor]
            line, ax = self._lines[sensor], self._axes[sensor]
            t, d = self._visible(sensor, latest)
            if d.size == 0:
                line.set_data([], [])
                self._jump_marks[sensor].set_data([], [])
                self._threshold_lines[sensor].set_data([], [])
                continue
            xs, ys = _envelope(t / 1e6, d)
            line.set_data(xs, ys)

            jx = [x / 1e6 for x in tr.jump_t if x >= left_us]
            jy = list(tr.jump_d)[len(tr.jump_d) - len(jx):]
            self._jump_marks[sensor].set_data(jx, jy)

            threshold = self.thresholds[sensor]
            self._threshold_lines[sensor].set_data(
                [left_us / 1e6, latest / 1e6], [threshold, threshold]
            )
            lo, hi = float(d.min()), max(float(d.max()), threshold)
            pad = max(1.0, 0.1 * (hi - lo))
            ax.set_ylim(lo - pad, hi + pad)
        if latest is not None:
            self._axes[SENSORS[0]].set_xlim(left_us / 1e6, latest / 1e6)
        self.canvas.draw_idle()


def _envelope(xs: np.ndarray, ys: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Min/max per bin, two points per bin, when there are too many points to
    draw one per pixel; otherwise the raw series."""
    n = ys.size
    if n <= 2 * _PLOT_BINS:
        return xs, ys
    edges = np.linspace(0, n, _PLOT_BINS + 1, dtype=np.int64)
    starts = edges[:-1]
    mins = np.minimum.reduceat(ys, starts)
    maxs = np.maximum.reduceat(ys, starts)
    x = np.repeat(xs[starts], 2)
    y = np.empty(2 * _PLOT_BINS, dtype=ys.dtype)
    y[0::2] = mins
    y[1::2] = maxs
    return x, y
