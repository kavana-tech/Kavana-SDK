"""Upload panel — open a cloud recording session, then send a recording.

Start calls MudraServer.start_upload. Upload Session sends this window's
device's JSON recording (MudraDevice.get_json_recording) with
MudraServer.upload_json_data. Upload Files opens a file picker and sends the
chosen files with MudraServer.upload_data; a selected device.json is their
input data, otherwise this window's device is. Sign-in is required: the
session belongs to the account signed in on the main window.
"""

from __future__ import annotations

import asyncio
import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import filedialog, ttk

from mudra_sdk import __version__
from mudra_sdk.cloud.mudra_server import MudraServer

from ..state import DeviceState
from ..theme import BG_PANEL, ERR, FG_MUTED, FONT_SMALL, OK, muted_label, px

_APP_NAME = "mudra_pro"


def _set_status(state: DeviceState, text: str, color: str = FG_MUTED) -> None:
    def _apply() -> None:
        if state.upload_status_label is not None:
            state.upload_status_label.configure(text=text, fg=color)
        if state.set_status is not None:
            state.set_status(text)

    if state.post_ui is not None:
        state.post_ui(_apply)
    else:
        _apply()


def _set_session_label(state: DeviceState, text: str) -> None:
    def _apply() -> None:
        if state.upload_session_label is not None:
            state.upload_session_label.configure(text=text)

    if state.post_ui is not None:
        state.post_ui(_apply)
    else:
        _apply()


def _set_progress(state: DeviceState, percent: float) -> None:
    if state.upload_progress is None or state.post_ui is None or percent < 0:
        return
    value = max(0.0, min(100.0, percent))
    state.post_ui(lambda: state.upload_progress.configure(value=value))


def _set_buttons(state: DeviceState, *, start: bool, upload: bool) -> None:
    def _apply() -> None:
        if state.upload_start_btn is not None:
            state.upload_start_btn.configure(state=tk.NORMAL if start else tk.DISABLED)
        for btn in (state.upload_btn, state.upload_files_btn):
            if btn is not None:
                btn.configure(state=tk.NORMAL if upload else tk.DISABLED)

    if state.post_ui is not None:
        state.post_ui(_apply)
    else:
        _apply()


def _description(state: DeviceState) -> str:
    text = (state.upload_desc_var.get() if state.upload_desc_var else "").strip()
    return text or "Mudra Pro recording"


