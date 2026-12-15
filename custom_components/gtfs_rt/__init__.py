from __future__ import annotations

import asyncio
from collections import Counter

import voluptuous as vol

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.const import Platform

from .config import FEED_CONFIG_SCHEMA, can_remove_route_device, normalize_feed_config
from .const import CONF_ENTITY_NAMESPACE, CONF_FEED_ID, CONF_TRIP_UPDATE_URL, DOMAIN

PLATFORMS = [Platform.SENSOR]

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.All(cv.ensure_list, [vol.Schema(FEED_CONFIG_SCHEMA)]),
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass, config):
    """Import YAML feed definitions into config entries."""
    hass.data.setdefault(DOMAIN, {})
    import_tasks = []
    configured_feed_ids = set()

    for normalized in _normalize_yaml_feeds(hass, config.get(DOMAIN, [])):
        configured_feed_ids.add(normalized[CONF_FEED_ID])
        import_tasks.append(
            hass.async_create_task(
                hass.config_entries.flow.async_init(
                    DOMAIN,
                    context={"source": SOURCE_IMPORT},
                    data=normalized,
                )
            )
        )

    if import_tasks:
        hass.async_create_task(_async_setup_imported_entries(hass, import_tasks, configured_feed_ids))

    return True


def _normalize_yaml_feeds(hass, raw_feeds):
    """Normalize YAML feeds, keeping an existing derived identity when possible.

    Without ``entity_namespace`` the feed ID hashes every URL and header, so
    rotating an API key or adding ``static_schedule_url`` would otherwise
    create a second entry with duplicate entities and orphan the original,
    which keeps polling with stale settings. Reuse the old identity only when
    the match is unambiguous: one YAML feed for the trip-update URL and one
    unclaimed, derived, YAML-owned entry for that URL.
    """
    raw_feeds = [dict(raw_feed) for raw_feed in raw_feeds]
    normalized = [normalize_feed_config(raw_feed) for raw_feed in raw_feeds]
    entries = hass.config_entries.async_entries(DOMAIN)
    existing_ids = {entry.data.get(CONF_FEED_ID) for entry in entries}
    configured_ids = {feed[CONF_FEED_ID] for feed in normalized}
    url_counts = Counter(feed[CONF_TRIP_UPDATE_URL] for feed in normalized)

    for index, (raw_feed, feed) in enumerate(zip(raw_feeds, normalized)):
        url = feed[CONF_TRIP_UPDATE_URL]
        if (
            raw_feed.get(CONF_ENTITY_NAMESPACE)
            or feed[CONF_FEED_ID] in existing_ids
            or url_counts[url] != 1
        ):
            continue
        candidates = [
            entry
            for entry in entries
            if entry.source == SOURCE_IMPORT
            and entry.data.get(CONF_TRIP_UPDATE_URL) == url
            and not entry.data.get(CONF_ENTITY_NAMESPACE)
            and entry.data.get(CONF_FEED_ID)
            and entry.data.get(CONF_FEED_ID) not in configured_ids
        ]
        if len(candidates) == 1:
            normalized[index] = normalize_feed_config(
                {**raw_feed, CONF_FEED_ID: candidates[0].data[CONF_FEED_ID]}
            )
    return normalized


async def _async_setup_imported_entries(hass, import_tasks, configured_feed_ids):
    """Finish YAML imports and ensure matching entries are actively set up."""
    await asyncio.gather(*import_tasks)
    await asyncio.sleep(0)

    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get(CONF_FEED_ID) not in configured_feed_ids:
            continue
        if entry.disabled_by or entry.state is not ConfigEntryState.NOT_LOADED:
            continue
        await hass.config_entries.async_setup(entry.entry_id)


async def async_setup_entry(hass, entry):
    """Set up GTFS-Realtime from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass, entry):
    """Unload a GTFS-Realtime config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok


async def async_remove_config_entry_device(hass, config_entry, device_entry):
    """Allow Home Assistant to remove route devices no longer in the feed config."""
    return can_remove_route_device(config_entry.data, device_entry.identifiers)
