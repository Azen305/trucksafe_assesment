# 8. Frontend and Map Specification

## 8.1 Main screen layout

Recommended desktop layout:
- Input panel for origin, destination, departure date/time, load weight and checkpoint interval.
- Route summary/comparison panel showing up to three routes.
- Main interactive map showing all route geometries and checkpoints.
- Forecast controls for heatmap layer and 0–48 hour slider.
- Checkpoint detail panel when a checkpoint or map marker is selected.

On smaller screens, use responsive stacked panels and preserve access to route comparison and map controls.

## 8.2 Trip form

Fields:
- Origin search/select.
- Destination search/select.
- Departure date and time.
- Load weight in pounds.
- Checkpoint interval selector: 10, 25 or 50 miles (recommended interpretation; confirm whether this should be a user control).

Validation:
- Required fields must be present.
- Origin and destination must resolve to valid locations.
- Load weight must be numeric and positive.
- Departure timestamp must include a known timezone/offset.
- Prevent duplicate submissions while a request is in progress.
- Show useful validation and provider error messages.

## 8.3 Route comparison

Show all route alternatives returned by the backend. Each route card/row should include:
- Route label/number.
- Distance.
- Estimated travel time.
- Estimated arrival time.
- Severe miles.
- High miles.
- Average risk.
- No Travel warning, if present.
- Weather-data completeness.
- Recommended indicator only when the backend has identified an eligible recommended route.

Selecting a route should emphasize its geometry and associated checkpoints without removing the other route options from the map.

## 8.4 Map layers

Required map content:
- All route geometries.
- Checkpoint markers.
- Checkpoint risk level.
- Checkpoint estimated arrival time.
- Selected route emphasis.
- Weather heatmap along the trip corridor.

Use consistent visual semantics for Low, Moderate, High, Severe, No Travel and Unknown. Include a visible legend. Do not rely on colour alone; use labels, symbols or accessible text.

## 8.5 Checkpoint interaction

When a user selects a checkpoint, show:
- Route name/number.
- Distance from origin.
- Estimated arrival time.
- Wind speed and wind classification.
- Rain rate and rain classification.
- Snow rate and snow classification.
- Combined risk.
- Load-rule adjustment, if triggered.
- Forecast source/time and any missing-data warning.

## 8.6 Heatmap and forecast slider

- Slider range: 0–48 hours.
- Display the selected forecast offset as text (for example, “6 hours after departure”).
- Update heatmap data for the selected offset.
- Debounce or throttle rapid slider changes where necessary.
- Avoid re-running route generation for every slider movement.
- Cache already fetched forecast slices where valid.
- Show a loading state while a new slice is being fetched.
- Show an unavailable state if the provider has no forecast for the selected time.
- Make the represented weather variable explicit (wind, precipitation or another supported layer).

Recommended interpretation: slider hours are relative to planned departure. Confirm this with the product owner if the intended meaning is different.

## 8.7 Performance and accessibility

- Avoid unnecessary React re-renders of the map.
- Keep map source/layer updates incremental where possible.
- Do not recreate all map layers on every slider event.
- Cluster checkpoints only if marker density makes the map unusable; selecting a cluster must allow access to its checkpoints.
- Ensure controls are keyboard accessible and have labels.
- Provide text equivalents for risk colours and map information.
- Handle loading, empty, partial and error states clearly.
