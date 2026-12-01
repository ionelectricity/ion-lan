"""Signing in to the iON cloud, and giving API v4 an access token.

API v4 takes a Cognito access token of the iON account's user pool. OAuthSession
(and AsyncOAuthSession, for asyncio) signs the user in with OAuth 2.1: the
authorization code flow with PKCE (S256) and a state value, through the user's
browser and a one-shot web server on http://localhost:<port>/callback. It keeps
the tokens in a token store and renews the access token with the refresh token
shortly before it expires, or once after API v4 refuses it. StaticToken passes
a token obtained some other way.

A token provider is anything IonCloud can call for the current access token.
It may also have invalidate(token), which the client calls when API v4 refuses
that token, before asking once more.

cloud/docs/auth.md has the scopes, the flow and the app client settings.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import dataclasses
import hashlib
import inspect
import json
import logging
import os
import secrets
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    Mapping,
    Optional,
    Protocol,
    Tuple,
    Union,
    runtime_checkable,
)
from urllib.parse import quote, urlencode

import httpx

from ._api import secure_url
from ._loopback import CallbackServer
from ._version import __version__
from .errors import CloudConnectionError, OAuthError, SignInRequiredError

__all__ = [
    "AsyncOAuthSession",
    "AsyncTokenProvider",
    "DEFAULT_REDIRECT_PORT",
    "DEFAULT_SCOPES",
    "Endpoints",
    "FileTokenStore",
    "ISSUER",
    "MemoryTokenStore",
    "OAuthSession",
    "REDIRECT_PATH",
    "RESOURCE_SERVER",
    "SCOPE_CONFIGURE",
    "SCOPE_CONTROL",
    "SCOPE_EMAIL",
    "SCOPE_OPENID",
    "SCOPE_READ",
    "StaticToken",
    "TokenProvider",
    "TokenStore",
    "Tokens",
]

log = logging.getLogger("ion_cloud")

USER_POOL_ID = "eu-central-1_Fzbfyp34o"
ISSUER = f"https://cognito-idp.eu-central-1.amazonaws.com/{USER_POOL_ID}"
"""The iON account's Cognito user pool. Its discovery document names the sign-in endpoints."""
RESOURCE_SERVER = "https://api.ionelectricity.com/v4"
SCOPE_READ = RESOURCE_SERVER + "/read"
"""Read telemetry, events, shadows and timetables."""
SCOPE_CONTROL = RESOURCE_SERVER + "/control"
"""Switch relays and change their modes."""
SCOPE_CONFIGURE = RESOURCE_SERVER + "/configure"
"""Change device settings, such as a relay's limits."""
SCOPE_OPENID = "openid"
SCOPE_EMAIL = "email"
DEFAULT_SCOPES: Tuple[str, ...] = (SCOPE_OPENID, SCOPE_EMAIL, SCOPE_READ)
DEFAULT_REDIRECT_PORT = 8765
REDIRECT_PATH = "/callback"
REFRESH_MARGIN = 60.0  # seconds before expiry when the access token is renewed
SIGN_IN_TIMEOUT = 300.0  # seconds the browser sign-in may take
DEFAULT_TIMEOUT = 30.0
_USER_AGENT = f"ion-cloud-python/{__version__}"

Browser = Union[bool, Callable[[str], Any]]


@runtime_checkable
class TokenProvider(Protocol):
    """Anything IonCloud can call for the current access token."""

    def __call__(self) -> str: ...


@runtime_checkable
class AsyncTokenProvider(Protocol):
    """Anything AsyncIonCloud can call, and await, for the current access token.
    (AsyncIonCloud also takes plain TokenProviders.)"""

    def __call__(self) -> Awaitable[str]: ...


class StaticToken:
    """A token provider for an access token obtained some other way. It can't renew
    the token: once the token expires, API v4 refuses it (AuthenticationError)."""

    def __init__(self, access_token: str) -> None:
        if not isinstance(access_token, str) or not access_token.strip():
            raise ValueError("StaticToken needs the access token, as a non-empty string.")
        self._token = access_token.strip()

    def __call__(self) -> str:
        return self._token

    def __repr__(self) -> str:
        return "StaticToken(***)"


