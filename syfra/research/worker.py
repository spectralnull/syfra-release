"""Install Syfra's process-local adapters before starting the selected worker."""
import sys
from functools import wraps

from . import leverage_worker, stock_worker


def install_nominal_replay():
    """Install the 1x simulation in a pool process without changing the wallet policy."""
    import paper_replay
    import roi_replay

    timer, roi = paper_replay.simulate_paper, roi_replay.replay

    def simulation(params):
        return dict(params, paperExecution=dict(params["paperExecution"], leverage=1))

    def timed(*args, profile, **kwargs):
        return timer(*args, profile=simulation(profile), **kwargs)

    def target(markets, signals, spec, symbol, terms, source, start, end, profile, **kwargs):
        return roi(markets, signals, spec, symbol, terms, source, start, end, simulation(profile), **kwargs)

    # Only the simulation receives a copy. Approved strategies retain their wallet policy.
    paper_replay.simulate_paper, roi_replay.replay = timed, target
    return timer, roi


def install_paper_default(campaign):
    """Keep Paper wallet leverage out of the Factory's nominal and slot replays."""
    import paper_replay
    import roi_replay

    schedule = campaign.schedule

    @wraps(schedule)
    def run(state, workers, gate, profile, data_root, cache, symbols, rows, publish, **options):
        research = profile.get("research_profile", {})
        paper = research.get("paperExecution", {})

        def evaluate():
            return schedule(state, workers, gate, profile, data_root, cache, symbols, rows, publish, **options)

        # Equity sizing already uses 1x. Explicit policies have their own versioned ledger.
        if ("backtestLeverage" in research or research.get("backtestSizing") == "available_equity"
                or paper.get("leverage", 1) == 1):
            return evaluate()

        # Never mix a legacy checkpoint with a new sizing convention on resume.
        pin = cache.parent / "backtest-default.json"
        if not pin.exists():
            if rows:
                return evaluate()
            campaign.save(pin, {"leverage": 1})
        if campaign.load(pin) != {"leverage": 1}:
            raise ValueError("Perfil histórico de alavancagem incompatível com esta campanha.")
        profile["default_backtest_leverage"] = 1
        timer, roi = install_nominal_replay()
        try:
            return evaluate()
        finally:
            paper_replay.simulate_paper, roi_replay.replay = timer, roi

    campaign.schedule = run


def main():
    # Install before importing callbacks by value in the native worker.
    stock_worker.install_profile()
    if sys.argv[1] == "factory":
        from . import sweep_factory
        # campaign imports the normalizer by value.
        leverage_worker.install_profile()
        import campaign
        sweep_factory.install(campaign)
        install_paper_default(campaign)
        stock_worker.install_factory(campaign)
    elif sys.argv[1] == "monitor":
        from pathlib import Path
        import paper
        stock_worker.install_monitor(paper, Path(sys.argv[2]).resolve())
    leverage_worker.main()


if __name__ == "__main__":
    main()
