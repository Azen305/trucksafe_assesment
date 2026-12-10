# 6. Routing, Checkpoint and Weather Logic

## 6.1 Route alternatives

- Send origin, destination and truck-relevant vehicle parameters to the routing provider.
- Request three alternatives where supported.
- Use a truck profile / truck routing mode rather than a passenger-car profile where the provider supports it.
- Normalize each route to: geometry, distance in miles, duration, provider ID and any segment/leg timing data.
- If only one or two alternatives are returned, show only those and explain that fewer alternatives were available.

The brief does not specify truck dimensions, height, width, axle count or hazardous-material restrictions. Do not invent these as user inputs. Use only provider-required defaults that are safe and clearly documented, or ask the product owner if required values are missing.

## 6.2 Checkpoint interval

The brief says weather should be sampled every 10 / 25 / 50 miles.

Recommended interpretation: provide a selected interval with allowed values `10`, `25` or `50` miles, defaulting to 10 miles for finer coverage. Confirm this interpretation if the evaluator expects all three sampling intervals to be run simultaneously.

For a route of length `D` miles and interval `I` miles:
- Generate checkpoints at cumulative distances `I`, `2I`, `3I`, ... while less than `D`.
- Include the destination endpoint as a final checkpoint if it is not already represented.
- Consider including the origin as an initial sample if useful, but do not count it as a full interval checkpoint.
- Interpolate each checkpoint coordinate along the route geometry by distance, not by vertex index.

## 6.3 Estimated arrival time

For each checkpoint, calculate cumulative travel time from route start to that checkpoint.

Preferred:
- Use provider segment/leg duration or route travel-time data to estimate elapsed time to the checkpoint.

Fallback:
- Interpolate elapsed time using cumulative route distance divided by total route distance, multiplied by total route duration.
- Mark the method as estimated and test it.

`checkpoint_arrival = departure_time + estimated_elapsed_time`.

Use that timestamp to select/request weather forecast data. Do not use the weather at the time the API request happens as a substitute for weather at the truck's estimated arrival.

## 6.4 Weather fields and normalization

The risk rules require:
- Wind speed: mph.
- Rain rate: inches per hour.
- Snow rate: inches per hour.

Check provider semantics carefully. Some weather APIs return precipitation amount over an interval rather than an instantaneous rate. Do not treat precipitation amount as inches/hour unless the provider's documented interval and units support that conversion.

Normalize values before classification. Preserve null/missing values as unknown; do not convert null to zero.

## 6.5 Forecast availability

The heatmap slider spans 0–48 hours. Confirm the selected provider offers the required hourly forecast horizon for the requested trip and geography.

If forecast coverage does not reach a checkpoint arrival time:
- Mark that checkpoint's forecast as unavailable.
- Explain the limitation in the UI.
- Do not silently reuse a different hour or invent conditions.
- Do not rank incomplete data as if it were known to be low risk.

## 6.6 Heatmap data

The heatmap should represent forecast conditions along the route corridor at the selected forecast offset. Choose and document the variable represented by the heatmap (for example, wind, precipitation or a selected weather layer). If multiple variables are offered, provide a clear layer selector.

A heatmap should be based on actual forecast data and geographic positions. It must not be a decorative gradient unrelated to provider values.
