"""Packet-loss half of the Sensor Test tab (panels/sensor_test.py builds the
tab and owns Start/Stop; this module owns the native loss figures, the ODR
combo, the alert badge and the loss-% chart).

The counter-loss detection itself is entirely native (see
``ComputationManager::GetPacketLossStats``/``ResetPacketLossStats``, backed
by ``PacketLossStats`` in ``core/Computation/CommonTypes.h``) and runs off
the raw byte stream regardless of whether anything is listening for it —
completely independent of the sensor's normal "ready" data path
(``set_on_*_ready``). Start (sensor_test.start) drives:

  1. Apply the chosen ODR.
  2. Enable test mode — one firmware command that both resets the counter
     AND starts the sensor (``set_*_test_mode(True)``); no ready-callback
     needed to make it stream. (The Sensor Test tab registers one anyway, to
     decode the timestamp the bench firmware puts on channel 1.)

Then ``tick()`` (called once per app refresh) polls the windowed loss %
for whichever sensors are running and updates the label + shared chart
cache — a plain poll, not a push callback, since the native counting
doesn't need one to keep working.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from mudra_sdk.models.enums import IMUODR, PPGODR

from ..state import DeviceState
from ..theme import BG_PANEL, ERR, FG_MUTED, FONT_SMALL, FONT_UI_BOLD, OK, WARN, px
from ..widgets import combo

SENSORS = ("EMG", "IMU_H", "IMU_F", "PPG_H", "PPG_F")

_SENSOR_LABELS = {
    "EMG": "EMG",
    "IMU_H": "IMU hand",
    "IMU_F": "IMU ring",
    "PPG_H": "PPG hand",
    "PPG_F": "PPG ring",
}

# EMG's rates differ per model (ProEMGODR vs UltimateEMGODR — different
# AFEs), so they come from the window's device; IMU and PPG share one enum.
def _odr_enum(device, sensor: str):
    if sensor == "EMG":
        return device.EMG_ODR_ENUM
    return IMUODR if sensor.startswith("IMU") else PPGODR


def _odr_default(device, sensor: str) -> int:
    if sensor == "EMG":
        values = [e.value_int for e in device.EMG_ODR_ENUM]
        # 800 on Pro; on Ultimate its lowest rate above that (1000).
        return min((v for v in values if v >= 800), default=values[0])
    return 100

# Escalating alert tiers for the current (last ~1s) loss %, checked highest
# first. Two colors (WARN/ERR) each cover two tiers, distinguished by font
# weight — no new theme colors needed.
_ALERT_TIERS = (
    (20.0, "≥ 20%", ERR, FONT_UI_BOLD),
    (15.0, "≥ 15%", ERR, FONT_SMALL),
    (10.0, "≥ 10%", WARN, FONT_UI_BOLD),
    (5.0, "≥ 5%", WARN, FONT_SMALL),
)
_ALERT_IDLE = ("—", FG_MUTED, FONT_SMALL)
_ALERT_OK = ("OK", OK, FONT_SMALL)


def _alert_for(pct: float):
    for threshold, text, color, font in _ALERT_TIERS:
        if pct >= threshold:
            return text, color, font
    return _ALERT_OK


def test_mode_setter(device, sensor: str):
    return {
        "EMG": device.set_emg_test_mode,
        "IMU_H": device.set_h_imu_test_mode,
        "IMU_F": device.set_f_imu_test_mode,
        "PPG_H": device.set_ppg_h_test_mode,
        "PPG_F": device.set_ppg_f_test_mode,
    }[sensor]


def odr_setter(device, sensor: str):
    return {
        "EMG": device.set_emg_odr,
        "IMU_H": device.set_h_imu_odr,
        "IMU_F": device.set_f_imu_odr,
        "PPG_H": device.set_ppg_h_odr,
        "PPG_F": device.set_ppg_f_odr,
    }[sensor]


def _sample_getter(device, sensor: str):
    return {
        "EMG": device.sample_emg_packet_loss,
        "IMU_H": device.sample_h_imu_packet_loss,
        "IMU_F": device.sample_f_imu_packet_loss,
        "PPG_H": device.sample_ppg_h_packet_loss,
        "PPG_F": device.sample_ppg_f_packet_loss,
    }[sensor]


def _stats_getter(device, sensor: str):
    return {
        "EMG": device.get_emg_packet_loss_stats,
        "IMU_H": device.get_h_imu_packet_loss_stats,
        "IMU_F": device.get_f_imu_packet_loss_stats,
        "PPG_H": device.get_ppg_h_packet_loss_stats,
        "PPG_F": device.get_ppg_f_packet_loss_stats,
    }[sensor]


def _rate_hz_getter(device, sensor: str):
    return {
        "EMG": device.get_emg_packet_loss_rate_hz,
        "IMU_H": device.get_h_imu_packet_loss_rate_hz,
        "IMU_F": device.get_f_imu_packet_loss_rate_hz,
        "PPG_H": device.get_ppg_h_packet_loss_rate_hz,
        "PPG_F": device.get_ppg_f_packet_loss_rate_hz,
    }[sensor]


def _window_resetter(device, sensor: str):
    return {
        "EMG": device.reset_emg_packet_loss_window,
        "IMU_H": device.reset_h_imu_packet_loss_window,
        "IMU_F": device.reset_f_imu_packet_loss_window,
        "PPG_H": device.reset_ppg_h_packet_loss_window,
        "PPG_F": device.reset_ppg_f_packet_loss_window,
    }[sensor]


def _format_stats(sensor: str, rate_hz: float, total: int, samples_lost: int, overall_pct: float, windowed_pct: float) -> str:
    return (
        f"{_SENSOR_LABELS[sensor]} — {rate_hz:.1f} Hz | samples: {total}, "
        f"lost: {samples_lost} ({overall_pct:.2f}% overall, "
        f"{windowed_pct:.2f}% last ~1s)"
    )


def tick(state: DeviceState) -> None:
    """Call once per app refresh tick. Polls the windowed loss % for every
    currently-running sensor test and updates its label, alert badge, and
    the shared chart caches — a plain poll, not a push callback, since the
    native counting doesn't need one to keep working."""
    device = state.connected_device()
    if device is None:
        return
    for sensor in SENSORS:
        if not state.packet_loss_active.get(sensor):
            continue
        windowed_pct = _sample_getter(device, sensor)()
        state.packet_loss_pct_by_sensor[sensor] = windowed_pct

        samples_seen, samples_lost = _stats_getter(device, sensor)()
        total = samples_seen + samples_lost
        overall_pct = (100.0 * samples_lost / total) if total else 0.0

        rate_hz = _rate_hz_getter(device, sensor)()
        label = state.packet_loss_labels.get(sensor)
        if label is not None:
            label.configure(
                text=_format_stats(sensor, rate_hz, total, samples_lost, overall_pct, windowed_pct)
            )

        alert_label = state.packet_loss_alert_labels.get(sensor)
        if alert_label is not None:
            text, color, font = _alert_for(windowed_pct)
            alert_label.configure(text=text, fg=color, font=font)


