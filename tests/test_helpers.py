"""Unit tests for the pure helpers (stdlib only, no Home Assistant needed)."""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "custom_components", "flightradar"))

import helpers  # noqa: E402


class ResolveHomeTest(unittest.TestCase):
    def test_component_config_wins(self):
        lat, lon = helpers.resolve_home(
            {"latitude": 51.5, "longitude": -0.12}, 40.0, -90.0)
        self.assertEqual((lat, lon), (51.5, -0.12))

    def test_falls_back_to_ha_config(self):
        lat, lon = helpers.resolve_home({}, 40.0, -90.0)
        self.assertEqual((lat, lon), (40.0, -90.0))

    def test_partial_component_config_uses_ha_both(self):
        lat, lon = helpers.resolve_home({"latitude": 51.5}, 40.0, -90.0)
        self.assertEqual((lat, lon), (40.0, -90.0))

    def test_invalid_component_config_uses_ha(self):
        lat, lon = helpers.resolve_home(
            {"latitude": "x", "longitude": 999}, 40.0, -90.0)
        self.assertEqual((lat, lon), (40.0, -90.0))

    def test_no_valid_coordinates_raises(self):
        with self.assertRaises(ValueError):
            helpers.resolve_home({}, None, None)


class GeometryTest(unittest.TestCase):
    def test_mi_lon_positive(self):
        self.assertGreater(helpers.mi_lon(0), 60)
        self.assertGreater(helpers.mi_lon(89.999), 0)
        self.assertGreater(helpers.mi_lon(90), 0)

    def test_dist_dir_same_point(self):
        dst, direction = helpers.dist_dir(40.0, -90.0, 40.0, -90.0)
        self.assertEqual(dst, 0.0)

    def test_dist_dir_north(self):
        dst, direction = helpers.dist_dir(41.0, -90.0, 40.0, -90.0)
        self.assertAlmostEqual(dst, 69.1, delta=0.5)
        self.assertAlmostEqual(direction, 0.0, delta=0.5)

    def test_dist_dir_east(self):
        dst, direction = helpers.dist_dir(40.0, -89.0, 40.0, -90.0)
        self.assertAlmostEqual(direction, 90.0, delta=1.0)
        self.assertAlmostEqual(dst, helpers.mi_lon(40.0), delta=0.5)


class NormAdsblolTest(unittest.TestCase):
    def test_ground_aircraft_and_passthrough_distance(self):
        row = {"hex": "abc123", "flight": " TST42 ", "alt_baro": "ground",
               "gs": 2.34, "lat": 40.0, "lon": -90.0, "dst": 12.3, "dir": 45.0}
        out = helpers.norm_adsblol(row, 40.0, -90.0)
        self.assertEqual(out["hex"], "abc123")
        self.assertEqual(out["cs"], "TST42")
        self.assertEqual(out["alt"], 0)
        self.assertTrue(out["ground"])
        self.assertEqual(out["dst"], 12.3)
        self.assertEqual(out["dir"], 45.0)
        self.assertEqual(out["gs"], 2.3)

    def test_alt_geom_fallback_and_computed_distance(self):
        row = {"hex": "def456", "alt_baro": None, "alt_geom": 3500,
               "lat": 41.0, "lon": -90.0}
        out = helpers.norm_adsblol(row, 40.0, -90.0)
        self.assertEqual(out["alt"], 3500)
        self.assertAlmostEqual(out["dst"], 69.1, delta=0.5)
        self.assertAlmostEqual(out["dir"], 0.0, delta=0.5)


class NormOpenskyTest(unittest.TestCase):
    BASE = ["abc123", "TST42 ", "US", 1, 1, -90.0, 40.0, 1000.0, False,
            100.0, 90.0, 5.0, None, None, "1200", False, 0]

    def test_too_short_or_missing_position_returns_none(self):
        self.assertIsNone(helpers.norm_opensky(self.BASE[:5], 40.0, -90.0))
        row = list(self.BASE)
        row[5] = None
        self.assertIsNone(helpers.norm_opensky(row, 40.0, -90.0))

    def test_maps_fields(self):
        out = helpers.norm_opensky(self.BASE, 40.0, -90.0)
        self.assertEqual(out["hex"], "abc123")
        self.assertEqual(out["cs"], "TST42")
        self.assertEqual(out["alt"], int(1000.0 * 3.28084))
        self.assertEqual(out["gs"], round(100.0 * 1.94384, 1))
        self.assertEqual(out["vr"], int(5.0 * 196.85))
        self.assertEqual(out["sq"], "1200")
        self.assertEqual(out["dst"], 0.0)


class FirstIntTest(unittest.TestCase):
    def test_none_and_empty(self):
        self.assertIsNone(helpers.first_int(None))
        self.assertIsNone(helpers.first_int(""))

    def test_first_numeric_token(self):
        self.assertEqual(helpers.first_int("7500;1234"), 7500)
        self.assertEqual(helpers.first_int("abc,1200"), 1200)
        self.assertIsNone(helpers.first_int("abc;def"))


class ParseRadiusTest(unittest.TestCase):
    def test_default_and_clamp(self):
        self.assertEqual(helpers.parse_radius(None), 25.0)
        self.assertEqual(helpers.parse_radius("bad"), 25.0)
        self.assertEqual(helpers.parse_radius(2), 5.0)
        self.assertEqual(helpers.parse_radius(200), 105.0)
        self.assertEqual(helpers.parse_radius("40"), 40.0)

    def test_nan_uses_default(self):
        self.assertEqual(helpers.parse_radius(float("nan")), 25.0)


if __name__ == "__main__":
    unittest.main()
