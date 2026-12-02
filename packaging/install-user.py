#!/usr/bin/env python3
"""Установка приложения и ярлыка в пользовательские каталоги Linux."""

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipapp
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from smeni_layout import APP_NAME, ENGINE_NAME

PYTHON = Path("/usr/bin/python3")
NAME = ENGINE_NAME
RUNTIME_FILES = {
    "usr/bin/ibus-daemon": "ibus-daemon",
    "usr/libexec/ibus-engine-simple": "ibus-engine-simple",
    "usr/libexec/ibus-wayland": "ibus-wayland",
    "usr/share/hunspell/ru_RU.aff": "dictionaries/ru_RU.aff",
    "usr/share/hunspell/ru_RU.dic": "dictionaries/ru_RU.dic",
}


def put(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            pending.write(data)
            pending.close()
            temporary.chmod(mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def desktop_entry(path: Path, name: str, program: Path, icon: Path, extra: str) -> None:
    command = str(program).replace("%", "%%")
    command = "".join("\\" + char if char in '\\"`$' else char for char in command)
    command = command.replace("\\", "\\\\")
    icon_value = str(icon).translate(str.maketrans({"\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t"}))
    text = (
        f'[Desktop Entry]\nType=Application\nName={name}\nExec="{command}"\n'
        f"Icon={icon_value}\nTerminal=false\n{extra}"
    )
    put(path, text.encode())


def stage_runtime(source: Path, bundle: Path, installed_bundle: Path) -> None:
    runtime = bundle / "runtime"
    for original, name in RUNTIME_FILES.items():
        destination = runtime / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / original, destination)
    typelibs = list((source / "usr/lib").glob("*/girepository-1.0/IBus-1.0.typelib"))
    if len(typelibs) != 1:
        raise ValueError("В каталоге нужен один IBus-1.0.typelib сборки для этой системы.")
    shutil.copy2(typelibs[0], runtime / "IBus-1.0.typelib")
    component = ElementTree.parse("/usr/share/ibus/component/simple.xml")
    component.find("exec").text = shlex.quote(str(installed_bundle / "runtime" / "ibus-engine-simple"))
    for engine in component.findall("engines/engine"):
        if engine.findtext("name") == "xkb:us::eng":
            engine.find("layout").text = "default"
            break
    components = runtime / "components"
    components.mkdir()
    component.write(components / "simple.xml", encoding="utf-8", xml_declaration=True)
    shutil.copy2(ROOT / "packaging" / "kde-ibus.sh", bundle / "kde-ibus")
    (bundle / "kde-ibus").chmod(0o755)


def launcher(bundle: Path, private_ibus: bool) -> bytes:
    return f'''#!{PYTHON}
import os
import sys
from pathlib import Path

bundle = Path({str(bundle)!r})
args = []
if {private_ibus!r}:
    runtime = bundle / "runtime"
    typelibs = os.environ.get("GI_TYPELIB_PATH")
    os.environ["GI_TYPELIB_PATH"] = str(runtime) + (os.pathsep + typelibs if typelibs else "")
    session = os.environ.get("XDG_RUNTIME_DIR")
    if session:
        socket = Path(session) / "smeni-layout" / "ibus.sock"
        os.environ.setdefault("IBUS_ADDRESS", f"unix:path={{socket}}")
    args = ["--dictionary-dir", str(runtime / "dictionaries")]
os.execv({str(PYTHON)!r}, [{str(PYTHON)!r}, str(bundle / "app.pyz"), *args, *sys.argv[1:]])
'''.encode()


def install(data: Path, bin_dir: Path, ibus_root: Path | None) -> str:
    with tempfile.TemporaryDirectory() as temporary:
        staging = Path(temporary)
        source = staging / "source"
        shutil.copytree(ROOT / "smeni_layout", source / "smeni_layout", ignore=shutil.ignore_patterns("__pycache__"))
        (source / "__main__.py").write_text("from smeni_layout.__main__ import main\nraise SystemExit(main())\n")
        archive = staging / "app.pyz"
        zipapp.create_archive(source, archive, compressed=True)
        version_output = subprocess.check_output([PYTHON, archive, "--version"], text=True).strip()
        package, version = version_output.split()
        if package != NAME or any(not part.isdecimal() for part in version.split(".")):
            raise ValueError(f"Некорректная версия {version_output!r}.")
        bundle = data / NAME / version
        if ibus_root is not None:
            stage_runtime(ibus_root, staging, bundle)
            for path in (staging / "runtime").rglob("*"):
                if path.is_file():
                    put(bundle / path.relative_to(staging), path.read_bytes(), path.stat().st_mode & 0o777)
            put(bundle / "kde-ibus", (staging / "kde-ibus").read_bytes(), 0o755)
        put(bundle / "app.pyz", archive.read_bytes())

    executable = bin_dir / NAME
    put(executable, launcher(bundle, ibus_root is not None), 0o755)
    icon = data / "icons/hicolor/scalable/apps" / f"{NAME}.svg"
    put(icon, (ROOT / "packaging" / f"{NAME}.svg").read_bytes())
    desktop_entry(data / "applications" / f"{NAME}.desktop", APP_NAME, executable, icon,
                  "GenericName=Keyboard layout switcher\nGenericName[ru]=Переключатель раскладки\nCategories=Utility;\n")
    if ibus_root is not None:
        desktop_entry(data / "applications" / f"{NAME}-ibus.desktop", f"IBus Wayland — {APP_NAME}",
                      bundle / "kde-ibus", icon, "NoDisplay=true\nX-KDE-Wayland-VirtualKeyboard=true\n")
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=f"Установка «{APP_NAME}» для текущего пользователя.")
    parser.add_argument("--bin-dir", type=Path, default=Path.home() / ".local/bin")
    parser.add_argument("--ibus-root", type=Path, help="каталог с извлечёнными пакетами IBus для KDE Wayland")
    args = parser.parse_args()
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local/share"
    try:
        version = install(data, args.bin_dir.resolve(), args.ibus_root)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Не удалось установить приложение. {error}\n")
    print(f"{APP_NAME} {version} установлен в {data / NAME}.")


if __name__ == "__main__":
    main()
