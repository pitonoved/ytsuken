"""Адаптер IBus для посимвольного ввода и замены подтверждённого слова."""

from bisect import bisect_left
from collections import ChainMap
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import count
from pathlib import Path
from time import monotonic

import gi

from . import APP_NAME, ENGINE_NAME, __version__
from .core import (
    LEADING_PUNCTUATION, MAX_TOKEN_LENGTH, PHYSICAL_KEYS, TECHNICAL_MARKERS, TRAILING_PUNCTUATION,
    Correction, Corrector, Layout,
    matches_typed_word, previous_word, reconcile_system_key, render_key, technical_context,
)
from .focused_text import FocusedTextVerifier, SurroundingContext
from .kde_applications import KdeApplications
from .kde_layout import KdeLayouts
from .settings import AppMode, Preferences
from .shortcut import ManualShortcut, Modifier, ModifierChord, ShortcutAction, ShortcutKind, tap_keysym
from .sound_feedback import SoundEvent, SoundFeedback
from .text_dictionaries import DictionaryData, load_dictionary_data, text_dictionaries_path
from .text_rules import TextRules, rules_version, spelling_typos

gi.require_version("IBus", "1.0")
from gi.repository import GLib, IBus

COMPONENT_NAME = "org.freedesktop.IBus.SmeniLayout"
FALLBACK_ENGINE = "xkb:us::eng"
BUS_NAME_DO_NOT_QUEUE = 4
BUS_NAME_PRIMARY_OWNER = 1
MOD = IBus.ModifierType
SHORTCUT_MASK = MOD.CONTROL_MASK | MOD.MOD1_MASK | MOD.MOD4_MASK | MOD.MOD5_MASK
SHORTCUT_MASK |= MOD.SUPER_MASK | MOD.HYPER_MASK | MOD.META_MASK
SHORTCUT_MODIFIERS = (
    (Modifier.CTRL, MOD.CONTROL_MASK),
    (Modifier.ALT, MOD.MOD1_MASK),
    (Modifier.SHIFT, MOD.SHIFT_MASK),
    (Modifier.META, MOD.MOD4_MASK | MOD.SUPER_MASK | MOD.META_MASK),
)
SHIFT_KEYS = frozenset((IBus.KEY_Shift_L, IBus.KEY_Shift_R))
DOUBLE_PRESS_INTERVAL = 0.5
KDE_MODIFIER_RELEASE_DELAY_MS = 20
KEY_MODIFIERS = {
    getattr(IBus, f"KEY_{name}"): flag
    for flag, names in (
        (Modifier.CTRL, ("Control_L", "Control_R")),
        (Modifier.ALT, ("Alt_L", "Alt_R")),
        (Modifier.SHIFT, ("Shift_L", "Shift_R")),
        (Modifier.META, ("Meta_L", "Meta_R", "Super_L", "Super_R")),
    )
    for name in names
}
MODIFIER_KEYS = frozenset(KEY_MODIFIERS) | frozenset(
    getattr(IBus, f"KEY_{name}") for name in (
        "Hyper_L", "Hyper_R", "Caps_Lock", "Shift_Lock", "Num_Lock", "ISO_Level3_Shift", "ISO_Level5_Shift",
    )
)
CURSOR_KEYS = frozenset((
    IBus.KEY_Left, IBus.KEY_Right, IBus.KEY_Up, IBus.KEY_Down, IBus.KEY_Home, IBus.KEY_End,
    IBus.KEY_Page_Up, IBus.KEY_Page_Down,
))
EDIT_KEYS = frozenset((IBus.KEY_BackSpace, IBus.KEY_Delete, IBus.KEY_Return, IBus.KEY_KP_Enter))
SELECT_ALL_KEYS = frozenset((IBus.KEY_a, IBus.KEY_A, IBus.KEY_Cyrillic_ef, IBus.KEY_Cyrillic_EF))
# Точка может быть внутри домена или имени файла. Проверяем слово на следующей границе.
TEXT_DELIMITERS = frozenset(",;!?»”)")
TEXT_CONTEXT_TIMEOUT = 0.25
PRIVATE_HINTS = (
    IBus.InputHints.PRIVATE | getattr(IBus.InputHints, "HIDDEN_TEXT", 0) | IBus.InputHints.NO_SPELLCHECK
)


