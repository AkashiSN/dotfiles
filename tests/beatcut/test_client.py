import functools
import http.server
import json
import socket
import threading

import pytest

from beatcut.client import open_remote, probe
from beatcut.registry import Registry
from beatcut.server import Hub, make_server


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BEATCUT_STATE_DIR", str(tmp_path / "state"))


def _run(srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


@pytest.fixture
def servers():
    made = []

    def add(srv):
        made.append(srv)
        return _run(srv)

    yield add
    for s in made:
        s.shutdown()
        s.server_close()


def _json_server(routes):
    """routes（パス → JSON にする値）だけに 200 で答え、ほかは 404 の偽のサーバー."""

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path in routes:
                body = json.dumps(routes[self.path]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
            else:
                body = b"not found"
                self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_probe_kinds(servers, tmp_path):
    real = servers(make_server(0, Hub(Registry())))
    kind, info = probe(real)
    assert kind == "beatcut" and info["service"] == "beatcut" and info["api"] == 1 and info["instance"]

    assert probe(servers(_json_server({"/api/status": dict(service="beatcut", api=2, instance="x")})))[0] == "old"
    # /api/status の無い、1 つのプロジェクトだけを開くサーバー
    assert probe(servers(_json_server({"/api/project": dict(tabs=[])})))[0] == "old"
    assert probe(servers(_json_server({"/api/status": dict(service="else")})))[0] == "other"

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *a: None
    assert probe(servers(http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)))[0] == "other"

    assert probe(_free_port()) == ("none", None)


def test_probe_does_not_follow_redirects(servers):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/api/status")
            self.send_header("Content-Length", "0")
            self.end_headers()

    assert probe(servers(http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)))[0] == "other"


def test_open_remote_error_text(servers):
    port = servers(make_server(0, Hub(Registry())))
    with pytest.raises(RuntimeError, match="ありません"):
        open_remote(port, "nope", "")


def test_probe_silent_server_is_busy():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()  # 繋がるが、受け取った要求に答えない
        assert probe(s.getsockname()[1], timeout=0.3) == ("busy", None)
