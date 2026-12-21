"""Exact public XRP fixture before and after installing the optional worker hooks."""
from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

from research.tests.test_stock_worker import AT, CLOSE, STEP, bar, page
from research.tests.test_sweep_v6_pipeline import SYMBOL, snapshot


def _factory(root, baseline):
    from research import leverage_worker, stock_worker, sweep_factory, worker
    # e15fc59 starts with the native leverage, Sweep and Paper defaults.
    (leverage_worker if baseline else stock_worker).install_profile()
    import campaign
    import market
    import research_profile as profiles
    sweep_factory.install(campaign)
    worker.install_paper_default(campaign)
    if not baseline:
        stock_worker.install_factory(campaign)
    catalog = snapshot(AT)
    raw = dict(profiles.DEFAULT_PROFILE, preset=profiles.V6_PRESET, oosDays=2, sweepExits="timed",
               paperExecution=dict(entryMode="market", exitMode="market"))
    packet = leverage_worker.prepare(raw, root)
    description = campaign.campaign_profile(catalog, packet["profile"])
    folder = root / "campaigns" / description["campaign_id"]
    market.save(folder / "catalog.json.gz", catalog.to_dict())

    def capture(route, **query):
        assert baseline, "the identical crypto campaign must reuse the original immutable capture"
        data = page(route, **query)
        if route == "funding/history":
            data["response"]["result"]["list"] = [
                dict(symbol=SYMBOL, fundingRate="0.0001", fundingRateTimestamp=str(t))
                for t in range(query["startTime"], query["endTime"]+1, 4*STEP)]
        return data

    with patch("market.page", side_effect=capture):
        result = campaign.run_symbol(root, SYMBOL, description, folder)
    assert result["status"] == "evaluated" and all(s["outcome"] == "PASS" for s in result["strategies"])
    evidence = market.load(folder / "evidence" / (SYMBOL + ".json.gz"))
    return dict(catalog=catalog.to_dict(), packet=packet, profile=description, result=result, evidence=evidence)


def _monitor(root, baseline):
    from research import leverage_worker, stock_worker
    (leverage_worker if baseline else stock_worker).install_profile()
    import paper
    if not baseline:
        stock_worker.install_monitor(paper, root)
    leverage_worker.install_monitor(paper, root)
    data = json.loads((root / "factory-proof.json").read_text())
    profile = data["packet"]["profile"]
    spec = dict(data["result"]["strategies"][0], entry_window_seconds=profile["entryWindowSeconds"])
    approvals = [paper.approval(s, spec["campaign_id"], profile) for s in data["result"]["strategies"]]
    assert all(approvals) and not paper.approval(dict(spec, rule_hash="changed"), spec["campaign_id"], profile)
    with (closing(sqlite3.connect(":memory:")) as db, closing(paper.Feed(db)) as feed,
          patch("market.milliseconds", return_value=CLOSE+100)):
        feed.catalog = snapshot(CLOSE)
        for i, t in enumerate(range(CLOSE-389*STEP, CLOSE, STEP)):
            feed.store_capture(SYMBOL, (dict(symbol=SYMBOL, list=[bar(i,t)]), t+STEP, t+STEP, t+STEP), t+STEP)
        signal = feed.signals(spec)
        assert signal["side"] == "long"
        state = paper.ledger(db)
        quote = dict(at=CLOSE+120, event=CLOSE+120, bid="1402.99", ask="1403.01",
                     last="1403", mark="1403", next_funding=CLOSE+STEP)
        assert paper.enter(db, state, spec, signal, quote)
        return dict(approvals=approvals, signal=signal, wallet=state,
                    fills=[json.loads(r[0]) for r in db.execute("SELECT value FROM fills")])


def compare(root, stage):
    from hashlib import sha256
    role, _, baseline = stage.partition("-")
    proof = (_factory if role == "factory" else _monitor)(root, bool(baseline))
    path = root / (role + "-proof.json")
    data = json.dumps(proof, sort_keys=True, allow_nan=False, default=str).encode()
    if baseline:
        path.write_bytes(data)
    else:
        before = json.loads(path.read_bytes())
        for key, value in json.loads(data).items():
            assert before[key] == value, (role, key)
        assert path.read_bytes() == data
        print(SYMBOL, role, "identical", sha256(data).hexdigest())
