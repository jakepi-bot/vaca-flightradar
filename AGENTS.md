# AGENTS.md — vaca-flightradar

A live aircraft radar for Home Assistant / View Assist wall displays: a HA
custom component serving same-origin endpoints plus a dependency-free HTML page
in `www/flightradar/index.html`.

**Repo class: Public.** Python 3 (Home Assistant custom component, stdlib
helpers), vanilla HTML/CSS/JS page.

## Commands

```bash
# Unit + release-hygiene tests (stdlib unittest, offline, ~1 s)
python3 -m unittest discover -s tests

# Syntax check
python3 -m py_compile custom_components/flightradar/__init__.py custom_components/flightradar/helpers.py
```

Install: copy `custom_components/flightradar/` into Home Assistant's
`/config/custom_components/` and `www/flightradar/` into `/config/www/`, restart
HA, refresh the View Assist tablet.

## Project structure

- `custom_components/flightradar/__init__.py` — config, HTTP endpoints, data fetching/caching
- `custom_components/flightradar/helpers.py` — pure geometry/parsing helpers (tested)
- `custom_components/flightradar/manifest.json` — domain `flightradar`, version, codeowners
- `www/flightradar/index.html` — single-file radar page (fetches `/api/flightradar/config`)
- `docs/view-assist.md` — View Assist button / `revert_timeout: 0` setup
- `tests/test_helpers.py`, `tests/test_release.py` — 24 tests

## Testing

- `python3 -m unittest discover -s tests` — 24 tests covering home resolution,
  geometry, adsb.lol/OpenSky normalisers, radius/altitude parsing, manifest
  fields, file presence, no literal home coordinates, PII scan, py_compile and
  an optional `node --check` of page scripts.
- No network and no Home Assistant required.

## Conventions

- Radar location resolves from component config (`latitude`/`longitude`), else
  Home Assistant core coordinates — never hard-code a home location.
- Keep page asset paths `/local/flightradar/index.html` and API routes stable
  (`/api/flightradar/config`, data endpoints); the page is served from HA with
  same-origin requests only (no CORS/token handling in JS).
- Provider polling must respect daily budgets for adsb.lol/OpenSky (anonymous
  coins); cache metadata lookups.
- Bump `manifest.json` `version` for behavioural changes; tag `vX.Y.Z` + GitHub
  release (no binary asset).

## Git workflow

- `main` is the source of truth; check `git status --short` and
  `git log @{u}..HEAD`; never force-push `main`. Release identity:
  `jakepi-bot <jakepi-bot@users.noreply.github.com>`.

## Boundaries

- ✅ Always: run the test suite after helper/parser or manifest changes; keep
  `helpers.py` pure (no HA imports) so tests stay offline.
- ⚠️ Ask first: changing API paths or response shapes, manifest metadata,
  polling cadence/budget constants, or adding third-party JS/CSS dependencies.
- 🚫 Never: commit home coordinates, HA tokens, personal hostnames/IPs, or
  personal data; never make the page depend on CDNs or external scripts.

## Gotchas

- Home Assistant may cache module bytecode; restart HA after replacing files.
- `GET /api/flightradar/config` is how the page discovers location/settings —
  if it fails the page has no coordinates to draw (`HOME_LAT=null`).
- `test_release.py` deliberately fails if literal coordinates creep back into
  the page.
