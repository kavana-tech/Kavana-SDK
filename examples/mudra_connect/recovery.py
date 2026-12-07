"""Bands waiting in the single-slot loader's USB recovery (main window).

A single-slot Mudra Ultimate whose firmware update was interrupted has no
running firmware: it shows up as "Mudra Ultimate Recovery" (USB 1915:8523),
which a CDC scan doesn't list and which can't be connected to. While a CDC
scan runs, this module watches for such ports and gives each one a card in the
device list with an "Update Firmware..." button that uploads straight to the
loader (Mudra.start_recovery_dfu)."""

from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, ttk

from mudra_sdk.models.mudra import Mudra

from .state import AppState
from .theme import BG_PANEL, BORDER, FG, FG_MUTED, FONT_DOT, FONT_SMALL, FONT_UI_BOLD, WARN, px

_POLL_MS = 1500


def start_recovery_watch(state: AppState) -> None:
    """Refresh the recovery cards now and every _POLL_MS while the CDC scan
    runs. Listing ports is a local OS query: no port is opened."""
    if state.recovery_watching:
        return
    state.recovery_watching = True

    def _tick() -> None:
        if state.root is None or not state.root.winfo_exists():
            return
        _refresh(state)
        if state.cdc_scanning:
            state.root.after(_POLL_MS, _tick)
        else:
            state.recovery_watching = False

    _tick()


def _refresh(state: AppState) -> None:
    ports = set(Mudra.recovery_ports())
    for port in ports - set(state.recovery_rows):
        _add_card(state, port)
    for port in set(state.recovery_rows) - ports:
        # Keep the card of an update in progress: the port drops when the
        # band boots its new firmware, and the result is shown there.
        if not state.recovery_busy:
            state.recovery_rows.pop(port)["row"].destroy()


def _add_card(state: AppState, port: str) -> None:
    container = state.devices_container
    if container is None:
        return
    row = tk.Frame(container, bg=BG_PANEL, highlightthickness=1, highlightbackground=BORDER,
                   padx=px(6), pady=px(5))
    row.pack(fill=tk.X, pady=(0, px(4)))
    row.columnconfigure(1, weight=1)

    tk.Label(row, text="●", font=FONT_DOT, bg=BG_PANEL, fg=WARN).grid(
        row=0, column=0, sticky="w", padx=(0, px(4)))
    tk.Label(row, text="Mudra Ultimate Recovery", font=FONT_UI_BOLD, bg=BG_PANEL, fg=FG,
             anchor="w").grid(row=0, column=1, sticky="ew")
    tk.Label(row, text="RECOVERY", font=FONT_SMALL, bg=BG_PANEL, fg=WARN,
             anchor="e").grid(row=0, column=2, sticky="e", padx=(px(4), 0))
    note = tk.Label(row, text=f"{port} — no firmware (an update was interrupted)", font=FONT_SMALL,
                    bg=BG_PANEL, fg=FG_MUTED, anchor="w", justify="left")
    note.grid(row=1, column=1, columnspan=2, sticky="ew")
    btn = ttk.Button(row, text="Update Firmware...", command=lambda: _update(state, port))
    btn.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(px(4), 0))
    state.recovery_rows[port] = {"row": row, "note": note, "btn": btn}


def _update(state: AppState, port: str) -> None:
    card = state.recovery_rows.get(port)
    if card is None or state.recovery_busy:
        return
    path = filedialog.askopenfilename(
        parent=state.root,
        title="Select firmware image (.bin)",
        filetypes=[("Firmware image", "*.bin"), ("All files", "*.*")],
    )
    if not path:
        return

    state.recovery_busy = True
    card["btn"].config(text="Updating...", state="disabled")
    name = os.path.basename(path)

    def ui(fn) -> None:
        assert state.post_ui is not None
        state.post_ui(fn)

    def note(text: str) -> None:
        ui(lambda: card["note"].config(text=text))

    def on_progress(offset: int, total: int) -> None:
        pct = int(offset * 100 / total) if total else 0
        note(f"{port} — uploading {name}: {pct}%")

    def on_stage(stage: str) -> None:
        if stage != "upload":
            note(f"{port} — {stage}...")

    def finish(text: str, ok: bool) -> None:
        state.recovery_busy = False
        if state.set_status is not None:
            state.set_status(text)
        if ok:
            # The band is booting its firmware: the recovery port is gone and
            # the band reappears in the CDC scan as a normal device.
            done = state.recovery_rows.pop(port, None)
            if done is not None:
                done["row"].destroy()
        elif port in state.recovery_rows:
            card["btn"].config(text="Update Firmware...", state="normal")
            card["note"].config(text=f"{port} — update failed, still in recovery: try again")

    async def _run() -> None:
        try:
            version = await state.mudra.start_recovery_dfu(path, on_progress=on_progress, on_stage=on_stage)
        except Exception as exc:  # noqa: BLE001
            ui(lambda e=exc: finish(f"Recovery update failed: {e}", False))
            return
        ui(lambda: finish(f"Firmware v{version} installed — the band reappears in the CDC scan", True))

    if state.set_status is not None:
        state.set_status(f"Uploading {name} to the band in recovery ({port})...")
    assert state.bridge is not None
    state.bridge.ensure_running()
    state.bridge.submit(_run())
