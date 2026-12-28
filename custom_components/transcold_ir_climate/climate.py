"""Climate platform for Transcold IR Climate integration."""

from dataclasses import asdict, dataclass, replace
import logging
from types import ModuleType
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    SWING_OFF,
    SWING_ON,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_NAME,
    STATE_OFF,
    STATE_UNAVAILABLE,
    UnitOfTemperature,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.importlib import async_import_module
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from .const import (
    COMMAND_FORMAT_BROADLINK,
    COMMAND_FORMAT_RAW,
    CONF_COMMAND_FORMAT,
    CONF_ESPHOME_SERVICE,
    CONF_INFRARED_ENTITY,
    CONF_INITIAL_OPERATION_MODE,
    CONF_MAX_TEMP,
    CONF_MIN_TEMP,
    CONF_REMOTE_ENTITY,
    CONF_TARGET_TEMP,
    DEFAULT_COMMAND_FORMAT,
    DEFAULT_INITIAL_OPERATION_MODE,
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_TEMP,
    DEFAULT_NAME,
    DEFAULT_TARGET_TEMP,
    DOMAIN,
)
from .protocols.base import BaseIRProtocol

_LOGGER = logging.getLogger(__name__)

# One IR transmission at a time per device
PARALLEL_UPDATES = 1

# Home Assistant 2026.11 renamed the temperature members to native_*; the old
# names stop working in 2027.11.
_HAS_NATIVE_TEMPERATURE = hasattr(ClimateEntity, "native_target_temperature")
_TARGET_TEMPERATURE_ATTR = (
    "_attr_native_target_temperature"
    if _HAS_NATIVE_TEMPERATURE
    else "_attr_target_temperature"
)

