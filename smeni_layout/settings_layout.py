"""Макет окон настроек с центрированной формой."""

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget


class _FormColumn(QWidget):
    def __init__(self, width: int, parent: QWidget):
        super().__init__(parent)
        self._width = width
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:
        return super().sizeHint().expandedTo(QSize(self._width, 0))


def form_layout(window: QWidget, width: int, height: int, *,
                margins: tuple[int, int, int, int] | None = None, grow_height: bool = False) -> QVBoxLayout:
    outer = QVBoxLayout(window)
    if margins is not None:
        outer.setContentsMargins(*margins)
    left, _, right, _ = outer.getContentsMargins()
    column = _FormColumn(width - left - right, window)
    layout = QVBoxLayout(column)
    layout.setContentsMargins(0, 0, 0, 0)
    centered = QHBoxLayout()
    centered.addStretch()
    centered.addWidget(column)
    centered.addStretch()
    if not grow_height:
        outer.addStretch()
    outer.addLayout(centered, int(grow_height))
    if not grow_height:
        outer.addStretch()
    window.resize(width, height)
    return layout


class _PageScrollArea(QScrollArea):
    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        width = self.widget().minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width()
        return QSize(width, hint.height())


def settings_page(page: QWidget, title: str) -> tuple[QVBoxLayout, QHBoxLayout]:
    outer = QHBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    column = _FormColumn(620, page)
    outer.addStretch()
    outer.addWidget(column)
    outer.addStretch()
    layout = QVBoxLayout(column)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(14)

    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    heading.setWordWrap(True)
    layout.addWidget(heading)

    content = QWidget()
    body = QVBoxLayout(content)
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(12)
    scroll = _PageScrollArea()
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(content)
    content.setAutoFillBackground(False)
    scroll.viewport().setAutoFillBackground(False)
    layout.addWidget(scroll, 1)

    footer = QHBoxLayout()
    footer.setSpacing(8)
    layout.addLayout(footer)
    return body, footer
