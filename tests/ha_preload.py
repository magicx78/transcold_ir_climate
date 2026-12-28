"""Early pytest plugin (see pytest.ini) for running against the newest Home Assistant.

pytest-homeassistant-custom-component lags behind Home Assistant releases. This
bridges the two differences that keep 0.13.375 from starting on 2026.12:

- homeassistant must be imported before anything imports httpx
- _clear_logger_overwrites moved into the logger helpers
"""

try:
    import homeassistant  # noqa: F401
    from homeassistant.components import logger
except ImportError:
    pass  # The protocol tests also run without Home Assistant
else:
    if not hasattr(logger, "_clear_logger_overwrites"):
        from homeassistant.components.logger import helpers

        logger._clear_logger_overwrites = helpers._clear_logger_overwrites
