import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    import gi

    gi.require_version("IBus", "1.0")
except (ImportError, ValueError) as error:
    if os.environ.get("SMENI_LAYOUT_REQUIRE_IBUS_TESTS") == "1":
        raise
    raise unittest.SkipTest("IBus introspection bindings are unavailable") from error

from smeni_layout.core import TO_EN, TO_RU, Corrector, Layout
from smeni_layout.ibus_engine import GLib, IBus, MOD, InputState, LayoutEngine
from smeni_layout.kde_layout import KdeLayouts
from smeni_layout.settings import AppMode, Preferences
from smeni_layout.shortcut import ManualShortcut, Modifier, ShortcutKind
from smeni_layout.sound_feedback import SoundEvent
from smeni_layout.text_dictionaries import TEXT_DICTIONARIES, load_dictionary_data, read_dictionary
from smeni_layout.text_rules import TextRules


def setUpModule():
    global TEST_DICTIONARIES
    directory = TemporaryDirectory()
    unittest.addModuleCleanup(directory.cleanup)
    TEST_DICTIONARIES = Path(directory.name)
    for key, entries in {"en": "abotu\tabout\n", "ru": "кодга\tкогда\n",
                         "yo": "ёлка\nактёр\nсвёкла\n"}.items():
        (TEST_DICTIONARIES / TEXT_DICTIONARIES[key].filename).write_text(entries, encoding="utf-8")


class FieldProbe(LayoutEngine):
    def __init__(self, dictionaries=None):
        state = InputState(Preferences(), dictionary_dir=TEST_DICTIONARIES if dictionaries is None else dictionaries)
        super().__init__(Corrector({"hello"}.__contains__, {"привет"}.__contains__), state)
        self.content = ""
        self.cursor = 0
        self.anchor = None
        self.respond_to_refresh = True
        self.do_set_capabilities(IBus.Capabilite.SURROUNDING_TEXT)
        self.do_focus_in()

    def get_surrounding_text(self):
        if self._pending_edit is not None and self.respond_to_refresh:
            self.publish()

    def commit_text(self, text):
        value = text.get_text()
        start, end = sorted((self.cursor, self.anchor)) if self.anchor is not None else (self.cursor, self.cursor)
        self.content = self.content[:start] + value + self.content[end:]
        self.cursor = start + len(value)
        self.anchor = None

    def delete_surrounding_text(self, offset, length):
        start = self.cursor + offset
        self.content = self.content[:start] + self.content[start + length:]
        self.cursor = start
        self.anchor = None

    def publish(self, *, follow_commits=True):
        while True:
            snapshot = self.content, self.cursor, self.anchor
            anchor = self.cursor if self.anchor is None else self.anchor
            self.do_set_surrounding_text(IBus.Text.new_from_string(self.content), self.cursor, anchor)
            if not follow_commits or snapshot == (self.content, self.cursor, self.anchor):
                return

    def type_keys(self, text, *, publish_each=True):
        for letter in text:
            key = IBus.unicode_to_keyval(letter)
            handled = self.do_process_key_event(key, 0, 0)
            if not handled:
                self.commit_text(IBus.Text.new_from_string(letter))
            self.do_process_key_event(key, 0, MOD.RELEASE_MASK)
            if publish_each:
                self.publish()


