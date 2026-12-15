"""Build a single-host unpacked extension and ZIP without copying secrets."""
import argparse
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from site_config import validate_host

ROOT = Path(__file__).resolve().parent
FILES = ("manifest.json", "background.js", "player.js", "popup.html", "popup.js")


def build(host, destination):
    host = validate_host(host)
    target = destination / "extension"
    target.mkdir(exist_ok=True, parents=True)
    package = destination / "bilibili2LLM-MV3.zip"
    with ZipFile(package, "w", ZIP_DEFLATED) as archive:
        for name in FILES:
            text = (ROOT / "extension-src" / name).read_text(encoding="utf-8")
            data = text.replace("mcp.example.invalid", host).encode("utf-8")
            if name == "manifest.json":
                if json.loads(data)["host_permissions"] != [f"https://{host}/*"]:
                    raise ValueError("Unexpected extension host permissions")
            (target / name).write_bytes(data)
            archive.writestr(name, data)
    return package


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="Your MCP hostname without https:// or /mcp")
    print(build(parser.parse_args().host, ROOT / "dist"))
