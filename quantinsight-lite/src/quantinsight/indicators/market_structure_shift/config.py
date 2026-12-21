"""Versioned inputs for the Market Structure Shift indicator."""
from quantinsight.indicators.foundation import (
    IndicatorParameterDefinition as Parameter,
    IndicatorParameterType as Type,
)

ID = "market_structure_shift"
VERSION = "1.0.0"
EVENTS = ("bullish_mss", "bearish_mss", "bullish_bos", "bearish_bos")

PROFILES = {
    "Responsive": (2, 2, 0.03, 0.35, 0.18, 0.50, 0.55),
    "Balanced": (3, 3, 0.05, 0.50, 0.25, 0.55, 0.60),
    "Conservative": (5, 5, 0.08, 0.75, 0.35, 0.60, 0.65),
}
_CUSTOM_FIELDS = (
    ("custom_left", "Swing left bars", Type.INTEGER, 1, 20, 1),
    ("custom_right", "Swing right bars", Type.INTEGER, 1, 20, 1),
    ("custom_break_buffer_atr", "Break buffer / ATR", Type.NUMBER, 0, 5, 0.01),
    ("custom_min_structure_range_atr", "Minimum structure range / ATR", Type.NUMBER, 0, 20, 0.10),
    ("custom_min_body_atr", "Minimum break body / ATR", Type.NUMBER, 0, 10, 0.05),
    ("custom_min_body_ratio", "Minimum body / candle range", Type.NUMBER, 0, 1, 0.05),
    ("custom_min_close_location", "Minimum close location", Type.NUMBER, 0.50, 1, 0.05),
)
CUSTOM_KEYS = tuple(field[0] for field in _CUSTOM_FIELDS)

_EVENT_GROUP = "01 · Event Confirmation"
_STRUCTURE_GROUP = "02 · Market Structure"
_CUSTOM_GROUP = "03 · Custom Structure"
_VISUAL_GROUP = "visual · Structure"

COMPUTATION_PARAMETERS = (
    Parameter(key="event_confirmation", label="Signal confirmation", type=Type.SELECT,
              default_value="Bar Close", group=_EVENT_GROUP, options=("Bar Close", "Intrabar"),
              description="Intrabar events on a provisional candle may disappear before close."),
    Parameter(key="mss_profile", label="Structure profile", type=Type.SELECT, default_value="Balanced",
              group=_STRUCTURE_GROUP, options=(*PROFILES, "Custom")),
    Parameter(key="mss_confirm_with", label="Break with", type=Type.SELECT, default_value="Close",
              group=_STRUCTURE_GROUP, options=("Close", "Wick")),
    Parameter(key="require_break_quality", label="Require displacement candle", type=Type.BOOLEAN,
              default_value=True, group=_STRUCTURE_GROUP),
    Parameter(key="mss_atr_length", label="ATR length", type=Type.INTEGER, default_value=14,
              group=_STRUCTURE_GROUP, minimum=2, maximum=200, step=1),
    *(
        Parameter(key=key, label=label, type=kind, default_value=default, group=_CUSTOM_GROUP,
                  minimum=minimum, maximum=maximum, step=step)
        for (key, label, kind, minimum, maximum, step), default in zip(
            _CUSTOM_FIELDS, PROFILES["Balanced"]
        )
    ),
)

PARAMETERS = (
    *COMPUTATION_PARAMETERS,
    Parameter(key="show_mss", label="Show MSS", type=Type.BOOLEAN,
              default_value=True, group=_VISUAL_GROUP),
    Parameter(key="show_bos", label="Show BOS", type=Type.BOOLEAN,
              default_value=False, group=_VISUAL_GROUP),
    Parameter(key="show_protected_levels", label="Show protected high / low", type=Type.BOOLEAN,
              default_value=True, group=_VISUAL_GROUP),
    Parameter(key="mss_bull_color", label="Bullish structure", type=Type.COLOR,
              default_value="#66c2a5", group=_VISUAL_GROUP),
    Parameter(key="mss_bear_color", label="Bearish structure", type=Type.COLOR,
              default_value="#f23645", group=_VISUAL_GROUP),
    Parameter(key="mss_history", label="Recent MSS to keep", type=Type.INTEGER, default_value=4,
              group=_VISUAL_GROUP, minimum=1, maximum=12, step=1),
    Parameter(key="mss_extend_bars", label="MSS line extension", type=Type.INTEGER, default_value=8,
              group=_VISUAL_GROUP, minimum=0, maximum=50, step=1),
    Parameter(key="mss_line_width", label="MSS line width", type=Type.INTEGER, default_value=2,
              group=_VISUAL_GROUP, minimum=1, maximum=4, step=1),
    Parameter(key="show_status_table", label="Show status dashboard", type=Type.BOOLEAN,
              default_value=False, group=_VISUAL_GROUP),
)
DEFAULTS = {parameter.key: parameter.default_value for parameter in PARAMETERS}