class ShortcutTests(unittest.TestCase):
    def test_ctrl_shift_space_passes_through_without_switching_layout(self):
        field = FieldProbe()
        modifiers = MOD.CONTROL_MASK | MOD.SHIFT_MASK
        self.assertFalse(field.do_process_key_event(IBus.KEY_space, 57, modifiers))
        self.assertFalse(field.do_process_key_event(IBus.KEY_space, 57, modifiers | MOD.RELEASE_MASK))
        self.assertEqual(field._input.layout, Layout.EN)
        self.assertEqual(field.content, "")

    def test_pause_chord_toggles_once_per_press(self):
        field = FieldProbe()
        modifiers = MOD.CONTROL_MASK | MOD.MOD1_MASK
        self.assertTrue(field.do_process_key_event(IBus.KEY_p, 25, modifiers))
        self.assertFalse(field._input.preferences.automatic)
        self.assertTrue(field.do_process_key_event(IBus.KEY_p, 25, modifiers))
        self.assertFalse(field._input.preferences.automatic)
        self.assertTrue(field.do_process_key_event(IBus.KEY_p, 25, modifiers | MOD.RELEASE_MASK))
        self.assertTrue(field.do_process_key_event(IBus.KEY_p, 25, modifiers))
        self.assertTrue(field._input.preferences.automatic)
        self.assertEqual(field.content, "")

    def test_pause_uses_alternate_binding_if_migrated_manual_binding_collides(self):
        manual = ManualShortcut("Ctrl+Alt+P", 25, IBus.KEY_p, int(Modifier.CTRL | Modifier.ALT))
        state = InputState(Preferences(manual_shortcut=manual))
        self.assertEqual(state.pause_shortcut.label, "Ctrl+Alt+Shift+P")

    def test_double_modifier_pause_needs_two_complete_taps(self):
        field = FieldProbe()
        pause = ManualShortcut("Alt", 0, IBus.KEY_Alt_L, 0, ShortcutKind.DOUBLE_PRESS)
        field._input.preferences = Preferences(pause_shortcut=pause)
        for expected in (True, False):
            self.assertFalse(field.do_process_key_event(IBus.KEY_Alt_L, 56, 0))
            self.assertFalse(field.do_process_key_event(IBus.KEY_Alt_L, 56, MOD.MOD1_MASK))
            self.assertEqual(field._input.preferences.automatic, True)
            self.assertFalse(field.do_process_key_event(IBus.KEY_Alt_L, 56, MOD.MOD1_MASK | MOD.RELEASE_MASK))
            self.assertEqual(field._input.preferences.automatic, expected)

    def test_changing_pause_reconfigures_global_kde_binding(self):
        state = InputState(Preferences())
        state.application_monitor = SimpleNamespace(set_pause_key=Mock())
        pause = ManualShortcut("Ctrl+Alt+K", 37, IBus.KEY_k, int(Modifier.CTRL | Modifier.ALT))
        state.preferences = Preferences(pause_shortcut=pause)
        state.application_monitor.set_pause_key.assert_called_once_with("Ctrl+Alt+K")
        tap = ManualShortcut("Ctrl", 0, IBus.KEY_Control_L, 0, ShortcutKind.DOUBLE_PRESS)
        state.preferences = Preferences(pause_shortcut=tap)
        state.application_monitor.set_pause_key.assert_called_with("")

    def test_global_shortcut_uses_keys_instead_of_imported_label(self):
        pause = ManualShortcut("Alt+F4", 25, IBus.KEY_Cyrillic_ze, int(Modifier.CTRL | Modifier.ALT))
        self.assertEqual(InputState(Preferences(pause_shortcut=pause))._global_pause_key, "Ctrl+Alt+P")

    def test_both_shift_keys_toggle_once_after_release_in_either_order(self):
        field = FieldProbe()
        pause = ManualShortcut.from_modifiers((IBus.KEY_Shift_L, IBus.KEY_Shift_L))
        field._input.preferences = Preferences(pause_shortcut=pause)
        field.type_keys("ghbdtn")
        for keys in (((IBus.KEY_Shift_L, 42), (IBus.KEY_Shift_R, 54)),
                     ((IBus.KEY_Shift_R, 54), (IBus.KEY_Shift_L, 42))):
            before = field._input.automatic
            self.assertFalse(field.do_process_key_event(*keys[0], 0))
            self.assertFalse(field.do_process_key_event(*keys[1], MOD.SHIFT_MASK))
            self.assertFalse(field.do_process_key_event(*keys[0], MOD.SHIFT_MASK | MOD.RELEASE_MASK))
            self.assertEqual(field._input.automatic, before)
            self.assertFalse(field.do_process_key_event(*keys[1], MOD.SHIFT_MASK | MOD.RELEASE_MASK))
            self.assertEqual(field._input.automatic, not before)
            self.assertEqual(field.content, "привет")

    def test_combination_with_a_letter_does_not_also_toggle_modifier_only_pause(self):
        field = FieldProbe()
        pause = ManualShortcut.from_modifiers((IBus.KEY_Control_L, IBus.KEY_Shift_L))
        field._input.preferences = Preferences(pause_shortcut=pause)
        self.assertFalse(field.do_process_key_event(IBus.KEY_Control_R, 97, 0))
        self.assertFalse(field.do_process_key_event(IBus.KEY_Shift_L, 42, MOD.CONTROL_MASK))
        self.assertFalse(field.do_process_key_event(IBus.KEY_c, 46, MOD.CONTROL_MASK | MOD.SHIFT_MASK))
        self.assertFalse(field.do_process_key_event(IBus.KEY_Shift_L, 42, MOD.CONTROL_MASK | MOD.SHIFT_MASK | MOD.RELEASE_MASK))
        self.assertFalse(field.do_process_key_event(IBus.KEY_Control_R, 97, MOD.CONTROL_MASK | MOD.RELEASE_MASK))
        self.assertTrue(field._input.automatic)

    def test_kde_modifier_combination_converts_after_the_last_release(self):
        field = FieldProbe()
        manual = ManualShortcut.from_modifiers((IBus.KEY_Control_L, IBus.KEY_Shift_L))
        field._input.preferences = Preferences(automatic=False, manual_shortcut=manual)
        field.type_keys("ghbdtn")
        field._input.system_layouts = SimpleNamespace(select=lambda _layout: True)
        with patch("smeni_layout.ibus_engine.GLib.timeout_add") as schedule:
            self.assertFalse(field.do_process_key_event(IBus.KEY_Shift_R, 54, 0))
            self.assertFalse(field.do_process_key_event(IBus.KEY_Control_L, 29, MOD.SHIFT_MASK))
            self.assertFalse(field.do_process_key_event(IBus.KEY_Shift_R, 54, MOD.CONTROL_MASK | MOD.SHIFT_MASK | MOD.RELEASE_MASK))
            schedule.assert_not_called()
            self.assertFalse(field.do_process_key_event(IBus.KEY_Control_L, 29, MOD.CONTROL_MASK | MOD.RELEASE_MASK))
            schedule.assert_called_once()
            self.assertEqual(field.content, "ghbdtn")
            _, apply, pending = schedule.call_args.args
            apply(pending)
            self.assertEqual(field.content, "привет")


