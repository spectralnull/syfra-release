"""Public diagnostic messages. Never forward exception bodies, URLs or arbitrary receipt text."""

import re

from execution.account_errors import is_account_runtime_diagnostic
from execution.bingx_diagnostics import (
    STREAM_CHANGED, STREAM_CONNECTING, STREAM_FAILURES, is_bingx_request_diagnostic,
)
from execution.bybit import BYBIT_API_MESSAGES, USDT_WALLET_UNVERIFIED

BYBIT_KLINE_RATE_LIMIT = "Bybit kline: Too many visits. Exceeded the API Rate Limit."

# These identifiers are emitted by the Monitor and the QuantInsight evaluators.
SIGNAL_REASONS = frozenset(
    [
        "stock_session_closed",
        "stock_session_unknown",
        "stock_listing_revision_changed",
        "stock_unexpected_last_gap_or_unknown_session",
        "stock_last_not_tradable",
        "stock_producer_requires_contiguous_last",
        "stock_native_listing_changed",
        "stock_requires_native_destination_book",
        "last_candle_unavailable_by_deadline",
        "last_candle_received_after_deadline",
        "decision_deadline_missed",
        "bybit_kline_request_failed",
        "bybit_kline_deferred_by_rate_limit",
        "native_indicator_history_unavailable",
        "native_indicator_condition_failed",
        "no_ranked_wick_rejection",
        "opposing_wick_rejections",
        "no_wick_rejection",
        "opening_pivot_zones_unavailable",
        "intrabar_zone_change",
        "sweep_frame_missing",
        "sweep_frame_wrong_close",
        "sweep_frame_published_late",
        "sweep_search_incomplete",
        "sweep_context_unavailable",
        "coverage_missing_at_open",
        "coverage_publication_limit",
        "coverage_corrected_after_first_price_receipt",
        "coverage_source_mismatch_or_unavailable",
        "coverage_lease_gap",
        "coverage_source_slot_gap",
        "coverage_missing_final_source_slot",
        "missing_zones",
        "zone_book_mismatch",
        "zone_clock_provenance_mismatch",
        "price_basis_mismatch",
        "zone_frame_validity_elapsed",
        "zone_frame_not_known_at_bar_open",
        "zone_not_known_at_bar_open",
        "zone_expired_within_bar",
        "atr_warmup_or_late",
        "atr_zero",
        "opening_reference_inside_zone",
        "episode_capacity",
        "open_candle",
        "configuration_not_known_at_open",
        "expired_before_delivery",
        "pivot_candle_ttl_elapsed",
        "late_bar",
        "sma_long_setup_absent",
        "insufficient_sma_warmup",
        "long_only_strategy",
        "missing_or_invalid_ohlcv",
        "incomplete_contiguous_2h_history",
        "candle_still_open",
        "incorrect_sma_candle_market",
        "sma_history_unavailable_by_deadline",
        "factory_sma_history_digest_mismatch",
        "factory_sma_history_unavailable",
        "factory_sma_history_identity_mismatch",
        "factory_sma_history_not_yet_available",
        "sma_bar_in_factory_period",
        "missing_sma_protection_bar",
        "bullish_mss",
        "bearish_mss",
        "no_mss_pulse",
        "mss_indicator_invalid",
        "mss_history_unavailable_by_deadline",
        "mss_history_unavailable",
        "mss_bar_in_factory_period",
        "mss_active_listing_changed",
        "factory_mss_history_digest_mismatch",
        "factory_mss_history_identity_mismatch",
        "factory_mss_history_not_yet_available",
        "mss_candle_still_open_or_unaligned",
        "invalid_mss_ohlcv",
        "incomplete_contiguous_mss_last_history",
        "conflicting_mss_pulses",
    ]
)

HYPOTHETICAL_ORDER_TYPES = {
    "Hypothetical IOC entry": "Limit",
    "Hypothetical passive GTC entry": "Limit",
    "Hypothetical market entry": "Market",
}

