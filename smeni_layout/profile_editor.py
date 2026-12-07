"""Редактирование режимов коррекции для отдельных приложений."""

from dataclasses import dataclass, replace

from PyQt6.QtCore import QEvent, QFileInfo, QSignalBlocker, QSize, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QComboBox, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPushButton, QStyle, QWidget,
)

from .desktop_session import DesktopSession
from .settings import AppMode, app_id
from .settings_layout import settings_page

_MODE_NAMES = {
    AppMode.AUTO: "Авто",
    AppMode.MANUAL: "Только вручную",
    AppMode.OFF: "Выключено",
}
_ID_ROLE = Qt.ItemDataRole.UserRole


@dataclass(frozen=True)
class InstalledApplication:
    label: str
    icon: QIcon
    window_class: str


def _installed_apps() -> dict[str, InstalledApplication]:
    try:
        from gi.repository import Gio
    except ImportError:
        return {}
    apps: dict[str, InstalledApplication] = {}
    for application in Gio.AppInfo.get_all():
        identity = app_id(application.get_id() or "")
        if not identity or not application.should_show():
            continue
        source = application.get_icon()
        icon = QIcon()
        if isinstance(source, Gio.ThemedIcon):
            for name in source.get_names():
                icon = QIcon.fromTheme(name)
                if not icon.isNull():
                    break
        elif isinstance(source, Gio.FileIcon):
            path = source.get_file().get_path()
            if path and QFileInfo(path).isFile():
                icon = QIcon(path)
        window_class = getattr(application, "get_startup_wm_class", lambda: None)()
        label = application.get_display_name()
        apps[identity] = InstalledApplication(label, icon, app_id(window_class or ""))
    return apps


