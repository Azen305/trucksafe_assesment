"""
HERE Flexible Polyline decoding tests (docs/06 6.1, docs/03 3.2).

Two of the fixtures below are the *published* examples from the format
definition and the HERE routing docs, so the decoder is checked against
authoritative input rather than against itself. The remainder use a
test-local encoder (deliberately not shipped in production code) to build
round-trip cases the published samples do not cover: negative deltas,
multi-chunk values, other precisions, third-dimension payloads and corrupt
input.
"""

from __future__ import annotations

from django.test import SimpleTestCase

from routing.services.providers.polyline import (
    CONTINUATION_BIT,
    ENCODING_CHARACTERS,
    ENCODING_VERSION,
    FlexiblePolylineError,
    THIRD_DIMENSION_ELEVATION,
    THIRD_DIMENSION_NAMES,
    decode_coordinates,
    decode_polyline,
)

CHUNK_MASK = 0x1F

# ---------------------------------------------------------------------------
# Test-only encoder. TruckSafe never sends polylines, so this lives in the
# test suite; it doubles as an independent check of the documented format.
# ---------------------------------------------------------------------------


def _encode_unsigned(value: int) -> str:
    chunks: list[str] = []
    while True:
        chunk = value & CHUNK_MASK
        value >>= 5
        if value:
            chunks.append(ENCODING_CHARACTERS[chunk | CONTINUATION_BIT])
        else:
            chunks.append(ENCODING_CHARACTERS[chunk])
            return "".join(chunks)


def _encode_signed(value: int) -> str:
    raw = (value << 1) if value >= 0 else ((-value << 1) - 1)
    return _encode_unsigned(raw)


def encode_values(
    values, precision: int = 6, third_type: int = 0, third_precision: int = 0
) -> str:
    """Encode raw integer-space values with a header built from the arguments."""
    header = precision | (int(third_type) << 4) | (int(third_precision) << 7)
    encoded = _encode_unsigned(ENCODING_VERSION) + _encode_unsigned(header)
    return encoded + "".join(_encode_signed(value) for value in values)


def encode(coordinates, precision: int = 5, third=None, third_precision: int = 0) -> str:
    """Encode ``(lat, lng)`` - or ``(lat, lng, third)`` - pairs per the spec."""
    header = precision
    scale = 10**precision
    latitudes = [round(point[0] * scale) for point in coordinates]
    longitudes = [round(point[1] * scale) for point in coordinates]
    altitudes: list[int] = []
    if third is not None:
        header |= int(third) << 4
        header |= third_precision << 7
        third_scale = 10**third_precision
        altitudes = [round(point[2] * third_scale) for point in coordinates]

    encoded = _encode_unsigned(ENCODING_VERSION) + _encode_unsigned(header)
    previous = (0, 0, 0)
    for index, (lat, lng) in enumerate(zip(latitudes, longitudes)):
        altitude = altitudes[index] if third is not None else 0
        encoded += _encode_signed(lat - previous[0])
        encoded += _encode_signed(lng - previous[1])
        if third is not None:
            encoded += _encode_signed(altitude - previous[2])
        previous = (lat, lng, altitude)
    return encoded


# Published in the format definition (precision 5).
GITHUB_POLYLINE = "BFoz5xJ67i1B1B7PzIhaxL7Y"
GITHUB_COORDINATES = [
    (50.10228, 8.69821),
    (50.10201, 8.69567),
    (50.10063, 8.69150),
    (50.09878, 8.68752),
]

# Published in the HERE Routing API v8 "route geometry" guide (precision 6).
HERE_POLYLINE = (
    "BGwynmkDu39wZvBtF3InfvHrdvHvboGzF0FnGoGvHsOvR8L3NkSvWoGvHsEzFgFvHkD3I"
    "wHrJwHrJgKjN4D_E0ezoBjInV3N_iBzJ_Z"
)
HERE_FIRST = (52.530984, 13.384567)
HERE_LAST = (52.532326, 13.378874)

# The same route with a WGS84 elevation profile (precision 6 / 1, type 3).
HERE_ELEVATION_POLYLINE = (
    "B2FwynmkDu39wZouBvBtFA3InfAvHrdAvHvbAoGzFA0FnGAoGvHUsOvRA8L3NAkSvWAoGvHAsEzF"
    "AgFvHAkD3IAwHrJAwHrJAgKjNA4D_EA0ezoBAjInVA3N_iBAzJ_ZA"
)