@dataclass(frozen=True, repr=False)
class Tokens:
    """The tokens of a sign-in. Their repr hides them.

    Attributes:
        access_token: What API v4 takes.
        expires_at: When the access token expires, in Unix seconds, or None if
            the sign-in service didn't say.
        refresh_token: What renews the access token, or None.
        id_token: The OpenID Connect ID token, or None.
        token_type: "Bearer".
        scope: The scopes granted, separated by spaces.
    """

    access_token: str
    expires_at: Optional[float] = None
    refresh_token: Optional[str] = None
    id_token: Optional[str] = None
    token_type: str = "Bearer"
    scope: Optional[str] = None

    def __repr__(self) -> str:
        refresh = "***" if self.refresh_token else None
        return (
            f"Tokens(access_token=***, refresh_token={refresh}, expires_at={self.expires_at!r}, "
            f"scope={self.scope!r})"
        )


class TokenStore(Protocol):
    """Where a session keeps its tokens between runs: a JSON object, see FileTokenStore."""

    def load(self) -> Optional[Dict[str, Any]]: ...

    def save(self, data: Dict[str, Any]) -> None: ...

    def clear(self) -> None: ...


class MemoryTokenStore:
    """Keeps the tokens in memory only: every run signs in again."""

    def __init__(self) -> None:
        self._data: Optional[Dict[str, Any]] = None

    def load(self) -> Optional[Dict[str, Any]]:
        return copy.deepcopy(self._data)

    def save(self, data: Dict[str, Any]) -> None:
        self._data = copy.deepcopy(dict(data))

    def clear(self) -> None:
        self._data = None

    def __repr__(self) -> str:
        return "MemoryTokenStore()"


class FileTokenStore:
    """Keeps the tokens in a JSON file that only the current user may read or write
    (permissions 0600, in a folder created with 0700). It is replaced in one step,
    so a crash never leaves half a file. The JavaScript package reads and writes
    the same file format.

    On Windows the permissions are those of the folder: keep the file in the
    user's profile.
    """

    def __init__(self, path: Union[str, "os.PathLike[str]"]) -> None:
        self.path = Path(path).expanduser()

    def load(self) -> Optional[Dict[str, Any]]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            log.warning("Ignoring the token file %s: it isn't valid JSON.", self.path)
            return None
        return data if isinstance(data, dict) else None

    def save(self, data: Dict[str, Any]) -> None:
        folder = self.path.parent
        if not folder.exists():
            folder.mkdir(parents=True, mode=0o700)
        temporary = folder / f".{self.path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                json.dump(data, file, indent=2)
                file.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def __repr__(self) -> str:
        return f"FileTokenStore({str(self.path)!r})"


@dataclass(frozen=True)
class Endpoints:
    """The sign-in service's endpoints."""

    authorization: str
    token: str
    revocation: Optional[str]


