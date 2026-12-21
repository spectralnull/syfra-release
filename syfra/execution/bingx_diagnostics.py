"""Public BingX REST operation names and allowed, locally authored failure details."""

import re


OPERATIONS = frozenset((
    "GET /openApi/account/v1/uid",
    "GET /openApi/v1/account/apiPermissions",
    "GET /openApi/swap/v3/user/balance",
    "GET /openApi/swap/v1/positionSide/dual",
    "GET /openApi/swap/v2/user/commissionRate",
    "GET /openApi/swap/v2/user/positions",
    "GET /openApi/swap/v2/trade/leverage",
    "GET /openApi/swap/v2/trade/openOrders",
    "GET /openApi/swap/v2/server/time",
    "GET /openApi/swap/v2/quote/contracts",
    "GET /openApi/swap/v1/tradingRules",
    "GET /openApi/swap/v2/quote/premiumIndex",
    "GET /openApi/swap/v2/quote/depth",
    "GET /openApi/swap/v1/ticker/price",
    "GET /openApi/swap/v2/trade/order",
    "POST /openApi/swap/v2/trade/order",
    "DELETE /openApi/swap/v2/trade/order",
    "POST /openApi/swap/v2/trade/order/test",
    "GET /openApi/swap/v2/trade/fillHistory",
    "GET /openApi/swap/v2/user/income",
    "GET /openApi/api/v3/capital/deposit/hisrec",
    "GET /openApi/api/v3/capital/withdraw/history",
    "POST /openApi/user/auth/userDataStream",
    "PUT /openApi/user/auth/userDataStream",
    "DELETE /openApi/user/auth/userDataStream",
))

IP_REFUSAL = (
    "BingX 100419: o IP de origem não está autorizado. "
    "Adicione o IP público de saída do host do syfra à lista de IPs permitidos desta chave na BingX."
)
INVALID_PARAMETERS = "API code 109400 (invalid request parameters)"
RATE_LIMIT = "API code 100410 (request rate limit exceeded)"
TIMESTAMP_MISMATCH = "API code 100421 (missing or mismatched timestamp)"
TIMESTAMP_WINDOW = "API code 109400 (timestamp outside the acceptance window)"
INVALID_TIMESTAMP = "API code 109400 (invalid timestamp parameter)"
INVALID_WINDOW = "API code 109400 (invalid recvWindow parameter)"

STREAM_CONNECTING = "BingX private stream is connecting. Live entries await reconciliation."
STREAM_CHANGED = "BingX private stream changed during reconciliation. A fresh account read is required."
STREAM_DISCONNECTED = "BingX private stream connection unavailable. Live entries are suspended."
STREAM_STALE = "BingX private stream heartbeat expired. Live entries are suspended."
STREAM_APP_STALE = "BingX WebSocket probe answered but private stream heartbeat expired. Live entries are suspended."
STREAM_IDENTITY = "BingX private stream account verification failed. Live entries are suspended."
STREAM_LEASE = "BingX private stream listen key unavailable or expired. Live entries are suspended."
STREAM_FRAME = "BingX private stream received an invalid account message. Live entries are suspended."
STREAM_FAILURES = frozenset((STREAM_DISCONNECTED, STREAM_STALE, STREAM_APP_STALE, STREAM_IDENTITY, STREAM_LEASE, STREAM_FRAME))
DETAILS = frozenset((
    IP_REFUSAL,
    INVALID_PARAMETERS,
    RATE_LIMIT,
    TIMESTAMP_MISMATCH,
    TIMESTAMP_WINDOW,
    INVALID_TIMESTAMP,
    INVALID_WINDOW,
    "transport timeout",
    "transport DNS failure",
    "transport TLS failure",
    "transport connection failure",
    "transport HTTP protocol failure",
    "transport unavailable",
    "invalid exchange response",
    "exchange response too large",
))


def bingx_parameter_error(message):
    # An exchange message can include the complete signed URL. Only expose a
    # locally authored category, and only for a reason named in the message.
    if not isinstance(message, str):
        return INVALID_PARAMETERS
    reason = message[:512].lower()
    if re.search(
        r"\btimestamp (?:for this request )?(?:is |was )?(?:outside|expired|too (?:old|early|late)|"
        r"ahead of|behind|mismatch|does not match)|\b(?:expired timestamp|timestamp mismatch)\b",
        reason,
    ):
        return TIMESTAMP_WINDOW
    if re.search(r"\b(?:bad|invalid|missing|null) timestamp\b|\btimestamp (?:is )?(?:invalid|missing)\b", reason):
        return INVALID_TIMESTAMP
    if re.search(r"\b(?:invalid recvwindow|recvwindow (?:must be|exceeds|is invalid))\b", reason):
        return INVALID_WINDOW
    return INVALID_PARAMETERS


def bingx_operation(method, resource):
    operation = method + " " + resource.partition("?")[0]
    return operation if operation in OPERATIONS else None


def is_bingx_request_diagnostic(value):
    if not isinstance(value, str) or len(value) > 300 or not value.startswith("BingX "):
        return False
    operation, _, detail = value[len("BingX "):].partition(": ")
    if operation == "GET /openApi/swap/v2/server/time" and re.fullmatch(
        r"clock out of tolerance \((?:round trip|offset) -?[0-9]{1,17} ms\)", detail
    ):
        return True
    return operation in OPERATIONS and (
        detail in DETAILS or re.fullmatch(r"HTTP [1-5][0-9]{2}|API code -?[0-9]{1,10}", detail) is not None
    )


def bingx_failure(operation, detail, fallback):
    message = f"BingX {operation}: {detail}"
    return message if is_bingx_request_diagnostic(message) else fallback
