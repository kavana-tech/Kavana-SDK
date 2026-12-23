"""Wi-Fi panel (Mudra Ultimate only): on-board WM02E status, joining a
network, power, and the board/module record the firmware picks its pins from.

Drives MudraUltimate's Wi-Fi methods (mudra_sdk/models/ultimate_wifi.py has
the protocol). Board, module record and DATA_READY details are USB-only on the
firmware side; over BLE the panel shows status and can join a network once
the band is bonded.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from mudra_sdk.models.mudra_ultimate import MudraUltimate
from mudra_sdk.models.ultimate_wifi import WifiSecurity, WifiSetResult, WifiStatus

from ..state import DeviceState
from ..theme import ACCENT, BG_PANEL, ERR, FG, FG_MUTED, FONT_SMALL, FONT_UI_BOLD, OK, muted_label, px

POLL_MS = 3000

_STATE_COLOR = {
    "connected": OK,
    "hw_fault": ERR,
    "auth_fail": ERR,
}

_SET_TEXT = {
    WifiSetResult.OK: ("Accepted — joining; watch State above", OK),
    WifiSetResult.LENGTH: ("Rejected: SSID 1-32 bytes; passphrase 8-63 characters (none for open)", ERR),
    WifiSetResult.SECURITY: ("Rejected: unknown security type", ERR),
    WifiSetResult.BUSY: ("Busy: USB already set this boot's network (USB outranks BLE)", ERR),
    WifiSetResult.NO_BOARD: ("No Wi-Fi board on this band", ERR),
    WifiSetResult.INSECURE_LINK: ("Refused: pair/bond with the band first (credentials need an encrypted, bonded BLE link)", ERR),
    WifiSetResult.ARGS: ("Rejected: malformed arguments", ERR),
    WifiSetResult.USB_ONLY: ("Not over Wi-Fi: set the network over USB or BLE", ERR),
    WifiSetResult.NO_REPLY: ("No reply — firmware without Wi-Fi support?", ERR),
    WifiSetResult.ERROR: ("Error", ERR),
}


class _WifiPanel:
    def __init__(self, parent: tk.Widget, state: DeviceState, device: MudraUltimate) -> None:
        self.state = state
        self.device = device
        self.usb = device.transport == "cdc"
        self.text = device.speaks_ascii  # USB or the Wi-Fi link: board/module/IRQ queries work
        self.polling = False
        self.values: dict[str, tk.StringVar] = {}
        self.value_labels: dict[str, tk.Label] = {}
        self._build(parent)
        device.set_on_wifi_status(lambda st: self._ui(lambda: self._show_status(st)))

    # ---- plumbing ------------------------------------------------------ #

    def _ui(self, fn: Callable[[], None]) -> None:
        if self.state.post_ui is not None:
            self.state.post_ui(fn)

    def _run(self, coro_fn: Callable, done: Optional[Callable] = None) -> None:
        """Run an SDK coroutine on the bridge; hand its result to `done` on the
        Tk thread."""
        async def _go() -> None:
            try:
                result = await coro_fn()
            except Exception as exc:  # noqa: BLE001 -- show any device error in the panel
                message = str(exc)
                self._ui(lambda: self._note(message, ERR))
                return
            if done is not None:
                self._ui(lambda: done(result))

        assert self.state.bridge is not None
        self.state.bridge.submit(_go())

    def _note(self, text: str, color: str = FG_MUTED) -> None:
        self.result_label.configure(text=text, fg=color)

    # ---- layout -------------------------------------------------------- #

    def _row(self, grid: tk.Frame, r: int, key: str, title: str) -> None:
        tk.Label(grid, text=title, bg=BG_PANEL, fg=FG_MUTED, font=FONT_SMALL, anchor="w").grid(
            row=r, column=0, sticky="w", padx=(0, px(12)), pady=1)
        var = tk.StringVar(value="—")
        lbl = tk.Label(grid, textvariable=var, bg=BG_PANEL, fg=FG, anchor="w", justify="left")
        lbl.grid(row=r, column=1, sticky="w", pady=1)
        self.values[key] = var
        self.value_labels[key] = lbl

    def _build(self, parent: tk.Widget) -> None:
        tk.Label(parent, text="Wi-Fi (on-board WM02E)", bg=BG_PANEL, fg=ACCENT, font=FONT_UI_BOLD,
                 anchor="w").pack(fill=tk.X, padx=8, pady=(8, 2))
        muted_label(
            parent,
            text=("Status refreshes every 3 s. "
                  + ("Joining a network and writing the module record work over USB only (also BLE for joining)."
                     if self.usb else
                     "Connected over Wi-Fi: status and board details only; join networks over USB or BLE."
                     if self.text else
                     "Over BLE: status and joining (needs a bonded link); board/module details need USB.")),
        ).pack(anchor="w", padx=8)

        grid = tk.Frame(parent, bg=BG_PANEL)
        grid.pack(fill=tk.X, padx=8, pady=(8, 4))
        rows = [("state", "State"), ("reason", "Last reason"), ("ip", "IP address"), ("rssi", "RSSI"),
                ("ssid", "Network in use"), ("stored", "Stored network"), ("start", "Last power-up")]
        if self.text:
            rows += [("board", "Wi-Fi board"), ("module", "Module record"), ("irq", "DATA_READY")]
        for r, (key, title) in enumerate(rows):
            self._row(grid, r, key, title)

        # Join a network
        join = ttk.LabelFrame(parent, text="Join a network")
        join.pack(fill=tk.X, padx=8, pady=(8, 4))
        tk.Label(join, text="SSID", bg=BG_PANEL, fg=FG_MUTED, anchor="w").grid(row=0, column=0, sticky="w", padx=4, pady=2)
        self.ssid_var = tk.StringVar()
        ttk.Entry(join, textvariable=self.ssid_var, width=34).grid(row=0, column=1, sticky="we", padx=4, pady=2)
        tk.Label(join, text="Passphrase", bg=BG_PANEL, fg=FG_MUTED, anchor="w").grid(row=1, column=0, sticky="w", padx=4, pady=2)
        self.psk_var = tk.StringVar()
        self.psk_entry = ttk.Entry(join, textvariable=self.psk_var, width=34, show="•")
        self.psk_entry.grid(row=1, column=1, sticky="we", padx=4, pady=2)
        self.show_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(join, text="Show", variable=self.show_var,
                        command=lambda: self.psk_entry.configure(show="" if self.show_var.get() else "•")
                        ).grid(row=1, column=2, sticky="w", padx=4)
        tk.Label(join, text="Security", bg=BG_PANEL, fg=FG_MUTED, anchor="w").grid(row=2, column=0, sticky="w", padx=4, pady=2)
        self.sec_var = tk.StringVar(value="WPA2")
        ttk.Combobox(join, textvariable=self.sec_var, values=["WPA2", "WPA3", "OPEN"], state="readonly",
                     width=8).grid(row=2, column=1, sticky="w", padx=4, pady=2)
        self.save_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(join, text="Store on the band once it connects", variable=self.save_var
                        ).grid(row=3, column=1, sticky="w", padx=4, pady=2)
        ttk.Button(join, text="Join", width=10, command=self._join).grid(row=0, column=2, padx=4, pady=2)
        join.columnconfigure(1, weight=1)

        # Power / forget / refresh
        actions = tk.Frame(parent, bg=BG_PANEL)
        actions.pack(fill=tk.X, padx=8, pady=(4, 0))
        ttk.Button(actions, text="Wi-Fi On", command=lambda: self._power(True)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(actions, text="Wi-Fi Off", command=lambda: self._power(False)).pack(side=tk.LEFT, padx=4)
        ttk.Button(actions, text="Forget stored network", command=self._forget).pack(side=tk.LEFT, padx=4)
        ttk.Button(actions, text="Refresh", command=self.refresh).pack(side=tk.LEFT, padx=4)

        if self.usb:
            mod = ttk.LabelFrame(parent, text="Module record (EEPROM) — picks the board at boot")
            mod.pack(fill=tk.X, padx=8, pady=(8, 4))
            self.module_var = tk.StringVar(value="1.0.0")
            ttk.Entry(mod, textvariable=self.module_var, width=10).pack(side=tk.LEFT, padx=4, pady=4)
            ttk.Button(mod, text="Write", command=self._write_module).pack(side=tk.LEFT, padx=4, pady=4)
            tk.Label(mod, text="major.minor.patch — major 1 = V1, 2 = V2; applies at the next boot",
                     bg=BG_PANEL, fg=FG_MUTED, font=FONT_SMALL).pack(side=tk.LEFT, padx=4)

        self.result_label = tk.Label(parent, text="", bg=BG_PANEL, fg=FG_MUTED, anchor="w", justify="left",
                                     wraplength=px(560))
        self.result_label.pack(fill=tk.X, padx=8, pady=(8, 8))

    # ---- display ------------------------------------------------------- #

    def _show_status(self, st: WifiStatus) -> None:
        self.values["state"].set(st.state)
        self.value_labels["state"].configure(fg=_STATE_COLOR.get(st.state, FG))
        self.values["reason"].set(st.reason)
        self.values["ip"].set(st.ip or "—")
        self.values["rssi"].set(f"{st.rssi} dBm" if st.rssi is not None else "—")
        if st.src and st.src != "none":
            self.values["ssid"].set(f"{st.ssid or '(hidden on this link)'}  [{st.sec or '?'}, from {st.src}]")
        else:
            self.values["ssid"].set("—")
        if st.stored_ssid is not None:
            self.values["stored"].set(st.stored_ssid or "none")
        if st.start_attempts is not None:
            err = "" if not st.start_err else f", error {st.start_err}"
            self.values["start"].set(f"{st.start_attempts} attempt(s){err}")
        if st.board is not None and "board" in self.values and self.values["board"].get() == "—":
            self.values["board"].set(st.board)

    def _show_details(self, details) -> None:
        board, module, irq = details
        if board is not None:
            text = f"{board.board} (from {board.source}, EEPROM {board.eeprom})"
            if board.mismatch:
                text += "  — record and EEPROM disagree"
            self.values["board"].set(text)
            self.value_labels["board"].configure(fg=ERR if board.mismatch else FG)
        self.values["module"].set(module or "not provisioned")
        if irq is not None:
            self.values["irq"].set(f"{irq.pin} ({irq.src}), level {irq.level}, "
                                   f"armed {int(irq.armed)}, fires {irq.fires}/{irq.refires}")

    # ---- actions ------------------------------------------------------- #

    def refresh(self) -> None:
        self._run(self.device.get_wifi_status)
        if self.text:
            async def details():
                return (await self.device.get_wifi_board(), await self.device.get_wifi_module(),
                        await self.device.get_wifi_irq())
            self._run(details, self._show_details)

    def poll(self) -> None:
        """Periodic status read; a slow reply never stacks a second one."""
        if self.polling or self.state.window is None or not self.state.window.winfo_exists():
            return
        self.polling = True

        async def once():
            try:
                return await self.device.get_wifi_status()
            finally:
                self.polling = False

        self._run(once)

    def _join(self) -> None:
        ssid = self.ssid_var.get()
        psk = self.psk_var.get()
        sec = WifiSecurity[self.sec_var.get()]
        save = self.save_var.get()
        self._note(f"Sending network {ssid!r}...")
        self._run(lambda: self.device.set_wifi_network(ssid, psk, sec, save),
                  lambda r: self._note(*_SET_TEXT.get(r, (str(r), ERR))))

    def _power(self, on: bool) -> None:
        self._run(lambda: self.device.set_wifi_power(on),
                  lambda ok: self._note(("Wi-Fi on requested" if on else "Wi-Fi off requested")
                                        if ok else "Refused (no Wi-Fi board?)", OK if ok else ERR))

    def _forget(self) -> None:
        self._run(self.device.clear_wifi_network,
                  lambda ok: self._note("Stored network erased" if ok else
                                        "Refused (over BLE: bond with the band first)", OK if ok else ERR))

    def _write_module(self) -> None:
        rev = self.module_var.get().strip()

        def done(ok: bool) -> None:
            self._note(f"Module record set to {rev} — reboot the band to apply" if ok
                       else f"Write refused for {rev!r} (format major.minor.patch, 0-255 each)",
                       OK if ok else ERR)
            self.refresh()

        self._run(lambda: self.device.set_wifi_module(rev), done)


def build_wifi_ui(parent: tk.Widget, state: DeviceState) -> Optional[Callable[[], None]]:
    """Build the Wi-Fi tab. Returns the poll function to call periodically,
    or None for a device without Wi-Fi (Mudra Pro)."""
    device = state.connected_device()
    if not isinstance(device, MudraUltimate):
        muted_label(parent, text="Wi-Fi is a Mudra Ultimate feature.").pack(anchor="w", padx=8, pady=8)
        return None
    panel = _WifiPanel(parent, state, device)
    panel.refresh()
    return panel.poll