class ManualCorrectionTests(unittest.TestCase):
    def setUp(self):
        self.field = FieldProbe()

    def shortcut(self, keyval=IBus.KEY_Pause, keycode=119, modifiers=0):
        handled = self.field.do_process_key_event(keyval, keycode, modifiers)
        self.assertEqual(self.field.do_process_key_event(keyval, keycode, modifiers | MOD.RELEASE_MASK), handled)
        self.field.publish()
        return handled

    def test_correction_works_while_paused_and_keeps_space_and_punctuation(self):
        self.field._input.preferences = Preferences(automatic=False)
        self.field.type_keys("Ghbdtn, ")
        self.assertTrue(self.shortcut())
        self.assertEqual(self.field.content, "Привет, ")
        self.assertEqual(self.field._input.layout, Layout.RU)

    def test_backward_selection_changes_only_selected_text(self):
        for original, converted, layout in (
            ("Ghbdtn, rfr ltkf?", "Привет, как дела?", Layout.RU),
            ("руддщ цщкдв", "hello world", Layout.EN),
        ):
            with self.subTest(original=original):
                self.field = FieldProbe()
                self.field.content = f"до [{original}] после"
                self.field.cursor = 4
                self.field.anchor = 4 + len(original)
                self.field.publish()
                self.assertTrue(self.shortcut())
                self.assertEqual(self.field.content, f"до [{converted}] после")
                self.assertEqual(self.field._input.layout, layout)

    def test_does_not_commit_empty_text_if_selection_is_not_reported(self):
        self.field.content = "Ghbdtn"
        self.field.cursor = 0
        self.field.anchor = 6
        self.field.do_set_surrounding_text(IBus.Text.new_from_string(self.field.content), 0, 0)
        self.assertFalse(self.field.do_process_key_event(IBus.KEY_Pause, 119, 0))
        self.assertEqual(self.field.content, "Ghbdtn")

    def test_select_all_without_anchor_does_not_replace_the_last_word(self):
        self.field.content = "Ghbdtn rfr ltkf"
        self.field.cursor = len(self.field.content)
        self.field.publish()
        self.assertFalse(self.field.do_process_key_event(IBus.KEY_a, 30, MOD.CONTROL_MASK))
        self.field.anchor = 0
        self.field.do_set_surrounding_text(IBus.Text.new_from_string(self.field.content), self.field.cursor, self.field.cursor)
        self.assertFalse(self.field.do_process_key_event(IBus.KEY_Pause, 119, 0))
        self.assertEqual(self.field.content, "Ghbdtn rfr ltkf")

    def test_needs_recent_context_and_skips_protected_fields(self):
        self.field._input.preferences = Preferences(automatic=False)
        self.field.type_keys("ghbdtn")
        self.field.type_keys("x", publish_each=False)
        self.assertFalse(self.shortcut())
        self.field.do_set_content_type(IBus.InputPurpose.PASSWORD, 0)
        self.field.publish()
        self.assertFalse(self.shortcut())
        self.assertEqual(self.field.content, "ghbdtnx")

    def test_modes_follow_active_application(self):
        self.field._input.preferences = Preferences(app_profiles={"code": AppMode.MANUAL, "game": AppMode.OFF})
        self.field._input._update_applications(("game",))
        self.field.type_keys("ghbdtn ")
        self.assertFalse(self.shortcut())
        self.field._input._update_applications(("org.example.code", "code"))
        self.field.type_keys("ghbdtn ")
        self.assertEqual(self.field.content, "ghbdtn ghbdtn ")
        self.assertTrue(self.shortcut())
        self.assertEqual(self.field.content, "ghbdtn привет ")
        self.field._input._update_applications(("kate",))
        self.field.type_keys("hello")
        self.assertEqual(self.field.content, "ghbdtn привет hello")

    def test_unknown_application_preserves_profile_restrictions(self):
        self.field._input.preferences = Preferences(app_profiles={"editor": AppMode.OFF})
        self.field.type_keys("ghbdtn")
        self.assertFalse(self.shortcut())
        self.assertEqual(self.field.content, "ghbdtn")
        self.assertEqual(self.field._input.app_mode, AppMode.OFF)
        self.field._input._update_applications(("kate",))
        self.field.type_keys(" ghbdtn")
        self.assertEqual(self.field.content, "ghbdtn привет")

    def test_delayed_selection_does_not_replace_a_different_selection(self):
        self.field._input.preferences = Preferences(automatic=False)
        self.field.respond_to_refresh = False
        self.field.content = "ghbdtn другое"
        self.field.cursor, self.field.anchor = 6, 0
        self.field.publish()
        self.field.cursor, self.field.anchor = 7, len(self.field.content)
        self.assertTrue(self.field.do_process_key_event(IBus.KEY_Pause, 119, 0))
        self.assertEqual(self.field.content, "ghbdtn другое")
        self.field.publish()
        self.assertEqual(self.field.content, "ghbdtn другое")
        self.assertEqual(self.field._input.layout, Layout.EN)

    def test_independent_context_confirmation_applies_manual_edit_without_ibus_refresh(self):
        self.field._input.preferences = Preferences(automatic=False)
        self.field.respond_to_refresh = False
        self.field.type_keys("left ghbdtn")
        # Kate присылает тот же контекст после Ctrl+S, а ibus-daemon объединяет снимки.
        self.assertFalse(self.field.do_process_key_event(IBus.KEY_s, 31, MOD.CONTROL_MASK))
        with patch.object(self.field._input, "verify_surrounding") as verify:
            self.assertTrue(self.field.do_process_key_event(IBus.KEY_Pause, 119, 0))
        context, _, finish = verify.call_args.args
        self.assertEqual(context.text, "left ghbdtn")
        self.assertEqual(self.field.content, "left ghbdtn")
        finish()
        self.assertEqual(self.field.content, "left привет")
        finish()
        self.assertEqual(self.field.content, "left привет")

    def test_editing_command_cannot_use_the_old_word_without_matching_context(self):
        self.field._input.preferences = Preferences(automatic=False)
        self.field.respond_to_refresh = False
        self.field.type_keys("left ghbdtn")
        self.assertFalse(self.field.do_process_key_event(IBus.KEY_v, 47, MOD.CONTROL_MASK))
        self.field.commit_text(IBus.Text.new_from_string(" другой"))

        def verify(context, _deadline, finish):
            caret = self.field.cursor
            if context.matches(caret, (caret, caret), len(self.field.content), lambda left, right: self.field.content[left:right]):
                finish()

        with patch.object(self.field._input, "verify_surrounding", side_effect=verify):
            self.assertTrue(self.field.do_process_key_event(IBus.KEY_Pause, 119, 0))
        self.assertEqual(self.field.content, "left ghbdtn другой")

    def test_changing_active_window_invalidates_an_awaited_confirmation(self):
        self.field._input.preferences = Preferences(automatic=False)
        self.field._input._update_applications(("kate",), 42)
        self.field.respond_to_refresh = False
        self.field.type_keys("left ghbdtn")
        with patch.object(self.field._input, "verify_surrounding") as verify:
            self.assertTrue(self.field.do_process_key_event(IBus.KEY_Pause, 119, 0))
        _, _, finish = verify.call_args.args
        self.field._input._update_applications(("kate",), 42)
        finish()
        self.assertEqual(self.field.content, "left ghbdtn")

    def test_custom_key_uses_physical_position_and_exact_modifiers(self):
        shortcut = ManualShortcut("Ctrl+Alt+J", 36, IBus.KEY_j, int(Modifier.CTRL | Modifier.ALT))
        self.field._input.preferences = Preferences(automatic=False, manual_shortcut=shortcut)
        self.field.type_keys("ghbdtn ")
        modifiers = MOD.CONTROL_MASK | MOD.MOD1_MASK
        self.assertFalse(self.shortcut())
        self.assertFalse(self.shortcut(IBus.KEY_j, 36, modifiers | MOD.SHIFT_MASK))
        self.assertFalse(self.shortcut(IBus.KEY_j, 37, modifiers))
        self.assertTrue(self.shortcut(IBus.KEY_j, 36, modifiers | MOD.LOCK_MASK))
        self.assertEqual(self.field.content, "привет ")

        self.field.type_keys("hello")
        self.assertTrue(self.shortcut(IBus.KEY_Cyrillic_o, 36, modifiers))
        self.assertEqual(self.field.content, "привет hello")

    def test_double_function_key_converts_once_and_undo_combination_restores_text(self):
        manual = ManualShortcut("F8", 66, IBus.KEY_F8, 0, ShortcutKind.DOUBLE_PRESS)
        modifiers = MOD.CONTROL_MASK | MOD.MOD1_MASK
        undo = ManualShortcut("Ctrl+Alt+J", 36, IBus.KEY_j, int(Modifier.CTRL | Modifier.ALT))
        self.field._input.preferences = Preferences(automatic=False, manual_shortcut=manual, undo_shortcut=undo)
        self.field.type_keys("ghbdtn ")
        self.assertTrue(self.shortcut(IBus.KEY_F8, 66))
        self.assertEqual(self.field.content, "ghbdtn ")
        self.assertTrue(self.shortcut(IBus.KEY_F8, 66))
        self.assertEqual(self.field.content, "привет ")
        self.assertTrue(self.shortcut(IBus.KEY_Cyrillic_o, 36, modifiers))
        self.assertEqual(self.field.content, "ghbdtn ")

    def test_letter_between_double_taps_cancels_the_sequence(self):
        manual = ManualShortcut("Ctrl", 29, IBus.KEY_Control_L, 0, ShortcutKind.DOUBLE_PRESS)
        self.field._input.preferences = Preferences(automatic=False, manual_shortcut=manual)
        self.field.type_keys("ghbdt")
        self.assertFalse(self.shortcut(IBus.KEY_Control_L, 29))
        self.field.type_keys("n ")
        self.assertFalse(self.shortcut(IBus.KEY_Control_L, 29))
        self.assertEqual(self.field.content, "ghbdtn ")
        self.assertFalse(self.shortcut(IBus.KEY_Control_L, 29))
        self.assertEqual(self.field.content, "привет ")

    def test_held_chord_only_converts_once_until_release(self):
        shortcut = ManualShortcut("Ctrl+Alt+J", 36, IBus.KEY_j, int(Modifier.CTRL | Modifier.ALT))
        self.field._input.preferences = Preferences(automatic=False, manual_shortcut=shortcut)
        self.field.type_keys("ghbdtn")
        modifiers = MOD.CONTROL_MASK | MOD.MOD1_MASK
        self.assertTrue(self.field.do_process_key_event(IBus.KEY_j, 36, modifiers))
        self.field.publish()
        self.assertTrue(self.field.do_process_key_event(IBus.KEY_Cyrillic_o, 36, modifiers))
        self.assertEqual(self.field.content, "привет")
        self.assertTrue(self.field.do_process_key_event(IBus.KEY_Cyrillic_o, 36, MOD.RELEASE_MASK))
        self.assertTrue(self.shortcut(IBus.KEY_Cyrillic_o, 36, modifiers))
        self.assertEqual(self.field.content, "ghbdtn")

    def test_kde_replaces_after_modifier_release_and_preserves_focus_guard(self):
        shortcut = ManualShortcut("Ctrl+Alt+J", 36, IBus.KEY_j, int(Modifier.CTRL | Modifier.ALT))
        self.field._input.preferences = Preferences(automatic=False, manual_shortcut=shortcut)
        self.field._input.system_layouts = SimpleNamespace(select=lambda _layout: True)
        modifiers = MOD.CONTROL_MASK | MOD.MOD1_MASK
        self.field.type_keys("ghbdtn")

        for lose_focus in (True, False):
            with self.subTest(lose_focus=lose_focus), patch("smeni_layout.ibus_engine.GLib.timeout_add") as schedule:
                self.assertTrue(self.field.do_process_key_event(IBus.KEY_j, 36, modifiers))
                self.assertTrue(self.field.do_process_key_event(IBus.KEY_j, 36, modifiers | MOD.RELEASE_MASK))
                self.field.do_process_key_event(IBus.KEY_Alt_L, 56, modifiers | MOD.RELEASE_MASK)
                schedule.assert_not_called()
                self.field.do_process_key_event(IBus.KEY_Control_L, 29, MOD.CONTROL_MASK | MOD.RELEASE_MASK)
                self.assertEqual(self.field.content, "ghbdtn")
                schedule.assert_called_once()
                _, apply, pending = schedule.call_args.args
                if lose_focus:
                    self.field.do_focus_out()
                apply(pending)
                self.assertEqual(self.field.content, "ghbdtn" if lose_focus else "привет")
                if lose_focus:
                    self.field.do_focus_in()
                    self.field.publish()


