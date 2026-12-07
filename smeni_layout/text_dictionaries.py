"""Загрузка и локальное хранение словарей исправления текста."""

import gzip
import hashlib
import io
import os
import re
import tarfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from xml.etree import ElementTree

from . import ENGINE_NAME
from .kartaslov import (
    KARTASLOV_ATTRIBUTION, KARTASLOV_ATTRIBUTION_FILE, KARTASLOV_LEGACY_FILE, KARTASLOV_REVISION,
    parse_kartaslov, read_kartaslov,
)
from .local_files import read_regular_file


@dataclass(frozen=True)
class TextDictionary:
    title: str
    filename: str
    url: str
    download_bytes: int
    sha256: str
    mirror: str | None = None


_LIBREOFFICE_RELEASE = "libreoffice-26.2.7.3"
_AUTOCORRECT = "extras/source/autocorr/lang"
_LIBREOFFICE = f"https://raw.githubusercontent.com/LibreOffice/core/{_LIBREOFFICE_RELEASE}/{_AUTOCORRECT}"
_LIBREOFFICE_MIRROR = f"https://cgit.freedesktop.org/libreoffice/core/plain/{_AUTOCORRECT}"
_CSPELL_RELEASE = "5.4.11"
_KARTASLOV = f"https://raw.githubusercontent.com/dkulagin/kartaslov/{KARTASLOV_REVISION}/dataset/orfo_and_typos"
TEXT_DICTIONARIES = {
    "en": TextDictionary(
        "Английские опечатки", "libreoffice-en.tsv",
        f"{_LIBREOFFICE}/en-US/DocumentList.xml", 210_572,
        "e7e3591f3809c0d6dd118a4806882aaab6816766e8d1c09bfddd42a170ceddf3",
        mirror=f"{_LIBREOFFICE_MIRROR}/en-US/DocumentList.xml?h={_LIBREOFFICE_RELEASE}",
    ),
    "ru": TextDictionary(
        "Русские опечатки", "libreoffice-ru.tsv",
        f"{_LIBREOFFICE}/ru/DocumentList.xml", 126_922,
        "5d39ba767dcdf56806b673f2a39816c700d0932803e71ee45a9c694720c03f20",
        mirror=f"{_LIBREOFFICE_MIRROR}/ru/DocumentList.xml?h={_LIBREOFFICE_RELEASE}",
    ),
    "kartaslov": TextDictionary(
        "Русские опечатки · Карта слов", "kartaslov-l1_5.csv",
        f"{_KARTASLOV}/orfo_and_typos.L1_5.csv", 3_026_979,
        "508316b6e0504d8cdd31579a30abc56796368b6ebd2ee84162e8cb1c30fd439f",
    ),
    "yo": TextDictionary(
        "Расстановка «ё»", "eyo-words.txt",
        "https://registry.npmjs.org/eyo-kernel/-/eyo-kernel-4.1.1.tgz", 434_187,
        "8f1845267a3e79853209fc01e050ecc47c72cd273a87a59363e0dd76dc9023b2",
    ),
    "cspell": TextDictionary(
        "Технические термины · CSpell", "cspell-software-terms.txt",
        f"https://registry.npmjs.org/@cspell/dict-software-terms/-/dict-software-terms-{_CSPELL_RELEASE}.tgz",
        30_597, "6ca6c5e9e7f480d9d99564c48c3993be48112371cce2a2c33dd1999067a0eb2c",
    ),
}

# Эти четыре пары не прошли проверку Hunspell для версии 26.2.7.3.
_ENGLISH_EXCLUSIONS = {"directer", "executeables", "stroy", "withe"}
_BLOCK = "{http://openoffice.org/2001/block-list}"
_TYPO_NOTICE = "# Adapted from LibreOffice 26.2.7.3 AutoCorrect. See SOURCES.md and LibreOffice-MPL-2.0.txt.\n"
_YO_NOTICE = "# Adapted from Eyo Kernel 4.1.1 safe.txt. See SOURCES.md and Eyo-MIT.txt.\n"
_CSPELL_NOTICE = "# Adapted from CSpell dict-software-terms 5.4.11. See SOURCES.md and CSpell-MIT.txt.\n"
_TECHNICAL_TERM = re.compile(r"[a-z][a-z0-9-]{3,95}")
_CSPELL_FILES = ("softwareTerms.txt.gz", "software-tools.txt", "networkingTerms.txt", "webServices.txt",
                 "computing-acronyms.txt")
