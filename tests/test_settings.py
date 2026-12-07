import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from smeni_layout.settings import AppMode, Preferences, load_preferences, save_preferences
from smeni_layout.shortcut import DEFAULT_SHORTCUT, DEFAULT_UNDO_SHORTCUT, ManualShortcut, Modifier, ShortcutAction, ShortcutKind
from smeni_layout.text_dictionaries import TEXT_DICTIONARIES
from smeni_layout.text_rules import TextRules, effective_rules, parse_rules, read_rules


class PreferencesTests(unittest.TestCase):
    def test_missing_file_uses_existing_engine_defaults(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            self.assertEqual(load_preferences(path), Preferences())

    def test_changes_survive_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "smeni-layout" / "settings.json"
            profiles = {"org.kde.kate": AppMode.MANUAL}
            shortcut = ManualShortcut("Ctrl+Alt+J", 36, ord("j"), int(Modifier.CTRL | Modifier.ALT))
            for preferences in (Preferences(False), Preferences(True, ("ООО", "GitHub"), profiles, shortcut)):
                save_preferences(path, preferences)
                self.assertEqual(load_preferences(path), preferences)
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_invalid_values_do_not_silently_change_typing_behavior(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            for invalid in ('{"automatic": "false"}', 'null', '{', '{"word_exceptions": [42]}',
                            '{"app_profiles": {"kate": "unknown"}}', '{"manual_shortcut": "Ctrl+Alt+J"}',
                            '{"manual_shortcut": {"label": "F8", "keycode": 66, "keyval": 65477, "modifiers": 16}}'):
                with self.subTest(invalid=invalid):
                    path.write_text(invalid, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_preferences(path)

    def test_reads_previous_version_settings(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"automatic": false, "trigger": "enter"}', encoding="utf-8")
            self.assertEqual(load_preferences(path), Preferences(False, manual_shortcut=DEFAULT_SHORTCUT))
            self.assertEqual(load_preferences(path, for_import=True), load_preferences(path))

    def test_import_rejects_printable_shortcuts_without_a_command_modifier(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            for keyval, keycode, kind in (
                (ord("a"), 0, "combination"),
                (0x06d1, 0, "combination"),
                (0x1000410, 0, "combination"),
                (0xffb1, 0, "combination"),
                (0xffc5, 30, "combination"),
                (0xffc5, 30, "double_press"),
            ):
                with self.subTest(keyval=keyval, keycode=keycode, kind=kind):
                    shortcut = {"label": "A", "keycode": keycode, "keyval": keyval, "modifiers": 0, "kind": kind}
                    path.write_text(json.dumps({"pause_shortcut": shortcut}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "неверное назначение"):
                        load_preferences(path, for_import=True)

    def test_import_requires_an_existing_settings_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with self.assertRaises(FileNotFoundError):
                load_preferences(path, for_import=True)
            for unrelated in ("{}", '{"typos": {"првиет": "привет"}}'):
                with self.subTest(unrelated=unrelated):
                    path.write_text(unrelated, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "settings.json"):
                        load_preferences(path, for_import=True)

    def test_settings_limit_rejects_import_and_preserves_a_previous_save(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            preferences = Preferences(False)
            save_preferences(path, preferences)
            original = path.read_bytes()
            with patch("smeni_layout.settings._MAX_SETTINGS_BYTES", len(original) - 1):
                with self.assertRaisesRegex(ValueError, "превышает"):
                    load_preferences(path, for_import=True)
                with self.assertRaisesRegex(ValueError, "превышает"):
                    save_preferences(path, Preferences(word_exceptions=("пример",)))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_reads_legacy_chord_and_round_trips_new_shortcut_types(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"manual_shortcut":{"label":"Ctrl+Alt+J","keycode":36,"keyval":106,"modifiers":3}}',
                            encoding="utf-8")
            previous = load_preferences(path)
            self.assertEqual(previous.manual_shortcut.kind, ShortcutKind.COMBINATION)
            self.assertEqual(previous.undo_shortcut, DEFAULT_UNDO_SHORTCUT)
            tap = ManualShortcut("Alt", 56, 0xffea, 0, ShortcutKind.DOUBLE_PRESS)
            updated = Preferences(manual_shortcut=previous.manual_shortcut, pause_shortcut=tap)
            save_preferences(path, updated)
            self.assertEqual(load_preferences(path), updated)
            self.assertEqual(updated.shortcut(ShortcutAction.PAUSE).description, "Alt дважды")

    def test_rejects_same_single_key_for_combination_and_double_press(self):
        key = ManualShortcut("F8", 66, 0xffc5, 0)
        tap = ManualShortcut("F8", 66, 0xffc5, 0, ShortcutKind.DOUBLE_PRESS)
        with self.assertRaisesRegex(ValueError, "уже назначены"):
            Preferences(manual_shortcut=key, undo_shortcut=tap)

    def test_modifier_combinations_round_trip_and_compare_without_press_order(self):
        shortcut = ManualShortcut.from_modifiers((0xffe1, 0xffe3))
        reversed_shortcut = ManualShortcut.from_modifiers((0xffe3, 0xffe1))
        self.assertEqual(shortcut.description, "Ctrl + Shift")
        self.assertTrue(shortcut.same_keys(reversed_shortcut))
        shift = ManualShortcut.from_modifiers((0xffe1, 0xffe1))
        self.assertEqual(shift.description, "Shift + Shift")
        self.assertFalse(shift.same_keys(DEFAULT_UNDO_SHORTCUT))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            preferences = Preferences(manual_shortcut=shortcut, pause_shortcut=shift)
            save_preferences(path, preferences)
            self.assertEqual(load_preferences(path), preferences)

    def test_normalizes_duplicate_words_and_desktop_file_names(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                '{"word_exceptions": [" GitHub ", "github"], '
                '"app_profiles": {"/usr/share/applications/Org.KDE.Kate.desktop": "off"}}',
                encoding="utf-8",
            )
            self.assertEqual(load_preferences(path), Preferences(True, ("GitHub",), {"org.kde.kate": AppMode.OFF}))

    def test_text_options_and_imported_rules_survive_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            dictionaries = Path(directory) / "dictionaries"
            dictionaries.mkdir()
            (dictionaries / TEXT_DICTIONARIES["yo"].filename).write_text("свёкла\n", encoding="utf-8")
            rules = TextRules(2, {"freindly": "friendly", "teh": "tech"}, {"подъем": "подъём"})
            preferences = Preferences(fix_typos=True, add_yo=True, sound_text=True, text_rules=rules)
            save_preferences(path, preferences)
            self.assertEqual(load_preferences(path), preferences)
            effective = effective_rules(load_preferences(path).text_rules, dictionaries, fix_typos=True, add_yo=True)
            self.assertEqual(effective.version, 2)
            self.assertEqual(effective.typos["teh"], "tech")
            self.assertEqual(effective.typos["freindly"], "friendly")
            self.assertEqual(effective.yo["подъем"], "подъём")
            self.assertEqual(effective.yo["свекла"], "свёкла")

    def test_import_only_accepts_valid_word_pairs(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_text('{"version": 2, "yo": {"тетя": "тётя"}}', encoding="utf-8")
            self.assertEqual(read_rules(path), TextRules(2, {}, {"тетя": "тётя"}))
            path.write_text('{"typos": {"првиет": "привет"}, "yo": {"тетя": "тётя"}}', encoding="utf-8")
            self.assertEqual(read_rules(path), TextRules(2, {"првиет": "привет"}, {"тетя": "тётя"}))
        for invalid in ({"version": 0}, {"version": 2, "typos": {"привет": "hello"}},
                        {"version": 2, "yo": {"елка": "ёлку"}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_rules(invalid)

    def test_import_rejects_nonregular_rule_files(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            os.mkfifo(path)
            for candidate in (path, path.parent):
                with self.subTest(candidate=candidate), self.assertRaisesRegex(ValueError, "обычный файл"):
                    read_rules(candidate)
