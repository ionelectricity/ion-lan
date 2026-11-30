"""The synchronous client against the fake cloud: pages, decoding, shadows, timetables, errors."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from ion_cloud import (
    ApiError,
    AuthenticationError,
    CloudConnectionError,
    ConflictError,
    DeviceEvent,
    InvalidRequestError,
    IonCloud,
    IonCloudError,
    MeterReading,
    NotFoundError,
    PermissionDeniedError,
    PowerQualityEvent,
    RateLimitError,
    RelayChanged,
    RelayReading,
    ServerError,
    StaticToken,
)

from .conftest import CENTRAL, OTHER_RELAY, RELAY, TOKEN, UNASSIGNED_RELAY, api_requests

START = datetime(2026, 11, 1, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
ALL_TIME = (datetime(2020, 1, 1, tzinfo=timezone.utc), datetime(2030, 1, 1, tzinfo=timezone.utc))


def telemetry_requests(fake: Any) -> list:
    return [r for r in api_requests(fake, "GET") if r["path"].endswith("/telemetry/")]


def test_telemetry_follows_every_page(fake: Any, cloud: IonCloud) -> None:
    readings = list(cloud.telemetry("smart-relay", RELAY, START, END, limit=7))
    assert len(readings) == 30 and all(isinstance(r, RelayReading) for r in readings)
    assert [r.time for r in readings] == [START + timedelta(minutes=i) for i in range(30)]
    requests = telemetry_requests(fake)
    assert [r["query"].get("next_token") is None for r in requests] == [True, False, False, False, False]
    first = requests[0]["query"]
    assert first == {
        "start_time": "2026-11-01T00:00:00.000Z",
        "end_time": "2026-11-01T01:00:00.000Z",
        "order": "asc",
        "limit": "7",
    }
    assert requests[0]["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(requests[1]["query"]["next_token"]) == {
        "id": RELAY,
        "time": int(START.timestamp()) + 6 * 60,
    }


def test_a_full_last_page_ends_with_an_empty_one(fake: Any, cloud: IonCloud) -> None:
    """DynamoDB gives a next_token whenever a page is full, so the last page can be empty."""
    assert len(list(cloud.telemetry("smart-relay", RELAY, START, END, limit=10))) == 30
    assert len(telemetry_requests(fake)) == 4


def test_short_pages_with_a_next_token(fake: Any, cloud: IonCloud) -> None:
    """DynamoDB also stops at 1 MB, so a page can be shorter than the limit and still go on."""
    fake.control(settings={"page_cap": 4})
    assert len(list(cloud.telemetry("smart-relay", RELAY, START, END, limit=1000))) == 30
    assert len(telemetry_requests(fake)) == 8


def test_newest_first(cloud: IonCloud) -> None:
    readings = list(cloud.telemetry("smart-relay", RELAY, START, END, order="desc", limit=11))
    assert readings[0].time == START + timedelta(minutes=29) and readings[-1].time == START


def test_iteration_fetches_pages_only_as_needed(fake: Any, cloud: IonCloud) -> None:
    stream = cloud.telemetry("smart-relay", RELAY, START, END, limit=5)
    assert telemetry_requests(fake) == []
    next(stream)
    assert len(telemetry_requests(fake)) == 1


def test_relay_reading_values(cloud: IonCloud) -> None:
    reading = next(iter(cloud.telemetry("smart-relay", RELAY, START, START)))
    assert reading.device_id == RELAY
    channel = reading.channel(4)
    assert (channel.voltage, channel.current, channel.active_power, channel.power_factor) == (
        230.16,
        5.0,
        -480.0,
        -0.512,
    )
    assert channel.energy_imported == 152004.0 and channel.mode == "external" and channel.relay_on is True
    assert reading.channel(3).relay_on is False
    assert channel.raw["pam"] == 480 and "vrms" not in channel.raw
    with pytest.raises(LookupError):
        reading.channel(5)


def test_hanblue_telemetry(cloud: IonCloud) -> None:
    readings = list(cloud.telemetry("hanblue", CENTRAL, START, END))
    assert len(readings) == 30 and isinstance(readings[0], MeterReading)
    first = readings[0]
    assert (first.active_power, first.energy_imported, first.power_factor) == (1234.0, 123456.0, 0.823)
    assert first.phase(3).voltage == 229.8 and first.tariffs[1].energy_imported == 23456.0


def test_latest_telemetry(fake: Any, cloud: IonCloud) -> None:
    latest = cloud.latest_telemetry("smart-relay", RELAY)
    assert latest is not None and latest.time == START + timedelta(minutes=29)
    query = telemetry_requests(fake)[-1]["query"]
    assert (
        query["order"] == "desc"
        and query["limit"] == "1"
        and query["start_time"] == "1970-01-01T00:00:00.000Z"
    )
    fake.control(devices=[{"type": "smart-relay", "id": "HB4-EMPTY1", "owners": ["user-1"]}])
    assert cloud.latest_telemetry("smart-relay", "HB4-EMPTY1") is None


def test_events_flatten_power_quality_messages(cloud: IonCloud) -> None:
    events = list(cloud.events("smart-relay", RELAY, *ALL_TIME))
    assert [type(e) for e in events] == [RelayChanged, DeviceEvent, PowerQualityEvent, PowerQualityEvent]
    assert [e.time.second for e in events] == [0, 1, 2, 2]
    assert events[0].changes[0].group == 1 and events[3].voltage == 90.0


def test_hanblue_events_stay_raw(fake: Any, cloud: IonCloud) -> None:
    fake.control(
        rows=[
            {
                "type": "hanblue",
                "id": CENTRAL,
                "kind": "events",
                "rows": [{"time": 1793491200, "error": "meter link lost"}],
            }
        ]
    )
    events = list(cloud.events("hanblue", CENTRAL, *ALL_TIME))
    assert (
        len(events) == 1 and events[0].type == "raw_event" and events[0].raw == {"error": "meter link lost"}
    )


def test_arguments_are_checked_before_any_request(fake: Any, cloud: IonCloud) -> None:
    with pytest.raises(ValueError, match="type"):
        cloud.telemetry("relay", RELAY, START, END)
    with pytest.raises(ValueError, match="time zone"):
        cloud.telemetry("smart-relay", RELAY, datetime(2026, 11, 1), END)
    with pytest.raises(ValueError, match="limit"):
        cloud.telemetry("smart-relay", RELAY, START, END, limit=5001)
    with pytest.raises(ValueError, match="order"):
        cloud.events("smart-relay", RELAY, START, END, order="newest")
    with pytest.raises(ValueError, match="after end"):
        cloud.events("smart-relay", RELAY, END, START)
    with pytest.raises(ValueError, match="name"):
        cloud.state("smart-relay", RELAY, "ota_timetable")
    assert fake.requests() == []


def test_iso_text_times(fake: Any, cloud: IonCloud) -> None:
    readings = list(
        cloud.telemetry("smart-relay", RELAY, "2026-11-01T01:00:00+01:00", "2026-11-01T00:02:00Z")
    )
    assert len(readings) == 3
    assert telemetry_requests(fake)[0]["query"]["start_time"] == "2026-11-01T00:00:00.000Z"


def test_state_and_update_state(fake: Any, cloud: IonCloud) -> None:
    main = cloud.state("smart-relay", RELAY, "main")
    assert main["firmwareVersion"] == "1.4.2"
    central = cloud.state("hanblue", CENTRAL, "main")
    assert central["device_config"]["publication_frequency_sec"] == 60
    confirmed = cloud.update_state(
        "hanblue", CENTRAL, "main", {"device_config": {"publication_frequency_sec": 30}}
    )
    assert confirmed == {"device_config": {"publication_frequency_sec": 30}}
    patch = api_requests(fake, "PATCH")[-1]
    assert patch["body"] == '{"device_config":{"publication_frequency_sec":30}}'
    assert patch["content_type"] == "application/json"


def test_timetable_upload_and_status(fake: Any, cloud: IonCloud) -> None:
    assert cloud.timetable(RELAY).status == "NO_TIMETABLE_ACTIVE"
    fake.control(settings={"apply_delay": 0.5})  # the simulated relay downloads for half a second
    content = (
        '{"UTC":[2026,11,30,8,0,0,0],"groupOn":[1,0,0,0]}\n'
        '{"UTC":[2026,11,30,18,0,0,0],"groupOff":[1,0,0,0]}\n'
    )
    upload = cloud.upload_timetable(RELAY, "week.ndjson", content)
    assert (upload.status, upload.entries, upload.file_name) == ("SENT", 2, "week.ndjson") and upload.ota_id
    request = api_requests(fake, "POST")[-1]
    assert request["query"] == {"deliver": "true"} and "multipart/form-data" in request["content_type"]
    with pytest.raises(ConflictError) as error:  # the relay is still downloading the first one
        cloud.upload_timetable(RELAY, "other.ndjson", content)
    assert error.value.status == 409 and error.value.detail == "The device is still downloading a timetable"
    for _ in range(100):
        status = cloud.timetable(RELAY)
        if status.status == "ACTIVE":
            break
        time.sleep(0.02)
    assert status.active_filename == "week.ndjson" and status.download_url
    assert status.last_upload == {"otaId": upload.ota_id, "status": "succeeded"}
    stored = cloud.upload_timetable(RELAY, "lan.ndjson", content.encode(), deliver=False)
    assert stored.status == "STORED" and stored.ota_id is None


def test_timetable_refused(cloud: IonCloud) -> None:
    with pytest.raises(InvalidRequestError) as error:
        cloud.upload_timetable(RELAY, "week.ndjson", '{"UTC":[2026,11,30,8,0,0,0]}\n')
    assert error.value.status == 400
    assert error.value.detail == "Line 1: needs exactly one of 'groupOn', 'groupOff' or 'groupAuto'"
    with pytest.raises(InvalidRequestError, match="File must be .ndjson"):
        cloud.upload_timetable(RELAY, "week.txt", "")


# -- errors -------------------------------------------------------------------------------


def test_401_without_a_usable_token(fake: Any) -> None:
    with IonCloud(StaticToken("not-a-token"), base_url=fake.base_url) as cloud:
        with pytest.raises(AuthenticationError) as error:
            cloud.relay_groups(RELAY)
    assert error.value.status == 401 and "Token verification failed" in error.value.detail
    assert len(fake.requests()) == 1  # a static token isn't sent twice


def test_403_404(cloud: IonCloud) -> None:
    with pytest.raises(PermissionDeniedError) as denied:
        cloud.state("smart-relay", OTHER_RELAY, "relays")
    assert (
        denied.value.status == 403 and denied.value.detail == "User is not authorized to access this device"
    )
    with pytest.raises(NotFoundError) as unassigned:
        cloud.state("smart-relay", UNASSIGNED_RELAY, "relays")
    assert unassigned.value.detail == "smart-relay device not found or unassigned"
    with pytest.raises(NotFoundError):
        cloud.state("hanblue", RELAY, "main")  # a relay isn't a HANblue Central
    with pytest.raises(NotFoundError, match="Shadow not found"):
        cloud.state("hanblue", CENTRAL, "relays")


def test_429_with_and_without_retry_after(fake: Any, cloud: IonCloud) -> None:
    fake.control(settings={"rate_limit": 2})
    cloud.state("smart-relay", RELAY, "main")
    cloud.state("smart-relay", RELAY, "main")
    with pytest.raises(RateLimitError) as limited:
        cloud.state("smart-relay", RELAY, "main")
    assert limited.value.status == 429 and limited.value.retry_after is None
    assert limited.value.detail == "Too Many Requests. Please try again later."
    fake.control(settings={"retry_after": 7})
    with pytest.raises(RateLimitError) as limited:
        cloud.state("smart-relay", RELAY, "main")
    assert limited.value.retry_after == 7.0


def test_422_detail_is_kept(fake: Any, cloud: IonCloud) -> None:
    problems = [{"type": "missing", "loc": ["query", "start_time"], "msg": "Field required", "input": None}]
    fake.control(settings={"fail_next": [{"status": 422, "body": {"detail": problems}}]})
    with pytest.raises(InvalidRequestError, match="query.start_time: Field required") as error:
        cloud.state("smart-relay", RELAY, "main")
    assert error.value.status == 422 and error.value.detail == problems


@pytest.mark.parametrize(
    "status, body",
    [
        (502, {"detail": "IoT error: boom"}),
        (500, "Internal Server Error"),
        (503, {"message": "Service Unavailable"}),
    ],
)
def test_5xx(fake: Any, cloud: IonCloud, status: int, body: Any) -> None:
    fake.control(settings={"fail_next": [{"status": status, "body": body}]})
    with pytest.raises(ServerError) as error:
        cloud.state("smart-relay", RELAY, "main")
    assert error.value.status == status
    if status == 502:
        assert error.value.detail == "IoT error: boom"


def test_iot_failure(fake: Any, cloud: IonCloud) -> None:
    fake.control(settings={"iot_error": True})
    with pytest.raises(ServerError) as error:
        cloud.relay_groups(RELAY)
    assert error.value.status == 502 and error.value.detail.startswith("IoT error")


def test_other_answers(fake: Any, cloud: IonCloud) -> None:
    fake.control(
        settings={
            "fail_next": [
                {"status": 307, "headers": {"Location": "/elsewhere"}},
                {"status": 200, "body": "not json"},
            ]
        }
    )
    with pytest.raises(ApiError) as redirected:
        cloud.state("smart-relay", RELAY, "main")
    assert type(redirected.value) is ApiError and redirected.value.status == 307
    with pytest.raises(ApiError, match="not valid JSON"):
        cloud.state("smart-relay", RELAY, "main")


def test_transport_errors(fake: Any) -> None:
    port = fake.port
    fake.stop()
    with IonCloud(StaticToken(TOKEN), base_url=f"http://127.0.0.1:{port}/v4") as cloud:
        with pytest.raises(CloudConnectionError) as error:
            cloud.state("smart-relay", RELAY, "main")
    assert error.value.status is None and error.value.detail is None
    assert isinstance(error.value, IonCloudError)


def test_timeout(fake: Any) -> None:
    fake.control(settings={"slow": 0.5})
    with IonCloud(StaticToken(TOKEN), base_url=fake.base_url, timeout=0.1) as cloud:
        with pytest.raises(CloudConnectionError, match="didn't answer"):
            cloud.state("smart-relay", RELAY, "main")


def test_injected_http_client_is_used_and_not_closed(fake: Any) -> None:
    seen = []
    client = httpx.Client(event_hooks={"request": [lambda request: seen.append(request.url.path)]})
    with IonCloud(StaticToken(TOKEN), base_url=fake.base_url, http_client=client) as cloud:
        cloud.state("smart-relay", RELAY, "main")
    assert seen == [f"/v4/smart-relay/{RELAY}/state/main"]
    assert not client.is_closed
    client.close()


def test_a_provider_with_a_new_token_after_a_401(fake: Any) -> None:
    tokens = iter(["expired-token", TOKEN])
    with IonCloud(lambda: next(tokens), base_url=fake.base_url) as cloud:
        assert cloud.state("smart-relay", RELAY, "main")["firmwareVersion"] == "1.4.2"
    assert [r["status"] for r in fake.requests()] == [401, 200]


def test_provider_must_return_a_string(fake: Any) -> None:
    with IonCloud(lambda: None, base_url=fake.base_url) as cloud:  # type: ignore[arg-type,return-value]
        with pytest.raises(TypeError, match="non-empty string"):
            cloud.state("smart-relay", RELAY, "main")
    with pytest.raises(TypeError, match="token provider"):
        IonCloud("a-token")  # type: ignore[arg-type]


def test_repr_hides_the_token(fake: Any) -> None:
    provider = StaticToken("secret-token-value")
    assert "secret" not in repr(provider) and repr(provider) == "StaticToken(***)"
    with IonCloud(provider, base_url=fake.base_url) as cloud:
        assert "secret" not in repr(cloud)


def test_bad_pages(fake: Any, cloud: IonCloud) -> None:
    repeated = {"status": 200, "body": {"items": [], "next_token": "same"}}
    fake.control(settings={"fail_next": [repeated, repeated]})
    with pytest.raises(ApiError, match="same next_token twice"):
        list(cloud.telemetry("smart-relay", RELAY, START, END))
    fake.control(settings={"fail_next": [{"status": 200, "body": {"rows": []}}]})
    with pytest.raises(ApiError, match="isn't a page of rows"):
        list(cloud.events("smart-relay", RELAY, START, END))
