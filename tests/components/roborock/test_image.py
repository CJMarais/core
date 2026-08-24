"""Test Roborock Image platform."""

import copy
from datetime import timedelta
from http import HTTPStatus
import json
import logging
from types import SimpleNamespace
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from roborock import MultiMapsList, RoborockException
from roborock.data import CombinedMapInfo, RoborockStateCode, WorkStatusMapping
from roborock.devices.traits.v1.map_content import MapContent

from homeassistant.components.roborock.const import V1_LOCAL_NOT_CLEANING_INTERVAL
from homeassistant.components.roborock.image import _q7_map_card_attributes
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import FakeDevice, make_home_trait
from .mock_data import (
    HOME_DATA,
    MAP_DATA,
    MULTI_MAP_LIST,
    MULTI_MAP_LIST_NO_MAP_NAMES,
    ROOM_MAPPING,
    STATUS,
)

from tests.common import MockConfigEntry, async_fire_time_changed
from tests.typing import ClientSessionGenerator

_LOGGER = logging.getLogger(__name__)

Q7_MAP_ENTITY_ID = "image.roborock_q7_map"
Q7_MAP_IMAGE = b"\x89PNG\r\n\x1a\nq7-map"
Q7_MAP_IMAGE_UPDATED = b"\x89PNG\r\n\x1a\nq7-map-updated"


@pytest.fixture
def platforms() -> list[Platform]:
    """Fixture to set platforms used in the test."""
    return [Platform.IMAGE]


async def test_floorplan_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_devices: list[FakeDevice],
) -> None:
    """Test floor plan map image is correctly set up."""
    assert len(hass.states.async_all("image")) == 6

    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None
    # Load the image on demand
    client = await hass_client()
    resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    assert resp.status == HTTPStatus.OK
    body = await resp.read()
    assert body is not None
    assert body == b"\x89PNG-001"

    # Call a second time - this time forcing it to update - and save new image
    now = dt_util.utcnow() + timedelta(minutes=61)

    # Update maps for all v1 devices
    for fake_vacuum in fake_devices:
        if fake_vacuum.v1_properties is None:
            continue
        assert fake_vacuum.v1_properties
        fake_vacuum.v1_properties.status.in_cleaning = 1
        assert fake_vacuum.v1_properties.map_content
        fake_vacuum.v1_properties.map_content.image_content = b"\x89PNG-002"

    with (
        patch(
            "homeassistant.components.roborock.coordinator.dt_util.utcnow",
            return_value=now,
        ),
    ):
        # This should call parse_map twice as the both devices are in cleaning.
        async_fire_time_changed(hass, now)
        # Refresh device in the background
        await hass.async_block_till_done()

        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
        assert resp.status == HTTPStatus.OK
        resp = await client.get("/api/image_proxy/image.roborock_s7_2_upstairs")
        assert resp.status == HTTPStatus.OK
        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_downstairs")
    assert resp.status == HTTPStatus.OK
    body = await resp.read()
    assert body is not None


async def test_fail_updating_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_vacuum: FakeDevice,
) -> None:
    """Test that we handle failing getting the image after it has already been setup."""
    client = await hass_client()

    previous_state = hass.states.get("image.roborock_s7_maxv_upstairs").state

    # Refreshing the map should fail, but we should still be able
    # to get the existing image.
    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.home.refresh.side_effect = RoborockException
    fake_vacuum.v1_properties.status.in_cleaning = 1

    now = dt_util.utcnow() + timedelta(seconds=91)
    with (
        patch(
            "homeassistant.components.roborock.coordinator.dt_util.utcnow",
            return_value=now,
        ),
    ):
        async_fire_time_changed(hass, now)
        # Refresh device in the background
        await hass.async_block_till_done()

        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    # The map should load fine from the coordinator, but it should not update the
    # last_updated timestamp.
    assert resp.ok
    assert previous_state == hass.states.get("image.roborock_s7_maxv_upstairs").state


