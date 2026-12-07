import unittest
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

try:
    import gi
except ImportError as error:
    raise unittest.SkipTest("GLib bindings are unavailable") from error

from smeni_layout.focused_text import SurroundingContext, _verify_text


class SurroundingContextTests(unittest.TestCase):
    def test_requires_matching_caret_selection_and_neighbouring_text(self):
        document = "лево ghbdtn право"
        context = SurroundingContext.capture(document, 5, 11)
        read = lambda left, right: document[left:right]
        self.assertTrue(context.matches(5, (5, 11), len(document), read))
        self.assertFalse(context.matches(5, (5, 5), len(document), read))
        self.assertFalse(context.matches(11, (5, 11), len(document), read))
        self.assertFalse(context.matches(5, (5, 11), len(document), lambda left, right: "другое ghbdtn право"))

    def test_compares_relative_offsets_for_truncated_ibus_context(self):
        document = "предыдущая строка\n" + "лево ghbdtn право"
        previous_line = document.index("\n") + 1
        text = document[previous_line:]
        context = SurroundingContext.capture(text, 11, 11)
        read = lambda left, right: document[left:right]
        caret = previous_line + 11
        self.assertTrue(context.matches(caret, (caret, caret), len(document), read))
        self.assertFalse(context.matches(caret + 1, (caret + 1, caret + 1), len(document), read))

    def test_reads_selection_through_text_interface_and_rechecks_it(self):
        document = "лево ghbdtn право"
        context = SurroundingContext.capture(document, 5, 11)
        selection = SimpleNamespace(start_offset=5, end_offset=11)
        node = Mock()
        node.get_state_set.return_value.contains.return_value = True
        api = Mock()
        api.get_caret_offset.return_value = 5
        api.get_n_selections.return_value = 1
        api.get_selection.return_value = selection
        api.get_character_count.return_value = len(document)
        api.get_text.side_effect = lambda _, start, end: document[start:end]
        atspi = SimpleNamespace(Text=api, StateType=SimpleNamespace(FOCUSED=1))
        self.assertTrue(_verify_text(node, node, context, monotonic() + 1, atspi))
        self.assertEqual(api.get_selection.call_count, 2)
        node.get_selection.assert_not_called()
        api.get_caret_offset.side_effect = (5, 4)
        self.assertFalse(_verify_text(node, node, context, monotonic() + 1, atspi))
