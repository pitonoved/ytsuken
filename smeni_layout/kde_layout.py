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
        self._selection: tuple[int, Gio.Cancellable] | None = None
        self._refresh()
        self._handler = proxy.connect("g-signal", self._signal)
        self._owner_handler = proxy.connect("notify::g-name-owner", self._owner_changed)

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
            if self._selection and self._selection[0] != self._index:
                self._cancel_selection()
        elif name == "layoutListChanged":
            self._cancel_selection()
            self._refresh()
        else:
            return
        self._on_change(self.current)

    def select(self, layout: Layout) -> bool:
        if self._selection:
            return self._layouts[self._selection[0]] == layout
        if layout == self.current:
            return True
        try:
            index = self._layouts.index(layout)
        except ValueError:
            return False
        cancellable = Gio.Cancellable()
        self._selection = index, cancellable
        self._proxy.call("setLayout", GLib.Variant("(u)", (index,)), Gio.DBusCallFlags.NONE,
                         _TIMEOUT_MS, cancellable, self._selected, cancellable)
        return True

    def _selected(self, proxy: Gio.DBusProxy, result: Gio.AsyncResult, cancellable: Gio.Cancellable) -> None:
        try:
            selected = proxy.call_finish(result).unpack()[0]
        except GLib.Error:
            selected = False
        if self._selection is None or self._selection[1] is not cancellable:
            return
        index, _ = self._selection
        self._selection = None
        if selected:
            self._index = index
        self._on_change(self.current)

    def _cancel_selection(self) -> None:
        if self._selection:
            _, cancellable = self._selection
            self._selection = None
            cancellable.cancel()

    def _owner_changed(self, *_args) -> None:
        self._cancel_selection()
        self._layouts = ()
        self._index = -1
        if self._proxy.get_name_owner():
            self._refresh()
        self._on_change(self.current)

    def close(self) -> None:
        self._cancel_selection()
        self._proxy.disconnect(self._handler)
        self._proxy.disconnect(self._owner_handler)
