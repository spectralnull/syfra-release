from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from flow_capture import FLOW_RULE_ID, metadata, publish, read_json, targets


class CaptureTests(unittest.TestCase):
    def test_captures_existing_position_and_only_approved_new_rules(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "monitor").mkdir()
            publish(state / "monitor/status.json", {"positions": [{"symbol": "POWRUSDT"}]})
            rows = [{"symbol": "BTCUSDT", "rule_version": FLOW_RULE_ID},
                    {"symbol": "ETHUSDT", "rule_version": "old"}]
            publish(state / "factory.json", {"profile": {"rule_version": "old"}, "approved": rows})
            self.assertEqual(targets(state), ["POWRUSDT"])
            publish(state / "factory.json", {"profile": {"rule_version": FLOW_RULE_ID}, "approved": rows})
            self.assertEqual(targets(state), ["BTCUSDT", "POWRUSDT"])

    def test_same_listing_resumes_journal_and_relisting_starts_new_segment(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            row = SimpleNamespace(symbol="POWRUSDT", base_asset="POWR", launch_time_ms=1, symbol_id=12)
            meta = root / "POWRUSDT.json"
            db = root / "POWRUSDT.sqlite"
            metadata(root, row, 10)
            original = read_json(meta)
            db.write_bytes(b"old journal")
            metadata(root, row, 20)
            self.assertEqual(original, read_json(meta))
            row.launch_time_ms = 25
            metadata(root, row, 30)
            self.assertNotEqual(original["segment"], read_json(meta)["segment"])
            self.assertEqual(read_json(meta)["metadata_known_ms"], 30)
            self.assertFalse(db.exists())
            self.assertEqual(list((root / "archive").rglob(db.name))[0].read_bytes(), b"old journal")
