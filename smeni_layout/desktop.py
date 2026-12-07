"""Окно настроек и значок приложения в системном трее."""

import os
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

from PyQt6.QtCore import QEvent, QLockFile, QRectF, QSignalBlocker, QSize, QStandardPaths, QTimer, Qt
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QStackedWidget,
    QStyle, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from . import APP_NAME, APP_SLUG, ENGINE_NAME, __version__
from .desktop_session import DesktopSession
from .profile_editor import ProfileEditor
from .settings import AppMode, load_preferences, settings_path, word_exceptions
from .settings_layout import settings_page
from .shortcut import ModifierChord, ShortcutAction
from .shortcut_editor import ShortcutEditor, qt_modifier_mask
from .text_options import SoundOptions, TextOptions


BRAND_OLIVE = "#455128"
BRAND_CREAM = "#fff7d6"
BRAND_PEAR = "#dceb90"


def app_icon() -> QIcon:
    artwork = files(__package__).joinpath("data", f"{APP_SLUG}.svg").read_bytes()
    pixmap = QPixmap()
    if pixmap.loadFromData(artwork):
        return QIcon(pixmap)
    return layout_icon("Й", automatic=True)


def layout_icon(mark: str, *, automatic: bool) -> QIcon:
    result = QIcon()
    background = BRAND_OLIVE if automatic else "#5d614e"
    foreground = BRAND_PEAR if automatic else BRAND_CREAM
    for size in (32, 64, 128):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 32, size / 32)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(QRectF(1, 1, 30, 30), 8, 8)
        font = QFont(QApplication.font())
        font.setBold(True)
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(QColor(foreground))
        painter.drawText(QRectF(1, 1, 30, 29), Qt.AlignmentFlag.AlignCenter, mark)
        painter.end()
        result.addPixmap(pixmap)
    return result


def text(label: str = "", role: str = "") -> QLabel:
    widget = QLabel(label)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    widget.setWordWrap(True)
    return widget


def card() -> tuple[QFrame, QVBoxLayout]:
    widget = QFrame()
    widget.setObjectName("card")
    widget.setFrameShape(QFrame.Shape.StyledPanel)
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(17, 15, 17, 15)
    layout.setSpacing(11)
    return widget, layout


class Switch(QCheckBox):
    def __init__(self, label: str):
        super().__init__()
        self.setAccessibleName(label)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFixedSize(52, 34)

    def hitButton(self, position) -> bool:
        return self.rect().contains(position)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(5, (self.height() - 24) / 2, 42, 24)
        palette = self.palette()
        highlight = palette.color(QPalette.ColorRole.Highlight)
        if self.hasFocus():
            painter.setPen(QPen(highlight, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-3, -3, 3, 3), 15, 15)
        checked = self.isChecked()
        outline = highlight if self.underMouse() else palette.color(QPalette.ColorRole.Mid)
        painter.setPen(Qt.PenStyle.NoPen if checked else QPen(outline))
        painter.setBrush(palette.color(QPalette.ColorRole.Highlight if checked else QPalette.ColorRole.Button))
        painter.drawRoundedRect(track, 12, 12)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(palette.color(QPalette.ColorRole.HighlightedText if checked else QPalette.ColorRole.ButtonText))
        painter.drawEllipse(QRectF(26 if checked else 9, track.top() + 4, 16, 16))


