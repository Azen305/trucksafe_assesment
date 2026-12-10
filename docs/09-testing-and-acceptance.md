# 9. Testing and Acceptance Criteria

## 9.1 Backend unit tests

### Weather threshold tests

Test just below, exactly at and just above every boundary:
- Wind: 25, 35, 45, 55 mph.
- Rain: 0.10, 0.25, 0.50, 1.00 inches/hour.
- Snow: 0.5, 1.0, 2.0, 3.0 inches/hour.

Also test representative values inside each band and negative/invalid/missing values.

### Load-rule tests

- Wind >=55 mph gives No Travel for any load.
- Wind 45–54 mph and load >30,000 lb gives No Travel.
- Wind 45–54 mph and load exactly 30,000 lb does not trigger that load rule.
- Wind 35–44 mph and load >40,000 lb gives Severe.
- Wind 35–44 mph and load exactly 40,000 lb does not trigger that load rule.
- Verify the chosen boundary convention.

### Combined risk tests

- Highest severity among conditions wins under the recommended rule.
- No Travel dominates other conditions.
- Missing weather remains Unknown/partial and is never treated as zero or Low.

### Route ranking tests

Test lexicographic order:
1. Severe miles dominate all lower-priority metrics.
2. If severe miles tie, High miles decide.
3. If severe and high miles tie, average risk decides.
4. If all risk metrics tie, travel time decides.
5. Test route No Travel handling separately.

### Checkpoint tests

- Checkpoints occur at the configured interval.
- Destination endpoint handling is correct.
- Coordinates are interpolated along geometry by distance.
- Distances are cumulative and measured in miles.
- Estimated arrival times are monotonic and based on departure plus elapsed route time.

## 9.2 Provider integration tests

Use mocked provider responses for automated tests. Do not make test suites depend on live API availability.

Verify:
- Three alternatives are requested where supported.
- Fewer than three returned alternatives are handled honestly.
- Provider units are normalized correctly.
- Forecast is requested/selected for checkpoint arrival time.
- Provider timeouts, rate limits and malformed responses are handled.
- Missing forecast coverage is surfaced rather than fabricated.

## 9.3 API tests

- Valid trip request returns route options and recommendation metadata.
- Invalid inputs return structured 400 responses.
- Provider failures return structured errors.
- Response timestamps contain timezone information.
- GeoJSON coordinate order is `[longitude, latitude]`.
- Risk fields and units match the API contract.

## 9.4 Frontend tests

- Form validation works.
- Loading and error states work.
- All returned routes are displayed.
- Route selection updates map emphasis.
- Checkpoint selection shows detailed weather, risk and ETA.
- Heatmap slider covers 0–48 hours and updates the layer.
- Missing forecast data is communicated clearly.
- Risk legend and text labels remain understandable without colour alone.

## 9.5 End-to-end acceptance checklist

The implementation is acceptable when:
- [ ] User can enter origin and destination.
- [ ] User can enter departure date/time and load weight.
- [ ] The system requests up to three truck route alternatives.
- [ ] Weather is sampled at the configured 10/25/50-mile interval.
- [ ] Weather is aligned to estimated checkpoint arrival time.
- [ ] Wind, rain and snow thresholds are correctly applied.
- [ ] Load-dependent wind rules are correctly applied.
- [ ] Severe miles, High miles and average risk are calculated and explained.
- [ ] Routes are ranked in the exact required priority order.
- [ ] No Travel and unknown forecast states are not presented as safe.
- [ ] Map shows routes, checkpoints, risk and ETAs.
- [ ] Weather heatmap is shown along the trip corridor.
- [ ] Forecast slider supports 0–48 hours.
- [ ] App handles provider errors and forecast gaps.
- [ ] GitHub repository, hosted application and 5–10 minute Loom walkthrough are delivered.
