"""Keep the browser off private networks: every request goes through a local proxy that resolves the host
itself, checks every address is public, and connects to the address it checked (so DNS rebinding can't
swap in a private one afterwards)."""
import ipaddress
import logging
import selectors
import socket
import socketserver
import threading
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from .errors import EgressDenied

log = logging.getLogger(__name__)

Resolver = Callable[[str, int], list[str]]


def system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def canonical_host(host: str) -> str:
    """Lower case, no trailing dot, IDNA (punycode) form; IPv6 without brackets."""
    host = host.strip().strip("[]").rstrip(".").lower()
    if not host:
        raise EgressDenied(host, "no host")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise EgressDenied(host, "invalid host name") from None


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


@dataclass(frozen=True)
class EgressPolicy:
    """What the browser may reach.

    allowed_hosts: empty = any public host; "example.com" = exactly that host; ".example.com" = it and its
        subdomains.
    allow_http: plain http (default: https only).
    ports: ports allowed on public hosts.
    test_hosts: TEST ONLY. Hosts (names or addresses) that may resolve to loopback or private addresses, on any
        port and over http: the local fake sites tests run against.
    """
    allowed_hosts: tuple[str, ...] = ()
    allow_http: bool = False
    ports: tuple[int, ...] = (443, 80)
    test_hosts: tuple[str, ...] = ()

    def _listed(self, host: str, entries: tuple[str, ...]) -> bool:
        for entry in entries:
            name = canonical_host(entry.lstrip("."))
            if host == name or (entry.startswith(".") and host.endswith("." + name)):
                return True
        return False

    def check(self, scheme: str, host: str, port: int, resolve: Resolver = system_resolver) -> list[str]:
        """The addresses that may be connected to, or EgressDenied."""
        if scheme not in ("https", "wss", "http", "ws"):
            raise EgressDenied(host, f"scheme {scheme!r} not allowed")
        host = canonical_host(host)
        test = host in {canonical_host(h) for h in self.test_hosts}
        if scheme in ("http", "ws") and not (self.allow_http or test):
            raise EgressDenied(host, "plain http not allowed")
        if not test:
            if self.allowed_hosts and not self._listed(host, self.allowed_hosts):
                raise EgressDenied(host, "host not in the allowed list")
            if port not in self.ports:
                raise EgressDenied(host, f"port {port} not allowed")
        try:
            addresses = [str(ipaddress.ip_address(host))] if _is_address(host) else resolve(host, port)
        except OSError as e:
            raise EgressDenied(host, f"can't resolve: {e}") from None
        if not addresses:
            raise EgressDenied(host, "no addresses")
        if not test:
            private = [a for a in addresses if not is_public(a)]
            if private:
                raise EgressDenied(host, f"resolves to a non-public address ({private[0]})")
        return addresses

    def check_url(self, url: str, resolve: Resolver = system_resolver) -> list[str]:
        parts = urlsplit(url)
        try:
            port = parts.port
        except ValueError:
            raise EgressDenied(parts.netloc, "invalid port") from None
        scheme = parts.scheme.lower()
        default = {"http": 80, "ws": 80, "https": 443, "wss": 443}.get(scheme, 0)
        return self.check(scheme, parts.hostname or "", port or default, resolve)


_DENIED = b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nContent-Length: 30\r\nConnection: close\r\n\r\nBlocked by the egress policy.\n"
_BAD_GATEWAY = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
_HOP_HEADERS = {b"proxy-connection", b"proxy-authorization", b"connection", b"keep-alive"}


class EgressProxy:
    """HTTP proxy on 127.0.0.1 that applies an EgressPolicy. Handles CONNECT (https, wss) and plain-http
    requests; each client connection carries one checked destination and is closed afterwards."""

    def __init__(self, policy: EgressPolicy, resolve: Resolver = system_resolver, idle_timeout: float = 120.0):
        self.policy, self.resolve, self.idle_timeout = policy, resolve, idle_timeout
        self.denied: list[tuple[str, str]] = []
        self._logged: set[tuple[str, str]] = set()
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                proxy._handle(self.request)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, name="egress-proxy", daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> "EgressProxy":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _deny(self, client: socket.socket, e: EgressDenied) -> None:
        self.denied.append((e.host, e.reason))
        if (e.host, e.reason) not in self._logged:
            self._logged.add((e.host, e.reason))
            log.warning("Browser request blocked: %s (%s)", e.host, e.reason)
        client.sendall(_DENIED)

    def _handle(self, client: socket.socket) -> None:
        client.settimeout(30)
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = client.recv(65536)
                head += chunk
                if not chunk or len(head) > 65536:     # closed, or headers too large
                    return
            header, rest = head.split(b"\r\n\r\n", 1)
            lines = header.split(b"\r\n")
            method, target, version = lines[0].split(b" ", 2)
            if method == b"CONNECT":
                host, _, port = target.decode("latin-1").rpartition(":")
                scheme, path, port_n = ("https", None, int(port))
            else:
                url = urlsplit(target.decode("latin-1"))
                if url.scheme != "http" or not url.hostname:
                    raise EgressDenied(url.hostname or "", "not a proxy request")
                host, scheme, port_n = url.hostname, "http", url.port or 80
                path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            addresses = self.policy.check(scheme, host, port_n, self.resolve)
            upstream = self._connect(addresses, port_n)
            if upstream is None:
                client.sendall(_BAD_GATEWAY)
                return
            with upstream:
                if path is None:
                    client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    if rest:
                        upstream.sendall(rest)
                else:
                    kept = [h for h in lines[1:] if h.split(b":", 1)[0].strip().lower() not in _HOP_HEADERS]
                    upstream.sendall(b"\r\n".join([b" ".join([method, path.encode("latin-1"), version]), *kept,
                                                   b"Connection: close", b"", b""]) + rest)
                self._relay(client, upstream)
        except EgressDenied as e:
            self._deny(client, e)
        except (OSError, ValueError) as e:
            log.debug("egress proxy: %s", e)
        finally:
            client.close()

    def _connect(self, addresses: list[str], port: int) -> socket.socket | None:
        for address in addresses:      # the checked addresses, never a fresh lookup
            try:
                return socket.create_connection((address, port), timeout=15)
            except OSError:
                continue
        return None

    def _relay(self, a: socket.socket, b: socket.socket) -> None:
        sel = selectors.DefaultSelector()
        for s in (a, b):
            s.setblocking(False)
            sel.register(s, selectors.EVENT_READ)
        try:
            while True:
                ready = sel.select(self.idle_timeout)
                if not ready:
                    return
                for key, _ in ready:
                    src = key.fileobj
                    dst = b if src is a else a
                    try:
                        data = src.recv(65536)      # type: ignore[union-attr]
                    except BlockingIOError:
                        continue
                    if not data:
                        return
                    dst.setblocking(True)
                    dst.sendall(data)
                    dst.setblocking(False)
        finally:
            sel.close()
