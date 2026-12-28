"""Tests running the integration inside Home Assistant."""

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant import config_entries  # noqa: E402
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import (  # noqa: E402
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import (  # noqa: E402
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.restore_state import RestoredExtraData  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
    async_mock_service,
)

from custom_components.transcold_ir_climate.const import DOMAIN  # noqa: E402
from custom_components.transcold_ir_climate.protocols.smartir_codeset import (  # noqa: E402
    broadlink_b64_to_raw,
)
from custom_components.transcold_ir_climate.protocols.transcold import (  # noqa: E402
    TranscoldProtocol,
)

try:
    from homeassistant.components import infrared
except ImportError:
    infrared = None

PROTO = TranscoldProtocol()
REMOTE = "remote.office_ir"
ENTITY = "climate.klima"
SWING_B64 = f"b64:{PROTO.encode_swing_toggle('broadlink')}"


def b64(mode, temp, fan="auto", power=True):
    """Return the expected remote command."""
    return "b64:" + PROTO.encode(mode, temp, fan, power, command_format="broadlink")


@pytest.fixture(autouse=True)
def _setup(enable_custom_integrations, hass, tmp_path):
    """Load the integration from this repo, with a throwaway data folder."""
    data_dir = tmp_path / "transcold_ir"
    original = hass.config.path

    def path(*parts):
        if parts == ("transcold_ir",):
            return str(data_dir)
        return original(*parts)

    with patch.object(hass.config, "path", path):
        yield data_dir


@pytest.fixture(autouse=True)
def _dependencies(hass):
    """The transmitter integrations themselves are not under test."""
    for component in ("broadlink", "esphome"):
        hass.config.components.add(component)


@pytest.fixture
def calls(hass):
    """Provide a Broadlink remote and record what is sent through it."""
    broadlink = MockConfigEntry(domain="broadlink")
    broadlink.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "remote", "broadlink", "abc", suggested_object_id="office_ir",
        config_entry=broadlink,
    )
    hass.states.async_set(REMOTE, "on")
    return async_mock_service(hass, "remote", "send_command")


