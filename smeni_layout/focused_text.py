"""Подтверждение контекста горячей клавиши через интерфейс доступности."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from time import monotonic

import gi
from gi.repository import GLib

_CONTEXT_MARGIN = 32
_MAX_SELECTION = 4096
_MAX_ACCESSIBLES = 300


@dataclass(frozen=True)
class SurroundingContext:
    text: str
    cursor: int
    anchor: int
    source_length: int
    source_cursor: int

    @classmethod
    def capture(cls, text: str, cursor: int, anchor: int) -> "SurroundingContext | None":
        start, end = sorted((cursor, anchor))
        if not 0 <= start <= end <= len(text) or end - start > _MAX_SELECTION:
            return None
        left, right = max(0, start - _CONTEXT_MARGIN), min(len(text), end + _CONTEXT_MARGIN)
        return cls(text[left:right], cursor - left, anchor - left, len(text), cursor)

    def matches(self, caret: int, selection: tuple[int, int], length: int, read: Callable[[int, int], str]) -> bool:
        start = caret - self.cursor
        stop = start + len(self.text)
        expected_selection = tuple(sorted((caret, start + self.anchor)))
        return (0 <= start <= stop <= length and selection == expected_selection
                and (length != self.source_length or caret == self.source_cursor)
                and read(start, stop) == self.text)


def _verify(pid: int, expected: SurroundingContext, deadline: float) -> bool:
    try:
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except (ImportError, ValueError):
        return False

    Atspi.set_timeout(150, 200)
    if Atspi.init() not in (0, 1):
        return False
    desktop = Atspi.get_desktop(0)
    if desktop is None:
        return False

    def children(node):
        for index in range(min(node.get_child_count(), _MAX_ACCESSIBLES)):
            if monotonic() >= deadline:
                return
            child = node.get_child_at_index(index)
            if child is not None:
                yield child

    app = next((child for child in children(desktop) if child.get_process_id() == pid), None)
    if app is None:
        return False
    queue = [app]
    for _ in range(_MAX_ACCESSIBLES):
        if not queue or monotonic() >= deadline:
            break
        node = queue.pop()
        node.clear_cache()
        states = node.get_state_set()
        if states.contains(Atspi.StateType.FOCUSED) and states.contains(Atspi.StateType.EDITABLE):
            if node.get_role() not in (Atspi.Role.TEXT, Atspi.Role.ENTRY, Atspi.Role.DOCUMENT_TEXT, Atspi.Role.PARAGRAPH):
                return False
            text = node.get_text_iface()
            if text is not None:
                return _verify_text(node, text, expected, deadline, Atspi)
        if node is app or states.contains(Atspi.StateType.SHOWING):
            queue.extend(reversed(list(children(node))))
    return False


def _verify_text(node, text, expected: SurroundingContext, deadline: float, atspi) -> bool:
    # Accessible переопределяет get_text/get_selection для получения интерфейсов.
    # Вызываем методы текстового интерфейса явно.
    api = atspi.Text

    def position():
        caret = api.get_caret_offset(text)
        count = api.get_n_selections(text)
        if count == 0:
            return caret, (caret, caret)
        if count == 1 and (selection := api.get_selection(text, 0)) is not None:
            return caret, (selection.start_offset, selection.end_offset)
        return caret, (-1, -1)

    caret, selection = position()
    length = api.get_character_count(text)
    if not expected.matches(caret, selection, length, partial(api.get_text, text)):
        return False
    node.clear_cache()
    return (position() == (caret, selection) and node.get_state_set().contains(atspi.StateType.FOCUSED)
            and monotonic() < deadline)


class FocusedTextVerifier:
    def __init__(self) -> None:
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="smeni-focused-text")
        self._task: Future[bool] | None = None
        self._closed = False

    def verify(self, pid: int, expected: SurroundingContext, deadline: float, on_verified: Callable[[], None]) -> None:
        if self._closed or (self._task is not None and not self._task.done()):
            return
        self._task = self._worker.submit(_verify, pid, expected, deadline)

        def finish(task: Future[bool]) -> None:
            if task.cancelled():
                return
            try:
                verified = task.result()
            except GLib.Error:
                return
            if verified:
                GLib.idle_add(deliver)

        def deliver() -> bool:
            if not self._closed and monotonic() < deadline:
                on_verified()
            return False

        self._task.add_done_callback(finish)

    def close(self) -> None:
        self._closed = True
        self._worker.shutdown(wait=False, cancel_futures=True)
