"""Exercise CI discovery and installation without network or a Core import."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import ha_tests


class TestEnvironment(unittest.TestCase):
    def test_matrix_rolls_over_year_and_waits_for_plugin(self):
        available = [{"yanked": False}]
        minimum = json.loads((ha_tests.ROOT / "hacs.json").read_text())["homeassistant"]
        recent = ["2030.1.0", "2029.12.10", "2029.11.1"]
        cores = dict.fromkeys(
            [minimum, *recent, "2029.12.9", "2030.2.0b1", "2030.1.1"], available
        )
        plugins = {**cores, "2030.1.1": [{"yanked": True}]}
        cores["2030.2.0"] = available
        cores["2030.1.2"] = [{"yanked": True}]
        plugins["2030.1.2"] = available

        def metadata(package):
            if package == "homeassistant":
                return {"releases": cores}
            if package == "pytest-homeassistant":
                return {"releases": plugins}
            return {"info": {"requires_python": ">=3.15.2"}}

        with patch.object(ha_tests, "metadata", metadata):
            rows = ha_tests.matrix()["include"]
            self.assertEqual(
                rows, [{"core": v, "python": "3.15"} for v in [*recent, minimum]]
            )
            plugins.clear()
            with self.assertRaisesRegex(ValueError, "three stable"):
                ha_tests.matrix()

    @patch("scripts.ha_tests.time.sleep")
    @patch("scripts.ha_tests.urlopen")
    def test_retry_transient_metadata_only(self, fetch, sleep):
        fetch.side_effect = [
            TimeoutError(),
            HTTPError(None, 404, "missing", None, None),
        ]
        with self.assertRaises(HTTPError):
            ha_tests.metadata("homeassistant")
        sleep.assert_called_once_with(1)
        self.assertEqual(fetch.call_count, 2)

    @patch("scripts.ha_tests.subprocess.run")
    @patch("scripts.ha_tests.distribution")
    def test_install_uses_selected_core_manifests(self, dist, run):
        with tempfile.TemporaryDirectory() as tmp:
            components = Path(tmp) / "components"
            dist.return_value.locate_file.return_value = components
            for domain, requirement in [
                ("bluetooth", "habluetooth==7.1.2"),
                ("usb", "serialx==1.11.0"),
            ]:
                manifest = components / domain / "manifest.json"
                manifest.parent.mkdir(parents=True)
                manifest.write_text(json.dumps({"requirements": [requirement]}))
            for core, plugin in [
                ("2030.1.0", "pytest-homeassistant==2030.1.0"),
                ("2025.6.0", "pytest-homeassistant-custom-component==0.13.251"),
            ]:
                run.reset_mock()
                ha_tests.install(core)
                bootstrap, resolve, check = run.call_args_list
                self.assertEqual(
                    bootstrap.args[0][-2:], ["--no-deps", f"homeassistant=={core}"]
                )
                for item in (
                    f"homeassistant=={core}",
                    plugin,
                    "habluetooth==7.1.2",
                    "serialx==1.11.0",
                ):
                    self.assertIn(item, resolve.args[0])
                self.assertEqual("pycares<5" in resolve.args[0], core == "2025.6.0")
                self.assertEqual(check.args[0][-1], "check")
                self.assertTrue(
                    all(call.kwargs["check"] for call in run.call_args_list)
                )
