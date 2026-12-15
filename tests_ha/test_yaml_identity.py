"""YAML feeds without a namespace keep their identity across setting changes."""

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries

from custom_components.gtfs_rt import _normalize_yaml_feeds
from custom_components.gtfs_rt.config import normalize_feed_config

pytestmark = pytest.mark.asyncio
URL = "https://example.org/trips"


def raw_feed(url=URL, headers=None, **extra):
    return {
        "name": "Example",
        "trip_update_url": url,
        "headers": headers or {"apikey": "old"},
        "departures": [{"name": "Route stop", "route": "R", "stopid": "S"}],
        **extra,
    }


def add_entry(hass, data, source=config_entries.SOURCE_IMPORT):
    entry = MockConfigEntry(
        domain="gtfs_rt", data=data, source=source, unique_id=data["feed_id"]
    )
    entry.add_to_hass(hass)
    return entry


async def test_rotated_api_key_keeps_existing_yaml_feed_id(hass):
    old = add_entry(hass, normalize_feed_config(raw_feed()))

    [feed] = _normalize_yaml_feeds(
        hass,
        [raw_feed(headers={"apikey": "new"}, static_schedule_url="https://example.org/gtfs.zip")],
    )

    assert feed["feed_id"] == old.data["feed_id"]
    assert feed["headers"] == {"apikey": "new"}
    assert feed["static_schedule_url"] == "https://example.org/gtfs.zip"


async def test_unchanged_yaml_feed_keeps_derived_id(hass):
    data = normalize_feed_config(raw_feed())
    add_entry(hass, data)
    [feed] = _normalize_yaml_feeds(hass, [raw_feed()])
    assert feed["feed_id"] == data["feed_id"]


async def test_ui_entry_is_never_adopted(hass):
    ui = add_entry(hass, normalize_feed_config(raw_feed()), source=config_entries.SOURCE_USER)
    [feed] = _normalize_yaml_feeds(hass, [raw_feed(headers={"apikey": "new"})])
    assert feed["feed_id"] != ui.data["feed_id"]


async def test_ambiguous_matches_are_not_adopted(hass):
    first = add_entry(hass, normalize_feed_config(raw_feed()))
    second = add_entry(hass, normalize_feed_config(raw_feed(headers={"apikey": "other"})))
    [feed] = _normalize_yaml_feeds(hass, [raw_feed(headers={"apikey": "new"})])
    assert feed["feed_id"] not in {first.data["feed_id"], second.data["feed_id"]}

    # Two YAML feeds for one URL also stay on their own derived identities.
    feeds = _normalize_yaml_feeds(
        hass,
        [raw_feed(headers={"apikey": "a"}), raw_feed(headers={"apikey": "b"})],
    )
    assert {f["feed_id"] for f in feeds}.isdisjoint(
        {first.data["feed_id"], second.data["feed_id"]}
    )


async def test_namespaced_feed_is_not_rewritten(hass):
    add_entry(hass, normalize_feed_config(raw_feed()))
    [feed] = _normalize_yaml_feeds(
        hass, [raw_feed(headers={"apikey": "new"}, entity_namespace="mine")]
    )
    assert feed["feed_id"] == normalize_feed_config(
        raw_feed(headers={"apikey": "new"}, entity_namespace="mine")
    )["feed_id"]


async def test_adopted_identity_survives_adding_a_namespaced_feed_for_same_url(hass):
    # After an earlier adoption, the entry stores the new settings under its
    # original ID; a later namespaced feed for the same URL must not undo it.
    original_id = normalize_feed_config(raw_feed())["feed_id"]
    current = normalize_feed_config(
        raw_feed(headers={"apikey": "new"}, static_schedule_url="https://example.org/gtfs.zip")
    )
    add_entry(hass, {**current, "feed_id": original_id})

    feeds = _normalize_yaml_feeds(
        hass,
        [
            raw_feed(headers={"apikey": "new"}, static_schedule_url="https://example.org/gtfs.zip"),
            raw_feed(entity_namespace="second"),
        ],
    )

    assert feeds[0]["feed_id"] == original_id
    assert feeds[1]["feed_id"] == "second"
