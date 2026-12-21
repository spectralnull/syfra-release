"""Terms shared by the MSS research bridge and its BingX campaign subscriber."""

import re

PRESET = "market_structure_shift@1.0.0"
BACKTEST_SIZING = "available_equity"
INITIAL_USDT = 100
ENTRY_WINDOW_SECONDS = 120
MAX_POSITIONS = 5
MAX_SPREAD_BPS = "15"
MONITOR_TERMS = {
    "positionSizing": "margin_per_slot",
    "useVenueLeverage": True,
    "bingxEntrySpreadCapBps": MAX_SPREAD_BPS,
}


def is_mss(profile):
    return isinstance(profile, dict) and profile.get("preset") == PRESET


PAPER_ORDERS = re.compile(
    r"\b(?:simule|simular|execute|executar|abra|abrir|ative|habilite)\b[^.!?;\n]{0,80}"
    r"\b(?:ordens?|posicao|posicoes|entradas?)\b"
)
PAPER_DESTINATION = re.compile(r"\b(?:paper|carteira|monitor)\b")
REFERENCE_ONLY = re.compile(
    r"\b(?:apenas|somente|so)\s+(?:os\s+)?sinais\b|"
    r"\b(?:nao|sem)\s+(?:simule|simular|execute|executar|abra|abrir|ative|habilite)\b"
)


def paper_orders_requested(text, answers):
    from .validation import plain

    # Later answers can explicitly change the purpose of the Paper Monitor.
    for message in reversed([text, *(answer["answer"] for answer in answers)]):
        normalized = plain(message)
        if REFERENCE_ONLY.search(normalized):
            return False
        if any(PAPER_ORDERS.search(clause) and PAPER_DESTINATION.search(clause)
               for clause in re.split(r"[!?;\n]|\.(?!\d)", normalized)):
            return True
    return False
