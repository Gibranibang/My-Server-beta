import io
import json
import os
import sys
import unittest
import urllib.error
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class _FakeResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestBetaUpdaterFallback(unittest.TestCase):
    def test_legacy_stable_404_falls_back_to_beta_repo(self):
        import myserver_core_service as core

        called_urls = []

        def fake_urlopen(req, timeout=6):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            called_urls.append(url)
            if "My-Server-Stable" in url:
                raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b"{}"))
            if "My-Server-beta" in url and url.endswith("/releases/latest"):
                return _FakeResp({
                    "tag_name": "v9.9.9-beta",
                    "name": "MyServer v9.9.9 Beta",
                    "html_url": "https://github.com/Gibranibang/My-Server-beta/releases/tag/v9.9.9-beta",
                    "assets": [
                        {
                            "name": "MyServer-v9.9.9-Beta-Setup.exe",
                            "browser_download_url": "https://github.com/Gibranibang/My-Server-beta/releases/download/v9.9.9-beta/MyServer-v9.9.9-Beta-Setup.exe",
                        }
                    ],
                })
            raise AssertionError(f"Unexpected URL: {url}")

        legacy_cfg = {
            "use_beta_updates": False,
            "github_repo": "Gibranibang/My-Server-Stable",
        }
        with patch.object(core.config_manager, "load_or_create_config", return_value=legacy_cfg), \
             patch.object(core.urllib.request, "urlopen", side_effect=fake_urlopen):
            res = core.check_github_update_core()

        self.assertFalse(res["upToDate"])
        self.assertEqual(res["version"], "9.9.9-beta")
        self.assertEqual(res["channel"], "beta")
        self.assertEqual(res["repoSlug"], "Gibranibang/My-Server-beta")
        self.assertTrue(any("My-Server-Stable" in u for u in called_urls))
        self.assertTrue(any("My-Server-beta" in u for u in called_urls))


if __name__ == "__main__":
    unittest.main()
