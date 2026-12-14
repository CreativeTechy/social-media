"""The app is a collection-and-analysis app by default: with none of the
collection variables set (and no backend/.env), the keyless collection
features are on and everything needing a credential or scraping a platform
stays off. Checked in a fresh interpreter, since the suite's conftest pins
these off for every other test."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent

_PROBE = r"""
import json, pathlib, sys
sys.path.insert(0, sys.argv[1])
src = pathlib.Path(sys.argv[1], "config.py").read_text(encoding="utf-8")
# Skip backend/.env so a developer's own file can't change what "default" means.
src = src.replace("\n_load_dotenv()\n", "\n", 1)
ns = {"__file__": str(pathlib.Path(sys.argv[1], "config.py")), "__name__": "config_probe"}
exec(compile(src, "config.py", "exec"), ns)
names = sys.argv[2:]
print(json.dumps({name: ns[name] for name in names}))
"""

_NAMES = [
    "COLLECTION_ENABLED", "COLLECTION_GOOGLE_NEWS_ENABLED", "COLLECTION_GDELT_ENABLED",
    "COLLECTION_X_ENABLED", "COLLECTION_TELEGRAM_ENABLED", "COLLECTION_REDDIT_PUBLIC_ENABLED",
    "PROJECT_DISCOVERY_SEARCH_ENGINES", "PROJECT_DISCOVERY_RESOLVE_URLS",
    "PROJECT_DISCOVERY_GDELT_ENABLED", "PROJECT_DISCOVERY_VERIFY_X_HANDLES",
    "VERIFY_EXTERNAL_PROVIDERS_ENABLED", "VERIFY_URL_FETCH_ENABLED",
]


def _config_values(extra_env=None):
    env = {k: v for k, v in os.environ.items() if k not in _NAMES}
    env.update(extra_env or {})
    out = subprocess.run(
        [sys.executable, "-c", _PROBE, str(BACKEND), *_NAMES],
        env=env, cwd=tempfile.gettempdir(), capture_output=True, text=True, check=True, timeout=120,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


class CollectionDefaultsTests(unittest.TestCase):
    def test_keyless_collection_is_on_by_default(self):
        values = _config_values()
        self.assertTrue(values["COLLECTION_ENABLED"])
        self.assertTrue(values["COLLECTION_GOOGLE_NEWS_ENABLED"])
        self.assertTrue(values["COLLECTION_GDELT_ENABLED"])
        self.assertEqual(values["PROJECT_DISCOVERY_SEARCH_ENGINES"], ["duckduckgo"])
        self.assertTrue(values["PROJECT_DISCOVERY_RESOLVE_URLS"])
        self.assertTrue(values["PROJECT_DISCOVERY_GDELT_ENABLED"])

    def test_credentialed_and_platform_features_stay_off(self):
        values = _config_values()
        for name in (
            "COLLECTION_X_ENABLED", "COLLECTION_TELEGRAM_ENABLED", "COLLECTION_REDDIT_PUBLIC_ENABLED",
            "PROJECT_DISCOVERY_VERIFY_X_HANDLES", "VERIFY_EXTERNAL_PROVIDERS_ENABLED", "VERIFY_URL_FETCH_ENABLED",
        ):
            self.assertFalse(values[name], name)

    def test_document_only_is_one_setting(self):
        values = _config_values({"COLLECTION_ENABLED": "false", "PROJECT_DISCOVERY_SEARCH_ENGINES": ""})
        self.assertFalse(values["COLLECTION_ENABLED"])
        self.assertEqual(values["PROJECT_DISCOVERY_SEARCH_ENGINES"], [])


if __name__ == "__main__":
    unittest.main()
