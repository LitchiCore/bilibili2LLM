"""Validate the single-owner configuration shared by systemd and the CLI."""
import re
import sys
from pathlib import Path


def validate_host(host):
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or
            not re.fullmatch(r"[a-z]{2,63}", labels[-1]) or
            labels[-1] in {"invalid", "localhost", "local"} or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels)):
        raise ValueError("B2L_HOST must be a lowercase DNS name, without scheme, port or path")
    return host


def settings(env):
    host = validate_host(env.get("B2L_HOST", ""))
    owner = env.get("B2L_OWNER", "")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", owner):
        raise ValueError("B2L_OWNER must be a single 1-64 character account name")
    return host, owner


def read_site(path):
    config = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key in config or key not in {"B2L_HOST", "B2L_OWNER"}:
            raise ValueError("Expected B2L_HOST and B2L_OWNER exactly once in site.env")
        config[key] = value
    return settings(config)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_file():
        sys.exit("Copy site.env.example to site.env and configure the hostname and owner first.")
    try:
        print(read_site(Path(sys.argv[1]))[0])
    except ValueError as exc:
        sys.exit(str(exc))
