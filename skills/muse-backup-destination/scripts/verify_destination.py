#!/usr/bin/env python3
"""Verify the destination from metadata only: health, identities, log tail.

Never reads snapshot contents.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=str(Path.home() / "MuseBackups"))
    parser.add_argument("--endpoint", help="e.g. http://host:8741")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser()
    result = {"ok": True, "root": str(root), "identities": []}
    config_path = root / "destination.json"
    if not config_path.exists():
        result.update({"ok": False, "error": "no destination.json; run init"})
        print(json.dumps(result, sort_keys=True))
        return 1
    config = json.loads(config_path.read_text())
    result["port"] = config.get("port", 8741)
    muses = root / "muses"
    if muses.exists():
        for muse_dir in sorted(p for p in muses.iterdir() if p.is_dir()):
            snaps = muse_dir / "snapshots"
            count = len([p for p in snaps.iterdir() if p.is_dir()]) if snaps.exists() else 0
            name = None
            identity = muse_dir / "identity.json"
            if identity.exists():
                try:
                    name = json.loads(identity.read_text()).get("name")
                except ValueError:
                    pass
            result["identities"].append(
                {"muse_id": muse_dir.name, "name": name, "snapshot_count": count}
            )
    if args.endpoint:
        try:
            with urllib.request.urlopen(
                args.endpoint.rstrip("/") + "/v1/health", timeout=10
            ) as resp:
                result["health"] = json.loads(resp.read())
        except (urllib.error.URLError, OSError, ValueError) as exc:
            result.update({"ok": False, "health_error": str(exc)})
    log = root / "destination.log"
    if log.exists():
        result["log_tail"] = log.read_text(errors="replace").splitlines()[-10:]
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
