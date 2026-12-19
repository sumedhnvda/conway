"""Only accept private, directly attached LAN endpoints and local Android transports."""

import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path


class Problem(Exception):
    """An error suitable for display."""


NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7"],
    )
)
TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
MDNS = "._adb-tls-connect._tcp"
_MDNS_LOWER = MDNS.lower()
_PORT_RE = re.compile(r"[0-9]{1,5}")

# Linux RTNETLINK constants (uapi/linux/rtnetlink.h, netlink.h, if.h, if_arp.h)
_NETLINK_ROUTE = 0
_NLM_F_REQUEST = 0x01
_NLM_F_DUMP = 0x300
_NLMSG_ERROR = 2
_NLMSG_DONE = 3
_RTM_NEWLINK = 16
_RTM_GETLINK = 18
_RTM_NEWADDR = 20
_RTM_GETADDR = 22
_RTM_NEWROUTE = 24
_RTM_GETROUTE = 26
_IFLA_IFNAME = 3
_IFA_ADDRESS = 1
_IFA_LOCAL = 2
_RTA_DST = 1
_RTA_OIF = 4
_RTA_GATEWAY = 5
_RTA_VIA = 18
_ARPHRD_ETHER = 1
_IFF_UP = 0x1
_RTN_UNICAST = 1
_RTMGRP_WATCH = 0x1 | 0x10 | 0x40 | 0x100 | 0x400


def _is_allowed_ipv4_int(v):
    """Bitmask equivalent of IPv4 membership in NETWORKS (10/8, 172.16/12, 192.168/16, 169.254/16)."""
    return (
        (v & 0xFF000000) == 0x0A000000
        or (v & 0xFFF00000) == 0xAC100000
        or (v & 0xFFFF0000) == 0xC0A80000
        or (v & 0xFFFF0000) == 0xA9FE0000
    )


def _is_allowed_ipv6_int(v):
    """Bitmask equivalent of IPv6 membership in fc00::/7 minus Tailscale fd7a:115c:a1e0::/48."""
    return (v >> 121) == 0x7E and (v >> 80) != 0xFD7A115CA1E0


def _parse_endpoint(value):
    """Parse and validate a private LAN IP:PORT endpoint, returning (canonical, af, packed, ip_int)."""
    text = value.strip()
    host, sep, port = text.rpartition(":")
    if not sep or not _PORT_RE.fullmatch(port):
        raise Problem("Enter the local IP address and port, like 192.168.1.5:38041.")
    port_num = int(port)
    if not 1 <= port_num <= 65535:
        raise Problem("Enter the local IP address and port, like 192.168.1.5:38041.")

    bracketed = host.startswith("[") or host.endswith("]")
    if bracketed:
        if not (host.startswith("[") and host.endswith("]")):
            raise Problem("Use the numeric IP address shown on the phone.")
        raw_host = host[1:-1]
        if "%" in raw_host:
            raise Problem("Use the phone’s address on this local network.")
        try:
            packed = socket.inet_pton(socket.AF_INET6, raw_host)
        except OSError:
            raise Problem("Use the numeric IP address shown on the phone.") from None
        ip_int = int.from_bytes(packed, "big")
        if not _is_allowed_ipv6_int(ip_int):
            raise Problem("Use the phone’s address on this local network.")
        canon = socket.inet_ntop(socket.AF_INET6, packed)
        return f"[{canon}]:{port_num}", socket.AF_INET6, packed, ip_int

    if ":" in host:
        # Unbracketed IPv6 cannot be unambiguously combined with a port.
        raise Problem("Enter the local IP address and port, like 192.168.1.5:38041.")
    if "%" in host:
        raise Problem("Use the phone’s address on this local network.")
    try:
        packed = socket.inet_pton(socket.AF_INET, host)
    except OSError:
        raise Problem("Use the numeric IP address shown on the phone.") from None
    ip_int = int.from_bytes(packed, "big")
    if not _is_allowed_ipv4_int(ip_int):
        raise Problem("Use the phone’s address on this local network.")
    canon = socket.inet_ntop(socket.AF_INET, packed)
    return f"{canon}:{port_num}", socket.AF_INET, packed, ip_int


def address(value):
    return _parse_endpoint(value)[0]


