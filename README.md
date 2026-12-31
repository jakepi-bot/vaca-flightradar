# Flight Radar for Home Assistant / View Assist

A live, touchable aircraft radar for a Home Assistant wall display. It ships as a
Home Assistant custom component plus one dependency-free HTML page. The page can
be embedded in a [View Assist](https://github.com/jlpouffier/view-assist) (VACA)
dashboard as a full-screen page, with a home-view button and automatic return
home when nobody is interacting.

Everything runs inside Home Assistant: the component registers same-origin API
endpoints, so the iframe needs no CORS, no mixed content and no token handling
in the browser. No external server or cloud account is required. An optional
OpenSky API client gives a larger data allowance; without one the built-in
anonymous quotas still work.

## How it works

- `custom_components/flightradar/` registers the HTTP endpoints on Home
  Assistant startup. It proxies aircraft data from adsb.lol and OpenSky, keeps a
  persistent, header-seeded request budget, paces polling so the daily allowance
  lasts, and caches aircraft metadata lookups.
- `www/flightradar/index.html` is the radar page. Copy it to Home Assistant's
  `config/www/flightradar/` folder; Home Assistant serves it at
  `/local/flightradar/index.html`. The dashboard embeds that URL in a raw
  `<iframe>` inside a View Assist `body_template` card.
- The page fetches its radar centre and navigation paths from
  `GET /api/flightradar/config` on boot. The centre comes from the component
  config, or from Home Assistant's own latitude/longitude when the component
  location is not set. No coordinates are baked into the page.
- A watchdog in the component sends the display home if the radar view is open
  but the page has stopped polling (frozen browser, dead tablet, broken iframe).

## Endpoints

All endpoints are unauthenticated same-origin endpoints intended for the
dashboard iframe.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/flightradar/config` | Radar centre (`latitude`, `longitude`) and configured paths (`nav_home_path`, `radar_path`) |
| `GET` | `/api/flightradar/flights?r=25` | Nearby aircraft, quota state and poll interval; optional `&src=adsb.lol` or `&src=opensky` forces a source |
| `GET` | `/api/flightradar/detail?hex=<icao>&cs=<callsign>` | Type, registration, operator, airline and route for one aircraft |
| `POST` | `/api/flightradar/nav` with `{"path": "/view-assist/home"}` | Navigate the View Assist display home (ignored unless the display is currently on the radar view) |
| `POST` | `/api/flightradar/client` | Page layout self-report; logged by Home Assistant for diagnostics |
| `GET` | `/api/flightradar/health` | Planes, source, quota, last client poll, display path and last navigation |

## Prerequisites

- Home Assistant with the default `http` integration and internet access to the
  upstream flight-data services.
- For the dashboard page and navigation: View Assist and its
  `view_assist.navigate` service, plus a View Assist device sensor such as
  `sensor.view_assist_device`. The component uses the sensor's `current_path`
  attribute to guard navigation.
- Optional: OpenSky API OAuth2 client credentials (`opensky_client_id` and
  `opensky_client_secret`). Without them, OpenSky runs anonymously with a
  smaller quota (see [Quota](#quota-and-upstreams)); adsb.lol needs no account.

## Install

1. Copy `custom_components/flightradar/` into your Home Assistant configuration:

   ```text
   <config>/custom_components/flightradar/
     __init__.py
     helpers.py
     manifest.json
   ```

2. Copy the radar page into Home Assistant's `www` folder:

   ```text
   <config>/www/flightradar/index.html
   ```

   It is then served at `/local/flightradar/index.html`.

3. Add a `flightradar:` block to `configuration.yaml`. Every key is optional;
   omitting the block entirely still works using Home Assistant's own location
   and the defaults shown below.

   ```yaml
   flightradar:
     # Radar centre. If both are omitted (or invalid), Home Assistant's own
     # latitude/longitude from Settings -> System -> General are used.
     latitude: 40.7128
     longitude: -74.0060

     # Optional OpenSky OAuth2 client credentials. Anonymous OpenSky still
     # works, with 400 credits/day instead of 4,000.
     opensky_client_id: !secret opensky_client_id
     opensky_client_secret: !secret opensky_client_secret

     # Optional View Assist wiring (these are the defaults).
     device: sensor.view_assist_device
     radar_path: /view-assist/radar
     nav_home_path: /view-assist/home
   ```

   The component is YAML-configured; there is no UI options flow.

4. Restart Home Assistant. The log shows the endpoints being registered and the
   current budget. If you set credentials, keep them in `secrets.yaml` and out
   of version control.

5. Add the radar page to your View Assist dashboard. See
   [docs/view-assist.md](docs/view-assist.md) for the sanitized dashboard YAML:
   the `radar` panel view with a View Assist `body_template` raw iframe card,
   and the home-view pill button using `view_assist.navigate` with
   `revert_timeout: 0`.

### Configuration reference

| Key | Default | Meaning |
|---|---|---|
| `latitude` | Home Assistant latitude | Radar centre latitude (degrees, -90..90). Both latitude and longitude must be valid or both fall back to HA. |
| `longitude` | Home Assistant longitude | Radar centre longitude (degrees, -180..180). |
| `opensky_client_id` | *(none)* | OpenSky OAuth2 client id; enables authenticated quota. |
| `opensky_client_secret` | *(none)* | OpenSky OAuth2 client secret; must be paired with the client id. |
| `device` | `sensor.view_assist_device` | View Assist device sensor entity id used for navigation and the watchdog. |
| `radar_path` | `/view-assist/radar` | View path prefix that counts as "on the radar" for navigation guards and the watchdog. |
| `nav_home_path` | `/view-assist/home` | Path navigated to on idle, Home button and watchdog timeout. |

## Add to View Assist

The dashboard needs two pieces: a panel view named `radar` containing the raw
iframe card, and a small pill button on the home view that navigates to it with
`revert_timeout: 0`. The exact sanitized YAML, placement notes and iframe
pitfalls are in **[docs/view-assist.md](docs/view-assist.md)**.

Do not use Home Assistant's `type: iframe` card for the radar: it forces a
square aspect ratio, so the page is clipped on a wide display. Use a View Assist
`body_template` button card whose `message` custom field returns a raw
`<iframe>` filling the card.

## Behaviour

- Radar canvas: home marker at the centre, range rings (5/10/15/20 mi by zoom),
  N/E/S/W markers, sweep, altitude-coloured aircraft glyphs rotated to track,
  and positions eased between polls.
- Label thinning: every aircraft gets a glyph, but labels are placed
  closest-first and measured against labels already drawn so a busy 100-mile
  scope stays readable; the selected aircraft is always labelled.
- Radius stepper on the left edge, vertically centred: `10 / 15 / 25 / 35 / 50
  / 75 / 100 mi`. `+` zooms in to a smaller radius, `-` zooms out; a zoom
  refetches immediately instead of waiting for the poll gap. The selection is
  remembered in `localStorage`, default 25 mi. The top-right corner is kept
  clear because View Assist draws its own menu button there.
- Tap an aircraft for a detail card: altitude, ground speed in mph, heading,
  vertical rate, distance, bearing, squawk, registration, type, call sign,
  hex, operator, airline and route. Pinch or mouse wheel zooms the view.
- Home button (top-left) calls the navigation endpoint. Any pointer or key
  event resets a 120 s idle timer; at zero the page navigates home, stops
  polling and shows an overlay. Polling also pauses while the page is hidden.
- Watchdog in the component: if the display reports the radar path for 150 s
  with no polling client, the component navigates it home itself.
- Status line shows target count, snapshot age, remaining requests, poll gap,
  active source and any error. `?debug=1` on the page URL draws an alignment
  overlay for checking that the iframe fills the screen.
- Detail lookups are cached per aircraft for 6 hours and throttled to 60 per
  hour.

## Quota and upstreams

| Path | Upstream | Cost |
|---|---|---|
| Radar list (`/flights`) primary | OpenSky `/api/states/all` while it has more than 40 credits left | 1 credit; 400/day anonymous, 4,000/day with a standard OAuth2 client, 8,000/day for feeders |
| Radar list spillover / reserve | adsb.lol `/v2/point` | 1 of 500 requests per rolling 24 h per IP |
| Detail metadata primary | hexdb.io aircraft + adsbdb.com route | free / unmetered |
| Detail metadata fallback | adsb.lol `/v2/hex/<hex>` | 1 of 500/day |

The component seeds its budget from each upstream's rate-limit headers, persists
it in Home Assistant storage (`flightradar.quota`) across restarts, and stretches
the fetch interval as a source's remaining allowance drains. OpenSky carries the
radar map while it has allowance; when it gets low or pacing would make it crawl,
the component switches to adsb.lol, and back when needed. When both sources are
exhausted it stops fetching and serves the last frame. OpenSky's `/states/all`
request is kept inside the 1-credit bounding-box band for the available radii; a
100 mi scope returns roughly 100 aircraft. The status line shows remaining
requests so the budget is visible on the wall. Adding OpenSky client credentials
raises the map allowance from 400 to 4,000 credits/day; adsb.lol needs no
account.

A two-minute look typically costs about 25-30 upstream requests, so the 400/day
anonymous OpenSky allowance supports roughly 15 looks a day before the component
starts leaning on adsb.lol's 500/day budget.

### Attribution

Flight data is provided by [adsb.lol](https://adsb.lol) and
[The OpenSky Network](https://opensky-network.org). Aircraft and route metadata
come from [hexdb.io](https://hexdb.io) and
[adsbdb.com](https://www.adsbdb.com). Observe each upstream's terms of use,
attribution requirements and rate limits; this project is not affiliated with
any of them.

## Privacy

- No analytics, telemetry or author-operated servers are involved. The page
  talks only to your Home Assistant origin.
- Your radar centre is sent to adsb.lol or OpenSky as the point/bbox for each
  aircraft query, and aircraft hex codes or call signs are sent to hexdb.io,
  adsbdb.com and adsb.lol for detail lookups. That is the only data leaving your
  Home Assistant instance.
- The `/api/flightradar/*` endpoints are unauthenticated so the same-origin
  iframe works without tokens. Do not expose Home Assistant directly to the
  public internet without an authenticating reverse proxy or VPN; anyone who can
  reach Home Assistant can read flight data and request the guarded navigation
  endpoint while a display is on the radar view.
- OpenSky credentials, when used, stay in Home Assistant's configuration or
  `secrets.yaml` and are only sent to OpenSky's token endpoint.
- `POST /api/flightradar/client` logs the page's viewport and control geometry
  to the Home Assistant log for layout diagnostics; it contains no personal
  data.

## Testing

From the repository root:

```bash
python3 -m py_compile custom_components/flightradar/__init__.py \
  custom_components/flightradar/helpers.py
python3 -m unittest discover -s tests -v
```

The pure helpers in `custom_components/flightradar/helpers.py` have no Home
Assistant imports, so the unit tests run with the Python standard library only.
If Node.js is installed, the page test also runs `node --check` on the embedded
JavaScript; otherwise that check is skipped.

## License

MIT. See [LICENSE](LICENSE).