class TechnicalTextTests(unittest.TestCase):
    def test_technical_marker_cannot_replace_text_at_stale_caret(self):
        field = FieldProbe()
        field.content = "uvwxyz "
        field.cursor = len(field.content)
        field.type_keys("ghbdtn")
        field.cursor = 6
        field.type_keys("@")
        self.assertEqual(field.content, "uvwxyz@ привет")
        self.assertEqual(field._input.layout, Layout.RU)

    def test_keeps_technical_tokens_and_corrects_the_following_word(self):
        for token in ("https://example.org/ghbdtn", "foo_ghbdtn", "./ghbdtn/file", "ghbdtn@example.org", "ghbdtn_123"):
            with self.subTest(token=token):
                field = FieldProbe()
                field.type_keys(token + " ghbdtn")
                self.assertEqual(field.content, token + " привет")

    def test_does_not_restore_source_when_slash_key_inserts_a_full_stop(self):
        field = FieldProbe()
        field.type_keys("ghbdtn/")
        self.assertEqual(field.content, "привет.")
        self.assertEqual(field._input.layout, Layout.RU)

    def test_email_restores_kde_layout_after_shift_release(self):
        field = FieldProbe()
        field._input.system_layouts = SimpleNamespace(select=lambda _layout: True)
        field.type_keys("ghbdtn")
        self.assertEqual(field.content, "привет")
        self.assertTrue(field.do_process_key_event(IBus.KEY_quotedbl, 3, MOD.SHIFT_MASK))
        field.publish()
        self.assertEqual(field.content, "ghbdtn@")
        field._input._update_layout(Layout.RU)
        with patch("smeni_layout.ibus_engine.GLib.timeout_add") as schedule:
            field.do_process_key_event(IBus.KEY_Shift_L, 42, MOD.SHIFT_MASK | MOD.RELEASE_MASK)
            schedule.assert_called_once()
            _, apply, pending = schedule.call_args.args
            apply(pending)
        self.assertEqual(field._input.layout, Layout.EN)

    def test_does_not_correct_word_inside_a_domain_already_in_the_field(self):
        field = FieldProbe()
        field.content = ".example.org"
        field.publish()
        field.type_keys("ghbdtn")
        self.assertEqual(field.content, "ghbdtn.example.org")