class InputState:
    def __init__(self, preferences: Preferences, on_change: Callable[[], None] | None = None,
                 set_automatic: Callable[[bool], bool] | None = None, *, dictionary_dir: Path | None = None):
        self.layout: Layout | None = Layout.EN
        self.layout_revision = 0
        self.context_revision = 0
        self._on_change = on_change
        self._set_automatic = set_automatic
        self._dictionary_dir = dictionary_dir if dictionary_dir is not None else text_dictionaries_path()
        self._dictionary_data: dict[str, DictionaryData] = {}
        self._applications: tuple[str, ...] | None = None
        self._application_pid: int | None = None
        self._text_verifier: FocusedTextVerifier | None = None
        self.system_layouts: KdeLayouts | None = None
        self.application_monitor: KdeApplications | None = None
        self.remember_candidate: str | None = None
        self._remember_timer = 0
        self.sound = SoundFeedback()
        self.preferences = preferences

    @property
    def preferences(self) -> Preferences:
        return self._preferences

    @preferences.setter
    def preferences(self, value: Preferences) -> None:
        previous = getattr(self, "_preferences", None)
        self._preferences = value
        self.shortcuts = tuple((action, value.shortcut(action)) for action in
                               (ShortcutAction.PAUSE, ShortcutAction.UNDO, ShortcutAction.MANUAL))
        self.modifier_shortcuts = {shortcut.modifier_keys: (action, shortcut) for action, shortcut in self.shortcuts
                                   if shortcut.modifier_keys}
        self.exceptions = tuple(word.casefold() for word in value.word_exceptions)
        if previous is None or any(getattr(previous, key) != getattr(value, key)
                                   for key in ("fix_typos", "add_yo", "text_rules")):
            self.reload_text_rules()
        else:
            self.context_revision += 1
        if self.application_monitor and previous and previous.shortcut(ShortcutAction.PAUSE) != self.pause_shortcut:
            self.application_monitor.set_pause_key(self._global_pause_key)

    @property
    def pause_shortcut(self) -> ManualShortcut:
        return self.preferences.shortcut(ShortcutAction.PAUSE)

    @property
    def _global_pause_key(self) -> str:
        shortcut = self.pause_shortcut
        if shortcut.kind != ShortcutKind.COMBINATION or shortcut.modifier_keys:
            return ""
        character = IBus.keyval_to_unicode(shortcut.keyval)
        physical_key = PHYSICAL_KEYS.get(shortcut.keycode)
        if physical_key and physical_key[0].isalpha():
            key = physical_key[0].upper()
        elif character == " ":
            key = "Space"
        elif character and character.isprintable():
            key = character.upper()
        else:
            name = IBus.keyval_name(shortcut.keyval)
            key = {"Escape": "Esc", "Insert": "Ins", "Delete": "Del", "BackSpace": "Backspace",
                   "Page_Up": "PgUp", "Page_Down": "PgDown", "KP_Enter": "Enter"}.get(name, name)
        if not key:
            return ""
        modifiers = (label for bit, label in ((Modifier.CTRL, "Ctrl"), (Modifier.ALT, "Alt"),
                                             (Modifier.SHIFT, "Shift"), (Modifier.META, "Meta"))
                     if shortcut.modifiers & bit)
        return "+".join((*modifiers, key))

    def uses_dictionary(self, key: str) -> bool:
        if key == "cspell":
            return True
        if key == "yo":
            return self.preferences.add_yo
        return self.preferences.fix_typos

    def reload_text_rules(self, prepared: tuple[str, DictionaryData] | None = None) -> None:
        preferences = self.preferences
        if prepared is not None:
            key, data = prepared
            self._dictionary_data[key] = data
        self._dictionary_data = {
            key: load_dictionary_data(self._dictionary_dir, key, self._dictionary_data.get(key))
            for key in ("en", "ru", "kartaslov", "yo", "cspell") if self.uses_dictionary(key)
        }
        dictionaries = {key: data.words for key, data in self._dictionary_data.items()}
        extra = preferences.text_rules
        typos = spelling_typos(dictionaries, extra) if preferences.fix_typos else {}
        self._kartaslov_typos = dictionaries.get("kartaslov", {})
        user_yo = extra.yo if extra and preferences.add_yo else {}
        self.rules = TextRules(rules_version(extra), ChainMap(typos, self._kartaslov_typos),
                               ChainMap(user_yo, dictionaries.get("yo", {})))
        self._spelling_prefixes = (
            tuple(sorted((*typos, *user_yo, APP_NAME.casefold()))),
            *(data.prefixes for data in self._dictionary_data.values() if data.prefixes),
        )
        self.context_revision += 1

    def has_spelling_prefix(self, word: str) -> bool:
        prefix = word.lstrip(LEADING_PUNCTUATION).casefold()
        if not prefix:
            return False
        # У большого корпуса совпадение только по началу слова слишком часто блокирует смену раскладки.
        if prefix in self._kartaslov_typos:
            return True
        for words in self._spelling_prefixes:
            index = bisect_left(words, prefix)
            if index < len(words) and words[index].startswith(prefix):
                return True
        return False

    @property
    def profiles_ready(self) -> bool:
        return bool(self._applications)

    @property
    def app_mode(self) -> AppMode:
        profiles = self.preferences.app_profiles
        if self._applications:
            for identity in self._applications:
                if identity in profiles:
                    return profiles[identity]
        elif profiles:
            return AppMode.OFF
        return AppMode.AUTO

    @property
    def automatic(self) -> bool:
        return self.preferences.automatic and self.app_mode == AppMode.AUTO

    def connect_system_layouts(self) -> None:
        self.system_layouts = KdeLayouts.connect(self._update_layout)
        if self.system_layouts:
            self._update_layout(self.system_layouts.current, announce=False)

    def connect_applications(self) -> None:
        self.application_monitor = KdeApplications.connect(
            self._update_applications, self._global_pause_key, self.toggle_automatic,
        )

    def toggle_automatic(self) -> None:
        enabled = not self.preferences.automatic
        if self._set_automatic:
            self._set_automatic(enabled)
        else:
            self.preferences = replace(self.preferences, automatic=enabled)
            if self._on_change:
                self._on_change()

    def _update_applications(self, current: tuple[str, ...] | None, pid: int | None = None) -> None:
        self._applications = current
        self._application_pid = pid
        self.context_revision += 1
        if self._on_change:
            self._on_change()

    def verify_surrounding(self, context: SurroundingContext, deadline: float, on_verified: Callable[[], None]) -> None:
        if not self._application_pid:
            return
        if self._text_verifier is None:
            self._text_verifier = FocusedTextVerifier()
        self._text_verifier.verify(self._application_pid, context, deadline, on_verified)

    def close_text_verifier(self) -> None:
        if self._text_verifier is not None:
            self._text_verifier.close()
            self._text_verifier = None

    def offer_exception(self, word: str) -> None:
        if not self._on_change or word.casefold() in self.exceptions:
            return
        self.clear_exception()
        self.remember_candidate = word
        self._remember_timer = GLib.timeout_add_seconds(30, self._expire_exception)
        self._on_change()

    def _expire_exception(self) -> bool:
        self._remember_timer = 0
        self.clear_exception()
        if self._on_change:
            self._on_change()
        return False

    def clear_exception(self) -> None:
        if self._remember_timer:
            GLib.source_remove(self._remember_timer)
            self._remember_timer = 0
        self.remember_candidate = None

    def set_layout(self, layout: Layout) -> bool:
        if self.system_layouts and not self.system_layouts.select(layout):
            return False
        self._update_layout(layout)
        return True

    def _update_layout(self, layout: Layout | None, *, announce: bool = True) -> None:
        if self.layout != layout:
            if announce and layout is not None and self.layout is not None and self.preferences.sound_layout:
                self.sound.play(SoundEvent.LAYOUT)
            self.layout = layout
            self.layout_revision += 1
            if self._on_change:
                self._on_change()


