// Radiate's web UI in a Home Assistant sidebar panel (ADR-0009 in the radiate repo).
//
// The panel frames Radiate's public address. When Radiate's login page, inside the
// frame, asks for a sign-in ticket, the panel gets a fresh one for the signed-in Home
// Assistant user from the `radiate/ticket` websocket command and posts it back to the
// frame. Only a request from this panel's own frame, on Radiate's origin, is answered,
// and the reply goes only to Radiate's origin. The ticket is never stored or logged.

class RadiatePanel extends HTMLElement {
  constructor() {
    super();
    this._onMessage = this._onMessage.bind(this);
    this.attachShadow({ mode: "open" });
  }

  set hass(hass) {
    this._hass = hass;
    if (this._menu) this._menu.hass = hass;
  }

  set narrow(narrow) {
    this._narrow = narrow;
    if (this._header) this._header.hidden = !narrow;
    if (this._menu) this._menu.narrow = narrow;
  }

  set panel(panel) {
    this._panel = panel;
    this._render();
  }

  connectedCallback() {
    window.addEventListener("message", this._onMessage);
    this._render();
  }

  disconnectedCallback() {
    window.removeEventListener("message", this._onMessage);
  }

  _render() {
    const config = this._panel && this._panel.config;
    if (!config || !this.isConnected || this._frame) return;
    this._url = config.url;
    this._origin = new URL(config.url).origin;
    this._entryId = config.entry_id;

    const style = document.createElement("style");
    style.textContent = `
      :host { display: flex; flex-direction: column; height: 100vh; }
      header { display: flex; align-items: center; height: var(--header-height, 56px);
        padding: 0 4px; background: var(--app-header-background-color);
        color: var(--app-header-text-color, white);
        border-bottom: var(--app-header-border-bottom, none); }
      header[hidden] { display: none; }
      .title { margin-left: 12px; font-size: 20px; }
      iframe { flex: 1; min-height: 0; width: 100%; border: 0; display: block;
        background: var(--primary-background-color); }
    `;
    this._header = document.createElement("header");
    this._header.hidden = !this._narrow;
    this._menu = document.createElement("ha-menu-button");
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    const title = document.createElement("div");
    title.className = "title";
    title.textContent = this._panel.title || "Radiate";
    this._header.append(this._menu, title);

    this._frame = document.createElement("iframe");
    this._frame.title = "Radiate";
    this._frame.src = this._url;
    this._frame.allow = "fullscreen";
    this.shadowRoot.append(style, this._header, this._frame);
  }

  async _onMessage(event) {
    if (!this._frame || event.source !== this._frame.contentWindow) return;
    if (event.origin !== this._origin) return;
    const data = event.data;
    if (!data || data.type !== "radiate-ticket-request" || data.v !== 1) return;
    let ticket;
    try {
      ({ ticket } = await this._hass.callWS({
        type: "radiate/ticket",
        entry_id: this._entryId,
      }));
    } catch (err) {
      // Radiate's login page shows its other methods after a few seconds.
      console.warn("Radiate: no sign-in ticket:", err && err.message);
      return;
    }
    if (!this._frame || !this._frame.contentWindow) return;
    this._frame.contentWindow.postMessage(
      { type: "radiate-ticket", v: 1, ticket },
      this._origin,
    );
  }
}

if (!customElements.get("radiate-panel")) customElements.define("radiate-panel", RadiatePanel);
