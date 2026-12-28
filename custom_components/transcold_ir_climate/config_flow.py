"""Config flow for Transcold IR Climate integration."""

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_ESPHOME_SERVICE,
    CONF_INFRARED_ENTITY,
    CONF_INITIAL_OPERATION_MODE,
    CONF_MAX_TEMP,
    CONF_MIN_TEMP,
    CONF_PROTOCOL,
    CONF_REMOTE_ENTITY,
    CONF_TARGET_TEMP,
    DEFAULT_INITIAL_OPERATION_MODE,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DEFAULT_NAME,
    DEFAULT_PROTOCOL,
    DEFAULT_TARGET_TEMP,
    DOMAIN,
    TARGET_KEYS,
)
from .protocols.import_helper import discover_custom_protocols, get_protocol_info

# Widest range found in SmartIR code sets; the protocol narrows it further
TEMP_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=5, max=40, step=1, unit_of_measurement="°C", mode=NumberSelectorMode.BOX
    )
)
MODE_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=["off", "cool", "heat", "dry", "fan_only", "auto"],
        mode=SelectSelectorMode.DROPDOWN,
        translation_key="operation_mode",
    )
)


def _get_esphome_raw_targets(hass: HomeAssistant) -> list[SelectOptionDict]:
    """Find ESPHome actions matching this integration's raw-command contract.

    The integration calls the chosen esphome.* action with a single
    "command" variable (int[] raw timings, see README). There is no schema
    introspection available for that from the service registry, so we use
    a naming heuristic instead: any esphome action whose name contains
    "send_raw" was generated from a remote_transmitter.transmit_raw lambda
    with exactly that contract (this is how the built-in ir-proxy example
    in the README is set up). Actions like send_nec/send_samsung/... take
    protocol-specific variables (code, bits, ...) and are not compatible.
    """
    services = hass.services.async_services_for_domain("esphome")
    return sorted(
        (
            SelectOptionDict(
                value=f"esphome.{name}", label=name.replace("_", " ").title()
            )
            for name in services
            if "send_raw" in name
        ),
        key=lambda option: option["label"],
    )


def _get_protocol_options(hass: HomeAssistant) -> list[SelectOptionDict]:
    """Get available protocols with descriptions. Blocking."""
    discover_custom_protocols(hass)

    options = []
    for name, info in sorted(get_protocol_info().items()):
        label = info["description"] or name
        models = ", ".join(info["supported_models"])
        # SmartIR descriptions already contain the models
        if models and models not in label:
            label = f"{label} ({models})"
        options.append(SelectOptionDict(value=name, label=label))
    return options


