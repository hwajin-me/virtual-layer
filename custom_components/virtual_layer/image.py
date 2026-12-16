"""Virtual image entity support."""

from __future__ import annotations

import asyncio
import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import logging
import math
import mimetypes
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from typing import Any

import aiofiles
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from aiohttp import ClientError
from homeassistant.components.image import (
    DOMAIN as PLATFORM_DOMAIN,
)
from homeassistant.components.image import (
    ImageEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_FRIENDLY_NAME, ATTR_LATITUDE, ATTR_LONGITUDE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.config_validation import PLATFORM_SCHEMA
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util

from . import get_entity_configs
from .const import *
from .entity import (
    MAX_LOCAL_MEDIA_BYTES,
    VirtualEntity,
    allowed_local_path,
    virtual_schema,
)
from .polygon import load_polygon_zones, render_polygon_map_svg
from .geojson_catalog import CATALOG_IDS, async_get_catalog

_LOGGER = logging.getLogger(__name__)
_IMAGE_ALIAS_CHAIN: ContextVar[frozenset[int]] = ContextVar(
    "virtual_layer_image_alias_chain",
    default=frozenset(),
)
# Return a cached image before Home Assistant's 10 second proxy/snapshot
# deadline cancels the request from outside this entity.
MEDIA_ALIAS_TIMEOUT = 8

DEPENDENCIES = [COMPONENT_DOMAIN]

CONF_CONTENT_TYPE = "content_type"
CONF_IMAGE_PATH = "image_path"
CONF_IMAGE_URL = "image_url"
CONF_SOURCE_ENTITY = "source_entity"
CONF_SVG = "svg"

DEFAULT_IMAGE_VALUE = "unknown"


def _image_entity_id(value: str) -> str:
    """Validate an image entity used as an alias source."""
    entity_id = cv.entity_id(value)
    if not entity_id.startswith(f"{PLATFORM_DOMAIN}."):
        raise vol.Invalid("source_entity must be an image entity")
    return entity_id


BASE_SCHEMA = virtual_schema(DEFAULT_IMAGE_VALUE, {
    vol.Optional(CONF_CONTENT_TYPE): cv.string,
    vol.Optional(CONF_IMAGE_PATH): cv.string,
    vol.Optional(CONF_IMAGE_URL): cv.url,
    vol.Optional(CONF_POLYGONAL_ZONE): object,
    vol.Optional(CONF_SOURCE_ENTITY): _image_entity_id,
    vol.Optional(CONF_SVG): cv.string,
})

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(BASE_SCHEMA)
IMAGE_SCHEMA = vol.Schema(BASE_SCHEMA, extra=vol.ALLOW_EXTRA)
ENTITY_SCHEMA = IMAGE_SCHEMA


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    _discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Ignore platform setup; Virtual Layer entities are config-entry only."""
    _LOGGER.debug("ignoring platform setup")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: Callable[[list], None],
) -> None:
    """Create virtual image entities from the UI config entry."""
    if entry.data.get("geojson_group"):
        await entry.runtime_data.register("image", async_add_entities)
        return
    if entry.data.get("presence_fusion"):
        from .presence_fusion.entities import entities as fusion_entities
        async_add_entities(fusion_entities(entry, "image"))
        return
    entities = [
        VirtualImage(IMAGE_SCHEMA(entity), hass, False)
        for entity in get_entity_configs(hass, entry.data[ATTR_GROUP_NAME], PLATFORM_DOMAIN)
    ]
    async_add_entities(entities)


_TOKEN_ONLY_ATTRIBUTES = frozenset({"access_token", "entity_picture"})


def _only_token_rotated(event) -> bool:
    """Return True when a source event only rotated its access token."""
    data = getattr(event, "data", None)
    if not isinstance(data, dict):
        return False
    old, new = data.get("old_state"), data.get("new_state")
    if old is None or new is None or old.state != new.state:
        return False
    changed = {
        key for key in set(old.attributes) | set(new.attributes)
        if old.attributes.get(key) != new.attributes.get(key)
    }
    if not changed or not changed <= _TOKEN_ONLY_ATTRIBUTES:
        return False
    # entity_picture may point at a different image; only a URL whose sole
    # difference is the token query parameter counts as a rotation.
    return _without_token(old.attributes.get("entity_picture")) == _without_token(
        new.attributes.get("entity_picture")
    )


def _without_token(url):
    if not isinstance(url, str):
        return url
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if key != "token"]
    return urlunsplit(parts._replace(query=urlencode(query)))


class VirtualImage(VirtualEntity, ImageEntity):
    """An image entity backed by a file, URL, or another image entity."""

    def __init__(self, config: dict, hass: HomeAssistant, old_style: bool):
        ImageEntity.__init__(self, hass)
        VirtualEntity.__init__(self, config, PLATFORM_DOMAIN, old_style)

        self._image_path = config.get(CONF_IMAGE_PATH)
        self._image_url = config.get(CONF_IMAGE_URL)
        self._inline_svg = config.get(CONF_SVG)
        self._polygon_config = config.get(CONF_POLYGONAL_ZONE)
        self._source_entity = config.get(CONF_SOURCE_ENTITY)
        configured_content_type = config.get(CONF_CONTENT_TYPE)
        self._content_type_explicit = bool(configured_content_type)
        guessed_content_type = mimetypes.guess_type(
            self._image_path or self._image_url or "",
        )[0]
        self._attr_content_type = configured_content_type or (
            "image/svg+xml"
            if self._inline_svg or self._polygon_config
            else guessed_content_type or "image/jpeg"
        )
        self._attr_image_last_updated: datetime | None = None
        self._image_digest: bytes | None = None
        self._last_image: bytes | None = None
        self._image_generation = 0
        self._image_refresh_pending = False
        self._tracked_source_image: str | None = None
        self._source_image_remove_listener: Callable[[], None] | None = None
        self._polygon_zones: list[dict[str, Any]] = []
        if self._image_url:
            self._attr_image_url = self._image_url

        _LOGGER.debug("VirtualImage: %s created", self.name)

    def _sync_inferred_content_type(self) -> None:
        """Keep MIME metadata aligned with a dynamic direct image source."""
        if self._content_type_explicit:
            return
        self._attr_content_type = (
            "image/svg+xml"
            if self._inline_svg or self._polygon_config
            else mimetypes.guess_type(self._image_path or self._image_url or "")[0]
            or "image/jpeg"
        )
        self.__dict__.pop("content_type", None)

    @property
    def image_last_updated(self) -> datetime | None:
        """Return the latest successful image fetch time."""
        return self._attr_image_last_updated

    @property
    def state_attributes(self):
        data = dict(super().state_attributes or {})
        data.update(self._attr_extra_state_attributes or {})
        return data

    def _create_state(self, config):
        super()._create_state(config)
        self._attr_image_last_updated = None
        self._image_digest = None
        self._last_image = None
        self._image_refresh_pending = False
        self._polygon_zones = []

    def _restore_state(self, state, config):
        super()._restore_state(state, config)
        try:
            self._attr_image_last_updated = dt_util.parse_datetime(state.state)
        except (TypeError, ValueError):
            self._attr_image_last_updated = None
        self._image_digest = None
        self._last_image = None
        self._image_refresh_pending = False
        self._polygon_zones = []

    def _update_attributes(self):
        super()._update_attributes()
        self._attr_extra_state_attributes.update({
            "content_type": self._attr_content_type,
            "image_type": "polygon_map" if self._polygon_config else "image",
            "source_entity": self._source_entity,
        })

    def _source_image(self) -> Any | None:
        if not self._source_entity or self.hass is None:
            return None
        component = self.hass.data.get(PLATFORM_DOMAIN)
        get_entity = getattr(component, "get_entity", None)
        if get_entity is None:
            return None
        source = get_entity(self._source_entity)
        return None if source is self else source

    async def async_added_to_hass(self) -> None:
        """Track image and polygon location sources for cache invalidation."""
        await super().async_added_to_hass()
        if self._polygon_config and self._polygon_config.get(CATALOG_IDS):
            catalog = await async_get_catalog(self.hass)
            self._refresh_remove_listeners.append(catalog.subscribe(lambda: self._async_image_source_changed(None)))
        source_entities = set(self._source_entities)
        source_entities.discard(self.entity_id)
        if source_entities:
            self._refresh_remove_listeners.append(async_track_state_change_event(
                self.hass,
                source_entities,
                self._async_image_source_changed,
            ))
        self._sync_source_image_listener()

    async def async_will_remove_from_hass(self) -> None:
        """Remove the independently managed aliased-image listener."""
        self._image_generation += 1
        if self._source_image_remove_listener is not None:
            self._source_image_remove_listener()
            self._source_image_remove_listener = None
        self._tracked_source_image = None
        await super().async_will_remove_from_hass()

    @callback
    def _sync_source_image_listener(self) -> None:
        """Follow a Jinja-selected image source as its entity ID changes."""
        source_entity = self._source_entity
        if source_entity == self.entity_id or source_entity in self._source_entities:
            source_entity = None
        if source_entity == self._tracked_source_image:
            return

        if self._source_image_remove_listener is not None:
            self._source_image_remove_listener()
            self._source_image_remove_listener = None
        self._tracked_source_image = source_entity
        if source_entity:
            self._source_image_remove_listener = async_track_state_change_event(
                self.hass,
                [source_entity],
                self._async_image_source_changed,
            )

    @callback
    def _async_image_source_changed(self, event) -> None:
        """Invalidate the image URL when an aliased or mapped source changes."""
        if _only_token_rotated(event):
            # Camera/image access tokens rotate every few minutes without any
            # new picture; treating that as an update stores a row each time.
            return
        # ImageEntity caches downloaded URL content indefinitely.  A source
        # state change is the integration's signal that the bytes behind the
        # same URL may have changed, so the inherited cache must be cleared.
        self._cached_image = None
        self._image_generation += 1
        self._image_refresh_pending = True
        self._attr_image_last_updated = dt_util.utcnow()
        self._update_attributes()
        self.async_schedule_update_ha_state()

    def _mark_updated(self, image: bytes) -> bool:
        """Update the image timestamp only when its bytes have changed."""
        if not isinstance(image, (bytes, bytearray, memoryview)):
            raise TypeError("image must be bytes-like")
        image = bytes(image)
        self._last_image = image
        digest = hashlib.sha256(image).digest()
        if digest == self._image_digest:
            self._image_refresh_pending = False
            return False
        self._image_digest = digest
        if self._image_refresh_pending:
            self._image_refresh_pending = False
            return False
        self._attr_image_last_updated = dt_util.utcnow()
        self._update_attributes()
        self.async_write_ha_state()
        return True

    def _polygon_markers(self) -> list[dict[str, Any]]:
        """Return valid current locations from the map's configured sources."""
        markers = []
        for entity_id in self._source_entities:
            state = self.hass.states.get(entity_id)
            if state is None:
                continue
            try:
                raw_latitude = state.attributes[ATTR_LATITUDE]
                raw_longitude = state.attributes[ATTR_LONGITUDE]
                if isinstance(raw_latitude, bool) or isinstance(raw_longitude, bool):
                    continue
                latitude = float(raw_latitude)
                longitude = float(raw_longitude)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if (
                not math.isfinite(latitude)
                or not math.isfinite(longitude)
                or not -90 <= latitude <= 90
                or not -180 <= longitude <= 180
            ):
                continue
            markers.append({
                "entity_id": entity_id,
                "label": state.attributes.get(ATTR_FRIENDLY_NAME) or state.name,
                "latitude": latitude,
                "longitude": longitude,
            })
        return markers

    def image(self) -> bytes | None:
        """Return bytes for the synchronous ImageEntity API."""
        if not self._image_path:
            return None
        image_path = allowed_local_path(self.hass, self._image_path)
        if image_path is None:
            _LOGGER.warning("Blocked disallowed image path for %s", self.entity_id)
            return None
        try:
            with open(image_path, "rb") as image_file:
                image = image_file.read(MAX_LOCAL_MEDIA_BYTES + 1)
        except OSError:
            _LOGGER.warning("Unable to read image for %s", self.entity_id)
            return None
        if len(image) > MAX_LOCAL_MEDIA_BYTES:
            _LOGGER.warning("Local image is too large for %s", self.entity_id)
            return None
        return image

    async def async_image(self) -> bytes | None:
        """Return bytes from the configured source."""
        generation = self._image_generation
        # Explicit media configured after copying an image is authoritative.
        # The alias remains a fallback only when no direct source is present.
        direct_media = bool(
            self._inline_svg
            or self._polygon_config
            or self._image_path
            or self._image_url
        )
        source = None if direct_media else self._source_image()
        if source is not None:
            marker = id(self)
            active_aliases = _IMAGE_ALIAS_CHAIN.get()
            if marker in active_aliases:
                return None
            token = _IMAGE_ALIAS_CHAIN.set(active_aliases | {marker})
            try:
                async with asyncio.timeout(MEDIA_ALIAS_TIMEOUT):
                    image = await source.async_image()
            except (
                asyncio.TimeoutError,
                AttributeError,
                ClientError,
                HomeAssistantError,
                OSError,
                TypeError,
                ValueError,
            ) as err:
                _LOGGER.warning(
                    "Unable to get virtual image from %s: %s",
                    self._source_entity,
                    err,
                )
                return self._last_image
            finally:
                _IMAGE_ALIAS_CHAIN.reset(token)
            if generation != self._image_generation:
                return None
            if image is not None:
                if (
                    not isinstance(image, (bytes, bytearray, memoryview))
                    or len(image) > MAX_LOCAL_MEDIA_BYTES
                ):
                    _LOGGER.warning(
                        "Invalid or oversized image payload from %s",
                        self._source_entity,
                    )
                    return self._last_image
                source_content_type = getattr(source, "content_type", None)
                if isinstance(source_content_type, str) and source_content_type:
                    self._attr_content_type = source_content_type
                    self.__dict__.pop("content_type", None)
                try:
                    self._mark_updated(image)
                except (TypeError, ValueError) as err:
                    _LOGGER.warning(
                        "Invalid image payload from %s: %s",
                        self._source_entity,
                        err,
                    )
            return self._last_image

        if self._source_entity and not direct_media:
            return self._last_image

        if self._inline_svg:
            image = self._inline_svg.encode()
            self._mark_updated(image)
            return image

        if self._polygon_config:
            try:
                zones, load_errors = await load_polygon_zones(
                    self.hass,
                    self._polygon_config.get(CONF_POLYGON_GEOJSON),
                    self._polygon_config.get(CONF_POLYGON_FILES),
                    return_errors=True,
                )
                if generation != self._image_generation:
                    return None
                # A partially unreadable file set must not make an otherwise
                # working map jump to a different set of zones.  This mirrors
                # the tracker reload policy and keeps the previous complete map.
                if not self._polygon_zones or (zones and not load_errors):
                    self._polygon_zones = zones
                zones = self._polygon_zones
                if self._polygon_config.get(CATALOG_IDS):
                    catalog = await async_get_catalog(self.hass)
                    ids = self._polygon_config[CATALOG_IDS]
                    zones = zones + catalog.selected(ids)
                    if catalog.errors(ids):
                        load_errors.append("shared_geojson_source_unavailable")
                if not zones:
                    error = "; ".join(load_errors) or "No polygon zones to render"
                    if self._virtual_attributes.get("polygon_map_error") != error:
                        self._virtual_attributes["polygon_map_error"] = error
                        self._virtual_attributes["polygon_zones"] = []
                        self._update_attributes()
                        self.async_write_ha_state()
                    return None
                markers = self._polygon_markers()
                image = (await self.hass.async_add_executor_job(
                    lambda: render_polygon_map_svg(zones, markers=markers)
                )).encode()
                if generation != self._image_generation:
                    return None
            except (
                asyncio.TimeoutError,
                ClientError,
                HomeAssistantError,
                OSError,
                TypeError,
                ValueError,
            ) as err:
                _LOGGER.warning("Unable to render virtual polygon map: %s", err)
                error = str(err)
                if self._virtual_attributes.get("polygon_map_error") != error:
                    self._virtual_attributes["polygon_map_error"] = error
                    self._virtual_attributes["polygon_zones"] = [
                        zone["name"]
                        for zone in self._polygon_zones
                        if isinstance(zone, dict) and isinstance(zone.get("name"), str)
                    ]
                    self._update_attributes()
                    self.async_write_ha_state()
                return None
            polygon_map_error = "; ".join(load_errors) if load_errors else None
            polygon_zones = [zone["name"] for zone in zones]
            metadata_changed = (
                self._virtual_attributes.get("polygon_map_error") != polygon_map_error
                or self._virtual_attributes.get("polygon_zones") != polygon_zones
            )
            self._virtual_attributes["polygon_map_error"] = polygon_map_error
            self._virtual_attributes["polygon_zones"] = polygon_zones
            wrote_state = self._mark_updated(image)
            if metadata_changed and not wrote_state:
                self._update_attributes()
                self.async_write_ha_state()
            return image

        if self._image_path:
            image_path = await self.hass.async_add_executor_job(
                allowed_local_path,
                self.hass,
                self._image_path,
            )
            if image_path is None:
                _LOGGER.warning("Blocked disallowed image path for %s", self.entity_id)
                return self._last_image
            try:
                async with aiofiles.open(image_path, "rb") as image_file:
                    image = await image_file.read(MAX_LOCAL_MEDIA_BYTES + 1)
            except OSError:
                _LOGGER.warning("Unable to read image for %s", self.entity_id)
                return self._last_image
            if len(image) > MAX_LOCAL_MEDIA_BYTES:
                _LOGGER.warning("Local image is too large for %s", self.entity_id)
                return self._last_image
            if generation != self._image_generation:
                return None
            self._mark_updated(image)
            return image

        if self._image_url:
            try:
                cached = self._cached_image
                if cached is None:
                    cached = await self._async_load_image_from_url(self._image_url)
                if generation != self._image_generation:
                    return None
                image = cached.content if cached is not None else None
            except (
                asyncio.TimeoutError,
                ClientError,
                HomeAssistantError,
                OSError,
                ValueError,
            ) as err:
                _LOGGER.warning("Unable to fetch image for %s: %s", self.entity_id, err)
                return self._last_image
            if image is not None:
                if len(image) > MAX_LOCAL_MEDIA_BYTES:
                    _LOGGER.warning("Fetched image is too large for %s", self.entity_id)
                    self._cached_image = None
                    return self._last_image
                self._cached_image = cached
                if not self._content_type_explicit:
                    self._attr_content_type = cached.content_type
                self._mark_updated(image)
                self.__dict__.pop("content_type", None)
            return self._last_image
        return None

    def _apply_native_template_value(self, name: str, value) -> bool:
        backing_fields = {
            CONF_IMAGE_PATH: "_image_path",
            CONF_SOURCE_ENTITY: "_source_entity",
            CONF_SVG: "_inline_svg",
        }
        if name in backing_fields:
            value = None if value is None or value == "" else str(value)
            if name == CONF_SOURCE_ENTITY and value is not None:
                value = _image_entity_id(value)
            attribute = backing_fields[name]
            changed = getattr(self, attribute) != value
            setattr(self, attribute, value)
            if changed:
                self._image_generation += 1
                self._cached_image = None
                self._image_digest = None
                self._last_image = None
                if name in {CONF_IMAGE_PATH, CONF_SVG}:
                    self._sync_inferred_content_type()
            return changed
        if name == CONF_IMAGE_URL:
            value = None if value is None or value == "" else cv.url(str(value))
            changed = self._image_url != value
            self._image_url = value
            self._attr_image_url = value
            if changed:
                self._image_generation += 1
                self.__dict__.pop("image_url", None)
                self._cached_image = None
                self._image_digest = None
                self._last_image = None
                self._sync_inferred_content_type()
            return changed
        if name == CONF_CONTENT_TYPE:
            value = str(value).strip()
            if not value.startswith("image/"):
                raise ValueError("content_type must be an image MIME type")
            self._content_type_explicit = True
            self.__dict__.pop("content_type", None)
            name = "content_type"
        elif name == "image_last_updated":
            if value is None or value == "":
                return super()._apply_native_template_value(name, None)
            if isinstance(value, datetime):
                parsed = value
            else:
                parsed = dt_util.parse_datetime(str(value))
            if parsed is None:
                raise ValueError("image_last_updated must be a datetime")
            value = parsed if parsed.tzinfo else dt_util.as_local(parsed)
        return super()._apply_native_template_value(name, value)

    def _native_templates_applied(self) -> None:
        """Retarget source invalidation after a dynamic alias changes."""
        self._sync_source_image_listener()

    def set_state(self, value) -> None:
        """Keep generic/template state updates harmless for image entities."""
        self._schedule_state_update()
