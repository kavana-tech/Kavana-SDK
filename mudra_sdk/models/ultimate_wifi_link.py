"""Mudra Ultimate Wi-Fi host link: the UDP protocol between a host and a band.

The band side is ``wifi_udp.c`` on mudra_ultimate's ``test/final-wifi``
branch (not a release yet): a minimal, wire-compatible subset of the
module-B line's protocol (``test/wifi-unified``), described in that repo's
``docs/wifi.md``. Ported from the SDK's ``feature/ultimate-wifi-1.1.0``
branch, keeping only the transport: the 1.1.0 provisioning commands are not
in this firmware (joining a network is ``models/ultimate_wifi.py``).

* The band beacons ``MUDRA_HELLO ip=.. usb_sn=.. peer=.. state=.. owner=..
  key=0 batt=..`` to UDP **5001** every 3 s while on the network and not
  streaming.
* Commands are the USB CONFIG grammar, one tagged line per datagram
  (``"@<tag> <CMD>\n"``, at most 286 B) to the band's UDP **5000**; replies
  carry the same tag and go to the sender. A tagged non-query repeated within
  5 s gets the cached reply instead of running again.
* ``CONNECT`` makes this host the owner (35 s lease, renewed by any datagram
  from its IP; a 1-byte datagram is a silent keepalive). ``START``/``STOP``
  open and close the stream; ``DISCONNECT`` ends the session. Changing
  commands from another host get ``ERROR not_owner owner=<ip>``; provisioning
  and identity commands get ``<CMD> ERROR usb_only``.
* Sensor data goes to the owner's IP at UDP **5000**: one USB-format section
  ``[id][len u16][payload][ts_cyc u64]`` plus a per-sensor ``seq u16``. The
  band merges consecutive USB bulks of one sensor (up to ~500 B or 100 ms).
"""

import struct
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

CMD_START = "START"
CMD_STOP = "STOP"
CMD_WIFI_STATUS_QUERY = "WIFI_STATUS?"

def parse_fields(text: str) -> Dict[str, str]:
    """``"a=1 b=x"`` -> ``{"a": "1", "b": "x"}``; tokens without ``=`` are
    skipped. Values can't contain spaces -- reply fields that may (an SSID)
    are cut out by the caller first."""
    return dict(token.split("=", 1) for token in text.split() if "=" in token)


_USB_START_OK = "Streaming started"


def start_accepted(reply: str) -> bool:
    """Whether a ``START`` reply means the stream gate opened: USB answers
    ``Streaming started``, Wi-Fi ``START OK ...``; refusals are
    ``START ERROR busy owner=<link>``, ``START ERROR retry`` (USB, also when
    the DATA port isn't open), ``START ERROR not_connected`` (Wi-Fi, no
    session) and the command queue's bare ``ERROR``."""
    if not reply:
        return False
    if reply.startswith(_USB_START_OK):
        return True
    parts = reply.split()
    return parts[:2] == ["START", "OK"]


def redact(command: str) -> str:
    """`command` for a log line: a WIFI_SET passphrase and a CONNECT key
    replaced by ``***``."""
    parts = command.split(" ")
    if parts[0] == "WIFI_SET" and len(parts) > 4:
        return " ".join(parts[:4] + ["***"])
    return " ".join("key=***" if t.startswith("key=") else t for t in parts)


def reply_ok(reply: str) -> bool:
    """True unless `reply` is empty, ``UNKNOWN`` or carries an ``ERROR``
    token (``ERROR not_owner ...``, ``SERIAL ERROR usb_only``)."""
    return bool(reply) and reply != "UNKNOWN" and "ERROR" not in reply.split()


@dataclass(frozen=True)
class WifiLinkStatus:
    """``WIFI_STATUS?`` over the Wi-Fi channel: ``WIFI_STATUS state=<ready|
    connected|streaming> owner=<ip|-> ip=<band ip> rssi=<dBm|?>``. `state`
    is ``ready`` (no session), ``connected`` (a host holds the session) or
    ``streaming``; `owner` is the session owner's IP. The SDK's keepalive
    asks for it every 15 s to confirm it still owns the session."""

    state: str
    owner: Optional[str]
    ip: Optional[str]
    rssi: Optional[int]

    @classmethod
    def parse(cls, line: str) -> Optional["WifiLinkStatus"]:
        if not line.startswith("WIFI_STATUS "):
            return None
        f = parse_fields(line)
        if "state" not in f:
            return None
        return cls(f["state"], _dash_none(f.get("owner")), _dash_none(f.get("ip")), _int(f.get("rssi")))


def _dash_none(value: Optional[str]) -> Optional[str]:
    return None if value in (None, "", "-") else value