_EYO_FORM = re.compile(r"(_?[А-Яа-яЁё]+)(?:\(([А-Яа-яЁё|]*)\))?")
_YO_WORD = re.compile(r"[а-яё]{2,96}")
_TYPO_WORDS = {"en": re.compile(r"[a-z]{3,96}"), "ru": re.compile(r"[а-яё]{3,96}")}


def text_dictionaries_path(data_home: Path | None = None) -> Path:
    if data_home is None:
        data_home = Path(os.environ.get("XDG_DATA_HOME", ""))
        if not data_home.is_absolute():
            data_home = Path.home() / ".local/share"
    return data_home / ENGINE_NAME / "text-dictionaries"


def _typo_lines(dictionary: str, payload: bytes) -> list[str]:
    word = _TYPO_WORDS[dictionary]
    candidates = defaultdict(set)
    for entry in ElementTree.fromstring(payload):
        source = entry.attrib[f"{_BLOCK}abbreviated-name"]
        if word.fullmatch(source):
            candidates[source].add(entry.attrib[f"{_BLOCK}name"])

    excluded = _ENGLISH_EXCLUSIONS if dictionary == "en" else set()
    lines = [_TYPO_NOTICE]
    for source, targets in sorted(candidates.items()):
        if len(targets) != 1 or source in excluded:
            continue
        target, = targets
        if word.fullmatch(target) and source != target.replace("ё", "е"):
            lines.append(f"{source}\t{target}\n")
    return lines


def _cspell_terms(payload: bytes) -> list[str]:
    terms = set()
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for filename in _CSPELL_FILES:
            with archive.extractfile(f"package/dict/{filename}") as member:
                data = member.read()
            if filename.endswith(".gz"):
                data = gzip.decompress(data)
            for line in data.decode("utf-8-sig").splitlines():
                term = line.partition("#")[0].strip().lower()
                if _TECHNICAL_TERM.fullmatch(term):
                    terms.add(term)
    return [_CSPELL_NOTICE, *(f"{term}\n" for term in sorted(terms))]


def _expand_eyo(text: str):
    for line in text.splitlines():
        pattern = line.partition("#")[0].strip()
        if not pattern:
            continue
        match = _EYO_FORM.fullmatch(pattern)
        if not match:
            raise ValueError("Неверная словоформа в словаре «ё».")
        base, endings = match.groups()
        yield from (base + suffix for suffix in (endings or "").split("|"))


