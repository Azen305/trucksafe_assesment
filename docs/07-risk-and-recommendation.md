# 7. Risk Classification and Route Recommendation

This document preserves the thresholds supplied in the project brief.

## 7.1 Weather classification thresholds

### Wind speed

| Risk | Threshold |
|---|---|
| Low | `< 25 mph` |
| Moderate | `25–34 mph` |
| High | `35–44 mph` |
| Severe | `45–54 mph` |
| No Travel | `>= 55 mph` |

### Rain rate

| Risk | Threshold |
|---|---|
| Low | `< 0.10 in/hr` |
| Moderate | `0.10–0.25 in/hr` |
| High | `0.25–0.50 in/hr` |
| Severe | `0.50–1.00 in/hr` |
| No Travel | `> 1.00 in/hr` |

### Snow rate

| Risk | Threshold |
|---|---|
| Low | `< 0.5 in/hr` |
| Moderate | `0.5–1.0 in/hr` |
| High | `1.0–2.0 in/hr` |
| Severe | `2.0–3.0 in/hr` |
| No Travel | `> 3.0 in/hr` |

## 7.2 Boundary convention requiring explicit implementation

The brief's decimal ranges share written endpoints (for example, rain 0.10–0.25 and 0.25–0.50). To avoid overlap, implement half-open intervals consistently, with each boundary belonging to the higher category:

- Wind: `<25`, `[25,35)`, `[35,45)`, `[45,55)`, `>=55`.
- Rain: `<0.10`, `[0.10,0.25)`, `[0.25,0.50)`, `[0.50,1.00]`, `>1.00`.
- Snow: `<0.5`, `[0.5,1.0)`, `[1.0,2.0)`, `[2.0,3.0]`, `>3.0`.

This convention preserves the supplied category endpoints and removes ambiguity. Confirm with the product owner if exact boundary ownership is expected to differ.

## 7.3 Load rules

Apply these additional wind rules based on load weight:

- Wind `>=55 mph` → No Travel for any load.
- Wind `45–54 mph` AND load `>30,000 lb` → No Travel.
- Wind `35–44 mph` AND load `>40,000 lb` → Severe.

Use strict `>` for the load comparisons because the brief explicitly says greater than. Thus exactly 30,000 lb does not trigger the `>30,000` rule, and exactly 40,000 lb does not trigger the `>40,000` rule.

These load rules modify wind risk. Do not apply them to rain or snow unless the product owner supplies additional rules.

## 7.4 Combined checkpoint risk

The brief does not explicitly define how to combine wind, rain and snow into one checkpoint risk.

Recommended deterministic rule:
- Classify each condition independently.
- Apply load rules to wind.
- Combined checkpoint risk is the highest severity among wind, rain and snow.
- Severity order: Low < Moderate < High < Severe < No Travel.
- If any required condition is missing, preserve it as unknown. Do not treat missing data as Low. If some conditions are known and one is missing, expose partial status and avoid claiming a fully evaluated checkpoint.

This is a recommendation to make implementation deterministic; obtain product-owner confirmation if a different combination method is required.

## 7.5 Risk score for average risk

The brief asks for lowest average risk but does not prescribe a numeric scale.

Recommended scale:
- Low = 0
- Moderate = 1
- High = 2
- Severe = 3
- No Travel = route restriction, not a normal average score
- Unknown = no numeric score

Calculate the average over evaluated route distance or consistently weighted checkpoint segments, not simply the unweighted number of checkpoints if segment lengths differ. Document the chosen method.

## 7.6 Severe miles and High miles

Count route miles exposed to each combined checkpoint risk. Recommended approach:
- Treat each checkpoint as representing the route segment from the previous checkpoint to this checkpoint.
- Assign that segment the checkpoint's risk, or use a clearly documented midpoint/segment interpolation method.
- Sum segment lengths classified Severe for `severe_miles`.
- Sum segment lengths classified High for `high_miles`.
- Do not double-count the same segment in both categories.
- Keep No Travel miles separate and mark the route as containing a No Travel condition.

The project brief does not define the exact spatial extent represented by a checkpoint. The segment attribution method is therefore an implementation assumption and must be documented.

## 7.7 Route ranking

Sort lexicographically by:
1. `severe_miles` ascending.
2. `high_miles` ascending.
3. `average_risk_score` ascending.
4. `travel_time_seconds` ascending.

A route with 0 severe miles always outranks one with a positive number of severe miles, regardless of travel time, because the priorities are ordered.

### No Travel handling

The brief gives No Travel thresholds but does not explicitly state how a route containing a No Travel checkpoint participates in ranking.

Recommended safety behaviour:
- Mark any route containing a No Travel checkpoint as `contains_no_travel = true`.
- Do not label it safe or recommend it as the best safe route.
- Prefer routes without No Travel conditions.
- If every returned route contains No Travel, show that no evaluated route is recommended as safe and explain why.
- Keep the supplied four ranking metrics visible for comparison among otherwise eligible routes.

Confirm this policy with the product owner if the expected evaluation rubric defines a different behaviour.

## 7.8 Explainability

For each route, expose:
- Severe miles.
- High miles.
- Average risk.
- Travel time.
- No Travel status.
- Weather-data completeness.
- Main reason it ranked above/below another route.

Do not show a single opaque “safety score” without the component metrics.
