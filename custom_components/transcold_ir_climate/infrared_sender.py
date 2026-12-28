"""Send raw timings through Home Assistant's infrared entities (HA 2026.4+).

Only imported when a config entry uses an infrared entity: older Home
Assistant versions do not ship the infrared integration.
"""

from homeassistant.components.infrared import InfraredCommand, async_send_command
from homeassistant.core import Context, HomeAssistant

CARRIER_FREQUENCY_HZ = 38000


class RawTimingsCommand(InfraredCommand):
    """An IR command that is already encoded as raw timings."""

    def __init__(self, timings: list[int]) -> None:
        """Initialize the command."""
        super().__init__(modulation=CARRIER_FREQUENCY_HZ)
        self._timings = timings

    def get_raw_timings(self) -> list[int]:
        """Return microseconds; positive = mark, negative = space."""
        return self._timings


async def async_send_timings(
    hass: HomeAssistant,
    entity_id: str,
    timings: list[int],
    context: Context | None = None,
) -> None:
    """Transmit raw timings via an infrared emitter entity."""
    await async_send_command(hass, entity_id, RawTimingsCommand(timings), context)
