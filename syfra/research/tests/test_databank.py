import json
import hashlib
import os
import sqlite3
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from research.databank import databank_request, motor_python
from research.journal import ResearchError


def setup_record(name, threshold):
    return {"name": name, "generator_id": "test", "symbol": "BTCUSDT", "category": "linear", "interval": "15m",
            "bars": 400, "metrics": {}, "strategy_def": {
                "name": name, "long_only": True, "indicators": [],
                "entry_long": {"kind": "cmp", "op": ">", "left": {"kind": "series", "field": "close"},
                               "right": {"kind": "const", "value": threshold}},
                "risk": {"sizing": "fixed_quote", "fixed_quote": 25},
                "_run_cfg": {"initial_equity": 1000},
            }}


def package(rec):
    return {"format": "alg", "format_version": 1, "locked": False,
            "is_portfolio": "_portfolio" in rec["strategy_def"], "strategy": rec}


def portfolio():
    first, second = setup_record("Primeiro", 100), setup_record("Segundo", 105)
    root = setup_record("Minha carteira", 0)
    root["generator_id"] = "portfolio"
    root["strategy_def"] = {"name": root["name"], "_portfolio": {
        "members": [{"strategy_id": "one", "weight": 0.6}, {"strategy_id": "two", "weight": 0.4}],
        "member_defs": [dict(first, id="one"), dict(second, id="two")],
        "n_members": 2, "capital": 1500}}
    return package(root)


@unittest.skipUnless(Path(motor_python()).is_file(), "Instale o runtime nativo do AlgoMaker para validar o Databank.")
class NativeDatabankTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "engine"
        env = patch.dict(os.environ, MM_DATA_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)
        self.bank = self.call("banks")["activeBankId"]
        self.other = json.loads(subprocess.check_output(
            [motor_python(), "-B", "-c", "from mm_engine.databank import api; import json; "
             "print(json.dumps(api.databank_bank_create_rpc({'name':'Destino'},None)))"], text=True))["id"]
        self.db = home / "user_data" / "databank.sqlite"

    def call(self, action, **data):
        return databank_request(self.root, action, data)

    def submit(self, payload, bank=None, ident=None):
        return self.call("import", bankId=bank or self.bank, content=json.dumps(payload), requestId=ident or str(uuid4()))

    def counts(self):
        return {b["id"]: b["count"] for b in self.call("banks")["banks"]}

    def test_native_portfolio_keeps_other_bank_ordered_original_rules_and_retries(self):
        content = portfolio()
        defs = content["strategy"]["strategy_def"]["_portfolio"]["member_defs"]
        single = self.submit(package(defs[0]))["record"]
        ident = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = list(pool.map(lambda _: self.submit(content, self.other, ident), range(2)))
        self.assertEqual(a, b)
        self.assertEqual(a["sha256"], hashlib.sha256(json.dumps(content).encode()).hexdigest())
        self.assertEqual((a["record"]["kind"], a["verifiedMembers"], a["record"]["memberCount"]), ("portfolio", 2, 2))
        self.assertEqual(self.counts(), {self.bank: 1, self.other: 3})
        self.assertEqual(self.call("banks")["activeBankId"], self.bank)
        self.assertEqual(self.call("records", bankId=self.bank)["records"][0]["id"], single["id"])
        # Simulate a bank created by an external importer with the root on its last page.
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE strategies SET created_at=0 WHERE id=?", (a["record"]["id"],))
        first = self.call("records", bankId=self.other, offset=0, limit=1)
        self.assertEqual(first["records"], [a["record"]])
        second = self.call("records", bankId=self.other, offset=1, limit=2)
        self.assertEqual([r["kind"] for r in second["records"]], ["strategy", "strategy"])
        self.assertEqual(len({r["id"] for r in first["records"] + second["records"]}), 3)
        with sqlite3.connect(self.db) as db:
            read = lambda ident: json.loads(db.execute("SELECT strategy_def FROM strategies WHERE id=?", (ident,)).fetchone()[0])
            refs = read(a["record"]["id"])["_portfolio"]["members"]
            self.assertEqual([ref["weight"] for ref in refs], [0.6, 0.4])
            self.assertEqual([read(ref["strategy_id"]) for ref in refs], [d["strategy_def"] for d in defs])
        self.assertEqual(self.submit(content, self.other), a)
        for bank, record in ((self.bank, a["record"]["id"]), (self.other, single["id"])):
            with self.assertRaises(ResearchError) as err:
                self.call("export", bankId=bank, recordId=record)
            self.assertEqual(err.exception.status, 404)
        with self.assertRaises(ResearchError) as err:
            self.submit(content, self.bank, ident)
        self.assertEqual(err.exception.status, 409)

    def test_rejects_broken_or_collapsed_references_without_partial_writes(self):
        content = portfolio()
        pf = content["strategy"]["strategy_def"]["_portfolio"]
        dangling = deepcopy(content)
        dangling["strategy"]["strategy_def"]["_portfolio"]["members"][0]["strategy_id"] = "absent"
        with self.assertRaisesRegex(ResearchError, "referência"):
            self.submit(dangling)
        # Two source identities with equal rules can collapse into one ID during native import.
        # A different backtest capital must not be accepted as if they were the same strategy.
        pf["member_defs"][1] = deepcopy(pf["member_defs"][0])
        pf["member_defs"][1]["id"] = "two"
        pf["member_defs"][1]["strategy_def"]["_run_cfg"]["initial_equity"] = 1700
        with self.assertRaisesRegex(ResearchError, "regras originais|agrupou setups"):
            self.submit(content)
        self.assertEqual(self.counts(), {self.bank: 0, self.other: 0})

    def test_publication_failure_rolls_back_and_same_request_can_recover(self):
        ident = str(uuid4())
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TRIGGER fail_one BEFORE INSERT ON strategies
                          WHEN NEW.name='Segundo' BEGIN SELECT RAISE(ABORT, 'test fault'); END""")
        with self.assertRaises(ResearchError):
            self.submit(portfolio(), self.other, ident)
        self.assertEqual(self.counts(), {self.bank: 0, self.other: 0})
        with sqlite3.connect(self.db) as db:
            db.execute("DROP TRIGGER fail_one")
        self.assertEqual(self.submit(portfolio(), self.other, ident)["verifiedMembers"], 2)
        self.assertEqual(self.counts(), {self.bank: 0, self.other: 3})

    def test_individual_setup_and_native_export_license(self):
        setup = self.submit(package(setup_record("Teste", 150)))
        self.assertEqual((setup["record"]["kind"], setup["verifiedMembers"]), ("strategy", 0))
        # The installed native exporter enforces its own PRO entitlement; this isolated motor is free.
        with self.assertRaises(ResearchError) as err:
            self.call("export", bankId=self.bank, recordId=setup["record"]["id"])
        self.assertEqual(err.exception.status, 403)
        with self.assertRaisesRegex(ResearchError, "travado"):
            self.submit(dict(package(setup_record("Teste", 150)), locked=True))
        self.assertEqual(self.counts()[self.bank], 1)
