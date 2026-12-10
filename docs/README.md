# TruckSafe — Project Documentation

This folder is the source of truth for implementing TruckSafe.

## Read these documents in order

1. [Product requirements](01-product-requirements.md) — what the application must do.
2. [Architecture and technology](02-architecture.md) — application boundaries and recommended stack.
3. [Backend specification](03-backend-specification.md) — Django apps, data responsibilities and processing flow.
4. [Data model](04-data-model.md) — proposed entities and spatial data.
5. [API contract](05-api-contract.md) — frontend/backend request and response shapes.
6. [Routing and weather logic](06-routing-weather-logic.md) — route generation, checkpoint sampling, time-aware forecasts.
7. [Risk and recommendation rules](07-risk-and-recommendation.md) — thresholds, load rules and deterministic ranking.
8. [Frontend and map specification](08-frontend-map-specification.md) — screens, map layers, heatmap and interaction.
9. [Testing and acceptance criteria](09-testing-and-acceptance.md) — definition of done.
10. [AI coding instructions](10-ai-coding-instructions.md) — rules for the coding assistant.

## Project status

The local development environment has been set up:
- Django project created.
- Django REST Framework and CORS headers installed.
- PostgreSQL 18 and PostGIS 3.7 configured.
- Django connected to PostgreSQL/PostGIS.
- Initial Django migrations applied.
- Django apps `routing`, `weather`, and `risk_engine` created (register them in `INSTALLED_APPS` if not already done).

The actual TruckSafe domain models, integrations, APIs, risk engine and UI are still to be implemented.

## Important distinction

The brief supplied for this project is the authoritative product requirement. Where it leaves a technical detail unspecified, these documents identify a recommended implementation decision as a recommendation or assumption. Do not silently present those decisions as client-approved requirements.