def _apply_odr(state: DeviceState, sensor: str) -> None:
    """Apply the ODR combo's value immediately on selection -- same
    apply-on-change pattern as every other ODR combo in the app, instead of
    only being read implicitly when Start is pressed. Harmless either way:
    Start re-reads and re-applies it regardless, and firmware's
    config-while-running guard rejects this with ERR_BUSY (surfaced via the
    command-error callback) if the test is currently active for this
    sensor -- same as pressing Start mid-test would."""
    combo_widget = state.packet_loss_odr_combos.get(sensor)
    if combo_widget is None:
        return
    odr = _odr_enum(state.device, sensor).from_value(int(combo_widget.get()))
    if odr is None:
        return
    state.run_device(f"{sensor}_ODR", lambda d: odr_setter(d, sensor)(odr))


def selected_odr(state: DeviceState, device, sensor: str):
    """The ODR enum member the sensor's combo shows (None if unparseable)."""
    combo_widget = state.packet_loss_odr_combos.get(sensor)
    odr_value = int(combo_widget.get()) if combo_widget is not None else _odr_default(device, sensor)
    return _odr_enum(device, sensor).from_value(odr_value)


def mark_started(state: DeviceState, sensor: str) -> None:
    """UI side of Start: polling on, chart line and labels reset."""
    if state.packet_loss_chart is not None:
        state.packet_loss_chart.clear(sensor)
    state.packet_loss_active[sensor] = True
    label = state.packet_loss_labels.get(sensor)
    if label is not None:
        label.configure(text=f"{_SENSOR_LABELS[sensor]} — running...")
    alert_label = state.packet_loss_alert_labels.get(sensor)
    if alert_label is not None:
        text, color, font = _ALERT_OK
        alert_label.configure(text=text, fg=color, font=font)


