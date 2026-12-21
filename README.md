# Muse Backup

Backup a Muse to a machine its owner controls, over Tailscale, and
restore it into a fresh Muse. Design record: `intent.md`,
`architecture.md`, `specs/`.

Two skills ship in this repo:

- `skills/muse-backup/` -- Muse side (Muse VM): setup, on-demand and
  zero-token scheduled backup, restore.
- `skills/muse-backup-destination/` -- destination-machine runbook an
  agent follows to install and operate the backup destination.

The destination program is `destination/muse_backup_destination.py`
(Python 3.10+ required -- stock macOS ships 3.9; see
`destination/README.md`). Standard library only, both sides.

Automatic backup every 24 hours runs as a plain script with **zero
tokens**: no LLM or agent turn in the loop.

Nothing personal is ever committed to this repo: only code, docs, and
tests with synthetic fixtures.
