"""Create an adapter from a host-defined account with references to environment secrets."""

from .bingx import BingX
from .bybit import Bybit
from .credentials import resolve_credentials
from .venue_http import HOSTS, VenueError, now_ms, request


def build_venue(config, *, allow_writes=False, transport=request, clock=now_ms, catalog_root=None):
    venue, environment = config["venue"], config["environment"]
    if (venue, environment) not in HOSTS:
        raise VenueError("Unsupported execution venue or environment")

    key, secret = resolve_credentials(
        config.get("api_key_ref") or config.get("apiKeyRef"),
        config.get("secret_key_ref") or config.get("secretKeyRef"),
    )
    adapter = (Bybit if venue == "bybit" else BingX)(
        venue,
        environment,
        key,
        secret,
        allow_writes is True,
        transport,
        clock,
        config.get("expected_uid_sha256") or config.get("expectedUidSha256"),
    )
    if venue == "bingx" and catalog_root is not None:
        from .catalog import catalog_status, lookup_pair

        adapter.permission_state_dir = catalog_root
        adapter.lookup_pair = lambda symbol: lookup_pair(catalog_root, environment, symbol, at=clock())
        adapter.catalog_status = lambda: catalog_status(catalog_root, environment, at=clock())
    if venue == "bingx" and (config.get("source_key_ref") or config.get("sourceKeyRef")):
        (adapter.source_key,) = resolve_credentials(config.get("source_key_ref") or config["sourceKeyRef"])
    return adapter
