"""Real Home Assistant compatibility tests run separately from standalone stubs."""

import pytest


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations):
    return None
