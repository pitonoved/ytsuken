"""Параметры ввода и их хранение в конфигурации пользователя."""

import json
import os
import stat
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import APP_SLUG
from .core import MAX_TOKEN_LENGTH
from .local_files import read_regular_file
from .shortcut import DEFAULT_SHORTCUT, DEFAULT_UNDO_SHORTCUT, ManualShortcut, ShortcutAction, pause_shortcut
from .text_rules import TextRules, parse_rules


class AppMode(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"
    OFF = "off"


@dataclass(frozen=True)
class Preferences:
    automatic: bool = True
    word_exceptions: tuple[str, ...] = ()
    app_profiles: dict[str, AppMode] = field(default_factory=dict)
    manual_shortcut: ManualShortcut = DEFAULT_SHORTCUT
    fix_typos: bool = False
    fix_case: bool = False
    add_yo: bool = False
    sound_layout: bool = False
    sound_text: bool = False
    text_rules: TextRules | None = None
    undo_shortcut: ManualShortcut = DEFAULT_UNDO_SHORTCUT
    pause_shortcut: ManualShortcut | None = None

    def __post_init__(self) -> None:
        pause = self.shortcut(ShortcutAction.PAUSE)
        if (self.manual_shortcut.same_keys(self.undo_shortcut)
                or pause.same_keys(self.manual_shortcut) or pause.same_keys(self.undo_shortcut)):
            raise ValueError("Эти клавиши уже назначены другой команде «Йцукена».")

    def shortcut(self, action: ShortcutAction) -> ManualShortcut:
        if action == ShortcutAction.PAUSE:
            return self.pause_shortcut or pause_shortcut(self.manual_shortcut)
        return getattr(self, action.value)


_EXTRA_OPTIONS = ("fix_typos", "fix_case", "add_yo", "sound_layout", "sound_text")
_MAX_SETTINGS_BYTES = 4 * 1024 * 1024
_SETTINGS_TOO_LARGE = "Файл настроек превышает 4 МБ. Уменьшите список исключений, профилей или своих исправлений."
_PREFERENCE_KEYS = {
    "automatic", "word_exceptions", "app_profiles", "text_rules", *_EXTRA_OPTIONS,
    *(action.value for action in ShortcutAction),
}


def word_exceptions(words: Iterable[str]) -> tuple[str, ...]:
    entries: dict[str, str] = {}
    for word in words:
        word = word.strip()
        if not word:
            continue
        if len(word) > MAX_TOKEN_LENGTH or any(char.isspace() or not char.isprintable() for char in word):
            raise ValueError(f"Введите по одному слову на строку (до {MAX_TOKEN_LENGTH} символов).")
        entries.setdefault(word.casefold(), word)
    return tuple(entries.values())


def app_id(value: str) -> str:
    return value.strip().rsplit("/", 1)[-1].casefold().removesuffix(".desktop")


def settings_path() -> Path:
    directory = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not directory.is_absolute():
        directory = Path.home() / ".config"
    return directory / APP_SLUG / "settings.json"


def load_preferences(path: Path, *, for_import: bool = False) -> Preferences:
    try:
        payload = read_regular_file(path, _MAX_SETTINGS_BYTES, invalid="Выберите обычный файл настроек.")
    except FileNotFoundError:
        if for_import:
            raise
        return Preferences()
    if len(payload) > _MAX_SETTINGS_BYTES:
        raise ValueError(_SETTINGS_TOO_LARGE)
    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise ValueError("Файл настроек повреждён.") from error
    if not isinstance(data, dict):
        raise ValueError("Файл настроек повреждён.")
    if for_import and not _PREFERENCE_KEYS.intersection(data):
        raise ValueError("Выберите файл settings.json Йцукена.")
    automatic = data.get("automatic", True)
    if type(automatic) is not bool:
        raise ValueError("В файле настроек неверное значение автокоррекции.")
    words = data.get("word_exceptions", [])
    if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
        raise ValueError("В файле настроек неверный список слов-исключений.")
    modes = data.get("app_profiles", {})
    if not isinstance(modes, dict) or not all(app_id(key) for key in modes):
        raise ValueError("В файле настроек неверный список профилей приложений.")
    try:
        profiles = {app_id(key): AppMode(mode) for key, mode in modes.items()}
    except ValueError as error:
        raise ValueError("В файле настроек указан неизвестный режим приложения.") from error
    try:
        shortcuts = {action.value: ManualShortcut(**data[action.value])
                     for action in ShortcutAction if action.value in data}
    except (TypeError, ValueError) as error:
        raise ValueError("В файле настроек неверное назначение горячей клавиши.") from error
    options = {name: data.get(name, False) for name in _EXTRA_OPTIONS}
    if any(type(value) is not bool for value in options.values()):
        raise ValueError("В файле настроек неверное значение для исправлений или звуков.")
    rules = parse_rules(data["text_rules"]) if "text_rules" in data else None
    return Preferences(automatic, word_exceptions(words), profiles, text_rules=rules, **shortcuts, **options)


def _shortcut_data(shortcut: ManualShortcut) -> dict:
    data = asdict(shortcut)
    if not shortcut.modifier_keys:
        del data["modifier_keys"]
    return data


def save_preferences(path: Path, preferences: Preferences) -> None:
    data = {
        "automatic": preferences.automatic,
        "word_exceptions": preferences.word_exceptions,
        "app_profiles": preferences.app_profiles,
        "manual_shortcut": _shortcut_data(preferences.manual_shortcut),
        "undo_shortcut": _shortcut_data(preferences.undo_shortcut),
        **{name: getattr(preferences, name) for name in _EXTRA_OPTIONS},
    }
    if preferences.text_rules is not None:
        rules = preferences.text_rules
        data["text_rules"] = {"version": rules.version, "typos": dict(rules.typos), "yo": dict(rules.yo)}
    if preferences.pause_shortcut is not None:
        data["pause_shortcut"] = _shortcut_data(preferences.pause_shortcut)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            json.dump(data, pending, ensure_ascii=False, indent=2)
            pending.write("\n")
            pending.flush()
            if os.fstat(pending.fileno()).st_size > _MAX_SETTINGS_BYTES:
                raise ValueError(_SETTINGS_TOO_LARGE)
            pending.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
