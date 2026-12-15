from __future__ import annotations

import asyncio
from collections import Counter

import voluptuous as vol

import homeassistant.helpers.config_validation as cv
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.const import Platform

from .config import (
    FEED_CONFIG_SCHEMA,
    can_remove_route_device,
    derive_feed_id,
    normalize_feed_config,
)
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
    which keeps polling with stale settings. An entry whose stored settings
    already match keeps its ID (it may have adopted an older ID earlier).
    Otherwise reuse an old identity only when the match is unambiguous: one
    unnamespaced YAML feed for the trip-update URL and one unclaimed,
    unnamespaced, YAML-owned entry for that URL.
    """
    raw_feeds = [dict(raw_feed) for raw_feed in raw_feeds]
    normalized = [normalize_feed_config(raw_feed) for raw_feed in raw_feeds]
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.source == SOURCE_IMPORT
        and entry.data.get(CONF_FEED_ID)
        and not entry.data.get(CONF_ENTITY_NAMESPACE)
    ]
    existing_ids = {
        entry.data.get(CONF_FEED_ID) for entry in hass.config_entries.async_entries(DOMAIN)
    }
    configured_ids = {feed[CONF_FEED_ID] for feed in normalized}
    unnamespaced = [
        not raw_feed.get(CONF_ENTITY_NAMESPACE) and not raw_feed.get(CONF_FEED_ID)
        for raw_feed in raw_feeds
    ]
    url_counts = Counter(
        feed[CONF_TRIP_UPDATE_URL]
        for feed, derived in zip(normalized, unnamespaced)
        if derived
    )
    claimed = set()

    for index, (raw_feed, feed) in enumerate(zip(raw_feeds, normalized)):
        if not unnamespaced[index] or feed[CONF_FEED_ID] in existing_ids:
            continue
        unclaimed = [
            entry
            for entry in entries
            if entry.data[CONF_FEED_ID] not in configured_ids
            and entry.data[CONF_FEED_ID] not in claimed
        ]
        candidates = [
            entry
            for entry in unclaimed
            if derive_feed_id(entry.data) == feed[CONF_FEED_ID]
        ]
        if not candidates and url_counts[feed[CONF_TRIP_UPDATE_URL]] == 1:
            candidates = [
                entry
                for entry in unclaimed
                if entry.data.get(CONF_TRIP_UPDATE_URL) == feed[CONF_TRIP_UPDATE_URL]
            ]
        if len(candidates) == 1:
            feed_id = candidates[0].data[CONF_FEED_ID]
            claimed.add(feed_id)
            normalized[index] = normalize_feed_config({**raw_feed, CONF_FEED_ID: feed_id})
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
