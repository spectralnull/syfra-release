"""Export one V6 Paper observation stream without starting or controlling any services."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def stream(wallet, candles, campaign):
    if "zustmme.bybit.pivot_sweep.v6-" not in campaign:
        raise ValueError("Expected the specific Sweep V6 Paper campaign ID")
    uri = lambda path: path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri(wallet), uri=True)) as db, closing(
        sqlite3.connect(uri(candles), uri=True)
    ) as feed:
        db.execute("BEGIN")
        feed.execute("BEGIN")
        fills = {}
        for raw, in db.execute(
            "SELECT value FROM fills WHERE json_extract(value, '$.campaign_id')=? ORDER BY id",
            (campaign,),
        ):
            row = json.loads(raw)
            if row["action"] == "open":
                key = (row["strategy_id"], row["receipt_id"])
                if key in fills:
                    raise ValueError("Repeated admission for a Paper receipt")
                fills[key] = row
        for seq, raw in db.execute(
            "SELECT id,value FROM observations WHERE json_extract(value, '$.campaign_id')=? ORDER BY id",
            (campaign,),
        ):
            obs = json.loads(raw)
            for side, receipt in obs["receipts"].items():
                features = receipt.get("features", {})
                audit = features.get("sweep_v6")
                if not audit:
                    yield {"sequence": seq, "strategy_id": obs["strategy_id"], "side": side,
                           "status": "missing_audit", "bar_end": obs["bar_end"], "campaign": campaign}
                    continue
                opened = audit["open_ms"]
                bar = feed.execute(
                    "SELECT payload,received FROM observed_bars WHERE symbol=? AND opened=?",
                    (obs["symbol"], opened),
                ).fetchone()
                received = features.get("bar_received_ms")
                decided = features.get("evaluated_ms", receipt["available_at"])
                fill = fills.pop((obs["strategy_id"], receipt["id"]), None)
                if (opened+900000 != obs["bar_end"] or
                    (received is not None and not obs["bar_end"] <= received <= decided) or
                    (fill and (fill["at_ms"] < decided or receipt["outcome"] != "PASS" or not audit["v6a"]))):
                    raise ValueError("Impossible Paper chronology or ineligible execution")
                status = ("missing_bar" if not bar else
                          "missing_receipt_time" if received is None else
                          "changed_receipt" if received != bar[1] else "recorded")
                yield dict(campaign=campaign, sequence=seq, strategy_id=obs["strategy_id"],
                           symbol=obs["symbol"], event_id=audit["event_id"], side=side,
                           status=status, opened_ms=opened, closed_ms=obs["bar_end"],
                           raw_ohlc=json.loads(bar[0])[1:5] if bar else None, received_ms=received,
                           decision_ms=decided, valid_until=receipt.get("valid_until"),
                           receipt_id=receipt["id"], outcome=receipt["outcome"], reasons=receipt["reasons"],
                           v5=audit["v5"], v6a=audit["v6a"], memory=audit.get("memory"),
                           disposition=obs.get("paper_entry_reason"), simulated_entry=fill)
        if fills:
            raise ValueError("Unmatched Paper entries in the campaign")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wallet", type=Path)
    parser.add_argument("candles", type=Path)
    parser.add_argument("campaign")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    # An existing export is never overwritten. A failed read cannot publish a partial file.
    tmp = args.output.with_name(args.output.name + ".partial")
    if args.output.exists():
        parser.error("choose a fresh export path")
    with tmp.open("x", encoding="utf-8") as target:
        for record in stream(args.wallet, args.candles, args.campaign):
            target.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
    tmp.rename(args.output)
