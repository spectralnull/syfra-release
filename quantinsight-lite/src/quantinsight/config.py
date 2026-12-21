"""Configuration for public market data."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    request_timeout: float = 20.0


settings = Settings(request_timeout=float(os.getenv("QUANTINSIGHT_REQUEST_TIMEOUT", "20")))
