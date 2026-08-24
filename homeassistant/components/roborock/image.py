"""Support for Roborock image."""

import asyncio
from collections.abc import Mapping, MutableMapping
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import logging
from typing import Any, override

from roborock import RoborockException
from roborock.data import WorkStatusMapping
from roborock.devices.traits.v1.home import HomeTrait
from roborock.devices.traits.v1.map_content import MapContent

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import (
    RoborockB01Q7UpdateCoordinator,
    RoborockB01Q10UpdateCoordinator,
    RoborockConfigEntry,
    RoborockCoordinatorType,
    RoborockDataUpdateCoordinator,
)
from .entity import (
    RoborockCoordinatedEntityB01Q7,
    RoborockCoordinatedEntityB01Q10,
    RoborockCoordinatedEntityV1,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

Q7_MAP_REFRESH_INTERVAL = timedelta(minutes=1)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
Q7_MAP_CARD_ATTRIBUTES = ("calibration_points", "rooms")
Q7_MAP_CARD_MAX_OUTLINE_POINTS = 20
Q7_CLEANING_STATUSES = frozenset(
    (
        WorkStatusMapping.SWEEP_MOPING,
        WorkStatusMapping.SWEEP_MOPING_2,
        WorkStatusMapping.MOPING,
    )
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: RoborockConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Roborock image platform."""
    coordinators = config_entry.runtime_data

    @callback
    def async_add_coordinator_entities(
        coordinator: RoborockCoordinatorType,
    ) -> None:
        """Add entities for a specific coordinator."""
        if isinstance(coordinator, RoborockDataUpdateCoordinator):
            map_entities: dict[int, RoborockMap] = {}

            @callback
            def async_update_map_entities() -> None:
                """Add new map entities and remove deleted ones."""
                if (map_infos := coordinator.properties_api.home.home_map_info) is None:
                    return
                current_flags = set(map_infos.keys())
                existing_flags = set(map_entities.keys())

                # Add new maps
                new_entities = []
                for map_flag in current_flags - existing_flags:
                    map_info = map_infos[map_flag]
                    entity = RoborockMap(
                        config_entry,
                        coordinator,
                        coordinator.properties_api.home,
                        map_info.map_flag,
                        map_info.name,
                    )
                    map_entities[map_flag] = entity
                    new_entities.append(entity)
                if new_entities:
                    async_add_entities(new_entities)

                # Remove deleted maps
                entity_registry = er.async_get(coordinator.hass)
                for map_flag in existing_flags - current_flags:
                    entity = map_entities.pop(map_flag)
                    coordinator.hass.async_create_task(entity.async_remove())
                    if entity.entity_id and entity_registry.async_get(entity.entity_id):
                        entity_registry.async_remove(entity.entity_id)

            async_update_map_entities()

            config_entry.async_on_unload(
                coordinator.properties_api.home.add_update_listener(
                    async_update_map_entities
                )
            )
        elif isinstance(coordinator, RoborockB01Q7UpdateCoordinator):
            async_add_entities([RoborockMapQ7(coordinator)])
        elif isinstance(coordinator, RoborockB01Q10UpdateCoordinator):
            async_add_entities([RoborockMapQ10(coordinator)])

    for coordinator in coordinators.values():
        async_add_coordinator_entities(coordinator)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"roborock_coordinator_added_{config_entry.entry_id}",
            async_add_coordinator_entities,
        )
    )


class RoborockMap(RoborockCoordinatedEntityV1, ImageEntity):
    """A class to let you visualize the map."""

    _attr_has_entity_name = True
    image_last_updated: datetime
    _attr_name: str

    def __init__(
        self,
        config_entry: ConfigEntry,
        coordinator: RoborockDataUpdateCoordinator,
        home_trait: HomeTrait,
        map_flag: int,
        map_name: str,
    ) -> None:
        """Initialize a Roborock map."""
        map_name = map_name or f"Map {map_flag}"
        # Note: Map names are not a valid unique id since they can be changed
        # in the roborock app. This should be migrated to use map flag for
        # the unique id.
        unique_id = f"{coordinator.duid_slug}_map_{map_name}"
        RoborockCoordinatedEntityV1.__init__(self, unique_id, coordinator)
        ImageEntity.__init__(self, coordinator.hass)
        self.config_entry = config_entry
        self._attr_name = map_name
        self._home_trait = home_trait
        self.map_flag = map_flag
        self.cached_map: bytes | None = None
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_image_last_updated = None

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass load any previously cached maps from disk."""
        await super().async_added_to_hass()
        self._attr_image_last_updated = self.coordinator.last_home_update
        self.async_write_ha_state()

    @property
    def _map_content(self) -> MapContent | None:
        if self._home_trait.home_map_content and (
            map_content := self._home_trait.home_map_content.get(self.map_flag)
        ):
            return map_content
        return None

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator.

        If the coordinator has updated the map, we can update the image.
        """
        if self.coordinator.data is None or (map_content := self._map_content) is None:
            return
        if self.cached_map != map_content.image_content:
            self.cached_map = map_content.image_content
            self._attr_image_last_updated = self.coordinator.last_home_update
        super()._handle_coordinator_update()

    @override
    async def async_image(self) -> bytes | None:
        """Get the cached image."""
        if (map_content := self._map_content) is None:
            raise HomeAssistantError("Map flag not found in coordinator maps")
        return map_content.image_content


class RoborockMapQ7(RoborockCoordinatedEntityB01Q7, ImageEntity):
    """Representation of the current map rendered by a Q7 device."""

    _attr_content_type = "image/png"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "map"

    def __init__(self, coordinator: RoborockB01Q7UpdateCoordinator) -> None:
        """Initialize a Roborock Q7 map."""
        RoborockCoordinatedEntityB01Q7.__init__(
            self, f"map_{coordinator.duid_slug}", coordinator
        )
        ImageEntity.__init__(self, coordinator.hass)
        self._cached_map: bytes | None = None
        self._cached_map_attributes: dict[str, Any] = {}
        self._cached_map_has_live_progress = False
        self._last_refresh_attempt: datetime | None = None
        self._was_cleaning = (
            coordinator.data is not None
            and coordinator.data.status in Q7_CLEANING_STATUSES
        )
        self._refresh_lock = asyncio.Lock()

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return metadata used by compatible vacuum map cards."""
        return self._cached_map_attributes

    @property
    @override
    def available(self) -> bool:
        """Return whether a valid map has been cached."""
        return super().available and self._cached_map is not None

    @override
    async def async_added_to_hass(self) -> None:
        """Fetch the first map without failing platform setup on map errors."""
        await super().async_added_to_hass()
        map_content_trait = getattr(self.coordinator.api, "map_content", None)
        if map_content_trait is not None:
            self.async_on_remove(
                map_content_trait.add_update_listener(self._handle_map_content_update)
            )
        await self._async_refresh_map()

    @callback
    def _handle_map_content_update(self) -> None:
        """Apply a decoded Q7 live-map push immediately."""
        map_content_trait = getattr(self.coordinator.api, "map_content", None)
        if map_content_trait is not None and self._update_cached_map_from_trait(
            map_content_trait
        ):
            self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Refresh the map at most once per interval on coordinator updates."""
        super()._handle_coordinator_update()
        is_cleaning = (
            self.coordinator.data is not None
            and self.coordinator.data.status in Q7_CLEANING_STATUSES
        )
        if is_cleaning and not self._was_cleaning:
            # A live push can arrive before the coordinator observes the status
            # transition. Do not clear progress protection here or the next static
            # poll could briefly replace that already-current live frame.
            self._last_refresh_attempt = None
        elif not is_cleaning and self._was_cleaning:
            # Release progress protection as the prior session ends. A later static
            # baseline may now replace its path, and the next session's first live
            # push will re-arm protection without a start-transition race.
            self._cached_map_has_live_progress = False
            map_content_trait = getattr(self.coordinator.api, "map_content", None)
            reset_live_progress = getattr(
                map_content_trait, "reset_live_progress_session", None
            )
            if callable(reset_live_progress):
                reset_live_progress()
        self._was_cleaning = is_cleaning
        if self._refresh_due() and not self._refresh_lock.locked():
            self.hass.async_create_task(
                self._async_refresh_map(), name=f"Refresh {self.entity_id} map"
            )

    def _refresh_due(self) -> bool:
        """Return whether another map request may be attempted."""
        return self._last_refresh_attempt is None or (
            dt_util.utcnow() - self._last_refresh_attempt >= Q7_MAP_REFRESH_INTERVAL
        )

    async def _async_refresh_map(self) -> None:
        """Refresh and cache a valid map while preserving the last-good image."""
        if not self._refresh_due():
            return
        async with self._refresh_lock:
            if not self._refresh_due():
                return
            self._last_refresh_attempt = dt_util.utcnow()
            map_trait = getattr(self.coordinator.api, "map", None)
            map_content_trait = getattr(self.coordinator.api, "map_content", None)
            if map_trait is None or map_content_trait is None:
                _LOGGER.debug("Q7 map traits are not available yet")
                return
            try:
                if map_trait.current_map_id is None:
                    await map_trait.refresh()
                await map_content_trait.refresh()
            except RoborockException as err:
                _LOGGER.debug("Failed to refresh Q7 map: %s", err)
                return

            if self._update_cached_map_from_trait(map_content_trait):
                self.async_write_ha_state()

    def _update_cached_map_from_trait(self, map_content_trait: Any) -> bool:
        """Apply the current Q7 map trait state if it advances the image."""
        image_content = map_content_trait.image_content
        if not isinstance(image_content, bytes) or not image_content.startswith(
            PNG_MAGIC
        ):
            _LOGGER.warning("Ignoring invalid PNG returned for Q7 map")
            return False
        map_data = map_content_trait.map_data
        map_has_live_progress = _q7_map_has_live_progress(map_data)
        path = None if map_data is None else map_data.path
        image_changed = image_content != self._cached_map
        _LOGGER.debug(
            "Q7 map update result: status=%s image_hash=%s image_changed=%s "
            "has_robot_position=%s has_path=%s path_length=%s",
            None if self.coordinator.data is None else self.coordinator.data.status,
            sha256(image_content).hexdigest()[:12],
            image_changed,
            map_data is not None and map_data.vacuum_position is not None,
            path is not None,
            None
            if path is None
            else getattr(path, "point_length", getattr(path, "length", None)),
        )
        if (
            self._cached_map_has_live_progress
            and not map_has_live_progress
            and self.coordinator.data is not None
            and self.coordinator.data.status in Q7_CLEANING_STATUSES
        ):
            _LOGGER.debug("Ignoring Q7 map without live progress while cleaning")
            return False
        map_attributes = _q7_map_card_attributes(map_data)
        attributes_changed = map_attributes != self._cached_map_attributes
        if not image_changed and not attributes_changed:
            return False
        self._cached_map = image_content
        self._cached_map_attributes = map_attributes
        self._cached_map_has_live_progress = map_has_live_progress
        if image_changed:
            self._attr_image_last_updated = dt_util.utcnow()
        return True

    @override
    async def async_image(self) -> bytes | None:
        """Return the last-good image and refresh conservatively on demand."""
        if self._cached_map is None:
            await self._async_refresh_map()
        elif self._refresh_due() and not self._refresh_lock.locked():
            self.hass.async_create_task(
                self._async_refresh_map(), name=f"Refresh {self.entity_id} map"
            )
        return self._cached_map


def _q7_map_has_live_progress(map_data: Any) -> bool:
    """Return whether a Q7 map contains both a cleaning path and robot position."""
    return (
        map_data is not None
        and getattr(map_data, "path", None) is not None
        and getattr(map_data, "vacuum_position", None) is not None
    )


def _q7_map_card_attributes(map_data: Any) -> dict[str, Any]:
    """Extract only supported map-card attributes from parsed map data."""
    additional_parameters = getattr(map_data, "additional_parameters", None)
    if not isinstance(additional_parameters, Mapping):
        return {}
    attributes = {
        key: deepcopy(additional_parameters[key])
        for key in Q7_MAP_CARD_ATTRIBUTES
        if key in additional_parameters
    }
    rooms = attributes.get("rooms")
    if isinstance(rooms, Mapping):
        for room in rooms.values():
            if not isinstance(room, MutableMapping):
                continue
            outline = room.get("outline")
            if (
                isinstance(outline, list)
                and len(outline) > Q7_MAP_CARD_MAX_OUTLINE_POINTS
            ):
                room["outline"] = [
                    outline[
                        index
                        * (len(outline) - 1)
                        // (Q7_MAP_CARD_MAX_OUTLINE_POINTS - 1)
                    ]
                    for index in range(Q7_MAP_CARD_MAX_OUTLINE_POINTS)
                ]
    return attributes


class RoborockMapQ10(RoborockCoordinatedEntityB01Q10, ImageEntity):
    """A class to let you visualize the current map of a Q10 device.

    The Q10 pushes its current map over MQTT rather than serving it on
    request, and the multi-map list is not reachable on this channel, so the
    device exposes a single push-driven map entity.
    """

    _attr_content_type = "image/png"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "map"

    def __init__(self, coordinator: RoborockB01Q10UpdateCoordinator) -> None:
        """Initialize a Roborock Q10 map."""
        RoborockCoordinatedEntityB01Q10.__init__(
            self, f"map_{coordinator.duid_slug}", coordinator
        )
        ImageEntity.__init__(self, coordinator.hass)
        self._map_trait = coordinator.api.map
        self._cached_map: bytes | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Register a trait listener for push-based map updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._map_trait.add_update_listener(self._handle_map_update)
        )
        # Pick up a map that was pushed before the entity was added.
        self._handle_map_update()

    @callback
    def _handle_map_update(self) -> None:
        """Cache the newly pushed map if its content changed."""
        image_content = self._map_trait.image_content
        if image_content is None or image_content == self._cached_map:
            return
        self._cached_map = image_content
        self._attr_image_last_updated = dt_util.utcnow()
        self.async_write_ha_state()

    @override
    async def async_image(self) -> bytes | None:
        """Get the cached image."""
        return self._cached_map