# Protocol vocabulary -> Home Assistant
HVAC_MODES = {
    "cool": HVACMode.COOL,
    "heat": HVACMode.HEAT,
    "dry": HVACMode.DRY,
    "fan_only": HVACMode.FAN_ONLY,
    "auto": HVACMode.AUTO,
}
FAN_MODES = {
    "auto": FAN_AUTO,
    "low": FAN_LOW,
    "medium": FAN_MEDIUM,
    "high": FAN_HIGH,
}
HA_TO_PROTOCOL_MODE = {ha: proto for proto, ha in HVAC_MODES.items()}
HA_TO_PROTOCOL_FAN = {ha: proto for proto, ha in FAN_MODES.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the climate platform."""
    infrared_sender = None
    if entry.data.get(CONF_INFRARED_ENTITY):
        infrared_sender = await async_import_module(
            hass, f"{__package__}.infrared_sender"
        )
    async_add_entities([IRClimateEntity(entry, infrared_sender)])


@dataclass(frozen=True)
class IRClimateState(ExtraStoredData):
    """Everything the integration assumes about the air conditioner."""

    hvac_mode: str
    temperature: int
    fan_mode: str | None
    swing_mode: str
    # Mode to return to on climate.turn_on
    last_on_mode: str
    # Swing was changed while the unit was off: toggle still has to be sent
    swing_pending: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return the data to store."""
        return asdict(self)

    @property
    def is_on(self) -> bool:
        """Return whether the unit is assumed to be running."""
        return self.hvac_mode != HVACMode.OFF


class IRClimateEntity(ClimateEntity, RestoreEntity):
    """Representation of an IR Climate device."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    # IR is one-way: HA can never verify the real device state.
    _attr_assumed_state = True
    # The protocols only know whole degrees
    _attr_target_temperature_step = 1
    if _HAS_NATIVE_TEMPERATURE:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(
        self, entry: ConfigEntry, infrared_sender: ModuleType | None = None
    ) -> None:
        """Initialize the climate device."""
        config = {**entry.data, **entry.options}
        protocol: BaseIRProtocol = entry.runtime_data
        self._protocol = protocol
        self._infrared_sender = infrared_sender
        self._infrared_entity: str | None = entry.data.get(CONF_INFRARED_ENTITY)
        self._remote_entity: str | None = entry.data.get(CONF_REMOTE_ENTITY)
        self._esphome_service: str | None = entry.data.get(CONF_ESPHOME_SERVICE)
        if self._esphome_service:
            # Entries from before 1.3 may have both; ESPHome always took priority
            self._remote_entity = None
        self._command_format = config.get(CONF_COMMAND_FORMAT, DEFAULT_COMMAND_FORMAT)

        self._attr_unique_id = f"{entry.entry_id}_climate"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=config.get(CONF_NAME, DEFAULT_NAME).strip(),
            manufacturer="IR",
            model=protocol.description or protocol.name,
        )

        # The configured range can only narrow what the protocol supports
        min_temp = int(config.get(CONF_MIN_TEMP, DEFAULT_MIN_TEMP))
        max_temp = int(config.get(CONF_MAX_TEMP, DEFAULT_MAX_TEMP))
        self._attr_min_temp = max(min_temp, protocol.min_temp)
        self._attr_max_temp = min(max_temp, protocol.max_temp)
        if self._attr_min_temp > self._attr_max_temp:
            self._attr_min_temp = protocol.min_temp
            self._attr_max_temp = protocol.max_temp

        on_modes = [HVAC_MODES[m] for m in protocol.hvac_modes if m in HVAC_MODES]
        self._attr_hvac_modes = [HVACMode.OFF, *on_modes]
        self._attr_supported_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )

        fan_modes = [FAN_MODES[f] for f in protocol.fan_modes if f in FAN_MODES]
        fan_mode = None
        if fan_modes:
            self._attr_fan_modes = fan_modes
            self._attr_supported_features |= ClimateEntityFeature.FAN_MODE
            fan_mode = FAN_MODES.get(protocol.default_fan)
            if fan_mode not in fan_modes:
                fan_mode = fan_modes[0]

        if protocol.supports_swing:
            self._attr_swing_modes = [SWING_OFF, SWING_ON]
            self._attr_supported_features |= ClimateEntityFeature.SWING_MODE

        # Only used until there is a restored state
        initial_mode = HVAC_MODES.get(
            config.get(CONF_INITIAL_OPERATION_MODE, DEFAULT_INITIAL_OPERATION_MODE)
        )
        if initial_mode not in on_modes:
            initial_mode = HVACMode.OFF
        self._set_state(
            IRClimateState(
                hvac_mode=initial_mode,
                temperature=self._clamp(
                    config.get(CONF_TARGET_TEMP, DEFAULT_TARGET_TEMP)
                ),
                fan_mode=fan_mode,
                swing_mode=SWING_OFF,
                last_on_mode=(
                    initial_mode
                    if initial_mode != HVACMode.OFF
                    else next(iter(on_modes), HVACMode.OFF)
                ),
            )
        )

    @callback
    def _set_state(self, state: IRClimateState) -> None:
        """Take over a new assumed state."""
        self._state = state
        self._attr_hvac_mode = HVACMode(state.hvac_mode)
        self._attr_fan_mode = state.fan_mode
        self._attr_swing_mode = state.swing_mode
        setattr(self, _TARGET_TEMPERATURE_ATTR, state.temperature)

    def _clamp(self, temperature: float) -> int:
        """Round to a whole degree inside the supported range."""
        return int(
            min(max(round(temperature), self._attr_min_temp), self._attr_max_temp)
        )

    # --- Restore + availability ---------------------------------------------

    @property
    def extra_restore_state_data(self) -> IRClimateState:
        """Return the assumed state for storage.

        Stored separately from the entity state, which is "unavailable" when
        the transmitter happens to be offline during shutdown.
        """
        return self._state

    async def async_added_to_hass(self) -> None:
        """Restore the assumed state and follow the transmitter."""
        await super().async_added_to_hass()
        if (stored := await self.async_get_last_extra_data()) is not None:
            self._restore(stored.as_dict())

        if target := self._infrared_entity or self._remote_entity:
            self._attr_available = self._target_available(target)

            @callback
            def _target_changed(_event: Event) -> None:
                available = self._target_available(target)
                if available != self._attr_available:
                    self._attr_available = available
                    self.async_write_ha_state()

            self.async_on_remove(
                async_track_state_change_event(self.hass, [target], _target_changed)
            )

    def _target_available(self, entity_id: str) -> bool:
        state = self.hass.states.get(entity_id)
        return state is not None and state.state != STATE_UNAVAILABLE

    @callback
    def _restore(self, stored: dict[str, Any]) -> None:
        """Restore what is still valid for the configured protocol."""
        changes: dict[str, Any] = {}
        if stored.get("hvac_mode") in self._attr_hvac_modes:
            changes["hvac_mode"] = stored["hvac_mode"]
        if (
            stored.get("last_on_mode") in self._attr_hvac_modes
            and stored["last_on_mode"] != HVACMode.OFF
        ):
            changes["last_on_mode"] = stored["last_on_mode"]
        if isinstance(temperature := stored.get("temperature"), (int, float)):
            changes["temperature"] = self._clamp(temperature)
        if (
            ClimateEntityFeature.FAN_MODE in self._attr_supported_features
            and stored.get("fan_mode") in self._attr_fan_modes
        ):
            changes["fan_mode"] = stored["fan_mode"]
        if (
            ClimateEntityFeature.SWING_MODE in self._attr_supported_features
            and stored.get("swing_mode") in self._attr_swing_modes
        ):
            changes["swing_mode"] = stored["swing_mode"]
            changes["swing_pending"] = stored.get("swing_pending") is True
        self._set_state(replace(self._state, **changes))

    # --- Commands -------------------------------------------------------------

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new target hvac mode."""
        await self._async_apply(self._with_mode(hvac_mode), send=True)

    async def async_turn_on(self) -> None:
        """Turn the unit on in the mode it last ran in."""
        mode = self._state.hvac_mode if self._state.is_on else self._state.last_on_mode
        await self._async_apply(self._with_mode(mode), send=True)

    async def async_turn_off(self) -> None:
        """Turn the unit off."""
        await self._async_apply(self._with_mode(HVACMode.OFF), send=True)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature, optionally together with the mode."""
        state = self._state
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        if hvac_mode is not None:
            # Core validates the mode for set_hvac_mode, but not here
            if hvac_mode not in self._attr_hvac_modes:
                raise ServiceValidationError(
                    f"HVAC mode {hvac_mode} is not supported by {self.entity_id}"
                )
            state = self._with_mode(hvac_mode)
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            state = replace(state, temperature=self._clamp(temperature))
        await self._async_apply(state, send=hvac_mode is not None)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new target fan mode."""
        await self._async_apply(replace(self._state, fan_mode=fan_mode))

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        """Set new target swing mode.

        On Transcold, swing is a stateless toggle: it is sent exactly once per
        change. While the unit is off it cannot be sent, so it is remembered
        and sent after the next power-on.
        """
        if swing_mode == self._state.swing_mode:
            return
        state = replace(self._state, swing_mode=swing_mode)
        toggle = self._encode_swing_toggle()
        if toggle is None:
            # The protocol encodes swing in the regular state instead
            await self._async_apply(state)
            return
        if state.is_on:
            await self._async_transmit(toggle)
        else:
            state = replace(state, swing_pending=not state.swing_pending)
        self._set_state(state)
        self.async_write_ha_state()

    def _with_mode(self, hvac_mode: str) -> IRClimateState:
        """Return the current state with another hvac mode."""
        if hvac_mode == HVACMode.OFF:
            return replace(self._state, hvac_mode=HVACMode.OFF)
        return replace(self._state, hvac_mode=hvac_mode, last_on_mode=hvac_mode)

    async def _async_apply(self, state: IRClimateState, send: bool = False) -> None:
        """Transmit a new state and take it over once that succeeded.

        Changes made while the unit is off are only remembered, unless `send`
        is set. A failed transmission raises and leaves the state untouched,
        so the UI never shows something that was not sent.
        """
        if send or state.is_on:
            await self._async_transmit(self._encode(state))
        self._set_state(state)
        self.async_write_ha_state()

        if state.is_on and state.swing_pending:
            if (toggle := self._encode_swing_toggle()) is not None:
                await self._async_transmit(toggle)
            self._set_state(replace(state, swing_pending=False))

    # --- Encoding + transmission ----------------------------------------------

    @property
    def _wire_format(self) -> str:
        """Return the format the configured transmitter needs."""
        return COMMAND_FORMAT_BROADLINK if self._remote_entity else COMMAND_FORMAT_RAW

    def _encode(self, state: IRClimateState) -> str | list[int]:
        """Encode a state into an IR command."""
        mode = state.hvac_mode if state.is_on else state.last_on_mode
        try:
            return self._protocol.encode(
                mode=HA_TO_PROTOCOL_MODE.get(mode, "cool"),
                temp=state.temperature,
                fan=HA_TO_PROTOCOL_FAN.get(state.fan_mode, "auto"),
                power=state.is_on,
                swing=state.swing_mode == SWING_ON,
                command_format=self._wire_format,
            )
        except Exception as err:
            raise HomeAssistantError(f"Error encoding IR command: {err}") from err

    def _encode_swing_toggle(self) -> str | list[int] | None:
        """Encode the swing toggle; None if the protocol has none."""
        try:
            return self._protocol.encode_swing_toggle(command_format=self._wire_format)
        except Exception as err:
            raise HomeAssistantError(f"Error encoding IR command: {err}") from err

    async def _async_transmit(self, command: str | list[int]) -> None:
        """Send an encoded IR command to the configured transmitter."""
        try:
            if self._infrared_entity:
                await self._infrared_sender.async_send_timings(
                    self.hass, self._infrared_entity, command, self._context
                )
            elif self._remote_entity:
                await self._async_transmit_remote(command)
            else:
                await self._async_transmit_esphome(command)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(f"Error sending IR command: {err}") from err
        _LOGGER.debug("Sent IR command (%s): %s", self._protocol.name, command)

    async def _async_transmit_esphome(self, command: str | list[int]) -> None:
        """Call an ESPHome action with a variable "command" of type int[]."""
        domain, _, service = self._esphome_service.partition(".")
        if not service:
            domain, service = "esphome", self._esphome_service
        await self.hass.services.async_call(
            domain, service, {"command": command}, blocking=True
        )

    async def _async_transmit_remote(self, command: str | list[int]) -> None:
        """Send Base64 through a Broadlink remote entity."""
        registry_entry = er.async_get(self.hass).async_get(self._remote_entity)
        platform = registry_entry.platform if registry_entry else None
        if (
            platform != "broadlink"
            and self._command_format != COMMAND_FORMAT_BROADLINK
        ):
            raise HomeAssistantError(
                f"{self._remote_entity} is not a Broadlink remote and cannot send "
                "IR codes. Choose another transmitter for this device"
            )
        state = self.hass.states.get(self._remote_entity)
        if state is not None and state.state == STATE_OFF:
            # Broadlink only logs a warning and drops the command
            raise HomeAssistantError(
                f"{self._remote_entity} is turned off and would ignore the "
                "command. Turn it on first"
            )
        if not isinstance(command, str):
            raise HomeAssistantError(
                f"Protocol {self._protocol.name} returned no Broadlink command"
            )
        # Without the prefix the payload would be taken for a learned command name
        if not command.startswith("b64:"):
            command = f"b64:{command}"
        await self.hass.services.async_call(
            "remote",
            "send_command",
            {"entity_id": self._remote_entity, "command": command},
            blocking=True,
        )
