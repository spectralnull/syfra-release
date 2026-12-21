"""Read-only local dashboard for the QuantInsight campaign and its paper account."""
import argparse
import json
import mimetypes
import os
import sqlite3
import zlib
from contextlib import closing
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

WEB = Path(__file__).resolve().parent / "web"


def read_state(path):
    try:
        with path.open(encoding="utf-8") as stream:
            snapshot = json.load(stream)
        if not isinstance(snapshot, dict):
            raise ValueError("formato inválido")
        return snapshot
    except FileNotFoundError:
        return {"status": "starting"}
    except (OSError, ValueError) as error:
        return {"status": "error", "errors": [f"{path.name}: {error}"]}


def candidate(row, coverage=None):
    fields = ("symbol", "zone_source", "outcome", "profit_factor", "max_drawdown_pct", "trades", "hold_bars",
              "reasons", "ledger_complete", "final_equity")
    reasons = list(dict.fromkeys((row.get("reasons") or []) + (row.get("data_issues") or [])))
    if "incomplete_derivative_history_at_price_candidate" in reasons and coverage:
        counts = [side.get("reasons", {}) for side in coverage.values()]
        details = [code for code in ("cvd_normalized_delta_unavailable", "conflicting_oi_evidence",
                                      "oi_change_pct_unavailable", "funding_rate_unavailable")
                   if any(side.get(code, 0) for side in counts)]
        if details:
            reasons = [r for r in reasons if r not in {"incomplete_oos_ledger", "incomplete_derivative_history_at_price_candidate"}]
            reasons.extend(details)
    if row.get("data_issues"):
        reasons = [r for r in reasons if r != "incomplete_oos_ledger"]
    return {**{key: row.get(key) for key in fields}, "reasons": reasons, "strategy": row.get("strategy_id")}


def factory_view(state):
    result = {key: val for key, val in state.items() if key not in {"recent", "approved"}}
    results = []
    for item in state.get("recent", []):
        if item.get("strategies"):
            results.extend(candidate(row, item.get("coverage")) for row in item["strategies"])
        else:
            results.append({"symbol": item.get("symbol"), "zone_source": item.get("zone_source"), "outcome": item.get("status"),
                            "reasons": [item.get("reason", "")]})
    result.update(processed=state.get("completed"), results=results,
                  approved_summary=[candidate(row) for row in state.get("approved", [])])
    return result


def monitor_view(state):
    def normalize(position):
        return {**position, "qty": position.get("qty", position.get("quantity")),
                "pnl": position.get("pnl", position.get("unrealized_pnl_usdt"))}

    return {**state, "equity": state.get("equity_usdt"),
            "initial_capital": state.get("initial_balance_usdt"),
            "realized_pnl": state.get("realized_pnl_usdt"),
            "unrealized_pnl": state.get("unrealized_pnl_usdt"),
            "updated_at": state.get("heartbeat_at"),
            "positions": [normalize(row) for row in state.get("positions", [])],
            "trades": state.get("trades", [])}


def system_unit(name):
    """Read systemd's unit state even if a worker died before its next snapshot."""
    import subprocess
    try:
        result = subprocess.run(["systemctl", "--user", "show", "zustmme-" + name + ".service",
                                 "-p", "ActiveState", "-p", "LoadState"],
                                capture_output=True, text=True, timeout=2)
        fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        return fields.get("ActiveState") if fields.get("LoadState") == "loaded" else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def heatmap_status(path, symbol, now_ms):
    state = {"symbol": symbol, "status": "waiting"}
    db_path = path / "heatmaps" / (symbol + ".sqlite")
    if db_path.is_file():
        try:
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
                row = db.execute("""SELECT end_ms, published_ms, frame, reason FROM frames
                                    WHERE published_ms IS NOT NULL ORDER BY id DESC LIMIT 1""").fetchone()
            if row:
                end, published, blob, reason = row
                frame = json.loads(zlib.decompress(blob))
                status = frame["status"]
                if status == "valid" and now_ms >= frame["valid_until_ms"]:
                    status = "stale"
                state.update(status=status, reason=reason, interval_end_ms=end, published_ms=published,
                             cluster_count=len(frame["clusters"]))
        except (sqlite3.Error, KeyError, OSError, TypeError, ValueError, zlib.error):
            state["status"] = "unavailable"
    return state


def status(path):
    factory = factory_view(read_state(path / "factory.json"))
    monitor = monitor_view(read_state(path / "monitor" / "status.json"))
    for name, section in [("factory", factory), ("monitor", monitor)]:
        unit = system_unit(name)
        section["service_state"] = unit
        terminal = section.get("status") in {"complete", "completed", "completed_with_errors", "finished"}
        if unit in {"inactive", "failed", "deactivating"} and not terminal:
            section["status"] = "offline"
        elif not terminal and section.get("updated_at"):
            heartbeat = datetime.fromisoformat(section["updated_at"])
            if (datetime.now(timezone.utc) - heartbeat).total_seconds() > 120:
                section["status"] = "stale"
    books = factory.get("profile", {}).get("entry_rule_parameters", {}).get("zone_sources", {}).get("heatmap_estimated", [])
    now = datetime.now(timezone.utc)
    monitor["heatmaps"] = [heatmap_status(path, symbol, int(now.timestamp() * 1000))
                           for symbol in books if symbol.endswith("USDT") and Path(symbol).name == symbol]
    return {"updated_at": now.isoformat(),
            "mode": "paper", "factory": factory, "monitor": monitor}


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        self.serve(send_body=True)

    def do_HEAD(self):
        self.serve(send_body=False)

    def serve(self, send_body):
        route = urlsplit(self.path).path
        if route == "/api/status":
            body = json.dumps(status(self.server.state_dir), ensure_ascii=False, allow_nan=False).encode()
            content_type = "application/json; charset=utf-8"
        else:
            source = (WEB / (route[1:] or "index.html")).resolve()
            if not source.is_relative_to(WEB) or not source.is_file() or any(
                    part.startswith(".") for part in source.relative_to(WEB).parts):
                return self.send_error(HTTPStatus.NOT_FOUND)
            body = source.read_bytes()
            content_type = mimetypes.guess_type(str(source))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def log_message(self, fmt, *args):
        if args and isinstance(args[0], str) and args[0].startswith("GET /api/status ") and args[1] == "200":
            return
        super().log_message(fmt, *args)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--state-dir", type=Path, default=os.environ.get(
        "ZUSTMME_STATE_DIR", str(Path(__file__).resolve().parent / ".state")))
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Dashboard) as server:
        server.state_dir = args.state_dir.resolve()
        print(f"zustmme disponível em http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
