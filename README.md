# WEESS Cloud for Home Assistant

Unofficial, read-only Home Assistant integration for WEESS home storage systems
(e.g. Zugspitze WET10) using the cloud API behind `my.weess.com`. It is not
affiliated with or supported by WEESS. The API is undocumented and may change.

## Features

- **Live power** (polled every 5 minutes): PV, consumption, grid import, grid
  export, battery charge, battery discharge (kW) and battery state of charge (%).
  The direction of grid and battery power comes from the active energy-flow links,
  the unit from each node, as in the portal.
- **Today's energy** (kWh): PV production, consumption, self use, self
  sufficiency, grid feed-in, grid import, battery charging. These are the same
  values the portal overview shows.
- **Long-term statistics**: completed days from a chosen start year are imported
  as external statistics `weess_cloud:station_<id>_<point>` (kWh, one row per
  local day). The import continues where it left off and never counts a day twice.
- The station is found automatically after login. Only a SHA-256 digest of the
  password is stored, the same digest the portal sends.
- Expired tokens are renewed automatically; rejected credentials start Home
  Assistant's re-authentication flow.
- Nothing on the plant is changed: the integration only reads.

## Installation

### HACS

1. Open HACS in Home Assistant and search for **WEESS Cloud**.
2. Download it and restart Home Assistant.

If the search does not find it yet, update the HACS data or add
`https://github.com/int3ring0/ha-weess-cloud` under HACS → ⋮ →
**Custom repositories**, category **Integration**.

### Manual

Copy `custom_components/weess_cloud` to `/config/custom_components/` and restart
Home Assistant.

## Setup

**Settings → Devices & services → Add integration → WEESS Cloud**, then enter
the email and password of your my.weess.com account and the first year to import.
With several stations on one account, you choose the station in a second step.

## Energy dashboard

You can use either the imported statistics or the "today" sensors:

| | Imported statistics `weess_cloud:…` | "… heute" sensors |
|---|---|---|
| History before installation | yes, from the start year | no |
| Resolution | one value per day (booked at 00:00) | hourly |
| Current day | appears the next day | live |

Grid consumption: `…_egridouttotal` / *Netzbezug heute*. Return to grid:
`…_egridintotal` / *Netzeinspeisung heute*. Solar: `…_epvtotal` /
*PV-Erzeugung heute*.

A ready-made dashboard view with live power, today's energy, 24-hour history and
daily/monthly statistics is in [`examples/dashboard_pv_view.yaml`](examples/dashboard_pv_view.yaml)
(replace the placeholder IDs as described at the top of the file).

## Limitations

- The cloud provides **no battery discharge energy** per day, so the battery
  cannot be added to the energy dashboard. Battery discharge *power* is available.
- "Production" in the portal overview includes energy from the battery and can be
  higher than *PV-Erzeugung*, which is pure PV production.
- Values are only as current as the cloud (polling every 5 minutes).
- Entity names are German.

## Development

```bash
python3 -m unittest discover -s tests -v   # aiohttp needed for the client tests
python3 -I scripts/probe.py [YYYY-MM]      # live check of the API mapping
```

`scripts/probe.py` only needs the Python standard library. It reads `WEESS_EMAIL`,
asks for the password without echo and prints the account's stations, the decoded
energy flow, today's portal totals and one month of daily values. It never prints
tokens or credentials. Do not publish request captures or unredacted screenshots.

## License

[MIT](LICENSE)