def mark_stopped(state: DeviceState, sensor: str) -> None:
    """UI side of Stop: polling off, the loss window reset, labels idle."""
    device = state.connected_device()
    state.packet_loss_active[sensor] = False
    if device is not None:
        _window_resetter(device, sensor)()
    state.packet_loss_pct_by_sensor[sensor] = 0.0
    if state.packet_loss_chart is not None:
        state.packet_loss_chart.clear(sensor)
    label = state.packet_loss_labels.get(sensor)
    if label is not None:
        label.configure(text=f"{_SENSOR_LABELS[sensor]} — not running")
    alert_label = state.packet_loss_alert_labels.get(sensor)
    if alert_label is not None:
        text, color, font = _ALERT_IDLE
        alert_label.configure(text=text, fg=color, font=font)


def build_odr_and_alert(header: tk.Widget, state: DeviceState, sensor: str) -> None:
    """The sensor's ODR combo and its loss-alert badge, packed left into
    ``header`` (its Sensor Test row)."""
    state.packet_loss_active.setdefault(sensor, False)
    ttk.Label(header, text="ODR", anchor="w").pack(side=tk.LEFT, padx=(px(4), px(2)))
    odr_combo = combo(
        header,
        [e.value_int for e in _odr_enum(state.device, sensor)],
        _odr_default(state.device, sensor),
        width=6,
    )
    odr_combo.pack(side=tk.LEFT, padx=(0, px(6)))
    odr_combo.bind("<<ComboboxSelected>>", lambda _evt, s=sensor: _apply_odr(state, s))
    state.packet_loss_odr_combos[sensor] = odr_combo

    alert_label = tk.Label(
        header,
        text=_ALERT_IDLE[0],
        width=6,
        bg=BG_PANEL,
        fg=_ALERT_IDLE[1],
        font=_ALERT_IDLE[2],
        anchor="center",
    )
    alert_label.pack(side=tk.LEFT, padx=(0, px(6)))
    state.packet_loss_alert_labels[sensor] = alert_label


def build_stats_label(parent: tk.Widget, state: DeviceState, sensor: str) -> None:
    """The sensor's native loss line (rate, samples, lost, overall / last ~1s %)."""
    label = tk.Label(
        parent,
        text=f"{_SENSOR_LABELS[sensor]} — not running",
        bg=BG_PANEL,
        fg=FG_MUTED,
        font=FONT_SMALL,
        anchor="w",
        justify=tk.LEFT,
        wraplength=px(420),
    )
    label.pack(fill=tk.X, padx=(px(18), 0))
    state.packet_loss_labels[sensor] = label


def build_loss_chart(parent: tk.Widget, state: DeviceState) -> None:
    from ..packet_loss_chart import PacketLossChart

    state.packet_loss_chart = PacketLossChart(parent, list(SENSORS))
