"""Sensor Test tab — packet loss and sample timing, together.

Start runs a sensor in the firmware's packet-loss test mode: wire channel 0
becomes a sample counter, and on Mudra Pro / Mudra Ultimate firmware whose
test mode carries the sample timestamp, wire channel 1 becomes the sample's
own device timestamp. Two views
read that one stream:

- packet loss (panels/packet_loss.py): the native counter check, polled per
  refresh -- samples, lost, overall and last-~1s loss %, an alert badge and
  the loss-% chart;
- timing (timestamp_chart.TimestampCharts): ts[n+1] - ts[n] per sensor
  against the timestamp, decoded from the ordinary ready callback
  (testmode_ts.py); jumps (interval over the sensor's threshold, or any lost
  samples, each marked LOST vs timing) in a log and on the charts, all-time
  min/max, PC-vs-device clock drift, and CSV recording of every sample and,
  separately, every jump.

On stock firmware channel 1 is real data: the timing view rejects those
sections (their last value doesn't match the section's ts trailer) and only
the packet-loss view runs. Start takes over the sensor's ready callback, so
its Explorer chart stops until Explorer enables it again.
"""

from __future__ import annotations

import time
from tkinter import filedialog

import tkinter as tk
from tkinter import ttk

from mudra_sdk.logging_config import get_logger

from ..state import DeviceState
from . import packet_loss
from ..testmode_ts import TestModeDecoder
from ..theme import (
    ACCENT,
    BG_INPUT,
    BG_PANEL,
    CHART_BG,
    ERR,
    FG,
    FG_MUTED,
    FONT_DOT,
    FONT_MONO,
    FONT_SMALL,
    FONT_UI_BOLD,
    muted_label,
    px,
)
from ..timestamp_chart import (
    DEFAULT_JUMP_THRESHOLDS_US,
    DEFAULT_WINDOW_S,
    SENSORS,
    WINDOW_CHOICES_S,
    Jump,
    TimestampCharts,
    format_host_time,
    threshold_for_odr,
)
from ..widgets import ScrollColumn, fit_pane

# Jump log lines kept (two per jump).
_JUMP_LOG_LINES = 1000

logger = get_logger(__name__)

# sensor -> its ready-callback setter on MudraDevice
_READY_SETTERS = {
    "EMG": "set_on_emg_ready",
    "IMU_H": "set_on_imu_h_ready",
    "IMU_F": "set_on_imu_f_ready",
    "PPG_H": "set_on_ppg_h_ready",
    "PPG_F": "set_on_ppg_f_ready",
}
_IMU_AXES = 6
_PPG_CHANNELS = 2


def _set_status(state: DeviceState, text: str) -> None:
    if state.ts_status_label is not None:
        state.ts_status_label.config(text=text)
    if state.set_status is not None:
        state.set_status(text)


def _start_recording(state: DeviceState) -> None:
    charts = state.ts_charts
    if charts is None:
        return
    path = filedialog.asksaveasfilename(
        parent=state.window,
        title="Record timestamps to CSV",
        defaultextension=".csv",
        filetypes=[("CSV", "*.csv"), ("All files", "*.*")],
        initialfile=time.strftime("mudra_timestamps_%Y%m%d_%H%M%S.csv"),
    )
    if not path:
        return
    try:
        charts.start_recording(path)
    except OSError as exc:
        _set_status(state, f"Can't record to {path}: {exc}")
        return
    _set_status(state, f"Recording timestamps to {path}, jumps to {charts.jumps_path}")


def _stop_recording(state: DeviceState) -> None:
    charts = state.ts_charts
    if charts is None or not charts.is_recording:
        _set_status(state, "Not recording")
        return
    rows, jumps = charts.stop_recording()
    _set_status(
        state,
        f"Saved {rows} samples to {charts.recording_path} and "
        f"{jumps} jumps to {charts.jumps_path}",
    )