async def test_map_status_change(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_vacuum: FakeDevice,
) -> None:
    """Test floor plan map image is correctly updated on status change."""
    assert len(hass.states.async_all("image")) == 6

    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None
    client = await hass_client()
    resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")
    assert resp.status == HTTPStatus.OK
    old_body = await resp.read()
    assert old_body == b"\x89PNG-001"

    _LOGGER.debug("First image fetch complete")

    # Call a second time. This interval does not directly trigger a map update, but does
    # trigger a status update which detects the state has changed and uddates the map
    now = dt_util.utcnow() + V1_LOCAL_NOT_CLEANING_INTERVAL

    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.status.state = RoborockStateCode.returning_home
    fake_vacuum.v1_properties.home.home_map_content = {
        0: MapContent(
            image_content=b"\x89PNG-003",
            map_data=copy.deepcopy(MAP_DATA),
        )
    }

    with patch(
        "homeassistant.components.roborock.coordinator.dt_util.utcnow",
        return_value=now,
    ):
        async_fire_time_changed(hass, now)
        # Refresh device in the background
        await hass.async_block_till_done()

        resp = await client.get("/api/image_proxy/image.roborock_s7_maxv_upstairs")

        assert resp.status == HTTPStatus.OK
        body = await resp.read()
        assert body is not None
        assert body != old_body


@pytest.mark.parametrize(
    ("multi_maps_list", "expected_entity_ids"),
    [
        (
            MULTI_MAP_LIST,
            {
                "image.roborock_s7_2_downstairs",
                "image.roborock_s7_2_upstairs",
                "image.roborock_s7_maxv_downstairs",
                "image.roborock_s7_maxv_upstairs",
                "image.roborock_q7_map",
                "image.roborock_q10_s5_map",
            },
        ),
        (
            MULTI_MAP_LIST_NO_MAP_NAMES,
            {
                "image.roborock_s7_2_downstairs",
                "image.roborock_s7_2_upstairs",
                # Expect default names based on map flags
                "image.roborock_s7_maxv_map_0",
                "image.roborock_s7_maxv_map_1",
                "image.roborock_q7_map",
                "image.roborock_q10_s5_map",
            },
        ),
    ],
)
async def test_image_entity_naming(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
    multi_maps_list: MultiMapsList,
    expected_entity_ids: set[str],
) -> None:
    """Test entity naming when no map name is set."""
    # Override one of the vacuums multi map list response based on the
    # test parameterization
    assert fake_vacuum.v1_properties
    fake_vacuum.v1_properties.home = make_home_trait(
        map_info=multi_maps_list.map_info or [],
        current_map=STATUS.current_map,
        room_mapping=ROOM_MAPPING,
        rooms=HOME_DATA.rooms,
    )

    # Setup the config entry
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    # Verify the image entities are created with the expected names
    assert {
        state.entity_id for state in hass.states.async_all("image")
    } == expected_entity_ids