def _int(value: Optional[str]) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def is_query(command: str) -> bool:
    """Read-only commands, as the band's Wi-Fi channel classifies them
    (wifi_udp.c handle_line): a token ending in ``?``, ``VERSION`` or
    ``HELP``. The band answers these to any host and never caches them."""
    token = command.split()[0] if command.split() else ""
    return token.endswith("?") or token in ("VERSION", "HELP")


# ---- Wi-Fi UDP host protocol (wifi_udp.c) ---------------------------------- #

# The band binds UDP 5000 (CONFIG_WIFI_EMG_UDP_PORT). Commands go to
# band:5000 and are answered to the sender's address; sensor data goes to the
# session owner's IP at 5000, so a host listens on 5000 too.
WIFI_COMMAND_PORT = 5000
# MUDRA_HELLO beacons: broadcast to 5001 every 3 s while the band is on the
# network and not streaming (WIFI_BEACON_PORT = port + 1, WIFI_BEACON_MS).
WIFI_BEACON_PORT = 5001
# A command datagram longer than this is dropped with no reply
# (WIFI_CMD_MAX 288: recvfrom reads at most 287 B and drops n >= 287).
WIFI_COMMAND_MAX = 286
# The session ends after this much silence from the owner's IP; any datagram
# renews it (WIFI_SESSION_LEASE_MS). A datagram of at most 1 byte is a
# keepalive the band doesn't answer.
WIFI_LEASE_MS = 35000
# A tagged non-query repeated within this window gets the cached reply
# instead of running again (WIFI_REPLY_CACHE_MS) -- retries reuse the tag.
WIFI_REPLY_CACHE_MS = 5000
# Reply datagrams are assembled in a WIFI_SLOT_BYTES (1429 B) buffer and the
# longest single reply line is WIFI?'s 720 B buffer, so a reply datagram
# that leaves room for one more line was the last one for its tag.
WIFI_REPLY_DATAGRAM_MAX = 1429
WIFI_REPLY_LINE_MAX = 720

CMD_CONNECT = "CONNECT"
CMD_DISCONNECT = "DISCONNECT"

# Data datagram: [sensor_id u8][len u16 LE][payload][ts_cyc u64 LE][seq u16 LE].
# Everything before seq is byte-identical to a USB DATA bulk, so it feeds the
# native parser unchanged. ts_cyc is the FIRST sample's acquisition time
# (as USB/BLE since 1.0.4): sample i is at ts + i * period.
SENSOR_IDS = frozenset({0x10, 0x20, 0x30, 0x40, 0xA0})
_SECTION_HEADER = 3
_SECTION_TS = 8
_SECTION_SEQ = 2
_SECTION_MIN = _SECTION_HEADER + _SECTION_TS + _SECTION_SEQ


@dataclass(frozen=True)
class DataDatagram:
    sensor_id: int
    section: bytes   # [id][len][payload][ts_cyc] -- a USB DATA bulk
    ts_cyc: int      # first sample's acquisition time (1 MHz GRTC)
    seq: int         # per-sensor datagram counter, wraps at 65536


def parse_data_datagram(data: bytes) -> Optional[DataDatagram]:
    """`data` as a sensor-data datagram, or ``None``.

    Classified by structure, not by its first byte alone: PPG_H's id 0x40 is
    ASCII ``@``, which also starts every tagged reply. A reply can never pass
    the length check -- its second and third bytes are printable ASCII, a
    "length" of at least 0x2020 -- so a datagram is data only when its id is
    a sensor id and ``3 + len + 8 + 2`` equals its size."""
    if len(data) <= _SECTION_MIN or data[0] not in SENSOR_IDS:
        return None
    payload_len = data[1] | (data[2] << 8)
    end = _SECTION_HEADER + payload_len + _SECTION_TS
    if payload_len == 0 or end + _SECTION_SEQ != len(data):
        return None
    (ts_cyc,) = struct.unpack_from("<Q", data, end - _SECTION_TS)
    (seq,) = struct.unpack_from("<H", data, end)
    return DataDatagram(data[0], bytes(data[:end]), ts_cyc, seq)


def split_tagged(data: bytes) -> Optional[Tuple[str, str]]:
    """A tagged reply datagram -> ``(tag, text)``; ``None`` if untagged."""
    if data[:1] != b"@":
        return None
    tag, _, text = data.decode("ascii", errors="replace").partition(" ")
    return tag, text


def reply_may_continue(datagram_len: int) -> bool:
    """Whether a reply datagram of this size may have a follow-up with the
    same tag: the band starts a new datagram only when the next line doesn't
    fit, so one with room for the longest line was the last."""
    return datagram_len + WIFI_REPLY_LINE_MAX > WIFI_REPLY_DATAGRAM_MAX


