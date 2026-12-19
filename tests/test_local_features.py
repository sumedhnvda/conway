import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from conway import local
from conway.bridge import Bridge, Device, Preferences, Problem
from conway.tools import output_path, parse_apps, quality, safe_name


class LocalOnly(unittest.TestCase):
    @patch("conway.local.Path.exists", return_value=True)
    @patch("conway.local.ip_info")
    def test_physical_subnet(self, ip, exists):
        nic = {"link_type": "ether", "addr_info": [{"local": "192.168.1.4", "prefixlen": 24}]}
        for host in ("192.168.2.30", "192.168.1.4", "192.168.1.0", "192.168.1.255", "192.168.1.30"):
            ip.side_effect = [[{"dev": "wlan0"}], [nic]]
            if host.endswith("1.30"):
                self.assertEqual(local.local_address(host + ":1234"), host + ":1234")
            else:
                with self.assertRaises(Problem):
                    local.local_address(host + ":1234")

    @patch("conway.local.Path.exists", return_value=False)
    @patch("conway.local.ip_info")
    def test_no_tunnel_or_gateway(self, ip, exists):
        for route in [
            {"dev": "tun0"},
            {"dev": "wlan0", "gateway": "192.168.1.1"},
            {"dev": "lo", "type": "local"},
        ]:
            ip.return_value = [route]
            with self.assertRaises(Problem):
                local.local_address("10.20.30.4:5000")

    def test_reject_existing_nonlocal_adb_and_unresolved_network_devices(self):
        bridge = Bridge()
        with patch.object(
            bridge,
            "run",
            return_value="100.80.1.2:33799 device\n192.0.2.5:5000 device\nfoo._adb-tls-connect._tcp device\nusb01 device",
        ):
            self.assertEqual([d.serial for d in bridge.devices()], ["usb01"])
        with self.assertRaises(Problem):
            bridge.command(Device("100.78.1.3:33333", "device", "Untrusted"), Preferences())

    @patch("conway.local.local_address", new=local.address)
    def test_discovery_filters_by_service_and_network(self):
        services = local.nearby("""phone _adb-tls-connect._tcp 192.168.1.30:33003
        other _adb-tls-connect._tcp 100.64.12.1:32000
        ignore _adb-tls-pairing._tcp 192.168.1.30:33002""")
        self.assertTrue(local.allowed("phone" + local.MDNS, services))
        self.assertEqual(list(services.values()), ["192.168.1.30:33003"])

    @patch("conway.bridge.local_address", new=local.address)
    def test_paired_only_reconnect_changed_port_and_forget(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, XDG_CONFIG_HOME=temp):
            b = Bridge()
            service = "adb-abc-de" + local.MDNS
            with patch.object(
                b, "run", return_value="Successfully paired to 10.0.0.4:32123 [guid=adb-abc-de]"
            ) as run:
                b.pair("10.0.0.4:32123", "123456")
                self.assertIn(service, b.remembered())
                self.assertNotIn("123456", b.history.read_text())
                run.reset_mock()
                devices = {"other" + local.MDNS: "10.0.0.10:31000", service: "10.0.0.4:40123"}
                b.reconnect([], devices)
                b.reconnect([], devices)
                run.assert_called_once_with("connect", "10.0.0.4:40123", timeout=4)
                b.remember(service, None)
                self.assertEqual(b.remembered(), {})


class Features(unittest.TestCase):
    def setUp(self):
        self.b = Bridge()
        self.b.adb = "adb"
        self.b.scrcpy = "scrcpy"
        self.d = Device("phone1", "device", "Phone")

    def test_apps(self):
        apps = parse_apps(" * Clock   org.clock.app\n - My app   io.example.myapp\nINFO: ignored")
        self.assertEqual(apps, [("Clock", "org.clock.app"), ("My app", "io.example.myapp")])
        args = self.b.command(self.d, Preferences(), app=apps[0])
        self.assertIn("--new-display", args)
        self.assertIn("--start-app=org.clock.app", args)
        with self.assertRaises(Problem):
            self.b.command(self.d, Preferences(control=False), app=apps[0])

    def test_record_and_adapt(self):
        self.assertIn(
            "--record=/tmp/Session one.mkv",
            self.b.command(self.d, Preferences(), recording="/tmp/Session one.mkv"),
        )
        self.assertEqual(quality("Wireless", 20), "Balanced")
        self.assertEqual(quality("Wireless", 255), "Economy")
        self.assertEqual(quality("USB", 12), "Sharp")

    def test_local_copy_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            a = output_path(folder, "report.txt")
            a.write_text("original")
            new = output_path(folder, "report.txt")
            self.assertEqual(a.read_text(), "original")
            self.assertEqual(new.name, "report (1).txt")
            self.assertEqual(new.stat().st_mode & 0o777, 0o600)
        for name in ["../bad", "a/b", ".hidden", "x\ny", "", "/etc/passwd"]:
            with self.assertRaises(Problem):
                safe_name(name)

    def test_failed_download_no_partial_copy(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(self.b, "downloads", return_value=["x"]),
            patch.object(self.b, "run", side_effect=Problem("disconnected")),
        ):
            with self.assertRaises(Problem):
                self.b.receive(self.d, "x", Path(temp))
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_companion_response_and_reply_transport(self):
        resp = base64.b64encode(json.dumps({"ok": True}).encode()).decode()
        with patch.object(self.b, "run", return_value=f"Result: Bundle[{{result={resp}}}]") as run:
            self.assertTrue(self.b.companion(self.d, {"message": "test words"})["ok"])
            self.assertEqual(run.call_args.args, ("-s", "phone1", "shell", "-T", "sh"))
            self.assertNotIn("test words", run.call_args.kwargs["secret"])
        with patch.object(self.b, "run", return_value="provider not found"), self.assertRaises(Problem):
            self.b.companion(self.d)

    def test_battery_and_identity(self):
        with patch.object(self.b, "run", side_effect=["AC powered: true\nlevel: 63", "ABC"]):
            battery, delay, serial = self.b.status(self.d)
            self.assertEqual(battery, "63% · Charging")
            self.assertEqual(serial, "ABC")
            self.assertGreaterEqual(delay, 0)


if __name__ == "__main__":
    unittest.main()
