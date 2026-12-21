import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from execution.venue_http import VenueError
from execution.venues import build_venue


class HostCredentialTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}, clear=True))
        self.file = self.home / ".config/syfra/execution.env"
        self.config = {
            "venue": "bingx",
            "environment": "vst",
            "api_key_ref": "DESK_KEY",
            "secret_key_ref": "DESK_SECRET",
        }

    def write_config(self, text, *, mode=0o600):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(text)
        self.file.chmod(mode)

    def connect(self):
        return build_venue(self.config, transport=self.fail)

    def test_file_matches_configured_names_and_preserves_literal_values(self):
        self.write_config(
            "UNRELATED_KEY=ignore\nexport DESK_KEY='test-key'\nDESK_SECRET=\"secret-${HOME}\"\n"
        )
        adapter = self.connect()
        self.assertEqual((adapter.key, adapter.secret), ("test-key", "secret-${HOME}"))
        self.assertNotIn("DESK_KEY", os.environ)
        self.assertNotIn("DESK_SECRET", os.environ)

    def test_reads_updated_file_and_honors_xdg_for_bybit(self):
        self.config.update(venue="bybit", environment="testnet")
        xdg = self.home / "custom"
        os.environ["XDG_CONFIG_HOME"] = str(xdg)
        self.file = xdg / "syfra/execution.env"
        for secret in ("first", "second"):
            self.write_config(f"DESK_KEY=test-key\nDESK_SECRET={secret}\n")
            adapter = self.connect()
            self.assertEqual((adapter.key, adapter.secret), ("test-key", secret))

    def test_complete_environment_pair_takes_priority(self):
        self.write_config("DESK_KEY=ignored\nDESK_SECRET=ignored\n", mode=0o644)
        os.environ.update(DESK_KEY="inherited-key", DESK_SECRET="inherited-secret")
        adapter = self.connect()
        self.assertEqual((adapter.key, adapter.secret), ("inherited-key", "inherited-secret"))

    def test_partial_environment_pair_fails_without_exposing_values(self):
        self.write_config("DESK_KEY=file-key\nDESK_SECRET=file-secret\n")
        for name in ("DESK_KEY", "DESK_SECRET"):
            with self.subTest(name=name), patch.dict(os.environ, {name: "environment-value"}):
                with self.assertRaises(VenueError) as caught:
                    self.connect()
                for value in ("file-key", "file-secret", "environment-value"):
                    self.assertNotIn(value, str(caught.exception))

    def test_rejects_insecure_or_incomplete_files(self):
        for content, mode in (
            ("DESK_KEY=private-key\nDESK_SECRET=private-secret\n", 0o644),
            ("DESK_KEY=private-key\n", 0o600),
            ("DESK_KEY=private-key\nDESK_SECRET=\n", 0o600),
        ):
            with self.subTest(mode=mode, content=content):
                self.write_config(content, mode=mode)
                with self.assertRaises(VenueError) as caught:
                    self.connect()
                self.assertNotIn("private-key", str(caught.exception))
                self.assertNotIn("private-secret", str(caught.exception))
