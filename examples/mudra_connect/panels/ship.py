"""Shipping-mode box (Mudra Ultimate, USB or BLE): arm and cancel factory
shipping mode.

Drives MudraUltimate.arm_ship_mode() / cancel_ship_mode(). The SDK only sends
the command; a refusal comes back through the device's command-error callback
and shows in the window's status bar (e.g. "SYSTEM error: ERR_STATE").
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from mudra_sdk.models.mudra_ultimate import MudraUltimate

from ..state import DeviceState
from ..theme import BG_PANEL, muted_label, px

_ARM_PROMPT = (
    "Put this band into shipping mode?\n\n"
    "Battery charging stops now, and the band powers down when the USB cable "
    "is unplugged. Over BLE, a band running on its battery powers down at once.\n\n"
    "Wake it with its button or by plugging in a charger."
)


def build_ship_ui(parent: tk.Widget, state: DeviceState) -> None:
    """Add the box to `parent` for a Mudra Ultimate on USB or BLE; else nothing."""
    device = state.device
    if not isinstance(device, MudraUltimate) or device.transport not in ("cdc", "ble"):
        return

    box = ttk.LabelFrame(parent, text="Shipping mode")
    box.pack(fill=tk.X, pady=(px(12), 0))
    muted_label(
        box,
        text="Arm: charging stops; the band powers down at the next USB unplug. "
        "Cancel: disarm and allow charging again.",
        wraplength=px(520),
        justify=tk.LEFT,
    ).pack(anchor="w", padx=px(6), pady=(px(4), 0))

    row = tk.Frame(box, bg=BG_PANEL)
    row.pack(fill=tk.X, padx=px(6), pady=px(6))
    ttk.Button(row, text="Arm Shipping Mode", command=lambda: _arm(state, device)).pack(
        side=tk.LEFT, padx=(0, px(6))
    )
    ttk.Button(row, text="Cancel Shipping Mode", command=lambda: _cancel(state, device)).pack(
        side=tk.LEFT
    )


def _arm(state: DeviceState, device: MudraUltimate) -> None:
    if not messagebox.askokcancel("Shipping mode", _ARM_PROMPT, parent=state.window):
        return
    _send(state, "Arm shipping mode", device.arm_ship_mode)


def _cancel(state: DeviceState, device: MudraUltimate) -> None:
    _send(state, "Cancel shipping mode", device.cancel_ship_mode)


def _send(state: DeviceState, label: str, coro_fn) -> None:
    if state.connected_device() is None:
        if state.set_status is not None:
            state.set_status("Connect a device before sending a command")
        return
    if state.set_status is not None:
        state.set_status(f"{label}: sent")

    def _on_error(message: str) -> None:
        if state.post_ui is not None and state.set_status is not None:
            state.post_ui(lambda: state.set_status(message))

    assert state.bridge is not None
    state.bridge.run(label, coro_fn, on_error=_on_error)
