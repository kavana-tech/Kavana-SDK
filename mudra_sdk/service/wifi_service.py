"""Wi-Fi (UDP) transport for Mudra Ultimate's on-board Wi-Fi, mirroring
`CdcService`'s shape. Protocol: :mod:`mudra_sdk.models.ultimate_wifi_link`;
band side: ``wifi_udp.c`` on mudra_ultimate's ``test/final-wifi`` branch.
Ported from the SDK's ``feature/ultimate-wifi-1.1.0`` branch. Not yet
verified on a band: no band with a working Wi-Fi module has run it.

Data goes to the owner's IP at UDP **5000** whatever port the commands came
from, so this service binds 5000 and sends its commands from that socket.
The band sends no unsolicited status lines over Wi-Fi; `MudraDevice`
re-queries a sensor's status after changing it.

Only one program on a PC can hold UDP 5000, so close other Mudra Wi-Fi tools
first.
"""

import asyncio
import secrets
import socket
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import mudra_sdk.models.ultimate_wifi_link as uwp
from mudra_sdk.models.ultimate_wifi_link import WifiLinkStats
from mudra_sdk.models.wifi_device import WifiDevice
from .cdc_service import dispatch_config_line, reply_line
from ..models.callbacks import CdcServiceDelegate
from ..logging_config import get_logger

logger = get_logger(__name__)

# Per command: up to _ATTEMPTS sends, _REPLY_TIMEOUT / _ATTEMPTS apart. A slow
# command (a synchronous IMU enable takes up to 1 s on the band) is answered
# to the first send; the resend is answered from the band's reply cache.
_REPLY_TIMEOUT = 2.4
_ATTEMPTS = 3
# How long to wait for the next datagram of a reply that may continue.
_CONTINUATION_WAIT = 0.3
# Keepalive: a 1-byte datagram this often keeps the 35 s lease; every
# _STATUS_EVERY-th tick a WIFI_STATUS? also checks that this host still owns
# the session (it ends on lease expiry, or another host's CONNECT force).
_KEEPALIVE_INTERVAL = 5.0
_STATUS_EVERY = 3
_STATUS_MISSES = 2
# Session states in which a host owns the band (WIFI_STATUS? state=).
_SESSION_STATES = ("connected", "streaming")
_RCVBUF = 4 * 1024 * 1024


def _device_name(ip: str) -> str:
    return f"Mudra Ultimate (Wi-Fi) {ip}"


