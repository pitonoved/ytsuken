"""Локальные словари Hunspell, установленные дистрибутивом."""

import codecs
import ctypes
import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from ctypes.util import find_library
from pathlib import Path

from .core import Corrector

DEFAULT_DIRECTORIES = (Path("/usr/share/hunspell"), Path("/usr/share/myspell/dicts"))


def _dictionary_path(name: str, directories: Sequence[Path]) -> Path:
    for directory in directories:
        stem = directory / name
        if stem.with_suffix(".aff").is_file() and stem.with_suffix(".dic").is_file():
            return stem
    raise RuntimeError(f"Не найден словарь {name} (.aff и .dic). Установите hunspell-en-us и hunspell-ru.")


def _hunspell_library() -> ctypes.CDLL:
    name = find_library("hunspell-1.7") or find_library("hunspell")
    if not name:
        raise RuntimeError("Не найдена библиотека Hunspell. Установите пакет hunspell.")
    library = ctypes.CDLL(name)
    library.Hunspell_create.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    library.Hunspell_create.restype = ctypes.c_void_p
    library.Hunspell_destroy.argtypes = [ctypes.c_void_p]
    library.Hunspell_destroy.restype = None
    library.Hunspell_get_dic_encoding.argtypes = [ctypes.c_void_p]
    library.Hunspell_get_dic_encoding.restype = ctypes.c_char_p
    library.Hunspell_spell.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    library.Hunspell_spell.restype = ctypes.c_int
    return library


@contextmanager
def _dictionary(library: ctypes.CDLL, stem: Path) -> Iterator[Callable[[str], bool]]:
    handle = library.Hunspell_create(
        os.fsencode(stem.with_suffix(".aff")), os.fsencode(stem.with_suffix(".dic"))
    )
    if not handle:
        raise RuntimeError(f"Hunspell не смог открыть словарь {stem}.")
    try:
        encoding = library.Hunspell_get_dic_encoding(handle).decode("ascii")
        encoding = codecs.lookup(encoding).name

        def spell(word: str) -> bool:
            try:
                encoded = word.encode(encoding)
            except UnicodeEncodeError:
                return False
            return library.Hunspell_spell(handle, encoded) > 0

        yield spell
    finally:
        library.Hunspell_destroy(handle)


@contextmanager
def load_corrector(extra_directories: Sequence[Path] = ()) -> Iterator[Corrector]:
    directories = (*extra_directories, *DEFAULT_DIRECTORIES)
    english = _dictionary_path("en_US", directories)
    russian = _dictionary_path("ru_RU", directories)
    library = _hunspell_library()
    with ExitStack() as stack:
        yield Corrector(
            stack.enter_context(_dictionary(library, english)),
            stack.enter_context(_dictionary(library, russian)),
        )
