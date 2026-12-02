"""Адаптер IBus для посимвольного ввода и замены подтверждённого слова."""

from collections.abc import Callable
from dataclasses import dataclass
from itertools import count
from time import monotonic

import gi

from . import APP_NAME, ENGINE_NAME, __version__
from .core import (
    MAX_TOKEN_LENGTH, Correction, Corrector, Layout, matches_typed_word, reconcile_system_key, render_key,
)
from .kde_layout import KdeLayouts
from .settings import Preferences

gi.require_version("IBus", "1.0")
from gi.repository import GLib, IBus

COMPONENT_NAME = "org.freedesktop.IBus.SmeniLayout"
FALLBACK_ENGINE = "xkb:us::eng"
BUS_NAME_DO_NOT_QUEUE = 4
BUS_NAME_PRIMARY_OWNER = 1
MOD = IBus.ModifierType
SHORTCUT_MASK = MOD.CONTROL_MASK | MOD.MOD1_MASK | MOD.MOD4_MASK | MOD.MOD5_MASK
SHORTCUT_MASK |= MOD.SUPER_MASK | MOD.HYPER_MASK | MOD.META_MASK
MANUAL_SWITCH_MASK = MOD.CONTROL_MASK | MOD.SHIFT_MASK
SHIFT_KEYS = frozenset((IBus.KEY_Shift_L, IBus.KEY_Shift_R))
SHIFT_TAP_INTERVAL = 0.5
KDE_SHIFT_RELEASE_DELAY_MS = 20
MODIFIER_KEYS = frozenset(
    getattr(IBus, f"KEY_{name}")
    for name in (
        "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        "Meta_L", "Meta_R", "Super_L", "Super_R", "Hyper_L", "Hyper_R",
        "Caps_Lock", "Shift_Lock", "Num_Lock", "ISO_Level3_Shift", "ISO_Level5_Shift",
    )
)
PRIVATE_HINTS = (
    IBus.InputHints.PRIVATE | getattr(IBus.InputHints, "HIDDEN_TEXT", 0) | IBus.InputHints.NO_SPELLCHECK
)


class InputState:
    def __init__(self, preferences: Preferences, layout_changed: Callable[[], None] | None = None):
        self.preferences = preferences
        self.layout: Layout | None = Layout.EN
        self.layout_revision = 0
        self._layout_changed = layout_changed
        self.system_layouts: KdeLayouts | None = None

    def connect_system_layouts(self) -> None:
        self.system_layouts = KdeLayouts.connect(self._update_layout)
        if self.system_layouts:
            self._update_layout(self.system_layouts.current)

    def set_layout(self, layout: Layout) -> bool:
        if self.system_layouts and not self.system_layouts.select(layout):
            return False
        self._update_layout(layout)
        return True

    def _update_layout(self, layout: Layout | None) -> None:
        if self.layout != layout:
            self.layout = layout
            self.layout_revision += 1
            if self._layout_changed:
                self._layout_changed()


@dataclass
class AppliedCorrection:
    start: int
    original: Correction
    replacement: str
    layout_revision: int
    confirmed: bool = False


