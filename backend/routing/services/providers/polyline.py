"""
HERE Flexible Polyline decoding (docs/03 3.2, docs/06 6.1).

HERE Routing API v8 returns route geometry as a *Flexible Polyline*: a lossy,
variable-length compression of ``[lat, lng]`` (optionally ``[lat, lng, third]``)
pairs. ``return=polyline`` yields this format and the coordinate precision is
carried **inside the payload header**, which is why the same decoder handles both
the historic 5-decimal and the current 6-decimal HERE geometries without a
"polyline5"/"polyline6" switch.

This is deliberately **not** the Google encoded-polyline algorithm. The two
formats share the idea of 5-bit chunks and zig-zag signs but differ in the
character set (Google uses ``?`` as its 64th character, HERE uses ``-`` and
``_``), in chunk ordering and in the presence of a header. Feeding a HERE
polyline to a Google decoder produces garbage instead of an error, so the
decoder is implemented from the published format description:

* 64 URL-safe characters ``A-Z``, ``a-z``, ``0-9``, ``-``, ``_`` (``A`` is 0).
* Values are unsigned/signed varints, least significant 5-bit chunk first, with
  ``0x20`` as the "another chunk follows" control bit.
* Header: ``[version][content]``, version 1 only. Content packs the 2D precision
  (bits 0-3), the third-dimension type (bits 4-6) and its precision (bits 7-10).
* Data: ``(lat0, lng0[, z0])`` absolute, every later tuple stores deltas.

No I/O, no Django, no provider knowledge: pure and unit-testable.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The only flexible-polyline version defined by the format.
ENCODING_VERSION = 1

#: The 64 URL-safe characters used by the encoding, in value order.
ENCODING_CHARACTERS = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)

CONTINUATION_BIT = 0x20
CHUNK_MASK = 0x1F
SIGN_BIT = 0x01

PRECISION_MASK = 0x0F
THIRD_DIMENSION_TYPE_MASK = 0x07
THIRD_DIMENSION_TYPE_SHIFT = 4
THIRD_DIMENSION_PRECISION_SHIFT = 7

#: Third-dimension type codes from the format description.
THIRD_DIMENSION_ABSENT = 0
THIRD_DIMENSION_LEVEL = 1
THIRD_DIMENSION_ALTITUDE = 2
THIRD_DIMENSION_ELEVATION = 3
THIRD_DIMENSION_RESERVED_1 = 4
THIRD_DIMENSION_RESERVED_2 = 5
THIRD_DIMENSION_CUSTOM_1 = 6
THIRD_DIMENSION_CUSTOM_2 = 7

THIRD_DIMENSION_NAMES = {
    THIRD_DIMENSION_ABSENT: "absent",
    THIRD_DIMENSION_LEVEL: "level",
    THIRD_DIMENSION_ALTITUDE: "altitude",
    THIRD_DIMENSION_ELEVATION: "elevation",
    THIRD_DIMENSION_RESERVED_1: "reserved1",
    THIRD_DIMENSION_RESERVED_2: "reserved2",
    THIRD_DIMENSION_CUSTOM_1: "custom1",
    THIRD_DIMENSION_CUSTOM_2: "custom2",
}

MAX_PRECISION = 15

#: Decoded shapes are used as WGS84 coordinates, so out-of-range values can only
#: mean a corrupt payload. Accepting them would silently poison every downstream
#: distance, so they are rejected at the boundary instead.
MIN_LATITUDE = -90.0
MAX_LATITUDE = 90.0
MIN_LONGITUDE = -180.0
MAX_LONGITUDE = 180.0


class FlexiblePolylineError(ValueError):
    """Raised when a string cannot be decoded as a HERE flexible polyline."""


def _build_decoding_table() -> tuple[int, ...]:
    """ASCII -> charset index, mirroring the published decoding table."""
    table = [-1] * 128
    for index, character in enumerate(ENCODING_CHARACTERS):
        table[ord(character)] = index
    return tuple(table)


DECODING_TABLE = _build_decoding_table()


def _character_index(character: str) -> int:
    code = ord(character)
    if code >= len(DECODING_TABLE):
        raise FlexiblePolylineError(
            f"flexible polyline contains a non-ASCII character {character!r}"
        )
    index = DECODING_TABLE[code]
    if index < 0:
        raise FlexiblePolylineError(
            f"flexible polyline contains an invalid character {character!r}"
        )
    return index


def _read_unsigned(encoded: str, index: int) -> tuple[int, int]:
    """Read one unsigned varint; returns ``(value, next_index)``."""
    value = 0
    shift = 0
    started = index
    while index < len(encoded):
        chunk = _character_index(encoded[index])
        index += 1
        # Chunks are stored least significant first.
        value |= (chunk & CHUNK_MASK) << shift
        if not chunk & CONTINUATION_BIT:
            return value, index
        shift += 5
    raise FlexiblePolylineError(
        "flexible polyline ends inside a multi-character value starting at "
        f"offset {started}"
    )


def _to_signed(raw: int) -> int:
    """Undo the zig-zag: even values are positive, odd values negative."""
    if raw & SIGN_BIT:
        return -((raw + 1) >> 1)
    return raw >> 1


def _read_signed(encoded: str, index: int) -> tuple[int, int]:
    raw, index = _read_unsigned(encoded, index)
    return _to_signed(raw), index


@dataclass(frozen=True)
class DecodedPolyline:
    """A decoded flexible polyline in ``(latitude, longitude)`` order.

    ``coordinates`` keeps the provider's vertex order and count untouched: this
    module never simplifies, re-samples or rounds a geometry. Scaling happens
    with integer arithmetic before any division, so the values are exactly the
    integers the payload carried divided by the header's precision factor.
    """

    coordinates: tuple[tuple[float, float], ...]
    precision: int
    third_dimension_type: int
    third_dimension_precision: int
    third_dimension_values: tuple[float, ...] = ()

    @property
    def vertex_count(self) -> int:
        return len(self.coordinates)

    @property
    def has_third_dimension(self) -> bool:
        return self.third_dimension_type != THIRD_DIMENSION_ABSENT

    @property
    def third_dimension_name(self) -> str:
        return THIRD_DIMENSION_NAMES.get(
            self.third_dimension_type, f"unknown({self.third_dimension_type})"
        )


def _validate_ranges(coordinates: tuple[tuple[float, float], ...]) -> None:
    for position, (latitude, longitude) in enumerate(coordinates):
        if not MIN_LATITUDE <= latitude <= MAX_LATITUDE:
            raise FlexiblePolylineError(
                f"decoded latitude {latitude} at vertex {position} is outside "
                f"[{MIN_LATITUDE}, {MAX_LATITUDE}]"
            )
        if not MIN_LONGITUDE <= longitude <= MAX_LONGITUDE:
            raise FlexiblePolylineError(
                f"decoded longitude {longitude} at vertex {position} is outside "
                f"[{MIN_LONGITUDE}, {MAX_LONGITUDE}]"
            )


def decode_polyline(encoded: object) -> DecodedPolyline:
    """Decode a HERE flexible polyline into its vertices and header metadata.

    Raises:
        FlexiblePolylineError: the input is not a string, is empty, uses an
            unknown version or character set, is truncated, has a leftover
            value that does not complete a coordinate pair, or decodes to
            coordinates outside the WGS84 range.
    """
    if not isinstance(encoded, str):
        raise FlexiblePolylineError(
            f"a flexible polyline must be a string, got {type(encoded).__name__}"
        )
    if not encoded:
        raise FlexiblePolylineError("a flexible polyline cannot be empty")

    version, index = _read_unsigned(encoded, 0)
    if version != ENCODING_VERSION:
        raise FlexiblePolylineError(
            f"unsupported flexible polyline encoding version {version}, "
            f"only version {ENCODING_VERSION} is defined"
        )

    header, index = _read_unsigned(encoded, index)
    precision = header & PRECISION_MASK
    third_dimension_type = (header >> THIRD_DIMENSION_TYPE_SHIFT) & THIRD_DIMENSION_TYPE_MASK
    third_dimension_precision = (header >> THIRD_DIMENSION_PRECISION_SHIFT) & PRECISION_MASK
    if precision > MAX_PRECISION or third_dimension_precision > MAX_PRECISION:
        # Unreachable with the bit masks above, kept so the guard survives any
        # future change to the header layout.
        raise FlexiblePolylineError("flexible polyline precision is out of range")

    group_size = 3 if third_dimension_type != THIRD_DIMENSION_ABSENT else 2
    scale = 10**precision
    third_scale = 10**third_dimension_precision

    latitudes: list[int] = []
    longitudes: list[int] = []
    third_values: list[int] = []
    latitude = 0
    longitude = 0
    third = 0
    while index < len(encoded):
        values: list[int] = []
        for _ in range(group_size):
            value, index = _read_signed(encoded, index)
            values.append(value)
        if len(values) != group_size:  # pragma: no cover - guarded by _read_signed
            raise FlexiblePolylineError(
                "flexible polyline ends with an incomplete coordinate tuple"
            )
        latitude += values[0]
        longitude += values[1]
        latitudes.append(latitude)
        longitudes.append(longitude)
        if group_size == 3:
            third += values[2]
            third_values.append(third)

    if not latitudes:
        raise FlexiblePolylineError("flexible polyline carries no coordinates")

    coordinates = tuple(
        (lat / scale, lng / scale) for lat, lng in zip(latitudes, longitudes)
    )
    _validate_ranges(coordinates)

    return DecodedPolyline(
        coordinates=coordinates,
        precision=precision,
        third_dimension_type=third_dimension_type,
        third_dimension_precision=third_dimension_precision,
        third_dimension_values=tuple(
            value / third_scale for value in third_values
        )
        if third_values
        else (),
    )


def decode_coordinates(encoded: object) -> tuple[tuple[float, float], ...]:
    """Convenience wrapper for callers that only want ``(lat, lng)`` vertices."""
    return decode_polyline(encoded).coordinates
