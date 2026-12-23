#!/usr/bin/env python3
"""Pair this Muse with a backup destination (specs/protocol.md section 3)."""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    DestinationClient,
    DestinationError,
    default_state_dir,
    iso,
    load_json,
    print_result,
    revoke_restore_state,
    save_json,
    utcnow,
)


def pair(home: Path, state_dir: Path, endpoint, code, scope, name, owner_label, tier):
    state = load_json(state_dir / "state.json", {}) or {}
    muse_id = state.get("muse_id")
    if scope == "backup" and not muse_id:
        muse_id = str(uuid.uuid4())
    client = DestinationClient(endpoint)
    _, payload = client.pair(
        code,
        scope,
        muse_id if scope == "backup" else None,
        name=name,
        owner_label=owner_label,
    )
    if scope == "backup":
        history = state.get("name_history") or []
        if name and (not history or history[-1] != name):
            history.append(name)
        state.update(
            {
                "muse_id": muse_id,
                "name": name or state.get("name"),
                "name_history": history,
                "owner_label": owner_label or state.get("owner_label"),
                "endpoint": endpoint.rstrip("/"),
                "token": payload["token"],
                "tier": tier or state.get("tier", "mind-and-work"),
                "schedule": state.get("schedule", {"interval_hours": 24, "anchor_at": None}),
                "sequence": state.get("sequence", 0),
                "last_snapshot_id": state.get("last_snapshot_id"),
                "paired_at": iso(utcnow()),
            }
        )
        save_json(state_dir / "state.json", state)
        result = {"ok": True, "scope": scope, "muse_id": muse_id, "paired": True}
        # Backup (re-)pairing ends any restore episode: revoke the
        # read-all restore token at the destination and delete its file.
        if (state_dir / "restore-state.json").exists():
            result.update(revoke_restore_state(state_dir))
        return result
    # Restore scope: token is short-lived working state (destination-set
    # expiry, 4h by default), kept separate so it never masquerades as a
    # backup credential. Any previous restore token is revoked first.
    if (state_dir / "restore-state.json").exists():
        revoke_restore_state(state_dir)
    save_json(
        state_dir / "restore-state.json",
        {
            "endpoint": endpoint.rstrip("/"),
            "token": payload["token"],
            "scope": "restore",
            "expires_at": payload.get("expires_at"),
            "paired_at": iso(utcnow()),
        },
    )
    return {"ok": True, "scope": scope, "paired": True, "expires_at": payload.get("expires_at")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", default=str(Path.home()))
    parser.add_argument("--state-dir")
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--scope", choices=("backup", "restore"), default="backup")
    parser.add_argument("--name")
    parser.add_argument("--owner-label")
    parser.add_argument("--tier", choices=("mind", "mind-and-work", "everything"), default=None)
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser()
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else default_state_dir(home)
    try:
        result = pair(
            home,
            state_dir,
            args.endpoint,
            args.code,
            args.scope,
            args.name,
            args.owner_label,
            args.tier,
        )
        print_result(result)
        return 0
    except DestinationError as exc:
        print_result({"ok": False, "error": str(exc), "status": exc.status})
        return 1


if __name__ == "__main__":
    sys.exit(main())