class PublishedExamples(SimpleTestCase):
    """The decoder must reproduce the documented output, exactly."""

    def test_format_definition_example(self):
        decoded = decode_polyline(GITHUB_POLYLINE)

        self.assertEqual(list(decoded.coordinates), GITHUB_COORDINATES)
        self.assertEqual(decoded.precision, 5)
        self.assertFalse(decoded.has_third_dimension)

    def test_here_routing_example_geometry(self):
        decoded = decode_polyline(HERE_POLYLINE)

        self.assertEqual(decoded.precision, 6)
        self.assertEqual(decoded.vertex_count, 23)
        self.assertEqual(decoded.coordinates[0], HERE_FIRST)
        self.assertEqual(decoded.coordinates[-1], HERE_LAST)

    def test_here_elevation_example_carries_a_third_dimension(self):
        decoded = decode_polyline(HERE_ELEVATION_POLYLINE)

        self.assertEqual(decoded.precision, 6)
        self.assertEqual(decoded.third_dimension_type, THIRD_DIMENSION_ELEVATION)
        self.assertEqual(decoded.third_dimension_name, "elevation")
        self.assertEqual(decoded.third_dimension_precision, 1)
        self.assertEqual(decoded.coordinates[0], HERE_FIRST)
        self.assertEqual(decoded.third_dimension_values[:4], (74.0, 74.0, 74.0, 74.0))
        self.assertEqual(decoded.third_dimension_values[-1], 75.0)

    def test_elevation_and_plain_polylines_describe_the_same_line(self):
        plain = decode_polyline(HERE_POLYLINE).coordinates
        elevated = decode_polyline(HERE_ELEVATION_POLYLINE).coordinates

        self.assertEqual(plain, elevated)


class DecodingRules(SimpleTestCase):
    def test_encoder_reproduces_the_published_string(self):
        # A round trip through an independently written encoder proves the
        # bit layout (chunk order, zig-zag, header packing) is right.
        self.assertEqual(encode(GITHUB_COORDINATES, precision=5), GITHUB_POLYLINE)

    def test_deltas_are_relative_to_the_previous_point(self):
        coordinates = [(10.0, 20.0), (10.5, 20.25), (10.75, 20.0)]
        decoded = decode_polyline(encode(coordinates, precision=6))

        for produced, expected in zip(decoded.coordinates, coordinates):
            self.assertAlmostEqual(produced[0], expected[0], places=6)
            self.assertAlmostEqual(produced[1], expected[1], places=6)

    def test_negative_deltas_in_both_axes(self):
        coordinates = [(40.0, -74.0), (39.5, -75.25), (38.25, -76.5)]
        decoded = decode_polyline(encode(coordinates, precision=6))

        self.assertEqual(decoded.vertex_count, 3)
        self.assertAlmostEqual(decoded.coordinates[-1][0], 38.25, places=6)
        self.assertAlmostEqual(decoded.coordinates[-1][1], -76.5, places=6)

    def test_multi_chunk_values_round_trip(self):
        # 2 degrees at precision 6 is 2000000, which needs several 5-bit chunks.
        decoded = decode_polyline(encode([(0.0, 0.0), (2.0, -3.5)], precision=6))

        self.assertEqual(decoded.coordinates, ((0.0, 0.0), (2.0, -3.5)))

    def test_precision_comes_from_the_header_not_the_caller(self):
        coarse = encode([(40.7128, -74.006)], precision=3)
        fine = encode([(40.7128, -74.006)], precision=6)

        self.assertEqual(decode_polyline(coarse).precision, 3)
        self.assertEqual(decode_polyline(fine).precision, 6)
        self.assertAlmostEqual(decode_polyline(coarse).coordinates[0][0], 40.713, places=6)
        self.assertAlmostEqual(decode_polyline(fine).coordinates[0][1], -74.006, places=6)

    def test_precision_zero_keeps_whole_degrees(self):
        decoded = decode_polyline(encode([(41.0, -71.0)], precision=0))

        self.assertEqual(decoded.precision, 0)
        self.assertEqual(decoded.coordinates, ((41.0, -71.0),))

    def test_accumulation_does_not_drift_over_many_small_steps(self):
        # 200 steps of 0.000001 degrees: summing in integer space and dividing
        # once keeps the endpoint exact at the encoded precision.
        steps = [(40.0 + index * 1e-6, -74.0) for index in range(201)]
        decoded = decode_polyline(encode(steps, precision=6))

        self.assertEqual(decoded.vertex_count, 201)
        self.assertEqual(decoded.coordinates[-1], (40.0002, -74.0))

    def test_character_set_boundaries(self):
        self.assertEqual(ENCODING_CHARACTERS[0], "A")
        self.assertEqual(ENCODING_CHARACTERS[62], "-")
        self.assertEqual(ENCODING_CHARACTERS[63], "_")
        self.assertEqual(len(ENCODING_CHARACTERS), 64)

    def test_third_dimension_names_cover_the_documented_codes(self):
        self.assertEqual(
            sorted(THIRD_DIMENSION_NAMES.values()),
            sorted(
                [
                    "absent",
                    "level",
                    "altitude",
                    "elevation",
                    "reserved1",
                    "reserved2",
                    "custom1",
                    "custom2",
                ]
            ),
        )

    def test_level_dimension_is_reported_by_name(self):
        coordinates = [(40.0, -74.0, 3), (40.1, -74.1, 4)]
        polyline = encode(coordinates, precision=6, third=1, third_precision=0)
        decoded = decode_polyline(polyline)

        self.assertTrue(decoded.has_third_dimension)
        self.assertEqual(decoded.third_dimension_name, "level")
        self.assertEqual(decoded.third_dimension_values, (3.0, 4.0))
        self.assertEqual(decoded.coordinates[0][0], 40.0)

    def test_decode_coordinates_wrapper_returns_pairs(self):
        self.assertEqual(decode_coordinates(HERE_POLYLINE)[0], HERE_FIRST)


