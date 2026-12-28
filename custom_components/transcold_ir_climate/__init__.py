"""The Transcold IR Climate integration."""

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.loader import async_get_integration

from .api import async_register_views
from .const import CONF_PROTOCOL, DEFAULT_PROTOCOL, DOMAIN, PLATFORMS, TARGET_KEYS
from .panel import async_register_panel, async_unregister_panel
from .protocols import get_protocol
from .protocols.import_helper import discover_custom_protocols


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Transcold IR Climate from a config entry."""
    # Panel + HTTP API (both idempotent). Registered before anything can fail,
    # because the panel is where a missing protocol file gets re-imported.
    async_register_views(hass)
    integration = await async_get_integration(hass, DOMAIN)
    await async_register_panel(hass, str(integration.version or "0"))

    if not any(entry.data.get(key) for key in TARGET_KEYS):
        raise ConfigEntryError("No IR transmitter configured")

    # Discover custom protocols and SmartIR code sets
    await hass.async_add_executor_job(discover_custom_protocols, hass)
    protocol_name = entry.data.get(CONF_PROTOCOL, DEFAULT_PROTOCOL)
    try:
        entry.runtime_data = get_protocol(protocol_name)
    except Exception as err:
        raise ConfigEntryError(
            f"Cannot load IR protocol {protocol_name}: {err}"
        ) from err

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    # Entries that failed to set up still need the panel, disabled ones do not.
    if unload_ok and not any(
        other.entry_id != entry.entry_id
        and other.disabled_by is None
        and other.state is not ConfigEntryState.NOT_LOADED
        for other in hass.config_entries.async_entries(DOMAIN)
    ):
        await async_unregister_panel(hass)
    return unload_ok
