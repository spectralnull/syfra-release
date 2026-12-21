"""macOS uses spawn. Recreate Syfra's process-local callbacks before evaluating any contract."""
import multiprocessing
from concurrent.futures import ProcessPoolExecutor


def initialize(state, leveraged, nominal):
    from research import leverage_worker, stock_worker, sweep_factory, worker

    stock_worker.install_profile()
    leverage_worker.install_profile()
    import campaign
    sweep_factory.install(campaign)
    stock_worker.install_factory(campaign)
    if leveraged:
        leverage_worker.install_factory(state)
    elif nominal:
        worker.install_nominal_replay()


def pool(workers, state, profile):
    return ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"),
                               initializer=initialize,
                               initargs=(state, "backtestLeverage" in profile.get("research_profile", {}),
                                         profile.get("default_backtest_leverage") == 1))
