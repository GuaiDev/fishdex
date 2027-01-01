"""Capture time and GPS read from a photo's original bytes.

Must run on the bytes as uploaded: store_photo_bytes re-encodes to a JPEG with no
EXIF, so nothing is left to read afterwards. Both values are optional. A photo with
no EXIF, or with a value that fails a plausibility check, yields None for that field
and never an error. Nothing here guesses: the file's modification time is not a
capture time and is never used.
"""

import io
import re
from dataclasses import dataclass
from datetime import date

from PIL import Image

_EXIF_IFD = 0x8769
_GPS_IFD = 0x8825
_DATETIME_ORIGINAL = 0x9003
_DATETIME_DIGITIZED = 0x9004
_OFFSET_ORIGINAL = 0x9011
_OFFSET_DIGITIZED = 0x9012
_DT = re.compile(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_OFFSET = re.compile(r"^([+-])(\d{2}):(\d{2})$")
_EARLIEST_YEAR = 1990


@dataclass(frozen=True)
class PhotoMetadata:
    taken_at: str | None = None  # "YYYY-MM-DDTHH:MM:SS" plus the offset only if the file gave one
    taken_date: str | None = None  # "YYYY-MM-DD"
    utc_offset: str | None = None  # "+HH:MM"; None means unknown, never assumed UTC
    lat: float | None = None
    lng: float | None = None


def _parse_time(raw: object, offset_raw: object) -> tuple[str, str, str | None] | None:
    if not isinstance(raw, str):
        return None
    m = _DT.match(raw.strip())
    if not m:
        return None
    y, mo, d, hh, mm, ss = (int(g) for g in m.groups())
    try:
        day = date(y, mo, d)
    except ValueError:
        return None
    if not (0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60):
        return None
    if day.year < _EARLIEST_YEAR or day > date.today():
        return None
    offset = None
    if isinstance(offset_raw, str):
        om = _OFFSET.match(offset_raw.strip())
        if om and int(om.group(2)) <= 14 and int(om.group(3)) < 60:
            offset = f"{om.group(1)}{om.group(2)}:{om.group(3)}"
    local = f"{y:04d}-{mo:02d}-{d:02d}T{hh:02d}:{mm:02d}:{ss:02d}"
    return (local + (offset or ""), day.isoformat(), offset)


def _degrees(value: object, ref: object, limit: float) -> float | None:
    try:
        deg, minutes, seconds = (float(v) for v in value)  # type: ignore[union-attr]
    except (TypeError, ValueError):
        return None
    result = deg + minutes / 60 + seconds / 3600
    if ref in ("S", "W", b"S", b"W"):
        result = -result
    elif ref not in ("N", "E", b"N", b"E"):
        return None
    return result if abs(result) <= limit else None


def read_metadata(data: bytes, *, want_location: bool = False) -> PhotoMetadata:
    """Read capture time (and, only when asked, GPS) from original photo bytes.

    GPS is read only when want_location is true, so a person who has not opted in
    never has coordinates extracted at all. Never raises.
    """
    try:
        with Image.open(io.BytesIO(data)) as image:
            exif = image.getexif()
            ifd = exif.get_ifd(_EXIF_IFD) if exif else {}
            gps = exif.get_ifd(_GPS_IFD) if exif and want_location else {}
    except Exception:  # noqa: BLE001 - an unreadable tag block is "no metadata", not a failure
        return PhotoMetadata()

    parsed = _parse_time(ifd.get(_DATETIME_ORIGINAL), ifd.get(_OFFSET_ORIGINAL)) or _parse_time(
        ifd.get(_DATETIME_DIGITIZED), ifd.get(_OFFSET_DIGITIZED)
    )
    lat = lng = None
    if gps:
        lat = _degrees(gps.get(2), gps.get(1), 90)
        lng = _degrees(gps.get(4), gps.get(3), 180)
        # A camera with no fix often writes 0,0. That is "unknown", not the Gulf of Guinea.
        if lat is None or lng is None or (lat == 0 and lng == 0):
            lat = lng = None
    return PhotoMetadata(
        taken_at=parsed[0] if parsed else None,
        taken_date=parsed[1] if parsed else None,
        utc_offset=parsed[2] if parsed else None,
        lat=lat,
        lng=lng,
    )
