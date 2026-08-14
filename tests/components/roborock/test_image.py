"""Test Roborock Image platform."""

import copy
from datetime import timedelta
from http import HTTPStatus
import logging
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from roborock import MultiMapsList, RoborockException
from roborock.data import CombinedMapInfo, RoborockStateCode
from roborock.devices.traits.v1.map_content import MapContent

from homeassistant.components.roborock.const import V1_LOCAL_NOT_CLEANING_INTERVAL
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import FakeDevice, create_test_png, make_home_trait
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


async def test_q7_map_image_refresh_and_last_good_cache(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    fake_q7_vacuum: FakeDevice,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test Q7 map refresh, validation, throttling, and last-good caching."""
    entity_id = "image.roborock_q7_map"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE

    assert fake_q7_vacuum.b01_q7_properties is not None
    api = fake_q7_vacuum.b01_q7_properties
    first_image = api.map_content.image_content
    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "image/png"
    assert await resp.read() == first_image
    assert api.map.refresh.await_count == 0
    assert api.map_content.refresh.await_count == 1

    # The cached map is unchanged and another request inside the interval does no I/O.
    previous_state = state.state
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() == first_image
    assert api.map_content.refresh.await_count == 1
    assert hass.states.get(entity_id).state == previous_state

    # A changed valid PNG replaces the cache after the conservative interval.
    second_image = create_test_png((255, 0, 0))
    api.map_content.image_content = second_image
    freezer.tick(timedelta(minutes=1))
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert resp.status == HTTPStatus.OK
    assert await resp.read() in (first_image, second_image)
    await hass.async_block_till_done()
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert await resp.read() == second_image
    assert hass.states.get(entity_id).state != previous_state

    # Empty, non-PNG, and None content never replace the last-good image.
    for invalid_image in (b"", b"not a png", None):
        previous_state = hass.states.get(entity_id).state
        api.map_content.image_content = invalid_image
        freezer.tick(timedelta(minutes=1))
        resp = await client.get(f"/api/image_proxy/{entity_id}")
        assert await resp.read() == second_image
        await hass.async_block_till_done()
        resp = await client.get(f"/api/image_proxy/{entity_id}")
        assert await resp.read() == second_image
        assert hass.states.get(entity_id).state == previous_state

    # A later expected map error also preserves the last-good image and availability.
    api.map_content.refresh.side_effect = RoborockException("map timeout")
    freezer.tick(timedelta(minutes=1))
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert await resp.read() == second_image
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE
    resp = await client.get(f"/api/image_proxy/{entity_id}")
    assert await resp.read() == second_image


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
    resp = await client.get("/api/image_proxy/image.roborock_q7_map")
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

    state = hass.states.get("image.roborock_q7_map")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_q7_map_image_not_created_without_required_traits(
    hass: HomeAssistant,
    mock_roborock_entry: MockConfigEntry,
    fake_q7_vacuum: FakeDevice,
) -> None:
    """Test no Q7 image entity is created without map-content capability."""
    assert fake_q7_vacuum.b01_q7_properties is not None
    fake_q7_vacuum.b01_q7_properties.map_content = None

    await hass.config_entries.async_setup(mock_roborock_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("image.roborock_q7_map") is None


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
