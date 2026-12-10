# 3. Backend Specification

## 3.1 Django application responsibilities

### `routing`
Responsible for:
- Origin and destination input normalization / geocoding integration.
- Requesting route alternatives from the routing provider.
- Normalizing route geometry, distance and duration.
- Generating checkpoints at the requested 10, 25 or 50 mile interval.
- Estimating arrival time at every checkpoint.
- Orchestrating the trip calculation and returning route data.

### `weather`
Responsible for:
- Calling the selected weather provider.
- Retrieving forecast conditions for checkpoint coordinates and estimated arrival times.
- Normalizing wind, rain and snow values to the product's units.
- Tracking forecast timestamp, source and missing-data status.
- Supporting forecast values needed by the 0–48 hour map slider.

### `risk_engine`
Responsible for:
- Classifying wind, rain and snow independently.
- Applying the load-dependent wind rules.
- Combining condition classifications into a checkpoint risk.
- Calculating route-level Severe miles, High miles and average risk.
- Ranking route alternatives deterministically.
- Marking routes that contain No Travel checkpoints.

## 3.2 Suggested service layout

Keep business logic in services, not views.

```text
routing/
  services/
    route_service.py
    checkpoint_service.py
    arrival_time_service.py
    providers/
      base.py
      here_provider.py
  serializers.py
  views.py
  urls.py
  models.py

weather/
  services/
    forecast_service.py
    providers/
      base.py
      open_meteo_provider.py
  serializers.py
  views.py
  urls.py
  models.py

risk_engine/
  services/
    classification.py
    scoring.py
    recommendation.py
  serializers.py
  views.py
  urls.py
  models.py
```

This is a suggested structure. Keep the implementation simple and avoid creating empty abstractions that are not needed.

## 3.3 Trip calculation orchestration

Recommended backend flow:
1. Validate origin, destination, departure timestamp, load weight and checkpoint interval.
2. Resolve origin and destination to coordinates if necessary.
3. Request up to three route alternatives.
4. Normalize provider routes and route geometry.
5. Generate checkpoints along each route at the chosen interval, including the destination endpoint where useful.
6. Calculate cumulative distance from the route start for each checkpoint.
7. Estimate checkpoint arrival time using the route's travel-time profile. If detailed provider leg/segment durations are available, use them; otherwise use a documented interpolation method based on cumulative route distance and total duration.
8. Request weather for each checkpoint at its estimated arrival time.
9. Normalize weather units and classify each checkpoint.
10. Calculate route-level metrics and sort route alternatives.
11. Return route options, checkpoints, risk metrics, forecast metadata and recommendation.

Do not assume constant speed is exact. If using interpolation, mark it as an estimate and make the calculation method testable.

## 3.4 Error handling

Return clear, actionable API errors for:
- Invalid input.
- Origin/destination not found.
- No route found.
- Routing provider unavailable or rate-limited.
- Weather provider unavailable.
- Forecast not available for a checkpoint/time.
- Partial provider data.
- Invalid or unsupported departure time.

Do not convert provider failures into fabricated low-risk weather values. A route with missing weather must be identified as incomplete/unknown and must not silently appear safer than a fully evaluated route.

## 3.5 Performance

- Batch weather requests when provider supports it.
- Deduplicate identical coordinate/time requests where appropriate.
- Set HTTP timeouts and bounded retries.
- Cache provider responses only with a cache key that includes coordinate, forecast time and relevant provider/model metadata; respect provider terms and freshness.
- Avoid recalculating routes when only a map presentation control changes.
- Keep route geometry and checkpoint data in a format the frontend can render efficiently.

## 3.6 Security

- Validate and bound all user inputs.
- Keep provider credentials server-side except for public map tokens designed for browser use.
- Do not expose stack traces or secrets in API responses.
- Configure production CORS to the actual frontend origin.
- Use HTTPS in deployment.
