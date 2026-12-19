"""GTK 4 desktop. ADB operations run off the UI thread."""

import hashlib
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango

from . import qr
from .bridge import (
    KEYS,
    PROFILES,
    ROOT,
    SHADE_ACTIONS,
    Bridge,
    Invitation,
    Preferences,
    Problem,
    address,
    mark_tour_seen,
    pairing_code,
    tour_seen,
)
from .tools import adapt_profile, output_path, quality
from .tray import Tray

ASSETS = ROOT / "conway/assets"
CENTER = Gtk.Align.CENTER


def styled(widget, styles):
    for style in styles.split():
        widget.add_css_class(style)
    return widget


def expand(widget):
    widget.set_hexpand(True)
    return widget


def box(*items, gap=10, vertical=False, css=""):
    layout = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, spacing=gap
    )
    for item in items:
        layout.append(item)
    return styled(layout, css)


def column(*items, **kwargs):
    return box(*items, vertical=True, **kwargs)


def label(text, css="", wrap=False, shorten=False):
    item = Gtk.Label(label=text, xalign=0)
    if wrap:
        item.set_wrap(True)
        item.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        item.set_max_width_chars(48)
    if shorten:
        item.set_ellipsize(Pango.EllipsizeMode.END)
        item.set_max_width_chars(36)
        item.set_tooltip_text(text)
    return styled(item, css)


def icon(name, size=17):
    return Gtk.Image(icon_name=name + "-symbolic", pixel_size=size)


def button(text, callback, css="", symbol=None):
    item = Gtk.Button(valign=CENTER)
    if symbol and text:
        item.set_child(box(icon(symbol), label(text), gap=8))
    elif symbol:
        item.set_child(icon(symbol))
    else:
        item.set_label(text)
    item.set_cursor_from_name("pointer")
    item.connect("clicked", lambda _: callback())
    return styled(item, css)


def step(n, title, detail):
    number = label(str(n), "number")
    number.set_xalign(0.5)
    number.set_valign(Gtk.Align.START)
    return box(number, expand(column(label(title, "strong"), label(detail, "muted", True), gap=4)), gap=13)


ALL_SHORTCUTS = (
    ("Open notifications", "Alt + N", "Pull down the notification shade (or drag down from the top edge)."),
    ("Close notifications", "Alt + Shift + N", "Collapse the notification shade (or press Alt + B)."),
    ("Recent apps / close apps", "Alt + S", "Open the app switcher, then drag an app card upward to close it."),
    ("Home / Back", "Alt + H  /  Alt + B", "Middle-click goes Home; right-click goes Back."),
    ("Copy / Paste (2-way)", "Ctrl + C  /  Ctrl + V", "Copy on Linux and paste in phone, or copy on phone and paste on Linux (Alt + Shift + V types text)."),
    ("Volume up / down", "Alt + ↑  /  Alt + ↓", "Adjust phone volume from your keyboard."),
    ("Phone screen off / on", "Alt + O  /  Alt + Shift + O", "Keep your phone display dark while mirroring, or wake it anytime."),
    ("Fullscreen / Rotate", "Alt + F  /  Alt + R", "F11 also toggles fullscreen; Alt + P locks or wakes power."),
    ("Scroll & Pinch-zoom", "Wheel  /  Ctrl + drag", "Click and drag to swipe; Ctrl + drag pinches to zoom."),
)

TOUR_STEPS = (
    (
        "Mirror vs Record & Laptop Audio",
        "Mirror opens a live window of your phone. Record opens the same window and saves an .mkv video to ~/Videos/Conway.\n\nPhone audio plays on your laptop by default (and mutes your phone). Turn it off anytime in Settings.",
        "Alt + F  Fullscreen",
        None,
    ),
    (
        "Pull down & close notifications",
        "Press Alt + N inside the mirror window to open your notification bar, and Alt + Shift + N to close it — or drag down from the top edge of the phone.",
        "Alt + N  /  Alt + Shift + N",
        ("Try: Open notifications", "shade", "Notifications"),
    ),
    (
        "Switch & close background apps",
        "Press Alt + S (or click Recents) to see all running background apps. Click and drag any app card upward to close it.",
        "Alt + S  Recent apps",
        ("Try: Open Recent apps", "key", "Recents"),
    ),
    (
        "Navigation & two-way copy-paste",
        "Use Alt + H (or middle-click) for Home, Alt + B (or right-click) for Back, Alt + ↑ / ↓ for Volume, and Ctrl + C / Ctrl + V to copy and paste between your laptop and phone.",
        "Ctrl + C  /  Ctrl + V  ·  Alt + H",
        None,
    ),
    (
        "Control your phone with the screen off",
        "Conway keeps your physical phone display dark while you mirror. Press Alt + Shift + O in the mirror window to light it back up, or Alt + O to darken it again.",
        "Alt + O  /  Alt + Shift + O",
        None,
    ),
)


def shortcuts():
    row = box(gap=7)
    for action, keys in [
        ("Home", "Alt + H"),
        ("Back", "Alt + B"),
        ("Apps", "Alt + S"),
        ("Notifications", "Alt + N"),
        ("Fullscreen", "Alt + F"),
    ]:
        pair = box(label(action, "detail"), label(keys, "key"), gap=7)
        pair.set_halign(Gtk.Align.END)
        row.append(expand(pair))
    return row


def shortcut_cheatsheet():
    sheet = column(gap=8, css="shortcut-grid")
    for action, keys, detail in ALL_SHORTCUTS:
        sheet.append(
            box(
                expand(column(label(action, "strong"), label(detail, "detail", True), gap=2)),
                label(keys, "key"),
                gap=12,
            )
        )
    return sheet


@dataclass
class Session:
    process: subprocess.Popen
    phone: object
    profile: str
    app: object = None
    recording: object = None
    adaptive: bool = False
    control: bool = True
    stopping: bool = False
    restart: str = ""
    samples: list = dataclass_field(default_factory=list)


def folder(kind):
    default = {
        GLib.UserDirectory.DIRECTORY_VIDEOS: "Videos",
        GLib.UserDirectory.DIRECTORY_DOWNLOAD: "Downloads",
        GLib.UserDirectory.DIRECTORY_PICTURES: "Pictures",
    }[kind]
    return Path(GLib.get_user_special_dir(kind) or Path.home() / default) / "Conway"


