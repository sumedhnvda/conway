import argparse
import getpass
import subprocess
import sys

from . import VERSION
from .bridge import PROFILES, Bridge, Preferences, Problem, pairing_code
from .tools import quality


def main():
    parser = argparse.ArgumentParser(
        prog="conway",
        description="Mirror an Android phone from Linux. Run without arguments for the desktop app.",
    )
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="action")
    commands.add_parser("devices", help="list Android devices")
    for name in ("pair", "connect"):
        commands.add_parser(name, help=f"{name} using the phone's IP:PORT").add_argument("address")
    disc = commands.add_parser("disconnect", help="disconnect a paired phone and stop alert sharing")
    disc.add_argument("serial", nargs="?")
    mirror = commands.add_parser("mirror", help="open the selected phone in its own window")
    mirror.add_argument("serial", nargs="?")
    mirror.add_argument("--view-only", action="store_true")
    mirror.add_argument("--quality", choices=PROFILES)
    args = parser.parse_args()
    if not args.action:
        try:
            from .desktop import launch
        except (ImportError, ValueError) as exc:
            raise Problem(f"Install GTK 4 and Python GObject for desktop mode. {exc}") from None
        return launch()

    bridge = Bridge()
    if args.action == "devices":
        for device in bridge.devices():
            print(device.serial, device.state, device.model, device.link, sep="\t")
    elif args.action == "pair":
        bridge.pair(
            args.address,
            pairing_code(getpass.getpass("Android pairing code: ")),
            Preferences.load().reconnect,
        )
        print("Paired. If the phone does not appear, use conway connect with the main debugging port.")
    elif args.action == "connect":
        bridge.connect(args.address)
        print("Connected. Run conway devices to check authorization.")
    elif args.action == "disconnect":
        phones = [d for d in bridge.devices() if args.serial in (None, d.serial)]
        if len(phones) != 1:
            raise Problem("Select one phone by serial. Run conway devices to list phones.")
        bridge.disconnect(phones[0], forget=True)
        print(f"Disconnected {phones[0].model}.")
    elif args.action == "mirror":
        phones = [d for d in bridge.devices() if d.state == "device" and args.serial in (None, d.serial)]
        if len(phones) != 1:
            raise Problem("Select one authorized phone by serial. Run conway devices to list phones.")
        prefs = Preferences.load()
        if args.view_only:
            prefs.control = False
        if args.quality:
            prefs.quality = args.quality
        if prefs.quality == "Adaptive":
            prefs.quality = quality(phones[0].link, bridge.status(phones[0])[1])
        return subprocess.call(bridge.command(phones[0], prefs), env=bridge.env)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Problem, OSError) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(130)
