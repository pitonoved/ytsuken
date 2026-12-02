"""Чтение и переключение активной раскладки через KDE."""

from collections.abc import Callable

from gi.repository import Gio, GLib

from .core import Layout

_LAYOUT_NAMES = {"us": Layout.EN, "ru": Layout.RU}
_TIMEOUT_MS = 500


class KdeLayouts:
    def __init__(self, proxy: Gio.DBusProxy, on_change: Callable[[Layout | None], None]):
        self._proxy = proxy
        self._on_change = on_change
        self._layouts: tuple[Layout | None, ...] = ()
        self._index = -1
        self._refresh()
        self._handler = proxy.connect("g-signal", self._signal)

    @classmethod
    def connect(cls, on_change: Callable[[Layout | None], None]) -> "KdeLayouts | None":
        try:
            proxy = Gio.DBusProxy.new_for_bus_sync(
                Gio.BusType.SESSION,
                Gio.DBusProxyFlags.DO_NOT_AUTO_START | Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES,
                None, "org.kde.keyboard", "/Layouts", "org.kde.KeyboardLayouts", None,
            )
        except GLib.Error:
            return None
        if not proxy.get_name_owner():
            return None
        layouts = cls(proxy, on_change)
        if not set(Layout) <= set(layouts._layouts):
            layouts.close()
            return None
        return layouts

    @property
    def current(self) -> Layout | None:
        return self._layouts[self._index] if 0 <= self._index < len(self._layouts) else None

    def _call(self, method: str, parameters: GLib.Variant | None = None):
        return self._proxy.call_sync(method, parameters, Gio.DBusCallFlags.NONE, _TIMEOUT_MS, None).unpack()[0]

    def _refresh(self) -> None:
        try:
            rows = self._call("getLayoutsList")
            index = self._call("getLayout")
        except GLib.Error:
            self._layouts = ()
            self._index = -1
            return
        self._layouts = tuple(_LAYOUT_NAMES.get(short_name) for short_name, _, _ in rows)
        self._index = index

    def _signal(self, _proxy, _sender, name: str, parameters: GLib.Variant) -> None:
        if name == "layoutChanged":
            self._index = parameters.unpack()[0]
        elif name == "layoutListChanged":
            self._refresh()
        else:
            return
        self._on_change(self.current)

    def select(self, layout: Layout) -> bool:
        if layout == self.current:
            return True
        try:
            index = self._layouts.index(layout)
            selected = self._call("setLayout", GLib.Variant("(u)", (index,)))
        except (ValueError, GLib.Error):
            return False
        if selected:
            self._index = index
        return selected

    def close(self) -> None:
        self._proxy.disconnect(self._handler)