class Desktop(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Conway", default_width=922, default_height=710)
        self.add_css_class("conway")
        self.set_icon_name("io.conway.Mirror")
        self.bridge = Bridge()
        self.prefs = Preferences.load()
        self.page = ""
        self.phones = None
        self.invite = None
        self.sessions = {}
        self.stats = {}
        self.identities = {}
        self.hints = {}
        self.last_check = 0
        self.seen = {}
        self.inbox = {}
        self.reading = set()
        self.last_history = {}
        self.online_services = set()
        self.alert_phone = None
        self.alert_list = None
        self.tour_layer = None
        self.tour_index = 0
        self.tour_phone = None
        self.tour_keys = ()
        self.busy = self.polling = self.closed = False
        self.generation = 0
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="conway-io")

        header = Gtk.HeaderBar()
        header.set_title_widget(Gtk.Box())
        header.pack_start(
            box(Gtk.Image(file=str(ASSETS / "scrcpy.png"), pixel_size=36), label("Conway", "brand"), gap=10)
        )
        self.menu = box(
            button("Guide", self.guide, "flat", "help-about"),
            button("Settings", self.settings, "flat", "emblem-system"),
            gap=4,
        )
        self.hide_button = button("To tray", self.hide, "flat", "go-down")
        self.hide_button.set_visible(False)
        self.menu.prepend(self.hide_button)
        header.pack_end(self.menu)
        self.tray = Tray(self)
        action = Gio.SimpleAction.new("inbox", GLib.VariantType.new("s"))
        action.connect("activate", self.open_alert)
        app.add_action(action)
        self.set_titlebar(header)
        self.content = column(gap=18)
        self.notice = label("", wrap=True)
        self.notice.set_max_width_chars(100)
        self.body = column(self.notice, self.content, gap=14, css="body")
        viewport = Gtk.ScrolledWindow()
        viewport.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        viewport.set_child(self.body)
        self.overlay = Gtk.Overlay()
        self.overlay.set_child(viewport)
        self.set_child(self.overlay)
        self.viewport = viewport
        self.set_size_request(550, 360)
        self.compact = False
        viewport.get_hadjustment().connect("notify::page-size", self.resize_content)
        self.connect("close-request", self.close_requested)
        self.home()
        GLib.timeout_add(1700, self.poll)

    def close_requested(self, *_):
        self.closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        for serial in list(self.inbox):
            self.clear_alerts(serial)
        self.tray.close()
        for session in list(self.sessions.values()):
            self.stop(session)
        return False

    def message(self, text="", error=False):
        self.notice.set_text(text)
        self.notice.set_css_classes(["issue" if error else "notice"])
        self.notice.set_visible(bool(text))
        if text:
            self.viewport.get_vadjustment().set_value(0)

    def change(self, page, title=None):
        self.replies = {}
        self.alert_list = None
        self.generation += 1
        self.page, self.invite = page, None
        self.message()
        while self.content.get_first_child():
            self.content.remove(self.content.get_first_child())
        self.menu.set_visible(page == "home")
        self.viewport.get_vadjustment().set_value(0)
        self.viewport.get_hadjustment().set_value(0)
        if title:
            self.content.append(
                box(button("Back", self.home, "flat", "go-previous"), label(title, "heading"), gap=14)
            )

    def resize_content(self, adjustment, *_):
        page_size = adjustment.get_page_size()
        if page_size <= 0:
            return
        compact = page_size < 830
        if self.compact == compact:
            return
        self.compact = compact
        if self.page == "home":
            self.render_phones()
        elif self.page == "qr":
            self.arrange_qr()

    def home(self):
        self.change("home")

        self.hero_status = label("", "eyebrow")
        self.hero_title = label("", "title", True)
        self.hero_text = label("", "muted", True)
        self.pair_button = button("Pair via Wi-Fi", self.wifi, "primary", "network-wireless")
        intro = column(
            self.hero_status,
            self.hero_title,
            self.hero_text,
            box(
                self.pair_button,
                button("USB setup", self.usb, "", "drive-harddisk-usb"),
            ),
            gap=14,
            css="hero-copy",
        )
        intro.set_valign(CENTER)
        art = Gtk.Picture.new_for_filename(str(ASSETS / "mirror.svg"))
        art.set_size_request(210, 190)
        art.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.hero = box(expand(intro), art, gap=8, css="hero")
        self.art = art
        self.content.append(self.hero)
        self.add_phone = box(
            expand(label("Local connections", "heading")),
            button("Pair via Wi-Fi", self.wifi, "", "network-wireless"),
            button("USB setup", self.usb),
        )
        self.content.append(self.add_phone)
        self.running = column(gap=12)
        self.content.append(self.running)
        self.render_sessions()
        self.rows = column(gap=12)
        self.content.append(
            column(
                box(
                    expand(label("Devices", "heading")),
                    button("Local address", self.manual, "linker", "list-add"),
                    button("Refresh", self.refresh, "flat", "view-refresh"),
                    gap=6,
                ),
                self.rows,
                gap=15,
                css="panel",
            )
        )
        self.shortcut_title = label("Shortcuts", "strong")
        self.shortcut_more = shortcut_cheatsheet()
        self.shortcut_more.set_visible(False)
        more_btn = button(
            "All shortcuts",
            lambda: self.shortcut_more.set_visible(not self.shortcut_more.get_visible()),
            "flat",
        )
        tour_btn = button("Quick tour", lambda: self.show_tour(self.primary_phone()), "flat")
        self.shortcut_panel = column(
            box(self.shortcut_title, expand(shortcuts()), more_btn, tour_btn, gap=12),
            self.shortcut_more,
            gap=12,
            css="panel",
        )
        self.content.append(self.shortcut_panel)
        self.content.append(
            box(
                icon("changes-prevent", 15),
                label("Local connection  ·  No account or cloud service needed", "detail", True),
            )
        )
        self.render_phones()
        self.poll()

    def render_phones(self):
        self.hints = {}
        self.add_phone.set_visible(bool(self.sessions))
        self.hero.set_visible(not self.sessions)
        self.art.set_visible(not self.compact)
        self.hero.get_first_child().set_margin_end(26 if self.compact else 0)
        self.shortcut_title.set_visible(not self.compact)
        ready = sum(d.state == "device" for d in self.phones or [])
        self.shortcut_panel.set_visible(bool(ready or self.sessions))
        self.hero_status.set_text("CONNECTED" if ready else "ANDROID   /   LINUX")
        self.hero_title.set_text("Ready to mirror" if ready else "Connect your phone")
        self.hero_text.set_text(
            "Choose Mirror below to control your phone, or open an app in its own window."
            if ready else "Join the same Wi-Fi or use a USB data cable to control Android from your laptop."
        )
        self.pair_button.set_css_classes([] if ready else ["primary"])
        while self.rows.get_first_child():
            self.rows.remove(self.rows.get_first_child())
        if not self.phones:
            tile = styled(icon("phone", 24), "tile")
            tile.set_valign(CENTER)
            self.rows.append(
                box(
                    tile,
                    expand(
                        column(
                            label("Waiting for a phone", "strong"),
                            label(
                                "Already paired? Turn Wireless debugging back on. If your phone stays hidden, try Local address.",
                                "detail",
                                True,
                            ),
                            gap=5,
                        )
                    ),
                    gap=14,
                )
            )
        for i, phone in enumerate(self.phones or []):
            if i:
                self.rows.append(Gtk.Separator())
            tile = styled(icon("phone", 23), "tile")
            tile.set_valign(CENTER)
            info = column(
                label(phone.model, "strong", shorten=True),
                label(phone.hint, "detail", shorten=True),
                gap=5,
            )
            actions = box(gap=6)
            row = box(box(tile, expand(info), gap=12), actions, vertical=self.compact, gap=14)
            if phone.state == "device":
                hint = label(self.stats_text(phone), "detail", shorten=True)
                self.hints[phone.serial] = hint
                info.append(hint)
                for title, callback, image in (
                    ("Apps", self.apps, "view-grid"),
                    ("Files", self.files, "folder"),
                    ("Alerts", self.alerts, "mail-unread"),
                ):
                    actions.append(button(title, lambda d=phone, f=callback: f(d), "flat", None if self.compact else image))
                if not self.screen(phone):
                    mirror_btn = button("Mirror", lambda d=phone: self.start(d), "primary", "media-playback-start")
                    mirror_btn.set_tooltip_text("Open a live interactive window of your phone")
                    record_btn = button("Record", lambda d=phone: self.record(d))
                    record_btn.set_tooltip_text("Mirror your phone and save an .mkv video to ~/Videos/Conway")
                    actions.append(mirror_btn)
                    actions.append(record_btn)
                disc_btn = button("Disconnect", lambda d=phone: self.disconnect(d), "flat", "network-offline")
                disc_btn.set_tooltip_text("Disconnect this phone, stop mirroring and turn off alert sharing")
                actions.append(disc_btn)
            else:
                actions.append(button("Setup help", self.guide))
                if phone.link == "Wireless":
                    actions.append(button("Remove", lambda d=phone: self.disconnect(d), "flat"))
            self.rows.append(row)
        for service, model in self.last_history.items():
            if service not in self.online_services:
                self.rows.append(
                    box(
                        expand(label(model + "  ·  Waiting for Wi-Fi", "muted", shorten=True)),
                        button("Remove from list", lambda key=service: self.forget(key), "flat"),
                    )
                )

    def forget(self, key):
        self.bridge.remember(key, None)
        self.last_history.pop(key, None)
        self.render_phones()
        self.message(
            "Removed from Conway. Forget this laptop in Wireless debugging to revoke Android access."
        )

    def disconnect(self, phone):
        for session in list(self.sessions.values()):
            if session.phone == phone:
                self.stop(session)
        self.clear_alerts(phone.serial)
        key = self.identity(phone)
        if key:
            devices = set(self.prefs.alert_devices.split())
            if key in devices:
                devices.discard(key)
                self.prefs.alert_devices = " ".join(sorted(devices))
                try:
                    self.prefs.save()
                except OSError:
                    pass
        self.message(f"Disconnecting {phone.model}…")

        def done(_, error):
            if self.closed:
                return
            if error:
                self.message(error, True)
                return
            self.poll()
            if phone.link == "USB":
                self.message(
                    f"Disconnected {phone.model} in Conway and stopped sharing. Unplug the USB cable to end USB debugging."
                )
            else:
                self.message(
                    f"Disconnected {phone.model} and stopped sharing. To revoke pairing permanently, forget this laptop in Wireless debugging on your phone."
                )

        self.worker(lambda: self.bridge.disconnect(phone, forget=True), done)

    def refresh(self):
        self.message()
        self.poll()

    def worker(self, task, complete):
        if self.closed:
            return

        def run():
            if self.closed:
                return
            try:
                result, error = task(), None
            except (Problem, OSError) as exc:
                result, error = None, str(exc)
            GLib.idle_add(complete, result, error)

        try:
            self._pool.submit(run)
        except RuntimeError:
            pass

    def poll(self):
        if self.closed:
            return False
        if self.busy or self.polling:
            return True
        self.polling = True
        invite = self.invite
        reconnect = self.prefs.reconnect

        def scan():
            return self.bridge.poll_state(invite=invite, reconnect=reconnect)

        def done(result, error):
            self.polling = False
            if self.closed or self.busy:
                return
            if error:
                self.message(error, True)
                return
            phones, history, visible, match = result
            if match and invite == self.invite and time.monotonic() < self.expires:
                self.submit(match, invite.secret)
            changed = (
                self.phones != phones or history != self.last_history or visible != self.online_services
            )
            previous = set(self.phones or [])
            self.phones, self.last_history, self.online_services = phones, history, visible
            live = [d for d in phones if d.state == "device"]
            if changed:
                for phone in live:
                    if phone not in previous and phone.link in {"USB", "Wireless"}:
                        self.worker(lambda d=phone: self.bridge.notify_setup(d), lambda *_: None)
                self.identities = {k: v for k, v in self.identities.items() if k in visible}
                for session in list(self.sessions.values()):
                    if session.phone not in live:
                        self.stop(session)
                for key in list(self.inbox):
                    if not any(p.serial == key for p in live):
                        self.clear_alerts(key)
                if self.page == "home":
                    self.render_phones()
                elif self.page == "usb" and any(d.link == "USB" for d in live):
                    self.home()
                    self.message("Phone connected. Choose Mirror to start.")
                elif self.page == "alerts" and self.alert_phone not in live:
                    self.home()
                    self.message("Phone disconnected.")
            if changed or time.monotonic() - self.last_check >= 7:
                self.last_check = time.monotonic()
                for phone in live:
                    self.worker(
                        lambda d=phone: self.bridge.status(d),
                        lambda res, err, d=phone: self.update_status(d, res, err),
                    )
            for phone in live:
                if self.authorized(phone):
                    self.read_alerts(phone)

        self.worker(scan, done)
        return True

    def stats_text(self, phone):
        if phone.serial not in self.stats:
            return "Checking battery and connection…"
        battery, ms = self.stats[phone.serial]
        return f"{battery}   ·   {ms} ms response"

    def update_status(self, phone, result, error):
        if self.closed or phone not in (self.phones or []):
            return
        if not error:
            self.stats[phone.serial] = result[:2]
            self.identities[phone.serial] = result[2]
            if self.authorized(phone):
                self.read_alerts(phone)
            self.maybe_show_tour(phone)
        hint = self.hints.get(phone.serial)
        if hint:
            hint.set_text(self.stats_text(phone) if not error else "Status unavailable")
        session = self.screen(phone)
        if (
            session
            and session.adaptive
            and not session.recording
            and phone.link == "Wireless"
            and not session.stopping
        ):
            ms = result[1] if result else 999
            session.samples, next_profile = adapt_profile(session.profile, session.samples, ms)
            if next_profile:
                self.stop(session, next_profile)

    def guide(self):
        self.change("guide", "Connection guide")
        self.content.append(
            column(
                step(
                    1,
                    "Enable Developer options",
                    "In Settings → About phone, tap Build number seven times and confirm your PIN. On Samsung, look under Software information.",
                ),
                step(
                    2,
                    "Choose a connection",
                    "On Android 11 or newer, join the same trusted Wi-Fi and turn on Wireless debugging. For Android 5 or newer, USB debugging works with a data cable.",
                ),
                step(
                    3,
                    "Start mirroring",
                    "Select your phone under Devices. Click to tap, drag to swipe, scroll and type. Right-click goes back. Protected video may appear black.",
                ),
                step(
                    4,
                    "End access",
                    "Stop mirroring closes the stream. To revoke access, forget this laptop in Wireless debugging or revoke USB debugging authorizations on the phone.",
                ),
                gap=20,
                css="panel",
            )
        )
        self.content.append(
            box(
                button("Pair via Wi-Fi", self.wifi, "primary"),
                button("USB setup", self.usb),
                button("Local address", self.manual),
            )
        )

    def usb(self):
        self.change("usb", "USB setup")
        self.content.append(
            column(
                step(
                    1,
                    "Enable Developer options",
                    "In Settings → About phone, tap Build number seven times. Confirm your PIN if asked.",
                ),
                step(
                    2,
                    "Turn on USB debugging",
                    "Open Developer options, enable USB debugging, then connect your phone with a USB data cable.",
                ),
                step(
                    3,
                    "Approve this laptop",
                    "Unlock your phone and accept the debugging prompt for this computer. Only approve a trusted laptop. Debugging also allows shell and file access.",
                ),
                gap=22,
                css="panel",
            )
        )
        self.content.append(
            box(
                button("Show devices", self.home, "primary"),
                label("If no prompt appears, check the cable and Linux USB permissions.", "detail", True),
            )
        )

    def wifi(self):
        self.change("qr", "Pair via Wi-Fi")
        self.invite = Invitation.new()
        try:
            side, pixels = qr.raster(self.invite.payload())
        except OSError:
            self.manual(True)
            self.message("QR support is unavailable. Pair using the six-digit code instead.")
            return
        texture = Gdk.MemoryTexture.new(
            side, side, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(pixels), side * 3
        )
        image = Gtk.Picture.new_for_paintable(texture)
        image.set_can_shrink(False)
        image.set_valign(CENTER)
        self.timer = label("", "detail")
        self.timer.set_xalign(0.5)
        self.qr_box = column(image, self.timer, gap=12)
        self.qr_box.set_valign(CENTER)
        self.qr_box.add_css_class("invitation")
        directions = column(
            label("ON YOUR PHONE", "eyebrow"),
            step(1, "Join this laptop’s Wi-Fi", "Use the same trusted network on Android 11 or newer."),
            step(2, "Open Developer options", "Turn on Wireless debugging and allow this network. Tap the words Wireless debugging beside the switch."),
            step(3, "Tap Pair device with QR code", "Use the scanner in Settings to scan this code. Then choose Mirror in Conway."),
            gap=18,
        )
        directions.set_valign(CENTER)
        self.qr_panel = box(self.qr_box, expand(directions), gap=28, css="panel")
        self.arrange_qr()
        self.content.append(self.qr_panel)
        help_text = label(
            "In Settings → About phone, tap Build number seven times and confirm your PIN. "
            "On Samsung, open Software information first. Search Settings for Developer options.",
            "muted", True,
        )
        help_text.set_visible(False)
        self.content.append(
            column(
                box(
                    button("Use pairing code", lambda: self.manual(True), "", "input-dialpad"),
                    button("Find Developer options", lambda: help_text.set_visible(not help_text.get_visible()), "linker"),
                ),
                help_text,
                gap=12,
            )
        )
        self.content.append(
            label("Only pair a laptop you trust. Debugging allows access to files and commands. Keep this code private.", "detail", True)
        )
        self.expires = time.monotonic() + 120
        token = self.invite

        def tick():
            if token != self.invite or self.closed:
                return False
            left = max(0, int(self.expires - time.monotonic() + 0.99))
            self.timer.set_text(f"Expires in {left // 60}:{left % 60:02d}")
            if not left:
                self.expire()
                return False
            return True

        tick()
        GLib.timeout_add(500, tick)
        self.poll()

    def arrange_qr(self):
        self.qr_panel.set_orientation(Gtk.Orientation.VERTICAL if self.compact else Gtk.Orientation.HORIZONTAL)
        self.qr_box.set_halign(CENTER)

    def expire(self):
        self.invite = None
        self.qr_box.get_first_child().set_visible(False)
        self.qr_box.set_size_request(220, -1)
        self.timer.set_text("Checking phone…" if self.busy else "Code expired")
        self.qr_box.append(button("New QR code", self.wifi, "primary", "view-refresh"))

    def manual(self, pair=False):
        self.change("code" if pair else "connect", "Use a pairing code" if pair else "Local address")
        target = Gtk.Entry(placeholder_text="192.168.1.5:38041", max_length=64)
        code = Gtk.Entry(placeholder_text="Six digits", visibility=False, max_length=6)
        code.set_input_purpose(Gtk.InputPurpose.DIGITS)
        if pair:
            heading = "Pair a new phone"
            desc = "On the same Wi-Fi, open Developer options → Wireless debugging → Pair device with pairing code. Keep the dialog open and enter the address and six digits it shows."
        else:
            heading = "Connect a paired phone"
            desc = "Open Developer options → Wireless debugging. Copy IP address & Port from the main screen. The pairing dialog uses a different port."
        fields = column(
            label(heading, "heading"),
            label(desc, "muted", True),
            label("Pairing address" if pair else "Connection address", "strong"),
            target,
            gap=14,
            css="panel",
        )
        if pair:
            fields.append(label("Wi-Fi pairing code", "strong"))
            fields.append(code)
            target.connect("activate", lambda _: code.grab_focus())

        def send(*_):
            try:
                destination = address(target.get_text())
                pin = pairing_code(code.get_text()) if pair else None
            except Problem as exc:
                self.message(str(exc), True)
                return
            code.set_text("")
            self.submit(destination, pin)

        (code if pair else target).connect("activate", send)
        fields.append(
            box(
                button("Pair phone" if pair else "Connect", send, "primary"),
                button(
                    "Already paired?" if pair else "Pair a new phone",
                    self.manual if pair else self.wifi,
                    "linker",
                ),
            )
        )
        if pair:
            fields.append(button("Back to QR code", self.wifi, "flat"))
        self.content.append(fields)
        if pair:
            note = "Debugging also grants shell and file access. Only pair a laptop you trust."
        else:
            note = "Use the phone’s Wi-Fi address on this local network. Devices on guest networks may be isolated."
        self.content.append(label(note, "detail", True))
        target.grab_focus()

    def submit(self, target, secret):
        if self.busy:
            return
        self.busy = True
        if self.invite:
            self.expire()
        self.body.set_sensitive(False)
        self.message("Pairing with Android…" if secret else "Connecting…")

        def complete(_, error):
            self.busy = False
            if self.closed:
                return
            self.body.set_sensitive(True)
            if error:
                if self.page == "qr":
                    self.timer.set_text("Couldn’t pair")
                self.message(error, True)
            else:
                self.home()
                self.message(
                    "Paired. If your phone doesn’t appear, choose Local address and use the main Wireless debugging port."
                    if secret
                    else "Connected. Select your phone below to start mirroring."
                )

        self.worker(
            lambda: (
                self.bridge.pair(target, secret, self.prefs.reconnect)
                if secret
                else self.bridge.connect(target)
            ),
            complete,
        )

    def settings(self):
        self.change("settings", "Mirror settings")
        prefs = self.prefs
        quality = Gtk.DropDown.new_from_strings(list(PROFILES))
        quality.set_selected(list(PROFILES).index(prefs.quality))
        panel = column(
            box(
                expand(
                    column(
                        label("Video quality", "strong"),
                        label(
                            "Adaptive reopens the mirror at a different quality when Wi-Fi slows or recovers. Recordings stay fixed.",
                            "detail",
                            True,
                        ),
                        gap=3,
                    )
                ),
                quality,
            ),
            gap=13,
            css="panel",
        )
        toggles = {}
        for field, title, hint in [
            (
                "reconnect",
                "Remember Wi-Fi phones",
                "Retry nearby paired devices when their debugging port changes. Android also manages its own pairing.",
            ),
            ("control", "Mouse and keyboard", "Turn off for a view-only window."),
            (
                "audio",
                "Play phone audio on laptop",
                "Routes phone audio to your laptop and mutes the phone speaker. Turn off to keep audio on the phone. Requires Android 11 or newer.",
            ),
            (
                "clipboard",
                "Sync clipboard (two-way)",
                "Copy on Linux and paste on your phone (Ctrl + V / Alt + V), or copy on your phone and paste on Linux. Turn off to stop sharing copied text.",
            ),
            (
                "dark_phone",
                "Darken phone screen while mirroring",
                "Turns off the phone display automatically and keeps Android awake over Wi-Fi or USB. Leave the phone’s Power button alone (pressing it locks Android). Alt + Shift + O lights it back up.",
            ),
            ("on_top", "Keep mirror on top", "Available on supported desktop environments."),
        ]:
            toggle = Gtk.Switch(active=getattr(prefs, field), valign=CENTER)
            toggles[field] = toggle
            panel.append(Gtk.Separator())
            panel.append(
                box(expand(column(label(title, "strong"), label(hint, "detail", True), gap=3)), toggle)
            )
        for field in ("clipboard", "dark_phone"):
            toggles["control"].bind_property(
                "active", toggles[field], "sensitive", GObject.BindingFlags.SYNC_CREATE
            )

        def save():
            options = Preferences(
                alert_devices=self.prefs.alert_devices,
                guided_devices=self.prefs.guided_devices,
                quality=list(PROFILES)[quality.get_selected()],
                **{name: item.get_active() for name, item in toggles.items()},
            )
            try:
                options.save()
            except OSError:
                self.message("Could not save preferences. Check your configuration directory.", True)
                return
            self.prefs = options
            self.home()
            self.message("Saved. Changes to the mirror apply when you open it again.")

        self.content.append(panel)
        self.content.append(
            box(button("Save settings", save, "primary"), button("Cancel", self.home, "flat"))
        )

    def screen(self, phone):
        return next((s for s in self.sessions.values() if s.phone == phone and not s.app), None)

    def render_sessions(self):
        while self.running.get_first_child():
            self.running.remove(self.running.get_first_child())
        self.running.set_visible(bool(self.sessions))
        for session in self.sessions.values():
            phone = session.phone
            title = session.app[0] if session.app else phone.model
            detail = phone.model if session.app else phone.link
            if session.recording:
                detail += "   ·   Recording to Videos"
            elif not session.control:
                detail += "   ·   View only"
            header = box(
                expand(
                    column(
                        label(title, "heading", shorten=True),
                        label(detail + "   ·   " + session.profile, "detail", shorten=True),
                        gap=4,
                    )
                )
            )
            if not session.app:
                header.append(button("Screenshot", lambda d=phone: self.screenshot(d), "", "camera-photo"))
            header.append(
                button(
                    "Stopping…"
                    if session.stopping
                    else "Stop recording"
                    if session.recording
                    else "Close app window"
                    if session.app
                    else "Stop mirroring",
                    lambda s=session: self.stop(s),
                    "stop",
                    "media-playback-stop",
                )
            )
            panel = column(header, gap=14, css="panel")
            if not session.app and session.control:
                panel.append(
                    label(
                        "Phone screen darkens automatically  ·  Alt + N notifications  ·  Alt + S recent apps  ·  Right-click or Alt + P wakes if locked  ·  Alt + O darkens again",
                        "detail",
                        True,
                    )
                )
                controls = box(gap=8)
                for key in KEYS:
                    controls.append(expand(button(key, lambda k=key, d=phone: self.navigate(d, k))))
                panel.append(controls)
                shade_row = box(gap=8)
                for name in SHADE_ACTIONS:
                    shade_row.append(expand(button(name, lambda s=name, d=phone: self.shade(d, s), "flat")))
                shade_row.append(button("Quick tour", lambda d=phone: self.show_tour(d), "flat"))
                panel.append(shade_row)
            self.running.append(panel)

    def record(self, phone):
        try:
            path = output_path(
                folder(GLib.UserDirectory.DIRECTORY_VIDEOS), time.strftime("Conway %Y-%m-%d %H.%M.%S.mkv")
            )
        except OSError as exc:
            self.message(str(exc), True)
            return
        self.start(phone, recording=path)

    def start(self, phone, app=None, recording=None, profile=None):
        if any(s.phone == phone and s.app == app for s in self.sessions.values()):
            self.message("That window is already open.")
            return
        adaptive = self.prefs.quality == "Adaptive"
        if not profile:
            ms = self.stats.get(phone.serial, ("", 50))[1]
            profile = quality(phone.link, ms) if adaptive else self.prefs.quality
        try:
            cmd = self.bridge.command(phone, self.prefs, app, recording, profile)
            proc = subprocess.Popen(
                cmd,
                env=self.bridge.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
        except (Problem, OSError) as exc:
            if recording:
                recording.unlink(missing_ok=True)
            self.message(str(exc), True)
            return
        session = Session(proc, phone, profile, app, recording, adaptive, self.prefs.control)
        self.sessions[proc.pid] = session
        self.home()

        def monitor():
            problem = ""
            with proc.stdout as stream:
                for line in stream:
                    if "INJECT_EVENTS" in line:
                        GLib.idle_add(
                            self.message,
                            "Phone input blocked. Check USB debugging (Security settings).",
                            True,
                        )
                    if "unknown option" in line or "unrecognized option" in line:
                        problem = "Update scrcpy or use the bundled version."
                    if "Could not start app" in line or "Failed to start app" in line:
                        problem = "Android could not open this app on another display. Try Open on phone."
            return proc.wait(), problem

        def finished(result, error):
            self.sessions.pop(proc.pid, None)
            if self.closed:
                return
            if session.restart and session.phone in (self.phones or []):
                self.start(phone, profile=session.restart)
                return
            if self.page == "home":
                self.render_sessions()
                self.render_phones()
            status, problem = result or (1, error)
            if recording:
                if recording.exists() and recording.stat().st_size > 0:
                    self.message("Recording saved in " + str(recording))
                else:
                    recording.unlink(missing_ok=True)
                    self.message("No video was captured. Unlock the phone and try again.", True)
            elif problem or (not session.stopping and status):
                self.message(
                    problem
                    or (
                        "Try Open on phone. Some apps block separate windows."
                        if app
                        else "Mirror interrupted. Check your phone and connection."
                    ),
                    True,
                )
            elif self.page == "home":
                self.message("Window closed. Android debugging remains authorized.")

        def watch_session():
            try:
                result, error = monitor(), None
            except (Problem, OSError) as exc:
                result, error = None, str(exc)
            GLib.idle_add(finished, result, error)

        threading.Thread(target=watch_session, daemon=True, name="conway-session").start()

    def stop(self, session, restart=""):
        proc = session.process
        if session.stopping:
            if not restart:
                session.restart = ""
            return
        if proc.poll() is not None:
            return
        session.stopping = True
        session.restart = restart
        if self.page == "home" and not self.closed:
            self.render_sessions()
        proc.terminate()

        def reap():
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

        threading.Thread(target=reap).start()

    def navigate(self, phone, key):
        self.worker(lambda: self.bridge.key(phone, key), self.feedback)

    def shade(self, phone, action):
        self.worker(lambda: self.bridge.shade(phone, action), self.feedback)

    def primary_phone(self):
        return next((d for d in (self.phones or []) if d.state == "device"), None)

    def device_tour_keys(self, phone):
        serial_hash = hashlib.sha256(phone.serial.rstrip(".").encode()).hexdigest()
        return tuple(k for k in (self.identity(phone), serial_hash) if k)

    def maybe_show_tour(self, phone):
        if self.closed or self.tour_layer is not None or self.page != "home":
            return
        keys = self.device_tour_keys(phone)
        if not keys or tour_seen(self.prefs.guided_devices, *keys):
            # Keep hardware identity synced if only the serial hash was saved earlier.
            if keys and self.identity(phone) and self.identity(phone) not in self.prefs.guided_devices.split():
                self.prefs.guided_devices = mark_tour_seen(self.prefs.guided_devices, *keys)
                try:
                    self.prefs.save()
                except OSError:
                    pass
            return
        self.show_tour(phone, keys)

    def show_tour(self, phone=None, keys=()):
        if self.closed:
            return
        self.dismiss_tour(save=False)
        self.tour_phone = phone
        self.tour_keys = keys or (self.device_tour_keys(phone) if phone else ())
        self.tour_index = 0
        self.render_tour()

    def render_tour(self):
        if self.tour_layer is not None:
            self.overlay.remove_overlay(self.tour_layer)
        title_text, body_text, shortcut_badge, try_action = TOUR_STEPS[self.tour_index]
        total = len(TOUR_STEPS)
        dots = box(gap=6)
        dots.set_halign(CENTER)
        for i in range(total):
            dot = Gtk.Box()
            dot.add_css_class("tour-dot")
            if i == self.tour_index:
                dot.add_css_class("active")
            dots.append(dot)
        card = column(
            box(
                expand(label(f"QUICK TOUR  ·  STEP {self.tour_index + 1} OF {total}", "eyebrow")),
                label(shortcut_badge, "key"),
                gap=10,
            ),
            label(title_text, "heading", True),
            label(body_text, "muted", True),
            gap=14,
            css="tour-card",
        )
        card.set_size_request(460, -1)
        card.set_halign(CENTER)
        card.set_valign(CENTER)
        if try_action and self.tour_phone is not None:
            btn_label, kind, arg = try_action
            def run_try():
                if kind == "shade":
                    self.shade(self.tour_phone, arg)
                else:
                    self.navigate(self.tour_phone, arg)
            card.append(button(btn_label, run_try, "", "media-playback-start"))
        nav_row = box(gap=8)
        nav_row.append(button("Skip", self.dismiss_tour, "flat"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        nav_row.append(spacer)
        if self.tour_index > 0:
            nav_row.append(button("Back", lambda: self.step_tour(-1)))
        if self.tour_index + 1 < total:
            nav_row.append(button("Next", lambda: self.step_tour(1), "primary"))
        else:
            nav_row.append(button("Got it", self.dismiss_tour, "primary"))
        card.append(dots)
        card.append(nav_row)
        backdrop = column(card, css="tour-backdrop")
        backdrop.set_valign(Gtk.Align.FILL)
        backdrop.set_halign(Gtk.Align.FILL)
        backdrop.set_vexpand(True)
        backdrop.set_hexpand(True)
        card.set_vexpand(True)
        self.tour_layer = backdrop
        self.overlay.add_overlay(backdrop)

    def step_tour(self, delta):
        self.tour_index = max(0, min(len(TOUR_STEPS) - 1, self.tour_index + delta))
        self.render_tour()

    def dismiss_tour(self, save=True):
        if self.tour_layer is not None:
            self.overlay.remove_overlay(self.tour_layer)
            self.tour_layer = None
        if save and self.tour_keys:
            updated = mark_tour_seen(self.prefs.guided_devices, *self.tour_keys)
            if updated != self.prefs.guided_devices:
                self.prefs.guided_devices = updated
                try:
                    self.prefs.save()
                except OSError:
                    pass
        self.tour_phone = None
        self.tour_keys = ()

    def feedback(self, result, error):
        if not self.closed and (result or error):
            self.message(str(error or result), bool(error))

    def screenshot(self, phone):
        self.worker(
            lambda: (
                "Saved " + str(self.bridge.capture(phone, folder(GLib.UserDirectory.DIRECTORY_PICTURES)))
            ),
            self.feedback,
        )

    def apps(self, phone):
        self.change("apps", "Android apps")
        self.content.append(
            label(phone.model + "   ·   Open on the phone or in a separate Linux window.", "muted", True)
        )
        search = Gtk.SearchEntry(placeholder_text="Search apps or packages")
        self.content.append(search)
        results = column(label("Loading installed apps…", "muted"), css="panel")
        self.content.append(results)
        if not self.prefs.control:
            self.message("Enable mouse and keyboard in Settings to launch apps.", True)
            return
        generation = self.generation

        def loaded(apps, error):
            if generation != self.generation or self.closed:
                return
            results.remove(results.get_first_child())
            if error:
                self.message(error, True)
                results.append(button("Try again", lambda: self.apps(phone)))
                return
            rows = []
            for name, pkg in apps:
                row = box(
                    expand(
                        column(
                            label(name, "strong", shorten=True), label(pkg, "detail", shorten=True), gap=2
                        )
                    ),
                    button("Open on phone", lambda p=pkg: self.launch_on_phone(phone, p), "flat"),
                    button("New window", lambda a=(name, pkg): self.start(phone, app=a), "", "window-new"),
                )
                results.append(row)
                rows.append((row, (name + " " + pkg).casefold()))
            empty = label("No matching apps", "muted")
            results.append(empty)

            def filter_apps(*_):
                term = search.get_text().strip().casefold()
                any_visible = False
                for row, text in rows:
                    visible = term in text
                    row.set_visible(visible)
                    if visible:
                        any_visible = True
                empty.set_visible(not any_visible)

            search.connect("search-changed", filter_apps)
            filter_apps()

        self.worker(lambda: self.bridge.apps(phone), loaded)

    def launch_on_phone(self, phone, package):
        def done(_, error):
            if error:
                self.message(error, True)
            elif not self.closed:
                if not self.screen(phone):
                    self.start(phone)
                else:
                    self.home()

        self.worker(lambda: self.bridge.launch_app(phone, package), done)

    def files(self, phone):
        self.change("files", "File transfer")
        self.content.append(
            label(phone.model + "   ·   Files are copied. Originals stay in place.", "muted", True)
        )
        drop = column(
            label("Drop files here", "heading"),
            label("Send to the phone’s Downloads folder.", "detail"),
            button("Choose files", lambda: self.pick_files(phone), "primary", "list-add"),
            css="panel",
        )
        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)

        def dropped(_, files, *args):
            self.upload(phone, files.get_files())
            return True

        target.connect("drop", dropped)
        drop.add_controller(target)
        self.content.append(drop)
        self.content.append(
            box(
                expand(label("Phone downloads", "heading")),
                button("Refresh", lambda: self.files(phone), "flat", "view-refresh"),
            )
        )
        rows = column(label("Checking Downloads…", "muted"), css="panel")
        self.content.append(rows)
        generation = self.generation

        def loaded(names, error):
            if self.closed or generation != self.generation:
                return
            rows.remove(rows.get_first_child())
            if error or not names:
                rows.append(label(error or "No files in Downloads.", "muted", True))
                return
            for name in names:
                row = box(icon("text-x-generic"), expand(label(name, "strong", shorten=True)))
                save = Gtk.Button(label="Save to laptop", valign=CENTER)
                save.connect("clicked", lambda b, n=name, r=row: self.receive(phone, n, r, b))
                row.append(save)
                rows.append(row)

        self.worker(lambda: self.bridge.downloads(phone), loaded)

    def pick_files(self, phone):
        dialog = Gtk.FileChooserNative.new(
            "Send to phone", self, Gtk.FileChooserAction.OPEN, "Send", "Cancel"
        )
        dialog.set_select_multiple(True)

        def response(dialog, status):
            if status == Gtk.ResponseType.ACCEPT:
                self.upload(phone, list(dialog.get_files()))
            dialog.destroy()

        dialog.connect("response", response)
        dialog.show()

    def upload(self, phone, files):
        if not files or any(not f.get_path() for f in files):
            self.message("Choose files stored on your laptop.", True)
            return
        paths = [Path(f.get_path()) for f in files]
        generation = self.generation
        self.message("Sending files to " + phone.model + "…")

        def done(names, error):
            if self.closed:
                return
            if error:
                self.message(error, True)
            else:
                if self.generation == generation:
                    self.files(phone)
                self.message(f"Sent {len(names)} file(s) to {phone.model}.")

        self.worker(lambda: self.bridge.send_files(phone, paths), done)

    def receive(self, phone, name, row, save):
        save.set_sensitive(False)
        save.set_label("Copying…")

        def done(path, error):
            if self.closed:
                return
            if error:
                save.set_sensitive(True)
                save.set_label("Retry")
                self.message(error, True)
                return
            self.message("Saved " + str(path))
            row.remove(save)
            drag = label("Drag copy", "key")
            source = Gtk.DragSource(actions=Gdk.DragAction.COPY)
            file = Gio.File.new_for_path(str(path))
            source.set_content(Gdk.ContentProvider.new_for_value(Gdk.FileList.new_from_list([file])))
            drag.add_controller(source)
            row.append(drag)
            row.append(
                button(
                    "Show folder",
                    lambda: Gio.AppInfo.launch_default_for_uri(path.parent.as_uri(), None),
                    "flat",
                )
            )

        self.worker(
            lambda: self.bridge.receive(phone, name, folder(GLib.UserDirectory.DIRECTORY_DOWNLOAD)), done
        )

    def identity(self, phone):
        serial = self.identities.get(phone.serial)
        return hashlib.sha256(serial.encode()).hexdigest() if serial else None

    def authorized(self, phone):
        return self.identity(phone) in self.prefs.alert_devices.split()

    def clear_alerts(self, serial):
        self.inbox.pop(serial, None)
        ids = self.seen.pop(serial, set())
        for key in ids or set():
            self.get_application().withdraw_notification(key)

    def open_alert(self, action, param):
        self.present()
        for phone in self.phones or []:
            if phone.serial == param.get_string() and self.authorized(phone):
                self.alerts(phone)
                return
        self.home()

    def toggle_alerts(self, phone):
        key = self.identity(phone)
        if not key:
            self.message("Waiting for phone identity. Unlock your phone and try again.", True)
            return
        devices = set(self.prefs.alert_devices.split())
        if key in devices:
            devices.remove(key)
            self.clear_alerts(phone.serial)
        else:
            devices.add(key)
        self.prefs.alert_devices = " ".join(sorted(devices))
        try:
            self.prefs.save()
        except OSError:
            self.message("Could not save alert settings.", True)
            return
        self.alerts(phone)

    def alerts(self, phone):
        self.change("alerts", "Phone alerts")
        self.alert_phone = phone
        enabled = self.authorized(phone)
        self.content.append(
            column(
                label(phone.model, "heading", shorten=True),
                label(
                    "Install the companion, allow notification access and turn on sharing on your phone. Desktop alerts may reveal private messages.",
                    "muted",
                    True,
                ),
                box(
                    button("Install & open companion", lambda: self.install(phone)),
                    button(
                        "Stop desktop alerts" if enabled else "Enable desktop alerts",
                        lambda: self.toggle_alerts(phone),
                        "stop" if enabled else "primary",
                    ),
                ),
                gap=14,
                css="panel",
            )
        )
        if enabled:
            self.content.append(
                box(
                    expand(label("Notifications", "heading")),
                    button("Refresh", lambda: self.read_alerts(phone), "flat", "view-refresh"),
                )
            )
            self.alert_list = column(gap=12)
            self.content.append(self.alert_list)
            self.render_alerts(phone)
            self.read_alerts(phone)

    def install(self, phone):
        self.message("Installing Conway. Approve on your phone if asked.")
        self.worker(
            lambda: (
                self.bridge.install_companion(phone)
                or "Companion opened. Allow notification access and enable sharing on your phone."
            ),
            self.feedback,
        )

    def read_alerts(self, phone):
        serial = phone.serial
        if serial in self.reading or not self.authorized(phone):
            return
        self.reading.add(serial)

        def done(data, error):
            self.reading.discard(serial)
            if self.closed or not self.authorized(phone) or phone not in (self.phones or []):
                return
            data = data or {"state": error or "Waiting for phone"}
            if self.inbox.get(serial) == data:
                return
            self.inbox[serial] = data
            previous = self.seen.get(serial)
            current = set()
            for item in data.get("items", []):
                key = self.identity(phone) + item["id"]
                current.add(key)
                if previous is not None and key not in previous:
                    msg = Gio.Notification.new(
                        ("Call · " if item["call"] else "") + (item["title"][:80] or "Phone notification")
                    )
                    msg.set_body(phone.model + " · " + item["text"][:120])
                    if item["call"]:
                        msg.set_priority(Gio.NotificationPriority.URGENT)
                    msg.set_default_action_and_target("app.inbox", GLib.Variant("s", serial))
                    self.get_application().send_notification(key, msg)
            for key in (previous or set()) - current:
                self.get_application().withdraw_notification(key)
            self.seen[serial] = current if data.get("state") == "Ready" else None
            if self.page == "alerts" and self.alert_phone == phone and self.alert_list is not None:
                self.render_alerts(phone)

        self.worker(lambda: self.bridge.companion(phone), done)

    def render_alerts(self, phone):
        data = self.inbox.get(phone.serial, {})
        panel = self.alert_list
        drafts = {key: entry.get_text() for key, entry in getattr(self, "replies", {}).items()}
        self.replies = {}
        while panel.get_first_child():
            panel.remove(panel.get_first_child())
        if not data.get("items"):
            panel.append(
                label(
                    "No current notifications."
                    if data.get("state") == "Ready"
                    else data.get("state", "Reading alerts…"),
                    "muted",
                    True,
                )
            )
        for item in sorted(data.get("items", []), key=lambda i: (i["call"], i["time"]), reverse=True):
            row = column(
                label(("CALL   ·   " if item["call"] else "") + item["app"], "eyebrow", shorten=True),
                label(item["title"] or "Phone notification", "strong", True),
                label(item["text"], "muted", True),
                gap=8,
                css="panel",
            )
            if item["call"]:
                row.append(
                    button("View phone", lambda: self.home() if self.screen(phone) else self.start(phone))
                )
            if self.prefs.control:
                for action in item["actions"]:
                    ident = (item["id"], action["index"])
                    entry = None
                    line = box()
                    if action["reply"]:
                        entry = Gtk.Entry(placeholder_text="Write a reply", max_length=1000)
                        entry.set_text(drafts.get(ident, ""))
                        self.replies[ident] = entry
                        line.append(expand(entry))
                    act = styled(
                        Gtk.Button(
                            label="Send reply" if action["reply"] else action["title"], valign=CENTER
                        ),
                        "primary",
                    )
                    act.connect("clicked", lambda b, k=ident, e=entry: self.act(phone, k, e, b))
                    line.append(act)
                    row.append(line)
            panel.append(row)

    def act(self, phone, ident, entry, btn):
        message = entry.get_text().strip() if entry else ""
        if entry and not message:
            return
        if not self.authorized(phone):
            return
        btn.set_sensitive(False)
        data = {"id": ident[0], "index": ident[1], "message": message}

        def done(result, error):
            btn.set_sensitive(True)
            if self.closed:
                return
            if not error and entry:
                entry.set_text("")
            self.message(error or "Action sent to Android.", bool(error))
            self.read_alerts(phone)

        self.worker(lambda: self.bridge.companion(phone, data), done)


def launch():
    GLib.set_application_name("Conway")
    GLib.set_prgname("io.conway.Mirror")
    app = Gtk.Application(application_id="io.conway.Mirror")

    def activate(application):
        window = application.get_active_window()
        if not window:
            Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(ASSETS))
            Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
            css = Gtk.CssProvider()
            css.load_from_path(str(ASSETS / "theme.css"))
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            window = Desktop(application)
        window.present()

    app.connect("activate", activate)
    return app.run([])
