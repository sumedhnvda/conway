import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from conway import bridge, qr
from conway.__main__ import main


class Connections(unittest.TestCase):
    def setUp(self):
        self.bridge = bridge.Bridge()
        self.bridge.adb = "/fake/adb"
        self.bridge.scrcpy = "/fake/scrcpy"

    def test_local_addresses(self):
        for addr in (
            "192.168.1.1:5556",
            "172.16.0.1:1",
            "192.168.20.20:65535",
            "10.0.0.1:41289",
            "[fd55:abcd::1]:32109",
        ):
            self.assertEqual(bridge.address(" " + addr + " "), addr)

    def test_reject_public_or_corrupt_endpoints(self):
        for addr in (
            "",
            "1.1.1.1:1337",
            "100.128.0.1:1234",
            "100.90.43.5:65535",
            "[fd7a:115c:a1e0::1]:32109",
            "192.168.1.1:0",
            "192.168.1.1:65536",
            "10.0.0.1:4000;echo",
            "host:5555",
            "127.0.0.1:5555",
            "--help",
            "[::1]:5555",
        ):
            with self.subTest(addr=addr), self.assertRaises(bridge.Problem):
                bridge.address(addr)

    def test_qr_match_specific_invitation(self):
        invite = bridge.Invitation.new()
        other = bridge.Invitation.new()
        self.assertNotEqual(invite.secret, other.secret)
        self.assertEqual(invite.payload(), f"WIFI:T:ADB;S:{invite.name};P:{invite.secret};;")
        output = f"""List of discovered mdns services
        {other.name} _adb-tls-pairing._tcp 10.1.2.3:30001
        {invite.name} _adb-tls-connect._tcp 10.1.2.3:30002
        {invite.name} _adb-tls-pairing._tcp 8.8.8.8:31337
        """
        self.assertIsNone(invite.match(output))
        output += f"{invite.name}\t_adb-tls-pairing._tcp.\t10.1.2.3:30003"
        self.assertEqual(invite.match(output), "10.1.2.3:30003")

    def test_qr_quiet_zone(self):
        try:
            side, pixels = qr.raster(bridge.Invitation.new().payload())
        except OSError:
            self.skipTest("libqrencode unavailable")
        self.assertEqual(len(pixels), side * side * 3)
        self.assertEqual(pixels[: side * 12], b"\xff" * (side * 12))
        self.assertIn(0, pixels)

    def test_pin(self):
        self.assertEqual(bridge.pairing_code("001923"), "001923")
        for pin in ["12345", "", "1234567", "abcdef", "１２３４５６"]:
            with self.assertRaises(bridge.Problem):
                bridge.pairing_code(pin)

    @patch("subprocess.run")
    @patch("conway.bridge.local_address", new=bridge.address)
    def test_secret_on_stdin(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "Successfully paired to 10.0.0.1:40730")
        self.bridge.pair("10.0.0.1:40730", "004231")
        self.assertEqual(run.call_args.args[0], ["/fake/adb", "pair", "10.0.0.1:40730"])
        self.assertEqual(run.call_args.kwargs["input"], "004231\n")

    @patch("subprocess.run")
    @patch("conway.bridge.local_address", new=bridge.address)
    def test_errors_even_when_adb_exits_zero(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "failed to connect to 10.0.0.1:40000")
        with self.assertRaises(bridge.Problem):
            self.bridge.connect("10.0.0.1:40000")
        with self.assertRaises(bridge.Problem):
            self.bridge.pair("10.0.0.1:40000", "111111")
        run.return_value = subprocess.CompletedProcess([], 0, "already connected to 10.0.0.1:40000")
        self.bridge.connect("10.0.0.1:40000")

    @patch("subprocess.run", side_effect=subprocess.TimeoutExpired("adb", 6))
    def test_timeout_and_missing_tool(self, run):
        with self.assertRaisesRegex(bridge.Problem, "respond"):
            self.bridge.devices()
        self.bridge.adb = None
        with self.assertRaisesRegex(bridge.Problem, "missing"):
            self.bridge.devices()

    def test_devices(self):
        devices = bridge.parse_devices("""List of devices attached
* daemon started successfully
SX01 device usb:1-4 product:blue model:Pixel_6 device:blue transport_id:3
SX02 unauthorized usb:1-3
adb-JK-LM._adb-tls-connect._tcp device model:Pixel_8
10.1.2.3:44444 offline
???????? no permissions (user in plugdev group)
""")
        self.assertEqual(len(devices), 5)
        self.assertEqual(devices[0].model, "Pixel 6")
        self.assertEqual(devices[2].link, "Wireless")
        self.assertIn("udev", devices[-1].hint)
        for phone in [devices[1], devices[3], devices[4]]:
            with self.assertRaises(bridge.Problem):
                self.bridge.command(phone, bridge.Preferences())

    def test_single_selected_device(self):
        d = bridge.Device("AB-C", "device", "A phone")
        cmd = self.bridge.command(d, bridge.Preferences())
        self.assertIn("--serial=AB-C", cmd)
        self.assertNotIn("--no-clipboard-autosync", cmd)
        self.assertIn("--audio-source=output", cmd)
        self.assertNotIn("--no-audio", cmd)
        self.assertNotIn("--no-control", cmd)
        with patch.object(self.bridge, "run") as run:
            self.bridge.key(d, "Home")
            run.assert_called_once_with(
                "-s", "AB-C", "shell", "input", "-d", "0", "keyevent", "KEYCODE_HOME"
            )

    def test_clipboard_defaults_on_and_respects_saved_choice(self):
        phone = bridge.Device("usb123", "device", "Phone")
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, XDG_CONFIG_HOME=config):
            prefs = bridge.Preferences.load()
            self.assertTrue(prefs.clipboard)
            self.assertNotIn("--no-clipboard-autosync", self.bridge.command(phone, prefs))
            prefs.clipboard = False
            prefs.save()
            self.assertIn("--no-clipboard-autosync", self.bridge.command(phone, bridge.Preferences.load()))

    def test_audio_defaults_to_laptop_and_respects_saved_choice(self):
        phone = bridge.Device("usb123", "device", "Phone")
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, XDG_CONFIG_HOME=config):
            prefs = bridge.Preferences.load()
            self.assertTrue(prefs.audio)
            cmd = self.bridge.command(phone, prefs)
            self.assertIn("--audio-source=output", cmd)
            self.assertNotIn("--no-audio", cmd)
            prefs.audio = False
            prefs.save()
            cmd_off = self.bridge.command(phone, bridge.Preferences.load())
            self.assertIn("--no-audio", cmd_off)
            self.assertNotIn("--audio-source=output", cmd_off)

    def test_dedupe_wireless_mdns_and_ip_entries(self):
        svc = "adb-RZGL727VTRA-KITMIw._adb-tls-connect._tcp"
        ip = "192.168.0.100:42173"
        phones = [
            bridge.Device(ip, "device", "SM S942B"),
            bridge.Device(svc, "device", "SM S942B"),
            bridge.Device("emulator-5588", "device", "Emulator"),
        ]
        deduped = bridge.dedupe_devices(phones, {svc: ip})
        self.assertEqual([d.serial for d in deduped], [svc, "emulator-5588"])

    def test_main_mirror_defaults_to_dark_screen_but_respects_saved_choice(self):
        phone = bridge.Device("usb123", "device", "Phone")
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, XDG_CONFIG_HOME=config):
            prefs = bridge.Preferences.load()
            cmd = self.bridge.command(phone, prefs)
            self.assertIn("--turn-screen-off", cmd)
            self.assertTrue("--keep-active" in cmd or "--stay-awake" in cmd)
            app = ("Files", "org.example.files")
            app_cmd = self.bridge.command(phone, prefs, app)
            self.assertNotIn("--turn-screen-off", app_cmd)
            self.assertTrue("--keep-active" in app_cmd or "--stay-awake" in app_cmd)
            prefs.dark_phone = False
            prefs.save()
            lit_cmd = self.bridge.command(phone, bridge.Preferences.load())
            self.assertNotIn("--turn-screen-off", lit_cmd)
            self.assertTrue("--keep-active" in lit_cmd or "--stay-awake" in lit_cmd)

    def test_mirror_uses_conway_icons(self):
        self.assertEqual(self.bridge.env["SDL_APP_ID"], "io.conway.Mirror")
        for name in ("scrcpy.png", "disconnected.png", "io.conway.Mirror.png"):
            icon = bridge.Path(self.bridge.env["SCRCPY_ICON_DIR"]) / name
            self.assertEqual(icon.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_setup_notice_uses_selected_authorized_device_without_alerts(self):
        phone = bridge.Device("usb123", "device", "Phone")
        with patch.object(self.bridge, "run") as run:
            self.bridge.notify_setup(phone)
            run.assert_called_once_with(
                "-s", "usb123", "shell", "content", "call", "--uri",
                "content://io.conway.companion", "--method", "linked", "--arg", "USB", timeout=3,
            )
            with self.assertRaises(bridge.Problem):
                self.bridge.notify_setup(bridge.Device("usb123", "unauthorized", "Phone"))
            self.assertEqual(run.call_count, 1)

    def test_view_only(self):
        d = bridge.Device("a", "device", "Phone")
        prefs = bridge.Preferences(control=False, clipboard=True, dark_phone=True, quality="Economy")
        cmd = self.bridge.command(d, prefs)
        self.assertIn("--no-control", cmd)
        self.assertIn("--no-clipboard-autosync", cmd)
        self.assertIn("--max-fps=30", cmd)
        self.assertNotIn("--turn-screen-off", cmd)
        self.assertNotIn("--keep-active", cmd)
        self.assertNotIn("--stay-awake", cmd)

    @patch("sys.argv", ["conway", "mirror"])
    @patch.object(bridge.Bridge, "devices", return_value=bridge.parse_devices("abc device\ndef device"))
    def test_cli_ambiguous(self, devices):
        with self.assertRaisesRegex(bridge.Problem, "one authorized"):
            main()

    def test_preferences(self):
        with tempfile.TemporaryDirectory() as config, patch.dict(os.environ, XDG_CONFIG_HOME=config):
            prefs = bridge.Preferences(audio=True, quality="Sharp")
            prefs.save()
            self.assertEqual(bridge.Preferences.load(), prefs)
            path = prefs.path()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for bad in ('{"control": "false", "quality": []}', "[]", "not JSON"):
                path.write_text(bad)
                self.assertEqual(bridge.Preferences.load(), bridge.Preferences())


if __name__ == "__main__":
    unittest.main()
