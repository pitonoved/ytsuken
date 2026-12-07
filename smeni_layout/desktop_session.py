"""Подключение метода ввода и сохранение настроек из оболочки Qt."""

import os
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

from . import ENGINE_NAME
from .autostart import autostart_path, is_autostart_enabled, set_autostart
from .core import Layout
from .dictionaries import load_corrector
from .kartaslov import KARTASLOV_LEGACY_FILE
from .settings import AppMode, Preferences, load_preferences, save_preferences, word_exceptions
from .text_dictionaries import (
    DictionaryData, download_dictionary, load_dictionary_data, remove_dictionary,
    text_dictionaries_path,
)

if TYPE_CHECKING:
    from .ibus_engine import EngineService, InputState

_SHORTCUT_REPLAY_WINDOW = 0.1


class DesktopSession(QObject):
    changed = pyqtSignal()
    dictionary_changed = pyqtSignal()
    _download_finished = pyqtSignal(str, str, object)

    def __init__(self, path: Path, dictionaries: Sequence[Path], parent: QObject):
        super().__init__(parent)
        self._path = path
        self._dictionaries = dictionaries
        self._resources = ExitStack()
        self._service: EngineService | None = None
        self._input: InputState | None = None
        self._current_engine = ""
        self._previous_engine = ""
        self._quit_when_ready = False
        self._autostart_path = autostart_path(path)
        self._startup_retry = QTimer(self)
        self._startup_retry.setInterval(750)
        self._startup_retry.timeout.connect(self._try_startup_connection)
        self._startup_deadline = 0.0
        self._text_dictionary_dir = text_dictionaries_path()
        self.dictionary_downloads: set[str] = set()
        self.dictionary_errors: dict[str, str] = {}
        self._dictionary_status: dict[str, DictionaryData] = {}
        self._download_finished.connect(self._finish_dictionary_download)
        self.busy = False
        self.connection_error = ""
        self.settings_error = ""
        self.autostart_error = ""
        self.settings_recovery_required = False
        self._last_pause_shortcut: tuple[str, float] | None = None
        try:
            self.preferences = load_preferences(path)
        except (ValueError, OSError) as error:
            self.preferences = Preferences(automatic=False)
            self.settings_recovery_required = True
            self.settings_error = f"Не удалось загрузить настройки. {error} Импортируйте исправную копию настроек."

    @property
    def active(self) -> bool:
        return self._service is not None and self._current_engine == ENGINE_NAME

    @property
    def layout(self) -> Layout | None:
        return self._input.layout if self._input else Layout.EN

    @property
    def app_mode(self) -> AppMode:
        return self._input.app_mode if self._input else AppMode.AUTO

    @property
    def profiles_ready(self) -> bool:
        return bool(self._input and self._input.profiles_ready)

    @property
    def remember_candidate(self) -> str | None:
        return self._input.remember_candidate if self._input else None

    def set_automatic(self, enabled: bool) -> bool:
        return self.update_preferences(replace(self.preferences, automatic=enabled))

    def set_automatic_from_shortcut(self, enabled: bool, *, source: str) -> bool:
        now = monotonic()
        previous = self._last_pause_shortcut
        if previous is not None and previous[0] != source and now - previous[1] <= _SHORTCUT_REPLAY_WINDOW:
            return True
        if self.set_automatic(enabled):
            self._last_pause_shortcut = source, now
            return True
        return False

    @property
    def autostart_enabled(self) -> bool:
        return is_autostart_enabled(self._autostart_path)

    def set_autostart_enabled(self, enabled: bool) -> None:
        try:
            set_autostart(self._autostart_path, enabled, self._dictionaries)
        except OSError as error:
            self.autostart_error = f"Не удалось изменить автозапуск. {error.strerror or error}"
        else:
            self.autostart_error = ""
        self.changed.emit()

    def remember_exception(self) -> None:
        if self._input and self.remember_candidate:
            try:
                words = word_exceptions((*self.preferences.word_exceptions, self.remember_candidate))
            except ValueError as error:
                self.settings_error = str(error)
                self.changed.emit()
                return
            if self.update_preferences(replace(self.preferences, word_exceptions=words)):
                self._input.clear_exception()
                self.changed.emit()

    def update_preferences(self, preferences: Preferences, *, recover: bool = False) -> bool:
        if self.settings_recovery_required and not recover:
            self.changed.emit()
            return False
        if self.preferences == preferences and not self.settings_error:
            return True
        try:
            save_preferences(self._path, preferences)
        except ValueError as error:
            self.settings_error = str(error)
        except OSError as error:
            self.settings_error = f"Не удалось сохранить настройки. {error.strerror or error}"
        else:
            self.settings_error = ""
            self.settings_recovery_required = False
            self.preferences = preferences
            if self._input:
                self._input.preferences = preferences
        self.changed.emit()
        return not self.settings_error

    def dictionary_status(self, dictionary: str) -> tuple[str, int | None]:
        data = load_dictionary_data(self._text_dictionary_dir, dictionary, self._dictionary_status.get(dictionary))
        self._dictionary_status[dictionary] = data
        size = data.stamp[2] if data.stamp is not None else None
        if data.invalid:
            return "invalid", size
        if size is not None:
            return "installed", size
        if dictionary == "kartaslov":
            try:
                return "legacy", (self._text_dictionary_dir / KARTASLOV_LEGACY_FILE).stat().st_size
            except OSError:
                pass
        return "missing", None

    def download_text_dictionary(self, dictionary: str) -> None:
        if dictionary in self.dictionary_downloads:
            return
        self.dictionary_errors.pop(dictionary, None)
        self.dictionary_downloads.add(dictionary)
        self.dictionary_changed.emit()

        def download() -> None:
            error = ""
            data = None
            try:
                download_dictionary(self._text_dictionary_dir, dictionary)
                data = load_dictionary_data(self._text_dictionary_dir, dictionary)
                if data.invalid:
                    error = "Не удалось прочитать установленный словарь."
            except ValueError as failure:
                error = str(failure)
            except OSError:
                error = "Не удалось сохранить файл словаря."
            self._download_finished.emit(dictionary, error, data)

        QThreadPool.globalInstance().start(download)

    def _finish_dictionary_download(self, dictionary: str, error: str, data: DictionaryData | None) -> None:
        self.dictionary_downloads.discard(dictionary)
        self._dictionary_updated(dictionary, error, data)

    def remove_text_dictionary(self, dictionary: str) -> None:
        if dictionary in self.dictionary_downloads:
            return
        error = ""
        try:
            remove_dictionary(self._text_dictionary_dir, dictionary)
        except OSError as failure:
            error = f"Не удалось удалить словарь. {failure.strerror or failure}"
        self._dictionary_updated(dictionary, error)

    def _dictionary_updated(self, dictionary: str, error: str, data: DictionaryData | None = None) -> None:
        if error:
            self.dictionary_errors[dictionary] = error
        else:
            self.dictionary_errors.pop(dictionary, None)
            if data is not None:
                self._dictionary_status[dictionary] = data
            if self._input:
                self._input.reload_text_rules((dictionary, data) if data is not None else None)
        self.dictionary_changed.emit()

    def _register_engine(self) -> None:
        try:
            from .ibus_engine import EngineService, GLib, InputState, connect_bus
        except (ImportError, ValueError) as error:
            raise RuntimeError("Установите пакеты python3-gi и gir1.2-ibus-1.0.") from error

        bus = connect_bus()
        input_state = InputState(
            self.preferences, self.changed.emit, lambda enabled: self.set_automatic_from_shortcut(enabled, source="ibus"),
            dictionary_dir=self._text_dictionary_dir,
        )
        with ExitStack() as resources:
            corrector = resources.enter_context(load_corrector(self._dictionaries))
            service = EngineService(bus, corrector, input_state)
            resources.callback(service.close)
            bus.set_watch_ibus_signal(True)
            resources.callback(bus.set_watch_ibus_signal, False)
            resources.callback(bus.disconnect, bus.connect("global-engine-changed", self._engine_changed))
            resources.callback(bus.disconnect, bus.connect("disconnected", self._bus_disconnected))

            if "Glib" not in QApplication.instance().eventDispatcher().metaObject().className():
                context = GLib.MainContext.default()
                timer = QTimer(self)

                def dispatch() -> None:
                    for _ in range(16):
                        if not context.iteration(False):
                            break

                timer.timeout.connect(dispatch)
                timer.start(12)
                resources.callback(timer.deleteLater)
                resources.callback(timer.stop)
            self._resources = resources.pop_all()
        self._input = input_state
        self._service = service
        self._refresh_current_engine()

    def _refresh_current_engine(self) -> None:
        description = self._service.bus.get_global_engine()
        self._current_engine = description.get_name() if description else ""

    def _engine_changed(self, _bus, name: str) -> None:
        if name == ENGINE_NAME and not self.active and not self.busy:
            self._previous_engine = self._current_engine
        self._current_engine = name
        self.changed.emit()

    def _bus_disconnected(self, _bus) -> None:
        self.busy = False
        self.close()
        self.connection_error = "Соединение с IBus прервано. Проверьте настройки сеанса и подключитесь снова."
        self.changed.emit()
        if self._quit_when_ready:
            QApplication.exit(0)

    def toggle_connection(self) -> None:
        self._startup_retry.stop()
        self._change_connection(toggle=True)

    def connect_on_startup(self) -> None:
        self._startup_deadline = monotonic() + 15
        self._startup_retry.start()
        self._try_startup_connection()

    def _try_startup_connection(self) -> None:
        if self.active:
            self._startup_retry.stop()
            return
        if monotonic() >= self._startup_deadline:
            self._startup_retry.stop()
            if not self.busy and not self.connection_error:
                self.connection_error = "IBus не был доступен при запуске. Повторите подключение из трея."
            self.changed.emit()
            return
        address = os.environ.get("IBUS_ADDRESS", "")
        # IBus кеширует соединение. При частном IBus Wayland ждём появления сокета.
        if address.startswith("unix:path=") and not Path(address[10:].split(",", 1)[0]).is_socket():
            return
        if not self.busy:
            self._change_connection(toggle=False)

    def _change_connection(self, *, toggle: bool) -> None:
        if self.busy:
            return
        self.connection_error = ""
        try:
            if self._service is None:
                self._register_engine()
            else:
                self._refresh_current_engine()
        except (RuntimeError, OSError, LookupError) as error:
            self.connection_error = str(error)
            self.changed.emit()
            return

        if self.active:
            if toggle:
                self._restore_previous_engine()
        else:
            self._previous_engine = self._current_engine
            self._select_engine(ENGINE_NAME)

    def _restore_previous_engine(self) -> None:
        from .ibus_engine import FALLBACK_ENGINE

        self._select_engine(self._previous_engine or FALLBACK_ENGINE)

    def _select_engine(self, name: str) -> None:
        from .ibus_engine import GLib

        service = self._service
        self.busy = True
        self.changed.emit()

        def finished(bus, result, _data) -> None:
            if service is not self._service:
                return
            try:
                selected = bus.set_global_engine_async_finish(result)
            except GLib.Error:
                selected = False
            self._refresh_current_engine()
            self.busy = False
            if not selected or self._current_engine != name:
                self.connection_error = "IBus не смог сменить метод ввода. Попробуйте ещё раз."
            self.changed.emit()
            if self._quit_when_ready:
                if self.active and name == ENGINE_NAME:
                    self._restore_previous_engine()
                else:
                    QApplication.exit(0)

        service.bus.set_global_engine_async(name, 3000, None, finished, None)

    def request_quit(self) -> None:
        self._startup_retry.stop()
        self._quit_when_ready = True
        if self.busy:
            return
        if self._service:
            self._refresh_current_engine()
        if self.active:
            self._restore_previous_engine()
        else:
            QApplication.exit(0)

    def close(self) -> None:
        self._service = self._input = None
        self._current_engine = self._previous_engine = ""
        self._resources.close()
