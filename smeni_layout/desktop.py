"""Окно настроек и значок приложения в системном трее."""

import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from PyQt6.QtCore import QEvent, QLockFile, QPointF, QRectF, QSignalBlocker, QSize, QStandardPaths, Qt
from PyQt6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel, QMenu,
    QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from . import APP_NAME, ENGINE_NAME
from .desktop_session import DesktopSession
from .settings import settings_path


@dataclass(frozen=True)
class Theme:
    background: str
    card: str
    text: str
    muted: str
    border: str
    control: str
    accent: str
    hover: str
    focus: str
    track: str
    error: str


LIGHT = Theme("#f1f5f8", "#ffffff", "#162633", "#4e6171", "#d8e1e9", "#f3f6f9",
              "#006b65", "#005750", "#00786e", "#647787", "#a32939")
DARK = Theme("#141e27", "#1c2a35", "#f4f8fa", "#afc0ce", "#3a4b59", "#273743",
             "#08786d", "#08675e", "#66dbcb", "#596b7a", "#ffadb4")


def icon(mark: str = "", *, background: str = "#006b65") -> QIcon:
    result = QIcon()
    for size in (32, 64, 128):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 32, size / 32)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(QRectF(1, 1, 30, 30), 8, 8)
        if mark:
            font = QFont(QApplication.font())
            font.setBold(True)
            font.setPixelSize(13)
            painter.setFont(font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(QRectF(1, 1, 30, 29), Qt.AlignmentFlag.AlignCenter, mark)
        else:
            pen = QPen(QColor("#ffffff"), 2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            for start, end in (
                ((8, 12), (23, 12)), ((19, 8), (23, 12)), ((19, 16), (23, 12)),
                ((24, 21), (9, 21)), ((13, 17), (9, 21)), ((13, 25), (9, 21)),
            ):
                painter.drawLine(QPointF(*start), QPointF(*end))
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
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(17, 15, 17, 15)
    layout.setSpacing(11)
    return widget, layout


class Switch(QCheckBox):
    def __init__(self):
        super().__init__()
        self.theme = LIGHT
        self.setAccessibleName("Автоматическая смена раскладки")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFixedSize(52, 44)

    def hitButton(self, position) -> bool:
        return self.rect().contains(position)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(5, 10, 42, 24)
        if self.hasFocus():
            painter.setPen(QPen(QColor(self.theme.focus), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(track.adjusted(-3, -3, 3, 3), 15, 15)
        color = self.theme.accent if self.isChecked() else self.theme.track
        if self.underMouse():
            color = self.theme.hover if self.isChecked() else QColor(color).darker(115)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(track, 12, 12)
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QRectF(26 if self.isChecked() else 9, 14, 16, 16))


class SettingsWindow(QWidget):
    def __init__(self, session: DesktopSession):
        super().__init__()
        self.session = session
        self.setObjectName("settings")
        self.setWindowTitle(f"Настройки — {APP_NAME}")
        self.setWindowIcon(icon())
        self.resize(620, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 27, 28, 22)
        layout.setSpacing(18)

        header = QHBoxLayout()
        header.setSpacing(14)
        logo = QLabel()
        logo.setPixmap(icon().pixmap(QSize(50, 50), self.devicePixelRatioF()))
        header.addWidget(logo)
        intro = QVBoxLayout()
        intro.setSpacing(1)
        intro.addWidget(text(APP_NAME, "title"))
        intro.addWidget(text("Английская и русская раскладки", "muted"))
        header.addLayout(intro, 1)
        layout.addLayout(header)

        status, status_layout = card()
        status_row = QHBoxLayout()
        status_row.setSpacing(13)
        self.status_icon = QLabel()
        status_row.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignTop)
        status_copy = QVBoxLayout()
        status_copy.setSpacing(4)
        self.status_title = text(role="strong")
        self.status_detail = text(role="muted")
        status_copy.addWidget(self.status_title)
        status_copy.addWidget(self.status_detail)
        status_row.addLayout(status_copy, 1)
        self.connection = QPushButton()
        self.connection.setObjectName("primary")
        self.connection.setCursor(Qt.CursorShape.PointingHandCursor)
        self.connection.clicked.connect(session.toggle_connection)
        status_row.addWidget(self.connection, 0, Qt.AlignmentFlag.AlignVCenter)
        status_layout.addLayout(status_row)
        layout.addWidget(status)

        self.automatic = Switch()
        self.automatic.toggled.connect(lambda value: session.update_preferences(replace(session.preferences, automatic=value)))

        section = QVBoxLayout()
        section.setSpacing(8)
        section.addWidget(text("Параметры ввода", "section"))
        input_card, input_layout = card()
        input_layout.addLayout(self._row("Автоматическая смена раскладки", self.automatic,
                                        "Исправляет слово во время набора и меняет раскладку."))
        self._divider(input_layout)
        keys = QHBoxLayout()
        keys.setSpacing(4)
        for key in ("Ctrl", "Shift", "Пробел"):
            keys.addWidget(text(key, "key"))
        input_layout.addLayout(self._row("Ручное переключение", keys))
        self._divider(input_layout)
        undo_keys = QHBoxLayout()
        undo_keys.setSpacing(4)
        undo_keys.addWidget(text("Shift", "key"))
        undo_keys.addWidget(text("дважды", "muted"))
        input_layout.addLayout(self._row("Отмена автопереключения", undo_keys))
        section.addWidget(input_card)
        self.error = text(role="error")
        section.addWidget(self.error)
        layout.addLayout(section)
        layout.addStretch()

        footer = QHBoxLayout()
        self.tray_hint = text("При закрытии окно сворачивается в трей", "muted")
        footer.addWidget(self.tray_hint, 1)
        close = QPushButton("Закрыть")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.close)
        footer.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(footer)

        session.changed.connect(self.refresh)
        self._apply_theme()
        self.refresh()

    @staticmethod
    def _row(title: str, control: QWidget | QHBoxLayout, description: str = "") -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)
        labels = QVBoxLayout()
        labels.setSpacing(4)
        labels.addWidget(text(title, "strong"))
        if description:
            labels.addWidget(text(description, "muted"))
        row.addLayout(labels, 1)
        if isinstance(control, QWidget):
            row.addWidget(control)
        else:
            row.addLayout(control)
        return row

    @staticmethod
    def _divider(layout: QVBoxLayout) -> None:
        separator = QFrame()
        separator.setObjectName("separator")
        separator.setFixedHeight(1)
        layout.addWidget(separator)

    def _apply_theme(self) -> None:
        theme = DARK if QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128 else LIGHT
        self.automatic.theme = theme
        self.automatic.update()
        self.setStyleSheet(f"""
            QWidget#settings {{ background: {theme.background}; }}
            QLabel {{ color: {theme.text}; background: transparent; }}
            QLabel#title {{ font-size: 25pt; font-weight: 700; }}
            QLabel#section {{ font-size: 12pt; font-weight: 700; }}
            QLabel#strong {{ font-weight: 600; }}
            QLabel#muted {{ color: {theme.muted}; }}
            QLabel#error {{ color: {theme.error}; }}
            QLabel#key {{ background: {theme.control}; border: 1px solid {theme.border};
                         border-radius: 5px; padding: 3px 6px; }}
            QFrame#card {{ background: {theme.card}; border: 1px solid {theme.border}; border-radius: 12px; }}
            QFrame#separator {{ background: {theme.border}; }}
            QPushButton {{ background: {theme.control}; color: {theme.text};
                border: 1px solid {theme.border}; border-radius: 7px; padding: 7px 12px; min-height: 24px; }}
            QPushButton:hover {{ border-color: {theme.focus}; }}
            QPushButton:focus {{ border: 2px solid {theme.focus}; padding-left: 11px; }}
            QPushButton#primary {{ background: {theme.accent}; color: white; font-weight: 600; }}
            QPushButton#primary:hover {{ background: {theme.hover}; }}
            QPushButton#primary:disabled {{ background: {theme.control}; color: {theme.muted}; }}
        """)

    def refresh(self) -> None:
        session = self.session
        if session.busy:
            title, detail = "Переключение метода ввода…", "Ожидаем ответ IBus."
        elif session.active:
            title = "Автокоррекция включена" if session.preferences.automatic else "Автокоррекция на паузе"
            if session.layout is None:
                detail = "В KDE выбрана раскладка вне пары EN/RU."
            else:
                language = "русская" if session.layout == "ru" else "английская"
                detail = f"Текущая раскладка — {language}"
        else:
            title, detail = "Метод ввода не подключён", "Подключите IBus для работы автокоррекции."
        self.status_title.setText(title)
        self.status_detail.setText(session.connection_error or detail)
        mark = session.layout.upper() if session.active and session.layout else ""
        color = "#006b65" if mark and session.preferences.automatic else "#526675"
        self.status_icon.setPixmap(icon(mark, background=color).pixmap(QSize(32, 32), self.devicePixelRatioF()))
        self.connection.setText("Отключить" if session.active else "Подключить")
        self.connection.setEnabled(not session.busy)
        with QSignalBlocker(self.automatic):
            self.automatic.setChecked(session.preferences.automatic)
        self.error.setText(session.settings_error)
        self.error.setVisible(bool(session.settings_error))
        self.tray_hint.setVisible(QSystemTrayIcon.isSystemTrayAvailable())

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ApplicationPaletteChange:
            self._apply_theme()

    def closeEvent(self, event) -> None:
        event.ignore()
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
        else:
            self.session.request_quit()