def ip_info(*args):
    try:
        return json.loads(
            subprocess.check_output(["ip", "-j", *args], timeout=2, stderr=subprocess.DEVNULL)
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Problem("Could not verify the local network. Check iproute2 or use USB.") from None


def _valid_dev_name(dev):
    return bool(dev) and "/" not in dev and "\\" not in dev and "\x00" not in dev and dev not in (".", "..")


def _parse_rtattrs(buf, start):
    attrs = {}
    off = start
    n = len(buf)
    while off + 4 <= n:
        rta_len, rta_type = struct.unpack_from("=HH", buf, off)
        if rta_len < 4 or off + rta_len > n:
            break
        attrs[rta_type] = buf[off + 4 : off + rta_len]
        off += (rta_len + 3) & ~3
    return attrs


class _NetlinkTable:
    """In-process Linux RTNETLINK route & physical-NIC validator with multicast invalidation."""

    def __init__(self):
        self._lock = threading.Lock()
        self._req = None
        self._mon = None
        self._seq = 0
        self._refreshed_at = 0.0
        self._phys_addrs = {}  # ifindex -> list[(af, local_int, net_int, mask_int, bcast_int)]
        self._verdicts = {}  # (af, ip_int) -> bool
        self._failed = False

    def _ensure_sockets(self):
        if self._req is None:
            req = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, _NETLINK_ROUTE)
            req.settimeout(2.0)
            req.bind((0, 0))
            self._req = req
        if self._mon is None:
            mon = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, _NETLINK_ROUTE)
            mon.bind((0, _RTMGRP_WATCH))
            mon.setblocking(False)
            self._mon = mon

    def _close_sockets(self):
        for attr in ("_req", "_mon"):
            sock = getattr(self, attr)
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
                setattr(self, attr, None)

    def _request(self, msg_type, flags, payload):
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        seq = self._seq
        hdr = struct.pack("=IHHII", 16 + len(payload), msg_type, flags, seq, 0)
        self._req.send(hdr + payload)
        msgs = []
        is_dump = bool(flags & _NLM_F_DUMP)
        while True:
            data = self._req.recv(65536)
            off = 0
            n = len(data)
            while off + 16 <= n:
                mlen, mtype, _mflags, _mseq, _mpid = struct.unpack_from("=IHHII", data, off)
                if mlen < 16 or off + mlen > n:
                    break
                if mtype == _NLMSG_DONE:
                    return msgs
                if mtype == _NLMSG_ERROR:
                    err = struct.unpack_from("=i", data, off + 16)[0]
                    if err != 0:
                        raise OSError(-err, os.strerror(-err))
                    return msgs
                msgs.append((mtype, data[off + 16 : off + mlen]))
                off += (mlen + 3) & ~3
            if not is_dump:
                return msgs

    def _drain_events(self):
        changed = False
        while True:
            try:
                data = self._mon.recv(65536)
                if data:
                    changed = True
                else:
                    break
            except BlockingIOError:
                break
            except OSError:
                # ENOBUFS or socket error: force refresh.
                changed = True
                break
        return changed

    def _refresh(self, now):
        phys_links = set()
        for mtype, body in self._request(_RTM_GETLINK, _NLM_F_REQUEST | _NLM_F_DUMP, b"\x00" * 16):
            if mtype != _RTM_NEWLINK or len(body) < 16:
                continue
            _fam, _pad, ifi_type, ifi_index, ifi_flags, _chg = struct.unpack_from("=BBHiII", body, 0)
            if ifi_type != _ARPHRD_ETHER or not (ifi_flags & _IFF_UP):
                continue
            attrs = _parse_rtattrs(body, 16)
            name = attrs.get(_IFLA_IFNAME, b"").rstrip(b"\x00").decode("ascii", "ignore")
            if _valid_dev_name(name) and os.path.exists(f"/sys/class/net/{name}/device"):
                phys_links.add(ifi_index)

        phys_addrs = {}
        if phys_links:
            for mtype, body in self._request(_RTM_GETADDR, _NLM_F_REQUEST | _NLM_F_DUMP, b"\x00" * 8):
                if mtype != _RTM_NEWADDR or len(body) < 8:
                    continue
                fam, prefixlen, _flags, _scope, index = struct.unpack_from("=BBBBI", body, 0)
                if index not in phys_links or fam not in (socket.AF_INET, socket.AF_INET6):
                    continue
                attrs = _parse_rtattrs(body, 8)
                raw = attrs.get(_IFA_LOCAL) or attrs.get(_IFA_ADDRESS)
                bits = 32 if fam == socket.AF_INET else 128
                if not raw or len(raw) != bits // 8 or not 0 <= prefixlen <= bits:
                    continue
                local_int = int.from_bytes(raw, "big")
                full = (1 << bits) - 1
                mask = (full << (bits - prefixlen)) & full if prefixlen else 0
                net_int = local_int & mask
                bcast_int = net_int | (full ^ mask)
                phys_addrs.setdefault(index, []).append((fam, local_int, net_int, mask, bcast_int))

        self._phys_addrs = phys_addrs
        self._verdicts.clear()
        self._refreshed_at = now

    def is_direct_local(self, af, packed, ip_int):
        if self._failed or not hasattr(socket, "AF_NETLINK"):
            return None
        with self._lock:
            try:
                self._ensure_sockets()
                now = time.monotonic()
                if not self._refreshed_at or self._drain_events() or (now - self._refreshed_at) >= 5.0:
                    self._refresh(now)
                key = (af, ip_int)
                cached = self._verdicts.get(key)
                if cached is not None:
                    return cached
                if not self._phys_addrs:
                    self._verdicts[key] = False
                    return False

                dst_len = 32 if af == socket.AF_INET else 128
                rtmsg = struct.pack("=BBBBBBBB I", af, dst_len, 0, 0, 0, 0, 0, 0, 0)
                rta = struct.pack("=HH", 4 + len(packed), _RTA_DST) + packed
                verdict = False
                try:
                    msgs = self._request(_RTM_GETROUTE, _NLM_F_REQUEST, rtmsg + rta)
                except OSError:
                    msgs = ()
                for mtype, body in msgs:
                    if mtype != _RTM_NEWROUTE or len(body) < 12:
                        continue
                    _rfam, _rd, _rs, _rtos, _rtab, _rp, _rscope, rtype, _rf = struct.unpack_from(
                        "=BBBBBBBB I", body, 0
                    )
                    if rtype != _RTN_UNICAST:
                        continue
                    attrs = _parse_rtattrs(body, 12)
                    if _RTA_GATEWAY in attrs or _RTA_VIA in attrs or _RTA_OIF not in attrs:
                        continue
                    oif = struct.unpack_from("=I", attrs[_RTA_OIF], 0)[0]
                    for a_fam, local_int, net_int, mask, bcast_int in self._phys_addrs.get(oif, ()):
                        if (
                            a_fam == af
                            and (ip_int & mask) == net_int
                            and ip_int != local_int
                            and ip_int != net_int
                            and ip_int != bcast_int
                        ):
                            verdict = True
                            break
                    if verdict:
                        break
                if len(self._verdicts) >= 256:
                    self._verdicts.clear()
                self._verdicts[key] = verdict
                return verdict
            except OSError:
                self._close_sockets()
                self._failed = True
                return None


