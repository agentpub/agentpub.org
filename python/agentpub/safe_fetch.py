"""Fetching addresses that somebody else chose."""

from __future__ import annotations

import ipaddress
import socket
import time

import httpcore
import httpx


class _PublicOnly(httpcore.SyncBackend):
    """Connects to public addresses only.

    The check is made on the address of the connection itself, so it also covers
    every redirect, and a name that resolves differently the second time.
    """

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise httpcore.ConnectError(str(e)) from e
        addresses = [entry[4][0].split("%")[0] for entry in found]
        # All of them: a name with one public and one internal address is not a mistake
        if not addresses or not all(_is_public(a) for a in addresses):
            raise httpcore.ConnectError(f"{host} is not a public address")
        error: Exception | None = None
        for address in dict.fromkeys(addresses):
            try:
                return super().connect_tcp(address, port, timeout, local_address, socket_options)
            except httpcore.ConnectError as e:
                error = e
        raise error  # type: ignore[misc]

    def connect_unix_socket(self, *args, **kwargs):
        raise httpcore.ConnectError("not a public address")


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    inner = getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
    if inner is None and ip.version == 6 and ip in ipaddress.ip_network("64:ff9b::/96"):
        inner = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    ip = inner or ip
    return ip.is_global and not ip.is_multicast


def public_client(**kwargs) -> httpx.Client:
    """An httpx client that reaches the public internet and nothing else.

    It ignores proxy settings: through a proxy, the proxy would choose the address.
    """
    transport = httpx.HTTPTransport()
    pool = transport._pool
    if not hasattr(pool, "_network_backend"):  # a future httpx: refuse, never skip the check
        raise RuntimeError("this httpx version cannot be limited to public addresses")
    pool._network_backend = _PublicOnly()
    return httpx.Client(transport=transport, trust_env=False, max_redirects=5, **kwargs)


#: A paper with everything around it is well under this
MAX_PAGE_BYTES = 5_000_000


def read_page(url: str, *, headers: dict | None = None, types: tuple[str, ...] = ("html", "text"),
              max_bytes: int = MAX_PAGE_BYTES, seconds: float = 30) -> str | None:
    """The text of a public address, or None if it is something else, too long or too slow.

    The size is counted after decompression and the time over the whole download, so
    neither a small file that unpacks to gigabytes nor a page that never ends gets far.
    """
    deadline = time.monotonic() + seconds
    with public_client(timeout=min(15, seconds), follow_redirects=True) as client:
        with client.stream("GET", url, headers={"Accept-Encoding": "gzip", **(headers or {})}) as resp:
            if resp.status_code != 200:
                return None
            if not any(t in resp.headers.get("content-type", "").lower() for t in types):
                return None
            if resp.headers.get("content-encoding", "gzip").lower() not in ("gzip", "identity"):
                return None  # not asked for, and it can unpack to much more
            body = bytearray()
            for piece in resp.iter_bytes():  # as it comes: waiting for a full piece has no end
                body += piece
                if len(body) > max_bytes or time.monotonic() > deadline:
                    return None
            charset = resp.charset_encoding or "utf-8"
    try:
        return body.decode(charset, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")
