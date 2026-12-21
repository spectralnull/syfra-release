"""BingX bid/ask observations attached to the entry attempt that sampled them."""

from decimal import Decimal
from research.validation import V6_PRESET
from .account_worker import worker_feature
from .store import ExecutionError

BINGX_SPREAD_WARNING_BPS = Decimal("5")


def require_entry_worker(db, policy, heartbeat, *, research_terms=None, account=None, methods=None):
    def supports(feature):
        return worker_feature(db, feature, heartbeat, account=account)

    if (research_terms or {}).get("destinationReference") and not supports("destination_replay_worker"):
        raise ExecutionError("Atualize o executor para validar a referência por contrato e lado.", 409)
    if V6_PRESET in (research_terms or {}).get("campaignId", "") and not supports("bingx_order_types_worker"):
        raise ExecutionError("Atualize o executor BingX para validar recibos do Sweep V6-A.", 409)
    if policy.get("exitMode") == "sweep_wick_3r":
        feature = "bingx_sweep_execution_worker" if account and account["venue"] == "bingx" else "sweep_bracket_worker"
        if not supports(feature):
            raise ExecutionError("Atualize o executor para proteger as saídas pelo pavio com alvo de 3R.", 409)
    if policy.get("positionSizing") == "margin_per_slot" and not supports("monitor_margin_worker"):
        raise ExecutionError("Atualize o executor para dimensionar as entradas do Monitor por margem.", 409)
    if ("marginPerSlotUsdt" in policy or "marginPerSlotUsdt" in (research_terms or {})) and not supports("fixed_margin_slot_worker"):
        raise ExecutionError("Atualize o executor BingX para aplicar a margem fixa por posição.", 409)
    if "authorizedEntryWindowSeconds" in policy:
        if not supports("position_sizing_worker"):
            raise ExecutionError("Atualize o executor para aplicar o dimensionamento autorizado por vaga.", 409)
    elif (policy.get("useVenueLeverage") or (research_terms or {}).get("useVenueLeverage")) and not supports("mss_execution_worker"):
        raise ExecutionError("Atualize o executor BingX para aplicar a política do preset MSS.", 409)
    if research_terms and "bybitEntrySpreadCapBps" in research_terms and not supports("bybit_entry_spread_cap_worker"):
        raise ExecutionError("Atualize o executor para aplicar o spread máximo da pesquisa na Bybit.", 409)
    if (policy.get("exactLeverage") or research_terms and "maxLeverage" in research_terms) and not supports("research_leverage_worker"):
        raise ExecutionError("Atualize o executor para aplicar a alavancagem da pesquisa.", 409)
    if policy.get("bybitEntryMode") and not supports("bybit_market_entry_worker"):
        raise ExecutionError("Atualize o executor para usar entradas a mercado no Monitor da Bybit.", 409)
    if (policy.get("bingxEntryMode") in ("limit_gtc", "fok") or
            methods and any(methods[k]["mode"] == "fok" for k in ("entry", "exit"))):
        if not supports("bingx_order_types_worker"):
            raise ExecutionError("Atualize o executor BingX para usar as validades de ordem selecionadas.", 409)
    new_bingx_mode = policy.get("bingxEntryMode") == "market" or policy.get("bingxExitMode") == "gtc_chase"
    if new_bingx_mode and not supports("bingx_sweep_execution_worker"):
        raise ExecutionError("Atualize o executor BingX para usar entrada a mercado ou Chase no alvo.", 409)
    if policy.get("bingxEntryMode") == "passive_gtc_chase" and not supports("monitor_passive_chase_worker"):
        raise ExecutionError("Atualize o executor para usar GTC passiva com Chase no Monitor da BingX.", 409)
    if "bingxEntrySpreadCapBps" in policy and not supports("bingx_entry_spread_cap_worker"):
        raise ExecutionError(f"Atualize o executor para aplicar o spread máximo de {policy['bingxEntrySpreadCapBps']} bps na BingX.", 409)
    if methods is not None:
        if not supports("monitor_methods_worker"):
            raise ExecutionError("Atualize o executor para aplicar os métodos salvos do Monitor.", 409)
        if "protection" in methods:
            from .bingx_protection import WORKER_CAPABILITY

            if not supports(WORKER_CAPABILITY):
                raise ExecutionError("Atualize o executor BingX para aplicar a proteção salva do Monitor.", 409)
        if (account and account["venue"] == "bybit" and policy.get("exitMode") == "sweep_wick_3r"
                and methods["entry"]["mode"] == "market"):
            raise ExecutionError("Na Bybit, use entrada limite para combinar stop anexado e tolerância de slippage.", 409)


def attach_spreads(db, account, attempts):
    """Map attempt keys to public records. Older ledgers have no spread history."""
    if not attempts or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bingx_entry_spreads'"
    ).fetchone():
        return
    placeholders = ",".join("?" for _ in attempts)
    for key, receipt, symbol, value in db.execute(
        f"""SELECT attempt,receipt,symbol,spread_bps FROM bingx_entry_spreads
            WHERE account=? AND attempt IN ({placeholders})""", (account, *attempts),
    ):
        record = attempts[key]
        if receipt == record["receiptId"] and symbol == record["symbol"]:
            record["spreadBps"] = value


def worker_warning_threshold(db, heartbeat):
    if heartbeat is None or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bingx_spread_worker'"
    ).fetchone():
        return None
    match = db.execute("SELECT 1 FROM bingx_spread_worker WHERE id=1 AND heartbeat=?", (heartbeat,))
    return str(BINGX_SPREAD_WARNING_BPS) if match.fetchone() else None
