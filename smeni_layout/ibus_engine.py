"""Адаптер IBus для редактирования текущего слова как preedit."""

from collections.abc import Callable
from itertools import count

import gi

from . import ENGINE_NAME, __version__
from .core import MAX_TOKEN_LENGTH, Corrector, Layout, render_key
from .settings import Preferences, Trigger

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
        self.layout = Layout.EN
        self._layout_changed = layout_changed

    def set_layout(self, layout: Layout) -> None:
        if self.layout != layout:
            self.layout = layout
            if self._layout_changed:
                self._layout_changed()


class LayoutEngine(IBus.Engine):
    def __init__(self, corrector: Corrector, input_state: InputState, **properties):
        super().__init__(**properties)
        self._corrector = corrector
        self._input = input_state
        self._preedit = ""
        self._literal_token = False
        self._has_preedit = False
        self._ordinary_field = True
        self._handled_presses: set[int] = set()

    def _show_preedit(self) -> None:
        self.update_preedit_text_with_mode(
            IBus.Text.new_from_string(self._preedit),
            len(self._preedit),
            bool(self._preedit),
            IBus.PreeditFocusMode.COMMIT,
        )

    def _commit(self, *, autocorrect: bool = False, suffix: str = "") -> None:
        text = self._preedit
        if text:
            self._preedit = ""
            self._show_preedit()
            if autocorrect:
                correction = self._corrector.correct(text, self._input.layout)
                text = correction.text
                self._input.set_layout(correction.layout)
        self._literal_token = False
        if text or suffix:
            self.commit_text(IBus.Text.new_from_string(text + suffix))

    def _reset(self, *, hide: bool) -> None:
        had_preedit = bool(self._preedit)
        self._preedit = ""
        self._literal_token = False
        self._handled_presses.clear()
        if hide and had_preedit:
            self._show_preedit()

    def do_reset(self) -> None:
        self._reset(hide=True)

    def do_disable(self) -> None:
        self._reset(hide=False)

    def do_focus_out(self) -> None:
        # IBus завершает предредактирование в старом поле до вызова FocusOut.
        self._reset(hide=False)

    def do_set_capabilities(self, caps: int) -> None:
        self._has_preedit = bool(caps & IBus.Capabilite.PREEDIT_TEXT)
        if not self._has_preedit:
            self._reset(hide=True)

    def do_set_content_type(self, purpose: int, hints: int) -> None:
        self._ordinary_field = (
            purpose in (IBus.InputPurpose.FREE_FORM, IBus.InputPurpose.ALPHA)
            and not hints & PRIVATE_HINTS
        )
        if not self._ordinary_field:
            self._reset(hide=True)

    def do_process_key_event(self, keyval: int, keycode: int, state: int) -> bool:
        key = keycode or -keyval
        if state & MOD.RELEASE_MASK:
            handled = key in self._handled_presses
            self._handled_presses.discard(key)
            return handled
        if state & MOD.FORWARD_MASK or not self._has_preedit or not self._ordinary_field:
            return False
        if self._press(keyval, state):
            self._handled_presses.add(key)
            return True
        return False

    def _press(self, keyval: int, state: int) -> bool:
        if keyval in MODIFIER_KEYS:
            return False
        preferences = self._input.preferences
        modifiers = state & (MANUAL_SWITCH_MASK | SHORTCUT_MASK)
        if keyval == IBus.KEY_space and modifiers == MANUAL_SWITCH_MASK:
            self._commit()
            self._input.set_layout(self._input.layout.other())
            return True
        if state & SHORTCUT_MASK:
            self._commit()
            return False
        if keyval == IBus.KEY_BackSpace and self._preedit:
            self._preedit = self._preedit[:-1]
            self._show_preedit()
            return True
        if keyval == IBus.KEY_Escape and self._preedit:
            self._commit()
            return True
        if keyval == IBus.KEY_space and self._preedit:
            self._commit(autocorrect=preferences.automatic and preferences.trigger != Trigger.ENTER, suffix=" ")
            return True
        if keyval in (IBus.KEY_Return, IBus.KEY_KP_Enter):
            self._commit(autocorrect=preferences.automatic and preferences.trigger != Trigger.SPACE)
            return False

        character = IBus.keyval_to_unicode(keyval)
        if not character.isprintable() or character.isspace():
            self._commit()
            return False
        rendered = render_key(character, self._input.layout)
        if not preferences.automatic:
            # В паузе текущий язык продолжает работать, а текст сразу попадает в поле.
            self._commit(suffix=rendered if rendered != character else "")
            return rendered != character

        if self._literal_token or len(self._preedit) >= MAX_TOKEN_LENGTH:
            self._commit(suffix=rendered)
            self._literal_token = True
        else:
            self._preedit += rendered
            self._show_preedit()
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
            raise RuntimeError("Метод ввода уже запущен. Завершите другой экземпляр «Смени раскладку».")

        connection = bus.get_connection()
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
        component.add_engine(
            IBus.EngineDesc.new(ENGINE_NAME, "Смени раскладку", description, "en", "", "", "", "us")
        )
        if not bus.register_component(component):
            self.close()
            raise RuntimeError("IBus не зарегистрировал метод ввода.")

    def close(self) -> None:
        self._factory.destroy()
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
