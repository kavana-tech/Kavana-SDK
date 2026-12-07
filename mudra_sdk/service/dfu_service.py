"""Standalone firmware-update (DFU) service.

Kept as an independent sibling of `BleService`/`CdcService` (not behind a
shared transport interface) — see the standalone-services-first preference
recorded for this codebase. DFU speaks the industry-standard MCUmgr/SMP
protocol (via the `smpclient` library) over a USB-CDC serial port that is
completely separate from the `CONFIG`/`DATA` ports `CdcService` already owns,
so there's no protocol overlap with it to unify.

Firmware side: stock Zephyr MCUboot + MCUmgr, dual-bank overwrite-only, one
signed image covering both the app core and the FLPR sensor core, exposed
over a third USB-CDC-ACM port labeled "SMP" (alongside the existing CONFIG
and DATA ports). This is the same design on both Mudra Pro and Mudra
Ultimate — see `docs/dfu.md`/`docs/dfu_process.md` in the firmware repos.

IMPORTANT: as of writing, DFU firmware only exists on the `develop` branch of
each firmware repo — the `dfu` branch of mudra_pro has no DFU support yet,
and the `dfu` branch of mudra_ultimate ships with DFU explicitly compiled
out. A device must be running a `develop`-built image (with the SMP port
present) for this service to find anything. There is also no BLE DFU
transport wired up on either product yet, so this is USB (CDC) only.

Single-slot firmware (MCUboot single application slot, SMP bootloader-info
``mode`` 0; Mudra Ultimate's single-slot map) cannot take an image in the
app at all. ``update`` detects it and switches to the loader's own USB
recovery instead: SMP reset with ``boot_mode=1`` on the app's port -> the
band re-enumerates as "Mudra Ultimate Recovery" (USB 1915:8523) -> upload
image 0 there, which overwrites the running image in place -> reset. There
is no mark step and no revert; an interrupted upload leaves the band in
recovery, where ``update_in_recovery`` resumes it. See mudra_ultimate's
``docs/dfu.md`` ("Updating a band").
"""

import asyncio
import struct

from typing import Callable, List, Optional

import serial
import serial.tools.list_ports
from smpclient import SMPClient
from smpclient.generics import error, success
from smpclient.requests.image_management import ImageStatesRead, ImageStatesWrite
from smpclient.requests.os_management import EchoWrite, ResetWrite
from smpclient.transport.serial import SMPSerialTransport

from .dfu_compat import SINGLE_APP_MODE, SINGLE_SLOT_MAP, check_compat, image_compat, is_single_slot_image, read_band_info

MUDRA_USB_VID = 0x2FE3
MUDRA_USB_PID = 0x0001

# Matches firmware's CONFIG_UART_MCUMGR_RX_BUF_SIZE=4096 / RX_BUF_COUNT=4 (see
# docs/dfu.md) -- Zephyr's stock UART-mcumgr default (128B / 2 buffers) is
# ~7x slower over USB-CDC.
_LINE_LENGTH = 2048
_LINE_BUFFERS = 2
_MAX_FRAME_SIZE = _LINE_LENGTH * _LINE_BUFFERS
_SERIAL_TIMEOUT = 15.0
_FIRST_CHUNK_TIMEOUT = 40.0
_PORT_PROBE_TIMEOUT = 3.0

# The single-slot loader's USB CDC serial recovery (MCUboot, Nordic's
# recovery VID/PID; the product string tells it from other Nordic devices).
RECOVERY_USB_VID = 0x1915
RECOVERY_USB_PID = 0x8523
RECOVERY_PRODUCT = "Mudra Ultimate Recovery"
# MCUboot's serial recovery limits, not the app's: BOOT_MAX_LINE_INPUT_LEN=128
# and BOOT_LINE_BUFS=8, so frames up to BOOT_SERIAL_MAX_RECEIVE_SIZE=1024. A
# client sized for the app's 4 KB buffers stalls against it.
_LOADER_LINE_LENGTH = 128
_LOADER_LINE_BUFFERS = 8
# The band resets, the loader starts USB, and the host enumerates the new port.
_RECOVERY_APPEAR_TIMEOUT = 30.0


class DfuStage:
    CONNECT = "connect"
    CHECK = "check"
    RECOVERY = "recovery"
    UPLOAD = "upload"
    MARK = "mark"
    RESET = "reset"
    DONE = "done"


class DfuError(RuntimeError):
    def __init__(self, stage: str, message: str):
        super().__init__(f"[{stage}] {message}")
        self.stage = stage
        self.message = message


OnProgressCallback = Callable[[int, int], None]
OnStageCallback = Callable[[str], None]