PAPER_REASONS = {
    "health_consumed": "Strategy Health · sinal já bloqueado para esta entrada.",
    "health_unavailable": "Strategy Health · avaliação indisponível.",
    "admission_blocked": "The campaign was not accepting new paper entries.",
    "enrollment_bar": "The signal closed before the strategy could enter for this wallet.",
    "position_limit_reached": "This wallet reached the maximum number of simultaneous positions.",
    "position_already_open": "This wallet already has a position in the contract.",
    "order_pending": "This wallet already has a pending entry on the contract.",
    "order_already_recorded": "The paper wallet already recorded an order for this signal.",
    "spread_exceeds_limit": "The Bybit bid/ask spread exceeded the paper campaign limit.",
    "invalid_bracket_at_fill": "The simulated entry price does not define a valid sweep stop and target.",
    "funding_pending": "The wallet is waiting for funding reconciliation.",
    "stale_position_mark": "An existing position has a stale mark price.",
    "entry_window_expired": "The entry deadline expired.",
    "chase_window_expired": "The paper Chase expired and its remaining quantity was cancelled.",
    "ioc_unfilled": "The paper IOC found no executable volume at its limit.",
    "ioc_remainder_cancelled": "The paper IOC filled partially and its remaining quantity was cancelled.",
    "quote_unavailable": "An executable paper quote was unavailable.",
    "quote_before_signal": "The quote predates the signal.",
    "funding_due": "The quote crossed a funding settlement boundary.",
    "quantity_below_minimum": "The quantity or notional is below the contract minimum.",
    "insufficient_funds": "The paper wallet has insufficient available funds.",
    "same_bar_reentry": "The wallet already exited this contract on the same bar.",
}

# Use exact, locally-authored text for common issues, regardless of any other data in the record.
REASONS = frozenset(
    """
Invalid Bybit entry window.
Bybit rejected the entry outside its signed time window.
Awaiting a current Bybit execution quote.
Insufficient depth within the price bound. Waiting for liquidity within the signal window.
Signal expired while waiting for depth within the price bound.
Signal predates a confirmed user market close.
Duplicate receipt already waiting for liquidity.
Prazo de entrada encerrando. Cancelamento do saldo solicitado.
Prazo restante insuficiente para abrir uma GTC do Monitor.
Fill de entrada confirmado.
Fill parcial confirmado. Chase encerrado e cancelamento do saldo solicitado.
Fill parcial confirmado. Saldo cancelado e Chase encerrado.
Autorização ou seleção da campanha mudou. Cancelamento do Chase solicitado.
Ordem concluída na corretora.
Reposição encerrada. Cancelamento sem fills não confirmado.
O contrato autorizado para o Chase mudou.
A campanha precisa autorizar o Chase passivo na BingX.
A cotação do Chase antecede a disponibilidade do sinal.
Preço do Chase incompatível com o tick da BingX.
Outra posição ou ordem ocupa o contrato do Chase.
Limite de posições da campanha atingido.
Quantidade restante do Chase abaixo do mínimo ou da margem disponível.
A identidade da ordem do Chase não foi confirmada.
Verifique a conta BingX vinculada à ordem GTC do Monitor.
Ineligible Bybit receipt or campaign.
Receipt expired or predates the subscription.
Invalid Bybit receipt timing.
Signal bar predates the active subscription.
Bybit entry receipt expired before dispatch.
BingX entry failed local validation before dispatch.
Expired entry reservation released locally after empty BingX order and fill history.
The selected strategy's scheduled exit has already been reached.
Missing Bybit LAST price for the signal bar.
No eligible enrolled variants.
Stale market quote.
Invalid market quote timestamp.
An exchange position already occupies this contract.
An exchange order already occupies this contract.
Invalid Bybit ticker response timestamp
Unexpected Bybit ticker category
Mismatched Bybit ticker symbol
Invalid or crossed market depth.
Venue quote timestamps disagree.
Execution spread exceeds limit.
Bybit / execution price difference exceeds limit.
Bybit market entry: the authorized price tolerance is below one basis point and one tick.
Invalid venue fee rate.
Quantity below venue minimum or insufficient budget.
Insufficient depth within the price bound.
Contract outside the authorization.
Instrument, position count or bar already reserved.
Este contrato já tem uma posição ou ordem manual. Entrada do Monitor bloqueada no modo one-way.
Market quote predates the available decision.
Authorization or campaign changed.
Private account stream changed; reconcile before submitting.
Private account stream pending reconciliation.
Previous dispatch pending reconciliation.
A hypothetical entry for this closing bar was already recorded.
Bybit listing differs from the listing at the signal close.
BingX contract was not listed at the Bybit signal close.
No exact BingX USDT-M listing.
One-way mode must be confirmed.
Budget exceeds available USDT.
Defina a divisão de saldo Manual e Monitor em Configurações antes de operar esta conta.
Há exposição sem origem confirmada nesta conta. Aguarde a conciliação.
Reserve um saldo maior que zero para o Monitor em Configurações antes de iniciar a campanha.
Reserve um saldo maior que zero para ordens manuais em Configurações.
O valor da ordem excede o saldo manual disponível.
A alavancagem da corretora mudou ou não foi confirmada. Revise a ordem.
Valor manual inferior ao mínimo do contrato.
Quantidade superior ao máximo do contrato.
Confirmação expirada ou conta alterada.
O contrato está indisponível para negociação.
A identidade do contrato ou a permissão de saída mudou.
O contrato tem uma ordem pendente de conciliação.
O contrato está reservado para uma entrada do Monitor.
Já existe uma posição neste contrato.
A posição manual diverge da quantidade na corretora.
Quantidade de redução incompatível com a posição, passo ou limites do contrato.
Venue leverage unverified or above the account limit.
Venue leverage exceeds the authorized maximum.
Venue leverage could not be verified.
Venue leverage does not match the required leverage.
Confirmed leverage of 10x is required for this contract and side.
Account and attributed positions differ. Reconciliation required.
Unattributed open order on this account.
One-way mode and futures trading permission must be confirmed.
Exchange transport unavailable
Invalid exchange response
BingX coverage is unavailable or stale.
Venue read or reconciliation unavailable. Check the host account configuration.
Registro do Factory sem comprovação dos critérios OOS.
Unexpected funding history
latest closed candle unavailable
Supervisor heartbeat unavailable.
Research controller lock unavailable.
Research controller receipt or current selection unavailable.
Research execution destination unavailable.
Factory campaign unavailable.
Factory campaign changed. Existing exits retained; re-arm for new entries.
Order pending reconciliation. New entries suspended.
Venue did not confirm account identity.
Credentials belong to a different account.
Exchange account identity mismatch
Exchange clock out of tolerance
Invalid exchange decimal
Invalid exchange list
Missing or ambiguous exchange record
Exchange returned an unknown permission or mode
Unrecognized BingX API permissions response
Unrecognized BingX API permission list
Invalid BingX position side
Position mode or account exposure is ambiguous.
""".strip().splitlines()
)


