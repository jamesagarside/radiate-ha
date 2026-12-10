"""The Radiate sidebar panel: Radiate's web UI in a frame, signed in with a ticket.

Turned on in the integration's options, with Radiate's public address (its
`auth.public_url`). The panel, `frontend/radiate-panel.js`, hands Radiate's login page
a ticket from `ticket.py` when it asks; see ADR-0009 in the radiate repo.
"""

from __future__ import annotations

from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import CONF_PANEL, CONF_PUBLIC_URL, DOMAIN

PANEL_ELEMENT = "radiate-panel"
STATIC_URL = f"/{DOMAIN}_panel"
_STATIC_REGISTERED = f"{DOMAIN}_panel_static"
_PANELS = f"{DOMAIN}_panels"  # entry_id -> frontend_url_path


async def async_setup_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Add the entry's panel to the sidebar if it is turned on, and remove it on unload."""
    url = entry.options.get(CONF_PUBLIC_URL)
    if not entry.options.get(CONF_PANEL) or not url:
        return
    if not hass.data.get(_STATIC_REGISTERED):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "frontend"), True)]
        )
        hass.data[_STATIC_REGISTERED] = True
    version = (await async_get_integration(hass, DOMAIN)).version

    panels: dict[str, str] = hass.data.setdefault(_PANELS, {})
    path = DOMAIN if DOMAIN not in panels.values() else f"{DOMAIN}-{entry.entry_id.lower()}"
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=path,
        webcomponent_name=PANEL_ELEMENT,
        sidebar_title=entry.title,
        sidebar_icon="mdi:radiator",
        module_url=f"{STATIC_URL}/{PANEL_ELEMENT}.js?v={version}",
        config={"url": url, "entry_id": entry.entry_id},
        require_admin=False,
    )
    panels[entry.entry_id] = path

    def remove() -> None:
        frontend.async_remove_panel(hass, path, warn_if_unknown=False)
        panels.pop(entry.entry_id, None)

    entry.async_on_unload(remove)
