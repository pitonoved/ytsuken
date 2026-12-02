import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from smeni_layout.settings import Preferences, load_preferences, save_preferences


class PreferencesTests(unittest.TestCase):
    def test_missing_file_uses_existing_engine_defaults(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            self.assertEqual(load_preferences(path), Preferences())

    def test_changes_survive_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "smeni-layout" / "settings.json"
            for preferences in (Preferences(False), Preferences(True)):
                save_preferences(path, preferences)
                self.assertEqual(load_preferences(path), preferences)
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_invalid_values_do_not_silently_change_typing_behavior(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            for invalid in ('{"automatic": "false"}', 'null', '{'):
                with self.subTest(invalid=invalid):
                    path.write_text(invalid, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_preferences(path)

    def test_reads_previous_version_settings(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"automatic": false, "trigger": "enter"}', encoding="utf-8")
            self.assertEqual(load_preferences(path), Preferences(False))
