#!/usr/bin/env python3
"""Refresh runtime-state-cache.json. Muse-run only, never scheduled.

The Muse gathers schedules/goals/connections/connectors/vault sites
(by name only, never secret values) with its tools and passes them as
JSON on stdin or --from-file; this script stamps captured_at and
stores the cache the zero-token backup script reads.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backup import empty_runtime_state  # noqa: E402
from common import default_state_dir, iso, print_result, save_json, utcnow  # noqa: E402

# Substring, case-insensitive, separator-insensitive: access_token,
# client_secret, api-key, refreshToken shapes all match.
FORBIDDEN_SUBSTRINGS = ("token", "password", "secret", "cookie", "apikey", "credential")


def _forbidden(key) -> bool:
    normalized = str(key).lower().replace("-", "").replace("_", "")
    return any(s in normalized for s in FORBIDDEN_SUBSTRINGS)


def scrub(obj):
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if not _forbidden(k)}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    return obj


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", default=str(Path.home()))
    parser.add_argument("--state-dir")
    parser.add_argument("--from-file")
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser()
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else default_state_dir(home)
    raw = Path(args.from_file).read_text() if args.from_file else sys.stdin.read()
    try:
        supplied = json.loads(raw or "{}")
    except ValueError:
        print_result({"ok": False, "error": "input is not JSON"})
        return 2
    cache = {**empty_runtime_state(), **scrub(supplied)}
    cache["captured_at"] = iso(utcnow())
    save_json(state_dir / "runtime-state-cache.json", cache)
    print_result({"ok": True, "captured_at": cache["captured_at"]})
    return 0


if __name__ == "__main__":
    sys.exit(main())