@dataclass(frozen=True)
class HelloBeacon:
    """``MUDRA_HELLO ip=<ip> usb_sn=<usb serial> peer=<ip|-> state=<s>
    owner=<ip|-> key=<0|1> batt=<pct>`` -- see :class:`WifiLinkStatus` for
    `state`. `peer` is the last host that claimed the band."""

    ip: Optional[str]
    usb_serial: Optional[str]
    peer: Optional[str]
    state: Optional[str]
    owner: Optional[str]
    keyed: bool
    battery: Optional[int]

    @classmethod
    def parse(cls, text: str) -> Optional["HelloBeacon"]:
        text = text.strip()
        if not text.startswith("MUDRA_HELLO"):
            return None
        f = parse_fields(text)
        return cls(
            ip=_dash_none(f.get("ip")),
            usb_serial=_dash_none(f.get("usb_sn")),
            peer=_dash_none(f.get("peer")),
            state=f.get("state"),
            owner=_dash_none(f.get("owner")),
            keyed=f.get("key") == "1",
            battery=_int(f.get("batt")),
        )


@dataclass(frozen=True)
class ConnectReply:
    """``CONNECT OK serial=<usb serial> ip=<band> lease_ms=<n> stream=<0|1>``
    or ``CONNECT ERROR addr|key|busy owner=<ip>``."""

    ok: bool
    reason: Optional[str] = None
    owner: Optional[str] = None
    serial: Optional[str] = None
    lease_ms: Optional[int] = None
    streaming: bool = False

    @classmethod
    def parse(cls, line: str) -> Optional["ConnectReply"]:
        parts = line.split()
        if parts[:2] == ["CONNECT", "OK"]:
            f = parse_fields(line)
            return cls(True, serial=f.get("serial"), lease_ms=_int(f.get("lease_ms")),
                       streaming=f.get("stream") == "1")
        if parts[:2] == ["CONNECT", "ERROR"]:
            return cls(False, reason=parts[2] if len(parts) > 2 else None,
                       owner=parse_fields(line).get("owner"))
        return None


def connect_command(key_hex: Optional[str] = None, takeover: bool = False) -> str:
    """``CONNECT [key=<16 hex>] [force]``. ``force`` takes a session another
    host holds; the band accepts it only with the right key (a band without
    a key refuses a forced takeover with ``CONNECT ERROR key``)."""
    parts = [CMD_CONNECT]
    if key_hex:
        parts.append(f"key={key_hex}")
    if takeover:
        parts.append("force")
    return " ".join(parts)


@dataclass
class WifiSensorLinkStats:
    """Data datagrams of one sensor, counted from the per-sensor sequence
    number. `lost` counts sequence numbers that never arrived; `late` counts
    datagrams that arrived behind a newer one (reordered or duplicated) --
    dropped, since their samples would go backwards in time. Samples the
    band dropped before sealing a datagram (``WIFI?`` ``drops=``) don't
    consume a sequence number and aren't seen here."""

    received: int = 0
    lost: int = 0
    late: int = 0

    @property
    def loss_percent(self) -> float:
        total = self.received + self.lost
        return 100.0 * self.lost / total if total else 0.0


class WifiLinkStats:
    """Per-sensor datagram counters for one Wi-Fi connection, keyed by
    :class:`~mudra_sdk.models.enums.SensorTypes` name (``"EMG"``,
    ``"H_IMU"``, ...). The band never resets its sequence numbers, and a
    ``STOP`` discards datagrams that had already taken one, so the baseline
    is re-taken on every ``CONNECT`` and ``START`` (:meth:`rebase`)."""

    _NAMES = {0x10: "EMG", 0x20: "H_IMU", 0x30: "F_IMU", 0x40: "PPG_H", 0xA0: "PPG_F"}

    def __init__(self) -> None:
        self.sensors: Dict[str, WifiSensorLinkStats] = {}
        self._next: Dict[int, int] = {}

    def rebase(self) -> None:
        """Forget the expected sequence numbers; counters are kept."""
        self._next.clear()

    def feed(self, sensor_id: int, seq: int) -> bool:
        """Count one datagram. Returns ``False`` for a late one (behind the
        newest seen), which the caller should drop."""
        stats = self.sensors.setdefault(self._NAMES.get(sensor_id, f"0x{sensor_id:02X}"), WifiSensorLinkStats())
        expected = self._next.get(sensor_id)
        if expected is not None and seq != expected:
            gap = (seq - expected) & 0xFFFF
            if gap >= 0x8000:
                stats.late += 1
                return False
            stats.lost += gap
        self._next[sensor_id] = (seq + 1) & 0xFFFF
        stats.received += 1
        return True

    def snapshot(self) -> Dict[str, WifiSensorLinkStats]:
        """A copy of the per-sensor counters."""
        return {name: WifiSensorLinkStats(s.received, s.lost, s.late) for name, s in self.sensors.items()}
