"""Необязательные звуки из системной темы Linux."""

import ctypes
from concurrent.futures import Future, ThreadPoolExecutor
from configparser import ConfigParser, Error
from enum import StrEnum

from . import APP_NAME, ENGINE_NAME
from .settings import settings_path


class SoundEvent(StrEnum):
    LAYOUT = "bell"
    TEXT = "dialog-information"


_FALLBACK_EVENTS = {SoundEvent.LAYOUT: b"message", SoundEvent.TEXT: b"complete"}


def _system_sound_theme() -> bytes:
    config = ConfigParser(interpolation=None, strict=False)
    try:
        config.read(settings_path().parents[1] / "kdeglobals", encoding="utf-8")
        return config.get("Sounds", "Theme", fallback="").encode("utf-8")
    except (OSError, ValueError, Error):
        return b""


class SoundFeedback:
    def __init__(self) -> None:
        self._executor: ThreadPoolExecutor | None = None
        self._pending: dict[SoundEvent, Future] = {}
        self._library: ctypes.CDLL | None = None
        self._context = ctypes.c_void_p()
        self._theme = b""
        self._unavailable = False

    def play(self, event: SoundEvent) -> None:
        pending = self._pending.get(event)
        if self._unavailable or (pending and not pending.done()):
            return
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="smeni-sound")
        self._pending[event] = self._executor.submit(self._play, event)

    def _play(self, event: SoundEvent) -> None:
        if self._unavailable:
            return
        if self._library is None:
            try:
                library = ctypes.CDLL("libcanberra.so.0")
            except OSError:
                self._unavailable = True
                return
            library.ca_context_create.argtypes = (ctypes.POINTER(ctypes.c_void_p),)
            library.ca_context_change_props.argtypes = (ctypes.c_void_p,)
            library.ca_context_play.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            library.ca_context_destroy.argtypes = (ctypes.c_void_p,)
            if library.ca_context_create(ctypes.byref(self._context)) < 0:
                return
            library.ca_context_change_props(
                self._context, b"application.name", APP_NAME.encode(), b"application.id", ENGINE_NAME.encode(), None,
            )
            self._theme = _system_sound_theme()
            self._library = library

        play = self._library.ca_context_play
        if self._theme and play(
            self._context, 0, b"event.id", event.encode("ascii"), b"canberra.xdg-theme.name", self._theme, None,
        ) >= 0:
            return
        if play(
            self._context, 0, b"event.id", _FALLBACK_EVENTS[event], b"canberra.xdg-theme.name", b"freedesktop", None,
        ) < 0:
            self._destroy()

    def close(self) -> None:
        self._unavailable = True
        if self._executor:
            self._executor.submit(self._destroy)
            self._executor.shutdown(wait=False)
            self._executor = None

    def _destroy(self) -> None:
        if self._library:
            self._library.ca_context_destroy(self._context)
            self._library = None
            self._context = ctypes.c_void_p()
