# Backup destination

**Python 3.10 or newer is required.** Stock macOS ships Python 3.9,
which is too old -- install a newer Python via Homebrew or python.org
first. Standard library only; no packages to install.

```text
python3 muse_backup_destination.py init          # create ~/MuseBackups, print endpoint
python3 muse_backup_destination.py serve         # run until Ctrl-C
python3 muse_backup_destination.py pair          # one-time pairing code (10 min)
python3 muse_backup_destination.py status
python3 muse_backup_destination.py pairings
python3 muse_backup_destination.py revoke <pairing_id>
```

Use `--root DIR` before the subcommand for a different storage root.

The destination listens on port 8741 by default. In v1 it may bind all
interfaces; every request except `GET /v1/health` requires a paired
credential, and it is meant to be reached only over your Tailscale
network -- do not port-forward it. It never initiates connections,
never prunes, and never deletes a completed snapshot. Snapshots are
plain folders under `<root>/muses/<muse_id>/snapshots/` that you can
browse, copy, or delete yourself. Note Time Machine or cloud sync of
the folder copies the dossier; that is your choice.

Restore pairings are read-only but can list and download every
identity on this destination, so they expire after 4 hours by default
(`restore_token_ttl_hours` in `destination.json`) and the Muse side
revokes them after a successful restore. This assumes a single-owner
destination; use `pairings` / `revoke <pairing_id>` to audit and cut
off any credential.
