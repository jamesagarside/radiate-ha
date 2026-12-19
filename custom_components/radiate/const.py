"""Constants for the Radiate integration."""

DOMAIN = "radiate"
CONF_URL = "url"
CONF_TOKEN = "token"
DEFAULT_URL = "http://localhost:8099"
SCAN_INTERVAL_S = 30
# A failed fetch is tried once more after this long before the entities go unavailable,
# so a single lost DNS reply or dropped connection doesn't flap them.
FETCH_RETRY_DELAY_S = 2
CONF_PEOPLE = "people"  # options: Radiate person id to person entity id
CONF_OUTDOOR = "outdoor_entity"  # options: weather or temperature sensor entity, or absent
CONF_OIL_TANK = "oil_tank_entity"  # options: tank level sensor entity (volume), or absent
CONF_OIL_PRICE = "oil_price_entity"  # options: number entity, the price of a litre, or absent
# Presence and the outdoor temperature are reported again this often, so the server
# can tell a quiet Home Assistant from a person who is still out (its
# presence_stale_after_min) and keep an outdoor reading that hasn't changed fresh.
PRESENCE_HEARTBEAT_MIN = 15
# options: show Radiate's web UI as a sidebar panel that signs the Home Assistant user
# in to Radiate with a ticket (ADR-0009 in the radiate repo), at Radiate's public
# address, its auth.public_url. That address is also the ticket's audience.
CONF_PANEL = "panel"
CONF_PUBLIC_URL = "public_url"
# Setpoint overrides, as the server's API takes them.
SETPOINT_MIN_C = 5.0
SETPOINT_MAX_C = 28.0
OVERRIDE_UNTIL = ("next_change", "duration", "cleared")
OVERRIDE_MAX_MIN = 7 * 24 * 60
ATTR_UNTIL = "until"
ATTR_DURATION_MIN = "duration_min"