def _verifier() -> str:
    return secrets.token_urlsafe(64)  # 86 characters, within PKCE's 43 to 128


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _same(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _seconds(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError(f"{name} must be a positive number of seconds, not {value!r}.")
    return float(value)


class _Session:
    """What both sessions share: settings, the token store, PKCE, and reading the
    sign-in service's answers. Private: use OAuthSession or AsyncOAuthSession."""

    def __init__(
        self,
        client_id: str,
        *,
        client_secret: Optional[str] = None,
        scopes: Iterable[str] = DEFAULT_SCOPES,
        store: Optional[TokenStore] = None,
        redirect_port: int = DEFAULT_REDIRECT_PORT,
        open_browser: Browser = True,
        issuer: str = ISSUER,
        authorization_endpoint: Optional[str] = None,
        token_endpoint: Optional[str] = None,
        revocation_endpoint: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        refresh_margin: float = REFRESH_MARGIN,
    ) -> None:
        if not isinstance(client_id, str) or not client_id.strip():
            raise ValueError(
                "client_id is required: the id of an app client of the iON user pool "
                "(see cloud/docs/auth.md)."
            )
        if client_secret is not None and (not isinstance(client_secret, str) or not client_secret):
            raise ValueError("client_secret must be a non-empty string, or None for a public app client.")
        scope_list = (scopes,) if isinstance(scopes, str) else tuple(scopes)
        if not scope_list or not all(isinstance(s, str) and s and " " not in s for s in scope_list):
            raise ValueError("scopes must be scope names without spaces, such as SCOPE_READ.")
        if (
            isinstance(redirect_port, bool)
            or not isinstance(redirect_port, int)
            or not 0 <= redirect_port < 65536
        ):
            raise ValueError(
                f"redirect_port must be a port number (0 picks a free one), not {redirect_port!r}."
            )
        if not (isinstance(open_browser, bool) or callable(open_browser)):
            raise TypeError("open_browser must be True, False or a function that takes the sign-in URL.")
        self.client_id = client_id.strip()
        self._client_secret = client_secret
        self.scopes: Tuple[str, ...] = scope_list
        self.store: TokenStore = store if store is not None else MemoryTokenStore()
        self.redirect_port = redirect_port
        self.open_browser = open_browser
        self.issuer = secure_url(issuer, "issuer")
        self._overrides = {
            "authorization": authorization_endpoint,
            "token": token_endpoint,
            "revocation": revocation_endpoint,
        }
        self._endpoints: Optional[Endpoints] = None
        self.timeout = _seconds(timeout, "timeout")
        if (
            isinstance(refresh_margin, bool)
            or not isinstance(refresh_margin, (int, float))
            or refresh_margin < 0
        ):
            raise ValueError(f"refresh_margin must be a number of seconds, not {refresh_margin!r}.")
        self.refresh_margin = float(refresh_margin)
        self._tokens: Optional[Tokens] = None
        self._loaded = False
        self._now: Callable[[], float] = time.time  # the tests move the clock

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(client_id={self.client_id!r}, issuer={self.issuer!r}, "
            f"store={self.store!r})"
        )

    # -- the tokens ------------------------------------------------------------------

    @property
    def tokens(self) -> Optional[Tokens]:
        """The current tokens, loaded from the store on first use; None when not signed in."""
        if not self._loaded:
            self._tokens = self._load()
            self._loaded = True
        return self._tokens

    @property
    def signed_in(self) -> bool:
        """Whether there are tokens that give an access token: a refresh token, or an
        access token that hasn't expired. API v4 may still refuse them."""
        tokens = self.tokens
        return tokens is not None and (bool(tokens.refresh_token) or not self._expiring(tokens))

    def _load(self) -> Optional[Tokens]:
        data = self.store.load()
        if not isinstance(data, Mapping) or not isinstance(data.get("access_token"), str):
            return None
        if data.get("client_id") not in (None, self.client_id) or data.get("issuer") not in (
            None,
            self.issuer,
        ):
            log.debug("The token store holds another app client's tokens: ignoring them.")
            return None
        expires_at = data.get("expires_at")

        def text(key: str) -> Optional[str]:
            value = data.get(key)
            return value if isinstance(value, str) and value else None

        return Tokens(
            access_token=data["access_token"],
            expires_at=float(expires_at)
            if isinstance(expires_at, (int, float)) and not isinstance(expires_at, bool)
            else None,
            refresh_token=text("refresh_token"),
            id_token=text("id_token"),
            token_type=text("token_type") or "Bearer",
            scope=text("scope"),
        )

    def _keep(self, tokens: Tokens) -> None:
        self._tokens, self._loaded = tokens, True
        record: Dict[str, Any] = {"client_id": self.client_id, "issuer": self.issuer}
        record.update({k: v for k, v in dataclasses.asdict(tokens).items() if v is not None})
        self.store.save(record)

    def _forget(self) -> None:
        """Drop the tokens, and clear the store unless it holds another app client's record."""
        self._tokens, self._loaded = None, True
        data = self.store.load()
        if not isinstance(data, Mapping) or (
            data.get("client_id") in (None, self.client_id) and data.get("issuer") in (None, self.issuer)
        ):
            self.store.clear()

    def _stored_instead(self, tokens: Tokens) -> Optional[Tokens]:
        """Tokens in the store that another session (another program, perhaps the other
        package) saved after these ones, or None."""
        stored = self._load()
        if stored is None or (
            stored.access_token == tokens.access_token and stored.refresh_token == tokens.refresh_token
        ):
            return None
        return stored

    def _expiring(self, tokens: Tokens) -> bool:
        return tokens.expires_at is not None and self._now() >= tokens.expires_at - self.refresh_margin

    def _fresh_token(self) -> Optional[str]:
        """The access token if it won't expire within the margin; raises if there's no way to get one."""
        tokens = self.tokens
        if tokens is None:
            raise SignInRequiredError("Not signed in to iON: call sign_in() first.")
        if not self._expiring(tokens):
            return tokens.access_token
        if not tokens.refresh_token:
            raise SignInRequiredError(
                "The access token has expired and there is no refresh token: sign in again."
            )
        return None

    def _invalidate(self, token: str) -> None:
        tokens = self.tokens
        if tokens is not None and _same(tokens.access_token, token):
            self._tokens = dataclasses.replace(tokens, expires_at=0.0)  # renewed on the next call

    # -- the sign-in service -------------------------------------------------------------

    @property
    def _discovery_url(self) -> str:
        return f"{self.issuer}/.well-known/openid-configuration"

    def _needs_discovery(self) -> bool:
        return any(value is None for value in self._overrides.values())

    def _endpoints_from(self, document: Any) -> Endpoints:
        found: Dict[str, Any] = {}
        if document is not None:
            if not isinstance(document, Mapping):
                raise OAuthError(f"The discovery document at {self._discovery_url} isn't a JSON object.")
            if str(document.get("issuer", "")).rstrip("/") != self.issuer:
                raise OAuthError(
                    f"The discovery document at {self._discovery_url} is for another issuer: "
                    f"{document.get('issuer')!r}."
                )
            methods = document.get("code_challenge_methods_supported")
            if isinstance(methods, list) and "S256" not in methods:
                raise OAuthError("The sign-in service doesn't support PKCE with S256.")
            found = {
                "authorization": document.get("authorization_endpoint"),
                "token": document.get("token_endpoint"),
                "revocation": document.get("revocation_endpoint"),
            }
        chosen = {key: self._overrides[key] or found.get(key) for key in self._overrides}
        for key in ("authorization", "token"):
            if not isinstance(chosen[key], str) or not chosen[key]:
                raise OAuthError(f"The sign-in service names no {key} endpoint: pass {key}_endpoint=.")
        revocation = chosen["revocation"] if isinstance(chosen["revocation"], str) else None
        return Endpoints(
            authorization=secure_url(chosen["authorization"], "the authorization endpoint"),
            token=secure_url(chosen["token"], "the token endpoint"),
            revocation=None if revocation is None else secure_url(revocation, "the revocation endpoint"),
        )

    def authorization_url(self, endpoints: Endpoints, redirect_uri: str, state: str, challenge: str) -> str:
        """The address the browser opens to sign in."""
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(self.scopes),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        separator = "&" if "?" in endpoints.authorization else "?"
        return endpoints.authorization + separator + urlencode(params, quote_via=quote)

    def _client_auth(self, form: Dict[str, str]) -> Tuple[Dict[str, str], Dict[str, str]]:
        """Headers and form for the token and revocation endpoints: a public client
        sends its id; a confidential one also authenticates with HTTP Basic."""
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        form = {**form, "client_id": self.client_id}
        if self._client_secret is not None:
            pair = f"{quote(self.client_id, safe='')}:{quote(self._client_secret, safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
        return headers, form

    def _oauth_error(self, status: int, body: bytes, what: str) -> OAuthError:
        try:
            data = json.loads(body) if body.strip() else None
        except ValueError:
            data = None
        code = data.get("error") if isinstance(data, Mapping) and isinstance(data.get("error"), str) else None
        description = data.get("error_description") if isinstance(data, Mapping) else None
        description = description if isinstance(description, str) and description else None
        said = ": " + ", ".join(p for p in (code, description) if p) if code or description else ""
        return OAuthError(
            f"The sign-in service refused the {what} request (HTTP {status}{said}).",
            error=code,
            status=status,
            detail=description or code,
        )

    def _tokens_from(self, status: int, body: bytes, previous: Optional[Tokens], what: str) -> Tokens:
        if status != 200:
            raise self._oauth_error(status, body, what)
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        access = data.get("access_token") if isinstance(data, Mapping) else None
        if not isinstance(access, str) or not access:
            raise OAuthError(
                f"The sign-in service's answer to the {what} request has no access token.", status=status
            )
        token_type = data.get("token_type") if isinstance(data.get("token_type"), str) else "Bearer"
        if token_type.lower() != "bearer":
            raise OAuthError(f"The sign-in service gave a {token_type} token; API v4 takes Bearer tokens.")
        lifetime = data.get("expires_in")
        expires_at = None
        if isinstance(lifetime, (int, float)) and not isinstance(lifetime, bool):
            expires_at = self._now() + float(lifetime)

        def text(key: str) -> Optional[str]:
            value = data.get(key)
            return value if isinstance(value, str) and value else None

        return Tokens(
            access_token=access,
            expires_at=expires_at,
            # Cognito returns a refresh token at sign-in, and a new one at a refresh only
            # when the app client rotates them: then the new one replaces the old.
            refresh_token=text("refresh_token") or (previous.refresh_token if previous else None),
            id_token=text("id_token") or (previous.id_token if previous else None),
            token_type="Bearer",
            scope=text("scope") or (previous.scope if previous else " ".join(self.scopes)),
        )

    def _code(self, params: Optional[Dict[str, str]], state: str, timeout: float, redirect_uri: str) -> str:
        """The authorization code from the browser's redirect, after checking the state."""
        if params is None:
            raise OAuthError(
                f"No sign-in within {timeout:g} s: the browser didn't come back to {redirect_uri}."
            )
        if not _same(params.get("state", ""), state):
            raise OAuthError(
                "The sign-in answer doesn't carry this sign-in's state, so it was refused: it "
                "may belong to another sign-in, or be forged. Sign in again.",
                error="state_mismatch",
            )
        if "error" in params:
            description = params.get("error_description")
            more = f": {description}" if description else ""
            raise OAuthError(
                f"Sign-in failed ({params['error']}{more}).",
                error=params["error"],
                detail=description or params["error"],
            )
        code = params.get("code")
        if not code:
            raise OAuthError("The sign-in answer has no authorization code.")
        return code

    def _show(self, url: str) -> Any:
        if callable(self.open_browser):
            return self.open_browser(url)
        if self.open_browser:
            print(
                f"Sign in to iON in your browser. If it didn't open, go to:\n{url}",
                file=sys.stderr,
                flush=True,
            )
            webbrowser.open(url)
        else:
            print(f"Go to this address to sign in to iON:\n{url}", file=sys.stderr, flush=True)
        return None

    def _callback_server(self, state: str) -> CallbackServer:
        try:
            return CallbackServer(self.redirect_port, REDIRECT_PATH, state)
        except OSError as exc:
            raise OAuthError(str(exc)) from exc

    def _transport_error(self, exc: BaseException, url: str) -> CloudConnectionError:
        name = type(exc).__name__
        if "Timeout" in name:
            return CloudConnectionError(
                f"The sign-in service at {url} didn't answer within {self.timeout:g} s."
            )
        return CloudConnectionError(f"Can't reach the sign-in service at {url} ({exc or name}).")


class OAuthSession(_Session):
    """Signs a user in to iON and gives IonCloud a current access token::

        session = OAuthSession("<app client id>", store=FileTokenStore("~/.config/ion/tokens.json"))
        if not session.signed_in:
            session.sign_in()        # opens the browser
        with IonCloud(session) as cloud:
            ...

    Args:
        client_id: The app client's id. Required: see cloud/docs/auth.md.
        client_secret: The app client's secret, for a confidential app client
            (sent with HTTP Basic); None (the default) for a public one.
        scopes: The scopes to ask for (SCOPE_READ, SCOPE_CONTROL, ...).
        store: Where the tokens are kept: MemoryTokenStore() (the default) or
            FileTokenStore(path).
        redirect_port: The port of http://localhost:<port>/callback, which must be
            a callback URL of the app client. 0 picks a free port.
        open_browser: True opens the sign-in page with the webbrowser module (and
            prints its address); False only prints it; a function gets the address.
        issuer: The user pool's issuer, whose discovery document names the endpoints.
        authorization_endpoint, token_endpoint, revocation_endpoint: Use these
            instead of the discovered ones.
        timeout: Seconds to wait for each answer of the sign-in service.
        refresh_margin: Renew the access token this many seconds before it expires.
        http_client: An httpx.Client for the sign-in service's endpoints.

    One session can be shared by threads.
    """

    def __init__(self, client_id: str, *, http_client: Optional[httpx.Client] = None, **options: Any) -> None:
        super().__init__(client_id, **options)
        self._http = http_client
        self._own_http = http_client is None
        self._lock = threading.RLock()

    def __enter__(self) -> "OAuthSession":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the connections to the sign-in service. The tokens stay in the store."""
        if self._own_http and self._http is not None:
            self._http.close()
            self._http = None

    def _client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=self.timeout, follow_redirects=False)
        return self._http

    def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return self._client().request(method, url, timeout=self.timeout, **kwargs)
        except (httpx.HTTPError, OSError) as exc:
            raise self._transport_error(exc, url) from exc

    def endpoints(self) -> Endpoints:
        """The sign-in service's endpoints, from its discovery document (read once) or the arguments."""
        with self._lock:
            if self._endpoints is None:
                document = None
                if self._needs_discovery():
                    response = self._send("GET", self._discovery_url, headers={"Accept": "application/json"})
                    if response.status_code != 200:
                        raise OAuthError(
                            f"Can't read the discovery document at {self._discovery_url} "
                            f"(HTTP {response.status_code}).",
                            status=response.status_code,
                        )
                    try:
                        document = response.json()
                    except ValueError:
                        document = []
                self._endpoints = self._endpoints_from(document)
            return self._endpoints

    def _post(self, url: str, form: Dict[str, str]) -> httpx.Response:
        headers, data = self._client_auth(form)
        return self._send("POST", url, headers=headers, content=urlencode(data).encode("ascii"))

    def sign_in(self, *, timeout: float = SIGN_IN_TIMEOUT) -> Tokens:
        """Sign in through the browser, keep the tokens in the store and return them.

        Starts the one-shot web server on http://localhost:<redirect_port>/callback,
        opens (or prints) the sign-in page, and waits up to `timeout` seconds for
        the browser to come back with an authorization code. Then it checks the
        state, exchanges the code and its PKCE verifier for tokens.

        Raises:
            OAuthError: The user cancelled, the answer's state didn't match, the
                code was refused, or no answer came in time.
        """
        seconds = _seconds(timeout, "timeout")
        endpoints = self.endpoints()
        verifier, state = _verifier(), secrets.token_urlsafe(24)
        with self._callback_server(state) as server:
            redirect_uri = server.redirect_uri
            shown = self._show(self.authorization_url(endpoints, redirect_uri, state, _challenge(verifier)))
            if inspect.isawaitable(shown):
                getattr(shown, "close", lambda: None)()
                raise TypeError(
                    "OAuthSession's open_browser must be a plain function; use AsyncOAuthSession "
                    "for an async one."
                )
            params = server.wait(seconds)
        code = self._code(params, state, seconds, redirect_uri)
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        response = self._post(endpoints.token, form)
        tokens = self._tokens_from(response.status_code, response.content, None, "sign-in")
        with self._lock:
            self._keep(tokens)
        log.debug("Signed in to iON.")
        return tokens

    def refresh(self) -> Tokens:
        """Renew the access token with the refresh token now, and return the tokens."""
        with self._lock:
            tokens = self.tokens
            if tokens is None or not tokens.refresh_token:
                raise SignInRequiredError("There is no refresh token: sign in first.")
            return self._refresh(tokens)

    def _refresh(self, tokens: Tokens, retry: bool = True) -> Tokens:
        stored = self._stored_instead(tokens)
        if stored is not None:  # another session renewed meanwhile: use its tokens
            self._tokens = stored
            if not self._expiring(stored):
                return stored
            tokens = stored
        if not tokens.refresh_token:
            raise SignInRequiredError(
                "The access token has expired and there is no refresh token: sign in again."
            )
        response = self._post(
            self.endpoints().token, {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}
        )
        try:
            fresh = self._tokens_from(response.status_code, response.content, tokens, "refresh")
        except OAuthError as exc:
            if exc.error != "invalid_grant":
                raise
            if retry and self._stored_instead(tokens) is not None:  # rotated by another session meanwhile
                return self._refresh(tokens, retry=False)
            self._forget()
            raise SignInRequiredError(
                "The refresh token was refused (expired or revoked): sign in again.",
                error=exc.error,
                status=exc.status,
                detail=exc.detail,
            ) from exc
        self._keep(fresh)
        log.debug("Renewed the iON access token.")
        return fresh

    def __call__(self) -> str:
        """The current access token, renewed first if it expires within refresh_margin."""
        with self._lock:
            token = self._fresh_token()
            if token is not None:
                return token
            assert self._tokens is not None
            return self._refresh(self._tokens).access_token

    def invalidate(self, token: str) -> None:
        """API v4 refused `token`: renew the access token on the next call."""
        with self._lock:
            self._invalidate(token)

    def revoke(self) -> None:
        """Sign out: revoke the refresh token (which ends the access tokens it gave)
        at the sign-in service, then clear the store. When the sign-in service refuses
        or can't be reached, the tokens stay, so revoke() can be tried again."""
        with self._lock:
            tokens = self.tokens
            if tokens is not None and tokens.refresh_token:
                endpoints = self.endpoints()
                if endpoints.revocation is None:
                    raise OAuthError(
                        "The sign-in service names no revocation endpoint: pass revocation_endpoint=."
                    )
                response = self._post(endpoints.revocation, {"token": tokens.refresh_token})
                if response.status_code != 200:
                    raise self._oauth_error(response.status_code, response.content, "revocation")
            self._forget()


class AsyncOAuthSession(_Session):
    """OAuthSession for asyncio code: the token provider of AsyncIonCloud::

        session = AsyncOAuthSession("<app client id>", store=FileTokenStore("~/.config/ion/tokens.json"))
        if not session.signed_in:
            await session.sign_in()
        async with AsyncIonCloud(session) as cloud:
            ...

    It takes the arguments of OAuthSession, with an httpx.AsyncClient as
    http_client, and open_browser may also be an async function. Use it from one
    event loop at a time.
    """

    def __init__(
        self, client_id: str, *, http_client: Optional[httpx.AsyncClient] = None, **options: Any
    ) -> None:
        super().__init__(client_id, **options)
        self._http = http_client
        self._own_http = http_client is None
        self._lock_loop: Optional[asyncio.AbstractEventLoop] = None
        self._async_lock: Optional[asyncio.Lock] = None
        self._http_loop: Optional[asyncio.AbstractEventLoop] = None

    async def __aenter__(self) -> "AsyncOAuthSession":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connections to the sign-in service. The tokens stay in the store."""
        if self._own_http and self._http is not None:
            client, self._http = self._http, None
            if self._http_loop is asyncio.get_running_loop():
                await client.aclose()

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock_loop is not loop or self._async_lock is None:
            self._lock_loop, self._async_lock = loop, asyncio.Lock()
        return self._async_lock

    def _client(self) -> httpx.AsyncClient:
        if not self._own_http:
            assert self._http is not None
            return self._http
        loop = asyncio.get_running_loop()
        if self._http is None or self._http_loop is not loop:
            self._http = httpx.AsyncClient(timeout=self.timeout, follow_redirects=False)
            self._http_loop = loop
        return self._http

    async def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._client().request(method, url, timeout=self.timeout, **kwargs)
        except (httpx.HTTPError, OSError) as exc:
            raise self._transport_error(exc, url) from exc

    async def endpoints(self) -> Endpoints:
        """The sign-in service's endpoints, from its discovery document (read once) or the arguments."""
        if self._endpoints is None:
            document = None
            if self._needs_discovery():
                response = await self._send(
                    "GET", self._discovery_url, headers={"Accept": "application/json"}
                )
                if response.status_code != 200:
                    raise OAuthError(
                        f"Can't read the discovery document at {self._discovery_url} "
                        f"(HTTP {response.status_code}).",
                        status=response.status_code,
                    )
                try:
                    document = response.json()
                except ValueError:
                    document = []
            self._endpoints = self._endpoints_from(document)
        return self._endpoints

    async def _post(self, url: str, form: Dict[str, str]) -> httpx.Response:
        headers, data = self._client_auth(form)
        return await self._send("POST", url, headers=headers, content=urlencode(data).encode("ascii"))

    async def sign_in(self, *, timeout: float = SIGN_IN_TIMEOUT) -> Tokens:
        """Sign in through the browser. See OAuthSession.sign_in()."""
        seconds = _seconds(timeout, "timeout")
        endpoints = await self.endpoints()
        verifier, state = _verifier(), secrets.token_urlsafe(24)
        server = self._callback_server(state)
        try:
            redirect_uri = server.redirect_uri
            shown = self._show(self.authorization_url(endpoints, redirect_uri, state, _challenge(verifier)))
            if inspect.isawaitable(shown):
                await shown
            deadline = time.monotonic() + seconds
            while not server.done and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            params = server.params
        finally:
            await asyncio.get_running_loop().run_in_executor(None, server.close)  # off the event loop
        code = self._code(params, state, seconds, redirect_uri)
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        response = await self._post(endpoints.token, form)
        tokens = self._tokens_from(response.status_code, response.content, None, "sign-in")
        async with self._lock():
            self._keep(tokens)
        log.debug("Signed in to iON.")
        return tokens

    async def refresh(self) -> Tokens:
        """Renew the access token with the refresh token now, and return the tokens."""
        async with self._lock():
            tokens = self.tokens
            if tokens is None or not tokens.refresh_token:
                raise SignInRequiredError("There is no refresh token: sign in first.")
            return await self._refresh(tokens)

    async def _refresh(self, tokens: Tokens, retry: bool = True) -> Tokens:
        stored = self._stored_instead(tokens)
        if stored is not None:  # another session renewed meanwhile: use its tokens
            self._tokens = stored
            if not self._expiring(stored):
                return stored
            tokens = stored
        if not tokens.refresh_token:
            raise SignInRequiredError(
                "The access token has expired and there is no refresh token: sign in again."
            )
        endpoints = await self.endpoints()
        response = await self._post(
            endpoints.token, {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}
        )
        try:
            fresh = self._tokens_from(response.status_code, response.content, tokens, "refresh")
        except OAuthError as exc:
            if exc.error != "invalid_grant":
                raise
            if retry and self._stored_instead(tokens) is not None:  # rotated by another session meanwhile
                return await self._refresh(tokens, retry=False)
            self._forget()
            raise SignInRequiredError(
                "The refresh token was refused (expired or revoked): sign in again.",
                error=exc.error,
                status=exc.status,
                detail=exc.detail,
            ) from exc
        self._keep(fresh)
        log.debug("Renewed the iON access token.")
        return fresh

    async def __call__(self) -> str:
        """The current access token, renewed first if it expires within refresh_margin."""
        async with self._lock():
            token = self._fresh_token()
            if token is not None:
                return token
            assert self._tokens is not None
            return (await self._refresh(self._tokens)).access_token

    def invalidate(self, token: str) -> None:
        """API v4 refused `token`: renew the access token on the next call."""
        self._invalidate(token)

    async def revoke(self) -> None:
        """Sign out: revoke the refresh token at the sign-in service, then clear the store."""
        async with self._lock():
            tokens = self.tokens
            if tokens is not None and tokens.refresh_token:
                endpoints = await self.endpoints()
                if endpoints.revocation is None:
                    raise OAuthError(
                        "The sign-in service names no revocation endpoint: pass revocation_endpoint=."
                    )
                response = await self._post(endpoints.revocation, {"token": tokens.refresh_token})
                if response.status_code != 200:
                    raise self._oauth_error(response.status_code, response.content, "revocation")
            self._forget()