@dataclass
class AppliedCorrection:
    start: int
    original: Correction
    replacement: str
    layout_revision: int
    automatic: bool
    exact_span: bool = False
    exception_word: str | None = None
    confirmed: bool = False


@dataclass(frozen=True)
class ManualSpan:
    start: int
    text: str
    selected: bool = False


@dataclass(frozen=True)
class PendingManualCorrection:
    span: ManualSpan
    original: Correction
    candidate: Correction
    layout_revision: int


@dataclass(frozen=True)
class PendingTextCorrection:
    start: int | None
    original: Correction
    candidate: Correction
    delimiter: str
    deadline: float


@dataclass(frozen=True)
class PendingShortcutEdit:
    edit: PendingManualCorrection | AppliedCorrection
    deadline: float


@dataclass(frozen=True)
class PendingTechnicalRestore:
    undo: AppliedCorrection
    suffix: str
    defer_layout: bool
    deadline: float


class LayoutEngine(IBus.Engine):
    def __init__(self, corrector: Corrector, input_state: InputState, **properties):
        super().__init__(**properties)
        self._corrector = corrector
        self._input = input_state
        self._word = ""
        self._word_layout: Layout | None = None
        self._start: int | None = None
        self._candidate: Correction | None = None
        self._manual_span: ManualSpan | None = None
        self._shortcut_context: SurroundingContext | None = None
        self._expect_selection = False
        self._technical_context = False
        self._technical_layout: AppliedCorrection | None = None
        self._surrounding_supported = False
        self._ordinary_field = True
        self._focused = False
        self._handled_presses: set[int] = set()
        self._shortcut_presses: dict[ShortcutAction, int] = {}
        self._pending_manual: PendingManualCorrection | None = None
        self._pending_undo: AppliedCorrection | None = None
        self._pending_text: PendingTextCorrection | None = None
        self._pending_edit: PendingShortcutEdit | None = None
        self._pending_technical: PendingTechnicalRestore | None = None
        self._undo: AppliedCorrection | None = None
        self._tap_press: tuple[ShortcutAction, int, float] | None = None
        self._last_tap: tuple[ShortcutAction, float] | None = None
        self._modifier_chord = ModifierChord()
        self._context_revision = input_state.context_revision

    def _clear_word(self) -> None:
        self._word = ""
        self._word_layout = None
        self._start = None
        self._candidate = None

    def _reset(self) -> None:
        self._clear_word()
        self._clear_undo()
        self._manual_span = None
        self._shortcut_context = None
        self._expect_selection = False
        self._technical_context = False
        self._technical_layout = None
        self._handled_presses.clear()
        self._shortcut_presses.clear()
        self._pending_manual = None
        self._pending_text = None
        self._pending_edit = None
        self._pending_technical = None
        self._modifier_chord.reset()
        self._context_revision = self._input.context_revision

    def _sync_context(self) -> None:
        if self._context_revision != self._input.context_revision:
            self._clear_word()
            self._clear_undo()
            self._manual_span = None
            self._shortcut_context = None
            self._technical_context = False
            self._technical_layout = None
            self._pending_manual = None
            self._pending_text = None
            self._pending_edit = None
            self._pending_technical = None
            self._modifier_chord.reset()
            self._context_revision = self._input.context_revision

    def _clear_taps(self) -> None:
        self._tap_press = None
        self._last_tap = None

    def _clear_undo(self) -> None:
        self._undo = None
        self._pending_undo = None
        self._clear_taps()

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
        self._sync_context()
        if (not self._ordinary_field or not self._focused or not self._surrounding_supported
                or self._input.app_mode == AppMode.OFF):
            return
        contents = text.get_text()
        self._shortcut_context = SurroundingContext.capture(contents, cursor, anchor)
        was_selected = self._manual_span and self._manual_span.selected
        self._manual_span = None
        if cursor == anchor:
            if was_selected:
                self._expect_selection = False
            if not self._expect_selection:
                if word := previous_word(contents, cursor, anchor):
                    self._manual_span = ManualSpan(*word)
        else:
            start, end = sorted((cursor, anchor))
            if 0 <= start < end <= len(contents):
                self._manual_span = ManualSpan(start, contents[start:end], selected=True)
        self._technical_context = technical_context(contents, cursor)
        if self._apply_pending_technical(contents, cursor, anchor):
            return
        if self._apply_pending_text(contents, cursor, anchor):
            return
        undo = self._undo
        if undo:
            if cursor != anchor or undo.layout_revision != self._input.layout_revision:
                self._clear_undo()
            elif (undo.exact_span and cursor == undo.start + len(undo.replacement)
                  and contents[undo.start:cursor] == undo.replacement):
                undo.confirmed = True
            elif not undo.exact_span and matches_typed_word(contents, cursor, anchor, undo.start, undo.replacement):
                undo.confirmed = True
            elif undo.confirmed:
                self._clear_undo()
        if self._apply_pending_edit():
            return
        if self._word_layout != self._input.layout:
            self._clear_word()
            return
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
        candidate = self._candidate
        if self._input.automatic and not self._technical_context and candidate and length == len(self._word):
            self._replace(length, candidate)

    def _replace(self, length: int, candidate: Correction) -> bool:
        start, source = self._start, self._word_layout
        if start is None or source is None:
            return False
        return self._apply_replacement(start, length, Correction(self._word, source), candidate, automatic=True)

    def _apply_replacement(self, start: int, length: int, original: Correction,
                           candidate: Correction, *, automatic: bool, selected: bool = False, delimiter: str = "") -> bool:
        if not self._input.set_layout(candidate.layout):
            self._candidate = None
            return False
        exception_word = original.text if automatic else None
        if delimiter:
            exception_word = original.text.lstrip(LEADING_PUNCTUATION).rstrip(TRAILING_PUNCTUATION)
            original = Correction(original.text + delimiter, original.layout)
        replacement = candidate.text + delimiter
        self._undo = AppliedCorrection(start, original, replacement, self._input.layout_revision, automatic,
                                       exact_span=selected or bool(delimiter), exception_word=exception_word)
        self._clear_word()
        self._manual_span = None
        self._shortcut_context = None
        if not selected:
            self.delete_surrounding_text(-length, length)
        self.commit_text(IBus.Text.new_from_string(replacement))
        if delimiter and self._input.preferences.sound_text:
            self._input.sound.play(SoundEvent.TEXT)
        return True

    def _finish_text_word(self, delimiter: str, layout: Layout) -> None:
        if (not self._input.automatic or not self._ordinary_field or not self._focused or self._expect_selection
                or not self._surrounding_supported or self._technical_context or layout != self._word_layout):
            return
        preferences = self._input.preferences
        if not (preferences.fix_typos or preferences.fix_case or preferences.add_yo):
            return
        correction = self._corrector.correct_text(
            self._word, layout, self._input.rules, fix_typos=preferences.fix_typos,
            fix_case=preferences.fix_case, add_yo=preferences.add_yo, exceptions=self._input.exceptions,
        )
        if not correction:
            return
        original = Correction(self._word, layout)
        self._pending_text = PendingTextCorrection(
            self._start, original, correction, delimiter, monotonic() + TEXT_CONTEXT_TIMEOUT,
        )
        self._clear_word()

    def _apply_pending_text(self, text: str, cursor: int, anchor: int) -> bool:
        pending = self._pending_text
        if pending is None:
            return False
        if cursor != anchor or self._input.layout != pending.original.layout or monotonic() > pending.deadline:
            self._pending_text = None
            return False
        expected = pending.original.text + pending.delimiter
        start = pending.start if pending.start is not None else cursor - len(expected)
        if self._technical_context or not matches_typed_word(text, cursor, anchor, start, expected):
            return False
        self._pending_text = None
        return self._apply_replacement(start, len(expected), pending.original, pending.candidate,
                                       automatic=False, delimiter=pending.delimiter)

    def _convert_manual_span(self, *, after_release: bool = False) -> bool:
        layout = self._input.layout
        span = self._manual_span
        if (layout is None or not self._focused or not self._ordinary_field
                or not self._surrounding_supported or span is None):
            return False
        candidate = self._corrector.convert_selection(span.text, layout) if span.selected else self._corrector.convert_word(span.text)
        if candidate is None:
            return False
        pending = PendingManualCorrection(span, Correction(span.text, layout), candidate, self._input.layout_revision)
        if self._input.system_layouts and (after_release or self._input.preferences.manual_shortcut.modifiers):
            self._pending_manual = pending
            if after_release:
                GLib.timeout_add(KDE_MODIFIER_RELEASE_DELAY_MS, self._finish_manual_correction, pending)
            return True
        self._request_edit(pending)
        return True

    def _finish_manual_correction(self, pending: PendingManualCorrection) -> None:
        self._sync_context()
        if self._pending_manual is not pending:
            return
        self._pending_manual = None
        self._request_edit(pending)

    def _request_edit(self, edit: PendingManualCorrection | AppliedCorrection) -> None:
        if isinstance(edit, PendingManualCorrection) and self._manual_span != edit.span:
            return
        if isinstance(edit, AppliedCorrection) and (self._undo is not edit or not edit.confirmed):
            return
        pending = PendingShortcutEdit(edit, monotonic() + TEXT_CONTEXT_TIMEOUT)
        self._pending_edit = pending
        context = self._shortcut_context
        # IBus может объединить повторяющиеся снимки. В этом случае отдельно подтверждаем
        # контекст текущего поля, без чтения текста при обычном наборе.
        self.get_surrounding_text()
        if self._pending_edit is not pending or context is None:
            return

        def verified() -> None:
            self._sync_context()
            if (self._pending_edit is pending and self._shortcut_context == context
                    and self._focused and self._ordinary_field and self._surrounding_supported):
                self._apply_pending_edit()

        self._input.verify_surrounding(context, pending.deadline, verified)

    def _apply_pending_edit(self) -> bool:
        pending = self._pending_edit
        self._pending_edit = None
        if pending is None or monotonic() > pending.deadline:
            return False
        edit = pending.edit
        if isinstance(edit, AppliedCorrection):
            return self._undo_replacement(edit)
        span = edit.span
        if self._manual_span != span or self._input.layout_revision != edit.layout_revision:
            return False
        return self._apply_replacement(span.start, len(span.text), edit.original, edit.candidate,
                                       automatic=False, selected=span.selected)

    @staticmethod
    def _shortcut_modifiers(state: int) -> int:
        return sum(flag for flag, mask in SHORTCUT_MODIFIERS if state & mask)

    def _release_shortcut(self, key: int, keyval: int, state: int) -> None:
        for action, pressed in tuple(self._shortcut_presses.items()):
            if key == pressed:
                del self._shortcut_presses[action]
        remaining = self._shortcut_modifiers(state) & ~int(KEY_MODIFIERS.get(keyval, 0))
        if not remaining:
            # Wayland ещё может передать отпускание с прежней группой XKB.
            if self._pending_manual and ShortcutAction.MANUAL not in self._shortcut_presses:
                GLib.timeout_add(KDE_MODIFIER_RELEASE_DELAY_MS, self._finish_manual_correction, self._pending_manual)
            if self._pending_undo and ShortcutAction.UNDO not in self._shortcut_presses:
                GLib.timeout_add(KDE_MODIFIER_RELEASE_DELAY_MS, self._finish_pending_undo, self._pending_undo)

    def _matches_shortcut(self, shortcut: ManualShortcut, keyval: int, keycode: int, state: int) -> bool:
        if shortcut.modifier_keys or state & (MOD.MOD5_MASK | MOD.HYPER_MASK):
            return False
        if keycode and shortcut.keycode:
            if keycode != shortcut.keycode:
                return False
        elif keyval != shortcut.keyval:
            return False
        return self._shortcut_modifiers(state) == shortcut.modifiers

    def _undo_replacement(self, undo: AppliedCorrection) -> bool:
        if not self._restore_replacement(undo):
            return False
        if undo.exception_word:
            self._input.offer_exception(undo.exception_word)
        return True

    def _finish_pending_undo(self, undo: AppliedCorrection) -> None:
        if self._pending_undo is undo:
            self._pending_undo = None
            self._request_edit(undo)

    def _restore_replacement(self, undo: AppliedCorrection, suffix: str = "", *, defer_layout: bool = False) -> bool:
        self._sync_context()
        if self._undo is not undo or not undo.confirmed or undo.layout_revision != self._input.layout_revision:
            return False
        if not defer_layout and not self._input.set_layout(undo.original.layout):
            return False
        self._clear_undo()
        self._manual_span = None
        self._shortcut_context = None
        length = len(undo.replacement) + len(suffix)
        self.delete_surrounding_text(-length, length)
        self.commit_text(IBus.Text.new_from_string(undo.original.text + suffix))
        return True

    def _keep_technical_token(self, keyval: int, keycode: int, state: int) -> bool:
        undo = self._undo
        if (not undo or not undo.automatic or state & SHORTCUT_MASK
                or self._manual_span != ManualSpan(undo.start, undo.replacement)):
            return False
        character = self._render_key(keyval, keycode, state, undo.original.layout)
        if character not in TECHNICAL_MARKERS:
            return False
        if character == "/" and self._render_key(keyval, keycode, state, undo.original.layout.other()) in ".,":
            return False
        defer_layout = bool(self._input.system_layouts and state & MOD.SHIFT_MASK)
        self._pending_technical = PendingTechnicalRestore(undo, character, defer_layout, monotonic() + TEXT_CONTEXT_TIMEOUT)
        self._manual_span = None
        self.commit_text(IBus.Text.new_from_string(character))
        return True

    def _apply_pending_technical(self, text: str, cursor: int, anchor: int) -> bool:
        pending = self._pending_technical
        if pending is None:
            return False
        undo = pending.undo
        if monotonic() > pending.deadline or cursor != anchor or undo.layout_revision != self._input.layout_revision:
            self._pending_technical = None
            return False
        if not matches_typed_word(text, cursor, anchor, undo.start, undo.replacement + pending.suffix):
            return False
        self._pending_technical = None
        if not self._restore_replacement(undo, pending.suffix, defer_layout=pending.defer_layout):
            return False
        self._clear_word()
        if pending.defer_layout:
            self._technical_layout = undo
        return True

    def _finish_technical_layout(self, undo: AppliedCorrection) -> None:
        self._sync_context()
        if self._technical_layout is undo:
            self._technical_layout = None
            self._input.set_layout(undo.original.layout)

    def _can_use_shortcut(self, action: ShortcutAction) -> bool:
        if action == ShortcutAction.PAUSE:
            return True
        if self._input.app_mode == AppMode.OFF:
            return False
        if action == ShortcutAction.UNDO:
            return bool(self._undo and self._undo.confirmed and self._undo.layout_revision == self._input.layout_revision)
        return bool(self._manual_span and self._ordinary_field and self._focused
                    and self._surrounding_supported and self._input.layout is not None)

    def _run_shortcut(self, action: ShortcutAction, shortcut: ManualShortcut, *, after_release: bool = False) -> bool:
        if action == ShortcutAction.PAUSE:
            self._input.toggle_automatic()
            return True
        if action == ShortcutAction.MANUAL:
            return self._convert_manual_span(after_release=after_release)
        undo = self._undo
        if undo is None:
            return False
        if self._input.system_layouts and (after_release or shortcut.modifiers):
            self._pending_undo = undo
            if after_release:
                GLib.timeout_add(KDE_MODIFIER_RELEASE_DELAY_MS, self._finish_pending_undo, undo)
            return True
        self._request_edit(undo)
        return True

    def _double_press(self, key: int, keyval: int, keycode: int, state: int) -> bool:
        modifier = KEY_MODIFIERS.get(keyval, 0)
        clean_state = not (state & (MOD.MOD5_MASK | MOD.HYPER_MASK)
                           or self._shortcut_modifiers(state) & ~int(modifier))
        binding = next(((action, shortcut) for action, shortcut in self._input.shortcuts
                        if shortcut.kind == ShortcutKind.DOUBLE_PRESS
                        and (keycode == shortcut.keycode if keycode and shortcut.keycode
                             else tap_keysym(keyval) == shortcut.keyval)
                        and self._can_use_shortcut(action)), None) if clean_state else None
        if state & MOD.RELEASE_MASK:
            if not self._tap_press or key != self._tap_press[1]:
                return False
            action, _, started = self._tap_press
            self._tap_press = None
            now = monotonic()
            if binding is None or binding[0] != action or now - started > DOUBLE_PRESS_INTERVAL:
                self._last_tap = None
            elif self._last_tap and self._last_tap[0] == action and now - self._last_tap[1] <= DOUBLE_PRESS_INTERVAL:
                self._last_tap = None
                self._run_shortcut(action, binding[1], after_release=True)
            else:
                self._last_tap = action, now
            return not modifier

        if binding is None:
            self._clear_taps()
            return False
        action, _ = binding
        if self._tap_press is None:
            self._tap_press = action, key, monotonic()
        elif self._tap_press[:2] != (action, key):
            self._clear_taps()
            return False
        return not modifier

    def _track_modifier_chord(self, keyval: int, state: int) -> bool:
        bindings = self._input.modifier_shortcuts
        if not bindings:
            return False
        chord = self._modifier_chord
        in_progress = chord.in_progress
        if state & MOD.RELEASE_MASK:
            if binding := bindings.get(chord.release(keyval)):
                action, shortcut = binding
                if self._can_use_shortcut(action):
                    self._run_shortcut(action, shortcut, after_release=True)
        else:
            chord.press(keyval, self._shortcut_modifiers(state))
            if state & (MOD.MOD5_MASK | MOD.HYPER_MASK):
                chord.cancel()
        if in_progress or chord.in_progress:
            self._clear_taps()
            return True
        return False

    def do_process_key_event(self, keyval: int, keycode: int, state: int) -> bool:
        self._sync_context()
        if state & MOD.FORWARD_MASK:
            return False
        key = keycode or -keyval
        if state & MOD.RELEASE_MASK:
            self._release_shortcut(key, keyval, state)
            consumed_tap = (not self._track_modifier_chord(keyval, state)
                            and self._double_press(key, keyval, keycode, state))
            if keyval in SHIFT_KEYS and self._technical_layout:
                GLib.timeout_add(KDE_MODIFIER_RELEASE_DELAY_MS, self._finish_technical_layout, self._technical_layout)
            if keyval in SHIFT_KEYS and self._pending_technical:
                self._pending_technical = replace(self._pending_technical, defer_layout=False)
            handled = key in self._handled_presses
            self._handled_presses.discard(key)
            return handled or consumed_tap
        if not self._track_modifier_chord(keyval, state) and self._double_press(key, keyval, keycode, state):
            self._handled_presses.add(key)
            return True
        if keyval in SHIFT_KEYS:
            return False
        if keyval not in MODIFIER_KEYS:
            self._pending_text = None
            self._pending_edit = None
            self._pending_technical = None
        if key in self._shortcut_presses.values():
            return True
        for action, shortcut in self._input.shortcuts:
            if (shortcut.kind == ShortcutKind.COMBINATION and self._matches_shortcut(shortcut, keyval, keycode, state)
                    and self._can_use_shortcut(action) and self._run_shortcut(action, shortcut)):
                self._shortcut_presses[action] = key
                self._handled_presses.add(key)
                return True
        if self._input.app_mode == AppMode.OFF:
            return False
        if self._keep_technical_token(keyval, keycode, state):
            self._handled_presses.add(key)
            return True
        selecting_all = (state & SHORTCUT_MASK) == MOD.CONTROL_MASK and (keycode == 30 or keyval in SELECT_ALL_KEYS)
        if keyval in CURSOR_KEYS:
            self._expect_selection = bool(state & MOD.SHIFT_MASK)
        elif selecting_all:
            self._expect_selection = True
        if keyval not in MODIFIER_KEYS:
            self._clear_undo()
            # Команда редактора может не изменить текст. Сохраняем адрес только как
            # гипотезу для последующей независимой проверки по горячей клавише.
            if not (state & SHORTCUT_MASK) or keyval in CURSOR_KEYS or selecting_all:
                self._manual_span = None
                self._shortcut_context = None
            self._pending_manual = None
        if self._press(keyval, keycode, state):
            self._handled_presses.add(key)
            return True
        return False

    def _press(self, keyval: int, keycode: int, state: int) -> bool:
        if keyval in MODIFIER_KEYS:
            return False
        layout = self._technical_layout.original.layout if self._technical_layout else self._input.layout
        if layout is None:
            self._clear_word()
            return False
        if state & SHORTCUT_MASK:
            self._clear_word()
            return False

        character = IBus.keyval_to_unicode(keyval)
        if not character or not character.isprintable():
            if keyval in (IBus.KEY_Return, IBus.KEY_KP_Enter):
                # Передаём настоящее нажатие клиенту. Замена возможна, только если он вставил перевод строки.
                self._finish_text_word("\n", layout)
            if keyval in EDIT_KEYS:
                self._expect_selection = False
            self._clear_word()
            self._technical_context = False
            return False

        if not self._input.system_layouts and not self._ordinary_field:
            return False
        rendered = self._render_key(keyval, keycode, state, layout)
        if rendered.isspace() or rendered in TEXT_DELIMITERS:
            self._finish_text_word(rendered, layout)
        self._expect_selection = False
        if rendered.isspace():
            self._clear_word()
            self._technical_context = False
            return False
        if not self._ordinary_field or not self._input.automatic or not self._surrounding_supported:
            self._clear_word()
            if rendered == character:
                return False
        else:
            if self._word_layout != layout:
                self._clear_word()
                self._word_layout = layout
            if len(self._word) < MAX_TOKEN_LENGTH:
                self._word += rendered
                correction = self._corrector.correct_while_typing(self._word, layout, self._input.exceptions)
                self._candidate = (correction if correction.layout != layout
                                   and not self._input.has_spelling_prefix(self._word) else None)
            else:
                self._candidate = None

        self.commit_text(IBus.Text.new_from_string(rendered))
        return True

    def _render_key(self, keyval: int, keycode: int, state: int, layout: Layout) -> str:
        character = IBus.keyval_to_unicode(keyval)
        if self._input.system_layouts:
            return reconcile_system_key(
                character, layout, keycode, bool(state & MOD.SHIFT_MASK), bool(state & MOD.LOCK_MASK),
            )
        return render_key(character, layout)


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
        input_state.connect_applications()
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
        self._input.close_text_verifier()
        self._input.clear_exception()
        self._input.sound.close()
        if self._input.application_monitor:
            self._input.application_monitor.close()
            self._input.application_monitor = None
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
