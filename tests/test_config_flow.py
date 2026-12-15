import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = ROOT / "custom_components" / "gtfs_rt"


class FakeConfigFlow:
    def __init_subclass__(cls, domain=None, **kwargs):
        super().__init_subclass__(**kwargs)
        cls.domain = domain

    def async_abort(self, reason):
        return {"type": "abort", "reason": reason}

    def async_create_entry(self, title, data):
        return {"type": "create_entry", "title": title, "data": data}


class FakeConfigEntryState:
    LOADED = "loaded"
    NOT_LOADED = "not_loaded"


homeassistant = types.ModuleType("homeassistant")
config_entries = types.ModuleType("homeassistant.config_entries")
config_entries.ConfigFlow = FakeConfigFlow
config_entries.OptionsFlow = FakeConfigFlow
config_entries.ConfigEntryState = FakeConfigEntryState
config_entries.SOURCE_IMPORT = "import"
const = types.ModuleType("homeassistant.const")
const.CONF_NAME = "name"
homeassistant.config_entries = config_entries
homeassistant.const = const

sys.modules["homeassistant"] = homeassistant
sys.modules["homeassistant.config_entries"] = config_entries
sys.modules["homeassistant.const"] = const

core = types.ModuleType("homeassistant.core")
core.callback = lambda function: function
sys.modules["homeassistant.core"] = core
helpers = types.ModuleType("homeassistant.helpers")
selector = types.ModuleType("homeassistant.helpers.selector")
selector.ObjectSelector = lambda: dict
helpers.selector = selector
sys.modules["homeassistant.helpers"] = helpers
sys.modules["homeassistant.helpers.selector"] = selector
feed = types.ModuleType("custom_components.gtfs_rt.feed")
feed.FeedAuthError = type("FeedAuthError", (Exception,), {})
feed.FeedFetchError = type("FeedFetchError", (Exception,), {})
feed.InvalidFeedError = type("InvalidFeedError", (Exception,), {})
feed.fetch_feed = lambda *args: None
sys.modules[feed.__name__] = feed

_STUBBED = ("custom_components.gtfs_rt", "custom_components.gtfs_rt.config", "custom_components.gtfs_rt.const")
_ORIGINAL_MODULES = {name: sys.modules.get(name) for name in _STUBBED}
package = types.ModuleType("custom_components.gtfs_rt")
package.__path__ = [str(PACKAGE_ROOT)]
sys.modules.setdefault("custom_components", types.ModuleType("custom_components"))
sys.modules["custom_components.gtfs_rt"] = package

config_module = types.ModuleType("custom_components.gtfs_rt.config")
config_module.normalize_feed_config = lambda data: data
sys.modules["custom_components.gtfs_rt.config"] = config_module

const_module = types.ModuleType("custom_components.gtfs_rt.const")
const_module.CONF_FEED_ID = "feed_id"
const_module.DOMAIN = "gtfs_rt"
sys.modules["custom_components.gtfs_rt.const"] = const_module

SPEC = importlib.util.spec_from_file_location(
    "custom_components.gtfs_rt.config_flow",
    PACKAGE_ROOT / "config_flow.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)
sys.modules.pop("custom_components.gtfs_rt.feed", None)
for _name, _module in _ORIGINAL_MODULES.items():
    if _module is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _module


class FakeConfigEntriesManager:
    def __init__(self, entries):
        self._entries = entries
        self.updated = []
        self.reloaded = []

    def async_entries(self, _domain):
        return list(self._entries)

    def async_update_entry(self, entry, **kwargs):
        self.updated.append((entry, kwargs))

    def async_schedule_reload(self, entry_id):
        self.reloaded.append(entry_id)


class ConfigFlowImportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # These focused tests isolate import update/reload behavior; native HA
        # tests exercise entity-registry collision checks with real entries.
        checker = patch.object(MODULE, "_departure_id_errors", return_value={})
        checker.start()
        self.addCleanup(checker.stop)

    async def test_import_updates_not_loaded_entry_without_reloading(self):
        entry = types.SimpleNamespace(
            data={"feed_id": "feed-1", "name": "Old"},
            title="Old",
            entry_id="entry-1",
            state=FakeConfigEntryState.NOT_LOADED,
            source="import",
        )
        manager = FakeConfigEntriesManager([entry])
        flow = MODULE.GTFSRtConfigFlow()
        flow.hass = types.SimpleNamespace(config_entries=manager)

        result = await flow.async_step_import(
            {
                "feed_id": "feed-1", "name": "New",
                "trip_update_url": "https://example.org/trips", "departures": [],
            }
        )

        self.assertEqual(result, {"type": "abort", "reason": "already_configured"})
        self.assertEqual(len(manager.updated), 1)
        self.assertEqual(manager.reloaded, [])

    async def test_import_updates_loaded_entry_and_schedules_reload(self):
        entry = types.SimpleNamespace(
            data={"feed_id": "feed-1", "name": "Old"},
            title="Old",
            entry_id="entry-1",
            state=FakeConfigEntryState.LOADED,
            source="import",
        )
        manager = FakeConfigEntriesManager([entry])
        flow = MODULE.GTFSRtConfigFlow()
        flow.hass = types.SimpleNamespace(config_entries=manager)

        result = await flow.async_step_import(
            {
                "feed_id": "feed-1", "name": "New",
                "trip_update_url": "https://example.org/trips", "departures": [],
            }
        )

        self.assertEqual(result, {"type": "abort", "reason": "already_configured"})
        self.assertEqual(len(manager.updated), 1)
        self.assertEqual(manager.reloaded, ["entry-1"])


class StopArrivalsTemplateValidationTests(unittest.TestCase):
    def test_accepts_single_stop_id_placeholder(self):
        self.assertTrue(
            MODULE.valid_stop_arrivals_template("https://example.com/{stop_id}.json?key=abc")
        )

    def test_rejects_invalid_templates(self):
        for template in (
            "https://example.com/stop.json",
            "https://example.com/{stop}.json",
            "https://example.com/{0}.json",
            "https://example.com/{stop_id.attr}.json",
            "https://example.com/{stop_id.json",
            "https://example.com/{}.json",
        ):
            with self.subTest(template=template):
                self.assertFalse(MODULE.valid_stop_arrivals_template(template))


    def test_rejects_indexing_formatting_and_fragment_only_templates(self):
        for template in (
            "https://example.com/{stop_id[0]}.json",
            "https://example.com/{stop_id[abc]}.json",
            "https://example.com/{stop_id:.1}.json",
            "https://example.com/{stop_id!r}.json",
            "https://example.com/stop.json#{stop_id}",
            "https://example.com/{stop_id}/{other}",
        ):
            with self.subTest(template=template):
                self.assertFalse(MODULE.valid_stop_arrivals_template(template))

    def test_accepts_repeated_placeholder(self):
        self.assertTrue(MODULE.valid_stop_arrivals_template("https://e.com/{stop_id}?s={stop_id}"))

if __name__ == "__main__":
    unittest.main()
