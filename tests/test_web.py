"""voice_ltl.web: the tracking page's web helpers. Ported from tests/test_server.py and
tests/test_run_formula.py of the old voice page (branch backup/main-with-voice-page). No ROS needed."""

import importlib.util

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from voice_ltl import web

PAGE = "http://localhost:8810"          # the page as the browser opens it (GO2_UI_PORT 8810)
WS = "ws://localhost:8810/ws"
FOREIGN_ORIGINS = [
    "https://evil.example", "http://evil.example", "null",
    "http://localhost:8811", "http://127.0.0.1:8000",          # another port: another site
    "https://localhost:8810",                                   # the page is http
    "http://localhost:8810.evil.example", "http://evil.example/http://localhost:8810",
    "http://user@localhost:8810", "http://[::1]:8810", "http://localhost",
]
FOREIGN_HOSTS = [
    "attacker.example:8810", "attacker.example",                # DNS rebinding
    "localhost:8000", "127.0.0.1:8811", "localhost",            # not the page's port
    "127.0.0.1.nip.io:8810", "localhost.evil.example:8810", "[::1]:8810", "",
]


def make_client(origin=PAGE, page_port=8810, base_url=PAGE):
    """A small app behind LocalOnly: GET /, POST /api/stop (counted) and WS /ws."""
    app = FastAPI()
    app.add_middleware(web.LocalOnly, page_port=page_port)
    stops = []

    @app.get("/")
    def index():
        return {"page": True}

    @app.post("/api/stop")
    def stop():
        stops.append(1)
        return {"stopped": True}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.send_json({"hello": True})
        await socket.close()

    headers = {} if origin is None else {"origin": origin}
    return TestClient(app, base_url=base_url, headers=headers), stops


# ---------------- where to listen, which port, what we drive ----------------
@pytest.mark.parametrize("env,address", [
    ({"SIM": "1"}, ("0.0.0.0", 8000)),                         # compose publishes it on the host
    ({"SIM": "1", "GO2_UI_PORT": "9123"}, ("0.0.0.0", 8000)),
    ({"SIM": "1", "GO2_NATIVE": "1"}, ("127.0.0.1", 8810)),    # run_local.sh follow-fake
    ({"SIM": "1", "GO2_NATIVE": "1", "GO2_UI_PORT": "9123"}, ("127.0.0.1", 9123)),
    ({"SIM": "0"}, ("127.0.0.1", 8810)),                       # a real Go2 (run_local.sh follow)
    ({}, ("127.0.0.1", 8810)),
    ({"SIM": "0", "GO2_UI_PORT": ""}, ("127.0.0.1", 8810)),    # empty = the default
    ({"SIM": "0", "GO2_UI_PORT": " 9123 "}, ("127.0.0.1", 9123)),
])
def test_listen_address(env, address):
    assert web.listen_address(env) == address


@pytest.mark.parametrize("bad", ["abc", "0", "65536", "-1", "80.5"])
def test_bad_ui_port_is_refused(bad):
    with pytest.raises(ValueError, match="GO2_UI_PORT"):
        web.listen_address({"SIM": "0", "GO2_UI_PORT": bad})


@pytest.mark.parametrize("env,kind", [
    ({"SIM": "1"}, "fake"),                                    # compose's default (SIM_KIND=fake)
    ({"SIM": "1", "SIM_KIND": ""}, "fake"),
    ({"SIM": "1", "SIM_KIND": "fake"}, "fake"),
    ({"SIM": "1", "SIM_KIND": " Gazebo "}, "gazebo"),
    ({"SIM": "0"}, "robot"),
    ({"SIM": "0", "SIM_KIND": "gazebo"}, "robot"),             # SIM=0 is a real Go2, whatever SIM_KIND says
    ({}, "robot"),
])
def test_link_kind(env, kind):
    assert web.link_kind(env) == kind


def test_bad_sim_kind_is_refused():
    with pytest.raises(ValueError, match="SIM_KIND"):
        web.link_kind({"SIM": "1", "SIM_KIND": "real"})


