"""Relay group commands: the exact JSON the relay takes (cloud/docs/device-data.md 2.4),
the refusals the relay would make, and waiting for its acknowledgement."""

from __future__ import annotations

from typing import Any

import pytest

from ion_cloud import (
    CommandTimeoutError,
    GroupError,
    GroupMode,
    GroupModeError,
    IonCloud,
    RelayGroups,
)

from .conftest import RELAY, api_requests


def patches(fake: Any) -> list:
    return [r["body"] for r in api_requests(fake, "PATCH")]


def set_group_state(fake: Any, group: int, mode: str, on: bool = False) -> None:
    fake.control(groups=[{"id": RELAY, "group": group, "relayMode": mode, "relayState": on}])


@pytest.mark.parametrize("on, text", [(True, "true"), (False, "false")])
def test_switch_command(fake: Any, cloud: IonCloud, on: bool, text: str) -> None:
    assert cloud.set_group(RELAY, 2, on) is None
    assert patches(fake) == ['{"group_2":{"relayMode":"manual_override","relayState":' + text + "}}"]
    request = api_requests(fake, "PATCH")[0]
    assert request["path"] == f"/v4/smart-relay/{RELAY}/state/relays"


@pytest.mark.parametrize("mode", ["schedule", "manual_override", "managed"])
def test_mode_commands(fake: Any, cloud: IonCloud, mode: str) -> None:
    cloud.set_group_mode(RELAY, 3, mode)
    assert patches(fake) == ['{"group_3":{"relayMode":"' + mode + '"}}']


def test_unlock_command_on_a_locked_group(fake: Any, cloud: IonCloud) -> None:
    set_group_state(fake, 1, "fault_overvoltage")
    groups = cloud.set_group_mode(RELAY, 1, GroupMode.UNLOCK, wait=True)
    assert patches(fake) == ['{"group_1":{"relayMode":"unlock"}}']
    assert groups is not None and groups.group(1).mode is GroupMode.UNLOCK and not groups.group(1).locked


def test_switch_waits_for_the_relay(fake: Any, cloud: IonCloud) -> None:
    set_group_state(fake, 4, "schedule", on=True)
    groups = cloud.set_group(RELAY, 4, False, wait=True)
    assert isinstance(groups, RelayGroups)
    group = groups.group(4)
    assert group.mode is GroupMode.MANUAL_OVERRIDE and group.on is False
    assert len(api_requests(fake, "GET")) >= 2  # read before the command, then until the relay reported


def test_mode_waits_for_the_relay(fake: Any, cloud: IonCloud) -> None:
    groups = cloud.set_group_mode(RELAY, 2, "managed", wait=True)
    assert groups is not None and groups.group(2).mode is GroupMode.MANAGED


def test_wait_times_out_when_the_relay_is_offline(fake: Any, cloud: IonCloud) -> None:
    fake.control(settings={"relay_online": False})
    with pytest.raises(CommandTimeoutError) as error:
        cloud.set_group(RELAY, 1, False, wait=True, timeout=0.2)
    assert error.value.relay_id == RELAY and error.value.group == 1
    assert "manual_override, on" in str(error.value)  # what the relay still reports


@pytest.mark.parametrize("mode", ["fault", "fault_maxtemperature", "local_control"])
def test_a_locked_group_takes_only_unlock(fake: Any, cloud: IonCloud, mode: str) -> None:
    set_group_state(fake, 2, mode)
    with pytest.raises(GroupModeError) as error:
        cloud.set_group(RELAY, 2, True)
    assert error.value.group == 2 and error.value.mode == mode and "unlock" in str(error.value)
    with pytest.raises(GroupModeError):
        cloud.set_group_mode(RELAY, 2, "manual_override")
    assert patches(fake) == []


def test_unlock_only_on_a_locked_group(fake: Any, cloud: IonCloud) -> None:
    with pytest.raises(GroupModeError, match="isn't locked"):
        cloud.set_group_mode(RELAY, 1, "unlock")
    assert patches(fake) == []