def _local_ip_towards(ip: str, port: int) -> Optional[str]:
    """This host's source address for packets to `ip` -- the owner address
    the band reports in WIFI_STATUS?. No packet is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((ip, port))
            return s.getsockname()[0]
    except OSError:
        return None


@dataclass
class _PendingReply:
    """Reply datagrams for one command. Queries are resent under a fresh tag
    (they're never cached, so a resend runs again), so one command can own
    several tags; the first tag that gets a datagram answers it."""

    event: asyncio.Event = field(default_factory=asyncio.Event)
    tags: List[str] = field(default_factory=list)
    chunks: Dict[str, List[Tuple[int, str]]] = field(default_factory=dict)
    answer_tag: Optional[str] = None

    def add(self, tag: str, size: int, text: str) -> None:
        if self.answer_tag is None:
            self.answer_tag = tag
        if tag == self.answer_tag:
            self.chunks.setdefault(tag, []).append((size, text))
            self.event.set()

    def lines(self) -> List[str]:
        text = "".join(t for _, t in self.chunks.get(self.answer_tag, []))
        return [line.strip() for line in text.splitlines() if line.strip()]

    def last_size(self) -> int:
        chunks = self.chunks.get(self.answer_tag) or [(0, "")]
        return chunks[-1][0]


@dataclass
class _WifiConnection:
    device: WifiDevice
    peer: Tuple[str, int]
    local_ip: Optional[str] = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: Dict[str, _PendingReply] = field(default_factory=dict)
    stats: WifiLinkStats = field(default_factory=WifiLinkStats)
    keepalive_task: Optional[asyncio.Task] = None
    last_heard: float = field(default_factory=time.monotonic)


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, on_datagram):
        self._on_datagram = on_datagram

    def datagram_received(self, data, addr):
        self._on_datagram(data, addr)

    def error_received(self, exc):
        logger.debug(f"Wi-Fi socket error: {exc}")


class WifiService:
    _instance = None
    _delegate: Optional[CdcServiceDelegate] = None

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, delegate: CdcServiceDelegate):
        if not hasattr(self, "_initialized"):
            self._delegate = delegate
            self._discovered_devices: Dict[str, WifiDevice] = {}
            self._connections: Dict[str, _WifiConnection] = {}
            self._by_ip: Dict[str, str] = {}
            self._connect_options: Dict[str, Tuple[Optional[str], bool]] = {}
            self._transport: Optional[asyncio.DatagramTransport] = None
            self._beacon_transport: Optional[asyncio.DatagramTransport] = None
            self._initialized = True

    ### ----------------------- Discovery ----------------------- ###

    @property
    def is_scanning(self) -> bool:
        return self._beacon_transport is not None

    async def scan(self) -> None:
        """Listen for ``MUDRA_HELLO`` beacons on UDP 5001. A band beacons only
        while it is on the network and not streaming, so one already
        streaming to another host stays silent; :meth:`probe` finds a band by
        IP instead. Raises ``OSError`` if UDP 5001 can't be bound."""
        if self.is_scanning:
            return
        logger.info("Starting Wi-Fi scan")
        self._discovered_devices.clear()
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            sock.bind(("", uwp.WIFI_BEACON_PORT))
        except OSError:
            sock.close()
            raise
        self._beacon_transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self._on_beacon), sock=sock
        )

    async def stop_scanning(self) -> None:
        if self._beacon_transport is None:
            return
        logger.info("Stopping Wi-Fi scan")
        self._beacon_transport.close()
        self._beacon_transport = None

    def _on_beacon(self, data: bytes, addr) -> None:
        beacon = uwp.HelloBeacon.parse(data.decode("ascii", errors="replace"))
        if beacon is None:
            return
        ip = beacon.ip or addr[0]
        serial = beacon.usb_serial or ip
        self._announce(WifiDevice(
            address=f"wifi:{serial}",
            name=_device_name(ip),
            ip=ip,
            serial_number=beacon.usb_serial,
            state=beacon.state,
            owner=beacon.owner,
            keyed=beacon.keyed,
            battery=beacon.battery,
        ))

    def _announce(self, device: WifiDevice) -> None:
        if self._discovered_devices.get(device.address) != device:
            self._discovered_devices[device.address] = device
            if self._delegate:
                self._delegate.on_device_discovered(device)

    async def probe(self, ip: str, port: int = uwp.WIFI_COMMAND_PORT, timeout: float = _REPLY_TIMEOUT) -> Optional[WifiDevice]:
        """Find a band by IP without hearing its beacon (another subnet, a
        firewall, or a band already streaming): ask it ``DEVICE_INFO?`` and
        ``WIFI_STATUS?`` from a throwaway socket -- queries are answered to
        any host. Announces and returns the device, or ``None`` if nothing
        answered as a Mudra."""
        loop = asyncio.get_running_loop()
        replies: Dict[str, asyncio.Future] = {}

        def on_datagram(data, _addr):
            tagged = uwp.split_tagged(data)
            if tagged is None:
                return
            fut = replies.get(tagged[0])
            if fut is not None and not fut.done():
                fut.set_result(tagged[1])

        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(on_datagram), local_addr=("0.0.0.0", 0)
        )
        try:
            async def ask(command: str) -> str:
                for _ in range(_ATTEMPTS):
                    tag = "@" + secrets.token_hex(4)
                    fut = loop.create_future()
                    replies[tag] = fut
                    transport.sendto(f"{tag} {command}\n".encode("ascii"), (ip, port))
                    try:
                        text = await asyncio.wait_for(fut, timeout / _ATTEMPTS)
                        return text.splitlines()[0].strip() if text.strip() else ""
                    except asyncio.TimeoutError:
                        continue
                return ""

            info = await ask("DEVICE_INFO?")
            if not info.startswith("DEVICE_INFO "):
                return None
            status = uwp.WifiLinkStatus.parse(await ask(uwp.CMD_WIFI_STATUS_QUERY))
        finally:
            transport.close()
        serial = uwp.parse_fields(info).get("usb_sn") or None
        device = WifiDevice(
            address=f"wifi:{serial or ip}",
            name=_device_name(ip),
            ip=ip,
            port=port,
            serial_number=serial,
            state=status.state if status else None,
            owner=status.owner if status else None,
            keyed=False,
            battery=None,
        )
        self._announce(device)
        return device

    def set_connect_options(self, device: WifiDevice, key_hex: Optional[str], takeover: bool = False) -> None:
        """What the next :meth:`connect` to `device` sends with ``CONNECT``:
        the band's control key (16 hex characters, read over USB with
        ``WIFI_KEY?``; required by a keyed band, ``key=1`` in its beacon) and
        whether to take the session over from another host (``force``,
        which the band accepts only with the right key)."""
        if key_hex is not None:
            key_hex = key_hex.strip().lower()
            if len(key_hex) != 16 or any(c not in "0123456789abcdef" for c in key_hex):
                raise ValueError("the Wi-Fi key is 16 hex characters")
        if key_hex or takeover:
            self._connect_options[device.address] = (key_hex or None, takeover)
        else:
            self._connect_options.pop(device.address, None)

    ### ----------------------- Connection ----------------------- ###

    async def _ensure_socket(self) -> None:
        if self._transport is not None:
            return
        loop = asyncio.get_running_loop()
        for attempt in range(3):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _RCVBUF)
            except OSError:
                pass
            try:
                sock.bind(("", uwp.WIFI_COMMAND_PORT))
                break
            except OSError as e:
                sock.close()
                if attempt < 2:
                    # Our own socket from a connection that just ended is
                    # closed by the loop on its next iteration.
                    await asyncio.sleep(0.05)
                    continue
                raise RuntimeError(
                    f"UDP port {uwp.WIFI_COMMAND_PORT} is in use ({e}); close other Mudra Wi-Fi tools first"
                ) from e
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _Protocol(self._on_datagram), sock=sock
        )

    def _close_socket_if_idle(self) -> None:
        if not self._connections and self._transport is not None:
            self._transport.close()
            self._transport = None

    async def connect(self, device: WifiDevice) -> None:
        address = device.address
        if address in self._connections:
            logger.warning(f"Wi-Fi device {address} is already connected")
            return
        if self._delegate:
            self._delegate.on_mudra_device_connecting(device)

        try:
            await self._ensure_socket()
        except Exception as e:  # noqa: BLE001 -- reported to the delegate
            logger.error(f"Failed to connect to Wi-Fi device {address}: {e}")
            if self._delegate:
                self._delegate.on_mudra_device_connection_failed(device, str(e))
            return

        conn = _WifiConnection(
            device=device,
            peer=(device.ip, device.port),
            local_ip=_local_ip_towards(device.ip, device.port),
        )
        self._connections[address] = conn
        self._by_ip[device.ip] = address

        key_hex, takeover = self._connect_options.get(address, (None, False))
        reply = await self.query(device, uwp.connect_command(key_hex, takeover), dispatch=False)
        result = uwp.ConnectReply.parse(reply)
        if result is None or not result.ok:
            error = reply or "no reply to CONNECT"
            if result is not None and result.reason == "busy":
                error = f"{reply} (another host owns the band; connect with takeover and its key)"
            elif result is not None and result.reason == "key":
                error = f"{reply} (wrong or missing Wi-Fi key)"
            logger.error(f"Failed to connect to Wi-Fi device {address}: {error}")
            self._drop(conn)
            if self._delegate:
                self._delegate.on_mudra_device_connection_failed(device, error)
            return

        conn.stats.rebase()
        conn.keepalive_task = asyncio.create_task(self._keepalive_loop(conn))
        logger.info(f"Successfully connected to Wi-Fi device {device.name} ({address})")
        if self._delegate:
            await self._delegate.on_mudra_device_connected(device)

    def _drop(self, conn: _WifiConnection) -> None:
        address = conn.device.address
        if self._connections.get(address) is conn:
            del self._connections[address]
        if self._by_ip.get(conn.device.ip) == address:
            del self._by_ip[conn.device.ip]
        if conn.keepalive_task is not None and conn.keepalive_task is not asyncio.current_task():
            conn.keepalive_task.cancel()
        for pending in conn.pending.values():
            pending.event.set()
        conn.pending.clear()
        self._close_socket_if_idle()

    def _on_connection_lost(self, conn: _WifiConnection, why: str) -> None:
        if self._connections.get(conn.device.address) is not conn:
            return
        logger.warning(f"Wi-Fi device {conn.device.ip}: {why}; treating it as disconnected")
        self._drop(conn)
        if self._delegate:
            self._delegate.on_mudra_device_disconnected(conn.device)

    async def disconnect(self, device: WifiDevice) -> None:
        conn = self._connections.get(device.address)
        if conn is None:
            logger.warning(f"Wi-Fi device {device.address} is not connected")
            return
        if self._delegate:
            self._delegate.on_mudra_device_disconnecting(device)
        try:
            await self.query(device, uwp.CMD_DISCONNECT, dispatch=False)
        except Exception as e:  # noqa: BLE001 -- the band's lease ends it anyway
            logger.warning(f"DISCONNECT to {device.ip} failed: {e}")
        self._drop(conn)
        logger.info(f"Successfully disconnected from Wi-Fi device {device.name} ({device.address})")
        if self._delegate:
            self._delegate.on_mudra_device_disconnected(device)

    async def disconnect_all(self) -> None:
        for conn in list(self._connections.values()):
            await self.disconnect(conn.device)

    def is_connected(self, device: WifiDevice) -> bool:
        return device.address in self._connections

    def get_connected_devices(self) -> List[WifiDevice]:
        return [conn.device for conn in self._connections.values()]

    def link_stats(self, device: WifiDevice) -> Optional[WifiLinkStats]:
        conn = self._connections.get(device.address)
        return conn.stats if conn else None

    async def _keepalive_loop(self, conn: _WifiConnection) -> None:
        tick = 0
        misses = 0
        try:
            while True:
                await asyncio.sleep(_KEEPALIVE_INTERVAL)
                if self._transport is None:
                    return
                # Sample data from the band doesn't renew the lease -- only a
                # datagram *from* the owner does.
                self._transport.sendto(b"\0", conn.peer)
                tick += 1
                if tick % _STATUS_EVERY:
                    continue
                status = uwp.WifiLinkStatus.parse(
                    await self.query(conn.device, uwp.CMD_WIFI_STATUS_QUERY, until="WIFI_STATUS ", dispatch=False)
                )
                if status is None:
                    misses += 1
                    if misses >= _STATUS_MISSES:
                        self._on_connection_lost(conn, "stopped answering")
                        return
                    continue
                misses = 0
                if status.state not in _SESSION_STATES:
                    self._on_connection_lost(conn, f"session ended (state={status.state})")
                    return
                if conn.local_ip and status.owner and status.owner != conn.local_ip:
                    self._on_connection_lost(conn, f"session taken over by {status.owner}")
                    return
        except asyncio.CancelledError:
            pass

    ### ------------------------- Commands ------------------------- ###

    async def send_command(self, device: WifiDevice, command: str) -> None:
        await self.query(device, command)

    async def query(
        self,
        device: WifiDevice,
        command: str,
        settle: float = 0.0,
        until: Optional[str] = None,
        timeout: float = _REPLY_TIMEOUT,
        dispatch: bool = True,
    ) -> str:
        """Send one CONFIG-grammar command over UDP and return its reply line
        (``""`` if none came within `timeout`). Same contract as
        `CdcService.query`: every reply line is also classified into the
        typed delegate events (unless `dispatch` is false), and `until`
        picks the line with that prefix."""
        del settle  # UDP replies are whole datagrams; nothing to wait out
        lines = await self.query_lines(device, command, timeout=timeout, dispatch=dispatch)
        if until is not None:
            return next((line for line in lines if line.startswith(until)), "")
        return reply_line(lines, command)

    async def query_lines(
        self,
        device: WifiDevice,
        command: str,
        timeout: float = _REPLY_TIMEOUT,
        dispatch: bool = True,
    ) -> List[str]:
        """Like :meth:`query`, returning every reply line (a multi-line
        reply such as ``WIFI_LOG?`` can span several datagrams)."""
        conn = self._connections.get(device.address)
        if conn is None or self._transport is None:
            logger.warning(f"Wi-Fi device {device.address} is not connected")
            return []
        if len(f"@{'0' * 8} {command}\n".encode("ascii", errors="replace")) > uwp.WIFI_COMMAND_MAX:
            raise ValueError(f"command too long for one Wi-Fi datagram (max {uwp.WIFI_COMMAND_MAX} bytes with its tag)")
        packet_text = command.encode("ascii")
        query = uwp.is_query(command)
        pending = _PendingReply()
        async with conn.lock:
            tag = "@" + secrets.token_hex(4)
            try:
                for attempt in range(_ATTEMPTS):
                    if self._transport is None or self._connections.get(device.address) is not conn:
                        return []
                    if attempt and query:
                        # Not cached by the band: a resend runs again, so give
                        # it a tag of its own instead of mixing two answers.
                        tag = "@" + secrets.token_hex(4)
                    if tag not in pending.tags:
                        pending.tags.append(tag)
                        conn.pending[tag] = pending
                    logger.debug(f"Sending Wi-Fi command to {device.ip}: {uwp.redact(command)}")
                    self._transport.sendto(tag.encode("ascii") + b" " + packet_text + b"\n", conn.peer)
                    try:
                        await asyncio.wait_for(pending.event.wait(), timeout / _ATTEMPTS)
                    except asyncio.TimeoutError:
                        continue
                    break
                while pending.answer_tag is not None and uwp.reply_may_continue(pending.last_size()):
                    pending.event.clear()
                    try:
                        await asyncio.wait_for(pending.event.wait(), _CONTINUATION_WAIT)
                    except asyncio.TimeoutError:
                        break
            finally:
                for t in pending.tags:
                    conn.pending.pop(t, None)
        lines = pending.lines()
        if not lines:
            logger.debug(f"No Wi-Fi reply from {device.ip} to {uwp.redact(command)}")
        if command.split()[:1] == [uwp.CMD_START] and uwp.start_accepted(reply_line(lines, command)):
            # The band discards datagrams queued at STOP, which already took
            # sequence numbers: re-take the baseline.
            conn.stats.rebase()
        if dispatch:
            for line in lines:
                dispatch_config_line(self._delegate, device, line, command)
        return lines

    async def ping(self, device: WifiDevice) -> bool:
        """Round-trip probe via ``CDC?`` (the band answers it over UDP too)."""
        reply = await self.query(device, "CDC?", dispatch=False)
        ok = reply == "CONFIG"
        if ok and self._delegate:
            self._delegate.on_ping_response_received(device.address)
        return ok

    ### ------------------------- Receive ------------------------- ###

    def _on_datagram(self, data: bytes, addr) -> None:
        address = self._by_ip.get(addr[0])
        conn = self._connections.get(address) if address else None
        if conn is None:
            return
        conn.last_heard = time.monotonic()
        # Structure first: PPG_H's sensor id 0x40 is also "@", the tag marker.
        datagram = uwp.parse_data_datagram(data)
        if datagram is not None:
            if conn.stats.feed(datagram.sensor_id, datagram.seq) and self._delegate:
                self._delegate.on_data_received(conn.device.address, datagram.section)
            return
        tagged = uwp.split_tagged(data)
        if tagged is not None:
            pending = conn.pending.get(tagged[0])
            if pending is not None:
                pending.add(tagged[0], len(data), tagged[1])
            else:
                logger.debug(f"Late or unknown Wi-Fi reply from {addr[0]}: {tagged[1].strip()!r}")
            return
        # Untagged text (no command of ours is untagged): classify it like a
        # CONFIG-port line.
        for line in data.decode("ascii", errors="replace").splitlines():
            if line.strip():
                dispatch_config_line(self._delegate, conn.device, line.strip())
