"""Local Android transports. No listening socket or persistent device database."""

import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .local import MDNS, Problem, address, allowed, local_address, nearby
from .tools import Tools, valid_package

ROOT = Path(__file__).resolve().parent.parent
PROFILES = {
    "Adaptive": (1600, 60, "8M"),
    "Economy": (1024, 30, "3M"),
    "Balanced": (1600, 60, "8M"),
    "Sharp": (2560, 60, "16M"),
}
KEYS = {
    "Back": "BACK",
    "Home": "HOME",
    "Recents": "APP_SWITCH",
    "Quieter": "VOLUME_DOWN",
    "Louder": "VOLUME_UP",
    "Wake": "WAKEUP",
}
SHADE_ACTIONS = {
    "Notifications": "expand-notifications",
    "Quick settings": "expand-settings",
    "Close shade": "collapse",
}
_PIN_RE = re.compile(r"[0-9]{6}")
_GUID_RE = re.compile(r"\[guid=([a-zA-Z0-9_-]+)\]")
_DEVICE_STATES = frozenset(
    {"device", "offline", "unauthorized", "recovery", "sideload", "bootloader", "authorizing"}
)
_ORIG_SUBPROCESS_RUN = subprocess.run
_ORIG_SUBPROCESS_CHECK_OUTPUT = subprocess.check_output


def pairing_code(value):
    text = value.strip()
    if not _PIN_RE.fullmatch(text):
        raise Problem("Enter the six digits shown in the pairing dialog.")
    return text


@dataclass(frozen=True)
class Invitation:
    name: str
    secret: str

    @classmethod
    def new(cls):
        return cls("studio-" + secrets.token_hex(6), secrets.token_hex(12))

    def payload(self):
        return f"WIFI:T:ADB;S:{self.name};P:{self.secret};;"

    def match(self, services, validator=address):
        for line in services.splitlines():
            parts = line.split()
            if (
                len(parts) == 3
                and parts[0] == self.name
                and parts[1].rstrip(".") == "_adb-tls-pairing._tcp"
            ):
                try:
                    return validator(parts[2])
                except Problem:
                    continue
        return None


@dataclass(frozen=True)
class Device:
    serial: str
    state: str
    model: str

    @property
    def link(self):
        if self.serial.startswith("emulator-"):
            return "Emulator"
        return "Wireless" if ":" in self.serial or "_adb-tls-" in self.serial else "USB"

    @property
    def hint(self):
        return {
            "unauthorized": "Unlock and approve debugging on the phone.",
            "offline": "Offline · Reconnect the phone.",
            "no": "USB access denied · Check Linux udev rules.",
            "device": self.link + "   ·   " + self.serial,
        }.get(self.state, self.state)


def parse_devices(output):
    devices = []
    for line in output.splitlines():
        cols = line.split()
        if len(cols) < 2:
            continue
        state = cols[1]
        if state == "no":
            if len(cols) < 3 or cols[2] != "permissions":
                continue
        elif state not in _DEVICE_STATES:
            continue
        model = ""
        for c in cols[2:]:
            if c.startswith("model:"):
                model = c[6:].replace("_", " ").strip()
                break
        devices.append(Device(cols[0], state, model or cols[0]))
    return devices


def dedupe_devices(phones, services):
    """Collapse duplicate ADB entries when one Wi-Fi phone appears by both mDNS and IP:PORT."""
    if len(phones) < 2 or not services:
        return phones
    # Map resolved IP:PORT endpoints to their mDNS service name.
    endpoint_to_service = {}
    for svc, ep in services.items():
        endpoint_to_service.setdefault(ep, []).append(svc)
    by_serial = {d.serial.rstrip("."): d for d in phones}
    drop_serials = set()
    for svc, ep in services.items():
        svc_dev = by_serial.get(svc)
        ep_dev = by_serial.get(ep)
        if svc_dev is None or ep_dev is None:
            continue
        # Prefer the active ("device") entry; if both have the same state, keep the stable mDNS serial.
        if ep_dev.state == "device" and svc_dev.state != "device":
            drop_serials.add(svc)
        else:
            drop_serials.add(ep)
    if not drop_serials:
        return phones
    return [d for d in phones if d.serial.rstrip(".") not in drop_serials]


