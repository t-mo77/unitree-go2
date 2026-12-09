"""The tracking page's web helpers (voice_ltl.follow). The code came unchanged from the voice page's
server (voice_ltl/server.py). The voice page was last on main at d84df3d (PR #13), and an older
copy is on the branch backup/main-with-voice-page.

- STATIC: the pages' files (follow.*, follow_fall.js, watch.*, style.css, the voice worklet).
- LocalOnly (SEC-1): only the page itself may use it. Every request needs the Host the browser uses
  for the page, localhost:<GO2_UI_PORT> or 127.0.0.1:<GO2_UI_PORT> (DNS rebinding cannot pass), and a
  POST and the WebSocket also need that page as their Origin (another site cannot send). Anything
  else gets 403. A tool such as curl sends -H 'Origin: http://localhost:8810'.
- sim_mode, ui_port, link_kind, listen_address, wait_ready_seconds: read from the environment.
"""

import re
from pathlib import Path
from typing import Mapping

from fastapi import WebSocket
from fastapi.responses import PlainTextResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

STATIC = Path(__file__).resolve().parent / "static"
SIM_KINDS = ("fake", "gazebo")
UI_PORT = 8810        # the page's port on the host (GO2_UI_PORT, R25)
CONTAINER_PORT = 8000  # inside the container when simulating; compose publishes it as UI_PORT
REFUSED = "このページの外からの操作は受け付けません"
_PAGE_HOST = re.compile(r"(?:localhost|127\.0\.0\.1)(?::([0-9]{1,5}))?", re.IGNORECASE | re.ASCII)


def page_host(host: str | None, page_port: int) -> bool:
    """host (a Host header, "localhost:8810") names the page: localhost or 127.0.0.1 on its port."""
    m = _PAGE_HOST.fullmatch(host or "")
    return m is not None and int(m[1] or 80) == page_port


def page_origin(origin: str | None, page_port: int) -> bool:
    """origin (an Origin header, "http://localhost:8810") is the page itself."""
    scheme, sep, host = (origin or "").partition("://")
    return scheme == "http" and sep == "://" and page_host(host, page_port)


class LocalOnly:
    """SEC-1: only the page itself. Every request needs the page's Host (no DNS rebinding); a
    request that is not GET/HEAD, and the WebSocket, also need the page's Origin (no other site,
    and no Origin at all, as a browser always sends one there). Anything else gets 403."""

    def __init__(self, app: ASGIApp, page_port: int):
        self.app = app
        self.page_port = page_port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or self._allowed(scope):
            await self.app(scope, receive, send)
        elif scope["type"] == "http":
            await PlainTextResponse(REFUSED, status_code=403)(scope, receive, send)
        elif "websocket.http.response" in scope.get("extensions", {}):
            await WebSocket(scope, receive, send).send_denial_response(
                PlainTextResponse(REFUSED, status_code=403))
        else:  # a close before accept: uvicorn answers the handshake with 403
            await WebSocket(scope, receive, send).close(code=1008)

    def _allowed(self, scope: Scope) -> bool:
        headers = Headers(scope=scope)
        if not page_host(headers.get("host"), self.page_port):
            return False
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD"):
            return True
        return page_origin(headers.get("origin"), self.page_port)


def sim_mode(env: Mapping[str, str]) -> bool:
    """SIM=1 (compose, run_local.sh follow-fake): simulation. SIM=0, empty or unset: a real Go2 (the safe side)."""
    return (env.get("SIM") or "0").strip() != "0"


def ui_port(env: Mapping[str, str]) -> int:
    """The page's port on the host: GO2_UI_PORT, 8810 when empty or unset. ValueError if bad."""
    raw = (env.get("GO2_UI_PORT") or "").strip()
    if not raw:
        return UI_PORT
    port = int(raw) if raw.isdecimal() else 0
    if not 1 <= port <= 65535:
        raise ValueError(f"GO2_UI_PORT は 1〜65535 の数にしてください（今: {raw!r}）")
    return port


def link_kind(env: Mapping[str, str]) -> str:
    """What the page is connected to: "robot" when not simulating (SIM=0), else SIM_KIND:
    "fake" (the fake Go2; empty or unset) or "gazebo". ValueError for anything else."""
    if not sim_mode(env):
        return "robot"
    raw = env.get("SIM_KIND") or ""
    kind = raw.strip().lower() or "fake"
    if kind not in SIM_KINDS:
        raise ValueError(f"SIM_KIND は fake か gazebo にしてください（今: {raw!r}）")
    return kind


def listen_address(env: Mapping[str, str]) -> tuple[str, int]:
    """Where uvicorn listens. SIM=1 in a container: 0.0.0.0:8000, which compose publishes as
    127.0.0.1:GO2_UI_PORT. Otherwise (a real Go2, or run_local.sh, which sets GO2_NATIVE=1):
    127.0.0.1:GO2_UI_PORT, so only the PC itself opens the page."""
    if sim_mode(env) and env.get("GO2_NATIVE") != "1":
        return "0.0.0.0", CONTAINER_PORT
    return "127.0.0.1", ui_port(env)


WAIT_READY_S = 5.0          # [s] how long main() waits for the Go2 (GO2_WAIT_READY_S, R38)
WAIT_READY_GAZEBO_S = 90.0  # [s] the same for Gazebo, which can take 20-40 s to start


def wait_ready_seconds(env: Mapping[str, str]) -> float:
    """How long to wait for the Go2 at start-up [s]: GO2_WAIT_READY_S; when empty or unset, 90 with
    SIM=1 and SIM_KIND=gazebo (one `docker compose --profile gazebo up` starts the tracking page and
    Gazebo together), else 5. ValueError unless a positive number."""
    raw = (env.get("GO2_WAIT_READY_S") or "").strip()
    if not raw:
        return WAIT_READY_GAZEBO_S if link_kind(env) == "gazebo" else WAIT_READY_S
    try:
        seconds = float(raw)
    except ValueError:
        seconds = 0.0
    if not 0.0 < seconds < float("inf"):  # also nan
        raise ValueError(f"GO2_WAIT_READY_S は 0 より大きい秒数にしてください（今: {raw!r}）")
    return seconds
