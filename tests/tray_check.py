"""Run with PYTHONPATH=. dbus-run-session -- python3 tests/tray_check.py."""

from gi.repository import Gio, GLib

from conway.tray import ITEM, MENU, WATCHER, Tray


class Window:
    closed = False
    visible = False

    def set_visible(self, v):
        self.visible = v

    def present(self):
        self.activated = True

    def get_visible(self):
        return self.visible


win = Window()
win.hide_button = win
loop = GLib.MainLoop()
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
node = Gio.DBusNodeInfo.new_for_xml(
    '<node><interface name="org.kde.StatusNotifierWatcher"><method name="RegisterStatusNotifierItem"><arg type="s"/></method></interface></node>'
)
checks = []


def call(bus, sender, path, interface, method, params, inv):
    checks.append(params.unpack()[0])
    inv.return_value(None)

    def verify():
        def query(path, iface, method, args):
            def callback(c, res):
                answer = c.call_finish(res)
                checks.append(answer.unpack())

            bus.call(sender, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 2000, None, callback)

        query("/Menu", MENU, "GetLayout", GLib.Variant("(iias)", (0, -1, [])))
        query("/StatusNotifierItem", ITEM, "Activate", GLib.Variant("(ii)", (1, 0)))
        query(
            "/StatusNotifierItem", "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (ITEM,))
        )

    GLib.timeout_add(120, verify)


bus.register_object("/StatusNotifierWatcher", node.interfaces[0], call, None, None)
Gio.bus_own_name_on_connection(bus, WATCHER, Gio.BusNameOwnerFlags.NONE, None, None)
tray = Tray(win)
GLib.timeout_add(850, loop.quit)
loop.run()
properties = next(answer[0] for answer in checks if answer and isinstance(answer[0], dict) and "IconPixmap" in answer[0])
assert properties["IconName"] == "io.conway.Mirror"
assert all(len(data) == w * h * 4 for w, h, data in properties["IconPixmap"])
assert tray.ready and win.activated and len(checks) == 4
tray.close()
