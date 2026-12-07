"""Преобразование US QWERTY ↔ ЙЦУКЕН и принятие решения по словарям."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from .text_rules import TextRules


class Layout(StrEnum):
    EN = "en"
    RU = "ru"

    def other(self) -> "Layout":
        return Layout.RU if self == Layout.EN else Layout.EN


# Символы одной и той же физической клавиши и уровня Shift.
EN_KEYS = "`qwertyuiop[]asdfghjkl;'zxcvbnm,.~QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>"
RU_KEYS = "ёйцукенгшщзхъфывапролджэячсмитьбюЁЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ"
TO_RU = str.maketrans(EN_KEYS, RU_KEYS)
TO_EN = str.maketrans(RU_KEYS, EN_KEYS)
US_TO_RU_KEYVAL = str.maketrans(EN_KEYS + "@#$^&|/?", RU_KEYS + '\"№;:?/.,')
# IBus передаёт номера evdev, без смещения XKB на восемь.
PHYSICAL_KEYS = {
    start + offset: (base, upper)
    for start, unshifted, shifted in (
        (2, "1234567890-=", "!@#$%^&*()_+"),
        (16, "qwertyuiop[]", "QWERTYUIOP{}"),
        (30, "asdfghjkl;'`", 'ASDFGHJKL:"~'),
        (43, "\\zxcvbnm,./", "|ZXCVBNM<>?"),
    )
    for offset, (base, upper) in enumerate(zip(unshifted, shifted, strict=True))
}
LETTERS = {Layout.EN: re.compile(r"[A-Za-z]+"), Layout.RU: re.compile(r"[А-Яа-яЁё]+")}
LEADING_PUNCTUATION = "([\"'«“„"
TRAILING_PUNCTUATION = ",.!?;:)]\"'»”"
MIN_WORD_LENGTH = 3
EARLY_WORD_LENGTH = 4
MAX_TOKEN_LENGTH = 96
PREVIOUS_WORD = re.compile(r"\S+ *\Z")
TOKEN_END = re.compile(r"\S*\Z")
TOKEN_START = re.compile(r"\S*")
TECHNICAL_MARKERS = frozenset("@_/\\0123456789")
SELECTION_PARTS = re.compile(r"(\s+|[-–—])")


def technical_token(token: str) -> bool:
    return any(char in TECHNICAL_MARKERS for char in token) or bool(re.search(r"\w\.\w", token))


def technical_context(text: str, cursor: int) -> bool:
    if not 0 <= cursor <= len(text):
        return False
    left = TOKEN_END.search(text, max(0, cursor - MAX_TOKEN_LENGTH), cursor)[0]
    right = TOKEN_START.match(text, cursor, cursor + MAX_TOKEN_LENGTH)[0]
    return technical_token(left + right)


def render_key(character: str, layout: Layout) -> str:
    """Отображает клавишу базовой раскладки US в раскладке метода ввода."""
    return character.translate(US_TO_RU_KEYVAL) if layout == Layout.RU else character


def reconcile_system_key(character: str, layout: Layout, keycode: int, shift: bool, caps: bool) -> str:
    """Использует подтверждённую раскладку, пока Wayland доставляет новое состояние XKB."""
    keys = PHYSICAL_KEYS.get(keycode)
    if keys is None:
        return character
    english = keys[shift ^ (caps and keys[0].isalpha())]
    russian_keys = tuple(render_key(key, Layout.RU) for key in keys)
    russian = russian_keys[shift ^ (caps and russian_keys[0].isalpha())]
    if character not in (english, russian):
        return character
    return russian if layout == Layout.RU else english


def matches_typed_word(text: str, cursor: int, anchor: int, start: int, word: str) -> bool:
    if cursor != anchor or cursor != start + len(word) or not 0 <= start < cursor <= len(text):
        return False
    if text[start:cursor] != word:
        return False

    def continues_word(character: str) -> bool:
        return character.isalnum() or character in "@_/-"

    return (start == 0 or not continues_word(text[start - 1])) and (
        cursor == len(text) or not continues_word(text[cursor])
    )


def previous_word(text: str, cursor: int, anchor: int) -> tuple[int, str] | None:
    if cursor != anchor or not 0 < cursor <= len(text):
        return None
    # Ограничиваем поиск текущей строкой и небольшим фрагментом перед курсором.
    start = max(0, cursor - MAX_TOKEN_LENGTH - 1)
    match = PREVIOUS_WORD.search(text, start, cursor)
    if not match or len(match[0]) > MAX_TOKEN_LENGTH:
        return None
    start = match.start()
    if start and not text[start - 1].isspace():
        return None
    if not matches_typed_word(text, cursor, anchor, start, match[0]):
        return None
    return start, match[0]


@dataclass(frozen=True)
class Correction:
    text: str
    layout: Layout


class Corrector:
    def __init__(self, english: Callable[[str], bool], russian: Callable[[str], bool],
                 prefixes: dict[Layout, set[str]] | None = None):
        self._spell = {Layout.EN: english, Layout.RU: russian}
        self._prefixes = prefixes or {}

    def correct_while_typing(self, token: str, source: Layout, exceptions: tuple[str, ...] = ()) -> Correction:
        original = Correction(token, source)
        if not EARLY_WORD_LENGTH <= len(token) <= MAX_TOKEN_LENGTH or technical_token(token):
            return original

        if exceptions:
            folded = token.casefold()
            inner = folded.lstrip(LEADING_PUNCTUATION)
            if any(word.startswith((folded, inner)) for word in exceptions):
                return original

        target = source.other()
        converted = token.translate(TO_RU if source == Layout.EN else TO_EN)
        if converted == token or not LETTERS[target].fullmatch(converted):
            return original
        if token.lower()[:EARLY_WORD_LENGTH] in self._prefixes.get(source, ()):
            return original
        if LETTERS[source].fullmatch(token) and self._spell[source](token):
            return original
        if self._spell[target](converted):
            return Correction(converted, target)
        return original

    def convert_word(self, token: str) -> Correction | None:
        word = token.rstrip(" ")
        alphabetic = "".join(char for char in word if char.isalpha())
        source = next((layout for layout in Layout if LETTERS[layout].fullmatch(alphabetic)), None)
        if source is None:
            return None

        target = source.other()
        table = TO_RU if source == Layout.EN else TO_EN
        whole = word.translate(table)
        if LETTERS[target].fullmatch(whole) and self._spell[target](whole):
            return Correction(whole + token[len(word):], target)

        left = len(word) - len(word.lstrip(LEADING_PUNCTUATION))
        right = len(word.rstrip(TRAILING_PUNCTUATION))
        inner = word[left:right].translate(table)
        if LETTERS[target].fullmatch(inner):
            return Correction(word[:left] + inner + token[right:], target)
        if LETTERS[target].fullmatch(whole):
            return Correction(whole + token[len(word):], target)
        return None

    def convert_selection(self, text: str, layout: Layout) -> Correction | None:
        parts = SELECTION_PARTS.split(text)
        candidates = [self.convert_word(part) for part in parts]
        weights = dict.fromkeys(Layout, 0)
        for part, candidate in zip(parts, candidates, strict=True):
            if candidate:
                weights[candidate.layout] += sum(char.isalpha() for char in part)
        target = max(Layout, key=lambda side: (weights[side], side == layout.other()))
        if not weights[target]:
            return None
        return Correction("".join(
            candidate.text if candidate and candidate.layout == target else part
            for part, candidate in zip(parts, candidates, strict=True)
        ), target)

    def correct_text(self, token: str, layout: Layout, rules: TextRules, *, fix_typos: bool, fix_case: bool,
                     add_yo: bool, exceptions: tuple[str, ...] = ()) -> Correction | None:
        if technical_token(token):
            return None
        left = len(token) - len(token.lstrip(LEADING_PUNCTUATION))
        right = len(token.rstrip(TRAILING_PUNCTUATION))
        word = token[left:right]
        lower = word.lower()
        typo = rules.typos.get(lower) if fix_typos else None
        spelling = word if typo is None else word.replace("-", "")
        if not LETTERS[layout].fullmatch(spelling) or lower in exceptions or token.lower() in exceptions:
            return None

        corrected = typo if typo is not None else lower
        if add_yo and layout == Layout.RU:
            corrected = rules.yo.get(corrected, corrected)

        if fix_case and word[:2].isupper() and len(word) >= 4 and word[2:].islower() and self._spell[layout](corrected):
            result = corrected.capitalize()
        elif word.islower():
            result = corrected
        elif "-" in word and word.istitle():
            result = corrected.title()
        elif word.istitle() or word[:1].isupper() and word[1:].islower():
            result = corrected.capitalize()
        elif word.isupper():
            # Опечатки в аббревиатурах не разворачиваем в обычные слова.
            result = rules.yo.get(lower, lower).upper() if add_yo and layout == Layout.RU else word
        else:
            return None
        if result == word:
            return None
        return Correction(token[:left] + result + token[right:], layout)

    def correct(self, token: str, source: Layout) -> Correction:
        original = Correction(token, source)
        if not MIN_WORD_LENGTH <= len(token) <= MAX_TOKEN_LENGTH or technical_token(token):
            return original

        target = source.other()
        table = TO_RU if source == Layout.EN else TO_EN
        stripped_left = token.lstrip(LEADING_PUNCTUATION)
        inner = stripped_left.rstrip(TRAILING_PUNCTUATION)

        # Знакомое слово в исходном языке сохраняет приоритет, в том числе рядом со знаками.
        if LETTERS[source].fullmatch(inner) and self._spell[source](inner):
            return original

        candidates = [(token, "", "")]
        if inner != token:
            candidates.append(
                (inner, token[: len(token) - len(stripped_left)], stripped_left[len(inner) :])
            )
        for word, prefix, suffix in candidates:
            if len(word) < MIN_WORD_LENGTH:
                continue
            converted = word.translate(table)
            if (
                converted != word
                and LETTERS[target].fullmatch(converted)
                and self._spell[target](converted)
            ):
                return Correction(prefix + converted + suffix, target)
        return original
