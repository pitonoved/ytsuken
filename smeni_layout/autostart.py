"""Автозапуск приложения через пользовательскую запись XDG."""

import os
import sys
from collections.abc import Sequence
from configparser import ConfigParser, Error
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import APP_NAME, ENGINE_NAME


def desktop_exec(arguments: Sequence[str]) -> str:
    def quote(argument: str) -> str:
        argument = argument.replace("%", "%%")
        argument = "".join("\\" + char if char in '\\"\x60$' else char for char in argument)
        return '"' + argument.replace("\\", "\\\\") + '"'

    return " ".join(map(quote, arguments))


def autostart_path(settings_file: Path) -> Path:
    return settings_file.parent.parent / "autostart" / f"{ENGINE_NAME}.desktop"


def is_autostart_enabled(path: Path) -> bool:
    desktop = ConfigParser(interpolation=None)
    try:
        with path.open(encoding="utf-8") as source:
            desktop.read_file(source)
        entry = desktop["Desktop Entry"]
        return bool(entry.get("Exec")) and not entry.getboolean("Hidden", False)
    except (OSError, KeyError, ValueError, Error):
        return False


def _launch_command(dictionary_dirs: Sequence[Path]) -> tuple[list[str], Path | None]:
    launcher = Path(os.environ.get("SMENI_LAYOUT_LAUNCHER", ""))
    if launcher.is_absolute():
        return [str(launcher), "gui", "--autostart"], None

    executable = Path(sys.argv[0]).resolve()
    options = [arg for directory in dictionary_dirs for arg in ("--dictionary-dir", str(directory.resolve()))]
    if executable.suffix == ".pyz":
        return [sys.executable, str(executable), *options, "gui", "--autostart"], None
    return [sys.executable, "-m", "smeni_layout", *options, "gui", "--autostart"], Path(__file__).resolve().parents[1]


def set_autostart(path: Path, enabled: bool, dictionary_dirs: Sequence[Path]) -> None:
    if not enabled:
        path.unlink(missing_ok=True)
        return

    command, directory = _launch_command(dictionary_dirs)
    entry = (
        f"[Desktop Entry]\nType=Application\nName={APP_NAME}\nIcon={ENGINE_NAME}\n"
        f"Exec={desktop_exec(command)}\nTerminal=false\n"
    )
    if directory is not None:
        escaped = str(directory).translate(str.maketrans({"\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r"}))
        entry += f"Path={escaped}\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            pending.write(entry)
            pending.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
