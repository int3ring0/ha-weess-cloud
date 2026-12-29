"""Constants for WEESS Cloud."""

DOMAIN = "weess_cloud"
PLANT_SERVICE = "awe.dm.plant.v1.PlantService"
TELEMETRY_SERVICE = "awe.dm.telemetry.v1.TelemetryService"
USER_SERVICE = "awe.auth.user.v1.UserService"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_PASSWORD_HASH = "password_hash"
CONF_STATION_ID = "station_id"
CONF_HISTORY_START_YEAR = "history_start_year"

# Point name in StationHistorical -> German display name.
HISTORY_POINTS = {
    "epvTotal": "PV-Erzeugung",
    "eloadTotal": "Stromverbrauch",
    "eselfuseTotal": "Eigenverbrauch",
    "eselfsuffTotal": "Eigenversorgung",
    "egridinTotal": "Netzeinspeisung",
    "egridoutTotal": "Netzbezug",
    "eChgTotal": "Batterieladung",
}