def _say(state: DeviceState, text: str) -> None:
    """Start/Stop progress, on the window's status bar."""
    if state.set_status is not None:
        state.set_status(text)


def _channels(device, sensor: str) -> int:
    if sensor == "EMG":
        return device.EMG_CHANNEL_COUNT
    return _IMU_AXES if sensor in ("IMU_H", "IMU_F") else _PPG_CHANNELS


def start(state: DeviceState, sensor: str) -> None:
    """Apply the ODR, start test mode, decode the stream (both views)."""
    device = state.connected_device()
    if device is None:
        _say(state, "Connect a device before starting a sensor test")
        return
    charts = state.ts_charts
    if charts is None or state.packet_loss_active.get(sensor):
        return
    odr = packet_loss.selected_odr(state, device, sensor)
    ready_name = _READY_SETTERS[sensor]
    decoder = TestModeDecoder(sensor, _channels(device, sensor), charts.enqueue)
    packet_loss.mark_started(state, sensor)
    # The default thresholds assume EMG 2000 / IMU 1600 / PPG 400 Hz; follow
    # the ODR actually chosen (the box stays editable afterwards).
    threshold_var = state.ts_threshold_vars.get(sensor)
    if odr is not None and threshold_var is not None:
        threshold_var.set(str(threshold_for_odr(sensor, odr.value_int)))
    _say(state, f"Starting {sensor} test...")

    async def _run() -> None:
        try:
            # Ahead of every command, so the restarted stream's first sample
            # is never differenced against the old stream's last.
            charts.mark_restart(sensor)
            # ODR first: the firmware rejects it (BUSY) once the sensor runs.
            if odr is not None:
                await packet_loss.odr_setter(device, sensor)(odr)
            # One command: resets the native counters, puts the counter on
            # channel 0 (and, on firmware that has it, the timestamp on
            # channel 1) AND starts the sensor.
            await packet_loss.test_mode_setter(device, sensor)(True)
            # Its normal-ON is a no-op on the already running sensor (the
            # firmware refcounts live users).
            await getattr(device, ready_name)(decoder)
            if state.post_ui is not None:
                state.post_ui(lambda: _say(state, f"{sensor} test running"))
        except Exception as exc:  # noqa: BLE001
            logger.error(f"{sensor} test start failed: {exc}")
            if state.post_ui is not None:
                state.post_ui(lambda e=exc: _say(state, f"{sensor} start failed: {e}"))

    assert state.bridge is not None
    state.bridge.ensure_running()
    state.bridge.submit(_run())


def stop(state: DeviceState, sensor: str) -> None:
    device = state.connected_device()
    packet_loss.mark_stopped(state, sensor)
    charts = state.ts_charts
    if device is None:
        return
    ready_name = _READY_SETTERS[sensor]
    _say(state, f"Stopping {sensor} test...")

    async def _run() -> None:
        try:
            if charts is not None:
                charts.mark_restart(sensor)
            # One command: stops the sensor AND clears test mode.
            await packet_loss.test_mode_setter(device, sensor)(False)
            await getattr(device, ready_name)(None)
            if state.post_ui is not None:
                state.post_ui(lambda: _say(state, f"{sensor} test stopped"))
        except Exception as exc:  # noqa: BLE001
            logger.error(f"{sensor} test stop failed: {exc}")
            if state.post_ui is not None:
                state.post_ui(lambda e=exc: _say(state, f"{sensor} stop failed: {e}"))

    assert state.bridge is not None
    state.bridge.ensure_running()
    state.bridge.submit(_run())


