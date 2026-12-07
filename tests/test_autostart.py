import os
import unittest
from configparser import ConfigParser
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from smeni_layout.autostart import autostart_path, is_autostart_enabled, set_autostart


class AutostartTests(unittest.TestCase):
    def test_enable_and_disable_for_current_user(self):
        with TemporaryDirectory() as directory:
            config = Path(directory)
            path = autostart_path(config / "smeni-layout/settings.json")
            self.assertEqual(path, config / "autostart/smeni-layout.desktop")
            self.assertFalse(is_autostart_enabled(path))
            launcher = config / "Моя папка 100%" / "smeni-layout"
            with patch.dict(os.environ, {"SMENI_LAYOUT_LAUNCHER": str(launcher)}):
                set_autostart(path, True, ())
            self.assertTrue(is_autostart_enabled(path))
            entry = ConfigParser(interpolation=None)
            entry.read(path, encoding="utf-8")
            executable = str(launcher).replace("%", "%%")
            self.assertEqual(entry["Desktop Entry"]["Exec"],
                             f'"{executable}" "gui" "--autostart"')
            self.assertNotIn("Path", entry["Desktop Entry"])
            with path.open("a", encoding="utf-8") as file:
                file.write("Hidden=true\n")
            self.assertFalse(is_autostart_enabled(path))
            set_autostart(path, False, ())
            set_autostart(path, False, ())
            self.assertFalse(path.exists())