class WordExceptionsEditor(QWidget):
    def __init__(self, session: DesktopSession, parent: QWidget):
        super().__init__(parent)
        self._session = session
        self._source: tuple[str, ...] = ()
        body, footer = settings_page(self, "Слова-исключения")
        label = text("По одному слову на строку.")
        self._editor = QPlainTextEdit()
        self._editor.setMinimumHeight(96)
        self._editor.setAccessibleName("Список слов-исключений")
        label.setBuddy(self._editor)
        body.addWidget(label)
        body.addWidget(self._editor, 1)
        self._remember = QPushButton("Добавить отменённое слово")
        self._remember.clicked.connect(self._append_remembered_word)
        body.addWidget(self._remember, alignment=Qt.AlignmentFlag.AlignLeading)
        self._error = text(role="error")
        footer.addWidget(self._error)
        self._error.hide()
        footer.addStretch(1)
        buttons = QDialogButtonBox()
        self._save_button = buttons.addButton("Сохранить", QDialogButtonBox.ButtonRole.AcceptRole)
        self._save_button.clicked.connect(self._save)
        self._cancel_button = buttons.addButton("Отменить изменения", QDialogButtonBox.ButtonRole.RejectRole)
        self._cancel_button.clicked.connect(self.reload)
        footer.addWidget(buttons)
        self._editor.textChanged.connect(self._refresh_actions)
        session.changed.connect(self._sync)
        self.reload()

    def reload(self) -> None:
        self._source = self._session.preferences.word_exceptions
        self._editor.setPlainText("\n".join(self._source))
        self._error.hide()
        self._refresh_actions()

    def _sync(self) -> None:
        if self._source != self._session.preferences.word_exceptions and not self._save_button.isEnabled():
            self.reload()
        else:
            self._refresh_actions()

    def _refresh_actions(self) -> None:
        content = self._editor.toPlainText()
        changed = content != "\n".join(self._source)
        self._save_button.setEnabled(changed)
        self._cancel_button.setEnabled(changed or not self._error.isHidden())
        candidate = self._session.remember_candidate
        self._remember.setVisible(bool(candidate))
        self._remember.setEnabled(bool(candidate) and candidate.casefold() not in {
            line.strip().casefold() for line in content.splitlines()
        })

    def _append_remembered_word(self) -> None:
        if candidate := self._session.remember_candidate:
            self._editor.appendPlainText(candidate)

    def _save(self) -> None:
        preferences = self._session.preferences
        added_in_tray = (word for word in preferences.word_exceptions if word not in self._source)
        try:
            words = word_exceptions((*self._editor.toPlainText().splitlines(), *added_in_tray))
        except ValueError as error:
            self._error.setText(str(error))
        else:
            if self._session.update_preferences(replace(preferences, word_exceptions=words)):
                self.reload()
                return
            self._error.setText(self._session.settings_error)
        self._error.show()
        self._refresh_actions()
        self._editor.setFocus()


