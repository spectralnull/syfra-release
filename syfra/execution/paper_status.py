"""Read the Monitor's wallet projection without invoking a wallet command."""

import argparse
import json
import runpy
import sqlite3
from pathlib import Path
from time import sleep

from .store import sqlite_busy


def paper_status(root, runtime):
    # Use the same ledger format, wallet checks and registry revision as the
    # installed Monitor. Its command-line handler discards SQLite result codes.
    try:
        wallets = runpy.run_path(str(runtime / "monitor" / "wallets.py"))
        read, wallet_error = wallets["status"], wallets["WalletError"]
    except (OSError, ImportError, KeyError, SyntaxError):
        return {"error": "Paper wallet status reader is unavailable.", "code": 503}

    for attempt in range(2):
        try:
            return read(root / "monitor")
        except wallet_error as exc:
            return {"error": str(exc), "code": exc.code}
        except sqlite3.Error as exc:
            if not sqlite_busy(exc):
                return {"error": "Paper wallet database could not be read.", "code": 503}
            if attempt:
                return {"error": "Paper wallet database remained busy after retry.", "code": 503}
            # The Monitor can hold the commit lock at the candle close. Read a
            # fresh snapshot after its existing busy timeout. Never retry writes.
            sleep(0.1)
        except OSError:
            return {"error": "Paper wallet database could not be read.", "code": 503}
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            return {"error": "Paper wallet ledger contains invalid data.", "code": 503}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    args = parser.parse_args()
    result = paper_status(args.state_dir, args.runtime)
    print(json.dumps(result, allow_nan=False))
    raise SystemExit(1 if "error" in result else 0)