async def _async_device_schema(hass: HomeAssistant) -> dict[vol.Marker, Any]:
    """Return the fields choosing protocol and transmitter."""
    schema: dict[vol.Marker, Any] = {
        vol.Required(CONF_PROTOCOL, default=DEFAULT_PROTOCOL): SelectSelector(
            SelectSelectorConfig(
                options=await hass.async_add_executor_job(_get_protocol_options, hass),
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
    }
    if "infrared" in hass.config.components:
        schema[vol.Optional(CONF_INFRARED_ENTITY)] = EntitySelector(
            EntitySelectorConfig(
                domain="infrared",
                exclude_entities=[
                    state.entity_id
                    for state in hass.states.async_all("infrared")
                    if state.attributes.get("device_class") == "receiver"
                ],
            )
        )
    schema[vol.Optional(CONF_REMOTE_ENTITY)] = EntitySelector(
        EntitySelectorConfig(domain="remote", integration="broadlink")
    )
    schema[vol.Optional(CONF_ESPHOME_SERVICE)] = SelectSelector(
        SelectSelectorConfig(
            # Suggests discovered esphome.*send_raw* actions but still accepts
            # free text for setups this heuristic cannot detect.
            options=_get_esphome_raw_targets(hass),
            mode=SelectSelectorMode.DROPDOWN,
            custom_value=True,
        )
    )
    return schema


def _settings_schema(current: dict[str, Any]) -> dict[vol.Marker, Any]:
    """Return the fields shared by the config and the options flow."""
    return {
        vol.Optional(
            CONF_MIN_TEMP, default=current.get(CONF_MIN_TEMP, DEFAULT_MIN_TEMP)
        ): TEMP_SELECTOR,
        vol.Optional(
            CONF_MAX_TEMP, default=current.get(CONF_MAX_TEMP, DEFAULT_MAX_TEMP)
        ): TEMP_SELECTOR,
        vol.Optional(
            CONF_TARGET_TEMP, default=current.get(CONF_TARGET_TEMP, DEFAULT_TARGET_TEMP)
        ): TEMP_SELECTOR,
        vol.Optional(
            CONF_INITIAL_OPERATION_MODE,
            default=current.get(
                CONF_INITIAL_OPERATION_MODE, DEFAULT_INITIAL_OPERATION_MODE
            ),
        ): MODE_SELECTOR,
    }


def _validate_settings(user_input: dict[str, Any]) -> dict[str, str]:
    """Check the temperature range."""
    if user_input[CONF_MIN_TEMP] >= user_input[CONF_MAX_TEMP]:
        return {CONF_MAX_TEMP: "invalid_range"}
    return {}


def _validate_target(hass: HomeAssistant, user_input: dict[str, Any]) -> dict[str, str]:
    """Check that exactly one transmitter is chosen and can emit IR."""
    targets = [key for key in TARGET_KEYS if user_input.get(key)]
    if not targets:
        return {"base": "need_target"}
    if len(targets) > 1:
        return {"base": "multiple_targets"}
    if remote_entity := user_input.get(CONF_REMOTE_ENTITY):
        # remote.send_command only reaches real IR blasters via the Broadlink
        # integration; TV/media remotes (Android TV, Apple TV, ...) silently
        # accept the call but cannot emit IR.
        entry = er.async_get(hass).async_get(remote_entity)
        if entry is None or entry.platform != "broadlink":
            return {CONF_REMOTE_ENTITY: "not_ir_remote"}
    return {}


def _unique_id(data: dict[str, Any]) -> str:
    """Return the unique ID: one entry per transmitter and protocol."""
    target = next(data[key] for key in TARGET_KEYS if data.get(key))
    return f"{target}_{data[CONF_PROTOCOL]}"


class TranscoldConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Transcold IR Climate."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = _validate_target(self.hass, user_input) | _validate_settings(
                user_input
            )
            if not errors:
                await self.async_set_unique_id(_unique_id(user_input))
                self._abort_if_unique_id_configured()
                name = user_input[CONF_NAME].strip() or DEFAULT_NAME
                return self.async_create_entry(
                    title=name, data={**user_input, CONF_NAME: name}
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
                **await _async_device_schema(self.hass),
                **_settings_schema({}),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change protocol or transmitter of an existing device."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = _validate_target(self.hass, user_input)
            if not errors:
                unique_id = _unique_id(user_input)
                if any(
                    other.unique_id == unique_id and other.entry_id != entry.entry_id
                    for other in self._async_current_entries()
                ):
                    return self.async_abort(reason="already_configured")
                kept = {k: v for k, v in entry.data.items() if k not in TARGET_KEYS}
                return self.async_update_reload_and_abort(
                    entry, unique_id=unique_id, data={**kept, **user_input}
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(await _async_device_schema(self.hass)),
                entry.data if user_input is None else user_input,
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Create the options flow."""
        return TranscoldOptionsFlow()


class TranscoldOptionsFlow(OptionsFlowWithReload):
    """Handle options; the entry reloads by itself when they change."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_settings(user_input)
            if not errors:
                return self.async_create_entry(data=user_input)

        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(_settings_schema(current)), user_input
            ),
            errors=errors,
        )
