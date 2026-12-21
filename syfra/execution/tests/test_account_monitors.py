import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

from execution import engine
from execution.campaign_policy import read_proposal
from execution.campaign_runtime import account_files
from execution.store import ExecutionError, account_binding
from execution.tests import test_engine as fixtures
from execution.tests.test_bybit_monitor_market import MarketVenue
from execution.worker import poll_account, public_projection, publish_heartbeat


class AccountMonitorTest(unittest.TestCase):
    def setUp(self):
        self.sim = fixtures.EngineTest()
        self.sim.setUp()
        self.addCleanup(self.sim.doCleanups)
        self.live = self.sim.root / 'live'
        self.configs = {}
        self.venues = {}
        self.sources = {}
        self.factories = {}
        publish_heartbeat(self.sim.db, self.sim.t)
        for venue, environment in [('bybit', 'testnet'), ('bingx', 'vst')]:
            config = self.configs[venue] = {**fixtures.CFG, 'venue': venue, 'environment': environment, 'id': venue}
            self.venues[venue] = (MarketVenue if venue == 'bybit' else fixtures.SimulatedVenue)(lambda: self.sim.t)
            signals, factory = account_files(self.sim.path, self.sim.factory, config)
            self.assertNotEqual(factory, self.sim.factory)
            self.factories[venue] = factory
            signals.parent.mkdir(parents=True)
            self.sources[venue] = sqlite3.connect(signals)
            self.addCleanup(self.sources[venue].close)
            self.sim.src.backup(self.sources[venue])
            factory.write_text(self.sim.factory.read_text().replace('first', venue + '-campaign'))
            (factory.parent / 'control.lock').touch()
            with closing(sqlite3.connect(factory.parent / 'control.sqlite3')) as db:
                db.execute('CREATE TABLE commands(revision,request_id,command,policy,accepted)')
            self.command(venue, 'connect')
            row = self.account(venue)
            self.sim.db.execute('INSERT INTO balance_allocations VALUES(?,?,?,?)',
                                (venue, account_binding(row), '50', '250'))

    def account(self, venue):
        return self.sim.db.execute('SELECT * FROM accounts WHERE id=?', (venue,)).fetchone()

    def adapter(self, config, allow_writes):
        venue = self.venues[config['venue']]
        venue.allowed.append(allow_writes)
        return venue

    def command(self, venue, action):
        signals, factory = account_files(self.sim.path, self.sim.factory, self.configs[venue])
        cmd = {'action': action, 'accountId': venue, 'requestId': str(uuid4()),
               'expectedRevision': self.sim.db.execute('SELECT revision FROM meta').fetchone()[0]}
        if action == 'arm':
            cmd['policyRef'] = read_proposal(factory, self.account(venue))[0]['policyRef']
        engine.command(self.sim.db, self.configs, cmd, signals, factory, self.adapter, clock=lambda: self.sim.t)

    def poll(self, venue):
        # Exercise the actual long-running worker's routing with a controlled clock and no waits.
        def cycle(db, config, signals, factory, adapter, *, wait_for_signals):
            engine.cycle_account(db, config, signals, factory, adapter, lambda: self.sim.t)
        with patch('execution.worker.cycle_account', side_effect=cycle):
            poll_account(self.live, self.configs[venue], self.sim.path, self.sim.factory, self.adapter)

    def test_independent_orders_resets_and_legacy_history(self):
        for venue in self.configs:
            self.sim.db.execute('INSERT INTO decisions VALUES(?,1,0,?,?,NULL,?)',
                                (venue, 'BTCUSDT', 'old-receipt', 'legacy decision'))
            self.command(venue, 'arm')
        view = public_projection(self.sim.db, self.configs, self.live, self.sim.factory)
        self.assertEqual({a['id']: a['campaignPolicy']['campaignId'] for a in view['accounts']},
                         {'bybit': 'bybit-campaign', 'bingx': 'bingx-campaign'})
        for venue, side in [('bybit', 'long'), ('bingx', 'short')]:
            self.sim.add_signal(side=side, campaign=venue + '-campaign')
            payload = self.sim.src.execute('SELECT payload FROM live_signal_events ORDER BY seq DESC').fetchone()[0]
            with self.sources[venue] as db:
                db.execute('INSERT INTO live_signal_events(payload) VALUES(?)', (payload,))
                db.execute('UPDATE live_signal_producer SET heartbeat_ms=?', (self.sim.t,))
            self.poll(venue)
        self.assertEqual([tuple(r) for r in self.sim.db.execute('SELECT account,campaign,side FROM orders ORDER BY account')],
                         [('bingx', 'bingx-campaign', 'sell'), ('bybit', 'bybit-campaign', 'buy')])
        self.assertEqual(self.sim.db.execute("SELECT count(*) FROM decisions WHERE seq=1 AND receipt='old-receipt'").fetchone()[0], 2)
        self.assertEqual(self.sim.db.execute("SELECT count(*) FROM decisions WHERE reason='entry dispatched'").fetchone()[0], 2)
        for venue in self.venues.values():
            _, _, quantity, _, client, _ = venue.calls[0]
            venue.fill(client, quantity, 'filled')
        self.factories['bybit'].write_text(self.factories['bybit'].read_text().replace('bybit-campaign', 'next-bybit'))
        for venue in self.configs:
            self.poll(venue)
        self.assertEqual(self.account('bybit')['mode'], 'draining')
        self.assertEqual(self.account('bingx')['mode'], 'live')
        self.sim.t = self.sim.db.execute('SELECT max(due) FROM orders').fetchone()[0] + 1
        for venue in self.configs:
            self.poll(venue)
        self.assertEqual([tuple(r) for r in self.sim.db.execute(
            "SELECT account,campaign,side FROM orders WHERE purpose='exit' ORDER BY account")],
            [('bingx', 'bingx-campaign', 'buy'), ('bybit', 'bybit-campaign', 'sell')])

    def test_scoped_arm_requires_worker_capability(self):
        self.sim.db.execute('DELETE FROM account_runtime_worker')
        with self.assertRaisesRegex(ExecutionError, 'Monitor independente'):
            self.command('bybit', 'arm')
        self.assertEqual(self.account('bybit')['mode'], 'observe')
