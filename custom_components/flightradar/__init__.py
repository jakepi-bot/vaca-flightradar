"""Flight radar endpoints for a Home Assistant / View Assist wall display.

Same-origin endpoints so the dashboard iframe needs no CORS, no mixed content
and no token handling:

    GET  /api/flightradar/config         radar centre + navigation paths
    GET  /api/flightradar/flights?r=25   nearby aircraft (quota-aware proxy)
    POST /api/flightradar/nav            {"path": "/view-assist/home"}
    POST /api/flightradar/client         page self-report (layout diagnostics)
    GET  /api/flightradar/health

The radar centre comes from the ``flightradar:`` block in configuration.yaml
(``latitude`` / ``longitude``) and falls back to Home Assistant's own location
when those keys are omitted.

Flight data comes from adsb.lol (500 requests per rolling 24 h per IP) with
OpenSky's API (400 credits/day anonymous, 4,000 authenticated) as a reserve.
The budget is seeded from the upstream rate-limit headers on every response and
persisted, so a Home Assistant restart cannot lose track of it, and stretch the
fetch interval as it shrinks.

A watchdog sends the tablet home when the radar page stops polling (frozen
page, dead tablet, killed browser) so the display never sticks on the radar.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from typing import Any

from aiohttp import ClientTimeout, web

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .helpers import (
    MI_LAT,
    MI_PER_NM,
    first_int,
    mi_lon,
    norm_adsblol,
    norm_opensky,
    parse_radius,
    resolve_home,
)

_LOGGER = logging.getLogger(__name__)

DOMAIN = "flightradar"

DEFAULT_DEVICE = "sensor.view_assist_device"  # View Assist device sensor
DEFAULT_HOME_PATH = "/view-assist/home"
DEFAULT_RADAR_PATH = "/view-assist/radar"

STORE_KEY = "flightradar.quota"
STORE_VERSION = 1

SOURCES = ("adsb.lol", "opensky")
DEFAULT_LIMITS = {"adsb.lol": 500, "opensky": 400}
SWITCH_AT = 40                             # requests left before changing source
DETAIL_TTL_S = 21600                       # cached detail record (static data)
DETAIL_POS_TTL_S = 120                     # adsb.lol fallback freshness
DETAIL_MAX_PER_HOUR = 60                   # hard stop on detail lookups

CONF_LATITUDE = "latitude"
CONF_LONGITUDE = "longitude"
CONF_CLIENT_ID = "opensky_client_id"
CONF_CLIENT_SECRET = "opensky_client_secret"
CONF_NAV_HOME_PATH = "nav_home_path"
CONF_RADAR_PATH = "radar_path"
CONF_DEVICE = "device"
TOKEN_URL = ("https://auth.opensky-network.org/auth/realms/opensky-network"
             "/protocol/openid-connect/token")
OPEN_SKY_LIMIT = {"anonymous": 400.0, "standard": 4000.0, "feeder": 8000.0}

WATCHDOG_IDLE_S = 150
WATCHDOG_MIN_GAP_S = 60
USER_AGENT = "flightradar-ha/1.1"


class _State:
    def __init__(self) -> None:
        self.home_lat: float = 0.0
        self.home_lon: float = 0.0
        self.device: str = DEFAULT_DEVICE
        self.nav_home_path: str = DEFAULT_HOME_PATH
        self.radar_path: str = DEFAULT_RADAR_PATH
        self.planes: list[dict[str, Any]] = []
        self.last_ok = 0.0
        self.last_attempt = 0.0
        self.radius = 25.0          # what the client asked for
        self.fetched_radius = 0.0   # what the cached payload actually covers
        self.error = ""
        self.source = "none"
        self.last_request = 0.0
        self.last_nav = 0.0
        self.seen_radar = 0.0
        self.fetching = False
        self.detail_cache: dict[str, dict[str, Any]] = {}
        self.detail_times: list[float] = []
        self.token: dict[str, Any] = {}
        self.creds: tuple[str, str] | None = None
        self.budget: dict[str, dict[str, float]] = {
            name: {"used": 0.0, "limit": float(DEFAULT_LIMITS[name]), "reset": 0.0}
            for name in SOURCES
        }


STATE = _State()
STORE: Store | None = None


# ── budget ──────────────────────────────────────────────────────────────────
def _remaining(source: str) -> int:
    b = STATE.budget[source]
    return max(0, int(b["limit"] - b["used"]))


def _next_utc_midnight() -> float:
    """Epoch seconds of the next 00:00 UTC, when both upstream windows roll."""
    return (math.floor(time.time() / 86400.0) + 1.0) * 86400.0


def _roll_window(source: str) -> None:
    """Zero a source's counter once its reset moment has passed."""
    b = STATE.budget[source]
    if b["reset"] and time.time() >= b["reset"]:
        b["used"] = 0.0
        b["reset"] = 0.0


