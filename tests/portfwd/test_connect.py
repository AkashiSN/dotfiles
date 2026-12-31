"""dot_local/bin/executable_portfwd の CONNECT / GET /ca-bundle の単体テスト。

実行: uv run --with pytest pytest tests/portfwd -q
"""

import base64
import http.client
import importlib.machinery
import importlib.util
import json
import pathlib
import socket
import threading
import time

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "dot_local/bin/executable_portfwd"


def _load():
    loader = importlib.machinery.SourceFileLoader("portfwd_daemon", str(SCRIPT))
    spec = importlib.util.spec_from_loader("portfwd_daemon", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


portfwd = _load()


def _serve_threads(handler, listener):
    def loop():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()


def _listener():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(8)
    return s


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv(k.lower(), raising=False)
    monkeypatch.setenv("REMOTE_MCP_SERVICES", str(tmp_path / "services.json"))
    monkeypatch.setenv("PORTFWD_CA_BUNDLE", str(tmp_path / "ca-bundle.pem"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))


@pytest.fixture
def daemon():
    httpd = portfwd._NotificationServer(("127.0.0.1", 0), portfwd.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def echo_server():
    ls = _listener()

    def handle(conn):
        with conn:
            while True:
                d = conn.recv(4096)
                if not d:
                    return
                conn.sendall(d)

    _serve_threads(handle, ls)
    yield ls.getsockname()[1]
    ls.close()


@pytest.fixture
def services_file(tmp_path, echo_server):
    p = tmp_path / "services.json"
    p.write_text(json.dumps({"svc": {"url": f"https://127.0.0.1:{echo_server}/",
                                     "scope": "x", "label": "Svc"}}))
    return p


class Conn:
    def __init__(self, sock, status_line):
        self.sock = sock
        self.status_line = status_line


def raw_connect(port, host, target_port):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(f"CONNECT {host}:{target_port} HTTP/1.1\r\nHost: {host}:{target_port}\r\n\r\n".encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        d = sock.recv(1)
        if not d:
            break
        buf += d
    return Conn(sock, buf.split(b"\r\n", 1)[0].decode())


def http_get(port, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    c.request("GET", path)
    r = c.getresponse()
    r.body = r.read()
    return r


class FakeProxy:
    def __init__(self, expected_auth, status=200):
        self.expected_auth = expected_auth
        self.status = status
        self.seen_connect = None
        self.seen_auth = None
        self.listener = _listener()
        self.port = self.listener.getsockname()[1]
        _serve_threads(self._handle, self.listener)

    def _handle(self, conn):
        with conn:
            buf = b""
            while b"\r\n\r\n" not in buf:
                d = conn.recv(1)
                if not d:
                    return
                buf += d
            lines = buf.decode().split("\r\n")
            self.seen_connect = lines[0].split()[1]
            hdrs = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
            self.seen_auth = hdrs.get("proxy-authorization")
            if self.status != 200 or self.seen_auth != self.expected_auth:
                conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
                return
            up = socket.create_connection((self.seen_connect.split(":")[0], int(self.seen_connect.split(":")[1])))
            conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")

            def pump(a, b):
                try:
                    while True:
                        d = a.recv(4096)
                        if not d:
                            break
                        b.sendall(d)
                except OSError:
                    pass

            t = threading.Thread(target=pump, args=(up, conn), daemon=True)
            t.start()
            pump(conn, up)
            up.close()


@pytest.fixture
def fake_proxy():
    p = FakeProxy("Basic " + base64.b64encode(b"us@er:p:ss").decode())
    yield p
    p.listener.close()


def test_connect_allowed_target_relays_bytes(daemon, echo_server, services_file):
    s = raw_connect(daemon, "127.0.0.1", echo_server)
    assert s.status_line.startswith("HTTP/1.1 200")
    s.sock.sendall(b"ping")
    assert s.sock.recv(4) == b"ping"
    s.sock.close()


def test_connect_host_match_is_case_insensitive(daemon, tmp_path, echo_server):
    (tmp_path / "services.json").write_text(
        json.dumps({"svc": {"url": f"https://LOCALHOST:{echo_server}/"}}))
    assert raw_connect(daemon, "localhost", echo_server).status_line.startswith("HTTP/1.1 200")


def test_connect_unlisted_target_is_403(daemon, services_file):
    assert raw_connect(daemon, "example.com", 443).status_line.startswith("HTTP/1.1 403")


def test_connect_listed_host_other_port_is_403(daemon, services_file, echo_server):
    assert raw_connect(daemon, "127.0.0.1", echo_server + 1).status_line.startswith("HTTP/1.1 403")


def test_connect_without_services_file_is_403(daemon, echo_server):
    assert raw_connect(daemon, "127.0.0.1", echo_server).status_line.startswith("HTTP/1.1 403")


def test_connect_with_broken_services_file_is_403(daemon, tmp_path, echo_server):
    (tmp_path / "services.json").write_text("{not json")
    assert raw_connect(daemon, "127.0.0.1", echo_server).status_line.startswith("HTTP/1.1 403")


def test_connect_malformed_target_is_400(daemon, services_file):
    sock = socket.create_connection(("127.0.0.1", daemon), timeout=5)
    sock.sendall(b"CONNECT nonsense HTTP/1.1\r\n\r\n")
    assert sock.recv(100).startswith(b"HTTP/1.1 400")


def test_connect_upstream_unreachable_is_502(daemon, tmp_path):
    ls = _listener()
    port = ls.getsockname()[1]
    ls.close()
    (tmp_path / "services.json").write_text(json.dumps({"s": {"url": f"https://127.0.0.1:{port}/"}}))
    assert raw_connect(daemon, "127.0.0.1", port).status_line.startswith("HTTP/1.1 502")


def test_connect_upstream_uses_longer_timeout_than_socks_handshake(daemon, echo_server, services_file, monkeypatch):
    seen = []
    real = portfwd._open_upstream

    def spy(host, port, timeout):
        seen.append(timeout)
        return real(host, port, timeout)

    monkeypatch.setattr(portfwd, "_open_upstream", spy)
    assert raw_connect(daemon, "127.0.0.1", echo_server).status_line.startswith("HTTP/1.1 200")
    assert seen == [portfwd.CONNECT_UPSTREAM_TIMEOUT]
    assert portfwd.CONNECT_UPSTREAM_TIMEOUT == 20.0
    assert portfwd.HANDSHAKE_TIMEOUT == 5.0


def test_connect_via_proxy_with_basic_auth(daemon, echo_server, services_file, fake_proxy, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", f"http://us%40er:p%3Ass@127.0.0.1:{fake_proxy.port}")
    s = raw_connect(daemon, "127.0.0.1", echo_server)
    assert s.status_line.startswith("HTTP/1.1 200")
    assert fake_proxy.seen_connect == f"127.0.0.1:{echo_server}"
    s.sock.sendall(b"pong")
    assert s.sock.recv(4) == b"pong"


def test_connect_proxy_refusal_is_502_without_credentials(daemon, echo_server, services_file, monkeypatch):
    p = FakeProxy("Basic never", status=407)
    monkeypatch.setenv("HTTPS_PROXY", f"http://us:sekret@127.0.0.1:{p.port}")
    sock = socket.create_connection(("127.0.0.1", daemon), timeout=5)
    sock.sendall(f"CONNECT 127.0.0.1:{echo_server} HTTP/1.1\r\n\r\n".encode())
    data = b""
    while True:
        d = sock.recv(4096)
        if not d:
            break
        data += d
    assert data.startswith(b"HTTP/1.1 502")
    assert b"sekret" not in data
    p.listener.close()


def test_post_is_served_while_connect_is_open(daemon, echo_server, services_file):
    s = raw_connect(daemon, "127.0.0.1", echo_server)
    assert s.status_line.startswith("HTTP/1.1 200")
    c = http.client.HTTPConnection("127.0.0.1", daemon, timeout=2)
    c.request("POST", "/", body=b"{}", headers={"Content-Length": "2"})
    r = c.getresponse()
    assert r.status == 422
    s.sock.close()


def test_post_body_split_across_writes_is_read_fully(daemon):
    body = b'{"x": 1}'
    sock = socket.create_connection(("127.0.0.1", daemon), timeout=2)
    sock.sendall(f"POST / HTTP/1.1\r\nContent-Length: {len(body)}\r\n\r\n".encode())
    time.sleep(0.2)
    sock.sendall(body[:3])
    time.sleep(0.2)
    sock.sendall(body[3:])
    data = b""
    while True:
        d = sock.recv(4096)
        if not d:
            break
        data += d
    assert data.startswith(b"HTTP/1.0 422")


def test_connect_invalid_proxy_url_is_502_without_url(daemon, echo_server, services_file, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://us:sekret@127.0.0.1:notaport")
    sock = socket.create_connection(("127.0.0.1", daemon), timeout=5)
    sock.sendall(f"CONNECT 127.0.0.1:{echo_server} HTTP/1.1\r\n\r\n".encode())
    data = b""
    while True:
        d = sock.recv(4096)
        if not d:
            break
        data += d
    assert data.startswith(b"HTTP/1.1 502")
    assert b"sekret" not in data and b"notaport" not in data


def test_ca_bundle_returns_file(daemon, tmp_path):
    (tmp_path / "ca-bundle.pem").write_bytes(b"-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n")
    r = http_get(daemon, "/ca-bundle")
    assert r.status == 200
    assert r.getheader("Content-Type") == "application/x-pem-file"
    assert r.body == b"-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n"


def test_ca_bundle_missing_is_404(daemon):
    assert http_get(daemon, "/ca-bundle").status == 404


def test_other_get_paths_still_404(daemon):
    assert http_get(daemon, "/ca-bundle/x").status == 404
    assert http_get(daemon, "/etc/passwd").status == 404
    assert http_get(daemon, "/health").status == 200