def _build_sensor_rows(parent: tk.Widget, state: DeviceState) -> None:
    """Per sensor: status dot (device-reported, green on / red off), name,
    ODR, loss-alert badge, Start/Stop; under it the native loss line."""
    for sensor in SENSORS:
        header = tk.Frame(parent, bg=BG_PANEL)
        header.pack(fill=tk.X, pady=(px(5), 0))
        dot = tk.Label(header, text="●", font=FONT_DOT, bg=BG_PANEL, fg=FG_MUTED)
        dot.pack(side=tk.LEFT, padx=(0, px(4)))
        state.ts_sensor_dots[sensor] = dot
        ttk.Label(header, text=sensor, width=6).pack(side=tk.LEFT)
        packet_loss.build_odr_and_alert(header, state, sensor)
        ttk.Button(
            header, text="Stop", width=6, style="Small.TButton", command=lambda s=sensor: stop(state, s)
        ).pack(side=tk.RIGHT)
        ttk.Button(
            header, text="Start", width=6, style="Small.TButton", command=lambda s=sensor: start(state, s)
        ).pack(side=tk.RIGHT, padx=(px(4), px(2)))
        packet_loss.build_stats_label(parent, state, sensor)


def _log_jumps(state: DeviceState, jumps: list[Jump]) -> None:
    """Newest first in the log; the latest one also in the "Last jump" line."""
    log = state.ts_jump_log
    if log is None or not jumps:
        return
    text = "".join(
        f"{format_host_time(j.host_us)[11:]}  {j.sensor:5} Δ {j.delta_us} µs"
        + (f"  LOST {j.lost}" if j.lost else "  timing")
        + "\n"
        f"    dev {j.ts_us / 1e6:.6f} s  > {j.threshold_us}"
        + ("" if j.since_prev_us is None else f"  +{j.since_prev_us / 1e6:.3f} s")
        + "\n"
        for j in reversed(jumps)
    )
    log.configure(state=tk.NORMAL)
    log.insert("1.0", text)
    log.delete(f"{_JUMP_LOG_LINES + 1}.0", tk.END)
    log.configure(state=tk.DISABLED)
    last = jumps[-1]
    if state.ts_last_jump_label is not None:
        state.ts_last_jump_label.config(
            text=(
                f"Last jump: {last.sensor} Δ {last.delta_us} µs at {format_host_time(last.host_us)} "
                f"(device {last.ts_us / 1e6:.3f} s)"
            ),
            fg=ERR,
        )


def _clear(state: DeviceState) -> None:
    if state.ts_charts is not None:
        state.ts_charts.clear()
    if state.ts_jump_log is not None:
        state.ts_jump_log.configure(state=tk.NORMAL)
        state.ts_jump_log.delete("1.0", tk.END)
        state.ts_jump_log.configure(state=tk.DISABLED)
    if state.ts_last_jump_label is not None:
        state.ts_last_jump_label.config(text="Last jump: —", fg=FG_MUTED)


def _build_threshold_rows(parent: tk.Widget, state: DeviceState) -> None:
    """One "jump if Δ > N µs" box per sensor; applies as soon as it's a
    positive whole number."""
    grid = tk.Frame(parent, bg=BG_PANEL)
    grid.pack(fill=tk.X, pady=(px(6), 0))
    for row, sensor in enumerate(SENSORS):
        ttk.Label(grid, text=f"{sensor}  Δ >").grid(row=row, column=0, sticky="w", pady=(px(2), 0))
        var = tk.StringVar(value=str(DEFAULT_JUMP_THRESHOLDS_US[sensor]))
        ttk.Spinbox(grid, from_=1, to=10_000_000, increment=50, width=8, textvariable=var).grid(
            row=row, column=1, sticky="w", padx=(px(6), px(4)), pady=(px(2), 0)
        )
        ttk.Label(grid, text="µs").grid(row=row, column=2, sticky="w", pady=(px(2), 0))

        def _on_change(*_args, s=sensor, v=var) -> None:
            try:
                value = int(v.get())
            except ValueError:
                return
            if value > 0 and state.ts_charts is not None:
                state.ts_charts.set_threshold_us(s, value)

        var.trace_add("write", _on_change)
        state.ts_threshold_vars[sensor] = var