def _persist() -> None:
    if STORE is None:
        return
    snapshot = {"budget": {k: dict(v) for k, v in STATE.budget.items()},
                "saved": time.time()}
    STORE.async_delay_save(lambda: snapshot, 20)


def _seed(source: str, remaining: int | None, limit: int | None,
          reset_in: int | None) -> None:
    """Trust the upstream headers over our own arithmetic."""
    b = STATE.budget[source]
    if limit:
        b["limit"] = float(limit)
    if remaining is not None:
        b["used"] = max(b["used"], max(0.0, b["limit"] - float(remaining)))
    if reset_in:
        b["reset"] = time.time() + float(reset_in)


def _pace_gap(source: str, base: int) -> int:
    """Never spend a daily allowance faster than the clock earns it.

    Each source gets a small burst (a few looks' worth) plus a share of what is
    left, growing with the time elapsed in the window. While spending stays
    under that line the radar refreshes at ``base``; once it is ahead of the
    line the interval stretches to what is left over the time remaining, so the
    allowance lasts the rest of the day instead of dying in an hour.
    """
    b = STATE.budget[source]
    if not b["reset"] or b["limit"] <= 0:
        return base
    window = 86400.0
    secs_left = max(1.0, b["reset"] - time.time())
    elapsed = max(0.0, window - secs_left)
    burst = 200.0 if b["limit"] > 500 else 50.0
    allowed = burst + (b["limit"] - burst) * min(1.0, elapsed / window)
    if b["used"] <= allowed:
        return base
    left = max(1.0, b["limit"] - b["used"])
    return max(base, int(round(secs_left / left)))


def _base_gap(source: str) -> int:
    """Fast while the allowance is rich, gentle as it drains (by fraction, not count)."""
    b = STATE.budget[source]
    frac = _remaining(source) / max(1.0, b["limit"])
    if frac > 0.5:
        return 5
    if frac > 0.25:
        return 8
    if frac > 0.10:
        return 15
    if frac > 0.02:
        return 25
    return 40


def _gap() -> int:
    src = _pick_source() or "opensky"
    return _pace_gap(src, _base_gap(src))


def _pick_source(force: str | None = None) -> str | None:
    """Choose the upstream. ``force`` (from ?src=) exercises the reserve on demand."""
    if force in SOURCES:
        return force if _remaining(force) > 0 else None
    ad = _remaining("adsb.lol")
    op = _remaining("opensky")
    # OpenSky carries the map (4,000/day, paced); adsb.lol is spent per detail tap
    if op > SWITCH_AT:
        primary: str | None = "opensky"
    elif ad > 20:
        primary = "adsb.lol"
    elif op > 0:
        primary = "opensky"
    elif ad > 0:
        primary = "adsb.lol"
    else:
        primary = None
    if primary is None:
        return None
    # if pacing would make the primary crawl, use the other one while it has room
    other = "opensky" if primary == "adsb.lol" else "adsb.lol"
    if _remaining(other) > 20:
        if _pace_gap(primary, 5) > 300 and _pace_gap(other, 5) < 120:
            return other
    return primary


def _quota_payload() -> dict[str, Any]:
    reset = STATE.budget["adsb.lol"]["reset"]
    active = STATE.source if STATE.source in STATE.budget else "adsb.lol"
    return {
        "source": active,
        "source_remaining": _remaining(active),
        "source_limit": int(STATE.budget[active]["limit"]),
        "used": int(STATE.budget["adsb.lol"]["used"]),
        "limit": int(STATE.budget["adsb.lol"]["limit"]),
        "remaining": _remaining("adsb.lol"),
        "reset_in_s": int(max(0, reset - time.time())) if reset else None,
        "sources": {name: {"remaining": _remaining(name),
                           "limit": int(STATE.budget[name]["limit"])}
                    for name in SOURCES},
    }


