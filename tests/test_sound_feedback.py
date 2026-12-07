import unittest
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from smeni_layout.sound_feedback import SoundEvent, SoundFeedback, _system_sound_theme


class SoundFeedbackTests(unittest.TestCase):
    def test_reads_the_selected_kde_theme_from_the_configuration_directory(self):
        with TemporaryDirectory() as directory:
            config = Path(directory)
            settings = config / "smeni-layout/settings.json"
            with patch("smeni_layout.sound_feedback.settings_path", return_value=settings):
                self.assertEqual(_system_sound_theme(), b"")
                (config / "kdeglobals").write_text("[Sounds]\nTheme=oxygen\n", encoding="utf-8")
                self.assertEqual(_system_sound_theme(), b"oxygen")

    def test_tries_the_fallback_sound_when_the_themed_sound_fails(self):
        feedback = SoundFeedback()
        feedback._theme = b"oxygen"
        feedback._library = Mock()
        play = feedback._library.ca_context_play
        play.side_effect = (-9, 0)
        feedback._play(SoundEvent.LAYOUT)
        self.assertEqual([item.args[2:] for item in play.call_args_list], [
            (b"event.id", b"bell", b"canberra.xdg-theme.name", b"oxygen", None),
            (b"event.id", b"message", b"canberra.xdg-theme.name", b"freedesktop", None),
        ])

    def test_pending_layout_sound_does_not_drop_the_text_sound(self):
        feedback = SoundFeedback()
        with patch("smeni_layout.sound_feedback.ThreadPoolExecutor") as executor:
            submit = executor.return_value.submit
            submit.side_effect = (Future(), Future())
            feedback.play(SoundEvent.LAYOUT)
            feedback.play(SoundEvent.LAYOUT)
            feedback.play(SoundEvent.TEXT)
            self.assertEqual(submit.call_args_list,
                             [call(feedback._play, SoundEvent.LAYOUT), call(feedback._play, SoundEvent.TEXT)])
