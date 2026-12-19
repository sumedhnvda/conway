"""Operations scoped to exactly one authorized Android device."""

import base64
import json
import os
import re
import secrets
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from .local import Problem

APK = Path(__file__).resolve().parent.parent / "android/Conway.apk"
DOWNLOAD = "/sdcard/Download/"
COMPANION = "io.conway.companion"
_NAME_MAX_BYTES = 255
_PKG_RE = re.compile(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+")
_APP_LINE_RE = re.compile(
    r"^[ \t]*[*-][ \t]+(\S[^\r\n]*?)[ \t]+([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)[ \t\r]*$",
    re.MULTILINE,
)
_LEVEL_RE = re.compile(r"\blevel: ([0-9]+)")
_RESULT_RE = re.compile(r"result=([a-zA-Z0-9+/=]+)")


def valid_package(package):
    return isinstance(package, str) and bool(_PKG_RE.fullmatch(package))


def safe_name(name):
    if (
        not isinstance(name, str)
        or not name
        or not name.strip()
        or name.startswith(".")
        or "/" in name
        or "\\" in name
        or not name.isprintable()
        or len(name.encode("utf-8")) > _NAME_MAX_BYTES
    ):
        raise Problem("Choose a regular file with a visible filename.")
    return name


def _trim_utf8(text, max_bytes):
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", "ignore")


def _candidate_name(path, index):
    if not index:
        return path.name
    tag = f" ({index})"
    stem, suffix = path.stem, path.suffix
    candidate = f"{stem}{tag}{suffix}"
    if len(candidate.encode("utf-8")) <= _NAME_MAX_BYTES:
        return candidate
    tag_bytes = len(tag.encode("utf-8"))
    suffix_bytes = len(suffix.encode("utf-8"))
    stem_budget = _NAME_MAX_BYTES - tag_bytes - suffix_bytes
    if stem_budget >= 1:
        trimmed_stem = _trim_utf8(stem, stem_budget)
        if trimmed_stem and not trimmed_stem.startswith("."):
            return f"{trimmed_stem}{tag}{suffix}"
    # Fallback when suffix itself consumes nearly all 255 bytes.
    trimmed_stem = _trim_utf8(stem, 1) or "f"
    suffix_budget = _NAME_MAX_BYTES - len(trimmed_stem.encode("utf-8")) - tag_bytes
    trimmed_suffix = _trim_utf8(suffix, suffix_budget)
    return f"{trimmed_stem}{tag}{trimmed_suffix}"


def output_path(folder, name):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / safe_name(name)
    try:
        path.touch(mode=0o600, exist_ok=False)
        return path
    except FileExistsError:
        pass
    existing = set(os.listdir(folder))
    stem, suffix = path.stem, path.suffix
    fast_fit = len(stem.encode("utf-8")) + len(suffix.encode("utf-8")) + 7 <= _NAME_MAX_BYTES
    for i in range(1, 10000):
        cand = f"{stem} ({i}){suffix}" if fast_fit else _candidate_name(path, i)
        if cand in existing:
            continue
        dest = folder / cand
        try:
            dest.touch(mode=0o600, exist_ok=False)
            return dest
        except FileExistsError:
            existing.add(cand)
            continue
    raise Problem("Choose another file name.")


def parse_apps(output):
    apps = {m.group(2): m.group(1).rstrip() for m in _APP_LINE_RE.finditer(output)}
    return sorted(((name, pkg) for pkg, name in apps.items()), key=lambda a: (a[0].casefold(), a[1]))


def quality(link, delay):
    if link != "Wireless":
        return "Sharp" if link == "USB" else "Balanced"
    return "Economy" if delay >= 120 else "Balanced"


def adapt_profile(profile, samples, ms):
    """Pure adaptive wireless quality hysteresis transition function.

    Returns (updated_samples, restart_profile) where restart_profile is
    'Economy', 'Balanced', or '' (no change).
    """
    updated = (list(samples) + [ms])[-6:]
    if len(updated) >= 3 and min(updated[-3:]) >= 150 and profile == "Balanced":
        return updated, "Economy"
    if len(updated) == 6 and max(updated) < 65 and profile == "Economy":
        return updated, "Balanced"
    return updated, ""


class Tools:
    def status(self, phone):
        self.check(phone)
        before = time.monotonic()
        info = self.run("-s", phone.serial, "shell", "dumpsys battery", timeout=3)
        ms = round((time.monotonic() - before) * 1000)
        level = _LEVEL_RE.search(info)
        battery = level[1] + "%" if level else "Unknown battery"
        if "powered: true" in info:
            battery += " · Charging"
        ident_cache = getattr(self, "_serial_identities", None)
        if ident_cache is None:
            ident_cache = {}
            self._serial_identities = ident_cache
        identity = ident_cache.get(phone.serial)
        if identity is None:
            raw_id = self.run("-s", phone.serial, "shell", "getprop", "ro.serialno").strip()
            if raw_id and raw_id != "unknown":
                identity = raw_id
                ident_cache[phone.serial] = identity
            else:
                identity = phone.serial
        return battery, ms, identity

    def apps(self, phone):
        self.check(phone)
        if not self.scrcpy:
            raise Problem("Install scrcpy 3.1 or newer for the app launcher.")
        try:
            result = subprocess.run(
                [self.scrcpy, "--serial=" + phone.serial, "--list-apps"],
                env=self.env,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=35,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise Problem("Loading apps timed out. Unlock the phone and try again.") from None
        apps = parse_apps(result.stdout + "\n" + result.stderr)
        if not apps:
            raise Problem("No launchable apps found. Check your phone and scrcpy version.")
        return apps

    def launch_app(self, phone, package):
        self.check(phone)
        if not valid_package(package):
            raise Problem("Invalid app identifier.")
        self.run(
            "-s",
            phone.serial,
            "shell",
            "monkey",
            "-p",
            package,
            "-c",
            "android.intent.category.LAUNCHER",
            "1",
        )

    def capture(self, phone, folder):
        self.check(phone)
        data = None
        exec_bytes = getattr(self, "_exec_bytes", None)
        if exec_bytes is not None:
            data = exec_bytes(phone.serial, "screencap -p", timeout=15)
        if data is None:
            try:
                data = subprocess.check_output(
                    [self.adb, "-s", phone.serial, "exec-out", "screencap", "-p"],
                    env=self.env,
                    timeout=15,
                    stderr=subprocess.DEVNULL,
                )
            except subprocess.SubprocessError:
                raise Problem("Screenshot failed. Check your phone connection.") from None
        if (
            len(data) < 33
            or not data.startswith(b"\x89PNG\r\n\x1a\n")
            or data[12:16] != b"IHDR"
            or not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")
        ):
            raise Problem("Android returned an incomplete screenshot.")
        path = output_path(folder, time.strftime("Conway %Y-%m-%d %H.%M.%S.png"))
        path.write_bytes(data)
        return path

    def downloads(self, phone):
        self.check(phone)
        out = self.run(
            "-s", phone.serial, "shell", "find /sdcard/Download -maxdepth 1 -type f -print0", timeout=12
        )
        names = []
        prefix_len = len(DOWNLOAD)
        for entry in out.split("\0"):
            if entry.startswith(DOWNLOAD):
                try:
                    names.append(safe_name(entry[prefix_len:]))
                except Problem:
                    pass
        return sorted(names, key=str.casefold)

    def send_files(self, phone, paths):
        if not paths:
            return []
        existing_folded = {n.casefold() for n in self.downloads(phone)}
        names = []
        for path in paths:
            if not path.is_file() or path.is_symlink():
                raise Problem("Only regular local files can be sent.")
            name = safe_name(path.name)
            while name.casefold() in existing_folded:
                name = _candidate_name(path, secrets.token_hex(3))
            self.check(phone)
            temp = DOWNLOAD + ".conway-" + secrets.token_hex(12)
            dest = shlex.quote(DOWNLOAD + name)
            try:
                self.run("-s", phone.serial, "push", str(path.absolute()), temp, timeout=900)
                self.run("-s", phone.serial, "shell", f"mv -n {temp} {dest} && test ! -e {temp}")
            finally:
                try:
                    self.run("-s", phone.serial, "shell", "rm", "-f", temp)
                except Problem:
                    pass
            existing_folded.add(name.casefold())
            names.append(name)
        return names

    def receive(self, phone, name, folder):
        safe_name(name)
        if name not in self.downloads(phone):
            raise Problem("This file is no longer available. Refresh Downloads.")
        path = output_path(folder, name)
        try:
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                part = Path(tmp) / "incoming"
                self.run("-s", phone.serial, "pull", DOWNLOAD + name, str(part), timeout=900)
                if not part.is_file() or part.is_symlink():
                    raise Problem("Android did not return a regular file.")
                part.chmod(0o600)
                part.replace(path)
            return path
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def notify_setup(self, phone):
        """Best-effort signal on a new connection. Never install or start an activity."""
        self.check(phone)
        self.run(
            "-s", phone.serial, "shell", "content", "call", "--uri", "content://" + COMPANION,
            "--method", "linked", "--arg", phone.link, timeout=3,
        )

    def notify_disconnect(self, phone):
        """Best-effort signal telling the Android companion to stop sharing and reset state."""
        self.check(phone)
        self.run(
            "-s", phone.serial, "shell", "content", "call", "--uri", "content://" + COMPANION,
            "--method", "unlinked", timeout=3,
        )

    def install_companion(self, phone):
        self.check(phone)
        result = self.run("-s", phone.serial, "install", "-r", str(APK), timeout=100)
        if "Success" not in result:
            raise Problem("Approve the Conway installation on the phone and retry.")
        self.run(
            "-s", phone.serial, "shell", "am", "start", "-a", COMPANION + ".ALERTS",
            "-n", COMPANION + "/.MainActivity",
        )

    def companion(self, phone, action=None):
        self.check(phone)
        if action is None:
            # Read-only inbox poll has no user secret; run over ADB smartsocket with zero subprocess fork.
            result = self.run(
                "-s",
                phone.serial,
                "shell",
                "content",
                "call",
                "--uri",
                "content://" + COMPANION,
                "--method",
                "inbox",
                timeout=8,
            )
        else:
            encoded = base64.urlsafe_b64encode(json.dumps(action, ensure_ascii=False).encode()).decode()
            cmd = f"content call --uri content://{COMPANION} --method action --arg {encoded}"
            # Keep typed replies strictly out of desktop process arguments.
            result = self.run("-s", phone.serial, "shell", "-T", "sh", secret=cmd, timeout=8)
        match = _RESULT_RE.search(result)
        if not match:
            raise Problem("Install or open the Conway companion on your phone.")
        try:
            data = json.loads(base64.b64decode(match[1]))
        except (ValueError, TypeError):
            raise Problem("Unexpected Android companion response.") from None
        if not isinstance(data, dict) or data.get("error") or (action is not None and not data.get("ok")):
            raise Problem("This action is unavailable. Unlock your phone and refresh alerts.")
        return data