def make_entry(hass, options=None, entry_id="e1", **data):
    """Add a config entry as v1.2.2 stored it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        title="Klima ",
        data={
            "name": "Klima ",
            "protocol": "transcold",
            "remote_entity": REMOTE,
            "min_temp": 16.0,
            "max_temp": 30.0,
            "target_temp": 22.0,
            "initial_operation_mode": "off",
            "command_format": "raw",
            **data,
        },
        options=options or {},
    )
    entry.add_to_hass(hass)
    return entry


async def setup(hass, entry):
    """Set up an entry."""
    assert await async_setup_component(hass, "http", {})
    result = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return result


async def call(hass, service, **data):
    """Call a climate service."""
    await hass.services.async_call(
        "climate", service, {"entity_id": ENTITY, **data}, blocking=True
    )


def commands(calls):
    """Return the commands sent so far."""
    return [c.data["command"] for c in calls]


# --- Entity --------------------------------------------------------------------


async def test_setup_without_deprecation_warnings(hass, calls, caplog):
    entry = make_entry(hass)
    assert await setup(hass, entry)
    state = hass.states.get(ENTITY)
    assert state.state == "off"
    assert state.attributes["temperature"] == 22
    assert state.attributes["min_temp"] == 18
    assert state.attributes["target_temp_step"] == 1
    assert state.attributes["friendly_name"] == "Klima"
    assert er.async_get(hass).async_get(ENTITY).unique_id == "e1_climate"
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), "e1")
    assert [d.name for d in devices] == ["Klima"]
    ours = [
        r for r in caplog.records
        if r.levelno >= logging.WARNING
        and DOMAIN in r.getMessage()
        and "not been tested" not in r.getMessage()
    ]
    assert not ours, [r.getMessage() for r in ours]


async def test_commands(hass, calls):
    await setup(hass, make_entry(hass))
    await call(hass, "set_hvac_mode", hvac_mode="heat")
    await call(hass, "set_temperature", temperature=24)
    await call(hass, "set_fan_mode", fan_mode="high")
    await call(hass, "turn_off")
    assert commands(calls) == [
        b64("heat", 22), b64("heat", 24), b64("heat", 24, "high"),
        b64("heat", 24, "high", power=False),
    ]
    # turn_on returns to the last mode instead of the first in the list
    await call(hass, "turn_on")
    assert commands(calls)[-1] == b64("heat", 24, "high")
    assert hass.states.get(ENTITY).state == "heat"


async def test_set_temperature_with_mode(hass, calls):
    await setup(hass, make_entry(hass))
    await call(hass, "set_temperature", temperature=25, hvac_mode="cool")
    assert commands(calls) == [b64("cool", 25)]
    assert hass.states.get(ENTITY).state == "cool"
    # off: remembered, not sent
    await call(hass, "turn_off")
    await call(hass, "set_temperature", temperature=20)
    assert len(calls) == 2
    with pytest.raises(ServiceValidationError):
        await call(hass, "set_temperature", temperature=25, hvac_mode="heat_cool")


async def test_swing_toggle_stays_in_sync(hass, calls):
    await setup(hass, make_entry(hass))
    # Changed while off: sent once after power-on
    await call(hass, "set_swing_mode", swing_mode="on")
    assert not calls
    await call(hass, "set_hvac_mode", hvac_mode="cool")
    assert commands(calls) == [b64("cool", 22), SWING_B64]
    await call(hass, "set_swing_mode", swing_mode="on")
    await call(hass, "set_temperature", temperature=23)
    assert commands(calls)[2:] == [b64("cool", 23)]
    # Back and forth while off cancels out
    await call(hass, "turn_off")
    await call(hass, "set_swing_mode", swing_mode="off")
    await call(hass, "set_swing_mode", swing_mode="on")
    await call(hass, "turn_on")
    assert commands(calls)[-1] == b64("cool", 23)


async def test_failure_leaves_state_untouched(hass, calls):
    await setup(hass, make_entry(hass))
    hass.states.async_set(REMOTE, "off")  # Broadlink would drop the command
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="turned off"):
        await call(hass, "set_hvac_mode", hvac_mode="cool")
    assert not calls
    assert hass.states.get(ENTITY).state == "off"


async def test_not_a_broadlink_remote(hass, calls):
    hass.states.async_set("remote.tv", "on")
    await setup(hass, make_entry(hass, remote_entity="remote.tv"))
    with pytest.raises(HomeAssistantError, match="not a Broadlink"):
        await call(hass, "turn_on")


async def test_availability_follows_remote(hass, calls):
    await setup(hass, make_entry(hass))
    hass.states.async_set(REMOTE, "unavailable")
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "unavailable"
    hass.states.async_set(REMOTE, "on")
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "off"


async def test_state_survives_reload_while_remote_is_offline(hass, calls):
    entry = make_entry(hass)
    await setup(hass, entry)
    await call(hass, "set_temperature", temperature=26, hvac_mode="heat")
    await call(hass, "set_fan_mode", fan_mode="low")
    await call(hass, "set_swing_mode", swing_mode="on")
    before = hass.states.get(ENTITY)
    sent = len(calls)
    # The entity state itself is "unavailable" now, the assumed state is not lost
    hass.states.async_set(REMOTE, "unavailable")
    await hass.async_block_till_done()
    await hass.config_entries.async_reload(entry.entry_id)
    hass.states.async_set(REMOTE, "on")
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY)
    assert state.state == "heat"
    assert state.attributes == before.attributes
    assert len(calls) == sent


async def test_restore_ignores_garbage(hass, calls):
    stored = RestoredExtraData(
        {"hvac_mode": "nope", "temperature": 99, "fan_mode": 5, "swing_mode": None}
    )
    with patch(
        "homeassistant.helpers.restore_state.RestoreEntity.async_get_last_extra_data",
        return_value=stored,
    ):
        await setup(hass, make_entry(hass))
    state = hass.states.get(ENTITY)
    assert state.state == "off"
    assert state.attributes["temperature"] == 30
    assert state.attributes["fan_mode"] == "auto"


async def test_esphome_action(hass):
    sent = async_mock_service(hass, "esphome", "ir_proxy_send_raw")
    await setup(
        hass,
        make_entry(hass, remote_entity=None, esphome_service="esphome.ir_proxy_send_raw"),
    )
    await call(hass, "set_hvac_mode", hvac_mode="cool")
    assert sent[0].data["command"] == PROTO.encode("cool", 22, "auto")


@pytest.mark.skipif(infrared is None, reason="needs Home Assistant 2026.4")
async def test_infrared_entity(hass):
    sent = []

    class Emitter(getattr(infrared, "InfraredEmitterEntity", infrared.InfraredEntity)):
        _attr_name = "Emitter"
        _attr_unique_id = "em"

        async def async_send_command(self, command):
            sent.append((command.modulation, command.get_raw_timings()))

    assert await async_setup_component(hass, "infrared", {})
    await hass.data[infrared.DATA_COMPONENT].async_add_entities([Emitter()])
    await setup(
        hass, make_entry(hass, remote_entity=None, infrared_entity="infrared.emitter")
    )
    await call(hass, "set_hvac_mode", hvac_mode="cool")
    await call(hass, "set_swing_mode", swing_mode="on")
    assert sent == [
        (38000, PROTO.encode("cool", 22, "auto")),
        (38000, PROTO.encode_swing_toggle()),
    ]


# --- Setup / unload ---------------------------------------------------------------


async def test_parallel_setup_reload_and_unload(hass, calls):
    entries = [make_entry(hass, entry_id=f"e{i}") for i in range(4)]
    await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert all(e.state is ConfigEntryState.LOADED for e in entries)
    panels = hass.data["frontend_panels"]
    assert "transcold-ir" in panels
    for entry in entries[1:]:
        await hass.config_entries.async_unload(entry.entry_id)
    assert "transcold-ir" in panels
    routes = len(hass.http.app.router.resources())
    assert await hass.config_entries.async_reload("e0")
    assert "transcold-ir" in panels
    assert len(hass.http.app.router.resources()) == routes
    await hass.config_entries.async_unload("e0")
    assert "transcold-ir" not in panels


async def test_missing_protocol_fails_visibly(hass, calls):
    entry = make_entry(hass, protocol="smartir_gone")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "smartir_gone" in entry.reason
    # The panel is needed to import the file again
    assert "transcold-ir" in hass.data["frontend_panels"]


# --- Config flow --------------------------------------------------------------------

USER_INPUT = {
    "name": " Bad ", "protocol": "transcold", "min_temp": 18, "max_temp": 28,
    "target_temp": 22, "initial_operation_mode": "off",
}


async def test_user_flow(hass, calls):
    async def start():
        return await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

    await async_setup_component(hass, "http", {})
    hass.states.async_set("remote.tv", "on")
    result = await start()
    assert result["type"] is FlowResultType.FORM
    for extra, errors in (
        ({}, {"base": "need_target"}),
        ({"remote_entity": REMOTE, "esphome_service": "x"}, {"base": "multiple_targets"}),
        ({"remote_entity": REMOTE, "max_temp": 18}, {"max_temp": "invalid_range"}),
        ({"remote_entity": "remote.tv"}, {"remote_entity": "not_ir_remote"}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**USER_INPUT, **extra}
        )
        assert result["errors"] == errors
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, "remote_entity": REMOTE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Bad"
    assert result["result"].unique_id == f"{REMOTE}_transcold"
    await hass.async_block_till_done()

    result = await start()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, "remote_entity": REMOTE}
    )
    assert result["reason"] == "already_configured"


async def test_reconfigure(hass, calls):
    entry = make_entry(hass)
    await setup(hass, entry)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    sent = async_mock_service(hass, "esphome", "node_send_raw")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"protocol": "transcold", "esphome_service": "esphome.node_send_raw"},
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert "remote_entity" not in entry.data
    assert entry.data["name"] == "Klima "
    assert entry.unique_id == "esphome.node_send_raw_transcold"
    await call(hass, "set_hvac_mode", hvac_mode="cool")
    assert len(sent) == 1 and not calls


async def test_options_apply_immediately(hass, calls):
    entry = make_entry(hass)
    await setup(hass, entry)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"min_temp": 20, "max_temp": 25, "target_temp": 22, "initial_operation_mode": "off"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).attributes["max_temp"] == 25


# --- Panel API -----------------------------------------------------------------------

CUSTOM = '''
from custom_components.transcold_ir_climate.protocols.base import BaseIRProtocol

class Mine(BaseIRProtocol):
    name = "mine"
    description = "Mine"
    def encode(self, mode, temp, fan, power=True, swing=False, command_format="raw"):
        return [1, -1]
    def get_raw_timings(self, state):
        return [1, -1]
'''


async def test_panel_api(hass, calls, hass_client, _setup):
    await setup(hass, make_entry(hass))
    client = await hass_client()
    url = f"/api/{DOMAIN}"

    async def post(filename, content):
        resp = await client.post(
            f"{url}/codesets", json={"filename": filename, "content": content}
        )
        return resp.status, await resp.json()

    async def protocols():
        return (await (await client.get(f"{url}/protocols")).json())["protocols"]

    devices = (await (await client.get(f"{url}/devices")).json())["devices"]
    assert devices[0]["target"] == REMOTE and devices[0]["loaded"]

    assert (await post("mine.py", CUSTOM))[0] == 200
    assert "mine" in await protocols()

    # Broken files are refused with a reason, the working version stays
    for broken in (
        "def x(:",
        "x = 1",
        CUSTOM.replace("def get_raw_timings", "def other"),
        CUSTOM.replace("[1, -1]", "[1, -1", 1),
    ):
        status, body = await post("mine.py", broken)
        assert status == 400 and body["detail"]
    assert "mine" in await protocols()

    codeset = {
        "manufacturer": "X", "supportedModels": ["Y"],
        "supportedController": "Broadlink", "commandsEncoding": "Base64",
        "operationModes": ["cool"], "fanModes": ["auto"],
        "commands": {"off": b64("cool", 22)[4:], "cool": {"auto": {"22": b64("cool", 22)[4:]}}},
    }
    assert (await post("1.json", json.dumps(codeset)))[0] == 200
    assert "smartir_1" in await protocols()
    assert (await post("2.json", "[]"))[0] == 400
    assert (await post("../../evil.py", CUSTOM.replace('"mine"', '"evil"')))[0] == 200
    assert (Path(_setup) / "protocols" / "evil.py").exists()  # path stripped
    assert (await post(5, "x"))[0] == 400
    assert (await client.post(f"{url}/codesets", json=[1])).status == 400

    # Deleting removes the protocol right away, without a rescan by the panel
    from custom_components.transcold_ir_climate.protocols import PROTOCOLS

    for name in ("mine.py", "evil.py", "1.json"):
        assert (await client.delete(f"{url}/codesets/{name}")).status == 200
    assert set(PROTOCOLS) == {"transcold"}
    assert (await client.delete(f"{url}/codesets/mine.py")).status == 404


async def test_panel_api_is_admin_only(hass, calls, hass_client, hass_admin_user):
    await setup(hass, make_entry(hass))
    hass_admin_user.groups = []
    client = await hass_client()
    for path in ("devices", "protocols", "codesets"):
        assert (await client.get(f"/api/{DOMAIN}/{path}")).status == 401


def test_codeset_decoder_accepts_our_packets():
    assert len(broadlink_b64_to_raw(b64("cool", 22))) == 102
