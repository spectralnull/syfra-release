"""Strategy definitions used by Syfra's Factory and Monitor."""
from .foundation import StrategyRegistry
from .open_close_cross_ema import OPEN_CLOSE_CROSS_EMA_DEFINITION, OpenCloseCrossEmaExecutor
from .sma_crossover import SMA_CROSSOVER_LONG_DEFINITION, SmaCrossoverLongExecutor


def build_builtin_strategy_registry() -> StrategyRegistry:
    registry = StrategyRegistry()
    registry.register(SMA_CROSSOVER_LONG_DEFINITION, SmaCrossoverLongExecutor())
    registry.register(OPEN_CLOSE_CROSS_EMA_DEFINITION, OpenCloseCrossEmaExecutor())
    return registry
