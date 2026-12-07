"""Профили приложений и сочетание паузы из KWin в сеансе Plasma."""

import json
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from gi.repository import Gio, GLib

from . import APP_SLUG
from .settings import app_id

_SERVICE = "org.kde.KWin"
_SCRIPTING = "org.kde.kwin.Scripting"
_SCRIPT = f"{APP_SLUG}-applications"
_PATH = "/org/freedesktop/IBus/Ytsuken/KWin"
_INTERFACE = "org.freedesktop.IBus.Ytsuken.KWin"
_TIMEOUT_MS = 1000
_REPEAT_GAP_SECONDS = 0.25
_INTROSPECTION = f"""<node><interface name="{_INTERFACE}">
  <method name="ActiveApplication">
    <arg name="desktopFileName" type="s" direction="in"/>
    <arg name="resourceClass" type="s" direction="in"/>
    <arg name="pid" type="s" direction="in"/>
  </method>
  <method name="ToggleAutomatic"><arg name="action" type="s" direction="in"/></method>
</interface></node>"""
_SCRIPT_SOURCE = """
var active = null;
function publish() {
    callDBus(destination, path, iface, "ActiveApplication",
             active ? active.desktopFileName : "", active ? active.resourceClass : "", active ? String(active.pid) : "");
}
function activate(window) {
    if (active && active.desktopFileNameChanged) {
        active.desktopFileNameChanged.disconnect(publish);
        active.windowClassChanged.disconnect(publish);
    }
    active = window;
    if (active) {
        active.desktopFileNameChanged.connect(publish);
        active.windowClassChanged.connect(publish);
    }
    publish();
}
workspace.windowActivated.connect(activate);
activate(workspace.activeWindow);
if (pauseShortcut) {
    registerShortcut(pauseAction, "Йцукен — пауза автокоррекции", pauseShortcut, function (action) {
        action.autoRepeat = false;
        callDBus(destination, path, iface, "ToggleAutomatic", pauseAction);
    });
}
"""


def _pause_action_id(key: str) -> str:
    base = f"{APP_SLUG}-toggle-automatic"
    if key == "Ctrl+Alt+P":
        return base
    if key == "Ctrl+Alt+Shift+P":
        return base + "-alternate"
    return f"{base}-{sha256(key.encode()).hexdigest()[:12]}" if key else ""


class KdeApplications:
    def __init__(self, proxy: Gio.DBusProxy, on_change: Callable[[tuple[str, ...] | None, int | None], None],
                 pause_key: str, toggle_automatic: Callable[[], None]):
        self._proxy = proxy
        self._connection = proxy.get_connection()
        self._on_change = on_change
        self._pause_key = pause_key
        self._pause_action = _pause_action_id(pause_key)
        self._toggle_automatic = toggle_automatic
        self._repeat_until = 0.0
        self._repeat_watch = self._connection.signal_subscribe(
            "org.kde.kglobalaccel", "org.kde.kglobalaccel.Component", "globalShortcutRepeated",
            "/component/kwin", "kwin", Gio.DBusSignalFlags.NONE, self._shortcut_repeated,
        )
        self._interface = Gio.DBusNodeInfo.new_for_xml(_INTROSPECTION).interfaces[0]
        self._export = self._connection.register_object(_PATH, self._interface, self._receive, None, None)
        self._watch = proxy.connect("notify::g-name-owner", self._owner_changed)
        self._loaded = False
        if self._proxy.get_name_owner():
            self._start()

    @classmethod
    def connect(cls, on_change: Callable[[tuple[str, ...] | None, int | None], None], pause_key: str,
                toggle_automatic: Callable[[], None]) -> "KdeApplications | None":
        try:
            proxy = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION,
                Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES,
                None, _SERVICE, "/Scripting", _SCRIPTING, None,
            )
            return cls(proxy, on_change, pause_key, toggle_automatic)
        except GLib.Error:
            pass
        return None

    def _call(self, method: str, signature: str, *args):
        return self._proxy.call_sync(
            method, GLib.Variant(signature, args), Gio.DBusCallFlags.NONE, _TIMEOUT_MS, None,
        ).unpack()[0]

    def _start(self) -> None:
        try:
            if self._call("isScriptLoaded", "(s)", _SCRIPT):
                self._call("unloadScript", "(s)", _SCRIPT)
            with TemporaryDirectory(prefix=f"{APP_SLUG}-kwin-") as directory:
                script = Path(directory) / "applications.js"
                destination = json.dumps(self._connection.get_unique_name())
                pause_key, pause_action = map(json.dumps, (self._pause_key, self._pause_action))
                script.write_text(
                    f"var destination = {destination}, path = {_PATH!r}, iface = {_INTERFACE!r};\n"
                    f"var pauseShortcut = {pause_key}, pauseAction = {pause_action};\n" + _SCRIPT_SOURCE,
                    encoding="utf-8",
                )
                script_id = self._call("loadScript", "(ss)", str(script), _SCRIPT)
                if script_id < 0:
                    return
                self._loaded = True
                self._connection.call_sync(
                    self._proxy.get_name_owner(), f"/Scripting/Script{script_id}", "org.kde.kwin.Script",
                    "run", None, None, Gio.DBusCallFlags.NONE, _TIMEOUT_MS, None,
                )
        except (GLib.Error, OSError):
            self._unload()

    def _owner_changed(self, *_args) -> None:
        self._loaded = False
        self._repeat_until = 0.0
        self._on_change(None, None)
        if self._proxy.get_name_owner():
            self._start()

    def set_pause_key(self, key: str) -> None:
        if key == self._pause_key:
            return
        self._pause_key = key
        self._pause_action = _pause_action_id(key)
        self._repeat_until = 0.0
        if self._proxy.get_name_owner():
            self._start()

    def _receive(self, _connection, sender, _path, _interface, method, parameters, invocation) -> None:
        if sender != self._proxy.get_name_owner():
            invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "Expected KWin as sender")
            return
        if method == "ToggleAutomatic":
            action, = parameters.unpack()
            if self._pause_action and action == self._pause_action:
                now = monotonic()
                if now < self._repeat_until:
                    self._repeat_until = now + _REPEAT_GAP_SECONDS
                else:
                    self._toggle_automatic()
        else:
            desktop, window_class, pid = parameters.unpack()
            identifiers = dict.fromkeys(filter(None, (app_id(desktop), app_id(window_class))))
            self._on_change(tuple(identifiers), int(pid) if pid.isascii() and pid.isdecimal() and len(pid) <= 10 else None)
        invocation.return_value(None)

    def _shortcut_repeated(self, _connection, _sender, _path, _interface, _signal, parameters) -> None:
        _, action, _ = parameters.unpack()
        if self._pause_action and action == self._pause_action:
            # Вложенный X11 может присылать часть повторов как новые нажатия.
            self._repeat_until = monotonic() + _REPEAT_GAP_SECONDS

    def _unload(self) -> None:
        if self._loaded and self._proxy.get_name_owner():
            try:
                self._call("unloadScript", "(s)", _SCRIPT)
            except GLib.Error:
                pass
        self._loaded = False

    def close(self) -> None:
        self._proxy.disconnect(self._watch)
        self._connection.signal_unsubscribe(self._repeat_watch)
        self._connection.unregister_object(self._export)
        self._unload()