class SettingsWindow(QWidget):
    def __init__(self, session: DesktopSession):
        super().__init__()
        self.session = session
        self._pause_chord = ModifierChord()
        self._pause_modifier_keys: tuple[int, ...] = ()
        self.setObjectName("settings")
        self.setWindowTitle(f"Настройки — {APP_NAME}")
        self.setWindowIcon(app_icon())
        self.resize(920, 820)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setBackgroundRole(QPalette.ColorRole.AlternateBase)
        sidebar.setAutoFillBackground(True)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(12, 20, 12, 16)
        side.setSpacing(16)
        brand = QHBoxLayout()
        brand.setContentsMargins(8, 0, 8, 0)
        brand.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(QSize(34, 34), self.devicePixelRatioF()))
        brand.addWidget(logo)
        brand.addWidget(text(APP_NAME, "brand"), 1)
        side.addLayout(brand)

        self._navigation = QListWidget()
        self._navigation.setObjectName("navigation")
        self._navigation.setAccessibleName("Разделы настроек")
        self._navigation.setIconSize(QSize(20, 20))
        self._navigation.setFrameShape(QFrame.Shape.NoFrame)
        self._navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._navigation.setMouseTracking(True)
        self._navigation.viewport().setAutoFillBackground(False)
        self._navigation.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
        self._navigation.setSpacing(2)
        side.addWidget(self._navigation, 1)
        self.tray_hint = text("При закрытии окно сворачивается в трей", "muted")
        self.tray_hint.setIndent(8)
        side.addWidget(self.tray_hint)
        layout.addWidget(sidebar)
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.VLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)

        panel = QWidget()
        right = QVBoxLayout(panel)
        right.setContentsMargins(26, 22, 26, 18)
        right.setSpacing(8)
        pages = QStackedWidget()
        right.addWidget(pages, 1)
        self.error = text(role="error")
        right.addWidget(self.error)
        layout.addWidget(panel, 1)

        self._text_page = TextOptions(session, pages)
        self._sound_page = SoundOptions(session, pages)
        self._words_page = WordExceptionsEditor(session, pages)
        self._profiles_page = ProfileEditor(session, pages)
        entries = (
            ("Основные", "preferences-system", QStyle.StandardPixmap.SP_ComputerIcon, self._general_page()),
            ("Горячие клавиши", "preferences-desktop-keyboard", QStyle.StandardPixmap.SP_ArrowRight, self._shortcuts_page()),
            ("Исправления и словари", "tools-check-spelling", QStyle.StandardPixmap.SP_DialogApplyButton, self._text_page),
            ("Звуки", "preferences-desktop-sound", QStyle.StandardPixmap.SP_MediaVolume, self._sound_page),
            ("Слова-исключения", "view-list-details", QStyle.StandardPixmap.SP_FileDialogDetailedView, self._words_page),
            ("Профили приложений", "preferences-system-windows", QStyle.StandardPixmap.SP_DirIcon, self._profiles_page),
            ("О программе", "help-about", QStyle.StandardPixmap.SP_MessageBoxInformation, self._about_page()),
        )
        for title, theme_icon, fallback, page in entries:
            source = QIcon.fromTheme(theme_icon, self.style().standardIcon(fallback))
            item_icon = source
            if theme_icon == "preferences-system":
                # Some icon themes lose the details of this icon when tinting it for selection.
                item_icon = QIcon()
                for scale in (1.0, 2.0):
                    pixmap = source.pixmap(self._navigation.iconSize(), scale)
                    for mode in (QIcon.Mode.Normal, QIcon.Mode.Active, QIcon.Mode.Selected):
                        item_icon.addPixmap(pixmap, mode)
            item = QListWidgetItem(item_icon, title)
            item.setSizeHint(QSize(0, max(20, self._navigation.fontMetrics().height()) + 16))
            self._navigation.addItem(item)
            pages.addWidget(page)
        longest = max(self._navigation.fontMetrics().horizontalAdvance(title) for title, *_ in entries)
        self._navigation.setFixedWidth(max(198, longest + 58))
        self._navigation.currentRowChanged.connect(pages.setCurrentIndex)
        self._navigation.setCurrentRow(0)
        self._navigation.setFocus()

        self.setStyleSheet("""
            QLabel#brand { font-size: 16pt; font-weight: 700; }
            QLabel#pageTitle { font-size: 20pt; font-weight: 700; }
            QLabel#strong, QLabel#error { font-weight: 600; }
        """)
        session.changed.connect(self.refresh)
        self.refresh()
        QApplication.instance().installEventFilter(self)

    def _general_page(self) -> QWidget:
        page = QWidget()
        layout, _ = settings_page(page, "Основные")
        general, options = card()
        self.automatic = Switch("Автокоррекция")
        self.automatic.toggled.connect(self.session.set_automatic)
        options.addLayout(self._row(self.automatic.accessibleName(), self.automatic,
                                    "Исправляет раскладку и применяет выбранные правила при наборе"))
        self._divider(options)
        self.autostart = Switch("Запускать при входе в систему")
        self.autostart.toggled.connect(self.session.set_autostart_enabled)
        options.addLayout(self._row(self.autostart.accessibleName(), self.autostart))
        layout.addWidget(general)
        import_button = QPushButton("Импорт настроек…")
        import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        import_button.clicked.connect(self._import_preferences)
        layout.addWidget(import_button, 0, Qt.AlignmentFlag.AlignLeading)
        layout.addStretch(1)
        return page

    def _shortcuts_page(self) -> QWidget:
        page = QWidget()
        layout, _ = settings_page(page, "Горячие клавиши")
        shortcuts, options = card()
        self._shortcut_buttons = {}
        for action, title in (
            (ShortcutAction.MANUAL, "Исправить слово или выделение"),
            (ShortcutAction.UNDO, "Отменить исправление"),
            (ShortcutAction.PAUSE, "Пауза и возобновление автокоррекции"),
        ):
            if self._shortcut_buttons:
                self._divider(options)
            button = QPushButton()
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _, command=action: self._edit_shortcut(command))
            self._shortcut_buttons[action] = button
            options.addLayout(self._row(title, button))
        layout.addWidget(shortcuts)
        layout.addStretch(1)
        return page

    def _about_page(self) -> QWidget:
        page = QWidget()
        layout, _ = settings_page(page, "О программе")

        header = QHBoxLayout()
        header.setSpacing(14)
        logo = QLabel()
        logo.setPixmap(self.windowIcon().pixmap(QSize(56, 56), self.devicePixelRatioF()))
        header.addWidget(logo)
        identity = QVBoxLayout()
        identity.setSpacing(2)
        identity.addWidget(text(APP_NAME, "brand"))
        version = text(f"Версия {__version__}")
        version.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                        Qt.TextInteractionFlag.TextSelectableByKeyboard)
        identity.addWidget(version)
        header.addLayout(identity, 1)
        layout.addLayout(header)

        layout.addWidget(text(
            "Йцукен автоматически исправляет текст, набранный в неверной русской или английской раскладке. "
            "По горячей клавише можно исправить слово перед курсором или выделенный текст."
        ))
        layout.addWidget(text(
            "В настройках можно включить исправление опечаток и расстановку буквы «ё». "
            "Введённый текст обрабатывается локально."
        ))
        layout.addStretch(1)
        return page

    @staticmethod
    def _row(title: str, control: QWidget, description: str = "") -> QVBoxLayout:
        row = QVBoxLayout()
        row.setSpacing(4)
        line = QHBoxLayout()
        line.setSpacing(14)
        line.addWidget(text(title, "strong"), 1)
        line.addWidget(control)
        row.addLayout(line)
        if description:
            label = text(description, "muted")
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            row.addWidget(label)
        return row

    @staticmethod
    def _divider(layout: QVBoxLayout) -> None:
        separator = QFrame()
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)

    def _edit_shortcut(self, action: ShortcutAction) -> None:
        dialog = ShortcutEditor(self.session, self, action)
        dialog.exec()
        dialog.deleteLater()

    def _import_preferences(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, "Импорт настроек Йцукена", str(settings_path().parent), "Файлы настроек (*.json)",
        )
        if not filename:
            return
        path = Path(filename)
        try:
            preferences = load_preferences(path, for_import=True)
        except ValueError as error:
            QMessageBox.warning(self, "Импорт настроек", str(error))
            return
        except OSError:
            QMessageBox.warning(self, "Импорт настроек", "Выберите доступный файл settings.json.")
            return

        confirm = QMessageBox(self)
        confirm.setWindowTitle("Импорт настроек")
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText("Заменить текущие настройки?")
        confirm.setInformativeText(f"Йцукен применит параметры из файла «{path.name}».")
        replace_button = confirm.addButton("Заменить настройки", QMessageBox.ButtonRole.AcceptRole)
        cancel = confirm.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.exec()
        if confirm.clickedButton() is replace_button and self.session.update_preferences(preferences, recover=True):
            self._text_page.reload()
            self._sound_page.reload()
            self._words_page.reload()
            self._profiles_page.reload()
            QMessageBox.information(self, "Импорт настроек", "Настройки из файла применены.")

    def refresh(self) -> None:
        session = self.session
        for action, title in (
            (ShortcutAction.MANUAL, "Изменить клавиши исправления слова или выделения"),
            (ShortcutAction.UNDO, "Изменить клавиши отмены исправления"),
            (ShortcutAction.PAUSE, "Изменить клавиши паузы и возобновления автокоррекции"),
        ):
            button = self._shortcut_buttons[action]
            description = session.preferences.shortcut(action).description
            button.setText(description)
            button.setToolTip(title)
            button.setAccessibleName(title)
            button.setAccessibleDescription(description)
        with QSignalBlocker(self.automatic):
            self.automatic.setChecked(session.preferences.automatic)
        modifier_keys = session.preferences.shortcut(ShortcutAction.PAUSE).modifier_keys
        if self._pause_modifier_keys != modifier_keys:
            self._pause_chord.reset()
            self._pause_modifier_keys = modifier_keys
        with QSignalBlocker(self.autostart):
            self.autostart.setChecked(session.autostart_enabled)
        error = session.autostart_error or session.settings_error or session.connection_error
        self.error.setText(error)
        self.error.setVisible(bool(error))
        self.tray_hint.setVisible(QSystemTrayIcon.isSystemTrayAvailable())

    def eventFilter(self, watched, event) -> bool:
        event_type = event.type()
        if watched is self and event_type in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide):
            self._pause_chord.reset()
        if (self._pause_modifier_keys and event_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
                and isinstance(watched, QWidget) and watched.window() is self and not event.isAutoRepeat()):
            keyval = event.nativeVirtualKey()
            if event_type == QEvent.Type.KeyPress:
                self._pause_chord.press(keyval, qt_modifier_mask(event.modifiers()))
                if event.modifiers() & Qt.KeyboardModifier.GroupSwitchModifier:
                    self._pause_chord.cancel()
            elif self._pause_chord.release(keyval) == self._pause_modifier_keys:
                self.session.set_automatic_from_shortcut(not self.session.preferences.automatic, source="qt")
        return super().eventFilter(watched, event)

    def closeEvent(self, event) -> None:
        event.ignore()
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
        else:
            self.session.request_quit()


