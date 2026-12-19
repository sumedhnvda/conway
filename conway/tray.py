"""StatusNotifierItem on desktops with a session tray watcher."""

from functools import lru_cache
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gio, GLib

WATCHER = "org.kde.StatusNotifierWatcher"
ITEM = "org.kde.StatusNotifierItem"
MENU = "com.canonical.dbusmenu"
XML = """<node>
<interface name="org.kde.StatusNotifierItem">
<property name="Category" type="s" access="read"/>
<property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/>
<property name="Status" type="s" access="read"/>
<property name="IconPixmap" type="a(iiay)" access="read"/>
<property name="IconName" type="s" access="read"/>
<property name="ItemIsMenu" type="b" access="read"/>
<property name="Menu" type="o" access="read"/>
<method name="Activate"><arg type="i"/><arg type="i"/></method>
<method name="SecondaryActivate"><arg type="i"/><arg type="i"/></method>
<method name="ContextMenu"><arg type="i"/><arg type="i"/></method>
</interface>
<interface name="com.canonical.dbusmenu">
<property name="Version" type="u" access="read"/>
<property name="TextDirection" type="s" access="read"/>
<property name="Status" type="s" access="read"/>
<method name="GetLayout"><arg type="i"/><arg type="i"/><arg type="as"/><arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/></method>
<method name="Event"><arg type="i"/><arg type="s"/><arg type="v"/><arg type="u"/></method>
<method name="AboutToShow"><arg type="i"/><arg type="b" direction="out"/></method>
</interface>
</node>"""
V = GLib.Variant


def rgba_to_argb(raw, width, height, rowstride=None):
    """Convert tightly or rowstride-padded RGBA bytes to packed network-order ARGB32."""
    row_bytes = width * 4
    stride = row_bytes if rowstride is None else rowstride
    if width < 0 or height < 0 or stride < row_bytes:
        raise ValueError("Invalid pixbuf geometry")
    if height == 0 or width == 0:
        return b""
    expected = (height - 1) * stride + row_bytes
    if len(raw) < expected:
        raise ValueError("Truncated RGBA buffer")
    if stride != row_bytes:
        raw = b"".join(raw[y * stride : y * stride + row_bytes] for y in range(height))
    elif len(raw) != height * row_bytes:
        raw = raw[: height * row_bytes]
    argb = bytearray(height * row_bytes)
    argb[0::4] = raw[3::4]
    argb[1::4] = raw[0::4]
    argb[2::4] = raw[1::4]
    argb[3::4] = raw[2::4]
    return bytes(argb)


@lru_cache(maxsize=1)
def icon_pixmap():
    """Tray hosts without the installed icon theme can use network-order ARGB."""
    path = Path(__file__).parent / "assets/scrcpy.png"
    try:
        base = GdkPixbuf.Pixbuf.new_from_file(str(path))
    except GLib.Error:
        return V("a(iiay)", [])
    if not base.get_has_alpha():
        base = base.add_alpha(False, 0, 0, 0)
    items = []
    for size in (22, 32, 48):
        pix = base.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)
        if pix is None:
            continue
        w, h = pix.get_width(), pix.get_height()
        items.append((w, h, rgba_to_argb(pix.get_pixels(), w, h, pix.get_rowstride())))
    return V("a(iiay)", items)


class Tray:
    def __init__(self, window):
        self.window = window
        self.ready = False
        self.objects = []
        self.watch = Gio.bus_watch_name(
            Gio.BusType.SESSION, WATCHER, Gio.BusNameWatcherFlags.NONE, self.appeared, self.vanished
        )

    def appeared(self, bus, name, owner):
        self.bus = bus
        info = Gio.DBusNodeInfo.new_for_xml(XML)
        if not self.objects:
            for interface, path in [(ITEM, "/StatusNotifierItem"), (MENU, "/Menu")]:
                self.objects.append(
                    bus.register_object(path, info.lookup_interface(interface), self.call, self.prop, None)
                )
        bus.call(
            name,
            "/StatusNotifierWatcher",
            WATCHER,
            "RegisterStatusNotifierItem",
            V("(s)", ("/StatusNotifierItem",)),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
            self.registered,
        )

    def registered(self, bus, result):
        try:
            bus.call_finish(result)
        except GLib.Error:
            return
        self.ready = True
        self.window.hide_button.set_visible(True)

    def vanished(self, *args):
        if self.ready and not self.window.get_visible() and not self.window.closed:
            self.window.present()
        self.ready = False
        self.window.hide_button.set_visible(False)

    def prop(self, bus, sender, path, interface, name):
        if name == "IconPixmap":
            return icon_pixmap()
        return {
            "Category": V("s", "ApplicationStatus"),
            "Id": V("s", "conway"),
            "Title": V("s", "Conway"),
            "Status": V("s", "Active" if interface == ITEM else "normal"),
            "IconName": V("s", "io.conway.Mirror"),
            "ItemIsMenu": V("b", False),
            "Menu": V("o", "/Menu"),
            "Version": V("u", 3),
            "TextDirection": V("s", "ltr"),
        }.get(name)

    def call(self, bus, sender, path, interface, method, params, inv):
        if method == "GetLayout":
            children = [
                V("(ia{sv}av)", (i, {"label": V("s", label), "enabled": V("b", True)}, []))
                for i, label in [(1, "Open Conway"), (2, "Quit Conway")]
            ]
            inv.return_value(
                V("(u(ia{sv}av))", (1, (0, {"children-display": V("s", "submenu")}, children)))
            )
        elif method == "AboutToShow":
            inv.return_value(V("(b)", (False,)))
        else:
            inv.return_value(None)
            if method == "Event":
                index, kind, *_ = params.unpack()
                if kind != "clicked":
                    return
                if index == 2:
                    self.window.close()
                    return
            self.window.present()

    def close(self):
        if self.watch:
            Gio.bus_unwatch_name(self.watch)
            self.watch = 0
        for obj in self.objects:
            self.bus.unregister_object(obj)
        self.objects.clear()
