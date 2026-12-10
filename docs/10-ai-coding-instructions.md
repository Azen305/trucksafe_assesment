# 10. Instructions for the AI Coding Assistant

You are implementing TruckSafe, a React + Django weather-aware truck route planning application. Treat the documents in this `docs/` folder as the project specification.

## 10.1 Source of truth

Read these files before making architectural or implementation changes:
- `01-product-requirements.md`
- `02-architecture.md`
- `03-backend-specification.md`
- `04-data-model.md`
- `05-api-contract.md`
- `06-routing-weather-logic.md`
- `07-risk-and-recommendation.md`
- `08-frontend-map-specification.md`
- `09-testing-and-acceptance.md`

The original product brief is authoritative. Where a document identifies an assumption or recommendation, do not represent it as a confirmed product requirement.

## 10.2 Existing environment — do not recreate it

The backend environment has already been created:
- Django project: `config`.
- Django apps: `routing`, `weather`, `risk_engine`.
- Django REST Framework installed.
- `django-cors-headers` installed.
- PostgreSQL 18 with PostGIS 3.7 configured locally.
- Django database engine uses GeoDjango PostGIS backend.
- `.env` is used for local secrets and database credentials.
- Initial Django migrations have been applied.
- A GeoDjango `Point(0, 0)` smoke test succeeded.

Before changing settings or dependencies, inspect the current repository and verify what exists. Do not reinstall or recreate working infrastructure without a reason.

## 10.3 Work incrementally

Implement in small, testable stages:
1. Inspect repository and confirm frontend structure and registered Django apps.
2. Finalize and document any open assumptions.
3. Implement domain models and migrations.
4. Implement pure risk classification and ranking functions with unit tests.
5. Implement checkpoint interpolation and arrival-time estimation with tests.
6. Implement routing provider adapter and mocked tests.
7. Implement weather provider adapter and mocked tests.
8. Implement trip orchestration and API contract.
9. Implement frontend form, route comparison and map.
10. Implement heatmap and forecast slider.
11. Run tests, fix issues and update documentation.

Do not generate the entire application in one unreviewable change. After each stage, summarize files changed, commands run, test results and remaining work.

## 10.4 Correctness rules

- Implement the thresholds and route-ranking priority exactly as documented.
- Preserve units and convert at provider boundaries.
- Use estimated checkpoint arrival time for weather lookup.
- Do not hardcode route, weather or geocoding results.
- Do not fabricate missing weather or routes.
- Do not treat missing weather as zero or Low.
- Do not call a route safe when it contains a No Travel checkpoint.
- Do not allow a lower-priority ranking metric to override a higher-priority metric.
- Keep route recommendation logic in the backend; frontend displays the returned result.
- Keep external API calls behind provider/service modules.
- Keep API keys and secrets out of source control and browser code unless a token is explicitly designed to be public.
- Do not silently change the API contract or data units.

## 10.5 Code quality

- Use clear names, type hints where useful, small functions and focused modules.
- Keep views/controllers thin.
- Separate provider integration, domain logic, persistence and presentation.
- Validate API inputs.
- Add tests for boundaries and failure cases, not just happy paths.
- Avoid unnecessary dependencies and speculative abstractions.
- Preserve existing project conventions unless there is a concrete reason to change them.
- Do not delete or overwrite user work without explaining the impact.

## 10.6 Open decisions to flag, not silently guess

The brief leaves some details unspecified. Highlight these in implementation notes and use the documented recommendation only as a provisional choice:
- Whether 10/25/50 miles is a user-selectable interval or all three sampling densities must be generated.
- Exact ownership of shared threshold endpoints; this documentation recommends half-open intervals.
- How separate wind/rain/snow risks combine; this documentation recommends the highest severity.
- How checkpoint risk maps to route miles; document the chosen segment attribution method.
- How routes containing No Travel checkpoints are ranked; this documentation recommends excluding them from safe recommendation.
- Whether the heatmap slider offset is relative to departure or current time; this documentation recommends relative to departure.
- Whether route history must be persisted.
- Required truck vehicle dimensions/profile parameters, if the routing provider requires them.
- Which weather variable(s) the heatmap should visualize.

If a decision materially changes correctness or acceptance, ask the user/product owner before committing to it.

## 10.7 Definition of done

A feature is not complete merely because the page renders. It is complete when:
- Business logic is implemented and tested.
- API responses match the documented contract.
- Loading, empty, partial and error states are handled.
- The UI exposes the required information clearly.
- Relevant acceptance criteria are met.
- Documentation is updated.