class Tray(QSystemTrayIcon):
    def __init__(self, session: DesktopSession):
        super().__init__(session)
        self._session = session
        self._window: SettingsWindow | None = None
        self._icon_state: tuple[str, bool] | None = None
        self._menu = QMenu()
        self._menu.addAction("Открыть настройки", self.open_settings)
        self._menu.addSeparator()
        self._automatic = QAction("Автокоррекция", self._menu, checkable=True)
        self._automatic.toggled.connect(session.set_automatic)
        self._menu.addAction(self._automatic)
        self._remember = self._menu.addAction("Запомнить отменённое слово", session.remember_exception)
        self._connection = self._menu.addAction("Подключить IBus", self._toggle_connection)
        self._menu.addSeparator()
        self._menu.addAction("Выход", session.request_quit)
        self.setContextMenu(self._menu)
        self.activated.connect(self._activated)
        session.changed.connect(self.refresh)
        self.refresh()
        self.show()

    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_settings()

    def _toggle_connection(self) -> None:
        self._session.toggle_connection()
        if self._session.connection_error:
            self.open_settings()

    def open_settings(self) -> None:
        if self._window is None:
            self._window = SettingsWindow(self._session)
        self._window.showNormal()
        self._window.raise_()
        self._window.activateWindow()
        self._window.refresh()

    def refresh(self) -> None:
        session = self._session
        mark = session.layout.upper() if session.active and session.layout else ""
        automatic = bool(mark) and session.preferences.automatic and session.app_mode == AppMode.AUTO
        if (mark, automatic) != self._icon_state:
            self._icon_state = (mark, automatic)
            self.setIcon(layout_icon(mark, automatic=automatic) if mark else QApplication.windowIcon())
        if session.settings_recovery_required:
            status = "настройки не загружены, автокоррекция выключена"
        elif mark:
            status = f"{mark} · {input_status(session).lower()}"
        elif session.active:
            status = "в KDE выбрана раскладка вне пары EN/RU"
        else:
            status = "метод ввода не подключён"
        self.setToolTip(f"{APP_NAME} — {status}")
        with QSignalBlocker(self._automatic):
            self._automatic.setChecked(session.preferences.automatic)
        self._remember.setEnabled(bool(session.remember_candidate))
        self._connection.setText("Отключить IBus" if session.active else "Подключить IBus")
        self._connection.setEnabled(not session.busy)


