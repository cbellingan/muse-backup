# Muse Backup: backup destination spec

The **backup destination** (short form: destination) is the small program
on the owner's machine. Terminology settled by Carl 2026-12-19: no
server/client naming anywhere. The Muse VM side is the **Muse side**
(the backup skill, see `skill.md`). Setup on this machine is assumed
to be done with an agent, possibly a Muse, following the destination
skill (see `destination-skill.md`); this file specifies the program
that agent installs and operates. This file was `client.md` in the
original brief; renamed to `destination.md` for consistency.

## 1. Form

- One Python file, `muse_backup_destination.py`, Python 3.10 or newer,
  standard library only. README states the floor plainly: stock macOS
  ships Python 3.9, so Mac owners need a newer Python (Homebrew or
  python.org) until packaging is decided later.
- Runs in a terminal under the owner's user account. No GUI, no menu bar,
  no daemon installer in the program itself in v1. Keeping it running
  across reboots is arranged by the owner or their destination agent
  (launchd/systemd/Task Scheduler, per `destination-skill.md`), with
  owner approval; the program just serves until stopped (Ctrl-C).
- Mac first. Code must not assume macOS: use `pathlib`, no POSIX-only
  calls without a fallback. Windows and Linux are later targets, not
  precluded.

## 2. Commands

```text
muse-backup-destination init [--root DIR] [--port 8741]
muse-backup-destination serve
muse-backup-destination pair
muse-backup-destination status
muse-backup-destination pairings
muse-backup-destination revoke <pairing_id>
```

- `init`: create storage root (default `~/MuseBackups`, spec decision),
  write config, print the endpoint URL the owner gives their Muse
  (MagicDNS name if detectable, else hostname and port, with a note).
  Refuses to overwrite an existing config without `--force`.
- `serve`: run the HTTP service from `protocol.md`. Logs to stdout and
  to `<root>/destination.log`. One instance per root: lock file, second
  `serve` exits with a clear message.
- `pair`: print a one-time pairing code (format and lifetime in
  `protocol.md`), invalidating any previous outstanding code. Works
  whether or not `serve` is running: it writes the hashed code to the
  config store that `serve` reads. If `serve` is not running, warn that
  pairing will only complete once it is.
- `status`: storage root, port, identities with name, snapshot count,
  last backup time, total bytes, free disk. Human-readable table.
- `pairings`: list pairing records: id, muse_id or restore scope, name,
  owner label, created, expires (restore scope; 4 hours by default),
  last seen, revoked or active.
- `revoke <pairing_id>`: mark revoked; its token stops working
  immediately. Snapshots already stored are untouched. A token may
  also revoke its own pairing over HTTP (`POST /v1/revoke`, see
  `protocol.md` section 2), which is how restore tokens auto-revoke.

## 3. Config and storage layout

Config: `<root>/destination.json` (spec decision: config lives with the
data, so moving the folder moves everything). Contains port, pairing
records with hashed tokens, outstanding pairing code hash and expiry,
and optionally `restore_token_ttl_hours` (default 4). Mode 0600 where
the platform supports it.

```text
~/MuseBackups/
  destination.json
  destination.log
  muses/
    <muse_id>/
      identity.json          (display metadata, updated on each commit)
      snapshots/
        20261219T210400Z-a1b2c3/
          manifest.json
          files/...
      .uploads/
        <snapshot_id>/...    (temp, never listed, cleaned after 7 days)
```

- Snapshot folders are immutable once committed. The destination never
  modifies, renames, or deletes them. The owner may delete them in their
  file manager at any time; listings simply stop showing them.
- `identity.json` is a cache for listings; manifests are the truth. If it
  is deleted, the destination rebuilds it from manifests on next serve.
- Writes go to `.uploads/` first, manifest last, atomic rename into
  `snapshots/` only after full hash verification (see `protocol.md`).

## 4. Logging

Append-only log lines, UTC timestamps: startup, pairing issued and
consumed, pairing failures, snapshot begin/commit/reject with identity,
snapshot ID, file count, bytes, lineage warnings, revocations, errors.
Never log tokens, pairing codes, or file contents. `serve` mirrors the
log to stdout so the owner running it in a terminal sees receipts live.

## 5. What the destination must never do

- Never initiate: no outbound connections, no scheduling, no backup
  controls. It only answers requests.
- Never prune or delete a completed snapshot, for any reason, including
  disk pressure. Disk full is an error returned to the Muse (`507`),
  not a cleanup trigger.
- Never accept an unpaired push, a revoked token, or a push whose
  identity does not match the token's pairing.
- Never overwrite an existing snapshot; ID conflict is `409`.
- Never expose identity or snapshot information on the unauthenticated
  health endpoint.
- Never store tokens or pairing codes in plaintext.

## 6. Platform notes

- macOS: Python 3.10+ required (stock 3.9 is too old, README must say
  so). Storage default under the home folder keeps it inside FileVault
  and Time Machine scope; README notes that Time Machine or cloud sync
  of the folder copies the dossier, owner's choice.
- Windows/Linux later: same CLI, path handling via `pathlib`, config mode
  best-effort. No platform-specific code in v1 beyond hostname detection.
