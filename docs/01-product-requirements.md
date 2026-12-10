# 1. Product Requirements

## 1.1 Product summary

TruckSafe is a weather-aware truck route planning web application. It helps a truck driver compare route options using weather conditions, vehicle load weight and travel time, and identify the safest available route.

The application is a decision-support tool. It does not build its own road-routing engine; it uses a third-party routing API.

## 1.2 Primary user workflow

1. The user enters an origin and destination.
2. The user selects a departure date and time.
3. The user enters the truck load weight in pounds (lb).
4. The user requests route options.
5. The backend obtains three route alternatives from a routing provider.
6. The backend samples weather along each route at the selected checkpoint interval and uses estimated arrival time at each checkpoint to obtain the relevant forecast.
7. The backend classifies weather risk at each checkpoint using the supplied weather and load rules.
8. The backend calculates route-level risk metrics and ranks the routes.
9. The frontend displays all route options, checkpoints, risk levels, ETAs and summaries on a map.
10. The user can inspect a weather heatmap along the trip corridor and move a forecast slider covering 0–48 hours.

## 1.3 User inputs

| Input | Required | Description |
|---|---:|---|
| Origin | Yes | Starting location; support place/address search and selection. |
| Destination | Yes | End location; support place/address search and selection. |
| Departure date/time | Yes | Planned departure date and time. |
| Load weight | Yes | Truck load weight in pounds (lb), used by load-dependent wind rules. |

The UI must validate required values and invalid load weights before requesting route options.

## 1.4 Required application behaviour

### Route alternatives
- Generate three route options using a third-party routing API.
- Do not implement a road-routing engine from scratch.
- Retain route geometry, distance, estimated duration and any provider route identifiers needed for diagnostics.
- If the provider returns fewer than three valid alternatives, report the actual number returned. Do not fabricate routes.

### Weather checkpoints
- Sample weather along each route at 10, 25 or 50 mile intervals.
- Use the truck's estimated arrival time at each checkpoint when requesting or selecting weather forecast data.
- Keep checkpoint coordinates, route distance from origin, estimated arrival time, weather values and calculated risk together.
- Ensure the sampling interval is explicit and consistent for a route calculation.

### Risk
- Apply the exact wind, rain, snow and load thresholds in `07-risk-and-recommendation.md`.
- Preserve the individual condition classifications as well as the combined checkpoint risk.
- A No Travel result must not be presented as a safe route.

### Recommendation
Rank routes by the following priority, in order:
1. Fewest Severe miles.
2. Fewest High miles.
3. Lowest average risk.
4. Shortest travel time.

This is lexicographic priority: a lower-priority metric must not outweigh a worse result in a higher-priority metric.

### Map and route summaries
- Display all available route options.
- Display route geometry, checkpoints, risk levels and ETAs.
- Provide a summary for each route, including distance, travel time and risk metrics.
- Clearly identify the recommended route and explain the ranking metrics.

### Weather heatmap
- Display a weather heatmap along the trip corridor.
- Provide a forecast time slider covering 0–48 hours.
- The slider must update the displayed forecast layer to the selected forecast offset.
- Make clear whether the slider represents hours after departure or hours from the current time. Recommended interpretation: hours after the planned departure time, unless product owner clarifies otherwise.

## 1.5 Non-functional priorities

The evaluation weights are:
- Routes, weather, risk and recommendation logic: 40%.
- UI, map, heatmap smoothness and performance: 40%.
- Code quality: 15%.
- Documentation and walkthrough: 5%.

Prioritize correctness, clarity and predictable behaviour over extra features.

The map and heatmap should remain responsive. Avoid unnecessary API calls, repeated full-route recalculations and excessive rendering of large geometry/checkpoint collections.

## 1.6 Deliverables

- GitHub repository.
- Hosted application.
- 5–10 minute Loom walkthrough.

## 1.7 Out of scope unless explicitly requested

- Building a custom road-routing engine.
- Driver accounts, fleet management, dispatch, payments or unrelated business features.
- Claiming a route is guaranteed safe.
- Inventing weather data when forecast coverage is unavailable.
