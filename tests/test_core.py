import unittest

from smeni_layout.core import (
    Correction, Corrector, Layout, matches_typed_word, previous_word, reconcile_system_key, render_key,
)
from smeni_layout.text_rules import TextRules


class CorrectorTests(unittest.TestCase):
    def setUp(self):
        english = {"hello", "world", "cut"}
        russian = {"привет", "можете", "тест", "сге"}
        self.corrector = Corrector(
            lambda word: word.lower() in english,
            lambda word: word.lower() in russian,
        )

    def test_corrects_both_directions_and_preserves_case(self):
        for original, source, expected in (
            ("Ghbdtn", Layout.EN, Correction("Привет", Layout.RU)),
            ("РУДДЩ", Layout.RU, Correction("HELLO", Layout.EN)),
            ("vj;tnt", Layout.EN, Correction("можете", Layout.RU)),
            ("[ntcn]", Layout.EN, Correction("[тест]", Layout.RU)),
            ("руддщ,", Layout.RU, Correction("hello,", Layout.EN)),
        ):
            with self.subTest(original=original):
                self.assertEqual(self.corrector.correct(original, source), expected)

    def test_preserves_known_ambiguous_and_unknown_words(self):
        for token, layout in (
            ("hello,", Layout.EN), ("привет", Layout.RU), ("cut", Layout.EN),
            ("сге", Layout.RU), ("xyzxyz", Layout.EN), ("gh", Layout.EN),
            ("ghbdtn123", Layout.EN), ("ghbdtn@example.org", Layout.EN),
            ("https://ghbdtn.ru", Layout.EN), ("ghbdтn", Layout.EN),
        ):
            with self.subTest(token=token):
                self.assertEqual(self.corrector.correct(token, layout), Correction(token, layout))

    def test_renders_following_keys_in_selected_layout(self):
        self.assertEqual(render_key("Vbh/", Layout.RU), "Мир.")
        self.assertEqual(render_key("Vbh/", Layout.EN), "Vbh/")

    def test_handles_old_key_symbol_immediately_after_system_switch(self):
        self.assertEqual(reconcile_system_key("щ", Layout.EN, 24, False, False), "o")
        self.assertEqual(reconcile_system_key("/", Layout.RU, 53, False, False), ".")
        self.assertEqual(reconcile_system_key(".", Layout.EN, 53, False, False), "/")
        self.assertEqual(reconcile_system_key(",", Layout.RU, 51, False, True), "Б")
        self.assertEqual(reconcile_system_key("é", Layout.RU, 24, False, False), "é")

    def test_corrects_during_typing_once_the_converted_word_is_known(self):
        for token in ("g", "ghb", "ghbdt"):
            self.assertEqual(self.corrector.correct_while_typing(token, Layout.EN), Correction(token, Layout.EN))
        self.assertEqual(self.corrector.correct_while_typing("ghbdtn", Layout.EN), Correction("привет", Layout.RU))
        self.assertEqual(self.corrector.correct_while_typing("руддщ", Layout.RU), Correction("hello", Layout.EN))

    def test_keeps_a_plausible_word_prefix_in_its_current_layout(self):
        corrector = Corrector({"vbhfce"}.__contains__, {"мира"}.__contains__, {Layout.EN: {"vbhf"}})
        self.assertEqual(corrector.correct_while_typing("vbhf", Layout.EN), Correction("vbhf", Layout.EN))
        self.assertEqual(self.corrector.correct_while_typing("hello", Layout.EN), Correction("hello", Layout.EN))

    def test_exceptions_protect_the_word_as_it_is_typed(self):
        exceptions = ("ghbdtnsuffix",)
        self.assertEqual(self.corrector.correct_while_typing("Ghbdtn", Layout.EN, exceptions),
                         Correction("Ghbdtn", Layout.EN))
        self.assertEqual(self.corrector.correct_while_typing("руддщ", Layout.RU, exceptions),
                         Correction("hello", Layout.EN))

    def test_manual_conversion_works_for_unknown_words_and_preserves_surrounding_punctuation(self):
        for original, expected in (
            ("[Ghbdtn], ", Correction("[Привет], ", Layout.RU)),
            ("руддщ", Correction("hello", Layout.EN)),
            ("xyz", Correction("чня", Layout.RU)),
            ("ghbdтn", None),
            ("ghbdtn@example.org", None),
        ):
            with self.subTest(original=original):
                self.assertEqual(self.corrector.convert_word(original), expected)

    def test_selection_converts_one_direction_and_preserves_formatting(self):
        self.assertEqual(self.corrector.convert_selection("Ghbdtn, rfr-ltkf?\n  42", Layout.EN),
                         Correction("Привет, как-дела?\n  42", Layout.RU))
        self.assertEqual(self.corrector.convert_selection("руддщ world", Layout.RU),
                         Correction("hello world", Layout.EN))
        self.assertIsNone(self.corrector.convert_selection("42 https://example.org", Layout.EN))

    def test_text_rules_are_independent_and_preserve_context(self):
        rules = TextRules(2, {"teh": "the", "првиет": "привет"}, {"елка": "ёлка"})
        for token, layout, options, expected in (
            ("(Teh.)", Layout.EN, (True, False, False), "(The.)"),
            ("првиет", Layout.RU, (True, False, False), "привет"),
            ("ПРивет", Layout.RU, (False, True, False), "Привет"),
            ("HEllo", Layout.EN, (False, True, False), "Hello"),
            ("Елка", Layout.RU, (False, False, True), "Ёлка"),
            ("все", Layout.RU, (False, False, True), None),
            ("teh.net", Layout.EN, (True, True, True), None),
            ("TEH", Layout.EN, (True, True, True), None),
            ("iPhone", Layout.EN, (True, True, True), None),
            ("teh", Layout.EN, (False, True, True), None),
        ):
            with self.subTest(token=token):
                result = self.corrector.correct_text(token, layout, rules,
                                                     fix_typos=options[0], fix_case=options[1], add_yo=options[2])
                self.assertEqual(result, Correction(expected, layout) if expected is not None else None)

    def test_manual_span_requires_a_whole_word_on_the_current_line(self):
        self.assertEqual(previous_word("тест xyz, ", 10, 10), (5, "xyz, "))
        self.assertIsNone(previous_word("ghbdtn", 3, 3))
        self.assertIsNone(previous_word("ghbdtn", 6, 3))
        self.assertIsNone(previous_word("ghbdtn\n", 7, 7))
        self.assertIsNone(previous_word("g" * 100, 100, 100))

    def test_replacement_is_bound_to_the_typed_span_and_caret(self):
        self.assertTrue(matches_typed_word("тест ghbdtn", 11, 11, 5, "ghbdtn"))
        self.assertTrue(matches_typed_word("ghbdtn, следующее", 6, 6, 0, "ghbdtn"))
        for case in (
            ("ghbdtn", 6, 4, 0, "ghbdtn"),
            ("xghbdtn", 7, 7, 1, "ghbdtn"),
            ("ghbdtnSuffix", 6, 6, 0, "ghbdtn"),
            ("ghbdtX", 6, 6, 0, "ghbdtn"),
            ("ghbdtn", 6, 6, 1, "ghbdtn"),
        ):
            with self.subTest(case=case):
                self.assertFalse(matches_typed_word(*case))


if __name__ == "__main__":
    unittest.main()
