"""Выбор и запись горячих клавиш в настройках Qt."""

from dataclasses import replace

from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtGui import QKeyEvent, QKeySequence
from PyQt6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QLabel, QPushButton, QVBoxLayout, QWidget

from .core import PHYSICAL_KEYS
from .desktop_session import DesktopSession
from .settings_layout import form_layout
from .shortcut import (
    DEFAULT_SHORTCUT, DEFAULT_UNDO_SHORTCUT, ManualShortcut, Modifier, ModifierChord, ShortcutAction, ShortcutKind,
    pause_shortcut, tap_keysym,
)

_QT_MODIFIERS = (
    (Modifier.CTRL, Qt.KeyboardModifier.ControlModifier),
    (Modifier.ALT, Qt.KeyboardModifier.AltModifier),
    (Modifier.SHIFT, Qt.KeyboardModifier.ShiftModifier),
    (Modifier.META, Qt.KeyboardModifier.MetaModifier),
)
_COMMAND_MODIFIERS = Modifier.CTRL | Modifier.ALT | Modifier.META
_MODIFIER_KEYS = frozenset((
    Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Shift, Qt.Key.Key_Meta, Qt.Key.Key_AltGr,
    Qt.Key.Key_Super_L, Qt.Key.Key_Super_R, Qt.Key.Key_Hyper_L, Qt.Key.Key_Hyper_R,
    Qt.Key.Key_CapsLock, Qt.Key.Key_NumLock, Qt.Key.Key_ScrollLock,
))
_TAP_LABELS = {
    0xffe1: ("Shift", Modifier.SHIFT),
    0xffe3: ("Ctrl", Modifier.CTRL),
    0xffe9: ("Alt", Modifier.ALT),
    0xffeb: ("Meta", Modifier.META),
}
_ACTION_TITLES = {
    ShortcutAction.MANUAL: "Исправить слово или выделение",
    ShortcutAction.UNDO: "Отменить исправление",
    ShortcutAction.PAUSE: "Пауза и возобновление автокоррекции",
}


def qt_modifier_mask(modifiers: Qt.KeyboardModifier) -> int:
    return sum(flag for flag, qt_flag in _QT_MODIFIERS if modifiers & qt_flag)


class ShortcutRecorder(QPushButton):
    recorded = pyqtSignal()
    invalid = pyqtSignal(str)

    def __init__(self, shortcut: ManualShortcut):
        super().__init__()
        self._recording = False
        self._modifier_chord = ModifierChord()
        self.setAccessibleName("Записать горячую клавишу")
        self.set_binding(shortcut.kind, shortcut)
        self.clicked.connect(self._start_recording)

    def set_binding(self, kind: ShortcutKind, shortcut: ManualShortcut | None) -> None:
        self.kind = kind
        self.shortcut = shortcut
        self._recording = False
        self._modifier_chord.reset()
        label = shortcut.description if shortcut else "Назначить клавиши…"
        self.setText(label)
        self.setAccessibleDescription(label)

    def _start_recording(self) -> None:
        self._recording = True
        self.setText("Нажмите одну клавишу…" if self.kind == ShortcutKind.DOUBLE_PRESS
                     else "Нажмите нужные клавиши…")
        self.setAccessibleDescription("Ожидание нажатия клавиш")

    def event(self, event: QEvent) -> bool:
        if self._recording:
            if event.type() == QEvent.Type.ShortcutOverride:
                event.accept()
                return True
            if event.type() == QEvent.Type.KeyPress and self._record_key(event):
                return True
            if event.type() == QEvent.Type.KeyRelease and self.kind == ShortcutKind.COMBINATION:
                if keys := self._modifier_chord.release(event.nativeVirtualKey()):
                    self._finish_recording(ManualShortcut.from_modifiers(keys))
                    return True
        return super().event(event)

    def _record_key(self, event: QKeyEvent) -> bool:
        key = event.key()
        modifiers = qt_modifier_mask(event.modifiers())
        if event.isAutoRepeat():
            return True
        if key == Qt.Key.Key_Escape and not modifiers:
            self.set_binding(self.kind, self.shortcut)
            return True
        if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and not modifiers & _COMMAND_MODIFIERS:
            return False
        # Qt передаёт код XKB, IBus использует код evdev.
        keycode = max(0, event.nativeScanCode() - 8)
        keyval = event.nativeVirtualKey()
        if self.kind == ShortcutKind.DOUBLE_PRESS:
            label, own_modifier = _TAP_LABELS.get(tap_keysym(keyval), (
                QKeySequence(key).toString(QKeySequence.SequenceFormat.PortableText), 0,
            ))
            modifiers &= ~int(own_modifier)
        else:
            self._modifier_chord.press(keyval, modifiers)
            if event.modifiers() & Qt.KeyboardModifier.GroupSwitchModifier:
                self._modifier_chord.cancel()
            if key in _MODIFIER_KEYS:
                return True
            base = PHYSICAL_KEYS.get(keycode, ("", ""))[0]
            translated = ord(base.upper()) if base.isalpha() and key < Qt.Key.Key_Escape else key
            label = QKeySequence(translated | event.modifiers().value).toString(QKeySequence.SequenceFormat.PortableText)
        if not keyval or event.modifiers() & Qt.KeyboardModifier.GroupSwitchModifier:
            self.invalid.emit("Это назначение недоступно. Нажмите другие клавиши.")
            return True
        try:
            shortcut = ManualShortcut(label, keycode, keyval, modifiers, self.kind)
        except ValueError as error:
            self.invalid.emit(str(error))
            return True
        self._finish_recording(shortcut)
        return True

    def _finish_recording(self, shortcut: ManualShortcut) -> None:
        self.set_binding(self.kind, shortcut)
        self.recorded.emit()

    def focusOutEvent(self, event) -> None:
        if self._recording:
            self.set_binding(self.kind, self.shortcut)
        super().focusOutEvent(event)