# ── data sources ────────────────────────────────────────────────────────────
async def _opensky_token(hass: HomeAssistant) -> str | None:
    """Client-credentials token, cached until shortly before it expires."""
    if not STATE.creds:
        return None
    now = time.time()
    if STATE.token.get("access_token") and STATE.token.get("expires_at", 0) > now + 60:
        return STATE.token["access_token"]
    client_id, client_secret = STATE.creds
    session = async_get_clientsession(hass)
    form = {
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    }
    try:
        async with session.post(
                TOKEN_URL, data=form, timeout=ClientTimeout(total=20),
                headers={"User-Agent": USER_AGENT}) as resp:
            body = await resp.json(content_type=None)
        if "access_token" not in body:
            raise ValueError(str(body)[:200])
        STATE.token = {
            "access_token": body["access_token"],
            "expires_at": now + float(body.get("expires_in") or 1800),
        }
        _LOGGER.warning("flightradar: OpenSky token refreshed, valid %ss",
                        body.get("expires_in"))
        return STATE.token["access_token"]
    except Exception as exc:                                   # noqa: BLE001
        _LOGGER.warning("flightradar: OpenSky token request failed: %s", exc)
        return None


async def _get(hass: HomeAssistant, url: str,
               extra_headers: dict[str, str] | None = None) -> tuple[Any, dict[str, str]]:
    session = async_get_clientsession(hass)
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    async with session.get(url, timeout=ClientTimeout(total=12),
                           headers=headers) as resp:
        resp.raise_for_status()
        body = await resp.json(content_type=None)
        return body, {k.lower(): v for k, v in resp.headers.items()}


async def _fetch_adsblol(hass: HomeAssistant, radius_mi: float) -> list[dict[str, Any]]:
    nm = max(1, math.ceil(radius_mi / MI_PER_NM))
    url = "https://api.adsb.lol/v2/point/%.6f/%.6f/%d" % (
        STATE.home_lat, STATE.home_lon, nm)
    body, headers = await _get(hass, url)
    STATE.budget["adsb.lol"]["used"] += 1.0
    _seed("adsb.lol", first_int(headers.get("x-ratelimit-remaining")),
          first_int(headers.get("x-ratelimit-limit")),
          first_int(headers.get("x-ratelimit-reset")))
    return [norm_adsblol(a, STATE.home_lat, STATE.home_lon)
            for a in (body.get("ac") or []) if a.get("lat") is not None]


async def _fetch_opensky(hass: HomeAssistant, radius_mi: float) -> list[dict[str, Any]]:
    dlat = radius_mi / MI_LAT
    dlon = radius_mi / mi_lon(STATE.home_lat)
    url = ("https://opensky-network.org/api/states/all?lamin=%.4f&lomin=%.4f"
           "&lamax=%.4f&lomax=%.4f" % (
               STATE.home_lat - dlat, STATE.home_lon - dlon,
               STATE.home_lat + dlat, STATE.home_lon + dlon))
    token = await _opensky_token(hass)
    body, headers = await _get(hass, url,
                               {"Authorization": "Bearer " + token} if token else None)
    STATE.budget["opensky"]["used"] += 1.0
    remaining = first_int(headers.get("x-rate-limit-remaining"))
    limit = first_int(headers.get("x-rate-limit-limit"))
    if limit is None and remaining is not None:
        # no limit header: infer the tier from what is left
        if remaining > OPEN_SKY_LIMIT["standard"]:
            limit = int(OPEN_SKY_LIMIT["feeder"])
        elif token and remaining > OPEN_SKY_LIMIT["anonymous"]:
            limit = int(OPEN_SKY_LIMIT["standard"])
        elif token:
            limit = int(OPEN_SKY_LIMIT["standard"])
        else:
            limit = int(OPEN_SKY_LIMIT["anonymous"])
    _seed("opensky", remaining, limit, None)
    if not STATE.budget["opensky"]["reset"]:
        STATE.budget["opensky"]["reset"] = _next_utc_midnight()
    planes = []
    for s in body.get("states") or []:
        p = norm_opensky(s, STATE.home_lat, STATE.home_lon)
        if p and (p["dst"] is None or p["dst"] <= radius_mi + 1):
            planes.append(p)
    return planes


