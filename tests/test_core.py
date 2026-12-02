import unittest

from smeni_layout.core import Correction, Corrector, Layout, render_key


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


if __name__ == "__main__":
    unittest.main()