@pytest.mark.parametrize("env,seconds", [
    ({}, 5.0),                                                  # a real Go2 (no SIM)
    ({"SIM": "1"}, 5.0),                                        # the fake Go2
    ({"SIM": "1", "SIM_KIND": "fake"}, 5.0),
    ({"SIM": "1", "SIM_KIND": "gazebo"}, 90.0),                 # Gazebo takes 20-40 s to start
    ({"SIM": "1", "SIM_KIND": " Gazebo "}, 90.0),
    ({"SIM": "0", "SIM_KIND": "gazebo"}, 5.0),                  # a real Go2 ignores SIM_KIND
    ({"SIM": "1", "SIM_KIND": "gazebo", "GO2_WAIT_READY_S": ""}, 90.0),   # empty = the default (compose)
    ({"SIM": "1", "SIM_KIND": "gazebo", "GO2_WAIT_READY_S": " "}, 90.0),
    ({"GO2_WAIT_READY_S": "12.5"}, 12.5),
    ({"SIM": "1", "SIM_KIND": "gazebo", "GO2_WAIT_READY_S": "30"}, 30.0),
])
def test_wait_ready_seconds(env, seconds):
    assert (web.WAIT_READY_S, web.WAIT_READY_GAZEBO_S) == (5.0, 90.0)
    assert web.wait_ready_seconds(env) == seconds


@pytest.mark.parametrize("raw", ["0", "-1", "abc", "nan", "inf", "5s"])
def test_wait_ready_seconds_rejects_bad_values(raw):
    with pytest.raises(ValueError, match="GO2_WAIT_READY_S"):
        web.wait_ready_seconds({"GO2_WAIT_READY_S": raw})


# ---------------- SEC-1: only the page itself ----------------
@pytest.mark.parametrize("origin", FOREIGN_ORIGINS + [None])
def test_post_from_another_origin_is_refused(origin):
    c, stops = make_client(origin=origin)
    r = c.post("/api/stop")
    assert r.status_code == 403 and r.text == web.REFUSED
    assert stops == []


@pytest.mark.parametrize("host", FOREIGN_HOSTS)
def test_another_host_is_refused(host):
    """DNS rebinding: a page of another site whose name now points at 127.0.0.1."""
    c, stops = make_client()
    assert c.get("/", headers={"host": host}).status_code == 403
    assert c.post("/api/stop", headers={"host": host, "origin": f"http://{host}"}).status_code == 403
    assert stops == []


@pytest.mark.parametrize("page", ["http://localhost:8810", "http://127.0.0.1:8810", "http://LOCALHOST:8810"])
def test_the_page_itself_is_served_by_both_local_names(page):
    c, stops = make_client(origin=page, base_url=page)
    assert c.get("/").status_code == 200
    assert c.post("/api/stop").status_code == 200 and stops == [1]
    with c.websocket_connect(page.replace("http", "ws") + "/ws") as ws:
        assert ws.receive_json() == {"hello": True}


def test_the_page_port_is_go2_ui_port():
    """In the container the server listens on 8000, but the browser says GO2_UI_PORT."""
    c, _ = make_client(origin="http://127.0.0.1:9123", page_port=9123, base_url="http://127.0.0.1:9123")
    assert c.get("/").status_code == 200 and c.post("/api/stop").status_code == 200
    assert c.get("/", headers={"host": "127.0.0.1:8810"}).status_code == 403
    assert c.post("/api/stop", headers={"origin": PAGE}).status_code == 403


@pytest.mark.parametrize("origin", FOREIGN_ORIGINS + [None])
def test_websocket_from_another_origin_is_refused(origin):
    c, _ = make_client(origin=origin)
    with pytest.raises(WebSocketDenialResponse) as refused:
        with c.websocket_connect(WS):
            pass
    assert refused.value.status_code == 403


@pytest.mark.parametrize("host", FOREIGN_HOSTS)
def test_websocket_to_another_host_is_refused(host):
    c, _ = make_client()
    with pytest.raises(WebSocketDenialResponse) as refused:
        with c.websocket_connect(WS, headers={"host": host, "origin": f"http://{host}"}):
            pass
    assert refused.value.status_code == 403


def test_a_get_from_another_site_is_not_refused_for_its_origin():
    """GET checks the Host only: an <img> of another site gets the picture, but cannot read it."""
    c, _ = make_client(origin="https://evil.example")
    assert c.get("/").status_code == 200


# ---------------- the voice page is gone from main ----------------
def test_static_holds_the_tracking_page_only():
    names = {p.name for p in web.STATIC.iterdir()}
    assert {"follow.html", "follow.js", "style.css"} <= names
    assert not names & {"index.html", "app.js"}


@pytest.mark.parametrize("name", ["server", "session", "llm", "prompt", "translator", "grammar", "ltlf",
                                  "automata", "planner", "grid", "grid_executor", "diagrams", "world",
                                  "run_formula"])
def test_the_voice_modules_are_gone(name):
    assert importlib.util.find_spec(f"voice_ltl.{name}") is None


def test_speech_to_text_stays_for_the_tracking_page():
    """voice_ltl.stt stays for the tracking page's coming voice commands (「来て」「止まって」)."""
    assert importlib.util.find_spec("voice_ltl.stt") is not None
