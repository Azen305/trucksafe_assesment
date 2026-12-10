"""
Live smoke test for the real-API wiring (no demo data anywhere).

Run:  ./venv/bin/python scripts/live_smoke.py   (from the backend directory)

Checks, in order:
  1. Open-Meteo (keyless) answers with real forecast values.
  2. GET  /api/v1/places/search/?q=boston  -> 503 ROUTING_PROVIDER_NOT_CONFIGURED
     while no HERE key is configured (honest failure, never fabricated places).
  3. GET  /api/v1/places/search/           -> 400 VALIDATION_ERROR (blank q).
  4. POST /api/v1/trips/plan/              -> 503 ROUTING_PROVIDER_NOT_CONFIGURED
     with valid body input (the routing key is the only missing piece).
  5. GET  /api/v1/trips/<random>/forecast-corridor/ -> 404 TRIP_NOT_FOUND.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
import uuid
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.utils import timezone  # noqa: E402

from weather.services import OpenMeteoProvider  # noqa: E402

BASE = "http://127.0.0.1:8000/api/v1"


def request(method: str, url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        payload = error.read().decode()
        try:
            return error.code, json.loads(payload)
        except ValueError:
            return error.code, {"raw": payload[:200]}


def show(label: str, status: int, payload) -> None:
    print(f"\n== {label} -> HTTP {status}")
    print(json.dumps(payload, indent=2)[:600])


# 1. Open-Meteo, keyless, live network.
when = (timezone.now() + timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
samples = OpenMeteoProvider().sample_points(
    [(40.7128, -74.0060, when), (42.3601, -71.0589, when), (41.5, -72.5, when)]
)
print("== Open-Meteo live sample_points (no API key) at", when.isoformat())
for sample in samples:
    if sample is None:
        print("   -> None (outside forecast coverage)")
    else:
        print(
            f"   -> ({sample.latitude}, {sample.longitude}) "
            f"wind={sample.wind_mph} mph rain={sample.rain_inches_per_hour} in/hr "
            f"snow={sample.snow_inches_per_hour} in/hr (hour bucket {sample.time:%Y-%m-%d %H:%M} UTC)"
        )

# 2-5. HTTP endpoints.
status, payload = request("GET", f"{BASE}/places/search/?q=boston")
show("places/search?q=boston (no HERE key yet)", status, payload)

status, payload = request("GET", f"{BASE}/places/search/?q=%20%20")
show("places/search with blank q", status, payload)

status, payload = request(
    "POST",
    f"{BASE}/trips/plan/",
    {
        "origin": {"label": "New York, NY", "latitude": 40.7128, "longitude": -74.006},
        "destination": {"label": "Boston, MA", "latitude": 42.3601, "longitude": -71.0589},
        "departure_at": (timezone.now() + timedelta(days=1)).isoformat(),
        "load_weight_lb": 20000,
        "checkpoint_interval_miles": 10,
    },
)
show("trips/plan with valid body (no HERE key yet)", status, payload)

status, payload = request(
    "GET", f"{BASE}/trips/{uuid.uuid4()}/forecast-corridor/?offset_hours=6"
)
show("forecast-corridor for an unknown trip", status, payload)

print("\nDone.")