def tick(state: DeviceState) -> None:
    """Per-window refresh hook (device_window._schedule_chart_refresh)."""
    charts = state.ts_charts
    if charts is None:
        return
    redrew = charts.drain_and_redraw()
    # Jumps are logged even while the tab is hidden (no redraw then).
    _log_jumps(state, charts.take_new_jumps())
    if not redrew:
        return
    for sensor, line in charts.stats().items():
        label = state.ts_stats_labels.get(sensor)
        if label is not None:
            label.config(text=line)
    if charts.is_recording and state.ts_status_label is not None:
        state.ts_status_label.config(
            text=(
                f"Recording: {charts.recorded_rows} samples → {charts.recording_path}\n"
                f"{charts.recorded_jumps} jumps → {charts.jumps_path}"
            )
        )


def build_sensor_test_ui(parent: tk.Widget, state: DeviceState) -> None:
    paned = ttk.PanedWindow(parent, orient=tk.HORIZONTAL)
    paned.pack(fill=tk.BOTH, expand=True)

    left = ScrollColumn(paned, padx=px(8), pady=px(4))
    paned.add(left.outer, weight=0)
    controls = left.inner

    tk.Label(
        controls, text="Sensor Test", bg=BG_PANEL, fg=ACCENT, font=FONT_UI_BOLD, anchor="w"
    ).pack(fill=tk.X, pady=(px(10), px(4)))
    muted_label(
        controls,
        text=(
            "Start runs the sensor in packet-loss test mode: ch1 becomes a sample "
            "counter — a gap means samples were lost in transit. On Mudra Pro / "
            "Ultimate firmware whose test mode carries the timestamp, ch2 is the "
            "sample's device timestamp (µs) and the charts plot ts[n+1] − ts[n] "
            "against it: red "
            "circles are jumps, the dashed line the jump threshold. The badge "
            "flags the last ~1 s loss: OK under 5%, then 5/10/15/20%."
        ),
        wraplength=px(420),
        justify=tk.LEFT,
    ).pack(anchor="w")

    tk.Label(
        controls, text="Sensors", bg=BG_PANEL, fg=ACCENT, font=FONT_UI_BOLD, anchor="w"
    ).pack(fill=tk.X, pady=(px(14), px(4)))
    _build_sensor_rows(controls, state)

    row = tk.Frame(controls, bg=BG_PANEL)
    row.pack(fill=tk.X, pady=(px(12), 0))
    ttk.Label(row, text="Window (s)").pack(side=tk.LEFT, padx=(0, px(6)))
    window_var = tk.StringVar(value=str(DEFAULT_WINDOW_S))
    window_combo = ttk.Combobox(
        row,
        textvariable=window_var,
        values=[str(s) for s in WINDOW_CHOICES_S],
        width=5,
        state="readonly",
    )
    window_combo.pack(side=tk.LEFT)

    def _on_window(_event=None) -> None:
        if state.ts_charts is not None:
            state.ts_charts.set_window(int(window_var.get()))

    window_combo.bind("<<ComboboxSelected>>", _on_window)
    ttk.Button(row, text="Clear", width=7, command=lambda: _clear(state)).pack(
        side=tk.LEFT, padx=(px(8), 0)
    )

    tk.Label(
        controls, text="Jumps", bg=BG_PANEL, fg=ACCENT, font=FONT_UI_BOLD, anchor="w"
    ).pack(fill=tk.X, pady=(px(14), px(4)))
    muted_label(
        controls,
        text=(
            "A jump is an interval longer than the sensor's threshold (µs), or any "
            "lost samples. LOST = the counter skipped (packet loss); timing = "
            "nothing lost, the interval itself was long. Start sets each threshold "
            "from the chosen ODR (1.2× the period for EMG, 1.28× IMU, 1.12× PPG — "
            "600 / 800 / 2800 µs at 2000 / 1600 / 400 Hz); edit it after Start to "
            "override. Switching a sensor off and on is never a jump."
        ),
        wraplength=px(420),
        justify=tk.LEFT,
    ).pack(anchor="w")
    _build_threshold_rows(controls, state)

    state.ts_last_jump_label = tk.Label(
        controls,
        text="Last jump: —",
        font=FONT_SMALL,
        bg=BG_PANEL,
        fg=FG_MUTED,
        anchor="w",
        wraplength=px(420),
        justify=tk.LEFT,
    )
    state.ts_last_jump_label.pack(fill=tk.X, pady=(px(6), px(4)))
    state.ts_jump_log = tk.Text(
        controls,
        height=12,
        width=44,
        font=FONT_SMALL,
        bg=BG_INPUT,
        fg=FG,
        relief=tk.FLAT,
        wrap=tk.NONE,
        state=tk.DISABLED,
    )
    state.ts_jump_log.pack(fill=tk.X)

    tk.Label(
        controls, text="Recording (CSV)", bg=BG_PANEL, fg=ACCENT, font=FONT_UI_BOLD, anchor="w"
    ).pack(fill=tk.X, pady=(px(14), px(4)))
    muted_label(
        controls,
        text=(
            "Samples: sensor, timestamp_us, delta_us, host_time_us, host_delta_us, "
            "drift_us, counter, lost_before — host time is when the PC received the sample's notification "
            "(epoch µs), drift_us is PC elapsed − device elapsed since the stream "
            "started (includes BLE latency jitter). Jumps go to <name>_jumps.csv: "
            "sensor, timestamp_us, host_time_us, host_time, jump_delta_us, "
            "threshold_us, lost_samples, cause, since_prev_jump_us."
        ),
        wraplength=px(420),
        justify=tk.LEFT,
    ).pack(anchor="w")
    btn_row = tk.Frame(controls, bg=BG_PANEL)
    btn_row.pack(fill=tk.X, pady=(px(6), 0))
    ttk.Button(
        btn_row, text="Start Recording...", width=16, command=lambda: _start_recording(state)
    ).pack(side=tk.LEFT, padx=(0, px(4)))
    ttk.Button(
        btn_row, text="Stop Recording", width=14, command=lambda: _stop_recording(state)
    ).pack(side=tk.LEFT)

    state.ts_status_label = tk.Label(
        controls,
        text="—",
        font=FONT_SMALL,
        bg=BG_PANEL,
        fg=FG_MUTED,
        anchor="w",
        wraplength=px(420),
        justify=tk.LEFT,
    )
    state.ts_status_label.pack(fill=tk.X, pady=(px(6), 0))

    tk.Label(
        controls, text="Statistics", bg=BG_PANEL, fg=ACCENT, font=FONT_UI_BOLD, anchor="w"
    ).pack(fill=tk.X, pady=(px(14), px(4)))
    for sensor in SENSORS:
        label = tk.Label(
            controls,
            text=f"{sensor:6} —\n\n\n",
            font=FONT_MONO,
            bg=BG_PANEL,
            fg=FG_MUTED,
            anchor="w",
            justify=tk.LEFT,
        )
        label.pack(fill=tk.X, pady=(0, px(4)))
        state.ts_stats_labels[sensor] = label

    # Timing charts above, loss % below, split by a draggable sash. Plain
    # frames: each canvas fills its pane and FigureCanvasTkAgg resizes its
    # figure with it.
    charts = ttk.PanedWindow(paned, orient=tk.VERTICAL)
    paned.add(charts, weight=1)
    timing_frame = tk.Frame(charts, bg=CHART_BG)
    loss_frame = tk.Frame(charts, bg=CHART_BG)
    charts.add(timing_frame, weight=3)
    charts.add(loss_frame, weight=1)
    state.ts_charts = TimestampCharts(timing_frame)
    packet_loss.build_loss_chart(loss_frame, state)

    fit_pane(paned, left.natural_width)
