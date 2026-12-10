"""
The risk engine owns behaviour, not storage (docs/03 3.1, docs/07).

Classification, load rules, checkpoint scoring and route ranking are pure
functions in ``risk_engine.services`` (added in Stage 2). Their results are
persisted on ``routing.RouteOption`` and ``routing.RouteCheckpoint`` because
those metrics are produced together with the route and are fully reproducible
from checkpoint data (docs/04 4.1: ``RouteRiskSummary`` "may be stored or
calculated on demand"). Adding a separate risk table would duplicate data
without a clear reason, so this app intentionally declares no models.
"""