class LayoutEngine(IBus.Engine):
    def __init__(self, corrector: Corrector, input_state: InputState, **properties):
        super().__init__(**properties)
        self._corrector = corrector
        self._input = input_state
        self._word = ""
        self._word_layout: Layout | None = None
        self._start: int | None = None
        self._confirmed = 0
        self._candidate: Correction | None = None
        self._surrounding_supported = False
        self._ordinary_field = True
        self._focused = False
        self._handled_presses: set[int] = set()
        self._undo: AppliedCorrection | None = None
        self._shift_press: tuple[int, float] | None = None
        self._last_shift_tap: float | None = None

    def _clear_word(self) -> None:
        self._word = ""
        self._word_layout = None
        self._start = None
        self._confirmed = 0
        self._candidate = None

    def _reset(self) -> None:
        self._clear_word()
        self._clear_undo()
        self._handled_presses.clear()

    def _clear_shift_taps(self) -> None:
        self._shift_press = None
        self._last_shift_tap = None

    def _clear_undo(self) -> None:
        self._undo = None
        self._clear_shift_taps()

    def do_reset(self) -> None:
        self._reset()

    def do_enable(self) -> None:
        self.get_surrounding_text()

    def do_disable(self) -> None:
        self.do_focus_out()

    def do_focus_in(self) -> None:
        self._reset()
        self._focused = True
        self.get_surrounding_text()

    def do_focus_out(self) -> None:
        self._focused = False
        self._reset()

    def do_set_capabilities(self, caps: int) -> None:
        self._surrounding_supported = bool(caps & IBus.Capabilite.SURROUNDING_TEXT)
        if not self._surrounding_supported:
            self._reset()

    def do_set_content_type(self, purpose: int, hints: int) -> None:
        self._ordinary_field = (
            purpose in (IBus.InputPurpose.FREE_FORM, IBus.InputPurpose.ALPHA)
            and not hints & PRIVATE_HINTS
        )
        if not self._ordinary_field:
            self._reset()

    def do_set_surrounding_text(self, text: IBus.Text, cursor: int, anchor: int) -> None:
        if not self._ordinary_field or not self._focused or not self._surrounding_supported:
            return
        contents = text.get_text()
        undo = self._undo
        if undo:
            if cursor != anchor or undo.layout_revision != self._input.layout_revision:
                self._clear_undo()
            elif matches_typed_word(contents, cursor, anchor, undo.start, undo.replacement):
                undo.confirmed = True
            elif undo.confirmed:
                self._clear_undo()
        if self._word_layout != self._input.layout:
            self._clear_word()
            return
        self._confirmed = 0
        if cursor != anchor:
            self._clear_word()
            return
        if self._start is None:
            # Некоторые клиенты впервые присылают непустой контекст уже после вставки буквы.
            for length in range(min(cursor, len(self._word)), 0, -1):
                start = cursor - length
                if matches_typed_word(contents, cursor, anchor, start, self._word[:length]):
                    self._start = start
                    break
        if self._start is None:
            return
        length = cursor - self._start
        if not 0 < length <= len(self._word) or not matches_typed_word(
                contents, cursor, anchor, self._start, self._word[:length]):
            return
        self._confirmed = length
        candidate = self._candidate
        if self._input.preferences.automatic and candidate and length == len(self._word):
            self._replace(length, candidate)

    def _replace(self, length: int, candidate: Correction) -> bool:
        start, source = self._start, self._word_layout
        if start is None or source is None:
            return False
        if not self._input.set_layout(candidate.layout):
            self._candidate = None
            return False
        self._undo = AppliedCorrection(start, Correction(self._word, source), candidate.text, self._input.layout_revision)
        self._clear_word()
        self.delete_surrounding_text(-length, length)
        self.commit_text(IBus.Text.new_from_string(candidate.text))
        return True

    def _undo_replacement(self, undo: AppliedCorrection) -> None:
        if self._undo is not undo or not undo.confirmed or undo.layout_revision != self._input.layout_revision:
            return
        if not self._input.set_layout(undo.original.layout):
            return
        self._clear_undo()
        length = len(undo.replacement)
        self.delete_surrounding_text(-length, length)
        self.commit_text(IBus.Text.new_from_string(undo.original.text))

    def _track_shift(self, keyval: int, state: int) -> None:
        undo = self._undo
        if not undo or state & SHORTCUT_MASK:
            self._clear_shift_taps()
            return
        now = monotonic()
        if not state & MOD.RELEASE_MASK:
            if self._shift_press is None:
                self._shift_press = keyval, now
            elif self._shift_press[0] != keyval:
                self._clear_shift_taps()
            return
        press, self._shift_press = self._shift_press, None
        if not press or press[0] != keyval or now - press[1] > SHIFT_TAP_INTERVAL:
            self._last_shift_tap = None
        elif self._last_shift_tap is not None and now - self._last_shift_tap <= SHIFT_TAP_INTERVAL:
            self._last_shift_tap = None
            if self._input.system_layouts:
                # IBus Wayland возвращает событие Shift вместе с ещё прежней группой XKB.
                GLib.timeout_add(KDE_SHIFT_RELEASE_DELAY_MS, self._undo_replacement, undo)
            else:
                self._undo_replacement(undo)
        else:
            self._last_shift_tap = now

    def do_process_key_event(self, keyval: int, keycode: int, state: int) -> bool:
        if keyval in SHIFT_KEYS:
            if not state & MOD.FORWARD_MASK:
                self._track_shift(keyval, state)
            return False
        key = keycode or -keyval
        if state & MOD.RELEASE_MASK:
            handled = key in self._handled_presses
            self._handled_presses.discard(key)
            return handled
        if state & MOD.FORWARD_MASK:
            return False
        if keyval in MODIFIER_KEYS:
            self._clear_shift_taps()
        else:
            self._clear_undo()
        if self._press(keyval, keycode, state):
            self._handled_presses.add(key)
            return True
        return False

    def _press(self, keyval: int, keycode: int, state: int) -> bool:
        if keyval in MODIFIER_KEYS:
            return False
        layout = self._input.layout
        if layout is None:
            self._clear_word()
            return False
        modifiers = state & (MANUAL_SWITCH_MASK | SHORTCUT_MASK)
        if self._ordinary_field and keyval == IBus.KEY_space and modifiers == MANUAL_SWITCH_MASK:
            self._clear_word()
            return self._input.set_layout(layout.other())
        if state & SHORTCUT_MASK:
            self._clear_word()
            return False

        character = IBus.keyval_to_unicode(keyval)
        if not character.isprintable() or character.isspace():
            self._clear_word()
            return False

        if self._input.system_layouts:
            rendered = reconcile_system_key(
                character, layout, keycode, bool(state & MOD.SHIFT_MASK), bool(state & MOD.LOCK_MASK),
            )
        elif self._ordinary_field:
            rendered = render_key(character, layout)
        else:
            return False
        if not self._ordinary_field or not self._input.preferences.automatic or not self._surrounding_supported:
            self._clear_word()
            if rendered == character:
                return False
        else:
            if self._word_layout != layout:
                self._clear_word()
                self._word_layout = layout
            if len(self._word) < MAX_TOKEN_LENGTH:
                previous_length = len(self._word)
                self._word += rendered
                correction = self._corrector.correct_while_typing(self._word, layout)
                self._candidate = correction if correction.layout != layout else None
                if self._candidate and self._confirmed == previous_length > 0 and self._replace(previous_length, correction):
                    return True
            else:
                self._candidate = None

        self.commit_text(IBus.Text.new_from_string(rendered))
        return True


