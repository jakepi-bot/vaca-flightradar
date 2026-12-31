"""Release hygiene tests: manifest, files, and no personal data."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMP = os.path.join(ROOT, "custom_components", "flightradar")


class ManifestTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(COMP, "manifest.json"), encoding="utf-8") as f:
            self.manifest = json.load(f)

    def test_core_fields(self):
        m = self.manifest
        self.assertEqual(m["domain"], "flightradar")
        self.assertEqual(m["name"], "Flight Radar")
        self.assertIn("@jakepi-bot", m["codeowners"])
        self.assertEqual(
            m["documentation"], "https://github.com/jakepi-bot/vaca-flightradar")
        self.assertEqual(
            m["issue_tracker"],
            "https://github.com/jakepi-bot/vaca-flightradar/issues")
        self.assertEqual(m["requirements"], [])
        self.assertIn("version", m)

    def test_no_personal_domains(self):
        raw = json.dumps(self.manifest)
        self.assertNotIn("example.org", raw)


class FilesTest(unittest.TestCase):
    def test_required_files_exist(self):
        for rel in (
            "README.md", "LICENSE", ".gitignore",
            "docs/view-assist.md",
            "www/flightradar/index.html",
            "custom_components/flightradar/__init__.py",
            "custom_components/flightradar/helpers.py",
            "custom_components/flightradar/manifest.json",
        ):
            self.assertTrue(
                os.path.isfile(os.path.join(ROOT, rel)), f"missing {rel}")

    def test_home_coordinates_come_from_config(self):
        with open(os.path.join(
                ROOT, "www", "flightradar", "index.html"), encoding="utf-8") as f:
            html = f.read()
        # No literal home coordinates: values must be fetched from the component.
        self.assertNotRegex(html, r"HOME_LAT\s*=\s*-?\d")
        self.assertNotRegex(html, r"HOME_LON\s*=\s*-?\d")
        self.assertIn("/api/flightradar/config", html)
        self.assertIn("let HOME_LAT=null", html)

    def test_no_personal_pii(self):
        patterns = [
            r"/home/example",
            r"example@",
            r"example\.org",
            r"America/Chicago",
            r"ExampleLast",
            r"ExampleStreet",
            r"192\.168\.",
        ]
        me = os.path.abspath(__file__)
        for dirpath, _dirs, files in os.walk(ROOT):
            if any(part in dirpath for part in (".git", "__pycache__")):
                continue
            for name in files:
                path = os.path.join(dirpath, name)
                if os.path.abspath(path) == me:
                    continue
                if os.path.splitext(name)[1].lower() in (
                        ".png", ".jpg", ".ico", ".apk", ".woff2"):
                    continue
                with open(path, encoding="utf-8", errors="ignore") as f:
                    text = f.read()
                for pat in patterns:
                    self.assertIsNone(
                        re.search(pat, text),
                        f"{pat} found in {os.path.relpath(path, ROOT)}")

    def test_modules_compile(self):
        for rel in ("custom_components/flightradar/__init__.py",
                    "custom_components/flightradar/helpers.py"):
            subprocess.run(
                [sys.executable, "-m", "py_compile", os.path.join(ROOT, rel)],
                check=True)

    def test_page_js_syntax_if_node_available(self):
        node = None
        for candidate in ("node", "nodejs"):
            try:
                subprocess.run([candidate, "--version"], check=True,
                               capture_output=True)
                node = candidate
                break
            except (OSError, subprocess.CalledProcessError):
                pass
        if not node:
            self.skipTest("node not installed")
        with open(os.path.join(
                ROOT, "www", "flightradar", "index.html"), encoding="utf-8") as f:
            html = f.read()
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
        for i, js in enumerate(scripts):
            if not js.strip():
                continue
            proc = subprocess.run(
                [node, "--check"], input=js.encode(), capture_output=True)
            self.assertEqual(
                proc.returncode, 0,
                f"script {i} failed: {proc.stderr.decode()[:500]}")


if __name__ == "__main__":
    unittest.main()