# Only an exact state emitted by the worker can change the severity of a live incident.
ACCOUNT_STATES = {
    "Resume the research campaign before opening new live positions.": ("info", "research_paused"),
    "A research campaign selection is in progress.": ("warning", "research_selection_pending"),
    "Bybit signal publisher is unavailable or stale.": ("error", "signal_publisher_unavailable"),
    "Signal outbox remained locked during the read.": ("error", "signal_outbox_locked"),
    STREAM_CONNECTING: ("warning", "private_stream_connecting"),
    STREAM_CHANGED: ("warning", "private_stream_resync"),
    **dict.fromkeys(STREAM_FAILURES, ("error", "private_stream_unavailable")),
}


PUBLIC_CATEGORIES = {
    "incomplete_contiguous_last_history": "Contiguous Bybit candle history is incomplete.",
    "bingx 100419: o ip de origem": "BingX rejected the connection (100419). Check the account IP permissions.",
    "account credentials unavailable": "Account credentials are unavailable on the worker host.",
    "funding": "Funding records are unavailable for reconciliation.",
    "timeout": "The upstream operation timed out.",
    "timed out": "The upstream operation timed out.",
    "connection": "The upstream connection failed.",
    "permission": "The service could not verify permissions.",
    "reconcil": "Account or order reconciliation is required.",
    "history": "Historical data could not be verified.",
    "pivô": "The Monitor could not prepare pivot data.",
    "coleta de entradas": "The Monitor could not collect entry data.",
    "worker service:": "The worker service reported a failure.",
    "invalid approved list": "The Factory approval registry is invalid.",
}


_LEVERAGE_VALUE = r"[0-9]{1,29}(?:\.[0-9]{1,8})?"
_LEVERAGE_CONTRACT = r"[A-Z0-9][A-Z0-9-]{0,39} (?:LONG|SHORT)"
_LEVERAGE_REASON = re.compile(
    rf"(?:Leverage exceeds the authorized maximum for {_LEVERAGE_CONTRACT}\. "
    rf"Observed {_LEVERAGE_VALUE}x, maximum {_LEVERAGE_VALUE}x\."
    rf"|Leverage mismatch for {_LEVERAGE_CONTRACT}\. Observed {_LEVERAGE_VALUE}x, required {_LEVERAGE_VALUE}x\."
    rf"|Leverage unverified for {_LEVERAGE_CONTRACT}\. (?:Authorized maximum|Required) {_LEVERAGE_VALUE}x\.)"
)
_QUOTE_TIMING_REASON = re.compile(
    r"(?:(?:Bybit reference|Bybit execution|BingX execution) quote outside age limits\. "
    r"Exchange age -?[0-9]{1,16} ms, receipt age -?[0-9]{1,16} ms, allowed -1000 to [0-9]{1,5} ms\."
    r"|(?:Bybit reference|Bybit execution|BingX execution) quote predates the available signal by [0-9]{1,16} ms\."
    r"|Venue quote timestamps differ by [0-9]{1,16} ms, maximum [0-9]{1,5} ms\.)"
)
_BOOK_SPREAD_REASON = re.compile(
    r"(?:BingX execution|Bybit execution|Execution) bid/ask spread exceeds limit\. "
    r"Observed [0-9]{1,5}\.[0-9]{4} bps, maximum [0-9]{1,5}\.[0-9]{4} bps\."
)


