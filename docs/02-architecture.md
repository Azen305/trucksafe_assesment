# 2. Architecture and Technology

## 2.1 Required architecture

Use a React frontend and Django backend. The frontend communicates with the backend through JSON REST APIs.

```text
React Web App
  ├── Trip input and validation
  ├── Route comparison
  ├── Interactive map
  ├── Checkpoint details
  └── Weather heatmap + 0–48h slider
          |
          | HTTPS / JSON
          v
Django + Django REST Framework
  ├── routing app
  │     ├── geocoding / routing provider adapter
  │     ├── route alternatives
  │     └── checkpoint generation
  ├── weather app
  │     ├── weather provider adapter
  │     └── time-aware forecast retrieval
  └── risk_engine app
        ├── weather classification
        ├── load rules
        └── route scoring / ranking
          |
          v
PostgreSQL + PostGIS
```

## 2.2 Current project foundation

The repository already has:
- Django project package: `config`.
- Django apps: `routing`, `weather`, `risk_engine`.
- PostgreSQL with PostGIS.
- Django REST Framework.
- `django-cors-headers`.
- Environment variables loaded from backend `.env`.

Confirm the three apps are registered in `INSTALLED_APPS`.

## 2.3 Recommended technology choices

These are implementation recommendations, not additional requirements in the supplied brief:

| Area | Recommended choice | Notes |
|---|---|---|
| Frontend | React + TypeScript + Vite | Confirm existing frontend setup before changing it. |
| Backend | Django + Django REST Framework | Already configured. |
| Database | PostgreSQL + PostGIS | Already configured. |
| Routing | HERE Routing API with truck profile | A provider adapter should isolate vendor-specific response formats. |
| Weather | Open-Meteo or another suitable forecast provider | Confirm forecast variables, hourly coverage, units, historical/forecast limits and terms. |
| Map | Mapbox GL JS or another map library | Choose based on available token, pricing and map-layer support. |
| Geocoding | Routing provider geocoding or a separate geocoder | Keep provider-specific code behind an adapter. |

Do not add a paid provider dependency until credentials, plan limits and required truck-routing capabilities have been checked.

## 2.4 Provider adapter boundaries

Keep vendor API calls out of Django views and model methods.

Suggested interfaces:
- `RoutingProvider.get_route_alternatives(origin, destination, departure_time, vehicle_profile)`.
- `WeatherProvider.get_forecast(latitude, longitude, arrival_time)`.
- `GeocodingProvider.search_places(query)` if geocoding is a separate provider.

Provider adapters should:
- Normalize external units and field names.
- Set request timeouts.
- Handle provider errors and rate limits.
- Validate response completeness.
- Avoid logging API secrets.
- Be mockable in automated tests.

## 2.5 Configuration and secrets

Store provider keys and database credentials in environment variables / local `.env` files. Never commit `.env` files or credentials.

Suggested variables (names may be adapted consistently):
- `DB_NAME`
- `DB_USER`
- `DB_PASSWORD`
- `DB_HOST`
- `DB_PORT`
- `DJANGO_SECRET_KEY`
- `DJANGO_DEBUG`
- `ROUTING_API_KEY`
- `WEATHER_API_KEY` if the selected weather provider requires one
- `MAP_ACCESS_TOKEN` for the frontend if required

Use separate development and production configuration. Do not use development secret keys or `DEBUG=True` in production.

## 2.6 Time and units

- Store timestamps in UTC in the backend/database.
- Accept or preserve the user's timezone when interpreting departure date/time; do not silently assume a timezone.
- Return ISO 8601 timestamps with timezone information.
- Use miles for route distances and checkpoint distances where the product requirement uses miles.
- Use mph for wind, inches/hour for rain and snow, and pounds (lb) for load weight.
- Convert provider units at the integration boundary and document the conversion.
- Avoid rounding before risk classification; round only for display.
