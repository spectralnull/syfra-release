"""Export the public backtest results from the Factory's current or saved report."""

import json
import re
from pathlib import Path

from .journal import ResearchError


def export_results(root, campaign_id):
    if not isinstance(campaign_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,254}", campaign_id):
        return None
    root = Path(root)
    for path in (root / "factory.json", root / "campaigns" / campaign_id / "factory.json"):
        try:
            with path.open(encoding="utf-8") as handle:
                report = json.load(handle)
        except FileNotFoundError:
            continue
        except (ValueError, OSError) as exc:
            if path.parent == root:
                continue  # An archived campaign can still be exported independently.
            raise ResearchError("Não foi possível ler o relatório salvo do Factory.", 503) from exc
        if not isinstance(report, dict) or report.get("campaign_id") != campaign_id:
            continue
        approved = report.get("approved")
        if approved is None:
            continue  # A receipt can be accepted before the first results are published.
        if not isinstance(approved, list) or any(
            not isinstance(row, dict) or row.get("campaign_id", campaign_id) != campaign_id
            for row in approved
        ):
            raise ResearchError("O relatório do Factory contém aprovações inconsistentes.", 409)
        return {
            "status": report.get("status"),
            "updatedAt": report.get("updated_at"),
            "contractsTotal": report.get("universe_total"),
            "contractsTested": report.get("completed"),
            "candidatesTested": report.get("candidates_tested"),
            "approvedCount": len(approved),
            **({"destinationReplay": report["destinationReplay"]} if "destinationReplay" in report else {}),
            **({"whatIf": report["whatIf"]} if "whatIf" in report else {}),
            **({"mining": report["mining"]} if "mining" in report else {}),
            "approvedStrategies": [{
                "strategyId": row.get("strategy_id") or row.get("id"),
                "symbol": row.get("symbol"),
                "holdBars": row.get("hold_bars"),
                **({"backtestLeverage":row["backtest_leverage"], "leverageBySide":row["leverage_by_side"],
                    "liquidationModel":row["liquidation_model"], "liquidations":row["liquidations"],
                    "finalEquity":row["final_equity"], "fundingUsdt":row["net_funding_usdt"]}
                   if row.get("backtest_leverage") else {}),
                **({"exitMode": row["exit_mode"]} if row.get("exit_mode") else {}),
                **({"riskRewardMultiple": row["risk_multiple"]} if row.get("risk_multiple") is not None else {}),
                "zoneSource": row.get("zone_source"),
                "ruleVersion": row.get("rule_version"),
                **({"strategyParameters": row.get("strategy_parameters"), "timeframe": row.get("timeframe"),
                    "ruleHash": row.get("rule_hash"), "warmupBars": row.get("warmup_bars")}
                   if row.get("exit_mode") in ("sma_atr_delayed_v1", "stop_and_reverse", "signal_exit") else {}),
                **({"seriesHashes": row["series_sha256"], "openPosition": row["open_position"],
                    "realizedNetUsdt": row["realized_net_usdt"], "unrealizedUsdt": row["unrealized_usdt"],
                    "feesUsdt": row["fees_usdt"], "slippageUsdt": row["slippage_usdt"],
                    "fundingUsdt": row["net_funding_usdt"], "finalEquity": row["final_equity"]}
                   if row.get("exit_mode") in ("stop_and_reverse","signal_exit") else {}),
                **({"roiExit":row["roi_exit"], "roiStatistics":row.get("roi_statistics"),
                    "roiHistory":row.get("roi_history")} if "roi_exit" in row else {}),
                **({"whatIf": row["whatIf"]} if "whatIf" in row else {}),
                "netProfitFactor": row.get("profit_factor"),
                "maxDrawdownPct": row.get("max_drawdown_pct"),
                "trades": row.get("trades"),
            } for row in approved],
        }
    return None