def _make_transport() -> SMPSerialTransport:
    return SMPSerialTransport(
        max_smp_encoded_frame_size=_MAX_FRAME_SIZE,
        line_length=_LINE_LENGTH,
        line_buffers=_LINE_BUFFERS,
        timeout=_SERIAL_TIMEOUT,
    )


def _make_loader_transport() -> SMPSerialTransport:
    return SMPSerialTransport(
        max_smp_encoded_frame_size=_LOADER_LINE_LENGTH * _LOADER_LINE_BUFFERS,
        line_length=_LOADER_LINE_LENGTH,
        line_buffers=_LOADER_LINE_BUFFERS,
        timeout=_SERIAL_TIMEOUT,
    )


def find_recovery_ports() -> List[str]:
    """Serial ports of bands waiting in the single-slot loader's recovery."""
    return [
        p.device
        for p in serial.tools.list_ports.comports()
        if p.vid == RECOVERY_USB_VID
        and p.pid == RECOVERY_USB_PID
        and (p.product in (None, RECOVERY_PRODUCT))
    ]


def image_version(image: bytes) -> str:
    """The version in an MCUboot image header (major.minor.revision+build)."""
    if len(image) < 32 or struct.unpack_from("<I", image, 0)[0] != 0x96F3B83D:
        raise ValueError("not a signed MCUboot image")
    major, minor, revision, build = struct.unpack_from("<BBHI", image, 20)
    return f"{major}.{minor}.{revision}+{build}"


async def _is_smp_port(port: str, transport_factory=None) -> bool:
    """Confirm `port` answers MCUmgr's OS-group echo request."""
    client = SMPClient((transport_factory or _make_transport)(), port, timeout_s=_PORT_PROBE_TIMEOUT)
    try:
        await client.connect(connect_timeout_s=_PORT_PROBE_TIMEOUT)
        response = await client.request(EchoWrite(d="mudra_sdk"), timeout_s=_PORT_PROBE_TIMEOUT)
        return success(response)
    except Exception:
        return False
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


