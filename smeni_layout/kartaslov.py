"""Исходный словарь L1_5 проекта «Карта слов»."""

import csv
import io
from pathlib import Path

from .local_files import read_regular_file

KARTASLOV_REVISION = "261eb5a10f558da87c5d8c0bfc51c3cd79719799"
KARTASLOV_SOURCE = f"https://github.com/dkulagin/kartaslov/tree/{KARTASLOV_REVISION}/dataset/orfo_and_typos"
KARTASLOV_LICENSE = "https://creativecommons.org/licenses/by-nc-sa/4.0/"
KARTASLOV_LICENSE_NAME = "CC BY-NC-SA 4.0"
KARTASLOV_ATTRIBUTION_FILE = "kartaslov-l1_5.LICENSE.txt"
KARTASLOV_LEGACY_FILE = "kartaslov-l1_5.tsv"

KARTASLOV_ATTRIBUTION = (
    "Орфографические ошибки и опечатки — проект «Карта слов» (dkulagin).\n"
    f"Источник: {KARTASLOV_SOURCE}\n"
    f"Лицензия: {KARTASLOV_LICENSE_NAME} — {KARTASLOV_LICENSE}\n"
    "Исходный CSV проекта сохранён без изменений.\n"
    "Для некоммерческого использования. При распространении сохраняйте атрибуцию и условия лицензии.\n"
)


def read_kartaslov(path: Path) -> dict[str, str]:
    limit = 8 * 1024 * 1024
    data = read_regular_file(path, limit, invalid="Словарь не является обычным файлом.")
    if len(data) > limit:
        raise ValueError("Файл словаря слишком большой.")
    return parse_kartaslov(data)


def parse_kartaslov(payload: bytes) -> dict[str, str]:
    try:
        with io.StringIO(payload.decode("utf-8-sig"), newline="") as source:
            rows = csv.reader(source, delimiter=";", strict=True)
            if next(rows, []) != ["CORRECT", "MISTAKE", "WEIGHT"]:
                raise ValueError("Неверный заголовок словаря «Карта слов».")
            pairs = {}
            for target, source, _ in rows:
                pairs.setdefault(source, target)
            return pairs
    except csv.Error as error:
        raise ValueError("Неверный формат словаря «Карта слов».") from error
