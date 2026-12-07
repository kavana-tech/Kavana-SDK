"""Pre-upload compatibility check for a firmware image.

Mudra Ultimate 1.1.0 moved to a new flash layout ("option-b-v1") behind a
new bootloader (``mudra-loader-2``). A firmware update never replaces the
bootloader, so the two layouts don't mix:

- a new-layout image on a band that still has the old (legacy) bootloader
  must never be uploaded -- that band needs factory programming first;
- the new bootloader installs only images that carry a version-2
  compatibility record for its own product and layout, and the running
  firmware refuses to stage an image whose ``radio`` isn't its own.

The firmware build signs that record into the image as protected TLV
``0xa9``, an ASCII ``k=v,k=v`` string such as
``v=2,product=mudra_ultimate,radio=ble,profile=customer,map=option-b-v1,...``.
The running firmware answers the SMP OS bootloader-info command with
``{"query":"loader"}`` -> ``{"loader":"<id>"}`` and ``{"query":"compat"}`` ->
``{"compat":"<record>"}``. See mudra_ultimate's ``docs/dfu.md``
("Signed compatibility record"), which asks the host for exactly this check.
Images and bands from before the record existed carry none, and the check
lets them through as before.
"""

import struct
from dataclasses import dataclass
from typing import Dict, Optional

from pydantic import ConfigDict, model_validator
from smp import header as smphdr
from smp import message as smpmsg
from smp import os_management as smpos
from smpclient.generics import error

COMPAT_TLV = 0xA9
LEGACY_LOADER = "legacy"
# Mudra Ultimate's single-slot line (1.0.4+) signs this into the same TLV
# instead of a compat record; its loader boots nothing without it.
SINGLE_SLOT_MAP = "single-1792k-s20k"
SINGLE_APP_MODE = 0  # MCUmgr bootloader-info "mode": single application slot

_IMAGE_MAGIC = 0x96F3B83D
_PROTECTED_TLV_MAGIC = 0x6908
_HEADER_LEN = 32


def parse_compat(text: str) -> Dict[str, str]:
    """``"k=v,k=v"`` -> dict. A field without ``=`` or a repeated key makes
    the whole record malformed (the bootloader refuses those too)."""
    record: Dict[str, str] = {}
    for field in text.split(","):
        key, sep, value = field.partition("=")
        if not sep or not key or key in record:
            raise ValueError(f"malformed compatibility record: {text!r}")
        record[key] = value
    return record


def image_compat(image: bytes) -> Optional[Dict[str, str]]:
    """The compatibility record signed into an MCUboot image, or None if the
    image has none. Raises ValueError for something that isn't an MCUboot
    image. Reads framing only; the device checks the signature."""
    if len(image) < _HEADER_LEN:
        raise ValueError("file is too short to be a firmware image")
    magic, _load_addr, hdr_size, prot_size, img_size = struct.unpack_from("<IIHHI", image)
    if magic != _IMAGE_MAGIC:
        raise ValueError("not a signed firmware image (bad MCUboot header magic)")
    if not prot_size:
        return None
    offset = hdr_size + img_size
    if offset + 4 > len(image):
        raise ValueError("firmware image is truncated")
    magic, size = struct.unpack_from("<HH", image, offset)
    if magic != _PROTECTED_TLV_MAGIC or size != prot_size or offset + size > len(image):
        raise ValueError("firmware image has a corrupt protected TLV area")
    cursor, end = offset + 4, offset + size
    while cursor + 4 <= end:
        tag, length = struct.unpack_from("<HH", image, cursor)
        cursor += 4
        if cursor + length > end:
            raise ValueError("firmware image has a truncated TLV")
        if tag == COMPAT_TLV:
            try:
                return parse_compat(image[cursor:cursor + length].decode("ascii"))
            except UnicodeDecodeError as exc:
                raise ValueError("firmware image's compatibility record isn't ASCII") from exc
        cursor += length
    return None


def is_single_slot_image(record: Optional[Dict[str, str]]) -> bool:
    """True if the image's 0xA9 record is the single-slot line's map marker."""
    return bool(record) and record.get("map") == SINGLE_SLOT_MAP and "v" not in record


def _record_version(record: Optional[Dict[str, str]]) -> int:
    try:
        return int(record["v"]) if record else 0
    except (KeyError, ValueError):
        return 0


@dataclass(frozen=True)
class BandInfo:
    """What the running firmware says about itself; None = didn't answer
    (firmware from before these queries, which has the legacy bootloader)."""

    loader: Optional[str] = None
    compat: Optional[Dict[str, str]] = None
    mode: Optional[int] = None  # MCUboot mode the firmware was built for; SINGLE_APP_MODE = one slot

    @property
    def has_new_loader(self) -> bool:
        return self.loader is not None and self.loader != LEGACY_LOADER


