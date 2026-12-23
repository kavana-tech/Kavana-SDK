"""Firmware update (DFU) panel — upload a signed image over the device's
USB-CDC SMP port (see mudra_sdk/service/dfu_service.py).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk

from ..state import DeviceState
from ..theme import ACCENT, BG_PANEL, ERR, FG_MUTED, FONT_SMALL, FONT_UI_BOLD, OK, muted_label

_STAGE_TEXT = {
    "connect": "Connecting to SMP port...",
    "check": "Checking the image fits this device...",
    "recovery": "Restarting the band into its USB recovery (it will show as disconnected — keep this window open)...",
    "upload": "Uploading image...",
    "mark": "Marking image for boot...",
    "reset": "Resetting device...",
    "done": "Update staged — device is rebooting",
}


def _pick_firmware(state: DeviceState) -> None:
    path = filedialog.askopenfilename(
        parent=state.window,
        title="Select firmware image (.bin)",
        filetypes=[("Firmware image", "*.bin"), ("All files", "*.*")],
    )
    if path:
        state.dfu_file_var.set(path)


def _set_status(state: DeviceState, text: str, color: str = FG_MUTED) -> None:
    if state.dfu_status_label is None or state.post_ui is None:
        return
    state.post_ui(lambda: state.dfu_status_label.configure(text=text, fg=color))


def _set_progress(state: DeviceState, offset: int, total: int) -> None:
    if state.dfu_progress is None or state.post_ui is None:
        return
    pct = (offset / total * 100.0) if total else 0.0
    state.post_ui(lambda: state.dfu_progress.configure(value=pct))


def _start_update(state: DeviceState) -> None:
    device = state.connected_device()
    path = (state.dfu_file_var.get() or "").strip()
    # A single-slot band whose update was interrupted waits in its loader's
    # recovery with no app to connect to; the image goes straight there.
    in_recovery = device is None and bool(state.mudra.recovery_ports())
    if device is None and not in_recovery:
        if state.set_status is not None:
            state.set_status("Connect a device before starting a firmware update")
        return

    if not path:
        _set_status(state, "Select a firmware .bin file first", ERR)
        return

    if state.dfu_busy:
        return
    state.dfu_busy = True
    _set_progress(state, 0, 1)
    _set_status(state, "Looking for the device's SMP port...")

    def on_stage(stage: str) -> None:
        _set_status(state, _STAGE_TEXT.get(stage, stage))

    def on_progress(offset: int, total: int) -> None:
        _set_progress(state, offset, total)

    async def _run() -> None:
        version = None
        try:
            if in_recovery:
                version = await state.mudra.start_recovery_dfu(
                    path, on_progress=on_progress, on_stage=on_stage
                )
            else:
                version = await device.start_dfu(path, on_progress=on_progress, on_stage=on_stage)
            _set_progress(state, 1, 1)
            _set_status(state, f"Staged firmware v{version} — device is rebooting", OK)
        except Exception as exc:  # noqa: BLE001
            _set_status(state, f"Firmware update failed: {exc}", ERR)
        finally:
            if state.post_ui is not None:
                state.post_ui(lambda: _finish(state, version))
            else:
                state.dfu_busy = False

    assert state.bridge is not None
    state.bridge.submit(_run())


_CLOSE_AFTER_MS = 4000


def _finish(state: DeviceState, version) -> None:
    """End of an update, on the Tk thread. If the band dropped off USB during
    it (single-slot: it restarted into its bootloader), this window now holds
    a stale device: on success, leave the result up for a moment and close
    it, so reconnecting opens a fresh window. On failure keep it -- the band
    waits in recovery, and Start Update here retries."""
    state.dfu_busy = False
    if not state.dfu_closing or version is None:
        return
    name = state.device.name or state.device.address
    if state.app.set_status is not None:
        state.app.set_status(
            f"Firmware v{version} installed on {name} — reconnect once it reappears"
        )
    root = state.app.root

    def _close() -> None:
        # Imported here: device_window imports this module.
        from ..device_window import close_device_window

        # Only if this is still the window for that address (not reopened).
        if state.app.device_windows.get(state.device.address) is state:
            close_device_window(state.app, state.device)

    if root is not None:
        root.after(_CLOSE_AFTER_MS, _close)


def build_dfu_ui(parent: tk.Widget, state: DeviceState) -> None:
    header = tk.Frame(parent, bg=BG_PANEL)
    header.pack(fill=tk.X, padx=8, pady=(8, 4))
    tk.Label(
        header,
        text="Firmware Update (DFU)",
        bg=BG_PANEL,
        fg=ACCENT,
        font=FONT_UI_BOLD,
        anchor="w",
    ).pack(side=tk.LEFT)

    muted_label(
        parent,
        text=(
            "Uploads a signed firmware image (app_flpr.signed.bin) via MCUmgr "
            "over USB (CDC) only. Two-slot firmware takes it on its SMP port; "
            "single-slot firmware is restarted into its USB recovery first and "
            "takes it there (an interrupted update leaves the band in recovery "
            "— start the update again here, or from its Recovery card in the "
            "main window's CDC scan, to resume)."
        ),
    ).pack(anchor="w", padx=8)

    file_row = tk.Frame(parent, bg=BG_PANEL)
    file_row.pack(fill=tk.X, padx=8, pady=(8, 0))
    ttk.Label(file_row, text="Firmware", width=9, anchor="w").pack(side=tk.LEFT)
    state.dfu_file_var = tk.StringVar(value="")
    ttk.Entry(file_row, textvariable=state.dfu_file_var).pack(
        side=tk.LEFT, fill=tk.X, expand=True
    )
    ttk.Button(file_row, text="Browse...", command=lambda: _pick_firmware(state)).pack(
        side=tk.LEFT, padx=(6, 0)
    )

    btn_row = tk.Frame(parent, bg=BG_PANEL)
    btn_row.pack(fill=tk.X, padx=8, pady=(8, 0))
    ttk.Button(
        btn_row,
        text="Start Update",
        style="Accent.TButton",
        command=lambda: _start_update(state),
    ).pack(side=tk.LEFT)

    state.dfu_progress = ttk.Progressbar(parent, mode="determinate", maximum=100)
    state.dfu_progress.pack(fill=tk.X, padx=8, pady=(10, 4))

    state.dfu_status_label = tk.Label(
        parent,
        text="Idle",
        bg=BG_PANEL,
        fg=FG_MUTED,
        font=FONT_SMALL,
        anchor="w",
    )
    state.dfu_status_label.pack(fill=tk.X, padx=8)
