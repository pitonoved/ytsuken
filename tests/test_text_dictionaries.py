import gzip
import hashlib
import io
import tarfile
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import URLError

from smeni_layout.kartaslov import KARTASLOV_ATTRIBUTION_FILE, KARTASLOV_LEGACY_FILE
from smeni_layout.text_dictionaries import (
    TEXT_DICTIONARIES, download_dictionary, read_dictionary, read_technical_terms, remove_dictionary,
)


_ENGLISH_XML = b'''<b:block-list xmlns:b="http://openoffice.org/2001/block-list">
    <b:block b:abbreviated-name="abotu" b:name="about"/>
    <b:block b:abbreviated-name="withe" b:name="with"/>
    <b:block b:abbreviated-name="aswell" b:name="as well"/>
</b:block-list>'''


class DictionaryDownloadTests(unittest.TestCase):
    def download(self, path, key, payload, expected=None):
        info = replace(TEXT_DICTIONARIES[key], download_bytes=len(payload),
                       sha256=hashlib.sha256(payload if expected is None else expected).hexdigest())
        with patch.dict(TEXT_DICTIONARIES, {key: info}), patch(
            "smeni_layout.text_dictionaries.urlopen", side_effect=lambda *args, **kwargs: io.BytesIO(payload),
        ):
            download_dictionary(path, key)

    def test_downloads_only_the_requested_dictionary_and_checks_its_digest(self):
        xml = _ENGLISH_XML
        with TemporaryDirectory() as directory:
            path = Path(directory)
            self.download(path, "en", xml)
            self.assertEqual(read_dictionary(path, "en"), {"abotu": "about"})
            self.assertEqual(read_dictionary(path, "ru"), {})
            self.assertEqual(read_dictionary(path, "yo"), {})
            with self.assertRaisesRegex(ValueError, "отличается от указанной версии"):
                self.download(path, "en", xml.replace(b"about", b"above"), expected=xml)
            self.assertEqual(read_dictionary(path, "en"), {"abotu": "about"})
            self.assertEqual([entry.name for entry in path.iterdir()], [TEXT_DICTIONARIES["en"].filename])

    def test_tls_timeout_retries_on_the_mirror(self):
        info = replace(TEXT_DICTIONARIES["en"], download_bytes=len(_ENGLISH_XML),
                       sha256=hashlib.sha256(_ENGLISH_XML).hexdigest())
        with TemporaryDirectory() as directory, patch.dict(TEXT_DICTIONARIES, {"en": info}), patch(
            "smeni_layout.text_dictionaries.urlopen",
            side_effect=(URLError(TimeoutError("TLS handshake timed out")), io.BytesIO(_ENGLISH_XML)),
        ) as open_url:
            path = Path(directory)
            download_dictionary(path, "en")
            self.assertEqual([call.args[0] for call in open_url.call_args_list], [info.url, info.mirror])
            self.assertEqual(read_dictionary(path, "en"), {"abotu": "about"})

    def test_exhausted_attempts_report_network_error_without_writing_a_file(self):
        with TemporaryDirectory() as directory, patch(
            "smeni_layout.text_dictionaries.urlopen", side_effect=URLError(TimeoutError("TLS handshake timed out")),
        ) as open_url:
            path = Path(directory)
            with self.assertRaisesRegex(ValueError, "Источник словаря недоступен"):
                download_dictionary(path, "en")
            self.assertEqual(open_url.call_count, 2)
            self.assertEqual(list(path.iterdir()), [])

    def test_eyo_uses_only_unambiguous_lowercase_forms(self):
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w:gz") as archive:
            for name, text in (("safe", "актёр(|а|ом)\nАлёна\nобъём\n_киёв\n"), ("not_safe", "объём\n")):
                body = text.encode("utf-8")
                info = tarfile.TarInfo(f"package/dictionary/{name}.txt")
                info.size = len(body)
                archive.addfile(info, io.BytesIO(body))
        with TemporaryDirectory() as directory:
            path = Path(directory)
            self.download(path, "yo", payload.getvalue())
            self.assertEqual(read_dictionary(path, "yo"),
                             {"актер": "актёр", "актера": "актёра", "актером": "актёром"})

    def test_cspell_installs_normalized_terms_from_the_selected_lists(self):
        payload = io.BytesIO()
        files = {
            "softwareTerms.txt.gz": gzip.compress(b"# header\nDebounce\nDocker\na b\n"),
            "software-tools.txt": b"Docker\nDEVOPS\n", "networkingTerms.txt": b"iptables\n",
            "webServices.txt": b"gitlab\n", "computing-acronyms.txt": b"IPMI\n",
            "software-terms-alternative.txt": b"alternativeword\n",
        }
        with tarfile.open(fileobj=payload, mode="w:gz") as archive:
            for name, body in files.items():
                info = tarfile.TarInfo(f"package/dict/{name}")
                info.size = len(body)
                archive.addfile(info, io.BytesIO(body))
        with TemporaryDirectory() as directory:
            path = Path(directory)
            self.download(path, "cspell", payload.getvalue())
            self.assertEqual(read_technical_terms(path), {"debounce", "docker", "devops", "iptables", "gitlab", "ipmi"})

    def test_kartaslov_preserves_original_csv_and_uses_the_first_replacement(self):
        payload = (
            "CORRECT;MISTAKE;WEIGHT\n"
            "ингредиент;ингридиент;0.005\n"
            "сделать;зделать;0.23\n"
            "доделать;зделать;0.33\n"
            "болото;балото;0.12\n"
            "изгнание;изгнанье;0.2\n"
            "пикник;пик-ник;0.03\n"
        ).encode()
        with TemporaryDirectory() as directory:
            path = Path(directory)
            legacy = path / KARTASLOV_LEGACY_FILE
            legacy.write_bytes(b"old dictionary")
            self.download(path, "kartaslov", payload)
            self.assertFalse(legacy.exists())
            self.assertEqual(read_dictionary(path, "kartaslov"), {
                "ингридиент": "ингредиент", "зделать": "сделать", "балото": "болото",
                "изгнанье": "изгнание", "пик-ник": "пикник",
            })
            installed = path / TEXT_DICTIONARIES["kartaslov"].filename
            self.assertEqual(installed.read_bytes(), payload)
            attribution = (path / KARTASLOV_ATTRIBUTION_FILE).read_text(encoding="utf-8")
            self.assertIn("CC BY-NC-SA 4.0", attribution)
            self.assertIn("github.com/dkulagin/kartaslov", attribution)
            remove_dictionary(path, "kartaslov")
            self.assertEqual(list(path.iterdir()), [])

    def test_failed_upgrade_keeps_legacy_kartaslov(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            legacy = path / KARTASLOV_LEGACY_FILE
            legacy.write_bytes(b"old dictionary")
            with self.assertRaisesRegex(ValueError, "отличается от указанной версии"):
                self.download(path, "kartaslov", b"incorrect", expected=b"original")
            self.assertEqual(list(path.iterdir()), [legacy])
            self.assertEqual(legacy.read_bytes(), b"old dictionary")

    def test_even_a_verified_payload_must_parse_before_kartaslov_is_replaced(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            installed = path / TEXT_DICTIONARIES["kartaslov"].filename
            prior = "CORRECT;MISTAKE;WEIGHT\nсделать;зделать;0.23\n".encode()
            installed.write_bytes(prior)
            legacy = path / KARTASLOV_LEGACY_FILE
            legacy.write_bytes(b"old dictionary")
            with self.assertRaisesRegex(ValueError, "Не удалось прочитать"):
                self.download(path, "kartaslov", b"CORRECT;MISTAKE;WEIGHT\nmissing;weight\n")
            self.assertEqual(installed.read_bytes(), prior)
            self.assertEqual(legacy.read_bytes(), b"old dictionary")
            self.assertFalse((path / KARTASLOV_ATTRIBUTION_FILE).exists())
