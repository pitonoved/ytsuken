"""Запуск приложения, метода ввода и проверки коррекции слов."""

import argparse
import resource
import sys
from pathlib import Path

from . import APP_NAME, APP_SLUG, __version__
from .core import Corrector, Layout
from .dictionaries import load_corrector
from .settings import load_preferences, settings_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=APP_SLUG, description=f"{APP_NAME} — автокоррекция EN ↔ RU для Linux.")
    parser.add_argument("--version", action="version", version=f"{APP_SLUG} {__version__}")
    parser.add_argument("--dictionary-dir", action="append", type=Path, default=[], help="каталог словарей Hunspell")
    commands = parser.add_subparsers(dest="command")
    gui = commands.add_parser("gui", help="открыть настройки и значок в трее (по умолчанию)")
    gui.add_argument("--tray", action="store_true", help="запустить в трее со скрытым окном")
    gui.add_argument("--autostart", action="store_true", help="запустить в трее при входе в сеанс")
    commands.add_parser("demo", help="показать два примера без системных зависимостей")
    check = commands.add_parser("check", help="проверить одно слово по установленным словарям")
    check.add_argument("--from", dest="source", type=Layout, choices=list(Layout), required=True)
    check.add_argument("word")
    commands.add_parser("ibus", help="зарегистрировать метод ввода в IBus на время работы процесса")
    select = commands.add_parser("select", help="выбрать метод ввода в текущем сеансе IBus")
    select.add_argument("engine", nargs="?", help="имя метода ввода (по умолчанию «Йцукен»)")
    args = parser.parse_args(argv)

    if args.command == "demo":
        corrector = Corrector(lambda word: word.lower() == "hello", lambda word: word.lower() == "привет")
        for word, source in (("Ghbdtn", Layout.EN), ("руддщ", Layout.RU)):
            result = corrector.correct(word, source)
            print(f"{word} → {result.text} ({source} → {result.layout})")
        return 0

    try:
        if args.command in (None, "gui", "ibus"):
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        if args.command in (None, "gui"):
            try:
                from .desktop import run
            except ImportError as error:
                raise RuntimeError("Для окна настроек установите пакет python3-pyqt6.") from error
            return run(args.dictionary_dir, tray_only=getattr(args, "tray", False),
                       autostart=getattr(args, "autostart", False))

        if args.command in ("ibus", "select"):
            try:
                from . import ibus_engine
            except (ImportError, ValueError) as error:
                raise RuntimeError("Для IBus установите python3-gi и gir1.2-ibus-1.0.") from error
            if args.command == "select":
                ibus_engine.select(args.engine or ibus_engine.ENGINE_NAME)
                return 0

        with load_corrector(args.dictionary_dir) as corrector:
            if args.command == "check":
                result = corrector.correct(args.word, args.source)
                print(result.text)
            else:
                ibus_engine.run(corrector, load_preferences(settings_path()))
    except KeyboardInterrupt:
        return 0
    except (RuntimeError, OSError, LookupError, ValueError) as error:
        print(f"{APP_NAME} — {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
