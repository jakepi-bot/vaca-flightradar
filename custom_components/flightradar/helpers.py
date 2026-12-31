"""Pure helpers for the Flight Radar integration.

No Home Assistant imports live here so the geometry, normalisation and config
resolution logic can be unit-tested with the Python standard library only.
"""
from __future__ import annotations

import math
from typing import Any

MI_PER_NM = 1.15078
MI_LAT = 69.055

CONF_LATITUDE = "latitude"
CONF_LONGITUDE = "longitude"


def _coord(value: Any, lo: float, hi: float) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out) or out < lo or out > hi:
        return None
    return out


def resolve_home(config: dict[str, Any] | None,
                 ha_latitude: Any, ha_longitude: Any) -> tuple[float, float]:
    """Return the radar centre: component config first, HA core location second.

    Both configured values must be present and valid; otherwise both fall back
    to Home Assistant's own latitude/longitude so a partial config cannot mix
    coordinates from two different places.
    """
    cfg = config or {}
    lat = _coord(cfg.get(CONF_LATITUDE), -90.0, 90.0)
    lon = _coord(cfg.get(CONF_LONGITUDE), -180.0, 180.0)
    if lat is not None and lon is not None:
        return lat, lon
    ha_lat = _coord(ha_latitude, -90.0, 90.0)
    ha_lon = _coord(ha_longitude, -180.0, 180.0)
    if ha_lat is not None and ha_lon is not None:
        return ha_lat, ha_lon
    raise ValueError("no valid latitude/longitude in component config or HA config")


def mi_lon(home_lat: float) -> float:
    """Miles per degree of longitude at ``home_lat`` (never zero)."""
    return max(1e-6, 69.172 * math.cos(home_lat * math.pi / 180.0))


def dist_dir(lat: float, lon: float, home_lat: float,
             home_lon: float) -> tuple[float, float]:
    """Distance in statute miles and bearing in degrees from home to a point."""
    x = (lon - home_lon) * mi_lon(home_lat)
    y = (lat - home_lat) * MI_LAT
    return (round(math.hypot(x, y), 1),
            round((math.degrees(math.atan2(x, y)) + 360) % 360, 1))


def norm_adsblol(a: dict[str, Any], home_lat: float,
                 home_lon: float) -> dict[str, Any]:
    alt = a.get("alt_baro")
    ground = alt == "ground"
    try:
        alt_ft = 0 if ground else int(alt)
    except (TypeError, ValueError):
        try:
            alt_ft = int(a.get("alt_geom") or 0)
        except (TypeError, ValueError):
            alt_ft = 0
    lat, lon = a.get("lat"), a.get("lon")
    if a.get("dst") is not None:
        dst, direction = a.get("dst"), a.get("dir")
    elif lat is not None and lon is not None:
        dst, direction = dist_dir(lat, lon, home_lat, home_lon)
    else:
        dst, direction = None, None
    return {
        "hex": a.get("hex"), "cs": (a.get("flight") or "").strip(),
        "reg": a.get("r") or "", "type": a.get("t") or "", "alt": alt_ft,
        "gs": round(float(a.get("gs") or 0), 1), "trk": a.get("track"),
        "vr": int(a.get("baro_rate") or 0), "sq": a.get("squawk") or "",
        "lat": lat, "lon": lon, "ground": ground,
        "dst": dst, "dir": direction,
        "seen": a.get("seen_pos"), "cat": a.get("category") or "",
    }


def norm_opensky(s: list[Any], home_lat: float,
                 home_lon: float) -> dict[str, Any] | None:
    """[icao24, callsign, country, t_pos, t_seen, lon, lat, baro_alt, on_ground,
        velocity, track, vert_rate, sensors, geo_alt, squawk, spi, source]"""
    if len(s) < 15 or s[5] is None or s[6] is None:
        return None
    lat, lon = float(s[6]), float(s[5])
    ground = bool(s[8])
    try:
        alt_ft = int(float(s[7]) * 3.28084) if s[7] is not None else 0
        gs = round(float(s[9] or 0) * 1.94384, 1)
        vr = int(float(s[11]) * 196.85) if s[11] is not None else 0
    except (TypeError, ValueError):
        return None
    dst, direction = dist_dir(lat, lon, home_lat, home_lon)
    return {
        "hex": s[0], "cs": (s[1] or "").strip(), "reg": "", "type": "",
        "alt": 0 if ground else alt_ft, "gs": gs,
        "trk": s[10], "vr": vr, "sq": s[14] or "",
        "lat": lat, "lon": lon, "ground": ground,
        "dst": dst, "dir": direction, "seen": 0, "cat": "",
    }


def first_int(value: str | None) -> int | None:
    if not value:
        return None
    for tok in value.replace(";", ",").split(","):
        tok = tok.strip()
        if tok.isdigit():
            return int(tok)
    return None


def parse_radius(value: Any, default: float = 25.0,
                 lo: float = 5.0, hi: float = 105.0) -> float:
    try:
        radius = float(value)
    except (TypeError, ValueError):
        radius = default
    if not math.isfinite(radius):
        radius = default
    return max(lo, min(hi, radius))
