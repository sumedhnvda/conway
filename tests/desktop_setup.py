"""Run under a test display with PYTHONPATH=. dbus-run-session -- python3 tests/desktop_setup.py."""
import os
import tempfile
from unittest.mock import patch

from conway.bridge import Device
from conway.desktop import Desktop, GLib, Gtk


def find_label(parent, name):
    if isinstance(parent, Gtk.Label) and parent.get_label() == name:
        return parent
    for child in parent:
        match = find_label(child, name)
        if match is not None:
            return match


def click(window, name, root=None):
    widget = find_label(root or window.content, name)
    assert widget, name
    while not isinstance(widget, Gtk.Button):
        widget = widget.get_parent()
    widget.emit("clicked")


def check_setup():
    app = Gtk.Application(application_id="io.conway.Mirror.Test")
    app.register()
    with tempfile.TemporaryDirectory() as cfg, patch.dict(os.environ, XDG_CONFIG_HOME=cfg), patch.object(
        Desktop, "poll", return_value=False
    ):
        window = Desktop(app)
        phone = Device("test", "device", "Test phone")
        window.phones = [phone]
        window.render_phones()
        assert window.hero_title.get_text() == "Ready to mirror"
        # First-time spotlight tour shows automatically once for a new device
        window.update_status(phone, ("80%", 20, "HW-SERIAL-1"), None)
        assert window.tour_layer is not None
        click(window, "Next", root=window.tour_layer)
        assert window.tour_index == 1
        click(window, "Skip", root=window.tour_layer)
        assert window.tour_layer is None
        # Reconnecting the same device never re-triggers the tour
        window.update_status(phone, ("79%", 22, "HW-SERIAL-1"), None)
        assert window.tour_layer is None
        click(window, "Pair via Wi-Fi")
        assert window.invite and window.page == "qr"
        first = window.invite
        click(window, "Find Developer options")
        assert window.invite == first
        window.expires = 0
        loop = GLib.MainLoop()
        GLib.timeout_add(650, loop.quit)
        loop.run()
        assert not window.invite and window.timer.get_text() == "Code expired"
        click(window, "New QR code")
        assert window.invite and window.invite != first
        click(window, "Use pairing code")
        assert window.invite is None and window.page == "code"
        click(window, "Back to QR code")
        assert window.invite and window.page == "qr"
        click(window, "Back")
        assert window.page == "home" and window.invite is None
        with patch("conway.desktop.qr.raster", side_effect=OSError):
            window.wifi()
            assert window.page == "code" and window.invite is None
        window.close_requested()
        window.destroy()
    print("Desktop help, QR expiry, new invitation and manual fallback passed.")


if __name__ == "__main__":
    check_setup()
