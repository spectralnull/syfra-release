"""Bounded retry policy for idempotent public market-data reads."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import isfinite
from threading import Lock
import time
from urllib.parse import urlsplit

import requests
from requests.exceptions import RetryError


class ProviderQuotaError(RetryError):
    """Application-level rate limit returned inside a successful HTTP response."""


def checked_public_payload(url, payload, response):
    if isinstance(payload, dict):
        host = urlsplit(url).hostname or ""
        code = None
        if host.endswith(".bybit.com") and str(payload.get("retCode")) == "10006":
            code = "10006"
        elif host.endswith(".okx.com") and str(payload.get("code")) == "50011":
            code = "50011"
        elif host.endswith(".bingx.com") and str(payload.get("code")) == "100410":
            code = "100410"
        elif host == "futures.kraken.com":
            errors = payload.get("errors")
            if payload.get("error") == "apiLimitExceeded" or (isinstance(errors, list) and "apiLimitExceeded" in errors):
                code = "apiLimitExceeded"
        if code is not None:
            raise ProviderQuotaError(f"{host} provider rate limit {code}", response=response)
    return payload


class PublicReadRetry:
    def __init__(self):
        self._deferred = {}
        self._lock = Lock()

    def read(self, urls, fetch):
        for attempt, url in enumerate(urls):
            host = urlsplit(url).netloc
            with self._lock:
                remaining = self._deferred.get(host, 0) - time.monotonic()
            if remaining > 0:
                raise RetryError(f"{host} Retry-After cooldown, {remaining:.1f}s remaining")
            try:
                return fetch(url)
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError, ProviderQuotaError) as exc:
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None)
                banned = status == 418 and host.endswith(".binance.com")
                app_limit = isinstance(exc, ProviderQuotaError)
                if isinstance(exc, requests.HTTPError) and not banned and status not in (429, 500, 502, 503, 504):
                    raise
                fallback = 120 if banned else 2 if app_limit else 0.25 * 2 ** attempt
                delay = _retry_delay(response, fallback)
                if banned or delay > 30 or attempt + 1 == len(urls):
                    if banned or app_limit or status in (429, 503):
                        with self._lock:
                            self._deferred[host] = max(self._deferred.get(host, 0), time.monotonic() + delay)
                    raise
                time.sleep(delay)


def _retry_delay(response, fallback):
    headers = getattr(response, "headers", {})
    value = headers.get("Retry-After")
    if not value:
        reset_ms = headers.get("X-Bapi-Limit-Reset-Timestamp")
        if reset_ms is not None and str(reset_ms).isdigit() and len(str(reset_ms)) == 13:
            return max(0, int(reset_ms) / 1000 - time.time())
        return fallback
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            seconds = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return fallback
    return max(0.0, seconds) if isfinite(seconds) else fallback