@dataclass
class Preferences:
    quality: str = "Adaptive"
    reconnect: bool = True
    alert_devices: str = ""
    guided_devices: str = ""
    control: bool = True
    audio: bool = True
    clipboard: bool = False
    dark_phone: bool = True
    on_top: bool = False

    @staticmethod
    def path():
        return Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "conway/settings.json"

    @classmethod
    def load(cls):
        settings = cls()
        try:
            data = json.loads(cls.path().read_text())
        except (OSError, ValueError):
            return settings
        if isinstance(data, dict):
            for field in fields(cls):
                v = data.get(field.name)
                if field.name == "quality":
                    if isinstance(v, str) and v in PROFILES:
                        settings.quality = v
                elif field.name in ("alert_devices", "guided_devices"):
                    if isinstance(v, str):
                        setattr(settings, field.name, v)
                elif isinstance(v, bool):
                    setattr(settings, field.name, v)
        return settings

    def save(self):
        path = self.path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
                tmp_name = f.name
                json.dump(asdict(self), f)
            os.replace(tmp_name, path)
            tmp_name = None
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass


def tour_seen(guided_devices, *keys):
    seen = set(guided_devices.split())
    valid = [k for k in keys if k]
    return bool(valid) and any(k in seen for k in valid)


def mark_tour_seen(guided_devices, *keys):
    seen = set(guided_devices.split())
    for k in keys:
        if k:
            seen.add(k)
    return " ".join(sorted(seen))


def binary(name):
    bundled = ROOT / "runtime" / name
    return str(bundled) if os.access(bundled, os.X_OK) else shutil.which(name)


def _recv_exact(sock, count):
    buf = bytearray()
    while len(buf) < count:
        chunk = sock.recv(count - len(buf))
        if not chunk:
            raise OSError("ADB daemon closed connection")
        buf.extend(chunk)
    return bytes(buf)


def _adb_socket_cmd(args):
    if args == ("devices", "-l"):
        return "host", "host:devices-l", "List of devices attached\n"
    if args == ("mdns", "services"):
        return "host", "host:mdns:services", ""
    if len(args) == 2 and args[0] == "connect":
        return "host", f"host:connect:{args[1]}", ""
    if len(args) == 2 and args[0] == "disconnect":
        return "host", f"host:disconnect:{args[1]}", ""
    if len(args) >= 4 and args[0] == "-s" and args[2] == "shell" and not args[3].startswith("-"):
        return "shell", (args[1], " ".join(args[3:])), ""
    return None, None, ""


def _adb_send(sock, service):
    payload = service.encode("utf-8")
    sock.sendall(f"{len(payload):04x}".encode("ascii") + payload)
    status = _recv_exact(sock, 4)
    if status == b"OKAY":
        return True, ""
    if status == b"FAIL":
        length = int(_recv_exact(sock, 4).decode("ascii"), 16)
        body = _recv_exact(sock, length).decode("utf-8", "replace") if length else ""
        return False, body
    raise OSError("Unexpected ADB daemon status")


def _adb_socket_query(service, prefix, timeout):
    with socket.create_connection(("127.0.0.1", 5037), timeout=timeout) as sock:
        sock.settimeout(timeout)
        ok, err = _adb_send(sock, service)
        if not ok:
            return False, err
        length = int(_recv_exact(sock, 4).decode("ascii"), 16)
        body = _recv_exact(sock, length).decode("utf-8", "replace") if length else ""
        return True, prefix + body


def _adb_socket_shell(serial, command, timeout):
    """Run an ADB shell command via shell,v2,raw framing (exact stdout + exit code)."""
    with socket.create_connection(("127.0.0.1", 5037), timeout=timeout) as sock:
        sock.settimeout(timeout)
        ok, err = _adb_send(sock, f"host:transport:{serial}")
        if not ok:
            return False, err
        ok, err = _adb_send(sock, f"shell,v2,raw:{command}")
        if not ok:
            # Older devices without shell_v2 support fall back cleanly to adb CLI.
            raise OSError(err or "shell_v2 unsupported")
        stdout = bytearray()
        exit_code = 0
        while True:
            hdr = bytearray()
            while len(hdr) < 5:
                chunk = sock.recv(5 - len(hdr))
                if not chunk:
                    if not hdr:
                        return exit_code == 0, stdout.decode("utf-8", "replace")
                    raise OSError("Truncated ADB shell_v2 header")
                hdr.extend(chunk)
            pkt_id, pkt_len = struct.unpack("<BI", hdr)
            data = _recv_exact(sock, pkt_len) if pkt_len else b""
            if pkt_id == 1:
                stdout.extend(data)
            elif pkt_id == 3:
                exit_code = data[0] if data else 1
                return exit_code == 0, stdout.decode("utf-8", "replace")


