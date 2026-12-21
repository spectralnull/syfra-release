"""Common portfolio/execution UI metadata for the shared OHLC bracket engine."""
from quantinsight.backtest.ohlc_bracket import BracketBacktestConfig
from quantinsight.strategies.foundation import StrategyParameterDefinition as Parameter, StrategyParameterType as Type

_CONFIG = BracketBacktestConfig()
BRACKET_EXECUTION_PARAMETERS = (
    Parameter(key="initial_cash", label="Trading Capital (quote asset)", type=Type.NUMBER,
        default_value=_CONFIG.initial_cash, minimum=0.000000001, step=100, group="portfolio"),
    Parameter(key="leverage", label="Leverage (×)", type=Type.NUMBER,
        default_value=_CONFIG.leverage, minimum=1, maximum=100, step=1, group="portfolio"),
    Parameter(key="allocation_fraction", label="Capital per Trade (%)", type=Type.NUMBER,
        default_value=_CONFIG.allocation_fraction, minimum=0.000000001, maximum=1, step=0.01, group="portfolio", display_scale=100),
    Parameter(key="fee_rate", label="Fee Rate (%)", type=Type.NUMBER,
        default_value=_CONFIG.fee_rate, minimum=0, step=0.0001, group="portfolio", display_scale=100, ui_visible=False),
    Parameter(key='maker_fee_rate', label='Maker Fee (%)', type=Type.NUMBER,
        minimum=-1, maximum=1, step=.000001, group='fees', display_scale=100),
    Parameter(key='taker_fee_rate', label='Taker Fee (%)', type=Type.NUMBER,
        minimum=0, maximum=1, step=.000001, group='fees', display_scale=100),
    Parameter(key='fee_source', label='Fee Source', type=Type.STRING, group='fees', ui_visible=False),
    Parameter(key='fee_currency', label='Fee Currency', type=Type.STRING, group='fees', ui_visible=False),
    Parameter(key="slippage_bps", label="Slippage (basis points)", type=Type.NUMBER,
        default_value=_CONFIG.slippage_bps, minimum=0, maximum=9999, step=1, group="portfolio"),
    Parameter(key="force_close_last", label="Close at Final Candle", type=Type.BOOLEAN,
        default_value=_CONFIG.force_close_last, group="execution"),
    # Optional: old clients retain their strategy's use_breakeven semantics.
    Parameter(key="protection_mode", label="Profit Protection", type=Type.SELECT,
        options=('OFF', 'BREAKEVEN', 'R_FLOOR'),
        option_labels={'OFF': 'Off', 'BREAKEVEN': 'Breakeven', 'R_FLOOR': 'R-Floor'}, group='risk'),
    Parameter(key='r_floor_arm_at', label='Arm Protection at (R)', type=Type.NUMBER,
        minimum=.01, maximum=100, step=.1, group='risk'),
    Parameter(key='r_floor_floor', label='Protected Floor (R)', type=Type.NUMBER,
        minimum=0, maximum=100, step=.05, group='risk'),
    Parameter(key='r_floor_move_stop_to_be', label='Move Stop to Breakeven', type=Type.BOOLEAN, group='risk'),
    Parameter(key='r_floor_exit_policy', label='R-Floor Exit Execution', type=Type.SELECT,
        options=('STANDARD', 'MAKER_CHASE'), group='risk'),
)

# Opt-in for next-open strategies. The legacy signal-close mode is unchanged.
OPTIONAL_BRACKET_EXIT_PARAMETERS = (
    Parameter(key="use_stop_loss", label="Use Stop Loss", type=Type.BOOLEAN,
        default_value=True, group="risk"),
    Parameter(key="use_take_profit", label="Use Take Profit", type=Type.BOOLEAN,
        default_value=True, group="risk"),
)
