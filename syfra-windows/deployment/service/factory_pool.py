"""Bootstrap Syfra's Factory policies in Windows processes with fresh interpreters."""
from concurrent.futures import ProcessPoolExecutor
from functools import partial, wraps

from research import leverage_worker, sweep_factory
from research.worker import install_nominal_replay, install_paper_default


def configure_factory(state, profile, *, child=False, nominal=False):
    leverage_worker.install_profile()
    import campaign
    sweep_factory.install(campaign)
    if not child:
        # Only the service uses the Syfra replay policies. Preserve the standalone
        # Paper entry point and its independent engine qualification.
        schedule = campaign.schedule

        @wraps(schedule)
        def schedule_with_pool(state, workers, gate, profile, *args, **options):
            options.setdefault("pool_type", partial(
                ProcessPoolExecutor, initializer=initialize_pool,
                initargs=(state, profile.get("research_profile") or {},
                          profile.get("default_backtest_leverage") == 1)))
            return schedule(state, workers, gate, profile, *args, **options)

        campaign.schedule = schedule_with_pool
        install_paper_default(campaign)
    if "backtestLeverage" in profile:
        from research import backtest_leverage
        backtest_leverage.validate(profile)
        leverage_worker.install_factory(state)
    elif child and nominal:
        install_nominal_replay()
    return campaign


def initialize_pool(state, profile, nominal):
    # A spawned interpreter does not inherit the parent's replay or sweep hooks.
    configure_factory(state, profile, child=True, nominal=nominal)