async def _fetch(hass: HomeAssistant, radius_mi: float,
                 force: str | None = None) -> None:
    source = _pick_source(force)
    if source is None:
        STATE.error = "daily quota used up on both sources"
        _persist()
        return
    STATE.last_attempt = time.time()
    STATE.fetching = True
    try:
        if source == "adsb.lol":
            planes = await _fetch_adsblol(hass, radius_mi)
        else:
            planes = await _fetch_opensky(hass, radius_mi)
        if STATE.source != source:
            _LOGGER.warning(
                "flightradar: source %s -> %s (%d left on adsb.lol, %d on opensky)",
                STATE.source, source, _remaining("adsb.lol"), _remaining("opensky"))
        STATE.planes = planes
        STATE.last_ok = time.time()
        STATE.fetched_radius = radius_mi
        STATE.source = source
        STATE.error = ""
    except Exception as exc:                                   # noqa: BLE001
        STATE.error = "%s: %s" % (type(exc).__name__, exc)
        _LOGGER.warning("flightradar: %s fetch failed: %s", source, exc)
    finally:
        STATE.fetching = False
        _persist()


# ── views ───────────────────────────────────────────────────────────────────
async def _nav(hass: HomeAssistant, path: str) -> None:
    await hass.services.async_call(
        "view_assist", "navigate",
        {"device": STATE.device, "path": path, "revert_timeout": 0},
        blocking=True,
    )
    STATE.last_nav = time.time()
    _LOGGER.info("flightradar: navigated %s to %s", STATE.device, path)


def _safe_path(value: Any, default: str) -> str:
    path = str(value or "").strip()
    if path.startswith("/") and not path.startswith("//"):
        return path
    return default


class ConfigView(HomeAssistantView):
    """Radar centre and navigation paths for the browser page."""

    url = "/api/flightradar/config"
    name = "api:flightradar:config"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        return self.json({
            "latitude": STATE.home_lat,
            "longitude": STATE.home_lon,
            "nav_home_path": STATE.nav_home_path,
            "radar_path": STATE.radar_path,
        })


class FlightsView(HomeAssistantView):
    url = "/api/flightradar/flights"
    name = "api:flightradar:flights"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        radius = parse_radius(request.query.get("r"))
        now = time.time()
        STATE.last_request = now
        STATE.radius = radius
        for name in SOURCES:
            _roll_window(name)
        force = request.query.get("src")
        if force in SOURCES:
            STATE.last_attempt = 0.0
        # a zoom is a user action: refetch now instead of waiting out the poll gap
        zoomed = (abs(radius - STATE.fetched_radius) > 1.0
                  and (now - STATE.last_attempt) >= 2.0)
        if ((now - STATE.last_attempt) >= _gap() or zoomed) and not STATE.fetching:
            asyncio.create_task(_fetch(hass, radius, force))
        age = round(now - STATE.last_ok, 1) if STATE.last_ok else None
        return self.json({
            "ts": int(STATE.last_ok * 1000) or int(now * 1000),
            "radius_mi": STATE.fetched_radius or STATE.radius,
            "requested_radius_mi": STATE.radius,
            "home": [STATE.home_lat, STATE.home_lon],
            "source": STATE.source,
            "error": STATE.error,
            "age_s": age,
            "poll_s": _gap(),
            "quota": _quota_payload(),
            "planes": STATE.planes,
        })


class NavView(HomeAssistantView):
    url = "/api/flightradar/nav"
    name = "api:flightradar:nav"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        try:
            body = await request.json()
        except Exception:                                      # noqa: BLE001
            body = {}
        target = str((body or {}).get("path") or STATE.nav_home_path)
        if not (target.startswith("/view-assist/") or target == STATE.nav_home_path):
            return self.json({"ok": False, "error": "path must be a /view-assist/ view"}, 400)
        # never let this endpoint pull the tablet off a screen that is not the radar
        st = hass.states.get(STATE.device)
        current = ((st.attributes.get("current_path") if st else "") or "")
        if not current.startswith(STATE.radar_path):
            return self.json({"ok": False, "skipped": "tablet is not on the radar",
                              "tablet_path": current})
        try:
            await _nav(hass, target)
        except Exception as exc:                               # noqa: BLE001
            _LOGGER.warning("flightradar: navigate failed: %s", exc)
            return self.json({"ok": False, "error": str(exc)}, 500)
        return self.json({"ok": True, "path": target})


