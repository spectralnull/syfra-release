"""Public records, an isolated Paper identity and the installed compiler. No console socket."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
import json
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from research import journal, mcp, service, stock_catalog as catalogs, stock_universe as stocks
from research.alg_runtime import WORKER, quantinsight_root
from research.targets import TargetIssue

EXAMPLE = ("/pesquisa Prepare uma prévia de pesquisa exclusivamente de perpétuos de ações individuais "
           "em USDT. Use ANTUSDT e NVDAUSDT da Bybit Linear, candles LAST fechados de 15 minutos e "
           "Liquidity Sweep V6-A como único sinal. Teste T8 com TP de 15% de ROI bruto pelo LAST e T16 "
           "temporal. Capital de 200 USDT por backtest independente, reinvestimento a 1×. Simule a execução "
           "na BingX em Paper. Mostre o símbolo nativo de cada destino, cobertura, equivalência e exclusões. "
           "Não envie ordens reais.")
PAPER = dict(venue="paper", accountId="00-paper-wallet")


def sample():
    return json.loads((quantinsight_root() / "tests/fixtures/stock_perpetuals.json").read_bytes())


def console(root, text, at):
    from research import leverage_worker, stock_worker
    from research.scoped_control import load_control
    from monitor.wallets import command
    import research_profile
    stock_worker.install_profile()
    control = load_control(WORKER)
    command(root / "monitor", dict(action="paper-create", walletId=PAPER["accountId"], requestId=str(uuid4()),
                                   expectedRevision=0, initialCapitalUsdt="200"))
    body = dict(requestId=str(uuid4()), expectedRevision=0, target=PAPER, text=text)

    def controller(verb, packet=None):
        if verb == "prepare":
            return 200, leverage_worker.prepare(packet["profile"], root)
        assert verb in ("capabilities", "status", "receipt"), verb
        return control.dispatch(root, verb, packet, manager=lambda: None, ensure=lambda *_: None)

    @contextmanager
    def endpoint(schema, send, explore, require_motor):
        yield lambda packet: mcp.invoke(packet, schema, send, explore), None

    def interpreter(manifest, row, transport, token):
        plan = dict(preset=research_profile.V6_PRESET, oosDays=180, initialCapitalUsdt=200,
                    factoryCpuCores=1, maxPositions=1, sweepExits="timed",
                    paperExecution=dict(entryMode="market", exitMode="market", leverage=1,
                                        maxSpreadBps=15, positionSizing="margin_per_slot"))
        reply = transport(dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(
            name=mcp.NAME, arguments=dict(profile=plan, explicitFields=list(plan)))))["result"]
        assert not reply["isError"], reply["content"]
        return {"outcome": "tool_called"}

    with (patch.object(service, "endpoint", endpoint), patch.object(stocks, "now_ms", return_value=at),
          patch("research.journal.datetime", wraps=datetime) as clock,
          patch("socket.socket.connect", side_effect=AssertionError("offline"))):
        clock.now.return_value = datetime.fromtimestamp(at/1000, UTC)
        submitted = journal.submit(root, body)
        return service.interpret(root, body["requestId"], submitted["version"], controller, interpreter)


class Universe(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sample = sample()
        self.at = self.sample["atMs"]
        self.catalogs = catalogs.import_sample(self.root, self.sample)

    def test_public_pagination_and_loop_rejected(self):
        calls = []
        def bybit(method, host, path, headers, body):
            calls.append(path)
            self.assertEqual((method, headers, body), ("GET", {}, None))
            return dict(retCode=0, result=dict(category="linear", list=[self.sample["bybit"][0]],
                                               nextPageCursor="second/page" if len(calls) == 1 else ""))
        capture = catalogs.capture("bybit", transport=bybit, clock=lambda: self.at)
        self.assertIn("cursor=second%2Fpage", calls[-1])
        self.assertEqual(len(capture["rows"]), 2)
        repeat = lambda *_: dict(retCode=0, result=dict(category="linear",list=[{}], nextPageCursor="x"))
        with self.assertRaisesRegex(ValueError, "Travessia"):
            catalogs.capture("bybit", transport=repeat)
        def bingx(method, host, path, headers, body):
            key = "bingx" if path.endswith("/contracts") else "schedules"
            return dict(code=0, data=self.sample[key])
        obs = catalogs.capture("bingx", transport=bingx, clock=lambda: self.at+1)
        self.assertFalse(catalogs.publish(self.root, obs)["listings"])

    def test_selection_identical_to_quantinsight_and_compact_restore(self):
        src, dst = self.catalogs["bybit"], self.catalogs["bingx"]
        qi = catalogs.engine()
        self.assertTrue(Path(qi.__file__).resolve().is_relative_to(quantinsight_root() / "src"))
        decision = qi.select_universe(src, dst, self.at)
        self.assertEqual(catalogs.digest(decision), "bf854f45033b5f87417291862669809b6002223e8d34e0add68ed647265637cb")
        choice, = stocks.intent(["Todos os perpétuos de ações da Bybit. Paper BingX. Mostre o símbolo nativo."])
        u = stocks.resolve(self.root, choice, PAPER, self.at)
        self.assertEqual(u["instruments"], decision["listings"])
        self.assertEqual(u["mappings"], decision["mappings"])
        self.assertTrue({"SPYUSDT", "XAUUSDT", "BTCUSDT"} <= u["exclusions"].keys())
        self.assertIn("ANTAUSDT", u["unmapped"])
        only = stocks.resolve(self.root, dict(choice, filter="intersection"), PAPER, self.at)
        self.assertEqual(set(only["symbols"]), {"ANTUSDT", "NVDAUSDT"})
        packet = dict(profile=dict(stockUniverse=u), paperWalletId=PAPER["accountId"])
        compact = stocks.compact(self.root, packet)
        self.assertLess(len(catalogs.wire(compact)), 512)
        with patch.object(stocks, "now_ms", return_value=self.at+100):
            self.assertEqual(stocks.expand(self.root, compact), packet)
            for change in (dict(paperWalletId="different"),dict(paperEntries=False)):
                with self.assertRaises(ValueError):
                    stocks.expand(self.root, dict(compact, **change))
        tampered = deepcopy(u)
        tampered["mappings"]["NVDAUSDT"]["listingId"] = "99"
        tampered.pop("revision")
        tampered["revision"] = catalogs.digest(tampered)
        with self.assertRaisesRegex(ValueError, "diverge"):
            stocks.verify(self.root, tampered, PAPER, self.at)
        with self.assertRaisesRegex(ValueError, "vencido"):
            stocks.verify(self.root, u, PAPER, self.at+catalogs.TTL+1)

    def test_destination_expired_or_changed_only_blocks_mapping_and_intersection(self):
        choice, = stocks.intent([EXAMPLE])
        u = stocks.resolve(self.root, choice, PAPER, self.at)
        now = self.at+catalogs.TTL+1
        fresh = dict(self.sample, atMs=now)
        catalogs.import_sample(self.root, fresh, sources=["bybit"])
        stocks.verify(self.root, u, PAPER, now)
        updated = stocks.resolve(self.root, choice, PAPER, now)
        self.assertEqual(updated["symbols"], ["ANTUSDT", "NVDAUSDT"])
        self.assertFalse(updated["mappings"])
        self.assertIn("vencido", updated["replayGap"])
        filtered = stocks.resolve(self.root, dict(choice, filter="intersection"), PAPER, now)
        self.assertFalse(filtered["symbols"])
        next(row for row in fresh["bingx"] if row["symbol"]=="NCSKNVDA2USD-USDT")["contractId"] = "9999999"
        catalogs.import_sample(self.root, fresh, sources=["bingx"])
        with self.assertRaises(ValueError):
            stocks.revalidate(self.root, stocks.route(u,"NVDAUSDT"), now)
        self.assertEqual(stocks.revalidate(self.root, stocks.route(u,"ANTUSDT"), now)[1]["listingId"], "102766")

    def test_parsing_legacy_and_ambiguous(self):
        self.assertIsNone(stocks.intent(["BTCUSDT e XRPUSDT. Paper BingX."]))
        for text in ("Perpétuos de ações e cripto. Paper BingX.", "Sem perpétuos de ações",
                     "Perpétuos de ações. Lista de ANT, NVDA.", "Perpétuos de ações. Exceto SPYUSDT"):
            with self.subTest(text=text), self.assertRaises(TargetIssue):
                stocks.intent([text])
        req, = stocks.intent([EXAMPLE])
        self.assertEqual(req, dict(source="bybit", destination="bingx",filter="list",symbols=["ANTUSDT","NVDAUSDT"]))

    def test_accepted_console_preview_and_all_bybit(self):
        for text in (EXAMPLE, EXAMPLE.replace("ANTUSDT e NVDAUSDT", "todos os elegíveis").replace("BingX","Bybit")):
            with self.subTest(text=text), TemporaryDirectory() as tmp:
                root = Path(tmp)
                catalogs.import_sample(root, self.sample)
                result = console(root, text, self.at)
                self.assertEqual(result["status"], "clarification", result["message"])
                self.assertIn("confirmo", result["message"])
                p = result["profile"]
                self.assertEqual((p["symbolUniverse"],p["backtestSizing"]),("stock_perpetuals","available_equity"))
                self.assertEqual(p["exitPolicy"]["variants"]["t8"]["takeProfit"]["roiPct"], 15)
                self.assertEqual(p["sweepExits"],"timed")
                if "BingX" in text:
                    self.assertIn("NCSKANTHROPIC2USD-USDT #102766", result["message"])
                    self.assertIn("NCSKNVDA2USD-USDT #101963", result["message"])
                else:
                    self.assertEqual(p["stockUniverse"]["filter"],"all")
                    self.assertEqual(p["stockUniverse"]["destination"],"bybit")

    def test_native_and_two_catalogs_never_fall_back_to_bybit(self):
        for name, expected in (("Fonte nativa BingX",["bingx"]), ("Fontes Bybit e BingX",["bybit","bingx"])):
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                root = Path(tmp)
                catalogs.import_sample(root, self.sample)
                result = console(root, "/pesquisa Perpétuos de ações. " + name + ". Paper BingX.", self.at)
                if len(expected) == 1:
                    self.assertEqual(result["status"], "clarification", result["message"])
                    self.assertEqual(result["profile"]["venue"], "bingx_linear")
                    study = result["profile"]["stockUniverse"]
                    self.assertEqual((study["source"],study["destination"]), ("bingx","bingx"))
                    self.assertIn("NCSKAAPL2USD-USDT", study["symbols"])
                    continue
                self.assertEqual(result["status"], "blocked", result["message"])
                self.assertEqual([u["source"] for u in result["stockStudies"]], expected)
                self.assertIn("NCSKAAPL2USD-USDT",result["stockStudies"][-1]["symbols"])
