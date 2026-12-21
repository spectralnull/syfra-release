"""Syfra adapters for the installed controller, compiler and isolated worker processes."""
import json
from pathlib import Path
import sys

from . import backtest_leverage as policy


def install_profile():
    import research_profile as profiles

    if getattr(profiles, "syfra_leverage", None) == policy.SOURCE:
        return
    original = profiles.normalize_profile

    def normalize(raw):
        if not isinstance(raw, dict) or policy.FIELD not in raw:
            return original(raw)
        base = raw.copy()
        config = base.pop(policy.FIELD)
        result = dict(original(base), backtestLeverage=config)
        policy.validate(result)
        return result

    profiles.normalize_profile = normalize
    profiles.syfra_leverage = policy.SOURCE


def install_control(control):
    if getattr(control, "syfra_leverage", None) == policy.SOURCE:
        return
    dispatch, write = control.dispatch, control.atomic_json

    def issues(root):
        return [f"Atualize o {name} para usar alavancagem no backtest."
                for lock, status, name in (("control-supervisor.lock", "control-runtime.json", "controlador"),
                                          ("monitor/monitor.lock", "monitor/status.json", "Monitor"))
                if control.active_lock(root / lock)
                and control.read_json(root / status).get("backtest_leverage_source") != policy.SOURCE]

    def atomic(path, doc):
        if path.name == "control-runtime.json":
            doc = dict(doc, backtest_leverage_source=policy.SOURCE)
        return write(path, doc)

    def scoped(root, verb, obj, **kwargs):
        if verb == "research" and isinstance(obj, dict) and isinstance(obj.get("profile"), dict):
            profile = obj["profile"]
            if policy.FIELD in profile:
                pending = issues(root)
                if pending:
                    return 409, {"error": pending[0]}
                try:
                    policy.validate(profile)
                    if policy.snapshot(profile):
                        from .destination import frozen
                        frozen(root, profile, obj["periodEnd"])
                        if obj.get("paperEntries") is not False or not profile.get("runId"):
                            raise ValueError("scope")
                except (ValueError, KeyError, TypeError, OSError):
                    return 409, {"error": "Perfil ou captura de alavancagem do Factory inválidos."}
        code, body = dispatch(root, verb, obj, **kwargs)
        if verb == "capabilities" and code == 200:
            policy.publish(body)
            body["backtestLeverageIssues"] = issues(root)
        return code, body

    control.dispatch, control.atomic_json = scoped, atomic
    control.syfra_leverage = policy.SOURCE


def prepare(raw, root=None):
    from prepare_research import prepare as compile_signals
    from quantinsight.structure_flow.common import canonical_hash
    from .leveraged_ledger import native_strategy

    if policy.FIELD not in raw:
        return compile_signals(raw)
    signal_profile = raw.copy()
    config = signal_profile.pop(policy.FIELD)
    packet = compile_signals(signal_profile)
    profile = packet["profile"]
    profile[policy.FIELD] = config
    policy.validate(profile)
    if policy.snapshot(profile):
        from .destination import frozen
        snapshot = frozen(root, profile)
        multiples = {(1 if side == "long" else -1, value)
                     for c in snapshot["contracts"].values() for side, value in c["leverage"].items()}
    else:
        multiples = {(sign, config.get("multiplier", 1)) for sign in (-1, 1)}
    # The native signal AST stays identical to the one checked by Monitor.
    # The independent isolated-leg AST and frozen inputs are bound here.
    legs = [native_strategy(sign, n, 1).model_dump(mode="json") for sign, n in sorted(multiples)]
    packet.pop("compatibleModels", None)
    model = packet["model"]
    model["modelsHash"] = canonical_hash((model["modelsHash"], config, legs, policy.CAPABILITY))
    packet[policy.FIELD] = policy.CAPABILITY
    return packet


