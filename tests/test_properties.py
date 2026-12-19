"""Property-based tests turning every bug ever fixed in Conway into a randomized property.

Uses a self-contained deterministic generator + shrinking engine (zero external deps)
so `python3 -m unittest discover -s tests` runs everywhere out of the box.
"""

import base64
import ipaddress
import json
import os
import random
import re
import socket
import string
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from conway import bridge, local, qr, tools, tray
from conway.__main__ import main


def shrink_value(val):
    """Yield simpler candidate values for minimal counterexample reporting."""
    if isinstance(val, int) and not isinstance(val, bool):
        if val != 0:
            yield 0
            if val < 0:
                yield -val
            half = val // 2
            if half != val:
                yield half
            step = val - 1 if val > 0 else val + 1
            if step != val:
                yield step
    elif isinstance(val, str) and val:
        yield ""
        n = len(val)
        if n > 1:
            yield val[: n // 2]
            yield val[n // 2 :]
            yield val[:-1]
            yield val[1:]
    elif isinstance(val, list) and val:
        yield []
        n = len(val)
        if n > 1:
            yield val[: n // 2]
            yield val[n // 2 :]
            yield val[:-1]
            yield val[1:]
    elif isinstance(val, tuple):
        for i, item in enumerate(val):
            for s in shrink_value(item):
                yield val[:i] + (s,) + val[i + 1 :]


def forall(gen, prop, trials=150, seed=20261219):
    """Run `prop(sample)` across `trials` generated samples; shrink any failure."""
    rng = random.Random(seed)
    for idx in range(trials):
        sample = gen(rng)
        try:
            prop(sample)
        except AssertionError as exc:
            best = sample
            best_err = exc
            for _ in range(40):
                improved = False
                for cand in shrink_value(best):
                    try:
                        prop(cand)
                    except AssertionError as sub_exc:
                        best = cand
                        best_err = sub_exc
                        improved = True
                        break
                if not improved:
                    break
            raise AssertionError(
                f"Property failed on trial {idx} (seed={seed}); shrunk counterexample={best!r}: {best_err}"
            ) from best_err


def _rand_private_ipv4(rng):
    choice = rng.randrange(4)
    if choice == 0:
        return (10 << 24) | rng.randrange(1 << 24)
    if choice == 1:
        return (172 << 24) | (16 << 16) | rng.randrange(1 << 20)
    if choice == 2:
        return (192 << 24) | (168 << 16) | rng.randrange(1 << 16)
    return (169 << 24) | (254 << 16) | rng.randrange(1 << 16)


def _rand_nonlocal_ipv4(rng):
    choice = rng.randrange(6)
    if choice == 0:  # Tailscale CGNAT 100.64.0.0/10 (Bug #1)
        return (100 << 24) | (64 << 16) | rng.randrange(1 << 22)
    if choice == 1:  # Loopback 127.0.0.0/8 (Bug #2)
        return (127 << 24) | rng.randrange(1 << 24)
    if choice == 2:  # Unspecified 0.0.0.0/8
        return rng.randrange(1 << 24)
    if choice == 3:  # Multicast/Reserved 224.0.0.0+
        return (224 << 24) | rng.randrange(32 << 24)
    if choice == 4:  # Public unicast
        while True:
            v = rng.randrange(1 << 32)
            if not local._is_allowed_ipv4_int(v):
                return v
    return (198 << 24) | (51 << 16) | (100 << 8) | rng.randrange(256)


def _rand_allowed_ipv6(rng):
    while True:
        v = (0x7E << 121) | rng.randrange(1 << 121)
        if (v >> 80) != 0xFD7A115CA1E0:
            return v


def _rand_tailscale_ipv6(rng):
    return (0xFD7A115CA1E0 << 80) | rng.randrange(1 << 80)


def _rand_str(rng, alphabet, min_len=0, max_len=24):
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(min_len, max_len)))


class HistoricalBugProperties(unittest.TestCase):
    """Every bug fixed in v0.1.0, v0.2.0, and formal counterexample audit as a property test."""

    # Bug #1 + CE-1 + CE-2: Tailscale IPv4/IPv6, public IPs, bracketed IPv4, unbracketed IPv6
    def test_prop_address_accepts_all_valid_private_and_is_idempotent(self):
        def gen(rng):
            port = rng.randint(1, 65535)
            pad_l = " " * rng.randint(0, 3)
            pad_r = " " * rng.randint(0, 3)
            if rng.random() < 0.5:
                ip = str(ipaddress.IPv4Address(_rand_private_ipv4(rng)))
                return f"{pad_l}{ip}:{port}{pad_r}", 4, ip, port
            ip_obj = ipaddress.IPv6Address(_rand_allowed_ipv6(rng))
            raw = ip_obj.exploded if rng.random() < 0.4 else str(ip_obj)
            if rng.random() < 0.3:
                raw = raw.upper()
            return f"{pad_l}[{raw}]:{port}{pad_r}", 6, str(ip_obj), port

        def prop(sample):
            text, ver, canon_ip, port = sample
            res = local.address(text)
            expected = f"{canon_ip}:{port}" if ver == 4 else f"[{canon_ip}]:{port}"
            self.assertEqual(res, expected)
            self.assertEqual(local.address(res), res)  # Idempotence

        forall(gen, prop, trials=300, seed=101)

    def test_prop_address_rejects_tailscale_public_loopback_and_malformed_brackets(self):
        def gen(rng):
            kind = rng.randrange(8)
            port = rng.randint(1, 65535)
            if kind == 0:  # Tailscale IPv4 / loopback / public
                return f"{ipaddress.IPv4Address(_rand_nonlocal_ipv4(rng))}:{port}"
            if kind == 1:  # Tailscale IPv6 (Bug #1)
                return f"[{ipaddress.IPv6Address(_rand_tailscale_ipv6(rng))}]:{port}"
            if kind == 2:  # Bracketed IPv4 (CE-1)
                return f"[{ipaddress.IPv4Address(_rand_private_ipv4(rng))}]:{port}"
            if kind == 3:  # Unbracketed IPv6 with port (CE-2)
                return f"{ipaddress.IPv6Address(_rand_allowed_ipv6(rng))}:{port}"
            if kind == 4:  # Zone ID (%)
                return f"[{ipaddress.IPv6Address(_rand_allowed_ipv6(rng))}%eth0]:{port}"
            if kind == 5:  # Out-of-range or non-ASCII port (Bug #5)
                bad_port = rng.choice(["0", "65536", "99999", "-1", "１２３４", "80;sh", ""])
                return f"192.168.1.5:{bad_port}"
            if kind == 6:  # Public / link-local / loopback / IPv4-mapped IPv6
                v6 = rng.choice(["::1", "::", "fe80::1", "2001:db8::1", "::ffff:192.168.1.5", "ff02::1"])
                return f"[{v6}]:{port}"
            return f"192.168.1.5]:{port}" if rng.random() < 0.5 else f"[192.168.1.5:{port}"

        def prop(addr_str):
            with self.assertRaises(local.Problem):
                local.address(addr_str)

        forall(gen, prop, trials=300, seed=102)

    # Bug #2 + CE-4 + CE-5 + CE-21: Local subnet, self IP (incl. non-canonical IPv6), gateway, tunnel, malformed addr_info
    def test_prop_local_address_subnet_and_self_exclusion(self):
        def gen(rng):
            if rng.random() < 0.5:
                prefix = rng.randint(16, 29)
                base = (192 << 24) | (168 << 16) | (rng.randrange(256) << 8)
                net = ipaddress.IPv4Network((base, prefix), strict=False)
                hosts = list(net.hosts())
                self_ip = rng.choice(hosts)
                mode = rng.choice(["peer", "self", "network", "broadcast", "other_net", "gateway", "virtual"])
                if mode == "peer" and len(hosts) >= 2:
                    target = rng.choice([h for h in hosts if h != self_ip])
                    expect_ok = True
                elif mode == "self":
                    target, expect_ok = self_ip, False
                elif mode == "network":
                    target, expect_ok = net.network_address, False
                elif mode == "broadcast":
                    target, expect_ok = net.broadcast_address, False
                elif mode == "other_net":
                    target = ipaddress.IPv4Address(int(net.network_address) ^ (1 << (32 - prefix)))
                    expect_ok = False
                else:
                    target = rng.choice([h for h in hosts if h != self_ip]) if len(hosts) >= 2 else self_ip
                    expect_ok = False
                port = rng.randint(1, 65535)
                return (f"{target}:{port}", str(self_ip), prefix, mode, expect_ok)
            else:
                prefix = 64
                net_int = ((0x7E << 121) | (rng.randrange(1 << 57) << 64))
                if (net_int >> 80) == 0xFD7A115CA1E0:
                    net_int ^= 1 << 80
                net = ipaddress.IPv6Network((net_int, prefix), strict=True)
                self_ip = ipaddress.IPv6Address(net_int + rng.randint(1, 1000))
                # Non-canonical exploded uppercase form tests CE-4!
                self_repr = self_ip.exploded.upper()
                mode = rng.choice(["peer", "self", "network", "broadcast"])
                if mode == "peer":
                    target = ipaddress.IPv6Address(net_int + rng.randint(1001, 2000))
                    expect_ok = True
                elif mode == "self":
                    target, expect_ok = self_ip, False
                elif mode == "network":
                    target, expect_ok = net.network_address, False
                else:
                    target, expect_ok = net.broadcast_address, False
                port = rng.randint(1, 65535)
                return (f"[{target}]:{port}", self_repr, prefix, mode, expect_ok)

        def prop(sample):
            endpoint, self_repr, prefix, mode, expect_ok = sample
            route = {"dev": "wlan0"}
            if mode == "gateway":
                route["gateway"] = "192.168.1.1"
            nic = {"link_type": "ether", "addr_info": [{"local": self_repr, "prefixlen": prefix}]}
            with patch("conway.local.Path.exists", return_value=(mode != "virtual")), patch(
                "conway.local.ip_info", side_effect=[[route], [nic]]
            ):
                if expect_ok:
                    self.assertEqual(local.local_address(endpoint), local.address(endpoint))
                else:
                    with self.assertRaises(local.Problem):
                        local.local_address(endpoint)

        forall(gen, prop, trials=200, seed=103)

    # Bug #2 + CE-3: allowed() never permits empty, whitespace, control, dash, uppercase mDNS, or non-local IP
    def test_prop_allowed_security_boundary(self):
        def gen(rng):
            kind = rng.randrange(7)
            if kind == 0:
                return rng.choice(["", " ", "\t", "usb\n01", "usb 01", "abc\x00def"]), {}, False
            if kind == 1:
                return "-" + _rand_str(rng, string.ascii_letters + "-", 0, 12), {}, False
            if kind == 2:
                # Case-variant mDNS bypass (CE-3)
                prefix = _rand_str(rng, string.ascii_letters + "0123456789-", 1, 10)
                suffix = rng.choice(["._ADB-TLS-CONNECT._TCP", "._adb-tls-pairing._tcp", "._ADB-foo._tcp"])
                return prefix + suffix, {}, False
            if kind == 3:
                # Multiple trailing dots bypass
                return "phone._adb-tls-connect._tcp..", {"phone._adb-tls-connect._tcp": "192.168.1.2:5555"}, False
            if kind == 4:
                # Valid mDNS in services
                name = "adb-" + _rand_str(rng, string.ascii_lowercase + string.digits, 2, 8)
                svc = name + local.MDNS
                dot = "." if rng.random() < 0.5 else ""
                return svc + dot, {svc: "192.168.1.9:40000"}, True
            if kind == 5:
                # Clean USB / emulator serial
                prefix = rng.choice(["emulator-", "R58", "SX", "0123"])
                serial = prefix + _rand_str(rng, string.ascii_letters + string.digits + "_-", 1, 12)
                return serial, {}, True
            # Public/Tailscale IP:port must always be rejected
            return f"{ipaddress.IPv4Address(_rand_nonlocal_ipv4(rng))}:{rng.randint(1, 65535)}", {}, False

        def prop(sample):
            serial, services, expected = sample
            self.assertEqual(local.allowed(serial, services), expected)

        forall(gen, prop, trials=250, seed=104)

    # Bug #3 & #4: ADB exit-0 logical failures and pairing secret strictly on stdin (never argv or disk)
    def test_prop_pair_and_connect_secret_isolation_and_stdout_validation(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"

        def gen(rng):
            pin = f"{rng.randrange(1000000):06d}"
            ip = str(ipaddress.IPv4Address(_rand_private_ipv4(rng)))
            port = rng.randint(1, 65535)
            guid = "adb-" + _rand_str(rng, string.ascii_lowercase + string.digits, 4, 10)
            ok = rng.random() < 0.5
            remember = rng.random() < 0.5
            return f"{ip}:{port}", pin, guid, ok, remember

        def prop(sample):
            target, pin, guid, ok, remember = sample
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td), patch(
                "conway.bridge.local_address", new=local.address
            ), patch("subprocess.run") as run:
                if ok:
                    run.return_value = subprocess.CompletedProcess(
                        [], 0, f"Successfully paired to {target} [guid={guid}]\n"
                    )
                    b.pair(target, pin, remember=remember)
                    argv = run.call_args.args[0]
                    self.assertNotIn(pin, argv)
                    self.assertEqual(run.call_args.kwargs["input"], pin + "\n")
                    if remember:
                        self.assertIn(guid + local.MDNS, b.remembered())
                        self.assertNotIn(pin, b.history.read_text())
                    else:
                        self.assertEqual(b.remembered(), {})
                else:
                    run.return_value = subprocess.CompletedProcess([], 0, f"Failed: wrong code for {target}")
                    with self.assertRaises(bridge.Problem):
                        b.pair(target, pin, remember=remember)
                    self.assertEqual(b.remembered(), {})

        forall(gen, prop, trials=100, seed=105)

    # Bug #5: pairing_code accepts ONLY 6 ASCII digits (rejects Unicode digits, wrong length, letters)
    def test_prop_pairing_code_strict_ascii_6_digits(self):
        def gen(rng):
            kind = rng.randrange(5)
            if kind == 0:
                code = f"{rng.randrange(1000000):06d}"
                return (" " * rng.randint(0, 2)) + code + (" " * rng.randint(0, 2)), code
            if kind == 1:
                # Non-ASCII digits (Arabic-Indic, fullwidth, Devanagari)
                uni = rng.choice(["０１２３４５６７８９", "٠١٢٣٤٥٦٧٨٩", "०१२३४५६७८९"])
                return "".join(rng.choice(uni) for _ in range(6)), None
            if kind == 2:
                n = rng.choice([0, 1, 2, 5, 7, 8, 12])
                return _rand_str(rng, string.digits, n, n), None
            if kind == 3:
                return _rand_str(rng, string.ascii_letters + "!@#", 6, 6), None
            return f"{rng.randrange(1000):03d} {rng.randrange(1000):03d}", None

        def prop(sample):
            raw, expected = sample
            if expected is not None:
                self.assertEqual(bridge.pairing_code(raw), expected)
            else:
                with self.assertRaises(bridge.Problem):
                    bridge.pairing_code(raw)

        forall(gen, prop, trials=250, seed=106)

    # Bug #6 + CE-16: Invitation.match only matches exact name + pairing service + valid endpoint
    def test_prop_invitation_match_isolation(self):
        def gen(rng):
            inv = bridge.Invitation.new()
            other = bridge.Invitation.new()
            good_ip = f"{ipaddress.IPv4Address(_rand_private_ipv4(rng))}:{rng.randint(1, 65535)}"
            bad_ip = f"{ipaddress.IPv4Address(_rand_nonlocal_ipv4(rng))}:{rng.randint(1, 65535)}"
            include_good = rng.random() < 0.5
            lines = [
                "List of discovered mdns services",
                f"{other.name}\t_adb-tls-pairing._tcp.\t{good_ip}",
                f"{inv.name}\t_adb-tls-connect._tcp.\t{good_ip}",
                f"{inv.name}\t_adb-tls-pairing._tcp.\t{bad_ip}",
            ]
            if include_good:
                lines.append(f"{inv.name}\t_adb-tls-pairing._tcp.\t{good_ip}")
            rng.shuffle(lines)
            return inv, "\n".join(lines), (good_ip if include_good else None)

        def prop(sample):
            inv, text, expected = sample
            self.assertEqual(inv.match(text), expected)
            self.assertEqual(inv.payload(), f"WIFI:T:ADB;S:{inv.name};P:{inv.secret};;")

        forall(gen, prop, trials=150, seed=107)

    # Bug #7 & #8 + CE-17: Preferences round-trip, corruption resilience, 0o600 mode, no temp leak
    def test_prop_preferences_roundtrip_and_type_safety(self):
        profiles = list(bridge.PROFILES)

        def gen(rng):
            return bridge.Preferences(
                quality=rng.choice(profiles),
                reconnect=rng.choice([True, False]),
                alert_devices=" ".join(_rand_str(rng, "0123456789abcdef", 8, 16) for _ in range(rng.randint(0, 3))),
                control=rng.choice([True, False]),
                audio=rng.choice([True, False]),
                clipboard=rng.choice([True, False]),
                dark_phone=rng.choice([True, False]),
                on_top=rng.choice([True, False]),
            )

        def prop(prefs):
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td):
                prefs.save()
                loaded = bridge.Preferences.load()
                self.assertEqual(loaded, prefs)
                self.assertEqual(prefs.path().stat().st_mode & 0o777, 0o600)
                # Ensure no leftover temp files
                self.assertEqual(list(prefs.path().parent.iterdir()), [prefs.path()])

        forall(gen, prop, trials=80, seed=108)

    def test_prop_preferences_corrupt_types_never_override_defaults(self):
        def gen(rng):
            bad_bool = rng.choice(["false", "true", 0, 1, [], {}, None])
            bad_quality = rng.choice(["Ultra", "", 123, [], None, True])
            bad_alerts = rng.choice([123, [], {}, True, None])
            return json.dumps(
                {
                    "quality": bad_quality,
                    "alert_devices": bad_alerts,
                    "reconnect": bad_bool,
                    "control": bad_bool,
                    "audio": bad_bool,
                    "clipboard": bad_bool,
                    "dark_phone": bad_bool,
                    "on_top": bad_bool,
                }
            )

        def prop(payload):
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td):
                path = bridge.Preferences.path()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(payload)
                self.assertEqual(bridge.Preferences.load(), bridge.Preferences())

        forall(gen, prop, trials=80, seed=109)

    # Bug #9, #10, #11 + CE-9 + CE-15: command() & key() invariants
    def test_prop_command_view_only_and_app_mode_safety(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        b.scrcpy = "/fake/scrcpy"
        d = bridge.Device("usb123", "device", "Pixel")

        def gen(rng):
            prefs = bridge.Preferences(
                quality=rng.choice(list(bridge.PROFILES)),
                control=rng.choice([True, False]),
                audio=rng.choice([True, False]),
                clipboard=rng.choice([True, False]),
                dark_phone=rng.choice([True, False]),
                on_top=rng.choice([True, False]),
            )
            app_kind = rng.choice(["none", "valid", "invalid"])
            if app_kind == "none":
                app = None
            elif app_kind == "valid":
                pkg = ".".join(_rand_str(rng, string.ascii_lowercase, 2, 6) for _ in range(rng.randint(2, 4)))
                app = ("App " + _rand_str(rng, string.ascii_letters, 1, 8), pkg)
            else:
                app = ("Bad", rng.choice(["", ".", "..", "a..b", ".a", "a.", "com.a;rm", "singleword"]))
            return prefs, app, app_kind

        def prop(sample):
            prefs, app, app_kind = sample
            if app is not None and (not prefs.control or app_kind == "invalid"):
                with self.assertRaises(bridge.Problem):
                    b.command(d, prefs, app=app)
                return
            cmd = b.command(d, prefs, app=app)
            if not prefs.control:
                self.assertIn("--no-control", cmd)
                self.assertIn("--no-clipboard-autosync", cmd)
                self.assertNotIn("--turn-screen-off", cmd)
            if app is not None:
                self.assertIn("--no-audio", cmd)
                self.assertNotIn("--turn-screen-off", cmd)
                self.assertIn("--new-display", cmd)
                self.assertIn("--start-app=" + app[1], cmd)

        forall(gen, prop, trials=200, seed=110)

    def test_prop_key_targets_display_zero_and_rejects_unknown(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        d = bridge.Device("usb123", "device", "Pixel")

        def gen(rng):
            if rng.random() < 0.5:
                return rng.choice(list(bridge.KEYS)), True
            return _rand_str(rng, string.ascii_letters, 0, 10), False

        def prop(sample):
            key, is_known = sample
            if not is_known and key in bridge.KEYS:
                is_known = True
            with patch.object(b, "run") as run:
                if is_known:
                    b.key(d, key)
                    run.assert_called_once_with(
                        "-s", "usb123", "shell", "input", "-d", "0", "keyevent", "KEYCODE_" + bridge.KEYS[key]
                    )
                else:
                    with self.assertRaises(bridge.Problem):
                        b.key(d, key)
                    run.assert_not_called()

        forall(gen, prop, trials=100, seed=111)

    # Bug #12 & #13 + CE-14: reconnect() authorization, cooldown even at t=0.0, max 1 per poll
    def test_prop_reconnect_rate_limit_and_authorization(self):
        def gen(rng):
            n_svcs = rng.randint(1, 6)
            svcs = {
                f"adb-d{i}{local.MDNS}": f"192.168.1.{10 + i}:{30000 + i}" for i in range(n_svcs)
            }
            remembered = [k for k in svcs if rng.random() < 0.5]
            online = [k for k in svcs if rng.random() < 0.3]
            t0 = rng.choice([0.0, 0.5, 100.0])
            dt = rng.choice([0.0, 10.0, 24.9, 25.0, 25.1, 60.0])
            return svcs, remembered, online, t0, dt

        def prop(sample):
            svcs, remembered, online, t0, dt = sample
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td), patch(
                "conway.bridge.local_address", new=local.address
            ):
                b = bridge.Bridge()
                for k in remembered:
                    b.remember(k, "Phone")
                phones = [bridge.Device(k, "device", "OnlinePhone") for k in online]
                eligible = [k for k in svcs if k in remembered and k not in online]
                with patch.object(b, "run") as run, patch("conway.bridge.time.monotonic", return_value=t0):
                    b.reconnect(phones, svcs)
                    self.assertLessEqual(run.call_count, 1)
                    if eligible:
                        self.assertEqual(run.call_count, 1)
                        first_target = run.call_args.args[1]
                        self.assertEqual(first_target, svcs[eligible[0]])
                    else:
                        self.assertEqual(run.call_count, 0)
                    # Second call at t0 + dt
                    run.reset_mock()
                    with patch("conway.bridge.time.monotonic", return_value=t0 + dt):
                        b.reconnect(phones, svcs)
                        if len(eligible) == 1:
                            if dt <= 25.0:
                                self.assertEqual(run.call_count, 0)
                            else:
                                self.assertEqual(run.call_count, 1)

        forall(gen, prop, trials=120, seed=112)

    # Bug #14 & #15: CLI mirror resolves Adaptive and rejects != 1 device
    def test_prop_cli_mirror_requires_exactly_one_device(self):
        def gen(rng):
            n = rng.choice([0, 2, 3, 4])
            return [bridge.Device(f"dev{i}", "device", f"Phone {i}") for i in range(n)]

        def prop(devices):
            with patch("sys.argv", ["conway", "mirror"]), patch.object(
                bridge.Bridge, "devices", return_value=devices
            ), self.assertRaises(bridge.Problem):
                main()

        forall(gen, prop, trials=40, seed=113)

    # Bug #16 + CE-8: safe_name & output_path never overwrite, stay inside folder, stay <= 255 UTF-8 bytes
    def test_prop_safe_name_and_output_path_never_overwrite(self):
        def gen(rng):
            stem = _rand_str(rng, string.ascii_letters + string.digits + " _-()", 1, 20).strip() or "doc"
            if stem.startswith("."):
                stem = "a" + stem
            ext = rng.choice(["", ".txt", ".mkv", ".png", ".tar.gz"])
            count = rng.randint(2, 12)
            return stem + ext, count

        def prop(sample):
            name, count = sample
            with tempfile.TemporaryDirectory() as td:
                folder = Path(td)
                created = []
                for idx in range(count):
                    p = tools.output_path(folder, name)
                    self.assertEqual(p.parent, folder)
                    self.assertLessEqual(len(p.name.encode("utf-8")), 255)
                    self.assertEqual(p.stat().st_mode & 0o777, 0o600)
                    p.write_text(f"payload-{idx}")
                    created.append(p)
                self.assertEqual(len({p.name for p in created}), count)
                for idx, p in enumerate(created):
                    self.assertEqual(p.read_text(), f"payload-{idx}")

        forall(gen, prop, trials=60, seed=114)

    def test_prop_safe_name_rejects_traversal_hidden_blank_and_oversize(self):
        def gen(rng):
            kind = rng.randrange(6)
            if kind == 0:
                return " " * rng.randint(0, 10)
            if kind == 1:
                return "." + _rand_str(rng, string.ascii_letters, 0, 10)
            if kind == 2:
                return _rand_str(rng, "abc", 1, 5) + rng.choice(["/", "\\"]) + _rand_str(rng, "xyz", 1, 5)
            if kind == 3:
                return "ok" + rng.choice(["\n", "\r", "\t", "\x00", "\x1b"]) + "txt"
            if kind == 4:
                return "a" * rng.randint(256, 400)
            return "é" * rng.randint(128, 200)  # >255 UTF-8 bytes even though <255 chars

        def prop(bad_name):
            with self.assertRaises(local.Problem):
                tools.safe_name(bad_name)

        forall(gen, prop, trials=200, seed=115)

    # Bug #17: receive() leaves zero partial files on failure
    def test_prop_receive_cleans_up_on_any_pull_failure(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        d = bridge.Device("usb1", "device", "Phone")

        def gen(rng):
            return _rand_str(rng, string.ascii_letters + string.digits, 1, 12) + ".bin"

        def prop(name):
            with tempfile.TemporaryDirectory() as td, patch.object(
                b, "downloads", return_value=[name]
            ), patch.object(b, "run", side_effect=bridge.Problem("dropped")):
                with self.assertRaises(bridge.Problem):
                    b.receive(d, name, Path(td))
                self.assertEqual(list(Path(td).iterdir()), [])

        forall(gen, prop, trials=50, seed=116)

    # Bug #18 + CE-10: companion() never leaks reply text in argv or plaintext stdin, and checks ok when action is not None
    def test_prop_companion_hides_reply_and_checks_ok_even_for_empty_dict(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        d = bridge.Device("usb1", "device", "Phone")

        def gen(rng):
            secret_word = "SECRET_" + _rand_str(rng, string.ascii_letters + string.digits, 6, 16)
            action = {} if rng.random() < 0.25 else {"id": "n1", "index": 0, "message": secret_word}
            ok_flag = rng.choice([True, False])
            return action, secret_word, ok_flag

        def prop(sample):
            action, secret_word, ok_flag = sample
            payload = {"ok": True} if ok_flag else {"state": "Ready"}
            encoded = base64.b64encode(json.dumps(payload).encode()).decode()
            with patch.object(b, "run", return_value=f"Result: Bundle[{{result={encoded}}}]") as run:
                if ok_flag:
                    res = b.companion(d, action=action)
                    self.assertTrue(res["ok"])
                else:
                    with self.assertRaises(bridge.Problem):
                        b.companion(d, action=action)
                self.assertEqual(run.call_args.args, ("-s", "usb1", "shell", "-T", "sh"))
                self.assertNotIn(secret_word, run.call_args.kwargs["secret"])

        forall(gen, prop, trials=100, seed=117)

    # CE-6 & CE-7: parse_devices never misparses error lines with "no" and never returns blank model
    def test_prop_parse_devices_robust_to_noise_and_blank_models(self):
        def gen(rng):
            noise = [
                "List of devices attached",
                "* daemon started successfully",
                "Error: no devices/emulators found",
                "* no daemon running",
                _rand_str(rng, string.ascii_letters, 2, 8) + " no " + _rand_str(rng, string.ascii_lowercase, 2, 8),
            ]
            serial = "SX" + _rand_str(rng, string.digits, 3, 8)
            underscores = "_" * rng.randint(0, 5)
            model_tok = f"model:{underscores}" if rng.random() < 0.5 else f"model:Pixel_{rng.randint(1, 9)}"
            lines = noise + [f"{serial} device {model_tok}", "???????? no permissions (udev)"]
            rng.shuffle(lines)
            return "\n".join(lines), serial

        def prop(sample):
            text, serial = sample
            devs = bridge.parse_devices(text)
            serials = [d.serial for d in devs]
            self.assertIn(serial, serials)
            self.assertIn("????????", serials)
            self.assertEqual(len(devs), 2)
            for dev in devs:
                self.assertTrue(dev.model.strip())

        forall(gen, prop, trials=120, seed=118)

    # CE-11: capture() rejects truncated/invalid PNGs
    def test_prop_capture_rejects_corrupt_pngs(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        d = bridge.Device("usb1", "device", "Phone")

        def gen(rng):
            return rng.choice(
                [
                    b"",
                    b"\x89PNG\r\n\x1a\nIEND\xaeB`\x82",  # CE-11 16-byte fake PNG
                    b"\x89PNG\r\n\x1a\n" + os.urandom(32) + b"IEND\xaeB`\x82",  # missing IHDR & zero-len
                    b"NOTPNG" + b"\x00\x00\x00\x00IEND\xaeB`\x82",
                ]
            )

        def prop(bad_bytes):
            with tempfile.TemporaryDirectory() as td, patch("subprocess.check_output", return_value=bad_bytes):
                with self.assertRaises(bridge.Problem):
                    b.capture(d, Path(td))
                self.assertEqual(list(Path(td).iterdir()), [])

        forall(gen, prop, trials=40, seed=119)

    # CE-12: qr.raster rejects NUL bytes and non-ASCII cleanly with OSError
    def test_prop_qr_rejects_nul_and_non_ascii_with_oserror(self):
        def gen(rng):
            kind = rng.randrange(3)
            if kind == 0:
                return ""
            if kind == 1:
                return _rand_str(rng, string.ascii_letters, 1, 10) + "\x00" + _rand_str(rng, string.ascii_letters, 0, 10)
            return _rand_str(rng, string.ascii_letters, 1, 6) + rng.choice(["é", "中", "🚀", "１"])

        def prop(bad):
            with self.assertRaises(OSError):
                qr.raster(bad)

        forall(gen, prop, trials=100, seed=120)

    # CE-13: parse_apps extracts valid entries, deduplicates packages, deterministic order
    def test_prop_parse_apps_deterministic_and_valid_packages(self):
        def gen(rng):
            n = rng.randint(1, 25)
            lines = ["INFO: listing apps"]
            expected = {}
            for _ in range(n):
                title = _rand_str(rng, string.ascii_letters + " ", 2, 14).strip() or "App"
                title = re.sub(r"\s+", " ", title)
                pkg = ".".join(_rand_str(rng, string.ascii_lowercase, 2, 5) for _ in range(rng.randint(2, 4)))
                marker = rng.choice(["*", "-"])
                lines.append(f" {marker} {title}   {pkg}")
                expected[pkg] = title
            lines.append(" * InvalidSingleWord   notapackage")
            lines.append(" * DotsOnly   ..")
            return "\n".join(lines), expected

        def prop(sample):
            text, expected = sample
            parsed = tools.parse_apps(text)
            self.assertEqual(len(parsed), len(expected))
            for name, pkg in parsed:
                self.assertEqual(expected[pkg], name)
                self.assertTrue(tools.valid_package(pkg))
            # Order strictly sorted by (casefold, pkg)
            keys = [(n.casefold(), p) for n, p in parsed]
            self.assertEqual(keys, sorted(keys))

        forall(gen, prop, trials=120, seed=121)

    # CE-18: send_files case-insensitive collision handling on Android /sdcard/Download
    def test_prop_send_files_case_insensitive_no_overwrite(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        d = bridge.Device("usb1", "device", "Phone")

        def gen(rng):
            base = _rand_str(rng, string.ascii_lowercase, 3, 10)
            return base + ".txt", base.upper() + ".TXT"

        def prop(sample):
            local_name, existing_remote = sample
            with tempfile.TemporaryDirectory() as td:
                src = Path(td) / local_name
                src.write_text("hello")
                with patch.object(b, "downloads", return_value=[existing_remote]), patch.object(
                    b, "run", return_value=""
                ):
                    sent = b.send_files(d, [src])
                    self.assertEqual(len(sent), 1)
                    self.assertNotEqual(sent[0].casefold(), existing_remote.casefold())

        forall(gen, prop, trials=60, seed=122)

    # Bug #27: Bridge.env strips dangerous ADB/scrcpy redirect variables
    def test_prop_bridge_env_strips_hijack_variables(self):
        sensitive = (
            "ADB_SERVER_SOCKET",
            "ANDROID_ADB_SERVER_ADDRESS",
            "ANDROID_ADB_SERVER_PORT",
            "ANDROID_SERIAL",
            "SCRCPY_SERVER_PATH",
        )

        def gen(rng):
            return {k: _rand_str(rng, string.ascii_letters + ":/0123456789", 1, 20) for k in sensitive}

        def prop(injected):
            with patch.dict(os.environ, injected):
                b = bridge.Bridge()
                for k in sensitive:
                    self.assertNotIn(k, b.env)

        forall(gen, prop, trials=30, seed=123)

    # Bug #19 + Performance Invariant: poll_state() scans devices AND QR invite in a SINGLE mdns call
    def test_prop_poll_state_single_mdns_call_and_no_starvation(self):
        def gen(rng):
            inv = bridge.Invitation.new()
            pair_ip = f"192.168.1.{rng.randint(2, 200)}:{rng.randint(30000, 45000)}"
            conn_ip = f"192.168.1.{rng.randint(2, 200)}:{rng.randint(30000, 45000)}"
            return inv, pair_ip, conn_ip, rng.choice([True, False])

        def prop(sample):
            inv, pair_ip, conn_ip, has_invite = sample
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td), patch(
                "conway.local.local_address", new=local.address
            ), patch("conway.bridge.local_address", new=local.address):
                b = bridge.Bridge()
                b.adb = "/fake/adb"
                mdns_calls = []

                def fake_run(*args, **kwargs):
                    if args == ("devices", "-l"):
                        return "List of devices attached\nusb01 device model:Pixel_8\n"
                    if args == ("mdns", "services"):
                        mdns_calls.append(args)
                        return (
                            f"{inv.name}\t_adb-tls-pairing._tcp.\t{pair_ip}\n"
                            f"adb-p1\t_adb-tls-connect._tcp.\t{conn_ip}\n"
                        )
                    return ""

                with patch.object(b, "run", side_effect=fake_run):
                    phones, _hist, visible, match = b.poll_state(
                        invite=inv if has_invite else None, reconnect=True
                    )
                self.assertEqual(len(mdns_calls), 1)  # Never 2 or 3 redundant mdns calls!
                self.assertEqual([p.serial for p in phones], ["usb01"])
                self.assertIn("usb01", visible)
                self.assertEqual(match, pair_ip if has_invite else None)

        forall(gen, prop, trials=80, seed=124)

    # Bug #20-#26 + CE-19: Pure desktop state invariants (Preferences/Tray/Adaptive/Status)
    def test_prop_status_caches_identity_and_handles_unicode_digits(self):
        def gen(rng):
            lvl = rng.randint(0, 100)
            charging = rng.choice([True, False])
            serialno = _rand_str(rng, string.ascii_uppercase + string.digits, 6, 12)
            return lvl, charging, serialno

        def prop(sample):
            lvl, charging, serialno = sample
            b = bridge.Bridge()
            b.adb = "/fake/adb"
            d = bridge.Device("usb01", "device", "Phone")
            bat_out = f"AC powered: {'true' if charging else 'false'}\nlevel: {lvl}\n"
            calls = []

            def fake_run(*args, **kwargs):
                calls.append(args)
                if "dumpsys battery" in args:
                    return bat_out
                return serialno + "\n"

            with patch.object(b, "run", side_effect=fake_run):
                bat1, ms1, id1 = b.status(d)
                bat2, ms2, id2 = b.status(d)
            self.assertEqual(id1, serialno)
            self.assertEqual(id2, serialno)
            self.assertEqual(bat1, f"{lvl}%" + (" · Charging" if charging else ""))
            self.assertEqual(bat2, bat1)
            self.assertGreaterEqual(ms1, 0)
            self.assertGreaterEqual(ms2, 0)
            # First call: dumpsys + getprop (2); second call: dumpsys only (1) => 3 total!
            self.assertEqual(len(calls), 3)

        forall(gen, prop, trials=60, seed=125)

    # 0.3.0 + CE-25: tray.rgba_to_argb exact pixel channel order & arbitrary rowstride padding
    def test_prop_rgba_to_argb_exact_pixel_order_and_rowstride_padding(self):
        def gen(rng):
            w = rng.randint(1, 32)
            h = rng.randint(1, 32)
            pad = rng.randint(0, 16)
            stride = w * 4 + pad
            pixels = [rng.randbytes(w * 4) for _ in range(h)]
            raw = b"".join(row + rng.randbytes(pad) for row in pixels)
            return w, h, stride, pixels, raw

        def prop(sample):
            w, h, stride, pixels, raw = sample
            out = tray.rgba_to_argb(raw, w, h, stride)
            self.assertEqual(len(out), w * h * 4)
            # Check every single pixel: RGBA (r,g,b,a) -> ARGB (a,r,g,b)
            flat = b"".join(pixels)
            for idx in range(0, len(flat), 4):
                r, g, b_ch, a = flat[idx : idx + 4]
                self.assertEqual(out[idx : idx + 4], bytes((a, r, g, b_ch)))

        forall(gen, prop, trials=120, seed=126)

    # 0.3.0: ADB shell,v2,raw smartsocket framing handles arbitrary stdout/stderr chunks & exit codes
    def test_prop_adb_shell_v2_socket_framing_and_exit_codes(self):
        def gen(rng):
            n_chunks = rng.randint(0, 8)
            chunks = []
            for _ in range(n_chunks):
                stream = rng.choice([1, 2])
                data = _rand_str(rng, string.printable, 0, 40).encode("utf-8")
                chunks.append((stream, data))
            exit_code = rng.choice([0, 0, 1, 2, 127])
            return chunks, exit_code

        def prop(sample):
            chunks, exit_code = sample
            expected_out = b"".join(data for stream, data in chunks if stream == 1).decode("utf-8", "replace")
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]
            srv.listen(1)

            def serve():
                conn, _ = srv.accept()
                with conn:
                    # Read host:transport:<serial>
                    ln = int(bridge._recv_exact(conn, 4).decode(), 16)
                    bridge._recv_exact(conn, ln)
                    conn.sendall(b"OKAY")
                    # Read shell,v2,raw:<cmd>
                    ln2 = int(bridge._recv_exact(conn, 4).decode(), 16)
                    bridge._recv_exact(conn, ln2)
                    conn.sendall(b"OKAY")
                    for stream, data in chunks:
                        conn.sendall(struct.pack("<BI", stream, len(data)) + data)
                    conn.sendall(struct.pack("<BI", 3, 1) + bytes([exit_code]))

            t = threading.Thread(target=serve, daemon=True)
            t.start()
            orig_create = socket.create_connection

            def redirect(addr, timeout=None):
                return orig_create(("127.0.0.1", port), timeout=timeout)

            try:
                with patch("conway.bridge.socket.create_connection", side_effect=redirect):
                    ok, out = bridge._adb_socket_shell("usb01", "echo hi", 3)
                self.assertEqual(ok, exit_code == 0)
                self.assertEqual(out, expected_out)
            finally:
                t.join(timeout=2)
                srv.close()

        forall(gen, prop, trials=40, seed=127)

    # 0.3.0: dark_phone default=True, respects user preference, never enabled for view-only or app windows
    def test_prop_dark_phone_default_and_safety_overrides(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        b.scrcpy = "/fake/scrcpy"
        d = bridge.Device("usb01", "device", "Phone")

        def gen(rng):
            return (
                rng.choice([None, False, True]),
                rng.choice([False, True]),
                rng.choice([None, ("Clock", "com.android.clock")]),
            )

        def prop(sample):
            saved_dark, control, app = sample
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td):
                if saved_dark is not None:
                    p = bridge.Preferences(dark_phone=saved_dark, control=control)
                    p.save()
                prefs = bridge.Preferences.load()
                if saved_dark is None:
                    self.assertTrue(prefs.dark_phone)
                    prefs.control = control
                else:
                    self.assertEqual(prefs.dark_phone, saved_dark)
                if app is not None and not prefs.control:
                    with self.assertRaises(bridge.Problem):
                        b.command(d, prefs, app=app)
                    return
                cmd = b.command(d, prefs, app=app)
                expect_off = prefs.control and prefs.dark_phone and app is None
                self.assertEqual("--turn-screen-off" in cmd, expect_off)

        forall(gen, prop, trials=60, seed=128)

    # 0.3.0: notify_setup strictly gates authorization and passes exact transport link
    def test_prop_notify_setup_authorization_and_transport(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"

        def gen(rng):
            state = rng.choice(["device", "unauthorized", "offline", "no"])
            kind = rng.choice(["usb", "emulator", "remote_bad"])
            if kind == "usb":
                serial, link, allowed_dev = "USB" + _rand_str(rng, string.digits, 4, 8), "USB", True
            elif kind == "emulator":
                serial, link, allowed_dev = "emulator-5554", "Emulator", True
            else:
                serial, link, allowed_dev = "100.80.1.2:5555", "Wireless", False
            return bridge.Device(serial, state, "Phone"), link, (state == "device" and allowed_dev)

        def prop(sample):
            phone, link, ok = sample
            with patch.object(b, "run", return_value="") as run:
                if ok:
                    b.notify_setup(phone)
                    run.assert_called_once_with(
                        "-s", phone.serial, "shell", "content", "call", "--uri",
                        "content://io.conway.companion", "--method", "linked", "--arg", link, timeout=3,
                    )
                else:
                    with self.assertRaises(bridge.Problem):
                        b.notify_setup(phone)
                    run.assert_not_called()

        forall(gen, prop, trials=80, seed=129)

    # Duplicate Wi-Fi device bug: mDNS + IP:PORT entries for the same phone collapse to 1
    def test_prop_dedupe_devices_collapses_same_phone_and_preserves_distinct(self):
        def gen(rng):
            n_phones = rng.randint(1, 5)
            services = {}
            phones = []
            for i in range(n_phones):
                svc = f"adb-dev{i}{local.MDNS}"
                ep = f"192.168.0.{10 + i}:{30000 + i}"
                services[svc] = ep
                s_state = rng.choice(["device", "offline"])
                e_state = rng.choice(["device", "offline"])
                if rng.random() < 0.7:
                    phones.append(bridge.Device(ep, e_state, f"Phone {i}"))
                phones.append(bridge.Device(svc, s_state, f"Phone {i}"))
            phones.append(bridge.Device("usb-fixed", "device", "USB Phone"))
            rng.shuffle(phones)
            return phones, services, n_phones

        def prop(sample):
            phones, services, n_phones = sample
            out = bridge.dedupe_devices(phones, services)
            # Idempotence
            self.assertEqual(bridge.dedupe_devices(out, services), out)
            # Exact count: each logical Wi-Fi phone appears once + 1 USB phone
            self.assertEqual(len(out), n_phones + 1)
            # Never keep both svc and its endpoint simultaneously
            serials = {d.serial for d in out}
            for svc, ep in services.items():
                self.assertFalse(svc in serials and ep in serials)
            # If either entry was online ("device"), the surviving entry is online ("device")
            by_in = {d.serial: d.state for d in phones}
            by_out = {d.serial: d.state for d in out}
            for svc, ep in services.items():
                if by_in.get(svc) == "device" or by_in.get(ep) == "device":
                    self.assertEqual(by_out.get(svc) or by_out.get(ep), "device")

        forall(gen, prop, trials=120, seed=130)

    # Shade actions strictly allowlisted & never pass arbitrary shell strings
    def test_prop_shade_actions_allowlisted(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        d = bridge.Device("usb01", "device", "Phone")

        def gen(rng):
            if rng.random() < 0.5:
                return rng.choice(list(bridge.SHADE_ACTIONS)), True
            return _rand_str(rng, string.ascii_letters + ";|& ", 0, 16), False

        def prop(sample):
            name, valid = sample
            if name in bridge.SHADE_ACTIONS:
                valid = True
            with patch.object(b, "run") as run:
                if valid:
                    b.shade(d, name)
                    run.assert_called_once_with(
                        "-s", "usb01", "shell", "cmd", "statusbar", bridge.SHADE_ACTIONS[name]
                    )
                else:
                    with self.assertRaises(bridge.Problem):
                        b.shade(d, name)
                    run.assert_not_called()

        forall(gen, prop, trials=80, seed=131)

    # First-time spotlight tour: shows once per new device, never re-shows on reconnect
    def test_prop_tour_seen_once_per_device_and_idempotent(self):
        def gen(rng):
            devs = [
                (
                    _rand_str(rng, "0123456789abcdef", 16, 16),
                    _rand_str(rng, "0123456789abcdef", 16, 16),
                )
                for _ in range(rng.randint(2, 6))
            ]
            return devs

        def prop(devs):
            guided = ""
            for hw_id, ser_id in devs:
                # Brand-new device has NOT been guided yet
                self.assertFalse(bridge.tour_seen(guided, hw_id, ser_id))
                guided = bridge.mark_tour_seen(guided, hw_id, ser_id)
                # Reconnecting over same hardware ID OR a brand-new Wi-Fi port serial MUST count as seen
                self.assertTrue(bridge.tour_seen(guided, hw_id, "newport_hash"))
                self.assertTrue(bridge.tour_seen(guided, None, ser_id))
                # Marking again is strictly idempotent
                self.assertEqual(bridge.mark_tour_seen(guided, hw_id, ser_id), guided)

        forall(gen, prop, trials=100, seed=132)

    # Disconnect & Forget: stops sharing, drops both mDNS + IP endpoints, prevents immediate auto-reconnect
    def test_prop_disconnect_forgets_and_suppresses_immediate_reconnect(self):
        def gen(rng):
            svc = f"adb-{_rand_str(rng, string.ascii_lowercase + string.digits, 4, 8)}{local.MDNS}"
            ep = f"192.168.0.{rng.randint(2, 200)}:{rng.randint(30000, 45000)}"
            use_ep = rng.choice([True, False])
            return svc, ep, use_ep

        def prop(sample):
            svc, ep, use_ep = sample
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td), patch(
                "conway.local.local_address", new=local.address
            ), patch("conway.bridge.local_address", new=local.address):
                b = bridge.Bridge()
                b.adb = "/fake/adb"
                b.remember(svc, "Galaxy")
                phone = bridge.Device(ep if use_ep else svc, "device", "Galaxy")
                services = {svc: ep}
                calls = []

                def fake_run(*args, **kw):
                    calls.append(args)
                    return ""

                with patch.object(b, "run", side_effect=fake_run), patch.object(
                    b, "services", return_value=services
                ):
                    ok = b.disconnect(phone, services=services, forget=True)
                self.assertTrue(ok)
                # Must notify Android companion 'unlinked'
                self.assertTrue(any("--method" in c and "unlinked" in c for c in calls))
                # Must disconnect BOTH mDNS service and IP endpoint
                disc_targets = {c[1] for c in calls if len(c) == 2 and c[0] == "disconnect"}
                self.assertEqual(disc_targets, {svc, ep})
                # Must forget from devices.json so poll() won't bounce it back
                self.assertNotIn(svc, b.remembered())
                # Even if re-remembered immediately, reconnect cooldown prevents immediate bounce
                b.remember(svc, "Galaxy")
                with patch.object(b, "run") as recon_run:
                    b.reconnect([], services)
                    recon_run.assert_not_called()

        forall(gen, prop, trials=80, seed=133)

    # CE-22: disconnect MUST evict _serial_identities cache for the phone and all aliases
    def test_prop_disconnect_evicts_serial_identity_cache(self):
        def gen(rng):
            svc = f"adb-{_rand_str(rng, string.ascii_lowercase + string.digits, 4, 8)}{local.MDNS}"
            ep = f"192.168.1.{rng.randint(2, 200)}:{rng.randint(30000, 45000)}"
            hw = _rand_str(rng, string.ascii_uppercase + string.digits, 8, 12)
            return svc, ep, hw

        def prop(sample):
            svc, ep, hw = sample
            with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, XDG_CONFIG_HOME=td), patch(
                "conway.local.local_address", new=local.address
            ), patch("conway.bridge.local_address", new=local.address):
                b = bridge.Bridge()
                b.adb = "/fake/adb"
                b._serial_identities = {svc: hw, ep: hw, "other_usb": "KEEPME"}
                phone = bridge.Device(ep, "device", "Phone")
                with patch.object(b, "run", return_value=""), patch.object(
                    b, "services", return_value={svc: ep}
                ):
                    b.disconnect(phone, services={svc: ep}, forget=True)
                self.assertNotIn(svc, b._serial_identities)
                self.assertNotIn(ep, b._serial_identities)
                self.assertEqual(b._serial_identities.get("other_usb"), "KEEPME")

        forall(gen, prop, trials=60, seed=134)

    # Property: companion(inbox) uses smartsocket; companion(action) never leaks arbitrary reply text to argv
    def test_prop_companion_reply_never_leaks_to_argv(self):
        import base64
        import json

        def gen(rng):
            return _rand_str(rng, string.ascii_letters + string.digits + " !@#$%^&*()-_=+[]{}", 1, 60)

        def prop(msg):
            b = bridge.Bridge()
            b.adb = "/fake/adb"
            phone = bridge.Device("usb01", "device", "Pixel")
            ok_payload = base64.b64encode(json.dumps({"state": "Ready", "ok": True}).encode()).decode()
            seen = []

            def fake_run(*args, **kw):
                seen.append((args, kw))
                return f"Result: Bundle[{{result={ok_payload}}}]"

            with patch.object(b, "run", side_effect=fake_run):
                b.companion(phone)
                args_in, kw_in = seen[-1]
                self.assertIsNone(kw_in.get("secret"))
                self.assertEqual(bridge._adb_socket_cmd(args_in)[0], "shell")

                b.companion(phone, {"id": "id1", "index": 0, "message": msg})
                args_act, kw_act = seen[-1]
                self.assertIsNotNone(kw_act.get("secret"))
                self.assertNotIn(msg, " ".join(args_act))
                self.assertNotIn("--arg", args_act)

        forall(gen, prop, trials=80, seed=135)

    # Property: capture() uses _exec_bytes fast path and rejects any non-PNG or truncated bytes
    def test_prop_capture_fast_path_and_strict_png_validation(self):
        valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + b"\x00" * 17 + b"\x00\x00\x00\x00IEND\xaeB`\x82"

        def gen(rng):
            good = rng.choice([True, False])
            if good:
                return True, valid_png
            # Mutate header, IHDR, trailer, or truncate
            mode = rng.randint(0, 3)
            if mode == 0:
                return False, b"NOTPNG" + valid_png[6:]
            if mode == 1:
                return False, valid_png[:12] + b"XXXX" + valid_png[16:]
            if mode == 2:
                return False, valid_png[:-4]
            return False, valid_png[: rng.randint(0, 32)]

        def prop(sample):
            good, raw = sample
            b = bridge.Bridge()
            b.adb = "/fake/adb"
            phone = bridge.Device("usb01", "device", "Pixel")
            with tempfile.TemporaryDirectory() as td, patch.object(b, "_exec_bytes", return_value=raw):
                if good:
                    out = b.capture(phone, Path(td))
                    self.assertTrue(out.exists())
                    self.assertEqual(out.read_bytes(), raw)
                else:
                    with self.assertRaises(bridge.Problem):
                        b.capture(phone, Path(td))

        forall(gen, prop, trials=80, seed=136)

    # Property: control=True always keeps Android awake (--keep-active on scrcpy 5+, --stay-awake fallback on 3.x)
    def test_prop_keep_active_prevents_wifi_idle_blanking(self):
        def gen(rng):
            return (
                rng.choice([True, False]),
                rng.choice([True, False]),
                rng.choice([None, ("Clock", "com.android.deskclock")]),
                rng.choice([True, False]),
            )

        def prop(sample):
            control, dark_phone, app, has_keep_active = sample
            b = bridge.Bridge()
            b.adb = "/fake/adb"
            b.scrcpy = "/fake/scrcpy"
            b._keep_active_flag = "--keep-active" if has_keep_active else "--stay-awake"
            phone = bridge.Device("usb01", "device", "Phone")
            prefs = bridge.Preferences(control=control, dark_phone=dark_phone)
            if not control and app is not None:
                with self.assertRaises(bridge.Problem):
                    b.command(phone, prefs, app=app)
                return
            cmd = b.command(phone, prefs, app=app)
            expected_flag = "--keep-active" if has_keep_active else "--stay-awake"
            if control:
                self.assertIn(expected_flag, cmd)
                self.assertEqual("--turn-screen-off" in cmd, dark_phone and app is None)
            else:
                self.assertNotIn("--keep-active", cmd)
                self.assertNotIn("--stay-awake", cmd)
                self.assertNotIn("--turn-screen-off", cmd)

        forall(gen, prop, trials=80, seed=137)


if __name__ == "__main__":
    unittest.main()