def connect_bus() -> IBus.Bus:
    IBus.init()
    bus = IBus.Bus.new()
    if not bus.is_connected():
        raise RuntimeError("IBus недоступен. Сначала включите IBus в настройках сеанса.")
    return bus


def select(name: str = ENGINE_NAME) -> None:
    if not connect_bus().set_global_engine(name):
        raise RuntimeError(f"IBus не смог выбрать метод ввода {name}. Проверьте, что он зарегистрирован.")


class EngineService:
    def __init__(self, bus: IBus.Bus, corrector: Corrector, input_state: InputState):
        self.bus = bus
        if bus.request_name(COMPONENT_NAME, BUS_NAME_DO_NOT_QUEUE) != BUS_NAME_PRIMARY_OWNER:
            raise RuntimeError(f"Метод ввода уже запущен. Завершите другой экземпляр «{APP_NAME}».")

        connection = bus.get_connection()
        self._input = input_state
        input_state.connect_system_layouts()
        self._factory = IBus.Factory.new(connection)
        paths = count(1)

        def create_engine(_factory: IBus.Factory, name: str) -> LayoutEngine | None:
            if name != ENGINE_NAME:
                return None
            return LayoutEngine(
                corrector,
                input_state,
                engine_name=name,
                object_path=f"/org/freedesktop/IBus/SmeniLayout/Engine{next(paths)}",
                connection=connection,
            )

        self._factory.connect("create-engine", create_engine)
        description = "Автоматическая смена раскладки EN ↔ RU"
        component = IBus.Component.new(COMPONENT_NAME, description, __version__, "", "", "", "", "")
        keymap = "default" if input_state.system_layouts else "us"
        component.add_engine(
            IBus.EngineDesc.new(ENGINE_NAME, APP_NAME, description, "en", "", "", "", keymap)
        )
        if not bus.register_component(component):
            self.close()
            raise RuntimeError("IBus не зарегистрировал метод ввода.")

    def close(self) -> None:
        self._factory.destroy()
        if self._input.system_layouts:
            self._input.system_layouts.close()
            self._input.system_layouts = None
        if self.bus.is_connected():
            self.bus.release_name(COMPONENT_NAME)


def run(corrector: Corrector, preferences: Preferences = Preferences()) -> None:
    service = EngineService(connect_bus(), corrector, InputState(preferences))
    loop = GLib.MainLoop()
    service.bus.connect("disconnected", lambda _bus: loop.quit())
    print("Метод ввода зарегистрирован. В другом терминале выполните python3 -m smeni_layout select.", flush=True)
    try:
        loop.run()
    finally:
        service.close()
