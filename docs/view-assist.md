# Add the radar to View Assist

These snippets are sanitized from the dashboard that ships with the component.
They assume the dashboard `view-assist` and the default View Assist paths:

| Piece | Path / entity |
|---|---|
| Home view | `/view-assist/home` |
| Radar view | `/view-assist/radar` |
| Radar page | `/local/flightradar/index.html` |
| View Assist device sensor | `sensor.view_assist_device` (replace with yours) |

Every value below can be changed, but keep them consistent:

- The dashboard view's `path` (for example `radar`) must match the URL prefix the
  component treats as the radar view (`flightradar.radar_path`, default
  `/view-assist/radar`). Otherwise the `/api/flightradar/nav` guard and the
  watchdog will not consider the display to be on the radar.
- The `device` in the home-view button and in `configuration.yaml` must be the
  same View Assist device sensor entity id.
- The home view's path (`home`) must match `flightradar.nav_home_path`, default
  `/view-assist/home`.

## 1. Component configuration

In `configuration.yaml`:

```yaml
flightradar:
  # Optional: omit both to use Home Assistant's own location.
  # latitude: 40.7128
  # longitude: -74.0060

  # Optional: OpenSky OAuth2 client credentials. Anonymous fallback is 400/day.
  # opensky_client_id: !secret opensky_client_id
  # opensky_client_secret: !secret opensky_client_secret

  device: sensor.view_assist_device
  radar_path: /view-assist/radar
  nav_home_path: /view-assist/home
```

Restart Home Assistant after changing the component or its configuration.

## 2. Dashboard: add the `radar` view

Add this view to the `views:` list of the `view-assist` dashboard. A panel view
named `radar` contains one View Assist `body_template` button card whose
`message` custom field returns a raw `<iframe>` filling the card.

```yaml
- type: panel
  title: Radar
  path: radar
  icon: mdi:radar
  cards:
    - type: custom:button-card
      variables:
        radarversion: "1.0.0"
      template:
        - variable_template
        - body_template
      styles:
        card:
          - background-color: "#05070d"
          - border-width: "0px"
          - border-radius: "0px"
          - padding: "0px"
        custom_fields:
          message:
            - position: absolute
            - inset: "0"
            - width: 100%
            - height: 100%
            - display: block
      custom_fields:
        message: |
          [[[ return `<iframe src='/local/flightradar/index.html?v=1' style='position:absolute;inset:0;width:100%;height:100%;border:0;display:block;background:#05070d'></iframe>` ]]]
```

### Why not `type: iframe`?

Do **not** replace this with Home Assistant's `type: iframe` card. That card
forces a square `aspect_ratio`, so on a wide wall display (for example
1280x800) the page is rendered square and the radar sits low and clipped inside
the card. The View Assist `body_template` card lets the raw `<iframe>` fill
100% of the screen.

The `?v=1` query string is cache busting for the tablet WebView. Bump it after
editing `index.html`; Home Assistant component changes do not need it, but the
page can be cached aggressively.

## 3. Dashboard: add the home-view button pill

Inside the existing big button card on the `home` view, add a `radar` custom
field and its style. The button card is nested under the custom field as a
`card:` config, and it is positioned as a small pill in the upper-left corner.
The top-right corner is left clear for View Assist's own menu button.

Add to the existing card's `custom_fields`:

```yaml
custom_fields:
  radar:
    card:
      type: custom:button-card
      name: Radar
      icon: mdi:radar
      show_icon: true
      show_name: true
      show_state: false
      layout: icon_name
      tap_action:
        action: call-service
        service: view_assist.navigate
        data:
          device: sensor.view_assist_device
          path: /view-assist/radar
          revert_timeout: 0
      hold_action:
        action: none
      styles:
        card:
          - background: "rgba(12,22,44,0.82)"
          - border: "1px solid rgba(120,190,255,0.45)"
          - border-radius: 2.4vh
          - box-shadow: "0 4px 18px rgba(0,0,0,0.45)"
          - padding: 0.4vh 1.6vh
        icon:
          - "--mdc-icon-size": 4.2vh
          - color: "#8fe3ff"
        name:
          - font-size: 2.7vh
          - font-weight: 700
          - color: "#dbe9ff"
          - letter-spacing: 0.08em
        grid:
          - grid-template-columns: auto auto
          - grid-gap: 0.6vh
```

Add to the same card's `styles.custom_fields` (merge with any existing entries,
do not replace the whole mapping unless the card has none):

```yaml
radar:
  - position: absolute
  - top: 1.6vh
  - left: 1.6vh
  - width: 20vh
  - height: 7.4vh
  - z-index: 4
  - pointer-events: auto
  - justify-self: start
  - align-self: start
```

`revert_timeout: 0` is deliberate: View Assist otherwise arms its own 120 s
revert on every navigation, which fights the page's idle timer. With `0`, the
page owns the idle decision and tells the component to navigate home when the
timer reaches zero.

## 4. Verify

1. Restart Home Assistant and open
   `http://<your-ha>:8123/local/flightradar/index.html` directly. The radar
   should centre on your configured location (or Home Assistant's location).
2. Check `GET /api/flightradar/config` and `GET /api/flightradar/health` return
   JSON with your expected latitude/longitude and paths.
3. Open the dashboard, tap **Radar**, and confirm the radar fills the whole
   display. Add `?debug=1` to the iframe URL temporarily if you need to verify
   the page fills the card: it draws a magenta edge frame and red/green centre
   crosshairs.
4. Tap **Home** and confirm the display returns to the home view. Wait two
   minutes without touching anything and confirm it returns home by itself.
5. If you want to test the watchdog, open the radar view and stop the page from
   polling (for example by breaking the iframe URL); after 150 s the component
   should navigate the display home.
