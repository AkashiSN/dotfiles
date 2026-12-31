"""dot_local/bin/executable_portfwd の stdio 中継（GET /stdio/<name>）の単体テスト。

実行: uv run --with pytest pytest tests/portfwd -q
"""

import http.client
import importlib.machinery
import importlib.util
import json
import pathlib
import socket
import sys
import threading
import time

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "dot_local/bin/executable_portfwd"

# stdin の各行を "echo:" を付けて返し、stderr にも 1 行書く子プロセス
ECHO = ("import sys\n"
        "sys.stderr.write('child log line\\n'); sys.stderr.flush()\n"
        "for line in sys.stdin.buffer:\n"
        "    sys.stdout.buffer.write(b'echo:' + line); sys.stdout.buffer.flush()\n")
# stdin の EOF を無視して居座る子プロセス
STUBBORN = ("import sys, time, pathlib\n"
            "pathlib.Path(sys.argv[1]).write_text('started')\n"
            "sys.stdin.read()\n"
            "time.sleep(60)\n")


def _load():
    loader = importlib.machinery.SourceFileLoader("portfwd_daemon_stdio", str(SCRIPT))
    spec = importlib.util.spec_from_loader("portfwd_daemon_stdio", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture
def pf(monkeypatch, tmp_path):
    mod = _load()
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv(k.lower(), raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("REMOTE_MCP_SERVICES", str(tmp_path / "services.json"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    mod.logs = []
    monkeypatch.setattr(mod, "_log", mod.logs.append)
    (home / "echo.py").write_text(ECHO)
    (home / "stubborn.py").write_text(STUBBORN)
    return mod


@pytest.fixture
def daemon(pf):
    httpd = pf._NotificationServer(("127.0.0.1", 0), pf.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def write_services(tmp_path, data):
    (tmp_path / "services.json").write_text(json.dumps(data))


def open_stdio(port, path, upgrade=True):
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    head = f"GET {path} HTTP/1.1\r\nHost: portfwd\r\n"
    if upgrade:
        head += "Upgrade: portfwd-stdio\r\nConnection: Upgrade\r\n"
    sock.sendall((head + "\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        d = sock.recv(1)
        if not d:
            break
        buf += d
    return sock, buf.split(b"\r\n", 1)[0].decode()


def read_until(sock, needle, timeout=10):
    sock.settimeout(timeout)
    buf = b""
    while needle not in buf:
        d = sock.recv(4096)
        if not d:
            break
        buf += d
    return buf


def read_all(sock):
    buf = b""
    while True:
        d = sock.recv(4096)
        if not d:
            return buf
        buf += d


def test_serve_relays_stdin_and_stdout(pf, daemon, tmp_path):
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/echo.py"]}}})
    sock, status = open_stdio(daemon, "/stdio/localsvc")
    assert status.startswith("HTTP/1.1 101")
    sock.sendall(b'{"jsonrpc":"2.0","id":1}\n')
    assert read_until(sock, b"\n") == b'echo:{"jsonrpc":"2.0","id":1}\n'
    sock.shutdown(socket.SHUT_WR)
    assert read_all(sock) == b""
    sock.close()
    deadline = time.time() + 10
    while not any("exited (0)" in m for m in pf.logs) and time.time() < deadline:
        time.sleep(0.05)
    assert any("child log line" in m for m in pf.logs), pf.logs  # serve の stderr はログへ
    assert any("stdio localsvc/serve -> exited (0)" in m for m in pf.logs)


def test_non_serve_action_returns_stderr_too(pf, daemon, tmp_path):
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/echo.py"],
                                                 "status": ["python", "-c", "import sys; print('out'); "
                                                            "sys.stderr.write('err\\n')"]}}})
    sock, status = open_stdio(daemon, "/stdio/localsvc/status")
    assert status.startswith("HTTP/1.1 101")
    sock.shutdown(socket.SHUT_WR)
    out = read_all(sock)
    assert b"out" in out and b"err" in out


def test_python_resolves_to_daemon_interpreter(pf):
    assert pf._python_for_child() == sys.executable


def test_command_comes_only_from_local_services(pf, tmp_path):
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/echo.py", "--flag"]}}})
    argv = pf._stdio_command("localsvc", "serve")
    assert argv == [sys.executable, str(pathlib.Path.home() / "echo.py"), "--flag"]
    assert pf._stdio_command("localsvc", "login") is None
    assert pf._stdio_command("other", "serve") is None


@pytest.mark.parametrize("data", [
    {"localsvc": {"stdio": {"serve": "python echo.py"}}},
    {"localsvc": {"stdio": {"serve": []}}},
    {"localsvc": {"stdio": {"serve": ["python", ""]}}},
    {"localsvc": {"url": "https://example.com/"}},
])
def test_malformed_commands_are_refused(pf, tmp_path, data):
    write_services(tmp_path, data)
    assert pf._stdio_command("localsvc", "serve") is None


def test_unlisted_service_is_403(pf, daemon, tmp_path):
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/echo.py"]}}})
    sock, status = open_stdio(daemon, "/stdio/remotesvc")
    assert status.startswith("HTTP/1.1 403")
    sock, status = open_stdio(daemon, "/stdio/localsvc/login")
    assert status.startswith("HTTP/1.1 403")


def test_missing_upgrade_is_426(pf, daemon, tmp_path):
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/echo.py"]}}})
    _, status = open_stdio(daemon, "/stdio/localsvc", upgrade=False)
    assert status.startswith("HTTP/1.1 426")


def test_bad_path_is_404(pf, daemon, tmp_path):
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/echo.py"]}}})
    for path in ("/stdio/../localsvc", "/stdio/Localsvc", "/stdio/localsvc/serve/x"):
        _, status = open_stdio(daemon, path)
        assert status.startswith("HTTP/1.0 404") or status.startswith("HTTP/1.1 404"), path


def test_spawn_failure_is_502(pf, daemon, tmp_path):
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": [str(tmp_path / "no-such-binary")]}}})
    _, status = open_stdio(daemon, "/stdio/localsvc")
    assert status.startswith("HTTP/1.1 502")


def test_concurrency_limit_is_503(pf, daemon, tmp_path, monkeypatch):
    monkeypatch.setattr(pf, "STDIO_MAX", 0)
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/echo.py"]}}})
    _, status = open_stdio(daemon, "/stdio/localsvc")
    assert status.startswith("HTTP/1.1 503")
    assert pf._stdio_count == 0


def test_disconnect_stops_stubborn_child(pf, daemon, tmp_path, monkeypatch):
    monkeypatch.setattr(pf, "STDIO_STOP_GRACE", 0.3)
    marker = tmp_path / "started"
    write_services(tmp_path, {"localsvc": {"stdio": {"serve": ["python", "~/stubborn.py", str(marker)]}}})
    sock, status = open_stdio(daemon, "/stdio/localsvc")
    assert status.startswith("HTTP/1.1 101")
    deadline = time.time() + 10
    while not marker.exists() and time.time() < deadline:
        time.sleep(0.05)
    sock.close()
    deadline = time.time() + 10
    while not any("exited" in m for m in pf.logs) and time.time() < deadline:
        time.sleep(0.05)
    assert any("stdio localsvc/serve -> exited" in m for m in pf.logs), pf.logs
    assert pf._stdio_count == 0


def test_health_lists_stdio_services(pf, daemon, tmp_path):
    write_services(tmp_path, {"remotesvc": {"url": "https://mcp.example.test/"},
                              "localsvc": {"stdio": {"serve": ["python", "~/echo.py"]}}})
    c = http.client.HTTPConnection("127.0.0.1", daemon, timeout=5)
    c.request("GET", "/health")
    body = json.loads(c.getresponse().read())
    assert body["stdio"] == ["localsvc"]


def test_connect_allowlist_ignores_stdio_entries(pf, tmp_path):
    write_services(tmp_path, {"remotesvc": {"url": "https://mcp.example.test/"},
                              "localsvc": {"stdio": {"serve": ["python", "~/echo.py"]}}})
    assert pf._allowed_targets() == {("mcp.example.test", 443)}


def test_action_survives_client_half_close(pf, daemon, tmp_path, monkeypatch):
    # login はサーバ側がすぐ書き込み側を閉じる。サインインを待つ子プロセスを止めてはいけない
    monkeypatch.setattr(pf, "STDIO_STOP_GRACE", 0.2)
    write_services(tmp_path, {"localsvc": {"stdio": {
        "serve": ["python", "~/echo.py"],
        "login": ["python", "-c", "import time; time.sleep(1.5); print('signed in')"]}}})
    sock, status = open_stdio(daemon, "/stdio/localsvc/login")
    assert status.startswith("HTTP/1.1 101")
    sock.shutdown(socket.SHUT_WR)
    assert b"signed in" in read_all(sock)


def test_action_is_stopped_after_timeout(pf, daemon, tmp_path, monkeypatch):
    monkeypatch.setattr(pf, "STDIO_ACTION_TIMEOUT", 0.5)
    write_services(tmp_path, {"localsvc": {"stdio": {
        "serve": ["python", "~/echo.py"],
        "login": ["python", "-c", "import time; time.sleep(60)"]}}})
    sock, status = open_stdio(daemon, "/stdio/localsvc/login")
    assert status.startswith("HTTP/1.1 101")
    sock.shutdown(socket.SHUT_WR)
    start = time.time()
    read_all(sock)
    assert time.time() - start < 15
    assert any("秒を超えたので止めます" in m for m in pf.logs)
