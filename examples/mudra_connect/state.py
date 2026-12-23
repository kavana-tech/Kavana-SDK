"""UI / device state for the connect app (no module-level globals).

Two layers, matching the two kinds of window:

- :class:`AppState` — the one main window: scan buttons, sign-in bar and the
  device list, plus the open device windows keyed by address.
- :class:`DeviceState` — one per connected device, owning that device's
  window (a ``tk.Toplevel``) and every widget/variable the per-device tabs
  (Explorer, Recording, Sensor Test, Ping, Advanced, Firmware Update) use.
  Every panel builder takes a ``DeviceState`` and only ever talks to its own
  device.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Dict, List, Optional

import tkinter as tk
from tkinter import ttk

from mudra_sdk import Mudra, MudraDevice
from mudra_sdk.logging_config import get_logger

logger = get_logger(__name__)

if TYPE_CHECKING:
    from .async_bridge import AsyncBridge
    from .charts import SensorCharts
    from .packet_loss_chart import PacketLossChart
    from .ping_chart import PingChart
    from .timestamp_chart import TimestampCharts


@dataclass
class AppState:
    mudra: Mudra = field(default_factory=Mudra)
    bridge: Optional["AsyncBridge"] = None
    root: Optional[tk.Tk] = None

    devices_list: List[MudraDevice] = field(default_factory=list)
    device_rows: Dict[str, dict] = field(default_factory=dict)
    devices_container: Optional[tk.Frame] = None

    # One window per connected device, keyed by device address (devices.py's
    # open_device_window / close_device_window).
    device_windows: Dict[str, "DeviceState"] = field(default_factory=dict)

    # BLE/CDC scan toggle buttons (toolbar) — each independently starts/stops
    # scanning on its own transport via Mudra.scan_ble()/scan_cdc().
    ble_scanning: bool = False
    cdc_scanning: bool = False
    wifi_scanning: bool = False
    ble_scan_btn: Optional[ttk.Button] = None
    cdc_scan_btn: Optional[ttk.Button] = None
    wifi_scan_btn: Optional[ttk.Button] = None
    # "Add by IP" for a Wi-Fi band whose beacon can't be heard.
    wifi_ip_var: Optional[tk.StringVar] = None

    # Bands waiting in the single-slot loader's USB recovery, one card each in
    # the device list while the CDC scan runs (recovery.py), keyed by port.
    recovery_rows: Dict[str, dict] = field(default_factory=dict)
    recovery_watching: bool = False
    recovery_busy: bool = False

    # Status label (main window's bottom bar)
    status_label: Optional[tk.Label] = None

    # Account sign-in bar (panels/auth.py)
    auth_email_var: Optional[tk.StringVar] = None
    auth_password_var: Optional[tk.StringVar] = None
    auth_status_label: Optional[tk.Label] = None
    # True between a successful Login and Logout in this app session. The cloud
    # client's stored token can outlive both (it's on disk), so gate account
    # actions on this, not on MudraServer().get_access_token().
    signed_in: bool = False

    # Optional hooks set by App after UI build
    set_status: Optional[Callable[[str], None]] = None
    post_ui: Optional[Callable[[Callable], None]] = None


@dataclass
class DeviceState:
    """State for one connected device's window."""

    app: AppState
    device: MudraDevice
    window: Optional[tk.Toplevel] = None

    charts: Optional["SensorCharts"] = None
    ping_chart: Optional["PingChart"] = None
    ping_status_label: Optional[tk.Label] = None
    # Ping timer/timing state lives here (app layer) — the SDK only sends/notifies.
    ping_task: Optional[asyncio.Task] = None
    ping_sent_at_iso: Optional[str] = None
    ping_interval_s: float = 0.1
    ping_interval_var: Optional[tk.StringVar] = None

    # Sensor Test tab, packet-loss half: sensor name -> status label / running
    # flag (set by sensor_test.start/stop) / ODR combo.
    # The actual counting is native (ComputationManager::GetPacketLossStats)
    # and runs independent of any ready-callback; MudraDevice's
    # PacketLossWindow turns a poll of it into a windowed percentage.
    # panels/packet_loss.py's tick() polls active sensors each app refresh
    # and writes the result here for the chart to read.
    packet_loss_labels: Dict[str, tk.Label] = field(default_factory=dict)
    packet_loss_active: Dict[str, bool] = field(default_factory=dict)
    packet_loss_odr_combos: Dict[str, ttk.Combobox] = field(default_factory=dict)
    packet_loss_chart: Optional["PacketLossChart"] = None
    packet_loss_pct_by_sensor: Dict[str, float] = field(default_factory=dict)
    # Threshold-alert badge next to each sensor's ODR combo.
    packet_loss_alert_labels: Dict[str, tk.Label] = field(default_factory=dict)

    # Sensors tab indicators: sensor -> {dot, text}
    sensor_status_ui: Dict[str, dict] = field(default_factory=dict)
    # Config status summary labels (Explorer + Ping may each register one)
    config_status_labels: Dict[str, List[tk.Label]] = field(default_factory=dict)

    # EMG ODR comboboxes — config.py's build_sensor_config_ui() is called
    # from TWO places (sensors.py's Explorer tab and panels/ping.py's Ping
    # tab), each building its own
    # independent widget instance; same pattern as config_status_labels
    # above. Their valid-values list is per-device-model (ProEMGODR vs
    # UltimateEMGODR — different AFEs, different discrete rates), so every
    # combo in this list is re-populated in
    # status_ui.register_status_callbacks() on every connect rather than
    # being a fixed module-level list.
    emg_odr_combos: List[ttk.Combobox] = field(default_factory=list)

    # PPG ODR comboboxes — one per PPG tab (PPG_H, PPG_F) per config-panel
    # instance. ODR is chip-wide (one AFE serves both sensors), so every PPG
    # status push re-syncs all of them to the device's actual rate; otherwise
    # a change made on one tab (or a DEC/PRPCT change, which moves ODR) leaves
    # the other tabs showing a stale value.
    ppg_odr_combos: List[ttk.Combobox] = field(default_factory=list)

    # Per-sensor "Split into separate charts" checkboxes (sensors.py) — sensor
    # name (EMG/IMU_H/IMU_F) -> its BooleanVar. Kept here mainly so the
    # BooleanVar isn't garbage-collected out from under its Checkbutton;
    # charts.SensorCharts itself is the actual source of truth for split
    # state (SensorCharts._split).
    chart_split_vars: Dict[str, tk.BooleanVar] = field(default_factory=dict)

    # Firmware update (DFU) panel widgets / state (panels/dfu.py)
    dfu_file_var: Optional[tk.StringVar] = None
    dfu_status_label: Optional[tk.Label] = None
    dfu_progress: Optional[ttk.Progressbar] = None
    dfu_busy: bool = False
    # The device dropped off USB while its update ran (a single-slot band
    # restarts into its bootloader by design). The window stays open so the
    # update's progress stays visible; panels/dfu.py closes it on success.
    dfu_closing: bool = False

    # Recording widgets / vars (SD card — panels/recording.py)
    record_status_label: Optional[tk.Label] = None
    record_vars: Dict[str, tk.BooleanVar] = field(default_factory=dict)
    record_file_var: Optional[tk.StringVar] = None
    record_duration_var: Optional[tk.StringVar] = None
    record_send_utc_var: Optional[tk.BooleanVar] = None
    record_desc_var: Optional[tk.StringVar] = None

    # PC-side JSON recording widgets / vars (panels/pc_recording.py)
    pc_record_status_label: Optional[tk.Label] = None
    pc_record_vars: Dict[str, tk.BooleanVar] = field(default_factory=dict)

    # Sensor Test tab, timing half (panels/sensor_test.py) — the bench firmware's
    # per-sample timestamps: chart + CSV recorder, its status line, one
    # stats label per sensor, and each Start/Stop row's status dot (kept in
    # step with sensor_status_ui by status_ui.update_sensor_indicator).
    ts_charts: Optional["TimestampCharts"] = None
    ts_status_label: Optional[tk.Label] = None
    ts_stats_labels: Dict[str, tk.Label] = field(default_factory=dict)
    ts_sensor_dots: Dict[str, tk.Label] = field(default_factory=dict)
    ts_jump_log: Optional[tk.Text] = None
    # Per-sensor jump-threshold boxes; kept so the StringVars aren't GC'd.
    ts_threshold_vars: Dict[str, tk.StringVar] = field(default_factory=dict)
    ts_last_jump_label: Optional[tk.Label] = None

    # Raw-command entry (panels/command.py)
    command_entry: Optional[ttk.Entry] = None

    # Cloud upload (panels/upload.py). Start opens a recording session
    # (MudraServer.start_upload). Upload Session sends this device's JSON
    # recording; Upload Files sends files picked from disk.
    upload_status_label: Optional[tk.Label] = None
    upload_session_label: Optional[tk.Label] = None
    upload_progress: Optional[ttk.Progressbar] = None
    upload_start_btn: Optional[ttk.Button] = None
    upload_btn: Optional[ttk.Button] = None
    upload_files_btn: Optional[ttk.Button] = None
    upload_desc_var: Optional[tk.StringVar] = None
    upload_session_id: Optional[str] = None
    upload_busy: bool = False

    # Status / rate labels (bottom bar of this device's window)
    status_label: Optional[tk.Label] = None
    rate_label: Optional[tk.Label] = None

    # Device license tier indicator (updated via set_on_license_device_info_received)
    license_tier_dot: Optional[tk.Label] = None
    license_tier_label: Optional[tk.Label] = None

    # Device firmware version indicator (updated via
    # set_on_firmware_version_received — BT_SYS_VERSION, 0x00 0x01)
    firmware_version_dot: Optional[tk.Label] = None
    firmware_version_label: Optional[tk.Label] = None

    # Battery / charging indicator (updated via set_on_battery_level_changed
    # and set_on_charging_state_changed — see status_ui.py). The two
    # callbacks fire independently, so the last-known values are cached here
    # and merged into a single indicator on every update.
    battery_dot: Optional[tk.Label] = None
    battery_label: Optional[tk.Label] = None
    battery_level: Optional[int] = None
    battery_is_charging: Optional[bool] = None

    # Set by devices.open_device_window after the UI is built
    set_status: Optional[Callable[[str], None]] = None
    post_ui: Optional[Callable[[Callable], None]] = None

    @property
    def mudra(self) -> Mudra:
        return self.app.mudra

    @property
    def bridge(self) -> Optional["AsyncBridge"]:
        return self.app.bridge

    def connected_device(self) -> Optional[MudraDevice]:
        info = self.app.device_rows.get(self.device.address)
        if info is not None and info["state"] != "connected":
            return None
        return self.device

    def run_reconfigure(self, label: str, sensors, coro_fn: Callable) -> None:
        """run_device for a sensor setting: `sensors` that are streaming are
        stopped around it, since the device refuses configuration while a
        sensor runs (sensors.reconfigure)."""
        # Imported here: sensors imports this module.
        from .sensors import reconfigure

        self.run_device(label, lambda d: reconfigure(self, d, sensors, coro_fn))

    def run_device(self, label: str, coro_fn: Callable) -> None:
        device = self.connected_device()
        if device is None:
            if self.set_status is not None:
                self.set_status("Connect a device before sending a command")
            return
        assert self.bridge is not None
        self.bridge.ensure_running()
        if self.set_status is not None:
            self.set_status(f"Sending {label}...")
        logger.info(f"Sending {label} to {device.name or device.address}")

        async def _run() -> None:
            try:
                await coro_fn(device)
                if self.post_ui is not None and self.set_status is not None:
                    self.post_ui(lambda: self.set_status(f"Sent {label}"))
            except Exception as exc:  # noqa: BLE001
                if self.post_ui is not None and self.set_status is not None:
                    # Bind exc now: Python deletes it when the except block
                    # ends, before post_ui runs the lambda on the Tk thread.
                    self.post_ui(lambda e=exc: self.set_status(f"{label} failed: {e}"))
                logger.error(f"{label} failed: {exc}")

        self.bridge.submit(_run())
