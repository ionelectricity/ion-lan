"""Signing in against the fake Cognito: the PKCE flow through a simulated browser, the
token store, renewing on expiry and after a 401, rotation, revocation and failures."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from ion_cloud import (
    SCOPE_CONTROL,
    SCOPE_READ,
    AsyncIonCloud,
    AsyncOAuthSession,
    AuthenticationError,
    FileTokenStore,
    IonCloud,
    MemoryTokenStore,
    OAuthError,
    OAuthSession,
    SignInRequiredError,
    StaticToken,
)

from .conftest import RELAY, browser


def oauth_log(fake: Any, endpoint: str) -> list:
    return [r for r in httpx.get(f"{fake.url}/__fake/oauth").json() if r["endpoint"] == endpoint]


def session_for(fake: Any, **options: Any) -> OAuthSession:
    options.setdefault("open_browser", browser())
    return OAuthSession("test-client", issuer=fake.issuer, redirect_port=0, **options)


def test_sign_in_with_pkce(fake: Any, tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path / "tokens.json")
    with session_for(fake, store=store, scopes=["openid", SCOPE_READ, SCOPE_CONTROL]) as session:
        assert not session.signed_in
        tokens = session.sign_in(timeout=10)
        assert session.signed_in and tokens.access_token.startswith("fake-at-") and tokens.refresh_token

    authorize = oauth_log(fake, "authorize")[0]["query"]
    assert authorize["response_type"] == "code" and authorize["client_id"] == "test-client"
    assert authorize["code_challenge_method"] == "S256" and len(authorize["state"]) >= 32
    assert authorize["scope"] == f"openid {SCOPE_READ} {SCOPE_CONTROL}"
    redirect = urlsplit(authorize["redirect_uri"])
    assert (redirect.scheme, redirect.hostname, redirect.path) == ("http", "localhost", "/callback")

    exchange = oauth_log(fake, "token")[0]["form"]
    assert (
        exchange["grant_type"] == "authorization_code"
        and exchange["redirect_uri"] == authorize["redirect_uri"]
    )
    verifier = exchange["code_verifier"]
    assert 43 <= len(verifier) <= 128
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    assert digest == authorize["code_challenge"]

    saved = json.loads((tmp_path / "tokens.json").read_text())
    assert list(saved) == [
        "client_id",
        "issuer",
        "access_token",
        "expires_at",
        "refresh_token",
        "id_token",
        "token_type",
        "scope",
    ]  # the JavaScript package writes the same
    assert saved["access_token"] == tokens.access_token and saved["refresh_token"] == tokens.refresh_token
    assert saved["client_id"] == "test-client" and saved["issuer"] == fake.issuer
    assert saved["expires_at"] == pytest.approx(time.time() + 3600, abs=30)

    with IonCloud(
        OAuthSession("test-client", issuer=fake.issuer, store=store), base_url=fake.base_url
    ) as cloud:
        assert cloud.relay_groups(RELAY).device_id == RELAY  # a later run uses the stored tokens
    assert fake.requests()[-1]["authorization"] == f"Bearer {tokens.access_token}"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_token_file_permissions(fake: Any, tmp_path: Path) -> None:
    path = tmp_path / "new-folder" / "tokens.json"
    old = os.umask(0o002)  # permissive, so the store must set the permissions itself
    try:
        with session_for(fake, store=FileTokenStore(path)) as session:
            session.sign_in(timeout=10)
            session.refresh()
    finally:
        os.umask(old)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["tokens.json"]  # no temporary file left


def test_renews_shortly_before_expiry(fake: Any) -> None:
    with session_for(fake) as session:
        first = session.sign_in(timeout=10)
        assert session() == first.access_token
        assert oauth_log(fake, "token")[-1]["form"]["grant_type"] == "authorization_code"
        session._now = lambda: first.expires_at - 30  # within the 60 s margin
        renewed = session()
        assert renewed != first.access_token
        refresh = oauth_log(fake, "token")[-1]["form"]
        assert refresh["grant_type"] == "refresh_token" and refresh["refresh_token"] == first.refresh_token
        assert (
            session.tokens is not None and session.tokens.refresh_token == first.refresh_token
        )  # not rotated


def test_keeps_a_rotated_refresh_token(fake: Any, tmp_path: Path) -> None:
    fake.control(settings={"rotate_refresh_tokens": True})
    store = FileTokenStore(tmp_path / "tokens.json")
    with session_for(fake, store=store) as session:
        first = session.sign_in(timeout=10)
        second = session.refresh()
        assert second.refresh_token and second.refresh_token != first.refresh_token
        assert json.loads((tmp_path / "tokens.json").read_text())["refresh_token"] == second.refresh_token
        third = session.refresh()  # with the rotated token: the old one is no longer valid
        assert third.access_token != second.access_token


def test_renews_once_after_a_401(fake: Any) -> None:
    with session_for(fake) as session:
        session.sign_in(timeout=10)
        with IonCloud(session, base_url=fake.base_url) as cloud:
            cloud.relay_groups(RELAY)
            fake.control(expire_access_tokens=True)  # the cloud ends the token before its expiry time
            assert cloud.relay_groups(RELAY).device_id == RELAY
    statuses = [(r["status"], r["authorization"]) for r in fake.requests()]
    assert [s for s, _ in statuses] == [200, 401, 200]
    assert statuses[1][1] != statuses[2][1]
    assert oauth_log(fake, "token")[-1]["form"]["grant_type"] == "refresh_token"


def test_refused_refresh_token_needs_a_new_sign_in(fake: Any, tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path / "tokens.json")
    with session_for(fake, store=store) as session:
        tokens = session.sign_in(timeout=10)
        httpx.post(
            f"{fake.url}/oauth2/revoke", data={"token": tokens.refresh_token, "client_id": "test-client"}
        )
        session._now = lambda: time.time() + 7200
        with pytest.raises(SignInRequiredError) as error:
            session()
    assert error.value.error == "invalid_grant" and error.value.status == 400
    assert not session.signed_in and not (tmp_path / "tokens.json").exists()


def test_revoke(fake: Any, tmp_path: Path) -> None:
    store = FileTokenStore(tmp_path / "tokens.json")
    with session_for(fake, store=store) as session:
        tokens = session.sign_in(timeout=10)
        session.revoke()
        assert not session.signed_in and not (tmp_path / "tokens.json").exists()
        with pytest.raises(SignInRequiredError):
            session()
    revoke = oauth_log(fake, "revoke")[0]["form"]
    assert revoke == {"token": tokens.refresh_token, "client_id": "test-client"}
    with IonCloud(StaticToken(tokens.access_token), base_url=fake.base_url) as cloud:
        with pytest.raises(AuthenticationError):  # revoking the refresh token ends its access tokens
            cloud.relay_groups(RELAY)


def test_confidential_client_uses_basic_auth(fake: Any) -> None:
    with OAuthSession(
        "secret-client",
        client_secret="test-secret",
        issuer=fake.issuer,
        redirect_port=0,
        open_browser=browser(),
    ) as session:
        session.sign_in(timeout=10)
        assert "test-secret" not in repr(session)
        session.refresh()
    assert all(r["basic"] for r in oauth_log(fake, "token"))
    with OAuthSession(
        "secret-client", client_secret="wrong", issuer=fake.issuer, redirect_port=0, open_browser=browser()
    ) as session:
        with pytest.raises(OAuthError) as error:
            session.sign_in(timeout=10)
    assert error.value.error == "invalid_client" and error.value.status == 401


def test_state_mismatch_is_refused(fake: Any) -> None:
    def forged(location: str) -> str:
        url = urlsplit(location)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        return f"{url.scheme}://{url.netloc}{url.path}?code={query['code']}&state=forged"

    with session_for(fake, open_browser=browser(forged)) as session:
        with pytest.raises(OAuthError) as error:
            session.sign_in(timeout=10)
    assert error.value.error == "state_mismatch" and not session.signed_in
    assert oauth_log(fake, "token") == []  # the code was never exchanged


def test_user_denies(fake: Any) -> None:
    fake.control(settings={"deny_authorize": True})
    with session_for(fake) as session:
        with pytest.raises(OAuthError) as error:
            session.sign_in(timeout=10)
    assert error.value.error == "access_denied" and error.value.detail == "The user denied the request"


def test_no_answer_in_time(fake: Any) -> None:
    with session_for(fake, open_browser=lambda url: None) as session:
        with pytest.raises(OAuthError, match="No sign-in within"):
            session.sign_in(timeout=0.3)


def test_invalid_scope(fake: Any) -> None:
    with session_for(fake, scopes=["openid", "admin"]) as session:
        with pytest.raises(OAuthError) as error:
            session.sign_in(timeout=10)
    assert error.value.error == "invalid_scope"


def test_discovery_is_read_once_and_checked(fake: Any) -> None:
    with session_for(fake) as session:
        endpoints = session.endpoints()
        assert (
            endpoints.token == f"{fake.url}/oauth2/token"
            and endpoints.revocation == f"{fake.url}/oauth2/revoke"
        )
        assert session.endpoints() is endpoints
    with OAuthSession("test-client", issuer=f"{fake.url}/eu-central-1_Fzbfyp34o/") as session:
        session.endpoints()  # a trailing slash is the same issuer
    with OAuthSession("test-client", issuer=f"{fake.url}/other-pool") as session:
        with pytest.raises(OAuthError, match="discovery document"):
            session.endpoints()


def test_endpoints_can_be_given(fake: Any) -> None:
    with OAuthSession(
        "test-client",
        issuer="https://unused.example",
        redirect_port=0,
        open_browser=browser(),
        authorization_endpoint=f"{fake.url}/oauth2/authorize",
        token_endpoint=f"{fake.url}/oauth2/token",
        revocation_endpoint=f"{fake.url}/oauth2/revoke",
    ) as session:
        session.sign_in(timeout=10)
        session.revoke()


def test_stored_tokens_of_another_client_are_ignored(fake: Any) -> None:
    store = MemoryTokenStore()
    store.save({"client_id": "other-client", "access_token": "x", "refresh_token": "y", "expires_at": 1})
    assert not OAuthSession("test-client", issuer=fake.issuer, store=store).signed_in


def test_not_signed_in(fake: Any) -> None:
    with IonCloud(OAuthSession("test-client", issuer=fake.issuer), base_url=fake.base_url) as cloud:
        with pytest.raises(SignInRequiredError, match="sign_in"):
            cloud.relay_groups(RELAY)
    assert fake.requests() == []


def test_settings_are_checked() -> None:
    with pytest.raises(ValueError, match="client_id"):
        OAuthSession("")
    with pytest.raises(ValueError, match="redirect_port"):
        OAuthSession("x", redirect_port=70000)
    with pytest.raises(ValueError, match="scopes"):
        OAuthSession("x", scopes=["two words"])


def test_tokens_never_show(
    fake: Any, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with session_for(fake) as session:
        tokens = session.sign_in(timeout=10)
        session.refresh()
        with IonCloud(session, base_url=fake.base_url) as cloud:
            cloud.relay_groups(RELAY)
        assert session.tokens is not None
        shown = repr(session.tokens) + repr(session) + caplog.text + "".join(capsys.readouterr())
    for secret in (tokens.access_token, tokens.refresh_token, tokens.id_token, session.tokens.access_token):
        assert secret and secret not in shown


def test_the_url_is_printed_when_the_browser_is_off(fake: Any, capsys: pytest.CaptureFixture) -> None:
    with session_for(fake, open_browser=False) as session:
        with pytest.raises(OAuthError):
            session.sign_in(timeout=0.2)
    printed = capsys.readouterr().err
    assert "Go to this address to sign in to iON" in printed and f"{fake.url}/oauth2/authorize?" in printed


# -- asyncio -------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_async_sign_in_refresh_and_revoke(fake: Any, tmp_path: Path) -> None:
    async def open_page(url: str) -> None:
        async with httpx.AsyncClient() as client:
            page = await client.get(url)
            await client.get(page.headers["location"])

    store = FileTokenStore(tmp_path / "tokens.json")
    async with AsyncOAuthSession(
        "test-client", issuer=fake.issuer, redirect_port=0, open_browser=open_page, store=store
    ) as session:
        tokens = await session.sign_in(timeout=10)
        assert await session() == tokens.access_token
        async with AsyncIonCloud(session, base_url=fake.base_url) as cloud:
            assert (await cloud.relay_groups(RELAY)).device_id == RELAY
            fake.control(expire_access_tokens=True)
            assert (await cloud.relay_groups(RELAY)).device_id == RELAY  # renewed after the 401
        assert [r["status"] for r in fake.requests()] == [200, 401, 200]
        session._now = lambda: time.time() + 7200
        renewed = await session()
        assert renewed != tokens.access_token
        await session.revoke()
        assert not session.signed_in and not (tmp_path / "tokens.json").exists()
    assert len(oauth_log(fake, "revoke")) == 1


@pytest.mark.anyio
async def test_async_sign_in_with_a_plain_browser_function(fake: Any) -> None:
    async with AsyncOAuthSession(
        "test-client", issuer=fake.issuer, redirect_port=0, open_browser=browser()
    ) as session:
        await session.sign_in(timeout=10)
        assert session.signed_in


def test_two_sessions_share_a_store_with_rotation(fake: Any, tmp_path: Path) -> None:
    """One session's rotation must not make the other clear the shared file."""
    fake.control(settings={"rotate_refresh_tokens": True})
    store = FileTokenStore(tmp_path / "tokens.json")
    with session_for(fake, store=store) as first:
        signed = first.sign_in(timeout=10)
        second = OAuthSession("test-client", issuer=fake.issuer, store=store)
        assert second.tokens is not None and second.tokens.refresh_token == signed.refresh_token
        rotated = first.refresh()  # the token second holds in memory is no longer valid
        second._now = lambda: time.time() + 3570  # second's access token is about to expire
        token = second()
        assert token and (tmp_path / "tokens.json").exists()
        used = [r["form"].get("refresh_token") for r in oauth_log(fake, "token")][-1]
        assert used == rotated.refresh_token  # second took the rotated token from the store
        second.close()