def check_compat(
    image: Optional[Dict[str, str]], band: BandInfo, product: Optional[str] = None
) -> Optional[str]:
    """Why `image` (its record) must not be uploaded to `band`, or None if
    it may. `product` is the firmware repo name the connected model expects
    (``mudra_pro`` / ``mudra_ultimate``)."""
    new_layout_image = _record_version(image) >= 2
    if image and product and image.get("product") not in (None, product):
        return f"This image is for {image['product']}, not {product}."
    single_slot_image = is_single_slot_image(image)
    if band.mode == SINGLE_APP_MODE:
        if not single_slot_image:
            return (
                "This band runs the single-slot bootloader, which boots only images built "
                f"for it (map={SINGLE_SLOT_MAP}); this image is from another firmware line."
            )
        return None
    if single_slot_image:
        return (
            f"This image needs the single-slot bootloader (map={SINGLE_SLOT_MAP}), but the "
            "band has a two-slot one, which a USB firmware update cannot replace. The band "
            "needs factory programming to take this firmware."
        )
    if not band.has_new_loader:
        if new_layout_image:
            return (
                f"This image needs the new bootloader (layout {image.get('map', '?')}), "
                "but the band still has the legacy one, which a USB firmware update "
                "cannot replace. The band needs factory programming to take this firmware."
            )
        return None
    if not new_layout_image:
        return (
            f"The band's bootloader ({band.loader}) only installs images built for its "
            "flash layout, and this image is from an older firmware line."
        )
    if band.compat is None:
        # The application always answers query=compat on a new-loader band;
        # without it, hold the image to the only line this SDK drives.
        if image.get("radio") != "ble":
            return f"This image is for radio={image.get('radio')!r}; this band takes radio='ble' images."
        return None
    for key in ("product", "map", "radio"):
        if image.get(key) != band.compat.get(key):
            return (
                f"This image has {key}={image.get(key)!r} but the band has "
                f"{key}={band.compat.get(key)!r}."
            )
    return None


class _BootloaderQueryResponse(smpmsg.ReadResponse):
    # The firmware's hook answers {"loader": ...} / {"compat": ...} with no
    # "bootloader" key, which the stock smp response model requires.
    model_config = ConfigDict(extra="allow", frozen=True)
    _GROUP_ID = smphdr.GroupId.OS_MANAGEMENT
    _COMMAND_ID = smphdr.CommandId.OSManagement.BOOTLOADER_INFO

    @model_validator(mode="before")
    @classmethod
    def _not_an_error(cls, data):
        # Leave an SMP error ({"rc": n} / {"err": ...}) to the error models.
        if isinstance(data, dict) and (data.get("rc", 0) != 0 or "err" in data):
            raise ValueError("SMP error")
        return data


class _BootloaderQuery(smpos.BootloaderInformationReadRequest):
    _Response = _BootloaderQueryResponse
    _ErrorV1 = smpos.OSManagementErrorV1
    _ErrorV2 = smpos.OSManagementErrorV2


async def _query(client, query: str, timeout_s: float) -> Optional[str]:
    try:
        response = await client.request(_BootloaderQuery(query=query), timeout_s=timeout_s)
    except Exception:
        return None  # firmware without the hook, or without the command
    if error(response):
        return None
    value = (response.model_extra or {}).get(query)
    return value if isinstance(value, str) else None


async def read_boot_mode(client, timeout_s: float = 3.0) -> Optional[int]:
    """The MCUboot mode the running firmware was built for (stock SMP
    ``{"query":"mode"}``), or None if it doesn't answer. ``SINGLE_APP_MODE``
    means one slot: the app cannot take an image, the loader's USB recovery
    does (see ``DfuService``)."""
    try:
        response = await client.request(_BootloaderQuery(query="mode"), timeout_s=timeout_s)
    except Exception:
        return None
    if error(response):
        return None
    value = (response.model_extra or {}).get("mode")
    return value if isinstance(value, int) else None


async def read_band_info(client, timeout_s: float = 3.0) -> BandInfo:
    """Ask the running firmware for its bootloader id and compatibility
    record over an open SMP client."""
    loader = await _query(client, "loader", timeout_s)
    compat_text = await _query(client, "compat", timeout_s)
    try:
        compat = parse_compat(compat_text) if compat_text else None
    except ValueError:
        compat = None
    mode = await read_boot_mode(client, timeout_s)
    return BandInfo(loader=loader, compat=compat, mode=mode)
