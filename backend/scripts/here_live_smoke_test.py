#!/usr/bin/env python
"""
Controlled live HERE Routing v8 smoke test (Stage 4 review, decision B).

Purpose: inspect *one real* v8 answer before anyone decides whether a large
provider-vs-geometry distance mismatch should ever reject a route.

Safety rules baked in:

* The key comes from ``backend/.env`` via the adapter's own configuration
  lookup. It is never printed, never saved and never logged.
* Exactly ONE routing request is sent, bounded by a timeout and a single retry.
  No geocoding call, no loop, no traffic generation.
* The saved payload is recursively sanitized: credential-looking keys and
  ``apiKey=`` text inside strings are replaced before anything touches disk.
* No database access: only the pure Stage 3/4 services are called.

Usage:

    cd backend
    ./venv/bin/python scripts/here_live_smoke_test.py --check    # config only, no network
    ./venv/bin/python scripts/here_live_smoke_test.py            # live (needs key)
    ./venv/bin/python scripts/here_live_smoke_test.py --diagnostic  # live + per-span timing
    ./venv/bin/python scripts/here_live_smoke_test.py --mock     # offline self-test
    ./venv/bin/python scripts/here_live_smoke_test.py --force    # allow a 2nd live file

The live mode is deliberately hard to repeat: once the sanitized capture exists,
another live call requires --force, so "one controlled smoke test" is enforced by
the tool rather than by memory.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from routing.services.providers.base import (  # noqa: E402
    LatLng,
    ProviderError,
    ProviderResponse,
    UrllibTransport,
    parse_retry_after,
    read_configuration,
)
from routing.services.providers.here_provider import (  # noqa: E402
    ROUTE_PATH,
    HereRoutingProvider,
    build_route_params,
    parse_route_response,
)
from routing.services.providers.polyline import decode_polyline  # noqa: E402

# --------------------------------------------------------------------------
# One-off configuration
# --------------------------------------------------------------------------

ORIGIN_LAT, ORIGIN_LNG = 40.7128, -74.0060  # New York, NY
DEST_LAT, DEST_LNG = 42.3601, -71.0589  # Boston, MA
INTERVAL_MILES = 10
TIMEOUT_SECONDS = 20.0
MAX_RETRIES = 1

#: Opt-in diagnostic superset (``--diagnostic``).  Documented in the v8 OpenAPI
#: spec: the ``spans`` parameter accepts ``duration``, ``baseDuration``,
#: ``typicalDuration`` and ``length`` per span.  Production keeps requesting
#: ``return=polyline,summary`` unchanged; this only widens the single capture so
#: one live call also answers whether sub-section timing exists.
DIAGNOSTIC_RETURN = "polyline,summary,travelSummary"
DIAGNOSTIC_SPANS = "duration,length,segmentRef"

OUT_DIR = BACKEND / "routing" / "tests" / "fixtures"
OUT_FILE = OUT_DIR / "here_live_routes_sanitized.json"
DIAGNOSTIC_OUT_FILE = OUT_DIR / "here_live_routes_diagnostic_sanitized.json"

#: Response headers worth showing as smoke-test evidence. Everything else (and
#: anything credential-shaped) stays out of the console output.
INTERESTING_HEADERS = (
    "Retry-After",
    "X-Correlation-Id",
    "X-Request-Id",
    "Deprecation",
    "Sunset",
    "Content-Type",
)

#: Anything that could plausibly hold a credential is never saved or shown.
SECRET_KEY_PATTERN = re.compile(
    r"api[-_]?key|key|token|secret|signature|authoriz|password|credential",
    re.IGNORECASE,
)
SECRET_TEXT_PATTERN = re.compile(
    r"(apiKey|api_key|token|secret)=([^&\s\"']+)", re.IGNORECASE
)

#: The configured key, held only in this process's memory so that even an
#: unexpected message can be scrubbed of the literal value.
_LIVE_KEY = ""


def arm_key_scrubber() -> None:
    """Remember the key value purely so output can strip it."""
    global _LIVE_KEY
    _LIVE_KEY = str(read_configuration("ROUTING_API_KEY", "") or "").strip()


def redact_text(value: str) -> str:
    text = SECRET_TEXT_PATTERN.sub(lambda match: f"{match.group(1)}=[REDACTED]", value)
    if _LIVE_KEY:
        text = text.replace(_LIVE_KEY, "[REDACTED]")
    return text


def verify_sanitizers() -> bool:
    """Prove the guard rails work before any real credential is in play."""
    canary = "canary-secret-value"
    sample = {
        "apiKey": canary,
        "notices": [{"wording": f"https://router.test/v8/routes?apiKey={canary}"}],
        "routes": [{"summary": {"length": 1, "duration": 2}}],
    }
    rendered = json.dumps(sanitize(sample))
    return canary not in rendered and "[REDACTED]" in rendered


class RecordingTransport:
    """Delegates to a real transport and remembers the response metadata.

    Only status and a header allowlist are kept, so a captured header can never
    carry a credential into the report.
    """

    def __init__(self, inner) -> None:
        self.inner = inner
        self.calls = 0
        self.status = None
        self.headers: dict = {}

    def get(self, url, params, timeout):
        self.calls += 1
        response = self.inner.get(url, params, timeout)
        self.status = response.status
        self.headers = {key.lower(): str(value) for key, value in (response.headers or {}).items()}
        return response

    def interesting_headers(self) -> dict:
        return {
            name: self.headers[name.lower()]
            for name in INTERESTING_HEADERS
            if name.lower() in self.headers
        }


def sanitize(value):
    """Recursively strip credential-bearing fields from a captured payload."""
    if isinstance(value, dict):
        return {
            key: ("[REDACTED]" if SECRET_KEY_PATTERN.search(key) else sanitize(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def check_saved_file_is_key_free(path: Path) -> bool:
    """Guard rail: prove no credential string landed in the saved fixture."""
    text = path.read_text(encoding="utf-8")
    if _LIVE_KEY and _LIVE_KEY in text:
        print("!! ABORT: the saved file contains the configured key")
        return False
    if re.search(r"apiKey\s*:\s*\"(?!\[REDACTED\])", text):
        print("!! ABORT: the saved file contains an unredacted apiKey field")
        return False
    return True


# --------------------------------------------------------------------------
# Structure inspection
# --------------------------------------------------------------------------


def describe_spans(section: dict, position: int, section_duration) -> None:
    """Report whether sub-section timing exists and how it is expressed.

    The question that matters for checkpoint ETAs is whether span durations are
    *per span* (they must be accumulated) or *cumulative* (they can be used
    directly).  Comparing the span total against the section summary answers it.
    """
    spans = section.get("spans")
    if not isinstance(spans, list) or not spans:
        print("  spans ................. absent")
        return
    carries_duration = sum(1 for s in spans if isinstance(s, dict) and "duration" in s)
    carries_length = sum(1 for s in spans if isinstance(s, dict) and "length" in s)
    total_duration = sum(
        int(s["duration"]) for s in spans if isinstance(s, dict) and s.get("duration") is not None
    )
    first = spans[0] if isinstance(spans[0], dict) else {}
    last = spans[-1] if isinstance(spans[-1], dict) else {}
    print(f"  spans ................. {len(spans)} (duration on {carries_duration}, length on {carries_length})")
    print(f"    first span .......... {json.dumps(sanitize(first))[:150]}")
    print(f"    last span ........... {json.dumps(sanitize(last))[:150]}")
    print(f"    sum of durations .... {total_duration}s vs section summary {section_duration}s")
    if section_duration and total_duration:
        ratio = total_duration / int(section_duration)
        mode = "per span (accumulate them)" if 0.8 <= ratio <= 1.2 else "cumulative or partial"
        print(f"    ratio ............... {ratio:.3f} -> durations look {mode}")


def describe_response(payload: dict, diagnostic: bool = False) -> None:
    routes = payload.get("routes") or []
    print(f"top-level keys ............ {sorted(payload)}")
    print(f"routes returned ........... {len(routes)}")
    print(f"top-level 'sections' ...... {isinstance(payload.get('sections'), list)}")
    notices = payload.get("notices")
    print(f"notices ................... {len(notices) if isinstance(notices, list) else 'absent'}")
    if isinstance(notices, list) and notices:
        for notice in notices[:12]:
            if isinstance(notice, dict):
                print(f"  notice .................. {notice.get('code')} | {notice.get('title')}")

    for index, route in enumerate(routes, start=1):
        if not isinstance(route, dict):
            print(f"route {index}: NOT AN OBJECT ({type(route).__name__})")
            continue
        sections = route.get("sections") or []
        print("")
        print(f"--- route {index} ---")
        print(f"  keys .................... {sorted(route)}")
        print(f"  routeLabels ............. {route.get('routeLabels')}")
        shape = "ids" if sections and isinstance(sections[0], str) else "objects"
        print(f"  sections ................ {len(sections)} ({shape})")
        print(f"  departure ............... {(route.get('departure') or {}).get('time')}")
        print(f"  arrival ................. {(route.get('arrival') or {}).get('time')}")
        print(f"  attributes.tz ........... {(route.get('attributes') or {}).get('tz')}")

        metres = Decimal("0")
        seconds = 0
        vertices = 0
        with_geometry = 0
        for position, section in enumerate(sections, start=1):
            if not isinstance(section, dict):
                continue
            summary = section.get("summary") or section.get("travelSummary") or {}
            length = summary.get("length")
            duration = summary.get("duration")
            polyline = section.get("polyline")
            detail = []
            if isinstance(polyline, str) and polyline:
                with_geometry += 1
                try:
                    decoded = decode_polyline(polyline)
                    vertices += decoded.vertex_count
                    detail.append(
                        f"precision {decoded.precision}"
                        + (
                            f"/{decoded.third_dimension_name}"
                            if decoded.has_third_dimension
                            else ""
                        )
                        + f", {decoded.vertex_count} pts"
                    )
                except Exception as error:  # reported, never guessed past
                    detail.append(f"DECODE FAILED: {error}")
            else:
                detail.append("no polyline")
            if length is not None:
                metres += Decimal(str(length))
            if duration is not None:
                seconds += int(duration)
            source = "summary" if section.get("summary") else "travelSummary"
            print(
                f"  section {position} ......... type={section.get('type')} "
                f"mode={(section.get('transport') or {}).get('mode')} length={length}m "
                f"duration={duration}s baseDuration={summary.get('baseDuration')} "
                f"({source}) " + " ".join(detail)
            )
            if section.get("postActions") or section.get("preActions"):
                print(
                    f"    actions ............. pre={len(section.get('preActions') or [])} "
                    f"post={json.dumps(sanitize(section.get('postActions') or []))[:120]}"
                )
            if diagnostic:
                describe_spans(section, position, duration)
        print(
            f"  summed .................. {metres} m = "
            f"{(metres / Decimal('1609.344')).quantize(Decimal('0.001'))} mi, "
            f"{seconds} s, {vertices} vertices, "
            f"{with_geometry}/{len(sections)} sections carry geometry"
        )


# --------------------------------------------------------------------------
# The single check
# --------------------------------------------------------------------------


def build_provider(mock: bool):
    """One provider: the real stdlib transport, or the offline fixture answer.

    Returns the adapter plus the transport that answers it, so the report can
    show the response metadata (status, non-secret headers) the parsed JSON body
    alone would not reveal - which is how a ``Retry-After`` gets noticed.
    """
    if not mock:
        transport = RecordingTransport(UrllibTransport())
        return (
            HereRoutingProvider(
                transport=transport,
                timeout_seconds=TIMEOUT_SECONDS,
                max_retries=MAX_RETRIES,
            ),
            transport,
        )

    fixture_path = OUT_DIR / "here_routes_three_alternatives.json"
    body = json.dumps(json.loads(fixture_path.read_text(encoding="utf-8"))).encode()

    class MockTransport:
        calls = 0
        status = 200

        def get(self, url, params, timeout):
            MockTransport.calls += 1
            return ProviderResponse(status=200, body=body)

        def interesting_headers(self) -> dict:
            return {}

    mocked = MockTransport()
    return (
        HereRoutingProvider(
            api_key="mock-key-not-a-secret",
            transport=mocked,
            base_url="https://router.test/v8",
            sleeper=lambda seconds: None,
        ),
        mocked,
    )


def check_configuration() -> int:
    """Report whether a live call would work, without making one.

    Only the length and shape of the credential are described - never its
    content - so readiness can be confirmed without exposing the key anywhere.
    """
    raw = read_configuration("ROUTING_API_KEY", "")
    text = "" if raw is None else str(raw)
    print("=" * 74)
    print("HERE v8 smoke test - configuration check (no network call made)")
    print("=" * 74)
    print(f"ROUTING_API_KEY present ..... {bool(text.strip())}")
    print(f"character count ............. {len(text.strip())}")
    print(f"needs trimming .............. {bool(text) and text != text.strip()}")
    print(f"contains whitespace ......... {bool(text.strip()) and ' ' in text.strip()}")
    print(f"base url .................... {HereRoutingProvider.default_base_url}")
    print(
        "request will send ............ transportMode=truck, alternatives=2 "
        "(up to 3 routes), return=polyline,summary"
    )
    print(f"live capture already saved ... {OUT_FILE.exists()}")
    if not text.strip():
        print("")
        print("Next: add ROUTING_API_KEY to backend/.env. Do not paste the key into a chat.")
        return 2
    print("")
    print("Ready. Run without --check to make the single approved live call.")
    return 0


def run(mock: bool = False, force: bool = False, diagnostic: bool = False) -> int:
    from routing.services.route_service import plan_route

    arm_key_scrubber()
    if not verify_sanitizers():
        print("ABORT: the sanitizer self-check failed; nothing was requested.")
        return 2

    origin = LatLng(ORIGIN_LAT, ORIGIN_LNG)
    destination = LatLng(DEST_LAT, DEST_LNG)
    departure = (datetime.now(timezone.utc) + timedelta(hours=24)).replace(microsecond=0)

    print("=" * 74)
    print(f"HERE v8 controlled smoke test  ({'MOCKED fixture' if mock else 'LIVE call'})")
    print("=" * 74)

    if not mock:
        configured = str(read_configuration("ROUTING_API_KEY", "") or "").strip()
        print(f"ROUTING_API_KEY configured: {bool(configured)} (value never shown)")
        if not configured:
            print("")
            print("ABORT: no ROUTING_API_KEY in backend/.env. Nothing was requested and "
                  "no routes were fabricated.")
            return 2
        if (OUT_FILE.exists() or DIAGNOSTIC_OUT_FILE.exists()) and not force:
            print("")
            print("ABORT: a live capture already exists at "
                  f"{OUT_FILE.relative_to(BACKEND.parent)}.")
            print("       One controlled smoke test was approved; re-running the live "
                  "call needs --force.")
            return 2

    provider, transport = build_provider(mock)
    params = build_route_params(origin, destination, departure, alternatives=2)
    if diagnostic:
        # A documented superset of the production request: same transportMode,
        # same alternatives, same polyline return, plus per-span timing so the
        # single capture also reveals the finest timing HERE really provides.
        params["return"] = DIAGNOSTIC_RETURN
        params["spans"] = DIAGNOSTIC_SPANS

    print("")
    print("Sanitized request:")
    for key, value in params.items():
        print(f"    {key} = {redact_text(str(value))}")
    print(f"    apiKey = [REDACTED]  (source: {'mock' if mock else 'backend/.env'})")

    try:
        payload = provider.get_json(ROUTE_PATH, params)
    except ProviderError as error:
        print("")
        print(f"FAILED: {error.code} (contract HTTP {error.http_status})")
        print(f"transport calls made .... {getattr(transport, 'calls', 'unknown')}")
        print(json.dumps(sanitize(error.to_payload()), indent=2, default=str))
        return 1

    if not isinstance(payload, dict):
        print(f"\nFAILED: response is {type(payload).__name__}, not an object")
        return 1

    print("")
    print("Response metadata (allowlisted headers only):")
    print(f"    HTTP status ........ {getattr(transport, 'status', 'unknown')}")
    headers = getattr(transport, "interesting_headers", lambda: {})()
    for name, value in headers.items():
        print(f"    {name:<19} {redact_text(value)}")
    if not headers:
        print("    (no allowlisted headers present)")
    advertised = parse_retry_after(headers.get("Retry-After", ""))
    print(f"    Retry-After honoured? {'yes' if advertised is not None else 'no header sent'}"
          " -> the adapter clamps it to "
          f"{provider.max_retry_after_seconds}s and keeps the retry cap")

    print("")
    describe_response(payload, diagnostic=diagnostic)

    if mock:
        print("")
        print("nothing saved: this payload is a synthetic fixture, not a HERE answer")
    else:
        target = DIAGNOSTIC_OUT_FILE if diagnostic else OUT_FILE
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(sanitize(payload), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print("")
        print(f"sanitized payload saved -> {target.relative_to(BACKEND.parent)} "
              f"({target.stat().st_size} bytes)")
        if not check_saved_file_is_key_free(target):
            raise SystemExit(1)

    batch = parse_route_response(payload)
    print("")
    print("--- adapter normalization + Stage 3 handoff ---")
    print(f"routes normalized ......... {batch.route_count} of {batch.expected_route_count} "
          f"expected (raw {batch.raw_route_count})")
    for warning in batch.warnings():
        print(f"  batch warning ........... {warning}")

    worst = Decimal("0")
    for route in batch.routes:
        planned = plan_route(route, departure, INTERVAL_MILES)
        diagnostics = planned.distance_diagnostics()
        worst = max(worst, abs(planned.distance_mismatch_percent))
        milestones = route.segment_timings
        print("")
        print(f"route {route.route_index} "
              f"({(route.provider_route_id or 'no id')[:8]}...)")
        print(f"  provider distance ..... {planned.provider_distance_miles} mi "
              f"-> normalized {planned.distance_miles} mi")
        print(f"  measured geometry ..... {planned.geometry_miles} mi "
              f"({diagnostics['geometry_vertex_count']} vertices)")
        print(f"  mismatch .............. {planned.distance_mismatch_percent}% "
              f"(threshold {diagnostics['threshold_percent']}%, "
              f"exceeded={diagnostics['exceeds_warning_threshold']})")
        print(f"  duration .............. {route.duration_seconds} s")
        print(f"  timing milestones ..... {len(milestones)}: " + ", ".join(
            f"{float(timing.end_distance_miles):.1f}mi@{timing.cumulative_seconds}s"
            for timing in milestones
        ))
        print(f"  ETA method ............ {planned.arrival_time_method}")
        print(f"  checkpoints ........... {planned.checkpoint_count} "
              f"(origin {planned.checkpoints[0].elapsed_seconds}s -> "
              f"destination {planned.checkpoints[-1].elapsed_seconds}s)")
        print(f"  arrival ............... {planned.estimated_arrival_at.isoformat()}")
        for warning in planned.warnings:
            print(f"  route warning ......... {warning}")

    print("")
    print(f"largest mismatch observed: {worst}% "
          "(5% stays a warning threshold; no hard-failure rule was added)")
    print("No API key value was printed, saved or returned by this script.")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(check_configuration())
    try:
        status = run(
            mock="--mock" in sys.argv,
            force="--force" in sys.argv,
            diagnostic="--diagnostic" in sys.argv,
        )
    except Exception as error:  # noqa: BLE001 - a raw traceback must not leak a URL
        print(f"UNEXPECTED {type(error).__name__}: {redact_text(str(error))}")
        status = 1
    raise SystemExit(status)