def test_an_idle_connection_does_not_hold_up_the_sign_in(fake: Any) -> None:
    import socket

    idle: list = []

    def open_page(url: str) -> None:
        port = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0]).port
        idle.append(socket.create_connection(("127.0.0.1", port)))  # a browser's speculative connection
        browser()(url)

    started = time.monotonic()
    with session_for(fake, open_browser=open_page) as session:
        session.sign_in(timeout=10)
    assert time.monotonic() - started < 3
    idle[0].close()


def test_the_page_says_when_the_state_is_wrong(fake: Any) -> None:
    answers: list = []

    def open_page(url: str) -> None:
        location = httpx.get(url).headers["location"]
        answers.append(httpx.get(location.replace("state=", "state=x")))

    with session_for(fake, open_browser=open_page) as session:
        with pytest.raises(OAuthError, match="state"):
            session.sign_in(timeout=10)
    assert answers[0].status_code == 400 and "Sign-in refused" in answers[0].text


def test_revoke_leaves_another_clients_record(fake: Any) -> None:
    store = MemoryTokenStore()
    record = {"client_id": "other-client", "access_token": "x", "refresh_token": "y"}
    store.save(record)
    with OAuthSession("test-client", issuer=fake.issuer, store=store) as session:
        session.revoke()
    assert store.load() == record


