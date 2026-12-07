"""Назначения горячих клавиш и форматы нажатия."""

from dataclasses import dataclass
from enum import IntFlag, StrEnum

from .core import PHYSICAL_KEYS


class Modifier(IntFlag):
    CTRL = 1
    ALT = 2
    SHIFT = 4
    META = 8


class ShortcutKind(StrEnum):
    COMBINATION = "combination"
    DOUBLE_PRESS = "double_press"


class ShortcutAction(StrEnum):
    MANUAL = "manual_shortcut"
    UNDO = "undo_shortcut"
    PAUSE = "pause_shortcut"


_TAP_MODIFIERS = {
    0xffe1: 0xffe1, 0xffe2: 0xffe1,  # Shift
    0xffe3: 0xffe3, 0xffe4: 0xffe3,  # Ctrl
    0xffe9: 0xffe9, 0xffea: 0xffe9,  # Alt
    0xffe7: 0xffeb, 0xffe8: 0xffeb, 0xffeb: 0xffeb, 0xffec: 0xffeb,  # Meta / Super
}
_MODIFIER_LABELS = {
    0xffe3: ("Ctrl", Modifier.CTRL),
    0xffe9: ("Alt", Modifier.ALT),
    0xffe1: ("Shift", Modifier.SHIFT),
    0xffeb: ("Meta", Modifier.META),
}
COMMAND_MODIFIERS = Modifier.CTRL | Modifier.ALT | Modifier.META
_PRINTABLE_KEYCODES = PHYSICAL_KEYS.keys() | {57, 55, 74, 78, 98} | set(range(71, 84))


def needs_command_modifier(keyval: int) -> bool:
    # X11 хранит часть национальных алфавитов в старых диапазонах keysyms.
    # Цифры и операции цифрового блока тоже могут печатать символы.
    return (keyval < 0xff00 or 0xffaa <= keyval <= 0xffb9
            or 0x01000000 <= keyval <= 0x0110ffff or keyval == 0xff80)


def tap_keysym(keyval: int) -> int:
    return _TAP_MODIFIERS.get(keyval, keyval)


def can_double_press(keyval: int) -> bool:
    return keyval in _TAP_MODIFIERS or keyval == 0xff13 or 0xffbe <= keyval <= 0xffe0  # Pause, F1–F35


def _modifier_side(keyval: int) -> int | None:
    # XKB может возвращать Meta и Super для одной физической клавиши.
    return {0xffe7: 0xffeb, 0xffe8: 0xffec}.get(keyval, keyval) if keyval in _TAP_MODIFIERS else None


class ModifierChord:
    """Запоминает модификаторы, нажатые вместе без основной клавиши."""

    def __init__(self) -> None:
        self._held: set[int] = set()
        self._keys: tuple[int, ...] = ()
        self._releasing = False

    @property
    def in_progress(self) -> bool:
        return len(self._held) > 1 or self._releasing

    def reset(self) -> None:
        self._held.clear()
        self._keys = ()
        self._releasing = False

    def cancel(self) -> None:
        if self._held:
            self._keys = ()
            self._releasing = True

    def press(self, keyval: int, modifiers: int) -> None:
        key = _modifier_side(keyval)
        if key is None:
            self.cancel()
        elif key not in self._held:
            self._held.add(key)
            known = 0
            for held in self._held:
                known |= _MODIFIER_LABELS[tap_keysym(held)][1]
            if self._releasing or modifiers & ~known:
                self.cancel()
            else:
                self._keys = tuple(sorted(map(tap_keysym, self._held)))

    def release(self, keyval: int) -> tuple[int, ...]:
        key = _modifier_side(keyval)
        if key not in self._held:
            return ()
        self._held.remove(key)
        if self._held:
            self._releasing = True
            return ()
        keys = self._keys
        self.reset()
        return keys if len(keys) >= 2 else ()


