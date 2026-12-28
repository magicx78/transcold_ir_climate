"""Helper for importing custom IR protocol modules and SmartIR code sets.

Update-safe locations (survive HACS updates, recommended):
    <config>/transcold_ir/protocols/*.py   - custom protocol classes
    <config>/transcold_ir/codes/*.json     - SmartIR climate code sets

Legacy location (wiped on every HACS update, still scanned):
    <config>/custom_components/transcold_ir_climate/protocols/*.py

A custom protocol must:
1. Inherit from BaseIRProtocol
2. Set class attributes: name, description, supported_models
3. Implement encode() and get_raw_timings() methods
4. Be importable as a Python module

Example custom protocol file: my_ac.py
--------------------------------------
from custom_components.transcold_ir_climate.protocols.base import BaseIRProtocol

class MyACProtocol(BaseIRProtocol):
    name = "my_ac"
    description = "My Custom AC"
    supported_models = ["MyAC Model X"]

    def encode(self, mode, temp, fan, power=True, swing=False, command_format="raw"):
        ...

    def get_raw_timings(self, state):
        return self.encode(**state, command_format="raw")
--------------------------------------
"""

import importlib.util
import inspect
import logging
import threading
from pathlib import Path

from homeassistant.core import HomeAssistant

from ..const import CODES_SUBDIR, CUSTOM_PROTOCOLS_SUBDIR, DATA_DIR
from . import BUILTIN_PROTOCOLS, PROTOCOLS, register_protocol, unregister_protocol
from .base import BaseIRProtocol
from .smartir_codeset import SmartIRCodesetError, make_codeset_protocol

_LOGGER = logging.getLogger(__name__)

# Discovery runs in executor threads, and Home Assistant sets up several config
# entries in parallel: without a lock they change PROTOCOLS under each other.
_REGISTRY_LOCK = threading.RLock()

# Modules that belong to the integration itself (legacy location only)
_OWN_MODULES = ("__init__", "base", "import_helper", "transcold", "smartir_codeset")


class ProtocolImportError(ValueError):
    """Raised when a custom protocol file cannot be used."""


def get_data_dir(hass: HomeAssistant) -> Path:
    """Return the update-safe data directory, creating it if needed."""
    base = Path(hass.config.path(DATA_DIR))
    (base / CODES_SUBDIR).mkdir(parents=True, exist_ok=True)
    (base / CUSTOM_PROTOCOLS_SUBDIR).mkdir(parents=True, exist_ok=True)
    return base


def _load_protocol_module(file_path: Path) -> set[str]:
    """Import one .py file and register the protocol classes it defines.

    Returns the names it registered.
    """
    module_name = file_path.stem
    spec = importlib.util.spec_from_file_location(
        f"custom_components.transcold_ir_climate.protocols.{module_name}",
        file_path,
    )
    if spec is None:
        return set()

    module = importlib.util.module_from_spec(spec)
    # Not loader.exec_module(): that may run a stale __pycache__ entry when a
    # file is replaced twice within a second.
    code = compile(file_path.read_bytes(), str(file_path), "exec")
    exec(code, module.__dict__)  # noqa: S102

    registered: set[str] = set()
    for attr_name in dir(module):
        attr = getattr(module, attr_name)
        if (
            isinstance(attr, type)
            and issubclass(attr, BaseIRProtocol)
            and attr is not BaseIRProtocol
            and not inspect.isabstract(attr)
            and getattr(attr, "name", None)
            and attr.name not in BUILTIN_PROTOCOLS
        ):
            # Remember the origin so a deleted file can be reconciled away
            attr.source_file = file_path.name
            register_protocol(attr.name, attr)
            registered.add(attr.name)
            _LOGGER.debug(
                "Registered custom IR protocol: %s (%s)",
                attr.name,
                getattr(attr, "description", "No description"),
            )
    return registered


def discover_custom_protocols(hass: HomeAssistant) -> None:
    """Discover custom protocols and SmartIR code sets. Blocking - run in executor.

    Reconciles the registry with what is on disk, so protocols whose file was
    deleted disappear without needing a restart.
    """
    with _REGISTRY_LOCK:
        _discover_python_protocols(hass)
        _discover_codesets(hass)