class ShortcutEditor(QDialog):
    def __init__(self, session: DesktopSession, parent: QWidget, action: ShortcutAction):
        super().__init__(parent)
        self._session = session
        self._action = action
        self._use_default = action == ShortcutAction.PAUSE and session.preferences.pause_shortcut is None
        current = session.preferences.shortcut(action)
        self._bindings = {current.kind: current}
        self.setWindowTitle(_ACTION_TITLES[action])
        layout = form_layout(self, 460, 268, margins=(24, 22, 24, 22))
        layout.setSpacing(16)

        type_field = QVBoxLayout()
        type_field.setSpacing(6)
        type_label = QLabel("Тип нажатия")
        type_label.setObjectName("strong")
        self._type = QComboBox()
        self._type.setMinimumHeight(28)
        self._type.addItem("Комбинация", ShortcutKind.COMBINATION)
        self._type.addItem("Двойное нажатие", ShortcutKind.DOUBLE_PRESS)
        self._type.setCurrentIndex(self._type.findData(current.kind))
        type_label.setBuddy(self._type)
        type_field.addWidget(type_label)
        type_field.addWidget(self._type)
        layout.addLayout(type_field)

        key_field = QVBoxLayout()
        key_field.setSpacing(6)
        key_label = QLabel("Горячая клавиша")
        key_label.setObjectName("strong")
        self._recorder = ShortcutRecorder(current)
        self._recorder.setMinimumWidth(144)
        key_label.setBuddy(self._recorder)
        key_field.addWidget(key_label)
        key_field.addWidget(self._recorder, 0, Qt.AlignmentFlag.AlignLeft)

        self._hint = QLabel()
        self._hint.setObjectName("muted")
        self._hint.setWordWrap(True)
        key_field.addWidget(self._hint)

        self._error = QLabel()
        self._error.setObjectName("error")
        self._error.setTextFormat(Qt.TextFormat.PlainText)
        self._error.setWordWrap(True)
        self._error.hide()
        key_field.addWidget(self._error)
        layout.addLayout(key_field)
        self._recorder.invalid.connect(self._show_error)

        buttons = QDialogButtonBox()
        reset = buttons.addButton("Сбросить", QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(self._reset)
        self._save_button = buttons.addButton("Сохранить", QDialogButtonBox.ButtonRole.AcceptRole)
        self._save_button.clicked.connect(self._save)
        buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(self.reject)
        buttons.layout().setSpacing(8)
        layout.addWidget(buttons)
        self._recorder.recorded.connect(self._recorded)
        self._type.currentIndexChanged.connect(self._change_kind)
        self._change_kind()
        self._type.setFocus()

    def _change_kind(self) -> None:
        kind = ShortcutKind(self._type.currentData())
        self._recorder.set_binding(kind, self._bindings.get(kind))
        self._error.hide()
        self._save_button.setEnabled(self._recorder.shortcut is not None)
        if kind == ShortcutKind.DOUBLE_PRESS:
            hint = "Запишите одну клавишу. Для команды быстро нажмите её дважды в поле ввода IBus."
        else:
            hint = "Для комбинации из модификаторов удерживайте их вместе, затем отпустите."
            if self._action == ShortcutAction.PAUSE:
                hint += " Такая пауза работает в главном окне и в полях IBus."
        self._hint.setText(hint)

    def _recorded(self) -> None:
        shortcut = self._recorder.shortcut
        self._bindings[shortcut.kind] = shortcut
        self._use_default = False
        self._error.hide()
        self._save_button.setEnabled(True)
        self._save_button.setFocus()

    def _reset(self) -> None:
        default = {
            ShortcutAction.MANUAL: DEFAULT_SHORTCUT,
            ShortcutAction.UNDO: DEFAULT_UNDO_SHORTCUT,
            ShortcutAction.PAUSE: pause_shortcut(self._session.preferences.manual_shortcut),
        }[self._action]
        self._bindings = {default.kind: default}
        self._use_default = self._action == ShortcutAction.PAUSE
        self._type.setCurrentIndex(self._type.findData(default.kind))
        self._change_kind()

    def _save(self) -> None:
        shortcut = self._recorder.shortcut
        if shortcut is None:
            return
        current = self._session.preferences
        for action in ShortcutAction:
            if action != self._action and shortcut.same_keys(current.shortcut(action)):
                self._show_error(f"Эти клавиши уже назначены команде «{_ACTION_TITLES[action]}».")
                return
        try:
            preferences = replace(current, **{self._action.value: None if self._use_default else shortcut})
        except ValueError as error:
            self._show_error(str(error))
            return
        if self._session.update_preferences(preferences):
            self.accept()
        else:
            self._show_error(self._session.settings_error)

    def _show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.show()
