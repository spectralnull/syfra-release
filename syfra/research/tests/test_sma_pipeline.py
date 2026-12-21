"""Offline /pesquisa → native Factory → Paper wallet using the installed strategy runtime.

The agent tool call and public market responses are recorded test inputs. Factory
approval, MCP dispatch, the controller journal, fills and restart use real code.
"""
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

SYFRA = Path(__file__).resolve().parents[2]
SYMBOL = "BTCUSDT"
WALLET = "00-paper-wallet"


def research_and_factory(state):
    import campaign
    import numpy as np
    import sma_crossover as sma
    from market import load, save
    from monitor.wallets import command
    from ops.control import dispatch
    from ops.control_state import ControlGate
    from prepare_research import prepare
    from research import journal, mcp, service
    from test_sma_research import mixed_fixture, rows

    snapshot, meta, history, market_response = mixed_fixture()
    cut = snapshot.available_at_ms // 86_400_000 * 86_400_000
    pinned = datetime.fromtimestamp(cut / 1000, UTC)
    save(state / "catalogs" / (pinned.date().isoformat() + ".json.gz"), snapshot.to_dict())
    command(state / "monitor", {
        "action": "paper-create", "walletId": WALLET, "requestId": str(uuid4()),
        "expectedRevision": 0, "initialCapitalUsdt": "1000",
    })
    task = {
        "requestId": str(uuid4()), "expectedRevision": 0, "target": {"venue": "paper", "accountId": WALLET},
        "text": (
            "Use a SMA Crossover Long + RSI MA da QuantInsight em candles fechados de 2h. "
            "Mantenha os parâmetros da versão 1.0.0 e a saída original por ATR, alvo de 3R e breakeven em 1R. "
            "Teste BTCUSDT perpétuo da Bybit e encaminhe ao Monitor em paper se atender aos critérios "
            "de aprovação da campanha. "
            f"Use {meta['oos_days']} dias UTC completos fora da amostra, com taxa de 0 bps e slippage de 0 bps."
        ),
    }
    with patch("research.journal.datetime", wraps=datetime) as clock:
        clock.now.return_value = pinned
        submitted = journal.submit(state, task)
    requests = []

    def controller(verb, args=None):
        if verb == "prepare":
            return 200, prepare(args["profile"])
        return dispatch(state, verb, args, manager=lambda: None, ensure=lambda _, role: requests.append(role))

    @contextmanager
    def in_process_endpoint(schema, send, explore, require_motor):
        yield lambda packet: mcp.invoke(packet, schema, send, explore), None

    def recorded_agent(manifest, request, transport, token):
        assert request["body"] == task["text"]
        fields = ("preset", "oosDays", "symbolUniverse", "symbols", "feeBps", "slippageBps")
        selection = {key: meta["research_profile"][key] for key in fields}
        packet = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": mcp.NAME, "arguments": {"profile": selection, "explicitFields": list(selection)},
        }}
        response = transport(packet)["result"]
        assert not response["isError"], response
        return {"outcome": "tool_called"}

    with patch.object(service, "endpoint", in_process_endpoint), \
         patch("ops.control_state.time.time_ns", return_value=(cut + 1000) * 1_000_000):
        service.interpret(state, task["requestId"], submitted["version"], controller, recorded_agent)
    verdict = service.read_request(state, task["requestId"], controller)
    assert verdict["status"] == "accepted", verdict
    assert requests == ["control"]
    policy = ControlGate(state).policy()
    assert policy["paperWalletId"] == WALLET and policy["researchProfile"]["preset"] == sma.SMA_PRESET

    with patch("market.page", side_effect=market_response):
        campaign.start_campaign(state, policy["researchProfile"]["factoryCpuCores"])
    report = load(state / "factory.json")
    assert report["status"] == "completed" and report["approved_count"] == 1, report
    evidence = load(state / "campaigns" / report["campaign_id"] / "evidence" / (SYMBOL + ".json.gz"))
    assert len(evidence["reference"]["fills"]) == 4

    # A separate post-approval crossover, outside both warmup and OOS.
    future = rows(np.r_[np.linspace(189.5, 100, 220), np.linspace(100.2, 190, 160)], first=cut)
    replay = history + future
    events = sma.evaluate(SYMBOL, sma.candle_frame(replay), cut)
    event, = [row for row in events.values() if row["outcome"] == "PASS"]
    (state / "replay.json").write_text(json.dumps({"event": event, "candles": replay}))