def test_a_timetable_group_takes_no_command(fake: Any, cloud: IonCloud) -> None:
    set_group_state(fake, 3, "timetable")
    with pytest.raises(GroupModeError, match="timetable"):
        cloud.set_group(RELAY, 3, True)
    with pytest.raises(GroupModeError, match="timetable"):
        cloud.set_group_mode(RELAY, 3, "schedule")
    assert patches(fake) == []


@pytest.mark.parametrize("mode", ["schedule", "managed_demandcontrol", "unlock", "schedule_override"])
def test_other_modes_can_be_switched(fake: Any, cloud: IonCloud, mode: str) -> None:
    """Rules 3 and 5: manual_override with a state takes any group that isn't locked or on the timetable."""
    set_group_state(fake, 1, mode)
    cloud.set_group(RELAY, 1, True, wait=True)
    assert patches(fake) == ['{"group_1":{"relayMode":"manual_override","relayState":true}}']


@pytest.mark.parametrize("mode", ["timetable", "fault", "local_control", "schedule_override", "auto", ""])
def test_reported_only_modes_are_not_commands(fake: Any, cloud: IonCloud, mode: str) -> None:
    with pytest.raises(ValueError, match="schedule, manual_override, managed, unlock"):
        cloud.set_group_mode(RELAY, 1, mode)
    assert fake.requests() == []


def test_groups_without_channels_and_bad_numbers(fake: Any, cloud: IonCloud) -> None:
    fake.control(
        shadows=[
            {
                "type": "smart-relay",
                "id": RELAY,
                "name": "relays",
                "reported": {
                    "groups": {
                        "channel_1": "group_1",
                        "channel_2": "group_1",
                        "channel_3": "group_1",
                        "channel_4": "group_1",
                    },
                    "group_1": {"relayMode": "manual_override", "relayState": True},
                },
            }
        ]
    )
    with pytest.raises(GroupError, match="no channels"):
        cloud.set_group(RELAY, 2, True)
    for number in (0, 5, True, "1"):
        with pytest.raises(GroupError, match="numbered 1 to 4"):
            cloud.set_group(RELAY, number, True)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="True or False"):
        cloud.set_group(RELAY, 1, 1)  # type: ignore[arg-type]
    assert patches(fake) == []


def test_relay_groups(cloud: IonCloud) -> None:
    groups = cloud.relay_groups(RELAY)
    assert groups.device_id == RELAY and groups.channel_groups == (1, 2, 3, 4)
    assert [g.group for g in groups.groups] == [1, 2, 3, 4]
    assert all(g.mode is GroupMode.MANUAL_OVERRIDE and g.on for g in groups.groups)
    assert groups.group(1).config["vMax"] == 25300


def test_update_state_refuses_what_the_relay_never_applies(fake: Any, cloud: IonCloud) -> None:
    with pytest.raises(ValueError, match="channel_1"):
        cloud.update_state("smart-relay", RELAY, "relays", {"channel_1": {"relayState": True}})
    with pytest.raises(ValueError, match="separate updates"):
        cloud.update_state(
            "smart-relay",
            RELAY,
            "relays",
            {"groups": {"channel_4": "group_1"}, "group_1": {"relayMode": "schedule"}},
        )
    assert fake.requests() == []
    confirmed = cloud.update_state("smart-relay", RELAY, "relays", {"groups": {"channel_4": "group_1"}})
    assert confirmed == {"groups": {"channel_4": "group_1"}}
    assert patches(fake) == ['{"groups":{"channel_4":"group_1"}}']


def test_waiting_rides_out_a_failed_read(fake: Any, cloud: IonCloud) -> None:
    limited = {"status": 429, "body": {"detail": "Too Many Requests. Please try again later."}}
    fake.control(
        settings={"fail_next": [{"pass": True}, {"pass": True}, limited, {"status": 502, "body": {}}]}
    )
    groups = cloud.set_group(RELAY, 1, False, wait=True)  # the first two reads after the command fail
    assert groups is not None and groups.group(1).on is False


def test_waiting_times_out_when_every_read_fails(fake: Any, cloud: IonCloud) -> None:
    fake.control(settings={"rate_limit": 2})  # the read and the command, then nothing
    with pytest.raises(CommandTimeoutError, match="the last read failed"):
        cloud.set_group(RELAY, 1, False, wait=True, timeout=0.2)
