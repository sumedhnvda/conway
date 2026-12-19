"""Run against a test emulator with Conway installed and Wireless debugging off.

Exercise the actual accessibility tree and system Back without changing system
settings, making a new pairing or enabling notification sharing.
"""
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

PACKAGE = "io.conway.companion"


def check_setup(serial):
    if not re.fullmatch(r"emulator-[0-9]+", serial):
        raise ValueError("Pass a test emulator serial")

    def adb(*args):
        return subprocess.check_output(["adb", "-s", serial, *args], timeout=12).decode()

    def launch():
        adb("shell", "am", "start", "-W", "-n", PACKAGE + "/.MainActivity")

    def screen():
        time.sleep(0.35)
        xml = adb("exec-out", "uiautomator", "dump", "/dev/tty")
        tree = ET.fromstring(xml.split("</hierarchy>")[0] + "</hierarchy>")
        nodes = {}
        for node in tree.iter("node"):
            if node.get("package") != PACKAGE:
                continue
            for name in ("text", "content-desc"):
                if node.get(name):
                    nodes[node.get(name)] = node
        return nodes

    def tap(label, nodes):
        assert label in nodes, (label, list(nodes))
        x1, y1, x2, y2 = map(int, re.findall(r"\d+", nodes[label].get("bounds")))
        adb("shell", "input", "tap", str((x1 + x2) // 2), str((y1 + y2) // 2))
        return screen()

    def back():
        adb("shell", "input", "keyevent", "BACK")
        return screen()

    def linked(transport):
        adb("shell", "content", "call", "--uri", "content://" + PACKAGE,
            "--method", "linked", "--arg", transport)
        return screen()

    assert adb("shell", "getprop", "ro.kernel.qemu").strip() == "1"
    assert adb("shell", "settings", "get", "global", "adb_wifi_enabled").strip() != "1"
    launch()
    nodes = screen()
    if "Close" in nodes:
        nodes = tap("Close", nodes)
    nodes = tap("Pair via Wi-Fi", nodes)
    if "Turn on Developer options" in nodes:
        nodes = tap("It’s on  ·  Next", nodes)
    assert "Turn on Wireless debugging" in nodes
    nodes = tap("It’s on  ·  Next", nodes)
    assert "Pair with your laptop" in nodes
    assert "WHERE TO SCAN IN SETTINGS" in nodes
    nodes = tap("6-digit code", nodes)
    assert "WHERE TO FIND THE CODE IN SETTINGS" in nodes
    adb("shell", "am", "force-stop", PACKAGE)
    launch()
    assert "WHERE TO FIND THE CODE IN SETTINGS" in screen()
    nodes = tap("QR code", screen())
    assert "WHERE TO SCAN IN SETTINGS" in nodes
    nodes = tap("Alerts", nodes)
    assert "Sharing is off" in nodes
    nodes = tap("Connect", nodes)
    assert "Pair with your laptop" in nodes
    assert "Pair with your laptop" in linked("USB")
    nodes = linked("Wireless")
    assert "Your laptop found this phone" in nodes
    nodes = tap("Done", nodes)
    nodes = tap("Use a USB cable", nodes)
    if "Turn on Developer options" in nodes:
        nodes = tap("It’s on  ·  Next", nodes)
    assert "Turn on USB debugging" in nodes
    assert "Turn on USB debugging" in linked("Wireless")
    nodes = linked("USB")
    assert "Your laptop found this phone" in nodes
    nodes = tap("Done", nodes)
    nodes = tap("Already paired? Reconnect", nodes)
    assert "Reconnect over Wi-Fi" in nodes
    nodes = tap("Done  ·  Check laptop", nodes)
    assert "Check Conway on your laptop" in nodes
    assert "Reconnect over Wi-Fi" in back()
    assert "Pair via Wi-Fi" in back()
    print("Android streamlined setup, Back, resume, segmented QR/code toggle, optional alerts, USB and reconnect passed.")


if __name__ == "__main__":
    check_setup(sys.argv[1])