async def test_q10_map_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q10_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the push-driven Q10 map image."""
    entity_id = "image.roborock_q10_s5_map"
    assert hass.states.get(entity_id) is not None

    # The map pushed before startup is served
    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q10"

    assert fake_q10_vacuum.b01_q10_properties is not None
    map_trait = fake_q10_vacuum.b01_q10_properties.map

    def push_update() -> None:
        for call in map_trait.add_update_listener.call_args_list:
            call.args[0]()

    # A push that does not change the map content must not update the entity
    state = hass.states.get(entity_id)
    assert state is not None
    last_updated = state.state
    freezer.tick(timedelta(seconds=30))
    push_update()
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == last_updated

    # The device pushes an updated map
    freezer.tick(timedelta(seconds=30))
    map_trait.image_content = b"\x89PNG-q10-new"
    push_update()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != last_updated
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == b"\x89PNG-q10-new"


async def test_q7_map_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """Test the initial Q7 map image refresh."""
    state = hass.states.get(Q7_MAP_ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    assert fake_q7_vacuum.b01_q7_properties is not None
    api = fake_q7_vacuum.b01_q7_properties
    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "image/png"
    assert await resp.read() == Q7_MAP_IMAGE
    assert api.map.refresh.await_count == 0
    assert api.map_content.refresh.await_count == 1
    assert (
        state.attributes["calibration_points"]
        == (api.map_content.map_data.additional_parameters["calibration_points"])
    )
    assert (
        state.attributes["rooms"]
        == (api.map_content.map_data.additional_parameters["rooms"])
    )
    assert "private_debug_data" not in state.attributes


async def test_q7_map_image_updates_map_card_attributes(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test map-card metadata updates even when PNG bytes are unchanged."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    map_content = fake_q7_vacuum.b01_q7_properties.map_content
    state = hass.states.get(Q7_MAP_ENTITY_ID)
    assert state is not None
    previous_state = state.state
    map_content.map_data.additional_parameters["rooms"][42]["name"] = "Dining"
    freezer.tick(timedelta(minutes=1))

    coordinator = setup_entry.runtime_data.b01_q7[0]
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    state = hass.states.get(Q7_MAP_ENTITY_ID)
    assert state is not None
    assert state.state == previous_state
    assert state.attributes["rooms"][42]["name"] == "Dining"


def test_q7_map_card_attributes_bounds_room_outlines() -> None:
    """Test oversized room outlines are bounded before entering HA state."""
    rooms = {
        room_id: {
            "name": f"Room {room_id}",
            "outline": [[index * 50, room_id * 50] for index in range(200)],
        }
        for room_id in range(1, 13)
    }
    map_data = SimpleNamespace(
        additional_parameters={"calibration_points": [{}, {}, {}], "rooms": rooms}
    )

    attributes = _q7_map_card_attributes(map_data)

    assert all(len(room["outline"]) == 20 for room in attributes["rooms"].values())
    assert len(json.dumps(attributes, separators=(",", ":"))) < 16384
    assert all(len(room["outline"]) == 200 for room in rooms.values())


async def test_q7_map_image_refresh_is_throttled(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """Test repeated Q7 map requests inside the interval do no I/O."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    map_content = fake_q7_vacuum.b01_q7_properties.map_content
    client = await hass_client()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == Q7_MAP_IMAGE
    map_content.refresh.assert_awaited_once_with()