def _session_metadata(description: str) -> tuple:
    app = {
        "name": _APP_NAME,
        "version": __version__,
        "platform": platform.system(),
    }
    general = {
        "description": description,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return app, general, {}


def _start_upload(state: DeviceState) -> None:
    if not state.app.signed_in:
        _set_status(state, "Sign in before starting an upload session", ERR)
        return
    if state.upload_busy:
        return

    description = _description(state)
    state.upload_busy = True
    _set_progress(state, 0)
    _set_buttons(state, start=False, upload=False)
    _set_status(state, "Starting cloud session...")

    async def _run() -> None:
        try:
            app, general, additional = _session_metadata(description)
            loop = asyncio.get_running_loop()

            def _start() -> str:
                return MudraServer().start_upload(app, general, additional)

            session_id = await loop.run_in_executor(None, _start)
            state.upload_session_id = session_id
            _set_session_label(state, f"Session {session_id}")
            _set_status(
                state,
                "Session started. Upload Session sends the device's PC recording; Upload Files sends files you pick.",
                OK,
            )
            _set_buttons(state, start=True, upload=True)
        except Exception as exc:  # noqa: BLE001
            state.upload_session_id = None
            _set_session_label(state, "Session —")
            _set_status(state, f"Start failed: {exc}", ERR)
            _set_buttons(state, start=True, upload=False)
        finally:
            state.upload_busy = False

    assert state.bridge is not None
    state.bridge.submit(_run())


def _pick_files(state: DeviceState) -> List[str]:
    selected = filedialog.askopenfilenames(
        parent=state.window,
        title="Select files to upload",
        filetypes=[
            ("Video", "*.mp4"),
            ("ROS bag", "*.bag"),
            ("JSON", "*.json"),
            ("All files", "*.*"),
        ],
    )
    return [str(path) for path in selected]


def _is_device_json_file_name(name: str) -> bool:
    file_name = Path(str(name).replace("\\", "/")).name
    return file_name.lower() == "device.json"


def _parse_device_json(contents: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    try:
        decoded = json.loads(contents)
    except json.JSONDecodeError:
        return None, "device.json is not valid JSON."
    if not isinstance(decoded, dict):
        return None, 'device.json must be a JSON object with only "name" and "info".'
    if set(decoded.keys()) != {"name", "info"}:
        return None, 'device.json must contain only "name" and "info".'
    return decoded, None


def _load_device_json_from_files(
    file_paths: List[str],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    device_path = next((path for path in file_paths if _is_device_json_file_name(path)), None)
    if device_path is None:
        return None, None
    try:
        contents = Path(device_path).read_text(encoding="utf-8")
    except OSError as exc:
        return None, f"Failed to read device.json: {exc}"
    return _parse_device_json(contents)


def _device_input_info(state: DeviceState) -> Dict[str, Any]:
    """Same name/info payload the Python SDK builds from a connected device."""
    device = state.connected_device()
    assert device is not None
    firmware = device.get_firmware_version_info()
    license_info = device.get_license_device_info()
    serial = license_info.serial if license_info and license_info.serial else "unknown"
    try:
        is_charging = device.get_is_charging()
    except AttributeError:
        # The SDK only sets this once the device first reports its charging
        # state, which can lag a fresh connect.
        is_charging = False
    return {
        "name": device.name or "unknown",
        "info": {
            "is_charging": is_charging,
            "fw_version": firmware.version_string if firmware else "0.0.0.0",
            "serial_number": serial,
        },
    }


def _resolve_input_info(
    state: DeviceState, device_json: Optional[Dict[str, Any]]
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if device_json is not None:
        return device_json, None
    if state.connected_device() is None:
        return None, "Connect a device, or include device.json."
    return _device_input_info(state), None


def _recording_json_error(json_recording: str) -> Optional[str]:
    if not json_recording or json_recording.strip() in ("", "null"):
        return "No recording JSON yet. Start and stop a PC recording first."
    try:
        decoded = json.loads(json_recording)
    except json.JSONDecodeError:
        return "Recording JSON is not valid."
    if not isinstance(decoded, dict) or not decoded:
        return "No recording JSON yet. Start and stop a PC recording first."
    return None


def _upload_device_recording(state: DeviceState, session_id: str) -> None:
    device = state.connected_device()
    if device is None:
        _set_status(state, "Device is not connected.", ERR)
        return

    json_recording = device.get_json_recording()
    error = _recording_json_error(json_recording)
    if error:
        _set_status(state, error, ERR)
        return

    input_info = _device_input_info(state)
    state.upload_busy = True
    _set_buttons(state, start=False, upload=False)
    _set_progress(state, 0)
    _set_status(state, "Uploading device recording JSON...")

    def on_progress(file_index: int, total_files: int, percent: float, status: str) -> None:
        _set_progress(state, percent)
        _set_status(state, status or f"Uploading file {file_index} of {total_files}")

    async def _run() -> None:
        try:
            loop = asyncio.get_running_loop()

            def _upload() -> None:
                MudraServer().upload_json_data(
                    session_id,
                    input_info,
                    json_recording,
                    on_progress=on_progress,
                )

            await loop.run_in_executor(None, _upload)
            _set_progress(state, 100)
            _set_status(
                state,
                f"Uploaded recording JSON, {len(json_recording)} bytes (session {session_id})",
                OK,
            )
            _set_buttons(state, start=True, upload=True)
        except Exception as exc:  # noqa: BLE001
            _set_status(state, f"Upload failed: {exc}", ERR)
            _set_buttons(state, start=True, upload=True)
        finally:
            state.upload_busy = False

    assert state.bridge is not None
    state.bridge.submit(_run())


def _ready_session_id(state: DeviceState) -> Optional[str]:
    """The open session's id, or None (with the reason shown) if an upload
    can't start now."""
    session_id = state.upload_session_id
    if not session_id:
        _set_status(state, "Press Start Server Session before uploading", ERR)
        return None
    if not state.app.signed_in:
        _set_status(state, "Sign in before uploading", ERR)
        return None
    if state.upload_busy:
        return None
    return session_id


def _do_upload(state: DeviceState) -> None:
    session_id = _ready_session_id(state)
    if session_id is not None:
        _upload_device_recording(state, session_id)


def _do_upload_files(state: DeviceState) -> None:
    session_id = _ready_session_id(state)
    if session_id is None:
        return

    file_paths = _pick_files(state)
    if not file_paths:
        return

    missing = [path for path in file_paths if not Path(path).is_file()]
    if missing:
        _set_status(state, f"File not found: {missing[0]}", ERR)
        return

    device_json, error = _load_device_json_from_files(file_paths)
    if error:
        _set_status(state, error, ERR)
        return

    upload_paths = [path for path in file_paths if not _is_device_json_file_name(path)]
    if not upload_paths:
        _set_status(state, "Select recording files in addition to device.json.", ERR)
        return

    input_info, input_error = _resolve_input_info(state, device_json)
    if input_error or input_info is None:
        _set_status(state, input_error or "Connect a device, or include device.json.", ERR)
        return
    state.upload_busy = True
    _set_buttons(state, start=False, upload=False)
    _set_progress(state, 0)
    _set_status(state, f"Uploading {len(upload_paths)} file(s)...")

    def on_progress(file_index: int, total_files: int, percent: float, status: str) -> None:
        _set_progress(state, percent)
        _set_status(state, status or f"Uploading file {file_index} of {total_files}")

    async def _run() -> None:
        try:
            loop = asyncio.get_running_loop()

            def _upload() -> None:
                MudraServer().upload_data(
                    session_id,
                    input_info,
                    upload_paths,
                    on_progress=on_progress,
                )

            await loop.run_in_executor(None, _upload)
            _set_progress(state, 100)
            names = ", ".join(Path(path).name for path in upload_paths)
            _set_status(state, f"Uploaded {names} (session {session_id})", OK)
            _set_buttons(state, start=True, upload=True)
        except Exception as exc:  # noqa: BLE001
            _set_status(state, f"Upload failed: {exc}", ERR)
            _set_buttons(state, start=True, upload=True)
        finally:
            state.upload_busy = False

    assert state.bridge is not None
    state.bridge.submit(_run())


def build_upload_ui(parent: tk.Widget, state: DeviceState) -> None:
    """Start a signed-in cloud session and upload a recording."""
    muted_label(
        parent,
        text=(
            "Start opens a cloud recording session. Upload Session sends this "
            "device's PC recording (JSON). Upload Files sends files you pick — "
            "include a device.json to use it as their input data instead of "
            "this device. Sign in first — the session is tied to the account "
            "signed in on the main window."
        ),
        wraplength=px(420),
        justify=tk.LEFT,
    ).pack(anchor="w")

    desc_row = tk.Frame(parent, bg=BG_PANEL)
    desc_row.pack(fill=tk.X, pady=(px(8), 0))
    ttk.Label(desc_row, text="Description", width=12, anchor="w").pack(side=tk.LEFT)
    state.upload_desc_var = tk.StringVar(value="Mudra Pro recording")
    ttk.Entry(desc_row, textvariable=state.upload_desc_var).pack(
        side=tk.LEFT, fill=tk.X, expand=True
    )

    btn_row = tk.Frame(parent, bg=BG_PANEL)
    btn_row.pack(fill=tk.X, pady=(px(8), 0))
    state.upload_start_btn = ttk.Button(
        btn_row,
        text="Start Server Session",
        style="Accent.TButton",
        command=lambda: _start_upload(state),
    )
    state.upload_start_btn.pack(side=tk.LEFT, padx=(0, px(4)))
    state.upload_btn = ttk.Button(
        btn_row,
        text="Upload Session",
        command=lambda: _do_upload(state),
        state=tk.DISABLED,
    )
    state.upload_btn.pack(side=tk.LEFT, padx=(0, px(4)))
    state.upload_files_btn = ttk.Button(
        btn_row,
        text="Upload Files…",
        command=lambda: _do_upload_files(state),
        state=tk.DISABLED,
    )
    state.upload_files_btn.pack(side=tk.LEFT)

    state.upload_progress = ttk.Progressbar(parent, mode="determinate", maximum=100)
    state.upload_progress.pack(fill=tk.X, pady=(px(10), px(4)))

    state.upload_session_label = tk.Label(
        parent,
        text="Session —",
        bg=BG_PANEL,
        fg=FG_MUTED,
        font=FONT_SMALL,
        anchor="w",
    )
    state.upload_session_label.pack(fill=tk.X)

    state.upload_status_label = tk.Label(
        parent,
        text="Idle",
        bg=BG_PANEL,
        fg=FG_MUTED,
        font=FONT_SMALL,
        anchor="w",
        wraplength=px(420),
        justify=tk.LEFT,
    )
    state.upload_status_label.pack(fill=tk.X, pady=(px(2), 0))