async def _enrich(hass: HomeAssistant, hexid: str, callsign: str) -> dict[str, Any]:
    """Type, registration, operator and route for one aircraft.

    hexdb.io and adsbdb.com are free and unmetered, so they answer first; adsb.lol is
    only touched when they come up empty (one request against its 500/day budget).
    """
    out: dict[str, Any] = {"ok": True, "hex": hexid, "type": "", "type_name": "",
                           "reg": "", "operator": "", "airline": "", "route": "",
                           "source": "", "position": None}
    sources = []
    try:
        body, _ = await _get(hass, "https://hexdb.io/api/v1/aircraft/%s" % hexid)
        if isinstance(body, dict):
            out["type"] = (body.get("ICAOTypeCode") or "").strip()
            out["type_name"] = (body.get("Type") or body.get("Manufacturer") or "").strip()
            out["reg"] = (body.get("Registration") or "").strip()
            out["operator"] = (body.get("RegisteredOwners") or "").strip()
            if out["type"] or out["reg"]:
                sources.append("hexdb")
    except Exception:                                          # noqa: BLE001
        pass
    if callsign:
        try:
            body, _ = await _get(hass, "https://api.adsbdb.com/v0/callsign/%s" % callsign)
            fr = ((body or {}).get("response") or {}).get("flightroute") or {}
            if fr:
                out["airline"] = ((fr.get("airline") or {}).get("name") or "").strip()
                org = (fr.get("origin") or {}).get("iata_code") or ""
                dst = (fr.get("destination") or {}).get("iata_code") or ""
                if org and dst:
                    out["route"] = "%s \u2192 %s" % (org, dst)
                sources.append("adsbdb")
        except Exception:                                      # noqa: BLE001
            pass

    if not out["type"] or not out["reg"]:
        if _remaining("adsb.lol") <= 0:
            out["reason"] = "adsb.lol allowance used up"
        else:
            try:
                body, headers = await _get(hass, "https://api.adsb.lol/v2/hex/%s" % hexid)
                STATE.budget["adsb.lol"]["used"] += 1.0
                _seed("adsb.lol", first_int(headers.get("x-ratelimit-remaining")),
                      first_int(headers.get("x-ratelimit-limit")),
                      first_int(headers.get("x-ratelimit-reset")))
                _persist()
                ac = (body.get("ac") or [None])[0] if isinstance(body, dict) else None
                if ac:
                    p = norm_adsblol(ac, STATE.home_lat, STATE.home_lon)
                    out["type"] = out["type"] or p["type"]
                    out["reg"] = out["reg"] or p["reg"]
                    out["position"] = {k: p[k] for k in ("alt", "gs", "trk", "vr", "sq")}
                    sources.append("adsb.lol")
                else:
                    out["reason"] = "not in adsb.lol coverage"
            except Exception as exc:                           # noqa: BLE001
                out["reason"] = type(exc).__name__

    out["source"] = "+".join(sources)
    out["quota_left"] = _remaining("adsb.lol")
    if not (out["type"] or out["reg"] or out["airline"]):
        out["ok"] = False
        out.setdefault("reason", "no metadata for this aircraft")
    return out


class DetailView(HomeAssistantView):
    """Everything a detail card needs for one aircraft, cheap sources first."""

    url = "/api/flightradar/detail"
    name = "api:flightradar:detail"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        hexid = (request.query.get("hex") or "").strip().lower()
        callsign = (request.query.get("cs") or "").strip().upper()
        if not re.fullmatch(r"[0-9a-f]{6}", hexid):
            return self.json({"ok": False, "reason": "bad hex"}, 400)
        now = time.time()
        cached = STATE.detail_cache.get(hexid)
        if cached and (now - cached["ts"]) < DETAIL_TTL_S:
            return self.json(cached["data"])
        STATE.detail_times = [t for t in STATE.detail_times if now - t < 3600]
        if len(STATE.detail_times) >= DETAIL_MAX_PER_HOUR:
            return self.json({"ok": False, "reason": "detail lookups throttled"})
        STATE.detail_times.append(now)
        data = await _enrich(hass, hexid, callsign)
        if len(STATE.detail_cache) > 200:
            oldest = min(STATE.detail_cache, key=lambda k: STATE.detail_cache[k]["ts"])
            STATE.detail_cache.pop(oldest, None)
        STATE.detail_cache[hexid] = {"ts": now, "data": data}
        return self.json(data)


class ClientInfoView(HomeAssistantView):
    url = "/api/flightradar/client"
    name = "api:flightradar:client"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:                                      # noqa: BLE001
            body = {}
        _LOGGER.warning("flightradar client geometry: %s", body)
        return self.json({"ok": True})