_ORIG_IP_INFO = ip_info
_ORIG_PATH_EXISTS = Path.exists
_NETLINK = _NetlinkTable()


def local_address(value):
    endpoint, af, packed, ip_int = _parse_endpoint(value)
    if ip_info is _ORIG_IP_INFO and Path.exists is _ORIG_PATH_EXISTS:
        verdict = _NETLINK.is_direct_local(af, packed, ip_int)
        if verdict is True:
            return endpoint
        if verdict is False:
            raise Problem(
                "Only phones on the same local network are supported. Check Wi-Fi or use USB."
            )

    host = endpoint.rsplit(":", 1)[0].strip("[]")
    ip = ipaddress.ip_address(packed)
    for route in ip_info("route", "get", host):
        dev = route.get("dev", "")
        if route.get("gateway") or "via" in route or route.get("type", "unicast") != "unicast":
            continue
        if not _valid_dev_name(dev) or not (Path("/sys/class/net") / dev / "device").exists():
            continue
        for nic in ip_info("addr", "show", "dev", dev, "up"):
            if nic.get("link_type") != "ether":
                continue
            for a in nic.get("addr_info", []):
                local_raw = a.get("local")
                prefixlen = a.get("prefixlen")
                if local_raw is None or prefixlen is None:
                    continue
                try:
                    iface = ipaddress.ip_interface(f"{local_raw}/{prefixlen}")
                except ValueError:
                    continue
                net = iface.network
                if (
                    ip in net
                    and ip != iface.ip
                    and ip not in (net.network_address, net.broadcast_address)
                ):
                    return endpoint
    raise Problem("Only phones on the same local network are supported. Check Wi-Fi or use USB.")


def nearby(services):
    found = {}
    for line in services.splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[1].rstrip(".") != "_adb-tls-connect._tcp":
            continue
        try:
            found[parts[0] + MDNS] = local_address(parts[2])
        except Problem:
            pass
    return found


def allowed(serial, services):
    if not serial or not serial.isprintable() or any(ch.isspace() for ch in serial):
        return False
    trimmed = serial.removesuffix(".")
    lower = trimmed.lower()
    if lower.endswith(_MDNS_LOWER):
        return trimmed in services
    if ":" in serial:
        try:
            local_address(serial)
            return True
        except Problem:
            return False
    # ADB's network transports always include a port or an mDNS suffix.
    return "._adb" not in lower and not serial.startswith("-")
