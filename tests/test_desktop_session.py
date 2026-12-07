import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

try:
    from PyQt6.QtCore import QCoreApplication
except ImportError as error:
    if os.environ.get("SMENI_LAYOUT_REQUIRE_IBUS_TESTS") == "1":
        raise
    raise unittest.SkipTest("Qt bindings are unavailable") from error

from smeni_layout.desktop_session import DesktopSession
from smeni_layout.kartaslov import KARTASLOV_LEGACY_FILE
from smeni_layout.settings import AppMode, Preferences, load_preferences, save_preferences
from smeni_layout.text_dictionaries import TEXT_DICTIONARIES


class DesktopSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": str(self.directory / "data")}))
        self.path = self.directory / "config" / "smeni-layout" / "settings.json"

    def session(self):
        session = DesktopSession(self.path, (), self.app)
        self.addCleanup(session.deleteLater)
        return session

    def test_bad_settings_cannot_enable_automatic_until_explicit_recovery(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"{")
        session = self.session()

        self.assertTrue(session.settings_recovery_required)
        self.assertFalse(session.preferences.automatic)
        self.assertFalse(session.set_automatic_from_shortcut(True, source="ibus"))
        self.assertEqual(self.path.read_bytes(), b"{")

        restored = Preferences(automatic=False, app_profiles={"editor": AppMode.OFF})
        self.assertTrue(session.update_preferences(restored, recover=True))
        self.assertFalse(session.settings_recovery_required)
        self.assertEqual(load_preferences(self.path), restored)

    def test_pause_event_forwarded_to_both_ibus_and_qt_only_toggles_once(self):
        for sources in (("ibus", "qt"), ("qt", "ibus")):
            with self.subTest(sources=sources):
                save_preferences(self.path, Preferences())
                session = self.session()
                with patch("smeni_layout.desktop_session.monotonic", side_effect=(1.0, 1.01, 1.09, 1.10, 1.30)):
                    for source in sources:
                        session.set_automatic_from_shortcut(not session.preferences.automatic, source=source)
                    self.assertFalse(session.preferences.automatic)
                    for source in sources:
                        session.set_automatic_from_shortcut(not session.preferences.automatic, source=source)
                    self.assertTrue(session.preferences.automatic)
                    session.set_automatic_from_shortcut(False, source=sources[1])
                    self.assertFalse(session.preferences.automatic)

    def test_dictionary_status_distinguishes_invalid_legacy_and_replaced_files(self):
        session = self.session()
        directory = self.directory / "data" / "smeni-layout" / "text-dictionaries"
        directory.mkdir(parents=True)
        dictionary = directory / TEXT_DICTIONARIES["en"].filename
        self.assertEqual(session.dictionary_status("en"), ("missing", None))
        dictionary.write_bytes(b"invalid")
        self.assertEqual(session.dictionary_status("en"), ("invalid", 7))
        dictionary.write_bytes(b"teh\tthe\n")
        self.assertEqual(session.dictionary_status("en"), ("installed", 8))
        (directory / KARTASLOV_LEGACY_FILE).write_bytes(b"old")
        self.assertEqual(session.dictionary_status("kartaslov"), ("legacy", 3))
