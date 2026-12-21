from io import BytesIO
import unittest
from unittest.mock import patch

from research import omex_data


class OmexDataTest(unittest.TestCase):
    def test_terminal_readiness_uses_only_the_loopback_health_path(self):
        response = BytesIO(b'{"status":"ready","dependencies":{"mariadb":"ok","schema":"ok","redis":"ok"}}')
        with patch.object(omex_data, "build_opener") as build:
            opener = build.return_value
            opener.open.return_value = response
            report = omex_data.tunnel_api_status({"SYFRA_OMEX_URL": "http://127.0.0.1:18501"})
        self.assertEqual(report, {"status": "ready", "dependencies": {"mariadb": "ok", "schema": "ok", "redis": "ok"}})
        self.assertEqual(build.call_args.args[0].proxies, {})
        self.assertIsNone(build.call_args.args[1].redirect_request())
        opener.open.assert_called_once_with("http://127.0.0.1:18501/health/ready", timeout=5)
        for address in ("http://127.0.0.1:18501/admin", "http://127.0.0.1:18501/?q=1", "https://example.com"):
            with self.subTest(address=address), self.assertRaises(omex_data.OmexDataError):
                omex_data.tunnel_api_status({"SYFRA_OMEX_URL": address})
        self.assertEqual(omex_data.tunnel_api_status({}), {"status": "unconfigured"})

if __name__ == "__main__":
    unittest.main()