class ProfileEditor(QWidget):
    def __init__(self, session: DesktopSession, parent: QWidget):
        super().__init__(parent)
        self._session = session
        self._profiles = session.preferences.app_profiles.copy()
        self._apps: dict[str, InstalledApplication] = {}
        self._class_apps: dict[str, InstalledApplication | None] = {}
        self._apps_loaded = False
        self._fallback_icon = QIcon.fromTheme(
            "application-x-executable", self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon),
        )
        icon_size = QSize(20, 20)
        layout, footer = settings_page(self, "Профили приложений")

        hint = QLabel("Выберите установленное приложение или введите его идентификатор .desktop или класс окна.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self._status = QLabel()
        self._status.setObjectName("muted")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        session.changed.connect(self._refresh_status)
        self._refresh_status()

        add_row = QHBoxLayout()
        self._application = QComboBox()
        self._application.setAccessibleName("Приложение или класс окна")
        self._application.setEditable(True)
        self._application.setIconSize(icon_size)
        self._application.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._application.lineEdit().installEventFilter(self)
        self._application.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._application.setMinimumContentsLength(12)
        self._application.setCurrentIndex(-1)
        add_row.addWidget(self._application, 1)
        add = QPushButton("Добавить")
        add.clicked.connect(self._add)
        add_row.addWidget(add)
        layout.addLayout(add_row)

        self._list = QListWidget()
        self._list.setAccessibleName("Настроенные приложения")
        self._list.setIconSize(icon_size)
        self._list.setMinimumHeight(96)
        self._list.setSortingEnabled(True)
        self._list.currentItemChanged.connect(self._select)
        layout.addWidget(self._list, 1)

        edit_row = QHBoxLayout()
        form = QFormLayout()
        self._mode = QComboBox()
        for mode, name in _MODE_NAMES.items():
            self._mode.addItem(name, mode.value)
        self._mode.currentIndexChanged.connect(self._change_mode)
        form.addRow("Режим", self._mode)
        edit_row.addLayout(form, 1)
        self._remove = QPushButton("Удалить профиль")
        self._remove.clicked.connect(self._remove_current)
        edit_row.addWidget(self._remove)
        layout.addLayout(edit_row)

        detail = QLabel("Режим «Авто» следует общему переключателю автокоррекции.")
        detail.setWordWrap(True)
        layout.addWidget(detail)
        self._error = QLabel()
        self._error.setObjectName("error")
        self._error.setTextFormat(Qt.TextFormat.PlainText)
        self._error.setWordWrap(True)
        self._error.hide()
        layout.addWidget(self._error)
        buttons = QDialogButtonBox()
        self._save_button = buttons.addButton("Сохранить", QDialogButtonBox.ButtonRole.AcceptRole)
        self._save_button.clicked.connect(self._save)
        self._cancel_button = buttons.addButton("Отменить изменения", QDialogButtonBox.ButtonRole.RejectRole)
        self._cancel_button.clicked.connect(self.reload)
        footer.addStretch(1)
        footer.addWidget(buttons)
        self._application.editTextChanged.connect(self._refresh_actions)
        self.reload()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._apps_loaded:
            return
        self._apps_loaded = True
        self._apps = _installed_apps()
        for app in self._apps.values():
            if app.window_class:
                self._class_apps[app.window_class] = None if app.window_class in self._class_apps else app
        for identity, app in sorted(self._apps.items(), key=lambda entry: entry[1].label.casefold()):
            self._application.addItem(self._with_fallback(app.icon), app.label, identity)
        self.reload()

    def reload(self) -> None:
        selected = self._list.currentItem()
        identity = selected.data(_ID_ROLE) if selected else None
        self._profiles = self._session.preferences.app_profiles.copy()
        with QSignalBlocker(self._list):
            self._list.clear()
            for key in self._profiles:
                item = self._add_item(key)
                if key == identity:
                    self._list.setCurrentItem(item)
        self._application.setCurrentIndex(-1)
        self._application.clearEditText()
        self._select(self._list.currentItem())
        self._error.hide()
        self._refresh_actions()

    def _refresh_status(self) -> None:
        self._status.setText("Профили недоступны. Требуются данные активного окна от KWin."
                             if self._session.active else "Профили применяются в KDE Plasma после подключения метода ввода.")
        self._status.setVisible(not self._session.profiles_ready)

    def _refresh_actions(self) -> None:
        changed = bool(self._application.currentText().strip()) or self._profiles != self._session.preferences.app_profiles
        self._save_button.setEnabled(changed)
        self._cancel_button.setEnabled(changed or not self._error.isHidden())

    def eventFilter(self, watched, event) -> bool:
        if (watched is self._application.lineEdit() and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            popup = self._application.completer().popup()
            if popup is None or not popup.isVisible():
                self._add()
                return True
        return super().eventFilter(watched, event)

    def _profile_app(self, identity: str) -> InstalledApplication | None:
        return self._apps.get(identity) or self._class_apps.get(identity)

    def _label(self, identity: str) -> str:
        app = self._profile_app(identity)
        return f"{app.label if app else identity} — {_MODE_NAMES[self._profiles[identity]]}"

    def _with_fallback(self, icon: QIcon | None) -> QIcon:
        return icon if icon is not None and not icon.isNull() else self._fallback_icon

    def _add_item(self, identity: str) -> QListWidgetItem:
        app = self._profile_app(identity)
        icon = app.icon if app else None
        item = QListWidgetItem(self._with_fallback(icon), self._label(identity))
        item.setData(_ID_ROLE, identity)
        self._list.addItem(item)
        return item

    def _selected_identity(self) -> str:
        label = self._application.currentText().strip()
        index = self._application.currentIndex()
        if index >= 0 and self._application.itemText(index) == label:
            return self._application.itemData(index)
        identity = app_id(label)
        if identity in self._apps:
            return identity
        matches = [key for key, app in self._apps.items() if app.label == label]
        if len(matches) == 1:
            return matches[0]
        return identity if not matches else ""

    def _add(self) -> None:
        identity = self._selected_identity()
        if not identity:
            self._show_error("Выберите приложение или введите его идентификатор.")
            self._application.setFocus()
            return
        self._error.hide()
        if identity in self._profiles:
            item = next(self._list.item(index) for index in range(self._list.count())
                        if self._list.item(index).data(_ID_ROLE) == identity)
        else:
            self._profiles[identity] = AppMode.MANUAL
            item = self._add_item(identity)
        self._list.setCurrentItem(item)
        self._mode.setFocus()
        self._application.setCurrentIndex(-1)
        self._application.clearEditText()
        self._refresh_actions()

    def _select(self, item: QListWidgetItem | None, *_args) -> None:
        with QSignalBlocker(self._mode):
            index = self._mode.findData(self._profiles[item.data(_ID_ROLE)].value) if item else -1
            self._mode.setCurrentIndex(index)
        self._mode.setEnabled(item is not None)
        self._remove.setEnabled(item is not None)

    def _change_mode(self, index: int) -> None:
        item = self._list.currentItem()
        if item and index >= 0:
            identity = item.data(_ID_ROLE)
            self._profiles[identity] = AppMode(self._mode.itemData(index))
            item.setText(self._label(identity))
            self._refresh_actions()

    def _remove_current(self) -> None:
        item = self._list.currentItem()
        if item:
            del self._profiles[item.data(_ID_ROLE)]
            self._list.takeItem(self._list.row(item))
            self._refresh_actions()

    def _save(self) -> None:
        if self._application.currentText().strip():
            self._show_error("Добавьте выбранное приложение или очистите поле.")
            self._application.setFocus()
            return
        if self._session.update_preferences(replace(self._session.preferences, app_profiles=self._profiles.copy())):
            self._error.hide()
            self._refresh_actions()
        else:
            self._show_error(self._session.settings_error)

    def _show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.show()
        self._refresh_actions()
