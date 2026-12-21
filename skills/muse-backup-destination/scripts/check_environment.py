#!/usr/bin/env python3
"""Check the destination machine: Python, port, disk, tailnet hints."""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import sys
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path.home() / "MuseBackups"))
    parser.add_argument("--port", type=int, default=8741)
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser()
    python_ok = sys.version_info >= (3, 10)
    port_free = True
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", args.port))
        except OSError:
            port_free = False
    free = shutil.disk_usage(root if root.exists() else root.parent).free
    tailscale = shutil.which("tailscale") is not None
    result = {
        "ok": python_ok,
        "python": ".".join(str(v) for v in sys.version_info[:3]),
        "python_ok": python_ok,
        "python_note": None
        if python_ok
        else (
            "Python 3.10+ required; stock macOS ships 3.9 -- install via "
            "Homebrew or python.org (do not silently install)"
        ),
        "port": args.port,
        "port_free": port_free,
        "root": str(root),
        "root_exists": root.exists(),
        "free_bytes": free,
        "hostname": socket.gethostname(),
        "tailscale_cli_found": tailscale,
    }
    print(json.dumps(result, sort_keys=True))
    return 0 if python_ok else 1


if __name__ == "__main__":
    sys.exit(main())
