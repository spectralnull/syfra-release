"""Check parameters with the BingX VST test-order route."""

import argparse
import secrets
from functools import partial
from pathlib import Path

from .store import ExecutionError, host_accounts
from .venue_http import VenueError, decimal
from .venues import build_venue


def validate(account, symbol, side, quantity, price, venue_factory=build_venue):
    if not account or account["venue"] != "bingx" or account["environment"] != "vst":
        raise VenueError("Select a BingX VST host account")
    if side not in ("buy", "sell"):
        raise VenueError("Invalid test order side")
    venue = venue_factory(account, allow_writes=True)
    instrument = venue.instrument(symbol)
    qty, limit = decimal(quantity, positive=True), decimal(price, positive=True)
    if qty % instrument["step"] or limit % instrument["tick"]:
        raise VenueError("Test quantity or limit does not match the venue increment")
    if not instrument["canOpen"] or qty < instrument["minQty"] or qty * limit < instrument["minNotional"]:
        raise VenueError("Requested test is outside instrument limits")
    venue.test_order(instrument["symbol"], side, qty, limit, "check" + secrets.token_hex(12), False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accounts", type=Path, required=True, help="Host account registry")
    parser.add_argument("--account", required=True, help="BingX VST account alias ID")
    parser.add_argument(
        "--symbol", required=True, help="Bybit signal contract in the current VST intersection"
    )
    parser.add_argument("--side", choices=("buy", "sell"), required=True)
    parser.add_argument("--qty", required=True, help="Quantity in the base asset")
    parser.add_argument("--price", required=True, help="Limit price in USDT")
    args = parser.parse_args(argv)
    try:
        registry = host_accounts(args.accounts)
        validate(
            registry.get(args.account),
            args.symbol,
            args.side,
            args.qty,
            args.price,
            partial(build_venue, catalog_root=args.accounts.parent),
        )
    except (ExecutionError, VenueError) as exc:
        parser.exit(1, str(exc) + "\n")
    except Exception:  # noqa: BLE001 -- provider exceptions may contain private request parameters
        parser.exit(1, "Invalid or unavailable exchange response\n")
    print("BingX VST accepted the test-order parameters.")


if __name__ == "__main__":
    main()
