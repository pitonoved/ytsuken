"""Страницы исправлений, словарей и звуков в настройках."""

from dataclasses import replace
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QCheckBox, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from .desktop_session import DesktopSession
from .kartaslov import KARTASLOV_LICENSE, KARTASLOV_LICENSE_NAME, KARTASLOV_SOURCE
from .settings_layout import settings_page
from .text_dictionaries import TEXT_DICTIONARIES
from .text_rules import read_rules


def _file_size(size: int) -> str:
    if size >= 1_000_000:
        value = f"{size / 1_000_000:.2f} МБ"
    elif size >= 100_000:
        value = f"{size / 1_000:.0f} КБ"
    else:
        value = f"{size / 1_000:.1f} КБ"
    return value.replace(".", ",")


def _section(layout: QVBoxLayout, title: str) -> QVBoxLayout:
    section = QVBoxLayout()
    section.setSpacing(8)
    heading = QLabel(title)
    font = heading.font()
    font.setBold(True)
    heading.setFont(font)
    section.addWidget(heading)
    layout.addLayout(section)
    return section


class TextOptions(QWidget):
    def __init__(self, session: DesktopSession, parent: QWidget):
        super().__init__(parent)
        self._session = session
        self._rules = session.preferences.text_rules
        self._checks: dict[str, QCheckBox] = {}
        sections, footer = settings_page(self, "Исправления и словари")
        sections.setSpacing(18)

        correction_layout = _section(sections, "Исправления при наборе")
        self._add_check(correction_layout, "fix_typos", "Частые опечатки на русском и английском")
        self._add_check(correction_layout, "fix_case", "Случайные заглавные в начале слова")
        self._add_check(correction_layout, "add_yo", "Расстановка буквы «ё»")

        dictionaries_layout = _section(sections, "Словари")
        rows = QGridLayout()
        rows.setVerticalSpacing(8)
        rows.setHorizontalSpacing(14)
        rows.setColumnStretch(0, 1)
        self._dictionary_rows: dict[str, tuple[QLabel, QPushButton]] = {}
        self._license_note = QLabel(
            f'<a href="{KARTASLOV_SOURCE}">Словарь «Карта слов»</a> '
            '— только для некоммерческого использования.<br>'
            f'<a href="{KARTASLOV_LICENSE}">Лицензия {KARTASLOV_LICENSE_NAME}</a>'
        )
        self._license_note.setObjectName("muted")
        self._license_note.setWordWrap(True)
        self._license_note.setOpenExternalLinks(True)
        self._license_note.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse |
                                                   Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        row = 0
        for key, dictionary in TEXT_DICTIONARIES.items():
            title = QLabel(dictionary.title)
            title.setWordWrap(True)
            size = QLabel()
            size.setAlignment(Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter)
            action = QPushButton("Скачивается…")
            action.setMinimumWidth(action.sizeHint().width())
            action.clicked.connect(lambda _, name=key: self._change_dictionary(name))
            rows.addWidget(title, row, 0)
            rows.addWidget(size, row, 1)
            rows.addWidget(action, row, 2)
            self._dictionary_rows[key] = (size, action)
            row += 1
            if key == "kartaslov":
                rows.addWidget(self._license_note, row, 0, 1, 3)
                row += 1
        dictionaries_layout.addLayout(rows)
        self._dictionary_error = QLabel()
        self._dictionary_error.setObjectName("error")
        self._dictionary_error.setWordWrap(True)
        self._dictionary_error.setTextFormat(Qt.TextFormat.PlainText)
        dictionaries_layout.addWidget(self._dictionary_error)
        session.dictionary_changed.connect(self._refresh_dictionaries)
        self._refresh_dictionaries()

        custom = _section(sections, "Свои исправления")
        instructions = QLabel('Загрузите файл JSON со своими заменами. '
                              '<a href="example">Посмотреть пример файла</a>')
        instructions.setWordWrap(True)
        instructions.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse |
                                             Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        instructions.linkActivated.connect(self._show_rules_example)
        custom.addWidget(instructions)
        self._rule_status = QLabel()
        self._rule_status.setWordWrap(True)
        custom.addWidget(self._rule_status)
        rules_row = QHBoxLayout()
        rules_row.setSpacing(8)
        rules_row.addStretch()
        load = QPushButton("Загрузить из файла…")
        load.clicked.connect(self._import_rules)
        rules_row.addWidget(load)
        self._reset_rules = QPushButton("Удалить набор")
        self._reset_rules.clicked.connect(self._reset_import)
        rules_row.addWidget(self._reset_rules)
        custom.addLayout(rules_row)
        sections.addStretch(1)

        self._error = QLabel()
        self._error.setObjectName("error")
        self._error.setTextFormat(Qt.TextFormat.PlainText)
        self._error.setWordWrap(True)
        self._error.hide()
        footer.addWidget(self._error)
        footer.addStretch(1)

        buttons = QDialogButtonBox()
        self._save_button = buttons.addButton("Сохранить", QDialogButtonBox.ButtonRole.AcceptRole)
        self._save_button.clicked.connect(self._save)
        self._cancel_button = buttons.addButton("Отменить изменения", QDialogButtonBox.ButtonRole.RejectRole)
        self._cancel_button.clicked.connect(self.reload)
        footer.addWidget(buttons)
        for check in self._checks.values():
            check.toggled.connect(self._refresh_rules)
        self._refresh_rules()

    def _add_check(self, layout: QVBoxLayout, name: str, label: str) -> None:
        check = QCheckBox(label)
        check.setChecked(getattr(self._session.preferences, name))
        self._checks[name] = check
        layout.addWidget(check)

    def _refresh_rules(self) -> None:
        preferences = self._session.preferences
        messages = []
        if self._rules is not None:
            count = len(self._rules.typos) + len(self._rules.yo)
            messages.append(f"Исправлений в наборе — {count}. Новый файл заменит этот набор.")
        if self._rules != preferences.text_rules:
            messages.append("Чтобы применить изменения, нажмите «Сохранить».")
        self._rule_status.setText("\n".join(messages))
        self._rule_status.setVisible(bool(messages))
        self._reset_rules.setVisible(self._rules is not None)
        changed = self._rules != preferences.text_rules or any(
            check.isChecked() != getattr(preferences, name) for name, check in self._checks.items()
        )
        self._save_button.setEnabled(changed)
        self._cancel_button.setEnabled(changed or not self._error.isHidden())

    def reload(self) -> None:
        preferences = self._session.preferences
        self._rules = preferences.text_rules
        for name, check in self._checks.items():
            with QSignalBlocker(check):
                check.setChecked(getattr(preferences, name))
        self._error.hide()
        self._refresh_rules()

    def _refresh_dictionaries(self) -> None:
        for key, (size, action) in self._dictionary_rows.items():
            dictionary = TEXT_DICTIONARIES[key]
            status, local = self._session.dictionary_status(key)
            downloading = key in self._session.dictionary_downloads
            remote = _file_size(dictionary.download_bytes)
            description, button = {
                "missing": (f"{remote} к загрузке", "Скачать"),
                "installed": (f"{_file_size(local or 0)} на диске", "Удалить"),
                "invalid": ("Файл повреждён или недоступен", "Заменить"),
                "legacy": ("Установлена старая версия", "Обновить"),
            }[status]
            size.setText(description)
            size.setToolTip(f"Размер загрузки — {remote}")
            action.setText("Скачивается…" if downloading else button)
            action.setAccessibleName(f"{action.text()} • {dictionary.title}")
            action.setEnabled(not downloading)

        errors = self._session.dictionary_errors
        self._dictionary_error.setText("\n".join(f"{TEXT_DICTIONARIES[key].title}. {error}"
                                                 for key, error in errors.items()))
        self._dictionary_error.setVisible(bool(errors))

    def _change_dictionary(self, key: str) -> None:
        if self._session.dictionary_status(key)[0] == "installed":
            self._session.remove_text_dictionary(key)
        else:
            self._session.download_text_dictionary(key)

    def _show_rules_example(self, _link: str) -> None:
        example = QMessageBox(self)
        example.setWindowTitle("Пример файла исправлений")
        example.setText("Сохраните пример как файл .json. Слева укажите исходное написание, справа — исправление.")
        example.setInformativeText('{\n  "typos": {"првиет": "привет"},\n  "yo": {"подъем": "подъём"}\n}')
        example.setTextFormat(Qt.TextFormat.PlainText)
        example.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                        Qt.TextInteractionFlag.TextSelectableByKeyboard)
        example.addButton("Закрыть", QMessageBox.ButtonRole.RejectRole)
        example.exec()

    def _import_rules(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Загрузить свои исправления", "", "Файлы JSON (*.json)")
        if not path:
            return
        try:
            rules = read_rules(Path(path))
        except (OSError, ValueError) as error:
            self._show_error(str(error))
            return
        self._rules = rules
        self._error.hide()
        self._refresh_rules()

    def _reset_import(self) -> None:
        self._rules = None
        self._error.hide()
        self._refresh_rules()

    def _save(self) -> None:
        changes = {name: check.isChecked() for name, check in self._checks.items()}
        preferences = replace(self._session.preferences, text_rules=self._rules, **changes)
        if self._session.update_preferences(preferences):
            self.reload()
        else:
            self._show_error(self._session.settings_error)

    def _show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.show()
        self._refresh_rules()


class SoundOptions(QWidget):
    def __init__(self, session: DesktopSession, parent: QWidget):
        super().__init__(parent)
        self._session = session
        layout, footer = settings_page(self, "Звуки")
        self._layout_sound = QCheckBox("При смене раскладки")
        self._text_sound = QCheckBox("При исправлении опечаток, регистра и «ё»")
        layout.addWidget(self._layout_sound)
        layout.addWidget(self._text_sound)
        layout.addStretch(1)

        buttons = QDialogButtonBox()
        self._save_button = buttons.addButton("Сохранить", QDialogButtonBox.ButtonRole.AcceptRole)
        self._save_button.clicked.connect(self._save)
        self._cancel_button = buttons.addButton("Отменить изменения", QDialogButtonBox.ButtonRole.RejectRole)
        self._cancel_button.clicked.connect(self.reload)
        footer.addStretch(1)
        footer.addWidget(buttons)
        self._layout_sound.toggled.connect(self._refresh_actions)
        self._text_sound.toggled.connect(self._refresh_actions)
        self.reload()

    def reload(self) -> None:
        preferences = self._session.preferences
        with QSignalBlocker(self._layout_sound), QSignalBlocker(self._text_sound):
            self._layout_sound.setChecked(preferences.sound_layout)
            self._text_sound.setChecked(preferences.sound_text)
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        preferences = self._session.preferences
        changed = (self._layout_sound.isChecked(), self._text_sound.isChecked()) != (
            preferences.sound_layout, preferences.sound_text,
        )
        self._save_button.setEnabled(changed)
        self._cancel_button.setEnabled(changed)

    def _save(self) -> None:
        preferences = replace(self._session.preferences, sound_layout=self._layout_sound.isChecked(),
                              sound_text=self._text_sound.isChecked())
        if self._session.update_preferences(preferences):
            self.reload()