async def test_q7_map_image_updates_after_interval(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a changed Q7 map replaces the cache after the interval."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    map_content = fake_q7_vacuum.b01_q7_properties.map_content
    state = hass.states.get(Q7_MAP_ENTITY_ID)
    assert state is not None
    previous_state = state.state
    map_content.image_content = Q7_MAP_IMAGE_UPDATED
    freezer.tick(timedelta(minutes=1))
    client = await hass_client()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() in (Q7_MAP_IMAGE, Q7_MAP_IMAGE_UPDATED)
    await hass.async_block_till_done()
    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == Q7_MAP_IMAGE_UPDATED
    assert hass.states.get(Q7_MAP_ENTITY_ID).state != previous_state


async def test_q7_map_image_updates_from_coordinator(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a coordinator update refreshes a changed Q7 map after the interval."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.roborock.image")
    assert fake_q7_vacuum.b01_q7_properties is not None
    map_content = fake_q7_vacuum.b01_q7_properties.map_content
    state = hass.states.get(Q7_MAP_ENTITY_ID)
    assert state is not None
    previous_state = state.state
    map_content.image_content = Q7_MAP_IMAGE_UPDATED
    map_content.map_data.path = SimpleNamespace(length=7)
    map_content.map_data.vacuum_position = SimpleNamespace(x=1, y=2)
    freezer.tick(timedelta(minutes=1))

    coordinator = setup_entry.runtime_data.b01_q7[0]
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    assert map_content.refresh.await_count == 2
    assert hass.states.get(Q7_MAP_ENTITY_ID).state != previous_state
    assert "Q7 map update result:" in caplog.text
    assert "image_changed=True" in caplog.text
    assert "has_robot_position=True" in caplog.text
    assert "has_path=True" in caplog.text
    assert "path_length=7" in caplog.text


async def test_q7_map_image_applies_live_trait_push_immediately(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """A decoded library push updates the image without waiting for polling."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    map_content = fake_q7_vacuum.b01_q7_properties.map_content
    client = await hass_client()
    callback = map_content.add_update_listener.call_args.args[0]

    live_image = b"\x89PNG\r\n\x1a\nq7-live-push"
    map_content.image_content = live_image
    map_content.map_data.path = SimpleNamespace(point_length=12)
    map_content.map_data.vacuum_position = SimpleNamespace(x=1, y=2)
    callback()
    await hass.async_block_till_done()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == live_image


async def test_q7_delayed_cleaning_status_does_not_disarm_live_progress(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """A live push preceding the status transition survives the next baseline."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    api = fake_q7_vacuum.b01_q7_properties
    map_content = api.map_content
    coordinator = setup_entry.runtime_data.b01_q7[0]
    client = await hass_client()
    callback = map_content.add_update_listener.call_args.args[0]

    live_image = b"\x89PNG\r\n\x1a\nq7-live-before-status"
    map_content.image_content = live_image
    map_content.map_data.path = SimpleNamespace(point_length=12)
    map_content.map_data.vacuum_position = SimpleNamespace(x=1, y=2)
    callback()

    api._props_data.status = WorkStatusMapping.SWEEP_MOPING
    coordinator.async_set_updated_data(api._props_data)
    await hass.async_block_till_done()

    map_content.image_content = b"\x89PNG\r\n\x1a\nq7-static-after-status"
    map_content.map_data.path = None
    map_content.map_data.vacuum_position = None
    callback()
    await hass.async_block_till_done()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == live_image
    map_content.reset_live_progress_session.assert_not_called()


@pytest.mark.parametrize(
    ("status", "expected_image"),
    [
        pytest.param(
            WorkStatusMapping.SWEEP_MOPING,
            Q7_MAP_IMAGE_UPDATED,
            id="preserve-live-progress-while-cleaning",
        ),
        pytest.param(
            WorkStatusMapping.CHARGING,
            b"\x89PNG\r\n\x1a\nq7-baseline",
            id="accept-baseline-after-cleaning",
        ),
    ],
)
async def test_q7_map_image_handles_baseline_frame_by_cleaning_status(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
    status: WorkStatusMapping,
    expected_image: bytes,
) -> None:
    """Test baseline frame handling follows the current cleaning status."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    api = fake_q7_vacuum.b01_q7_properties
    map_content = api.map_content
    coordinator = setup_entry.runtime_data.b01_q7[0]
    client = await hass_client()

    map_content.image_content = Q7_MAP_IMAGE_UPDATED
    map_content.map_data.path = SimpleNamespace(length=2)
    map_content.map_data.vacuum_position = SimpleNamespace(x=1, y=2)
    freezer.tick(timedelta(minutes=1))
    coordinator.async_set_updated_data(coordinator.data)
    await hass.async_block_till_done()

    baseline_image = b"\x89PNG\r\n\x1a\nq7-baseline"
    map_content.image_content = baseline_image
    map_content.map_data.path = None
    map_content.map_data.vacuum_position = None
    api._props_data.status = status
    freezer.tick(timedelta(minutes=1))
    coordinator.async_set_updated_data(api._props_data)
    await hass.async_block_till_done()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == expected_image


async def test_q7_map_image_starts_new_cleaning_session_without_stale_progress(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """Test a new cleaning session replaces progress retained from the last run."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    api = fake_q7_vacuum.b01_q7_properties
    map_content = api.map_content
    coordinator = setup_entry.runtime_data.b01_q7[0]
    client = await hass_client()

    previous_progress = b"\x89PNG\r\n\x1a\nq7-previous-progress"
    map_content.image_content = previous_progress
    map_content.map_data.path = SimpleNamespace(length=2)
    map_content.map_data.vacuum_position = SimpleNamespace(x=1, y=2)
    api._props_data.status = WorkStatusMapping.SWEEP_MOPING
    coordinator.async_set_updated_data(api._props_data)
    await hass.async_block_till_done()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == previous_progress

    api._props_data.status = WorkStatusMapping.CHARGING
    coordinator.async_set_updated_data(api._props_data)
    await hass.async_block_till_done()

    new_session_baseline = b"\x89PNG\r\n\x1a\nq7-new-session-baseline"
    map_content.image_content = new_session_baseline
    map_content.map_data.path = None
    map_content.map_data.vacuum_position = None
    api._props_data.status = WorkStatusMapping.SWEEP_MOPING
    coordinator.async_set_updated_data(api._props_data)
    await hass.async_block_till_done()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == new_session_baseline
    map_content.reset_live_progress_session.assert_called_once_with()


@pytest.mark.parametrize("invalid_image", [None, b"", b"not a png"])
async def test_q7_map_image_rejects_invalid_content(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
    invalid_image: bytes | None,
) -> None:
    """Test invalid Q7 map content does not replace the last-good image."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    fake_q7_vacuum.b01_q7_properties.map_content.image_content = invalid_image
    freezer.tick(timedelta(minutes=1))
    client = await hass_client()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == Q7_MAP_IMAGE
    await hass.async_block_till_done()
    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == Q7_MAP_IMAGE


async def test_q7_map_image_error_preserves_last_good_image(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a Q7 map error preserves the last-good image and availability."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    fake_q7_vacuum.b01_q7_properties.map_content.refresh.side_effect = (
        RoborockException("map timeout")
    )
    freezer.tick(timedelta(minutes=1))
    client = await hass_client()

    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == Q7_MAP_IMAGE
    await hass.async_block_till_done()
    assert hass.states.get(Q7_MAP_ENTITY_ID).state != STATE_UNAVAILABLE
    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert await resp.read() == Q7_MAP_IMAGE


async def test_q7_map_image_refreshes_missing_map_id(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_roborock_entry: MockConfigEntry,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """Test map metadata is fetched only when no current map ID is known."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    api = fake_q7_vacuum.b01_q7_properties
    api.map.current_map_id = None
    api.map.refresh.side_effect = lambda: setattr(api.map, "current_map_id", 1)

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    api.map.refresh.assert_awaited_once_with()
    api.map_content.refresh.assert_awaited_once_with()
    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{Q7_MAP_ENTITY_ID}")
    assert resp.status == HTTPStatus.OK


async def test_q7_map_image_failure_before_first_image(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """Test a first map failure leaves the entity cleanly unavailable."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    fake_q7_vacuum.b01_q7_properties.map_content.refresh.side_effect = (
        RoborockException("map timeout")
    )

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(Q7_MAP_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_q7_map_image_created_before_required_traits_are_available(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """Test the Q7 image entity is registered before map traits are available."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    fake_q7_vacuum.b01_q7_properties.map = None
    fake_q7_vacuum.b01_q7_properties.map_content = None

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(Q7_MAP_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_map_load_delayed(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_vacuum: FakeDevice,
) -> None:
    """Test map entities are not created if no maps initially exist, but are added dynamically later."""
    assert fake_vacuum.v1_properties
    home_trait = fake_vacuum.v1_properties.home

    def notify_listeners() -> None:
        for call in home_trait.add_update_listener.call_args_list:
            call.args[0]()

    # Start with no maps
    home_trait.home_map_info = None
    home_trait.home_map_content = None

    # Setup the config entry
    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    # Assert no map entities for fake_vacuum are created initially
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is None

    # Add first map (Main Floor, flag 0)
    home_trait.home_map_info = {
        0: CombinedMapInfo(name="Main Floor", map_flag=0, rooms=[])
    }
    home_trait.home_map_content = {
        0: MapContent(image_content=b"\x89PNG-001", map_data=None)
    }

    # Notify update listener
    notify_listeners()
    await hass.async_block_till_done()

    # Assert first map entity is created, second is still None
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is not None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is None

    # Add second map (Upstairs, flag 1)
    home_trait.home_map_info = {
        **home_trait.home_map_info,
        1: CombinedMapInfo(name="Upstairs", map_flag=1, rooms=[]),
    }
    home_trait.home_map_content = {
        **home_trait.home_map_content,
        1: MapContent(image_content=b"\x89PNG-002", map_data=None),
    }

    # Notify update listener
    notify_listeners()
    await hass.async_block_till_done()

    # Assert both map entities exist
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is not None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None

    # No-op update (no changes)
    notify_listeners()
    await hass.async_block_till_done()

    # Assert both map entities still exist
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is not None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None

    # Remove first map (Main Floor, flag 0)
    home_trait.home_map_info = {
        1: CombinedMapInfo(name="Upstairs", map_flag=1, rooms=[])
    }
    home_trait.home_map_content = {
        1: MapContent(image_content=b"\x89PNG-002", map_data=None)
    }

    # Notify update listener
    notify_listeners()
    await hass.async_block_till_done()

    # Assert first map entity is removed, second still exists
    assert hass.states.get("image.roborock_s7_maxv_main_floor") is None
    assert hass.states.get("image.roborock_s7_maxv_upstairs") is not None