class RejectsUnusableInput(SimpleTestCase):
    def test_non_string_is_refused(self):
        for value in (None, 12345, ["B", "G"], b"BG"):
            with self.subTest(value=value):
                with self.assertRaises(FlexiblePolylineError):
                    decode_polyline(value)

    def test_empty_string_is_refused(self):
        with self.assertRaises(FlexiblePolylineError):
            decode_polyline("")

    def test_unknown_version_is_refused(self):
        # Version 2 with the same header as the GitHub sample.
        with self.assertRaises(FlexiblePolylineError) as caught:
            decode_polyline("C" + GITHUB_POLYLINE[1:])

        self.assertIn("version", str(caught.exception))

    def test_characters_outside_the_alphabet_are_refused(self):
        for value in ("B!nvalid", "BGwynmkD~", "B G", "BG\n"):
            with self.subTest(value=value):
                with self.assertRaises(FlexiblePolylineError):
                    decode_polyline(value)

    def test_a_google_encoded_polyline_is_not_silently_misread(self):
        # Google's format shares the idea but not the alphabet; HERE geometries
        # must never be decoded by guessing.
        with self.assertRaises(FlexiblePolylineError):
            decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")

    def test_a_value_cut_off_mid_chunk_is_refused(self):
        # Drop the final chunk of the last longitude delta.
        truncated = HERE_POLYLINE[:-1]
        with self.assertRaises(FlexiblePolylineError):
            decode_polyline(truncated)

    def test_an_incomplete_coordinate_tuple_is_refused(self):
        # A trailing longitude with no partner: 3 values in a 2D polyline.
        values = [40 * 10**6, -74 * 10**6, 500000]
        with self.assertRaises(FlexiblePolylineError) as caught:
            decode_polyline(encode_values(values, precision=6))

        self.assertIn("flexible polyline", str(caught.exception).lower())

    def test_a_third_dimension_value_cut_short_is_refused(self):
        # Two 3D points need six values; the fifth one is simply absent.
        values = [40 * 10**6, -74 * 10**6, 125, 100000, -100000]
        with self.assertRaises(FlexiblePolylineError):
            decode_polyline(
                encode_values(values, precision=6, third_type=3, third_precision=1)
            )

    def test_out_of_range_latitude_is_refused(self):
        with self.assertRaises(FlexiblePolylineError) as caught:
            decode_polyline(encode([(95.0, 8.0)], precision=5))

        self.assertIn("latitude", str(caught.exception))

    def test_out_of_range_longitude_is_refused(self):
        with self.assertRaises(FlexiblePolylineError) as caught:
            decode_polyline(encode([(40.0, 190.0)], precision=5))

        self.assertIn("longitude", str(caught.exception))

    def test_a_header_with_no_coordinates_is_refused(self):
        with self.assertRaises(FlexiblePolylineError):
            decode_polyline("BF")
