"""Packaging checks requiring only the Python standard library."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from build_extension import build, FILES
from site_config import read_site, settings, validate_host


class DistributionTest(unittest.TestCase):
    def test_site(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "site.env"
            data = "# local\nB2L_HOST=mcp.example.test\nB2L_OWNER=reader\n"
            config.write_text(data)
            self.assertEqual(read_site(config), ("mcp.example.test", "reader"))
            for extra in ("B2L_HOST=other.example.test", "PASSWORD=sample", "export A=1"):
                config.write_text(data + extra)
                with self.assertRaises(ValueError):
                    read_site(config)
        for name in ("", "two words", "a\nb", "a@b"):
            with self.assertRaises(ValueError):
                settings(dict(B2L_HOST="mcp.example.test", B2L_OWNER=name))

    def test_invalid_hosts(self):
        for host in ("", "mcp.example.invalid", "localhost", "127.0.0.1", "*.example.org",
                     "mcp.example.org:8080", "https://example.org", "example.org/p",
                     "example.org\n", "a@b.org", "a..org", "a'.example.org"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                validate_host(host)

    def test_extension(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = "watch.example.test"
            with ZipFile(build(host, root)) as package:
                self.assertEqual(set(package.namelist()), set(FILES))
                manifest = json.loads(package.read("manifest.json"))
                self.assertEqual(manifest["host_permissions"], [f"https://{host}/*"])
                for name in FILES:
                    self.assertEqual(package.read(name), (root / "extension" / name).read_bytes())
                    self.assertNotIn(b"example.invalid", package.read(name))
                self.assertIn(f"https://{host}/watch/".encode(), package.read("background.js"))
                self.assertIn(host.encode(), package.read("popup.html"))
