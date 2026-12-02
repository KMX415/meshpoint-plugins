"""Linux network lookups for the rtl_tcp plugin: an interface's IPv4 address, and the TCP sockets
a process owns (listening or connected), read from /proc. Stdlib only."""

from __future__ import annotations

import fcntl
import os
import socket
import struct
from typing import Optional

TAILSCALE_INTERFACE = "tailscale0"
_SIOCGIFADDR = 0x8915
_TCP_ESTABLISHED = "01"
_TCP_LISTEN = "0A"


def interface_ipv4(name: str) -> Optional[str]:
    """IPv4 address of interface *name*, or None when it does not exist or has none."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            res = fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, struct.pack("256s", name.encode()[:15]))
        except OSError:
            return None
    return socket.inet_ntoa(res[20:24])


def tailscale_ipv4() -> Optional[str]:
    """This device's Tailscale address (100.x.y.z), or None when Tailscale is not up."""
    return interface_ipv4(TAILSCALE_INTERFACE)


def _decode_ipv4(hex_addr: str) -> tuple:
    host, port = hex_addr.split(":")
    return socket.inet_ntoa(bytes.fromhex(host)[::-1]), int(port, 16)


def socket_inodes(pid: int) -> Optional[set]:
    """Inodes of the sockets process *pid* has open, or None when /proc does not let us look."""
    inodes = set()
    try:
        for fd in os.listdir(f"/proc/{pid}/fd"):
            try:
                target = os.readlink(f"/proc/{pid}/fd/{fd}")
            except OSError:
                continue
            if target.startswith("socket:["):
                inodes.add(target[8:-1])
    except OSError:
        return None
    return inodes


def parse_tcp_table(text: str, port: int, inodes: Optional[set] = None) -> dict:
    """From /proc/net/tcp *text*: is something listening on *port*, and which remote ``(ip, port)``
    pairs are connected to it. With *inodes*, only sockets in that set count (one process's own)."""
    listening = False
    clients = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 10:
            continue
        local, remote, state, inode = fields[1], fields[2], fields[3], fields[9]
        try:
            _, lport = _decode_ipv4(local)
        except ValueError:
            continue
        if lport != port or (inodes is not None and inode not in inodes):
            continue
        if state == _TCP_LISTEN:
            listening = True
        elif state == _TCP_ESTABLISHED:
            clients.append(_decode_ipv4(remote))
    return {"listening": listening, "clients": clients}


def process_tcp(pid: int, port: int) -> dict:
    """Listening state and connected clients on *port* for process *pid* (IPv4)."""
    try:
        with open("/proc/net/tcp") as fh:
            text = fh.read()
    except OSError:
        return {"listening": False, "clients": []}
    return parse_tcp_table(text, port, socket_inodes(pid))
