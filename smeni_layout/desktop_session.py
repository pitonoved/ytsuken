"""Подключение метода ввода и сохранение настроек из оболочки Qt."""

from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

from . import ENGINE_NAME
from .core import Layout
from .dictionaries import load_corrector
from .settings import Preferences, load_preferences, save_preferences

if TYPE_CHECKING:
    from .ibus_engine import EngineService, InputState


class DesktopSession(QObject):
    changed = pyqtSignal()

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
        self.busy = False
        self.connection_error = ""
        self.settings_error = ""
        try:
            self.preferences = load_preferences(path)
        except (ValueError, OSError) as error:
            self.preferences = Preferences()
            self.settings_error = f"Не удалось загрузить настройки. {error}"

    @property
    def active(self) -> bool:
        return self._service is not None and self._current_engine == ENGINE_NAME

    @property
    def layout(self) -> Layout | None:
        return self._input.layout if self._input else Layout.EN

    def update_preferences(self, preferences: Preferences) -> None:
        if self.preferences == preferences and not self.settings_error:
            return
        try:
            save_preferences(self._path, preferences)
        except OSError as error:
            self.settings_error = f"Не удалось сохранить настройки. {error.strerror or error}"
        else:
            self.settings_error = ""
            self.preferences = preferences
            if self._input:
                self._input.preferences = preferences
        self.changed.emit()

    def _register_engine(self) -> None:
        try:
            from .ibus_engine import EngineService, GLib, InputState, connect_bus
        except (ImportError, ValueError) as error:
            raise RuntimeError("Установите пакеты python3-gi и gir1.2-ibus-1.0.") from error

        bus = connect_bus()
        input_state = InputState(self.preferences, self.changed.emit)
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
