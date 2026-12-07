"""Правила исправления текста из локальных словарей и файлов пользователя."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .local_files import read_regular_file
from .text_dictionaries import load_dictionary_data

_ENGLISH = re.compile(r"[a-z]{1,96}")
_RUSSIAN = re.compile(r"[а-яё]{1,96}")
_MAX_FILE_BYTES = 512 * 1024
_MAX_PAIRS = 4096
_DICTIONARY_RULES_VERSION = 2


@dataclass(frozen=True)
class TextRules:
    version: int
    typos: Mapping[str, str]
    yo: Mapping[str, str]


_LOCAL_ENGLISH_TYPOS = {
    "adn": "and", "becuase": "because", "definately": "definitely", "exmaple": "example",
    "freind": "friend", "langauge": "language", "recieve": "receive", "seperate": "separate",
    "teh": "the", "tommorow": "tomorrow", "wierd": "weird", "woudl": "would",
}
_LOCAL_RUSSIAN_TYPOS = {
    "большенство": "большинство", "будующий": "будущий", "извените": "извините",
    "интерестный": "интересный", "необхадимо": "необходимо", "пожалуста": "пожалуйста",
    "превет": "привет", "првиет": "привет", "привте": "привет",
    "севодня": "сегодня", "спаисбо": "спасибо", "спаибо": "спасибо", "спосибо": "спасибо",
    "темпиратура": "температура",
}


def rules_version(extra: TextRules | None) -> int:
    return max(_DICTIONARY_RULES_VERSION, extra.version) if extra else _DICTIONARY_RULES_VERSION


def parse_rules(data: object) -> TextRules:
    if not isinstance(data, dict) or set(data) - {"version", "typos", "yo"}:
        raise ValueError("Используйте разделы «typos» для опечаток и «yo» для буквы «ё».")
    version = data.get("version", _DICTIONARY_RULES_VERSION)
    if type(version) is not int or version < 1:
        raise ValueError("Версия правил должна быть положительным целым числом.")
    typos, yo = data.get("typos", {}), data.get("yo", {})
    if not isinstance(typos, dict) or not isinstance(yo, dict):
        raise ValueError("Укажите пары из двух слов в разделах «typos» и «yo».")
    if len(typos) + len(yo) > _MAX_PAIRS:
        raise ValueError(f"Оставьте в файле до {_MAX_PAIRS} исправлений.")
    for source, target in typos.items():
        if (not isinstance(source, str) or not isinstance(target, str) or source == target
                or not any(pattern.fullmatch(source) and pattern.fullmatch(target) for pattern in (_ENGLISH, _RUSSIAN))):
            raise ValueError("Каждое правило опечаток должно заменять одно слово на другое в том же языке.")
    for source, target in yo.items():
        if (not isinstance(source, str) or not isinstance(target, str) or source == target
                or not _RUSSIAN.fullmatch(source) or target.replace("ё", "е") != source):
            raise ValueError("Правила для буквы «ё» могут заменять только «е» на «ё» в русских словах.")
    return TextRules(version, typos, yo)


def read_rules(path: Path) -> TextRules:
    payload = read_regular_file(path, _MAX_FILE_BYTES, invalid="Выберите обычный файл правил.")
    if len(payload) > _MAX_FILE_BYTES:
        raise ValueError("Файл правил слишком большой.")
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError) as error:
        raise ValueError("Файл правил должен быть в формате JSON.") from error
    return parse_rules(data)


def spelling_typos(dictionaries: Mapping[str, Mapping[str, str]], extra: TextRules | None) -> dict[str, str]:
    typos = {}
    for language, local in (("en", _LOCAL_ENGLISH_TYPOS), ("ru", _LOCAL_RUSSIAN_TYPOS)):
        if pairs := dictionaries.get(language):
            typos.update(pairs)
            typos.update(local)
    if extra:
        typos.update(extra.typos)
    return typos


def effective_rules(extra: TextRules | None, directory: Path, *, fix_typos: bool, add_yo: bool) -> TextRules:
    dictionaries = {key: load_dictionary_data(directory, key).words for key in ("en", "ru")} if fix_typos else {}
    typos = spelling_typos(dictionaries, extra) if fix_typos else {}
    yo = dict(load_dictionary_data(directory, "yo").words) if add_yo else {}
    if extra and add_yo:
        yo.update(extra.yo)
    return TextRules(rules_version(extra), typos, yo)