def monitor(state):
    import market
    import paper
    import sma_crossover as sma
    import wallets
    from ops.control_state import ControlGate

    fixture = json.loads((state / "replay.json").read_text())
    event = fixture["event"]
    candles = {int(row[0]): row for row in fixture["candles"]}
    end = event["bar_end"]
    step = sma.STEP_MS
    gate = ControlGate(state)
    ledger = wallets.db_path(state / "monitor", WALLET)

    def cycle(feed, db, now):
        price = candles[now // step * step - step][4]
        tick = dict(at=now, event=now, last=price, mark=price, bid=price, ask=price,
                    bid_size="10000", ask_size="10000", next_funding=end + 7 * 86_400_000)
        with patch("paper.quote", return_value=tick), patch("market.milliseconds", return_value=now), \
             patch("paper.milliseconds", return_value=now), patch("market.public", side_effect=AssertionError):
            result = paper.cycle(db, feed, state, gate, wallet_id=WALLET)
        assert result["errors"] == [], result["errors"]
        return result

    with closing(sqlite3.connect(ledger)) as db, closing(market.Feed(db, sweep_minutes=120)) as feed:
        with db:
            db.executemany("INSERT INTO observed_bars_2h VALUES(?,?,?,?)",
                           ((SYMBOL, t, json.dumps(row), t + step + 250) for t, row in candles.items()))
        before = cycle(feed, db, end - 500)
        assert before["approved_count"] == 1 and not before["positions"]
        opened = cycle(feed, db, end + 1000)
        pos, = opened["positions"]
        assert pos["entry_event_id"] == event["event_id"]
        assert pos["exit_policy"] == sma.EXIT_POLICY and not pos["bracket_active"]
        for field, feature in (("stop_price", "planned_initial_stop"), ("target_price", "planned_take_profit"),
                               ("breakeven_trigger", "planned_breakeven_trigger")):
            assert float(pos[field]) == float(event["features"][feature])
        assert len(opened["fills"]) == 1
    with closing(sqlite3.connect(ledger)) as db, closing(market.Feed(db)) as restarted:
        resumed = cycle(restarted, db, end + 1800)
        assert len(resumed["positions"]) == len(resumed["fills"]) == len(resumed["observations"]) == 1
        assert cycle(restarted, db, end + step + 1000)["positions"][0]["bracket_active"]
        for offset in range(2, 30):
            after = cycle(restarted, db, end + offset * step + 1000)
            if not after["positions"]:
                break
        assert not after["positions"]
        assert [fill["action"] for fill in after["fills"]] == ["close", "open"]
        assert db.execute("SELECT COUNT(*) FROM live_signals.live_signal_events").fetchone()[0] == 0


class SmaPipeline(unittest.TestCase):
    def test_console_factory_approval_paper_fill_and_restart(self):
        from research.databank import motor_python

        worker = Path(os.environ.get("SYFRA_STRATEGY_RUNTIME_DIR", SYFRA.parent / "zustmme")).resolve()
        engine = motor_python()
        if not (worker / "sma_crossover.py").is_file() or not Path(engine).is_file():
            self.skipTest("Requires the SMA worker and the AlgoMaker interpreter")
        from research.alg_runtime import quantinsight_root
        qi = quantinsight_root()
        extra = os.environ.get("QI_EXTRA_PACKAGES",
                               str(Path.home() / "Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages"))
        paths = [str(SYFRA), str(worker), extra, os.environ.get("PYTHONPATH", "")]
        with TemporaryDirectory() as directory:
            # Each worker owns a different module named market. Match the deployed
            # import paths by running the Factory and Monitor in separate processes.
            for stage in ("factory", "monitor"):
                env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(qi / "src"), str(worker / stage), *paths]),
                           OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", SYFRA_CAMPAIGN_SCOPE="paper",
                           SYFRA_EXECUTION_DIR=str(Path(directory) / "unused-execution"))
                process = subprocess.run([engine, "-B", __file__, stage, directory], cwd=SYFRA,
                                         env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(process.returncode, 0, process.stdout + process.stderr)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("factory", "monitor"):
        stage = research_and_factory if sys.argv[1] == "factory" else monitor
        stage(Path(sys.argv[2]))
    else:
        unittest.main()