def _adb_socket_exec_bytes(serial, command, timeout):
    """Stream raw binary output of an ADB exec service over loopback TCP (zero subprocess)."""
    with socket.create_connection(("127.0.0.1", 5037), timeout=timeout) as sock:
        sock.settimeout(timeout)
        ok, err = _adb_send(sock, f"host:transport:{serial}")
        if not ok:
            raise OSError(err or "transport failed")
        ok, err = _adb_send(sock, f"exec:{command}")
        if not ok:
            raise OSError(err or "exec failed")
        out = bytearray()
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            out.extend(chunk)
        return bytes(out)


class Bridge(Tools):
    def __init__(self):
        self.retry = {}
        self._remember_cache = None  # (path, mtime_ns, size, dict)
        self._services_cache = None  # (timestamp, dict)
        self._adb_exists_cache = {}
        self._keep_active_flag = None
        self.adb = binary("adb")
        self.scrcpy = binary("scrcpy")
        self.env = os.environ.copy()
        # The mirror and discovery must talk to the same local ADB server.
        for key in (
            "ADB_SERVER_SOCKET",
            "ANDROID_ADB_SERVER_ADDRESS",
            "ANDROID_ADB_SERVER_PORT",
            "ANDROID_SERIAL",
            "SCRCPY_SERVER_PATH",
        ):
            self.env.pop(key, None)
        # SDL owns the mirror window separately from GTK.
        self.env.update(
            SCRCPY_ICON_DIR=str(ROOT / "conway/assets"),
            SDL_APP_ID="io.conway.Mirror",
            SDL_APP_NAME="Conway",
            SDL_VIDEO_X11_WMCLASS="io.conway.Mirror",
            SDL_VIDEO_WAYLAND_WMCLASS="io.conway.Mirror",
        )
        if self.adb:
            self.env["ADB"] = self.adb

    def _can_use_socket(self):
        if subprocess.run is not _ORIG_SUBPROCESS_RUN or not self.adb:
            return False
        exists = self._adb_exists_cache.get(self.adb)
        if exists is None:
            exists = os.path.exists(self.adb)
            self._adb_exists_cache[self.adb] = exists
        return exists

    def _exec_bytes(self, serial, command, timeout=15):
        if subprocess.check_output is _ORIG_SUBPROCESS_CHECK_OUTPUT and self._can_use_socket():
            try:
                return _adb_socket_exec_bytes(serial, command, timeout)
            except OSError:
                pass
        return None

    def run(self, *args, secret=None, timeout=6):
        if not self.adb:
            raise Problem("ADB is missing. Run the Conway installer or install Android platform tools.")
        if secret is None and self._can_use_socket():
            kind, target, prefix = _adb_socket_cmd(args)
            if kind is not None:
                try:
                    if kind == "host":
                        ok, out = _adb_socket_query(target, prefix, timeout)
                    else:
                        ok, out = _adb_socket_shell(target[0], target[1], timeout)
                    if ok:
                        return out
                    raise Problem(
                        "ADB could not reach the phone. Check debugging permissions and try again."
                    )
                except TimeoutError:
                    raise Problem(
                        "Android did not respond. Check the connection and try again."
                    ) from None
                except OSError:
                    # Daemon may not be running yet or shell_v2 unsupported; fall back to adb CLI.
                    pass
        try:
            result = subprocess.run(
                [self.adb, *args],
                check=False,
                env=self.env,
                text=True,
                errors="replace",
                input=secret + "\n" if secret else None,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise Problem("Android did not respond. Check the connection and try again.") from None
        except OSError:
            raise Problem("Could not start ADB. Check your platform tools installation.") from None
        if result.returncode:
            if args and args[0] == "pair":
                raise Problem("Pairing failed. Open a fresh pairing dialog and try again.")
            raise Problem("ADB could not reach the phone. Check debugging permissions and try again.")
        return result.stdout

    def services(self):
        try:
            return nearby(self.run("mdns", "services"))
        except Problem:
            return {}

    def check(self, phone):
        services = {}
        if MDNS in phone.serial:
            cached = self._services_cache
            if (
                self._can_use_socket()
                and cached is not None
                and (time.monotonic() - cached[0]) < 1.5
            ):
                services = cached[1]
            else:
                services = self.services()
        if phone.state != "device" or not allowed(phone.serial, services):
            raise Problem("Reconnect your phone on this local network or use USB.")

    def devices(self, services=None):
        phones = parse_devices(self.run("devices", "-l"))
        if services is None:
            services = (
                self.services()
                if any(MDNS in d.serial or ":" in d.serial for d in phones)
                else {}
            )
        allowed_phones = [d for d in phones if allowed(d.serial, services)]
        return dedupe_devices(allowed_phones, services)

    def poll_state(self, invite=None, reconnect=True):
        """Single-pass device & mDNS discovery for desktop polling (at most 1 mdns call)."""
        raw_devices = parse_devices(self.run("devices", "-l"))
        need_mdns = (
            bool(invite)
            or reconnect
            or any(MDNS in d.serial or ":" in d.serial for d in raw_devices)
        )
        raw_mdns = ""
        if need_mdns:
            try:
                raw_mdns = self.run("mdns", "services")
            except Problem:
                raw_mdns = ""
        match = invite.match(raw_mdns, local_address) if invite and raw_mdns else None
        services = nearby(raw_mdns) if raw_mdns else {}
        if need_mdns:
            self._services_cache = (time.monotonic(), services)
        allowed_phones = [d for d in raw_devices if allowed(d.serial, services)]
        phones = dedupe_devices(allowed_phones, services)
        if reconnect and services:
            self.reconnect(phones, services)
        online = {d.serial.rstrip(".") for d in phones if d.state == "device"}
        visible = online | {s for s, addr in services.items() if addr in online}
        history = self.remembered() if reconnect else {}
        return phones, history, visible, match

    @property
    def history(self):
        return Preferences.path().with_name("devices.json")

    def _history_str(self):
        base = os.environ.get("XDG_CONFIG_HOME")
        if base:
            return os.path.join(base, "conway", "devices.json")
        return os.path.join(os.path.expanduser("~"), ".config", "conway", "devices.json")

    def remembered(self):
        path_str = self._history_str()
        try:
            st = os.stat(path_str)
        except OSError:
            self._remember_cache = None
            return {}
        cached = self._remember_cache
        if (
            cached is not None
            and cached[0] == path_str
            and cached[1] == st.st_mtime_ns
            and cached[2] == st.st_size
        ):
            return dict(cached[3])
        try:
            with open(path_str, encoding="utf-8") as fh:
                data = json.load(fh)
            parsed = {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
        except (ValueError, OSError):
            self._remember_cache = None
            return {}
        self._remember_cache = (path_str, st.st_mtime_ns, st.st_size, parsed)
        return dict(parsed)

    def remember(self, service, name):
        history = self.remembered()
        if name is None:
            self.retry.pop(service, None)
            if service not in history:
                return
            history.pop(service, None)
        elif history.get(service) == name:
            return
        else:
            history[service] = name
        path_str = self._history_str()
        parent = os.path.dirname(path_str)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=parent, delete=False) as out:
                tmp_name = out.name
                json.dump(history, out)
            os.replace(tmp_name, path_str)
            tmp_name = None
        finally:
            if tmp_name is not None:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        try:
            st = os.stat(path_str)
            self._remember_cache = (path_str, st.st_mtime_ns, st.st_size, dict(history))
        except OSError:
            self._remember_cache = None

    def reconnect(self, phones, services):
        # Only reconnect to a matching service already authorized via Android.
        online = {d.serial.rstrip("."): d for d in phones if d.state == "device"}
        history = self.remembered()
        now = time.monotonic()
        for service, endpoint in services.items():
            device = online.get(service) or online.get(endpoint)
            if device:
                self.remember(service, device.model)
            elif service in history and self.retry.get(service, float("-inf")) < now:
                self.retry[service] = now + 25
                try:
                    self.run("connect", local_address(endpoint), timeout=4)
                except Problem:
                    pass
                break
        return history

    def pair(self, target, secret, remember=True):
        result = self.run("pair", local_address(target), secret=secret, timeout=18)
        if "successfully paired to" not in result.lower():
            raise Problem("Pairing failed. Check the pairing port and use a fresh code.")

        guid = _GUID_RE.search(result)
        if remember and guid:
            self.remember(guid[1] + MDNS, "Paired phone")

    def connect(self, target):
        result = self.run("connect", local_address(target), timeout=15)
        if not result.strip().lower().startswith(("connected to ", "already connected to ")):
            raise Problem("Could not connect. Check the port on the main Wireless debugging screen.")

    def disconnect(self, phone, services=None, forget=True):
        """Disconnect a phone, stop companion sharing, and prevent immediate auto-reconnect."""
        # Best-effort sync to Android companion before dropping transport.
        if phone.state == "device":
            try:
                self.notify_disconnect(phone)
            except Problem:
                pass
        serial = phone.serial.rstrip(".")
        if services is None and phone.link == "Wireless":
            services = self.services()
        services = services or {}
        targets = []
        matched_services = []
        if serial in services:
            matched_services.append(serial)
            targets.extend([serial, services[serial]])
        else:
            for svc, ep in services.items():
                if ep == serial:
                    matched_services.append(svc)
                    targets.extend([svc, ep])
        if phone.link == "Wireless" and serial not in targets:
            targets.append(serial)
        # Forget / pause auto-reconnect so poll() does not immediately reconnect it.
        now = time.monotonic()
        for svc in matched_services or ([serial] if serial.endswith(MDNS) else []):
            if forget:
                self.remember(svc, None)
            self.retry[svc] = now + 300
        disconnected = False
        seen_targets = set()
        for target in targets:
            if target in seen_targets:
                continue
            seen_targets.add(target)
            try:
                self.run("disconnect", target, timeout=4)
                disconnected = True
            except Problem:
                pass
        self._services_cache = None
        ident_cache = getattr(self, "_serial_identities", None)
        if ident_cache is not None:
            ident_cache.pop(phone.serial, None)
            ident_cache.pop(serial, None)
            for target in seen_targets:
                ident_cache.pop(target, None)
        return disconnected

    def key(self, phone, name):
        self.check(phone)
        if name not in KEYS:
            raise Problem("Unsupported navigation key.")
        self.run("-s", phone.serial, "shell", "input", "-d", "0", "keyevent", "KEYCODE_" + KEYS[name])

    def shade(self, phone, name):
        self.check(phone)
        action = SHADE_ACTIONS.get(name)
        if not action:
            raise Problem("Unsupported status bar action.")
        self.run("-s", phone.serial, "shell", "cmd", "statusbar", action)

    def _scrcpy_keep_active(self):
        """Return --keep-active on scrcpy 5+ (works over Wi-Fi and USB), else --stay-awake."""
        if self._keep_active_flag is not None:
            return self._keep_active_flag
        flag = "--keep-active"
        if self.scrcpy and os.path.exists(self.scrcpy) and subprocess.run is _ORIG_SUBPROCESS_RUN:
            try:
                out = subprocess.run(
                    [self.scrcpy, "--help"],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=3,
                    check=False,
                ).stdout
                if "--keep-active" not in out:
                    flag = "--stay-awake"
            except (OSError, subprocess.SubprocessError):
                pass
        self._keep_active_flag = flag
        return flag

    def command(self, phone, prefs, app=None, recording=None, profile=None):
        self.check(phone)
        if not self.scrcpy:
            raise Problem("Install scrcpy 3.1 or newer, or run the Conway installer.")
        if not self.adb or phone.state != "device":
            raise Problem("Unlock your phone and approve debugging first.")
        size, fps, rate = PROFILES[profile or prefs.quality]
        cmd = [
            self.scrcpy,
            "--serial=" + phone.serial,
            "--window-title=Conway · " + phone.model,
            f"--max-size={size}",
            f"--max-fps={fps}",
            "--video-bit-rate=" + rate,
        ]
        if app:
            title, package = app
            if not prefs.control or not valid_package(package):
                raise Problem("Enable mouse and keyboard to launch an app.")
            cmd[2] = "--window-title=Conway · " + title
            cmd.extend(["--new-display", "--start-app=" + package])
        if recording:
            cmd.append("--record=" + str(recording))
        if not prefs.control:
            cmd.append("--no-control")
        else:
            cmd.append(self._scrcpy_keep_active())
            if prefs.dark_phone and not app:
                cmd.append("--turn-screen-off")
        if not prefs.audio or app:
            cmd.append("--no-audio")
        else:
            cmd.append("--audio-source=output")
        if not prefs.clipboard or not prefs.control:
            cmd.append("--no-clipboard-autosync")
        if prefs.on_top:
            cmd.append("--always-on-top")
        return cmd