def install_factory(root):
    import ledger
    import paper_replay
    import roi_replay
    from market import STEP
    from .leveraged_ledger import replay
    from .destination import frozen, references

    original_timer, original_roi = ledger.simulate, roi_replay.replay
    original_paper = paper_replay.simulate_paper
    cache = {}

    def levels(profile):
        ref = policy.snapshot(profile)
        if ref is None:
            return None
        key = ref["sha256"]
        if key not in cache:
            cache[key] = references(frozen(root, profile))
        return cache[key]

    def timer(raw, markets, native, spec, hold, beginning, end, **kwargs):
        profile = kwargs.get("profile", {})
        if policy.FIELD not in profile:
            return original_timer(raw, markets, native, spec, hold, beginning, end, **kwargs)
        last = roi_replay.bars(raw["last"], spec.symbol, beginning, end, STEP)
        return replay(markets, native, spec, spec.symbol, ({"last": last}, STEP, {}), beginning, end,
                      profile, hold=hold, issues=kwargs.get("input_issues", ()), references=levels(profile))

    def paper(markets, extrema, directions, spec, start, end, **kwargs):
        profile = kwargs["profile"]
        if policy.FIELD not in profile:
            return original_paper(markets, extrema, directions, spec, start, end, **kwargs)
        last = {ts: (op, *extrema[ts], close) for ts, (op, close) in markets[0].items() if ts in extrema}
        return replay(markets, directions, spec, spec.symbol, ({"last": last}, STEP, {}), start, end,
                      profile, hold=kwargs["hold"], issues=kwargs.get("input_issues", ()))

    def margin(markets, signals, spec, symbol, terms, source, start, end, profile, *, issues=()):
        if policy.FIELD not in profile:
            return original_roi(markets, signals, spec, symbol, terms, source, start, end, profile, issues=issues)
        return replay(markets, signals, spec, symbol, source, start, end, profile, terms=terms,
                      issues=issues, references=levels(profile))

    ledger.simulate, roi_replay.replay, paper_replay.simulate_paper = timer, margin, paper


def install_monitor(monitor, root=None):
    protocols, admission = monitor.monitor_protocols, monitor.approval
    cached = {}

    def approval(row, campaign_id, research=monitor.DEFAULT_PROFILE):
        if row.get("backtest_leverage") != research.get(policy.FIELD):
            return False
        if policy.FIELD in research:
            try:
                config = research[policy.FIELD]
                policy.validate(research)
                if policy.snapshot(research):
                    from .destination import frozen
                    key = (research["runId"], config["snapshot"]["sha256"])
                    if key not in cached:
                        cached.clear()
                        cached[key] = frozen(root, research)["contracts"]
                    levels = cached[key][row["symbol"]]["leverage"]
                else:
                    levels = dict.fromkeys(("long", "short"), config.get("multiplier", 1))
                if (row.get("liquidation_model") != policy.CAPABILITY["liquidation"]
                        or row.get("leverage_by_side") != levels):
                    return False
            except (OSError, KeyError, TypeError, ValueError):
                return False
        return admission(row, campaign_id, research)

    monitor.approval = approval
    monitor.monitor_protocols = lambda: dict(protocols(), backtest_leverage_source=policy.SOURCE)


def main():
    from importlib.metadata import version
    import quantinsight
    from .alg_runtime import quantinsight_root

    if (version("mm-engine") != "0.0.219" or not
            Path(quantinsight.__file__).resolve().is_relative_to(quantinsight_root() / "src")):
        raise RuntimeError("O motor do Factory diverge do contrato do Syfra.")
    install_profile()
    role, state = sys.argv[1:3]
    root = Path(state).resolve()
    if role == "prepare-research":
        try:
            body = prepare(json.load(sys.stdin)["profile"], root)
            status = 200
        except (ValueError, ArithmeticError, TypeError, KeyError, OSError) as exc:
            status, body = 422, {"error": "Falha ao compilar o backtest. " + str(exc).splitlines()[0][:250]}
        print(json.dumps(dict(status=status, body=body), allow_nan=False))
    elif role == "factory":
        workers = sys.argv[3]
        from ops.control_state import ControlGate
        current = ControlGate(root).policy()
        profile = current.get("researchProfile") or {}
        if policy.FIELD in profile:
            policy.validate(profile)
            if policy.snapshot(profile):
                from .destination import frozen
                frozen(root, profile, current["periodEnd"])
            install_factory(root)
        import campaign
        sys.argv[1:] = ["--state-dir", str(root), "--workers", workers]
        campaign.main()
    elif role == "monitor":
        import paper
        install_monitor(paper, root)
        sys.argv[1:] = ["--state-dir", str(root)]
        paper.main()
    else:
        raise ValueError("Worker desconhecido.")


if __name__ == "__main__":
    main()
