"""Constants for the Transcold IR Climate integration."""

DOMAIN = "transcold_ir_climate"
PLATFORMS = ["climate"]

# Config flow keys
CONF_REMOTE_ENTITY = "remote_entity"
CONF_ESPHOME_SERVICE = "esphome_service"
CONF_INFRARED_ENTITY = "infrared_entity"
# Exactly one of these is set per config entry
TARGET_KEYS = (CONF_INFRARED_ENTITY, CONF_REMOTE_ENTITY, CONF_ESPHOME_SERVICE)
CONF_MIN_TEMP = "min_temp"
CONF_MAX_TEMP = "max_temp"
CONF_TARGET_TEMP = "target_temp"
CONF_INITIAL_OPERATION_MODE = "initial_operation_mode"
CONF_COMMAND_FORMAT = "command_format"
CONF_PROTOCOL = "protocol"

# Defaults
DEFAULT_NAME = "IR Klima"
DEFAULT_MIN_TEMP = 16
DEFAULT_MAX_TEMP = 30
DEFAULT_TARGET_TEMP = 22
DEFAULT_INITIAL_OPERATION_MODE = "off"
DEFAULT_COMMAND_FORMAT = "raw"
DEFAULT_PROTOCOL = "transcold"

# Command formats
COMMAND_FORMAT_RAW = "raw"
COMMAND_FORMAT_BROADLINK = "broadlink"

# Update-safe data directory (survives HACS updates, lives in /config)
DATA_DIR = "transcold_ir"
CODES_SUBDIR = "codes"
CUSTOM_PROTOCOLS_SUBDIR = "protocols"

# Sidebar panel
PANEL_URL_PATH = "transcold-ir"
PANEL_COMPONENT_NAME = "transcold-ir-panel"
PANEL_TITLE = "IR Klima"
PANEL_ICON = "mdi:remote"
FRONTEND_STATIC_URL = "/transcold_ir_climate/frontend"