def _discover_python_protocols(hass: HomeAssistant) -> None:
    # Legacy location inside the integration + update-safe location
    legacy = Path(
        hass.config.path("custom_components", "transcold_ir_climate", "protocols")
    )
    data_dir = get_data_dir(hass)
    protocol_dirs = [legacy, data_dir / CUSTOM_PROTOCOLS_SUBDIR]

    found: set[str] = set()
    for base_path in protocol_dirs:
        if not base_path.exists():
            continue
        for file_path in sorted(base_path.glob("*.py")):
            if base_path == legacy and file_path.stem in _OWN_MODULES:
                continue
            try:
                found |= _load_protocol_module(file_path)
            except Exception as err:
                _LOGGER.warning(
                    "Failed to load custom protocol %s: %s", file_path.name, err
                )

    # Drop Python protocols whose source file is gone
    for name in [
        n
        for n, cls in PROTOCOLS.items()
        if n not in BUILTIN_PROTOCOLS
        and not n.startswith("smartir_")
        and getattr(cls, "source_file", None)
    ]:
        if name not in found:
            unregister_protocol(name)


def import_python_protocol(hass: HomeAssistant, file_name: str, content: str) -> list[str]:
    """Store a custom protocol file; return the protocols it provides.

    Blocking - run in executor. A file that does not load or defines no
    protocol is rejected, and a previous version of it is kept.
    """
    target = get_data_dir(hass) / CUSTOM_PROTOCOLS_SUBDIR / file_name
    with _REGISTRY_LOCK:
        previous = target.read_bytes() if target.exists() else None
        target.write_text(content, encoding="utf-8")
        try:
            names = _load_protocol_module(target)
            if not names:
                raise ProtocolImportError(
                    "No complete BaseIRProtocol subclass with a unique 'name' found"
                )
        except Exception as err:
            if previous is None:
                target.unlink()
            else:
                target.write_bytes(previous)
            discover_custom_protocols(hass)
            if isinstance(err, ProtocolImportError):
                raise
            raise ProtocolImportError(f"{type(err).__name__}: {err}") from err
        discover_custom_protocols(hass)
    return sorted(names)


def _discover_codesets(hass: HomeAssistant) -> None:
    """(Re)register all SmartIR code sets."""
    codes_dir = get_data_dir(hass) / CODES_SUBDIR

    found: set[str] = set()
    for file_path in sorted(codes_dir.glob("*.json")):
        try:
            protocol_class = make_codeset_protocol(file_path)
        except (SmartIRCodesetError, ValueError, OSError) as err:
            _LOGGER.warning(
                "Skipping SmartIR code set %s: %s", file_path.name, err
            )
            continue
        register_protocol(protocol_class.name, protocol_class)
        found.add(protocol_class.name)
        _LOGGER.debug(
            "Registered SmartIR code set: %s (%s)",
            protocol_class.name,
            protocol_class.description,
        )

    # Drop registrations whose file disappeared
    for name in [n for n in PROTOCOLS if n.startswith("smartir_")]:
        if name not in found:
            unregister_protocol(name)


def get_protocol_info() -> dict:
    """Get info about all registered protocols."""
    info = {}
    with _REGISTRY_LOCK:
        protocols = list(PROTOCOLS.items())
    for name, protocol_class in protocols:
        try:
            proto = protocol_class()
        except Exception as err:  # one broken custom protocol must not hide the rest
            _LOGGER.warning("Skipping IR protocol %s: %s", name, err)
            continue
        info[name] = {
            "name": proto.name,
            "description": proto.description,
            "supported_models": proto.supported_models,
            "min_temp": proto.min_temp,
            "max_temp": proto.max_temp,
            "supports_swing": proto.supports_swing,
            "hvac_modes": proto.hvac_modes,
            "fan_modes": proto.fan_modes,
            "builtin": name in BUILTIN_PROTOCOLS,
            "source": getattr(proto, "source_file", None),
        }
    return info
