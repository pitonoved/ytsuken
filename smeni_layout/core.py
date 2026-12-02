"""Преобразование US QWERTY ↔ ЙЦУКЕН и принятие решения по словарям."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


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


@dataclass(frozen=True)
class Correction:
    text: str
    layout: Layout


class Corrector:
    def __init__(self, english: Callable[[str], bool], russian: Callable[[str], bool],
                 prefixes: dict[Layout, set[str]] | None = None):
        self._spell = {Layout.EN: english, Layout.RU: russian}
        self._prefixes = prefixes or {}

    def correct_while_typing(self, token: str, source: Layout) -> Correction:
        original = Correction(token, source)
        if not EARLY_WORD_LENGTH <= len(token) <= MAX_TOKEN_LENGTH:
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

    def correct(self, token: str, source: Layout) -> Correction:
        original = Correction(token, source)
        if not MIN_WORD_LENGTH <= len(token) <= MAX_TOKEN_LENGTH:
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
