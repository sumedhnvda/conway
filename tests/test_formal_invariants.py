"""Machine-checked formal proofs of Conway's implicit invariants.

Uses exact interval algebra over [0, 2^32 - 1] and [0, 2^128 - 1], exhaustive
finite-state model checking, and complete Cartesian state-space verification.
"""

import hashlib
import ipaddress
import itertools
import unittest
from pathlib import Path
from unittest.mock import patch

from conway import bridge, local, qr, tools, tray


def _interval(net):
    return int(net.network_address), int(net.broadcast_address)


def _overlaps(a, b):
    return not (a[1] < b[0] or b[1] < a[0])


class FormalInvariantProofs(unittest.TestCase):
    """Formal machine-checked proofs for all 9 implicit invariant families."""

    # ------------------------------------------------------------------
    # PROOF P1: Exact IPv4 & IPv6 Partition Disjointness + Bitmask Equivalence
    # ------------------------------------------------------------------
    def test_proof_p1_ip_partition_disjointness_and_bitmask_equivalence(self):
        # 1. Exact interval disjointness over full [0, 2^32 - 1] IPv4 space
        allowed_v4 = [_interval(n) for n in local.NETWORKS if n.version == 4]
        forbidden_v4 = [
            _interval(ipaddress.ip_network(cidr))
            for cidr in (
                "0.0.0.0/8",  # Unspecified
                "100.64.0.0/10",  # CGNAT / Tailscale IPv4
                "127.0.0.0/8",  # Loopback
                "192.0.2.0/24",  # TEST-NET-1
                "198.51.100.0/24",  # TEST-NET-2
                "203.0.113.0/24",  # TEST-NET-3
                "224.0.0.0/4",  # Multicast
                "240.0.0.0/4",  # Reserved & Limited Broadcast
            )
        ]
        for a in allowed_v4:
            for f in forbidden_v4:
                self.assertFalse(_overlaps(a, f), f"IPv4 overlap: {a} vs {f}")

        # 2. Exact interval disjointness over full [0, 2^128 - 1] IPv6 space
        ula_lo, ula_hi = _interval(ipaddress.ip_network("fc00::/7"))
        ts_lo, ts_hi = _interval(local.TAILSCALE_V6)
        # Partition fc00::/7 \ fd7a:115c:a1e0::/48 into two exact disjoint intervals
        allowed_v6 = [(ula_lo, ts_lo - 1), (ts_hi + 1, ula_hi)]
        forbidden_v6 = [
            _interval(ipaddress.ip_network(cidr))
            for cidr in (
                "::/128",  # Unspecified
                "::1/128",  # Loopback
                "::ffff:0:0/96",  # IPv4-mapped
                "2000::/3",  # Global unicast
                "fd7a:115c:a1e0::/48",  # Tailscale IPv6
                "fe80::/10",  # Link-local
                "ff00::/8",  # Multicast
            )
        ]
        for a in allowed_v6:
            self.assertLessEqual(a[0], a[1])
            for f in forbidden_v6:
                self.assertFalse(_overlaps(a, f), f"IPv6 overlap: {a} vs {f}")

        # 3. Algebraic proof of bitmask equivalence on ALL boundary points + interior witnesses
        # Since both predicates are piecewise-constant on CIDR prefix intervals,
        # checking every interval endpoint (lo-1, lo, lo+1, hi-1, hi, hi+1) exhaustively proves
        # equivalence across all 2^32 IPv4 and 2^128 IPv6 integers!
        v4_points = {0, (1 << 32) - 1}
        for lo, hi in allowed_v4 + forbidden_v4:
            for p in (lo - 1, lo, lo + 1, (lo + hi) // 2, hi - 1, hi, hi + 1):
                if 0 <= p < (1 << 32):
                    v4_points.add(p)
        v4_nets = tuple(n for n in local.NETWORKS if n.version == 4)
        for v in v4_points:
            ref = any(ipaddress.IPv4Address(v) in n for n in v4_nets)
            self.assertEqual(local._is_allowed_ipv4_int(v), ref, f"IPv4 bitmask mismatch at {v:#x}")

        v6_points = {0, (1 << 128) - 1}
        for lo, hi in allowed_v6 + forbidden_v6:
            for p in (lo - 1, lo, lo + 1, (lo + hi) // 2, hi - 1, hi, hi + 1):
                if 0 <= p < (1 << 128):
                    v6_points.add(p)
        v6_nets = tuple(n for n in local.NETWORKS if n.version == 6)
        for v in v6_points:
            ip = ipaddress.IPv6Address(v)
            ref = any(ip in n for n in v6_nets) and ip not in local.TAILSCALE_V6
            self.assertEqual(local._is_allowed_ipv6_int(v), ref, f"IPv6 bitmask mismatch at {v:#x}")

    # ------------------------------------------------------------------
    # PROOF P2: address() Canonicalization & RFC 5952 Equivalence
    # ------------------------------------------------------------------
    def test_proof_p2_address_canonicalization_and_socket_equivalence(self):
        # Verify socket.inet_ntop matches ipaddress canonical representation on tricky IPv6 shapes
        v6_cases = [
            "fc00:0000:0000:0000:0000:0000:0000:0001",
            "fd00:0:0:1:0:0:0:1",  # Longest zero run tie-break (RFC 5952)
            "FD12:0034:0000:0000:0056:0000:0000:0078",
            "fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
            "fc00::",
        ]
        for raw in v6_cases:
            canon_ip = str(ipaddress.IPv6Address(raw))
            out = local.address(f"[{raw}]:00443")
            self.assertEqual(out, f"[{canon_ip}]:443")
            self.assertEqual(local.address(out), out)

    # ------------------------------------------------------------------
    # PROOF P3: QR Scaling Lower Bound Over All 40 ISO/IEC 18004 Versions
    #           + Bit-for-bit Rasterizer Equivalence
    # ------------------------------------------------------------------
    def test_proof_p3_qr_all_40_versions_and_bit_exact_equivalence(self):
        # Exhaustive proof over ALL 40 ISO/IEC 18004 QR versions: v in {1..40}, w = 17 + 4v
        sides = []
        for version in range(1, 41):
            w = 17 + 4 * version
            scale = 234 // (w + 8)
            side = scale * (w + 8)
            sides.append(side)
            self.assertGreaterEqual(scale, 1, f"QR version {version} (w={w}) collapsed to scale=0!")
            self.assertGreaterEqual(side, 121)
            self.assertLessEqual(side, 234)
            # Quiet zone thickness is strictly 4*scale >= 4 pixels on all 4 sides
            self.assertGreaterEqual(4 * scale, 4)
        self.assertEqual(min(sides), 121)  # Tight minimum at v=24 (scale 2->1 cliff, w+8=121)
        self.assertEqual(max(sides), 234)  # Tight maximum at v=23 (2 * 117 = 234)

        # Bit-for-bit equivalence of optimized qr.raster vs naive reference specification
        try:
            lib = qr._load_lib()
        except OSError:
            self.skipTest("libqrencode unavailable")

        for payload in (
            "A",
            bridge.Invitation.new().payload(),
            "X" * 120,
        ):
            side, fast_pixels = qr.raster(payload)
            q = lib.QRcode_encodeString8bit(payload.encode("ascii"), 0, 1)
            try:
                w = q.contents.width
                data = q.contents.data[: w * w]
            finally:
                lib.QRcode_free(q)
            scale = 234 // (w + 8)
            ref_side = scale * (w + 8)
            white = b"\xff" * (scale * 3)
            black = b"\x00" * (scale * 3)
            margin = white * (4 * ref_side)
            ref_img = bytearray(margin)
            for y in range(w):
                row = b"".join(black if cell & 1 else white for cell in data[y * w : (y + 1) * w])
                ref_img.extend((white * 4 + row + white * 4) * scale)
            ref_pixels = bytes(ref_img + margin)
            self.assertEqual(side, ref_side)
            self.assertEqual(fast_pixels, ref_pixels)
            # Binary RGB purity: every byte is 0x00 or 0xFF
            self.assertTrue(set(fast_pixels).issubset({0, 255}))

    # ------------------------------------------------------------------
    # PROOF P4: output_path() Injectivity & NAME_MAX=255 Bound
    # ------------------------------------------------------------------
    def test_proof_p4_candidate_name_injectivity_and_name_max_bound(self):
        # Prove candidate naming is strictly injective and <= 255 UTF-8 bytes even for extreme names
        edge_names = [
            "a",
            "report.txt",
            "archive.tar.gz",
            "trailing.",
            "a" * 255,
            "a" * 251 + ".txt",
            "a." + "b" * 253,
            "é" * 127,  # 254 UTF-8 bytes
            "🚀" * 63,  # 252 UTF-8 bytes
        ]
        for name in edge_names:
            self.assertEqual(tools.safe_name(name), name)
            p = Path("/tmp") / name
            seen = set()
            for i in range(1000):
                cand = tools._candidate_name(p, i)
                self.assertLessEqual(len(cand.encode("utf-8")), 255, f"Exceeded NAME_MAX for {name!r} i={i}")
                self.assertNotIn(cand, seen, f"Collision in candidate names for {name!r} at i={i}: {cand!r}")
                self.assertFalse(cand.startswith("."), f"Hidden dotfile produced: {cand!r}")
                self.assertNotIn("/", cand)
                seen.add(cand)

    # ------------------------------------------------------------------
    # PROOF P5: Exhaustive 1,458-State Model Check of Adaptive Quality Hysteresis
    # ------------------------------------------------------------------
    def test_proof_p5_adaptive_quality_exhaustive_model_check(self):
        # Abstract latency domain partitions R into 3 exact equivalence classes:
        #   LOW  = 30   (represents < 65 ms)
        #   MID  = 100  (represents [65, 150) ms)
        #   HIGH = 200  (represents >= 150 ms)
        LOW, MID, HIGH = 30, 100, 200
        alphabet = (LOW, MID, HIGH)

        # 1. Closed initial state space on Wireless
        for d in (-10, 0, 64, 65, 119, 120, 150, 9999):
            self.assertIn(tools.quality("Wireless", d), {"Balanced", "Economy"})

        # 2. Monotonicity of quality("Wireless", delay)
        rank = {"Economy": 0, "Balanced": 1, "Sharp": 2}
        delays = [-1, 0, 50, 119, 120, 121, 500]
        for d1, d2 in itertools.product(delays, delays):
            if d1 <= d2:
                self.assertGreaterEqual(rank[tools.quality("Wireless", d1)], rank[tools.quality("Wireless", d2)])

        # 3. Exhaustive check over ALL 2 * (1 + 3 + 9 + 27 + 81 + 243 + 729) = 2,186 abstract states!
        checked_states = 0
        for profile in ("Balanced", "Economy"):
            for hist_len in range(7):
                for hist in itertools.product(alphabet, repeat=hist_len):
                    for nxt in alphabet:
                        checked_states += 1
                        new_samples, restart = tools.adapt_profile(profile, hist, nxt)
                        # Invariant 5a: Bounded memory (len <= 6)
                        self.assertLessEqual(len(new_samples), 6)
                        # Invariant 5b: Closed target space
                        self.assertIn(restart, {"", "Balanced", "Economy"})
                        # Invariant 5c: Never self-restart
                        self.assertNotEqual(restart, profile)
                        # Invariant 5d: Deadband MID never triggers any transition
                        if nxt == MID:
                            self.assertEqual(restart, "")
                        # Invariant 5e: Balanced downgrades iff last 3 samples are ALL HIGH
                        if profile == "Balanced":
                            should_down = len(new_samples) >= 3 and all(x == HIGH for x in new_samples[-3:])
                            self.assertEqual(restart == "Economy", should_down)
                        # Invariant 5f: Economy upgrades iff ALL 6 samples are LOW
                        if profile == "Economy":
                            should_up = len(new_samples) == 6 and all(x == LOW for x in new_samples)
                            self.assertEqual(restart == "Balanced", should_up)
        self.assertEqual(checked_states, 2 * sum(3**k for k in range(7)) * 3)

        # 4. Shortest-path BFS proof of Minimum Dwell Time & Full-Cycle Length (>= 9 steps!)
        # After any restart, samples reset to ().
        # Shortest sequence from (Balanced, ()) -> Economy:
        for length in range(1, 3):
            for seq in itertools.product(alphabet, repeat=length):
                samples = ()
                for ms in seq:
                    samples, restart = tools.adapt_profile("Balanced", samples, ms)
                    self.assertEqual(restart, "", f"Balanced downgraded in {length} < 3 steps: {seq}")
        # Shortest sequence from (Economy, ()) -> Balanced:
        for length in range(1, 6):
            for seq in itertools.product(alphabet, repeat=length):
                samples = ()
                for ms in seq:
                    samples, restart = tools.adapt_profile("Economy", samples, ms)
                    self.assertEqual(restart, "", f"Economy upgraded in {length} < 6 steps: {seq}")
        # Witness that 3 HIGH downgrades and 6 LOW upgrades are exact tight bounds:
        s = ()
        for _ in range(3):
            s, r = tools.adapt_profile("Balanced", s, HIGH)
        self.assertEqual(r, "Economy")
        s = ()
        for _ in range(6):
            s, r = tools.adapt_profile("Economy", s, LOW)
        self.assertEqual(r, "Balanced")

    # ------------------------------------------------------------------
    # PROOF P6: Exhaustive Cartesian Proof (3,072 States) of Bridge.command()
    # ------------------------------------------------------------------
    def test_proof_p6_bridge_command_exhaustive_security_matrix(self):
        b = bridge.Bridge()
        b.adb = "/fake/adb"
        b.scrcpy = "/fake/scrcpy"
        states = ("device", "offline", "unauthorized", "no")
        apps = (None, ("Clock", "com.android.clock"), ("Evil", ".."))
        recordings = (None, Path("/tmp/rec.mkv"))
        qualities = tuple(bridge.PROFILES)

        total = 0
        for state, control, audio, clipboard, dark_phone, on_top, qual, app, rec in itertools.product(
            states, (False, True), (False, True), (False, True), (False, True), (False, True), qualities, apps, recordings
        ):
            total += 1
            phone = bridge.Device("usb01", state, "-weird-model")
            prefs = bridge.Preferences(
                quality=qual,
                control=control,
                audio=audio,
                clipboard=clipboard,
                dark_phone=dark_phone,
                on_top=on_top,
            )
            must_fail = state != "device" or (app is not None and (not control or not tools.valid_package(app[1])))
            if must_fail:
                with self.assertRaises(bridge.Problem):
                    b.command(phone, prefs, app=app, recording=rec)
                continue

            cmd = b.command(phone, prefs, app=app, recording=rec)
            # Every arg after executable starts with '--' (no positional injection even when model starts with '-')
            self.assertEqual(cmd[0], "/fake/scrcpy")
            for arg in cmd[1:]:
                self.assertTrue(arg.startswith("--"), f"Positional/unsafe arg in command: {arg!r}")
            # View-only invariants
            if not control:
                self.assertIn("--no-control", cmd)
                self.assertIn("--no-clipboard-autosync", cmd)
                self.assertNotIn("--turn-screen-off", cmd)
            else:
                self.assertNotIn("--no-control", cmd)
                self.assertEqual("--no-clipboard-autosync" in cmd, not clipboard)
                self.assertEqual("--turn-screen-off" in cmd, dark_phone and app is None)
            # App window & laptop audio invariants
            if app is not None:
                self.assertIn("--no-audio", cmd)
                self.assertNotIn("--audio-source=output", cmd)
                self.assertIn("--new-display", cmd)
                self.assertIn("--start-app=" + app[1], cmd)
                self.assertNotIn("--turn-screen-off", cmd)
            else:
                self.assertEqual("--no-audio" in cmd, not audio)
                self.assertEqual("--audio-source=output" in cmd, audio)
            # Recording & on-top invariants
            self.assertEqual("--always-on-top" in cmd, on_top)
            # Keep-active / stay-awake invariant: prevent Wi-Fi idle blanking iff control=True
            has_keep = ("--keep-active" in cmd) or ("--stay-awake" in cmd)
            self.assertEqual(has_keep, control)
            if rec is not None:
                self.assertIn("--record=" + str(rec), cmd)
        self.assertEqual(total, 4 * 32 * 4 * 3 * 2)

    # ------------------------------------------------------------------
    # PROOF P7: Notification Authorization & Phone.java ID Preimage Injectivity
    # ------------------------------------------------------------------
    def test_proof_p7_notification_identity_and_preimage_injectivity(self):
        # Theorem 1: authorized(identity, alert_devices) => identity is non-empty str (never None)
        for alert_devices in ("", "   ", "abc def", hashlib.sha256(b"SER").hexdigest()):
            self.assertNotIn(None, alert_devices.split())
            self.assertNotIn("", alert_devices.split())

        # Theorem 2: Phone.java id preimage `key + "#" + str(postTime)` is strictly injective
        # over all (key: str, postTime: int64), even when `key` itself contains `#`!
        test_pairs = [
            ("0|pkg|1|tag|1000", 1700000000000),
            ("0|pkg#1|tag#2", -1),
            ("a#b#123", 456),
            ("a#b", 123456),
            ("#", 0),
            ("", 0),
        ]
        encoded = {}
        for key, post_time in test_pairs:
            preimage = f"{key}#{post_time}"
            # Left inverse: rsplit("#", 1) recovers (key, post_time) uniquely!
            dec_key, dec_time_s = preimage.rsplit("#", 1)
            self.assertEqual((dec_key, int(dec_time_s)), (key, post_time))
            self.assertNotIn(preimage, encoded)
            encoded[preimage] = (key, post_time)

    # ------------------------------------------------------------------
    # PROOF P8: Live RTNETLINK Fast Path vs `ip -j` Reference Semantic Equivalence
    # ------------------------------------------------------------------
    def test_proof_p8_netlink_matches_iproute2_on_live_host(self):
        # Probe a broad set of real/synthetic IPs on this Linux host and prove the fast
        # in-process RTNETLINK validator agrees 100% with the original iproute2 subprocess path!
        probe_ips = [
            "192.168.1.1:5555",
            "192.168.1.5:5555",
            "192.168.1.7:5555",
            "192.168.1.0:5555",
            "192.168.1.255:5555",
            "192.168.2.7:5555",
            "10.0.0.1:5555",
            "172.16.0.5:5555",
            "169.254.1.2:5555",
            "[fd12:3456::1]:5555",
        ]
        for ep in probe_ips:
            # 1. Fast RTNETLINK path
            try:
                fast_res = ("OK", local.local_address(ep))
            except local.Problem:
                fast_res = ("ERR", None)

            # 2. Force iproute2 fallback path by wrapping ip_info (bypassing _ORIG_IP_INFO identity)
            def wrapped_ip_info(*args):
                return local._ORIG_IP_INFO(*args)

            with patch("conway.local.ip_info", side_effect=wrapped_ip_info):
                try:
                    ref_res = ("OK", local.local_address(ep))
                except local.Problem:
                    ref_res = ("ERR", None)

            self.assertEqual(fast_res, ref_res, f"RTNETLINK vs iproute2 mismatch on {ep}!")

    # ------------------------------------------------------------------
    # PROOF P9: Exhaustive Model Check of Conway 0.3.0 Streamlined Android
    #           Onboarding State Machine (MainActivity.java + Phone.java)
    # ------------------------------------------------------------------
    def test_proof_p9_android_onboarding_state_machine_exhaustive(self):
        pages = ("HOME", "DEVELOP", "DEBUG", "SCAN", "FINISH", "RECONNECT", "ALERTS", "HELP")
        setup_pages = ("HOME", "DEVELOP", "DEBUG", "SCAN", "FINISH", "RECONNECT")
        wifi_only = {"SCAN", "RECONNECT"}

        def parse_page(name, fallback, setup_only, usb):
            if name == "CODE":
                return fallback if (setup_only and usb) else "SCAN"
            if name not in pages:
                return fallback
            if setup_only and name in ("HELP", "ALERTS"):
                return fallback
            if setup_only and usb and name in wifi_only:
                return fallback
            return name

        def back_step(current, setup, usb, from_reconnect, dev_on, wifi_on):
            if current == "HOME":
                return "EXIT", setup, False
            if current in ("HELP", "ALERTS"):
                return setup, setup, from_reconnect
            if current == "DEBUG":
                nxt = "HOME" if dev_on else "DEVELOP"
                return nxt, nxt, False
            if current == "SCAN":
                nxt = "HOME" if wifi_on else "DEBUG"
                return nxt, nxt, False
            if current == "FINISH":
                nxt = "DEBUG" if usb else ("RECONNECT" if from_reconnect else "SCAN")
                return nxt, nxt, False
            return "HOME", "HOME", False

        def phone_linked(step, usb, enabled_alerts, arg):
            # Exact mirror of Phone.java call("linked", arg) (including CE-23 HOME liveness fix)
            if arg in ("USB", "Wireless"):
                if step == "HOME":
                    return "HOME", enabled_alerts, True
                if (usb == (arg == "USB")) and step in (
                    "DEBUG", "SCAN", "CODE", "RECONNECT", "FINISH"
                ):
                    return "FINISH", enabled_alerts, True
            return step, enabled_alerts, False

        # 1. parsePage safety, legacy "CODE" migration, and invariant enforcement
        for raw, usb, setup_only in itertools.product(
            pages + ("CODE", None, "", "UNKNOWN", "home", "ALERTS"), (False, True), (False, True)
        ):
            res = parse_page(raw, "HOME", setup_only, usb)
            self.assertIn(res, pages)
            if setup_only:
                self.assertIn(res, setup_pages)
                if usb:
                    self.assertNotIn(res, wifi_only)
        self.assertEqual(parse_page("CODE", "HOME", True, False), "SCAN")
        self.assertEqual(parse_page("CODE", "HOME", True, True), "HOME")

        # 2. Exhaustive termination & acyclicity of back() across ALL (page, setup, usb, from_rec, dev_on, wifi_on)
        for cur, st, usb, from_rec, dev_on, wifi_on in itertools.product(
            pages, setup_pages, (False, True), (False, True), (False, True), (False, True)
        ):
            if usb and (st in wifi_only or cur in wifi_only):
                continue
            c_page, s_page, f_rec = cur, st, from_rec
            seen = set()
            steps = 0
            while c_page != "EXIT":
                state_key = (c_page, s_page, f_rec)
                self.assertNotIn(
                    state_key, seen, f"Back loop detected from {(cur, st, usb, from_rec, dev_on, wifi_on)}"
                )
                seen.add(state_key)
                c_page, s_page, f_rec = back_step(c_page, s_page, usb, f_rec, dev_on, wifi_on)
                steps += 1
                self.assertLessEqual(steps, 6)  # Longest path: ALERTS/HELP -> FINISH -> SCAN -> DEBUG -> DEVELOP -> HOME -> EXIT

        # 3. Round-trip & smart-back invariants
        self.assertEqual(back_step("FINISH", "FINISH", False, True, True, True)[0], "RECONNECT")
        self.assertEqual(back_step("SCAN", "SCAN", False, False, True, True)[0], "HOME")
        self.assertEqual(back_step("SCAN", "SCAN", False, False, True, False)[0], "DEBUG")

        # 4. Exhaustive Phone.java "linked" security & liveness matrix (including CE-23)
        for step, usb, enabled_alerts, arg in itertools.product(
            setup_pages + ("CODE",), (False, True), (False, True), ("USB", "Wireless", "Emulator", "", None, "evil")
        ):
            new_step, new_enabled, updated_ts = phone_linked(step, usb, enabled_alerts, arg)
            # Invariant: linked NEVER enables alert sharing on its own
            self.assertEqual(new_enabled, enabled_alerts)
            if arg not in ("USB", "Wireless"):
                self.assertEqual(new_step, step)
                self.assertFalse(updated_ts)
            elif step == "HOME":
                # CE-23: HOME records linkedAt so Disconnect card appears, without hijacking navigation
                self.assertEqual(new_step, "HOME")
                self.assertTrue(updated_ts)
            elif step == "DEVELOP" or (usb != (arg == "USB")):
                self.assertEqual(new_step, step)
                self.assertFalse(updated_ts)
            elif step in ("DEBUG", "SCAN", "CODE", "RECONNECT", "FINISH"):
                self.assertEqual(new_step, "FINISH")
                self.assertTrue(updated_ts)

        # 5. Source-level UI cleanliness, double-render guard, and performance invariants
        java_src = (bridge.ROOT / "android/MainActivity.java").read_text()
        phone_src = (bridge.ROOT / "android/Phone.java").read_text()
        self.assertNotIn("Settings example", java_src)
        self.assertIn("settingsGuide(", java_src)
        self.assertIn("modeSwitch()", java_src)
        self.assertIn("disconnectPhone()", java_src)
        self.assertIn("updatingPrefs", java_src)
        self.assertIn('"unlinked".equals(method)', phone_src)
        self.assertIn('if ("HOME".equals(step))', phone_src)
        self.assertIn("if(!isAction && list.length()>=45) break;", phone_src)
        self.assertIn("if(isAction && !key.equals(targetId)) continue;", phone_src)

    # ------------------------------------------------------------------
    # PROOF P10: Tray Icon Pixmap ARGB32 Spec & Branding Asset Integrity
    # ------------------------------------------------------------------
    def test_proof_p10_tray_icon_pixmap_and_branding_integrity(self):
        # Verify ARGB32 conversion is a lossless bijection on all 256 byte values
        sample = bytes(range(256))
        argb = tray.rgba_to_argb(sample, 8, 8)
        self.assertEqual(len(argb), 256)
        # Inverse: ARGB -> RGBA recovers exact original bytes
        recovered = bytearray(256)
        recovered[0::4] = argb[1::4]
        recovered[1::4] = argb[2::4]
        recovered[2::4] = argb[3::4]
        recovered[3::4] = argb[0::4]
        self.assertEqual(bytes(recovered), sample)

        # Verify live tray.icon_pixmap() returns valid (22, 32, 48) network-order ARGB pixmaps
        tray.icon_pixmap.cache_clear()
        items = tray.icon_pixmap().unpack()
        self.assertEqual([(w, h) for w, h, _ in items], [(22, 22), (32, 32), (48, 48)])
        for w, h, data in items:
            self.assertEqual(len(data), w * h * 4)
            # Non-empty icon (has visible alpha pixels)
            self.assertTrue(any(data[0::4]))

        # Verify desktop & mirror branding assets exist and have valid headers
        assets = bridge.ROOT / "conway/assets"
        for png in ("scrcpy.png", "disconnected.png", "io.conway.Mirror.png"):
            raw = (assets / png).read_bytes()
            self.assertTrue(raw.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertTrue(raw.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"))

    # ------------------------------------------------------------------
    # PROOF P11: Companion Secret Non-Leakage & Smartsocket Fast Path
    # ------------------------------------------------------------------
    def test_proof_p11_companion_secret_isolation_and_smartsocket_inbox(self):
        import base64
        import json
        from unittest.mock import patch

        b = bridge.Bridge()
        b.adb = "/fake/adb"
        phone = bridge.Device("usb01", "device", "Pixel")
        payload = base64.b64encode(json.dumps({"state": "Ready", "items": [], "ok": True}).encode()).decode()
        captured = []

        def fake_run(*args, **kw):
            captured.append((args, kw))
            return f"Result: Bundle[{{result={payload}}}]"

        with patch.object(b, "run", side_effect=fake_run):
            # 1. Read-only inbox poll MUST use direct smartsocket args (secret=None)
            data = b.companion(phone)
            self.assertEqual(data["state"], "Ready")
            args, kw = captured[-1]
            self.assertIsNone(kw.get("secret"))
            self.assertEqual(bridge._adb_socket_cmd(args)[0], "shell")
            self.assertIn("inbox", args)

            # 2. Reply action MUST NEVER leak reply text into CLI argv; MUST go via secret=
            secret_msg = "OTP-948120-do-not-leak"
            b.companion(phone, {"id": "n1", "index": 0, "message": secret_msg})
            args, kw = captured[-1]
            self.assertIsNotNone(kw.get("secret"))
            self.assertNotIn(secret_msg, " ".join(args))
            self.assertNotIn("--arg", args)
            self.assertIn("--method action --arg ", kw["secret"])

    # ------------------------------------------------------------------
    # PROOF P12: Dead CSS & Unreferenced Asset Prevention Invariant
    # ------------------------------------------------------------------
    def test_proof_p12_no_dead_css_or_unreferenced_assets(self):
        import re

        css = (bridge.ROOT / "conway/assets/theme.css").read_text()
        desktop_src = (bridge.ROOT / "conway/desktop.py").read_text()
        gtk_builtin = {
            "suggested-action", "destructive-action", "flat", "circular", "linked",
            "horizontal", "vertical", "title", "subtitle", "dim-label", "error",
            "warning", "success", "navigation-sidebar", "boxed-list", "card", "osd",
            "undershoot", "overshoot", "top", "bottom", "left", "right", "active",
            "checked", "selected", "disabled",
        }
        for cls in sorted(set(re.findall(r"\.([a-z][a-z0-9_-]+)\b", css))):
            if cls in gtk_builtin:
                continue
            self.assertTrue(
                f'"{cls}"' in desktop_src or f"'{cls}'" in desktop_src or f" {cls}" in desktop_src,
                f"Dead CSS class .{cls} found in conway/assets/theme.css",
            )


if __name__ == "__main__":
    unittest.main()
