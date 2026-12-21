import socket
import threading
import urllib.request

import pytest

from web_autopilot.core import EgressDenied, EgressPolicy
from web_autopilot.core.egress import EgressProxy, canonical_host, is_public


def resolver(table):
    calls = []

    def resolve(host, port):
        calls.append(host)
        if host not in table:
            raise socket.gaierror("unknown")
        return table[host]
    resolve.calls = calls
    return resolve


DNS = resolver({"example.com": ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"],
                "www.example.com": ["93.184.215.14"], "intranet.example.com": ["10.0.0.5"],
                "mixed.example.com": ["93.184.215.14", "192.168.1.1"], "xn--bcher-kva.example": ["93.184.215.15"],
                "localhost": ["127.0.0.1"]})


@pytest.mark.parametrize("address, public", [
    ("93.184.215.14", True), ("2606:2800:21f:cb07:6820:80da:af6b:8b2c", True), ("10.1.2.3", False),
    ("172.16.0.1", False), ("192.168.0.1", False), ("127.0.0.1", False), ("169.254.169.254", False),
    ("100.64.0.1", False), ("0.0.0.0", False), ("::1", False), ("fd00::1", False), ("fe80::1", False),
    ("::ffff:10.0.0.1", False), ("::ffff:93.184.215.14", True), ("224.0.0.1", False)])
def test_is_public(address, public):
    assert is_public(address) is public


def test_canonical_host():
    assert canonical_host("Bücher.Example.") == "xn--bcher-kva.example"
    assert canonical_host("[::1]") == "::1"
    with pytest.raises(EgressDenied):
        canonical_host("")


@pytest.mark.parametrize("url, reason", [
    ("http://example.com/", "plain http"), ("https://intranet.example.com/", "non-public address (10.0.0.5)"),
    ("https://mixed.example.com/", "non-public"), ("https://localhost/", "non-public"),
    ("https://127.0.0.1/", "non-public"), ("https://[::1]/", "non-public"), ("https://169.254.169.254/", "non-public"),
    ("https://example.com:25/", "port 25"), ("https://example.com:993/", "port 993"), ("file:///etc/passwd", "scheme"),
    ("data:text/html,x", "scheme"), ("https://nowhere.invalid/", "can't resolve"), ("https://example.com:x/", "port")])
def test_denied(url, reason):
    with pytest.raises(EgressDenied, match=reason.replace("(", r"\(").replace(")", r"\)")):
        EgressPolicy().check_url(url, DNS)


def test_allowed_public_hosts():
    assert EgressPolicy().check_url("https://example.com/x", DNS)[0] == "93.184.215.14"
    assert EgressPolicy().check_url("https://Bücher.example/", DNS) == ["93.184.215.15"]
    assert EgressPolicy(allow_http=True).check_url("http://example.com/", DNS)


@pytest.mark.parametrize("allowed, host, ok", [
    (("example.com",), "example.com", True), (("example.com",), "www.example.com", False),
    ((".example.com",), "www.example.com", True), ((".example.com",), "example.com", True),
    ((".example.com",), "badexample.com", False)])
def test_allowed_hosts(allowed, host, ok):
    dns = resolver({"example.com": ["93.184.215.14"], "www.example.com": ["93.184.215.14"],
                    "badexample.com": ["93.184.215.20"]})
    if ok:
        assert EgressPolicy(allowed_hosts=allowed).check("https", host, 443, dns)
    else:
        with pytest.raises(EgressDenied, match="allowed list"):
            EgressPolicy(allowed_hosts=allowed).check("https", host, 443, dns)


def test_test_hosts_may_be_local_on_any_port_over_http():
    assert EgressPolicy(test_hosts=("localhost",)).check("http", "localhost", 8123, DNS) == ["127.0.0.1"]


# ---------- the proxy, with a local upstream standing in for a public site ----------
@pytest.fixture
def upstream():
    server = socket.create_server(("127.0.0.1", 0))
    seen = []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                data = conn.recv(65536)
                seen.append(data)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
    threading.Thread(target=serve, daemon=True).start()
    yield server.getsockname()[1], seen
    server.close()


def via(proxy, url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy.url}))
    return opener.open(url, timeout=5)


def test_proxy_forwards_allowed_http_and_strips_proxy_headers(upstream):
    port, seen = upstream
    dns = resolver({"site.test": ["127.0.0.1"]})
    proxy = EgressProxy(EgressPolicy(test_hosts=("site.test",)), dns).start()
    try:
        assert via(proxy, f"http://site.test:{port}/a?b=1").read() == b"ok"
    finally:
        proxy.stop()
    request = seen[0].decode()
    assert request.startswith("GET /a?b=1 HTTP/1.1") and "Connection: close" in request
    assert "Proxy-Connection" not in request and dns.calls == ["site.test"]


def test_proxy_refuses_private_destinations_and_logs_once(upstream, caplog):
    port, seen = upstream
    proxy = EgressProxy(EgressPolicy(allow_http=True, ports=(port,)), resolver({"evil.test": ["127.0.0.1"]})).start()
    try:
        for _ in range(2):
            with pytest.raises(urllib.error.HTTPError, match="403"):
                via(proxy, f"http://evil.test:{port}/")
    finally:
        proxy.stop()
    assert seen == [] and proxy.denied == [("evil.test", "resolves to a non-public address (127.0.0.1)")] * 2
    assert caplog.text.count("Browser request blocked") == 1


def test_proxy_connect_tunnel(upstream):
    port, seen = upstream
    proxy = EgressProxy(EgressPolicy(test_hosts=("site.test",)), resolver({"site.test": ["127.0.0.1"]})).start()
    try:
        with socket.create_connection(("127.0.0.1", proxy.port)) as s:
            s.sendall(f"CONNECT site.test:{port} HTTP/1.1\r\nHost: site.test\r\n\r\n".encode())
            assert s.recv(1024).startswith(b"HTTP/1.1 200")
            s.sendall(b"PING")
            assert s.recv(1024).endswith(b"ok")
        with socket.create_connection(("127.0.0.1", proxy.port)) as s:
            s.sendall(f"CONNECT 10.0.0.1:{port} HTTP/1.1\r\n\r\n".encode())
            assert s.recv(1024).startswith(b"HTTP/1.1 403")
    finally:
        proxy.stop()
    assert seen == [b"PING"]
