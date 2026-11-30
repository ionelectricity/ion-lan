"""AsyncIonCloud against the fake cloud: the same behaviour as IonCloud, with await."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator

import httpx
import pytest

from ion_cloud import (
    AsyncIonCloud,
    AuthenticationError,
    CloudConnectionError,
    CommandTimeoutError,
    GroupMode,
    GroupModeError,
    NotFoundError,
    PermissionDeniedError,
    PowerQualityEvent,
    RateLimitError,
    RelayReading,
    StaticToken,
)

from .conftest import OTHER_RELAY, RELAY, TOKEN, UNASSIGNED_RELAY, api_requests

pytestmark = pytest.mark.anyio

START = datetime(2026, 11, 1, tzinfo=timezone.utc)
END = START + timedelta(hours=1)


@pytest.fixture
async def acloud(fake: Any) -> AsyncIterator[AsyncIonCloud]:
    async with AsyncIonCloud(StaticToken(TOKEN), base_url=fake.base_url) as client:
        client._poll_interval = 0.02
        yield client


async def test_telemetry_pages(fake: Any, acloud: AsyncIonCloud) -> None:
    readings = [r async for r in acloud.telemetry("smart-relay", RELAY, START, END, limit=8)]
    assert len(readings) == 30 and isinstance(readings[0], RelayReading)
    assert [r.time for r in readings] == [START + timedelta(minutes=i) for i in range(30)]
    assert len(api_requests(fake, "GET")) == 4


async def test_latest_and_events(acloud: AsyncIonCloud) -> None:
    latest = await acloud.latest_telemetry("hanblue", "A0B1C2D3E4F5")
    assert latest is not None and latest.time == START + timedelta(minutes=29)
    events = [
        e async for e in acloud.events("smart-relay", RELAY, "2024-01-01T00:00:00Z", "2025-01-01T00:00:00Z")
    ]
    assert [e.type for e in events] == [
        "relay_changed",
        "device_event",
        "power_quality_event",
        "power_quality_event",
    ]
    assert isinstance(events[2], PowerQualityEvent) and events[2].duration == 0.12


async def test_errors(fake: Any, acloud: AsyncIonCloud) -> None:
    with pytest.raises(PermissionDeniedError):
        await acloud.relay_groups(OTHER_RELAY)
    with pytest.raises(NotFoundError):
        await acloud.relay_groups(UNASSIGNED_RELAY)
    fake.control(
        settings={
            "fail_next": [
                {
                    "status": 429,
                    "body": {"detail": "Too Many Requests. Please try again later."},
                    "headers": {"Retry-After": "3"},
                }
            ]
        }
    )
    with pytest.raises(RateLimitError) as limited:
        await acloud.relay_groups(RELAY)
    assert limited.value.retry_after == 3.0


async def test_commands_and_wait(fake: Any, acloud: AsyncIonCloud) -> None:
    groups = await acloud.set_group(RELAY, 1, False, wait=True)
    assert groups is not None and groups.group(1).on is False
    groups = await acloud.set_group_mode(RELAY, 1, "schedule", wait=True)
    assert groups is not None and groups.group(1).mode is GroupMode.SCHEDULE
    assert [r["body"] for r in api_requests(fake, "PATCH")] == [
        '{"group_1":{"relayMode":"manual_override","relayState":false}}',
        '{"group_1":{"relayMode":"schedule"}}',
    ]
    fake.control(groups=[{"id": RELAY, "group": 2, "relayMode": "local_control"}])
    with pytest.raises(GroupModeError):
        await acloud.set_group(RELAY, 2, True)
    fake.control(settings={"relay_online": False})
    with pytest.raises(CommandTimeoutError):
        await acloud.set_group(RELAY, 3, False, wait=True, timeout=0.2)


async def test_timetable(acloud: AsyncIonCloud) -> None:
    upload = await acloud.upload_timetable(RELAY, "empty.ndjson", b"", deliver=False)
    assert (upload.status, upload.entries) == ("STORED", 0)
    assert (await acloud.timetable(RELAY)).status == "NO_TIMETABLE_ACTIVE"


async def test_async_token_provider_renews_after_a_401(fake: Any) -> None:
    class Provider:
        def __init__(self) -> None:
            self.token, self.invalidated = "stale-token", []

        async def __call__(self) -> str:
            return self.token

        async def invalidate(self, token: str) -> None:
            self.invalidated.append(token)
            self.token = TOKEN

    provider = Provider()
    async with AsyncIonCloud(provider, base_url=fake.base_url) as cloud:
        assert (await cloud.state("smart-relay", RELAY, "main"))["firmwareVersion"] == "1.4.2"
    assert provider.invalidated == ["stale-token"]
    assert [r["status"] for r in fake.requests()] == [401, 200]


async def test_still_refused_after_renewal(fake: Any) -> None:
    async with AsyncIonCloud(StaticToken("bad"), base_url=fake.base_url) as cloud:
        with pytest.raises(AuthenticationError):
            await cloud.relay_groups(RELAY)


async def test_injected_client_and_transport_errors(fake: Any) -> None:
    async with httpx.AsyncClient() as client:
        async with AsyncIonCloud(StaticToken(TOKEN), base_url=fake.base_url, http_client=client) as cloud:
            await cloud.relay_groups(RELAY)
        assert not client.is_closed
    port = fake.port
    fake.stop()
    async with AsyncIonCloud(StaticToken(TOKEN), base_url=f"http://127.0.0.1:{port}/v4") as cloud:
        with pytest.raises(CloudConnectionError):
            await cloud.relay_groups(RELAY)


def test_one_client_in_two_event_loops(fake: Any) -> None:
    cloud = AsyncIonCloud(StaticToken(TOKEN), base_url=fake.base_url)

    async def read() -> str:
        return (await cloud.relay_groups(RELAY)).device_id

    assert asyncio.run(read()) == RELAY
    assert asyncio.run(read()) == RELAY  # opens new connections in the new loop
    asyncio.run(cloud.aclose())