class DfuService:
    """Finds a device's SMP port and drives one firmware-update session."""

    async def find_port(
        self, serial_number: Optional[str], exclude_ports: List[str]
    ) -> Optional[str]:
        """Find the device's SMP serial port: a Mudra-VID/PID port sharing
        `serial_number` that isn't one of the already-known CONFIG/DATA
        ports (`exclude_ports`), confirmed by an MCUmgr echo round-trip."""
        candidates = [
            p.device
            for p in serial.tools.list_ports.comports()
            if p.vid == MUDRA_USB_VID
            and p.pid == MUDRA_USB_PID
            and p.device not in exclude_ports
            and (serial_number is None or p.serial_number == serial_number)
        ]
        for port in candidates:
            if await _is_smp_port(port):
                return port
        return None

    async def update(
        self,
        port: str,
        image: bytes,
        *,
        product: Optional[str] = None,
        on_progress: Optional[OnProgressCallback] = None,
        on_stage: Optional[OnStageCallback] = None,
    ) -> str:
        """Upload `image` to the device at `port` and stage it for boot.

        Flow: connect -> check the image fits the band's bootloader (see
        ``dfu_compat.py``; `product` is ``"mudra_pro"``/``"mudra_ultimate"``)
        -> upload to slot 1 -> read back the staged image's
        hash -> mark it pending (test-swap, not confirmed) -> reset. MCUboot
        then swaps slot1 into slot0 and boots the new image on its own; there
        is no device-side "update complete" push, so the caller should
        reconnect afterward to verify the new version landed. Returns the
        staged image's version string.
        """

        def _stage(stage: str) -> None:
            if on_stage is not None:
                on_stage(stage)

        try:
            image_record = image_compat(image)
        except ValueError as e:
            raise DfuError(DfuStage.CHECK, str(e)) from e

        client = SMPClient(_make_transport(), port)

        _stage(DfuStage.CONNECT)
        try:
            await client.connect()
        except Exception as e:
            raise DfuError(DfuStage.CONNECT, str(e)) from e

        try:
            # Before any byte is written: a new-layout image on a legacy
            # bootloader is the one mistake a later step can't undo.
            _stage(DfuStage.CHECK)
            band = await read_band_info(client)
            reason = check_compat(image_record, band, product)
            if reason is not None:
                raise DfuError(DfuStage.CHECK, reason)

            if band.mode == SINGLE_APP_MODE:
                # One slot: the app cannot take the image. Hand over to the
                # loader's recovery on this band, then upload there.
                await self._enter_recovery(client, _stage)
                return await self.update_in_recovery(
                    image, on_progress=on_progress, on_stage=on_stage
                )

            _stage(DfuStage.UPLOAD)
            total = len(image)
            if on_progress is not None:
                on_progress(0, total)
            try:
                async for offset in client.upload(
                    image, slot=0, first_timeout_s=_FIRST_CHUNK_TIMEOUT
                ):
                    if on_progress is not None:
                        on_progress(offset, total)
            except Exception as e:
                raise DfuError(DfuStage.UPLOAD, str(e)) from e

            _stage(DfuStage.MARK)
            states_response = await client.request(ImageStatesRead())
            if error(states_response):
                raise DfuError(DfuStage.MARK, f"could not read image state: {states_response}")
            target = next(
                (im for im in states_response.images if not im.active and im.hash), None
            )
            if target is None:
                raise DfuError(DfuStage.MARK, "no staged image found after upload")
            mark_response = await client.request(ImageStatesWrite(hash=target.hash, confirm=False))
            if error(mark_response):
                raise DfuError(DfuStage.MARK, f"device rejected the staged image: {mark_response}")

            _stage(DfuStage.RESET)
            await client.request(ResetWrite())

            _stage(DfuStage.DONE)
            return target.version
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    async def _enter_recovery(self, client: SMPClient, stage: Callable[[str], None]) -> None:
        """Reset the band (open on `client`) into the loader's USB recovery
        and wait for that port to appear."""
        if find_recovery_ports():
            # The new port could not be told from the one already there.
            raise DfuError(
                DfuStage.RECOVERY,
                "another band is already waiting in recovery; update or unplug it first",
            )
        stage(DfuStage.RECOVERY)
        try:
            # The firmware's reset hook disarms the PMIC watchdog (the loader
            # cannot feed it) and refuses the reset if it cannot.
            response = await client.request(ResetWrite(boot_mode=1))
        except Exception as e:
            raise DfuError(DfuStage.RECOVERY, f"reset into recovery failed: {e}") from e
        if error(response):
            raise DfuError(DfuStage.RECOVERY, f"device refused to enter recovery: {response}")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _RECOVERY_APPEAR_TIMEOUT
        while loop.time() < deadline:
            if find_recovery_ports():
                return
            await asyncio.sleep(0.25)
        raise DfuError(
            DfuStage.RECOVERY,
            f"the band did not reappear as {RECOVERY_PRODUCT!r} within {_RECOVERY_APPEAR_TIMEOUT:.0f} s",
        )

    async def update_in_recovery(
        self,
        image: bytes,
        *,
        on_progress: Optional[OnProgressCallback] = None,
        on_stage: Optional[OnStageCallback] = None,
    ) -> str:
        """Upload `image` to a band waiting in the single-slot loader's USB
        recovery and boot it. Also the way to resume an interrupted update:
        the band then has no working app and stays in recovery.

        The upload overwrites the running image in place (image 0), so from
        the first chunk until a valid last chunk the band has no app. The
        loader checks the signature and its map marker before booting; a
        wrong or incomplete image leaves the band in recovery. Exactly one
        band may be in recovery. Returns the uploaded image's version."""

        def _stage(stage: str) -> None:
            if on_stage is not None:
                on_stage(stage)

        try:
            version = image_version(image)
            record = image_compat(image)
        except ValueError as e:
            raise DfuError(DfuStage.CHECK, str(e)) from e
        if not is_single_slot_image(record):
            # The loader would refuse to boot it and stay in recovery; say so now.
            raise DfuError(
                DfuStage.CHECK,
                f"this image is not built for the single-slot bootloader (map={SINGLE_SLOT_MAP})",
            )

        _stage(DfuStage.CONNECT)
        port = None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _RECOVERY_APPEAR_TIMEOUT
        while port is None and loop.time() < deadline:
            ports = find_recovery_ports()
            if len(ports) > 1:
                raise DfuError(DfuStage.CONNECT, f"{len(ports)} bands are in recovery; leave only one plugged in")
            # A freshly enumerated port can take a moment to answer.
            if ports and await _is_smp_port(ports[0], _make_loader_transport):
                port = ports[0]
            else:
                await asyncio.sleep(0.5)
        if port is None:
            raise DfuError(DfuStage.CONNECT, f"no band answering in recovery ({RECOVERY_PRODUCT!r})")

        client = SMPClient(_make_loader_transport(), port)
        try:
            await client.connect()
        except Exception as e:
            raise DfuError(DfuStage.CONNECT, str(e)) from e
        try:
            _stage(DfuStage.UPLOAD)
            total = len(image)
            if on_progress is not None:
                on_progress(0, total)
            try:
                async for offset in client.upload(
                    image, slot=0, first_timeout_s=_FIRST_CHUNK_TIMEOUT, use_sha=False
                ):
                    if on_progress is not None:
                        on_progress(offset, total)
            except Exception as e:
                raise DfuError(
                    DfuStage.UPLOAD,
                    f"{e} -- the band stays in recovery; run the update again to retry",
                ) from e

            _stage(DfuStage.RESET)
            await client.request(ResetWrite())

            _stage(DfuStage.DONE)
            return version
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