def _eyo_words(payload: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        with archive.extractfile("package/dictionary/safe.txt") as safe:
            words = safe.read().decode("utf-8")
        with archive.extractfile("package/dictionary/not_safe.txt") as unsafe:
            excluded = {word.lower().replace("ё", "е") for word in _expand_eyo(unsafe.read().decode("utf-8"))}

    variants = defaultdict(set)
    for word in _expand_eyo(words):
        if _YO_WORD.fullmatch(word):
            variants[word.replace("ё", "е")].add(word)
    suitable = sorted(next(iter(words)) for key, words in variants.items()
                      if len(words) == 1 and key not in words and key not in excluded)
    return [_YO_NOTICE, *(f"{word}\n" for word in suitable)]


def _download_payload(info: TextDictionary) -> bytes:
    failure = None
    for url in (info.url, info.mirror or info.url):
        try:
            with urlopen(url, timeout=8) as response:
                payload = response.read(info.download_bytes + 1)
            if len(payload) != info.download_bytes or hashlib.sha256(payload).hexdigest() != info.sha256:
                raise ValueError("Скачанный файл отличается от указанной версии словаря.")
            return payload
        except (OSError, HTTPException, ValueError) as error:
            failure = error

    if isinstance(failure, ValueError):
        raise failure
    raise ValueError("Источник словаря недоступен. Проверьте подключение и повторите скачивание.") from failure


def download_dictionary(directory: Path, dictionary: str) -> None:
    info = TEXT_DICTIONARIES[dictionary]
    payload = _download_payload(info)
    if dictionary == "kartaslov":
        try:
            if not parse_kartaslov(payload):
                raise ValueError("Пустой словарь.")
        except ValueError as error:
            raise ValueError("Не удалось прочитать скачанный словарь.") from error
        _store_file(directory / KARTASLOV_ATTRIBUTION_FILE, KARTASLOV_ATTRIBUTION.encode("utf-8"))
        _store_file(directory / info.filename, payload)
        with suppress(OSError):
            (directory / KARTASLOV_LEGACY_FILE).unlink(missing_ok=True)
        return
    try:
        match dictionary:
            case "yo":
                lines = _eyo_words(payload)
            case "cspell":
                lines = _cspell_terms(payload)
            case _:
                lines = _typo_lines(dictionary, payload)
    except (ElementTree.ParseError, KeyError, tarfile.TarError, gzip.BadGzipFile, EOFError, UnicodeError) as error:
        raise ValueError("Не удалось прочитать скачанный словарь.") from error
    if len(lines) <= 1:
        raise ValueError("В скачанном словаре нет подходящих записей.")
    _store_file(directory / info.filename, "".join(lines).encode("utf-8"))


def _store_file(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            pending.write(payload)
            pending.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def remove_dictionary(directory: Path, dictionary: str) -> None:
    if dictionary == "kartaslov":
        (directory / KARTASLOV_LEGACY_FILE).unlink(missing_ok=True)
    (directory / TEXT_DICTIONARIES[dictionary].filename).unlink(missing_ok=True)
    if dictionary == "kartaslov":
        with suppress(OSError):
            (directory / KARTASLOV_ATTRIBUTION_FILE).unlink(missing_ok=True)


def _dictionary_lines(directory: Path, dictionary: str) -> Iterator[str]:
    filename = TEXT_DICTIONARIES[dictionary].filename
    limit = 8 * 1024 * 1024
    data = read_regular_file(directory / filename, limit, invalid="Словарь не является обычным файлом.")
    if len(data) > limit:
        raise ValueError("Файл словаря слишком большой.")
    yield from (line for line in data.decode("utf-8").splitlines() if line and not line.startswith("#"))


def read_dictionary(directory: Path, dictionary: str) -> dict[str, str]:
    try:
        if dictionary == "kartaslov":
            return read_kartaslov(directory / TEXT_DICTIONARIES[dictionary].filename)
        lines = _dictionary_lines(directory, dictionary)
        if dictionary == "yo":
            entries = {}
            for word in lines:
                if not _YO_WORD.fullmatch(word) or "ё" not in word:
                    raise ValueError("Неверная словоформа в словаре «ё».")
                entries[word.replace("ё", "е")] = word
            return entries
        words = dict(line.split("\t") for line in lines)
        pattern = _TYPO_WORDS[dictionary]
        if any(not pattern.fullmatch(source) or not pattern.fullmatch(target) for source, target in words.items()):
            raise ValueError("Неверная пара в словаре опечаток.")
        return words
    except FileNotFoundError:
        return {}


def read_technical_terms(directory: Path) -> set[str]:
    try:
        terms = set(_dictionary_lines(directory, "cspell"))
        if any(not _TECHNICAL_TERM.fullmatch(term) for term in terms):
            raise ValueError("Неверный термин в словаре CSpell.")
        return terms
    except FileNotFoundError:
        return set()


@dataclass(frozen=True)
class DictionaryData:
    stamp: tuple[int, ...] | None
    words: dict[str, str]
    prefixes: tuple[str, ...] = ()
    invalid: bool = False


def load_dictionary_data(directory: Path, key: str, previous: DictionaryData | None = None) -> DictionaryData:
    try:
        info = (directory / TEXT_DICTIONARIES[key].filename).stat()
        stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    except FileNotFoundError:
        stamp = None
    except OSError:
        return DictionaryData(None, {}, invalid=True)
    if previous is not None and previous.stamp == stamp and (stamp is not None or not previous.invalid):
        return previous
    if stamp is None:
        return DictionaryData(None, {})
    try:
        if key == "cspell":
            terms = tuple(sorted(read_technical_terms(directory)))
            return DictionaryData(stamp, {}, terms, invalid=not terms)
        words = read_dictionary(directory, key)
        return DictionaryData(stamp, words, tuple(sorted(words)) if key == "yo" else (), invalid=not words)
    except (OSError, ValueError):
        return DictionaryData(stamp, {}, invalid=True)
