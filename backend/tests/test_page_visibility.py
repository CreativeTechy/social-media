"""runtime_settings.page_visibility(): the optional pages are hidden unless
their SHOW_PAGE_* setting is "on", and a saved value applies live."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import config
from services.settings import runtime_settings


class PageVisibilityTests(unittest.TestCase):
    def test_every_page_is_a_validated_on_off_setting(self):
        for key in runtime_settings.PAGE_VISIBILITY_KEYS:
            spec = runtime_settings.SETTINGS_SCHEMA[key]
            self.assertEqual(spec["choices"], ("off", "on"))
            self.assertEqual(runtime_settings._validate(key, "ON"), "on")
            with self.assertRaises(ValueError):
                runtime_settings._validate(key, "maybe")

    def test_hidden_by_default(self):
        for key in runtime_settings.PAGE_VISIBILITY_KEYS:
            self.assertEqual(runtime_settings._ENV_DEFAULTS[key], "off")

    def test_reads_the_live_value(self):
        with patch.object(config, "SHOW_PAGE_NEWSPAPER", "on"), patch.object(config, "SHOW_PAGE_EVENTS", "off"):
            pages = runtime_settings.page_visibility()
        self.assertTrue(pages["newspaper"])
        self.assertFalse(pages["events"])

    def test_apply_sets_config(self):
        original = config.SHOW_PAGE_INCIDENTS
        try:
            runtime_settings._apply("SHOW_PAGE_INCIDENTS", "on")
            self.assertTrue(runtime_settings.page_visibility()["incidents"])
        finally:
            config.SHOW_PAGE_INCIDENTS = original


if __name__ == "__main__":
    unittest.main()
