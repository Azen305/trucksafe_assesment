"""Weather provider adapters and sampling helpers.

Callers should import from here, not from module paths, so vendor files can be
rearranged without touching the orchestration layer (mirrors
``risk_engine.services``).
"""

from .providers.open_meteo import (
    OpenMeteoProvider,
    WeatherProvider,
    WeatherProviderUnavailableError,
    WeatherRateLimitError,
    WeatherResponseError,
    WeatherSample,
)

__all__ = [
    "OpenMeteoProvider",
    "WeatherProvider",
    "WeatherProviderUnavailableError",
    "WeatherRateLimitError",
    "WeatherResponseError",
    "WeatherSample",
]
