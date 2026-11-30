"""The one-shot local web server that receives the browser's redirect after sign-in.

It listens on the loopback addresses only (127.0.0.1, and ::1 where there is
one) at http://localhost:<port>/callback, takes the first request to that
path, shows the user a short page and stops. Each connection gets its own
thread and a few seconds, so an idle connection (a browser's speculative one)
can't hold up the redirect.
"""

from __future__ import annotations

import html
import secrets
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Type
from urllib.parse import parse_qs, urlsplit

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>iON sign-in</title></head>
<body style="font-family: sans-serif; margin: 3em"><h1>{title}</h1><p>{text}</p></body></html>
"""
CONNECTION_TIMEOUT = 5.0  # seconds a connection may stay idle


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


class _Server6(_Server):
    address_family = socket.AF_INET6


class CallbackServer:
    """Waits for one request to http://localhost:<port><path>. Port 0 picks a free port.
    With `state`, the page tells the user when the answer isn't for this sign-in."""

    def __init__(self, port: int, path: str = "/callback", state: Optional[str] = None) -> None:
        self.path = path
        self.state = state
        self.params: Optional[Dict[str, str]] = None
        self._done = threading.Event()
        self._lock = threading.Lock()
        handler = self._handler()
        try:
            first = _Server(("127.0.0.1", port), handler)
        except OSError as exc:
            raise OSError(
                f"Can't listen on port {port} of this computer for the sign-in redirect ({exc}). Close the "
                "program using it, or use another port that is registered on the app client."
            ) from exc
        self.port = int(first.server_address[1])
        self._servers: List[_Server] = [first]
        try:  # browsers may try ::1 first for localhost
            self._servers.append(_Server6(("::1", self.port), handler))
        except OSError:
            pass
        self._threads = [
            threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                name="ion-cloud sign-in",
                daemon=True,
            )
            for server in self._servers
        ]
        for thread in self._threads:
            thread.start()

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.port}{self.path}"

    def _take(self, params: Dict[str, str]) -> bool:
        """Keep the first redirect's parameters; False when one came already."""
        with self._lock:
            if self.params is not None:
                return False
            self.params = params
            return True

    def _handler(self) -> Type[BaseHTTPRequestHandler]:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            timeout = CONNECTION_TIMEOUT

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet
                pass

            def do_GET(self) -> None:  # noqa: N802
                url = urlsplit(self.path)
                if url.path != owner.path:
                    self._page(404, "Not found", "This address only takes the iON sign-in.")
                    return
                params = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
                if not owner._take(params):
                    self._page(404, "Not found", "This sign-in is over. You can close this window.")
                    return
                try:
                    state = params.get("state", "")
                    if owner.state is not None and not secrets.compare_digest(
                        state.encode("utf-8"), owner.state.encode("utf-8")
                    ):
                        self._page(400, "Sign-in refused", "This answer isn't for the sign-in in progress.")
                    elif "error" in params:
                        reason = params.get("error_description") or params["error"]
                        self._page(400, "Sign-in failed", f"{reason}. You can close this window.")
                    elif "code" in params:
                        self._page(
                            200, "Signed in to iON", "You can close this window and go back to the program."
                        )
                    else:
                        self._page(400, "Sign-in failed", "The answer has no authorization code.")
                finally:
                    owner._done.set()  # the parameters are kept even if the page can't be sent

            def _page(self, status: int, title: str, text: str) -> None:
                data = PAGE.format(title=html.escape(title), text=html.escape(text)).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # the browser went away

        return Handler

    def wait(self, timeout: Optional[float]) -> Optional[Dict[str, str]]:
        """The query parameters of the redirect, or None if none came in time."""
        self._done.wait(timeout)
        return self.params

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def close(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()

    def __enter__(self) -> "CallbackServer":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()
