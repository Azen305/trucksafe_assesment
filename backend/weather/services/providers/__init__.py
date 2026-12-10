"""Weather provider adapters (docs/02 2.4: the weather boundary)."""

from .open_meteo import (
    HOURLY_VARIABLES,
    MAX_LOCATIONS_PER_REQUEST,
    WIND_VARIABLE,
    LocationHourlySeries,
    OpenMeteoProvider,
    WeatherProvider,
    WeatherProviderUnavailableError,
    WeatherRateLimitError,
    WeatherResponseError,
    WeatherSample,
    build_forecast_params,
    parse_forecast_response,
)

__all__ = [
    "HOURLY_VARIABLES",
    "MAX_LOCATIONS_PER_REQUEST",
    "WIND_VARIABLE",
    "LocationHourlySeries",
    "OpenMeteoProvider",
    "WeatherProvider",
    "WeatherProviderUnavailableError",
    "WeatherRateLimitError",
    "WeatherResponseError",
    "WeatherSample",
    "build_forecast_params",
    "parse_forecast_response",
]
