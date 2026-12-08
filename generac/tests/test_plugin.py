"""The plugin as the hub loads it: importable alone, settings valid, monitor-only."""

import os
import unittest
from unittest import mock

from bdh_sdk.testing import assert_plugin_importable

from generac.connector import contract, worker
from generac.plugin import spec


class PluginTests(unittest.TestCase):
    def test_plugin_imports_cleanly(self):
        assert_plugin_importable("generac.plugin")

    def test_the_spec(self):
        self.assertTrue(spec.headless)
        self.assertEqual(spec.network, "outbound")
        self.assertEqual(spec.lifecycle, "always")
        self.assertLessEqual(spec.memory_mb, 96)
        self.assertEqual(tuple(spec.appliance_types), ("generator/1", "generac.generator/1"))
        self.assertNotIn("appliances.command", spec.permissions)

    def test_settings_keys_and_defaults(self):
        keys = [s.key for s in contract.SETTINGS]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertIn("email", keys)
        self.assertIn("password", keys)
        for s in contract.SETTINGS:
            if s.key in contract.DEFAULTS:
                self.assertEqual(s.default, contract.DEFAULTS[s.key], s.key)
            if getattr(s, "choices", None):
                values = [c[0] if isinstance(c, (tuple, list)) else c for c in s.choices]
                self.assertIn(str(s.default), [str(v) for v in values], s.key)

    def test_the_password_is_a_secret_setting(self):
        pw = next(s for s in contract.SETTINGS if s.key == "password")
        self.assertEqual(pw.type, "secret")

    def test_the_extension_extends_generator(self):
        self.assertEqual(contract.GENERAC_GENERATOR.extends, "generator/1")
        self.assertFalse(contract.GENERAC_GENERATOR.controls)

    def test_the_poll_starts_only_in_its_own_container(self):
        with mock.patch.dict(os.environ, {"BDH_APP_ID": "someone_else"}):
            self.assertIsNone(worker.start())
