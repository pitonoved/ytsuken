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
LETTERS = {Layout.EN: re.compile(r"[A-Za-z]+"), Layout.RU: re.compile(r"[А-Яа-яЁё]+")}
LEADING_PUNCTUATION = "([\"'«“„"
TRAILING_PUNCTUATION = ",.!?;:)]\"'»”"
MIN_WORD_LENGTH = 3
MAX_TOKEN_LENGTH = 96


def render_key(character: str, layout: Layout) -> str:
    """Отображает клавишу базовой раскладки US в раскладке метода ввода."""
    return character.translate(US_TO_RU_KEYVAL) if layout == Layout.RU else character


@dataclass(frozen=True)
class Correction:
    text: str
    layout: Layout


class Corrector:
    def __init__(self, english: Callable[[str], bool], russian: Callable[[str], bool]):
        self._spell = {Layout.EN: english, Layout.RU: russian}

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
