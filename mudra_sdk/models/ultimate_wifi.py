"""Mudra Ultimate on-board Wi-Fi (WM02E / nRF7002): wire protocol and parsers.

Mirrors the mudra_ultimate firmware branch ``test/final-wifi`` (not yet in a
release): its ``docs/wifi.md``, the CDC rows in ``docs/usb-cdc.md`` and the
BLE ``0xB0`` section in ``docs/ble.md``. The firmware owns this protocol;
change it there first.

Kept in Python rather than the native command tables so it can be tried
without a native-library rebuild. It is Ultimate-only: Mudra Pro has no
Wi-Fi, and a matching byte on Pro would be a coincidence.

USB (CDC CONFIG port) commands and their replies::

    WIFI?          -> WIFI state=<..> reason=<..> board=<V1|V2|none> src=<..>
                      ssid="<..>" sec=<open|wpa2|wpa3|-> ip=<a.b.c.d|->
                      rssi=<dBm|?> stored="<..>" reconnects=<n> attempts=<n>
                      err=<errno>
    WIFI_SET <open|wpa2|wpa3> <0|1> <ssid> [<passphrase>]
                   -> WIFI_SET OK | WIFI_SET ERROR <len|security|busy|no_board|args>
    WIFI_ON / WIFI_OFF -> WIFI_ON OK | WIFI_ON ERROR no_board
    WIFI_CLEAR     -> WIFI_CLEAR OK
    WIFI_BOARD?    -> WIFI_BOARD board=<V1|V2|none> src=<record|eeprom|none>
                      eeprom=<AT24C01D|AT24C32D|unknown> mismatch=<0|1>
    WIFI_MODULE?   -> WIFI_MODULE rev=<a.b.c> | WIFI_MODULE N/A | ... ERROR ..
    WIFI_MODULE <a.b.c> -> WIFI_MODULE OK | WIFI_MODULE ERROR ..
    WIFI_IRQ?      -> WIFI_IRQ src=<poll|int|none> pin=P<p>.<nn> armed=<0|1>
                      level=<n> arms=<n> samples=<n> fires=<n> refires=<n>
    (push)         WIFI_EVT state=<..> reason=<..> ip=<..>

BLE CONFIG opcode ``0xB0``::

    [0xB0, 0x00, sec, save, ssid_len, ssid.., psk_len, psk..] SET   -> status
    [0xB0, 0x01]                                            STATE -> state frame
    [0xB0, 0x02]                                            CLEAR -> status
    [0xB0, 0x03, on]                                        POWER -> status

    state frame: [0xF0, 0xB0, 0x01, state, reason, src, rssi(int8, 0x7F =
    unknown), ip[4], ssid_len, ssid..], also pushed on every state change.
    SET and CLEAR need an encrypted, bonded LE Secure Connections link
    (status 0x0D otherwise); the SSID is sent only over such a link.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional

# ---- BLE ----------------------------------------------------------------- #

BT_CMD_WIFI = 0xB0
BT_WIFI_SET = 0x00
BT_WIFI_STATE = 0x01
BT_WIFI_CLEAR = 0x02
BT_WIFI_POWER = 0x03

BT_STATUS_ERR_WIFI_SECURITY = 0x0C
BT_STATUS_ERR_INSECURE_LINK = 0x0D

RSSI_UNKNOWN = 0x7F

# ---- USB CONFIG ---------------------------------------------------------- #

CMD_WIFI_QUERY = "WIFI?"
CMD_WIFI_SET = "WIFI_SET"
CMD_WIFI_ON = "WIFI_ON"
CMD_WIFI_OFF = "WIFI_OFF"
CMD_WIFI_CLEAR = "WIFI_CLEAR"
CMD_WIFI_BOARD_QUERY = "WIFI_BOARD?"
CMD_WIFI_MODULE_QUERY = "WIFI_MODULE?"
CMD_WIFI_MODULE = "WIFI_MODULE"
CMD_WIFI_IRQ_QUERY = "WIFI_IRQ?"

SSID_MAX = 32
PSK_MIN = 8
PSK_MAX = 63


class WifiSecurity(Enum):
    """Network security (``sec`` byte / WIFI_SET's first argument)."""
    OPEN = 0
    WPA2 = 1   # WPA2-Personal (PSK)
    WPA3 = 2   # WPA3-Personal (SAE)

    @property
    def token(self) -> str:
        return self.name.lower()


# Order matters: the BLE state frame carries these as their index.
WIFI_STATES = ("no_board", "off", "starting", "hw_fault", "listening", "no_creds",
               "connecting", "connected", "retry", "auth_fail")
WIFI_REASONS = ("none", "auth_fail", "no_network", "timeout", "failed", "link_lost")
WIFI_SOURCES = ("none", "usb", "ble", "stored")


class WifiSetResult(Enum):
    """Outcome of a credential request (requirement CRD-6). ``OK`` means
    accepted; whether the band then connects arrives as a status update."""
    OK = "ok"
    LENGTH = "len"
    SECURITY = "security"
    BUSY = "busy"                    # USB already set this boot's network
    NO_BOARD = "no_board"            # no Wi-Fi board fitted / selected
    INSECURE_LINK = "insecure_link"  # BLE: needs an encrypted, bonded LESC link
    ARGS = "args"
    USB_ONLY = "usb_only"            # sent over the Wi-Fi link: the band takes it over USB/BLE only
    NO_REPLY = "no_reply"
    ERROR = "error"


@dataclass
class WifiStatus:
    """The band's Wi-Fi state, from ``WIFI?``, a ``WIFI_EVT`` push or the BLE
    state frame. Fields a source does not carry stay ``None``."""
    state: str
    reason: str = "none"
    ip: Optional[str] = None
    board: Optional[str] = None
    src: Optional[str] = None
    ssid: Optional[str] = None
    sec: Optional[str] = None
    rssi: Optional[int] = None
    stored_ssid: Optional[str] = None
    reconnects: Optional[int] = None
    start_attempts: Optional[int] = None
    start_err: Optional[int] = None

    @property
    def connected(self) -> bool:
        return self.state == "connected"

    @staticmethod
    def parse_line(line: str) -> Optional["WifiStatus"]:
        """``WIFI ...`` (the full query reply) or ``WIFI_EVT ...`` (a push)."""
        line = line.strip()
        if not (line.startswith("WIFI ") or line.startswith("WIFI_EVT ")):
            return None
        kv = parse_kv(line.split(" ", 1)[1])
        if "state" not in kv:
            return None

        def opt_int(key: str) -> Optional[int]:
            try:
                return int(kv[key])
            except (KeyError, ValueError):
                return None

        ip = kv.get("ip")
        return WifiStatus(
            state=kv["state"],
            reason=kv.get("reason", "none"),
            ip=None if ip in (None, "-") else ip,
            board=kv.get("board"),
            src=kv.get("src"),
            ssid=kv.get("ssid"),
            sec=None if kv.get("sec") in (None, "-") else kv.get("sec"),
            rssi=opt_int("rssi"),
            stored_ssid=kv.get("stored"),
            reconnects=opt_int("reconnects"),
            start_attempts=opt_int("attempts"),
            start_err=opt_int("err"),
        )

    @staticmethod
    def parse_frame(frame: bytes) -> Optional["WifiStatus"]:
        """BLE ``[0xF0, 0xB0, 0x01, state, reason, src, rssi, ip[4], ssid_len,
        ssid..]``."""
        if len(frame) < 12 or frame[1] != BT_CMD_WIFI or frame[2] != BT_WIFI_STATE:
            return None
        state, reason, src, rssi = frame[3], frame[4], frame[5], frame[6]
        ip = frame[7:11]
        ssid_len = frame[11]
        ssid = frame[12:12 + ssid_len].decode("utf-8", errors="replace")

        def name(table, i):
            return table[i] if i < len(table) else f"?{i}"

        return WifiStatus(
            state=name(WIFI_STATES, state),
            reason=name(WIFI_REASONS, reason),
            src=name(WIFI_SOURCES, src),
            ip=None if ip == b"\x00\x00\x00\x00" else ".".join(str(b) for b in ip),
            rssi=None if rssi == RSSI_UNKNOWN else (rssi - 256 if rssi > 127 else rssi),
            ssid=ssid if ssid_len else None,
        )


@dataclass
class WifiBoardInfo:
    """``WIFI_BOARD?``: the board this boot selected (USB only)."""
    board: str
    source: str
    eeprom: str
    mismatch: bool

    @staticmethod
    def parse_line(line: str) -> Optional["WifiBoardInfo"]:
        if not line.startswith("WIFI_BOARD "):
            return None
        kv = parse_kv(line.split(" ", 1)[1])
        if "board" not in kv:
            return None
        return WifiBoardInfo(kv["board"], kv.get("src", "?"), kv.get("eeprom", "?"),
                             kv.get("mismatch") == "1")


@dataclass
class WifiIrqInfo:
    """``WIFI_IRQ?``: the DATA_READY line as the nRF70 driver sees it (USB
    only). Counters are monotonic since boot."""
    src: str
    pin: str
    armed: bool
    level: int
    arms: int
    samples: int
    fires: int
    refires: int

    @staticmethod
    def parse_line(line: str) -> Optional["WifiIrqInfo"]:
        if not line.startswith("WIFI_IRQ "):
            return None
        kv = parse_kv(line.split(" ", 1)[1])
        try:
            return WifiIrqInfo(kv["src"], kv["pin"], kv["armed"] == "1", int(kv["level"]),
                               int(kv["arms"]), int(kv["samples"]), int(kv["fires"]),
                               int(kv["refires"]))
        except (KeyError, ValueError):
            return None


_KV_RE = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')


def _unescape(value: str) -> str:
    """Undo the firmware's SSID quoting: \\" \\\\ and \\xNN."""
    body = value[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            n = body[i + 1]
            if n == "x" and i + 3 < len(body):
                out.append(int(body[i + 2:i + 4], 16))
                i += 4
                continue
            out += n.encode("utf-8")
            i += 2
            continue
        out += c.encode("utf-8")
        i += 1
    return out.decode("utf-8", errors="replace")


def parse_kv(text: str) -> Dict[str, str]:
    """``key=value`` tokens; a quoted value may hold spaces and escapes."""
    out = {}
    for key, value in _KV_RE.findall(text):
        out[key] = _unescape(value) if value.startswith('"') else value
    return out


def quote(value: str) -> str:
    """Quote one WIFI_SET argument the way the firmware's tokenizer reads it."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def validate(ssid: str, passphrase: str, security: WifiSecurity) -> Optional[WifiSetResult]:
    """The firmware's own length rules, checked before anything is sent."""
    ssid_b = ssid.encode("utf-8")
    if not 1 <= len(ssid_b) <= SSID_MAX:
        return WifiSetResult.LENGTH
    if security == WifiSecurity.OPEN:
        return None if passphrase == "" else WifiSetResult.LENGTH
    return None if PSK_MIN <= len(passphrase.encode("utf-8")) <= PSK_MAX else WifiSetResult.LENGTH


def set_command_line(ssid: str, passphrase: str, security: WifiSecurity, save: bool) -> str:
    """``WIFI_SET <sec> <save> "<ssid>" ["<passphrase>"]``."""
    line = f"{CMD_WIFI_SET} {security.token} {1 if save else 0} {quote(ssid)}"
    if passphrase:
        line += " " + quote(passphrase)
    return line


def set_frame(ssid: str, passphrase: str, security: WifiSecurity, save: bool) -> bytes:
    """BLE ``[0xB0, 0x00, sec, save, ssid_len, ssid.., psk_len, psk..]``."""
    s, p = ssid.encode("utf-8"), passphrase.encode("utf-8")
    return bytes([BT_CMD_WIFI, BT_WIFI_SET, security.value, 1 if save else 0, len(s)]) + s + \
        bytes([len(p)]) + p


def set_result_from_line(line: str) -> WifiSetResult:
    if not line:
        return WifiSetResult.NO_REPLY
    if line.endswith(" OK"):
        return WifiSetResult.OK
    reason = line.split()[-1]
    for r in WifiSetResult:
        if r.value == reason:
            return r
    return WifiSetResult.ERROR


def set_result_from_status(status: int) -> WifiSetResult:
    return {
        0x00: WifiSetResult.OK,
        0x02: WifiSetResult.LENGTH,
        0x03: WifiSetResult.BUSY,
        0x05: WifiSetResult.NO_BOARD,
        BT_STATUS_ERR_WIFI_SECURITY: WifiSetResult.SECURITY,
        BT_STATUS_ERR_INSECURE_LINK: WifiSetResult.INSECURE_LINK,
    }.get(status, WifiSetResult.ERROR)
