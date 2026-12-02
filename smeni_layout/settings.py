"""Параметры ввода и их хранение в конфигурации пользователя."""

import json
import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile


class Trigger(StrEnum):
    SPACE_OR_ENTER = "space-or-enter"
    SPACE = "space"
    ENTER = "enter"


@dataclass(frozen=True)
class Preferences:
    automatic: bool = True
    trigger: Trigger = Trigger.SPACE_OR_ENTER


def settings_path() -> Path:
    directory = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not directory.is_absolute():
        directory = Path.home() / ".config"
    return directory / "smeni-layout" / "settings.json"


def load_preferences(path: Path) -> Preferences:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Preferences()
    except ValueError as error:
        raise ValueError("Файл настроек повреждён.") from error
    if not isinstance(data, dict):
        raise ValueError("Файл настроек повреждён.")
    automatic = data.get("automatic", True)
    if type(automatic) is not bool:
        raise ValueError("В файле настроек неверное значение автокоррекции.")
    try:
        trigger = Trigger(data.get("trigger", Trigger.SPACE_OR_ENTER))
    except ValueError as error:
        raise ValueError("В файле настроек неверное условие исправления.") from error
    return Preferences(automatic, trigger)


def save_preferences(path: Path, preferences: Preferences) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            json.dump({"automatic": preferences.automatic, "trigger": preferences.trigger}, pending, indent=2)
            pending.write("\n")
            pending.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
