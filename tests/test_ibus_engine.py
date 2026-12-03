import unittest
from unittest.mock import patch

try:
    import gi

    gi.require_version("IBus", "1.0")
except (ImportError, ValueError) as error:
    raise unittest.SkipTest("IBus introspection bindings are unavailable") from error

from smeni_layout.core import Corrector, Layout
from smeni_layout.ibus_engine import IBus, MOD, InputState, LayoutEngine
from smeni_layout.settings import Preferences


class FieldProbe(LayoutEngine):
    def __init__(self):
        super().__init__(Corrector({"hello"}.__contains__, {"привет"}.__contains__), InputState(Preferences()))
        self.content = ""
        self.cursor = 0
        self.do_set_capabilities(IBus.Capabilite.SURROUNDING_TEXT)
        self.do_focus_in()

    def get_surrounding_text(self):
        pass

    def commit_text(self, text):
        value = text.get_text()
        self.content = self.content[:self.cursor] + value + self.content[self.cursor:]
        self.cursor += len(value)

    def delete_surrounding_text(self, offset, length):
        start = self.cursor + offset
        self.content = self.content[:start] + self.content[start + length:]
        self.cursor = start

    def publish(self):
        self.do_set_surrounding_text(IBus.Text.new_from_string(self.content), self.cursor, self.cursor)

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
        self.assert_field("привет", Layout.RU)
        self.field.publish()
        self.tap()
        self.tap()
        self.assert_field("ghbdtn", Layout.EN)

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
