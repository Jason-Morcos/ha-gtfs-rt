"""Discover testable Core releases and install a selected row in a clean venv."""

import argparse
import json
import re
import subprocess
import sys
import time
from http.client import IncompleteRead
from importlib.metadata import distribution
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
CORE_VERSION = re.compile(r"[0-9]{4}\.(?:[1-9]|1[0-2])\.[0-9]+")
# Core releases before pytest-homeassistant was versioned alongside Core.
LEGACY = {"2025.6.0": "0.13.251", "2026.10.4": "0.13.375"}


def metadata(package):
    """Retry transient PyPI failures, including truncated responses."""
    for attempt in range(3):
        try:
            with urlopen(
                f"https://pypi.org/pypi/{package}/json", timeout=15
            ) as response:
                return json.load(response)
        except (
            URLError,
            TimeoutError,
            ConnectionError,
            IncompleteRead,
            ValueError,
        ) as exc:
            if isinstance(exc, HTTPError):
                exc.close()
                if exc.code not in (408, 429) and exc.code < 500:
                    raise
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def published(package):
    return {
        version
        for version, files in metadata(package)["releases"].items()
        if any(not file["yanked"] for file in files)
    }


def version_key(version):
    return tuple(map(int, version.split(".")))


def matrix():
    """Keep the minimum and up to three newer months with matching plugins."""
    minimum = json.loads((ROOT / "hacs.json").read_text())["homeassistant"]
    cores = {v for v in published("homeassistant") if CORE_VERSION.fullmatch(v)}
    # Match the installer: legacy rows always use their exact custom plugin,
    # even if an official plugin is later backfilled for the same Core.
    plugins = published("pytest-homeassistant") - LEGACY.keys()
    legacy = published("pytest-homeassistant-custom-component")
    plugins.update(core for core, pin in LEGACY.items() if pin in legacy)
    if minimum not in cores or minimum not in plugins:
        raise ValueError(f"No published Core and test plugin for minimum {minimum}")
    # A raised floor may leave fewer than three newer release months.
    # Count Core months before filtering plugins so outages can't shrink coverage.
    newer = [v for v in cores if version_key(v) > version_key(minimum)]
    required_months = min(3, len({v.rsplit(".", 1)[0] for v in newer}))
    months = {}
    for core in sorted(newer, key=version_key, reverse=True):
        if core not in plugins:
            print(f"Core {core} awaits a matching test plugin", file=sys.stderr)
            continue
        months.setdefault(core.rsplit(".", 1)[0], core)
        if len(months) == required_months:
            break
    if len(months) != required_months:
        raise ValueError(
            f"Need {required_months} stable Core months with matching plugins"
        )
    rows = []
    for core in [*months.values(), minimum]:
        required = metadata(f"homeassistant/{core}")["info"]["requires_python"]
        match = re.search(r"(?:^|,)\s*>=\s*(3\.\d+)", required)
        if not match:
            raise ValueError(f"Unknown Python requirement for Core {core}")
        rows.append({"core": core, "python": match[1]})
    return {"include": rows}


def install(core):
    if not CORE_VERSION.fullmatch(core):
        raise ValueError("Expected an exact stable Home Assistant version")
    pip = [sys.executable, "-m", "pip"]
    plugin = (
        f"pytest-homeassistant-custom-component=={LEGACY[core]}"
        if core in LEGACY
        else f"pytest-homeassistant=={core}"
    )
    # Read the manifests without importing Core or resolving floating dependencies.
    target = f"homeassistant=={core}"
    subprocess.run([*pip, "install", "--no-deps", target], check=True)
    components = distribution("homeassistant").locate_file("homeassistant/components")
    requirements = []
    for domain in ("bluetooth", "usb"):
        manifest = components / domain / "manifest.json"
        dependencies = json.loads(manifest.read_text())["requirements"]
        if not isinstance(dependencies, list) or not all(
            isinstance(item, str) and item and not item.startswith("-")
            for item in dependencies
        ):
            raise ValueError(f"Invalid Core {domain} dependency manifest")
        requirements.extend(dependencies)
    if core == "2025.6.0":
        requirements.extend(
            [
                "pycares<5",
                "-c",
                str(components.parent / "package_constraints.txt"),
            ]
        )
    subprocess.run(
        [
            *pip,
            "install",
            target,
            plugin,
            "-r",
            str(ROOT / "requirements_test_ha.txt"),
            *requirements,
        ],
        check=True,
    )
    subprocess.run([*pip, "check"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("matrix")
    commands.add_parser("install").add_argument("core")
    args = parser.parse_args()
    if args.command == "matrix":
        print(json.dumps(matrix(), separators=(",", ":")))
    else:
        install(args.core)
