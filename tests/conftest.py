"""Shared fixtures."""

import pytest


@pytest.fixture(name="mock_bluetooth_adapters", autouse=True, scope="session")
def _no_bluetooth():
    """Replace the plugin's autouse fixture, which breaks on newer habluetooth."""