class HealthView(HomeAssistantView):
    url = "/api/flightradar/health"
    name = "api:flightradar:health"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        for name in SOURCES:
            _roll_window(name)
        st = hass.states.get(STATE.device)
        path = ((st.attributes.get("current_path") if st else "") or "")
        return self.json({
            "ok": bool(STATE.last_ok) and (time.time() - STATE.last_ok) < 300,
            "planes": len(STATE.planes),
            "radius_mi": STATE.fetched_radius or STATE.radius,
            "requested_radius_mi": STATE.radius,
            "source": STATE.source,
            "refresh_gap_s": _gap(),
            "last_ok_age_s": round(time.time() - STATE.last_ok, 1) if STATE.last_ok else None,
            "quota": _quota_payload(),
            "last_error": STATE.error,
            "client_age_s": round(time.time() - STATE.last_request, 1) if STATE.last_request else None,
            "last_nav_age_s": round(time.time() - STATE.last_nav, 1) if STATE.last_nav else None,
            "tablet_path": path,
        })


async def _watchdog(hass: HomeAssistant) -> None:
    """Send the tablet home when the radar page is up but nothing is polling it.

    Covers a frozen page, a killed WebView, or an iframe that failed to load.
    """
    while True:
        await asyncio.sleep(10)
        try:
            now = time.time()
            st = hass.states.get(STATE.device)
            path = ((st.attributes.get("current_path") if st else "") or "")
            if not path.startswith(STATE.radar_path):
                STATE.seen_radar = 0.0
                continue
            if not STATE.seen_radar:
                STATE.seen_radar = now
                _LOGGER.debug("flightradar: tablet entered %s", path)
                continue
            last_sign_of_life = max(STATE.seen_radar, STATE.last_request)
            if (now - last_sign_of_life) < WATCHDOG_IDLE_S:
                continue
            if (now - STATE.last_nav) < WATCHDOG_MIN_GAP_S:
                continue
            _LOGGER.info(
                "flightradar watchdog: radar up for %ss with no client polling, going home",
                int(now - last_sign_of_life))
            await _nav(hass, STATE.nav_home_path)
            STATE.seen_radar = 0.0
        except asyncio.CancelledError:
            raise
        except Exception:                                      # noqa: BLE001
            _LOGGER.exception("flightradar watchdog error")


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    global STORE
    STORE = Store(hass, STORE_VERSION, STORE_KEY)
    saved = await STORE.async_load() or {}
    saved_budget = saved.get("budget") or {}
    for name in SOURCES:
        entry = saved_budget.get(name) or {}
        b = STATE.budget[name]
        b["limit"] = float(entry.get("limit", b["limit"]))
        b["used"] = float(entry.get("used", 0.0))
        b["reset"] = float(entry.get("reset", 0.0))
        _roll_window(name)

    domain_cfg = config.get(DOMAIN) or {}
    if not isinstance(domain_cfg, dict):
        _LOGGER.error("flightradar: configuration must be a mapping")
        return False
    try:
        STATE.home_lat, STATE.home_lon = resolve_home(
            domain_cfg,
            getattr(hass.config, "latitude", None),
            getattr(hass.config, "longitude", None),
        )
    except ValueError as exc:
        _LOGGER.error("flightradar: %s", exc)
        return False
    STATE.nav_home_path = _safe_path(domain_cfg.get(CONF_NAV_HOME_PATH), DEFAULT_HOME_PATH)
    STATE.radar_path = _safe_path(domain_cfg.get(CONF_RADAR_PATH), DEFAULT_RADAR_PATH)
    STATE.device = str(domain_cfg.get(CONF_DEVICE) or DEFAULT_DEVICE).strip() or DEFAULT_DEVICE

    cid = domain_cfg.get(CONF_CLIENT_ID)
    secret = domain_cfg.get(CONF_CLIENT_SECRET)
    if cid and secret:
        STATE.creds = (str(cid), str(secret))
    else:
        _LOGGER.warning("flightradar: no OpenSky credentials, reserve is anonymous (400/day)")

    hass.http.register_view(ConfigView())
    hass.http.register_view(FlightsView())
    hass.http.register_view(NavView())
    hass.http.register_view(HealthView())
    hass.http.register_view(ClientInfoView())
    hass.http.register_view(DetailView())
    hass.data.setdefault(DOMAIN, {})["state"] = STATE
    hass.loop.create_task(_watchdog(hass))
    _LOGGER.warning("flightradar: endpoints registered, budget adsb.lol %d/%d opensky %d/%d",
                    _remaining("adsb.lol"), int(STATE.budget["adsb.lol"]["limit"]),
                    _remaining("opensky"), int(STATE.budget["opensky"]["limit"]))
    return True
