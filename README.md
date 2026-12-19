# Radiate for Home Assistant

This integration brings [Radiate](https://github.com/jamesagarside/radiate) into Home Assistant. Radiate balances radiators and runs an on/off boiler across a whole house. The integration adds a climate entity for each room, plus sensors, switches and services, all backed by the Radiate server.

The integration is a thin client of the server's API and contains no control logic. Heating carries on if Home Assistant stops.

> **Status:** pre-alpha, like Radiate itself. It's tested with the Home Assistant test harness against a simulated house.

## Before you start

You need:

- Home Assistant 2026.11 or later, with [HACS](https://hacs.xyz/).
- A running Radiate server, 1.0 or later, either the Radiate App in Home Assistant or a standalone server. See [deployment](https://github.com/jamesagarside/radiate/blob/main/docs/deployment.md) in the Radiate repository.

HACS doesn't install the Radiate server. It only installs this integration.

## Install

1. In HACS, open the top-right menu, select **Custom repositories**, add `https://github.com/jamesagarside/radiate-ha` with the type **Integration**, then download **Radiate**.
2. Restart Home Assistant.
3. Add the integration:
   - With the Radiate App: accept the discovered **Radiate** under **Settings** > **Devices & services**.
   - With a standalone server: go to **Settings** > **Devices & services** > **Add integration** > **Radiate**, and enter the server URL, for example `http://192.0.2.20:8099`, plus the token if you set one.

To update, update Radiate in HACS and restart Home Assistant.

If the server starts rejecting the access token, for example because you changed it, Home Assistant asks for the new one under **Settings** > **Devices & services**.

## Entities

The integration polls the server every 30 seconds. The oil and heat sensors only appear once the server has a nozzle rating for the boiler.

For each room Radiate controls:

- A climate entity. Its action is `heating` only while the room takes heat the boiler is delivering, and `idle` while the room waits for a burn (the `calling` attribute says it wants heat). Its mode is the house's heating mode: `auto`, or `off` in the Frost and Off modes. The **Heating mode** select changes it. Setting its target temperature (5 to 28 °C in 0.5 °C steps) creates a setpoint override that ends at the room's next scheduled change and survives a server restart. Its attributes show the opening limit, learning state, latest reason, and the override's setpoint (`override_setpoint`), how it ends (`override_until`) and minutes left (`override_expires_in_min`).
- Sensors: temperature, opening limit, heating gain, loss rate, arrival lag, model confidence and learning state.
- A Stuck valve binary sensor (problem class). It turns on when the room stays cold through burns that warm other rooms, or warms while its valve should be shut. Either way, the valve needs checking.

For each room with an open fire or stove:

- A Fire lit switch. Turn it on when you light the fire, so Radiate closes the room's radiator, leaves the room out of boiler demand and pauses its learning. The server forgets it when it restarts.
- A Fire detected binary sensor, on while Radiate treats the fire as lit, either because of the switch or because the room is warming faster than the radiator explains.

Rooms Radiate can't control, such as a bypass radiator, get a temperature sensor only.

For the house:

- Heating mode (`select.radiate_heating_mode`): **Auto**, **Frost** or **Off**. Choosing an option sets the mode, as `radiate.set_mode` does.
- Hot-water store (`binary_sensor.radiate_hot_water_store`): on while the store relay is on, in a store window or during a boost. The relay enables the store; the boiler's own thermostat decides when it heats.
- Hot-water boost (`binary_sensor.radiate_hot_water_boost`): on while a boost from `radiate.boost_store` runs.
- A Demand mode select (`select.radiate_demand_mode`, unique ID `<house id>_house_demand_mode`) with the options **Eco** and **Comfort**. Eco, the default, runs fewer and longer burns: a room on its own can wait until other rooms need heat too, so they share a burn. Comfort fires the boiler as soon as any room is noticeably cold. The change applies from the server's next tick and survives a restart. Choosing the mode set in the server's configuration file (shown in the `default_mode` attribute) makes the server follow that file again.
- Pooled demand (`sensor.radiate_pooled_demand`, unique ID `<house id>_house_pooled_demand`), a diagnostic sensor in minutes: how long the calling rooms need the radiators at full output between them.
- Boiler state, boiler firing, starts in the last hour, predicted burn and outdoor temperature.
- Short-cycle extra off time, in minutes. Radiate adds this to the minimum off time for 24 hours after it sees short-cycling. Attributes give the hours left and the effective minimum off.
- Burner hours today and starts today (how often Radiate called for heat), plus oil used today (litres) and heat delivered today (kWh) when the server has a nozzle rating. They reset at local midnight and cover heating only. Where Radiate can't meter the burner they count relay time, so litres and kWh are an upper bound.
- Hot-water burner hours today (measured) and Hot-water oil used today (estimate), where Radiate meters the burner. Total oil used today (estimate) adds heating and hot water. It needs Radiate 1.3 or later.
- Heating burner and Hot-water burner (`binary_sensor.radiate_heating_burner`, `binary_sensor.radiate_hot_water_burner`), where Radiate meters the burner: on while the burner is lit for that circuit. Boiler firing stays on for the whole of Radiate's call for heat, while the boiler's own thermostat turns the burner off and on inside it.
- Burner starts today (measured) (`sensor.radiate_burner_starts_today_measured`): how often the burner itself lit, for heating or hot water. Attributes split it by circuit, and give the starts in the last hour, the most in any hour, and how many were relights inside one call for heat. It needs Radiate 1.3 or later and burner metering.
- Relay unread today (`sensor.radiate_relay_unread_today`), diagnostic, in minutes: how long Radiate ran but couldn't read the boiler relay or its power. Burner time in those minutes isn't counted. The `unseen_min` attribute is how long Radiate wasn't running. `no_heat_min` is the relay time Radiate left out of the oil because its no-heat alert was up, so if the radiators were hot, the alert was wrong and the oil is too low. `partial` is true when the day's totals miss too much to compare. It needs Radiate 1.3 or later.
- Burner metering problem (`binary_sensor.radiate_burner_metering_problem`, problem class): on while Radiate has an alert about metering, with the alerts in the `messages` attribute. It needs Radiate 1.3 or later.
- Balance score for yesterday, 0 to 100. It's higher when rooms reached their setpoints closer together.
- Alerts: the number of current alerts, with each one's code, message and room in the `alerts` attribute.

For each person in the server's household (the `household` section of the house file, or the household set up in Radiate's web UI):

- An away binary sensor, for example `binary_sensor.radiate_early_riser_away`. It's on while Radiate counts the person as away, and Home Assistant shows it as Away or Home. Its attributes give the `person` entity linked to them (`person_entity`), the reason (`away_until` or `presence`), when they're due back (`away_until`), the presence Radiate last had (`presence`, `presence_since`) whether it has gone stale (`presence_stale`), and why Radiate counts a not home as home, if it does (`presence_why`).

### Statistics for the daily sensors

The sensors that count up through the day and reset at midnight have the state class `total`, with `last_reset` at midnight. The sum in Home Assistant's long-term statistics matches what Radiate counted, with these limits:

- If Radiate restarts from a save that is a few minutes old, the hour can show a small negative change. The total is still right.
- What was counted between Home Assistant's last reading and midnight is added just after midnight, or when the connection comes back after an outage.
- An outage that spans more than one midnight loses the end of its first day, and any whole days before the last one. Radiate reports only its last finished day.

### Presence

To let Home Assistant presence drive away, link each Radiate person to a `person` entity. You can do it in two places:

- In Radiate's web UI: **Home Assistant person** on the People step of the household setup. The integration tells Radiate which `person` entities Home Assistant has when it starts and every 15 minutes, so the setup can list them.
- In Home Assistant: go to **Settings** > **Devices & services** > **Radiate** > **Configure**.

A link in the integration's options takes priority. Leave a person empty there to use the link from Radiate's setup. The integration checks Radiate's people every 15 minutes and reloads when they or their links change.

The integration reports each linked person's state to the server when it changes, and again every 15 minutes so the server knows Home Assistant is still reporting. `home` counts as home and any other state, such as `not_home` or a zone name, counts as not home. `unknown` and `unavailable` aren't reported, so they never make anyone away. The server decides when not home counts as away, after its presence delay. Each report also says when the person's device trackers last reported, what kind they are (GPS, router or Bluetooth) and the phone's battery, where Home Assistant knows. A phone with a flat battery keeps its person at not home, so the server uses this to count a not home whose trackers have gone quiet as home, and to wait longer before a router or Bluetooth tracker counts as away. If you remove a person's link, the integration tells the server to forget that person's presence.

## Outdoor temperature

Radiate uses the outdoor temperature to work out heat loss and to compare like with like in its savings report. If you don't have a Zigbee outdoor sensor, Home Assistant can send it one:

1. Go to **Settings** > **Devices & services** > **Radiate** > **Configure**, and pick an entity under **Outdoor temperature**: a weather entity, such as `weather.forecast_home` from the Met.no integration, or a temperature sensor outside. It's empty by default, so nothing is sent.
2. In Radiate's house file, set `house.outdoor_source` to `home_assistant`, or to `both` to prefer a Zigbee sensor and fall back to Home Assistant. See [configuration](https://github.com/jamesagarside/radiate/blob/main/docs/configuration.md#house).

```yaml
house:
  outdoor_source: home_assistant
```

For a weather entity the integration reads its `temperature` attribute, and for a sensor its state, converted to °C. It sends the reading when it changes and again every 15 minutes, and a repeat counts as a new reading, so a steady temperature doesn't go stale. `unknown` and `unavailable` aren't sent. Use an entity that becomes unavailable when its sensor stops. If it keeps its last value instead, the integration stops counting repeats as new once the entity hasn't reported for 12 hours. Radiate ignores a reading older than `house.outdoor_stale_after_min` (3 hours by default) and then assumes 5 °C, as it does with no outdoor sensor, and shows the alert `outdoor.stale`. If you clear the entity, the integration tells Radiate to forget its last reading.

The Outdoor temperature sensor (`sensor.radiate_outdoor_temperature`) shows the temperature Radiate is using, whichever source it came from.

## Oil tank

If Home Assistant has a sensor for the oil left in your tank, Radiate 1.1 or later can use it. Go to **Settings** > **Devices & services** > **Radiate** > **Configure**, and pick it under **Oil tank level**. It's empty by default, so nothing is sent. The sensor needs a volume device class; any volume unit is converted to litres.

The integration sends the level when it changes and again every 15 minutes, and a repeat of the same level counts as a new reading. `unknown` and `unavailable` aren't sent, so use a sensor that becomes unavailable when its sender stops. For an MQTT sensor, set `expire_after`. If it keeps its last value instead, the integration stops counting repeats as new once the entity hasn't reported for 21 days. Radiate 1.3 notices sooner: it marks the level stale when it hasn't changed for longer than your oil use allows, about 6 days at 7.6 litres a day with a sender that shows whole centimetres. Radiate only takes live readings: it never reads the sensor's history, so there is no tank history from before you picked it.

These sensors appear once you pick an entity. Those marked 1.3 need Radiate 1.3 or later.

| Sensor | What it shows |
|---|---|
| Oil left (`sensor.radiate_oil_left`) | Litres, worked out from the last 24 hours of readings, so one wild reading doesn't move it. Attributes give the latest reading, how many readings there are and how many were noisy, and `measured_since` |
| Oil used per day (measured) (`sensor.radiate_oil_used_per_day_measured`), 1.3 | Litres a day from the fall in tank level, whatever uses the oil. `low` and `high` give the range, which narrows with more days. `status` is `waiting`, `provisional` or `measured`. `trend` is `up` or `down` when the last days differ from the last 28, and `carried` is true while the rate comes from earlier days |
| Boiler oil per day (estimate) (`sensor.radiate_boiler_oil_per_day_estimate`), 1.3 | The boiler's part of that, from its metered burner hours and the burn rate |
| Other oil per day (estimate) (`sensor.radiate_other_oil_per_day_estimate`), 1.3 | The rest: another appliance on the same tank, or a leak. `recent` and `usual` compare the last week or two with the weeks before. Only while no appliance is named in Radiate: a named one has [its own sensors](#range-cooker-and-oil-costs) |
| Days of oil left (`sensor.radiate_days_of_oil_left`) | Oil left divided by oil used per day. `use_rate` is `measured` when it comes from the tank. Until the tank has fallen far enough it comes from the boiler's burner hours, and `use_rate` is `learned` or `nozzle`. With another appliance named, `use_rate` is `expected` until then: the boiler's use plus the appliance's usual or rated use. It's unknown if Radiate has neither |
| Days of oil left, low and high (estimate) (`sensor.radiate_days_of_oil_left_low_estimate`, `sensor.radiate_days_of_oil_left_high_estimate`), 1.3 | The same at the highest and lowest use a day. In the first days with an appliance named that has no rated use, only the high one has a value, from the boiler's use alone |
| Burn rate (`sensor.radiate_burn_rate`), diagnostic | Litres per hour the burner burns, learned from the tank. Unknown until Radiate has at least 21 days of readings and enough of a fall. `ratio` compares it with the nozzle rating |
| Burn rate status (`sensor.radiate_burn_rate_status`), diagnostic | Waiting, learning, learned, or doesn't match the tank |
| Last oil refill (`sensor.radiate_last_oil_refill`) | When Radiate last saw the level jump up, with the litres added |

The Oil tank reading stale binary sensor (`binary_sensor.radiate_oil_tank_reading_stale`, problem class) turns on when Radiate has had no reading it could use for 6 hours, or the level has stopped changing, or Radiate can't work out the oil figures, and is unknown until there is a level. Oil left keeps its last value meanwhile, and days of oil left count down.

If the tank falls faster than the boiler and any appliance you've named explain, Radiate raises an alert. If you know another appliance uses the tank, name it in Radiate under **Settings** > **Oil tank**. If not, check for a leak. Radiate also alerts you when there has been no reading for a day or the level has stopped changing. If it can't work out the oil figures, it raises an alert with the last known level, and keeps that level and any other oil alerts until it can.

Radiate never changes how the heating runs because of the tank level, and it counts litres from `boiler.nozzle_lph`, not the learned burn rate. If you agree with the learned rate, set `boiler.nozzle_lph` in Radiate to match. It can come out high if another appliance on the tank also uses more oil in cold weather, so check it against the boiler's service sheet first.

## Range cooker and oil costs

Radiate 1.3 and later can share the oil between the boiler and other appliances on the same tank, such as a range cooker, and work out what each costs. Name the appliance in Radiate under **Settings** > **Oil tank**. Its entities then appear in Home Assistant without a reload, and take their names from it. The entity IDs here are for an appliance named "Range cooker"; one named "Workshop stove" gets `switch.radiate_workshop_stove`, and so on. If you rename it in Radiate's settings, the names of the entities follow and their IDs stay. If Radiate reads it from the house file, give the appliance an `id` there before you rename it. Without one, the new name makes a new ID, so Home Assistant adds new entities and leaves the old ones unavailable.

The Range cooker switch (`switch.radiate_range_cooker`) tells Radiate whether the appliance is on. It doesn't turn the appliance itself on or off. Switch it when you light or turn off the range cooker, so Radiate knows whether to expect the oil use.

| Sensor | What it shows |
|---|---|
| Range cooker oil per day (estimate) (`sensor.radiate_range_cooker_oil_per_day_estimate`) | Litres a day, with the range in `low` and `high`. `basis` is `measured` from the tank, `learned` from its usual use, or `rated` from the figure you gave Radiate. `usual` and `rated` give those two figures |
| Range cooker heat today (estimate) (`sensor.radiate_range_cooker_heat_today_estimate`) | kWh of heat from the oil it burned, at the `efficiency` set in Radiate |
| Range cooker cost, today and this month (estimate) (`sensor.radiate_range_cooker_cost_today_estimate`, `sensor.radiate_range_cooker_cost_this_month_estimate`) | What its oil cost, with the litres in `litres` |
| Boiler cost, today and this month (estimate) (`sensor.radiate_boiler_cost_today_estimate`, `sensor.radiate_boiler_cost_this_month_estimate`) | The same for the boiler. `heating` and `hot_water` split the cost |
| Oil cost, today and this month (estimate) (`sensor.radiate_oil_cost_today_estimate`, `sensor.radiate_oil_cost_this_month_estimate`) | Everything the tank lost: the boiler, the appliances and any `unexplained` part, which has its cost in that attribute. `days_missing` on the monthly one counts days Radiate has no figures for |
| Days of oil left, boiler only (estimate) (`sensor.radiate_days_of_oil_left_boiler_only_estimate`) | How long the oil would last with the appliances off |

The cost sensors appear once Radiate has an oil price. Set one in Radiate's settings, or keep it in Home Assistant: create a number helper holding the price of one litre in your Home Assistant currency (1.08 for 108p), and pick it under **Oil price per litre** in the integration's **Configure** dialog. The integration sends it when it changes and every 15 minutes, and Radiate uses it instead of its own. If the helper has no usable price (`unknown`, `unavailable`, zero or not a number), or you clear the option, Radiate goes back to the price in its settings. It also does that when the integration hasn't sent a price for a day. The price must be in whole currency units: Radiate warns you about one that looks like pence or cents.

Daily costs start again at local midnight and monthly ones on the 1st. A monthly cost can go down a little, because Radiate corrects earlier days as the tank level shows more about them. When a month ends, its closing total goes into the statistics before the new month starts, so they're right even if Home Assistant or Radiate was off at the time. Radiate only reports the last closed month. So if Home Assistant is off over the end of two months or more, the statistics miss what was used in the month it went off, after its last reading, and any whole months before the last one. From 30 November to 5 January they lose the end of 30 November and keep December.

If the clock of the Radiate server goes back to an earlier day or month, or is more than a day ahead, the daily or monthly sensors are unknown until it's right again, so nothing is counted twice. If you change the currency during a month, the month's costs start again from that day, and closing totals in the old currency are left out.

## Radiate panel

The integration can add Radiate's web UI to Home Assistant's sidebar. With Home Assistant sign-in turned on in Radiate, everyone who opens the panel is signed in to Radiate as their Home Assistant user, with no Radiate password. Home Assistant admins become Radiate admins and everyone else household, unless Radiate's `auth.home_assistant` settings say otherwise. This needs Radiate 1.2 or later ([ADR-0009](https://github.com/jamesagarside/radiate/blob/main/docs/adr/0009-home-assistant-sign-in-ticket.md)).

1. In Radiate's config, set `RADIATE_TOKEN`, `auth.public_url`, and `auth.home_assistant.url` to your Home Assistant address. See [configuration](https://github.com/jamesagarside/radiate/blob/main/docs/configuration.md#auth). Keep `auth.local` on and at least one local admin, so you can still sign in when Home Assistant is down.
2. Set up this integration with the same access token.
3. Go to **Settings** > **Devices & services** > **Radiate** > **Configure**. Enter **Radiate public address**, exactly as in `auth.public_url`, and turn on **Show Radiate in the sidebar**.

```yaml
auth:
  enabled: true
  public_url: https://radiate.example.org
  local: true
  home_assistant:
    url: https://hass.example.org
```

How it works: when Radiate's login page opens inside the panel, it asks the panel for a sign-in ticket. The panel gets one from the integration over Home Assistant's websocket (`radiate/ticket`) and passes it to the page, which exchanges it for a Radiate session. A ticket names the Home Assistant user on that connection, whether they're an admin, and the Radiate it's for. It's valid for 60 seconds and works once. It's signed with a key derived from the access token, so Radiate can check it without ever calling Home Assistant. The integration never logs tickets or the token.

Radiate and Home Assistant must be on the same site, such as `radiate.example.org` and `hass.example.org`, or Radiate's session cookie isn't sent inside the panel. If Home Assistant is served over HTTPS, Radiate must be too, or the browser blocks the frame. If no ticket arrives, Radiate's login page shows its usual sign-in methods after 5 seconds.

Home Assistant's own websocket debug log (`homeassistant.components.websocket_api`, off by default) records every message it sends, tickets included. A ticket in that log is already used or expired within a minute, but leave that debug log off on a shared system.

## Services

- `radiate.boost_store`: `minutes`, 0 to 180, default 60.
- `radiate.set_mode`: `auto`, `frost` or `off`.
- `radiate.set_override`: target one or more Radiate climate entities with a `temperature`. By default the override ends at the room's next scheduled change. Set `duration_min` (1 to 10080) to hold it for that long, or `until: cleared` to hold it until you clear it.
- `radiate.clear_override`: returns the targeted rooms to their schedules.
- `radiate.set_away`: `person` (a Radiate person ID, or their linked `person` entity) and `until` (a date and time). The person counts as away until then, and Radiate warms their rooms in time for their return.
- `radiate.clear_away`: `person`. Counts them as home again.

The services are there as soon as the integration is set up. If Home Assistant isn't connected to the server, calling one returns an error.

## Report a problem

Go to **Settings** > **Devices & services** > **Radiate**, select **Download diagnostics** from the menu, and attach the file to your [issue](https://github.com/jamesagarside/radiate-ha/issues). It holds the integration's settings and what the server last reported. The access token, addresses, people and household are left out, and so are the MQTT topics of writes that a dry run held back.

Check the file before you post it. It still shows:

- the house ID, the server's version, and your room IDs and names
- the text of alerts and reasons, which can name a device
- the entity IDs of your outdoor temperature and oil tank sensors
- times with your UTC offset, including when people who are away are due back

## Development

The tests use Home Assistant's `pytest-homeassistant` package. `requirements_test.txt` pins the release that matches the Home Assistant version under test. It also pins `home-assistant-frontend` to the version that Home Assistant release uses, because the panel depends on the `frontend` integration. A test fails if Home Assistant reports Radiate for deprecated API usage.

```sh
uv venv --python 3.14
uv pip install -r requirements_test.txt
.venv/bin/pytest
.venv/bin/ruff check custom_components tests
.venv/bin/ruff format --check custom_components tests
```

CI also runs hassfest and HACS validation.

The API contract lives in the Radiate repository: the routes in `radiate.server.app` and section 8.1 of its spec. All server calls go through `RadiateClient` in `api.py`. If a feature needs logic, it belongs in the Radiate server, exposed through the API.

The test fixtures in `tests/fixtures` are real API responses. When the server's API changes, regenerate them from a Radiate checkout and copy them to both repositories:

```sh
python scripts/ha_fixtures.py /path/to/radiate-ha/tests/fixtures
```

Radiate's own tests check that the server still returns every field these fixtures use.

## Licence

[Apache License 2.0](LICENSE). The Radiate server and engine are under the Elastic License 2.0 in their own repository.
