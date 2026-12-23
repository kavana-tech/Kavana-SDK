from dataclasses import dataclass
from typing import Optional

from mudra_sdk.models.enums import MudraModel
from mudra_sdk.models.ultimate_wifi_link import WIFI_COMMAND_PORT


@dataclass
class WifiDevice:
    """Wi-Fi (UDP) device identity for a Mudra Ultimate with on-board Wi-Fi
    -- the Wi-Fi counterpart of `CdcDevice`.

    The band is a Wi-Fi station on a network set with
    `MudraUltimate.set_wifi_network` (USB, or a bonded BLE link). While it
    is on the network and not streaming, it broadcasts ``MUDRA_HELLO`` to UDP
    5001 every 3 s; `WifiService` turns each beacon (or a lookup by IP) into
    one of these. `address` is ``"wifi:<usb serial>"`` -- the USB serial the
    same band has as a `CdcDevice` -- so one band keeps one address when its
    IP changes and never collides with its own USB address. `state`, `owner`,
    `keyed` and `battery` are as of the last beacon or lookup. Only Mudra
    Ultimate has Wi-Fi, so `model` is always ULTIMATE.
    """

    address: str
    name: str
    ip: str
    port: int = WIFI_COMMAND_PORT
    serial_number: Optional[str] = None
    state: Optional[str] = None
    owner: Optional[str] = None
    keyed: bool = False
    battery: Optional[int] = None
    model: MudraModel = MudraModel.ULTIMATE