class Tray(QSystemTrayIcon):
    def __init__(self, session: DesktopSession, window: SettingsWindow):
        super().__init__(window)
        self._session = session
        self._window = window
        self._menu = QMenu(window)
        self._menu.addAction("Открыть настройки", self.open_settings)
        self._menu.addSeparator()
        self._automatic = QAction("Автоматическая смена раскладки", self._menu, checkable=True)
        self._automatic.toggled.connect(lambda value: session.update_preferences(replace(session.preferences, automatic=value)))
        self._menu.addAction(self._automatic)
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
        self._window.showNormal()
        self._window.raise_()
        self._window.activateWindow()
        self._window.refresh()

    def refresh(self) -> None:
        session = self._session
        mark = session.layout.upper() if session.active and session.layout else ""
        color = "#006b65" if mark and session.preferences.automatic else "#526675"
        self.setIcon(icon(mark, background=color))
        if mark:
            status = "автокоррекция включена" if session.preferences.automatic else "автокоррекция на паузе"
            status = f"{mark} · {status}"
        elif session.active:
            status = "в KDE выбрана раскладка вне пары EN/RU"
        else:
            status = "метод ввода не подключён"
        self.setToolTip(f"{APP_NAME} — {status}")
        with QSignalBlocker(self._automatic):
            self._automatic.setChecked(session.preferences.automatic)
        self._connection.setText("Отключить IBus" if session.active else "Подключить IBus")
        self._connection.setEnabled(not session.busy)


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