def input_status(session: DesktopSession) -> str:
    if session.app_mode == AppMode.OFF:
        return "Коррекция выключена для приложения"
    if session.app_mode == AppMode.MANUAL:
        return "Только ручное исправление"
    return "Автокоррекция включена" if session.preferences.automatic else "Автокоррекция на паузе"


def _activate_running(socket_path: str) -> bool:
    # При одновременном запуске первый процесс может ещё готовить окно.
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        client = QLocalSocket()
        client.connectToServer(socket_path)
        if client.waitForConnected(100):
            client.disconnectFromServer()
            return True
        time.sleep(0.05)
    return False


def _open_settings_on_connection(server: QLocalServer, tray: Tray) -> None:
    while server.hasPendingConnections():
        connection = server.nextPendingConnection()
        connection.disconnectFromServer()
        connection.deleteLater()
    tray.open_settings()


def run(dictionaries: Sequence[Path], *, tray_only: bool = False, autostart: bool = False) -> int:
    if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        raise RuntimeError("Для окна настроек нужен графический сеанс Linux.")
    app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(APP_SLUG)
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)

    runtime = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation))
    lock = QLockFile(str(runtime / f"{ENGINE_NAME}.lock"))
    socket_path = str(runtime / f"{ENGINE_NAME}-gui.sock")
    lock.setStaleLockTime(0)
    if not lock.tryLock():
        if lock.error() == QLockFile.LockError.LockFailedError:
            if tray_only or autostart or _activate_running(socket_path):
                return 0
            if not lock.tryLock():
                raise RuntimeError("Откройте запущенное приложение через значок в трее.")
        else:
            raise RuntimeError("Не удалось создать файл блокировки в каталоге сеанса.")

    session = DesktopSession(settings_path(), dictionaries, app)
    tray = Tray(session)
    server = QLocalServer(app)
    try:
        QLocalServer.removeServer(socket_path)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(socket_path):
            raise RuntimeError(f"Не удалось настроить открытие окна из панели KDE. {server.errorString()}")
        server.newConnection.connect(lambda: _open_settings_on_connection(server, tray))
        QTimer.singleShot(0, session.connect_on_startup)
        if autostart:
            def show_without_tray() -> None:
                if not QSystemTrayIcon.isSystemTrayAvailable():
                    tray.open_settings()

            QTimer.singleShot(3000, show_without_tray)
        elif not tray_only or not QSystemTrayIcon.isSystemTrayAvailable():
            tray.open_settings()
        return app.exec()
    finally:
        server.close()
        tray.hide()
        session.close()
        lock.unlock()