class TextCorrectionTests(unittest.TestCase):
    def test_delayed_caret_change_does_not_replace_previous_word(self):
        for word, prefix, last, preferences in (
            ("ghbdt", "abcde", "n", Preferences()),
            ("teh", "abc", " ", Preferences(fix_typos=True)),
        ):
            with self.subTest(word=word):
                field = FieldProbe()
                field._input.preferences = preferences
                field.content = prefix + " "
                field.cursor = len(field.content)
                field.type_keys(word)
                field.cursor = len(prefix)
                field.type_keys(last)
                self.assertEqual(field.content, prefix + last + " " + word)
                self.assertEqual(field._input.layout, Layout.EN)

    def test_enter_is_forwarded_and_correction_requires_a_reported_newline(self):
        for key in (IBus.KEY_Return, IBus.KEY_KP_Enter):
            with self.subTest(key=key):
                field = FieldProbe()
                field._input.preferences = Preferences(fix_typos=True)
                field.type_keys("teh.")
                self.assertFalse(field.do_process_key_event(key, 0, 0))
                field.publish()
                self.assertEqual(field.content, "teh.")
                field.commit_text(IBus.Text.new_from_string("\n"))
                field.publish()
                self.assertEqual(field.content, "the.\n")

    def test_installed_spelling_rules_take_priority_over_an_early_layout_match(self):
        field = FieldProbe()
        field._corrector = Corrector({"cred", "qwerty"}.__contains__, {"екну"}.__contains__)
        field._input.preferences = Preferences(
            fix_typos=True, add_yo=True,
            text_rules=TextRules(2, {"tryed": "tried"}, {"скувырнется": "скувырнётся"}),
        )
        field.type_keys("tryed ")
        self.assertEqual(field.content, "tried ")
        self.assertEqual(field._input.layout, Layout.EN)
        field._input.set_layout(Layout.RU)
        field.type_keys("йцукен скувырнется ".translate(TO_EN))
        self.assertEqual(field.content, "tried йцукен скувырнётся ")
        self.assertEqual(field._input.layout, Layout.RU)

    def test_installed_dictionaries_apply_at_word_boundaries(self):
        field = FieldProbe()
        field._input.preferences = Preferences(fix_typos=True, add_yo=True)
        field.type_keys("abotu withe ")
        self.assertEqual(field.content, "about withe ")
        field._input.set_layout(Layout.RU)
        field.type_keys("rjluf Frnth cdtrkf dct jctk gjl]tv ")
        self.assertEqual(field.content, "about withe когда Актёр свёкла все осел подъем ")
        self.assertEqual(field._input.layout, Layout.RU)

    def test_dictionary_changes_take_effect_without_restarting_input_state(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            field = FieldProbe(path)
            field._input.preferences = Preferences(fix_typos=True)
            field.type_keys("abotu teh ")
            dictionary = path / TEXT_DICTIONARIES["en"].filename
            dictionary.write_text("abotu\tabout\n", encoding="utf-8")
            field._input.reload_text_rules()
            field.type_keys("abotu teh ")
            dictionary.unlink()
            field._input.reload_text_rules()
            field.type_keys("abotu teh ")
            self.assertEqual(field.content, "abotu teh about the abotu teh ")

    def test_reloads_only_the_changed_dictionary_and_ignores_outdated_data(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            en = path / TEXT_DICTIONARIES["en"].filename
            yo = path / TEXT_DICTIONARIES["yo"].filename
            en.write_text("abotu\tabout\n", encoding="utf-8")
            yo.write_text("свёкла\n", encoding="utf-8")
            state = InputState(Preferences(fix_typos=True, add_yo=True), dictionary_dir=path)
            old_data = load_dictionary_data(path, "en")
            with patch("smeni_layout.text_dictionaries.read_dictionary", wraps=read_dictionary) as read:
                state.reload_text_rules()
                read.assert_not_called()
                en.write_text("tryed\ttried\n", encoding="utf-8")
                state.reload_text_rules(("en", old_data))
                read.assert_called_once_with(path, "en")
            self.assertEqual(state.rules.typos["tryed"], "tried")
            self.assertNotIn("abotu", state.rules.typos)
            self.assertEqual(state.rules.yo["свекла"], "свёкла")

    def test_kartaslov_uses_the_typo_switch_and_keeps_layout_and_existing_rules(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            dictionary = path / TEXT_DICTIONARIES["kartaslov"].filename
            dictionary.write_text(
                "CORRECT;MISTAKE;WEIGHT\n"
                "ингредиент;ингридиент;0.005\n"
                "изгнание;изгнанье;0.04\n"
                "сделать;зделать;0.2\n"
                "доделать;зделать;0.4\n"
                "пикник;пик-ник;0.03\n"
                "санкт-петербург;санк-петербург;0.03\n"
                "рудной;руддщной;0.1\n"
                "кодка;кодга;0.2\n",
                encoding="utf-8",
            )
            (path / TEXT_DICTIONARIES["ru"].filename).write_text("кодга\tкогда\n", encoding="utf-8")
            field = FieldProbe(path)
            field._input.set_layout(Layout.RU)
            words = "ингридиент кодга ".translate(TO_EN)
            field.type_keys(words)
            field._input.preferences = Preferences(fix_typos=True)
            field.type_keys(words)
            extra = "изгнанье зделать Пик-ник Санк-Петербург ".translate(TO_EN)
            field.type_keys(extra)
            prefix = "ингридиент кодга ингредиент когда изгнание сделать Пикник Санкт-Петербург "
            self.assertEqual(field.content, prefix)
            self.assertEqual(field._input.layout, Layout.RU)
            field.type_keys("hello ")
            self.assertEqual(field.content, prefix + "hello ")
            self.assertEqual(field._input.layout, Layout.EN)
            dictionary.unlink()
            field._input.reload_text_rules()
            field._input.set_layout(Layout.RU)
            field.type_keys(words)
            self.assertEqual(field.content, prefix + "hello ингридиент когда ")

    def test_cspell_prevents_early_layout_change_for_a_technical_term(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            cspell = path / TEXT_DICTIONARIES["cspell"].filename
            cspell.write_text("docker\n", encoding="utf-8")
            field = FieldProbe(path)
            converted = "dock".translate(TO_RU)
            field._corrector = Corrector({"hello"}.__contains__, {"привет", converted}.__contains__)
            field.type_keys("docker ghbdtn ")
            self.assertEqual(field.content, "docker привет ")
            self.assertEqual(field._input.layout, Layout.RU)
            field._input.set_layout(Layout.EN)
            cspell.unlink()
            field._input.reload_text_rules()
            field.type_keys("dock ")
            self.assertEqual(field.content, f"docker привет {converted} ")
            self.assertEqual(field._input.layout, Layout.RU)

    def test_corrects_at_boundary_without_switching_layout(self):
        field = FieldProbe()
        field._input.preferences = Preferences(fix_typos=True, fix_case=True, add_yo=True)
        field.type_keys("teh.net teh. ")
        self.assertEqual(field.content, "teh.net the. ")
        self.assertEqual(field._input.layout, Layout.EN)
        field._input.set_layout(Layout.RU)
        field.type_keys("GHbdtn tkrf! dct ")
        self.assertEqual(field.content, "teh.net the. Привет ёлка! все ")
        self.assertEqual(field._input.layout, Layout.RU)

    def test_updated_rules_apply_live_and_respect_exceptions(self):
        field = FieldProbe()
        field._input.preferences = Preferences(fix_typos=True, word_exceptions=("teh",),
                                               text_rules=TextRules(2, {"helllo": "hello"}, {}))
        field.type_keys("teh helllo ")
        self.assertEqual(field.content, "teh hello ")
        field._input.toggle_automatic()
        field.type_keys("helllo ")
        self.assertEqual(field.content, "teh hello helllo ")

    def test_waits_for_confirmed_text_when_word_and_space_arrive_in_a_batch(self):
        field = FieldProbe()
        field._input.preferences = Preferences(fix_typos=True)
        field.type_keys("teh ", publish_each=False)
        self.assertEqual(field.content, "teh ")
        field.publish()
        self.assertEqual(field.content, "the ")

    def test_discards_waiting_correction_after_focus_loss(self):
        field = FieldProbe()
        field._input.preferences = Preferences(fix_typos=True)
        field.type_keys("teh ", publish_each=False)
        field.do_focus_out()
        field.do_focus_in()
        field.publish()
        self.assertEqual(field.content, "teh ")

    def test_layout_sound_is_independent_of_text_sound(self):
        field = FieldProbe()
        field._input.preferences = Preferences(fix_typos=True, sound_layout=True)
        with patch.object(field._input.sound, "play") as feedback:
            field.type_keys("teh ")
            feedback.assert_not_called()
            field._input.set_layout(Layout.RU)
            feedback.assert_called_once_with(SoundEvent.LAYOUT)


class ShiftUndoTests(unittest.TestCase):
    def setUp(self):
        self.field = FieldProbe()
        self.clock = 1.0
        self.enterContext(patch("smeni_layout.ibus_engine.monotonic", lambda: self.clock))

    def tap(self, key=IBus.KEY_Shift_L, *, duration=0.05, state=0):
        self.assertFalse(self.field.do_process_key_event(key, 0, state))
        self.clock += duration
        self.assertFalse(self.field.do_process_key_event(key, 0, state | MOD.RELEASE_MASK))
        self.clock += 0.05

    def assert_field(self, content, layout):
        self.assertEqual(self.field.content, content)
        self.assertEqual(self.field._input.layout, layout)

    def test_restores_selected_text_including_punctuation_and_line_breaks(self):
        selected = "Ghbdtn!\nRfr ltkf?"
        self.field.content = f"«{selected}»"
        self.field.cursor = 1 + len(selected)
        self.field.anchor = 1
        self.field.publish()
        self.assertTrue(self.field.do_process_key_event(IBus.KEY_Pause, 119, 0))
        self.field.publish()
        self.assert_field("«Привет!\nКак дела?»", Layout.RU)
        self.tap()
        self.tap()
        self.assert_field(f"«{selected}»", Layout.EN)

    def test_text_replacement_at_space_can_be_undone_and_remembered(self):
        self.field._input.preferences = Preferences(fix_typos=True, sound_text=True)
        with (patch.object(self.field._input, "offer_exception") as offer,
              patch.object(self.field._input.sound, "play") as feedback):
            self.field.type_keys("teh")
            self.assert_field("teh", Layout.EN)
            self.field.type_keys(" ")
            self.assert_field("the ", Layout.EN)
            feedback.assert_called_once_with(SoundEvent.TEXT)
            self.tap()
            self.tap()
            self.assert_field("teh ", Layout.EN)
            offer.assert_called_once_with("teh")

    def test_restores_full_original_word_in_both_directions(self):
        self.field.type_keys("ghbdtn")
        self.assert_field("привет", Layout.RU)
        self.tap()
        self.assert_field("привет", Layout.RU)
        self.tap()
        self.assert_field("ghbdtn", Layout.EN)
        self.field.type_keys(" ")
        self.field._input.set_layout(Layout.RU)
        self.field.type_keys("hello", publish_each=False)
        self.field.publish()
        self.field.publish()
        self.assert_field("ghbdtn hello", Layout.EN)
        self.tap(IBus.KEY_Shift_R)
        self.tap(IBus.KEY_Shift_R)
        self.assert_field("ghbdtn руддщ", Layout.RU)
        self.tap()
        self.tap()
        self.assert_field("ghbdtn руддщ", Layout.RU)

    def test_ignores_slow_taps_holds_and_modifier_chords(self):
        self.field.type_keys("ghbdtn")
        self.tap()
        self.clock += 1
        self.tap()
        self.tap(duration=1)
        self.tap(state=MOD.CONTROL_MASK)
        self.tap()
        self.assert_field("привет", Layout.RU)

    def test_needs_updated_text_from_the_field(self):
        self.field.type_keys("ghbdt")
        self.field.type_keys("n", publish_each=False)
        self.tap()
        self.tap()
        self.assert_field("ghbdtn", Layout.EN)
        self.field.publish(follow_commits=False)
        self.assert_field("привет", Layout.RU)
        self.field.publish()
        self.tap()
        self.tap()
        self.assert_field("ghbdtn", Layout.EN)

    def test_delayed_caret_change_does_not_delete_other_text_on_undo(self):
        self.field.content = "uvwxyz "
        self.field.cursor = len(self.field.content)
        self.field.type_keys("ghbdtn")
        self.field.publish()
        self.field.respond_to_refresh = False
        self.field.cursor = 6
        self.tap()
        self.tap()
        self.assert_field("uvwxyz привет", Layout.RU)
        self.field.publish()
        self.assert_field("uvwxyz привет", Layout.RU)

    def test_waiting_undo_expires_when_client_does_not_answer(self):
        self.field.type_keys("ghbdtn")
        self.field.publish()
        self.field.respond_to_refresh = False
        self.tap()
        self.tap()
        self.clock += 1
        self.field.publish()
        self.assert_field("привет", Layout.RU)

    def test_independent_context_confirmation_restores_original_word(self):
        self.field.type_keys("ghbdtn")
        self.field.respond_to_refresh = False
        with patch.object(self.field._input, "verify_surrounding") as verify:
            self.tap()
            self.tap()
        _, _, finish = verify.call_args.args
        self.assert_field("привет", Layout.RU)
        finish()
        self.assert_field("ghbdtn", Layout.EN)

    def test_auto_undo_offers_word_for_explicit_saving(self):
        with patch.object(self.field._input, "offer_exception") as offer:
            self.field.type_keys("ghbdtn")
            self.tap()
            self.tap()
            offer.assert_called_once_with("ghbdtn")

    def test_discards_undo_after_caret_change_focus_loss_or_layout_change(self):
        for invalidate in (self.move_caret, self.change_focus, self.change_layout):
            with self.subTest(invalidate=invalidate.__name__):
                self.field = FieldProbe()
                self.field.type_keys("ghbdtn")
                invalidate()
                self.tap()
                self.tap()
                self.assert_field("привет", Layout.RU)

    def move_caret(self):
        self.field.cursor -= 1
        self.field.publish()
        self.field.cursor += 1
        self.field.publish()

    def change_focus(self):
        self.field.do_focus_out()
        self.field.do_focus_in()
        self.field.publish()

    def change_layout(self):
        self.field._input.set_layout(Layout.EN)
        self.field._input.set_layout(Layout.RU)


class KdeLayoutTests(unittest.TestCase):
    def setUp(self):
        self.proxy = Mock()
        self.proxy.call_sync.side_effect = (
            GLib.Variant("(a(sss))", ([("us", "", ""), ("ru", "", "")],)),
            GLib.Variant("(u)", (0,)),
        )
        self.state = InputState(Preferences(), dictionary_dir=TEST_DICTIONARIES)
        self.layouts = KdeLayouts(self.proxy, self.state._update_layout)
        self.state.system_layouts = self.layouts
        self.proxy.call_sync.reset_mock()
        self.addCleanup(self.layouts.close)

    def test_async_layout_failure_restores_system_layout(self):
        self.assertTrue(self.state.set_layout(Layout.RU))
        self.assertEqual(self.state.layout, Layout.RU)
        self.proxy.call_sync.assert_not_called()
        method, _, _, timeout, cancellable, complete, data = self.proxy.call.call_args.args
        self.assertEqual((method, timeout), ("setLayout", 500))
        self.assertIs(data, cancellable)
        self.proxy.call_finish.side_effect = GLib.Error("timeout")
        complete(self.proxy, object(), data)
        self.assertEqual(self.state.layout, Layout.EN)

    def test_external_layout_change_wins_over_stale_async_reply(self):
        self.assertTrue(self.state.set_layout(Layout.RU))
        _, _, _, _, cancellable, complete, data = self.proxy.call.call_args.args
        self.layouts._signal(self.proxy, "", "layoutChanged", GLib.Variant("(u)", (0,)))
        self.assertTrue(cancellable.is_cancelled())
        self.proxy.call_finish.return_value = GLib.Variant("(b)", (True,))
        complete(self.proxy, object(), data)
        self.assertEqual(self.state.layout, Layout.EN)