def run(dictionaries: Sequence[Path], *, tray_only: bool = False) -> int:
    if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        raise RuntimeError("Для окна настроек нужен графический сеанс Linux.")
    app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    app.setDesktopFileName(ENGINE_NAME)
    app.setWindowIcon(icon())
    app.setQuitOnLastWindowClosed(False)

    runtime = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation))
    lock = QLockFile(str(runtime / f"{ENGINE_NAME}.lock"))
    socket_path = str(runtime / f"{ENGINE_NAME}-gui.sock")
    lock.setStaleLockTime(0)
    if not lock.tryLock():
        if lock.error() == QLockFile.LockError.LockFailedError:
            if tray_only or _activate_running(socket_path):
                return 0
            if not lock.tryLock():
                raise RuntimeError("Откройте запущенное приложение через значок в трее.")
        else:
            raise RuntimeError("Не удалось создать файл блокировки в каталоге сеанса.")

    session = DesktopSession(settings_path(), dictionaries, app)
    window = SettingsWindow(session)
    tray = Tray(session, window)
    server = QLocalServer(app)
    try:
        QLocalServer.removeServer(socket_path)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(socket_path):
            raise RuntimeError(f"Не удалось настроить открытие окна из панели KDE. {server.errorString()}")
        server.newConnection.connect(lambda: _open_settings_on_connection(server, tray))
        if not tray_only or not QSystemTrayIcon.isSystemTrayAvailable():
            window.show()
        return app.exec()
    finally:
        server.close()
        tray.hide()
        session.close()
        lock.unlock()