def public_reason(raw, fallback):
    if not isinstance(raw, str):
        return fallback
    match = re.match(r"^Health v([0-9]{1,12}) · ", raw)
    if match:
        return "Strategy Health v" + match[1] + " · entrada bloqueada. Consulte System → Health."
    if (raw in REASONS or raw in ACCOUNT_STATES or raw in PUBLIC_CATEGORIES.values()
            or raw in BYBIT_API_MESSAGES.values() or raw == USDT_WALLET_UNVERIFIED
            or is_account_runtime_diagnostic(raw) or is_bingx_request_diagnostic(raw)
            or _LEVERAGE_REASON.fullmatch(raw) or _QUOTE_TIMING_REASON.fullmatch(raw)
            or _BOOK_SPREAD_REASON.fullmatch(raw)):
        return raw
    if re.fullmatch(r"(bingx|bybit) API code -?\d{1,10}|Exchange HTTP [1-5]\d\d", raw):
        return raw
    # Match common failure classes without returning any suffix from a service or a traceback.
    for token, message in PUBLIC_CATEGORIES.items():
        if token in raw.lower():
            return message
    return fallback


# These two conditions describe price/zone ambiguity at a known bar. Other reasons
# (including an undocumented reason alongside either one) can signal missing inputs.
CONTEXT_REASONS = frozenset(("intrabar_zone_change", "opening_reference_inside_zone"))
NO_SETUP_REASONS = frozenset(("native_indicator_condition_failed", "no_ranked_wick_rejection", "no_wick_rejection", "opposing_wick_rejections"))
PUBLIC_SIGNAL_LABELS = {
    "native_indicator_history_unavailable": "technical indicator inputs unavailable for this bar",
    "native_indicator_condition_failed": "the sweep passed but the native technical entry condition failed",
    "intrabar_zone_change": "liquidity zones changed during the candle",
    "opening_reference_inside_zone": "the opening price was inside a zone, making its side ambiguous",
    "opening_pivot_zones_unavailable": "no eligible pivot-zone snapshot at the candle open",
    "atr_warmup_or_late": "ATR was still warming up or unavailable in time",
    "bybit_kline_deferred_by_rate_limit": "candle request deferred by the Bybit rate limit",
}


def only_reasons(receipt, allowed):
    reasons = receipt.get("reasons")
    return isinstance(reasons, list) and bool(reasons) and all(
        isinstance(reason, str) and reason in allowed for reason in reasons
    )


def signal_reasons(receipt):
    reasons = receipt.get("reasons")
    if not isinstance(reasons, list):
        return []
    features = receipt.get("features")
    collection_error = features.get("collection_error") if isinstance(features, dict) else None
    labels = []
    for reason in reasons:
        if not isinstance(reason, str) or reason not in SIGNAL_REASONS:
            labels.append("unrecognized signal reason")
        elif reason in PUBLIC_SIGNAL_LABELS:
            labels.append(PUBLIC_SIGNAL_LABELS[reason])
        elif reason == "bybit_kline_request_failed" and collection_error == BYBIT_KLINE_RATE_LIMIT:
            labels.append("Bybit rate limit on the candle request")
        else:
            labels.append(reason.replace("_", " "))
    return list(dict.fromkeys(labels))


def signal_message(receipts):
    messages = []
    outcomes = set()
    for side in ("long", "short"):
        rec = receipts.get(side)
        if not isinstance(rec, dict) or rec.get("outcome") not in ("FAIL", "UNAVAILABLE"):
            continue
        outcomes.add(rec["outcome"])
        text = ", ".join(signal_reasons(rec)) or (
            "required signal data unavailable"
            if rec["outcome"] == "UNAVAILABLE"
            else "entry criteria not met"
        )
        messages.append((side, text))
    # A normal bar without a setup is not a warning or a rejected entry.
    if "UNAVAILABLE" not in outcomes:
        return None
    if len(messages) == 2 and messages[0][1] == messages[1][1]:
        message = "Long and short: " + messages[0][1]
    else:
        message = "; ".join(side.capitalize() + ": " + text for side, text in messages)
    context_only = len(messages) == 2 and all(
        only_reasons(receipts[side], CONTEXT_REASONS if receipts[side]["outcome"] == "UNAVAILABLE" else NO_SETUP_REASONS)
        for side, _ in messages
    )
    return "signal_unavailable", message + ".", "info" if context_only else "warning"
