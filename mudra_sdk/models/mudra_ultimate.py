"""MudraUltimate — Mudra Ultimate device (8-channel EMG).

See mudra_device.py's MudraDevice for shared transport/status-parsing
plumbing common to both hardware models; this file only adds what's
Ultimate-specific.
"""

import asyncio
from typing import Callable, List, Optional, Tuple

from mudra_sdk.models.enums import MudraModel, UltimateFirmwareCommand, UltimateEMGODR, BtCmdId, BtCmdStatus
from mudra_sdk.models.mudra_device import MudraDevice
import mudra_sdk.models.firmware_protocol as fp
import mudra_sdk.models.mudra as mudraModule
import mudra_sdk.models.ultimate_wifi as uw
from mudra_sdk.models.ultimate_wifi import (
    WifiBoardInfo, WifiIrqInfo, WifiSecurity, WifiSetResult, WifiStatus,
)
from mudra_sdk.logging_config import get_logger

logger = get_logger(__name__)


class MudraUltimate(MudraDevice):
    """Mudra Ultimate (8-channel EMG). Adds SYSTEM_TSYNC/SYSTEM_LINKSTATS and
    the EMG bench self-test surface (input-mux TEST, CHMASK, RLD, ISOLATE) —
    see mudra_ultimate's bt_command_manager.h/cdc_commands.c for the firmware
    side. Also factory shipping mode (arm_ship_mode / cancel_ship_mode). The
    packet-loss test-mode commands (set_*_test_mode) are shared with Pro and
    live on MudraDevice."""

    MODEL = MudraModel.ULTIMATE
    EMG_CHANNEL_COUNT = 8
    CMD = UltimateFirmwareCommand
    EMG_ODR_ENUM = UltimateEMGODR

    # ---- SYSTEM (0x00) — Ultimate-only ------------------------------------- #

    async def get_tsync(self) -> None:
        """Host clock-sync anchor: firmware echoes its live 64-bit GRTC cycle
        counter (BT_SYS_TSYNC / CDC "TSYNC?" -> "TSYNC ts_cyc=<u64>"). Reply
        arrives via the normal command-reply path — there's no dedicated
        status dataclass for this, just the raw payload."""
        if self.speaks_ascii:
            await self._cdc_command(self.CMD.systemTsync)
            return
        await self.send_command(fp.get_standalone(self.CMD.systemTsync))

    async def get_linkstats(self) -> None:
        """BLE notification-drop stats by cause + live connection params
        (BT_SYS_LINKSTATS) — BLE-only, no CDC equivalent (confirmed against
        mudra_ultimate's cdc_commands.c)."""
        if self.speaks_ascii:
            self.on_command_error_received(BtCmdId.SYSTEM, BtCmdStatus.ERR_UNKNOWN)
            return
        await self.send_command(fp.get_standalone(self.CMD.systemLinkstats))

    # ---- EMG (0x10) — Ultimate-only bench self-test surface ---------------- #

    async def set_emg_test(self, mode: int) -> None:
        """Input mux self-test (BT_EMG_TEST / CDC "EMG_TEST"): 0=normal,
        1=test signal, 2=inputs shorted, 3=temp sensor, 4=supply monitor
        (forces gain 1, RLD parked). Applies live, mid-stream. Unrelated to
        set_emg_test_mode (the packet-loss counter test)."""
        if self.speaks_ascii:
            await self._cdc_command(self.CMD.emgTest, mode)
            return
        await self.send_command(fp.set_u8(self.CMD.emgTest, mode))

    async def get_emg_test(self) -> None:
        if self.speaks_ascii:
            await self._cdc_command(self.CMD.emgTest)
            return
        await self.send_command(fp.get_paired(self.CMD.emgTest))

    async def set_emg_channel_mask(self, mask: int) -> None:
        """Power a subset of the 8 EMG channels — bit n = channel n powered
        (BT_EMG_CHMASK / CDC "EMG_CHMASK"). SET-only on both transports (no
        "?" getter registered in firmware); read current state back via
        EMG_TEST?/EMG_HEALTH? instead."""
        if self.speaks_ascii:
            await self._cdc_command(self.CMD.emgChmask, mask)
            return
        await self.send_command(fp.set_u8(self.CMD.emgChmask, mask))

    async def set_emg_rld(self, enable: bool) -> None:
        """RLD/bias amplifier (BT_EMG_RLD / CDC "EMG_RLD"). On this board RLD
        DC-centers the body at midsupply — it is NOT a common-mode servo.
        SET-only on both transports (no "?" getter registered in firmware)."""
        if self.speaks_ascii:
            await self._cdc_command(self.CMD.emgRld, 1 if enable else 0)
            return
        await self.send_command(fp.set_bool(self.CMD.emgRld, enable))

    async def emg_isolate(self) -> None:
        """Stop PPG (both PPG_H and PPG_F)/IMUs/TinyTap/LEDs/advertising, leave EMG running
        (BT_EMG_ISOLATE / CDC "EMG_ISOLATE") — bare action, no action byte,
        no GET."""
        if self.speaks_ascii:
            await self._cdc_send(self._cdc_token(self.CMD.emgIsolate))
            return
        await self.send_command(fp.get_standalone(self.CMD.emgIsolate))

    # ---- Wi-Fi (on-board WM02E) -- Ultimate-only --------------------------- #
    # Protocol and its firmware source of truth: models/ultimate_wifi.py.
    # Requires firmware with Wi-Fi (Mudra Ultimate 1.1.0.0 or later); older
    # firmware answers UNKNOWN (USB) or ERR_UNKNOWN (BLE), which these
    # methods report as None / NO_REPLY / False.

    _wifi_last: Optional[WifiStatus] = None
    _wifi_on_status: Optional[Callable[[WifiStatus], None]] = None

    def _wifi_waiters(self) -> List[Tuple[str, asyncio.Future]]:
        """(kind, future) per caller awaiting a BLE 0xB0 reply: "ack" for a
        status-only frame, "state" for a state frame."""
        if "_wifi_futs" not in self.__dict__:
            self._wifi_futs: List[Tuple[str, asyncio.Future]] = []
        return self._wifi_futs

    @property
    def wifi_status(self) -> Optional[WifiStatus]:
        """The last Wi-Fi status seen, from a query or a push. Over BLE every
        state change is pushed; over USB a WIFI_EVT push is read only along
        with the next command, so poll get_wifi_status() there."""
        return self._wifi_last

    def set_on_wifi_status(self, callback: Optional[Callable[[WifiStatus], None]]) -> None:
        """Called with each new WifiStatus (query reply or push)."""
        self._wifi_on_status = callback

    def _wifi_publish(self, status: WifiStatus) -> None:
        if self._wifi_last is not None and status.board is None:
            # A WIFI_EVT push or BLE frame carries a subset: keep the rest.
            for field in ("board", "stored_ssid", "start_attempts", "start_err", "reconnects", "sec"):
                if getattr(status, field) is None:
                    setattr(status, field, getattr(self._wifi_last, field))
            if status.ssid is None and status.src not in (None, "none"):
                status.ssid = self._wifi_last.ssid
        self._wifi_last = status
        if self._wifi_on_status is not None:
            try:
                self._wifi_on_status(status)
            except Exception as exc:  # noqa: BLE001 -- a caller's callback must not break the SDK
                logger.warning(f"on_wifi_status callback failed: {exc}")

    def on_wifi_line(self, line: str) -> None:
        status = WifiStatus.parse_line(line)
        if status is not None:
            self._wifi_publish(status)

    def on_wifi_frame_received(self, data: bytes) -> None:
        if len(data) >= 4 and data[2] == uw.BT_WIFI_STATE:
            status = WifiStatus.parse_frame(data)
            if status is not None:
                self._wifi_publish(status)
            kind = "state"
        elif len(data) == 3:
            kind = "ack"
        else:
            return
        for entry in list(self._wifi_waiters()):
            want, fut = entry
            if want == kind and not fut.done():
                fut.set_result(bytes(data))
                self._wifi_waiters().remove(entry)
                break

    async def _wifi_ble(self, frame: bytes, kind: str, timeout: float) -> Optional[bytes]:
        fut = asyncio.get_running_loop().create_future()
        entry = (kind, fut)
        self._wifi_waiters().append(entry)
        try:
            await self.send_command(frame)
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            if entry in self._wifi_waiters():
                self._wifi_waiters().remove(entry)

    async def _wifi_cdc(self, command: str, until: str, timeout: float = 3.0) -> str:
        return await mudraModule.Mudra().send_cdc_command(self, command, until=until, timeout=timeout)

    def _wifi_require_usb(self, command: str) -> None:
        if self.transport != "cdc":
            raise RuntimeError(f"{command} works over USB only")

    def _wifi_require_text(self, command: str) -> None:
        if not self.speaks_ascii:
            raise RuntimeError(f"{command} works over USB or Wi-Fi, not BLE")

    async def get_wifi_status(self, timeout: float = 3.0) -> Optional[WifiStatus]:
        """Current Wi-Fi state (``WIFI?`` / BLE STATE). Over BLE the SSID is
        included only on an encrypted, bonded link. None if no answer."""
        if self.speaks_ascii:
            status = WifiStatus.parse_line(await self._wifi_cdc(uw.CMD_WIFI_QUERY, "WIFI ", timeout))
            return status
        frame = await self._wifi_ble(bytes([uw.BT_CMD_WIFI, uw.BT_WIFI_STATE]), "state", timeout)
        return WifiStatus.parse_frame(frame) if frame else None

    async def set_wifi_network(
        self,
        ssid: str,
        passphrase: str = "",
        security: WifiSecurity = WifiSecurity.WPA2,
        save: bool = True,
        timeout: float = 3.0,
    ) -> WifiSetResult:
        """Join a network (SET_WIFI, requirement CRD-1). ``save`` stores it on
        the band as the last network once the connection succeeds. OK means
        accepted; follow the connection through get_wifi_status() or
        set_on_wifi_status(). Over BLE the link must be encrypted and bonded
        (LE Secure Connections), else INSECURE_LINK. Within one boot, USB
        outranks BLE: after USB has set the network, BLE gets BUSY."""
        bad = uw.validate(ssid, passphrase, security)
        if bad is not None:
            return bad
        if self.speaks_ascii:
            line = await self._wifi_cdc(uw.set_command_line(ssid, passphrase, security, save),
                                        "WIFI_SET ", timeout)
            return uw.set_result_from_line(line)
        ack = await self._wifi_ble(uw.set_frame(ssid, passphrase, security, save), "ack", timeout)
        return uw.set_result_from_status(ack[2]) if ack else WifiSetResult.NO_REPLY

    async def set_wifi_power(self, on: bool, timeout: float = 3.0) -> bool:
        """Power the Wi-Fi module and run the Wi-Fi flow (True), or cut it.
        True if the band accepted the request; the outcome follows as status."""
        if self.speaks_ascii:
            cmd = uw.CMD_WIFI_ON if on else uw.CMD_WIFI_OFF
            return (await self._wifi_cdc(cmd, cmd + " ", timeout)).endswith(" OK")
        ack = await self._wifi_ble(bytes([uw.BT_CMD_WIFI, uw.BT_WIFI_POWER, 1 if on else 0]), "ack", timeout)
        return bool(ack) and ack[2] == BtCmdStatus.OK.value_int

    async def clear_wifi_network(self, timeout: float = 3.0) -> bool:
        """Erase the band's stored last network (CRD-5). Over BLE the link
        must be encrypted and bonded."""
        if self.speaks_ascii:
            return (await self._wifi_cdc(uw.CMD_WIFI_CLEAR, "WIFI_CLEAR ", timeout)).endswith(" OK")
        ack = await self._wifi_ble(bytes([uw.BT_CMD_WIFI, uw.BT_WIFI_CLEAR]), "ack", timeout)
        return bool(ack) and ack[2] == BtCmdStatus.OK.value_int

    async def get_wifi_board(self) -> Optional[WifiBoardInfo]:
        """USB or Wi-Fi (not BLE). Which Wi-Fi board (V1/V2) this boot
        selected, from what, and the EEPROM part it found."""
        self._wifi_require_text(uw.CMD_WIFI_BOARD_QUERY)
        return WifiBoardInfo.parse_line(await self._wifi_cdc(uw.CMD_WIFI_BOARD_QUERY, "WIFI_BOARD "))

    async def get_wifi_module(self) -> Optional[str]:
        """USB or Wi-Fi (not BLE). The EEPROM Wi-Fi module record, ``"1.0.0"``-style, or
        None when unprovisioned or unreadable. Its major number picks the
        board at boot: 1 = V1, 2 = V2."""
        self._wifi_require_text(uw.CMD_WIFI_MODULE_QUERY)
        line = await self._wifi_cdc(uw.CMD_WIFI_MODULE_QUERY, "WIFI_MODULE ")
        kv = uw.parse_kv(line.split(" ", 1)[1]) if " " in line else {}
        return kv.get("rev")

    async def set_wifi_module(self, revision: str) -> bool:
        """USB only. Write the EEPROM Wi-Fi module record (``"major.minor.
        patch"``, each 0-255). Takes effect at the band's next boot."""
        self._wifi_require_usb(uw.CMD_WIFI_MODULE)
        line = await self._wifi_cdc(f"{uw.CMD_WIFI_MODULE} {revision}", "WIFI_MODULE ")
        return line.strip() == "WIFI_MODULE OK"

    async def get_wifi_irq(self) -> Optional[WifiIrqInfo]:
        """USB or Wi-Fi (not BLE). The module's DATA_READY line: source, pin, counters."""
        self._wifi_require_text(uw.CMD_WIFI_IRQ_QUERY)
        return WifiIrqInfo.parse_line(await self._wifi_cdc(uw.CMD_WIFI_IRQ_QUERY, "WIFI_IRQ "))

    # ---- Shipping mode (factory ship) -- USB and BLE, not Wi-Fi ------------ #
    # Send-only: the firmware's reply is logged (USB) or, over BLE, an OK ack
    # that the SDK does not route anywhere. A failure arrives like any other
    # command error, through set_on_command_error.

    async def arm_ship_mode(self) -> None:
        """Put the band into factory shipping mode (USB ``SHIP`` / BLE SYSTEM
        ``0x07`` ARM). The firmware stops battery charging and powers down
        into the PMIC's shipping mode when the USB cable is next pulled; the
        button or a charger wakes it. Over BLE a band on battery ships about
        200 ms after the command and the link drops; over USB a band with no
        USB power refuses (``SHIP ERROR on_battery``). A reboot disarms it."""
        await self._ship_send(arm=True)

    async def cancel_ship_mode(self) -> None:
        """Disarm shipping mode and allow charging again (USB
        ``SHIP_CANCEL`` / BLE SYSTEM ``0x07`` CANCEL)."""
        await self._ship_send(arm=False)

    async def _ship_send(self, arm: bool) -> None:
        if self.transport == "cdc":
            await self._cdc_send(self._cdc_token(self.CMD.systemShip, enable=arm))
            return
        if self.transport != "ble":
            raise RuntimeError("shipping mode works over USB or BLE, not Wi-Fi")
        await self.send_command(fp.set_action(self.CMD.systemShip, fp.SHIP_ARM if arm else fp.SHIP_CANCEL))