@dataclass(frozen=True)
class ManualShortcut:
    label: str
    keycode: int
    keyval: int
    modifiers: int
    kind: ShortcutKind = ShortcutKind.COMBINATION
    modifier_keys: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if (not isinstance(self.label, str) or not 1 <= len(self.label) <= 64 or not self.label.isprintable()
                or type(self.keycode) is not int or not 0 <= self.keycode <= 0x2ff
                or type(self.keyval) is not int or not 1 <= self.keyval <= 0xffffffff
                or type(self.modifiers) is not int or not 0 <= self.modifiers <= 15):
            raise ValueError("Неверное назначение горячей клавиши.")
        kind = ShortcutKind(self.kind)
        object.__setattr__(self, "kind", kind)
        keys = self.modifier_keys
        if (not isinstance(keys, (list, tuple))
                or any(type(key) is not int or key not in _MODIFIER_LABELS for key in keys)
                or any(keys.count(key) > 2 for key in _MODIFIER_LABELS)):
            raise ValueError("Неверная комбинация модификаторов.")
        if keys and (len(keys) < 2 or kind != ShortcutKind.COMBINATION or self.modifiers or self.keycode):
            raise ValueError("Выберите как минимум два модификатора в режиме «Комбинация».")
        object.__setattr__(self, "modifier_keys", tuple(sorted(keys)))
        if (kind == ShortcutKind.COMBINATION and not keys
                and (needs_command_modifier(self.keyval) or self.keycode in _PRINTABLE_KEYCODES)
                and not self.modifiers & COMMAND_MODIFIERS):
            raise ValueError("Для буквы, цифры или знака добавьте Ctrl, Alt или Meta.")
        if kind == ShortcutKind.DOUBLE_PRESS:
            if self.modifiers or not can_double_press(self.keyval) or self.keycode in _PRINTABLE_KEYCODES:
                raise ValueError("Для двойного нажатия выберите Shift, Ctrl, Alt, Meta, Pause или функциональную клавишу.")
            if self.keyval in _TAP_MODIFIERS:
                object.__setattr__(self, "keyval", tap_keysym(self.keyval))
                object.__setattr__(self, "keycode", 0)

    @classmethod
    def from_modifiers(cls, keys: tuple[int, ...]) -> "ManualShortcut":
        label = " + ".join(name for key, (name, _) in _MODIFIER_LABELS.items() for _ in range(keys.count(key)))
        return cls(label, 0, keys[0], 0, modifier_keys=keys)

    def same_keys(self, other: "ManualShortcut") -> bool:
        if self.modifier_keys or other.modifier_keys:
            return self.modifier_keys == other.modifier_keys
        same_key = self.keycode == other.keycode if self.keycode and other.keycode else self.keyval == other.keyval
        return same_key and self.modifiers == other.modifiers

    @property
    def description(self) -> str:
        return f"{self.label} дважды" if self.kind == ShortcutKind.DOUBLE_PRESS else self.label


# XKB-символ Pause остаётся доступен в старых настройках без физического кода.
DEFAULT_SHORTCUT = ManualShortcut("Pause", 0, 0xff13, 0)
DEFAULT_UNDO_SHORTCUT = ManualShortcut("Shift", 0, 0xffe1, 0, ShortcutKind.DOUBLE_PRESS)
PAUSE_SHORTCUT = ManualShortcut("Ctrl+Alt+P", 25, ord("p"), int(Modifier.CTRL | Modifier.ALT))
ALTERNATE_PAUSE_SHORTCUT = ManualShortcut(
    "Ctrl+Alt+Shift+P", 25, ord("P"), int(Modifier.CTRL | Modifier.ALT | Modifier.SHIFT),
)


def pause_shortcut(manual: ManualShortcut) -> ManualShortcut:
    return ALTERNATE_PAUSE_SHORTCUT if manual.same_keys(PAUSE_SHORTCUT) else PAUSE_SHORTCUT
