#!/usr/bin/env python3
"""List and restore Muse Backup snapshots (specs/skill.md section 5).

Downloads to staging, verifies every hash, and only then applies.
Never silently overwrites newer state.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    FORMAT_VERSION,
    DestinationClient,
    DestinationError,
    default_state_dir,
    load_json,
    parse_iso,
    print_result,
    revoke_restore_state,
    save_json,
    sha256_bytes,
)


def client_from(state_dir: Path, endpoint=None, token=None) -> DestinationClient:
    if endpoint and token:
        return DestinationClient(endpoint, token)
    restore_state = load_json(state_dir / "restore-state.json", {}) or {}
    state = load_json(state_dir / "state.json", {}) or {}
    endpoint = endpoint or restore_state.get("endpoint") or state.get("endpoint")
    token = token or restore_state.get("token") or state.get("token")
    if not endpoint or not token:
        raise DestinationError("no endpoint/token; pair first (restore scope)")
    return DestinationClient(endpoint, token)


def list_identities(client):
    _, payload = client.request("GET", "/v1/identities")
    return payload


def list_snapshots(client, muse_id):
    _, payload = client.request("GET", f"/v1/identities/{muse_id}/snapshots")
    return payload


def fetch_manifest(client, muse_id, snapshot_id) -> dict:
    _, payload = client.request("GET", f"/v1/identities/{muse_id}/snapshots/{snapshot_id}/manifest")
    if isinstance(payload, bytes):
        payload = json.loads(payload)
    version = payload.get("format_version", 0)
    if version > FORMAT_VERSION:
        raise DestinationError(
            f"snapshot format v{version}, this skill understands "
            f"v{FORMAT_VERSION}, update the skill"
        )
    return payload


def restore(
    home: Path,
    state_dir: Path,
    muse_id: str,
    snapshot_id: str,
    endpoint=None,
    token=None,
    staging: Path | None = None,
    confirm_overwrite_newer=False,
    adopt_identity=False,
) -> dict:
    client = client_from(state_dir, endpoint, token)
    manifest = fetch_manifest(client, muse_id, snapshot_id)
    staging = staging or (state_dir / "restore-staging" / snapshot_id)
    staging.mkdir(parents=True, exist_ok=True)

    downloaded = []
    mismatches = []
    for entry in manifest.get("files", []):
        snapshot_path = entry["path"]  # files/<rel>
        if not snapshot_path.startswith("files/"):
            raise DestinationError(f"bad manifest path {snapshot_path!r}")
        rel = snapshot_path[len("files/") :]
        if (
            not rel
            or "\\" in rel
            or rel.startswith("~")
            or any(seg in ("", ".", "..") for seg in rel.split("/"))
        ):
            raise DestinationError(f"bad manifest path {snapshot_path!r}")
        encoded = "/".join(quote(seg) for seg in rel.split("/"))
        _, data = client.request(
            "GET",
            f"/v1/identities/{muse_id}/snapshots/{snapshot_id}/files/{encoded}",
        )
        if isinstance(data, dict):
            raise DestinationError(f"unexpected JSON downloading {rel}")
        if sha256_bytes(data) != entry["sha256"] or len(data) != entry["size"]:
            mismatches.append(rel)
            continue
        dest = staging / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        downloaded.append((entry, rel, dest))

    if mismatches:
        return {
            "ok": False,
            "error": "hash mismatches; nothing applied",
            "mismatches": mismatches,
            "reconnect_checklist": manifest.get("reconnect_checklist", []),
        }

    restored, skipped = [], []
    for entry, rel, staged in downloaded:
        target = home / rel
        snapshot_mtime = parse_iso(entry.get("mtime"))
        if target.exists() and snapshot_mtime is not None:
            target_mtime = target.stat().st_mtime
            if target_mtime > snapshot_mtime.timestamp() and not confirm_overwrite_newer:
                skipped.append({"path": rel, "reason": "target is newer than snapshot"})
                continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(staged.read_bytes())
        if snapshot_mtime is not None:
            os.utime(target, (snapshot_mtime.timestamp(), snapshot_mtime.timestamp()))
        restored.append(rel)

    result = {
        "ok": True,
        "snapshot_id": snapshot_id,
        "muse_id": muse_id,
        "restored": restored,
        "skipped": skipped,
        "reconnect_checklist": manifest.get("reconnect_checklist", []),
        "runtime_state": manifest.get("runtime_state"),
        "recreatable": manifest.get("recreatable", []),
    }
    if adopt_identity:
        muse = manifest.get("muse") or {}
        state = load_json(state_dir / "state.json", {}) or {}
        state.update(
            {
                "muse_id": muse.get("muse_id"),
                "name": muse.get("name"),
                "name_history": muse.get("name_history") or [],
                "owner_label": muse.get("owner_label"),
                "tier": manifest.get("tier", "mind-and-work"),
                "sequence": (manifest.get("lineage") or {}).get("sequence", 0),
                "last_snapshot_id": snapshot_id,
            }
        )
        # No backup token yet: owner must pair again for backup scope.
        state.pop("token", None)
        save_json(state_dir / "state.json", state)
        result["identity_adopted"] = True
        result["next"] = "pair again with backup scope, then run first backup"
        # Single-restore credential: a successful restore adoption
        # auto-revokes the read-all restore token and deletes its file.
        # (A restore without adoption leaves it until expiry or the
        # backup re-pairing, which also revokes it.)
        if (state_dir / "restore-state.json").exists():
            result.update(revoke_restore_state(state_dir))
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", default=str(Path.home()))
    parser.add_argument("--state-dir")
    parser.add_argument("--endpoint")
    parser.add_argument("--token")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list-identities")
    p_snaps = sub.add_parser("list-snapshots")
    p_snaps.add_argument("--muse-id", required=True)
    p_restore = sub.add_parser("restore")
    p_restore.add_argument("--muse-id", required=True)
    p_restore.add_argument("--snapshot-id", required=True)
    p_restore.add_argument("--staging")
    p_restore.add_argument("--confirm-overwrite-newer", action="store_true")
    p_restore.add_argument("--adopt-identity", action="store_true")
    args = parser.parse_args(argv)
    home = Path(args.home).expanduser()
    state_dir = Path(args.state_dir).expanduser() if args.state_dir else default_state_dir(home)
    try:
        if args.command == "list-identities":
            print_result(
                {"ok": True, **list_identities(client_from(state_dir, args.endpoint, args.token))}
            )
        elif args.command == "list-snapshots":
            print_result(
                {
                    "ok": True,
                    **list_snapshots(
                        client_from(state_dir, args.endpoint, args.token), args.muse_id
                    ),
                }
            )
        else:
            result = restore(
                home,
                state_dir,
                args.muse_id,
                args.snapshot_id,
                endpoint=args.endpoint,
                token=args.token,
                staging=Path(args.staging).expanduser() if args.staging else None,
                confirm_overwrite_newer=args.confirm_overwrite_newer,
                adopt_identity=args.adopt_identity,
            )
            print_result(result)
            return 0 if result.get("ok") else 1
        return 0
    except DestinationError as exc:
        print_result({"ok": False, "error": str(exc), "status": exc.status})
        return 1


if __name__ == "__main__":
    sys.exit(main())