def test_plain_http_only_for_this_computer() -> None:
    with pytest.raises(ValueError, match="https"):
        IonCloud(StaticToken("x"), base_url="http://api.example.com/v4")
    with pytest.raises(ValueError, match="https"):
        OAuthSession("x", issuer="http://example.com/pool")
    IonCloud(StaticToken("x"), base_url="http://localhost:8000/v4").close()


def test_threads_share_one_renewal(fake: Any) -> None:
    from concurrent.futures import ThreadPoolExecutor

    with session_for(fake) as session:
        first = session.sign_in(timeout=10)
        session._now = lambda: time.time() + 7200
        with ThreadPoolExecutor(4) as pool:
            tokens = set(pool.map(lambda _: session(), range(8)))
    assert len(tokens) == 1 and first.access_token not in tokens
    assert len([r for r in oauth_log(fake, "token") if r["form"]["grant_type"] == "refresh_token"]) == 1


def test_a_discovery_document_without_optional_fields() -> None:
    issuer = "https://issuer.example/pool"
    document = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/authorize",
        "token_endpoint": f"{issuer}/token",
    }
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=document)))
    with OAuthSession("x", issuer=issuer, http_client=client) as session:
        endpoints = session.endpoints()
    assert (endpoints.token, endpoints.revocation) == (f"{issuer}/token", None)
    document["code_challenge_methods_supported"] = ["plain"]
    with OAuthSession("x", issuer=issuer, http_client=client) as session:
        with pytest.raises(OAuthError, match="S256"):
            session.endpoints()
    client.close()
